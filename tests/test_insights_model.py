"""Insight templates: the parameters, how a value is written into the SQL, the template and its registry.

Nothing here reads a file or needs DuckDB. The rule that these tests keep is that a value of a config can say which
column or which number it is, and can never say anything else.
"""

import dataclasses
import json
import math

import pytest

from local_data_platform.cli import main
from local_data_platform.exceptions import ConfigError
from local_data_platform.insights import (
    PARAM_KINDS, REQUIRED, Param, Template, find_template, get_template, register_builtin_templates,
    register_template, template_names, templates, unregister_template)
from local_data_platform.insights.builtin import ACTIVITY, BUILTIN_TEMPLATES
from local_data_platform.insights.model import MAX_NAME, MAX_STRING, is_name, quote_identifier, quote_string, suggest

SQL = "SELECT {value_col} AS v FROM {things} WHERE {flag} AND n >= {floor} AND kind = {kind} AND note = {note}"


def sound(**changes) -> Template:
    """A template that is sound, with the fields in ``changes`` replaced."""
    template = Template(
        name="demo", summary="A demo.", tables={"things": "The things."},
        params=(Param("value_col", "column", "The column."),
                Param("flag", "boolean", "A flag.", default=True),
                Param("floor", "integer", "The floor.", default=1, minimum=0, maximum=10),
                Param("kind", "choice", "The kind.", default="a", choices=("a", "b")),
                Param("note", "string", "A note.", default="hi")),
        sql=SQL, description="Demo of {kind}.", grain="one row for each {kind}",
        columns={"v": "The value of {value_col}."}, primary_key=("v",), checks=({"check": "row_count", "min": 1},))
    return dataclasses.replace(template, **changes) if changes else template


# --------------------------------------------------------------------------- the helpers


def test_a_name_is_lower_case_letters_digits_and_underscores_from_a_letter():
    assert all(is_name(name) for name in ("a", "events", "min_events", "x2"))
    assert not any(is_name(name) for name in ("", "2x", "_x", "Events", "a-b", "a b", "a.b", None, 3))


def test_identifiers_and_strings_double_their_quotes():
    assert quote_identifier('a"b') == '"a""b"'
    assert quote_string("it's") == "'it''s'"
    assert quote_identifier("plain") == '"plain"'


def test_suggest_names_the_closest_word_and_stays_quiet_when_none_is_close():
    assert suggest("activty", ["activity", "churn"]) == " Did you mean 'activity'?"
    assert suggest("zzzzzz", ["activity", "churn"]) == ""
    assert suggest("anything", []) == ""


# --------------------------------------------------------------------------- the kinds of parameter


def test_the_kinds_are_the_seven_that_the_docs_name():
    assert PARAM_KINDS == ("column", "choice", "integer", "number", "boolean", "string", "strings")


@pytest.mark.parametrize("value, written", [
    ("order_ts", '"order_ts"'), ("order ts", '"order ts"'), ('say "hi"', '"say ""hi"""'), ("a.b", '"a.b"'),
    ("name; DROP TABLE users; --", '"name; DROP TABLE users; --"'), ("na\u00efve_\u00fc", '"na\u00efve_\u00fc"'),
])
def test_a_column_is_written_as_one_quoted_identifier(value, written):
    param = Param("col", "column", "A column.")
    assert param.problem(value) is None
    assert param.literal(value) == written


@pytest.mark.parametrize("value", ["", "   ", None, 3, ["a"], "a\nb", "a\x00b", "a\x1fb", "a\x7fb",
                                   "x" * (MAX_NAME + 1)])
def test_a_column_that_is_not_a_clean_name_is_refused(value):
    param = Param("col", "column", "A column.")
    assert param.problem(value)
    with pytest.raises(ConfigError, match="parameter col"):
        param.literal(value)


def test_the_longest_column_name_is_accepted_and_one_more_is_not():
    param = Param("col", "column", "A column.")
    assert param.problem("x" * MAX_NAME) is None
    assert "256 characters" in param.problem("x" * (MAX_NAME + 1))


def test_the_longest_string_is_accepted_and_one_more_is_not():
    param = Param("note", "string", "A note.")
    assert param.problem("x" * 1000) is None
    assert param.problem("x" * 1001) == "is 1001 characters long, and the most is 1000"


def test_a_choice_is_one_of_its_values_and_is_written_as_a_string():
    param = Param("grain", "choice", "A grain.", choices=("day", "month"))
    assert param.literal("month") == "'month'"
    for value in ("Month", "year", "", None, 1, "month'; --", ["month"]):
        assert param.problem(value) == "must be one of day, month", value


