"""The words of a text: what is cut, what is dropped and what each word is cut to.

Each stem in the tables below is worked out by hand from the rules that ``stem`` documents, and not copied from what the
code printed, so a rule that is changed makes a row fail.
"""

import pytest

from local_data_platform.search.text import STOP_WORDS, query_terms, stem, tokens, words

# ---------------------------------------------------------------------- the words


@pytest.mark.parametrize("given, expected", [
    ("gold.churn_by_month", ["gold", "churn", "by", "month"]),
    ("customers_at_start", ["customers", "at", "start"]),
    ("customerId", ["customer", "id"]),
    ("HTTPServer", ["http", "server"]),
    ("q3Revenue", ["q3", "revenue"]),
    ("Monthly CUSTOMER Churn", ["monthly", "customer", "churn"]),
    ("Caf\u00e9 d\u00e9j\u00e0 vu", ["cafe", "deja", "vu"]),  # e and a with an accent
    ("Stra\u00dfe STRASSE", ["strasse", "strasse"]),  # a sharp s is folded to ss, which lower() would not do
    ("order-lines, 2026!", ["order", "lines", "2026"]),
    ("a_b__c", ["a", "b", "c"]),
    ("", []),
    ("  ...  ", []),
])
def test_a_text_is_cut_at_what_is_not_a_letter_or_a_digit_and_at_the_humps(given, expected):
    assert words(given) == expected


def test_words_does_not_drop_a_stop_word_or_a_short_word():
    assert words("the s of m") == ["the", "s", "of", "m"]


# ---------------------------------------------------------------------- the stem


@pytest.mark.parametrize("given, expected", [
    # a plural
    ("customers", "customer"), ("orders", "order"), ("days", "dai"),
    ("categories", "categori"), ("queries", "queri"), ("classes", "class"), ("addresses", "address"),
    ("boxes", "box"), ("buzzes", "buzz"), ("matches", "match"), ("dishes", "dish"),
    # what a final s must not be cut from
    ("status", "status"), ("analysis", "analysis"), ("address", "address"), ("class", "class"),
    # ly, ing and ed
    ("monthly", "month"), ("yearly", "year"), ("quarterly", "quarter"), ("weekly", "week"),
    ("ordering", "order"), ("ordered", "order"), ("churned", "churn"), ("churning", "churn"),
    ("stopped", "stop"), ("running", "run"), ("dropped", "drop"), ("billing", "bill"), ("added", "add"),
    ("adding", "add"),
    # a final e and a final y
    ("price", "pric"), ("pricing", "pric"), ("priced", "pric"), ("average", "averag"), ("revenue", "revenu"),
    ("movie", "movi"), ("movies", "movi"), ("category", "categori"), ("city", "citi"), ("cities", "citi"),
    ("date", "dat"), ("dated", "dat"), ("type", "typ"), ("typed", "typ"),
    # more than one rule on one word
    ("families", "fami"), ("family", "fami"), ("applying", "appli"), ("apply", "appli"), ("applies", "appli"),
])
def test_a_word_is_cut_by_the_rules_in_their_order(given, expected):
    assert stem(given) == expected


@pytest.mark.parametrize("family", [
    "customer customers", "month months monthly", "order orders ordering ordered", "churn churned churning churns",
    "price prices pricing priced", "category categories", "class classes", "box boxes", "match matches",
    "run runs running", "bill bills billing", "apply applying applied applies", "movie movies", "date dates dated",
    "stop stops stopped stopping", "family families", "company companies", "restaurant restaurants",
    "revenue revenues", "average averages averaged", "city cities", "add added adding", "drop drops dropped",
])
def test_the_forms_of_a_word_have_one_stem(family):
    assert len({stem(form) for form in family.split()}) == 1


@pytest.mark.parametrize("given", ["id", "ids", "fct", "q3", "2026", "h3", "bus", "being", "string", "thing"])
def test_a_word_of_fewer_than_four_letters_or_with_a_digit_or_with_nothing_to_cut_is_left_alone(given):
    assert stem(given) == given


@pytest.mark.parametrize("given", ["mp3s", "utf8s", "sha256s", "covid19s", "x86y"])
def test_a_word_with_a_digit_keeps_its_ending_even_when_it_has_one_that_would_be_cut(given):
    assert given.isascii() and not given.isalpha() and len(given) >= 4
    assert stem(given) == given


def test_a_word_of_three_letters_is_not_cut_and_one_of_four_is():
    assert stem("use") == "use" and stem("uses") == "use"
    assert stem("bats") == "bat" and stem("bat") == "bat"


def test_ies_needs_a_word_longer_than_four_letters():
    assert stem("ties") == "tie" and stem("dies") == "die"  # four letters, so only the final s goes
    assert stem("cities") == "citi"


def test_ing_and_ed_need_three_letters_with_a_vowel_to_be_left():
    assert stem("being") == "being" and stem("need") == "need"  # two letters are left, so nothing is cut
    assert stem("string") == "string" and stem("shred") == "shred"  # str and shr have no vowel
    assert stem("using") == "using" and stem("used") == "used"
    assert stem("bring") == "bring"
    assert stem("rating") == "rat" and stem("sorted") == "sort"  # a vowel, three or more letters


