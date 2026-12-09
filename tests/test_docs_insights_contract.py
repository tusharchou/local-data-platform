"""The contract of 0.1.7 and the other pages that state figures about the insights are worked out again.

``test_docs_insights.py`` ties the insights guide to the code. This file does the same for the other pages that this
milestone wrote or changed, which are the contract ``docs/design/v0_1_7.md``, the changelog, the index, the roadmap, the
README, and the README and the PRD of the restaurant example. A figure about the example comes from the generator and
plain Python, a count comes from the registry, the configs and the layer, a status comes from the constants that the
command line returns, and a version of DuckDB that a page names is checked by the job that has that version, as the
matrix of CI has them all. A page is read as one line, so a change of where a sentence wraps changes nothing.
"""

import contextlib
import datetime as dt
import hashlib
import importlib
import inspect
import io
import json
import os
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path

import pyarrow as pa
import pytest

from local_data_platform import Config, table_profile
from local_data_platform.cli import EXIT_ERROR, EXIT_GATE, EXIT_OK, main
from local_data_platform.insights import get_template, template_names
from local_data_platform.insights.model import PARAM_KINDS
from tests.docs_runner import parse_blocks
from tests.test_docs_insights import (CONTRACT, DOCS, EXAMPLE, GUIDE, NOTEBOOK_SKIP, REPO_ROOT, SOURCE, headings_of,
                                      insight_params, reference, requires_duckdb, section, worked)
from tests.test_restaurant_insights import narrated, run

CHANGELOG = REPO_ROOT / "CHANGELOG.md"
INDEX = DOCS / "index.md"
ROADMAP = DOCS / "roadmap.md"
ISSUES = DOCS / "user_issues.md"
README = REPO_ROOT / "README.md"
EXAMPLE_README = EXAMPLE / "README.md"
PRD = EXAMPLE / "PRD.md"
MAKEFILE = REPO_ROOT / "Makefile"
generate = run.generate

WORDS = {2: "two", 3: "three", 4: "four", 5: "five", 6: "six", 7: "seven", 8: "eight", 9: "nine", 10: "ten",
         19: "nineteen"}
ORDINALS = {7: "seventh"}


def say(number: int) -> str:
    """The word that the pages use for a count."""
    return WORDS[number]


def flat(page: Path) -> str:
    """The page as one line, each run of white space made one space."""
    return " ".join(page.read_text().split())


def has(page, *sentences: str) -> None:
    """Every sentence is in the page, or in the text that is given. A sentence is one line, as ``flat`` gives a page."""
    text = flat(page) if isinstance(page, Path) else page
    for sentence in sentences:
        assert sentence in text, f"{getattr(page, 'name', 'the changelog of the milestone')}: {sentence}"


def milestone() -> str:
    """The number of the milestone that the roadmap calls Data Science Insights."""
    return re.search(r"^## (\d+\.\d+\.\d+) Data Science Insights$", ROADMAP.read_text(), flags=re.MULTILINE).group(1)


def changelog_of_the_milestone() -> str:
    """The entry of the milestone, as one line. It is Unreleased until the release and has its own number after it.

    An entry of an earlier release can say the same words, so a sentence is looked for in this entry only.
    """
    for body in re.split(r"^## \[", CHANGELOG.read_text(), flags=re.MULTILINE)[1:]:
        if body.split("]", 1)[0] in ("Unreleased", milestone()) and f"{milestone()} Data Science Insights" in body:
            return " ".join(body.split())
    raise AssertionError("the changelog has no entry for the milestone")


def listed(items) -> str:
    """``a, b and c``, as a page writes a list."""
    items = [str(item) for item in items]
    return ", ".join(items[:-1]) + " and " + items[-1]


def code_listed(names) -> str:
    return listed(f"`{name}`" for name in names)


@pytest.fixture(scope="module")
def layer(tmp_path_factory):
    """One run of the insights layer, with what it printed and its summary."""
    return narrated(tmp_path_factory.mktemp("contract_layer") / "work")


# --------------------------------------------------------------------------- the milestone, the issue and the date


