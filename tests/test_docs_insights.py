"""The insights guide, ``docs/insights.md``, is tested: every command and block of it runs, in order, offline.

The page runs from the root of a clone of the repo. The test gives it a folder that holds the restaurant example and
nothing else, so a command that needs a file that the page did not say to create fails here, as it would for a reader.
The run needs the duckdb extra and no dbt, so it runs in every job of CI. Part 8 opens the churn notebook, which needs
marimo, so the test runs the notebook of the page as a script where marimo is installed, and checks what it prints
against the page. Where marimo is not installed that one block is left alone, and the test says so.

The other tests read the page, the contract, the changelog, the nav and the links. The numbers that the page shows are
worked out again in plain Python from the generator's orders and events, so they are never compared with the code that
printed them, and each message that the page quotes in When something goes wrong is made by the real command.
"""

import ast
import contextlib
import datetime as dt
import decimal
import hashlib
import importlib
import importlib.util
import io
import json
import re
import shutil
import sys
import tomllib
import unicodedata
from collections import defaultdict
from pathlib import Path
from types import SimpleNamespace

import pytest

from local_data_platform.cli import main
from local_data_platform.insights import get_template, template_names
from tests.docs_runner import parse_blocks, run_page
from tests.support import load_example_module

REPO_ROOT = Path(__file__).resolve().parents[1]
DOCS = REPO_ROOT / "docs"
GUIDE = DOCS / "insights.md"
CONTRACT = DOCS / "design" / "v0_1_7.md"
EXAMPLE = REPO_ROOT / "examples" / "restaurant"
SOURCE = REPO_ROOT / "src" / "local_data_platform"

NOTEBOOK_SKIP = "it needs the notebook extra, and the test of this page runs it where marimo is installed"
JUPYTER_SKIP = "it installs two packages, writes a copy and opens a browser, and a test run does none of them"
# The blocks that the run leaves alone, and why. A skipped block is a block that nothing tests, so a new one is a
# decision, and it is made here.
SKIPPED = {
    "it installs the package, and this run already has it",
    "it installs the notebook extra, and a test run installs nothing",
    "it opens a window of your browser",
    JUPYTER_SKIP,
    NOTEBOOK_SKIP,
}

TEMPLATES = ["activity", "churn", "churn_training", "funnel", "reply_rate", "retention", "sessions"]

# The pages that this item wrote or changed, whose links and anchors are checked.
PAGES = [GUIDE, CONTRACT, DOCS / "api.md", DOCS / "index.md", DOCS / "quickstart.md", REPO_ROOT / "README.md",
         EXAMPLE / "README.md"]

requires_duckdb = pytest.mark.skipif(importlib.util.find_spec("duckdb") is None, reason="the duckdb extra is missing")
generate = load_example_module("restaurant_generate_for_the_insights_guide", EXAMPLE / "generate.py")


def outside_code(text: str) -> list[str]:
    """The lines of a page that are not in a fenced block."""
    lines, fenced = [], False
    for line in text.splitlines():
        if re.match(r"^\s*(```|~~~)", line):
            fenced = not fenced
        elif not fenced:
            lines.append(line)
    return lines


def inside_code(text: str) -> set[str]:
    """The lines in the fenced blocks of a page, each with its runs of spaces made one space."""
    lines, fenced = set(), False
    for line in text.splitlines():
        if re.match(r"^\s*(```|~~~)", line):
            fenced = not fenced
        elif fenced:
            lines.add(" ".join(line.split()))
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


def rounded(value: float, digits: int) -> float:
    """``value`` rounded half away from zero, as DuckDB's ``round`` does, where Python's ``round`` goes to even."""
    step = decimal.Decimal(1).scaleb(-digits)
    return float(decimal.Decimal(repr(value)).quantize(step, rounding=decimal.ROUND_HALF_UP))


def section(text: str, heading: str) -> str:
    """The text of the ``## heading`` of a page, up to the next ``## `` heading."""
    return text.split(f"\n## {heading}\n", 1)[1].split("\n## ", 1)[0]


# --------------------------------------------------------------------------- the run


def page_to_run(folder: Path) -> tuple[Path, set[str]]:
    """The page to run and the reasons that its blocks are skipped.

    Where marimo is installed, the block of Part 8 that runs the notebook as a script is not skipped, so the runner
    runs it in its place and checks what it prints. It is a copy of the page with that one marker taken out.
    """
    if importlib.util.find_spec("marimo") is None:
        return GUIDE, set(SKIPPED)
    marker = f"<!-- docs-runner: skip {NOTEBOOK_SKIP} -->\n"
    text = GUIDE.read_text()
    assert text.count(marker) == 1
    folder.mkdir(parents=True)
    copy = folder / GUIDE.name
    copy.write_text(text.replace(marker, ""))
    return copy, SKIPPED - {NOTEBOOK_SKIP}


@requires_duckdb
def test_every_block_of_the_guide_runs_offline_and_leaves_the_files_it_describes(tmp_path, network_trap):
    environment, connections = network_trap
    shutil.copytree(EXAMPLE, tmp_path / "examples" / "restaurant",
                    ignore=shutil.ignore_patterns("data", "target", "logs", "__pycache__", ".ldp"))
    page, skipped = page_to_run(tmp_path / "page")
    project = tmp_path / "ldp_demo" / "insights"
    runnable = [block for block in parse_blocks(GUIDE) if block.language in ("bash", "python") and not block.skip]

    run = run_page(page, tmp_path, env=environment, timeout=900)

    assert connections == []  # not one request to a proxy, so ldp stayed offline
    assert {block.skip for block in run.skipped} == skipped
    assert len(run.blocks) == len(runnable) + (0 if skipped == SKIPPED else 1)
    assert len(runnable) >= 30
    # Part 2 to 9: the folders that the guide says it makes.
    assert {path.name for path in project.iterdir()} == {"config", "events", "exports", "insights", "landing", "out",
                                                         "warehouse"}
    # Make the data: the files that the table of the guide names, with the six more of each kind of day file.
    exports, landing = project / "exports", project / "landing" / "events"
    assert (exports / "orders_batch1.csv").is_file() and (exports / "orders_batch2.csv").is_file()
    assert [path.name for path in sorted(exports.glob("orders_2026-08-0?.csv"))] == [
        f"orders_{day}.csv" for day in generate.EVENT_DAYS]
    assert [path.name for path in sorted(landing.glob("events_*.jsonl"))] == [
        f"events_{day}.jsonl" for day in generate.EVENT_DAYS]
    # Part 6: the file that a model reads has the 277 rows of the first run, whatever the table holds now.
    exported = (project / "out" / "churn_train.csv").read_text().splitlines()
    assert len(exported) == 1 + 277 and exported[0].startswith('"as_of","entity"')
    for name in ("churn_train", "churn_test"):
        versions = sorted(path.name for path in (project / "warehouse" / ".ldp" / "datasets" / name).iterdir())
        assert versions == ["v000001.json"], "a pin is made once, and a later run of the insight does not make another"
    # Part 9: the config that the page writes is the config of the churn with a new name, template and grain.
    written = json.loads((project / "insights" / "weekly_activity.json").read_text())
    insight = written["metadata"]["insight"]
    shape = (written["identifier"], insight["template"], insight["params"]["grain"], insight["params"]["entity"])
    assert shape == ("weekly_activity", "activity", "week", "customer_id")
    # Part 9: the whole story with one command, which is what make demo-insights runs.
    layer = tmp_path / "ldp_demo" / "restaurant"
    assert len((layer / "out" / "churn_train.csv").read_text().splitlines()) == 1 + 277
    assert sorted(path.name for path in (layer / "insights").glob("*.json")) == [
        "app_funnel.json", "app_sessions.json", "churn_rate.json", "churn_training.json", "cohort_retention.json",
        "message_replies.json"]


