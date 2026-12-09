"""The reporting guide, ``docs/reporting.md``, is tested: every command and block of it runs, in order, offline.

The page runs from the root of a clone of the repo. The test gives it a folder that holds the restaurant example and
nothing else, so a command that needs a file that the page did not say to create fails here, as it would for a reader.
The run needs the dbt extra, so it carries the ``dbt`` marker and runs in the dbt CI job. The other tests read the page,
the contract, the changelog, the nav and the links, and run everywhere.

Part 7 starts a stub of Slack on 127.0.0.1 and the last block of Part 8 stops it. The run stops it again when a block
failed before that one, so that a failure does not leave a process behind.
"""

import contextlib
import dataclasses
import datetime as dt
import functools
import importlib
import json
import os
import re
import shutil
import signal
import socket
import unicodedata
from collections import Counter
from pathlib import Path
from urllib.parse import urlparse

import pytest

from local_data_platform import notify
from local_data_platform.report import spec
from tests.docs_runner import run_page
from tests.support import load_example_module

REPO_ROOT = Path(__file__).resolve().parents[1]
DOCS = REPO_ROOT / "docs"
GUIDE = DOCS / "reporting.md"
CONTRACT = DOCS / "design" / "v0_1_6.md"
EXAMPLE = REPO_ROOT / "examples" / "restaurant"
SOURCE = REPO_ROOT / "src" / "local_data_platform"

# The blocks that the run leaves alone, and why. A skipped block is a block that nothing tests, so a new one is a
# decision, and it is made here.
SKIPPED = {
    "it installs the package, and this run already has it",
    "it opens a window of your browser",
    "it installs the extra, and this run already has what it needs",
    "it starts a server that runs until it is stopped with Ctrl-C",
}

# The pages that this item wrote or changed, whose links and anchors are checked.
PAGES = [GUIDE, CONTRACT, DOCS / "recipes.md", DOCS / "api.md", DOCS / "index.md", DOCS / "quickstart.md",
         REPO_ROOT / "README.md", EXAMPLE / "README.md"]

FRIDAY, THURSDAY, MONDAY = dt.date(2026, 7, 31), dt.date(2026, 7, 30), dt.date(2026, 7, 27)


def stop_stub(work: Path) -> None:
    """Stop the stub of Slack that Part 7 starts, if the run ended before the block that stops it."""
    pid_file = work / "stub.pid"
    if pid_file.is_file():
        with contextlib.suppress(ProcessLookupError, ValueError):
            os.kill(int(pid_file.read_text()), signal.SIGTERM)


def outside_code(text: str) -> list[str]:
    """The lines of a page that are not in a fenced block."""
    lines, fenced = [], False
    for line in text.splitlines():
        if re.match(r"^\s*(```|~~~)", line):
            fenced = not fenced
        elif not fenced:
            lines.append(line)
    return lines


def headings_of(text: str, level: int = 2) -> list[str]:
    return [line[level + 1:] for line in outside_code(text) if line.startswith("#" * level + " ")]


def slug(heading: str) -> str:
    """The id that the toc extension of MkDocs gives a heading, which is the anchor of a link to it."""
    plain = re.sub(r"[`*]", "", heading)
    plain = unicodedata.normalize("NFKD", plain).encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[-\s]+", "-", re.sub(r"[^\w\s-]", "", plain).strip().lower())


def anchors_of(page: Path) -> set[str]:
    text = page.read_text()
    return {slug(heading) for level in range(1, 7) for heading in headings_of(text, level)}


@functools.cache
def generated():
    """The orders, the lines and the restaurants that the generator makes, which the gold tables of the guide hold."""
    return load_example_module("restaurant_generate_for_the_reporting_guide", EXAMPLE / "generate.py").generate()


def worked(first: dt.date, last: dt.date) -> tuple[int, float]:
    """The orders and the revenue of the days ``first`` to ``last``, from the generator's own list of orders."""
    found = [order for order in generated().orders if first <= order["order_ts"].date() <= last]
    return len(found), round(sum(order["total_amount"] for order in found), 2)


def percent(now: float, then: float) -> str:
    return f"{100 * (now - then) / then:.1f}%"


# --------------------------------------------------------------------------- the run


