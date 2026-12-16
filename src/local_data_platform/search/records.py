"""Find the rows of a table that match some words, with no model and no network.

::

    from local_data_platform.search import search

    result = search("quiet vegetarian place for a family dinner", table="restaurants",
                    config="ldp_demo/restaurant/config")
    result.get().row["name"]        # the best row, as a dict of its columns
    result.rank_of("R04")           # where a row is among the rows returned, or None

A small business that has listings, such as restaurants, vendors or profiles, can add search to its product with this,
without running a search server. The table is read at its current snapshot, its text columns are ranked for the words
with BM25, and the best rows come back with their rank and score. Only the words are compared, so ``calm`` does not
find a row that says ``quiet``.

There are two engines, and both are BM25.

* ``stdlib`` is BM25F in the standard library (:class:`~local_data_platform.search.bm25.FieldIndex`), which scores
  as the extension does. It needs nothing but the standard library.
* ``fts`` is the full-text search of DuckDB (:mod:`local_data_platform.search.fts`), which needs the ``duckdb`` extra
  and the ``fts`` extension of DuckDB. On 100,000 rows of text, in one run on one laptop, it built its index in 1.4
  seconds where ``stdlib`` took 2.3 and answered a search in 12 milliseconds where ``stdlib`` took 6, so neither is
  much faster than the other, and the extension is not a reason to give up the standard library.

``engine="auto"``, the default, uses ``fts`` when the extension is installed and ``stdlib`` when it is not, and the
result says which one ran. **It never downloads the extension.** The two engines give a row the same score when they
count the same words, but they can count different ones. They cut the ends of words by different rules, DuckDB's Porter
stemmer for one and a lighter one of ours for the other. And a text beyond ASCII is read differently, because the
standard library folds it with NFKD and ``casefold`` and drops every word of one character, where the extension lowers
the case, takes the accents off and drops only the words of one character that are ASCII. So a text can give them
different words, and then different ranks. Pass ``engine="stdlib"`` to get the same ranking on every machine.

The 8 indexes that were used last are kept in memory, one for each table with the id column, the columns and the engine
that were searched, and each is tied to the snapshot of the table that it was built from. When the table gets a new
snapshot, because rows were added or changed, the next search builds the index again, and a search of a table that did
not change reuses it, see :attr:`SearchResult.cached`. Nothing is written anywhere.
"""

from __future__ import annotations

import os
import threading
from collections import OrderedDict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from local_data_platform.contracts import Docs, read_contract
from local_data_platform.exceptions import ConfigError, EngineNotFound, TableNotFound

from .bm25 import FieldIndex
from .fts import FtsIndex
from .text import query_terms

if TYPE_CHECKING:
    import pyarrow as pa

    from local_data_platform.mcp_server.discovery import Discovery, ExposedTable

DEFAULT_ROW_LIMIT = 10
"""How many rows a search returns when it is not asked for another number."""
MAX_ROWS = 100_000
"""The most rows that a table may have to be searched, unless ``max_rows`` says more. The index is built in memory, and
for 100,000 rows of three text columns that takes a few seconds and a few hundred megabytes."""
CACHE_SIZE = 8
"""How many indexes are kept, one for each table with the id column, the columns and the engine that were searched. An
index is built again when the snapshot of its table changes."""
ENGINES = ("auto", "fts", "stdlib")
STDLIB = "stdlib"
_LISTED = 10  # the tables that a message names when it did not find the one that it was asked for


@dataclass(frozen=True)
class RecordHit:
    """A row that matched a query.

    Attributes:
        rank: Its place among the rows that matched, from 1.
        score: Its BM25 score, which is above zero. It orders the rows of one search and means nothing across searches
            or engines.
        id: The value of the id column of the row.
        row: Every column of the row, by name.
    """

    rank: int
    score: float
    id: Any
    row: dict[str, Any]

    def as_dict(self) -> dict[str, Any]:
        """The hit as JSON-ready data, with the values of the row made safe the way ``ldp mcp`` makes them."""
        from local_data_platform.mcp_server.tools import jsonable

        return {"rank": self.rank, "score": self.score, "id": jsonable(self.id), "row": jsonable(self.row)}


