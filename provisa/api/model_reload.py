# Copyright (c) 2026 Kenneth Stott
# Canary: 8e3a6d14-2f7b-4c95-b0e8-7d1c5a9f3e26
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What a worker process reloads when a config stamp changes (REQ-1914).

A model or governance change made through one worker is written to the control plane, and the
control plane advances the ``model`` stamp of that org's plane in the same transaction
(``provisa/core/config_stamp.py``). Every other worker of every instance holds a compiled copy of
that model in an :class:`OrgRuntime`; its config watcher (``provisa/core/config_watch.py``) finds
the stored stamp ahead of the one the copy was built at and calls :func:`reload_model` — the same
``_rebuild_schemas`` the worker that made the change runs for itself.

The same watcher carries the operator settings (the platform plane's ``settings`` stamp) and each
org's own settings (its plane's ``settings`` stamp), each a separate stamp so a change of one kind
does not reload another.
"""

# Requirements: REQ-1914

from __future__ import annotations

import asyncio

import dataclasses

import json
import logging
import time
from types import SimpleNamespace
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, cast

from provisa.api import rebuild_trace
from provisa.core import (
    config_stamp,
    config_watch,
    deployment_settings,
    domain_policy,
    model_change,
    source_indexes,
)
from provisa.core.config_watch import NOT_RELOADED, Target
from provisa.core.connection_loop import spawn_background
from provisa.core.environments import PROD
from provisa.core.request_context import (
    reset_current_env,
    reset_current_org,
    set_current_env,
    set_current_org,
)
from provisa.core.runtime_gone import RuntimeNotBuilt, left_to_the_next_runtime

if TYPE_CHECKING:
    from provisa.api.org_runtime import OrgRuntime
    from provisa.core.models import ProvisaConfig
    from provisa.federation.replica_address import ReplicaRoutes

log = logging.getLogger(__name__)

# The columns of a ``sources`` row a worker's per-source state is built from.
_CONNECTION_COLUMNS = (
    "type",
    "host",
    "port",
    "base_url",
    "database",
    "username",
    "password_ref",
    "path",
    "federation_hints",
    "mapping",
    "download_from",
    "binding",
    "synthetic",
    # REQ-1919: the pool's own settings, the store's to hold.
    "pool_min",
    "pool_max",
    "use_pgbouncer",
    "pgbouncer_port",
)

# Of those, what sizes a pool and changes nothing a read of the source reaches.
_POOL_SIZE = ("pool_min", "pool_max")
_REACH = tuple(i for i, c in enumerate(_CONNECTION_COLUMNS) if c not in _POOL_SIZE)

# And what says which database it is, whichever environment the row is of.
_DATABASE = tuple(i for i in _REACH if _CONNECTION_COLUMNS[i] not in ("binding", "synthetic"))
_BINDING = _CONNECTION_COLUMNS.index("binding")

# How long a changed source with no pool yet waits for its next try, and how long one try takes
# at most: it holds the runtime's rebuild lock.
_RECONNECT_AFTER_S = 30.0
_RECONNECT_WITHIN_S = 10.0

# The per-source maps a worker holds, dropped for a source whose row is gone.
_SOURCE_MAPS = (
    "source_types",
    "source_dialects",
    "source_catalogs",
    "source_dsns",
    "source_cache",
    "source_allowed_domains",
    "source_federation_hints",
)


def _connection(row: dict) -> tuple:
    return tuple(json.dumps(row[c], sort_keys=True, default=str) for c in _CONNECTION_COLUMNS)


def connections_of(rows: dict[str, dict]) -> dict[str, tuple]:
    """What a runtime records of the ``sources`` rows its per-source state was built from
    (``OrgRuntime.source_rows``)."""
    from provisa.core.models import BUILT_IN_SOURCE_IDS

    return {sid: _connection(row) for sid, row in rows.items() if sid not in BUILT_IN_SOURCE_IDS}


async def registered_source_rows(conn: Any) -> dict[str, dict]:
    """The ``sources`` rows a schema build reads, by id: the sources in service.

    A retired source is not one (REQ-2248): its row is kept under a key of its own
    (:func:`provisa.core.repositories.retirement.retired_key`), which is no source id, and it has
    no pool, catalog or attach. Read through the one reader of the sources in service, so a build
    and the admin reads cannot disagree about which those are. A restored source is back among
    them at its id, and :func:`reconcile_sources` builds it as added. A withdrawn source is not
    one either (REQ-1921): no engine attaches it and it has no pool; put back, it is built as
    added."""
    from provisa.core.repositories import source as source_repo

    return {row["id"]: row for row in await source_repo.list_in_production(conn)}


async def reconcile_sources(rows: dict[str, dict]) -> None:
    """Bring this worker's per-source state (direct pool, dialect, catalog name) in line with the
    ``sources`` rows just read by the schema build.

    The worker that registers, changes or deletes a source updates its own state in the mutation;
    every other worker reaches the same state here, when its model reload reads the changed rows.
    A source is built from its row, which holds its settings and its credential's reference
    (REQ-1919, REQ-1695).

    A failure here does not stop the schema build it runs in (REQ-1914): the build is what puts a
    hidden column, a row filter or a mask in force on this worker, and that must not wait on a
    source's credentials or reachability. The failure is logged with its traceback, the recorded
    rows are left as they were, and the next build tries the same sources again. An environment's
    source whose connection changed is refused by name until it has its pool
    (``OrgRuntime.unreached_sources``), tried again by :func:`reconnect_moved`.

    What the model in force may no longer read of a source comes first, before any pool is taken
    down: with no pool a read goes to the engine the org's environments share. Not read, it fails
    the build, as any other read of the model does.
    """
    from provisa.api.app import state

    await _take_off_source(state._active_runtime())
    try:
        await _reconcile_sources(rows)
    except Exception:  # allow-ble: governance reload must not depend on source connection state
        log.exception("source state could not be brought in line with the registered sources")


async def _reconcile_sources(rows: dict[str, dict]) -> None:
    from provisa.api.admin.schema_common import _drop_source_on_engine
    from provisa.api.app import state
    from provisa.api.app_loaders import forget_source_enums
    from provisa.core.env_classes import BINDING_COLUMN, OWN, SYNTHETIC, UNBOUND
    from provisa.core.repositories.source import source_from_row

    rt = state._active_runtime()
    # REQ-1942: first, and whatever happens to the pools below -- what a read is refused by.
    if rt.env != PROD:
        rt.take_bindings(
            frozenset(sid for sid, row in rows.items() if row[BINDING_COLUMN] == UNBOUND),
            {sid: rt.env for sid, row in rows.items() if row[BINDING_COLUMN] == OWN},
        )
    seen = connections_of(rows)
    # REQ-1914: what is here was made before the source's last change, whatever its row says now:
    # no statement is handed its driver (SourcePool.of).
    behind = state.source_pools.behind(rt.source_versions_now)
    known = rt.source_rows
    if known is None:
        # This runtime's first schema build: its per-source state was built by the boot or the
        # org build just before. Recorded as the state to compare against, but for the sources
        # another worker changed in between.
        before = (None,) * len(_CONNECTION_COLUMNS)
        known = {sid: before if sid in behind else row for sid, row in seen.items()}
        if not behind & seen.keys():
            rt.source_rows = seen
            return
    changed = [sid for sid in seen if sid in known and (known[sid] != seen[sid] or sid in behind)]
    added = [sid for sid in seen if sid not in known]
    removed = [sid for sid in known if sid not in seen]
    # REQ-1921: an added source this worker has published no catalog for -- one put back, or
    # registered by another worker -- is attached by this worker's engine below, as the worker
    # that registers a source attaches it in the mutation.
    unattached = [sid for sid in added if sid not in rt.source_catalogs]
    moved = {sid for sid in changed if any(known[sid][i] != seen[sid][i] for i in _REACH)}
    if rt.env != PROD:
        # Before its pool goes: with none a read goes to the engine's attach of the source.
        connected = {sid for sid in seen if rows[sid][BINDING_COLUMN] not in (UNBOUND, SYNTHETIC)}
        _put_unreached(rt, frozenset((rt.unreached_sources | moved) & connected))
    if changed or removed:
        await state.source_pools.remove(*changed, *removed)
    # REQ-1914: the engine's attach is of the connection before. Its reads are refused already
    # (take_source_rows), and the model being built comes into force with it gone.
    for sid in sorted(moved):
        catalog = rt.source_catalogs.get(sid)
        if catalog is not None:  # None: withdrawn from the engine, or never attached on it
            await _release_on_engine(state, sid, catalog)
    for sid in removed:
        # The deleting worker detached the source from ITS engine; this worker's engine (an
        # in-process attach, a pgwire replica endpoint) is its own and is detached here, by the
        # same call, under the catalog name it was attached under — read before it is forgotten.
        _drop_source_on_engine(state, sid)
        for name in _SOURCE_MAPS:
            getattr(rt, name).pop(sid, None)
        # REQ-1921: a withdrawn/deleted source leaves the runtime registry so _walk_registry
        # cannot build a source object for it and then crash at source_catalogs[sid].
        rt.runtime_sources.pop(sid, None)
        # REQ-1914: and each remote's registration, of whichever kind.
        for registrations in (
            state.graphql_remote_sources,
            state.grpc_remote_sources,
            state.openapi_specs,
        ):
            registrations.drop(sid)
        forget_source_enums(rt, sid)
    if removed:
        # A source's tables leave with its type: every reader of the published tables types each
        # one by its source (materialization.is_native_read), and the build publishes its own
        # tables only at its end. Withdrawn or deleted (REQ-1921), the source's tables are served
        # by no role from here on.
        rt.withdraw_sources(set(removed))
    if added or changed:
        # REQ-1919: each source as the store holds it — an admin's edit governs, and the file's
        # declaration of the same id is never read.
        # REQ-1491, REQ-1942: a source reached through no connection gets no pool.
        # Only the added and changed sources: the others keep their pools and the enums they
        # declared when last read (SourcePool.add returns for a source it already holds), and are
        # not contacted, so a registered source whose server is down neither slows nor fails the
        # build of the one just added.
        models = [
            source_from_row(rows[sid])
            for sid in (*added, *changed)
            if rows[sid][BINDING_COLUMN] not in (UNBOUND, SYNTHETIC)
        ]
        # REQ-1914: and a moved one this worker's engine holds a catalog of is made again from the
        # rows just read, unless the catalog was made from rows as new (``attach_record``): the
        # worker that saved the change may not have lived to.
        attach = [m for m in models if m.id in unattached or m.id in moved]
        failed = await _connect_sources(state, models, attach, made_at=rt.sources_at)
        _reached(state, rt, models)
        _refuse_unattached(rt, {sid: why for sid, why in failed.items() if sid in moved})
        log.info("source state rebuilt: added=%s changed=%s", added, changed)
    if removed:
        log.info("source state dropped: %s", removed)
    rt.source_rows = seen


async def _release_on_engine(state: Any, source_id: str, catalog: str) -> None:
    """Remove this worker's engine attach of a source whose connection changed. One that cannot be
    removed now (a statement still reads through it) is refused by name until it is: its next read
    removes it (``NativeEngineBackend._let_go``). Off the event loop: it waits for those reads."""
    try:
        await asyncio.to_thread(state.federation_engine.release_source, source_id, catalog)
    except Exception:  # allow-ble: the engine driver's; the source stays refused, as said above
        log.exception("the engine's attach of source %s was not removed", source_id)


def other_databases(rt: "OrgRuntime", rows: dict[str, tuple]) -> set[str]:
    """The sources of ``rows`` (``connections_of``) that name another database than ``rt``'s. An
    unbound one names none (REQ-1942): no read of it reaches an engine."""
    from provisa.core.env_classes import UNBOUND

    held = rt.source_rows or {}
    return {
        sid
        for sid, row in rows.items()
        if sid in held
        and row[_BINDING] != json.dumps(UNBOUND)
        and any(row[i] != held[sid][i] for i in _DATABASE)
    }


def other_api_places(prod: Mapping[str, Any], env: Mapping[str, Any]) -> set[str]:
    """REQ-1895: the sources registered as APIs in both ``prod`` and ``env`` (``ApiSource`` by id,
    as ``load_api_sources`` reads them) that call another place: another type, base URL or
    credential."""
    return {
        sid
        for sid, api in env.items()
        if sid in prod
        and (api.type, api.base_url, api.auth)
        != (prod[sid].type, prod[sid].base_url, prod[sid].auth)
    }


def _apart_from_prod(rt: "OrgRuntime") -> set[str]:
    """The sources ``rt``, a cloned environment's runtime, reads under prod's catalog name whose
    database is no longer prod's: one of the two was moved since the environment was cloned. The
    engine refuses them by name (``attach_connection.AttachedElsewhere``) until the environment's
    model is built with catalog names of its own (``_install_cloned_env_schema``)."""
    from provisa.api.app import state
    from provisa.api.org_runtime import runtime_key
    from provisa.compiler.naming import org_prefixed_catalog, source_to_catalog

    if rt.env == PROD or rt.source_rows is None:
        return set()
    prod = state.org_registry.get(runtime_key(rt.org_id, PROD))
    if prod is None:
        return set()
    return {
        sid
        for sid in other_databases(prod, rt.source_rows)
        if rt.source_catalogs.get(sid) == prod.source_catalogs.get(sid)
        # Not a catalog every environment reads its sources under (a warehouse engine's one
        # database): built again, the environment would have the same name.
        and prod.source_catalogs.get(sid)
        == org_prefixed_catalog(rt.org_id, source_to_catalog(sid), default_org=state.org_id)
    }


async def _renew_clone(rt: "OrgRuntime") -> object:
    """Drop ``rt``: its next request builds the environment's runtime anew."""
    from provisa.api.app import state
    from provisa.api.org_runtime import runtime_key

    if _held(rt):
        state.org_registry.invalidate(runtime_key(rt.org_id, rt.env))
    return NOT_RELOADED


