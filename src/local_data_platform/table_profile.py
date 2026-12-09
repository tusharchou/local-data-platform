"""Profile a table, one row for each column.

``ldp profile`` and the ``profile_table`` tool of ``ldp mcp`` show what a table looks like before anyone writes SQL for
it. For every column they give the type, the percentage of nulls, the approximate number of distinct values, the
smallest and the largest value, the mean and the quartiles. DuckDB's ``SUMMARIZE`` works all of it out in one pass over
the table.

The distinct count and the quartiles are estimates, and DuckDB's estimate of the distinct count can be higher than the
number of rows, so the profile cuts it to the number of rows. The smallest and the largest value, the mean and the
quartiles are text, as DuckDB prints them, so a date, a decimal or a number of nineteen digits keeps every digit. A
column that has no value has none of them, and a column of text has no mean and no quartiles.

DuckDB 1.1.0 and 1.5.6 cannot summarize a column of floating point numbers that holds NaN, infinity or numbers too
large to square, and DuckDB 2.0.1 can. They stop the whole table with ``STDDEV_SAMP is out of range``. The profile then
goes column by column, and a column that DuckDB cannot summarize says why in its ``error``, so it hides none of the
others.

The module does not import DuckDB. The caller gives it a function that runs SQL, so the same code profiles a table in
the engine of the command line and in the sandbox of the MCP server.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import pyarrow as pa

from local_data_platform.engine.duckdb.row_filter import quote_identifier

PROFILE_FIELDS = ("column", "type", "null_percent", "approx_distinct", "min", "max", "mean", "q25", "q50", "q75")
"""The keys that every column of a profile has, in the order the table shows them. Each column also has ``error``."""

NOTE = ("approx_distinct and the quartiles q25, q50 and q75 are estimates, and approx_distinct is cut to the number "
        "of rows when DuckDB's estimate is higher. min, max, mean and the quartiles are text, as DuckDB prints them, "
        "and a column that has no value for one of them has null.")
"""What a reader needs to know to read a profile. The tool of the MCP server returns it with every profile."""

CELL_WIDTH = 32
"""Longer text is cut to this many characters in the table, and kept whole in the JSON. A timestamp with microseconds
and an offset such as +05:30 is 32 characters, so none that DuckDB prints is cut."""

_SUMMARY_COLUMNS = ("column_name", "column_type", "null_percentage", "approx_unique", "min", "max", "avg", "q25", "q50",
                    "q75", "count")

Runner = Callable[[str], tuple[pa.Table, bool]]
"""Runs one query and returns its rows and whether there were more rows than the caller allows."""


@dataclass
class Profile:
    """What a table holds, column by column.

    Attributes:
        row_count: The rows of the table, which is the same for every column.
        columns: One dict for each column, with the keys of :data:`PROFILE_FIELDS` and ``error``. ``error`` is ``None``
            unless DuckDB could not summarize the column, and then every key but ``column``, ``type`` and ``error`` is
            ``None``.
        truncated: Whether the table has more columns than the caller allows.
        sql: The query that profiled the table as a whole.
    """

    row_count: int
    columns: list[dict[str, Any]] = field(default_factory=list)
    truncated: bool = False
    sql: str = ""

    def as_dict(self) -> dict[str, Any]:
        """The profile as JSON-ready data, which the command line and the MCP tool both print after what they add."""
        return {"row_count": self.row_count, "columns": self.columns, "note": NOTE}


def summarize_sql(relation: str, column: str | None = None) -> str:
    """The query that profiles a table, or one column of it.

    Args:
        relation: SQL that names the table or the view, already quoted.
        column: A column name, to profile that column alone.

    Returns:
        One ``SELECT`` over ``SUMMARIZE``. It is a ``SELECT``, so the guard of the MCP sandbox lets it through.
    """
    source = relation if column is None else f"(SELECT {quote_identifier(column)} FROM {relation})"
    names = ", ".join(quote_identifier(name) for name in _SUMMARY_COLUMNS)
    return f"SELECT {names} FROM (SUMMARIZE {source})"


def profile_relation(run: Runner, relation: str, *,
                     failure: type[BaseException] | tuple[type[BaseException], ...]) -> Profile:
    """Profile a table with ``SUMMARIZE``, and column by column when DuckDB cannot summarize the table as a whole.

    Args:
        run: Runs a query and returns ``(rows, truncated)``.
        relation: SQL that names the table or the view, already quoted.
        failure: What ``run`` raises when DuckDB cannot run a query. Anything else, such as a timeout, goes through.

    Returns:
        The profile.

    Raises:
        Exception: What ``run`` raised for the table as a whole, when not one column can be summarized, because then
            the table cannot be read and that message says why.
    """
    sql = summarize_sql(relation)
    try:
        summary, truncated = run(sql)
    except failure as error:
        first = error
    else:
        row_count, columns = _shape(summary)
        return Profile(row_count, columns, truncated, sql)
    described, truncated = run(f"SELECT column_name, column_type FROM (DESCRIBE {relation})")
    columns, row_count = [], None
    for name, kind in zip(described.column("column_name").to_pylist(), described.column("column_type").to_pylist()):
        try:
            one, _ = run(summarize_sql(relation, name))
        except failure as error:
            columns.append({**dict.fromkeys((*PROFILE_FIELDS, "error")), "column": name, "type": kind,
                            "error": _reason(error)})
            continue
        count, [column] = _shape(one)
        row_count = count if row_count is None else row_count
        columns.append(column)
    if row_count is None:
        raise first
    return Profile(row_count, columns, truncated, sql)


def _reason(error: BaseException) -> str:
    """Why DuckDB could not summarize a column, on one line, with a hint for the failure of the standard deviation."""
    text = str(error).strip()
    line = text.splitlines()[0] if text else type(error).__name__
    if "STDDEV_SAMP is out of range" in line:
        line += " (NaN, infinity and numbers too large to square can stop DuckDB's standard deviation)"
    return line


def _shape(summary: pa.Table) -> tuple[int, list[dict[str, Any]]]:
    """The row count and the columns of the rows that ``SUMMARIZE`` returned."""
    rows = summary.to_pylist()
    columns = []
    for row in rows:
        percent = row["null_percentage"]
        columns.append({
            "column": row["column_name"], "type": row["column_type"],
            "null_percent": float(percent) if percent is not None else None,
            "approx_distinct": min(row["approx_unique"], row["count"]),
            "min": row["min"], "max": row["max"], "mean": row["avg"],
            "q25": row["q25"], "q50": row["q50"], "q75": row["q75"], "error": None,
        })
    return (rows[0]["count"] if rows else 0), columns


def _shown(value: Any) -> Any:
    """A value as the table shows it, which is a dash for nothing, and text on one line that fits a cell."""
    if value is None:
        return "-"
    if not isinstance(value, str):
        return value
    text = value.replace("\n", "\\n").replace("\r", "\\r").replace("\t", "\\t")
    return text if len(text) <= CELL_WIDTH else text[:CELL_WIDTH - 3] + "..."


def profile_text(heading: str, profile: Profile) -> str:
    """The profile as text for a person, which is the heading, the table, and what a reader needs below it.

    Args:
        heading: The first line, which says what was profiled.
        profile: The profile.

    Returns:
        The lines, joined with newlines, with none at the end.
    """
    from local_data_platform.cli import format_table

    rows = [{key: _shown(column[key]) for key in PROFILE_FIELDS} for column in profile.columns]
    lines = [heading, format_table(rows, float_digits=2, right=PROFILE_FIELDS[2:])]
    lines.extend(f"{column['column']} could not be summarized: {column['error']}"
                 for column in profile.columns if column["error"])
    lines.append("approx_distinct and the quartiles are estimates.")
    return "\n".join(lines)


__all__ = ["CELL_WIDTH", "NOTE", "PROFILE_FIELDS", "Profile", "Runner", "profile_relation", "profile_text",
           "summarize_sql"]
