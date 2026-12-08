"""``metadata.insight``: checking the block, expanding it into a source, and what the rest of the library does with it.

An insight config has no source. :func:`~local_data_platform.insights.expand_metadata` makes one, a ``DUCKDB`` source
with ``inputs`` and the SQL of the template, and puts the contract and the checks of the template under the ``docs`` and
the ``quality`` of the config. These tests read the config files that the inputs name, and nothing else, so they need
no DuckDB.
"""

import copy
import dataclasses
import json
from pathlib import Path

import pytest

from local_data_platform import Config
from local_data_platform.cli import main
from local_data_platform.exceptions import ConfigError
from local_data_platform.insights import (
    Param, Template, block_problems, contract_metadata, contract_of, expand_metadata, get_template, is_expanded,
    register_template, unregister_template)
from local_data_platform.insights.builtin import ACTIVITY
from local_data_platform.spec import canonical_spec, json_schema, plan, spec_hash, validate_spec

CATALOG = {"identifier": "gold", "warehouse_path": "warehouse"}
PARAMS = {"entity": "customer_id", "time": "order_ts", "grain": "month"}


def write(path: Path, content) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content if isinstance(content, str) else json.dumps(content, indent=2))
    return path


def table_config(root: Path, name: str = "orders", file: str | None = None) -> Path:
    """A dataset config that writes the Iceberg table ``raw.<name>``. Only its target is read by an insight."""
    catalog = {"identifier": "raw", "warehouse_path": "../warehouse"}
    return write(root / "config" / (file or f"{name}.json"), {"identifier": name, "who": "ops", "metadata": {
        "source": {"name": name, "format": "CSV", "path": f"../landing/{name}.csv"},
        "target": {"name": name, "format": "ICEBERG", "catalog": catalog}}})


def spec(**changes) -> dict:
    """The raw spec of an insight config, which sits in ``insights/`` next to ``config/``."""
    data = {"identifier": "monthly_activity", "who": "customer insights", "metadata": {
        "insight": {"template": "activity", "inputs": {"events": "../config/orders.json"}, "params": dict(PARAMS)},
        "target": {"name": "monthly_activity", "format": "ICEBERG", "catalog": {**CATALOG, "warehouse_path": "../wh"}}}}
    for key, value in changes.items():
        if key == "metadata":
            data["metadata"].update(value)
        else:
            data[key] = value
    return data


@pytest.fixture
def root(tmp_path):
    table_config(tmp_path)
    return tmp_path


@pytest.fixture
def base(root):
    return root / "insights"


PAIR_SQL = "SELECT l.k, r.v FROM {left_t} AS l JOIN {right_t} AS r USING (k) WHERE r.v >= {floor}"


@pytest.fixture
def pairs():
    template = register_template(Template(
        name="pairs", summary="Two tables joined.", tables={"left_t": "The left table.", "right_t": "The right table."},
        params=(Param("floor", "integer", "The least value.", default=0),), sql=PAIR_SQL,
        description="Keys with a value of {floor} or more.", grain="one row for each key",
        columns={"k": "The key.", "v": "The value."}, primary_key=("k",)))
    yield template
    unregister_template("pairs")


# --------------------------------------------------------------------------- the block


def problems(block):
    return dict(block_problems(block))


def test_a_block_that_is_sound_has_no_problem():
    assert block_problems({"template": "activity", "inputs": {"events": "x.json"}, "params": PARAMS}) == []


def test_the_parameters_may_be_left_out_when_every_one_has_a_default(pairs):
    assert block_problems({"template": "pairs", "inputs": {"left_t": "a.json", "right_t": "b.json"}}) == []


def test_a_block_that_is_not_an_object_says_what_it_should_be():
    assert problems("activity") == {"": "must be an object with 'template', 'inputs' and 'params', got str"}
    assert problems(None) == {"": "must be an object with 'template', 'inputs' and 'params', got NoneType"}


