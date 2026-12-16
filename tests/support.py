"""Helpers shared by test modules: a small lake, a dbt project writer, a dbt runner and a stand-in dbt."""

import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import duckdb
import pyarrow as pa
import pytest

from local_data_platform.format.iceberg import Iceberg

# --------------------------------------------------------------------------- DuckDB's iceberg extension


def _iceberg_extension_loads() -> bool:
    connection = duckdb.connect()
    try:
        row = connection.execute(
            "SELECT installed FROM duckdb_extensions() WHERE extension_name = 'iceberg'").fetchone()
        if not row or not row[0]:
            return False
        connection.execute("LOAD iceberg")
        return True
    except duckdb.Error:
        return False
    finally:
        connection.close()


requires_iceberg_extension = pytest.mark.skipif(
    not _iceberg_extension_loads(),
    reason="DuckDB's iceberg extension is not installed; run duckdb.connect().execute('INSTALL iceberg') once",
)


# --------------------------------------------------------------------------- DuckDB's fts extension


def fts_extension_loads() -> bool:
    """Whether DuckDB's fts extension loads here, asked as the record search asks it, so that nothing is downloaded."""
    from local_data_platform.search.fts import SETTINGS

    connection = duckdb.connect(":memory:", config=SETTINGS)
    try:
        connection.execute("LOAD fts")
        return True
    except duckdb.Error:
        return False
    finally:
        connection.close()


FTS_REQUIRED = os.environ.get("LDP_REQUIRE_FTS") == "1"
"""CI sets ``LDP_REQUIRE_FTS=1`` after it installs the extension, so that a test that needs it fails there if it is
missing, where on a laptop it skips."""

requires_fts_extension = pytest.mark.skipif(
    not FTS_REQUIRED and not fts_extension_loads(),
    reason="DuckDB's fts extension is not installed; run python -c \"import duckdb; duckdb.sql('INSTALL fts')\" once",
)


class ScanConnection:
    """A stand-in DuckDB connection that records its SQL, reports the iceberg extension as loaded and says whether
    DuckDB has the ``parquet_can_have_nan`` setting, which DuckDB 2.0.1 has and 1.5.6 has not. ``reports`` names the
    columns that ``iceberg_snapshots`` and ``iceberg_metadata`` report, which differ by DuckDB version, and a query of
    either function gets all of them in one row, as its ``SELECT *`` does. CI has no extension and runs the tests that
    use it."""

    def __init__(self, has_nan_setting: bool, reports: dict[str, list[str]] | None = None):
        self.has_nan_setting = has_nan_setting
        self.reports = reports or {}
        self.statements: list[str] = []
        self._rows: list[tuple] = []
        self._table = pa.table({})

    def execute(self, sql, params=None):
        self.statements.append(sql)
        self._rows = []
        self._table = pa.table({})
        if "duckdb_extensions()" in sql:
            self._rows = [(True, True)]
        elif "duckdb_settings()" in sql and self.has_nan_setting:
            self._rows = [(1,)]
        for function, names in self.reports.items():
            if f"FROM {function}(" in sql:
                self._table = pa.table({name: [name] for name in names})
        return self

    def fetchall(self):
        return self._rows

    def to_arrow_table(self):
        return self._table


# --------------------------------------------------------------------------- a small lake


def dataset_config(namespace: str, name: str) -> dict:
    """A dataset config whose target is the Iceberg table ``namespace.name`` (nothing needs to run it)."""
    return {
        "identifier": name,
        "metadata": {
            "source": {"name": name, "format": "CSV", "path": f"{name}.csv"},
            "target": {"name": name, "format": "ICEBERG",
                       "catalog": {"identifier": namespace, "warehouse_path": "../warehouse"}},
        },
    }


