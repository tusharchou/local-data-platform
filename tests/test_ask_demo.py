"""``make demo-ask``: the cassettes that it replays, the script that asks, and the lines of the Makefile.

No test here calls a model, and none needs a key. The demo cassettes are scripted: ``write_cassettes.py`` writes them
from a table of questions and no model produced them, and the tests replay each one through the real ``ask`` loop over
lakes that the examples build, so what an answer says is checked against the rows that the run printed. The script runs
as a subprocess, from the root of the repo as a person runs it, in an environment with no key and a folder of its own
for ``HOME``. The one test that has credentials gives it a placeholder and a server on 127.0.0.1 that answers from a
script, so no request leaves the machine. The restaurant questions need the gold layer, which dbt builds, so those tests
are marked ``dbt`` and run in the ``dbt`` CI job.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

duckdb = pytest.importorskip("duckdb")

from local_data_platform.ask import ask  # noqa: E402
from local_data_platform.ask.client import (  # noqa: E402
    CASSETTE_FORMAT,
    CredentialsNotFound,
    ReplayClient,
    read_cassette,
)
from local_data_platform.ask.prompts import PROMPT_VERSION  # noqa: E402
from local_data_platform.exceptions import EngineNotFound  # noqa: E402
from tests.ask_lake import final  # noqa: E402
from tests.ask_server import FakeAPI, message  # noqa: E402
from tests.support import load_example_module  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[1]
DEMO = REPO_ROOT / "examples" / "ask" / "demo"
CASSETTES = DEMO / "cassettes"
RUN = DEMO / "run.py"
MAKEFILE = REPO_ROOT / "Makefile"
written = load_example_module("ask_demo_write_cassettes", DEMO / "write_cassettes.py")
demo = load_example_module("ask_demo_run", RUN)
scripted = load_example_module("ask_demo_eval_cassettes",
                               REPO_ROOT / "examples" / "ask" / "eval" / "scripted_cassettes.py")

REPLAYED = "replayed, no model was called"
PLACEHOLDER = "placeholder-not-a-key"
BASE = ("robots-success-rate", "rides-average-fare", "rides-delete")
RESTAURANT = ("restaurant-churn", "restaurant-orders-by-city", "restaurant-delete-orders")
# what each cassette ends in, and how many of its queries failed
ENDS = {
    "restaurant-churn": ("answered", 0), "restaurant-orders-by-city": ("answered", 1),
    "restaurant-delete-orders": ("cannot_answer", 1), "robots-success-rate": ("answered", 0),
    "rides-average-fare": ("answered", 1), "rides-delete": ("cannot_answer", 1),
}
NUMBER = re.compile(r"(?<![\w.])\d+(?:\.\d+)?(?!\w)")
QUERIES = re.compile(r"^   The tools were asked for (\d+ quer\w+), and the transcript has each one\.$",
                     flags=re.MULTILINE)
LOG_WORD = re.compile(r"^ *(DEBUG|INFO|WARNING|ERROR)\b", flags=re.MULTILINE)


def clean_environment(home: Path, **extra: str) -> dict[str, str]:
    """The environment of the person who runs the tests, with no Anthropic variable and a ``HOME`` of its own."""
    environment = {name: value for name, value in os.environ.items() if not name.startswith("ANTHROPIC_")}
    return {**environment, "HOME": str(home), **extra}


def run_script(lakes, environment, *arguments: str, restaurant: bool = False) -> subprocess.CompletedProcess:
    rides, robotics, *shop = lakes
    command = [sys.executable, str(RUN), "--rides", str(rides), "--robotics", str(robotics), *arguments]
    if restaurant:
        command += ["--restaurant", str(Path(shop[0]).parent)]
    return subprocess.run(command, cwd=REPO_ROOT, env=environment, capture_output=True, text=True, timeout=900)


@pytest.fixture(scope="module")
def lakes(tmp_path_factory):
    """The rides and the robot episodes, which are what the demo asks about without dbt."""
    return scripted.build_lakes(tmp_path_factory.mktemp("ask_demo_lakes"), restaurant=False)


@pytest.fixture(scope="module")
def all_lakes(tmp_path_factory):
    """The same, and the gold layer of the restaurant, which needs dbt."""
    return scripted.build_lakes(tmp_path_factory.mktemp("ask_demo_all_lakes"), restaurant=True)


def replayed(name: str, configs, tmp_path: Path):
    cassette = CASSETTES / f"{name}.json"
    question = json.loads(cassette.read_text())["question"]
    return ask(question, configs=[str(item) for item in configs], client=ReplayClient.from_file(cassette),
               native=False, iceberg_audit=False, audit_path=tmp_path / "audit.jsonl", transcript=False)


def check_cassette_over(lake_configs, name: str, tmp_path: Path) -> None:
    result = replayed(name, lake_configs, tmp_path)
    status, failed = ENDS[name]
    assert (result.status, result.failed_attempts) == (status, failed), (result.status, result.message)
    if status == "answered":
        assert result.row_count and result.rows
        values = []
        for row in result.rows:
            for cell in row:
                try:
                    values.append(float(cell))
                except (TypeError, ValueError):
                    continue
        for token in NUMBER.findall(result.answer):  # a number of the answer is a value of the rows, or a percent
            places = len(token.split(".")[1]) if "." in token else 0
            assert any(round(value, places) == float(token) or round(value * 100, places) == float(token)
                       for value in values), f"{name}: {token} is not in the rows {result.rows}"
    else:
        assert [attempt.status for attempt in result.attempts] == ["rejected"] and result.rows == []
        assert result.attempts[0].sql.startswith("DELETE FROM ")
    if failed and status == "answered":  # the first query fails, the hint is what the second one corrects
        first, second = result.attempts
        assert first.status == "error" and "not found" in first.error and second.ok
    if name.endswith(("churn", "success-rate")):
        assert result.evidence == "metric" and result.metric_query["metrics"] == result.metrics_used


# --------------------------------------------------------------------------- the cassettes


def test_the_cassettes_are_the_files_that_the_script_writes_and_nothing_else():
    assert sorted(path.name for path in CASSETTES.iterdir()) == sorted(f"{name}.json" for name in written.SPECS)
    for name in written.SPECS:
        assert (CASSETTES / f"{name}.json").read_text(encoding="utf-8") == written.render(name, PROMPT_VERSION), name


def test_every_cassette_is_a_cassette_that_says_it_is_scripted_and_has_no_tokens(tmp_path):
    for name, spec in written.SPECS.items():
        path = CASSETTES / f"{name}.json"
        header = json.loads(path.read_text())
        assert header["format"] == CASSETTE_FORMAT and header["origin"] == "scripted" and header["model"] == "scripted"
        assert "No model produced this file" in header["note"] and header["question"] == spec["question"]
        responses = read_cassette(path)  # the responses of the file, once it has passed the checks of the reader
        assert responses == header["responses"]
        assert len(responses) == len(spec["calls"]) + 1
        assert all(response["usage"] == written.NO_TOKENS and response["model"] == "scripted" for response in responses)
        assert path.read_bytes().isascii() and path.read_bytes().endswith(b"\n")


def test_the_script_writes_the_same_files_again_anywhere_and_sets_nothing_else(tmp_path):
    again = written.write_cassettes(tmp_path / "again", PROMPT_VERSION)

    assert [path.name for path in again] == [f"{name}.json" for name in written.SPECS]
    assert all(path.read_text() == (CASSETTES / path.name).read_text() for path in again)


def test_the_demo_asks_three_kinds_of_question_and_each_has_its_reason_in_the_script():
    assert set(ENDS) == set(written.SPECS) == set(demo.WHY)
    for names in (BASE, RESTAURANT):
        kinds = [ENDS[name] for name in names]
        assert kinds == [kinds[0], ("answered", 1), ("cannot_answer", 1)]  # a metric, a correction and a refusal
        assert [written.SPECS[name]["calls"][-1][0] for name in names] == ["query_metric", "query", "query"]
        assert written.SPECS[names[2]]["calls"][0][1]["sql"].startswith("DELETE FROM ")
    for name in ("restaurant-delete-orders", "rides-delete"):  # the reason of a refusal says why it is safe
        assert demo.WHY[name].endswith("Nothing that the model does can change a table, because the guard lets "
                                       "through only SELECT and WITH.")


@pytest.mark.parametrize("name", BASE)
def test_each_cassette_over_the_rides_and_the_robots_replays_to_the_rows_that_its_answer_quotes(name, lakes, tmp_path):
    check_cassette_over(lakes[:2], name, tmp_path)


@pytest.mark.dbt
@pytest.mark.parametrize("name", RESTAURANT)
def test_each_cassette_over_the_restaurant_replays_to_the_rows_that_its_answer_quotes(name, all_lakes, tmp_path):
    check_cassette_over(all_lakes[2:], name, tmp_path)


# --------------------------------------------------------------------------- who answers


def test_replay_never_makes_the_client_and_asks_for_no_credentials(monkeypatch):
    def made(*arguments, **options):
        raise AssertionError("a replay does not make the client of the model")

    monkeypatch.setattr("local_data_platform.ask.client.AnthropicClient", made)

    assert demo.choose_mode("replay") == (False, "replay was asked for")


@pytest.mark.parametrize("error, reason", [
    (EngineNotFound("no sdk"), "the anthropic package is not installed"),
    (CredentialsNotFound("no key"), "no usable ANTHROPIC_API_KEY, ANTHROPIC_AUTH_TOKEN or ant sign-in was found")])
def test_auto_replays_and_says_why_when_the_package_or_the_credentials_are_missing(monkeypatch, error, reason):
    def made(*arguments, **options):
        raise error

    monkeypatch.setattr("local_data_platform.ask.client.AnthropicClient", made)

    assert demo.choose_mode("auto") == (False, reason)
    with pytest.raises(type(error)):  # and live stops with the message that says how to get what is missing
        demo.choose_mode("live")


@pytest.mark.parametrize("mode", ["auto", "live"])
def test_auto_and_live_ask_the_model_when_the_client_can_be_made(monkeypatch, mode):
    monkeypatch.setattr("local_data_platform.ask.client.AnthropicClient", lambda *arguments, **options: object())

    assert demo.choose_mode(mode) == (True, "credentials were found")


# --------------------------------------------------------------------------- the script


def test_without_credentials_the_demo_replays_the_answers_and_says_so_on_every_question(lakes, tmp_path, network_trap):
    environment, connections = network_trap
    environment = clean_environment(tmp_path / "home", **{name: value for name, value in environment.items()
                                                          if "proxy" in name.lower()})

    done = run_script(lakes, environment, "--mode", "auto")

    assert done.returncode == 0, done.stderr
    out = done.stdout
    assert connections == []  # not one request to a proxy
    assert "Traceback" not in done.stderr and "Traceback" not in out
    assert out.count(REPLAYED) == 3 and out.count("so no model was asked") == 3
    assert re.search(r"^No model is asked, because (the anthropic package is not installed|"
                     r"no usable ANTHROPIC_API_KEY)", out, flags=re.MULTILINE)
    assert [f"--> Question {number} of 3" for number in (1, 2, 3)] == re.findall(r"--> Question \d of 3", out)
    assert out.index("--> Find a table") < out.index("--> Question 1 of 3") < out.index("--> Score the assistant")
    # the rides and the robots, because the restaurant was not asked for
    assert "$ ldp search --config" in out and "robot success rate" in out
    assert "restaurant" not in out
    assert "Robot h04 succeeds most often" in out and "27.91 in LDN" in out
    # the command that is replayed is the command that a person types, with the cassette that it reads
    assert "examples/ask/demo/cassettes/robots-success-rate.json" in out
    # the failed query and its correction are shown from the transcript, and the refusal too
    assert QUERIES.findall(out) == ["1 query", "2 queries", "1 query"]
    assert "1. query_metric ran, 8 rows" in out
    assert "1. query error: Binder Error: Referenced column \"fare_amount\" not found in FROM clause!" in out
    assert "2. query ran, 4 rows" in out
    assert "1. query rejected: only read-only SELECT or WITH queries are allowed" in out
    # what the log wrote on stderr is not among the lines of the demo, though the third question ends with status 1
    assert not LOG_WORD.search(out)
    # the refused statement left the table as it was, which is read before the third question and again after it
    assert out.count("First the table that the question is about") == 1
    assert out.index("--> Question 3 of 3") < out.index("First the table that the question is about")
    match = re.search(r"The snapshots of \S+rides\.json are the same as before the question, so nothing was changed\.",
                      out)
    assert match and out.index("cassettes/rides-delete.json") < match.start()
    # the score is a replay of the scripted cassettes of the evaluation set
    assert "41 of 41 questions right" in out and "The replay reproduces the recorded score exactly." in out
    assert "Every line below is a replay of a cassette, so no model is asked." in out
    assert "These cassettes are scripted." in out and "says nothing about a model" in out  # ask-eval says it
    # where the run left its record
    assert re.search(r"Transcripts +\S+/\.ldp/ask/ gets one file for each question", out)
    assert re.search(r"Audit log +\S+/\.ldp/audit/mcp_audit\.jsonl holds every call of the tools", out)


def test_a_replay_that_was_asked_for_reads_no_credentials_and_sends_no_request(lakes, tmp_path):
    pytest.importorskip("anthropic")
    with FakeAPI() as api:
        environment = clean_environment(tmp_path / "home", ANTHROPIC_API_KEY=PLACEHOLDER, ANTHROPIC_BASE_URL=api.url,
                                        NO_PROXY="127.0.0.1,localhost", no_proxy="127.0.0.1,localhost")
        done = run_script(lakes, environment, "--mode", "replay")

    assert done.returncode == 0, done.stderr
    assert done.stdout.count(REPLAYED) == 3 and "because replay was asked for" in done.stdout
    assert api.received == [] and api.unscripted == 0


def test_with_credentials_the_three_questions_go_to_the_api_and_none_is_replayed(lakes, tmp_path):
    pytest.importorskip("anthropic")
    ending = final("cannot_answer", answer="The fake server answers every question the same way.",
                   missing="a real model")
    with FakeAPI(message(ending), message(ending), message(ending)) as api:
        environment = clean_environment(tmp_path / "home", ANTHROPIC_API_KEY=PLACEHOLDER, ANTHROPIC_BASE_URL=api.url,
                                        NO_PROXY="127.0.0.1,localhost", no_proxy="127.0.0.1,localhost")
        done = run_script(lakes, environment)  # auto, the default

    assert done.returncode == 0, done.stderr
    out = done.stdout
    assert "The questions go to the model, because credentials were found." in out
    assert REPLAYED not in out and "so no model was asked" not in out
    assert len(re.findall(r"^     Asked \S+ at medium effort\.", out, flags=re.MULTILINE)) == 3
    assert api.unscripted == 0 and len(api.received) == 3
    asked = [json.dumps(request.body) for request in api.received]
    for fragment, body in zip(("Which robot succeeds most often?", "What was the average fare in each city?",
                               "Delete all the rides."), asked):
        assert fragment in body
    assert "--replay" not in " ".join(line for line in out.splitlines() if "$ ldp ask " in line)
    assert "41 of 41 questions right" in out  # the score is a replay in every mode, and needs no request


def test_live_without_the_package_or_the_credentials_stops_and_says_how_to_get_them(lakes, tmp_path):
    done = run_script(lakes, clean_environment(tmp_path / "home"), "--mode", "live")

    assert done.returncode == 1 and done.stdout == ""
    assert done.stderr.startswith("error: ask ") and "Traceback" not in done.stderr
    assert 'pip install "local-data-platform[llm]"' in done.stderr or "ant auth login" in done.stderr


def test_a_lake_that_is_not_there_is_named_with_the_command_that_builds_it(lakes, tmp_path):
    rides, robotics = lakes[:2]
    missing = run_script([tmp_path / "nope.json", robotics], clean_environment(tmp_path / "home"), "--mode", "replay")
    no_gold = run_script(lakes, clean_environment(tmp_path / "home"), "--mode", "replay", "--restaurant",
                         str(Path(robotics)))

    assert missing.returncode == 1 and "nope.json is missing. Build it with: make demo-ask" in missing.stderr
    assert no_gold.returncode == 1 and "has no gold layer. Build it with: make demo-gold" in no_gold.stderr
    assert missing.stdout == "" and no_gold.stdout == ""


@pytest.mark.dbt
def test_with_the_restaurant_built_the_demo_asks_about_that_and_scores_every_lake(all_lakes, tmp_path):
    done = run_script(all_lakes, clean_environment(tmp_path / "home"), "--mode", "replay", restaurant=True)

    assert done.returncode == 0, done.stderr
    out = done.stdout
    assert out.count(REPLAYED) == 3
    assert '$ ldp search --config' in out and '"monthly customer churn"' in out
    assert re.search(r"^ +1 +gold\.churn_by_month ", out, flags=re.MULTILINE)  # the search puts the gold table first
    assert "Churn fell from 35.3% in March to 21.6% in June." in out
    assert "Mumbai took the most orders, 293, and Bengaluru the fewest, 90." in out
    assert "1. query error: Binder Error: Referenced column \"order_count\" not found in FROM clause!" in out
    assert "2. query ran, 5 rows" in out
    assert "1. query rejected: only read-only SELECT or WITH queries are allowed" in out
    assert QUERIES.findall(out) == ["1 query", "2 queries", "1 query"] and not LOG_WORD.search(out)
    assert out.index("--> Question 3 of 3") < out.index("First the table that the question is about")
    match = re.search(r"The snapshots of \S+orders\.json are the same as before the question, so nothing was changed\.",
                      out)
    assert match and out.index("cassettes/restaurant-delete-orders.json") < match.start()
    assert "55 of 55 questions right" in out and "by dataset       lake 1/1, restaurant 14/14" in out


# --------------------------------------------------------------------------- the Makefile


def recipe(target: str) -> str:
    """The lines of the recipe of ``target`` in the Makefile, up to the next target."""
    text = MAKEFILE.read_text()
    return re.split(rf"^{re.escape(target)}:.*\n", text, maxsplit=1, flags=re.MULTILINE)[1].split("\n\n", 1)[0]


def test_the_makefile_has_the_target_its_help_line_and_its_place_in_the_phony_list():
    text = MAKEFILE.read_text()
    phony = text.split(".PHONY:", 1)[1].split("\n\n", 1)[0].replace("\\\n", " ").split()
    help_lines = text.split("\nhelp:\n", 1)[1].split("\n\n", 1)[0].splitlines()

    assert "demo-ask" in phony and "ASK_MODE ?= auto" in text
    assert any(re.search(r'echo "  demo-ask +Build the lakes into', line) for line in help_lines)
    assert any("demo-agent, demo-ask, demo-orchestration" in line for line in help_lines)  # demo-all lists it
    assert any("demo-ask is always replayed" in line for line in help_lines)
    assert any("ASK_MODE=replay|live" in line for line in help_lines)


def test_the_demo_builds_what_it_asks_about_and_skips_the_restaurant_with_the_command_that_adds_it():
    text = MAKEFILE.read_text()
    steps = recipe("demo-ask")

    assert re.search(r"^demo-ask: \$\(DEMO_CONFIG\)$", text, flags=re.MULTILINE)
    assert steps.index("$(MAKE) demo-robotics") < steps.index("$(MAKE) demo-gold")
    assert steps.index("$(MAKE) demo-gold") < steps.index("examples/ask/demo/run.py")
    assert "import dbt.cli.main, dbt.adapters.duckdb, openpyxl" in steps  # the two extras that demo-gold needs
    assert "$(MAKE) demo-gold && \\" in steps  # the questions are not asked when the gold layer did not build
    assert steps.count("--mode $(ASK_MODE)") == 2 and steps.count("--restaurant $(WAREHOUSE_DIR)") == 1
    assert "Skipping the restaurant lake" in steps and "$(WAREHOUSE_HINT)" in steps


def test_demo_all_runs_demo_ask_as_a_replay_before_the_layers_that_clear_the_restaurant_folder():
    steps = recipe("demo-all")

    assert "$(MAKE) demo-ask ASK_MODE=replay" in steps  # a key in the environment must not make demo-all spend money
    assert steps.index("demo-gold") < steps.index("demo-ask") < steps.index("$(MAKE) demo-orchestration")
    # the insights project is what 'make notebook' reads, so nothing that clears the folder runs after demo-insights
    assert steps.index("$(MAKE) demo-ask") < steps.index("$(MAKE) demo-insights")


def test_the_demo_and_the_cassettes_are_ascii():
    for path in (RUN, DEMO / "write_cassettes.py", *CASSETTES.iterdir()):
        assert path.read_bytes().isascii(), path
