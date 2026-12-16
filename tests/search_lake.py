"""A small lake for the tests of the catalog search.

It has tables that say what they mean, tables that say nothing about themselves, and one table, ``secret.salaries``,
that a test keeps off the allowlist. Every table is a real Iceberg table in a SQLite catalog, with its contract written
by ``apply_contract`` as ``ldp run`` writes it, and a config for each one, so that ``discover_tables`` finds them as it
finds the tables of a user.
"""

import json
from pathlib import Path

import pyarrow as pa

from local_data_platform import contracts
from local_data_platform.format.iceberg import Iceberg

DOCS = {
    "gold.churn_by_month": {
        "layer": "gold",
        "description": "Customer churn for each month, counted in the month a customer stops ordering.",
        "owner": "customer insights", "grain": "one row for each month", "primary_key": ["month"],
        "columns": {"month": "The first day of the month.",
                    "customers_at_start": "How many customers had an order in the month before.",
                    "churned": "How many of them have no order in this month.",
                    "churn_rate": "churned divided by customers_at_start."}},
    "gold.daily_sales": {
        "layer": "gold",
        "description": "Orders, revenue and the average ticket for each restaurant on each day it had an order.",
        "owner": "restaurant operations", "grain": "one row for each restaurant on each day",
        "columns": {"restaurant_id": "The restaurant.", "day": "The day.", "orders": "How many orders it took.",
                    "revenue": "What those orders cost.", "avg_ticket": "The revenue divided by the orders."}},
    "silver.fct_orders": {
        "description": "One row for each order, the latest version of it, with its total.",
        "columns": {"order_id": "The order.", "total_amount": "What the customer paid."}},
}

COLUMNS = {
    "gold.churn_by_month": {"month": ["2026-01-01", "2026-02-01"], "customers_at_start": [10, 12], "churned": [2, 3],
                            "churn_rate": [0.2, 0.25], "active_customers": [11, 12]},
    "gold.daily_sales": {"restaurant_id": ["r1", "r2"], "day": ["2026-01-01", "2026-01-01"], "orders": [4, 5],
                         "revenue": [40.0, 55.5], "avg_ticket": [10.0, 11.1]},
    "silver.fct_orders": {"order_id": ["o1", "o2"], "customer_id": ["c1", "c2"], "total_amount": [9.5, 12.0]},
    "raw.customers": {"customer_id": ["c1", "c2"], "city": ["Pune", "Delhi"],
                      "signup_date": ["2026-01-01", "2026-01-02"]},
    "raw.orders": {"order_id": ["o1", "o2"], "customer_id": ["c1", "c2"], "order_ts": ["2026-01-01", "2026-01-02"]},
    "secret.salaries": {"employee": ["ann", "bob"], "salary": [1000, 2000]},
}

#: The tables of the lake in the order that discovery finds them, which is the order of their config files.
TABLES = sorted(COLUMNS)


def _write_config(configs: Path, namespace: str, name: str) -> None:
    """The config of a table of the lake, whose warehouse is ``../warehouse`` of the folder of configs."""
    config = {"identifier": f"{namespace}_{name}", "metadata": {
        "source": {"name": name, "format": "CSV", "path": f"data/{name}.csv"},
        "target": {"name": name, "format": "ICEBERG",
                   "catalog": {"identifier": namespace, "warehouse_path": "../warehouse"}}}}
    (configs / f"{namespace}_{name}.json").write_text(json.dumps(config))


def build_lake(root: Path) -> Path:
    """Write the lake and a folder of configs under ``root``, and return the folder of configs."""
    warehouse = root / "warehouse"
    configs = root / "configs"
    configs.mkdir(parents=True)
    for identifier, columns in COLUMNS.items():
        namespace, name = identifier.split(".")
        target = Iceberg(name, {"identifier": namespace, "warehouse_path": str(warehouse)})
        target.put(pa.table(columns))
        if identifier in DOCS:
            contracts.apply_contract(target.table(), contracts.parse_docs(DOCS[identifier]))
        _write_config(configs, namespace, name)
    return configs


def add_listings(root: Path, identifier: str, columns: dict, *, docs: dict | None = None) -> Iceberg:
    """Write the table ``namespace.name`` of ``identifier`` to the lake under ``root``, with a config for it.

    The folder of configs is ``root/configs``, as :func:`build_lake` has it, and it may hold other tables. ``docs`` is
    written as the contract of the table when it is given. The returned table takes more rows with
    ``put(rows, "append")``.
    """
    namespace, name = identifier.split(".")
    target = Iceberg(name, {"identifier": namespace, "warehouse_path": str(root / "warehouse")})
    target.put(pa.table(columns))
    if docs is not None:
        contracts.apply_contract(target.table(), contracts.parse_docs(docs))
    configs = root / "configs"
    configs.mkdir(parents=True, exist_ok=True)
    _write_config(configs, namespace, name)
    return target


def add_table_with_no_snapshot(root: Path, identifier: str, schema: pa.Schema) -> Iceberg:
    """Create the table ``namespace.name`` of ``identifier`` with ``schema`` and no row, and write a config for it.

    No row was ever written, so the table has no snapshot yet. The returned table takes rows with
    ``put(rows, "append")``.
    """
    namespace, name = identifier.split(".")
    target = Iceberg(name, {"identifier": namespace, "warehouse_path": str(root / "warehouse")})
    target.catalog.create_table(target.identifier, schema=schema)
    configs = root / "configs"
    configs.mkdir(parents=True, exist_ok=True)
    _write_config(configs, namespace, name)
    return target


def add_system_table(configs: Path) -> None:
    """Add ``_ldp.runs``, a table of the system namespace that ``ldp run`` keeps its history in, and a config for it."""
    Iceberg("runs", {"identifier": "_ldp", "warehouse_path": str(configs.parent / "warehouse")}).put(
        pa.table({"run_id": ["r1", "r2"], "pipeline_status": ["ok", "failed"]}))
    config = {"identifier": "_ldp_runs", "metadata": {
        "source": {"name": "runs", "format": "CSV", "path": "data/runs.csv"},
        "target": {"name": "runs", "format": "ICEBERG",
                   "catalog": {"identifier": "_ldp", "warehouse_path": "../warehouse"}}}}
    (configs / "_ldp_runs.json").write_text(json.dumps(config))


def missing_config(configs: Path) -> None:
    """Add a config whose table was never written, which discovery reports as unavailable."""
    config = {"identifier": "gold_not_built", "metadata": {
        "source": {"name": "not_built", "format": "CSV", "path": "data/not_built.csv"},
        "target": {"name": "not_built", "format": "ICEBERG",
                   "catalog": {"identifier": "gold", "warehouse_path": "../warehouse"}}}}
    (configs / "gold_not_built.json").write_text(json.dumps(config))
