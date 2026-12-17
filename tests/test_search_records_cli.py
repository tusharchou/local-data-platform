"""``ldp search --table``: the rows of a table, what it prints, what its options do and how it fails.

It runs on a lake of five vendor profiles, as ``tests/test_search_records.py`` does, with the engine that needs nothing
but the standard library unless a test says otherwise, so that the numbers do not depend on what is installed.
"""

import json
import re
import socket
from pathlib import Path

import pytest

from local_data_platform.cli import build_parser, main
from local_data_platform.mcp_server.discovery import Discovery, discover_tables
from local_data_platform.search import clear_cache, search_records
from local_data_platform.search import fts as fts_module
from local_data_platform.search.cli import CELL_WIDTH
from tests.search_lake import add_listings
from tests.support import requires_fts_extension
from tests.test_search_records import FAMILY_DINNER, VENDORS


@pytest.fixture(autouse=True)
def fresh_cache():
    clear_cache()
    yield
    clear_cache()


@pytest.fixture
def lake(tmp_path) -> Path:
    add_listings(tmp_path, "raw.vendors", VENDORS)
    return tmp_path


def run(capsys, lake: Path, *argv: str) -> tuple[int, str, str]:
    status = main(["search", "--config", str(lake / "configs"), *argv])
    printed = capsys.readouterr()
    return status, printed.out, printed.err


def error_line(err: str) -> str:
    """The one line that ldp printed for an error.

    The other lines of stderr are not the business of a test of the command: DuckDB without its iceberg extension logs a
    warning there, on some machines and not on others, so stderr is never compared whole and its first line is never
    assumed.
    """
    lines = [line for line in err.splitlines() if line.startswith("ldp: error:")]
    assert len(lines) == 1, err
    return lines[0]


def quiet(err: str) -> bool:
    """Whether ldp printed no error and no traceback, whatever else a library logged on stderr."""
    return "ldp: error:" not in err and "Traceback" not in err


def cells(out: str) -> list[list[str]]:
    """The cells of the data rows of the table that the command prints, after its header and its rule."""
    lines = out.splitlines()
    start = next(index for index, line in enumerate(lines) if line.startswith("----")) + 1
    return [re.split(r"\s{2,}", line.strip()) for line in lines[start:] if line and not line.startswith("(")]


def expected(lake: Path, query: str = FAMILY_DINNER, **options):
    discovery = discover_tables([lake / "configs"])
    try:
        return search_records(discovery.tables[0], query, engine="stdlib", **options)
    finally:
        discovery.close()


# ---------------------------------------------------------------------- what it prints


def test_the_rows_are_printed_best_first_with_their_rank_score_id_and_the_text_columns_that_were_searched(lake, capsys):
    status, out, err = run(capsys, lake, "--table", "vendors", "--engine", "stdlib", FAMILY_DINNER)
    assert status == 0 and quiet(err)
    lines = out.splitlines()
    assert lines[0] == f'2 of 5 rows of raw.vendors match "{FAMILY_DINNER}" (stdlib)'
    assert lines[1].split() == ["rank", "score", "vendor_id", "name", "city", "about"]
    assert lines[-1] == "(2 rows)"
    first, second = cells(out)
    result = expected(lake)
    assert first[:5] == ["1", f"{result.rows[0].score:.2f}", "V1", "Green Leaf Catering", "Pune"]
    assert second[:5] == ["2", f"{result.rows[1].score:.2f}", "V5", "Annapurna Meals", "Delhi"]
    # The columns that were not searched are not shown.
    assert not any(column in lines[1] for column in ("rating", "since"))


def test_a_text_longer_than_the_width_of_a_cell_is_cut_with_three_dots_and_a_shorter_one_is_whole(lake, capsys):
    assert CELL_WIDTH == 40
    out = run(capsys, lake, "--table", "vendors", "--engine", "stdlib", FAMILY_DINNER)[1]
    about = VENDORS["about"][0]
    assert cells(out)[0][5] == about[:37] + "..." and len(cells(out)[0][5]) == 40
    exact = "x" * 40
    add_listings(lake, "raw.cells", {"id": ["a", "b"], "label": [f"melon {exact[:34]}", f"melon {exact[:35]}"]})
    shown = [row[3] for row in cells(run(capsys, lake, "--table", "cells", "--engine", "stdlib", "melon")[1])]
    assert shown == [f"melon {'x' * 34}", f"melon {'x' * 31}..."]  # 40 characters whole, and 41 cut to 40