async def _connect_sources(
    state: Any, models: list[Any], attach: list[Any], *, made_at: int
) -> dict[str, str]:
    """Give each of ``models``, read after the ``model`` stamp ``made_at``, its pool, and attach those of ``attach`` on this worker's engine.
    Why the engine did not attach each it did not, by id."""
    from provisa.api.app_loaders import _build_source_pools_and_enums

    shim = SimpleNamespace(
        sources=[],
        # A first-run install has no config file, so no domain declares a write target yet.
        domains=state.config.domains if state.config is not None else [],
    )
    await _build_source_pools_and_enums(
        cast("ProvisaConfig", shim), extra_sources=models, made_at=made_at
    )
    if not attach:
        return {}
    from provisa.core.config_loader import attach_failures, resolved_source
    from provisa.core.secrets_store import bound_to_request_org

    # The one call create_source and the boot make, here for the worker that did not.
    async with bound_to_request_org():
        failed = attach_failures(
            state.federation_engine,
            [resolved_source(m) for m in attach],
            state.source_catalogs,
            made_at=made_at,
        )
    for model in attach:
        record_unattached(state, model.id, failed.get(model.id))
    if failed:
        log.error("sources not attached on this worker's engine: %s", sorted(failed))
    return failed


def record_unattached(state: Any, source_id: str, why: str | None) -> None:
    """Record why the engine of ``state`` could not attach ``source_id`` (REQ-1914), shown on the
    source (``SourceType.engine_unattached``); None: it was attached."""
    failures = state._active_runtime().attach_failures
    if why is None:
        failures.pop(source_id, None)
    else:
        failures[source_id] = why


