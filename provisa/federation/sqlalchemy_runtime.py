# Copyright (c) 2026 Kenneth Stott
# Canary: 5c373332-91d0-47f4-81d2-e2a1dbec984b
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""SqlAlchemyFederationRuntime — the self-only SQLAlchemy engine's runtime (REQ-905).

A single SQLAlchemy connection IS the engine and its own store. Every source LANDs into that store
(no in-place attach — the ``self-only`` reach model), so ``attach_source`` is a no-op: the physical
``schema.table`` resolves to the store's own landed table. Governed physical SQL runs directly against
the store. Conforms to the NativeEngineBackend runtime protocol: connection, run/run_sync,
attach_source, ensure_materialize_attached.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import threading
from collections.abc import Callable, Iterator, Sequence
from decimal import Decimal
from typing import Any

from provisa.core import request_deadline
from provisa.executor.result import QueryResult, ResultStream, StreamingQueryResult
from provisa.federation.runtime_support import (
    _STREAM_BATCH_ROWS,
    close_cursor,
    open_cursor,
    release_shielded,
    take_shielded,
)
from provisa.transpiler.bind_style import FORMAT, NUMERIC, QMARK, BindStyle

#: REQ-913: how a driver of each PEP 249 paramstyle takes a statement's values as a sequence, the
#: form this runtime sends them in. A ``pyformat`` driver here (psycopg2, PyMySQL, singlestoredb)
#: reads ``%s`` by occurrence beside its named form.
_STYLE_OF_PARAMSTYLE = {"pyformat": FORMAT, "format": FORMAT, "qmark": QMARK, "numeric": NUMERIC}
#: A ``named`` driver takes a sequence in a form of its own: python-oracledb, ``:k``.
_STYLE_OF_NAMED_DRIVER = {"oracledb": NUMERIC}


def driver_bind_style(url: str) -> BindStyle:
    """The markers the DBAPI driver of ``url`` reads a statement's values at (REQ-913)."""
    from sqlalchemy import make_url

    return _drivername_bind_style(make_url(url).drivername)


@functools.cache
def _drivername_bind_style(drivername: str) -> BindStyle:
    from sqlalchemy import URL

    dialect = URL.create(drivername).get_dialect()
    paramstyle = dialect.import_dbapi().paramstyle
    style = (
        _STYLE_OF_NAMED_DRIVER.get(dialect.driver)
        if paramstyle == "named"
        else _STYLE_OF_PARAMSTYLE.get(paramstyle)
    )
    if style is None:
        raise ValueError(
            f"SQLAlchemy driver {drivername!r} takes values as {paramstyle!r}, "
            "which this engine has no form for"
        )
    return style


def _exec_driver_sql(conn: Any, sql: str, params: list | None) -> Any:
    """``sql`` run by ``conn``'s driver as written for it, its values beside it. A statement with
    none is sent alone: given an empty set of values, psycopg2 and PyMySQL still format the text
    and read a ``%`` of its own as a marker."""
    if params:
        return conn.exec_driver_sql(sql, tuple(params))
    return conn.execution_options(no_parameters=True).exec_driver_sql(sql)


# Leading keywords of a row-returning statement — the only kind a server-side (streaming) cursor is
# valid for. Everything else (DDL/DML) is executed buffered; psycopg2 rejects DECLARE CURSOR FOR it
# (REQ-1222). A leading line/block comment is stripped before the keyword is read.
_ROW_RETURNING = frozenset({"SELECT", "WITH", "VALUES", "TABLE", "SHOW", "EXPLAIN"})


def _is_row_returning(sql: str) -> bool:
    s = sql.lstrip()
    while s.startswith("--") or s.startswith("/*"):
        if s.startswith("--"):
            s = s[s.find("\n") + 1 :].lstrip() if "\n" in s else ""
        else:
            end = s.find("*/")
            s = s[end + 2 :].lstrip() if end != -1 else ""
    return s[:12].split(None, 1)[0].upper() in _ROW_RETURNING if s else False


def _driver(dbapi_conn: Any) -> str:
    return type(dbapi_conn).__module__.split(".")[0]