def test_the_ids_that_are_numbers_are_right_aligned_like_every_number_that_ldp_prints(lake, capsys):
    add_listings(lake, "raw.numbered", {"id": [7, 120, 3], "label": ["melon", "melon", "melon"]})
    out = run(capsys, lake, "--table", "numbered", "--engine", "stdlib", "melon")[1]
    body = out.splitlines()[3:6]
    found = [re.match(r"(\s*\d+\s+[\d.]+\s+(\d+))\s+melon$", line) for line in body]
    assert [match.group(2) for match in found] == ["7", "120", "3"]  # the order of the table, as the scores are equal
    assert len({match.end(1) for match in found}) == 1  # the three numbers end in the same column


def test_the_words_may_be_given_without_quotes(lake, capsys):
    quoted = run(capsys, lake, "--table", "vendors", "--engine", "stdlib", FAMILY_DINNER)
    bare = run(capsys, lake, "--table", "vendors", "--engine", "stdlib", *FAMILY_DINNER.split())
    assert bare == quoted


def test_a_table_is_named_by_its_identifier_as_well(lake, capsys):
    out = run(capsys, lake, "--table", "raw.vendors", "--engine", "stdlib", "sweets")[1]
    assert out.splitlines()[0] == '1 of 5 rows of raw.vendors match "sweets" (stdlib)' and cells(out)[0][2] == "V2"


def test_the_limit_shows_fewer_rows_and_says_how_many_matched(lake, capsys):
    out = run(capsys, lake, "--table", "vendors", "--engine", "stdlib", "--limit", "1", "vegetarian")[1]
    assert out.splitlines()[0] == ('2 of 5 rows of raw.vendors match "vegetarian" (stdlib), and the best 1 are shown. '
                                   '--limit shows more')
    assert len(cells(out)) == 1 and out.splitlines()[-1] == "(1 row)"
    whole = run(capsys, lake, "--table", "vendors", "--engine", "stdlib", "--limit", "2", "vegetarian")[1]
    assert "are shown" not in whole and len(cells(whole)) == 2


def test_the_default_limit_is_ten_rows_where_it_is_five_tables(lake, capsys):
    add_listings(lake, "raw.stalls", {"id": [f"r{number:02d}" for number in range(15)], "label": ["melon stall"] * 15})
    out = run(capsys, lake, "--table", "stalls", "--engine", "stdlib", "melon")[1]
    assert out.splitlines()[0].endswith("(stdlib), and the best 10 are shown. --limit shows more")
    assert len(cells(out)) == 10
    assert len(cells(run(capsys, lake, "--table", "stalls", "--engine", "stdlib", "--limit", "15", "melon")[1])) == 15


def test_a_search_with_no_match_says_so_in_a_sentence_and_is_not_an_error(lake, capsys):
    status, out, err = run(capsys, lake, "--table", "vendors", "--engine", "stdlib", "zebra")
    assert status == 0 and quiet(err)
    assert out == ('No row of raw.vendors matches "zebra". 5 rows were searched, in the columns name, city, about. Try '
                   'other words that a row would use, or search other columns with --column.\n')


def test_one_row_that_was_searched_is_said_in_the_singular(lake, capsys):
    add_listings(lake, "raw.solo", {"id": ["a"], "label": ["melon stall"]})
    out = run(capsys, lake, "--table", "solo", "--engine", "stdlib", "zebra")[1]
    assert out.startswith('No row of raw.solo matches "zebra". 1 row was searched, in the columns label.')


