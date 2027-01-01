# Copyright (c) 2026 Kenneth Stott
# Canary: 6b1d9e42-8c3a-4f27-9a05-2d7e1b4c8f36
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Materialization LAND executor for a relational store (REQ-844, REQ-848, REQ-932).

Non-attachable sources (openapi/API, graphql_remote) cannot be referenced in place, so a
single-node engine LANDs them into a relational store it can then attach and federate. All three
landing shapes execute through the ``Connection`` abstraction (``provisa/core/database.py``) with
vanilla SQLAlchemy Core — no dialect-specific SQL here. Whatever relational backend the store is
(the reachable superset ``_RELATIONAL``: postgresql/mysql/mariadb/sqlite/duckdb/sqlserver/
singlestore), the same code path runs; the one dialect decision (upsert = UPDATE-then-INSERT)
lives inside ``Connection.upsert``.

Three landing shapes, selected by the table's change_signal + watermark_column (REQ-932,
``select_landing_shape``):
- REPLACE — ``land_replace`` — drop+create+insert; a full refresh (poll signal, no watermark).
- APPEND  — ``land_append``  — insert a watermark-filtered delta into the existing table.
- CDC     — ``apply_cdc``    — upsert (insert/update) and tombstone (delete) by PK, the only shape
  that carries hard deletes; fed by a Debezium/Kafka/native provider stream.
"""

from __future__ import annotations

import datetime
import hashlib
import json
from typing import Any, Protocol

from sqlalchemy import (
    JSON,
    NVARCHAR,
    Column,
    Date,
    DateTime,
    MetaData,
    Numeric,
    String,
    Table,
    Text,
    TypeDecorator,
    tuple_,
)
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.exc import DontWrapMixin
from sqlalchemy.sql.elements import quoted_name
from sqlalchemy.schema import CreateTable

from provisa.core.ir_types import to_sqlalchemy


class StoreConn(Protocol):
    """The materialization-store write face these ops need — the structural subset of
    ``provisa.core.database.Connection`` (which satisfies it): run a Core statement, upsert a row
    dialect-agnostically, and expose per-dialect capabilities. Structural so any conforming
    connection (or a test fake) works without importing the concrete class."""

    capabilities: Any

    async def execute_core(self, stmt: Any) -> Any: ...

    async def bulk_copy(self, table: Table, rows: list[dict]) -> int: ...

    async def upsert(self, table: Table, values: dict, *, index_elements: list[str]) -> None: ...

    def transaction(self) -> Any: ...

    async def advisory_xact_lock(self, key: int) -> None: ...


# The write face's IR → SQLAlchemy mapping is the canonical ir_types registry (REQ-846): one
# engine-independent vocabulary, so the fed engine is never the type authority. ``_sa_type`` is the
# store-DDL side of that hub; it raises on an unknown type (never a silent varchar widen).
_sa_type = to_sqlalchemy


class StoreDecimal(Numeric):
    """A decimal with a declared size, created at the size the store's dialect holds it at
    (REQ-826): a scale the dialect has no room for is refused by name
    (``replica_decimals.DecimalNotHeld``)."""


@compiles(StoreDecimal)
def _store_decimal(type_: StoreDecimal, compiler: Any, **kw: Any) -> str:
    from provisa.federation.replica_decimals import held_size

    size = held_size((type_.precision, type_.scale), compiler.dialect.name)  # type: ignore[arg-type]
    return compiler.process(Numeric(*size), **kw)


class StoreDate(Date):
    """A date. openGauss reads the bare name ``DATE`` as ``timestamp(0)`` in a database of its A
    compatibility, the default, so a date read back as a midnight; its own date type is named in
    pg_catalog (REQ-2171)."""


@compiles(StoreDate, "opengauss")
def _opengauss_date(_type: StoreDate, _compiler: Any, **_kw: Any) -> str:
    return "pg_catalog.date"


class TextNotHeld(DontWrapMixin, ValueError):
    """A text value longer than the store's column holds."""

    def __init__(self, column: str, held: int, length: int) -> None:
        super().__init__(
            f"column {column!r} cannot be landed into SAP HANA: its text holds at most {held} "
            f"characters and a value has {length}; a value is never cut"
        )


