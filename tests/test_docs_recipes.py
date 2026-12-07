"""Runs every Python block in docs/recipes.md, in order, so the recipes can't drift from the API."""

import datetime as dt
import json
import re
from pathlib import Path

import pytest

from local_data_platform import urls
from local_data_platform.cli import main
from local_data_platform.exceptions import ConfigError
from local_data_platform.report import load_report
from local_data_platform.report.build import ReportBuildError, build_report
from local_data_platform.report.health import ReportHeld
from local_data_platform.spec import validate_spec
from tests.docs_runner import parse_blocks, run_page

REPO_ROOT = Path(__file__).resolve().parents[1]
RECIPES = REPO_ROOT / "docs" / "recipes.md"


def test_recipes_has_python_blocks():
    assert len([block for block in parse_blocks(RECIPES) if block.language == "python"]) >= 5


def test_every_recipe_runs_in_order(tmp_path):
    pytest.importorskip("duckdb")
    pytest.importorskip("openpyxl")
    # Each block runs in its own namespace, as a reader would paste it, and the process keeps the recipe's
    # registered pipeline out of this session's registry.
    out = run_page(RECIPES, tmp_path, languages=("python",), timeout=300).stdout
    assert "['NYC', 'BKK']" in out
    assert "2 2 3" in out
    assert "[{'city': 'BKK', 'revenue': 25.0}, {'city': 'NYC', 'revenue': 40.0}]" in out
    assert "rides_csv: read 3 rows, wrote 3 rows" in out
    assert (tmp_path / "exports" / "rides.csv").is_file()
    # The churn recipe: the churn of the restaurant example for the orders of issue #47, and then the number that the
    # pandas snippet of that issue gives for the same orders, which counts inactive rows and not lost customers.
    assert "\n".join(["2023-02-01 3 3 1.0", "2023-03-01 1 0 0.0", "2023-04-01 2 1 0.5", "2023-05-01 1 1 1.0",
                      "2023-06-01 0 0 None", "[25.0, 75.0, 50.0, 75.0, 100.0, 75.0]"]) in out
    assert "2023-01-01" not in out, "January, the first month, has no row"
    # The Excel recipe: a sheet below a title row, as a CSV in the folder that stands for Google Drive.
    assert (tmp_path / "drive" / "sales.csv").read_text().splitlines() == [
        '"day","dish","orders","revenue"',
        '2026-07-01 00:00:00.000000,"pad thai",12,143.5',
        '2026-07-02 00:00:00.000000,"green curry",9,117']
    # The Google Sheet recipe: a night that finds nothing new writes no rows, an edited cell is one row, a new row is
    # one row, and the table ends with the three rows of the sheet.
    assert "\n".join(["night 5: read 2 rows, wrote 2", "night 6: read 2 rows, wrote 0", "night 7: read 2 rows, wrote 1",
                      "night 8: read 3 rows, wrote 1", "2026-07-01 pad thai 12 143.5",
                      "2026-07-02 green curry 10 124.0", "2026-07-03 tom yum 5 60.0"]) in out
    assert (tmp_path / "shop" / "sheet_sales.json").is_file() and (tmp_path / "warehouse").is_dir()
    # The report recipe: a page that its folder keeps, from a table that the recipe wrote into a warehouse of its own.
    assert (tmp_path / "site" / "daily_sales.html").is_file() and (tmp_path / "report_warehouse").is_dir()


def _sheet_recipe() -> str:
    text = RECIPES.read_text()
    return text.split("## A Google Sheet that stays in sync\n")[1].split("\n## ")[0]


def test_the_sheet_recipe_shows_the_export_address_of_a_tab():
    assert "https://docs.google.com/spreadsheets/d/SHEET_ID/export?format=csv&gid=TAB_ID" in _sheet_recipe()


def test_the_sheet_recipe_config_is_valid_and_is_a_daily_upsert_on_the_https_address():
    blocks = [block for block in parse_blocks(RECIPES) if block.language == "json" and "docs.google.com" in block.code]
    assert len(blocks) == 1 and blocks[0].code in _sheet_recipe()

    config = json.loads(blocks[0].code)
    metadata = config["metadata"]

    assert validate_spec(config) == [], "the address, the keys and the schedule are the ones the code accepts"
    assert metadata["source"]["format"] == "CSV"
    assert metadata["source"]["path"].startswith(
        "https://docs.google.com/spreadsheets/d/SHEET_ID/export?format=csv&gid=")
    assert metadata["target"]["format"] == "ICEBERG" and metadata["target"]["write_mode"] == "upsert"
    assert metadata["target"]["join_cols"] == ["day", "dish"]
    assert metadata["schedule"] == "@daily"


def test_the_sheet_recipe_gives_the_limits_that_the_code_has():
    recipe = " ".join(_sheet_recipe().split())

    assert urls.DEFAULT_TIMEOUT_S == 30 and urls.DEFAULT_MAX_BYTES == 50 * 1024 * 1024
    assert "A download may take 30 seconds and have 50 MiB after it is decompressed" in recipe
    assert "Set `timeout`, in seconds, and `max_bytes` in `metadata.source`" in recipe