@pytest.mark.dbt
def test_every_block_of_the_guide_runs_offline_and_leaves_the_files_it_describes(tmp_path, network_trap, monkeypatch):
    monkeypatch.delenv("LDP_SLACK_WEBHOOK", raising=False)
    environment, connections = network_trap
    environment.pop("LDP_SLACK_WEBHOOK", None)
    shutil.copytree(EXAMPLE, tmp_path / "examples" / "restaurant",
                    ignore=shutil.ignore_patterns("data", "target", "logs", "__pycache__", ".ldp"))
    work = tmp_path / "ldp_demo" / "reporting"

    try:
        run = run_page(GUIDE, tmp_path, env=environment, timeout=900)
    finally:
        stop_stub(work)

    assert connections == []  # not one request to a proxy, so ldp and dbt stayed offline
    assert {block.skip for block in run.skipped} == SKIPPED
    assert len(run.blocks) >= 30
    # Part 1 to 5: the page of the first report is a file.
    assert (work / "mine" / "daily_sales.html").is_file()
    assert not (work / "try" / "stale.html").exists(), "a report that is held back writes nothing"
    # Part 6: a site of two reports, and an index that calls both of them fresh.
    site = sorted(path.relative_to(work).as_posix() for path in (work / "mine_site").rglob("*") if path.is_file())
    assert site == ["mine_site/daily_sales/2026-07-27.html", "mine_site/daily_sales/latest.html",
                    "mine_site/index.html", "mine_site/weekly_review/2026-07-27.html",
                    "mine_site/weekly_review/latest.html"]
    index = (work / "mine_site" / "index.html").read_text()
    assert "2 fresh" in index and index.count('<span class="chip ok">fresh</span>') == 2
    # Part 7 and 8: what the events of the report hold. A send is a run, the first send, the one with --force and the
    # tick deliver, the second send skips, and the build of the weekly review in Part 6 is the only render.
    text = (work / "mine" / "events.jsonl").read_text()
    kinds = Counter(json.loads(line)["type"] for line in text.splitlines())
    assert kinds == {"run.started": 5, "run.finished": 5, "report.rendered": 1, "report.delivered": 3,
                     "report.skipped_duplicate": 1}
    # The stub got the three posts and nothing else, it is stopped, and no address is in a file.
    stub = (work / "stub.log").read_text()
    posts = [line for line in stub.splitlines() if line.startswith("post to")]
    assert posts == ["post to /services/T0000/B0000/demo"] * 3
    assert not (work / "stub.pid").exists()
    address = re.search(r"^listening on (http://\S+)$", stub, flags=re.MULTILINE).group(1)
    assert address not in text and address not in (work / "mine" / "daily_sales.json").read_text()
    where = urlparse(address)
    with pytest.raises(OSError):  # nothing listens at the address of the stub any more
        socket.create_connection((where.hostname, where.port), timeout=2).close()
    assert '"webhook_env": "LDP_SLACK_WEBHOOK"' in (work / "mine" / "daily_sales.json").read_text()
    assert (work / "out" / "gold.duckdb").is_file()


# --------------------------------------------------------------------------- the page


def test_the_guide_follows_the_learn_chapter_template():
    text = GUIDE.read_text()
    headings = headings_of(text)
    opening = text.split("\n## ", 1)[0]

    assert text.startswith("# ") and "**You will learn**" in opening and "**It takes**" in opening
    assert "**You need**" in opening
    assert headings[0] == "The story" and headings[1:3] == ["Install", "Make the data"]
    assert [heading.split(".")[0] for heading in headings if heading.startswith("Part ")] == [
        f"Part {number}" for number in range(1, 10)]
    assert headings[-1] == "What to read next"
    assert {"Exit statuses", "What reports cannot do", "When something goes wrong"} <= set(headings)
    assert len(headings) == 3 + 9 + 4, "the headings inside the blocks that show a page are not headings of the guide"


