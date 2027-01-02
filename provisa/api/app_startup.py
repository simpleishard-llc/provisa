# Copyright (c) 2026 Kenneth Stott
# Canary: 32761564-4291-462b-a2d6-d4f1bb5d249f
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Application startup orchestration (REQ boot sequence).

Background tasks, protocol servers, scheduler, JVM prewarm, and demo
auto-registration, invoked by app.lifespan. Extracted from app.py.
state / _rebuild_schemas / _reconcile_live_engine are imported lazily inside
each function to avoid an app <-> app_startup import cycle.
"""

# complexity-gate: allow-ble=17 reason="startup orchestration relocated verbatim from app.py; each broad except makes a boot phase (background task/server/scheduler/prewarm/demo-registration/config-snapshot) best-effort — it logs and degrades that phase, never crashing boot/serve"

from __future__ import annotations

import asyncio
import concurrent.futures
import functools
import gc
import logging
import os
import time
from collections.abc import Awaitable, Callable, Coroutine

from provisa.audit.context import SystemReader, read_as
from provisa.federation.execution_auth import run_as_system


from provisa.api_source.models import ApiEndpoint as ApiEndpoint, ApiSource as ApiSource
from provisa.core.config_location import config_path_str
from provisa.api.admin.secret_redaction import redact_url_password  # REQ-1575
from provisa.core.connection_loop import spawn_background, spawn_long_lived
from provisa.core.models import ProvisaConfig  # noqa: F401
from typing import TYPE_CHECKING, Any, cast  # noqa: F401

if TYPE_CHECKING:
    from provisa.scheduler.holder import Holders

    pass


log = logging.getLogger(__name__)

#: REQ-1900: the once-per-launch boot work this worker runs in the background (spawn_background)
#: and readiness waits for: the graphql-demo registration and the schema build it ends with. Until
#: it has ended, the demo source's tables and catalogs are not built, so /ready answers 503; a
#: launcher or check that waits on /ready never reads the model mid-registration.
_READY_AFTER: list[concurrent.futures.Future[None]] = []

#: The once-per-launch boot work this worker starts once it reports ready, by name: a start waits
#: for none of it.
_AFTER_READY: list[tuple[str, Callable[[], Coroutine[Any, Any, None]]]] = []

#: REQ-2403: a part of the worker that makes one of its resources ready before the worker reports
#: ready. Each part registers ONE hook (:func:`register_ready_hook`); the readiness gate
#: (:func:`_warmup_readiness`) awaits every hook, in the order registered, after the boot's
#: background work has ended (``_READY_AFTER``) and before the worker reports ready.
ReadyHook = Callable[[logging.Logger], Awaitable[None]]
_READY_HOOKS: list[tuple[str, ReadyHook]] = []


#: The parts whose hook reads through the engine (``register_ready_hook(needs_engine=True)``).
_ENGINE_HOOKS: set[str] = set()


def register_ready_hook(name: str, hook: ReadyHook, *, needs_engine: bool = False) -> None:
    """Register ``hook`` as the part ``name`` of this worker's readiness (REQ-2403): the worker
    reports ready only after it has run. One hook per part; a name registered twice is a wiring
    error. ``needs_engine``: the hook reads through the engine, so while a provisioned engine is
    still waking the worker reports ready without it and it runs once the engine serves
    (REQ-1619: the site does not wait for the engine)."""
    if any(held == name for held, _ in _READY_HOOKS):
        raise ValueError(f"readiness hook {name!r} is registered already")
    _READY_HOOKS.append((name, hook))
    if needs_engine:
        _ENGINE_HOOKS.add(name)


async def _run_ready_hooks(_log: logging.Logger) -> None:  # REQ-2403
    """Every registered readiness hook, in order; one that reads through an engine still waking
    runs once it serves (REQ-1619)."""
    from provisa.federation.engine_wake import defer_to_engine

    for name, hook in list(_READY_HOOKS):
        run = functools.partial(_run_ready_hook, name, hook, _log)
        if name in _ENGINE_HOOKS and defer_to_engine(f"warm {name}", run):
            continue
        await run()


async def _run_ready_hook(name: str, hook: ReadyHook, _log: logging.Logger) -> None:  # REQ-2403
    """One readiness hook, timed in its own startup phase line."""
    started = time.monotonic()
    try:
        await hook(_log)
    except Exception:
        # Best-effort, as the warm-up's docstring states (_warmup_readiness): a hook that fails
        # must not wedge readiness. The same work runs on the first request that needs it and
        # raises its error there; this logs it loudly, naming the hook.
        _log.exception("readiness hook %r failed; serving anyway", name)
        return
    _log.warning(
        "startup phase %-20s %6.0f ms",
        f"warm {name}",
        (time.monotonic() - started) * 1000,
    )


#: REQ-2403: the operation name of the warm-up's read. A client never sends it, so the plan the
#: warm-up compiles is never one a client's query finds in the plan cache: the warm-up covers the
#: one-time costs, never a client shape's first compile.
_WARMUP_OPERATION = "ProvisaReadinessWarmup"


def warmup_query(schema: Any, in_place: frozenset[str]) -> str | None:  # REQ-2403
    """The warm-up's GraphQL read over ``schema`` (a role's data schema): one row of one leaf
    column of a table root field (a list field that takes ``limit``), the first one named in
    ``in_place`` (:func:`_fields_read_in_place`), or the first of all when the schema serves none
    of those. Provisa's own tables come first in a schema and are read off the control plane, so
    a warm-up of the first of all leaves what a source's read builds -- the engine's form of the
    statement, its terminal, the source's attach -- to the first client. None when the schema
    serves no table field: a role served no table has no data path to warm (REQ-2154)."""
    from graphql import (
        get_named_type,
        is_leaf_type,
        is_list_type,
        is_non_null_type,
        is_object_type,
    )

    query_type = schema.query_type
    if query_type is None:
        return None
    first: str | None = None
    for field_name, field in query_type.fields.items():
        returned = field.type.of_type if is_non_null_type(field.type) else field.type
        if not is_list_type(returned) or "limit" not in field.args:
            continue
        required = [
            a for a, arg in field.args.items() if is_non_null_type(arg.type) and a != "limit"
        ]
        if required:
            continue
        row_type = get_named_type(returned)
        if not is_object_type(row_type):
            continue
        column = next(
            (
                name
                for name, col in row_type.fields.items()
                if is_leaf_type(get_named_type(col.type)) and not col.args
            ),
            None,
        )
        if column is None:
            continue
        query = f"query {_WARMUP_OPERATION} {{ {field_name}(limit: 1) {{ {column} }} }}"
        if field_name in in_place:
            return query
        first = first or query
    return first


async def _fields_read_in_place(state: Any, context: Any) -> frozenset[str]:  # REQ-2403
    """The root fields of ``context`` whose table the bound engine reads live at its registered
    source: the warm-up reads one of these. A table served from a replica is not one, since its
    read could land the replica while the worker waits to report ready."""
    from provisa.federation.registry_view import registered_sources
    from provisa.federation.strategy import engine_attaches_source

    attached = {
        source.id
        for source in await registered_sources(state)
        if engine_attaches_source(state.federation_engine, source)
    }
    live = state.replica_routes.unfloored  # table id -> source id
    return frozenset(
        name for name, table in context.tables.items() if live.get(table.table_id) in attached
    )


@read_as(SystemReader.STARTUP)  # REQ-203
async def _warm_data_query(_log: logging.Logger) -> None:  # REQ-2403
    """One internal GraphQL read through the data endpoint (``POST /data/graphql``: plan, govern,
    route, execute, encode), as the system role, its answer discarded: what the first request
    builds on first use -- the modules it imports, the names table, the control-plane snapshots it
    reads, the engine and source connections it opens -- is built here, before the worker reports
    ready.

    The system role is ``org_admin``, the documented role of governed internal work
    (scheduler/jobs.py). The request is served in-process by the data router, bound to the
    deployment org, on a request thread of the pool clients' data requests run on (REQ-1882) and
    under their deadline (REQ-1905), so a source that never answers cannot hold readiness. No
    person is bound and no audit identity, so it is not audited (an internal read is not a user
    query, audit/context.py)."""
    from collections.abc import MutableMapping

    import httpx
    from fastapi import FastAPI

    from provisa.api.app import state  # lazy: avoid app<->app_startup cycle
    from provisa.api.data.endpoint import router as data_router
    from provisa.api.role_surface import role_surface
    from provisa.core import request_deadline
    from provisa.core.limits import bound_request_transport
    from provisa.core.request_context import (
        current_acting_role,
        reset_current_org,
        set_current_org,
    )
    from provisa.core.request_thread import RequestThreadMiddleware
    from provisa.entitlements.runtime import bound_request_scope

    # A person's query writes its span attributes with it; this read has no person, so it would
    # leave the module for the first client's request to load (run 51395549043).
    from provisa.observability import span_attrs  # noqa: F401
    from provisa.security.rights import ORG_ADMIN_ROLE

    org_token = set_current_org(state.org_id)
    try:
        surface = role_surface(state, ORG_ADMIN_ROLE)
        # A deployment whose model serves the system role nothing has no data path to warm.
        query = (
            None
            if surface is None
            else warmup_query(surface.schema, await _fields_read_in_place(state, surface.context))
        )
        if query is None:
            _log.warning("readiness warm-up: role %r is served no table to read", ORG_ADMIN_ROLE)
            return
        app = FastAPI()
        app.include_router(data_router)

        async def _as_system(scope: MutableMapping[str, Any], receive: Any, send: Any) -> None:
            scope = {
                **scope,
                "state": {**scope.get("state", {}), "role": ORG_ADMIN_ROLE},
            }
            with bound_request_transport("graphql"), request_deadline.request("graphql"):
                await app(scope, receive, send)

        role_token = current_acting_role.set(ORG_ADMIN_ROLE)
        try:
            with bound_request_scope(None):
                transport = httpx.ASGITransport(app=RequestThreadMiddleware(_as_system))
                async with httpx.AsyncClient(
                    transport=transport, base_url="http://warmup"
                ) as client:
                    resp = await client.post("/data/graphql", json={"query": query}, timeout=None)
        finally:
            current_acting_role.reset(role_token)
    finally:
        reset_current_org(org_token)
    body = resp.json()
    if resp.status_code != 200 or body.get("errors"):  # noqa: PLR2004 - HTTP OK
        raise RuntimeError(
            f"readiness warm-up read {query!r} answered {resp.status_code}: {resp.text[:500]}"
        )


async def _warm_names_tables(_log: logging.Logger) -> None:  # REQ-2403, REQ-467
    """The names table of the system role's context (``context_names``), the one role the warm-up
    reads as (:func:`_warm_data_query`). No other role's surface is read here: each is built when a
    request first acts as the role (REQ-1882, role_surface.LazySurface)."""
    from provisa.api.app import state  # lazy: avoid app<->app_startup cycle
    from provisa.api.role_surface import role_surface
    from provisa.compiler.names_table import context_names
    from provisa.core.request_context import reset_current_org, set_current_org
    from provisa.security.rights import ORG_ADMIN_ROLE

    org_token = set_current_org(state.org_id)
    try:
        surface = role_surface(state, ORG_ADMIN_ROLE)
        # A deployment that registers no system role has no context to name.
        if surface is not None:
            context_names(surface.context)
    finally:
        reset_current_org(org_token)


register_ready_hook("data query", _warm_data_query, needs_engine=True)
register_ready_hook("names tables", _warm_names_tables)


def _warm_translator(dialect: str) -> None:  # REQ-2403
    """Build what the translator reads on first use, so neither the process's import nor a
    client's first request pays for it: the polyfill grid with its forms on ``dialect`` (the
    engine's) parsed, and the pinned time zones' readings the pgwire catalog's macros hold."""
    from provisa.transpiler import pg_zones, polyfill

    polyfill.GRID.read_forms(dialect)
    _ = pg_zones.NAMES  # its first read takes the readings


