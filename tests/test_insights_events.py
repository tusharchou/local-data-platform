"""The ``sessions``, ``funnel`` and ``reply_rate`` templates over a table of client events.

A config names one of them and the table of events, and ``ldp run`` makes the Iceberg table from it, as it does for
``activity`` in ``test_insights_run.py`` and for ``churn`` and ``retention`` in ``test_insights_cohorts.py``. The rows
of every table are worked out again in plain Python, one event at a time, and compared, never with the SQL that makes
them, so a mistake in the SQL shows. Small streams of events with their rows written by hand pin each rule. Seeded
random streams, with the edge of every rule in them, are compared with the Python answer for each grain and each
parameter, straight through DuckDB so that they are fast, and a few streams go end to end through ``ldp run``. The
restaurant example's own configs run on the generator's events, with no dbt. Where DuckDB's iceberg extension is not
installed the tables are registered in memory, which gives the same rows, so no test needs it.
"""

import datetime as dt
import json
import random
import re
import shutil
import statistics
from collections import defaultdict
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from local_data_platform import Config
from local_data_platform.cli import main
from local_data_platform.contracts import read_contract
from local_data_platform.engine.duckdb import DuckDBEngine
from local_data_platform.etl import run_config
from local_data_platform.exceptions import ConfigError, DataQualityError
from local_data_platform.format.iceberg import Iceberg
from local_data_platform.insights import builtin, get_template, template_names
from local_data_platform.quality.runner import run_checks
from tests.support import load_example_module

duckdb = pytest.importorskip("duckdb")

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "restaurant"
generate = load_example_module("restaurant_generate_event_insights", EXAMPLE / "generate.py")

GRAINS = ["day", "week", "month", "quarter", "year"]
APP = ["open", "view", "cart", "pay"]
SESSION_COLUMNS = ["period", "sessions", "entities", "events", "avg_events", "avg_minutes", "median_minutes",
                   "single_event_sessions", "complete"]
FUNNEL_COLUMNS = ["period", "step", "step_name", "sessions", "entities", "from_previous", "from_first", "complete"]
REPLY_COLUMNS = ["period", "messages", "replied", "reply_rate", "median_minutes_to_reply", "complete"]

COLUMNS = {
    "sessions": {"entity": "user_id", "time": "event_ts", "event_id": "event_id", "event_type": "event_type"},
    "funnel": {"entity": "user_id", "time": "event_ts", "event_type": "event_type"},
    "reply_rate": {"message": "message_id", "time": "event_ts", "event_type": "event_type",
                   "message_type": "msg", "reply_type": "reply"},
}
"""The columns of the tables below, and the two kinds of event of a message, as each template takes them."""

SCHEMA = pa.schema([("event_id", pa.string()), ("event_ts", pa.timestamp("us")), ("event_type", pa.string()),
                    ("user_id", pa.string()), ("message_id", pa.string())])


def ev(event_id, user, moment, kind, message=None) -> dict:
    """One event. The moment is ``YYYY-MM-DD HH:MM:SS``, or ``None`` for an event that has no time."""
    return {"event_id": event_id, "user_id": user, "event_ts": dt.datetime.fromisoformat(moment) if moment else None,
            "event_type": kind, "message_id": message}


def arrow(events) -> pa.Table:
    return pa.Table.from_pylist(list(events), schema=SCHEMA)


def write(path: Path, content) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content if isinstance(content, str) else json.dumps(content, indent=2))
    return path


# --------------------------------------------------------------------------- running a template


def answer(name: str, events, table: pa.Table | None = None, **params) -> list[dict]:
    """The rows of a template over the events, straight through DuckDB, as dicts in the order of the template."""
    template = get_template(name)
    sql = template.render(template.resolve({**COLUMNS[name], **params}), {"events": "app_events"})
    con = duckdb.connect()
    con.register("app_events", arrow(events) if table is None else table)
    cursor = con.execute(sql)
    names = [column[0] for column in cursor.description]
    return [dict(zip(names, row)) for row in cursor.fetchall()]


def sessions(events, **params) -> list[dict]:
    return answer("sessions", events, types=params.pop("types", APP), **params)


def funnel(events, **params) -> list[dict]:
    return answer("funnel", events, steps=params.pop("steps", APP), **params)


def replies(events, **params) -> list[dict]:
    return answer("reply_rate", events, **params)


def same(got: list[dict], want: list[dict]) -> None:
    """Assert that the rows are the same, with the floats that are the same to the last digit but one."""
    assert len(got) == len(want), (len(got), len(want), got, want)
    for row, expected in zip(got, want):
        assert list(row) == list(expected), (list(row), list(expected))
        for key, value in expected.items():
            if isinstance(value, float):
                assert row[key] == pytest.approx(value), (key, row, expected)
            else:
                assert row[key] == value, (key, row, expected)


def day(text: str) -> dt.date:
    return dt.date.fromisoformat(text)


# --------------------------------------------------------------------------- the answers, worked out in Python


