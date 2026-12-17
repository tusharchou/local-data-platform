"""DuckDB's full-text search as the engine of the search of rows, and what happens when it is not there.

The first half needs no extension, because it hides the extension on purpose: it shows that a missing extension is a
clear error for ``engine="fts"``, a quiet fall back for ``engine="auto"``, and never a download. A local server that
records its requests stands in for the repository of extensions, and a control shows that it would have seen one.

The second half runs the real extension, so it skips on a machine that has none and fails in CI, which sets
``LDP_REQUIRE_FTS=1`` after it installs the extension. It asks the engine of DuckDB and the engine of the standard
library the same questions, and they have to answer alike, with the same scores and not only the same order.
"""

import http.server
import random
import re
import socket
import sys
import threading
from pathlib import Path

import pyarrow as pa
import pytest

duckdb = pytest.importorskip("duckdb")

from local_data_platform.exceptions import EngineNotFound  # noqa: E402
from local_data_platform.search import clear_cache, search  # noqa: E402
from local_data_platform.search import fts as fts_module  # noqa: E402
from local_data_platform.search.bm25 import FieldIndex  # noqa: E402
from local_data_platform.search.fts import DUCKDB_HINT, INSTALL_HINT, REINSTALL_HINT, FtsIndex  # noqa: E402
from local_data_platform.search.records import StdlibIndex  # noqa: E402
from local_data_platform.search.text import query_terms  # noqa: E402
from tests.search_lake import add_listings, add_table_with_no_snapshot  # noqa: E402
from tests.support import FTS_REQUIRED, fts_extension_loads, requires_fts_extension  # noqa: E402


@pytest.fixture(autouse=True)
def fresh_cache():
    clear_cache()
    yield
    clear_cache()


def strings(*columns: list) -> list[pa.Array]:
    return [pa.array(column, pa.string()) for column in columns]


# ---------------------------------------------------------------------- an extension that is not there


@pytest.fixture
def without_the_extension(tmp_path, monkeypatch):
    """DuckDB with an empty folder of extensions, whatever is installed under the home of the user."""
    monkeypatch.setattr(fts_module, "SETTINGS", {**fts_module.SETTINGS, "extension_directory": str(tmp_path / "ext")})
    return tmp_path


@pytest.fixture
def repository():
    """A local server that answers every request with 404 and keeps the paths that were asked for."""
    seen: list[str] = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 - the name http.server calls
            seen.append(self.path)
            self.send_response(404)
            self.end_headers()

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}", seen
    server.shutdown()
    server.server_close()


def test_the_connection_of_the_engine_may_neither_install_nor_load_an_extension_by_itself():
    assert fts_module.SETTINGS == {"autoinstall_known_extensions": False, "autoload_known_extensions": False}
    connection = duckdb.connect(":memory:", config=fts_module.SETTINGS)
    try:
        values = dict(connection.execute("SELECT name, value FROM duckdb_settings() WHERE name IN "
                                         "('autoinstall_known_extensions', 'autoload_known_extensions')").fetchall())
    finally:
        connection.close()
    assert values == {"autoinstall_known_extensions": "false", "autoload_known_extensions": "false"}


def test_a_missing_extension_is_an_engine_not_found_that_says_how_to_install_it_and_that_ldp_never_does(
        without_the_extension):
    with pytest.raises(EngineNotFound) as caught:
        FtsIndex(strings(["melon", "plum"]))
    message = str(caught.value)
    assert "the DuckDB fts extension is not installed" in message and "ldp never downloads one" in message
    assert "\n" not in message  # the command prints it on one line, whatever lines DuckDB wrote
    assert INSTALL_HINT in message and "engine='stdlib'" in message
    assert INSTALL_HINT == "python -c \"import duckdb; duckdb.sql('INSTALL fts')\""