def test_the_page_names_the_command_that_make_demo_insights_runs():
    text = GUIDE.read_text()
    makefile = (REPO_ROOT / "Makefile").read_text()
    demo = re.search(r"^demo-insights:.*\n\t(.+)$", makefile, flags=re.MULTILINE).group(1)

    assert demo == "$(PY) examples/restaurant/run.py --workdir $(WAREHOUSE_DIR) --layer insights"
    assert re.search(r"^WAREHOUSE_DIR \?= \$\(DEMO_DIR\)/restaurant$", makefile, flags=re.MULTILINE)
    assert re.search(r"^DEMO_DIR \?= ldp_demo$", makefile, flags=re.MULTILINE)
    assert "python examples/restaurant/run.py --workdir ldp_demo/restaurant --layer insights\n" in text
    assert "`make demo-insights` runs it, and `make demo-all` runs it with the other demos" in text


def test_the_guide_gives_the_jupyter_steps_and_says_what_jupyter_cannot_draw():
    text = GUIDE.read_text()
    flat = " ".join(section(text, "Part 8. Open it in a notebook").split())
    [block] = [block for block in parse_blocks(GUIDE) if "jupyter lab" in block.code]
    makefile = (REPO_ROOT / "Makefile").read_text()
    notebook = re.search(r"^CHURN_NOTEBOOK \?= (\S+)$", makefile, flags=re.MULTILINE).group(1)
    recipe = re.search(r"^notebook-ipynb:\n(?:\t.*\n)+", makefile, flags=re.MULTILINE).group(0).splitlines()[-1]
    extra = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text())["project"]["optional-dependencies"]["notebook"]
    code = (EXAMPLE / "notebooks" / "churn.py").read_text()
    assigned = {target.id: ast.get_source_segment(code, node.value) for node in ast.walk(ast.parse(code))
                if isinstance(node, ast.Assign) for target in node.targets if isinstance(target, ast.Name)}

    # The command of the guide is the one of the target, from the folder of the guide, which is where the target writes.
    assert recipe == "\t$(PY) -m marimo export ipynb $(CHURN_NOTEBOOK) -o $(WAREHOUSE_DIR)/churn.ipynb -f"
    assert block.skip == JUPYTER_SKIP
    assert block.code.splitlines() == ["pip install nbformat jupyterlab",
                                       f"marimo export ipynb ../../{notebook} -o churn.ipynb -f",
                                       "jupyter lab churn.ipynb"]
    assert (REPO_ROOT / notebook).is_file() and "cd ldp_demo/insights\n" in text
    assert "`make notebook-ipynb WAREHOUSE_DIR=ldp_demo/insights` does the same" in flat
    # nbformat is not in the extra, and the names that the page says are there are the names that the notebook has.
    assert not [name for name in extra if re.match(r"(nbformat|jupyter)", name)]
    assert "It needs nbformat, which the `notebook` extra does not install" in flat
    for name in ("churn_rows", "cohort_rows", "churn_chart", "cohort_chart", "candidates_chart"):
        assert f"`{name}`" in flat and name in assigned, name
    assert all(".to_pylist()" in assigned[name] for name in ("churn_rows", "cohort_rows")), "lists of rows"
    assert all(".mark_" in assigned[name] and ".encode(" in assigned[name]
               for name in ("churn_chart", "cohort_chart", "candidates_chart")), "Altair charts"
    for sentence in (
            "`marimo export ipynb` writes a copy of it, with its cells in the order that marimo runs them and no "
            "outputs.",
            "and `-f` replaces a copy that is already there.",
            "The copy is of the file as it is when the command runs, so run the command again after a change.",
            "The copy names no kernel, so choose the Python of the environment that has the `notebook` extra, and run "
            "all the cells.",
            "A kernel starts in the folder of its notebook, which is the project, so the notebook finds it with no "
            "`--workdir`, and it prints the same lines as the script.",
            "The tables, the stacks that hold a chart and a table, and the slider show as empty cells, because the "
            "page of marimo is what draws them.",
            "in `churn_rows` and `cohort_rows`, which are lists of rows, and in `churn_chart`, `cohort_chart` and "
            "`candidates_chart`, which are Altair charts that Jupyter draws when a cell ends with the name of one."):
        assert sentence in flat, sentence


# --------------------------------------------------------------------------- the numbers


def reference() -> SimpleNamespace:
    """The plain Python answers of the insights, which live in the tests of the templates and need the duckdb extra."""
    cohorts = importlib.import_module("tests.test_insights_cohorts")
    events = importlib.import_module("tests.test_insights_events")
    training = importlib.import_module("tests.test_insights_training")
    return SimpleNamespace(churn=cohorts.churn_expected, retention=cohorts.retention_expected,
                           sessions=events.sessions_expected, funnel=events.funnel_expected,
                           replies=events.replies_expected, training=training.training_expected)


