"""The ``churn_training`` template, which makes a training set for churn with a train and a test split.

A row is an entity that was active in one period and the point in time at the start of the next, with what was known
about the entity before that point, whether it came back in the period that starts there, and the split it belongs to.
The rows of every table are worked out again in plain Python, one entity and one period at a time, with the split taken
from ``hashlib`` and not from DuckDB, and compared, never with the SQL that makes them, so a mistake in the SQL shows.
Small streams with their rows written by hand pin each rule, and a seeded random stream is compared with the Python
answer for each grain, each threshold and each split, straight through DuckDB so that it is fast. The rules that hold
through time are checked by changing the events and comparing the tables. What happens from the point in time on never
changes a feature, and later events add rows and never change a row that was there. A table that comes out of
``ldp run`` is read back, pinned as a dataset and exported. The restaurant example's own config runs on the generator's
orders with no dbt. Where DuckDB's iceberg extension is not installed the tables are registered in memory, which gives
the same rows, so no test needs it.
"""

import datetime as dt
import hashlib
import json
import random
import re
import shutil
from collections import Counter, defaultdict
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from local_data_platform import Config, datasets
from local_data_platform.cli import main
from local_data_platform.contracts import read_contract
from local_data_platform.engine.duckdb import DuckDBEngine
from local_data_platform.etl import run_config
from local_data_platform.exceptions import DataQualityError
from local_data_platform.format.iceberg import Iceberg
from local_data_platform.insights import builtin, get_template, template_names
from local_data_platform.quality.runner import run_checks
from tests.support import load_example_module

duckdb = pytest.importorskip("duckdb")

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "restaurant"
generate = load_example_module("restaurant_generate_training", EXAMPLE / "generate.py")

GRAINS = ["day", "week", "month", "quarter", "year"]
COLUMNS = ["as_of", "entity", "events_last_period", "events_total", "active_periods", "periods_since_first",
           "days_since_last_event", "split", "churned"]
LABEL = "churned"
NAME = "churn_training"
SUMMARY = ("For each entity that was active in a period, what was known about it then, whether it was active in the "
           "next period, and which split it belongs to.")


def at(text: str) -> dt.datetime:
    return dt.datetime.fromisoformat(text)


def midnight(day: dt.date) -> dt.datetime:
    return dt.datetime.combine(day, dt.time())


def day(text: str) -> dt.date:
    return dt.date.fromisoformat(text)


def write(path: Path, content) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content if isinstance(content, str) else json.dumps(content, indent=2))
    return path


def placed(events) -> list[tuple]:
    """``(entity, moment)`` for each ``(entity, text)`` of the small streams below, with ``None`` for no time."""
    return [(entity, at(text) if text else None) for entity, text in events]


# --------------------------------------------------------------------------- the answers, worked out in Python