class HanaText(TypeDecorator[str]):
    """Text in a SAP HANA store (REQ-2236): HANA compares no NCLOB, which its SQLAlchemy dialect
    makes an unbounded text, so the column is the NVARCHAR the engine's dialect reads text as
    (provisa/saphana/dialect.py). A longer value is refused by its column's name
    (:class:`TextNotHeld`) as it is bound, on every path that writes a row."""

    impl = NVARCHAR
    cache_ok = True

    def __init__(self, column: str, length: int) -> None:
        self.column, self.length = column, length
        super().__init__(length)

    def process_bind_param(self, value: str | None, dialect: Any) -> str | None:
        if isinstance(value, str):
            # HANA counts a character outside the Basic Multilingual Plane as two.
            length = len(value) + sum(char > "\uffff" for char in value)
            if length > self.length:
                raise TextNotHeld(self.column, self.length, length)
        return value


#: HANA's longest NVARCHAR, in characters.
_HANA_TEXT = 5000
#: The names a HANA store is given by: SQLAlchemy's dialect, and the engine's own
#: (``build_row_cache_table``'s callers name the backend's dialect).
_HANA = frozenset({"hana", "saphana"})


def _hana_type(column: str, generic: Any) -> Any:
    """``generic`` as a HANA store's column holds it: text, bounded or not, as :class:`HanaText`."""
    if generic is Text:
        return HanaText(column, _HANA_TEXT)
    if isinstance(generic, String) and generic.length is not None:
        return HanaText(column, generic.length)
    return generic


def _column_type(sql_type: str, *, indexed: bool) -> Any:
    """The SQLAlchemy type of a store column: a sized decimal as :class:`StoreDecimal`, a date as
    :class:`StoreDate`."""
    generic = _sa_type(sql_type, indexed=indexed)
    if generic is Date:
        return StoreDate()
    if isinstance(generic, Numeric) and generic.precision is not None:
        return StoreDecimal(generic.precision, generic.scale)
    return generic


def build_table(
    schema: str,
    table: str,
    columns: list[tuple[str, str]],
    pk_columns: tuple[str, ...] | list[str] = (),
    *,
    dialect_name: str | None = None,
) -> Table:
    """A Core ``Table`` for the landed relation on a fresh ``MetaData``. ``columns`` are
    (name, sql_type) pairs — the projected source result shape. ``pk_columns`` names the primary
    key (required for the CDC shape; empty for replace/append).

    A PRIMARY KEY column gets ``indexed=True`` (REQ-1730): an unbounded IR ``text`` column cannot
    be a key/index column on several dialects (verified live: SQL Server refused a
    ``VARCHAR(max)`` primary key) — ``to_sqlalchemy`` substitutes a bounded, config-driven
    ``String`` for exactly this case, the one place that substitution happens.

    ``dialect_name == "oracle"`` (REQ-1730) bounds EVERY text column, not just keyed ones: Oracle's
    CLOB (the physical rendering of an unbounded ``Text``) cannot be used as a comparison key in
    ANY context — ``ORDER BY``/``GROUP BY``/``DISTINCT``, not just an index/PK — verified live,
    2026-09-21: ``ORA-22848: cannot use CLOB type as comparison key`` ordering by a plain
    (non-PK) VARCHAR-sourced column. Every other dialect this hub lands into tolerates unbounded
    text in those contexts, so the restriction is scoped to Oracle alone rather than widening the
    PK-only bound for everyone. A SAP HANA store's text is :class:`HanaText`, for the same reason.

    Every identifier is wrapped ``quoted_name(..., quote=True)`` (REQ-1730/REQ-1633): a no-op for
    every lowercase-folding dialect this hub already lands into (Postgres/MySQL/MSSQL/…, where
    quoted-lowercase and unquoted-lowercase are the same physical name), but load-bearing for
    Oracle specifically — its dialect leaves a plain lowercase Python identifier UNQUOTED by
    default (verified live, REQ-1730: ``CreateTable`` compiled ``product_id`` bare), which Oracle
    then folds to uppercase at the physical level, while the compiled governed query
    (``stage2.py``'s ``_expand_star``) always quotes its column references — a materialized
    replica landed via this hub's default output a table Oracle-as-engine's own compiled queries
    could never resolve."""
    pk = set(pk_columns)
    bound_all = dialect_name == "oracle"

    def held(name: str, sql_type: str) -> Any:
        generic = _column_type(sql_type, indexed=bound_all or name in pk)
        return _hana_type(name, generic) if dialect_name in _HANA else generic

    cols = [
        Column(
            quoted_name(name, quote=True),
            held(name, sql_type),
            primary_key=name in pk,
            # The table carries the source's own key values: the store never generates one. Left
            # to its default, an integer key becomes AUTO_INCREMENT on MySQL/MariaDB, which
            # stores a key of 0 as the next generated value.
            autoincrement=False,
        )
        for name, sql_type in columns
    ]
    return Table(
        quoted_name(table, quote=True),
        MetaData(),
        *cols,
        schema=quoted_name(schema, quote=True) if schema else None,
    )


