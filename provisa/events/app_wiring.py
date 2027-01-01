# Copyright (c) 2026 Kenneth Stott
# Canary: bc41ef90-272a-4f43-b998-301a3190c1a9
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Wire the event loop into the live app at boot (REQ-941).

Called once after the scheduler starts: builds the node specs from config + the MV registry, builds
the processors, and registers the runtime jobs (tick / reaper / poll) on the embedded APScheduler.
Fully best-effort — any failure logs and returns, never bricks boot (the app runs without the loop).

``source_fetch`` reads a source's current rows through the engine terminal (``SourceRowLoader``) for
every SQL-federatable source, and through the openapi adapter (call_api → flatten, via
``make_openapi_loader`` over the registered endpoints + api-source config in state) for openapi
sources. Other API/push types (ingest, websocket, …) still have no wired fetch, so
``SourceRowLoader`` raises ``UnsupportedSourceFetch`` and the node lands nothing (logged once) until
theirs is added. ``mv_columns`` reads each MV's output columns from a LIMIT-0 probe of its SELECT
(the engine returns typed columns), translated native→IR. ``mv_run_query`` (the engine SELECT) and
everything else are real.
"""

# complexity-gate: allow-ble=1 reason="boot boundary: wire_event_loop must never propagate into app startup — it logs and the app runs without the loop"

from __future__ import annotations

import contextlib
from collections.abc import Awaitable, Callable, Iterator
from datetime import datetime
from typing import Any

import sqlglot.expressions as exp

from provisa.compiler.sql_rewrite import catalog_folded_into_schema
from provisa.core.runtime_gone import RuntimeNotBuilt
from provisa.federation.execution_auth import run_as_system

from provisa.events import supervisor
from provisa.events.boot import build_processors, register_runtime, specs_from_config
from provisa.events.nodes import view_node


async def _load_calendar_registry(db: Any) -> Any:
    """REQ-962: build the shared :class:`CalendarRegistry` from the persisted ``calendars`` table so a
    periodic MV declaring ``(calendar, grain)`` resolves its boundary source at boot. Each row →
    a versioned :class:`Calendar` (the immutable holiday/business-day set). An empty table yields an
    empty registry; an MV that then declares an unknown calendar fails loud at wiring (never a silent
    default calendar)."""
    from datetime import date, time

    from sqlalchemy import select

    from provisa.core.schema_org import calendars
    from provisa.events.calendars import BaseSystem, Calendar, CalendarRegistry

    registry = CalendarRegistry()
    async with db.acquire() as conn:
        rows = (await conn.execute_core(select(calendars))).fetchall()
    for r in rows:
        m = r._mapping
        anchor = m["retail_anchor"]
        registry.register(
            Calendar(
                name=m["name"],
                version=m["version"],
                base_system=BaseSystem(m["base_system"]),
                tz=m["tz"],
                fiscal_anchor=(m["fiscal_anchor_month"], m["fiscal_anchor_day"]),
                retail_anchor=(anchor if isinstance(anchor, date) else None),
                week_start=m["week_start"],
                holidays=frozenset(date.fromisoformat(d) for d in (m["holidays"] or [])),
                weekend=frozenset(m["weekend"] or [5, 6]),
                day_close=time.fromisoformat(m["day_close"]) if m["day_close"] else None,
            )
        )
    return registry


async def _reconcile_mv_store_schemas(
    engine: Any, mvs: list[Any], mv_cols: dict[str, list[tuple[str, str]]], log: Any
) -> None:
    """REQ-970: reconcile each derived node's store table to its SELECT-derived output schema through
    the engine's write face (``reconcile_mv_table`` — duckdb-native for an embedded store, per REQ-989;
    ``store_writer`` otherwise) — created when absent, KEPT when the shape matches, RECREATED (drop +
    reland next fire) when the SELECT drifts the output columns. Best-effort per MV at this boot
    boundary: a store/table not yet reachable is skipped (the per-fire persist_land re-creates if
    absent regardless)."""
    from sqlalchemy.exc import SQLAlchemyError

    from provisa.mv.store_shape import view_key
    from provisa.reference_library.domain_tables import REFRESH_SIGNAL

    for mv in mvs:
        key = view_node(mv)
        cols = mv_cols.get(key)
        if not cols:
            continue
        if mv.freshness_mode == REFRESH_SIGNAL:
            # REQ-2282: a domain's library table is made by its one full build
            # (domain_tables.first_builds), which takes a table that is there as built. Made here,
            # empty, it was never filled.
            continue
        if getattr(mv, "entity_view", None) is not None:
            # REQ-2281: an entity view's build writes its own store table's shape.
            continue
        if getattr(mv, "bitemporal", None) is not None:
            # REQ-1162: bitemporal MVs manage their own store schema (sys cols included) via
            # _refresh_bitemporal — reconcile_mv_table only knows business columns and would
            # drop sys cols (sys_recorded_at, sys_op) on every wiring pass.
            continue
        try:
            await engine.reconcile_mv_table(
                schema=mv.target_schema,
                table=mv.target_table,
                columns=cols,
                pk_columns=view_key(mv) or None,
            )
        except SQLAlchemyError:
            log.warning("event loop: MV %s store-schema reconcile skipped (store not ready)", key)


def _build_subscribers_of(
    mvs: list[Any], dependents_of: Callable[[str], list[str]]
) -> Callable[[str, str], list[str]]:
    """REQ-965: the demand-driven per-shape emit router. A producer emits a shape ONLY to the
    dependents that subscribe to it; a dependent MV subscribes to the shapes in its ``consumes`` set
    (default ``{replace}``). ``subscribers_of(node, shape)`` = the dependents of ``node`` whose
    consumes set includes ``shape``."""
    consumes_by_node = {view_node(m): set(getattr(m, "consumes", ["replace"]) or []) for m in mvs}

    def subscribers_of(node: str, shape: str) -> list[str]:
        return [
            dep for dep in dependents_of(node) if shape in consumes_by_node.get(dep, {"replace"})
        ]

    return subscribers_of


def wired_for() -> tuple[str, str]:
    """The org and environment a wiring is for: those bound while it runs (REQ-1266)."""
    from provisa.core.request_context import active_env, require_current_org

    return require_current_org(), active_env()


@contextlib.contextmanager
def bound_to(wiring: tuple[str, str]) -> Iterator[None]:
    """The org and environment ``wiring`` was built for, bound for one read or write of theirs:
    a read of a source -- its address and credential -- or a trigger of a table resolves the org
    bound when it runs, and a node's work runs on whichever job fires it (REQ-1266)."""
    from provisa.core.request_context import (
        reset_current_env,
        reset_current_org,
        set_current_env,
        set_current_org,
    )

    org_token, env_token = set_current_org(wiring[0]), set_current_env(wiring[1])
    try:
        yield
    finally:
        reset_current_env(env_token)
        reset_current_org(org_token)


def make_probe_scalar(state: Any, engine: Any) -> Callable[[Any, Any], Any]:
    """``(source, table) -> (tree) -> value``: the one-value read a watermark/count probe
    (REQ-982) asks its source with. It reads the SOURCE, the way the row loader does
    (``source_loader.make_floored_direct_loader``): through the engine where the engine reads the
    source in place, else through the source's own driver -- the engine has no relation for a
    source it cannot attach, nor for one the operator floors, whose only copy there is the replica."""
    from provisa.api.org_runtime import sources_of
    from provisa.core.operator_floor import floor_setting
    from provisa.events.source_loader import direct_statement
    from provisa.federation.strategy import engine_attaches_source

    wiring = wired_for()

    def probe_scalar(src: Any, _tbl: Any) -> Any:
        async def _scalar(tree: exp.Expr) -> Any:
            with bound_to(wiring):
                pools = state.source_pools.of(sources_of(state))
                in_place = floor_setting(src) is None and engine_attaches_source(engine, src)
                if not in_place and pools.has(src.id):
                    for table in tree.find_all(exp.Table):
                        table.set("catalog", None)  # the source's driver names no catalog
                    result = await engine.execute_native(
                        pools, src.id, direct_statement(pools, src.id, tree)
                    )
                else:
                    if not engine.engine.catalog_qualified:
                        # As every statement this engine runs names the table (REQ-1730).
                        tree = catalog_folded_into_schema(tree)
                    result = await run_as_system(engine, tree, "event signal")
            return result.rows[0][0] if result.rows else None

        return _scalar

    return probe_scalar