def test_a_key_that_is_not_one_of_the_three_is_named():
    found = problems({"template": "activity", "inputs": {"events": "x.json"}, "params": PARAMS, "sql": "select 1"})
    assert found == {"": "has unknown keys ['sql']; allowed: ['template', 'inputs', 'params']"}


def test_the_template_is_required_and_has_to_be_registered():
    assert "is required and names the template. The templates are activity" in problems({})[".template"]
    assert "is required" in problems({"template": 3})[".template"]
    assert "is required" in problems({"template": "  "})[".template"]
    unknown = problems({"template": "activty", "inputs": {}, "params": {}})[".template"]
    assert "'activty' is not an insight template" in unknown and "Did you mean 'activity'?" in unknown


def test_a_block_with_no_known_template_reports_nothing_else():
    assert list(problems({"template": "nope", "inputs": 3, "params": 3})) == [".template"]


def test_the_inputs_are_required_and_have_to_map_every_table_to_a_path():
    assert "is required. It maps each table of the template, events, to the path" in problems(
        {"template": "activity", "params": PARAMS})[".inputs"]
    assert problems({"template": "activity", "params": PARAMS, "inputs": ["x.json"]})[".inputs"].startswith(
        "must be an object that maps events to the path of a dataset config, got list")
    assert problems({"template": "activity", "params": PARAMS, "inputs": {}}) == {
        ".inputs.events": "is required. It is the dataset config that writes The table of events, one row for each "
                          "event, such as the orders of a restaurant or the clicks of an app."}
    for bad in ("", "  ", 3, None, ["x.json"]):
        assert problems({"template": "activity", "params": PARAMS, "inputs": {"events": bad}}) == {
            ".inputs.events": f"must be the path of a dataset config, got {bad!r}"}, bad


def test_a_table_that_the_template_does_not_have_is_named_with_the_closest_one():
    found = problems({"template": "activity", "params": PARAMS, "inputs": {"events": "x.json", "event": "y.json"}})
    assert list(found) == [".inputs.event"]
    assert "is not a table of the template 'activity', whose tables are events. Did you mean 'events'?" in found[
        ".inputs.event"]


def test_two_tables_cannot_be_the_same_config(pairs):
    found = problems({"template": "pairs", "inputs": {"left_t": "a.json", "right_t": "a.json"}})
    assert found == {".inputs.right_t": "is the same config as .inputs.left_t, and a config writes one table"}


def test_the_parameters_are_checked_with_their_path_under_the_block():
    found = problems({"template": "activity", "inputs": {"events": "x.json"},
                      "params": {"entity": "", "grain": "hour", "min_events": 0, "extra": 1}})
    assert set(found) == {".params.entity", ".params.time", ".params.grain", ".params.min_events", ".params.extra"}
    assert found[".params.grain"] == "'hour' must be one of day, week, month, quarter, year"
    assert found[".params.time"].startswith("is required. The timestamp or date column of an event")


# --------------------------------------------------------------------------- expanding


def test_a_config_with_no_insight_is_returned_as_it_is(base):
    metadata = {"source": {"name": "x", "format": "CSV", "path": "x.csv"}, "target": {"name": "y"}}
    assert expand_metadata(metadata, base_dir=base) is metadata
    assert expand_metadata("not a mapping") == "not a mapping"


def test_an_insight_and_a_source_cannot_go_together(base):
    metadata = spec()["metadata"]
    metadata["source"] = {"name": "x", "format": "CSV", "path": "x.csv"}
    with pytest.raises(ConfigError, match="metadata.source: an insight makes its own source"):
        expand_metadata(metadata, base_dir=base)


def test_the_source_is_a_duckdb_source_over_the_input_with_the_sql_of_the_template(base):
    expanded = expand_metadata(spec()["metadata"], base_dir=base)

    assert "insight" not in expanded and is_expanded(expanded)
    source = expanded["source"]
    assert source["name"] == "monthly_activity" and source["format"] == "DUCKDB"
    assert source["inputs"] == ["../config/orders.json"]
    assert "sql" in source and "query_file" not in source and "path" not in source
    assert source["sql"] == ACTIVITY.render(ACTIVITY.resolve(PARAMS), {"events": "orders"})
    assert 'FROM "orders"' in source["sql"] and "date_trunc('month', \"order_ts\")" in source["sql"]
    assert source["insight"] == {"template": "activity", "inputs": {"events": "../config/orders.json"},
                                 "params": {**PARAMS, "min_events": 1}}