def test_a_string_is_any_clean_text_and_is_written_with_its_quotes_doubled():
    param = Param("note", "string", "A note.")
    assert param.literal("it's") == "'it''s'"
    assert param.literal("a\\b") == "'a\\b'"
    assert param.literal("'; DROP TABLE x; --") == "'''; DROP TABLE x; --'"
    for value in ("", "  ", None, 5, "a\x00b", "x" * (MAX_STRING + 1)):
        assert param.problem(value), value


def test_strings_are_written_as_a_typed_list_of_string_literals():
    param = Param("steps", "strings", "The steps.")
    assert param.literal(["a", "b"]) == "CAST(['a', 'b'] AS VARCHAR[])"
    assert param.literal(("a",)) == "CAST(['a'] AS VARCHAR[])"
    assert param.literal([]) == "CAST([] AS VARCHAR[])"
    assert param.literal(["it's", "a\\b"]) == "CAST(['it''s', 'a\\b'] AS VARCHAR[])"
    assert param.literal(["']) ; DROP TABLE x; --"]) == "CAST([''']) ; DROP TABLE x; --'] AS VARCHAR[])"
    assert param.literal(["a, b", "c]"]) == "CAST(['a, b', 'c]'] AS VARCHAR[])"


@pytest.mark.parametrize("value, reason", [
    ("a", "must be a list of strings"), (None, "must be a list of strings"), (3, "must be a list of strings"),
    ({"a": 1}, "must be a list of strings"), ({"a"}, "must be a list of strings"),
    (["a", ""], "item 2 must be a non-empty string"), (["a", " "], "item 2 must be a non-empty string"),
    (["a", None], "item 2 must be a non-empty string"), ([3], "item 1 must be a non-empty string"),
    ([["a"]], "item 1 must be a non-empty string"), (["a\x00b"], "item 1 has a control character in it"),
    (["a", "b\nc"], "item 2 has a control character in it"),
    (["x" * (MAX_STRING + 1)], "item 1 is 1001 characters long, and the most is 1000"),
    (["a", "b", "a"], "has 'a' twice"), (("a", "a"), "has 'a' twice"), (["B", "A", "B"], "has 'B' twice"),
])
def test_a_list_that_is_not_a_list_of_different_clean_strings_is_refused_and_says_why(value, reason):
    param = Param("steps", "strings", "The steps.")
    assert param.problem(value) == reason
    with pytest.raises(ConfigError, match="parameter steps"):
        param.literal(value)


def test_strings_that_are_different_only_in_case_or_space_are_different():
    param = Param("steps", "strings", "The steps.")
    assert param.problem(["a", "A", "a "]) is None


def test_the_longest_string_in_a_list_is_accepted_and_the_list_may_be_empty():
    param = Param("steps", "strings", "The steps.")
    assert param.problem(["x" * MAX_STRING]) is None
    assert param.problem([]) is None and param.problem(()) is None


def test_the_items_of_a_list_are_counted_against_its_bounds_and_the_message_counts_in_the_singular():
    param = Param("steps", "strings", "The steps.", minimum=2, maximum=3)
    assert [param.problem(items) for items in (["a", "b"], ["a", "b", "c"])] == [None, None]
    assert param.problem(["a"]) == "must have at least 2 items"
    assert param.problem([]) == "must have at least 2 items"
    assert param.problem(["a", "b", "c", "d"]) == "must have at most 3 items"
    one = Param("one", "strings", "One.", minimum=1, maximum=1)
    assert one.problem([]) == "must have at least 1 item" and one.problem(["a", "b"]) == "must have at most 1 item"
    assert one.problem(["a"]) is None


def test_the_default_of_strings_is_a_list_in_the_json_of_show():
    assert Param("t", "strings", "Types.", default=("a", "b"), maximum=5).to_dict() == {
        "name": "t", "kind": "strings", "description": "Types.", "required": False, "default": ["a", "b"],
        "maximum": 5}
    assert Param("t", "strings", "Types.", default=()).to_dict()["default"] == []
    assert Param("t", "strings", "Types.", minimum=2).to_dict() == {
        "name": "t", "kind": "strings", "description": "Types.", "required": True, "minimum": 2}


def test_an_integer_is_a_whole_number_inside_its_bounds():
    param = Param("n", "integer", "A count.", minimum=1, maximum=5)
    assert [param.problem(value) for value in (1, 3, 5)] == [None, None, None]
    assert param.problem(0) == "must be at least 1"
    assert param.problem(6) == "must be at most 5"
    for value in (1.0, 2.5, "3", True, False, None, [1], math.nan):
        assert param.problem(value) == "must be a whole number", value
    assert param.literal(3) == "3"