@pytest.fixture(params=[b"this is not a DuckDB extension" * 50, b""], ids=["text", "empty"])
def a_file_that_is_no_extension(tmp_path, monkeypatch, request):
    """The place where DuckDB looks for the extension, with a file there that is not one, as a copy that stopped is.

    The folder is called "not found", which is what the message of DuckDB for a file that it cannot load may hold, in
    the path of the file, and what it holds, at its end, for a file that is not there.
    """
    place = tmp_path / "a place that is not found"
    monkeypatch.setattr(fts_module, "SETTINGS", {**fts_module.SETTINGS, "extension_directory": str(place)})
    connection = duckdb.connect(":memory:", config=fts_module.SETTINGS)
    try:
        with pytest.raises(duckdb.IOException) as missing:
            connection.execute("LOAD fts")
    finally:
        connection.close()
    named = re.search(r'Extension "([^"]*fts\.duckdb_extension)" not found\.', str(missing.value))
    assert named, f"the message of DuckDB for a missing extension no longer names the file it wants: {missing.value}"
    path = Path(named.group(1))
    assert str(place) in str(path)
    path.parent.mkdir(parents=True)
    path.write_bytes(request.param)
    return path


def test_an_extension_file_that_cannot_be_loaded_is_an_engine_not_found_that_says_to_install_it_again(
        a_file_that_is_no_extension):
    with pytest.raises(EngineNotFound) as caught:
        FtsIndex(strings(["melon", "plum"]))
    message = str(caught.value)
    assert "the DuckDB fts extension is installed and cannot be loaded" in message and "\n" not in message
    assert "is not installed" not in message and "ldp never downloads one" in message
    assert REINSTALL_HINT in message and "engine='stdlib'" in message
    assert REINSTALL_HINT == "python -c \"import duckdb; duckdb.sql('FORCE INSTALL fts')\""  # INSTALL keeps the file


def test_auto_falls_back_to_the_standard_library_when_the_extension_file_cannot_be_loaded_and_fts_fails(
        tmp_path, a_file_that_is_no_extension):
    add_listings(tmp_path, "raw.stalls", {"id": ["a", "b"], "label": ["melon stall", "plum cart"]})
    config = tmp_path / "configs"
    with pytest.raises(EngineNotFound, match="installed and cannot be loaded"):
        search("melon", table="stalls", config=config, engine="fts")
    fallen = search("melon", table="stalls", config=config)
    assert fallen.engine == "stdlib" and [hit.id for hit in fallen.rows] == ["a"]


def test_asking_for_fts_when_the_extension_is_missing_fails_and_auto_falls_back_to_the_standard_library(
        tmp_path, without_the_extension):
    add_listings(tmp_path, "raw.stalls", {"id": ["a", "b"], "label": ["melon stall", "plum cart"]})
    config = tmp_path / "configs"
    with pytest.raises(EngineNotFound, match="the DuckDB fts extension is not installed"):
        search("melon", table="stalls", config=config, engine="fts")
    fallen = search("melon", table="stalls", config=config)  # auto is the default
    pinned = search("melon", table="stalls", config=config, engine="stdlib")
    assert fallen.engine == pinned.engine == "stdlib"
    assert [hit.id for hit in fallen.rows] == [hit.id for hit in pinned.rows] == ["a"]
    assert fallen.rows[0].score == pinned.rows[0].score


def test_a_missing_extension_is_never_downloaded(tmp_path, without_the_extension, repository, monkeypatch):
    url, seen = repository
    settings = {**fts_module.SETTINGS, "custom_extension_repository": url}
    monkeypatch.setattr(fts_module, "SETTINGS", settings)
    add_listings(tmp_path, "raw.stalls", {"id": ["a"], "label": ["melon stall"]})
    config = tmp_path / "configs"
    with pytest.raises(EngineNotFound):
        FtsIndex(strings(["melon"]))
    with pytest.raises(EngineNotFound):
        search("melon", table="stalls", config=config, engine="fts")
    assert search("melon", table="stalls", config=config, engine="auto").engine == "stdlib"
    assert seen == []


