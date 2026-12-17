"""The search of the rows of a table, on the engine that needs nothing but the standard library.

A lake of vendor profiles stands for the listings of a small business, a table with an id, a name, a city and a
description, and the tests ask it what a customer would ask. ``tests/test_search_fts.py`` runs the engine of DuckDB, and
``tests/test_examples.py`` runs both on the restaurant example and compares them.

Every expected rank and number comes from the formula in ``bm25.py`` and from reading the five rows, which are short
enough to read, and not from running the code first and copying what it printed.
"""

import datetime as dt
import json
import socket
import threading
from decimal import Decimal
from pathlib import Path

import pyarrow as pa
import pytest

from local_data_platform.exceptions import ConfigError, TableNotFound
from local_data_platform.mcp_server.discovery import discover_tables
from local_data_platform.mcp_server.tools import MAX_CELL_CHARS
from local_data_platform.search import (
    RecordHit,
    SearchResult,
    clear_cache,
    search,
    search_records,
)
from local_data_platform.search import records as records_module
from tests.search_lake import add_listings

VENDORS = {
    "vendor_id": ["V1", "V2", "V3", "V4", "V5"],
    "name": ["Green Leaf Catering", "Sharma Sweets", "Blue Door Bakery", "Metro Cold Storage", "Annapurna Meals"],
    "city": ["Pune", "Delhi", "Pune", "Mumbai", "Delhi"],
    "about": [
        "Vegetarian catering for weddings and large family dinners, with live counters.",
        "Traditional Indian sweets and snacks, made fresh every morning in ghee.",
        "Sourdough, croissants and cakes baked each morning, with a small seating area.",
        "Temperature controlled warehouse for dairy, meat and frozen goods, open all night.",
        "Home style vegetarian meals delivered to offices and families every weekday."],
    "rating": [4.5, 4.2, 4.8, 3.9, 4.4],
    "since": [2015, 1998, 2019, 2010, 2021],
}
FAMILY_DINNER = "vegetarian catering for a family dinner"


@pytest.fixture(autouse=True)
def fresh_cache():
    """Every test starts with no index kept, and leaves none behind."""
    clear_cache()
    yield
    clear_cache()


@pytest.fixture
def lake(tmp_path):
    """A lake of ``raw.vendors`` and the folder of its configs, which is ``lake / "configs"``."""
    add_listings(tmp_path, "raw.vendors", VENDORS)
    return tmp_path


def ask(lake: Path, query: str = FAMILY_DINNER, **options) -> SearchResult:
    options.setdefault("engine", "stdlib")
    return search(query, table="vendors", config=lake / "configs", **options)


def ids(result: SearchResult) -> list:
    return [hit.id for hit in result.rows]


# ---------------------------------------------------------------------- what a search returns


def test_a_search_returns_the_rows_that_say_the_words_best_first_with_their_rank_score_id_and_columns(lake):
    result = ask(lake)
    # V1 says vegetarian, catering (twice, in the name and the description), family and dinner. V5 says vegetarian,
    # and its families is the family of the question. The other three say none of the words.
    assert ids(result) == ["V1", "V5"]
    assert [hit.rank for hit in result.rows] == [1, 2]
    assert result.rows[0].score > result.rows[1].score > 0
    assert result.matches == 2 and result.searched == 5
    first = result.get()
    assert isinstance(first, RecordHit) and first.id == "V1"
    assert first.row == {"vendor_id": "V1", "name": "Green Leaf Catering", "city": "Pune", "about": VENDORS["about"][0],
                         "rating": 4.5, "since": 2015}


def test_the_result_says_what_was_asked_what_was_searched_and_which_snapshot_it_was(lake):
    from local_data_platform.format.iceberg import Iceberg

    result = ask(lake)
    snapshot = Iceberg("vendors", {"identifier": "raw", "warehouse_path": str(lake / "warehouse")}
                       ).table().current_snapshot().snapshot_id
    assert (result.query, result.table, result.engine) == (FAMILY_DINNER, "raw.vendors", "stdlib")
    assert result.columns == ("name", "city", "about") and result.id_column == "vendor_id"
    assert result.snapshot_id == snapshot and result.cached is False


def test_each_hit_carries_its_own_row_when_the_best_rows_are_not_in_the_order_of_the_table(lake):
    # V2 and V3 say morning once each, V3 in an about of 8 words and V2 in one of 9, so V3 ranks first and is the
    # later row of the table.
    result = ask(lake, "morning")
    assert ids(result) == ["V3", "V2"] and result.rows[0].score > result.rows[1].score
    assert [hit.row["vendor_id"] for hit in result.rows] == ["V3", "V2"]
    assert [hit.row["name"] for hit in result.rows] == ["Blue Door Bakery", "Sharma Sweets"]
    assert [hit.row["city"] for hit in result.rows] == ["Pune", "Delhi"]


def test_the_best_row_is_the_default_of_get_and_a_rank_gets_that_row(lake):
    result = ask(lake)
    assert result.get() is result.rows[0] and result.get(rank=1) is result.rows[0]
    assert result.get(2).id == "V5" and result.get(rank=2).row["name"] == "Annapurna Meals"


