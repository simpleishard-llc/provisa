# Copyright (c) 2026 Kenneth Stott
# Canary: fcfc00fc-7808-4e8b-81c9-552049dbe3a8
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The one write face for landing a data source into the materialization store (REQ-848, REQ-932).

Every site that LANDS source rows into the store goes through ``land`` here — never through a
federation-engine connection. The engine only READS the landed replica (attach / external link);
it is never on the write path, so a read-only engine (Databricks/Snowflake external-linking live
Iceberg, or any engine attaching a separate store) is fully supported.

The write face is a single abstraction. Today its one branch is SQLAlchemy Core (``StoreConn`` over
``provisa.core.database.Connection``), which lands into any relational store dialect. Future
platform branches (e.g. a pyiceberg writer for an Iceberg store) slot in behind ``land`` by store
backend, without changing any caller. The landing SHAPE (replace / append / CDC) is chosen from the
effective change_signal (REQ-932) inside this one place.
"""

from __future__ import annotations

import logging
import threading
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from sqlalchemy.exc import DBAPIError
from sqlalchemy.schema import CreateTable, DropTable

from provisa.core.change_signal import APPEND, select_landing_shape
from provisa.core.schema_create import create_schema
from provisa.federation.replica_decimals import reflected_resized, sizes_checked
from provisa.federation.replica_guard import require_store_replica_table
from provisa.federation.materialize_exec import (
    LAND_BATCH_ROWS,
    _keys_in,
    apply_persistence,
    build_table,
    land_append,
    land_replace,
)


log = logging.getLogger(__name__)


def _qualified(schema: str, table: str) -> str:
    return f"{schema}.{table}" if schema else table


if TYPE_CHECKING:
    from collections.abc import AsyncGenerator


@asynccontextmanager
async def store_connection(dsn: str) -> AsyncGenerator[Any]:
    """A SQLAlchemy ``Connection`` (the ``StoreConn`` write face) to the relational store ``dsn``.

    Built per landing (landing is on-demand, not hot) and disposed after. This and
    :func:`shared_store_connection` (the row cache's hot keyed path) are the places a
    server-relational store connection for writing is opened; the federation engine never opens one
    for writes. An embedded DuckDB store is written differently — through the engine's own connection,
    since DuckDB is single-writer per file (see ``store_connection.land_duckdb_native``, REQ-989)."""
    from provisa.core.database import Database, create_engine_from_url

    engine = create_engine_from_url(dsn, pool_size=1)
    try:
        async with Database(engine, name="materialize").acquire() as conn:
            yield conn
    finally:
        engine.dispose()


async def store_rows(conn: Any, tree: Any, values: list[Any]) -> list[Any]:
    """The rows ``tree`` answers on the store connection ``conn``, its ``$1``... bound to
    ``values`` (REQ-913: written once, for the store's own dialect)."""
    from provisa.transpiler.bind_style import DIALECT
    from provisa.transpiler.transpile import Lowered

    dialect = "postgres" if conn.capabilities.dialect == "postgresql" else conn.capabilities.dialect
    return await conn.fetch(Lowered(tree, dialect).bound(DIALECT, values).text, *values)


async def remove_keys(
    conn: Any, table: Any, pk_columns: list[str], keys: list[tuple[Any, ...]]
) -> None:
    """Delete the rows of ``table`` holding ``keys`` (REQ-926), a batch a statement."""
    rows = [dict(zip(pk_columns, key, strict=True)) for key in keys]
    for start in range(0, len(rows), LAND_BATCH_ROWS):
        batch = rows[start : start + LAND_BATCH_ROWS]
        await conn.execute_core(table.delete().where(_keys_in(table, pk_columns, batch)))


# One pooled store handle per DSN for this process, for the row cache's keyed path: it reads the
# store on every cold key read (ensure, read, re-check under the row lock, land, tombstone), and an
# engine built and disposed per step opened a new server connection for each. Shared by every org
# and request thread of the process (its pool is thread-safe); closed at shutdown by
# :func:`dispose_shared_stores`.
@dataclass
class SharedStore:
    """A store's pooled ``Database`` and the row-cache tables ensured through it.

    ``ensured`` maps (schema, table) to the column signature the table was ensured for and its
    ``Table`` (``query_residency._ensure_row_cache_table``). It is held with the pool so a store
    handle closed at shutdown takes its record with it: the next process life ensures afresh."""

    db: Any
    ensured: dict[tuple[str, str], tuple[Any, Any]] = field(default_factory=dict)


_shared: dict[str, SharedStore] = {}
_shared_lock = threading.Lock()


def shared_store(dsn: str) -> SharedStore:
    """The process's pooled handle over the relational store ``dsn``, built on first use.

    An embedded DuckDB store is refused: it is single-writer per file and written through the
    engine's own connection (REQ-989); a pooled connection kept here would hold its file."""
    from sqlalchemy import make_url

    from provisa.core.database import Database, create_engine_from_url, hold_login

    if make_url(dsn).get_backend_name() == "duckdb":
        raise ValueError(
            # REQ-989: an embedded DuckDB store has one writer, the engine's own connection.
            "a DuckDB store is written through the engine's own connection, "
            "never through a pooled store handle"
        )
    with _shared_lock:
        store = _shared.get(dsn)
        if store is None:
            store = SharedStore(Database(create_engine_from_url(dsn), name="materialize"))
            _shared[dsn] = store
    hold_login(store.db.engine)  # REQ-2087: in the text of each org whose store it is
    return store


@asynccontextmanager
async def shared_store_connection(dsn: str) -> AsyncGenerator[Any]:
    """A connection (the ``StoreConn`` write face) checked out of :func:`shared_store`'s pool."""
    async with shared_store(dsn).db.acquire() as conn:
        yield conn


def forget_ensured(schema: str, table: str) -> None:
    """Forget the row-cache table ``schema.table`` in every pooled store handle: Provisa itself just
    dropped, recreated or altered the table at that address (a reconcile, a replica swap or drop),
    so the next keyed read ensures it again instead of trusting a record of the table it replaced.
    The address is a replica address, unique to one org's store, so forgetting it in a store that
    never held it changes nothing."""
    with _shared_lock:
        held = list(_shared.values())
    for store in held:
        store.ensured.pop((schema, table), None)


# What a statement against a table that is not there, or lacks a column it names, raises, per
# driver: the SQLSTATE (PostgreSQL 42P01/42703; ODBC and MySQL 42S02/42S22), MySQL's error number
# (1146 no such table, 1054 unknown column), or SQLite's message, which carries no code.
_MISSING_SQLSTATES = frozenset({"42P01", "42703", "42S02", "42S22"})
_MISSING_MYSQL_ERRNOS = frozenset({1146, 1054})
_MISSING_SQLITE_MESSAGES = ("no such table", "no such column", "has no column named")


def missing_table_or_column(exc: DBAPIError, dialect: str) -> bool:
    """Whether ``exc``, raised by a store of SQLAlchemy dialect ``dialect``, says the table it ran
    against, or a column it named, does not exist."""
    orig = exc.orig
    if (getattr(orig, "sqlstate", None) or getattr(orig, "pgcode", None)) in _MISSING_SQLSTATES:
        return True
    args = getattr(orig, "args", ())
    first = args[0] if args else None
    if first in _MISSING_SQLSTATES or first in _MISSING_MYSQL_ERRNOS:
        return True
    return dialect == "sqlite" and any(m in str(orig) for m in _MISSING_SQLITE_MESSAGES)


def dispose_shared_stores() -> None:
    """Close every pooled store handle this process opened (its shutdown)."""
    with _shared_lock:
        held = list(_shared.values())
        _shared.clear()
    for store in held:
        store.db.engine.dispose()


async def table_exists(store_dsn: str, *, schema: str, table: str) -> bool:
    """Whether the store ``store_dsn`` holds ``schema.table``, read from its own catalog through
    the store's connection: absent is False, a store that cannot be read raises."""
    async with store_connection(store_dsn) as conn:
        return await conn.has_table(table, schema)


async def ensure_table(
    store_dsn: str,
    *,
    schema: str,
    table: str,
    columns: list[tuple[str, str]],
    pk_columns: list[str] | None = None,
) -> str:
    """Eagerly CREATE the (empty) landing table if absent — the DDL half of landing, split from the
    DML so the catalog is complete at startup and the engine attaches an already-existing table.

    Idempotent (``CREATE TABLE IF NOT EXISTS`` + schema-if-absent); never drops or writes rows. Only
    for LANDED sources — a live source is attached live, not pre-created. Returns the qualified name.
    The engine is never the writer — this opens the store's own connection."""
    tbl = build_table(schema, table, columns, tuple(pk_columns or ()))
    async with store_connection(store_dsn) as conn:
        if schema:
            await create_schema(conn, schema)
        await require_store_replica_table(conn, schema, table, action="create the replica at")
        await conn.execute_core(CreateTable(tbl, if_not_exists=True))
    return _qualified(schema, table)


async def reconcile_table(
    store_dsn: str,
    *,
    schema: str,
    table: str,
    columns: list[tuple[str, str]],
    pk_columns: list[str] | None = None,
    key_after_landing: bool = False,
) -> str:
    """Converge the store's landing table to the config schema (REQ-846) — a reconcile, not a blind
    create, so the store SURVIVES a restart:

    - absent            -> create.
    - schema matches     -> KEEP (landed data intact — the restart case).
    - schema drifted      -> RECREATE (drop+create; a table/engine config change is authoritative,
      landed data is re-landed on the next refresh).

    ``key_after_landing``: the table is a replica, built with no key and keyed once it has landed
    (REQ-2015, ``replica_target.PostgresIndexer``), so a replica with the columns and no key yet
    is kept: dropping it would empty a landed replica its record still calls built.

    Drift is a change to the column SET/order or the PRIMARY KEY vs config (design-driven). Upstream *source* drift
    (the live source's schema moving) is a separate land-time concern (best-effort name-map). Returns
    ``created`` | ``kept`` | ``recreated``. The engine is never the writer."""
    want = [name for name, _ in columns]
    tbl = build_table(schema, table, columns, tuple(pk_columns or ()))
    async with store_connection(store_dsn) as conn:
        if schema:
            await create_schema(conn, schema)
        from sqlalchemy.exc import NoSuchTableError

        await require_store_replica_table(conn, schema, table, action="reconcile the replica at")
        try:
            existing = await conn.reflect_columns(table, schema or None)
        except NoSuchTableError:
            existing = []  # not yet created → treat as absent
        have = [c["column_name"] for c in existing]
        if not have:
            await conn.execute_core(CreateTable(tbl))
            forget_ensured(schema, table)  # a row-cache record of a table dropped since
            return "created"
        # REQ-1651: the declared key is part of the shape. A table created before its key was
        # resolved kept PRIMARY KEY-less for good (and one created under a wrong key kept the wrong
        # one) because only the column list was compared.
        have_pk = [c["column_name"] for c in existing if c["is_primary_key"]]
        # REQ-826: a decimal held at another size than the one declared is drift: the rows were
        # rounded to it.
        changed = (
            await conn.run_sync(lambda raw: reflected_resized(raw, schema or None, table, columns))
            if sizes_checked(columns)
            else []
        )
        if changed:
            log.warning("store table %s.%s holds %s at another size", schema, table, changed)
        have_shape = have == want and not changed
        if have_shape and sorted(have_pk) == sorted(pk_columns or ()):
            return "kept"
        if have_shape and key_after_landing and not have_pk:
            return "kept"  # its key is built after it lands (REQ-2015)
        log.warning(
            "store table %s.%s re-created, its rows dropped: columns %s, key %s; declared "
            "columns %s, key %s",
            schema,
            table,
            have,
            sorted(have_pk),
            want,
            sorted(pk_columns or ()),
        )
        # A landing table this old can have picked up a dependent object over its lifetime (a FK
        # from another landed table, a view) that a plain DROP refuses ("... because other objects
        # depend on it") — verified live via a real DependentObjectsStillExistError reconciling
        # pet_store.pets. The table and everything hanging off it are about to be recreated from
        # the registered shape anyway ("landed data is re-landed on the next refresh" above), so
        # cascading the drop is the correct move here, not a workaround: nothing downstream can
        # still be valid against a table whose own shape just changed. Postgres is the only proven
        # store dialect (materialize_stores' own docstring) and the only one CASCADE is applied
        # for; other dialects keep the plain DROP behavior unchanged.
        if conn.capabilities.dialect == "postgresql":
            from provisa.federation.sql_nodes import drop_table, table as table_node

            # REQ-913: the drop is a SQLGlot tree, its names identifier nodes, written for PG.
            cascade = drop_table(table_node(schema, table), cascade=True)
            await conn.execute(cascade.sql("postgres"))
        else:
            await conn.execute_core(DropTable(tbl, if_exists=True))
        await conn.execute_core(CreateTable(tbl))
        forget_ensured(schema, table)  # the row cache ensures the recreated table again
        return "recreated"


async def persist_land(
    store_dsn: str,
    *,
    schema: str,
    table: str,
    columns: list[tuple[str, str]],
    rows: list[dict],
    persist: str,
    pk_columns: list[str] | None = None,
    match_floor: float = 0.0,
) -> str:
    """Land an MV's recomputed ``rows`` into its OWN store table under the declared PERSISTENCE
    outcome (REQ-965: replace / append / upsert), through the write face. This is the persistence
    axis ONLY — decoupled from the downstream emit set (the caller emits those events separately).

    ``persist`` is validated in ``apply_persistence``; an invalid outcome, or ``upsert`` without a
    PK, raises (never a silent replace). ``match_floor`` guards upstream source drift. Returns the
    qualified landed name. The engine is never the writer — this opens the store's own connection."""
    check_source_drift(columns, rows, match_floor=match_floor)
    tbl = build_table(schema, table, columns, tuple(pk_columns or ()))
    async with store_connection(store_dsn) as conn:
        if schema:
            await create_schema(conn, schema)
        await require_store_replica_table(conn, schema, table, action="write the replica")
        return await apply_persistence(
            conn, tbl, rows, persist=persist, pk_columns=list(pk_columns or ())
        )


async def reconcile_mv_schema(
    store_dsn: str,
    *,
    schema: str,
    table: str,
    sql: str,
    input_schemas: dict[str, dict[str, str]],
    pk_columns: list[str] | None = None,
    dialect: str = "postgres",
) -> tuple[str, list[tuple[str, str]]]:
    """REQ-970: DERIVE a derived node's store-table schema from its SQL SELECT (output column
    names + types via SQLGlot type inference over the input schemas), then converge the store table
    to it through the EXISTING ``reconcile_table`` machinery (REQ-846) — created when absent, KEPT
    when the shape matches, RECREATED (drop + reland on next fire) when the SELECT drifts the output
    schema. The structural contrast with a replica, whose schema comes from its source (REQ-846).

    A PK, required for persist=upsert / emit=delta (REQ-965), is the operator-declared ``pk_columns``
    or inferred from an unambiguous GROUP BY. An undeterminable output schema raises (never a silent
    empty/mangled table). Returns ``(reconcile_status, derived_columns)``."""
    from provisa.events.lineage import derive_output_schema, infer_pk

    columns = derive_output_schema(sql, input_schemas, dialect=dialect)
    pk = list(pk_columns) if pk_columns else infer_pk(sql, dialect=dialect)
    status = await reconcile_table(
        store_dsn, schema=schema, table=table, columns=columns, pk_columns=pk or None
    )
    return status, columns


def check_source_drift(
    columns: list[tuple[str, str]], rows: list[dict], *, match_floor: float = 0.0
) -> float:
    """Source-drift guard (REQ-932): the incoming ``rows`` are mapped to the target ``columns`` by
    NAME — matched columns land, unmatched target columns are NULL, extra incoming keys are dropped
    (best-effort). If the fraction of target columns present in the incoming data is ``<= match_floor``
    the source has drifted beyond recognition; raise rather than land a mangled table (the caller
    turns this into an ``error`` event). ``match_floor=0.0`` fails only at 0% overlap. Returns the
    match ratio."""
    if not rows:
        return 1.0
    target = {name for name, _ in columns}
    if not target:
        return 1.0
    incoming: set[str] = set().union(*(r.keys() for r in rows))
    ratio = len(target & incoming) / len(target)
    if ratio <= match_floor:
        raise ValueError(
            f"source drift: {len(target & incoming)}/{len(target)} target columns present in the "
            f"incoming data ({ratio:.0%} <= floor {match_floor:.0%}) — refusing to land a mangled "
            f"table; expected {sorted(target)}, got {sorted(incoming)}"
        )
    return ratio


async def land(
    store_dsn: str,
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
    """Land ``rows`` into ``schema.table`` of the materialization store, through the write face.

    ``shape`` (REQ-982) is the authoritative landing shape when the caller resolved it from a
    ``probe_type`` (the event loop). When None, the shape is derived from ``change_signal`` (REQ-932):
    a poll signal with a watermark AMENDS (append the watermark-filtered delta); every other batch is
    a full REPLACE. Hard-delete CDC is the separate streaming path (subscriptions.cdc_landing).
    ``match_floor`` guards against upstream source drift — below it the land is refused (see
    ``check_source_drift``). Returns the qualified landed name. The engine is never the writer — this
    opens the store's own connection."""
    # REQ-1047: the second write seam the storage allowance is enforced at. Landing accumulates on
    # the operator's disk exactly as a materialized view does — an org that hit its ceiling by
    # landing sources rather than by materializing has the same effect on the bill and gets the
    # same rejection. Raises before the connection is opened, so nothing is half-written.
    from provisa.core.request_context import current_org
    from provisa.storage.quota import require_storage_headroom

    org_id = current_org.get()
    if org_id is not None:
        await require_storage_headroom(org_id, operation=f"landing {schema}.{table}")

    check_source_drift(columns, rows, match_floor=match_floor)
    shape = shape if shape is not None else select_landing_shape(change_signal, watermark_column)
    tbl = build_table(schema, table, columns, tuple(pk_columns or ()))
    async with store_connection(store_dsn) as conn:
        if schema:
            await create_schema(conn, schema)
        await require_store_replica_table(conn, schema, table, action="write the replica")
        if shape == APPEND:
            # REQ-926: with no key an edited row would stand beside its old copy for good.
            if not pk_columns:
                raise ValueError(
                    f"{_qualified(schema, table)} has no primary key: its copy is replaced whole, "
                    "never appended to"
                )
            # REQ-960: pass the key so the append is an idempotent upsert-by-key, not a blind append.
            return await land_append(conn, tbl, rows, pk_columns=tuple(pk_columns))
        return await land_replace(conn, tbl, rows)  # REPLACE, or a push signal's snapshot seed
