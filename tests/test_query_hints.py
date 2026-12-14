"""DuckDB's own words about how to correct a failed query reach the agent as ``hint`` and ``context``.

The unit tests cut literal messages of DuckDB 1.x and 2.x, so they need no DuckDB. The tool tests run failing
queries through ``LakeTools.call``, the way the MCP server does, and assert with ``in``, because the words and the
carets of DuckDB change from one version to the next.
"""

from __future__ import annotations

import json
from pathlib import Path

import duckdb
import pyarrow as pa
import pytest

from local_data_platform.format.iceberg import Iceberg
from local_data_platform.mcp_server.errors import (
    InvalidArguments,
    QueryFailed,
    QueryRejected,
    TableNotAllowed,
    split_error,
)
from local_data_platform.mcp_server.guard import check_sql

GUIDE = Path(__file__).resolve().parents[1] / "docs" / "agents.md"

CATALOG = ('Catalog Error: Table with name ridez does not exist!\nDid you mean "rides"?\n\n'
           'LINE 1: SELECT * FROM ridez\n                      ^')
CATALOG_2 = ('Catalog Error: Table with name ridez does not exist!\nDid you mean "rides"?\n\n'
             'LINE 1: SELECT * FROM ridez\n                      ^^^^^')
COLUMN = ('Binder Error: Referenced column "farre" not found in FROM clause!\n'
          'Candidate bindings: "fare", "ride_id", "pickup_ts"\n\nLINE 1: SELECT farre FROM rides\n               ^')
FUNCTION = ("Binder Error: No function matches the given name and argument types 'sum(VARCHAR)'. You might need to "
            "add explicit type casts.\n\tCandidate functions:\n\tsum(DECIMAL) -> DECIMAL\n\tsum(BOOLEAN) -> HUGEINT\n"
            "\n\nLINE 1: SELECT sum(city) FROM rides\n               ^")
GROUP_BY = ('Binder Error: column "ride_id" must appear in the GROUP BY clause or must be part of an aggregate '
            'function.\nEither add it to the GROUP BY list, or use "ANY_VALUE(ride_id)" if the exact value of '
            '"ride_id" is not important.\n\nLINE 1: SELECT ride_id FROM rides GROUP BY city\n               ^')
PARSER = 'Parser Error: syntax error at or near "rides"\n\nLINE 1: SELECT * FORM rides\n                      ^'


class _Error(Exception):
    """Stands in for a duckdb.Error, which only has its text."""


# ---------------------------------------------------------------------- cutting a DuckDB message


def test_the_first_line_is_the_message_and_the_words_up_to_the_quote_are_the_hint():
    message, hint, context = split_error(_Error(CATALOG))
    assert message == "Catalog Error: Table with name ridez does not exist!"
    assert hint == 'Did you mean "rides"?'
    assert context == "LINE 1: SELECT * FROM ridez\n                      ^"


def test_the_caret_of_duckdb_2_is_kept_as_it_is():
    assert split_error(_Error(CATALOG_2))[2].splitlines()[1].strip() == "^^^^^"


def test_candidate_columns_and_a_second_line_of_advice_are_hints():
    assert split_error(_Error(COLUMN))[1] == 'Candidate bindings: "fare", "ride_id", "pickup_ts"'
    advice = split_error(_Error(GROUP_BY))[1]
    assert advice.startswith("Either add it to the GROUP BY list") and "ANY_VALUE" in advice


def test_a_list_of_candidate_functions_keeps_its_lines_and_loses_the_tab_before_the_heading():
    hint = split_error(_Error(FUNCTION))[1]
    assert hint == "Candidate functions:\n\tsum(DECIMAL) -> DECIMAL\n\tsum(BOOLEAN) -> HUGEINT"


def test_a_syntax_error_has_a_context_and_no_hint():
    message, hint, context = split_error(_Error(PARSER))
    assert message == 'Parser Error: syntax error at or near "rides"'
    assert hint is None and context.startswith("LINE 1: SELECT * FORM rides")


