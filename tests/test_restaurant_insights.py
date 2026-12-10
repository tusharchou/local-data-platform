"""The restaurant example's insights, in two parts.

The first part runs the ``insights`` layer, ``run.py --layer insights``, which ``make demo-insights`` runs. The layer
loads the orders and three days of app events, runs the six insights, pins the churn training set and exports it, with
no dbt and no Excel reader and no connection. These tests run it in a temporary folder, with the processes that dbt
would need made to fail, and check everything that it prints against plain Python that works the numbers out again from
the generator's orders and events, so they never compare the layer with itself. They run in every job of CI.

The second part runs the warehouse layer once for the module, with the real dbt, so ``gold.churn_by_month`` is there
and the metric ``churn_rate`` of ``metrics.json`` reads it. Three configs of ``examples/restaurant/insights`` are then
copied into the work folder and run, and their tables are compared with the model, with the metric and with the orders
that dbt kept, which are worked out again in plain Python. Each of these tests is marked ``dbt``, so it skips without
the extra, and the ``dbt`` CI job runs it. ``test_insights_cohorts.py`` and ``test_insights_training.py`` run the same
configs on the generator's orders with no dbt.
"""

import contextlib
import csv
import importlib.util
import io
import re
import shlex
import shutil
import socket
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from local_data_platform import Config, datasets, metrics
from local_data_platform.cli import main
from local_data_platform.insights import template_names
from tests.support import load_example_module
from tests.test_insights_cohorts import churn_expected, retention_expected
from tests.test_insights_events import funnel_expected, replies_expected, same, sessions_expected
from tests.test_insights_training import training_expected

REPO = Path(__file__).resolve().parents[1]
EXAMPLE = REPO / "examples" / "restaurant"
run = load_example_module("restaurant_run_insights", EXAMPLE / "run.py")
generate = run.generate

SECTIONS = ["Load the raw orders", "Load the app events: ldp backfill", "Run the insights: ldp run",
            "Read two answers: ldp query", "Pin the churn training set: ldp datasets pin",
            "Hand the train split to a model: ldp datasets export", "Summary"]
INSIGHTS = {"churn_rate": ("churn", 5, "7 of 7"), "cohort_retention": ("retention", 21, "7 of 7"),
            "churn_training": ("churn_training", 356, "10 of 10"), "app_sessions": ("sessions", 3, "10 of 10"),
            "app_funnel": ("funnel", 5, "8 of 8"), "message_replies": ("reply_rate", 3, "7 of 7")}
"""Each insight of the layer with its template, the rows that it writes and the checks that it passes."""

requires_make = pytest.mark.skipif(shutil.which("make") is None, reason="make is not installed")

# --------------------------------------------------------------------------- the insights layer, with no dbt


def narrated(workdir: Path, **options) -> SimpleNamespace:
    """Run the layer, and return its summary, its work folder and everything that it printed."""
    printed = io.StringIO()
    with contextlib.redirect_stdout(printed):
        whole = run.run_restaurant(workdir, layer="insights", **options)
    return SimpleNamespace(summary=whole["insights"], whole=whole, workdir=Path(whole["workdir"]),
                           text=printed.getvalue())


def squeezed(text: str) -> list[str]:
    """The lines of ``text`` with each run of spaces made one space, so that a table is read by its cells."""
    return [" ".join(line.split()) for line in text.splitlines()]


@pytest.fixture(scope="module")
def dataset():
    return generate.generate()


@pytest.fixture(scope="module")
def orders(dataset):
    """``(customer_id, order_ts)`` of the orders of both batches, January to July, which is what the layer loads."""
    return [(order["customer_id"], order["order_ts"]) for batch in ("batch1", "batch2")
            for order in dataset.batch_orders(batch)]


@pytest.fixture(scope="module")
def events(dataset):
    """The app events that arrived on 1 to 3 August, which are the three files that the layer loads."""
    days = set(generate.EVENT_DAYS[:3])
    return [event for event in dataset.app_events() if event["received_at"].date() in days]


