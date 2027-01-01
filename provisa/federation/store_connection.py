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
from provisa.federation.materialize_exec import _ROW_CACHED_AT, build_table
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
#: The column of a registered frame of keys that says which of them a row is.
_POSITION = "_provisa_position"
#: The column of a registered frame of the values a join asked for: a name no table's column has.
_VALUE = "_provisa_value"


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

    if _ROW_CACHED_AT in types:
        for key in _newer_keys(con, target, pk_columns, last):
            del last[key]
        if not last:
            return counts
    keys_view = f"_cdc_keys_{uuid.uuid4().hex}"
    con.register(keys_view, pd.DataFrame(list(last), columns=pd.Index(pk_columns)))
    try:
        con.execute(_delete(target, _keys_of(pk_columns, keys_view)))
    finally:
        con.unregister(keys_view)
    upserts = [ev.row for ev in last.values() if ev.operation.lower() != "delete"]
    _bulk_insert_rows(con, target, columns, upserts)
    return counts


def _newer_keys(
    con: Any, target: exp.Table, pk_columns: list[str], last: dict[tuple[Any, ...], Any]
) -> list[tuple[Any, ...]]:
    """The keys of ``last`` whose row in a row-level replica was landed by a fetch begun after the
    one that brought its event (REQ-1865): the copy held is the newer one, and is left as it is."""
    import uuid

    import pandas as pd

    keys = list(last)
    view = f"_landing_{uuid.uuid4().hex}"
    frame = pd.DataFrame(keys, columns=pd.Index(pk_columns))
    frame[_POSITION] = range(len(keys))
    frame[_ROW_CACHED_AT] = [last[key].row[_ROW_CACHED_AT] for key in keys]
    con.register(view, frame)
    try:
        newer = exp.GT(
            this=exp.column(_ROW_CACHED_AT, table="held", quoted=True),
            expression=exp.column(_ROW_CACHED_AT, table="landing", quoted=True),
        )
        same = all_equal(
            (exp.column(k, table="held", quoted=True), exp.column(k, table="landing", quoted=True))
            for k in pk_columns
        )
        query = (
            exp.select(exp.column(_POSITION, table="landing", quoted=True))
            .distinct()
            .from_(exp.alias_(table_node(view), "landing", table=True))
            .join(exp.alias_(target.copy(), "held", table=True), on=exp.and_(same, newer))
        )
        return [keys[at] for (at,) in con.execute(query.sql(_DUCKDB)).fetchall()]
    finally:
        con.unregister(view)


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
) -> bool:
    """CREATE SCHEMA/TABLE for a row-materialize cache table, through the engine's own DuckDB
    connection (REQ-989/REQ-1865) -- the duckdb-native mirror of ``materialize_exec.
    build_row_cache_table`` + ``CreateTable`` for a store the engine itself holds the file handle
    for. Same drift check as ``reconcile_duckdb_native``: a table already landed at this SAME
    mangled address by the ORDINARY whole-table materialize path (before row_materialize was
    enabled for it, or from an older run) has none of the cache's own ``_row_cached_at``/
    ``_row_expires_at`` bookkeeping columns -- confirmed live: DROP+RECREATE on a column mismatch,
    same as reconcile_duckdb_native, self-healing after the one-time schema change (any rows the
    stale table held were never trustworthy as row-cache entries anyway -- they were never stamped
    with a freshness clock, so treating them as "already cached" would be silently wrong).

    Whether it made the table; False when the one there already has its columns."""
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
            return False
        if have:
            cur.execute(drop_table(_table(catalog, schema, table)).sql(_DUCKDB))
        # The record of what was fetched into it goes with it, and one left by a table dropped
        # behind Provisa goes too: their rows are gone.
        cur.execute(drop_table(_table(catalog, schema, filter_record_table(table))).sql(_DUCKDB))
        cur.execute(_create_ddl(catalog, schema, table, columns))
        return True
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
    """The table, beside a row-level replica, recording what was fetched into it whole and when:
    each filter (REQ-1915), and each value of a column a join read the table by (REQ-1865)."""
    from provisa.federation.replica_address import _bounded

    # Within the identifier limit: PostgreSQL would cut a longer name to the replica's own.
    return _bounded(f"{table}__filters", f"{table}\0filters")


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
    refetched: list[Any],
    asked: list[tuple[Any, ...]],
    filter_hash: str,
    filter_sql: str,
    fetched_at: Any,
) -> list[tuple[Any, ...]]:
    """Replace the rows a filter selects in the DuckDB store's row-level replica with the rows the
    source returned for it (REQ-1915), as :func:`_replace_fetched` does: ``where`` is a condition
    over the replica's own columns, and the rows are read from the Arrow IPC file at
    ``spool_path`` (already stamped with the cache's columns), mapped, never copied into memory."""
    import pyarrow as pa

    dialect = _duckdb_dialect()
    _ensure_schema(con, catalog, schema, dialect)
    require_duckdb_replica_table(con, catalog, schema, table, action="write the row-level replica")
    con.execute(_create_ddl(catalog, schema, table, columns))
    with pa.memory_map(spool_path) as source:
        return _replace_fetched(
            con,
            target=_table(catalog, schema, table),
            record=_table(catalog, schema, filter_record_table(table)),
            columns=columns,
            pk_columns=pk_columns,
            selected=where,
            parts=[pa.ipc.open_file(source).read_all(), *refetched],
            asked=asked,
            recorded=[(filter_hash, filter_sql)],
            fetched_at=fetched_at,
        )