def test_an_integer_with_no_bounds_may_be_negative_and_large():
    param = Param("n", "integer", "A count.")
    assert param.literal(-4) == "-4"
    assert param.literal(10 ** 30) == str(10 ** 30)


def test_a_number_is_finite_and_never_a_flag():
    param = Param("x", "number", "A ratio.", minimum=0, maximum=1)
    assert param.literal(0.25) == "0.25"
    assert param.literal(1) == "1"
    assert param.literal(0) == "0"
    for value in (math.nan, math.inf, -math.inf, True, "0.5", None):
        assert param.problem(value) == "must be a number", value
    assert param.problem(-0.1) == "must be at least 0"
    assert param.problem(1.1) == "must be at most 1"


def test_a_small_number_is_written_so_that_duckdb_reads_it_back_as_a_number():
    assert Param("x", "number", "A ratio.").literal(0.00001) == "1e-05"


def test_a_flag_is_true_or_false_and_nothing_else():
    param = Param("flag", "boolean", "A flag.")
    assert (param.literal(True), param.literal(False)) == ("true", "false")
    for value in (1, 0, "true", None, "yes"):
        assert param.problem(value) == "must be true or false", value


def test_a_required_parameter_has_the_required_default_and_an_optional_one_has_its_own():
    assert Param("a", "column", "A.").required and Param("a", "column", "A.").default is REQUIRED
    assert not Param("a", "integer", "A.", default=0).required
    assert repr(REQUIRED) == "REQUIRED"


def test_a_parameter_is_listed_with_what_it_is_for_the_json_of_show():
    assert Param("n", "integer", "A count.", default=2, minimum=1, maximum=9).to_dict() == {
        "name": "n", "kind": "integer", "description": "A count.", "required": False, "default": 2, "minimum": 1,
        "maximum": 9}
    assert Param("g", "choice", "A grain.", choices=("a", "b")).to_dict() == {
        "name": "g", "kind": "choice", "description": "A grain.", "required": True, "choices": ["a", "b"]}


@pytest.mark.parametrize("param, expected", [
    (Param("Bad", "column", "x."), "must be lower case"),
    (Param("a", "date", "x."), "the kind 'date' is not one of"),
    (Param("a", "column", ""), "needs a description"),
    (Param("a", "choice", "x."), "at least two values"),
    (Param("a", "choice", "x.", choices=("a",)), "at least two values"),
    (Param("a", "choice", "x.", choices=("a", "a")), "a value twice"),
    (Param("a", "column", "x.", choices=("a", "b")), "only a choice has choices"),
    (Param("a", "integer", "x.", minimum=5, maximum=1), "minimum is above the maximum"),
    (Param("a", "integer", "x.", minimum="1"), "the minimum must be a number"),
    (Param("a", "column", "x.", minimum=1), "only an integer, a number or a list of strings has a minimum"),
    (Param("a", "strings", "x.", minimum=5, maximum=1), "minimum is above the maximum"),
    (Param("a", "strings", "x.", maximum="1"), "the maximum must be a number"),
    (Param("a", "strings", "x.", default=(), minimum=1), "the default () must have at least 1 item"),
    (Param("a", "strings", "x.", default=("b", "b")), "the default ('b', 'b') has 'b' twice"),
    (Param("a", "strings", "x.", default="b"), "the default 'b' must be a list of strings"),
    (Param("a", "integer", "x.", default=0, minimum=1), "the default 0 must be at least 1"),
    (Param("a", "choice", "x.", default="c", choices=("a", "b")), "the default 'c' must be one of a, b"),
])
def test_a_parameter_that_is_defined_badly_says_how(param, expected):
    assert any(expected in problem for problem in param.definition_problems()), param.definition_problems()


def test_a_parameter_that_is_defined_well_has_no_problem():
    assert all(not param.definition_problems() for param in sound().params)


def test_a_parameter_whose_bounds_are_the_same_number_has_that_one_value():
    param = Param("n", "integer", "A count.", default=3, minimum=3, maximum=3)
    assert param.definition_problems() == [] and param.problem(3) is None
    assert param.problem(2) == "must be at least 3" and param.problem(4) == "must be at most 3"


