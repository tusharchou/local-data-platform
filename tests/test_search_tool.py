"""The ``search_catalog`` tool of ``ldp mcp``: what an agent is told, what it gets and what it can never see.

The tests call ``LakeTools.call``, which is what the MCP server calls, on the small lake of ``tests/search_lake.py``.
One test goes through the ``mcp`` SDK, client and server, to see what an agent sees.
"""

import json

import pytest

from local_data_platform import contracts
from local_data_platform.mcp_server import LakeTools
from local_data_platform.mcp_server import tools as tools_module
from local_data_platform.mcp_server.discovery import discover_tables
from local_data_platform.search import search_tables
from tests.search_lake import add_system_table, build_lake

SERVED = "gold.*,silver.*,raw.*"  # everything but secret.salaries


@pytest.fixture(scope="module")
def lake(tmp_path_factory):
    return build_lake(tmp_path_factory.mktemp("search_tool"))


@pytest.fixture
def tools(lake, tmp_path):
    served = LakeTools.from_sources([lake], allow=SERVED, audit_path=tmp_path / "audit.jsonl", iceberg_audit=False)
    yield served
    served.close()


def search(tools, **arguments):
    outcome = tools.call("search_catalog", arguments)
    assert outcome.ok, outcome.data
    return outcome.data


def spec_of(tools):
    return next(spec for spec in tools.tool_specs() if spec.name == "search_catalog")


# ---------------------------------------------------------------------- what an agent is told


def test_the_server_has_ten_tools_and_the_search_is_the_second(tools):
    names = [spec.name for spec in tools.tool_specs()]
    assert len(names) == 10 and names[:2] == ["list_tables", "search_catalog"]
    assert tools.call("nothing", {}).data["error"]["message"].endswith(", ".join(names))


def test_the_input_of_the_tool_is_some_words_and_a_limit(tools):
    spec = spec_of(tools)
    assert spec.title == "Search the catalog"
    assert spec.input_schema == {
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "A few words about what the table holds."},
            "limit": {"type": "integer", "minimum": 1, "maximum": 50,
                      "description": "Tables to return (default 5, at most 50). matches says how many matched in "
                                     "all."}},
        "required": ["query"], "additionalProperties": False}


def test_the_description_says_what_is_read_how_it_is_ranked_and_what_to_do_next(tools):
    description = spec_of(tools).description
    for words in ("when you do not know which table holds", "name, description, owner, layer and grain", "BM25",
                  "matched", "columns", "words and not meanings", "search again with other words", "no row",
                  "at most 50 tables", "describe_table"):
        assert words in description


def test_the_description_tells_the_agent_that_the_gold_tables_come_first_and_not_the_best_score(tools):
    description = spec_of(tools).description

    assert ("The gold tables come first, then the silver ones, the bronze ones and the ones with no layer, and the "
            "score orders the tables of one layer.") in description
    assert "best first" not in description  # a lower score above a higher one is the rule, and the agent is told so


def test_the_instructions_send_an_agent_to_the_search_when_it_does_not_know_the_table(tools):
    instructions = tools.instructions()
    assert "or search_catalog when you do not know which table holds what you want" in instructions
    order = [instructions.index(name) for name in ("list_tables", "search_catalog", "describe_table")]
    assert order == sorted(order)


# ---------------------------------------------------------------------- what it gets


