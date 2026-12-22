"""The question loop: ask the model, run the tools it asks for, and confirm the answer by running it again.

:func:`run` is the loop. It sends the question with the read-only tools of
:class:`~local_data_platform.mcp_server.tools.LakeTools`, runs each tool call that comes back through
``LakeTools.call`` so that the guard, the sandbox, the allowlist, the row cap, the timeout and the audit apply as they
do for an agent over MCP, and sends the results back, until the model ends its turn with a final answer. :func:`ask` is
the same with the setup around it: the tools, the client and the transcript.

The rules, each of which a test pins down:

* The tools are offered with ``strict: true`` and ``tool_choice`` ``auto``. Opus 5.5 answers a forced tool choice with a
  400, and a strict schema makes the arguments valid.
* The history only grows. Each response's ``content`` is appended as it came, with its thinking blocks, because the
  model that wrote a thinking block checks that it comes back unchanged. The one exception is the API's own rule for a
  response that fell back to another model, see :func:`_echo`.
* A query that fails goes back as a tool result with ``is_error`` and the message, the hint and the context that DuckDB
  gave, and the model corrects it. The run stops after ``max_attempts`` failed queries or ``max_steps`` turns.
* The final reply is structured output. LDP prints no row that comes from the text of the model: it runs the SQL, or
  the metric query, of the answer itself through the same tools and prints that result. It checks that the query ran
  and read a table of the lake, and it cannot check that the SQL is the right one, so a value that the model wrote into
  the SQL is printed as it is. By default the tables are read at the snapshots of the current release, as ``ldp report``
  and ``ldp metrics query`` read them, so the answer reads the same version of the data as the reports.
* A refusal, a reply cut off by ``max_tokens`` and an error of the API end the run with a status and a message, never
  with a traceback.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import secrets
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from local_data_platform.exceptions import ConfigError
from local_data_platform.logger import get_logger

from .client import AnthropicClient, ModelClient, ModelError
from .context import DEFAULT_CONTEXT_TOKENS, ContextPack, build_pack, freshness_note, freshness_of
from .paths import scrub as _scrub
from .prompts import ANSWER_SCHEMA, PROMPT_VERSION, QUERY_TOOLS, first_message, system_blocks, tool_definitions
from .result import (ANSWERED, ATTEMPTS_EXHAUSTED, BAD_ANSWER, CANNOT_ANSWER, MODEL_ERROR, MODEL_STOPPED, REFUSED,
                     RERUN_FAILED, STEPS_EXHAUSTED, TRUNCATED, UNCONFIRMED, AskResult, Attempt, Step, TableRead,
                     write_transcript)

if TYPE_CHECKING:
    from local_data_platform.mcp_server.tools import LakeTools, ToolOutcome

logger = get_logger(__name__)

DEFAULT_MODEL = "claude-opus-5-5"
DEFAULT_EFFORT = "medium"
EFFORTS = ("low", "medium", "high", "xhigh", "max")
DEFAULT_MAX_ATTEMPTS = 4
DEFAULT_MAX_STEPS = 10
DEFAULT_LAYERS = ("gold", "silver")
"""The layers of the tables that ``ldp ask`` reads unless it is told others. A table of a layer that is not named is not
served, so the bronze tables are used only when they are named. A table that has no layer is served."""
DEFAULT_MAX_TOKENS = 16000
"""The most tokens of one reply, thinking and tool calls included. Thinking is always on for the default model."""
FALLBACK_BETA = "server-side-fallback-2026-07-01"
"""The beta header that ``fallbacks: "default"`` needs."""
MAX_QUESTION_CHARS = 20_000
_ECHO_KEPT = frozenset({"text", "fallback"})
_VALUE_FREE_ERRORS = ("Binder Error", "Catalog Error")
"""The classes of DuckDB error whose text names the SQL and the schema and never a value of a table."""
_ANSWER_TEXT = ("outcome", "answer", "sql", "missing")
_ANSWER_LISTS = ("tables_used", "metrics_used", "assumptions")


@dataclass(frozen=True)
class AskOptions:
    """The settings of one run.

    Attributes:
        model: The model, which has to support ``output_config`` effort, strict tools and structured outputs.
        effort: ``low``, ``medium``, ``high``, ``xhigh`` or ``max``.
        max_attempts: Stop after this many queries that failed.
        max_steps: Stop after this many turns of the model.
        max_tokens: The most tokens of one reply.
        no_rows: Send no cell value to the model.
        context_tokens: The most estimated tokens of the context pack, which is the description of the tables that goes
            before the question. 0 sends none.
    """

    model: str = DEFAULT_MODEL
    effort: str = DEFAULT_EFFORT
    max_attempts: int = DEFAULT_MAX_ATTEMPTS
    max_steps: int = DEFAULT_MAX_STEPS
    max_tokens: int = DEFAULT_MAX_TOKENS
    no_rows: bool = False
    context_tokens: int = DEFAULT_CONTEXT_TOKENS

    def __post_init__(self) -> None:
        if not isinstance(self.model, str) or not self.model.strip():
            raise ValueError(f"model must be a model name, got {self.model!r}")
        if self.effort not in EFFORTS:
            raise ValueError(f"effort must be one of {', '.join(EFFORTS)}, got {self.effort!r}")
        for name in ("max_attempts", "max_steps", "max_tokens"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise ValueError(f"{name} must be a whole number of at least 1, got {value!r}")
        if (isinstance(self.context_tokens, bool) or not isinstance(self.context_tokens, int)
                or self.context_tokens < 0):
            raise ValueError(f"context_tokens must be a whole number of at least 0, got {self.context_tokens!r}")


@dataclass(frozen=True)
class FinalAnswer:
    """The final reply of the model, once it is checked against the output format of ``ANSWER_SCHEMA``."""

    outcome: str
    answer: str
    sql: str
    tables_used: list[str]
    metrics_used: list[str]
    assumptions: list[str]
    missing: str


def _last_fallback(blocks: Sequence[Mapping[str, Any]]) -> int | None:
    """Where the last ``fallback`` block is, which is where the model that finished the turn took over."""
    return max((index for index, block in enumerate(blocks) if block.get("type") == "fallback"), default=None)


def _text_of(blocks: Sequence[Mapping[str, Any]]) -> str:
    return "".join(str(block.get("text", "")) for block in blocks if block.get("type") == "text").strip()


def _load(readings: Sequence[str]) -> Any:
    """The JSON of the first reading that is JSON. When none is, the error is the first reading's."""
    first: ValueError | None = None
    for reading in readings:
        try:
            return json.loads(reading)
        except ValueError as error:
            first = first or error
    raise ValueError(f"the reply is not JSON ({first})")


