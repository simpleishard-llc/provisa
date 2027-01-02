# Copyright (c) 2026 Kenneth Stott
# Canary: 2fa04ac4-80f1-4fd4-a965-6acfae9faca4
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Real source-row loader for the event-loop landing path (REQ-941/846).

The engine is the reader: a MATERIALIZED source table's current rows are read through the federation
engine's SQL terminal — ``SELECT * FROM`` the source's engine-qualified table — and then landed by
the write face (the engine never writes). This is the same terminal the MV path uses
(``execute_engine``), so a SQL-federatable source needs no bespoke primitive.

Row-oriented API / push / stream sources (openapi, ingest, websocket, rss, grpc_remote, prometheus,
google_sheets) have no engine-scannable table — their current rows come from calling the adapter.
Those are served by injected per-type ``adapter_loaders`` (openapi is wired via
:func:`make_openapi_loader`); a type with no loader raises :class:`UnsupportedSourceFetch` rather
than silently returning nothing, so the boundary is explicit and the caller decides (the boot wiring
lands nothing for that node and logs; it never fabricates an empty snapshot).
"""

from __future__ import annotations

import sqlglot.expressions as exp

from provisa.transpiler.bind_style import QMARK, BoundStatement

from provisa.security.sandbox_egress import pinned_source
from provisa.security.source_errors import source_errors

import asyncio
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import aclosing

from provisa.core.source_type_descriptor import types_with
from provisa.federation.execution_auth import run_as_system

from typing import Any

from provisa.compiler.sql_literals import literal_expr

# A source type whose "current rows" are fetched by calling its adapter or loader, not by an engine
# SQL scan, says so in its descriptor (``adapter_fetch``, REQ-2251): an API, a mailbox, log files, a
# data-quality checker or profiler (whose rows are its runs' results, read in place), a sqlite file
# read by its own connector, a Cypher or SPARQL query's rows, a code source's functions, firebird and
# airport through a scratch DuckDB ATTACH. Everything else (RDBMS, cloud DW, OLAP, data lake, file,
# and connector-backed NoSQL/streaming/graph) is read through the engine terminal. The declared set
# is the exclusion set -- the scannable set is open-ended.


def _fetched_by_adapter(source_type: str) -> bool:
    """Whether ``source_type``'s rows are fetched by its adapter or loader (``adapter_fetch``)."""
    return source_type in types_with("adapter_fetch")


class UnsupportedSourceFetch(Exception):
    """A source type has no engine-scannable table; its adapter row-fetch is not yet wired."""


def _source_type(source: Any) -> str:
    """The source's type as a plain string (accepts an enum member or a bare string)."""
    stype = source.type
    return stype.value if hasattr(stype, "value") else str(stype)


AdapterLoader = Any  # Callable[[source, table], Awaitable[list[dict]]] — a per-type row fetcher.
# Callable[[source, table, pk_columns, keys], Awaitable[list[dict]]] — a per-type KEYED row fetcher
# (REQ-1865). Distinct from AdapterLoader because a keyed fetch needs the extra pk_columns/keys
# args and, per design, must resolve its filter against the type's own verified projection
# (query_template's RETURN clause for neo4j/sparql) rather than any engine-facing naming.
AdapterKeyedLoader = Any


def _projection_nodes(table: Any, dialect_of: Callable[[], str | None]) -> list[exp.Expr]:
    """The select list that reads ``table``'s rows from its source (REQ-1965), as nodes: ``*``
    for a table with no natively nested or subtyped column -- the table as it is, and the dialect
    is not asked for -- otherwise each column by name, a natively array, struct or map one as the
    JSON the backend that runs the read produces, and a subtyped one in its subtype's own form
    (REQ-2171, ``native_json.source_projection``)."""
    from provisa.federation.commit_time import SOURCE_COMMITTED_AT

    # REQ-1163: the commit time is the landing's, never a column of the source.
    own = [c for c in table.columns if c.name != SOURCE_COMMITTED_AT]
    if not any(getattr(c, "native_type", None) or getattr(c, "subtype", None) for c in own):
        return [exp.Star()]
    from provisa.transpiler.native_json import source_projection

    dialect = dialect_of()
    if not dialect:
        raise ValueError(
            f"{table.schema_name}.{table.table_name} has a natively nested or subtyped column "
            "and its source has no SQL dialect to read it in"
        )
    return list(source_projection(own, dialect))


_COMMITTED = "source_committed_at"  # federation/commit_time.SOURCE_COMMITTED_AT


def _carries_commit_time(table: Any) -> bool:
    from provisa.federation.commit_time import SOURCE_COMMITTED_AT

    return any(c.name == SOURCE_COMMITTED_AT for c in table.columns)


def as_engine_names(engine: Any, tree: exp.Expr) -> exp.Expr:
    """``tree``, naming its tables as ``engine`` does. One whose SQL names no catalog (pg:
    PostgreSQL has no cross-database reference) reads a table at its folded name, as every
    statement it runs does (#269, REQ-1730). Changed in place."""
    if engine.engine.catalog_qualified:
        return tree
    from provisa.compiler.sql_rewrite import catalog_folded_into_schema

    return catalog_folded_into_schema(tree)


async def engine_table_rows(engine: Any, source: Any, table: Any) -> list[dict]:
    """Every row of ``table`` read through the engine terminal at its catalog-physical name — the
    default row fetch for an engine-scannable source."""
    from provisa.compiler.naming import source_to_catalog

    catalog = source_to_catalog(source.id)
    # REQ-1965: a natively array/struct/map column is landed as JSON the engine produces.
    tree: exp.Expr = exp.select(*_projection_nodes(table, lambda: engine.dialect)).from_(
        exp.table_(table.table_name, db=table.schema_name, catalog=catalog, quoted=True)
    )
    tree = as_engine_names(engine, tree)
    # REQ-913: built as a tree and written for the engine's driver at the one render.
    result = await run_as_system(engine, tree, "source row load")
    return [dict(zip(result.column_names, row)) for row in result.rows]


def direct_relation(table: Any, dialect: str | None) -> exp.Table:
    """``table`` as its source's own driver names it. A SQLite file has one schema: the schema a
    table is registered under is the model's grouping, so it is named by the table alone, quoted
    (a registered name may be a reserved word), as :func:`make_sqlite_loader` reads it."""
    if dialect == "sqlite":
        return exp.table_(table.table_name, quoted=True)
    return exp.table_(table.table_name, db=table.schema_name)


def _source_dialect(pools: Any, source_id: str) -> str:
    """The dialect the source's driver is written for: the pool's, as every DIRECT read is."""
    dialect = pools.dialect_for(source_id)
    if dialect is None:
        raise KeyError(f"source {source_id!r} has no driver in the source pool")
    return dialect


def direct_statement(
    pools: Any,
    source_id: str,
    tree: exp.Expr,
    values: list[Any] | None = None,
) -> BoundStatement:
    """REQ-913: a read built as a tree in its source's own dialect (:func:`_source_dialect`),
    written for the source's driver with ``values`` at the one render."""
    from provisa.transpiler.transpile import Lowered

    return Lowered(tree, _source_dialect(pools, source_id)).bound(
        pools.bind_style(source_id), values or []
    )


def _no_commit_time() -> exp.Expr:
    """``CAST(NULL AS TIMESTAMP) AS source_committed_at``: a row read with no change event to
    take a commit time from."""
    return exp.alias_(exp.cast(exp.null(), exp.DataType.build("TIMESTAMP")), _COMMITTED)


def _quoted(predicate: exp.Expr | None) -> exp.Expr | None:
    """A landing filter (REQ-2062) with every name quoted, changed in place: a column named as a
    keyword of the reader's SQL (year, month, date in Calcite's) is read as that keyword
    unquoted, and ``landing_filter.check`` holds each name to a column's own."""
    if predicate is not None:
        for name in predicate.find_all(exp.Identifier):
            name.set("quoted", True)
    return predicate


def _direct_landing_read(
    pools: Any, source: Any, table: Any, committed_at: exp.Expr | None
) -> BoundStatement:
    """The read that lands ``table`` from its source's own driver, as a tree written for that
    driver (REQ-913): its select list (REQ-1965) and, when ``committed_at`` is given, that
    select item as the landing's commit time (REQ-1163), over the table as the driver names it,
    under its landing filter (REQ-2062, its names quoted)."""
    from provisa.core import landing_filter

    dialect = _source_dialect(pools, source.id)
    items = _projection_nodes(table, lambda: dialect)
    if committed_at is not None:
        items = [*items, committed_at]
    tree = exp.select(*items).from_(direct_relation(table, dialect))
    predicate = _quoted(landing_filter.predicate(table))
    if predicate is not None:
        tree = tree.where(predicate)
    return direct_statement(pools, source.id, tree)


def make_floored_direct_loader(state: Any, engine: Any) -> AdapterLoader:  # REQ-030, REQ-1141
    """The row fetch for a direct-driver source type: through the engine when the engine reads
    the source in place and the operator does not floor it, else through the source's own direct
    pool.

    A floored source (``core.operator_floor.floor_setting``) has no live relation on the engine —
    its catalog-physical name IS the landed copy, so reading it through the engine would land the
    replica onto itself. A source the engine cannot attach (Trino as a source on DuckDB) has no
    relation on the engine at all. The land is the one sanctioned pull from the source, so it reads
    the source directly, on the refresh policy the operator set; queries never do."""

    from provisa.api.org_runtime import sources_of
    from provisa.core.operator_floor import floor_setting
    from provisa.federation.strategy import engine_attaches
    from provisa.jdbc_source.attach import reach_type

    async def _load(source: Any, table: Any) -> list[dict]:
        if floor_setting(source) is None and engine_attaches(engine, reach_type(source, engine)):
            return await engine_table_rows(engine, source, table)
        pools = state.source_pools.of(sources_of(state))
        dialect = _source_dialect(pools, source.id)
        # REQ-1965: a natively array/struct/map column is landed as JSON the source produces.
        tree = exp.select(*_projection_nodes(table, lambda: dialect)).from_(
            direct_relation(table, dialect)
        )
        result = await engine.execute_native(
            pools, source.id, direct_statement(pools, source.id, tree)
        )
        return [dict(zip(result.column_names, row)) for row in result.rows]

    return _load


def _pk_in(pk_columns: list[str], keys: list[tuple[Any, ...]]) -> exp.In:
    """``"pk" IN (...)`` (single-column key) or ``("pk1", "pk2") IN ((...), ...)`` (composite)
    naming exactly ``keys`` -- never a range, never unbounded -- each key value a literal node
    (``sql_literals.literal_expr``), written by the dialect of the one render. The keys are the
    statement's own literals, not values sent beside it: a keyed fetch names up to millions of
    keys, past any driver's limit on bound values."""
    if len(pk_columns) == 1:
        target: exp.Expr = exp.column(pk_columns[0], quoted=True)
        values: list[exp.Expr] = [literal_expr(k[0]) for k in keys]
    else:
        target = exp.Tuple(expressions=[exp.column(c, quoted=True) for c in pk_columns])
        values = [exp.Tuple(expressions=[literal_expr(v) for v in k]) for k in keys]
    return exp.In(this=target, expressions=values)


def direct_keyed_select(table: Any, pk_columns: list[str], keys: list[tuple[Any, ...]]) -> exp.Expr:
    """``SELECT * FROM <schema>.<table> WHERE <key> IN (...)`` naming exactly ``keys``, as a
    tree (:func:`_pk_in`), written in the source's own dialect at the one render."""
    return (
        exp.select("*")
        .from_(exp.table_(table.table_name, db=table.schema_name, quoted=True))
        .where(_pk_in(pk_columns, keys))
    )


def make_direct_keyed_loader(state: Any, engine: Any) -> AdapterKeyedLoader:  # REQ-1865, REQ-1915
    """The keyed row fetch for a direct-driver source the engine cannot attach: through the
    source's OWN pool, in its own dialect (``engine.execute_native``), never the engine terminal --
    a source the engine cannot attach has no relation there for a keyed SELECT to address."""

    from provisa.api.org_runtime import sources_of

    async def _load(
        source: Any, table: Any, pk_columns: list[str], keys: list[tuple[Any, ...]]
    ) -> list[dict]:
        if not keys:
            return []
        pools = state.source_pools.of(sources_of(state))
        tree = direct_keyed_select(table, pk_columns, keys)
        result = await engine.execute_native(
            pools, source.id, direct_statement(pools, source.id, tree)
        )
        return [dict(zip(result.column_names, row)) for row in result.rows]

    return _load