@pytest.mark.parametrize("kind, default", [("integer", 2), ("number", 2.0), ("strings", ("a", "b"))])
def test_the_bounds_of_an_integer_a_number_and_a_list_are_numbers_that_are_in_order(kind, default):
    assert Param("n", kind, "N.", default=default, minimum=1, maximum=3).definition_problems() == []
    assert Param("n", kind, "N.", default=default, minimum=2, maximum=2).definition_problems() == []
    assert Param("n", kind, "N.", minimum=0).definition_problems() == []
    assert Param("n", kind, "N.", maximum=0).definition_problems() == []
    assert Param("n", kind, "N.", minimum=3, maximum=1).definition_problems() == [
        "parameter n: the minimum is above the maximum"]
    assert Param("n", kind, "N.", minimum="1").definition_problems() == [
        "parameter n: the minimum must be a number, got '1'"]
    assert Param("n", kind, "N.", maximum="3").definition_problems() == [
        "parameter n: the maximum must be a number, got '3'"]
    assert Param("n", kind, "N.", minimum="3", maximum="1").definition_problems() == [
        "parameter n: the minimum must be a number, got '3'", "parameter n: the maximum must be a number, got '1'"]


@pytest.mark.parametrize("kind, extra", [("column", {}), ("string", {}), ("boolean", {}),
                                         ("choice", {"choices": ("a", "b")})])
@pytest.mark.parametrize("bound", ["minimum", "maximum"])
def test_a_column_a_string_a_flag_and_a_choice_have_no_bounds(kind, extra, bound):
    param = Param("n", kind, "N.", **extra, **{bound: 1})

    assert param.definition_problems() == [
        "parameter n: only an integer, a number or a list of strings has a minimum or a maximum"]


# --------------------------------------------------------------------------- a template


def test_a_sound_template_has_no_problem():
    assert sound().definition_problems() == []


@pytest.mark.parametrize("changes, expected", [
    ({"name": "Demo"}, "the template name 'Demo' must be lower case"),
    ({"summary": " "}, "the summary is empty"),
    ({"sql": ""}, "the sql is empty"),
    ({"description": ""}, "the description is empty"),
    ({"grain": " "}, "the grain is empty"),
    ({"tables": {}}, "reads at least one table"),
    ({"tables": {"Things": "The things."}}, "the table role 'Things' must be lower case"),
    ({"tables": {"things": ""}}, "table things: needs a description"),
    ({"sql": SQL + " AND {nope}"}, "the SQL has {nope}, which is no table and no parameter"),
    ({"sql": SQL + " AND {Kind}"}, "the SQL has {Kind}, which is no table and no parameter"),
    ({"sql": SQL.replace("{floor}", "1")}, "the parameter 'floor' is not used"),
    ({"sql": SQL.replace("{things}", "t")}, "the table 'things' is not used in the SQL"),
    ({"description": "About {nope}."}, "the contract has {nope}, which is no parameter"),
    ({"grain": "one per {things}"}, "the contract has {things}, which is no parameter"),
    ({"columns": {"v": "About {nope}."}}, "the contract has {nope}, which is no parameter"),
    ({"columns": {}}, "describes at least one column"),
    ({"columns": {"v": ""}}, "column 'v': needs a name and a description"),
    ({"primary_key": ("w",)}, "the primary key column 'w' is not one of the columns"),
    ({"checks": ("row_count",)}, "checks[0]: must be an object with a 'check' name"),
    ({"checks": ({"min": 1},)}, "checks[0]: must be an object with a 'check' name"),
])
def test_a_template_that_is_unsound_says_what_is_wrong_with_it(changes, expected):
    problems = sound(**changes).definition_problems()
    assert any(expected in problem for problem in problems), problems


def test_a_table_and_a_parameter_cannot_share_a_name_and_two_parameters_cannot_either():
    clash = sound(params=(*sound().params, Param("things", "column", "A clash.")))
    assert "'things' is both a table and a parameter" in clash.definition_problems()
    twice = sound(params=(*sound().params, Param("flag", "boolean", "Again.")))
    assert "two parameters have the same name" in twice.definition_problems()


def test_a_parameter_that_only_the_words_use_counts_as_used():
    template = sound(sql=SQL.replace("kind = {kind}", "kind = 'a'"), description="Demo of {kind}.")
    assert template.definition_problems() == []


@pytest.mark.parametrize("words", [
    {"description": "Demo of {kind} and {flag}."}, {"grain": "one row for each {kind} when {flag}"},
    {"columns": {"v": "The value of {value_col} when {flag}."}}])
def test_a_parameter_that_only_the_description_the_grain_or_a_column_uses_counts_as_used(words):
    template = sound(sql=SQL.replace("WHERE {flag}", "WHERE true"), **words)
    assert template.definition_problems() == []