def worked() -> dict:
    """What the generator holds that the page shows, worked out as the page's own numbers need."""
    dataset = generate.generate()
    orders = [(order["customer_id"], order["order_ts"]) for batch in ("batch1", "batch2")
              for order in dataset.batch_orders(batch)]
    days = set(generate.EVENT_DAYS[:3])
    events = [event for event in dataset.app_events() if event["received_at"].date() in days]
    return {"dataset": dataset, "orders": orders, "events": events,
            "august": [(order["customer_id"], order["order_ts"]) for order in dataset.batch_orders("2026-08-01")]}


def insight_params(name: str) -> dict:
    """The parameters of the insight that the config of the restaurant example with that name runs."""
    return json.loads((EXAMPLE / "insights" / f"{name}.json").read_text())["metadata"]["insight"]["params"]


def test_the_numbers_of_the_data_the_guide_makes_are_the_numbers_of_the_generator():
    got = worked()
    dataset, text = got["dataset"], GUIDE.read_text()

    assert (len(dataset.customers), len(dataset.orders), len(dataset.order_lines), len(dataset.reviews)) == (
        150, 883, 2195, 94)
    assert len(dataset.batches()) == 9
    batch1, batch2 = dataset.batch_orders("batch1"), dataset.batch_orders("batch2")
    july = [order for order in batch2 if order["order_ts"].month == 7]
    late = [order for order in batch2 if order["order_ts"].month == 6]
    assert (len(batch1), len(batch2), len(july), len(late)) == (745, 108, 103, 5)
    assert len(got["august"]) == 3 and len(got["orders"]) == 853
    everything = dataset.app_events()
    assert (len(everything), len({event["event_id"] for event in everything})) == (1179, 1155)
    sent = got["events"]
    assert (len(sent), len({event["event_id"] for event in sent})) == (479, 465)
    for words in ("6 restaurants, 150 customers, 883 orders in 9 batches, 2195 order lines and 94 reviews",
                  "1179 app events of 1155 different ids", "| `exports/orders_batch1.csv` | 745 orders,",
                  "| `exports/orders_batch2.csv` | 108 orders, the 103 of July and 5 late orders of June",
                  "1 August has 3 orders", "The table holds 853 orders", "479 lines of 465 different events",
                  "because the app sent 14 of them twice"):
        assert words in text, words
    kinds: dict[str, set] = defaultdict(set)
    for event in sent:
        kinds[event["event_type"]].add(event["event_id"])
    counted = sorted(((name, len(ids)) for name, ids in kinds.items()), key=lambda pair: (-pair[1], pair[0]))
    assert counted == [("message_received", 175), ("app_open", 89), ("add_to_cart", 67), ("menu_view", 51),
                       ("message_replied", 51), ("checkout_start", 18), ("order_placed", 14)]
    shown = inside_code(text)
    for name, number in counted:
        assert f"{name} {number}" in shown, name
    # The table of the files, with the names and the counts that the generator gives.
    stamps = [order["order_ts"] for order in batch1]
    months = (min(stamps).strftime("%B"), max(stamps).strftime("%B"), max(stamps).year)
    names, days = dataset.batches(), generate.EVENT_DAYS
    assert months == ("January", "June", 2026)
    assert names[:3] == ["batch1", "batch2", days[0].isoformat()] and len(names) - 2 == len(days) == 7, "six more"
    ids = len({event["event_id"] for event in everything})
    for words in (f"| `exports/orders_batch1.csv` | {len(batch1)} orders, from {months[0]} to {months[1]} "
                  f"{months[2]} |",
                  f"| `exports/orders_{names[2]}.csv` and six more | The orders of one day of August. {days[0].day} "
                  f"August has {len(got['august'])} orders, and Part 6 loads that file |",
                  f"| `landing/events/events_{days[0]}.jsonl` and six more | The events that the collector received on "
                  f"one day, {len(everything)} in all, of {ids} different ids |"):
        assert words in text, words
    # The days that the backfills ask for, and the files that the guide copies, are the days that its sentences name.
    next_day = days[2] + dt.timedelta(days=1)
    assert f"ldp backfill events/app_events.json --from {days[0]} --to {next_day}" in shown
    assert f"ldp backfill events/app_events.json --from {days[1]} --to {days[2]}" in shown
    assert f"so this loads {days[0].day}, {days[1].day} and {days[2].day} August." in text
    assert f"so asking for {days[1].day} August again finds it and writes nothing." in text
    assert f"cp exports/orders_{names[2]}.csv landing/orders.csv" in section(
        text, "Part 6. Pin the split, and hand it to a model")
    assert f"Orders keep arriving. Load the orders of {days[0].day} August and make the table again." in text


@requires_duckdb
def test_the_churn_and_the_retention_the_guide_shows_are_worked_out_again_in_plain_python():
    answers = reference()
    got = worked()
    text = GUIDE.read_text()
    shown = inside_code(text)
    churn = answers.churn(got["orders"], "month")

    assert [row["period"].isoformat() for row in churn] == ["2026-02-01", "2026-03-01", "2026-04-01", "2026-05-01",
                                                            "2026-06-01"]
    for row in churn:
        line = f"{row['period']} {row['entities_at_start']} {row['churned']} {row['churn_rate']:g} " \
               f"{row['active_entities']}"
        assert line in shown, line
    march = churn[1]
    assert (march["entities_at_start"], march["churned"], round(100 * march["churn_rate"], 1)) == (68, 24, 35.3)
    assert (f"In March, {march['entities_at_start']} guests had ordered in February, and {march['churned']} of them "
            f"did not order in March, so the churn of March is {march['churned']} of {march['entities_at_start']}, "
            f"or {round(100 * march['churn_rate'], 1)}%.") in text
    retention = answers.retention(got["orders"], "month")
    january = [row for row in retention if row["cohort"] == dt.date(2026, 1, 1)]
    assert len(retention) == 21 and len({row["cohort"] for row in retention}) == 6
    assert [row["periods_since"] for row in january] == [0, 1, 2, 3, 4, 5]
    for row in january:
        line = f"{row['cohort']} {row['periods_since']} {row['cohort_size']} {row['active_entities']} " \
               f"{rounded(row['retention_rate'], 3):g}"
        assert line in shown, line
    assert [(row["active_entities"], round(100 * row["retention_rate"], 1)) for row in january[1:2] + january[-1:]] == [
        (52, 76.5), (37, 54.4)]
    assert (january[3]["active_entities"], january[4]["active_entities"]) == (38, 44), "it goes up from April to May"
    second, last = january[1], january[-1]
    assert (f"{january[0]['cohort_size']} guests ordered for the first time in January. {second['active_entities']} of "
            f"them, {round(100 * second['retention_rate'], 1)}%, ordered again in February, and "
            f"{last['active_entities']}, {round(100 * last['retention_rate'], 1)}%, ordered in June. The count goes up "
            f"between April and May, from {january[3]['active_entities']} to {january[4]['active_entities']}, because "
            f"a guest who skips a month and comes back counts in the month in which they are back.") in text
    assert (f"The {len(retention)} rows are the six cohorts of January to June, each with a row for its own month and "
            f"for every month up to June.") in text