def _not_newer() -> exp.LTE:
    """``_row_cached_at <= ?``: a cached row no later fetch than the one at the bound time landed."""
    return exp.LTE(this=exp.column(_ROW_CACHED_AT, quoted=True), expression=exp.Placeholder())


def _no_match(keys: list[str], of: str, relation: exp.Table) -> exp.Not:
    """``NOT EXISTS`` a row of ``relation`` holding the key of the row of ``of``: unlike NOT IN,
    a NULL among the keys hides nothing."""
    same = all_equal(
        (exp.column(k, table="other", quoted=True), exp.column(k, table=of, quoted=True))
        for k in keys
    )
    found = exp.select("1").from_(exp.alias_(relation, "other", table=True)).where(same)
    return exp.Not(this=exp.Exists(this=found))


def _replace_fetched(
    con: Any,
    *,
    target: exp.Table,
    record: exp.Table,
    columns: list[tuple[str, str]],
    pk_columns: list[str],
    selected: exp.Expr,
    parts: list[Any],
    asked: list[tuple[Any, ...]],
    recorded: list[tuple[str, str]],
    fetched_at: Any,
) -> list[tuple[Any, ...]]:
    """Put what one fetch, begun at ``fetched_at``, returned in the place of the cached rows it
    asked for (REQ-1865, REQ-1915), in ONE transaction. A reader sees all of the old rows or all of
    the new. ``selected`` says which cached rows the fetch asked for, ``parts`` are the Arrow
    tables of the rows it returned (stamped with the cache's columns), ``asked`` the keys asked for
    one by one, and ``recorded`` what is recorded as fetched whole.

    A row is never taken away on the word of a fetch that only did not return it: its value may
    have changed, and then the record of another value or filter still counts on it. The keys of
    the cached rows ``selected`` names that were neither returned nor asked for are answered, and
    nothing is changed: the caller asks the source for them by key and calls again. With none
    left, a row asked for by key that the source does not have goes, and the rest are upserted.
    A row landed by a fetch begun after this one is left as it is: it is the newer copy."""
    import uuid

    import pandas as pd

    views = {f"_fetched_{uuid.uuid4().hex}": part for part in parts if part.num_rows}
    held = target.copy()
    held.set("alias", exp.TableAlias(this=exp.to_identifier("held")))
    asked_view = f"_asked_{uuid.uuid4().hex}"
    known = [*views, *([asked_view] if asked else [])]
    names = [name for name, _ in columns]
    try:
        for view, part in views.items():
            con.register(view, part)
        if asked:
            con.register(asked_view, pd.DataFrame(asked, columns=pd.Index(pk_columns)))
        con.execute("BEGIN TRANSACTION")
        try:
            con.execute(_create_filter_record(record))
            left = (
                exp.select(*(exp.column(k, table="held", quoted=True) for k in pk_columns))
                .distinct()
                .from_(held)
                .where(selected.copy(), _not_newer())
                .where(*(_no_match(pk_columns, "held", table_node(view)) for view in known))
            )
            keys = con.execute(left.sql(_DUCKDB), [fetched_at]).fetchall()
            # A row with no key cannot be asked for by it: what the fetch returned stands for it.
            unasked = [k for k in keys if None not in k]
            if unasked:
                con.execute("ROLLBACK")
                return unasked
            if keys:
                keyless = exp.or_(
                    *(exp.Is(this=c, expression=exp.null()) for c in column_nodes(pk_columns))
                )
                gone = exp.and_(selected.copy(), keyless, _not_newer())
                con.execute(_delete(target, gone), [fetched_at])
            for view in known:
                older = exp.and_(_keys_of(pk_columns, view), _not_newer())
                con.execute(_delete(target, older), [fetched_at])
            for view in views:
                rows = exp.alias_(table_node(view), "landed", table=True)
                landing = insert_select(target, names, rows)
                landing.expression.where(_no_match(pk_columns, "landed", target), copy=False)
                con.execute(landing.sql(_DUCKDB))
            _record_fetched(con, record, recorded, fetched_at)
            con.execute("COMMIT")
        except BaseException:
            con.execute("ROLLBACK")
            raise
    finally:
        for view in known:
            con.unregister(view)
    return []


