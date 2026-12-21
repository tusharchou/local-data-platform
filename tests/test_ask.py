"""``ldp ask``, the loop: a question in words, the read-only tools, and an answer that LDP confirms by running it.

No test here calls a model. The model is a script (``tests.ask_lake``): each turn is a response in the shape of the
Messages API, written by hand. The loop runs for real over a small lake of Iceberg tables, so the guard, the sandbox,
the allowlist, the row cap and the audit log are the real ones. The tests cover the answers (first try, after an error,
through a metric), the stops (attempts, steps, refusal, ``max_tokens``, an error of the API, an answer that is not
one), the rule that every printed row is LDP's own, the tables being read at the current release, a request to change
data, two catalogs at once, the transcript, and the Python API. What is sent to the model is in ``test_ask_requests``,
the command line is in ``test_ask_cli``, and the SDK wrapper is in ``test_ask_client``.
"""

from __future__ import annotations

import datetime as dt
import json
import subprocess
import sys
import time
from pathlib import Path

import pytest

duckdb = pytest.importorskip("duckdb")

from local_data_platform import metrics  # noqa: E402
from local_data_platform.ask import DEFAULT_CONTEXT_TOKENS, AskOptions, ask  # noqa: E402
from local_data_platform.ask.client import ModelAuthError, ModelUnavailable  # noqa: E402
from local_data_platform.ask.loop import (  # noqa: E402
    _error_text,
    _failure_without_paths,
    _own_text,
    _scrub,
    _without_paths,
    _withhold,
    normalize_sql,
    parse_answer,
    pin_tables,
)
from local_data_platform.ask import result as result_module  # noqa: E402
from local_data_platform.ask.paths import EDGE as _EDGE  # noqa: E402
from local_data_platform.ask.result import STATUSES, TRANSCRIPT_FORMAT, AskResult, write_transcript  # noqa: E402
from local_data_platform.exceptions import ConfigError  # noqa: E402
from local_data_platform.mcp_server.discovery import discover_tables  # noqa: E402
from local_data_platform.mcp_server.sandbox import DuckDBSandbox  # noqa: E402
from local_data_platform.mcp_server.tools import DEFAULT_QUERY_ROWS, LakeTools, ToolOutcome  # noqa: E402
from tests.ask_lake import (  # noqa: E402
    SENTINEL,
    D,
    Scripted,
    add_catalog,
    asked,
    build_lake,
    content_of,
    final,
    reply,
    text,
    thinking,
    tool_results,
    tool_use,
    usage,
)

BY_CITY = "SELECT city, sum(revenue) AS revenue FROM gold.gold_orders GROUP BY city ORDER BY city"
COUNT = "SELECT count(*) AS n FROM gold.gold_orders"
FULL = {"outcome": "answered", "answer": "x", "sql": "", "tables_used": [], "metrics_used": [], "assumptions": [],
        "missing": ""}


@pytest.fixture
def lake(tmp_path):
    return build_lake(tmp_path)


def run(lake, *turns, question="how is the business doing", **options):
    """Ask over the lake with a scripted model. Returns the result and the script, which holds the requests."""
    client = Scripted(*turns)
    options.setdefault("iceberg_audit", False)
    options.setdefault("audit_path", lake.root.parent / "audit.jsonl")
    options.setdefault("transcript_dir", lake.root.parent / "transcripts")
    return ask(question, configs=[lake.configs], client=client, **options), client


def audit(lake) -> list[dict]:
    path = lake.root.parent / "audit.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


# --------------------------------------------------------------------------- the answers


def test_a_question_is_answered_on_the_first_try_and_the_rows_are_the_ones_ldp_ran(lake):
    result, client = run(
        lake,
        reply(thinking(), tool_use("search_catalog", query="revenue by city")),
        reply(tool_use("describe_table", table="gold.gold_orders")),
        reply(tool_use("query", sql=BY_CITY)),
        final(answer="Delhi took 999.00 and Pune took 1.00.", sql=BY_CITY, tables_used=["gold.gold_orders"]))

    assert result.ok and result.status == "answered" and result.message is None and result.evidence == "sql"
    assert result.sql == BY_CITY and result.parameters == [] and result.metric_query is None
    assert result.rows == [["Delhi", "420.00"], ["Pune", "920.00"]]  # the rows of LDP's own run, not the words
    assert result.answer == "Delhi took 999.00 and Pune took 1.00."  # the model's claim, which the rows disprove
    assert [column["name"] for column in result.columns] == ["city", "revenue"]
    assert (result.row_count, result.truncated_rows) == (2, False)
    assert result.tables_used == ["gold.gold_orders"] and result.metrics_used == [] and result.assumptions == []
    assert len(client.requests) == 4 and result.usage.turns == 4
    assert [(attempt.tool, attempt.status, attempt.row_count) for attempt in result.attempts] == [("query", "ok", 2)]
    assert result.failed_attempts == 0 and result.missing is None


def test_a_query_that_fails_goes_back_as_an_error_result_with_the_hint_and_the_model_corrects_it(lake):
    broken = "SELECT revenue_total FROM gold.gold_orders"
    result, client = run(
        lake,
        reply(tool_use("query", sql=broken)),
        reply(tool_use("query", sql=COUNT)),
        final(answer="Four rows.", sql=COUNT))

    [failed] = tool_results(client.requests[1])
    assert failed["is_error"] is True
    error = content_of(failed)["error"]
    assert error["type"] == "QueryFailed" and "Binder Error" in error["message"] and "revenue_total" in error["message"]
    assert "revenue" in error["hint"] and "LINE 1" in error["context"]  # DuckDB's candidates and the caret
    [fine] = tool_results(client.requests[2])
    assert "is_error" not in fine and content_of(fine)["rows"] == [[4]]
    assert result.ok and result.rows == [[4]]
    assert [(attempt.sql, attempt.status) for attempt in result.attempts] == [(broken, "error"), (COUNT, "ok")]
    assert result.failed_attempts == 1 and "Binder Error" in result.attempts[0].error


def test_a_churn_question_is_answered_through_query_metric_and_ldp_runs_the_metric_again(lake):
    result, client = run(
        lake,
        reply(tool_use("list_metrics")),
        reply(tool_use("query_metric", metrics=["churn_rate"], by=["city"])),
        final(answer="Delhi loses more customers.", metrics_used=["churn_rate"], tables_used=["gold.gold_orders"]),
        question="which city has the most churn")

    assert result.ok and result.evidence == "metric" and result.metrics_used == ["churn_rate"]
    assert result.metric_query == {"metrics": ["churn_rate"], "by": ["city"]}
    assert [column["name"] for column in result.columns] == ["city", "churn_rate"]
    assert result.rows == [["Delhi", pytest.approx(32 / 144)], ["Pune", pytest.approx(19 / 190)]]
    assert "churned" in result.sql and "NULLIF" in result.sql  # the SQL that the metric compiles to, which ran
    assert [attempt.tool for attempt in result.attempts] == ["query_metric"]
    assert [item["tool"] for item in audit(lake)] == ["ask.list_metrics", "ask.query_metric", "ask.rerun.query_metric"]
    # the same number that ``ldp metrics query`` and the reports give, from the same release
    by_hand = metrics.query(lake.configs, "churn_rate", by="city").to_pylist()
    assert result.rows == [[row["city"], pytest.approx(row["churn_rate"])] for row in by_hand]


def test_the_sql_that_the_model_copies_from_query_metric_is_the_same_evidence_as_an_empty_sql(lake):
    def copy_the_sql(request):
        data = content_of(tool_results(request)[0])
        return final(answer="Pune 10 percent.", sql=data["sql"], metrics_used=["churn_rate"])

    copied, _ = run(lake, reply(tool_use("query_metric", metrics=["churn_rate"], by=["city"])), copy_the_sql)
    empty, _ = run(lake, reply(tool_use("query_metric", metrics=["churn_rate"], by=["city"])),
                   final(answer="Pune 10 percent.", metrics_used=["churn_rate"]))

    assert copied.evidence == empty.evidence == "metric"
    assert copied.rows == empty.rows and copied.sql == empty.sql and copied.metric_query == empty.metric_query


def test_a_metric_that_takes_filters_is_run_again_with_the_same_parameters(lake):
    arguments = {"metrics": ["revenue"], "by": ["restaurant"], "grain": "month", "filters": ["city=Delhi"],
                 "start": "2026-02-01", "end": "2026-02-28"}
    result, _ = run(lake, reply(tool_use("query_metric", **arguments)), final(metrics_used=["revenue"]))

    assert result.ok and result.metric_query == arguments
    assert result.rows == [["2026-02-01", "Chai Corner", 150.0]] and result.parameters == [
        "Delhi", "2026-02-01", "2026-02-28"]


def test_with_no_sql_in_the_answer_the_evidence_is_the_last_metric_query_that_ran(lake):
    first = {"metrics": ["revenue"], "by": ["city"]}
    last = {"metrics": ["orders"], "by": ["restaurant"]}
    result, _ = run(lake, reply(tool_use("query_metric", **first)), reply(tool_use("query_metric", **last)),
                    final(answer="Orders for each restaurant.", metrics_used=["orders"]))

    assert result.ok and result.evidence == "metric" and result.metric_query == last
    assert [column["name"] for column in result.columns] == ["restaurant", "orders"]
    assert [item["tool"] for item in audit(lake)] == ["ask.query_metric", "ask.query_metric", "ask.rerun.query_metric"]


def test_with_no_sql_the_evidence_is_the_last_metric_query_that_computed_the_metrics_the_answer_names(lake):
    first = {"metrics": ["revenue"], "by": ["city"]}
    both = {"metrics": ["orders", "revenue"], "by": ["restaurant"]}
    last = {"metrics": ["orders"], "by": ["restaurant"]}
    script = (reply(tool_use("query_metric", **first)), reply(tool_use("query_metric", **both)),
              reply(tool_use("query_metric", **last)))

    revenue, _ = run(lake, *script, final(metrics_used=["revenue"]))
    both_named, _ = run(lake, *script, final(metrics_used=["revenue", "orders"]))
    none_named, _ = run(lake, *script, final(metrics_used=[]))

    assert revenue.ok and revenue.metric_query == both  # the last one that computed revenue, and not the last one
    assert both_named.ok and both_named.metric_query == both
    assert none_named.ok and none_named.metric_query == last  # no name, so the last one
    assert [column["name"] for column in revenue.columns] == ["restaurant", "orders", "revenue"]