@pytest.fixture(scope="module")
def expected(orders, events):
    """The SQL that reads each insight and the rows that plain Python gives for it, from the orders and the events."""
    steps = list(generate.FUNNEL)
    return {
        "churn_rate": ("SELECT * FROM churn_rate ORDER BY period", churn_expected(orders, "month")),
        "cohort_retention": ("SELECT * FROM cohort_retention ORDER BY cohort, periods_since",
                             retention_expected(orders, "month")),
        "churn_training": ("SELECT * FROM churn_training ORDER BY as_of, entity", training_expected(orders, "month")),
        "app_sessions": ("SELECT * FROM app_sessions ORDER BY period", sessions_expected(events, "day", 30, steps)),
        "app_funnel": ("SELECT * FROM app_funnel ORDER BY period, step", funnel_expected(events, steps, "month")),
        "message_replies": ("SELECT * FROM message_replies ORDER BY period",
                            replies_expected(events, 1440, "day", "message_received", "message_replied"))}


@pytest.fixture(scope="module")
def layer(tmp_path_factory):
    """One run of the layer, with dbt and every other process made to fail, so that it proves that it needs neither."""
    def refuse(*arguments, **options):
        raise AssertionError("the insights layer started a process")

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(run, "dbt_build", refuse)
        patch.setattr(subprocess, "run", refuse)
        patch.setattr(subprocess, "Popen", refuse)
        return narrated(tmp_path_factory.mktemp("restaurant_insights_layer") / "work")


def test_the_layer_tells_its_story_in_seven_sections_and_needs_no_dbt_and_no_process(layer):
    headings = re.findall(r"^== (\d+)\. (.+)$", layer.text, flags=re.MULTILINE)

    assert headings == [(str(number), title) for number, title in enumerate(SECTIONS, 1)]
    assert layer.text.startswith(
        "Restaurant chain -> insights on the orders and the app events, and a training set, in ")
    assert set(layer.whole) == {"workdir", "layer", "seed", "insights", "duration_s"}
    assert layer.whole["layer"] == "insights"
    assert [name for name in layer.whole if name in run.LAYERS] == ["insights"], "no other layer ran first"


def test_the_six_insights_of_the_layer_are_the_six_configs_of_the_example_with_the_templates_that_they_name():
    configs = sorted(path.stem for path in (EXAMPLE / "insights").glob("*.json"))

    assert sorted(name for name, _ in run.INSIGHTS) == configs == sorted(INSIGHTS)
    for name, template in run.INSIGHTS:
        source = Config.from_json(EXAMPLE / "insights" / f"{name}.json").source
        assert source["insight"]["template"] == template == INSIGHTS[name][0]
    assert [name for name, _ in run.INSIGHTS[:3]] == ["churn_rate", "cohort_retention", "churn_training"]


def test_the_sentences_that_quote_a_parameter_or_a_count_say_what_the_configs_and_the_templates_say(layer):
    flat = " ".join(layer.text.split())
    params = {name: Config.from_json(EXAMPLE / "insights" / f"{name}.json").source["insight"]["params"]
              for name, _ in run.INSIGHTS}

    assert params["app_sessions"]["gap_minutes"] == 30
    assert "where a session ends after 30 minutes without an event" in flat
    assert params["message_replies"]["within_minutes"] == 24 * 60
    assert "message_replies counts the messages that were answered within a day." in flat
    assert params["churn_training"]["test_percent"] == 20
    assert "split is test for 20 of every 100 customers, chosen by a hash of a seed and the customer id" in flat
    assert len(template_names()) == 7
    assert "ldp insights list shows the seven templates" in flat


def test_the_orders_are_the_853_of_both_batches_and_pass_their_seven_checks(layer, orders):
    assert len(orders) == 853 == layer.summary["raw_rows"]["raw.orders"]
    assert "raw.orders 853 7 passed" in squeezed(layer.text)
    assert len({customer for customer, _ in orders}) == 143