@pytest.mark.skipif(int(duckdb.__version__.split(".")[0]) < 2, reason=(
    "the control runs on DuckDB 2, which asks the repository at once. DuckDB 1.1 has fts inside its Python package, so "
    "there is nothing to ask for, and DuckDB 1.5 in a home with no extensions never asked the local repository and "
    "waited two minutes for its timeouts"))
def test_the_trap_for_a_download_would_have_seen_one(tmp_path, repository):
    """The control of the test above: DuckDB with its own defaults asks the repository the moment an index is made."""
    url, seen = repository
    greedy = duckdb.connect(":memory:", config={"extension_directory": str(tmp_path / "ext"),
                                                "custom_extension_repository": url,
                                                "autoinstall_known_extensions": True,
                                                "autoload_known_extensions": True})
    try:
        greedy.execute("CREATE TABLE docs AS SELECT 1 AS id, 'melon' AS text")
        with pytest.raises(duckdb.Error):
            greedy.execute("PRAGMA create_fts_index('docs', 'id', 'text')")
    finally:
        greedy.close()
    assert len(seen) == 1 and "fts" in seen[0]


def test_a_missing_duckdb_is_an_engine_not_found_that_says_which_extra_to_install(monkeypatch):
    monkeypatch.setitem(sys.modules, "duckdb", None)
    with pytest.raises(EngineNotFound) as caught:
        FtsIndex(strings(["melon"]))
    assert DUCKDB_HINT in str(caught.value) and DUCKDB_HINT == 'pip install "local-data-platform[duckdb]"'


def test_auto_falls_back_when_duckdb_is_missing_and_fts_does_not(tmp_path, monkeypatch):
    add_listings(tmp_path, "raw.stalls", {"id": ["a"], "label": ["melon stall"]})
    monkeypatch.setitem(sys.modules, "duckdb", None)
    config = tmp_path / "configs"
    assert search("melon", table="stalls", config=config).engine == "stdlib"
    with pytest.raises(EngineNotFound, match=re.escape(DUCKDB_HINT)):
        search("melon", table="stalls", config=config, engine="fts")


@requires_fts_extension
def test_an_io_error_that_is_not_a_missing_extension_is_not_reported_as_one(monkeypatch):
    # An extension that loads and then an index that cannot be written is a different fault from a missing extension.
    def broken(connection, texts):
        raise duckdb.IOException("disk full")

    monkeypatch.setattr(FtsIndex, "_index", staticmethod(broken))
    with pytest.raises(duckdb.IOException, match="disk full"):
        FtsIndex(strings(["melon"]))


@requires_fts_extension
@pytest.mark.parametrize("fault", ["the index fails", "the user interrupts"])
def test_the_connection_is_closed_when_the_index_cannot_be_made(monkeypatch, fault):
    opened = []
    connect = duckdb.connect

    def spy(*args, **kwargs):
        opened.append(connect(*args, **kwargs))
        return opened[-1]

    def broken(connection, texts):
        raise {"the index fails": duckdb.IOException("disk full"), "the user interrupts": KeyboardInterrupt()}[fault]

    monkeypatch.setattr(duckdb, "connect", spy)
    monkeypatch.setattr(FtsIndex, "_index", staticmethod(broken))
    with pytest.raises((duckdb.IOException, KeyboardInterrupt)):
        FtsIndex(strings(["melon"]))
    assert len(opened) == 1
    with pytest.raises(duckdb.ConnectionException, match="already closed"):
        opened[0].execute("SELECT 1")


def test_an_error_that_is_not_one_of_duckdb_is_not_taken_for_a_missing_extension(monkeypatch):
    class Broken:
        closed = False

        def execute(self, *args):
            raise RuntimeError("boom")

        def close(self):
            self.closed = True

    broken = Broken()
    monkeypatch.setattr(duckdb, "connect", lambda *args, **kwargs: broken)
    with pytest.raises(RuntimeError, match="boom"):
        FtsIndex(strings(["melon"]))
    assert broken.closed