def test_a_message_of_one_line_has_neither():
    assert split_error(_Error("Out of Range Error: Overflow in multiplication of INT64!")) == (
        "Out of Range Error: Overflow in multiplication of INT64!", None, None)


def test_words_after_the_first_line_with_no_quote_are_all_hint():
    split = split_error(_Error("Conversion Error: no\nTry a cast.\n\nand more"))
    assert split == ("Conversion Error: no", "Try a cast.\nand more", None)


def test_an_error_with_no_text_is_named_by_its_type():
    assert split_error(_Error("  ")) == ("_Error", None, None)


def test_a_long_list_of_candidates_is_cut_at_a_whole_line_and_says_so():
    candidates = [f"\tfunction_{n}(VARCHAR) -> VARCHAR" for n in range(300)]
    hint = split_error(_Error("Binder Error: no\n\tCandidate functions:\n" + "\n".join(candidates)
                              + "\n\nLINE 1: SELECT 1\n        ^"))[1]
    lines = hint.splitlines()
    assert lines[0] == "Candidate functions:" and lines[1] == "\tfunction_0(VARCHAR) -> VARCHAR"
    assert lines[-1] == "..." and len(hint) <= 1000
    assert all(line.startswith("\tfunction_") for line in lines[1:-1])


def test_a_hint_of_1000_characters_is_whole_and_one_more_character_is_cut():
    assert split_error(_Error("Binder Error: no\n" + "x" * 1000))[1] == "x" * 1000
    cut = split_error(_Error("Binder Error: no\n" + "x" * 1001))[1]
    assert len(cut) == 1000 and cut.endswith("\n...") and set(cut[:-4]) == {"x"}


def test_a_context_of_500_characters_is_whole_and_one_more_character_is_cut():
    assert split_error(_Error("Parser Error: no\n\nLINE 1: " + "x" * 492))[2] == "LINE 1: " + "x" * 492
    cut = split_error(_Error("Parser Error: no\n\nLINE 1: " + "x" * 493))[2]
    assert len(cut) == 500 and cut.endswith("\n...") and cut.startswith("LINE 1: x")


def test_a_long_quote_of_the_sql_is_cut_to_500_characters_and_says_so():
    context = split_error(_Error("Parser Error: no\n\nLINE 1: " + "x" * 3000 + "\n    ^"))[2]
    assert len(context) == 500 and context.endswith("\n...") and context.startswith("LINE 1: xxx")


def _assert_cut(lines: list[str], limit: int, cut: str, width: int) -> None:
    """The rules of a cut: whole lines, in order, as many as fit with the closing marker, never over the limit."""
    assert len(cut) <= limit and cut.endswith("\n..."), width
    kept = cut[:-len("\n...")].split("\n")
    assert kept == lines[:len(kept)], width
    room = limit - len("\n...")
    assert len("\n".join(lines[:len(kept) + 1])) > room, f"another line of {width} characters would have fit"


def test_a_hint_is_cut_at_the_last_whole_line_that_fits_whatever_the_width_of_the_lines():
    for width in range(1, 120):
        lines = [f"{n:03d}".ljust(width, "h")[:width] for n in range(1000)]
        hint = split_error(_Error("Binder Error: no\n" + "\n".join(lines) + "\n\nLINE 1: SELECT 1\n    ^"))[1]
        _assert_cut(lines, 1000, hint, width)


def test_a_context_is_cut_at_the_last_whole_line_that_fits_whatever_the_width_of_the_lines():
    for width in range(8, 120):
        lines = ["LINE 1: ".ljust(width, "c")] + [f"{n:03d}".ljust(width, "c")[:width] for n in range(1000)]
        context = split_error(_Error("Parser Error: no\n\n" + "\n".join(lines)))[2]
        _assert_cut(lines, 500, context, width)


