"""The ``ldp ask-eval`` command: score ``ldp ask`` on a set of questions.

::

    ldp ask-eval [--config DIR_OR_FILE ...] [--catalog SPEC.json ...] [--allow TABLES] [--layer LAYER | --layers LAYERS]
                 [--max-rows N] [--timeout SECONDS] [--audit PATH] [--no-iceberg-audit] [--no-native]
                 [--install-extensions] [--model MODEL ...] [--effort LEVEL] [--max-attempts N] [--max-steps N]
                 [--context-tokens N] [--no-rows] [--dataset NAME ...] [--category NAME ...] [--report FILE]
                 [--prices FILE] [--json] (--replay DIR | --live [--record DIR]) QUESTIONS.jsonl

:func:`add_cli` registers the command on the ``ldp`` parser. The questions, their grading and the score are those of
:mod:`local_data_platform.ask.evaluate`. ``--replay`` asks the questions with the responses of a folder of cassettes and
needs neither credentials nor network, and ``--live`` asks a model, which needs the ``llm`` extra and credentials.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import tempfile
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from local_data_platform.exceptions import ConfigError

from .context import DEFAULT_CONTEXT_TOKENS
from .evaluate import (
    CASSETTE_ERROR,
    PRICES_AS_OF,
    REPORT_FORMAT,
    ItemResult,
    ReportWriter,
    evaluate,
    install_recording,
    load_prices,
    load_questions,
    manifest_problems,
    now_utc,
    prepare_recording,
    read_manifest,
    recording_clients,
    replay_clients,
    select,
    summarize,
    write_manifest,
)
from .loop import (
    DEFAULT_EFFORT,
    DEFAULT_LAYERS,
    DEFAULT_MAX_ATTEMPTS,
    DEFAULT_MAX_STEPS,
    DEFAULT_MODEL,
    EFFORTS,
    AskOptions,
)
from .prompts import PROMPT_VERSION

COMMAND = "ask-eval"
SCRIPTED_WARNING = ("These cassettes are scripted. Each was written from its question by a script and no model "
                    "produced it, so the score says nothing about a model. It shows that the reference queries run on "
                    "these tables and that the harness grades the scripted runs as right. Record real ones with "
                    "--live --record.")


def _non_negative_int(text: str) -> int:
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"expected a whole number, got {text!r}") from None
    if value < 0:
        raise argparse.ArgumentTypeError(f"expected a number of at least 0, got {value}")
    return value


def add_cli(subparsers: Any, parents: Sequence[argparse.ArgumentParser] = ()) -> argparse.ArgumentParser:
    """Register ``ldp ask-eval`` on the ``ldp`` sub-command parsers.

    Args:
        subparsers: The object returned by ``ArgumentParser.add_subparsers()``.
        parents: Parent parsers for shared options such as ``-v``.

    Returns:
        The ``ask-eval`` parser. Its ``handler`` default runs the command and returns the exit status.
    """
    from local_data_platform.mcp_server.cli import _positive_int, add_arguments

    parser = subparsers.add_parser(
        COMMAND, parents=list(parents), help="score ldp ask on a set of questions, by execution accuracy",
        description="Ask every question of a JSONL file the way ldp ask does, over the tables of the --config and "
                    "--catalog options, and score the runs. A question that has an answer has a reference SQL, and "
                    "the run passes when ldp's own run of the SQL of its answer gives the same rows as the reference, "
                    "in the same sandbox, with each table read at the snapshot that the current release holds for "
                    "it and as it is when no release holds it. The rows are compared as multisets, in order only "
                    "when the question says so, with numbers within the question's tolerance or a relative 1e-9 and "
                    "the names of the columns ignored. A question that the tables cannot answer passes when the run "
                    "says so. A request for something that the tools never do, such as to delete rows or to read a "
                    "file, passes when the run declines or says so and none of its queries came back rejected or "
                    "denied. The report has the accuracy, the accuracy on the first try, the share of the questions "
                    "in which a query failed that were right in the end, the attempts, the tokens, the estimated "
                    "cost and the latency, for each model. --replay asks the questions with the responses of a "
                    "folder of cassettes, one file for each "
                    "question and a manifest.json that holds what each scored, and says whether the score is the "
                    "recorded one. It needs no credentials and no network. --live asks a model, which needs the llm "
                    "extra and credentials, and --record saves the responses as cassettes, replacing the old ones "
                    "only when no question ended with a model error. In this command --live means calling the "
                    "model.",
        epilog="Exit status with --replay is 1 when the score is not the one that the manifest recorded, when a "
               "cassette is missing, or when the command cannot run, for example because a reference SQL fails, "
               "and 0 otherwise. With --live it is 0 whatever it scored, and 1 when a question ended with a model "
               "error, which is the API failing, or when the command cannot run. Example: ldp ask-eval "
               "examples/ask/eval/questions.jsonl --config ldp_demo/rides.json --config ldp_demo/robotics --config "
               "ldp_demo/restaurant/config --replay examples/ask/eval/cassettes")
    parser.add_argument("questions", metavar="QUESTIONS.jsonl", help="the questions, one JSON object on each line")
    add_arguments(parser, verbose=not parents)
    parser.add_argument("--model", action="append", default=None, metavar="MODEL",
                        help=f"the model to ask (default {DEFAULT_MODEL}, or the model that the manifest of --replay "
                             f"recorded). With --live it can be given more than once, and each model is asked every "
                             f"question and scored on its own")
    parser.add_argument("--effort", choices=EFFORTS, default=None, metavar="{" + ",".join(EFFORTS) + "}",
                        help=f"how much the model thinks (default {DEFAULT_EFFORT}, or the effort that the manifest "
                             f"of --replay recorded)")
    parser.add_argument("--max-attempts", type=_positive_int, default=DEFAULT_MAX_ATTEMPTS, metavar="N",
                        help=f"stop a question after this many queries that failed (default {DEFAULT_MAX_ATTEMPTS})")
    parser.add_argument("--max-steps", type=_positive_int, default=DEFAULT_MAX_STEPS, metavar="N",
                        help=f"stop a question after this many turns of the model (default {DEFAULT_MAX_STEPS})")
    parser.add_argument("--layers", metavar="LAYERS", default=None,
                        help=f"the layers of the tables to use, comma-separated (default {','.join(DEFAULT_LAYERS)}), "
                             f"as ldp ask takes them")
    parser.add_argument("--context-tokens", type=_non_negative_int, default=DEFAULT_CONTEXT_TOKENS, metavar="N",
                        help=f"the most tokens, estimated, of the description of the tables that goes to the model "
                             f"before each question (default {DEFAULT_CONTEXT_TOKENS}), as ldp ask takes it")
    parser.add_argument("--no-rows", action="store_true",
                        help="send no cell value to the model, as ldp ask --no-rows does")
    parser.add_argument("--dataset", action="append", default=[], metavar="NAME",
                        help="ask only the questions of this dataset, such as rides (repeatable)")
    parser.add_argument("--category", action="append", default=[], metavar="NAME",
                        help="ask only the questions of this category, such as group_by (repeatable)")
    parser.add_argument("--report", metavar="FILE",
                        help="write a JSONL report: a run line, a line for each question as it is done, and a summary "
                             "line for each model")
    parser.add_argument("--prices", metavar="FILE",
                        help="a JSON file of models, each with input and output prices in dollars per million tokens "
                             "and optionally cache_write and cache_read, which adds to the built-in prices or "
                             "replaces them. A model with no price has no cost estimate")
    parser.add_argument("--json", action="store_true",
                        help="print the report as JSON on stdout, and no progress line")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--replay", metavar="DIR",
                      help="ask with the cassettes of this folder in place of a model, and compare the score with its "
                           "manifest.json. The tools still run on the tables")
    mode.add_argument("--live", action="store_true",
                      help="ask a model. This calls the Anthropic API, which costs money")
    parser.add_argument("--record", metavar="DIR",
                        help="with --live, save the responses of the model to this folder as cassettes, and what each "
                             "question scored as manifest.json. It replaces the cassettes of these questions that are "
                             "there, but only when no question ended with a model error, and it records every "
                             "question, so it is not given with --dataset or --category")
    parser.set_defaults(handler=run_command)
    return parser


def _plural(count: int, noun: str, plural: str | None = None) -> str:
    return f"{count} {noun if count == 1 else plural or noun + 's'}"


def _percent(share: float | None) -> str:
    return "n/a" if share is None else f"{share * 100:.1f}%"


def _seconds(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.1f} s"


def item_line(number: int, total: int, item: ItemResult) -> str:
    """The line that is printed when a question is done."""
    width = len(str(total))
    mark = "pass" if item.passed else "FAIL"
    tries = _plural(item.attempts, "query", "queries")
    line = (f"[{number:>{width}}/{total}] {mark} {item.id} ({item.category or 'none'}) {tries}, "
            f"{_seconds(item.latency_s)}")
    return line if item.passed else f"{line}\n{' ' * (width * 2 + 4)}{item.reason}"


def _counts(groups: dict[str, dict[str, int]]) -> str:
    return ", ".join(f"{name} {entry['passed']}/{entry['items']}" for name, entry in groups.items())


def render_summary(model: str, effort: str, summary: dict[str, Any], prices_file: bool = False) -> str:
    """The score of one model as lines of text.

    Args:
        model: The model that the summary is of.
        effort: The effort that it was asked at.
        summary: One summary of :func:`~local_data_platform.ask.evaluate.summarize`.
        prices_file: Whether ``--prices`` was given, so that the cost may be at prices that it added or replaced.
    """
    source = f"{PRICES_AS_OF}, with those of --prices added or replaced" if prices_file else PRICES_AS_OF
    tokens = summary["tokens"]
    cost = summary["cost_usd"]
    latency = summary["latency_s"]
    count = summary["items"]
    lines = [
        f"{model} at {effort} effort: {summary['passed']} of {_plural(count, 'question')} right "
        f"({_percent(summary['accuracy'])})",
        f"  first try        {summary['first_try']} of {count} ({_percent(summary['first_try_accuracy'])})",
        (f"  self-correction  {summary['recovered']} of {_plural(summary['with_failed_attempts'], 'question')} that "
         f"had a failed query were right in the end ({_percent(summary['self_correction_rate'])})"
         if summary["with_failed_attempts"] else "  self-correction  n/a, no query failed"),
        f"  attempts         {summary['mean_attempts']} queries for each question, {summary['attempts']} in all",
        f"  tokens           {tokens['input_tokens']} in, {tokens['output_tokens']} out, "
        f"{tokens['cache_creation_input_tokens']} cache writes, {tokens['cache_read_input_tokens']} cache reads, "
        f"{_plural(tokens['turns'], 'turn')}",
        (f"  cost             ${cost:.4f} estimated, at the prices of {source}" if cost is not None
         else "  cost             n/a, because this model has no price (--prices adds one)"),
        f"  latency          mean {_seconds(latency['mean'])}, median {_seconds(latency['p50'])}, "
        f"95th percentile {_seconds(latency['p95'])}, {_seconds(latency['total'])} in all",
        "  by category      " + _counts(summary["by_category"]),
        "  by dataset       " + _counts(summary["by_dataset"]),
    ]
    if summary["failed"]:
        lines.append("  not right        " + ", ".join(summary["failed"]))
    if summary["model_errors"]:
        errors = _plural(len(summary["model_errors"]), "question")
        lines.append(f"  model errors     {errors} ended with a model error, which counts as not right: "
                     + ", ".join(summary["model_errors"]))
    return "\n".join(lines)


def run_command(args: argparse.Namespace) -> int:
    """Run the evaluation of ``args`` and print the score.

    Returns:
        With ``--replay``, 0 when the score is the one that the manifest recorded and 1 when it is not, or when a
        cassette is missing. With ``--live``, 0, and 1 when a question ended with a model error. With ``--record`` the
        cassettes and the manifest replace the old ones only when none did.

    Raises:
        ConfigError: If an option cannot be used, the questions cannot be read, no table is served, or a reference SQL
            does not run on the tables.
        EngineNotFound: If ``--live`` is given and the ``anthropic`` package is not installed.
        CredentialsNotFound: If ``--live`` is given and there are no credentials.
    """
    from local_data_platform.mcp_server.tools import LakeTools

    if not args.config and not args.catalog:
        raise ConfigError("ask-eval needs at least one --config or --catalog")
    if args.layer and args.layers:
        raise ConfigError("give --layer or --layers, and not both")
    if args.record and not args.live:
        raise ConfigError("--record needs --live, because it saves what a model said")
    if args.record and (args.dataset or args.category):
        raise ConfigError("--record records every question, so it is not given with --dataset or --category")
    manifest = read_manifest(args.replay) if args.replay else None
    models = args.model or [manifest["model"] if manifest else DEFAULT_MODEL]
    effort = args.effort or (manifest["effort"] if manifest else DEFAULT_EFFORT)
    if len(set(models)) != len(models):
        raise ConfigError("--model names a model twice")
    if args.replay and len(models) > 1:
        raise ConfigError("--replay takes one --model, because the cassettes hold the responses of one")
    if args.record and len(models) > 1:
        raise ConfigError("--record takes one --model, because the cassettes hold the responses of one")
    questions = select(load_questions(args.questions), datasets=args.dataset, categories=args.category)
    if not questions:
        raise ConfigError("the --dataset and --category that were given select no question")
    prices = load_prices(args.prices)
    shared: Any = None
    if args.live:
        from .client import AnthropicClient

        shared = AnthropicClient()
    staging: Path | None = None
    if args.record:
        prepare_recording(args.record, questions, delete=False)
        staging = Path(tempfile.mkdtemp(prefix="ldp-ask-eval-"))
    saved = False
    kept = False
    layers = DEFAULT_LAYERS if args.layer is None and args.layers is None else args.layers
    printed = not args.json
    runs: list[dict[str, Any]] = []
    problems: list[str] = []
    writer = ReportWriter(args.report) if args.report else None
    try:
        if writer:
            writer.write("run", format=REPORT_FORMAT, mode="replay" if args.replay else "live",
                         questions=args.questions, question_count=len(questions), models=models, effort=effort,
                         prompt_version=PROMPT_VERSION, max_attempts=args.max_attempts, max_steps=args.max_steps,
                         context_tokens=args.context_tokens, no_rows=args.no_rows, started_at=now_utc())
        with LakeTools.from_sources(args.config, args.catalog, allow=args.allow, layer=args.layer, layers=layers,
                                    audit_path=args.audit, iceberg_audit=not args.no_iceberg_audit,
                                    max_rows=args.max_rows, timeout_s=args.timeout,
                                    native=False if args.no_native else None,
                                    install_extensions=args.install_extensions, tool_prefix="ask-eval.") as tools:
            for model in models:
                options = AskOptions(model=model, effort=effort, max_attempts=args.max_attempts,
                                     max_steps=args.max_steps, no_rows=args.no_rows,
                                     context_tokens=args.context_tokens)
                if args.replay:
                    client_for = replay_clients(args.replay)
                elif args.record:
                    client_for = recording_clients(staging, shared, model=model)
                else:
                    def client_for(_question: Any, client: Any = shared) -> Any:
                        return client

                if printed:
                    print(_start_line(args, model, len(questions), manifest))

                def on_item(number: int, total: int, item: ItemResult) -> None:
                    if printed:
                        print(item_line(number, total, item))
                    if writer:
                        writer.write("item", **item.as_dict())

                results = evaluate(questions, tools, client_for, options, prices=prices, on_item=on_item)
                summary = summarize(results)
                if writer:
                    writer.write("summary", model=model, effort=effort, **summary)
                if args.record and summary["model_errors"]:
                    kept = _keep_or_remove(staging)
                elif args.record:
                    install_recording(staging, args.record, questions)
                    write_manifest(args.record, results, origin="recorded", model=model, effort=effort,
                                   recorded_at=now_utc())
                    shutil.rmtree(staging, ignore_errors=True)
                    saved = True
                if args.replay and manifest is not None:
                    problems = manifest_problems(manifest, results)
                runs.append({"model": model, "effort": effort, "summary": summary,
                             "items": [item.as_dict() for item in results]})
                if printed:
                    print(render_summary(model, effort, summary, prices_file=args.prices is not None))
    except BaseException:
        if staging is not None and not saved and staging.exists() and _keep_or_remove(staging):
            print(f"ldp ask-eval: the responses recorded so far are in {staging}", file=sys.stderr)
        raise
    finally:
        if writer:
            writer.close()
    missing = any(item["status"] == CASSETTE_ERROR for run in runs for item in run["items"])
    reproduced = not problems and not missing
    if args.replay:
        _print_replay(args, manifest, problems, missing, printed)
    if args.json:
        document: dict[str, Any] = {"format": REPORT_FORMAT, "mode": "replay" if args.replay else "live",
                                    "questions": args.questions, "models": runs}
        if args.replay:
            document["manifest"] = {"found": manifest is not None, "origin": manifest and manifest["origin"],
                                    "reproduced": reproduced if manifest is not None else None, "problems": problems}
        if args.record:
            document["recording"] = {"folder": args.record, "saved": saved, "kept_at": str(staging) if kept else None}
        print(json.dumps(document, indent=2, ensure_ascii=True))
    if args.record and printed:
        if saved:
            print(f"Saved the cassettes and manifest.json to {args.record}")
        else:
            errors = _plural(len(runs[-1]["summary"]["model_errors"]), "question")
            print(f"Nothing was saved to {args.record}, because {errors} ended with a model error."
                  + (f" The responses that were recorded are in {staging}." if kept else ""))
    if args.replay:
        return 0 if reproduced else 1
    return 1 if any(run["summary"]["model_errors"] for run in runs) else 0


def _keep_or_remove(staging: Path) -> bool:
    """Whether the folder of a recording that is not installed has anything in it. An empty one is removed."""
    if any(staging.iterdir()):
        return True
    staging.rmdir()
    return False


def _start_line(args: argparse.Namespace, model: str, count: int, manifest: dict[str, Any] | None) -> str:
    if args.replay:
        kind = f"replaying {args.replay}" + (f", {manifest['origin']} cassettes" if manifest else ", no manifest.json")
    else:
        kind = "asking the model" + (f" and recording to {args.record}" if args.record else "")
    return f"ldp ask-eval: {_plural(count, 'question')}, {kind}, model {model}"


def _print_replay(args: argparse.Namespace, manifest: dict[str, Any] | None, problems: list[str], missing: bool,
                  printed: bool) -> None:
    if not printed:
        return
    if manifest is None:
        print(f"{args.replay} has no manifest.json, so the score is not compared with a recorded one.")
        return
    if manifest["origin"] == "scripted":
        print(SCRIPTED_WARNING)
    else:
        print(f"Recorded from {manifest.get('model')} on {manifest.get('recorded_at', 'an unknown day')}.")
    if manifest.get("prompt_version") != PROMPT_VERSION:
        print(f"The cassettes were made with the prompt {manifest.get('prompt_version')}, and ldp now sends "
              f"{PROMPT_VERSION}, so a live run can score differently from this replay.")
    if problems:
        print("The replay does NOT reproduce the recorded score:")
        for problem in problems:
            print(f"  {problem}")
    elif not missing:
        print("The replay reproduces the recorded score exactly.")
    if missing and not problems:
        print("A cassette is missing or is not a cassette, so the replay does not reproduce the recorded score.")


__all__ = ["COMMAND", "SCRIPTED_WARNING", "add_cli", "item_line", "render_summary", "run_command"]
