"""The context pack of ``ldp ask``: one block for each table, and the pack that holds the blocks.

The tests read a small real lake, see ``tests/context_lake.py``, and no table of it is read for its rows. They check
that a block says what the contract of its table says and no more, what it falls back to when a table has no contract,
what is inferred and what is declared, that a failed check is named and never quoted, that two packs of a lake that
nobody has committed to are the same bytes, and that a pack is cut from the bottom of its ranking.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import json
import re
import time
from collections.abc import Mapping
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest

from local_data_platform import contracts
from local_data_platform.ask import context
from local_data_platform.ask.context import (
    BYTES_PER_TOKEN,
    CONTEXT_FORMAT,
    DEFAULT_CONTEXT_TOKENS,
    MAX_ACCEPTED_VALUES,
    build_pack,
    dump,
    estimate_tokens,
    freshness_note,
    freshness_of,
    table_context,
)
from local_data_platform.gold.status import ldp_status
from local_data_platform.mcp_server.discovery import discover_tables
from local_data_platform.metrics.load import load_all
from tests import context_lake
from tests.context_lake import BAD_CITY, GOLD_DOCS, TOP_REVENUE, add_rides, build_lake

BLOCK_KEYS = {"table", "layer", "described_by", "description", "owner", "grain", "primary_key", "columns", "metrics",
              "join_keys", "accepted_values", "quality"}
RANKED = ["gold.gold_revenue", "lake.silver_orders", "silver.restaurant_aliases", "silver.restaurants",
          "silver.visits", "raw.bronze_events", "demo.rides"]
"""The tables of the lake in the order of the pack: gold, then silver by name, then bronze, then no layer."""


@pytest.fixture(scope="module")
def configs(tmp_path_factory) -> Path:
    base = tmp_path_factory.mktemp("context")
    folder = build_lake(base)
    add_rides(base)
    return folder


@pytest.fixture(scope="module")
def discovery(configs):
    found = discover_tables([configs], [configs.parent / "other" / "catalog.json"])
    yield found
    found.close()


@pytest.fixture(scope="module")
def tables(discovery):
    return {table.identifier: table for table in discovery.tables}


@pytest.fixture(scope="module")
def definitions(configs):
    return load_all([configs])


def block_of(tables, definitions, name, **options):
    return table_context(tables[name], metrics=definitions, peers=tables.values(), **options)


def blocks_of(pack) -> list[dict]:
    """The blocks of a pack, in its order, parsed from its lines."""
    lines = pack.text.splitlines()
    assert lines[0] == "<lake_context>" and lines[-1] == "</lake_context>"
    return [json.loads(line) for line in lines[2:-1]]


# ---------------------------------------------------------------------- the lake of the tests


def test_the_lake_has_the_tables_that_the_tests_below_describe(tables):
    assert sorted(tables) == sorted(RANKED)
    assert BAD_CITY in context_lake.GOLD_CSV  # a cell value that the failed check of the gold table quotes


# ---------------------------------------------------------------------- a table that carries its contract


def test_a_table_with_a_contract_is_described_in_the_words_of_its_contract(tables, definitions):
    block = block_of(tables, definitions, "gold.gold_revenue", sql_name='"gold"."gold_revenue"')

    assert set(block) == BLOCK_KEYS | {"sql_name"}
    assert (block["table"], block["layer"], block["described_by"]) == ("gold.gold_revenue", "gold", "contract")
    assert block["sql_name"] == '"gold"."gold_revenue"'
    assert block["description"] == GOLD_DOCS["description"] and block["owner"] == GOLD_DOCS["owner"]
    assert block["grain"] == GOLD_DOCS["grain"] and block["primary_key"] == ["restaurant", "month"]
    assert block["columns"] == [
        {"name": "restaurant", "type": "string", "doc": "The restaurant."},
        {"name": "month", "type": "date", "doc": "The first day of the month."},
        {"name": "city", "type": "string", "doc": "Where the restaurant is."},
        {"name": "revenue", "type": "double", "doc": "Money taken in the month."},
        {"name": "orders", "type": "long", "doc": "Orders taken in the month."}]


def test_a_column_that_has_no_doc_has_no_doc_key(tables, definitions):
    block = block_of(tables, definitions, "silver.restaurant_aliases")

    assert block["columns"] == [{"name": "restaurant", "type": "string"}, {"name": "alias", "type": "string"}]
    assert block["description"] == "Other names of a restaurant." and block["owner"] is None and block["grain"] is None


def test_the_block_is_json_and_the_same_table_gives_the_same_block(tables, definitions):
    first = block_of(tables, definitions, "gold.gold_revenue")
    second = block_of(tables, definitions, "gold.gold_revenue")

    assert first == second and dump(first) == dump(second)
    assert json.loads(json.dumps(first)) == first  # nothing in it that is not JSON
    assert dump(first) == json.dumps(json.loads(dump(first)), sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def test_the_json_of_the_pack_has_sorted_keys_and_no_space_and_keeps_the_characters_as_they_are():
    assert dump({"b": "caf\u00e9 \u20b9", "a": [1, None, True, 2.5]}) == (
        '{"a":[1,null,true,2.5],"b":"caf\u00e9 \u20b9"}')


def test_what_json_has_no_form_for_is_written_as_its_text():
    assert dump({"day": dt.date(2026, 1, 2), "at": dt.datetime(2026, 1, 2, 3, 4, 5), "price": Decimal("1.50")}) == (
        '{"at":"2026-01-02 03:04:05","day":"2026-01-02","price":"1.50"}')


def test_the_words_of_a_table_are_in_the_pack_as_they_were_written_and_not_as_escapes(tmp_path):
    configs = build_lake(tmp_path)
    path = configs / "silver_orders.json"
    data = json.loads(path.read_text())
    data["what"] = "Commandes de cr\u00e8me br\u00fbl\u00e9e en \u20b9."
    path.write_text(json.dumps(data))  # the file has them as escapes, and the pack must have the characters
    discovery = discover_tables([configs])
    try:
        pack = build_pack(list(discovery.tables))
    finally:
        discovery.close()

    assert "Commandes de cr\u00e8me br\u00fbl\u00e9e en \u20b9." in pack.text and "\\u" not in pack.text
    assert pack.tokens == estimate_tokens(pack.text)


class Spied(Mapping):
    """The properties of a table, which remembers each key that it was asked for and whether it was walked over."""

    def __init__(self, properties):
        self._properties = dict(properties)
        self.asked: set[str] = set()
        self.walked = False

    def __getitem__(self, key):
        self.asked.add(key)
        return self._properties[key]

    def __iter__(self):
        self.walked = True
        return iter(self._properties)

    def __len__(self):
        return len(self._properties)


class Proxy:
    """A table of Iceberg whose properties are the ones that the test gives, and which is otherwise the table."""

    def __init__(self, table, properties):
        self._table = table
        self.properties = properties

    def __getattr__(self, name):
        return getattr(self._table, name)


def test_the_block_reads_the_five_keys_that_a_contract_writes_and_no_other_property(tables, definitions, monkeypatch):
    exposed = tables["gold.gold_revenue"]
    real = exposed.load()
    planted = {"owner": "WRONG-OWNER", "description": "WRONG-DESCRIPTION", "ldp.secret": "PLANTED-9917",
               "ldp.tags": "pii", "write.metadata.compression-codec": "gzip"}
    spy = Spied({**real.properties, **planted})
    monkeypatch.setattr(exposed, "load", lambda: Proxy(real, spy))

    block = table_context(exposed, metrics=definitions)

    assert spy.asked == {"comment", "ldp.owner", "ldp.layer", "ldp.grain", "ldp.primary-key"}
    assert spy.walked is False  # no loop over the properties, which would read keys that it does not name
    assert block["description"] == GOLD_DOCS["description"] and block["owner"] == "finance"
    for text in ("WRONG-OWNER", "WRONG-DESCRIPTION", "PLANTED-9917", "pii", "gzip"):
        assert text not in dump(block)


def test_a_block_is_made_of_table_metadata_the_config_and_the_ledger_and_reads_no_row(tables, definitions, monkeypatch):
    from pyiceberg.table import Table

    data = {str(table.load().metadata.table_uuid) for table in tables.values()}
    scanned: list[str] = []
    real = Table.scan

    def scan(self, *arguments, **keywords):
        scanned.append(str(self.metadata.table_uuid))
        return real(self, *arguments, **keywords)

    monkeypatch.setattr(Table, "scan", scan)

    pack = build_pack(list(tables.values()), metrics=definitions)

    assert len(pack.tables) == len(tables)
    assert scanned, "the verdict of the gold table is read from _ldp, which is a scan"
    assert not data & set(scanned)  # and no table that holds data was scanned


# ---------------------------------------------------------------------- the metrics


def test_the_metrics_of_a_table_are_the_ones_that_the_metrics_files_define_over_it(tables, definitions):
    block = block_of(tables, definitions, "gold.gold_revenue")

    assert [metric["name"] for metric in block["metrics"]] == ["orders", "revenue"]  # by name
    revenue = block["metrics"][1]
    assert revenue["type"] == "simple" and revenue["description"] == "Money taken." and revenue["format"] == "currency"
    assert revenue["dimensions"] == ["city"] and revenue["time_column"] == "month"
    assert revenue["owner"] == "finance@example.com"
    assert not {"file", "table", "semantic_model"} & set(revenue)  # where it is defined is not for the model


def test_a_table_that_no_metric_is_over_has_none_and_so_does_a_block_that_is_given_no_definitions(tables, definitions):
    assert block_of(tables, definitions, "silver.restaurants")["metrics"] == []
    assert block_of(tables, None, "gold.gold_revenue")["metrics"] == []


# ---------------------------------------------------------------------- a table that carries no contract


def test_a_table_with_no_contract_is_described_by_its_config(tables, definitions):
    block = block_of(tables, definitions, "lake.silver_orders")

    assert block["described_by"] == "config"
    assert (block["description"], block["owner"], block["grain"], block["primary_key"]) == (
        "Orders, one row for each order.", "the orders team", None, [])
    assert block["layer"] == "silver"  # its namespace is lake, and its name starts with silver_
    assert block["config"] == {"when": "every morning", "how": "cleaned and typed"}  # where is a path: left out
    assert all("doc" not in column for column in block["columns"])
    assert [column["name"] for column in block["columns"]] == ["order_id", "restaurant", "amount"]


def test_the_layer_of_a_table_that_says_nothing_is_the_prefix_of_its_name(tables, definitions):
    bronze = block_of(tables, definitions, "raw.bronze_events")

    assert bronze["layer"] == "bronze" and bronze["described_by"] == "config" and bronze["owner"] == "data platform"
    assert bronze["config"] == {"where": "the events API", "when": "every hour", "how": "kept as they came"}


def test_the_layer_of_a_block_is_the_one_that_the_config_declares_and_then_the_one_that_the_table_says(
        tables, definitions, monkeypatch):
    gold = tables["gold.gold_revenue"]
    properties = dict(gold.load().properties)
    assert properties["ldp.layer"] == "gold" and gold.namespace == ("gold",)

    def layer_of_a_copy(declared, says):
        copy = dataclasses.replace(gold, layer=declared)
        monkeypatch.setattr(copy, "load", lambda: Proxy(gold.load(), {**properties, "ldp.layer": says}))
        return table_context(copy, metrics=definitions)["layer"]

    assert layer_of_a_copy("silver", "bronze") == "silver"  # the config of the table says it before the table does
    assert layer_of_a_copy(None, "bronze") == "bronze"  # and the table says it before its namespace does
    assert layer_of_a_copy(None, "gold") == "gold"


def test_a_table_that_cannot_be_read_has_the_layer_that_the_config_declares_else_the_one_that_its_name_gives(
        tables, monkeypatch):
    def refuse():
        raise OSError("gone")

    named = dataclasses.replace(tables["lake.silver_orders"])  # a copy, with the namespace lake and the name silver_...
    declared = dataclasses.replace(tables["lake.silver_orders"], layer="gold")
    for copy in (named, declared):
        monkeypatch.setattr(copy, "load", refuse)

    assert table_context(named) == {"table": "lake.silver_orders", "layer": "silver", "error": "gone"}
    assert table_context(declared) == {"table": "lake.silver_orders", "layer": "gold", "error": "gone"}


def test_a_table_that_nothing_describes_is_described_by_its_name_and_its_columns(tables, definitions):
    block = block_of(tables, definitions, "demo.rides")

    assert block["described_by"] == "name" and block["layer"] is None
    assert (block["description"], block["owner"], block["grain"], block["primary_key"]) == (None, None, None, [])
    assert [column["name"] for column in block["columns"]] == ["ride_id", "city"]
    assert "config" not in block and block["quality"] == {"checks": [], "latest": None}


def test_the_words_of_a_config_have_the_paths_of_this_machine_taken_out_of_them(tmp_path):
    configs = build_lake(tmp_path)
    path = configs / "silver_orders.json"
    data = json.loads(path.read_text())
    data.update(where="/Users/someone/private/orders.csv", how="copied from /Users/someone/private then cleaned",
                when="after C:\\data\\drop lands", what="Orders from /Users/someone/private/orders.csv.")
    path.write_text(json.dumps(data))
    discovery = discover_tables([configs])
    try:
        block = table_context(next(table for table in discovery.tables if table.identifier == "lake.silver_orders"))
    finally:
        discovery.close()

    assert block["config"] == {"when": "after <path> lands", "how": "copied from <path> then cleaned"}
    assert block["description"] == "Orders from <path>"
    assert "someone" not in dump(block) and "private" not in dump(block)


def _break(path: Path, how: str) -> None:
    """Damage the file of a config in one of the ways that a file is, after the table of it was found."""
    if how == "not json":
        path.write_text("{ this is not json")
    elif how == "a list":
        path.write_text("[]")
    elif how == "no identifier":
        path.write_text("{}")
    elif how == "not text":
        path.write_bytes(b"\xff\xfe\x00{")  # not UTF-8, which reading the file says with a ValueError
    else:
        path.unlink()


@pytest.mark.parametrize("how", ["not json", "a list", "no identifier", "not text", "deleted"])
def test_a_config_that_cannot_be_read_any_more_leaves_the_table_described_by_its_name(tmp_path, how):
    configs = build_lake(tmp_path)
    discovery = discover_tables([configs])
    try:
        exposed = next(table for table in discovery.tables if table.identifier == "lake.silver_orders")
        _break(configs / "silver_orders.json", how)

        block = table_context(exposed)
    finally:
        discovery.close()

    assert block["described_by"] == "name" and block["description"] is None and block["owner"] is None
    assert "config" not in block and block["layer"] == "silver"  # the prefix of its name still says its layer
    assert [column["name"] for column in block["columns"]] == ["order_id", "restaurant", "amount"]


def test_a_config_that_the_system_will_not_open_leaves_the_table_described_by_its_name_too(tmp_path, monkeypatch):
    from local_data_platform.config import Config

    configs = build_lake(tmp_path)
    discovery = discover_tables([configs])
    try:
        exposed = next(table for table in discovery.tables if table.identifier == "lake.silver_orders")

        def refuse(cls, path):
            raise PermissionError(13, "Permission denied", str(path))

        monkeypatch.setattr(Config, "from_json", classmethod(refuse))

        block = table_context(exposed)
    finally:
        discovery.close()

    assert block["described_by"] == "name" and block["description"] is None and "config" not in block
    assert block["layer"] == "silver" and "Permission" not in dump(block)


def test_checks_that_are_not_valid_are_not_told_about_and_the_rest_of_the_block_is(tmp_path):
    configs = build_lake(tmp_path)
    path = configs / "silver_orders.json"
    data = json.loads(path.read_text())
    data["metadata"]["quality"] = {"checks": [{"check": "no_such_check"}]}
    path.write_text(json.dumps(data))
    discovery = discover_tables([configs])
    try:
        block = table_context(next(table for table in discovery.tables if table.identifier == "lake.silver_orders"))
    finally:
        discovery.close()

    assert block["quality"] == {"checks": [], "latest": None} and block["accepted_values"] == {}
    assert block["description"] == "Orders, one row for each order."


# ---------------------------------------------------------------------- the keys that join two tables


def test_a_table_joins_to_each_table_whose_whole_primary_key_it_has_with_the_same_names_and_types(tables, definitions):
    gold = block_of(tables, definitions, "gold.gold_revenue")["join_keys"]
    orders = block_of(tables, definitions, "lake.silver_orders")["join_keys"]

    assert gold == [{"on": ["restaurant"], "to": "silver.restaurant_aliases"},
                    {"on": ["restaurant"], "to": "silver.restaurants"}]
    assert orders == gold  # it has no key of its own, and a column with the name and the type of that key


def test_two_tables_that_have_the_same_key_are_not_said_to_join(tables, definitions):
    assert block_of(tables, definitions, "silver.restaurants")["join_keys"] == []
    assert block_of(tables, definitions, "silver.restaurant_aliases")["join_keys"] == []


def test_a_column_of_the_same_name_and_another_type_is_not_a_join_key(tables, definitions):
    visits = block_of(tables, definitions, "silver.visits")

    assert [(column["name"], column["type"]) for column in visits["columns"]][0] == ("restaurant", "long")
    assert visits["join_keys"] == []  # restaurants is keyed by a string called restaurant


def test_without_the_other_tables_there_is_nothing_to_join_to(tables, definitions):
    assert table_context(tables["gold.gold_revenue"], metrics=definitions)["join_keys"] == []


def a_reading(identifier, key, **columns):
    """What a read of a table gives, for a table of these columns, and with no contract when ``key`` is ``None``."""
    docs = None if key is None else contracts.Docs(primary_key=tuple(key))
    return context._Reading(SimpleNamespace(identifier=identifier), docs=docs, columns=tuple(columns.items()))


def joins(reading, *others):
    """Where the table of ``reading`` joins to, among the tables that it and ``others`` are, as ``(table, on)``."""
    readings = {item.identifier: item for item in (reading, *others)}
    return [(found["to"], found["on"]) for found in context._join_keys(reading, readings)]


def test_a_table_is_not_said_to_join_itself_or_a_table_with_no_key_or_a_table_that_could_not_be_read():
    fact = a_reading("a.fact", ["id"], id="long", note="string")
    no_contract = a_reading("a.no_contract", None, id="long", note="string")
    unreadable = context._Reading(SimpleNamespace(identifier="a.unreadable"), error="gone")
    notes = a_reading("a.notes", ["note"], note="string", id="long")

    assert joins(fact, no_contract, unreadable, notes) == [("a.notes", ["note"])]
    assert joins(fact) == []  # the table that has the key is itself


def test_the_whole_key_has_to_be_there_and_each_column_of_it_with_the_same_name_and_the_same_type():
    key = {"sku": "string", "currency": "string"}
    price = a_reading("a.price", list(key), **key)

    assert joins(a_reading("a.fact", ["id"], id="long", **key), price) == [("a.price", ["sku", "currency"])]
    assert joins(a_reading("a.part", ["id"], id="long", sku="string"), price) == []  # a part of the key is not it
    assert joins(a_reading("a.other_type", ["id"], id="long", sku="string", currency="long"), price) == []
    assert joins(a_reading("a.renamed", ["id"], id="long", sku="string", cur="string"), price) == []


@pytest.mark.parametrize("mine, theirs", [
    ("long", "string"), ("int", "long"), ("decimal(10, 2)", "decimal(12, 2)"), ("timestamp", "timestamptz"),
    ("timestamptz", "timestamp"), ("list<long>", "list<string>")])
def test_a_column_of_the_name_of_a_key_and_a_type_that_is_not_the_type_of_the_key_is_not_that_key(mine, theirs):
    dimension = a_reading("a.dimension", ["day"], day=theirs)

    assert joins(a_reading("a.fact", ["id"], id="long", day=mine), dimension) == []
    assert joins(a_reading("a.fact", ["id"], id="long", day=theirs), dimension) == [("a.dimension", ["day"])]


def test_two_tables_that_have_the_same_key_in_another_order_do_not_join_and_the_key_is_as_the_other_has_it():
    left = a_reading("a.left", ["x", "y"], x="long", y="long")
    right = a_reading("a.right", ["y", "x"], x="long", y="long")
    fact = a_reading("a.fact", ["id"], id="long", x="long", y="long")

    assert joins(left, right) == [] and joins(right, left) == []
    assert joins(fact, right) == [("a.right", ["y", "x"])]


def test_the_tables_that_a_table_joins_to_are_in_the_order_of_their_names_whatever_order_they_are_looked_at_in():
    fact = a_reading("a.fact", ["id"], id="long", p="long", q="long", r="long")
    dimensions = [a_reading(f"a.{name}", [name], **{name: "long"}) for name in ("r", "p", "q")]

    assert [name for name, _ in joins(fact, *dimensions)] == ["a.p", "a.q", "a.r"]
    assert [name for name, _ in joins(fact, *reversed(dimensions))] == ["a.p", "a.q", "a.r"]


# ---------------------------------------------------------------------- what the checks accept


def test_the_values_that_a_check_accepts_are_listed_with_how_many_there_are(tables, definitions):
    gold = block_of(tables, definitions, "gold.gold_revenue")["accepted_values"]
    bronze = block_of(tables, definitions, "raw.bronze_events")["accepted_values"]

    assert gold == {"city": {"count": 2, "values": ["Pune", "Delhi"]}}
    assert bronze["kind"] == {"count": 3, "values": ["click", "view", "buy"]}  # in the order that the config has them


def test_a_column_that_accepts_more_than_twenty_five_values_gives_how_many_and_none_of_them(tables, definitions):
    status = block_of(tables, definitions, "raw.bronze_events")["accepted_values"]["status"]

    assert MAX_ACCEPTED_VALUES == 25 and len(context_lake.STATUSES) == 30
    assert status == {"count": 30}


def test_a_column_lists_twenty_five_values_and_not_twenty_six_and_its_first_check_is_the_one_that_gives_them(tmp_path):
    configs = build_lake(tmp_path)
    path = configs / "bronze_events.json"
    data = json.loads(path.read_text())
    values = [f"v{number:02d}" for number in range(MAX_ACCEPTED_VALUES + 1)]
    data["metadata"]["quality"] = {"checks": [
        {"check": "accepted_values", "column": "kind", "values": values[:MAX_ACCEPTED_VALUES]},
        {"check": "accepted_values", "column": "status", "values": values},
        {"check": "accepted_values", "column": "kind", "values": ["click"]}]}
    path.write_text(json.dumps(data))
    discovery = discover_tables([configs])
    try:
        block = table_context(next(table for table in discovery.tables if table.identifier == "raw.bronze_events"))
    finally:
        discovery.close()

    assert block["accepted_values"] == {"kind": {"count": 25, "values": values[:25]}, "status": {"count": 26}}
    assert block["quality"]["checks"] == ["accepted_values(kind)", "accepted_values(status)", "accepted_values(kind)"]


def test_a_run_that_sends_no_value_leaves_the_accepted_values_out(tables, definitions):
    for name in ("gold.gold_revenue", "raw.bronze_events"):
        assert block_of(tables, definitions, name, values=False)["accepted_values"] == {}
    pack = build_pack(list(tables.values()), metrics=definitions, values=False)
    assert "Delhi" not in pack.text and "status_00" not in pack.text
    assert "Delhi" in build_pack(list(tables.values()), metrics=definitions).text


def test_the_names_of_the_checks_are_listed_whether_or_not_they_have_run(tables, definitions):
    assert block_of(tables, definitions, "gold.gold_revenue")["quality"]["checks"] == [
        "row_count", "accepted_values(city)", "range(revenue)"]
    bronze = block_of(tables, definitions, "raw.bronze_events")["quality"]
    assert bronze == {"checks": ["accepted_values(kind)", "accepted_values(status)"], "latest": None}


# ---------------------------------------------------------------------- the latest verdict


def test_the_latest_verdict_says_which_check_failed_and_on_how_many_rows(tables, definitions):
    latest = block_of(tables, definitions, "gold.gold_revenue")["quality"]["latest"]

    assert latest == {"passed": False, "checks_run": 3, "checks_failed": 1,
                      "failed": [{"check": "accepted_values(city)", "column": "city", "failing_rows": 1}]}


def test_what_the_ledger_holds_of_a_check_is_not_in_the_block_for_it_has_numbers_that_the_rows_gave(
        tables, definitions):
    from local_data_platform.events import QUALITY_TABLE
    from local_data_platform.gold.status import ldp_rows

    exposed = tables["gold.gold_revenue"]
    catalog = exposed.catalog.catalog
    rows = ldp_rows(catalog, QUALITY_TABLE, str(exposed.load().metadata.table_uuid), exposed.identifier)
    verdict = ldp_status(catalog, exposed.load(), exposed.identifier)["quality"]
    block = dump(block_of(tables, definitions, "gold.gold_revenue"))
    pack = build_pack(list(tables.values()), metrics=definitions).text

    # The ledger drops the values that a failed check sampled, and it keeps the numbers that it computed from the rows.
    assert BAD_CITY not in json.dumps(rows, default=str) and BAD_CITY not in json.dumps(verdict, default=str)
    assert TOP_REVENUE in json.dumps(rows, default=str)  # the largest revenue, which the range check saw
    assert "outside" in json.dumps(verdict["checks"], default=str)  # and the text of a check, which is left out
    for left_out in (BAD_CITY, TOP_REVENUE, "outside", "observed", "details", "run_id", "evaluated_at"):
        assert left_out not in block and left_out not in pack, left_out
    assert not {"details", "metrics", "run_id", "evaluated_at"} & set(
        block_of(tables, definitions, "gold.gold_revenue")["quality"]["latest"])


def test_a_table_with_no_ledger_has_no_verdict(tables, definitions):
    assert block_of(tables, definitions, "silver.restaurants")["quality"]["latest"] is None


@pytest.mark.parametrize("answer, expected", [
    ({"quality": {"source": "snapshot", "snapshot_id": 3, "status": "warn"}}, {"status": "warn"}),
    ({"quality": {"source": "snapshot", "snapshot_id": 3, "status": None}}, {"status": None}),
    ({"quality": None}, None),
    ({"error": "the ledger is gone"}, None),
    ({"quality": {"source": "_ldp.quality_results", "passed": True, "checks_run": 3, "checks_failed": 0,
                  "checks": [{"check": "a", "column": None, "passed": True, "failing_rows": 0,
                              "details": "quotes a value"}]}},
     {"passed": True, "checks_run": 3, "checks_failed": 0, "failed": []}),
])
def test_the_verdict_is_the_one_that_the_status_of_the_table_gives_in_whatever_form(
        tables, definitions, monkeypatch, answer, expected):
    monkeypatch.setattr("local_data_platform.gold.status.ldp_status", lambda *arguments, **keywords: answer)

    assert block_of(tables, definitions, "silver.restaurants")["quality"]["latest"] == expected


def a_ledger_that_says(monkeypatch, passed, checks):
    """Make ``describe_table`` find a verdict of the ledger with these checks, and give what the block says of it."""
    monkeypatch.setattr("local_data_platform.gold.status.ldp_status", lambda *arguments, **keywords: {
        "quality": {"source": "_ldp.quality_results", "passed": passed, "checks_run": len(checks),
                    "checks_failed": sum(item["passed"] is False for item in checks), "checks": checks}})


def a_check(name, column, passed, failing_rows=None):
    return {"check": name, "column": column, "passed": passed, "failing_rows": failing_rows,
            "details": "quotes a value"}


def test_a_check_that_did_not_pass_or_fail_is_not_named_among_the_failed_ones(tables, definitions, monkeypatch):
    a_ledger_that_says(monkeypatch, True, [a_check("a", "x", None), a_check("b", "y", True, 0), a_check("c", "z", 0)])

    latest = block_of(tables, definitions, "silver.restaurants")["quality"]["latest"]

    assert latest["failed"] == [] and latest["checks_run"] == 3


@pytest.mark.parametrize("said, expected", [(1, True), (True, True), (0, False), (False, False), (None, None)])
def test_whether_the_checks_passed_is_true_false_or_none_whatever_the_ledger_holds(
        tables, definitions, monkeypatch, said, expected):
    a_ledger_that_says(monkeypatch, said, [])

    passed = block_of(tables, definitions, "silver.restaurants")["quality"]["latest"]["passed"]

    assert passed is expected


def test_every_failed_check_is_named_by_its_name_and_then_its_column_whatever_the_order_of_the_ledger(
        tables, definitions, monkeypatch):
    a_ledger_that_says(monkeypatch, False, [
        a_check("z_check", "a", False, 1), a_check("a_check", "z", False, 2), a_check("a_check", None, False, 3),
        a_check("a_check", "b", False, 4), a_check("fine", "q", True, 0)])

    latest = block_of(tables, definitions, "silver.restaurants")["quality"]["latest"]

    assert [(item["check"], item["column"], item["failing_rows"]) for item in latest["failed"]] == [
        ("a_check", None, 3), ("a_check", "b", 4), ("a_check", "z", 2), ("z_check", "a", 1)]
    assert latest["checks_failed"] == 4 and set(latest["failed"][0]) == {"check", "column", "failing_rows"}


# ---------------------------------------------------------------------- a table that cannot be read


def test_a_table_that_cannot_be_read_is_in_the_pack_with_the_reason_and_without_the_paths_of_this_machine(
        tables, definitions, monkeypatch):
    exposed = tables["gold.gold_revenue"]

    def refuse():
        raise OSError("cannot open /Users/someone/warehouse/gold/gold_revenue/metadata/v1.metadata.json")

    monkeypatch.setattr(exposed, "load", refuse)

    block = table_context(exposed, metrics=definitions, sql_name='"gold"."gold_revenue"')

    assert block == {"table": "gold.gold_revenue", "layer": "gold", "sql_name": '"gold"."gold_revenue"',
                     "error": "cannot open <path>"}
    pack = build_pack(list(tables.values()), metrics=definitions)
    assert pack.tables[0] == "gold.gold_revenue" and "someone" not in pack.text  # it is still ranked by its layer


# ---------------------------------------------------------------------- the pack


def test_the_pack_lists_gold_first_then_silver_bronze_and_no_layer_and_by_name_in_each(tables, definitions):
    pack = build_pack(list(reversed(tables.values())), metrics=definitions)

    assert list(pack.tables) == RANKED and pack.omitted == ()
    assert [block["table"] for block in blocks_of(pack)] == RANKED
    assert [block["layer"] for block in blocks_of(pack)] == [
        "gold", "silver", "silver", "silver", "silver", "bronze", None]


def test_the_pack_is_tagged_and_each_line_of_it_is_json_with_sorted_keys_and_no_space(tables, definitions):
    pack = build_pack(list(tables.values()), metrics=definitions, layers=["gold", "silver"])
    lines = pack.text.splitlines()

    header = json.loads(lines[1])
    assert header == {"format": CONTEXT_FORMAT, "layers": ["gold", "silver"], "omitted": 0, "tables": 7}
    assert CONTEXT_FORMAT == "ldp-context/1"
    for line in lines[1:-1]:
        assert dump(json.loads(line)) == line
        assert "\n" not in line and ": " not in line.replace('": "', "")  # compact, so that the pack is small
    assert "layers" not in json.loads(build_pack(list(tables.values())).text.splitlines()[1])


def test_two_packs_built_with_no_commit_between_them_are_the_same_bytes(configs, tables, definitions):
    first = build_pack(list(tables.values()), metrics=definitions)
    time.sleep(1.1)  # any field that is made from the time of the build would differ now
    second = build_pack(list(tables.values()), metrics=definitions)
    other = discover_tables([configs], [configs.parent / "other" / "catalog.json"])  # as if another process built it
    try:
        third = build_pack(list(reversed(other.tables)), metrics=load_all([configs]))
    finally:
        other.close()

    assert first.text == second.text == third.text
    assert first.digest == second.digest == third.digest and first.block() == second.block()
    assert first.text.encode("utf-8") == third.text.encode("utf-8")


def test_the_pack_has_no_timestamp_no_age_and_no_id_of_a_run_or_a_snapshot(tables, definitions):
    text = build_pack(list(tables.values()), metrics=definitions).text

    assert not re.search(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}", text)
    for word in ("age_seconds", "_at\"", "run_id", "snapshot_id", "evaluated_at", "committed", "timestamp"):
        assert word not in text, word


def test_a_commit_that_adds_rows_does_not_change_the_pack_and_a_commit_to_the_contract_does(tmp_path):
    configs = build_lake(tmp_path)
    discovery = discover_tables([configs])
    try:
        by_name = {table.identifier: table for table in discovery.tables}
        before = build_pack(list(by_name.values()))
        snapshot = by_name["silver.restaurants"].load().current_snapshot().snapshot_id

        from local_data_platform.format.iceberg import Iceberg
        import pyarrow as pa
        restaurants = Iceberg("restaurants", {"identifier": "silver", "warehouse_path": str(configs / "warehouse")})
        restaurants.put(pa.table({"restaurant": ["Biryani Bar"], "city": ["Delhi"]}))
        rows_added = build_pack(list(by_name.values()))
        assert by_name["silver.restaurants"].load().current_snapshot().snapshot_id != snapshot  # a commit

        contracts.apply_contract(restaurants.table(), contracts.parse_docs(
            {**context_lake.RESTAURANT_DOCS, "owner": "a new owner"}))
        contract_changed = build_pack(list(by_name.values()))
    finally:
        discovery.close()

    assert rows_added.text == before.text  # a pack says nothing of the rows, so rows cannot change it
    assert contract_changed.text != before.text and "a new owner" in contract_changed.text
    assert contract_changed.digest != before.digest


def test_the_pack_is_cut_from_the_bottom_of_its_ranking_and_a_table_is_whole_or_absent(tables, definitions):
    everything = list(tables.values())
    full = build_pack(everything, metrics=definitions, max_tokens=10**9)
    full_blocks = full.text.splitlines()[2:-1]
    sizes = []
    for cap in range(0, full.tokens + 1, 40):
        pack = build_pack(everything, metrics=definitions, max_tokens=cap)
        kept = len(pack.tables)
        assert list(pack.tables) == RANKED[:kept] and list(pack.omitted) == RANKED[kept:]  # the bottom goes first
        assert pack.text.splitlines()[2:-1] == full_blocks[:kept]  # and each block is whole, as in the full pack
        header = json.loads(pack.text.splitlines()[1])
        assert (header["tables"], header["omitted"]) == (kept, len(RANKED) - kept)  # what it holds and what it left
        assert pack.tokens <= cap or kept == 0  # the header is the floor, whatever the limit
        assert (pack.tokens, pack.max_tokens) == (estimate_tokens(pack.text), cap)
        sizes.append(kept)
    assert sizes == sorted(sizes) and sizes[0] == 0  # a larger limit never keeps fewer
    assert build_pack(everything, metrics=definitions, max_tokens=full.tokens).tables == full.tables


def test_a_limit_that_the_pack_exactly_fills_keeps_its_tables_and_one_token_less_does_not(tables, definitions):
    everything = list(tables.values())
    pack = build_pack(everything, metrics=definitions, max_tokens=700)
    assert 0 < len(pack.tables) < len(tables)

    assert build_pack(everything, metrics=definitions, max_tokens=pack.tokens).tables == pack.tables
    assert len(build_pack(everything, metrics=definitions, max_tokens=pack.tokens - 1).tables) < len(pack.tables)


@pytest.mark.parametrize("layers", [None, ["gold", "silver", "bronze"]])
@pytest.mark.parametrize("shift", [0, 1, 2])
def test_at_every_limit_the_pack_keeps_the_most_tables_that_fit_and_is_not_over_it(monkeypatch, shift, layers):
    """Twelve tables of known sizes, so that the number of tables that are left out has one digit and has two, and the
    size of the pack is to the byte what the test says. ``shift`` moves every size by a byte, to put the end of a pack
    on each of the three places that a token estimate rounds to."""
    sizes = [37 + shift, 5, 61, 12, 90, 3, 44, 71, 8, 53, 29, 16]
    tables = [SimpleNamespace(identifier=f"gold.t{number:02d}") for number in range(len(sizes))]
    monkeypatch.setattr(context, "_read", lambda table: context._Reading(table, layer="gold"))
    monkeypatch.setattr(context, "_block", lambda reading, readings, definitions, values, sql_name: {
        "table": reading.identifier, "pad": "x" * sizes[int(reading.identifier[-2:])]})
    blocks = [dump({"table": table.identifier, "pad": "x" * size}) for table, size in zip(tables, sizes)]

    def written_out(kept):
        header = {"format": CONTEXT_FORMAT, "omitted": len(tables) - kept, "tables": kept}
        if layers:
            header["layers"] = layers
        return "\n".join(["<lake_context>", dump(header), *blocks[:kept], "</lake_context>"])

    costs = [estimate_tokens(written_out(kept)) for kept in range(len(tables) + 1)]
    assert costs == sorted(costs) and len(set(costs)) == len(costs)  # each table that is added costs something
    for cost in costs:
        for limit in (cost - 1, cost, cost + 1):
            if limit < 0:
                continue
            kept = sum(1 for each in costs[1:] if each <= limit)  # the tables at the top that fit, and none below
            pack = build_pack(tables, max_tokens=limit, layers=layers)

            assert list(pack.tables) == [table.identifier for table in tables[:kept]], (limit, kept)
            assert pack.text == written_out(kept) and pack.tokens == costs[kept]
            assert pack.tokens <= limit or kept == 0


def test_a_pack_with_no_room_is_the_header_alone_and_says_that_every_table_was_left_out(tables, definitions):
    pack = build_pack(list(tables.values()), metrics=definitions, max_tokens=0)

    assert pack.tables == () and list(pack.omitted) == RANKED and pack.tokens > 0
    assert pack.text.splitlines()[2:-1] == []
    assert json.loads(pack.text.splitlines()[1]) == {"format": CONTEXT_FORMAT, "omitted": 7, "tables": 0}


def test_the_build_stops_at_the_limit_and_does_not_read_the_ledger_of_the_tables_below(
        tables, definitions, monkeypatch):
    built: list[str] = []
    real = context._verdict

    def counted(reading):
        built.append(reading.identifier)
        return real(reading)

    monkeypatch.setattr(context, "_verdict", counted)

    pack = build_pack(list(tables.values()), metrics=definitions, max_tokens=700)

    assert 0 < len(pack.tables) < len(tables)
    assert built == RANKED[:len(pack.tables) + 1]  # the one that did not fit was built to be measured, and no more


def test_the_default_limit_is_twenty_thousand_tokens_and_a_limit_has_to_be_a_whole_number_of_at_least_zero(tables):
    assert DEFAULT_CONTEXT_TOKENS == 20_000
    assert build_pack(list(tables.values())).max_tokens == 20_000
    for wrong in (-1, 1.5, "5", None, True):
        with pytest.raises(ValueError, match="max_tokens must be a whole number of at least 0"):
            build_pack(list(tables.values()), max_tokens=wrong)


def test_the_estimate_of_the_tokens_is_the_bytes_over_three_rounded_up():
    assert BYTES_PER_TOKEN == 3
    assert [estimate_tokens(text) for text in ("", "a", "abc", "abcd", "\u00e9", "\u20ac", "\u20aca", "x" * 300)] == [
        0, 1, 1, 2, 1, 1, 2, 100]


def test_a_pack_gives_the_block_that_a_message_takes_with_the_breakpoint_of_the_cache_and_what_a_transcript_keeps(
        tables, definitions):
    pack = build_pack(list(tables.values()), metrics=definitions)

    assert pack.block() == {"type": "text", "text": pack.text, "cache_control": {"type": "ephemeral"}}
    kept = pack.as_dict()
    assert list(kept) == ["format", "tables", "omitted", "estimated_tokens", "max_tokens", "digest"]
    assert kept["tables"] == RANKED and kept["omitted"] == [] and kept["estimated_tokens"] == pack.tokens
    assert len(kept["digest"]) == 16 and "text" not in kept and pack.text not in json.dumps(kept)


def test_the_name_to_use_in_sql_is_in_the_block_when_one_is_given(tables, definitions):
    names = {"gold.gold_revenue": '"gold"."gold_revenue"'}
    blocks = blocks_of(build_pack(list(tables.values()), metrics=definitions, sql_names=names))

    assert blocks[0]["sql_name"] == '"gold"."gold_revenue"' and all("sql_name" not in block for block in blocks[1:])


# ---------------------------------------------------------------------- what changes


def test_the_freshness_of_a_table_is_when_its_snapshot_was_committed_and_the_release_that_holds_it(tables):
    exposed = tables["gold.gold_revenue"]
    iceberg = exposed.load()
    committed = dt.datetime.fromtimestamp(iceberg.current_snapshot().timestamp_ms / 1000, tz=dt.timezone.utc)

    latest = freshness_of(exposed, None, None)
    pinned = freshness_of(exposed, iceberg.current_snapshot().snapshot_id, "r7")

    assert latest == {"table": "gold.gold_revenue", "committed_at": committed.strftime("%Y-%m-%dT%H:%M:%SZ"),
                      "release": None}
    assert pinned == {**latest, "release": "r7"}


def test_a_table_that_has_no_snapshot_at_all_has_no_time_to_tell_and_keeps_its_release(tables, monkeypatch):
    exposed = dataclasses.replace(tables["demo.rides"])
    monkeypatch.setattr(exposed, "load", lambda: SimpleNamespace(current_snapshot=lambda: None))

    assert freshness_of(exposed, None, "r1") == {"table": "demo.rides", "committed_at": None, "release": "r1"}


def test_a_table_that_cannot_be_read_or_has_no_snapshot_has_no_time_to_tell(tables, monkeypatch):
    exposed = tables["demo.rides"]
    monkeypatch.setattr(exposed, "load", lambda: (_ for _ in ()).throw(OSError("gone")))

    assert freshness_of(exposed, None, None) == {"table": "demo.rides", "committed_at": None, "release": None}
    assert freshness_of(tables["gold.gold_revenue"], 1, None)["committed_at"] is None  # a snapshot that does not exist


def test_the_note_of_freshness_is_tagged_one_line_for_each_table_and_none_when_there_is_no_table():
    rows = [{"table": "a.b", "committed_at": "2026-01-01T00:00:00Z", "release": "r1"},
            {"table": "a.c", "committed_at": None, "release": None}]

    assert freshness_note(rows) == (
        '<data_freshness>\n{"committed_at":"2026-01-01T00:00:00Z","release":"r1","table":"a.b"}\n'
        '{"committed_at":null,"release":null,"table":"a.c"}\n</data_freshness>')
    assert freshness_note([]) is None


def test_the_freshness_of_a_pack_is_outside_it_so_that_it_can_change_while_the_pack_does_not(tables, definitions):
    pack = build_pack(list(tables.values()), metrics=definitions)
    note = freshness_note([freshness_of(tables[name], None, None) for name in pack.tables])

    assert "committed_at" in note and "committed_at" not in pack.text
    assert note.count("\n") == len(pack.tables) + 1