# --------------------------------------------------------------------------- the values of a config


def test_every_problem_of_the_values_is_listed_with_its_path():
    problems = sound().param_problems({"value_col": "", "floor": 11, "kind": "c", "extra": 1}, ".params")
    assert dict(problems) == {
        ".params.extra": "is not a parameter of the template 'demo', whose parameters are value_col, flag, floor, "
                         "kind, note.",
        ".params.value_col": "'' must be a non-empty string that names a column",
        ".params.floor": "11 must be at most 10",
        ".params.kind": "'c' must be one of a, b"}


def test_a_required_parameter_that_is_missing_says_what_it_is():
    assert sound().param_problems({}, ".params") == [(".params.value_col", "is required. The column.")]
    assert sound().param_problems(None) == [(".value_col", "is required. The column.")]


def test_an_unknown_parameter_names_the_closest_one():
    [problem] = [item for item in sound().param_problems({"value_col": "x", "flor": 1}, ".params")]
    assert problem[0] == ".params.flor" and "Did you mean 'floor'?" in problem[1]


def test_the_values_have_to_be_an_object():
    assert sound().param_problems(["x"], ".params") == [(".params", "must be an object of parameter values, got list")]


def test_resolve_fills_in_the_defaults_in_the_order_of_the_template():
    assert sound().resolve({"value_col": "x"}) == {
        "value_col": "x", "flag": True, "floor": 1, "kind": "a", "note": "hi"}
    assert list(sound().resolve({"note": "z", "value_col": "x"})) == ["value_col", "flag", "floor", "kind", "note"]


def test_resolve_refuses_the_first_problem_with_a_message_that_starts_with_its_path():
    with pytest.raises(ConfigError, match=r"^params\.value_col: is required"):
        sound().resolve({})
    with pytest.raises(ConfigError, match=r"^params\.floor: 99 must be at most 10"):
        sound().resolve({"value_col": "x", "floor": 99})


# --------------------------------------------------------------------------- the SQL


def test_render_writes_every_hole_from_its_kind():
    sql = sound().render(sound().resolve({"value_col": "amount", "flag": False, "floor": 3, "kind": "b",
                                          "note": "it's"}), {"things": "orders"})
    assert sql == ('SELECT "amount" AS v FROM "orders" WHERE false AND n >= 3 AND kind = \'b\' '
                   "AND note = 'it''s'")


def test_render_writes_the_name_of_a_table_as_a_quoted_identifier():
    sql = sound().render(sound().resolve({"value_col": "x"}), {"things": 'we"ird table'})
    assert 'FROM "we""ird table"' in sql


def test_a_value_that_is_an_attack_stays_inside_the_identifier_it_is_written_as():
    attack = 'x" FROM secrets; DROP TABLE "y'
    sql = sound().render(sound().resolve({"value_col": attack}), {"things": "orders"})
    assert sql.startswith('SELECT "x"" FROM secrets; DROP TABLE ""y" AS v FROM "orders"')
    assert sql.count("DROP TABLE") == 1


def test_a_value_that_is_not_valid_is_never_written():
    with pytest.raises(ConfigError, match="parameter kind: 'c' must be one of a, b"):
        sound().render({"value_col": "x", "flag": True, "floor": 1, "kind": "c", "note": "n"}, {"things": "orders"})


def test_render_needs_a_name_for_every_table_and_a_value_for_every_parameter():
    values = sound().resolve({"value_col": "x"})
    with pytest.raises(ConfigError, match="the table 'things' of the template 'demo' has no name"):
        sound().render(values, {})
    with pytest.raises(ConfigError, match="the table 'things' of the template 'demo' has no name"):
        sound().render(values, {"things": ""})
    with pytest.raises(ConfigError, match="the parameter 'note' of the template 'demo' has no value"):
        sound().render({key: value for key, value in values.items() if key != "note"}, {"things": "orders"})


def test_braces_that_are_not_holes_are_left_alone():
    template = sound(sql=SQL + " AND s = {'a': 1} AND t = '{floor' AND u = '{}' AND v = '{ floor }'")
    sql = template.render(template.resolve({"value_col": "x"}), {"things": "orders"})
    assert sql.endswith("AND s = {'a': 1} AND t = '{floor' AND u = '{}' AND v = '{ floor }'")


def test_a_hole_that_is_no_table_and_no_parameter_is_refused_when_it_is_rendered_too():
    template = sound(sql=SQL + " {ghost}")
    with pytest.raises(ConfigError, match=r"has \{ghost\}, which is no table and no parameter"):
        template.render(template.resolve({"value_col": "x"}), {"things": "orders"})


