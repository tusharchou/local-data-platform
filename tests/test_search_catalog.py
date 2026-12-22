"""The search of the catalog ranks tables by what they say about themselves.

The first tests rank documents that are written by hand, so that each rule has a document of its own and no Iceberg.
The rest read a small real lake, with its contracts written by ``apply_contract``, as a user's tables are.
"""

import json
import subprocess
import sys

import pytest

from local_data_platform import contracts
from local_data_platform.contracts import layer_rank
from local_data_platform.exceptions import ConfigError
from local_data_platform.mcp_server.discovery import discover_tables
from local_data_platform.search import catalog
from local_data_platform.search.catalog import (
    DEFAULT_LIMIT,
    FIELDS,
    MAX_COLUMNS,
    MAX_LIMIT,
    Column,
    TableDocument,
    document_of,
    search_documents,
    search_tables,
)
from tests.search_lake import DOCS, TABLES, add_listings, build_lake

# ---------------------------------------------------------------------- documents written by hand


def doc(identifier: str, **parts) -> TableDocument:
    columns = tuple(Column(name, "string", description) for name, description in parts.pop("columns", {}).items())
    return TableDocument(identifier, columns=columns, **parts)


CHURN = doc("gold.churn_by_month", layer="gold", owner="customer insights", grain="one row for each month",
            description="Customer churn for each month, counted in the month a customer stops ordering.",
            columns={"month": "The first day of the month.", "churn_rate": "churned divided by customers_at_start.",
                     "active_customers": None})
SALES = doc("gold.daily_sales", layer="gold", owner="restaurant operations",
            grain="one row for each restaurant on each day",
            description="Orders, revenue and the average ticket for each restaurant.",
            columns={"restaurant_id": "The restaurant.", "revenue": "What the orders cost."})
CUSTOMERS = doc("raw.customers", columns={"customer_id": None, "city": None})
ORDERS = doc("raw.orders", columns={"order_id": None, "customer_id": None})
LAKE = [CHURN, SALES, CUSTOMERS, ORDERS]


def keys(found) -> list[str]:
    return [hit.table for hit in found.hits]


def best(found) -> str:
    """The table that the words match best. It is not always the first of the list, because the layer comes first."""
    return min(found.hits, key=lambda hit: (-hit.score, hit.table)).table


def test_the_table_that_the_words_are_about_comes_first():
    found = search_documents(LAKE, "monthly customer churn")
    assert keys(found)[0] == "gold.churn_by_month"
    assert found.hits[0].rank == 1 and found.hits[0].score > found.hits[1].score


@pytest.mark.parametrize("query, first", [
    ("daily sales", "gold.daily_sales"), ("average ticket", "gold.daily_sales"),
    ("restaurant revenue", "gold.daily_sales"),
    ("raw customers", "raw.customers"), ("customer insights", "gold.churn_by_month"),
    ("what the orders cost", "gold.daily_sales"), ("order id", "raw.orders"),
])
def test_each_table_is_found_by_the_words_of_its_name_owner_description_and_columns(query, first):
    found = search_documents(LAKE, query, limit=10)
    own = next(hit for hit in found.hits if hit.table == first)

    assert best(found) == first
    # The list starts with the table, or with a table of a better layer that has one of the words as well. "raw
    # customers" lists gold.churn_by_month first, because its description says customers. The tests below say why.
    assert found.hits[0] is own or layer_rank(found.hits[0].layer) < layer_rank(own.layer)


# ---------------------------------------------------------------------- the layer comes before the score


def test_a_gold_table_is_listed_before_a_silver_one_before_a_bronze_one_before_a_table_with_no_layer():
    bronze = doc("a.stock_raw", layer="bronze", description="Stock stock stock.", columns={"stock": None})
    silver = doc("a.stock_clean", layer="silver", description="Stock.", columns={"stock": None})
    gold = doc("a.stock_report", layer="gold", description="A report.", columns={"stock": None})
    none = doc("a.stock", description="Stock stock stock.", columns={"stock": None, "stock_id": None})
    found = search_documents([none, bronze, silver, gold], "stock")
    scores = {hit.table: hit.score for hit in found.hits}

    assert keys(found) == ["a.stock_report", "a.stock_clean", "a.stock_raw", "a.stock"]
    assert [hit.rank for hit in found.hits] == [1, 2, 3, 4]
    assert scores["a.stock_report"] < scores["a.stock_clean"] < scores["a.stock_raw"]  # the better match is lower
    assert best(found) in ("a.stock_raw", "a.stock")