def _refuse_unattached(rt: "OrgRuntime", failed: dict[str, str]) -> None:
    """REQ-1914: a moved source the engine could not attach from its new connection is refused by
    name until it is (:func:`reconnect_moved`): the catalog the engine holds is of the one
    before."""
    if not failed:
        return
    _put_unreached(rt, rt.unreached_sources | frozenset(failed))
    rt.unreached_retry_at = time.monotonic() + _RECONNECT_AFTER_S
    log.warning("sources refused until the engine attaches them: %s", sorted(failed))


def _put_unreached(rt: "OrgRuntime", sources: frozenset[str]) -> None:
    if sources != rt.unreached_sources:
        rt.unreached_sources = sources


def _reached(state: Any, rt: "OrgRuntime", models: list[Any]) -> None:
    """Refuse no more those of ``models``, just connected, that have their pool or take none."""
    if not rt.unreached_sources:
        return
    from provisa.api.app_loaders import takes_pool

    here = {m.id for m in models if state.source_pools.has(m.id) or not takes_pool(m)}
    _put_unreached(rt, rt.unreached_sources - here)
    if rt.unreached_sources:
        rt.unreached_retry_at = time.monotonic() + _RECONNECT_AFTER_S
        log.warning("sources refused until they connect: %s", sorted(rt.unreached_sources))