@dataclass(frozen=True)
class SearchResult:
    """What a search of a table found.

    Attributes:
        query: The words that were asked for.
        table: The identifier of the table, such as ``raw.restaurants``.
        columns: The text columns that were searched.
        id_column: The column that names a row, which ``rank_of`` takes a value of.
        engine: The engine that ranked the rows, ``fts`` or ``stdlib``.
        snapshot_id: The snapshot of the table that was searched, or ``None`` when the table has none yet.
        searched: How many rows the table had.
        matches: How many rows have at least one of the words, which can be more than ``rows`` holds.
        rows: The best rows, best first, at most as many as ``limit`` asked for.
        cached: Whether the index of the snapshot was already built by an earlier search, and not built for this one.
    """

    query: str
    table: str
    columns: tuple[str, ...]
    id_column: str
    engine: str
    snapshot_id: int | None
    searched: int
    matches: int
    rows: tuple[RecordHit, ...]
    cached: bool = False

    def get(self, rank: int = 1) -> RecordHit:
        """The row at a rank, which is the best row when no rank is given.

        Raises:
            IndexError: If no row has that rank, which is so for every rank when nothing matched.
        """
        if isinstance(rank, bool) or not isinstance(rank, int) or not 1 <= rank <= len(self.rows):
            held = "no rows" if not self.rows else f"{len(self.rows)} row{'' if len(self.rows) == 1 else 's'}"
            raise IndexError(f"no row has the rank {rank!r}, the search returned {held}")
        return self.rows[rank - 1]

    def rank_of(self, row_id: Any) -> int | None:
        """The rank of the row that has this id, or ``None`` when it is not among the rows returned.

        The row can be missing because it matched no word, or because it ranks below ``limit``, which ``matches``
        and a search with a larger ``limit`` tell apart. When more than one row has the id, it is the best rank.
        """
        for hit in self.rows:
            if hit.id == row_id:
                return hit.rank
        return None

    def as_dict(self) -> dict[str, Any]:
        """The result as JSON-ready data, which is what ``ldp search --table --json`` prints."""
        return {"query": self.query, "table": self.table, "columns": list(self.columns), "id_column": self.id_column,
                "engine": self.engine, "snapshot_id": self.snapshot_id, "searched": self.searched,
                "matches": self.matches, "rows": [hit.as_dict() for hit in self.rows]}


class StdlibIndex:
    """BM25F over the rows of a table in the standard library, with a field for each column and every field worth the
    same, which is how the ``fts`` extension scores, see :class:`~local_data_platform.search.bm25.FieldIndex`.

    Args:
        texts: The text of each column to search, as lists of ``str`` or ``None``, all of the same length, at least
            one. A row is its position in these lists, from 0.
    """

    engine = STDLIB

    def __init__(self, texts: Sequence[Sequence[str | None]]):
        names = [f"t{number}" for number in range(len(texts))]
        rows = len(texts[0])
        width = len(str(rows))
        # Lower-casing first leaves no hump of camelCase to cut, so ``YouTube`` is one word, as the other engine has it.
        documents = {f"{row:0{width}d}": {name: (column[row] or "").casefold() for name, column in zip(names, texts)}
                     for row in range(rows)}
        self._rows = rows
        self._index = FieldIndex(documents, names)

    def __len__(self) -> int:
        return self._rows

    def rank(self, query: str, limit: int) -> tuple[list[tuple[int, float]], int]:
        """Score every row for a query, and return the best.

        Returns:
            The ``(row, score)`` pairs of the best rows, best first and by row when two have the same score, and how
            many rows have at least one of the words.
        """
        found = self._index.search(query_terms(query.casefold()))
        return [(int(key), score) for key, score in found[:limit]], len(found)


@dataclass
class _Built:
    index: StdlibIndex | FtsIndex
    rows: pa.Table


_CACHE: OrderedDict[tuple, tuple[int | None, _Built]] = OrderedDict()
_LOCK = threading.Lock()


def clear_cache() -> None:
    """Forget the indexes that were kept, which frees their memory. The next search of a table builds its index."""
    with _LOCK:
        _CACHE.clear()


def _cached(key: tuple, snapshot_id: int | None) -> _Built | None:
    with _LOCK:
        entry = _CACHE.get(key)
        if entry is None or entry[0] != snapshot_id:
            return None
        _CACHE.move_to_end(key)
        return entry[1]