def test_three_days_of_events_are_three_windows_and_the_second_sent_again_is_skipped(layer, events):
    folder = layer.workdir / "landing" / "events"
    files = sorted(folder.glob("*.jsonl"))
    flat = " ".join(layer.text.split())
    summary = layer.summary["events"]

    assert [path.name for path in files] == ["events_2026-08-01.jsonl", "events_2026-08-02.jsonl",
                                             "events_2026-08-03.jsonl"], "the layer writes the three days that it loads"
    assert sum(len(path.read_text().splitlines()) for path in files) == len(events) == 479
    assert summary["days"] == ["2026-08-01", "2026-08-02", "2026-08-03"]
    assert summary["first"] == {"published": 3, "skipped": 0, "blocked": 0, "failed": 0}
    assert summary["replay"] == {"day": "2026-08-02", "published": 0, "skipped": 1, "blocked": 0, "failed": 0}
    assert (summary["rows"], summary["different"]) == (479, len({event["event_id"] for event in events})) == (479, 465)
    printed = squeezed(layer.text)
    for number, (start, end) in enumerate((("01", "02"), ("02", "03"), ("03", "04")), 1):
        assert f"[{number}/3] 2026-08-{start}T00:00:00Z/2026-08-{end}T00:00:00Z published" in printed
    assert re.search(r"backfill app_events: 3 published, 0 skipped, 0 blocked, 0 failed in \S+s\. Events: ", flat)
    assert re.search(r"backfill app_events: 0 published, 1 skipped, 0 blocked, 0 failed in \S+s\. Events: ", flat)
    assert "rows events" in printed and "479 465" in printed
    assert "The files hold 479 lines of 465 different events, because the app sent 14 of them twice." in flat
    assert ("A collector that is not sure that a file arrived sends it again. A window is published once, so asking "
            "for 2 August again finds it, and writes nothing.") in flat


@pytest.mark.parametrize("name", list(INSIGHTS))
def test_each_insight_wrote_the_rows_that_plain_python_gives_and_passed_all_its_checks(layer, expected, name):
    template, rows, checks = INSIGHTS[name]
    sql, want = expected[name]

    got = run.lake_rows(layer.workdir / "insights" / f"{name}.json", sql)

    same(got, want)
    assert len(got) == rows
    assert layer.summary["insights"][name] == {"template": template, "rows": rows, "checks": checks}
    assert re.search(rf"^ +{name}: read {rows} rows, wrote {rows} rows in \S+s \(quality: {checks} checks passed\)$",
                     layer.text, flags=re.MULTILINE)
    assert f"target gold.{name}: overwrite, 0 -> {rows} rows, snapshot " in layer.text


def test_the_churn_that_the_layer_prints_is_the_five_months_before_the_latest_one(layer, expected):
    printed = squeezed(layer.text)
    _, want = expected["churn_rate"]

    assert [row["period"].isoformat() for row in want] == [
        "2026-02-01", "2026-03-01", "2026-04-01", "2026-05-01", "2026-06-01"]
    for row in want:
        cells = [row["period"].isoformat(), row["entities_at_start"], row["churned"], f"{row['churn_rate']:.6f}",
                 row["active_entities"]]
        assert " ".join(str(cell) for cell in cells) in printed
    assert layer.summary["churn"] == want
    assert "July has no row in churn_rate, because later orders can still change the latest month." in " ".join(
        layer.text.split())


def test_the_funnel_that_the_layer_prints_goes_from_89_sessions_that_opened_the_app_to_13_that_ordered(layer, expected):
    printed = squeezed(layer.text)
    _, want = expected["app_funnel"]

    assert [row["sessions"] for row in want] == [89, 51, 28, 17, 13]
    assert [row["entities"] for row in want] == [69, 41, 22, 14, 11]
    for row in want:
        cells = [row["step"], row["step_name"], row["sessions"], row["entities"], f"{round(row['from_previous'], 3):g}",
                 f"{round(row['from_first'], 3):g}"]
        assert " ".join(str(cell) for cell in cells) in printed
    assert layer.summary["funnel"][-1]["sessions"] == 13
    assert "Of the 89 sessions of the three days that opened the app, 13 placed an order." in " ".join(
        layer.text.split())


