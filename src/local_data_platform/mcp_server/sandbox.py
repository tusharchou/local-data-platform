"""A locked-down DuckDB connection that serves Iceberg tables to untrusted SQL.

The sandbox is set up in this order, and every step was checked against DuckDB 1.5.6:

1. Connect in memory with ``autoinstall_known_extensions``, ``autoload_known_extensions``,
   ``allow_community_extensions`` and ``allow_persistent_secrets`` off, ``temp_directory``
   empty (no spill files, and DuckDB then adds no temp folder to the allowed paths) and
   Python replacement scans off (SQL cannot read the server's Python variables). On a DuckDB
   that has the ``parquet_can_have_nan`` setting (2.0.1 has it, 1.5.6 has not) it is set to
   true, so that ``isnan`` finds the NaN rows of files that pyarrow wrote, in the views and in
   an ``iceberg_scan`` that the SQL of an agent makes.
2. ``LOAD iceberg`` (``INSTALL`` first only when ``install_extensions=True``), then register
   each table as a view in a schema named after its namespace: natively as
   ``iceberg_scan('<metadata file>')`` when the table's files are all local and under its
   location, otherwise as a materialized Arrow table scanned by pyiceberg.
3. ``SET allowed_directories`` to the local table locations only (not the whole warehouse,
   so the SQLite catalog and non-allowlisted tables stay unreadable), then
   ``SET enable_external_access = false``. File functions (``read_csv``, ``read_parquet``,
   ``glob``, ``iceberg_scan``) now fail outside those folders; ``..`` and sibling-prefix
   paths are refused, and ``INSTALL``, ``LOAD``, ``ATTACH`` and secret creation fail.
4. ``SET lock_configuration = true``, so no ``SET`` or ``RESET`` can undo steps 1-3. The
   settings are read back, and the sandbox refuses to start if they did not take.

``allowed_directories`` grants writes as well as reads (``COPY ... TO`` a table folder
succeeds once external access is off), so the statement guard in
:mod:`~local_data_platform.mcp_server.guard` is what keeps ``COPY`` and ``EXPORT`` out.
"""

from __future__ import annotations

import json
import os
import threading
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

import pyarrow as pa

from local_data_platform.engine.duckdb import has_parquet_nan_setting
from local_data_platform.logger import get_logger

from .discovery import ExposedTable
from .errors import AccessDenied, QueryFailed, QueryTimeout, split_error
from .guard import check_sql, import_duckdb

logger = get_logger(__name__)

_CONNECT_CONFIG = {
    "autoinstall_known_extensions": False,
    "autoload_known_extensions": False,
    "allow_community_extensions": False,
    "allow_persistent_secrets": False,
    "temp_directory": "",
    "python_enable_replacements": False,
}

_BATCH_ROWS = 2048

PINNED_SCHEMA = "__ldp_pinned"
"""The schema of the views that hold a table at one snapshot, see :meth:`DuckDBSandbox.pin`."""


def quote_identifier(name: str) -> str:
    """Quote ``name`` as a DuckDB identifier."""
    return '"' + str(name).replace('"', '""') + '"'


def quote_literal(text: str) -> str:
    """Quote ``text`` as a DuckDB string literal."""
    return "'" + str(text).replace("'", "''") + "'"


_ASCII_LOWER = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")


def _fold(name: str) -> str:
    """The name as DuckDB compares it, which is in lower case for the letters of ASCII and as it is for the others."""
    return str(name).translate(_ASCII_LOWER)


def local_path(uri: str | None) -> str | None:
    """Return the local filesystem path of ``uri``, or ``None`` if it is not a local file.

    ``file:///a/b`` and ``file:/a/b`` give ``/a/b``; a plain absolute path is returned
    normalized; anything with another scheme (``s3://``) gives ``None``.
    """
    if not uri:
        return None
    if uri.startswith("file://"):
        path = uri[len("file://"):]
    elif uri.startswith("file:"):
        path = uri[len("file:"):]
    elif "://" in uri:
        return None
    else:
        path = uri
    return os.path.normpath(path) if os.path.isabs(path) else None


@dataclass
class QueryResult:
    """Rows a sandboxed query returned.

    Attributes:
        table: At most ``max_rows`` rows.
        truncated: Whether the query had more rows than ``max_rows``.
        duration_ms: Wall time for the query and fetch.
    """

    table: pa.Table
    truncated: bool
    duration_ms: float