def period_of(moment: dt.datetime, grain: str) -> dt.date:
    date = moment.date()
    return {"day": date, "week": date - dt.timedelta(days=date.weekday()), "month": date.replace(day=1),
            "quarter": date.replace(month=(date.month - 1) // 3 * 3 + 1, day=1),
            "year": date.replace(month=1, day=1)}[grain]


def step(period: dt.date, grain: str, count: int = 1) -> dt.date:
    """The period that is ``count`` periods after this one, or before it when ``count`` is negative."""
    if grain == "day":
        return period + dt.timedelta(days=count)
    if grain == "week":
        return period + dt.timedelta(weeks=count)
    months = period.year * 12 + period.month - 1 + {"month": 1, "quarter": 3, "year": 12}[grain] * count
    return dt.date(months // 12, months % 12 + 1, 1)


def calendar(first: dt.date, last: dt.date, grain: str) -> list[dt.date]:
    periods = [first]
    while periods[-1] < last:
        periods.append(step(periods[-1], grain))
    return periods


def periods_between(first: dt.date, later: dt.date, grain: str) -> int:
    count = 0
    while first < later:
        first = step(first, grain)
        count += 1
    return count


def bucket(seed: str, entity) -> int:
    """The number from 0 to 99 of an entity, from the md5 of ``seed:entity`` read as DuckDB reads its low half.

    The low half of the 16 bytes of the digest, as a little endian number, is what ``md5_number_lower`` gives on every
    DuckDB from 1.1.0 to 2.0.1, and the entity is the text that ``CAST(entity AS VARCHAR)`` gives.
    """
    digest = hashlib.md5(f"{seed}:{entity}".encode("utf-8")).digest()
    return int.from_bytes(digest[8:16], "little") % 100


def training_expected(events, grain: str, min_events: int = 1, test_percent: int = 20, seed: str = "ldp") -> list[dict]:
    """The rows of the template for ``(entity, moment)`` events, in the order of the template.

    An event with no entity or no time is not one. For each period that is neither the first nor the latest of the
    events, each entity that had ``min_events`` events in the period before it has a row, with what the events before
    the period say about it and whether it had that many in the period itself.
    """
    counts: Counter = Counter()
    last_day: dict = {}
    for entity, moment in events:
        if entity is not None and moment is not None:
            key = (period_of(moment, grain), entity)
            counts[key] += 1
            last_day[key] = max(last_day.get(key, moment.date()), moment.date())
    if not counts:
        return []
    periods = {period for period, _ in counts}
    out = []
    for as_of in calendar(min(periods), max(periods), grain)[1:-1]:
        before = step(as_of, grain, -1)
        for entity in sorted(entity for (period, entity), number in counts.items()
                             if period == before and number >= min_events):
            mine = {period: number for (period, who), number in counts.items() if who == entity and period < as_of}
            out.append({
                "as_of": as_of, "entity": entity, "events_last_period": counts[(before, entity)],
                "events_total": sum(mine.values()),
                "active_periods": sum(1 for number in mine.values() if number >= min_events),
                "periods_since_first": periods_between(min(mine), as_of, grain),
                "days_since_last_event": (as_of - last_day[(before, entity)]).days,
                "split": "test" if bucket(seed, entity) < test_percent else "train",
                "churned": 0 if counts.get((as_of, entity), 0) >= min_events else 1})
    return out


# --------------------------------------------------------------------------- running the template


SCHEMA = pa.schema([("user_id", pa.string()), ("ts", pa.timestamp("us"))])


def arrow(events) -> pa.Table:
    return pa.Table.from_pylist([{"user_id": entity, "ts": moment} for entity, moment in events], schema=SCHEMA)


def answer(events, table: pa.Table | None = None, template_name: str = NAME, **params) -> list[dict]:
    """The rows of a template over the events, straight through DuckDB, as dicts in the order of the template."""
    template = get_template(template_name)
    sql = template.render(template.resolve({"entity": "user_id", "time": "ts", **params}), {"events": "app_events"})
    con = duckdb.connect()
    con.register("app_events", arrow(events) if table is None else table)
    cursor = con.execute(sql)
    names = [column[0] for column in cursor.description]
    return [dict(zip(names, row)) for row in cursor.fetchall()]


def known(rows: list[dict], as_of: dt.date) -> list[dict]:
    """The rows of one point in time without the label, which is what the features say."""
    return [{key: value for key, value in row.items() if key != LABEL} for row in rows if row["as_of"] == as_of]


def splits(rows: list[dict]) -> dict:
    return {row["entity"]: row["split"] for row in rows}


# --------------------------------------------------------------------------- the streams


MARCH = [("a", "2026-01-03 10:00:00"), ("a", "2026-02-03 11:00:00"), ("b", "2026-02-04 09:00:00"),
         ("a", "2026-04-01 08:00:00"), ("b", "2026-05-01 08:00:00"), (None, "2026-03-06 12:00:00"),
         ("c", None)]
"""Seven events. The sixth has no entity and the seventh has no time, so neither can be placed, and March has no event
that can, so March is a month in which nothing happened. ``a`` is there in January, February and April, and ``b`` in
February and May."""

EDGE = [("a", "2026-01-31 23:59:59"), ("a", "2026-02-01 00:00:00"), ("b", "2026-01-15 12:00:00"),
        ("b", "2026-03-01 00:00:00")]
"""One event a second before February and one at the very start of it. The first is known at the point in time and the
second is what the label is made from. ``b`` is there in January and in March."""

REGULAR = [("a", "2026-01-05 09:00:00"), ("a", "2026-01-10 09:00:00"), ("a", "2026-01-20 09:00:00"),
           ("a", "2026-02-15 09:00:00"),
           ("a", "2026-03-04 09:00:00"), ("a", "2026-03-27 18:30:00"),
           ("a", "2026-04-09 09:00:00"),
           ("b", "2026-05-02 09:00:00")]
"""Entity ``a`` has three events in January, one in February, two in March and one in April, and ``b`` has one in May,
so that April is not the latest month."""


def entry(as_of: str, entity, last: int, total: int, active: int, since: int, days: int, split: str,
          churned: int) -> dict:
    return {"as_of": day(as_of), "entity": entity, "events_last_period": last, "events_total": total,
            "active_periods": active, "periods_since_first": since, "days_since_last_event": days, "split": split,
            LABEL: churned}


ENTITIES = [f"u{number}" for number in range(60)]
MONTHS = [(2024, 8), (2024, 11), (2025, 2), (2025, 5), (2025, 11), (2025, 12), (2026, 1), (2026, 2), (2026, 4),
          (2026, 5), (2026, 6), (2026, 7)]


def random_events(seed: int = 5, count: int = 1500) -> list[tuple]:
    """Events of 60 entities in 12 months of three years, with no event in March 2026 or in the third quarter of 2025,
    and a few that have no entity or no time. The seed makes them the same on every machine."""
    rng = random.Random(seed)
    events = []
    for _ in range(count):
        year, month = rng.choice(MONTHS)
        moment = None if rng.random() < 0.02 else dt.datetime(year, month, rng.randint(1, 28), rng.randint(0, 23),
                                                              rng.randint(0, 59))
        events.append((None if rng.random() < 0.04 else rng.choice(ENTITIES), moment))
    return events


RANDOM = random_events()


def test_the_random_stream_has_what_the_tests_need_in_it():
    assert any(entity is None for entity, _ in RANDOM) and any(moment is None for _, moment in RANDOM)
    months = {period_of(moment, "month") for entity, moment in RANDOM if entity is not None and moment is not None}
    assert dt.date(2026, 3, 1) not in months and len(months) == 12
    for grain in GRAINS[:4]:
        rows = answer(RANDOM, grain=grain)
        assert rows, grain
        assert {row[LABEL] for row in rows} == {0, 1} and {row["split"] for row in rows} == {"train", "test"}
    assert answer(RANDOM, grain="month", min_events=3) and answer(RANDOM, grain="year")
    points = {row["as_of"] for row in answer(RANDOM, grain="month")}
    assert day("2026-03-01") in points and day("2026-04-01") not in points  # nobody was active in March
    assert len({row["entity"] for row in answer(RANDOM, grain="month")}) == 60


# --------------------------------------------------------------------------- the rows, by hand


def test_each_row_is_an_entity_that_was_active_the_period_before_with_what_it_did_then_and_whether_it_came_back():
    got = answer(placed(MARCH), grain="month", test_percent=62)

    assert got == [
        entry("2026-02-01", "a", 1, 1, 1, 1, 29, "train", 0),
        entry("2026-03-01", "a", 1, 2, 2, 2, 26, "train", 1),
        entry("2026-03-01", "b", 1, 1, 1, 1, 25, "test", 1)]
    assert got == training_expected(placed(MARCH), "month", 1, 62)


def test_the_first_and_the_latest_period_have_no_row_and_nobody_is_active_the_period_after_one_with_no_event():
    rows = answer(placed(MARCH), grain="month")

    assert {row["as_of"] for row in rows} == {day("2026-02-01"), day("2026-03-01")}  # not January, May or April
    assert [row["entity"] for row in rows if row["as_of"] == day("2026-03-01")] == ["a", "b"]  # all churned
    assert [row[LABEL] for row in rows if row["as_of"] == day("2026-03-01")] == [1, 1]


def test_an_event_at_the_start_of_the_period_is_what_the_label_is_made_from_and_one_second_before_it_is_known():
    got = answer(placed(EDGE), grain="month")

    assert got == [entry("2026-02-01", "a", 1, 1, 1, 1, 1, "train", 0),
                   entry("2026-02-01", "b", 1, 1, 1, 1, 17, "train", 1)]


def test_an_entity_that_has_too_few_events_in_a_period_is_not_active_in_it_but_its_events_still_count_for_later_rows():
    two = answer(placed(REGULAR), grain="month", min_events=2)
    one = answer(placed(REGULAR), grain="month", min_events=1)

    assert two == [entry("2026-02-01", "a", 3, 3, 1, 1, 12, "train", 1),
                   entry("2026-04-01", "a", 2, 6, 2, 3, 5, "train", 1)]  # none for March, a had one event in February
    assert one == [entry("2026-02-01", "a", 3, 3, 1, 1, 12, "train", 0),
                   entry("2026-03-01", "a", 1, 4, 2, 2, 14, "train", 0),
                   entry("2026-04-01", "a", 2, 6, 3, 3, 5, "train", 0)]
    assert two == training_expected(placed(REGULAR), "month", 2) and one == training_expected(placed(REGULAR), "month")


def test_the_label_is_whether_the_entity_has_the_threshold_in_the_period_itself_and_not_whether_it_has_an_event():
    rows = answer(placed(REGULAR), grain="month", min_events=2)

    assert [(row["as_of"], row[LABEL]) for row in rows] == [(day("2026-02-01"), 1), (day("2026-04-01"), 1)]
    # a has one event in February and one in April, so it is not active in either, though it did something


def test_events_with_no_entity_or_no_time_make_no_row_and_no_events_make_none_either():
    assert answer([]) == [] and answer(placed([(None, "2026-01-03 10:00:00"), ("a", None)])) == []
    assert answer(placed([("a", "2026-01-03 10:00:00")])) == []
    assert answer(placed([("a", "2026-01-03 10:00:00"), ("a", "2026-02-03 10:00:00")])) == []  # two periods


def test_the_empty_text_is_an_entity_and_a_null_is_not():
    rows = answer(placed([("", "2026-01-03 10:00:00"), (None, "2026-01-04 10:00:00"), ("", "2026-03-05 10:00:00")]),
                  grain="month")

    assert [(row["as_of"], row["entity"], row[LABEL]) for row in rows] == [(day("2026-02-01"), "", 1)]


@pytest.mark.parametrize("grain, first, second, days", [
    ("day", "2026-02-27 23:30:00", "2026-02-28 00:10:00", 1),
    ("week", "2026-08-02 20:00:00", "2026-08-03 08:00:00", 1),
    ("month", "2026-02-28 12:00:00", "2026-03-01 12:00:00", 1),
    ("quarter", "2026-03-31 12:00:00", "2026-04-01 12:00:00", 1),
    ("year", "2025-12-31 12:00:00", "2026-01-01 12:00:00", 1)])
def test_two_events_on_either_side_of_the_edge_of_a_period_are_in_two_periods_for_every_grain(
        grain, first, second, days):
    point = period_of(at(second), grain)
    later = midnight(step(point, grain, 2)) + dt.timedelta(hours=1)  # keeps the period of the second from being last
    events = placed([("a", first), ("a", second), ("b", first), ("c", first)]) + [("z", later)]
    rows = answer(events, grain=grain)

    assert rows == training_expected(events, grain)
    mine = [row for row in rows if row["as_of"] == point]
    assert [(item["entity"], item["events_last_period"], item[LABEL]) for item in mine] == [
        ("a", 1, 0), ("b", 1, 1), ("c", 1, 1)]
    assert {row["days_since_last_event"] for row in mine} == {days}


# --------------------------------------------------------------------------- the rows, for a random stream


@pytest.mark.parametrize("seed, test_percent", [("ldp", 20), ("2026-q1", 50), ("caf\u00e9 \u65e5\u672c", 99)])
@pytest.mark.parametrize("min_events", [1, 2, 3])
@pytest.mark.parametrize("grain", GRAINS)
def test_the_table_for_every_grain_threshold_and_split_is_what_plain_python_gives(
        grain, min_events, test_percent, seed):
    got = answer(RANDOM, grain=grain, min_events=min_events, test_percent=test_percent, seed=seed)

    want = training_expected(RANDOM, grain, min_events, test_percent, seed)
    assert got == want
    assert all(list(item) == COLUMNS for item in got[:3])


def test_the_defaults_are_a_month_of_one_event_a_test_split_of_20_percent_and_the_seed_ldp():
    assert answer(RANDOM) == training_expected(RANDOM, "month", 1, 20, "ldp")
    assert answer(RANDOM) == answer(RANDOM, grain="month", min_events=1, test_percent=20, seed="ldp")


def test_the_rows_come_in_the_order_of_the_point_in_time_and_then_the_entity_and_each_pair_is_there_once():
    rows = answer(RANDOM, grain="week")

    keys = [(row["as_of"], row["entity"]) for row in rows]
    assert keys == sorted(keys) and len(set(keys)) == len(keys) > 100


def test_the_features_are_whole_numbers_that_are_never_below_one():
    for grain in ("week", "month"):
        for row in answer(RANDOM, grain=grain, min_events=2):
            assert all(isinstance(row[column], int) for column in COLUMNS[2:7] + [LABEL])
            assert row["events_total"] >= row["events_last_period"] >= 2
            assert 1 <= row["active_periods"] <= row["periods_since_first"]
            assert row["days_since_last_event"] >= 1


# --------------------------------------------------------------------------- no leakage


def with_a_different_future(events, as_of: dt.date, grain: str, seed: int) -> list[tuple]:
    """The events before ``as_of`` as they were, and other events from it on.

    The new events lie in the three periods that start at ``as_of``, and one of them is in the period after it, so that
    ``as_of`` is not the latest period of the events and still has its rows.
    """
    rng = random.Random(seed)
    cut = midnight(as_of)
    kept = [(entity, moment) for entity, moment in events if moment is None or moment < cut]
    days = (step(as_of, grain, 3) - as_of).days
    future = [(rng.choice(ENTITIES), cut + dt.timedelta(days=rng.randrange(days), hours=rng.randrange(24)))
              for _ in range(200)]
    future.append((ENTITIES[0], midnight(step(as_of, grain, 1)) + dt.timedelta(hours=5)))
    return kept + future


@pytest.mark.parametrize("grain", ["week", "month", "quarter"])
def test_what_happens_from_the_point_in_time_on_never_changes_what_is_known_at_it(grain):
    full = answer(RANDOM, grain=grain)
    points = sorted({row["as_of"] for row in full})
    assert len(points) >= 4

    labels_moved = 0
    for number, as_of in enumerate(points[::max(1, len(points) // 8)]):
        other = answer(with_a_different_future(RANDOM, as_of, grain, number), grain=grain)

        assert known(other, as_of) == known(full, as_of) != []
        labels_moved += [row[LABEL] for row in other if row["as_of"] == as_of] != [
            row[LABEL] for row in full if row["as_of"] == as_of]
    assert labels_moved >= 2  # the new events did change what came after, so the test has teeth


@pytest.mark.parametrize("grain", ["week", "month", "quarter"])
def test_the_label_is_made_from_the_period_before_and_the_period_itself_and_from_no_other_event(grain):
    full = answer(RANDOM, grain=grain)
    points = sorted({row["as_of"] for row in full})
    latest = max(period_of(moment, grain) for entity, moment in RANDOM if entity is not None and moment is not None)

    for as_of in points[1::max(1, len(points) // 6)]:
        near = {step(as_of, grain, -1), as_of, latest}  # the latest only keeps the period from being the latest
        only = [(entity, moment) for entity, moment in RANDOM if moment is None or period_of(moment, grain) in near]

        got = [(row["entity"], row[LABEL]) for row in answer(only, grain=grain) if row["as_of"] == as_of]

        assert got == [(row["entity"], row[LABEL]) for row in full if row["as_of"] == as_of] != []


@pytest.mark.parametrize("grain", ["week", "month", "quarter"])
def test_later_events_add_rows_and_never_change_a_row_that_was_there(grain):
    periods = sorted({period_of(moment, grain) for entity, moment in RANDOM
                      if entity is not None and moment is not None})
    new = answer(RANDOM, grain=grain)

    checked = 0
    for cut in periods[4:-1][::max(1, len(periods) // 8)]:
        early = [(entity, moment) for entity, moment in RANDOM if moment is None or moment < midnight(cut)]
        old = answer(early, grain=grain)
        latest = max(period_of(moment, grain) for entity, moment in early if entity is not None and moment is not None)

        assert old == [row for row in new if row["as_of"] < latest]
        assert len(new) > len(old)
        checked += 1
    assert checked >= 2


# --------------------------------------------------------------------------- the same entities as the churn insight


@pytest.mark.parametrize("min_events", [1, 2, 3])
@pytest.mark.parametrize("grain", GRAINS)
def test_each_period_has_a_row_for_the_entities_that_churn_counts_at_the_start_and_as_many_of_them_churned(
        grain, min_events):
    churn = answer(RANDOM, template_name="churn", grain=grain, min_events=min_events)
    rows = answer(RANDOM, grain=grain, min_events=min_events)

    started, left = Counter(row["as_of"] for row in rows), Counter(row["as_of"] for row in rows if row[LABEL])
    for expected in churn:
        assert started[expected["period"]] == expected["entities_at_start"], expected
        assert left[expected["period"]] == expected["churned"], expected
    assert set(started) == {expected["period"] for expected in churn if expected["entities_at_start"]}


# --------------------------------------------------------------------------- the split


BUCKETS = {"a": 62, "b": 61, "c": 76, "u0": 4, "u1": 58, "u2": 47, "u3": 76, "u4": 39, "u5": 54, "u6": 64,
           "C000001": 36, "C000002": 63, "42": 39, "007": 73, "caf\u00e9": 75, "\u65e5\u672c": 86, "": 95, "x y": 77}
"""The number from 0 to 99 of each entity for the seed ``ldp``, as the md5 of ``ldp:`` and the entity gives it. They
were worked out once, and they are written here so that they stay the same, whatever DuckDB and whatever ``hash()``."""

BUCKETS_OTHER = {"a": 43, "b": 30, "c": 47, "u0": 70, "u1": 52, "u2": 57, "u3": 10, "u4": 53, "u5": 26, "u6": 15,
                 "C000001": 6, "C000002": 33, "42": 84, "007": 32, "caf\u00e9": 25, "\u65e5\u672c": 15, "": 11,
                 "x y": 64}
"""The same for the seed ``2026-q1``."""


def one_row_each(names, size: int = 1) -> list[tuple]:
    """Each name has events in January and in March, so each has a row for February, and none has one for March."""
    out = []
    for name in names:
        out += [(name, at("2026-01-05 10:00:00") + dt.timedelta(minutes=number)) for number in range(size)]
        out.append((name, at("2026-03-05 10:00:00")))
    return out


@pytest.mark.parametrize("seed, buckets", [("ldp", BUCKETS), ("2026-q1", BUCKETS_OTHER)])
def test_an_entity_is_in_the_test_split_when_its_number_is_below_the_percent_and_the_numbers_are_the_md5_ones(
        seed, buckets):
    events = one_row_each(buckets)
    around = sorted({percent for number in buckets.values() for percent in (number, number + 1)
                     if 1 <= percent <= 99})
    assert len(around) > 25

    assert {name: bucket(seed, name) for name in buckets} == buckets
    for percent in around:
        got = splits(answer(events, grain="month", test_percent=percent, seed=seed))

        assert got == {name: "test" if number < percent else "train" for name, number in buckets.items()}, percent


def test_the_default_seed_is_ldp_and_another_seed_gives_other_numbers():
    events = one_row_each(BUCKETS)

    assert splits(answer(events, test_percent=60)) == splits(answer(events, test_percent=60, seed="ldp"))
    assert splits(answer(events, test_percent=60)) == {name: "test" if number < 60 else "train"
                                                       for name, number in BUCKETS.items()}
    assert splits(answer(events, test_percent=60, seed="2026-q1")) == {
        name: "test" if number < 60 else "train" for name, number in BUCKETS_OTHER.items()}


def test_an_entity_is_in_one_split_whatever_the_period_the_grain_and_the_threshold():
    seen: dict = defaultdict(set)
    rows_of: Counter = Counter()
    for grain in ("day", "week", "month", "quarter"):
        for min_events in (1, 2):
            for row in answer(RANDOM, grain=grain, min_events=min_events):
                seen[row["entity"]].add(row["split"])
                rows_of[row["entity"]] += 1

    assert {len(found) for found in seen.values()} == {1}
    assert {entity: next(iter(found)) for entity, found in seen.items()} == {
        entity: "test" if bucket("ldp", entity) < 20 else "train" for entity in seen}
    assert min(rows_of.values()) > 5 and len(seen) == 60


def test_the_split_of_an_entity_does_not_change_when_events_and_entities_are_added():
    early = [(entity, moment) for entity, moment in RANDOM if moment is None or moment < at("2026-01-01 00:00:00")]
    late = [*early, ("new1", at("2025-12-04 10:00:00")), ("new2", at("2025-12-05 10:00:00")),
            ("new1", at("2026-04-04 10:00:00"))]

    before, after = splits(answer(early, grain="month")), splits(answer(late, grain="month"))

    assert before and set(before) < set(after) and {"new1", "new2"} <= set(after)
    assert all(after[entity] == split for entity, split in before.items())


def test_a_larger_share_of_test_only_moves_entities_from_train_to_test():
    events = one_row_each([f"e{number}" for number in range(300)])
    shares = [splits(answer(events, test_percent=percent)) for percent in (10, 20, 50, 80, 99)]

    for smaller, larger in zip(shares, shares[1:]):
        tests = {entity for entity, split in smaller.items() if split == "test"}
        assert tests < {entity for entity, split in larger.items() if split == "test"}


def test_the_share_of_the_entities_in_the_test_split_is_the_percent_that_was_asked_for():
    names = [f"e{number}" for number in range(1000)]
    events = one_row_each(names)

    for percent in (10, 20, 50, 80):
        got = splits(answer(events, test_percent=percent))

        tests = sum(1 for split in got.values() if split == "test")
        assert len(got) == 1000 and tests == sum(1 for name in names if bucket("ldp", name) < percent)
        assert abs(tests / 1000 - percent / 100) < 0.04, (percent, tests)


def test_another_seed_splits_the_same_entities_in_another_way():
    events = one_row_each([f"e{number}" for number in range(1000)])

    first, second = splits(answer(events, test_percent=50)), splits(answer(events, test_percent=50, seed="other"))

    moved = sum(1 for entity in first if first[entity] != second[entity])
    assert set(first) == set(second) and 350 < moved < 650


def test_an_entity_that_is_a_number_gets_the_split_of_the_same_number_as_text():
    names = [str(number) for number in (0, 7, 42, 100, 2026, 31337, 123456789)]
    events = one_row_each(names)
    codes = pa.table({"user_id": pa.array([int(entity) for entity, _ in events], pa.int64()),
                      "ts": pa.array([moment for _, moment in events], pa.timestamp("us"))})

    for percent in (20, 50):
        from_text = splits(answer(events, test_percent=percent))
        from_numbers = splits(answer(events, codes, test_percent=percent))

        assert from_text == {str(entity): split for entity, split in from_numbers.items()}
        assert {name: bucket("ldp", name) < percent for name in names} == {
            name: split == "test" for name, split in from_text.items()}
    assert all(isinstance(entity, int) for entity in from_numbers)


def test_a_seed_or_an_entity_with_a_quote_or_a_letter_beyond_ascii_is_split_by_its_exact_text():
    seed = "x'); DROP TABLE app_events; --\u00e9\u65e5"
    names = ["it's", 'say "hi"', "caf\u00e9", "\u65e5\u672c", "a b", "line"]
    events = one_row_each(names)

    for percent in (30, 70):
        got = splits(answer(events, test_percent=percent, seed=seed))

        assert got == {name: "test" if bucket(seed, name) < percent else "train" for name in names}
    assert len(set(bucket(seed, name) for name in names)) > 3


# --------------------------------------------------------------------------- the template as data


def test_the_template_is_registered_and_sound():
    assert get_template(NAME) is builtin.CHURN_TRAINING and "CHURN_TRAINING" in builtin.__all__
    assert NAME in template_names() and get_template(NAME).definition_problems() == []
    assert get_template(NAME).summary == SUMMARY


def test_the_template_takes_the_parameters_of_activity_and_two_more_for_the_split():
    template, activity = get_template(NAME), get_template("activity")

    assert template.params[:4] == activity.params and template.tables == activity.tables
    assert [(param.name, param.kind, param.required) for param in template.params[4:]] == [
        ("test_percent", "integer", False), ("seed", "string", False)]
    by_name = {param.name: param for param in template.params}
    assert (by_name["test_percent"].default, by_name["test_percent"].minimum, by_name["test_percent"].maximum) == (
        20, 1, 99)
    assert by_name["seed"].default == "ldp"
    assert template.resolve({"entity": "u", "time": "ts"}) == {
        "entity": "u", "time": "ts", "grain": "month", "min_events": 1, "test_percent": 20, "seed": "ldp"}


@pytest.mark.parametrize("values, path, message", [
    ({"test_percent": 0}, "p.test_percent", "0 must be at least 1"),
    ({"test_percent": 100}, "p.test_percent", "100 must be at most 99"),
    ({"test_percent": 12.5}, "p.test_percent", "12.5 must be a whole number"),
    ({"test_percent": "20"}, "p.test_percent", "'20' must be a whole number"),
    ({"test_percent": True}, "p.test_percent", "True must be a whole number"),
    ({"seed": ""}, "p.seed", "'' must be a non-empty string"),
    ({"seed": "  "}, "p.seed", "'  ' must be a non-empty string"),
    ({"seed": 7}, "p.seed", "7 must be a non-empty string"),
    ({"seed": "a\nb"}, "p.seed", "'a\\nb' has a control character in it"),
    ({"seed": "x" * 1001}, "p.seed", f"{'x' * 1001!r} is 1001 characters long, and the most is 1000")])
def test_a_share_outside_1_to_99_and_a_seed_that_is_no_clean_text_are_refused_with_the_path_and_the_reason(
        values, path, message):
    problems = get_template(NAME).param_problems({"entity": "u", "time": "ts", **values}, "p")

    assert problems == [(path, message)]


def test_a_share_of_1_and_of_99_and_a_seed_of_one_letter_are_accepted():
    template = get_template(NAME)

    for values in ({"test_percent": 1}, {"test_percent": 99}, {"seed": "x"}, {"seed": "x" * 1000}):
        assert template.param_problems({"entity": "u", "time": "ts", **values}, "p") == []


def test_every_name_of_the_template_is_missing_a_typo_or_hostile_in_the_same_way_as_the_others():
    template = get_template(NAME)

    assert [path for path, _ in template.param_problems({"time": "ts"}, "p")] == ["p.entity"]
    problems = dict(template.param_problems({"entity": "u", "time": "ts", "test_persent": 20}, "p"))
    assert "test_percent" in problems["p.test_persent"] and "Did you mean 'test_percent'?" in problems["p.test_persent"]
    sql = template.render(template.resolve({"entity": 'u" FROM x; DROP TABLE y; --', "time": "ts",
                                            "seed": "it's"}), {"events": "events"})
    assert '"u"" FROM x; DROP TABLE y; --" AS entity' in sql and "'it''s' || ':' ||" in sql


def test_the_template_has_its_columns_its_primary_key_ten_checks_and_a_tag():
    template = get_template(NAME)

    assert list(template.columns) == COLUMNS and template.primary_key == ("as_of", "entity")
    assert [check["check"] for check in template.checks] == [
        "row_count", "not_null", "unique", "accepted_values"] + ["range"] * 6
    assert template.tags == ("training",)
    assert template.checks[1]["columns"] == COLUMNS and template.checks[2]["columns"] == ["as_of", "entity"]
    assert template.checks[3] == {"check": "accepted_values", "column": "split", "values": ["train", "test"]}


def test_the_words_of_the_contract_follow_the_parameters():
    template = get_template(NAME)
    values = template.resolve({"entity": "user_id", "time": "ts", "grain": "week", "min_events": 2,
                               "test_percent": 30, "seed": "s1"})

    assert template.contract(values) == {
        "layer": "gold",
        "description": "A training set for churn, with a row for each week and each entity that was active in the "
                       "week before it. An entity is active in a week when it has 2 or more events in it. The week of "
                       "a row is as_of, the point in time. The features are worked out from the events before as_of "
                       "and never from one on or after it, and the label churned says whether the entity was not "
                       "active in the week that starts at as_of. The split is test for 30 out of every 100 entities, "
                       "chosen by the md5 of the seed s1 and the entity, and train for the others. It is the same "
                       "for every row of an entity and does not change when events or entities are added, so no "
                       "entity is in both splits. The first week of the data has no row, because none comes before "
                       "it, and neither has the latest, which later events can still change. A week in which "
                       "nothing happened has a row for each entity of the week before it, all with churned 1.",
        "grain": "one row for each week from the second to the one before the latest week with an event, and each "
                 "entity that was active in the week before it",
        "primary_key": ["as_of", "entity"],
        "columns": {
            "as_of": "The first day of the week that the label is about. The features know only the events before "
                     "it.",
            "entity": "Who or what the row is about, as the entity column of the events has it.",
            "events_last_period": "How many events the entity had in the week before as_of, which is 2 or more.",
            "events_total": "How many events the entity had before as_of, in all weeks.",
            "active_periods": "In how many weeks before as_of the entity had 2 or more events.",
            "periods_since_first": "How many weeks from the week of the first event of the entity to as_of. It is 1 "
                                   "when the first event was in the week before as_of.",
            "days_since_last_event": "How many days from the day of the last event of the entity to as_of. It is 1 "
                                     "when the last event was on the day before as_of.",
            "split": "test for 30 out of every 100 entities and train for the others, from the md5 of the seed and "
                     "the entity. It is the same for every row of an entity.",
            "churned": "1 when the entity was not active in the week that starts at as_of, and 0 when it was.",
        },
        "tags": ["insight", "churn_training", "training"],
    }


TRAINING_SCHEMA = pa.schema([("as_of", pa.date32()), ("entity", pa.string()), ("events_last_period", pa.int64()),
                             ("events_total", pa.int64()), ("active_periods", pa.int64()),
                             ("periods_since_first", pa.int64()), ("days_since_last_event", pa.int64()),
                             ("split", pa.string()), ("churned", pa.int32())])
GOOD = [
    entry("2026-02-01", "a", 1, 1, 1, 1, 1, "train", 0),
    entry("2026-02-01", "b", 1, 1, 1, 1, 1, "test", 1),
    entry("2026-03-01", "a", 1, 1, 1, 1, 1, "train", 1),
]
"""Three rows that keep to every rule of the template, each at its edge. Every count is at its least, both splits and
both labels are in, and ``a`` has a row for two points in time, so the key is the pair and not the entity."""


def edited(rows: list[dict], index: int, **changes) -> list[dict]:
    """A copy of the rows with the changes made in the row at ``index``."""
    out = [dict(item) for item in rows]
    out[index].update(changes)
    return out


def stopped_by(rows: list[dict]) -> set[str]:
    """The checks of the template that the table of ``rows`` fails, by name, with ``not_null`` for any column."""
    report = run_checks(pa.Table.from_pylist(rows, schema=TRAINING_SCHEMA), get_template(NAME).checks)
    return {"not_null" if result.name.startswith("not_null") else result.name for result in report.failures}


def test_a_table_at_the_edge_of_every_rule_passes_the_ten_checks_of_the_template():
    assert len(get_template(NAME).checks) == 10 and stopped_by(GOOD) == set()


BREAKS = [
    ("no row", [], "row_count"),
    *[(f"no {column}", edited(GOOD, 1, **{column: None}), "not_null") for column in COLUMNS],
    ("a point in time and an entity twice", edited(GOOD, 2, as_of=day("2026-02-01"), entity="b"),
     "unique(as_of, entity)"),
    ("a split that is neither", edited(GOOD, 1, split="validation"), "accepted_values(split)"),
    ("a split in capitals", edited(GOOD, 1, split="Train"), "accepted_values(split)"),
    ("a label of 2", edited(GOOD, 1, churned=2), "range(churned)"),
    ("a label below 0", edited(GOOD, 0, churned=-1), "range(churned)"),
    ("events_last_period below 1", edited(GOOD, 1, events_last_period=0), "range(events_last_period)"),
    ("events_total below 1", edited(GOOD, 1, events_total=0), "range(events_total)"),
    ("active_periods below 1", edited(GOOD, 1, active_periods=0), "range(active_periods)"),
    ("periods_since_first below 1", edited(GOOD, 1, periods_since_first=0), "range(periods_since_first)"),
    ("days_since_last_event below 1", edited(GOOD, 1, days_since_last_event=0), "range(days_since_last_event)"),
]


@pytest.mark.parametrize("what, rows, failed", BREAKS, ids=[what for what, _, _ in BREAKS])
def test_each_check_of_the_template_stops_the_table_that_breaks_the_rule_it_is_there_for(what, rows, failed):
    assert stopped_by(rows) == {failed}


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


def test_a_table_may_have_the_name_of_any_part_of_the_query_without_changing_the_answer():
    template = get_template(NAME)
    values = template.resolve({"entity": "user_id", "time": "ts", "grain": "week"})
    sql = template.render(values, {"events": "app_events"})
    parts = re.findall(r"(?m)^\s*(?:WITH (?:RECURSIVE )?)?(\w+)(?:\([^)]*\))? AS \($", sql)
    assert parts == ["events_by_entity", "active", "bounds", "unit", "periods", "history", "training"]
    want = answer(RANDOM, grain="week")
    resolves = _reads_a_table_that_is_named_like_a_part_of_its_query()
    for part in parts:
        con = duckdb.connect()
        con.register(part, arrow(RANDOM))
        try:
            cursor = con.execute(template.render(values, {"events": part}))
        except duckdb.BinderException:
            if resolves:
                raise
            continue  # an older DuckDB may refuse such a table, but it must not answer wrongly
        names = [column[0] for column in cursor.description]
        assert [dict(zip(names, found)) for found in cursor.fetchall()] == want


# --------------------------------------------------------------------------- ldp run, end to end


@pytest.fixture(params=["auto", "memory"])
def reading(request, monkeypatch):
    """Run a test with DuckDB's iceberg extension as the machine has it, and again with it unavailable."""
    if request.param == "memory":
        monkeypatch.setattr(DuckDBEngine, "_load_iceberg_extension", lambda self: "forced off by the test")
    return request.param


def load_events(root: Path, events, numbers: bool = False, zone: str | None = None) -> Path:
    """A config that loads ``landing/events.parquet`` into ``raw.events``, run once, and the path of the config.

    The entity is text and the time a timestamp. With ``numbers`` the entity is the number in its name, ``u12`` is 12,
    and the time is a date. With ``zone`` the times are in UTC and the column has that time zone.
    """
    (root / "landing").mkdir(parents=True, exist_ok=True)
    users = pa.array([entity for entity, _ in events], pa.string())
    times = pa.array([moment for _, moment in events], pa.timestamp("us"))
    if numbers:
        users = pa.array([int(entity[1:]) if entity is not None else None for entity, _ in events], pa.int64())
        times = pa.array([moment.date() if moment else None for _, moment in events], pa.date32())
    if zone:
        times = pa.array([moment.replace(tzinfo=dt.timezone.utc) if moment else None for _, moment in events],
                         pa.timestamp("us", tz=zone))
    pq.write_table(pa.table({"event_id": pa.array(range(1, len(events) + 1), pa.int64()), "user_id": users,
                             "ts": times}), root / "landing" / "events.parquet")
    path = write(root / "config" / "events.json", {"identifier": "events", "who": "ops", "metadata": {
        "source": {"name": "events", "format": "PARQUET", "path": "../landing/events.parquet"},
        "target": {"name": "events", "format": "ICEBERG", "write_mode": "overwrite",
                   "catalog": {"identifier": "raw", "warehouse_path": "../warehouse"}}}})
    run_config(path)
    return path


def insight(root: Path, params: dict | None = None, name: str = NAME, **metadata) -> Path:
    """An insight config in ``insights/`` that reads the events and writes ``gold.<name>``."""
    values = {"entity": "user_id", "time": "ts", "grain": "month"} if params is None else params
    return write(root / "insights" / f"{name}.json", {"identifier": name, "who": "customer insights", "metadata": {
        "insight": {"template": NAME, "inputs": {"events": "../config/events.json"}, "params": values},
        "target": {"name": name, "format": "ICEBERG",
                   "catalog": {"identifier": "gold", "warehouse_path": "../warehouse"}},
        **metadata}})


def table(root: Path, name: str = NAME) -> Iceberg:
    return Iceberg(name, {"identifier": "gold", "warehouse_path": str(root / "warehouse")})


def table_rows(root: Path, name: str = NAME) -> list[dict]:
    return sorted(table(root, name).get().to_pylist(), key=lambda found: (found["as_of"], found["entity"]))


@pytest.mark.usefixtures("reading")
def test_ldp_run_makes_the_table_from_the_events_and_it_is_what_a_query_and_plain_python_give(tmp_path):
    load_events(tmp_path, placed(MARCH))

    result = run_config(insight(tmp_path, {"entity": "user_id", "time": "ts", "test_percent": 62}))

    assert result.status == "published" and result.rows_written == 3
    assert table_rows(tmp_path) == [
        entry("2026-02-01", "a", 1, 1, 1, 1, 29, "train", 0),
        entry("2026-03-01", "a", 1, 2, 2, 2, 26, "train", 1),
        entry("2026-03-01", "b", 1, 1, 1, 1, 25, "test", 1)]
    assert table_rows(tmp_path) == answer(placed(MARCH), grain="month", test_percent=62)


@pytest.mark.usefixtures("reading")
def test_events_with_a_number_for_the_entity_and_a_date_for_the_time_give_the_rows_of_the_same_events(tmp_path):
    load_events(tmp_path, RANDOM, numbers=True)
    coded = [(int(entity[1:]) if entity is not None else None, moment) for entity, moment in RANDOM]

    run_config(insight(tmp_path, {"entity": "user_id", "time": "ts", "grain": "week", "min_events": 2}))

    got = table_rows(tmp_path)
    assert got == training_expected(coded, "week", 2) and len(got) > 50
    assert all(isinstance(item["entity"], int) for item in got)
    schema = table(tmp_path).table().schema()
    assert [str(field.field_type) for field in schema.fields][:2] == ["date", "long"]
    assert {item["entity"]: item["split"] for item in got} == {
        item["entity"]: ("test" if bucket("ldp", item["entity"]) < 20 else "train") for item in got}


@pytest.mark.usefixtures("reading")
def test_events_that_have_a_time_zone_are_cut_into_periods_in_utc_and_not_in_the_zone_of_the_machine(
        tmp_path, monkeypatch):
    original = DuckDBEngine.__init__

    def in_auckland(self, *args, **kwargs):  # a machine that is twelve hours ahead of UTC in August
        original(self, *args, **kwargs)
        self.connection.execute("SET TimeZone = 'Pacific/Auckland'")

    monkeypatch.setattr(DuckDBEngine, "__init__", in_auckland)
    events = placed([("a", "2026-08-03 23:50:00"), ("a", "2026-08-04 00:10:00"), ("b", "2026-08-03 11:50:00"),
                     ("c", "2026-08-05 00:20:00"), ("z", "2026-08-07 10:00:00")])
    load_events(tmp_path, events, zone="UTC")

    run_config(insight(tmp_path, {"entity": "user_id", "time": "ts", "grain": "day"}))

    # Late on the 3rd in UTC is the 4th in Auckland, so a machine in that zone would cut these events into other days.
    in_the_zone = [(entity, moment + dt.timedelta(hours=12)) for entity, moment in events]
    assert table_rows(tmp_path) == training_expected(events, "day") != training_expected(in_the_zone, "day")
    assert [(item["as_of"], item["entity"], item["events_last_period"], item[LABEL]) for item in table_rows(
        tmp_path)] == [(day("2026-08-04"), "a", 1, 0), (day("2026-08-04"), "b", 1, 1),
                       (day("2026-08-05"), "a", 1, 1), (day("2026-08-06"), "c", 1, 1)]


@pytest.fixture(scope="module")
def random_lake(tmp_path_factory):
    root = tmp_path_factory.mktemp("training")
    load_events(root, RANDOM)
    return root


@pytest.mark.parametrize("grain, min_events, test_percent, seed", [
    ("month", 1, 20, "ldp"), ("week", 2, 50, "other"), ("quarter", 1, 30, "caf\u00e9"), ("day", 3, 99, "ldp")])
def test_a_random_stream_run_through_ldp_run_gives_what_plain_python_gives(
        random_lake, grain, min_events, test_percent, seed):
    run_config(insight(random_lake, {"entity": "user_id", "time": "ts", "grain": grain, "min_events": min_events,
                                     "test_percent": test_percent, "seed": seed}))

    want = training_expected(RANDOM, grain, min_events, test_percent, seed)

    assert want and table_rows(random_lake) == want


def test_the_table_has_the_columns_and_the_types_of_the_template(tmp_path):
    load_events(tmp_path, placed(MARCH))
    run_config(insight(tmp_path))

    schema = table(tmp_path).table().schema()

    assert [field.name for field in schema.fields] == COLUMNS
    assert [str(field.field_type) for field in schema.fields] == [
        "date", "string", "long", "long", "long", "long", "long", "string", "int"]
    assert [field.required for field in schema.fields] == [False] * 9


def test_running_the_template_again_replaces_its_table_and_does_not_double_it(tmp_path):
    load_events(tmp_path, placed(MARCH))
    path = insight(tmp_path)

    run_config(path)
    first = table_rows(tmp_path)
    run_config(path)

    assert table_rows(tmp_path) == first and len(first) == 3


def test_two_months_are_too_few_for_a_training_set_and_the_gate_holds_the_run_back(tmp_path):
    load_events(tmp_path, placed([("a", "2026-01-10 10:00:00"), ("a", "2026-02-10 10:00:00")]))

    with pytest.raises(DataQualityError, match="row_count"):
        run_config(insight(tmp_path))


def test_a_table_of_the_template_carries_its_contract_and_passes_its_ten_checks(tmp_path, capsys):
    load_events(tmp_path, RANDOM)

    assert main(["run", str(insight(tmp_path, docs={"owner": "growth"}))]) == 0

    out = capsys.readouterr().out
    assert "10 of 10 checks passed" in out
    assert "[PASS] accepted_values(split)" in out and "[PASS] unique(as_of, entity)" in out
    contract = read_contract(table(tmp_path).table())
    assert contract.layer == "gold" and contract.owner == "growth" and contract.primary_key == ("as_of", "entity")
    assert contract.grain.startswith("one row for each month from the second to the one before the latest month")
    assert set(contract.columns) == set(COLUMNS)
    assert contract.columns["split"].startswith("test for 20 out of every 100 entities and train for the others")


def test_the_gold_catalog_lists_the_training_set_with_its_contract_and_its_key(tmp_path, capsys):
    load_events(tmp_path, placed(MARCH))
    insight(tmp_path)

    assert main(["gold", "build", str(tmp_path / "insights")]) == 0
    capsys.readouterr()
    assert main(["gold", "list", str(tmp_path / "insights"), "--json"]) == 0
    entries = {entry["table"]: entry for entry in json.loads(capsys.readouterr().out)["tables"]}

    assert sorted(entries) == ["gold.churn_training"]
    entry = entries["gold.churn_training"]
    assert entry["layer"] == "gold" and entry["problems"] == [] and entry["primary_key"] == ["as_of", "entity"]
    assert entry["tags"] == ["insight", NAME, "training"]
    assert [column["name"] for column in entry["columns"]] == COLUMNS


# --------------------------------------------------------------------------- the commands


def test_the_commands_list_show_and_render_the_template(tmp_path, capsys):
    load_events(tmp_path, placed(MARCH))
    path = insight(tmp_path, {"entity": "user_id", "time": "ts", "seed": "it's"})

    assert main(["insights", "list"]) == 0
    listed = capsys.readouterr().out
    assert f"\nchurn_training  {SUMMARY}\n" in f"\n{listed}"
    assert "activity        How many events there were" in listed and "sessions        How many sessions" in listed

    assert main(["insights", "show", NAME]) == 0
    shown = capsys.readouterr().out
    assert shown.startswith(f"{NAME}\n  {SUMMARY}\n")
    for line in ("test_percent  integer  default 20     How many of every 100 entities are in the test split. "
                 "The others are in the train split. At least 1. At most 99.",
                 "seed          string   default ldp    Text that is mixed into the split, so that another text "
                 "splits the same entities in another way.",
                 "unique           columns as_of, entity",
                 "accepted_values  column split, values train, test",
                 '"test_percent": 20,', '"seed": "ldp"'):
        assert line in shown, line

    assert main(["insights", "render", str(path)]) == 0
    sql = capsys.readouterr().out
    assert "md5_number_lower('it''s' || ':' || CAST(entity AS VARCHAR)) % 100 < 20" in sql
    assert 'FROM "events"' in sql and "generate_series(" in sql and "WINDOW by_entity AS" in sql

    assert main(["insights", "show", NAME, "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["columns"].keys() == set(COLUMNS) and data["primary_key"] == ["as_of", "entity"]
    assert data["tags"] == ["training"] and [param["name"] for param in data["params"]][-2:] == ["test_percent", "seed"]


# --------------------------------------------------------------------------- pinned and exported


def test_the_train_split_is_pinned_and_loads_the_same_rows_after_the_table_is_rebuilt_from_later_events(
        tmp_path, capsys):
    early = [(entity, moment) for entity, moment in RANDOM if moment is None or moment < at("2026-05-01 00:00:00")]
    warehouse = tmp_path / "warehouse"
    load_events(tmp_path, early)
    path = insight(tmp_path)
    run_config(path)
    first = table_rows(tmp_path)

    assert main(["datasets", "pin", str(path), "churn_train", "--filter", "split = 'train'"]) == 0
    assert main(["datasets", "pin", str(path), "churn_test", "--filter", "split = 'test'"]) == 0
    train, test = (datasets.get_version(name, warehouse=warehouse) for name in ("churn_train", "churn_test"))
    pinned_train = [item for item in first if item["split"] == "train"]
    assert train.row_count == len(pinned_train) > 100 and test.row_count == len(first) - train.row_count > 20
    assert train.row_filter == "split = 'train'" and train.version == 1

    load_events(tmp_path, RANDOM)  # more events arrive, and the table is made again from all of them
    run_config(path)
    assert len(table_rows(tmp_path)) > len(first)

    def keyed(found: pa.Table) -> list[dict]:
        return sorted(found.to_pylist(), key=lambda item: (item["as_of"], item["entity"]))

    assert keyed(datasets.load(train)) == pinned_train
    assert {item["split"] for item in datasets.load(test).to_pylist()} == {"test"}
    capsys.readouterr()
    assert main(["datasets", "export", "churn_train", str(tmp_path / "churn_train.csv"), "--format", "csv",
                 "--warehouse", str(warehouse)]) == 0
    lines = (tmp_path / "churn_train.csv").read_text().splitlines()
    assert lines[0] == ",".join(f'"{column}"' for column in COLUMNS) and len(lines) == len(pinned_train) + 1
    first_row = pinned_train[0]
    assert lines[1] == (f'{first_row["as_of"]},"{first_row["entity"]}",{first_row["events_last_period"]},'
                        f'{first_row["events_total"]},{first_row["active_periods"]},{first_row["periods_since_first"]},'
                        f'{first_row["days_since_last_event"]},"train",{first_row[LABEL]}')


# --------------------------------------------------------------------------- the restaurant example, with no dbt


def restaurant(root: Path) -> Path:
    """A work folder with the configs of the example and the insights, and no data yet."""
    shutil.copytree(EXAMPLE / "config", root / "config")
    shutil.copytree(EXAMPLE / "insights", root / "insights")
    (root / "landing").mkdir()
    return root


def load_batch(root: Path, dataset, batch: str) -> None:
    generate.write_batch(root / "landing", dataset, batch)
    run_config(root / "config" / "orders.json")


def orders_of(dataset, *batches: str) -> list[tuple]:
    return [(order["customer_id"], order["order_ts"]) for order in dataset.orders if order["batch"] in batches]


def test_the_config_of_the_example_names_the_template_and_the_orders_and_expands_into_a_query(tmp_path):
    root = restaurant(tmp_path)

    config = Config.from_json(root / "insights" / "churn_training.json")

    assert config.source["format"] == "DUCKDB" and config.source["insight"]["template"] == NAME
    assert config.source["inputs"] == ["../config/orders.json"]
    assert config.source["insight"]["params"] == {"entity": "customer_id", "time": "order_ts", "grain": "month",
                                                  "min_events": 1, "test_percent": 20, "seed": "ldp"}
    written = json.loads((root / "insights" / "churn_training.json").read_text())["metadata"]["insight"]["params"]
    assert written == {"entity": "customer_id", "time": "order_ts", "grain": "month", "test_percent": 20, "seed": "ldp"}
    assert config.target["name"] == NAME and config.target["write_mode"] == "overwrite"
    assert config.metadata["docs"]["owner"] == "customer insights"


def test_the_training_set_of_the_restaurant_follows_the_batches_and_matches_the_churn_of_the_example(tmp_path):
    root, dataset = restaurant(tmp_path), generate.generate()

    load_batch(root, dataset, "batch1")
    run_config(root / "insights" / "churn_training.json")
    first = table_rows(tmp_path)
    assert first == training_expected(orders_of(dataset, "batch1"), "month")
    assert sorted({item["as_of"].month for item in first}) == [2, 3, 4, 5]  # January has none, June is the latest

    load_batch(root, dataset, "batch2")  # July, and five late orders of June
    run_config(root / "insights" / "churn_training.json")
    run_config(root / "insights" / "churn_rate.json")
    both = table_rows(tmp_path)

    assert both == training_expected(orders_of(dataset, "batch1", "batch2"), "month")
    assert sorted({item["as_of"].month for item in both}) == [2, 3, 4, 5, 6]  # June is complete, July is the latest
    assert [item for item in both if item["as_of"] < day("2026-05-01")] == [
        item for item in first if item["as_of"] < day("2026-05-01")]  # the late orders of June change no month before
    churn = table(tmp_path, "churn_rate").get().to_pylist()
    assert Counter(item["as_of"] for item in both) == Counter({item["period"]: item["entities_at_start"]
                                                               for item in churn})
    assert Counter(item["as_of"] for item in both if item[LABEL]) == Counter(
        {item["period"]: item["churned"] for item in churn})
    assert (len(both), sum(item[LABEL] for item in both)) == (356, 103)  # as the README says
    by_split = Counter(item["split"] for item in both)
    assert (by_split["train"], by_split["test"]) == (277, 79)
    entities = {item["entity"] for item in both}
    assert len(entities) == 126 and len({item["entity"] for item in both if item["split"] == "test"}) == 27