def make_source_probe(state: Any, loaders: dict[str, Any], sources: list[Any]) -> Any:
    """``(source, table) -> probe | None``: the token transport a source's own adapter gives for
    a table (``probes.loader_probe``), run with the vault of the org the sources are registered
    in bound -- the probe dials the source with the source's own credential (REQ-1695)."""
    from provisa.events.probes import source_transport
    from provisa.federation.source_vault import org_vault

    wiring = wired_for()

    def source_probe(src: Any, tbl: Any) -> Any:
        transport = source_transport(state, loaders, src, tbl)
        if transport is None:
            return None

        async def probe() -> str | None:
            with bound_to(wiring):
                async with org_vault(state, sources):
                    return await transport()

        return probe

    return source_probe


def build_adapter_loaders(state: Any, engine: Any) -> dict[str, Any]:
    """The per-type row fetchers for sources the engine cannot scan (REQ-1660): one dict shared by
    the event loop's source nodes and the query path's residency prep, so both land the same rows.

    openapi/graphql_remote sources have no engine table; their rows come from calling the
    operation (their registrations live in app state). A data-quality checker's rows are the
    results of RUNNING its contract (REQ-1443). A sqlite file is read by its own connector. Files,
    sharepoint and splunk on an engine with NO connector for them are landed through the
    connector's bundled Calcite pgwire server (REQ-954)."""
    from provisa.events.source_loader import (
        make_airport_loader,
        make_cassandra_loader,
        make_clickhouse_loader,
        make_druid_loader,
        make_elasticsearch_loader,
        make_firebird_loader,
        make_graphql_remote_loader,
        make_grpc_remote_loader,
        make_hive_s3_loader,
        make_kafka_loader,
        make_mongodb_loader,
        make_openapi_loader,
        make_pinot_loader,
        make_prometheus_loader,
        make_redis_loader,
        make_rss_loader,
        make_sqlite_loader,
    )
    from provisa.federation.pgwire_replica import (
        PortAllocator,
        make_pgwire_loader,
        needs_pgwire_replica,
    )

    loaders: dict[str, Any] = {}
    # An API-backed table is read from its registered endpoint, looked up in state at each read:
    # one registered after startup has a loader too, and a rebuild's new maps are the ones read.
    loaders["openapi"] = make_openapi_loader(state)
    # REQ-1668: a neo4j table is a persisted query-API endpoint — same fetch chain.
    loaders["neo4j"] = make_openapi_loader(state)
    loaders["sparql"] = make_openapi_loader(state)  # REQ-1683
    loaders["quickbooks"] = make_openapi_loader(state)  # REQ-2197
    if getattr(state, "graphql_remote_sources", None):
        # A connection table lands at the page size its registration priced its query at.
        loaders["graphql_remote"] = make_graphql_remote_loader(
            state,
            state.config.graphql_remote.max_rows,
            state.config.graphql_remote.max_list_items,
        )
    if getattr(state, "grpc_remote_sources", None):
        loaders["grpc_remote"] = make_grpc_remote_loader(state)
    loaders["sqlite"] = make_sqlite_loader()
    # REQ-1730: no engine but DuckDB reaches firebird/airport at all (no Trino/pg connector for
    # either) — same unconditional shape as sqlite above, not gated by engine_attaches (there is
    # nothing for any OTHER engine to attach).
    loaders["firebird"] = make_firebird_loader()
    loaders["airport"] = make_airport_loader()
    # REQ-1745: rss has no engine connector on ANY engine (it's poll-only, materialize_only with
    # no ATTACH/SCAN mechanism) — unconditional, matching sqlite/dq above rather than the
    # engine_attaches-gated entries below (which exist for types some engine DOES attach live).
    loaders["rss"] = make_rss_loader()
    # REQ-1923: a Google Workspace mailbox is read through Google's API on every engine.
    from provisa.google_workspace.loader import make_connect as google_connect
    from provisa.google_workspace.loader import make_google_workspace_loader

    # REQ-1923: likewise a Microsoft 365 mailbox, through Microsoft Graph.
    from provisa.microsoft365.loader import make_connect, make_microsoft365_loader

    loaders["microsoft_365"] = make_microsoft365_loader(make_connect(state))
    # REQ-1996: log files, read by their own loader on every engine.
    from provisa.logs.loader import make_logs_loader

    loaders["logs"] = make_logs_loader(state)
    loaders["google_workspace"] = make_google_workspace_loader(google_connect(state))
    bare_engine = getattr(engine, "engine", engine)
    # REQ-1672: an engine that does not read Elasticsearch LIVE (every native engine — its
    # completed reach carries only a land-into-store entry for the type) reads the index over HTTP;
    # one that attaches/scans it through a connector (Trino) keeps doing so.
    from provisa.federation.strategy import engine_attaches

    if not engine_attaches(bare_engine, "elasticsearch"):
        loaders["elasticsearch"] = make_elasticsearch_loader()
    if not engine_attaches(bare_engine, "redis"):  # REQ-1675
        loaders["redis"] = make_redis_loader()
    if not engine_attaches(bare_engine, "cassandra"):  # REQ-1676
        loaders["cassandra"] = make_cassandra_loader()
    if not engine_attaches(bare_engine, "mongodb"):  # REQ-1730
        loaders["mongodb"] = make_mongodb_loader()
    # REQ-1982: no engine reaches Cosmos DB; its SDK is its reader on every engine.
    from provisa.cosmosdb.loader import make_cosmosdb_loader

    loaders["cosmosdb"] = make_cosmosdb_loader()

    # REQ-1984, REQ-1993: a code table with no parameters is read whole by calling its function.
    from provisa.codesource.table import make_code_loader

    loaders["node"] = make_code_loader()
    loaders["python"] = make_code_loader()
    # REQ-2192: an OData table is replicated whole through its built-in code, held to its page bound.
    loaders["odata"] = make_code_loader()
    # REQ-2495: a Power BI table is replicated whole through its built-in code.
    loaders["powerbi"] = make_code_loader()
    if not engine_attaches(bare_engine, "clickhouse"):  # REQ-1730
        loaders["clickhouse"] = make_clickhouse_loader()
    if not engine_attaches(bare_engine, "kafka"):  # REQ-1730
        loaders["kafka"] = make_kafka_loader()
    if not engine_attaches(bare_engine, "prometheus"):  # REQ-1689
        loaders["prometheus"] = make_prometheus_loader()
    if not engine_attaches(bare_engine, "pinot"):  # REQ-1730
        loaders["pinot"] = make_pinot_loader()
    if not engine_attaches(bare_engine, "druid"):  # REQ-1730
        loaders["druid"] = make_druid_loader()
    if not engine_attaches(bare_engine, "hive_s3"):  # REQ-1730
        loaders["hive_s3"] = make_hive_s3_loader()
    # REQ-1998 (MOTHERDUCK LANDS THROUGH ITS POSTGRES ENDPOINT): an engine with no gsheets
    # extension lands a sheet through the Sheets API, and one that cannot attach MotherDuck lands
    # it through MotherDuck's Postgres endpoint; one that reads either in place keeps doing so.
    if not engine_attaches(bare_engine, "google_sheets"):
        from provisa.events.sheets_reader import make_google_sheets_loader

        loaders["google_sheets"] = make_google_sheets_loader()
    if not engine_attaches(bare_engine, "motherduck"):
        from provisa.events.motherduck_reader import make_motherduck_loader

        loaders["motherduck"] = make_motherduck_loader()
    allocator = PortAllocator()
    config = getattr(state, "config", None)
    for src in getattr(config, "sources", None) or []:
        stype = src.type.value if hasattr(src.type, "value") else str(src.type)
        if stype in loaders:
            continue
        if needs_pgwire_replica(src, bare_engine):
            loaders[stype] = make_pgwire_loader(allocator=allocator)
    # REQ-030/1141: a direct-driver source the operator floors is landed from its own pool — the
    # engine holds no live relation for it (native_backend._attach_registered).
    from provisa.executor.drivers.registry import has_driver
    from provisa.events.source_loader import make_floored_direct_loader
    from provisa.core.source_type_descriptor import types_with
    from provisa.transpiler.router import API_SOURCES, VIRTUAL_SOURCES

    floored_direct = make_floored_direct_loader(state, engine)
    # REQ-1660: a type its adapter fetches is landed by the adapter, a SQLite file among them.
    own_reader = VIRTUAL_SOURCES | types_with("adapter_fetch")
    for stype in set(getattr(state, "source_types", {}).values()):
        if stype in loaders or stype in own_reader or stype in API_SOURCES:
            continue
        if has_driver(stype):
            loaders[stype] = floored_direct
    return loaders