def test_the_score_orders_the_tables_of_one_layer_and_a_tie_goes_by_the_name_of_the_table():
    strong = doc("a.zeta", layer="gold", description="Refund.", columns={"refund": None})
    weak = doc("a.alpha", layer="gold", description="Refund.")
    tied_b = doc("a.b_tie", layer="silver", description="Refund.")
    tied_a = doc("a.a_tie", layer="silver", description="Refund.")
    found = search_documents([tied_b, weak, tied_a, strong], "refund")

    assert keys(found) == ["a.zeta", "a.alpha", "a.a_tie", "a.b_tie"]
    assert found.hits[2].score == found.hits[3].score


def test_the_limit_cuts_the_list_after_the_layers_have_put_it_in_order_and_the_counts_do_not_change():
    gold = doc("a.report", layer="gold", description="A report of the takings of the month.")
    silver = doc("a.takings", layer="silver", description="Takings.", columns={"takings": None})
    found = search_documents([silver, gold], "takings", limit=1)

    assert keys(found) == ["a.report"] and found.matches == 2 and found.searched == 2


def test_a_table_that_matches_no_word_is_not_listed_whatever_its_layer():
    assert keys(search_documents([doc("a.report", layer="gold"), doc("a.takings", layer="silver")], "takings")) == [
        "a.takings"]


def test_the_layer_comes_from_the_prefix_of_the_name_when_nothing_else_says_it(tmp_path):
    configs = build_lake(tmp_path)
    for name in ("bronze_listings", "silver_listings", "gold_listings"):
        add_listings(tmp_path, f"raw.{name}", {"listing_id": [1]})
    discovery = discover_tables([configs])
    try:
        found = search_tables(discovery.tables, "listings")
        assert [(hit.table, hit.layer) for hit in found.hits] == [
            ("raw.gold_listings", "gold"), ("raw.silver_listings", "silver"), ("raw.bronze_listings", "bronze")]
        assert document_of(next(t for t in discovery.tables if t.identifier == "raw.orders")).layer is None
    finally:
        discovery.close()


def test_a_layer_that_the_table_carries_wins_over_the_prefix_of_its_name(tmp_path):
    configs = build_lake(tmp_path)
    add_listings(tmp_path, "raw.gold_listings", {"listing_id": [1]}, docs={"layer": "silver"})
    discovery = discover_tables([configs])
    try:
        (hit,) = search_tables(discovery.tables, "listings").hits
        assert hit.table == "raw.gold_listings" and hit.layer == "silver"
    finally:
        discovery.close()


def test_a_question_is_a_query_and_its_stop_words_are_left_out():
    found = search_documents(LAKE, "Which customers stopped ordering last month?")
    assert found.terms == ("customers", "stopped", "ordering", "last", "month")
    assert keys(found)[0] == "gold.churn_by_month"


def test_the_forms_of_a_word_meet():
    assert keys(search_documents(LAKE, "monthly"))[0] == "gold.churn_by_month"
    assert "gold.churn_by_month" in keys(search_documents(LAKE, "churned"))
    assert "gold.daily_sales" in keys(search_documents(LAKE, "restaurants"))


def test_a_word_in_the_name_of_a_table_counts_for_more_than_the_same_word_in_a_description():
    named = doc("a.sales", description="Takings.")
    described = doc("a.takings", description="Sales.")
    found = search_documents([described, named], "sales")
    assert keys(found) == ["a.sales", "a.takings"]
    assert found.hits[0].score > found.hits[1].score


def test_a_column_name_counts_as_much_as_the_description_and_a_column_description_counts_for_less():
    in_description = doc("a.alpha", description="Refund.")
    in_column_name = doc("a.beta", columns={"refund": None})
    in_column_text = doc("a.gamma", columns={"x1": "Refund."})
    found = {hit.table: hit.score for hit in search_documents([in_description, in_column_name, in_column_text],
                                                              "refund").hits}
    assert found["a.alpha"] == pytest.approx(found["a.beta"])  # the same weight, and a name of one word each
    assert found["a.beta"] > found["a.gamma"] > 0


def test_the_fields_have_the_weights_that_the_docstring_gives_them():
    assert FIELDS == {"table": 4, "description": 2, "columns": 2, "grain": 1, "owner": 1, "layer": 1, "column_docs": 1}


