"""The index scores documents with BM25, as ``bm25.py`` says it does.

The expected numbers are worked out by hand from the formula in the docstring of the module, with ``math`` and the
constants K1 = 1.2 and B = 0.75 written out, and not by calling the code that is tested.
"""

import math
import random

import pytest

from local_data_platform.search import bm25
from local_data_platform.search.bm25 import B, K1, MAX_WORDS_PER_FIELD, TIE, FieldIndex, Hit, Index
from local_data_platform.search.text import query_terms, stem, tokens

TEXT = {"text": 1}


def index_of(texts: dict[str, str], weights: dict[str, int] | None = None) -> Index:
    return Index({key: {"text": text} for key, text in texts.items()}, weights or TEXT)


def scores(found: list[Hit]) -> dict[str, float]:
    return {hit.key: hit.score for hit in found}


def ask(index: Index, query: str) -> list[Hit]:
    return index.search(query_terms(query))


# ---------------------------------------------------------------------- the formula


def test_the_constants_are_the_usual_ones():
    assert (K1, B) == (1.2, 0.75)


def test_one_word_in_one_of_two_documents_of_one_word_scores_ln_2():
    # N = 2, n = 1: idf = ln(1 + 1.5 / 1.5) = ln 2. Both lengths are 1, so the length is the average, and with tf = 1
    # the rest is 1 * 2.2 / (1 + 1.2 * (0.25 + 0.75)) = 1.
    found = ask(index_of({"a": "apple", "b": "banana"}), "apple")
    assert [hit.key for hit in found] == ["a"]
    assert found[0].score == pytest.approx(math.log(2))


def test_a_word_that_is_repeated_scores_by_the_saturating_term_and_the_length_of_the_document():
    # Lengths 2 and 1, so the average is 1.5. tf = 2: 2 * 2.2 / (2 + 1.2 * (0.25 + 0.75 * 2 / 1.5)) = 4.4 / 3.5.
    found = ask(index_of({"a": "apple apple", "b": "banana"}), "apple")
    assert found[0].score == pytest.approx(math.log(2) * 4.4 / 3.5)


def test_the_score_of_a_query_of_two_words_is_the_sum_of_the_scores_of_the_words():
    docs = {"a": "apple banana", "b": "apple cherry cherry", "c": "banana cherry date", "d": "elder"}
    index = index_of(docs)
    # Lengths 2, 3, 3 and 1, so the average is 9 / 4 = 2.25. Document a has apple and banana once each.
    # apple is in a and b (n = 2) and banana in a and c (n = 2), so each has idf = ln(1 + 2.5 / 2.5) = ln 2.
    each = math.log(2) * 2.2 / (1 + 1.2 * (0.25 + 0.75 * 2 / 2.25))
    assert scores(ask(index, "apple banana"))["a"] == pytest.approx(2 * each)
    assert scores(ask(index, "apple"))["a"] == pytest.approx(each)
    assert scores(ask(index, "banana"))["a"] == pytest.approx(each)


def test_a_word_that_is_rare_counts_for_more_than_a_word_that_is_common():
    index = index_of({"a": "apple banana", "b": "banana", "c": "banana", "d": "cherry"})
    rare = scores(ask(index, "apple"))["a"]  # apple is in one document of four
    common = scores(ask(index, "banana"))["a"]  # banana is in three of them
    assert rare > common > 0
    # Document a has each word once, so the rest of the formula is the same, and the scores are as the idf are.
    idf_rare = math.log(1 + (4 - 1 + 0.5) / (1 + 0.5))
    idf_common = math.log(1 + (4 - 3 + 0.5) / (3 + 0.5))
    assert rare / common == pytest.approx(idf_rare / idf_common)