def _warm_open() -> None:  # REQ-2006
    """Read what a sandbox's open reads from this release's own files, so a process started before
    its open does not take that time from the visitor: the commands Provisa ships and the noun
    dictionary its model's names are made with."""
    from provisa.core import builtin_commands, inflection

    builtin_commands.declared()
    inflection.rule_plural("orders")


async def _warm_engine(_log: logging.Logger) -> None:
    """The warm-up's engine half (see :func:`_warmup_readiness`)."""
    from provisa.api.app import state  # lazy: avoid app<->app_startup cycle

    try:
        if state.federation_engine.is_connected():
            state.federation_engine.cache_catalog()  # attach + boot-validate the store
            import sqlglot.expressions as exp

            # On a thread: /live and /health answer while it computes.
            await asyncio.to_thread(_warm_translator, state.federation_engine.dialect)
            await run_as_system(
                state.federation_engine, exp.select(exp.Literal.number(1)), "startup warm-up"
            )  # warm the engine terminal
    except Exception:
        _log.exception("readiness warmup probe failed; serving anyway")


async def _warmup_readiness(_log: logging.Logger) -> None:
    """Prime the lazy per-request paths so a user's FIRST interaction is not the cold one, then flip
    readiness (state.is_warm → /ready returns 200).

    Lifespan completing (and /health) only means dependencies are up. The first data query still
    lazily attaches the materialize store, opens the engine terminal, and initializes the transpiler
    — tens of seconds under load, which read as "the UI hung." This runs those once at boot:

      - cache_catalog() attaches AND boot-validates the API-result-cache / materialization store, so a
        misconfigured store fails in the STARTUP log, not mid-query after the browser already opened
        (the exact class of failure that once surfaced as a broken app).
      - a SELECT 1 engine probe warms the engine connection, the transpile path, and the result
        pipeline.

      - the ops reports that read the query audit log, which every audited statement is checked
        against, are found from their SQL (REQ-2403).

    REQ-1619: what reads through the engine does not hold readiness while a provisioned engine is
    still waking (it may never come): it runs once the engine serves (engine_wake.defer_to_engine).

    Best-effort: warmup is an optimization, so a failure must NOT wedge readiness (a launcher would
    never open the browser). It logs loudly and still flips ready; the same operation re-runs and
    surfaces any genuine error on the real query.
    """
    from provisa.api import build_after_answer
    from provisa.api.app import state  # lazy: avoid app<->app_startup cycle
    from provisa.audit.pipeline import unlogged_reports
    from provisa.federation.engine_wake import defer_to_engine

    try:
        await asyncio.to_thread(unlogged_reports)
    except Exception:
        _log.exception("readiness warmup of the audit reports failed; serving anyway")
    from provisa.api.sandbox_tier import own_org

    if own_org() is not None:
        await asyncio.to_thread(_warm_open)
    warm_engine = functools.partial(_warm_engine, _log)
    if not defer_to_engine("engine warm-up", warm_engine):
        await warm_engine()

    # Prime the admin GraphQL landing queries the UI hits first (Tables, Relationships,
    # Sources). Their resolvers open the control-plane pool and read per-table
    # columns for every registered table — cold on the first request, which reads as
    # "Loading tables…" hanging. Running them here (behind /ready) means the browser
    # opens onto warm pages. context_value={} → anonymous identity (dev/demo allows all).
    #
    # `{ domains { id } }` is NOT in this list: its resolver calls _resolve_admin_context, which
    # requires a request-bound active org (REQ-1293 — the tenant plane is isolated by schema), so
    # at boot it raised GraphQLError("'request'") on every start. There is no org to warm it for,
    # and the three queries above already open the same control-plane pool.
    # REQ-2006: none in a sandbox child, which holds no model of the deployment's org. Its
    # visitor's own pages are warmed once its sandbox is open (demo_warmup.warm_tour).
    landing = (
        ("{ tables { id } }", "{ relationships { id } }", "{ sources { id } }")
        if own_org() is None
        else ()
    )
    try:
        from provisa.api.admin.schema import admin_schema

        for _q in landing:
            _res = await admin_schema.execute(_q, context_value={})
            if _res.errors:
                _log.warning("warmup admin query %s: %s", _q, _res.errors)
    except Exception:
        _log.exception("admin warmup queries failed; serving anyway")

    # REQ-1911: what the boot built (the model, schemas, caches) lives as long as the worker, so it
    # moves to the permanent generation once, here: a full collection no longer walks it on every
    # request's behalf (the stall round measured each gen-2 pass at ~400 ms with it in the heap).
    # REQ-1900: the boot's background work ends before the worker is ready, and before its heap
    # is frozen (the build it ends with is part of what the boot built). Each future resolves
    # when its work ends, failed or not (spawn_background logs a failure by name).
    while _READY_AFTER:
        await asyncio.wrap_future(_READY_AFTER.pop(0))
    # REQ-2403: and so do the after-answer passes of the boot's builds, whose last phase builds
    # every role's surface. It ran on beside the first requests after ready, and held them up.
    passes = build_after_answer.draining(state.org_id)
    if passes is not None:
        await asyncio.wrap_future(passes)
    # REQ-2403: every part's resources are ready before the worker reports ready, and before its
    # heap is frozen (what they build lives as long as the worker).
    if own_org() is None:  # as the landing queries above: each reads the deployment's org
        await _run_ready_hooks(_log)
    gc.freeze()
    state.is_warm = True
    _log.warning("startup phase %-20s ready", "warmup")
    _start_after_ready()