def _json_columns(table: Table) -> frozenset[str]:
    """Names of the table's JSON-typed columns (REQ-980)."""
    return frozenset(c.name for c in table.columns if isinstance(c.type, JSON))


def _coerce_json_row(row: dict, json_cols: frozenset[str]) -> dict:
    """Parse JSON-column string values into Python objects before insert (REQ-980).

    The fed engine returns a JSON column as serialized TEXT; a SQLAlchemy JSON column re-serializes on
    bind, so a string value would be double-encoded (a JSON string of a JSON string). Parse it here so
    the store holds the object. A malformed JSON string is a real upstream error — it raises loud (no
    silent passthrough). ``None`` and already-parsed dict/list values pass through untouched."""
    if not json_cols:
        return row
    out = dict(row)
    for name in json_cols:
        val = out.get(name)
        if isinstance(val, str):
            out[name] = json.loads(val)  # loud on malformed JSON — upstream contract violation
    return out


def temporal_columns(columns: list[tuple[str, str]]) -> dict[str, str]:
    """Column name -> canonical IR type, restricted to the three temporal IR buckets (REQ-1730)."""
    from provisa.core.ir_types import to_ir

    out = {}
    for name, sql_type in columns:
        canonical = to_ir(sql_type)
        if canonical in ("timestamp", "timestamptz", "date", "time"):
            out[name] = canonical
    return out


def parsed_iso(text: str, column: str, ir_type: str) -> datetime.datetime:
    """The ISO-8601 ``text`` given for ``column`` of ``ir_type``. Text that is not is refused naming
    the column and the type and not the text, which can be of a row the reader's rules hide
    (REQ-2087)."""
    try:
        return datetime.datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        pass  # refused below, where Python's own error is no longer the context of the refusal
    raise ValueError(f"column {column!r} was given a value that is not of type {ir_type}")


def coerce_temporal_row(row: dict, temporal_cols: dict[str, str]) -> dict:
    """Parse ISO-8601 string values for DATE/TIME/TIMESTAMP columns into native Python objects
    before bind (REQ-1730): a source's own adapter hands back its native string form (e.g.
    Elasticsearch's ISO-8601-with-trailing-``Z``, ``"2025-03-01T09:15:00Z"``), which several DBAPI
    drivers cannot implicitly cast on a BOUND parameter — verified live: Oracle's python-oracledb
    raised ``ORA-01861: literal does not match format string``; pyodbc/mssql raised ``Invalid
    character value for cast specification`` (mirrors ``mssql_warehouse_runtime._coerce``, which
    predates this shared version). Postgres/MySQL accept the raw string on bind (their protocol
    casts text to the column's own type), so this is a no-op there in practice."""
    if not temporal_cols:
        return row
    import datetime

    out = dict(row)
    for name, canonical in temporal_cols.items():
        val = out.get(name)
        if isinstance(val, str):
            parsed = parsed_iso(val, name, canonical)
            if canonical == "date":
                out[name] = parsed.date()
            elif canonical == "time":
                out[name] = parsed.timetz() if parsed.tzinfo else parsed.time()
            elif canonical == "timestamptz" and parsed.tzinfo is None:
                # REQ-2050: an instant given with no zone is UTC.
                out[name] = parsed.replace(tzinfo=datetime.timezone.utc)
            else:
                out[name] = parsed
    return out