@pytest.mark.parametrize("rank", [0, 3, -1, 1.0, "1", None, True])
def test_a_rank_that_no_row_has_is_an_index_error_that_says_how_many_rows_came_back(lake, rank):
    with pytest.raises(IndexError, match=rf"no row has the rank {rank!r}, the search returned 2 rows"):
        ask(lake).get(rank)


def test_the_message_of_a_missing_rank_says_one_row_and_no_rows_in_their_own_words(lake):
    with pytest.raises(IndexError, match="the search returned 1 row$"):
        ask(lake, limit=1).get(2)
    with pytest.raises(IndexError, match="the search returned no rows$"):
        ask(lake, "zebra").get()


def test_rank_of_says_where_a_row_is_by_its_id_and_none_for_a_row_that_is_not_among_the_rows_returned(lake):
    result = ask(lake)
    assert (result.rank_of("V1"), result.rank_of("V5")) == (1, 2)
    assert result.rank_of("V3") is None  # it says none of the words
    assert result.rank_of("V9") is None and result.rank_of(None) is None
    short = ask(lake, limit=1)
    assert short.matches == 2 and short.rank_of("V1") == 1
    # V5 matched and ranks below the limit, which `matches` tells apart from a miss.
    assert short.rank_of("V5") is None
    assert ask(lake, limit=2).rank_of("V5") == 2


def test_rows_with_the_same_score_come_in_the_order_of_the_table(lake):
    result = ask(lake, "pune")  # V1 and V3 are in Pune, each with the word once in a field of the same length
    assert ids(result) == ["V1", "V3"]
    assert result.rows[0].score == result.rows[1].score


def test_a_search_that_matches_no_row_returns_no_rows_and_says_how_many_were_searched(lake):
    result = ask(lake, "zebra")
    assert result.rows == () and result.matches == 0 and result.searched == 5
    assert ask(lake, "zebra").as_dict()["rows"] == []


def test_the_limit_cuts_the_rows_but_not_the_count_of_the_rows_that_matched(lake):
    result = ask(lake, "vegetarian", limit=1)
    assert len(result.rows) == 1 and result.matches == 2
    assert len(ask(lake, "vegetarian", limit=50).rows) == 2


def test_the_default_limit_is_ten(lake):
    big = {"id": [f"r{number:02d}" for number in range(15)], "label": ["melon stall"] * 15}
    add_listings(lake, "raw.stalls", big)
    result = search("melon", table="stalls", config=lake / "configs", engine="stdlib")
    assert (len(result.rows), result.matches, result.searched) == (10, 15, 15)
    assert records_module.DEFAULT_ROW_LIMIT == 10


@pytest.mark.parametrize("limit", [0, -1, True, False, 2.5, "3", None])
def test_a_limit_that_is_not_a_whole_number_of_at_least_one_is_a_value_error(lake, limit):
    with pytest.raises(ValueError, match="limit must be a whole number of at least 1"):
        ask(lake, limit=limit)


@pytest.mark.parametrize("engine", ["", "FTS", "sqlite", None, 3])
def test_an_engine_that_is_not_one_of_the_three_is_a_value_error_that_names_them(lake, engine):
    with pytest.raises(ValueError, match="engine must be one of auto, fts, stdlib"):
        ask(lake, engine=engine)


@pytest.mark.parametrize("query", ["", "   ", "the for a", "!!! ???", "a b"])
def test_a_query_with_no_word_to_search_for_is_a_config_error_that_says_what_to_give(lake, query):
    with pytest.raises(ConfigError, match="the query has no word to search for. Give some words that a row would use"):
        ask(lake, query)


# ---------------------------------------------------------------------- how a text is read


def test_the_ends_of_words_and_the_case_do_not_matter(lake):
    assert ids(ask(lake, "cake")) == ids(ask(lake, "CAKES")) == ids(ask(lake, "Cakes")) == ["V3"]
    assert ids(ask(lake, "family")) == ids(ask(lake, "families")) == ["V1", "V5"]  # dinner and families of two rows
    assert ids(ask(lake, "DELHI")) == ["V2", "V5"]


def test_a_query_is_put_in_lower_case_before_it_is_cut_into_words_as_a_text_is(tmp_path):
    add_listings(tmp_path, "raw.apps", {"id": ["a", "b"], "label": ["Todo list for the family", "Notes and reminders"]})
    config = tmp_path / "configs"
    # Cut at the capital, the two words of ToDo are stop words and the query would have nothing to look for. It is the
    # word todo, which is what the text says, and it has to be a query that finds the row.
    assert ids(search("ToDo", table="apps", config=config, engine="stdlib")) == ["a"]
    assert ids(search("todo", table="apps", config=config, engine="stdlib")) == ["a"]
    assert ids(search("TODO", table="apps", config=config, engine="stdlib")) == ["a"]


