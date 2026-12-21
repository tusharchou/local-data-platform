"""Keep the paths of this machine out of what the model reads.

A query names a table and never opens a path, so the model has no use for one, and a path says where the user keeps
their files. The messages of the tools, and the text that the context of ``ldp ask`` takes from a config, are cleaned
with the same rule, which is this one: a word with a slash in it is a path.

Nothing here imports anything but the standard library.
"""

from __future__ import annotations

import re

PATH_WORD = re.compile(r"\S*[\\/]\S*")
"""A word with a slash in it, which in a message of the tools is a path on this machine."""

EDGE = "\"'`()[]{}<>,.;:"
"""The marks that a message puts around a word, and the dots that DuckDB puts where it cuts a quote of the SQL."""

HIDDEN = "<path>"
"""What a path is replaced by."""


def scrub(text: str, own: str = "") -> str:
    """``text`` with each word that has a slash in it replaced by ``<path>``, except what the model wrote itself.

    A word is the model's when it, without the marks around it, is part of ``own``. DuckDB quotes the SQL in its
    errors and cuts the quote where it likes, so the word can be the end of what the model wrote. The marks are not
    slashes, so what is left of a word always has one in it.
    """
    def keep_or_hide(word: re.Match[str]) -> str:
        return word.group(0) if word.group(0).strip(EDGE) in own else HIDDEN

    return PATH_WORD.sub(keep_or_hide, text)


def plain(text: object) -> str | None:
    """``text`` without any path, or ``None`` when nothing else is left of it.

    This is for the words that a person wrote about a table, such as the ``where`` of a config, which is often the file
    that the data comes from. A text that is nothing but paths and marks says nothing to the model, so it is left out.
    """
    if not isinstance(text, str) or not text.strip():
        return None
    cleaned = scrub(text.strip())
    return cleaned if cleaned.replace(HIDDEN, "").strip(EDGE + " ") else None
