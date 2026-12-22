"""``ldp search``: what it prints, what its options do and how it fails.

The command runs on the small lake of ``tests/search_lake.py``, which has real Iceberg tables with their contracts.
"""

import json
import os
import re
import socket
import subprocess
import sys
from pathlib import Path

import pytest

from local_data_platform.cli import build_parser, main
from local_data_platform.contracts import layer_rank
from local_data_platform.mcp_server.discovery import Discovery, discover_tables
from local_data_platform.search import search_tables
from local_data_platform.search.catalog import CatalogSearch, Column, TableHit
from local_data_platform.search.cli import COLUMNS_WIDTH, DESCRIPTION_WIDTH, render
from tests.search_lake import DOCS, TABLES, add_system_table, build_lake, missing_config


@pytest.fixture(scope="module")
def lake(tmp_path_factory) -> Path:
    return build_lake(tmp_path_factory.mktemp("search_cli"))


@pytest.fixture(scope="module")
def system_lake(tmp_path_factory) -> Path:
    """The lake with one more table, ``_ldp.runs``, which the allowlist keeps out unless it names the namespace."""
    configs = build_lake(tmp_path_factory.mktemp("search_system"))
    add_system_table(configs)
    return configs


def run(capsys, *argv: str) -> tuple[int, str, str]:
    status = main(["search", *argv])
    printed = capsys.readouterr()
    return status, printed.out, printed.err


def rows(out: str) -> list[list[str]]:
    """The cells of the data rows of the table that the command prints."""
    lines = out.splitlines()
    start = next(index for index, line in enumerate(lines) if line.startswith("----")) + 1
    return [re.split(r"\s{2,}", line.strip()) for line in lines[start:] if line and not line.startswith("(")]


# ---------------------------------------------------------------------- what it prints


def test_the_demo_query_prints_the_churn_table_first_with_what_matched(lake, capsys):
    status, out, err = run(capsys, "--config", str(lake), "monthly customer churn")
    assert status == 0 and err == ""
    lines = out.splitlines()
    assert lines[0] == '4 of 6 tables match "monthly customer churn"'
    assert lines[1].split() == ["rank", "table", "score", "layer", "columns", "that", "match", "description"]
    first = rows(out)[0]
    assert first[0] == "1" and first[1] == "gold.churn_by_month" and first[3] == "gold"
    assert re.fullmatch(r"\d+\.\d\d", first[2])
    assert first[4] == "month, customers_at_start, churned, c..."  # the columns that match, cut at 40 characters
    description = DOCS["gold.churn_by_month"]["description"]
    assert first[5] == description[:47] + "..." and len(first[5]) == 50  # the description, cut at 50 characters
    assert lines[-1] == "(4 rows)"


def test_the_other_tables_that_match_are_listed_after_it_with_a_dash_for_what_they_do_not_say(lake, capsys):
    out = run(capsys, "--config", str(lake), "monthly customer churn")[1]
    by_table = {cells[1]: cells for cells in rows(out)}
    assert sorted(by_table) == ["gold.churn_by_month", "raw.customers", "raw.orders", "silver.fct_orders"]
    assert by_table["raw.customers"][3:] == ["-", "customer_id", "-"]  # no layer, one column, no description
    assert by_table["silver.fct_orders"][3] == "silver"
    # The layer comes first, so the scores are not in order, but they are in each layer.
    order = [(layer_rank(None if cells[3] == "-" else cells[3]), -float(cells[2]), cells[1]) for cells in rows(out)]
    assert order == sorted(order)
    assert [cells[3] for cells in rows(out)] == ["gold", "silver", "-", "-"]


def test_the_words_may_be_given_without_quotes(lake, capsys):
    quoted = run(capsys, "--config", str(lake), "monthly customer churn")
    bare = run(capsys, "--config", str(lake), "monthly", "customer", "churn")
    assert bare == quoted


def test_a_question_works_too(lake, capsys):
    out = run(capsys, "--config", str(lake), "Which customers stopped ordering last month?")[1]
    assert rows(out)[0][1] == "gold.churn_by_month"


def test_the_limit_shows_fewer_tables_and_says_how_many_matched(lake, capsys):
    out = run(capsys, "--config", str(lake), "--limit", "1", "monthly customer churn")[1]
    assert out.splitlines()[0] == ('4 of 6 tables match "monthly customer churn", and the best 1 are shown. '
                                   '--limit shows more')
    assert [cells[1] for cells in rows(out)] == ["gold.churn_by_month"]
    assert out.splitlines()[-1] == "(1 row)"