def test_the_guard_keeps_the_hint_and_the_context_of_a_parse_failure():
    class Parser:
        def extract_statements(self, sql):
            raise duckdb.ParserException('Parser Error: syntax error at or near "FORM"\nDid you mean "FROM"?\n\n'
                                         'LINE 1: SELECT * FORM t\n                 ^')

    with pytest.raises(QueryRejected) as caught:
        check_sql("SELECT * FORM t", Parser())
    assert str(caught.value) == 'sql does not parse: Parser Error: syntax error at or near "FORM"'
    assert caught.value.hint == 'Did you mean "FROM"?' and caught.value.context.startswith("LINE 1: SELECT * FORM t")


def test_the_payload_of_a_tool_error_has_a_hint_and_a_context_only_when_it_has_them():
    assert InvalidArguments("no").payload() == {"type": "InvalidArguments", "message": "no"}
    assert QueryFailed("no", hint="h", context="c").payload() == {
        "type": "QueryFailed", "message": "no", "hint": "h", "context": "c"}
    assert QueryFailed("no", hint="h").payload() == {"type": "QueryFailed", "message": "no", "hint": "h"}
    assert str(QueryFailed("no", hint="h", context="c")) == "no"


# ---------------------------------------------------------------------- the tools


def _config(name: str) -> dict:
    return {"identifier": f"{name}_config", "metadata": {
        "source": {"name": name, "format": "CSV", "path": f"data/{name}.csv"},
        "target": {"name": name, "format": "ICEBERG",
                   "catalog": {"identifier": "demo", "warehouse_path": "../warehouse"}}}}


@pytest.fixture
def tools(tmp_path, make_table):
    from local_data_platform.mcp_server import LakeTools

    catalog = {"identifier": "demo", "warehouse_path": str(tmp_path / "warehouse")}
    Iceberg("rides", catalog).put(make_table())
    Iceberg("secret", catalog).put(pa.table({"id": [1, 2], "password": ["hunter2", "hunter2"]}))
    configs = tmp_path / "configs"
    configs.mkdir()
    for name in ("rides", "secret"):
        (configs / f"{name}.json").write_text(json.dumps(_config(name)))
    served = LakeTools.from_sources([configs], allow="demo.rides", audit_path=tmp_path / "audit.jsonl", max_rows=50,
                                    timeout_s=10)
    yield served
    served.close()


def _failed(tools, sql: str) -> dict:
    outcome = tools.call("query", {"sql": sql})
    assert not outcome.ok, sql
    assert outcome.data["error"]["message"] == outcome.error, "the audit string is the message, as it was"
    return outcome.data["error"]


def test_a_misspelled_table_is_answered_with_the_name_that_duckdb_suggests(tools):
    error = _failed(tools, "SELECT * FROM demo.ridez")
    assert error["type"] == "QueryFailed"
    assert "ridez" in error["message"] and "\n" not in error["message"]
    assert "Did you mean" in error["hint"] and "rides" in error["hint"]
    assert error["context"].startswith("LINE 1: SELECT * FROM demo.ridez")


def test_a_misspelled_column_is_answered_with_the_candidate_columns(tools):
    error = _failed(tools, "SELECT farre FROM demo.rides")
    assert "farre" in error["message"] and "fare" in error["hint"]
    assert error["context"].startswith("LINE 1:")


def test_a_misspelled_function_is_answered_with_the_function_it_resembles(tools):
    error = _failed(tools, "SELECT dat_trunc('day', pickup_ts) FROM demo.rides")
    assert "date_trunc" in error["hint"]


def test_a_function_that_does_not_take_that_type_lists_its_candidates(tools):
    error = _failed(tools, "SELECT sum(city) FROM demo.rides")
    assert "sum(" in error["hint"] and "Candidate" in error["hint"]


def test_a_column_that_is_not_grouped_says_how_to_group_it(tools):
    error = _failed(tools, "SELECT ride_id FROM demo.rides GROUP BY city")
    assert "GROUP BY" in error["hint"]


