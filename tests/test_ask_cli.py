"""``ldp ask``, the command: what it prints, its exit status, its options, ``--record``, ``--replay`` and setup errors.

The committed cassettes in ``tests/data/ask`` are replayed through the real command over a small lake of Iceberg
tables, so what is printed is what a person would see. The cassettes were written by hand in the shape of the
Messages API, and each says so in its ``note``. Nothing here calls a model, and nothing needs a key: a test that needs
a client patches the one that ``ldp ask`` makes with a script, and the tests that need the SDK are in
``test_ask_client``.
"""

from __future__ import annotations

import json
import os
import re
import sys
import types
from pathlib import Path

import pytest

duckdb = pytest.importorskip("duckdb")

from local_data_platform.ask.client import CASSETTE_FORMAT, ReplayClient, read_cassette  # noqa: E402
from local_data_platform.ask.result import AskResult  # noqa: E402
from local_data_platform.cli import main  # noqa: E402
from local_data_platform.mcp_server.tools import DEFAULT_MAX_ROWS, DEFAULT_TIMEOUT_S  # noqa: E402
from tests.ask_lake import (  # noqa: E402
    SENTINEL,
    Scripted,
    add_catalog,
    asked,
    build_lake,
    final,
    reply,
    text,
    tool_use,
)

CASSETTES = Path(__file__).parent / "data" / "ask"
README = Path(__file__).parent.parent / "README.md"
COUNT = "SELECT count(*) AS n FROM gold.gold_orders"
QUESTION = ["what", "was", "it"]


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch, tmp_path):
    """No key, no sign-in and no ``~/.duckdb`` of the person who runs the tests, and a working folder of its own."""
    for name in [name for name in os.environ if name.startswith("ANTHROPIC_")]:
        monkeypatch.delenv(name)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.chdir(tmp_path)


@pytest.fixture
def lake(tmp_path):
    return build_lake(tmp_path / "data")


def ldp(capsys, *arguments) -> tuple[int, str, str]:
    code = main(["ask", *map(str, arguments)])
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def replay(capsys, lake, name, *options, question=QUESTION):
    return ldp(capsys, "--config", lake.configs, "--replay", CASSETTES / f"{name}.json", *options, *question)


def script(monkeypatch, *turns) -> Scripted:
    """Make ``ldp ask`` ask a script in place of the Anthropic API."""
    scripted = Scripted(*turns)
    monkeypatch.setattr("local_data_platform.ask.client.AnthropicClient", lambda *args, **kwargs: scripted)
    return scripted


def stub_sdk(monkeypatch, **credentials):
    """An ``anthropic`` module that has no API, only what ``AnthropicClient`` looks at to find credentials."""
    module = types.ModuleType("anthropic")

    class AnthropicError(Exception):
        pass

    class Anthropic:
        api_key = auth_token = credentials = None

        def __init__(self, **options):
            self.options = options
            for name, value in credentials.items():
                setattr(self, name, value)

    module.Anthropic, module.AnthropicError = Anthropic, AnthropicError
    monkeypatch.setitem(sys.modules, "anthropic", module)
    return module


# --------------------------------------------------------------------------- the cassettes


def test_the_committed_cassettes_are_valid_and_each_says_that_no_model_produced_it():
    files = sorted(CASSETTES.glob("*.json"))

    assert [file.stem for file in files] == ["answer_after_binder_error", "answer_first_try", "guard_rejection",
                                             "metric_answer", "refusal", "steps_exhausted"]
    for file in files:
        data = json.loads(file.read_text())
        assert data["format"] == CASSETTE_FORMAT and data["model"] == "claude-opus-5-5"
        assert "No model produced this file" in data["note"] and "recorded from the API" in data["note"]
        assert read_cassette(file) == data["responses"] and len(data["responses"]) >= 1


# --------------------------------------------------------------------------- what it prints