def _mysql_kill(dbapi_conn: Any, open_side_conn: Callable[[], Any]) -> Callable[[], None]:
    """PyMySQL/mysqlclient cancel: the query's own connection is busy, so ``KILL QUERY`` for its
    server thread goes over a short-lived second connection with the same credentials."""
    thread_id = dbapi_conn.thread_id()

    def _kill() -> None:
        side = open_side_conn()
        try:
            cur = side.cursor()
            cur.execute(f"KILL QUERY {int(thread_id)}")
            close_cursor(cur)
        finally:
            side.close()

    return _kill


def _dbapi_cancel(
    dbapi_conn: Any, cur: Any | None, open_side_conn: Callable[[], Any]
) -> Callable[[], None] | None:
    """The request-deadline cancel for this store's DBAPI driver (REQ-1882).

    psycopg2/psycopg/oracledb cancel the running statement from another thread via the
    connection (psycopg2 also serves redshift, greenplum, yugabytedb, cockroachdb, openGauss);
    pyodbc (mssql) via the cursor, created before execute; sqlite3 via ``interrupt()``;
    PyMySQL/mysqlclient (mysql, mariadb, tidb) via ``KILL QUERY`` on a second connection; the
    Exasol websocket DBAPI via its pyexasol connection's ``abort_query()`` (thread-safe by design,
    pyexasol/connection.py)."""
    driver = _driver(dbapi_conn)
    if driver in ("psycopg2", "psycopg", "oracledb"):
        return dbapi_conn.cancel
    if driver == "pyodbc":
        if cur is None:
            raise RuntimeError("pyodbc cancel needs the cursor: create it before execute")
        return cur.cancel
    if driver == "sqlite3":
        return dbapi_conn.interrupt
    if driver in ("pymysql", "MySQLdb"):
        return _mysql_kill(dbapi_conn, open_side_conn)
    if driver == "exasol":
        return dbapi_conn.connection.abort_query
    return None


def exasol_decimals(description: Sequence[Sequence[Any]]) -> Callable[[Sequence[Any]], tuple]:
    """A row of an Exasol result with each DECIMAL value a ``Decimal`` (REQ-2171, REQ-2236).

    Exasol's websocket DBAPI hands a DECIMAL value in pyexasol's JSON form: an int where it is
    whole and fits one, else the number's text ('37.02'), where every other DBAPI here hands a
    ``decimal.Decimal``. pgwire reads a text value as text, and a money column held as text is
    written as that text ('37.02' where PostgreSQL says '$37.02'). Read as the number it is, the
    value is written as its type says."""
    from exasol.driver.websocket.dbapi2 import TypeCode

    decimals = frozenset(i for i, column in enumerate(description) if column[1] is TypeCode.Decimal)

    def row(values: Sequence[Any]) -> tuple:
        return tuple(
            Decimal(v) if i in decimals and isinstance(v, str) else v for i, v in enumerate(values)
        )

    return row


def _opengauss_session(con: Any) -> None:
    """The settings an openGauss session answers as PostgreSQL's under (REQ-1867, REQ-2171), over
    what the server has set. ``display_leading_zero``: a database of its A compatibility, the
    default, writes 0.01 as ``.01``, which is no JSON number either. UTC: a timestamptz's text
    inside a statement's JSON is in the session's zone."""
    with con.cursor() as cur:
        # Read first and put together here: the server refuses a list with an empty name in it, and
        # an empty setting is neither NULL nor equal to '' in that compatibility.
        cur.execute("SHOW behavior_compat_options")
        held = [option for option in cur.fetchone()[0].split(",") if option]
        cur.execute(
            "SELECT set_config('TimeZone', 'UTC', false), "
            "set_config('behavior_compat_options', %s, false)",
            (",".join([*held, "display_leading_zero"]),),
        )
    con.commit()  # rolled back, the settings would go with the transaction


def _psycopg2_connected(product: str) -> Callable[[Any, Any], None]:
    """What each new psycopg2 connection to ``product`` (its SQLAlchemy dialect) is given."""
    from provisa.federation.psycopg2_reads import read_as_held

    def connected(con: Any, _record: Any) -> None:
        read_as_held(con)
        if product == "opengauss":
            _opengauss_session(con)

    return connected


@contextlib.contextmanager
def _deadline_bounded(cancel: Callable[[], None] | None) -> Iterator[None]:
    if cancel is None:
        # Drivers not wired above are not installed here, so their cancel API is unconfirmed:
        # ibm_db (db2), vertica_python, hdbcli (SAP HANA), pymonetdb, fdb /
        # firebird-driver, singlestoredb. Their statement ends at the driver's own timeout.
        yield
        return
    with request_deadline.cancel_on_deadline(cancel):
        yield