def test_the_name_of_the_table_is_the_one_that_the_input_config_writes_and_not_its_file_name(root, base):
    table_config(root, name="orders", file="raw_orders_v2.json")
    metadata = spec()["metadata"]
    metadata["insight"]["inputs"] = {"events": "../config/raw_orders_v2.json"}

    assert 'FROM "orders"' in expand_metadata(metadata, base_dir=base)["source"]["sql"]


def test_a_table_name_with_a_quote_in_it_is_written_as_one_identifier(root, base):
    table_config(root, name='od"d')
    metadata = spec()["metadata"]
    metadata["insight"]["inputs"] = {"events": "../config/od\"d.json"}
    assert 'FROM "od""d"' in expand_metadata(metadata, base_dir=base)["source"]["sql"]


def test_the_inputs_are_listed_in_the_order_of_the_tables_of_the_template_not_of_the_config(root, base, pairs):
    table_config(root, name="alpha")
    table_config(root, name="beta")
    metadata = {"insight": {"template": "pairs", "inputs": {"right_t": "../config/alpha.json",
                                                            "left_t": "../config/beta.json"}},
                "target": {"name": "joined", "format": "ICEBERG", "catalog": CATALOG}}

    source = expand_metadata(metadata, base_dir=base)["source"]

    assert source["inputs"] == ["../config/beta.json", "../config/alpha.json"]
    assert 'FROM "beta" AS l JOIN "alpha" AS r' in source["sql"]
    assert list(source["insight"]["inputs"]) == ["left_t", "right_t"]


def test_paths_resolve_against_the_folder_given_and_absolute_paths_work_anywhere(root, tmp_path_factory):
    elsewhere = tmp_path_factory.mktemp("elsewhere")
    metadata = spec()["metadata"]
    metadata["insight"]["inputs"] = {"events": str(root / "config" / "orders.json")}
    assert 'FROM "orders"' in expand_metadata(metadata, base_dir=elsewhere)["source"]["sql"]


def test_with_no_folder_paths_resolve_against_the_working_folder(root, monkeypatch):
    monkeypatch.chdir(root)
    metadata = spec()["metadata"]
    metadata["insight"]["inputs"] = {"events": "config/orders.json"}
    assert 'FROM "orders"' in expand_metadata(metadata)["source"]["sql"]


def test_the_source_takes_the_name_of_the_target_and_the_template_name_when_there_is_none(base):
    metadata = spec()["metadata"]
    del metadata["target"]["name"]
    assert expand_metadata(metadata, base_dir=base)["source"]["name"] == "activity"
    metadata["target"] = "not an object"
    assert expand_metadata(metadata, base_dir=base)["target"] == "not an object"


def test_a_target_with_no_write_mode_replaces_its_table_and_one_that_says_otherwise_is_kept(base):
    metadata = spec()["metadata"]
    assert expand_metadata(metadata, base_dir=base)["target"]["write_mode"] == "overwrite"
    assert "write_mode" not in metadata["target"]  # the config that was given is not changed
    metadata["target"]["write_mode"] = "append"
    assert expand_metadata(metadata, base_dir=base)["target"]["write_mode"] == "append"


def test_expanding_changes_nothing_in_the_config_that_was_given(base):
    metadata = spec()["metadata"]
    before = copy.deepcopy(metadata)
    expand_metadata(metadata, base_dir=base)
    assert metadata == before


def test_the_other_keys_of_the_metadata_come_through(base):
    metadata = spec()["metadata"]
    metadata.update({"schedule": "@daily", "sla": {"freshness": {"max_age_hours": 30}},
                     "observability": {"sinks": ["jsonl"]}})
    expanded = expand_metadata(metadata, base_dir=base)
    assert (expanded["schedule"], expanded["sla"], expanded["observability"]) == (
        "@daily", {"freshness": {"max_age_hours": 30}}, {"sinks": ["jsonl"]})