def test_a_word_that_every_document_has_still_scores_above_zero():
    found = ask(index_of({"a": "apple", "b": "apple", "c": "apple"}), "apple")
    assert len(found) == 3
    # N = n = 3: idf = ln(1 + 0.5 / 3.5), every length is the average, and tf = 1 gives a factor of 1.
    assert all(hit.score == pytest.approx(math.log(1 + 0.5 / 3.5)) and hit.score > 0 for hit in found)


def test_a_longer_document_scores_less_than_a_shorter_one_with_the_same_word_once():
    found = scores(ask(index_of({"short": "apple", "long": "apple banana cherry date elder fig grape"}), "apple"))
    assert found["short"] > found["long"]


def test_a_repeated_word_scores_more_but_less_than_twice_as_much():
    once = scores(ask(index_of({"a": "apple banana cherry", "b": "date elder fig"}), "apple"))["a"]
    twice = scores(ask(index_of({"a": "apple apple cherry", "b": "date elder fig"}), "apple"))["a"]
    assert once < twice < 2 * once


def test_the_documents_come_best_first_and_by_key_when_two_score_the_same():
    # The average length is 1.5. a and b have the word once in a document of one word, which is worth
    # 2.2 / (1 + 1.2 * (0.25 + 0.75 / 1.5)) = 2.2 / 1.9. c has it twice in a document of three words, which is worth
    # 4.4 / (2 + 1.2 * (0.25 + 0.75 * 3 / 1.5)) = 4.4 / 4.1, and that is less.
    index = index_of({"b": "apple", "a": "apple", "c": "apple apple banana", "d": "cherry"})
    assert 2.2 / 1.9 > 4.4 / 4.1
    assert [hit.key for hit in ask(index, "apple")] == ["a", "b", "c"]
    found = scores(ask(index, "apple"))
    assert found["a"] == found["b"] > found["c"]
    same = index_of({"c": "apple", "b": "apple", "a": "apple"})
    assert [hit.key for hit in ask(same, "apple")] == ["a", "b", "c"]


def test_the_best_document_is_first():
    index = index_of({"a": "banana", "b": "apple banana apple", "c": "apple cherry date elder fig grape"})
    found = ask(index, "apple")
    assert [hit.key for hit in found] == ["b", "c"]
    assert found[0].score > found[1].score


def test_a_document_with_none_of_the_words_is_not_returned():
    found = ask(index_of({"a": "apple", "b": "banana", "c": "cherry"}), "apple banana")
    assert sorted(hit.key for hit in found) == ["a", "b"]
    assert ask(index_of({"a": "apple"}), "zebra") == []


def test_a_stem_that_the_query_gives_twice_counts_once():
    index = index_of({"a": "apple banana", "b": "cherry"})
    once = index.search([("appl", "apple")])
    twice = index.search([("appl", "apple"), ("appl", "apples")])
    assert twice[0].score == once[0].score


def test_no_terms_find_nothing():
    assert index_of({"a": "apple"}).search([]) == []


def test_an_index_of_no_documents_finds_nothing():
    index = Index({}, TEXT)
    assert len(index) == 0 and index.search([("appl", "apple")]) == []


def test_documents_that_have_no_word_at_all_answer_every_query_with_nothing():
    # Every word of a, b and c is a stop word or has one character, so the average length is 0, and nothing may divide
    # by it.
    index = Index({"a": {"text": "the of"}, "b": {"text": ""}, "c": {"text": "x"}}, TEXT)
    assert len(index) == 3
    assert ask(index, "apple") == [] and ask(index, "apple banana") == []


def test_a_document_that_has_no_text_is_in_the_index_and_is_never_found():
    index = Index({"a": {"text": ""}, "b": {"text": None}, "c": {}, "d": {"text": "apple"}}, TEXT)
    assert len(index) == 4
    assert [hit.key for hit in ask(index, "apple")] == ["d"]


# ---------------------------------------------------------------------- the fields


