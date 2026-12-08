"""The ``churn`` and ``retention`` templates: ``ldp run`` of a config that names one, and the commands around.

The events here are a Parquet file in ``tmp_path`` that a config loads into an Iceberg table, and the insight reads that
table through DuckDB, as ``test_insights_run.py`` does for ``activity``. The rows of every table are worked out again in
plain Python from the events and compared, never with the SQL that makes them, so a mistake in the SQL shows. The
restaurant example's own configs run on the generator's orders, with no dbt. ``test_restaurant_insights.py`` compares
them with the dbt model and the metric. Where DuckDB's iceberg extension is not installed the tables are registered in
memory, which gives the same rows, so no test needs it.
"""

import datetime as dt
import json
import random
import shutil
from collections import Counter, defaultdict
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

pytest.importorskip("duckdb")

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "restaurant"
generate = load_example_module("restaurant_generate_cohorts", EXAMPLE / "generate.py")

GRAINS = ["day", "week", "month", "quarter", "year"]
CHURN_COLUMNS = ["period", "entities_at_start", "churned", "churn_rate", "active_entities"]
RETENTION_COLUMNS = ["cohort", "periods_since", "cohort_size", "active_entities", "retention_rate"]

EVENTS = [
    (1, "a", "2026-01-03 10:00:00"), (2, "a", "2026-02-03 11:00:00"), (3, "b", "2026-02-04 09:00:00"),
    (4, "a", "2026-04-01 08:00:00"), (5, "b", "2026-05-01 08:00:00"), (6, None, "2026-03-06 12:00:00"),
    (7, "c", None)]
"""Seven events. The sixth has no user and the seventh has no time, so neither can be placed, and March has no event
that can, so March is a month in which nothing happened. ``a`` is there in January, February and April, ``b`` in
February and May."""


def random_events(seed: int = 7, count: int = 150) -> list[tuple]:
    """Events of 14 users over 8 months, with no event in March 2026 and a year that ends, and a few that cannot be
    placed. The seed makes them the same on every machine."""
    rng = random.Random(seed)
    users = [f"u{number}" for number in range(14)]
    months = [(2025, 11), (2025, 12), (2026, 1), (2026, 2), (2026, 4), (2026, 5), (2026, 6), (2026, 7)]
    events = []
    for number in range(1, count + 1):
        year, month = rng.choice(months)
        moment = None if rng.random() < 0.03 else dt.datetime(year, month, rng.randint(1, 28), rng.randint(0, 23))
        user = None if rng.random() < 0.05 else rng.choice(users)
        events.append((number, user, moment.isoformat(sep=" ") if moment else None))
    return events


RANDOM_EVENTS = random_events()


@pytest.fixture(params=["auto", "memory"])
def reading(request, monkeypatch):
    """Run a test with DuckDB's iceberg extension as the machine has it, and again with it unavailable."""
    if request.param == "memory":
        monkeypatch.setattr(DuckDBEngine, "_load_iceberg_extension", lambda self: "forced off by the test")
    return request.param


def write(path: Path, content) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content if isinstance(content, str) else json.dumps(content, indent=2))
    return path


def load_events(root: Path, events=EVENTS, numbers: bool = False) -> Path:
    """A config that loads ``landing/events.parquet`` into ``raw.events``, run once, and the path of the config.

    The user is a string and the time a timestamp. With ``numbers`` the user is the number in its name, ``u12`` is 12,
    and the time is a date.
    """
    (root / "landing").mkdir(parents=True, exist_ok=True)
    moments = [dt.datetime.fromisoformat(event[2]) if event[2] else None for event in events]
    users = pa.array([event[1] for event in events], pa.string())
    times = pa.array(moments, pa.timestamp("us"))
    if numbers:
        users = pa.array([int(event[1][1:]) if event[1] is not None else None for event in events], pa.int64())
        times = pa.array([moment.date() if moment else None for moment in moments], pa.date32())
    pq.write_table(pa.table({"event_id": pa.array([event[0] for event in events], pa.int64()), "user_id": users,
                             "ts": times}), root / "landing" / "events.parquet")
    path = write(root / "config" / "events.json", {"identifier": "events", "who": "ops", "metadata": {
        "source": {"name": "events", "format": "PARQUET", "path": "../landing/events.parquet"},
        "target": {"name": "events", "format": "ICEBERG", "write_mode": "overwrite",
                   "catalog": {"identifier": "raw", "warehouse_path": "../warehouse"}}}})
    run_config(path)
    return path


def insight(root: Path, template: str, params: dict | None = None, name: str | None = None, **metadata) -> Path:
    """An insight config in ``insights/`` that reads the events and writes ``gold.<name>``."""
    name = name or ("churn_rate" if template == "churn" else "cohort_retention")
    values = {"entity": "user_id", "time": "ts", "grain": "month"} if params is None else params
    return write(root / "insights" / f"{name}.json", {"identifier": name, "who": "customer insights", "metadata": {
        "insight": {"template": template, "inputs": {"events": "../config/events.json"}, "params": values},
        "target": {"name": name, "format": "ICEBERG",
                   "catalog": {"identifier": "gold", "warehouse_path": "../warehouse"}},
        **metadata}})