@dataclass
class _Pin:
    identifier: str
    arrow_name: str | None = None


@dataclass
class _Registration:
    table: ExposedTable
    sql_name: str
    access: str = ""
    metadata_location: str | None = None
    location: str | None = None
    arrow_name: str | None = None
    aliases: list[str] = field(default_factory=list)
    checked_at: float = 0.0
    snapshot_id: int | None = None
    held: bool = False


class DuckDBSandbox:
    """Serve Iceberg tables as read-only DuckDB views behind DuckDB's own file sandbox.

    Args:
        tables: The allowlisted tables to register.
        native: ``None`` uses ``iceberg_scan`` when the DuckDB ``iceberg`` extension loads and
            falls back to Arrow otherwise; ``True`` requires the extension to load; ``False``
            always uses Arrow. A table whose files are not all local and under its location
            is served as Arrow in every mode.
        install_extensions: Run ``INSTALL iceberg`` before loading it (needs network the
            first time). Off by default, so the server never downloads anything.
        memory_limit: Optional DuckDB ``memory_limit``, such as ``"2GB"``.
        threads: Optional DuckDB thread count.
        timezone: The session time zone, an IANA name such as ``"Asia/Kolkata"``. DuckDB reads the day of a timestamp
            with a time zone, and compares a timestamp without one with a timestamp with one, in this zone, so a query
            gives the same answer whatever the time zone of the machine. By default it is the machine's.

    Raises:
        EngineNotFound: If ``duckdb`` is not installed.
        ValueError: If ``timezone`` is not a time zone that DuckDB knows.
        RuntimeError: If ``native=True`` and the extension cannot load, or the lockdown
            settings do not read back as set.
    """

    def __init__(self, tables: Sequence[ExposedTable], *, native: bool | None = None, install_extensions: bool = False,
                 memory_limit: str | None = None, threads: int | None = None, timezone: str | None = None):
        self._duckdb = import_duckdb()
        config = dict(_CONNECT_CONFIG)
        if memory_limit:
            config["memory_limit"] = str(memory_limit)
        if threads:
            config["threads"] = int(threads)
        self._con = self._duckdb.connect(":memory:", config=config)
        self._timezone = timezone
        if timezone:
            try:
                self._con.execute(f"SET TimeZone = {quote_literal(timezone)}")
            except self._duckdb.Error as error:
                self._con.close()
                raise ValueError(f"unknown time zone {timezone!r}: {_first_line(error)}") from error
        if has_parquet_nan_setting(self._con):
            self._con.execute("SET parquet_can_have_nan = true")
        self._lock = threading.RLock()
        self._active = False
        self._timed_out = False
        self._closed = False
        self._arrow_counter = 0
        self._pinned: dict[str, _Pin] = {}
        self._pin_counter = 0
        self._registrations: dict[str, _Registration] = {}
        self.native_available = False if native is False else self._load_iceberg(install_extensions, native)
        allowed: list[str] = []
        short_names: dict[str, int] = {}
        for table in tables:
            short_names[table.name] = short_names.get(table.name, 0) + 1
        for table in tables:
            registration = self._register(table)
            if registration is None:
                continue
            if registration.location and self.native_available:
                allowed.append(registration.location.rstrip("/") + "/")
            if short_names[table.name] == 1 and ".".join(table.namespace) != "main":
                alias = quote_identifier(table.name)
                self._con.execute(f"CREATE OR REPLACE VIEW main.{alias} AS SELECT * FROM {registration.sql_name}")
                registration.aliases.append(table.name)
        self.allowed_directories = sorted(set(allowed))
        self._lockdown()

    # ------------------------------------------------------------------ setup

    def _load_iceberg(self, install: bool, native: bool | None) -> bool:
        try:
            if install:
                self._con.execute("INSTALL iceberg")
            self._con.execute("LOAD iceberg")
        except self._duckdb.Error as error:
            if native:
                raise RuntimeError(f"native=True but the DuckDB iceberg extension did not load: {error}. "
                                   "Install it once with install_extensions=True (needs network).") from error
            logger.warning("DuckDB iceberg extension is not available (%s); serving tables as in-memory Arrow. "
                           "Load it once with --install-extensions for streaming scans.", str(error).splitlines()[0])
            return False
        return True

    def _register(self, table: ExposedTable) -> _Registration | None:
        schema = quote_identifier(".".join(table.namespace) or "main")
        sql_name = f"{schema}.{quote_identifier(table.name)}"
        registration = _Registration(table=table, sql_name=sql_name)
        try:
            self._con.execute(f"CREATE SCHEMA IF NOT EXISTS {schema}")
            iceberg_table = table.load()
            registration.location = local_path(iceberg_table.location())
            self._bind(registration, iceberg_table)
        except Exception as error:  # noqa: BLE001 - one bad table must not stop the server
            logger.warning("Could not register table %s: %s", table.identifier, error)
            return None
        self._registrations[table.identifier] = registration
        return registration

    def _bind(self, registration: _Registration, iceberg_table: Any) -> None:
        """Point ``registration``'s view at ``iceberg_table``'s current snapshot."""
        metadata_location = iceberg_table.metadata_location
        current = iceberg_table.current_snapshot()
        registration.snapshot_id = current.snapshot_id if current is not None else None
        if self.native_available and self._can_scan_natively(registration, iceberg_table):
            try:
                self._con.execute(f"CREATE OR REPLACE VIEW {registration.sql_name} AS "
                                  f"SELECT * FROM iceberg_scan({quote_literal(metadata_location)})")
                self._con.execute(f"SELECT * FROM {registration.sql_name} LIMIT 0").fetchall()
            except self._duckdb.Error as error:
                logger.warning("iceberg_scan failed for %s (%s); falling back to Arrow",
                               registration.table.identifier, str(error).splitlines()[0])
            else:
                self._drop_arrow(registration)
                registration.access = "native"
                registration.metadata_location = metadata_location
                return
        data = iceberg_table.scan().to_arrow()
        if registration.arrow_name is None:
            self._arrow_counter += 1
            registration.arrow_name = f"__ldp_arrow_{self._arrow_counter}"
        self._con.register(registration.arrow_name, data)
        self._con.execute(f"CREATE OR REPLACE VIEW {registration.sql_name} AS "
                          f"SELECT * FROM {quote_identifier(registration.arrow_name)}")
        registration.access = "arrow"
        registration.metadata_location = metadata_location

    def _drop_arrow(self, registration: _Registration) -> None:
        if registration.arrow_name is not None:
            self._con.unregister(registration.arrow_name)
            registration.arrow_name = None

    def _can_scan_natively(self, registration: _Registration, iceberg_table: Any) -> bool:
        """Whether every file the current snapshot reads is local and under the table location."""
        root = registration.location
        if root is None or local_path(iceberg_table.metadata_location) is None:
            return False
        prefix = root.rstrip("/") + "/"

        def inside(uri: str | None) -> bool:
            path = local_path(uri)
            return path is not None and path.startswith(prefix)

        if not inside(iceberg_table.metadata_location):
            return False
        snapshot = iceberg_table.current_snapshot()
        if snapshot is None:
            return True
        if not inside(snapshot.manifest_list):
            return False
        for task in iceberg_table.scan().plan_files():
            if not inside(task.file.file_path) or not all(inside(d.file_path) for d in task.delete_files):
                return False
        return True

    def _lockdown(self) -> None:
        directories = ", ".join(quote_literal(path) for path in self.allowed_directories)
        self._con.execute(f"SET allowed_directories = [{directories}]")
        self._con.execute("SET enable_external_access = false")
        self._con.execute("SET lock_configuration = true")
        settings = self.settings()
        expected = {"enable_external_access": "false", "lock_configuration": "true",
                    "autoinstall_known_extensions": "false", "autoload_known_extensions": "false",
                    "allow_persistent_secrets": "false", "allowed_configs": "[]", "allowed_paths": "[]"}
        if "parquet_can_have_nan" in settings:  # DuckDB 2.0.1 has the setting, and 1.5.6 has not
            expected["parquet_can_have_nan"] = "true"
        if self._timezone:
            settings["TimeZone"] = self._con.execute(
                "SELECT value FROM duckdb_settings() WHERE name = 'TimeZone'").fetchone()[0]
            expected["TimeZone"] = self._timezone
        wrong = {name: settings.get(name) for name, value in expected.items() if settings.get(name) != value}
        if wrong:
            self._con.close()
            raise RuntimeError(f"DuckDB sandbox settings did not take effect: {wrong}")
        logger.info("DuckDB sandbox locked: %d views, allowed_directories=%s", len(self._registrations),
                    self.allowed_directories)

    # ------------------------------------------------------------------ info

    def settings(self) -> dict[str, str]:
        """The sandbox-relevant DuckDB settings, read back from ``duckdb_settings()``."""
        names = ("enable_external_access", "lock_configuration", "allowed_directories", "allowed_paths",
                 "allowed_configs", "autoinstall_known_extensions", "autoload_known_extensions",
                 "allow_community_extensions", "allow_persistent_secrets", "temp_directory", "parquet_can_have_nan")
        with self._lock:
            rows = self._con.execute(
                "SELECT name, value FROM duckdb_settings() WHERE list_contains(?, name)", [list(names)]).fetchall()
        return {name: value for name, value in rows}

    def access(self, identifier: str) -> str | None:
        """How a table is served: ``"native"`` (``iceberg_scan``), ``"arrow"``, or ``None``."""
        registration = self._registrations.get(identifier)
        return registration.access if registration else None

    def sql_name(self, identifier: str) -> str | None:
        """The quoted name to use for a table in SQL, such as ``"demo"."rides"``."""
        registration = self._registrations.get(identifier)
        return registration.sql_name if registration else None

    def aliases(self, identifier: str) -> list[str]:
        """Unqualified view names that also point at the table (its bare name, when unique)."""
        registration = self._registrations.get(identifier)
        return list(registration.aliases) if registration else []

    def snapshot_of(self, identifier: str) -> int | None:
        """The snapshot that the view of a table reads now.

        It is the one :meth:`read_as_of` set, else the latest one when the view was last bound. ``None`` for a table
        that has no snapshot yet and for one that is not registered.
        """
        registration = self._registrations.get(identifier)
        return registration.snapshot_id if registration else None

    @property
    def identifiers(self) -> list[str]:
        """The identifiers of the registered tables."""
        return list(self._registrations)

    # ------------------------------------------------------------------ one snapshot

    def pin(self, identifier: str, snapshot_id: int) -> str:
        """The SQL name of a view of a table as one of its snapshots holds it, which a release names.

        The table's own view follows its latest snapshot. This view stays at ``snapshot_id`` whatever is committed
        later, so a reader that wants a release reads the same rows each time. It is made the way the table's view is,
        with ``iceberg_scan`` when the table is served natively and from Arrow otherwise, in a schema of its own. A
        table has one such view at a time, so pinning another snapshot of it drops the view of the one before, and a
        server that sees release after release does not keep them all in memory.

        Args:
            identifier: A registered table.
            snapshot_id: A snapshot of it.

        Returns:
            The quoted name to use in SQL, such as ``"__ldp_pinned"."gold.sales@42"``.

        Raises:
            KeyError: If the table is not registered.
            QueryFailed: If the table has no such snapshot.
        """
        with self._lock:
            self._check_open()
            registration = self._registrations[identifier]
            schema = quote_identifier(PINNED_SCHEMA)
            name = f"{schema}.{quote_identifier(f'{identifier}@{snapshot_id}')}"
            existing = self._pinned.get(name)
            if existing is not None:
                try:
                    self._con.execute(f"SELECT * FROM {name} LIMIT 0").fetchall()
                    return name
                except self._duckdb.Error:
                    pass  # the metadata file it was made from is gone, so it is made again
            iceberg_table = registration.table.load()
            if iceberg_table.snapshot_by_id(snapshot_id) is None:
                known = [snapshot.snapshot_id for snapshot in iceberg_table.snapshots()]
                raise QueryFailed(f"{identifier} has no snapshot {snapshot_id}; its snapshots are {known}")
            self._con.execute(f"CREATE SCHEMA IF NOT EXISTS {schema}")
            arrow_name = None
            if registration.access == "native":
                self._con.execute(
                    f"CREATE OR REPLACE VIEW {name} AS SELECT * FROM "
                    f"iceberg_scan({quote_literal(iceberg_table.metadata_location)}, snapshot_from_id => "
                    f"{int(snapshot_id)})")
                self._con.execute(f"SELECT * FROM {name} LIMIT 0").fetchall()
            else:
                self._pin_counter += 1
                arrow_name = existing.arrow_name if existing is not None and existing.arrow_name else (
                    f"__ldp_pinned_{self._pin_counter}")
                self._con.register(arrow_name, iceberg_table.scan(snapshot_id=snapshot_id).to_arrow())
                self._con.execute(f"CREATE OR REPLACE VIEW {name} AS SELECT * FROM {quote_identifier(arrow_name)}")
            self._pinned[name] = _Pin(identifier, arrow_name)
            for other in [item for item, pin in self._pinned.items() if pin.identifier == identifier and item != name]:
                self._con.execute(f"DROP VIEW IF EXISTS {other}")
                if self._pinned[other].arrow_name:
                    self._con.unregister(self._pinned[other].arrow_name)
                del self._pinned[other]
            return name

    def read_as_of(self, identifier: str, snapshot_id: int) -> None:
        """Make a table read one of its snapshots, under its own name.

        :meth:`pin` makes a view of its own, and the SQL has to name it. This points the view that SQL already names,
        such as ``gold.sales`` and the bare ``sales``, at the snapshot, so that a report reads the release that it was
        asked for without a word of it in its SQL. :meth:`refresh` leaves the table there, and a table can be held at
        one snapshot, because the next call to :meth:`pin` for the table drops the view that this one reads.

        Args:
            identifier: A registered table.
            snapshot_id: A snapshot of it.

        Raises:
            KeyError: If the table is not registered.
            QueryFailed: If the table has no such snapshot.
        """
        with self._lock:
            self._check_open()
            registration = self._registrations[identifier]
            pinned = self.pin(identifier, snapshot_id)
            self._con.execute(f"CREATE OR REPLACE VIEW {registration.sql_name} AS SELECT * FROM {pinned}")
            registration.snapshot_id = int(snapshot_id)
            registration.held = True

    def unhold(self, identifier: str) -> None:
        """Let a table that :meth:`read_as_of` holds follow its latest snapshot again. A table that is not held stays.

        Args:
            identifier: A registered table.

        Raises:
            KeyError: If the table is not registered.
        """
        with self._lock:
            self._check_open()
            registration = self._registrations[identifier]
            if registration.held:
                registration.held = False
                self._bind(registration, registration.table.load())

    def columns(self, sql_name: str) -> dict[str, str]:
        """The DuckDB type of each column of a table or a pinned view, by lower case name.

        Args:
            sql_name: What :meth:`sql_name` or :meth:`pin` returned.

        Raises:
            KeyError: If it is not the name of a registered table or a pinned view, so no text of an agent gets here.
        """
        with self._lock:
            self._check_open()
            known = {item.sql_name for item in self._registrations.values()} | set(self._pinned)
            if sql_name not in known:
                raise KeyError(sql_name)
            rows = self._con.execute(f"DESCRIBE SELECT * FROM {sql_name}").fetchall()
        return {str(row[0]).lower(): str(row[1]) for row in rows}

    def parameters(self, sql: str) -> tuple[str, ...]:
        """The names of the parameters that ``sql`` uses, sorted, after the statement guard has passed it.

        ``$window_start`` is ``window_start``. A positional ``?`` or ``$1`` is its number, as ``"1"``, so a caller that
        only takes named parameters can tell them apart.

        Raises:
            QueryRejected: If the SQL fails the statement guard.
        """
        with self._lock:
            self._check_open()
            return tuple(sorted(check_sql(sql, self._con).named_parameters))

    def tables_in(self, sql: str) -> list[str] | None:
        """The registered tables that ``sql`` reads, as identifiers in registration order.

        DuckDB serializes the query, and every base table in it, in a subquery or a CTE too, is looked up as the name
        of a table, as the bare name that points at one, or as the pinned view of one. DuckDB reads a name in any case,
        so ``GOLD.GOLD_ORDERS`` is ``gold.gold_orders``. The name of a CTE is not a table, unless it is also the name
        of one, and then the query counts as a read of the table, which is the safe way to be wrong for a caller that
        wants to know which tables might be stale. A call to a table function, such as ``iceberg_scan`` over the files
        of a table, names no table, so it is not found. :meth:`needs_tables` says whether the query reads any.

        Returns:
            The identifiers, or ``None`` when DuckDB cannot serialize the query, so a caller that has to be careful
            can take every table to be read.

        Raises:
            QueryRejected: If the SQL fails the statement guard.
        """
        with self._lock:
            self._check_open()
            check_sql(sql, self._con)
            try:
                tree = json.loads(self._con.execute("SELECT json_serialize_sql(?)", [sql]).fetchall()[0][0])
            except (self._duckdb.Error, ValueError, IndexError):
                return None
        if not isinstance(tree, dict) or tree.get("error"):
            return None
        named: set[tuple[str, str]] = set()

        def walk(node: Any) -> None:
            if isinstance(node, dict):
                if node.get("type") == "BASE_TABLE":
                    named.add((_fold(node.get("schema_name") or ""), _fold(node.get("table_name") or "")))
                for child in node.values():
                    walk(child)
            elif isinstance(node, list):
                for child in node:
                    walk(child)

        walk(tree)
        by_name = {_fold(identifier): identifier for identifier in self._registrations}
        by_alias = {_fold(alias): identifier for identifier, item in self._registrations.items()
                    for alias in item.aliases}
        found: set[str | None] = set()  # None is what the name of a thing that is no table of this sandbox gives
        for schema, name in named:
            if schema == PINNED_SCHEMA:  # in lower case, like the names that are folded
                identifier = by_name.get(name.rpartition("@")[0])  # "gold.sales@42" is the table gold.sales
            elif schema in ("", "main"):
                identifier = by_alias.get(name) or by_name.get(f"main.{name}")
            else:
                identifier = by_name.get(f"{schema}.{name}")
            found.add(identifier)
        return [identifier for identifier in self._registrations if identifier in found]

    def needs_tables(self, sql: str) -> bool:
        """Whether ``sql`` needs anything that this sandbox serves: a table, a pinned view, or a file of one.

        DuckDB plans the query in an empty database. That database has none of the views of this sandbox, cannot read a
        file and cannot load an extension, so a name that is the name of a table here has nothing to point at. A query
        that plans there is made of constants and of what DuckDB makes itself, such as ``range`` or a CTE of constants,
        and it reads nothing of the lake, whatever its CTEs are called. A query that does not plan there names a
        table, a pinned view or a file of the lake, whatever case the names are in. Only the planner runs, so no query
        is executed. It does not say which tables are read, which :meth:`tables_in` does.

        Raises:
            QueryRejected: If the SQL fails the statement guard.
        """
        with self._lock:
            self._check_open()
            check_sql(sql, self._con)
        # The access to files is shut with a SET and not with an option of the connect. Given both that option and
        # "temp_directory", DuckDB chooses the order that it applies them in, and a build that shuts the access first
        # refuses "temp_directory". The Linux builds of CI did, so every call of this method failed there.
        empty = self._duckdb.connect(":memory:", config={**_CONNECT_CONFIG, "threads": 1})
        try:
            empty.execute("SET enable_external_access = false")
            try:
                empty.execute(f"EXPLAIN {sql}")
            except self._duckdb.Error:
                return True
        finally:
            empty.close()
        return False

    # ------------------------------------------------------------------ run

    def refresh(self, *, timeout_s: float | None = None) -> list[str]:
        """Re-point every view whose table has a new metadata file (new commits since the last call).

        Tables are checked least recently checked first. With ``timeout_s``, no further table is
        loaded once that many seconds have passed; a load already under way is not interrupted.

        Returns:
            The identifiers of the tables left unchecked or whose refresh failed. Their views keep
            serving the last snapshot.
        """
        deadline = None if timeout_s is None else time.monotonic() + timeout_s
        stale: list[str] = []
        with self._lock:
            self._check_open()
            pending = sorted(self._registrations.values(), key=lambda item: item.checked_at)
            for index, registration in enumerate(pending):
                if registration.held:  # read_as_of put it at a snapshot, and a newer commit is not what it should read
                    continue
                if deadline is not None and time.monotonic() >= deadline:
                    return stale + [item.table.identifier for item in pending[index:]]
                registration.checked_at = time.monotonic()
                try:
                    iceberg_table = registration.table.load()
                    if iceberg_table.metadata_location != registration.metadata_location:
                        self._bind(registration, iceberg_table)
                        logger.debug("Refreshed %s (%s)", registration.table.identifier, registration.access)
                except Exception as error:  # noqa: BLE001 - keep serving the last good snapshot
                    logger.warning("Could not refresh %s: %s", registration.table.identifier, error)
                    stale.append(registration.table.identifier)
        return stale

    def query(self, sql: str, *, max_rows: int, timeout_s: float,
              params: Sequence[Any] | Mapping[str, Any] | None = None) -> QueryResult:
        """Guard, run and fetch one query.

        Args:
            sql: The agent's SQL; it must pass :func:`~local_data_platform.mcp_server.guard.check_sql`.
            max_rows: Return at most this many rows.
            timeout_s: Interrupt the query after this many seconds.
            params: Values for the placeholders of ``sql``. A sequence fills ``$1``, ``$2`` and ``?``. A mapping fills
                named ones such as ``$window_start``, and has to hold a value for each name that ``sql`` uses and for
                no other, which :meth:`parameters` lists. A value that is bound is data, and never becomes part of the
                SQL.

        Returns:
            A :class:`QueryResult`.

        Raises:
            QueryRejected: If the SQL fails the statement guard.
            AccessDenied: If DuckDB's sandbox refuses a file or extension access.
            QueryTimeout: If the query is interrupted by the timeout.
            QueryFailed: For any other DuckDB error.
        """
        with self._lock:
            self._check_open()
            statement = check_sql(sql, self._con)
            return self._run(statement, max_rows=max_rows, timeout_s=timeout_s, params=params)

    def sample(self, identifier: str, n: int, *, timeout_s: float) -> QueryResult:
        """Return the first ``n`` rows of a registered table in scan order."""
        with self._lock:
            self._check_open()
            registration = self._registrations[identifier]
            return self._run(f"SELECT * FROM {registration.sql_name} LIMIT {int(n)}", max_rows=int(n),
                             timeout_s=timeout_s)

    def _run(self, statement: Any, *, max_rows: int, timeout_s: float,
             params: Sequence[Any] | Mapping[str, Any] | None = None) -> QueryResult:
        duckdb = self._duckdb
        timer = threading.Timer(timeout_s, self._interrupt)
        timer.daemon = True
        started = time.perf_counter()
        self._timed_out = False
        self._active = True
        timer.start()
        reader = None
        try:
            if params:
                self._con.execute(statement, dict(params) if isinstance(params, Mapping) else list(params))
            else:
                self._con.execute(statement)
            batch_rows = max(1, min(max_rows + 1, _BATCH_ROWS))
            to_reader = getattr(self._con, "to_arrow_reader", None) or self._con.fetch_record_batch
            reader = to_reader(batch_rows)
            batches, rows = [], 0
            while rows <= max_rows:
                try:
                    batch = reader.read_next_batch()
                except StopIteration:
                    break
                batches.append(batch)
                rows += batch.num_rows
            table = pa.Table.from_batches(batches, schema=reader.schema).slice(0, max_rows)
        except duckdb.InterruptException as error:
            if self._timed_out:
                raise QueryTimeout(f"the query ran longer than the {timeout_s:g}s timeout and was stopped") from None
            raise QueryFailed(_first_line(error)) from None
        except duckdb.PermissionException as error:
            raise AccessDenied(f"blocked by the sandbox: {_first_line(error)}") from None
        except duckdb.Error as error:
            message, hint, context = split_error(error)
            raise QueryFailed(message, hint=hint, context=context) from None
        finally:
            self._active = False
            timer.cancel()
            close = getattr(reader, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:  # noqa: BLE001 - closing a partly read stream is best effort
                    pass
        return QueryResult(table=table, truncated=rows > max_rows,
                           duration_ms=round((time.perf_counter() - started) * 1000, 3))

    def _interrupt(self) -> None:
        if self._active:
            self._timed_out = True
            self._con.interrupt()

    def close(self) -> None:
        """Close the DuckDB connection. Safe to call more than once."""
        with self._lock:
            if not self._closed:
                self._closed = True
                self._con.close()

    def _check_open(self) -> None:
        if self._closed:
            raise RuntimeError("DuckDBSandbox is closed")

    def __enter__(self) -> DuckDBSandbox:
        return self

    def __exit__(self, *exc_info: Any) -> None:
        self.close()

    def __repr__(self) -> str:
        return f"DuckDBSandbox(tables={self.identifiers!r}, native={self.native_available})"


def _first_line(error: BaseException) -> str:
    text = str(error).strip()
    return text.splitlines()[0] if text else type(error).__name__


__all__ = ["DuckDBSandbox", "PINNED_SCHEMA", "QueryResult", "local_path", "quote_identifier", "quote_literal"]