def test_a_word_in_a_field_of_weight_3_counts_as_the_word_three_times_in_a_field_of_weight_1():
    # The documents differ in length, and in how much of the length is in the field of weight 3, so a length that did
    # not count the weight would give other scores than the same words written out.
    weighted = Index({"a": {"name": "apple", "note": "banana"},
                      "b": {"name": "cherry", "note": "date elder fig grape"},
                      "c": {"note": "hotel apple"}}, {"name": 3, "note": 1})
    written = Index({"a": {"text": "apple apple apple banana"},
                     "b": {"text": "cherry cherry cherry date elder fig grape"},
                     "c": {"text": "hotel apple"}}, TEXT)
    for query in ("apple", "banana", "apple banana", "cherry date", "hotel", "grape apple"):
        assert scores(ask(weighted, query)) == pytest.approx(scores(ask(written, query)))


VOCABULARY = ["alpha", "beta", "gamma", "delta", "omega", "kappa", "sigma", "theta", "lambda", "zeta", "tau", "rho"]


def textbook(documents: dict[str, dict[str, str]], weights: dict[str, int], terms: list[str]) -> dict[str, float]:
    """BM25 as the textbook has it, over each field written out as many times as its weight, and nothing else."""
    written = {key: [word for field, weight in weights.items() for _ in range(weight)
                     for word in fields.get(field, "").split()] for key, fields in documents.items()}
    average = sum(len(words) for words in written.values()) / len(written)
    found = {}
    for key, words in written.items():
        score = 0.0
        for term in terms:
            containing = sum(term in other for other in written.values())
            frequency = words.count(term)
            if frequency:
                idf = math.log(1 + (len(written) - containing + 0.5) / (containing + 0.5))
                score += idf * frequency * (K1 + 1) / (frequency + K1 * (1 - B + B * len(words) / average))
        if score > 0:
            found[key] = score
    return found


def test_the_vocabulary_of_the_random_documents_is_not_changed_by_the_stem():
    assert all(stem(word) == word for word in VOCABULARY)


@pytest.mark.parametrize("seed", range(8))
def test_the_scores_are_those_of_the_textbook_for_documents_of_several_fields_and_weights(seed):
    chance = random.Random(seed)
    weights = {"name": 4, "note": 2, "more": 1}
    documents = {f"doc{number}": {field: " ".join(chance.choices(VOCABULARY, k=chance.randint(0, 6)))
                                  for field in weights} for number in range(10)}
    index = Index(documents, weights)
    for _ in range(6):
        terms = chance.sample(VOCABULARY, chance.randint(1, 3))
        expected = textbook(documents, weights, terms)
        found = ask(index, " ".join(terms))
        assert scores(found) == pytest.approx(expected)
        assert [hit.key for hit in found] == sorted(expected, key=lambda key: (-expected[key], key))


def test_a_word_in_the_field_of_the_higher_weight_scores_more():
    index = Index({"a": {"name": "apple", "note": "banana"}, "b": {"name": "banana", "note": "apple"},
                   "c": {"name": "x1"}}, {"name": 4, "note": 1})
    found = scores(ask(index, "apple"))
    assert found["a"] > found["b"]


def test_a_field_that_has_no_weight_is_not_counted():
    index = Index({"a": {"name": "apple", "secret": "banana"}}, {"name": 1})
    assert ask(index, "banana") == []
    assert [hit.key for hit in ask(index, "apple")] == ["a"]


@pytest.mark.parametrize("weight", [0, -1, 1.5, True, "2", None])
def test_a_weight_has_to_be_a_whole_number_of_at_least_1(weight):
    with pytest.raises(ValueError, match="the weight of the field 'name' must be a whole number of at least 1"):
        Index({"a": {"name": "apple"}}, {"name": weight})


def test_the_weights_are_kept_as_a_copy():
    weights = {"name": 2}
    index = Index({"a": {"name": "apple"}}, weights)
    weights["name"] = 9
    assert index.weights == {"name": 2}


# ---------------------------------------------------------------------- the words that matched