def test_an_answer_prints_the_sql_the_rows_of_ldps_own_run_the_answer_and_which_release_was_read(lake, capsys):
    code, out, err = replay(capsys, lake, "answer_first_try")

    assert code == 0 and "ldp ask:" not in err
    lines = out.splitlines()
    assert lines[0] == "SQL" and lines[1].startswith("  SELECT city, sum(revenue) AS revenue FROM gold.gold_orders")
    assert "city   revenue" in lines and "Delhi   420.00" in lines and "Pune    920.00" in lines  # decimals aligned
    assert "(2 rows)" in lines and out.count("(2 rows)") == 1
    assert lines[lines.index("Answer") + 1] == "  Pune took the most, 920.00, and Delhi took 420.00."
    read = lines[lines.index("Read") + 1]
    assert read.startswith("  gold.gold_orders: release r1, cut 20") and "(snapshot " in read
    assert any(line.startswith("Replayed from ") and "so no model was asked. 4 turns, 0 failed queries" in line
               for line in lines)
    assert lines[-1].startswith("Transcript: ") and Path(lines[-1].removeprefix("Transcript: ")).exists()
    assert lines.index("SQL") < lines.index("city   revenue") < lines.index("Answer") < lines.index("Read")


def test_an_answer_after_an_error_says_how_many_queries_failed_and_what_was_assumed(lake, capsys):
    code, out, _ = replay(capsys, lake, "answer_after_binder_error")

    assert code == 0 and "1 failed query," in out and "3 turns" in out
    assert "Assumptions\n  - Revenue means the revenue column of gold.gold_orders." in out
    assert "revenue\n-------\n1340.00\n(1 row)" in out


def test_a_metric_answer_says_which_metric_query_ran_and_prints_the_sql_that_it_compiled_to(lake, capsys):
    code, out, _ = replay(capsys, lake, "metric_answer")

    assert code == 0
    assert out.startswith("Metric query\n  churn_rate by city\n\nSQL\n")
    assert "NULLIF(sum(customers_at_start), 0)" in out and "__ldp_pinned" in out
    assert "Delhi    0.222222" in out and "Pune          0.1" in out


def test_a_metric_answer_prints_every_line_of_its_sql_indented_and_then_the_values_that_the_sql_binds(
        lake, capsys, monkeypatch):
    script(monkeypatch, reply(tool_use("query_metric", metrics=["revenue"], by=["city"], start="2026-01-01",
                                       end="2026-01-31")),
           final(answer="Revenue in January.", metrics_used=["revenue"]))

    code, out, _ = ldp(capsys, "--config", lake.configs, *QUESTION)

    lines = out.splitlines()
    block = lines[lines.index("SQL") + 1:lines.index("", lines.index("SQL"))]
    assert code == 0 and block[0] == "  SELECT" and len(block) > 5 and all(line.startswith("  ") for line in block)
    assert block[-1] == '  parameters: ["2026-01-01", "2026-01-31"]'
    assert lines[lines.index("Metric query") + 1] == "  revenue by city from 2026-01-01 to 2026-01-31"


def test_a_metric_query_is_said_in_one_line_with_what_it_groups_filters_and_bounds():
    from local_data_platform.ask.cli import _metric_words

    assert _metric_words({"metrics": ["revenue", "orders"]}) == "revenue, orders"
    assert _metric_words({"metrics": ["churn_rate"], "by": ["city", "restaurant"], "grain": "month",
                          "filters": ["city=Pune", "restaurant=A"], "start": "2026-01-01", "end": "2026-02-28"}) == (
        "churn_rate by city, restaurant per month where city=Pune and restaurant=A from 2026-01-01 to 2026-02-28")
    assert _metric_words({"metrics": ["revenue"], "start": "2026-01-01"}) == "revenue from 2026-01-01 to the end"
    assert _metric_words({"metrics": ["revenue"], "end": "2026-02-28"}) == "revenue from the start to 2026-02-28"


def test_the_last_lines_name_the_model_that_served_the_answer_and_say_that_a_refusal_fell_back(
        lake, capsys, monkeypatch):
    declined = {"type": "fallback", "from": {"model": "claude-opus-5-5"}, "to": {"model": "claude-sonnet-5-5"}}
    body = {"outcome": "answered", "answer": "Four.", "sql": COUNT, "tables_used": [], "metrics_used": [],
            "assumptions": [], "missing": ""}
    script(monkeypatch, reply(tool_use("query", sql=COUNT)),
           reply(declined, text(json.dumps(body)), model="claude-sonnet-5-5"))

    code, out, _ = ldp(capsys, "--config", lake.configs, *QUESTION)

    assert code == 0 and "Asked claude-sonnet-5-5 at medium effort. 2 turns" in out
    assert "A refusal fell back, and claude-sonnet-5-5 served the last turn." in out

    script(monkeypatch, reply(tool_use("query", sql=COUNT)), final(sql=COUNT, model=None))  # no model in the response
    code, out, _ = ldp(capsys, "--config", lake.configs, *QUESTION)

    assert code == 0 and "Asked claude-opus-5-5 at medium effort. 2 turns" in out and "fell back" not in out