class SqlAlchemyFederationRuntime:  # REQ-825, REQ-840, REQ-905
    def __init__(self, *, url: str, catalog_qualified: bool = True) -> None:
        from sqlalchemy import create_engine, event, make_url

        # REQ-990: a SingleStore store's bulk write streams through LOAD DATA LOCAL INFILE, which
        # the client only honours when local_infile is enabled on the connection.
        local_infile = make_url(url).get_backend_name() == "singlestoredb"
        self._sa = create_engine(url, connect_args={"local_infile": True} if local_infile else {})
        if self._sa.dialect.driver == "psycopg2":
            event.listen(self._sa, "connect", _psycopg2_connected(self._sa.dialect.name))
        self._con = self._sa.raw_connection()  # a DBAPI connection (cursor) — cache terminal + run
        # run() executes on the default executor's threads, and a DBAPI connection is not shared
        # between threads (PyMySQL, psycopg2 and pyodbc declare threadsafety 1 or 2): two statements
        # in flight on one PyMySQL connection put its replies out of sequence and it closes its
        # socket, failing every later read with (0, '') (functions conformance run 47393476674).
        self._con_lock = threading.Lock()
        self._catalog_qualified = catalog_qualified

    # -- source exposure -------------------------------------------------------

    def attach_source(self, source: Any) -> None:
        """Self-only: a source is replicated into the store; there is nothing to attach in place.
        A read addresses the replica in the store's replicas schema (REQ-1912)."""
        return None

    def detach_source(self, source: Any) -> None:
        """Nothing was attached live, so there is nothing to remove."""
        del source

    def refresh_live_relations(self, sql: str) -> None:
        """REQ-1867: nothing to re-point. Every source is read from its replica in the store
        (REQ-1912), so no statement names an in-place read."""
        del sql

    # -- materialization store -------------------------------------------------

    def ensure_materialize_attached(self) -> str:
        """The store IS this engine's own database, so cache/landed tables live here directly; the
        reference is the store's database name (a catalog-physical ``db.schema.table`` cache ref then
        resolves natively)."""
        return self._sa.url.database or ""

    @property
    def connection(self):
        """The DBAPI connection — the backend's cache terminal issues CREATE TABLE/INSERT through its
        ``cursor()`` into the store, and run() executes against it."""
        return self._con

    @property
    def connection_lock(self) -> threading.Lock:
        """The lock run() holds per statement on ``connection``, which the API-result cache
        terminal (``NativeEngineBackend.isolated_sync``) holds for its block: run() shares this one
        DBAPI connection across executor threads, and PyMySQL's connection is not shareable
        between threads (REQ-1912, REQ-2236)."""
        return self._con_lock

    # -- execution -------------------------------------------------------------

    def run_sync(self, sql: str, params: list | None = None) -> ResultStream:
        """Execute SQL already in the store's dialect (transpiled by the backend seam) and STREAM it.

        A raw DBAPI cursor over psycopg2 buffers the ENTIRE result client-side on ``execute`` (its
        default unnamed cursor), so ``fetchmany`` alone would not bound memory. Genuine streaming needs
        a SERVER-SIDE cursor; SQLAlchemy exposes that portably through the ``stream_results`` execution
        option — psycopg2 opens a named server-side cursor, other drivers use their equivalent. A
        server-side cursor is only valid for a ROW-RETURNING statement, though: psycopg2 eagerly issues
        ``DECLARE ... CURSOR FOR <sql>`` at execute, which is a syntax error for DDL/DML. So a
        non-row-returning statement runs BUFFERED in a committing transaction (it returns no rows to
        bound) and a row-returning one streams server-side. Either way the read runs on a DEDICATED
        connection from the engine, isolated from the ``self._con`` cache/write connection; the
        streaming connection closes when the stream drains (``on_close``). Consumers that call ``.rows``
        still get the full list — the buffering is then explicit at their call site (REQ-1217,
        REQ-1222)."""
        # The pooled connection is taken and given back under the shield, and given back however
        # the statement ends: a timed-out read never keeps a pool slot (REQ-1905).
        if not _is_row_returning(sql):  # DDL / DML — no server-side cursor; execute + commit now
            c = take_shielded(self._sa.connect)
            try:
                with c.begin():
                    _exec_driver_sql(c, sql, params)
            finally:
                release_shielded(c.close)
            return QueryResult(rows=[], column_names=[])

        conn = take_shielded(self._sa.connect)
        try:
            conn = conn.execution_options(stream_results=True, yield_per=_STREAM_BATCH_ROWS)
            dbapi_conn = conn.connection.dbapi_connection
            if _driver(dbapi_conn) == "pyodbc":
                return self._run_sync_pyodbc(conn, dbapi_conn, sql, params)
            with _deadline_bounded(_dbapi_cancel(dbapi_conn, None, self._open_side_conn)):
                result = _exec_driver_sql(conn, sql, params)
        except BaseException:
            release_shielded(conn.close)
            raise

        def _close(*_: Any) -> None:
            release_shielded(conn.close)

        cols = list(result.keys())
        typed = (
            exasol_decimals(result.cursor.description) if _driver(dbapi_conn) == "exasol" else tuple
        )

        def _batches() -> Any:
            while True:
                chunk = result.fetchmany(_STREAM_BATCH_ROWS)
                if not chunk:
                    return
                yield [typed(r) for r in chunk]

        return StreamingQueryResult(_batches(), column_names=cols, on_close=_close)

    def _run_sync_pyodbc(
        self, conn: Any, dbapi_conn: Any, sql: str, params: list | None
    ) -> ResultStream:
        """pyodbc cancels through the cursor, which SQLAlchemy only creates inside execute — so the
        cursor is created here first and its ``cancel`` registered before execute. pyodbc cursors
        fetch incrementally from the server, so ``fetchmany`` bounds memory (REQ-1217)."""
        cur = open_cursor(dbapi_conn)
        try:
            with _deadline_bounded(_dbapi_cancel(dbapi_conn, cur, self._open_side_conn)):
                # Omit the params argument when there are none — see run()'s pyodbc note.
                cur.execute(sql, params) if params else cur.execute(sql)
        except BaseException:
            close_cursor(cur)
            raise  # the caller gives the connection back

        def _close(*_: Any) -> None:
            close_cursor(cur)
            release_shielded(conn.close)

        cols = [d[0] for d in cur.description] if cur.description else []

        def _batches() -> Any:
            while True:
                with request_deadline.cancel_on_deadline(cur.cancel):
                    chunk = cur.fetchmany(_STREAM_BATCH_ROWS)
                if not chunk:
                    return
                yield [tuple(r) for r in chunk]

        return StreamingQueryResult(_batches(), column_names=cols, on_close=_close)

    def _open_side_conn(self) -> Any:
        """A fresh DBAPI connection with the store's credentials, outside the engine pool (a full
        pool must not block the cancel of the query holding one of its connections)."""
        cargs, cparams = self._sa.dialect.create_connect_args(self._sa.url)
        return self._sa.dialect.connect(*cargs, **cparams)

    async def run(self, sql: str, params: list | None = None) -> QueryResult:
        """Async variant: MATERIALIZES on the executor (unlike ``run_sync``), because a lazy
        ``fetchmany`` pulled across the async boundary would block the event loop (REQ-1217)."""
        loop = asyncio.get_event_loop()

        def _run() -> QueryResult:
            with self._con_lock:
                return _on_held()

        def _on_held() -> QueryResult:
            cur = open_cursor(self._con)
            try:
                return _read(cur)
            except BaseException:
                # run() reuses the one held connection: a PostgreSQL-family store (psycopg2:
                # cockroachdb, greenplum, opengauss, yugabytedb) aborts the open transaction on a
                # statement error and refuses every later statement until rollback, so one bad
                # statement would fail every read after it (REQ-1912, REQ-2236). The original error
                # still propagates; a failed rollback raises with it chained.
                self._con.rollback()
                raise
            finally:
                close_cursor(cur)

        def _read(cur: Any) -> QueryResult:
            # pyodbc's cursor.execute (unlike SQLAlchemy Core's own statement execution, used
            # elsewhere in this file) treats an explicitly-passed `None` second argument as ONE
            # parameter whose value is NULL, not "no parameters" — verified live (REQ-1730
            # engine-swap harness, 2026-09-20): a parameterless "SELECT 1" warmup probe against the
            # mssql engine raised `pyodbc.ProgrammingError: The SQL contains 0 parameter markers,
            # but 1 parameters were supplied`. Omit the argument entirely when there are none.
            with _deadline_bounded(
                _dbapi_cancel(self._con.dbapi_connection, cur, self._open_side_conn)
            ):
                if params:
                    cur.execute(sql, params)
                else:
                    cur.execute(sql)
                cols = [d[0] for d in cur.description] if cur.description else []
                rows = list(cur.fetchall()) if cur.description else []
            if rows and _driver(self._con.dbapi_connection) == "exasol":
                typed = exasol_decimals(cur.description)
                rows = [typed(r) for r in rows]
            self._con.commit()
            return QueryResult(rows=rows, column_names=cols)

        return await loop.run_in_executor(None, _run)

    # -- landing -----------------------------------------------------------

    async def reconcile_replica(
        self,
        *,
        schema: str,
        table: str,
        columns: list[tuple[str, str]],
        pk_columns: list[str] | None = None,
    ) -> str:
        """Eager reconcile (boot/registration, REQ-846/932): converge the replica ``schema.table``
        to ``columns`` + ``pk_columns`` (DDL only, no rows — the refresh's job is ``land_table``).
        ``schema`` is the store's replicas schema (REQ-1912), the same on every engine, so there is
        no per-engine folding of the name here.

        METADATA DRIFT (REQ-846/REQ-1651, generalized via SQLAlchemy Core's ``Inspector`` instead
        of an information_schema query hand-written per dialect): an existing table whose column
        set/order OR primary key no longer matches ``columns``/``pk_columns`` is DROPPED and
        RECREATED — its data is copied again on the next refresh. A table that already matches
        survives untouched (restart-safe); one that does not exist yet is created. Returns
        ``created`` | ``kept`` | ``recreated``."""
        from provisa.federation.materialize_exec import build_table

        tbl = build_table(
            schema, table, columns, tuple(pk_columns or ()), dialect_name=self._sa.dialect.name
        )

        def _run() -> str:
            with self._sa.begin() as conn:
                _ensure_schema(conn, schema)
                return _reconcile_table_shape(conn, tbl, columns)

        loop = asyncio.get_event_loop()
        return await loop.run_in_executor(None, _run)

    async def landed_table_exists(self, *, schema: str, table: str) -> bool:
        """Whether ``schema.table`` of THIS engine's own store exists, from its catalog through
        SQLAlchemy's inspector in the product's own dialect. Absent is False; a catalog that
        cannot be read raises."""
        import asyncio

        from sqlalchemy import inspect
        from sqlalchemy.sql.elements import quoted_name

        # Quoted, as build_table names it: read unquoted, an engine folding to upper case looks
        # for another table.
        named = quoted_name(table, quote=True), quoted_name(schema, quote=True)
        return await asyncio.to_thread(lambda: bool(inspect(self._sa).has_table(*named)))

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
        """Land ``rows`` into ``schema.table`` of THIS engine's own store (REQ-1730) — the
        ``NativeEngineBackend.land_source_table``/``hasattr(runtime, "land_table")`` seam every
        other native engine's runtime (DuckDB/Snowflake/Databricks/BigQuery) already uses to bypass
        the base ``EngineBackend`` default, which lands through ``store_writer``'s store connection
        (``provisa.core.database.sync_store_url`` — postgresql/mysql/mariadb/sqlite/duckdb only)
        against ``self.engine.materialize_store()``, a SEPARATE database from this one. Runs synchronously
        on the executor (matching ``run()`` above, and Snowflake/Databricks's own
        ``asyncio.to_thread`` pattern) via ``self._sa`` — the SAME sync SQLAlchemy engine ``run_sync``
        already uses, so DDL/DML compiles through the real per-product dialect (Core's own
        identifier quoting handles case-sensitivity automatically; no dialect-specific SQL here,
        mirroring materialize_exec.py's own "vanilla SQLAlchemy Core, no dialect-specific SQL"
        contract, which this reimplements synchronously since that module's helpers are built
        against the async ``StoreConn`` protocol).

        Three landing shapes (REQ-932, mirrors materialize_exec.py's async versions exactly):
        REPLACE (delete + bulk insert), APPEND (bulk insert, or per-row UPDATE-then-INSERT upsert
        when ``pk_columns`` is given), CDC (per-event upsert/delete by PK — requires ``pk_columns``).
        """
        from provisa.core.change_signal import APPEND, CDC, REPLACE, select_landing_shape
        from provisa.federation.materialize_exec import (
            _coerce_json_row,
            _json_columns,
            build_table,
            coerce_temporal_row,
            temporal_columns,
        )

        del match_floor  # REQ-960 idempotency window — not yet applicable to this sync path
        pk = list(pk_columns or ())
        landing_shape = shape or select_landing_shape(change_signal, watermark_column)
        tbl = build_table(schema, table, columns, tuple(pk), dialect_name=self._sa.dialect.name)
        temporal_cols = temporal_columns(columns)

        def _run() -> str:
            with self._sa.begin() as conn:
                if schema:
                    _ensure_schema(conn, schema)
                _ensure_table(conn, tbl)
                json_cols = _json_columns(tbl)
                coerced = [
                    coerce_temporal_row(_coerce_json_row(r, json_cols), temporal_cols) for r in rows
                ]
                if landing_shape == REPLACE:
                    conn.execute(tbl.delete())
                    if coerced:
                        _sync_bulk_insert(conn, tbl, coerced)
                elif landing_shape == APPEND:
                    if pk:
                        for row in coerced:
                            _sync_upsert(conn, tbl, row, index_elements=pk)
                    elif coerced:
                        _sync_bulk_insert(conn, tbl, coerced)
                elif landing_shape == CDC:
                    if not pk:
                        raise ValueError(
                            f"CDC land into {schema}.{table} requires primary key columns"
                        )
                    for row in coerced:
                        _sync_upsert(conn, tbl, row, index_elements=pk)
                else:
                    raise ValueError(f"unhandled landing shape {landing_shape!r}")
            return f"{schema}.{table}" if schema else table

        loop = asyncio.get_event_loop()
        return await loop.run_in_executor(None, _run)

    async def apply_cdc_events(
        self,
        *,
        schema: str,
        table: str,
        columns: list[tuple[str, str]],
        pk_columns: list[str],
        events: list,
    ) -> dict[str, Any]:
        """Apply CDC change events (insert/update -> upsert by PK, delete -> tombstone) to a table
        already landed in this engine's own store (REQ-1733) — the sync equivalent of
        materialize_exec.py's ``apply_cdc``, for the same reason ``land_table`` above reimplements
        REPLACE/APPEND/CDC synchronously rather than going through the async ``store_writer`` path."""
        from provisa.federation.materialize_exec import (
            build_table,
            temporal_columns,
        )

        if not pk_columns:
            raise ValueError(f"CDC land into {schema}.{table} requires primary key columns")
        tbl = build_table(
            schema, table, columns, tuple(pk_columns), dialect_name=self._sa.dialect.name
        )
        temporal_cols = temporal_columns(columns)

        def _run() -> dict[str, Any]:
            with self._sa.begin() as conn:
                return _apply_events(
                    conn, schema, tbl, pk_columns, events, temporal_cols, report_unchanged=True
                )

        loop = asyncio.get_event_loop()
        return await loop.run_in_executor(None, _run)

    async def apply_change_group(self, group: list[Any]) -> None:
        """Apply the changes of several landed tables that belong together
        (``federation.change_group``) in the order given, in ONE transaction of this engine's
        store: every table changes or none does."""
        from provisa.federation.materialize_exec import build_table, temporal_columns

        prepared = [
            (
                changes,
                build_table(
                    changes.schema,
                    changes.table,
                    changes.columns,
                    tuple(changes.pk_columns),
                    dialect_name=self._sa.dialect.name,
                ),
                temporal_columns(changes.columns),
            )
            for changes in group
        ]
        for changes, _tbl, _temporal in prepared:
            if not changes.pk_columns:
                raise ValueError(
                    f"CDC land into {changes.schema}.{changes.table} requires primary key columns"
                )

        def _run() -> None:
            with self._sa.begin() as conn:
                for changes, tbl, temporal_cols in prepared:
                    _apply_events(
                        conn,
                        changes.schema,
                        tbl,
                        changes.pk_columns,
                        changes.events,
                        temporal_cols,
                        changes.delete_where,
                    )

        loop = asyncio.get_event_loop()
        await loop.run_in_executor(None, _run)

    def close(self) -> None:
        # run() and the cache terminal's isolated_sync session use the one held connection under
        # _con_lock; closing it outside the lock would close it under a statement in flight.
        with self._con_lock:
            self._con.close()
        self._sa.dispose()


