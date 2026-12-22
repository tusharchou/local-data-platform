"""What ``ldp ask`` gives back: the result of one question, and the record of how the model got to it.

:class:`AskResult` is what :func:`local_data_platform.ask.ask` returns and what ``ldp ask --json`` prints. Its ``rows``
are always the rows of a query that LDP itself ran through the tools, and never rows that came from the text of the
model, though a value that the model wrote into the SQL is a value of a row. The transcript that
:func:`write_transcript` saves holds the same record without the rows. The message of a failed query and the
answer can still quote a value of a table, so keep a transcript as private as the tables are.

Nothing here imports the SDK, DuckDB or pyiceberg.
"""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

ANSWERED = "answered"
"""The model answered, and LDP ran the SQL or the metric query of the answer and has its rows."""
CANNOT_ANSWER = "cannot_answer"
"""The model says the tables cannot answer the question, and ``missing`` says what they lack."""
REFUSED = "refused"
"""The model declined (``stop_reason`` ``refusal``), and so did the model that it falls back to, when it fell back."""
TRUNCATED = "truncated"
"""The reply was cut off at ``max_tokens`` (``stop_reason`` ``max_tokens``)."""
ATTEMPTS_EXHAUSTED = "attempts_exhausted"
"""The model had as many failed queries as ``max_attempts`` allows."""
STEPS_EXHAUSTED = "steps_exhausted"
"""The model was still asking for tools after ``max_steps`` turns."""
RERUN_FAILED = "rerun_failed"
"""The model answered, and the SQL or the metric query of the answer did not run when LDP ran it."""
UNCONFIRMED = "unconfirmed"
"""The model answered, and no query over the tables backs the answer. It named no SQL, and no metric query that it names
had run, so there is nothing for LDP to run again, or its SQL ran and reads no table of the lake."""
MODEL_ERROR = "model_error"
"""The API answered with an error, or could not be reached."""
BAD_ANSWER = "bad_answer"
"""The model ended its turn with something that is not the final answer that the output format asks for."""
MODEL_STOPPED = "model_stopped"
"""The model stopped for a reason that the loop has no use for, such as ``pause_turn``."""

STATUSES = (ANSWERED, CANNOT_ANSWER, REFUSED, TRUNCATED, ATTEMPTS_EXHAUSTED, STEPS_EXHAUSTED, RERUN_FAILED,
            UNCONFIRMED, MODEL_ERROR, BAD_ANSWER, MODEL_STOPPED)

TRANSCRIPT_FORMAT = "ldp-ask-transcript/1"
TOKEN_FIELDS = ("input_tokens", "output_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")


@dataclass
class Attempt:
    """One ``query`` or ``query_metric`` that the model asked for, and how it went.

    Attributes:
        step: The model turn that asked for it, counted from 1.
        tool: ``query`` or ``query_metric``.
        sql: The SQL that ran. For ``query`` it is what the model wrote, also when it was refused. For
            ``query_metric`` it is the SQL that the server compiled, which is only known when the query ran.
        arguments: What the model passed to the tool.
        status: The audit status of the call: ``ok``, ``rejected``, ``denied``, ``timeout`` or ``error``.
        error: The message of the error, when the call failed.
        row_count: The rows that it returned, when it ran.
    """

    step: int
    tool: str
    sql: str | None
    arguments: dict[str, Any]
    status: str
    error: str | None = None
    row_count: int | None = None

    @property
    def ok(self) -> bool:
        return self.status == "ok"

    def as_dict(self) -> dict[str, Any]:
        return {"step": self.step, "tool": self.tool, "sql": self.sql, "arguments": self.arguments,
                "status": self.status, "error": self.error, "row_count": self.row_count}


@dataclass
class Step:
    """One turn of the model: what it was served by, why it stopped, what it cost and which tools it asked for."""

    number: int
    model: str | None
    stop_reason: str | None
    usage: dict[str, int]
    tools: list[str] = field(default_factory=list)
    fallback: bool = False
    iterations: list[dict[str, Any]] | None = None

    def as_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {"number": self.number, "model": self.model, "stop_reason": self.stop_reason,
                                "usage": dict(self.usage), "tools": list(self.tools), "fallback": self.fallback}
        if self.iterations is not None:
            data["iterations"] = self.iterations
        return data