def build_keyed_arrow_loaders(engine: Any = None) -> dict[str, Any]:
    """The per-type COLUMNAR keyed row fetchers for row_materialize key pushdown (REQ-1865) --
    ``SourceRowLoader.load_keys_arrow``'s counterpart to :func:`build_keyed_adapter_loaders`, for
    the types whose fetch reads Arrow natively. Gated on the same declared capability: a type the
    engine attaches live is never row-materialized, so it gets no fetcher."""
    from provisa.events.source_loader import make_clickhouse_keyed_arrow_loader
    from provisa.federation.strategy import engine_attaches

    loaders: dict[str, Any] = {}
    if not engine_attaches(getattr(engine, "engine", engine), "clickhouse"):
        loaders["clickhouse"] = make_clickhouse_keyed_arrow_loader()
    return loaders


def build_keyed_adapter_loaders(state: Any, engine: Any = None) -> dict[str, Any]:
    """The per-type KEYED row fetchers for row_materialize (REQ-1865) -- the ``load_keys``
    counterpart to :func:`build_adapter_loaders`. Originally a much smaller set (only neo4j, whose
    whole-table fetch already runs a registered, human-verified query that can be wrapped with a
    filter on ITS OWN projected property) -- widened after an audit found every OTHER adapter-
    fetched type sharing the identical bug: a whole-table loader with no keyed counterpart makes
    ``SourceRowLoader.load_keys`` fall through to its generic ``SELECT * FROM {per_source_catalog}
    ... WHERE pk IN (...)`` fallback, which for a type with no native engine connector reads the
    SAME self-referential (empty) landed-replica address the whole-table fix already exists to
    avoid for ``load`` -- confirmed live for ClickHouse (REQ-1865/REQ-1730 amendment): opting a
    table into row_materialize with only the whole-table loader fixed still landed zero rows.
    ``engine`` (optional, matches :func:`build_adapter_loaders`'s own parameter) gates the
    engine-scannable types the same way -- a type an engine DOES attach live needs no keyed
    adapter loader at all, since ``load_keys``'s own engine-terminal fallback is correct for it."""
    from provisa.events.source_loader import (
        make_cassandra_keyed_loader,
        make_clickhouse_keyed_loader,
        make_druid_keyed_loader,
        make_elasticsearch_keyed_loader,
        make_graphql_remote_keyed_loader,
        make_grpc_remote_keyed_loader,
        make_hive_s3_keyed_loader,
        make_kafka_keyed_loader,
        make_mongodb_keyed_loader,
        make_neo4j_keyed_loader,
        make_openapi_keyed_loader,
        make_pinot_keyed_loader,
        make_redis_keyed_loader,
    )
    from provisa.federation.pgwire_replica import (
        PortAllocator,
        make_pgwire_keyed_loader,
        needs_pgwire_replica,
    )

    keyed_loaders: dict[str, Any] = {}
    # The table's endpoint is looked up in state at each read (see the adapter loaders).
    keyed_loaders["neo4j"] = make_neo4j_keyed_loader(state)
    # REQ-1865: a remote GraphQL table whose schema returns its rows for a list of its key.
    keyed_loaders["graphql_remote"] = make_graphql_remote_keyed_loader(state)
    # REQ-2100: a remote gRPC table whose proto has a method returning its rows for a list of its
    # key (a BatchGet, or a List with a repeated filter on the key).
    keyed_loaders["grpc_remote"] = make_grpc_remote_keyed_loader(state)
    # REQ-2100: an OpenAPI table whose spec has an operation returning its rows for a list of its
    # key (its own operation taking the list, another GET of its row type, or a batch POST).
    keyed_loaders["openapi"] = make_openapi_keyed_loader(state)
    # sparql has no parser/AST to safely resolve a projected property or splice a filter
    # against (confirmed absent, no rdflib dependency either) -- stays on the loud
    # UnsupportedSourceFetch path in SourceRowLoader.load_keys until one exists.
    bare_engine = getattr(engine, "engine", engine)
    from provisa.federation.strategy import engine_attaches

    if not engine_attaches(bare_engine, "elasticsearch"):
        keyed_loaders["elasticsearch"] = make_elasticsearch_keyed_loader()
    if not engine_attaches(bare_engine, "redis"):
        keyed_loaders["redis"] = make_redis_keyed_loader()
    if not engine_attaches(bare_engine, "cassandra"):
        keyed_loaders["cassandra"] = make_cassandra_keyed_loader()
    if not engine_attaches(bare_engine, "mongodb"):
        keyed_loaders["mongodb"] = make_mongodb_keyed_loader()
    from provisa.cosmosdb.loader import make_cosmosdb_keyed_loader

    keyed_loaders["cosmosdb"] = make_cosmosdb_keyed_loader()  # REQ-1982
    if not engine_attaches(bare_engine, "clickhouse"):
        keyed_loaders["clickhouse"] = make_clickhouse_keyed_loader()
    if not engine_attaches(bare_engine, "kafka"):
        keyed_loaders["kafka"] = make_kafka_keyed_loader()
    if not engine_attaches(bare_engine, "pinot"):
        keyed_loaders["pinot"] = make_pinot_keyed_loader()
    if not engine_attaches(bare_engine, "druid"):
        keyed_loaders["druid"] = make_druid_keyed_loader()
    if not engine_attaches(bare_engine, "hive_s3"):
        keyed_loaders["hive_s3"] = make_hive_s3_keyed_loader()
    allocator = PortAllocator()
    config = getattr(state, "config", None)
    for src in getattr(config, "sources", None) or []:
        stype = src.type.value if hasattr(src.type, "value") else str(src.type)
        if stype in keyed_loaders:
            continue
        if needs_pgwire_replica(src, bare_engine):
            keyed_loaders[stype] = make_pgwire_keyed_loader(allocator=allocator)
    # REQ-1865/REQ-1915: a direct-driver source the engine cannot attach is read by key through its
    # own pool, in its own dialect -- the engine has no relation for it to address.
    from provisa.executor.drivers.registry import has_driver
    from provisa.events.source_loader import make_direct_keyed_loader
    from provisa.core.source_type_descriptor import types_with
    from provisa.transpiler.router import API_SOURCES, VIRTUAL_SOURCES

    from provisa.core.source_registry import is_live_only

    direct_keyed = make_direct_keyed_loader(state, engine)
    own_reader = VIRTUAL_SOURCES | types_with("adapter_fetch")  # as above
    for stype in set(getattr(state, "source_types", {}).values()):
        if stype in keyed_loaders or stype in own_reader or stype in API_SOURCES:
            continue
        if is_live_only(stype):
            # REQ-2000: a live-only source's tables have no replica, so no row is fetched by key.
            continue
        if has_driver(stype) and not engine_attaches(bare_engine, stype):
            keyed_loaders[stype] = direct_keyed
    return keyed_loaders