def _start_after_ready() -> None:
    """Start the work of :data:`_AFTER_READY`, each on a background worker, or once the engine
    serves while a provisioned one is still waking (REQ-1619)."""
    from provisa.federation.engine_wake import defer_to_engine

    while _AFTER_READY:
        name, work = _AFTER_READY.pop(0)
        if not defer_to_engine(name, work):
            spawn_background(work(), name=name)


def control_plane_engines() -> list:  # REQ-2006
    """This process's control-plane engines: the ones it drops after a resume (vm_resume.Reconnect)
    and before suspending its VM (vm_resume.quiesce)."""
    from provisa.api.app import state  # lazy: avoid app<->app_startup cycle

    engines = [] if state.admin_db is None else [state.admin_db.engine]
    if state.tenant_engine is not None:
        engines.append(state.tenant_engine)
    return engines


def resume_engines() -> list:  # REQ-2006
    """Every engine whose pool this process drops after a resume: its control planes and every
    other pool of server connections it built (provisa.core.database.pooled_server_engines -- the
    org and region stores, the materialization and ingest stores)."""
    from provisa.core.database import pooled_server_engines

    return [*control_plane_engines(), *pooled_server_engines()]


def kept_sessions() -> list:  # REQ-2006
    """How to let go of each session this process keeps open outside a pool, after a resume: the
    push listeners' delta claims (federation.replica_locks), the scheduler holders' claims, and
    the LISTEN connections. Each opens a new session on its next use."""
    from provisa.api.app import state  # lazy: avoid app<->app_startup cycle
    from provisa.core.database import reconnect_listeners
    from provisa.federation.replica_locks import drop_delta_claims

    holders = {
        id(holder): holder
        for holder in (state._scheduler_holder, state._region_holder)
        if holder is not None
    }
    return [
        drop_delta_claims,
        *(holder.reconnect for holder in holders.values()),
        *reconnect_listeners(),
    ]


def _scheduler_holders(state: Any) -> "Holders":  # REQ-1900, REQ-1922
    """This process's claims on the scheduled and shared background work — the deployment's and
    its region's (``provisa.scheduler.holder.Holders``) — created on first use and closed at
    shutdown (app.py lifespan). A region's claim is scoped by the region's name part, so each
    region of a deployment holds its own; with no regions that part is empty and the region's claim
    IS the deployment's (a second session asking for the same lock would never get it)."""
    if state._scheduler_holder is None:
        from provisa.core import process_region
        from provisa.core.config_loader import load_control_plane
        from provisa.core.environments import region_part
        from provisa.scheduler.holder import SchedulerHolder

        from provisa.api.sandbox_tier import serves_sandboxes

        cp = load_control_plane(config_path_str())
        org_id = cp.resolved_org_id()
        if serves_sandboxes():
            # REQ-2006: the sandbox tier runs its own orgs' jobs and none of the deployment's, so
            # it holds a claim of its own: on the deployment's it could take the deployment's
            # jobs away from the API that serves every other org.
            org_id = f"{org_id}:sandbox-tier"
        state._scheduler_holder = SchedulerHolder(cp.resolved_platform_url(), org_id)
        part = region_part(process_region.region())
        state._region_holder = (
            SchedulerHolder(cp.resolved_platform_url(), f"{org_id}{part}")
            if part
            else state._scheduler_holder
        )
    from provisa.scheduler.holder import Holders as _Holders

    return _Holders(deployment=state._scheduler_holder, region=state._region_holder)


def _swept_registries(state: Any, shared_engine: Any) -> list[tuple[Any, Any]]:
    """What the reclamation loop sweeps. REQ-1266: each org environment's own views, swept through
    its own engine when it runs a dedicated one, else through ``shared_engine``. REQ-2006: on the
    sandbox tier, its own orgs' only: an orphan of the deployment's org is judged by its API."""
    from provisa.core.org_ids import runs_jobs_of

    return [
        (rt.federation_engine or shared_engine, rt.mv_registry)
        for rt in state.org_registry.runtimes()
        if runs_jobs_of(rt.org_id)
    ]


async def _start_background_tasks(_log: logging.Logger) -> None:
    """Start MV storage reclamation, warm-table, hot-table refresh, and SQLite staleness tasks."""

    # Start the MV reclamation loop whenever the engine is connected — not gated on MVs already
    # being registered. It idles cheaply on an empty registry and reaps removed/orphaned MV tables.
    # MV COMPUTE is the event loop's job now (REQ-966); this loop no longer refreshes MVs, so the two
    # never double-compute the same target table (Phase 6: legacy periodic CTAS refresh retired).
    # Gate on engine connectivity, not state.engine_conn: the latter is the Trino-only terminal and
    # is None for native engines (DuckDB), which still register MVs and accumulate orphan tables.
    from provisa.api.app import state  # lazy: avoid app<->app_startup cycle

    # REQ-1900, REQ-1922: every worker process starts these loops. The ones that act on SHARED
    # state run only in the worker holding its region's scheduler lock (provisa/scheduler/holder.py,
    # ``Holders.region``) — each works against the region's own stores, so every region runs its own:
    #   mv-reclamation     shared — drops tables in the region's materialization store.
    #   replica-hot        shared — it promotes and demotes busy tables in the region's replica
    #                      state (federation/replica_hot.evaluation_loop).
    #   idle reaper        NOT gated — it measures idleness from THIS process's activity.
    #   temp-tables        NOT gated — a session's liveness is known only to the worker holding it;
    #                      each worker renews its own sessions and drops what gone ones left.
    #   hot-table-refresh  NOT gated — each worker answers from its own hot rows (REQ-231).
    #   replica-facts      NOT gated — each worker keeps the facts of the replicas it reads.
    _holder = _scheduler_holders(state).region

    # REQ-1915: spool files a build left when its process died are removed at node start. A
    # file another worker's running build holds is locked and left alone.
    from provisa.federation.replica_spool import node_spool_directories, sweep as _sweep_spool

    for _spool in node_spool_directories():  # REQ-1992: each org's, in its folder
        _sweep_spool(_spool)

    async def _engine_loops() -> None:
        if state.federation_engine.is_connected():
            from provisa.entities.removal import RemovedTables
            from provisa.mv.refresh import reclamation_loop

            # REQ-1882: long-lived loops that touch the engine/control plane run on their own
            # threads (spawn_long_lived), never on the process loop that relays request I/O.
            shared_engine = state.federation_engine

            from provisa.federation.engine_wake import attach_if_serving

            async def _engine_serving() -> bool:
                # REQ-1448: the sweep dials the store through the shared terminal; a shard the idle
                # reaper took to zero is left alone (never woken, never dialed at its old address).
                return await attach_if_serving(state)

            state._mv_refresh_task = spawn_long_lived(
                reclamation_loop(
                    functools.partial(_swept_registries, state, shared_engine),
                    should_run=_holder.holds,
                    engine_serving=_engine_serving,
                    removed_entities=RemovedTables(state).sweep,
                ),
                name="mv-reclamation",
            )

        if state.federation_engine.is_connected():
            from provisa.core.boot_lock import expected_workers
            from provisa.federation.replica_hot import evaluation_loop as _hot_evaluation_loop

            # REQ-826: which busy tables are replicated is a decision taken once per deployment —
            # the holder's. It counts through the engine and writes the shared replica state.
            state._replica_hot_task = spawn_long_lived(
                _hot_evaluation_loop(state, should_run=_holder.holds, workers=expected_workers()),
                name="replica-hot",
            )

        if state.federation_engine.is_connected():
            # REQ-1913/REQ-231: the hot tier's interval, else the materialized-view default TTL.
            from provisa.cache.hot_tables import (
                HotTableManager,
                refresh_interval as _hot_refresh_interval,
            )

            _hot_interval = _hot_refresh_interval()

            async def _hot_refresh_loop() -> None:
                while True:
                    await asyncio.sleep(_hot_interval)
                    # Read on each pass: a boot whose engine was still waking loads the hot tables
                    # once it serves (app._load_hot_tables), which may be after this loop started.
                    hot_mgr = state.hot_manager
                    if hot_mgr is None:
                        continue
                    assert isinstance(hot_mgr, HotTableManager)
                    # Every worker's own rows, whoever holds the background work's lock.
                    await hot_mgr.refresh(state.federation_engine)

            state._hot_refresh_task = spawn_long_lived(
                _hot_refresh_loop(), name="hot-table-refresh"
            )

    # REQ-1619: these loops read through the engine. While a provisioned one is still waking they
    # are kept and started once it serves.
    from provisa.federation.engine_wake import defer_to_engine

    if not defer_to_engine("engine background loops", _engine_loops):
        await _engine_loops()

    # REQ-2006: the cloud's idle VMs are suspended, not stopped. Every worker sees its VM resume
    # and drops its pools of server connections and the sessions it keeps open then, so no
    # request or listener waits on a connection that died while the VM slept.
    from provisa import vm_resume

    state._resume_watch_task = spawn_long_lived(
        vm_resume.watch(vm_resume.Reconnect(resume_engines, kept_sessions)),
        name="resume-watch",
    )

    # REQ-1926: every worker keeps its own sessions' temporary-table schemas alive in the state of
    # their org environment, and drops the ones a session that is gone left in a store.
    from provisa.pgwire.temp_keeper import keep as _keep_temp_tables

    state._temp_keeper_task = spawn_long_lived(_keep_temp_tables(state), name="temp-tables")
    # REQ-2404: and re-reads the records of the replicas it has read recently, so its replica
    # facts follow every completion and failure, and asks for the refresh of each one read past
    # its freshness: an old copy is served at once only while this runs.
    from provisa.federation.replica_state_view import keep as _keep_replica_facts

    state._replica_facts_task = spawn_long_lived(_keep_replica_facts(state), name="replica-facts")
    # REQ-2176: and sweeps the principals' graph sessions: one past its retention, or whose
    # principal's roles changed, is ended.
    from provisa.api.graph_session import keep as _keep_graph_sessions

    state._graph_session_task = spawn_long_lived(_keep_graph_sessions(state), name="graph-sessions")
    # REQ-2179: and gives up, naming why, on the document scans a restart left running or that
    # have stopped moving.
    from provisa.api.admin.term_finding_router import keep as _keep_term_scans

    state._term_scan_task = spawn_long_lived(_keep_term_scans(state), name="term-scans")
    # REQ-2404: the save of each role's requests a second starts where its count is built
    # (app_loaders.apply_redis_settings), on the boot's load or on one after it.

    # REQ-1448: release the node under any engine shard that stops being queried. Started here with
    # the other background loops; it returns immediately on a deployment that does not provision its
    # own engines, where there is no node to release.
    from provisa.federation.engine_wake import start_idle_reaper

    start_idle_reaper(state)


