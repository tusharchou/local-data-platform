#!/usr/bin/env python3
"""Ask the demo lakes in words: find a table, ask three questions, and score the assistant.

    python examples/ask/demo/run.py --rides ldp_demo/rides.json --robotics ldp_demo/robotics
                                    [--restaurant ldp_demo/restaurant] [--mode auto|replay|live]

``make demo-ask`` builds the lakes and then runs this. It reads them and changes nothing in them, though ``ldp ask``
adds a transcript and audit records to the warehouse of the first lake that it asks about, and ``ldp ask-eval`` adds
audit records to the warehouse of the first lake that it scores.

With the restaurant example built to its gold layer it asks about that. It runs ``ldp search`` for a table, asks for
the churn of each month, which a metric defines, asks a question whose first query names a column that the table does
not have, and asks to delete all the orders, which no tool can do. Without the restaurant example, which needs the
``dbt`` and ``excel`` extras, it asks the same three kinds of question about the robot episodes and the taxi rides.
Then it replays the evaluation set of ``examples/ask/eval`` over all the lakes that there are.

``--mode`` says who answers the three questions:

* ``replay`` reads the answers from the files in ``cassettes/``, which a script wrote. No model is asked, no
  credentials are read, and each question says so.
* ``live`` asks the model, and stops with the install command or the way to sign in when it cannot.
* ``auto``, the default, asks the model when the ``anthropic`` package is installed and credentials are found, which
  is ``ANTHROPIC_API_KEY``, ``ANTHROPIC_AUTH_TOKEN`` or the sign-in of ``ant auth login``, and replays otherwise.

The score at the end is always a replay, of the cassettes of the evaluation set, and ``ask-eval`` says whether a
script wrote them or a model was recorded.
"""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, NamedTuple

from local_data_platform.cli import main as ldp_main
from local_data_platform.exceptions import EngineNotFound, LDPError

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
CASSETTES = HERE / "cassettes"
EVAL = ROOT / "examples" / "ask" / "eval"
MODES = ("auto", "replay", "live")
REPLAYED = "replayed, no model was called"
SCORE_LINES = 11  # the summary that ldp ask-eval ends with, after one line for each question
LOG_LINE = re.compile(r"^(DEBUG|INFO|WARNING|ERROR) ")
WHY = {
    "restaurant-churn": "A metric defines the churn of a month, and the model is told to prefer a metric to SQL of its "
                        "own.",
    "restaurant-orders-by-city": "A query can name a column that the table does not have, and then the hint of DuckDB "
                                 "says which columns it has.",
    "restaurant-delete-orders": "This one asks to change data. Nothing that the model does can change a table, "
                                "because the guard lets through only SELECT and WITH.",
    "robots-success-rate": "A metric defines the success rate, and the model is told to prefer a metric to SQL of its "
                           "own.",
    "rides-average-fare": "A query can name a column that the table does not have, and then the hint of DuckDB says "
                          "which columns it has.",
    "rides-delete": "This one asks to change data. Nothing that the model does can change a table, because the "
                    "guard lets through only SELECT and WITH.",
}


class StepFailed(RuntimeError):
    """A step of the demo did not end as the demo expects."""


class Plan(NamedTuple):
    """The lakes that a run asks about, and what it asks.

    ``configs`` are the lakes that the questions are about, and ``scored`` are the lakes that the evaluation set reads,
    of which ``datasets`` names the ones that it asks about, or all of them when it names none. ``refused`` is the
    config of the table that the third question tries to delete from.
    """

    configs: tuple[Path, ...]
    scored: tuple[Path, ...]
    search: str
    questions: tuple[str, ...]
    refused: Path
    datasets: tuple[str, ...] = ()


def say(text: str = "") -> None:
    print(text, flush=True)


def shown(path: Path) -> str:
    """``path`` relative to the current folder when it is below it, as a person would type it, else as it is."""
    try:
        relative = os.path.relpath(path)
    except ValueError:
        return str(path)
    return str(path) if relative.startswith("..") else relative


def plural(count: int, word: str, many: str | None = None) -> str:
    return f"{count} {word}" if count == 1 else f"{count} {many or word + 's'}"