def test_a_hit_says_which_words_of_which_fields_matched_as_the_fields_wrote_them():
    index = Index({"a": {"name": "Customer orders", "note": "How customers ordered, and the order of the churn"}},
                  {"name": 2, "note": 1})
    (hit,) = ask(index, "orders customer")
    # The words come in the order of the query, which is order and then customer, and each stem has the forms that the
    # field wrote, first seen first. The stop words how, and, the and of are not counted.
    assert hit.matched == {"name": ("orders", "customer"), "note": ("ordered", "order", "customers")}


def test_the_words_of_a_hit_come_in_the_order_of_the_query_and_each_is_shown_once():
    index = Index({"a": {"note": "churn customer churn customer"}}, {"note": 1})
    (hit,) = ask(index, "customer churn")
    assert hit.matched == {"note": ("customer", "churn")}


def test_a_field_with_no_matching_word_is_not_in_a_hit():
    index = Index({"a": {"name": "apple", "note": "banana"}}, {"name": 1, "note": 1})
    (hit,) = ask(index, "apple")
    assert hit.matched == {"name": ("apple",)}


def test_a_hit_shows_at_most_eight_words_for_a_field():
    words = [f"word{number}" for number in range(12)]
    index = Index({"a": {"note": " ".join(words)}}, {"note": 1})
    query = " ".join(words)
    (hit,) = ask(index, query)
    assert MAX_WORDS_PER_FIELD == 8
    assert hit.matched == {"note": tuple(words[:8])}


def test_a_hit_is_a_frozen_value():
    (hit,) = ask(index_of({"a": "apple"}), "apple")
    with pytest.raises(AttributeError):
        hit.key = "b"
    assert hit == Hit("a", hit.score, {"text": ("apple",)})


def test_the_forms_of_a_word_meet_in_the_index():
    index = index_of({"a": "customers ordering monthly", "b": "banana"})
    assert [hit.key for hit in ask(index, "customer orders month")] == ["a"]


# ---------------------------------------------------------------------- FieldIndex, the BM25F of the search of rows
#
# The numbers are worked out by hand, with log10 and the constants written out, and then compared with a plain
# implementation of the same formula that has no index in it. The words are ones whose stem is the word itself.


def field_index(documents: dict[str, dict[str, str | None]], fields: tuple[str, ...] = ("name", "note")) -> FieldIndex:
    return FieldIndex(documents, fields)


def field_scores(index: FieldIndex, query: str) -> dict[str, float]:
    return dict(index.search(query_terms(query)))


def idf10(size: int, have: int) -> float:
    return math.log10(1 + (size - have + 0.5) / (have + 0.5))


def saturate(tf: float) -> float:
    return tf * (K1 + 1) / (tf + K1)


def test_the_words_of_these_tests_are_their_own_stems():
    for word in ("banana", "melon", "plum", "kiwi", "mango", "peach", "pear"):
        assert stem(word) == word


def test_one_word_in_one_of_two_documents_scores_log10_2_where_the_other_index_scores_ln_2():
    # N = 2, n = 1: idf = log10(1 + 1.5 / 1.5) = log10 2.
    # The one field has the average length, so tf = 1 and the rest of the formula is 1.
    found = FieldIndex({"a": {"text": "melon"}, "b": {"text": "plum"}}, ("text",)).search(query_terms("melon"))
    assert found == [("a", pytest.approx(math.log10(2)))]