def test_the_default_limit_is_five(lake, capsys):
    out = run(capsys, "--config", str(lake), "customer order employee")[1]  # all six tables have one of the words
    assert out.splitlines()[0] == ('6 of 6 tables match "customer order employee", and the best 5 are shown. '
                                   '--limit shows more')
    assert len(rows(out)) == 5
    assert "are shown" not in run(capsys, "--config", str(lake), "--limit", "6", "customer order employee")[1]


def test_a_search_that_has_fewer_matches_than_the_limit_has_no_line_about_the_rest(lake, capsys):
    out = run(capsys, "--config", str(lake), "monthly customer churn")[1]  # four tables match
    assert len(rows(out)) == 4 and "are shown" not in out


def test_the_layer_keeps_the_search_to_one_layer(lake, capsys):
    out = run(capsys, "--config", str(lake), "--layer", "gold", "customer orders")[1]
    assert out.splitlines()[0] == '2 of 2 tables match "customer orders"'
    assert sorted(cells[1] for cells in rows(out)) == ["gold.churn_by_month", "gold.daily_sales"]


def test_the_allowlist_keeps_a_table_out_of_the_search(lake, capsys):
    allowed = run(capsys, "--config", str(lake), "--allow", "gold.*", "salary employee")
    assert allowed[0] == 0 and allowed[1].startswith('No table matches "salary employee". 2 tables were searched.')
    everything = run(capsys, "--config", str(lake), "salary employee")[1]
    assert rows(everything)[0][1] == "secret.salaries"


def test_a_table_of_the_ldp_namespace_is_searched_only_when_the_allowlist_names_the_namespace(system_lake, capsys):
    nothing = 'No table matches "pipeline status". 6 tables were searched.'
    assert run(capsys, "--config", str(system_lake), "pipeline status")[1].startswith(nothing)
    assert run(capsys, "--config", str(system_lake), "--allow", "*", "pipeline status")[1].startswith(nothing)
    bare = run(capsys, "--config", str(system_lake), "--allow", "runs", "pipeline status")  # the bare name is no key
    assert bare[0] == 1 and bare[1] == "" and "no tables to search" in bare[2]
    only = run(capsys, "--config", str(system_lake), "--allow", "_ldp.*", "pipeline status")[1]
    assert only.splitlines()[0] == '1 of 1 tables match "pipeline status"' and rows(only)[0][1] == "_ldp.runs"
    both = run(capsys, "--config", str(system_lake), "--allow", "*,_ldp.runs", "pipeline status")[1]
    assert both.splitlines()[0] == '1 of 7 tables match "pipeline status"' and rows(both)[0][1] == "_ldp.runs"


