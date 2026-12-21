"""A small lake for the tests of the context pack of ``ldp ask``, with one table of each kind that the pack describes.

``gold.gold_revenue`` carries a full contract, has a metric, two checks of which one fails on a value that no other
text of the tests holds (:data:`BAD_CITY`), and holds the verdict of the last time they ran. ``silver.restaurants``
carries a contract too, and its primary key is a column of the gold table, which is what makes the two join.
``lake.silver_orders`` carries none, so its config describes it, and it is a silver table by the prefix of its name.
``raw.bronze_events`` is the same for a bronze table, with an ``accepted_values`` check that has too many values to
list. ``demo.rides`` is in a catalog of its own that no config writes, so nothing describes it but its name.

The gold table is written by ``ldp run`` from a CSV file, so its contract is the one that a run writes and ``_ldp``
holds the verdict of its checks. The other tables are made with :class:`~local_data_platform.format.iceberg.Iceberg`
and ``apply_contract``. No model, no network and no DuckDB extension is used.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pyarrow as pa

from local_data_platform import contracts
from local_data_platform.etl import run_config
from local_data_platform.format.iceberg import Iceberg

BAD_CITY = "Sentinel City 5521"
"""A city that ``gold.gold_revenue`` holds and its ``accepted_values`` check does not accept, so the check fails on it.
It is a cell value, and no pack may hold it."""
TOP_REVENUE = "4417.25"
"""The largest revenue of ``gold.gold_revenue``. The ``range`` check on the column keeps it in the ledger as the largest
value that it saw, which is a number computed from the rows, and no pack may hold it either."""
OWNER = "finance"
STATUSES = tuple(f"status_{number:02d}" for number in range(30))
"""The values of an ``accepted_values`` check that has more than the pack lists."""
KINDS = ["click", "view", "buy"]

GOLD_DOCS = {
    "layer": "gold", "description": "Revenue and orders for each restaurant and month.", "owner": OWNER,
    "grain": "one row for each restaurant in each month", "primary_key": ["restaurant", "month"],
    "columns": {"restaurant": "The restaurant.", "month": "The first day of the month.",
                "city": "Where the restaurant is.", "revenue": "Money taken in the month.",
                "orders": "Orders taken in the month."}}
RESTAURANT_DOCS = {
    "layer": "silver", "description": "One row for each restaurant that has ever been open.", "owner": "operations",
    "grain": "one row for each restaurant", "primary_key": ["restaurant"],
    "columns": {"restaurant": "The name that the restaurant trades under.", "city": "Where it is."}}
GOLD_CSV = (f"restaurant,month,city,revenue,orders\nChai Corner,2026-01-01,Pune,100.0,10\n"
            f"Chai Corner,2026-02-01,Pune,120.0,12\nDosa House,2026-01-01,{BAD_CITY},{TOP_REVENUE},9\n")
GOLD_CHECKS = {"on_failure": "warn", "checks": [
    {"check": "row_count", "min": 1},
    {"check": "accepted_values", "column": "city", "values": ["Pune", "Delhi"]},
    {"check": "range", "column": "revenue", "min": 0}]}
BRONZE_CHECKS = {"checks": [
    {"check": "accepted_values", "column": "kind", "values": KINDS},
    {"check": "accepted_values", "column": "status", "values": list(STATUSES)}]}

METRICS = {
    "apiVersion": "ldp/v1", "kind": "Metrics", "identifier": "finance_metrics", "who": "finance@example.com",
    "semantic_models": [{
        "name": "monthly_revenue", "table": "gold.gold_revenue",
        "description": "Revenue for each restaurant and month.",
        "time_dimension": {"column": "month", "grains": ["month", "quarter", "year"]}, "dimensions": ["city"],
        "measures": [{"name": "revenue_sum", "agg": "sum", "expr": "revenue"},
                     {"name": "order_sum", "agg": "sum", "expr": "orders"}]}],
    "metrics": [
        {"name": "revenue", "type": "simple", "measure": "revenue_sum", "format": "currency",
         "description": "Money taken."},
        {"name": "orders", "type": "simple", "measure": "order_sum", "description": "Orders taken."}]}


def write(path: Path, content: Any) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content if isinstance(content, str) else json.dumps(content, indent=2))
    return path


def _table(root: Path, namespace: str, name: str, columns: dict[str, pa.Array | list]) -> Iceberg:
    table = Iceberg(name, {"identifier": namespace, "warehouse_path": str(root / "warehouse")})
    table.put(pa.table(columns))
    return table


def _config(root: Path, namespace: str, name: str, *, docs=None, quality=None, **words: str) -> Path:
    """The config that writes ``<namespace>.<name>``, as one that something else builds does: with the table as both."""
    catalog = {"identifier": namespace, "warehouse_path": "warehouse"}
    metadata: dict[str, Any] = {"source": {"name": name, "format": "ICEBERG", "catalog": catalog},
                                "target": {"name": name, "format": "ICEBERG", "catalog": catalog}}
    if docs is not None:
        metadata["docs"] = docs
    if quality is not None:
        metadata["quality"] = quality
    return write(root / f"{name}.json", {"identifier": name, "metadata": metadata, **words})


def build_lake(base: Path, *, run_gold: bool = True) -> Path:
    """Make the lake under ``base`` and return the folder of its configs, which is ``base/lake``.

    Args:
        base: An empty folder.
        run_gold: Run the config of the gold table, which writes the table and the verdict of its checks to ``_ldp``.
            The verdict is a failed one, because of :data:`BAD_CITY`. Without it the table is made by hand and no check
            has ever run.
    """
    root = base / "lake"
    gold_path = write_gold_config(root)
    if run_gold:
        write(root / "revenue.csv", GOLD_CSV)
        result = run_config(gold_path)
        assert result.status == "published", result
    else:
        gold = _table(root, "gold", "gold_revenue", {
            "restaurant": ["Chai Corner"], "month": ["2026-01-01"], "city": ["Pune"], "revenue": [1.0], "orders": [1]})
        contracts.apply_contract(gold.table(), contracts.parse_docs(GOLD_DOCS))
    restaurants = _table(root, "silver", "restaurants", {
        "restaurant": ["Chai Corner", "Dosa House"], "city": ["Pune", "Pune"]})
    contracts.apply_contract(restaurants.table(), contracts.parse_docs(RESTAURANT_DOCS))
    _config(root, "silver", "restaurants", docs=RESTAURANT_DOCS, who="operations")
    aliases = _table(root, "silver", "restaurant_aliases", {"restaurant": ["Chai Corner"], "alias": ["CC"]})
    contracts.apply_contract(aliases.table(), contracts.parse_docs({
        "layer": "silver", "description": "Other names of a restaurant.", "primary_key": ["restaurant"]}))
    _config(root, "silver", "restaurant_aliases", docs={"layer": "silver"})
    visits = _table(root, "silver", "visits", {"restaurant": [1, 2], "visited": ["2026-01-02", "2026-01-03"]})
    contracts.apply_contract(visits.table(), contracts.parse_docs({"layer": "silver", "primary_key": ["visited"]}))
    _config(root, "silver", "visits", docs={"layer": "silver"})
    _table(root, "lake", "silver_orders", {"order_id": [1, 2], "restaurant": ["Chai Corner", "Dosa House"],
                                           "amount": [10.5, 20.0]})
    _config(root, "lake", "silver_orders", who="the orders team", what="Orders, one row for each order.",
            where="landing/orders.csv", when="every morning", how="cleaned and typed")
    _table(root, "raw", "bronze_events", {"event_id": [1, 2, 3], "kind": list(KINDS), "status": ["status_00"] * 3})
    _config(root, "raw", "bronze_events", quality=BRONZE_CHECKS, who="data platform", what="Clickstream events.",
            where="the events API", when="every hour", how="kept as they came")
    write(root / "metrics.json", METRICS)
    return root


def write_gold_config(root: Path) -> Path:
    """The config that loads ``revenue.csv`` into ``gold.gold_revenue`` with its contract and its two checks, and keeps
    the events of its runs in ``_ldp``, where the verdict of the checks is read from."""
    return write(root / "gold_revenue.json", {
        "identifier": "gold_revenue", "who": "finance team", "metadata": {
            "source": {"name": "revenue", "format": "CSV", "path": "revenue.csv"},
            "target": {"name": "gold_revenue", "format": "ICEBERG", "write_mode": "overwrite",
                       "catalog": {"identifier": "gold", "warehouse_path": "warehouse"}},
            "docs": GOLD_DOCS, "quality": GOLD_CHECKS, "observability": {"sinks": ["iceberg"]}}})


def add_rides(base: Path) -> Path:
    """A catalog spec for ``demo.rides``, which no config writes, so that nothing describes it but its name."""
    other = base / "other"
    _table(other, "demo", "rides", {"ride_id": [1, 2, 3], "city": ["Pune", "Pune", "Delhi"]})
    return write(other / "catalog.json", {"catalog": {"type": "local", "identifier": "demo",
                                                      "warehouse_path": "warehouse"}})