def test_ly_needs_four_letters_to_be_left():
    assert stem("early") == "earli" and stem("apply") == "appli" and stem("reply") == "repli"
    assert stem("hourly") == "hour" and stem("daily") == "daili"


def test_a_consonant_that_the_ending_doubled_is_made_single_and_one_that_is_double_in_the_word_is_not():
    assert stem("stopped") == "stop" and stem("hopping") == "hop" and stem("swimming") == "swim"
    assert stem("billing") == "bill" and stem("missing") == "miss" and stem("buzzed") == "buzz"
    assert stem("added") == "add" and stem("adding") == "add"
    assert stem("planned") == "plan" and stem("stirred") == "stir" and stem("hugged") == "hug"


@pytest.mark.parametrize("doubled, single", [
    ("grabbed", "grab"), ("hugged", "hug"), ("swimming", "swim"), ("planned", "plan"), ("stopped", "stop"),
    ("stirred", "stir"), ("submitted", "submit"), ("bobbed", "bob"), ("sinned", "sin"), ("padded", "pad"),
    ("shredded", "shred"), ("nodding", "nod"), ("skidded", "skid"), ("wedded", "wed"), ("prodding", "prod")])
def test_each_consonant_that_a_verb_doubles_is_made_single(doubled, single):
    assert stem(doubled) == stem(single) == single


@pytest.mark.parametrize("given, expected", [
    ("added", "add"), ("adding", "add"), ("billing", "bill"), ("missing", "miss"), ("buzzed", "buzz"),
    ("stuffed", "stuff"), ("skilled", "skill"), ("passed", "pass")])
def test_a_consonant_that_the_verb_does_not_double_is_left_double(given, expected):
    assert stem(given) == expected


def test_a_word_of_three_letters_that_ends_in_a_double_letter_keeps_it_when_an_ending_is_cut():
    assert stem("egged") == stem("egging") == stem("eggs") == stem("egg") == "egg"
    assert stem("erred") == stem("erring") == stem("errs") == stem("err") == "err"
    assert stem("inning") == stem("innings") == stem("inn") == "inn"
    assert stem("added") == stem("adding") == stem("adds") == stem("add") == "add"  # d is doubled, and add is not


def test_a_final_e_goes_only_from_a_word_of_more_than_three_letters_and_a_final_y_becomes_i():
    assert stem("pace") == "pac" and stem("age") == "age" and stem("ace") == "ace"
    assert stem("copy") == "copi" and stem("keys") == "kei"
    assert stem("key") == "key"  # three letters, so nothing is cut


# ---------------------------------------------------------------------- the tokens


def test_tokens_pair_each_stem_with_the_word_that_the_text_wrote():
    assert tokens("Customers ordering Monthly") == [("customer", "customers"), ("order", "ordering"),
                                                    ("month", "monthly")]


def test_tokens_drop_the_stop_words_and_the_words_of_one_character():
    assert tokens("the number of customers in a month M minus 1") == [
        ("number", "number"), ("customer", "customers"), ("month", "month"), ("minus", "minus")]
    assert tokens("customer's churn") == [("customer", "customer"), ("churn", "churn")]


def test_tokens_keep_a_word_of_two_characters_that_is_not_a_stop_word():
    assert tokens("id q3 ms") == [("id", "id"), ("q3", "q3"), ("ms", "ms")]


def test_a_text_of_nothing_but_stop_words_has_no_tokens():
    assert tokens("the of and for each per") == []
    assert tokens("") == []


@pytest.mark.parametrize("word", ["the", "a", "an", "and", "of", "for", "by", "in", "each", "per", "one", "which",
                                  "with"])
def test_the_stop_words_are_the_words_that_say_nothing_about_a_table(word):
    assert word in STOP_WORDS


def test_the_stop_words_are_exactly_these():
    assert sorted(STOP_WORDS) == [
        "a", "about", "all", "also", "an", "and", "any", "are", "as", "at", "be", "been", "but", "by", "can", "did",
        "do", "does", "each", "for", "from", "had", "has", "have", "how", "if", "in", "into", "is", "it", "its", "more",
        "most", "not", "of", "on", "one", "or", "over", "per", "than", "that", "the", "their", "then", "there",
        "these", "this", "those", "to", "was", "were", "what", "when", "where", "which", "who", "why", "will", "with",
        "would"]


@pytest.mark.parametrize("word", ["row", "table", "data", "customer", "month", "order", "id", "city", "revenue"])
def test_a_word_that_a_table_may_be_about_is_not_a_stop_word(word):
    assert word not in STOP_WORDS


def test_every_stop_word_is_lower_case_and_a_single_word():
    assert all(word == word.lower() and words(word) == [word] for word in STOP_WORDS)


# ---------------------------------------------------------------------- the terms of a query


def test_the_terms_of_a_query_are_one_for_each_stem_in_the_order_given():
    assert query_terms("Which city lost the most customers in June 2026? Customers!") == [
        ("citi", "city"), ("lost", "lost"), ("customer", "customers"), ("jun", "june"), ("2026", "2026")]


def test_two_forms_of_a_word_are_one_term_and_the_first_form_is_shown():
    assert query_terms("orders order ordering") == [("order", "orders")]


def test_a_query_of_nothing_but_stop_words_has_no_terms():
    assert query_terms("the for of") == []
    assert query_terms("   ") == []
    assert query_terms("a") == []
