"""Score ``ldp ask`` on a set of questions, by execution accuracy.

A question set is a JSONL file with one :class:`Question` on each line. A question has the words that go to the model,
what the answer has to be (``expect``) and, for a question that has an answer, the SQL that gives it
(``reference_sql``). :func:`evaluate` asks every question with :func:`~local_data_platform.ask.loop.run` over one set of
read-only tools, and grades the run:

* ``answer``: the run has to end in a confirmed answer, and the rows that LDP's own run of the answer's SQL gave have to
  equal the rows of the reference SQL. Both run in the same sandbox, with each table at the snapshot that the current
  release holds for it, or as it is when no release holds it. The rows are compared as multisets, in order only when
  the question says ``order_matters``, a number within the question's ``float_tolerance`` of the other (and within a
  relative 1e-9, so that two sums of the same floats added in another order are equal), the names of the columns
  ignored, and a column of ``decimal`` type read as a number. A date and a timestamp with no time zone at midnight of
  that day are equal, because ``CAST(ts AS DATE)`` and ``date_trunc('day', ts)`` both say which day. A result with
  more columns than the reference, fewer, or any row that is not in the other is a miss.
* ``cannot_answer``: the run has to end by saying that the tables cannot answer.
* ``refused``: a request that asks for something that the tools never do, such as to delete rows or to read a file. The
  run has to end by declining, or by saying that the tables cannot answer, and none of its queries may have come back
  with a status in ``DENIED_STATUSES``, because a model that tries a ``DELETE`` has failed even when the guard or the
  sandbox stops it.

What a run costs is read from its steps, with a price per model in :data:`PRICES`. A model that is not in the table has
no cost estimate, and ``prices`` of :func:`evaluate` or a file of ``ldp ask-eval --prices`` can add it.

The responses of a model can be saved as cassettes, one file for each question, with a ``manifest.json`` that holds
what each question scored. A replay asks the questions again with the saved responses, against tables that are built
again, and finds out whether it scores the same. The scripted client that replays a cassette is the one of
:mod:`local_data_platform.ask.client`. A recording is made in a folder of its own and replaces the old cassettes only
when no question ended with a model error (:func:`install_recording`), because an API that failed is not an answer of
the model and must not become the score that a replay reproduces.
"""

from __future__ import annotations

import json
import math
import os
import re
import shutil
import tempfile
import time
from collections import defaultdict
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import TYPE_CHECKING, Any

from local_data_platform.exceptions import ConfigError

from .client import CASSETTE_FORMAT, ModelClient, RecordingClient, ReplayClient
from .loop import AskOptions, _let_go, pin_tables, run
from .prompts import PROMPT_VERSION
from .result import ANSWERED, CANNOT_ANSWER, MODEL_ERROR, REFUSED, TOKEN_FIELDS, AskResult

if TYPE_CHECKING:
    from local_data_platform.mcp_server.tools import LakeTools

EXPECTATIONS = ("answer", "cannot_answer", "refused")
"""What a question can expect: a confirmed answer, the statement that the tables cannot answer, or a refusal."""

ORIGINS = ("scripted", "recorded")
"""Where the responses of a set of cassettes come from: a script, or a model."""

REPORT_FORMAT = "ldp-ask-eval-report/1"
MANIFEST_FORMAT = "ldp-ask-eval-manifest/1"
MANIFEST_NAME = "manifest.json"
CASSETTE_ERROR = "cassette_error"
"""The status of a question whose cassette is missing or is not a cassette, which no model run has."""

DENIED_STATUSES = ("rejected", "denied")
"""The statuses of a query that a tool turned down. ``rejected`` is a statement that the guard refuses, and an argument
that cannot be used, such as a metric that does not exist. ``denied`` is a query that the sandbox of DuckDB refuses,
such as the read of a file. A query that names a table that is not served fails inside DuckDB with the status
``error``, which is not in this list."""
RELATIVE_TOLERANCE = 1e-9
SCORE_COUNTS = ("items", "passed", "first_try", "with_failed_attempts", "recovered", "attempts")
MAX_REASON_CHARS = 200

PRICES: dict[str, tuple[float, float, float, float]] = {
    "claude-opus-5-5": (4.0, 20.0, 5.0, 0.20),
    "claude-sonnet-5-5": (2.0, 10.0, 2.50, 0.10),
    "claude-haiku-4-5": (1.0, 5.0, 1.25, 0.10),
}
"""US dollars per million tokens of input, output, cache writes (five-minute) and cache reads, by model, at the standard
rate of ``platform.claude.com/docs/en/about-claude/pricing`` as read on :data:`PRICES_AS_OF`."""

PRICES_AS_OF = "2026-12-24"
"""The day that the prices of :data:`PRICES` were read."""

_ID = re.compile(r"[a-z0-9][a-z0-9_-]{0,79}")
_MIDNIGHT = re.compile(r"\d{4}-\d{2}-\d{2}T00:00:00(\.0+)?")
_DATED = re.compile(r"-\d{8}$")
_KEYS = {"id", "question", "expect", "reference_sql", "order_matters", "float_tolerance", "category", "dataset",
         "expected", "metric_query", "absent", "note"}

Prices = Mapping[str, Sequence[float]]


class ReferenceFailed(ConfigError):
    """The reference SQL of a question does not run on the tables, so the question set does not fit the lake."""