@requires_duckdb
def test_the_sessions_the_funnel_and_the_replies_the_guide_shows_are_worked_out_again_in_plain_python():
    answers = reference()
    got = worked()
    text = GUIDE.read_text()
    shown = inside_code(text)
    steps = list(generate.FUNNEL)
    last_day = generate.EVENT_DAYS[2]
    gap, within = insight_params("app_sessions")["gap_minutes"], insight_params("message_replies")["within_minutes"]

    sessions = answers.sessions(got["events"], "day", gap, steps)
    assert [row["period"].isoformat() for row in sessions] == ["2026-08-01", "2026-08-02", "2026-08-03"]
    for row in sessions:
        line = (f"{row['period']} {row['sessions']} {row['entities']} {row['events']} "
                f"{rounded(row['avg_events'], 2):g} {rounded(row['median_minutes'], 2):g} "
                f"{row['single_event_sessions']} {str(row['complete']).lower()}")
        assert line in shown, line
    assert [row["complete"] for row in sessions] == [True, True, False]
    day, after = sessions[0], last_day + dt.timedelta(days=1)
    assert gap == 30 and f"no two events that follow each other are more than {gap} minutes apart" in text
    assert (f"On 1 August, {day['sessions']} sessions of {day['entities']} guests held {day['events']} events, "
            f"{rounded(day['avg_events'], 2):g} for a session, and the middle session lasted "
            f"{rounded(day['median_minutes'], 2):g} minutes.") in text
    assert (f"for the day of the latest event, here {last_day.day} August, because the events of that day that reach "
            f"the collector the next morning are in the file of {after.day} August, which is not loaded.") in text
    funnel = answers.funnel(got["events"], steps, "month")
    assert [(row["step"], row["step_name"]) for row in funnel] == list(enumerate(steps, start=1))
    for row in funnel:
        line = (f"{row['step']} {row['step_name']} {row['sessions']} {row['entities']} "
                f"{rounded(row['from_previous'], 3):g} {rounded(row['from_first'], 3):g}")
        assert line in shown, line
    assert (funnel[0]["sessions"], funnel[1]["sessions"], funnel[-1]["sessions"]) == (89, 51, 13)
    assert (round(100 * funnel[1]["from_first"], 1), round(100 * funnel[-1]["from_first"], 1),
            round(100 * funnel[-1]["from_previous"], 1)) == (57.3, 14.6, 76.5)
    assert (f"{funnel[0]['sessions']} sessions opened the app, {funnel[1]['sessions']} of them, "
            f"{round(100 * funnel[1]['from_first'], 1)}%, looked at a menu, and {funnel[-1]['sessions']} placed an "
            f"order, which is {round(100 * funnel[-1]['from_first'], 1)}% of the sessions and "
            f"{round(100 * funnel[-1]['from_previous'], 1)}% of those that got to checkout.") in text
    assert within == 24 * 60 and text.count("within a day") == 2, "a day is 1440 minutes, and the page says a day"
    replies = answers.replies(got["events"], within, "day", "message_received", "message_replied")
    for row in replies:
        line = (f"{row['period']} {row['messages']} {row['replied']} {rounded(row['reply_rate'], 3):g} "
                f"{rounded(row['median_minutes_to_reply'], 1):g} {str(row['complete']).lower()}")
        assert line in shown, line
    first = replies[0]
    assert (first["messages"], first["replied"], round(100 * first["reply_rate"], 1),
            round(first["median_minutes_to_reply"], 1)) == (56, 20, 35.7, 37.3)
    assert [row["complete"] for row in replies] == [True, True, False]
    assert (f"On 1 August the restaurants sent {first['messages']} messages, {first['replied']} of them got a reply "
            f"within a day, which is {round(100 * first['reply_rate'], 1)}%, and the middle reply took "
            f"{rounded(first['median_minutes_to_reply'], 1):g} minutes. The last day is not complete, because a reply "
            f"to a message of {last_day.day} August can still come on {after.day} August.") in text


