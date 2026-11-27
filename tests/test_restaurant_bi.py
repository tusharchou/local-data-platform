"""The bi layer of the restaurant example, ``run.py --layer bi``, with the real dbt, offline.

The layer loads the orders to the end of July, builds the gold tables and a release, checks two reports, builds them
into a site, sends the daily report to a stub of Slack and then sends it again, and writes a DuckDB file.
``run.run_restaurant`` runs it once for the module, and the tests read what it returned and what it wrote. The numbers
that the reports show for 31 July are worked out here in plain Python from the generator's own lists, and not with the
SQL or the metrics that make them, so a mistake in either shows. Every test is marked ``dbt``, so it skips without the
extra, and the ``dbt`` CI job runs it.
"""

import contextlib
import datetime as dt
import io
import json
import re
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from local_data_platform import metrics
from local_data_platform.cli import main
from local_data_platform.gold import release as releases
from tests.support import load_example_module

pytestmark = pytest.mark.dbt

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "restaurant"
run = load_example_module("restaurant_run_bi", EXAMPLE / "run.py")
generate = run.generate

GOLD_TABLES = ["churn_by_month", "gold_daily_sales", "gold_menu_item_weekly", "gold_restaurant_scorecard"]
FRIDAY, THURSDAY, MONDAY = dt.date(2026, 7, 31), dt.date(2026, 7, 30), dt.date(2026, 7, 27)


@pytest.fixture(scope="module")
def bi(tmp_path_factory):
    """One run of the bi layer: where it ran, what it returned and what it printed."""
    workdir = tmp_path_factory.mktemp("restaurant_bi") / "work"
    printed = io.StringIO()
    with contextlib.redirect_stdout(printed):
        whole = run.run_restaurant(workdir, layer="bi")
    root = Path(whole["workdir"])
    # What the layer recorded, read now, because the tests below build the reports again and so add events.
    events_text = (root / ".ldp" / "events.jsonl").read_text()
    listed = io.StringIO()
    with contextlib.redirect_stdout(listed):
        runs_status = main(["runs", str(root / "reports" / "daily_sales.json")])
    return SimpleNamespace(workdir=root, config=root / "config", reports=root / "reports", site=root / "site",
                           summary=whole["bi"], whole=whole, text=printed.getvalue(), dataset=generate.generate(),
                           events_text=events_text, events=[json.loads(line) for line in events_text.splitlines()],
                           runs_status=runs_status, runs_text=listed.getvalue())


def worked(dataset, first: dt.date, last: dt.date) -> tuple[int, float]:
    """The orders and the revenue of the days ``first`` to ``last``, from the generator's own list of orders."""
    found = [order for order in dataset.orders if first <= order["order_ts"].date() <= last]
    return len(found), round(sum(order["total_amount"] for order in found), 2)


def built_json(bi, name: str, window: str, folder: Path) -> dict:
    """What ``ldp report build --format json`` says a report shows for a window."""
    path = folder / f"{name}.json"
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        status = main(["report", "build", str(bi.reports / f"{name}.json"), "--window", window, "--format", "json",
                       "--out", str(path)])
    assert status == 0
    return json.loads(path.read_text())


def tiles(built: dict) -> dict[str, dict]:
    return {block["title"]: block for block in built["blocks"] if block["type"] == "kpi"}


def rupees(amount: float) -> str:
    return f"\u20b9{amount:,.2f}"


# --------------------------------------------------------------------------- the story


def test_the_layer_runs_offline_and_tells_its_story_in_order(bi):
    steps = ["== 1. Load the raw tables", "== 2. Build the gold tables and cut a release",
             "== 3. Check the reports: ldp report check", "== 4. Build a site: ldp report build",
             "== 5. Send the daily report to Slack: ldp report send",
             "== 6. Hand the tables to BI tools: ldp gold duckdb", "== 7. Summary"]

    positions = [bi.text.index(step) for step in steps]

    assert positions == sorted(positions) and bi.whole["layer"] == "bi" and bi.whole["duration_s"] < 120
    assert "finished in" in bi.text and "Try these next:" in bi.text
    shown_index = run.shown(bi.site / "index.html")
    assert f"   Open {shown_index} in a browser. It needs no network.\n   Try these next:\n" in bi.text
    assert [line.split()[1:3] for line in bi.text.splitlines() if line.startswith("     ldp ")][-4:] == [
        ["report", "build"], ["report", "send"], ["runs", str(run.shown(bi.reports / "daily_sales.json"))],
        ["dashboard", "--config"]]
    assert 'pip install "local-data-platform[notebook]"' in bi.text.splitlines()[-1]


