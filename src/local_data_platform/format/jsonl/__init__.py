"""Newline-delimited JSON (JSON Lines) files as a source, read with ``pyarrow.json``.

One file is one micro-batch of events: a JSON object on each line, and a column for each key. A line may leave out a
key, which is null in that row, so events of different kinds can share a file and a table. Blank lines are skipped.

Without ``columns`` the reader works out the type of each column from the values in the file:

| The values are | The column is |
|---|---|
| whole numbers | ``int64`` |
| numbers, some not whole | ``double`` |
| ``true`` and ``false`` | ``bool`` |
| text | ``string`` |
| text of an ISO 8601 date or time with whole seconds, such as ``2026-08-01T10:00:00Z`` | ``timestamp[s]``, in UTC |
| an object | a struct |
| a list | a list |

Two things make that unsafe for events that arrive every day. A timestamp with fractional seconds, such as
``2026-08-01T10:00:00.250Z``, is not a timestamp to the reader, and one of them turns the whole column into ``string``.
And a key that is missing from a day's file is missing from that day's table, so the table changes with the data.
``columns`` fixes both: a declared column is always in the table, null when no line has it, and it has the declared
type in every file, which is what makes the files of different days land in one table.

A key that is null on every line, and that ``columns`` does not declare, has no type, which an Iceberg table cannot
hold, so it is left out of the table and an info message says so.
"""

import os
from collections.abc import Mapping
from typing import Any

import pyarrow as pa
from pyarrow import fs as pafs
from pyarrow import json as pajson

from local_data_platform import fs
from local_data_platform.exceptions import ConfigError
from local_data_platform.format import Format
from local_data_platform.logger import get_logger
from local_data_platform.quality.checks import parse_type

logger = get_logger(__name__)

TYPES_HELP = ("string, bool, int8 to int64, uint8 to uint64, float, double, decimal128(p, s), or a timestamp in s, "
              "ms or us, with or without a time zone, such as timestamp[ms]")
"""The types that a ``columns`` entry can have, as an error message lists them."""


def _readable(kind: pa.DataType) -> bool:
    """Whether the JSON reader can convert text or numbers to ``kind``. Others, such as ``date32``, fail on read."""
    if pa.types.is_timestamp(kind):
        return kind.unit != "ns"  # a nanosecond timestamp is read and then cannot be written to Iceberg v2
    return (pa.types.is_string(kind) or pa.types.is_large_string(kind) or pa.types.is_boolean(kind)
            or pa.types.is_integer(kind) or kind in (pa.float32(), pa.float64()) or pa.types.is_decimal128(kind))


def column_problems(columns: Any) -> list[tuple[str, str]]:
    """What is wrong with a ``columns`` declaration.

    Args:
        columns: The declaration: an object of column name to type.

    Returns:
        A pair of a path under ``columns`` (empty, or ``.name`` of a column) and a message for each problem, none when
        ``columns`` is ``None`` or fine. :func:`local_data_platform.spec.validate_spec` reports these, and
        :class:`JSONL` raises them.
    """
    if columns is None:
        return []
    if not isinstance(columns, Mapping) or not columns:
        return [("", "must be an object of column names and types, such as {\"event_ts\": \"timestamp[ms]\"}, "
                     f"got {columns!r}")]
    found = []
    for column, declared in columns.items():
        if not isinstance(column, str) or not column.strip():
            found.append(("", f"has a column name that is not a non-empty string, {column!r}"))
            continue
        try:
            kind = parse_type(declared)
        except (TypeError, ValueError) as error:
            found.append((f".{column}", str(error)))
            continue
        if not _readable(kind):
            found.append((f".{column}", f"cannot be {kind}. A column is one of {TYPES_HELP}"))
    return found


def _schema_of(name: str, columns: Any) -> pa.Schema | None:
    """The schema that ``columns`` declares, or ``None`` when there is no ``columns``."""
    found = column_problems(columns)
    if found:
        raise ConfigError(f"JSONL dataset {name!r}: "
                          + "; ".join(f"columns{where}: {message}" for where, message in found))
    if columns is None:
        return None
    return pa.schema([pa.field(column, parse_type(declared)) for column, declared in columns.items()])


class JSONL(Format):
    """A newline-delimited JSON file on the local filesystem or an object store, read-only.

    Args:
        name: Dataset name.
        path: File path or URI. Absolute paths are kept; relative paths resolve against ``base_dir`` (or the cwd).
            ``file://``, ``s3://`` and ``gs://`` URIs are accepted; see :mod:`local_data_platform.fs`.
        base_dir: Folder that relative paths resolve against, usually the config file's folder.
        columns: The type of some or all of the columns, as an object of column name to a type such as ``"string"``,
            ``"int64"`` or ``"timestamp[ms]"``. The types a column can have are in :data:`TYPES_HELP`. A declared
            column comes first, in the order given, and is null where a line leaves it out. A key that is not
            declared is read with the type that the reader works out. Every value has to fit its declared type.
        **options: Extra options kept on ``self.options``.

    Attributes:
        path: The resolved location: an absolute ``Path`` for local files, the URI string for object stores.
        columns: The declared columns as a ``pyarrow.Schema``, or ``None``.

    Raises:
        ConfigError: If there is no path, or ``columns`` is not an object of names and readable types.
    """

    def __init__(self, name: str, path: str | os.PathLike, base_dir: str | os.PathLike | None = None, *,
                 columns: Mapping[str, Any] | None = None, **options):
        if not path:
            raise ConfigError(f"JSONL dataset {name!r} needs a path")
        super().__init__(name, path=None, base_dir=base_dir, **options)
        self._set_location(path, base_dir)
        self.columns = _schema_of(name, columns)

    def get(self) -> pa.Table:
        """Read the whole file. A ``.gz``, ``.bz2`` or ``.zst`` suffix is decompressed.

        An empty file, and a file of blank lines, is a table with no rows, and with the declared columns when there
        are any, so that a check such as ``row_count`` can name the problem.

        Returns:
            The lines as a ``pyarrow.Table``, one row for each line.

        Raises:
            FileNotFoundError: If no file exists at the resolved path.
            ValueError: If a line is not a JSON object, or the values of a column do not have one type, or one does
                not fit the declared type. The message names the file and says which row.
        """
        filesystem, path = fs.filesystem_for(self.path)
        if filesystem.get_file_info(path).type != pafs.FileType.File:
            raise FileNotFoundError(f"JSONL file not found: {self.path}")
        options = pajson.ParseOptions(explicit_schema=self.columns, unexpected_field_behavior="infer")
        try:
            with filesystem.open_input_stream(path) as stream:
                table = pajson.read_json(stream, parse_options=options)
        except pa.ArrowInvalid as error:
            if "Empty JSON file" not in str(error):
                raise ValueError(f"JSONL file {self.path} cannot be read: {error}") from error
            table = self.columns.empty_table() if self.columns is not None else pa.table({})
        table = self._without_untyped(table)
        logger.info("Read %d rows and %d columns from JSONL %s", table.num_rows, table.num_columns, self.path)
        return table

    def _without_untyped(self, table: pa.Table) -> pa.Table:
        """Leave out the columns that are null on every line, which have no type to write."""
        untyped = [field.name for field in table.schema if pa.types.is_null(field.type)]
        if not untyped:
            return table
        logger.info("JSONL %s: left out %s, which are null on every line and so have no type. Declare them in "
                    "'columns' to keep them", self.path, untyped)
        return table.select([field.name for field in table.schema if field.name not in untyped])


__all__ = ["JSONL", "column_problems"]