def test_only_the_words_are_compared_so_a_word_with_the_same_meaning_finds_nothing(lake):
    assert ask(lake, "bakery").matches == 1  # the name of V3 says it
    assert ask(lake, "patisserie").rows == ()  # it means the same and no row says it


def test_a_word_that_every_row_says_still_finds_every_row(tmp_path):
    add_listings(tmp_path, "raw.stalls", {"id": ["a", "b", "c"], "label": ["melon stall", "melon cart", "melon van"]})
    result = search("melon", table="stalls", config=tmp_path / "configs", engine="stdlib")
    assert ids(result) == ["a", "b", "c"] and all(score > 0 for score in (hit.score for hit in result.rows))


def test_accents_and_capitals_are_not_part_of_a_word_and_a_camel_case_name_is_one_word(tmp_path):
    add_listings(tmp_path, "raw.venues", {"id": ["a", "b", "c", "d"], "label": [
        "Phở Bò Hà Nội, a noodle soup", "A café on the corner", "YouTube studio for hire", "iPhone repair"]})
    config = tmp_path / "configs"
    find = lambda query: ids(search(query, table="venues", config=config, engine="stdlib"))  # noqa: E731
    assert find("pho bo ha noi") == ["a"] and find("PHỞ") == ["a"] and find("hà nội") == ["a"]
    assert find("cafe") == ["b"] and find("CAFÉ") == ["b"]
    assert find("youtube") == ["c"] and find("YouTube") == ["c"]  # one word, as it is written in the text
    assert find("iphone") == ["d"]
    assert find("you tube") == []


def test_a_number_of_two_digits_or_more_in_a_text_is_a_word_and_a_digit_alone_is_not(tmp_path):
    add_listings(tmp_path, "raw.venues", {"id": ["a", "b"], "label": ["Route 66 diner, open since 1998", "Stall 7"]})
    config = tmp_path / "configs"
    assert ids(search("66", table="venues", config=config, engine="stdlib")) == ["a"]
    assert ids(search("since 1998", table="venues", config=config, engine="stdlib")) == ["a"]
    with pytest.raises(ConfigError, match="no word to search for"):
        search("7", table="venues", config=config, engine="stdlib")  # a word of one character is left out


def test_a_value_that_is_null_or_empty_says_nothing_and_does_not_stop_the_search(tmp_path):
    add_listings(tmp_path, "raw.venues", {"id": ["a", "b", "c", "d"], "label": ["melon stall", None, "", "plum stall"],
                                          "note": [None, "melon cart", None, ""]})
    result = search("melon", table="venues", config=tmp_path / "configs", engine="stdlib")
    assert ids(result) == ["a", "b"] and result.searched == 4


# ---------------------------------------------------------------------- the columns that are searched


def test_the_text_columns_are_searched_by_default_and_the_id_and_the_numbers_are_not(lake):
    result = ask(lake, "2015")  # the year that V1 started, in a column of numbers
    assert result.columns == ("name", "city", "about") and result.matches == 0
    assert ask(lake, "V3").matches == 0  # the id is not searched either
    assert ask(lake, "4.8 rating").matches == 0  # and neither is the rating of V3, which is 4.8


def test_the_columns_to_search_may_be_named_and_a_column_that_is_not_named_is_not_searched(lake):
    assert ids(ask(lake, "pune", text_columns=["city"])) == ["V1", "V3"]
    assert ask(lake, "pune", text_columns=["about"]).rows == ()
    assert ask(lake, "pune", text_columns=["name", "about"]).rows == ()
    named = ask(lake, "pune", text_columns=("city", "city"))
    assert named.columns == ("city",)  # a column named twice is one column


def test_a_column_that_holds_ids_is_searched_when_it_is_named(lake):
    result = ask(lake, "v3", text_columns=["vendor_id"])
    assert ids(result) == ["V3"] and result.columns == ("vendor_id",)


def test_a_column_that_is_the_id_may_be_searched_as_well_and_is_named_by_itself(lake):
    result = ask(lake, "sharma", text_columns=["name"], id_column="name")
    assert ids(result) == ["Sharma Sweets"] and result.id_column == "name"


def test_the_id_column_is_the_first_column_when_the_table_declares_no_key(lake):
    assert ask(lake).id_column == "vendor_id"
    shuffled = {"name": VENDORS["name"], "vendor_id": VENDORS["vendor_id"], "about": VENDORS["about"]}
    add_listings(lake, "raw.shuffled", shuffled)
    result = search("sweets", table="shuffled", config=lake / "configs", engine="stdlib")
    assert result.id_column == "name" and ids(result) == ["Sharma Sweets"]


def test_the_id_column_is_the_one_column_of_the_primary_key_that_the_contract_declares(lake):
    shuffled = {"name": VENDORS["name"], "vendor_id": VENDORS["vendor_id"], "about": VENDORS["about"]}
    add_listings(lake, "raw.keyed", shuffled, docs={"description": "Vendors.", "primary_key": ["vendor_id"]})
    result = search("sweets", table="keyed", config=lake / "configs", engine="stdlib")
    assert result.id_column == "vendor_id" and ids(result) == ["V2"]
    assert result.columns == ("name", "about")  # the key is named id-like, so it is not text to search