def test_a_search_needs_no_network_and_no_api_key(lake, capsys, monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("a search must not touch the network")

    for name in ("connect", "connect_ex", "sendto"):
        monkeypatch.setattr(socket.socket, name, refuse)
    for name in ("create_connection", "getaddrinfo"):
        monkeypatch.setattr(socket, name, refuse)
    for key in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY"):
        monkeypatch.delenv(key, raising=False)
    status, out, err = run(capsys, "--config", str(lake), "monthly customer churn")
    assert status == 0 and err == "" and rows(out)[0][1] == "gold.churn_by_month"


def test_a_catalog_spec_is_searched_too(lake, tmp_path, capsys):
    spec = tmp_path / "catalog.json"
    spec.write_text(json.dumps({"catalog": {"identifier": "gold", "warehouse_path": str(lake.parent / "warehouse")}}))
    out = run(capsys, "--catalog", str(spec), "monthly customer churn")[1]
    assert rows(out)[0][1] == "gold.churn_by_month"


def test_no_table_that_matches_is_said_in_a_sentence_and_is_not_an_error(lake, capsys):
    status, out, err = run(capsys, "--config", str(lake), "zebra")
    assert status == 0 and err == ""
    assert out == ('No table matches "zebra". 6 tables were searched. Try other words, such as the name of a column, '
                   'or what the table is about.\n')


def test_a_table_that_matches_by_its_description_only_has_a_dash_for_the_columns(lake, capsys):
    out = run(capsys, "--config", str(lake), "stops")[1]  # only the description of the churn table says stops
    first = rows(out)[0]
    assert first[1] == "gold.churn_by_month" and first[4] == "-" and first[5].startswith("Customer churn for each")


def hit(rank, table, description=None, columns=()):
    return TableHit(rank=rank, table=table, score=1.0, layer=None, owner=None, grain=None, description=description,
                    columns=tuple(Column(name, "string") for name in columns))


def test_a_column_or_a_description_as_wide_as_its_column_is_shown_whole_and_one_more_character_is_cut():
    assert (COLUMNS_WIDTH, DESCRIPTION_WIDTH) == (40, 50)
    exact_names = ["a" * 18, "b" * 20]  # 18 + 2 + 20 = 40 characters when joined with a comma and a space
    longer_names = ["a" * 18, "b" * 21]  # 41
    hits = (hit(1, "x.exact", "d" * 50, exact_names), hit(2, "x.longer", "d" * 51, longer_names))
    result = CatalogSearch("q", ("q",), 2, 2, hits)
    by_table = {cells[1]: cells for cells in rows(render(result))}
    assert by_table["x.exact"][4:] == [", ".join(exact_names), "d" * 50]
    assert by_table["x.longer"][4:] == ["a" * 18 + ", " + "b" * 17 + "...", "d" * 47 + "..."]


def test_a_description_with_line_breaks_and_runs_of_spaces_is_shown_on_one_line_with_single_spaces():
    result = CatalogSearch("q", ("q",), 1, 1, (hit(1, "x.multi", "one\n  two\t\tthree   four"),))
    out = render(result)
    assert len(out.splitlines()) == 5  # the count, the header, the rule, the row and the row count
    assert rows(out) == [["1", "x.multi", "1.00", "-", "-", "one two three four"]]


def test_one_table_that_was_searched_is_said_in_the_singular(lake, capsys):
    out = run(capsys, "--config", str(lake), "--allow", "raw.orders", "zebra")[1]
    assert out.startswith('No table matches "zebra". 1 table was searched.')


# ---------------------------------------------------------------------- json


def test_json_is_the_answer_of_the_tool_and_the_tables_that_could_not_be_read(lake, capsys):
    status, out, err = run(capsys, "--config", str(lake), "--json", "--limit", "2", "monthly customer churn")
    assert status == 0 and err == ""
    data = json.loads(out)
    discovery = discover_tables([lake])
    try:
        expected = search_tables(discovery.tables, "monthly customer churn", 2).as_dict()
    finally:
        discovery.close()
    assert data == {**expected, "unavailable": []}
    assert list(data) == ["query", "terms", "searched", "matches", "results", "unavailable"]
    assert out.splitlines()[:2] == ["{", '  "query": "monthly customer churn",']  # indented, to be read by a person
    assert [hit["table"] for hit in data["results"]][0] == "gold.churn_by_month"


def test_json_of_a_search_with_no_match_has_no_results_and_is_still_json(lake, capsys):
    data = json.loads(run(capsys, "--config", str(lake), "--json", "zebra")[1])
    assert data["results"] == [] and data["matches"] == 0 and data["searched"] == 6 and data["terms"] == ["zebra"]


# ---------------------------------------------------------------------- tables that cannot be searched


def test_a_table_that_does_not_exist_yet_is_a_note_on_stderr_and_the_rest_is_searched(tmp_path, capsys):
    configs = build_lake(tmp_path)
    missing_config(configs)
    status, out, err = run(capsys, "--config", str(configs), "monthly customer churn")
    assert status == 0 and rows(out)[0][1] == "gold.churn_by_month"
    assert err == ("ldp search: note: gold.not_built is not searched: the table does not exist yet; "
                   "run the pipeline first\n")
    data = json.loads(run(capsys, "--config", str(configs), "--json", "churn")[1])
    assert data["unavailable"] == [{"table": "gold.not_built", "source": str(configs / "gold_not_built.json"),
                                    "reason": "the table does not exist yet; run the pipeline first"}]
    assert data["searched"] == len(TABLES)


@pytest.mark.parametrize("narrow", [["--allow", "nothing.*"], ["--layer", "bronze"]])
def test_a_search_that_leaves_no_table_is_an_error_that_says_none_were_found(lake, capsys, narrow):
    status, out, err = run(capsys, "--config", str(lake), *narrow, "churn")
    assert (status, out) == (1, "")
    assert err == "ldp: error: no tables to search (none found)\n"


def test_a_folder_with_no_config_is_an_error_that_says_none_were_found(tmp_path, capsys):
    (tmp_path / "empty").mkdir()
    status, out, err = run(capsys, "--config", str(tmp_path / "empty"), "churn")
    assert (status, out) == (1, "")
    assert err == "ldp: error: no tables to search (none found)\n"


def test_the_catalogs_are_closed_after_a_search_and_after_one_that_fails(lake, capsys, monkeypatch):
    closed = []
    original = Discovery.close

    def spy(self):
        closed.append(self)
        original(self)

    monkeypatch.setattr(Discovery, "close", spy)
    run(capsys, "--config", str(lake), "monthly customer churn")
    assert len(closed) == 1
    run(capsys, "--config", str(lake), "--json", "monthly customer churn")
    assert len(closed) == 2
    assert run(capsys, "--config", str(lake), "the for")[0] == 1  # the words have nothing to search for
    assert len(closed) == 3
    assert run(capsys, "--config", str(lake), "--layer", "bronze", "churn")[0] == 1  # no table to search
    assert len(closed) == 4


def test_a_lake_with_no_table_that_exists_is_an_error_with_the_reasons(tmp_path, capsys):
    configs = tmp_path / "configs"
    configs.mkdir()
    (tmp_path / "warehouse").mkdir()
    missing_config(configs)
    status, out, err = run(capsys, "--config", str(configs), "churn")
    assert status == 1 and out == ""
    assert err.startswith("ldp: error: no tables to search (gold.not_built: ")


# ---------------------------------------------------------------------- failures


def test_a_search_with_no_config_and_no_catalog_is_an_error(capsys):
    status, out, err = run(capsys, "churn")
    assert (status, out) == (1, "")
    assert err == "ldp: error: ldp search needs at least one --config or --catalog\n"


def test_words_that_are_all_stop_words_are_an_error_that_says_what_to_give(lake, capsys):
    status, out, err = run(capsys, "--config", str(lake), "the for")
    assert (status, out) == (1, "")
    assert err.startswith("ldp: error: the query has no word to search for. Give some words that a table would use")


def test_a_config_that_does_not_exist_is_an_error(tmp_path, capsys):
    status, out, err = run(capsys, "--config", str(tmp_path / "nowhere"), "churn")
    assert status == 1 and err.startswith("ldp: error: config path not found: ")


@pytest.mark.parametrize("argv", [["--limit", "0", "churn"], ["--limit", "x", "churn"],
                                  ["--layer", "platinum", "churn"], []])
def test_a_usage_mistake_exits_with_one(lake, argv, capsys):
    assert main(["search", "--config", str(lake), *argv]) == 1
    assert "usage: ldp search" in capsys.readouterr().err


# ---------------------------------------------------------------------- what it promises


def test_the_command_is_registered_and_documented_in_the_help(capsys):
    assert "search" in build_parser().format_help()
    assert main(["search", "--help"]) == 0
    help_text = capsys.readouterr().out
    for word in ("WORDS", "--config", "--catalog", "--allow", "--layer", "--limit", "--json", "no row"):
        assert word in help_text


def test_it_reads_table_metadata_only_and_writes_nothing(lake, capsys):
    def files() -> list[str]:
        return sorted(str(path.relative_to(lake.parent)) for path in lake.parent.rglob("*") if path.is_file())

    before = files()
    run(capsys, "--config", str(lake), "monthly customer churn")
    run(capsys, "--config", str(lake), "--json", "salary")
    assert files() == before


def test_it_reads_no_data_file_so_it_works_when_every_data_file_is_unreadable(tmp_path, capsys):
    configs = build_lake(tmp_path)
    data = sorted(tmp_path.rglob("*.parquet"))
    assert len(data) == len(TABLES)
    for path in data:
        path.chmod(0)
    try:
        if any(os.access(path, os.R_OK) for path in data):
            pytest.skip("a data file is readable whatever its mode, as it is for root")
        status, out, err = run(capsys, "--config", str(configs), "monthly customer churn")
        as_json = json.loads(run(capsys, "--config", str(configs), "--json", "monthly customer churn")[1])
    finally:
        for path in data:
            path.chmod(0o644)
    assert (status, err) == (0, "") and rows(out)[0][1] == "gold.churn_by_month"
    first = as_json["results"][0]  # a table that could not be read would have an error, and no description
    assert first["table"] == "gold.churn_by_month" and as_json["unavailable"] == [] and "error" not in first
    assert first["description"] == DOCS["gold.churn_by_month"]["description"]


def test_it_needs_no_duckdb_and_no_mcp_sdk(lake):
    code = ("import sys; from local_data_platform.cli import main; "
            f"status = main(['search', '--config', {str(lake)!r}, 'churn']); "
            "print('imported', [name for name in ('duckdb', 'mcp', 'anthropic') if name in sys.modules], status)")
    done = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stderr
    assert done.stdout.splitlines()[-1] == "imported [] 0"