def test_a_sql_that_does_not_parse_is_rejected_with_the_context(tools):
    error = _failed(tools, "SELECT * FORM demo.rides")
    assert error["type"] == "QueryRejected" and error["message"].startswith("sql does not parse: ")
    assert "LINE 1: SELECT * FORM demo.rides" in error["context"]


def test_a_failure_on_the_second_line_of_the_sql_quotes_that_line(tools):
    error = _failed(tools, "SELECT ride_id,\n       farre\nFROM demo.rides")
    assert "LINE 2:" in error["context"] and "farre" in error["context"]


@pytest.mark.parametrize("sql", ["SELECT * FROM demo.secret", "SELECT * FROM demo.secrt",
                                 "SELECT password FROM demo.rides"])
def test_a_table_that_is_not_served_is_never_suggested(tools, sql):
    """DuckDB only knows the tables that the sandbox registered, so a hint cannot name one that is not allowed."""
    error = _failed(tools, sql)
    assert "secret" not in error.get("hint", "") and "password" not in error.get("hint", "")
    assert "hunter2" not in json.dumps(error)


def test_a_file_that_the_sandbox_denies_has_no_hint_and_no_context(tools):
    if not tools.sandbox.native_available:
        pytest.skip("the DuckDB iceberg extension is not installed, so the sandbox does not read files")
    outcome = tools.call("query", {"sql": "SELECT * FROM read_text('/etc/hosts')"})
    assert outcome.status == "denied" and set(outcome.data["error"]) == {"type", "message"}
    assert outcome.data["error"]["type"] == "AccessDenied"


def test_the_other_errors_have_no_hint_and_no_context(tools):
    refused = tools.call("query", {"sql": "DROP TABLE demo.rides"})
    assert set(refused.data["error"]) == {"type", "message"}
    hidden = tools.call("describe_table", {"table": "demo.secret"})
    assert hidden.data["error"]["type"] == TableNotAllowed.__name__ and set(hidden.data["error"]) == {"type", "message"}
    missing = tools.call("query", {})
    assert set(missing.data["error"]) == {"type", "message"}


def test_the_audit_record_keeps_the_message_and_not_the_hint(tools, tmp_path):
    _failed(tools, "SELECT * FROM demo.ridez")
    record = json.loads((tmp_path / "audit.jsonl").read_text().splitlines()[-1])
    assert record["status"] == "error" and "ridez" in record["error"] and "\n" not in record["error"]
    assert "Did you mean" not in json.dumps(record)


def test_the_example_in_the_agents_guide_has_the_shape_of_a_real_failure(tools):
    """The words are DuckDB's, so the guide is held to the keys, the type and the names and not to a version's text."""
    section = GUIDE.read_text().split("### A failed query")[1]
    shown = json.loads(section.split("```json")[1].split("```")[0])["error"]
    real = _failed(tools, "SELECT * FROM demo.ridez")
    assert set(shown) == set(real) == {"type", "message", "hint", "context"} and shown["type"] == real["type"]
    assert "ridez" in shown["message"] and "rides" in shown["hint"]
    assert shown["context"].splitlines()[0] == real["context"].splitlines()[0]


def test_the_hint_comes_through_the_mcp_protocol(tools):
    mcp = pytest.importorskip("mcp")
    import anyio

    from local_data_platform.mcp_server import build_server

    async def scenario():
        async with mcp.Client(build_server(tools), mode="legacy") as client:
            failed = await client.call_tool("query", {"sql": "SELECT * FROM demo.ridez"})
            return failed, client.instructions, (await client.list_tools()).tools

    result, instructions, listed = anyio.run(scenario)
    assert result.is_error is True
    error = result.structured_content["error"]
    assert json.loads(result.content[0].text)["error"] == error
    assert "rides" in error["hint"] and error["context"].startswith("LINE 1:")
    description = next(tool.description for tool in listed if tool.name == "query")
    assert "hint" in description and "context" in description and "call again" in description
    assert "hint" in instructions and "context" in instructions