def test_a_column_that_is_called_rank_or_score_is_shown_with_a_note_that_it_is_the_column(lake, capsys):
    add_listings(lake, "raw.ranked", {"id": ["a"], "rank": ["first class"], "score": ["melon"]})
    out = run(capsys, lake, "--table", "ranked", "--engine", "stdlib", "melon")[1]
    header = re.split(r"\s{2,}", out.splitlines()[1].strip())
    assert header == ["rank", "score", "id", "rank (column)", "score (column)"]
    assert cells(out)[0] == ["1", cells(out)[0][1], "a", "first class", "melon"]


def test_a_value_that_is_null_shows_as_null(lake, capsys):
    add_listings(lake, "raw.holes", {"id": ["a", "b"], "label": ["melon stall", "melon"], "note": [None, "cart"]})
    out = run(capsys, lake, "--table", "holes", "--engine", "stdlib", "melon")[1]
    assert {row[3]: row[4] for row in cells(out)} == {"melon stall": "NULL", "melon": "cart"}


# ---------------------------------------------------------------------- the options


def test_the_columns_to_search_are_named_with_column_and_only_they_are_shown(lake, capsys):
    out = run(capsys, lake, "--table", "vendors", "--engine", "stdlib", "--column", "city", "pune")[1]
    assert out.splitlines()[1].split() == ["rank", "score", "vendor_id", "city"]
    assert [row[2:] for row in cells(out)] == [["V1", "Pune"], ["V3", "Pune"]]
    both = run(capsys, lake, "--table", "vendors", "--engine", "stdlib", "--column", "city", "--column", "name", "pune")
    assert both[1].splitlines()[1].split() == ["rank", "score", "vendor_id", "city", "name"]


def test_the_id_column_is_named_with_id_column_and_is_not_shown_twice_when_it_is_searched_too(lake, capsys):
    out = run(capsys, lake, "--table", "vendors", "--engine", "stdlib", "--column", "name", "--id-column", "name",
              "sharma")[1]
    assert out.splitlines()[1].split() == ["rank", "score", "name"] and cells(out)[0][2] == "Sharma Sweets"
    other = run(capsys, lake, "--table", "vendors", "--engine", "stdlib", "--id-column", "city", "sharma")[1]
    assert other.splitlines()[1].split() == ["rank", "score", "city", "name", "about"]
    assert cells(other)[0][2] == "Delhi"  # the city names the row now


def test_a_column_that_is_not_there_is_an_error_that_lists_the_columns(lake, capsys):
    status, out, err = run(capsys, lake, "--table", "vendors", "--column", "town", "pune")
    assert (status, out) == (1, "")
    assert error_line(err) == ("ldp: error: raw.vendors has no column 'town' to use as a text column. "
                               "Its columns are vendor_id, name, city, about, rating, since")


def test_the_json_is_the_result_of_the_api_with_every_column_of_every_row_whole(lake, capsys):
    status, out, err = run(capsys, lake, "--table", "vendors", "--engine", "stdlib", "--json", FAMILY_DINNER)
    assert status == 0 and quiet(err)
    data = json.loads(out)
    want = expected(lake).as_dict()
    assert data == want
    assert list(data) == [
        "query", "table", "columns", "id_column", "engine", "snapshot_id", "searched", "matches", "rows"]
    assert data["rows"][0]["row"]["about"] == VENDORS["about"][0]  # whole, where the table of text is cut
    assert out.splitlines()[:2] == ["{", f'  "query": "{FAMILY_DINNER}",']


def test_the_json_of_a_search_with_no_match_has_no_rows_and_is_still_json(lake, capsys):
    data = json.loads(run(capsys, lake, "--table", "vendors", "--engine", "stdlib", "--json", "zebra")[1])
    assert data["rows"] == [] and data["matches"] == 0 and data["searched"] == 5


def test_the_layer_and_the_allowlist_decide_which_tables_can_be_named(lake, capsys):
    assert run(capsys, lake, "--table", "vendors", "--engine", "stdlib", "--allow", "raw.*", "sweets")[0] == 0
    status, out, err = run(capsys, lake, "--table", "vendors", "--allow", "gold.*", "sweets")
    assert (status, out) == (1, "") and error_line(err).startswith("ldp: error: no table 'vendors' was found")
    status, _, err = run(capsys, lake, "--table", "vendors", "--layer", "gold", "sweets")
    assert status == 1 and "no table 'vendors' was found" in err