async def _bulk_insert(conn: StoreConn, table: Table, rows: list[dict]) -> None:
    """Insert ``rows`` through the store's columnar / bulk-COPY ingest path (REQ-990) — never a
    per-row loop. JSON columns are parsed to objects first (the store re-serializes on bind); the
    coerced rows are handed to ``conn.bulk_copy``, which picks PostgreSQL COPY or a single
    executemany INSERT from the dialect capability. Row-by-row INSERT is intentionally NOT a path
    here: every relational store supports one of the two bulk faces."""
    json_cols = _json_columns(table)
    await conn.bulk_copy(table, [_coerce_json_row(row, json_cols) for row in rows])


async def land_replace(conn: StoreConn, table: Table, rows: list[dict]) -> str:
    """REPLACE land: **DELETE + bulk INSERT** — a full refresh of the table's CONTENTS (REQ-932).

    Never DROPs the table: its existence/schema/grants are the reconcile controller's concern (a
    pre-created, restart-surviving, reconcile-managed table). Creates it only if absent (first land
    before reconcile ran), then deletes all rows and re-inserts via the bulk-COPY path (REQ-990) —
    so ``replace`` replaces contents, not the table."""
    await conn.execute_core(CreateTable(table, if_not_exists=True))
    await conn.execute_core(table.delete())
    await _bulk_insert(conn, table, rows)
    return _qualified(table)


async def land_append(
    conn: StoreConn, table: Table, rows: list[dict], *, pk_columns: tuple[str, ...] | list[str] = ()
) -> str:
    """APPEND land: add ``rows`` to an existing table without dropping it (REQ-932).

    ``rows`` are the already-watermark-filtered delta (``WHERE watermark > cursor`` upstream), so
    this only creates-if-absent and adds them (REQ-990) — no truncation. The caller advances the
    cursor.

    REQ-960 idempotency: when ``pk_columns`` is given, the add is an UPSERT BY KEY (never a blind
    append), so a re-run or a rare double-land after a mid-commit crash CONVERGES instead of doubling
    rows. Without a key there is no identity to upsert on — the keyless append stays a blind bulk
    insert, and its at-least-once idempotency is bounded by the watermark cursor (a per-event window
    key for the keyless case is deferred to REQ-958's window-boundary stamping)."""
    await conn.execute_core(CreateTable(table, if_not_exists=True))
    if pk_columns:
        json_cols = _json_columns(table)
        for row in rows:
            await conn.upsert(
                table, _coerce_json_row(dict(row), json_cols), index_elements=list(pk_columns)
            )
        return _qualified(table)
    await _bulk_insert(conn, table, rows)
    return _qualified(table)


async def apply_cdc(
    conn: StoreConn,
    table: Table,
    pk_columns: list[str],
    events: list,
    *,
    report_unchanged: bool = False,
) -> dict[str, Any]:
    """CDC land: apply change events to a landed table by primary key (REQ-932).

    insert/update → upsert (UPDATE-by-PK, else INSERT — dialect-agnostic via ``Connection.upsert``);
    delete → tombstone (``DELETE … WHERE pk``). ``events`` are ChangeEvent-like objects with
    ``.operation`` (insert|update|delete) and ``.row``. A primary key is REQUIRED — without it
    there is no identity to upsert or delete by.

    ``report_unchanged`` (REQ-1733): an upsert whose row the store already held, value for value
    -- read back before and after, as the store types it -- changed nothing; it is not counted,
    and its position in ``events`` is listed under ``unchanged``."""
    if not pk_columns:
        raise ValueError(
            f"CDC land into {_qualified(table)} requires primary key columns for upsert/delete"
        )
    await conn.execute_core(CreateTable(table, if_not_exists=True))

    json_cols = _json_columns(table)
    counts: dict[str, Any] = {"upsert": 0, "delete": 0, "unchanged": []}
    for position, ev in enumerate(events):
        if ev.operation.lower() == "delete":
            where = _pk_where(table, pk_columns, ev.row)
            await conn.execute_core(table.delete().where(where))
            counts["delete"] += 1
        else:  # insert / update → upsert
            row = _coerce_json_row(dict(ev.row), json_cols)
            held = await _held_row(conn, table, pk_columns, row) if report_unchanged else None
            await conn.upsert(table, row, index_elements=pk_columns)
            if held is not None and held == await _held_row(conn, table, pk_columns, row):
                counts["unchanged"].append(position)
            else:
                counts["upsert"] += 1
    return counts