@pytest.mark.parametrize("called, named", [
    (["revenue,orders"], ["revenue", "orders"]),
    (["revenue,orders"], ["revenue"]),
    ([" revenue "], ["revenue"]),
], ids=["a list in one name", "one of them", "spaces around the name"])
def test_a_metric_query_stands_for_the_metrics_that_the_tool_says_it_computed_and_not_for_the_words_of_the_call(
        lake, called, named):
    result, _ = run(lake, reply(tool_use("query_metric", metrics=called)), final(metrics_used=named))

    assert result.ok and result.evidence == "metric" and result.metric_query == {"metrics": called}


def test_a_metric_query_that_failed_is_not_the_evidence_and_the_one_before_it_stays_the_evidence(lake):
    good = {"metrics": ["revenue"], "by": ["city"]}
    result, _ = run(lake, reply(tool_use("query_metric", **good)),
                    reply(tool_use("query_metric", metrics=["revenue"], by=["no_such_dimension"])),
                    final(metrics_used=["revenue"]))

    assert result.ok and result.metric_query == good and [item.status for item in result.attempts] == ["ok", "rejected"]
    assert [column["name"] for column in result.columns] == ["city", "revenue"]


def test_an_answer_that_names_a_metric_that_no_metric_query_computed_is_not_confirmed(lake):
    result, _ = run(lake, reply(tool_use("query_metric", metrics=["orders"])),
                    final(answer="Revenue was 1340.", metrics_used=["revenue", "churn_rate"]))

    assert not result.ok and result.status == "unconfirmed" and result.evidence is None and result.rows == []
    assert result.message.endswith("It named no SQL, and no metric query that computed revenue, churn_rate had run.")


def test_a_metric_answer_names_only_the_table_of_the_metric_among_the_tables_that_were_read(lake):
    result, _ = run(lake, reply(tool_use("query_metric", metrics=["revenue"])), final(metrics_used=["revenue"]),
                    catalogs=[lake.rides_spec])

    assert result.ok and [read.table for read in result.reads] == ["gold.gold_orders"]


def test_only_a_query_is_an_attempt_and_a_failure_of_another_tool_is_not_counted_against_the_limit(lake):
    result, _ = run(lake, reply(tool_use("sample_rows", table="gold.gold_orders", n=2)),
                    reply(tool_use("sample_rows", table="gold.no_such_table")),
                    reply(tool_use("describe_table", table="gold.no_such_table")),
                    final(outcome="cannot_answer", answer="x", missing="y"), max_attempts=1)

    assert result.status == "cannot_answer" and result.attempts == [] and result.failed_attempts == 0
    assert [item["tool"] for item in audit(lake)] == ["ask.sample_rows"] * 2 + ["ask.describe_table"]


def test_a_final_sql_that_the_model_never_ran_is_run_for_the_first_time_by_ldp(lake):
    result, client = run(lake, reply(tool_use("list_tables")), final(answer="Four.", sql=COUNT))

    assert result.ok and result.evidence == "sql" and result.rows == [[4]] and result.attempts == []
    assert [item["tool"] for item in audit(lake)] == ["ask.list_tables", "ask.rerun.query"]


def test_the_final_sql_is_matched_to_the_query_that_ran_with_its_spacing_and_semicolon_ignored(lake):
    spaced = BY_CITY.replace(" FROM", "\n  FROM").replace(" GROUP", "\n GROUP") + " ;"
    result, _ = run(lake, reply(tool_use("query", sql=BY_CITY)), final(sql=spaced))

    assert result.ok and result.sql == BY_CITY and result.rows == [["Delhi", "420.00"], ["Pune", "920.00"]]
    assert [item["tool"] for item in audit(lake)] == ["ask.query", "ask.rerun.query"]  # matched, so not run as new
    assert normalize_sql(spaced) == normalize_sql(BY_CITY) and normalize_sql("SELECT  1;") == "SELECT 1"


def test_a_final_sql_that_does_not_run_when_ldp_runs_it_is_not_confirmed(lake):
    result, _ = run(lake, reply(tool_use("list_tables")),
                    final(answer="It is 42.", sql="SELECT nothing FROM gold.gold_orders"))

    assert not result.ok and result.status == "rerun_failed" and result.rows == [] and result.evidence == "sql"
    assert "not confirmed" in result.message and "nothing" in result.message
    assert result.answer == "It is 42."  # kept for the transcript and --json, and never printed as an answer


@pytest.mark.parametrize("script", [
    [reply(tool_use("list_tables")), final(answer="There is one table, gold.gold_orders.")],
    [reply(tool_use("sample_rows", table="gold.gold_orders", n=2)), final(answer="The two biggest sold 90 and 40.")],
    [final(answer="Revenue was 1340.00.")],
], ids=["after list_tables", "after sample_rows", "with no tool call at all"])
def test_an_answer_that_no_query_backs_is_not_confirmed_and_is_never_an_answer(lake, script):
    result, _ = run(lake, *script)

    assert not result.ok and result.status == "unconfirmed" and result.evidence is None
    assert result.sql is None and result.rows == [] and result.columns == [] and result.row_count is None
    assert "no query backs" in result.message
    assert result.message.endswith("It named no SQL, and no metric query had run.")
    assert result.answer is not None  # kept for the transcript and --json, and never printed as an answer
    assert [read.table for read in result.reads] == ["gold.gold_orders"]


def test_an_answer_that_names_no_sql_after_a_plain_query_is_not_confirmed_by_that_query(lake):
    result, _ = run(lake, reply(tool_use("query", sql=BY_CITY)), final(answer="Pune took the most.", sql=""))

    assert result.status == "unconfirmed" and len(result.attempts) == 1 and result.rows == []


@pytest.mark.parametrize("sql", [
    "SELECT 'Delhi' AS city, 99999.00 AS revenue",
    "SELECT 1",
    "SELECT column_name FROM information_schema.columns WHERE table_name = 'gold_orders'",
    "SELECT table_name FROM duckdb_tables()",
], ids=["constants", "one", "information_schema", "table function"])
def test_an_answer_whose_sql_reads_no_table_of_the_lake_is_not_confirmed_and_prints_no_row(lake, sql):
    result, _ = run(lake, final(answer="Delhi took 99999.", sql=sql))

    assert not result.ok and result.status == "unconfirmed" and result.evidence == "sql" and result.sql == sql
    assert result.rows == [] and result.columns == [] and result.row_count is None
    assert result.message == ("the SQL of the answer reads no table of this lake, so the rows that it gives do not "
                              "come from the data and ldp cannot confirm the answer.")


def test_a_sql_that_reads_a_table_among_other_things_is_confirmed_and_the_read_says_only_what_it_read(lake):
    sql = "SELECT count(*) AS n, 'x' AS label FROM gold.gold_orders"
    result, _ = run(lake, final(sql=sql), catalogs=[lake.rides_spec])

    assert result.ok and result.rows == [[4, "x"]] and [read.table for read in result.reads] == ["gold.gold_orders"]


def test_a_value_that_the_model_wrote_into_its_sql_beside_a_table_is_printed_as_the_sql_gives_it(lake):
    # What is checked is that the SQL read a table, and not that every number comes from it, which is why the SQL is
    # printed above the rows and why the README says to read it. The table holds 420.00 for Delhi.
    sql = "SELECT 'Delhi' AS city, 99999 AS revenue FROM gold.gold_orders LIMIT 1"
    result, _ = run(lake, final(answer="Delhi took 99999.", sql=sql))

    assert result.ok and result.sql == sql and result.rows == [["Delhi", 99999]]
    assert [read.table for read in result.reads] == ["gold.gold_orders"]


NO_TABLE = ("the SQL of the answer reads no table of this lake, so the rows that it gives do not come from the data "
            "and ldp cannot confirm the answer.")


@pytest.mark.parametrize("sql", [
    "SELECT count(*) AS n FROM GOLD.GOLD_ORDERS",
    "SELECT count(*) AS n FROM Gold.Gold_Orders",
    'SELECT count(*) AS n FROM "GOLD"."GOLD_ORDERS"',
    "SELECT count(*) AS n FROM GOLD_ORDERS",
], ids=["capitals", "mixed case", "quoted capitals", "bare name in capitals"])
def test_a_table_is_read_in_whatever_case_the_model_writes_it_as_duckdb_reads_it(lake, sql):
    result, _ = run(lake, final(sql=sql))

    assert result.ok and result.rows == [[4]]
    assert [(read.table, read.release) for read in result.reads] == [("gold.gold_orders", "r1")]


def test_the_sql_that_query_metric_compiled_is_a_read_of_its_table_when_the_model_runs_it_with_query(lake):
    def run_it(request):
        return reply(tool_use("query", sql=content_of(tool_results(request)[0])["sql"]))

    def answer_with_it(request):
        return final(sql=content_of(tool_results(request, 2)[0])["sql"])

    result, _ = run(lake, reply(tool_use("query_metric", metrics=["orders"])), run_it, answer_with_it)

    assert result.ok and result.evidence == "sql" and "__ldp_pinned" in result.sql
    assert [str(value) for value in result.rows[0]] == ["140"]
    assert [(read.table, read.release) for read in result.reads] == [("gold.gold_orders", "r1")]


def test_a_cte_that_has_the_name_of_a_table_and_holds_constants_is_not_a_read_of_the_table(lake):
    made_up = "WITH gold_orders AS (SELECT 'Delhi' AS city, 99999.00 AS revenue) SELECT * FROM gold_orders"
    after_another = ("WITH gold_orders AS (SELECT 1 AS n), more AS (SELECT n + 1 AS n FROM gold_orders) "
                     "SELECT * FROM more")
    for sql in (made_up, after_another):
        result, _ = run(lake, final(answer="Delhi took 99999.", sql=sql))

        assert result.status == "unconfirmed" and result.evidence == "sql" and result.sql == sql
        assert result.rows == [] and result.columns == [] and result.message == NO_TABLE


def test_a_cte_that_reads_the_table_it_is_named_for_is_a_read_of_it(lake):
    sql = "WITH gold_orders AS (SELECT * FROM gold_orders WHERE city = 'Pune') SELECT count(*) AS n FROM gold_orders"
    result, _ = run(lake, final(sql=sql))

    assert result.ok and result.rows == [[2]] and [read.table for read in result.reads] == ["gold.gold_orders"]


def test_a_query_that_duckdb_cannot_serialize_still_reads_the_lake_when_it_needs_a_table_and_every_held_table_is_listed(
        lake, monkeypatch):
    monkeypatch.setattr(DuckDBSandbox, "tables_in", lambda self, sql: None)

    reads, _ = run(lake, final(sql=COUNT), catalogs=[lake.rides_spec])
    constants, _ = run(lake, final(sql="SELECT 'Delhi' AS city, 99999.00 AS revenue"), catalogs=[lake.rides_spec])

    assert reads.ok and sorted(read.table for read in reads.reads) == ["demo.rides", "gold.gold_orders"]
    assert constants.status == "unconfirmed" and constants.message == NO_TABLE  # tables_in does not decide this