def test_each_field_is_measured_against_the_average_of_that_field_alone():
    # Three documents. The lengths of name are 1, 2, 1 (average 4/3) and the lengths of note are 3, 1, 1 (average 5/3).
    # melon is in the name of c and in the note of a, so n = 2 of N = 3 and idf = log10(1 + 1.5 / 2.5) = log10 1.6.
    # a has it once in a note of 3 words: 1 / (0.25 + 0.75 * 3 / (5 / 3)) = 1 / 1.6, tf = 0.625.
    # c has it once in a name of 1 word: 1 / (0.25 + 0.75 * 1 / (4 / 3)) = 1 / 0.8125, tf = 1.230769...
    index = field_index({"a": {"name": "plum", "note": "melon kiwi mango"},
                         "b": {"name": "peach peach", "note": "pear"},
                         "c": {"name": "melon", "note": "plum"}})
    found = field_scores(index, "melon")
    idf = math.log10(1.6)
    assert found == {"a": pytest.approx(idf * saturate(1 / 1.6)), "c": pytest.approx(idf * saturate(1 / 0.8125))}
    assert found["c"] > found["a"]  # the same word counts for more in a short name than in a long note


def test_the_fields_of_a_word_are_added_up_before_the_score_stops_growing():
    # Two documents, so that the lengths are 1 and 1 for name and 1 and 1 for note, and the average is the length.
    # melon is in both fields of a: tf = 1 + 1 = 2, saturated once. It is in the name of b only: tf = 1.
    # N = 2 and n = 2 (both documents have it): idf = log10(1 + 0.5 / 2.5) = log10 1.2.
    index = field_index({"a": {"name": "melon", "note": "melon"}, "b": {"name": "melon", "note": "plum"}})
    found = field_scores(index, "melon")
    idf = math.log10(1.2)
    assert found["a"] == pytest.approx(idf * saturate(2.0))
    assert found["b"] == pytest.approx(idf * saturate(1.0))
    assert found["a"] != pytest.approx(2 * found["b"])  # not two scores added, which is what separate fields would give


def test_the_score_of_a_document_is_the_sum_over_the_words_and_a_word_given_twice_counts_once():
    index = field_index({"a": {"name": "melon plum"}, "b": {"name": "melon"}, "c": {"name": "kiwi"}}, ("name",))
    # name lengths 2, 1, 1: average 4/3. melon: n = 2, plum: n = 1, of N = 3.
    once = field_scores(index, "melon plum")
    twice = dict(index.search([*query_terms("melon plum"), *query_terms("plum")]))
    assert once == twice
    norm_a, norm_b = 0.25 + 0.75 * 2 / (4 / 3), 0.25 + 0.75 * 1 / (4 / 3)
    assert once["a"] == pytest.approx(idf10(3, 2) * saturate(1 / norm_a) + idf10(3, 1) * saturate(1 / norm_a))
    assert once["b"] == pytest.approx(idf10(3, 2) * saturate(1 / norm_b))
    assert "c" not in once


def test_a_word_in_every_document_still_scores_above_zero_and_a_word_in_none_scores_nothing():
    index = field_index({"a": {"name": "melon"}, "b": {"name": "melon"}}, ("name",))
    assert all(score > 0 for score in field_scores(index, "melon").values())
    assert index.search(query_terms("plum")) == [] and index.search([]) == []


def test_a_word_that_every_one_of_many_documents_has_scores_very_little_and_is_still_a_match():
    # N = n = 400, so idf = log10(1 + 0.5 / 400.5) = 0.00054, and a document that has the word once, in a field of the
    # average length, scores that and nothing more. It is under a thousandth and it is a match: the word is there, and
    # the scores are only there to put the matches in order.
    index = field_index({f"d{number:03d}": {"name": "melon stall"} for number in range(400)}, ("name",))
    found = field_scores(index, "melon")
    assert 0 < idf10(400, 400) < 1e-3
    assert len(found) == 400
    assert all(score == pytest.approx(idf10(400, 400) * saturate(1.0)) for score in found.values())


def test_equal_scores_are_ordered_by_key_whatever_the_order_the_documents_came_in():
    documents = {key: {"name": "melon plum"} for key in ("c", "a", "d", "b")}
    ordered = [key for key, _ in field_index(documents, ("name",)).search(query_terms("melon"))]
    backwards = field_index(dict(reversed(documents.items())), ("name",))
    reversed_ = [key for key, _ in backwards.search(query_terms("melon"))]
    assert ordered == reversed_ == ["a", "b", "c", "d"]