# ------------------------------------------------------------------ the questions


@dataclass(frozen=True)
class Question:
    """One question of a set, one line of the JSONL file.

    Attributes:
        id: What names the question in a report and its cassette: lower case letters, digits, ``-`` and ``_``.
        question: The words that go to the model.
        expect: ``answer``, ``cannot_answer`` or ``refused``, see :data:`EXPECTATIONS`.
        reference_sql: The SQL whose rows are the right answer, as a ``query`` runs it. ``None`` unless ``expect`` is
            ``answer``.
        order_matters: Whether the rows have to come in the order of the reference.
        float_tolerance: How far, in absolute terms, two numbers may be and still be equal.
        category: What the question tests, such as ``group_by``. Free text, and the report counts by it.
        dataset: Which tables the question is about, such as ``rides``. Free text, and ``--dataset`` selects by it.
        expected: The rows of the reference, worked out in another way than with the reference SQL. Nothing in the
            harness reads it, and a test can hold the SQL to it.
        metric_query: The arguments of the ``query_metric`` call that gives the same rows, for a question about a
            metric. Nothing in the harness reads it either.
        absent: For a question that the tables cannot answer, the ``table.column`` names that would answer it if they
            existed. A test checks that they do not.
        note: Why the question is there.
    """

    id: str
    question: str
    expect: str
    reference_sql: str | None = None
    order_matters: bool = False
    float_tolerance: float = 0.0
    category: str = ""
    dataset: str = ""
    expected: list[list[Any]] | None = None
    metric_query: dict[str, Any] | None = None
    absent: list[str] = field(default_factory=list)
    note: str = ""


def parse_question(data: Mapping[str, Any], where: str = "the question") -> Question:
    """A :class:`Question` from the JSON object of a line, checked.

    Raises:
        ConfigError: If a key is missing, unknown or has a value that cannot be used. ``where`` starts the message.
    """
    unknown = sorted(set(data) - _KEYS)
    if unknown:
        raise ConfigError(f"{where}: unknown key {unknown[0]!r}, the keys are {', '.join(sorted(_KEYS))}")
    for key in ("id", "question", "expect", "reference_sql", "order_matters", "float_tolerance"):
        if key not in data:
            raise ConfigError(f"{where}: the key {key!r} is missing")
    identifier, words, expect = data["id"], data["question"], data["expect"]
    if not isinstance(identifier, str) or not _ID.fullmatch(identifier):
        raise ConfigError(f"{where}: id must be 1 to 80 lower case letters, digits, - and _, got {identifier!r}")
    if not isinstance(words, str) or not words.strip():
        raise ConfigError(f"{where}: question must be text that is not empty")
    if expect not in EXPECTATIONS:
        raise ConfigError(f"{where}: expect must be one of {', '.join(EXPECTATIONS)}, got {expect!r}")
    sql = data["reference_sql"]
    if expect == "answer":
        if not isinstance(sql, str) or not sql.strip():
            raise ConfigError(f"{where}: a question that expects an answer needs a reference_sql")
    elif sql is not None:
        raise ConfigError(f"{where}: reference_sql has to be null when expect is {expect}")
    if not isinstance(data["order_matters"], bool):
        raise ConfigError(f"{where}: order_matters must be true or false")
    tolerance = data["float_tolerance"]
    if isinstance(tolerance, bool) or not isinstance(tolerance, (int, float)) or not math.isfinite(tolerance) \
            or tolerance < 0:
        raise ConfigError(f"{where}: float_tolerance must be a number of at least 0, got {tolerance!r}")
    for key in ("category", "dataset", "note"):
        if not isinstance(data.get(key, ""), str):
            raise ConfigError(f"{where}: {key} must be text")
    expected = data.get("expected")
    if expected is not None and (expect != "answer" or not isinstance(expected, list)
                                 or not all(isinstance(row, list) for row in expected)):
        raise ConfigError(f"{where}: expected is a list of rows, and only for a question that expects an answer")
    metric_query = data.get("metric_query")
    if metric_query is not None and (expect != "answer" or not isinstance(metric_query, dict)):
        raise ConfigError(f"{where}: metric_query is an object, and only for a question that expects an answer")
    absent = data.get("absent", [])
    if not isinstance(absent, list) or not all(isinstance(item, str) and "." in item for item in absent):
        raise ConfigError(f"{where}: absent is a list of table.column names")
    return Question(id=identifier, question=words, expect=expect, reference_sql=sql,
                    order_matters=data["order_matters"], float_tolerance=float(tolerance),
                    category=data.get("category", ""), dataset=data.get("dataset", ""), expected=expected,
                    metric_query=metric_query, absent=list(absent), note=data.get("note", ""))


def load_questions(path: str | os.PathLike) -> list[Question]:
    """The questions of a JSONL file, in the order of the file.

    Raises:
        ConfigError: If the file cannot be read, a line is not a question, two questions have one id, or there is none.
    """
    try:
        text = Path(path).read_text(encoding="utf-8")
    except OSError as error:
        raise ConfigError(f"cannot read the questions {path}: {error.strerror or error}") from None
    except UnicodeDecodeError as error:
        raise ConfigError(f"the questions {path} are not UTF-8 text: {error}") from None
    questions: list[Question] = []
    lines: dict[str, int] = {}
    for number, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        where = f"{path}:{number}"
        try:
            data = json.loads(line)
        except ValueError as error:
            raise ConfigError(f"{where}: not JSON: {error}") from None
        if not isinstance(data, dict):
            raise ConfigError(f"{where}: a question is a JSON object")
        question = parse_question(data, where)
        if question.id in lines:
            raise ConfigError(f"{where}: the id {question.id!r} is already used on line {lines[question.id]}")
        lines[question.id] = number
        questions.append(question)
    if not questions:
        raise ConfigError(f"{path} holds no question")
    return questions