def _keep(key: tuple, snapshot_id: int | None, built: _Built) -> None:
    with _LOCK:
        # The older snapshot of the same table is let go here, and never closed under a search that still uses it.
        _CACHE[key] = (snapshot_id, built)
        _CACHE.move_to_end(key)
        while len(_CACHE) > CACHE_SIZE:
            _CACHE.popitem(last=False)


def _positive(name: str, value: Any) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{name} must be a whole number of at least 1, got {value!r}")


def _is_key(name: str) -> bool:
    lowered = name.lower()
    return lowered == "id" or lowered.endswith("_id")


def _resolve_columns(iceberg: Any, identifier: str, text_columns: Sequence[str] | None,
                     id_column: str | None) -> tuple[str, tuple[str, ...]]:
    """The id column and the text columns of a table, from what was asked for and what the table says."""
    from pyiceberg.types import StringType

    fields = {field.name: field for field in iceberg.schema().fields}
    if not fields:
        raise ConfigError(f"{identifier} has no columns to search")
    names = ", ".join(fields)

    def known(name: str, what: str) -> Any:
        if name not in fields:
            raise ConfigError(f"{identifier} has no column {name!r} to use as {what}. Its columns are {names}")
        return fields[name]

    if id_column is not None:
        key = known(id_column, "the id column")
        if not key.field_type.is_primitive:
            raise ConfigError(f"the column {id_column!r} of {identifier} is {key.field_type}, which cannot name a row. "
                              f"Use a column of one value, such as a string or a number, as id_column")
    else:
        primary = (read_contract(iceberg) or Docs()).primary_key
        id_column = primary[0] if len(primary) == 1 and primary[0] in fields else next(iter(fields))
    if text_columns is None:
        found = tuple(name for name, field in fields.items()
                      if isinstance(field.field_type, StringType) and not _is_key(name))
        if not found:
            raise ConfigError(f"{identifier} has no text column to search, apart from the columns that hold ids. Its "
                              f"columns are {', '.join(f'{n} ({f.field_type})' for n, f in fields.items())}. Name the "
                              f"columns to search with text_columns")
        return id_column, found
    if isinstance(text_columns, str) or not text_columns:
        raise ConfigError("text_columns must be a list of the names of columns, such as ['name', 'description']")
    for name in text_columns:
        field = known(name, "a text column")
        if not isinstance(field.field_type, StringType):
            raise ConfigError(f"the column {name!r} of {identifier} is {field.field_type}, and only text columns can "
                              f"be searched. The text columns are "
                              f"{', '.join(n for n, f in fields.items() if isinstance(f.field_type, StringType))}")
    return id_column, tuple(dict.fromkeys(text_columns))


def _read(iceberg: Any, snapshot_id: int | None, identifier: str, max_rows: int) -> pa.Table:
    """The rows of a snapshot, read in batches so that a table over the limit is refused before it is all in memory.

    A column that the table got after the snapshot was written is in the table that comes back, with no value in any
    row, because a scan of a snapshot has the columns that the snapshot had and the search is asked for the ones that
    the table has now.
    """
    import pyarrow as pa

    reader = (iceberg.scan(snapshot_id=snapshot_id) if snapshot_id is not None else iceberg.scan()
              ).to_arrow_batch_reader()
    batches, count = [], 0
    for batch in reader:
        count += batch.num_rows
        if count > max_rows:
            raise ConfigError(f"{identifier} has more than {max_rows} rows. The index of a search is built in memory, "
                              f"so it stops here. Search a smaller table, or raise max_rows if the memory is there")
        batches.append(batch)
    rows = pa.Table.from_batches(batches, schema=reader.schema)
    added = [field.name for field in iceberg.schema().fields if field.name not in rows.schema.names]
    if added:
        from pyiceberg.io.pyarrow import schema_to_pyarrow

        for field in schema_to_pyarrow(iceberg.schema().select(*added)):
            rows = rows.append_column(field.name, pa.nulls(rows.num_rows, field.type))
    return rows


