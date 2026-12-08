"""Running an insight: ``ldp run`` of a config with a ``metadata.insight``, the table it writes and the commands around.

The events here are a Parquet file in ``tmp_path`` that a config loads into an Iceberg table, and the insight reads that
table through DuckDB. The rows of every table are worked out again in plain Python and compared. Where DuckDB's iceberg
extension is not installed the tables are registered in memory, which gives the same rows, so no test needs it.
"""

import datetime as dt
import json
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
from local_data_platform.exceptions import DataQualityError
from local_data_platform.format.iceberg import Iceberg
from local_data_platform.gold.build import BUILT, build_gold, find_gold
from local_data_platform.insights import get_template
from local_data_platform.pipeline.builders import duckdb_from_config

pytest.importorskip("duckdb")

EVENTS = [
    (1, "a", "2026-01-03 10:00:00"), (2, "a", "2026-01-15 11:00:00"), (3, "b", "2026-01-20 09:00:00"),
    (4, "a", "2026-02-01 08:00:00"), (5, "c", "2026-02-02 08:00:00"), (6, "c", "2026-02-03 08:00:00"),
    (7, "c", "2026-02-10 08:00:00"), (8, "b", "2026-03-05 12:00:00"), (9, None, "2026-03-06 12:00:00"),
    (10, "d", None)]
"""Ten events. The ninth has no user and the tenth has no time, so neither can be placed."""

PARAMS = {"entity": "user_id", "time": "ts", "grain": "month"}
COLUMNS = ["period", "events", "active_entities", "complete"]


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


def load_events(root: Path, events=EVENTS, *, run: bool = True) -> Path:
    """A config that loads ``landing/events.parquet`` into ``raw.events``, and the table when ``run`` is true."""
    (root / "landing").mkdir(parents=True, exist_ok=True)
    pq.write_table(pa.table({
        "event_id": pa.array([event[0] for event in events], pa.int64()),
        "user_id": pa.array([event[1] for event in events], pa.string()),
        "ts": pa.array([dt.datetime.fromisoformat(event[2]) if event[2] else None for event in events],
                       pa.timestamp("us"))}), root / "landing" / "events.parquet")
    path = write(root / "config" / "events.json", {"identifier": "events", "who": "ops", "metadata": {
        "source": {"name": "events", "format": "PARQUET", "path": "../landing/events.parquet"},
        "target": {"name": "events", "format": "ICEBERG", "write_mode": "overwrite",
                   "catalog": {"identifier": "raw", "warehouse_path": "../warehouse"}}}})
    if run:
        run_config(path)
    return path


def insight(root: Path, name: str = "activity", params: dict | None = None, **metadata) -> Path:
    """An insight config in ``insights/`` that reads the events and writes ``gold.<name>``."""
    return write(root / "insights" / f"{name}.json", {"identifier": name, "who": "customer insights", "metadata": {
        "insight": {"template": "activity", "inputs": {"events": "../config/events.json"},
                    "params": PARAMS if params is None else params},
        "target": {"name": name, "format": "ICEBERG",
                   "catalog": {"identifier": "gold", "warehouse_path": "../warehouse"}},
        **metadata}})


def table(root: Path, name: str, namespace: str = "gold") -> Iceberg:
    return Iceberg(name, {"identifier": namespace, "warehouse_path": str(root / "warehouse")})


def rows(root: Path, name: str = "activity") -> list[dict]:
    return sorted(table(root, name).get().to_pylist(), key=lambda row: row["period"])