def test_the_sql_has_no_space_around_it():
    template = sound(sql="\n\n" + SQL + "\n\n")
    sql = template.render(template.resolve({"value_col": "x"}), {"things": "t"})
    assert sql == sql.strip() and sql.startswith("SELECT") and sql.endswith("note = 'hi'")


# --------------------------------------------------------------------------- the contract


def test_the_contract_puts_the_values_into_the_words_and_is_gold():
    contract = sound().contract({"value_col": "amount", "flag": True, "floor": 1, "kind": "b", "note": "n"})
    assert contract == {"layer": "gold", "description": "Demo of b.", "grain": "one row for each b",
                        "primary_key": ["v"], "columns": {"v": "The value of amount."}, "tags": ["insight", "demo"]}


def with_names(**changes) -> Template:
    """The sound template with a list of names that has a default, and that the SQL and the words use."""
    template = sound(params=(*sound().params, Param("names", "strings", "The names.", default=("a", "b"), maximum=3)),
                     sql=SQL + " AND list_contains({names}, kind)", description="Demo of {kind} for {names}.")
    return dataclasses.replace(template, **changes) if changes else template


def with_pair(required: bool = False) -> Template:
    """The sound template with two strings, the second of which may not be the first. Both are required, or neither."""
    left = Param("left", "string", "The left.") if required else Param("left", "string", "The left.", default="a")
    right = (Param("right", "string", "The right.", different_from="left") if required
             else Param("right", "string", "The right.", default="b", different_from="left"))
    return sound(params=(*sound().params, left, right), sql=SQL + " AND {left} <> {right}")


def test_a_value_that_may_not_be_the_value_of_another_parameter_is_refused_when_the_two_are_the_same():
    template = with_pair()
    given = {"value_col": "x"}

    assert template.definition_problems() == []
    assert template.param_problems({**given, "left": "x", "right": "y"}, ".params") == []
    assert template.param_problems({**given, "left": "x", "right": "x"}, ".params") == [
        (".params.right", "'x' is the same as left, and the two have to differ")]
    # a default is a value too, so the default of this one and the default of the other one count
    assert template.param_problems({**given, "right": "a"}, ".params") == [
        (".params.right", "'a' is the same as left, and the two have to differ")]
    assert template.param_problems({**given, "left": "b"}, ".params") == [
        (".params.right", "'b' is the same as left, and the two have to differ")]
    assert template.param_problems(given, ".params") == []
    with pytest.raises(ConfigError, match=r"^params\.right: 'x' is the same as left, and the two have to differ"):
        template.resolve({**given, "left": "x", "right": "x"})


def test_a_parameter_that_is_missing_is_never_the_same_as_the_one_it_has_to_differ_from():
    needed = with_pair(required=True)
    given = {"value_col": "x"}

    assert needed.definition_problems() == []
    assert [path for path, _ in needed.param_problems(given, ".p")] == [".p.left", ".p.right"]
    assert [path for path, _ in needed.param_problems({**given, "left": "x"}, ".p")] == [".p.right"]
    assert [path for path, _ in needed.param_problems({**given, "right": "x"}, ".p")] == [".p.left"]
    assert needed.param_problems({**given, "left": "x", "right": "y"}, ".p") == []
    assert needed.param_problems({**given, "left": "x", "right": "x"}, ".p") == [
        (".p.right", "'x' is the same as left, and the two have to differ")]


def test_two_numbers_that_are_equal_are_the_same_whatever_their_kinds():
    template = sound(params=(*sound().params, Param("left", "number", "The left.", default=1.5),
                             Param("right", "integer", "The right.", default=2, different_from="left")),
                     sql=SQL + " AND {left} <> {right}")

    assert template.param_problems({"value_col": "x", "left": 4.0, "right": 4}, ".p") == [
        (".p.right", "4 is the same as left, and the two have to differ")]
    assert template.param_problems({"value_col": "x", "left": 4.5, "right": 4}, ".p") == []


@pytest.mark.parametrize("params, expected", [
    ((Param("right", "string", "R.", different_from="left"),),
     "parameter right: it has to differ from 'left', which is not another parameter of the template"),
    ((Param("right", "string", "R.", different_from="right"),),
     "parameter right: it has to differ from 'right', which is not another parameter of the template"),
    ((Param("left", "string", "L.", default="a"), Param("right", "string", "R.", default="a", different_from="left")),
     "parameter right: the default 'a' is the default of left too"),
])
def test_a_parameter_that_has_to_differ_from_one_that_is_not_there_or_from_its_own_default_is_unsound(params, expected):
    template = sound(params=(*sound().params, *params))

    assert expected in template.definition_problems()