def _apply_events(
    conn: Any,
    schema: str,
    tbl: Any,
    pk_columns: list[str],
    events: list,
    temporal_cols: Any,
    delete_where: list[dict[str, Any]] | None = None,
    *,
    report_unchanged: bool = False,
) -> dict[str, Any]:
    """Apply change events to one table on ``conn``, inside the caller's transaction:
    insert/update -> upsert by key, delete -> the row removed. ``report_unchanged``
    (REQ-1733): an upsert of the row the table already held, value for value as it types it, is
    not counted; its position is listed under ``unchanged``."""
    from provisa.federation.materialize_exec import (
        _coerce_json_row,
        _json_columns,
        coerce_temporal_row,
    )

    from sqlalchemy import select

    counts: dict[str, Any] = {"upsert": 0, "delete": 0, "unchanged": []}
    json_cols = _json_columns(tbl)

    def _held(row: dict) -> Any:
        found = conn.execute(select(tbl).where(_and_eq(tbl, pk_columns, row))).first()
        return tuple(found) if found is not None else None

    if schema:
        _ensure_schema(conn, schema)
    _ensure_table(conn, tbl)
    for match in delete_where or ():  # rows named by part of their key, before the events
        conn.execute(tbl.delete().where(_and_eq(tbl, list(match), match)))
    for position, ev in enumerate(events):
        if ev.operation.lower() == "delete":
            conn.execute(tbl.delete().where(_and_eq(tbl, pk_columns, ev.row)))
            counts["delete"] += 1
        else:
            row = coerce_temporal_row(_coerce_json_row(ev.row, json_cols), temporal_cols)
            held = _held(row) if report_unchanged else None
            _sync_upsert(conn, tbl, row, index_elements=pk_columns)
            if held is not None and held == _held(row):
                counts["unchanged"].append(position)
            else:
                counts["upsert"] += 1
    return counts