async def reconnect_moved(rt: "OrgRuntime") -> None:
    """Try again to connect each source of ``rt`` refused for having no pool on its changed
    connection. Called with ``rt``'s org and environment bound. Under the rebuild lock: a build
    replaces the same pools, from rows it has just read."""
    from provisa.api.app import _rebuild_lock, state
    from provisa.core.repositories.source import source_from_row

    async with _rebuild_lock():
        if not _held(rt):
            return  # replaced while this waited: the runtime in its place made its own pools
        for sid in sorted(rt.unreached_sources):
            try:
                async with asyncio.timeout(_RECONNECT_WITHIN_S):
                    # The stamp first: the rows are none older (publish_source_rows).
                    made_at, model = rt.runtime_sources_at, source_from_row(rt.runtime_sources[sid])
                    await state.source_pools.remove(sid)
                    # REQ-1914: and its catalog, which another worker may have made meanwhile.
                    failed = await _connect_sources(state, [model], [model], made_at=made_at)
            except Exception:  # allow-ble: it stays refused by name, and is tried again
                log.exception("source %s could not be connected", sid)
                rt.unreached_retry_at = time.monotonic() + _RECONNECT_AFTER_S
            else:
                if failed:
                    rt.unreached_retry_at = time.monotonic() + _RECONNECT_AFTER_S
                else:
                    _reached(state, rt, [model])


async def _start_reconnect(rt: "OrgRuntime") -> object:
    """Start :func:`reconnect_moved` detached: a server that does not answer holds no reload."""
    from provisa.core.connection_loop import spawn_background

    rt.unreached_retry_at = time.monotonic() + _RECONNECT_AFTER_S
    spawn_background(_bound(rt, lambda: reconnect_moved(rt)), name="reconnect-moved-sources")
    return None


class KeptSourceNotConnected(RuntimeError):
    """A kept source a build has to read could not be connected."""

    code = "replication.kept_source_not_connected"

    def __init__(self, source_id: str) -> None:
        self.params = {"source": source_id}
        super().__init__(
            f"source {source_id!r} could not be connected to land a replica of its table; the "
            "server's log has the connection's error"
        )


async def connect_kept_source(state: Any, source_id: str) -> None:
    """Connect ``source_id`` for a build that reads it, when the bound runtime was built without
    it: a source every table of which never expires and has landed gets no pool and no engine
    catalog (REQ-2031), and is contacted again only to land a replica that needs landing -- the
    first one another region reads of its table (REQ-1921), asked for after the table's own.
    Raises :class:`KeptSourceNotConnected` when it cannot; the next build tries again."""
    from provisa.api.app_loaders import takes_pool
    from provisa.api.org_runtime import raise_stored_versions
    from provisa.core import config_stamp
    from provisa.core.repositories.source import source_from_row

    rt = state._active_runtime()
    if source_id not in rt.kept_unconnected:
        return
    async with rt.kept_connect_lock:
        if source_id not in rt.kept_unconnected:
            return  # another build connected it while this one waited
        async with state.model_db.acquire() as conn:
            made_at = (await config_stamp.read_on(conn))[config_stamp.MODEL]
            source = source_from_row((await registered_source_rows(conn))[source_id])
            # REQ-1914: its row may be newer than the models here, whose reads are refused it
            # before it is connected.
            await raise_stored_versions(state, conn)
        unattached = await _connect_sources(state, [source], [source], made_at=made_at)
        if unattached or (takes_pool(source) and not state.source_pools.has(source_id)):
            raise KeptSourceNotConnected(source_id)
        rt.kept_unconnected.discard(source_id)
        log.info("kept source %s connected for a replica that needs landing", source_id)