def test_the_training_set_is_split_by_customer_and_the_two_splits_are_pinned_as_they_are(layer, expected):
    _, training = expected["churn_training"]
    split = {name: [row for row in training if row["split"] == name] for name in ("train", "test")}
    printed = squeezed(layer.text)
    warehouse = layer.workdir / "warehouse"

    counts = {name: (len({row["entity"] for row in rows}), len(rows), sum(row["churned"] for row in rows))
              for name, rows in split.items()}
    assert counts == {"test": (27, 79, 25), "train": (99, 277, 78)}
    assert not {row["entity"] for row in split["train"]} & {row["entity"] for row in split["test"]}
    assert "split customers rows churned" in printed and "test 27 79 25" in printed and "train 99 277 78" in printed
    assert printed.index("split customers rows churned") < printed.index("test 27 79 25") < printed.index(
        "train 99 277 78"), "ORDER BY split"
    assert layer.summary["pins"] == {"churn_train": {"version": 1, "rows": 277},
                                     "churn_test": {"version": 1, "rows": 79}}
    for name, part in (("churn_train", "train"), ("churn_test", "test")):
        version = datasets.get_version(f"{name}@v1", warehouse=warehouse)
        assert (version.version, version.row_count, version.row_filter) == (1, len(split[part]), f"split = '{part}'")
        loaded = sorted(datasets.load(version).to_pylist(), key=lambda row: (row["as_of"], row["entity"]))
        same(loaded, split[part])
        assert f"Pinned {name}@v1: {len(split[part])} rows of gold.churn_training at snapshot " in layer.text


def test_the_csv_is_the_train_split_with_a_header_and_one_line_for_each_of_its_277_rows(layer, expected):
    _, training = expected["churn_training"]
    want = [row for row in training if row["split"] == "train"]
    path = layer.workdir / "out" / "churn_train.csv"
    with path.open(newline="") as handle:
        got = list(csv.DictReader(handle))
    lines = path.read_text().splitlines()

    assert list(got[0]) == list(want[0]) == [
        "as_of", "entity", "events_last_period", "events_total", "active_periods", "periods_since_first",
        "days_since_last_event", "split", "churned"]
    assert len(got) == len(want) == 277 == len(lines) - 1 == layer.summary["export"]["rows"]
    assert sorted(({key: str(value) for key, value in row.items()} for row in want),
                  key=lambda row: (row["as_of"], row["entity"])) == sorted(
        got, key=lambda row: (row["as_of"], row["entity"]))
    assert {row["split"] for row in got} == {"train"}
    printed = layer.text.splitlines()
    assert (f"   {run.shown(path)} has a header and 277 lines, one for each row of the train split. "
            f"The first three:") in printed
    first = [index for index, line in enumerate(printed) if line.endswith("The first three:")][0]
    assert [line[5:] for line in printed[first + 1:first + 5]] == lines[:4]
    assert "Exported churn_train@v1 (277 rows, snapshot " in layer.text


def test_the_summary_table_lists_the_two_raw_tables_and_the_six_insights_with_their_rows(layer):
    tables = layer.summary["tables"]

    assert {name: info["rows"] for name, info in tables.items()} == {
        "raw.orders": 853, "raw.app_events": 479, "gold.churn_rate": 5, "gold.cohort_retention": 21,
        "gold.churn_training": 356, "gold.app_sessions": 3, "gold.app_funnel": 5, "gold.message_replies": 3}
    assert tables["raw.orders"]["snapshots"] == 2, "one for each batch"
    printed = squeezed(layer.text)
    for name, info in tables.items():
        assert f"{name} {info['rows']} {info['snapshots']}" in printed
    assert "ldp insights show funnel" in printed
    assert "ldp datasets list --warehouse " + run.shown(layer.workdir / "warehouse") in layer.text
    assert layer.text.rstrip().endswith(
        'The notebook needs the notebook extra: pip install "local-data-platform[notebook]"')


def test_the_commands_that_the_layer_suggests_next_run_and_say_what_they_were_suggested_for(layer):
    lines = layer.text.splitlines()
    start = next(index for index, line in enumerate(lines) if line.endswith("Try these next:"))
    suggested = [shlex.split(line) for line in lines[start + 1:] if line.startswith("     ")]
    commands = [words[1:] for words in suggested if words[0] == "ldp"]
    printed = {}

    assert [words[0] for words in suggested] == ["ldp", "ldp", "ldp", "ldp", "python"]
    assert [words[:2] for words in commands] == [
        ["profile", commands[0][1]], ["insights", "show"], ["insights", "render"], ["datasets", "list"]]
    for words in commands:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            status = main(words)
        assert status == 0, (words, err.getvalue())
        printed[tuple(words[:2])] = out.getvalue()
    assert commands[0][2:] == ["--dataset", "churn_train@v1"]
    assert printed[("profile", commands[0][1])].startswith("Profile of dataset churn_train@v1, 277 rows, 9 columns")
    assert "How many sessions reached each step" in printed[("insights", "show")]
    assert "WITH funnel_log AS" in printed[("insights", "render")]
    assert "churn_test 1 gold.churn_training" in " ".join(printed[("datasets", "list")].split())


