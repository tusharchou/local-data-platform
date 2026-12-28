"""The ask guide, ``docs/ask.md``, is tested: every command and block of it runs, in order, offline, as a replay.

The page runs from the root of a clone of the repo. The test gives it a folder that holds the restaurant example and
the ``examples/ask`` folder, which has the cassettes of the guide and the evaluation set, and nothing else, so a command
that needs a file that the page did not say to create fails here, as it would for a reader. Every ``ldp ask`` and
``ldp ask-eval`` command of the page that runs has ``--replay``, in an environment with no key, a folder of its own for
``HOME`` and a proxy that records every connection, so no model is asked and nothing is sent. The page needs the dbt and
excel extras to build the gold layer, so that test carries the ``dbt`` marker and runs in the dbt CI job. The other
tests read the page and run everywhere.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from local_data_platform.ask.evaluate import PRICES, PRICES_AS_OF
from tests.docs_runner import parse_blocks, run_page

REPO_ROOT = Path(__file__).resolve().parents[1]
GUIDE = REPO_ROOT / "docs" / "ask.md"
EXAMPLES = REPO_ROOT / "examples"
EVAL = EXAMPLES / "ask" / "eval"

# The blocks that the run leaves alone, and why. A skipped block is a block that nothing tests, so a new one is a
# decision, and it is made here.
SKIPPED = {
    "it installs the package, and this run already has it",
    "it asks a model, which needs a key and costs money",
    "it calls the model, and --record replaces the cassettes of the repo",
}


def ask_options() -> set[str]:
    """The long options of ``ldp ask``, as its help lists them, without the two that every command has."""
    done = subprocess.run([sys.executable, "-m", "local_data_platform.cli", "ask", "--help"], capture_output=True,
                          text=True, check=True, env={**os.environ, "COLUMNS": "200"})
    return set(re.findall(r"--[a-z][a-z-]+", done.stdout)) - {"--help", "--verbose"}


def commands(language: str = "bash", *, skipped: bool = False) -> list[str]:
    """The ``ldp`` commands of the page, with a command that goes over several lines joined into one."""
    found = []
    for block in parse_blocks(GUIDE):
        if block.language != language or bool(block.skip) != skipped:
            continue
        for command in block.code.replace("\\\n", " ").splitlines():
            if command.startswith("ldp "):
                found.append(" ".join(command.split()))
    return found


@pytest.mark.dbt
def test_every_block_of_the_guide_runs_offline_as_a_replay_and_leaves_what_it_describes(tmp_path, network_trap):
    pytest.importorskip("openpyxl")
    environment, connections = network_trap
    environment = {name: value for name, value in environment.items() if not name.startswith("ANTHROPIC_")}
    environment["HOME"] = str(tmp_path / "home")
    for folder in ("restaurant", "ask"):
        shutil.copytree(EXAMPLES / folder, tmp_path / "examples" / folder,
                        ignore=shutil.ignore_patterns("data", "target", "logs", "__pycache__", ".ldp"))

    run = run_page(GUIDE, tmp_path, env=environment, timeout=600)

    assert connections == []  # not one request to a proxy, so nothing went out, and no model was asked
    assert {block.skip for block in run.skipped} == SKIPPED
    assert len(run.blocks) >= 12
    work = tmp_path / "ldp_demo"
    transcripts = sorted((work / "ask" / "warehouse" / ".ldp" / "ask").glob("*.json"))
    assert len(transcripts) == 5  # a run of each question, and the two runs that print JSON
    assert {json.loads(path.read_text())["status"] for path in transcripts} == {"answered", "cannot_answer"}
    assert all("rows" not in json.loads(path.read_text()) for path in transcripts)  # a transcript holds no row
    assert (work / "ask" / "warehouse" / ".ldp" / "audit" / "mcp_audit.jsonl").is_file()
    attempts = json.loads((work / "attempts.json").read_text())["attempts"]
    assert [attempt["status"] for attempt in attempts] == ["error", "ok"]
    assert json.loads((work / "no_rows.json").read_text())["no_rows"] is True
    before, after = (work / "snapshots_before.txt").read_text(), (work / "snapshots_after.txt").read_text()
    assert before and before == after  # the refused DELETE left the snapshots of the orders as they were


def test_the_guide_follows_the_learn_chapter_template():
    text = GUIDE.read_text()
    headings = re.findall(r"^## (.+)$", text, flags=re.MULTILINE)
    opening = text.split("\n## ", 1)[0]

    assert text.startswith("# ")
    assert all(label in opening for label in ("**You will learn**", "**It takes**", "**You need**"))
    assert headings[0] == "The story" and headings[-1] == "What to read next"
    parts = [heading.split(".")[0] for heading in headings if heading.startswith("Part ")]
    assert parts == [f"Part {number}" for number in range(1, 8)]
    assert {"Install", "What ask cannot do", "When something goes wrong"} <= set(headings)
    assert headings.index("Install") == 1 and headings.index("What ask cannot do") > headings.index(
        "Part 7. Score the assistant")
    assert text.isascii()


def test_no_command_of_the_guide_that_runs_asks_a_model():
    text = GUIDE.read_text()
    ran = commands()

    assert len(ran) >= 7
    for command in ran:
        if command.startswith(("ldp ask ", "ldp ask-eval ")):
            assert "--replay " in command, command  # a replay needs no key, no network and no package
            assert "--live" not in command and "--record" not in command, command
    asked = [command for command in ran if command.startswith("ldp ask ")]
    assert len(asked) == 5  # the metric, the failed query twice (plain and as JSON), the refusal, and --no-rows
    for name in ("restaurant-churn", "restaurant-orders-by-city", "restaurant-delete-orders"):
        assert f"examples/ask/demo/cassettes/{name}.json" in text
        assert (EXAMPLES / "ask" / "demo" / "cassettes" / f"{name}.json").is_file()
    # the two blocks that do ask are the ones that are skipped, and the page says what they cost or replace
    live = commands(skipped=True)
    assert any(command.startswith("ldp ask ") and "--replay" not in command for command in live)
    assert any("ldp ask-eval" in command and "--live" in command and "--record" in command for command in live)
    assert "costs money" in text


def test_the_guide_covers_what_the_roadmap_promised():
    text = GUIDE.read_text()
    options = ask_options()

    assert {"--config", "--no-rows", "--replay", "--record", "--live", "--json", "--model", "--effort",
            "--max-attempts", "--max-steps", "--context-tokens", "--layers", "--allow"} <= options
    for option in sorted(options):
        assert option in text, f"the guide does not say what {option} does"
    for words in ("pip install -e \".[dbt,excel,llm]\"", "ANTHROPIC_API_KEY", "ant auth login", "what goes to the API",
                  "<warehouse>/.ldp/ask/<run id>.json", "<warehouse>/.ldp/audit/mcp_audit.jsonl", "_ldp.audit",
                  "What a run costs", "The baseline", "manifest.json", "ldp search", "ldp ask-eval", "query_metric",
                  "search_catalog", "make demo-ask", "guard", "max-attempts", "cassette"):
        assert words.lower() in text.lower(), words


def test_the_price_table_of_the_guide_is_the_one_in_the_code():
    text = GUIDE.read_text()
    rows = re.findall(r"^\| `([\w.-]+)` \| ([\d.]+) \| ([\d.]+) \| ([\d.]+) \| ([\d.]+) \|$", text, flags=re.MULTILINE)

    assert {model: tuple(float(price) for price in prices) for model, *prices in rows} == PRICES
    assert f"as read on {PRICES_AS_OF}" in text


def test_the_guide_says_there_is_no_baseline_for_as_long_as_the_manifest_is_scripted():
    text = " ".join(GUIDE.read_text().split())
    scripted = json.loads((EVAL / "cassettes" / "manifest.json").read_text())["origin"] == "scripted"

    # the day a model is recorded the manifest says so, and this fails until the paragraph stops saying that there is
    # no baseline, which is the day that it has to say what the score is
    assert ("There is no such baseline yet." in text) == scripted
    assert ('"origin": "scripted"' in text) == scripted


def test_the_flags_the_guide_gives_defaults_for_are_the_defaults_of_the_command():
    from local_data_platform.ask.context import BYTES_PER_TOKEN, DEFAULT_CONTEXT_TOKENS
    from local_data_platform.ask.loop import DEFAULT_EFFORT, DEFAULT_MAX_ATTEMPTS, DEFAULT_MAX_STEPS, DEFAULT_MODEL
    from local_data_platform.mcp_server.tools import DEFAULT_MAX_ROWS, DEFAULT_TIMEOUT_S

    text = " ".join(GUIDE.read_text().split())

    assert f"`{DEFAULT_MODEL}` by default" in text and f"`{DEFAULT_EFFORT}` by default" in text
    assert f"The most failed queries, {DEFAULT_MAX_ATTEMPTS}, and the most turns, {DEFAULT_MAX_STEPS}." in text
    assert (f"The most tokens of the context pack, {DEFAULT_CONTEXT_TOKENS}, which LDP estimates as the bytes over "
            f"{BYTES_PER_TOKEN}.") in text
    assert (f"The row cap of every result, {DEFAULT_MAX_ROWS}, and the seconds that a query may take, "
            f"{DEFAULT_TIMEOUT_S:g}.") in text
    assert f"`--max-attempts` failed queries, {DEFAULT_MAX_ATTEMPTS} by default" in text
    assert f"`--max-steps` turns of the model, {DEFAULT_MAX_STEPS} by default" in text


def test_the_eval_questions_that_the_guide_counts_are_there():
    text = GUIDE.read_text()
    questions = [json.loads(line) for line in (EVAL / "questions.jsonl").read_text().splitlines()]

    assert f"has {len(questions)} questions" in text
    assert f"{sum(q['dataset'] == 'restaurant' for q in questions)} of them are about this lake" in text


def test_the_page_is_in_the_nav_the_index_the_quickstart_and_the_agents_guide():
    nav = (REPO_ROOT / "mkdocs.yml").read_text().split("nav:", 1)[1].split("\ntheme:", 1)[0]
    guides = nav.split("  - Guides:", 1)[1].split("\n  - Design:", 1)[0].splitlines()
    names = [line.split(":")[-1].strip() for line in guides]
    docs = REPO_ROOT / "docs"

    assert names.count("ask.md") == 1 and names.index("agents.md") < names.index("ask.md")  # the tools come first
    assert names.index("gold.md") < names.index("insights.md")
    assert names[names.index("insights.md") + 1] == "ask.md"  # in the order of the milestones
    assert names[names.index("ask.md") + 1] == "airflow.md"
    assert "(ask.md)" in (docs / "index.md").read_text()
    quickstart = (docs / "quickstart.md").read_text()
    assert "`make demo-ask`" in quickstart and "[ask guide](ask.md)" in quickstart
    assert "(ask.md)" in (docs / "agents.md").read_text()  # the guide of the tools links to the guide of the client


def test_the_readme_has_the_section_the_demo_row_and_the_development_line():
    readme = (REPO_ROOT / "README.md").read_text()
    section = readme.split("\n## Ask your lake\n", 1)[1].split("\n## ", 1)[0]

    assert readme.index("\n## Data science insights\n") < readme.index("\n## Ask your lake\n") < readme.index(
        "\n## MCP server for agents\n")
    assert re.search(r"^\| `make demo-ask` \|", readme, flags=re.MULTILINE)
    assert re.search(r"^make demo-ask +# ", readme, flags=re.MULTILINE)
    assert re.search(r"^```bash\nmake demo-ask ", section, flags=re.MULTILINE)
    assert "(docs/ask.md)" in section and "examples/ask/demo/run.py" in section
    assert "replayed, no model was called" in section and "ASK_MODE=replay" in section
    assert "`make demo-ask` need a clone" in " ".join(readme.split())
    # the section says what is true of the demo, so it names the commands that the demo runs
    for words in ("ldp demo", "ldp_demo/robotics", "gold", "ldp search", "ldp ask", "ldp ask-eval --replay"):
        assert words in section, words


def test_the_target_is_called_demo_ask_wherever_a_page_names_it():
    makefile = (REPO_ROOT / "Makefile").read_text()
    pages = [REPO_ROOT / "README.md", REPO_ROOT / "CHANGELOG.md", GUIDE, REPO_ROOT / "docs" / "quickstart.md",
             REPO_ROOT / "docs" / "index.md"]
    named = {page.name: re.findall(r"\bmake (demo-as\w*)", page.read_text()) for page in pages}

    assert re.search(r"^demo-ask:", makefile, flags=re.MULTILINE)
    phony = re.search(r"^\.PHONY:(?:.*\\\n)*.*$", makefile, flags=re.MULTILINE).group(0)
    assert "demo-ask" in phony.replace("\\\n", " ").split()
    assert {name for found in named.values() for name in found} == {"demo-ask"}, named  # not demo-asks, not demo-asking
    for page, found in named.items():
        assert found, page


def test_the_changelog_lists_the_milestone():
    changelog = (REPO_ROOT / "CHANGELOG.md").read_text()
    # under Unreleased until the release pull request, and under its own version after it
    section_of_milestone = changelog.split("0.1.8 LLM", 1)[1].split("\n## [", 1)[0]

    # the pull requests of the milestone, the last of which could not name itself before it was opened
    for number in range(192, 200):
        assert re.search(rf"#{number}[,)]", section_of_milestone), number
    for words in ("`hint`", "`context`", "`search_catalog`", "BM25", "ldp search --table", "ldp ask QUESTION",
                  "`--no-rows`", "`--record`", "`--replay`", "`llm` extra", "`--layers`", "`--context-tokens`",
                  "ldp ask-eval", "55 of 55", "make demo-ask", "ASK_MODE=replay", "docs/ask.md",
                  "tests/test_docs_ask.py", "saas_architecture.md", "### Added", "### Changed"):
        assert words in section_of_milestone, words
    # #197 fixed an item that was not released, so it is in the entry of #195 and is not listed as a fix
    assert "### Fixed" not in section_of_milestone
    # what 0.1.8 shipped, which stays true after a model is recorded, and a later section says that one was. The
    # sentence of the guide about the baseline has its own test of the manifest, above.
    assert "No model has been scored yet" in section_of_milestone


def test_issue_59_is_shown_as_done_on_the_issues_page():
    issues = (REPO_ROOT / "docs" / "user_issues.md").read_text()
    card = next(card for card in issues.split("\n---\ntags:") if '/issues/59"' in card)

    assert "*Status: Done | Theme: General*" in card and "  - Status - Done" in card


def test_the_agents_guide_lists_search_catalog_and_the_hint_of_a_failed_query_and_the_saas_page_points_at_0_1_8():
    agents = (REPO_ROOT / "docs" / "agents.md").read_text()
    failed = agents.split("### A failed query", 1)[1].split("\n## ", 1)[0]
    saas = (REPO_ROOT / "docs" / "design" / "saas_architecture.md").read_text()
    phase = saas.split("### Phase 5: scale", 1)[1].split("\n### ", 1)[0]

    assert "| `search_catalog` |" in agents and "\n### Finding a table\n" in agents
    assert '"hint"' in failed and "`hint` is what DuckDB writes" in failed and "`context`" in failed
    assert "A query that DuckDB refuses also has a `hint` and a `context`" in " ".join(agents.split())
    assert "0.1.8" in phase and "`ldp search`" in phase and "`ldp ask`" in phase and "`ldp ask-eval`" in phase
    assert "hosted" in phase and "/v1/query" in phase  # what is left for the phase is the hosted analyst