def test_a_question_that_cannot_be_answered_prints_what_is_missing_and_exits_with_1(lake, capsys):
    before = lake.snapshot_id()

    code, out, err = replay(capsys, lake, "guard_rejection", question=["delete", "all", "orders"])

    assert code == 1 and "ldp ask:" not in err
    assert out.startswith("The tables cannot answer this.\nThe guard refused the statement")
    assert "Missing: the ability to change data" in out and "1 failed query" in out
    assert "SQL" not in out.splitlines() and lake.snapshot_id() == before  # nothing was printed as an answer


def test_a_run_that_does_not_end_in_an_answer_prints_nothing_on_stdout_and_its_message_on_stderr(lake, capsys):
    code, out, err = replay(capsys, lake, "steps_exhausted", "--max-steps", "3")

    assert code == 1 and out == ""
    assert "ldp ask: the model was still asking for tools after 3 turns, which is the limit (--max-steps)" in err
    assert "No query had failed." in err and "ldp ask: transcript: " in err


def test_the_max_attempts_of_the_command_is_the_limit_of_the_run_and_one_failed_query_is_said_in_the_singular(
        lake, capsys, monkeypatch):
    script(monkeypatch, reply(tool_use("query", sql="SELECT nope FROM gold.gold_orders")), final(sql=COUNT))

    code, out, err = ldp(capsys, "--config", lake.configs, "--max-attempts", "1", *QUESTION)

    assert code == 1 and out == ""
    assert "ldp ask: the model had 1 failed query, which is the limit (--max-attempts)" in err
    assert "The last error was: Binder Error" in err and "nope" in err


def test_a_refusal_prints_its_message_and_exits_with_1_without_a_traceback(lake, capsys):
    code, out, err = replay(capsys, lake, "refusal")

    assert code == 1 and out == "" and "Traceback" not in err
    assert "ldp ask: the model declined to answer in the category cyber: The request was declined." in err


def test_a_cassette_with_fewer_responses_than_the_run_needs_ends_with_a_message_and_not_a_traceback(lake, capsys):
    code, out, err = replay(capsys, lake, "steps_exhausted")  # three responses, and the default is ten turns

    assert code == 1 and out == "" and "Traceback" not in err
    assert "ldp ask: the cassette has 3 responses, and the run asked for a response to turn 4" in err


def test_a_final_sql_that_does_not_run_prints_no_answer_and_says_what_the_sql_was(lake, capsys, monkeypatch):
    script(monkeypatch, reply(tool_use("list_tables")), final(answer="It is 42.", sql="SELECT nothing FROM x"))

    code, out, err = ldp(capsys, "--config", lake.configs, *QUESTION)

    assert code == 1 and out == "" and "It is 42." not in err
    assert "the sql of the answer did not run when it was run again, so the answer is not confirmed" in err
    assert "the SQL was:\nSELECT nothing FROM x" in err


def test_an_answer_that_no_query_backs_is_not_printed_as_an_answer_and_exits_with_1(lake, capsys, monkeypatch):
    script(monkeypatch, reply(tool_use("list_tables")), final(answer="Revenue was 12345."))

    code, out, err = ldp(capsys, "--config", lake.configs, *QUESTION)

    assert code == 1 and out == "" and "Revenue was 12345." not in err
    assert "ldp ask: the model gave an answer that no query backs, so ldp cannot confirm it." in err
    assert "ldp ask: transcript: " in err and "Traceback" not in err


def test_an_answer_whose_sql_reads_no_table_is_not_printed_as_an_answer_and_says_what_the_sql_was(
        lake, capsys, monkeypatch):
    sql = "SELECT 'Delhi' AS city, 99999.00 AS revenue"
    script(monkeypatch, final(answer="Delhi took 99999.", sql=sql))

    code, out, err = ldp(capsys, "--config", lake.configs, *QUESTION)

    assert code == 1 and out == "" and "Delhi took 99999." not in err and "Read" not in err
    assert "ldp ask: the SQL of the answer reads no table of this lake" in err
    assert f"the SQL was:\n{sql}" in err and "Traceback" not in err