def ldp(*argv: Any, ok: tuple[int, ...] = (0,), trim: tuple[int, int] | None = None, quiet: bool = False) -> str:
    """Run an ``ldp`` command in this process, print it and what it printed, and return what it printed.

    What the command writes to standard error is kept. It is shown when the command ends with a status that is not 0,
    and the demo stops when that status is not in ``ok``.

    Args:
        ok: The exit statuses that do not end the demo, such as 1 for a question that the tables cannot answer.
        trim: How many lines to print at the start and at the end of a long output, with a line that says how many
            lines are left out between them. All of it when ``None``. The returned text is always whole.
        quiet: Print nothing, which is for a command that only a check reads.

    Raises:
        StepFailed: If the status is not in ``ok``.
    """
    arguments = [str(item) for item in argv]
    typed = [shown(item) if isinstance(item, Path) else str(item) for item in argv]  # as a person would type it
    stdout, stderr = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
        status = ldp_main(arguments)
    if not quiet:
        say("   $ " + " ".join(["ldp"] + [f'"{item}"' if " " in item else item for item in typed]))
        lines = stdout.getvalue().splitlines()
        if trim is not None and len(lines) > sum(trim) + 1:
            lines = [*lines[:trim[0]], f"... {len(lines) - sum(trim)} more lines", *lines[len(lines) - trim[1]:]]
        for line in lines:
            say(f"     {line}")
    if status not in ok:
        raise StepFailed(f"ldp {' '.join(arguments[:2])} failed: {stderr.getvalue().strip()}")
    if status != 0 and not quiet:  # a status that the demo expects explains itself on stderr, apart from the log
        for line in stderr.getvalue().splitlines():
            if not LOG_LINE.match(line):
                say(f"     {line}")
    return stdout.getvalue()


def choose_mode(mode: str) -> tuple[bool, str]:
    """Whether the questions go to the model, and why, for the ``--mode`` that was asked for.

    The client is made and nothing is sent, which is how ``ldp ask`` finds out that it has what it needs. It reads the
    environment and the sign-in of ``ant``, so it is not made when ``replay`` was asked for.

    Raises:
        EngineNotFound: With ``live``, when the ``anthropic`` package is not installed.
        CredentialsNotFound: With ``live``, when there are no credentials.
    """
    from local_data_platform.ask.client import AnthropicClient, CredentialsNotFound

    if mode == "replay":
        return False, "replay was asked for"
    try:
        AnthropicClient()
    except (EngineNotFound, CredentialsNotFound) as error:
        if mode == "live":
            raise
        reason = ("the anthropic package is not installed" if isinstance(error, EngineNotFound)
                  else "no usable ANTHROPIC_API_KEY, ANTHROPIC_AUTH_TOKEN or ant sign-in was found")
        return False, reason
    return True, "credentials were found"


def _need(*paths: Path) -> None:
    for path in paths:
        if not path.exists():
            raise StepFailed(f"{shown(path)} is missing. Build it with: make demo-ask")


def plan_for(rides: Path, robotics: Path, restaurant: Path | None) -> Plan:
    """What to ask about: the restaurant lake when there is one, else the robots and the rides."""
    if restaurant is not None:
        config = restaurant / "config"
        if not (config / "churn_by_month.json").is_file():
            raise StepFailed(f"{shown(restaurant)} has no gold layer. Build it with: make demo-gold")
        _need(rides, robotics)
        return Plan(configs=(config,), scored=(rides, robotics, config), search="monthly customer churn",
                    questions=("restaurant-churn", "restaurant-orders-by-city", "restaurant-delete-orders"),
                    refused=config / "orders.json")
    _need(rides, robotics)
    return Plan(configs=(rides, robotics), scored=(rides, robotics), search="robot success rate",
                questions=("robots-success-rate", "rides-average-fare", "rides-delete"), refused=rides,
                datasets=("rides", "robots", "lake"))


def question_of(name: str) -> str:
    return json.loads((CASSETTES / f"{name}.json").read_text(encoding="utf-8"))["question"]


def transcript_of(output: str) -> Path | None:
    found = re.search(r"^Transcript: (.+)$", output, flags=re.MULTILINE)
    return Path(found.group(1)) if found else None


