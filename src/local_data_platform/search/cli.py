"""The ``ldp search`` command: find the tables that mean what you ask for, or the rows of a table that do.

::

    ldp search [--config DIR_OR_FILE ...] [--catalog SPEC.json ...] [--allow TABLES] [--layer LAYER]
               [--limit N] [--json] WORDS [WORDS ...]
    ldp search --table NAME [--column COLUMN ...] [--id-column COLUMN] [--engine auto|fts|stdlib]
               [--config ...] [--catalog ...] [--allow ...] [--layer ...] [--limit N] [--json] WORDS [WORDS ...]

:func:`add_cli` registers the command on the ``ldp`` parser. The search of tables reads table metadata only, so it
needs no extra, no network and no model, and it never opens a DuckDB. The search of the rows of a table, which
``--table`` asks for, reads the table, needs ``pyarrow`` and ``pyiceberg``, which ``local-data-platform`` installs, and
never downloads anything, see :mod:`local_data_platform.search.records`.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from typing import Any

from local_data_platform.contracts import LAYERS
from local_data_platform.exceptions import ConfigError

from .catalog import DEFAULT_LIMIT, CatalogSearch, search_tables
from .records import DEFAULT_ROW_LIMIT, ENGINES, SearchResult, find_table, search_records

COMMAND = "search"
COLUMNS_WIDTH = 40
DESCRIPTION_WIDTH = 50
CELL_WIDTH = 40


def _positive(text: str) -> int:
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"expected a whole number, got {text!r}") from None
    if value < 1:
        raise argparse.ArgumentTypeError(f"expected a number of at least 1, got {value}")
    return value


def add_cli(subparsers: Any, parents: Sequence[argparse.ArgumentParser] = ()) -> argparse.ArgumentParser:
    """Register ``ldp search`` on the ``ldp`` sub-command parsers.

    Args:
        subparsers: The object returned by ``ArgumentParser.add_subparsers()``.
        parents: Parent parsers for shared options such as ``-v``.

    Returns:
        The ``search`` parser. Its ``handler`` default runs the search and returns the exit status.
    """
    parser = subparsers.add_parser(
        COMMAND, parents=list(parents), help="find the tables that match some words",
        description="Rank the tables of some configs or catalogs for some words and print the best ones, with the "
                    "columns that match. A table is read by its name, its description, its owner, its layer, its "
                    "grain and the name and description of each column, which is what ldp run and ldp gold sync write "
                    "into the table, so a table that is described well is found well. Only table metadata is read, and "
                    "no row, and nothing needs the network, a model or an extra. A whole question works too, and the "
                    "words that carry no meaning, such as the and for, are left out. With --table the rows of one "
                    "table are searched instead, in its text columns, and the best rows are printed with their "
                    "score; that reads the table, never downloads anything, and finds the words that a row says, not "
                    "what they mean.",
        epilog="Exit status is 0 on success, also when nothing matches, and 1 on an error. Examples: ldp search "
               "--config ldp_demo/restaurant/config monthly customer churn, and ldp search --table restaurants "
               "--config ldp_demo/restaurant/config quiet vegetarian place for a family dinner")
    parser.add_argument("query", metavar="WORDS", nargs="+", help="what the table is about, such as 'monthly customer "
                                                                  "churn', with or without quotes")
    parser.add_argument("--config", action="append", default=[], metavar="DIR_OR_FILE",
                        help="a dataset config, or a folder of *.json configs; every Iceberg source and target is "
                             "searched (repeatable)")
    parser.add_argument("--catalog", action="append", default=[], metavar="SPEC.json",
                        help="a catalog spec file; every table in the catalog is searched (repeatable)")
    parser.add_argument("--allow", action="append", metavar="TABLES",
                        help="comma-separated table allowlist, e.g. 'demo.rides,demo.*', as ldp mcp has it (default: "
                             "every table found, except the _ldp system tables)")
    parser.add_argument("--layer", choices=LAYERS, metavar="{" + ",".join(LAYERS) + "}",
                        help="search only the tables of this layer, such as gold")
    parser.add_argument("--limit", type=_positive, default=None,
                        help=f"print at most this many tables, or rows with --table (default {DEFAULT_LIMIT} tables, "
                             f"{DEFAULT_ROW_LIMIT} rows)")
    parser.add_argument("--json", action="store_true",
                        help="print the result as JSON on stdout, the same as the search_catalog tool of ldp mcp "
                             "gives, with the tables that could not be read under unavailable; with --table, the "
                             "rows that were found, whole")
    parser.add_argument("--table", metavar="NAME",
                        help="search the rows of this table instead of the tables, by its name such as restaurants or "
                             "its identifier such as raw.restaurants")
    parser.add_argument("--column", action="append", metavar="COLUMN",
                        help="with --table, a text column to search (repeatable; default every text column except the "
                             "ones named id or ending in _id)")
    parser.add_argument("--id-column", metavar="COLUMN",
                        help="with --table, the column that names a row (default the primary key that the table "
                             "declares, else its first column)")
    parser.add_argument("--engine", choices=ENGINES, metavar="{" + ",".join(ENGINES) + "}",
                        help="with --table, how the rows are ranked: fts is DuckDB's full-text search and needs its "
                             "fts extension, stdlib needs nothing, and auto (the default) takes fts when the "
                             "extension is installed and never downloads it")
    parser.set_defaults(handler=run_command)
    return parser


def _clip(value: Any, width: int) -> str:
    text = " ".join(str(value).split())
    return text if len(text) <= width else text[:max(width - 3, 0)] + "..."


def render(result: CatalogSearch) -> str:
    """What ``ldp search`` prints for a result: how many tables matched, and a row for each of the best."""
    from local_data_platform.cli import format_table

    quoted = f'"{result.query}"'
    if not result.hits:
        searched = f"{result.searched} table{'' if result.searched == 1 else 's'}"
        return (f"No table matches {quoted}. {searched} {'was' if result.searched == 1 else 'were'} searched. Try "
                f"other words, such as the name of a column, or what the table is about.")
    shown = len(result.hits)
    more = f", and the best {shown} are shown. --limit shows more" if result.matches > shown else ""
    rows = [{"rank": hit.rank, "table": hit.table, "score": hit.score, "layer": hit.layer or "-",
             "columns that match": _clip(", ".join(column.name for column in hit.columns), COLUMNS_WIDTH) or "-",
             "description": _clip(hit.description, DESCRIPTION_WIDTH) if hit.description else "-"}
            for hit in result.hits]
    return "\n".join([f"{result.matches} of {result.searched} tables match {quoted}{more}",
                      format_table(rows, float_digits=2)])


def _label(column: str) -> str:
    """A column as the header of the table of rows, which has its own ``rank`` and ``score``."""
    return f"{column} (column)" if column in ("rank", "score") else column


def render_rows(result: SearchResult) -> str:
    """What ``ldp search --table`` prints for a result: how many rows matched, and a row for each of the best."""
    from local_data_platform.cli import format_table

    quoted = f'"{result.query}"'
    searched = f"{result.searched} row{'' if result.searched == 1 else 's'}"
    if not result.rows:
        return (f"No row of {result.table} matches {quoted}. {searched} {'was' if result.searched == 1 else 'were'} "
                f"searched, in the columns {', '.join(result.columns)}. Try other words that a row would use, or "
                f"search other columns with --column.")
    shown = len(result.rows)
    more = f", and the best {shown} are shown. --limit shows more" if result.matches > shown else ""
    shown_columns = [result.id_column, *result.columns]  # an id that is searched too is one key of the row below
    rows = [{"rank": hit.rank, "score": hit.score,
             **{_label(column): _clip(hit.row[column], CELL_WIDTH) if isinstance(hit.row[column], str)
                else hit.row[column] for column in shown_columns}}
            for hit in result.rows]
    return "\n".join([f"{result.matches} of {searched} of {result.table} match {quoted} ({result.engine}){more}",
                      format_table(rows, float_digits=2)])


def _and(names: Sequence[str]) -> str:
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"


def _run_rows(args: argparse.Namespace) -> int:
    from local_data_platform.mcp_server.discovery import discover_tables

    discovery = discover_tables(args.config, args.catalog, allow=args.allow, layer=args.layer)
    try:
        table = find_table(discovery, args.table)
        result = search_records(table, " ".join(args.query), text_columns=args.column,
                                id_column=args.id_column, limit=args.limit or DEFAULT_ROW_LIMIT,
                                engine=args.engine or "auto")
    finally:
        discovery.close()
    print(json.dumps(result.as_dict(), indent=2) if args.json else render_rows(result))
    return 0


def run_command(args: argparse.Namespace) -> int:
    """Discover the tables of ``args``, search them, or the rows of the one that ``--table`` names, for the words,
    and print the best.

    Returns:
        0, also when nothing matches.

    Raises:
        ConfigError: If neither ``--config`` nor ``--catalog`` was given, no table was found, the words have nothing
            to search for, or an option of ``--table`` was given without it.
        TableNotFound: If ``--table`` names a table that was not found, or cannot be read.
        EngineNotFound: If ``--engine fts`` was asked for and DuckDB's fts extension is not installed.
    """
    from local_data_platform.mcp_server.discovery import discover_tables

    if not args.config and not args.catalog:
        raise ConfigError("ldp search needs at least one --config or --catalog")
    if args.table is not None:
        return _run_rows(args)
    stray = [flag for flag, given in (("--column", args.column), ("--id-column", args.id_column),
                                      ("--engine", args.engine)) if given]
    if stray:
        raise ConfigError(f"{_and(stray)} {'searches' if len(stray) == 1 else 'search'} the rows of a table, so "
                          f"{'it needs' if len(stray) == 1 else 'they need'} --table")
    discovery = discover_tables(args.config, args.catalog, allow=args.allow, layer=args.layer)
    try:
        if not discovery.tables:
            reasons = "; ".join(f"{item['table']}: {item['reason']}" for item in discovery.unavailable) or "none found"
            raise ConfigError(f"no tables to search ({reasons})")
        result = search_tables(discovery.tables, " ".join(args.query), args.limit or DEFAULT_LIMIT)
        if args.json:
            print(json.dumps({**result.as_dict(), "unavailable": discovery.unavailable}, indent=2))
        else:
            print(render(result))
        for item in discovery.unavailable:
            print(f"ldp search: note: {item['table']} is not searched: {item['reason']}", file=sys.stderr)
    finally:
        discovery.close()
    return 0


__all__ = ["CELL_WIDTH", "COMMAND", "add_cli", "render", "render_rows", "run_command"]