@requires_duckdb
def test_the_training_set_the_guide_shows_is_worked_out_again_in_plain_python():
    answers = reference()
    got = worked()
    text = GUIDE.read_text()
    shown = inside_code(text)
    training = answers.training(got["orders"], "month")

    assert len(training) == 356
    # one guest, whose three rows the page reads out in words
    rows = [row for row in training if row["entity"] == "C0011"]
    for row in rows:
        line = (f"{row['as_of']} {row['entity']} {row['events_last_period']} {row['events_total']} "
                f"{row['active_periods']} {row['periods_since_first']} {row['days_since_last_event']} {row['split']} "
                f"{row['churned']}")
        assert line in shown, line
    april = rows[-1]
    assert (april["as_of"], april["events_last_period"], april["events_total"], april["active_periods"],
            april["days_since_last_event"], april["churned"]) == (dt.date(2026, 4, 1), 1, 5, 3, 20, 1)
    assert not [row for row in rows if row["as_of"] == dt.date(2026, 5, 1)], "no row of 1 May, as the page says"
    assert (f"{april['entity']} ordered in January, February and March. The row of {april['as_of'].day} April says "
            f"that they ordered once in March and {april['events_total']} times in {april['active_periods']} months, "
            f"that the last order was {april['days_since_last_event']} days before, and that they did not order in "
            f"April, so `churned` is {april['churned']}. There is no row of 1 May, because {april['entity']} was not "
            f"active in April.") in text
    # churned is 1 when the guest did not order in the month that starts at as_of, and 0 when they did, in every row.
    months_of = defaultdict(set)
    for customer, moment in got["orders"]:
        months_of[customer].add((moment.year, moment.month))
    assert {row["churned"] for row in training} == {0, 1}
    for row in training:
        assert row["churned"] == (0 if (row["as_of"].year, row["as_of"].month) in months_of[row["entity"]] else 1), row
    assert ("| `churned` | 1 when the guest did not order in the month that starts at `as_of`, and 0 when they did |"
            in text)
    mine = sorted(moment for customer, moment in got["orders"] if customer == "C0011")
    before_april = [moment for moment in mine if moment < dt.datetime(2026, 4, 1)]
    assert {moment.month for moment in before_april} == {1, 2, 3} and len(before_april) == 5
    assert len([moment for moment in before_april if moment.month == 3]) == 1
    assert (dt.date(2026, 4, 1) - before_april[-1].date()).days == 20
    assert not [moment for moment in mine if moment.month == 4], "C0011 did not order in April"
    # the two splits
    split: dict[str, list] = defaultdict(list)
    for row in training:
        split[row["split"]].append(row)
    counts = {name: (len({row["entity"] for row in found}), len(found), sum(row["churned"] for row in found))
              for name, found in split.items()}
    assert counts == {"train": (99, 277, 78), "test": (27, 79, 25)}
    for name, (customers, count, churned) in counts.items():
        assert f"{name} {customers} {count} {churned}" in shown, name
    assert len(split["train"]) + len(split["test"]) == 356 and 0.2 * (99 + 27) == pytest.approx(25.2)
    assert "With 126 guests the test split holds 27, where 25.2 would be exact." in text
    # the later batch, which makes July a month that is not the latest
    later = answers.training(got["orders"] + got["august"], "month")
    assert (len(later), len(later) - len(training)) == (436, 80)
    assert answers.churn(got["orders"], "month")[-1]["active_entities"] == 80, "the 80 guests who ordered in June"
    new = [row for row in later if row["as_of"] == dt.date(2026, 7, 1)]
    assert len(new) == 80 and not [row for row in training if row["as_of"] == dt.date(2026, 7, 1)], "the rows of 1 July"
    for words in ("append, 853 -> 856 rows", "overwrite, 356 -> 436 rows", "from 356 to 436 rows",
                  "so the table has a row as of 1 July for each of the 80 guests who ordered in June.",
                  "Version 1 of the pins did not change, which the export shows.",
                  "The file has the 277 rows of the first run, though the table has 436 now.",
                  "pinning again with the same name makes version 2"):
        assert words in text, words
    # The page prints the exported file with the guests of the first run, and its python block says the same.
    assert "277 rows of 99 guests, 0 in another split than the hash gives" in shown
    # The notebook of Part 8 prints four lines that the page shows, and the paragraph after them quotes two F1 scores.
    notebook = importlib.import_module("tests.test_notebook")
    for line in notebook.expected_lines(training)[:4]:
        assert line in shown, line
    train, test = notebook.part(training, "train"), notebook.part(training, "test")
    rule = notebook.scored(notebook.counts(test, notebook.best_days(train)))
    every = notebook.scored(notebook.counts(test, 0))
    assert f"it scores an F1 of {rule['f1']:.3f} on the test split against {every['f1']:.3f} for that reference" in text
    # The runner stops on a block that exits with anything but 0 and runs this one where marimo is installed.
    assert "It runs every cell in order, prints the sizes of the two splits and the scores, and exits with 0." in text


@requires_duckdb
def test_the_profile_the_guide_shows_is_worked_out_again_in_plain_python():
    answers = reference()
    got = worked()
    text = GUIDE.read_text()
    train = [row for row in answers.training(got["orders"], "month") if row["split"] == "train"]
    kinds = {"events_last_period": "BIGINT", "events_total": "BIGINT", "active_periods": "BIGINT",
             "periods_since_first": "BIGINT", "days_since_last_event": "BIGINT", "churned": "INTEGER"}

    assert len(train) == 277
    shown = {" ".join(line.split()) for line in text.splitlines()}
    for name, kind in kinds.items():
        values = [row[name] for row in train]
        line = next(line for line in shown if line.startswith(f"{name} {kind} 0.00..."))
        cells = line.split("...")
        assert (cells[1], cells[2]) == (str(min(values)), str(max(values))), name
        assert float(cells[3]) == pytest.approx(sum(values) / len(values), rel=1e-12), name
    assert f"{sum(row['churned'] for row in train) / len(train):.4f}" == "0.2816"
    assert "The mean of `churned` is 0.2816, so 78 of the 277 rows are guests who stopped ordering." in text
    assert min(row["as_of"] for row in train) == dt.date(2026, 2, 1) and max(row["as_of"] for row in train) == dt.date(
        2026, 6, 1)
    assert "as_of DATE 0.00...2026-02-01...2026-06-01..." in shown
    assert "entity VARCHAR 0.00...C0001...C0146..." in shown
    assert (min(row["entity"] for row in train), max(row["entity"] for row in train)) == ("C0001", "C0146")
    # The paragraph after the profile sends the reader back to the count of the guests in Part 6.
    guests = len({row["entity"] for row in train})
    assert "No column has a null, because `null_percent` is 0.00 everywhere." in text
    assert f"Python counted the {guests} guests exactly in Part 6." in text
    assert f"{len(train)} rows of {guests} guests" in section(text, "Part 6. Pin the split, and hand it to a model")


# --------------------------------------------------------------------------- the messages


def ldp(*arguments) -> tuple[int, str, str]:
    """Run ``ldp`` in this process and return its exit status, what it printed and what it said on standard error."""
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            status = main([str(argument) for argument in arguments])
        except SystemExit as stop:
            status = int(stop.code or 0)
    return status, out.getvalue(), err.getvalue()


def changed(project: Path, name: str, **params) -> Path:
    """A copy of ``churn_rate.json`` under another name, with other parameters, or another template."""
    spec = json.loads((project / "insights" / "churn_rate.json").read_text())
    template = params.pop("template", None)
    spec["identifier"] = name
    spec["metadata"]["target"]["name"] = name
    spec["metadata"]["insight"]["params"].update(params)
    if template:
        spec["metadata"]["insight"]["template"] = template
    path = project / "insights" / f"{name}.json"
    path.write_text(json.dumps(spec))
    return path


