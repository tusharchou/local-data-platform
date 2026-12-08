"""The JSONL source: newline-delimited JSON read into Arrow, its ``columns``, and the JSONLToIceberg route.

Every file is written by the test, so there are no fixtures and no network. ``test_app_events.py`` runs the restaurant
example's events through the route.
"""

import datetime as dt
import gzip
import json
import logging
from decimal import Decimal
from pathlib import Path

import pyarrow as pa
import pytest

from local_data_platform import Config, SupportedFormat
from local_data_platform.cli import main
from local_data_platform.etl import run_config
from local_data_platform.events import dataset_ref
from local_data_platform.exceptions import ConfigError, DataQualityError, TableNotFound
from local_data_platform.format.iceberg import Iceberg
from local_data_platform.format.jsonl import JSONL, TYPES_HELP, column_problems
from local_data_platform.pipeline.builders import jsonl_from_config
from local_data_platform.pipeline.registry import create_pipeline, get_pipeline_class, make_route
from local_data_platform.spec import FORMATS, json_schema, plan, validate_spec

LOGGER = "local_data_platform.format.jsonl"


def write(path: Path, *lines: object) -> Path:
    """A JSONL file. A dict is a line of JSON, and a string is a line as it is."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join((line if isinstance(line, str) else json.dumps(line)) + "\n" for line in lines))
    return path


def types(table: pa.Table) -> dict[str, str]:
    return {field.name: str(field.type) for field in table.schema}


# --------------------------------------------------------------------------- reading a file


def test_without_columns_the_reader_works_out_a_type_for_each_key(tmp_path):
    path = write(tmp_path / "e.jsonl",
                 {"id": 1, "price": 2.5, "ok": True, "name": "a", "at": "2026-08-01T10:00:00Z"},
                 {"id": 2, "price": 3, "ok": False, "name": "b", "at": "2026-08-01 11:30:15"})

    table = JSONL("events", path).get()

    assert types(table) == {"id": "int64", "price": "double", "ok": "bool", "name": "string", "at": "timestamp[s]"}
    assert table.column("price").to_pylist() == [2.5, 3.0]
    assert table.column("at").to_pylist() == [dt.datetime(2026, 8, 1, 10, 0), dt.datetime(2026, 8, 1, 11, 30, 15)]
    assert JSONL("events", path).format == "JSONL"


def test_a_line_that_leaves_a_key_out_has_a_null_there_and_the_columns_are_the_keys_of_every_line(tmp_path):
    path = write(tmp_path / "e.jsonl", {"a": 1}, {"b": "x"}, {"a": 2, "c": True})

    table = JSONL("events", path).get()

    assert table.column_names == ["a", "b", "c"]
    assert table.to_pylist() == [{"a": 1, "b": None, "c": None}, {"a": None, "b": "x", "c": None},
                                 {"a": 2, "b": None, "c": True}]


def test_a_bom_crlf_blank_lines_and_a_missing_final_newline_are_fine(tmp_path):
    path = tmp_path / "e.jsonl"
    path.write_bytes(b'\xef\xbb\xbf{"a": 1}\r\n\r\n{"a": 2}')

    assert JSONL("events", path).get().column("a").to_pylist() == [1, 2]


def test_a_compressed_file_is_decompressed(tmp_path):
    path = tmp_path / "e.jsonl.gz"
    path.write_bytes(gzip.compress(b'{"a": 1}\n{"a": 2}\n'))

    assert JSONL("events", path).get().column("a").to_pylist() == [1, 2]


def test_a_relative_path_resolves_against_base_dir(tmp_path):
    write(tmp_path / "landing" / "e.jsonl", {"a": 1})

    source = JSONL("events", "landing/e.jsonl", base_dir=tmp_path)

    assert source.path == (tmp_path / "landing" / "e.jsonl").resolve() and source.get().num_rows == 1


def test_a_file_that_is_not_there_is_named(tmp_path):
    with pytest.raises(FileNotFoundError, match="JSONL file not found: " + str(tmp_path / "gone.jsonl")):
        JSONL("events", "gone.jsonl", base_dir=tmp_path).get()
    with pytest.raises(FileNotFoundError, match="JSONL file not found"):
        JSONL("events", tmp_path).get()  # a folder is not a file


def test_a_jsonl_source_is_read_only(tmp_path):
    with pytest.raises(TableNotFound, match="cannot be written"):
        JSONL("events", tmp_path / "e.jsonl").put(pa.table({"a": [1]}))


@pytest.mark.parametrize("content", [b"", b"\n\n", gzip.compress(b"")], ids=["empty", "blank lines", "empty gzip"])
def test_a_file_with_no_lines_is_a_table_with_no_rows_and_the_declared_columns(tmp_path, content):
    path = tmp_path / ("e.jsonl.gz" if content.startswith(b"\x1f") else "e.jsonl")
    path.write_bytes(content)

    assert JSONL("events", path).get().num_rows == 0
    declared = JSONL("events", path, columns={"at": "timestamp[ms]", "n": "int64"}).get()
    assert declared.num_rows == 0 and types(declared) == {"at": "timestamp[ms]", "n": "int64"}


# --------------------------------------------------------------------------- columns


def test_columns_pin_the_type_and_come_first_in_the_order_given(tmp_path):
    path = write(tmp_path / "e.jsonl",
                 {"extra": "x", "n": 1, "at": "2026-08-01T10:00:00.250Z"},
                 {"n": 2, "at": "2026-08-01T10:00:01.5Z"})

    table = JSONL("events", path, columns={"at": "timestamp[ms]", "missing": "string", "n": "int64"}).get()

    assert table.column_names == ["at", "missing", "n", "extra"]
    assert types(table) == {"at": "timestamp[ms]", "missing": "string", "n": "int64", "extra": "string"}
    assert table.column("at").to_pylist() == [dt.datetime(2026, 8, 1, 10, 0, 0, 250000),
                                              dt.datetime(2026, 8, 1, 10, 0, 1, 500000)]
    assert table.column("missing").to_pylist() == [None, None]
    assert table.column("extra").to_pylist() == ["x", None]


def test_a_declared_column_has_its_type_in_a_file_that_has_no_line_with_it(tmp_path):
    columns = {"at": "timestamp[ms]", "n": "int64", "note": "string"}
    full = write(tmp_path / "full.jsonl", {"at": "2026-08-01T10:00:00.250Z", "n": 1, "note": "x"})
    bare = write(tmp_path / "bare.jsonl", {"at": "2026-08-02T10:00:00.250Z"})

    assert types(JSONL("events", full, columns=columns).get()) == types(JSONL("events", bare, columns=columns).get())


def test_without_columns_one_timestamp_with_a_fraction_makes_the_whole_column_text(tmp_path):
    path = write(tmp_path / "e.jsonl", {"at": "2026-08-01T10:00:00Z"}, {"at": "2026-08-01T10:00:01.250Z"})

    assert types(JSONL("events", path).get()) == {"at": "string"}
    assert types(JSONL("events", path, columns={"at": "timestamp[ms]"}).get()) == {"at": "timestamp[ms]"}


def test_an_offset_is_converted_to_utc_and_a_time_with_no_zone_is_taken_as_utc(tmp_path):
    path = write(tmp_path / "e.jsonl", {"at": "2026-08-01T10:00:00.500+05:30"}, {"at": "2026-08-01T10:00:00.500"},
                 {"at": "2026-08-01T10:00:00.500Z"})

    table = JSONL("events", path, columns={"at": "timestamp[ms]"}).get()

    assert table.column("at").to_pylist() == [dt.datetime(2026, 8, 1, 4, 30, 0, 500000),
                                              dt.datetime(2026, 8, 1, 10, 0, 0, 500000),
                                              dt.datetime(2026, 8, 1, 10, 0, 0, 500000)]


def test_a_key_that_is_null_on_every_line_is_left_out_unless_it_is_declared(tmp_path, caplog):
    path = write(tmp_path / "e.jsonl", {"a": 1, "coupon": None, "tip": None}, {"a": 2, "coupon": None, "tip": None})
    caplog.set_level(logging.INFO, logger=LOGGER)

    table = JSONL("events", path).get()

    assert table.column_names == ["a"]
    [message] = [record.getMessage() for record in caplog.records if "left out" in record.getMessage()]
    assert "['coupon', 'tip']" in message and "Declare them in 'columns'" in message
    kept = JSONL("events", path, columns={"coupon": "string"}).get()
    assert kept.column_names == ["coupon", "a"] and types(kept)["coupon"] == "string"  # tip is still left out
    assert kept.column("coupon").null_count == 2


def test_nothing_is_logged_about_a_key_when_none_is_left_out(tmp_path, caplog):
    path = write(tmp_path / "e.jsonl", {"a": 1, "b": None}, {"a": 2, "b": "x"})
    caplog.set_level(logging.INFO, logger=LOGGER)

    table = JSONL("events", path).get()

    assert table.column_names == ["a", "b"]
    assert not [record for record in caplog.records if "left out" in record.getMessage()]


def test_an_object_is_a_struct_and_a_list_is_a_list(tmp_path):
    path = write(tmp_path / "e.jsonl", {"where": {"city": "Pune", "floor": 2}, "tags": ["a", "b"]},
                 {"where": None, "tags": []})

    table = JSONL("events", path).get()

    assert types(table) == {"where": "struct<city: string, floor: int64>", "tags": "list<item: string>"}


@pytest.mark.parametrize("declared, value, expected", [
    ("string", "x", "x"), ("large_string", "x", "x"), ("bool", True, True), ("int8", 7, 7), ("int32", 7, 7),
    ("int64", 7, 7), ("uint16", 7, 7), ("float", 1.5, 1.5), ("double", 2, 2.0),
    ("decimal128(10, 2)", "12.50", Decimal("12.50")),
    ("timestamp[s]", "2026-08-01T10:00:00Z", dt.datetime(2026, 8, 1, 10, 0)),
    ("timestamp[ms]", "2026-08-01T10:00:00.250Z", dt.datetime(2026, 8, 1, 10, 0, 0, 250000)),
    ("timestamp[us]", "2026-08-01T10:00:00.123456Z", dt.datetime(2026, 8, 1, 10, 0, 0, 123456)),
    ("timestamp[ms, tz=UTC]", "2026-08-01T10:00:00.500+05:30",
     dt.datetime(2026, 8, 1, 4, 30, 0, 500000, tzinfo=dt.timezone.utc)),
])
def test_every_type_that_columns_accepts_reads_its_values(tmp_path, declared, value, expected):
    path = write(tmp_path / "e.jsonl", {"v": value})

    table = JSONL("events", path, columns={"v": declared}).get()

    assert table.column("v").to_pylist() == [expected] and str(table.schema.field("v").type) != "null"


@pytest.mark.parametrize("lines, columns, reason", [
    (['{"a": 1}', "not json"], None, "JSON parse error"),
    (['{"a": 1}', '{"a": "x"}'], None, "row 1"),
    (['{"a": 1}', "3"], None, "JSON parse error"),
    (['{"a": 1}', '{"a": 2'], None, "JSON parse error"),
    (['{"n": "seven"}'], {"n": "int64"}, "n"),
    (['{"n": 2.5}'], {"n": "int64"}, "2.5"),
    (['{"at": "yesterday"}'], {"at": "timestamp[ms]"}, "yesterday"),
    (['{"at": "2026-08-01T10:00:00.123456Z"}'], {"at": "timestamp[ms]"}, "2026-08-01T10:00:00.123456Z"),
    (['{"at": 1785578400000}'], {"at": "timestamp[ms]"}, "at"),
])
def test_a_line_that_does_not_fit_is_a_value_error_that_names_the_file(tmp_path, lines, columns, reason):
    path = write(tmp_path / "bad.jsonl", *lines)

    with pytest.raises(ValueError) as error:
        JSONL("events", path, columns=columns).get()

    assert str(error.value).startswith(f"JSONL file {path} cannot be read: ") and reason in str(error.value)
    assert isinstance(error.value.__cause__, pa.ArrowInvalid), "the error of pyarrow is the cause, for ldp -v"


# --------------------------------------------------------------------------- what columns may say


@pytest.mark.parametrize("columns, message", [
    ([], "columns: must be an object of column names and types"),
    ({}, "columns: must be an object of column names and types"),
    ("event_ts", "columns: must be an object of column names and types"),
    ({"a": "nope"}, "columns.a: unknown pyarrow type 'nope'"),
    ({"a": 5}, "columns.a: a column type must be a pyarrow type string"),
    ({"a": "date32"}, "columns.a: cannot be date32"),
    ({"a": "timestamp[ns]"}, "columns.a: cannot be timestamp[ns]"),
    ({"a": "binary"}, "columns.a: cannot be binary"),
    ({"": "string"}, "columns: has a column name that is not a non-empty string"),
    ({"  ": "string"}, "columns: has a column name that is not a non-empty string"),
    ({1: "int64"}, "columns: has a column name that is not a non-empty string, 1"),
])
def test_columns_that_cannot_be_read_are_a_config_error_that_names_the_column(columns, message):
    with pytest.raises(ConfigError) as error:
        JSONL("events", "e.jsonl", columns=columns)

    assert str(error.value).startswith("JSONL dataset 'events': ") and message in str(error.value)


def test_every_problem_of_columns_is_reported_together_and_the_types_are_listed():
    found = column_problems({"a": "nope", "b": "date32", "c": "int64"})

    assert [where for where, _ in found] == [".a", ".b"]
    assert TYPES_HELP in found[1][1] and column_problems(None) == [] and column_problems({"a": pa.int32()}) == []
    with pytest.raises(ConfigError) as error:
        JSONL("events", "e.jsonl", columns={"a": "nope", "b": "date32"})
    assert "columns.a:" in str(error.value) and "; columns.b:" in str(error.value)


def test_a_pyarrow_type_is_as_good_as_its_name_and_a_path_is_needed(tmp_path):
    assert JSONL("events", "e.jsonl", columns={"n": pa.int32()}).columns == pa.schema([("n", pa.int32())])
    with pytest.raises(ConfigError, match="needs a path"):
        JSONL("events", "")


# --------------------------------------------------------------------------- the block of a config


def config_for(folder: Path, source: dict | None = None, target: dict | None = None, **metadata) -> Config:
    block = {"name": "events", "format": "JSONL", "path": "e.jsonl", **(source or {})}
    goal = {"name": "events", "format": "ICEBERG", "catalog": {"identifier": "raw", "warehouse_path": "wh"},
            **(target or {})}
    return Config.from_dict({"identifier": "events", "metadata": {"source": block, "target": goal, **metadata}},
                            base_dir=folder)


def test_jsonl_from_config_reads_the_block_and_warns_about_keys_it_ignores(tmp_path, caplog):
    config = config_for(tmp_path, {"columns": {"n": "int64"}, "sheet": "Sales"})
    caplog.set_level(logging.WARNING)

    source = jsonl_from_config(config)

    assert source.path == tmp_path / "e.jsonl" and source.columns == pa.schema([("n", pa.int64())])
    assert any("keys ['sheet'] are not used" in record.getMessage() for record in caplog.records)
    with pytest.raises(ConfigError, match="expected 'JSONL'"):
        jsonl_from_config(config, "target")


@pytest.mark.parametrize("source, message", [
    ({"path": None}, "missing 'path'"), ({"name": None}, "missing 'name'"),
    ({"columns": {"n": "nope"}}, "columns.n: unknown pyarrow type"),
])
def test_jsonl_from_config_needs_a_name_and_a_path_and_readable_columns(tmp_path, source, message):
    with pytest.raises(ConfigError, match=message):
        jsonl_from_config(config_for(tmp_path, source))


# --------------------------------------------------------------------------- the spec


def spec(**source) -> dict:
    return {"identifier": "events", "metadata": {
        "source": {"name": "events", "format": "JSONL", "path": "e.jsonl", **source},
        "target": {"name": "events", "format": "ICEBERG", "catalog": {"identifier": "raw", "warehouse_path": "wh"}}}}


def test_jsonl_is_a_known_format_with_a_route_to_iceberg():
    assert "JSONL" in FORMATS and SupportedFormat.JSONL.value == "JSONL"
    assert get_pipeline_class(*make_route("JSONL", "ICEBERG")).__name__ == "JSONLToIceberg"
    assert get_pipeline_class(*make_route("jsonl", "iceberg")).__name__ == "JSONLToIceberg"


def test_a_jsonl_source_with_columns_is_valid_and_lower_case_is_fine():
    assert validate_spec(spec(columns={"event_ts": "timestamp[ms]", "n": "int64"})) == []
    assert validate_spec(spec(format="jsonl")) == []


def test_a_jsonl_target_is_refused_and_the_message_says_where_to_write():
    data = spec()
    data["metadata"]["target"] = {"name": "events", "format": "JSONL", "path": "out.jsonl"}

    assert [str(error) for error in validate_spec(data)] == [
        "metadata.target.format: JSONL is a source format only; write to ICEBERG instead"]


def test_bad_columns_are_reported_with_the_path_of_each_column():
    messages = [str(error) for error in validate_spec(spec(columns={"a": "nope", "b": "date32", "c": "int64"}))]

    assert len(messages) == 2
    assert messages[0].startswith("metadata.source.columns.a: unknown pyarrow type 'nope'")
    assert messages[1].startswith("metadata.source.columns.b: cannot be date32")
    [only] = [str(error) for error in validate_spec(spec(columns=["a"]))]
    assert only.startswith("metadata.source.columns: must be an object of column names and types")


def test_a_jsonl_source_needs_a_path():
    assert "metadata.source.path: is required" in [str(error) for error in validate_spec(spec(path=None))]


def test_an_http_address_is_refused_for_a_jsonl_source():
    messages = [str(error) for error in validate_spec(spec(path="https://example.com/e.jsonl"))]

    assert messages == ["metadata.source.path: is an http(s) address, which only a CSV source can read"]


def test_the_json_schema_knows_columns_and_agrees_with_validate_spec():
    jsonschema = pytest.importorskip("jsonschema")
    validator = jsonschema.Draft202012Validator(json_schema())

    assert not list(validator.iter_errors(spec(columns={"event_ts": "timestamp[ms]"})))
    assert list(validator.iter_errors(spec(columns={})))  # at least one column
    assert list(validator.iter_errors(spec(columns=["a"])))
    assert list(validator.iter_errors(spec(columns={"a": ""}))) and list(validator.iter_errors(spec(columns={"a": 3})))
    for written in ("JSONL", "jsonl"):
        target = spec()
        target["metadata"]["target"] = {"name": "events", "format": written, "path": "out.jsonl"}
        assert list(validator.iter_errors(target)) and validate_spec(target), written


def test_ldp_plan_names_the_route(tmp_path):
    folder = tmp_path / "cfg"
    folder.mkdir()
    (folder / "events.json").write_text(json.dumps(spec(columns={"n": "int64"})))

    result = plan(folder / "events.json")

    assert (result["valid"], result["route"], result["pipeline"]) == (True, "JSONL -> ICEBERG", "JSONLToIceberg")


# --------------------------------------------------------------------------- the route


def table_of(folder: Path) -> Iceberg:
    return Iceberg("events", {"identifier": "raw", "warehouse_path": str(folder / "wh")})


def test_jsonl_to_iceberg_loads_the_lines_with_the_declared_types(tmp_path):
    write(tmp_path / "e.jsonl",
          {"id": "a", "at": "2026-08-01T10:00:00.250Z", "n": 2},
          {"id": "b", "at": "2026-08-01T10:00:01.500Z"})
    config = config_for(tmp_path, {"columns": {"id": "string", "at": "timestamp[ms]", "n": "int64"}})

    result = create_pipeline(config).run()

    assert (result.rows_read, result.rows_written) == (2, 2)
    table = table_of(tmp_path).get()
    assert types(table) == {"id": "string", "at": "timestamp[us]", "n": "int64"}  # Iceberg keeps microseconds
    assert sorted(table.to_pylist(), key=lambda row: row["id"]) == [
        {"id": "a", "at": dt.datetime(2026, 8, 1, 10, 0, 0, 250000), "n": 2},
        {"id": "b", "at": dt.datetime(2026, 8, 1, 10, 0, 1, 500000), "n": None}]


def test_a_window_picks_the_file_of_its_day_and_the_same_window_again_is_skipped(tmp_path):
    for number in (1, 2):
        write(tmp_path / f"e_2026-08-0{number}.jsonl", {"id": f"d{number}", "n": number})
    source = {"path": "e_{window_start:%Y-%m-%d}.jsonl", "columns": {"id": "string", "n": "int64"}}
    config = config_for(tmp_path, source, window={"size": "day"})

    first = run_config(config, window="2026-08-01/2026-08-02")
    second = run_config(config, window="2026-08-02/2026-08-03")
    again = run_config(config, window="2026-08-01/2026-08-02")

    assert (first.status, second.status, again.status) == ("published", "published", "skipped_duplicate")
    assert sorted(row["id"] for row in table_of(tmp_path).get().to_pylist()) == ["d1", "d2"]
    with pytest.raises(FileNotFoundError, match="e_2026-08-03.jsonl"):
        run_config(config, window="2026-08-03/2026-08-04")


def test_a_replayed_file_is_not_deduplicated_by_a_plain_run(tmp_path):
    write(tmp_path / "e.jsonl", {"id": "a"})
    config = config_for(tmp_path, {"columns": {"id": "string"}})

    create_pipeline(config).run()
    create_pipeline(config).run()

    assert table_of(tmp_path).get().column("id").to_pylist() == ["a", "a"]  # a window is what makes a load exactly once


def test_quality_checks_block_a_bad_file_before_anything_is_written(tmp_path):
    write(tmp_path / "e.jsonl", {"id": "a", "n": 0}, {"id": "b", "n": 3})
    config = config_for(tmp_path, {"columns": {"id": "string", "n": "int64"}},
                        quality={"on_failure": "fail", "checks": [{"check": "range", "column": "n", "min": 1}]})

    with pytest.raises(DataQualityError):
        create_pipeline(config).run()

    assert not table_of(tmp_path).exists()


def test_run_events_name_the_file(tmp_path):
    path = write(tmp_path / "e.jsonl", {"a": 1})

    assert dataset_ref(JSONL("events", path)) == {"namespace": "file", "name": path.resolve().as_posix(),
                                                  "format": "JSONL"}


def test_ldp_run_loads_a_file_and_a_bad_file_ends_with_one_line(tmp_path, capsys):
    write(tmp_path / "e.jsonl", {"id": "a"}, "not json")
    (tmp_path / "events.json").write_text(json.dumps(spec()))

    assert main(["run", str(tmp_path / "events.json")]) == 1

    error = capsys.readouterr().err
    assert error.count("\n") == 1  # one line
    assert error.startswith(f"ldp: error: ValueError: JSONL file {tmp_path / 'e.jsonl'} cannot be read: ")
    write(tmp_path / "e.jsonl", {"id": "a"}, {"id": "b"})
    assert main(["run", str(tmp_path / "events.json")]) == 0
    assert "events: read 2 rows, wrote 2 rows" in capsys.readouterr().out