DUCKDB_SAYS = [
    # What DuckDB 1.1.0, 1.5.6 and 2.0.1 said, each as the class and the text that it gave, for a file that is not there
    # and for a file that is there and is not an extension. The path is the one of a user.
    ("IOException", 'IO Error: Extension "/home/ann/.duckdb/extensions/v2.0.1/linux_amd64/fts.duckdb_extension" not '
                    'found.\nExtension "fts" is an existing extension.\n\nInstall it first using "INSTALL fts".',
     True),
    ("IOException", 'IO Error: Extension "/home/ann/.duckdb/extensions/v1.1.0/osx_arm64/fts.duckdb_extension" '
                    "could not be loaded because its signature is either missing or invalid and unsigned extensions "
                    "are disabled by configuration (allow_unsigned_extensions)Failed to load 'fts', The file is not a "
                    "DuckDB extension. The metadata at the end of the file is invalid", False),
    ("InvalidInputException", "Invalid Input Error: Failed to load 'fts', The file is not a DuckDB extension. The "
                              "metadata at the end of the file is invalid", False),
    ("InvalidInputException", "Invalid Input Error: File '/home/ann/.duckdb/extensions/v2.0.1/linux_amd64/fts."
                              "duckdb_extension' is not a DuckDB extension. Valid DuckDB extensions must be at least "
                              "512 bytes", False),
    ("InvalidInputException", "Invalid Input Error: Failed to load 'fts', The file was built specifically for DuckDB "
                              "version 'v2.0.1' and can only be loaded with that version of DuckDB. (this version of "
                              "DuckDB is v1.5.6)", False),
]


@pytest.mark.parametrize("kind, said, missing", DUCKDB_SAYS)
def test_the_words_of_duckdb_for_a_load_that_failed_tell_a_missing_file_from_one_that_cannot_be_read(
        monkeypatch, kind, said, missing):
    # Stand-ins, so that the words of every DuckDB are tried on every DuckDB.
    class Stub:
        def execute(self, *args):
            raise getattr(duckdb, kind)(said)

        def close(self):
            pass

    monkeypatch.setattr(duckdb, "connect", lambda *args, **kwargs: Stub())
    with pytest.raises(EngineNotFound) as caught:
        FtsIndex(strings(["melon"]))
    message = str(caught.value)
    assert ("is not installed" in message) is missing and ("cannot be loaded" in message) is not missing
    assert (INSTALL_HINT in message) is missing and (REINSTALL_HINT in message) is not missing
    assert "\n" not in message


def test_the_connection_is_closed_when_the_extension_is_missing(without_the_extension, monkeypatch):
    opened = []
    connect = duckdb.connect

    def spy(*args, **kwargs):
        opened.append(connect(*args, **kwargs))
        return opened[-1]

    monkeypatch.setattr(duckdb, "connect", spy)
    with pytest.raises(EngineNotFound):
        FtsIndex(strings(["melon"]))
    assert len(opened) == 1
    with pytest.raises(duckdb.ConnectionException, match="already closed"):
        opened[0].execute("SELECT 1")


def test_the_extension_is_installed_where_the_tests_say_that_it_has_to_be():
    if FTS_REQUIRED:
        assert fts_extension_loads(), (
            "LDP_REQUIRE_FTS=1 says that DuckDB's fts extension is installed, and it does not load. Install it with "
            f"{INSTALL_HINT}")


# ---------------------------------------------------------------------- the extension that is there


def engine(name: str, *columns: list):
    return FtsIndex(strings(*columns)) if name == "fts" else StdlibIndex(list(columns))


BOTH = pytest.mark.parametrize("name", ["stdlib", pytest.param("fts", marks=requires_fts_extension)])


