# Copyright (c) 2026 Kenneth Stott
# Canary: 9c87f0f3-08b0-4591-8de7-3c2773668df1
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A row-level table read through a filter that is not a key (REQ-1915).

A table replicated row by row is large, so it is never read whole: a read filters it. When the
filter names the table's key, the keyed path (``query_residency.ensure_rows_resident``) fetches
those rows. Any other filter is served here:

- The filter (``FilterBound.predicate``, canonical PostgreSQL over the table's own columns) is
  recorded in a table beside the replica (``<replica>__filters``) with the time it was fetched.
  While that fetch is within the reader's effective TTL, max(cache_ttl, role_ttl(role))
  (REQ-1907), the filter is served from the replica and the source is not read. Filters are
  matched exactly, as the parameter sets of an API source are.
- Otherwise, under the filter's lock, the filter is pushed to the source as a WHERE. The
  matching rows are read in bounded batches through the source's server-side cursor, each batch is
  admitted by this region's row rule where the platform declares regions (REQ-1922: the rule is
  pushed with the filter where it reads only the table's columns, ``region_rows.fetch_predicate``,
  and ``region_rows.admit_rows`` judges every fetched row: a row the region may not keep is never
  landed), and the batches are
  spooled to a local Arrow file (memory stays bounded, and no store lock is held while the source
  is read).
- A row the replica holds under the filter that the source did not return for it is asked for by
  key (``query_residency.land_whole``): it may have changed, and another filter or a join still
  count on it.
- Then, in ONE store transaction, those the source no longer has are deleted, the fetched rows are
  upserted by key, and the filter's fetch time is recorded. A reader sees all of the filter's old
  rows or all of its new ones; a fetch cut by the request deadline commits nothing.

This module serves sources that evaluate SQL themselves: a direct-driver source read through its
own pool. Other source types translate the filter into their native form (per-type translation,
REQ-1915) or refuse it by name; until a type's translation is built, a non-key filter on it is
refused by name here.
"""

# Requirements: REQ-1915, REQ-1865, REQ-1907, REQ-1922, REQ-2087

from __future__ import annotations

import hashlib
import os
import tempfile
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, NoReturn

from provisa.security.source_errors import source_errors

if TYPE_CHECKING:
    import sqlglot.expressions as exp

#: Rows per batch read from the source and written to the spool.
BATCH_ROWS = 50_000
#: The longest text of a filter its record keeps.
FILTER_TEXT_CHARS = 8000


def filter_hash(predicate: str) -> str:
    """The key a filter is recorded and locked under: a digest of its canonical text."""
    return hashlib.sha256(predicate.encode()).hexdigest()[:32]


def value_fetch(column: str, value: Any) -> tuple[str, str]:
    """The key and the text the fetch of every row holding ``value`` in ``column`` is recorded
    under, beside the filters' (REQ-1865): what a join reads a row-level table by. The NUL keeps
    it apart from every filter's text."""
    return filter_hash(f"{column}\0{value}"), f"{column}: {value}"[:FILTER_TEXT_CHARS]


def _store_dialect(dsn: str) -> str | None:
    """The sqlglot dialect of the store ``dsn`` names."""
    from sqlalchemy import make_url

    from provisa.core.source_type_descriptor import dialects

    backend = make_url(dsn).get_backend_name()
    return dialects().get({"mssql": "sqlserver"}.get(backend, backend))


def source_select(table: Any, columns: list[str], where: exp.Expr) -> exp.Select:
    """``SELECT <columns> FROM <schema>.<table> WHERE <where>`` as a PostgreSQL tree, lowered for
    the source and written for its driver at the one render (REQ-913)."""
    import sqlglot.expressions as exp

    return (
        exp.select(*[exp.column(c, quoted=True) for c in columns])
        .from_(exp.table_(table.table_name, db=table.schema_name, quoted=True))
        .where(where)
    )


def _refuse(table: Any, source: Any, why: str) -> NoReturn:
    from provisa.api.errors import RowLevelFilterNotPushable

    stype = source.type.value if hasattr(source.type, "value") else str(source.type)
    raise RowLevelFilterNotPushable(table.table_name, stype, why)