def _evaluate_licensing(_log: logging.Logger) -> None:
    """Evaluate the offline trial/license once at startup; install state + shell banner (REQ-1137).

    The evaluated state is shared with every protocol surface via ``licensing.emit``; the surfaces
    emit the nag through their own out-of-band notice channels. When the trial has expired with no
    valid license, the "persistent shell banner" is the startup log line here. Fully offline —
    never blocks boot.

    REQ-1793: skipped entirely on the SaaS instance (PROVISA_MULTITENANCY). The nag and the
    "Unregistered" badge both exist to capture registration contact details in place of telemetry
    (REQ-1137) — on the hosted SaaS instance a user already supplied those at sign-in/sign-up, so
    both would be redundant and are never shown there."""
    try:
        import os

        from provisa.licensing import emit

        if os.environ.get("PROVISA_MULTITENANCY", "").strip().lower() in ("1", "true", "yes"):
            from provisa.licensing.machine_id import stable_machine_id
            from provisa.licensing.state import LicensingState

            emit.set_state(
                LicensingState(
                    machine_id=stable_machine_id(),
                    first_seen="",
                    elapsed_days=0.0,
                    trial_expired=False,
                    licensed=True,
                    license_reason="SaaS instance — registration already captured at sign-up",
                )
            )
            return

        import datetime

        from provisa.licensing.state import evaluate

        today = datetime.date.today()
        state = evaluate(now_epoch=today.toordinal() * 86400, today_iso=today.isoformat())
        emit.set_state(state)
        if state.should_nag:
            _log.warning("[Provisa] %s", state.nag_text)
    except Exception:
        # Licensing must NEVER block or degrade the product (REQ-1137) — a failure just skips the nag.
        _log.exception("licensing evaluation failed; continuing without a nag")


def _resolve_tls(cert_env: str, key_env: str) -> tuple[str, str] | None:
    """Per-server cert/key from its own env vars, else the node-wide PROVISA_TLS_CERT/KEY pair.

    REQ-1226: every protocol endpoint serves TLS in a cluster deploy. Certs are provisioned once per
    node — first-launch.sh generates a self-signed pair when none is supplied — and every server
    points at the same pair unless a per-protocol override is set."""
    # REQ-1913: each of these is an operator setting, named here by its environment variable.
    from provisa.core import settings_registry

    def _path(own_env: str, node_key: str) -> str | None:
        own = settings_registry.value(settings_registry.key_for_env(own_env))
        return own if own is not None else settings_registry.value(node_key)

    cert, key = _path(cert_env, "tls.cert"), _path(key_env, "tls.key")
    if cert is not None and key is not None:
        return cert, key
    return None


def _log_http_surfaces(app: Any, _log: logging.Logger) -> None:
    """The startup banner's line for each query surface on the HTTP listener."""
    from provisa.api.admin.system_health import HTTP_SURFACES, serving_http_surfaces

    serving = serving_http_surfaces(app)
    for name, path in HTTP_SURFACES.items():
        if name in serving:
            _log.info("%s endpoint listening at %s on the HTTP port", name, path)
        else:
            _log.warning("%s endpoint not served at %s", name, path)


async def _start_minted_pgwire(_log: logging.Logger) -> None:
    """The listener for minted tokens (REQ-2226): the one port a sandbox may reach. Under
    high-security mode no pgwire listener starts (REQ-693), and a command given a table is refused,
    naming why. TLS is the main listener's certificate without its client-certificate policy: the
    minted token authenticates the connection."""
    import ssl

    from provisa.api.app import state
    from provisa.core import settings_registry
    from provisa.pgwire.minted_server import start_minted_pgwire_server
    from provisa.security.high_security import pgwire_start_allowed

    port = settings_registry.value("server.minted_pgwire_port")
    if not port:
        return
    if not pgwire_start_allowed(state, port):
        _log.warning("minted-token pgwire listener not started: security.mode=high (REQ-693)")
        return
    try:
        pair = _resolve_tls("PROVISA_PGWIRE_CERT", "PROVISA_PGWIRE_KEY")
        context = None
        if pair is not None:
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(*pair)
        state._minted_pgwire_server = start_minted_pgwire_server(
            host="0.0.0.0",  # nosec B104 - a remote host reaches it; it accepts only minted tokens
            port=port,
            ssl_ctx=context,
        )
        _log.info("minted-token pgwire listener on 0.0.0.0:%d (TLS=%s)", port, context is not None)
    except Exception:
        _log.exception("minted-token pgwire listener startup failed")