@pytest.mark.parametrize("change, message", [
    (lambda m: m["insight"]["params"].update(grain="hour"), "metadata.insight.params.grain: 'hour' must be one of"),
    (lambda m: m["insight"].update(template="nope"), "metadata.insight.template: 'nope' is not an insight template"),
    (lambda m: m["insight"]["inputs"].clear(), "metadata.insight.inputs.events: is required"),
    (lambda m: m["insight"].update(extra=1), "metadata.insight: has unknown keys ['extra']"),
    (lambda m: m.update(insight="x"), "metadata.insight: must be an object"),
])
def test_an_insight_that_is_not_valid_is_refused_with_the_path_of_the_first_problem(base, change, message):
    metadata = spec()["metadata"]
    change(metadata)
    with pytest.raises(ConfigError) as caught:
        expand_metadata(metadata, base_dir=base)
    assert str(caught.value).startswith(message)


def test_an_input_config_that_is_not_there_is_named(base):
    metadata = spec()["metadata"]
    metadata["insight"]["inputs"]["events"] = "../config/missing.json"
    with pytest.raises(ConfigError, match=r"metadata.insight.inputs.events: the config file .*missing.json does not "
                                          r"exist"):
        expand_metadata(metadata, base_dir=base)


@pytest.mark.parametrize("content, message", [
    ("{not json", "cannot be read as a dataset config"),
    ("[1, 2]", "has no metadata.target.name"),
    ('{"metadata": 3}', "has no metadata.target.name"),
    ('{"metadata": {"target": 3}}', "has no metadata.target.name"),
    ('{"metadata": {"target": {"format": "ICEBERG"}}}', "has no metadata.target.name"),
    ('{"metadata": {"target": {"name": ""}}}', "has no metadata.target.name"),
    ('{"metadata": {"target": {"name": 7}}}', "has no metadata.target.name"),
])
def test_an_input_config_that_has_no_table_to_read_is_refused(root, base, content, message):
    write(root / "config" / "odd.json", content)
    metadata = spec()["metadata"]
    metadata["insight"]["inputs"]["events"] = "../config/odd.json"
    with pytest.raises(ConfigError, match=f"metadata.insight.inputs.events: .*{message}"):
        expand_metadata(metadata, base_dir=base)


def test_an_input_that_is_itself_an_insight_is_read_for_its_target_only(root, base):
    write(root / "config" / "first.json", spec(identifier="first", metadata={
        "target": {"name": "first_table", "format": "ICEBERG", "catalog": CATALOG}}))
    metadata = spec()["metadata"]
    metadata["insight"]["inputs"]["events"] = "../config/first.json"
    assert 'FROM "first_table"' in expand_metadata(metadata, base_dir=base)["source"]["sql"]


# --------------------------------------------------------------------------- the contract


def contract(docs=None, quality=None, params=None):
    return contract_of(ACTIVITY, ACTIVITY.resolve({**PARAMS, **(params or {})}), docs, quality)


def test_a_config_with_no_docs_and_no_quality_gets_the_contract_and_the_checks_of_the_template():
    docs, quality = contract()
    assert docs == ACTIVITY.contract(ACTIVITY.resolve(PARAMS))
    assert docs["layer"] == "gold" and docs["grain"] == "one row for each month that has an event"
    assert docs["columns"]["period"] == "The first day of the month."
    assert quality == {"on_failure": "fail", "checks": [dict(check) for check in ACTIVITY.checks]}


def test_the_words_of_the_contract_follow_the_parameters():
    docs, _ = contract(params={"grain": "week", "min_events": 3})
    assert docs["description"].startswith("Events and active entities for each week.")
    assert "3 or more events" in docs["description"]
    assert docs["columns"]["active_entities"] == "How many entities had 3 or more events in the week."