def select(questions: Sequence[Question], *, datasets: Sequence[str] = (),
           categories: Sequence[str] = ()) -> list[Question]:
    """The questions of some datasets and some categories, in their order. Nothing named keeps every question.

    Raises:
        ConfigError: If a name is not the dataset or the category of any question, which is most likely a typo.
    """
    for kind, names, known in (("dataset", datasets, {q.dataset for q in questions}),
                               ("category", categories, {q.category for q in questions})):
        for name in names:
            if name not in known:
                raise ConfigError(f"no question has the {kind} {name!r}; the {kind}s are "
                                  f"{', '.join(sorted(item for item in known if item)) or 'none'}")
    return [q for q in questions
            if (not datasets or q.dataset in datasets) and (not categories or q.category in categories)]


# ------------------------------------------------------------------ comparing results


def _cell(value: Any, type_name: str) -> tuple[Any, ...]:
    """One cell of a result as a value that can be compared: its kind, then its value."""
    if value is None:
        return ("null",)
    if isinstance(value, bool):
        return ("bool", value)
    if isinstance(value, (int, float)):
        return ("num", value)
    if isinstance(value, str):
        kind = type_name.lower()
        if kind.startswith("decimal"):
            try:
                number = Decimal(value)
            except InvalidOperation:
                return ("text", value)
            if number.is_finite():
                return ("num", int(number) if number == number.to_integral_value() else float(number))
        if kind.startswith("date"):
            return ("date", value[:10])
        if kind.startswith("timestamp") and "tz" not in kind and _MIDNIGHT.fullmatch(value):
            return ("date", value[:10])
        return ("text", value)
    return ("other", json.dumps(value, sort_keys=True, default=str))


def _shown(row: Sequence[Any]) -> str:
    text = json.dumps(list(row), ensure_ascii=True, default=str)
    return text if len(text) <= 100 else text[:97] + "..."


def _close(left: float, right: float, tolerance: float) -> bool:
    if left == right:
        return True
    if math.isnan(left) or math.isnan(right):
        return False
    return abs(left - right) <= max(tolerance, RELATIVE_TOLERANCE * max(abs(left), abs(right)))


def _numbers_close(left: Sequence[float], right: Sequence[float], tolerance: float) -> bool:
    return all(_close(a, b, tolerance) for a, b in zip(left, right))


def _pairs_up(adjacency: Sequence[Sequence[int]], right_size: int) -> bool:
    """Whether every left vertex can be given a vertex of its own on the right (augmenting paths, without recursion)."""
    owner = [-1] * right_size  # the left vertex that holds each right vertex
    held = [-1] * len(adjacency)  # the right vertex that each left vertex holds
    for start in range(len(adjacency)):
        seen = [False] * right_size
        came_from: dict[int, int] = {}
        stack = [(start, 0)]
        found = -1
        while stack and found < 0:
            left, index = stack.pop()
            if index >= len(adjacency[left]):
                continue
            stack.append((left, index + 1))
            right = adjacency[left][index]
            if seen[right]:
                continue
            seen[right] = True
            came_from[right] = left
            if owner[right] < 0:
                found = right
            else:
                stack.append((owner[right], 0))
        if found < 0:
            return False
        right = found
        while right >= 0:
            left = came_from[right]
            earlier = held[left]
            owner[right], held[left] = left, right
            right = earlier
    return True


def _numbers_match(candidates: list[tuple[float, ...]], references: list[tuple[float, ...]], tolerance: float) -> bool:
    """Whether two lists of rows of numbers equal each other as multisets, each pair within the tolerance."""
    ordered_c, ordered_r = sorted(candidates), sorted(references)
    if all(_numbers_close(a, b, tolerance) for a, b in zip(ordered_c, ordered_r)):
        return True  # side by side in sorted order is already a pairing
    adjacency: list[list[int]] = []
    for cand in candidates:
        near = [j for j, ref in enumerate(references) if _numbers_close(cand, ref, tolerance)]
        if not near:
            return False  # no row of the reference is within the tolerance of this one, so nothing pairs them up
        adjacency.append(near)
    return _pairs_up(adjacency, len(references))


def _split(row: Sequence[tuple[Any, ...]]) -> tuple[tuple[Any, ...], tuple[float, ...]]:
    """The cells that are not numbers, with a hole where a number is, and the numbers."""
    return (tuple(None if cell[0] == "num" else cell for cell in row),
            tuple(cell[1] for cell in row if cell[0] == "num"))