def test_rows_that_the_row_cap_cut_say_so_and_an_empty_result_prints_its_columns(lake, capsys, monkeypatch):
    every = "SELECT month, city FROM gold.gold_orders ORDER BY month, city"
    none = "SELECT city, city FROM gold.gold_orders WHERE orders > 1000"
    script(monkeypatch, reply(tool_use("query", sql=every)), final(sql=every))
    _, capped, _ = ldp(capsys, "--config", lake.configs, "--max-rows", "2", *QUESTION)
    script(monkeypatch, reply(tool_use("query", sql=none)), final(sql=none))
    _, empty, _ = ldp(capsys, "--config", lake.configs, *QUESTION)

    assert "(2 rows)\nThe query has more rows than these, which --max-rows caps." in capped
    assert "city, city_2\n(0 rows)" in empty


def test_two_columns_with_one_name_are_both_printed(lake, capsys, monkeypatch):
    twice = "SELECT city, city FROM gold.gold_orders WHERE orders = 50"
    script(monkeypatch, reply(tool_use("query", sql=twice)), final(sql=twice))

    code, out, _ = ldp(capsys, "--config", lake.configs, *QUESTION)

    assert code == 0 and "city  city_2" in out and "Pune  Pune" in out  # the one row with 50 orders is in Pune


# --------------------------------------------------------------------------- --json


def test_json_prints_one_document_with_the_rows_of_the_run_and_nothing_else_on_stdout(lake, capsys):
    code, out, err = replay(capsys, lake, "answer_first_try", "--json")

    data = json.loads(out)
    assert code == 0 and data["status"] == "answered" and data["ok"] is True
    assert data["rows"] == [["Delhi", "420.00"], ["Pune", "920.00"]] and data["evidence"] == "sql"
    assert [column["name"] for column in data["columns"]] == ["city", "revenue"]
    assert data["reads"][0]["release"] == "r1" and data["usage"]["turns"] == 4 and data["attempts"][0]["status"] == "ok"
    assert data["question"] == "what was it" and data["transcript"] and "ldp ask:" not in err


def test_json_of_a_run_that_failed_has_the_status_and_the_message_and_the_exit_status_is_1(lake, capsys):
    code, out, err = replay(capsys, lake, "refusal", "--json")

    data = json.loads(out)
    assert code == 1 and data["status"] == "refused" and data["ok"] is False and data["rows"] == []
    assert data["message"].startswith("the model declined") and "ldp ask: the model declined" in err


def test_json_of_a_run_that_failed_says_it_once_on_stderr_and_leaves_the_sql_and_the_transcript_to_the_json(
        lake, capsys, monkeypatch):
    script(monkeypatch, reply(tool_use("list_tables")), final(answer="It is 42.", sql="SELECT nothing FROM x"))

    code, out, err = ldp(capsys, "--config", lake.configs, "--json", *QUESTION)

    data = json.loads(out)
    assert code == 1 and data["status"] == "rerun_failed" and data["sql"] == "SELECT nothing FROM x"
    assert data["transcript"] and "ldp ask: the sql of the answer did not run" in err
    assert "the SQL was" not in err and "transcript:" not in err and err.count("ldp ask:") == 1


def test_json_of_a_question_that_cannot_be_answered_has_what_is_missing(lake, capsys):
    code, out, _ = replay(capsys, lake, "guard_rejection", "--json")

    data = json.loads(out)
    assert code == 1 and data["status"] == "cannot_answer" and data["missing"] == "the ability to change data"


# --------------------------------------------------------------------------- the options


def test_the_options_reach_the_model_and_the_tools(lake, capsys, monkeypatch):
    scripted = script(monkeypatch, reply(tool_use("query", sql=COUNT)), final(sql=COUNT))

    code, out, _ = ldp(capsys, "--config", lake.configs, "--model", "claude-sonnet-5-5", "--effort", "xhigh",
                       "--max-attempts", "2", "--max-steps", "5", "--no-rows", "--live", "--json", *QUESTION)

    request = scripted.requests[0]
    assert code == 0 and (request["model"], request["output_config"]["effort"]) == ("claude-sonnet-5-5", "xhigh")
    assert "sample_rows" not in [tool["name"] for tool in request["tools"]]  # --no-rows
    data = json.loads(out)
    assert data["live"] is True and data["no_rows"] is True and data["effort"] == "xhigh"
    assert data["reads"][0]["source"] == "the tables as they are now" and data["rows"] == [[4]]
    assert asked(request)[0] == {"type": "text", "text": "what was it"}