def test_a_config_changes_the_words_of_the_contract_and_keeps_the_rest():
    docs, _ = contract(docs={"description": "Our own.", "owner": "growth", "refresh": "daily",
                             "columns": {"period": "The month."}, "tags": ["growth", "insight"]})
    assert docs["description"] == "Our own." and docs["owner"] == "growth" and docs["refresh"] == "daily"
    assert docs["columns"]["period"] == "The month." and docs["columns"]["events"].startswith("How many events")
    assert docs["layer"] == "gold" and docs["grain"].startswith("one row for each month")
    assert docs["tags"] == ["insight", "activity", "growth"]


def test_a_config_may_describe_a_column_that_it_adds_and_the_check_of_the_contract_finds_one_that_is_not_there():
    docs, _ = contract(docs={"columns": {"extra": "Not a column of the table."}})
    assert docs["columns"]["extra"] == "Not a column of the table."


def test_a_config_may_move_the_table_to_another_layer():
    docs, _ = contract(docs={"layer": "silver"})
    assert docs["layer"] == "silver"


@pytest.mark.parametrize("docs", ["words", 5, ["a"]])
def test_docs_that_are_not_an_object_are_left_as_they_are_for_the_check_of_the_block_to_report(docs):
    assert contract(docs=docs)[0] == docs


def test_columns_and_tags_of_the_wrong_type_are_left_as_they_are():
    docs, _ = contract(docs={"columns": "x", "tags": "y"})
    assert docs["columns"] == "x" and docs["tags"] == "y"


def test_the_checks_of_a_list_come_after_those_of_the_template_and_fail_by_default():
    extra = {"check": "range", "column": "events", "max": 100000}
    _, quality = contract(quality=[extra])
    assert quality["on_failure"] == "fail" and quality["checks"] == [*map(dict, ACTIVITY.checks), extra]


def test_an_object_keeps_its_own_keys_and_its_on_failure():
    extra = {"check": "range", "column": "events", "max": 1}
    _, quality = contract(quality={"on_failure": "warn", "checks": [extra], "note": "kept"})
    assert quality["on_failure"] == "warn" and quality["note"] == "kept"
    assert quality["checks"][-1] == extra and len(quality["checks"]) == len(ACTIVITY.checks) + 1
    assert contract(quality={})[1] == {"on_failure": "fail", "checks": [dict(check) for check in ACTIVITY.checks]}


def test_checks_of_the_wrong_type_are_left_for_the_check_of_the_block_to_report():
    assert contract(quality={"checks": "x"})[1]["checks"] == "x"
    assert contract(quality="x")[1] == "x"


def test_the_checks_of_the_template_are_copies_that_a_config_cannot_change():
    _, quality = contract()
    quality["checks"][0]["min"] = 99
    assert ACTIVITY.checks[0]["min"] == 1


def test_contract_metadata_gives_the_contract_without_reading_a_file(tmp_path):
    metadata = spec()["metadata"]  # its input config is not there
    merged = contract_metadata(metadata)
    assert merged["docs"]["layer"] == "gold" and len(merged["quality"]["checks"]) == len(ACTIVITY.checks)
    assert "insight" in merged and "source" not in merged


def test_contract_metadata_leaves_alone_what_it_cannot_make_a_contract_of():
    plain = {"source": {"name": "x"}, "target": {"name": "y"}}
    assert contract_metadata(plain) is plain
    for insight in ("x", {"template": "nope"}, {"template": "activity", "params": {"entity": 3}},
                    {"template": ["activity"]}, {"template": {"name": "activity"}}, {"template": None}):
        metadata = {"insight": insight, "target": {"name": "y"}}
        assert contract_metadata(metadata) is metadata
    assert contract_metadata("x") == "x"


# --------------------------------------------------------------------------- a config


def test_a_config_from_a_dict_is_expanded_and_runs_as_any_config_does(base):
    config = Config.from_dict(spec(), base_dir=base)

    assert is_expanded(config.metadata) and "insight" not in config.metadata
    assert config.source["format"] == "DUCKDB" and config.target["write_mode"] == "overwrite"
    assert config.docs.gold and config.docs.owner == "customer insights"
    assert config.docs.primary_key == ("period",) and set(config.docs.columns) == set(ACTIVITY.columns)
    assert [check["check"] for check in config.quality["checks"]] == [check["check"] for check in ACTIVITY.checks]