def _record_fetched(
    con: Any, record: exp.Table, fetched: list[tuple[str, str]], fetched_at: Any
) -> None:
    """Record in ``record`` (made already) that each of ``fetched``, (digest, text), was fetched
    whole at ``fetched_at``, in place of what it said of them: one DELETE and one INSERT."""
    import uuid

    import pyarrow as pa

    if not fetched:
        return
    names = [n.name for n in _filter_record_names()]
    digests, texts = zip(*fetched, strict=True)
    at = pa.array([fetched_at] * len(fetched), pa.timestamp("us"))
    view = f"_recorded_{uuid.uuid4().hex}"
    con.register(view, pa.table(dict(zip(names, (list(digests), list(texts), at), strict=True))))
    try:
        con.execute(_delete(record, _keys_of(names[:1], view)))
        con.execute(insert_select(record, names, table_node(view)).sql(_DUCKDB))
    finally:
        con.unregister(view)


def replace_joined_rows_duckdb_native(
    con: Any,
    *,
    catalog: str,
    schema: str,
    table: str,
    columns: list[tuple[str, str]],
    pk_columns: list[str],
    by: str,
    values: list[Any],
    parts: list[Any],
    asked: list[tuple[Any, ...]],
    recorded: list[tuple[str, str]],
    fetched_at: Any,
) -> list[tuple[Any, ...]]:
    """Replace the rows of the DuckDB store's row-level replica that hold one of ``values`` in the
    column ``by`` with the rows the source returned for them (REQ-1865), as
    :func:`_replace_fetched` does. Set-based throughout: a join may name a million values."""
    import uuid

    import pandas as pd
    import pyarrow as pa

    require_duckdb_replica_table(con, catalog, schema, table, action="write the row-level replica")
    view = f"_joined_{uuid.uuid4().hex}"
    # A DataFrame's NaN is read as NULL, which matches no row; Arrow keeps it a value.
    nan = any(isinstance(v, float) and math.isnan(v) for v in values)
    frame = {_VALUE: values}
    con.register(view, pa.table(frame) if nan else pd.DataFrame(frame))
    # Matched by =, as the join matches them: IN refuses a number for a text column.
    same = exp.EQ(this=exp.column(_VALUE, quoted=True), expression=exp.column(by, quoted=True))
    asked_for = exp.Exists(this=exp.select("1").from_(table_node(view)).where(same))
    try:
        return _replace_fetched(
            con,
            target=_table(catalog, schema, table),
            record=_table(catalog, schema, filter_record_table(table)),
            columns=columns,
            pk_columns=pk_columns,
            selected=asked_for,
            parts=parts,
            asked=asked,
            recorded=recorded,
            fetched_at=fetched_at,
        )
    finally:
        con.unregister(view)