# ---------------------------------------------------------------------- the engines


@pytest.fixture
def without_the_extension(tmp_path, monkeypatch):
    monkeypatch.setattr(fts_module, "SETTINGS", {**fts_module.SETTINGS, "extension_directory": str(tmp_path / "ext")})


def test_the_default_engine_falls_back_to_the_standard_library_and_says_so(lake, capsys, without_the_extension):
    status, out, err = run(capsys, lake, "--table", "vendors", FAMILY_DINNER)
    assert status == 0 and quiet(err) and out.splitlines()[0].endswith("(stdlib)")
    assert run(capsys, lake, "--table", "vendors", "--engine", "auto", FAMILY_DINNER)[1] == out


def test_the_fts_engine_without_the_extension_is_an_error_that_says_how_to_install_it_and_prints_nothing(
        lake, capsys, without_the_extension):
    status, out, err = run(capsys, lake, "--table", "vendors", "--engine", "fts", FAMILY_DINNER)
    assert (status, out) == (1, "")
    line = error_line(err)
    assert line.startswith("ldp: error: the DuckDB fts extension is not installed")
    assert "ldp never downloads one" in line and "INSTALL fts" in line and "engine='stdlib'" in line


@requires_fts_extension
def test_the_fts_engine_ranks_the_same_rows_as_the_standard_library_and_says_which_one_it_was(lake, capsys):
    fts = run(capsys, lake, "--table", "vendors", "--engine", "fts", FAMILY_DINNER)[1]
    stdlib = run(capsys, lake, "--table", "vendors", "--engine", "stdlib", FAMILY_DINNER)[1]
    assert fts.splitlines()[0].endswith("(fts)") and stdlib.splitlines()[0].endswith("(stdlib)")
    assert fts.splitlines()[1:] == stdlib.splitlines()[1:]  # the same rows, the same scores to two decimals
    auto = run(capsys, lake, "--table", "vendors", FAMILY_DINNER)[1]
    assert auto == fts


def test_an_engine_that_does_not_exist_is_a_usage_error(lake, capsys):
    assert main(["search", "--config", str(lake / "configs"), "--table", "vendors", "--engine", "sqlite", "x"]) == 1
    assert "usage: ldp search" in capsys.readouterr().err


# ---------------------------------------------------------------------- failures


@pytest.mark.parametrize("options, message", [
    (["--column", "name"], "--column searches the rows of a table, so it needs --table"),
    (["--id-column", "name"], "--id-column searches the rows of a table, so it needs --table"),
    (["--engine", "stdlib"], "--engine searches the rows of a table, so it needs --table"),
    (["--column", "name", "--engine", "stdlib"],
     "--column and --engine search the rows of a table, so they need --table"),
    (["--column", "name", "--id-column", "vendor_id", "--engine", "stdlib"],
     "--column, --id-column and --engine search the rows of a table, so they need --table"),
])
def test_an_option_of_the_rows_without_table_is_an_error_that_says_so(lake, capsys, options, message):
    status, out, err = run(capsys, lake, *options, "sweets")
    assert (status, out) == (1, "") and error_line(err) == f"ldp: error: {message}"


def test_a_table_that_is_not_there_is_an_error_that_lists_the_tables(lake, capsys):
    status, out, err = run(capsys, lake, "--table", "nothing", "sweets")
    assert (status, out) == (1, "")
    assert error_line(err) == "ldp: error: no table 'nothing' was found. The tables are raw.vendors"


def test_an_empty_table_name_is_a_table_that_is_not_there_and_not_a_search_of_the_tables(lake, capsys):
    status, out, err = run(capsys, lake, "--table", "", "sweets")
    assert (status, out) == (1, "")
    assert error_line(err) == "ldp: error: no table '' was found. The tables are raw.vendors"


def test_a_name_that_two_tables_have_is_an_error_that_asks_for_the_identifier(lake, capsys):
    add_listings(lake, "ref.vendors", {"vendor_id": ["R1"], "name": ["Reference Sweets"]})
    status, out, err = run(capsys, lake, "--table", "vendors", "sweets")
    assert (status, out) == (1, "")
    assert error_line(err) == ("ldp: error: 'vendors' is the name of 2 tables, raw.vendors, ref.vendors. "
                               "Give the whole identifier, such as raw.vendors")