class SourceRowLoader:
    """Reads a MATERIALIZED source table's current rows (REQ-941/846).

    ``engine`` is the engine runtime wrapper (the one exposing ``execute_engine``) — the default
    reader for every SQL-federatable source. ``adapter_loaders`` maps a source type in
    ``adapter_fetch`` (openapi, ingest, …) to an ``async (source, table) -> list[dict]`` fetcher
    that calls the adapter instead of scanning a table; a type without one raises
    :class:`UnsupportedSourceFetch`. ``keyed_adapter_loaders`` is the ``load_keys`` counterpart —
    present only for the subset of adapter types that can translate a keyed fetch (REQ-1865); a
    type with no entry there still raises even if ``adapter_loaders`` has a whole-table one for it.
    ``load`` ignores the claimed events and returns a full snapshot; an incremental
    (watermark-filtered) read is a later refinement keyed off the change cursor."""

    def __init__(
        self,
        engine: Any,
        adapter_loaders: dict[str, AdapterLoader] | None = None,
        keyed_adapter_loaders: dict[str, AdapterKeyedLoader] | None = None,
        keyed_arrow_loaders: dict[str, AdapterKeyedLoader] | None = None,
    ) -> None:
        self._engine = engine
        self._adapter_loaders = adapter_loaders or {}
        self._keyed_adapter_loaders = keyed_adapter_loaders or {}
        self._keyed_arrow_loaders = keyed_arrow_loaders or {}

    async def load(self, source: Any, table: Any) -> list[dict]:
        # REQ-2006: a sandbox org's source is read at the address its check resolved, by every
        # reader below (an adapter's own client, a scratch attach, the engine).
        source = pinned_source(source)
        # REQ-861: a file source may carry a producer command that refreshes the file IN PLACE.
        # The loader is invoked only after the REQ-860 gate reports stale (plan.prep is built from
        # sources needing a residency refresh), so this IS the on-stale point — run the producer
        # BEFORE the read so the freshened file is what gets scanned. Non-zero exit fails loud.
        from provisa.freshness.producer import has_producer, run_producer

        if has_producer(source):
            await run_producer(source)
        stype = _source_type(source)
        # A registered adapter loader always wins: it is the type's OWN row-fetch (openapi call,
        # connector pgwire replica SELECT, REQ-954), used in preference to the engine terminal even
        # for a type the engine could otherwise scan — the wiring registers one only when needed.
        loader = (
            self._adapter_loaders.get(stype)
            or _floored_file_loader(source, stype)
            or _floored_server_loader(source, stype)
            or _mongodb_driver_loader(source, stype, table)
        )
        if loader is not None:
            return await loader(source, table)
        if _fetched_by_adapter(stype):
            raise UnsupportedSourceFetch(
                f"source type {stype!r} has no engine-scannable table and no adapter row-fetch "
                f"is wired (source {source.id!r})"
            )
        return await engine_table_rows(self._engine, source, table)

    def replica_source(
        self, state: Any, source: Any, table: Any, columns: list[tuple[str, str]]
    ) -> Any:
        """``table`` as a stream of Arrow record batches for a replica build (REQ-1915): the
        one place each source type's read is chosen, with the same precedence as :meth:`load`.

        - A source the operator floors, whose driver has a server-side cursor, is read through
          that cursor.
        - A type with a registered adapter loader is read by it: through the adapter's own
          cursor or Arrow stream where its client has one, else whole, as a single document.
        - A floored csv or parquet source, which no engine attaches, is read from its file
          (:func:`_floored_file_loader`); a floored source served by its own pgwire server, through
          that server (:func:`_floored_server_loader`); a floored MongoDB source or a MongoDB
          pipeline table, over its driver (:func:`_mongodb_driver_loader`).
        - Any other type is read by the engine, which streams Arrow batches; where the engine
          attaches the source in place it is also declared engine-reachable.

        A type with no engine-scannable table and no adapter raises
        :class:`UnsupportedSourceFetch`."""
        # REQ-2006: a sandbox org's source is read at the address its check resolved, by every
        # reader below (an adapter's own client, a scratch attach, the engine).
        source = pinned_source(source)

        from provisa.api.org_runtime import sources_of
        from provisa.compiler.naming import source_to_catalog
        from provisa.core import landing_filter
        from provisa.core.operator_floor import floor_setting
        from provisa.executor.direct import open_direct_stream
        from provisa.federation.replica_source import (
            DirectTableSource,
            DocumentSource,
            EngineTableSource,
        )
        from provisa.federation.strategy import engine_attaches
        from provisa.jdbc_source.attach import reach_type

        stype = _source_type(source)
        pools = getattr(state, "source_pools", None)
        carries = _carries_commit_time(table)
        if carries:
            from provisa.federation.commit_time import reads_commit_time, source_expression

            if (
                reads_commit_time(source)
                and pools is not None
                and pools.has(source.id)
                and pools.supports_stream(source.id)
            ):
                # REQ-1163: PostgreSQL's commit time of each row is read by the source's own driver,
                # whatever the engine: an engine's attach of the table cannot see its xmin.
                statement = _direct_landing_read(pools, source, table, source_expression(source))
                handles = pools.of(sources_of(state))
                return DirectTableSource(
                    lambda: open_direct_stream(handles, source.id, statement), columns
                )
        if (
            floor_setting(source) is not None
            and pools is not None
            # A floored source with no driver of its own (a file read by the engine) has no
            # cursor to stream through; it is read by the engine below.
            and pools.has(source.id)
            and pools.supports_stream(source.id)
        ):
            # A copy of the row has no change event to take a commit time from: empty.
            statement = _direct_landing_read(
                pools, source, table, _no_commit_time() if carries else None
            )
            handles = pools.of(sources_of(state))
            return DirectTableSource(
                lambda: open_direct_stream(handles, source.id, statement), columns
            )
        loader = (
            self._adapter_loaders.get(stype)
            or _floored_file_loader(source, stype)
            or _floored_server_loader(source, stype)
            or _mongodb_driver_loader(source, stype, table)
        )
        if (
            loader is not None
            and table.landing_filter is not None
            and not getattr(loader, "applies_landing_filter", False)
        ):
            # REQ-2062: a landing filter is applied by a SQL read of the source; an adapter's
            # read is no SQL statement to apply it to, unless it is one (a pgwire connector's).
            raise UnsupportedSourceFetch(
                f"table {source.id}.{table.table_name}: its landing_filter is applied by a SQL read "
                f"of its source, and a {stype} source is read by its adapter"
            )
        if loader is not None:
            # An adapter whose client has a cursor carries its own stream (``replica_source``,
            # set where the adapter is made); one without is read whole, as a single document.
            streamed = getattr(loader, "replica_source", None)
            if streamed is not None:
                return streamed(source, table, columns)
            return DocumentSource(lambda: loader(source, table), columns)
        if _fetched_by_adapter(stype):
            raise UnsupportedSourceFetch(
                f"source type {stype!r} has no engine-scannable table and no adapter row-fetch "
                f"is wired (source {source.id!r})"
            )
        relation = exp.table_(
            table.table_name,
            db=table.schema_name,
            catalog=source_to_catalog(source.id),
            quoted=True,
        )
        projection = _projection_nodes(table, lambda: self._engine.dialect)
        if carries:
            # Read through the engine, the row's commit time is out of sight: empty (REQ-1163).
            projection.append(_no_commit_time())
        return EngineTableSource(
            self._engine,
            relation,
            in_place=engine_attaches(self._engine, reach_type(source, self._engine)),
            projection=projection,
            where=_quoted(landing_filter.predicate(table)),  # REQ-2062
        )

    async def load_keys(
        self,
        source: Any,
        table: Any,
        pk_columns: list[str],
        keys: list[tuple[Any, ...]],
        *,
        admit: str | None = None,
    ) -> list[dict]:
        """Fetch exactly the rows whose ``pk_columns`` match one of ``keys``, full row, from the
        live source -- never a scan (REQ-1865, design doc section 3d).

        For an engine-scannable relational/warehouse source this is a bounded
        ``SELECT * FROM <physical> WHERE (pk...) IN (...)`` through the engine terminal, mirroring
        ``load``'s own catalog/ref resolution. A registered ``keyed_adapter_loaders`` entry always
        wins over that default, same precedence as ``load``'s ``adapter_loaders`` -- it is the
        type's own keyed-fetch translation (e.g. neo4j: wrap ``query_template`` with a filter on
        one of its own projected properties, ``provisa/cypher/query_template_filter.py``). A type
        in ``adapter_fetch`` with no keyed entry has no keyed-fetch translation at all and
        raises rather than falling back to a full ``load()`` per lookup, which would defeat the
        mechanism.

        ``admit`` (REQ-1921/1922): a row predicate, PostgreSQL text over the table's own columns,
        that the rows this fetch may return must satisfy (``region_rows.fetch_predicate``). The
        engine-terminal fetch carries it, so a row it rejects never leaves the source; a type's
        own keyed loader takes no predicate, and its rows are judged after the fetch instead
        (``region_rows.admit_rows``, the guard every fetch passes through either way).
        """
        # REQ-2006: a sandbox org's source is read at the address its check resolved, by every
        # reader below (an adapter's own client, a scratch attach, the engine).
        source = pinned_source(source)
        if not keys:
            return []
        stype = _source_type(source)
        keyed_loader = self._keyed_adapter_loaders.get(stype)
        if keyed_loader is not None:
            return await keyed_loader(source, table, pk_columns, keys)
        if _fetched_by_adapter(stype):
            raise UnsupportedSourceFetch(
                f"source type {stype!r} (source {source.id!r}) has no keyed-fetch translation "
                "wired for this table"
            )
        from provisa.compiler.naming import source_to_catalog

        catalog = source_to_catalog(source.id)
        where: exp.Expr = _pk_in(pk_columns, keys)
        if admit is not None:
            import sqlglot

            # REQ-913: the region's rule, PostgreSQL text read once, joins the key match as a node.
            where = exp.and_(where, sqlglot.parse_one(admit, read="postgres"))
        engine = self._engine
        tree = (
            exp.select(*_projection_nodes(table, lambda: engine.dialect))  # REQ-1965
            .from_(exp.table_(table.table_name, db=table.schema_name, catalog=catalog, quoted=True))
            .where(where)
        )
        tree = as_engine_names(engine, tree)
        # REQ-913: built as a tree and written for the engine's driver at the one render.
        result = await run_as_system(engine, tree, "source row load")
        return [dict(zip(result.column_names, row)) for row in result.rows]

    async def load_keys_arrow(
        self,
        source: Any,
        table: Any,
        pk_columns: list[str],
        keys: list[tuple[Any, ...]],
        *,
        admit: str | None = None,
    ) -> Any:
        """``load_keys`` as a ``pyarrow.Table``. A type with a registered ``keyed_arrow_loaders``
        entry fetches columnar end to end (REQ-1865: millions of keyed rows never become Python
        objects); every other type is ``load_keys``'s rows, converted."""
        # REQ-2006: a sandbox org's source is read at the address its check resolved, by every
        # reader below (an adapter's own client, a scratch attach, the engine).
        source = pinned_source(source)
        import pyarrow as pa

        arrow_loader = self._keyed_arrow_loaders.get(_source_type(source))
        if arrow_loader is not None:
            return await arrow_loader(source, table, pk_columns, keys)
        rows = await self.load_keys(source, table, pk_columns, keys, admit=admit)
        with source_errors(of_a_role=True):  # REQ-2087: Arrow's error quotes a row's value
            return pa.Table.from_pylist(rows)


def _whole(source: Any, table: Any, rows: list[dict], cut: Any) -> list[dict]:
    """``rows`` when they are the whole answer. What a land writes is a replica's rows, and a
    replica is never cut: an answer that stopped at the endpoint's ``max_pages`` with more to
    read fails the land by name (``replication.page_limit_reached``), as a build does."""
    if cut is None:
        return rows
    from provisa.api_source.replica_read import PageLimitReached

    raise PageLimitReached(f"{source.id}.{table.table_name}", cut.max_pages, cut.rows)