def test_a_primary_key_of_two_columns_names_no_row_so_the_first_column_does(lake):
    add_listings(lake, "raw.composite", {"name": VENDORS["name"], "city": VENDORS["city"], "about": VENDORS["about"]},
                 docs={"description": "Vendors.", "primary_key": ["name", "city"]})
    assert search("sweets", table="composite", config=lake / "configs", engine="stdlib").id_column == "name"
    add_listings(lake, "raw.reversed", {"name": VENDORS["name"], "city": VENDORS["city"], "about": VENDORS["about"]},
                 docs={"description": "Vendors.", "primary_key": ["city", "name"]})  # it does not start with the column
    assert search("sweets", table="reversed", config=lake / "configs", engine="stdlib").id_column == "name"


def test_a_primary_key_of_a_column_that_the_table_no_longer_has_names_no_row_so_the_first_column_does(lake):
    table = add_listings(lake, "raw.coded", {"label": ["melon stall", "plum cart"], "code": ["c1", "c2"]},
                         docs={"description": "Stalls.", "primary_key": ["code"]})
    assert search("melon", table="coded", config=lake / "configs", engine="stdlib").id_column == "code"
    with table.table().update_schema() as update:  # the contract still says code, and the column is gone
        update.delete_column("code")
    clear_cache()
    result = search("melon", table="coded", config=lake / "configs", engine="stdlib")
    assert result.id_column == "label" and ids(result) == ["melon stall"]


def test_a_column_is_an_id_when_it_is_called_id_or_ends_in_underscore_id_in_any_case_and_no_other_is(tmp_path):
    add_listings(tmp_path, "raw.ledger", {
        "ID": ["a", "b"], "Region_ID": ["x", "y"], "paid": ["paid in cash", "paid by card"],
        "grid": ["north", "south"], "Label": ["melon stall", "plum cart"]})
    result = search("melon", table="ledger", config=tmp_path / "configs", engine="stdlib")
    assert result.id_column == "ID" and result.columns == ("paid", "grid", "Label")  # paid and grid end in id, no more
    assert ids(search("cash", table="ledger", config=tmp_path / "configs", engine="stdlib")) == ["a"]


def test_a_column_that_does_not_exist_is_a_config_error_that_lists_the_columns(lake):
    with pytest.raises(ConfigError, match="raw.vendors has no column 'town' to use as a text column. Its columns are "
                                          "vendor_id, name, city, about, rating, since"):
        ask(lake, text_columns=["town"])
    with pytest.raises(ConfigError, match="no column 'key' to use as the id column"):
        ask(lake, id_column="key")


def test_a_column_that_is_not_text_is_a_config_error_that_names_the_text_columns(lake):
    with pytest.raises(ConfigError, match=r"the column 'rating' of raw.vendors is double, and only text columns can be "
                                          r"searched. The text columns are vendor_id, name, city, about"):
        ask(lake, text_columns=["name", "rating"])


@pytest.mark.parametrize("columns", ["name", [], ()])
def test_text_columns_must_be_a_list_of_names(lake, columns):
    with pytest.raises(ConfigError, match=r"text_columns must be a list of the names of columns, such as \['name', "
                                          r"'description'\]"):
        ask(lake, text_columns=columns)


def test_a_table_with_no_text_column_apart_from_its_ids_is_a_config_error_that_says_what_it_has(lake):
    add_listings(lake, "raw.numbers", {"id": ["a", "b"], "region_id": ["x", "y"], "amount": [1.5, 2.5], "n": [1, 2]})
    with pytest.raises(ConfigError, match=(
            r"raw.numbers has no text column to search, apart from the columns that hold ids. "
            r"Its columns are id \(string\), region_id \(string\), amount \(double\), n \(long\). "
            r"Name the columns to search with text_columns")):
        search("melon", table="numbers", config=lake / "configs", engine="stdlib")


def test_a_column_that_is_a_list_cannot_name_a_row(lake):
    add_listings(lake, "raw.tagged", {"name": ["melon stall"], "tags": [["a", "b"]]})
    with pytest.raises(ConfigError, match="the column 'tags' of raw.tagged is list<.*>, which cannot name a row. Use a "
                                          "column of one value, such as a string or a number, as id_column"):
        search("melon", table="tagged", config=lake / "configs", engine="stdlib", id_column="tags")


# ---------------------------------------------------------------------- finding the table


def test_a_table_is_found_by_its_name_or_its_identifier(lake):
    assert ids(search("sweets", table="vendors", config=lake / "configs", engine="stdlib")) == ["V2"]
    assert ids(search("sweets", table="raw.vendors", config=lake / "configs", engine="stdlib")) == ["V2"]