def test_the_pages_name_the_milestone_the_issue_and_the_neighbours_that_the_roadmap_names():
    roadmap, version = ROADMAP.read_text(), milestone()
    card = re.search(r"#(\d+) - Event driven User behaviour Analysis</a>\n\*Status: (\w+)", ISSUES.read_text())
    alerts = re.search(r"get their own issues in (\d+\.\d+\.\d+) and (\d+\.\d+\.\d+) that link (#\d+)", flat(ROADMAP))
    layers = {name: number for number, name in re.findall(
        r"^\| (\d+\.\d+\.\d+) [^|]+ \| `(\w+)` \|", PRD.read_text(), flags=re.MULTILINE)}
    as_of = re.search(r"^As of (\d{4}-\d{2}-\d{2}), checked by running each feature on its branch\.$",
                      CONTRACT.read_text(), flags=re.MULTILINE).group(1)
    released = re.search(r"^## \[0\.1\.6\] - (\d{4}-\d{2}-\d{2})$", CHANGELOG.read_text(), flags=re.MULTILINE).group(1)
    issue = card.group(1)

    assert card.group(2) == "Done"
    assert CONTRACT.name == f"v{version.replace('.', '_')}.md"
    assert dt.date.fromisoformat(released) <= dt.date.fromisoformat(as_of) <= dt.date.today()
    assert (layers["insights"], alerts.groups()) == (version, (layers["monitoring"], layers["bi"], "#97"))
    assert f"Client events (#{issue})" in section(roadmap, f"{version} Data Science Insights")
    has(CONTRACT, f"The milestone {version} Data Science Insights is built one issue at a time",
        f"`docs/user_issues.md` shows #{issue} as done.")
    assert re.search(rf"(Work towards|Milestone) {version} Data Science Insights, see `docs/roadmap\.md`\.",
                     changelog_of_the_milestone())
    has(INDEX, f"## New in {version} {version} adds insights.")
    has(PRD, f"are #{issue}, in {version}.",
        f"in {layers['monitoring']} and {layers['bi']}, and they link {alerts.group(3)}.")


# --------------------------------------------------------------------------- the registry and the commands


def test_the_pages_count_the_templates_the_parameters_the_kinds_and_the_checks_as_the_code_has_them():
    names = template_names()
    templates = {name: get_template(name) for name in names}
    steps = {param.name: param for param in templates["funnel"].params}["steps"]
    kinds = ORDINALS[len(PARAM_KINDS)]
    checks = len(Config.from_json(EXAMPLE / "events" / "app_events.json").metadata["quality"]["checks"])
    passes = Counter(say(len(templates[name].checks)) for name in ("churn", "retention", "churn_training"))

    for text in (changelog_of_the_milestone(), flat(INDEX)):
        sentence = re.search(r"There are (\w+) templates, (?:which are )?(.+?), and `ldp insights list`", text)
        assert (sentence.group(1), sorted(re.findall(r"`(\w+)`", sentence.group(2)))) == (say(len(names)), names)
    for name in ("churn", "retention"):
        assert [param.name for param in templates[name].params] == ["entity", "time", "grain", "min_events"]
    has(CONTRACT, f"take the same {say(len(templates['churn'].params))} parameters, `entity`, `time`, `grain` and "
                  "`min_events`")
    for word, times in passes.items():
        assert flat(CONTRACT).count(f"The table passes {word} checks.") == times, word
    assert len(re.findall(r"The table passes \w+ checks\.", flat(CONTRACT))) == sum(passes.values())
    has(CONTRACT, f"`examples/restaurant/events/app_events.json` loads them with {say(checks)} checks.")
    assert PARAM_KINDS[-1] == steps.kind == "strings"
    has(CONTRACT, f"`steps` is a list of {steps.minimum} to {steps.maximum} different, non-empty kinds of event, the "
                  f"{kinds} kind of parameter", f"The parameters have a {kinds} kind, `strings`")