def _ensure_schema(conn: Any, schema: str) -> None:
    """Create ``schema`` if absent — an existence check + plain ``CreateSchema``, not
    ``CreateSchema(schema, if_not_exists=True)``. Verified live (REQ-1730 engine-swap harness,
    2026-09-20): SQL Server's dialect does not translate the ``if_not_exists`` flag into T-SQL at
    all (there is no ``CREATE SCHEMA IF NOT EXISTS`` in T-SQL), so SQLAlchemy emits that flag's
    literal Postgres/SQLite spelling regardless of dialect — ``Incorrect syntax near the keyword
    'IF'``. ``Inspector.has_schema`` (SQLAlchemy 2.0+) is the portable, dialect-correct existence
    check every backend implements properly, unlike the DDL flag.

    The name is quoted, as ``build_table`` quotes it on the table: an engine folding an unquoted
    name to upper case (Exasol, SAP HANA) otherwise made PROVISA_VALUES and refused a table of
    "provisa_values"."""
    from sqlalchemy import inspect
    from sqlalchemy.schema import CreateSchema
    from sqlalchemy.sql.elements import quoted_name

    name = quoted_name(schema, quote=True)
    if inspect(conn).has_schema(name):
        return
    if conn.dialect.name == "oracle":
        # Oracle has no free-standing schema/namespace object — a schema IS a database user
        # (verified live, REQ-1730, 2026-09-21: ``CreateSchema`` raised
        # ``ORA-02420: missing schema authorization clause``). ``CREATE USER`` is the only way
        # to get a new addressable schema; the fixed password is never used to authenticate —
        # every later DDL/DML runs through the configured connection (a DBA account), simply
        # addressing the new schema by name.
        from sqlalchemy import text

        ident = f'"{schema}"'
        conn.execute(text(f'CREATE USER {ident} IDENTIFIED BY "Provisa_1730x"'))
        conn.execute(text(f"GRANT UNLIMITED TABLESPACE TO {ident}"))
        return
    conn.execute(CreateSchema(name))


