"""Okapi BM25 over documents that have fields, with nothing but the standard library.

A document is a mapping of field names to text, and each field has a weight. A word counts as many times as the weight
of the field that it is in, which is the same as writing the field that many times in one text. So with the weights
``{"name": 4, "description": 2}`` a word in the name is worth two words in the description. The score of a document
for a query is the sum over the words of the query of

    idf * tf * (K1 + 1) / (tf + K1 * (1 - B + B * length / average_length))

where ``tf`` is how many times the word counts in the document, ``length`` is how many words the document counts and
``average_length`` is the same for all the documents. ``idf`` is ``ln(1 + (N - n + 0.5) / (n + 0.5))`` for ``n``
documents of ``N`` that have the word, which is what Lucene uses, so a word that is in every document still scores a
little, and never below zero. A word that is rare counts for more, a word that is repeated counts for more but less
each time, and a long document does not win for being long.

The index is built from the documents when it is made, and nothing is kept on disk, so it is as fresh as the documents
that it is given.

:class:`FieldIndex` is the second form, for the rows of a table, where each field is measured by itself.
"""

from __future__ import annotations

import math
from array import array
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from .text import tokens

K1 = 1.2
"""How fast the score of a word stops growing as the word is repeated. 1.2 is the usual value."""
B = 0.75
"""How much the length of a document counts against it, from 0 for not at all to 1 for fully. 0.75 is usual."""
MAX_WORDS_PER_FIELD = 8
"""The most words that a hit shows for a field that matched."""


@dataclass(frozen=True)
class Hit:
    """A document that matched a query.

    Attributes:
        key: The key of the document.
        score: Its BM25 score, which is above zero. It says how the documents of one query compare, and not how good a
            match is in itself.
        matched: For each field that held a word of the query, the words of the field, as it wrote them, that matched.
    """

    key: str
    score: float
    matched: dict[str, tuple[str, ...]]


@dataclass(frozen=True)
class _Entry:
    counts: Counter[str]
    length: int
    spoken: dict[str, dict[str, list[str]]]  # field -> stem -> the words of the field that have it, first seen first


class Index:
    """The documents of a search, ready to be asked.

    Args:
        documents: Each key and its fields, field name to text. A field that is missing, or that has no text, counts
            nothing.
        weights: The fields to count and the weight of each, which has to be a whole number of at least 1. A field of
            a document that is not here is not counted.

    Raises:
        ValueError: If a weight is not a whole number of at least 1.
    """

    def __init__(self, documents: Mapping[str, Mapping[str, str | None]], weights: Mapping[str, int]):
        for field, weight in weights.items():
            if isinstance(weight, bool) or not isinstance(weight, int) or weight < 1:
                raise ValueError(
                    f"the weight of the field {field!r} must be a whole number of at least 1, got {weight!r}")
        self.weights = dict(weights)
        self._entries = {key: self._entry(fields) for key, fields in documents.items()}
        self._frequency: Counter[str] = Counter(stem for entry in self._entries.values() for stem in entry.counts)
        total = sum(entry.length for entry in self._entries.values())
        self._average = total / len(self._entries) if self._entries else 0.0

    def _entry(self, fields: Mapping[str, str | None]) -> _Entry:
        counts: Counter[str] = Counter()
        spoken: dict[str, dict[str, list[str]]] = {}
        length = 0
        for field, weight in self.weights.items():
            for stem, word in tokens(fields.get(field) or ""):
                counts[stem] += weight
                length += weight
                found = spoken.setdefault(field, {}).setdefault(stem, [])
                if word not in found:
                    found.append(word)
        return _Entry(counts, length, spoken)

    def __len__(self) -> int:
        return len(self._entries)

    def search(self, terms: Sequence[tuple[str, str]]) -> list[Hit]:
        """Score every document for some terms, and return the ones that have any of them.

        Args:
            terms: The ``(stem, word)`` pairs of the query, from :func:`~local_data_platform.search.text.query_terms`.
                A stem that is given twice counts once.

        Returns:
            The documents that have at least one of the stems, best first, and by key when two have the same score.
        """
        stems = list(dict.fromkeys(stem for stem, _ in terms))
        size = len(self._entries)
        hits = []
        for key, entry in self._entries.items():
            score = 0.0
            for stem in stems:
                count = entry.counts.get(stem)
                if not count:
                    continue
                have = self._frequency[stem]
                idf = math.log(1 + (size - have + 0.5) / (have + 0.5))
                score += idf * count * (K1 + 1) / (count + K1 * (1 - B + B * entry.length / self._average))
            if score > 0:
                matched = {}
                for field, by_stem in entry.spoken.items():
                    found = [word for stem in stems for word in by_stem.get(stem, ())]
                    if found:
                        matched[field] = tuple(found[:MAX_WORDS_PER_FIELD])
                hits.append(Hit(key, score, matched))
        return sorted(hits, key=lambda hit: (-hit.score, hit.key))


