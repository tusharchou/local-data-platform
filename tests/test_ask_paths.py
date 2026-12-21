"""The rule that keeps the paths of this machine out of what the model reads, for a tool result and for a config.

It is one rule with two users, the messages of the tools of ``ldp ask`` and the words of a config in its context, so it
lives in a module of its own that needs nothing but the standard library.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from local_data_platform.ask.paths import EDGE, HIDDEN, PATH_WORD, plain, scrub


@pytest.mark.parametrize("text, expected", [
    ("cannot open /Users/me/orders.csv now", "cannot open <path> now"),
    ("two a/b and c\\d here", "two <path> and <path> here"),
    ('file "/tmp/x.json" is gone', "file <path> is gone"),  # the marks around the word go with it
    ("no slash in this one", "no slash in this one"),
    ("", ""),
    ("https://example.com/a is one too", "<path> is one too"),  # a word with a slash is a path, whatever it is
])
def test_a_word_with_a_slash_in_it_is_a_path_and_is_hidden(text, expected):
    assert scrub(text) == expected


def test_what_the_model_wrote_itself_is_kept_even_when_it_has_a_slash():
    wrote = "SELECT revenue / orders FROM gold.sales"

    assert scrub('Binder Error near "/" in the query', own=wrote) == 'Binder Error near "/" in the query'
    assert scrub("cannot open /etc/passwd while running SELECT revenue / orders", own=wrote) == (
        "cannot open <path> while running SELECT revenue / orders")


@pytest.mark.parametrize("text, expected", [
    ("Orders, one row for each order.", "Orders, one row for each order."),
    ("  padded  ", "padded"),
    ("copied from /Users/me/private then cleaned", "copied from <path> then cleaned"),
    ("landing/orders.csv", None),  # nothing is left of it
    ("/Users/me/a.csv, /Users/me/b.csv.", None),
    ("/Users/me/a.csv ; /Users/me/b.csv", None),  # the mark between them is a word of its own, and it is not a text
    ("/Users/me/a.csv , ( /Users/me/b.csv ) .", None),
    ('"/Users/me/a.csv"', None),
    ("", None),
    ("   ", None),
    (None, None),
    (5, None),
    (["a"], None),
])
def test_the_words_about_a_table_have_the_paths_taken_out_and_nothing_at_all_when_only_paths_were_there(
        text, expected):
    assert plain(text) == expected


def test_the_constants_are_what_the_other_modules_and_the_tests_rely_on():
    assert HIDDEN == "<path>" and PATH_WORD.pattern == r"\S*[\\/]\S*"
    assert set("\"'`()[]{}<>,.;:") == set(EDGE)


def test_the_module_imports_nothing_but_the_standard_library():
    import local_data_platform.ask.paths as paths

    tree = ast.parse(Path(paths.__file__).read_text())
    imported = {alias.name.split(".")[0] for node in ast.walk(tree) if isinstance(node, ast.Import)
                for alias in node.names}
    imported |= {node.module.split(".")[0] for node in ast.walk(tree)
                 if isinstance(node, ast.ImportFrom) and node.module and node.level == 0}
    assert imported == {"__future__", "re"}