def _ensure_table(conn: Any, table: Any) -> None:
    """Create ``table`` if absent — same portable existence-check pattern as ``_ensure_schema``,
    for the identical reason: ``CreateTable(table, if_not_exists=True)`` hit the same T-SQL
    ``Incorrect syntax near the keyword 'IF'`` live against SQL Server (verified 2026-09-20)."""
    from sqlalchemy import inspect
    from sqlalchemy.schema import CreateTable

    if not inspect(conn).has_table(table.name, schema=table.schema):
        conn.execute(CreateTable(table))


def _reconcile_table_shape(conn: Any, table: Any, columns: list[tuple[str, str]]) -> str:
    """Converge ``table`` to its declared columns + primary key (REQ-846/REQ-1651) — DDL only, no
    data. Mirrors ``snowflake_store.reconcile_snowflake_native`` exactly (created/kept/recreated),
    generalized across dialects via SQLAlchemy Core's ``Inspector`` instead of a hand-written
    information_schema query: absent -> CREATE; an exact column-set/order + primary-key match ->
    KEPT (survives a restart untouched); anything else (added/removed/reordered/retyped-by-name
    columns, a decimal of ``columns`` held at another size (REQ-826), or a changed primary
    key) -> DROP + CREATE (a drifted replica's data re-lands on the
    next ``land_table`` refresh — dropping it here never re-lands rows itself)."""
    from sqlalchemy import inspect
    from sqlalchemy.schema import CreateTable, DropTable

    from provisa.federation.replica_decimals import reflected_resized

    insp = inspect(conn)
    if not insp.has_table(table.name, schema=table.schema):
        conn.execute(CreateTable(table))
        return "created"
    have_cols = [c["name"] for c in insp.get_columns(table.name, schema=table.schema)]
    want_cols = [c.name for c in table.columns]
    have_pk = (
        insp.get_pk_constraint(table.name, schema=table.schema).get("constrained_columns") or []
    )
    want_pk = [c.name for c in table.columns if c.primary_key]
    if (
        have_cols == want_cols
        and sorted(have_pk) == sorted(want_pk)
        and not reflected_resized(conn, table.schema, table.name, columns)
    ):
        return "kept"
    conn.execute(DropTable(table))
    conn.execute(CreateTable(table))
    return "recreated"


