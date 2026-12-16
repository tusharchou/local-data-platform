"""Rank the rows of a table with the ``fts`` extension of DuckDB, when it is installed.

DuckDB's full-text search builds an inverted index of the words of some columns and scores a query with BM25, in C++.
:class:`FtsIndex` loads the rows into a DuckDB database in memory, indexes them and answers queries from the index, so
it is what :mod:`local_data_platform.search.records` uses when the extension is there and ``engine`` is ``auto`` or
``fts``.

**It never downloads anything.** Every connection is opened with ``autoinstall_known_extensions`` and
``autoload_known_extensions`` off, and the code only ever runs ``LOAD fts``, which reads the extension from the folder
that DuckDB keeps its extensions in and fails when it is not there, or when what is there cannot be loaded, such as a
file that was only partly copied. ``INSTALL fts`` is run by a person, once, with a network (see
:data:`INSTALL_HINT`). This engine was checked with DuckDB 2.0.1. DuckDB 1.1.0 keeps ``fts`` inside its Python package,
where ``LOAD`` does not look, so there the extension is never found, ``engine="fts"`` raises
:class:`~local_data_platform.exceptions.EngineNotFound` and ``engine="auto"`` uses the standard library.

The words are made the way the standard-library engine makes them, as far as the options of DuckDB allow. A word is a
run of letters and digits of any script, in lower case and without accents. The words that say nothing are the ones of
:data:`~local_data_platform.search.text.STOP_WORDS` and the letters and digits of ASCII that stand alone, and not the
570 words that DuckDB drops by default, which include ``new``, ``best`` and ``near``. From ASCII text, and from a Latin
letter with an accent, such as an e with an acute accent or an n with a tilde, both engines make the same words. Other
text beyond ASCII can give different ones. The standard-library engine reads it through NFKD and ``casefold``, which
turn the German sharp s into ``ss``, the sigma that ends a Greek word into the one of its middle, a superscript two into
a plain ``2`` and a full-width letter into its ASCII one, and it drops every word of one character. DuckDB lowers the
case, takes the accents off and drops only the words of one character that are ASCII. It also takes off the marks that a
script such as Devanagari writes its vowels with, and the standard-library engine cuts a word at each of them, so there
it has few words or none.

The score is BM25F, with the length of each column counted by itself and every column worth the same, and the
standard-library engine computes the same formula (:class:`~local_data_platform.search.bm25.FieldIndex`). So when both
engines count the same words in a row, they give it the same score, to the precision of a float, and the same rank. What
can differ is the words, in the ways that are said above. The ending of a word is cut here by the Porter stemmer of
DuckDB, which puts ``tradition`` and ``traditional`` together, and by a lighter set of rules there, which keeps them
apart. So a query can find a row with this engine that it does not find with the other, and the other way round.
"""

from __future__ import annotations

import string
import threading
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from local_data_platform.exceptions import EngineNotFound

from .bm25 import TIE
from .text import STOP_WORDS

if TYPE_CHECKING:
    import pyarrow as pa

ENGINE = "fts"
SETTINGS = {"autoinstall_known_extensions": False, "autoload_known_extensions": False}
"""The settings of every connection, so that no extension is fetched, whatever a query asks for."""
IGNORE = r"[^\p{L}\p{N}]+"
"""What separates two words: any run of characters that are not letters or digits. It is a regular expression that is
put in a SQL string, where a backslash is just a backslash."""
INSTALL_HINT = "python -c \"import duckdb; duckdb.sql('INSTALL fts')\""
"""The command that installs the extension, once, for the DuckDB of the current Python. It needs a network."""
REINSTALL_HINT = "python -c \"import duckdb; duckdb.sql('FORCE INSTALL fts')\""
"""The command that installs it again over a file that cannot be loaded, which ``INSTALL`` leaves as it is."""
DUCKDB_HINT = 'pip install "local-data-platform[duckdb]"'
STOP = sorted(STOP_WORDS | set(string.ascii_lowercase + string.digits))
"""The stop words of the standard-library engine and the words of one character that it drops."""