def test_the_guide_covers_what_the_milestone_promised():
    text = GUIDE.read_text()

    # the report spec and every block type with an example
    for words in ('"kind": "Report"', "metadata.tables", "metadata.queries", "metadata.blocks", "$window_start",
                  "$window_end", "--param", '"type": "kpi"', '"type": "bar"', '"type": "line"', '"type": "table"',
                  '"type": "text"', "ldp report check", "ldp report build"):
        assert words in text, words
    # metric blocks, windows and time zones, data health and freshness
    for words in ('"metric": "orders"', '"grain": "day"', "has no time dimension", "Asia/Kolkata",
                  "2026-07-27T00:00:00+05:30", "yesterday", "last-week", "last-month", "metadata.freshness",
                  "max_age_hours", "on_stale", "report.held", "Data health"):
        assert words in text, words
    # delivery and idempotency, the site, the schedule, the BI tools and the dashboard
    for words in ("ldp report send", "--dry-run", "--force", "report.delivered", "LDP_SLACK_WEBHOOK", "webhook_env",
                  "already delivered", "latest.html", "index.html", "ldp schedule tick", "metadata.after",
                  "depends_on", "--window yesterday", "ldp gold duckdb", "bi_tools.md", "ldp dashboard",
                  "dashboard.md", "notebook"):
        assert words in text, words
    limits = text.split("## What reports cannot do", 1)[1].split("\n## ", 1)[0]
    assert re.findall(r"^- \*\*(.+?)\.\*\*", limits, flags=re.MULTILINE) == [
        "A report is not live", "A report has five kinds of block", "A query is read-only and limited",
        "A tile reads the days of its window", "A site is built for one window",
        "A report has no schedule of its own", "Delivery is Slack webhooks, generic webhooks and files",
        "Nothing runs while the laptop is asleep", "A dashboard has no login"]
    table = text.split("## Exit statuses", 1)[1].split("\n## ", 1)[0]
    assert [row.split("|")[1].strip() for row in table.splitlines() if re.match(r"\| \d \|", row)] == ["0", "1", "3"]


def test_the_limits_that_the_guide_states_are_the_limits_of_the_code():
    text = GUIDE.read_text()
    limits = " ".join(text.split("## What reports cannot do", 1)[1].split("\n## ", 1)[0].split())
    block = {field.name: field.default for field in dataclasses.fields(spec.Block)}

    assert (spec.DEFAULT_ROW_CAP, spec.DEFAULT_TIMEOUT_S) == (10_000, 30)
    assert "it returns at most 10,000 rows and it runs for at most 30 seconds" in limits
    assert (spec.MAX_SERIES, spec.DEFAULT_MAX_POINTS, block["max_rows"]) == (8, 500, 100)
    assert "at most eight, and draws the first 500 rows of its query, and a table shows the first 100 rows" in limits
    assert notify.RETRIES == 3
    assert "A post that gets HTTP 429 or a 5xx answer is sent again up to `retries` times, 3 by default" in text


def test_the_numbers_the_guide_gives_are_the_numbers_of_the_generator():
    dataset = generated()
    text = GUIDE.read_text()

    # 31 July, the day of the story, has three orders at three restaurants.
    orders, revenue = worked(FRIDAY, FRIDAY)
    assert (orders, revenue, round(revenue / orders, 2)) == (3, 3200.0, 1066.67)
    places = {row["restaurant_id"]: row["name"] for row in dataset.restaurants}
    by_place: dict[str, tuple[int, float]] = {}
    for order in dataset.orders:
        if order["order_ts"].date() == FRIDAY:
            name = places[order["restaurant_id"]]
            count, amount = by_place.get(name, (0, 0))
            by_place[name] = (count + 1, amount + order["total_amount"])
    assert by_place == {"Biryani Bazaar": (1, 1740), "Spice Route": (1, 900), "Chaat Junction": (1, 560)}
    for words in ("| Biryani Bazaar | 1 | 1740 |", "| Spice Route | 1 | 900 |", "| Chaat Junction | 1 | 560 |",
                  "3 orders took 3200 in the window", "- **Orders** 3", "- **Revenue** 3,200.00",
                  "- **Average ticket** 1,066.67", "2026-07-31...3...3,200.00...1,066.67"):
        assert words in text, words
    # 30 July, so that a window of two days shows the change from the day before.
    before, before_revenue = worked(THURSDAY, THURSDAY)
    assert (before, before_revenue, round(before_revenue / before, 2)) == (3, 1730.0, 576.67)
    ticket, ticket_before = revenue / orders, before_revenue / before
    for change in (f"- **Orders** 3 ({percent(orders, before)} from {before})",
                   f"- **Revenue** 3,200.00 (+{percent(revenue, before_revenue)} from {before_revenue:,.2f})",
                   f"- **Average ticket** 1,066.67 (+{percent(ticket, ticket_before)} from {ticket_before:,.2f})"):
        assert change in text, change
    # Monday to Friday, and what a window that starts at 05:30 in Kolkata loses of it.
    week, _ = worked(MONDAY, FRIDAY)
    first_day, _ = worked(MONDAY, MONDAY)
    assert (week, first_day, week - first_day) == (20, 6, 14)
    assert worked(dt.date(2026, 7, 28), FRIDAY)[0] == 14, "the first day that is left is Tuesday 28 July"
    for words in ("| 2026-07-27 | 20 |", "| 2026-07-28 | 14 |", "which takes 6 of the 20 orders of the window"):
        assert words in text, words