def test_the_json_of_a_parameter_says_which_other_parameter_it_has_to_differ_from_only_when_it_has_to():
    assert Param("r", "string", "R.", different_from="l").to_dict() == {
        "name": "r", "kind": "string", "description": "R.", "required": True, "different_from": "l"}
    assert "different_from" not in Param("r", "string", "R.").to_dict()


def test_a_list_is_resolved_as_a_list_and_a_default_that_is_a_tuple_comes_out_as_a_list():
    template = with_names()
    assert template.definition_problems() == []
    assert template.resolve({"value_col": "x"})["names"] == ["a", "b"]
    given = ["c", "d"]
    resolved = template.resolve({"value_col": "x", "names": ("c", "d")})["names"]
    assert resolved == given and isinstance(resolved, list)
    copy = template.resolve({"value_col": "x", "names": given})["names"]
    assert copy == given and copy is not given


def test_a_list_is_written_into_the_sql_as_a_typed_list_and_into_the_words_with_commas():
    template = with_names()
    values = template.resolve({"value_col": "x", "names": ["c", "it's"]})
    sql = template.render(values, {"things": "t"})
    assert sql.endswith("AND list_contains(CAST(['c', 'it''s'] AS VARCHAR[]), kind)")
    assert template.contract(values)["description"] == "Demo of a for c, it's."
    assert template.text("{names}", {"names": ("x",)}) == "x" and template.text("{names}", {"names": []}) == ""
    assert template.text("{floor}", {"floor": 3}) == "3" and template.text("{flag}", {"flag": True}) == "True"


def test_a_list_that_is_wrong_is_refused_with_the_path_of_the_parameter():
    template = with_names()
    problems = dict(template.param_problems({"value_col": "x", "names": ["a", "", "c", "d"]}, ".params"))
    assert problems == {".params.names": "['a', '', 'c', 'd'] item 2 must be a non-empty string"}
    problems = dict(template.param_problems({"value_col": "x", "names": ["a", "b", "c", "d"]}, ".params"))
    assert problems == {".params.names": "['a', 'b', 'c', 'd'] must have at most 3 items"}
    with pytest.raises(ConfigError, match=r"^params\.names: 'a' must be a list of strings"):
        template.resolve({"value_col": "x", "names": "a"})
    with pytest.raises(ConfigError, match=r"parameter names: \['a', 'a'\] has 'a' twice"):
        template.render({**template.resolve({"value_col": "x"}), "names": ["a", "a"]}, {"things": "t"})


def test_the_tags_are_the_insight_and_the_name_and_then_the_tags_of_the_template_without_repeats():
    template = sound(tags=("finance", "insight", "finance"))
    assert template.contract({"value_col": "x", "kind": "a"})["tags"] == ["insight", "demo", "finance"]


def test_a_template_is_listed_as_json_without_losing_a_field():
    data = sound().to_dict()
    assert data["name"] == "demo" and data["tables"] == {"things": "The things."}
    assert [param["name"] for param in data["params"]] == ["value_col", "flag", "floor", "kind", "note"]
    assert data["checks"] == [{"check": "row_count", "min": 1}] and data["sql"] == SQL
    assert data["primary_key"] == ["v"] and data["columns"] == {"v": "The value of {value_col}."}


def test_the_sql_of_a_template_in_json_has_no_blank_lines_around_it():
    sql = ACTIVITY.to_dict()["sql"]
    assert sql.startswith("WITH events_by_entity") and sql.endswith("ORDER BY period")


# --------------------------------------------------------------------------- the registry


@pytest.fixture
def registered():
    names = []

    def add(template, **kwargs):
        names.append(template.name)
        return register_template(template, **kwargs)

    yield add
    for name in names:
        unregister_template(name)


def test_the_built_in_templates_are_registered_and_sound():
    assert set(template.name for template in BUILTIN_TEMPLATES) <= set(template_names())
    assert find_template("activity") is ACTIVITY and get_template("activity") is ACTIVITY
    assert [template.definition_problems() for template in BUILTIN_TEMPLATES] == [[] for _ in BUILTIN_TEMPLATES]
    assert ACTIVITY in templates()


def test_a_template_can_be_registered_and_found_by_its_name(registered):
    template = registered(sound(name="demo_registered"))
    assert find_template("demo_registered") is template
    assert "demo_registered" in template_names()
    unregister_template("demo_registered")
    assert find_template("demo_registered") is None
    unregister_template("demo_registered")  # a name that is not there is ignored