def period_of(moment: dt.datetime, grain: str) -> dt.date:
    day = moment.date()
    return {"day": day, "week": day - dt.timedelta(days=day.weekday()), "month": day.replace(day=1),
            "quarter": day.replace(month=(day.month - 1) // 3 * 3 + 1, day=1),
            "year": day.replace(month=1, day=1)}[grain]


def expected(events_in, grain: str, min_events: int = 1) -> list[dict]:
    """The rows of the activity insight, worked out in plain Python and not in SQL."""
    events: Counter = Counter()
    by_entity: dict = defaultdict(Counter)
    for _, user, moment in events_in:
        if user is None or moment is None:
            continue
        period = period_of(dt.datetime.fromisoformat(moment), grain)
        events[period] += 1
        by_entity[period][user] += 1
    periods = sorted(events)
    return [{"period": period, "events": events[period],
             "active_entities": sum(count >= min_events for count in by_entity[period].values()),
             "complete": period != periods[-1]} for period in periods]


# --------------------------------------------------------------------------- the table


@pytest.mark.usefixtures("reading")
def test_an_insight_counts_the_events_and_the_active_entities_of_each_month(tmp_path):
    load_events(tmp_path)
    path = insight(tmp_path)

    result = run_config(path)

    assert result.status == "published" and result.rows_written == 3
    assert rows(tmp_path) == [
        {"period": dt.date(2026, 1, 1), "events": 3, "active_entities": 2, "complete": True},
        {"period": dt.date(2026, 2, 1), "events": 4, "active_entities": 2, "complete": True},
        {"period": dt.date(2026, 3, 1), "events": 1, "active_entities": 1, "complete": False}]


@pytest.mark.parametrize("grain", ["day", "week", "month", "quarter", "year"])
@pytest.mark.parametrize("min_events", [1, 2, 3])
def test_every_grain_and_every_threshold_gives_what_plain_python_gives(tmp_path, grain, min_events):
    load_events(tmp_path)
    run_config(insight(tmp_path, params={**PARAMS, "grain": grain, "min_events": min_events}))

    assert rows(tmp_path) == expected(EVENTS, grain, min_events)


def test_the_table_has_the_columns_and_types_of_the_template(tmp_path):
    load_events(tmp_path)
    run_config(insight(tmp_path))

    schema = table(tmp_path, "activity").table().schema()
    assert [field.name for field in schema.fields] == COLUMNS
    assert [str(field.field_type) for field in schema.fields] == ["date", "long", "long", "boolean"]


def test_a_run_does_not_call_the_key_that_says_where_the_source_came_from_ignored(tmp_path, caplog):
    load_events(tmp_path)

    run_config(insight(tmp_path))

    assert "are not used and are ignored" not in caplog.text


def test_a_table_with_no_event_that_can_be_placed_has_nothing_to_write_and_the_gate_holds_it_back(tmp_path):
    load_events(tmp_path, [(1, None, "2026-01-03 10:00:00"), (2, "a", None)])

    with pytest.raises(DataQualityError, match="row_count"):
        run_config(insight(tmp_path))


def test_only_a_null_is_not_an_entity_and_an_empty_string_is_one(tmp_path):
    load_events(tmp_path, [(1, "", "2026-01-03 10:00:00"), (2, "a", "2026-01-04 10:00:00"),
                           (3, None, "2026-01-05 10:00:00")])

    run_config(insight(tmp_path))

    assert rows(tmp_path) == [{"period": dt.date(2026, 1, 1), "events": 2, "active_entities": 2, "complete": False}]


def test_a_quarter_and_a_year_hold_the_events_of_every_month_in_them(tmp_path):
    load_events(tmp_path)
    run_config(insight(tmp_path, params={**PARAMS, "grain": "quarter"}))
    assert rows(tmp_path) == [{"period": dt.date(2026, 1, 1), "events": 8, "active_entities": 3, "complete": False}]


@pytest.mark.usefixtures("reading")
def test_the_latest_period_is_the_only_one_that_is_not_complete_and_the_next_event_completes_it(tmp_path):
    load_events(tmp_path)
    run_config(insight(tmp_path))
    assert [row["complete"] for row in rows(tmp_path)] == [True, True, False]

    load_events(tmp_path, [*EVENTS, (11, "a", "2026-04-02 09:00:00")])
    run_config(insight(tmp_path))

    assert [(row["period"], row["complete"]) for row in rows(tmp_path)] == [
        (dt.date(2026, 1, 1), True), (dt.date(2026, 2, 1), True), (dt.date(2026, 3, 1), True),
        (dt.date(2026, 4, 1), False)]


def test_running_again_replaces_the_table_and_does_not_double_it(tmp_path):
    load_events(tmp_path)
    path = insight(tmp_path)

    run_config(path)
    after_the_first = len(table(tmp_path, "activity").table().snapshots())
    run_config(path)

    assert rows(tmp_path) == expected(EVENTS, "month")
    assert len(table(tmp_path, "activity").table().snapshots()) > after_the_first  # it did write again


# --------------------------------------------------------------------------- the contract and the checks


def test_the_table_carries_the_contract_of_the_template(tmp_path):
    load_events(tmp_path)
    run_config(insight(tmp_path))

    contract = read_contract(table(tmp_path, "activity").table())

    assert contract.layer == "gold" and contract.owner == "customer insights"
    assert contract.grain == "one row for each month that has an event"
    assert contract.description.startswith("Events and active entities for each month.")
    assert contract.primary_key == ("period",)
    assert contract.columns["complete"].startswith("False for the latest month of the data")
    assert set(contract.columns) == set(COLUMNS)


def test_the_words_of_the_table_follow_the_parameters_of_the_config(tmp_path):
    load_events(tmp_path)
    run_config(insight(tmp_path, params={**PARAMS, "grain": "week", "min_events": 2}))

    contract = read_contract(table(tmp_path, "activity").table())

    assert contract.grain == "one row for each week that has an event"
    assert contract.columns["active_entities"] == "How many entities had 2 or more events in the week."


def test_a_config_can_say_who_owns_the_table_and_what_it_is_for(tmp_path):
    load_events(tmp_path)
    run_config(insight(tmp_path, docs={"owner": "growth", "description": "Monthly activity for the growth team.",
                                       "tags": ["growth"]}))

    contract = read_contract(table(tmp_path, "activity").table())

    assert contract.owner == "growth" and contract.description == "Monthly activity for the growth team."
    assert contract.layer == "gold" and contract.grain.startswith("one row for each month")
    # the tags are only in the config, as for every table, and the config has those of the template as well
    assert Config.from_json(tmp_path / "insights" / "activity.json").metadata["docs"]["tags"] == [
        "insight", "activity", "growth"]


def test_the_checks_of_the_template_run_and_are_reported(tmp_path, capsys):
    load_events(tmp_path)
    assert main(["run", str(insight(tmp_path))]) == 0
    out = capsys.readouterr().out
    assert "5 of 5 checks passed" in out and "[PASS] unique(period)" in out and "range(events)" in out


def test_a_check_of_the_config_is_added_to_those_of_the_template_and_a_failing_one_holds_the_run_back(tmp_path, capsys):
    load_events(tmp_path)
    path = insight(tmp_path, quality=[{"check": "range", "column": "events", "max": 2}])

    assert main(["run", str(path)]) == 3
    captured = capsys.readouterr()
    assert "range(events)" in captured.out + captured.err
    assert not (tmp_path / "warehouse" / "gold").exists() or table(tmp_path, "activity").get().num_rows == 0


def test_a_config_may_warn_instead_of_failing_and_the_table_is_written(tmp_path):
    load_events(tmp_path)
    path = insight(tmp_path, quality={"on_failure": "warn",
                                      "checks": [{"check": "range", "column": "events", "max": 2}]})

    assert main(["run", str(path)]) == 0
    assert rows(tmp_path) == expected(EVENTS, "month")


def test_a_target_that_says_append_gets_the_rows_of_every_run_added_because_the_checks_read_one_run(tmp_path):
    load_events(tmp_path)
    path = insight(tmp_path)
    data = json.loads(path.read_text())
    data["metadata"]["target"]["write_mode"] = "append"
    write(path, data)

    run_config(path)
    run_config(path)  # each run passes unique(period), which is a check of the rows that the run writes

    assert [row["period"] for row in rows(tmp_path)] == sorted([dt.date(2026, m, 1) for m in (1, 2, 3)] * 2)


def test_a_target_with_no_write_mode_overwrites_and_one_that_says_a_mode_keeps_it(tmp_path):
    load_events(tmp_path, run=False)
    plain = Config.from_json(insight(tmp_path, name="plain"))
    chosen = insight(tmp_path, name="chosen")
    data = json.loads(chosen.read_text())
    data["metadata"]["target"]["write_mode"] = "append"
    write(chosen, data)

    assert plain.target["write_mode"] == "overwrite"
    assert Config.from_json(chosen).target["write_mode"] == "append"


# --------------------------------------------------------------------------- render, list and show


def test_render_prints_the_sql_that_a_run_gives_to_duckdb(tmp_path, capsys):
    load_events(tmp_path)
    path = insight(tmp_path, params={**PARAMS, "min_events": 2})

    assert main(["insights", "render", str(path)]) == 0
    printed = capsys.readouterr().out.rstrip("\n")

    config = Config.from_json(path)
    assert printed == duckdb_from_config(config)._statement() == config.source["sql"]
    assert 'FROM "events"' in printed and "events >= 2" in printed and "date_trunc('month', \"ts\")" in printed


def test_render_as_json_names_the_template_the_inputs_and_every_parameter(tmp_path, capsys):
    load_events(tmp_path)
    assert main(["insights", "render", str(insight(tmp_path)), "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["config"] == "activity" and data["template"] == "activity"
    assert data["inputs"] == {"events": "../config/events.json"}
    assert data["params"] == {**PARAMS, "min_events": 1} and data["sql"].startswith("WITH events_by_entity")


def test_render_needs_an_insight_and_says_so_for_any_other_config(tmp_path, capsys):
    path = load_events(tmp_path, run=False)
    assert main(["insights", "render", str(path)]) == 1
    assert "is not an insight config. It has a metadata.source and no metadata.insight" in capsys.readouterr().err


def test_render_says_what_is_wrong_with_a_config_that_does_not_load(tmp_path, capsys):
    load_events(tmp_path, run=False)
    path = insight(tmp_path, params={**PARAMS, "grain": "hour"})
    assert main(["insights", "render", str(path)]) == 1
    assert ("metadata.insight.params.grain: 'hour' must be one of day, week, month, quarter, year"
            in capsys.readouterr().err)


def test_list_names_every_template_with_its_question(capsys):
    assert main(["insights", "list"]) == 0
    out = capsys.readouterr().out
    assert "activity        How many events there were and how many entities were active, for each period." in out
    assert "churn           How many of the entities that were active in one period were not active in the next" in out
    assert "churn_training  For each entity that was active in a period, what was known about it then" in out
    assert "funnel          How many sessions reached each step of an ordered list of events, for each period." in out
    assert "reply_rate      How many messages were answered within a time, and how fast, for each period." in out
    assert "retention       How many of the entities that began in one period are still active" in out
    assert "sessions        How many sessions there were, how long they lasted and how many events they held" in out
    assert "ldp insights show activity" in out


def test_list_as_json_has_every_template_in_full(capsys):
    assert main(["insights", "list", "--json"]) == 0
    [first, *_] = json.loads(capsys.readouterr().out)
    assert first == get_template("activity").to_dict()


def test_show_says_what_a_template_reads_takes_and_returns(capsys):
    assert main(["insights", "show", "activity"]) == 0
    out = capsys.readouterr().out
    for line in ("activity", "tables, each the dataset config that writes it", "parameters, in metadata.insight.params",
                 "entity      column   required", "grain       choice   default month",
                 "min_events  integer  default 1", "One of day, week, month, quarter, year.",
                 "How many events an entity needs in a period to be active in it. At least 1.",
                 "not_null   columns period, events, active_entities, complete",
                 "the table is gold, one row for each {grain} that has an event", "primary key period",
                 "quality checks, which a run has to pass before it writes", "unique     columns period", "example"):
        assert line in out, line
    assert '"template": "activity"' in out


def test_show_as_json_is_the_template_and_an_unknown_name_is_an_error_with_a_suggestion(capsys):
    assert main(["insights", "show", "activity", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["name"] == "activity"
    assert main(["insights", "show", "activty"]) == 1
    assert "Did you mean 'activity'?" in capsys.readouterr().err


def test_ldp_insights_with_no_command_prints_its_help_and_exits_with_one(capsys):
    assert main(["insights"]) == 1
    assert "list" in capsys.readouterr().out


# --------------------------------------------------------------------------- the commands around a table


@pytest.mark.usefixtures("reading")
def test_ldp_query_reads_the_table_of_an_insight_config(tmp_path, capsys):
    load_events(tmp_path)
    path = insight(tmp_path)
    assert main(["run", str(path)]) == 0
    capsys.readouterr()

    assert main(["query", str(path), "SELECT period, events FROM activity WHERE complete ORDER BY period"]) == 0
    cells = [line.split() for line in capsys.readouterr().out.splitlines()]
    assert cells[2:] == [["2026-01-01", "3"], ["2026-02-01", "4"], ["(2", "rows)"]]  # March is not complete


def test_ldp_gold_build_builds_an_insight_after_the_tables_it_reads_and_before_the_tables_that_read_it(tmp_path):
    load_events(tmp_path)
    insight(tmp_path)
    write(tmp_path / "insights" / "models" / "a_peak.sql", "SELECT max(events) AS peak_events FROM activity\n")
    write(tmp_path / "insights" / "a_peak.json", {"identifier": "a_peak", "who": "customer insights", "metadata": {
        "source": {"name": "a_peak", "format": "DUCKDB", "query_file": "models/a_peak.sql",
                   "inputs": ["activity.json"]},
        "target": {"name": "a_peak", "format": "ICEBERG", "write_mode": "overwrite",
                   "catalog": {"identifier": "gold", "warehouse_path": "../warehouse"}},
        "docs": {"layer": "gold", "description": "The busiest month.", "grain": "one row",
                 "columns": {"peak_events": "The most events in one month."}}}})

    found = find_gold(tmp_path / "insights")
    assert [item.path.name for item in found] == ["a_peak.json", "activity.json"]  # by name
    assert found[1].built_here and [path.name for path in found[1].inputs] == ["events.json"]

    result = build_gold(tmp_path / "insights")

    assert [(item.gold.path.name, item.status) for item in result.tables] == [
        ("activity.json", BUILT), ("a_peak.json", BUILT)]  # by what they read
    assert table(tmp_path, "a_peak").get().to_pylist() == [{"peak_events": 4}] and result.exit_code == 0


def test_the_gold_catalog_lists_an_insight_with_the_contract_of_its_template_and_the_tags_of_both(tmp_path, capsys):
    load_events(tmp_path)
    assert main(["run", str(insight(tmp_path, docs={"tags": ["growth"]}))]) == 0
    capsys.readouterr()

    assert main(["gold", "list", str(tmp_path / "insights"), "--json"]) == 0
    [entry] = json.loads(capsys.readouterr().out)["tables"]

    assert entry["table"] == "gold.activity" and entry["layer"] == "gold" and entry["owner"] == "customer insights"
    assert entry["grain"] == "one row for each month that has an event" and entry["primary_key"] == ["period"]
    assert entry["tags"] == ["insight", "activity", "growth"] and entry["rows"] == 3
    assert [column["name"] for column in entry["columns"]] == COLUMNS and entry["problems"] == []


def test_status_and_a_monitor_treat_an_insight_as_any_other_pipeline(tmp_path, capsys):
    load_events(tmp_path)
    sla = {"freshness": {"warn_after": {"count": 2, "period": "day"}, "error_after": {"count": 5, "period": "day"}},
           "volume": {"min_rows": 3}}
    path = insight(tmp_path, sla=sla)
    assert main(["run", str(path)]) == 0
    capsys.readouterr()

    assert main(["monitor", str(path)]) == 0
    monitors = capsys.readouterr().out
    assert "gold.activity  freshness    ok" in monitors and "gold.activity  volume.rows  ok" in monitors

    assert main(["status", str(tmp_path / "insights"), "--json"]) == 0
    [row] = json.loads(capsys.readouterr().out)
    assert row["pipeline"] == "activity" and row["table"] == "gold.activity" and row["rows"] == 3
    assert row["freshness"] == "ok" and row["volume"] == "ok" and row["owner"] == "customer insights"


def test_a_workflow_runs_an_insight_after_the_task_that_loads_its_events(tmp_path):
    load_events(tmp_path, run=False)
    insight(tmp_path)
    workflow = write(tmp_path / "workflows" / "nightly.json", {
        "apiVersion": "ldp/v1", "kind": "Workflow", "identifier": "nightly", "metadata": {},
        "tasks": [{"id": "load", "pipeline": "../config/events.json"},
                  {"id": "activity", "depends_on": ["load"], "pipeline": "../insights/activity.json"}]})

    assert main(["workflow", "run", str(workflow), "--window", "2026-08-01/2026-08-02"]) == 0
    assert rows(tmp_path) == expected(EVENTS, "month")


# --------------------------------------------------------------------------- what goes wrong


def test_an_insight_that_reads_a_table_that_is_not_there_yet_says_which_pipeline_to_run_first(tmp_path, capsys):
    load_events(tmp_path, run=False)
    assert main(["run", str(insight(tmp_path))]) == 1
    err = capsys.readouterr().err
    assert "events.json writes" in err and "Run that pipeline first" in err


def test_a_column_that_the_table_does_not_have_is_named_by_duckdb_and_nothing_is_written(tmp_path, capsys):
    load_events(tmp_path)
    assert main(["run", str(insight(tmp_path, params={**PARAMS, "entity": "customer"}))]) == 1
    err = capsys.readouterr().err
    assert "the query failed over the inputs (events)" in err and "customer" in err
    assert not (tmp_path / "warehouse" / "gold").exists()


def test_a_column_name_that_is_an_attack_is_only_ever_a_column_name(tmp_path, capsys):
    load_events(tmp_path)
    attack = 'user_id" FROM events; DROP TABLE events; --'
    assert main(["run", str(insight(tmp_path, params={**PARAMS, "entity": attack}))]) == 1
    capsys.readouterr()
    assert table(tmp_path, "events", "raw").get().num_rows == 10  # the events are still there


def test_a_parameter_that_is_not_valid_stops_the_run_before_anything_is_read(tmp_path, capsys):
    load_events(tmp_path)
    assert main(["run", str(insight(tmp_path, params={**PARAMS, "min_events": 0}))]) == 1
    assert "metadata.insight.params.min_events: 0 must be at least 1" in capsys.readouterr().err


def test_an_unknown_template_is_named_with_the_templates_that_exist(tmp_path, capsys):
    load_events(tmp_path)
    path = insight(tmp_path)
    data = json.loads(path.read_text())
    data["metadata"]["insight"]["template"] = "weather"
    write(path, data)
    assert main(["run", str(path)]) == 1
    assert "metadata.insight.template: 'weather' is not an insight template. The templates are activity, churn, " \
           "churn_training, funnel, reply_rate, retention, sessions." in capsys.readouterr().err