def trunc(moment: dt.datetime, grain: str) -> dt.date:
    date = moment.date()
    return {"day": date, "week": date - dt.timedelta(days=date.weekday()), "month": date.replace(day=1),
            "quarter": date.replace(month=(date.month - 1) // 3 * 3 + 1, day=1),
            "year": date.replace(month=1, day=1)}[grain]


def cut(items: list, gap: dt.timedelta) -> list[list]:
    """Split time ordered ``(moment, ...)`` items into runs, where a new run begins after more than ``gap``."""
    runs = [[items[0]]]
    for before, item in zip(items, items[1:]):
        if item[0] - before[0] > gap:
            runs.append([item])
        else:
            runs[-1].append(item)
    return runs


def latest(events) -> dt.datetime:
    return max(event["event_ts"] for event in events if event["event_ts"] is not None)


def over(events, period: dt.date, grain: str) -> bool:
    """Whether the data has moved on to a later period than this one."""
    return period < trunc(latest(events), grain)


def sessions_expected(events, grain: str, gap_minutes: int = 30, types=()) -> list[dict]:
    gap = dt.timedelta(minutes=gap_minutes)
    kept: dict = {}
    for event in events:
        if None in (event["event_id"], event["user_id"], event["event_ts"]):
            continue
        if types and event["event_type"] not in types:
            continue
        kept.setdefault(event["event_id"], event)
    by_user: dict = defaultdict(list)
    for event in kept.values():
        by_user[event["user_id"]].append((event["event_ts"], event["event_id"]))
    by_period: dict = defaultdict(list)
    for user, items in by_user.items():
        for run in cut(sorted(items), gap):
            by_period[trunc(run[0][0], grain)].append((user, run))
    out = []
    for period in sorted(by_period):
        runs = by_period[period]
        minutes = [(run[-1][0] - run[0][0]).total_seconds() / 60 for _, run in runs]
        counts = [len(run) for _, run in runs]
        out.append({
            "period": period, "sessions": len(runs), "entities": len({user for user, _ in runs}),
            "events": sum(counts), "avg_events": sum(counts) / len(counts), "avg_minutes": sum(minutes) / len(minutes),
            "median_minutes": statistics.median(minutes), "single_event_sessions": counts.count(1),
            "complete": over(events, period, grain) and all(latest(events) - run[-1][0] >= gap for _, run in runs)})
    return out


def funnel_expected(events, steps: list[str], grain: str, gap_minutes: int = 30) -> list[dict]:
    gap = dt.timedelta(minutes=gap_minutes)
    number = {name: place for place, name in enumerate(steps, start=1)}
    seen = {(event["user_id"], event["event_ts"], number[event["event_type"]]) for event in events
            if event["event_type"] in number and event["user_id"] is not None and event["event_ts"] is not None}
    by_user: dict = defaultdict(list)
    for user, moment, place in seen:
        by_user[user].append((moment, place))
    by_period: dict = defaultdict(list)
    for user, items in by_user.items():
        for run in cut(sorted(items), gap):
            reached, since = 0, None
            for place in range(1, len(steps) + 1):
                moments = [moment for moment, there in run if there == place and (since is None or moment >= since)]
                if not moments:
                    break
                reached, since = place, min(moments)
            by_period[trunc(run[0][0], grain)].append((user, reached, latest(events) - run[-1][0] >= gap))
    out = []
    for period in sorted(by_period):
        runs = by_period[period]
        if not any(reached for _, reached, _ in runs):
            continue
        counts = [sum(1 for _, reached, _ in runs if reached >= place) for place in range(1, len(steps) + 1)]
        for place in range(1, len(steps) + 1):
            before = counts[place - 2] if place > 1 else None
            out.append({
                "period": period, "step": place, "step_name": steps[place - 1], "sessions": counts[place - 1],
                "entities": len({user for user, reached, _ in runs if reached >= place}),
                "from_previous": 1.0 if place == 1 else None if before == 0 else counts[place - 1] / before,
                "from_first": counts[place - 1] / counts[0],
                "complete": over(events, period, grain) and all(closed for _, _, closed in runs)})
    return out


def replies_expected(events, within_minutes: int, grain: str, message_type: str = "msg",
                     reply_type: str = "reply") -> list[dict]:
    within = dt.timedelta(minutes=within_minutes)
    sent: dict = {}
    answers: dict = defaultdict(list)
    for event in events:
        if event["message_id"] is None or event["event_ts"] is None:
            continue
        if event["event_type"] == message_type:
            sent[event["message_id"]] = min(sent.get(event["message_id"], event["event_ts"]), event["event_ts"])
        if event["event_type"] == reply_type:
            answers[event["message_id"]].append(event["event_ts"])
    by_period: dict = defaultdict(list)
    for message, moment in sent.items():
        valid = [reply for reply in answers[message] if moment <= reply <= moment + within]
        by_period[trunc(moment, grain)].append((moment, min(valid) - moment if valid else None))
    out = []
    for period in sorted(by_period):
        items = by_period[period]
        minutes = [wait.total_seconds() / 60 for _, wait in items if wait is not None]
        out.append({"period": period, "messages": len(items), "replied": len(minutes),
                    "reply_rate": len(minutes) / len(items),
                    "median_minutes_to_reply": statistics.median(minutes) if minutes else None,
                    "complete": over(events, period, grain)
                    and all(moment + within <= latest(events) for moment, _ in items)})
    return out


# --------------------------------------------------------------------------- events made by hand


SESSION_STREAM = [
    ev("e1", "a", "2026-08-03 10:00:00", "open"),
    ev("e2", "a", "2026-08-03 10:30:00", "view"),   # exactly 30 minutes after the one before, so the same session
    ev("e2", "a", "2026-08-03 10:30:00", "view"),   # delivered twice, so it is one event
    ev("e3", "a", "2026-08-03 11:00:01", "cart"),   # 30 minutes and a second after, so a session of its own
    ev("e4", "b", "2026-08-03 12:00:00", "open"),
    ev("e5", "b", "2026-08-03 12:10:00", "view"),
    ev("e6", "b", "2026-08-03 12:20:00", "pay"),
    ev("e7", "c", "2026-08-03 12:05:00", "msg", "m1"),   # a kind that is not one of the four
    ev("e8", "b", "2026-08-09 23:50:00", "open"),   # Sunday night
    ev("e9", "b", "2026-08-10 00:10:00", "view"),   # the same session, which began in the week of 3 August
    ev("e10", None, "2026-08-04 09:00:00", "open"),   # no entity
    ev("e11", "d", None, "open"),   # no time
    ev(None, "d", "2026-08-04 09:00:00", "open"),   # no id
    ev("e12", "d", "2026-08-10 00:15:00", "open"),
    ev("e13", "z", "2026-08-12 09:00:00", "open"),   # the latest event of the data
]
"""Eleven events that can be placed, of which one arrived twice, and four that cannot, in a week and a bit."""


def test_a_session_runs_on_while_no_gap_is_over_30_minutes_and_an_event_that_arrived_twice_counts_once():
    got = sessions(SESSION_STREAM, grain="week")

    # a has 2 sessions, of 2 events and 30 minutes and of 1 event, and b has 2, of 3 events and of 2, both 20 minutes
    same(got, [
        {"period": day("2026-08-03"), "sessions": 4, "entities": 2, "events": 8, "avg_events": 2.0,
         "avg_minutes": 17.5, "median_minutes": 20.0, "single_event_sessions": 1, "complete": True},
        {"period": day("2026-08-10"), "sessions": 2, "entities": 2, "events": 2, "avg_events": 1.0,
         "avg_minutes": 0.0, "median_minutes": 0.0, "single_event_sessions": 2, "complete": False}])


def test_a_session_belongs_to_the_period_in_which_it_began_even_when_it_ends_in_the_next_one():
    got = sessions(SESSION_STREAM, grain="day")

    assert [row["period"] for row in got] == [day("2026-08-03"), day("2026-08-09"), day("2026-08-10"),
                                              day("2026-08-12")]
    same(got, [
        {"period": day("2026-08-03"), "sessions": 3, "entities": 2, "events": 6, "avg_events": 2.0,
         "avg_minutes": 50 / 3, "median_minutes": 20.0, "single_event_sessions": 1, "complete": True},
        {"period": day("2026-08-09"), "sessions": 1, "entities": 1, "events": 2, "avg_events": 2.0,
         "avg_minutes": 20.0, "median_minutes": 20.0, "single_event_sessions": 0, "complete": True},
        {"period": day("2026-08-10"), "sessions": 1, "entities": 1, "events": 1, "avg_events": 1.0,
         "avg_minutes": 0.0, "median_minutes": 0.0, "single_event_sessions": 1, "complete": True},
        {"period": day("2026-08-12"), "sessions": 1, "entities": 1, "events": 1, "avg_events": 1.0,
         "avg_minutes": 0.0, "median_minutes": 0.0, "single_event_sessions": 1, "complete": False}])


@pytest.mark.parametrize("types", [[], None])
def test_with_no_kinds_every_kind_of_event_makes_up_the_sessions(types):
    got = answer("sessions", SESSION_STREAM, grain="week", **({} if types is None else {"types": types}))

    # the message of c is a session of one event, and the rest is as it was
    same(got[:1], [{"period": day("2026-08-03"), "sessions": 5, "entities": 3, "events": 9, "avg_events": 1.8,
                    "avg_minutes": 14.0, "median_minutes": 20.0, "single_event_sessions": 2, "complete": True}])


def test_an_event_of_a_kind_that_is_left_out_neither_starts_a_session_nor_keeps_one_going():
    stream = [ev("e1", "h", "2026-08-03 10:00:00", "open"), ev("e2", "h", "2026-08-03 10:20:00", "msg", "m1"),
              ev("e3", "h", "2026-08-03 10:40:00", "view")]

    with_msg = answer("sessions", stream, grain="day")
    without = answer("sessions", stream, grain="day", types=["open", "view"])

    assert [(row["sessions"], row["events"], row["avg_minutes"]) for row in with_msg] == [(1, 3, 40.0)]
    assert [(row["sessions"], row["events"], row["avg_minutes"]) for row in without] == [(2, 2, 0.0)]


@pytest.mark.parametrize("gap, sessions_made", [(1, 3), (30, 3), (44, 3), (45, 1), (46, 1), (1000, 1)])
def test_the_gap_is_the_longest_time_between_two_events_of_a_session_and_the_events_may_be_45_minutes_apart(
        gap, sessions_made):
    stream = [ev("e1", "g", "2026-08-03 10:00:00", "open"), ev("e2", "g", "2026-08-03 10:45:00", "view"),
              ev("e3", "g", "2026-08-03 11:30:00", "cart")]

    [row] = sessions(stream, grain="week", gap_minutes=gap)

    assert row["sessions"] == sessions_made and row["events"] == 3 and row["single_event_sessions"] == (
        3 if sessions_made == 3 else 0)
    assert row["avg_minutes"] == (0.0 if sessions_made == 3 else 90.0)


def test_two_different_events_at_the_same_moment_are_two_events_of_one_session():
    stream = [ev("e1", "t", "2026-08-03 10:00:00", "open"), ev("e2", "t", "2026-08-03 10:00:00", "view")]

    [row] = sessions(stream, grain="day")

    assert (row["sessions"], row["events"], row["avg_minutes"], row["single_event_sessions"]) == (1, 2, 0.0, 0)


def test_copies_of_one_event_that_disagree_count_once_at_the_earliest_time_and_for_the_smallest_entity():
    copies = [ev("e1", "b", "2026-08-03 10:00:00", "open"), ev("e1", "a", "2026-08-03 10:20:00", "open")]
    stream = [*copies, ev("e2", "a", "2026-08-03 10:35:00", "open")]

    # e1 is a's event at 10:00, so e2 comes 35 minutes after it, and b has no event at all
    for events in (stream, stream[::-1]):
        [row] = sessions(events, grain="day")
        assert (row["sessions"], row["entities"], row["events"], row["single_event_sessions"]) == (2, 1, 2, 2)
        assert row["avg_minutes"] == 0.0 and row["complete"] is False


@pytest.mark.parametrize("last, complete", [
    ("2026-08-04 00:09:59", False), ("2026-08-04 00:10:00", True), ("2026-08-04 00:10:01", True)])
@pytest.mark.parametrize("who, kind, event_id", [(None, "open", "e3"), ("a", "msg", "e3"), ("b", "reply", "e3"),
                                                 ("b", "open", None)])
def test_a_session_is_complete_when_the_latest_event_of_the_data_is_30_minutes_after_it(
        last, complete, who, kind, event_id):
    # the latest event is one that no session is made of, because a later event of any kind shows that time passed
    stream = [ev("e1", "a", "2026-08-03 23:30:00", "open"), ev("e2", "a", "2026-08-03 23:40:00", "view"),
              ev(event_id, who, last, kind)]

    [row] = sessions(stream, grain="day")

    assert row["period"] == day("2026-08-03") and row["complete"] is complete


def test_a_period_with_one_open_session_is_not_complete_even_if_its_other_sessions_are_closed():
    def stream(last: str) -> list[dict]:
        return [ev("e1", "a", "2026-08-03 10:00:00", "open"), ev("e2", "b", "2026-08-03 23:50:00", "open"),
                ev("e3", "c", last, "open")]

    assert [row["complete"] for row in sessions(stream("2026-08-04 00:19:59"), grain="day")] == [False, False]
    assert [row["complete"] for row in sessions(stream("2026-08-04 00:20:00"), grain="day")] == [True, False]
    [week] = sessions(stream("2026-08-04 00:20:00"), grain="week")
    assert week["complete"] is False and week["sessions"] == 3


@pytest.mark.parametrize("name", ["sessions", "funnel", "reply_rate"])
def test_the_period_of_the_latest_event_is_never_complete_and_the_one_before_it_is_when_nothing_is_open(name):
    stream = [ev("e1", "a", "2026-08-03 10:00:00", "open"), ev("e2", "a", "2026-08-03 10:05:00", "view"),
              ev("e3", "g", "2026-08-03 10:00:00", "msg", "m1"), ev("e4", "r", "2026-08-03 10:10:00", "reply", "m1"),
              ev("e5", "b", "2026-08-04 20:00:00", "open")]
    run = {"sessions": lambda **extra: sessions(stream, **extra), "funnel": lambda **extra: funnel(stream, **extra),
           "reply_rate": lambda **extra: replies(stream, within_minutes=60, **extra)}[name]

    assert [row["complete"] for row in run(grain="day")][:2] != []
    first_day, last_day = [row["complete"] for row in run(grain="day") if row["period"] == day("2026-08-03")], \
        [row["complete"] for row in run(grain="day") if row["period"] == day("2026-08-04")]
    assert set(first_day) == {True}
    assert set(last_day) <= {False}
    assert {row["complete"] for row in run(grain="week")} == {False}


def test_events_with_no_entity_no_time_or_no_id_make_no_session_and_a_table_of_them_has_no_row():
    stream = [ev("e1", None, "2026-08-03 10:00:00", "open"), ev("e2", "a", None, "open"),
              ev(None, "a", "2026-08-03 10:00:00", "open")]

    assert sessions(stream, grain="day") == []


def test_sessions_are_the_same_whatever_the_order_the_events_arrived_in():
    stream = [event for event in SESSION_STREAM]
    for seed in (1, 2, 3):
        shuffled = list(stream)
        random.Random(seed).shuffle(shuffled)
        assert sessions(shuffled, grain="day") == sessions(stream, grain="day")


FUNNEL_STREAM = [
    # a goes all the way, and a message in the middle changes nothing
    ev("a1", "a", "2026-08-03 10:00:00", "open"), ev("a2", "a", "2026-08-03 10:05:00", "view"),
    ev("a3", "a", "2026-08-03 10:10:00", "cart"), ev("a4", "a", "2026-08-03 10:20:00", "pay"),
    ev("a5", "a", "2026-08-03 10:12:00", "msg", "m1"),
    # b skips the cart, so the payment is not one that b reached
    ev("b1", "b", "2026-08-03 10:00:00", "open"), ev("b2", "b", "2026-08-03 10:05:00", "view"),
    ev("b3", "b", "2026-08-03 10:06:00", "pay"),
    # c views before opening, so the view does not come after the open
    ev("c1", "c", "2026-08-03 10:00:00", "view"), ev("c2", "c", "2026-08-03 10:05:00", "open"),
    # d opens and views, and 31 minutes later adds to a cart, in a session that has no open
    ev("d1", "d", "2026-08-03 10:00:00", "open"), ev("d2", "d", "2026-08-03 10:05:00", "view"),
    ev("d3", "d", "2026-08-03 10:36:01", "cart"), ev("d4", "d", "2026-08-03 10:40:00", "pay"),
    # e opens and goes, and comes back the next day for the whole way
    ev("e1", "e", "2026-08-03 10:00:00", "open"),
    ev("e2", "e", "2026-08-04 10:00:00", "open"), ev("e3", "e", "2026-08-04 10:05:00", "view"),
    ev("e4", "e", "2026-08-04 10:10:00", "cart"), ev("e5", "e", "2026-08-04 10:20:00", "pay"),
    # f opens and views at the same moment
    ev("f1", "f", "2026-08-03 10:00:00", "open"), ev("f2", "f", "2026-08-03 10:00:00", "view"),
    # g views twice, opens and views again, and only the view after the open counts
    ev("g1", "g", "2026-08-03 10:00:00", "view"), ev("g2", "g", "2026-08-03 10:01:00", "view"),
    ev("g3", "g", "2026-08-03 10:02:00", "open"), ev("g4", "g", "2026-08-03 10:03:00", "view"),
    # who and when cannot be placed
    ev("x1", None, "2026-08-03 10:00:00", "open"), ev("x2", "h", None, "open"),
]


def test_a_session_reaches_the_steps_in_order_and_each_step_counts_the_sessions_that_got_that_far():
    got = funnel(FUNNEL_STREAM, grain="day")

    # on the 3rd the sessions of a, b, c, d, e, f and g reached 4, 2, 1, 2, 1, 2 and 2 steps, and d has a second session
    # that has no open and so is not in the funnel. On the 4th the session of e reached all 4
    same(got, [
        {"period": day("2026-08-03"), "step": 1, "step_name": "open", "sessions": 7, "entities": 7,
         "from_previous": 1.0, "from_first": 1.0, "complete": True},
        {"period": day("2026-08-03"), "step": 2, "step_name": "view", "sessions": 5, "entities": 5,
         "from_previous": 5 / 7, "from_first": 5 / 7, "complete": True},
        {"period": day("2026-08-03"), "step": 3, "step_name": "cart", "sessions": 1, "entities": 1,
         "from_previous": 1 / 5, "from_first": 1 / 7, "complete": True},
        {"period": day("2026-08-03"), "step": 4, "step_name": "pay", "sessions": 1, "entities": 1,
         "from_previous": 1.0, "from_first": 1 / 7, "complete": True},
        {"period": day("2026-08-04"), "step": 1, "step_name": "open", "sessions": 1, "entities": 1,
         "from_previous": 1.0, "from_first": 1.0, "complete": False},
        {"period": day("2026-08-04"), "step": 2, "step_name": "view", "sessions": 1, "entities": 1,
         "from_previous": 1.0, "from_first": 1.0, "complete": False},
        {"period": day("2026-08-04"), "step": 3, "step_name": "cart", "sessions": 1, "entities": 1,
         "from_previous": 1.0, "from_first": 1.0, "complete": False},
        {"period": day("2026-08-04"), "step": 4, "step_name": "pay", "sessions": 1, "entities": 1,
         "from_previous": 1.0, "from_first": 1.0, "complete": False}])


def test_an_entity_with_two_sessions_is_counted_once_as_an_entity_and_twice_as_sessions():
    got = funnel(FUNNEL_STREAM, grain="week")

    [open_step, view_step, cart_step, pay_step] = got
    assert (open_step["sessions"], open_step["entities"]) == (8, 7)  # e opened in two sessions of the week
    assert (view_step["sessions"], view_step["entities"]) == (6, 6)
    assert (cart_step["sessions"], cart_step["entities"]) == (2, 2)
    assert (pay_step["sessions"], pay_step["entities"]) == (2, 2)
    assert [row["from_previous"] for row in got] == [1.0, 0.75, pytest.approx(1 / 3), 1.0]
    assert [row["from_first"] for row in got] == [1.0, 0.75, 0.25, 0.25]
    assert {row["complete"] for row in got} == {False}  # the session of e on the 4th ended at the latest event


def test_the_funnel_stops_where_nobody_went_on_and_a_step_after_it_has_no_rate():
    stream = [ev("a1", "a", "2026-08-03 10:00:00", "open"), ev("b1", "b", "2026-08-03 10:00:00", "open"),
              ev("c1", "c", "2026-08-03 10:00:00", "pay")]

    got = funnel(stream, grain="day")

    assert [(row["step_name"], row["sessions"], row["entities"], row["from_previous"], row["from_first"])
            for row in got] == [("open", 2, 2, 1.0, 1.0), ("view", 0, 0, 0.0, 0.0), ("cart", 0, 0, None, 0.0),
                                ("pay", 0, 0, None, 0.0)]


def test_a_funnel_in_which_no_session_reaches_the_first_step_has_no_row():
    stream = [ev("a1", "a", "2026-08-03 10:00:00", "view"), ev("a2", "a", "2026-08-03 10:05:00", "pay")]

    assert funnel(stream, grain="day") == []


def test_a_step_that_no_event_has_is_a_step_that_no_session_reaches():
    got = funnel(FUNNEL_STREAM, steps=["open", "teleport"], grain="month")

    [first, second] = got
    assert (first["step_name"], first["sessions"], first["from_first"]) == ("open", 8, 1.0)
    assert (second["step_name"], second["sessions"], second["from_previous"]) == ("teleport", 0, 0.0)


def test_the_funnel_does_not_need_the_ids_and_an_event_that_arrived_twice_changes_nothing():
    twice = [*FUNNEL_STREAM, *FUNNEL_STREAM[:8]]

    assert funnel(twice, grain="day") == funnel(FUNNEL_STREAM, grain="day")


@pytest.mark.parametrize("last, complete", [
    ("2026-08-04 00:09:59", False), ("2026-08-04 00:10:00", True), ("2026-08-04 00:10:01", True)])
@pytest.mark.parametrize("who, kind", [(None, "open"), ("b", "msg"), ("b", "pay")])
def test_a_session_of_the_funnel_is_complete_when_the_latest_event_of_the_data_is_30_minutes_after_it(
        last, complete, who, kind):
    stream = [ev("e1", "a", "2026-08-03 23:30:00", "open"), ev("e2", "a", "2026-08-03 23:40:00", "view"),
              ev("e3", who, last, kind)]

    got = funnel(stream, grain="day", steps=["open", "view"])

    assert [(row["period"], row["step"], row["sessions"], row["complete"]) for row in got[:2]] == [
        (day("2026-08-03"), 1, 1, complete), (day("2026-08-03"), 2, 1, complete)]


def test_an_event_that_has_no_entity_does_not_keep_a_period_of_the_funnel_open():
    stream = [ev("a1", "a", "2026-08-03 10:00:00", "open"), ev("a2", "a", "2026-08-03 10:05:00", "view"),
              ev("n1", None, "2026-08-03 23:59:00", "open"),   # nobody's, and 11 minutes before the latest event
              ev("z", "b", "2026-08-04 00:10:00", "open")]

    got = funnel(stream, grain="day", steps=["open", "view"])

    assert [(row["period"], row["step"], row["sessions"], row["complete"]) for row in got] == [
        (day("2026-08-03"), 1, 1, True), (day("2026-08-03"), 2, 1, True),
        (day("2026-08-04"), 1, 1, False), (day("2026-08-04"), 2, 0, False)]


def test_the_gap_of_a_funnel_splits_a_session_and_the_second_part_needs_an_open_of_its_own():
    stream = [ev("a1", "a", "2026-08-03 10:00:00", "open"), ev("a2", "a", "2026-08-03 10:30:00", "view"),
              ev("a3", "a", "2026-08-03 11:00:00", "cart")]

    [one, two, three, four] = funnel(stream, grain="day", steps=["open", "view", "cart", "pay"])
    assert [row["sessions"] for row in (one, two, three, four)] == [1, 1, 1, 0]
    split = funnel(stream, grain="day", steps=["open", "view", "cart", "pay"], gap_minutes=29)
    assert [row["sessions"] for row in split] == [1, 0, 0, 0]


REPLY_STREAM = [
    ev("a1", "g", "2026-08-03 10:00:00", "msg", "m1"), ev("a2", "r", "2026-08-03 10:30:00", "reply", "m1"),
    ev("b1", "g", "2026-08-03 10:00:00", "msg", "m2"), ev("b2", "r", "2026-08-03 11:00:00", "reply", "m2"),
    ev("c1", "g", "2026-08-03 10:00:00", "msg", "m3"), ev("c2", "r", "2026-08-03 11:00:01", "reply", "m3"),
    ev("d1", "g", "2026-08-03 10:00:00", "msg", "m4"),
    ev("e1", "g", "2026-08-03 10:00:00", "msg", "m5"), ev("e2", "r", "2026-08-03 09:50:00", "reply", "m5"),
    ev("e3", "r", "2026-08-03 10:10:00", "reply", "m5"),
    ev("f1", "g", "2026-08-03 10:00:00", "msg", "m6"), ev("f1b", "g", "2026-08-03 10:02:00", "msg", "m6"),
    ev("f2", "r", "2026-08-03 11:01:00", "reply", "m6"),
    ev("h1", "g", "2026-08-03 10:00:00", "msg", "m7"), ev("h2", "r", "2026-08-03 10:20:00", "reply", "m7"),
    ev("h3", "r", "2026-08-03 10:40:00", "reply", "m7"),
    ev("j1", "g", "2026-08-03 10:00:00", "msg", None),
    ev("k1", "r", "2026-08-03 10:15:00", "reply", "m99"),
    ev("n1", "g", "2026-08-10 10:00:00", "msg", "m8"),
]
"""Eight messages, with their replies. m1 was answered after 30 minutes and m2 after exactly 60, m3 a second too late
and m4 never. A reply to m5 came before the message and another after it. m6 was sent twice and m7 was answered
twice. Nobody knows which message j1 is, and m99 was never sent."""


def test_a_message_is_answered_by_the_first_reply_inside_the_time_and_the_edge_of_the_time_counts():
    got = replies(REPLY_STREAM, grain="week", within_minutes=60)

    # m1 after 30, m2 after 60, m5 after 10 and m7 after 20 minutes were answered, and m3, m4 and m6 were not
    same(got, [
        {"period": day("2026-08-03"), "messages": 7, "replied": 4, "reply_rate": 4 / 7,
         "median_minutes_to_reply": 25.0, "complete": True},
        {"period": day("2026-08-10"), "messages": 1, "replied": 0, "reply_rate": 0.0,
         "median_minutes_to_reply": None, "complete": False}])


@pytest.mark.parametrize("within, replied, median", [(1, 0, None), (9, 0, None), (10, 1, 10.0), (20, 2, 15.0),
                                                     (60, 4, 25.0), (61, 6, 45.0), (1440, 6, 45.0)])
def test_the_time_that_a_reply_may_take_decides_which_messages_were_answered(within, replied, median):
    [first, second] = replies(REPLY_STREAM, grain="week", within_minutes=within)

    assert (first["messages"], first["replied"], first["median_minutes_to_reply"]) == (7, replied, median)
    assert first["reply_rate"] == pytest.approx(replied / 7)
    assert second["complete"] is False and first["complete"] is True


def test_a_message_that_was_sent_twice_is_measured_from_the_first_time_it_was_sent():
    stream = [ev("f1", "g", "2026-08-03 10:00:00", "msg", "m6"), ev("f1b", "g", "2026-08-03 10:02:00", "msg", "m6"),
              ev("f2", "r", "2026-08-03 11:01:00", "reply", "m6")]

    [row] = replies(stream, grain="day", within_minutes=60)

    assert (row["messages"], row["replied"]) == (1, 0)  # 61 minutes after the first, and 59 after the second
    [row] = replies(stream, grain="day", within_minutes=61)
    assert (row["messages"], row["replied"], row["median_minutes_to_reply"]) == (1, 1, 61.0)


def test_the_messages_of_a_day_are_counted_in_the_day_they_were_sent_and_not_the_day_of_the_reply():
    stream = [ev("a1", "g", "2026-08-03 23:50:00", "msg", "m1"), ev("a2", "r", "2026-08-04 00:20:00", "reply", "m1"),
              ev("z", "g", "2026-08-06 09:00:00", "view")]

    got = replies(stream, grain="day", within_minutes=60)

    assert [(row["period"], row["messages"], row["replied"], row["median_minutes_to_reply"]) for row in got] == [
        (day("2026-08-03"), 1, 1, 30.0)]


def test_a_reply_at_the_moment_of_the_message_answers_it_and_a_reply_a_second_before_it_does_not():
    stream = [ev("a1", "g", "2026-08-03 10:00:00", "msg", "m1"), ev("a2", "r", "2026-08-03 10:00:00", "reply", "m1"),
              ev("b1", "g", "2026-08-03 11:00:00", "msg", "m2"), ev("b2", "r", "2026-08-03 10:59:59", "reply", "m2")]

    [row] = replies(stream, grain="day", within_minutes=60)

    assert (row["messages"], row["replied"], row["median_minutes_to_reply"]) == (2, 1, 0.0)


def test_a_message_that_was_sent_twice_belongs_to_the_period_of_the_first_time_it_was_sent():
    stream = [ev("a1", "g", "2026-08-03 23:59:00", "msg", "m1"), ev("a2", "g", "2026-08-04 00:01:00", "msg", "m1"),
              ev("a3", "r", "2026-08-04 00:30:00", "reply", "m1"), ev("z", "g", "2026-08-06 09:00:00", "view")]

    got = replies(stream, grain="day", within_minutes=60)

    assert [(row["period"], row["messages"], row["replied"]) for row in got] == [(day("2026-08-03"), 1, 1)]


@pytest.mark.parametrize("last, complete", [("2026-08-04 00:29:59", False), ("2026-08-04 00:30:00", True)])
def test_a_period_is_not_complete_while_any_one_message_of_it_can_still_get_a_reply(last, complete):
    stream = [ev("a1", "g", "2026-08-03 10:00:00", "msg", "m1"), ev("b1", "g", "2026-08-03 23:30:00", "msg", "m2"),
              ev("z", "g", last, "view")]

    [row] = replies(stream, grain="day", within_minutes=60)

    assert row["messages"] == 2 and row["complete"] is complete


@pytest.mark.parametrize("last, complete", [("2026-08-04 00:29:59", False), ("2026-08-04 00:30:00", True),
                                            ("2026-08-04 00:30:01", True)])
def test_a_period_is_complete_when_the_time_for_a_reply_to_the_latest_message_is_over(last, complete):
    stream = [ev("a1", "g", "2026-08-03 23:30:00", "msg", "m1"), ev("z", "g", last, "view")]

    [row] = replies(stream, grain="day", within_minutes=60)

    assert row["period"] == day("2026-08-03") and row["complete"] is complete


def test_no_message_means_no_row():
    stream = [ev("a1", "g", "2026-08-03 10:00:00", "msg", None), ev("a2", "g", None, "msg", "m1"),
              ev("a3", "r", "2026-08-03 10:30:00", "reply", "m1")]

    assert replies(stream, grain="day") == []


# --------------------------------------------------------------------------- events made by a seed


def random_events(seed: int = 11, visits: int = 240, messages: int = 80) -> list[dict]:
    """Events of 12 users over 280 days that cross a month, a quarter and a year, in visits and in messages.

    The times between the events of a visit are 0, 1, 5, 29, 30, 31, 45 and 90 minutes, so that the edge of a gap of
    30 minutes is in the stream, and the times of a reply are on both sides of every limit that a test uses. Some
    events arrive twice, some have no user, no time or no id, and the stream is in no order. The last three events
    are a message and a view in the last half hour before midnight and the latest event at midnight, so that the
    latest day and week have a session and a message that are not over, and so has the day and week before them. The
    seed makes it the same on every machine.
    """
    rng = random.Random(seed)
    users = [f"u{number}" for number in range(12)]
    first = dt.datetime(2025, 12, 28)
    out: list[dict] = []

    def add(user, moment, kind, message=None) -> None:
        event = ev(f"e{len(out) + 1}", user, moment.isoformat(sep=" "), kind, message)
        roll = rng.random()
        if roll < 0.03:
            event["user_id"] = None
        elif roll < 0.05:
            event["event_ts"] = None
        elif roll < 0.07:
            event["event_id"] = None
        out.append(event)
        if rng.random() < 0.05:
            out.append(dict(event))

    for _ in range(visits):
        user = rng.choice(users)
        moment = first + dt.timedelta(minutes=rng.randrange(60 * 24 * 280))
        for _ in range(rng.randint(1, 8)):
            add(user, moment, rng.choice(APP))
            moment += dt.timedelta(minutes=rng.choice([0, 1, 5, 29, 30, 31, 45, 90]))
    for number in range(messages):
        user = rng.choice(users)
        sent = first + dt.timedelta(minutes=rng.randrange(60 * 24 * 280))
        add(user, sent, "msg", f"m{number}")
        if rng.random() < 0.15:
            add(user, sent + dt.timedelta(minutes=2), "msg", f"m{number}")
        if rng.random() < 0.5:
            wait = rng.choice([-5, 0, 1, 59, 60, 61, 600, 1439, 1440, 1441, 3000])
            add("agent", sent + dt.timedelta(minutes=wait), "reply", f"m{number}")
            if rng.random() < 0.3:
                add("agent", sent + dt.timedelta(minutes=rng.choice([2, 70, 2000])), "reply", f"m{number}")
    end = first + dt.timedelta(days=281)  # a Monday at midnight, after every event above
    out += [ev("t1", "u1", (end - dt.timedelta(minutes=30)).isoformat(sep=" "), "msg", "tail"),
            ev("t2", "u2", (end - dt.timedelta(minutes=10)).isoformat(sep=" "), "view"),
            ev("t3", "u1", end.isoformat(sep=" "), "open")]
    rng.shuffle(out)
    return out


RANDOM = random_events()


def test_the_random_stream_has_what_the_tests_need_in_it():
    kinds = {event["event_type"] for event in RANDOM}
    assert kinds == {"open", "view", "cart", "pay", "msg", "reply"} and len(RANDOM) > 1000
    assert any(event["user_id"] is None for event in RANDOM) and any(event["event_ts"] is None for event in RANDOM)
    assert any(event["event_id"] is None for event in RANDOM)
    ids = [event["event_id"] for event in RANDOM if event["event_id"] is not None]
    assert len(set(ids)) < len(ids)
    months = {trunc(event["event_ts"], "month") for event in RANDOM if event["event_ts"] is not None}
    assert len(months) >= 9 and {month.year for month in months} == {2025, 2026}


@pytest.mark.parametrize("types", [APP, ["open", "view"], []], ids=["app", "two", "all"])
@pytest.mark.parametrize("gap", [1, 30, 60, 525600])
@pytest.mark.parametrize("grain", GRAINS)
def test_sessions_for_every_grain_gap_and_set_of_kinds_are_what_plain_python_gives(grain, gap, types):
    got = answer("sessions", RANDOM, grain=grain, gap_minutes=gap, types=types)

    want = sessions_expected(RANDOM, grain, gap, types)
    assert want
    same(got, want)


@pytest.mark.parametrize("steps", [APP, ["open", "pay"], ["view", "cart", "pay"], ["pay", "open"], ["open", "msg"]],
                         ids=["four", "two", "three", "reversed", "message"])
@pytest.mark.parametrize("gap", [1, 30, 60, 525600])
@pytest.mark.parametrize("grain", GRAINS)
def test_the_funnel_for_every_grain_gap_and_list_of_steps_is_what_plain_python_gives(grain, gap, steps):
    got = answer("funnel", RANDOM, grain=grain, gap_minutes=gap, steps=steps)

    want = funnel_expected(RANDOM, steps, grain, gap)
    assert want
    same(got, want)


@pytest.mark.parametrize("within", [1, 10, 60, 1440, 525600])
@pytest.mark.parametrize("grain", GRAINS)
def test_the_reply_rate_for_every_grain_and_every_time_is_what_plain_python_gives(grain, within):
    got = answer("reply_rate", RANDOM, grain=grain, within_minutes=within)

    want = replies_expected(RANDOM, within, grain)
    assert want
    same(got, want)


def test_the_random_stream_has_complete_and_incomplete_periods_in_every_template():
    for grain in ("day", "year"):
        assert {row["complete"] for row in sessions(RANDOM, grain=grain)} == {True, False}
        assert {row["complete"] for row in funnel(RANDOM, grain=grain)} == {True, False}
        assert {row["complete"] for row in replies(RANDOM, grain=grain, within_minutes=1440)} == {True, False}
    assert any(row["from_previous"] is None for row in funnel(RANDOM, grain="day", steps=["open", "pay", "view"]))


def numbers(events) -> pa.Table:
    """The events with the id, the user, the kind and the message as whole numbers, as a table of codes has them."""
    kinds = {"open": 1, "view": 2, "cart": 3, "pay": 4, "msg": 5, "reply": 6}

    def coded(key: str) -> dict:
        return {value: number for number, value in
                enumerate(sorted({event[key] for event in events if event[key] is not None}), start=1)}

    ids, users, messages = coded("event_id"), coded("user_id"), coded("message_id")
    schema = pa.schema([("event_id", pa.int64()), ("event_ts", pa.timestamp("us")), ("event_type", pa.int64()),
                        ("user_id", pa.int64()), ("message_id", pa.int64())])
    return pa.Table.from_pylist([
        {"event_id": ids.get(event["event_id"]), "event_ts": event["event_ts"],
         "event_type": kinds[event["event_type"]], "user_id": users.get(event["user_id"]),
         "message_id": messages.get(event["message_id"])}
        for event in events], schema=schema)


def test_ids_users_and_kinds_that_are_numbers_give_what_the_same_texts_give():
    table = numbers(RANDOM)

    want = sessions(RANDOM, grain="week", types=["open", "view"])
    got = answer("sessions", RANDOM, table, grain="week", types=["1", "2"])
    assert got == want

    want = funnel(RANDOM, grain="week", steps=["open", "view", "cart"])
    got = answer("funnel", RANDOM, table, grain="week", steps=["1", "2", "3"])
    assert [row | {"step_name": APP[int(row["step_name"]) - 1]} for row in got] == want

    want = answer("reply_rate", RANDOM, grain="month", within_minutes=600)
    got = answer("reply_rate", RANDOM, table, grain="month", within_minutes=600, message_type="5", reply_type="6")
    assert got == want


def _reads_a_table_that_is_named_like_a_part_of_its_query() -> bool:
    """False for a DuckDB, such as 1.1.0, that refuses a table that has the name of a WITH item of the query."""
    con = duckdb.connect()
    con.execute("CREATE TABLE t AS SELECT 1 AS x")
    con.execute("CREATE TABLE u AS SELECT 2 AS x")
    for sql in ('WITH t AS (SELECT x FROM "t") SELECT x FROM t',
                'WITH a AS (SELECT x FROM "u"), u AS (SELECT 3 AS x) SELECT a.x FROM a, u'):
        try:
            con.execute(sql).fetchall()
        except duckdb.BinderException:
            return False
    return True


@pytest.mark.parametrize("name", ["sessions", "funnel", "reply_rate"])
def test_a_table_may_have_the_name_of_any_part_of_the_query_without_changing_the_answer(name):
    template = get_template(name)
    values = {"funnel": {"steps": APP}, "sessions": {"types": APP}, "reply_rate": {}}[name]
    sql = template.render(template.resolve({**COLUMNS[name], **values}), {"events": "app_events"})
    parts = re.findall(r"(?m)^\s*(?:WITH (?:RECURSIVE )?)?(\w+)(?:\([^)]*\))? AS \($", sql)
    assert len(parts) >= {"sessions": 6, "funnel": 11, "reply_rate": 4}[name]
    want = answer(name, RANDOM, grain="week", **values)
    resolves = _reads_a_table_that_is_named_like_a_part_of_its_query()
    for part in parts:
        con = duckdb.connect()
        con.register(part, arrow(RANDOM))
        sql = template.render(template.resolve({**COLUMNS[name], **values, "grain": "week"}), {"events": part})
        try:
            cursor = con.execute(sql)
        except duckdb.BinderException:
            if resolves:
                raise
            continue  # an older DuckDB may refuse such a table, but it must not answer wrongly
        names = [column[0] for column in cursor.description]
        same([dict(zip(names, row)) for row in cursor.fetchall()], want)


# --------------------------------------------------------------------------- the templates as data


def test_the_seven_templates_are_registered_in_order_and_sound():
    assert template_names() == ["activity", "churn", "churn_training", "funnel", "reply_rate", "retention",
                                "sessions"]
    assert [template.name for template in builtin.BUILTIN_TEMPLATES] == [
        "activity", "churn", "retention", "churn_training", "sessions", "funnel", "reply_rate"]
    assert set(builtin.__all__) == {"ACTIVITY", "CHURN", "RETENTION", "CHURN_TRAINING", "SESSIONS", "FUNNEL",
                                    "REPLY_RATE", "BUILTIN_TEMPLATES", "register_builtin_templates"}
    for name in template_names():
        assert get_template(name).definition_problems() == []


def test_each_template_reads_one_table_of_events_and_has_the_parameters_its_question_needs():
    shapes = {name: [(param.name, param.kind, param.required) for param in get_template(name).params]
              for name in ("sessions", "funnel", "reply_rate")}

    assert shapes["sessions"] == [("entity", "column", True), ("time", "column", True), ("event_id", "column", True),
                                  ("event_type", "column", True), ("types", "strings", False),
                                  ("gap_minutes", "integer", False), ("grain", "choice", False)]
    assert shapes["funnel"] == [("entity", "column", True), ("time", "column", True), ("event_type", "column", True),
                                ("steps", "strings", True), ("gap_minutes", "integer", False),
                                ("grain", "choice", False)]
    assert shapes["reply_rate"] == [("message", "column", True), ("time", "column", True),
                                    ("event_type", "column", True), ("message_type", "string", True),
                                    ("reply_type", "string", True), ("within_minutes", "integer", False),
                                    ("grain", "choice", False)]
    for name in shapes:
        assert list(get_template(name).tables) == ["events"]
    assert {name: {param.name: param.different_from for param in get_template(name).params if param.different_from}
            for name in shapes} == {"sessions": {}, "funnel": {}, "reply_rate": {"reply_type": "message_type"}}


def test_the_defaults_are_a_gap_of_30_minutes_a_day_to_reply_a_week_and_every_kind_of_event():
    sessions_, funnel_, reply = (get_template(name) for name in ("sessions", "funnel", "reply_rate"))

    assert sessions_.resolve({**COLUMNS["sessions"]}) == {
        **COLUMNS["sessions"], "types": [], "gap_minutes": 30, "grain": "week"}
    assert funnel_.resolve({**COLUMNS["funnel"], "steps": ["a", "b"]}) == {
        **COLUMNS["funnel"], "steps": ["a", "b"], "gap_minutes": 30, "grain": "week"}
    assert reply.resolve({**COLUMNS["reply_rate"]}) == {
        **COLUMNS["reply_rate"], "within_minutes": 1440, "grain": "week"}
    by_name = {param.name: param for param in funnel_.params}
    assert (by_name["steps"].minimum, by_name["steps"].maximum) == (2, 20)
    assert (by_name["gap_minutes"].minimum, by_name["gap_minutes"].maximum) == (1, 525600)
    assert by_name["grain"].choices == ("day", "week", "month", "quarter", "year")
    assert {param.name: param.minimum for param in sessions_.params if param.kind == "integer"} == {"gap_minutes": 1}
    assert {param.name: param.minimum for param in reply.params if param.kind == "integer"} == {"within_minutes": 1}


@pytest.mark.parametrize("name, time", [("sessions", "gap_minutes"), ("funnel", "gap_minutes"),
                                        ("reply_rate", "within_minutes")])
def test_a_time_of_a_template_is_at_least_a_minute_and_at_most_a_year_of_minutes(name, time):
    template = get_template(name)
    known = {param.name for param in template.params}
    base = {key: value for key, value in {**COLUMNS[name], "steps": ["a", "b"]}.items() if key in known}

    assert template.param_problems({**base, time: 1}, "p") == []
    assert template.param_problems({**base, time: 525600}, "p") == []
    assert template.param_problems({**base, time: 0}, "p") == [(f"p.{time}", "0 must be at least 1")]
    assert template.param_problems({**base, time: 525601}, "p") == [(f"p.{time}", "525601 must be at most 525600")]
    assert template.param_problems({**base, time: 1.5}, "p") == [(f"p.{time}", "1.5 must be a whole number")]


def test_each_template_has_its_columns_its_primary_key_and_its_checks():
    sessions_, funnel_, reply = (get_template(name) for name in ("sessions", "funnel", "reply_rate"))

    assert list(sessions_.columns) == SESSION_COLUMNS and sessions_.primary_key == ("period",)
    assert list(funnel_.columns) == FUNNEL_COLUMNS and funnel_.primary_key == ("period", "step")
    assert list(reply.columns) == REPLY_COLUMNS and reply.primary_key == ("period",)
    assert [check["check"] for check in sessions_.checks] == ["row_count", "not_null", "unique"] + ["range"] * 7
    assert [check["check"] for check in funnel_.checks] == ["row_count", "not_null", "unique"] + ["range"] * 5
    assert [check["check"] for check in reply.checks] == ["row_count", "not_null", "unique"] + ["range"] * 4


def test_the_words_of_each_template_follow_its_parameters():
    sessions_ = get_template("sessions").contract(get_template("sessions").resolve(
        {**COLUMNS["sessions"], "types": ["open", "view"], "gap_minutes": 45, "grain": "day"}))
    funnel_ = get_template("funnel").contract(get_template("funnel").resolve(
        {**COLUMNS["funnel"], "steps": ["open", "view", "pay"], "gap_minutes": 15, "grain": "month"}))
    reply = get_template("reply_rate").contract(get_template("reply_rate").resolve(
        {**COLUMNS["reply_rate"], "message_type": "message_received", "reply_type": "message_replied",
         "within_minutes": 90, "grain": "quarter"}))

    assert sessions_ == {
        "layer": "gold",
        "description": "Sessions for each day. A session is a run of the events of one entity in which no two events "
                       "that follow each other are more than 45 minutes apart, and an event that was delivered twice "
                       "counts once. A session belongs to the day in which it began, and its length is the time from "
                       "its first event to its last, so a session of one event lasts 0 minutes. A day in which no "
                       "session began has no row.",
        "grain": "one row for each day in which a session began",
        "primary_key": ["period"],
        "columns": {
            "period": "The first day of the day.",
            "sessions": "How many sessions began in the day.",
            "entities": "How many entities had a session begin in the day.",
            "events": "How many events the sessions of the day hold.",
            "avg_events": "events divided by sessions.",
            "avg_minutes": "The mean length of a session of the day, in minutes.",
            "median_minutes": "The median length of a session of the day, in minutes.",
            "single_event_sessions": "How many sessions of the day hold one event.",
            "complete": "False for the day of the latest event of the data, which later events can still change, "
                        "and for a day with a session that ended less than 45 minutes before that event, which a "
                        "later event can still join. True for every other day.",
        },
        "tags": ["insight", "sessions"],
    }
    assert funnel_ == {
        "layer": "gold",
        "description": "A funnel for each month over the steps open, view, pay, in that order. A session is a run of "
                       "the events of the steps of one entity in which no two events that follow each other are more "
                       "than 15 minutes apart. A session reaches the first step with its first event of that step, "
                       "and it reaches each later step with its first event of that step at or after the event that "
                       "reached the step before. So the steps are reached in order, and a session does not reach a "
                       "step after one that it skipped. A session with no event of the first step is not in the "
                       "funnel. A session belongs to the month in which it began. A month in which no session "
                       "reached the first step has no rows.",
        "grain": "one row for each month in which a session reached the first step, and for each step of the funnel",
        "primary_key": ["period", "step"],
        "columns": {
            "period": "The first day of the month.",
            "step": "The place of the step in the funnel, from 1.",
            "step_name": "The kind of event of the step.",
            "sessions": "How many sessions began in the month and reached the step, which means that they reached "
                        "the step or a later one.",
            "entities": "How many entities had a session that began in the month and reached the step.",
            "from_previous": "sessions divided by the sessions of the step before, from 0 to 1. It is 1 for the "
                             "first step, and empty when no session reached the step before.",
            "from_first": "sessions divided by the sessions of the first step, from 0 to 1.",
            "complete": "False for the month of the latest event of the data, which later events can still "
                        "change, and for a month with a session that ended less than 15 minutes before that event, "
                        "which a later event can still join. True for every other month.",
        },
        "tags": ["insight", "funnel"],
    }
    assert reply == {
        "layer": "gold",
        "description": "The reply rate for each quarter. A message is sent at its first event of the kind "
                       "message_received, and it is answered when it has an event of the kind message_replied at the "
                       "same time as that event or at most 90 minutes after it. A message that is answered is "
                       "answered at the first of those events. A message belongs to the quarter in which it was "
                       "sent. A quarter in which no message was sent has no row.",
        "grain": "one row for each quarter in which a message was sent",
        "primary_key": ["period"],
        "columns": {
            "period": "The first day of the quarter.",
            "messages": "How many messages were sent in the quarter.",
            "replied": "How many of them were answered within 90 minutes.",
            "reply_rate": "replied divided by messages, from 0 to 1.",
            "median_minutes_to_reply": "The median of the minutes from a message to its reply, over the messages "
                                       "that were answered, and empty when none was.",
            "complete": "False for the quarter of the latest event of the data, which later events can still "
                        "change, and for a quarter with a message that was sent less than 90 minutes before that "
                        "event, which can still get its reply. True for every other quarter.",
        },
        "tags": ["insight", "reply_rate"],
    }


SESSIONS_SCHEMA = pa.schema([
    ("period", pa.date32()), ("sessions", pa.int64()), ("entities", pa.int64()), ("events", pa.int64()),
    ("avg_events", pa.float64()), ("avg_minutes", pa.float64()), ("median_minutes", pa.float64()),
    ("single_event_sessions", pa.int64()), ("complete", pa.bool_())])
FUNNEL_SCHEMA = pa.schema([
    ("period", pa.date32()), ("step", pa.int64()), ("step_name", pa.string()), ("sessions", pa.int64()),
    ("entities", pa.int64()), ("from_previous", pa.float64()), ("from_first", pa.float64()),
    ("complete", pa.bool_())])
REPLY_SCHEMA = pa.schema([
    ("period", pa.date32()), ("messages", pa.int64()), ("replied", pa.int64()), ("reply_rate", pa.float64()),
    ("median_minutes_to_reply", pa.float64()), ("complete", pa.bool_())])
SCHEMAS = {"sessions": SESSIONS_SCHEMA, "funnel": FUNNEL_SCHEMA, "reply_rate": REPLY_SCHEMA}
SESSIONS_GOOD = [
    {"period": dt.date(2026, 8, 3), "sessions": 1, "entities": 1, "events": 1, "avg_events": 1.0, "avg_minutes": 0.0,
     "median_minutes": 0.0, "single_event_sessions": 0, "complete": False},
    {"period": dt.date(2026, 8, 10), "sessions": 9, "entities": 3, "events": 40, "avg_events": 4.4,
     "avg_minutes": 12.5, "median_minutes": 9.0, "single_event_sessions": 2, "complete": True},
]
"""Two weeks of sessions that keep to every rule of the template, the first at the edge of each. The checks do not
relate a column to another, so the row of the edge does not have to be one that the data could make."""
FUNNEL_GOOD = [
    {"period": dt.date(2026, 8, 3), "step": 1, "step_name": "open", "sessions": 0, "entities": 0,
     "from_previous": 0.0, "from_first": 0.0, "complete": False},
    {"period": dt.date(2026, 8, 3), "step": 2, "step_name": "pay", "sessions": 5, "entities": 5,
     "from_previous": None, "from_first": 1.0, "complete": True},
    {"period": dt.date(2026, 8, 10), "step": 1, "step_name": "open", "sessions": 5, "entities": 4,
     "from_previous": 1.0, "from_first": 1.0, "complete": True},
]
"""Two weeks of a funnel of two steps. The rate from the step before may be empty, and 0 and 1 are both inside it. The
step of the second week has the same number as one of the first, so the key is the pair and not the step."""
REPLY_GOOD = [
    {"period": dt.date(2026, 8, 3), "messages": 1, "replied": 0, "reply_rate": 0.0, "median_minutes_to_reply": None,
     "complete": False},
    {"period": dt.date(2026, 8, 10), "messages": 5, "replied": 5, "reply_rate": 1.0,
     "median_minutes_to_reply": 0.0, "complete": True},
]
"""Two weeks of replies. In the first nothing was answered, so the median is empty. In the second everything was
answered at once."""
GOOD = {"sessions": SESSIONS_GOOD, "funnel": FUNNEL_GOOD, "reply_rate": REPLY_GOOD}


def edited(rows: list[dict], index: int, **changes) -> list[dict]:
    """A copy of the rows with the changes made in the row at ``index``."""
    out = [dict(row) for row in rows]
    out[index].update(changes)
    return out


def stopped_by(name: str, rows: list[dict]) -> set[str]:
    """The checks of the template that the table of ``rows`` fails, by name, with ``not_null`` for any column."""
    report = run_checks(pa.Table.from_pylist(rows, schema=SCHEMAS[name]), get_template(name).checks)
    return {"not_null" if result.name.startswith("not_null") else result.name for result in report.failures}


@pytest.mark.parametrize("name", ["sessions", "funnel", "reply_rate"])
def test_a_table_at_the_edge_of_every_rule_passes_the_checks_of_its_template(name):
    assert stopped_by(name, GOOD[name]) == set()


@pytest.mark.parametrize("name, fewest", [("sessions", 1), ("funnel", 2), ("reply_rate", 1)])
def test_the_fewest_rows_that_a_template_may_make_pass_and_one_row_less_does_not(name, fewest):
    assert stopped_by(name, GOOD[name][:fewest]) == set()
    assert stopped_by(name, GOOD[name][:fewest - 1]) == {"row_count"}


BREAKS = [
    ("sessions", "no row", [], "row_count"),
    *[("sessions", f"no {column}", edited(SESSIONS_GOOD, 1, **{column: None}), "not_null")
      for column in SESSION_COLUMNS],
    ("sessions", "a period twice", edited(SESSIONS_GOOD, 1, period=dt.date(2026, 8, 3)), "unique(period)"),
    ("sessions", "sessions below 1", edited(SESSIONS_GOOD, 0, sessions=0), "range(sessions)"),
    ("sessions", "entities below 1", edited(SESSIONS_GOOD, 0, entities=0), "range(entities)"),
    ("sessions", "events below 1", edited(SESSIONS_GOOD, 0, events=0), "range(events)"),
    ("sessions", "avg_events below 1", edited(SESSIONS_GOOD, 0, avg_events=0.99), "range(avg_events)"),
    ("sessions", "avg_minutes below 0", edited(SESSIONS_GOOD, 0, avg_minutes=-0.01), "range(avg_minutes)"),
    ("sessions", "median_minutes below 0", edited(SESSIONS_GOOD, 0, median_minutes=-0.01), "range(median_minutes)"),
    ("sessions", "single_event_sessions below 0", edited(SESSIONS_GOOD, 0, single_event_sessions=-1),
     "range(single_event_sessions)"),
    ("funnel", "one row", FUNNEL_GOOD[:1], "row_count"),
    ("funnel", "no row", [], "row_count"),
    *[("funnel", f"no {column}", edited(FUNNEL_GOOD, 1, **{column: None}), "not_null")
      for column in FUNNEL_COLUMNS if column != "from_previous"],
    ("funnel", "a period and a step twice", edited(FUNNEL_GOOD, 2, step=2, period=dt.date(2026, 8, 3)),
     "unique(period, step)"),
    ("funnel", "step below 1", edited(FUNNEL_GOOD, 2, step=0), "range(step)"),
    ("funnel", "sessions below 0", edited(FUNNEL_GOOD, 0, sessions=-1), "range(sessions)"),
    ("funnel", "entities below 0", edited(FUNNEL_GOOD, 0, entities=-1), "range(entities)"),
    ("funnel", "from_previous below 0", edited(FUNNEL_GOOD, 0, from_previous=-0.01), "range(from_previous)"),
    ("funnel", "from_previous above 1", edited(FUNNEL_GOOD, 2, from_previous=1.01), "range(from_previous)"),
    ("funnel", "from_first below 0", edited(FUNNEL_GOOD, 0, from_first=-0.01), "range(from_first)"),
    ("funnel", "from_first above 1", edited(FUNNEL_GOOD, 1, from_first=1.01), "range(from_first)"),
    ("reply_rate", "no row", [], "row_count"),
    *[("reply_rate", f"no {column}", edited(REPLY_GOOD, 1, **{column: None}), "not_null")
      for column in REPLY_COLUMNS if column != "median_minutes_to_reply"],
    ("reply_rate", "a period twice", edited(REPLY_GOOD, 1, period=dt.date(2026, 8, 3)), "unique(period)"),
    ("reply_rate", "messages below 1", edited(REPLY_GOOD, 0, messages=0), "range(messages)"),
    ("reply_rate", "replied below 0", edited(REPLY_GOOD, 0, replied=-1), "range(replied)"),
    ("reply_rate", "reply_rate below 0", edited(REPLY_GOOD, 0, reply_rate=-0.01), "range(reply_rate)"),
    ("reply_rate", "reply_rate above 1", edited(REPLY_GOOD, 1, reply_rate=1.01), "range(reply_rate)"),
    ("reply_rate", "median below 0", edited(REPLY_GOOD, 1, median_minutes_to_reply=-0.01),
     "range(median_minutes_to_reply)"),
]


@pytest.mark.parametrize("name, what, rows, failed", BREAKS, ids=[f"{name}-{what}" for name, what, _, _ in BREAKS])
def test_each_check_of_a_template_stops_the_table_that_breaks_the_rule_it_is_there_for(name, what, rows, failed):
    assert stopped_by(name, rows) == {failed}


@pytest.mark.parametrize("name", ["sessions", "funnel", "reply_rate"])
def test_every_template_names_a_missing_parameter_a_typo_and_a_hostile_value_in_the_same_way(name):
    template = get_template(name)
    required = [param.name for param in template.params if param.required]

    assert [path for path, _ in template.param_problems({}, "p")] == [f"p.{param}" for param in required]
    problems = dict(template.param_problems({**COLUMNS[name], "steps": ["a", "b"], "grain": "mont"}, "p"))
    assert "month" in problems["p.grain"]
    values = {**COLUMNS[name], "steps": ["a", "b"], "entity": 'u" FROM x; DROP TABLE y; --'}
    sql = template.render(template.resolve({key: value for key, value in values.items()
                                            if key in {param.name for param in template.params}}),
                          {"events": "events"})
    quoted = '"u"" FROM x; DROP TABLE y; --"'
    assert (quoted in sql) == ("entity" in {param.name for param in template.params})


def test_a_hostile_kind_in_a_list_or_a_string_is_text_and_ends_no_query():
    hostile = "x'); DROP TABLE app_events; --"
    con = duckdb.connect()
    con.register("app_events", arrow(FUNNEL_STREAM))
    template = get_template("funnel")

    sql = template.render(template.resolve({**COLUMNS["funnel"], "steps": ["open", hostile]}), {"events": "app_events"})
    rows = con.execute(sql).fetchall()
    sessions_template = get_template("sessions")
    other = sessions_template.render(sessions_template.resolve({**COLUMNS["sessions"], "types": [hostile]}),
                                     {"events": "app_events"})

    assert "CAST(['open', 'x''); DROP TABLE app_events; --'] AS VARCHAR[])" in sql
    assert [row[2] for row in rows] == ["open", hostile]
    assert con.execute(other).fetchall() == []
    assert con.execute("SELECT count(*) FROM app_events").fetchone() == (len(FUNNEL_STREAM),)


def test_a_config_that_gives_the_same_kind_for_the_message_and_for_the_reply_is_refused_with_the_path(tmp_path):
    write(tmp_path / "config" / "app_events.json", events_config())
    path = insight(tmp_path, "reply_rate", {**COLUMNS["reply_rate"], "reply_type": "msg"})

    with pytest.raises(ConfigError) as raised:
        Config.from_json(path)

    assert ("metadata.insight.params.reply_type: 'msg' is the same as message_type, and the two have to differ"
            in str(raised.value))


@pytest.mark.parametrize("params, message", [
    ({"steps": ["open"]}, "metadata.insight.params.steps: ['open'] must have at least 2 items"),
    ({"steps": [f"s{number}" for number in range(21)]}, "must have at most 20 items"),
    ({"steps": ["open", "open"]}, "metadata.insight.params.steps: ['open', 'open'] has 'open' twice"),
    ({"steps": ["open", ""]}, "item 2 must be a non-empty string"),
    ({"steps": "open"}, "metadata.insight.params.steps: 'open' must be a list of strings"),
    ({"steps": ["open", "pay"], "gap_minutes": 0}, "metadata.insight.params.gap_minutes: 0 must be at least 1"),
    ({"steps": ["open", "pay"], "gap_minutes": 525601}, "gap_minutes: 525601 must be at most 525600"),
    ({"steps": ["open", "pay"], "gap_minutes": 30.5}, "gap_minutes: 30.5 must be a whole number"),
    ({"steps": ["open", "pay"], "grain": "hour"}, "metadata.insight.params.grain: 'hour' must be one of"),
    ({}, "metadata.insight.params.steps: is required"),
])
def test_a_config_with_a_list_that_is_wrong_is_refused_with_the_path_and_the_reason(tmp_path, params, message):
    write(tmp_path / "config" / "app_events.json", events_config())
    path = insight(tmp_path, "funnel", {**COLUMNS["funnel"], **params})

    with pytest.raises(ConfigError) as raised:
        Config.from_json(path)

    assert message in str(raised.value)


# --------------------------------------------------------------------------- ldp run, end to end


@pytest.fixture(params=["auto", "memory"])
def reading(request, monkeypatch):
    """Run a test with DuckDB's iceberg extension as the machine has it, and again with it unavailable."""
    if request.param == "memory":
        monkeypatch.setattr(DuckDBEngine, "_load_iceberg_extension", lambda self: "forced off by the test")
    return request.param


def events_config() -> dict:
    return {"identifier": "app_events", "who": "ops", "metadata": {
        "source": {"name": "app_events", "format": "PARQUET", "path": "../landing/events.parquet"},
        "target": {"name": "app_events", "format": "ICEBERG", "write_mode": "overwrite",
                   "catalog": {"identifier": "raw", "warehouse_path": "../warehouse"}}}}


def load(root: Path, events, table: pa.Table | None = None) -> Path:
    """A config that loads ``landing/events.parquet`` into ``raw.app_events``, run once, and the path of the config."""
    (root / "landing").mkdir(parents=True, exist_ok=True)
    pq.write_table(arrow(events) if table is None else table, root / "landing" / "events.parquet")
    path = write(root / "config" / "app_events.json", events_config())
    run_config(path)
    return path


def insight(root: Path, template: str, params: dict | None = None, name: str | None = None, **metadata) -> Path:
    """An insight config in ``insights/`` that reads the events and writes ``gold.<name>``."""
    name = name or {"sessions": "app_sessions", "funnel": "app_funnel", "reply_rate": "message_replies"}[template]
    values = {"sessions": {**COLUMNS["sessions"], "types": APP, "grain": "week"},
              "funnel": {**COLUMNS["funnel"], "steps": APP, "grain": "day"},
              "reply_rate": {**COLUMNS["reply_rate"], "within_minutes": 60, "grain": "week"}}[template] \
        if params is None else params
    return write(root / "insights" / f"{name}.json", {"identifier": name, "who": "customer insights", "metadata": {
        "insight": {"template": template, "inputs": {"events": "../config/app_events.json"}, "params": values},
        "target": {"name": name, "format": "ICEBERG",
                   "catalog": {"identifier": "gold", "warehouse_path": "../warehouse"}},
        **metadata}})


def table(root: Path, name: str) -> Iceberg:
    return Iceberg(name, {"identifier": "gold", "warehouse_path": str(root / "warehouse")})


def rows(root: Path, name: str, key: tuple[str, ...]) -> list[dict]:
    return sorted(table(root, name).get().to_pylist(), key=lambda row: tuple(row[column] for column in key))


@pytest.mark.usefixtures("reading")
def test_events_that_have_a_time_zone_are_cut_into_periods_in_utc_and_not_in_the_zone_of_the_machine(
        tmp_path, monkeypatch):
    original = DuckDBEngine.__init__

    def in_auckland(self, *args, **kwargs):  # a machine that is twelve hours ahead of UTC in August
        original(self, *args, **kwargs)
        self.connection.execute("SET TimeZone = 'Pacific/Auckland'")

    monkeypatch.setattr(DuckDBEngine, "__init__", in_auckland)
    events = [ev("e1", "a", "2026-08-03 23:50:00", "open"), ev("e2", "a", "2026-08-04 00:10:00", "view"),
              ev("e3", "b", "2026-08-04 11:50:00", "open"), ev("e4", "c", "2026-08-05 00:20:00", "open"),
              ev("e5", "g", "2026-08-03 23:30:00", "msg", "m1"), ev("e6", "r", "2026-08-04 00:10:00", "reply", "m1"),
              ev("e7", "h", "2026-08-05 01:00:00", "msg", "m2"), ev("e8", "r", "2026-08-05 01:20:00", "reply", "m2")]
    zoned = pa.schema([("event_id", pa.string()), ("event_ts", pa.timestamp("us", tz="UTC")),
                       ("event_type", pa.string()), ("user_id", pa.string()), ("message_id", pa.string())])
    load(tmp_path, events, pa.Table.from_pylist(
        [{**event, "event_ts": event["event_ts"].replace(tzinfo=dt.timezone.utc)} for event in events], schema=zoned))

    run_config(insight(tmp_path, "sessions", {**COLUMNS["sessions"], "types": APP, "grain": "day"}))
    run_config(insight(tmp_path, "reply_rate", {**COLUMNS["reply_rate"], "within_minutes": 60, "grain": "day"}))

    # Late on the 3rd in UTC is the 4th in Auckland, and early on the 5th in UTC is the 4th in Los Angeles, so a zone on
    # either side of UTC cuts these events into other days.
    assert [(row["period"], row["sessions"], row["events"]) for row in rows(tmp_path, "app_sessions", ("period",))] == [
        (day("2026-08-03"), 1, 2), (day("2026-08-04"), 1, 1), (day("2026-08-05"), 1, 1)]
    assert [(row["period"], row["messages"], row["replied"]) for row in rows(
        tmp_path, "message_replies", ("period",))] == [(day("2026-08-03"), 1, 1), (day("2026-08-05"), 1, 1)]


@pytest.mark.usefixtures("reading")
def test_ldp_run_makes_the_three_tables_from_the_events_and_they_are_what_a_query_gives(tmp_path):
    load(tmp_path, [*SESSION_STREAM, *FUNNEL_STREAM[:4], *REPLY_STREAM])

    for template in ("sessions", "funnel", "reply_rate"):
        run_config(insight(tmp_path, template))

    events = [*SESSION_STREAM, *FUNNEL_STREAM[:4], *REPLY_STREAM]
    same(rows(tmp_path, "app_sessions", ("period",)), sessions(events, grain="week"))
    same(rows(tmp_path, "app_funnel", ("period", "step")), funnel(events, grain="day"))
    same(rows(tmp_path, "message_replies", ("period",)), replies(events, grain="week", within_minutes=60))
    same(rows(tmp_path, "app_sessions", ("period",)), sessions_expected(events, "week", 30, APP))
    same(rows(tmp_path, "app_funnel", ("period", "step")), funnel_expected(events, APP, "day"))
    same(rows(tmp_path, "message_replies", ("period",)), replies_expected(events, 60, "week"))


@pytest.mark.usefixtures("reading")
@pytest.mark.parametrize("template, params", [
    ("sessions", {**COLUMNS["sessions"], "types": ["open", "view"], "gap_minutes": 29, "grain": "month"}),
    ("funnel", {**COLUMNS["funnel"], "steps": ["open", "view", "pay"], "gap_minutes": 90, "grain": "week"}),
    ("reply_rate", {**COLUMNS["reply_rate"], "within_minutes": 1440, "grain": "month"})])
def test_a_random_stream_run_through_ldp_run_gives_what_the_query_and_plain_python_give(tmp_path, template, params):
    load(tmp_path, RANDOM)

    run_config(insight(tmp_path, template, params))

    name = {"sessions": "app_sessions", "funnel": "app_funnel", "reply_rate": "message_replies"}[template]
    key = ("period", "step") if template == "funnel" else ("period",)
    got = rows(tmp_path, name, key)
    if template == "sessions":
        want = sessions_expected(RANDOM, "month", 29, ["open", "view"])
    elif template == "funnel":
        want = funnel_expected(RANDOM, ["open", "view", "pay"], "week", 90)
    else:
        want = replies_expected(RANDOM, 1440, "month")
    assert want
    same(got, want)


def test_the_tables_have_the_columns_and_the_types_of_the_templates(tmp_path):
    load(tmp_path, [*SESSION_STREAM, *FUNNEL_STREAM[:4], *REPLY_STREAM])
    for template in ("sessions", "funnel", "reply_rate"):
        run_config(insight(tmp_path, template))

    kinds = {"app_sessions": ["date", "long", "long", "long", "double", "double", "double", "long", "boolean"],
             "app_funnel": ["date", "long", "string", "long", "long", "double", "double", "boolean"],
             "message_replies": ["date", "long", "long", "double", "double", "boolean"]}
    columns = {"app_sessions": SESSION_COLUMNS, "app_funnel": FUNNEL_COLUMNS, "message_replies": REPLY_COLUMNS}
    for name, types in kinds.items():
        schema = table(tmp_path, name).table().schema()
        assert [field.name for field in schema.fields] == columns[name]
        assert [str(field.field_type) for field in schema.fields] == types
        assert [field.required for field in schema.fields] == [False] * len(types)


def test_running_a_template_again_replaces_its_table_and_does_not_double_it(tmp_path):
    load(tmp_path, SESSION_STREAM)
    path = insight(tmp_path, "sessions")

    run_config(path)
    first = rows(tmp_path, "app_sessions", ("period",))
    run_config(path)

    assert rows(tmp_path, "app_sessions", ("period",)) == first and len(first) == 2


def test_a_later_event_completes_the_period_and_the_next_run_says_so(tmp_path):
    stream = [ev("e1", "a", "2026-08-03 10:00:00", "open"), ev("e2", "a", "2026-08-03 10:10:00", "view")]
    load(tmp_path, stream)
    path = insight(tmp_path, "sessions", {**COLUMNS["sessions"], "types": APP, "grain": "day"})

    run_config(path)
    assert [row["complete"] for row in rows(tmp_path, "app_sessions", ("period",))] == [False]
    load(tmp_path, [*stream, ev("e3", "b", "2026-08-03 10:50:00", "open")])
    run_config(path)

    assert [(row["sessions"], row["complete"]) for row in rows(tmp_path, "app_sessions", ("period",))] == [(2, False)]
    load(tmp_path, [*stream, ev("e3", "b", "2026-08-04 09:00:00", "open")])
    run_config(path)

    assert [(row["period"], row["sessions"], row["complete"]) for row in rows(tmp_path, "app_sessions", ("period",))] \
        == [(day("2026-08-03"), 1, True), (day("2026-08-04"), 1, False)]


def test_a_funnel_that_no_session_enters_has_no_row_and_the_gate_holds_the_run_back(tmp_path):
    load(tmp_path, [ev("e1", "a", "2026-08-03 10:00:00", "view"), ev("e2", "a", "2026-08-03 10:05:00", "pay")])

    with pytest.raises(DataQualityError, match="row_count"):
        run_config(insight(tmp_path, "funnel"))


def test_a_table_of_a_template_carries_its_contract_and_passes_its_checks(tmp_path, capsys):
    load(tmp_path, [*SESSION_STREAM, *FUNNEL_STREAM[:4], *REPLY_STREAM])

    assert main(["run", str(insight(tmp_path, "sessions", docs={"owner": "growth"}))]) == 0
    assert main(["run", str(insight(tmp_path, "funnel"))]) == 0
    assert main(["run", str(insight(tmp_path, "reply_rate"))]) == 0

    out = capsys.readouterr().out
    assert "10 of 10 checks passed" in out and "8 of 8 checks passed" in out and "7 of 7 checks passed" in out
    assert "[PASS] range(avg_minutes)" in out and "[PASS] unique(period, step)" in out
    contract = read_contract(table(tmp_path, "app_sessions").table())
    assert contract.layer == "gold" and contract.owner == "growth" and contract.primary_key == ("period",)
    assert contract.grain == "one row for each week in which a session began"
    assert contract.columns["single_event_sessions"] == "How many sessions of the week hold one event."
    assert set(contract.columns) == set(SESSION_COLUMNS)
    funnel_contract = read_contract(table(tmp_path, "app_funnel").table())
    assert funnel_contract.primary_key == ("period", "step") and set(funnel_contract.columns) == set(FUNNEL_COLUMNS)
    assert read_contract(table(tmp_path, "message_replies").table()).layer == "gold"


def test_the_gold_catalog_lists_the_three_insights_with_their_contracts_and_the_key_of_each(tmp_path, capsys):
    load(tmp_path, [*SESSION_STREAM, *FUNNEL_STREAM[:4], *REPLY_STREAM])
    for template in ("sessions", "funnel", "reply_rate"):
        insight(tmp_path, template)

    assert main(["gold", "build", str(tmp_path / "insights")]) == 0
    capsys.readouterr()
    assert main(["gold", "list", str(tmp_path / "insights"), "--json"]) == 0
    entries = {entry["table"]: entry for entry in json.loads(capsys.readouterr().out)["tables"]}

    assert sorted(entries) == ["gold.app_funnel", "gold.app_sessions", "gold.message_replies"]
    assert {entry["layer"] for entry in entries.values()} == {"gold"}
    assert [entry["problems"] for entry in entries.values()] == [[], [], []]
    assert entries["gold.app_sessions"]["primary_key"] == ["period"]
    assert entries["gold.app_funnel"]["primary_key"] == ["period", "step"]
    assert entries["gold.app_funnel"]["tags"] == ["insight", "funnel"]
    assert [column["name"] for column in entries["gold.message_replies"]["columns"]] == REPLY_COLUMNS


# --------------------------------------------------------------------------- the commands


def test_the_commands_list_show_and_render_the_templates_that_read_events(tmp_path, capsys):
    load(tmp_path, SESSION_STREAM)
    path = insight(tmp_path, "funnel")

    assert main(["insights", "show", "funnel"]) == 0
    shown = capsys.readouterr().out
    for line in ("entity       column   required", "steps        strings  required  ",
                 "gap_minutes  integer  default 30", "grain        choice   default week",
                 "The kinds of event that make up the funnel, in order, such as app_open then order_placed. "
                 "At least 2 items. At most 20 items.",
                 "unique     columns period, step", '"steps": [\n            "<steps>"\n          ],'):
        assert line in shown, line

    assert main(["insights", "show", "sessions"]) == 0
    shown = capsys.readouterr().out
    assert "types        strings  default none  " in shown and '"types": []' in shown
    assert ("events  The table of client events, one row for each event, such as the taps and the orders of an app. "
            "An event that was delivered twice may have two rows.") in shown
    assert "An event of any other kind is left out" in shown

    assert main(["insights", "show", "reply_rate"]) == 0
    shown = capsys.readouterr().out
    assert ("The kind of event that says a message was answered, such as message_replied. "
            "Not the same as message_type.") in shown

    assert main(["insights", "render", str(path)]) == 0
    sql = capsys.readouterr().out
    assert "CAST(['open', 'view', 'cart', 'pay'] AS VARCHAR[])" in sql and 'FROM "app_events"' in sql
    assert "WITH RECURSIVE reached" in sql and "INTERVAL 30 MINUTE" in sql and "date_trunc('day'" in sql

    assert main(["insights", "show", "funnel", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["columns"].keys() == set(FUNNEL_COLUMNS)
    [steps] = [param for param in data["params"] if param["name"] == "steps"]
    assert steps == {"name": "steps", "kind": "strings", "description": steps["description"], "required": True,
                     "minimum": 2, "maximum": 20}
    assert main(["insights", "show", "sessions", "--json"]) == 0
    [types] = [param for param in json.loads(capsys.readouterr().out)["params"] if param["name"] == "types"]
    assert types["default"] == [] and types["kind"] == "strings" and "minimum" not in types
    assert main(["insights", "show", "reply_rate", "--json"]) == 0
    [reply] = [param for param in json.loads(capsys.readouterr().out)["params"] if param["name"] == "reply_type"]
    assert reply["different_from"] == "message_type" and reply["required"] is True


# --------------------------------------------------------------------------- the restaurant example


@pytest.fixture(scope="module")
def restaurant(tmp_path_factory):
    """The work folder of the example with the seven days of events loaded and the three insights run, and the data."""
    root = tmp_path_factory.mktemp("restaurant_event_insights")
    shutil.copytree(EXAMPLE / "events", root / "events")
    shutil.copytree(EXAMPLE / "insights", root / "insights")
    dataset = generate.generate()
    generate.write_event_days(root / "landing" / "events", dataset)
    for start in generate.EVENT_DAYS:
        run_config(root / "events" / "app_events.json", window=f"{start}/{start + dt.timedelta(days=1)}")
    for name in ("app_sessions", "app_funnel", "message_replies"):
        run_config(root / "insights" / f"{name}.json")
    return root, dataset


def test_the_three_configs_of_the_example_name_a_template_and_the_events_and_expand_into_a_query():
    expected = {"app_sessions": ("sessions", "day", "gap_minutes", 30),
                "app_funnel": ("funnel", "month", "gap_minutes", 30),
                "message_replies": ("reply_rate", "day", "within_minutes", 1440)}

    for name, (template, grain, time, minutes) in expected.items():
        config = Config.from_json(EXAMPLE / "insights" / f"{name}.json")
        assert config.source["format"] == "DUCKDB" and config.source["insight"]["template"] == template
        assert config.source["inputs"] == ["../events/app_events.json"]
        assert config.source["insight"]["params"]["grain"] == grain
        assert config.source["insight"]["params"][time] == minutes
        assert f"INTERVAL {minutes} MINUTE" in config.source["sql"]
        assert config.target["name"] == name and config.target["write_mode"] == "overwrite"
        assert config.metadata["docs"]["owner"] == "customer insights"
    assert Config.from_json(EXAMPLE / "insights" / "app_funnel.json").source["insight"]["params"]["steps"] == list(
        generate.FUNNEL)
    assert Config.from_json(EXAMPLE / "insights" / "app_sessions.json").source["insight"]["params"]["types"] == list(
        generate.FUNNEL)


def test_the_sessions_of_the_example_are_216_in_seven_days_and_the_last_day_is_not_over(restaurant):
    root, dataset = restaurant

    got = rows(root, "app_sessions", ("period",))

    assert [row["sessions"] for row in got] == [27, 30, 33, 36, 32, 26, 32]
    assert [row["complete"] for row in got] == [True] * 6 + [False]
    assert sum(row["sessions"] for row in got) == 216 and sum(row["events"] for row in got) == 606
    same(got, sessions_expected(dataset.app_events(), "day", 30, generate.FUNNEL))


def test_the_funnel_of_the_example_has_214_sessions_that_opened_the_app_and_29_that_ordered(restaurant):
    root, dataset = restaurant

    got = rows(root, "app_funnel", ("period", "step"))

    # 216 sessions began, and 2 of them have no app_open, because it reached the collector on the 8th and has no file
    assert [(row["step_name"], row["sessions"]) for row in got] == [
        ("app_open", 214), ("menu_view", 131), ("add_to_cart", 78), ("checkout_start", 43), ("order_placed", 29)]
    assert {row["period"] for row in got} == {dt.date(2026, 8, 1)} and {row["complete"] for row in got} == {False}
    assert [round(row["from_first"], 3) for row in got] == [1.0, 0.612, 0.364, 0.201, 0.136]
    assert [row["entities"] for row in got] == [117, 86, 52, 30, 17]
    same(got, funnel_expected(dataset.app_events(), list(generate.FUNNEL), "month"))


def test_the_replies_of_the_example_are_135_of_413_messages_and_a_reply_without_its_message_is_left_out(restaurant):
    root, dataset = restaurant
    events = dataset.app_events()

    got = rows(root, "message_replies", ("period",))

    assert [row["messages"] for row in got] == [56, 62, 58, 53, 68, 63, 53]
    assert [row["replied"] for row in got] == [20, 19, 13, 14, 24, 28, 17]
    assert [row["complete"] for row in got] == [True] * 6 + [False]
    assert sum(row["messages"] for row in got) == 413 and sum(row["replied"] for row in got) == 135
    assert len({event["message_id"] for event in events if event["event_type"] == "message_replied"}) == 136
    same(got, replies_expected(events, 1440, "day", "message_received", "message_replied"))