@requires_duckdb
def test_the_messages_that_the_guide_quotes_are_the_ones_the_commands_print(tmp_path, monkeypatch):
    project = tmp_path / "project"
    dataset = generate.generate()
    for folder in ("config", "events", "insights"):
        shutil.copytree(EXAMPLE / folder, project / folder)
    (project / "landing").mkdir()
    for batch in ("batch1", "batch2"):
        generate.write_batch(project / "landing", dataset, batch)
        assert ldp("run", project / "config" / "orders.json")[0] == 0
    training = project / "insights" / "churn_training.json"
    assert ldp("run", training)[0] == 0
    cases = []  # (the fragments that the guide quotes, what the command printed)

    def case(fragments, status, result):
        code, out, err = result
        assert code == status, (fragments, code, out, err)
        cases.append((fragments, out + err))

    case(["1 of 7 data quality checks failed", "row_count: 0 rows"], 3,
         ldp("run", changed(project, "by_year", grain="year")))
    case(["reads a table that app_events.json writes, and Iceberg table raw.app_events does not exist"], 1,
         ldp("run", project / "insights" / "app_sessions.json"))
    case(['Referenced column "customer" not found'], 1, ldp("run", changed(project, "by_customer", entity="customer")))
    case(["metadata.insight.params.grain: 'fortnight' must be one of day, week, month, quarter, year"], 1,
         ldp("insights", "render", changed(project, "by_fortnight", grain="fortnight")))
    case(["'churm' is not an insight template"], 1,
         ldp("insights", "render", changed(project, "by_churm", template="churm")))
    case(["invalid row_filter 'split = train'"], 1,
         ldp("datasets", "pin", training, "churn_train", "--filter", "split = train"))
    nothing = ldp("datasets", "pin", training, "churn_none", "--filter", "split = 'validation'")
    assert nothing[0] == 0 and "Pinned churn_none@v1: 0 rows of gold.churn_training" in nothing[1]
    assert ldp("datasets", "pin", training, "churn_train", "--filter", "split = 'train'")[0] == 0
    again = ldp("datasets", "pin", training, "churn_train", "--filter", "split = 'train'")
    assert again[0] == 0 and "Pinned churn_train@v2: " in again[1], "pinning again with the same name makes version 2"
    missing = ldp("datasets", "export", "churn_train@v9", tmp_path / "x.csv", "--format", "csv", "--warehouse",
                  project / "warehouse")
    case(["dataset 'churn_train' has no version 9"], 1, missing)
    assert "versions: [1, 2]" in missing[2], "the message lists the versions that exist"
    columns = ldp("query", training, "SELECT * FROM churn_training LIMIT 1")
    assert columns[0] == 0 and columns[1].startswith("as_of") and columns[1].rstrip().endswith("(1 row)")
    monkeypatch.setitem(sys.modules, "duckdb", None)
    query = ldp("query", training, "SELECT 1")
    case(["The DuckDB engine needs the duckdb package"], 1, query)
    case(["The DuckDB engine needs the duckdb package"], 1, ldp("profile", training))
    case(["A DUCKDB source needs the duckdb package"], 1, ldp("run", project / "insights" / "churn_rate.json"))

    for fragments, printed in cases:
        for fragment in fragments:
            assert fragment in printed, (fragment, printed)
    # The page quotes exactly these messages, so a new one in the page needs a command here that makes it.
    text = GUIDE.read_text()
    bullets = re.findall(r"^- \*\*(.+?)\.\*\*", section(text, "When something goes wrong"), flags=re.MULTILINE)
    quoted = {fragment for bullet in bullets for fragment in re.findall(r"`([^`]+)`", bullet)}
    assert len(bullets) == 8
    assert quoted == {fragment for fragments, _ in cases for fragment in fragments}
    assert 'pip install "local-data-platform[duckdb]"' in query[2]
    # The words around the messages say what the commands above did: the status of a data gate, the command that shows
    # the columns, the pin that matches nothing and the version that a second pin makes.
    for words in ("the run exits with 3, the status of a data gate, so a scheduler does not retry it.",
                  '`ldp query CONFIG "SELECT * FROM TABLE LIMIT 1"` shows the columns of the table.',
                  "A filter that is valid and matches no row pins a dataset of 0 rows, so read the row count that the "
                  "command prints.", "pinning again with the same name makes version 2"):
        assert words in text, words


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
    assert {"What insights cannot do", "When something goes wrong"} <= set(headings)
    assert len(headings) == 3 + 9 + 3, "the headings inside the blocks that show a page are not headings of the guide"
    questions, parts = section(text, "The story").split("The chapter has nine parts.")
    # Both lists are numbered from 1, one by one, and a part has the title that the list gives it.
    assert re.findall(r"^(\d)\. ", questions, flags=re.MULTILINE) == [str(number) for number in range(1, 7)]
    assert re.findall(r"^(\d)\. ", parts, flags=re.MULTILINE) == [str(number) for number in range(1, 10)]
    listed = re.findall(r"^\d\. (.+)\.$", parts, flags=re.MULTILINE)
    assert listed == [heading.split(". ", 1)[1] for heading in headings if heading.startswith("Part ")]


def test_the_guide_covers_what_the_milestone_promised():
    text = GUIDE.read_text()

    # the mechanism, the seven templates, the events and the training set
    for words in ("metadata.insight", "ldp insights list", "ldp insights show", "ldp insights render", "ldp query",
                  "ldp backfill", "ldp datasets pin", "ldp datasets list", "ldp datasets export", "ldp profile",
                  "--dataset churn_train@v1", "md5_number_lower", "test_percent", "`seed`", "register_template",
                  "make demo-insights", "make demo-all", "make notebook", "marimo edit", "notebooks/churn.py",
                  '".[notebook]"', "weekly_activity", "design/v0_1_7.md", "complete", "leakage"):
        assert words in text, words
    for name in TEMPLATES:
        assert f"`{name}`" in text or f"{name} " in text, name
    assert "`md5_number_lower` and not `md5_number`" in text
    limits = section(text, "What insights cannot do")
    assert re.findall(r"^- \*\*(.+?)\.\*\*", limits, flags=re.MULTILINE) == [
        "An insight is a table that a run makes again", "The latest period is left out or marked",
        "Churn is a gap and not a cancellation", "An entity is one column", "There are seven templates",
        "The training set has five facts", "The library does not train a model", "A hash splits by chance"]