def test_the_best_sellers_the_guide_gives_are_the_best_sellers_of_the_generator():
    dataset = generated()
    day_of = {order["order_id"]: order["order_ts"].date() for order in dataset.orders}
    names = {item["menu_item_id"]: item["name"] for item in dataset.menu_items}
    sold = Counter()
    for line in dataset.order_lines:
        if MONDAY <= day_of[line["order_id"]] <= FRIDAY:
            sold[names[line["menu_item_id"]]] += line["quantity"]

    best = sorted(sold.items(), key=lambda entry: (-entry[1], entry[0]))[:3]

    assert best == [("Luchi", 8), ("Pani puri", 8), ("Veg biryani", 8)]
    assert "\n".join(["| Luchi | 8 |", "| Pani puri | 8 |", "| Veg biryani | 8 |"]) in GUIDE.read_text()


# --------------------------------------------------------------------------- the other pages


def test_the_page_is_in_the_nav_the_readme_the_index_the_quickstart_and_the_example_readme():
    nav = (REPO_ROOT / "mkdocs.yml").read_text().split("nav:", 1)[1].split("\ntheme:", 1)[0]
    guides = nav.split("  - Guides:", 1)[1].split("\n  - Design:", 1)[0].splitlines()
    names = [line.split(":")[-1].strip() for line in guides]
    design = nav.split("  - Design:", 1)[1].split("\n  - Roadmap:", 1)[0].splitlines()

    assert names[names.index("gold.md") + 1] == "reporting.md"  # after the page on the tables that it reads
    assert names[names.index("reporting.md") + 1:names.index("reporting.md") + 3] == ["bi_tools.md", "dashboard.md"]
    contracts = [line.split(":")[-1].strip() for line in design]
    assert contracts[contracts.index("design/v0_1_4.md") + 1] == "design/v0_1_6.md"  # after the gold layer contract
    assert "docs/reporting.md" in (REPO_ROOT / "README.md").read_text()
    assert "(reporting.md)" in (DOCS / "index.md").read_text()
    assert "`make demo-bi`" in (DOCS / "quickstart.md").read_text()
    assert "docs/reporting.md" in (EXAMPLE / "README.md").read_text().replace("../../docs/", "docs/")


def test_the_readme_has_the_reports_section_the_notebook_extra_the_demo_and_the_commands():
    readme = (REPO_ROOT / "README.md").read_text()

    assert "\n## Reports and dashboards\n" in readme
    assert re.search(r"^\| `notebook` \| marimo, Altair and DuckDB \|", readme, flags=re.MULTILINE)
    assert re.search(r"^\| `make demo-bi` \|", readme, flags=re.MULTILINE)
    for command in ("ldp report check", "ldp report build", "ldp report send", "ldp dashboard", "ldp gold duckdb"):
        assert f"| `{command} " in readme, command
    assert "demo-bi" in (REPO_ROOT / "Makefile").read_text()