@BOTH
def test_the_rows_that_say_the_words_come_best_first_with_the_count_of_all_that_match(name):
    # The first column has the lengths 2, 1, 2, 1, 0, 0 (average 1) and the second 0, 0, 3, 0, 1, 0 (average 2/3). Melon
    # counts 1 / 1.75 in row 0, 1 / 1.0 in row 1, 3 / 3.625 in row 2 and 1 / 1.375 in row 4, which is the order below.
    index = engine(name, ["melon plum", "melon", "plum kiwi", "kiwi", None, ""],
                   ["", "", "melon melon melon", "", "melon", None])
    ranked, matches = index.rank("melon", 10)
    assert matches == 4 and len(index) == 6
    assert [row for row, _ in ranked] == [1, 2, 4, 0]
    assert all(score > 0 for _, score in ranked)
    assert [score for _, score in ranked] == sorted((score for _, score in ranked), reverse=True)
    best, _ = index.rank("melon", 1)
    assert len(best) == 1 and best[0][0] == ranked[0][0]
    assert index.rank("zebra", 10) == ([], 0)


@BOTH
def test_a_table_with_no_row_has_nothing_to_find(name):
    assert engine(name, [], []).rank("melon", 10) == ([], 0)


@BOTH
def test_a_row_that_is_all_stop_words_or_has_no_value_matches_nothing_and_breaks_nothing(name):
    index = engine(name, ["the of and", None, "", "a b c", "melon"])
    ranked, matches = index.rank("melon", 10)
    assert [row for row, _ in ranked] == [4] and matches == 1
    assert index.rank("the of", 10) == ([], 0) and index.rank("a", 10) == ([], 0)


@BOTH
@pytest.mark.parametrize("text, query", [
    ("Phở Bò Hà Nội, a noodle soup", "pho bo ha noi"), ("Phở Bò Hà Nội, a noodle soup", "PHỞ"),
    ("A café on the corner", "cafe"), ("A cafe on the corner", "CAFÉ"),
    ("YouTube studio for hire", "youtube"), ("YouTube studio for hire", "YOUTUBE"), ("iPhone repair", "iphone"),
    ("Кофе и чай", "кофе"), ("Кофе и чай", "КОФЕ"), ("寿司 and ramen", "寿司"),
    ("go to the new place near the old market", "new"), ("go to the new place near the old market", "old"),
    ("the best pizza in town", "best"), ("the first stop", "first"), ("route 66 diner", "66"),
    ("customer_id and order_total", "total"), ("sweets", "sweet"), ("cakes", "cake"), ("baked", "bake"),
])
def test_a_word_is_found_by_the_other_forms_of_it_in_both_engines(name, text, query):
    index = engine(name, [text, "nothing of the kind here"])
    ranked, matches = index.rank(query, 10)
    assert [row for row, _ in ranked] == [0] and matches == 1


@BOTH
@pytest.mark.parametrize("text, query", [("YouTube studio", "you tube"), ("iPhone repair", "i phone"),
                                         ("orderTotal", "total"), ("route 66", "6")])
def test_what_is_not_one_word_in_the_text_is_not_found_in_pieces(name, text, query):
    # A word that is written in camelCase is one word, since the text is put in lower case before it is cut, and a
    # digit alone is no word.
    assert engine(name, [text]).rank(query, 10) == ([], 0)


@BOTH
def test_rows_with_the_same_score_come_in_the_order_of_the_table_and_a_limit_larger_than_the_table_is_fine(name):
    index = engine(name, ["melon stall", "plum stall", "melon cart", "melon van"])
    ranked, matches = index.rank("melon", 100)
    assert [row for row, _ in ranked] == [0, 2, 3] and matches == 3
    assert len({round(score, 9) for _, score in ranked}) == 1


@BOTH
def test_a_word_that_every_row_says_scores_above_zero(name):
    ranked, matches = engine(name, ["melon one", "melon two", "melon three"]).rank("melon", 10)
    assert matches == 3 and all(score > 0 for _, score in ranked)


@BOTH
def test_a_query_in_camel_case_is_the_one_word_that_the_text_has_in_a_search_of_a_table(name, tmp_path):
    add_listings(tmp_path, "raw.apps", {"id": ["a", "b"], "label": ["Todo list for the family", "Notes and reminders"]})
    for query in ("ToDo", "todo", "TODO"):
        found = search(query, table="apps", config=tmp_path / "configs", engine=name)
        assert [hit.id for hit in found.rows] == ["a"] and found.engine == name