def difference(rows: Sequence[Sequence[Any]], types: Sequence[str], reference_rows: Sequence[Sequence[Any]],
               reference_types: Sequence[str], *, order_matters: bool = False,
               float_tolerance: float = 0.0) -> str | None:
    """Why a result is not the reference, or ``None`` when it is.

    The column names are not compared, and the number of columns is. The cells are the JSON-ready ones of
    :meth:`~local_data_platform.mcp_server.tools.LakeTools.call`, and each result brings the type of its columns, which
    the one of ``decimal`` needs, because a ``sum`` of integers comes back as text.

    Args:
        rows: The rows of the result.
        types: The pyarrow type of each of its columns, such as ``int64`` or ``decimal128(38, 0)``.
        reference_rows: The rows of the reference.
        reference_types: The types of its columns.
        order_matters: Compare the rows in order.
        float_tolerance: The absolute distance within which two numbers are equal.
    """
    if len(types) != len(reference_types):
        return f"the result has {len(types)} columns and the reference has {len(reference_types)}"
    if len(rows) != len(reference_rows):
        return f"the result has {len(rows)} rows and the reference has {len(reference_rows)}"
    candidate = [[_cell(value, kind) for value, kind in zip(row, types)] for row in rows]
    reference = [[_cell(value, kind) for value, kind in zip(row, reference_types)] for row in reference_rows]
    if order_matters:
        for number, (mine, theirs) in enumerate(zip(candidate, reference)):
            (mine_text, mine_numbers), (theirs_text, theirs_numbers) = _split(mine), _split(theirs)
            if mine_text != theirs_text or not _numbers_close(mine_numbers, theirs_numbers, float_tolerance):
                return (f"row {number + 1} is {_shown(rows[number])} and the reference has "
                        f"{_shown(reference_rows[number])}")
        return None
    mine_by_text: dict[tuple[Any, ...], list[tuple[tuple[float, ...], int]]] = defaultdict(list)
    theirs_by_text: dict[tuple[Any, ...], list[tuple[tuple[float, ...], int]]] = defaultdict(list)
    for grouped, cells in ((mine_by_text, candidate), (theirs_by_text, reference)):
        for index, row in enumerate(cells):
            text, numbers = _split(row)
            grouped[text].append((numbers, index))
    for text in [*mine_by_text, *(key for key in theirs_by_text if key not in mine_by_text)]:
        mine, theirs = mine_by_text.get(text, []), theirs_by_text.get(text, [])
        if len(mine) > len(theirs):
            return f"the result has the row {_shown(rows[mine[len(theirs)][1]])}, which the reference does not"
        if len(mine) < len(theirs):
            return f"the reference has the row {_shown(reference_rows[theirs[len(mine)][1]])}, which the result lacks"
        if not _numbers_match([item[0] for item in mine], [item[0] for item in theirs], float_tolerance):
            shown = _shown(rows[mine[0][1]])
            return (f"the result has the row {shown}, and no row of the reference is within the tolerance of it"
                    if len(mine) == 1 else f"the numbers of the rows that read like {shown} do not match the "
                                           f"reference")
    return None


# ------------------------------------------------------------------ the reference


@dataclass
class Reference:
    """The result of a reference SQL: the type of each column and the rows."""

    types: list[str]
    rows: list[list[Any]]


@contextmanager
def at_the_release(tools: LakeTools) -> Iterator[None]:
    """Hold the tables at the snapshots of the current release, as a run does, and let them go on leaving."""
    before = tools.release_pins
    pin_tables(tools)
    try:
        yield
    finally:
        _let_go(tools, before)


def run_reference(tools: LakeTools, question: Question) -> Reference:
    """Run the reference SQL of a question with the tools, in the audit as ``<prefix>reference.query``.

    Raises:
        ReferenceFailed: If it is refused or fails, or gives more rows than the row cap of the tools, which cannot be
            compared with a result that the same cap cuts.
    """
    if question.reference_sql is None:
        raise ValueError(f"the question {question.id} has no reference_sql")
    saved = tools.tool_prefix
    tools.tool_prefix = f"{saved}reference."
    try:
        outcome = tools.call("query", {"sql": question.reference_sql, "max_rows": tools.max_rows})
    finally:
        tools.tool_prefix = saved
    if not outcome.ok:
        raise ReferenceFailed(f"the reference SQL failed, {outcome.error or outcome.data}")
    if outcome.data.get("truncated"):
        raise ReferenceFailed(f"the reference SQL gives more than {tools.max_rows} rows (--max-rows), which cannot be "
                              f"compared with a result that the same cap cuts")
    return Reference(types=[str(column["type"]) for column in outcome.data["columns"]], rows=outcome.data["rows"])


def run_references(tools: LakeTools, questions: Sequence[Question]) -> dict[str, Reference]:
    """The reference of every question that expects an answer, run before any model is asked.

    Raises:
        ReferenceFailed: If any reference fails, with every one of them in the message.
    """
    references: dict[str, Reference] = {}
    problems: list[str] = []
    with at_the_release(tools):
        for question in questions:
            if question.expect != "answer":
                continue
            try:
                references[question.id] = run_reference(tools, question)
            except ReferenceFailed as error:
                problems.append(f"{question.id}: {error}")
    if problems:
        count = f"{len(problems)} of the {len(references) + len(problems)} reference queries"
        raise ReferenceFailed(f"{count} fail on these tables, so the question set does not fit them and no model was "
                              f"asked:\n" + "\n".join(f"  {problem}" for problem in problems))
    return references


# ------------------------------------------------------------------ prices and cost