def test_each_option_of_the_command_reaches_ask_as_the_value_that_was_typed(lake, capsys, monkeypatch, tmp_path):
    seen = {}

    def fake_ask(question, **options):
        seen.update(options, question=question)
        return AskResult(question=question, status="model_error", message="stopped by the test", model="m",
                         effort="low", prompt_version="ask-1", live=False, no_rows=False,
                         started_at="2026-01-01T00:00:00Z", id="x")

    monkeypatch.setattr("local_data_platform.ask.loop.ask", fake_ask)
    audit = tmp_path / "audit.jsonl"

    code, _, err = ldp(capsys, "--config", "c1", "--config", "c2", "--catalog", "k1", "--allow", "gold.*", "--layer",
                       "gold", "--max-rows", "7", "--timeout", "9", "--audit", audit, "--no-iceberg-audit",
                       "--no-native", "--install-extensions", "--model", "claude-sonnet-5-5", "--effort", "high",
                       "--max-attempts", "2", "--max-steps", "3", "--no-rows", "--live", "--replay",
                       CASSETTES / "refusal.json", "a", "question")

    assert code == 1 and "ldp ask: stopped by the test" in err
    assert isinstance(seen.pop("client"), ReplayClient)
    assert seen == {
        "question": "a question", "configs": ["c1", "c2"], "catalogs": ["k1"], "allow": ["gold.*"], "layer": "gold",
        "layers": None, "model": "claude-sonnet-5-5", "effort": "high", "max_attempts": 2, "max_steps": 3,
        "context_tokens": 20000, "no_rows": True, "live": True, "max_rows": 7, "timeout_s": 9.0,
        "audit_path": str(audit), "iceberg_audit": False, "native": False, "install_extensions": True}


def test_without_those_options_ask_gets_the_defaults_of_ldp_mcp_and_of_the_loop(lake, capsys, monkeypatch):
    seen = {}

    def fake_ask(question, **options):
        seen.update(options)
        return AskResult(question=question, status="model_error", message="stopped by the test", model="m",
                         effort="low", prompt_version="ask-1", live=False, no_rows=False,
                         started_at="2026-01-01T00:00:00Z", id="x")

    monkeypatch.setattr("local_data_platform.ask.loop.ask", fake_ask)
    script(monkeypatch)

    ldp(capsys, "--config", lake.configs, "one", "question")

    seen.pop("client")
    assert seen == {
        "configs": [str(lake.configs)], "catalogs": [], "allow": None, "layer": None, "layers": None,
        "model": "claude-opus-5-5", "effort": "medium", "max_attempts": 4, "max_steps": 10, "context_tokens": 20000,
        "no_rows": False, "live": False, "max_rows": DEFAULT_MAX_ROWS, "timeout_s": DEFAULT_TIMEOUT_S,
        "audit_path": None, "iceberg_audit": True, "native": None, "install_extensions": False}


def test_the_question_may_be_one_quoted_argument_or_many_words(lake, capsys, monkeypatch):
    scripted = script(monkeypatch, reply(stop_reason="end_turn"), reply(stop_reason="end_turn"))

    ldp(capsys, "--config", lake.configs, "which city had the most churn last month?")
    ldp(capsys, "--config", lake.configs, "which", "city", "had", "the", "most", "churn", "last", "month?")

    texts = [asked(request)[0]["text"] for request in scripted.requests]
    assert texts == ["which city had the most churn last month?"] * 2


def test_the_options_of_ldp_mcp_that_say_which_tables_are_read_are_taken(lake, capsys, monkeypatch, tmp_path):
    both = "SELECT (SELECT count(*) FROM gold.gold_orders) AS a, (SELECT count(*) FROM demo.rides) AS b"
    script(monkeypatch, reply(tool_use("query", sql=both)), final(sql=both))
    audit = tmp_path / "ask-audit.jsonl"

    code, out, _ = ldp(capsys, "--config", lake.configs, "--catalog", lake.rides_spec, "--audit", audit,
                       "--no-iceberg-audit", "--no-native", "--timeout", "5", "--json", *QUESTION)

    assert code == 0 and json.loads(out)["rows"] == [[4, 3]]
    assert [json.loads(line)["tool"] for line in audit.read_text().splitlines()] == ["ask.query", "ask.rerun.query"]


def test_allow_and_layer_limit_what_the_model_can_see(lake, capsys, monkeypatch):
    scripted = script(monkeypatch, reply(tool_use("list_tables")), reply(stop_reason="end_turn"))

    ldp(capsys, "--config", lake.configs, "--catalog", lake.rides_spec, "--layer", "gold", *QUESTION)

    listed = json.loads(scripted.requests[1]["messages"][-1]["content"][0]["content"])["tables"]
    assert [table["table"] for table in listed] == ["gold.gold_orders"]