def test_the_raw_tables_hold_the_orders_to_the_end_of_july_and_nothing_later(bi):
    assert bi.summary["raw_rows"] == {"raw.restaurants": 6, "raw.customers": 150, "raw.menu_items": 36,
                                      "raw.reviews": 94, "raw.orders": 853, "raw.order_lines": 2113}
    newest = run.lake_rows(bi.config, "SELECT max(order_ts) AS newest FROM raw.orders")[0]["newest"]
    expected = max(order["order_ts"] for order in bi.dataset.orders if order["order_ts"].date() <= FRIDAY)
    assert newest == expected and newest.date() == FRIDAY


def test_dbt_builds_the_models_and_a_release_holds_the_four_gold_tables(bi):
    build = bi.summary["build"]

    assert (build["models"], build["tests"], build["passed"]) == (12, 41, 53)
    assert [item["table"] for item in build["published"]] == [
        "silver.fct_orders", "gold.churn_by_month", "gold.gold_daily_sales", "gold.gold_menu_item_weekly",
        "gold.gold_restaurant_scorecard"]
    assert bi.summary["gold_build"]["exit"] == 0 and bi.summary["gold_build"]["release"] == "r1"
    assert sorted(bi.summary["gold_build"]["tables"]) == sorted(f"gold.{name}" for name in GOLD_TABLES)
    assert releases.current_release(bi.config).name == "r1"


# --------------------------------------------------------------------------- the reports


def test_both_reports_pass_the_check_for_the_window_of_the_site(bi):
    assert bi.summary["check"] == {"exit": 0, "window": "2026-07-27/2026-08-01"}
    assert "daily_sales (daily_sales.json): ok, 6 queries ran" in bi.text
    assert "weekly_review (weekly_review.json): ok, 9 queries ran" in bi.text
    assert len(re.findall(r"release r1, cut \d{4}-\d\d-\d\d \d\d:\d\d:\d\d UTC", bi.text)) >= 5, \
        "every table that a report read says which release it read"


def test_the_site_has_an_index_and_a_page_for_each_report_and_opens_with_no_network(bi):
    pages = bi.summary["site"]["pages"]

    assert pages == ["daily_sales/2026-07-27.html", "daily_sales/latest.html", "index.html",
                     "weekly_review/2026-07-27.html", "weekly_review/latest.html"]
    assert bi.summary["site"]["exit"] == 0 and bi.summary["site"]["window"] == run.SITE_WINDOW
    for name in pages:
        page = (bi.site / name).read_text(encoding="utf-8")
        assert not re.search(r"https?://|(?<!:)//[a-z]|<script|@import|<link ", page), name
    index = (bi.site / "index.html").read_text(encoding="utf-8")
    assert "Daily sales" in index and "Weekly review" in index and "2 fresh" in index
    assert 'href="daily_sales/latest.html"' in index and 'href="weekly_review/latest.html"' in index


def test_every_page_ends_with_a_data_health_panel_that_names_the_tables_it_read(bi):
    daily = (bi.site / "daily_sales" / "latest.html").read_text(encoding="utf-8")
    weekly = (bi.site / "weekly_review" / "latest.html").read_text(encoding="utf-8")

    for page, tables in ((daily, ["gold_daily_sales", "gold_menu_item_weekly"]),
                         (weekly, ["gold_daily_sales", "gold_menu_item_weekly", "gold_restaurant_scorecard"])):
        panel = page[page.index("Data health"):]
        assert [name for name in GOLD_TABLES if f"gold.{name}" in panel] == sorted(tables)
        assert "published" in panel and "5/5" in panel