async def _start_protocol_listeners(_log: logging.Logger) -> None:
    """Start the gRPC, Arrow Flight, pgwire, Bolt, MCP and airport listeners, each on its
    configured port -- unless this is a sandbox's or a demo template's own process (REQ-2006,
    amended 2026-11-30). Such a process is reached over HTTP only, through the UI server, and its
    supervisor starts many of them on one machine: none publishes these ports, and each would bind
    the one configured port of every protocol."""
    from provisa.api.app import state  # lazy: avoid app<->app_startup cycle
    from provisa.api.sandbox_tier import own_org

    own = own_org()
    if own is not None:
        _log.info(
            "%s's own process: reached over HTTP through the UI server; no gRPC, Arrow Flight, "
            "pgwire, Bolt, MCP or airport listener started (REQ-2006)",
            own,
        )
        return

    if state.wire_proto:
        try:
            from google.protobuf.internal import api_implementation
            from provisa.grpc.server import start_grpc_server

            # REQ-1904: the pure-Python protobuf backend is a silent multi-x serialization
            # slowdown versus the C++/upb backend — every gRPC row this process serializes pays
            # it, with nothing in a passing test or a working RPC to reveal it. Fails loudly here
            # (this repo's fail-closed convention, CLAUDE.md) rather than letting a misconfigured
            # environment (e.g. PROTOCOL_BUFFERS_PYTHON_IMPLEMENTATION=python, or a protobuf wheel
            # built without the upb extension) silently ship a working-but-slow server.
            _protobuf_impl = api_implementation.Type()
            if _protobuf_impl != "upb":
                raise RuntimeError(
                    f"protobuf backend is {_protobuf_impl!r}, not 'upb' — the pure-Python/cpp "
                    "backend is a multi-x serialization slowdown for gRPC. Check the installed "
                    "protobuf wheel and PROTOCOL_BUFFERS_PYTHON_IMPLEMENTATION."
                )

            from provisa.core import settings_registry

            grpc_port = settings_registry.value("server.grpc_port")  # REQ-1913
            _grpc_tls = _resolve_tls("PROVISA_GRPC_CERT", "PROVISA_GRPC_KEY")
            # Nothing is compiled here: each RPC is served from the service of the organisation
            # it is bound to, compiled from that organisation's own proto (grpc/descriptor.py).
            state._grpc_server = start_grpc_server(grpc_port, state, tls=_grpc_tls)
            _log.info(
                "gRPC server listening on %s:%d (TLS=%s)",
                state.hostname,
                grpc_port,
                _grpc_tls is not None,
            )
        except Exception:
            _log.exception("gRPC server startup failed")

    try:
        from provisa.api.flight.server import ProvisaFlightServer

        from provisa.core import settings_registry

        flight_port_base = settings_registry.value("server.flight_port")  # REQ-1913
        _flight_tls = _resolve_tls("PROVISA_FLIGHT_CERT", "PROVISA_FLIGHT_KEY")
        if _flight_tls is not None:
            _fc, _fk = _flight_tls
            with open(_fc, "rb") as _f:
                _flight_cert_bytes = _f.read()
            with open(_fk, "rb") as _f:
                _flight_key_bytes = _f.read()
            from provisa.security.mtls import flight_tls_kwargs
            from provisa.security.mtls import resolve_client_auth as _resolve_client_auth

            def _build_flight_server(port: int) -> "ProvisaFlightServer":
                # grpc+tls scheme + tls_certificates make FlightServerBase bind a TLS listener
                # (REQ-1226). REQ-1228 adds verify_client + root_certificates when a client CA is
                # configured.
                return ProvisaFlightServer(
                    state,
                    location=f"grpc+tls://127.0.0.1:{port}",
                    tls_certificates=[(_flight_cert_bytes, _flight_key_bytes)],
                    **flight_tls_kwargs(
                        _resolve_client_auth(
                            "PROVISA_FLIGHT_CLIENT_CA",
                            "PROVISA_FLIGHT_MTLS_MODE",
                            "PROVISA_FLIGHT_MTLS_BIND_PRINCIPAL",
                        )
                    ),
                )
        else:

            def _build_flight_server(port: int) -> "ProvisaFlightServer":
                return ProvisaFlightServer(
                    state,
                    location=f"grpc://127.0.0.1:{port}",
                )

        # REQ-1900: pyarrow's Flight server cannot share a port between processes (Arrow builds
        # its gRPC server with SO_REUSEPORT off and offers no switch), so under `--workers N` a
        # server per worker on the advertised port is not possible, and a port per worker leaves
        # the advertised one reaching a single worker. Each worker therefore runs its Flight
        # server on a loopback port the kernel picks (port 0 — nothing outside the host can dial
        # it, and no two workers can collide on it) and binds the ADVERTISED port itself with
        # SO_REUSEPORT, relaying each connection to its own server. See provisa/api/flight/relay.py
        # for what the relay does and does not touch (TLS stays end to end; the request still runs
        # on the Flight handler thread).
        flight_server = _build_flight_server(0)

        from provisa.api.flight.relay import FlightRelay, serve_in_background

        serve_in_background(flight_server)
        state._flight_server = flight_server

        state._flight_relay = FlightRelay(
            "0.0.0.0",  # nosec B104 - the Flight endpoint intentionally binds all interfaces
            flight_port_base,
            flight_server.port,
        )
        _log.info(
            "Arrow Flight server listening on %s:%d (TLS=%s)",
            state.hostname,
            flight_port_base,
            _flight_tls is not None,
        )
    except Exception:
        _log.exception("Arrow Flight server startup failed")

    from provisa.security.high_security import bolt_start_allowed, pgwire_start_allowed
    from provisa.security.mtls import apply_to_context, resolve_client_auth
    from provisa.security.sni import install as install_sni_capture

    from provisa.core import settings_registry

    pgwire_port = settings_registry.value("server.pgwire_port")  # REQ-1913; 0 = not started
    if pgwire_port and not pgwire_start_allowed(state, pgwire_port):
        # REQ-693: high-security mode never starts the pgwire server — the pgwire transport
        # has no per-connection client-side-decrypt handshake, so it cannot satisfy the
        # backend-never-sees-plaintext guarantee. Data reaches clients over KMS-gated HTTP only.
        _log.warning("pgwire server not started: security.mode=high (REQ-693)")
        pgwire_port = 0
    if pgwire_port:
        try:
            import ssl as _ssl
            from provisa.pgwire.server import start_pgwire_server

            # REQ-1623: the pgwire surface's search_path is NOT the control plane's. REQ-695 scopes
            # the internal asyncpg pool to org_<id>; a pgwire client never sees that schema — the
            # catalog presents tables under ``public`` (or a domain id) and ``current_schema()``
            # answers ``public``. Writing org_<id> into the reported setting here pointed every
            # client at a namespace holding none of its tables, named the BOOT org for every
            # session whatever org it was serving, and was a process-global one environment could
            # not have differed from anyway. The default ``public, "$user"`` is what this surface
            # actually presents.

            _ssl_ctx: _ssl.SSLContext | None = None
            _pgwire_tls = _resolve_tls("PROVISA_PGWIRE_CERT", "PROVISA_PGWIRE_KEY")
            _pgwire_mtls = None
            if _pgwire_tls is not None:
                _ssl_ctx = _ssl.SSLContext(_ssl.PROTOCOL_TLS_SERVER)
                _ssl_ctx.load_cert_chain(*_pgwire_tls)
                # REQ-1228: client-certificate verification, when the deployment configures a CA.
                _pgwire_mtls = resolve_client_auth(
                    "PROVISA_PGWIRE_CLIENT_CA",
                    "PROVISA_PGWIRE_MTLS_MODE",
                    "PROVISA_PGWIRE_MTLS_BIND_PRINCIPAL",
                )
                apply_to_context(_ssl_ctx, _pgwire_mtls)
                # REQ-1234: record the hostname the client dialed, so a pgwire connection to
                # acme.provisa.dev requests org 'acme' the way an HTTP Host header does.
                install_sni_capture(_ssl_ctx)

            state._pgwire_server = start_pgwire_server(
                host="0.0.0.0",  # nosec B104 - pgwire server intentionally binds all interfaces
                port=pgwire_port,
                ssl_ctx=_ssl_ctx,
            )
            _log.info(
                "pgwire server listening on 0.0.0.0:%d (TLS=%s)", pgwire_port, _ssl_ctx is not None
            )
        except Exception:
            _log.exception("pgwire server startup failed")

    bolt_port = settings_registry.value("server.bolt_port")  # REQ-1913; 0 = not started
    if bolt_port and not bolt_start_allowed(state, bolt_port):
        # REQ-693: high-security mode never starts the Bolt server — Bolt's HELLO/LOGON exchange
        # negotiates a credential, not a decryption context, so a Cypher result would cross the
        # wire as plaintext rows the backend had already seen.
        _log.warning("bolt server not started: security.mode=high (REQ-693)")
        bolt_port = 0
    if bolt_port:
        try:
            import ssl as _ssl_bolt
            from provisa.bolt.server import start_bolt_server

            _bolt_ssl_ctx: _ssl_bolt.SSLContext | None = None
            _bolt_tls = _resolve_tls("PROVISA_BOLT_CERT", "PROVISA_BOLT_KEY")
            if _bolt_tls is not None:
                _bolt_ssl_ctx = _ssl_bolt.SSLContext(_ssl_bolt.PROTOCOL_TLS_SERVER)
                _bolt_ssl_ctx.load_cert_chain(*_bolt_tls)
                # REQ-1228: same client-certificate policy pgwire applies, on Bolt's listener.
                apply_to_context(
                    _bolt_ssl_ctx,
                    resolve_client_auth(
                        "PROVISA_BOLT_CLIENT_CA",
                        "PROVISA_BOLT_MTLS_MODE",
                        "PROVISA_BOLT_MTLS_BIND_PRINCIPAL",
                    ),
                )
                # REQ-1234: the same hostname capture pgwire installs, on Bolt's listener.
                install_sni_capture(_bolt_ssl_ctx)

            state._bolt_listener = start_bolt_server(
                host="0.0.0.0",  # nosec B104 - bolt server intentionally binds all interfaces
                port=bolt_port,
                ssl_ctx=_bolt_ssl_ctx,
            )
            _log.info(
                "bolt server listening on 0.0.0.0:%d (TLS=%s)", bolt_port, _bolt_ssl_ctx is not None
            )
        except Exception:
            _log.exception("bolt server startup failed")

    # REQ-1008: MCP server (opt-in via PROVISA_MCP_PORT). Isolated one-line hook;
    # touches no scheduler/freshness/audit/meta-view code.
    try:
        from provisa.api.mcp import start_mcp_server

        start_mcp_server(state, _log)
    except (ImportError, OSError, RuntimeError, ValueError):
        # Opt-in server (PROVISA_MCP_PORT). Missing SDK (ImportError), port bind (OSError),
        # config/validation (ValueError/RuntimeError) must not abort app boot; anything else is
        # unexpected and propagates loudly.
        _log.exception("MCP server startup failed")

    # REQ-1120: airport Flight service (opt-in via PROVISA_AIRPORT_PORT). Serves the DuckDB
    # `airport` community-extension protocol over the governed query pipeline. Isolated hook.
    try:
        from provisa.api.airport import start_airport_server

        start_airport_server(state, _log)
    except (ImportError, OSError, RuntimeError, ValueError):
        # Opt-in server (PROVISA_AIRPORT_PORT). Missing dep (ImportError), port bind (OSError),
        # config/validation (ValueError/RuntimeError) must not abort app boot; anything else is
        # unexpected and propagates loudly.
        _log.exception("airport server startup failed")