async def spool_filtered_rows(
    state: Any,
    source: Any,
    table: Any,
    where: exp.Expr,
    columns: list[tuple[str, str]],
    *,
    fetched_at: datetime,
    reap: int,
) -> tuple[str, int]:
    """Read the rows the filter ``where`` selects from ``source`` in bounded batches through its
    server-side cursor, admit each batch by the region's row rule, stamp it, and spool it to a
    local Arrow IPC file. Returns the file's path (the caller removes it) and the rows spooled.
    The request's deadline is checked between batches; a fetch it cuts leaves nothing behind."""
    import pyarrow as pa

    from provisa.api.org_runtime import sources_of
    from provisa.core import request_deadline
    from provisa.executor.direct import open_direct_stream
    from provisa.executor.drivers.registry import has_driver
    from provisa.federation.query_residency import stamped_rows
    from provisa.federation.region_rows import admit_rows, fetch_rule
    from provisa.core.ir_arrow import arrow_schema
    from provisa.federation.replica_source import DirectTableSource

    stype = source.type.value if hasattr(source.type, "value") else str(source.type)
    pools = getattr(state, "source_pools", None)
    if not has_driver(stype) or pools is None or not pools.has(source.id):
        _refuse(table, source, "the filter is not pushed to this source type yet")
    assert pools is not None  # narrowed by the refusal above
    if not pools.supports_stream(source.id):
        _refuse(table, source, "its driver has no server-side cursor to read the filter's rows by")
    names = [c for c, _ in columns]
    # REQ-1922: the region's row rule travels with the filter where it can (a rule on this one
    # table's columns), so a row this region may not keep never leaves the source; admit_rows
    # below still judges every fetched row, for a rule no source fetch can carry.
    import sqlglot.expressions as exp

    region = fetch_rule(state, table)
    # REQ-913: the filter and the region's rule joined as trees.
    fetched = where.copy() if region is None else exp.and_(where.copy(), region)
    statement = pools.bound(source.id, source_select(table, names, fetched), [])
    handles = pools.of(sources_of(state))
    reader = DirectTableSource(lambda: open_direct_stream(handles, source.id, statement), columns)

    from provisa.core import org_files

    # The org's rows, so in the org's folder (REQ-1992), never the node's temporary directory.
    descriptor, path = tempfile.mkstemp(
        prefix="provisa-row-filter-", suffix=".arrow", dir=org_files.org_tmp()
    )
    os.close(descriptor)
    writer = None
    rows = 0
    try:
        # REQ-2087: each batch is made of the source's rows, which no rule of the role has read.
        with source_errors(statement, of_a_role=True):
            async for batch in reader.batches(BATCH_ROWS):
                request_deadline.check()
                admitted = admit_rows(state, table, pa.Table.from_batches([batch]))
                for part in admitted.to_batches():
                    stamped = stamped_rows(part, columns, fetched_at, reap)
                    if writer is None:
                        writer = pa.ipc.new_file(path, stamped.schema)
                    writer.write_batch(stamped)
                    rows += stamped.num_rows
        if writer is None:
            # No row matched: the file still carries the replica's columns, so the replace that
            # follows clears the filter's rows and records the fetch.
            empty = pa.RecordBatch.from_pylist([], schema=arrow_schema(columns))
            empty = stamped_rows(empty, columns, fetched_at, reap)
            writer = pa.ipc.new_file(path, empty.schema)
        writer.close()
        writer = None
    except BaseException:
        if writer is not None:
            writer.close()
        os.unlink(path)
        raise
    return path, rows


# -- the record and the replace, on either kind of store -----------------------------------------


def _record_table(schema: str, table: str, dialect: str | None) -> Any:
    from sqlalchemy import Column, DateTime, MetaData, String, Table

    from provisa.federation.store_connection import filter_record_table

    return Table(
        filter_record_table(table),
        MetaData(),
        Column("filter_hash", String(64), primary_key=True),
        Column("filter_sql", String(FILTER_TEXT_CHARS)),
        Column("fetched_at", DateTime(timezone=True)),
        schema=schema or None,
    )


async def _ensure_record_table(conn: Any, schema: str, record: Any) -> None:
    """The filter record beside the replica, in the replica's schema: a row-level table is read
    before anything is landed for it, so the schema may not exist yet."""
    from sqlalchemy.schema import CreateSchema, CreateTable

    if schema and conn.capabilities.schemas:
        await conn.execute_core(CreateSchema(schema, if_not_exists=True))
    await conn.execute_core(CreateTable(record, if_not_exists=True))