def test_the_three_insights_commands_need_no_extra_and_the_package_imports_nothing_outside_the_standard_library(
        tmp_path):
    shown = io.StringIO()
    with contextlib.redirect_stdout(shown), contextlib.suppress(SystemExit):
        main(["insights", "--help"])
    commands = re.findall(r"^    (\w+)  +\w", shown.getvalue(), flags=re.MULTILINE)
    calls = [["insights", "list", "--json"], ["insights", "show", "churn", "--json"],
             ["insights", "render", str(EXAMPLE / "insights" / "churn_rate.json"), "--json"]]
    code = ("import contextlib, io, json, sys\n"
            "before = set(sys.modules)\n"
            "import local_data_platform.insights\n"
            "outside = sorted({name.split('.')[0] for name in set(sys.modules) - before\n"
            "                  if name.split('.')[0] != 'local_data_platform'\n"
            "                  and 'site-packages' in str(getattr(sys.modules[name], '__file__', None))})\n"
            "sys.modules['duckdb'] = None\n"
            "from local_data_platform.cli import main\n"
            "statuses = []\n"
            f"for argv in {calls!r}:\n"
            "    out = io.StringIO()\n"
            "    with contextlib.redirect_stdout(out):\n"
            "        status = main(argv)\n"
            "    json.loads(out.getvalue())\n"
            "    statuses.append(status)\n"
            "print(json.dumps({'outside': outside, 'statuses': statuses}))\n")
    environment = {**os.environ, "PYTHONPATH": os.pathsep.join(
        [str(SOURCE.parent), *filter(None, [os.environ.get("PYTHONPATH")])]), "PYTHONDONTWRITEBYTECODE": "1"}

    result = subprocess.run([sys.executable, "-c", code], cwd=tmp_path, env=environment, capture_output=True, text=True)

    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout.splitlines()[-1]) == {"outside": [], "statuses": [EXIT_OK] * len(commands)}
    assert commands == ["list", "show", "render"] and len(calls) == len(commands)
    has(CONTRACT, f"All {say(len(commands))} take `--json`, read no table and need no extra.",
        "Importing `local_data_platform.insights` imports nothing outside the standard library.")


def test_the_pages_name_the_exit_statuses_that_the_command_line_returns():
    has(CONTRACT, f"and the run exits with {EXIT_GATE}.",
        f"A check that fails holds a run back with exit status {EXIT_GATE}, so a scheduler waits for the data to "
        "change and does not retry.",
        f"Without DuckDB it says that it needs the extra, exits with {EXIT_ERROR} and leaves the work folder alone.",
        f"and exits with {EXIT_OK}. A project that is not ready stops it with a message that says what to run and "
        f"exit status {EXIT_ERROR}.")
    has(changelog_of_the_milestone(), f"a failing check holds the run back with exit status {EXIT_GATE}",
        f"and exits with {EXIT_OK}, so the test job of CI runs it")
    assert (EXIT_OK, EXIT_ERROR, EXIT_GATE) == (0, 1, 3), "a scheduler and the docs read these numbers"


@pytest.fixture
def notebook_tools():
    return importlib.import_module("tests.test_notebook")


def test_a_project_that_is_not_ready_stops_the_notebook_with_the_status_that_the_contract_names(
        tmp_path, notebook_tools):
    if notebook_tools.missing_packages():
        pytest.skip("marimo and Altair are not installed, and the test job of CI that installs them runs this")

    result = notebook_tools.run_notebook("--workdir", str(tmp_path / "empty"), cwd=tmp_path, home=tmp_path / "home",
                                         without_scikit_learn=True)

    assert result.returncode == EXIT_ERROR and result.stdout == "", result.stderr
    assert "FileNotFoundError" in result.stderr


@requires_duckdb
def test_the_contract_says_what_a_cell_with_nobody_in_it_has_and_which_release_made_the_churn_metric():
    # One customer is active in January and in March and none in February, so the cohort of January has a cell for
    # February that nobody is in, and the customer counts in March, when it is back. April is the latest period.
    events = [("a", dt.datetime(2026, 1, 5)), ("a", dt.datetime(2026, 3, 5)), ("b", dt.datetime(2026, 4, 2))]
    january = {row["periods_since"]: row for row in reference().retention(events, "month")
               if row["cohort"] == dt.date(2026, 1, 1)}
    sections = {body.split("]", 1)[0]: " ".join(body.split()) for body in re.split(
        r"^## \[", CHANGELOG.read_text(), flags=re.MULTILINE)[1:]}
    defined = [name for name, body in sections.items()
               if re.search(r"`config/metrics\.json` defines[^.]*`churn_rate`", body)]
    metrics = {metric["name"] for metric in json.loads((EXAMPLE / "config" / "metrics.json").read_text())["metrics"]}

    assert sorted(january) == [0, 1, 2]
    assert (january[1]["active_entities"], january[1]["retention_rate"], january[2]["active_entities"]) == (0, 0, 1)
    assert defined == ["0.1.4"] and "churn_rate" in metrics
    assert (EXAMPLE / "dbt" / "models" / "gold" / "churn_by_month.sql").is_file()
    has(CONTRACT, f"A cell in which nobody was active has a row with {january[1]['active_entities']}, and an entity "
                  "that comes back after a gap counts in the period in which it is back.",
        f"and of the `churn_rate` metric of {defined[0]},")