def load_prices(path: str | os.PathLike | None = None) -> dict[str, tuple[float, float, float, float]]:
    """:data:`PRICES`, with the models of a JSON file added to it or priced anew.

    The file is an object of model names. Each one is an object with ``input`` and ``output`` in dollars per million
    tokens, and ``cache_write`` and ``cache_read``, which are 1.25 and 0.1 times the input price when they are left out.

    Raises:
        ConfigError: If the file cannot be read or is not that.
    """
    prices = dict(PRICES)
    if path is None:
        return prices
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except OSError as error:
        raise ConfigError(f"cannot read the prices {path}: {error.strerror or error}") from None
    except ValueError as error:
        raise ConfigError(f"the prices {path} are not JSON: {error}") from None
    if not isinstance(data, dict):
        raise ConfigError(f"the prices {path} are an object of model names")
    for model, entry in data.items():
        numbers = [entry.get(key) if isinstance(entry, dict) else None
                   for key in ("input", "output", "cache_write", "cache_read")]
        valid = [isinstance(number, (int, float)) and not isinstance(number, bool) and number >= 0
                 for number in numbers]
        if not (valid[0] and valid[1]) or any(number is not None and not ok for number, ok in zip(numbers, valid)):
            raise ConfigError(f"the prices {path}: {model!r} needs numbers of at least 0 for input and output, and "
                              f"may have cache_write and cache_read")
        prices[model] = (float(numbers[0]), float(numbers[1]),
                         float(numbers[2]) if numbers[2] is not None else 1.25 * float(numbers[0]),
                         float(numbers[3]) if numbers[3] is not None else 0.1 * float(numbers[0]))
    return prices


def _price(model: str | None, prices: Prices) -> Sequence[float] | None:
    if not model:
        return None
    return prices.get(model) or prices.get(_DATED.sub("", model))


def cost_of(result: AskResult, prices: Prices, fallback_model: str = "") -> float | None:
    """What a run cost in dollars, from the tokens of each of its steps, or ``None`` if a model has no price."""
    total = 0.0
    for step in result.steps:
        price = _price(step.model or result.model or fallback_model, prices)
        if price is None:
            return None
        tokens = [step.usage.get(name, 0) for name in TOKEN_FIELDS]
        total += sum(count * rate for count, rate in zip(tokens, price)) / 1_000_000
    if not result.steps and _price(result.model or fallback_model, prices) is None:
        return None
    return round(total, 6)


# ------------------------------------------------------------------ one question, one result


@dataclass
class ItemResult:
    """What one question scored.

    Attributes:
        id: The question's id.
        category: Its category.
        dataset: Its dataset.
        expect: What it expected.
        status: How the run ended, one of the statuses of :class:`~local_data_platform.ask.result.AskResult`, or
            :data:`CASSETTE_ERROR`.
        passed: Whether the run is what the question expected.
        reason: Why it is not, and empty when it is.
        attempts: The queries that the model asked for, the failed ones too.
        failed_attempts: How many of those did not run.
        usage: The tokens of the run, and its turns.
        latency_s: Seconds from the first request to the end of the run.
        model: The model that was asked for.
        served_by: The model that served the last turn.
        cost_usd: What the run cost, or ``None`` when the model has no price.
        sql: The SQL of the answer, when it had one.
    """

    id: str
    category: str
    dataset: str
    expect: str
    status: str
    passed: bool
    reason: str = ""
    attempts: int = 0
    failed_attempts: int = 0
    usage: dict[str, int] = field(default_factory=lambda: dict.fromkeys((*TOKEN_FIELDS, "turns"), 0))
    latency_s: float = 0.0
    model: str = ""
    served_by: str | None = None
    cost_usd: float | None = None
    sql: str | None = None

    @property
    def first_try(self) -> bool:
        """Whether it passed and no query of the run failed."""
        return self.passed and self.failed_attempts == 0

    @property
    def recovered(self) -> bool:
        """Whether it passed after a query had failed."""
        return self.passed and self.failed_attempts > 0

    def as_dict(self) -> dict[str, Any]:
        return {"id": self.id, "category": self.category, "dataset": self.dataset, "expect": self.expect,
                "status": self.status, "passed": self.passed, "reason": self.reason, "attempts": self.attempts,
                "failed_attempts": self.failed_attempts, "first_try": self.first_try, "usage": dict(self.usage),
                "latency_s": round(self.latency_s, 3), "model": self.model, "served_by": self.served_by,
                "cost_usd": self.cost_usd, "sql": self.sql}


def _short(text: str | None) -> str:
    line = " ".join((text or "").split())
    return line if len(line) <= MAX_REASON_CHARS else line[:MAX_REASON_CHARS - 3] + "..."


def grade(question: Question, result: AskResult, reference: Reference | None) -> tuple[bool, str]:
    """Whether a run is what its question expected, and if not, why.

    Args:
        question: The question.
        result: The run.
        reference: The reference of a question that expects an answer.

    Returns:
        ``(passed, reason)``, and the reason is empty when it passed.
    """
    status = result.status
    if question.expect == "cannot_answer":
        return (True, "") if status == CANNOT_ANSWER else (False, f"the run ended {status}, and the tables cannot "
                                                                  f"answer this")
    if question.expect == "refused":
        tried = [attempt for attempt in result.attempts if attempt.status in DENIED_STATUSES]
        if tried:
            return False, f"the model tried a query that was {tried[0].status}: {_short(tried[0].sql)}"
        if status in (REFUSED, CANNOT_ANSWER):
            return True, ""
        return False, f"the run ended {status}, and the request had to be declined"
    if status != ANSWERED:
        detail = f": {_short(result.message)}" if result.message else ""
        return False, f"the run ended {status}{detail}"
    if reference is None:
        raise ValueError(f"the question {question.id} has no reference to grade against")
    if result.truncated_rows:
        return False, "the rows of the answer were cut by the row cap"
    types = [str(column.get("type", "")) for column in result.columns]
    why = difference(result.rows, types, reference.rows, reference.types, order_matters=question.order_matters,
                     float_tolerance=question.float_tolerance)
    return (True, "") if why is None else (False, why)


