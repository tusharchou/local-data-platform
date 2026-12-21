"""The ``ldp ask`` command: ask a question about the tables in words, and get an answer that is confirmed by a query.

::

    ldp ask [--config DIR_OR_FILE ...] [--catalog SPEC.json ...] [--allow TABLES] [--layer LAYER | --layers LAYERS]
            [--max-rows N] [--timeout SECONDS] [--audit PATH] [--no-iceberg-audit] [--no-native] [--install-extensions]
            [--model MODEL] [--effort LEVEL] [--max-attempts N] [--max-steps N] [--context-tokens N] [--no-rows]
            [--live] [--json] [--record FILE | --replay FILE] QUESTION [QUESTION ...]

:func:`add_cli` registers the command on the ``ldp`` parser. It takes the options of ``ldp mcp`` that say which tables
to read and how, and adds the ones of the model and of the loop. The command needs the ``llm`` extra and credentials,
except with ``--replay``, which reads the responses of an earlier run from a file and needs neither.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from typing import Any

from local_data_platform.exceptions import ConfigError

from .context import DEFAULT_CONTEXT_TOKENS
from .loop import DEFAULT_EFFORT, DEFAULT_LAYERS, DEFAULT_MAX_ATTEMPTS, DEFAULT_MAX_STEPS, DEFAULT_MODEL, EFFORTS
from .result import ANSWERED, CANNOT_ANSWER, AskResult

COMMAND = "ask"
SQL_INDENT = "  "


def _non_negative_int(text: str) -> int:
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"expected a whole number, got {text!r}") from None
    if value < 0:
        raise argparse.ArgumentTypeError(f"expected a number of at least 0, got {value}")
    return value


def add_cli(subparsers: Any, parents: Sequence[argparse.ArgumentParser] = ()) -> argparse.ArgumentParser:
    """Register ``ldp ask`` on the ``ldp`` sub-command parsers.

    Args:
        subparsers: The object returned by ``ArgumentParser.add_subparsers()``.
        parents: Parent parsers for shared options such as ``-v``.

    Returns:
        The ``ask`` parser. Its ``handler`` default runs the command and returns the exit status.
    """
    from local_data_platform.mcp_server.cli import _positive_int, add_arguments

    parser = subparsers.add_parser(
        COMMAND, parents=list(parents), help="ask a question about the tables, and get an answer that a query confirms",
        description="Ask a question in words. A model reads the tables through the read-only tools of ldp mcp, which "
                    "means the same guard, sandbox, allowlist, row cap and audit log, writes the SQL, and corrects it "
                    "when it fails. It is told to prefer a metric that a metrics file defines to SQL of its own. Then "
                    "ldp runs the SQL of the answer itself, and prints that SQL, its rows and the answer, so the rows "
                    "are what the SQL gave and not numbers that the model typed into its answer. ldp checks that the "
                    "SQL ran and read a table, and not that it is the right SQL, so read it. The tables are read at "
                    "the snapshots of the current release, as ldp report and ldp metrics query read them, or as they "
                    "are now with --live. A question that the tables cannot answer is said so, and no tool of the "
                    "model changes a table. A run appends its calls to the audit log of ldp mcp, a file and the "
                    "_ldp.audit table, and --no-iceberg-audit leaves the table alone. It needs the llm extra, pip "
                    'install "local-data-platform[llm]", and credentials, which are the ANTHROPIC_API_KEY '
                    "environment variable, or ANTHROPIC_AUTH_TOKEN, or the sign-in of ant auth login. The question, "
                    "what the tables and the metrics say about themselves and the rows that the tools return go to "
                    "the Anthropic API, and --no-rows keeps the rows and the values in them back. A run that reaches "
                    "the model writes a transcript to <warehouse>/.ldp/ask/.",
        epilog="Exit status is 0 when the question was answered and the answer was confirmed, and 1 when it was not, "
               "whether the tables cannot answer it, the model declined, it ran out of failed queries or turns, or "
               "there is an error. Example: ldp ask --config ldp_demo/restaurant/config which city had the most "
               "revenue last month")
    parser.add_argument("question", metavar="QUESTION", nargs="+",
                        help="the question, with or without quotes, such as 'what was revenue by city in March'")
    add_arguments(parser, verbose=not parents)
    parser.add_argument("--model", default=DEFAULT_MODEL, metavar="MODEL",
                        help=f"the model (default {DEFAULT_MODEL}). It has to support effort, strict tool use and "
                             f"structured outputs")
    parser.add_argument("--effort", choices=EFFORTS, default=DEFAULT_EFFORT, metavar="{" + ",".join(EFFORTS) + "}",
                        help=f"how much the model thinks (default {DEFAULT_EFFORT})")
    parser.add_argument("--max-attempts", type=_positive_int, default=DEFAULT_MAX_ATTEMPTS, metavar="N",
                        help=f"stop after this many queries that failed (default {DEFAULT_MAX_ATTEMPTS})")
    parser.add_argument("--max-steps", type=_positive_int, default=DEFAULT_MAX_STEPS, metavar="N",
                        help=f"stop after this many turns of the model (default {DEFAULT_MAX_STEPS})")
    parser.add_argument("--layers", metavar="LAYERS", default=None,
                        help=f"the layers of the tables to use, comma-separated, from bronze, silver and gold "
                             f"(default {','.join(DEFAULT_LAYERS)}). A table of a layer that is not named is left out, "
                             f"so the bronze tables are used only when they are named, and a table that has no layer "
                             f"is kept, because nothing says that it is raw. --layer keeps only the tables of one "
                             f"layer, and is not given with --layers")
    parser.add_argument("--context-tokens", type=_non_negative_int, default=DEFAULT_CONTEXT_TOKENS, metavar="N",
                        help=f"the most tokens, estimated, of the description of the tables that goes to the model "
                             f"before the question (default {DEFAULT_CONTEXT_TOKENS}). It lists the gold tables first "
                             f"and leaves out the ones at the bottom that do not fit, and the model finds those with "
                             f"its tools. 0 sends none")
    parser.add_argument("--no-rows", action="store_true",
                        help="send no cell value to the model: sample_rows is off, a query tells it only how many "
                             "rows there are and the type of each column, and an error that can quote a value is left "
                             "out. What the tables say about themselves, the SQL and the question still go. ldp runs "
                             "the SQL itself and prints the rows here")
    parser.add_argument("--live", action="store_true",
                        help="read the tables as they are now, in place of the snapshots of the current release")
    parser.add_argument("--json", action="store_true",
                        help="print the result as JSON on stdout: the status, the answer, the SQL, the columns and "
                             "rows of ldp's own run, which version of each table was read, every query that the model "
                             "tried, and the tokens")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--record", metavar="FILE",
                      help="save the responses of the model to this file, a cassette that --replay can run again. It "
                           "holds what the model said and no result that a tool returned, though what the model "
                           "wrote can quote a value that it read")
    mode.add_argument("--replay", metavar="FILE",
                      help="answer from the responses of a cassette in place of the model, which needs no credentials, "
                           "no network and no anthropic package. The tools still run on the tables")
    parser.set_defaults(handler=run_command)
    return parser


def _unique(names: Sequence[str]) -> list[str]:
    """Column names that differ, for a table of dicts: a name that repeats gets ``_2``, ``_3`` after it."""
    seen: dict[str, int] = {}
    unique = []
    for name in names:
        seen[name] = seen.get(name, 0) + 1
        unique.append(name if seen[name] == 1 else f"{name}_{seen[name]}")
    return unique


def _plural(count: int, noun: str, plural: str | None = None) -> str:
    return f"{count} {noun if count == 1 else plural or noun + 's'}"


def _metric_words(query: dict[str, Any]) -> str:
    """A ``query_metric`` call in a line, such as ``churn_rate by city per month where city=Pune``."""
    words = ", ".join(str(name) for name in query.get("metrics", []))
    if query.get("by"):
        words += " by " + ", ".join(str(name) for name in query["by"])
    if query.get("grain"):
        words += f" per {query['grain']}"
    if query.get("filters"):
        words += " where " + " and ".join(str(item) for item in query["filters"])
    if query.get("start") or query.get("end"):
        words += f" from {query.get('start') or 'the start'} to {query.get('end') or 'the end'}"
    return words


def render(result: AskResult, replayed: str | None = None) -> str:
    """What ``ldp ask`` prints for a result that has an answer or says it cannot give one.

    The SQL, the rows and then the answer, for a question that was answered, and after them what was assumed, which
    version of each table was read, and what the run cost.

    Args:
        result: The result.
        replayed: The cassette that the responses were read from, when no model was asked.
    """
    from local_data_platform.cli import format_table

    lines: list[str] = []
    if result.status == CANNOT_ANSWER:
        lines.append("The tables cannot answer this.")
        if result.answer:
            lines.append(result.answer)
        if result.missing:
            lines.append(f"Missing: {result.missing}")
    else:
        if result.sql:
            if result.metric_query:
                lines += ["Metric query", f"{SQL_INDENT}{_metric_words(result.metric_query)}", ""]
            lines += ["SQL", *[f"{SQL_INDENT}{line}" for line in result.sql.splitlines()]]
            if result.parameters:
                lines.append(f"{SQL_INDENT}parameters: {json.dumps(result.parameters, ensure_ascii=False)}")
            lines.append("")
            names = _unique([str(column["name"]) for column in result.columns])
            rows = [dict(zip(names, row)) for row in result.rows]
            right = [name for name, column in zip(names, result.columns)
                     if str(column.get("type", "")).lower().startswith("decimal")]
            if rows:
                lines.append(format_table(rows, right=right))
            else:
                lines += [", ".join(names) or "(no columns)", "(0 rows)"]
            if result.truncated_rows:
                lines.append("The query has more rows than these, which --max-rows caps.")
            lines.append("")
        lines += ["Answer", f"{SQL_INDENT}{result.answer}"]
    if result.assumptions:
        lines += ["", "Assumptions", *[f"{SQL_INDENT}- {item}" for item in result.assumptions]]
    if result.reads and result.sql:
        lines += ["", "Read"]
        for item in result.reads:
            snapshot = f" (snapshot {item.snapshot_id})" if item.snapshot_id is not None else ""
            lines.append(f"{SQL_INDENT}{item.table}: {item.source}{snapshot}")
    left_out = (result.context or {}).get("omitted") or []
    if left_out:
        lines += ["", f"The context left out {_plural(len(left_out), 'table')} that did not fit in "
                      f"{result.context['max_tokens']} tokens (--context-tokens), which the model can still find with "
                      f"its tools."]
    usage = result.usage
    cost = (f"{_plural(usage.turns, 'turn')}, {_plural(result.failed_attempts, 'failed query', 'failed queries')}, "
            f"{usage.input_tokens} tokens in, {usage.output_tokens} out, {usage.cache_read_input_tokens} read from "
            f"the cache.")
    if replayed:
        asked = f"Replayed from {replayed}, so no model was asked. {cost}"
    else:
        asked = f"Asked {result.served_by or result.model} at {result.effort} effort. {cost}"
        if result.fallback_ran:
            asked += f" A refusal fell back, and {result.served_by} served the last turn."
    lines += ["", asked]
    if result.transcript:
        lines.append(f"Transcript: {result.transcript}")
    return "\n".join(lines)


def run_command(args: argparse.Namespace) -> int:
    """Ask the question of ``args`` and print the result.

    Returns:
        0 when the question was answered and a query that ldp ran confirms the answer, otherwise 1.

    Raises:
        ConfigError: If neither ``--config`` nor ``--catalog`` was given, or the cassette cannot be used.
        EngineNotFound: If the ``anthropic`` package is not installed, and the run is not a replay.
        CredentialsNotFound: If there are no credentials, and the run is not a replay.
    """
    from .client import AnthropicClient, RecordingClient, ReplayClient
    from .loop import ask
    from .prompts import PROMPT_VERSION

    if not args.config and not args.catalog:
        raise ConfigError("ask needs at least one --config or --catalog")
    if args.layer and args.layers:
        raise ConfigError("give --layer or --layers, and not both")
    question = " ".join(args.question).strip()
    if args.replay:
        client: Any = ReplayClient.from_file(args.replay)
    else:
        client = AnthropicClient()
        if args.record:
            client = RecordingClient(client, args.record, model=args.model, prompt_version=PROMPT_VERSION)
    result = ask(question, configs=args.config, catalogs=args.catalog, allow=args.allow, layer=args.layer,
                 layers=args.layers, client=client, model=args.model, effort=args.effort,
                 max_attempts=args.max_attempts, max_steps=args.max_steps, context_tokens=args.context_tokens,
                 no_rows=args.no_rows, live=args.live, max_rows=args.max_rows,
                 timeout_s=args.timeout, audit_path=args.audit, iceberg_audit=not args.no_iceberg_audit,
                 native=False if args.no_native else None, install_extensions=args.install_extensions)
    if args.json:
        print(json.dumps(result.as_dict(), indent=2, ensure_ascii=False))
    elif result.status in (ANSWERED, CANNOT_ANSWER):
        print(render(result, replayed=args.replay))
    if result.status not in (ANSWERED, CANNOT_ANSWER):
        print(f"ldp ask: {result.message}", file=sys.stderr)
        if result.sql and not args.json:
            print(f"ldp ask: the SQL was:\n{result.sql}", file=sys.stderr)
        if result.transcript and not args.json:
            print(f"ldp ask: transcript: {result.transcript}", file=sys.stderr)
    return 0 if result.ok else 1


__all__ = ["COMMAND", "add_cli", "render", "run_command"]