def test_the_tiles_of_the_daily_report_for_31_july_are_worked_out_from_the_generated_orders(bi, tmp_path):
    orders, revenue = worked(bi.dataset, FRIDAY, FRIDAY)
    built = built_json(bi, "daily_sales", run.SEND_WINDOW, tmp_path)
    shown = tiles(built)

    assert orders > 0 and list(shown) == ["Orders", "Revenue", "Average ticket"]
    assert [shown[name]["raw"] for name in shown] == [
        orders, pytest.approx(revenue), pytest.approx(revenue / orders)]
    assert [shown[name]["value"] for name in shown] == [f"{orders:,}", rupees(revenue), rupees(revenue / orders)]
    assert all(block["change"] is None for block in shown.values()), "one day has no day before it in the window"


def test_the_tiles_of_the_site_are_31_july_with_its_change_from_30_july(bi, tmp_path):
    now = worked(bi.dataset, FRIDAY, FRIDAY)
    before = worked(bi.dataset, THURSDAY, THURSDAY)
    shown = tiles(built_json(bi, "daily_sales", run.SITE_WINDOW, tmp_path))

    assert [shown[name]["raw"] for name in shown] == [now[0], pytest.approx(now[1]), pytest.approx(now[1] / now[0])]
    assert [shown[name]["raw_compare"] for name in shown] == [
        before[0], pytest.approx(before[1]), pytest.approx(before[1] / before[0])]
    assert shown["Revenue"]["change"] == f"{(now[1] / before[1] - 1) * 100:+.1f}%"
    assert shown["Revenue"]["direction"] == "up" and shown["Orders"]["direction"] == "flat"


def test_the_weekly_review_shows_the_week_so_far_with_the_same_metrics(bi, tmp_path):
    orders, revenue = worked(bi.dataset, MONDAY, FRIDAY)
    built = built_json(bi, "weekly_review", run.SITE_WINDOW, tmp_path)
    shown = tiles(built)

    assert [shown[name]["raw"] for name in shown] == [orders, pytest.approx(revenue), pytest.approx(revenue / orders)]
    assert all(block["compare"] is None for block in shown.values()), "one week has no week before it in the window"
    names = {row["restaurant_id"]: row["name"] for row in bi.dataset.restaurants}
    by_restaurant = {}
    for order in bi.dataset.orders:
        if MONDAY <= order["order_ts"].date() <= FRIDAY:
            name = names[order["restaurant_id"]]
            by_restaurant[name] = by_restaurant.get(name, 0) + order["total_amount"]
    bar = next(block for block in built["blocks"] if block["type"] == "bar")
    assert dict(zip(bar["categories"], bar["values"][0]["values"])) == pytest.approx(by_restaurant)
    paragraph = next(block for block in built["blocks"] if block["type"] == "text")["paragraphs"][0]
    leader = min(by_restaurant, key=lambda name: (-by_restaurant[name], name))
    assert paragraph.startswith(f"{leader} took the most revenue in the window, {by_restaurant[leader]:g} rupees.")


def test_the_tiles_agree_with_the_metric_layer_which_reads_the_same_release(bi, tmp_path):
    asked = metrics.query(bi.config, "orders,revenue,avg_ticket", grain="day", start="2026-07-31",
                          end="2026-08-01").to_pylist()
    shown = tiles(built_json(bi, "daily_sales", run.SEND_WINDOW, tmp_path))

    assert len(asked) == 1
    assert [asked[0]["orders"], asked[0]["revenue"], asked[0]["avg_ticket"]] == [
        shown["Orders"]["raw"], pytest.approx(shown["Revenue"]["raw"]), pytest.approx(shown["Average ticket"]["raw"])]


# --------------------------------------------------------------------------- the message to Slack


def test_the_dry_run_posts_nothing_the_send_posts_once_and_the_second_send_is_skipped(bi):
    send = bi.summary["send"]

    assert send["window"] == "2026-07-31/2026-08-01"
    assert send["exits"] == {"dry_run": 0, "first": 0, "second": 0}
    assert send["posts"] == {"dry_run": 0, "first": 1, "second": 1}
    assert "slack (slack): would send" in bi.text and "to LDP_SLACK_WEBHOOK, which is set" in bi.text
    assert "slack (slack): delivered" in bi.text
    assert re.search(r"slack \(slack\): already delivered at \d{4}-\d\d-\d\d \d\d:\d\d:\d\d UTC, so nothing was sent",
                     bi.text)
    kinds = [event["type"] for event in bi.events]
    assert kinds.count("report.delivered") == 1 and kinds.count("report.skipped_duplicate") == 1
    assert kinds.count("report.rendered") == 2, "the two reports of the site"