def test_a_name_that_two_tables_have_has_to_be_given_as_the_identifier(lake):
    add_listings(lake, "ref.vendors", {"vendor_id": ["R1"], "name": ["Reference Sweets"]})
    with pytest.raises(ConfigError, match=(
            r"'vendors' is the name of 2 tables, raw.vendors, ref.vendors. "
            r"Give the whole identifier, such as raw.vendors")):
        search("sweets", table="vendors", config=lake / "configs", engine="stdlib")
    assert ids(search("sweets", table="ref.vendors", config=lake / "configs", engine="stdlib")) == ["R1"]
    assert ids(search("sweets", table="raw.vendors", config=lake / "configs", engine="stdlib")) == ["V2"]


def test_a_table_that_is_not_there_is_a_table_not_found_that_lists_the_tables(lake):
    add_listings(lake, "raw.stalls", {"id": ["a"], "label": ["melon"]})
    with pytest.raises(TableNotFound, match="no table 'sellers' was found. The tables are raw.stalls, raw.vendors$"):
        search("sweets", table="sellers", config=lake / "configs", engine="stdlib")


def test_a_list_of_exactly_ten_tables_is_whole_and_says_nothing_of_more(lake):
    for number in range(9):
        add_listings(lake, f"raw.t{number:02d}", {"id": ["a"], "label": ["melon"]})
    with pytest.raises(TableNotFound, match=r"The tables are raw.t00, raw.t01, raw.t02, raw.t03, raw.t04, raw.t05, "
                                            r"raw.t06, raw.t07, raw.t08, raw.vendors$"):
        search("melon", table="nothing", config=lake / "configs", engine="stdlib")


def test_a_list_of_the_tables_is_cut_at_ten_and_says_how_many_more_there_are(lake):
    for number in range(11):
        add_listings(lake, f"raw.t{number:02d}", {"id": ["a"], "label": ["melon"]})
    with pytest.raises(TableNotFound, match=r"The tables are raw.t00, raw.t01, raw.t02, raw.t03, raw.t04, raw.t05, "
                                            r"raw.t06, raw.t07, raw.t08, raw.t09 and 2 more$"):
        search("melon", table="nothing", config=lake / "configs", engine="stdlib")


def test_a_table_that_does_not_exist_yet_cannot_be_searched_and_says_why(lake):
    from tests.search_lake import missing_config

    missing_config(lake / "configs")
    for name in ("not_built", "gold.not_built"):  # by its name and by its identifier
        with pytest.raises(TableNotFound, match="gold.not_built cannot be searched: .*run the pipeline first"):
            search("melon", table=name, config=lake / "configs", engine="stdlib")


def test_a_search_of_configs_that_hold_no_table_says_so(tmp_path):
    (tmp_path / "empty").mkdir()
    with pytest.raises(TableNotFound, match="no table 'vendors' was found, because no table was found at all"):
        search("sweets", table="vendors", config=tmp_path / "empty", engine="stdlib")


def test_a_search_with_no_config_and_no_catalog_is_a_config_error():
    with pytest.raises(ConfigError, match="search needs at least one config or catalog to find the table in"):
        search("sweets", table="vendors")


def test_the_allowlist_and_the_layer_narrow_the_tables_that_can_be_found(lake):
    configs = lake / "configs"
    with pytest.raises(TableNotFound, match="no table 'vendors' was found"):
        search("sweets", table="vendors", config=configs, allow="gold.*", engine="stdlib")
    assert ids(search("sweets", table="vendors", config=configs, allow=["raw.*"], engine="stdlib")) == ["V2"]
    with pytest.raises(TableNotFound, match="no table 'vendors' was found"):
        search("sweets", table="vendors", config=configs, layer="gold", engine="stdlib")


def test_a_catalog_spec_is_enough_to_find_a_table(lake, tmp_path):
    spec = tmp_path / "catalog.json"
    spec.write_text(json.dumps({"catalog": {"identifier": "raw", "warehouse_path": str(lake / "warehouse")}}))
    assert ids(search("sweets", table="vendors", catalog=spec, engine="stdlib")) == ["V2"]
    assert ids(search("sweets", table="vendors", catalog=[spec], config=[lake / "configs"], engine="stdlib")) == ["V2"]


def test_a_config_and_a_catalog_may_be_given_as_text_as_well_as_a_path(lake, tmp_path):
    spec = tmp_path / "catalog.json"
    spec.write_text(json.dumps({"catalog": {"identifier": "raw", "warehouse_path": str(lake / "warehouse")}}))
    assert ids(search("sweets", table="vendors", config=str(lake / "configs"), engine="stdlib")) == ["V2"]
    assert ids(search("sweets", table="vendors", catalog=str(spec), engine="stdlib")) == ["V2"]
    assert ids(search("sweets", table="vendors", config=[str(lake / "configs")], engine="stdlib")) == ["V2"]


def test_search_records_takes_the_table_that_a_discovery_found(lake):
    discovery = discover_tables([lake / "configs"])
    try:
        (table,) = discovery.tables
        result = search_records(table, FAMILY_DINNER, engine="stdlib")
    finally:
        discovery.close()
    assert ids(result) == ["V1", "V5"] and result.table == "raw.vendors"