def test_a_search_gives_the_ranked_tables_with_the_name_to_use_in_sql(tools):
    data = search(tools, query="monthly customer churn")
    assert list(data) == ["query", "terms", "searched", "matches", "results", "unavailable"]
    assert data["query"] == "monthly customer churn" and data["terms"] == ["monthly", "customer", "churn"]
    assert data["searched"] == 5 and data["matches"] == 4 and data["unavailable"] == []
    first = data["results"][0]
    assert first["table"] == "gold.churn_by_month" and first["rank"] == 1
    assert first["sql_name"] == tools.sandbox.sql_name("gold.churn_by_month")
    assert list(first) == ["rank", "table", "score", "layer", "owner", "grain", "description", "matched", "columns",
                           "sql_name"]
    assert first["layer"] == "gold" and first["owner"] == "customer insights"
    assert first["matched"]["table"] == ["month", "churn"]
    assert [column["name"] for column in first["columns"]] == ["month", "customers_at_start", "churned", "churn_rate",
                                                               "active_customers"]
    assert first["columns"][1] == {"name": "customers_at_start", "type": "long",
                                   "description": "How many customers had an order in the month before."}
    assert [item["rank"] for item in data["results"]] == [1, 2, 3, 4]


def test_the_result_is_json_and_every_table_has_the_sql_name_that_list_tables_gives(tools):
    outcome = tools.call("search_catalog", {"query": "customer order"})
    assert json.loads(json.dumps(outcome.data)) == outcome.data
    listed = {item["table"]: item["sql_name"] for item in tools.call("list_tables", {}).data["tables"]}
    assert all(item["sql_name"] == listed[item["table"]] for item in outcome.data["results"])


def test_the_tool_and_the_command_are_one_search(lake, tools):
    discovery = discover_tables([lake], allow=SERVED)
    try:
        expected = search_tables(discovery.tables, "customer order", 5).as_dict()
    finally:
        discovery.close()
    got = search(tools, query="customer order")
    assert [{key: value for key, value in item.items() if key != "sql_name"} for item in got["results"]] == expected[
        "results"]
    assert [got[key] for key in ("terms", "searched", "matches")] == [
        expected[key] for key in ("terms", "searched", "matches")]


def test_no_match_is_an_answer_and_not_an_error(tools):
    outcome = tools.call("search_catalog", {"query": "zebra"})
    assert outcome.ok and outcome.status == "ok"
    assert outcome.data["results"] == [] and outcome.data["matches"] == 0 and outcome.data["searched"] == 5


# ---------------------------------------------------------------------- what it can never see


def test_a_table_that_is_not_served_is_not_searched_and_is_never_named(tools):
    for query in ("salary employee", "secret salaries", "employee customer"):
        data = search(tools, query=query)
        assert data["searched"] == 5
        assert all(not item["table"].startswith("secret") for item in data["results"])
        assert "secret.salaries" not in json.dumps(data)
    assert search(tools, query="salary employee")["results"] == []


def test_the_same_search_finds_the_table_when_the_server_serves_it(lake, tmp_path):
    with LakeTools.from_sources([lake], audit_path=tmp_path / "audit.jsonl", iceberg_audit=False) as everything:
        data = search(everything, query="salary employee")
    assert [item["table"] for item in data["results"]] == ["secret.salaries"] and data["searched"] == 6


def test_a_table_of_the_ldp_namespace_is_never_named_unless_the_server_allows_the_namespace(tmp_path):
    configs = build_lake(tmp_path / "lake")
    add_system_table(configs)
    for allow, searched in ((None, 6), ("*", 6), ("runs", 0)):  # the bare name of the table does not allow it either
        with LakeTools.from_sources([configs], allow=allow, audit_path=tmp_path / "a.jsonl",
                                    iceberg_audit=False) as served:
            data = search(served, query="pipeline status")
        assert data["results"] == [] and "_ldp" not in json.dumps(data), allow
        assert data["searched"] == searched, allow
    with LakeTools.from_sources([configs], allow="*,_ldp.runs", audit_path=tmp_path / "b.jsonl",
                                iceberg_audit=False) as served:
        data = search(served, query="pipeline status")
    assert [(item["table"], item["sql_name"]) for item in data["results"]] == [("_ldp.runs", '"_ldp"."runs"')]
    assert data["searched"] == 7


def test_the_layer_of_the_server_limits_the_search(lake, tmp_path):
    with LakeTools.from_sources([lake], layer="gold", audit_path=tmp_path / "audit.jsonl", iceberg_audit=False) as gold:
        data = search(gold, query="customer order")
    assert data["searched"] == 2 and sorted(item["table"] for item in data["results"]) == [
        "gold.churn_by_month", "gold.daily_sales"]


