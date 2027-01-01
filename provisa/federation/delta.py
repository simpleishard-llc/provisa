# Copyright (c) 2026 Kenneth Stott
# Canary: 3c2d9a71-6b08-4e75-8f12-3c7a0d4f9c11
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Delta-fetch incremental reload for MATERIALIZED replicas (REQ-874).

An incremental reload for datasets whose federation strategy is MATERIALIZED (REQ-826) —
the data is landed, so a full re-pull is the cost delta avoids. VIRTUAL and SCAN are
excluded (always fresh / read-in-place).

KEY SIMPLIFICATION — PROBE == DELTA for monotonic-cursor entries: the delta query IS the
freshness evaluation. Run it; a non-empty result means changed (apply the rows), empty means
fresh (no-op). No separate watermark/probe query.

The delta_query is ONE author-supplied, source-native query with two placeholders Provisa
SUBSTITUTES but never parses: ``$wm`` (bound to the stored cursor value) and ``{{fields}}``
(the table's registered selection set). The cursor field is implicit — the field ``$wm``
filters on — and after applying delta rows the stored cursor advances to max(cursor-field)
over the returned rows. This module is the UNIFORM part (field injection, the PROBE==DELTA
decision, cursor advance); the per-source-type authoring and native execution are elsewhere.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from dataclasses import dataclass
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, Awaitable, Callable, Sequence

    import sqlglot.expressions as exp

    from provisa.federation.strategy import Strategy

_FIELDS_PLACEHOLDER = "{{fields}}"
_WM_PLACEHOLDER = "$wm"

# REQ-874: the source types a generated SQL delta (SELECT {fields} FROM t WHERE wm > $1 ORDER BY
# wm, run on the source's native pool) is defined for -- the RDBMS, Postgres/MySQL-wire-compatible,
# cloud-warehouse and SQL-OLAP types. A `delta` on any other source type (files, REST/GraphQL,
# document/graph/search stores, lakes, streams) is refused by name at config load and admin save;
# at build time a non-SQL source also falls back to a whole rebuild (delta_build_reason -> SKIP_STORE).
SQL_DELTA_SOURCE_TYPES = frozenset(
    {
        "postgresql", "mysql", "singlestore", "mariadb", "sqlserver", "oracle", "firebird",
        "duckdb", "motherduck", "saphana", "cockroachdb", "yugabytedb", "greenplum", "tidb",
        "snowflake", "bigquery", "databricks", "fabric", "synapse", "redshift", "trino",
        "clickhouse", "exasol",
    }
)  # fmt: skip


def delta_source_supported(source_type: str) -> bool:  # REQ-874
    """Whether a generated SQL delta is defined for this source type (SQL_DELTA_SOURCE_TYPES)."""
    return source_type in SQL_DELTA_SOURCE_TYPES


def delta_applies(strategy: Strategy) -> bool:  # REQ-874
    """Delta reload is defined only for MATERIALIZED entries (VIRTUAL/SCAN are excluded)."""
    from provisa.federation.strategy import Strategy as _S

    return strategy is _S.MATERIALIZED


def render_delta_fields(template: str, fields: Sequence[str], *, separator: str = ", ") -> str:
    """Substitute the ``{{fields}}`` placeholder with the registered selection set (REQ-874).

    Pure textual substitution — Provisa never parses the source-native filter. ``$wm`` is left
    intact to be bound natively to the stored cursor value at execution.
    """
    # REQ-913: admin-rule, the registrant's source-native delta query, read as written: Provisa
    # never parses it, it only fills its {{fields}} placeholder with the registered columns.
    return template.replace(_FIELDS_PLACEHOLDER, separator.join(fields))


def has_wm_placeholder(template: str) -> bool:
    """A well-formed delta_query must carry the ``$wm`` cursor placeholder."""
    return _WM_PLACEHOLDER in template


def delta_is_fresh(rows: Sequence[object]) -> bool:  # REQ-874 PROBE == DELTA
    """The delta query IS the freshness check: empty result ⇒ fresh (no-op), non-empty ⇒ changed."""
    return len(rows) == 0


def advance_cursor(
    rows: Sequence[dict], cursor_field: str, current: object | None
) -> object | None:  # REQ-874
    """Advance the stored cursor to max(cursor-field) over the returned delta rows.

    Empty result keeps the current cursor. Cursor and monotonicity are the registrant's
    responsibility; Provisa does no dedup or boundary-inclusivity logic.
    """
    values = [row[cursor_field] for row in rows if cursor_field in row]
    if not values:
        return current
    return max(values)


# Why a delta reload falls back to a whole rebuild, by declared rule (REQ-874). Shown on the
# replica status as "whole rebuild: <reason>"; never a silent rebuild.
SKIP_NO_DELTA = "no_delta_declared"
SKIP_FIRST_BUILD = "first_build"  # no replica or no stored cursor yet
SKIP_DEFINITION = "definition_changed"  # columns/key/address changed, or reason model/definition
SKIP_OPERATOR = "operator_requested"  # an operator start-build
SKIP_REBUILD_EVERY = "rebuild_interval_elapsed"
SKIP_STORE = "store_cannot_apply_delta"
# REQ-926: no primary key to find a deleted row by, or one no two databases hold alike
SKIP_NO_KEY = "no_comparable_key"
SKIP_PREFLIGHT = "preflight_check"  # REQ-1165: a checked table is rebuilt whole, checked


def delta_build_reason(
    *,
    has_delta: bool,
    has_cursor: bool,
    reason: str,
    definition_changed: bool,
    store_applies_delta: bool,
    rebuild_due: bool,
    has_key: bool = True,
) -> str | None:
    """None when this build applies a delta; otherwise the declared ``delta_skipped`` code for
    why it falls back to a whole rebuild (REQ-874). The order is the rule's: no delta declared,
    then the cases that force a whole copy (first build, a definition change, an operator full
    build, the rebuild interval), then a store that cannot apply a delta. A delta read or apply that
    FAILS is a failed build, never routed here.

    ``REASON_MODEL`` is NOT a force-whole here: a model-declared replica carries ``requested_reason
    = "model"`` for its whole life, so once it HAS a completed build and a cursor (``has_cursor``,
    checked above), a model-driven refresh is exactly when a delta should apply -- the first build
    is already separated out as ``SKIP_FIRST_BUILD``. Only a real definition change
    (``REASON_DEFINITION`` / ``definition_changed``) or an operator full build forces a whole copy.

    ``has_key``: whether the table has a primary key its copy is compared with its source by
    (``key_compare.comparable``, REQ-926). A table without one is copied whole every time: nothing
    else replaces its edited rows or removes its deleted ones. A caller whose changes name their
    own deletes (a ``@change`` function) leaves it."""
    from provisa.federation import replica_state as rs

    if not has_delta:
        return SKIP_NO_DELTA
    if not has_key:
        return SKIP_NO_KEY
    if not has_cursor:
        return SKIP_FIRST_BUILD
    if definition_changed or reason == rs.REASON_DEFINITION:
        return SKIP_DEFINITION
    if reason == rs.REASON_OPERATOR:
        return SKIP_OPERATOR
    if rebuild_due:
        return SKIP_REBUILD_EVERY
    if not store_applies_delta:
        return SKIP_STORE
    return None


@dataclass(frozen=True)
class _StoreSide:
    """The replica in its store, as a delta reads and writes it: ``apply`` its change events in
    one transaction, ``read`` a tree over ``relation`` with its values, ``remove`` rows by key."""

    relation: exp.Expr
    apply: Callable[[list[Any]], Awaitable[Any]]
    read: Callable[[exp.Expr, list[Any]], Awaitable[Sequence[Sequence[Any]]]]
    remove: Callable[[list[Any]], Awaitable[None]]


@asynccontextmanager
async def _store_side(
    store_dsn: str, address: Any, columns: list[tuple[str, str]], pk_columns: list[str]
) -> AsyncGenerator[_StoreSide]:
    """The replica at ``address`` in the store ``store_dsn``: over one connection to a server
    store, and through its broker in an embedded DuckDB file (REQ-1901), where each call is an
    operation of its own under the store's lock, recorded as a change of the replica, and the lock
    is not held while the source is read."""
    import sqlglot.expressions as exp

    from provisa.federation.store_scope import embedded_duckdb_file

    path = embedded_duckdb_file(store_dsn)
    if path is not None:
        yield _duckdb_file_side(path, address, columns, pk_columns)
        return
    from provisa.federation.materialize_exec import apply_cdc, build_table
    from provisa.federation.store_writer import remove_keys, store_connection, store_rows

    tbl = build_table(address.schema, address.table, columns, tuple(pk_columns))
    async with store_connection(store_dsn) as conn:
        yield _StoreSide(
            relation=exp.table_(address.table, db=address.schema, quoted=True),
            apply=lambda events: apply_cdc(conn, tbl, pk_columns, events),
            read=lambda tree, values: store_rows(conn, tree, values),
            remove=lambda keys: remove_keys(conn, tbl, pk_columns, keys),
        )


def _duckdb_file_side(
    path: str, address: Any, columns: list[tuple[str, str]], pk_columns: list[str]
) -> _StoreSide:
    import asyncio

    import sqlglot.expressions as exp

    from provisa.federation.change_group import Change, TableChanges
    from provisa.federation.materialize_broker import get_broker
    from provisa.transpiler.bind_style import DIALECT
    from provisa.transpiler.transpile import Lowered

    broker = get_broker(path)

    async def apply(events: list[Any]) -> None:
        changes = TableChanges(address.schema, address.table, columns, pk_columns, events)
        await asyncio.to_thread(broker.apply_change_group, [changes])

    async def read(tree: exp.Expr, values: list[Any]) -> Sequence[Sequence[Any]]:
        text = Lowered(tree, "duckdb").bound(DIALECT, values).text
        return await asyncio.to_thread(broker.execute, text, values)

    async def remove(keys: list[Any]) -> None:
        await apply([Change("delete", dict(zip(pk_columns, key, strict=True))) for key in keys])

    return _StoreSide(
        relation=exp.table_(address.table, db=address.schema, catalog="mat_store", quoted=True),
        apply=apply,
        read=read,
        remove=remove,
    )


async def apply_sql_delta(
    state: Any,
    engine: Any,
    source: Any,
    table: Any,
    args: Any,
    address: Any,
    cursor: object | None,
    store_dsn: str,
    *,
    still_wanted: "Callable[[], Awaitable[None]] | None" = None,
    believe_no_rows: bool = False,
) -> tuple[int, object | None]:
    """Read the delta from a SQL source and apply it to the replica by primary key (REQ-874).

    SQL-source scope: Provisa GENERATES ``SELECT {fields} FROM <source table> WHERE <wm> > $1
    ORDER BY <wm>`` from the table's ``watermark_column`` (the cursor field), binds the stored
    cursor as ``$1`` -- a parameter, never spliced -- and reads it on the source's native pool
    through the DIRECT terminal (``EngineRuntime.execute_native``). The returned rows are applied to
    the replica's store table in ONE transaction (:func:`_store_side`): a tombstoned row
    (``deletes == 'tombstone'`` and its ``tombstone_column`` truthy) deletes its key, every other
    row upserts on the registered primary key. REQ-926: where no tombstone reports deletes, the
    replica's keys are then compared with the source's (``key_compare.remove_gone``) and the rows
    gone are removed. Only the rows the table's landing filter keeps are read and compared
    (REQ-2062), so a row edited out of it leaves too. Returns ``(rows_applied, advanced_cursor)``,
    the rows removed counted; nothing changed and nothing gone -> ``(0, cursor)`` with no write.
    The cursor advances to the max watermark over the returned rows (``advance_cursor``).
    ``still_wanted`` is awaited once the rows are read: it raises when the replica is not to take
    them (``data_replicator``).

    A source that answers no rows while the copy holds some raises
    :class:`~provisa.federation.key_compare.SourceAnsweredNoRows`, the copy untouched, unless
    ``believe_no_rows`` (``replica_state.believes_no_rows``, REQ-926: an empty answer is believed
    the second time): every row then leaves the copy, and the cursor is None, so the next build
    copies whole."""
    from provisa.core import landing_filter
    from provisa.events.source_loader import _quoted
    from provisa.federation.key_compare import SourceAnsweredNoRows, SqlKeys, remove_gone

    delta = table.delta
    wm = table.watermark_column
    if not wm:
        # Table._validate_delta already guarantees this; a defensive check, never a fallback.
        raise ValueError(f"table {table.table_name!r}: delta needs watermark_column")
    pk_columns = list(args.pk_columns or [])
    if not pk_columns:
        raise ValueError(
            f"table {table.table_name!r}: delta apply needs a primary key to upsert/delete by "
        )
    import sqlglot.expressions as exp

    from provisa.api.org_runtime import sources_of

    # REQ-913: built as a tree, its cursor a parameter node, lowered for the source and written
    # for its driver with the cursor's value.
    watermark = exp.column(wm, quoted=True)
    relation = exp.table_(table.table_name, db=table.schema_name, quoted=True)
    kept = _quoted(landing_filter.predicate(table))
    select = (
        exp.select(*(exp.column(name, quoted=True) for name, _ in args.columns))
        .from_(relation.copy())
        .where(exp.GT(this=watermark, expression=exp.Parameter(this=exp.Literal.number(1))))
        .order_by(watermark.copy())
    )
    if kept is not None:
        select = select.where(kept.copy())
    pools = state.source_pools.of(sources_of(state))
    statement = pools.bound(source.id, select, [cursor])
    result = await engine.execute_native(pools, source.id, statement)
    rows = [dict(zip(result.column_names, r, strict=False)) for r in result.rows]
    tombstone = delta.tombstone_column if delta.deletes == "tombstone" else None
    events = [
        SimpleNamespace(
            operation="delete" if tombstone and row.get(tombstone) else "upsert", row=row
        )
        for row in rows
    ]
    types = dict(args.columns)
    key_columns = [(name, types[name]) for name in pk_columns]

    async def at_source(tree: exp.Expr, values: list[Any]) -> Sequence[Sequence[Any]]:
        read = pools.bound(source.id, tree, values)
        return (await engine.execute_native(pools, source.id, read)).rows

    gone = 0
    emptied = False
    if still_wanted is not None:
        await still_wanted()
    async with _store_side(store_dsn, address, args.columns, pk_columns) as store:
        if not delta_is_fresh(rows):
            await store.apply(events)
        if tombstone is None:
            own_keys: exp.Expr = relation
            if kept is not None:
                names = [exp.column(name, quoted=True) for name in pk_columns]
                own_keys = exp.select(*names).from_(relation).where(kept).subquery("kept")
            source_keys = SqlKeys(at_source, own_keys, key_columns)
            copy_keys = SqlKeys(store.read, store.relation, key_columns)
            what = f"{table.schema_name}.{table.table_name}"
            try:
                gone = await remove_gone(source_keys, copy_keys, store.remove, what=what)
            except SourceAnsweredNoRows:
                if not believe_no_rows:
                    raise
                gone = await remove_gone(
                    source_keys, copy_keys, store.remove, what=what, believe_no_rows=True
                )
                emptied = True
    marked = [event.row for event in events if event.operation == "delete"]
    if marked:
        # REQ-2282: the copy no longer holds them, so nothing read from it names them.
        from provisa.vector.text_runtime import rows_changed

        await rows_changed(state, (source.id, table.schema_name, table.table_name), marked)
    return len(rows) + gone, None if emptied else advance_cursor(rows, wm, cursor)


async def source_max_watermark(state: Any, engine: Any, source: Any, table: Any) -> object | None:
    """The current max of a delta table's watermark column at its SQL source (REQ-874). A whole
    rebuild sets the delta cursor to this so the next delta resumes from it instead of re-pulling
    everything. None when the table is empty (no rows yet)."""
    wm = table.watermark_column
    if not wm:
        raise ValueError(f"table {table.table_name!r}: delta needs watermark_column")
    import sqlglot.expressions as exp

    from provisa.api.org_runtime import sources_of

    # REQ-913: built as a tree, lowered for the source and written for its driver (no values).
    select = exp.select(exp.Max(this=exp.column(wm, quoted=True))).from_(
        exp.table_(table.table_name, db=table.schema_name, quoted=True)
    )
    pools = state.source_pools.of(sources_of(state))
    result = await engine.execute_native(pools, source.id, pools.bound(source.id, select, []))
    if not result.rows or result.rows[0][0] is None:
        return None
    return result.rows[0][0]