def test_the_catalogs_are_closed_after_a_search_and_after_one_that_fails(lake, monkeypatch):
    from local_data_platform.mcp_server.discovery import Discovery

    closed = []
    original = Discovery.close

    def spy(self):
        closed.append(self)
        original(self)

    monkeypatch.setattr(Discovery, "close", spy)
    ask(lake)
    assert len(closed) == 1
    with pytest.raises(ConfigError):
        ask(lake, "the for")
    assert len(closed) == 2
    with pytest.raises(TableNotFound):
        search("x", table="nothing", config=lake / "configs")
    assert len(closed) == 3


# ---------------------------------------------------------------------- tables with nothing in them, and big ones


def test_a_table_with_no_snapshot_yet_has_nothing_to_find(tmp_path):
    from local_data_platform.format.iceberg import Iceberg

    target = Iceberg("empty", {"identifier": "raw", "warehouse_path": str(tmp_path / "warehouse")})
    target._load_or_create(pa.schema([("id", pa.string()), ("label", pa.string())]))
    add_config(tmp_path, "raw", "empty")
    result = search("melon", table="empty", config=tmp_path / "configs", engine="stdlib")
    assert (result.snapshot_id, result.searched, result.matches, result.rows) == (None, 0, 0, ())


def test_a_table_whose_rows_were_all_deleted_has_nothing_to_find(tmp_path):
    from pyiceberg.expressions import AlwaysTrue

    target = add_listings(tmp_path, "raw.gone", {"id": ["a", "b"], "label": ["melon", "plum"]})
    target.table().delete(delete_filter=AlwaysTrue())
    result = search("melon", table="gone", config=tmp_path / "configs", engine="stdlib")
    assert (result.searched, result.matches, result.rows) == (0, 0, ()) and result.snapshot_id is not None


def add_config(root: Path, namespace: str, name: str) -> None:
    from tests.search_lake import _write_config

    configs = root / "configs"
    configs.mkdir(parents=True, exist_ok=True)
    _write_config(configs, namespace, name)


def test_a_table_with_more_rows_than_max_rows_is_a_config_error_and_is_not_cut(lake):
    with pytest.raises(ConfigError, match="raw.vendors has more than 4 rows. The index of a search is built in memory"):
        ask(lake, max_rows=4)
    assert ask(lake, max_rows=5).searched == 5  # exactly as many as the limit is fine
    again = ask(lake, max_rows=5)
    assert again.cached is True and again.searched == 5  # and it is fine for the index that was kept
    with pytest.raises(ConfigError, match="raw.vendors has 5 rows, which is more than max_rows, 4"):
        ask(lake, max_rows=4)  # the index of the 5 rows is kept now, and the limit is still the limit of this search


def test_a_max_rows_that_is_not_a_whole_number_of_at_least_one_is_a_value_error(lake):
    for value in (0, -3, True, 2.5, None):
        with pytest.raises(ValueError, match="max_rows must be a whole number of at least 1"):
            ask(lake, max_rows=value)


# ---------------------------------------------------------------------- the index follows the snapshot


def test_a_second_search_of_a_table_that_did_not_change_reuses_the_index_whatever_the_words(lake):
    first = ask(lake)
    again = ask(lake)
    other = ask(lake, "sweets")
    assert (first.cached, again.cached, other.cached) == (False, True, True)
    assert first.snapshot_id == again.snapshot_id == other.snapshot_id and ids(first) == ids(again)


def test_rows_that_are_appended_are_found_by_the_next_search_which_builds_the_index_again(lake):
    from local_data_platform.format.iceberg import Iceberg

    before = ask(lake, "sourdough")
    assert ids(before) == ["V3"] and before.searched == 5
    assert ask(lake, "sourdough").cached is True

    table = Iceberg("vendors", {"identifier": "raw", "warehouse_path": str(lake / "warehouse")})
    table.put(pa.table({"vendor_id": ["V6", "V7"], "name": ["Rye Bread Works", "Oven Door Pizza"],
                        "city": ["Pune", "Goa"], "about": ["Sourdough rye loaves baked at night.",
                                                           "Wood fired pizza and garlic sourdough."],
                        "rating": [4.1, 4.6], "since": [2022, 2023]}), "append")

    after = ask(lake, "sourdough")
    assert after.cached is False and after.searched == 7 and after.snapshot_id != before.snapshot_id
    assert sorted(ids(after)) == ["V3", "V6", "V7"]
    assert after.rank_of("V6") is not None and after.rank_of("V7") is not None
    assert ask(lake, "sourdough").cached is True  # and the new index is the one that is kept


def test_rows_that_are_replaced_are_searched_as_they_are_now(lake):
    from local_data_platform.format.iceberg import Iceberg

    assert ids(ask(lake, "sweets")) == ["V2"]
    table = Iceberg("vendors", {"identifier": "raw", "warehouse_path": str(lake / "warehouse")})
    changed = {**VENDORS, "about": [text.replace("sweets", "chocolates") for text in VENDORS["about"]],
               "name": [text.replace("Sweets", "Treats") for text in VENDORS["name"]]}
    table.put(pa.table(changed), "overwrite")
    assert ask(lake, "sweets").rows == () and ids(ask(lake, "chocolates")) == ["V2"]