def _replica_build_factory(state: Any, db: Any) -> Callable[[tuple[str, str, str]], Any]:
    """What gives a whole-copy source node its handle (REQ-1915): the node asks the data
    replicator for the build and re-posts the change once the build has completed."""
    from provisa.core.request_context import require_current_org
    from provisa.events.handlers import make_source_build
    from provisa.federation import replica_builds

    from provisa.core.request_context import active_env

    org_id = require_current_org()
    env = active_env()

    def build(key: tuple[str, str, str]) -> Any:
        return make_source_build(
            db=db,
            key=key,
            store_of=lambda: replica_builds.store_identity(state),
            kick=lambda: replica_builds.kick(org_id, env),
        )

    return build


def replica_write_lock_factory(state: Any) -> Callable[[tuple[str, str, str]], Any]:
    """What gives a writer of deltas (an append land, a batch of change events) the lock of the
    replica it writes: the one a build of that replica holds (REQ-1915). The control plane and
    the org are resolved when a delta first takes a lock, in the org the wiring ran under."""
    from provisa.core.request_context import require_current_org

    org_bound = require_current_org()
    resolved: list[tuple[str, str]] = []

    def lock(key: tuple[str, str, str]) -> Any:
        from provisa.core.config_loader import load_control_plane
        from provisa.core.config_location import config_path_str
        from provisa.federation.replica_locks import replica_write_lock

        if not resolved:
            platform_url = load_control_plane(config_path_str()).resolved_platform_url()
            resolved.append((platform_url, org_bound))
        return replica_write_lock(*resolved[0], key)

    return lock


class RegistryMarking:
    """``mv -> mark(change)``: a view's refresh by the event loop, recorded in the MV registry a
    read asks whether the view is fresh, and on this region's build row in ``build_state`` (its
    state store), which another region reads to know the view's copy here is built (REQ-1922).
    ``change`` is the committed event -- a change marks it fresh, with its rows when a full
    replace knows them (a delta or a bitemporal seal does not); ``("error", payload)`` marks the
    refresh failed -- or None when its content was unchanged, which keeps it fresh. Without it a
    view the loop keeps current is still read as stale, from its definition.

    The build row is a part of the view's definition in ``model_db`` (integrity: a region's sweep
    removes a build row whose view the model does not hold), so the definition is seeded with
    it, as the coordinated refresh seeds it (``coordination.ensure_mv_row``).

    ``on_built`` is told of each view a change marks fresh: a view that reads it may have been
    waiting for its first build to be wired (:func:`_views_awaiting_an_input`).

    ``plan_indexes`` states the indexes of each view a change landed (REQ-2015), for the replica
    runner to build after the landing.

    :meth:`started` is told when each refresh starts: what it builds is marked as built from the
    definition the view had then, and is fresh only while the view is still defined so."""

    def __init__(
        self,
        registry: Any,
        model_db: Any,
        build_state: Any,
        on_built: Callable[[Any], None] | None = None,
        plan_indexes: Callable[[Any], Awaitable[None]] | None = None,
    ) -> None:
        self._registry = registry
        self._model_db = model_db
        self._build_state = build_state
        self._on_built = on_built
        self._plan_indexes = plan_indexes
        self._started: dict[str, Any] = {}

    def started(self, mv: Any) -> Callable[[], Awaitable[bool]]:
        """``() -> whether the rows held are of another definition``, told as each refresh of
        ``mv`` starts: as the build that ended here left them, else as this region's record says
        (a save or a restart leaves the process knowing nothing of them)."""
        from provisa.mv.refresh import started_definition

        async def begin() -> bool:
            from provisa.api.app import state
            from provisa.mv.view_rebuild import holds_another

            self._started[mv.id] = now = started_definition(mv)
            return await holds_another(state, self._build_state, mv, now)

        return begin

    def __call__(self, mv: Any) -> Any:
        from provisa.mv.coordination import ensure_mv_row, record_build

        registry, on_built, plan_indexes = self._registry, self._on_built, self._plan_indexes

        async def record(**outcome: Any) -> None:
            await ensure_mv_row(self._model_db, self._build_state, mv)
            await record_build(self._build_state, mv.id, **outcome)

        async def mark(change: tuple[str, dict] | None) -> None:
            if change is not None and change[0] == "error":
                registry.mark_refresh_failed(mv.id, change[1]["error"])
                await record(error=change[1]["error"])
                return
            built = self._started[mv.id]  # the processor tells each start (MVTableProcessor)
            # REQ-1920: recorded before the registry is told. A read of the view's stored rows is
            # answered from the record's completion time; marked fresh first, a reader that saw it
            # fresh (mvList) read it while its record held none and was refused (ViewAgeUnknown).
            if change is None:
                await record(definition_version=built.version, unchanged=True)
                registry.mark_unchanged(mv.id, built)
                return
            event_type, payload = change
            if event_type == "replace" and "rows" in payload:
                await record(row_count=payload["rows"], definition_version=built.version)
                registry.mark_refreshed(mv.id, payload["rows"], built)
            else:
                await record(definition_version=built.version)
                registry.mark_refreshed(mv.id, None, built)
            if plan_indexes is not None:
                await plan_indexes(mv)
            if on_built is not None:
                on_built(mv)

        return mark


def _views_awaiting_an_input(
    mvs: list[Any], columns: dict[str, Any], graph: dict[str, set[str]]
) -> dict[str, set[str]]:
    """``{view node: the nodes it reads}`` for each view left unwired because its columns could
    not be learned: an input -- a view the loop builds, or a table whose replica has not landed --
    had nothing to read yet."""
    awaiting: dict[str, set[str]] = {}
    for mv in mvs:
        node = view_node(mv)
        inputs = graph.get(node, set())
        if getattr(mv, "sql", None) and node not in columns and inputs:
            awaiting[node] = inputs
    return awaiting


def _wire_views_reading(scheduler: Any, state: Any, log: Any, org_id: str) -> Any:
    """``on_built`` for :func:`RegistryMarking`: when a view's build lands and a view awaiting it
    reads it, the loop is wired again (one job, under ``org_id``) and each view it now wires is
    given its first build, as the built view's change. A replica's landed build is told the same
    way (``state.on_input_landed``, called by replica_builds.run_build)."""

    # The views a landing woke, each with the input it woke on, until the one rewire job takes
    # them: a landing before that job runs replaces the job, never what an earlier one woke.
    woken: dict[str, str] = {}

    def _built(mv: Any) -> None:
        _landed(view_node(mv))

    def _landed(built: str) -> None:
        waiting = [node for node, inputs in state.views_awaiting_input.items() if built in inputs]
        if not waiting:
            return
        for node in waiting:
            woken[node] = built

        async def _wire_again() -> None:
            from provisa.core.request_context import reset_current_org, set_current_org
            from provisa.events import queue

            token = set_current_org(org_id)
            try:
                await wire_event_loop(scheduler, state=state, log=log, seed=False)
                wired = {p.node for p in state.event_loop_processors}
                for node, by in list(woken.items()):
                    if node not in wired:
                        continue  # still awaiting another input
                    async with state.tenant_db.acquire() as conn:
                        event_id = await queue.post_event(
                            conn, source_table=by, event_type="replace", payload={}
                        )
                        await queue.fan_out(conn, event_id, [node])
                    del woken[node]
                    log.info("event loop: %s wired after %s was first built", node, by)
            finally:
                reset_current_org(token)

        scheduler.add_job(
            _wire_again,
            id=f"events:wire-awaiting:org_{org_id}",
            replace_existing=True,
            # Late is fine: a one-shot a busy background pool starts after its due time is run
            # then, never dropped as missed -- its views would wait for a wiring nothing asks again.
            misfire_grace_time=None,
        )

    state.on_input_landed = _landed
    return _built