def test_a_config_from_a_file_is_expanded_and_remembers_its_file(base):
    path = write(base / "monthly_activity.json", spec())
    config = Config.from_json(path)
    assert config.source_path == path and config.source["inputs"] == ["../config/orders.json"]


def test_a_config_that_names_its_kind_and_version_is_expanded_too(base):
    config = Config.from_dict({**spec(), "apiVersion": "ldp/v1", "kind": "Pipeline"}, base_dir=base)
    assert config.source["insight"]["template"] == "activity"


def test_a_config_that_is_not_valid_is_refused_when_it_is_loaded(base):
    bad = spec()
    bad["metadata"]["insight"]["params"]["grain"] = "hour"
    with pytest.raises(ConfigError, match="metadata.insight.params.grain"):
        Config.from_dict(bad, base_dir=base)
    missing = spec()
    missing["metadata"]["insight"]["inputs"]["events"] = "../config/nope.json"
    with pytest.raises(ConfigError, match="the config file .*nope.json does not exist"):
        Config.from_dict(missing, base_dir=base)


def test_a_gold_config_that_has_no_owner_is_refused_by_the_contract_of_the_config(base):
    data = spec()
    del data["who"]
    with pytest.raises(ConfigError, match="owner"):
        Config.from_dict(data, base_dir=base)


def test_a_config_with_no_insight_loads_as_before(root):
    config = Config.from_json(table_config(root))
    assert config.source["format"] == "CSV" and not is_expanded(config.metadata)


# --------------------------------------------------------------------------- validating the spec


def test_a_raw_insight_spec_is_valid_and_so_is_the_config_it_becomes(base):
    assert validate_spec(spec()) == []
    assert validate_spec(Config.from_dict(spec(), base_dir=base)) == []


def test_validating_reads_no_file_so_a_missing_input_is_not_a_problem_of_the_spec():
    data = spec()
    data["metadata"]["insight"]["inputs"]["events"] = "../config/nope.json"
    assert validate_spec(data) == []


@pytest.mark.parametrize("change, message", [
    (lambda m: m["insight"]["params"].update(grain="hour"),
     "metadata.insight.params.grain: 'hour' must be one of day, week, month, quarter, year"),
    (lambda m: m["insight"]["params"].pop("entity"), "metadata.insight.params.entity: is required"),
    (lambda m: m["insight"].update(template="nope"), "metadata.insight.template: 'nope' is not an insight template"),
    (lambda m: m["insight"].pop("inputs"), "metadata.insight.inputs: is required"),
    (lambda m: m.update(insight=[1]), "metadata.insight: must be an object"),
    (lambda m: m.update(source={"name": "x", "format": "CSV", "path": "x.csv"}),
     "metadata.source: an insight makes its own source"),
    (lambda m: m["target"].update(write_mode="merge"), "metadata.target.write_mode: must be one of"),
    (lambda m: m.update(quality=[{"check": "nope"}]), "metadata.quality.checks[0]"),
    (lambda m: m.update(docs={"columns": 5}), "metadata.docs"),
])
def test_every_problem_of_an_insight_spec_is_listed_with_its_path(change, message):
    data = spec()
    change(data["metadata"])
    errors = [str(error) for error in validate_spec(data)]
    assert any(error.startswith(message) for error in errors), errors


@pytest.mark.parametrize("template", [["activity"], {"name": "activity"}, 3, None, True, ""])
def test_a_template_that_is_not_a_name_is_a_problem_of_the_spec_and_never_an_error(template):
    data = spec()
    data["metadata"]["insight"]["template"] = template

    found = [str(problem) for problem in validate_spec(data)]

    assert any(problem.startswith("metadata.insight.template: ") for problem in found), found


