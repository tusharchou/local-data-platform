"""A small lake and a scripted model for the tests of ``ldp ask``.

The lake has one gold table, ``gold.gold_orders``, with a config that says it is built elsewhere, a ``metrics.json``
that defines ``orders``, ``revenue`` and ``churn_rate`` over it, and the release ``r1`` cut over it, so that a question
reads the snapshot that ``ldp report`` and ``ldp metrics query`` read. A second catalog, ``demo.rides``, lives in a
folder of its own with a catalog spec, for the questions that read two catalogs at once. One restaurant has a name that
no test data uses anywhere else, :data:`SENTINEL`, so that a test can look for it in everything that is sent to the
model.

The model is a script. :func:`reply` and the block builders make the responses that the Messages API would send, with
the fields that the API sends. They were written by hand from its documented shape. None was recorded from a model.
"""

from __future__ import annotations

import copy
import datetime as dt
import itertools
import json
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

import pyarrow as pa

from local_data_platform import contracts
from local_data_platform.format.iceberg import Iceberg
from local_data_platform.gold.build import build_gold

SENTINEL = "Sentinel Bistro 7431"
"""A restaurant name that nothing else in the tests says, which is a cell value of ``gold.gold_orders``."""
MODEL = "claude-opus-5-5"
D = Decimal

CATALOG = {"identifier": "gold", "warehouse_path": "warehouse"}
SCHEMA = pa.schema([
    ("month", pa.date32()), ("city", pa.string()), ("restaurant", pa.string()), ("orders", pa.int64()),
    ("revenue", pa.decimal128(18, 2)), ("customers_at_start", pa.int64()), ("churned", pa.int64())])
ROWS = [
    ("2026-01-01", "Pune", SENTINEL, 40, D("400.00"), 100, 10),
    ("2026-01-01", "Delhi", "Chai Corner", 30, D("270.00"), 80, 16),
    ("2026-02-01", "Pune", SENTINEL, 50, D("520.00"), 90, 9),
    ("2026-02-01", "Delhi", "Chai Corner", 20, D("150.00"), 64, 16),
]
"""Four rows. Pune has churned 19 of 190 customers (a tenth) and Delhi 32 of 144, so a ratio of sums and an average of
the two months' ratios give different numbers for Delhi."""
MORE_ROWS = [
    ("2026-03-01", "Pune", SENTINEL, 60, D("600.00"), 80, 8),
    ("2026-03-01", "Delhi", "Chai Corner", 10, D("90.00"), 48, 12),
]
"""A third month, which an ingest after the release adds, and which the release does not have."""

DOCS = {
    "layer": "gold", "description": "Orders, revenue and churn for each month, city and restaurant.",
    "grain": "one row for each restaurant in each month", "owner": "restaurant operations",
    "columns": {"month": "The first day of the month.", "city": "The city.", "restaurant": "The restaurant.",
                "orders": "Orders taken in the month.", "revenue": "Money taken in the month.",
                "customers_at_start": "Customers who had ordered in the month before.",
                "churned": "How many of them did not order in this month."}}
"""What the contract of ``gold.gold_orders`` says, which ``describe_table`` and ``list_tables`` show to the model."""

METRICS = {
    "apiVersion": "ldp/v1", "kind": "Metrics", "identifier": "restaurant_metrics", "who": "analytics@example.com",
    "semantic_models": [{
        "name": "monthly_orders", "table": "gold.gold_orders",
        "description": "Orders, revenue and churn for each month, city and restaurant.",
        "time_dimension": {"column": "month", "grains": ["day", "week", "month", "quarter", "year"]},
        "dimensions": ["city", "restaurant"],
        "measures": [
            {"name": "order_sum", "agg": "sum", "expr": "orders"},
            {"name": "revenue_sum", "agg": "sum", "expr": "revenue"},
            {"name": "start_sum", "agg": "sum", "expr": "customers_at_start"},
            {"name": "churned_sum", "agg": "sum", "expr": "churned"}]}],
    "metrics": [
        {"name": "orders", "type": "simple", "measure": "order_sum", "description": "Orders taken."},
        {"name": "revenue", "type": "simple", "measure": "revenue_sum", "format": "currency",
         "description": "Money taken."},
        {"name": "churn_rate", "type": "ratio", "numerator": "churned_sum", "denominator": "start_sum",
         "format": "percent",
         "description": "Customers who stopped ordering in the month, divided by the customers at its start."}],
}