def _sync_bulk_insert(conn: Any, table: Any, rows: list[dict]) -> None:
    """Bulk-insert ``rows`` on ``conn``, inside its transaction: SingleStore streams one LOAD DATA
    LOCAL INFILE (REQ-990, never executemany); every other store takes SQLAlchemy's executemany."""
    if conn.dialect.name == "singlestoredb":
        from provisa.core.database import singlestore_load_data

        singlestore_load_data(conn.connection.driver_connection, conn.dialect, table, rows)
        return
    conn.execute(table.insert(), rows)


def _and_eq(table: Any, cols: list[str], row: dict) -> Any:
    from sqlalchemy import and_

    return and_(*[table.c[c] == row.get(c) for c in cols])


def _sync_upsert(conn: Any, table: Any, values: dict, *, index_elements: list[str]) -> None:
    """Sync mirror of ``provisa.core.database.Connection.upsert``: UPDATE by the conflict keys, then
    INSERT if no row matched — generic Core only (no dialect-specific ON CONFLICT/MERGE/ON DUPLICATE
    KEY), so it works on every SQLAlchemy backend. No savepoint isolation on the INSERT's
    IntegrityError branch (unlike the async version): this runs inside ``land_table``'s own single
    transaction per land call, which every dialect this engine family targets can roll a statement
    back within without aborting the whole transaction (unlike asyncpg's stricter behavior, which is
    what motivated the async version's savepoint in the first place)."""
    from sqlalchemy import insert as _insert, literal, select as _select, update as _update
    from sqlalchemy.exc import IntegrityError

    cols = [c for c in values if c not in index_elements]
    set_map = {c: values[c] for c in cols}
    where = _and_eq(table, index_elements, values)

    if set_map:
        res = conn.execute(_update(table).where(where).values(**set_map))
        if (res.rowcount or 0) > 0:
            return
    else:
        exists = conn.execute(_select(literal(1)).select_from(table).where(where))
        if exists.fetchone() is not None:
            return
    try:
        conn.execute(_insert(table).values(**values))
    except IntegrityError:
        if set_map:
            res = conn.execute(_update(table).where(where).values(**set_map))
            if (res.rowcount or 0) > 0:
                return
        raise