def listed_by(capsys, monkeypatch, lake, tmp_path, *options) -> list[str]:
    """The tables that ``list_tables`` gives the model, for a lake that has a gold, a bronze and an unlayered table."""
    bronze = add_catalog(tmp_path, "bronze", "clicks", "raw_clicks")
    scripted = script(monkeypatch, reply(tool_use("list_tables")), reply(stop_reason="end_turn"))

    ldp(capsys, "--config", lake.configs, "--catalog", lake.rides_spec, "--catalog", bronze, *options, *QUESTION)

    return sorted(table["table"] for table in json.loads(scripted.requests[1]["messages"][-1]["content"][0]["content"])[
        "tables"])


def test_by_default_a_bronze_table_is_left_out_and_a_table_with_no_layer_is_kept(lake, capsys, monkeypatch, tmp_path):
    assert listed_by(capsys, monkeypatch, lake, tmp_path) == ["demo.rides", "gold.gold_orders"]


def test_layers_names_the_layers_to_use_and_a_table_with_no_layer_is_kept_whatever_it_names(
        lake, capsys, monkeypatch, tmp_path):
    assert listed_by(capsys, monkeypatch, lake, tmp_path, "--layers", "bronze") == ["bronze.clicks", "demo.rides"]
    assert listed_by(capsys, monkeypatch, lake, tmp_path, "--layers", "gold, bronze") == [
        "bronze.clicks", "demo.rides", "gold.gold_orders"]
    assert listed_by(capsys, monkeypatch, lake, tmp_path, "--layers", "silver") == ["demo.rides"]


def test_layer_is_still_exactly_one_layer_and_is_not_given_with_layers(lake, capsys, monkeypatch, tmp_path):
    assert listed_by(capsys, monkeypatch, lake, tmp_path, "--layer", "bronze") == ["bronze.clicks"]
    script(monkeypatch)

    code, out, err = ldp(capsys, "--config", lake.configs, "--layer", "gold", "--layers", "silver", *QUESTION)

    assert code == 1 and out == "" and "give --layer or --layers, and not both" in err and "Traceback" not in err


def test_a_layer_that_is_none_of_the_three_is_refused_with_a_message(lake, capsys, monkeypatch):
    script(monkeypatch)

    code, out, err = ldp(capsys, "--config", lake.configs, "--layers", "gold,platinum", *QUESTION)

    assert code == 1 and out == "" and "platinum" in err and "Traceback" not in err


def test_layers_and_the_number_of_tokens_of_the_context_reach_ask_as_they_were_typed(lake, capsys, monkeypatch):
    seen = {}

    def fake_ask(question, **options):
        seen.update(options)
        return AskResult(question=question, status="model_error", message="stopped by the test", model="m",
                         effort="low", prompt_version="ask-2", live=False, no_rows=False,
                         started_at="2026-01-01T00:00:00Z", id="x")

    monkeypatch.setattr("local_data_platform.ask.loop.ask", fake_ask)
    script(monkeypatch)

    ldp(capsys, "--config", lake.configs, "--layers", "gold,bronze", "--context-tokens", "1500", *QUESTION)

    assert (seen["layers"], seen["context_tokens"], seen["layer"]) == ("gold,bronze", 1500, None)


def test_the_context_goes_before_the_question_unless_it_is_asked_for_in_no_tokens(lake, capsys, monkeypatch):
    with_context = script(monkeypatch, reply(stop_reason="end_turn"))
    ldp(capsys, "--config", lake.configs, *QUESTION)
    without = script(monkeypatch, reply(stop_reason="end_turn"))

    ldp(capsys, "--config", lake.configs, "--context-tokens", "0", *QUESTION)

    assert with_context.requests[0]["messages"][0]["content"][0]["text"].startswith("<lake_context>")
    assert without.requests[0]["messages"][0]["content"] == [{"type": "text", "text": "what was it"}]


def test_when_the_context_leaves_tables_out_the_answer_says_how_many_and_what_decides_it(lake, capsys):
    code, out, _ = replay(capsys, lake, "answer_first_try", "--context-tokens", "10")

    assert code == 0
    assert ("The context left out 1 table that did not fit in 10 tokens (--context-tokens), which the model can still "
            "find with its tools.") in out
    none_left_out = replay(capsys, lake, "answer_first_try")[1]
    assert "The context left out" not in none_left_out