def test_the_table_of_the_readme_of_the_example_has_the_numbers_that_the_layer_prints(layer):
    readme = (EXAMPLE / "README.md").read_text()
    section = readme.split("\n## The insights layer\n", 1)[1].split("\n## ", 1)[0]
    summary, end = layer.summary, generate.BATCH2_END
    events, funnel = summary["events"], summary["funnel"]
    split = {row["split"]: row for row in summary["split"]}
    names = [name for name, _ in run.INSIGHTS]
    quoted = ", ".join(f"`{name}`" for name in names[:-1]) + f" and `{names[-1]}`"
    days = events["days"]

    assert (f"{end:%A}", end.day, f"{end:%B}") == ("Friday", 31, "July")
    assert summary["tables"]["raw.orders"]["snapshots"] == 2 and len(days) == 3, "two batches, and three windows"
    assert [summary["pins"][name]["version"] for name in ("churn_train", "churn_test")] == [1, 1]
    first, last, again = int(days[0][-2:]), int(days[-1][-2:]), int(events["replay"]["day"][-2:])
    train, test = split["train"], split["test"]
    for words in (
            f"| 1. The raw orders | The orders to the end of July, which is {end:%A} {end.day} July, load in two "
            f"batches into `raw.orders`, {summary['raw_rows']['raw.orders']} rows |",
            f"| 2. The app events | `ldp backfill` loads the events of {first} to {last} August as three windows. "
            f"Asking for {again} August again finds the window published and writes nothing. The table holds "
            f"{events['rows']} lines of {events['different']} different events |",
            f"| 3. Six insights | `ldp run` makes {quoted} in the `gold` namespace, each with its contract and its "
            "checks |",
            f"| 4. Two answers | `ldp query` reads the churn of each month and the funnel of the three days. "
            f"{funnel[0]['sessions']} sessions opened the app and {funnel[-1]['sessions']} of them placed an order | |",
            f"| 5. The training set | `ldp datasets pin` keeps the train split, {train['rows']} rows of "
            f"{train['customers']} customers, as `churn_train@v1`, and the test split, {test['rows']} rows of "
            f"{test['customers']} customers, as `churn_test@v1` |",
            f"| 6. A file for a model | `ldp datasets export` writes `churn_train@v1` as a CSV file with a header "
            f"and {summary['export']['rows']} lines | `out/churn_train.csv` |"):
        assert words in section, words
    assert len(names) == 6 and events["first"]["published"] == 3, "six insights, and three windows"
    # The sentence above the table says what the layer needs, and what it does without it.
    assert ("needs the `duckdb` extra and no other, because the insights read the raw tables, so it has no dbt step "
            "and no Excel file,\nand without DuckDB it prints the install command and exits with 1.") in section


def test_a_second_run_in_the_same_folder_clears_the_first_and_gives_the_same_numbers(tmp_path):
    first = narrated(tmp_path / "work")
    again = narrated(tmp_path / "work")

    assert again.workdir == first.workdir
    for key in ("raw_rows", "events", "insights", "churn", "funnel", "split", "pins", "export"):
        assert again.summary[key] == first.summary[key], key
    assert {name: info["rows"] for name, info in again.summary["tables"].items()} == {
        name: info["rows"] for name, info in first.summary["tables"].items()}
    assert [info["snapshots"] for info in again.summary["tables"].values()] == [
        info["snapshots"] for info in first.summary["tables"].values()], "the old tables were cleared, not added to"


def test_the_other_layers_copy_neither_the_insights_nor_the_events_and_the_next_run_clears_both(tmp_path):
    work = run.prepare_workdir(tmp_path / "work")
    (work / "insights").mkdir()
    (work / "events").mkdir()
    (work / "insights" / "old.json").write_text("{}")

    again = run.prepare_workdir(work)

    assert not (work / "insights").exists() and not (again / "events").exists()
    assert {"insights", "events"} <= set(run.WORKDIR_FOLDERS)
    assert run.LAYER_NEEDS["insights"] == ()