def make_openapi_loader(state: Any) -> AdapterLoader:
    """Build the openapi adapter row-fetch (REQ-941/846): resolve the table's registered
    ``ApiEndpoint`` and its ``ApiSource`` (base_url + auth) from ``state`` at each read (a schema
    rebuild replaces both maps, and a table registered after startup is in the new ones), call
    the operation with
    its default params, and flatten the response pages into row dicts — the same call_api → flatten
    chain the API-cache path uses. The engine never touches this; the write face lands the result.

    A table with no registered endpoint, or a source with no api-source config, raises
    :class:`UnsupportedSourceFetch` (explicit — never a silent empty snapshot)."""

    def _registered(source: Any, table: Any) -> tuple[Any, Any]:
        endpoint = state.api_endpoints.get((source.id, table.table_name))
        api_source = state.api_sources.get(source.id)
        if endpoint is None or api_source is None:
            raise UnsupportedSourceFetch(
                f"openapi source {source.id!r} table {table.table_name!r}: no registered endpoint "
                f"or api-source config to fetch from"
            )
        return endpoint, api_source

    async def _load(source: Any, table: Any) -> list[dict]:
        from provisa.api_source.caller import answer_rows
        from provisa.api_source.contract import call_endpoint

        endpoint, api_source = _registered(source, table)
        answer = await call_endpoint(endpoint, api_source, dict(endpoint.default_params))
        return _whole(source, table, *answer_rows(endpoint, answer))

    def _replica_source(source: Any, table: Any, columns: list[tuple[str, str]]) -> Any:
        # REQ-1915: a build reads the collection a page or a row at a time; only an answer
        # that has to be understood whole is read as one document in memory.
        from provisa.api_source.replica_read import replica_source
        from provisa.federation.replica_source import DocumentSource

        endpoint, api_source = _registered(source, table)
        streamed = replica_source(
            endpoint, api_source, columns, table=f"{source.id}.{table.table_name}"
        )
        if streamed is not None:
            return streamed
        return DocumentSource(lambda: _load(source, table), columns)

    _load.replica_source = _replica_source  # type: ignore[attr-defined]
    return _load


def make_openapi_keyed_loader(state: Any) -> AdapterKeyedLoader:  # REQ-1865, REQ-2100
    """The ``load_keys`` counterpart to :func:`make_openapi_loader`: the rows of a list of keys
    through the operation the table's rows are fetched by for its key (``openapi.by_keys``, kept
    with the table at its registration and held with the source's spec) -- its own operation
    taking the list, another GET of its row type, or a batch POST --, a batch at a time, a batch
    at most what the operation bounds (its page size, the parameter's maxItems). Each answer is
    matched to its keys by its rows' key values, never by position. A table is row-materialized
    only where its spec has such an operation (refused on save otherwise), so a table without one
    is a defect here, raised by name; an answer cut at its paging's max_pages fails the read, as a
    whole-table read does. The registration is looked up in state at each read."""

    async def _load(
        source: Any, table: Any, pk_columns: list[str], keys: list[tuple[Any, ...]]
    ) -> list[dict]:
        from provisa.api_source.fill_cache import fetch
        from provisa.api_source.openapi_endpoint import (
            batch_endpoint,
            held_key_fetches,
            keys_given,
        )
        from provisa.api_source.replica_read import PageLimitReached
        from provisa.openapi.by_keys import by_key

        if not keys:
            return []
        endpoint = state.api_endpoints.get((source.id, table.table_name))
        api_source = state.api_sources.get(source.id)
        if endpoint is None or api_source is None:
            raise UnsupportedSourceFetch(
                f"openapi source {source.id!r} table {table.table_name!r}: no registered endpoint "
                f"or api-source config to fetch from"
            )
        (key,) = pk_columns
        key_fetch = held_key_fetches(state, source.id, table.table_name).get(key)
        if key_fetch is None:
            raise UnsupportedSourceFetch(
                f"openapi source {source.id!r} table {table.table_name!r}: its spec has no "
                f"operation returning its rows for a list of {key!r}"
            )
        values = list(dict.fromkeys(k[0] for k in keys))
        size = key_fetch["batch"] or len(values)  # None: the operation bounds no batch
        call = batch_endpoint(endpoint, key_fetch)
        registered = [c.name for c in table.columns if not c.name.startswith("_nf_")]
        rows: list[dict] = []
        for start in range(0, len(values), size):
            batch = values[start : start + size]
            answered, cut = await fetch(call, api_source, keys_given(key_fetch, batch))
            if cut is not None:
                raise PageLimitReached(f"{source.id}.{table.table_name}", cut.max_pages, cut.rows)
            found = by_key(answered, key_fetch["key"])
            for value in batch:
                rows.extend(
                    {name: row.get(name) for name in registered} for row in found.get(value, [])
                )
        return rows

    return _load


def make_neo4j_keyed_loader(state: Any) -> AdapterKeyedLoader:
    """Build the neo4j keyed row-fetch (REQ-1865): wrap the table's registered ``query_template``
    with a ``WHERE <projected_pk_property> IN $keys`` filter (single-column PK only --
    ``provisa/cypher/query_template_filter.py`` raises loud on a composite one) and run it through
    the same ``call_api``/``neo4j_tx`` path ``make_openapi_loader`` already uses for the whole-table
    fetch -- the filter binds to a property the template itself already projects, never a name
    invented by the compiler's own SQL-facing convention (see that module's docstring)."""

    async def _load(
        source: Any, table: Any, pk_columns: list[str], keys: list[tuple[Any, ...]]
    ) -> list[dict]:
        from provisa.api_source.caller import answer_rows
        from provisa.api_source.contract import call_endpoint
        from provisa.cypher.query_template_filter import inject_keys_filter

        endpoint = state.api_endpoints.get((source.id, table.table_name))
        api_source = state.api_sources.get(source.id)
        if endpoint is None or api_source is None:
            raise UnsupportedSourceFetch(
                f"neo4j source {source.id!r} table {table.table_name!r}: no registered endpoint "
                f"or api-source config to fetch from"
            )
        if len(pk_columns) != 1:
            raise UnsupportedSourceFetch(
                f"neo4j source {source.id!r} table {table.table_name!r}: keyed fetch on a "
                f"composite PK {pk_columns!r} is not implemented"
            )
        wrapped_template = inject_keys_filter(endpoint.query_template, pk_columns[0])
        wrapped_endpoint = endpoint.model_copy(update={"query_template": wrapped_template})
        answer = await call_endpoint(
            wrapped_endpoint, api_source, {**endpoint.default_params, "keys": [k[0] for k in keys]}
        )
        return _whole(source, table, *answer_rows(wrapped_endpoint, answer))

    return _load


def make_sqlite_loader() -> AdapterLoader:
    """Build the sqlite row-fetch (REQ-1660): the table's registered data columns, read straight
    from the file through the sqlite connector. The engine never sees the file; the rows it reads
    are the landed replica this loader feeds."""
    from provisa.federation import connector_sqlite

    from provisa.federation.connector_duckdb import DuckDBSqliteConnector, location_kind

    def _remote(source: Any) -> dict | None:
        """REQ-1997: a SQLite file in a remote location, which the stdlib driver cannot open,
        is read through a scratch DuckDB connection attaching it read-only, as the DuckDB engine
        attaches it: its details, the sqlite extension, the location's extension and secret."""
        if location_kind(source.path) is None:
            return None
        details = DuckDBSqliteConnector().details(source)
        return {**details, "extension": "sqlite"}

    def _path(source: Any) -> str:
        from provisa.core.org_files import resolve_path
        from provisa.core.secrets import resolve_secrets

        path = getattr(source, "path", None)
        if not path:
            raise ValueError(f"sqlite source {source.id!r} has no path")
        # REQ-1919: the store keeps the path as written (``${env:PROVISA_DEMO_DIR}/x.sqlite``);
        # it is resolved here, at use. REQ-1997: a {files}/... path is read where it resolves.
        return resolve_path(resolve_secrets(path))

    def _select(table: Any, columns: list[str], remote: dict | None) -> exp.Select:
        """The SELECT of ``columns``: from the file's own table, or from the table of the
        scratch connection's attach of a remote file."""
        if remote is None:
            return _scratch_select(columns, exp.table_(table.table_name, quoted=True))
        return _scratch_select(columns, _attached(remote, "main", table.table_name))

    async def _load(source: Any, table: Any) -> list[dict]:
        path = _path(source)
        columns = [c.name for c in table.columns if getattr(c, "native_filter_type", None) is None]
        if not columns:
            return []
        remote = _remote(source)
        tree = _select(table, columns, remote)
        if remote is not None:
            return await asyncio.to_thread(
                _duckdb_extension_scratch_read, remote, _scratch_statement(tree)
            )
        return await asyncio.to_thread(connector_sqlite.execute_sync, path, _sqlite_text(tree))

    def _replica_source(source: Any, table: Any, columns: list[tuple[str, str]]) -> Any:
        from provisa.federation.replica_source import BlockingCursorSource

        path = _path(source)
        remote = _remote(source)
        tree = _select(table, [name for name, _ in columns], remote)
        if remote is not None:
            statement = _scratch_statement(tree)
            return BlockingCursorSource(
                lambda batch_rows: _duckdb_extension_scratch_batches(remote, statement, batch_rows),
                columns,
            )
        text = _sqlite_text(tree)
        return BlockingCursorSource(
            lambda batch_rows: connector_sqlite.iter_row_batches(path, text, batch_rows), columns
        )

    _load.replica_source = _replica_source  # type: ignore[attr-defined]
    return _load


def _scratch_select(columns: list[str], relation: exp.Expr) -> exp.Select:
    """The scratch read of ``columns`` (each quoted) from ``relation``, as a tree."""
    return exp.select(*(exp.column(c, quoted=True) for c in columns)).from_(relation)


def _attached(details: dict, schema: str, table: str) -> exp.Table:
    """``schema.table`` of the scratch connection's attach (``details["raw_alias"]``)."""
    return exp.table_(table, db=schema, catalog=details["raw_alias"], quoted=True)


def _scratch_statement(
    tree: exp.Expr,
    values: Sequence[object] = (),  # object-ok: the statement's bound values
) -> BoundStatement:
    """``tree`` written for the scratch DuckDB connection's ``?`` binding with ``values``
    (``$1`` first) at the one render (REQ-913): no value is written into its text."""
    from provisa.transpiler.transpile import Lowered

    return Lowered(tree, "duckdb", quote_identifiers=True).bound(QMARK, values)


def _sqlite_text(tree: exp.Expr) -> str:
    """``tree``, a read with no values, written once for the stdlib SQLite driver (REQ-913)."""
    from provisa.transpiler.transpile import Lowered

    return Lowered(tree, "sqlite", quote_identifiers=True).text()


def _run(conn: Any, statement: BoundStatement) -> Any:  # noqa: ANN401 -- a DuckDB cursor
    """``statement`` run on the scratch DuckDB connection, its values bound by ``?``."""
    if statement.values and statement.style != QMARK:
        raise TypeError(f"a {statement.style} statement was sent to the scratch DuckDB connection")
    return conn.execute(statement.text, list(statement.values))


def _scratch_attach(conn: Any, connector_details: dict) -> None:
    """Attach the source on a scratch connection: its connector's extension, then what its
    location needs (REQ-1997: the extension reaching a remote file, and its secret). A file DuckDB
    reads with a core function (a csv or parquet file, :func:`make_file_loader`) names no
    extension and has nothing to attach: only its location's needs are met."""
    from provisa.federation.duckdb_extensions import load_extension

    if "extension" in connector_details:
        load_extension(conn, connector_details["extension"])
    for ext in connector_details.get("extensions", ()):
        load_extension(conn, ext)
    if connector_details.get("secret_ddl"):
        conn.execute(connector_details["secret_ddl"])
    if "attach" in connector_details:
        conn.execute(connector_details["attach"])


def _scratch_detach(conn: Any, connector_details: dict) -> None:
    """DETACH what :func:`_scratch_attach` attached, before the scratch connection closes: the
    mssql extension keeps its pools in a process-wide registry that only a DETACH empties, so a
    close alone leaves the pool's sessions signed in to the server (R511-S6A)."""
    if "attach" in connector_details:
        detach = exp.Detach(this=exp.to_identifier(connector_details["raw_alias"], quoted=True))
        _run(conn, _scratch_statement(detach))


def _duckdb_extension_scratch_read(
    connector_details: dict, statement: BoundStatement
) -> list[dict]:
    """Read rows through a THROWAWAY in-memory DuckDB connection ATTACHed via a community
    extension's own ``details()`` DDL (REQ-1730) — for a source type DuckDB reaches only by
    extension (firebird, airport) and no other engine reaches at all, this is the only available
    reader: there is no separate Python client library for either wire protocol in this codebase
    (unlike sqlite's stdlib ``sqlite3``). Reusing the connector's own ``details()`` output (rather
    than re-deriving the ATTACH DSN here) means this can never drift from what the live federation
    engine actually runs. One-shot: opened, queried, closed — never shared with the app's own
    engine connection, so this can run regardless of which engine is currently active."""
    from provisa.core import engine_memory

    conn = engine_memory.connect()
    try:
        _scratch_attach(conn, connector_details)
        try:
            cursor = _run(conn, statement)
            columns = [d[0] for d in cursor.description]
            return [dict(zip(columns, row)) for row in cursor.fetchall()]
        finally:
            _scratch_detach(conn, connector_details)
    finally:
        conn.close()