def _has_table(con: Any, catalog: str, schema: str, table: str) -> bool:
    found = con.execute(
        "SELECT 1 FROM duckdb_tables() WHERE database_name = ? AND schema_name = ? "
        "AND table_name = ?",
        [catalog, schema, table],
    )
    return engine_memory.first_row(found) is not None


def reap_row_cache_duckdb_native(
    con: Any, *, catalog: str, schema: str, table: str, landed_before: Any, expired_before: Any
) -> int:
    """Delete the rows of the DuckDB store's row-level replica that landed before
    ``landed_before`` and expired before ``expired_before`` (REQ-1865), with every record of a
    fetch made before ``landed_before``: rows that are gone are never taken as fetched. One
    transaction, each condition in its own DELETE, so a row landed again since is kept. Returns
    the rows deleted; 0 for a table nothing was ever fetched into."""
    if not _has_table(con, catalog, schema, table):
        return 0

    def before(column: str) -> exp.LT:
        return exp.LT(this=exp.column(column, quoted=True), expression=exp.Placeholder())

    record = filter_record_table(table)
    old = exp.and_(before("_row_cached_at"), before("_row_expires_at"))
    con.execute("BEGIN TRANSACTION")
    try:
        if _has_table(con, catalog, schema, record):
            con.execute(
                _delete(_table(catalog, schema, record), before("fetched_at")), [landed_before]
            )
        deleted = con.execute(
            _delete(_table(catalog, schema, table), old), [landed_before, expired_before]
        ).fetchall()
        con.execute("COMMIT")
    except BaseException:
        con.execute("ROLLBACK")
        raise
    return int(deleted[0][0])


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


def filters_fetched_at_duckdb_native(
    con: Any, *, catalog: str, schema: str, table: str, digests: list[str]
) -> dict[str, Any]:
    """When each of ``digests`` was last fetched whole into the row-level replica ``table``
    (REQ-1915, REQ-1865); one that never was is absent. Read set-based, by a registered frame."""
    import uuid

    import pandas as pd

    record = filter_record_table(table)
    if not digests or not _has_table(con, catalog, schema, record):
        return {}
    view = f"_digests_{uuid.uuid4().hex}"
    con.register(view, pd.DataFrame({"filter_hash": digests}))
    try:
        fetched = (
            exp.select(*column_nodes(["filter_hash", "fetched_at"]))
            .from_(_table(catalog, schema, record))
            .where(_keys_of(["filter_hash"], view))
        )
        return dict(con.execute(fetched.sql(_DUCKDB)).fetchall())
    finally:
        con.unregister(view)


def tombstone_row_cache_duckdb_native(
    con: Any,
    *,
    catalog: str,
    schema: str,
    table: str,
    pk_columns: list[str],
    keys: list[tuple[Any, ...]],
    fetched_at: Any,
) -> None:
    """DELETE the cache rows named by ``keys``, which a fetch begun at ``fetched_at`` (naive UTC)
    did not find at the source -- what it landed itself, or a later one, is left --, through the engine's own DuckDB connection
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
        landed = exp.column(_ROW_CACHED_AT, quoted=True)
        older = exp.and_(where, exp.LT(this=landed, expression=exp.Placeholder()))
        cur.execute(_delete(target, older), [*params, fetched_at])
    finally:
        cur.close()