def test_a_table_is_found_by_its_namespace_its_layer_and_its_owner_and_its_grain():
    assert keys(search_documents(LAKE, "raw"))[0] in ("raw.customers", "raw.orders")
    assert {hit.table for hit in search_documents(LAKE, "gold").hits} == {"gold.churn_by_month", "gold.daily_sales"}
    assert keys(search_documents(LAKE, "operations")) == ["gold.daily_sales"]
    assert keys(search_documents(LAKE, "stops")) == ["gold.churn_by_month"]
    layered = doc("a.b", layer="silver")
    assert keys(search_documents([layered, CUSTOMERS], "silver")) == ["a.b"]
    assert keys(search_documents([doc("a.b", grain="one row for each ticket"), CUSTOMERS], "ticket")) == ["a.b"]


def test_a_hit_says_which_fields_matched_and_with_which_words():
    (first, *_) = search_documents(LAKE, "monthly customer churn").hits
    # The words come in the order of the query, which is month, customer and then churn.
    assert first.matched == {"table": ("month", "churn"),
                             "description": ("month", "customer", "churn"),
                             "grain": ("month",), "owner": ("customer",)}


def test_a_hit_shows_the_words_of_the_name_the_owner_and_the_layer_that_matched():
    (sales,) = [hit for hit in search_documents(LAKE, "gold operations").hits if hit.table == "gold.daily_sales"]
    assert sales.matched == {"table": ("gold",), "owner": ("operations",), "layer": ("gold",)}


def test_a_hit_lists_the_columns_that_matched_and_what_each_holds_in_the_order_of_the_table():
    (first, *_) = search_documents(LAKE, "monthly churn").hits
    assert first.columns == (Column("month", "string", "The first day of the month."),
                             Column("churn_rate", "string", "churned divided by customers_at_start."))
    (only,) = search_documents(LAKE, "city").hits
    assert only.columns == (Column("city", "string", None),)
    assert search_documents(LAKE, "ticket").hits[0].columns == ()


def test_a_column_matches_by_its_description_too():
    (hit,) = search_documents(LAKE, "divided").hits
    assert [column.name for column in hit.columns] == ["churn_rate"]


def test_a_hit_lists_at_most_ten_columns():
    wide = doc("a.wide", columns={f"measure_{number}": None for number in range(15)})
    (hit,) = search_documents([wide], "measure").hits
    assert MAX_COLUMNS == 10
    assert [column.name for column in hit.columns] == [f"measure_{number}" for number in range(10)]


def test_a_hit_does_not_show_the_columns_as_words_of_a_field():
    (hit,) = search_documents(LAKE, "churn_rate").hits
    assert set(hit.matched) <= {"table", "description", "grain", "owner", "layer"}
    assert [column.name for column in hit.columns] == ["churn_rate"]


def test_the_limit_cuts_the_hits_and_the_counts_say_how_many_there_were():
    found = search_documents(LAKE, "month customer", limit=2)  # the sales table has neither word
    assert len(found.hits) == 2 and [hit.rank for hit in found.hits] == [1, 2]
    assert found.matches == 3 and found.searched == 4
    assert len(search_documents(LAKE, "month customer", limit=10).hits) == 3


def test_a_query_that_nothing_matches_has_no_hits():
    found = search_documents(LAKE, "zebra")
    assert found.hits == () and found.matches == 0 and found.searched == 4 and found.terms == ("zebra",)


def test_the_default_limit_is_five_and_the_most_the_tool_gives_is_fifty():
    many = [doc(f"a.table_{number}", description="Sales.") for number in range(8)]
    assert DEFAULT_LIMIT == 5 and MAX_LIMIT == 50
    assert len(search_documents(many, "sales").hits) == 5


@pytest.mark.parametrize("query", ["", "   ", "the of and", "a", "? ! ..."])
def test_a_query_with_no_word_to_search_for_is_an_error_that_says_so(query):
    with pytest.raises(ConfigError, match=r"the query has no word to search for\. Give some words that a table "
                                          r"would use"):
        search_documents(LAKE, query)


@pytest.mark.parametrize("limit", [0, -1, 2.5, "3", True, None])
def test_a_limit_has_to_be_a_whole_number_of_at_least_one(limit):
    with pytest.raises(ValueError, match="limit must be a whole number of at least 1"):
        search_documents(LAKE, "churn", limit=limit)


def test_a_table_that_could_not_be_read_is_found_by_its_name_and_says_why():
    broken = TableDocument("gold.broken_orders", error="the metadata file is gone")
    found = search_documents([broken, CUSTOMERS], "broken orders")
    assert keys(found) == ["gold.broken_orders"]
    assert found.hits[0].error == "the metadata file is gone"
    assert found.hits[0].as_dict()["error"] == "the metadata file is gone"
    assert "error" not in search_documents([CUSTOMERS], "customers").hits[0].as_dict()