def test_the_changelog_lists_the_milestone():
    changelog = (REPO_ROOT / "CHANGELOG.md").read_text()
    # under Unreleased until the release pull request, and under its own version after it
    section = changelog.split("0.1.6 Business Intelligence Reporting Dashboarding", 1)[1].split("\n## [", 1)[0]

    # The pull requests of the milestone, with the fix of DuckDB 2 between them, and the guide.
    # The guide is 181 because 180 is the fix of the docs pin, which was merged before it.
    for number in [*range(169, 180), 181]:
        assert f"#{number}" in section, number
    for words in ("ldp report check", "ldp report build", "ldp report send", "`metadata.freshness`",
                  "`metadata.after`", "`report.held`", "`report.delivered`", "`report.skipped_duplicate`", "--views",
                  "ldp dashboard", "`notebook`", "`tool_prefix`", "make demo-bi", "docs/reporting.md",
                  "docs/recipes.md", "docs/dashboard.md", "docs/bi_tools.md", "`parquet_can_have_nan`",
                  "`failing_checks`", "https://", "### Added", "### Changed", "### Fixed"):
        assert words in section, words


def test_the_contract_has_a_state_for_each_item_and_names_files_that_exist():
    text = CONTRACT.read_text()
    status = text.split("## Implementation status", 1)[1].split("\n## ", 1)[0]
    rows = re.findall(r"^\| (R\d+) \| (.+) \|$", status, flags=re.MULTILINE)

    assert [name for name, _ in rows] == [f"R{number}" for number in range(1, 12)]
    assert all(re.match(r"Done \(#\d+\), with ", state) for _, state in rows), "each item is a pull request"
    for name in sorted(set(re.findall(r"`(tests/[\w/.]+)`", text))):
        assert (REPO_ROOT / name).exists(), name
    table = text.split("## What the milestone adds", 1)[1].split("\n## ", 1)[0]
    missing = []
    for row in table.splitlines():
        cells = row.split("|")
        if re.match(r"\| R\d+ \|", row) and len(cells) > 3:
            for path in named_paths(cells[3]):
                if not ((SOURCE / path).exists() or (REPO_ROOT / path).exists()):
                    missing.append(path)
    assert missing == []


def named_paths(cell: str) -> list[str]:
    """The paths that a cell of the table of modules names. A folder that has names in parentheses holds them."""
    paths, folder = [], ""
    for match in re.finditer(r"`([^`]+)`|\)", cell):
        token = match.group(1)
        if token is None:
            folder = ""
        elif folder:
            paths.append(folder + token)
        else:
            paths.append(token)
            if token.endswith("/") and cell[match.end():match.end() + 2] == " (":
                folder = token
    return paths


def test_the_links_between_the_pages_and_their_anchors_resolve():
    broken = []
    for page in PAGES:
        for line in outside_code(page.read_text()):
            for target in re.findall(r"\]\(([^)\s]+)\)", line):
                if re.match(r"^[a-z]+:", target):
                    continue
                path, _, anchor = target.partition("#")
                file = (page.parent / path).resolve() if path else page
                if not file.exists():
                    broken.append(f"{page.name}: {target} has no file")
                elif anchor and file.suffix == ".md" and anchor not in anchors_of(file):
                    broken.append(f"{page.name}: {target} has no heading with that id")
    assert broken == []
    # The README is the reference that the guide sends a reader to, and GitHub makes its anchor like the toc does.
    assert "define-a-report" in anchors_of(REPO_ROOT / "README.md")
    assert "https://github.com/tusharchou/local-data-platform#define-a-report" in GUIDE.read_text()


def test_the_api_page_names_modules_and_members_that_exist():
    lines = (DOCS / "api.md").read_text().splitlines()
    wanted, module = {}, None
    for line in lines:
        if line.startswith("::: "):
            module = line[4:].strip()
            wanted[module] = []
        elif module and re.match(r"^\s+- \w+$", line):
            wanted[module].append(line.split("- ")[1].strip())

    assert {"local_data_platform", "local_data_platform.report.spec", "local_data_platform.report.engine",
            "local_data_platform.report.build", "local_data_platform.report.health", "local_data_platform.report.site",
            "local_data_platform.report.deliver", "local_data_platform.dashboard.service"} <= set(wanted)
    for name, members in wanted.items():
        loaded = importlib.import_module(name)
        for member in members:
            assert hasattr(loaded, member), f"{name}.{member}"
    assert "build_report" in wanted["local_data_platform.report.build"]
    assert "send_report" in wanted["local_data_platform.report.deliver"]