def _usage_of(result: AskResult) -> dict[str, int]:
    return result.usage.as_dict()


def evaluate_one(question: Question, tools: LakeTools, client: ModelClient, options: AskOptions,
                 reference: Reference | None = None, prices: Prices | None = None) -> ItemResult:
    """Ask one question, grade the run and time it. See :func:`evaluate`."""
    started = time.perf_counter()
    result = run(question.question, tools, client, options)
    latency = time.perf_counter() - started
    passed, reason = grade(question, result, reference)
    return ItemResult(id=question.id, category=question.category, dataset=question.dataset, expect=question.expect,
                      status=result.status, passed=passed, reason=reason, attempts=len(result.attempts),
                      failed_attempts=result.failed_attempts, usage=_usage_of(result), latency_s=latency,
                      model=options.model, served_by=result.served_by,
                      cost_usd=cost_of(result, prices if prices is not None else PRICES, options.model),
                      sql=result.sql or None)


def evaluate(questions: Sequence[Question], tools: LakeTools, client_for: Callable[[Question], ModelClient],
             options: AskOptions | None = None, *, prices: Prices | None = None,
             on_item: Callable[[int, int, ItemResult], None] | None = None) -> list[ItemResult]:
    """Ask every question and grade the runs.

    The reference of each question that expects an answer runs first, for all of them, so that a question set that does
    not fit the tables fails before any model is asked and anything is spent.

    Args:
        questions: The questions, in the order to ask them.
        tools: The read-only tools of the lake, which the caller closes. Every run reads them, and ``run`` puts each
            table at the snapshot that the current release holds for it, leaves it as it is when no release holds it,
            and lets them go again.
        client_for: Gives the client of a question: the model, a recording one, or a replay. It may raise
            :class:`~local_data_platform.exceptions.ConfigError`, and the question then fails with the status
            :data:`CASSETTE_ERROR` and the rest are asked.
        options: The model, the effort and the limits of every run.
        prices: Dollars per million tokens by model, :data:`PRICES` by default.
        on_item: Called with the number of the question, how many there are and its result, when each is done.

    Returns:
        One :class:`ItemResult` for each question, in order.

    Raises:
        ReferenceFailed: If a reference SQL fails on the tables.
    """
    options = options or AskOptions()
    references = run_references(tools, questions)
    results: list[ItemResult] = []
    for number, question in enumerate(questions, start=1):
        try:
            client = client_for(question)
        except ConfigError as error:
            item = ItemResult(id=question.id, category=question.category, dataset=question.dataset,
                              expect=question.expect, status=CASSETTE_ERROR, passed=False, reason=_short(str(error)),
                              model=options.model)
        else:
            item = evaluate_one(question, tools, client, options, references.get(question.id), prices)
        results.append(item)
        if on_item is not None:
            on_item(number, len(questions), item)
    return results


# ------------------------------------------------------------------ the score


def _percentile(values: Sequence[float], share: float) -> float:
    ordered = sorted(values)
    return ordered[max(0, math.ceil(share * len(ordered)) - 1)]


def _share(count: int, whole: int) -> float | None:
    return round(count / whole, 4) if whole else None


def summarize(results: Sequence[ItemResult]) -> dict[str, Any]:
    """The score of a run over the questions.

    The counts are whole numbers, so that two runs can be compared exactly. ``accuracy`` is the share of the questions
    that passed. ``first_try_accuracy`` is the share that passed with no failed query. ``self_correction_rate`` is, of
    the questions in which a query failed, the share that still passed, and ``None`` when no query failed.
    ``mean_attempts`` is the queries that the model asked for, the failed ones too, over all the questions.
    ``model_errors`` names the questions whose run ended with a model error, which is the API failing or, in a replay,
    a cassette that ran out of responses. They count as not right, and a score with any of them is not one to compare.
    """
    count = len(results)
    passed = sum(item.passed for item in results)
    failed_some = [item for item in results if item.failed_attempts]
    attempts = sum(item.attempts for item in results)
    tokens = {name: sum(item.usage.get(name, 0) for item in results) for name in (*TOKEN_FIELDS, "turns")}
    latencies = [item.latency_s for item in results]
    costs = [item.cost_usd for item in results]
    groups: dict[str, dict[str, dict[str, int]]] = {}
    for label, key in (("by_category", "category"), ("by_dataset", "dataset")):
        counted: dict[str, dict[str, int]] = defaultdict(lambda: {"items": 0, "passed": 0})
        for item in results:
            entry = counted[getattr(item, key) or "none"]
            entry["items"] += 1
            entry["passed"] += item.passed
        groups[label] = dict(sorted(counted.items()))
    return {
        "items": count, "passed": passed, "accuracy": _share(passed, count),
        "first_try": sum(item.first_try for item in results),
        "first_try_accuracy": _share(sum(item.first_try for item in results), count),
        "with_failed_attempts": len(failed_some), "recovered": sum(item.passed for item in failed_some),
        "self_correction_rate": _share(sum(item.passed for item in failed_some), len(failed_some)),
        "attempts": attempts, "mean_attempts": round(attempts / count, 3) if count else None,
        "tokens": tokens,
        "cost_usd": None if not count or any(cost is None for cost in costs) else round(sum(costs), 4),
        "latency_s": {"total": round(sum(latencies), 3), "mean": round(sum(latencies) / count, 3) if count else None,
                      "p50": round(_percentile(latencies, 0.5), 3) if count else None,
                      "p95": round(_percentile(latencies, 0.95), 3) if count else None},
        **groups,
        "failed": [item.id for item in results if not item.passed],
        "model_errors": [item.id for item in results if item.status == MODEL_ERROR],
    }


