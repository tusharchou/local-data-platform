"""Errors raised by the MCP server's tools.

Every error derives from :class:`~local_data_platform.exceptions.LDPError`. A tool call that
raises one of them is answered with an MCP error result, and the audit log records the
error's :attr:`status`.
"""

import re

from local_data_platform.exceptions import LDPError

MAX_HINT_CHARS = 1000
"""The most characters of DuckDB's hint that an agent is sent, which keeps a long list of candidate functions short."""

MAX_CONTEXT_CHARS = 500
"""The most characters of DuckDB's quote of the SQL that an agent is sent."""

_CONTEXT_START = re.compile(r"LINE \d+:")


class ToolError(LDPError):
    """Base class for errors a tool reports back to the agent.

    Attributes:
        status: The audit status recorded for the call.
        hint: What DuckDB suggests, such as ``Did you mean "rides"?``, or ``None``.
        context: The line of the SQL that DuckDB quotes, with a caret under the place, or ``None``.
    """

    status = "error"

    def __init__(self, message: str = "", *, hint: str | None = None, context: str | None = None) -> None:
        super().__init__(message)
        self.hint = hint
        self.context = context

    def payload(self) -> dict[str, str]:
        """What the agent is told, the ``type`` and ``message``, and the ``hint`` and ``context`` when there are any."""
        data = {"type": type(self).__name__, "message": str(self)}
        if self.hint:
            data["hint"] = self.hint
        if self.context:
            data["context"] = self.context
        return data


class InvalidArguments(ToolError):
    """The tool arguments are missing, of the wrong type or out of range."""

    status = "rejected"


class QueryRejected(ToolError):
    """The SQL failed the statement guard: it is not exactly one ``SELECT`` or ``WITH`` query."""

    status = "rejected"


class TableNotAllowed(ToolError):
    """The table does not exist or is not on the server's allowlist.

    The two cases share one error on purpose, so an agent cannot probe for tables it may not see.
    """

    status = "rejected"


class DatasetNotFound(ToolError):
    """No pinned dataset version with that name exists over an allowlisted table."""

    status = "rejected"


class AccessDenied(ToolError):
    """DuckDB's sandbox refused the query, for example a file read outside the allowed tables."""

    status = "denied"


class QueryTimeout(ToolError):
    """The query ran longer than the server's timeout and was interrupted."""

    status = "timeout"


class QueryFailed(ToolError):
    """DuckDB could not run the query, for example because of a syntax or binder error."""

    status = "error"


def _cut(lines: list[str], limit: int) -> str | None:
    """Join the lines, or when that is over ``limit`` characters keep the whole lines that fit and end with ``...``."""
    text = "\n".join(lines)
    if len(text) <= limit:
        return text or None
    room = limit - len("\n...")
    kept, size = [], 0
    for line in lines:
        size += len(line) + (1 if kept else 0)
        if size > room:
            break
        kept.append(line)
    return "\n".join([*(kept or [lines[0][:room]]), "..."])


def split_error(error: BaseException) -> tuple[str, str | None, str | None]:
    """Cut a DuckDB error into the message, the hint and the context.

    DuckDB writes the message on the first line. Then come its own words about how to correct the query, such as
    ``Did you mean "rides"?``, ``Candidate bindings: "fare", "ride_id"`` or a list of candidate functions, then a blank
    line, and last a quote of the SQL that starts with ``LINE n:`` and has a caret under the place. The hint is
    everything between the first line and the quote, and the context is the quote. Each is cut at a whole line when
    it is long, and is ``None`` when DuckDB wrote none.

    Args:
        error: The DuckDB error.

    Returns:
        The first line, as the tools have always reported it, the hint and the context.
    """
    lines = str(error).strip().splitlines()
    if not lines:
        return type(error).__name__, None, None
    rest = lines[1:]
    start = next((index for index, line in enumerate(rest) if _CONTEXT_START.match(line)), len(rest))
    hint = [line for line in rest[:start] if line.strip()]
    context = rest[start:]
    if hint:
        hint[0] = hint[0].lstrip()  # DuckDB indents the heading of a list of candidate functions with a tab
    return lines[0].strip(), _cut(hint, MAX_HINT_CHARS), _cut(context, MAX_CONTEXT_CHARS)


__all__ = [
    "MAX_CONTEXT_CHARS",
    "MAX_HINT_CHARS",
    "AccessDenied",
    "DatasetNotFound",
    "InvalidArguments",
    "QueryFailed",
    "QueryRejected",
    "QueryTimeout",
    "TableNotAllowed",
    "ToolError",
    "split_error",
]