async def _start_servers(_log: logging.Logger) -> None:
    """Start the protocol listeners (:func:`_start_protocol_listeners`), the minted-token pgwire
    listener and the APQ cache."""
    from provisa.api.app import state  # lazy: avoid app<->app_startup cycle

    _evaluate_licensing(_log)  # REQ-1135–1139: offline trial/license check + shell banner

    # REQ-1882 (amended 2026-09-29): every request runs on its own thread and loop; the process
    # loop only accepts connections and relays ASGI I/O. Work that outlives a request runs on the
    # background worker pool (server.background_workers), never here.
    from provisa.core.connection_loop import set_process_loop

    set_process_loop(asyncio.get_running_loop())
    # REQ-1882: what every request awaits, on a timer, when PROVISA_TASK_DUMP_S asks for it.
    from provisa.core.task_dump import start_from_env as _start_task_dump

    _start_task_dump()

    await _start_protocol_listeners(_log)
    await _start_minted_pgwire(_log)

    # REQ-2135: the SPARQL 1.1 Protocol endpoint is served on the HTTP listener; its subject IRIs
    # start with server.public_url, so the line says where they do, or that they can't yet.
    from provisa.core import settings_registry as _settings

    _public_url = _settings.value("server.public_url")
    _iri_base = redact_url_password(str(_public_url).rstrip("/")) if _public_url else None
    _log.info(
        "SPARQL subject IRIs under %s",
        f"{_iri_base}/id/"
        if _iri_base
        else "nothing: server.public_url is unset, so a query answering with one is refused",
    )

    # REQ-172: change events are on when the deployment names a broker for them; the producer is
    # this process's, started here and stopped by the lifespan.
    from provisa.kafka import change_events

    change_events.start()

    # REQ-2221: each process polls the health of the connector hosts it serves.
    from provisa.codesource import lifecycle

    spawn_long_lived(lifecycle.run(state), name="code-source-health")

    # Live Query Engines are each org's, started with its prod runtime once the process's
    # scheduler runs (provisa.api.app_rebuild.start_org_live_engine; REQ-1266).

    _start_apq_cache(_log)


def _start_apq_cache(_log: logging.Logger) -> None:
    """REQ-289: APQ cache uses the resolved cache.redis_url and apq.ttl (not raw env vars).
    REQ-829: with no URL, RedisAPQCache(None) uses embedded fakeredis so desktop
    exercises the same APQ code path as production."""
    from provisa.api.app import state  # lazy: avoid app<->app_startup cycle

    try:
        from provisa.apq.cache import RedisAPQCache

        state.apq_cache = RedisAPQCache(state.redis_url, ttl=state.apq_ttl)
        _log.info(
            "APQ cache initialized (Redis: %s, ttl=%ds)",
            redact_url_password(state.redis_url) or "embedded fakeredis",
            state.apq_ttl,
        )
    except Exception:
        _log.exception("APQ cache initialization failed")