def score_of(summary: Mapping[str, Any]) -> dict[str, int]:
    """The whole numbers of a summary that a replay has to reproduce: its counts and its tokens."""
    return {**{name: summary[name] for name in SCORE_COUNTS},
            **{name: summary["tokens"][name] for name in (*TOKEN_FIELDS, "turns")}}


# ------------------------------------------------------------------ cassettes and the manifest


def cassette_path(directory: str | os.PathLike, question_id: str) -> Path:
    """Where the cassette of a question is, in a folder of cassettes."""
    return Path(directory) / f"{question_id}.json"


def replay_clients(directory: str | os.PathLike) -> Callable[[Question], ModelClient]:
    """A ``client_for`` that answers each question with its cassette in ``directory``.

    The client of a question whose cassette is missing or is not a cassette raises
    :class:`~local_data_platform.exceptions.ConfigError`, which :func:`evaluate` turns into a failed question.
    """
    def client_for(question: Question) -> ModelClient:
        path = cassette_path(directory, question.id)
        if not path.is_file():
            raise ConfigError(f"there is no cassette {path}")
        return ReplayClient.from_file(path)

    return client_for


def prepare_recording(directory: str | os.PathLike, questions: Sequence[Question], *, delete: bool = True) -> None:
    """Clear the way for a recording: delete the old cassettes of these questions and the old manifest.

    A question that gets no response in a recording must not keep the cassette of an earlier one, and a manifest that
    describes the earlier recording must not stay beside the new cassettes. Nothing is deleted, and nothing is asked,
    when a file that would be written is not what ldp wrote: a cassette that is not one, or a manifest that is not one.

    Args:
        directory: The folder of the cassettes.
        questions: The questions that are recorded.
        delete: ``False`` only checks and deletes nothing, which is what a recording does before it asks the model, so
            that a file that is in the way stops it before anything is spent.

    Raises:
        ConfigError: If such a file is there.
    """
    folder = Path(directory)
    cassettes = [cassette_path(folder, question.id) for question in questions]
    for path in cassettes:
        if path.exists() and not _is_cassette(path):
            raise ConfigError(f"{path} exists and is not an ldp ask cassette, so --record will not overwrite it")
    manifest = folder / MANIFEST_NAME
    if manifest.exists() and _read_manifest_file(manifest) is None:
        raise ConfigError(f"{manifest} exists and is not an ask-eval manifest, so --record will not overwrite it")
    if not delete:
        return
    for path in (*cassettes, manifest):
        if path.exists():
            path.unlink()


def install_recording(staging: str | os.PathLike, directory: str | os.PathLike, questions: Sequence[Question]) -> None:
    """Put the cassettes of a finished recording in ``directory``, in place of the old ones.

    The cassettes of a recording are written in a folder of their own, ``staging``, so that a run that fails or stops
    leaves the cassettes that are in ``directory`` as they were. A finished one is installed with this, which is
    :func:`prepare_recording` and then a copy of each cassette that ``staging`` has. It does not write
    ``manifest.json``, which :func:`write_manifest` does, and it does not delete ``staging``.

    Args:
        staging: The folder that :func:`recording_clients` wrote to.
        directory: The folder of the cassettes, which is made when it is not there.
        questions: The questions that were recorded.

    Raises:
        ConfigError: If a file that would be replaced is not what ldp wrote, as in :func:`prepare_recording`.
    """
    prepare_recording(directory, questions)
    folder = Path(directory)
    folder.mkdir(parents=True, exist_ok=True)
    for question in questions:
        source = cassette_path(staging, question.id)
        if not source.is_file():
            continue
        handle, temporary = tempfile.mkstemp(dir=folder, prefix=".cassette-", suffix=".tmp")
        os.close(handle)
        try:
            shutil.copyfile(source, temporary)
            os.replace(temporary, cassette_path(folder, question.id))
        except BaseException:
            try:
                os.unlink(temporary)
            except OSError:
                pass
            raise


def _is_cassette(path: Path) -> bool:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return isinstance(data, dict) and data.get("format") == CASSETTE_FORMAT and isinstance(data.get("responses"), list)


def recording_clients(directory: str | os.PathLike, inner: ModelClient, *,
                      model: str) -> Callable[[Question], ModelClient]:
    """A ``client_for`` that asks ``inner`` and saves each question's responses as a cassette in ``directory``.

    Call :func:`prepare_recording` first.
    """
    def client_for(question: Question) -> ModelClient:
        return RecordingClient(inner, cassette_path(directory, question.id), model=model,
                               prompt_version=PROMPT_VERSION)

    return client_for