def _duckdb_extension_scratch_batches(
    connector_details: dict, statement: BoundStatement, batch_rows: int
) -> Any:  # REQ-1915
    """:func:`_duckdb_extension_scratch_read` a batch at a time: the same throwaway connection,
    its cursor fetched ``batch_rows`` rows per step, closed when the iteration ends."""
    from provisa.core import engine_memory

    conn = engine_memory.connect()
    try:
        _scratch_attach(conn, connector_details)
        try:
            cursor = _run(conn, statement)
            names = [d[0] for d in cursor.description]
            while True:
                chunk = cursor.fetchmany(batch_rows)
                if not chunk:
                    return
                yield [dict(zip(names, row)) for row in chunk]
        finally:
            _scratch_detach(conn, connector_details)
    finally:
        conn.close()


#: The file types DuckDB reads with a core function, and that function (the DuckDB connectors'
#: own scanner views: ``DuckDBCsvConnector``, ``DuckDBParquetConnector``).
_FILE_READERS = {"csv": "read_csv_auto", "parquet": "read_parquet"}


def _floored_file_loader(source: Any, stype: str) -> AdapterLoader | None:
    """The reader of a csv or parquet source the operator floors, None for any other (#255).

    A floored source (``replicate: 0``, ``load_protected``; REQ-030/826/1141) has no live attach on
    any engine (REQ-1912), so its rows cannot be read through one; the file is read by
    :func:`make_file_loader`. A file source that is not floored keeps the engine's read of its
    attach, which copies a replica in place without its rows passing through Provisa."""
    from provisa.core.operator_floor import floor_setting

    if stype not in _FILE_READERS or floor_setting(source) is None:
        return None
    return make_file_loader(stype)


def _floored_server_loader(source: Any, stype: str) -> AdapterLoader | None:
    """The reader of a source served by its own pgwire server (AskAmerica, files, SharePoint, ...)
    that the operator floors, None for any other.

    A floored source has no live attach on any engine (REQ-1912), so an engine that would attach
    the type in place has no catalog of it to read; its rows are read through its server
    (``pgwire_replica.load_through_server``), as an engine with no connector for the type reads
    them (REQ-954). A source that is not floored keeps the engine's read of its attach."""
    from provisa.core.operator_floor import floor_setting
    from provisa.core.source_type_descriptor import types_with
    from provisa.federation.pgwire_replica import load_through_server

    if stype not in types_with("pgwire_replica") or floor_setting(source) is None:
        return None
    return load_through_server


def _mongodb_driver_loader(source: Any, stype: str, table: Any) -> AdapterLoader | None:
    """The driver reader of a MongoDB table no engine attach holds, None for any other.

    A floored source has no live attach on any engine (REQ-1912), so an engine that attaches
    MongoDB in place (DuckDB) has no catalog of it to read. A pipeline table (REQ-1980) is no
    collection of the attach: its rows are its pipeline's, which only the driver runs. Both are
    read over the driver, as on an engine with no MongoDB connector (:func:`make_mongodb_loader`,
    REQ-1730). Any other MongoDB table keeps the engine's read of its attach."""
    from provisa.core.operator_floor import floor_setting

    if stype != "mongodb":
        return None
    if floor_setting(source) is None and not getattr(table, "query_template", None):
        return None
    return make_mongodb_loader()


def make_file_loader(source_type: str) -> AdapterLoader:
    """Build the row-fetch of a csv or parquet file source (#255): the file read straight, through a
    scratch DuckDB connection, with the reader the DuckDB engine's own scanner view uses -- for a
    source floored to its replica (:func:`_floored_file_loader`), as a sqlite file is read by
    :func:`make_sqlite_loader`."""
    from provisa.core.org_files import resolve_path
    from provisa.core.secrets import resolve_secrets
    from provisa.federation.connector_duckdb import file_location_details

    reader = _FILE_READERS[source_type]

    def _plan(source: Any, columns: list[str]) -> tuple[dict, BoundStatement]:
        """The scratch connection's location needs and the SELECT of ``columns`` from the file,
        its path the reader's bound value (REQ-913)."""
        path = getattr(source, "path", None)
        if not path:
            raise ValueError(f"{source_type} source {source.id!r} has no path")
        # REQ-1919: the path is kept as written and resolved at use; REQ-1997: {files}/... is read
        # where it resolves.
        located = resolve_path(resolve_secrets(path))
        scan = exp.Table(
            this=exp.Anonymous(this=reader, expressions=[exp.Parameter(this=exp.Literal.number(1))])
        )
        return file_location_details(source), _scratch_statement(
            _scratch_select(columns, scan), [located]
        )

    async def _load(source: Any, table: Any) -> list[dict]:
        columns = [c.name for c in table.columns if getattr(c, "native_filter_type", None) is None]
        if not columns:
            return []
        details, statement = _plan(source, columns)
        return await asyncio.to_thread(_duckdb_extension_scratch_read, details, statement)

    def _replica_source(source: Any, table: Any, columns: list[tuple[str, str]]) -> Any:
        from provisa.federation.replica_source import BlockingCursorSource

        del table  # a file source's one table is the file
        details, statement = _plan(source, [name for name, _ in columns])
        return BlockingCursorSource(
            lambda batch_rows: _duckdb_extension_scratch_batches(details, statement, batch_rows),
            columns,
        )

    _load.replica_source = _replica_source  # type: ignore[attr-defined]
    return _load


def make_firebird_loader() -> AdapterLoader:
    """Build the firebird row-fetch (REQ-1730): no engine other than DuckDB reaches firebird at
    all (no Trino/pg connector exists), so landing is the ONLY way any other engine ever sees a
    firebird source's rows — read through a scratch DuckDB connection ATTACHed via the same
    `firebird` community extension DuckDBFirebirdConnector uses at query time."""
    from provisa.core.secrets import resolve_secrets
    from provisa.federation.connector_duckdb import DuckDBFirebirdConnector

    def _plan(source: Any, table: Any, columns: list[str]) -> tuple[dict, BoundStatement]:
        """The scratch connection's ATTACH details and the SELECT of ``columns``."""
        connector = DuckDBFirebirdConnector()
        # registered_sources() (registry_view.py) returns the PERSISTED password reference
        # (REQ-1695), never plaintext — the live engine's own ATTACH resolves it separately before
        # registering (schema_common.py's _register_source_on_engine), but this scratch read
        # builds its own DSN straight from `source`, so it must resolve here too. Reproduced live:
        # DuckDBFirebirdConnector.details() embeds `source.password` directly in the ATTACH DSN
        # (`firebird://user:{password}@host:port/path`) — unresolved, the ATTACH authenticates
        # with the literal "${secret:...}" string, which fails and lands zero rows with no
        # surfaced error (airport has no such bug: its DSN carries no credential at all).
        resolved_source = (
            source.model_copy(
                update={"password": resolve_secrets(source.password, credential=True)}
            )
            if source.password
            else source
        )
        details = connector.details(resolved_source)
        statement = _scratch_statement(
            _scratch_select(columns, _attached(details, table.schema_name, table.table_name))
        )
        details = {
            **details,
            "extension": connector.extension,
            "install_from_community": connector.install_from_community,
        }
        return details, statement

    async def _load(source: Any, table: Any) -> list[dict]:
        columns = [c.name for c in table.columns if getattr(c, "native_filter_type", None) is None]
        if not columns:
            return []
        details, statement = _plan(source, table, columns)
        return await asyncio.to_thread(_duckdb_extension_scratch_read, details, statement)

    def _replica_source(source: Any, table: Any, columns: list[tuple[str, str]]) -> Any:
        from provisa.federation.replica_source import BlockingCursorSource

        details, statement = _plan(source, table, [name for name, _ in columns])
        return BlockingCursorSource(
            lambda batch_rows: _duckdb_extension_scratch_batches(details, statement, batch_rows),
            columns,
        )

    _load.replica_source = _replica_source  # type: ignore[attr-defined]
    return _load


def make_airport_loader() -> AdapterLoader:
    """Build the airport row-fetch (REQ-1730): same rationale as firebird's own loader above — no
    engine but DuckDB reaches an Arrow Flight (airport) source live, so landing through a scratch
    DuckDB connection ATTACHed via the `airport` extension is the only reader available to any
    other engine."""
    from provisa.federation.connector_duckdb import DuckDBAirportConnector

    def _plan(source: Any, table: Any, columns: list[str]) -> tuple[dict, BoundStatement]:
        """The scratch connection's ATTACH details and the SELECT of ``columns``."""
        connector = DuckDBAirportConnector()
        details = connector.details(source)
        statement = _scratch_statement(
            _scratch_select(columns, _attached(details, table.schema_name, table.table_name))
        )
        details = {
            **details,
            "extension": connector.extension,
            "install_from_community": connector.install_from_community,
        }
        return details, statement

    async def _load(source: Any, table: Any) -> list[dict]:
        columns = [c.name for c in table.columns if getattr(c, "native_filter_type", None) is None]
        if not columns:
            return []
        details, statement = _plan(source, table, columns)
        return await asyncio.to_thread(_duckdb_extension_scratch_read, details, statement)

    def _replica_source(source: Any, table: Any, columns: list[tuple[str, str]]) -> Any:
        from provisa.federation.replica_source import BlockingCursorSource

        details, statement = _plan(source, table, [name for name, _ in columns])
        return BlockingCursorSource(
            lambda batch_rows: _duckdb_extension_scratch_batches(details, statement, batch_rows),
            columns,
        )

    _load.replica_source = _replica_source  # type: ignore[attr-defined]
    return _load


def make_pinot_loader() -> AdapterLoader:
    """Build the Pinot row-fetch (REQ-1730): a live SQL query over the broker's own query/sql
    endpoint, the same reader `native_tables`/discover-schema use for the picker. Wired only on an
    engine with no live Pinot connector (see build_adapter_loaders' `engine_attaches` gate) —
    Trino keeps scanning through TrinoPinotConnector."""
    from provisa.pinot.fetch import PinotConnection, fetch_rows

    async def _load(source: Any, table: Any) -> list[dict]:
        columns = [c.name for c in table.columns if getattr(c, "native_filter_type", None) is None]
        hints = getattr(source, "federation_hints", None) or {}
        conn = PinotConnection.build(source.host, source.port, hints.get("pinot_broker_url"))
        return await asyncio.to_thread(fetch_rows, conn, table.table_name, columns)

    def _replica_source(source: Any, table: Any, columns: list[tuple[str, str]]) -> Any:
        from provisa.federation.replica_spool import SpooledDocumentSource
        from provisa.pinot.fetch import iter_rows_spooled

        hints = getattr(source, "federation_hints", None) or {}
        conn = PinotConnection.build(source.host, source.port, hints.get("pinot_broker_url"))
        names = [name for name, _ in columns]
        return SpooledDocumentSource(
            lambda spooled: iter_rows_spooled(conn, table.table_name, names, spooled),
            columns,
            table=f"{source.id}.{table.table_name}",
        )

    _load.replica_source = _replica_source  # type: ignore[attr-defined]
    return _load


def make_pinot_keyed_loader() -> AdapterKeyedLoader:
    """The ``load_keys`` counterpart to :func:`make_pinot_loader` (REQ-1865): a bound
    ``WHERE pk IN (...)`` broker query instead of the whole-table scan."""
    from provisa.pinot.fetch import PinotConnection, fetch_rows_by_keys

    async def _load(
        source: Any, table: Any, pk_columns: list[str], keys: list[tuple[Any, ...]]
    ) -> list[dict]:
        if not keys:
            return []
        columns = [c.name for c in table.columns if getattr(c, "native_filter_type", None) is None]
        hints = getattr(source, "federation_hints", None) or {}
        conn = PinotConnection.build(source.host, source.port, hints.get("pinot_broker_url"))
        return await asyncio.to_thread(
            fetch_rows_by_keys, conn, table.table_name, columns, pk_columns, keys
        )

    return _load


def make_druid_loader() -> AdapterLoader:
    """Build the Druid row-fetch (REQ-1730): a live SQL query over the broker's own /druid/v2/sql
    endpoint, the same reader `native_tables`/discover-schema use for the picker. Wired only on an
    engine with no live Druid connector — Trino keeps scanning through TrinoDruidConnector."""
    from provisa.druid.fetch import DruidConnection, fetch_rows

    async def _load(source: Any, table: Any) -> list[dict]:
        columns = [c.name for c in table.columns if getattr(c, "native_filter_type", None) is None]
        conn = DruidConnection.build(source.host, source.port)
        return await asyncio.to_thread(fetch_rows, conn, table.table_name, columns)

    def _replica_source(source: Any, table: Any, columns: list[tuple[str, str]]) -> Any:
        from provisa.druid.fetch import iter_rows_spooled
        from provisa.federation.replica_spool import SpooledDocumentSource

        conn = DruidConnection.build(source.host, source.port)
        names = [name for name, _ in columns]
        return SpooledDocumentSource(
            lambda spooled: iter_rows_spooled(conn, table.table_name, names, spooled),
            columns,
            table=f"{source.id}.{table.table_name}",
        )

    _load.replica_source = _replica_source  # type: ignore[attr-defined]
    return _load


