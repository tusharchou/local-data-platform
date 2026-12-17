"""The search of rows in ``README.md``, ``docs/api.md`` and ``docs/agents.md`` is what a real run prints.

The four small raw tables of the restaurant example are loaded from CSV, with no dbt and no network, the README is
searched as it says, and what the page shows is compared with what comes back, so that a page cannot drift from the
code. A change to a description of the generator changes the ranking of this example, and it fails here until the page
shows the new one.
"""

import ast
import shlex
from pathlib import Path

import pytest

pytest.importorskip("duckdb")

import local_data_platform.search as search_package  # noqa: E402
from local_data_platform.cli import main  # noqa: E402
from local_data_platform.search import clear_cache, search  # noqa: E402
from local_data_platform.search.cli import CELL_WIDTH  # noqa: E402
from local_data_platform.search.fts import INSTALL_HINT  # noqa: E402
from local_data_platform.search.records import CACHE_SIZE, DEFAULT_ROW_LIMIT, MAX_ROWS  # noqa: E402
from tests.support import restaurant_raw_tables  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[1]
README = REPO_ROOT / "README.md"
API = REPO_ROOT / "docs" / "api.md"
AGENTS = REPO_ROOT / "docs" / "agents.md"
HEADING = "### Search the rows of a table"


@pytest.fixture(scope="module")
def config(tmp_path_factory) -> Path:
    return restaurant_raw_tables(tmp_path_factory.mktemp("search_records_guides"))


@pytest.fixture(autouse=True)
def fresh_cache():
    clear_cache()
    yield
    clear_cache()


def block(page: Path, heading: str, language: str) -> str:
    """The first fenced block of ``language`` that follows ``heading`` in a page, without its fences."""
    after = page.read_text().split(heading, 1)[1]
    return after.split(f"```{language}\n", 1)[1].split("\n```", 1)[0]


# ---------------------------------------------------------------------- the README


def test_the_command_of_the_readme_prints_the_output_that_the_readme_shows(config, capsys):
    command = shlex.split(block(README, HEADING, "bash"))
    assert command[:3] == ["ldp", "search", "--table"] and "--config" in command
    # The page names the config folder that make demo-warehouse builds, and the test searches the same four tables.
    command[command.index("--config") + 1] = str(config)
    assert main(command[1:]) == 0
    printed = capsys.readouterr()
    # stderr is not compared whole: DuckDB without its iceberg extension may log a warning there.
    assert "ldp: error:" not in printed.err and "Traceback" not in printed.err
    shown = block(README, HEADING, "text").splitlines()
    got = printed.out.rstrip("\n").splitlines()
    # The page shows the machine that has no fts extension. On one that has it the engine named on the first line is fts
    # and every other line is the same.
    assert got[0].replace("(fts)", "(stdlib)") == shown[0]
    assert got[1:] == shown[1:]
    assert shown[0].endswith("(stdlib)")


def test_the_python_of_the_readme_gives_the_values_that_its_comments_say(config):
    code = block(README, HEADING, "python")
    assert 'config="ldp_demo/restaurant/config"' in code
    code = code.replace('config="ldp_demo/restaurant/config"', f"config={str(config)!r}")
    expressions = [line for line in code.splitlines() if "  # " in line]
    namespace: dict = {}
    exec("\n".join(line for line in code.splitlines() if "  # " not in line), namespace)
    assert len(expressions) == 3
    for line in expressions:
        expression, comment = line.split("  # ", 1)
        assert eval(expression, namespace) == ast.literal_eval(comment.split(",")[0]), line


def test_the_readme_lists_the_command_and_links_the_section_and_the_other_pages_link_to_it():
    text = README.read_text()
    row = ("| `ldp search WORDS --table NAME --config PATH [--catalog SPEC] [--column COLUMN] [--id-column COLUMN] "
           "[--engine ENGINE] [--limit N] [--json]` |")
    assert row in text and "(#search-the-rows-of-a-table)" in text and f"\n{HEADING}\n" in text
    assert "#search-the-rows-of-a-table" in AGENTS.read_text()
    assert "`search.search(query, table=..., config=...)`" in text


def test_the_figures_of_the_readme_are_the_constants_of_the_code():
    text = " ".join(README.read_text().split(HEADING, 1)[1].split("### Define metrics", 1)[0].split())
    assert f"the {CACHE_SIZE} indexes used last are kept" in text and CACHE_SIZE == 8
    assert f"more than {MAX_ROWS:,} rows is refused" in text and MAX_ROWS == 100_000
    assert f"prints more or fewer than {DEFAULT_ROW_LIMIT} rows" in text and DEFAULT_ROW_LIMIT == 10
    assert f"cuts a cell at {CELL_WIDTH} characters" in text and CELL_WIDTH == 40
    assert INSTALL_HINT in text


def test_what_the_readme_says_the_search_cannot_do_is_what_it_cannot_do(config):
    nothing = search("calm", table="restaurants", config=config, engine="stdlib")
    assert nothing.rows == () and "quiet cafe" in dict(
        (hit.row["name"], hit.row["description"]) for hit in search("brew", table="restaurants", config=config,
                                                                    engine="stdlib").rows)["Brew & Bun"]
    dinner = search("peaceful dinner", table="restaurants", config=config, engine="stdlib")
    assert sorted(hit.row["name"] for hit in dinner.rows) == ["Kolkata Kitchen", "Spice Route"]


def test_the_readme_says_there_is_no_tool_for_it_and_there_is_none(tmp_path):
    from local_data_platform.mcp_server import LakeTools

    text = README.read_text().split(HEADING, 1)[1].split("### Define metrics", 1)[0]
    assert "There is no tool for this in" in text
    with LakeTools.from_sources([], audit_path=tmp_path / "audit.jsonl", iceberg_audit=False) as tools:
        names = [spec.name for spec in tools.tool_specs()]
    assert "search_catalog" in names and not any("record" in name or name == "search_rows" for name in names)
    assert len(names) == 10


# ---------------------------------------------------------------------- the api page


def test_the_api_page_lists_the_names_of_the_search_of_rows_and_every_one_is_exported():
    text = API.read_text()
    for name in ("search", "search_records", "SearchResult", "RecordHit", "clear_cache", "FieldIndex"):
        assert f"        - {name}\n" in text, name
        assert hasattr(search_package, name) and name in search_package.__all__, name
    assert INSTALL_HINT in text and f"{MAX_ROWS:,} by default" in text
    assert f"The {CACHE_SIZE} indexes used last are kept in memory" in " ".join(text.split())