def test_scores_that_are_the_same_to_the_tie_digits_are_ordered_by_key_and_the_others_by_score(monkeypatch):
    assert TIE == 12
    index = field_index({"a": {"name": "plum melon kiwi mango"}, "b": {"name": "melon"}}, ("name",))
    # melon is in both, so idf = log10 1.2.
    # The name of b is the shorter, so melon counts for more in it: 0.105 and 0.064.
    assert [key for key, _ in index.search(query_terms("melon"))] == ["b", "a"]
    monkeypatch.setattr(bm25, "TIE", 0)  # to no digits both scores are 0.0, so only the key tells them apart
    assert [key for key, _ in index.search(query_terms("melon"))] == ["a", "b"]


def test_a_field_that_is_missing_or_empty_counts_nothing_and_a_field_that_is_not_listed_is_not_read():
    index = FieldIndex({"a": {"name": "melon", "note": None}, "b": {"name": "plum"}, "c": {"name": "", "note": ""},
                        "d": {"name": "plum", "secret": "melon"}}, ("name", "note"))
    assert [key for key, _ in index.search(query_terms("melon"))] == ["a"]
    assert [key for key, _ in index.search(query_terms("plum"))] == ["b", "d"]


def test_an_index_of_no_document_and_an_index_of_empty_texts_find_nothing_and_do_not_divide_by_zero():
    assert len(FieldIndex({}, ("name",))) == 0
    assert FieldIndex({}, ("name",)).search(query_terms("melon")) == []
    empty = FieldIndex({"a": {"name": ""}, "b": {"name": None}}, ("name",))
    assert len(empty) == 2 and empty.search(query_terms("melon")) == []


def reference_scores(documents: dict[str, dict[str, str]], fields: tuple[str, ...], query: str) -> dict[str, float]:
    """BM25F as the docstring says it, with no index: every document and every word is looked at again."""
    stems = {field: {key: [s for s, _ in tokens(texts[field])] for key, texts in documents.items()} for field in fields}
    size = len(documents)
    average = {field: sum(len(words) for words in stems[field].values()) / size for field in fields}
    found = {}
    for word in dict.fromkeys(s for s, _ in query_terms(query)):
        have = [key for key in documents if any(word in stems[field][key] for field in fields)]
        for key in have:
            tf = sum(stems[field][key].count(word) / (1 - B + B * len(stems[field][key]) / average[field])
                     for field in fields if average[field])
            idf = math.log10(1 + (size - len(have) + 0.5) / (len(have) + 0.5))
            found[key] = found.get(key, 0.0) + idf * saturate(tf)
    return found


@pytest.mark.parametrize("seed", range(25))
def test_it_scores_as_a_plain_implementation_of_the_formula_does_on_random_documents(seed):
    rng = random.Random(seed)
    vocabulary = ["banana", "melon", "plum", "kiwi", "mango", "peach", "pear", "apricot", "walnut", "fennel"]
    fields = ("name", "note", "tags")[:rng.randint(1, 3)]
    documents = {f"k{number:02d}": {field: " ".join(rng.choices(vocabulary, k=rng.randint(0, 6))) for field in fields}
                 for number in range(rng.randint(1, 12))}
    index = FieldIndex(documents, fields)
    for query in (" ".join(rng.choices(vocabulary, k=rng.randint(1, 3))) for _ in range(5)):
        got = dict(index.search(query_terms(query)))
        want = {key: score for key, score in reference_scores(documents, fields, query).items() if score > 0}
        assert got.keys() == want.keys()
        for key in got:
            assert got[key] == pytest.approx(want[key], rel=1e-9)
        ordered = [score for _, score in index.search(query_terms(query))]
        assert ordered == sorted(ordered, reverse=True)