def test_the_api_page_gives_every_block_the_same_heading_level():
    levels = dict(re.findall(r"^::: (\S+)\n    options:\n      heading_level: (\d)$", (DOCS / "api.md").read_text(),
                             flags=re.MULTILINE))

    assert {"local_data_platform.insights", "local_data_platform.table_profile"} <= set(levels)
    assert len(set(levels.values())) == 1, levels


def test_the_contract_names_the_commands_of_the_guide_that_the_tests_do_not_run():
    # The run of the notebook as a script is skipped by the page test and run by it where marimo is installed. The two
    # blocks that install the package and the extra are installs from their first line to their last.
    skipped = [block for block in parse_blocks(GUIDE) if block.skip and block.skip != NOTEBOOK_SKIP]
    commands = [line for block in skipped if not block.skip.startswith("it installs the ")
                for line in block.code.splitlines()]
    installs = [line for line in commands if line.startswith("pip install")]
    browsers = [line for line in commands if line.startswith(("marimo edit", "jupyter lab"))]
    exports = [line for line in commands if line.startswith("marimo export ipynb")]
    notebook_tests = importlib.import_module("tests.test_notebook")
    [export_test] = [function for name, function in vars(notebook_tests).items()
                     if name.startswith("test_make_notebook_ipynb_writes_the_cells_of_the_notebook")]

    assert len(installs) + len(browsers) + len(exports) == len(commands), "a skipped command that no page names"
    assert (len(browsers), len(exports)) == (2, 1)
    assert 'importorskip("nbformat")' in inspect.getsource(export_test), "where nbformat is installed"
    has(CONTRACT, f"Every command in it runs in the test suite, except the installs, the {say(len(browsers))} commands "
                  "that open a browser and the export of a Jupyter copy, which the test of `make notebook-ipynb` runs "
                  "where nbformat is installed. The notebook runs as a script where marimo is installed.")


# --------------------------------------------------------------------------- the events and what they give


@requires_duckdb
def test_the_contract_quotes_the_events_of_the_week_and_what_the_three_insights_give_for_them(tmp_path):
    dataset = generate.generate()
    events, days = dataset.app_events(), generate.EVENT_DAYS
    ids = Counter(event["event_id"] for event in events)
    twice = sum(1 for count in ids.values() if count > 1)
    late = sum(1 for event in events if event["received_at"].date() > event["event_ts"].date())
    written = generate.write_event_days(tmp_path / "landing", dataset)
    lines = sum(len(path.read_text().splitlines()) for path in written)
    steps = list(generate.FUNNEL)
    sessions_of = insight_params("app_sessions")
    funnel_of = insight_params("app_funnel")
    replies_of = insight_params("message_replies")
    assert sessions_of["types"] == funnel_of["steps"] == steps and replies_of["within_minutes"] == 24 * 60
    made = reference()
    found = made.sessions(events, sessions_of["grain"], sessions_of["gap_minutes"], steps)
    went = sorted(made.funnel(events, steps, funnel_of["grain"], funnel_of["gap_minutes"]),
                  key=lambda row: (row["period"], row["step"]))
    answered = made.replies(events, replies_of["within_minutes"], replies_of["grain"], replies_of["message_type"],
                            replies_of["reply_type"])
    total, inside = sum(row["sessions"] for row in found), sum(row["events"] for row in found)
    reached = [row["sessions"] for row in went]
    messages, replied = sum(row["messages"] for row in answered), sum(row["replied"] for row in answered)

    assert max(ids.values()) == 2 and len(written) == len(days)
    assert [day.day for day in days] == list(range(days[0].day, days[-1].day + 1))
    assert {day.month for day in days} == {8}
    has(CONTRACT,
        f"`generate.py --events` writes a file for each day from {days[0].day} to {days[-1].day} {days[0]:%B}, "
        f"{lines} lines of {len(ids)} different ids, with {twice} events sent twice and {late} that reach the "
        "collector after midnight.",
        f"Over the {say(len(days))} days of the example the {say(len(run.INSIGHTS[3:]))} give {total} sessions of "
        f"{inside} events, a funnel of {listed(reached)} sessions, and {replied} of {messages} messages answered "
        "within a day.")