def test_the_answer_as_data_has_the_keys_that_the_tool_and_the_command_give():
    data = search_documents(LAKE, "monthly customer churn", limit=1).as_dict()
    assert list(data) == ["query", "terms", "searched", "matches", "results"]
    assert data["query"] == "monthly customer churn" and data["terms"] == ["monthly", "customer", "churn"]
    assert data["searched"] == 4 and data["matches"] == 3
    (first,) = data["results"]
    assert list(first) == ["rank", "table", "score", "layer", "owner", "grain", "description", "matched", "columns"]
    assert first["rank"] == 1 and first["table"] == "gold.churn_by_month" and first["layer"] == "gold"
    assert first["owner"] == "customer insights" and first["grain"] == "one row for each month"
    assert first["matched"]["table"] == ["month", "churn"]
    assert first["columns"][0] == {"name": "month", "type": "string", "description": "The first day of the month."}
    assert json.loads(json.dumps(data)) == data


def test_the_answer_as_data_has_every_hit_in_the_order_of_its_rank():
    found = search_documents(LAKE, "month customer")
    data = found.as_dict()
    assert len(found.hits) == 3
    assert [item["rank"] for item in data["results"]] == [1, 2, 3]
    assert [item["table"] for item in data["results"]] == keys(found)


def test_the_score_is_rounded_to_four_decimals_in_the_data_and_not_in_the_hit():
    found = search_documents(LAKE, "monthly customer churn", limit=1)
    assert found.hits[0].as_dict()["score"] == round(found.hits[0].score, 4)
    assert len(str(found.hits[0].as_dict()["score"]).split(".")[1]) <= 4


def test_the_documents_are_searched_whatever_the_order_they_are_given_in():
    assert keys(search_documents(LAKE, "customer")) == keys(search_documents(list(reversed(LAKE)), "customer"))


def test_a_table_document_is_the_texts_that_the_index_counts():
    assert CHURN.fields()["table"] == "gold.churn_by_month"
    assert CHURN.fields()["columns"] == "month churn_rate active_customers"
    assert CHURN.fields()["column_docs"] == "The first day of the month. churned divided by customers_at_start. "
    assert doc("a.b").fields() == {"table": "a.b", "description": "", "grain": "", "owner": "", "layer": "",
                                   "columns": "", "column_docs": ""}
    assert set(CHURN.fields()) == set(FIELDS)


def test_importing_the_package_loads_neither_pyiceberg_nor_duckdb_nor_the_mcp_sdk():
    code = ("import sys; import local_data_platform.search; "
            "print([name for name in ('pyiceberg', 'pyarrow', 'duckdb', 'mcp', 'anthropic') if name in sys.modules])")
    done = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == "[]"


# ---------------------------------------------------------------------- a real lake


@pytest.fixture(scope="module")
def lake(tmp_path_factory):
    return build_lake(tmp_path_factory.mktemp("lake"))


@pytest.fixture(scope="module")
def tables(lake):
    discovery = discover_tables([lake])
    yield {table.identifier: table for table in discovery.tables}
    discovery.close()


def test_the_lake_has_the_tables_of_the_helper(tables):
    assert sorted(tables) == TABLES


def test_a_table_is_read_with_its_contract_and_the_description_of_each_column(tables):
    document = document_of(tables["gold.churn_by_month"])
    assert document.identifier == "gold.churn_by_month" and document.layer == "gold" and document.error is None
    docs = DOCS["gold.churn_by_month"]
    assert (document.description, document.owner, document.grain) == (docs["description"], docs["owner"], docs["grain"])
    assert [(column.name, column.type) for column in document.columns] == [
        ("month", "string"), ("customers_at_start", "long"), ("churned", "long"), ("churn_rate", "double"),
        ("active_customers", "long")]
    assert {column.name: column.description for column in document.columns} == {
        **docs["columns"], "active_customers": None}


def test_a_table_that_says_nothing_about_itself_has_its_name_and_its_columns(tables):
    document = document_of(tables["raw.customers"])
    assert (document.layer, document.description, document.owner, document.grain) == (None, None, None, None)
    assert [column.name for column in document.columns] == ["customer_id", "city", "signup_date"]
    assert all(column.description is None for column in document.columns)


def test_the_layer_of_a_table_is_its_own_else_its_namespace(tables):
    assert document_of(tables["silver.fct_orders"]).layer == "silver"  # its contract names no layer, its namespace does
    assert document_of(tables["raw.orders"]).layer is None
    assert document_of(tables["gold.daily_sales"]).layer == "gold"