def test_a_spec_with_neither_a_source_nor_an_insight_still_needs_a_source():
    data = spec()
    del data["metadata"]["insight"]
    assert [str(error) for error in validate_spec(data)] == ["metadata.source: is required and must be an object"]


def test_the_contract_that_a_gold_table_is_held_to_is_the_merged_one():
    data = spec(who="")
    assert any("owner" in str(error) for error in validate_spec(data))
    data = spec()
    data["metadata"]["docs"] = {"layer": "gold", "owner": "me"}
    assert validate_spec(data) == []  # the description and the grain come from the template


def test_the_json_schema_takes_an_insight_in_place_of_a_source_and_never_both():
    jsonschema = pytest.importorskip("jsonschema")
    validator = jsonschema.Draft202012Validator(json_schema())
    assert list(validator.iter_errors(spec())) == []

    both = spec()
    both["metadata"]["source"] = {"name": "x", "format": "CSV", "path": "x.csv"}
    neither = spec()
    del neither["metadata"]["insight"]
    unknown = spec()
    unknown["metadata"]["insight"]["template"] = "nope"
    no_inputs = spec()
    no_inputs["metadata"]["insight"]["inputs"] = {}
    no_inputs_at_all = spec()
    del no_inputs_at_all["metadata"]["insight"]["inputs"]
    no_template = spec()
    del no_template["metadata"]["insight"]["template"]
    extra = spec()
    extra["metadata"]["insight"]["sql"] = "select 1"
    for bad in (both, neither, unknown, no_inputs, no_inputs_at_all, no_template, extra):
        assert list(validator.iter_errors(bad)), bad["metadata"]


def test_the_json_schema_lists_the_templates_that_are_registered_now(pairs):
    schema = json_schema()
    assert {"activity", "pairs"} <= set(schema["$defs"]["insight"]["properties"]["template"]["enum"])


def test_the_json_schema_says_that_a_parameter_may_be_a_list_of_strings():
    params = json_schema()["$defs"]["insight"]["properties"]["params"]
    assert params["type"] == "object" and "some parameters are a list of different strings" in params["description"]


# --------------------------------------------------------------------------- the hash


def test_a_raw_spec_and_the_config_it_becomes_have_the_same_hash(base):
    config = Config.from_dict(spec(), base_dir=base)
    assert spec_hash(spec(), base_dir=base) == spec_hash(config) == spec_hash(config, base_dir=base)


def test_the_hash_has_the_sql_in_it_so_a_new_template_is_a_new_spec(base):
    before = spec_hash(spec(), base_dir=base)
    assert "date_trunc('month'" in canonical_spec(spec(), base_dir=base)["metadata"]["source"]["sql"]
    changed = dataclasses.replace(ACTIVITY, sql=ACTIVITY.sql.replace("ORDER BY period", "ORDER BY period DESC"))
    try:
        register_template(changed, replace=True)
        assert spec_hash(spec(), base_dir=base) != before
    finally:
        register_template(ACTIVITY, replace=True)
    assert spec_hash(spec(), base_dir=base) == before


def test_the_hash_has_the_checks_in_it_and_not_the_docs(base):
    before = spec_hash(spec(), base_dir=base)
    with_check = spec()
    with_check["metadata"]["quality"] = [{"check": "range", "column": "events", "max": 1}]
    assert spec_hash(with_check, base_dir=base) != before
    with_docs = spec()
    with_docs["metadata"]["docs"] = {"description": "Another description."}
    assert spec_hash(with_docs, base_dir=base) == before


@pytest.mark.parametrize("change", [
    lambda m: m["insight"]["params"].update(grain="week"),
    lambda m: m["insight"]["params"].update(min_events=2),
    lambda m: m["insight"]["params"].update(entity="restaurant_id"),
    lambda m: m["target"].update(write_mode="append"),
])
def test_a_parameter_a_column_or_a_write_mode_is_a_new_spec(base, change):
    other = spec()
    change(other["metadata"])
    assert spec_hash(other, base_dir=base) != spec_hash(spec(), base_dir=base)