def table_of(rows=ROWS) -> pa.Table:
    import datetime as dt

    columns = {name: [row[position] for row in rows] for position, name in enumerate(SCHEMA.names)}
    columns["month"] = [dt.date.fromisoformat(value) for value in columns["month"]]
    return pa.table(columns, schema=SCHEMA)


def write(path: Path, content: Any) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content if isinstance(content, str) else json.dumps(content, indent=2))
    return path


@dataclass
class Lake:
    """The lake of a test: where it is, and the handles that a test needs to change it or to look at it."""

    root: Path
    orders: Iceberg
    rides_spec: Path
    rides: Iceberg

    @property
    def configs(self) -> Path:
        """The folder of configs, which also holds ``metrics.json`` and the warehouse."""
        return self.root

    def snapshot_id(self, table: Iceberg | None = None) -> int:
        """The snapshot that the table is at now."""
        return (table or self.orders).table().current_snapshot().snapshot_id

    def ingest(self, rows=MORE_ROWS) -> int:
        """Append rows to ``gold.gold_orders`` after the release, and return the snapshot that the table is at then."""
        self.orders.put(table_of(rows))
        return self.snapshot_id()

    def release(self) -> None:
        """Cut a release over the gold table, which ``build_gold`` does when the table is built elsewhere."""
        built = build_gold(self.root, release=True)
        assert built.release is not None, built

    def release_without_the_table(self) -> None:
        """Cut a release ``r2`` that is the latest and does not hold ``gold.gold_orders``, by naming another table."""
        folder = self.root / "warehouse" / ".ldp" / "releases" / "gold"
        second = json.loads((folder / "r1.json").read_text())
        later = dt.datetime.now(dt.timezone.utc) + dt.timedelta(minutes=1)
        second.update(release="r2", number=2, created_at=later.isoformat())
        second["tables"][0]["table"] = "gold.some_other_table"
        write(folder / "r2.json", second)

    def add_gold_table(self, name: str = "gold_extra") -> Iceberg:
        """A second gold table, written after ``r1`` was cut, so that no release holds it."""
        table = Iceberg(name, {"identifier": "gold", "warehouse_path": str(self.root / "warehouse")})
        table.put(pa.table({"city": ["Pune", "Delhi"], "stalls": [3, 5]}))
        docs = {"layer": "gold", "description": "Stalls in each city.", "grain": "one row for each city",
                "owner": "restaurant operations"}
        write(self.root / f"{name}.json", {"identifier": name, "who": "ops", "metadata": {
            "source": {"name": name, "format": "ICEBERG", "catalog": CATALOG},
            "target": {"name": name, "format": "ICEBERG", "catalog": CATALOG}, "docs": docs}})
        contracts.apply_contract(table.table(), contracts.parse_docs(docs))
        return table


def build_lake(base: Path, *, release: bool = True) -> Lake:
    """Make the lake under ``base``: ``lake/`` with the gold table and ``other/`` with a second catalog."""
    root = base / "lake"
    orders = Iceberg("gold_orders", {"identifier": "gold", "warehouse_path": str(root / "warehouse")})
    orders.put(table_of())
    contracts.apply_contract(orders.table(), contracts.parse_docs(DOCS))
    write(root / "gold_orders.json", {"identifier": "gold_orders", "who": "ops", "metadata": {
        "source": {"name": "gold_orders", "format": "ICEBERG", "catalog": CATALOG},
        "target": {"name": "gold_orders", "format": "ICEBERG", "catalog": CATALOG}, "docs": DOCS}})
    write(root / "metrics.json", METRICS)
    other = base / "other"
    rides = Iceberg("rides", {"identifier": "demo", "warehouse_path": str(other / "warehouse")})
    rides.put(pa.table({"ride_id": [1, 2, 3], "city": ["Pune", "Pune", "Delhi"], "fare": [10.5, 20.0, 7.25]}))
    spec = write(other / "catalog.json", {"catalog": {"type": "local", "identifier": "demo",
                                                      "warehouse_path": "warehouse"}})
    lake = Lake(root, orders, spec, rides)
    if release:
        lake.release()
    return lake