def make_druid_keyed_loader() -> AdapterKeyedLoader:
    """The ``load_keys`` counterpart to :func:`make_druid_loader` (REQ-1865): a bound
    ``WHERE pk IN (...)`` broker query instead of the whole-datasource scan."""
    from provisa.druid.fetch import DruidConnection, fetch_rows_by_keys

    async def _load(
        source: Any, table: Any, pk_columns: list[str], keys: list[tuple[Any, ...]]
    ) -> list[dict]:
        if not keys:
            return []
        columns = [c.name for c in table.columns if getattr(c, "native_filter_type", None) is None]
        conn = DruidConnection.build(source.host, source.port)
        return await asyncio.to_thread(
            fetch_rows_by_keys, conn, table.table_name, columns, pk_columns, keys
        )

    return _load


def make_hive_s3_loader() -> AdapterLoader:
    """Build the hive_s3 row-fetch (REQ-1730): a direct S3 Parquet read by Hive's own
    conventional table-directory layout — see provisa.hive.fetch's own module doc for why this is
    a documented narrowing, not a full Hive Metastore reader. Wired only on an engine with no live
    hive_s3 connector — Trino keeps scanning through TrinoHiveS3Connector."""
    from provisa.hive.fetch import HiveS3Connection, fetch_rows

    async def _load(source: Any, table: Any) -> list[dict]:
        columns = [c.name for c in table.columns if getattr(c, "native_filter_type", None) is None]
        conn = HiveS3Connection.build(getattr(source, "database", None), source.mapping or {})
        return await asyncio.to_thread(
            fetch_rows, conn, table.schema_name, table.table_name, columns
        )

    def _replica_source(source: Any, table: Any, columns: list[tuple[str, str]]) -> Any:
        from provisa.federation.replica_source import BlockingCursorSource
        from provisa.hive.fetch import iter_row_batches

        conn = HiveS3Connection.build(getattr(source, "database", None), source.mapping or {})
        names = [name for name, _ in columns]
        return BlockingCursorSource(
            lambda batch_rows: iter_row_batches(
                conn, table.schema_name, table.table_name, names, batch_rows
            ),
            columns,
        )

    _load.replica_source = _replica_source  # type: ignore[attr-defined]
    return _load


def make_hive_s3_keyed_loader() -> AdapterKeyedLoader:
    """The ``load_keys`` counterpart to :func:`make_hive_s3_loader` (REQ-1865): a bound
    ``WHERE pk IN (...)`` predicate over the same ``read_parquet`` files, instead of the full scan."""
    from provisa.hive.fetch import HiveS3Connection, fetch_rows_by_keys

    async def _load(
        source: Any, table: Any, pk_columns: list[str], keys: list[tuple[Any, ...]]
    ) -> list[dict]:
        if not keys:
            return []
        columns = [c.name for c in table.columns if getattr(c, "native_filter_type", None) is None]
        conn = HiveS3Connection.build(getattr(source, "database", None), source.mapping or {})
        return await asyncio.to_thread(
            fetch_rows_by_keys, conn, table.schema_name, table.table_name, columns, pk_columns, keys
        )

    return _load


def make_elasticsearch_loader() -> AdapterLoader:
    """Build the Elasticsearch row-fetch (REQ-1672): the table's registered data columns, read from
    the index over HTTP (scroll) and landed like any other fetched source. Wired only on an engine
    with no Elasticsearch connector of its own; Trino keeps scanning through its connector."""
    from provisa.core.secrets import resolve_secrets
    from provisa.elasticsearch.fetch import ESConnection, fetch_rows, table_index_and_columns

    async def _load(source: Any, table: Any) -> list[dict]:
        mapping = getattr(source, "mapping", None) or {}
        conn = ESConnection.build(
            resolve_secrets(getattr(source, "host", "") or "localhost"),
            int(getattr(source, "port", 0) or 9200),
            tls=bool(mapping.get("tls", False)),
            username=getattr(source, "username", None) or None,
            password=resolve_secrets(getattr(source, "password", "") or "", credential=True)
            or None,
        )
        if getattr(table, "query_template", None):
            # REQ-2017: a native search is read by running its search.
            from provisa.elasticsearch.native_table import whole_batches

            return await asyncio.to_thread(
                lambda: [r for b in whole_batches(conn, table, 1000) for r in b]
            )
        names = [c.name for c in table.columns if getattr(c, "native_filter_type", None) is None]
        if not names:
            return []

        def _read() -> list[dict]:
            index, columns = table_index_and_columns(conn, mapping, table.table_name, names)
            return fetch_rows(conn, index, columns)

        return await asyncio.to_thread(_read)

    def _replica_source(source: Any, table: Any, columns: list[tuple[str, str]]) -> Any:
        from provisa.elasticsearch.fetch import iter_row_batches
        from provisa.federation.replica_source import BlockingCursorSource

        mapping = getattr(source, "mapping", None) or {}
        conn = ESConnection.build(
            resolve_secrets(getattr(source, "host", "") or "localhost"),
            int(getattr(source, "port", 0) or 9200),
            tls=bool(mapping.get("tls", False)),
            username=getattr(source, "username", None) or None,
            password=resolve_secrets(getattr(source, "password", "") or "", credential=True)
            or None,
        )
        if getattr(table, "query_template", None):
            # REQ-2017: a native search's replica is its search's rows.
            from provisa.elasticsearch.native_table import whole_batches

            return BlockingCursorSource(
                lambda batch_rows: whole_batches(conn, table, batch_rows), columns
            )
        names = [name for name, _ in columns]

        def _batches(batch_rows: int) -> Any:
            index, paths = table_index_and_columns(conn, mapping, table.table_name, names)
            return iter_row_batches(conn, index, paths, batch_rows)

        return BlockingCursorSource(_batches, columns)

    _load.replica_source = _replica_source  # type: ignore[attr-defined]
    return _load


def make_elasticsearch_keyed_loader() -> AdapterKeyedLoader:
    """The ``load_keys`` counterpart to :func:`make_elasticsearch_loader` (REQ-1865): a bound
    ``terms``/``bool`` query instead of the whole-index scroll."""
    from provisa.core.secrets import resolve_secrets
    from provisa.elasticsearch.fetch import (
        ESConnection,
        fetch_rows_by_keys,
        table_index_and_columns,
    )

    async def _load(
        source: Any, table: Any, pk_columns: list[str], keys: list[tuple[Any, ...]]
    ) -> list[dict]:
        if not keys:
            return []
        mapping = getattr(source, "mapping", None) or {}
        conn = ESConnection.build(
            resolve_secrets(getattr(source, "host", "") or "localhost"),
            int(getattr(source, "port", 0) or 9200),
            tls=bool(mapping.get("tls", False)),
            username=getattr(source, "username", None) or None,
            password=resolve_secrets(getattr(source, "password", "") or "", credential=True)
            or None,
        )
        names = [c.name for c in table.columns if getattr(c, "native_filter_type", None) is None]
        if not names:
            return []

        def _read() -> list[dict]:
            index, columns = table_index_and_columns(conn, mapping, table.table_name, names)
            return fetch_rows_by_keys(conn, index, columns, pk_columns, keys)

        return await asyncio.to_thread(_read)

    return _load


def make_redis_loader() -> AdapterLoader:
    """Build the Redis row-fetch (REQ-1675): the table's keys (its prefix, or the mapping DSL's
    pattern) read as rows over redis-py and landed like any other fetched source. Wired only on an
    engine with no live Redis connector of its own; Trino keeps scanning through its connector."""
    from provisa.core.secrets import resolve_secrets
    from provisa.redis.fetch import RedisConnection, fetch_rows

    async def _load(source: Any, table: Any) -> list[dict]:
        mapping = getattr(source, "mapping", None) or {}
        conn = RedisConnection(
            host=resolve_secrets(getattr(source, "host", "") or "localhost"),
            port=int(getattr(source, "port", 0) or 6379),
            password=resolve_secrets(getattr(source, "password", "") or "", credential=True)
            or None,
        )
        names = [c.name for c in table.columns if getattr(c, "native_filter_type", None) is None]
        if not names:
            return []
        return await asyncio.to_thread(fetch_rows, conn, mapping, table.table_name, names)

    def _replica_source(source: Any, table: Any, columns: list[tuple[str, str]]) -> Any:
        from provisa.federation.replica_source import BlockingCursorSource
        from provisa.redis.fetch import iter_row_batches

        mapping = getattr(source, "mapping", None) or {}
        conn = RedisConnection(
            host=resolve_secrets(getattr(source, "host", "") or "localhost"),
            port=int(getattr(source, "port", 0) or 6379),
            password=resolve_secrets(getattr(source, "password", "") or "", credential=True)
            or None,
        )
        names = [name for name, _ in columns]
        return BlockingCursorSource(
            lambda batch_rows: iter_row_batches(conn, mapping, table.table_name, names, batch_rows),
            columns,
        )

    _load.replica_source = _replica_source  # type: ignore[attr-defined]
    return _load


def make_redis_keyed_loader() -> AdapterKeyedLoader:
    """The ``load_keys`` counterpart to :func:`make_redis_loader` (REQ-1865). Redis has no server-
    side ``WHERE``-style predicate over a key-value table's rows, so this filters client-side after
    the same whole-table scan ``fetch_rows`` already runs — correct (never reads the self-
    referential landed replica :func:`make_redis_loader`'s absence used to force), but not a true
    pushdown: still one full key-scan per call, just not a full LAND. Redis tables are small demo/
    ops-key-space scale in every registered use so far; a true single-key ``GET``/``HGETALL`` per
    requested key would need the pattern's own placeholder position (not just its prefix) to
    reconstruct a real key from a bare column value, which the mapping DSL does not expose today."""
    from provisa.core.secrets import resolve_secrets
    from provisa.redis.fetch import RedisConnection, fetch_rows

    async def _load(
        source: Any, table: Any, pk_columns: list[str], keys: list[tuple[Any, ...]]
    ) -> list[dict]:
        if not keys:
            return []
        mapping = getattr(source, "mapping", None) or {}
        conn = RedisConnection(
            host=resolve_secrets(getattr(source, "host", "") or "localhost"),
            port=int(getattr(source, "port", 0) or 6379),
            password=resolve_secrets(getattr(source, "password", "") or "", credential=True)
            or None,
        )
        names = [c.name for c in table.columns if getattr(c, "native_filter_type", None) is None]
        if not names:
            return []
        rows = await asyncio.to_thread(fetch_rows, conn, mapping, table.table_name, names)
        wanted = {key for key in keys}
        return [row for row in rows if tuple(row.get(c) for c in pk_columns) in wanted]

    return _load


def _clickhouse_statement(
    driver: Any,
    names: list[str],
    table: Any,
    where: exp.Expr | None = None,
    values: list[Any] | None = None,
) -> BoundStatement:
    """``SELECT <names> FROM "<table>" [WHERE <where>]`` as a tree, written for the ClickHouse
    driver with ``values`` (``$1`` first) at the one render (REQ-913)."""
    from provisa.transpiler.transpile import Lowered

    tree = exp.select(*(exp.column(n, quoted=True) for n in names)).from_(
        exp.table_(table.table_name, quoted=True)
    )
    if where is not None:
        tree = tree.where(where)
    return Lowered(tree, "clickhouse").bound(driver.bind_style, values or [])