@dataclass
class TableRead:
    """Which version of a table the questions of a run read.

    Attributes:
        table: ``<namespace>.<table>``.
        release: The release that the table was read as, or ``None`` when it was read as it is.
        snapshot_id: The snapshot that the table's view read at the end of the run.
        source: The same in words, as ``ldp metrics query`` and ``ldp report`` say it.
    """

    table: str
    release: str | None
    snapshot_id: int | None
    source: str

    def as_dict(self) -> dict[str, Any]:
        return {"table": self.table, "release": self.release, "snapshot_id": self.snapshot_id, "source": self.source}


@dataclass
class Usage:
    """The tokens of a run, added up over its turns. Cache reads and writes are counted apart from ``input_tokens``."""

    input_tokens: int = 0
    output_tokens: int = 0
    cache_creation_input_tokens: int = 0
    cache_read_input_tokens: int = 0
    turns: int = 0

    def add(self, usage: dict[str, int]) -> None:
        """Add the tokens of one response and count the turn."""
        for name in TOKEN_FIELDS:
            setattr(self, name, getattr(self, name) + int(usage.get(name) or 0))
        self.turns += 1

    def as_dict(self) -> dict[str, int]:
        return {name: getattr(self, name) for name in (*TOKEN_FIELDS, "turns")}


@dataclass
class AskResult:
    """The result of :func:`local_data_platform.ask.ask`.

    Attributes:
        question: The question that was asked.
        status: One of :data:`STATUSES`. Only :data:`ANSWERED` is a success.
        message: Why the run did not end in an answer, in a sentence, or ``None`` when it did.
        answer: The answer, in the model's words. It is the model's claim: the rows below are the proof. When the status
            is :data:`RERUN_FAILED` or :data:`UNCONFIRMED` it was not confirmed.
        sql: The SQL that LDP ran for the answer. For a metric it is the SQL that ``query_metric`` compiled.
        parameters: The values that the SQL of a metric query has bound, in the order of its placeholders. Empty for a
            query of the model's own, which has none.
        evidence: ``metric`` when the answer is a ``query_metric`` call, ``sql`` when it is a ``query``, and ``None``
            when there is no query behind the result, which is every status but :data:`ANSWERED` and
            :data:`RERUN_FAILED`.
        metric_query: What the ``query_metric`` call that LDP ran again was asked for, which is its ``metrics``, ``by``,
            ``grain``, ``filters``, ``start`` and ``end``, when the evidence is a metric.
        columns: The name and DuckDB type of each column of ``rows``.
        rows: The rows of the query that LDP ran, as lists in column order, ready for JSON. They are what that query
            gave, and not text that the model wrote, though a value that it wrote into the SQL is in them as it is.
        row_count: How many rows there are, or ``None`` when no query ran for the answer.
        truncated_rows: Whether the query has more rows than ``rows`` holds, because of the row cap.
        tables_used: The tables that the model says it used. ``reads`` says which version of each was read.
        metrics_used: The metrics that the model says it used.
        assumptions: What the model says it assumed.
        missing: What the tables lack, when the status is :data:`CANNOT_ANSWER`.
        reads: The tables the answer read, each with its release and snapshot. A run that ends without an answer
            lists every table at the version that the run held, which is what an answer would have read.
        attempts: Every query and metric query that the model asked for, in order.
        steps: Every turn of the model.
        usage: The tokens of the run.
        model: The model that was asked for.
        served_by: The model that served the last turn. It is another model than ``model`` when a refusal fell back.
        fallback_ran: Whether server-side fallback ran in some turn.
        effort: The effort that was asked for.
        prompt_version: The version of the system prompt, see :data:`local_data_platform.ask.prompts.PROMPT_VERSION`.
        live: Whether the tables were read as they are now, in place of the current release.
        no_rows: Whether no row value was sent to the model.
        context: What the context pack held, which is its ``tables``, the ``omitted`` ones that did not fit, its
            ``estimated_tokens``, its ``max_tokens`` and its ``digest``, or ``None`` when none was sent.
        id: The id of the run, which names its transcript.
        started_at: When the run started, in UTC.
        finished_at: When it ended, in UTC.
        transcript: The path of the transcript file, or ``None`` when none was written.
    """

    question: str
    status: str
    message: str | None = None
    answer: str | None = None
    sql: str | None = None
    parameters: list[Any] = field(default_factory=list)
    evidence: str | None = None
    metric_query: dict[str, Any] | None = None
    columns: list[dict[str, Any]] = field(default_factory=list)
    rows: list[list[Any]] = field(default_factory=list)
    row_count: int | None = None
    truncated_rows: bool = False
    tables_used: list[str] = field(default_factory=list)
    metrics_used: list[str] = field(default_factory=list)
    assumptions: list[str] = field(default_factory=list)
    missing: str | None = None
    reads: list[TableRead] = field(default_factory=list)
    attempts: list[Attempt] = field(default_factory=list)
    steps: list[Step] = field(default_factory=list)
    usage: Usage = field(default_factory=Usage)
    model: str = ""
    served_by: str | None = None
    fallback_ran: bool = False
    effort: str = ""
    prompt_version: str = ""
    live: bool = False
    no_rows: bool = False
    context: dict[str, Any] | None = None
    id: str = ""
    started_at: str = ""
    finished_at: str = ""
    transcript: str | None = None

    @property
    def ok(self) -> bool:
        """Whether the question was answered and the answer was confirmed by a query that LDP ran."""
        return self.status == ANSWERED

    @property
    def failed_attempts(self) -> int:
        """How many of the queries that the model asked for did not run."""
        return sum(1 for attempt in self.attempts if not attempt.ok)

    def as_dict(self, *, rows: bool = True) -> dict[str, Any]:
        """The result as JSON-ready data, which is what ``ldp ask --json`` prints.

        Args:
            rows: Leave the ``columns`` and the ``rows`` out. The transcript does, because a file that stays next to
                the warehouse should not hold its data.
        """
        data: dict[str, Any] = {
            "id": self.id, "started_at": self.started_at, "finished_at": self.finished_at, "question": self.question,
            "status": self.status, "ok": self.ok, "message": self.message, "model": self.model,
            "served_by": self.served_by, "fallback_ran": self.fallback_ran, "effort": self.effort,
            "prompt_version": self.prompt_version, "live": self.live, "no_rows": self.no_rows,
            "context": self.context, "answer": self.answer, "sql": self.sql, "parameters": list(self.parameters),
            "evidence": self.evidence, "metric_query": self.metric_query, "row_count": self.row_count,
            "truncated_rows": self.truncated_rows, "tables_used": list(self.tables_used),
            "metrics_used": list(self.metrics_used), "assumptions": list(self.assumptions), "missing": self.missing,
            "reads": [read.as_dict() for read in self.reads],
            "attempts": [attempt.as_dict() for attempt in self.attempts],
            "steps": [step.as_dict() for step in self.steps], "usage": self.usage.as_dict(),
            "transcript": self.transcript,
        }
        if rows:
            data["columns"] = self.columns
            data["rows"] = self.rows
        return data