def add_table(root: Path, namespace: str, name: str, rows: int, *, start: int = 1) -> Iceberg:
    """Write ``rows`` rows into the Iceberg table ``namespace.name`` of the lake under ``root``.

    The lake is ``root/warehouse`` and its dataset configs are in ``root/config``, one per table, so
    ``root/config`` is a folder that ``discover_tables`` and ``register_sources`` can read.
    """
    table = Iceberg(name, {"identifier": namespace, "warehouse_path": str(root / "warehouse")})
    ids = list(range(start, start + rows))
    table.put(pa.table({"id": pa.array(ids, pa.int64()), "label": pa.array([f"{name}-{i}" for i in ids], pa.string()),
                        "amount": pa.array([i * 1.5 for i in ids], pa.float64())}))
    (root / "config").mkdir(exist_ok=True)
    (root / "config" / f"{namespace}.{name}.json").write_text(json.dumps(dataset_config(namespace, name)))
    return table


def add_nan_table(root: Path, namespace: str, name: str) -> Iceberg:
    """Write the Iceberg table ``namespace.name`` of the lake under ``root``, with a NaN in its float column ``x``.

    The lake is laid out as :func:`add_table` lays it out. pyiceberg writes the data file with pyarrow, which leaves NaN
    out of the min and max statistics of ``x``, so a DuckDB that skips row groups on those statistics, as DuckDB 2.0.1
    does unless the scan says ``can_have_nan``, finds no NaN. The NaN row is ``id`` 2, and ``id`` 4 has no ``x``.
    """
    table = Iceberg(name, {"identifier": namespace, "warehouse_path": str(root / "warehouse")})
    table.put(pa.table({"id": pa.array(range(1, 9), pa.int64()),
                        "x": pa.array([10.0, float("nan"), 5.5, None, 30.0, 12.25, 200.0, 7.0], pa.float64())}))
    (root / "config").mkdir(exist_ok=True)
    (root / "config" / f"{namespace}.{name}.json").write_text(json.dumps(dataset_config(namespace, name)))
    return table


def build_lake(root: Path) -> Path:
    """A lake of ``raw.orders`` (3 rows), ``raw.customers`` (2) and ``ref.cities`` (2). Returns its config folder."""
    add_table(root, "raw", "orders", 3)
    add_table(root, "raw", "customers", 2)
    add_table(root, "ref", "cities", 2)
    return root / "config"


def near(estimate: float, exact: float, rel: float = 0.4) -> bool:
    """Whether a figure that DuckDB only estimates is as near the exact figure as an estimate can be asked to be.

    DuckDB's ``approx_count_distinct`` counted 7 distinct strings as 6 on DuckDB 1.1.0, and 1000 distinct integers as
    1249 on 1.5.6, so a test must not ask for more than one off, or ``rel`` of the exact figure, whichever is more.
    """
    return abs(estimate - exact) <= max(1, rel * exact)


def relation_rows(database: Path, relation: str) -> list[tuple]:
    """Every row of ``relation`` in the DuckDB file, read through a short-lived connection."""
    with duckdb.connect(str(database), read_only=True) as connection:
        return connection.execute(f"SELECT * FROM {relation} ORDER BY 1").fetchall()


def relations(database: Path) -> dict[str, str]:
    """``schema.name`` to ``VIEW`` or ``BASE TABLE`` for every user relation in the DuckDB file."""
    with duckdb.connect(str(database), read_only=True) as connection:
        rows = connection.execute(
            "SELECT table_schema, table_name, table_type FROM information_schema.tables "
            "WHERE table_schema NOT IN ('information_schema', 'pg_catalog')").fetchall()
    return {f"{schema}.{name}": kind for schema, name, kind in rows}


# --------------------------------------------------------------------------- dbt

DBT_PROJECT = """\
name: {name}
version: "1.0.0"
profile: {name}
model-paths: ["models"]
flags:
  send_anonymous_usage_stats: false
  use_colors: false
"""
PROFILES = """\
{name}:
  target: dev
  outputs:
    dev:
      type: duckdb
      path: {database}
      threads: 1
      settings:
        autoinstall_known_extensions: false
"""


