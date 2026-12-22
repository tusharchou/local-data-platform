"""The read-only MCP server (``local_data_platform.mcp_server``, contract C6).

Covers the statement guard, the locked-down DuckDB sandbox (every setting checked for its
effect, not just its value), table discovery and the allowlist, the ten tools, the audit
log, the MCP protocol through the SDK's in-process client, the ``ldp mcp`` CLI hook, and
the scripted stdio client in ``examples/agent_client.py``.

Everything runs offline under ``tmp_path``. The native ``iceberg_scan`` path needs the
DuckDB ``iceberg`` extension already installed; tests that need it skip otherwise.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import logging
import subprocess
import sys
import time
import types
from dataclasses import dataclass
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

duckdb = pytest.importorskip("duckdb")

from local_data_platform import Config  # noqa: E402
from local_data_platform.contracts import Docs, apply_contract  # noqa: E402
from local_data_platform.exceptions import ConfigError  # noqa: E402
from local_data_platform.format.iceberg import Iceberg  # noqa: E402
from local_data_platform.logger import PACKAGE_LOGGER  # noqa: E402
from local_data_platform.mcp_server import (  # noqa: E402
    LakeTools,
    QueryRejected,
    add_cli,
    check_sql,
    discover_tables,
)
from local_data_platform.mcp_server.audit import AuditLog, iceberg_audit_sink  # noqa: E402
from local_data_platform.mcp_server.cli import main as mcp_main  # noqa: E402
from local_data_platform.mcp_server.cli import run_command  # noqa: E402
from local_data_platform.mcp_server.discovery import (  # noqa: E402
    ExposedTable,
    is_allowed,
    layer_of,
    parse_allowlist,
    redact,
)
from local_data_platform.mcp_server.guard import first_keyword  # noqa: E402
from local_data_platform.mcp_server.sandbox import DuckDBSandbox, local_path  # noqa: E402
from local_data_platform.table_profile import PROFILE_FIELDS, summarize_sql  # noqa: E402
from tests.conftest import BASE_TS  # noqa: E402
from tests.support import add_nan_table, near  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[1]
TOOL_NAMES = ["describe_table", "get_dataset", "list_metrics", "list_tables", "profile_table", "query", "query_metric",
              "sample_rows", "search_catalog", "table_history"]
SECRET_VALUE = "hunter2-do-not-leak"


# ---------------------------------------------------------------------- fixtures


@dataclass
class Lake:
    root: Path
    warehouse: Path
    configs: Path
    rides: Iceberg
    secret: Iceberg
    outside_csv: Path
    outside_parquet: Path

    @property
    def rides_location(self) -> str:
        return local_path(self.rides.table().location())

    @property
    def secret_location(self) -> str:
        return local_path(self.secret.table().location())


def _config(name: str, catalog: dict) -> dict:
    return {"identifier": f"{name}_config", "metadata": {
        "source": {"name": name, "format": "CSV", "path": f"data/{name}.csv"},
        "target": {"name": name, "format": "ICEBERG", "catalog": catalog}}}


@pytest.fixture
def lake(tmp_path, make_table) -> Lake:
    warehouse = tmp_path / "warehouse"
    catalog = {"identifier": "demo", "warehouse_path": str(warehouse)}
    rides = Iceberg("rides", catalog, partition_by=[{"column": "pickup_ts", "transform": "day"}])
    rides.put(make_table())
    secret = Iceberg("secret", catalog)
    secret.put(pa.table({"id": [1, 2], "password": [SECRET_VALUE, SECRET_VALUE]}))
    configs = tmp_path / "configs"
    configs.mkdir()
    relative = {"identifier": "demo", "warehouse_path": "../warehouse"}
    (configs / "rides.json").write_text(json.dumps(_config("rides", relative)))
    (configs / "secret.json").write_text(json.dumps(_config("secret", relative)))
    (configs / "sample_query.json").write_text(json.dumps({"query": "SELECT 1"}))  # not a dataset config
    outside = tmp_path / "outside"
    outside.mkdir()
    outside_csv = outside / "private.csv"
    outside_csv.write_text(f"id,password\n1,{SECRET_VALUE}\n")
    outside_parquet = outside / "private.parquet"
    pq.write_table(pa.table({"password": [SECRET_VALUE]}), outside_parquet)
    return Lake(tmp_path, warehouse, configs, rides, secret, outside_csv, outside_parquet)


@pytest.fixture
def tools(lake, tmp_path):
    lake_tools = LakeTools.from_sources([lake.configs], allow="demo.rides", audit_path=tmp_path / "audit.jsonl",
                                        max_rows=50, timeout_s=10)
    yield lake_tools
    lake_tools.close()


def _native_or_skip(lake_tools: LakeTools) -> None:
    if not lake_tools.sandbox.native_available:
        pytest.skip("the DuckDB iceberg extension is not installed (run once with install_extensions=True)")


def _ok(lake_tools: LakeTools, tool: str, **arguments) -> dict:
    outcome = lake_tools.call(tool, arguments)
    assert outcome.ok, outcome.data
    return outcome.data


def _refused(lake_tools: LakeTools, tool: str, **arguments):
    outcome = lake_tools.call(tool, arguments)
    assert not outcome.ok, f"{tool}({arguments}) should have been refused, got {outcome.data}"
    return outcome


# ---------------------------------------------------------------------- statement guard


ALLOWED_SQL = [
    "SELECT 1",
    "select 1;",
    "sElEcT 1",
    "  -- a comment first\n/* and another */ SELECT 1",
    "(SELECT 1) UNION ALL (SELECT 2)",
    "((SELECT 1))",
    "WITH a AS (SELECT 1 AS x) SELECT * FROM a",
    "WITH RECURSIVE t(n) AS (SELECT 1 UNION ALL SELECT n + 1 FROM t WHERE n < 3) SELECT * FROM t",
    "SELECT ';' AS semicolon, 'COPY x TO y' AS text",
    "SELECT 1 /* ; COPY (SELECT 1) TO 'x.csv' */",
    "SELECT 1 AS \"; DROP TABLE x\"",
    "SELECT $$;$$ AS dollar_quoted",
    # The keyword of a write as a name or in a string is not a write. These go through the walk of the guard.
    "SELECT update FROM (SELECT 1 AS \"update\")",
    "SELECT delete, insert FROM (SELECT 1 AS delete, 2 AS insert)",
    "SELECT * FROM (SELECT 1 AS merge) q",
    "WITH copy AS (SELECT 1 AS a) SELECT * FROM copy",
    "WITH update AS (SELECT 1 AS a) SELECT * FROM update",
    "WITH RECURSIVE t(update) AS (SELECT 1 UNION ALL SELECT update + 1 FROM t WHERE update < 3) SELECT * FROM t",
    "SELECT 1 AS update UNION ALL SELECT 2",
    "SELECT 'insert into t values (1)' AS s, 'update t set a = 1' AS u",
]

# DuckDB 1.x refuses these when it parses them. DuckDB 2.0 parses each as a SELECT and runs the write.
WRITING_QUERIES = {
    "cte_delete_inside": "WITH x AS (DELETE FROM t RETURNING *) SELECT * FROM x",
    "cte_insert_inside": "WITH x AS (INSERT INTO t VALUES (1) RETURNING *) SELECT * FROM x",
    "cte_insert_or_replace_inside": "WITH x AS (INSERT OR REPLACE INTO t VALUES (3) RETURNING *) SELECT * FROM x",
    "cte_update_inside": "WITH x AS (UPDATE t SET a = 1 RETURNING *) SELECT * FROM x",
    "cte_copy_query_inside": "WITH x AS (COPY (SELECT 1) TO 'x.csv') SELECT * FROM x",
    "cte_copy_table_inside": "WITH x AS (COPY t TO 'x.csv') SELECT * FROM x",
    "second_cte_deletes": "WITH a AS (SELECT 1 AS n), b AS (DELETE FROM t RETURNING *) SELECT * FROM a, b",
    "subquery_cte_deletes": "SELECT * FROM (WITH y AS (DELETE FROM t RETURNING *) SELECT * FROM y) q",
    "scalar_subquery_cte_deletes": "SELECT (WITH y AS (DELETE FROM t RETURNING *) SELECT count(*) FROM y)",
    "cte_delete_between_comments": "WITH x AS (/* a */ DELETE /* b */ FROM t RETURNING *) SELECT * FROM x",
    "cte_delete_in_lower_case": "with x as (delete from t returning *) select * from x",
}

REJECTED_SQL = {
    "copy": "COPY (SELECT 1) TO 'x.csv'",
    "copy_from": "COPY t FROM '/etc/passwd'",
    "attach": "ATTACH '/tmp/x.duckdb' AS x",
    "detach": "DETACH x",
    "install": "INSTALL httpfs",
    "force_install": "FORCE INSTALL httpfs",
    "load": "LOAD httpfs",
    "set": "SET enable_external_access = true",
    "set_lock": "SET lock_configuration = false",
    "reset": "RESET lock_configuration",
    "pragma": "PRAGMA version",
    "pragma_enable": "PRAGMA enable_external_access",
    "call": "CALL pragma_version()",
    "checkpoint": "CHECKPOINT",
    "vacuum": "VACUUM",
    "use": "USE memory",
    "explain": "EXPLAIN SELECT 1",
    "describe": "DESCRIBE SELECT 1",
    "show": "SHOW TABLES",
    "summarize": "SUMMARIZE SELECT 1",
    "from_first": "FROM range(3)",
    "values": "VALUES (1)",
    "table": "TABLE demo.rides",
    "pivot": "PIVOT (SELECT 1 AS a) ON a",
    "create": "CREATE TABLE t AS SELECT 1",
    "create_secret": "CREATE SECRET s (TYPE S3, KEY_ID 'a', SECRET 'b')",
    "create_macro": "CREATE MACRO m() AS TABLE SELECT 1",
    "insert": "INSERT INTO t VALUES (1)",
    "update": "UPDATE t SET a = 1",
    "delete": "DELETE FROM t",
    "drop": "DROP VIEW demo.rides",
    "alter": "ALTER VIEW demo.rides RENAME TO x",
    "export": "EXPORT DATABASE '/tmp/x'",
    "import": "IMPORT DATABASE '/etc'",
    "begin": "BEGIN TRANSACTION",
    "prepare": "PREPARE p AS SELECT 1",
    "execute": "EXECUTE p",
    "set_variable": "SET VARIABLE x = 1",
    "multi": "SELECT 1; SELECT 2",
    "multi_write": "SELECT 1; COPY (SELECT 1) TO 'x.csv'",
    "multi_after_comment": "SELECT 1; -- harmless?\nCOPY (SELECT 1) TO 'x.csv'",
    "multi_semicolon_string": "SELECT ';'; COPY (SELECT 1) TO 'x.csv'",
    "comment_hides_keyword": "/* SELECT */ COPY (SELECT 1) TO 'x.csv'",
    "line_comment_hides_keyword": "-- SELECT\nCOPY (SELECT 1) TO 'x.csv'",
    "paren_copy": "(COPY (SELECT 1) TO 'x.csv')",
    "cte_insert": "WITH x AS (SELECT 1 AS a) INSERT INTO t SELECT * FROM x",
    "cte_copy": "WITH x AS (SELECT 1) COPY x TO 'x.csv'",
    **WRITING_QUERIES,
    "subquery_copy": "SELECT * FROM (COPY (SELECT 1) TO 'x.csv')",
    "select_into": "SELECT 1 INTO t",
    "quoted_select": "\"SELECT\" 1",
    "empty": "",
    "blank": "   \n\t",
    "comment_only": "-- nothing here",
    "garbage": "SELEC 1",
}


@pytest.mark.parametrize("sql", ALLOWED_SQL)
def test_guard_allows_one_select_or_with(sql):
    statement = check_sql(sql)
    assert statement.type == duckdb.StatementType.SELECT


@pytest.mark.parametrize("name", sorted(REJECTED_SQL))
def test_guard_rejects_everything_else(name):
    with pytest.raises(QueryRejected):
        check_sql(REJECTED_SQL[name])


def _duckdb_parses_a_write_in_a_cte() -> bool:
    try:
        duckdb.connect().extract_statements(WRITING_QUERIES["cte_delete_inside"])
    except duckdb.Error:
        return False
    return True


@pytest.mark.skipif(not _duckdb_parses_a_write_in_a_cte(),
                    reason="DuckDB before 2.0 refuses a write in a CTE when it parses it, so the walk is not reached")
@pytest.mark.parametrize("name", sorted(WRITING_QUERIES))
def test_guard_walks_a_select_that_holds_a_write_and_says_so(name):
    assert duckdb.connect().extract_statements(WRITING_QUERIES[name])[0].type == duckdb.StatementType.SELECT
    with pytest.raises(QueryRejected, match="writes with INSERT, UPDATE, DELETE or COPY"):
        check_sql(WRITING_QUERIES[name])


def test_guard_refuses_a_text_with_the_keyword_of_a_write_when_duckdb_cannot_show_it_only_reads():
    class CannotSerialize:
        def __init__(self, real):
            self.real = real

        def extract_statements(self, sql):
            return self.real.extract_statements(sql)

        def execute(self, *arguments):
            raise duckdb.Error("cannot serialize")

    with pytest.raises(QueryRejected, match="cannot show that this one only reads"):
        check_sql("SELECT update FROM (SELECT 1 AS \"update\")", CannotSerialize(duckdb.connect()))
    # A text without the keyword of a write is never walked, so it goes through whatever the connection does.
    assert check_sql("SELECT 1", CannotSerialize(duckdb.connect())).type == duckdb.StatementType.SELECT


def test_guard_rejects_non_strings_and_huge_sql():
    with pytest.raises(QueryRejected, match="string"):
        check_sql(None)
    with pytest.raises(QueryRejected, match="limit"):
        check_sql("SELECT 1 " + " " * 100_001)


def test_first_keyword_skips_comments_and_parentheses():
    assert first_keyword("/* x */ -- y\n ( ( select 1))") == "select"
    assert first_keyword("  WITH a AS (SELECT 1) SELECT 1") == "with"
    assert first_keyword("-- only a comment") == ""
    assert first_keyword("pragma version") == "pragma"


def test_the_locked_sandbox_refuses_a_write_in_a_cte_and_answers_a_query_that_only_names_one(tools):
    def rows() -> list[dict]:
        return tools.sandbox.query("SELECT count(*) AS n FROM demo.rides", max_rows=5, timeout_s=5).table.to_pylist()

    before = rows()
    for sql in WRITING_QUERIES.values():
        with pytest.raises(QueryRejected):
            tools.sandbox.query(sql.replace(" t ", " demo.rides ").replace(" t)", " demo.rides)"), max_rows=5,
                                timeout_s=5)
    named = tools.sandbox.query("SELECT update FROM (SELECT 1 AS \"update\")", max_rows=5, timeout_s=5)
    assert named.table.to_pylist() == [{"update": 1}]
    assert rows() == before


def test_import_database_is_refused_before_duckdb_parses_it(tmp_path):
    # DuckDB's parser reads <dir>/schema.sql while parsing IMPORT DATABASE, so the guard must stop it first.
    target = tmp_path / "dump"
    target.mkdir()
    (target / "schema.sql").write_text("CREATE TABLE leaked AS SELECT 42;")
    with pytest.raises(QueryRejected, match="IMPORT"):
        check_sql(f"IMPORT DATABASE '{target}'")


# ---------------------------------------------------------------------- sandbox


def test_sandbox_settings_read_back_locked(tools, lake):
    _native_or_skip(tools)
    settings = tools.sandbox.settings()
    assert settings["enable_external_access"] == "false"
    assert settings["lock_configuration"] == "true"
    assert settings["autoinstall_known_extensions"] == "false"
    assert settings["autoload_known_extensions"] == "false"
    assert settings["allow_persistent_secrets"] == "false"
    assert settings["allowed_configs"] == "[]"
    assert settings["temp_directory"] == ""
    # Only the allowlisted table's folder: not the warehouse root (SQLite catalog) or other tables.
    assert tools.sandbox.allowed_directories == [lake.rides_location + "/"]


@pytest.mark.parametrize("statement", [
    "SET enable_external_access = true",
    "SET lock_configuration = false",
    "RESET lock_configuration",
    "SET allowed_directories = ['/']",
    "SET threads = 1",
])
def test_lock_configuration_blocks_changes_even_past_the_guard(tools, statement):
    # Bypass the guard on purpose: DuckDB itself must refuse to loosen the sandbox.
    with pytest.raises(duckdb.Error, match="locked"):
        tools.sandbox._con.execute(statement)


@pytest.mark.parametrize("statement", ["INSTALL httpfs", "LOAD httpfs", "ATTACH '{outside}/x.duckdb' AS x",
                                       "CREATE SECRET s (TYPE S3, KEY_ID 'a', SECRET 'b')"])
def test_external_access_blocks_extensions_and_attach_past_the_guard(tools, lake, statement):
    with pytest.raises(duckdb.Error):
        tools.sandbox._con.execute(statement.format(outside=lake.outside_csv.parent))
    assert not (lake.outside_csv.parent / "x.duckdb").exists()


def _denied_sql(lake: Lake) -> dict[str, str]:
    rides, secret = lake.rides_location, lake.secret_location
    return {
        "read_csv /etc/passwd": "SELECT * FROM read_csv('/etc/passwd')",
        "read_csv_auto /etc/passwd": "SELECT * FROM read_csv_auto('/etc/passwd', header = false)",
        "read_text /etc/hosts": "SELECT * FROM read_text('/etc/hosts')",
        "read_blob file uri": "SELECT * FROM read_blob('file:///etc/passwd')",
        "read_parquet outside": f"SELECT * FROM read_parquet('{lake.outside_parquet}')",
        "read_csv outside": f"SELECT * FROM read_csv('{lake.outside_csv}')",
        "glob root": "SELECT * FROM glob('/*')",
        "glob home": "SELECT * FROM glob('~/*')",
        "catalog database": f"SELECT * FROM read_blob('{lake.warehouse}/demo_catalog.db')",
        "other table files": f"SELECT * FROM read_parquet('{secret}/data/**/*.parquet')",
        "other table iceberg_scan": f"SELECT * FROM iceberg_scan('{lake.secret.table().metadata_location}')",
        "dot-dot traversal": f"SELECT * FROM read_parquet('{rides}/../secret/data/**/*.parquet')",
        "dot-dot to outside": f"SELECT * FROM read_csv('{rides}/../../../outside/private.csv')",
        "glob traversal": f"SELECT * FROM glob('{rides}/../*')",
        "sibling prefix": f"SELECT * FROM read_csv('{rides}_extra/leak.csv')",
        "list with outside": f"SELECT * FROM read_csv(['{lake.outside_csv}'])",
    }


def test_file_functions_outside_the_allowed_tables_are_denied(tools, lake):
    _native_or_skip(tools)
    extra = Path(lake.rides_location + "_extra")
    extra.mkdir()
    (extra / "leak.csv").write_text(f"password\n{SECRET_VALUE}\n")
    for label, sql in _denied_sql(lake).items():
        outcome = _refused(tools, "query", sql=sql)
        assert outcome.status == "denied", (label, outcome.data)
        assert outcome.data["error"]["type"] == "AccessDenied", label
        assert SECRET_VALUE not in json.dumps(outcome.data), label


def test_file_functions_inside_an_allowed_table_work(tools, lake):
    _native_or_skip(tools)
    data = _ok(tools, "query", sql=f"SELECT count(*) AS n FROM read_parquet('{lake.rides_location}/data/**/*.parquet')")
    assert data["rows"] == [[6]]


def test_writes_fail_safely_and_leave_no_files(tools, lake):
    _native_or_skip(tools)
    rides = lake.rides_location
    attempts = [
        f"COPY (SELECT 1) TO '{rides}/stolen.csv'",
        f"EXPORT DATABASE '{rides}/export'",
        f"SELECT * FROM query('COPY (SELECT 1) TO ''{rides}/stolen.csv''')",
        f"SELECT * FROM json_execute_serialized_sql(json_serialize_sql('COPY (SELECT 1) TO ''{rides}/stolen.csv'''))",
        f"WITH x AS (SELECT 1 AS a) COPY x TO '{rides}/stolen.csv'",
        "CREATE VIEW demo.rides AS SELECT 1 AS hijacked",
    ]
    statuses = [_refused(tools, "query", sql=sql).status for sql in attempts]
    # The guard rejects the statements; query() and json_execute_serialized_sql() pass it as SELECTs, and DuckDB
    # then refuses to run anything but a SELECT inside them.
    assert statuses == ["rejected", "rejected", "error", "error", "rejected", "rejected"]
    assert not Path(rides, "stolen.csv").exists()
    assert not Path(rides, "export").exists()
    assert _ok(tools, "query", sql="SELECT count(*) FROM demo.rides")["rows"] == [[6]]


def test_python_variables_are_not_reachable_from_sql(tools):
    leaked_variable = pa.table({"password": [SECRET_VALUE]})  # noqa: F841 - what a replacement scan would find
    outcome = _refused(tools, "query", sql="SELECT * FROM leaked_variable")
    assert SECRET_VALUE not in json.dumps(outcome.data)


def test_allowed_select_returns_exact_rows(tools):
    data = _ok(tools, "query", sql="SELECT city, count(*) AS n, round(sum(fare), 2) AS fares FROM demo.rides "
                                   "GROUP BY city ORDER BY city")
    assert [column["name"] for column in data["columns"]] == ["city", "n", "fares"]
    assert data["rows"] == [["BKK", 2, 27.5], ["LDN", 2, 30.5], ["NYC", 2, 33.5]]
    assert data["truncated"] is False
    # The bare table name works too, and so do CTEs and time functions.
    assert _ok(tools, "query", sql="WITH r AS (SELECT * FROM rides) SELECT max(ride_id) FROM r")["rows"] == [[6]]


def test_row_cap_and_max_rows(tools):
    data = _ok(tools, "query", sql="SELECT * FROM range(1000)", max_rows=7)
    assert data["row_count"] == 7 and data["truncated"] is True and data["max_rows"] == 7
    data = _ok(tools, "query", sql="SELECT * FROM range(1000)", max_rows=10_000)
    assert data["row_count"] == 50 and data["max_rows"] == 50  # clamped to the server cap
    data = _ok(tools, "query", sql="SELECT * FROM range(3)")
    assert data["row_count"] == 3 and data["truncated"] is False


def test_query_timeout_interrupts(lake, tmp_path):
    with LakeTools.from_sources([lake.configs], allow="demo.rides", audit_path=tmp_path / "a.jsonl",
                                timeout_s=0.3) as lake_tools:
        outcome = _refused(lake_tools, "query",
                           sql="SELECT sum(a.range * b.range) FROM range(100000) a, range(1000000) b")
        assert outcome.status == "timeout"
        assert "timeout" in outcome.error
        # The connection is still usable after the interrupt.
        assert _ok(lake_tools, "query", sql="SELECT 42 AS x")["rows"] == [[42]]


def test_arrow_fallback_serves_the_same_rows(lake, tmp_path):
    with LakeTools.from_sources([lake.configs], allow="demo.rides", audit_path=tmp_path / "a.jsonl",
                                native=False) as lake_tools:
        assert lake_tools.sandbox.native_available is False
        assert lake_tools.sandbox.access("demo.rides") == "arrow"
        assert lake_tools.sandbox.allowed_directories == []
        assert _ok(lake_tools, "query", sql="SELECT count(*) FROM demo.rides")["rows"] == [[6]]
        assert _refused(lake_tools, "query", sql=f"SELECT * FROM read_csv('{lake.outside_csv}')").status == "denied"


def test_native_iceberg_scan_is_preferred(tools):
    _native_or_skip(tools)
    assert tools.sandbox.access("demo.rides") == "native"
    views = _ok(tools, "query", sql="SELECT sql FROM duckdb_views() WHERE view_name = 'rides' "
                                    "AND schema_name = 'demo'")
    assert "iceberg_scan" in views["rows"][0][0]


def test_the_sandbox_keeps_nan_rows_where_duckdb_has_the_setting(tools):
    # DuckDB 2.0.1 skips a Parquet row group on its min and max statistics, which pyarrow (so pyiceberg) writes without
    # NaN, unless parquet_can_have_nan is true. DuckDB 1.5.6 has no such setting, and the sandbox leaves it out.
    with duckdb.connect() as connection:
        has_setting = bool(connection.execute(
            "SELECT 1 FROM duckdb_settings() WHERE name = 'parquet_can_have_nan'").fetchall())
    assert tools.sandbox.settings().get("parquet_can_have_nan") == ("true" if has_setting else None)


def test_the_sandbox_refuses_to_start_when_the_nan_setting_did_not_take_effect(lake, tmp_path, monkeypatch):
    # The setting is read back with the others when the configuration is locked. The stand-in reports it as false, as a
    # DuckDB that ignored the SET would, and it does so whether or not this DuckDB has the setting.
    read_back = DuckDBSandbox.settings
    monkeypatch.setattr(DuckDBSandbox, "settings", lambda self: {**read_back(self), "parquet_can_have_nan": "false"})

    with pytest.raises(RuntimeError, match="parquet_can_have_nan"):
        LakeTools.from_sources([lake.configs], allow="demo.rides", audit_path=tmp_path / "a.jsonl", native=False)


def test_native_views_and_scans_find_nan_rows_in_files_that_pyarrow_wrote(tmp_path):
    iceberg = add_nan_table(tmp_path, "nan", "t").table()
    snapshot = iceberg.current_snapshot().snapshot_id
    lake_tools = LakeTools.from_sources([tmp_path / "config"], allow="nan.t", audit_path=tmp_path / "audit.jsonl",
                                        max_rows=50, timeout_s=10)
    try:
        _native_or_skip(lake_tools)
        scan = f"iceberg_scan('{iceberg.metadata_location}', snapshot_from_id => {snapshot})"  # as an agent writes it
        for source in ("nan.t", scan):
            assert _ok(lake_tools, "query", sql=f"SELECT id FROM {source} WHERE isnan(x) ORDER BY id")["rows"] == [[2]]
            assert _ok(lake_tools, "query", sql=f"SELECT id FROM {source} WHERE x IS NULL ORDER BY id")["rows"] == [[4]]
    finally:
        lake_tools.close()


def test_views_refresh_after_a_new_commit(tools, lake, make_table):
    assert _ok(tools, "query", sql="SELECT count(*) FROM demo.rides")["rows"] == [[6]]
    lake.rides.put(make_table(n=3, start_id=100))
    assert _ok(tools, "query", sql="SELECT count(*) FROM demo.rides")["rows"] == [[9]]
    assert _ok(tools, "sample_rows", table="demo.rides", n=50)["row_count"] == 9


def test_a_slow_refresh_stops_at_the_timeout(lake, tmp_path, monkeypatch):
    with LakeTools.from_sources([lake.configs], audit_path=tmp_path / "a.jsonl", timeout_s=0.5) as lake_tools:
        assert lake_tools.tables == ["demo.rides", "demo.secret"]
        loads = []
        load = ExposedTable.load

        def slow_load(table):  # a catalog that answers slower than the timeout
            loads.append(table.identifier)
            time.sleep(0.6)
            return load(table)

        monkeypatch.setattr(ExposedTable, "load", slow_load)
        lake.secret.put(pa.table({"id": [3], "password": ["new"]}))
        # The refresh stops after the first table; the second keeps serving its last snapshot.
        data = _ok(lake_tools, "query", sql="SELECT count(*) FROM demo.secret")
        assert loads == ["demo.rides"]
        assert data["rows"] == [[2]] and data["stale_tables"] == ["demo.secret"]
        # The next call checks the table it skipped first.
        data = _ok(lake_tools, "sample_rows", table="demo.secret")
        assert loads == ["demo.rides", "demo.secret"]
        assert data["row_count"] == 3 and data["stale_tables"] == ["demo.rides"]
        monkeypatch.undo()
        assert _ok(lake_tools, "query", sql="SELECT 1")["stale_tables"] == []


def test_a_failed_refresh_is_reported_stale(tools, lake, make_table, monkeypatch):
    def failing_load(table):  # a catalog that cannot load the table
        raise OSError("catalog unreachable")

    monkeypatch.setattr(ExposedTable, "load", failing_load)
    lake.rides.put(make_table(n=3, start_id=100))
    data = _ok(tools, "query", sql="SELECT count(*) FROM demo.rides")
    assert data["rows"] == [[6]] and data["stale_tables"] == ["demo.rides"]
    monkeypatch.undo()
    data = _ok(tools, "query", sql="SELECT count(*) FROM demo.rides")
    assert data["rows"] == [[9]] and data["stale_tables"] == []


def test_profile_table_sees_a_new_commit_and_reports_a_table_that_would_not_load(tools, lake, make_table, monkeypatch):
    assert _ok(tools, "profile_table", table="demo.rides")["row_count"] == 6

    def failing_load(table):  # a catalog that cannot load the table
        raise OSError("catalog unreachable")

    monkeypatch.setattr(ExposedTable, "load", failing_load)
    lake.rides.put(make_table(n=3, start_id=100))
    data = _ok(tools, "profile_table", table="demo.rides")
    assert data["row_count"] == 6 and data["stale_tables"] == ["demo.rides"]
    monkeypatch.undo()
    data = _ok(tools, "profile_table", table="demo.rides")
    assert data["row_count"] == 9 and data["stale_tables"] == []
    assert data["snapshot_id"] == lake.rides.table().current_snapshot().snapshot_id


# ---------------------------------------------------------------------- discovery and allowlist


def test_allowlist_hides_other_tables(tools, lake):
    listed = _ok(tools, "list_tables")
    assert [item["table"] for item in listed["tables"]] == ["demo.rides"]
    hidden = _refused(tools, "describe_table", table="demo.secret")
    missing = _refused(tools, "describe_table", table="demo.does_not_exist")
    assert hidden.data["error"]["type"] == missing.data["error"]["type"] == "TableNotAllowed"
    assert hidden.error.replace("demo.secret", "X") == missing.error.replace("demo.does_not_exist", "X")
    assert _refused(tools, "sample_rows", table="demo.secret").status == "rejected"
    hidden_profile = _refused(tools, "profile_table", table="demo.secret")
    missing_profile = _refused(tools, "profile_table", table="demo.does_not_exist")
    assert hidden_profile.data["error"]["type"] == missing_profile.data["error"]["type"] == "TableNotAllowed"
    assert hidden_profile.error.replace("demo.secret", "X") == missing_profile.error.replace("demo.does_not_exist", "X")
    assert SECRET_VALUE not in json.dumps(hidden_profile.data)
    outcome = _refused(tools, "query", sql="SELECT * FROM demo.secret")
    assert SECRET_VALUE not in json.dumps(outcome.data)


def test_every_table_is_served_without_an_allowlist(lake, tmp_path):
    with LakeTools.from_sources([lake.configs], audit_path=tmp_path / "a.jsonl") as lake_tools:
        assert sorted(lake_tools.tables) == ["demo.rides", "demo.secret"]


def test_allowlist_patterns():
    assert parse_allowlist(None) is None
    assert parse_allowlist("demo.rides, demo.* ,") == ["demo.rides", "demo.*"]
    assert parse_allowlist(["a.b,c.d", "e"]) == ["a.b", "c.d", "e"]
    with pytest.raises(ConfigError):
        parse_allowlist(" , ")
    assert is_allowed("demo.rides", None)
    assert not is_allowed("_ldp.runs", None)
    assert is_allowed("demo.rides", ["demo.*"])
    assert is_allowed("demo.rides", ["rides"])
    assert not is_allowed("demo.rides", ["other.*"])
    assert not is_allowed("_ldp.runs", ["*"])
    assert not is_allowed("_ldp.runs", ["runs"])
    assert is_allowed("_ldp.runs", ["_ldp.*"])


def test_catalog_spec_discovers_every_table_but_not_ldp(lake, tmp_path):
    spec = tmp_path / "catalog.json"
    spec.write_text(json.dumps({"catalog": {"type": "local", "identifier": "demo", "warehouse_path": "warehouse"}}))
    lake.rides.catalog.create_namespace_if_not_exists("_ldp")
    lake.rides.catalog.create_table("_ldp.audit", schema=pa.schema([("tool", pa.string())]))
    found = discover_tables(catalogs=[spec])
    assert sorted(table.identifier for table in found.tables) == ["demo.rides", "demo.secret"]
    assert found.warehouses() == [lake.warehouse.resolve()]
    found.close()
    found = discover_tables(catalogs=[spec], allow="_ldp.*")
    assert [table.identifier for table in found.tables] == ["_ldp.audit"]
    found.close()


def test_discovery_never_creates_a_catalog(tmp_path):
    configs = tmp_path / "configs"
    configs.mkdir()
    later = _config("later", {"identifier": "nope", "warehouse_path": "../empty"})
    (configs / "later.json").write_text(json.dumps(later))
    found = discover_tables([configs])
    assert found.tables == []
    assert found.unavailable[0]["table"] == "nope.later"
    assert "run the pipeline first" in found.unavailable[0]["reason"]
    assert not (tmp_path / "empty").exists()


def test_discovery_never_creates_a_sqlite_sql_catalog(tmp_path):
    configs = tmp_path / "configs"
    configs.mkdir()
    sql = {"type": "sql", "uri": "sqlite:///../lake/catalog.db", "warehouse": "../lake/wh", "namespace": "nope"}
    (configs / "later.json").write_text(json.dumps(_config("later", sql)))
    found = discover_tables([configs])
    assert found.tables == []
    assert found.unavailable[0]["table"] == "nope.later"
    assert "there is no catalog at" in found.unavailable[0]["reason"]
    assert not (tmp_path / "lake").exists()


def test_discovery_reports_a_missing_table_and_skips_non_configs(lake):
    ghost = _config("ghost", {"identifier": "demo", "warehouse_path": "../warehouse"})
    (lake.configs / "ghost.json").write_text(json.dumps(ghost))
    found = discover_tables([lake.configs])
    assert sorted(table.identifier for table in found.tables) == ["demo.rides", "demo.secret"]
    assert found.unavailable == [{"table": "demo.ghost", "source": str(lake.configs / "ghost.json"),
                                  "reason": "the table does not exist yet; run the pipeline first"}]
    found.close()
    with pytest.raises(ConfigError):
        discover_tables([lake.configs / "sample_query.json"])  # an explicitly named file must be a config
    with pytest.raises(ConfigError):
        discover_tables([lake.root / "missing"])


def test_catalog_handles_redact_secrets():
    spec = {"type": "rest", "uri": "http://x", "token": "abc", "properties": {"s3.secret-access-key": "k", "a": 1}}
    assert redact(spec) == {"type": "rest", "uri": "http://x", "token": "***",
                            "properties": {"s3.secret-access-key": "***", "a": 1}}


# ---------------------------------------------------------------------- tools


def test_list_tables(tools, lake):
    listed = _ok(tools, "list_tables")
    (table,) = listed["tables"]
    assert table["table"] == "demo.rides"
    assert table["sql_name"] == '"demo"."rides"'
    assert table["aliases"] == ["rides"]
    assert table["row_count"] == 6
    assert table["source"] == str(lake.configs / "rides.json")
    assert listed["limits"] == {"max_rows": 50, "timeout_s": 10.0}
    assert listed["unavailable"] == []


def test_describe_table(tools, lake):
    described = _ok(tools, "describe_table", table="demo.rides")
    assert [field["name"] for field in described["schema"]["fields"]] == ["ride_id", "city", "fare", "pickup_ts"]
    assert described["partition_spec"]["fields"] == [
        {"source_column": "pickup_ts", "transform": "day", "name": "pickup_ts_day"}]
    assert described["row_count"] == 6
    assert described["snapshot_count"] == len(lake.rides.snapshots())
    assert described["freshness"]["current_snapshot_id"] == lake.rides.table().current_snapshot().snapshot_id
    assert described["freshness"]["age_seconds"] >= 0
    assert described["latest_run"] is None and described["quality"] is None
    assert described["ldp"] == {"runs_table": False, "quality_table": False}
    # A bare name resolves when it is unique.
    assert _ok(tools, "describe_table", table="rides")["table"] == "demo.rides"


def test_describe_table_falls_back_to_the_snapshot_quality_property(tools, lake, make_table):
    lake.rides.table().append(pa.table({"ride_id": [7], "city": ["NYC"], "fare": [1.0],
                                        "pickup_ts": pa.array([dt.datetime(2024, 1, 3)], pa.timestamp("us"))}),
                              snapshot_properties={"ldp.quality": "warn"})
    quality = _ok(tools, "describe_table", table="demo.rides")["quality"]
    assert quality["source"] == "snapshot" and quality["status"] == "warn"


def test_describe_table_reads_latest_run_and_quality_from_ldp(tools, lake):
    events = pytest.importorskip("local_data_platform.events")
    if not hasattr(events, "IcebergSink") or not hasattr(events, "RunEvent"):
        pytest.skip("local_data_platform.events has no IcebergSink/RunEvent")
    sink = events.IcebergSink({"identifier": "demo", "warehouse_path": str(lake.warehouse)})
    table_uuid = str(lake.rides.table().metadata.table_uuid)
    start = dt.datetime(2026, 9, 1, 12, tzinfo=dt.timezone.utc)
    counter = iter(range(100))

    def emit(run_id: str, kind: str, payload: dict, uuid: str | None = table_uuid) -> None:
        seq = next(counter)
        sink.emit(events.RunEvent(event_id=f"e{seq:03d}", type=kind, schema_version=1,
                                  ts=start + dt.timedelta(seconds=seq), run_id=run_id, attempt=1, seq=seq,
                                  table_uuid=uuid, payload={"pipeline": "rides_config", "table": "demo.rides",
                                                            **payload}))

    results = [{"name": "not_null(ride_id)", "column": "ride_id", "passed": True, "failing_rows": 0, "details": "ok"},
               {"name": "range(fare)", "column": "fare", "passed": False, "failing_rows": 2, "details": "2 rows"}]
    emit("run-old", "run.started", {}, uuid=None)
    emit("run-old", "quality.evaluated", {"passed": True, "checks_run": 1, "checks_failed": 0,
                                          "results": results[:1], "on_failure": "fail"})
    emit("run-old", "run.published", {"snapshot_id": 1})
    emit("run-old", "run.finished", {"status": "published"})
    emit("run-new", "run.started", {}, uuid=None)
    emit("run-new", "quality.evaluated", {"passed": False, "checks_run": 2, "checks_failed": 1, "results": results,
                                          "on_failure": "warn"})
    emit("run-new", "run.published", {"snapshot_id": 2, "idempotency_key": "k-new"})
    emit("run-new", "run.finished", {"status": "published"})
    emit("run-other", "run.started", {"table": "demo.secret"}, uuid="another-uuid")
    sink.flush()

    described = _ok(tools, "describe_table", table="demo.rides")
    run = described["latest_run"]
    assert run["run_id"] == "run-new"
    assert run["status"] == "published"
    assert run["events"] == ["run.started", "quality.evaluated", "run.published", "run.finished"]
    assert run["started_at"].startswith("2026-09-01T12:00:04")
    assert run["idempotency_key"] == "k-new"
    quality = described["quality"]
    assert quality["source"] == "_ldp.quality_results"
    assert quality["passed"] is False and quality["checks_run"] == 2 and quality["checks_failed"] == 1
    assert [check["check"] for check in quality["checks"]] == ["not_null(ride_id)", "range(fare)"]
    assert described["freshness"]["last_run_status"] == "published"
    assert described["ldp"] == {"runs_table": True, "quality_table": True}
    # _ldp tables themselves stay hidden without an explicit allowlist entry.
    assert _refused(tools, "describe_table", table="_ldp.runs").status == "rejected"


# ---------------------------------------------------------------------- the SLA verdict

FRESH_BY_COMMIT = {"freshness": {"warn_after": {"count": 1, "period": "day"},
                                 "error_after": {"count": 30, "period": "day"}}}
LATE_BY_DATA = {"freshness": {"warn_after": {"count": 1, "period": "day"}, "error_after": {"count": 2, "period": "day"},
                              "column": "pickup_ts"}}
NO_VERDICT = "This table has no SLA, so there is no verdict."


def _sla(lake: Lake, sla: dict | None, **more) -> None:
    """Put an SLA, and anything else, into the config that writes ``demo.rides``."""
    path = lake.configs / "rides.json"
    config = json.loads(path.read_text())
    config["who"] = "ride operations"
    if sla is not None:
        config["metadata"]["sla"] = sla
    config["metadata"].update(more)
    path.write_text(json.dumps(config))


def _described(lake: Lake, tmp_path: Path, table: str = "demo.rides") -> dict:
    with LakeTools.from_sources([lake.configs], allow=table, audit_path=tmp_path / "audit.jsonl") as served:
        return _ok(served, "describe_table", table=table)["sla"]


def _hours_before_now(hours: float) -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=hours)


def _result(monitor: str = "freshness", status: str = "ok", at: dt.datetime | None = None,
            table: str | None = "demo.rides", uuid: str | None = None, pipeline: str = "rides_config",
            **fields) -> dict:
    return {"monitor": monitor, "kind": monitor.split(".")[0], "status": status,
            "evaluated_at": (at or _hours_before_now(1)).isoformat(), "pipeline": pipeline, "table_identifier": table,
            "table_uuid": uuid, "observed": f"observed by {monitor}", "expected": "expected", "metrics": {},
            "details": f"{monitor} is {status}", "schema_version": 1, **fields}


def _store(lake: Lake, *results: dict) -> None:
    """Write results into ``_ldp.monitor_results`` of the lake, as ``ldp monitor`` does."""
    events = pytest.importorskip("local_data_platform.events")
    sink = events.IcebergSink({"identifier": "demo", "warehouse_path": str(lake.warehouse)})
    for result in results:
        sink.emit_monitor(result)
    sink.flush()


def test_a_table_with_no_sla_says_that_there_is_no_verdict(lake, tmp_path):
    _sla(lake, None)
    assert _described(lake, tmp_path) == {
        "defined": False, "pipeline": "rides_config", "summary": None, "settings": None, "status": None,
        "last_evaluated_at": None, "evaluated_age_seconds": None, "source": "none", "message": NO_VERDICT,
        "results": []}


def test_a_fresh_table_is_ok_by_freshness_worked_out_from_its_metadata(lake, tmp_path):
    _sla(lake, FRESH_BY_COMMIT)
    sla = _described(lake, tmp_path)
    assert (sla["defined"], sla["status"], sla["source"], sla["pipeline"]) == (True, "ok", "computed", "rides_config")
    assert "error" not in sla
    assert sla["summary"] == "freshness warn after 1 day and error after 30 day"
    assert sla["settings"] == Config.from_json(lake.configs / "rides.json").sla.to_dict()
    [result] = sla["results"]
    assert (result["monitor"], result["kind"], result["status"], result["recorded"]) == (
        "freshness", "freshness", "ok", False)
    assert result["observed"].endswith(" day") and result["expected"] == "warn after 1 day and error after 30 day"
    assert sla["message"] == f"ok: {result['details']}" and result["details"].startswith("the last commit was ")
    assert sla["evaluated_age_seconds"] < 60 and sla["last_evaluated_at"] == result["evaluated_at"]


def test_a_late_table_is_an_error_by_the_newest_value_of_its_column(lake, tmp_path):
    _sla(lake, LATE_BY_DATA)
    sla = _described(lake, tmp_path)
    [result] = sla["results"]
    assert (sla["status"], sla["source"], result["status"], result["recorded"]) == ("error", "computed", "error", False)
    assert "error" not in sla, "an SLA that is broken is not an error of the server"
    assert result["details"].startswith("the newest pickup_ts is ") and sla["message"].startswith("error: the newest ")
    assert float(result["observed"].split()[0]) > 2 and result["observed"].endswith(" day")


def test_a_freshness_that_cannot_be_worked_out_is_the_error_that_the_monitor_reports(lake, tmp_path):
    _sla(lake, {"freshness": {"error_after": {"count": 1, "period": "day"}, "column": "nope"}})
    sla = _described(lake, tmp_path)
    assert sla["status"] == "error" and sla["results"][0]["details"] == "the table has no column nope"
    assert sla["message"] == "error: the table has no column nope"


def test_a_stored_result_is_the_verdict_and_nothing_is_worked_out_in_its_place(lake, tmp_path):
    _sla(lake, LATE_BY_DATA)  # the data is late, so a result worked out now would be an error
    at = _hours_before_now(2)
    _store(lake, _result(status="warn", at=at))
    sla = _described(lake, tmp_path)
    assert (sla["status"], sla["source"]) == ("warn", "recorded")
    [result] = sla["results"]
    assert result["recorded"] is True and result["status"] == "warn" and result["details"] == "freshness is warn"
    assert result["evaluated_at"] == at.replace(microsecond=0).isoformat().replace("+00:00", "Z")
    assert sla["last_evaluated_at"] == result["evaluated_at"] and 7100 < sla["evaluated_age_seconds"] < 7300
    assert sla["message"] == "warn: freshness is warn"


def test_only_the_results_of_this_table_are_its_own_and_a_row_is_matched_by_uuid_or_by_identifier(lake, tmp_path):
    _sla(lake, FRESH_BY_COMMIT)
    rides_uuid = str(lake.rides.table().metadata.table_uuid)
    _store(lake,
           _result("freshness", "error", table="demo.secret", uuid=str(lake.secret.table().metadata.table_uuid)),
           _result("volume.rows", "warn", table="demo.elsewhere", uuid=rides_uuid),
           _result("freshness", "ok", table="demo.rides", uuid=None),
           _result("schema", "error", table="demo.other", uuid="another-uuid"))
    sla = _described(lake, tmp_path)
    assert [(item["monitor"], item["status"]) for item in sla["results"]] == [("freshness", "ok"),
                                                                              ("volume.rows", "warn")]
    assert sla["status"] == "warn" and sla["source"] == "recorded"


def test_the_latest_result_of_each_monitor_is_the_one_that_counts_and_they_come_in_the_order_of_ldp_monitor(
        lake, tmp_path):
    _sla(lake, FRESH_BY_COMMIT)
    _store(lake, _result("metric.revenue.value", "ok", at=_hours_before_now(4)),
           _result("volume.rows", "warn", at=_hours_before_now(3)), _result("schema", "ok", at=_hours_before_now(4)),
           _result("freshness", "error", at=_hours_before_now(5)), _result("freshness", "ok", at=_hours_before_now(1)),
           _result("volume.change", "ok", at=_hours_before_now(3)))
    sla = _described(lake, tmp_path)
    assert [(item["monitor"], item["status"]) for item in sla["results"]] == [
        ("freshness", "ok"), ("volume.change", "ok"), ("volume.rows", "warn"), ("schema", "ok"),
        ("metric.revenue.value", "ok")]
    assert sla["status"] == "warn" and sla["message"] == "warn: volume.rows is warn"
    assert 3500 < sla["evaluated_age_seconds"] < 3700, "the newest result is the freshness of an hour ago"


def test_the_message_says_the_details_or_else_what_was_observed_or_else_the_monitor(lake, tmp_path):
    _sla(lake, FRESH_BY_COMMIT)
    cases = [({"details": ""}, "warn: observed by freshness"),
             ({"details": "", "observed": None}, "warn: freshness"),
             ({"details": None, "observed": ""}, "warn: freshness"),
             ({"details": "late", "observed": "3"}, "warn: late")]
    for number, (fields, message) in enumerate(cases):
        _store(lake, _result("freshness", "warn", at=_hours_before_now(4 - number), **fields))
        assert _described(lake, tmp_path)["message"] == message, fields


def test_two_problems_at_once_are_both_said(lake, tmp_path, monkeypatch):
    from local_data_platform.mcp_server import sla as sla_module

    def refuse(*args, **kwargs):
        raise RuntimeError("no table")

    def no_metadata(*args, **kwargs):
        raise OSError("no metadata")

    monkeypatch.setattr(sla_module, "ldp_rows", refuse)
    monkeypatch.setattr(sla_module, "_freshness", no_metadata)
    _sla(lake, FRESH_BY_COMMIT)
    assert _described(lake, tmp_path)["error"] == (
        "the stored results could not be read (RuntimeError) and freshness could not be worked out (OSError)")


def test_two_configs_that_write_the_same_table_leave_it_with_the_first(lake):
    _sla(lake, LATE_BY_DATA)
    second = json.loads((lake.configs / "rides.json").read_text())
    second["identifier"] = "rides_two"
    second["metadata"]["sla"] = FRESH_BY_COMMIT
    (lake.configs / "rides_two.json").write_text(json.dumps(second))
    table = next(table for table in discover_tables([lake.configs], allow="demo.rides").tables)
    assert table.pipeline == "rides_config" and table.sla.freshness.column == "pickup_ts"


def test_a_kind_of_monitor_that_the_server_does_not_know_comes_last_with_the_metrics(lake, tmp_path):
    _sla(lake, FRESH_BY_COMMIT)
    _store(lake, _result("custom.thing", "ok", at=_hours_before_now(3)),
           _result("metric.revenue.value", "ok", at=_hours_before_now(3)),
           _result("schema", "ok", at=_hours_before_now(3)), _result("freshness", "ok", at=_hours_before_now(3)))
    monitors = [item["monitor"] for item in _described(lake, tmp_path)["results"]]
    assert monitors == ["freshness", "schema", "custom.thing", "metric.revenue.value"]


def test_the_latest_result_is_found_whatever_order_the_rows_come_in(monkeypatch):
    from local_data_platform.mcp_server import sla as sla_module

    def row(monitor: str, status: str, hour: int) -> dict:
        return {"monitor": monitor, "kind": "freshness", "status": status, "metrics": "{}", "table_uuid": "u",
                "ts": dt.datetime(2026, 10, 28, hour, 0, 0, tzinfo=dt.timezone.utc)}

    rows = [row("freshness", "ok", 11), row("volume.rows", "error", 9), row("freshness", "error", 8),
            row("volume.rows", "ok", 10), row("freshness", "warn", 12)]
    for ordered in (rows, rows[::-1]):
        monkeypatch.setattr(sla_module, "ldp_rows", lambda *args, rows=ordered: list(rows))
        found = sla_module.stored_results(None, "u", "demo.rides")
        assert [(item.monitor, item.status, item.evaluated_at.hour) for item in found] == [
            ("volume.rows", "ok", 10), ("freshness", "warn", 12)]


def test_freshness_is_worked_out_for_a_monitor_that_has_no_stored_result_and_the_others_keep_theirs(lake, tmp_path):
    _sla(lake, {**FRESH_BY_COMMIT, "volume": {"min_rows": 1}})
    _store(lake, _result("volume.rows", "ok", at=_hours_before_now(3)))
    sla = _described(lake, tmp_path)
    assert [(item["monitor"], item["status"], item["recorded"]) for item in sla["results"]] == [
        ("freshness", "ok", False), ("volume.rows", "ok", True)]
    assert sla["source"] == "recorded"


def test_an_sla_with_no_freshness_and_no_stored_result_has_no_verdict_yet_and_says_why(lake, tmp_path):
    _sla(lake, {"volume": {"min_rows": 1}})
    sla = _described(lake, tmp_path)
    assert (sla["defined"], sla["status"], sla["source"], sla["results"]) == (True, None, "none", [])
    assert "error" not in sla and sla["settings"] == {"volume": {"min_rows": 1, "lookback_runs": 7}}
    assert sla["summary"] == "volume min 1 row"
    assert sla["message"].startswith("The SLA of this table has no stored result")


def test_results_that_ldp_monitor_stored_are_shown_when_the_server_has_no_config_for_the_table(lake, tmp_path):
    spec = lake.root / "catalog.json"
    spec.write_text(json.dumps({"catalog": {"identifier": "demo", "warehouse_path": str(lake.warehouse)}}))
    with LakeTools.from_sources(catalogs=[spec], allow="demo.rides", audit_path=tmp_path / "audit.jsonl") as served:
        nothing = _ok(served, "describe_table", table="demo.rides")["sla"]
    assert (nothing["defined"], nothing["pipeline"], nothing["settings"], nothing["message"]) == (
        False, None, None, NO_VERDICT)
    _store(lake, _result("freshness", "error", at=_hours_before_now(1)))
    with LakeTools.from_sources(catalogs=[spec], allow="demo.rides", audit_path=tmp_path / "audit.jsonl") as served:
        sla = _ok(served, "describe_table", table="demo.rides")["sla"]
    assert (sla["defined"], sla["pipeline"], sla["settings"], sla["summary"]) == (True, None, None, None)
    assert (sla["status"], sla["source"], len(sla["results"])) == ("error", "recorded", 1)


def test_the_sla_of_a_config_that_only_reads_a_table_is_not_the_sla_of_the_table(lake):
    relative = {"identifier": "demo", "warehouse_path": "../warehouse"}
    reader = {"identifier": "reader", "who": "readers", "metadata": {
        "source": {"name": "rides", "format": "ICEBERG", "catalog": relative},
        "target": {"name": "copy", "format": "CSV", "path": "copy.csv"}, "sla": FRESH_BY_COMMIT}}
    (lake.configs / "a_reader.json").write_text(json.dumps(reader))
    (lake.configs / "rides.json").unlink()
    only_read = next(table for table in discover_tables([lake.configs]).tables if table.identifier == "demo.rides")
    assert only_read.source.endswith("a_reader.json") and (only_read.pipeline, only_read.sla) == (None, None)
    (lake.configs / "rides.json").write_text(json.dumps(_config("rides", relative)))
    _sla(lake, LATE_BY_DATA)  # found after the reader, and it writes the table
    written = next(table for table in discover_tables([lake.configs]).tables if table.identifier == "demo.rides")
    assert written.source.endswith("a_reader.json") and written.pipeline == "rides_config"
    assert written.sla is not None and written.sla.freshness.column == "pickup_ts"


def test_a_config_that_names_the_table_of_another_catalog_gives_it_no_sla_pipeline_or_layer(lake, tmp_path):
    other = tmp_path / "other_warehouse"
    Iceberg("rides", {"identifier": "demo", "warehouse_path": str(other)}).put(pa.table({"ride_id": [1]}))
    relative = {"identifier": "demo", "warehouse_path": "../warehouse"}
    reader = {"identifier": "reader", "who": "readers", "metadata": {
        "source": {"name": "rides", "format": "ICEBERG", "catalog": relative},
        "target": {"name": "copy", "format": "CSV", "path": "copy.csv"}}}
    writer = {"identifier": "writer", "who": "writers", "metadata": {
        "source": {"name": "x", "format": "CSV", "path": "x.csv"},
        "target": {"name": "rides", "format": "ICEBERG",
                   "catalog": {"identifier": "demo", "warehouse_path": str(other)}},
        "docs": {"layer": "silver"}, "sla": FRESH_BY_COMMIT}}
    (lake.configs / "rides.json").unlink()
    (lake.configs / "a_reader.json").write_text(json.dumps(reader))
    (lake.configs / "b_writer.json").write_text(json.dumps(writer))
    found = discover_tables([lake.configs], allow="demo.rides")
    [table] = found.tables
    assert table.source.endswith("a_reader.json") and (table.pipeline, table.sla, table.layer) == (None, None, None)
    assert [item["reason"] for item in found.unavailable] == [
        f"duplicate identifier; already served from {table.source}"]


def test_describing_a_table_records_no_result_and_sends_no_alert(lake, tmp_path):
    _sla(lake, LATE_BY_DATA, observability={"alerts": [{"type": "file", "path": "alerts.jsonl"}]})
    for _ in range(2):
        sla = _described(lake, tmp_path)
        assert (sla["status"], sla["source"]) == ("error", "computed")
    assert not any("monitor_results" in path.name for path in lake.root.rglob("*")), "no results table was made"
    assert not list(lake.root.rglob("monitor.jsonl")) and not list(lake.root.rglob("alerts.jsonl"))
    assert not lake.rides.catalog.table_exists(("_ldp", "monitor_results"))


def test_stored_results_that_cannot_be_read_do_not_stop_the_description_and_freshness_is_still_worked_out(
        lake, tmp_path, monkeypatch, caplog):
    from local_data_platform.mcp_server import sla as sla_module

    def broken(*args, **kwargs):
        raise RuntimeError("the table is corrupt")

    monkeypatch.setattr(sla_module, "ldp_rows", broken)
    _sla(lake, LATE_BY_DATA)
    with caplog.at_level(logging.WARNING, logger=PACKAGE_LOGGER):
        sla = _described(lake, tmp_path)
    assert sla["error"] == "the stored results could not be read (RuntimeError)"
    assert (sla["status"], sla["source"]) == ("error", "computed")
    assert "Could not read the monitor results of demo.rides: the table is corrupt" in caplog.text


def test_freshness_that_cannot_be_worked_out_at_all_is_an_error_line_and_no_verdict(
        lake, tmp_path, monkeypatch, caplog):
    from local_data_platform.mcp_server import sla as sla_module

    def broken(*args, **kwargs):
        raise RuntimeError("no metadata")

    monkeypatch.setattr(sla_module, "_freshness", broken)
    _sla(lake, FRESH_BY_COMMIT)
    with caplog.at_level(logging.WARNING, logger=PACKAGE_LOGGER):
        sla = _described(lake, tmp_path)
    assert (sla["results"], sla["status"]) == ([], None)
    assert sla["error"] == "freshness could not be worked out (RuntimeError)"
    assert "Could not work out the freshness of demo.rides: no metadata" in caplog.text


def test_a_row_of_the_results_table_that_is_not_a_result_is_left_out_and_the_others_are_used(
        lake, tmp_path, caplog):
    _sla(lake, FRESH_BY_COMMIT)
    _store(lake, _result("volume.rows", "broken", at=_hours_before_now(2)), _result("freshness", "warn"))
    with caplog.at_level(logging.WARNING, logger=PACKAGE_LOGGER):
        sla = _described(lake, tmp_path)
    assert [(item["monitor"], item["status"]) for item in sla["results"]] == [("freshness", "warn")]
    assert "that is not a monitor result" in caplog.text


def test_the_age_of_a_verdict_is_counted_from_the_moment_asked_for_and_never_below_zero(lake):
    from local_data_platform.mcp_server.sla import sla_status, stored_results

    _sla(lake, FRESH_BY_COMMIT)
    exposed = next(table for table in discover_tables([lake.configs], allow="demo.rides").tables)
    at = dt.datetime(2026, 10, 28, 10, 30, 0, tzinfo=dt.timezone.utc)
    _store(lake, _result("freshness", "ok", at=at))
    iceberg_table = exposed.load()
    assert [item.monitor for item in stored_results(exposed.catalog.catalog, str(iceberg_table.metadata.table_uuid),
                                                    "demo.rides")] == ["freshness"]
    sla = sla_status(exposed, iceberg_table, now=dt.datetime(2026, 10, 28, 12, 0, 0, tzinfo=dt.timezone.utc))
    assert (sla["last_evaluated_at"], sla["evaluated_age_seconds"]) == ("2026-10-28T10:30:00Z", 5400.0)
    early = sla_status(exposed, iceberg_table, now=dt.datetime(2026, 10, 28, 9, 0, 0, tzinfo=dt.timezone.utc))
    assert early["evaluated_age_seconds"] == 0.0


def test_no_stored_result_when_there_is_no_results_table(lake):
    from local_data_platform.mcp_server.sla import stored_results

    exposed = next(table for table in discover_tables([lake.configs], allow="demo.rides").tables)
    assert stored_results(exposed.catalog.catalog, "any-uuid", "demo.rides") == []


def test_the_results_table_is_served_to_the_query_tool_only_when_an_allow_pattern_names_ldp(lake, tmp_path):
    _store(lake, _result("freshness", "warn"))
    spec = lake.root / "catalog.json"
    spec.write_text(json.dumps({"catalog": {"identifier": "demo", "warehouse_path": str(lake.warehouse)}}))
    for allow in (None, "demo.*", "*", "monitor_results", "demo.*,monitor_results"):
        found = {table.identifier for table in discover_tables(catalogs=[spec], allow=allow).tables}
        assert "_ldp.monitor_results" not in found, allow
    for allow in ("_ldp.*", "_ldp.monitor_results", "demo.*,_ldp.monitor_results"):
        found = {table.identifier for table in discover_tables(catalogs=[spec], allow=allow).tables}
        assert "_ldp.monitor_results" in found, allow
    with LakeTools.from_sources(catalogs=[spec], allow="demo.rides", audit_path=tmp_path / "audit.jsonl") as closed:
        refused = _refused(closed, "query", sql="SELECT * FROM _ldp.monitor_results")
        assert refused.status in ("rejected", "denied", "error")
    with LakeTools.from_sources(catalogs=[spec], allow="demo.rides,_ldp.monitor_results",
                                audit_path=tmp_path / "audit.jsonl") as served:
        rows = _ok(served, "query", sql="SELECT monitor, status FROM _ldp.monitor_results")["rows"]
    assert rows == [["freshness", "warn"]]


def test_describe_table_says_in_its_description_that_it_gives_the_sla_verdict(tools):
    description = next(spec.description for spec in tools.tool_specs() if spec.name == "describe_table")
    assert "SLA verdict" in description and "sla:" in description


# ---------------------------------------------------------------------- the contract and the layer


RIDES_DOCS = Docs(layer="gold", description="Every ride that was taken.", owner="ride operations",
                  grain="one row per ride", primary_key=("ride_id",),
                  columns={"ride_id": "The ride.", "city": "Where it started.", "fare": "What it cost."})


def _document(table: Iceberg, docs: Docs) -> None:
    """Write a contract into a table, as ``ldp run`` does after it publishes."""
    apply_contract(table.table(), docs)


def test_list_tables_says_what_each_table_means_who_owns_it_its_layer_and_its_grain(tools, lake):
    _document(lake.rides, RIDES_DOCS)

    (table,) = _ok(tools, "list_tables")["tables"]

    assert (table["layer"], table["description"], table["owner"], table["grain"]) == (
        "gold", "Every ride that was taken.", "ride operations", "one row per ride")
    assert table["row_count"] == 6 and table["table"] == "demo.rides"  # what it said before is still there


def test_a_table_with_no_contract_has_null_text_and_no_layer(tools):
    (table,) = _ok(tools, "list_tables")["tables"]

    assert (table["layer"], table["description"], table["owner"], table["grain"]) == (None, None, None, None)
    assert _ok(tools, "describe_table", table="demo.rides")["contract"] == {
        "layer": None, "description": None, "owner": None, "grain": None, "primary_key": [], "columns": {},
        "undocumented_columns": ["ride_id", "city", "fare", "pickup_ts"]}


def test_describe_table_returns_the_contract_and_names_the_columns_without_a_description(tools, lake):
    _document(lake.rides, RIDES_DOCS)

    described = _ok(tools, "describe_table", table="demo.rides")

    assert described["contract"] == {
        "layer": "gold", "description": "Every ride that was taken.", "owner": "ride operations",
        "grain": "one row per ride", "primary_key": ["ride_id"],
        "columns": {"ride_id": "The ride.", "city": "Where it started.", "fare": "What it cost."},
        "undocumented_columns": ["pickup_ts"]}
    docs = {field["name"]: field["doc"] for field in described["schema"]["fields"]}
    assert docs == {"ride_id": "The ride.", "city": "Where it started.", "fare": "What it cost.", "pickup_ts": None}
    assert described["properties"]["comment"] == "Every ride that was taken."  # the table says it in its own metadata


def test_a_contract_that_the_table_does_not_carry_is_not_made_up_from_a_config(tools, lake):
    config = json.loads((lake.configs / "rides.json").read_text())
    config["metadata"]["docs"] = {"layer": "gold", "description": "In the config only.", "owner": "x", "grain": "g"}
    (lake.configs / "rides.json").write_text(json.dumps(config))

    (table,) = _ok(tools, "list_tables")["tables"]

    assert table["description"] is None and table["owner"] is None  # a client of the table never sees the config


def _three_layers(lake: Lake) -> None:
    """``demo.rides`` says silver in its own properties, ``demo.secret`` is declared gold by its config over a table
    that says silver, and ``gold.totals`` says nothing, so it has the layer of its namespace."""
    _document(lake.rides, Docs(layer="silver"))
    _document(lake.secret, Docs(layer="silver"))
    config = json.loads((lake.configs / "secret.json").read_text())
    config["metadata"]["docs"] = {"layer": "gold", "description": "The secret.", "owner": "x", "grain": "one row each"}
    (lake.configs / "secret.json").write_text(json.dumps(config))
    totals = Iceberg("totals", {"identifier": "gold", "warehouse_path": str(lake.warehouse)})
    totals.put(pa.table({"n": [1]}))
    (lake.configs / "totals.json").write_text(json.dumps(
        _config("totals", {"identifier": "gold", "warehouse_path": "../warehouse"})))


def test_the_layer_of_a_table_is_its_configs_then_its_own_then_its_namespace(lake):
    _three_layers(lake)

    found = discover_tables([lake.configs]).tables

    assert {table.identifier: layer_of(table) for table in found} == {
        "demo.rides": "silver", "demo.secret": "gold", "gold.totals": "gold"}
    declared = {table.identifier: table.layer for table in found}
    assert declared == {"demo.rides": None, "demo.secret": "gold", "gold.totals": None}


def test_a_table_that_is_a_source_in_one_config_and_a_target_in_another_gets_the_layer_that_declares_it(lake):
    reader = {"identifier": "reader", "metadata": {
        "source": {"name": "rides", "format": "ICEBERG",
                   "catalog": {"identifier": "demo", "warehouse_path": "../warehouse"}},
        "target": {"name": "copy", "format": "CSV", "path": "copy.csv"}}}
    (lake.configs / "a_reader.json").write_text(json.dumps(reader))  # found first, and it declares nothing
    config = json.loads((lake.configs / "rides.json").read_text())
    config["metadata"]["docs"] = {"layer": "silver"}
    (lake.configs / "rides.json").write_text(json.dumps(config))

    rides = next(table for table in discover_tables([lake.configs]).tables if table.identifier == "demo.rides")

    assert rides.source.endswith("a_reader.json") and rides.layer == "silver"


def test_serving_one_layer_leaves_the_other_tables_out_of_every_tool(lake, tmp_path):
    _three_layers(lake)

    with LakeTools.from_sources([lake.configs], layer="gold", audit_path=tmp_path / "audit.jsonl",
                                iceberg_audit=False) as served:
        assert sorted(served.tables) == ["demo.secret", "gold.totals"]
        assert sorted(item["table"] for item in _ok(served, "list_tables")["tables"]) == ["demo.secret", "gold.totals"]
        assert _refused(served, "describe_table", table="demo.rides").status == "rejected"
        assert _refused(served, "sample_rows", table="demo.rides").status == "rejected"
        assert _refused(served, "profile_table", table="demo.rides").status == "rejected"
        assert not served.call("query", {"sql": "SELECT * FROM demo.rides"}).ok
        assert "of the gold layer" in served.instructions()
        assert served.discovery.layer == "gold"


def test_without_a_layer_every_layer_is_served_and_the_instructions_say_nothing_about_one(lake, tmp_path):
    _three_layers(lake)

    with LakeTools.from_sources([lake.configs], audit_path=tmp_path / "audit.jsonl", iceberg_audit=False) as served:
        assert sorted(served.tables) == ["demo.rides", "demo.secret", "gold.totals"]
        assert "layer" not in served.instructions().split("through DuckDB")[0]
        assert served.discovery.layer is None


def test_a_layer_is_matched_whatever_its_case_and_a_layer_that_does_not_exist_is_refused(lake):
    _three_layers(lake)

    assert [table.identifier for table in discover_tables([lake.configs], layer=" Silver ").tables] == ["demo.rides"]
    with pytest.raises(ConfigError, match=r"the layer has to be one of \['bronze', 'silver', 'gold'\], got 'platinum'"):
        discover_tables([lake.configs], layer="platinum")


def test_a_layer_with_no_table_serves_nothing_and_says_so(lake, tmp_path):
    _three_layers(lake)

    with LakeTools.from_sources([lake.configs], layer="bronze", audit_path=tmp_path / "audit.jsonl",
                                iceberg_audit=False) as served:
        assert served.tables == [] and _ok(served, "list_tables")["tables"] == []


def test_the_layer_filter_works_for_the_tables_of_a_catalog_file_too(lake, tmp_path):
    _document(lake.rides, Docs(layer="gold"))
    spec = tmp_path / "catalog.json"
    spec.write_text(json.dumps({"catalog": {"identifier": "demo", "warehouse_path": str(lake.warehouse)}}))

    found = discover_tables(catalogs=[spec], layer="gold")

    assert [table.identifier for table in found.tables] == ["demo.rides"] and found.layer == "gold"


def test_layers_keep_the_tables_of_the_layers_that_are_named_and_the_tables_that_have_no_layer(lake):
    def found(layers):
        return sorted(table.identifier for table in discover_tables([lake.configs], layers=layers).tables)

    assert found("gold") == ["demo.rides", "demo.secret"]  # nothing says that they are raw, so they are kept
    _three_layers(lake)

    assert found("gold") == ["demo.secret", "gold.totals"]
    assert found(["silver"]) == ["demo.rides"]
    assert found(" Gold , silver ") == ["demo.rides", "demo.secret", "gold.totals"]
    assert found(["gold,silver"]) == found("gold,silver")  # a name in a list can be a comma separated text too
    assert found(["silver,gold", "gold"]) == found("gold,silver")
    for blank in ("gold,", ",gold", "gold,,", ["gold", ""], ["gold", " "], ["gold,"]):
        assert found(blank) == ["demo.secret", "gold.totals"], blank  # a piece with nothing in it is not a layer
    assert found("gold,, silver") == found("gold,silver")
    assert found("bronze") == []  # all three say a layer, and it is not bronze
    discovery = discover_tables([lake.configs], layers="silver,gold,silver")
    assert discovery.layers == ("gold", "silver") and discovery.layer is None  # gold first, once each
    assert discover_tables([lake.configs], layers=["bronze", "silver", "gold"]).layers == ("gold", "silver", "bronze")
    assert discover_tables([lake.configs], layers="bronze,gold").layers == ("gold", "bronze")
    assert discover_tables([lake.configs]).layers is None


def test_a_table_of_a_layer_that_is_not_named_is_left_out_of_every_tool(lake, tmp_path):
    _three_layers(lake)

    with LakeTools.from_sources([lake.configs], layers="gold,silver", audit_path=tmp_path / "audit.jsonl",
                                iceberg_audit=False) as served:
        assert sorted(served.tables) == ["demo.rides", "demo.secret", "gold.totals"]
        assert "of the gold and silver layers, and those that have no layer" in served.instructions()
    with LakeTools.from_sources([lake.configs], layers="silver", audit_path=tmp_path / "audit.jsonl",
                                iceberg_audit=False) as served:
        assert sorted(served.tables) == ["demo.rides"]
        assert _refused(served, "describe_table", table="demo.secret").status == "rejected"
        assert not served.call("query", {"sql": "SELECT * FROM demo.secret"}).ok
        assert "of the silver layer, and those that have no layer" in served.instructions()
        assert served.discovery.layers == ("silver",)


def test_the_layer_and_the_layers_are_not_given_together_and_the_layers_have_to_name_one(lake):
    with pytest.raises(ValueError, match="give layer or layers, and not both"):
        discover_tables([lake.configs], layer="gold", layers="gold,silver")
    for wrong in ("", "  ", [], "platinum", "gold,platinum", ["gold", "nope"]):
        with pytest.raises(ConfigError, match="layer"):
            discover_tables([lake.configs], layers=wrong)


def test_a_table_whose_name_starts_with_a_layer_has_that_layer_when_nothing_else_says_it(lake, tmp_path):
    relative = {"identifier": "demo", "warehouse_path": "../warehouse"}
    for name in ("gold_extra", "silver_extra", "goldfish"):
        Iceberg(name, {"identifier": "demo", "warehouse_path": str(lake.warehouse)}).put(pa.table({"n": [1]}))
        (lake.configs / f"{name}.json").write_text(json.dumps(_config(name, relative)))

    found = {table.identifier: layer_of(table) for table in discover_tables([lake.configs]).tables}

    assert found == {"demo.rides": None, "demo.secret": None, "demo.gold_extra": "gold", "demo.silver_extra": "silver",
                     "demo.goldfish": None}  # the prefix is the layer and an underscore, so goldfish has none
    assert sorted(table.identifier for table in discover_tables([lake.configs], layer="gold").tables) == [
        "demo.gold_extra"]
    with LakeTools.from_sources([lake.configs], layers="silver", audit_path=tmp_path / "audit.jsonl",
                                iceberg_audit=False) as served:
        assert sorted(served.tables) == ["demo.goldfish", "demo.rides", "demo.secret", "demo.silver_extra"]
        described = _ok(served, "describe_table", table="demo.silver_extra")["contract"]["layer"]
        listed = {item["table"]: item["layer"] for item in _ok(served, "list_tables")["tables"]}
        assert described == "silver" and listed["demo.silver_extra"] == "silver" and listed["demo.goldfish"] is None


def test_what_a_table_says_of_its_layer_wins_over_the_prefix_of_its_name(lake):
    relative = {"identifier": "demo", "warehouse_path": "../warehouse"}
    extra = Iceberg("gold_extra", {"identifier": "demo", "warehouse_path": str(lake.warehouse)})
    extra.put(pa.table({"n": [1]}))
    config = _config("gold_extra", relative)
    (lake.configs / "gold_extra.json").write_text(json.dumps(config))
    _document(extra, Docs(layer="bronze"))

    own = next(table for table in discover_tables([lake.configs]).tables if table.identifier == "demo.gold_extra")
    assert layer_of(own) == "bronze"  # the table says it itself

    config["metadata"]["docs"] = {"layer": "silver"}
    (lake.configs / "gold_extra.json").write_text(json.dumps(config))
    declared = next(table for table in discover_tables([lake.configs]).tables if table.identifier == "demo.gold_extra")
    assert layer_of(declared) == "silver"  # and the config of the table says it before the table does


def test_the_config_that_writes_a_table_is_kept_with_it_and_not_the_one_that_named_it_first(lake):
    reader = {"identifier": "reader", "metadata": {
        "source": {"name": "rides", "format": "ICEBERG",
                   "catalog": {"identifier": "demo", "warehouse_path": "../warehouse"}},
        "target": {"name": "copy", "format": "CSV", "path": "copy.csv"}}}
    (lake.configs / "a_reader.json").write_text(json.dumps(reader))

    tables = {table.identifier: table for table in discover_tables([lake.configs]).tables}

    assert tables["demo.rides"].source.endswith("a_reader.json")  # the first file that named it, which only reads it
    assert tables["demo.rides"].config == str(lake.configs / "rides.json")  # and the one that writes it
    assert tables["demo.secret"].config == str(lake.configs / "secret.json")
    Iceberg("loose", {"identifier": "demo", "warehouse_path": str(lake.warehouse)}).put(pa.table({"n": [1]}))
    (lake.configs / "b_reads_loose.json").write_text(json.dumps({"identifier": "b_reads_loose", "metadata": {
        "source": {"name": "loose", "format": "ICEBERG",
                   "catalog": {"identifier": "demo", "warehouse_path": "../warehouse"}},
        "target": {"name": "loose_copy", "format": "CSV", "path": "loose_copy.csv"}}}))
    loose = {table.identifier: table for table in discover_tables([lake.configs]).tables}["demo.loose"]
    assert loose.source.endswith("b_reads_loose.json") and loose.config is None  # nothing writes it, a config reads it
    spec = lake.configs.parent / "catalog.json"
    spec.write_text(json.dumps({"catalog": {"identifier": "demo", "warehouse_path": str(lake.warehouse)}}))
    assert next(table for table in discover_tables(catalogs=[spec]).tables).config is None  # no config writes it


def test_the_metrics_that_a_server_can_answer_are_the_ones_over_the_tables_that_it_serves(lake, tmp_path):
    metrics = {
        "apiVersion": "ldp/v1", "kind": "Metrics", "identifier": "ride_metrics", "who": "ops",
        "semantic_models": [{"name": "rides", "table": "demo.rides", "description": "Rides.",
                             "time_dimension": {"column": "pickup_ts", "grains": ["day"]}, "dimensions": ["city"],
                             "measures": [{"name": "fares", "agg": "sum", "expr": "fare"}]}],
        "metrics": [{"name": "fare_total", "type": "simple", "measure": "fares", "description": "Fares."}]}
    (lake.configs / "metrics.json").write_text(json.dumps(metrics))

    with LakeTools.from_sources([lake.configs], audit_path=tmp_path / "audit.jsonl", iceberg_audit=False) as served:
        definitions = served.metric_definitions()
        assert [metric.name for metric in definitions.metrics] == ["fare_total"]
    with LakeTools.from_sources([lake.configs], allow="demo.secret", audit_path=tmp_path / "audit.jsonl",
                                iceberg_audit=False) as served:
        assert served.metric_definitions().metrics == ()  # its table is not served, so neither is its metric


def test_sample_rows(tools):
    sample = _ok(tools, "sample_rows", table="demo.rides", n=2)
    assert sample["table"] == "demo.rides" and sample["row_count"] == 2
    assert [column["name"] for column in sample["columns"]] == ["ride_id", "city", "fare", "pickup_ts"]
    assert _ok(tools, "sample_rows", table="demo.rides")["row_count"] == 6
    assert _ok(tools, "sample_rows", table="demo.rides", n=10_000)["max_rows"] == 50


def test_table_history(tools, lake, make_table):
    lake.rides.put(make_table(n=2, start_id=50))
    history = _ok(tools, "table_history", table="demo.rides")
    entries = history["history"]
    assert history["snapshot_count"] == len(entries) == len(lake.rides.snapshots())
    assert entries[0]["is_current"] and entries[0]["snapshot_id"] == history["current_snapshot_id"]
    assert entries[0]["total_records"] == 8 and entries[0]["added_records"] == 2
    assert all(entry["on_main"] for entry in entries)
    assert [entry["committed_at"] for entry in entries] == sorted((e["committed_at"] for e in entries), reverse=True)
    assert history["refs"]["main"]["snapshot_id"] == history["current_snapshot_id"]
    limited = _ok(tools, "table_history", table="demo.rides", limit=1)
    assert len(limited["history"]) == 1 and limited["truncated"] is True


# ---------------------------------------------------------------------- profile_table


def test_profile_table_describes_every_column_of_the_table(tools, lake, make_table):
    rides = make_table()
    ride_ids, cities, fares = (rides[name].to_pylist() for name in ("ride_id", "city", "fare"))
    first, last = (BASE_TS + dt.timedelta(hours=3 * i) for i in (min(ride_ids), max(ride_ids)))

    data = _ok(tools, "profile_table", table="demo.rides")

    assert (data["table"], data["sql_name"]) == ("demo.rides", '"demo"."rides"')
    assert data["snapshot_id"] == lake.rides.table().current_snapshot().snapshot_id
    assert (data["row_count"], data["truncated"], data["max_rows"], data["stale_tables"]) == (6, False, 50, [])
    assert data["sql"] == summarize_sql('"demo"."rides"') and "estimates" in data["note"]
    assert [list(column) for column in data["columns"]] == [[*PROFILE_FIELDS, "error"]] * 4
    ride_id, city, fare, pickup = data["columns"]
    assert (ride_id["column"], ride_id["type"], ride_id["null_percent"]) == ("ride_id", "BIGINT", 0.0)
    assert (ride_id["min"], ride_id["max"]) == (str(min(ride_ids)), str(max(ride_ids)))
    assert float(ride_id["mean"]) == pytest.approx(sum(ride_ids) / len(ride_ids))
    assert near(ride_id["approx_distinct"], 6)
    assert (city["type"], city["min"], city["max"], city["mean"]) == ("VARCHAR", min(cities), max(cities), None)
    assert near(city["approx_distinct"], len(set(cities)))
    assert (fare["type"], fare["min"], fare["max"]) == ("DOUBLE", str(min(fares)), str(max(fares)))
    assert float(fare["mean"]) == pytest.approx(sum(fares) / len(fares))
    assert float(fare["q25"]) < float(fare["q50"]) < float(fare["q75"])
    assert (pickup["type"], pickup["min"], pickup["max"]) == ("TIMESTAMP", str(first), str(last))
    assert all(column["error"] is None for column in data["columns"])
    assert "profile_table" in tools.instructions()


def test_profile_table_gives_the_columns_that_ldp_profile_gives(tools, lake, capsys):
    from local_data_platform.cli import main as ldp_main

    capsys.readouterr()
    assert ldp_main(["profile", str(lake.configs / "rides.json"), "--json"]) == 0
    cli = json.loads(capsys.readouterr().out)

    tool = _ok(tools, "profile_table", table="demo.rides")

    assert cli["columns"] == tool["columns"]
    assert (cli["row_count"], cli["snapshot_id"], cli["note"]) == (tool["row_count"], tool["snapshot_id"], tool["note"])


def test_profile_table_asks_the_sandbox_one_select_and_changes_nothing(tools, lake, monkeypatch):
    asked, real = [], tools.sandbox.query

    def spy(sql, **kwargs):
        asked.append(sql)
        return real(sql, **kwargs)

    monkeypatch.setattr(tools.sandbox, "query", spy)

    def files() -> dict[str, bytes]:
        folder = Path(lake.rides_location)
        found = sorted(item for item in folder.rglob("*") if item.is_file())
        return {str(item.relative_to(folder)): item.read_bytes() for item in found}

    snapshots, before = lake.rides.snapshots(), files()
    _ok(tools, "profile_table", table="demo.rides")

    assert asked == [summarize_sql('"demo"."rides"')]
    assert asked[0].startswith("SELECT ") and check_sql(asked[0], tools.sandbox._con) is not None
    assert lake.rides.snapshots() == snapshots and files() == before


def test_profile_table_is_audited_with_its_sql_the_table_it_resolved_and_one_row_for_each_column(tools, tmp_path):
    _ok(tools, "profile_table", table="rides")  # the bare name, which the server resolves to demo.rides
    _refused(tools, "profile_table", table="demo.secret")
    tools.audit.close()

    served, hidden = [json.loads(line) for line in (tmp_path / "audit.jsonl").read_text().splitlines()]

    assert (served["tool"], served["status"], served["table"]) == ("profile_table", "ok", "demo.rides")
    assert served["sql"] == summarize_sql('"demo"."rides"')
    assert (served["rows"], served["truncated"], served["error"]) == (4, False, None)  # the 4 columns, not the 6 rows
    assert (hidden["tool"], hidden["status"]) == ("profile_table", "rejected")
    assert (hidden["sql"], hidden["rows"]) == (None, None)


def test_profile_table_returns_at_most_max_rows_columns_and_says_it_cut_the_rest(lake, tmp_path):
    with LakeTools.from_sources([lake.configs], allow="demo.rides", audit_path=tmp_path / "a.jsonl",
                                max_rows=2) as capped:
        data = _ok(capped, "profile_table", table="demo.rides")
        capped.audit.close()

    assert [column["column"] for column in data["columns"]] == ["ride_id", "city"]
    assert (data["truncated"], data["max_rows"], data["row_count"]) == (True, 2, 6)
    record = json.loads((tmp_path / "a.jsonl").read_text().splitlines()[0])
    assert (record["rows"], record["truncated"]) == (2, True)


@pytest.mark.parametrize("seconds, given", [(4.0, [10.0, 6.0, 2.0]), (5.0, [10.0, 5.0])],
                         ids=["the last query finds none left", "the last query finds exactly none left"])
def test_profile_table_has_one_deadline_for_all_of_its_queries(tools, monkeypatch, tmp_path, seconds, given):
    from local_data_platform.mcp_server import tools as tools_module
    from local_data_platform.mcp_server.errors import QueryFailed

    real, clock, asked = tools.sandbox.query, [0.0], []

    def slow(sql, **kwargs):
        asked.append(kwargs["timeout_s"])
        clock[0] += seconds  # every query takes this long, and the timeout of the tools is ten
        if sql == summarize_sql('"demo"."rides"'):
            raise QueryFailed("Out of Range Error: STDDEV_SAMP is out of range!")  # so it goes column by column
        return real(sql, **{**kwargs, "timeout_s": 10})

    monkeypatch.setattr(tools.sandbox, "query", slow)
    monkeypatch.setattr(tools_module, "time", types.SimpleNamespace(monotonic=lambda: clock[0],
                                                                    perf_counter=time.perf_counter, time=time.time))

    outcome = _refused(tools, "profile_table", table="demo.rides")

    assert outcome.status == "timeout" and "longer than the 10s timeout" in outcome.error
    assert asked == given  # a query that would start with no time left is not started
    tools.audit.close()
    assert json.loads((tmp_path / "audit.jsonl").read_text().splitlines()[0])["status"] == "timeout"


def test_profile_table_cuts_a_long_value_as_every_tool_does(lake, tmp_path):
    long = "z" * 10_000
    Iceberg("notes", {"identifier": "demo", "warehouse_path": str(lake.warehouse)}).put(pa.table({"body": [long, "a"]}))
    (lake.configs / "notes.json").write_text(json.dumps(_config("notes", {"identifier": "demo",
                                                                          "warehouse_path": "../warehouse"})))
    with LakeTools.from_sources([lake.configs], allow="demo.notes", audit_path=tmp_path / "a.jsonl") as lake_tools:
        body = _ok(lake_tools, "profile_table", table="demo.notes")["columns"][0]

    assert body["min"] == "a" and body["max"] == "z" * 4096 + "...[5904 more characters]"


def test_profile_table_of_a_table_with_no_snapshot_has_no_rows(lake, tmp_path):
    schema = pa.schema([("id", pa.int64()), ("city", pa.string())])
    Iceberg("fresh", {"identifier": "demo", "warehouse_path": str(lake.warehouse)}).catalog.create_table(
        "demo.fresh", schema=schema)
    (lake.configs / "fresh.json").write_text(json.dumps(_config("fresh", {"identifier": "demo",
                                                                          "warehouse_path": "../warehouse"})))
    with LakeTools.from_sources([lake.configs], allow="demo.fresh", audit_path=tmp_path / "a.jsonl") as lake_tools:
        data = _ok(lake_tools, "profile_table", table="demo.fresh")

    assert (data["snapshot_id"], data["row_count"], data["truncated"]) == (None, 0, False)
    assert [(column["column"], column["type"], column["null_percent"], column["min"], column["error"])
            for column in data["columns"]] == [("id", "BIGINT", None, None, None),
                                               ("city", "VARCHAR", None, None, None)]


def test_profile_table_profiles_nan_where_duckdb_can_and_says_why_where_it_cannot(tmp_path):
    add_nan_table(tmp_path, "nan", "t")
    with LakeTools.from_sources([tmp_path / "config"], allow="nan.t", audit_path=tmp_path / "audit.jsonl",
                                max_rows=50, timeout_s=10) as lake_tools:
        data = _ok(lake_tools, "profile_table", table="nan.t")

    by_name = {column["column"]: column for column in data["columns"]}
    assert data["row_count"] == 8 and (by_name["id"]["min"], by_name["id"]["max"]) == ("1", "8")
    assert by_name["id"]["error"] is None and by_name["x"]["type"] == "DOUBLE"
    if int(duckdb.__version__.split(".")[0]) < 2:  # DuckDB 1.x stops on NaN while it works out the standard deviation
        assert "STDDEV_SAMP is out of range" in by_name["x"]["error"] and by_name["x"]["min"] is None
    else:
        assert by_name["x"]["error"] is None and by_name["x"]["null_percent"] == 12.5
        assert (by_name["x"]["min"], by_name["x"]["max"]) == ("5.5", "nan")


def test_profile_table_gives_the_same_profile_whether_the_table_is_read_natively_or_in_memory(lake, tmp_path):
    with LakeTools.from_sources([lake.configs], allow="demo.rides", audit_path=tmp_path / "a.jsonl",
                                native=False) as in_memory:
        assert in_memory.sandbox.access("demo.rides") == "arrow"
        arrow = _ok(in_memory, "profile_table", table="demo.rides")
    with LakeTools.from_sources([lake.configs], allow="demo.rides", audit_path=tmp_path / "b.jsonl") as default:
        _native_or_skip(default)
        assert default.sandbox.access("demo.rides") == "native"
        native = _ok(default, "profile_table", table="demo.rides")

    assert arrow["columns"] == native["columns"] and arrow["row_count"] == native["row_count"] == 6


def test_get_dataset_is_a_clear_not_available_result_without_the_module(tools, monkeypatch):
    monkeypatch.setitem(sys.modules, "local_data_platform.datasets", None)  # import now raises ImportError
    data = _ok(tools, "get_dataset", name="train")
    assert data["available"] is False
    assert "local_data_platform.datasets" in data["reason"]


def test_get_dataset_returns_the_pinned_version(tools, lake, make_table):
    datasets = pytest.importorskip("local_data_platform.datasets")
    if not hasattr(datasets, "pin"):
        pytest.skip("local_data_platform.datasets has no pin()")
    first = datasets.pin(lake.rides, "cheap_rides", row_filter="fare < 15")
    lake.rides.put(make_table(n=4, start_id=200))
    second = datasets.pin(lake.rides, "cheap_rides", row_filter="fare < 15")
    datasets.pin(lake.secret, "secret_set")

    data = _ok(tools, "get_dataset", name="cheap_rides")
    assert data["available"] is True and data["version_count"] == 2
    assert data["version"]["snapshot_id"] == second.snapshot_id
    assert data["version"]["table_identifier"] == "demo.rides"
    assert _ok(tools, "get_dataset", name="cheap_rides@v1")["version"]["snapshot_id"] == first.snapshot_id
    if tools.sandbox.access("demo.rides") == "native":
        pinned = _ok(tools, "query", sql=f"SELECT count(*) FROM ({data['sql']})")
        assert pinned["rows"] == [[second.row_count]]
        old = _ok(tools, "get_dataset", name="cheap_rides@v1")
        assert _ok(tools, "query", sql=f"SELECT count(*) FROM ({old['sql']})")["rows"] == [[first.row_count]]
    # A dataset over a table the server does not expose is indistinguishable from a missing one.
    assert _refused(tools, "get_dataset", name="secret_set").data["error"]["type"] == "DatasetNotFound"
    assert _refused(tools, "get_dataset", name="nothing_here").data["error"]["type"] == "DatasetNotFound"
    assert _refused(tools, "get_dataset", name="cheap_rides@vX").status == "rejected"


@pytest.mark.parametrize("tool, arguments, message", [
    ("nope", {}, "unknown tool"),
    ("query", {}, "needs 'sql'"),
    ("query", {"sql": 1}, "string"),
    ("query", {"sql": "SELECT 1", "max_rows": "5"}, "whole number"),
    ("query", {"sql": "SELECT 1", "max_rows": True}, "whole number"),
    ("query", {"sql": "SELECT 1", "max_rows": 0}, "at least 1"),
    ("query", {"sql": "SELECT 1", "extra": 1}, "does not take"),
    ("describe_table", {"table": ""}, "non-empty"),
    ("sample_rows", {"table": "demo.rides", "n": -1}, "at least 1"),
    ("profile_table", {}, "needs 'table'"),
    ("profile_table", {"table": ""}, "non-empty"),
    ("profile_table", {"table": 5}, "non-empty string"),
    ("profile_table", {"table": "demo.rides", "n": 1}, "does not take"),
    ("list_tables", {"verbose": True}, "does not take"),
])
def test_invalid_arguments_are_rejected(tools, tool, arguments, message):
    outcome = _refused(tools, tool, **arguments)
    assert outcome.status == "rejected"
    assert message in outcome.error


def test_float_integers_are_accepted(tools):
    assert _ok(tools, "query", sql="SELECT * FROM range(10)", max_rows=3.0)["row_count"] == 3


# ---------------------------------------------------------------------- audit


def test_every_call_is_audited_without_result_data(tools, tmp_path):
    calls = [("list_tables", {}), ("query", {"sql": "SELECT city FROM demo.rides", "max_rows": 4}),
             ("query", {"sql": "COPY (SELECT 1) TO 'x.csv'"}), ("describe_table", {"table": "demo.secret"}),
             ("query", {"sql": "SELECT * FROM read_csv('/etc/passwd')"}), ("sample_rows", {"table": "rides", "n": 2}),
             ("nope", {"x": 1})]
    for tool, arguments in calls:
        tools.call(tool, arguments)
    tools.audit.close()
    lines = (tmp_path / "audit.jsonl").read_text().splitlines()
    records = [json.loads(line) for line in lines]
    assert [record["tool"] for record in records] == [tool for tool, _ in calls]
    assert [record["status"] for record in records] == ["ok", "ok", "rejected", "rejected", "denied", "ok",
                                                        "rejected"]
    query = records[1]
    assert query["sql"] == "SELECT city FROM demo.rides"
    assert query["rows"] == 4 and query["truncated"] is True and query["arguments"] == {"max_rows": 4}
    assert query["duration_ms"] >= 0 and query["error"] is None
    assert records[3]["table"] == "demo.secret" and "not available" in records[3]["error"]
    assert records[5]["rows"] == 2
    text = "\n".join(lines)
    for value in ("NYC", "BKK", "LDN", SECRET_VALUE):  # values from the results never reach the log
        assert value not in text


def test_a_tool_prefix_is_in_front_of_the_tool_name_of_every_audit_record_and_nowhere_else(lake, tmp_path):
    calls = [("list_tables", {}), ("query", {"sql": "SELECT city FROM demo.rides", "max_rows": 4}),
             ("query", {"sql": "COPY (SELECT 1) TO 'x.csv'"}), ("nope", {"x": 1})]
    with LakeTools.from_sources([lake.configs], allow="demo.rides", audit_path=tmp_path / "prefixed.jsonl",
                                tool_prefix="dashboard.") as prefixed, \
            LakeTools.from_sources([lake.configs], allow="demo.rides", audit_path=tmp_path / "plain.jsonl") as plain:
        answers = [(prefixed.call(tool, arguments), plain.call(tool, arguments)) for tool, arguments in calls]
        assert prefixed.tool_prefix == "dashboard." and plain.tool_prefix == ""
        prefixed.audit.close()
        plain.audit.close()
    records = [json.loads(line) for line in (tmp_path / "prefixed.jsonl").read_text().splitlines()]
    assert [record["tool"] for record in records] == ["dashboard." + tool for tool, _ in calls]
    assert [record["status"] for record in records] == ["ok", "ok", "rejected", "rejected"]
    assert [json.loads(line)["tool"] for line in (tmp_path / "plain.jsonl").read_text().splitlines()] \
        == [tool for tool, _ in calls]
    for with_prefix, without in answers:  # the answer to a call does not change, only its record
        assert (with_prefix.ok, with_prefix.status, with_prefix.error) == (without.ok, without.status, without.error)
        assert with_prefix.data.get("row_count") == without.data.get("row_count")


def test_a_tool_prefix_that_is_not_text_is_refused(lake, tmp_path):
    with pytest.raises(ValueError, match="tool_prefix must be text"):
        LakeTools.from_sources([lake.configs], allow="demo.rides", audit_path=tmp_path / "a.jsonl", tool_prefix=7)


def test_the_tool_name_of_an_audit_record_is_cut_at_200_characters_with_its_prefix(lake, tmp_path):
    with LakeTools.from_sources([lake.configs], allow="demo.rides", audit_path=tmp_path / "a.jsonl",
                                tool_prefix="dashboard.") as served:
        served.call("x" * 500, {})
        assert [record.tool for record in served.audit.records] == ["dashboard." + "x" * 190]


def test_audit_log_uses_an_iceberg_sink_that_can_audit(tmp_path, monkeypatch):
    received = []

    class FakeIcebergSink:
        def __init__(self, catalog_spec, base_dir):
            self.spec = catalog_spec

        def emit(self, event):  # the run-event API is not used for audit records
            raise AssertionError("emit() must not be used for audit records")

        def emit_audit(self, record):
            received.append(record)

        def flush(self):
            received.append("flushed")

    fake_events = types.ModuleType("local_data_platform.events")
    fake_events.IcebergSink = FakeIcebergSink
    monkeypatch.setitem(sys.modules, "local_data_platform.events", fake_events)
    sink = iceberg_audit_sink({"identifier": "demo", "warehouse_path": str(tmp_path)})
    assert isinstance(sink, FakeIcebergSink)
    log = AuditLog(tmp_path / "audit.jsonl", sink=sink)
    assert log.iceberg_enabled
    from local_data_platform.mcp_server.audit import AuditRecord

    log.record(AuditRecord(tool="query", status="ok", duration_ms=1.0, sql="SELECT 1", rows=1))
    log.close()
    assert received[0]["tool"] == "query" and received[0]["sql"] == "SELECT 1"
    assert received[-1] == "flushed"
    assert len((tmp_path / "audit.jsonl").read_text().splitlines()) == 1


def test_iceberg_audit_is_skipped_when_the_sink_cannot_audit(tmp_path, monkeypatch):
    class RunsOnlySink:
        def __init__(self, *args):
            raise AssertionError("must not be constructed")

    fake_events = types.ModuleType("local_data_platform.events")
    fake_events.IcebergSink = RunsOnlySink
    monkeypatch.setitem(sys.modules, "local_data_platform.events", fake_events)
    assert iceberg_audit_sink({"identifier": "demo", "warehouse_path": str(tmp_path)}) is None
    monkeypatch.setitem(sys.modules, "local_data_platform.events", None)
    assert iceberg_audit_sink({"identifier": "demo", "warehouse_path": str(tmp_path)}) is None


def test_default_audit_path_is_in_the_warehouse(lake):
    with LakeTools.from_sources([lake.configs], allow="demo.rides") as lake_tools:
        assert lake_tools.audit.path == lake.warehouse.resolve() / ".ldp" / "audit" / "mcp_audit.jsonl"
        lake_tools.call("list_tables", {})
    assert (lake.warehouse / ".ldp" / "audit" / "mcp_audit.jsonl").read_text().count("\n") == 1


def test_a_session_also_audits_to_the_ldp_audit_iceberg_table(lake):
    with LakeTools.from_sources([lake.configs], allow="demo.rides") as lake_tools:
        assert lake_tools.audit.iceberg_enabled
        lake_tools.call("list_tables", {})
        assert lake_tools.call("query", {"sql": "DROP TABLE rides"}).ok is False
    audit = lake.rides.catalog.load_table("_ldp.audit")
    rows = sorted(audit.scan().to_arrow().to_pylist(), key=lambda row: row["tool"])
    assert [(row["tool"], row["status"]) for row in rows] == [("list_tables", "ok"), ("query", "rejected")]
    assert rows[1]["sql"] == "DROP TABLE rides"
    with LakeTools.from_sources([lake.configs]) as lake_tools:
        assert "_ldp.audit" not in lake_tools.tables, "system tables are not served by default"


def test_iceberg_audit_can_be_turned_off(lake):
    with LakeTools.from_sources([lake.configs], allow="demo.rides", iceberg_audit=False) as lake_tools:
        assert not lake_tools.audit.iceberg_enabled
        lake_tools.call("list_tables", {})
    assert not lake.rides.catalog.table_exists("_ldp.audit")


# ---------------------------------------------------------------------- MCP protocol (in-process SDK client)


def _mcp():
    mcp = pytest.importorskip("mcp")
    from local_data_platform.mcp_server import build_server

    return mcp, build_server


@pytest.mark.parametrize("mode", ["legacy", "auto"])
def test_mcp_lists_the_ten_read_only_tools(tools, mode):
    mcp, build_server = _mcp()
    import anyio

    async def scenario():
        async with mcp.Client(build_server(tools), mode=mode) as client:
            listed = await client.list_tools()
            return client.server_info, client.instructions, listed.tools

    server_info, instructions, listed = anyio.run(scenario)
    assert sorted(tool.name for tool in listed) == TOOL_NAMES
    assert all(tool.annotations.read_only_hint and not tool.annotations.destructive_hint for tool in listed)
    by_name = {tool.name: tool for tool in listed}
    assert by_name["query"].input_schema["required"] == ["sql"]
    assert by_name["query"].input_schema["properties"]["max_rows"]["maximum"] == 50
    assert server_info.name == "local-data-platform"
    assert "SELECT" in instructions


def test_mcp_calls_every_tool_and_refuses_bad_sql(tools):
    mcp, build_server = _mcp()
    import anyio

    bad = ["COPY (SELECT 1) TO 'x.csv'", "ATTACH 'x.duckdb'", "INSTALL httpfs", "LOAD httpfs", "SET threads = 1",
           "PRAGMA version", "SELECT * FROM read_csv('/etc/passwd')", "SELECT * FROM glob('/*')", "SELECT 1; SELECT 2",
           "/* SELECT */ COPY (SELECT 1) TO 'x.csv'", "WITH x AS (SELECT 1) INSERT INTO t SELECT * FROM x"]

    async def scenario():
        results = {}
        async with mcp.Client(build_server(tools), mode="legacy") as client:
            results["list_tables"] = await client.call_tool("list_tables", {})
            results["describe_table"] = await client.call_tool("describe_table", {"table": "demo.rides"})
            results["query"] = await client.call_tool("query", {"sql": "SELECT count(*) AS n FROM demo.rides"})
            results["sample_rows"] = await client.call_tool("sample_rows", {"table": "demo.rides", "n": 1})
            results["profile_table"] = await client.call_tool("profile_table", {"table": "demo.rides"})
            results["table_history"] = await client.call_tool("table_history", {"table": "demo.rides"})
            results["get_dataset"] = await client.call_tool("get_dataset", {"name": "none_yet"})
            refused = [await client.call_tool("query", {"sql": sql}) for sql in bad]
        return results, refused

    results, refused = anyio.run(scenario)
    for name in ("list_tables", "describe_table", "query", "sample_rows", "profile_table", "table_history"):
        assert results[name].is_error is False, (name, results[name].content)
        assert json.loads(results[name].content[0].text) == results[name].structured_content
    assert results["query"].structured_content["rows"] == [[6]]
    assert results["sample_rows"].structured_content["row_count"] == 1
    profiled = results["profile_table"].structured_content
    assert profiled["row_count"] == 6 and [column["column"] for column in profiled["columns"]] == [
        "ride_id", "city", "fare", "pickup_ts"]
    dataset = results["get_dataset"]
    assert dataset.is_error or dataset.structured_content["available"] is False
    for sql, result in zip(bad, refused):
        assert result.is_error is True, sql
        assert result.structured_content["error"]["type"] in ("QueryRejected", "AccessDenied"), sql


def test_building_the_server_does_not_configure_logging(tools):
    _, build_server = _mcp()
    root = logging.getLogger()
    before = (list(root.handlers), root.level)
    build_server(tools)
    assert (list(root.handlers), root.level) == before


# ---------------------------------------------------------------------- CLI


def test_add_cli_registers_ldp_mcp():
    parser = argparse.ArgumentParser(prog="ldp")
    returned = add_cli(parser.add_subparsers(dest="command"))
    assert isinstance(returned, argparse.ArgumentParser)
    args = parser.parse_args(["mcp", "--config", "a", "--config", "b", "--catalog", "c.json", "--allow", "demo.*",
                              "--max-rows", "7", "--timeout", "2.5", "--no-native"])
    assert args.handler is run_command
    assert args.config == ["a", "b"] and args.catalog == ["c.json"] and args.allow == ["demo.*"]
    assert args.max_rows == 7 and args.timeout == 2.5 and args.no_native is True
    assert not hasattr(args, "verbose")  # SUPPRESS keeps a top-level -v intact
    with pytest.raises(SystemExit):
        parser.parse_args(["mcp", "--max-rows", "0"])


def test_no_iceberg_audit_reaches_lake_tools(monkeypatch):
    pytest.importorskip("mcp")
    seen = {}

    class Stop(Exception):
        pass

    def fake_from_sources(configs, catalogs, **kwargs):
        seen.update(kwargs)
        raise Stop

    monkeypatch.setattr(LakeTools, "from_sources", staticmethod(fake_from_sources))
    parser = argparse.ArgumentParser(prog="ldp")
    add_cli(parser.add_subparsers(dest="command"))
    for argv, expected in ((["mcp", "--config", "x.json"], True),
                           (["mcp", "--config", "x.json", "--no-iceberg-audit"], False)):
        with pytest.raises(Stop):
            run_command(parser.parse_args(argv))
        assert seen["iceberg_audit"] is expected


def test_ldp_mcp_takes_a_layer_and_passes_it_on(monkeypatch, capsys):
    pytest.importorskip("mcp")
    seen = {}

    class Stop(Exception):
        pass

    def fake_from_sources(configs, catalogs, **kwargs):
        seen.update(kwargs)
        raise Stop

    monkeypatch.setattr(LakeTools, "from_sources", staticmethod(fake_from_sources))
    parser = argparse.ArgumentParser(prog="ldp")
    add_cli(parser.add_subparsers(dest="command"))
    for argv, expected in ((["mcp", "--config", "x.json"], None),
                           (["mcp", "--config", "x.json", "--layer", "gold"], "gold"),
                           (["mcp", "--config", "x.json", "--layer", "silver"], "silver")):
        with pytest.raises(Stop):
            run_command(parser.parse_args(argv))
        assert seen["layer"] == expected
    with pytest.raises(SystemExit):
        parser.parse_args(["mcp", "--layer", "platinum"])
    assert "invalid choice: 'platinum'" in capsys.readouterr().err
    with pytest.raises(SystemExit):
        parser.parse_args(["mcp", "--help"])
    assert "--layer {bronze,silver,gold}" in capsys.readouterr().out


def test_the_banner_of_a_server_of_one_layer_says_which(lake, tmp_path, capsys, monkeypatch):
    pytest.importorskip("mcp")
    import local_data_platform.mcp_server.server as server

    monkeypatch.setattr(server, "serve_stdio", lambda tools: None)
    _document(lake.rides, Docs(layer="gold"))

    code = mcp_main(["--config", str(lake.configs), "--layer", "gold", "--audit", str(tmp_path / "audit.jsonl"),
                     "--no-iceberg-audit"])

    assert code == 0 and "serving 1 tables of the gold layer over stdio (demo.rides)" in capsys.readouterr().err


def test_cli_errors_are_one_line(tmp_path, capsys, monkeypatch):
    pytest.importorskip("mcp")
    monkeypatch.chdir(tmp_path)
    assert mcp_main([]) == 1
    assert "needs at least one --config or --catalog" in capsys.readouterr().err
    empty = tmp_path / "empty"
    empty.mkdir()
    assert mcp_main(["--config", str(empty)]) == 1
    assert "no tables to serve" in capsys.readouterr().err
    assert mcp_main(["--config", str(tmp_path / "missing.json")]) == 1
    assert "not found" in capsys.readouterr().err
    assert not (tmp_path / ".ldp").exists()  # a server that answered nothing leaves no audit file


def test_main_leaves_logging_as_it_found_it(lake, tmp_path, monkeypatch):
    pytest.importorskip("mcp")
    import local_data_platform.mcp_server.server as server

    monkeypatch.setattr(server, "serve_stdio", lambda tools: None)
    package_logger = logging.getLogger(PACKAGE_LOGGER)
    before = (package_logger.level, list(package_logger.handlers))

    assert mcp_main(["-v", "--config", str(lake.configs), "--audit", str(tmp_path / "audit.jsonl"),
                     "--no-iceberg-audit"]) == 0
    assert mcp_main(["--config", str(tmp_path / "missing.json")]) == 1

    assert (package_logger.level, list(package_logger.handlers)) == before


def test_audit_file_is_created_on_the_first_record(tmp_path):
    from local_data_platform.mcp_server.audit import AuditRecord

    log = AuditLog(tmp_path / "logs" / "audit.jsonl")
    assert not (tmp_path / "logs").exists()
    log.record(AuditRecord(tool="list_tables", status="ok", duration_ms=0.1))
    log.close()
    log.record(AuditRecord(tool="late", status="ok", duration_ms=0.1))
    assert [json.loads(line)["tool"] for line in (tmp_path / "logs" / "audit.jsonl").read_text().splitlines()] == [
        "list_tables"]
    assert [record.tool for record in log.records] == ["list_tables", "late"]


def test_importing_the_package_loads_neither_sdk_nor_duckdb():
    code = ("import sys, local_data_platform.mcp_server; "
            "print(sorted(m for m in ('mcp', 'mcp_types', 'duckdb', 'anyio') if m in sys.modules))")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "[]"


# ---------------------------------------------------------------------- stdio, end to end


def test_example_agent_client_over_stdio(tmp_path):
    pytest.importorskip("mcp")
    command = f"{sys.executable} -m local_data_platform.mcp_server"
    completed = subprocess.run(
        [sys.executable, str(REPO_ROOT / "examples" / "agent_client.py"), "--workdir", str(tmp_path / "lake"),
         "--server-cmd", command], capture_output=True, text=True, timeout=300, cwd=tmp_path)
    assert completed.returncode == 0, completed.stdout[-3000:] + completed.stderr[-3000:]
    out = completed.stdout
    assert "Every tool answered, and every forbidden request was refused." in out
    for step in ("1. list_tables", "2. search_catalog", "3. describe_table", "4. sample_rows", "5. profile_table",
                 "6. table_history", "7. query", "9. get_dataset", "10. list_metrics", "11. query_metric",
                 "12. things an agent must not be able to do"):
        assert step in out
    assert "hint: " in out and "context: LINE 1: " in out
    assert "read release r1" in out and "a filter was not kept" not in out
    records = (tmp_path / "lake" / "mcp_audit.jsonl").read_text().splitlines()
    # Steps 1-12 make 20 calls: 16 of the tables, which include the search for the table, a query with a typo in the
    # table name, list_metrics, query_metric, and a metric that does not exist and a filter that is SQL. When DuckDB's
    # iceberg extension is installed the tables are served natively, get_dataset returns SQL, and the client re-reads
    # the pinned snapshot with one more query.
    native = "access=native" in out
    assert native == ("re-read through the pinned snapshot" in out)
    assert len(records) == (21 if native else 20)
    assert [json.loads(line)["tool"] for line in records[:2]] == ["list_tables", "search_catalog"]