async def _held_row(conn: StoreConn, table: Table, pk_columns: list[str], row: dict) -> Any:
    """The row the store holds under ``row``'s key, as the store types it; None when none."""
    from sqlalchemy import select

    found = (
        await conn.execute_core(select(table).where(_pk_where(table, pk_columns, row)))
    ).first()
    return tuple(found) if found is not None else None


class _UpsertEvent:
    """A synthetic CDC insert/update event wrapping one recomputed MV row (REQ-965 persist=upsert).

    An MV recompute yields the full current state as plain rows (no operation tag), so persist=upsert
    routes them through ``apply_cdc`` as all-upsert events — maintaining the store table by PK without
    accumulating (append) or rewriting (replace). Hard deletes are NOT synthesizable from a
    current-state recompute (no tombstones), so this is upsert-only; a CDC input stream carries its
    own delete events straight to ``apply_cdc``."""

    __slots__ = ("operation", "row")

    def __init__(self, row: dict) -> None:
        self.operation = "upsert"
        self.row = row


async def apply_persistence(
    conn: StoreConn,
    table: Table,
    rows: list[dict],
    *,
    persist: str,
    pk_columns: list[str] | None = None,
) -> str:
    """Apply a recomputed MV result to its OWN store table under the declared PERSISTENCE outcome
    (REQ-965) — the single persistence axis, independent of the emit set:

    - ``replace`` -> ``land_replace`` (delete + bulk insert; a full current-state refresh).
    - ``append``  -> ``land_append``  (accumulate the batch; upsert-by-key when a PK is given).
    - ``upsert``  -> ``apply_cdc``    (maintain by PK; rows wrapped as all-upsert CDC events).

    An invalid persistence value, or ``upsert`` without a PK, is an EXPLICIT error (never a silent
    downgrade to replace). Returns the qualified store-table name."""
    from provisa.events.outcomes import (
        PERSIST_APPEND,
        PERSIST_REPLACE,
        PERSIST_UPSERT,
        require_pk,
        validate_persist,
    )

    validate_persist(persist)
    require_pk(persist, set(), pk_columns)
    pk = list(pk_columns or ())
    if persist == PERSIST_REPLACE:
        return await land_replace(conn, table, rows)
    if persist == PERSIST_APPEND:
        return await land_append(conn, table, rows, pk_columns=pk)
    if persist == PERSIST_UPSERT:
        await apply_cdc(conn, table, pk, [_UpsertEvent(r) for r in rows])
        return _qualified(table)
    raise ValueError(f"unhandled persistence outcome {persist!r}")  # pragma: no cover — validated


#: Rows land in batches of this many. An ``IN`` list of them stays within every store's limit on
#: one statement (Oracle's 1000 list items, SQL Server's 2100 parameters on a two-column key).
LAND_BATCH_ROWS = 1000

_ROW_CACHED_AT = "_row_cached_at"
_ROW_EXPIRES_AT = "_row_expires_at"


def build_row_cache_table(
    schema: str,
    table: str,
    columns: list[tuple[str, str]],
    pk_columns: tuple[str, ...] | list[str],
    *,
    dialect_name: str | None = None,
) -> Table:
    """The row-materialize (REQ-1865) landed-table DDL: ``build_table``'s ordinary shape plus the
    two per-row bookkeeping columns section 2a of the design doc requires. Both are
    ``TIMESTAMP WITH TIME ZONE NOT NULL`` — every cached row always carries its own freshness
    stamps, never nullable placeholders. This is the SAME physical shape ``land_rows`` lands
    into; the table's address (``EngineBackend.replica_address``) is unchanged from the whole-table
    MATERIALIZED path (section 2b) — the two shapes never collide because ``row_materialize`` and
    ``materialize`` are validated mutually exclusive (``Table._validate_row_materialize``)."""
    cols = list(columns) + [
        (_ROW_CACHED_AT, "timestamp"),
        (_ROW_EXPIRES_AT, "timestamp"),
    ]
    result = build_table(schema, table, cols, pk_columns, dialect_name=dialect_name)
    # Both bookkeeping columns are NOT NULL (section 2a) — every cached row always carries its own
    # freshness stamps, never a nullable placeholder. build_table itself has no per-column nullable
    # override, so set it directly on the two columns it just built. They also must be tz-aware:
    # land_rows stamps them with datetime.now(timezone.utc), but the shared IR "timestamp" mapping
    # (provisa/core/ir_types.py) resolves to a naive DateTime for every other ordinary column, so
    # override the type here rather than widening that mapping's blast radius to every landed table.
    result.c[_ROW_CACHED_AT].nullable = False
    result.c[_ROW_CACHED_AT].type = DateTime(timezone=True)
    result.c[_ROW_EXPIRES_AT].nullable = False
    result.c[_ROW_EXPIRES_AT].type = DateTime(timezone=True)
    return result