def write_dbt_project(folder: Path, models: dict[str, str], *, schema_yml: str | None = None,
                      database: str = "target/ldp_build.duckdb", name: str = "smoke") -> Path:
    """Write a dbt project: ``models`` maps a model name to its SQL, ``schema_yml`` is the optional schema file."""
    (folder / "models").mkdir(parents=True)
    (folder / "dbt_project.yml").write_text(DBT_PROJECT.format(name=name))
    (folder / "profiles.yml").write_text(PROFILES.format(name=name, database=database))
    for model, sql in models.items():
        (folder / "models" / f"{model}.sql").write_text(sql)
    if schema_yml is not None:
        (folder / "models" / "schema.yml").write_text(schema_yml)
    return folder


def dbt_model(name, *, materialized="table", unique_key=None, meta=None, schema="main", alias=None, description="",
              depends_on=(), columns=None, tags=(), reads=()):
    """A model node as dbt 1.12 writes it to ``manifest.json``.

    ``columns`` maps a column name to its description, ``depends_on`` names the models it reads, and ``reads`` names the
    sources it reads, each as ``"<schema>.<table>"``.
    """
    return {
        "unique_id": f"model.shop.{name}", "resource_type": "model", "name": name, "alias": alias or name,
        "schema": schema, "description": description, "tags": list(tags),
        "columns": {column: {"name": column, "description": text} for column, text in (columns or {}).items()},
        "config": {"materialized": materialized, "unique_key": unique_key, "meta": dict(meta or {})},
        "meta": dict(meta or {}),
        "depends_on": {"macros": [], "nodes": [*[f"model.shop.{parent}" for parent in depends_on],
                                               *[f"source.shop.{source}" for source in reads]]},
    }


GOLD_META = {"ldp_publish": True, "ldp_namespace": "gold", "owner": "shop analytics", "grain": "one row per day"}
"""The meta of a model that is published to the gold namespace. A gold table needs an owner and a grain."""

TOTALS_DOCS = {"description": "Orders and revenue.",
               "columns": {"orders": "How many orders.", "revenue": "What they cost."}}
"""The description and the column descriptions that a gold model with the columns ``orders`` and ``revenue`` needs."""


def dbt_artifacts(*models, statuses=None, args=None, sources=()):
    """``(manifest, run_results)`` for ``models``; every model succeeded unless ``statuses`` says otherwise.

    ``sources`` lists the sources of the manifest as ``"<schema>.<table>"``.
    """
    manifest = {"metadata": {"project_name": "shop"}, "nodes": {node["unique_id"]: node for node in models},
                "sources": {f"source.shop.{source}": {
                    "unique_id": f"source.shop.{source}", "resource_type": "source",
                    "source_name": source.split(".")[0], "name": source.split(".")[1], "schema": source.split(".")[0],
                    "identifier": source.split(".")[1]} for source in sources}}
    results = [{"unique_id": node["unique_id"], "status": (statuses or {}).get(node["name"], "success"),
                "message": "OK"} for node in models]
    return manifest, {"args": {"which": "build", "empty": False, **(args or {})}, "results": results}


FAKE_DBT = """#!PYTHON
import json
import sys
from pathlib import Path

here = Path(__file__).parent
plan = json.loads((here / "plan.json").read_text())
cwd = Path.cwd()
with (here / "calls.jsonl").open("a") as log:
    log.write(json.dumps({
        "argv": sys.argv[1:], "cwd": str(cwd),
        "sources_yaml_existed": (cwd / "models" / "_ldp_sources.yml").is_file(),
    }) + "\\n")
if plan.get("sql"):
    import duckdb
    with duckdb.connect(plan["database"]) as connection:
        for statement in plan["sql"]:
            connection.execute(statement)
target = cwd / plan.get("target", "target")
for name, content in plan.get("artifacts", {}).items():
    target.mkdir(parents=True, exist_ok=True)
    (target / name).write_text(json.dumps(content))
print(plan.get("say", "fake dbt ran"))
sys.exit(plan.get("exit", 0))
"""