@requires_duckdb
def test_the_sessions_that_lost_an_event_after_the_last_day_are_the_ones_that_the_contract_counts():
    dataset, days = generate.generate(), generate.EVENT_DAYS
    events = dataset.app_events()
    app = importlib.import_module("tests.test_app_events")
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(generate, "EVENT_DAYS", (*days, days[-1] + dt.timedelta(days=1)))
        complete = [event for event in dataset.app_events() if event["event_ts"].date() <= days[-1]]
    kept = {event["event_id"] for event in events}
    lost = [session for session in app.sessions(complete) if any(event["event_id"] not in kept for event in session)]
    first = [session for session in lost if session[0]["event_id"] not in kept]

    assert len(app.sessions(events)) == 216 and {session[0]["event_ts"].date() for session in lost} == {days[-1]}
    has(CONTRACT, f"{say(len(lost)).capitalize()} sessions of {days[-1].day} August lost an event that reached the "
                  f"collector after the last day, and {say(len(first))} of them lost their first step, so the funnel "
                  f"has {len(app.sessions(events)) - len(first)} sessions at its first step and the sessions have "
                  f"{len(app.sessions(events))}.")


# --------------------------------------------------------------------------- the training set and the notebook


@requires_duckdb
def test_the_contract_quotes_the_split_the_features_the_sizes_and_what_the_notebook_prints(layer):
    got = worked()
    rows = reference().training(got["orders"], "month")
    template = get_template("churn_training")
    params = {param.name: param for param in template.params}
    percent, seed = params["test_percent"], params["seed"].default
    keys = ("as_of", "entity", "churned", "split")
    features = [name for name in template.columns if name not in keys]
    sql = Config.from_json(EXAMPLE / "insights" / "churn_training.json").source["sql"]
    modulus = int(re.search(r"\) % (\d+) < \d+ THEN 'test'", sql).group(1))
    train, test = ([row for row in rows if row["split"] == name] for name in ("train", "test"))
    active = {(customer, dt.date(ts.year, ts.month, 1)) for customer, ts in got["orders"]}
    label = {row["churned"] for row in rows if (row["entity"], row["as_of"]) not in active}
    tools, training = importlib.import_module("tests.test_notebook"), importlib.import_module(
        "tests.test_insights_training")
    printed = tools.expected_lines(rows)

    assert features == tools.FEATURES and len(rows) == layer.summary["insights"]["churn_training"]["rows"]
    assert {row["churned"] for row in rows if (row["entity"], row["as_of"]) in active} == {0} and len(label) == 1
    assert f"md5_number_lower('{seed}' || ':' || CAST(entity AS VARCHAR)) % {modulus} < {percent.default} THEN" in sql
    assert len(training.BUCKETS) == len(training.BUCKETS_OTHER)
    assert "train" in printed[0] and "test" in printed[1], "the first two lines are the sizes of the splits"
    sizes = lambda part: f"{len({row['entity'] for row in part})} customers with {len(part)} rows"  # noqa: E731
    has(CONTRACT,
        f"The features are {code_listed(features)}.",
        f"The label `churned` is {label.pop()} when the entity was not active in the period that starts at `as_of`.",
        f"`test_percent` out of every {modulus} entities are in `test`, {percent.default} unless the config gives "
        f"another number from {percent.minimum} to {percent.maximum}, and the others are in `train`.",
        f"An entity is put in a split by `md5_number_lower` of the seed, a colon and the entity as text, modulo "
        f"{modulus}, so it is in the same split in every period",
        f"The seed is `{seed}` unless the config gives another text",
        f"A test pins the numbers of {len(training.BUCKETS)} entities for "
        f"{say(len((training.BUCKETS, training.BUCKETS_OTHER)))} seeds against values that were worked out once.",
        f"Over the orders of the example the table has {len(rows)} rows and the split puts {sizes(train)} in `train` "
        f"and {sizes(test)} in `test`.",
        f"fits a scaled logistic regression on the {say(len(features))} features and scores it on the test split",
        f"prints {say(len(printed))} lines, the sizes of the {say(len({row['split'] for row in rows}))} splits and "
        f"the scores, and exits with {EXIT_OK}.")
    has(changelog_of_the_milestone(),
        f"with {say(len(features))} features that are worked out from the events before that moment, the label "
        f"`churned`, and a `split` that belongs to the entity. The split is `md5_number_lower` of the seed and the "
        f"entity, modulo {modulus}, so an entity is in the same split in every period and every run",
        f"prints {say(len(printed))} lines, the sizes of the {say(len({row['split'] for row in rows}))} splits and "
        f"the scores, and exits with {EXIT_OK}, so the test job of CI runs it")