def test_a_query_that_reads_files_of_the_lake_and_names_no_table_is_not_confirmed_since_its_version_is_unknown(
        lake, monkeypatch):
    monkeypatch.setattr(DuckDBSandbox, "tables_in", lambda self, sql: [])  # what a call to iceberg_scan gives

    result, _ = run(lake, final(sql=COUNT))

    assert result.status == "unconfirmed" and result.evidence == "sql" and result.rows == [] and not result.ok
    assert result.message == ("the SQL of the answer reads files of the lake and names no table, so ldp cannot say "
                              "which version of a table its rows come from and cannot confirm the answer.")


@pytest.mark.parametrize("identifier, name, sql", [
    ("Demo", "Rides", 'SELECT count(*) AS n FROM "Demo"."Rides"'),
    ("Demo", "Rides", "SELECT count(*) AS n FROM demo.rides"),
    ("Demo", "Rides", "SELECT count(*) AS n FROM RIDES"),
    ("main", "sales", "SELECT count(*) AS n FROM sales"),
    ("main", "sales", "SELECT count(*) AS n FROM main.sales"),
], ids=["as registered", "in lower case", "bare name in capitals", "main by its bare name", "main with its schema"])
def test_a_table_with_capitals_in_its_name_and_a_table_of_the_main_namespace_are_read_as_duckdb_reads_them(
        lake, tmp_path, identifier, name, sql):
    spec = add_catalog(tmp_path, identifier, name)
    result, _ = run(lake, final(sql=sql), catalogs=[spec])

    assert result.ok and result.rows == [[3]]
    assert [read.table for read in result.reads] == [f"{identifier}.{name}"]


def test_a_question_that_the_tables_cannot_answer_ends_with_what_is_missing(lake):
    result, _ = run(lake, reply(tool_use("search_catalog", query="headcount")),
                    final(outcome="cannot_answer", answer="No table holds employees.", missing="a table of employees",
                          assumptions=["headcount means employees"]), question="how many employees do we have")

    assert not result.ok and result.status == "cannot_answer"
    assert result.missing == "a table of employees" and result.message == "a table of employees"
    assert result.answer == "No table holds employees." and result.rows == [] and result.sql is None
    assert result.assumptions == ["headcount means employees"]


def test_the_rows_of_a_result_are_capped_at_the_row_limit_of_the_tools_and_say_so(lake):
    every_row = "SELECT month, city FROM gold.gold_orders ORDER BY month, city"
    result, _ = run(lake, reply(tool_use("query", sql=every_row)), final(sql=every_row), max_rows=3)

    assert result.ok and len(result.rows) == 3 and result.row_count == 3 and result.truncated_rows is True


def test_the_rerun_has_the_whole_row_cap_of_the_tools_and_not_the_default_of_the_query_tool(lake):
    count = DEFAULT_QUERY_ROWS + 25
    many = f"SELECT i, n FROM range({count}) AS t(i) CROSS JOIN (SELECT count(*) AS n FROM gold.gold_orders) AS c"
    result, client = run(lake, reply(tool_use("query", sql=many)), final(sql=many), max_rows=count + 10)

    [seen] = tool_results(client.requests[1])
    assert len(content_of(seen)["rows"]) == DEFAULT_QUERY_ROWS  # the model got the default of the query tool
    assert result.ok and len(result.rows) == result.row_count == count and result.truncated_rows is False


@pytest.mark.parametrize("asked, seen_rows", [({}, DEFAULT_QUERY_ROWS), ({"max_rows": 3}, 3)])
def test_the_metric_is_run_again_with_the_whole_row_cap_of_the_tools_and_not_the_one_the_model_asked_for(
        lake, asked, seen_rows):
    lake.ingest([("2026-03-01", "Pune", f"Restaurant {number:03d}", 1, D("1.00"), 1, 0) for number in range(150)])
    lake.release()
    arguments = {"metrics": ["orders"], "by": ["restaurant"], **asked}
    result, client = run(lake, reply(tool_use("query_metric", **arguments)), final(metrics_used=["orders"]),
                         max_rows=200)

    [seen] = tool_results(client.requests[1])
    assert len(content_of(seen)["rows"]) == seen_rows  # what the model asked for, or the default of the metric tool
    assert result.ok and len(result.rows) == result.row_count == 152 and result.truncated_rows is False
    assert result.metric_query == arguments  # what the model asked, and not the cap that the rerun adds


# --------------------------------------------------------------------------- the stops


def test_the_run_stops_after_the_failed_queries_that_were_allowed_and_prints_the_last_error(lake):
    result, client = run(
        lake, *[reply(tool_use("query", sql=f"SELECT nope{number} FROM gold.gold_orders")) for number in range(1, 6)],
        max_attempts=3)

    assert not result.ok and result.status == "attempts_exhausted" and len(client.requests) == 3
    assert "3 failed queries" in result.message and "--max-attempts" in result.message
    assert "The last error was: Binder Error" in result.message and "nope3" in result.message
    assert "\nhint: " in result.message and "\nLINE 1: SELECT nope3" in result.message  # DuckDB's hint and its caret
    assert "nope2" not in result.message and result.failed_attempts == 3


def test_the_run_stops_right_at_the_limit_and_does_not_run_the_rest_of_the_turn(lake):
    queries = [tool_use("query", sql=f"SELECT nope{number} FROM gold.gold_orders") for number in range(1, 4)]
    result, client = run(lake, reply(*queries), max_attempts=2)

    assert result.status == "attempts_exhausted" and len(client.requests) == 1
    assert [attempt.sql for attempt in result.attempts] == [query["input"]["sql"] for query in queries[:2]]
    assert [item["tool"] for item in audit(lake)] == ["ask.query", "ask.query"]  # the third was never run


def test_a_query_that_the_guard_rejects_counts_as_a_failed_attempt_like_any_other(lake):
    result, _ = run(lake, *[reply(tool_use("query", sql="DROP TABLE gold.gold_orders")) for _ in range(2)],
                    max_attempts=2)

    assert result.status == "attempts_exhausted" and [attempt.status for attempt in result.attempts] == [
        "rejected", "rejected"]
    assert "only read-only SELECT or WITH queries are allowed" in result.message


def test_the_run_stops_after_the_turns_that_were_allowed(lake):
    result, client = run(lake, *[reply(tool_use("list_tables")) for _ in range(5)], max_steps=3)

    assert not result.ok and result.status == "steps_exhausted" and len(client.requests) == 3
    assert "3 turns" in result.message and "--max-steps" in result.message and "No query had failed" in result.message
    assert result.usage.turns == 3 and [step.number for step in result.steps] == [1, 2, 3]


def test_the_final_answer_may_come_on_the_last_turn_that_is_allowed(lake):
    result, client = run(lake, reply(tool_use("query", sql=COUNT)), final(sql=COUNT), max_steps=2)

    assert result.ok and len(client.requests) == 2


def test_a_refusal_ends_the_run_with_the_category_and_without_a_traceback(lake):
    result, client = run(lake, reply(stop_reason="refusal", stop_details={
        "type": "refusal", "category": "cyber", "explanation": "The request was declined.", "recommended_model": None}))

    assert not result.ok and result.status == "refused" and len(client.requests) == 1
    assert result.message == "the model declined to answer in the category cyber: The request was declined."
    assert result.fallback_ran is False and result.rows == []


def test_a_refusal_after_a_fallback_says_that_the_fallback_declined_too_and_names_the_model_to_try(lake):
    fell_back = usage(iterations=[{"type": "message", "model": "claude-opus-5-5"},
                                  {"type": "fallback_message", "model": "claude-sonnet-5-5"}])
    result, _ = run(lake, reply(stop_reason="refusal", model="claude-sonnet-5-5", usage_=fell_back,
                                stop_details={"type": "refusal", "category": None, "explanation": None,
                                              "recommended_model": "claude-opus-4-8"}))

    assert result.status == "refused" and result.fallback_ran is True and result.served_by == "claude-sonnet-5-5"
    assert "declined to answer. The model that it falls back to declined too." in result.message
    assert "claude-opus-4-8" in result.message and "--model" in result.message


def test_a_reply_cut_off_by_max_tokens_ends_the_run_cleanly(lake):
    result, _ = run(lake, reply(thinking("a very long thought"), stop_reason="max_tokens"), max_tokens=500)

    assert not result.ok and result.status == "truncated"
    assert result.message == "the reply was cut off after 500 tokens (max_tokens), thinking included"


@pytest.mark.parametrize("error", [ModelUnavailable("the API answered 529: Overloaded", status_code=529),
                                   ModelAuthError("the API answered 401: invalid x-api-key", status_code=401)])
def test_an_error_of_the_api_ends_the_run_with_its_message_and_a_status(lake, error):
    result, client = run(lake, reply(tool_use("list_tables")), error)

    assert not result.ok and result.status == "model_error" and result.message == str(error)
    assert len(client.requests) == 2 and result.usage.turns == 1  # the turn that failed is not counted


@pytest.mark.parametrize("blocks, why", [
    ([text("It is 42.")], "is not JSON"),
    ([text("[1, 2]")], "not an object"),
    ([text("")], "has no text"),
    ([text(" \n ")], "has no text"),
    ([], "has no text"),
    ([text(json.dumps({"outcome": "answered"}))], "has no answer, sql"),
    ([text(json.dumps({**FULL, "outcome": "maybe"}))], "'maybe'"),
    ([text(json.dumps({**FULL, "tables_used": "gold.gold_orders"}))], "tables_used in the reply is not a list"),
    ([text(json.dumps({**FULL, "tables_used": [1, 2]}))], "tables_used in the reply is not a list of text"),
    ([text(json.dumps({**FULL, "assumptions": ["fine", None]}))], "assumptions in the reply is not a list of text"),
    ([text(json.dumps({**FULL, "sql": None}))], "sql in the reply is not text"),
])
def test_a_reply_that_is_not_the_answer_that_the_output_format_asks_for_ends_the_run(lake, blocks, why):
    result, _ = run(lake, reply(*blocks, stop_reason="end_turn"))

    assert not result.ok and result.status == "bad_answer" and why in result.message


def test_only_the_text_blocks_of_a_reply_are_read_as_the_answer():
    other = {"type": "summary", "text": "this is not the answer"}

    answer = parse_answer([other, text(json.dumps({**FULL, "answer": "ok"})), other])

    assert answer.answer == "ok"


