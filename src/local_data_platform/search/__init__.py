"""Find tables by what they say about themselves, and the rows of a table by what they say, offline and with no model.

* :mod:`.text`: the words of a text, with the stop words dropped and each word cut to its stem.
* :mod:`.bm25`: Okapi BM25 over documents that have weighted fields (:class:`Index`, for tables) and BM25F over
  documents that have fields measured one by one (:class:`FieldIndex`, for rows), in the standard library.
* :mod:`.catalog`: what a table says about itself, ranked for a query (:func:`search_tables`).
* :mod:`.records`: the rows of a table, ranked for a query (:func:`search`).
* :mod:`.fts`: the DuckDB ``fts`` extension as the engine of the search of rows, when it is installed.
* :mod:`.cli`: ``ldp search``.

``ldp mcp`` offers the search of tables to an agent as the ``search_catalog`` tool, see ``docs/agents.md``. Importing
this package loads none of pyiceberg, pyarrow and DuckDB.
"""

from .bm25 import FieldIndex, Hit, Index
from .catalog import (
    CatalogSearch,
    Column,
    TableDocument,
    TableHit,
    document_of,
    search_documents,
    search_tables,
)
from .records import RecordHit, SearchResult, clear_cache, search, search_records
from .text import STOP_WORDS, query_terms, stem, tokens, words

__all__ = [
    "CatalogSearch",
    "Column",
    "FieldIndex",
    "Hit",
    "Index",
    "RecordHit",
    "STOP_WORDS",
    "SearchResult",
    "TableDocument",
    "TableHit",
    "clear_cache",
    "document_of",
    "query_terms",
    "search",
    "search_documents",
    "search_records",
    "search_tables",
    "stem",
    "tokens",
    "words",
]