class FtsIndex:
    """An index of the text of some columns, in a DuckDB database in memory.

    Args:
        texts: One array of text for each column to search, at least one, all of the same length. A row is its
            position in these arrays, from 0.

    Raises:
        EngineNotFound: If ``duckdb`` is not installed, or the ``fts`` extension is not, or it is but cannot be loaded,
            in which case the message says how to install it. Nothing is downloaded.
    """

    engine = ENGINE

    def __init__(self, texts: Sequence[pa.Array | pa.ChunkedArray]):
        try:
            import duckdb
        except ImportError as error:
            raise EngineNotFound(f"the fts engine needs the duckdb package. {DUCKDB_HINT}") from error
        connection = duckdb.connect(":memory:", config=SETTINGS)
        try:
            try:
                connection.execute("LOAD fts")
            except duckdb.Error as error:
                said = str(error).splitlines()[0]
                # DuckDB 1 and 2 word a missing file alike, and a file that is not an extension each in its own way
                # and with another class of error, so the end of the message is what tells the two apart. The path in
                # it may hold any word, so the end is the only part that can be read.
                if said.endswith(" not found."):
                    raise EngineNotFound(
                        f"the DuckDB fts extension is not installed ({said}), and ldp never downloads one. Install "
                        f"it once, with a network, by running {INSTALL_HINT}, or search with engine='stdlib'"
                    ) from error
                raise EngineNotFound(
                    f"the DuckDB fts extension is installed and cannot be loaded ({said}), and ldp never downloads "
                    f"one. Install it again, once, with a network, by running {REINSTALL_HINT}, or search with "
                    f"engine='stdlib'") from error
            self._index(connection, texts)
        except BaseException:
            connection.close()
            raise
        self._connection = connection
        self._rows = len(texts[0])
        self._lock = threading.Lock()

    @staticmethod
    def _index(connection: Any, texts: Sequence[pa.Array | pa.ChunkedArray]) -> None:
        import pyarrow as pa  # not at the top, so that importing the search package loads no pyarrow

        names = [f"t{number}" for number in range(len(texts))]
        source = pa.table([pa.array(range(len(texts[0])), pa.int64()), *texts], names=["ldp_row", *names])
        connection.register("ldp_source", source)
        connection.execute("CREATE TABLE ldp_docs AS SELECT * FROM ldp_source")
        connection.unregister("ldp_source")
        connection.execute("CREATE TABLE ldp_stop (sw VARCHAR)")
        connection.executemany("INSERT INTO ldp_stop VALUES (?)", [(word,) for word in STOP])
        columns = ", ".join(f"'{name}'" for name in names)
        connection.execute(
            f"PRAGMA create_fts_index('ldp_docs', 'ldp_row', {columns}, stemmer='porter', stopwords='ldp_stop', "
            f"ignore='{IGNORE}', strip_accents=1, lower=1, overwrite=1)")

    def __len__(self) -> int:
        return self._rows

    def rank(self, query: str, limit: int) -> tuple[list[tuple[int, float]], int]:
        """Score every row for a query, and return the best.

        Args:
            query: The words to look for, as a person wrote them. DuckDB cuts them into words and stems them.
            limit: How many rows to return at most.

        Returns:
            The ``(row, score)`` pairs of the best rows, best first and by row when two have the same score to
            :data:`~local_data_platform.search.bm25.TIE` decimals, and how many rows have at least one of the words.
        """
        with self._lock:
            found = self._connection.execute(
                "SELECT ldp_row, score, count(*) OVER () FROM ("
                "SELECT ldp_row, fts_main_ldp_docs.match_bm25(ldp_row, ?) AS score FROM ldp_docs) "
                f"WHERE score IS NOT NULL ORDER BY round(score, {TIE}) DESC, ldp_row LIMIT ?",
                [query, min(limit, self._rows)]).fetchall()
        return [(int(row), float(score)) for row, score, _ in found], (int(found[0][2]) if found else 0)


__all__ = ["DUCKDB_HINT", "ENGINE", "FtsIndex", "IGNORE", "INSTALL_HINT", "REINSTALL_HINT", "SETTINGS", "STOP"]