@pytest.mark.parametrize("arguments, message", [
    (["--context-tokens", "-1"], "argument --context-tokens: expected a number of at least 0, got -1"),
    (["--context-tokens", "many"], "argument --context-tokens: expected a whole number, got 'many'"),
    (["--max-steps", "0"], "argument --max-steps: expected a number of at least 1, got 0"),
    (["--max-attempts", "x"], "argument --max-attempts: expected a whole number, got 'x'"),
    (["--effort", "ultra"], "argument --effort: invalid choice: 'ultra'"),
    (["--record", "a.json", "--replay", "b.json"], "not allowed with argument"),
    ([], "the following arguments"),
])
def test_an_option_that_cannot_be_used_is_refused_by_the_parser_with_exit_status_1(lake, capsys, arguments, message):
    code = main(["ask", "--config", str(lake.configs), *arguments] if arguments else ["ask"])

    captured = capsys.readouterr()
    assert code == 1 and captured.out == "" and "ldp ask: error: " in captured.err and message in captured.err
    assert "Traceback" not in captured.err


def test_the_help_lists_the_command_and_its_options_and_says_what_goes_to_the_api(capsys):
    code = main(["ask", "--help"])

    out = capsys.readouterr().out
    assert code == 0
    for option in ("--model", "--effort", "--max-attempts", "--max-steps", "--no-rows", "--live", "--json", "--record",
                   "--replay", "--config", "--catalog", "--allow", "--layer", "--layers", "--context-tokens",
                   "--max-rows", "--audit"):
        assert option in out
    flat = " ".join(out.split())
    assert "(default gold,silver)" in flat and "(default 20000)" in flat and "bronze tables are used only when" in flat
    assert "claude-opus-5-5" in out and "ANTHROPIC_API_KEY" in out and "ant auth login" in out
    assert "go to the Anthropic API" in " ".join(out.split()) and "local-data-platform[llm]" in out


def test_ldp_lists_ask_among_its_commands(capsys):
    code = main(["--help"])

    out = capsys.readouterr().out
    assert code == 0 and "ask ask a question about the tables, and get an answer that a query confirms" in " ".join(
        out.split())


# --------------------------------------------------------------------------- the setup errors


def test_with_no_config_and_no_catalog_the_command_says_what_it_needs_and_exits_with_1(capsys):
    code, out, err = ldp(capsys, *QUESTION)

    assert code == 1 and out == "" and "ldp: error: ask needs at least one --config or --catalog" in err


def test_without_the_sdk_the_command_says_how_to_install_it_and_exits_with_1(lake, capsys, monkeypatch):
    monkeypatch.setitem(sys.modules, "anthropic", None)

    code, out, err = ldp(capsys, "--config", lake.configs, *QUESTION)

    assert code == 1 and out == "" and "Traceback" not in err
    assert 'ldp: error: ask needs the anthropic package' in err and 'pip install "local-data-platform[llm]"' in err


def test_without_credentials_the_command_names_the_key_and_the_sign_in_and_exits_with_1(lake, capsys, monkeypatch):
    stub_sdk(monkeypatch)

    code, out, err = ldp(capsys, "--config", lake.configs, *QUESTION)

    assert code == 1 and out == "" and "Traceback" not in err
    assert "ANTHROPIC_API_KEY" in err and "ant auth login" in err and "no Anthropic credentials" in err
    assert not (lake.root / "warehouse" / ".ldp" / "ask").exists()  # nothing was asked, so nothing was written


def test_a_replay_needs_neither_the_sdk_nor_credentials_and_makes_no_client(lake, capsys, monkeypatch):
    monkeypatch.setitem(sys.modules, "anthropic", None)

    def never(*args, **kwargs):
        raise AssertionError("a replay must not make a client")

    monkeypatch.setattr("local_data_platform.ask.client.AnthropicClient", never)
    code, out, _ = replay(capsys, lake, "answer_first_try")

    assert code == 0 and "Delhi   420.00" in out


def test_a_cassette_that_cannot_be_read_or_is_not_one_is_refused_with_a_message(lake, capsys, tmp_path):
    other = tmp_path / "other.json"
    other.write_text(json.dumps({"format": "something else", "responses": []}))
    broken = tmp_path / "broken.json"
    broken.write_text("{not json")

    for path, message in ((tmp_path / "missing.json", "cannot read the cassette"), (broken, "is not JSON"),
                          (other, "is not an ldp ask cassette")):
        code, out, err = ldp(capsys, "--config", lake.configs, "--replay", path, *QUESTION)
        assert code == 1 and out == "" and message in err and "Traceback" not in err