def _replica_nodes(specs: list[Any]) -> dict[tuple[str, str, str], str]:
    """The event-loop node of each replica a source node asks the replicator to build: the
    build runner posts a completed, changed build to that node so its dependents ripple."""
    return {
        spec.handle.replica_key: spec.node
        for spec in specs
        if spec.kind == "source" and hasattr(spec.handle, "replica_key")
    }


def _wire_replica_builds(scheduler: Any, state: Any, log: Any) -> None:
    """Register this process's replica build pass (REQ-1915). Its own step, so the event loop
    and the build runner do not take each other down: a failure here is logged at ERROR, naming
    what it costs, and the event loop is still wired."""
    from provisa.core.config_loader import load_control_plane
    from provisa.core.config_location import config_path_str
    from provisa.federation.replica_builds import wire_replica_runner

    try:
        wire_replica_runner(
            scheduler,
            state=state,
            platform_url=load_control_plane(config_path_str()).resolved_platform_url(),
        )
    except Exception:  # allow-ble: boot wiring is best-effort by this module's contract (see wire_event_loop); the failure is logged with its cause and consequence, and the next wiring pass registers the runner
        log.exception(
            "replica build runner could not be registered: this process builds no replicas "
            "until the event loop is wired again"
        )


def _views_built_here(registry: Any, org_id: str) -> list[Any]:
    """The enabled views this region builds of org ``org_id`` (REQ-1921): every one naming no
    region, and those naming this one. One naming another region is built and kept only there.

    REQ-2281: a demo template's entity views are left out: they are built by its preparation alone
    (demo_templates.build_entities). Nobody reads the template, and a refresh of one would rewrite
    the tables its sandboxes are copied from. On its loop every fire of one rebuilt its hub and
    values whole, in every template already ready, for the tier's life: the demo image's
    preparation ran past its deadline (Build Provisa Packages run 51195041756)."""
    from provisa.core.org_ids import is_template_org
    from provisa.entities.views import view_of_build
    from provisa.federation.replica_converge import builds_here

    if registry is None:
        return []
    template = is_template_org(org_id)
    return [
        mv
        for mv in registry.get_enabled()
        if builds_here(mv.region) and not (template and view_of_build(mv) is not None)
    ]


def _lineage(mvs: list[Any], state: Any, log: Any) -> dict[str, set[str]]:
    """The views' edges, resolved against the model (``events.nodes.lineage_graph``). A view
    whose input does not resolve -- one left reading a table since deleted, or declared before the
    check that refuses it existed -- is refused alone: it is marked failed with the reason (the
    admin's view list and refresh status show it), the error is logged naming the view and the
    reference, and it is left out of the lineage. Every other view is wired; one view never fails
    the org's wiring."""
    from provisa.events.nodes import lineage_graph

    def _refuse(mv: Any, unresolved: Exception) -> None:
        reason = f"not wired into the event loop: {unresolved}"
        state.mv_registry.mark_refresh_failed(mv.id, reason)
        log.error("event loop: %s", reason)

    return lineage_graph(mvs, state, refuse=_refuse)