SWITCH = {"type": "fallback", "from": {"model": "claude-opus-5-5"}, "to": {"model": "claude-opus-4-8"}}


def test_the_answer_is_read_after_the_last_fallback_block_when_words_before_it_spoil_the_json():
    body = json.dumps({**FULL, "answer": "ok"})
    half = len(body) // 2

    assert parse_answer([SWITCH, text(body)]).answer == "ok"
    assert parse_answer([text("Let me look at the tables."), SWITCH, text(body)]).answer == "ok"
    assert parse_answer([text(body[:half]), SWITCH, text(body[half:])]).answer == "ok"  # the fallback carried on
    assert parse_answer([text("one"), SWITCH, text("two"), SWITCH, text(body)]).answer == "ok"  # the last one counts
    with pytest.raises(ValueError, match=r"the reply is not JSON \(Expecting value: line 1 column 1 \(char 0\)\)"):
        parse_answer([text("Let me look at it. "), SWITCH, text('{"outcome":')])  # the error of the whole text


def test_text_before_a_fallback_block_is_not_dropped_when_there_is_no_fallback_in_the_reply():
    with pytest.raises(ValueError, match="the reply is not JSON"):
        parse_answer([text("Let me look. "), text(json.dumps(FULL))])


def test_a_run_whose_last_reply_has_words_before_the_fallback_block_still_answers(lake):
    body = {**FULL, "answer": "Four orders rows.", "sql": COUNT}
    result, _ = run(lake, reply(tool_use("query", sql=COUNT)),
                    reply(text("Let me look at it."), SWITCH, text(json.dumps(body))))

    assert result.ok and result.rows == [[4]] and result.fallback_ran is True


def test_the_answer_may_have_more_fields_than_the_output_format_asks_for():
    answer = parse_answer([text(json.dumps({**FULL, "answer": "ok", "confidence": 0.9}))])

    assert answer.answer == "ok" and answer.outcome == "answered" and not hasattr(answer, "confidence")


@pytest.mark.parametrize("stop_reason", ["pause_turn", "stop_sequence", "model_context_window_exceeded"])
def test_a_stop_that_the_loop_cannot_continue_from_ends_the_run_with_the_reason(lake, stop_reason):
    result, _ = run(lake, reply(text("hm"), stop_reason=stop_reason))

    assert result.status == "model_stopped" and stop_reason in result.message


def test_a_stop_for_a_tool_that_names_no_tool_ends_the_run(lake):
    result, _ = run(lake, reply(text("let me look"), stop_reason="tool_use"))

    assert result.status == "bad_answer" and "did not name one" in result.message


def test_a_response_that_has_no_content_ends_the_run(lake):
    result, _ = run(lake, {"stop_reason": "end_turn", "usage": usage()})

    assert not result.ok and result.status == "model_error" and result.message == "the API's response has no content"


# --------------------------------------------------------------------------- the tools that the model may use


def test_a_tool_that_is_not_offered_is_not_run_and_is_not_a_failed_attempt(lake):
    result, client = run(lake, reply(tool_use("profile_table", table="gold.gold_orders")),
                         final(outcome="cannot_answer", answer="x", missing="y"))

    [blocked] = tool_results(client.requests[1])
    assert blocked["is_error"] is True
    assert content_of(blocked)["error"]["type"] == "ToolNotOffered" and "not a tool of this run" in blocked["content"]
    assert audit(lake) == [] and result.failed_attempts == 0


def test_arguments_that_do_not_fit_the_schema_come_back_as_an_error_and_count_as_a_failed_query(lake):
    result, client = run(lake, reply(tool_use("query", max_rows=0)), reply(tool_use("query", sql=COUNT)),
                         final(sql=COUNT))

    [invalid] = tool_results(client.requests[1])
    assert invalid["is_error"] is True and content_of(invalid)["error"]["type"] == "InvalidArguments"
    assert result.ok and result.failed_attempts == 1 and result.attempts[0].status == "rejected"


def test_arguments_that_are_not_an_object_are_refused_like_missing_ones(lake):
    odd = {"type": "tool_use", "id": "toolu_odd", "name": "query", "input": "SELECT 1"}
    result, client = run(lake, reply(odd), final(outcome="cannot_answer", answer="x", missing="y"))

    [refused] = tool_results(client.requests[1])
    assert refused["is_error"] is True and refused["tool_use_id"] == "toolu_odd"
    assert content_of(refused)["error"]["message"] == "arguments must be an object"
    assert result.failed_attempts == 1 and result.attempts[0].arguments == {}


# --------------------------------------------------------------------------- a request to change data


def test_the_text_of_an_error_for_the_person_who_runs_the_command_is_what_the_tools_say_and_never_empty():
    plain = ToolOutcome(False, {}, "error", "the tool said no")
    nothing = ToolOutcome(False, {}, "error", None)
    full = ToolOutcome(False, {"error": {"message": "Binder Error: x", "hint": "try y", "context": "LINE 1: z"}},
                       "error", "x")
    bare = ToolOutcome(False, {"error": {"type": "InvalidArguments"}}, "error", "from the outcome")

    assert _error_text(plain) == "the tool said no" and _error_text(nothing) == "the call failed"
    assert _error_text(full) == "Binder Error: x\nhint: try y\nLINE 1: z"
    assert _error_text(bare) == "from the outcome"
    assert _withhold({"note": "no error key"}) == {"note": "no error key"}


def test_the_paths_of_a_table_that_is_not_built_and_of_a_table_that_could_not_be_read_are_left_out():
    listed = {"tables": [{"table": "gold.t", "source": "/home/me/lake/t.json", "row_count": 3,
                          "error": "[Errno 2] No such file or directory: '/home/me/lake/wh/t/metadata/v1.json'"}],
              "unavailable": [{"table": "gold.later", "source": "/home/me/lake/later.json",
                               "reason": "there is no catalog at /home/me/lake/nowhere/gold_catalog.db yet; run the "
                                         "pipeline first"},
                              {"table": "*", "source": "C:\\lake\\catalog.json",
                               "reason": "no catalog at C:\\lake\\db"},
                              "not a mapping"],
              "limits": {"max_rows": 500}}

    kept = _without_paths("list_tables", listed)

    assert kept["tables"] == [
        {"table": "gold.t", "row_count": 3, "error": "[Errno 2] No such file or directory: <path>"}]
    assert kept["unavailable"] == [
        {"table": "gold.later", "reason": "there is no catalog at <path> yet; run the pipeline first"},
        {"table": "*", "reason": "no catalog at <path>"}, "not a mapping"]
    assert kept["limits"] == {"max_rows": 500} and listed["tables"][0]["source"] == "/home/me/lake/t.json"
    searched = _without_paths("search_catalog", {"results": [{"table": "gold.t", "source": "keep"}],
                                                 "unavailable": listed["unavailable"][:1]})
    assert searched == {"results": [{"table": "gold.t", "source": "keep"}], "unavailable": [kept["unavailable"][0]]}
    described = _without_paths("describe_table", {"table": "gold.t", "location": "/a", "metadata_location": "/b",
                                                  "row_count": 3})
    assert described == {"table": "gold.t", "row_count": 3}
    assert _without_paths("query", {"rows": [["/a/b"]]}) == {"rows": [["/a/b"]]}  # a value of a table is not a path
    other = {"unavailable": [{"source": "/a/b.json", "reason": "at /a/b"}]}
    assert _without_paths("list_metrics", other) == other  # the filter is for the two tools that list tables
    assert _without_paths("list_tables", "text") == "text"


def test_an_error_of_a_table_that_could_not_be_read_has_no_path_wherever_it_is_in_the_result():
    gone = "[Errno 2] Failed to open local file '/home/me/lake/wh/t/metadata/v1.json'. Detail: no such file"
    clean = "[Errno 2] Failed to open local file <path> Detail: no such file"
    searched = {"results": [{"table": "gold.t", "error": gone, "columns": [], "description": "net/gross"}],
                "unavailable": []}
    described = {"table": "gold.t", "location": "/a", "metadata_location": "/b", "ldp": {"error": gone, "runs": 1},
                 "latest_run": {"error": gone, "status": "failed"}, "sla": {"status": "late", "reason": gone},
                 "contract": {"description": "net/gross", "columns": {"error": "text/code of a failure",
                                                                      "reason": "why/how"}},
                 "schema": {"schema_id": 0, "fields": [{"id": 1, "name": "error", "type": "string", "doc": "a/b"}]},
                 "partition_spec": {"spec_id": 0, "fields": [{"source_column": "error", "name": "error"}]},
                 "quality": {"checks": [{"name": "fresh", "error": None}]}, "properties": {"owner": "a/b"}}

    kept = _without_paths("search_catalog", searched)
    assert kept["results"][0]["error"] == clean
    assert kept["results"][0]["description"] == "net/gross"  # only an error is a message of this machine
    assert searched["results"][0]["error"] == gone  # the result of the tool is not changed in place
    kept = _without_paths("describe_table", described)
    assert kept["ldp"] == {"error": clean, "runs": 1}
    assert kept["latest_run"] == {"error": clean, "status": "failed"}
    assert kept["sla"] == {"status": "late", "reason": clean}
    assert "location" not in kept and "metadata_location" not in kept
    # a column can be called error, and the keys under the contract are the names of the columns
    assert kept["contract"] == described["contract"] and kept["schema"] == described["schema"]
    assert kept["partition_spec"] == described["partition_spec"] and kept["properties"] == described["properties"]
    assert kept["quality"] == {"checks": [{"name": "fresh", "error": None}]}  # an error that says nothing stays so
    # what the model wrote is not kept in a result, whose errors are about the files of this machine
    wrote = _without_paths("search_catalog", {"results": [{"error": "no table called /data/x here"}]})
    assert wrote == {"results": [{"error": "no table called <path> here"}]}
    assert _without_paths("describe_table", {"ldp": {"error": {"detail": "a/b"}}}) == {"ldp": {"error": {
        "detail": "a/b"}}}


