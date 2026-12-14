"""The ``ldp search`` command: find the tables that mean what you ask for.

::

    ldp search [--config DIR_OR_FILE ...] [--catalog SPEC.json ...] [--allow TABLES] [--layer LAYER]
               [--limit N] [--json] WORDS [WORDS ...]

:func:`add_cli` registers the command on the ``ldp`` parser. It reads table metadata only, so it needs no extra, no
network and no model, and it never opens a DuckDB.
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

COMMAND = "search"
COLUMNS_WIDTH = 40
DESCRIPTION_WIDTH = 50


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
                    "words that carry no meaning, such as the and for, are left out.",
        epilog="Exit status is 0 on success, also when no table matches, and 1 on an error. Example: ldp search "
               "--config ldp_demo/restaurant/config monthly customer churn")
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
    parser.add_argument("--limit", type=_positive, default=DEFAULT_LIMIT,
                        help=f"print at most this many tables (default {DEFAULT_LIMIT})")
    parser.add_argument("--json", action="store_true",
                        help="print the result as JSON on stdout, the same as the search_catalog tool of ldp mcp "
                             "gives, with the tables that could not be read under unavailable")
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


def run_command(args: argparse.Namespace) -> int:
    """Discover the tables of ``args``, search them for the words and print the best.

    Returns:
        0, also when no table matches.

    Raises:
        ConfigError: If neither ``--config`` nor ``--catalog`` was given, no table was found, or the words have nothing
            to search for.
    """
    from local_data_platform.mcp_server.discovery import discover_tables

    if not args.config and not args.catalog:
        raise ConfigError("ldp search needs at least one --config or --catalog")
    discovery = discover_tables(args.config, args.catalog, allow=args.allow, layer=args.layer)
    try:
        if not discovery.tables:
            reasons = "; ".join(f"{item['table']}: {item['reason']}" for item in discovery.unavailable) or "none found"
            raise ConfigError(f"no tables to search ({reasons})")
        result = search_tables(discovery.tables, " ".join(args.query), args.limit)
        if args.json:
            print(json.dumps({**result.as_dict(), "unavailable": discovery.unavailable}, indent=2))
        else:
            print(render(result))
        for item in discovery.unavailable:
            print(f"ldp search: note: {item['table']} is not searched: {item['reason']}", file=sys.stderr)
    finally:
        discovery.close()
    return 0


__all__ = ["COMMAND", "add_cli", "render", "run_command"]