def add_catalog(base: Path, identifier: str, name: str, folder: str = "extra") -> Path:
    """A catalog of its own under ``base/folder`` with one table of three rows, and the spec file that names it.

    The names are the caller's, so that a test can use a capital letter in the namespace or the name, or call the
    namespace ``main``.
    """
    other = base / folder
    table = Iceberg(name, {"identifier": identifier, "warehouse_path": str(other / "warehouse")})
    table.put(pa.table({"id": [1, 2, 3], "amount": [5.0, 6.0, 7.5]}))
    return write(other / "catalog.json", {"catalog": {"type": "local", "identifier": identifier,
                                                      "warehouse_path": "warehouse"}})


# --------------------------------------------------------------------------- the scripted model

_ids = itertools.count(1)


def text(value: str) -> dict[str, Any]:
    return {"type": "text", "text": value}


def thinking(value: str = "Let me look at the tables first.", signature: str = "c2lnbmF0dXJl") -> dict[str, Any]:
    return {"type": "thinking", "thinking": value, "signature": signature}


def redacted(data: str = "EmwKAhgBEgy3va3pzix/LafPsn4a") -> dict[str, Any]:
    return {"type": "redacted_thinking", "data": data}


def tool_use(name: str, call_id: str | None = None, **arguments: Any) -> dict[str, Any]:
    return {"type": "tool_use", "id": call_id or f"toolu_{next(_ids):04d}", "name": name, "input": arguments}


def usage(input_tokens: int = 1200, output_tokens: int = 300, cache_read: int = 0, cache_write: int = 0,
          **extra: Any) -> dict[str, Any]:
    return {"input_tokens": input_tokens, "output_tokens": output_tokens, "cache_creation_input_tokens": cache_write,
            "cache_read_input_tokens": cache_read, **extra}


def reply(*content: dict[str, Any], stop_reason: str | None = None, model: str = MODEL,
          usage_: dict[str, Any] | None = None, **extra: Any) -> dict[str, Any]:
    """One response of the Messages API: its blocks, the reason it stopped, the model that served it and its tokens."""
    if stop_reason is None:
        stop_reason = "tool_use" if any(block["type"] == "tool_use" for block in content) else "end_turn"
    return {"id": f"msg_{next(_ids):04d}", "type": "message", "role": "assistant", "model": model,
            "content": list(content), "stop_reason": stop_reason, "stop_sequence": None,
            "usage": usage_ or usage(), **extra}


def final(outcome: str = "answered", answer: str = "Done.", sql: str = "", tables_used=(), metrics_used=(),
          assumptions=(), missing: str = "", **extra: Any) -> dict[str, Any]:
    """The final reply of the model: one text block that holds the JSON of the output format."""
    body = {"outcome": outcome, "answer": answer, "sql": sql, "tables_used": list(tables_used),
            "metrics_used": list(metrics_used), "assumptions": list(assumptions), "missing": missing}
    return reply(text(json.dumps(body)), **extra)


class Scripted:
    """A scripted model for a run whose later turns depend on what the tools returned.

    Each turn is a response, an exception to raise, or a function of the request that returns the response, which is
    how a model copies the SQL that ``query_metric`` compiled into its final answer. ``requests`` keeps a copy of every
    request as it was when it was made. A run that asks for more turns than the script has fails the test.
    """

    def __init__(self, *turns: dict[str, Any] | BaseException | Callable[[dict[str, Any]], dict[str, Any]]) -> None:
        self.turns = list(turns)
        self.requests: list[dict[str, Any]] = []

    def create(self, request: dict[str, Any]) -> dict[str, Any]:
        self.requests.append(copy.deepcopy(request))
        number = len(self.requests)
        if number > len(self.turns):
            raise AssertionError(f"the run asked for turn {number}, and the script has {len(self.turns)}")
        turn = self.turns[number - 1]
        if isinstance(turn, BaseException):
            raise turn
        return turn(copy.deepcopy(request)) if callable(turn) else copy.deepcopy(turn)


def asked(request: dict[str, Any]) -> list[dict[str, Any]]:
    """The blocks of the first message of a request that come after the lake context: the question, then the note of a
    run without rows when there is one, then when each table was committed."""
    return [block for block in request["messages"][0]["content"] if not block["text"].startswith("<lake_context>")]


def tool_results(request: dict[str, Any], position: int = -1) -> list[dict[str, Any]]:
    """The ``tool_result`` blocks of the user message at ``position`` of a recorded request."""
    message = request["messages"][position]
    assert message["role"] == "user", message
    return [block for block in message["content"] if block["type"] == "tool_result"]


def content_of(block: dict[str, Any]) -> Any:
    """The JSON that a ``tool_result`` block carries."""
    return json.loads(block["content"])