def make_clickhouse_loader() -> AdapterLoader:
    """Build the ClickHouse row-fetch (REQ-1730 gap): the table's registered data columns,
    SELECTed from ``<database>.<table>`` over the same ``ClickHouseDriver`` (HTTP via
    clickhouse-connect) the DIRECT route already uses, and landed like any other fetched source.
    Wired only on an engine with no live ClickHouse connector of its own (DuckDB has none — only
    the ClickHouse federation ENGINE itself reads it live).

    Before this loader existed, ClickHouse fell through to ``SourceRowLoader``'s generic
    ``SELECT * FROM {per_source_catalog}...`` engine-scan fallback, the same assumption
    make_mongodb_loader's docstring describes failing for Mongo on every self-only engine. For
    ClickHouse that fallback's catalog reference resolves to the LANDED REPLICA'S OWN address
    (there is no live attach for the fallback to read instead), so a land read back its own
    still-empty replica, inserted zero rows, and reported success — confirmed live (perf-bench
    federated_join: order_events landed with last_refresh_ok=True but the physical replica held
    0 rows against a real 60M-row ClickHouse source)."""
    from provisa.core.secrets import resolve_secrets
    from provisa.executor.drivers.clickhouse import ClickHouseDriver

    async def _load(source: Any, table: Any) -> list[dict]:
        names = [c.name for c in table.columns if getattr(c, "native_filter_type", None) is None]
        if not names:
            return []
        driver = ClickHouseDriver()
        driver.configure(getattr(source, "federation_hints", None) or {})
        await driver.connect(
            resolve_secrets(getattr(source, "host", "") or "localhost"),
            int(getattr(source, "port", 0) or 8123),
            getattr(source, "database", None) or table.schema_name,
            getattr(source, "username", None) or "default",
            resolve_secrets(getattr(source, "password", "") or "", credential=True),
        )
        try:
            result = await driver.execute(_clickhouse_statement(driver, names, table))
            return [dict(zip(result.column_names, row)) for row in result.rows]
        finally:
            await driver.close()

    def _replica_source(source: Any, table: Any, columns: list[tuple[str, str]]) -> Any:
        from provisa.federation.replica_source import ArrowStreamSource

        names = [name for name, _ in columns]

        async def _open() -> Any:
            # A driver of its own for the stream, opened here and closed when the stream ends.
            driver = ClickHouseDriver()
            driver.configure(getattr(source, "federation_hints", None) or {})
            await driver.connect(
                resolve_secrets(getattr(source, "host", "") or "localhost"),
                int(getattr(source, "port", 0) or 8123),
                getattr(source, "database", None) or table.schema_name,
                getattr(source, "username", None) or "default",
                resolve_secrets(getattr(source, "password", "") or "", credential=True),
            )
            statement = _clickhouse_statement(driver, names, table)
            return (lambda: driver.iter_arrow_batches(statement)), driver.close

        return ArrowStreamSource(_open)

    _load.replica_source = _replica_source  # type: ignore[attr-defined]
    return _load


def make_clickhouse_keyed_loader() -> AdapterKeyedLoader:
    """Build the ClickHouse keyed row-fetch (REQ-1865): the ``load_keys`` counterpart to
    :func:`make_clickhouse_loader`, needed for a ``row_materialize`` ClickHouse table reached via
    key-pushdown. Without this, ``SourceRowLoader.load_keys``'s generic ``adapter_fetch``-else
    fallback (below) reads the SAME self-referential landed-replica address ``make_clickhouse_loader``
    was written to stop ``load`` from reading -- confirmed live: with only the whole-table loader
    fixed, opting ``order_events`` into ``row_materialize`` still landed zero rows, because
    ``pushdown_row_materialize`` calls ``load_keys``, not ``load``, and ``load_keys`` had the
    identical unfixed gap. The row dicts are the Arrow fetch's (:func:`make_clickhouse_keyed_arrow_loader`)."""
    fetch = make_clickhouse_keyed_arrow_loader()

    async def _load(
        source: Any, table: Any, pk_columns: list[str], keys: list[tuple[Any, ...]]
    ) -> list[dict]:
        if not keys:
            return []
        return (await fetch(source, table, pk_columns, keys)).to_pylist()

    return _load


def make_clickhouse_keyed_arrow_loader() -> AdapterKeyedLoader:
    """The ClickHouse keyed fetch as one ``pyarrow.Table`` (REQ-1865): the table's registered data
    columns for exactly ``keys``, read in ClickHouse's native Arrow format -- no per-row Python
    objects. Confirmed live: large_federated_join's ~3M keyed order_events rows spent ~45s as
    Python rows (result tuples, dicts, a pandas frame) between ClickHouse and the store."""
    import pyarrow as pa

    from provisa.core.secrets import resolve_secrets
    from provisa.executor.drivers.clickhouse import ClickHouseDriver

    async def _load(
        source: Any, table: Any, pk_columns: list[str], keys: list[tuple[Any, ...]]
    ) -> Any:
        names = [c.name for c in table.columns if getattr(c, "native_filter_type", None) is None]
        if not keys or not names:
            return pa.table({n: pa.array([], pa.null()) for n in names})
        driver = ClickHouseDriver()
        driver.configure(getattr(source, "federation_hints", None) or {})
        await driver.connect(
            resolve_secrets(getattr(source, "host", "") or "localhost"),
            int(getattr(source, "port", 0) or 8123),
            getattr(source, "database", None) or table.schema_name,
            getattr(source, "username", None) or "default",
            resolve_secrets(getattr(source, "password", "") or "", credential=True),
        )
        try:
            parts = [
                await driver.execute_arrow(
                    _clickhouse_statement(driver, names, table, where, bound)
                )
                for where, bound in _pk_in_clauses_within(
                    pk_columns, keys, _CLICKHOUSE_MAX_IN_CLAUSE_CHARS
                )
            ]
            return _clickhouse_arrow_temporals(pa.concat_tables(parts), table.columns)
        finally:
            await driver.close()

    return _load


def _clickhouse_arrow_temporals(data: Any, columns: list[Any]) -> Any:
    """ClickHouse's Arrow output encodes ``DateTime`` as uint32 epoch seconds and ``Date`` as
    uint16 epoch days (no output setting changes this; ``DateTime64`` alone arrives as an Arrow
    timestamp) -- confirmed live: landing order_events.event_ts failed "Unimplemented type for cast
    (UINTEGER -> TIMESTAMP)". A column the registry declares temporal is re-typed to the Arrow
    temporal it encodes: naive UTC ``timestamp[s]``, or ``date32``."""
    import pyarrow as pa

    declared = {c.name: (c.data_type or "").lower() for c in columns}
    for i, field in enumerate(data.schema):
        kind = declared.get(field.name, "")
        if pa.types.is_uint32(field.type) and kind.startswith(("timestamp", "datetime")):
            via, target = pa.int64(), pa.timestamp("s")
        elif pa.types.is_uint16(field.type) and kind == "date":
            via, target = pa.int32(), pa.date32()
        else:
            continue
        data = data.set_column(i, field.name, data.column(i).cast(via).cast(target))
    return data


# ClickHouse rejects any statement longer than its server-side ``max_query_size`` (default 262144
# bytes) with "Max query size exceeded". Confirmed live: large_federated_join's 1..1M order_id key
# set (~7 MB of IN list) failed every keyed fetch. The margin leaves room for the SELECT list.
_CLICKHOUSE_MAX_IN_CLAUSE_CHARS = 200_000


def _bound_in_clause(
    pk_columns: list[str], keys: list[tuple[Any, ...]]
) -> tuple[exp.Expr, list[Any]]:
    """:func:`_pk_in` with each key value a parameter node (``$1`` first), and the values in
    order: the driver binds them, escaping each for the source, so no value is written into the
    text (REQ-913)."""
    bound: list[Any] = []

    def _slot(value: Any) -> exp.Expr:
        bound.append(value)
        return exp.Parameter(this=exp.Literal.number(len(bound)))

    if len(pk_columns) == 1:
        target: exp.Expr = exp.column(pk_columns[0], quoted=True)
        values = [_slot(k[0]) for k in keys]
    else:
        target = exp.Tuple(expressions=[exp.column(c, quoted=True) for c in pk_columns])
        values = [exp.Tuple(expressions=[_slot(v) for v in key]) for key in keys]
    return exp.In(this=target, expressions=values), bound


def _bound_chars(value: Any) -> int:
    """At most how many characters ``value`` takes once the driver has bound it: a number as
    written; any other value quoted, with every character possibly escaped."""
    if isinstance(value, (bool, int, float)) or value is None:
        return len(str(value)) + 2
    return 2 * len(str(value)) + 2


def _pk_in_clauses_within(
    pk_columns: list[str], keys: list[tuple[Any, ...]], max_chars: int
) -> list[tuple[exp.Expr, list[Any]]]:
    """Predicates that together name exactly ``keys``, each key once, each rendering to at most
    ``max_chars``. A run of three or more consecutive integers of a single-column key is one
    ``BETWEEN`` -- over integers it names exactly the run's members -- and the rest are
    ``_bound_in_clause`` batches. Confirmed live: large_federated_join's 1..1M order_id keys as IN
    batches were 35 statements of ~200 KB whose parameter-comment scan alone took ~20s; as a
    run they are one statement."""
    clauses: list[tuple[exp.Expr, list[Any]]] = []
    if len(pk_columns) == 1 and keys and all(type(k[0]) is int for k in keys):
        runs, singles = _integer_runs(sorted({k[0] for k in keys}))
        col = pk_columns[0]
        part: list[exp.Expr] = []
        size = 0
        for lo, hi in runs:
            # Written '"col" BETWEEN lo AND hi': its length, without writing it.
            chars = len(col) + len(str(lo)) + len(str(hi)) + 16
            if part and size + chars + 4 > max_chars:
                clauses.append((exp.paren(exp.or_(*part)), []))
                part, size = [], 0
            part.append(
                exp.Between(
                    this=exp.column(col, quoted=True),
                    low=exp.Literal.number(lo),
                    high=exp.Literal.number(hi),
                )
            )
            size += chars + 4
        if part:
            clauses.append((exp.paren(exp.or_(*part)), []))
        keys = [(v,) for v in singles]
    batch: list[tuple[Any, ...]] = []
    size = 0
    for key in keys:
        key_chars = sum(_bound_chars(v) + 2 for v in key) + 4
        if batch and size + key_chars > max_chars:
            clauses.append(_bound_in_clause(pk_columns, batch))
            batch, size = [], 0
        batch.append(key)
        size += key_chars
    if batch:
        clauses.append(_bound_in_clause(pk_columns, batch))
    return clauses


def _integer_runs(values: list[int]) -> tuple[list[tuple[int, int]], list[int]]:
    """Split sorted distinct ``values`` into runs of three or more consecutive integers
    (``(first, last)``) and the values left over."""
    runs: list[tuple[int, int]] = []
    singles: list[int] = []
    i = 0
    while i < len(values):
        j = i
        while j + 1 < len(values) and values[j + 1] == values[j] + 1:
            j += 1
        if j - i >= 2:
            runs.append((values[i], values[j]))
        else:
            singles.extend(values[i : j + 1])
        i = j + 1
    return runs, singles


def _mongodb_columns(table: Any) -> list[tuple[str, str]]:
    """The table's registered data columns as (name, document path): a column with no ``path``
    is the document field of its own name."""
    return [
        (c.name, c.path or c.name)
        for c in table.columns
        if getattr(c, "native_filter_type", None) is None
    ]


def _mongodb_database(source: Any, table: Any) -> str:
    """The database a table is read from: the source's, its secret references resolved here at use
    as the live read resolves them (``mongodb.pipeline_table.read``), else the table's schema."""
    from provisa.core.secrets import resolve_secrets

    database = getattr(source, "database", None)
    return resolve_secrets(database) if database else table.schema_name


def make_mongodb_loader() -> AdapterLoader:
    """Build the MongoDB row-fetch (REQ-1730): the table's registered data columns, projected from
    ``<database>.<collection>`` over pymongo and landed like any other fetched source. Wired only on
    an engine with no live MongoDB connector of its own; Trino keeps scanning through its own
    connector (``TrinoMongoConnector``). Same gap REQ-1672/1675/1676 already closed for
    Elasticsearch/Redis/Cassandra — every self-only warehouse engine (Snowflake, BigQuery,
    Databricks, mssql/Fabric/Synapse) and DuckDB itself had no live MongoDB reach at all, so
    ``SourceRowLoader``'s generic ``SELECT * FROM {per_source_catalog}...`` engine-scan assumption
    (this module's own fallback, below) always failed for mongodb on any of them — unexercised
    until REQ-1730's engine-swap harness first queried a mongodb source under one live."""
    from provisa.mongodb.fetch import MongoConnection, fetch_rows

    async def _load(source: Any, table: Any) -> list[dict]:
        conn = MongoConnection.from_source(source)
        database = _mongodb_database(source, table)
        if getattr(table, "query_template", None):
            # REQ-1980: a pipeline table is read by running its pipeline.
            from provisa.mongodb.pipeline_table import whole_batches

            return await asyncio.to_thread(
                lambda: [r for b in whole_batches(conn, database, table, 1000) for r in b]
            )
        columns = _mongodb_columns(table)
        if not columns:
            return []
        return await asyncio.to_thread(fetch_rows, conn, database, table.table_name, columns)

    def _replica_source(source: Any, table: Any, columns: list[tuple[str, str]]) -> Any:
        from provisa.federation.replica_source import BlockingCursorSource
        from provisa.mongodb.fetch import iter_row_batches

        conn = MongoConnection.from_source(source)
        database = _mongodb_database(source, table)
        if getattr(table, "query_template", None):
            # REQ-1980: a pipeline table's replica is its pipeline's rows.
            from provisa.mongodb.pipeline_table import whole_batches

            return BlockingCursorSource(
                lambda batch_rows: whole_batches(conn, database, table, batch_rows), columns
            )
        paths = dict(_mongodb_columns(table))
        read = [(name, paths[name]) for name, _ in columns]
        return BlockingCursorSource(
            lambda batch_rows: iter_row_batches(conn, database, table.table_name, read, batch_rows),
            columns,
        )

    _load.replica_source = _replica_source  # type: ignore[attr-defined]
    return _load