def test_the_layer_opens_no_connection(tmp_path, monkeypatch):
    def refuse(self, address):
        raise AssertionError(f"the layer opened a connection to {address}")

    monkeypatch.setattr(socket.socket, "connect", refuse)

    result = narrated(tmp_path / "work")

    assert result.summary["pins"]["churn_train"]["rows"] == 277


def test_without_duckdb_the_layer_says_so_and_exits_with_1_and_leaves_the_folder_alone(tmp_path, monkeypatch, capsys):
    find_spec = importlib.util.find_spec
    monkeypatch.setattr(importlib.util, "find_spec",
                        lambda name, *rest: None if name == "duckdb" else find_spec(name, *rest))

    status = run.main(["--workdir", str(tmp_path / "work"), "--layer", "insights"])

    captured = capsys.readouterr()
    assert status == 1 and captured.out == ""
    assert captured.err.strip() == ("error: The insights layer of the restaurant example needs the duckdb extra. "
                                    'Install with: pip install "local-data-platform[duckdb]"')
    assert not (tmp_path / "work").exists()


def test_run_as_a_program_with_quiet_it_prints_one_line_and_opens_no_connection(tmp_path, network_trap):
    environment, connections = network_trap
    environment = {**environment, "HOME": str(tmp_path / "home")}
    (tmp_path / "home").mkdir()

    done = subprocess.run([sys.executable, str(EXAMPLE / "run.py"), "--workdir", str(tmp_path / "work"), "--layer",
                           "insights", "--quiet"], cwd=tmp_path, env=environment, capture_output=True, text=True,
                          timeout=300)

    assert done.returncode == 0, done.stderr
    assert connections == []  # not one request to a proxy
    [line] = done.stdout.splitlines()
    assert re.fullmatch(r"restaurant: \{.*\} in [\d.]+s", line)
    assert "'raw.orders': {'rows': 853, 'snapshots': 2}" in line
    assert "'gold.churn_training': {'rows': 356, 'snapshots': 1}" in line


def test_the_help_of_the_program_names_the_layer_and_the_layers_are_in_order(capsys):
    with pytest.raises(SystemExit):
        run.main(["--help"])

    assert "insights" in capsys.readouterr().out
    assert run.LAYERS[-1] == "insights"


# --------------------------------------------------------------------------- the Makefile


def test_the_makefile_has_the_demo_insights_target_and_demo_all_runs_it_with_no_condition():
    makefile = (REPO / "Makefile").read_text()
    demo_all = makefile.split("\ndemo-all:", 1)[1].split("\n\n", 1)[0]

    assert any(re.search(r'echo "  demo-insights +Run the restaurant example\'s insights layer', line)
               for line in makefile.splitlines())
    assert "demo-insights" in makefile.split(".PHONY:", 1)[1].split("\n\n", 1)[0]
    assert "demo-insights: $(DEMO_CONFIG)" in makefile
    assert "--layer insights" in makefile.split("\ndemo-insights:", 1)[1].split("\n\n", 1)[0]
    assert "\t$(MAKE) demo-insights\n" in demo_all, "it needs only duckdb, so it runs with or without dbt"
    assert "demo-monitor and demo-insights, plus demo-warehouse" in makefile


@requires_make
def test_make_demo_insights_runs_the_layer_into_the_work_folder_of_the_example():
    dry_run = subprocess.run(["make", "--no-print-directory", "-n", "demo-insights", "PY=python"], cwd=REPO,
                             capture_output=True, text=True, timeout=120)

    assert dry_run.returncode == 0, dry_run.stderr
    assert "python examples/restaurant/run.py --workdir ldp_demo/restaurant --layer insights" in dry_run.stdout


# --------------------------------------------------------------------------- the dbt part

@pytest.fixture(scope="module")
def mart(tmp_path_factory):
    """One run of the warehouse layer with the three insights run on top of it."""
    workdir = tmp_path_factory.mktemp("restaurant_insights") / "work"
    with contextlib.redirect_stdout(io.StringIO()):
        whole = run.run_restaurant(workdir)
        root = Path(whole["workdir"])
        shutil.copytree(EXAMPLE / "insights", root / "insights")
        codes = [main(["run", str(root / "insights" / f"{name}.json")])
                 for name in ("churn_rate", "cohort_retention", "churn_training")]
    assert codes == [0, 0, 0]
    return SimpleNamespace(root=root, config=root / "config", lake=[root / "config", root / "insights"])


