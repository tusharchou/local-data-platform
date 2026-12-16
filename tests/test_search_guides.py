"""The search examples of ``README.md`` and ``docs/agents.md`` are what a real run prints.

The insights layer of the restaurant example builds six gold tables that carry a contract, with no dbt and no network.
The tests build it once, search it as the pages say, and compare what a page shows with what comes back, so a page
cannot drift from the code. A change to the description of an insight template changes the ranking of this example, and
it fails here until the pages show the new one.
"""

import json
import shlex
from pathlib import Path

import pytest

pytest.importorskip("duckdb")

from local_data_platform.cli import main  # noqa: E402
from local_data_platform.mcp_server import LakeTools  # noqa: E402
from local_data_platform.search.catalog import DEFAULT_LIMIT, MAX_LIMIT  # noqa: E402
from tests.support import load_example_module  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[1]
README = REPO_ROOT / "README.md"
AGENTS = REPO_ROOT / "docs" / "agents.md"
EXAMPLE = REPO_ROOT / "examples" / "restaurant"
GOLD_TABLES = ["gold.app_funnel", "gold.app_sessions", "gold.churn_rate", "gold.churn_training",
               "gold.cohort_retention", "gold.message_replies"]
MISSED_QUESTION = "customers who stopped ordering"


@pytest.fixture(scope="module")
def insights(tmp_path_factory) -> Path:
    """The folder of the insight configs of the restaurant example, after its insights layer has run."""
    run = load_example_module("restaurant_run_search_guides", EXAMPLE / "run.py")
    work = tmp_path_factory.mktemp("search_guides") / "restaurant"
    run.run_restaurant(work, layer="insights", quiet=True)
    return work / "insights"


def block(page: Path, heading: str, language: str) -> str:
    """The first fenced block of ``language`` that follows ``heading`` in a page, without its fences."""
    after = page.read_text().split(heading, 1)[1]
    return after.split(f"```{language}\n", 1)[1].split("\n```", 1)[0]


def searched(insights: Path, capsys, *words: str) -> dict:
    assert main(["search", "--config", str(insights), "--json", *words]) == 0
    return json.loads(capsys.readouterr().out)


# ---------------------------------------------------------------------- the README


def test_the_command_of_the_readme_prints_the_output_that_the_readme_shows(insights, capsys):
    command = shlex.split(block(README, "### Find a table", "bash"))
    assert command[:2] == ["ldp", "search"] and command[2] == "--config"
    command[3] = str(insights)  # the folder that the page names is the folder that make demo-insights builds
    assert main(command[1:]) == 0
    printed = capsys.readouterr()
    assert printed.err == ""
    assert printed.out.rstrip("\n") == block(README, "### Find a table", "text")


def test_the_readme_lists_the_command_and_the_tool_and_links_the_section():
    text = README.read_text()
    row = "| `ldp search WORDS --config PATH [--catalog SPEC] [--allow TABLES] [--layer LAYER] [--limit N] [--json]` |"
    assert row in text
    assert "(#find-a-table)" in text and "\n### Find a table\n" in text
    assert "| `search_catalog(query, limit)` |" in text
    assert "(docs/agents.md#finding-a-table)" in text and "\n### Finding a table\n" in AGENTS.read_text()


# ---------------------------------------------------------------------- the agents guide


def test_the_json_of_the_agents_guide_is_what_the_tool_returns(insights, tmp_path):
    shown = json.loads(block(AGENTS, "### Finding a table", "json"))
    with LakeTools.from_sources([insights], audit_path=tmp_path / "audit.jsonl", iceberg_audit=False) as tools:
        real = tools.call("search_catalog", {"query": shown["query"], "limit": len(shown["results"])}).data
    assert real == shown
    assert shown["query"] == "churn each month" and len(shown["results"]) == 1 and shown["matches"] == 4


def test_every_tool_is_in_the_tool_table_of_the_agents_guide_and_of_the_readme(insights, tmp_path):
    guide, readme = AGENTS.read_text(), README.read_text()
    with LakeTools.from_sources([insights], audit_path=tmp_path / "audit.jsonl", iceberg_audit=False) as tools:
        names = [spec.name for spec in tools.tool_specs()]
    assert len(names) == 10
    for name in names:
        assert f"| `{name}` |" in guide, name
        assert f"| `{name}(" in readme, name


def test_the_tool_table_of_the_agents_guide_names_the_arguments_and_the_limits_of_the_tool(insights, tmp_path):
    with LakeTools.from_sources([insights], audit_path=tmp_path / "audit.jsonl", iceberg_audit=False) as tools:
        schema = next(spec for spec in tools.tool_specs() if spec.name == "search_catalog").input_schema
    (row,) = [line for line in AGENTS.read_text().splitlines() if line.startswith("| `search_catalog` |")]
    arguments = row.split("|")[2]
    assert schema["required"] == ["query"] and sorted(schema["properties"]) == ["limit", "query"]
    assert "`query`" in arguments and "`limit`" in arguments
    assert f"default {DEFAULT_LIMIT}" in arguments and f"at most {MAX_LIMIT}" in arguments
    assert schema["properties"]["limit"]["maximum"] == MAX_LIMIT and (DEFAULT_LIMIT, MAX_LIMIT) == (5, 50)


# ---------------------------------------------------------------------- what the two pages say about the limit


def test_the_question_that_the_pages_say_the_search_misses_is_missed_for_the_reasons_that_they_give(insights, capsys):
    data = searched(insights, capsys, MISSED_QUESTION)
    ranked = {hit["table"]: hit for hit in data["results"]}
    first, churn = data["results"][0], ranked["gold.churn_rate"]
    # The funnel is first by the word order in its description and the word customer in its owner, and the table that
    # the question is about has the word customer in its owner and nothing else.
    assert first["table"] == "gold.app_funnel" and first["matched"] == {"description": ["order"], "owner": ["customer"]}
    assert churn["rank"] == 2 and churn["matched"] == {"owner": ["customer"]} and churn["columns"] == []
    assert "in that order" in first["description"]
    assert churn["score"] < first["score"] / 10
    shown = (f"{first['score']:.2f}", f"{churn['score']:.2f}")
    assert shown == ("2.78", "0.09")
    for page in (README, AGENTS):
        text = page.read_text()
        assert MISSED_QUESTION in text and "`gold.app_funnel`" in text and "`gold.churn_rate`" in text
        assert all(number in text for number in shown) and "in that order" in text


def test_the_same_tables_are_found_by_the_words_of_their_own_contract(insights, capsys):
    assert [hit["table"] for hit in searched(insights, capsys, "churn each month")["results"]][0] == "gold.churn_rate"
    assert searched(insights, capsys, "reply rate")["results"][0]["table"] == "gold.message_replies"
    assert searched(insights, capsys, "funnel steps")["results"][0]["table"] == "gold.app_funnel"
    assert searched(insights, capsys, "retention")["results"][0]["table"] == "gold.cohort_retention"
    found = searched(insights, capsys, "month")
    assert found["searched"] == len(GOLD_TABLES) and {hit["table"] for hit in found["results"]} <= set(GOLD_TABLES)