def parse_answer(content: Sequence[Mapping[str, Any]]) -> FinalAnswer:
    """The final answer in the text blocks of a response.

    The text blocks are read as one text. When a fallback ran and that text is not JSON, the text after the last
    ``fallback`` block is read on its own, because the model that finished the turn wrote the answer, and the words of
    the one that declined are not part of it.

    Raises:
        ValueError: If the text is not a JSON object that has each field of the output format with the right type.
    """
    blocks = list(content)
    text = _text_of(blocks)
    if not text:
        raise ValueError("the reply has no text")
    boundary = _last_fallback(blocks)
    data = _load([text] if boundary is None else [text, _text_of(blocks[boundary + 1:])])
    if not isinstance(data, dict):
        raise ValueError("the reply is JSON, but not an object")
    absent = [name for name in ANSWER_SCHEMA["required"] if name not in data]
    if absent:
        raise ValueError(f"the reply has no {', '.join(absent)}")
    for name in _ANSWER_TEXT:
        if not isinstance(data[name], str):
            raise ValueError(f"{name} in the reply is not text")
    for name in _ANSWER_LISTS:
        if not isinstance(data[name], list) or not all(isinstance(item, str) for item in data[name]):
            raise ValueError(f"{name} in the reply is not a list of text")
    if data["outcome"] not in ("answered", "cannot_answer"):
        raise ValueError(f"outcome in the reply is {data['outcome']!r}, and not answered or cannot_answer")
    return FinalAnswer(**{name: data[name] for name in ANSWER_SCHEMA["required"]})


def build_request(options: AskOptions, tools: list[dict[str, Any]], messages: list[dict[str, Any]]) -> dict[str, Any]:
    """The body of one Messages API request, as ``client.beta.messages.create`` takes it.

    The model decides when to call a tool (``auto``), and ``thinking`` is not sent because the model thinks whatever
    is sent. The effort is set, the final reply is structured output, a refusal falls back to the model that the API
    picks, and the part of the request that never changes, the tools and the system prompt, is marked for the cache
    together with the growing end of the conversation.
    """
    return {
        "model": options.model,
        "max_tokens": options.max_tokens,
        "betas": [FALLBACK_BETA],
        "fallbacks": "default",
        "cache_control": {"type": "ephemeral"},
        "system": system_blocks(),
        "tools": tools,
        "tool_choice": {"type": "auto"},
        "output_config": {"effort": options.effort, "format": {"type": "json_schema", "schema": ANSWER_SCHEMA}},
        "messages": messages,
    }


