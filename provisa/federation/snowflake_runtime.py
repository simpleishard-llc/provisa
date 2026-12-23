# Copyright (c) 2026 Kenneth Stott
# Canary: f8f06265-ffa4-4eb9-9e3c-50bb00206eb4
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""SnowflakeFederationRuntime — Snowflake promoted from source-only to a first-class engine (REQ-988).

A self-only MPP warehouse: every source LANDs into Snowflake (no in-place attach — ``attach_source``
is a no-op), and governed physical SQL runs against it via snowflake-connector-python. Snowflake has
native Arrow support (``fetch_arrow_all`` / ``fetch_arrow_batches``), so the read transport is Arrow
end-to-end — ``run_arrow``/``run_arrow_stream`` deliver ``pyarrow`` without Python row materialization,
surfaced through the Provisa Arrow Flight server. Conforms to the NativeEngineBackend runtime protocol.

The snowflake-connector driver is imported lazily (inside ``__init__``) so this module — and the engine
registry that references it — imports even where the driver is not installed (REQ-988: the engine is
selectable/declarable; a live connection requires the driver + a Snowflake account).
"""

from __future__ import annotations

import contextlib
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

import pyarrow as pa
import sqlglot.expressions as exp

from provisa.federation.land_guard import LandGuard
from provisa.executor.drivers.snowflake import run_cancellable
from provisa.executor.result import QueryResult
from provisa.executor.result import ResultStream
from provisa.federation.runtime_support import (
    close_cursor,
    open_cursor,
    run_async_materialized,
    stream_rows_from_arrow,
)


def _arrow_result(cur: Any) -> bool:
    """Whether the statement just executed produced an Arrow result set. A DDL or SHOW statement
    (``CREATE SCHEMA``, the MV refresh's first statement) comes back in the connector's JSON
    format, and ``fetch_arrow_all``/``fetch_arrow_batches`` then raise ``NotSupportedError`` with
    no message ("Unknown error"), confirmed live. The connector records the format on the cursor
    and exposes nothing public for it."""
    return getattr(cur, "_query_result_format", "arrow") == "arrow"


def _status_table(cur: Any) -> Any:
    """A JSON-format result (a DDL's ``status`` row, a SHOW's rows) as a ``pyarrow.Table``."""
    names = [d[0] for d in (cur.description or [])]
    rows = cur.fetchall() or []
    return pa.table({name: [row[i] for row in rows] for i, name in enumerate(names)})


def _empty_table(cur: Any) -> Any:
    """A zero-row result as a ``pyarrow.Table`` of its columns' types, read from the cursor's
    description: the connector yields no batch to take them from. Typed ``null``, every column of a
    view's stored table, created from a zero-row read of the view's SQL, was text (confirmed live)."""
    from snowflake.connector.constants import FIELD_ID_TO_NAME

    fixed = {
        "REAL": pa.float64(),
        "TEXT": pa.string(),
        "DATE": pa.date32(),
        "TIMESTAMP": pa.timestamp("ns"),
        "TIMESTAMP_NTZ": pa.timestamp("ns"),
        "TIMESTAMP_LTZ": pa.timestamp("ns", tz="UTC"),
        "TIMESTAMP_TZ": pa.timestamp("ns", tz="UTC"),
        "VARIANT": pa.string(),
        "OBJECT": pa.string(),
        "ARRAY": pa.string(),
        "BINARY": pa.binary(),
        "TIME": pa.time64("ns"),
        "BOOLEAN": pa.bool_(),
    }

    def arrow_type(column: Any) -> Any:
        kind, precision, scale = FIELD_ID_TO_NAME[column[1]], column[4], column[5]
        if kind == "FIXED":
            return pa.decimal128(precision, scale) if scale else pa.int64()
        # A kind whose Arrow type its name does not give (a VECTOR's element) stays untyped.
        return fixed.get(kind, pa.null())

    return pa.schema([(c[0], arrow_type(c)) for c in cur.description or []]).empty_table()


class SnowflakeFederationRuntime:  # REQ-825, REQ-840, REQ-988
    def __init__(self, *, url: str) -> None:
        # snowflake://<user>:<pass>@<account>/<database>/<schema>?warehouse=<WH>&role=<ROLE>
        u = urlparse(url)
        if not u.hostname or not u.username:
            raise ValueError(
                "snowflake engine URL requires account host and user "
                "(snowflake://user:pass@account/db/schema?warehouse=WH)"
            )
        q = parse_qs(u.query)
        path_parts = [p for p in (u.path or "").split("/") if p]
        self._database = path_parts[0] if path_parts else None
        self._schema = path_parts[1] if len(path_parts) > 1 else None
        import snowflake.connector as sf

        self._engine: Any = None
        self._url = url  # the store DSN too: the landing database lives in this account
        # urlparse does not percent-decode components; a DSN must encode reserved
        # characters (e.g. '#', '@', '/', ':') in credentials, so unquote them back
        # before handing them to the connector.
        self._conn = sf.connect(
            account=u.hostname,
            user=unquote(u.username),
            password=unquote(u.password) if u.password else "",
            database=self._database,
            schema=self._schema,
            warehouse=q.get("warehouse", [None])[0],
            role=q.get("role", [None])[0],
        )
        # One store connection, so one write on it at a time (two lands interleaving on it was a
        # confirmed regression). A lock serializes it, and each write runs on the thread that asked
        # for it — a read-triggered land stays on its request's thread (REQ-1882), where a
        # one-worker pool took it off.
        self._land_guard = LandGuard("Snowflake store connection")

    def _engine_for(self) -> Any:
        if self._engine is None:
            from provisa.federation.engine import build_snowflake_engine

            self._engine = build_snowflake_engine()
        return self._engine

    def _phys_parts(self, source: Any) -> tuple[str, str, str]:
        """(database, schema, table) — the governed physical name. Snowflake is a SINGLE
        fixed-catalog engine (REQ-1730, ``engine.fixed_catalog_for`` — snowflake is not in
        ``_PER_SOURCE_CATALOG_ENGINES``), so the compiler pins EVERY source's catalog to the one
        landing database (``ensure_materialize_attached()``), never a per-source one — matching
        ``BigQueryFederationRuntime._phys_parts``'s own use of ``self._project`` for the identical
        reason. A stale per-source catalog here (``_to_catalog_name(source.id)``, predating that
        model) built the replica's view in a database the compiled query never
        looks in: reconcile succeeded (the view existed) but every query saw "schema does not
        exist" because it was addressing a DIFFERENT database entirely. Verified live (REQ-1730
        engine-swap harness, 2026-09-20): the first-ever live mongodb -> snowflake run."""
        return self.ensure_materialize_attached(), source.schema_name, source.table_name

    # -- source exposure -------------------------------------------------------

    def attach_source(self, source: Any) -> None:
        """Object/lake sources on cloud storage attach as a ZERO-COPY external table over an external
        stage (an ``ATTACH_R`` SCAN — REQ-988): INSTALL the stage (with the source's credentials),
        create the external table at the compiler's physical name, and VALIDATE (read a row) so bad
        credentials / an unreachable object fail loud at attach time. Every other source LANDs, so
        attach is a no-op for it. NOTE: not live-verified (no Snowflake account available)."""
        from provisa.federation.connector_base import LIVE_IN_PLACE

        entry = self._engine_for().resolve(source)
        if (
            entry.mechanism not in LIVE_IN_PLACE
        ):  # attach only what the engine reads in place (REQ-951)
            return None
        from provisa.federation.snowflake_connectors import stage_and_external_table_ddl

        database, schema, table = self._phys_parts(source)
        from provisa.federation.replica_guard import refuse_live_in_write_surface

        refuse_live_in_write_surface(schema, table)  # REQ-1912
        stage = f"provisa_stg_{table}"
        cur = open_cursor(self._conn)
        try:
            for stmt in stage_and_external_table_ddl(database, schema, table, stage, entry.details):
                cur.execute(stmt)
        finally:
            close_cursor(cur)
        return None

    def detach_source(self, source: Any) -> None:
        """Remove the live external table of ``source``'s table, when the engine read it in place.
        Called when the table's reads move to its replica (REQ-1912). A source that was never
        attached in place has nothing to remove."""
        from provisa.federation.connector_base import LIVE_IN_PLACE
        from provisa.federation.snowflake_store import qualified

        if self._engine_for().resolve(source).mechanism not in LIVE_IN_PLACE:
            return
        cur = open_cursor(self._conn)
        try:
            # REQ-913: writer, SQLGlot has no DROP EXTERNAL TABLE node; the name is quoted.
            cur.execute("DROP EXTERNAL TABLE IF EXISTS " + qualified(self._phys_parts(source)))
        finally:
            close_cursor(cur)

    # -- materialization store -------------------------------------------------

    def ensure_materialize_attached(self) -> str:
        """The store IS the warehouse; landed/cache tables live in its database directly.

        A DSN without a database segment relies on the session's default database
        (set by the connecting user/role in Snowflake) rather than a literal from
        the URL, so read it back from the live connection instead of defaulting
        to an empty string, which produced unquoted-empty-identifier DDL."""
        if self._database:
            return self._database
        cur = open_cursor(self._conn)
        try:
            cur.execute("SELECT CURRENT_DATABASE()")
            row = cur.fetchone()
        finally:
            close_cursor(cur)
        if not row or not row[0]:
            raise RuntimeError(
                "Snowflake session has no default database; specify one in the "
                "engine URL (snowflake://user:pass@account/db/schema?warehouse=WH)"
            )
        self._database = row[0]
        return self._database

    def mv_store_schema(self, org_id: str) -> str:
        """MVs materialize into an org-scoped cache schema inside the landing database (REQ-1623:
        scoped to the environment being served)."""
        from provisa.core.environments import active_org_schema

        return active_org_schema(org_id, "_mv_cache")

    # -- landing terminal (REQ-1637, REQ-1653) ---------------------------------

    async def reconcile_replica(
        self,
        *,
        schema: str,
        table: str,
        columns: list[tuple[str, str]],
        pk_columns: list[str] | None = None,
    ) -> str:
        """Eager reconcile (boot / registration): converge the replica ``schema.table`` of the
        landing database to ``columns`` + ``pk_columns`` (DDL only, no data). ``schema`` is the
        replicas schema (REQ-1912). Returns the reconcile outcome."""

        from provisa.federation.snowflake_store import reconcile_snowflake_native

        parts = (self.ensure_materialize_attached(), schema, table)

        def _run() -> str:
            cur = open_cursor(self._conn)
            try:
                return reconcile_snowflake_native(
                    cur, parts=parts, columns=columns, pk_columns=pk_columns
                )
            finally:
                close_cursor(cur)

        return await self._land_guard.run(_run)

    async def publish_replica_view(
        self, *, view_schema: str, view_table: str, schema: str, table: str, replace: bool
    ) -> None:
        """Publish the SECURE VIEW ``view_schema.view_table`` over the replica ``schema.table``,
        both in the landing database. It is the object the catalog export shares and tags
        (REQ-1070, REQ-1652). ``view_schema`` is the export schema (REQ-1912): the view is not at
        the table's registered address, and Provisa's own reads do not use it — they address the
        replica. ``replace``: the replica was recreated."""

        from provisa.federation.snowflake_store import expose_view

        database = self.ensure_materialize_attached()
        replica = (database, schema, table)
        view = (database, view_schema, view_table)

        def _run() -> None:
            cur = open_cursor(self._conn)
            try:
                expose_view(cur, view=view, replica=replica, replace=replace)
            finally:
                close_cursor(cur)

        await self._land_guard.run(_run)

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
        """Land ``rows`` into the replica ``schema.table`` of the landing database (the per-fire
        refresh path; the replica's DDL is ``reconcile_replica``'s)."""

        from provisa.core.change_signal import select_landing_shape
        from provisa.federation.snowflake_store import land_snowflake_native

        del match_floor
        parts = (self.ensure_materialize_attached(), schema, table)
        landing_shape = shape or select_landing_shape(change_signal, watermark_column)

        def _run() -> str:
            cur = open_cursor(self._conn)
            try:
                return land_snowflake_native(
                    cur,
                    parts=parts,
                    columns=columns,
                    rows=rows,
                    shape=landing_shape,
                    pk_columns=pk_columns,
                )
            finally:
                close_cursor(cur)

        return await self._land_guard.run(_run)

    async def landed_table_exists(self, *, schema: str, table: str) -> bool:
        """Whether the replica ``schema.table`` of the landing database exists, from the
        database's own catalog (``snowflake_store.object_exists``). Absent is False; a catalog
        that cannot be read raises."""
        from provisa.federation.snowflake_store import object_exists

        parts = (self.ensure_materialize_attached(), schema, table)

        def _run() -> bool:
            cur = open_cursor(self._conn)
            try:
                return object_exists(cur, parts)
            finally:
                close_cursor(cur)

        return await self._land_guard.run(_run)

    async def reconcile_landed_metadata(self, plan: Any) -> int:
        """Apply the landed model's keys and descriptions (REQ-1652, REQ-1654): PRIMARY/FOREIGN KEY
        constraints on the replicas, PRIMARY_KEY / FOREIGN_KEY column tags on their export views
        (at the address the plan carries for each), and the table/column COMMENTs on both."""

        from provisa.federation.landed_keys import plan_targets
        from provisa.federation.snowflake_store import reconcile_metadata_native

        landing_database = self.ensure_materialize_attached()
        targets = plan_targets(plan)

        def _run() -> int:
            cur = open_cursor(self._conn)
            try:
                return reconcile_metadata_native(
                    cur,
                    tags_database=landing_database,
                    targets=targets,
                    edges=plan.edges,
                    known_tags=plan.known_tags,
                )
            finally:
                close_cursor(cur)

        return await self._land_guard.run(_run)

    async def apply_cdc_events(
        self,
        *,
        schema: str,
        table: str,
        columns: list[tuple[str, str]],
        pk_columns: list[str],
        events: list,
    ) -> dict[str, Any]:
        """Apply a batch of change events (REQ-1733) to a landed table in one statement, so a view
        kept by its changes keeps one version of each batch (REQ-844)."""

        from provisa.federation.snowflake_store import apply_cdc_native

        parts = (self.ensure_materialize_attached(), schema, table)

        def _run() -> dict[str, Any]:
            cur = open_cursor(self._conn)
            try:
                return apply_cdc_native(
                    cur, parts=parts, columns=columns, pk_columns=pk_columns, events=events
                )
            finally:
                close_cursor(cur)

        return await self._land_guard.run(_run)

    # -- MV store (REQ-970, REQ-965) -------------------------------------------

    async def reconcile_mv_table(
        self,
        *,
        schema: str,
        table: str,
        columns: list[tuple[str, str]],
        pk_columns: list[str] | None = None,
    ) -> str:
        """Converge an MV's own store table in the landing database (REQ-970)."""

        from provisa.federation.snowflake_store import reconcile_snowflake_native

        parts = (self.ensure_materialize_attached(), schema, table)

        def _run() -> str:
            cur = open_cursor(self._conn)
            try:
                return reconcile_snowflake_native(
                    cur, parts=parts, columns=columns, pk_columns=pk_columns
                )
            finally:
                close_cursor(cur)

        return await self._land_guard.run(_run)

    async def persist_mv_table(
        self,
        *,
        schema: str,
        table: str,
        columns: list[tuple[str, str]],
        rows: list[dict],
        persist: str,
        pk_columns: list[str] | None = None,
        match_floor: float = 0.0,
    ) -> str:
        """Apply an MV's recomputed rows under its persistence outcome (REQ-965): replace, append,
        or upsert by key (MERGE)."""

        from provisa.events.outcomes import require_pk, validate_persist
        from provisa.federation.snowflake_store import (
            land_snowflake_native,
            merge_snowflake_native,
        )

        del match_floor
        validate_persist(persist)
        require_pk(persist, set(), pk_columns)
        parts = (self.ensure_materialize_attached(), schema, table)

        def _run() -> str:
            cur = open_cursor(self._conn)
            try:
                if persist == "upsert":
                    return merge_snowflake_native(
                        cur,
                        parts=parts,
                        columns=columns,
                        rows=rows,
                        pk_columns=list(pk_columns or ()),
                    )
                return land_snowflake_native(
                    cur,
                    parts=parts,
                    columns=columns,
                    rows=rows,
                    shape=persist,
                    pk_columns=pk_columns,
                )
            finally:
                close_cursor(cur)

        return await self._land_guard.run(_run)

    @property
    def connection(self):
        return self._conn

    @property
    def connection_lock(self) -> contextlib.AbstractContextManager[Any]:
        """The lock the API-result cache terminal (``NativeEngineBackend.isolated_sync``) holds on
        ``connection`` for its block: none, since run() holds no lock on ``connection`` either."""
        return contextlib.nullcontext()

    # -- execution -------------------------------------------------------------

    def run_sync(self, sql: str, params: dict[str, object] | None = None) -> ResultStream:
        """Execute SQL already in the Snowflake dialect (transpiled by the backend seam) and STREAM it.

        Built on the lazy ``fetch_arrow_batches`` terminal (``run_arrow_stream``) so the pgwire ENGINE
        route stays memory-bounded — no full ``QueryResult`` materialization (REQ-1217, Defect 3)."""
        schema, batches = self.run_arrow_stream(sql, params)
        return stream_rows_from_arrow(schema, batches)

    async def run(self, sql: str, params: dict[str, object] | None = None) -> QueryResult:
        return await run_async_materialized(self.run_sync, sql, params)

    # -- Arrow transport (REQ-988) ---------------------------------------------

    def run_arrow(self, sql: str, params: dict[str, object] | None = None) -> Any:
        """Execute Snowflake-dialect SQL and return a ``pyarrow.Table`` — Snowflake exports Arrow
        natively (``fetch_arrow_all``), so no Python rows are materialized for the Flight transport.
        An empty result set yields an empty table rather than ``None``."""
        cur = open_cursor(self._conn)
        try:
            run_cancellable(self._conn, cur, sql, params or None)
            if not _arrow_result(cur):
                return _status_table(cur)
            table = cur.fetch_arrow_all()
            if table is None:  # snowflake returns None for a zero-row result
                return _empty_table(cur)
            return table
        finally:
            close_cursor(cur)

    def run_arrow_stream(
        self, sql: str, params: dict[str, object] | None = None
    ) -> tuple[Any, Any]:
        """Execute Snowflake-dialect SQL and return ``(schema, batch_generator)`` for lazy
        record-batch streaming through the Flight server's GeneratorStream (REQ-988, REQ-1214).

        Truly lazy: Snowflake's ``fetch_arrow_batches`` pulls result chunks from the server on demand,
        so the full result never materializes — peak memory is bounded by one chunk. The private
        cursor closes when the generator drains or the consumer stops early. A zero-row result yields
        a stream of the columns, named and typed from the cursor description, and no rows."""
        cur = open_cursor(self._conn)
        try:
            run_cancellable(self._conn, cur, sql, params or None)
            if not _arrow_result(cur):
                table = _status_table(cur)
                close_cursor(cur)
                return table.schema, iter(table.to_batches())
            batch_iter = iter(cur.fetch_arrow_batches())
            first = next(batch_iter, None)
            if first is None:  # snowflake yields no batches for a zero-row result
                schema = _empty_table(cur).schema
                close_cursor(cur)
                return schema, iter(())
            schema = first.schema
        except BaseException:
            # A statement the deadline cut short, or one that failed: the cursor is closed here,
            # since no stream will ever own it (REQ-1905).
            close_cursor(cur)
            raise

        def _batches():
            try:
                yield from first.to_batches()
                for tbl in batch_iter:
                    yield from tbl.to_batches()
            finally:
                close_cursor(cur)

        return schema, _batches()

    def close(self) -> None:
        self._conn.close()


def snowflake_connector_available() -> bool:  # REQ-1867
    """Functional presence check for snowflake-connector-python (the connector owns the import)."""
    try:
        import snowflake.connector  # noqa: F401
    except ImportError:
        return False
    return True


def resolve_snowflake_iceberg_metadata_location(source: Any) -> str:  # REQ-1867
    """Resolve a Snowflake-managed Iceberg table's LIVE ``metadata_location`` via
    ``SYSTEM$GET_ICEBERG_TABLE_INFORMATION``, over its own snowflake-connector-python connection —
    ``account``/``warehouse``/``role`` come from ``source.federation_hints``, the same convention
    ``SnowflakeDriver`` (executor/drivers/snowflake.py) uses. Synchronous: the pg engine's
    ``Connector.details`` is a sync method, so this opens/queries/closes its own connection rather
    than reusing an async connection.
    """
    import json

    import snowflake.connector as sf

    hints = source.federation_hints
    account = hints.get("account") or source.host
    if not account:
        raise ValueError("snowflake source requires 'account' in federation_hints or host")
    table = hints.get("iceberg_table")
    if not table:
        raise ValueError(
            "snowflake iceberg source requires 'iceberg_table' (fully-qualified table name) "
            "in federation_hints"
        )
    conn = sf.connect(
        account=account,
        user=source.username,
        password=source.password,
        database=source.database or None,
        schema=hints.get("schema"),
        warehouse=hints.get("warehouse"),
        role=hints.get("role"),
    )
    try:
        cur = open_cursor(conn)
        try:
            info = exp.Anonymous(
                this="SYSTEM$GET_ICEBERG_TABLE_INFORMATION", expressions=[exp.Literal.string(table)]
            )
            cur.execute(exp.select(info).sql("snowflake"))
            row = cur.fetchone()
        finally:
            close_cursor(cur)
    finally:
        conn.close()
    if row is None:
        raise ValueError(f"SYSTEM$GET_ICEBERG_TABLE_INFORMATION('{table}') returned no row")
    info = json.loads(row[0])
    return info["metadataLocation"]


def driver_errors() -> tuple[tuple[type[BaseException], ...], tuple[type[BaseException], ...]]:
    """REQ-778: the Snowflake connector's own (PEP 249)."""
    import snowflake.connector.errors as sf

    from provisa.federation.dbapi_errors import dbapi_errors

    return dbapi_errors(sf)