def test_the_limits_that_the_guide_states_are_the_limits_of_the_code():
    text = GUIDE.read_text()

    # There are seven templates, and the guide lists them in the order that ldp insights list does.
    assert template_names() == TEMPLATES
    assert "**There are seven templates.**" in text
    # The latest period is left out of three and marked in four, and the column that marks it is complete.
    for name in ("churn", "retention", "churn_training"):
        assert "complete" not in get_template(name).columns, name
    for name in ("activity", "sessions", "funnel", "reply_rate"):
        assert "complete" in get_template(name).columns, name
    # An entity is one column, and a split is made from the seed and that column alone.
    for name in ("activity", "churn", "retention", "churn_training", "sessions", "funnel"):
        param = next(p for p in get_template(name).params if p.name == "entity")
        assert param.kind == "column", name
    features = ["events_last_period", "events_total", "active_periods", "periods_since_first",
                "days_since_last_event"]
    columns = list(get_template("churn_training").columns)
    assert columns == ["as_of", "entity", *features, "split", "churned"]
    assert "**The training set has five facts.**" in text
    # The library does not train a model. There is no ldp train, and scikit-learn is not a dependency of any extra.
    status, _, message = ldp("train")
    assert status != 0 and "invalid choice: 'train'" in message
    pyproject = (REPO_ROOT / "pyproject.toml").read_text()
    assert "scikit-learn" not in pyproject and "sklearn" not in pyproject
    # The version of Python that the page asks for is the one that the package needs.
    oldest = re.search(r'^requires-python = ">=(\d+\.\d+)[,"]', pyproject, flags=re.MULTILINE).group(1)
    assert f"**You need** Python {oldest} or newer, git, and a clone of this repo" in text
    # The default of the split is the one that the page says.
    params = {param.name: param for param in get_template("churn_training").params}
    percent = params["test_percent"]
    assert (percent.default, percent.minimum, percent.maximum) == (20, 1, 99)
    assert params["seed"].default == "ldp"
    assert "20 of every 100 guests are in `test`" in text


@requires_duckdb
def test_the_paragraph_on_md5_number_says_what_duckdb_does_in_the_versions_that_it_names():
    import duckdb

    text = GUIDE.read_text()
    version = tuple(int(part) for part in duckdb.__version__.split(".")[:2])
    connection = duckdb.connect()

    def one(sql: str, *values):
        return connection.execute(sql, list(values)).fetchone()[0]

    # What the page says, in the words of the page.
    for words in ("`md5_number` of DuckDB gives a signed 128-bit number on DuckDB 1.1 and an unsigned one on 1.5 and "
                  "2.0, so the same text gave another number on another version, and the modulus could even be "
                  "negative.",
                  "`md5_number_lower` is an unsigned 64-bit number with the same value on every version. It is the low "
                  "8 bytes of the MD5 digest, read as a little endian number, so you can work out the same split in "
                  "Python, as Part 6 does."):
        assert words in text, words
    # The versions that the page names are checked by the job that has one of them, as the matrix of CI has all three.
    negative = "SELECT count(*) FROM range(40) t(i) WHERE md5_number(CAST(i AS VARCHAR)) % 100 < 0"
    if version == (1, 1):
        assert one("SELECT typeof(md5_number('x'))") == "HUGEINT" and one(negative) > 0
    elif version in {(1, 5), (2, 0)}:
        assert one("SELECT typeof(md5_number('x'))") == "UHUGEINT" and one(negative) == 0
    # In every version it is the unsigned 64-bit number that Python reads from the digest, and Part 6 does the same.
    assert one("SELECT typeof(md5_number_lower('x'))") == "UBIGINT"
    for entity in ("x", "ldp:C0001", "ldp:C0146", "", "ldp:\u00e9"):
        assert one("SELECT md5_number_lower(?)", entity) == int.from_bytes(
            hashlib.md5(entity.encode()).digest()[8:16], "little"), entity
    assert 'number = int.from_bytes(digest[8:16], "little")' in section(
        text, "Part 6. Pin the split, and hand it to a model")


def test_each_part_that_a_sentence_names_is_the_part_that_has_what_the_sentence_says():
    text = GUIDE.read_text()
    titles = {int(heading.split(".")[0].split()[1]): heading for heading in headings_of(text)
              if heading.startswith("Part ")}
    prose = [line for line in outside_code(text) if not line.startswith("#")]
    mentions = [("Part 8 uses a third extra, `notebook`", 8, "notebook"),
                ("and Part 6 loads that file", 6, "Pin the split"),
                ("work out the same split in Python, as Part 6 does", 6, "Pin the split"),
                ("Python counted the 99 guests exactly in Part 6", 6, "Pin the split"),
                ("gives an agent the same profile as Part 7", 7, "Look at a table")]

    assert len(re.findall(r"\bPart \d\b", " ".join(prose))) == len(mentions), "a mention that is not here is new"
    for words, number, title in mentions:
        assert words in text and title in titles[number], words


def test_the_page_is_in_the_nav_the_readme_the_index_the_quickstart_and_the_example_readme():
    nav = (REPO_ROOT / "mkdocs.yml").read_text().split("nav:", 1)[1].split("\ntheme:", 1)[0]
    guides = nav.split("  - Guides:", 1)[1].split("\n  - Design:", 1)[0].splitlines()
    names = [line.split(":")[-1].strip() for line in guides]
    design = nav.split("  - Design:", 1)[1].split("\n  - Roadmap:", 1)[0].splitlines()

    assert names[names.index("dashboard.md") + 1] == "insights.md"  # after the pages on reports and what shows them
    assert names[names.index("insights.md") + 1] == "airflow.md"
    assert names.index("reporting.md") < names.index("insights.md")
    assert design[-1].split(":")[-1].strip() == "design/v0_1_7.md"
    assert "docs/insights.md" in (REPO_ROOT / "README.md").read_text()
    assert "(insights.md)" in (DOCS / "index.md").read_text()
    assert "`make demo-insights`" in (DOCS / "quickstart.md").read_text()
    assert "docs/insights.md" in (EXAMPLE / "README.md").read_text().replace("../../docs/", "docs/")