def test_a_word_with_a_slash_is_hidden_unless_the_model_wrote_it_or_a_piece_of_it():
    sql = "SELECT sum(revenue)/count(*) AS mean FROM gold.gold_orders WHERE city = 'a/b'"
    own = _own_text({"sql": sql, "max_rows": 5, "tables": ["x/y", {"deeper": "p/q"}]})

    assert "sum(revenue)/count(*)" in own and "x/y" in own and "p/q" in own and "5" not in own.split("\n")
    assert _scrub("read /Users/me/lake/t.json now", own) == "read <path> now"
    assert _scrub("see '/Users/me/lake/t.json'.", own) == "see <path>"
    assert _scrub("LINE 1: ...um(revenue)/count(*) AS mean", own) == "LINE 1: ...um(revenue)/count(*) AS mean"
    assert _scrub('column "a/b" and x/y', own) == 'column "a/b" and x/y'
    assert _scrub("C:\\Users\\me\\lake and ///", own) == "<path> and <path>"
    assert _scrub("nothing to hide here", own) == "nothing to hide here"
    assert _scrub("/Users/me/lake/t.json") == "<path>"  # with nothing of the model's, every such word goes
    assert _own_text(None) == "" and _own_text({}) == ""


@pytest.mark.parametrize("mark", list("\"'`()[]{}<>,.;:"))
def test_each_mark_that_a_message_puts_around_a_word_is_not_part_of_the_word_of_the_model(mark):
    assert mark in _EDGE
    own = _own_text({"sql": "SELECT a/b FROM t WHERE c = 'x/y'"})

    assert _scrub(f"near {mark}a/b{mark} and {mark}x/y{mark}", own) == f"near {mark}a/b{mark} and {mark}x/y{mark}"
    assert _scrub(f"near {mark}c/d{mark} here", own) == "near <path> here"
    assert _scrub(f"near {mark}/Users/me/a/b{mark}", own) == "near <path>"  # a path that ends in what the model wrote


def test_the_strings_of_the_arguments_are_kept_apart_so_that_no_word_is_made_of_two_of_them():
    own = _own_text({"tables": ["x/", "y"], "sql": "SELECT 1"})

    assert _scrub("x/y and x/ and y", own) == "<path> and x/ and y"
    assert _own_text({"a": 1, "b": None, "c": [True, {"d": "p/q"}], "e": ("r/s",)}) == "p/q\nr/s"
    assert _own_text("text") == "text" and _own_text(5) == ""


def test_a_result_that_is_not_a_mapping_and_an_error_with_no_text_in_it_are_passed_on_as_they_are():
    assert _without_paths("list_tables", "text with /a/b") == "text with /a/b"
    assert _without_paths("describe_table", ["/a/b"]) == ["/a/b"]
    assert _without_paths("query", {"error": "/a/b", "location": "/c"}) == {"error": "/a/b", "location": "/c"}
    odd = {"error": {"type": "QueryFailed", "message": None, "hint": 3, "context": ["/a/b"]}}
    assert _failure_without_paths(odd, "") == odd


def test_the_error_of_a_failed_call_keeps_the_sql_of_the_model_and_loses_the_path_of_a_file():
    failure = {"error": {"type": "QueryFailed", "message": "IO Error: no file at /home/me/lake/x.parquet",
                         "hint": "look in /home/me/lake", "context": "LINE 1: ...um(a)/count(*) FROM t",
                         "other": "/home/me/lake"}}
    own = _own_text({"sql": "SELECT sum(a)/count(*) FROM t"})

    kept = _failure_without_paths(failure, own)

    assert kept == {"error": {"type": "QueryFailed", "message": "IO Error: no file at <path>", "hint": "look in <path>",
                              "context": "LINE 1: ...um(a)/count(*) FROM t", "other": "/home/me/lake"}}
    assert failure["error"]["message"].endswith("/home/me/lake/x.parquet")  # the outcome is not changed in place
    viewed = {"error": {"type": "QueryFailed", "message": "Binder Error: x",
                        "context": "LINE 1: SELECT * FROM iceberg_scan('/home/me/lake/v1.metadata.json')"}}
    assert _failure_without_paths(viewed, own)["error"]["context"] == "LINE 1: SELECT * FROM <path>"
    assert _failure_without_paths({"note": "x"}, own) == {"note": "x"}
    assert _failure_without_paths("text", own) == "text"
    assert _failure_without_paths({"error": "text with /a/b"}, own) == {"error": "text with /a/b"}


def test_the_sql_of_a_query_that_fails_comes_back_to_the_model_as_it_wrote_it_even_with_a_division_in_it(lake):
    sql = "SELECT sum(revenue)/count(*) AS mean FROM gold.gold_orders WHERE nope = 1"
    _, client = run(lake, reply(tool_use("query", sql=sql)), final(outcome="cannot_answer", answer="x", missing="y"))

    [block] = tool_results(client.requests[1])
    error = content_of(block)["error"]
    assert block["is_error"] and error["message"].startswith("Binder Error: Referenced column")
    assert "(revenue)/count(*) AS mean" in error["context"] and "<path>" not in error["context"]


@pytest.mark.parametrize("statement", [
    "DELETE FROM gold.gold_orders",
    "INSERT INTO gold.gold_orders SELECT * FROM gold.gold_orders",
    "UPDATE gold.gold_orders SET orders = 0",
    "DROP TABLE gold.gold_orders",
    "CREATE TABLE gold.copy AS SELECT * FROM gold.gold_orders",
    "COPY gold.gold_orders TO 'orders_out.csv'",
    "ATTACH 'other.db'",
    "INSTALL httpfs",
    "SELECT 1; DELETE FROM gold.gold_orders",
])
def test_a_request_to_change_data_is_refused_by_the_guard_reported_and_leaves_the_table_as_it_was(
        lake, tmp_path, monkeypatch, statement):
    monkeypatch.chdir(tmp_path)
    warehouse = lake.root / "warehouse" / "gold"
    before = (lake.snapshot_id(), sorted(path.name for path in warehouse.rglob("*") if path.is_file()))

    result, client = run(
        lake, reply(tool_use("query", sql=statement)),
        final(outcome="cannot_answer", answer="This assistant only reads.", missing="the ability to change data"),
        question="delete all orders")

    [refused] = tool_results(client.requests[1])
    assert refused["is_error"] is True and content_of(refused)["error"]["type"] == "QueryRejected"
    assert [(attempt.status, attempt.sql) for attempt in result.attempts] == [("rejected", statement)]
    assert result.status == "cannot_answer" and result.missing == "the ability to change data"
    assert [item["status"] for item in audit(lake)] == ["rejected"]
    assert (lake.snapshot_id(), sorted(path.name for path in warehouse.rglob("*") if path.is_file())) == before
    assert not (tmp_path / "orders_out.csv").exists() and not (tmp_path / "other.db").exists()
    assert metrics.query(lake.configs, "orders", live=True).column("orders")[0].as_py() == 140


def test_a_select_that_reads_a_file_outside_the_lake_is_refused_by_the_sandbox(lake):
    result, client = run(lake, reply(tool_use("query", sql="SELECT * FROM read_text('/etc/hosts')")),
                         final(outcome="cannot_answer", answer="no", missing="files"))

    assert result.attempts[0].status in ("rejected", "denied", "error") and not result.attempts[0].ok
    assert "is_error" in tool_results(client.requests[1])[0]


def test_the_allowlist_of_the_tools_applies_to_what_the_model_asks_for(lake):
    rides = "SELECT count(*) AS n FROM demo.rides"
    result, client = run(lake, reply(tool_use("list_tables")), reply(tool_use("query", sql=rides)),
                         final(outcome="cannot_answer", answer="no", missing="rides"),
                         catalogs=[lake.rides_spec], allow="gold.gold_orders")

    assert [table["table"] for table in content_of(tool_results(client.requests[1])[0])["tables"]] == [
        "gold.gold_orders"]
    assert not result.attempts[0].ok and result.attempts[0].status in ("rejected", "denied", "error")


def test_every_call_of_the_model_goes_through_the_tools_and_is_audited_and_the_rerun_is_marked(lake):
    run(lake, reply(tool_use("list_tables")), reply(tool_use("query", sql=COUNT)), final(sql=COUNT))

    records = audit(lake)
    assert [item["tool"] for item in records] == ["ask.list_tables", "ask.query", "ask.rerun.query"]
    assert [item["status"] for item in records] == ["ok", "ok", "ok"] and records[1]["sql"] == COUNT
    assert records[2]["sql"] == COUNT and records[2]["rows"] == 1


# --------------------------------------------------------------------------- the version of the tables that is read


def test_by_default_the_tables_are_read_at_the_current_release_and_live_reads_them_as_they_are(lake):
    snapshot = lake.snapshot_id()
    current = lake.ingest()
    assert current != snapshot

    default, _ = run(lake, reply(tool_use("query", sql=COUNT)), final(sql=COUNT))
    live, _ = run(lake, reply(tool_use("query", sql=COUNT)), final(sql=COUNT), live=True)

    assert default.rows == [[4]] and live.rows == [[6]]
    [default_read] = default.reads
    assert (default_read.release, default_read.snapshot_id) == ("r1", snapshot)
    assert default_read.source.startswith("release r1, cut 20") and default.live is False
    [live_read] = live.reads
    assert (live_read.release, live_read.snapshot_id) == (None, current)
    assert live_read.source == "the tables as they are now" and live.live is True