def model_changing() -> bool:
    """Whether this process is saving a change of a model or building one now: a save that has
    written a model plane and not finished its commit (``model_change.saving``), or a runtime's
    rebuild lock held (``app._rebuild_lock``), a save's own build or a reload's. What no request
    waits for yields to it (``http_graphql._Serving._write_held``): a save is answered once its
    build and its commit end, and both need the interpreter back after each read of the control
    plane (REQ-1914, REQ-2404)."""
    from provisa.api.app import _rebuild_locks, _rebuild_locks_guard

    if model_change.saving():
        return True
    with _rebuild_locks_guard:
        locks = list(_rebuild_locks.values())
    return any(lock.locked() for lock in locks)


def _held(rt: "OrgRuntime") -> bool:
    """Whether ``rt`` is still the runtime its org and environment are served by."""
    from provisa.api.app import state
    from provisa.api.org_runtime import runtime_key

    return state.org_registry.get(runtime_key(rt.org_id, rt.env)) is rt


async def _bound(rt: "OrgRuntime", work: Any) -> None:
    """Run ``work()`` with ``rt``'s org and environment bound, as a request to it would be."""
    org_token = set_current_org(rt.org_id)
    env_token = set_current_env(None if rt.env == PROD else rt.env)
    try:
        await work()
    finally:
        reset_current_env(env_token)
        reset_current_org(org_token)


async def reload_model(rt: "OrgRuntime") -> object:
    """Rebuild ``rt``'s compiled model from the control plane. The build records the ``model``
    stamp it read before reading the model, and bumps the process's schema generation, which is
    what every kept plan, compiled query and routing decision is keyed on.

    A change the build does not read builds nothing: the runtime takes the new ``model`` stamp and
    its schema generation stays, as what a kept plan was made from has not changed. What follows
    the stamp (the response cache, the hot tables, the audit record) moves with it."""
    from provisa.api.app import _rebuild_schemas

    if not _held(rt):
        return NOT_RELOADED  # dropped since the watcher listed it: there is no copy left to reload

    async def _rebuild() -> None:
        # The worker that made the change announced it (REQ-1072); a reload is not another change.
        # Built at the stored stamp by the time its turn comes (this worker's own change), it is
        # not built again.
        if await _rebuild_schemas(announce=False, if_stale=True, cause=rebuild_trace.WATCHER):
            return  # only the stamp moved: the model these steps follow has not changed
        # REQ-1922: this region's state rows whose model owner the change removed.
        await prune_region_state(rt)
        # REQ-1003: the org's triggers are its model, so a trigger made or changed on another
        # worker reaches this worker's scheduler here -- the holder's among them.
        await reschedule_triggers(rt)
        # REQ-2087: a model change may name a secret the redaction rule does not match yet.
        from provisa.api.redaction_load import refresh_org

        await refresh_org(rt.org_id)

    try:
        await _bound(rt, _rebuild)
    except RuntimeNotBuilt as gone:
        # The runtime was held when the rebuild began and was dropped while it read (a change of
        # the environment's data replaces the runtime): the rebuild's next read of the bound
        # runtime finds none. The build that replaces it loads the model itself, so this pass is
        # left to it like every other pass detached from a build. Still held, the refusal is a
        # defect and is raised.
        if _held(rt):
            raise
        left_to_the_next_runtime(gone, "config reload")
        return NOT_RELOADED
    return None


async def reschedule_triggers(rt: "OrgRuntime") -> None:
    """Schedule ``rt``'s org's triggers, as its model now holds them, on this worker's scheduler
    (REQ-1003). Every worker holds the jobs; only the scheduler's holder runs them (REQ-1900).
    Only prod's triggers are scheduled (``register_org_triggers``)."""
    from provisa.api.app import state
    from provisa.scheduler.jobs import register_org_triggers

    if state._scheduler is None:
        return  # this process runs no scheduler
    await register_org_triggers(state._scheduler, rt.org_id, rt.env)


async def reschedule_text_scan(org_id: str, env: str) -> None:
    """Schedule the scan of text for entities at the interval the org's setting now holds, on this
    worker's scheduler (REQ-2282): the worker that saved it, and each that reads it again."""
    from provisa.api.app import state
    from provisa.scheduler import text_scan

    if state._scheduler is None:
        return  # this process runs no scheduler
    await text_scan.register(state._scheduler, org_id, env)


async def reschedule_syncing(org_id: str, env: str) -> None:
    """Arm the org's Syncing jobs as its entries now stand, on this worker's scheduler (REQ-1072,
    REQ-2247): the drain of its changes and each entry's export and import schedule. By the worker
    that saved the entries, each that reads them again, and each that builds the org. Every worker
    holds the jobs; only the scheduler's holder runs them (REQ-1900). Prod's entries alone are
    scheduled, and a demo template runs no scheduled job (``register_org_triggers``)."""
    from provisa.api.admin.syncing_import import register_import_jobs
    from provisa.api.app import state
    from provisa.api.metadata_export.publishing import register_org_jobs
    from provisa.core.environments import PROD
    from provisa.core.org_ids import is_template_org, runs_jobs_of

    scheduler = getattr(state, "_scheduler", None)
    if scheduler is None:
        return  # this process runs no scheduler
    if env != PROD or not runs_jobs_of(org_id) or is_template_org(org_id):
        return
    await register_org_jobs(scheduler, org_id)
    await register_import_jobs(scheduler, org_id)