def _build(engine: str, rows: pa.Table, columns: Sequence[str]) -> StdlibIndex | FtsIndex:
    if engine == STDLIB:
        return StdlibIndex([rows.column(name).to_pylist() for name in columns])
    try:
        return FtsIndex([rows.column(name) for name in columns])
    except EngineNotFound:
        if engine == "fts":
            raise
        return StdlibIndex([rows.column(name).to_pylist() for name in columns])  # auto: the extension is not there


def search_records(table: ExposedTable, query: str, *, text_columns: Sequence[str] | None = None,
                   id_column: str | None = None, limit: int = DEFAULT_ROW_LIMIT, engine: str = "auto",
                   max_rows: int = MAX_ROWS) -> SearchResult:
    """Rank the rows of a table for a query. :func:`search` finds the table first, and then does this.

    Args:
        table: A table that discovery found, such as one of ``Discovery.tables``.
        query: Some words, such as ``quiet vegetarian place for a family dinner``, or a whole question. The words that
            carry no meaning, such as ``for``, are left out.
        text_columns: The columns to search. By default every text column except the ones that hold ids, which are
            the ones named ``id`` or ending in ``_id``.
        id_column: The column that names a row. By default the one column of the primary key that the table declares,
            and otherwise the first column of the table.
        limit: How many rows to return at most, at least 1.
        engine: ``fts``, ``stdlib`` or ``auto``, which takes ``fts`` when the extension is installed.
        max_rows: The most rows that the table may have, so that a table too large for memory is refused.

    Returns:
        The best rows, and how many rows matched. A table with no row, or with no snapshot yet, gives no rows.

    Raises:
        ConfigError: If the query has no word to search for, a column is not there or is not text, the table has no
            text column, or the table has more than ``max_rows`` rows.
        EngineNotFound: If ``engine`` is ``fts`` and the extension, or ``duckdb``, is not installed.
        ValueError: If ``limit`` or ``max_rows`` is not a whole number of at least 1, or ``engine`` is not one of
            :data:`ENGINES`.
    """
    _positive("limit", limit)
    _positive("max_rows", max_rows)
    if engine not in ENGINES:
        raise ValueError(f"engine must be one of {', '.join(ENGINES)}, got {engine!r}")
    if not query_terms(query.casefold()):
        raise ConfigError("the query has no word to search for. Give some words that a row would use, such as "
                          "'quiet vegetarian place for a family dinner'")
    iceberg = table.load()
    snapshot = iceberg.current_snapshot()
    snapshot_id = snapshot.snapshot_id if snapshot is not None else None
    id_column, columns = _resolve_columns(iceberg, table.identifier, text_columns, id_column)
    key = (iceberg.location(), id_column, columns, engine)
    built = _cached(key, snapshot_id)
    cached = built is not None
    if built is None:
        rows = _read(iceberg, snapshot_id, table.identifier, max_rows)
        built = _Built(_build(engine, rows, columns), rows)
        _keep(key, snapshot_id, built)
    elif built.rows.num_rows > max_rows:
        raise ConfigError(f"{table.identifier} has {built.rows.num_rows} rows, which is more than max_rows, "
                          f"{max_rows}. Raise max_rows if the memory is there")
    ranked, matches = built.index.rank(query, limit)
    import pyarrow as pa

    taken = built.rows.take(pa.array([row for row, _ in ranked], pa.int64())).to_pylist() if ranked else []
    hits = tuple(RecordHit(rank, score, row[id_column], row)
                 for rank, ((_, score), row) in enumerate(zip(ranked, taken), start=1))
    return SearchResult(query=query, table=table.identifier, columns=columns, id_column=id_column,
                        engine=built.index.engine, snapshot_id=snapshot_id, searched=built.rows.num_rows,
                        matches=matches, rows=hits, cached=cached)


def _paths(value: str | os.PathLike | Iterable[str | os.PathLike] | None) -> list[str | os.PathLike]:
    if value is None:
        return []
    if isinstance(value, (str, os.PathLike)):
        return [value]
    return list(value)