async def lock_landing(conn: StoreConn, table: Table) -> None:
    """Hold ``table`` against every other lander until the open transaction ends. Row-level
    landers replace keys by delete and insert, and the query path's join pushdown lands with no
    row lock: two of them on one key could each delete it and each insert, and a row cache table
    has no unique key to stop the second. A no-op on a store without advisory locks."""
    name = f"{table.schema}.{table.name}".encode()
    await conn.advisory_xact_lock(
        int.from_bytes(hashlib.sha256(name).digest()[:8], "big", signed=True)
    )


def _keys_in(table: Table, pk_columns: list[str], rows: list[dict]) -> Any:
    """The rows of ``table`` holding the keys of ``rows``."""
    pk = [table.c[c] for c in pk_columns]
    if len(pk) == 1:
        return pk[0].in_([row.get(pk_columns[0]) for row in rows])
    return tuple_(*pk).in_([tuple(row.get(c) for c in pk_columns) for row in rows])


async def land_rows(
    conn: StoreConn,
    table: Table,
    pk_columns: list[str],
    rows: list[dict],
    *,
    resolved_cache_ttl: int,
    now: datetime.datetime | None = None,
) -> None:
    """Land exactly these rows by PK (row-level materialize, REQ-1865), in sets: never a blind
    append, and never one statement per row. Each row may already exist in the cache (a re-fetch
    of a stale/CDC-touched key) or may be new (a key's first fetch); both go the same way, a
    DELETE of the batch's keys and a bulk insert of its rows (``bulk_copy``: COPY on PostgreSQL),
    in one transaction, so no reader finds a key missing and a failed land changes nothing. No
    other row is touched: this is never a replace. A key repeated in ``rows`` keeps its last row,
    as a run of upserts leaves it.

    ``resolved_cache_ttl`` is the SAME ``table.cache_ttl or source.cache_ttl`` duration
    ``resolve_landing_args`` already resolves for the whole-table path — reused, not reinvented,
    for this per-row clock (design doc constraint 4)."""
    if not pk_columns:
        raise ValueError(
            f"row-materialize land into {_qualified(table)} requires primary key columns for upsert"
        )
    await conn.execute_core(CreateTable(table, if_not_exists=True))
    stamp_now = now if now is not None else datetime.datetime.now(datetime.timezone.utc)
    from provisa.core.cache_ttl import expires_after

    expires_at = expires_after(stamp_now, resolved_cache_ttl)  # REQ-2031: -1 never
    json_cols = _json_columns(table)
    stamped = list(
        {
            tuple(row.get(c) for c in pk_columns): {
                **_coerce_json_row(dict(row), json_cols),
                _ROW_CACHED_AT: stamp_now,
                _ROW_EXPIRES_AT: expires_at,
            }
            for row in rows
        }.values()
    )
    if not stamped:
        return
    async with conn.transaction():
        await lock_landing(conn, table)
        for start in range(0, len(stamped), LAND_BATCH_ROWS):
            batch = stamped[start : start + LAND_BATCH_ROWS]
            await conn.execute_core(table.delete().where(_keys_in(table, pk_columns, batch)))
            await conn.bulk_copy(table, batch)


def _pk_where(table: Table, pk_columns: list[str], row: dict) -> Any:
    from sqlalchemy import and_

    return and_(*[table.c[pk] == row.get(pk) for pk in pk_columns])


def _qualified(table: Table) -> str:
    return f"{table.schema}.{table.name}" if table.schema else table.name