async def prune_region_state(rt: "OrgRuntime") -> None:
    """Remove this region's state rows whose model owner no longer exists (REQ-1922;
    ``integrity.prune_state_parts``)."""
    from provisa.core.repositories.integrity import prune_state_parts

    assert rt.model_db is not None and rt.tenant_db is not None  # bound with the runtime
    removed = await prune_state_parts(rt.model_db, rt.tenant_db)
    if removed:
        log.info("org %s: removed state rows whose model owner is gone: %s", rt.org_id, removed)


async def publish_replica_routes(rt: "OrgRuntime") -> None:
    """Read which tables ``rt``'s engine serves from a replica into the model the calling schema
    build makes (REQ-1912, REQ-826), in force when that model is. Called with ``rt``'s org and
    environment bound.

    The stamp is read BEFORE the registry, so a promotion that lands during the read is picked up
    by the next check. The routes are replaced, and the generation the routing cache is keyed on
    advances, only when what they say changed: a stamp can move for a table this engine does not
    serve, or for a state this process already holds."""
    _put_routes(rt, *await _read_routes(rt))


async def _read_routes(rt: "OrgRuntime") -> "tuple[int, ReplicaRoutes]":
    from provisa.api.app import state
    from provisa.federation.replica_routing import replica_routes

    assert rt.tenant_db is not None, "an org's replica state lives in its tenant plane"
    stamp = (await config_stamp.read(rt.tenant_db))[config_stamp.REPLICA]
    return stamp, await replica_routes(state)


def _put_routes(rt: "OrgRuntime", stamp: int, routes: "ReplicaRoutes") -> None:
    if routes != rt.replica_routes:
        rt.replica_routes = dataclasses.replace(routes, generation=rt.replica_routes.generation + 1)
    rt.replica_stamp = stamp


async def _republish_replica_routes(rt: "OrgRuntime") -> None:
    """Publish ``rt``'s replica routes beside the model in force: what was promoted or demoted
    since, and what the stored model takes off its source (``OrgRuntime.take_routes``)."""
    assert rt.model_db is not None, "an org's tables are its model"
    # Around the rows: they hold every change up to the first stamp, and none past the second.
    since = (await config_stamp.read(rt.model_db))[config_stamp.BUILD]
    stamp, routes = await _read_routes(rt)
    read_at = (await config_stamp.read(rt.model_db))[config_stamp.BUILD]
    rt.take_routes(stamp, routes, read_at, since=since)


async def _take_off_source(rt: "OrgRuntime") -> None:
    """Put in force, in the model requests are governed by now, what the stored model takes off
    its source: a table given a synthetic copy is read from it, one with none is refused
    (REQ-1939, REQ-1942). Synthetic rows under the masks of the model before show nothing real.
    The way back, from a copy to the source, waits for the model being built and its masks."""
    from provisa.api.app import state
    from provisa.federation.replica_routing import taken_off_source

    served = rt.served_model
    if not served.tables:
        return  # this runtime's first build: nothing is read yet
    assert rt.model_db is not None, "a runtime with tables was built from its model"
    async with rt.model_db.acquire() as conn:
        lost = await taken_off_source(state, conn, served.tables, served.replica_routes)
    rt.take_off_source(lost)


async def publish_routes_over_declared_rows(rt: "OrgRuntime") -> None:
    """Land the replicas ``rt``'s config directory declares the rows of, then publish ``rt``'s
    replica routes: the schema build's one step for both, in that order (REQ-2089, REQ-1912).

    A demo whose source has no tenant to read declares its replica rows (a demo template's in its
    demo's directory, the deployment org's beside its launch config). Landed first, they are in
    the routes published next, so a source of them alone is kept (REQ-2031) and never contacted,
    from the first read on. Published first, the routes would hold them only after a later
    rebuild, and a read before it would wait on the source's connector."""
    from provisa.api.app import state

    if rt.env == PROD:
        from provisa.api.demo_templates import declared_rows_directory
        from provisa.codesource.declared_code import adopt_declared_code
        from provisa.federation.declared_replica_rows import adopt_declared_rows

        rows_directory = declared_rows_directory(rt.org_id)
        # REQ-2101 (amended): the org files its directory ships, in its own folder before any of its
        # sources reads one -- a sandbox's from the demo version it was opened from.
        from provisa.core.declared_org_files import adopt_declared_org_files
        from provisa.core.demo_bundles import own_demo_directory

        files_directory = rows_directory or own_demo_directory(rt.org_id)
        if files_directory is not None:
            await asyncio.to_thread(adopt_declared_org_files, rt.org_id, files_directory)
        if rows_directory is not None:
            # REQ-2101: the code archives the directory declares are the org's uploads, kept
            # before any of its code sources is read.
            assert state.admin_db is not None, "the admin plane holds the org's uploads"
            await adopt_declared_code(state.admin_db, rt.org_id, rows_directory)
            await adopt_declared_rows(state, rows_directory)
    await publish_replica_routes(rt)