async def filters_fetched_at(
    state: Any, backend: Any, engine: Any, schema: str, table: str, digests: list[str]
) -> dict[str, datetime]:
    """When each of ``digests`` was last fetched whole into the replica ``schema.table`` (UTC);
    one that never was is absent."""
    from provisa.federation.query_residency import _duckdb_runtime, _is_duckdb_store

    found: dict[str, datetime] = {}
    if _is_duckdb_store(backend, state):
        runtime = _duckdb_runtime(backend, state)
        runtime.ensure_materialize_attached()
        found = runtime._store_broker.filters_fetched_at(schema, table, digests)
    else:
        from sqlalchemy import select

        from provisa.federation import store_writer
        from provisa.federation.materialize_exec import LAND_BATCH_ROWS

        dsn = engine.engine.materialize_store()
        record = _record_table(schema, table, _store_dialect(dsn))
        async with store_writer.store_connection(dsn) as conn:
            await _ensure_record_table(conn, schema, record)
            for start in range(0, len(digests), LAND_BATCH_ROWS):
                asked = record.c.filter_hash.in_(digests[start : start + LAND_BATCH_ROWS])
                rows = await conn.execute_core(
                    select(record.c.filter_hash, record.c.fetched_at).where(asked)
                )
                found.update((digest, at) for digest, at in rows.fetchall())
    return {
        digest: at if at.tzinfo is not None else at.replace(tzinfo=UTC)
        for digest, at in found.items()
    }


async def filter_fetched_at(
    state: Any, backend: Any, engine: Any, schema: str, table: str, digest: str
) -> datetime | None:
    """When the filter ``digest`` was last fetched into the replica ``schema.table`` (UTC), or
    None when it never was."""
    return (await filters_fetched_at(state, backend, engine, schema, table, [digest])).get(digest)


async def replace_filtered_rows(
    state: Any,
    backend: Any,
    engine: Any,
    *,
    schema: str,
    table: str,
    cache_table: Any,
    columns: list[tuple[str, str]],
    pk_columns: list[str],
    where: exp.Expr,
    spool_path: str,
    refetched: list[Any],
    asked: list[tuple[Any, ...]],
    fetched_at: datetime,
    reap: int,
) -> list[tuple[Any, ...]]:
    """Put the spooled rows in the place of the replica's rows the filter ``where`` selects, and
    record the filter's fetch (under its canonical PostgreSQL text), in ONE store transaction; or
    change nothing and answer the keys of the rows it selects that the fetch did not return, which
    are to be ``asked`` for by key first (``query_residency.land_whole``; ``refetched`` are the
    rows the source has of those)."""
    from provisa.federation.materialize_exec import _ROW_CACHED_AT, _ROW_EXPIRES_AT
    from provisa.federation.query_residency import (
        _duckdb_runtime,
        _is_duckdb_store,
        replace_fetched,
        stamped_rows,
    )

    predicate = where.sql(dialect="postgres")
    digest = filter_hash(predicate)
    # REQ-2087: the rows are not yet read by the role's rules.
    with source_errors(of_a_role=True):
        if _is_duckdb_store(backend, state):
            runtime = _duckdb_runtime(backend, state)
            runtime.ensure_materialize_attached()
            full = list(columns) + [(_ROW_CACHED_AT, "timestamp"), (_ROW_EXPIRES_AT, "timestamp")]
            return runtime._store_broker.replace_filtered_rows(
                schema,
                table,
                full,
                pk_columns,
                where=where.copy(),
                spool_path=spool_path,
                refetched=[stamped_rows(part, columns, fetched_at, reap) for part in refetched],
                asked=asked,
                filter_hash=digest,
                filter_sql=predicate,
                fetched_at=fetched_at.replace(tzinfo=None),
            )

        import pyarrow as pa
        from sqlalchemy import text
        from sqlalchemy.schema import CreateTable

        from provisa.federation import store_writer
        from provisa.federation.replica_guard import require_store_replica_table

        dsn = engine.engine.materialize_store()
        dialect = _store_dialect(dsn)
        record = _record_table(schema, table, dialect)
        where_sql = where.sql(dialect=dialect)
        stamps = {_ROW_CACHED_AT, _ROW_EXPIRES_AT}

        def batches() -> Iterator[list[dict]]:
            with pa.memory_map(spool_path) as source:
                reader = pa.ipc.open_file(source)
                for index in range(reader.num_record_batches):
                    yield [
                        {k: v for k, v in row.items() if k not in stamps}
                        for row in reader.get_batch(index).to_pylist()
                    ]
            for part in refetched:
                yield part.to_pylist()

        async with store_writer.store_connection(dsn) as conn:
            await require_store_replica_table(
                conn, schema, table, action="write the row-level replica"
            )
            async with conn.transaction():
                await conn.execute_core(CreateTable(cache_table, if_not_exists=True))
                await _ensure_record_table(conn, schema, record)
                return await replace_fetched(
                    conn,
                    cache_table,
                    pk_columns,
                    selected=[text(where_sql)],
                    batches=batches,
                    asked=asked,
                    record=record,
                    recorded=[(digest, predicate)],
                    fetched_at=fetched_at,
                    reap_horizon=reap,
                )