TIE = 12
"""Scores that are the same to this many decimals are the same score, and the documents that have it are ordered by key,
so that two floats that differ by the order of an addition do not decide who comes first."""


class FieldIndex:
    """BM25F over documents that have fields, in the standard library, as the search of rows scores them.

    :class:`Index` measures the length of a whole document, so a long name or category counts against a document whose
    description matches. Here each field is measured against the average of that field alone, and the fields are added
    up before the score of a word stops growing, which is BM25F. It is how the ``fts`` extension of DuckDB 2.0 scores
    with ``match_bm25`` when it is not told otherwise, with every field worth the same, and the logarithm is base 10
    as DuckDB's is. So when both count the same words, the same documents get the same score from either, to the
    precision of a float, and the two engines rank alike.

    For a word, ``tf`` is the sum over the fields of the count of the word in the field divided by
    ``1 - B + B * length / average``, where ``length`` is how many words the field has in the document and ``average``
    is that number for the field over all the documents. The score of the word is ``idf * tf * (K1 + 1) / (tf + K1)``
    with ``idf = log10(1 + (N - n + 0.5) / (n + 0.5))`` for ``n`` documents of ``N`` that have the word in any field,
    and the score of a document is the sum over the words of the query.

    Args:
        documents: Each key and its fields, field name to text. A field that is missing, or that has no text, counts
            nothing.
        fields: The fields to count. A field of a document that is not in here is not counted.
    """

    def __init__(self, documents: Mapping[str, Mapping[str, str | None]], fields: Sequence[str]):
        self._keys = list(documents)
        self._lengths: list[list[int]] = []
        totals = [0] * len(fields)
        # For each stem, the document, the field and the count of each place that it is in, three numbers a place.
        self._postings: dict[str, tuple[array, array, array]] = {}
        for position, key in enumerate(self._keys):
            lengths = []
            for number, field in enumerate(fields):
                stems = [stem for stem, _ in tokens(documents[key].get(field) or "")]
                lengths.append(len(stems))
                totals[number] += len(stems)
                for stem, count in Counter(stems).items():
                    place = self._postings.get(stem)
                    if place is None:
                        place = self._postings[stem] = (array("I"), array("I"), array("I"))
                    place[0].append(position)
                    place[1].append(number)
                    place[2].append(count)
            self._lengths.append(lengths)
        size = len(self._keys)
        self._averages = [total / size if size else 0.0 for total in totals]

    def __len__(self) -> int:
        return len(self._keys)

    def search(self, terms: Sequence[tuple[str, str]]) -> list[tuple[str, float]]:
        """Score the documents that have any of some terms.

        Args:
            terms: The ``(stem, word)`` pairs of the query, from :func:`~local_data_platform.search.text.query_terms`.
                A stem that is given twice counts once.

        Returns:
            The ``(key, score)`` pairs of the documents that have at least one of the stems, best first, and by key
            when two have the same score (see :data:`TIE`).
        """
        size = len(self._keys)
        scores: dict[int, float] = {}
        for stem in dict.fromkeys(stem for stem, _ in terms):
            place = self._postings.get(stem)
            if place is None:
                continue
            frequency: dict[int, float] = {}
            for position, number, count in zip(*place):
                normal = 1 - B + B * self._lengths[position][number] / self._averages[number]
                frequency[position] = frequency.get(position, 0.0) + count / normal
            have = len(frequency)
            idf = math.log10(1 + (size - have + 0.5) / (have + 0.5))
            for position, tf in frequency.items():
                scores[position] = scores.get(position, 0.0) + idf * tf * (K1 + 1) / (tf + K1)
        found = [(self._keys[position], score) for position, score in scores.items() if score > 0]
        return sorted(found, key=lambda item: (-round(item[1], TIE), item[0]))


__all__ = ["B", "FieldIndex", "Hit", "Index", "K1", "MAX_WORDS_PER_FIELD", "TIE"]