def make_mongodb_keyed_loader() -> AdapterKeyedLoader:
    """The ``load_keys`` counterpart to :func:`make_mongodb_loader` (REQ-1865): a bound
    ``$in``/``$or`` filter instead of the whole-collection scan."""
    from provisa.mongodb.fetch import MongoConnection, fetch_rows_by_keys

    async def _load(
        source: Any, table: Any, pk_columns: list[str], keys: list[tuple[Any, ...]]
    ) -> list[dict]:
        if not keys:
            return []
        conn = MongoConnection.from_source(source)
        database = _mongodb_database(source, table)
        columns = _mongodb_columns(table)
        if not columns:
            return []
        return await asyncio.to_thread(
            fetch_rows_by_keys, conn, database, table.table_name, columns, pk_columns, keys
        )

    return _load


def _kafka_connection(source: Any) -> Any:
    """The source's brokers and its TLS and SASL settings (REQ-147), resolved at use."""
    from provisa.core.secrets import resolve_secrets
    from provisa.kafka.fetch import KafkaConnection
    from provisa.kafka.security import KafkaSecurity

    return KafkaConnection.build(
        resolve_secrets(getattr(source, "host", "") or "localhost"),
        getattr(source, "port", None),
        KafkaSecurity.of_settings(
            username=getattr(source, "username", None),
            password=getattr(source, "password", None),
            hints=getattr(source, "federation_hints", None),
        ),
    )


def make_kafka_loader() -> AdapterLoader:
    """Build the Kafka row-fetch (REQ-1730): every message currently on the topic, drained via
    aiokafka and landed like any other fetched source. Wired only on an engine with no live Kafka
    connector of its own; Trino keeps scanning through its own connector (``TrinoKafkaConnector`,
    itself only reachable when a Confluent Schema Registry is configured). Same gap
    REQ-1672/1675/1676/(this REQ's own mongodb loader) already closed for
    Elasticsearch/Redis/Cassandra/MongoDB — every self-only warehouse engine and DuckDB itself had
    no live Kafka reach at all. ``kafka.fetch``'s own module doc explains the "current rows of an
    unbounded log" semantics this loader relies on."""
    from provisa.kafka.fetch import fetch_rows

    async def _load(source: Any, table: Any) -> list[dict]:
        conn = _kafka_connection(source)
        names = [c.name for c in table.columns if getattr(c, "native_filter_type", None) is None]
        if not names:
            return []
        return await fetch_rows(conn, table.table_name, names)

    def _replica_source(source: Any, table: Any, columns: list[tuple[str, str]]) -> Any:
        from provisa.federation.replica_source import CursorSource
        from provisa.kafka import landed_offsets
        from provisa.kafka.fetch import iter_row_batches

        conn = _kafka_connection(source)
        names = [name for name, _ in columns]
        # REQ-1733: a build lands the table; it records where it stopped, and the table's
        # listener (or pipeline) starts there. A read that lands nothing records nothing.
        landed = landed_offsets.landed_group(source.id)
        return CursorSource(
            lambda _batch_rows: iter_row_batches(conn, table.table_name, names, landed=landed),
            columns,
        )

    def _sample_source(source: Any, table: Any, columns: list[tuple[str, str]]) -> Any:
        # REQ-2282: a read that lands nothing, so it records no landed offset.
        from provisa.federation.replica_source import CursorSource
        from provisa.kafka.fetch import iter_row_batches

        conn = _kafka_connection(source)
        names = [name for name, _ in columns]
        return CursorSource(
            lambda _batch_rows: iter_row_batches(conn, table.table_name, names), columns
        )

    _load.replica_source = _replica_source  # type: ignore[attr-defined]
    _load.sample_source = _sample_source  # type: ignore[attr-defined]
    return _load


def make_kafka_keyed_loader() -> AdapterKeyedLoader:
    """The ``load_keys`` counterpart to :func:`make_kafka_loader` (REQ-1865). A topic has no
    server-side ``WHERE``, and there is no cheaper access pattern than draining it — Kafka's own
    `fetch_rows` docstring calls this "current rows of an unbounded log" for the same reason
    :func:`make_kafka_loader` already has to drain the whole topic every whole-table call. Filters
    client-side after that same drain: correct (never reads the self-referential landed replica the
    absence of a keyed loader used to force), no worse than the whole-table load it replaces."""
    from provisa.kafka.fetch import fetch_rows

    async def _load(
        source: Any, table: Any, pk_columns: list[str], keys: list[tuple[Any, ...]]
    ) -> list[dict]:
        if not keys:
            return []
        conn = _kafka_connection(source)
        names = [c.name for c in table.columns if getattr(c, "native_filter_type", None) is None]
        if not names:
            return []
        rows = await fetch_rows(conn, table.table_name, names)
        wanted = {key for key in keys}
        return [row for row in rows if tuple(row.get(c) for c in pk_columns) in wanted]

    return _load


def make_cassandra_loader() -> AdapterLoader:
    """Build the Cassandra row-fetch (REQ-1676): the table's registered data columns, SELECTed from
    ``<keyspace>.<table>`` over CQL and landed like any other fetched source. Wired only on an engine
    with no live Cassandra connector of its own; Trino keeps scanning through its connector."""
    from provisa.cassandra.fetch import CassandraConnection, fetch_rows
    from provisa.core.secrets import resolve_secrets

    async def _load(source: Any, table: Any) -> list[dict]:
        conn = CassandraConnection.build(
            resolve_secrets(getattr(source, "host", "") or "localhost"),
            int(getattr(source, "port", 0) or 9042),
            username=getattr(source, "username", None) or None,
            password=resolve_secrets(getattr(source, "password", "") or "", credential=True)
            or None,
        )
        names = [c.name for c in table.columns if getattr(c, "native_filter_type", None) is None]
        if not names:
            return []
        return await asyncio.to_thread(fetch_rows, conn, table.schema_name, table.table_name, names)

    def _replica_source(source: Any, table: Any, columns: list[tuple[str, str]]) -> Any:
        from provisa.cassandra.fetch import iter_row_batches
        from provisa.federation.replica_source import BlockingCursorSource

        conn = CassandraConnection.build(
            resolve_secrets(getattr(source, "host", "") or "localhost"),
            int(getattr(source, "port", 0) or 9042),
            username=getattr(source, "username", None) or None,
            password=resolve_secrets(getattr(source, "password", "") or "", credential=True)
            or None,
        )
        names = [name for name, _ in columns]
        return BlockingCursorSource(
            lambda batch_rows: iter_row_batches(
                conn, table.schema_name, table.table_name, names, batch_rows
            ),
            columns,
        )

    _load.replica_source = _replica_source  # type: ignore[attr-defined]
    return _load


def make_cassandra_keyed_loader() -> AdapterKeyedLoader:
    """The ``load_keys`` counterpart to :func:`make_cassandra_loader` (REQ-1865): a bound
    ``WHERE pk IN %s`` predicate instead of the whole-table page scan."""
    from provisa.cassandra.fetch import CassandraConnection, fetch_rows_by_keys
    from provisa.core.secrets import resolve_secrets

    async def _load(
        source: Any, table: Any, pk_columns: list[str], keys: list[tuple[Any, ...]]
    ) -> list[dict]:
        if not keys:
            return []
        conn = CassandraConnection.build(
            resolve_secrets(getattr(source, "host", "") or "localhost"),
            int(getattr(source, "port", 0) or 9042),
            username=getattr(source, "username", None) or None,
            password=resolve_secrets(getattr(source, "password", "") or "", credential=True)
            or None,
        )
        names = [c.name for c in table.columns if getattr(c, "native_filter_type", None) is None]
        if not names:
            return []
        return await asyncio.to_thread(
            fetch_rows_by_keys, conn, table.schema_name, table.table_name, names, pk_columns, keys
        )

    return _load


def make_prometheus_loader() -> AdapterLoader:
    """Build the Prometheus row-fetch (REQ-1689): the metric's samples over the table's range, read
    from the HTTP API and landed like any other fetched source. Wired only on an engine with no live
    Prometheus connector of its own; Trino keeps scanning through its connector."""
    from provisa.core.secrets import resolve_secrets
    from provisa.prometheus.fetch import PrometheusConnection, fetch_rows
    from provisa.prometheus.source import endpoint_url

    async def _load(source: Any, table: Any) -> list[dict]:
        mapping = getattr(source, "mapping", None) or {}
        conn = PrometheusConnection.build(
            resolve_secrets(
                endpoint_url(getattr(source, "host", None), getattr(source, "port", None), mapping)
            ),
            token=resolve_secrets(getattr(source, "password", "") or "", credential=True) or None,
        )
        names = [c.name for c in table.columns if getattr(c, "native_filter_type", None) is None]
        if not names:
            return []
        return await asyncio.to_thread(fetch_rows, conn, mapping, table.table_name, names)

    def _replica_source(source: Any, table: Any, columns: list[tuple[str, str]]) -> Any:
        from provisa.federation.replica_spool import SpooledDocumentSource
        from provisa.prometheus.fetch import iter_rows_spooled

        mapping = getattr(source, "mapping", None) or {}
        conn = PrometheusConnection.build(
            resolve_secrets(
                endpoint_url(getattr(source, "host", None), getattr(source, "port", None), mapping)
            ),
            token=resolve_secrets(getattr(source, "password", "") or "", credential=True) or None,
        )
        names = [name for name, _ in columns]
        return SpooledDocumentSource(
            lambda spooled: iter_rows_spooled(conn, mapping, table.table_name, names, spooled),
            columns,
            table=f"{source.id}.{table.table_name}",
        )

    _load.replica_source = _replica_source  # type: ignore[attr-defined]
    return _load


def make_rss_loader() -> AdapterLoader:
    """Build the RSS/Atom row-fetch (REQ-342/1741): the feed's current items, read over HTTP and
    landed like any other fetched source.

    Unlike kafka/websocket (REQ-1733, a separate CDC-landing task per table via push_wiring.py),
    rss has no push transport to drain — it is a POLL source, so it goes through this generic
    adapter_loaders seam instead. Before this loader existed, "rss" was in ``adapter_fetch``
    with no entry in ``build_adapter_loaders``, so every poll of an rss table raised
    ``UnsupportedSourceFetch`` and nothing ever landed — the REQ-1739 form field had a mechanism
    (RSSNotificationProvider, unit-tested) that nothing at boot ever wired to the landing path,
    exactly the gap REQ-1733's own docstring called out for kafka/websocket before that fix.

    A fresh, watermark-less ``RSSNotificationProvider`` is built per call so ``poll_once`` returns
    the FULL current snapshot (matching ``SourceRowLoader.load``'s "ignores claimed events, returns
    a full snapshot" contract) rather than only items new since a prior call's in-memory watermark,
    which a stateless per-call provider could never carry between polls anyway."""
    from provisa.core.secrets import resolve_secrets
    from provisa.subscriptions.rss_provider import RSSNotificationProvider

    def _feed_url(source: Any) -> str:
        hints = getattr(source, "federation_hints", None) or {}
        feed_url = hints.get("feed_url")
        if feed_url:
            return resolve_secrets(feed_url)
        use_ssl = str(hints.get("use_ssl", "true")).lower() == "true"
        scheme = "https" if use_ssl else "http"
        path = getattr(source, "path", None) or "/"
        return f"{scheme}://{resolve_secrets(source.host)}:{source.port}{path}"

    async def _load(source: Any, table: Any) -> list[dict]:
        provider = RSSNotificationProvider(_feed_url(source))
        events = await provider.poll_once(table.table_name)
        return [event.row for event in events]

    def _replica_source(source: Any, table: Any, columns: list[tuple[str, str]]) -> Any:
        from provisa.federation.replica_spool import SpooledDocumentSource
        from provisa.subscriptions.rss_provider import iter_rows_spooled

        url = _feed_url(source)
        return SpooledDocumentSource(
            lambda spooled: iter_rows_spooled(url, spooled),
            columns,
            table=f"{source.id}.{table.table_name}",
        )

    _load.replica_source = _replica_source  # type: ignore[attr-defined]
    return _load


def _remote_handles(state: Any, registrations: Any) -> Any:  # REQ-1914
    """``registrations`` (``state``'s ``pool.RemoteEntries`` of one kind) for a read of a remote,
    taken for the version of the model the work is governed by: a land under a model keeps no rows
    of the place its source was before, or is now when that is newer than the model."""
    from provisa.api.org_runtime import sources_of

    return registrations.of(sources_of(state))


