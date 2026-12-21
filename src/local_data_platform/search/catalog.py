"""Find the tables that mean what you ask for, with no model and no network.

A table is searched by what it says about itself. That is its name and its namespace, the ``comment``, the
``ldp.owner``, the ``ldp.layer`` and the ``ldp.grain`` that ``ldp run`` and ``ldp gold sync`` write into the Iceberg
table (see :mod:`local_data_platform.contracts`), and the name and the description of each of its columns. Every client
reads the same words, whoever built the table, and a table that says nothing about itself is still found by its name and
its columns. Only table metadata is read. No row is read, no query is run and nothing is sent anywhere.

The words are ranked with BM25 (:mod:`local_data_platform.search.bm25`), and a word counts for as much as the weight of
the field that it is in, see :data:`FIELDS`. The layer comes first. A gold table that matches at all is listed before a
silver table, a silver table before a bronze one, and a table with no layer last, which is the order of
:func:`~local_data_platform.contracts.layer_rank`, and the score orders the tables of one layer. So a gold table that
matches by one word is listed before a bronze table that matches by many, and ``score`` and ``matched`` say why each
one came up.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from local_data_platform.contracts import Docs, layer_rank, read_contract, resolve_layer
from local_data_platform.exceptions import ConfigError

from .bm25 import Index
from .text import query_terms, tokens

if TYPE_CHECKING:
    from local_data_platform.mcp_server.discovery import ExposedTable

FIELDS = {"table": 4, "description": 2, "columns": 2, "grain": 1, "owner": 1, "layer": 1, "column_docs": 1}
"""The fields of a table that are searched, and how many words one word of each is worth. The weights are a choice.
The name of a table counts the most, because it is what a person called the table, and a column name counts as much as
the description, because a question names the things that it wants. Why a table matched is in ``matched``."""
DEFAULT_LIMIT = 5
"""How many tables a search returns when it is not asked for another number."""
MAX_LIMIT = 50
"""The most tables that the ``search_catalog`` tool returns."""
MAX_COLUMNS = 10
"""The most columns that a hit lists."""
_SHOWN = ("table", "description", "grain", "owner", "layer")  # the fields whose words a hit shows, and not the columns'


@dataclass(frozen=True)
class Column:
    """A column of a table.

    Attributes:
        name: The name of the column.
        type: Its Iceberg type, such as ``long`` or ``string``.
        description: What the column holds, or ``None`` when the table does not say.
    """

    name: str
    type: str
    description: str | None = None

    def as_dict(self) -> dict[str, Any]:
        """The column as JSON-ready data."""
        return {"name": self.name, "type": self.type, "description": self.description}


@dataclass(frozen=True)
class TableDocument:
    """What one table says about itself, which is what a search reads.

    Attributes:
        identifier: ``"<namespace>.<name>"``, the name that every tool takes.
        layer: ``bronze``, ``silver`` or ``gold``, or ``None`` when nothing says.
        description: What the table means.
        owner: Who owns it.
        grain: What one row is.
        columns: The top-level columns of the table, with the description of each.
        error: Why the table could not be read, which leaves the identifier as all that is searched.
    """

    identifier: str
    layer: str | None = None
    description: str | None = None
    owner: str | None = None
    grain: str | None = None
    columns: tuple[Column, ...] = ()
    error: str | None = None

    def fields(self) -> dict[str, str]:
        """The texts of the document that an index counts, by the names that :data:`FIELDS` has."""
        return {"table": self.identifier, "description": self.description or "", "grain": self.grain or "",
                "owner": self.owner or "", "layer": self.layer or "",
                "columns": " ".join(column.name for column in self.columns),
                "column_docs": " ".join(column.description or "" for column in self.columns)}


@dataclass(frozen=True)
class TableHit:
    """A table that matched.

    Attributes:
        rank: Its place in the result, from 1.
        table: The identifier of the table.
        score: Its BM25 score. It compares the tables of one search, and a score of one search says nothing about the
            score of another. It orders the tables of one layer, and the layer orders the rest.
        layer: The layer of the table, or ``None``.
        owner: Who owns it, or ``None``.
        grain: What one row is, or ``None``.
        description: What it means, or ``None``.
        matched: For each of ``table``, ``description``, ``grain``, ``owner`` and ``layer`` that held a word of the
            query, the words of it that matched.
        columns: The columns that held a word of the query, in the order of the table, at most :data:`MAX_COLUMNS`.
        error: Why the table could not be read, when it could not.
    """

    rank: int
    table: str
    score: float
    layer: str | None
    owner: str | None
    grain: str | None
    description: str | None
    matched: dict[str, tuple[str, ...]] = field(default_factory=dict)
    columns: tuple[Column, ...] = ()
    error: str | None = None

    def as_dict(self) -> dict[str, Any]:
        """The hit as JSON-ready data."""
        data: dict[str, Any] = {
            "rank": self.rank, "table": self.table, "score": round(self.score, 4), "layer": self.layer,
            "owner": self.owner, "grain": self.grain, "description": self.description,
            "matched": {name: list(words) for name, words in self.matched.items()},
            "columns": [column.as_dict() for column in self.columns]}
        if self.error:
            data["error"] = self.error
        return data


@dataclass(frozen=True)
class CatalogSearch:
    """The answer to a search.

    Attributes:
        query: The query, as it was given.
        terms: The words of the query that were looked for, one for each word, as the query wrote the first of its
            forms. The stop words are not there.
        searched: How many tables were searched.
        matches: How many of them matched, which may be more than ``hits`` holds.
        hits: The best tables, best first, at most the limit. Best is the layer first and then the score.
    """

    query: str
    terms: tuple[str, ...]
    searched: int
    matches: int
    hits: tuple[TableHit, ...]

    def as_dict(self) -> dict[str, Any]:
        """The answer as JSON-ready data."""
        return {"query": self.query, "terms": list(self.terms), "searched": self.searched, "matches": self.matches,
                "results": [hit.as_dict() for hit in self.hits]}


def document_of(table: ExposedTable) -> TableDocument:
    """Read what a table says about itself. A table that cannot be read gets a document of its name and the reason.

    Args:
        table: A table that discovery found.

    Returns:
        The document. It is read from the Iceberg table at this moment, so it is as fresh as the catalog.
    """
    try:
        iceberg = table.load()
        docs = read_contract(iceberg) or Docs()
        columns = tuple(Column(item.name, str(item.field_type), docs.columns.get(item.name))
                        for item in iceberg.schema().fields)
        layer = resolve_layer(table.layer, iceberg.properties, ".".join(table.namespace), table.name)
    except Exception as error:  # noqa: BLE001 - a table that cannot be read can still be found by its name
        return TableDocument(table.identifier, error=str(error))
    return TableDocument(table.identifier, layer, docs.description, docs.owner, docs.grain, columns)


def search_documents(documents: Sequence[TableDocument], query: str, limit: int = DEFAULT_LIMIT) -> CatalogSearch:
    """Rank some documents for a query.

    Args:
        documents: What the tables say about themselves.
        query: Some words, such as ``monthly customer churn``, or a whole question.
        limit: How many tables to return at most, which has to be at least 1.

    Returns:
        The tables that have at least one word of the query, best first: the gold tables, then the silver, the bronze
        and the tables with no layer, and by score within a layer.

    Raises:
        ConfigError: If the query has no word that is not a stop word, so that there is nothing to look for.
        ValueError: If ``limit`` is not a whole number of at least 1.
    """
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
        raise ValueError(f"limit must be a whole number of at least 1, got {limit!r}")
    terms = query_terms(query)
    if not terms:
        raise ConfigError("the query has no word to search for. Give some words that a table would use, such as "
                          "'monthly customer churn'")
    by_identifier = {document.identifier: document for document in documents}
    index = Index({identifier: document.fields() for identifier, document in by_identifier.items()}, FIELDS)
    found = sorted(index.search(terms), key=lambda hit: (layer_rank(by_identifier[hit.key].layer), -hit.score, hit.key))
    stems = {stem for stem, _ in terms}
    hits = []
    for rank, hit in enumerate(found[:limit], start=1):
        document = by_identifier[hit.key]
        hits.append(TableHit(
            rank=rank, table=document.identifier, score=hit.score, layer=document.layer, owner=document.owner,
            grain=document.grain, description=document.description,
            matched={name: words for name, words in hit.matched.items() if name in _SHOWN},
            columns=_matching_columns(document, stems), error=document.error))
    return CatalogSearch(query=query, terms=tuple(word for _, word in terms), searched=len(by_identifier),
                         matches=len(found), hits=tuple(hits))


def search_tables(tables: Iterable[ExposedTable], query: str, limit: int = DEFAULT_LIMIT) -> CatalogSearch:
    """Read the tables that discovery found, and rank them for a query. See :func:`search_documents`.

    Args:
        tables: The tables to search, such as ``Discovery.tables``.
        query: Some words, or a question.
        limit: How many tables to return at most.

    Returns:
        The tables that match, best first.

    Raises:
        ConfigError: If the query has no word to search for.
    """
    return search_documents([document_of(table) for table in tables], query, limit)


def _matching_columns(document: TableDocument, stems: set[str]) -> tuple[Column, ...]:
    found = [column for column in document.columns
             if stems & {stem for stem, _ in tokens(f"{column.name} {column.description or ''}")}]
    return tuple(found[:MAX_COLUMNS])


__all__ = ["Column", "CatalogSearch", "DEFAULT_LIMIT", "FIELDS", "MAX_COLUMNS", "MAX_LIMIT", "TableDocument",
           "TableHit", "document_of", "search_documents", "search_tables"]