def _start_scheduler(_log: logging.Logger) -> None:
    """Start APScheduler with config-based triggers, OTEL compaction, and the engine watcher."""
    from provisa.api.app import state  # lazy: avoid app<->app_startup cycle

    try:
        from provisa.core.cron import cron_trigger
        from apscheduler.triggers.interval import IntervalTrigger

        from provisa.api import column_drift
        from provisa.core import source_indexes
        from provisa.scheduler.jobs import new_scheduler

        # REQ-1900: every worker process starts this scheduler, and the deployment's jobs must
        # run once, not once per worker: the worker holding the scheduler lock on the platform
        # control plane runs them (provisa/scheduler/holder.py). REQ-1922: a region's jobs (its
        # view builds, source polls, row caches) run once per region, under its region's lock.
        # new_scheduler: a wakeup chain that never inherits a request's trace context -- see there.
        scheduler = new_scheduler(_scheduler_holders(state))
        source_indexes.schedule(scheduler)  # REQ-2404: in every worker, the sandbox tier's too
        column_drift.schedule(scheduler)  # REQ-2320: likewise, for the orgs whose jobs it runs
        from provisa.api.sandbox_tier import serves_sandboxes

        if serves_sandboxes():
            # REQ-2006: the sandbox tier's scheduler holds its sandboxes' and templates' own jobs
            # (each org's, wired when its runtime is built) and the sandbox reaper -- nothing of
            # the deployment's, which the deployment's API runs. Under process-per-sandbox the
            # reaper and the VM idle stop run once for the tier, in the process its supervisor
            # designates (sandbox_supervisor.Housekeeping), and in no child's scheduler.
            from provisa.api.sandbox_process import supervised

            once_for_the_tier = not supervised()
            from provisa.scheduler.jobs import reap_demo_sandboxes

            if once_for_the_tier:
                scheduler.add_job(
                    reap_demo_sandboxes,
                    trigger=cron_trigger("* * * * *"),
                    id="sandbox_reap",
                    name="sandboxes:reap_idle",
                    replace_existing=True,
                    max_instances=1,
                    coalesce=True,
                )
            from provisa.scheduler.jobs import queue_late_demo_templates

            # REQ-2049: a bundle the node marks ready after the start has its template built.
            scheduler.add_job(
                queue_late_demo_templates,
                trigger=cron_trigger("* * * * *"),
                id="sandbox_late_templates",
                name="sandboxes:queue_late_templates",
                replace_existing=True,
                max_instances=1,
                coalesce=True,
            )
            from provisa.scheduler.jobs import compact_otel_signals

            # REQ-862: the tier lands its own traces, so it merges them as the deployment's API
            # does; never merged, a first read of an ops view over them opened every batch file.
            scheduler.add_job(
                compact_otel_signals,
                trigger=cron_trigger(state.otel_compact_cron),
                id="otel_compact",
                name="otel:compact_signals",
                replace_existing=True,
                max_instances=1,
                coalesce=True,
            )
            from provisa import sandbox_wake

            if sandbox_wake.SANDBOX_INSTANCE is not None and once_for_the_tier:
                # REQ-2006: a tier on a VM of its own stops that VM when no sandbox is used.
                from datetime import UTC, datetime

                from provisa.scheduler.jobs import stop_idle_sandbox_vm

                scheduler.add_job(
                    stop_idle_sandbox_vm,
                    trigger=cron_trigger("* * * * *"),
                    kwargs={"since": datetime.now(UTC)},
                    id="sandbox_vm_idle_stop",
                    name="sandboxes:stop_idle_vm",
                    replace_existing=True,
                    max_instances=1,
                    coalesce=True,
                )
            scheduler.start()
            state._scheduler = scheduler
            _log.info("APScheduler started (sandbox tier)")
            return
        # REQ-1003: scheduled triggers are each org's, in its model store, scheduled per org by
        # register_org_triggers (the deployment org's once the boot has loaded its model, every
        # other org's when its runtime is built) -- never read from the config file here.
        from provisa.scheduler.jobs import (
            compact_otel_signals,
            reclaim_otel_storage,
            watch_engine,
        )

        scheduler.add_job(
            compact_otel_signals,
            trigger=cron_trigger(state.otel_compact_cron),
            id="otel_compact",
            name="otel:compact_signals",
            replace_existing=True,
            max_instances=1,
            coalesce=True,
        )
        # Hourly, not per-minute: expire_snapshots + remove_orphan_files rewrite table metadata and
        # list the whole object store. Nothing ran them before, so 93 MiB of data sat behind 57 GiB
        # of unreferenced files and filled the coordinator disk (REQ-303).
        scheduler.add_job(
            reclaim_otel_storage,
            trigger=cron_trigger("0 * * * *"),
            id="otel_reclaim",
            name="otel:reclaim_storage",
            replace_existing=True,
            max_instances=1,
            coalesce=True,
        )
        scheduler.add_job(
            watch_engine,
            trigger=cron_trigger("* * * * *"),
            id="engine_watch",
            name="engine:watcher",
            replace_existing=True,
        )
        # REQ-1523: an environment carrying an expiry is deleted with its schema and its store when
        # it passes. Per-minute, because the expiry is a deadline an org was told — an hour-grained
        # sweep would make a one-hour environment last up to two. Registered only where the
        # environments table is: it lives on the platform registry beside ``orgs``, so a deployment
        # with no admin plane bound has no expiries to fire. ``max_instances=1`` because retirement
        # drops schemas, and a second sweep starting mid-drop would retire what the first is holding.
        if state.admin_db is not None:
            from provisa.scheduler.jobs import reap_environments

            scheduler.add_job(
                reap_environments,
                trigger=cron_trigger("* * * * *"),
                id="env_reap",
                name="environments:reap_expired",
                replace_existing=True,
                max_instances=1,
                coalesce=True,
            )
        # REQ-1452/REQ-1455: drain the in-memory egress reports into the meter. Registered here
        # rather than by the plugin because the transports that report bytes are core code, and
        # the drain no-ops without the plugin (``meter_egress`` is a plugin passthrough).
        from provisa.core.egress import DRAIN_INTERVAL_SECONDS, drain_job

        scheduler.add_job(
            drain_job,
            trigger=IntervalTrigger(seconds=DRAIN_INTERVAL_SECONDS),
            id="egress_drain",
            name="billing:egress_drain",
            replace_existing=True,
            max_instances=1,
            coalesce=True,
        )
        # The commercial plugin's own scheduled billing work (the REQ-1455 trial sweep). A
        # deployment without the plugin registers nothing.
        from provisa.core.commerce import schedule_jobs

        schedule_jobs(scheduler)

        scheduler.start()
        state._scheduler = scheduler
        _log.info("APScheduler started")
        # REQ-1072: the metadata-export drain + per-org reconcile. Scheduled after start so a
        # config read that needs the running loop has one.
        try:
            from provisa.api.metadata_export.publishing import register_all_orgs

            # REQ-1882: reads the control plane — a background worker, not the process loop.
            spawn_background(register_all_orgs(scheduler), name="metadata-export-register")
        except (ImportError, RuntimeError):
            _log.exception("metadata export sync jobs could not be scheduled")
        # REQ-2247: each Syncing entry's scheduled Import, on the same scheduler.
        from provisa.api.admin.syncing_import import register_all_orgs as register_imports

        spawn_background(register_imports(scheduler), name="syncing-import-register")
        # Wire the event loop onto the same scheduler (REQ-941) — best-effort, never bricks boot.
        try:
            from provisa.events.app_wiring import wire_event_loop

            spawn_background(
                wire_event_loop(scheduler, state=state, log=_log), name="event-loop-wiring"
            )
        except (ImportError, RuntimeError):
            _log.exception("event loop wiring could not be scheduled")
    except Exception:
        _log.exception("APScheduler startup failed")


async def _seed_sandbox_org(_log: logging.Logger) -> None:  # REQ-1598
    """Build the hosted platform's sandbox org, if this deployment is the hosted platform.

    The switch is the commerce seam, not an environment variable of its own: the sandbox org exists
    to hand a stranger the product the platform SELLS, so the deployments that need one are exactly
    the deployments that sell it. A self-hosted install has no public sign-in page, no open invite
    on it, and no reason to carry a spare org's schema.
    """
    from provisa.api.app import state  # lazy: avoid app<->app_startup cycle
    from provisa.api.sandbox_tier import serves_sandboxes
    from provisa.core.commerce import enabled as commerce_enabled

    if serves_sandboxes():
        # REQ-2006: the sandbox tier builds the demos' template orgs, and no ordinary org.
        await _seed_demo_templates(_log)
        return
    if not commerce_enabled():
        return
    if state.admin_db is None:
        raise RuntimeError(
            "The sandbox org needs the control-plane registry, which is "
            "not bound — a commercial deployment always has one"
        )
    from provisa.api.sandbox_org import SANDBOX_ORG_ID, ensure_sandbox_org

    outcome = await ensure_sandbox_org(state.admin_db)
    _log.info("sandbox org %s: %s", SANDBOX_ORG_ID, outcome)


async def _seed_demo_templates(_log: logging.Logger) -> None:  # REQ-2006
    """On the sandbox tier: the template org of every published demo, built at deploy time so a
    visitor's sandbox is a copy of data landed before they arrived."""
    from provisa.api.app import state  # lazy: avoid app<->app_startup cycle
    import threading

    from provisa.api.demo_templates import (
        ensure_demo_templates,
        load_embedding_models,
        own_demos,
        prefetch_connector_bundles,
        preload_embedding_models,
        sandbox_demo,
    )
    from provisa.api.sandbox_process import supervised
    from provisa.api.sandbox_tier import is_template_org, own_org

    if state.admin_db is None:
        raise RuntimeError("The demo templates need the control-plane registry, which is not bound")
    # Each of this process's own demos (REQ-2006, amended 2026-11-30): every demo in a process
    # serving the tier, a template's process its own demo's, a visitor sandbox's none.
    if own_demos():
        # The demos' connector bundles are fetched beside the template builds, on a thread of
        # their own: hundreds of megabytes that no request should wait for.
        threading.Thread(
            target=prefetch_connector_bundles, daemon=True, name="demo-connector-bundles"
        ).start()
        # Their embedding models likewise: importing and loading one outlasted a search's timeout.
        threading.Thread(
            target=load_embedding_models, daemon=True, name="demo-embedding-models"
        ).start()
    elif (own := own_org()) is not None and not is_template_org(own):
        # A visitor sandbox's process preloads the embedding models of the demo it was opened from
        # (REQ-2006, amended 2026-11-30), so its visitor's first search does not load one on demand.
        # Its connector bundles stay with its template's process: they are staged on the node's
        # disk (the runtime-deps cache), which every process of the node reads.
        # One started before any open has them loaded once its open is over (sandbox_process.open_here).
        demo = await sandbox_demo(state.admin_db, own)
        if demo is not None:
            preload_embedding_models(demo)
    if not supervised():
        # A release changed since the tier last started: its visitors' sandboxes have the old
        # schema. Under a supervisor its designated process does this (demo_sandbox.housekeep).
        from datetime import UTC, datetime

        from provisa.api.demo_sandbox import reap_visitors_of_another_release

        # This process is the tier, starting now: every sandbox open is of an earlier start.
        for org_id in await reap_visitors_of_another_release(datetime.now(UTC)):
            _log.info("demo sandbox %s reaped: opened under an earlier release", org_id)
    for demo, outcome in (await ensure_demo_templates(state.admin_db)).items():
        _log.info("demo template %s: %s", demo, outcome)