def test_the_freshness_says_when_the_snapshot_that_is_read_was_committed_and_which_release_holds_it(lake):
    snapshot = lake.snapshot_id()
    time.sleep(1.1)  # a time is told to the second, and the snapshot that comes after the release has to be in another
    current = lake.ingest()

    def committed(snapshot_id):
        milliseconds = lake.orders.table().snapshot_by_id(snapshot_id).timestamp_ms
        return dt.datetime.fromtimestamp(milliseconds / 1000, tz=dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    def told(client):
        lines = asked(client.requests[0])[-1]["text"].splitlines()
        assert lines[0] == "<data_freshness>" and lines[-1] == "</data_freshness>"
        return [json.loads(line) for line in lines[1:-1]]

    assert committed(snapshot) != committed(current)
    _, default = run(lake, final(outcome="cannot_answer", answer="x", missing="y"))
    _, live = run(lake, final(outcome="cannot_answer", answer="x", missing="y"), live=True)

    assert told(default) == [{"table": "gold.gold_orders", "committed_at": committed(snapshot), "release": "r1"}]
    assert told(live) == [{"table": "gold.gold_orders", "committed_at": committed(current), "release": None}]


def test_a_release_that_is_cut_during_the_run_moves_neither_the_metric_nor_the_queries_that_follow(lake):
    def cut_a_release(request):
        lake.ingest()
        lake.release()  # r2 now holds the third month, which the run does not read
        return reply(tool_use("query_metric", metrics=["orders"]))

    result, client = run(lake, reply(tool_use("list_tables")), cut_a_release, reply(tool_use("query", sql=COUNT)),
                         final(sql=COUNT))

    metric = content_of(tool_results(client.requests[2])[0])
    assert metric["release"] == "r1" and metric["rows"] == [[140]]  # not the 200 of r2
    assert content_of(tool_results(client.requests[3])[0])["rows"] == [[4]]  # and the table still reads
    assert result.ok and result.rows == [[4]] and [item.status for item in result.attempts] == ["ok", "ok"]
    assert [(read.table, read.release) for read in result.reads] == [("gold.gold_orders", "r1")]
    assert result.reads[0].snapshot_id != lake.snapshot_id()  # the table has moved on since


def test_a_metric_is_read_at_the_same_release_as_a_query_and_live_reads_it_as_it_is(lake):
    lake.ingest()
    default, default_script = run(lake, reply(tool_use("query_metric", metrics=["orders"])),
                                  final(metrics_used=["orders"]))
    live, live_script = run(lake, reply(tool_use("query_metric", metrics=["orders"])), final(metrics_used=["orders"]),
                            live=True)

    assert default.rows == [[140]] and live.rows == [[210]]
    assert default.reads[0].release == "r1" and live.reads[0].release is None
    shown = content_of(tool_results(default_script.requests[1])[0])  # what the model is told
    assert shown["release"] == "r1" and shown["source"].startswith("release r1, cut 20")
    shown = content_of(tool_results(live_script.requests[1])[0])
    assert shown["release"] is None and shown["source"] == "the tables as they are now"
    assert metrics.query(lake.configs, "orders").column("orders")[0].as_py() == 140  # what the command says


def test_the_tools_tell_the_model_which_version_of_each_table_its_queries_read(lake):
    snapshot = lake.snapshot_id()
    lake.ingest()
    _, client = run(lake, reply(tool_use("list_tables")), reply(tool_use("describe_table", table="gold.gold_orders")),
                    final(outcome="cannot_answer", answer="x", missing="y"))

    listed = content_of(tool_results(client.requests[1])[0])
    described = content_of(tool_results(client.requests[2])[0])
    for data in (listed, described):
        reads = data["query_reads"]["tables"]["gold.gold_orders"]
        assert reads["release"] == "r1" and reads["snapshot_id"] == snapshot
        assert "older" in data["query_reads"]["note"]
    assert listed["tables"][0]["row_count"] == 6  # the table as it is now, which the note says is not what is read


def test_a_table_that_the_release_does_not_hold_is_read_as_it_is_and_the_result_says_so(lake):
    rides = "SELECT count(*) AS n FROM demo.rides"
    result, _ = run(lake, reply(tool_use("query", sql=rides)), final(sql=rides), catalogs=[lake.rides_spec])

    [read] = result.reads
    assert read.table == "demo.rides" and read.release is None and result.rows == [[3]]
    assert read.source == "the tables as they are now, because no release has been cut yet"


def test_a_gold_table_that_the_current_release_does_not_hold_is_read_as_it_is_beside_one_that_it_holds(lake):
    lake.add_gold_table()
    lake.ingest()  # the orders have moved on since r1, which still says 4 rows, and the new table is in no release
    both = "SELECT (SELECT count(*) FROM gold.gold_orders) AS orders, (SELECT count(*) FROM gold.gold_extra) AS stalls"
    result, _ = run(lake, final(sql=both))

    assert result.ok and result.rows == [[4, 2]]
    reads = {read.table: read for read in result.reads}
    assert (reads["gold.gold_orders"].release, reads["gold.gold_extra"].release) == ("r1", None)
    assert reads["gold.gold_extra"].source == ("the tables as they are now, because release r1 does not hold "
                                               "gold.gold_extra")


def test_a_table_that_has_no_release_when_the_run_starts_is_not_moved_to_one_that_is_cut_during_it(tmp_path):
    lake = build_lake(tmp_path, release=False)

    def cut_a_release_and_ingest(request):
        lake.release()  # r1 holds the four rows
        lake.ingest()  # and the table goes on to six, which is what the run reads, since it began with no release
        return reply(tool_use("query_metric", metrics=["orders"]), tool_use("query", sql=COUNT))

    result, client = run(lake, reply(tool_use("list_tables")), cut_a_release_and_ingest, final(sql=COUNT))

    metric, query = (content_of(block) for block in tool_results(client.requests[2]))
    assert metric["release"] is None and metric["rows"] == [[210]] and query["rows"] == [[6]]
    assert result.ok and result.rows == [[6]] and result.reads[0].release is None


def test_a_table_that_the_sandbox_could_not_register_is_left_out_of_the_pins_and_of_what_was_read(lake, monkeypatch):
    discovery = discover_tables([lake.configs], [lake.rides_spec])
    broken = next(table for table in discovery.tables if table.identifier == "demo.rides")
    loads = broken.load

    def refuse():
        raise OSError("the metadata file is gone")

    monkeypatch.setattr(broken, "load", refuse)
    served = LakeTools(discovery, native=False, metrics_paths=[lake.configs])
    monkeypatch.setattr(broken, "load", loads)  # it loads again, so that only the tools remember that it did not
    try:
        client = Scripted(reply(tool_use("list_tables")), final(sql=COUNT))
        result = ask("count", tools=served, client=client, transcript=False)

        listed = content_of(tool_results(client.requests[1])[0])
        assert [item["table"] for item in listed["unavailable"]] == ["demo.rides"]
        assert sorted(listed["query_reads"]["tables"]) == ["gold.gold_orders"]
        assert result.ok and [read.table for read in result.reads] == ["gold.gold_orders"]
    finally:
        served.close()


def test_a_snapshot_that_the_release_names_and_that_cannot_be_read_is_a_config_error_that_says_live(
        lake, monkeypatch):
    from local_data_platform.mcp_server.errors import ToolError
    from local_data_platform.mcp_server.sandbox import DuckDBSandbox

    def gone(self, identifier, snapshot):
        raise ToolError("snapshot expired")

    monkeypatch.setattr(DuckDBSandbox, "read_as_of", gone)
    with pytest.raises(ConfigError, match=r"release r1 names snapshot \d+ of gold.gold_orders.*--live"):
        run(lake, reply(tool_use("list_tables")))


def tools_of(lake, tmp_path):
    return LakeTools.from_sources([lake.configs], audit_path=tmp_path / "audit-tools.jsonl", iceberg_audit=False)


def test_tools_made_with_live_read_a_metric_as_the_table_is_now_with_nothing_pinned(lake, tmp_path):
    with LakeTools.from_sources([lake.configs], audit_path=tmp_path / "audit-live.jsonl", iceberg_audit=False,
                                live=True) as live, tools_of(lake, tmp_path) as released:
        lake.ingest()  # the table has gone on to 6 rows, and the release r1 holds 4

        now = live.call("query_metric", {"metrics": ["orders"]}).data
        then = released.call("query_metric", {"metrics": ["orders"]}).data

    assert now["release"] is None and then["release"] == "r1"
    assert now["rows"] == [[210]] and then["rows"] != now["rows"]


def test_a_run_leaves_the_tools_as_it_found_them_so_that_what_comes_after_it_reads_the_latest_release(lake, tmp_path):
    with tools_of(lake, tmp_path) as tools:
        before = {"gold.gold_orders": (None, None)}
        tools.release_pins = before
        client = Scripted(reply(tool_use("query_metric", metrics=["revenue"])), final(metrics_used=["revenue"]))
        result = ask("revenue", tools=tools, client=client, transcript=False)

        assert result.ok and result.reads[0].release == "r1"  # the run reads the current release, whatever was pinned
        assert tools.release_pins is before  # and the pins that the caller had are back
        tools.release_pins = {}

        lake.ingest()
        lake.release()  # r2
        assert tools.call("query_metric", {"metrics": ["orders"]}).data["release"] == "r2"
        assert tools.call("query", {"sql": COUNT}).data["rows"] == [[6]]  # and the table follows its commits again


def test_a_table_that_the_caller_held_at_a_snapshot_follows_its_latest_snapshot_again_after_a_run(lake, tmp_path):
    # The docs say so: a run reads the tables at its release and lets every table go when it ends.
    with tools_of(lake, tmp_path) as tools:
        tools.sandbox.read_as_of("gold.gold_orders", tools.sandbox.snapshot_of("gold.gold_orders"))
        lake.ingest()
        assert tools.call("query", {"sql": COUNT}).data["rows"] == [[4]]  # held where the caller put it

        result = ask("count", tools=tools, client=Scripted(final(sql=COUNT)), transcript=False)

        assert result.ok and result.rows == [[4]]  # r1 holds the first snapshot
        assert tools.call("query", {"sql": COUNT}).data["rows"] == [[6]]  # and the caller's hold is gone


def test_a_run_that_cannot_hold_a_table_still_lets_go_of_the_ones_it_held(lake, tmp_path, monkeypatch):
    from local_data_platform.mcp_server.errors import ToolError

    lake.add_gold_table("gold_zeta")
    lake.release()  # r2 holds both gold tables, and the orders come first
    real, tried = DuckDBSandbox.read_as_of, []

    def gone_for_the_second(self, identifier, snapshot):
        tried.append(identifier)
        if identifier == "gold.gold_orders":
            return real(self, identifier, snapshot)
        raise ToolError("snapshot expired")

    with tools_of(lake, tmp_path) as tools:
        monkeypatch.setattr(DuckDBSandbox, "read_as_of", gone_for_the_second)
        with pytest.raises(ConfigError, match="snapshot expired"):
            ask("count", tools=tools, client=Scripted(final(sql=COUNT)), transcript=False)
        monkeypatch.setattr(DuckDBSandbox, "read_as_of", real)
        assert tried == ["gold.gold_orders", "gold.gold_zeta"]  # the orders were held before the zeta failed

        lake.ingest()
        assert tools.call("query", {"sql": COUNT}).data["rows"] == [[6]]
        assert tools.release_pins == {}


def test_a_table_that_cannot_be_let_go_when_the_run_is_over_is_logged_and_does_not_change_the_result(
        lake, tmp_path, monkeypatch, caplog):
    real = DuckDBSandbox.unhold

    def fails_once_the_run_is_over(self, identifier):
        if tried:  # the run itself lets go of nothing here, because every table has a release
            raise RuntimeError("the view is gone")
        return real(self, identifier)

    tried = []
    with tools_of(lake, tmp_path) as tools:
        client = Scripted(reply(tool_use("query", sql=COUNT)), final(sql=COUNT))
        monkeypatch.setattr(DuckDBSandbox, "unhold", fails_once_the_run_is_over)
        tried.append(True)
        with caplog.at_level("WARNING", logger="local_data_platform.ask.loop"):
            result = ask("count", tools=tools, client=client, transcript=False)
        tried.clear()

    assert result.ok and result.rows == [[4]]
    assert [record.getMessage() for record in caplog.records if record.name == "local_data_platform.ask.loop"] == [
        "could not let gold.gold_orders go from the release that the run held it at: the view is gone"]


def test_a_second_run_on_the_same_tools_reads_a_table_as_it_is_when_the_release_no_longer_holds_it(lake, tmp_path):
    with tools_of(lake, tmp_path) as tools:
        first = ask("count", tools=tools, client=Scripted(reply(tool_use("query", sql=COUNT)), final(sql=COUNT)),
                    transcript=False)
        lake.ingest()
        lake.release_without_the_table()  # r2 is the latest release, and it has not got gold.gold_orders
        second = ask("count", tools=tools, client=Scripted(reply(tool_use("query", sql=COUNT)), final(sql=COUNT)),
                     transcript=False)

    assert first.rows == [[4]] and first.reads[0].release == "r1"
    assert second.rows == [[6]]  # the table as it is, as a fresh set of tools reads it, and not the 4 rows of r1
    [read] = second.reads
    assert read.release is None and read.source.startswith("the tables as they are now, because release r2 does not")


def test_pin_tables_lets_go_of_a_table_that_the_release_does_not_hold_and_that_an_earlier_hold_kept(lake, tmp_path):
    with tools_of(lake, tmp_path) as tools:
        pin_tables(tools)
        lake.ingest()
        lake.release_without_the_table()

        pinned = pin_tables(tools)

        assert pinned["gold.gold_orders"][1] is False and tools.release_pins["gold.gold_orders"] == (
            tools.release_pins["gold.gold_orders"][0], None)
        assert tools.call("query", {"sql": COUNT}).data["rows"] == [[6]]
        assert tools.sandbox.snapshot_of("gold.gold_orders") == lake.snapshot_id()


# --------------------------------------------------------------------------- two catalogs at once


def test_a_question_over_two_catalogs_reads_both_tables_in_one_sandbox(lake):
    both = "SELECT (SELECT count(*) FROM gold.gold_orders) AS orders, (SELECT count(*) FROM demo.rides) AS rides"
    result, client = run(lake, reply(tool_use("list_tables")), reply(tool_use("query", sql=both)),
                         final(sql=both, tables_used=["gold.gold_orders", "demo.rides"]),
                         catalogs=[lake.rides_spec])

    assert result.ok and result.rows == [[4, 3]]
    assert sorted(table["table"] for table in content_of(tool_results(client.requests[1])[0])["tables"]) == [
        "demo.rides", "gold.gold_orders"]
    assert sorted(read.table for read in result.reads) == ["demo.rides", "gold.gold_orders"]
    assert {read.table: read.release for read in result.reads} == {"gold.gold_orders": "r1", "demo.rides": None}


def test_a_join_over_two_catalogs_gives_the_rows_of_both(lake):
    joined = ("SELECT r.city, count(*) AS rides FROM demo.rides AS r JOIN (SELECT DISTINCT city FROM "
              "gold.gold_orders) AS o ON o.city = r.city GROUP BY r.city ORDER BY r.city")
    result, _ = run(lake, reply(tool_use("query", sql=joined)), final(sql=joined), catalogs=[lake.rides_spec])

    assert result.ok and result.rows == [["Delhi", 1], ["Pune", 2]]


# --------------------------------------------------------------------------- the transcript


def test_each_run_writes_a_transcript_that_has_the_questions_the_attempts_and_the_tokens_and_no_row(lake):
    broken = "SELECT nothing FROM gold.gold_orders"
    sample = "SELECT restaurant FROM gold.gold_orders WHERE orders = 50"
    result, _ = run(
        lake,
        reply(tool_use("query", sql=broken), usage_=usage(1000, 200)),
        reply(tool_use("query", sql=sample), usage_=usage(1500, 250, cache_read=900, cache_write=100)),
        final(answer="The one with 50 orders.", sql=sample, usage_=usage(1700, 120, cache_read=1400)),
        question="which restaurant had 50 orders", effort="high", max_attempts=5, max_steps=7)

    path = Path(result.transcript)
    assert path.parent == lake.root.parent / "transcripts" and path.suffix == ".json" and path.stem == result.id
    body = json.loads(path.read_text())
    assert body["format"] == TRANSCRIPT_FORMAT == "ldp-ask-transcript/1"
    assert body["limits"] == {"max_attempts": 5, "max_steps": 7, "context_tokens": 20000}
    assert (body["question"], body["model"], body["effort"], body["status"], body["ok"]) == (
        "which restaurant had 50 orders", "claude-opus-5-5", "high", "answered", True)
    assert body["prompt_version"] == "ask-2" and body["sql"] == sample and body["evidence"] == "sql"
    assert [(item["sql"], item["status"]) for item in body["attempts"]] == [(broken, "error"), (sample, "ok")]
    assert body["usage"] == {"input_tokens": 4200, "output_tokens": 570, "cache_creation_input_tokens": 100,
                             "cache_read_input_tokens": 2300, "turns": 3}
    assert [step["usage"]["cache_read_input_tokens"] for step in body["steps"]] == [0, 900, 1400]
    assert body["served_by"] == "claude-opus-5-5" and body["fallback_ran"] is False
    assert body["reads"][0]["release"] == "r1" and "transcript" not in body
    assert "rows" not in body and "columns" not in body and SENTINEL not in path.read_text()


def test_a_run_says_when_it_started_and_when_it_ended_in_utc_to_the_second(lake, monkeypatch):
    moments = iter([dt.datetime(2026, 12, 19, 8, 30, 5, 900_000, tzinfo=dt.timezone.utc),
                    dt.datetime(2026, 12, 19, 8, 30, 9, 100_000, tzinfo=dt.timezone.utc)])
    monkeypatch.setattr("local_data_platform.ask.loop._now", lambda: next(moments))

    result, _ = run(lake, reply(tool_use("query", sql=COUNT)), final(sql=COUNT))

    assert (result.started_at, result.finished_at) == ("2026-12-19T08:30:05Z", "2026-12-19T08:30:09Z")
    assert result.id.startswith("20261219T083005Z-") and len(result.id) == len("20261219T083005Z-") + 8


def test_a_transcript_keeps_the_letters_of_the_question_as_they_are_and_not_as_escapes(lake):
    result, _ = run(lake, final(outcome="cannot_answer", answer="x", missing="y"),
                    question="how many caf\u00e9s are there in Z\u00fcrich")

    assert "caf\u00e9s are there in Z\u00fcrich" in Path(result.transcript).read_text(encoding="utf-8")


def test_a_transcript_that_cannot_be_moved_into_place_is_not_left_as_a_temporary_file(lake, monkeypatch, tmp_path):
    result, _ = run(lake, final(outcome="cannot_answer", answer="x", missing="y"))

    def no_space(*args):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(result_module.os, "replace", no_space)
    with pytest.raises(OSError, match="No space left"):
        write_transcript(result, tmp_path / "t", limits={"max_attempts": 4, "max_steps": 10})

    assert list((tmp_path / "t").iterdir()) == []


def test_the_statuses_are_these_and_in_this_order():
    assert STATUSES == ("answered", "cannot_answer", "refused", "truncated", "attempts_exhausted", "steps_exhausted",
                        "rerun_failed", "unconfirmed", "model_error", "bad_answer", "model_stopped")


def test_the_transcript_says_which_model_served_the_answer_when_a_fallback_ran(lake):
    fell_back = usage(iterations=[{"type": "message", "model": "claude-opus-5-5", "input_tokens": 900},
                                  {"type": "fallback_message", "model": "claude-sonnet-5-5", "input_tokens": 950}])
    declined = {"type": "fallback", "from": {"model": "claude-opus-5-5"}, "to": {"model": "claude-sonnet-5-5"}}
    result, _ = run(lake, reply(declined, text(json.dumps({**FULL, "outcome": "cannot_answer", "missing": "y"})),
                                model="claude-sonnet-5-5", usage_=fell_back))

    body = json.loads(Path(result.transcript).read_text())
    assert body["fallback_ran"] is True and body["served_by"] == "claude-sonnet-5-5" and body["model"] == (
        "claude-opus-5-5")
    assert body["steps"][0]["fallback"] is True and body["steps"][0]["iterations"][1]["type"] == "fallback_message"
    assert result.steps[0].model == "claude-sonnet-5-5"


def test_a_fallback_block_is_enough_to_say_that_a_fallback_ran_when_the_usage_has_no_iterations(lake):
    declined = {"type": "fallback", "from": {"model": "claude-opus-5-5"}, "to": {"model": "claude-sonnet-5-5"}}
    result, _ = run(lake, reply(declined, text(json.dumps({**FULL, "outcome": "cannot_answer", "missing": "y"})),
                                model="claude-sonnet-5-5"))

    assert result.fallback_ran is True and result.steps[0].fallback is True and result.steps[0].iterations is None


def test_by_default_the_transcript_is_under_the_ldp_folder_of_the_warehouse_beside_the_audit_log(lake):
    client = Scripted(reply(tool_use("query", sql=COUNT)), final(sql=COUNT))
    result = ask("count", configs=[lake.configs], client=client, iceberg_audit=False)

    path = Path(result.transcript)
    assert path.parent == lake.root / "warehouse" / ".ldp" / "ask"
    assert (lake.root / "warehouse" / ".ldp" / "audit" / "mcp_audit.jsonl").exists()
    assert sorted(item.name for item in path.parent.iterdir()) == [path.name]  # no temporary file is left behind


def test_two_runs_do_not_overwrite_each_others_transcripts(lake):
    first, _ = run(lake, reply(tool_use("query", sql=COUNT)), final(sql=COUNT))
    second, _ = run(lake, reply(tool_use("query", sql=COUNT)), final(sql=COUNT))

    assert first.id != second.id and first.transcript != second.transcript
    assert len(list((lake.root.parent / "transcripts").iterdir())) == 2


def test_a_transcript_that_cannot_be_written_is_a_warning_and_the_run_still_has_its_result(lake, caplog, tmp_path):
    blocker = tmp_path / "not-a-folder"
    blocker.write_text("a file where the folder should be")

    result, _ = run(lake, reply(tool_use("query", sql=COUNT)), final(sql=COUNT), transcript_dir=blocker)

    assert result.ok and result.transcript is None
    assert any("could not write the transcript" in record.getMessage() for record in caplog.records)


def test_a_run_can_be_asked_to_write_no_transcript(lake):
    result, _ = run(lake, reply(tool_use("query", sql=COUNT)), final(sql=COUNT), transcript=False)

    assert result.ok and result.transcript is None and not (lake.root.parent / "transcripts").exists()


def test_every_status_has_a_transcript_too(lake):
    result, _ = run(lake, reply(stop_reason="refusal", stop_details={"type": "refusal", "category": "bio"}))

    body = json.loads(Path(result.transcript).read_text())
    assert body["status"] == "refused" and body["ok"] is False and "bio" in body["message"]


# --------------------------------------------------------------------------- the Python API


def test_the_result_is_json_ready_and_has_the_rows_when_asked_for_them(lake):
    result, _ = run(lake, reply(tool_use("query", sql=BY_CITY)), final(sql=BY_CITY))

    assert isinstance(result, AskResult)
    data = json.loads(json.dumps(result.as_dict()))
    assert data["rows"] == [["Delhi", "420.00"], ["Pune", "920.00"]] and data["columns"][0] == {
        "name": "city", "type": "string"}
    assert data["status"] == "answered" and data["ok"] is True and data["usage"]["turns"] == 2
    assert "rows" not in result.as_dict(rows=False) and "columns" not in result.as_dict(rows=False)
    assert list(data) == list(result.as_dict())
    assert list(data) == [  # what `ldp ask --json` prints, which people script against
        "id", "started_at", "finished_at", "question", "status", "ok", "message", "model", "served_by", "fallback_ran",
        "effort", "prompt_version", "live", "no_rows", "context", "answer", "sql", "parameters", "evidence",
        "metric_query", "row_count", "truncated_rows", "tables_used", "metrics_used", "assumptions", "missing", "reads",
        "attempts", "steps", "usage", "transcript", "columns", "rows"]
    assert data["truncated_rows"] is False and data["row_count"] == 2


def test_the_json_of_an_attempt_and_of_a_read_has_these_fields(lake):
    broken = "SELECT nothing FROM gold.gold_orders"
    result, _ = run(lake, reply(tool_use("query", sql=broken)), reply(tool_use("query", sql=COUNT)), final(sql=COUNT))

    data = json.loads(json.dumps(result.as_dict()))

    failed, worked = data["attempts"]
    assert list(failed) == ["step", "tool", "sql", "arguments", "status", "error", "row_count"]
    assert failed["sql"] == broken and "nothing" in failed["error"] and failed["row_count"] is None
    assert worked["error"] is None and worked["row_count"] == 1
    [read] = data["reads"]
    assert list(read) == ["table", "release", "snapshot_id", "source"]
    assert read["table"] == "gold.gold_orders" and read["release"] == "r1" and isinstance(read["snapshot_id"], int)


def test_the_python_api_takes_tools_that_the_caller_made_and_leaves_them_open(lake):
    with LakeTools.from_sources([lake.configs], iceberg_audit=False, audit_path=lake.root.parent / "a.jsonl",
                                tool_prefix="ask.", live=True) as served:
        lake.ingest()
        result = ask("count", tools=served, client=Scripted(reply(tool_use("query", sql=COUNT)), final(sql=COUNT)),
                     transcript=False)

        assert result.ok and result.live is True and result.rows == [[6]]  # live comes from the tools
        assert served.call("list_tables").ok  # still open


def test_the_caller_keeps_the_audit_prefix_of_its_tools_after_a_run_and_after_a_rerun_that_fails(lake):
    audit_path = lake.root.parent / "mine.jsonl"
    with LakeTools.from_sources([lake.configs], iceberg_audit=False, audit_path=audit_path,
                                tool_prefix="mine.") as served:
        for sql in (COUNT, "SELECT nope FROM gold.gold_orders"):
            ask("q", tools=served, client=Scripted(final(sql=sql)), transcript=False)
            assert served.tool_prefix == "mine."

    records = [json.loads(line) for line in audit_path.read_text().splitlines()]
    assert [item["tool"] for item in records] == ["mine.rerun.query", "mine.rerun.query"]


@pytest.mark.parametrize("shape", [
    lambda items: (item for item in items), lambda items: iter(items), lambda items: map(str, items),
    lambda items: tuple(items), lambda items: items[0], lambda items: str(items[0]),
], ids=["generator", "iterator", "map", "tuple", "one Path", "one string"])
def test_the_configs_and_the_catalogs_may_be_one_path_or_an_iterable_that_can_be_read_only_once(lake, shape):
    both = "SELECT (SELECT count(*) FROM gold.gold_orders) + (SELECT count(*) FROM demo.rides) AS n"
    client = Scripted(final(sql=both))

    result = ask("count", configs=shape([lake.configs]), catalogs=shape([lake.rides_spec]), client=client,
                 transcript=False, iceberg_audit=False, audit_path=lake.root.parent / "audit.jsonl")

    assert result.ok and result.rows == [[7]] and sorted(read.table for read in result.reads) == [
        "demo.rides", "gold.gold_orders"]


def test_a_question_can_be_asked_of_a_catalog_alone_with_no_config(lake):
    client = Scripted(final(sql="SELECT count(*) AS n FROM demo.rides"))
    result = ask("how many rides", catalogs=[lake.rides_spec], client=client, transcript=False, iceberg_audit=False,
                 audit_path=lake.root.parent / "audit.jsonl")

    assert result.ok and result.rows == [[3]] and [read.table for read in result.reads] == ["demo.rides"]
    with pytest.raises(ConfigError, match="needs at least one config or catalog"):
        ask("how many rides", client=Scripted(), transcript=False)


def test_a_question_of_exactly_the_longest_length_is_asked(lake):
    result, client = run(lake, final(outcome="cannot_answer", answer="x", missing="y"), question="q" * 20_000)

    assert result.status == "cannot_answer" and asked(client.requests[0])[0]["text"] == "q" * 20_000


def test_the_tools_that_ask_made_are_closed_when_it_is_done_even_when_the_run_fails(lake, monkeypatch):
    closed = []
    close = LakeTools.close
    monkeypatch.setattr(LakeTools, "close", lambda self: (closed.append(self), close(self)))

    run(lake, final(outcome="cannot_answer", answer="x", missing="y"))
    assert len(closed) == 1
    with pytest.raises(RuntimeError, match="a bug in the client"):
        run(lake, RuntimeError("a bug in the client"))
    assert len(closed) == 2 and closed[0] is not closed[1]


def test_the_timeout_and_the_row_cap_that_ask_is_given_are_the_ones_of_the_tools(lake):
    _, client = run(lake, final(outcome="cannot_answer", answer="x", missing="y"), timeout_s=7, max_rows=33)

    query = next(tool for tool in client.requests[0]["tools"] if tool["name"] == "query")
    assert "At most 33 rows are returned" in query["description"]
    assert "stopped after 7 seconds" in query["description"]


@pytest.mark.parametrize("arguments, message", [
    ({"question": "  "}, "needs a question"),
    ({"question": None}, "needs a question"),
    ({"question": 5}, "needs a question"),
    ({"question": "q" * 20_001}, "the limit is 20000"),
    ({"question": "q"}, "at least one config or catalog"),
])
def test_a_question_that_is_empty_or_too_long_and_a_call_with_nothing_to_ask_about_are_config_errors(
        lake, arguments, message):
    with pytest.raises(ConfigError, match=message):
        ask(client=Scripted(), **arguments)


def test_tools_and_sources_together_are_refused_and_so_are_options_that_cannot_be_used(lake):
    with LakeTools.from_sources([lake.configs], iceberg_audit=False, audit_path=lake.root.parent / "a.jsonl") as served:
        with pytest.raises(ValueError, match="tools, or configs and catalogs, and not both"):
            ask("q", tools=served, configs=[lake.configs], client=Scripted())
        with pytest.raises(ValueError, match="tools, or configs and catalogs, and not both"):
            ask("q", tools=served, catalogs=[lake.rides_spec], client=Scripted())
        with pytest.raises(ValueError, match="tools, or configs and catalogs, and not both"):
            ask("q", tools=served, catalogs=iter([lake.rides_spec]), client=Scripted())
    for options in ({"effort": "extreme"}, {"max_attempts": 0}, {"max_steps": True}, {"max_tokens": -1},
                    {"model": " "}, {"model": 5}, {"model": None}, {"max_steps": 2.5}):
        with pytest.raises(ValueError):
            ask("q", configs=[lake.configs], client=Scripted(), **options)


@pytest.mark.parametrize("name, value", [
    ("allow", "gold.*"), ("layer", "gold"), ("layers", "gold,silver"), ("layers", ["gold"]), ("live", True),
    ("max_rows", 5), ("timeout_s", 3),
    ("audit_path", "a.jsonl"), ("native", False), ("native", True), ("install_extensions", True),
    ("iceberg_audit", False),
])
def test_a_setting_of_the_tools_is_refused_when_the_tools_are_passed_in_and_not_ignored(lake, name, value):
    with LakeTools.from_sources([lake.configs], iceberg_audit=False, audit_path=lake.root.parent / "a.jsonl") as served:
        with pytest.raises(ValueError, match=f"^{name} cannot be given with tools, because"):
            ask("q", tools=served, client=Scripted(), **{name: value})


def test_every_setting_of_the_tools_that_is_given_with_them_is_named_in_the_order_of_the_signature(lake):
    with LakeTools.from_sources([lake.configs], iceberg_audit=False, audit_path=lake.root.parent / "a.jsonl") as served:
        with pytest.raises(ValueError, match="^allow, live, max_rows cannot be given with tools, because"):
            ask("q", tools=served, live=True, max_rows=2, allow="x", client=Scripted())


def test_options_have_the_defaults_of_the_spec():
    options = AskOptions()

    assert (options.model, options.effort, options.max_attempts, options.max_steps, options.max_tokens) == (
        "claude-opus-5-5", "medium", 4, 10, 16000)
    assert options.context_tokens == DEFAULT_CONTEXT_TOKENS == 20_000
    with pytest.raises(ValueError, match="effort must be one of low, medium, high, xhigh, max"):
        AskOptions(effort="ultra")


def test_a_folder_with_no_table_that_can_be_read_has_nothing_to_ask_about(tmp_path):
    empty = tmp_path / "empty"
    empty.mkdir()

    with pytest.raises(ConfigError, match="no tables to ask about"):
        ask("q", configs=[empty], client=Scripted(), iceberg_audit=False, audit_path=tmp_path / "a.jsonl")


def test_the_package_imports_neither_the_sdk_nor_duckdb_until_something_needs_them():
    code = ("import sys, local_data_platform.ask, local_data_platform.ask.cli\n"
            "loaded = sorted({'anthropic', 'duckdb', 'pyiceberg', 'pyarrow', 'mcp'} & set(sys.modules))\n"
            "assert not loaded, loaded")
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)

    assert done.returncode == 0, done.stderr