# ---------------------------------------------------------------------- the limit


def test_the_limit_is_five_unless_the_agent_asks_for_another_number(lake, tmp_path):
    with LakeTools.from_sources([lake], audit_path=tmp_path / "audit.jsonl", iceberg_audit=False) as everything:
        query = "customer order employee"  # all six tables have one of the words
        assert len(search(everything, query=query)["results"]) == 5
        assert search(everything, query=query)["matches"] == 6
        assert len(search(everything, query=query, limit=2)["results"]) == 2
        assert len(search(everything, query=query, limit=6)["results"]) == 6


def test_a_limit_above_the_most_the_tool_gives_is_cut_to_it(lake, tmp_path, monkeypatch):
    monkeypatch.setattr(tools_module, "MAX_SEARCH_LIMIT", 3)
    with LakeTools.from_sources([lake], audit_path=tmp_path / "audit.jsonl", iceberg_audit=False) as everything:
        assert spec_of(everything).input_schema["properties"]["limit"]["maximum"] == 3
        assert "at most 3 tables" in spec_of(everything).description
        assert len(search(everything, query="customer order employee", limit=500)["results"]) == 3


def test_a_search_runs_no_sql_and_scans_no_table(tools, monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("the search ran SQL or scanned a table")

    for name in ("query", "sample", "refresh", "columns", "pin", "read_as_of", "tables_in", "parameters"):
        monkeypatch.setattr(tools.sandbox, name, forbidden)

    data = search(tools, query="monthly customer churn")

    assert data["results"][0]["table"] == "gold.churn_by_month"


def test_a_table_that_the_sandbox_could_not_register_is_not_found_and_is_said_to_be_unavailable(lake, monkeypatch):
    discovery = discover_tables([lake], allow=SERVED)
    broken = next(table for table in discovery.tables if table.identifier == "raw.orders")
    loads = broken.load

    def refuse():
        raise OSError("the metadata file is gone")

    monkeypatch.setattr(broken, "load", refuse)
    served = LakeTools(discovery, native=False)
    monkeypatch.setattr(broken, "load", loads)  # it loads again, so that only the tools remember that it did not
    try:
        data = search(served, query="orders")
        assert broken.identifier not in served.tables
        # The churn table says ordering, the sales table has a column orders and the silver table is fct_orders. The
        # table raw.orders is what the name says, and it is the one that would come first if it were found.
        assert {entry["table"] for entry in data["results"]} == {"gold.churn_by_month", "gold.daily_sales",
                                                                 "silver.fct_orders"}
        assert data["searched"] == len(served.tables) and data["unavailable"] == [
            {"table": "raw.orders", "source": broken.source, "reason": "could not be registered; see the server log"}]
    finally:
        served.close()


# ---------------------------------------------------------------------- bad arguments


@pytest.mark.parametrize("arguments, message", [
    ({}, "search_catalog needs 'query'"),
    ({"query": ""}, "'query' must be a non-empty string"),
    ({"query": "   "}, "'query' must be a non-empty string"),
    ({"query": 5}, "'query' must be a non-empty string"),
    ({"query": "the of and"}, "the query has no word to search for. Give some words that a table would use"),
    ({"query": "churn", "limit": 0}, "'limit' must be at least 1"),
    ({"query": "churn", "limit": "ten"}, "'limit' must be a whole number"),
    ({"query": "churn", "limit": True}, "'limit' must be a whole number"),
    ({"query": "churn", "layer": "gold"}, "search_catalog does not take ['layer']; it takes ['limit', 'query']"),
])
def test_a_bad_call_is_rejected_with_the_reason(tools, arguments, message):
    outcome = tools.call("search_catalog", arguments)
    assert outcome.ok is False and outcome.status == "rejected"
    assert outcome.data["error"]["type"] == "InvalidArguments" and message in outcome.data["error"]["message"]


def test_a_limit_given_as_a_whole_float_is_accepted(tools):
    assert len(search(tools, query="customer order", limit=2.0)["results"]) == 2


# ---------------------------------------------------------------------- the audit


def test_a_search_is_audited_with_its_words_and_no_sql(tools, tmp_path):
    search(tools, query="monthly customer churn", limit=2)
    tools.call("search_catalog", {"query": "the of"})
    ok, rejected = [json.loads(line) for line in (tmp_path / "audit.jsonl").read_text().splitlines()[-2:]]
    assert (ok["tool"], ok["status"], ok["sql"], ok["table"], ok["rows"], ok["error"]) == (
        "search_catalog", "ok", None, None, None, None)
    assert ok["arguments"] == {"query": "monthly customer churn", "limit": 2}
    assert rejected["tool"] == "search_catalog" and rejected["status"] == "rejected"
    assert rejected["error"].startswith("the query has no word to search for")


# ---------------------------------------------------------------------- the catalog as it is now


def test_the_catalog_is_read_again_at_every_call(tmp_path):
    configs = build_lake(tmp_path)
    with LakeTools.from_sources([configs], audit_path=tmp_path / "audit.jsonl", iceberg_audit=False) as served:
        assert search(served, query="buyers")["results"] == []
        iceberg = served._tables["raw.customers"].load()
        contracts.apply_contract(iceberg, contracts.parse_docs({"description": "The buyers of the shop."}))
        (hit,) = search(served, query="buyers")["results"]
        assert hit["table"] == "raw.customers" and hit["description"] == "The buyers of the shop."


def test_a_table_that_cannot_be_read_is_found_by_its_name_and_says_why(tools, monkeypatch):
    def refuse():
        raise OSError("the metadata file is gone")

    monkeypatch.setattr(tools._tables["raw.orders"], "load", refuse)
    data = search(tools, query="orders")
    broken = next(item for item in data["results"] if item["table"] == "raw.orders")
    assert broken["error"] == "the metadata file is gone" and broken["columns"] == []
    assert all("error" not in item for item in data["results"] if item["table"] != "raw.orders")


def test_the_tables_that_could_not_be_served_are_listed_with_the_answer(lake, tmp_path):
    from tests.search_lake import missing_config

    missing_config(lake)
    try:
        with LakeTools.from_sources([lake], allow=SERVED, audit_path=tmp_path / "audit.jsonl",
                                    iceberg_audit=False) as served:
            data = search(served, query="churn")
        assert data["unavailable"] == [{"table": "gold.not_built", "source": str(lake / "gold_not_built.json"),
                                        "reason": "the table does not exist yet; run the pipeline first"}]
    finally:
        (lake / "gold_not_built.json").unlink()


# ---------------------------------------------------------------------- through the protocol


def test_an_agent_sees_the_tool_and_can_call_it_through_the_mcp_protocol(tools):
    mcp = pytest.importorskip("mcp")
    import anyio

    from local_data_platform.mcp_server import build_server

    async def scenario():
        async with mcp.Client(build_server(tools), mode="legacy") as client:
            listed = (await client.list_tools()).tools
            found = await client.call_tool("search_catalog", {"query": "monthly customer churn", "limit": 1})
            empty = await client.call_tool("search_catalog", {"query": "the of"})
            return listed, found, empty, client.instructions

    listed, found, empty, instructions = anyio.run(scenario)
    tool = next(item for item in listed if item.name == "search_catalog")
    assert tool.input_schema["required"] == ["query"] and "BM25" in tool.description
    assert found.is_error is False
    data = found.structured_content
    assert json.loads(found.content[0].text) == data
    assert [item["table"] for item in data["results"]] == ["gold.churn_by_month"] and data["matches"] == 4
    assert empty.is_error is True and empty.structured_content["error"]["type"] == "InvalidArguments"
    assert "search_catalog" in instructions