def test_the_sheet_recipe_prints_the_cron_line_that_ldp_prints(tmp_path):
    # The recipes page runs its Python blocks only, so the bash block of the sheet recipe runs here, on a page of its
    # own.
    blocks = [block for block in parse_blocks(RECIPES) if block.language == "bash" and "schedule install" in block.code]
    assert len(blocks) == 1 and blocks[0].output
    page = tmp_path / "cron.md"
    page.write_text(f"```bash\n{blocks[0].code}```\n\n<!-- docs-runner: output -->\n```text\n{blocks[0].output}```\n")
    work = tmp_path / "work"
    (work / "shop").mkdir(parents=True)

    run = run_page(page, work, languages=("bash",))

    assert len(run.outcomes) == 1 and "schedule tick" in run.stdout and "/shop/.ldp/schedule.log" in run.stdout


WINDOW = "2026-07-01/2026-07-03"
BUILT_AT = re.compile(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d UTC")  # the one line of a page that a rerun changes


def _report_recipe() -> str:
    text = RECIPES.read_text()
    return text.split("## Build a report from Python\n")[1].split("\n## ")[0]


def _run_report_recipe(tmp_path: Path) -> Path:
    """Run the Python block of the report recipe on a page of its own, in a folder of its own, and return the folder."""
    pytest.importorskip("duckdb")
    page = tmp_path / "report_recipe.md"
    page.write_text(_report_recipe())
    work = tmp_path / "work"
    work.mkdir()
    run_page(page, work, languages=("python",), timeout=300)
    return work


def test_the_report_recipe_command_line_builds_the_page_that_the_python_built(tmp_path):
    work = _run_report_recipe(tmp_path)
    blocks = [block for block in parse_blocks(RECIPES) if block.language == "bash" and "report build" in block.code]
    assert len(blocks) == 1
    assert blocks[0].code.strip() == f"ldp report build daily_sales.json --window {WINDOW} --out site/daily_sales.html"
    page = work / "site" / "daily_sales.html"
    from_python = page.read_text()
    page.unlink()
    command = tmp_path / "command.md"
    command.write_text(f"```bash\n{blocks[0].code}```\n")

    run_page(command, work, languages=("bash",))

    from_command = page.read_text()
    assert BUILT_AT.sub("TIME", from_command) == BUILT_AT.sub("TIME", from_python)
    assert BUILT_AT.search(from_python), "the time of the build is on the page, the one line that a rerun changes"


def test_the_report_recipe_reads_the_table_as_it_is_and_cuts_a_day_in_utc(tmp_path):
    work = _run_report_recipe(tmp_path)

    page = (work / "site" / "daily_sales.html").read_text()

    assert "no release has been cut yet" in page
    assert load_report(work / "daily_sales.json").timezone == "UTC"
    assert "2026-07-01 00:00 to 2026-07-03 00:00, UTC" in page
    assert "551.00" in page, "the tile is the revenue of 1 and 2 July, 303.5 and 247.5"


def test_the_report_recipe_names_what_raises_and_the_command_exits_with_1(tmp_path, monkeypatch):
    work = _run_report_recipe(tmp_path)
    monkeypatch.chdir(work)
    spec = json.loads((work / "daily_sales.json").read_text())

    def write(name, change):
        edited = json.loads(json.dumps(spec))
        change(edited["metadata"])
        (work / name).write_text(json.dumps(edited))

    def build(name):
        return main(["report", "build", name, "--window", WINDOW, "--out", f"site/{name[:-5]}.html"])

    write("no_query.json", lambda metadata: metadata["blocks"][1].update(query="nowhere"))
    with pytest.raises(ConfigError, match=r"metadata\.blocks\[1\]"):
        load_report("no_query.json")
    assert build("no_query.json") == 1

    write("bad_query.json", lambda metadata: metadata["queries"]["by_city"].update(sql="SELECT nothing FROM sales"))
    with pytest.raises(ReportBuildError):
        build_report(load_report("bad_query.json"), WINDOW, out="site/bad_query.html")
    assert build("bad_query.json") == 1

    write("held.json", lambda metadata: metadata.update(freshness={"max_age_hours": 1e-9, "on_stale": "block"}))
    # The command gives 3 for a held report, which the tests of the data health show. For a table that no pipeline
    # writes, the gate gives the freshness monitor a limit of whole minutes and at least 1, so a table that was
    # written a moment ago is not stale for the real clock, and this test builds with a clock in 2030.
    late = dt.datetime(2030, 1, 1, tzinfo=dt.timezone.utc)
    with pytest.raises(ReportHeld):
        build_report(load_report("held.json"), WINDOW, out="site/held.html", clock=lambda: late)

    assert not list((work / "site").glob("no_query*")) + list((work / "site").glob("bad_query*"))
    assert not (work / "site" / "held.html").exists(), "a held report writes nothing"