def test_the_readme_has_the_insights_section_the_demo_the_commands_and_the_example_readme_has_the_layer():
    readme = (REPO_ROOT / "README.md").read_text()
    example = (EXAMPLE / "README.md").read_text()

    assert "\n## Data science insights\n" in readme
    assert re.search(r"^\| `make demo-insights` \|", readme, flags=re.MULTILINE)
    assert re.search(r"^make demo-insights ", readme, flags=re.MULTILINE)
    assert re.search(r"^\| `ldp insights list", readme, flags=re.MULTILINE)
    assert "ldp profile" in readme and "demo-insights" in (REPO_ROOT / "Makefile").read_text()
    assert "\n## The insights layer\n" in example
    assert "run.py --workdir ldp_demo/restaurant --layer insights" in example
    for stale in ("does not copy the insights into the work folder", "does not copy the events into the work folder",
                  "`run.py` does not copy them", "`run.py` does not copy it |"):
        assert stale not in example, stale  # the insights layer copies the events and the insights
    assert "| 0.1.7 Data Science Insights | `insights` |" in (EXAMPLE / "PRD.md").read_text()


def test_the_target_is_called_demo_insights_wherever_a_page_names_it():
    makefile = (REPO_ROOT / "Makefile").read_text()
    pages = [*PAGES, REPO_ROOT / "CHANGELOG.md", DOCS / "roadmap.md", EXAMPLE / "PRD.md"]
    named = {str(page.relative_to(REPO_ROOT)): re.findall(r"\bmake (demo-ins\w*)", page.read_text()) for page in pages}

    assert re.search(r"^demo-insights:", makefile, flags=re.MULTILINE)
    phony = re.search(r"^\.PHONY:(?:.*\\\n)*.*$", makefile, flags=re.MULTILINE).group(0)
    assert "demo-insights" in phony.replace("\\\n", " ").split()
    assert {name for found in named.values() for name in found} == {"demo-insights"}, named
    # The pages that tell a reader to run it, which a misspelled name would send to a target that does not exist.
    for page in ("README.md", "CHANGELOG.md", "docs/insights.md", "docs/quickstart.md", "docs/roadmap.md",
                 "docs/design/v0_1_7.md", "examples/restaurant/README.md"):
        assert named[page], page


def test_the_changelog_lists_the_milestone():
    changelog = (REPO_ROOT / "CHANGELOG.md").read_text()
    # under Unreleased until the release pull request, and under its own version after it
    section_of_milestone = changelog.split("0.1.7 Data Science Insights", 1)[1].split("\n## [", 1)[0]

    # The pull requests of the milestone, and then the last item, which names no number of its own.
    for number in range(183, 190):
        assert f"(#{number})" in section_of_milestone, number
    for words in ("metadata.insight", "ldp insights list", "`JSONL`", "ldp backfill", "`md5_number_lower`",
                  "`md5_number`", "`churn_training`", "marimo", "make notebook", "ldp profile", "`profile_table`",
                  "make demo-insights", "docs/insights.md", "docs/design/v0_1_7.md", "`strings`", "### Added"):
        assert words in section_of_milestone, words


def test_the_contract_has_a_state_for_each_item_and_names_files_that_exist():
    text = CONTRACT.read_text()
    status = section(text, "Implementation status")
    rows = re.findall(r"^\| (I\d+) \| (.+) \|$", status, flags=re.MULTILINE)

    assert [name for name, _ in rows] == [f"I{number}" for number in range(1, 9)]
    # Each item that is a pull request says which, and the last one does not, as the contract of 0.1.6 did not for its
    # last item until the release pull request that came after it.
    assert all(re.match(r"Done \(#\d+\), with ", state) for name, state in rows if name != "I8")
    assert [int(re.match(r"Done \(#(\d+)\)", state).group(1)) for name, state in rows if name != "I8"] == list(
        range(183, 190))
    assert dict(rows)["I8"].startswith("Done, with ")
    for name in sorted(set(re.findall(r"`(tests/[\w/.]+)`", text))):
        assert (REPO_ROOT / name).exists(), name
    table = section(text, "What the milestone adds")
    missing = []
    for row in table.splitlines():
        cells = row.split("|")
        if re.match(r"\| I\d+ \|", row) and len(cells) > 3:
            for path in named_paths(cells[3]):
                if not ((SOURCE / path).exists() or (REPO_ROOT / path).exists()):
                    missing.append(path)
    assert missing == []
    assert "`md5_number_lower`" in text and "`md5_number`" in text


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
    text = GUIDE.read_text()
    assert "insights-from-a-template" in anchors_of(REPO_ROOT / "README.md")
    assert "https://github.com/tusharchou/local-data-platform#insights-from-a-template" in text
    for anchor in ("the-insights-layer", "the-churn-notebook"):
        assert anchor in anchors_of(EXAMPLE / "README.md"), anchor
        assert f"examples/restaurant/README.md#{anchor})" in text, anchor


def test_the_api_page_names_the_modules_and_members_of_the_insights_and_the_profile():
    lines = (DOCS / "api.md").read_text().splitlines()
    wanted, module = {}, None
    for line in lines:
        if line.startswith("::: "):
            module = line[4:].strip()
            wanted[module] = []
        elif module and re.match(r"^\s+- \w+$", line):
            wanted[module].append(line.split("- ")[1].strip())

    assert {"local_data_platform.insights", "local_data_platform.table_profile"} <= set(wanted)
    for name in ("local_data_platform.insights", "local_data_platform.table_profile"):
        loaded = importlib.import_module(name)
        assert wanted[name], name
        for member in wanted[name]:
            assert hasattr(loaded, member), f"{name}.{member}"
    assert {"Template", "Param", "register_template", "get_template"} <= set(wanted["local_data_platform.insights"])
    assert {"Profile", "profile_relation", "profile_text"} <= set(wanted["local_data_platform.table_profile"])


def test_the_roadmap_says_md5_number_lower_and_issue_89_is_shown_as_done():
    roadmap = (DOCS / "roadmap.md").read_text()
    issues = (DOCS / "user_issues.md").read_text()

    assert "A split column from `md5_number_lower`" in roadmap
    assert "A split column from `md5_number`," not in roadmap
    # The export of the demo goes to the work folder, where the layer writes the same file, and not to the repo root.
    export = ("ldp datasets export churn_train ldp_demo/restaurant/out/churn_train.csv --format csv "
              "--warehouse ldp_demo/restaurant/warehouse")
    assert export in roadmap and export in (EXAMPLE / "README.md").read_text()
    card = next(card for card in issues.split("\n---\ntags:") if "/issues/89" in card)
    assert "*Status: Done | Theme: General*" in card and "  - Status - Done" in card