async def reload_replicas(rt: "OrgRuntime") -> object:
    """Republish ``rt``'s replica routes after the ``replica`` stamp moved: a busy table was
    promoted or demoted, or a promoted table's first replica completed (REQ-826). Neither is a
    change to the model: nothing is rebuilt, and every other cache stays as it is."""
    if not _held(rt):
        return NOT_RELOADED

    async def _publish() -> None:
        from provisa.api.app import state
        from provisa.core import process_mode
        from provisa.core.connection_loop import spawn_background
        from provisa.federation.replica_converge import converge_logged
        from provisa.federation.replica_state_view import view_for

        await _republish_replica_routes(rt)
        # This process's copies of replica records were taken before the change.
        view_for(state).forget(rt.org_id)
        # The replicator's set follows the promoted tables: a promoted table is built and kept,
        # a demoted one retired and, after its grace, dropped — as after a model build, and in
        # the same processes (those that do background work, REQ-1916).
        if process_mode.runs_background_work():
            spawn_background(converge_logged(state), name="replica-converge")

    await _bound(rt, _publish)
    return None


async def load_org_settings(rt: "OrgRuntime") -> None:
    """Read ``rt``'s org settings rows, recording the ``settings`` stamp they were read at."""
    from provisa.core.org_settings import read_org_overrides_stamped

    assert rt.model_db is not None, "an org's settings are its model"
    rt.settings_stamp, rt.settings_overrides = await read_org_overrides_stamped(rt.model_db)


async def reload_org_settings(rt: "OrgRuntime") -> None:
    """Read ``rt``'s org settings again. A changed domain mode (REQ-1266) is applied to the org's
    policy scope and the schemas are rebuilt under it, as the worker that saved it did."""
    from provisa.api.app import _rebuild_schemas
    from provisa.core.org_settings import own_domain_policy

    if not _held(rt):
        return
    before = rt.settings_overrides.get("naming")
    before_redaction = rt.settings_overrides.get("redaction")
    before_scan = rt.settings_overrides.get("text_scan")
    before_entries = rt.settings_overrides.get("catalogs")
    await load_org_settings(rt)
    if rt.settings_overrides.get("redaction") != before_redaction:
        # REQ-2087: the org's redaction rules, saved on another worker.
        from provisa.api.redaction_load import refresh_org

        await refresh_org(rt.org_id)
    if rt.settings_overrides.get("text_scan") != before_scan:
        await reschedule_text_scan(rt.org_id, rt.env)
    if rt.settings_overrides.get("catalogs") != before_entries:
        # REQ-2247: the org's Syncing entries, saved on another worker.
        await reschedule_syncing(rt.org_id, rt.env)
    if rt.settings_overrides.get("naming") == before:
        return

    async def _apply_domain_mode() -> None:
        domain_policy.configure(*own_domain_policy(rt.settings_overrides))
        await _rebuild_schemas(announce=False, cause=rebuild_trace.SETTINGS_WATCHER)

    await _bound(rt, _apply_domain_mode)


async def _reload_operator_settings() -> None:
    """The operator settings, read again and applied; and the deployment's redaction rules, which
    are a row of the same plane (REQ-2087). Last, sign-in when setup turned it on through another
    worker (REQ-120): on for the surfaces nobody has asked since."""
    from provisa.api.redaction_load import load_deployment_rules
    from provisa.core import settings_registry

    await settings_registry.reload_and_apply()
    await load_deployment_rules()
    await _take_up_sign_in()


async def _take_up_sign_in() -> None:
    from provisa.api.app import _load_and_build, state
    from provisa.auth import sign_in_turned_on

    sign_in_turned_on.take_up(state)
    if state.auth_config is None or state._default_runtime().model_stamp is not None:
        return
    # This worker started before there was a config file, so its boot built nothing: setup wrote
    # the file, and this is the boot's per-worker half (REQ-1900).
    token = set_current_org(state.org_id)
    try:
        await _load_and_build(apply=False)
    finally:
        reset_current_org(token)


async def _stored_stamp(rt: "OrgRuntime") -> int:
    assert rt.model_db is not None  # bound with the runtime
    return (await config_stamp.read(rt.model_db))[config_stamp.MODEL]


async def _load_again(rt: "OrgRuntime") -> None:
    await config_watch.check(
        [t for t in targets() if t.db is rt.model_db and t.kind == config_stamp.MODEL]
    )


def _holds_model(rt: "OrgRuntime", stored: int) -> bool:
    # False after a load: the watcher's log says why it was not reloaded.
    return rt.model_stamp is not None and rt.model_stamp >= stored


async def catch_up(rt: "OrgRuntime") -> bool:
    """Whether ``rt`` holds its plane's model as stored now, loading it again when another process
    changed it."""
    stored = await _stored_stamp(rt)
    if rt.model_stamp != stored:
        await _load_again(rt)
    return _holds_model(rt, stored)


async def catch_up_within(rt: "OrgRuntime", seconds: float) -> bool:
    """:func:`catch_up` for a caller that waits no longer than ``seconds``: the load is a
    background worker's, and goes on when the caller has left."""
    stored = await _stored_stamp(rt)
    if rt.model_stamp != stored:
        loading = spawn_background(_load_again(rt), name="model-catch-up")
        await asyncio.wait({asyncio.wrap_future(loading)}, timeout=seconds)
    return _holds_model(rt, stored)