def table(root: Path, name: str) -> Iceberg:
    return Iceberg(name, {"identifier": "gold", "warehouse_path": str(root / "warehouse")})


def rows(root: Path, name: str, key: tuple[str, ...]) -> list[dict]:
    return sorted(table(root, name).get().to_pylist(), key=lambda row: tuple(row[column] for column in key))


def churn_rows(root: Path) -> list[dict]:
    return rows(root, "churn_rate", ("period",))


def retention_rows(root: Path) -> list[dict]:
    return rows(root, "cohort_retention", ("cohort", "periods_since"))


# --------------------------------------------------------------------------- the answers, worked out in Python


def period_of(moment: dt.datetime, grain: str) -> dt.date:
    day = moment.date()
    return {"day": day, "week": day - dt.timedelta(days=day.weekday()), "month": day.replace(day=1),
            "quarter": day.replace(month=(day.month - 1) // 3 * 3 + 1, day=1),
            "year": day.replace(month=1, day=1)}[grain]


def step(period: dt.date, grain: str, count: int = 1) -> dt.date:
    """The period that is ``count`` periods after this one, or before it when ``count`` is negative."""
    if grain == "day":
        return period + dt.timedelta(days=count)
    if grain == "week":
        return period + dt.timedelta(weeks=count)
    months = period.year * 12 + period.month - 1 + {"month": 1, "quarter": 3, "year": 12}[grain] * count
    return dt.date(months // 12, months % 12 + 1, 1)


def active_sets(events, grain: str, min_events: int) -> tuple[set, dict]:
    """The periods that have an event, and who was active in each. An event with no entity or no time is not one."""
    counts: Counter = Counter()
    for entity, moment in events:
        if entity is not None and moment is not None:
            counts[(period_of(moment, grain), entity)] += 1
    active: dict = defaultdict(set)
    for (period, entity), number in counts.items():
        if number >= min_events:
            active[period].add(entity)
    return {period for period, _ in counts}, active


def calendar(first: dt.date, last: dt.date, grain: str) -> list[dt.date]:
    periods = [first]
    while periods[-1] < last:
        periods.append(step(periods[-1], grain))
    return periods


def churn_expected(events, grain: str, min_events: int = 1) -> list[dict]:
    seen, active = active_sets(events, grain, min_events)
    if not seen:
        return []
    out = []
    for period in calendar(min(seen), max(seen), grain)[1:-1]:
        start, now = active[step(period, grain, -1)], active[period]
        lost = len(start - now)
        out.append({"period": period, "entities_at_start": len(start), "churned": lost,
                    "churn_rate": lost / len(start) if start else None, "active_entities": len(now)})
    return out


def retention_expected(events, grain: str, min_events: int = 1) -> list[dict]:
    seen, active = active_sets(events, grain, min_events)
    if not seen:
        return []
    began: dict = {}
    for period in sorted(active):
        for entity in active[period]:
            began.setdefault(entity, period)
    cohorts: dict = defaultdict(set)
    for entity, period in began.items():
        cohorts[period].add(entity)
    out = []
    for cohort in sorted(cohorts):
        number = 0
        while step(cohort, grain, number) < max(seen):
            there = len(cohorts[cohort] & active[step(cohort, grain, number)])
            out.append({"cohort": cohort, "periods_since": number, "cohort_size": len(cohorts[cohort]),
                        "active_entities": there, "retention_rate": there / len(cohorts[cohort])})
            number += 1
    return out


def placed(events) -> list[tuple]:
    """``(entity, moment)`` for each event of the ``(id, entity, text)`` lists above."""
    return [(entity, dt.datetime.fromisoformat(text) if text else None) for _, entity, text in events]


# --------------------------------------------------------------------------- the two templates as data


def test_the_three_templates_are_registered_sound_and_take_the_same_parameters():
    assert template_names() == ["activity", "churn", "retention"]
    for name in template_names():
        assert get_template(name).definition_problems() == []
    activity = get_template("activity")
    for name in ("churn", "retention"):
        assert get_template(name).params == activity.params and get_template(name).tables == activity.tables
    assert [template.name for template in builtin.BUILTIN_TEMPLATES] == ["activity", "churn", "retention"]
    assert {"ACTIVITY", "CHURN", "RETENTION", "BUILTIN_TEMPLATES", "register_builtin_templates"} == set(builtin.__all__)


def test_each_template_has_its_columns_its_primary_key_and_seven_checks():
    churn, retention = get_template("churn"), get_template("retention")

    assert list(churn.columns) == CHURN_COLUMNS and churn.primary_key == ("period",)
    assert list(retention.columns) == RETENTION_COLUMNS and retention.primary_key == ("cohort", "periods_since")
    assert [check["check"] for check in churn.checks] == ["row_count", "not_null", "unique", "range", "range",
                                                          "range", "range"]
    assert [check["check"] for check in retention.checks] == ["row_count", "not_null", "unique", "range", "range",
                                                              "range", "range"]


def test_the_words_of_each_template_follow_its_parameters():
    values = {"entity": "user_id", "time": "ts", "grain": "week", "min_events": 2}

    churn, retention = get_template("churn").contract(values), get_template("retention").contract(values)

    assert churn == {
        "layer": "gold",
        "description": "Churn for each week. An entity is active in a week when it has 2 or more events in it, and it "
                       "churns in the first week in which it is not active after a week in which it was. The first "
                       "week of the data has no row, because none comes before it, and neither has the latest, which "
                       "later events can still change. A week in which nothing happened has a row.",
        "grain": "one row for each week between the first and the latest week with an event, those two left out",
        "primary_key": ["period"],
        "columns": {
            "period": "The first day of the week.",
            "entities_at_start": "How many entities were active in the week before this one.",
            "churned": "How many of those entities were not active in this week.",
            "churn_rate": "churned divided by entities_at_start, and empty when no entity was active in the week "
                          "before.",
            "active_entities": "How many entities had 2 or more events in this week.",
        },
        "tags": ["insight", "churn"],
    }
    assert retention == {
        "layer": "gold",
        "description": "Cohort retention for each week. An entity is active in a week when it has 2 or more events in "
                       "it, and its cohort is the first week in which it was. For each cohort the table says, for its "
                       "own week and for each week after it, how many of its entities were active, and a week in "
                       "which none was has a row with 0. The latest week of the data has no row, because later "
                       "events can still change it.",
        "grain": "one row for each cohort and each week from its own up to the one before the latest week with an "
                 "event",
        "primary_key": ["cohort", "periods_since"],
        "columns": {
            "cohort": "The first day of the week in which the entities of the cohort were first active.",
            "periods_since": "How many weeks after the cohort's own week. It is 0 for that week and 1 for the next "
                             "one.",
            "cohort_size": "How many entities are in the cohort.",
            "active_entities": "How many entities of the cohort had 2 or more events in that week.",
            "retention_rate": "active_entities divided by cohort_size, from 0 to 1. It is 1 when periods_since is 0.",
        },
        "tags": ["insight", "retention"],
    }


CHURN_SCHEMA = pa.schema([("period", pa.date32()), ("entities_at_start", pa.int64()), ("churned", pa.int64()),
                          ("churn_rate", pa.float64()), ("active_entities", pa.int64())])
RETENTION_SCHEMA = pa.schema([("cohort", pa.date32()), ("periods_since", pa.int64()), ("cohort_size", pa.int64()),
                              ("active_entities", pa.int64()), ("retention_rate", pa.float64())])
CHURN_GOOD = [
    {"period": dt.date(2026, 2, 1), "entities_at_start": 3, "churned": 3, "churn_rate": 1.0, "active_entities": 0},
    {"period": dt.date(2026, 3, 1), "entities_at_start": 0, "churned": 0, "churn_rate": None, "active_entities": 2},
    {"period": dt.date(2026, 4, 1), "entities_at_start": 2, "churned": 0, "churn_rate": 0.0, "active_entities": 2},
]
"""Three months of churn that keep to every rule of the template, each at its edge. In February everybody left, so the
rate is 1 and none is active. In March nobody was active the month before, so the rate is empty. In April nobody
left."""
RETENTION_GOOD = [
    {"cohort": dt.date(2026, 1, 1), "periods_since": 0, "cohort_size": 4, "active_entities": 4, "retention_rate": 1.0},
    {"cohort": dt.date(2026, 1, 1), "periods_since": 1, "cohort_size": 4, "active_entities": 0, "retention_rate": 0.0},
    {"cohort": dt.date(2026, 2, 1), "periods_since": 0, "cohort_size": 1, "active_entities": 1, "retention_rate": 1.0},
]
"""Two cohorts that keep to every rule, each at its edge. Nobody of the cohort of January is active in February, and the
cohort of February has one entity. Two rows have the same ``periods_since``, so the key is the pair and not the part."""


def edited(rows: list[dict], index: int, **changes) -> list[dict]:
    """A copy of the rows with the changes made in the row at ``index``."""
    out = [dict(row) for row in rows]
    out[index].update(changes)
    return out


def stopped_by(name: str, rows: list[dict]) -> set[str]:
    """The checks of the template that the table of ``rows`` fails, by name, with ``not_null`` for any column."""
    schema = CHURN_SCHEMA if name == "churn" else RETENTION_SCHEMA
    report = run_checks(pa.Table.from_pylist(rows, schema=schema), get_template(name).checks)
    return {"not_null" if result.name.startswith("not_null") else result.name for result in report.failures}


@pytest.mark.parametrize("name, rows", [("churn", CHURN_GOOD), ("retention", RETENTION_GOOD)])
def test_a_table_at_the_edge_of_every_rule_passes_the_seven_checks_of_its_template(name, rows):
    assert len(get_template(name).checks) == 7 and stopped_by(name, rows) == set()


BREAKS = [
    ("churn", "no row", [], "row_count"),
    ("churn", "no period", edited(CHURN_GOOD, 1, period=None), "not_null"),
    ("churn", "no entities_at_start", edited(CHURN_GOOD, 1, entities_at_start=None), "not_null"),
    ("churn", "no churned", edited(CHURN_GOOD, 1, churned=None), "not_null"),
    ("churn", "no active_entities", edited(CHURN_GOOD, 1, active_entities=None), "not_null"),
    ("churn", "a period twice", edited(CHURN_GOOD, 1, period=dt.date(2026, 2, 1)), "unique(period)"),
    ("churn", "entities_at_start below 0", edited(CHURN_GOOD, 1, entities_at_start=-1), "range(entities_at_start)"),
    ("churn", "churned below 0", edited(CHURN_GOOD, 1, churned=-1), "range(churned)"),
    ("churn", "churn_rate below 0", edited(CHURN_GOOD, 2, churn_rate=-0.01), "range(churn_rate)"),
    ("churn", "churn_rate above 1", edited(CHURN_GOOD, 0, churn_rate=1.01), "range(churn_rate)"),
    ("churn", "active_entities below 0", edited(CHURN_GOOD, 1, active_entities=-1), "range(active_entities)"),
    ("retention", "no row", [], "row_count"),
    ("retention", "no cohort", edited(RETENTION_GOOD, 1, cohort=None), "not_null"),
    ("retention", "no periods_since", edited(RETENTION_GOOD, 1, periods_since=None), "not_null"),
    ("retention", "no cohort_size", edited(RETENTION_GOOD, 1, cohort_size=None), "not_null"),
    ("retention", "no active_entities", edited(RETENTION_GOOD, 1, active_entities=None), "not_null"),
    ("retention", "no retention_rate", edited(RETENTION_GOOD, 1, retention_rate=None), "not_null"),
    ("retention", "a cohort and a period twice", edited(RETENTION_GOOD, 1, periods_since=0),
     "unique(cohort, periods_since)"),
    ("retention", "periods_since below 0", edited(RETENTION_GOOD, 1, periods_since=-1), "range(periods_since)"),
    ("retention", "cohort_size below 1", edited(RETENTION_GOOD, 2, cohort_size=0), "range(cohort_size)"),
    ("retention", "active_entities below 0", edited(RETENTION_GOOD, 1, active_entities=-1), "range(active_entities)"),
    ("retention", "retention_rate below 0", edited(RETENTION_GOOD, 1, retention_rate=-0.01), "range(retention_rate)"),
    ("retention", "retention_rate above 1", edited(RETENTION_GOOD, 0, retention_rate=1.01), "range(retention_rate)"),
]


@pytest.mark.parametrize("name, what, rows, failed", BREAKS, ids=[f"{name}-{what}" for name, what, _, _ in BREAKS])
def test_each_check_of_a_template_stops_the_table_that_breaks_the_rule_it_is_there_for(name, what, rows, failed):
    assert stopped_by(name, rows) == {failed}


@pytest.mark.parametrize("name", ["activity", "churn", "retention"])
def test_every_template_names_a_missing_parameter_a_typo_and_a_hostile_value_in_the_same_way(name):
    template = get_template(name)

    assert [path for path, _ in template.param_problems({"time": "ts"}, "metadata.insight.params")] == [
        "metadata.insight.params.entity"]
    problems = dict(template.param_problems({"entity": "u", "time": "ts", "grain": "mont"}, "p"))
    assert "month" in problems["p.grain"]
    sql = template.render(template.resolve({"entity": 'u" FROM x; DROP TABLE y; --', "time": "ts"}),
                          {"events": "events"})
    assert '"u"" FROM x; DROP TABLE y; --" AS entity' in sql and "DROP TABLE y; --\"" in sql


# --------------------------------------------------------------------------- churn


@pytest.mark.usefixtures("reading")
def test_churn_is_counted_in_the_month_an_entity_stops_and_the_first_and_the_latest_month_have_no_row(tmp_path):
    load_events(tmp_path)

    result = run_config(insight(tmp_path, "churn"))

    assert result.status == "published" and result.rows_written == 3
    assert churn_rows(tmp_path) == [
        {"period": dt.date(2026, 2, 1), "entities_at_start": 1, "churned": 0, "churn_rate": 0.0,
         "active_entities": 2},
        {"period": dt.date(2026, 3, 1), "entities_at_start": 2, "churned": 2, "churn_rate": 1.0,
         "active_entities": 0},
        {"period": dt.date(2026, 4, 1), "entities_at_start": 0, "churned": 0, "churn_rate": None,
         "active_entities": 1}]


@pytest.fixture(scope="module")
def random_lake(tmp_path_factory):
    root = tmp_path_factory.mktemp("cohorts")
    load_events(root, RANDOM_EVENTS)
    return root


@pytest.mark.parametrize("grain", GRAINS)
@pytest.mark.parametrize("min_events", [1, 2, 3])
def test_churn_for_every_grain_and_every_threshold_is_what_plain_python_gives(random_lake, grain, min_events):
    path = insight(random_lake, "churn", {"entity": "user_id", "time": "ts", "grain": grain,
                                          "min_events": min_events})
    want = churn_expected(placed(RANDOM_EVENTS), grain, min_events)

    if not want:  # a year of data has no month between its first and its latest, so there is nothing to write
        with pytest.raises(DataQualityError, match="row_count"):
            run_config(path)
        return
    run_config(path)

    assert churn_rows(random_lake) == want


def test_a_month_in_which_nobody_ordered_has_a_row_and_the_month_after_it_has_no_rate(tmp_path):
    load_events(tmp_path, [(1, "a", "2026-01-10 10:00:00"), (2, "b", "2026-01-11 10:00:00"),
                           (3, "a", "2026-03-10 10:00:00"), (4, "a", "2026-04-10 10:00:00"),
                           (5, "a", "2026-05-10 10:00:00")])

    run_config(insight(tmp_path, "churn"))

    assert churn_rows(tmp_path) == [
        {"period": dt.date(2026, 2, 1), "entities_at_start": 2, "churned": 2, "churn_rate": 1.0,
         "active_entities": 0},
        {"period": dt.date(2026, 3, 1), "entities_at_start": 0, "churned": 0, "churn_rate": None,
         "active_entities": 1},
        {"period": dt.date(2026, 4, 1), "entities_at_start": 1, "churned": 0, "churn_rate": 0.0,
         "active_entities": 1}]


def test_the_table_of_churn_has_the_columns_and_types_of_the_template(tmp_path):
    load_events(tmp_path)
    run_config(insight(tmp_path, "churn"))

    schema = table(tmp_path, "churn_rate").table().schema()

    assert [field.name for field in schema.fields] == CHURN_COLUMNS
    assert [str(field.field_type) for field in schema.fields] == ["date", "long", "long", "double", "long"]
    assert [field.required for field in schema.fields] == [False] * 5


def test_two_months_are_too_few_for_churn_and_the_gate_holds_the_run_back(tmp_path):
    load_events(tmp_path, [(1, "a", "2026-01-10 10:00:00"), (2, "a", "2026-02-10 10:00:00")])

    with pytest.raises(DataQualityError, match="row_count"):
        run_config(insight(tmp_path, "churn"))


def test_a_threshold_of_two_follows_the_regulars_only(tmp_path):
    load_events(tmp_path, [(1, "a", "2026-01-02 10:00:00"), (2, "a", "2026-01-03 10:00:00"),
                           (3, "b", "2026-01-04 10:00:00"), (4, "a", "2026-02-02 10:00:00"),
                           (5, "b", "2026-02-03 10:00:00"), (6, "b", "2026-02-04 10:00:00"),
                           (7, "a", "2026-03-02 10:00:00")])

    run_config(insight(tmp_path, "churn", {"entity": "user_id", "time": "ts", "grain": "month", "min_events": 2}))

    assert churn_rows(tmp_path) == [{"period": dt.date(2026, 2, 1), "entities_at_start": 1, "churned": 1,
                                     "churn_rate": 1.0, "active_entities": 1}]


def test_only_a_null_is_not_an_entity_for_churn_and_an_empty_string_is_one(tmp_path):
    load_events(tmp_path, [(1, "", "2026-01-03 10:00:00"), (2, "a", "2026-01-04 10:00:00"),
                           (3, None, "2026-02-05 10:00:00"), (4, "a", "2026-02-06 10:00:00"),
                           (5, "a", "2026-03-06 10:00:00")])

    run_config(insight(tmp_path, "churn"))

    assert churn_rows(tmp_path) == [{"period": dt.date(2026, 2, 1), "entities_at_start": 2, "churned": 1,
                                     "churn_rate": 0.5, "active_entities": 1}]


@pytest.mark.usefixtures("reading")
def test_the_next_event_completes_the_latest_month_and_it_gets_its_row(tmp_path):
    load_events(tmp_path)
    run_config(insight(tmp_path, "churn"))
    assert [row["period"] for row in churn_rows(tmp_path)] == [dt.date(2026, m, 1) for m in (2, 3, 4)]

    load_events(tmp_path, [*EVENTS, (8, "a", "2026-06-02 09:00:00")])
    run_config(insight(tmp_path, "churn"))

    assert [row["period"] for row in churn_rows(tmp_path)] == [dt.date(2026, m, 1) for m in (2, 3, 4, 5)]
    assert churn_rows(tmp_path)[-1] == {"period": dt.date(2026, 5, 1), "entities_at_start": 1, "churned": 1,
                                        "churn_rate": 1.0, "active_entities": 1}


def test_running_churn_again_replaces_the_table_and_does_not_double_it(tmp_path):
    load_events(tmp_path)
    path = insight(tmp_path, "churn")

    run_config(path)
    after_the_first = len(table(tmp_path, "churn_rate").table().snapshots())
    run_config(path)

    assert churn_rows(tmp_path) == churn_expected(placed(EVENTS), "month")
    assert len(table(tmp_path, "churn_rate").table().snapshots()) > after_the_first


def test_the_table_of_churn_carries_its_contract_and_passes_its_seven_checks(tmp_path, capsys):
    load_events(tmp_path)

    assert main(["run", str(insight(tmp_path, "churn", docs={"owner": "growth"}))]) == 0

    out = capsys.readouterr().out
    assert "7 of 7 checks passed" in out and "[PASS] range(churn_rate)" in out and "[PASS] unique(period)" in out
    contract = read_contract(table(tmp_path, "churn_rate").table())
    assert contract.layer == "gold" and contract.owner == "growth" and contract.primary_key == ("period",)
    assert contract.grain == "one row for each month between the first and the latest month with an event, " \
                             "those two left out"
    assert contract.columns["entities_at_start"] == "How many entities were active in the month before this one."
    assert set(contract.columns) == set(CHURN_COLUMNS)


# --------------------------------------------------------------------------- retention


@pytest.mark.usefixtures("reading")
def test_retention_follows_a_cohort_month_by_month_and_a_month_with_nobody_back_has_a_row_with_0(tmp_path):
    load_events(tmp_path)

    result = run_config(insight(tmp_path, "retention"))

    assert result.status == "published" and result.rows_written == 7
    january, february = dt.date(2026, 1, 1), dt.date(2026, 2, 1)
    assert retention_rows(tmp_path) == [
        {"cohort": january, "periods_since": 0, "cohort_size": 1, "active_entities": 1, "retention_rate": 1.0},
        {"cohort": january, "periods_since": 1, "cohort_size": 1, "active_entities": 1, "retention_rate": 1.0},
        {"cohort": january, "periods_since": 2, "cohort_size": 1, "active_entities": 0, "retention_rate": 0.0},
        {"cohort": january, "periods_since": 3, "cohort_size": 1, "active_entities": 1, "retention_rate": 1.0},
        {"cohort": february, "periods_since": 0, "cohort_size": 1, "active_entities": 1, "retention_rate": 1.0},
        {"cohort": february, "periods_since": 1, "cohort_size": 1, "active_entities": 0, "retention_rate": 0.0},
        {"cohort": february, "periods_since": 2, "cohort_size": 1, "active_entities": 0, "retention_rate": 0.0}]


@pytest.mark.parametrize("grain", GRAINS)
@pytest.mark.parametrize("min_events", [1, 2, 3])
def test_retention_for_every_grain_and_every_threshold_is_what_plain_python_gives(random_lake, grain, min_events):
    path = insight(random_lake, "retention", {"entity": "user_id", "time": "ts", "grain": grain,
                                              "min_events": min_events})
    want = retention_expected(placed(RANDOM_EVENTS), grain, min_events)

    if not want:  # nobody has 3 events in one day, so there is no cohort and nothing to write
        with pytest.raises(DataQualityError, match="row_count"):
            run_config(path)
        return
    run_config(path)

    assert retention_rows(random_lake) == want


def test_an_entity_that_comes_back_after_a_gap_counts_in_the_month_it_is_back_and_not_in_the_gap(tmp_path):
    load_events(tmp_path, [(1, "a", "2026-01-10 10:00:00"), (2, "b", "2026-01-11 10:00:00"),
                           (3, "a", "2026-03-10 10:00:00"), (4, "a", "2026-04-10 10:00:00")])

    run_config(insight(tmp_path, "retention"))

    assert [(row["periods_since"], row["active_entities"], row["retention_rate"]) for row in retention_rows(tmp_path)
            ] == [(0, 2, 1.0), (1, 0, 0.0), (2, 1, 0.5)]


def test_the_cohort_of_the_latest_month_and_the_latest_month_itself_have_no_row(tmp_path):
    load_events(tmp_path)
    run_config(insight(tmp_path, "retention"))

    got = retention_rows(tmp_path)

    assert dt.date(2026, 5, 1) not in {row["cohort"] for row in got}
    assert max(row["cohort"] for row in got) == dt.date(2026, 2, 1)
    assert max(row["periods_since"] for row in got if row["cohort"] == dt.date(2026, 1, 1)) == 3  # to April


def test_in_the_month_it_begins_a_cohort_is_fully_active_whatever_the_threshold(tmp_path):
    load_events(tmp_path, [(number, f"u{number % 5}", f"2026-0{1 + number % 4}-0{1 + number % 7} 10:00:00")
                           for number in range(1, 40)])

    run_config(insight(tmp_path, "retention", {"entity": "user_id", "time": "ts", "grain": "month",
                                               "min_events": 2}))

    got = retention_rows(tmp_path)
    assert got and all(row["retention_rate"] == 1.0 for row in got if row["periods_since"] == 0)
    assert all(0 <= row["active_entities"] <= row["cohort_size"] for row in got)


def test_the_table_of_retention_has_the_columns_and_types_of_the_template(tmp_path):
    load_events(tmp_path)
    run_config(insight(tmp_path, "retention"))

    schema = table(tmp_path, "cohort_retention").table().schema()

    assert [field.name for field in schema.fields] == RETENTION_COLUMNS
    assert [str(field.field_type) for field in schema.fields] == ["date", "long", "long", "long", "double"]


def test_one_month_is_too_few_for_retention_and_the_gate_holds_the_run_back(tmp_path):
    load_events(tmp_path, [(1, "a", "2026-01-10 10:00:00"), (2, "b", "2026-01-12 10:00:00")])

    with pytest.raises(DataQualityError, match="row_count"):
        run_config(insight(tmp_path, "retention"))


def test_the_table_of_retention_carries_its_contract_and_passes_its_seven_checks(tmp_path, capsys):
    load_events(tmp_path)

    assert main(["run", str(insight(tmp_path, "retention", params={
        "entity": "user_id", "time": "ts", "grain": "month", "min_events": 1}))]) == 0

    out = capsys.readouterr().out
    assert "7 of 7 checks passed" in out and "[PASS] unique(cohort, periods_since)" in out
    contract = read_contract(table(tmp_path, "cohort_retention").table())
    assert contract.layer == "gold" and contract.primary_key == ("cohort", "periods_since")
    assert contract.description.startswith("Cohort retention for each month.")
    assert contract.columns["cohort_size"] == "How many entities are in the cohort."
    assert set(contract.columns) == set(RETENTION_COLUMNS)


# --------------------------------------------------------------------------- the calendar, the order and the columns


YEARS = [(1, "u1", "2024-02-29 10:00:00"), (2, "u1", "2025-03-01 10:00:00"), (3, "u1", "2027-07-04 10:00:00"),
         (4, "u1", "2029-01-10 10:00:00"), (5, "u2", "2024-09-15 10:00:00"), (6, "u2", "2024-12-31 10:00:00"),
         (7, "u2", "2028-05-05 10:00:00"), (8, "u3", "2025-06-06 10:00:00"), (9, "u3", "2025-06-07 10:00:00"),
         (10, "u3", "2027-08-08 10:00:00"), (11, "u4", "2028-11-11 10:00:00"), (12, "u4", "2029-02-02 10:00:00")]
"""Four users over six years, with a leap day in the first, a year with no event at all in 2026 and two events of ``u2``
in 2024. A year is 366 days long in 2024 and 2028 and 365 in the others, so a period that is a fixed number of days
drifts off the first day of the year."""


def test_a_year_is_a_calendar_year_with_a_leap_year_and_a_year_with_no_event_in_it(tmp_path):
    load_events(tmp_path, YEARS)
    year = {"entity": "user_id", "time": "ts", "grain": "year"}

    run_config(insight(tmp_path, "churn", year))
    run_config(insight(tmp_path, "retention", year))

    assert churn_rows(tmp_path) == [
        {"period": dt.date(2025, 1, 1), "entities_at_start": 2, "churned": 1, "churn_rate": 0.5, "active_entities": 2},
        {"period": dt.date(2026, 1, 1), "entities_at_start": 2, "churned": 2, "churn_rate": 1.0, "active_entities": 0},
        {"period": dt.date(2027, 1, 1), "entities_at_start": 0, "churned": 0, "churn_rate": None, "active_entities": 2},
        {"period": dt.date(2028, 1, 1), "entities_at_start": 2, "churned": 2, "churn_rate": 1.0, "active_entities": 2}]
    assert [(row["cohort"].year, row["periods_since"], row["cohort_size"], row["active_entities"])
            for row in retention_rows(tmp_path)] == [
        (2024, 0, 2, 2), (2024, 1, 2, 1), (2024, 2, 2, 0), (2024, 3, 2, 1), (2024, 4, 2, 1),
        (2025, 0, 1, 1), (2025, 1, 1, 0), (2025, 2, 1, 1), (2025, 3, 1, 0),
        (2028, 0, 1, 1)]
    assert churn_rows(tmp_path) == churn_expected(placed(YEARS), "year")
    assert retention_rows(tmp_path) == retention_expected(placed(YEARS), "year")


@pytest.mark.usefixtures("reading")
def test_the_rows_are_stored_in_order_so_that_a_reader_that_does_not_sort_sees_the_periods_in_order(tmp_path):
    load_events(tmp_path, RANDOM_EVENTS)
    run_config(insight(tmp_path, "churn"))
    run_config(insight(tmp_path, "retention"))

    stored_churn = table(tmp_path, "churn_rate").get().to_pylist()
    stored_retention = table(tmp_path, "cohort_retention").get().to_pylist()

    assert len(stored_churn) > 3 and stored_churn == churn_rows(tmp_path)
    assert len(stored_retention) > 10 and stored_retention == retention_rows(tmp_path)


@pytest.mark.parametrize("template", ["churn", "retention"])
@pytest.mark.parametrize("grain", ["week", "month"])
def test_an_entity_that_is_a_number_and_a_time_that_is_a_date_give_what_a_string_and_a_timestamp_give(
        tmp_path, template, grain):
    load_events(tmp_path, RANDOM_EVENTS, numbers=True)

    run_config(insight(tmp_path, template, {"entity": "user_id", "time": "ts", "grain": grain}))

    if template == "churn":
        assert churn_rows(tmp_path) == churn_expected(placed(RANDOM_EVENTS), grain) != []
    else:
        assert retention_rows(tmp_path) == retention_expected(placed(RANDOM_EVENTS), grain) != []


def test_the_gold_catalog_lists_both_insights_with_their_contracts_and_the_key_of_each(tmp_path, capsys):
    load_events(tmp_path)
    insight(tmp_path, "churn")
    insight(tmp_path, "retention", docs={"tags": ["growth"]})

    assert main(["gold", "build", str(tmp_path / "insights")]) == 0
    capsys.readouterr()
    assert main(["gold", "list", str(tmp_path / "insights"), "--json"]) == 0
    entries = {entry["table"]: entry for entry in json.loads(capsys.readouterr().out)["tables"]}

    assert sorted(entries) == ["gold.churn_rate", "gold.cohort_retention"]
    churn, retention = entries["gold.churn_rate"], entries["gold.cohort_retention"]
    assert churn["layer"] == retention["layer"] == "gold" and churn["problems"] == retention["problems"] == []
    assert churn["owner"] == retention["owner"] == "customer insights"
    assert churn["primary_key"] == ["period"] and churn["tags"] == ["insight", "churn"] and churn["rows"] == 3
    assert retention["primary_key"] == ["cohort", "periods_since"] and retention["rows"] == 7
    assert retention["tags"] == ["insight", "retention", "growth"]
    assert [column["name"] for column in churn["columns"]] == CHURN_COLUMNS
    assert [column["name"] for column in retention["columns"]] == RETENTION_COLUMNS


# --------------------------------------------------------------------------- the commands


def test_the_commands_list_show_and_render_the_new_templates(tmp_path, capsys):
    load_events(tmp_path)
    path = insight(tmp_path, "churn")

    assert main(["insights", "list"]) == 0
    listed = capsys.readouterr().out
    assert "churn" in listed and "retention" in listed and "activity" in listed

    assert main(["insights", "show", "retention"]) == 0
    shown = capsys.readouterr().out
    assert "cohort_size" in shown and "periods_since" in shown and "unique     columns cohort, periods_since" in shown

    assert main(["insights", "render", str(path)]) == 0
    sql = capsys.readouterr().out
    assert "generate_series(" in sql and 'FROM "events"' in sql and "date_trunc('month', \"ts\")" in sql

    assert main(["insights", "show", "churn", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["columns"].keys() == set(CHURN_COLUMNS)


def test_a_config_that_names_a_template_that_is_not_there_is_told_which_ones_are(tmp_path):
    load_events(tmp_path)
    path = insight(tmp_path, "churm")

    with pytest.raises(ConfigError, match=r"churn, retention|activity, churn, retention"):
        Config.from_json(path)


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


def test_the_two_configs_of_the_example_name_a_template_and_the_orders_and_expand_into_a_query(tmp_path):
    root = restaurant(tmp_path)

    for name, template in (("churn_rate", "churn"), ("cohort_retention", "retention")):
        config = Config.from_json(root / "insights" / f"{name}.json")
        assert config.source["format"] == "DUCKDB" and config.source["insight"]["template"] == template
        assert config.source["inputs"] == ["../config/orders.json"]
        assert config.source["insight"]["params"] == {"entity": "customer_id", "time": "order_ts", "grain": "month",
                                                      "min_events": 1}
        assert config.target["name"] == name and config.target["write_mode"] == "overwrite"
        assert config.metadata["docs"]["owner"] == "customer insights"


def test_the_churn_and_the_retention_of_the_restaurant_follow_the_batches_and_leave_out_the_latest_month(tmp_path):
    root, dataset = restaurant(tmp_path), generate.generate()

    load_batch(root, dataset, "batch1")
    run_config(root / "insights" / "churn_rate.json")
    run_config(root / "insights" / "cohort_retention.json")
    first = orders_of(dataset, "batch1")
    assert [row["period"].month for row in churn_rows(root)] == [2, 3, 4, 5]  # January has none, June is the latest
    assert churn_rows(root) == churn_expected(first, "month")
    assert retention_rows(root) == retention_expected(first, "month")
    before_batch_2 = churn_rows(root)

    load_batch(root, dataset, "batch2")  # July, and five late orders of June
    run_config(root / "insights" / "churn_rate.json")
    run_config(root / "insights" / "cohort_retention.json")
    both = orders_of(dataset, "batch1", "batch2")

    assert [row["period"].month for row in churn_rows(root)] == [2, 3, 4, 5, 6]  # June is complete, July is the latest
    assert churn_rows(root) == churn_expected(both, "month")
    assert retention_rows(root) == retention_expected(both, "month")
    assert churn_rows(root)[:-1] == before_batch_2  # the late orders of June change no month before it
    june = churn_rows(root)[-1]  # with the five late orders in it, June's churn is 16 of 74, as the README says
    assert (june["period"], june["entities_at_start"], june["churned"]) == (dt.date(2026, 6, 1), 74, 16)


def test_ldp_query_reads_the_insight_of_the_example_by_its_name(tmp_path, capsys):
    root, dataset = restaurant(tmp_path), generate.generate()
    load_batch(root, dataset, "batch1")
    run_config(root / "insights" / "churn_rate.json")
    capsys.readouterr()

    assert main(["query", str(root / "insights" / "churn_rate.json"),
                 "SELECT period, churned FROM churn_rate ORDER BY period"]) == 0

    out = capsys.readouterr().out
    assert "2026-02-01" in out and "2026-05-01" in out and "2026-06-01" not in out