def test_the_layer_that_the_table_carries_wins_over_its_namespace_and_one_that_says_nothing_has_none(tmp_path):
    discovery = discover_tables([build_lake(tmp_path)])
    try:
        by_name = {table.identifier: table for table in discovery.tables}
        assert document_of(by_name["raw.orders"]).layer is None
        contracts.apply_contract(by_name["raw.orders"].load(), contracts.parse_docs({"layer": "silver"}))
        assert document_of(by_name["raw.orders"]).layer == "silver"  # the namespace raw says nothing, the table does
        contracts.apply_contract(by_name["gold.daily_sales"].load(), contracts.parse_docs({"layer": "bronze"}))
        assert document_of(by_name["gold.daily_sales"]).layer == "bronze"  # and the table wins over its namespace
        (hit,) = search_tables(by_name.values(), "bronze").hits
        assert hit.table == "gold.daily_sales" and hit.layer == "bronze" and hit.matched["layer"] == ("bronze",)
    finally:
        discovery.close()


def test_the_layer_that_the_config_declares_wins(tables):
    declared = tables["raw.orders"]
    declared.layer = "silver"
    try:
        assert document_of(declared).layer == "silver"
    finally:
        declared.layer = None


@pytest.mark.parametrize("error", [OSError("the metadata file is gone"), RuntimeError("the catalog is down"),
                                   ValueError("bad metadata"), KeyError("schema")])
def test_a_table_that_cannot_be_loaded_has_a_document_of_its_name_and_the_reason(tables, monkeypatch, error):
    broken = tables["raw.orders"]

    def refuse():
        raise error

    monkeypatch.setattr(broken, "load", refuse)
    document = document_of(broken)
    assert document == TableDocument("raw.orders", error=str(error))
    found = search_tables([broken, tables["raw.customers"]], "orders")
    assert [hit.table for hit in found.hits] == ["raw.orders"] and found.hits[0].error == str(error)


def test_the_tables_of_the_lake_are_ranked_for_the_demo_query(tables):
    found = search_tables(tables.values(), "monthly customer churn")
    assert found.searched == len(TABLES) and found.terms == ("monthly", "customer", "churn")
    first = found.hits[0]
    assert first.table == "gold.churn_by_month" and first.layer == "gold" and first.owner == "customer insights"
    assert first.score > 2 * found.hits[1].score
    assert [column.name for column in first.columns] == ["month", "customers_at_start", "churned", "churn_rate",
                                                         "active_customers"]


def test_a_search_of_tables_gives_the_best_of_them_up_to_the_limit_and_counts_the_rest(tables):
    # Four tables have the word customer, in a name, a description, an owner or a column.
    everything = search_tables(tables.values(), "customer")
    assert everything.matches == 4 and len(everything.hits) == 4
    for found in (search_tables(tables.values(), "customer", 2), search_tables(tables.values(), "customer", limit=2)):
        assert len(found.hits) == 2 and found.matches == 4 and found.searched == len(TABLES)
        assert [hit.table for hit in found.hits] == [hit.table for hit in everything.hits[:2]]


def test_the_search_reads_any_iterable_of_tables(tables):
    found = search_tables((table for table in tables.values()), "salary", 3)
    assert [hit.table for hit in found.hits] == ["secret.salaries"]


def test_a_table_that_is_not_in_what_is_given_is_not_found(tables):
    served = [table for identifier, table in tables.items() if identifier != "secret.salaries"]
    found = search_tables(served, "salaries employee salary")
    assert found.hits == () and found.searched == len(TABLES) - 1


def test_a_change_of_the_contract_is_found_at_the_next_search(tmp_path):
    lake = build_lake(tmp_path)
    discovery = discover_tables([lake])
    try:
        table = next(item for item in discovery.tables if item.identifier == "raw.customers")
        assert search_tables([table], "buyers").hits == ()
        iceberg = table.load()
        contracts.apply_contract(iceberg, contracts.parse_docs({"description": "The buyers of the shop."}))
        (hit,) = search_tables([table], "buyers").hits
        assert hit.table == "raw.customers" and hit.description == "The buyers of the shop."
    finally:
        discovery.close()


def test_the_package_exports_the_search(tables):
    from local_data_platform import search

    found = search.search_tables(tables.values(), "churn")
    assert isinstance(found, search.CatalogSearch) and found.hits[0].table == "gold.churn_by_month"
    assert catalog.search_tables is search.search_tables