def _echo(content: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """What to put back in the history of a response: all of its ``content``, unchanged.

    The one exception is the API's rule for a response in which a fallback ran. Before the last ``fallback`` block
    come the thinking and the tool calls of the model that declined, and they are left out, as is any block of a type
    that this does not know. Its text and the ``fallback`` blocks stay, the last one exactly where it is, because the
    API checks the blocks around it, and everything after it is kept.
    """
    blocks = [dict(block) for block in content]
    boundary = _last_fallback(blocks)
    if boundary is None:
        return blocks
    return [block for block in blocks[:boundary] if block.get("type") in _ECHO_KEPT] + blocks[boundary:]


def _usage_of(response: Mapping[str, Any]) -> dict[str, int]:
    usage = response.get("usage")
    usage = usage if isinstance(usage, Mapping) else {}
    return {name: int(usage.get(name) or 0) for name in
            ("input_tokens", "output_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")}


def _fallback_ran(response: Mapping[str, Any]) -> bool:
    usage = response.get("usage")
    iterations = usage.get("iterations") if isinstance(usage, Mapping) else None
    if isinstance(iterations, list) and any(isinstance(item, Mapping) and item.get("type") == "fallback_message"
                                            for item in iterations):
        return True
    return any(isinstance(block, Mapping) and block.get("type") == "fallback" for block in response.get("content", []))


def normalize_sql(sql: str) -> str:
    """The SQL with its white space made single and its last semicolon dropped, to tell if two texts are one query."""
    return " ".join(sql.split()).rstrip("; ")


def _dump(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"), default=str)


def _strings(node: Any) -> Iterator[str]:
    if isinstance(node, str):
        yield node
    elif isinstance(node, Mapping):
        for value in node.values():
            yield from _strings(value)
    elif isinstance(node, (list, tuple)):
        for value in node:
            yield from _strings(value)


def _own_text(arguments: Any) -> str:
    """Everything that the model wrote in the arguments of a call, in one text."""
    return "\n".join(_strings(arguments))


_TEXT_KEYS = ("error", "reason")
"""The keys whose text is a message about this machine: what could not be read, and why a table is not built."""

_NO_TEXT_INSIDE = ("contract",)
"""The part of ``describe_table`` whose keys are the names of columns, and a column can be called ``error``."""


def _texts_without_paths(node: Any) -> Any:
    """``node`` with the text under each ``error`` and ``reason`` in it left without a path."""
    if isinstance(node, Mapping):
        return {key: (value if key in _NO_TEXT_INSIDE else
                      _scrub(value) if key in _TEXT_KEYS and isinstance(value, str) else
                      _texts_without_paths(value))
                for key, value in node.items()}
    if isinstance(node, list):
        return [_texts_without_paths(value) for value in node]
    return node


def _without_paths(name: str, data: Any) -> Any:
    """A tool result as the model gets it, without a path on this machine.

    A query names a table and never opens a path, so the model has no use for one. ``list_tables`` and
    ``search_catalog`` give the config file of each table that is not built yet, and ``list_tables`` the config file of
    each table, as ``source``. ``describe_table`` gives the folder and the metadata file of a table. And the error of
    a table that could not be read is the text of an exception, which names the file that it could not open, and so is
    the reason that a table is not built, wherever they are in the result.
    """
    if not isinstance(data, Mapping) or name not in ("list_tables", "search_catalog", "describe_table"):
        return data
    kept = {key: value for key, value in data.items() if key not in ("location", "metadata_location")}
    for key in ("tables", "unavailable"):
        if isinstance(kept.get(key), list):
            kept[key] = [{field: value for field, value in item.items() if field != "source"}
                         if isinstance(item, Mapping) else item for item in kept[key]]
    return _texts_without_paths(kept)


def _failure_without_paths(data: Any, own: str) -> Any:
    """The error of a failed call as the model gets it, without a path on this machine.

    DuckDB, pyiceberg and the file system write the path of a file into some errors. The message, the hint and the
    context of a query's error also quote its SQL, so a word with a slash that the model wrote, which is a division as
    often as a path, stays. The quote can also be of the SQL of a view, which the model did not write.
    """
    error = data.get("error") if isinstance(data, Mapping) else None
    if not isinstance(error, Mapping):
        return data
    texts = ("message", "hint", "context")
    return {"error": {key: _scrub(value, own) if key in texts and isinstance(value, str) else value
                      for key, value in error.items()}}


def _without_rows(data: Mapping[str, Any]) -> dict[str, Any]:
    """A query's result as the model gets it when no value may be sent: how many rows, and the type of each column."""
    kept = {key: value for key, value in data.items() if key != "rows"}
    kept["rows_withheld"] = True
    kept["note"] = ("Row values are not sent in this run. The program that runs you runs your final sql itself and "
                    "shows its rows next to your answer.")
    return kept


_SCHEMA_FIELDS = ("table", "sql_name", "access", "contract", "schema", "partition_spec", "row_count")
"""What ``describe_table`` says that no value of the table can be in: the name, the contract that its config wrote, the
schema, the partitioning and how many rows there are."""


def _schema_only(data: Mapping[str, Any]) -> dict[str, Any]:
    """A ``describe_table`` result as the model gets it when no value may be sent.

    It is the name of the table, how it is served, its contract, its schema, its partitioning and its row count. The
    rest of it can quote a value. A data quality check says which key is duplicated or which value is outside the
    accepted ones, a freshness check says the newest timestamp, and the properties of a table are free text.
    """
    kept = {key: data[key] for key in _SCHEMA_FIELDS if key in data}
    kept["left_out"] = ("The quality checks, the SLA verdict, the latest run, the snapshots and the properties are "
                        "left out in this run, because a check can quote a value of the table.")
    return kept


def _withhold(data: Mapping[str, Any]) -> dict[str, Any]:
    """An error as the model gets it when no value may be sent.

    DuckDB writes the value into some errors that happen while a query runs over the data, such as a failed cast, so
    for those only the class of the error is sent. The errors of the binder and the catalog say the SQL and the schema,
    which are not values. A statement that does not parse never runs, since the guard of the tools refuses it as
    ``QueryRejected`` and says where the SQL is wrong, and an error of a tool that did not touch the data says what it
    says.
    """
    error = data.get("error")
    if not isinstance(error, Mapping):
        return dict(data)
    message = str(error.get("message", ""))
    kind = error.get("type")
    if kind == "QueryFailed" and not message.startswith(_VALUE_FREE_ERRORS):
        label = message.split(":", 1)[0] if ":" in message else "an error"
        return {"error": {"type": kind, "message": f"The query failed while it ran over the data ({label}). The "
                                                   f"message is left out in this run because DuckDB can quote a value "
                                                   f"of a table in it. Check the types of the columns with "
                                                   f"describe_table, and correct the SQL."}}
    if kind == "InternalError":
        return {"error": {"type": kind, "message": "the tool failed with an internal error, which this run does not "
                                                   "show because it can hold a value of a table"}}
    return dict(data)


def _error_text(outcome: ToolOutcome) -> str:
    """The error of a failed tool call in the words of the person who runs ``ldp ask``: message, hint and context."""
    error = outcome.data.get("error") if isinstance(outcome.data, Mapping) else None
    if not isinstance(error, Mapping):
        return outcome.error or "the call failed"
    lines = [str(error.get("message") or outcome.error or "the call failed")]
    if error.get("hint"):
        lines.append(f"hint: {error['hint']}")
    if error.get("context"):
        lines.append(str(error["context"]))
    return "\n".join(lines)


@dataclass
class _Success:
    """A query or a metric query that ran, which the final answer may name."""

    tool: str
    arguments: dict[str, Any]
    sql: str
    metrics: tuple[str, ...] = ()
    """The metrics that a metric query computed, as the tool names them, which are not always as the call wrote them."""


def pin_tables(tools: LakeTools) -> dict[str, tuple[Any, bool, int | None]]:
    """Put each table at the snapshot of the current release, and say which it is.

    This is how ``ldp report`` and ``ldp metrics query`` read the tables by default, so an answer reads the same
    release as they do. A table whose namespace has no release, and one that the release does not hold, is read as it
    is, and is let go if an earlier run held it. With ``tools.live`` no table is held. The view of a table that
    is held stays at its snapshot for the whole run, and the sandbox's ``refresh`` leaves it there.
    ``tools.release_pins`` is set to the same releases, so that ``query_metric`` reads them too, and a release that is
    cut while the run is going does not move it. :func:`run` puts both back when it is done.

    Returns:
        For each table, its release (or ``None``), whether the release names a snapshot of it, and that snapshot.

    Raises:
        ConfigError: If a release names a snapshot of a table that cannot be read any more, for example because it was
            expired. ``--live`` reads the tables as they are.
    """
    from local_data_platform.mcp_server.errors import ToolError
    from local_data_platform.report.engine import release_for

    pinned: dict[str, tuple[Any, bool, int | None]] = {}
    for exposed in tools.discovery.tables:
        identifier = exposed.identifier
        if identifier not in tools.sandbox.identifiers:
            continue
        release, snapshot = release_for(exposed, None, tools.live)
        if snapshot is None:
            tools.sandbox.unhold(identifier)  # a hold of an earlier run is not what "as it is now" reads
        else:
            try:
                tools.sandbox.read_as_of(identifier, snapshot)
            except ToolError as error:
                raise ConfigError(f"release {release.name} names snapshot {snapshot} of {identifier}, which cannot be "
                                  f"read: {error}. --live reads the tables as they are now") from None
        pinned[identifier] = (release, snapshot is not None, snapshot)
    tools.release_pins = {identifier: (release, snapshot) for identifier, (release, _, snapshot) in pinned.items()}
    return pinned


def _reads(tools: LakeTools, pinned: Mapping[str, tuple[Any, bool, int | None]],
           only: Iterable[str] | None = None) -> list[TableRead]:
    from local_data_platform.metrics.runner import describe_source

    wanted = set(pinned) if only is None else {name for name in only if name in pinned}
    return [TableRead(table=identifier, release=release.name if held else None,
                      snapshot_id=tools.sandbox.snapshot_of(identifier),
                      source=describe_source(release, held, identifier, tools.live))
            for identifier, (release, held, _) in pinned.items() if identifier in wanted]


def _context(tools: LakeTools, options: AskOptions,
             pinned: Mapping[str, tuple[Any, bool, int | None]]) -> tuple[ContextPack | None, str | None]:
    """The context pack of the tables that the run serves, and the note of when each of them was committed.

    The pack does not depend on the question, and it holds only what a commit to the lake changes, so a run that asks
    after another with no commit between them sends the same bytes, which the API can serve from its cache. The note is
    what changes from run to run, and it goes after the question.

    Returns:
        Both, or ``(None, None)`` when ``options.context_tokens`` is 0.
    """
    if options.context_tokens == 0:
        return None, None
    discovery = tools.discovery
    served = [table for table in discovery.tables if table.identifier in pinned]  # the ones that the sandbox serves
    pack = build_pack(
        served, metrics=tools.metric_definitions(),
        sql_names={table.identifier: tools.sandbox.sql_name(table.identifier) for table in served},
        max_tokens=options.context_tokens, values=not options.no_rows,
        layers=list(discovery.layers) if discovery.layers else [discovery.layer] if discovery.layer else None)
    by_identifier = {table.identifier: table for table in served}
    reads = {read.table: read for read in _reads(tools, pinned, only=pack.tables)}
    return pack, freshness_note([freshness_of(by_identifier[name], reads[name].snapshot_id, reads[name].release)
                                 for name in pack.tables])


def _now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def _stamp(moment: dt.datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


class _Run:
    """The state of one run, and the steps that change it."""

    def __init__(self, question: str, tools: LakeTools, options: AskOptions,
                 pinned: Mapping[str, tuple[Any, bool, int | None]]) -> None:
        self.tools = tools
        self.options = options
        self.pinned = pinned
        started = _now()
        self.result = AskResult(
            question=question, status="", model=options.model, effort=options.effort, prompt_version=PROMPT_VERSION,
            live=tools.live, no_rows=options.no_rows, started_at=_stamp(started),
            id=f"{started.strftime('%Y%m%dT%H%M%SZ')}-{secrets.token_hex(4)}")
        self.definitions = tool_definitions({spec.name: spec for spec in tools.tool_specs()}, no_rows=options.no_rows)
        self.offered = {item["name"] for item in self.definitions}
        self.successes: list[_Success] = []
        self.failed = 0
        self.last_error: str | None = None

    # ------------------------------------------------------------------ one tool call

    def call(self, step: int, block: Mapping[str, Any]) -> dict[str, Any]:
        """Run one ``tool_use`` block through ``LakeTools.call`` and return the ``tool_result`` block for it."""
        name, call_id = block.get("name"), block.get("id")
        arguments = block.get("input")
        if name not in self.offered:
            data = {"error": {"type": "ToolNotOffered",
                              "message": f"{name} is not a tool of this run. The tools are {sorted(self.offered)}"}}
            return {"type": "tool_result", "tool_use_id": call_id, "content": _dump(data), "is_error": True}
        outcome = self.tools.call(name, arguments)  # an input that is not an object is refused by the tools
        if name in QUERY_TOOLS:
            self._record(step, name, arguments, outcome)
        if outcome.ok:
            data = _without_paths(name, outcome.data)
            if self.options.no_rows and name in QUERY_TOOLS:
                data = _without_rows(data)
            elif self.options.no_rows and name == "describe_table":
                data = _schema_only(data)
            return {"type": "tool_result", "tool_use_id": call_id, "content": _dump(self._annotate(name, data))}
        data = _failure_without_paths(outcome.data, _own_text(arguments))
        data = _withhold(data) if self.options.no_rows else data
        return {"type": "tool_result", "tool_use_id": call_id, "content": _dump(data), "is_error": True}

    def _record(self, step: int, name: str, arguments: Any, outcome: ToolOutcome) -> None:
        given = dict(arguments) if isinstance(arguments, Mapping) else {}
        sql = given.get("sql") if name == "query" and isinstance(given.get("sql"), str) else None
        if outcome.ok and name == "query_metric":
            sql = outcome.data.get("sql")
        rows = outcome.data.get("row_count") if outcome.ok else None
        self.result.attempts.append(Attempt(step=step, tool=name, sql=sql, arguments=given, status=outcome.status,
                                            error=None if outcome.ok else outcome.error, row_count=rows))
        if outcome.ok:
            computed = outcome.data.get("metrics") if name == "query_metric" else None
            self.successes.append(_Success(name, given, sql or "",
                                           tuple(str(item) for item in computed) if isinstance(computed, list) else ()))
        else:
            self.failed += 1
            self.last_error = _error_text(outcome)

    def _annotate(self, name: str, data: dict[str, Any]) -> dict[str, Any]:
        """Tell the model which version of a table its queries read, which row counts of the table do not say.

        ``list_tables`` and ``describe_table`` describe the table as it is now, and ``query`` reads the snapshot of the
        release, which an ingest after the release has moved on from.
        """
        if name == "list_tables":
            reads = {item.table: item for item in _reads(self.tools, self.pinned)}
        elif name == "describe_table" and isinstance(data.get("table"), str):
            reads = {item.table: item for item in _reads(self.tools, self.pinned, [data["table"]])}
        else:
            return data
        return {**data, "query_reads": {
            "note": "query, sample_rows and query_metric read each table at the snapshot given here, which can be "
                    "older than the table's current state that row_count and last_updated describe.",
            "tables": {table: {"release": item.release, "snapshot_id": item.snapshot_id, "source": item.source}
                       for table, item in reads.items()}}}

    # ------------------------------------------------------------------ the end of a run

    def finish(self, status: str, message: str | None = None) -> AskResult:
        result = self.result
        result.status = status
        result.message = message
        result.finished_at = _stamp(_now())
        if not result.reads:
            result.reads = _reads(self.tools, self.pinned)
        if result.steps:
            result.served_by = result.steps[-1].model
        result.fallback_ran = any(step.fallback for step in result.steps)
        return result

    def stopped(self, status: str, reason: str, *, last_error: bool = False) -> AskResult:
        """End the run with a status that has no answer. A run out of attempts or steps also gives the last error."""
        if last_error:
            reason += f"\nThe last error was: {self.last_error}" if self.last_error else "\nNo query had failed."
        return self.finish(status, reason)

    def conclude(self, final: FinalAnswer) -> AskResult:
        """Take the final answer, and run its SQL or metric query to confirm it."""
        result = self.result
        result.answer = final.answer
        result.tables_used, result.metrics_used = list(final.tables_used), list(final.metrics_used)
        result.assumptions = list(final.assumptions)
        if final.outcome == "cannot_answer":
            result.missing = final.missing or None
            return self.finish(CANNOT_ANSWER, final.missing or final.answer)
        evidence = self._evidence(final.sql, final.metrics_used)
        if evidence is None:
            computed = f" that computed {', '.join(final.metrics_used)}" if final.metrics_used else ""
            return self.finish(UNCONFIRMED, f"the model gave an answer that no query backs, so ldp cannot confirm it. "
                                            f"It named no SQL, and no metric query{computed} had run.")
        outcome, rerun = self._rerun(evidence)
        result.evidence = "metric" if evidence.tool == "query_metric" else "sql"
        result.sql = evidence.sql  # for a metric, the SQL that it compiled to, which is the same in the second run
        if evidence.tool == "query_metric":
            result.metric_query = dict(evidence.arguments)
        if not outcome.ok:
            return self.finish(RERUN_FAILED, f"the {result.evidence} of the answer did not run when it was run again, "
                                             f"so the answer is not confirmed. {_error_text(outcome)}")
        unbacked = self._unbacked(evidence.sql) if evidence.tool == "query" else None
        if unbacked:
            return self.finish(UNCONFIRMED, unbacked)
        reads = self._read_by(evidence, outcome)
        if evidence.tool == "query_metric":
            result.parameters = list(outcome.data.get("parameters", []))
        result.columns = list(outcome.data.get("columns", []))
        result.rows = list(outcome.data.get("rows", []))
        result.row_count = len(result.rows)
        result.truncated_rows = bool(outcome.data.get("truncated"))
        result.reads = reads
        return self.finish(ANSWERED)

    def _evidence(self, final_sql: str, metrics_used: Sequence[str]) -> _Success | None:
        """The query that stands for the answer.

        It is the query or the metric query that ran with the SQL that the answer names, with the white space ignored.
        When the answer names a SQL that never ran as it is written, that SQL is the evidence and is run for the first
        time. When it names none, the evidence is the last metric query that ran and computed every metric that the
        answer names, by the names that the tool gives the metrics it computed. When there is none there is no
        evidence, and an answer that no query backs is not confirmed.
        """
        wanted = normalize_sql(final_sql)
        if wanted:
            for success in reversed(self.successes):
                if normalize_sql(success.sql) == wanted:
                    return success
            return _Success("query", {"sql": final_sql}, final_sql)
        named = set(metrics_used)
        return next((item for item in reversed(self.successes)
                     if item.tool == "query_metric" and named <= set(item.metrics)), None)

    def _rerun(self, evidence: _Success) -> tuple[ToolOutcome, _Success]:
        """Run the evidence again, in the same sandbox and through the same tools, and say so in the audit."""
        tools = self.tools
        saved = tools.tool_prefix
        tools.tool_prefix = f"{saved}rerun."
        try:
            if evidence.tool == "query_metric":
                return tools.call("query_metric", {**evidence.arguments, "max_rows": tools.max_rows}), evidence
            return tools.call("query", {"sql": evidence.sql, "max_rows": tools.max_rows}), evidence
        finally:
            tools.tool_prefix = saved

    def _unbacked(self, sql: str) -> str | None:
        """Why the SQL of an answer does not stand on a table of the lake, or ``None`` when it does.

        The rows of an answer have to come from the data, and the version of a table that they come from has to be
        known. A query that DuckDB plans with no table of the lake in reach is made of constants, and one that reads
        files of the lake and names no table, such as a call to ``iceberg_scan``, reads them as they are now and not at
        the release that the run holds.
        """
        sandbox = self.tools.sandbox
        if not sandbox.needs_tables(sql):
            return ("the SQL of the answer reads no table of this lake, so the rows that it gives do not come from the "
                    "data and ldp cannot confirm the answer.")
        if sandbox.tables_in(sql) == []:
            return ("the SQL of the answer reads files of the lake and names no table, so ldp cannot say which version "
                    "of a table its rows come from and cannot confirm the answer.")
        return None

    def _read_by(self, evidence: _Success, outcome: ToolOutcome) -> list[TableRead]:
        if evidence.tool == "query_metric":
            return _reads(self.tools, self.pinned, [outcome.data.get("table")])
        # DuckDB cannot always serialize a query, and then tables_in cannot say which tables it names. Every table that
        # the run holds is listed, which can say too many and never too few.
        return _reads(self.tools, self.pinned, self.tools.sandbox.tables_in(evidence.sql))


def run(question: str, tools: LakeTools, client: ModelClient, options: AskOptions | None = None) -> AskResult:
    """Answer a question with the tools of a lake and a model.

    Args:
        question: The question.
        tools: The read-only tools. Their ``live`` setting says whether the tables are read as they are now, and ``run``
            puts them at the current release otherwise. The caller closes them.
        client: Where the requests go: :class:`~local_data_platform.ask.client.AnthropicClient`, or a scripted client.
        options: The model, the effort and the limits.

    Returns:
        The result. Its ``status`` says how the run ended, and :attr:`AskResult.ok` whether it ended in a confirmed
        answer.
        Nothing that the model or the API does makes this raise, except a bug.

    Raises:
        ConfigError: If a release names a snapshot that cannot be read, see :func:`pin_tables`.
    """
    options = options or AskOptions()
    before = tools.release_pins
    try:
        return _converse(question, tools, client, options, pin_tables(tools))
    finally:
        _let_go(tools, before)


def _let_go(tools: LakeTools, release_pins: dict[str, tuple[Any, int | None]]) -> None:
    """Leave the tools as :func:`run` found them: no table held at a release, and the pins that were set before.

    The caller of ``ask(tools=...)`` keeps its tools, and what a run holds must not decide what its next call to
    ``query_metric``, or the next run, reads.
    """
    tools.release_pins = release_pins
    for identifier in tools.sandbox.identifiers:
        try:
            tools.sandbox.unhold(identifier)
        except Exception as error:  # noqa: BLE001 - the run is over, and a table that stays held is only logged
            logger.warning("could not let %s go from the release that the run held it at: %s", identifier, error)


def _converse(question: str, tools: LakeTools, client: ModelClient, options: AskOptions,
              pinned: Mapping[str, tuple[Any, bool, int | None]]) -> AskResult:
    """The turns of one run, once the tables are held."""
    state = _Run(question, tools, options, pinned)
    definitions = state.definitions
    pack, freshness = _context(tools, options, pinned)
    messages: list[dict[str, Any]] = [first_message(
        question, no_rows=options.no_rows, context=pack.block() if pack is not None else None, freshness=freshness)]
    result = state.result
    result.context = pack.as_dict() if pack is not None else None
    for number in range(1, options.max_steps + 1):
        try:
            response = client.create(build_request(options, definitions, messages))
        except ModelError as error:
            return state.stopped(MODEL_ERROR, str(error))
        content = response.get("content")
        if not isinstance(content, list):
            return state.stopped(MODEL_ERROR, "the API's response has no content")
        usage = _usage_of(response)
        result.usage.add(usage)
        stop = response.get("stop_reason")
        step = Step(number=number, model=response.get("model"), stop_reason=stop, usage=usage,
                    fallback=_fallback_ran(response))
        if step.fallback and isinstance(response.get("usage"), Mapping):
            step.iterations = response["usage"].get("iterations")
        result.steps.append(step)
        if stop == "refusal":
            details = response.get("stop_details") if isinstance(response.get("stop_details"), Mapping) else {}
            category = f" in the category {details['category']}" if details.get("category") else ""
            explanation = f": {str(details['explanation']).rstrip('. ')}" if details.get("explanation") else ""
            fell_back = " The model that it falls back to declined too." if step.fallback else ""
            retry = (f" The API suggests asking {details['recommended_model']} directly, with --model."
                     if details.get("recommended_model") else "")
            return state.stopped(REFUSED, f"the model declined to answer{category}{explanation}.{fell_back}{retry}")
        if stop == "max_tokens":
            return state.stopped(TRUNCATED, f"the reply was cut off after {options.max_tokens} tokens (max_tokens), "
                                            f"thinking included")
        echoed = _echo(content)
        messages.append({"role": "assistant", "content": echoed})
        if stop == "tool_use":
            calls = [block for block in echoed if block.get("type") == "tool_use"]
            if not calls:
                return state.stopped(BAD_ANSWER, "the model stopped to use a tool and did not name one")
            results: list[dict[str, Any]] = []
            for block in calls:
                if state.failed >= options.max_attempts:
                    break  # the run ends below, so no further query is run
                results.append(state.call(number, block))
                step.tools.append(str(block.get("name")))
            if state.failed >= options.max_attempts:
                noun = "failed query" if state.failed == 1 else "failed queries"
                return state.stopped(ATTEMPTS_EXHAUSTED, f"the model had {state.failed} {noun}, which is the limit "
                                                         f"(--max-attempts)", last_error=True)
            messages.append({"role": "user", "content": results})
            continue
        if stop == "end_turn":
            try:
                final = parse_answer(echoed)
            except ValueError as error:
                return state.stopped(BAD_ANSWER, f"the model ended its turn without the answer that the output format "
                                                 f"asks for: {error}")
            return state.conclude(final)
        return state.stopped(MODEL_STOPPED, f"the model stopped with stop_reason {stop!r}, which this loop does not "
                                            f"continue from")
    return state.stopped(STEPS_EXHAUSTED, f"the model was still asking for tools after {options.max_steps} turns, "
                                          f"which is the limit (--max-steps)", last_error=True)


def default_transcript_dir(tools: LakeTools) -> Path:
    """``<first local warehouse>/.ldp/ask``, or the same under the working folder. The audit log is ``.ldp/audit``."""
    warehouses = tools.discovery.warehouses()
    return (warehouses[0] if warehouses else Path.cwd()) / ".ldp" / "ask"


def _listed(paths: str | os.PathLike | Iterable[str | os.PathLike]) -> list[str | os.PathLike]:
    """The paths as a list. A single path is one path, and an iterator is read once."""
    return [paths] if isinstance(paths, (str, os.PathLike)) else list(paths)


def ask(question: str, *, configs: Iterable[str | Path] = (), catalogs: Iterable[str | Path] = (),
        allow: str | Iterable[str] | None = None, layer: str | None = None, layers: str | Iterable[str] | None = None,
        tools: LakeTools | None = None, client: ModelClient | None = None, model: str = DEFAULT_MODEL,
        effort: str = DEFAULT_EFFORT, max_attempts: int = DEFAULT_MAX_ATTEMPTS, max_steps: int = DEFAULT_MAX_STEPS,
        max_tokens: int = DEFAULT_MAX_TOKENS, no_rows: bool = False, context_tokens: int = DEFAULT_CONTEXT_TOKENS,
        live: bool = False, max_rows: int | None = None, timeout_s: float | None = None,
        audit_path: str | Path | None = None, iceberg_audit: bool = True, native: bool | None = None,
        install_extensions: bool = False, transcript: bool = True,
        transcript_dir: str | Path | None = None) -> AskResult:
    """Ask a question about some tables, and get an answer that LDP has confirmed by running it.

    This is what ``ldp ask`` runs. The tables are the ones of ``configs`` and ``catalogs`` as ``ldp mcp`` serves them,
    and the model reads them only through the read-only tools of
    :class:`~local_data_platform.mcp_server.tools.LakeTools`.

    Args:
        question: The question, in words.
        configs: Dataset configs, or folders of them, as ``--config`` takes them. One path, or any iterable of paths.
        catalogs: Catalog spec files, as ``--catalog`` takes them. One path, or any iterable of paths.
        allow: The table allowlist, as ``--allow`` takes it.
        layer: Only the tables of this layer, as ``--layer`` takes it.
        layers: The layers whose tables are used, as ``--layers`` takes them, one comma-separated text or a list. A
            table of a layer that is not named is not served, and a table that has no layer is. By default
            :data:`DEFAULT_LAYERS`, so a bronze table is used only when it is named. Not with ``layer`` and not with
            ``tools``.
        tools: Tools that the caller made, in place of ``configs`` and ``catalogs``. The caller closes them, and their
            ``live`` setting is the one that counts. A run puts the tables at the release it reads and lets every table
            follow its latest snapshot again when it ends, so a table that the caller had put at a snapshot with
            ``read_as_of`` is not held at it afterwards.
        client: A :class:`~local_data_platform.ask.client.ModelClient`. By default the Anthropic API through the SDK,
            which needs the ``llm`` extra and credentials. Pass a scripted client to run without either.
        model: The model.
        effort: ``low``, ``medium``, ``high``, ``xhigh`` or ``max``.
        max_attempts: Stop after this many queries that failed.
        max_steps: Stop after this many turns of the model.
        max_tokens: The most tokens of one reply.
        no_rows: Send no cell value to the model: ``sample_rows`` is off and a query gives it only a row count and the
            column types. The values that the checks of a table accept are not sent either.
        context_tokens: The most estimated tokens of the context pack, see
            :func:`local_data_platform.ask.context.build_pack`. 0 sends no context.
        live: Read the tables as they are now, in place of the current release.
        max_rows: The row cap of every result (default ``ldp mcp``'s).
        timeout_s: Stop a query after this many seconds (default ``ldp mcp``'s).
        audit_path: The JSONL audit file, as ``--audit`` takes it.
        iceberg_audit: Also audit to ``_ldp.audit`` when the tools close.
        native: Passed to the sandbox.
        install_extensions: Passed to the sandbox.
        transcript: Write the transcript of the run.
        transcript_dir: Where, by default ``<warehouse>/.ldp/ask``.

    Returns:
        An :class:`~local_data_platform.ask.result.AskResult`. Its ``status`` says how the run ended and ``ok`` whether
        it answered.

    Raises:
        ValueError: If an option has a value that cannot be used.
        ConfigError: If there is nothing to ask about, or the question is empty.
        EngineNotFound: If no ``client`` was given and the ``anthropic`` package is not installed.
        CredentialsNotFound: If no ``client`` was given and there are no credentials.
    """
    options = AskOptions(model=model, effort=effort, max_attempts=max_attempts, max_steps=max_steps,
                         max_tokens=max_tokens, no_rows=no_rows, context_tokens=context_tokens)
    if layer is not None and layers is not None:
        raise ValueError("give layer or layers, and not both")
    if not isinstance(question, str) or not question.strip():
        raise ConfigError("ask needs a question")
    if len(question) > MAX_QUESTION_CHARS:
        raise ConfigError(f"the question has {len(question)} characters, and the limit is {MAX_QUESTION_CHARS}")
    config_files, catalog_files = _listed(configs), _listed(catalogs)
    if tools is not None and (config_files or catalog_files):
        raise ValueError("pass tools, or configs and catalogs, and not both")
    if tools is not None:
        given = {"allow": allow is not None, "layer": layer is not None, "layers": layers is not None, "live": live,
                 "max_rows": max_rows is not None, "timeout_s": timeout_s is not None,
                 "audit_path": audit_path is not None, "native": native is not None,
                 "install_extensions": install_extensions, "iceberg_audit": not iceberg_audit}
        ignored = [name for name, was_given in given.items() if was_given]
        if ignored:
            raise ValueError(f"{', '.join(ignored)} cannot be given with tools, because the tools that were passed "
                             f"already have their own settings")
    if tools is None and not (config_files or catalog_files):
        raise ConfigError("ask needs at least one config or catalog to ask about")
    model_client = client if client is not None else AnthropicClient()
    if tools is None:
        from local_data_platform.mcp_server.tools import DEFAULT_MAX_ROWS, DEFAULT_TIMEOUT_S, LakeTools

        served = LakeTools.from_sources(
            config_files, catalog_files, allow=allow, layer=layer,
            layers=DEFAULT_LAYERS if layer is None and layers is None else layers, audit_path=audit_path,
            iceberg_audit=iceberg_audit,
            max_rows=DEFAULT_MAX_ROWS if max_rows is None else max_rows,
            timeout_s=DEFAULT_TIMEOUT_S if timeout_s is None else timeout_s, native=native,
            install_extensions=install_extensions, tool_prefix="ask.", live=live)
    else:
        served = tools
    try:
        if not served.tables:
            reasons = "; ".join(f"{item['table']}: {item['reason']}" for item in served.unavailable) or "none found"
            raise ConfigError(f"no tables to ask about ({reasons})")
        result = run(question, served, model_client, options)
        if transcript:
            folder = Path(transcript_dir) if transcript_dir is not None else default_transcript_dir(served)
            try:
                result.transcript = str(write_transcript(
                    result, folder, limits={"max_attempts": max_attempts, "max_steps": max_steps,
                                            "context_tokens": context_tokens}))
            except OSError as error:
                logger.warning("could not write the transcript to %s: %s", folder, error.strerror or error)
        return result
    finally:
        if tools is None:
            served.close()


__all__ = [
    "DEFAULT_CONTEXT_TOKENS",
    "DEFAULT_EFFORT",
    "DEFAULT_LAYERS",
    "DEFAULT_MAX_ATTEMPTS",
    "DEFAULT_MAX_STEPS",
    "DEFAULT_MAX_TOKENS",
    "DEFAULT_MODEL",
    "EFFORTS",
    "FALLBACK_BETA",
    "AskOptions",
    "FinalAnswer",
    "ask",
    "build_request",
    "default_transcript_dir",
    "normalize_sql",
    "parse_answer",
    "pin_tables",
    "run",
]