def test_a_table_that_does_not_exist_yet_is_an_error_with_the_reason(lake, capsys):
    from tests.search_lake import missing_config

    missing_config(lake / "configs")
    status, out, err = run(capsys, lake, "--table", "not_built", "sweets")
    assert (status, out) == (1, "") and error_line(err).startswith("ldp: error: gold.not_built cannot be searched: ")


def test_words_that_are_all_stop_words_are_an_error_that_says_what_to_give(lake, capsys):
    status, out, err = run(capsys, lake, "--table", "vendors", "the for")
    assert (status, out) == (1, "")
    assert error_line(err).startswith(
        "ldp: error: the query has no word to search for. Give some words that a row would use")


def test_a_search_of_rows_with_no_config_and_no_catalog_is_an_error(capsys):
    assert main(["search", "--table", "vendors", "sweets"]) == 1
    assert error_line(capsys.readouterr().err) == "ldp: error: ldp search needs at least one --config or --catalog"


@pytest.mark.parametrize("argv", [
    ["--table", "vendors", "--limit", "0", "x"], ["--table", "vendors", "--limit", "x", "x"],
    ["--table"], ["--table", "vendors", "--column"], ["--id-column"]])
def test_a_usage_mistake_exits_with_one(lake, argv, capsys):
    assert main(["search", "--config", str(lake / "configs"), *argv]) == 1
    assert "usage: ldp search" in capsys.readouterr().err


def test_the_catalogs_are_closed_after_a_search_of_rows_and_after_one_that_fails(lake, capsys, monkeypatch):
    closed = []
    original = Discovery.close

    def spy(self):
        closed.append(self)
        original(self)

    monkeypatch.setattr(Discovery, "close", spy)
    run(capsys, lake, "--table", "vendors", "--engine", "stdlib", "sweets")
    assert len(closed) == 1
    assert run(capsys, lake, "--table", "vendors", "the for")[0] == 1
    assert len(closed) == 2
    assert run(capsys, lake, "--table", "nothing", "sweets")[0] == 1
    assert len(closed) == 3


# ---------------------------------------------------------------------- what it promises


def test_the_command_documents_the_options_of_the_rows_in_the_help(capsys):
    assert main(["search", "--help"]) == 0
    help_text = " ".join(capsys.readouterr().out.split())  # argparse breaks lines where it likes
    for word in ("--table", "--column", "--id-column", "--engine", "never downloads", "stdlib", "10 rows"):
        assert word in help_text
    assert "search" in build_parser().format_help()


def test_a_search_of_rows_needs_no_network_and_no_api_key(lake, capsys, monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("a search must not touch the network")

    for name in ("connect", "connect_ex", "sendto"):
        monkeypatch.setattr(socket.socket, name, refuse)
    for name in ("create_connection", "getaddrinfo"):
        monkeypatch.setattr(socket, name, refuse)
    for key in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY"):
        monkeypatch.delenv(key, raising=False)
    status, out, err = run(capsys, lake, "--table", "vendors", "--engine", "stdlib", FAMILY_DINNER)
    assert status == 0 and quiet(err) and cells(out)[0][2] == "V1"


def test_a_search_of_rows_reads_the_table_and_writes_nothing(lake, capsys):
    def files() -> list[tuple[str, int]]:
        return sorted((str(path.relative_to(lake)), path.stat().st_size) for path in lake.rglob("*") if path.is_file())

    before = files()
    run(capsys, lake, "--table", "vendors", "--engine", "stdlib", FAMILY_DINNER)
    run(capsys, lake, "--table", "vendors", "--engine", "stdlib", "--json", "sweets")
    assert files() == before


def test_the_search_of_tables_is_what_it_was_when_no_table_is_named(lake, capsys):
    status, out, err = run(capsys, lake, "vendors")
    assert status == 0 and quiet(err) and out.startswith('1 of 1 tables match "vendors"')