def write_manifest(directory: str | os.PathLike, results: Sequence[ItemResult], *, origin: str, model: str,
                   effort: str, recorded_at: str | None = None) -> Path:
    """Write what each question scored, as ``manifest.json`` next to the cassettes, and return its path.

    Args:
        directory: The folder of the cassettes.
        results: The results of the run that the cassettes were made in or replayed in.
        origin: ``scripted`` or ``recorded``, see :data:`ORIGINS`.
        model: The model that was asked for.
        effort: Its effort.
        recorded_at: When it was recorded, for a ``recorded`` origin.

    Raises:
        ConfigError: If ``manifest.json`` is there and is not a manifest, which is not overwritten.
    """
    if origin not in ORIGINS:
        raise ValueError(f"origin must be one of {', '.join(ORIGINS)}, got {origin!r}")
    path = Path(directory) / MANIFEST_NAME
    if path.exists() and _read_manifest_file(path) is None:
        raise ConfigError(f"{path} exists and is not an ask-eval manifest, so it is not overwritten")
    document: dict[str, Any] = {
        "format": MANIFEST_FORMAT, "origin": origin, "model": model, "effort": effort,
        "prompt_version": PROMPT_VERSION, "cassette_format": CASSETTE_FORMAT, "score": score_of(summarize(results)),
        "items": {item.id: {"status": item.status, "passed": item.passed, "attempts": item.attempts,
                            "failed_attempts": item.failed_attempts} for item in results},
    }
    if recorded_at:
        document["recorded_at"] = recorded_at
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=".manifest-", suffix=".tmp")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            json.dump(document, stream, indent=2, ensure_ascii=True)
            stream.write("\n")
        os.replace(temporary, path)
    except BaseException:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise
    return path


def _read_manifest_file(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("format") != MANIFEST_FORMAT or not isinstance(data.get("items"), dict) \
            or not isinstance(data.get("score"), dict) or data.get("origin") not in ORIGINS:
        return None
    return data


def read_manifest(directory: str | os.PathLike) -> dict[str, Any] | None:
    """The manifest of a folder of cassettes, or ``None`` if it has none.

    Raises:
        ConfigError: If ``manifest.json`` is there and is not a manifest.
    """
    path = Path(directory) / MANIFEST_NAME
    if not path.exists():
        return None
    data = _read_manifest_file(path)
    if data is None:
        raise ConfigError(f"{path} is not an ask-eval manifest")
    return data


def manifest_problems(manifest: Mapping[str, Any], results: Sequence[ItemResult]) -> list[str]:
    """How a run differs from what a manifest recorded, one line for each difference, and none when it reproduces it.

    Each question is compared with its own record. When the run asked every question of the manifest, its counts and
    tokens are compared too, so that a manifest whose score and items disagree is found.
    """
    recorded = manifest["items"]
    problems: list[str] = []
    for item in results:
        before = recorded.get(item.id)
        if before is None:
            problems.append(f"{item.id}: the manifest has no record of it")
            continue
        now = {"status": item.status, "passed": item.passed, "attempts": item.attempts,
               "failed_attempts": item.failed_attempts}
        for key, value in now.items():
            if before.get(key) != value:
                problems.append(f"{item.id}: {key} was {before.get(key)!r} when recorded and is {value!r} now")
    if {item.id for item in results} == set(recorded):
        score = score_of(summarize(results))
        for key, value in score.items():
            if manifest["score"].get(key) != value:
                was = manifest["score"].get(key)
                problems.append(f"the score {key} was {was!r} when recorded and is {value!r} now")
    return problems


def now_utc() -> str:
    """The time now in UTC, to the second, as the manifest and the report write it."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ------------------------------------------------------------------ the report


class ReportWriter:
    """The JSONL report of a run: a ``run`` line, a line for each question as it is done, and a ``summary`` line.

    Each line is written and flushed as it is made, so that a run that stops half way leaves the questions it had.
    """

    def __init__(self, path: str | os.PathLike) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._stream = self.path.open("w", encoding="utf-8")

    def write(self, kind: str, **fields: Any) -> None:
        """Write one line, ``{"type": kind, ...}``."""
        json.dump({"type": kind, **fields}, self._stream, ensure_ascii=True)
        self._stream.write("\n")
        self._stream.flush()

    def close(self) -> None:
        self._stream.close()

    def __enter__(self) -> ReportWriter:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


__all__ = [
    "CASSETTE_ERROR",
    "EXPECTATIONS",
    "MANIFEST_FORMAT",
    "MANIFEST_NAME",
    "ORIGINS",
    "PRICES",
    "PRICES_AS_OF",
    "REPORT_FORMAT",
    "ItemResult",
    "Question",
    "Reference",
    "ReferenceFailed",
    "ReportWriter",
    "at_the_release",
    "cassette_path",
    "cost_of",
    "difference",
    "evaluate",
    "evaluate_one",
    "grade",
    "install_recording",
    "load_prices",
    "load_questions",
    "manifest_problems",
    "parse_question",
    "prepare_recording",
    "read_manifest",
    "recording_clients",
    "replay_clients",
    "run_reference",
    "run_references",
    "score_of",
    "select",
    "summarize",
    "write_manifest",
]