async def wire_event_loop(scheduler: Any, *, state: Any, log: Any, seed: bool = True) -> int:
    """Build + register the event loop from live state. Returns the node count registered (0 if the
    prerequisites are not ready or the loop is skipped). Best-effort — never raises into boot.

    ``seed`` is True at boot (seed every source's first land). Pass False to RE-wire after a runtime
    change (e.g. an MV created in the UI) — poll jobs get (re)registered without re-landing sources."""
    try:
        db = getattr(state, "tenant_db", None)
        engine = getattr(state, "federation_engine", None)
        config = getattr(state, "config", None)
        if db is None or engine is None or config is None:
            log.info("event loop: prerequisites not ready — skipping")
            return 0
        from provisa.core.org_ids import runs_jobs_of

        if not runs_jobs_of(wired_for()[0]):
            return 0  # the sandbox tier's build of the deployment's org (REQ-2006)
        from provisa.federation.engine import MaterializeStoreUnconfigured

        try:
            engine.materialize_store_dsn()  # a store must be configured for the loop to wire
        except MaterializeStoreUnconfigured:
            log.info("event loop: no materialization store configured — skipping")
            return 0

        mvs = _views_built_here(getattr(state, "mv_registry", None), wired_for()[0])

        # The fan-out set: each view's inputs resolved against the model (REQ-939), never matched
        # by the spelling its SQL uses. A view whose input does not resolve is refused alone, named
        # with the reference, and left out (_lineage).
        # A cycle is rejected — the loop must be acyclic.
        from provisa.events.nodes import expected_event_nodes, source_node

        dependents_of = None
        graph: dict[str, set[str]] = {}
        try:
            graph = _lineage(mvs, state, log)
            # A view refused by the lineage step is not wired; the others are.
            mvs = [mv for mv in mvs if view_node(mv) in graph]
            dependents_of = supervisor.dependents_of(graph)
        except ValueError:
            log.warning("event loop: MV lineage has a cycle — skipping event-loop wiring")
        finally:
            if dependents_of is not None:
                # REQ-1165, REQ-2031: the views over each table, known to the build pass before
                # it first runs -- it runs as soon as it is registered, and a table that lands
                # once tells the views over it from that one build (replica_builds.run_build).
                state.replica_dependents_of = dependents_of
            # REQ-1915: this process's replica build pass for this org, registered whatever
            # happens to the event loop below (a lineage cycle must not leave replicas unbuilt).
            _wire_replica_builds(scheduler, state, log)
        if dependents_of is None:
            return 0

        _warned: set[str] = set()
        from provisa.events.source_loader import SourceRowLoader, UnsupportedSourceFetch

        _adapter_loaders = build_adapter_loaders(state, engine)
        _keyed_adapter_loaders = build_keyed_adapter_loaders(state, engine)
        row_loader = SourceRowLoader(
            engine, adapter_loaders=_adapter_loaders, keyed_adapter_loaders=_keyed_adapter_loaders
        )

        wiring = wired_for()

        def source_fetch(src: Any, tbl: Any) -> Any:
            async def _fetch(_pending: list[dict]) -> list[dict]:
                try:
                    with bound_to(wiring):  # the source as its own org registered it
                        return await row_loader.load(src, tbl)
                except UnsupportedSourceFetch:
                    # API/push source with no engine-scannable table — its adapter fetch is a
                    # per-adapter follow-up. Land nothing (logged once) rather than fail the node.
                    if src.id not in _warned:
                        log.warning(
                            "event loop: %s has no engine row-scan; adapter fetch not yet wired "
                            "— landing skipped",
                            src.id,
                        )
                        _warned.add(src.id)
                    return []

            return _fetch

        # Pre-introspect each MV's output columns via a LIMIT-0 probe: the engine returns typed
        # columns (QueryResult.column_types), which we translate native→IR (REQ-846). Done here
        # (async) so the sync mv_columns callable below is a pure lookup. Best-effort per MV — one
        # whose sources are not yet reachable is skipped and binds on a later boot.

        _mv_cols: dict[str, list[tuple[str, str]]] = {}
        _unbuilt = {view_node(m) for m in mvs if getattr(m, "last_refresh_at", None) is None}
        from provisa.entities.views import columns as _entity_columns

        for _m in mvs:
            _sql = getattr(_m, "sql", None)
            if not _sql:
                continue
            _key = view_node(_m)
            _entity_cols = _entity_columns(_m)
            if _entity_cols is not None:
                # REQ-2281: an entity view's columns are its build's; its definition names only
                # its inputs, and it is wired whether or not they are built.
                _mv_cols[_key] = _entity_cols
                continue
            _waits_on = sorted(graph.get(_key, set()) & _unbuilt)
            if _waits_on:
                # A view over a view not built yet has nothing to read: no probe, it is wired when
                # that input's first build lands (views_awaiting_input, below).
                log.info(
                    "event loop: MV %s awaits the first build of %s", _key, ", ".join(_waits_on)
                )
                continue
            try:
                # The statement its build reads (REQ-1922, #257): its definition through the one
                # pipeline, so a table it reads is read as a direct statement reads it -- a search
                # table under its arguments among them -- never its physical SQL as written.
                from provisa.mv.governed_build import view_shape_sql
                from provisa.mv.store_shape import output_columns

                _cols = await output_columns(
                    engine,
                    await view_shape_sql(_m, engine),
                    reason="event signal",
                )
            except ValueError:
                log.warning("event loop: MV %s has an unmapped output type — skipping", _key)
                continue
            except Exception:
                log.exception("event loop: MV %s not introspectable yet — skipping", _key)
                continue
            if _cols is None:
                log.warning(
                    "event loop: engine returned no column types for MV %s — skipping", _key
                )
                continue
            _mv_cols[_key] = _cols

        # REQ-970: reconcile each derived node's store table to its SELECT-derived schema (existing
        # reconcile_table machinery). REQ-965: build the demand-driven per-shape emit router. Both in
        # module helpers to keep this boot function within the complexity ceiling.
        await _reconcile_mv_store_schemas(engine, mvs, _mv_cols, log)
        subscribers_of = _build_subscribers_of(mvs, dependents_of)

        def mv_columns(mv: Any) -> list[tuple[str, str]] | None:
            return _mv_cols.get(view_node(mv))

        from provisa.entities.views import generate as entity_generate
        from provisa.mv.change_refresh import change_generate

        def mv_admit_deltas(mv: Any) -> Any:
            # REQ-1921/1922: the input an incremental view's deltas are rows of (an incremental
            # view reads one table), whose administrator's rule decides what this region keeps.
            from provisa.federation.region_rows import admit_row_dicts

            inputs = [t for t in registered_tables_ if t.table_name in mv.read_tables]

            def _admit(rows: list[dict]) -> list[dict]:
                for table in inputs:
                    rows = admit_row_dicts(state, table, rows)
                return rows

            return _admit

        def mv_run_query(mv: Any) -> Any:
            async def _run() -> list[dict]:
                # REQ-1912, REQ-1921/1922: what every build of a view reads — a replica-served
                # input at its replica's address; governed as the region's administrator, through
                # the one pipeline, where the platform declares regions.
                from provisa.mv.governed_build import view_build_rows

                return await view_build_rows(mv, engine)

            return _run

        # REQ-1162/1166/1167: the append entry a bitemporal MV's event-loop generate calls per fire.
        # ``engine`` is the FederationEngine (execute_engine + dialect), the same handle refresh_mv
        # uses; ``system_ts`` (from the calendar window.end) makes a periodic seal deterministic.
        view_registry = state.mv_registry  # the one ``mvs`` were read from

        def mv_bitemporal_append(mv: Any) -> Any:
            async def _append(system_ts: datetime | None) -> None:
                from provisa.mv.coordination import ensure_mv_row
                from provisa.mv.refresh import apply_bitemporal_append, started_definition
                from provisa.mv.view_rebuild import holds_another

                # Rows of another definition, by this region's record too, are rebuilt whole.
                whole = await holds_another(state, state.tenant_db, mv, started_definition(mv))
                assert state.model_db is not None  # bound with the runtime, before its event loop
                await ensure_mv_row(state.model_db, state.tenant_db, mv)
                await apply_bitemporal_append(
                    engine,
                    mv,
                    view_registry,
                    system_ts=system_ts,
                    whole=whole,
                    ledger=state.tenant_db,
                )

            return _append

        # A view whose input -- a view not built yet, a replica not landed yet -- reads nothing to
        # learn its columns from: it is wired when that input's first build lands, not left off the
        # loop for the process's life.
        state.views_awaiting_input = _views_awaiting_an_input(mvs, _mv_cols, graph)
        from provisa.core.request_context import require_current_org as _org_bound

        from provisa.mv.view_indexes import plan_view_indexes

        async def _plan_view_indexes(mv: Any) -> None:
            await plan_view_indexes(
                engine, mv, model_db=state.model_db, state_db=state.tenant_db, served=state
            )

        mv_refreshed = RegistryMarking(
            state.mv_registry,
            state.model_db,
            state.tenant_db,
            on_built=_wire_views_reading(scheduler, state, log, _org_bound()),
            plan_indexes=_plan_view_indexes,
        )

        # Drive the loop off the design-time REGISTERED tables (semantic sql names + resolved types),
        # not the raw YAML — the landed replica name must match what the schema-currency reconcile
        # created, and the types the YAML omits are resolved in the control plane at registration.
        # REQ-1674: sources likewise come from the registry (a UI-created source is one).
        from provisa.federation.registry_view import registered_sources, registered_tables

        all_sources = await registered_sources(state)
        registered_tables_ = await registered_tables(state)

        # REQ-962: the shared calendar registry (periodic MV boundary source). REQ-961: the real
        # per-input freshness reader the periodic contract PULLs at fire time (persisted refresh state).
        from provisa.events.freshness_reader import make_db_freshness_of
        from provisa.federation.engine import UnreachableSource
        from provisa.federation.strategy import Strategy, federate
        from provisa.logs.held import reading

        # REQ-1922: calendars are the model (model store); the loop's own db is this region's state.
        assert state.model_db is not None  # bound with the runtime, before its event loop
        calendar_registry = await _load_calendar_registry(state.model_db)
        # REQ-961: a LIVE/scan input federates in place (served at query time), so it is current as of
        # now and fresh-through any snapshot boundary — it never lands, so its missing refresh stamp is
        # expected, not an outage. Collect those nodes so the freshness reader treats them as fresh;
        # a MATERIALIZED input with no stamp still fails loud (it was supposed to refresh).
        _src_by_id = {s.id: s for s in all_sources}
        always_current: set[str] = set()
        for _tbl in registered_tables_:
            _src = _src_by_id.get(_tbl.source_id)
            if _src is None:
                continue
            _src = reading(_src, _tbl)  # REQ-2451
            try:
                if federate(_src, engine.engine) is not Strategy.MATERIALIZED:
                    always_current.add(
                        source_node(_tbl.source_id, _tbl.schema_name, _tbl.table_name)
                    )
            except UnreachableSource:
                pass  # unreachable → a frozen one-shot snapshot, not always-current
        freshness_of = make_db_freshness_of(db, always_current)

        specs = specs_from_config(
            sources=all_sources,
            tables=registered_tables_,
            mvs=mvs,
            engine=engine.engine,  # the FederationEngine (federate classification)
            engine_runtime=engine,  # the EngineRuntime write face (land/reconcile/persist)
            source_fetch=source_fetch,
            mv_columns=mv_columns,
            mv_run_query=mv_run_query,
            probe_scalar=make_probe_scalar(state, engine),
            source_probe=make_source_probe(state, _adapter_loaders, all_sources),
            replica_build=_replica_build_factory(state, db),  # REQ-1915
            write_lock=replica_write_lock_factory(state),  # REQ-1915
            subscribers_of=subscribers_of,  # REQ-965 demand routing
            calendar_registry=calendar_registry,  # REQ-962 periodic boundary source
            freshness_of=freshness_of,  # REQ-961 per-input freshness contract reader
            mv_bitemporal_append=mv_bitemporal_append,  # REQ-1162/1166/1167 append entry
            # REQ-961: a periodic view's contract checks the input nodes it names, resolved
            # against the model like its edges.
            expected_events_of=lambda mv: expected_event_nodes(mv, state, graph),
            mv_admit_deltas=mv_admit_deltas,  # REQ-1921/1922
            mv_refreshed=mv_refreshed,
            mv_started=mv_refreshed.started,
            mv_change=lambda mv: change_generate(state, engine, mv),  # REQ-2249
            mv_entity=lambda mv: entity_generate(state, mv),  # REQ-2281
        )
        processors = build_processors(
            specs, db=db, dependents_of=dependents_of, on_event=node_event_triggers(state)
        )
        # A node the loop wired before and wires no more (its table deleted, its view retired)
        # keeps no poll job: register_runtime replaces the jobs of the nodes it wires, and only them.
        from provisa.core.request_context import require_current_org
        from provisa.events.processor import poll_job_id

        _wired_now = {p.node for p in processors}
        # None: this is the runtime's first wiring, with no nodes before it.
        for _old in getattr(state, "event_loop_processors", None) or []:
            _job = poll_job_id(_old.node, require_current_org())
            if _old.node not in _wired_now and scheduler.get_job(_job) is not None:
                scheduler.remove_job(_job)
        # REQ-<NEW>: publish the live processors list AND which nodes already have a poll job so a
        # later, per-node-scoped rewire (wire_new_poll_jobs, called from _rebuild_schemas_impl on an
        # already-running runtime this function itself is never called from) can top up a NEWLY
        # registered node without re-deriving/re-walking every source here again. Mutating this SAME
        # list object is what lets a later-appended processor's pending work actually get drained by
        # the tick job registered below — the tick job's closure holds this exact list, not a copy.
        state.event_loop_processors = processors
        # register_runtime schedules the tick/reaper, each poll node's job, AND a one-shot boot job.
        # REQ-1632: it copies no rows into a replica -- the boot reconcile kept each matching one
        # and created each missing one empty -- and the poll/push events fill and refresh them.
        # REQ-1266: wired under the org bound by the boot or build_org_runtime — its job ids carry
        # the org and each fire binds it. db/processors already carry this org's tenant plane.
        from provisa.core.change_signal import is_push

        register_runtime(
            scheduler,
            db=db,
            processors=processors,
            specs=specs,
            seed=seed,
            org_id=require_current_org(),
        )
        from provisa.core import settings_registry

        # REQ-2282: the text scanner's cycle, on the same cadence. REQ-2006: a demo template runs no
        # scheduled job of its own (scheduler.jobs.register_org_triggers): a cycle refreshes
        # the entity views its sandboxes are copied from. Each sandbox schedules its own.
        from provisa.api._entity_text import register_scan_job
        from provisa.core.org_ids import is_template_org

        if not is_template_org(wired_for()[0]):
            register_scan_job(
                scheduler,
                wiring=wired_for(),
                seconds=settings_registry.value("materialized_views.default_ttl"),
            )
        # A node recorded here already has its poll job registered (or is a push node, not this
        # mechanism's job) — wire_new_poll_jobs skips anything in this set, mirroring
        # wire_push_listeners' own state.push_listener_disconnects idempotency.
        state.replica_nodes = _replica_nodes(specs)
        state.poll_jobs_registered = {
            spec.node
            for spec in specs
            if is_push(spec.change_signal)
            or (spec.poll_seconds is not None and spec.probe_factory is not None)
        }
        log.info(
            "event loop wired: %d node(s) on the scheduler (boot + refresh scheduled)",
            len(processors),
        )
        return len(processors)
    except Exception:
        log.exception("event loop wiring failed — the app runs without it")
        return 0


