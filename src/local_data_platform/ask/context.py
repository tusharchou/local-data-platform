"""What the model is told about the lake before it asks for anything: the context pack.

:func:`table_context` gives one table as a block of JSON that says what the table is, in the words that the table
carries. The description is the table property ``comment``, and the owner, the layer, the grain and the primary key are
``ldp.owner``, ``ldp.layer``, ``ldp.grain`` and ``ldp.primary-key``, and each column has the ``doc`` of its Iceberg
field. Those are the keys that ``ldp run`` and ``ldp gold sync`` write (see :mod:`local_data_platform.contracts`),
and no other property of the table is read. The metrics of the table come from the metrics files through
:mod:`local_data_platform.metrics`.

A table that carries no contract at all is described by its config instead: the ``what`` is its description and the
``who`` its owner, and the ``where``, ``when`` and ``how`` are kept as they are, with every path of this machine taken
out of them as it is taken out of what a tool returns. Its layer is the one its config declares, else its namespace when
that is ``bronze``, ``silver`` or ``gold``, else the prefix of its name. The checks of its config are listed too, and so
are the values that an ``accepted_values`` check allows.

Three parts of the block are not written by any contract. The **join keys** are inferred: a table can be joined to
another when it has every column of the primary key of the other, with the same name and the same type, and its own key
is not that key. The **accepted values** are the ones that the ``accepted_values`` checks of the config of the table
declare, and a run with ``--no-rows`` leaves them out, because a list of the values that a column may hold is a list of
cell values. The **quality verdict** is the latest one that ``_ldp`` holds, as ``describe_table`` reports it, but only
the names of the checks that failed and how many rows each failed on. The text and the metrics of a check are left out.
The ledger drops the values that a failed check sampled, but it keeps numbers that were computed from the rows, such as
the smallest and the largest value of a numeric column, and a run with ``--no-rows`` must not send those.

:func:`build_pack` puts the blocks of the tables that a lake serves into one text, the gold tables first. It does not
depend on the question, and it holds nothing that changes without a commit, so no timestamp, no age and no run id.
Two packs that are built with no commit between them are the same bytes, which is what lets the API serve the start of
the next request from its prompt cache. What does change, when each table was last committed and which release was read,
is in :func:`freshness_note`, which goes after the pack and outside the cache. The pack is cut at a number of tokens,
counted by an estimate that needs no tokenizer, by dropping the tables at the bottom of the ranking.

This module imports pyiceberg, pyarrow and DuckDB only when something needs them.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from local_data_platform.contracts import Docs, layer_rank, read_contract, resolve_layer
from local_data_platform.logger import get_logger

from .paths import plain, scrub

if TYPE_CHECKING:
    from local_data_platform.config import Config
    from local_data_platform.mcp_server.discovery import ExposedTable
    from local_data_platform.metrics.load import Definitions

logger = get_logger(__name__)

CONTEXT_FORMAT = "ldp-context/1"
"""The version of the shape of the context pack. A change to the keys of a block changes it."""
DEFAULT_CONTEXT_TOKENS = 20_000
"""How many estimated tokens the pack may have, unless it is asked for another number."""
BYTES_PER_TOKEN = 3
"""How many bytes of UTF-8 count as one token. JSON, with its quotes and short words, takes about three, and ordinary
English more, so the estimate is a little high and keeps the pack under its limit. It is not the API's count, and no
tokenizer was used to set it."""
MAX_ACCEPTED_VALUES = 25
"""A column that has more accepted values than this gives how many it has, and none of them."""
PACK_TAG = "lake_context"
FRESHNESS_TAG = "data_freshness"


def estimate_tokens(text: str) -> int:
    """How many tokens a text is, at most about: its bytes in UTF-8 over :data:`BYTES_PER_TOKEN`, rounded up."""
    return -(-len(text.encode("utf-8")) // BYTES_PER_TOKEN)


def dump(data: Any) -> str:
    """JSON as the pack writes it: sorted keys, no space, the characters as they are, and what JSON cannot hold as its
    text."""
    return json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)


# ---------------------------------------------------------------------- reading a table


@dataclass(frozen=True)
class _Reading:
    """What one read of a table gives, which is all that its block and the join keys of the others need."""

    table: ExposedTable
    iceberg: Any = field(default=None, repr=False)
    docs: Docs | None = None
    layer: str | None = None
    columns: tuple[tuple[str, str], ...] = ()
    config: Config | None = field(default=None, repr=False)
    error: str | None = None

    @property
    def identifier(self) -> str:
        return self.table.identifier

    @property
    def primary_key(self) -> tuple[str, ...]:
        return tuple(self.docs.primary_key) if self.docs is not None else ()


def _config_of(table: ExposedTable) -> Config | None:
    """The config that writes the table, or ``None`` when no config does or it cannot be read."""
    if not table.config:
        return None
    from local_data_platform.config import Config
    from local_data_platform.exceptions import ConfigError

    try:
        return Config.from_json(table.config)
    except (ConfigError, OSError, ValueError) as error:  # a config that cannot be read leaves the table to its name
        logger.debug("Could not read the config of %s: %s", table.identifier, error)
        return None


def _read(table: ExposedTable) -> _Reading:
    """Read what a table says about itself. A table that cannot be loaded has the reason it cannot, and its layer."""
    namespace = ".".join(table.namespace)
    config = _config_of(table)
    try:
        iceberg = table.load()
        docs = read_contract(iceberg)
        columns = tuple((item.name, str(item.field_type)) for item in iceberg.schema().fields)
        layer = resolve_layer(table.layer, iceberg.properties, namespace, table.name)
    except Exception as error:  # noqa: BLE001 - a table that cannot be read is still in the pack, with the reason
        return _Reading(table, layer=resolve_layer(table.layer, None, namespace, table.name), config=config,
                        error=scrub(str(error)))
    return _Reading(table, iceberg, docs, layer, columns, config)


def _declared_checks(reading: _Reading) -> list[Any]:
    """The quality checks that the config of the table declares, in its order, or none when they cannot be read."""
    if reading.config is None:
        return []
    from local_data_platform.exceptions import ConfigError
    from local_data_platform.quality.runner import checks_from_config

    try:
        return checks_from_config(reading.config.quality["checks"])
    except ConfigError as error:  # a config whose checks are wrong has no checks to tell about
        logger.debug("Could not read the checks of %s: %s", reading.identifier, error)
        return []


def _accepted_values(checks: Sequence[Any]) -> dict[str, dict[str, Any]]:
    """For each column that an ``accepted_values`` check covers, how many values it accepts, and which when few.

    When two checks cover one column, the first one gives its values. A row has to pass both, so the rows of the table
    can only hold values that the first one accepts too.
    """
    from local_data_platform.quality.checks import AcceptedValues

    found: dict[str, dict[str, Any]] = {}
    for check in checks:
        if isinstance(check, AcceptedValues) and check.column not in found:
            values = list(check.values)
            found[check.column] = ({"count": len(values), "values": values} if len(values) <= MAX_ACCEPTED_VALUES
                                   else {"count": len(values)})
    return found


def _metrics_of(identifier: str, definitions: Definitions | None) -> list[dict[str, Any]]:
    """The metrics whose semantic model is over this table, as ``list_metrics`` describes them, by name."""
    if definitions is None:
        return []
    from local_data_platform.exceptions import ConfigError
    from local_data_platform.metrics.load import resolve_table

    found = []
    for model in definitions.models:
        try:
            if resolve_table(model.table, [identifier]) != identifier:
                continue
        except ConfigError:
            continue
        for metric in definitions.metrics_of(model):
            described = definitions.describe(metric)
            found.append({key: described[key] for key in described if key not in ("file", "table", "semantic_model")})
    return sorted(found, key=lambda item: item["name"])


def _join_keys(reading: _Reading, readings: Mapping[str, _Reading]) -> list[dict[str, Any]]:
    """The tables that this one can be joined to, which is each table whose whole primary key this one has.

    The key has to be there with the same names and the same types, and the key of this table must not be the same one,
    so that two tables that are both keyed by ``id`` are not said to join, and a table is not said to join itself.
    Nothing declares these. They are read off the primary keys. They are sorted by table, so that the same table gives
    the same block whatever the order of the tables that it is given to look among.
    """
    mine = dict(reading.columns)
    found = []
    for identifier, other in readings.items():
        key = other.primary_key
        if not key:  # no contract, or a table that could not be read, which has none either
            continue
        theirs = dict(other.columns)
        has_the_key = all(name in mine and mine[name] == theirs.get(name) for name in key)
        if has_the_key and set(reading.primary_key) != set(key):
            found.append({"to": identifier, "on": list(key)})
    return sorted(found, key=lambda item: item["to"])


def _verdict(reading: _Reading) -> dict[str, Any] | None:
    """The latest quality verdict of the table: whether it passed, and which checks failed and on how many rows.

    The text of a check is not in it, nor are its metrics, because they carry numbers that were computed from the rows.
    """
    if reading.iceberg is None:
        return None
    from local_data_platform.gold.status import int_or_none, ldp_status

    latest = ldp_status(reading.table.catalog.catalog, reading.iceberg, reading.identifier).get("quality")
    if not isinstance(latest, Mapping):
        return None
    if "checks" not in latest:  # the verdict that the snapshot itself carries
        return {"status": str(latest["status"]) if latest.get("status") is not None else None}
    failed = [{"check": str(item["check"]), "column": item.get("column"),
               "failing_rows": int_or_none(item.get("failing_rows"))}
              for item in latest["checks"] if item.get("passed") is False]
    return {"passed": None if latest.get("passed") is None else bool(latest["passed"]),
            "checks_run": int_or_none(latest.get("checks_run")),
            "checks_failed": int_or_none(latest.get("checks_failed")),
            "failed": sorted(failed, key=lambda item: (item["check"], str(item["column"])))}


# ---------------------------------------------------------------------- one block


def _block(reading: _Reading, readings: Mapping[str, _Reading], definitions: Definitions | None, values: bool,
           sql_name: str | None) -> dict[str, Any]:
    block: dict[str, Any] = {"table": reading.identifier, "layer": reading.layer}
    if sql_name:
        block["sql_name"] = sql_name
    if reading.error:
        block["error"] = reading.error
        return block
    docs, config = reading.docs, reading.config
    if docs is not None:
        block.update(described_by="contract", description=docs.description, owner=docs.owner, grain=docs.grain,
                     primary_key=list(docs.primary_key))
        documented = docs.columns
    else:
        block.update(described_by="config" if config is not None else "name", description=None, owner=None, grain=None,
                     primary_key=[])
        documented = {}
        if config is not None:
            block["description"], block["owner"] = plain(config.what), plain(config.who)
            kept = {name: plain(getattr(config, name)) for name in ("where", "when", "how")}
            block["config"] = {name: text for name, text in kept.items() if text}
    block["columns"] = [{"name": name, "type": kind, **({"doc": documented[name]} if name in documented else {})}
                        for name, kind in reading.columns]
    checks = _declared_checks(reading)
    block["metrics"] = _metrics_of(reading.identifier, definitions)
    block["join_keys"] = _join_keys(reading, readings)
    block["accepted_values"] = _accepted_values(checks) if values else {}
    block["quality"] = {"checks": [check.name for check in checks], "latest": _verdict(reading)}
    return block


def table_context(table: ExposedTable, *, metrics: Definitions | None = None, peers: Iterable[ExposedTable] = (),
                  values: bool = True, sql_name: str | None = None) -> dict[str, Any]:
    """The context block of one table: a stable, JSON-ready description of what it is.

    The keys are ``table``, ``layer``, ``described_by`` (``contract`` when the table carries one, else ``config`` or
    ``name``), ``description``, ``owner``, ``grain``, ``primary_key``, ``columns`` (each with its ``name``, its ``type``
    and its ``doc``), ``metrics``, ``join_keys``, ``accepted_values`` and ``quality``, and ``config`` for a table that
    has no contract, ``sql_name`` when one is given, or ``error`` when the table cannot be read. Nothing in it changes
    unless the table, its config, its metrics or its quality verdict does, so the same table gives the same bytes.

    Args:
        table: A table that discovery found.
        metrics: The definitions of the metrics files, as :func:`local_data_platform.metrics.load.load_all` gives them.
        peers: The other tables of the lake, which the join keys are looked for among. Without them there are none.
        values: Leave out the accepted values with ``False``, which a run that sends no cell value to the model does.
        sql_name: The name to use for the table in SQL, which the sandbox decides.

    Returns:
        The block. It reads table metadata, the config of the table and ``_ldp``, and no row of the table.
    """
    reading = _read(table)
    readings = {reading.identifier: reading}
    readings.update({peer.identifier: _read(peer) for peer in peers if peer.identifier != reading.identifier})
    return _block(reading, readings, metrics, values, sql_name)


# ---------------------------------------------------------------------- the pack


@dataclass(frozen=True)
class ContextPack:
    """The context of a lake as one text, and what went into it.

    Attributes:
        text: The text. It is the same bytes whenever the lake, the configs and the metrics are the same.
        tables: The tables that are in it, best ranked first.
        omitted: The tables that did not fit, best ranked first, which the model has to find with its tools.
        tokens: The estimate of the tokens of ``text``, see :func:`estimate_tokens`.
        max_tokens: The limit that it was cut to.
        digest: The start of the SHA-256 of ``text``, to tell two packs apart.
    """

    text: str
    tables: tuple[str, ...]
    omitted: tuple[str, ...]
    tokens: int
    max_tokens: int
    digest: str

    def block(self) -> dict[str, Any]:
        """The pack as a block of a message, with the cache breakpoint on it: what comes before it is cached with it."""
        return {"type": "text", "text": self.text, "cache_control": {"type": "ephemeral"}}

    def as_dict(self) -> dict[str, Any]:
        """What a transcript keeps of the pack, and not the text."""
        return {"format": CONTEXT_FORMAT, "tables": list(self.tables), "omitted": list(self.omitted),
                "estimated_tokens": self.tokens, "max_tokens": self.max_tokens, "digest": self.digest}


def _render(lines: Sequence[str], omitted: int, layers: Sequence[str] | None) -> str:
    header = {"format": CONTEXT_FORMAT, "omitted": omitted, "tables": len(lines)}
    if layers:
        header["layers"] = list(layers)
    return "\n".join([f"<{PACK_TAG}>", dump(header), *lines, f"</{PACK_TAG}>"])


def _rank(readings: Iterable[_Reading]) -> list[_Reading]:
    """The tables in the order of the pack: the gold ones first, then silver, bronze and no layer, and by name."""
    return sorted(readings, key=lambda reading: (layer_rank(reading.layer), reading.identifier))


def build_pack(tables: Sequence[ExposedTable], *, metrics: Definitions | None = None,
               sql_names: Mapping[str, str | None] | None = None, max_tokens: int = DEFAULT_CONTEXT_TOKENS,
               values: bool = True, layers: Sequence[str] | None = None) -> ContextPack:
    """The context pack of some tables.

    The tables are ranked by layer, gold first, and then by name, which does not depend on a question, so that the pack
    can be cached. Their blocks are added in that order until the next one would take the text over ``max_tokens``, and
    then it and every table below it is left out. A table is in whole or not at all, and the header, which says how many
    tables it holds and how many were left out, is always there. Every table is read once, to rank it and to find the
    join keys, but a block is built only for the tables down to the first one that does not fit, and that block is
    where the quality verdict of a table is read.

    Args:
        tables: The tables to describe, such as the ones that a server serves.
        metrics: The definitions of the metrics files.
        sql_names: The name to use in SQL for each table, by identifier.
        max_tokens: The most estimated tokens that the text may have, which can be 0 to leave every table out.
        values: Leave out the accepted values with ``False``.
        layers: The layers that the tables were limited to, which the header says so that the model knows what it cannot
            see.

    Returns:
        The pack.

    Raises:
        ValueError: If ``max_tokens`` is not a whole number of at least 0.
    """
    if isinstance(max_tokens, bool) or not isinstance(max_tokens, int) or max_tokens < 0:
        raise ValueError(f"max_tokens must be a whole number of at least 0, got {max_tokens!r}")
    readings = {reading.identifier: reading for reading in _rank(_read(table) for table in tables)}
    names = sql_names or {}
    lines: list[str] = []
    for position, reading in enumerate(readings.values(), start=1):
        line = dump(_block(reading, readings, metrics, values, names.get(reading.identifier)))
        if estimate_tokens(_render([*lines, line], len(readings) - position, layers)) > max_tokens:
            break
        lines.append(line)
    text = _render(lines, len(readings) - len(lines), layers)
    identifiers = list(readings)
    return ContextPack(text=text, tables=tuple(identifiers[:len(lines)]), omitted=tuple(identifiers[len(lines):]),
                       tokens=estimate_tokens(text), max_tokens=max_tokens,
                       digest=hashlib.sha256(text.encode("utf-8")).hexdigest()[:16])


# ---------------------------------------------------------------------- what changes


def _iso(timestamp_ms: int) -> str:
    return dt.datetime.fromtimestamp(timestamp_ms / 1000, tz=dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def freshness_of(table: ExposedTable, snapshot_id: int | None, release: str | None) -> dict[str, Any]:
    """When the snapshot that a run reads was committed, and the release that holds it.

    Args:
        table: The table.
        snapshot_id: The snapshot that is read, or ``None`` for the latest one.
        release: The release that names it, or ``None`` when the table is read as it is.

    Returns:
        ``table``, ``committed_at`` (UTC, to the second, or ``None`` when the table has no snapshot or cannot be read)
        and ``release``.
    """
    committed = None
    try:
        iceberg = table.load()
        snapshot = iceberg.snapshot_by_id(snapshot_id) if snapshot_id is not None else iceberg.current_snapshot()
        committed = _iso(snapshot.timestamp_ms) if snapshot is not None else None
    except Exception as error:  # noqa: BLE001 - a table that cannot be read has no time to tell
        logger.debug("Could not read the snapshot of %s: %s", table.identifier, error)
    return {"table": table.identifier, "committed_at": committed, "release": release}


def freshness_note(rows: Sequence[Mapping[str, Any]]) -> str | None:
    """The text that says how fresh the tables are, to go after the pack, or ``None`` when there are no tables.

    It is made of what changes between two runs, so it must not be in front of the cache breakpoint. It carries no age,
    because an age would tell the model what day it is, and it is told to take the latest day of the data as today.
    """
    if not rows:
        return None
    return "\n".join([f"<{FRESHNESS_TAG}>", *(dump(dict(row)) for row in rows), f"</{FRESHNESS_TAG}>"])


__all__ = ["BYTES_PER_TOKEN", "CONTEXT_FORMAT", "DEFAULT_CONTEXT_TOKENS", "FRESHNESS_TAG", "MAX_ACCEPTED_VALUES",
           "PACK_TAG", "ContextPack", "build_pack", "dump", "estimate_tokens", "freshness_note", "freshness_of",
           "table_context"]