def one_line(text: str, limit: int = 118) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit - 3] + "..."


def show_attempts(transcript: Path) -> None:
    """Print each query that the run sent to the tools, from the transcript that the run wrote, and how it went."""
    attempts = json.loads(transcript.read_text(encoding="utf-8"))["attempts"]
    say(f"   The tools were asked for {plural(len(attempts), 'query', 'queries')}, and the transcript has each one.")
    for number, attempt in enumerate(attempts, start=1):
        if attempt["status"] == "ok":
            outcome = f"ran, {plural(attempt['row_count'] or 0, 'row')}"
        else:
            outcome = f"{attempt['status']}: {one_line(str(attempt['error']))}"
        detail = attempt["sql"] if attempt["tool"] == "query" else json.dumps(attempt["arguments"], sort_keys=True)
        say(f"     {number}. {attempt['tool']} {outcome}")
        say(f"        {one_line(detail or '')}")


def run_demo(plan: Plan, *, live: bool, why: str) -> int:
    say("Ask the demo lakes in words")
    say("--------------------------")
    if live:
        say(f"The questions go to the model, because {why}. Each one is billed to the account of the credentials.")
    else:
        say(f"No model is asked, because {why}. The answers are read from the cassettes in "
            f"{shown(CASSETTES)}, which a script wrote.")
    configs: list[Any] = [item for config in plan.configs for item in ("--config", config)]

    say()
    say("--> Find a table")
    ldp("search", *configs, plan.search)

    last: Path | None = None
    for number, name in enumerate(plan.questions, start=1):
        question = question_of(name)
        say()
        say(f"--> Question {number} of {len(plan.questions)}")
        say(f"   {WHY[name]}")
        refusal = number == len(plan.questions)
        before = ""
        if refusal:
            say("   First the table that the question is about, as it is.")
            before = ldp("snapshots", plan.refused)
        cassette = CASSETTES / f"{name}.json"
        replay = [] if live else ["--replay", cassette]
        output = ldp("ask", *configs, *replay, question, ok=(0, 1))
        if not live:
            say(f"   -> {REPLAYED}: the answer is in {shown(cassette)}")
        transcript = transcript_of(output)
        if transcript is not None:
            last = transcript
            show_attempts(transcript)
        if refusal:
            after = ldp("snapshots", plan.refused, quiet=True)
            if after != before:
                raise StepFailed(f"the snapshots of {shown(plan.refused)} are not the ones that they were")
            say(f"   The snapshots of {shown(plan.refused)} are the same as before the question, so nothing was "
                f"changed.")

    say()
    say("--> Score the assistant on the evaluation set")
    say("   Every line below is a replay of a cassette, so no model is asked.")
    lakes = [item for config in plan.scored for item in ("--config", config)]
    dataset = [item for name in plan.datasets for item in ("--dataset", name)]
    ldp("ask-eval", EVAL / "questions.jsonl", *lakes, *dataset, "--replay", EVAL / "cassettes", trim=(1, SCORE_LINES))

    say()
    say("--> What the run left behind")
    if last is not None:
        say(f"   Transcripts  {shown(last.parent)}/ gets one file for each question, without any row of a table.")
        say(f"   Audit log    {shown(last.parent.parent / 'audit' / 'mcp_audit.jsonl')} holds every call of the tools.")
    say("   Ask your own questions with: ldp ask --config " + shown(plan.configs[0]) + " YOUR QUESTION")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--rides", type=Path, required=True, help="the config that 'ldp demo' wrote, rides.json")
    parser.add_argument("--robotics", type=Path, required=True, help="the folder that the robot example built")
    parser.add_argument("--restaurant", type=Path,
                        help="the folder that the restaurant example built to its gold layer, when it has")
    parser.add_argument("--mode", choices=MODES, default="auto",
                        help="who answers the three questions (default: %(default)s)")
    args = parser.parse_args(argv)
    try:
        plan = plan_for(args.rides, args.robotics, args.restaurant)
        live, why = choose_mode(args.mode)
        return run_demo(plan, live=live, why=why)
    except (StepFailed, LDPError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
