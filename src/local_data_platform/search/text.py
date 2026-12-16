"""The words of a text, the way a search compares them.

A text becomes words in four steps.

1. It is cut at every character that is not a letter or a digit, and at the humps of camelCase, so
   ``customers_at_start`` gives ``customers at start`` and ``customerId`` gives ``customer id``. Case and accents are
   ignored.
2. The words that say nothing about what a table holds, such as ``the`` and ``for``, are dropped, and so is a word of
   one letter or digit, such as the ``s`` of ``customer's``. The words are in :data:`STOP_WORDS`.
3. Each word loses its ending, see :func:`stem`, so that ``customers``, ``monthly`` and ``ordering`` meet ``customer``,
   ``month`` and ``order``.
4. What is left is what an index counts, and what a query is looked up by.

The module needs nothing outside the standard library, and it is the same for the words of a table and the words of a
question, which is why a search finds what it is asked for.
"""

from __future__ import annotations

import re
import unicodedata

STOP_WORDS = frozenset(
    "a about all also an and any are as at be been but by can did do does each for from had has have how if in into "
    "is it its more most not of on one or over per than that the their then there these this those to was were what "
    "when where which who why will with would".split())
"""The words that a text and a query lose before they are counted."""

_HUMP = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")
_WORD = re.compile(r"[^\W_]+")
_VOWELS = "aeiouy"
_DOUBLED = "bdgmnprt"
"""The letters that a verb doubles before an ending, as ``stop`` does in ``stopped``."""


def words(text: str) -> list[str]:
    """The words of ``text`` in lower case and without accents, in order, with every stop word still in.

    Args:
        text: Any text, such as a table name, a description or a question.

    Returns:
        The runs of letters and digits, after the humps of camelCase were cut, so ``gold.churn_by_month`` gives
        ``gold``, ``churn``, ``by`` and ``month``.
    """
    spaced = _HUMP.sub(" ", text)
    plain = "".join(char for char in unicodedata.normalize("NFKD", spaced) if not unicodedata.combining(char))
    return _WORD.findall(plain.casefold())


def stem(word: str) -> str:
    """Cut the common endings off a word, so that the forms of a word are one word.

    These are the rules, in this order, and a word of fewer than four letters, or one that has a digit, is left alone.

    1. A plural: ``ies`` becomes ``y``, and a final ``s`` goes, except in ``ss``, ``us`` and ``is``, so that
       ``status`` and ``analysis`` stay.
    2. One of ``ly``, ``ing`` and ``ed`` goes when three letters with a vowel are left, or four for ``ly``, and a
       doubled consonant that the ending needed, as in ``stopped``, is made single when four letters or more were left.
       No word of fewer than three letters doubles its last letter, so ``egged`` and ``erred`` meet ``egg`` and ``err``.
    3. A final ``e`` goes, and a final ``y`` becomes ``i``, so that ``price``, ``prices``, ``pricing`` and ``priced``
       are one word, and so are ``category`` and ``categories``. This is also what turns ``boxes`` into ``box``,
       because rule 1 leaves ``boxe``.

    The stem is not always a word, and it is not meant to be read. It is only the same for the words that should meet,
    in a text and in a query, and a search shows the words that matched and not their stems.

    Args:
        word: One word, in lower case.

    Returns:
        The stem.
    """
    if len(word) < 4 or not word.isalpha():
        return word
    word = _tense(_plural(word))
    if word.endswith("e") and len(word) > 3:
        word = word[:-1]
    if word.endswith("y"):
        word = word[:-1] + "i"
    return word


def _plural(word: str) -> str:
    if word.endswith("ies") and len(word) > 4:
        return word[:-3] + "y"
    if word.endswith("s") and not word.endswith(("ss", "us", "is")):
        return word[:-1]
    return word


def _tense(word: str) -> str:
    for ending, least in (("ly", 4), ("ing", 3), ("ed", 3)):
        if word.endswith(ending):
            left = word[:-len(ending)]
            if len(left) >= least and any(char in _VOWELS for char in left):
                return left[:-1] if len(left) > 3 and left[-1] == left[-2] and left[-1] in _DOUBLED else left
            return word
    return word


def tokens(text: str) -> list[tuple[str, str]]:
    """The ``(stem, word)`` pairs of ``text``, in order, without the stop words and the words of one character.

    Args:
        text: Any text.

    Returns:
        One pair for each word that is left, with its stem, which is what an index counts, and the word as the text
        wrote it, which is what a result shows.
    """
    return [(stem(word), word) for word in words(text) if len(word) > 1 and word not in STOP_WORDS]


def query_terms(query: str) -> list[tuple[str, str]]:
    """The ``(stem, word)`` pairs of a query, one for each stem, in the order that the query gave them.

    A word that is written twice, or in two forms such as ``order`` and ``orders``, is one term, and it is shown as the
    first form.

    Args:
        query: What a person or an agent asked for.

    Returns:
        The terms, which are empty when the query has no word that is not a stop word.
    """
    seen: dict[str, str] = {}
    for found, word in tokens(query):
        seen.setdefault(found, word)
    return list(seen.items())


__all__ = ["STOP_WORDS", "query_terms", "stem", "tokens", "words"]
