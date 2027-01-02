# Copyright (c) 2026 Kenneth Stott
# Canary: b59c5b02-ffb5-4bd4-a968-4c667bb21a3e
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""MssqlWarehouseRuntime — Microsoft Fabric Warehouse / Azure Synapse as a federation engine.

Both are T-SQL MPP warehouses reached over TDS/ODBC with Azure AD auth (no SQL password). A
partial-federator warehouse: object/lake sources on OneLake/ADLS ATTACH as zero-copy views over
``OPENROWSET`` (Fabric/Synapse's native external-data read); every other readable source LANDs into a
per-source schema. Governed SQL runs in the T-SQL dialect. Reads build Arrow from the ODBC cursor
(pyodbc has no native Arrow), surfaced through Arrow Flight.

Auth is an Azure AD access token (``azure-identity`` ``DefaultAzureCredential`` — picks up ``az login``
/ a managed identity / a service principal), passed to the driver via ``SQL_COPT_SS_ACCESS_TOKEN``. The
ODBC driver is the Microsoft ``ODBC Driver 18 for SQL Server`` (name, or a full dylib path via
``$PROVISA_MSSQL_ODBC_DRIVER`` on nonstandard installs). pyodbc/azure-identity are imported lazily so
this module loads where they are absent.

Connections: an ODBC connection serves one statement at a time (it is not shared between threads,
and a second statement on it while the first has rows unread is refused: "Connection is busy with
results for another command"). Each statement, attach and cache session therefore runs on a
connection of its own, borrowed from a pool and in autocommit, so each sees what the others wrote.
The one connection the runtime holds is for the store's landings, which are transactions and are
serialized on it (``LandGuard``).

Physical naming: T-SQL is ``database.schema.table`` (a fixed warehouse database + per-source schema),
so the governed pipeline pins each source's catalog to the database (state.source_catalogs).
"""

from __future__ import annotations

import contextlib
import logging
import os
import struct
from collections.abc import Iterator
from typing import Any

import sqlglot.expressions as exp

from provisa.core import request_deadline
from provisa.federation.duckdb_quoting import ado_dsn, ado_value
from provisa.federation.sql_nodes import decimal_type, drop_view, placeholders
from provisa.federation.sql_nodes import schema as schema_node
from provisa.federation.sql_nodes import table as table_node
from provisa.federation.land_guard import LandGuard
from provisa.core.ir_types import to_ir
from provisa.core.source_pool_size import SOURCE_POOL_MAX
from provisa.core.sync_pool import BlockingPool
from provisa.executor.result import QueryResult, ResultStream
from provisa.federation.replica_decimals import Size, declared_size, resized, sizes_checked
from provisa.security.redaction import note_live_credential
from provisa.federation.runtime_support import (
    close_cursor,
    open_cursor,
    release_shielded,
    run_async_materialized,
    stream_rows_from_arrow,
)

_log = logging.getLogger(__name__)

_SQL_COPT_SS_ACCESS_TOKEN = 1256

#: How long a statement waits for one of the pool's connections when all are checked out (the
#: direct drivers' wait, ``executor.drivers.pooled``).
_POOL_WAIT_S = 10.0


def driver_error() -> type[Exception]:
    """The warehouse driver's base error — for the backend's "this table is not queryable" attach
    contract (native_backend._attach_errors) without the backend importing the driver itself."""
    import pyodbc

    return pyodbc.Error


_AAD_SCOPE = "https://database.windows.net/.default"
_ARROW_CHUNK_ROWS = 10_000  # rows per lazy fetchmany chunk for the Arrow stream (REQ-1216)

# Canonical IR name → T-SQL / Fabric-Warehouse type (Fabric supports a subset: VARCHAR, no TEXT).
_IR_TO_TSQL: dict[str, str] = {
    "smallint": "SMALLINT",
    "integer": "INT",
    "bigint": "BIGINT",
    "text": "VARCHAR(8000)",
    "boolean": "BIT",
    "float": "REAL",
    "double": "FLOAT",
    "numeric": "DECIMAL(38,9)",
    "date": "DATE",
    # REQ-1633: Fabric Warehouse rejects bare DATETIME2/TIME with "An integer precision value
    # between 0 and 6 must be specified" — unlike plain SQL Server (which defaults to 7
    # fractional-second digits when no precision is given), Fabric requires it explicit and caps
    # it at 6. Verified live (REQ-1730 engine-swap harness, 2026-09-21).
    "timestamp": "DATETIME2(6)",
    # REQ-2050: an instant, held in UTC -- Fabric's Warehouse has no datetimeoffset type.
    "timestamptz": "DATETIME2(6)",
    "time": "TIME(6)",
    "uuid": "VARCHAR(64)",
    "bytea": "VARBINARY(8000)",
    "json": "VARCHAR(8000)",
}


def _tsql_type(ir_type: str) -> str:
    """The warehouse's column type for a landing type; a decimal keeps its declared size
    (REQ-826)."""
    size = declared_size(ir_type, "fabric")
    if size is not None:
        return _tsql(decimal_type(*size))
    t = _IR_TO_TSQL.get(to_ir(ir_type))
    if t is None:
        raise ValueError(f"no T-SQL type mapping for IR type {ir_type!r}")
    return t


def _coerce(value: Any, ir_type: str, column: str) -> Any:
    """A landed value, ODBC-bindable for its column's T-SQL type (REQ-1633/REQ-1730): a source's own
    adapter hands back its native string forms (Elasticsearch's own ``date`` fields are ISO-8601 with
    a trailing ``Z``, e.g. ``"2025-03-01T09:15:00Z"``), which pyodbc cannot implicitly cast to
    DATETIME2/DATE/TIME — verified live, ``Invalid character value for cast specification``. Parsed
    into a native ``datetime``/``date``/``time`` here so pyodbc binds a proper SQL_TIMESTAMP/
    SQL_DATE/SQL_TIME parameter instead of a raw string, the same class of coercion Snowflake's own
    ``_bind_value`` does for its driver."""
    if value is None:
        return None
    canonical = to_ir(ir_type)
    if canonical in ("timestamp", "timestamptz", "date", "time") and isinstance(value, str):
        from provisa.federation.materialize_exec import parsed_iso

        parsed = parsed_iso(value, column, canonical)
        if canonical == "date":
            return parsed.date()
        if canonical == "time":
            return parsed.timetz() if parsed.tzinfo else parsed.time()
        return parsed
    return value


def _connection_lost(exc: BaseException) -> bool:
    """Whether ``exc`` ended the connection it was raised on: SQLSTATE 08xxx and the timeouts, as
    pyodbc classes them."""
    import pyodbc

    return isinstance(exc, (pyodbc.OperationalError, pyodbc.InterfaceError))


class _PooledRead:
    """One statement's cursor on a connection borrowed from ``pool``. The connection goes back once
    the result is read to its end; one left before that is closed, since rows of it may still be
    on the wire. Dropping the read gives it up too: a stream never
    begun runs no ``finally`` of its own."""

    def __init__(self, pool: BlockingPool[Any]) -> None:
        self._pool = pool
        self._conn: Any = None
        shield = request_deadline.shielded()
        with shield.lock:
            shield.settle()
            conn = pool.getconn()
            try:
                self.cursor: Any = conn.cursor()
            except BaseException:
                pool.discard(conn)
                raise
            self._conn = conn

    def release(self, *, completed: bool) -> None:
        release_shielded(lambda: self._give_back(completed))

    def _give_back(self, completed: bool) -> None:
        conn, self._conn = self._conn, None
        if conn is None:
            return
        try:
            self.cursor.close()
        except Exception as exc:  # allow-ble: the connection is closed whatever its cursor answered; the cause is logged
            _log.warning("ending a warehouse statement failed; its connection is closed: %s", exc)
            completed = False
        if completed:
            self._pool.putconn(conn)
        else:
            self._pool.discard(conn)

    def __del__(self) -> None:
        if self._conn is not None:
            self.release(completed=False)


class MssqlWarehouseRuntime:  # Fabric / Synapse
    def __init__(self, *, server: str, database: str, engine_name: str = "fabric") -> None:
        if not server or not database:
            raise ValueError("Fabric/Synapse engine requires a SQL server host and database")
        self._server = server
        self._database = database
        self._engine_name = engine_name  # 'fabric' | 'synapse' — selects the connector set
        self._engine: Any = None
        self._conn = self._connect()
        self._pool: BlockingPool[Any] = BlockingPool(
            self._open_autocommit,
            lambda conn: conn.close(),
            minsize=0,
            maxsize=SOURCE_POOL_MAX,
            wait_s=_POOL_WAIT_S,
            name=f"{engine_name} engine:{server}/{database}",
        )
        # One store connection, so one write on it at a time (two lands interleaving on it was a
        # confirmed regression). A lock serializes it, and each write runs on the thread that asked
        # for it — a read-triggered land stays on its request's thread (REQ-1882), where a
        # one-worker pool took it off.
        self._land_guard = LandGuard("Fabric/Synapse store connection")

    def _connect(self) -> Any:
        if self._engine_name == "fabric":
            from provisa.federation import fabric_capacity

            # REQ-1775: a Paused/Suspended capacity refuses the login outright; resume it first
            # when this deployment names its capacity (unset = capacity managed externally). Its
            # warehouse serves statements only some time after Azure reports it Active, so the
            # connection is the probe that waits for it.
            if fabric_capacity.capacity_configured():
                fabric_capacity.ensure_capacity_resumed()
                return fabric_capacity.await_data_plane(self._open_serving)
        return self._open()

    def _open_autocommit(self) -> Any:
        """A connection for the pool. In autocommit: these warehouses read a transaction at the
        snapshot its first statement took, so one left open would never see a later landing."""
        conn = self._connect()
        conn.autocommit = True
        return conn

    def borrowed(self) -> contextlib.AbstractContextManager[Any]:
        """One of the pool's connections, in autocommit, for the block alone."""
        return self._pool.connection(is_broken=_connection_lost)

    @contextlib.contextmanager
    def _landing(self) -> Iterator[Any]:
        """A cursor on the store connection, its work one transaction: committed when the block
        ends, rolled back when it fails, so a refused statement leaves no transaction open."""
        cur = open_cursor(self._conn)
        try:
            yield cur
            self._conn.commit()
        except BaseException:
            release_shielded(self._conn.rollback)
            raise
        finally:
            close_cursor(cur)

    def _open_serving(self) -> Any:
        """A connection whose warehouse has answered a statement; a refused one is closed."""
        conn = self._open()
        try:
            cur = conn.cursor()
            cur.execute("SELECT 1").fetchall()
            cur.close()
        except Exception:
            conn.close()
            raise
        return conn

    def _open(self) -> Any:
        import pyodbc
        from azure.identity import DefaultAzureCredential

        token = note_live_credential(
            "cloud_token",
            DefaultAzureCredential().get_token(_AAD_SCOPE).token,
            holder=_AAD_SCOPE,
            platform=True,
        )
        raw = token.encode("utf-16-le")
        token_struct = struct.pack(f"<I{len(raw)}s", len(raw), raw)
        driver = os.environ.get("PROVISA_MSSQL_ODBC_DRIVER", "ODBC Driver 18 for SQL Server")
        conn_str = (
            f"DRIVER={odbc_driver(driver)};"
            # ODBC reads a value in braces, "}" doubled, as the ADO.NET string's reader does.
            f"{ado_dsn(('SERVER', self._server), ('DATABASE', self._database))};"
            "Encrypt=yes;TrustServerCertificate=no;"
        )
        # pyodbc's connect(timeout=) is the LOGIN timeout. A serverless Synapse/Fabric SQL pool
        # auto-pauses and resumes on first connect, which can outlast a short window — make it
        # configurable (PROVISA_MSSQL_LOGIN_TIMEOUT, seconds) so a cold pool isn't a false failure.
        login_timeout = int(os.environ.get("PROVISA_MSSQL_LOGIN_TIMEOUT", "120"))
        from provisa.executor.drivers.zoned import mssql_connection

        return mssql_connection(
            pyodbc.connect(
                conn_str,
                attrs_before={_SQL_COPT_SS_ACCESS_TOKEN: token_struct},
                timeout=login_timeout,
            )
        )

    @property
    def dialect(self) -> str:
        return "tsql"

    @property
    def connection(self):
        return self._conn

    @property
    def connection_lock(self) -> contextlib.AbstractContextManager[Any]:
        """None: no statement and no cache session runs on ``connection``, which the landings
        alone use, under their own guard. Each of those borrows a connection (``borrowed``)."""
        return contextlib.nullcontext()

    def ensure_materialize_attached(self) -> str:
        return self._database

    def _engine_for(self) -> Any:
        if self._engine is None:
            from provisa.federation.engine import build_engine

            self._engine = build_engine(self._engine_name)
        return self._engine

    def _phys_parts(self, source: Any) -> tuple[str, str, str]:
        """(database, schema, table) — the governed physical name (catalog pinned to the warehouse db)."""
        from provisa.transpiler.transpile import tsql_physical_schema

        return self._database, tsql_physical_schema(source.schema_name), source.table_name

    def _ensure_schema(self, cur: Any, schema: str) -> None:
        create = _tsql(exp.Create(this=table_node(schema), kind="SCHEMA"))
        # REQ-913: writer, T-SQL's IF ... EXEC control flow, which SQLGlot cannot write; the
        # schema and the statement EXEC runs are literal nodes.
        cur.execute(f"IF SCHEMA_ID({_tsql_lit(schema)}) IS NULL EXEC({_tsql_lit(create)})")

    def _existing_columns(self, cur: Any, schema: str, table: str) -> list[str]:
        cur.execute(
            "SELECT COLUMN_NAME FROM INFORMATION_SCHEMA.COLUMNS "
            "WHERE TABLE_SCHEMA = ? AND TABLE_NAME = ? ORDER BY ORDINAL_POSITION",
            (schema, table),
        )
        return [str(r[0]) for r in cur.fetchall()]

    def _existing_decimals(self, cur: Any, schema: str, table: str) -> dict[str, Size | None]:
        """The size of each of the table's decimal columns, as its information schema reports
        it."""
        cur.execute(
            "SELECT COLUMN_NAME, NUMERIC_PRECISION, NUMERIC_SCALE FROM INFORMATION_SCHEMA.COLUMNS "
            "WHERE TABLE_SCHEMA = ? AND TABLE_NAME = ? AND DATA_TYPE IN ('decimal', 'numeric')",
            (schema, table),
        )
        return {str(name): (int(p), int(s)) for name, p, s in cur.fetchall()}

    # -- source exposure -------------------------------------------------------

    def attach_source(self, source: Any) -> None:
        """Object/lake sources attach as a ZERO-COPY view over ``OPENROWSET`` — the warehouse's native
        external-data read (SCAN); every other source LANDs, so attach is a no-op for it.

        For the FABRIC engine, external object storage (S3-compatible / R2) is reached through a OneLake
        **shortcut**: attach AUTO-PROVISIONS all its prerequisites — an S3-compatible connection, a
        lakehouse, and the shortcut — via the Fabric REST API (like the Databricks connector provisions
        its UC credential + external location), then OPENROWSETs the OneLake path. A direct ADLS/OneLake
        URL (Synapse, or Fabric with an already-onelake path) is OPENROWSET'd as-is. Validation reads a
        row so bad credentials / an unreachable object fail loud at attach time."""
        from provisa.federation.connector_base import LIVE_IN_PLACE

        entry = self._engine_for().resolve(source)
        if (
            entry.mechanism not in LIVE_IN_PLACE
        ):  # attach only what the engine reads in place (REQ-951)
            return None
        d = entry.details
        location = d.get("location")
        if not location:
            raise ValueError(f"external-link source {source.id!r} has no 'path' (object-store URL)")
        _database, schema, table = self._phys_parts(source)
        from provisa.federation.replica_guard import refuse_live_in_write_surface

        refuse_live_in_write_surface(schema, table)  # REQ-1912
        view = table_node(schema, table)
        bulk_path = self._resolve_bulk_path(source, location)
        with self.borrowed() as conn:
            cur = open_cursor(conn)
            try:
                self._ensure_schema(cur, schema)
                # REQ-913: writer, SQLGlot cannot write OPENROWSET(BULK ...); the view is a quoted
                # node and the path and format literal nodes.
                cur.execute(
                    f"CREATE OR ALTER VIEW {_tsql(view)} AS SELECT * FROM OPENROWSET(BULK "
                    f"{_tsql_lit(bulk_path)}, FORMAT = {_tsql_lit(d['format'])}) AS r"
                )
                # validate the external attach
                cur.execute(_tsql(exp.select(exp.Star()).from_(view.copy()).limit(1)))
                cur.fetchall()
            finally:
                close_cursor(cur)
        return None

    def _resolve_bulk_path(self, source: Any, location: str) -> str:
        """The path OPENROWSET reads. An ``s3://`` (S3-compatible/R2) location on the Fabric engine is
        auto-provisioned as a OneLake shortcut and read via its OneLake path; any other URL (ADLS /
        OneLake) is read directly (Synapse, or an already-OneLake Fabric path)."""
        if self._engine_name != "fabric" or not location.startswith("s3://"):
            return location
        from provisa.federation.fabric_shortcuts import ensure_external_shortcut

        hints = getattr(source, "federation_hints", {}) or {}
        # Per-source override wins over the top-level env default, so two Fabric accounts/workspaces
        # can coexist — one source pins its own workspace via federation_hints.workspace_id.
        workspace_id = hints.get("workspace_id") or os.environ.get("FABRIC_WORKSPACE_ID")
        if not workspace_id:
            raise ValueError(
                "Fabric S3-compatible external link requires a workspace id "
                "(source federation_hints.workspace_id or $FABRIC_WORKSPACE_ID)"
            )
        # s3://<bucket>/<dir>/<file>
        rest = location[len("s3://") :]
        bucket, _, key = rest.partition("/")
        subpath, _, filename = key.rpartition("/")
        raw_name = f"{source.id}_{source.table_name}"
        shortcut_name = "".join(c if c.isalnum() else "_" for c in raw_name).strip("_")
        return ensure_external_shortcut(
            workspace_id=workspace_id,
            endpoint=hints.get("endpoint", ""),
            bucket=bucket,
            subpath="/" + subpath,
            filename=filename,
            access_key=hints.get("access_key_id", ""),
            secret=hints.get("secret_access_key", ""),
            name=shortcut_name,
        )

    def detach_source(self, source: Any) -> None:
        """Remove the live OPENROWSET view of ``source``'s table, when the engine read it in place.
        Called when the table's reads move to its replica (REQ-1912)."""
        from provisa.federation.connector_base import LIVE_IN_PLACE

        if self._engine_for().resolve(source).mechanism not in LIVE_IN_PLACE:
            return
        _database, schema, table = self._phys_parts(source)
        with self.borrowed() as conn:
            cur = open_cursor(conn)
            try:
                cur.execute(_tsql(drop_view(table_node(schema, table))))
            finally:
                close_cursor(cur)

    def _store_parts(self, schema: str, table: str) -> tuple[str, str]:
        """(schema, table) of a store table as T-SQL addresses it: the schema name through the
        same mapping the transpiler applies to every schema a statement names
        (``tsql_physical_schema``), so a write and a read of ``schema.table`` meet."""
        from provisa.transpiler.transpile import tsql_physical_schema

        return tsql_physical_schema(schema), table

    async def reconcile_replica(
        self,
        *,
        schema: str,
        table: str,
        columns: list[tuple[str, str]],
        pk_columns: list[str] | None = None,
    ) -> str:
        """Eager reconcile (boot/registration, REQ-1632/REQ-1633): converge the replica
        ``schema.table`` to ``columns`` (DDL only, no data), so the store is complete at startup
        and survives restart. ``schema`` is the replicas schema (REQ-1912)."""

        del pk_columns  # T-SQL PRIMARY KEY is not a landing concern here — REQ-1651 tracks it
        return await self._land_guard.run(lambda: self._reconcile(schema, table, columns))

    def _reconcile(self, schema: str, table: str, columns: list[tuple[str, str]]) -> str:
        schema, table = self._store_parts(schema, table)
        fq = _tsql(table_node(schema, table))
        want = [name for name, _ in columns]
        with self._landing() as cur:
            self._ensure_schema(cur, schema)
            have = self._existing_columns(cur, schema, table)
            if not have:
                cols_ddl = ", ".join(f"{_tsql_name(n)} {_tsql_type(t)}" for n, t in columns)
                cur.execute(f"CREATE TABLE {fq} ({cols_ddl})")
                outcome = "created"
            elif have == want and not (
                sizes_checked(columns)
                and resized(self._existing_decimals(cur, schema, table), columns, "fabric")
            ):
                outcome = "kept"
            else:
                cur.execute(f"DROP TABLE {fq}")
                cols_ddl = ", ".join(f"{_tsql_name(n)} {_tsql_type(t)}" for n, t in columns)
                cur.execute(f"CREATE TABLE {fq} ({cols_ddl})")
                outcome = "recreated"
            return outcome

    async def landed_table_exists(self, *, schema: str, table: str) -> bool:
        """Whether the table ``schema.table`` of the warehouse database exists (addressed as
        ``land_table`` writes it, ``_store_parts``), from the database's own catalog
        (``INFORMATION_SCHEMA.TABLES``). Absent is False; a catalog that cannot be read raises."""
        store_schema, store_table = self._store_parts(schema, table)

        def _run() -> bool:
            with self._landing() as cur:
                cur.execute(
                    "SELECT 1 FROM INFORMATION_SCHEMA.TABLES "
                    "WHERE TABLE_SCHEMA = ? AND TABLE_NAME = ?",
                    (store_schema, store_table),
                )
                return cur.fetchone() is not None

        return await self._land_guard.run(_run)

    async def land_table(
        self,
        *,
        schema: str,
        table: str,
        columns: list[tuple[str, str]],
        rows: list[dict],
        change_signal: str = "ttl",
        watermark_column: str | None = None,
        pk_columns: list[str] | None = None,
        match_floor: float = 0.0,
        shape: str | None = None,
    ) -> str:
        """Land ``rows`` into the table ``schema.table`` of the warehouse database (REQ-1730): a
        bulk multi-row INSERT (replace = TRUNCATE+insert, append = insert), never per-row. For a
        replica, ``schema`` is the replicas schema (REQ-1912).

        REPLACE/APPEND only: CDC is not a shape ``_land`` implements, and is refused rather than
        mishandled."""
        from provisa.core.change_signal import APPEND, CDC, select_landing_shape

        del match_floor, pk_columns
        landing_shape = shape or select_landing_shape(change_signal, watermark_column)
        if landing_shape == CDC:
            raise NotImplementedError(
                "Fabric/Synapse native landing has no CDC shape; use replace or append"
            )
        append = landing_shape == APPEND
        await self._land_guard.run(lambda: self._land(schema, table, columns, rows, append))
        return f"{self._database}.{schema}.{table}"

    def _land(self, schema: str, table: str, columns, rows: list[dict], append: bool) -> None:
        schema, table = self._store_parts(schema, table)
        target = table_node(schema, table)
        defs = [
            exp.ColumnDef(
                this=exp.to_identifier(n, quoted=True),
                kind=exp.DataType.build(_tsql_type(t), dialect="tsql"),
            )
            for n, t in columns
        ]
        create = _tsql(
            exp.Create(this=exp.Schema(this=target.copy(), expressions=defs), kind="TABLE")
        )
        with self._landing() as cur:
            self._ensure_schema(cur, schema)
            # REQ-913: writer, T-SQL's IF ... EXEC control flow, which SQLGlot cannot write; the
            # object name and the statement EXEC runs are literal nodes.
            cur.execute(
                f"IF OBJECT_ID({_tsql_lit(f'{schema}.{table}')}) IS NULL EXEC({_tsql_lit(create)})"
            )
            if not append:
                cur.execute(_tsql(exp.TruncateTable(expressions=[target.copy()])))
            if rows:
                colnames = [n for n, _ in columns]
                values = exp.Values(expressions=[placeholders(len(colnames))])
                insert = exp.Insert(this=schema_node(target.copy(), colnames), expression=values)
                cur.fast_executemany = True
                col_types = dict(columns)
                cur.executemany(
                    _tsql(insert),
                    [tuple(_coerce(r.get(c), col_types[c], c) for c in colnames) for r in rows],
                )

    # -- execution -------------------------------------------------------------

    def run_sync(self, sql: str, params: list | None = None) -> ResultStream:
        """Execute T-SQL (transpiled by the backend seam) and STREAM it.

        Built on the lazy forward-only-cursor Arrow terminal (``run_arrow_stream``) so the pgwire ENGINE
        route stays memory-bounded — no full ``QueryResult`` materialization (REQ-1217, Defect 3)."""
        schema, batches = self.run_arrow_stream(sql, params)
        return stream_rows_from_arrow(schema, batches)

    async def run(self, sql: str, params: list | None = None) -> QueryResult:
        return await run_async_materialized(self.run_sync, sql, params)

    # -- Arrow transport (built from the ODBC cursor — pyodbc has no native Arrow) --

    def run_arrow(self, sql: str, params: list | None = None) -> Any:
        import pyarrow as pa

        schema, batches = self.run_arrow_stream(sql, params)
        return pa.Table.from_batches(list(batches), schema=schema)

    def run_arrow_stream(self, sql: str, params: list | None = None) -> tuple[Any, Any]:
        """Return ``(schema, batch_generator)`` for lazy record-batch streaming (REQ-1216, REQ-1217).

        pyodbc has no native Arrow, but a forward-only cursor pulls rows from the server incrementally:
        ``fetchmany`` drains one chunk at a time and each chunk is converted to an Arrow batch, so the
        full result never materializes — peak memory is bounded by one chunk. The schema is locked from
        the first chunk and later chunks are coerced to it, keeping a stable schema across the stream.
        The statement has a connection of its own until the generator drains or the consumer stops
        early (:class:`_PooledRead`)."""
        import pyarrow as pa

        read = _PooledRead(self._pool)
        cur = read.cursor
        try:
            with request_deadline.cancel_on_deadline(cur.cancel):
                # pyodbc reads an explicit None as one value, so a statement with none is sent alone.
                cur.execute(sql, params) if params else cur.execute(sql)
            names = [c[0] for c in cur.description] if cur.description else []
            first_rows: list = []  # a statement with no result columns has no rows to fetch
            if names:
                with request_deadline.cancel_on_deadline(cur.cancel):
                    first_rows = cur.fetchmany(_ARROW_CHUNK_ROWS)
        except BaseException:
            # A statement the deadline cut short, or one that failed: no stream will own the
            # cursor, so it is given up here (REQ-1905).
            read.release(completed=False)
            raise
        if not names:
            read.release(completed=True)
            return pa.table({}).schema, iter(())

        def _chunk_to_table(rows: list, schema: Any) -> Any:
            cols = {name: [row[i] for row in rows] for i, name in enumerate(names)}
            return pa.table(cols, schema=schema) if schema is not None else pa.table(cols)

        if not first_rows:
            read.release(completed=True)
            return pa.table({name: [] for name in names}).schema, iter(())
        try:
            first_tbl = _chunk_to_table(first_rows, None)
        except BaseException:
            read.release(completed=False)
            raise
        schema = first_tbl.schema

        def _batches():
            completed = False
            try:
                yield from first_tbl.to_batches()
                while True:
                    with request_deadline.cancel_on_deadline(cur.cancel):
                        rows = cur.fetchmany(_ARROW_CHUNK_ROWS)
                    if not rows:
                        break
                    yield from _chunk_to_table(rows, schema).to_batches()
                completed = True
            finally:
                read.release(completed=completed)

        return schema, _batches()

    def close(self) -> None:
        self._pool.closeall()
        self._conn.close()


def driver_errors() -> tuple[tuple[type[BaseException], ...], tuple[type[BaseException], ...]]:
    """REQ-778: pyodbc's own (PEP 249)."""
    import pyodbc

    from provisa.federation.dbapi_errors import dbapi_errors

    return dbapi_errors(pyodbc)


def _tsql(node: exp.Expr) -> str:
    """``node`` written for SQL Server, where the warehouse executes it (REQ-913)."""
    return node.sql("tsql")


def odbc_driver(driver: str) -> str:
    """``driver`` as the one value of an ODBC string's ``DRIVER``: a registered name always in
    braces, ``}`` doubled; a full library path bare, in braces only when :func:`ado_value` needs them."""
    if driver.startswith("/"):
        return ado_value(driver)
    return "{" + driver.replace("}", "}}") + "}"


def _tsql_name(name: str) -> str:
    """``name`` as a quoted T-SQL identifier node, written: ``]`` doubled inside the brackets."""
    return _tsql(exp.to_identifier(name, quoted=True))


def _tsql_lit(value: str) -> str:
    """``value`` as a T-SQL string literal node, written."""
    return _tsql(exp.Literal.string(value))