@BOTH
def test_a_word_that_every_one_of_many_rows_says_scores_very_little_and_still_matches_them_all(name):
    # With 300 rows the idf of the word is log10(1 + 0.5 / 300.5) = 0.0007, so no row scores a thousandth.
    ranked, matches = engine(name, ["melon stall"] * 300).rank("melon", 10)
    assert matches == 300 and [row for row, _ in ranked] == list(range(10))
    assert all(0 < score < 1e-3 for _, score in ranked)


@BOTH
@pytest.mark.parametrize("limit", [2 ** 31, 2 ** 63 - 1, 2 ** 63, 10 ** 30])
def test_a_limit_of_any_size_is_fine_and_gives_every_row_that_matched(name, limit):
    index = engine(name, ["melon stall", "plum cart", "melon van"])
    assert [row for row, _ in index.rank("melon", limit)[0]] == [0, 2]


@BOTH
def test_many_threads_may_ask_one_index_at_once(name):
    index = engine(name, [f"melon plum{number}" for number in range(40)], ["kiwi"] * 40)
    expected = index.rank("melon kiwi", 5)
    answers, errors = [], []

    def work():
        try:
            for _ in range(10):
                answers.append(index.rank("melon kiwi", 5))
        except Exception as error:  # noqa: BLE001 - the test reports any failure of a thread
            errors.append(error)

    threads = [threading.Thread(target=work) for _ in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == [] and all(answer == expected for answer in answers) and len(answers) == 60


# ---------------------------------------------------------------------- the two engines score alike


@requires_fts_extension
@pytest.mark.parametrize("seed", range(20))
def test_the_two_engines_give_the_same_rows_the_same_scores_and_the_same_count_on_random_tables(seed):
    rng = random.Random(seed)
    vocabulary = ["banana", "melon", "plum", "kiwi", "mango", "peach", "pear", "apricot", "walnut", "fennel"]
    columns = [[" ".join(rng.choices(vocabulary, k=rng.randint(0, 6))) for _ in range(rng.randint(1, 40))]]
    columns += [[" ".join(rng.choices(vocabulary, k=rng.randint(0, 9))) for _ in columns[0]]
                for _ in range(rng.randint(0, 2))]
    stdlib, fts = StdlibIndex(columns), FtsIndex(strings(*columns))
    for query in (" ".join(rng.choices(vocabulary, k=rng.randint(1, 3))) for _ in range(6)):
        want, want_matches = stdlib.rank(query, 8)
        got, got_matches = fts.rank(query, 8)
        assert got_matches == want_matches
        assert [row for row, _ in got] == [row for row, _ in want], query
        for (_, a), (_, b) in zip(got, want):
            assert a == pytest.approx(b, rel=1e-9)


@requires_fts_extension
def test_the_engines_can_differ_in_the_ending_of_a_word_which_porter_cuts_further():
    columns = [["Traditional Indian sweets", "Fresh bread every morning"]]
    assert StdlibIndex(columns).rank("tradition", 5) == ([], 0)  # tradition and traditional are two words here
    ranked, matches = FtsIndex(strings(*columns)).rank("tradition", 5)  # and one word to the Porter stemmer
    assert [row for row, _ in ranked] == [0] and matches == 1


BEYOND_ASCII = [
    # text, query, whether the standard library finds the row, whether the extension does
    pytest.param("Stra\u00dfe 12", "STRASSE", True, False, id="casefold reads the sharp s as ss"),
    pytest.param("50 m\u00b2 room", "m2", True, False, id="NFKD reads a superscript two as a two"),
    pytest.param("\uff21\uff22\uff23 hotel", "abc", True, False, id="NFKD reads a full-width letter as an ASCII one"),
    pytest.param("\u039f\u0394\u039f\u03a3 \u0395\u03a1\u039c\u039f\u03a5", "\u03bf\u03b4\u03bf\u03c2", True, False,
                 id="casefold reads the sigma that ends a word as the one of the middle"),
    pytest.param("coffee \u0432 town", "\u0432", False, True, id="a Cyrillic letter that stands alone is dropped"),
    pytest.param("\u0915\u093f\u0924\u093e\u092c \u0915\u0940", "\u0915\u093f\u0924\u093e\u092c", False, True,
                 id="the vowel signs of Devanagari cut a word into pieces that are dropped"),
    pytest.param("\u0e2a\u0e27\u0e31\u0e2a\u0e14\u0e35\u0e04\u0e23\u0e31\u0e1a",
                 "\u0e2a\u0e27\u0e31\u0e2a\u0e14\u0e35", True, False,
                 id="the vowel signs of Thai cut a run into pieces, where a run is one word for the extension"),
    pytest.param("coffee x town", "x", False, False, id="a letter of ASCII that stands alone is dropped by both"),
    pytest.param("\u4e66\u5e97\u5f88\u5927", "\u4e66\u5e97", False, False,
                 id="a run of Chinese is one word, so a part of it finds nothing in either"),
    pytest.param("\u4e66\u5e97\u5f88\u5927", "\u4e66\u5e97\u5f88\u5927", True, True,
                 id="a run of Chinese is one word, so the whole run finds the row in both"),
]


@requires_fts_extension
@pytest.mark.parametrize(("text", "query", "stdlib_finds", "fts_finds"), BEYOND_ASCII)
def test_the_engines_can_differ_in_a_text_beyond_ascii(text, query, stdlib_finds, fts_finds):
    columns = [[text, "tea"]]
    for index, finds in ((StdlibIndex(columns), stdlib_finds), (FtsIndex(strings(*columns)), fts_finds)):
        ranked, matches = index.rank(query, 5)
        assert ([row for row, _ in ranked], matches) == (([0], 1) if finds else ([], 0))


@requires_fts_extension
def test_the_standard_library_engine_is_the_formula_that_the_extension_computes():
    # The words are their own stems in both engines, so the only thing left that could differ is the arithmetic.
    columns = [["melon plum", "melon", "plum kiwi kiwi", "kiwi", "melon melon plum"],
               ["x", "plum", "", "melon", "kiwi"]]
    documents = {f"{row:03d}": {"t0": columns[0][row], "t1": columns[1][row]} for row in range(5)}
    by_hand = FieldIndex(documents, ("t0", "t1")).search(query_terms("melon plum"))
    got, _ = FtsIndex(strings(*columns)).rank("melon plum", 10)
    assert [row for row, _ in got] == [int(key) for key, _ in by_hand]
    for (_, a), (_, b) in zip(got, by_hand):
        assert a == pytest.approx(b, rel=1e-12)


# ---------------------------------------------------------------------- a search that runs on the extension


@requires_fts_extension
def test_auto_takes_the_extension_when_it_is_installed_and_fts_asks_for_it(tmp_path):
    add_listings(tmp_path, "raw.stalls", {"id": ["a", "b", "c"], "label": ["melon stall", "plum cart", "melon van"]})
    config = tmp_path / "configs"
    automatic = search("melon", table="stalls", config=config)
    asked = search("melon", table="stalls", config=config, engine="fts")
    pinned = search("melon", table="stalls", config=config, engine="stdlib")
    assert (automatic.engine, asked.engine, pinned.engine) == ("fts", "fts", "stdlib")
    assert [hit.id for hit in automatic.rows] == [hit.id for hit in asked.rows] == [hit.id for hit in pinned.rows] == [
        "a", "c"]
    assert asked.rows[0].score == pytest.approx(pinned.rows[0].score, rel=1e-9)


@requires_fts_extension
def test_rows_that_are_appended_are_found_by_the_extension_too_after_the_index_is_built_again(tmp_path):
    from local_data_platform.format.iceberg import Iceberg

    table = add_listings(tmp_path, "raw.stalls", {"id": ["a"], "label": ["melon stall"]})
    assert isinstance(table, Iceberg)
    config = tmp_path / "configs"
    before = search("plum", table="stalls", config=config, engine="fts")
    assert before.rows == () and search("plum", table="stalls", config=config, engine="fts").cached is True
    table.put(pa.table({"id": ["b", "c"], "label": ["plum cart", "plum van"]}), "append")
    after = search("plum", table="stalls", config=config, engine="fts")
    assert [hit.id for hit in after.rows] == ["b", "c"] and after.cached is False and after.searched == 3
    assert after.snapshot_id != before.snapshot_id


@requires_fts_extension
def test_a_column_that_the_table_got_after_its_last_snapshot_is_empty_for_the_extension_too(tmp_path):
    from pyiceberg.types import StringType

    table = add_listings(tmp_path, "raw.stalls", {"id": ["a", "b"], "label": ["melon stall", "plum cart"]})
    with table.table().update_schema() as update:
        update.add_column("note", StringType())
    config = tmp_path / "configs"
    found = search("melon", table="stalls", config=config, engine="fts")
    assert found.columns == ("label", "note") and [hit.id for hit in found.rows] == ["a"]
    assert found.get().row == {"id": "a", "label": "melon stall", "note": None}
    assert search("melon", table="stalls", config=config, engine="fts", text_columns=["note"]).rows == ()


@BOTH
@pytest.mark.parametrize("how", ["every row was deleted", "no row was ever written"])
def test_a_table_with_no_row_finds_nothing_and_then_finds_the_rows_that_are_written(tmp_path, name, how):
    from pyiceberg.expressions import AlwaysTrue

    never_written = how == "no row was ever written"
    if never_written:
        schema = pa.schema([("id", pa.string()), ("label", pa.string())])
        table = add_table_with_no_snapshot(tmp_path, "raw.stalls", schema)
    else:
        table = add_listings(tmp_path, "raw.stalls", {"id": ["a"], "label": ["melon stall"]})
        table.table().delete(AlwaysTrue())
    assert (table.table().current_snapshot() is None) == never_written

    config = tmp_path / "configs"
    empty = search("melon", table="stalls", config=config, engine=name)
    assert empty.rows == () and (empty.matches, empty.searched, empty.engine) == (0, 0, name)
    assert (empty.snapshot_id is None) == never_written

    table.put(pa.table({"id": ["b", "c"], "label": ["melon cart", "plum cart"]}), "append")
    filled = search("melon", table="stalls", config=config, engine=name)
    assert [hit.id for hit in filled.rows] == ["b"] and filled.searched == 2 and filled.cached is False
    assert filled.snapshot_id is not None and filled.snapshot_id != empty.snapshot_id


@requires_fts_extension
def test_a_search_with_the_extension_writes_nothing_to_the_lake_or_the_folder_it_runs_in(tmp_path, monkeypatch):
    (tmp_path / "lake").mkdir()
    add_listings(tmp_path / "lake", "raw.stalls", {"id": ["a"], "label": ["melon stall"]})
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.chdir(work)

    def files(folder: Path) -> list[str]:
        return sorted(str(path.relative_to(folder)) for path in folder.rglob("*") if path.is_file())

    before = files(tmp_path)
    assert search("melon", table="stalls", config=tmp_path / "lake" / "configs", engine="fts").engine == "fts"
    assert files(tmp_path) == before


@requires_fts_extension
def test_a_search_with_the_extension_needs_no_network(tmp_path, monkeypatch):
    add_listings(tmp_path, "raw.stalls", {"id": ["a"], "label": ["melon stall"]})

    def refuse(*args, **kwargs):
        raise AssertionError("a search must not touch the network")

    for attribute in ("connect", "connect_ex", "sendto"):
        monkeypatch.setattr(socket.socket, attribute, refuse)
    assert search("melon", table="stalls", config=tmp_path / "configs", engine="fts").rows[0].id == "a"