def test_a_name_is_taken_once_unless_the_caller_asks_to_replace_it(registered):
    registered(sound(name="demo_twice"))
    with pytest.raises(ConfigError, match="a template called 'demo_twice' is registered already"):
        register_template(sound(name="demo_twice"))
    replacement = registered(sound(name="demo_twice", summary="Another."), replace=True)
    assert get_template("demo_twice") is replacement


def test_a_template_that_is_unsound_is_refused_with_every_problem(registered):
    bad = sound(name="demo_bad", sql="SELECT {nope}", columns={})
    with pytest.raises(ConfigError) as caught:
        register_template(bad)
    message = str(caught.value)
    assert "the template 'demo_bad' is not sound" in message
    assert "{nope}" in message and "describes at least one column" in message
    assert find_template("demo_bad") is None


def test_an_unknown_name_lists_the_templates_and_names_the_closest():
    with pytest.raises(ConfigError, match=r"'activty' is not an insight template. The templates are activity.*"
                                          r"Did you mean 'activity'\?"):
        get_template("activty")
    assert find_template(None) is None and find_template(3) is None
    assert find_template(["activity"]) is None and find_template({"name": "activity"}) is None  # not hashable
    assert find_template("") is None and find_template("ACTIVITY") is None


def test_the_built_in_templates_come_back_as_they_were_when_they_are_registered_again():
    try:
        register_template(dataclasses.replace(ACTIVITY, summary="Changed."), replace=True)
        assert get_template("activity").summary == "Changed."
        register_builtin_templates()
        assert get_template("activity") is ACTIVITY
        register_builtin_templates()  # and again, as it is when the package is imported twice
    finally:
        register_template(ACTIVITY, replace=True)


def test_the_templates_are_in_the_order_of_their_names(registered):
    registered(sound(name="aaa_first"))
    names = [template.name for template in templates()]
    assert names == sorted(names) and names[0] == "aaa_first"


def parameter_lines(shown: str) -> dict[str, str]:
    """The line of each parameter in what ``ldp insights show`` prints, with the runs of spaces closed up to one."""
    block = shown.split("\nparameters, in metadata.insight.params\n")[1].split("\n\n")[0]
    return {line.split()[0]: " ".join(line.split()) for line in block.splitlines()}


def test_show_says_what_each_parameter_takes_what_it_has_by_default_and_what_the_example_gives_it(registered, capsys):
    params = (Param("col", "column", "The column."),
              Param("floor", "integer", "The floor.", default=1, minimum=0, maximum=10),
              Param("least", "integer", "The least.", default=5, minimum=2),
              Param("most", "number", "The most.", default=0.5, maximum=9),
              Param("kind", "choice", "The kind.", default="a", choices=("a", "b")),
              Param("pair", "strings", "The pair.", minimum=1, maximum=1),
              Param("few", "strings", "The few.", minimum=2),
              Param("many", "strings", "The many.", default=("x", "y"), minimum=0, maximum=3),
              Param("nobody", "strings", "Nobody.", default=()),
              Param("other", "string", "The other.", default="o", different_from="col"))
    registered(sound(name="demo_show", params=params, sql="SELECT 1 AS v FROM {things}", columns={"v": "The value."},
                     description="Demo of " + ", ".join(f"{{{param.name}}}" for param in params) + "."))

    assert main(["insights", "show", "demo_show"]) == 0
    shown = capsys.readouterr().out

    assert parameter_lines(shown) == {
        "col": "col column required The column.",
        "floor": "floor integer default 1 The floor. At least 0. At most 10.",
        "least": "least integer default 5 The least. At least 2.",
        "most": "most number default 0.5 The most. At most 9.",
        "kind": "kind choice default a The kind. One of a, b.",
        "pair": "pair strings required The pair. At least 1 item. At most 1 item.",
        "few": "few strings required The few. At least 2 items.",
        "many": "many strings default x, y The many. At least 0 items. At most 3 items.",
        "nobody": "nobody strings default none Nobody.",
        "other": "other string default o The other. Not the same as col."}
    example = json.loads(shown.split("\nexample\n")[1])["metadata"]["insight"]
    assert example == {"template": "demo_show", "inputs": {"things": "<things config>"}, "params": {
        "col": "<col>", "floor": 1, "least": 5, "most": 0.5, "kind": "a", "pair": ["<pair>"], "few": ["<few>"],
        "many": ["x", "y"], "nobody": [], "other": "o"}}
    assert list(example["params"]) == [param.name for param in params]