def test_the_message_has_the_figures_of_31_july_and_the_data_health_and_no_address(bi):
    orders, revenue = worked(bi.dataset, FRIDAY, FRIDAY)
    (message,) = bi.summary["send"]["messages"]
    blocks = message["blocks"]

    assert [block["type"] for block in blocks] == ["header", "context", "section", "section", "context"]
    assert blocks[0]["text"]["text"] == "Daily sales"
    assert [field["text"] for field in blocks[2]["fields"]] == [
        f"*Orders*\n{orders}", f"*Revenue*\n{rupees(revenue)}", f"*Average ticket*\n{rupees(revenue / orders)}"]
    assert blocks[4]["elements"][0]["text"] == "Data health: 2 tables read, and none is stale."
    everything = bi.text + bi.events_text
    assert not re.search(r"127\.0\.0\.1:\d+", everything), "the address of the stub is in no output and no event"


def test_ldp_runs_lists_the_build_the_delivery_and_the_skipped_duplicate(bi):
    rows = [line for line in bi.runs_text.splitlines() if re.match(r"[0-9a-f]{8}-[0-9a-f]{4}-", line)]
    assert bi.runs_status == 0 and len(rows) == 3 and "(3 rows)" in bi.runs_text
    statuses = [re.search(r"\b(succeeded|skipped_duplicate)\b", row).group(1) for row in rows]
    assert statuses == ["skipped_duplicate", "succeeded", "succeeded"]
    assert [row.split()[4] for row in rows][:2] == ["slack", "slack"]
    assert rows[2].split()[4].endswith("daily_sales/2026-07-27.html")


# --------------------------------------------------------------------------- the files


def test_the_duckdb_file_has_every_gold_table_for_bi_tools(bi):
    duckdb = pytest.importorskip("duckdb")
    path = Path(bi.summary["files"]["gold.duckdb"])
    connection = duckdb.connect(str(path), read_only=True)
    try:
        names = [row[0] for row in connection.execute("SELECT table_name FROM duckdb_tables() ORDER BY 1").fetchall()]
        counts = {name: connection.execute(f'SELECT count(*) FROM "{name}"').fetchall()[0][0] for name in GOLD_TABLES}
    finally:
        connection.close()

    assert names == ["_catalog", "_metrics", *GOLD_TABLES]
    assert counts == {name: bi.summary["tables"][f"gold.{name}"]["rows"] for name in GOLD_TABLES}
    assert bi.summary["files"]["index.html"] == str(bi.site / "index.html")


def test_the_rows_of_the_gold_tables_are_the_ones_worked_out_from_the_generated_data(bi):
    dataset = bi.dataset
    kept = [order for order in dataset.orders if order["order_ts"].date() <= FRIDAY]
    days = {(order["restaurant_id"], order["order_ts"].date()) for order in kept}

    assert {name: info["rows"] for name, info in bi.summary["tables"].items()}["gold.gold_daily_sales"] == len(days)
    assert all(info["snapshots"] == 1 for info in bi.summary["tables"].values())


# --------------------------------------------------------------------------- offline, as a program


def test_the_whole_layer_run_as_a_program_opens_no_connection_but_the_one_to_the_stub(tmp_path, network_trap):
    """A proxy that every request would use sees none, and a real Slack address in the environment is not used."""
    environment, connections = network_trap
    environment["LDP_SLACK_WEBHOOK"] = "https://hooks.slack.com/services/T000/B000/not-the-real-one"
    work = tmp_path / "ldp_demo" / "restaurant"

    done = subprocess.run([sys.executable, str(EXAMPLE / "run.py"), "--workdir", str(work), "--layer", "bi"],
                          capture_output=True, text=True, env=environment, cwd=tmp_path)

    assert done.returncode == 0, done.stderr
    assert connections == []  # not one request to a proxy, so dbt, ldp and the walkthrough stayed offline
    assert "The stub got 1 post." in done.stdout and "The stub still has 1 post." in done.stdout
    assert "hooks.slack.com" not in done.stdout + done.stderr
    index = Path("ldp_demo") / "restaurant" / "site" / "index.html"
    assert f"   Open {index} in a browser. It needs no network.\n" in done.stdout
    assert (work / "site" / "index.html").is_file()