def test_a_column_that_the_table_got_after_its_last_snapshot_is_searched_as_empty_and_then_as_it_is_filled(lake):
    from pyiceberg.types import StringType

    from local_data_platform.format.iceberg import Iceberg

    table = Iceberg("vendors", {"identifier": "raw", "warehouse_path": str(lake / "warehouse")})
    with table.table().update_schema() as update:  # the schema changes, and no row is written, so the snapshot is old
        update.add_column("town", StringType())

    before = ask(lake, "sweets")
    assert before.columns == ("name", "city", "about", "town")
    assert ids(before) == ["V2"] and before.get().row["town"] is None and list(before.get().row)[-1] == "town"
    only = ask(lake, "sweets", text_columns=["town"])
    assert only.rows == () and only.matches == 0 and only.searched == 5 and only.columns == ("town",)
    as_the_id = ask(lake, "sweets", id_column="town")
    assert as_the_id.id_column == "town" and [hit.id for hit in as_the_id.rows] == [None]

    towns = ["Kothrud", "Chandni Chowk", "Aundh", "Andheri", "Karol Bagh"]
    table.put(pa.table({**VENDORS, "town": towns}), "overwrite")
    found = ask(lake, "kothrud")
    assert ids(found) == ["V1"] and found.get().row["town"] == "Kothrud" and found.snapshot_id != before.snapshot_id


def test_clear_cache_makes_the_next_search_build_the_index_again(lake):
    ask(lake)
    assert ask(lake).cached is True
    clear_cache()
    assert ask(lake).cached is False


def test_one_index_is_kept_for_each_set_of_columns_and_each_engine(lake):
    assert ask(lake, text_columns=["city"]).cached is False
    assert ask(lake, text_columns=["about"]).cached is False
    assert ask(lake, text_columns=["city"]).cached is True and ask(lake, text_columns=["about"]).cached is True
    assert ask(lake, text_columns=["city"], id_column="name").cached is False  # another id column is another index
    assert ask(lake, engine="auto").cached is False  # auto is not stdlib until it has looked
    assert ask(lake, engine="auto").cached is True


def test_the_indexes_of_the_tables_searched_last_are_kept_and_the_oldest_is_let_go(lake, monkeypatch):
    monkeypatch.setattr(records_module, "CACHE_SIZE", 2)
    for name in ("one", "two", "three"):
        add_listings(lake, f"raw.{name}", {"id": ["a"], "label": ["melon stall"]})
    find = lambda name: search("melon", table=name, config=lake / "configs", engine="stdlib").cached  # noqa: E731
    assert (find("one"), find("two")) == (False, False)
    assert find("one") is True  # it is now the most recent, so two is the oldest
    assert find("three") is False  # three is built, and two goes
    assert find("one") is True and find("three") is True
    assert find("two") is False  # two was let go, so it is built again


def test_an_index_that_is_built_again_for_a_new_snapshot_counts_as_the_one_used_last(lake, monkeypatch):
    monkeypatch.setattr(records_module, "CACHE_SIZE", 2)
    tables = {name: add_listings(lake, f"raw.{name}", {"id": ["a"], "label": ["melon stall"]})
              for name in ("one", "two", "three")}
    find = lambda name: search("melon", table=name, config=lake / "configs", engine="stdlib").cached  # noqa: E731
    assert (find("one"), find("two")) == (False, False)  # one is the oldest of the two that are kept
    tables["one"].put(pa.table({"id": ["b"], "label": ["melon cart"]}), "append")
    assert find("one") is False  # the table has a new snapshot, so its index is built again, and it is the newest now
    assert find("three") is False  # three is built, and the oldest index goes, which is two and not one
    assert find("one") is True
    assert find("two") is False


def test_an_index_that_is_let_go_still_serves_the_search_that_holds_it(lake, monkeypatch):
    monkeypatch.setattr(records_module, "CACHE_SIZE", 1)
    add_listings(lake, "raw.other", {"id": ["a"], "label": ["melon stall"]})
    original = records_module.StdlibIndex.rank
    others, started = [], []

    def rank_after_another_search(self, query, limit):
        if not started:  # the first call is the search of the vendors, and the table of another search takes its place
            started.append(True)
            others.append(search("melon", table="other", config=lake / "configs", engine="stdlib"))
        return original(self, query, limit)

    monkeypatch.setattr(records_module.StdlibIndex, "rank", rank_after_another_search)
    result = ask(lake)
    assert ids(result) == ["V1", "V5"] and ids(others[0]) == ["a"]
    assert ask(lake).cached is False  # the index of the vendors was let go by the other search