# --------------------------------------------------------------------------- --record and --replay


def test_the_sample_run_in_the_readme_is_what_a_replay_of_its_cassette_prints(lake, capsys):
    text = README.read_text()
    section = text[text.index("### Ask a question"):]
    block = section.split("```text\n", 1)[1].split("\n```", 1)[0]
    assert "Replayed from tests/data/ask/answer_first_try.json" in block

    code, out, _ = replay(capsys, lake, "answer_first_try")

    def same_run(output: str) -> list[str]:
        # The cut time and the snapshot id differ between two lakes, and the page leaves out the last line of a real
        # run, which is the path of the transcript on this machine.
        shown = output.replace(str(CASSETTES), "tests/data/ask")
        lines = [line for line in shown.splitlines() if not line.startswith("Transcript: ")]
        return [re.sub(r"cut \d{4}-\d\d-\d\d \d\d:\d\d:\d\d UTC \(snapshot \d+\)", "cut TIME (snapshot ID)", line)
                for line in lines]

    assert code == 0 and same_run(out) == same_run(block + "\n")
    assert any("cut TIME (snapshot ID)" in line for line in same_run(block))  # the mask matched, so it hid something


def test_a_run_can_be_recorded_and_the_cassette_replays_to_the_same_answer_and_holds_no_tool_result(
        lake, capsys, monkeypatch, tmp_path):
    script(monkeypatch, reply(tool_use("sample_rows", table="gold.gold_orders", n=2)),
           reply(tool_use("query", sql=COUNT)), final(answer="Four rows.", sql=COUNT))
    cassette = tmp_path / "out" / "recorded.json"

    code, recorded, _ = ldp(capsys, "--config", lake.configs, "--model", "claude-sonnet-5-5", "--record", cassette,
                            "--json", *QUESTION)

    data = json.loads(cassette.read_text())
    assert code == 0 and data["format"] == CASSETTE_FORMAT and len(data["responses"]) == 3
    assert (data["model"], data["prompt_version"]) == ("claude-sonnet-5-5", "ask-2") and "note" not in data
    assert SENTINEL not in cassette.read_text()  # sample_rows returned it, and a cassette holds no tool result
    assert sorted(path.name for path in cassette.parent.iterdir()) == ["recorded.json"]  # no temporary file is left
    code, replayed, _ = ldp(capsys, "--config", lake.configs, "--replay", cassette, "--json", *QUESTION)
    first, second = json.loads(recorded), json.loads(replayed)
    assert code == 0
    for key in ("status", "sql", "rows", "answer", "evidence", "attempts", "usage", "reads", "steps"):
        assert first[key] == second[key], key


def test_record_saves_each_response_as_it_arrives_so_a_run_that_stops_leaves_the_turns_it_had(
        lake, capsys, monkeypatch, tmp_path):
    from local_data_platform.ask.client import ModelUnavailable

    script(monkeypatch, reply(tool_use("list_tables")), ModelUnavailable("the API answered 529: Overloaded"))
    cassette = tmp_path / "partial.json"

    code, _, err = ldp(capsys, "--config", lake.configs, "--record", cassette, *QUESTION)

    assert code == 1 and "the API answered 529: Overloaded" in err
    assert len(json.loads(cassette.read_text())["responses"]) == 1


def test_record_does_not_overwrite_a_file_that_is_not_a_cassette(lake, capsys, monkeypatch, tmp_path):
    script(monkeypatch, reply(stop_reason="end_turn"))
    precious = tmp_path / "notes.json"
    precious.write_text('{"keep": "me"}')

    code, out, err = ldp(capsys, "--config", lake.configs, "--record", precious, *QUESTION)

    assert code == 1 and "is not an ldp ask cassette, so --record will not overwrite it" in err
    assert precious.read_text() == '{"keep": "me"}'


def test_record_overwrites_an_older_cassette(lake, capsys, monkeypatch, tmp_path):
    older = tmp_path / "older.json"
    older.write_text((CASSETTES / "refusal.json").read_text())
    script(monkeypatch, reply(tool_use("query", sql=COUNT)), final(sql=COUNT))

    code, _, _ = ldp(capsys, "--config", lake.configs, "--record", older, *QUESTION)

    assert code == 0 and len(json.loads(older.read_text())["responses"]) == 2
