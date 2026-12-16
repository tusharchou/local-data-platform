"""Find tables by what they say about themselves, offline and with no model.

* :mod:`.text`: the words of a text, with the stop words dropped and each word cut to its stem.
* :mod:`.bm25`: Okapi BM25 over documents that have weighted fields, in the standard library.
* :mod:`.catalog`: what a table says about itself, ranked for a query (:func:`search_tables`).
* :mod:`.cli`: ``ldp search``.

``ldp mcp`` offers the same search to an agent as the ``search_catalog`` tool, see ``docs/agents.md``. Importing this
package loads neither pyiceberg nor DuckDB.
"""

from .bm25 import Hit, Index
from .catalog import (
    CatalogSearch,
    Column,
    TableDocument,
    TableHit,
    document_of,
    search_documents,
    search_tables,
)
from .text import STOP_WORDS, query_terms, stem, tokens, words

__all__ = [
    "CatalogSearch",
    "Column",
    "Hit",
    "Index",
    "STOP_WORDS",
    "TableDocument",
    "TableHit",
    "document_of",
    "query_terms",
    "search_documents",
    "search_tables",
    "stem",
    "tokens",
    "words",
]