# (rel_id, source_table, target_table, source_column, target_column, cardinality, alias, kind).
# REQ-2371: each states its kind, confirmed, as a shipped demo states every relationship's.
# Seeded for the auto-registered graphql-demo source. Every source_column MUST be a column the demo
# config lands for source_table (asserted by tests/unit/test_demo_relationship_keys.py): the mapper's
# _detect_relationships keys a many-to-one on the raw GQL object field and cannot name-match it
# (employee != employeeId), so it emits an empty source_column that these rows correct. schedules
# keys on the landed employee_id scalar (config gql_selection "employee_id: employee { id }"), not
# the raw employee object field -- keying on a column the config does not land refuses the startup
# column-drop of the stale object field. No pets<->assignments breed_name row: either direction makes
# breed_name a replica key and it repeats on both tables (pets reach assignments via animal_breeds).
# A row whose id the demo config also declares replaces the config's after it loads, so it states
# exactly what the config states, alias included (tests/unit/test_demo_relationship_keys.py).
_DEMO_GRAPHQL_RELATIONSHIPS: tuple[tuple[str, str, str, str, str, str, str | None, str], ...] = (
    (
        "employees_to_assignments",
        "employees",
        "assignments",
        "id",
        "employee_id",
        "one-to-many",
        None,
        "related",
    ),
    (
        "pets-to-shelter-breed",
        "pets",
        "animal_breeds",
        "breed_name",
        "name",
        "many-to-one",
        "BREED_INFO",
        "related",
    ),
    (
        "shelter-breed-to-pets",
        "animal_breeds",
        "pets",
        "name",
        "breed_name",
        "one-to-many",
        "PETS_OF_BREED",
        "related",
    ),
    (
        "shelter-assignments-to-employees",
        "assignments",
        "employees",
        "employee_id",
        "id",
        "many-to-one",
        "ASSIGNMENT_EMPLOYEE",
        "related",
    ),
    (
        "gql_remote__graphql-demo__schedules__employee",
        "schedules",
        "employees",
        "employee_id",
        "id",
        "many-to-one",
        "IS_EMPLOYEE",
        "related",
    ),
)


async def _auto_register_graphql_demo(_log: logging.Logger) -> None:
    """Auto-register the graphql-demo source when GRAPHQL_DEMO_ENABLED is truthy.

    GRAPHQL_DEMO_ENABLED is the only switch. It previously also fired on a set GRAPHQL_DEMO_URL,
    but docker-compose.app.yml:33 always injects that variable (defaulting to the compose service
    hostname), so ``GRAPHQL_DEMO_ENABLED=false`` never took effect: every deploy without a
    graphql-demo container introspected ``graphql-demo:4000`` at startup and raised
    ``Errno -3 Temporary failure in name resolution``. The URL says WHERE the demo lives, not
    WHETHER it exists.
    """
    from provisa.api.app import _rebuild_schemas, state  # lazy: avoid app<->app_startup cycle

    if os.environ.get("GRAPHQL_DEMO_ENABLED", "").lower() not in ("1", "true", "yes"):
        return
    _graphql_demo_url = os.environ.get("GRAPHQL_DEMO_URL", "http://graphql-demo:4000/graphql")

    async def _register_graphql_demo() -> None:
        from provisa.api.admin.graphql_remote_router import (
            _introspect_and_map,
            _upsert_tables_to_semantic_layer,
            GraphQLRemoteRegistration,
        )

        try:
            tables, functions, relationships = await _introspect_and_map(
                "graphql-demo",
                _graphql_demo_url,
                "",
                "shelter",
                None,
            )
            reg = GraphQLRemoteRegistration(
                source_id="graphql-demo",
                url=_graphql_demo_url,
                namespace="",
                domain_id="shelter",
                cache_ttl=300,
                tables=tables,
                functions=functions,
                relationships=relationships,
            )
            _demo_pool = state.model_db
            if _demo_pool is not None:
                async with _demo_pool.acquire() as _conn:
                    from provisa.core.repositories import source as _source_repo

                    await _source_repo.save_row(
                        _conn,
                        {
                            "id": "graphql-demo",
                            "type": "graphql_remote",
                            "host": "",
                            "port": 0,
                            "database": "",
                            "username": "",
                            "dialect": "",
                            "path": _graphql_demo_url,
                            "description": (
                                "Animal shelter GraphQL API — staff schedules, breed catalogue, "
                                "and animal assignment records managed by shelter operations"
                            ),
                        },
                        update_columns=["path", "description"],
                    )
                    from provisa.core.repositories import domain as domain_repo

                    await domain_repo.ensure(
                        _conn, "shelter", "Animal shelter staff and breed management"
                    )
                from provisa.api.org_runtime import count_source_moves

                # REQ-1914: held at the version of the source as just stored.
                _versions = await count_source_moves(state, _demo_pool)
                state.graphql_remote_sources.hold(
                    "graphql-demo", reg.model_dump(), version=_versions["graphql-demo"]
                )
                from provisa.api.admin.read_rights import SERVICE_READER

                # The boot's own seed: Provisa's identity, which shows nothing to a person.
                await _upsert_tables_to_semantic_layer(
                    "graphql-demo",
                    "shelter",
                    tables,
                    _demo_pool,
                    SERVICE_READER,
                )
                from provisa.api.admin.graphql_remote_router import (
                    _upsert_relationships_to_semantic_layer,
                )

                await _upsert_relationships_to_semantic_layer(relationships, _demo_pool, state)
                from provisa.core.models import Cardinality, RelationKind, Relationship
                from provisa.core.repositories import relationship as rel_repo

                async with _demo_pool.acquire() as _rel_conn:
                    _pg_rel = _rel_conn
                    for (
                        _rel_id,
                        _src_tbl,
                        _tgt_tbl,
                        _src_col,
                        _tgt_col,
                        _card,
                        _alias,
                        _kind,
                    ) in _DEMO_GRAPHQL_RELATIONSHIPS:
                        # No per-relationship catch: a seed that names a table/column the registry
                        # does not hold is a bug in the seed, not a tolerable miss -- let it fail the
                        # registration by name (rel_repo.upsert raises) rather than warn and leave
                        # the relationship silently absent.
                        await rel_repo.upsert(
                            _pg_rel,
                            Relationship(
                                id=_rel_id,
                                source_table_id=_src_tbl,
                                target_table_id=_tgt_tbl,
                                source_column=_src_col,
                                target_column=_tgt_col,
                                cardinality=Cardinality(_card),
                                alias=_alias,
                                relation_kind=RelationKind(_kind),
                                relation_kind_confirmed=True,
                            ),
                        )
            _log.info(
                "Auto-registered graphql-demo source (%d tables, %d functions)",
                len(tables),
                len(functions),
            )
            await _rebuild_schemas()
        except Exception as exc:  # allow-ble: only a refused connection is handled; anything else is re-raised for spawn_background to log with its traceback
            import httpx

            from provisa.core.http_failure import connection_refused, describe_http_failure

            if not (isinstance(exc, httpx.HTTPError) and connection_refused(exc)):
                raise
            # The demo service is down: an outage its launcher (REQ-1100) should have prevented,
            # named in one line. A traceback is for a failure nobody expects.
            _log.warning(
                "graphql-demo auto-registration skipped: %s; the source is registered by the next start with the service up",  # noqa: E501
                f"{describe_http_failure(exc)}",
            )

    async def _register_graphql_demo_as_one_change() -> None:
        # REQ-1524: the seed writes the model (its source, tables and relationships), and every
        # model write is part of a change. This worker runs after the boot's change has closed,
        # so it opens its own.
        from provisa.core import model_change

        async with model_change.scope("register graphql-demo"):
            await _register_graphql_demo()

    # REQ-1882: introspects the demo service and rebuilds schemas — a background worker. REQ-1900:
    # boot work, so readiness waits for it (_warmup_readiness).
    _READY_AFTER.append(
        spawn_background(_register_graphql_demo_as_one_change(), name="graphql-demo-register")
    )


def _fill_demo_context(_log: logging.Logger) -> None:  # REQ-2281, REQ-2282
    """The default demo's Context pages are filled once this worker reports ready, which the
    graphql-demo registration (its terms and tables) comes before."""
    from provisa.api import demo_context

    _AFTER_READY.append(("demo-context", functools.partial(demo_context.load, _log)))


async def _capture_config_boot_snapshot(_log: logging.Logger) -> None:
    """Snapshot the config generated from live state ONCE at end of boot — after all runtime
    auto-derivation (FK tracking, graphql-remote) — as the admin config-diff baseline, so the diff
    shows only changes made SINCE startup (REQ-164). Opt-in via ``config_live_export``; another boot
    phase best-effort — a failure degrades the diff to the on-disk file, never bricking boot."""
    from provisa.api.app import state

    if not getattr(state, "config_live_export", False):
        return
    try:
        from provisa.api.admin.config_export import build_live_config_yaml

        state.config_boot_snapshot = await build_live_config_yaml()
    except Exception:
        _log.exception("Failed to capture config boot snapshot")