def node_event_triggers(state: Any) -> Any:
    """REQ-2054: what a node's ``error`` or ``quarantine`` event fires -- the triggers on its
    table. A materialized view's node is no registered table, and nothing is on it."""
    from provisa.scheduler.table_triggers import table_event

    wiring = wired_for()

    def fired(node: str, event: str, payload: dict) -> None:
        if "/" not in node:
            return  # a materialized view's node
        source_id, qualified = node.split("/", 1)
        schema_name, table_name = qualified.split(".", 1)
        with bound_to(wiring):  # the triggers of the org whose table it is
            table_event(state, (source_id, schema_name, table_name), event, payload)

    return fired


def _cadence_moved(scheduler: Any, node: str, org_id: str, tbl: Any, src: Any) -> bool:
    """Whether ``node``, a wired source table, is polled on another interval than its cache_ttl
    -- its own, else its source's -- now declares. A push or signal node is polled on none."""
    from provisa.core.change_signal import is_poll, resolve_effective
    from provisa.events.processor import poll_job_id
    from provisa.federation.role_ttl import declared_cache_ttl

    signal = resolve_effective(
        tbl.change_signal, src.change_signal, tbl.live.strategy if tbl.live is not None else None
    )
    if not is_poll(signal):
        return False
    job = scheduler.get_job(poll_job_id(node, org_id))
    held = None if job is None else job.trigger.interval.total_seconds()
    declared = declared_cache_ttl(tbl, src)
    # The scheduler's shortest interval is 1 s: a cache_ttl of 0 is polled on that.
    return held != (1 if declared == 0 else declared)


def _take_off(state: Any, nodes: set[str], org_id: str) -> None:
    """Take ``nodes`` off the running event loop: each one's poll job is removed and its processor
    leaves the list the tick drains."""
    from provisa.events.processor import poll_job_id

    for node in nodes:
        job_id = poll_job_id(node, org_id)
        # A push node, or one with no cadence, was given no poll job.
        if state._scheduler.get_job(job_id) is not None:
            state._scheduler.remove_job(job_id)
        state.poll_jobs_registered.discard(node)
    # The SAME list the tick job closed over (wire_event_loop): it drains the nodes kept.
    processors = state.event_loop_processors
    processors[:] = [p for p in processors if p.node not in nodes]