def find_table(discovery: Discovery, name: str) -> ExposedTable:
    """The table of a discovery that a name or an identifier means, as :func:`search` finds it.

    Raises:
        ConfigError: If the name belongs to more than one table.
        TableNotFound: If no table has it, or it was found but cannot be read.
    """
    tables = discovery.tables
    found = [table for table in tables if name in (table.identifier, table.name)]
    if len(found) == 1:
        return found[0]
    if found:
        raise ConfigError(f"{name!r} is the name of {len(found)} tables, {', '.join(item.identifier for item in found)}"
                          f". Give the whole identifier, such as {found[0].identifier}")
    for item in discovery.unavailable:
        if name in (item["table"], item["table"].rsplit(".", 1)[-1]):
            raise TableNotFound(f"{item['table']} cannot be searched: {item['reason']}")
    if not tables:
        raise TableNotFound(f"no table {name!r} was found, because no table was found at all in the configs and "
                            f"catalogs that were given")
    listed = ", ".join(item.identifier for item in tables[:_LISTED])
    more = f" and {len(tables) - _LISTED} more" if len(tables) > _LISTED else ""
    raise TableNotFound(f"no table {name!r} was found. The tables are {listed}{more}")


def search(query: str, *, table: str, config: str | os.PathLike | Iterable[str | os.PathLike] | None = None,
           catalog: str | os.PathLike | Iterable[str | os.PathLike] | None = None,
           text_columns: Sequence[str] | None = None, id_column: str | None = None, limit: int = DEFAULT_ROW_LIMIT,
           engine: str = "auto", allow: str | Iterable[str] | None = None, layer: str | None = None,
           max_rows: int = MAX_ROWS) -> SearchResult:
    """Find the rows of a table that match some words.

    ``search("quiet vegetarian place for a family dinner", table="restaurants", config="ldp_demo/restaurant/config")``
    returns the restaurants that say the most of those words, best first.

    Args:
        query: Some words, or a whole question. The words that carry no meaning, such as ``for``, are left out.
        table: The table, by its name such as ``restaurants`` or its identifier such as ``raw.restaurants``. A name
            that two tables have has to be given as the identifier.
        config: A dataset config, or a folder of ``*.json`` configs, or a list of them, whose Iceberg sources and
            targets are the tables that can be searched, as ``ldp search --config`` has it.
        catalog: A catalog spec file, or a list of them, whose tables can be searched, as ``--catalog`` has it.
        text_columns: The columns to search. By default every text column except the ones that hold ids, which are
            the ones named ``id`` or ending in ``_id``.
        id_column: The column that names a row. By default the one column of the primary key that the table declares,
            and otherwise the first column of the table.
        limit: How many rows to return at most, at least 1.
        engine: ``auto``, which takes ``fts`` when the extension is installed and never downloads it, ``fts`` or
            ``stdlib``. See the module documentation.
        allow: A table allowlist, such as ``_ldp.*`` to reach the system tables, as ``ldp search --allow`` has it.
        layer: ``bronze``, ``silver`` or ``gold``, to look for the table among the tables of that layer only.
        max_rows: The most rows that the table may have, so that a table too large for memory is refused.

    Returns:
        A :class:`SearchResult` with the best rows, ``get(rank)`` for the row at a rank, and ``rank_of(row_id)`` for
        the rank of a row.

    Raises:
        ConfigError: If neither ``config`` nor ``catalog`` is given, the table name is ambiguous, or the query, a
            column or the size of the table is not right, see :func:`search_records`.
        TableNotFound: If no table has that name, or the table cannot be read.
        EngineNotFound: If ``engine`` is ``fts`` and the extension is not installed.
        ValueError: If ``limit`` or ``max_rows`` is not a whole number of at least 1, or ``engine`` is not one of
            :data:`ENGINES`.
    """
    from local_data_platform.mcp_server.discovery import discover_tables

    configs, catalogs = _paths(config), _paths(catalog)
    if not configs and not catalogs:
        raise ConfigError("search needs at least one config or catalog to find the table in")
    discovery = discover_tables(configs, catalogs, allow=allow, layer=layer)
    try:
        return search_records(find_table(discovery, table), query, text_columns=text_columns, id_column=id_column,
                              limit=limit, engine=engine, max_rows=max_rows)
    finally:
        discovery.close()


__all__ = ["CACHE_SIZE", "DEFAULT_ROW_LIMIT", "ENGINES", "MAX_ROWS", "RecordHit", "SearchResult", "StdlibIndex",
           "clear_cache", "find_table", "search", "search_records"]