def rows(mart, sql: str) -> list[dict]:
    """Run SQL over the tables of the configs and of the insights, which sit in a folder of their own."""
    return run.lake_rows(mart.lake, sql)


def orders_dbt_kept(mart) -> list[tuple]:
    """``(customer_id, order_ts)`` of every row of ``silver.fct_orders``, the table that the model reads."""
    kept = rows(mart, "SELECT customer_id, order_ts FROM silver.fct_orders")
    return [(row["customer_id"], row["order_ts"]) for row in kept]


@pytest.mark.dbt
def test_the_churn_insight_gives_the_numbers_of_the_model_and_the_metric_for_every_complete_month(mart):
    model = {row["month"]: row for row in rows(mart, "SELECT * FROM gold.churn_by_month")}
    metric = {row["month"]: row for row in
              metrics.query(mart.config, "churn_rate,active_customers", grain="month").to_pylist()}
    insight = {row["period"]: row for row in rows(mart, "SELECT * FROM gold.churn_rate")}

    months = sorted(model)
    assert sorted(insight) == months[:-1] and len(insight) == 5  # the insight leaves out July, which the model keeps
    for month, row in insight.items():
        assert (row["entities_at_start"], row["churned"], row["churn_rate"], row["active_entities"]) == (
            model[month]["customers_at_start"], model[month]["churned"], model[month]["churn_rate"],
            model[month]["active_customers"])
        assert (metric[month]["churn_rate"], metric[month]["active_customers"]) == (row["churn_rate"],
                                                                                    row["active_entities"])


@pytest.mark.dbt
def test_the_churn_insight_is_what_plain_python_gives_for_the_orders_that_dbt_kept(mart):
    got = rows(mart, "SELECT * FROM gold.churn_rate ORDER BY period")

    assert got == churn_expected(orders_dbt_kept(mart), "month") and len(got) == 5


@pytest.mark.dbt
def test_the_retention_insight_is_what_plain_python_gives_for_the_orders_that_dbt_kept(mart):
    got = rows(mart, "SELECT * FROM gold.cohort_retention ORDER BY cohort, periods_since")

    assert got == retention_expected(orders_dbt_kept(mart), "month")
    assert {row["cohort"].month for row in got} == {1, 2, 3, 4, 5, 6} and max(row["periods_since"] for row in got) == 5


@pytest.mark.dbt
def test_the_training_set_has_a_row_for_each_customer_that_the_model_counts_at_the_start_of_a_month(mart):
    model = {row["month"]: row for row in rows(mart, "SELECT * FROM gold.churn_by_month")}
    got = rows(mart, "SELECT as_of, count(*) AS customers, sum(churned) AS churned FROM gold.churn_training "
                     "GROUP BY as_of ORDER BY as_of")

    assert [row["as_of"] for row in got] == sorted(model)[:-1] and len(got) == 5  # the model keeps July, the set not
    for row in got:
        assert (row["customers"], row["churned"]) == (model[row["as_of"]]["customers_at_start"],
                                                      model[row["as_of"]]["churned"])


@pytest.mark.dbt
def test_the_training_set_is_what_plain_python_gives_for_the_orders_that_dbt_kept(mart):
    got = rows(mart, "SELECT * FROM gold.churn_training ORDER BY as_of, entity")

    assert got == training_expected(orders_dbt_kept(mart), "month") and len(got) == 356
    assert {row["split"] for row in got} == {"train", "test"} and sum(row["churned"] for row in got) == 103


@pytest.mark.dbt
def test_the_late_orders_of_batch_2_are_in_the_june_row_of_both_the_insight_and_the_model(mart):
    june = next(row for row in rows(mart, "SELECT * FROM gold.churn_rate") if row["period"].month == 6)
    model = next(row for row in rows(mart, "SELECT * FROM gold.churn_by_month") if row["month"].month == 6)

    assert june["churned"] == model["churned"] and june["active_entities"] == model["active_customers"]