# --------------------------------------------------------------------------- the versions of DuckDB


@requires_duckdb
def test_the_pages_that_name_versions_of_duckdb_say_what_each_version_does():
    import duckdb

    connection = duckdb.connect()
    version = duckdb.__version__
    bucket = tuple(int(part) for part in version.split(".")[:2])
    low = hashlib.md5(b"x").digest()[8:16]
    mixed = "SELECT x FROM (VALUES (1.0::DOUBLE), ('NaN'::DOUBLE), ('Infinity'::DOUBLE)) t(x)"
    huge = "SELECT x FROM (VALUES (1e308::DOUBLE), (-1e308::DOUBLE), (5.0::DOUBLE)) t(x)"
    negative = "SELECT count(*) FROM range(40) t(i) WHERE md5_number(CAST(i AS VARCHAR)) % 100 < 0"

    def one(sql: str):
        return connection.execute(sql).fetchone()[0]

    def stops(sql: str) -> bool:
        try:
            connection.execute(f"SUMMARIZE {sql}").fetchall()
        except duckdb.Error as error:
            assert "STDDEV_SAMP is out of range" in str(error)
            return True
        return False

    # What each version does, checked by the job that has that version.
    if bucket == (1, 1):
        assert one("SELECT typeof(md5_number('x'))") == "HUGEINT" and one(negative) > 0
    elif bucket in {(1, 5), (2, 0)}:
        assert one("SELECT typeof(md5_number('x'))") == "UHUGEINT" and one(negative) == 0
    assert one("SELECT typeof(md5_number_lower('x'))") == "UBIGINT" and 8 * len(low) == 64
    assert one("SELECT md5_number_lower('x')") == int.from_bytes(low, "little")
    if version in {"1.1.0", "1.5.6"}:
        assert stops(mixed) and stops(huge)
    elif version == "2.0.1":
        assert not stops(mixed) and not stops(huge)
    # What the pages say.
    has(CONTRACT, "It is a signed `HUGEINT` on 1.1.0 and an unsigned one on 1.5.6 and 2.0.1, so the same text gave "
                  "another number and the modulus could be negative.",
        f"`md5_number_lower` is a `UBIGINT` with the same value on all three, the low {len(low)} bytes of the digest "
        "read as a little endian number, which is "
        '`int.from_bytes(hashlib.md5(text.encode()).digest()[8:16], "little")` in Python.',
        "DuckDB 1.1.0 and 1.5.6 stop the whole table with `STDDEV_SAMP is out of range` when a column of floating "
        "point numbers holds NaN, infinity or a number too large to square, and DuckDB 2.0.1 does not.")
    for page in (changelog_of_the_milestone(), ROADMAP):
        has(page, "a signed number on DuckDB 1.1 and an unsigned one on 1.5 and 2.0, and `md5_number_lower` is an "
                  f"unsigned {8 * len(low)}-bit number with the same value on all of them.")


def test_the_profile_keeps_every_digit_of_the_largest_integer_and_cuts_a_cell_where_the_contract_says():
    tools = importlib.import_module("tests.test_table_profile")
    largest = 2 ** 63 - 1

    column = tools.by_name(tools.profile_of(pa.table({"n": pa.array([largest, -largest - 1], pa.int64())})))["n"]

    assert (column["min"], column["max"]) == (str(-largest - 1), str(largest))
    has(CONTRACT, f"a number of {say(len(str(largest)))} digits keep every digit. The table cuts a long text at "
                  f"{table_profile.CELL_WIDTH} characters and the JSON keeps the whole text.")


# --------------------------------------------------------------------------- the layer, as the pages describe it


