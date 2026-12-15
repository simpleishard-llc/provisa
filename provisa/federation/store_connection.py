# Copyright (c) 2026 Kenneth Stott
# Canary: 8928e6fa-ecf0-4419-ae75-b59c00b2f5ec
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""DuckDB-native materialization-store write face (REQ-989, REQ-990).

An embedded DuckDB file is the fully-embedded zero-config store (REQ-989). DuckDB enforces a single
writer per file: a separate write connection CANNOT open a file the federation engine already ATTACHed
("Unique file handle conflict"). So the DuckDB store is written through the ENGINE'S OWN connection —
the one that already holds the store attached under a catalog alias — never a second connection. This
is the one exception to "the engine never writes the store": engine and store share one file handle,
so they must share one connection.

Landing is columnar/bulk (REQ-990): the table DDL is derived from the canonical IR→SQLAlchemy type
map (portable, no per-store spelling). Rows land via a registered pandas DataFrame + ``INSERT ...
SELECT`` (``_bulk_insert_rows``) — DuckDB's real vectorized ingestion path. An EARLIER version of
this module used ``executemany`` here, believing it to be "one prepared statement for the whole
batch, never a per-row loop" — confirmed FALSE by direct benchmark (10s for 200K rows vs ~0.03s for
the DataFrame path, ~300-400x): DuckDB's ``executemany`` issues one bound execute per row despite
its name, and because every query on the server queues behind ANY in-flight land (REQ-989's single-
writer-connection constraint), that made a single large land a whole-server outage for its duration
— confirmed live as the root cause of a 23+ minute stall blocking an unrelated benchmark query.
JSON columns receive the source's serialized-text value directly (DuckDB's ``JSON`` type parses
text on insert).
"""

from __future__ import annotations

import json
import math
from collections.abc import Iterable
from decimal import Decimal
from typing import Any

import sqlglot.expressions as exp
from sqlalchemy.schema import CreateSchema, CreateTable

from provisa.core import engine_memory
from provisa.core.change_signal import APPEND, select_landing_shape
from provisa.core.numeric_type import numeric_size_of
from provisa.federation.materialize_exec import build_table
from provisa.federation.replica_decimals import resized, sizes_checked
from provisa.federation.replica_guard import require_duckdb_replica_table
from provisa.federation.sql_nodes import (
    all_equal,
    columns as column_nodes,
    drop_table,
    insert_select,
    keys_in,
    placeholders as placeholder_row,
    table as table_node,
)

# REQ-913: every statement below is a SQLGlot tree written once, for DuckDB, where it is executed.
_DUCKDB = "duckdb"


def _duckdb_dialect() -> Any:
    import duckdb_engine

    return duckdb_engine.Dialect()


#: The landing types that hold a float's values: a NaN in one is a value, not a missing one.
_FLOATS = frozenset({"float", "double"})


def _cell(value: Any, ir_type: str) -> Any:
    """A row value as it is given to DuckDB for a column of ``ir_type``. A dict or list is a JSON
    value: it goes in as JSON text, because DuckDB reads a Python object cell through its repr
    (``{'k': 7}``), which is not JSON and fails the JSON column's cast. A Decimal in a double
    column (a decimal with no declared size, REQ-826) goes in as its float."""
    if isinstance(value, (dict, list)):
        return json.dumps(value)
    if ir_type == "double" and isinstance(value, Decimal):
        return float(value)
    return value


def _cells(values: Iterable[Any], ir_type: str) -> list[Any]:
    """A column's values (:func:`_cell`) as the registered DataFrame must carry them for a column
    of ``ir_type``. A column that still holds a Decimal goes in as text, which the insert casts to
    the column's own type: DuckDB reads a column of Decimals at the one scale it finds in a sample
    of them, and rounds a value outside the sample to it without saying so. So does a float or
    decimal column that holds NaN, which DuckDB reads from a DataFrame as NULL (a decimal, which
    holds no NaN, then refuses it)."""
    cells = [_cell(v, ir_type) for v in values]
    numbers = ir_type in _FLOATS or ir_type.startswith("numeric")
    if not any(
        isinstance(v, Decimal) or (numbers and isinstance(v, float) and math.isnan(v))
        for v in cells
    ):
        return cells
    return [v if v is None else format(v, "f") if isinstance(v, Decimal) else str(v) for v in cells]


def _bulk_insert_rows(
    cur: Any, target: exp.Table, columns: list[tuple[str, str]], rows: list[dict]
) -> None:
    """Bulk-load ``rows`` into ``target`` via a registered pandas view + INSERT SELECT.

    Replaces ``executemany`` (this module's own former approach, and every land/persist path's
    original one) -- confirmed live and by direct benchmark that despite its name, DuckDB's
    ``executemany`` is NOT vectorized: it issues one bound ``execute`` per row under the hood, so
    it is LINEAR in row count (measured: 10s for 200K rows). This registered-DataFrame path is
    DuckDB's real vectorized ingestion path (measured: ~0.03s for the same 200K rows, ~300-400x).
    Confirmed live as the root cause of a 23+ minute land blocking the single shared DuckDB
    connection -- every other query on the server queues behind ANY in-flight land (REQ-989's own
    single-writer-connection constraint), so a slow land here is not a local cost, it is a
    whole-server outage for its duration.

    A uniquely-named view per call avoids a name collision with another concurrent land on a
    different cursor of the SAME connection (this module's own land_duckdb_native docstring: a
    large land dispatches to a background thread on its own private cursor, so more than one can
    be in flight at once)."""
    if not rows:
        return
    import uuid

    import pandas as pd

    view_name = f"_bulk_insert_{uuid.uuid4().hex}"
    colnames = [name for name, _ in columns]
    df = pd.DataFrame(
        {name: _cells((r.get(name) for r in rows), ir_type) for name, ir_type in columns},
        columns=pd.Index(colnames),
    )
    cur.register(view_name, df)
    try:
        cur.execute(insert_select(target, colnames, table_node(view_name)).sql(_DUCKDB))
    finally:
        cur.unregister(view_name)


def _qualified(catalog: str, schema: str, table: str) -> str:
    return f'{catalog}."{schema}"."{table}"'


def _table(catalog: str, schema: str, table: str) -> exp.Table:
    return table_node(catalog, schema, table)


def _delete(target: exp.Table, where: exp.Expr | None = None) -> str:
    delete = exp.delete(target)
    return (delete if where is None else delete.where(where)).sql(_DUCKDB)


def _keys_of(keys: list[str], view: str) -> exp.In:
    """``(k1, ...) IN (SELECT k1, ... FROM "view")``."""
    return keys_in(keys, exp.select(*column_nodes(keys)).from_(table_node(view)))


def _bound_rows(width: int, count: int) -> exp.Tuple:
    """``((?, ...), ...)``: ``count`` bound rows of ``width`` values."""
    return exp.Tuple(expressions=[placeholder_row(width) for _ in range(count)])


def _existing_columns(con: Any, catalog: str, schema: str, table: str) -> list[str]:
    """The store table's current column names in ordinal order, or ``[]`` if it does not exist.

    Profiled live (REQ-1730 engine-swap investigation): with the store schema holding a realistic
    number of already-landed tables (~150), ``information_schema.columns`` costs ~30x what
    ``duckdb_columns()`` does for the identical (catalog, schema, table) lookup — it appears to
    build the full cross-catalog column list before filtering rather than pushing the predicate
    down. Called once per landed table on every schema rebuild, that difference turned the whole
    landing loop roughly quadratic in the total table count: a rebuild that should cost tens of
    milliseconds per table instead cost multiple SECONDS per table once a few hundred were landed,
    blowing well past any registration-visibility timeout a UI test could reasonably set.
    duckdb_columns() is DuckDB's own catalog table function — same filter shape, same ordinal
    guarantee via column_index — and isn't part of the SQL-standard information_schema surface
    that has to stay engine-agnostic here, so it has none of that cost.
    """
    rows = con.execute(
        "SELECT column_name FROM duckdb_columns() "
        "WHERE database_name = ? AND schema_name = ? AND table_name = ? "
        "ORDER BY column_index",
        [catalog, schema, table],
    ).fetchall()
    return [r[0] for r in rows]


def _resized(
    con: Any, catalog: str, schema: str, table: str, columns: list[tuple[str, str]]
) -> list[str]:
    """The decimals of ``columns`` the standing table holds at another size (REQ-826)."""
    if not sizes_checked(columns):
        return []
    rows = con.execute(
        "SELECT column_name, data_type FROM duckdb_columns() "
        "WHERE database_name = ? AND schema_name = ? AND table_name = ?",
        [catalog, schema, table],
    ).fetchall()
    sizes = {name: size for name, kind in rows if (size := numeric_size_of(kind)) is not None}
    return resized(sizes, columns, "duckdb")


def holds_columns(held: list[tuple[str, str]] | None, columns: list[tuple[str, str]]) -> bool:
    """Whether a store table whose (name, DuckDB type) columns are ``held`` is the one ``columns``
    declare: the same names in the same order, and each decimal at its declared size (REQ-826).
    None is a table the store does not hold."""
    if held is None or [name for name, _ in held] != [name for name, _ in columns]:
        return False
    sizes = {name: size for name, kind in held if (size := numeric_size_of(kind)) is not None}
    return not resized(sizes, columns, "duckdb")


def _ensure_schema(con: Any, catalog: str, schema: str, dialect: Any) -> None:
    con.execute(
        str(CreateSchema(f"{catalog}.{schema}", if_not_exists=True).compile(dialect=dialect))
    )


def _create_ddl(catalog: str, schema: str, table: str, columns: list[tuple[str, str]]) -> str:
    """CREATE TABLE DDL for the landed table, types from the canonical IR→SQLAlchemy map. The primary
    key is intentionally omitted from the DDL: a BigInteger PK would render as an autoincrementing
    BIGSERIAL, but a landed replica carries the source's own key values — the column stays a plain
    type. (CDC identity, when needed, is enforced by the refresh path, not the store DDL.)"""
    tbl = build_table(f"{catalog}.{schema}", table, columns, ())
    return str(CreateTable(tbl, if_not_exists=True).compile(dialect=_duckdb_dialect()))


def reconcile_duckdb_native(
    con: Any,
    *,
    catalog: str,
    schema: str,
    table: str,
    columns: list[tuple[str, str]],
) -> str:
    """Converge the DuckDB store's landing table to ``columns`` through the engine's connection —
    the DDL half of landing (no data), so the catalog is complete at startup and survives restart.

    - absent        -> create.
    - columns match -> KEEP (landed data intact — the restart case).
    - columns drift -> RECREATE (a config/schema change is authoritative; data re-lands on refresh);
      a decimal held at another size is drift (REQ-826).

    Returns ``created`` | ``kept`` | ``recreated``."""
    dialect = _duckdb_dialect()
    _ensure_schema(con, catalog, schema, dialect)
    require_duckdb_replica_table(con, catalog, schema, table, action="reconcile the replica at")
    have = _existing_columns(con, catalog, schema, table)
    want = [name for name, _ in columns]
    if not have:
        con.execute(_create_ddl(catalog, schema, table, columns))
        return "created"
    if have == want and not _resized(con, catalog, schema, table, columns):
        return "kept"
    con.execute(drop_table(_table(catalog, schema, table)).sql(_DUCKDB))
    con.execute(_create_ddl(catalog, schema, table, columns))
    return "recreated"


def persist_duckdb_native(
    con: Any,
    *,
    catalog: str,
    schema: str,
    table: str,
    columns: list[tuple[str, str]],
    rows: list[dict],
    persist: str,
    pk_columns: list[str] | None = None,
) -> str:
    """Apply an MV's recomputed ``rows`` to its OWN DuckDB store table under the declared
    PERSISTENCE outcome (REQ-965), through the engine's own connection (REQ-989) — the duckdb-native
    mirror of ``store_writer.persist_land``/``apply_persistence`` for a store the engine itself holds
    the file handle for.

    - ``replace`` -> DELETE + bulk INSERT (full current-state refresh).
    - ``append``  -> bulk INSERT, upsert-by-key (DELETE matching PKs then INSERT) when a PK is given.
    - ``upsert``  -> DELETE matching PKs then bulk INSERT (a recompute carries each row's full current
      values, so a delete+reinsert converges identically to a partial-row UPDATE).

    An invalid persistence value, or ``upsert`` without a PK, is an EXPLICIT error (never a silent
    downgrade). Returns the qualified store-table name."""
    from provisa.events.outcomes import (
        PERSIST_APPEND,
        PERSIST_REPLACE,
        PERSIST_UPSERT,
        require_pk,
        validate_persist,
    )

    validate_persist(persist)
    require_pk(persist, set(), pk_columns)
    dialect = _duckdb_dialect()
    _ensure_schema(con, catalog, schema, dialect)
    require_duckdb_replica_table(con, catalog, schema, table, action="write the replica")
    con.execute(_create_ddl(catalog, schema, table, columns))  # create-if-absent (first land)
    qualified = _qualified(catalog, schema, table)
    target = _table(catalog, schema, table)

    def _bulk_insert(data_rows: list[dict]) -> None:
        _bulk_insert_rows(con, target, columns, data_rows)

    if persist == PERSIST_REPLACE:
        con.execute(_delete(target))
        _bulk_insert(rows)
        return qualified
    pk = list(pk_columns or ())
    if persist in (PERSIST_APPEND, PERSIST_UPSERT) and pk and rows:
        params = [v for r in rows for v in (r.get(c) for c in pk)]
        con.execute(_delete(target, keys_in(pk, _bound_rows(len(pk), len(rows)))), params)
    _bulk_insert(rows)
    return qualified


def apply_cdc_duckdb_native(
    con: Any,
    *,
    catalog: str,
    schema: str,
    table: str,
    columns: list[tuple[str, str]],
    pk_columns: list[str],
    events: list,
    report_unchanged: bool = False,
) -> dict[str, Any]:
    """Apply CDC change events (insert/update -> upsert by PK, delete -> tombstone) to the DuckDB
    store's landing table through the engine's own connection (REQ-989/REQ-1733) — the duckdb-native
    mirror of ``materialize_exec.apply_cdc`` for a store the engine itself holds the file handle for.

    A primary key is REQUIRED — without one there is no identity to upsert or delete by. Applying
    the events one DELETE/INSERT at a time in stream order leaves each key at its LAST event's
    outcome (a later upsert's row, or absent after a later delete), so the batch is applied as that
    net effect in two set statements: DELETE every touched key, then bulk-INSERT each key whose last
    event is an upsert. Confirmed live: per-event statements took over ten minutes to land
    large_federated_join's ~3M keyed rows while holding the store lock.

    ``report_unchanged`` (REQ-1733): a key whose last event is an upsert of the row the store
    already holds, value for value as the store types it, changed nothing: it is not counted, and
    the positions of its upserts in ``events`` are listed under ``unchanged``. The rows are
    compared in the store, set-wise, through a staging table of the target's own types."""
    if not pk_columns:
        raise ValueError(
            f"CDC land into {_qualified(catalog, schema, table)} requires primary key columns "
            "for upsert/delete"
        )
    dialect = _duckdb_dialect()
    _ensure_schema(con, catalog, schema, dialect)
    require_duckdb_replica_table(con, catalog, schema, table, action="write the replica")
    con.execute(_create_ddl(catalog, schema, table, columns))  # create-if-absent (first land)
    target = _table(catalog, schema, table)
    types = dict(columns)
    counts: dict[str, Any] = {"upsert": 0, "delete": 0, "unchanged": []}
    last: dict[tuple[Any, ...], Any] = {}
    positions: dict[tuple[Any, ...], list[int]] = {}
    for position, ev in enumerate(events):
        key = tuple(_cell(ev.row.get(c), types[c]) for c in pk_columns)
        last[key] = ev
        positions.setdefault(key, []).append(position)
        counts["delete" if ev.operation.lower() == "delete" else "upsert"] += 1
    if not last:
        return counts
    import uuid

    import pandas as pd

    if report_unchanged:
        held = _unchanged_keys(
            con,
            target,
            columns,
            pk_columns,
            [ev.row for ev in last.values() if ev.operation.lower() != "delete"],
        )
        for key in held:
            if all(events[p].operation.lower() != "delete" for p in positions[key]):
                counts["unchanged"].extend(positions[key])
                counts["upsert"] -= len(positions[key])

    keys_view = f"_cdc_keys_{uuid.uuid4().hex}"
    con.register(keys_view, pd.DataFrame(list(last), columns=pd.Index(pk_columns)))
    try:
        con.execute(_delete(target, _keys_of(pk_columns, keys_view)))
    finally:
        con.unregister(keys_view)
    upserts = [ev.row for ev in last.values() if ev.operation.lower() != "delete"]
    _bulk_insert_rows(con, target, columns, upserts)
    return counts


def _unchanged_keys(
    con: Any,
    target: exp.Table,
    columns: list[tuple[str, str]],
    pk_columns: list[str],
    rows: list[dict],
) -> set[tuple[Any, ...]]:
    """The keys of ``rows`` whose row ``target`` already holds, value for value: ``rows`` are
    staged in a table of ``target``'s own column types (cast as the land casts them), then
    compared with what it holds, NULL equal to NULL."""
    import uuid

    if not rows:
        return set()
    staged = table_node(f"_cdc_staged_{uuid.uuid4().hex}")
    empty_copy = exp.select(exp.Star()).from_(target.copy()).limit(0)
    con.execute(
        exp.Create(this=staged.copy(), kind="TABLE", expression=empty_copy, properties=_TEMP).sql(
            _DUCKDB
        )
    )
    try:
        _bulk_insert_rows(con, staged, columns, rows)
        same = exp.and_(
            *(
                exp.NullSafeEQ(
                    this=exp.column(c, "s", quoted=True), expression=exp.column(c, "h", quoted=True)
                )
                for c, _ in columns
            )
        )
        joined = all_equal(
            (exp.column(c, "s", quoted=True), exp.column(c, "h", quoted=True)) for c in pk_columns
        )
        query = (
            exp.select(*column_nodes(pk_columns, "s"))
            .from_(staged.copy().as_("s"))
            .join(target.copy().as_("h"), on=joined)
            .where(same)
        )
        found = con.execute(query.sql(_DUCKDB)).fetchall()
    finally:
        con.execute(drop_table(staged).sql(_DUCKDB))
    return {tuple(r) for r in found}


_TEMP = exp.Properties(expressions=[exp.TemporaryProperty()])


def delete_where_duckdb_native(
    con: Any, *, catalog: str, schema: str, table: str, matches: list[dict[str, Any]]
) -> None:
    """Remove from the DuckDB store's landing table every row that matches all the column
    values of one of ``matches``: rows named by part of their key (every recipient of one
    message). The values are bound, never spliced."""
    target = _table(catalog, schema, table)
    for match in matches:
        where = all_equal((column_nodes([c])[0], exp.Placeholder()) for c in match)
        con.execute(_delete(target, where), list(match.values()))


def append_arrow_duckdb_native(
    con: Any, *, catalog: str, schema: str, table: str, batch: Any
) -> None:
    """Append the Arrow record batch ``batch`` to the standing table ``catalog.schema.table``, its
    columns addressed by the batch's names: DuckDB reads the batch itself (REQ-990, REQ-2404)."""
    import uuid

    import pyarrow as pa

    view = f"_append_arrow_{uuid.uuid4().hex}"
    con.register(view, pa.Table.from_batches([batch]))
    try:
        target = _table(catalog, schema, table)
        con.execute(insert_select(target, batch.schema.names, table_node(view)).sql(_DUCKDB))
    finally:
        con.unregister(view)


def upsert_arrow_duckdb_native(
    con: Any,
    *,
    catalog: str,
    schema: str,
    table: str,
    columns: list[tuple[str, str]],
    pk_columns: list[str],
    data: Any,
) -> int:
    """Upsert the Arrow table ``data`` by ``pk_columns`` into the DuckDB store's landing table
    (REQ-1865/REQ-1901), columnar end to end: one DELETE of every key ``data`` carries, one
    INSERT ... SELECT from the registered Arrow table -- no per-row Python objects. ``data`` holds
    each of ``columns`` by name (a key is trusted unique within it, REQ-1865 design constraint 6).
    Returns the row count landed."""
    if not pk_columns:
        raise ValueError(
            f"upsert into {_qualified(catalog, schema, table)} requires primary key columns"
        )
    dialect = _duckdb_dialect()
    _ensure_schema(con, catalog, schema, dialect)
    require_duckdb_replica_table(con, catalog, schema, table, action="write the replica")
    con.execute(_create_ddl(catalog, schema, table, columns))  # create-if-absent (first land)
    target = _table(catalog, schema, table)
    import uuid

    view = f"_upsert_arrow_{uuid.uuid4().hex}"
    con.register(view, data)
    try:
        con.execute(_delete(target, _keys_of(pk_columns, view)))
        colnames = [name for name, _ in columns]
        con.execute(insert_select(target, colnames, table_node(view)).sql(_DUCKDB))
    finally:
        con.unregister(view)
    return int(data.num_rows)


def land_duckdb_native(
    con: Any,
    *,
    catalog: str,
    schema: str,
    table: str,
    columns: list[tuple[str, str]],
    rows: list[dict],
    change_signal: str = "ttl",
    watermark_column: str | None = None,
) -> str:
    """Land ``rows`` into the DuckDB store's ``catalog.schema.table`` through the engine connection.

    The shape is chosen from ``change_signal`` (REQ-932): a poll signal with a watermark AMENDS
    (append the delta); every other batch is a full REPLACE (DELETE + bulk insert). Rows land through
    DuckDB's native ``executemany`` — the columnar bulk path (REQ-990). Returns the qualified name.

    Runs on a PRIVATE cursor (``con.cursor()``), never ``con`` directly: the caller dispatches this
    to a background thread (``land_table``) so a large land doesn't block the event loop, and this
    must not be the SAME pending result other threads' cursors on ``con`` are using concurrently —
    same reasoning as ``DuckDBFederationRuntime.run()``'s private-cursor comment. The file handle is
    still shared (this module's own docstring: DuckDB allows only one writer connection per file), a
    cursor does not open a second connection, so this does not violate that constraint."""
    dialect = _duckdb_dialect()
    cur = con.cursor()
    try:
        _ensure_schema(cur, catalog, schema, dialect)
        require_duckdb_replica_table(cur, catalog, schema, table, action="write the replica")
        cur.execute(_create_ddl(catalog, schema, table, columns))  # create-if-absent (first land)
        qualified = _qualified(catalog, schema, table)
        target = _table(catalog, schema, table)
        if select_landing_shape(change_signal, watermark_column) != APPEND:
            cur.execute(_delete(target))
        if rows:
            _bulk_insert_rows(cur, target, columns, rows)
        return qualified
    finally:
        cur.close()


def ensure_row_cache_table_duckdb_native(
    con: Any, *, catalog: str, schema: str, table: str, columns: list[tuple[str, str]]
) -> None:
    """CREATE SCHEMA/TABLE for a row-materialize cache table, through the engine's own DuckDB
    connection (REQ-989/REQ-1865) -- the duckdb-native mirror of ``materialize_exec.
    build_row_cache_table`` + ``CreateTable`` for a store the engine itself holds the file handle
    for. Same drift check as ``reconcile_duckdb_native``: a table already landed at this SAME
    mangled address by the ORDINARY whole-table materialize path (before row_materialize was
    enabled for it, or from an older run) has none of the cache's own ``_row_cached_at``/
    ``_row_expires_at`` bookkeeping columns -- confirmed live: DROP+RECREATE on a column mismatch,
    same as reconcile_duckdb_native, self-healing after the one-time schema change (any rows the
    stale table held were never trustworthy as row-cache entries anyway -- they were never stamped
    with a freshness clock, so treating them as "already cached" would be silently wrong)."""
    dialect = _duckdb_dialect()
    cur = con.cursor()
    try:
        _ensure_schema(cur, catalog, schema, dialect)
        require_duckdb_replica_table(
            cur, catalog, schema, table, action="write the row-level replica"
        )
        have = _existing_columns(cur, catalog, schema, table)
        want = [name for name, _ in columns]
        if have == want and not _resized(cur, catalog, schema, table, columns):
            return
        if have:
            cur.execute(drop_table(_table(catalog, schema, table)).sql(_DUCKDB))
            # The record of the filters fetched into it goes with it: their rows are gone.
            cur.execute(
                drop_table(_table(catalog, schema, filter_record_table(table))).sql(_DUCKDB)
            )
        cur.execute(_create_ddl(catalog, schema, table, columns))
    finally:
        cur.close()


def read_row_cache_duckdb_native(
    con: Any,
    *,
    catalog: str,
    schema: str,
    table: str,
    pk_columns: list[str],
    keys: list[tuple[Any, ...]],
) -> dict[tuple[Any, ...], Any]:
    """key -> landed-at (``_row_cached_at``) for every key of ``keys`` currently present in the
    row-materialize cache (REQ-1907: freshness is judged per reader off the landed-at stamp),
    through the engine's own DuckDB connection (REQ-989/REQ-1865) -- the duckdb-native mirror
    of ``query_residency._read_cached`` for a store the engine itself holds the file handle for.
    Returns ``{}`` (never raises) when the table does not exist yet (first-ever fetch for this
    table) -- the same "absent means simply not cached" posture ``_read_cached`` has for a missing
    key, extended to a missing table."""
    if not keys:
        return {}
    cur = con.cursor()
    try:
        if not _existing_columns(cur, catalog, schema, table):
            return {}
        target = _table(catalog, schema, table)
        # The keys join as a registered frame, never a bound IN list: confirmed live, a 1M-key
        # IN (?, ...) took ~18s to bind and plan for large_federated_join. The key columns may
        # repeat in the cache (a keyed fetch on a non-PK join column, e.g. order_events.order_id),
        # so each key reports its OLDEST landed-at stamp -- fresh only while every cached row is.
        import uuid

        import pandas as pd

        keys_view = f"_row_cache_keys_{uuid.uuid4().hex}"
        cur.register(keys_view, pd.DataFrame(list(keys), columns=pd.Index(pk_columns)))
        try:
            oldest = exp.Min(this=exp.column("_row_cached_at", quoted=True))
            query = (
                exp.select(*column_nodes(pk_columns), oldest)
                .from_(target)
                .where(_keys_of(pk_columns, keys_view))
                .group_by(*column_nodes(pk_columns))
            )
            rows = cur.execute(query.sql(_DUCKDB)).fetchall()
        finally:
            cur.unregister(keys_view)
        # DuckDB's TIMESTAMP has no timezone of its own -- every _row_cached_at this module ever
        # writes is UTC (query_residency._land_row_cache stamps datetime.now(UTC)), so a naive
        # value read back is always UTC too; normalize it before the caller compares it against an
        # aware `now` (same posture query_residency._read_cached already has for SQLite/Postgres).
        out: dict[tuple[Any, ...], Any] = {}
        for r in rows:
            cached_at = r[len(pk_columns)]
            if cached_at.tzinfo is None:
                from datetime import UTC

                cached_at = cached_at.replace(tzinfo=UTC)
            out[tuple(r[: len(pk_columns)])] = cached_at
        return out
    finally:
        cur.close()


def filter_record_table(table: str) -> str:
    """The table, beside a row-level replica, recording which filters were fetched into it and
    when (REQ-1915)."""
    return f"{table}__filters"


def replace_filtered_rows_duckdb_native(
    con: Any,
    *,
    catalog: str,
    schema: str,
    table: str,
    columns: list[tuple[str, str]],
    pk_columns: list[str],
    where: exp.Expr,
    spool_path: str,
    filter_hash: str,
    filter_sql: str,
    fetched_at: Any,
) -> int:
    """Replace the rows a filter selects in the DuckDB store's row-level replica with the rows the
    source returned for it (REQ-1915), in ONE transaction: delete what ``where`` (a condition
    over the replica's own columns) selects -- rows that no longer match, or were deleted at the
    source, go --, upsert the fetched rows read batch by batch from the Arrow IPC file at
    ``spool_path`` (already stamped with the cache's columns), and record the filter's fetch time.
    A reader sees all of the old rows for the filter or all of the new. Returns the rows landed."""
    import pyarrow as pa

    dialect = _duckdb_dialect()
    _ensure_schema(con, catalog, schema, dialect)
    require_duckdb_replica_table(con, catalog, schema, table, action="write the row-level replica")
    con.execute(_create_ddl(catalog, schema, table, columns))
    target = _table(catalog, schema, table)
    record = _table(catalog, schema, filter_record_table(table))
    colnames = [name for name, _ in columns]
    landed = 0
    con.execute("BEGIN TRANSACTION")
    try:
        con.execute(_create_filter_record(record))
        con.execute(_delete(target, where))
        import uuid

        with pa.memory_map(spool_path) as source:
            reader = pa.ipc.open_file(source)
            for index in range(reader.num_record_batches):
                batch = reader.get_batch(index)
                view = f"_filtered_{uuid.uuid4().hex}"
                con.register(view, pa.Table.from_batches([batch]))
                try:
                    con.execute(_delete(target, _keys_of(pk_columns, view)))
                    con.execute(insert_select(target, colnames, table_node(view)).sql(_DUCKDB))
                finally:
                    con.unregister(view)
                landed += batch.num_rows
        by_hash = exp.EQ(this=exp.column("filter_hash", quoted=True), expression=exp.Placeholder())
        con.execute(_delete(record, by_hash), [filter_hash])
        recorded = exp.Insert(
            this=exp.Schema(this=record.copy(), expressions=_filter_record_names()),
            expression=exp.Values(expressions=[placeholder_row(3)]),
        )
        con.execute(recorded.sql(_DUCKDB), [filter_hash, filter_sql, fetched_at])
        con.execute("COMMIT")
    except BaseException:
        con.execute("ROLLBACK")
        raise
    return landed


def _filter_record_names() -> list[exp.Identifier]:
    return [exp.to_identifier(n, quoted=True) for n in ("filter_hash", "filter_sql", "fetched_at")]


def _create_filter_record(record: exp.Table) -> str:
    """``CREATE TABLE IF NOT EXISTS record (filter_hash VARCHAR PRIMARY KEY, filter_sql VARCHAR,
    fetched_at TIMESTAMP)``."""
    hash_col, sql_col, at_col = _filter_record_names()
    defs = exp.Schema(
        this=record.copy(),
        expressions=[
            exp.ColumnDef(
                this=hash_col,
                kind=exp.DataType.build("VARCHAR"),
                constraints=[exp.ColumnConstraint(kind=exp.PrimaryKeyColumnConstraint())],
            ),
            exp.ColumnDef(this=sql_col, kind=exp.DataType.build("VARCHAR")),
            exp.ColumnDef(this=at_col, kind=exp.DataType.build("TIMESTAMP")),
        ],
    )
    return exp.Create(this=defs, kind="TABLE", exists=True).sql(_DUCKDB)


def filter_fetched_at_duckdb_native(
    con: Any, *, catalog: str, schema: str, table: str, filter_hash: str
) -> Any:
    """When the filter ``filter_hash`` was last fetched into the row-level replica ``table``
    (REQ-1915), or None when it never was (or no filter has been recorded at all)."""
    record = filter_record_table(table)
    exists = engine_memory.first_row(
        con.execute(
            "SELECT 1 FROM duckdb_tables() WHERE database_name = ? AND schema_name = ? "
            "AND table_name = ?",
            [catalog, schema, record],
        )
    )
    if exists is None:
        return None
    fetched = (
        exp.select(exp.column("fetched_at", quoted=True))
        .from_(_table(catalog, schema, record))
        .where(exp.EQ(this=exp.column("filter_hash", quoted=True), expression=exp.Placeholder()))
    )
    row = engine_memory.first_row(con.execute(fetched.sql(_DUCKDB), [filter_hash]))
    return None if row is None else row[0]


def tombstone_row_cache_duckdb_native(
    con: Any,
    *,
    catalog: str,
    schema: str,
    table: str,
    pk_columns: list[str],
    keys: list[tuple[Any, ...]],
) -> None:
    """DELETE the cache rows named by ``keys``, through the engine's own DuckDB connection
    (REQ-989/REQ-1865) -- the duckdb-native mirror of ``query_residency._tombstone_keys`` for a
    store the engine itself holds the file handle for. A key the table has no row for is simply a
    no-op DELETE, never an error."""
    if not keys:
        return
    cur = con.cursor()
    try:
        require_duckdb_replica_table(
            cur, catalog, schema, table, action="write the row-level replica"
        )
        target = _table(catalog, schema, table)
        if len(pk_columns) == 1:
            params: list[Any] = [k[0] for k in keys]
            where = exp.In(
                this=column_nodes(pk_columns)[0],
                expressions=[exp.Placeholder() for _ in keys],
            )
        else:
            params = [v for k in keys for v in k]
            where = keys_in(pk_columns, _bound_rows(len(pk_columns), len(keys)))
        cur.execute(_delete(target, where), params)
    finally:
        cur.close()