def test_a_default_that_is_written_out_is_the_same_spec_as_one_that_is_left_out(base):
    written = spec()
    written["metadata"]["insight"]["params"]["min_events"] = 1
    assert spec_hash(written, base_dir=base) == spec_hash(spec(), base_dir=base)


def test_the_hash_of_a_spec_that_cannot_be_expanded_is_an_error_and_not_a_wrong_hash(base):
    bad = spec()
    bad["metadata"]["insight"]["inputs"]["events"] = "../config/nope.json"
    with pytest.raises(ConfigError, match="does not exist"):
        spec_hash(bad, base_dir=base)


# --------------------------------------------------------------------------- the plan


def test_the_plan_of_an_insight_names_its_template_and_the_route_that_it_runs_by(base):
    path = write(base / "monthly_activity.json", spec())
    result = plan(path)

    assert result["valid"] and result["errors"] == []
    assert result["insight"] == "activity" and result["route"] == "DUCKDB -> ICEBERG"
    assert result["pipeline"] == "DuckDBToIceberg" and result["target"] == "gold.monthly_activity"
    assert result["write_mode"] == "overwrite" and result["checks"] == len(ACTIVITY.checks)
    assert result["spec_hash"] == spec_hash(Config.from_json(path))


def test_the_plan_notes_that_an_insight_that_appends_adds_its_rows_again_on_every_run(base, capsys):
    appends = spec()
    appends["metadata"]["target"]["write_mode"] = "append"
    path = write(base / "appends.json", appends)
    result = plan(path)

    assert result["valid"] and result["write_mode"] == "append"
    assert [note for note in result["notes"] if "adds the rows of the insight again on every run" in note]
    assert main(["plan", str(path)]) == 0
    assert "note: write_mode append adds the rows of the insight again on every run" in capsys.readouterr().out

    for quiet in (spec(), {**spec(), "metadata": {**spec()["metadata"], "target": {
            **spec()["metadata"]["target"], "write_mode": "upsert", "join_cols": ["period"]}}}):
        assert plan(write(base / "quiet.json", quiet))["notes"] == []
    plain = plan(table_config(base.parent, name="plain"))  # a config with no insight appends as before, with no note
    assert plain["write_mode"] == "append" and not [note for note in plain["notes"] if "insight" in note]


def test_the_plan_of_a_config_that_is_not_an_insight_has_no_template(root):
    assert plan(table_config(root))["insight"] is None


def test_the_plan_of_a_config_object_is_the_plan_of_its_file(base):
    path = write(base / "monthly_activity.json", spec())
    from_object = plan(Config.from_json(path))
    assert from_object["insight"] == "activity" and from_object["spec_hash"] == plan(path)["spec_hash"]


def test_the_plan_says_that_an_input_config_is_missing(base):
    data = spec()
    data["metadata"]["insight"]["inputs"]["events"] = "../config/nope.json"
    result = plan(write(base / "monthly_activity.json", data))
    assert not result["valid"] and "the config file" in result["errors"][0] and "nope.json" in result["errors"][0]


def test_the_plan_lists_the_problems_of_the_block(base):
    data = spec()
    data["metadata"]["insight"]["params"]["grain"] = "hour"
    result = plan(write(base / "monthly_activity.json", data))
    assert not result["valid"] and result["errors"][0].startswith("metadata.insight.params.grain")
    assert result["insight"] is None and result["route"] is None


def test_ldp_plan_prints_the_template(base, capsys):
    path = write(base / "monthly_activity.json", spec())
    assert main(["plan", str(path)]) == 0
    out = capsys.readouterr().out
    assert "insight     activity" in out and "route       DUCKDB -> ICEBERG [DuckDBToIceberg]" in out


def test_ldp_plan_json_has_the_template(base, capsys):
    path = write(base / "monthly_activity.json", spec())
    assert main(["plan", str(path), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["insight"] == "activity"


def test_the_template_of_the_registry_is_the_one_the_expansion_used(base):
    assert expand_metadata(spec()["metadata"], base_dir=base)["source"]["sql"] == get_template("activity").render(
        get_template("activity").resolve(PARAMS), {"events": "orders"})