def test_the_pages_describe_the_layer_by_the_numbers_that_the_layer_has(layer):
    summary, days = layer.summary, run.EVENT_DAYS_LOADED
    insights, of_orders, of_events = [name for name, _ in run.INSIGHTS], run.INSIGHTS[:3], run.INSIGHTS[3:]
    answers = len(re.findall(r"^\s+\$ ldp query ", layer.text.split("== 4. Read two answers: ldp query", 1)[1].split(
        "\n== 5.", 1)[0], flags=re.MULTILINE))
    pins = run.PINS
    parts = len([heading for heading in headings_of(GUIDE.read_text()) if heading.startswith("Part ")])
    jvm = re.findall(r"^(demo-[\w-]+):[^\n]*\bcheck-scala-cli\b", MAKEFILE.read_text(), flags=re.MULTILINE)
    readers = {}
    for name in insights:
        (source,) = Config.from_json(EXAMPLE / "insights" / f"{name}.json").source["inputs"]
        readers.setdefault(source.removeprefix("../"), []).append(f"{name}.json")
    export = Path(summary["export"]["path"])
    first, last = days[0].day, days[-1].day
    layer_says = (f"loads the app events of {first} to {last} August as {say(len(days))} windows with `ldp backfill`, "
                  f"asks for one of the days again{{again}}, runs the {say(len(insights))} insights, reads "
                  f"{say(answers)} answers with `ldp query`, pins the train and the test split of the churn training "
                  "set, and exports the train split")

    assert (answers, [split for _, split in pins], export.parent.name, export.name) == (
        2, ["train", "test"], "out", "churn_train.csv")
    assert (len(of_orders), len(of_events), len(jvm)) == (3, 3, 2)
    assert sorted(readers) == ["config/orders.json", "events/app_events.json"]
    assert summary["events"]["replay"]["day"] == days[1].isoformat() and len(summary["events"]["first"]) == 4
    has(CONTRACT, layer_says.format(again=" and skips it") + " to `out/churn_train.csv`.",
        f"in {say(parts)} parts, from the data to a training set, a profile, a notebook and your own table")
    has(changelog_of_the_milestone(),
        f"loads the orders and {say(len(days))} days of app events, one of them asked for again and skipped, runs "
        f"the {say(len(insights))} insights, pins the churn training set and exports its train split as a CSV file, "
        f"offline and with no dbt.",
        f"is a Learn chapter on the restaurant example, in {say(parts)} parts")
    has(README,
        f"The restaurant's orders and {say(len(days))} days of app events turned into churn, retention, sessions, "
        "a funnel and replies",
        f"make demo-insights # {say(len(insights))} insights over the orders and the app events",
        f"It loads the orders to the end of July and the app events of {first} to {last} August as "
        f"{say(len(days))} windows with `ldp backfill`, asks for one of the days again, which is skipped, runs the "
        f"{say(len(insights))} insights, reads {say(answers)} answers with `ldp query`, pins the train and the test "
        "split of the churn training set, and exports the train split as a CSV file.",
        f"and the {say(len(jvm))} JVM demos when scala-cli isn't.")
    has(INDEX, f"and the {say(len(jvm))} JVM demos need [scala-cli]")
    has(PRD, f"become {say(len(insights))} insights, which are churn, cohort retention, a churn training set, "
             "sessions, a funnel and reply rates")
    has(EXAMPLE_README,
        f"a project that has the {say(len(of_orders))} insights run and the {say(len(pins))} splits pinned",
        f"with the {say(len(of_events))} insights over the events as well",
        f"and it loads {say(len(days))} days of them, so the layers before it are as they were",
        f"[The insights layer](#the-insights-layer) runs all {say(len(insights))} in one command.",
        f"| `insights/` | The {say(len(insights))} insight configs. "
        f"{code_listed(readers['config/orders.json'])} read `config/orders.json`, and "
        f"{code_listed(readers['events/app_events.json'])} read `events/app_events.json`.",
        f"and compares the {say(len(of_orders))} insights of the orders with the model and the metric with dbt.")


def test_the_layer_copies_the_folders_of_the_example_and_only_for_the_insights_layer(layer):
    body, whole = inspect.getsource(run.run_insights), Path(run.__file__).read_text()

    for folder, copied in (("insights", run.INSIGHTS_DIR), ("events", run.EVENTS_DIR)):
        assert sorted(path.name for path in (layer.workdir / folder).iterdir() if path.name != ".ldp") == sorted(
            path.name for path in copied.iterdir()), "the folder of the example, and the state that a run keeps in .ldp"
    assert body.count("shutil.copytree(EVENTS_DIR") == whole.count("shutil.copytree(EVENTS_DIR") == 1
    assert body.count("shutil.copytree(INSIGHTS_DIR") == whole.count("shutil.copytree(INSIGHTS_DIR") == 1
    has(CONTRACT, "`run.py` copies the `insights` folder and the `events` folder of the example into the work folder "
                  "for the `insights` layer only, so the gold layer that the other demos build is as it was.")