def make_grpc_remote_loader(state: Any) -> AdapterLoader:  # REQ-325, REQ-327
    """Build the grpc_remote adapter row-fetch (REQ-941/846): find the query method the table is
    registered from in ``state.grpc_remote_sources``, call it with no request fields on the
    source's channel for the running loop, and return its rows with the columns the table was
    registered with. A table no query method of the source registers as raises
    :class:`UnsupportedSourceFetch`. The registration is taken at each read (REQ-1914)."""

    async def _load(source: Any, table: Any) -> list[dict]:
        from provisa.grpc_remote.executor import channel_for, execute_query

        reg, query = _grpc_remote_query(
            _remote_handles(state, state.grpc_remote_sources), source, table
        )
        rows = await execute_query(
            channel_for(reg),
            query.full_method_path,
            reg["pb2"],
            query.input_message,
            query.output_message,
            {},
            server_streaming=query.server_streaming,
        )
        registered = [c.name for c in table.columns if not c.name.startswith("_nf_")]
        return [{name: row.get(name) for name in registered} for row in rows]

    return _load


def _grpc_remote_query(grpc_sources: Any, source: Any, table: Any) -> tuple[dict, Any]:
    """``table``'s source registration in ``grpc_sources`` (``pool.RemoteHandles``, of a version)
    and the query method it registers as (by its registered name or the SQL name the naming
    convention gives it). A table no query method of the source registers as raises
    :class:`UnsupportedSourceFetch`."""
    from provisa.compiler.naming import apply_sql_name
    from provisa.grpc_remote.mapper import query_table_name

    if source.id not in grpc_sources:
        raise UnsupportedSourceFetch(
            f"grpc_remote source {source.id!r} table {table.table_name!r}: the source is not "
            "registered in this process"
        )
    reg = grpc_sources.get(source.id)
    namespace = reg.get("namespace", "")
    names = {table.table_name, apply_sql_name(table.table_name)}
    for q in reg.get("queries") or []:
        registered = query_table_name(namespace, q)
        if {registered, apply_sql_name(registered)} & names:
            return reg, q
    raise UnsupportedSourceFetch(
        f"grpc_remote source {source.id!r} table {table.table_name!r}: no query method of "
        "the source registers as it"
    )


def make_grpc_remote_keyed_loader(state: Any) -> AdapterKeyedLoader:  # REQ-1865, REQ-2100
    """The ``load_keys`` counterpart to :func:`make_grpc_remote_loader`: the rows of a list of
    keys through the method the table's query is fetched by for its key
    (``grpc_remote.by_keys``) -- a BatchGet, or a List with a repeated filter on the key --, a
    batch at a time, a batch at most one page (the table's page size, REQ-318). Each answer is
    matched to its keys by its rows' key values. A table is row-materialized only where its proto
    has such a method (refused at registration otherwise), so a table without one is a defect
    here, raised by name. The registration is looked up in state at each read."""
    from provisa.grpc_remote.by_keys import PAGE_SIZE, batches, rows_by_key

    async def _load(
        source: Any, table: Any, pk_columns: list[str], keys: list[tuple[Any, ...]]
    ) -> list[dict]:
        from provisa.grpc_remote.executor import channel_for, execute_by_keys

        if not keys:
            return []
        reg, query = _grpc_remote_query(
            _remote_handles(state, state.grpc_remote_sources), source, table
        )
        (key,) = pk_columns
        fetch = query.by_keys.get(key)
        if fetch is None:
            raise UnsupportedSourceFetch(
                f"grpc_remote source {source.id!r} table {table.table_name!r}: its proto has no "
                f"method returning its rows for a list of {key!r}"
            )
        pagination = getattr(table, "pagination", None)
        # REQ-318: a table that states no paging of its own is read at the one paging
        # representation's page size (by_keys.PAGE_SIZE).
        page = PAGE_SIZE if pagination is None else pagination.page_size
        values = list(dict.fromkeys(k[0] for k in keys))
        registered = [c.name for c in table.columns if not c.name.startswith("_nf_")]
        rows: list[dict] = []
        for batch in batches(values, page):
            answered = await execute_by_keys(channel_for(reg), reg["pb2"], fetch, batch)
            for matched in rows_by_key(batch, answered, key).values():
                rows.extend({name: row.get(name) for name in registered} for row in matched)
        return rows

    return _load


def _graphql_remote_registration(gql_sources: Any, source: Any, table: Any) -> tuple[dict, dict]:
    """``table``'s registration in ``gql_sources`` (``pool.RemoteHandles``, of a version): its
    source's, and its own (by ``sql_name``). A table with none raises
    :class:`UnsupportedSourceFetch`."""
    from provisa.compiler.naming import apply_sql_name

    normalised = apply_sql_name(table.table_name)
    if source.id in gql_sources:
        reg = gql_sources.get(source.id)
        for tbl in reg.get("tables", []):
            if tbl.get("sql_name") in (table.table_name, normalised):
                return reg, tbl
    raise UnsupportedSourceFetch(
        f"graphql_remote source {source.id!r} table {table.table_name!r}: no matching "
        f"registration in graphql_remote_sources"
    )


def _graphql_remote_request(gql_sources: Any, source: Any, table: Any) -> dict:
    """The remote call for ``table``: url, auth, field name and column selections. The columns
    are the registration's as the process holds them (the endpoint's schema, when the source was
    read from its endpoint) with every column the model registers for ``table``, each read
    through its ``gql_selection`` where it has one (``executor.column_selection``)."""
    from provisa.core.parameters import is_parameter
    from provisa.graphql_remote.executor import NO_POLICY, column_selection, with_registered_columns

    reg, tbl = _graphql_remote_registration(gql_sources, source, table)
    columns = with_registered_columns(
        list(tbl.get("columns", [])),
        [(c.name, c.data_type, c.gql_selection) for c in table.columns if not is_parameter(c)],
        [c.name for c in table.columns if c.missing_at_source],  # REQ-1387
    )

    return {
        "url": reg["url"],
        "auth": reg.get("auth"),
        "field_name": tbl.get("field_name") or tbl["name"],
        "columns": [column_selection(c) for c in columns],
        "rows_path": tbl.get("rows_path"),
        "pagination": tbl.get("pagination"),
        "error_policy": reg.get("error_policy") or NO_POLICY,
        # REQ-2061: the table's fixed arguments, sent on every read of it.
        "variables": dict(tbl.get("arguments") or {}) or None,
        "required_args": [
            *(tbl.get("required_args") or []),
            *(tbl.get("optional_args") or []),
        ]
        or None,
    }


def make_graphql_remote_keyed_loader(state: Any) -> AdapterKeyedLoader:  # REQ-1865
    """The ``load_keys`` counterpart to :func:`make_graphql_remote_loader`: the rows of a list of
    keys in one request, through the field the table's spec names for its key
    (``graphql_remote.by_keys``) -- a filter on the table's own field (``where: {<key>: {_in:
    [...]}}``, ``filter: {<key>: {in: [...]}}``), a field taking the list of keys, or
    federation's ``_entities``. A table is row-materialized only where it has such a field
    (refused at registration otherwise), so a table without one is a defect here, raised by
    name. The registration is looked up in state at each read."""
    from provisa.graphql_remote.by_keys import BY_KEYS, key_request, keyed_rows, reads_own_field

    async def _load(
        source: Any, table: Any, pk_columns: list[str], keys: list[tuple[Any, ...]]
    ) -> list[dict]:
        from provisa.graphql_remote.contract import call_field

        if not keys:
            return []
        gql_sources = _remote_handles(state, state.graphql_remote_sources)
        _reg, tbl = _graphql_remote_registration(gql_sources, source, table)
        request = _graphql_remote_request(gql_sources, source, table)
        (key,) = pk_columns
        fetch = (tbl.get(BY_KEYS) or {}).get(key)
        if fetch is None:
            raise UnsupportedSourceFetch(
                f"graphql_remote source {source.id!r} table {table.table_name!r}: its remote "
                f"schema has no field returning its rows for a list of {key!r}"
            )
        values = [k[0] for k in keys]
        given, columns = key_request(fetch, values, request["columns"])
        if reads_own_field(fetch):
            # The table's own field, with its fixed arguments and the filter on the key.
            variables = {**(request["variables"] or {}), **given}
            fixed = [a for a in request["required_args"] or [] if a["name"] in variables]
            rows_path = request["rows_path"]
        else:
            variables = given
            fixed = []
            rows_path = None
        answer = await call_field(
            source.id,
            table.table_name,
            {
                "url": request["url"],
                "auth": request["auth"],
                "field_name": fetch["field"],
                "columns": columns,
                "required_args": [
                    *(a for a in fixed if a["name"] != fetch["arg"]),
                    {"name": fetch["arg"], "gql_type": fetch["arg_type"]},
                ],
                "rows_path": rows_path,
                "pagination": request["pagination"] if rows_path else None,
                # A connection is read at the page size its registration priced.
                "limit": state.config.graphql_remote.max_list_items if rows_path else None,
                "error_policy": request["error_policy"],
            },
            variables,
        )
        # A list of keys answers null for a key it does not know.
        return keyed_rows(answer.rows, key)

    return _load


def make_graphql_remote_loader(state: Any, max_rows: int, page_size: int) -> AdapterLoader:
    """Build the graphql_remote adapter row-fetch (REQ-941/846): resolve the table's registration in
    ``state.graphql_remote_sources`` (by ``sql_name``), forward a minimal GraphQL query to the remote
    endpoint via :func:`execute_remote`, and return the rows. Refreshes from the remote source — the
    materialized replica is landed by the write face, not read back from its stale cache.

    Each registration (``url``, ``auth``, ``tables``) is taken at each read, for the version of the
    model the read is governed by (REQ-1914); each table carries its ``field_name``/``sql_name``
    and ``columns`` (a column's ``gql_selection`` overrides its name for nested object fields). A
    table with no matching registration raises :class:`UnsupportedSourceFetch`. ``page_size``: the
    rows a page of a connection table asks for -- ``graphql_remote.max_list_items``, the size its
    registration priced its query at."""

    def _request(source: Any, table: Any) -> dict:
        return _graphql_remote_request(
            _remote_handles(state, state.graphql_remote_sources), source, table
        )

    def _pages(source: Any, table: Any) -> Any:
        """A connection table's whole collection, page by page; a read reaching max_rows with
        more to read fails by name (``replication.row_limit_reached``)."""
        from provisa.graphql_remote.executor import connection_cursor_type, whole_connection

        from provisa.core.org_settings import graphql_remote_max_rows
        from provisa.core.paging import connection_max_rows

        request = _request(source, table)
        return whole_connection(
            request["url"],
            request["auth"],
            request["field_name"],
            request["columns"],
            request["rows_path"],
            table=f"{source.id}.{table.table_name}",
            page_size=page_size,
            # REQ-318: the table's own bound where it set one (registry row), else the operator's.
            max_rows=connection_max_rows(table.pagination, graphql_remote_max_rows(max_rows)),
            error_policy=request["error_policy"],
            variables=request["variables"],
            required_args=request["required_args"],
            cursor_type=connection_cursor_type(request["pagination"], request["field_name"]),
        )

    async def _load(source: Any, table: Any) -> list[dict]:
        from provisa.graphql_remote.contract import call_field

        request = _request(source, table)
        if request["rows_path"]:
            # A land is the whole table: never one cut at max_rows (REQ-1915).
            async with aclosing(_pages(source, table)) as pages:
                return [row async for page in pages for row in page]
        variables = request.pop("variables")
        answer = await call_field(
            source.id, table.table_name, {**request, "max_rows": max_rows}, variables
        )
        return answer.rows

    def _replica_source(source: Any, table: Any, columns: list[tuple[str, str]]) -> Any:
        from provisa.federation.replica_source import CursorSource
        from provisa.federation.replica_spool import SpooledDocumentSource
        from provisa.graphql_remote.executor import iter_remote_rows_spooled

        request = _request(source, table)
        if request["rows_path"]:
            # REQ-1923: a connection table is read by cursor, a page per request: the build
            # holds one page at a time, and a read reaching max_rows with more fails by name.
            async def _row_batches(batch_rows: int) -> AsyncIterator[list[dict]]:
                async with aclosing(_pages(source, table)) as pages:
                    async for page in pages:
                        yield page

            return CursorSource(_row_batches, columns)
        return SpooledDocumentSource(
            lambda spooled: iter_remote_rows_spooled(
                request["url"],
                request["auth"],
                request["field_name"],
                request["columns"],
                spooled,
                request["error_policy"],
            ),
            columns,
            table=f"{source.id}.{table.table_name}",
        )

    _load.replica_source = _replica_source  # type: ignore[attr-defined]

    return _load