async def wire_new_poll_jobs(*, state: Any, log: Any) -> int:
    """Per-node-scoped counterpart to :func:`wire_event_loop`, for a POLL source table (rss's poll
    cadence is the current example) registered against an ALREADY-RUNNING runtime — the case
    ``_rebuild_schemas_impl`` (provisa/api/app.py) hits on every ``registerTable``/table-edit
    mutation, which never calls ``wire_event_loop`` itself (only ``register_runtime``'s own per-org
    boot build does).

    Mirrors ``wire_push_listeners``'s own per-node idempotency (``state.push_listener_disconnects``)
    via ``state.poll_jobs_registered``: a node already in that set (seeded by ``wire_event_loop``'s
    own initial wiring, topped up here after) is skipped, unless its cache_ttl has changed since
    (:func:`_cadence_moved`): its job is put on the new interval, removed when it has none, and the
    node taken off when the table now never expires. An unchanged job is left as it is, so a
    rebuild does not restart its clock. Every worker runs this after each model build, so a changed
    interval holds on each of them. Registers a poll job ONLY for a node that
    doesn't have one yet or whose interval changed — it never re-derives ``build_adapter_loaders`` output against every other
    registered source or re-walks their specs, unlike calling ``wire_event_loop`` again here (tried
    and reverted: it re-derived adapter_loaders and re-walked EVERY registered source's poll-job
    registration on every rebuild and broke an unrelated, already-registered sqlite source's live
    queries — see the requirements entry for the account).

    Returns the number of poll jobs registered, new or on a new interval (0 when the event loop hasn't wired yet for this
    runtime, or there is no such node). Best-effort — never raises into the caller's
    schema-rebuild path, with one exception: ``RuntimeNotBuilt``, when the runtime this wiring is
    for was dropped while it ran. That is the caller's to state (``left_to_the_next_runtime``)."""
    try:
        db = getattr(state, "tenant_db", None)
        engine = getattr(state, "federation_engine", None)
        config = getattr(state, "config", None)
        scheduler = getattr(state, "_scheduler", None)
        processors = getattr(state, "event_loop_processors", None)
        if (
            db is None
            or engine is None
            or config is None
            or scheduler is None
            or processors is None
        ):
            # The event loop has never wired for this runtime (wire_event_loop hasn't run yet, or
            # its prerequisites weren't ready) — nothing to top up; its own next full wire covers it.
            return 0
        from provisa.federation.engine import MaterializeStoreUnconfigured

        try:
            engine.materialize_store_dsn()  # a store must be configured for the loop to wire
        except MaterializeStoreUnconfigured:
            return 0

        if not hasattr(state, "poll_jobs_registered"):
            state.poll_jobs_registered = set()

        from provisa.federation.registry_view import registered_sources, registered_tables

        all_sources = await registered_sources(state)
        registered_tables_ = await registered_tables(state)
        src_by_id = {s.id: s for s in all_sources}

        from provisa.core.request_context import require_current_org
        from provisa.events.nodes import source_node

        org_id = require_current_org()
        candidates = []
        for tbl in registered_tables_:
            src = src_by_id.get(tbl.source_id)
            if src is None:
                continue
            node = source_node(tbl.source_id, tbl.schema_name, tbl.table_name)
            if node not in state.poll_jobs_registered or _cadence_moved(
                scheduler, node, org_id, tbl, src
            ):
                candidates.append((src, tbl, node))
        if not candidates:
            return 0

        from provisa.events import supervisor
        from provisa.events.boot import build_processors, build_source_node_spec
        from provisa.events.processor import poll_job_id
        from provisa.events.source_loader import SourceRowLoader, UnsupportedSourceFetch

        _adapter_loaders = build_adapter_loaders(state, engine)
        _keyed_adapter_loaders = build_keyed_adapter_loaders(state, engine)
        row_loader = SourceRowLoader(
            engine, adapter_loaders=_adapter_loaders, keyed_adapter_loaders=_keyed_adapter_loaders
        )
        _warned: set[str] = set()

        wiring = wired_for()

        def source_fetch(src: Any, tbl: Any) -> Any:
            async def _fetch(_pending: list[dict]) -> list[dict]:
                try:
                    with bound_to(wiring):  # the source as its own org registered it
                        return await row_loader.load(src, tbl)
                except UnsupportedSourceFetch:
                    if src.id not in _warned:
                        log.warning(
                            "poll-job wiring: %s has no engine row-scan; adapter fetch not yet "
                            "wired — landing skipped",
                            src.id,
                        )
                        _warned.add(src.id)
                    return []

            return _fetch

        mvs = _views_built_here(getattr(state, "mv_registry", None), wired_for()[0])
        graph = _lineage(mvs, state, log)
        try:
            dependents_of = supervisor.dependents_of(graph)
        except ValueError:
            log.warning("poll-job wiring: MV lineage has a cycle — skipping")
            return 0

        bare_engine = getattr(engine, "engine", engine)
        registered_count = 0
        running = {p.node: p for p in processors}
        for src, tbl, node in candidates:
            spec = build_source_node_spec(
                tbl,
                src,
                engine=bare_engine,
                engine_runtime=engine,
                source_fetch=source_fetch,
                probe_scalar=make_probe_scalar(state, engine),
                source_probe=make_source_probe(state, _adapter_loaders, all_sources),
                replica_build=_replica_build_factory(state, db),  # REQ-1915
                write_lock=replica_write_lock_factory(state),  # REQ-1915
            )
            if spec is None:
                # Not a landed MATERIALIZED source, not yet type-resolved, or never expires: no node.
                if node in state.poll_jobs_registered:
                    _take_off(state, {node}, org_id)
                    # Its last build is told to the views over it directly (REQ-2031).
                    watched = state.replica_nodes
                    if watched is not None:  # None: no node here builds a replica
                        watched.pop((src.id, tbl.schema_name, tbl.table_name), None)
                    log.info("event loop: %s taken off, it is polled no more", node)
                continue
            state.poll_jobs_registered.add(node)  # never revisit, whether wired below or not
            replica_key = getattr(spec.handle, "replica_key", None)
            if replica_key is not None:  # REQ-1915: a whole-copy source node
                if getattr(state, "replica_nodes", None) is None:
                    state.replica_nodes = {}
                state.replica_nodes[replica_key] = node
                state.replica_dependents_of = dependents_of  # REQ-1165, as wire_event_loop
            if spec.poll_seconds is None or spec.probe_factory is None:
                # push node (owned by wire_push_listeners) or no cadence configured (any more).
                if scheduler.get_job(poll_job_id(node, org_id)) is not None:
                    scheduler.remove_job(poll_job_id(node, org_id))
                continue
            processor = running.get(node)
            if processor is None:
                [processor] = build_processors(
                    [spec], db=db, dependents_of=dependents_of, on_event=node_event_triggers(state)
                )
                # Mutate the SAME list wire_event_loop's own register_runtime call closed over for
                # the scheduled tick job — appending here is what makes the new node's landed events
                # actually get drained, without touching (or re-registering) the tick job itself.
                processors.append(processor)
            processor.register_poll_job(
                scheduler,
                seconds=spec.poll_seconds,
                probe_factory=spec.probe_factory,
                org_id=org_id,
            )
            registered_count += 1
            log.info("poll job wired: %s every %s s (source=%r)", node, spec.poll_seconds, src.id)
        return registered_count
    except RuntimeNotBuilt:
        raise  # the runtime this wiring is for is gone: its caller leaves it to the next one
    except Exception:
        log.exception("poll-job wiring failed — a new poll-only node may be missing its cadence")
        return 0


async def retire_unwired_nodes(*, state: Any, log: Any) -> list[str]:
    """The counterpart of :func:`wire_new_poll_jobs`: each node of the running event loop whose
    table or view the model no longer holds -- a table deleted, a view retired or no longer
    materialized (``app_rebuild`` unregisters its build) -- is taken off the loop: its poll job is
    removed and its processor leaves the list the tick drains. Left on, a retired view's poll job
    kept firing its build against the model it was wired from, and a ``@change``-kept view called
    its function with a table that is gone (REQ-2249). Returns the nodes taken off.

    A withdrawn view keeps its registered (disabled) build and so its node; a node put back is
    wired again by the next rebuild, as it is no longer in ``state.poll_jobs_registered``."""
    processors = getattr(state, "event_loop_processors", None)
    scheduler = getattr(state, "_scheduler", None)
    if processors is None or scheduler is None:
        # The event loop has never wired for this runtime: nothing runs to take off.
        return []
    from provisa.core.request_context import require_current_org
    from provisa.events.nodes import source_node, view_node
    from provisa.federation.registry_view import registered_tables

    held = {view_node(mv) for mv in state.mv_registry.all()} | {
        source_node(t.source_id, t.schema_name, t.table_name)
        for t in await registered_tables(state)
    }
    gone = [p.node for p in processors if p.node not in held]
    if not gone:
        return []
    _take_off(state, set(gone), require_current_org())
    log.info("event loop: %s taken off, no longer in the model", ", ".join(gone))
    return gone