async def record_fetched(
    conn: Any, record: Any, fetched: list[tuple[str, str]], fetched_at: datetime
) -> None:
    """Record in ``record`` that each of ``fetched``, (digest, text), was fetched whole at
    ``fetched_at``, in place of what it said of them, a batch a statement."""
    from sqlalchemy import delete

    from provisa.federation.materialize_exec import LAND_BATCH_ROWS

    for start in range(0, len(fetched), LAND_BATCH_ROWS):
        batch = fetched[start : start + LAND_BATCH_ROWS]
        await conn.execute_core(
            delete(record).where(record.c.filter_hash.in_([digest for digest, _ in batch]))
        )
        await conn.bulk_copy(
            record,
            [
                {"filter_hash": digest, "filter_sql": text, "fetched_at": fetched_at}
                for digest, text in batch
            ],
        )


# -- the entry point ------------------------------------------------------------------------------


async def ensure_filtered_rows_resident(
    state: Any, bounds: list[Any], *, reader_role: str | None
) -> list[tuple[str, str, int]]:
    """Make each filter of ``bounds`` (``FilterBound``) servable from its row-level replica:
    nothing to do while its last fetch is within the reader's effective TTL, else fetch the rows
    it selects from the source and replace them in the replica. Returns (source_id, table_name,
    rows fetched) per filter."""
    from provisa.events.row_lock import row_lock
    from provisa.federation.query_residency import (
        _ensure_row_cache_table,
        _node,
        _row_cache_ttls,
        _row_stale,
        land_whole,
        row_cache_address,
        row_cache_version,
    )
    from provisa.api.org_runtime import refuse_moved
    from provisa.events.app_wiring import build_adapter_loaders, build_keyed_adapter_loaders
    from provisa.events.source_loader import SourceRowLoader
    from provisa.federation.registry_view import registered_sources, registered_tables
    from provisa.federation.residency import resolve_landing_args

    engine = getattr(state, "federation_engine", None)
    backend = getattr(getattr(engine, "engine", None), "backend", None)
    if engine is None or backend is None or not bounds:
        return []
    sources_by_id = {s.id: s for s in await registered_sources(state)}
    tables_by_name = {t.table_name: t for t in await registered_tables(state)}
    results: list[tuple[str, str, int]] = []
    for bound in bounds:
        table = tables_by_name.get(bound.table_name)
        source = sources_by_id.get(bound.source_id)
        if table is None or source is None or not getattr(table, "row_materialize", False):
            continue
        args = resolve_landing_args(source, table, platform=backend.dialect)
        reader_ttl, reap = _row_cache_ttls(table, source, reader_role)
        address = row_cache_address(
            state,
            backend,
            source_id=source.id,
            schema_name=table.schema_name,
            table_name=table.table_name,
            version=row_cache_version(state, source.id),
        )
        schema, name = address.schema, address.table
        digest = filter_hash(bound.predicate)

        def fresh(at: datetime | None) -> bool:
            return at is not None and not _row_stale(at, datetime.now(UTC), reader_ttl)

        if fresh(await filter_fetched_at(state, backend, engine, schema, name, digest)):
            results.append((source.id, table.table_name, 0))
            continue
        landed = 0
        async with row_lock(_node(table), ("filter", digest)):
            if fresh(await filter_fetched_at(state, backend, engine, schema, name, digest)):
                results.append((source.id, table.table_name, 0))
                continue
            cache_table = await _ensure_row_cache_table(
                engine, backend, state, schema, name, args.columns
            )
            fetched_at = datetime.now(UTC)
            path, landed = await spool_filtered_rows(
                state,
                source,
                table,
                bound.where,
                args.columns,
                fetched_at=fetched_at,
                reap=reap,
            )
            try:
                refuse_moved(state, [source.id])  # REQ-1914: rows of another place are not kept

                async def land(
                    refetched: list[Any], asked: list[tuple[Any, ...]]
                ) -> list[tuple[Any, ...]]:
                    return await replace_filtered_rows(
                        state,
                        backend,
                        engine,
                        schema=schema,
                        table=name,
                        cache_table=cache_table,
                        columns=args.columns,
                        pk_columns=list(bound.pk_columns),
                        where=bound.where,
                        spool_path=path,
                        refetched=refetched,
                        asked=asked,
                        fetched_at=fetched_at,
                        reap=reap,
                    )

                loader = SourceRowLoader(
                    engine,
                    adapter_loaders=build_adapter_loaders(state, engine),
                    keyed_adapter_loaders=build_keyed_adapter_loaders(state, engine),
                )
                await land_whole(
                    state, loader, source, table, list(bound.pk_columns), land, asked=[]
                )
            finally:
                os.unlink(path)
        results.append((source.id, table.table_name, landed))
    return results