class FakeDbt:
    """An executable that stands in for ``dbt``: it logs each call, then does what :meth:`will` said."""

    def __init__(self, folder: Path):
        folder.mkdir(parents=True)
        self.folder = folder
        self.path = folder / "dbt"
        self.path.write_text(FAKE_DBT.replace("PYTHON", sys.executable))
        self.path.chmod(0o755)
        self.will()

    def will(self, **plan) -> None:
        (self.folder / "plan.json").write_text(json.dumps(plan))

    @property
    def calls(self) -> list[dict]:
        log = self.folder / "calls.jsonl"
        return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []


def load_example_module(name: str, path: Path):
    """Import ``path``, a script in ``examples/``, as a module called ``name`` without putting it on ``sys.path``."""
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def without_log_warnings(err: str) -> str:
    """``err`` without the log lines ``ldp`` writes to stderr, which depend on the machine.

    Without DuckDB's iceberg extension, registering sources in auto mode logs a warning that says how to install it,
    and an exact comparison of what ``ldp`` printed must not depend on whether the extension is installed.
    """
    return "".join(line for line in err.splitlines(keepends=True) if not line.startswith("WARNING "))


RESTAURANT_RUN = Path(__file__).resolve().parents[1] / "examples" / "restaurant" / "run.py"


def restaurant_raw_tables(folder: Path) -> Path:
    """Load the four small raw tables of the restaurant example into ``folder`` and return its folder of configs.

    They are ``raw.restaurants``, ``raw.customers``, ``raw.menu_items`` and ``raw.reviews``, loaded by
    ``load_dimensions`` of the walkthrough from the CSV files of the generator and with their checks, so this needs
    neither dbt nor an Excel reader. The warehouse layer loads the same four tables, the restaurants from the workbook.
    """
    run = load_example_module("example_restaurant_run_listings", RESTAURANT_RUN)
    work = run.prepare_workdir(folder / "work")
    run.load_dimensions(work, run.generate.generate())
    return work / "config"


FIXTURE_PROJECT = Path(__file__).parent / "fixtures" / "dbt_project"


def copy_fixture_project(destination: Path) -> Path:
    """Copy ``tests/fixtures/dbt_project`` to ``destination``.

    The project reads the lake in ``../lake`` (made with :func:`build_lake` on ``destination.parent / "lake"``)
    and publishes to the same lake: ``orders`` becomes ``silver.fct_orders`` and ``gold.gold_totals``.
    """
    shutil.copytree(FIXTURE_PROJECT, destination)
    return destination


def dbt_executable() -> str:
    """The dbt next to the Python interpreter, as ``ldp dbt`` looks for it."""
    found = shutil.which("dbt", path=str(Path(sys.executable).parent))
    assert found, "the dbt extra is installed but there is no dbt next to the interpreter"
    return found


def run_dbt(env: dict, project: Path, command: str, *args: str) -> subprocess.CompletedProcess:
    """Run ``dbt COMMAND`` on ``project`` with the version check off."""
    arguments = ["--no-version-check", command, "--project-dir", str(project), "--profiles-dir", str(project), *args]
    return subprocess.run([dbt_executable(), *arguments], capture_output=True, text=True, env=env, cwd=project,
                          timeout=300, check=False)


def run_results(project: Path) -> dict[str, str]:
    """Node name to status, from ``target/run_results.json``."""
    results = json.loads((project / "target" / "run_results.json").read_text())["results"]
    # A unique id is "model.<project>.<name>" or "test.<project>.<name>.<hash>".
    return {result["unique_id"].split(".")[2]: result["status"] for result in results}