def test_several_searches_at_once_of_one_table_all_find_the_same_rows(lake):
    answers, errors = [], []

    def work():
        try:
            answers.append(ids(ask(lake)))
        except Exception as error:  # noqa: BLE001 - the test reports any failure of a thread
            errors.append(error)

    threads = [threading.Thread(target=work) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == [] and answers == [["V1", "V5"]] * 8


# ---------------------------------------------------------------------- the result as data


def test_as_dict_is_json_ready_and_keeps_every_column_of_the_row(lake):
    data = ask(lake, limit=1).as_dict()
    assert json.loads(json.dumps(data, allow_nan=False)) == data
    assert list(data) == [
        "query", "table", "columns", "id_column", "engine", "snapshot_id", "searched", "matches", "rows"]
    assert data["columns"] == ["name", "city", "about"] and data["rows"][0]["id"] == "V1"
    assert list(data["rows"][0]) == ["rank", "score", "id", "row"]
    assert data["rows"][0]["row"]["since"] == 2015 and data["matches"] == 2


def test_as_dict_makes_decimals_dates_bytes_nan_and_very_long_text_safe_the_way_ldp_mcp_does(tmp_path):
    long_text = "melon " + "x" * (MAX_CELL_CHARS + 10)
    add_listings(tmp_path, "raw.mixed", {
        "id": ["a"], "label": [long_text], "price": pa.array([Decimal("1.50")], pa.decimal128(10, 2)),
        "at": pa.array([dt.datetime(2026, 1, 2, 3, 4, 5)], pa.timestamp("us")),
        "day": pa.array([dt.date(2026, 1, 2)], pa.date32()), "blob": pa.array([b"ab"], pa.binary()),
        "ratio": pa.array([float("nan")], pa.float64())})
    row = search("melon", table="mixed", config=tmp_path / "configs", engine="stdlib").as_dict()["rows"][0]["row"]
    assert row["price"] == "1.50" and row["at"] == "2026-01-02T03:04:05" and row["day"] == "2026-01-02"
    assert row["blob"] == "YWI=" and row["ratio"] == "NaN"
    cut = len(long_text) - MAX_CELL_CHARS
    assert row["label"] == long_text[:MAX_CELL_CHARS] + f"...[{cut} more characters]"


def test_as_dict_makes_an_id_that_is_a_decimal_or_a_date_safe_too(tmp_path):
    add_listings(tmp_path, "raw.keyed", {"code": pa.array([Decimal("12.50"), Decimal("7.25")], pa.decimal128(10, 2)),
                                         "since": pa.array([dt.date(2026, 1, 2), dt.date(2026, 3, 4)], pa.date32()),
                                         "label": ["melon stall", "plum cart"]})
    config = tmp_path / "configs"
    by_code = search("melon", table="keyed", config=config, engine="stdlib")
    assert by_code.get().id == Decimal("12.50")  # python's value, as the rows have it
    assert by_code.as_dict()["rows"][0]["id"] == "12.50" and json.dumps(by_code.as_dict(), allow_nan=False)
    by_day = search("melon", table="keyed", config=config, engine="stdlib", id_column="since")
    assert by_day.get().id == dt.date(2026, 1, 2)
    assert by_day.as_dict()["rows"][0]["id"] == "2026-01-02" and json.dumps(by_day.as_dict(), allow_nan=False)


def test_the_rows_of_a_result_are_the_values_that_python_has_for_them(tmp_path):
    add_listings(tmp_path, "raw.mixed", {"id": ["a"], "label": ["melon"],
                                         "price": pa.array([Decimal("1.50")], pa.decimal128(10, 2)),
                                         "at": pa.array([dt.datetime(2026, 1, 2, 3, 4, 5)], pa.timestamp("us"))})
    row = search("melon", table="mixed", config=tmp_path / "configs", engine="stdlib").get().row
    assert row["price"] == Decimal("1.50") and row["at"] == dt.datetime(2026, 1, 2, 3, 4, 5)


def test_a_hit_and_a_result_are_frozen_values(lake):
    result = ask(lake)
    with pytest.raises(AttributeError):
        result.matches = 9
    with pytest.raises(AttributeError):
        result.rows[0].rank = 9


# ---------------------------------------------------------------------- what it promises


def test_a_search_needs_no_network_and_no_api_key(lake, monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("a search must not touch the network")

    for name in ("connect", "connect_ex", "sendto"):
        monkeypatch.setattr(socket.socket, name, refuse)
    for name in ("create_connection", "getaddrinfo"):
        monkeypatch.setattr(socket, name, refuse)
    for key in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY"):
        monkeypatch.delenv(key, raising=False)
    assert ids(ask(lake)) == ["V1", "V5"]


def test_a_search_reads_the_table_and_writes_nothing(lake):
    def files() -> list[tuple[str, int]]:
        return sorted((str(path.relative_to(lake)), path.stat().st_size) for path in lake.rglob("*") if path.is_file())

    before = files()
    ask(lake)
    ask(lake, "sweets", limit=1)
    assert files() == before


def test_the_search_of_rows_is_exported_and_importing_it_loads_no_heavy_library():
    import subprocess
    import sys

    code = ("import sys; from local_data_platform.search import search, search_records, SearchResult, RecordHit, "
            "clear_cache; print([name for name in ('pyiceberg', 'pyarrow', 'duckdb', 'mcp', 'anthropic') "
            "if name in sys.modules])")
    done = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == "[]"