def _deployment_part_targets(rt: "OrgRuntime") -> list[Target]:
    """What a sandbox child holds of the deployment's org ``rt`` (app.load_deployment_part) and its
    settings: read again when they change, and nothing of that org built (REQ-2006)."""
    from provisa.api.app import load_deployment_part

    assert rt.model_db is not None, "the boot binds that org's stores"
    return [
        Target(
            name=f"org {rt.org_id}: roles and configuration",
            db=rt.model_db,
            kind=config_stamp.MODEL,
            loaded=lambda: rt.model_stamp,
            reload=lambda: _bound(rt, lambda: load_deployment_part(rt)),
        ),
        Target(
            name=f"org {rt.org_id}: settings",
            db=rt.model_db,
            kind=config_stamp.SETTINGS,
            loaded=lambda: rt.settings_stamp,
            reload=lambda: load_org_settings(rt),
        ),
    ]


def targets() -> list[Target]:
    """Every copy this process holds of something a control plane stores, for its watcher."""
    from provisa.api.app import state
    from provisa.api.sandbox_tier import own_org

    out: list[Target] = []
    if state.admin_db is not None:
        out.append(
            Target(
                name="operator settings",
                db=state.admin_db,
                kind=config_stamp.SETTINGS,
                loaded=deployment_settings.loaded_stamp,
                reload=_reload_operator_settings,
            )
        )
    for key in state.org_registry.all_org_ids():
        rt = state.org_registry.get(key)
        if rt is None or rt.model_db is None or rt.tenant_db is None:
            continue  # dropped since listed, or registered and still being built
        if own_org() is not None and rt is state._default_runtime():
            out += _deployment_part_targets(rt)
            continue
        # REQ-1922: the model and settings stamps are the model store's (their triggers fire in
        # its transactions); the replica stamp is this region's state store's.
        out.append(
            Target(
                name=f"org {key}: model",
                db=rt.model_db,
                kind=config_stamp.MODEL,
                loaded=lambda rt=rt: rt.model_stamp,
                watched=lambda rt=rt: _held(rt),
                reload=lambda rt=rt: reload_model(rt),
                saves=lambda rt=rt: model_change.saves_in_flight(
                    model_change.ModelPlane(rt.org_id, rt.env)
                ),
            )
        )
        out.append(
            Target(
                name=f"org {key}: settings",
                db=rt.model_db,
                kind=config_stamp.SETTINGS,
                loaded=lambda rt=rt: rt.settings_stamp,
                watched=lambda rt=rt: _held(rt),
                reload=lambda rt=rt: reload_org_settings(rt),
            )
        )
        out.append(
            Target(
                name=f"org {key}: replicas",
                db=rt.tenant_db,
                kind=config_stamp.REPLICA,
                loaded=lambda rt=rt: rt.replica_stamp,
                watched=lambda rt=rt: _held(rt),
                reload=lambda rt=rt: reload_replicas(rt),
            )
        )
        out.append(
            Target(
                name=f"org {key}: indexes",
                db=rt.tenant_db,
                kind=config_stamp.INDEXES,
                loaded=lambda rt=rt: rt.index_stamp,
                watched=lambda rt=rt: _held(rt),
                reload=lambda rt=rt: _bound(rt, lambda: source_indexes.read_copies(state)),
            )
        )
        if _apart_from_prod(rt):
            out.append(
                Target(
                    name=f"org {key}: sources no longer prod's",
                    db=rt.model_db,
                    kind=config_stamp.MODEL,
                    loaded=lambda: -1,  # no stamp of its own plane moves when prod's source does
                    watched=lambda rt=rt: _held(rt),
                    reload=lambda rt=rt: _renew_clone(rt),
                    saves=lambda rt=rt: model_change.saves_in_flight(
                        model_change.ModelPlane(rt.org_id, rt.env)
                    ),
                )
            )
        if rt.unreached_sources and time.monotonic() >= rt.unreached_retry_at:
            out.append(
                Target(
                    name=f"org {key}: sources with no connection yet",
                    db=rt.model_db,
                    kind=config_stamp.MODEL,
                    loaded=lambda: -1,  # no stamp says a server answers again: tried when due
                    watched=lambda rt=rt: _held(rt),
                    reload=lambda rt=rt: _start_reconnect(rt),
                )
            )
    return out


def health(
    rt: Any, model: Mapping[str, int], state_store: Mapping[str, int], platform: Mapping[str, int]
) -> dict[str, dict[str, int | None]]:
    """For the worker answering and its org's runtime ``rt``: the stamp each of its copies was
    loaded at, and the stamp the control plane stores now, of those read from the org's model and
    state stores and the platform plane. They differ only while a change is on its way to this
    worker."""
    return {
        "model": {"loaded": rt.model_stamp, "stored": model[config_stamp.MODEL]},
        "org_settings": {"loaded": rt.settings_stamp, "stored": model[config_stamp.SETTINGS]},
        "replicas": {"loaded": rt.replica_stamp, "stored": state_store[config_stamp.REPLICA]},
        "settings": {
            "loaded": deployment_settings.current_stamp(),
            "stored": platform[config_stamp.SETTINGS],
        },
    }