def write_transcript(result: AskResult, directory: str | os.PathLike, *, limits: dict[str, int]) -> Path:
    """Save the record of a run as ``<directory>/<id>.json`` and return its path.

    The file holds the question, the model, the effort, every query that the model asked for with its status, the
    tokens, the SQL of the answer and the model that served it. It holds no row of a result. The message of a failed
    query and the answer can quote a value, so it is as private as the tables. It is written to a temporary file and
    moved into place, so a reader never sees half of it.

    Args:
        result: The result of the run.
        directory: The folder, made when it is missing.
        limits: ``max_attempts``, ``max_steps`` and ``context_tokens`` of the run.

    Raises:
        OSError: If the file cannot be written.
    """
    folder = Path(directory)
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"{result.id}.json"
    body = {"format": TRANSCRIPT_FORMAT, "limits": limits, **result.as_dict(rows=False)}
    body.pop("transcript", None)
    handle, temporary = tempfile.mkstemp(dir=folder, prefix=".ask-", suffix=".tmp")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            json.dump(body, stream, indent=2, ensure_ascii=False)
            stream.write("\n")
        os.replace(temporary, target)
    except BaseException:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise
    return target


__all__ = [
    "ANSWERED",
    "ATTEMPTS_EXHAUSTED",
    "BAD_ANSWER",
    "CANNOT_ANSWER",
    "MODEL_ERROR",
    "MODEL_STOPPED",
    "REFUSED",
    "RERUN_FAILED",
    "STATUSES",
    "STEPS_EXHAUSTED",
    "TRANSCRIPT_FORMAT",
    "TRUNCATED",
    "UNCONFIRMED",
    "AskResult",
    "Attempt",
    "Step",
    "TableRead",
    "Usage",
    "write_transcript",
]
