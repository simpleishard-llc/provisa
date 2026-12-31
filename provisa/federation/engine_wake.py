# Copyright (c) 2026 Kenneth Stott
# Canary: 8f41c60d-27ab-4e93-9f15-5c8ad3b41e07
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1448: idle-to-zero for the engine shards, and the wake a query pays for.

A shard's Deployment sits at zero replicas while nobody is querying it, and Autopilot bills pod
requests, so a shard with no pod costs nothing (REQ-1464). That resting state is what keeps the
zero-customer floor where it is; it also means the coordinator a query needs may not exist when the
query arrives, and this module is the seam that reconciles the two.

Three things follow from a shard that can be absent, and all three are handled here rather than at
any call site:

* **The wake happens BEFORE the terminal is dispatched, not as a retry.** The Trino read's retry
  budget is 30s (``PROVISA_RETRY_BUDGET_SECS``) and a cold shard is ~2-4min of node provision plus
  Trino start. A wake left to the retry loop therefore cannot succeed — the budget expires while
  Autopilot is still bringing a node up for the pod. :func:`ensure_engine_awake` runs at the top of ``_execute_plan``, so
  the query waits on the wake and then dispatches once, with its full retry budget intact for the
  failures retries are actually for.
* **A resumed shard has NO catalogs.** It runs ``catalog.management=dynamic`` over an ``emptyDir``,
  so the ``CREATE CATALOG`` statements an org's runtime issued are gone with the old pod. A shard's
  generation counts the distinct coordinator pods observed serving it, so any replacement bumps it;
  an org runtime stamped with an older generation is rebuilt before its query runs, which is what
  reissues them.
* **The reaper and the wake race by construction.** A stop is a drain plus the scale-down that
  follows it, minutes long, and a query can arrive in the middle of it. The wake CANCELS an in-flight stop rather than
  waiting it out, and then treats the shard as cold — the pod may already be gone.

The wake and the reaper no-op unless the deployment can actually provision
(``provisioning_available``), which is true only on the hosted control plane. A desktop or
self-hosted install runs an engine that is simply always on, and must not pay a status check per
query to discover that. Its coordinator can still restart under a running app, though, and every
engine keeps its catalogs in memory (``catalog.store=memory``), so a restarted one has none: there a
runtime's generation is the coordinator START it issued its catalogs to (Trino's ``coordinatorId``,
asked at most every few seconds), and the query path reissues them the same way when it changes
(:func:`reissue_after_coordinator_restart`).
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import contextlib
import contextvars
import logging
import os
import threading
import time
from collections.abc import Awaitable, Callable
from typing import Any, TypeVar

from provisa.core.connection_loop import CrossLoopLock
from provisa.core.read_refusal import ReadRefused
from provisa.federation import k8s_provisioner as k8s

log = logging.getLogger(__name__)

_T = TypeVar("_T")

# Per shard: the lock that makes a wake happen once for N concurrent queries, when the shard was
# last SEEN ready, when it last served traffic, and the in-flight stop task the reaper started.
# The generation is NOT here: it belongs to the cluster, not to this process. See `generation`.
# REQ-1882 (amended 2026-09-29): a wake is awaited from pgwire/Bolt/Flight connection-thread loops
# as well as the process loop, so the per-shard lock works across loops and threads.
_locks: dict[str, CrossLoopLock] = {}
_ready_seen: dict[str, float] = {}
_last_activity: dict[str, float] = {}
_stop_tasks: dict[str, asyncio.Task] = {}
# Per org (None = the deployment's own org): the in-flight sign-in prewarm, so a second sign-in
# does not start one alongside it. REQ-1471.
_prewarm_tasks: dict[str | None, concurrent.futures.Future[None]] = {}


def _int_env(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return int(raw)


async def _cancel_and_settle(task: asyncio.Task) -> None:
    """Cancel ``task`` and wait for it to finish, from whichever loop is calling.

    Stop tasks live on the process loop (the reaper's); a wake runs on its request's own loop and
    thread (REQ-1882). A task can only be awaited on its own loop, so a wake hands the cancel-and-
    collect to the task's loop and waits for that on its own."""

    async def _settle() -> None:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

    task_loop = task.get_loop()
    if task_loop is asyncio.get_running_loop():
        await _settle()
        return
    # Cross-loop by necessity: the stop task belongs to the process loop (the reaper's) and a task
    # can only be cancelled and awaited on its own loop. None of this request's work runs there.
    await asyncio.wrap_future(asyncio.run_coroutine_threadsafe(_settle(), task_loop))


def _lock_for(shard: str) -> CrossLoopLock:
    return _locks.setdefault(shard, CrossLoopLock())


def boot_shard() -> str:
    """The shard this control plane's own terminal is bound to.

    ``TRINO_HOST`` names WHERE that shard answers; this names WHICH shard it is, which is what the
    provisioner needs to bring it back. Both are written by the same terraform apply
    (``terraform/gcp-saas/main.tf``), so a deployment that can provision but cannot say which shard
    it is querying is a misconfiguration, not a default to be guessed.
    """
    shard = os.environ.get("PROVISA_ENGINE_SHARD")
    if not shard:
        raise k8s.K8sProvisioningError(
            "this deployment provisions engines on Kubernetes but PROVISA_ENGINE_SHARD is unset, "
            "so the shard behind TRINO_HOST cannot be woken"
        )
    return shard


def generation(shard: str) -> int:
    """How many distinct coordinator pods have served ``shard`` since this process started.

    An org runtime carries the generation its ``CREATE CATALOG`` statements were issued under. A
    mismatch means the coordinator that held those catalogs is gone.

    This counts pods the cluster reported, not cold starts this process drove. The API and the UI
    proxy are separate processes sharing one shard, so a restart driven by either — or an eviction
    driven by neither — must be visible to both. A per-process counter is not: the container that
    did not drive the restart sees its generation still match, skips
    :func:`restore_shared_terminal`, and its terminal keeps dialing the retired pod's IP until the
    process is restarted (REQ-1448).
    """
    return k8s.coordinator_epoch(shard)


# Outside provisioning: each distinct coordinator start this process has seen, numbered in the order
# it was first seen. ``""`` is a native engine's single start.
_start_generations: dict[str, int] = {"": 0}
# The one lock under which a restarted coordinator's catalogs are reissued, so N concurrent queries
# that see the restart reissue them once.
_RESTART_LOCK = "coordinator-restart"
# The one under which a shard's shared terminal is restored (restore_replaced_terminal).
_TERMINAL_LOCK = "shared-terminal"


async def coordinator_generation(state: Any, *, fresh: bool = False) -> int:  # REQ-2073
    """Outside provisioning: the generation of the coordinator the CURRENT context's terminal
    answers on -- the same number for as long as the same start of it answers.

    Sampled before a runtime issues its catalogs, and compared on the query path: a different
    number means the coordinator restarted and the catalogs are gone (``catalog.store=memory``)."""
    engine = state.federation_engine
    identity = await asyncio.to_thread(engine.coordinator_start, fresh=fresh)
    return _start_generations.setdefault(identity, len(_start_generations))


def note_activity(shard: str) -> None:
    """Record that the shard just served traffic, which is what the reaper measures idleness from."""
    _last_activity[shard] = time.monotonic()


async def ensure_shard_awake(shard: str, *, lane: str = "shared", size: Any = None) -> bool:
    """Bring ``shard`` up if it is not already serving. Returns whether it was a COLD start.

    Cheap on the warm path: within the recheck window a query costs nothing at all, and outside it a
    single Deployment GET. The window exists because the alternative — a status call per query — puts
    a GKE API round trip on every statement the platform runs.

    ``lane``/``size`` travel with EVERY wake, not only with the first provision (REQ-1510). An
    isolated shard resumed at the shared shape would return the org's engine on hardware smaller
    than the one it is invoiced for, and the queue policy the shared lane needs would cap a
    dedicated engine the org has already paid for in full.
    """
    note_activity(shard)

    stop_task = _stop_tasks.get(shard)
    recheck = _int_env("PROVISA_ENGINE_READY_RECHECK_SECONDS", 60)
    seen = _ready_seen.get(shard)
    if stop_task is None and seen is not None and time.monotonic() - seen < recheck:
        return False

    async with _lock_for(shard):
        # Re-read under the lock: while this query waited, another may have done the whole wake.
        seen = _ready_seen.get(shard)
        if _stop_tasks.get(shard) is None and seen is not None:
            if time.monotonic() - seen < recheck:
                return False

        cold = False
        stop_task = _stop_tasks.pop(shard, None)
        if stop_task is not None and not stop_task.done():
            # Cancelling mid-drain is the point: the reaper's drain wait is minutes long, and a
            # query must not sit behind a shutdown it can simply abandon. The pod is already at zero
            # replicas by then, so what comes back is a new coordinator either way.
            log.info("cancelling in-flight stop of engine shard %s: a query arrived", shard)
            # The task only ever ends cancelled here; waiting for it is how the cancellation is
            # collected before the pool is resized back up underneath it.
            await _cancel_and_settle(stop_task)
            cold = True

        if not cold:
            status = await k8s.shard_status(shard)
            if status["state"] == "ready":
                _ready_seen[shard] = time.monotonic()
                return False
            cold = True

        log.info("waking %s engine shard %s", lane, shard)
        if lane == "isolated":
            await k8s.ensure_isolated_shard(shard, size)
        else:
            await k8s.ensure_shared_shard(shard)
        _ready_seen[shard] = time.monotonic()
        note_activity(shard)
        return True


class EngineNotServing(ReadRefused):  # REQ-1448, REQ-1619
    """A query needs an engine that is still starting, or that the cluster has no machine for."""

    code = "query.engine_starting"

    def __init__(self, engine: str) -> None:
        super().__init__(
            f"The query engine {engine} is still starting and this query needs it. "
            "Try again shortly."
        )
        self.params = {"engine": engine}


async def shard_serves(shard: str) -> bool:  # REQ-1619
    """Whether ``shard`` is serving now, WITHOUT starting it or waiting for it.

    What an org's runtime build asks (``app._build_org_runtime``): a shard that is not serving is
    minutes away, or never comes (no capacity), and a sign-in, an administration page or the start
    itself does not wait for it. The boot's own wake answers "no" for as long as it and the restore
    of the shared terminal behind it are under way. Answers from the recheck window as
    :func:`ensure_shard_awake` does."""
    if _stop_tasks.get(shard) is not None:
        return False
    seen = _ready_seen.get(shard)
    if _boot_converge is not None and shard == boot_shard():
        if not _boot_converge.done():
            return False
        if _boot_restore is not None and not _boot_restore.done():
            return False
        if _boot_restore is None and seen is None:
            # The boot's wake failed and the boot is still running: it stays deferred throughout.
            return False
    recheck = _int_env("PROVISA_ENGINE_READY_RECHECK_SECONDS", 60)
    if seen is None or time.monotonic() - seen >= recheck:
        if (await k8s.shard_status(shard))["state"] != "ready":
            return False
        _ready_seen[shard] = time.monotonic()
    note_activity(shard)
    return True


# REQ-1619: the steps of the start that need the engine, kept while the boot's wake is under way and
# run once the shared terminal is restored (restore_shared_terminal). Each carries the context it
# was kept in (its org binding), as detached work does.
_deferred_steps: list[tuple[str, contextvars.Context, Callable[[], Awaitable[None]]]] = []
_deferred_guard = threading.Lock()
_terminal_restored = False


def defer_to_engine(name: str, step: Callable[[], Awaitable[None]]) -> bool:  # REQ-1619
    """Keep ``step`` until this process's shared terminal is first restored, and run it then, on a
    background worker. False, and nothing kept, when the engine is not being waited for: it is
    always on, or its terminal is up; the caller then runs the step itself.

    A step is never dropped: a wake that fails leaves it kept, and whichever wake brings the engine
    up (the first query's, a sign-in's) runs it."""
    if not k8s.provisioning_available():
        return False
    with _deferred_guard:
        if _terminal_restored:
            return False
        _deferred_steps.append((name, contextvars.copy_context(), step))
    log.warning("%s waits for the engine: it runs once the engine serves", name)
    return True


def _run_deferred_steps() -> None:
    global _terminal_restored
    with _deferred_guard:
        _terminal_restored = True
        steps = list(_deferred_steps)
        _deferred_steps.clear()
    if not steps:
        return
    from provisa.core.connection_loop import spawn_background

    async def _run(step: Callable[[], Awaitable[None]]) -> None:
        await step()

    for name, context, step in steps:
        log.warning("%s: the engine serves, running it now", name)
        context.run(lambda step=step, name=name: spawn_background(_run(step), name=name))


def finish_deferred_build(  # REQ-1619
    state: Any, org_id: str, env: str, *, then: Callable[[], Awaitable[None]] | None = None
) -> None:
    """An org environment's runtime was built while its engine was not serving, so none of its
    catalogs are issued: wake the engine behind it and reissue them, exactly as a query would.
    ``then``: what the build left to do once the engine serves."""
    from provisa.api.org_runtime import runtime_key

    key = runtime_key(org_id, env)

    async def _run() -> None:
        from provisa.core.request_context import (
            reset_current_env,
            reset_current_org,
            set_current_env,
            set_current_org,
        )
        from provisa.otel_compat import detached_trace_context

        token, env_token = set_current_org(org_id), set_current_env(env)
        try:
            if state.org_registry.get(key) is None:
                # Dropped meanwhile: the runtime built in its place finishes itself.
                return
            with detached_trace_context():
                await ensure_engine_awake(state)
                if then is not None:
                    await then()
        finally:
            reset_current_env(env_token)
            reset_current_org(token)

    name = f"engine catalogs of {key}"
    # An isolated org's engine is a shard of its own, which the boot's wake does not bring up.
    if not state.org_registry.get(key).isolated_engine and defer_to_engine(name, _run):
        return
    from provisa.core.connection_loop import spawn_background

    spawn_background(_run(), name=name)


async def attach_if_serving(state: Any) -> bool:
    """The background path's engine check: is a live coordinator attached, WITHOUT starting one?

    Scheduled maintenance must never be what wakes a shard. OTEL compaction ticks every minute, so a
    wake here would hold a pod up permanently and idle-to-zero would save nothing (REQ-1448,
    REQ-1464). Nor may the job dial the shard blind: its handle is the shared terminal, still
    connected to the pod that went away, and that is what times out against a released address.

    So the two are split. Serving: bring the terminal onto the live coordinator exactly as the query
    path does. Not serving: report it, and the caller leaves the work for a tick when the shard is
    already up for someone else. Deliberately no :func:`note_activity` — a maintenance tick is not
    traffic and must not extend the idle window the reaper measures.
    """
    if not k8s.provisioning_available():
        return True

    shard = boot_shard()
    status = await k8s.shard_status(shard)
    if status["state"] != "ready":
        return False

    default = state.org_registry.get(state.org_id)
    if default is None:
        raise RuntimeError(
            "the default org has no built runtime, so the engine a background job dispatches to "
            "cannot be resolved"
        )
    await restore_replaced_terminal(state)
    return True


async def engine_state(state: Any, org_id: str) -> str:
    """What the engine behind ``org_id`` is doing right now, WITHOUT starting it (REQ-1516).

    One of ``always-on``, ``ready``, ``starting``, ``stopped``. A cold start is ~2-4min of Autopilot
    node provision plus Trino start, and until this existed the only evidence the UI had was a
    request that had not come back — indistinguishable from a hung server, so it rendered a bare
    spinner for minutes. This is what lets it say which one is happening.

    ``always-on`` is the desktop and self-hosted answer: the engine is a process that is simply
    there, and reporting a shard state for it would invite the UI to wait for a wake that has no
    meaning. It is also what an org running its own coordinator gets (REQ-1412) — not this control
    plane's shard to report on.

    Never wakes, and never stamps activity. A browser polls this while it waits, and a poll that
    woke the shard would let an idle tab hold a pod up indefinitely; one that counted as traffic
    would do the same through the reaper (REQ-1448, REQ-1464).
    """
    if not k8s.provisioning_available():
        return "always-on"

    if org_id == state.org_id:
        shard = boot_shard()
    else:
        runtime = state.org_registry.get(org_id)
        if runtime is None:
            raise RuntimeError(
                f"org {org_id!r} is bound for this request but has no built runtime, so the engine "
                "it queries cannot be reported"
            )
        if runtime.engine_endpoint is not None or runtime.engine_url is not None:
            return "always-on"
        # REQ-1510: a Pro org on the dedicated lane has a coordinator of its own, and it idles to
        # zero exactly as the shared one does. Reporting the shared shard's state to it would tell
        # a paying org its engine is ready while its own is still provisioning a node.
        # REQ-1459: after a failover its Pro HA standby shard is the one answering it.
        shard = k8s.serving_isolated_shard(org_id) if runtime.isolated_engine else runtime.shard
        if not shard:
            raise RuntimeError(
                f"org {org_id!r} has no shard recorded on its runtime, so the engine it queries "
                "cannot be reported"
            )

    # An in-flight stop is a drain plus the scale-down after it, minutes long, and the Deployment
    # still reports ready throughout. Reporting "ready" there would clear the UI's waiting state
    # just before the query's own wake cancels the stop and pays for a cold start anyway.
    if _stop_tasks.get(shard) is not None:
        return "starting"

    return (await k8s.shard_status(shard))["state"]


async def converge_boot_shard() -> str:
    """Apply this control plane's shard manifests and wait for it to serve. Returns the shard.

    Boot APPLIES where the query path probes. The shard's manifests ship with the control plane —
    engine image, the Flight sidecar, Trino config — so a release that changes them has to roll the
    pod, and the warm path's "it is already ready, return" would leave the previous release's
    coordinator serving until something else happened to restart it. A boot whose manifests match
    what is running is a no-op apply plus the ready check the wake would have done anyway.
    """
    shard = boot_shard()
    log.info("converging engine shard %s on boot", shard)
    await converge_shard(shard)
    return shard


#: The boot's wake of its own shard (REQ-1619, amended 2026-11-28): started by the boot and never
#: awaited by it (start_boot_wake), then the shared terminal restored on it (finish_boot_wake).
_boot_converge: concurrent.futures.Future[None] | None = None
_boot_restore: concurrent.futures.Future[None] | None = None


def start_boot_wake() -> None:
    """Start converging this control plane's shard (:func:`converge_boot_shard`) in the background.

    Maintainer 2026-11-28: the boot does not wait for the engine ("wake trino async"). A cold
    shard is an Autopilot node plus Trino's start, 140 s of one measured boot, and the boot held
    every surface behind it -- sign-in, administration, and the demos, which never use this engine.
    The boot goes on with the engine deferred, as REQ-1619 defers it when a shard cannot be
    allocated, and :func:`finish_boot_wake` restores the shared terminal once this completes. A
    second build in the same boot (the identity provider's auto-configuration rebuilds) joins the
    converge still under way rather than starting another."""
    global _boot_converge, _terminal_restored
    if _boot_converge is not None and not _boot_converge.done():
        return
    with _deferred_guard:
        _terminal_restored = False
    from provisa.core.connection_loop import spawn_background

    _boot_converge = spawn_background(converge_boot_shard(), name="engine-boot-converge")


def finish_boot_wake(state: Any, *, record_endpoint: bool) -> None:
    """Once the boot's converge has completed, restore the shared terminal on the shard: the query
    path's own wake (:func:`ensure_engine_awake`) for the deployment's org, whose unstamped
    generation it reads as a restart. Called by the boot when its own phases are done, before it
    serves. ``record_endpoint``: the launch's once-per-launch worker also writes the coordinator's
    address into provisa-otel's row (startup_seed.record_engine_endpoint), which the seed could not.

    A query that needs the engine meanwhile waits on this same work (:func:`ensure_engine_awake`),
    so there is one wake, never two. A converge that failed (the cluster could not allocate the
    shard) is logged by the background runner with its traceback; the restore is then left to the
    first query, which wakes the shard itself (REQ-1619)."""
    global _boot_restore
    converge = _boot_converge
    if converge is None:
        return

    async def _run() -> None:
        from provisa.core.request_context import reset_current_org, set_current_org
        from provisa.otel_compat import detached_trace_context

        await asyncio.wrap_future(converge)
        shard = boot_shard()
        if _ready_seen.get(shard) is None:
            log.error(
                "the boot's wake of engine shard %s did not complete; the first query wakes it "
                "and restores the shared terminal (REQ-1619)",
                shard,
            )
            return
        token = set_current_org(state.org_id)
        try:
            with detached_trace_context():
                if record_endpoint:
                    from provisa.api.startup_seed import record_engine_endpoint

                    await record_engine_endpoint()
                await _ensure_engine_awake(state)
        finally:
            reset_current_org(token)

    from provisa.core.connection_loop import spawn_background

    _boot_restore = spawn_background(_run(), name="engine-boot-restore")


async def converge_shard(shard: str, *, lane: str = "shared", size: Any = None) -> None:
    """Apply ``shard``'s manifests and wait for it to serve, warm or cold.

    APPLY where :func:`ensure_shard_awake` probes. A shard that is already ready returns from the
    wake without touching the cluster, which is right for a query and wrong for a change of shape:
    a Pro org that moves between sizes needs the config revision and the rollout it causes, or its
    engine keeps serving on the hardware it no longer pays for (REQ-1510). The rollout the apply
    causes is what tells the query path that the coordinator holding the org's catalogs has been
    replaced: the new pod is a new generation, which the wake observes on its way back out.
    """
    async with _lock_for(shard):
        if lane == "isolated":
            await k8s.ensure_isolated_shard(shard, size)
        else:
            await k8s.ensure_shared_shard(shard)
        _ready_seen[shard] = time.monotonic()
        note_activity(shard)


async def restore_replaced_terminal(state: Any) -> None:
    """Restore the shared terminal when the coordinator it was built on is not the one serving the
    control plane's shard: once, for however many orgs' queries and builds find that at once (two
    restores side by side drop each other's system catalogs)."""
    from provisa.core.request_context import (
        PROD,
        reset_current_env,
        reset_current_org,
        set_current_env,
        set_current_org,
    )

    shard = boot_shard()
    async with _lock_for(_TERMINAL_LOCK):
        if state.org_registry.get(state.org_id).engine_generation == generation(shard):
            return
        # The terminal and the catalogs it holds are the deployment org's, whichever org's query
        # or build found the coordinator replaced.
        token, env_token = set_current_org(state.org_id), set_current_env(PROD)
        try:
            await restore_shared_terminal(state, shard, generation(shard))
        finally:
            reset_current_env(env_token)
            reset_current_org(token)


async def restore_shared_terminal(state: Any, shard: str, stamp: int) -> None:
    """Re-establish on ``shard``'s new coordinator everything the old one held for the shared lane.

    Boot builds the shared terminal in three steps and a cold start voids all three: the dbapi
    connection points at a pod IP that is now unrouted, the system catalogs (``provisa_admin``,
    ``otel``, ``results``) and Flight/object-store wiring live in the coordinator's dynamic catalog
    over an ``emptyDir``, and so do the default org's source catalogs. ``provision`` re-resolves the
    endpoint through :func:`k8s.shard_endpoint` — which is why the wake must precede this — and
    reconnects; the source catalogs are reissued for the sources the model store holds, exactly as
    boot issues them.

    Every org on the shared lane dispatches through THIS terminal (``AppState._engine_runtime``
    hands out the default org's engine to anyone without a dedicated one), so a tenant org's own
    runtime rebuild is not enough on its own — without this its catalogs are reissued over a
    connection to the pod that is gone.
    """
    from provisa.api.startup_seed import _OPS_VIEWS
    from provisa.core.config_loader import attach_store_sources, store_config

    log.info("re-establishing the shared engine terminal: shard %s restarted", shard)
    state.engine_conn = None
    state.federation_engine.provision(_OPS_VIEWS)
    await state.federation_engine.provision_infra()

    default = state.org_registry.get(state.org_id)
    if default is None:
        raise RuntimeError(
            "the default org has no built runtime, so the shared terminal cannot be restored "
            "after shard %s restarted" % shard
        )
    raw = getattr(state, "raw_config", None)
    if raw is not None:
        # REQ-1919: the catalogs are reissued for every source the default org's model store
        # holds now — read from the store, never from the file.
        from provisa.core.secrets_store import bound_to_request_org

        from provisa.core import config_stamp

        async with state.model_db.acquire() as conn, bound_to_request_org():
            # REQ-1914: the stamp before the sources the catalogs are made from.
            made_at = (await config_stamp.read_on(conn))[config_stamp.MODEL]
            config = await store_config(raw, conn)
            # REQ-1921: a withdrawn source is attached by no engine.
            from provisa.core.repositories import source as source_repo

            withdrawn = await source_repo.withdrawn_ids(conn)
            failed = await attach_store_sources(
                config.model_copy(
                    update={"sources": [s for s in config.sources if s.id not in withdrawn]}
                ),
                state.federation_engine,
                catalog_names=default.source_catalogs,
                made_at=made_at,
            )
        # A catalog that did not come back is not a boot-time inconvenience here: the resumed
        # coordinator now serves every shared-lane org WITHOUT it, and the next query answers a raw
        # CATALOG_NOT_FOUND that names the source rather than the wake. Fail the wake instead, so
        # the query reports what actually broke and the generation is NOT stamped — the following
        # request retries the restore rather than inheriting a half-restored terminal.
        if failed:
            raise RuntimeError(
                f"shard {shard} restarted and {len(failed)} source catalog(s) could not be "
                f"reissued on the new coordinator: {', '.join(sorted(failed))}"
            )
        await _reissue_kafka_catalogs(state, raw)
    # Materialized sources read through landing tables in the materialization store, and their
    # schemas and read views are dynamic catalog state too — a resumed coordinator answers
    # "Schema 'org_default' does not exist" for every materialized table until this reconvenes them
    # (REQ-846/932). Boot swallows a failure here so a store hiccup cannot brick startup; a query
    # cannot, because the query is what would then fail.
    landed = await state.federation_engine.reconcile_landed_tables()
    if landed:
        log.info("reconciled %d landed table(s) after shard %s restarted", len(landed), shard)

    default.engine_generation = stamp
    _run_deferred_steps()


async def _reissue_kafka_catalogs(state: Any, raw: dict) -> None:  # REQ-2073
    """The deployment org's Kafka catalogs, on a coordinator that came back without them.

    Boot issues them from the Kafka sources its model store holds (``_process_kafka_sources``),
    and nothing else does: before the engine kept its catalogs in memory they outlived a restart in
    its file store. Issued in the deployment org's context whichever org's query found the restart,
    since the catalogs, their names and the secrets their properties resolve are that org's.
    """
    from provisa.api.app_loaders import catalog_name_for_source
    from provisa.core.config_loader import store_raw
    from provisa.core.request_context import reset_current_org, set_current_org
    from provisa.core.secrets_store import bound_to_request_org

    token = set_current_org(state.org_id)
    try:
        async with state.model_db.acquire() as conn, bound_to_request_org():
            kafka_sources = (await store_raw(raw, conn)).get("kafka_sources", [])
            for ks in kafka_sources:
                catalog = catalog_name_for_source(state, "kafka", ks["id"], None)
                await asyncio.to_thread(state.federation_engine.register_kafka_catalog, ks, catalog)
    finally:
        reset_current_org(token)


def prewarm_engine(state: Any, org_id: str) -> concurrent.futures.Future[None] | None:
    """REQ-1471: start the shard's cold start at SIGN-IN, so the first query does not pay for it.

    A cold start is ~2-4min of Autopilot node provision plus Trino start, and the query path pays
    every second of it inside the request. Signing in is the earliest moment the platform knows
    which shard a session is about to use, and it is followed by seconds-to-minutes of the operator
    reading schemas and composing a query — which is exactly the window the node needs. This kicks
    the same wake off there and returns immediately: ``/auth/me`` must not block on a node.

    The work is the query path's own :func:`ensure_engine_awake`, so a cold start reissues catalogs
    here exactly as it would there, and the per-shard lock means a query that arrives mid-warm waits
    on this one rather than starting a second.
    """
    if not k8s.provisioning_available():
        return None

    async def _run() -> None:
        from provisa.core.request_context import reset_current_org, set_current_org
        from provisa.otel_compat import detached_trace_context

        # ensure_engine_awake reads the active org off the ContextVar, and this task does not
        # inherit the request's binding — the middleware resets it before the response.
        token = set_current_org(org_id)
        try:
            # The task DOES inherit the request's span: every Kubernetes poll of a minutes-long wake
            # was parented under the sign-in that asked for it. The wake is its own trace.
            with detached_trace_context():
                await ensure_engine_awake(state)
        except Exception:
            # A prewarm is an optimization on a path that has its own wake: swallowing here costs
            # the session nothing but the head start, whereas raising would fail a sign-in over an
            # engine the user has not yet asked for. The query path re-runs the same wake and
            # surfaces whatever this hit, so the failure is reported where it can be acted on.
            log.exception("prewarming the engine for org %r failed", org_id)
        finally:
            reset_current_org(token)

    if _prewarm_tasks.get(org_id) is not None:
        return None
    from provisa.core.connection_loop import spawn_background

    # REQ-1882: the wake outlives the request and may block on the engine, so it runs on a
    # background worker. _run binds its org explicitly. Held here so a second prewarm for the same
    # org is a no-op while this one runs. Removed by a done-callback that checks it is still THIS
    # future: the worker can finish before the assignment below runs, and a removal inside _run
    # would then happen first and leave a finished future blocking every later prewarm.
    fut = spawn_background(_run(), name=f"engine-prewarm:{org_id}")
    _prewarm_tasks[org_id] = fut

    def _forget(done: concurrent.futures.Future[None]) -> None:
        if _prewarm_tasks.get(org_id) is done:
            _prewarm_tasks.pop(org_id, None)

    fut.add_done_callback(_forget)
    return fut


async def isolated_wake_size(state: Any, org_id: str) -> Any:
    """The size an isolated org's shard is woken at — its plan's, through the commercial seam.

    None on a deployment that does not size engines by plan, which is what the provisioner reads as
    "use the deployment-wide shape" (REQ-1449).
    """
    from provisa.core.commerce import engine_size_for_org

    return await engine_size_for_org(state, org_id)


async def _wake_isolated(state: Any, org_id: str, env: str, runtime: Any) -> None:
    """REQ-1510: wake the shard that serves ``org_id`` ALONE, at the size its plan sells.

    The dedicated lane is woken by the same machinery as the shared one — the org's coordinator is a
    shard of its own — with two differences. The size travels with the wake, so a resumed engine
    comes back on the hardware the org is invoiced for rather than the shared shape. And there is no
    shared terminal to restore: an isolated org dispatches through its OWN terminal, so a cold start
    is repaired by rebuilding this org's runtime, which reissues its catalogs on the new
    coordinator.

    The runtime rebuilt is the ENVIRONMENT's, because the catalogs are the environment's: see
    :func:`_rebuild_env_runtime`.
    """
    # REQ-1459: the shard answering the org now -- its Pro HA standby after a failover.
    shard = k8s.serving_isolated_shard(org_id)
    await ensure_shard_awake(shard, lane="isolated", size=await isolated_wake_size(state, org_id))
    if runtime.engine_generation == generation(shard):
        return
    await _reissue_runtime(state, org_id, env, shard, generation(shard))


def _reissue_lock(key: str) -> str:
    """The name of the lock an org environment's runtime is rebuilt under by a wake."""
    return f"reissue:{key}"


async def _reissue_runtime(state: Any, org_id: str, env: str, shard: str, current: int) -> None:
    """Rebuild the org environment's runtime, which is what reissues its catalogs on ``shard``'s
    new coordinator, generation ``current``: once, for however many callers found it stamped with
    an older one. Each read the runtime before it waited for the engine, so it is read again here."""
    from provisa.api.app import ensure_org_runtime
    from provisa.api.org_runtime import runtime_key

    key = runtime_key(org_id, env)
    async with _lock_for(_reissue_lock(key)):
        runtime = state.org_registry.get(key)
        if runtime is not None and runtime.engine_generation == current:
            return
        state.org_registry.invalidate(key)
        log.info(
            "rebuilding org %s environment %s runtime: engine shard %s restarted",
            org_id,
            env,
            shard,
        )
        await ensure_org_runtime(org_id, env)


def active_shard(state: Any) -> str | None:
    """The shard the CURRENT org's queries dispatch to, resolved the way the wake resolves it.

    None means "this deployment has no shard to name for the active org": either it does not
    provision engines at all (desktop, self-hosted, tests), or the org runs a coordinator of its
    own that this control plane neither provisions nor wakes (REQ-1412/REQ-1418).

    :func:`ensure_engine_awake` performs the same resolution and then acts on it. This is the read
    half, for callers that need to know WHICH pod the active org's traffic belongs to — the Arrow
    Flight transport, whose sidecar lives in that pod (REQ-1518).
    """
    if not k8s.provisioning_available():
        return None

    from provisa.api.org_runtime import runtime_key
    from provisa.core.request_context import active_env, require_current_org

    org_id = require_current_org()
    if org_id == state.org_id:
        return boot_shard()

    # The environment's key, because that is the runtime the request bound: an org whose queries all
    # name an environment need never have built its prod one.
    env = active_env()
    runtime = state.org_registry.get(runtime_key(org_id, env))
    if runtime is None:
        raise RuntimeError(
            f"org {org_id!r} environment {env!r} is bound for this query but has no built "
            "runtime — the shard it queries cannot be resolved"
        )
    if runtime.engine_endpoint is not None or runtime.engine_url is not None:
        return None
    if runtime.isolated_engine:
        return k8s.serving_isolated_shard(org_id)  # REQ-1459: the standby after a failover
    shard = runtime.shard
    if not shard:
        raise RuntimeError(
            f"org {org_id!r} has no shard recorded on its runtime, so the engine it queries cannot "
            "be resolved"
        )
    return shard


def _causes(exc: BaseException) -> list[BaseException]:
    """``exc`` and everything it was raised from, so a wrapped dial failure is still recognisable."""
    chain: list[BaseException] = []
    seen: set[int] = set()
    cur: BaseException | None = exc
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        chain.append(cur)
        cur = cur.__cause__ or cur.__context__
    return chain


def _is_lost_coordinator(exc: BaseException) -> bool:
    """Whether ``exc`` is a dial that never reached a coordinator at all.

    Narrow on purpose: a query the engine ACCEPTED and then failed is a statement error, and
    re-resolving the address would neither explain it nor change it. What qualifies is the shape a
    released pod IP takes — a connect timeout or a refused connection — because that is the failure
    an address the cluster has since moved produces, and nothing else this path can fix.
    """
    import requests

    from provisa.executor.trino import is_connection_error

    for cause in _causes(exc):
        if is_connection_error(cause):
            return True
        if isinstance(cause, requests.exceptions.ConnectionError | requests.exceptions.Timeout):
            return True
        # The Trino read (trino_flight.EngineUnreachable) states a proxy or coordinator it could
        # not reach as the builtin, which also covers a socket refused outright rather than
        # timing out.
        if isinstance(cause, ConnectionError | TimeoutError):
            return True
    return False


async def readdress_lost_coordinator(exc: BaseException, state: Any) -> bool:
    """Re-resolve the active shard after a dial that reached nothing. Redispatch?

    ``ensure_shard_awake`` answers from a recheck window (``PROVISA_ENGINE_READY_RECHECK_SECONDS``)
    so that N queries do not cost N GKE round trips, and inside that window no cluster call happens
    at all — which is also to say the recorded address is up to a window old. A pod replaced by
    something this process did not drive (an eviction, a node repair) leaves every query in the
    remainder of the window dialing an address nothing answers on, and the executor's retry budget
    is shorter than the window, so retrying at the same address cannot outlast it.

    The connect failure is the one signal that says the recorded address is stale, so it is what
    reopens the window: drop the address, wake again — which re-resolves it, bumps the generation if
    the UID moved, and rebuilds the runtimes whose catalogs went with the old pod — and report
    whether the shard actually moved. It moved: the statement is worth dispatching once more at the
    new address. It did not: the coordinator is genuinely unreachable and the error stands
    (REQ-1448).
    """
    if not k8s.provisioning_available():
        return False
    if not _is_lost_coordinator(exc):
        return False

    shard = active_shard(state)
    if shard is None:
        return False

    before = k8s.recorded_shard_address(shard)
    _ready_seen.pop(shard, None)
    k8s.forget_shard_address(shard)
    await ensure_engine_awake(state)
    after = k8s.recorded_shard_address(shard)
    if after == before:
        return False

    log.warning(
        "engine shard %s answers at %s, not the %s this query dialed: redispatching",
        shard,
        after,
        before,
    )
    return True


# REQ-1459: per isolated org, when this process last finished recovering its engine (monotonic
# time). A query whose dial failed BEFORE that moment failed against the coordinator the recovery
# replaced, so it redispatches without recovering a second time.
_recovered_at: dict[str, float] = {}


def _recover_lock(org_id: str) -> CrossLoopLock:
    return _lock_for(f"isolated-recover:{org_id}")


async def recover_isolated_coordinator(
    exc: BaseException, state: Any, *, dispatched_at: float
) -> bool:
    """REQ-1459: recover an isolated org's dead engine after a dial that reached nothing. Redispatch?

    Outside Kubernetes an isolated org's coordinator is a container this process created
    (``isolated_provisioner``). One that died refuses the dial, and nothing else brings it back: the
    REQ-2073 reissue only notices a coordinator that answers with a new start. So the refused dial is
    what triggers recovery — :func:`isolated_provisioner.recover_isolated_engine`, the cold start
    without the Pro HA add-on or the repoint to its standby with it — and then the org's runtime is
    rebuilt for the environment this query reads, which rebinds its terminal to the recovered
    coordinator (``terminal_conn_kwargs`` resolves ``isolated_engine_endpoint``) and reissues its
    catalogs there from the org's config. The query that died in flight on the old coordinator is
    lost and the client retries it, which is the contract REQ-1459 publishes; a dial that reached no
    coordinator ran no statement, so it is dispatched once more.

    On a Kubernetes deployment the coordinator is the org's isolated shard, and the same seam calls
    :func:`k8s.recover_isolated_shard` -- the pod restart and wake without the add-on, the repoint to
    its standby shard with it. It runs only after :func:`readdress_lost_coordinator` found the shard
    had NOT moved (REQ-1448 first): a pod the cluster already replaced needs no recovery, only its
    new address.

    ``dispatched_at`` is when the failed dial was made: N queries that fail against the same dead
    coordinator recover it once, and those that dialed before a recovery finished redispatch on it.
    """
    from provisa.federation import isolated_provisioner

    on_cluster = k8s.provisioning_available()
    if not on_cluster and not isolated_provisioner.provisioning_available():
        return False
    if not _is_lost_coordinator(exc):
        return False

    from provisa.api.org_runtime import runtime_key
    from provisa.core.request_context import active_env, require_current_org

    org_id = require_current_org()
    env = active_env()
    runtime = state.org_registry.get(runtime_key(org_id, env))
    if runtime is None:
        raise RuntimeError(
            f"org {org_id!r} environment {env!r} is bound for this query but has no built "
            "runtime — the engine it dialed cannot be recovered"
        )
    # Only a coordinator this process provisions: an org that runs its own (REQ-1412/REQ-1418) is
    # not this control plane's to restart, and a shared-lane org's terminal is not the org's.
    if not runtime.isolated_engine or runtime.engine_endpoint is not None:
        return False
    if runtime.engine_url is not None:
        return False

    async with _recover_lock(org_id):
        last = _recovered_at.get(org_id)
        if last is not None and last > dispatched_at:
            return True
        # REQ-1459: recovery is the requirement on a dead isolated engine, through whichever
        # provisioner created it: the org's shard on a cluster, its container otherwise.
        recover = (
            k8s.recover_isolated_shard
            if on_cluster
            else isolated_provisioner.recover_isolated_engine
        )
        dead = k8s.serving_isolated_shard(org_id) if on_cluster else None
        # standby=False until the commerce seam says which orgs hold the Pro HA add-on; that seam
        # changes only this value.
        await recover(org_id, standby=False, size=await isolated_wake_size(state, org_id))
        if dead is not None:
            # The dead shard was restarted (or repointed away from): the next wake asks the
            # cluster about it instead of trusting the sighting from before it died.
            _ready_seen.pop(dead, None)
        from provisa.api.app import ensure_org_runtime

        state.org_registry.invalidate(runtime_key(org_id, env))
        log.warning(
            "rebuilding org %s environment %s runtime: its dedicated engine was recovered",
            org_id,
            env,
        )
        await ensure_org_runtime(org_id, env)
        _recovered_at[org_id] = time.monotonic()
    return True


async def dispatch_recovering_lost_coordinator(state: Any, run: Callable[[], Awaitable[_T]]) -> _T:
    """Await ``run()``; on a dial that reached no coordinator, repair the address and run it again.

    The query path's one dispatch seam for a lost coordinator: a shard that moved under Kubernetes
    (:func:`readdress_lost_coordinator`, REQ-1448) or an isolated engine that died
    (:func:`recover_isolated_coordinator`, REQ-1459). Anything else is raised unchanged, and so is
    a dial failure neither can repair.
    """
    dispatched_at = time.monotonic()
    try:
        return await run()
    except Exception as exc:
        if await readdress_lost_coordinator(exc, state):
            return await run()
        if await recover_isolated_coordinator(exc, state, dispatched_at=dispatched_at):
            return await run()
        raise


async def _rebuild_env_runtime(state: Any, org_id: str, env: str, shard: str, current: int) -> None:
    """REQ-1448/REQ-1488: reissue an ENVIRONMENT's catalogs after its coordinator was replaced.

    An environment is a separate schema holding a separate copy of the model, so it registers
    catalogs of its own — ``org_<id>_env_<env>__<source>`` — under its own runtime key. Neither
    :func:`restore_shared_terminal`, which reissues the default org's, nor a rebuild of the org's
    prod runtime names them. Left out, a query made inside an environment reaches a resumed
    coordinator that is perfectly healthy and has never heard of that environment: the engine
    answers CATALOG_NOT_FOUND for a catalog it was serving minutes earlier, and the wake reports
    success while doing it.

    Prod IS the org's runtime, already rebuilt by the caller, so it is not rebuilt twice here.
    """
    from provisa.api.org_runtime import runtime_key
    from provisa.core.request_context import PROD

    if env == PROD:
        return
    key = runtime_key(org_id, env)
    runtime = state.org_registry.get(key)
    if runtime is None:
        raise RuntimeError(
            f"org {org_id!r} environment {env!r} is bound for this query but has no built "
            "runtime — the catalogs it queries cannot be reissued"
        )
    if runtime.engine_generation == current:
        return

    await _reissue_runtime(state, org_id, env, shard, current)


async def ensure_engine_awake(state: Any) -> None:
    """The query path's wake: the active org's shard is serving, and its catalogs are on it.

    Called at the top of ``_execute_plan`` — the terminal the SQL pipeline's surfaces reach — and at
    the top of the GraphQL endpoint's dispatch, which compiles and executes on its own path and
    therefore never passes through ``_execute_plan``. Any surface that executes without calling this
    dispatches at a coordinator that may not be there.

    While the boot's background wake is under way (:func:`finish_boot_wake`) this waits for it
    first: one wake and one restore of the shared terminal, never a second beside it.

    A query whose time runs out before the engine serves, or whose wake the cluster could not
    complete, is refused by name (:class:`EngineNotServing`), not reported as a slow statement.
    """
    if not k8s.provisioning_available():
        await _ensure_engine_awake(state)
        return
    from provisa.core import request_deadline
    from provisa.core.request_context import require_current_org

    require_current_org()  # unbound work is refused as that, before anything is waited for
    left = request_deadline.remaining()
    # Ends just before the request's own deadline, which would say only that it timed out.
    shard = boot_shard()
    wait = asyncio.timeout(None if left is None else left - min(1.0, left * 0.1))
    try:
        async with wait:
            pending = _boot_restore
            if pending is not None and not pending.done():
                # Shielded: a query that stops waiting does not end the wake others wait on.
                await asyncio.shield(asyncio.wrap_future(pending))
            await _runtime_settled(state)
            shard = active_shard(state) or shard
            await _ensure_engine_awake(state)
    except TimeoutError as exc:
        if not wait.expired():
            raise
        raise EngineNotServing(shard) from exc
    except k8s.K8sProvisioningError as exc:
        log.exception("a query needs an engine the cluster did not bring up")
        raise EngineNotServing(shard) from exc


async def _runtime_settled(state: Any) -> None:
    """Wait out a rebuild of the bound org environment's runtime that is under way: a wake reissues
    its catalogs by dropping it and building it again (:func:`_reissue_runtime`), and a query bound
    before that, or held by the wake itself, resumes while there is none."""
    from provisa.api.org_runtime import runtime_key
    from provisa.core.request_context import active_env, require_current_org

    key = runtime_key(require_current_org(), active_env())
    if state.org_registry.get(key) is None:
        async with _lock_for(_reissue_lock(key)):
            pass


async def _ensure_engine_awake(state: Any) -> None:
    """:func:`ensure_engine_awake` without waiting on the boot's wake, which runs this itself."""
    if not k8s.provisioning_available():
        await reissue_after_coordinator_restart(state)
        return

    from provisa.api.org_runtime import runtime_key
    from provisa.core.request_context import active_env, require_current_org

    org_id = require_current_org()
    # REQ-1488/REQ-1529: which COPY of the model this query reads. It selects the runtime whose
    # generation is compared and whose catalogs are reissued -- see _rebuild_env_runtime.
    env = active_env()
    if org_id == state.org_id:
        # The deployment's own org — the one a single-tenant install queries. It is served by the
        # control plane's own shard, and it owns the shared terminal, so both the wake and the
        # restore are this branch's to do; the tenant branch below would invalidate and rebuild
        # its runtime, replacing the compiled state the boot assembled. Treating it as "boot
        # already handled it" is what left the terminal dialing a pod IP released hours earlier.
        shard = boot_shard()
        await ensure_shard_awake(shard)
        default = state.org_registry.get(state.org_id)
        if default is None:
            raise RuntimeError(
                "the default org has no built runtime, so the engine this query dispatches to "
                "cannot be resolved"
            )
        await restore_replaced_terminal(state)
        await _rebuild_env_runtime(state, state.org_id, env, shard, generation(shard))
        return

    runtime = state.org_registry.get(runtime_key(org_id, env))
    if runtime is None:
        raise RuntimeError(
            f"org {org_id!r} environment {env!r} is bound for this query but has no built "
            "runtime — the shard it queries cannot be resolved"
        )
    # REQ-1412/REQ-1418: an org that runs its own coordinator is not on a shard this control plane
    # operates, so there is nothing here to wake.
    if runtime.engine_endpoint is not None or runtime.engine_url is not None:
        return
    if runtime.isolated_engine:
        await _wake_isolated(state, org_id, env, runtime)
        return
    shard = runtime.shard
    if not shard:
        raise RuntimeError(
            f"org {org_id!r} has no shard recorded on its runtime, so the engine it queries cannot "
            "be woken"
        )

    await ensure_shard_awake(shard)
    if runtime.engine_generation == generation(shard):
        return

    # The coordinator that held this org's catalogs is gone. Rebuilding under the registry's own
    # per-org lock is what reissues them; a query released before that runs against an engine that
    # is perfectly healthy and has never heard of the org's sources.
    #
    # This org has no engine of its own, so it dispatches through the shared terminal — which is
    # still connected to the pod that just went away. Restoring it first is what makes the CREATE
    # CATALOG statements below reach the new coordinator instead of timing out at the old address.
    # The shared terminal is bound to the control plane's OWN shard (configured_engine_endpoint),
    # which is the shard a pooled org is placed on, so that is the generation to compare.
    await restore_replaced_terminal(state)
    await _reissue_runtime(state, org_id, env, shard, generation(shard))


async def reissue_after_coordinator_restart(state: Any) -> None:  # REQ-2073
    """Outside provisioning: the catalogs the active org's query needs are on the coordinator.

    A coordinator that restarted while this process kept running comes back with no catalogs
    (``catalog.store=memory``). Each process notices on its own next query, by the coordinator's
    start (:func:`coordinator_generation`), and reissues what IT built: the shared terminal's
    system and source catalogs (:func:`restore_shared_terminal`, when the query is served by it) and
    the querying org's runtime, rebuilt as the provisioned path rebuilds it. Every reissue is
    idempotent on the coordinator (``CREATE CATALOG IF NOT EXISTS``, the system catalogs under the
    registration lock), so processes that notice the same restart do not undo each other.
    """
    # A process that has issued catalogs to no coordinator (a native engine's, or one that never
    # connected one) has nothing a restart could take away.
    if len(_start_generations) == 1:
        return
    # Nor has this query's terminal when it is a native engine's, whatever coordinators other
    # terminals of this process answer on: its one start never changes.
    current = await coordinator_generation(state)
    if current == _start_generations[""]:
        return

    from provisa.api.org_runtime import runtime_key
    from provisa.core.request_context import active_env, require_current_org

    org_id = require_current_org()
    env = active_env()
    runtime = state.org_registry.get(runtime_key(org_id, env))
    if runtime is None:
        raise RuntimeError(
            f"org {org_id!r} environment {env!r} is bound for this query but has no built "
            "runtime — the coordinator it queries cannot be checked"
        )
    default = state.org_registry.get(state.org_id)
    if default is None:
        raise RuntimeError(
            "the default org has no built runtime, so the engine this query dispatches to "
            "cannot be resolved"
        )
    # REQ-1244: an org with an engine of its own dispatches through its own terminal; every other
    # runtime, the deployment org's environments included, through the shared one.
    shared = runtime is default or runtime.federation_engine is None
    if runtime.engine_generation == current and (
        not shared or default.engine_generation == current
    ):
        return

    async with _lock_for(_RESTART_LOCK):
        # Asked again, under the lock: another query may have reissued everything meanwhile, and
        # the stamp must be the start the catalogs below actually go to.
        current = await coordinator_generation(state, fresh=True)
        where = "{host}:{port}".format(**state.engine_conn_kwargs)
        if shared and default.engine_generation != current:
            await restore_shared_terminal(state, where, current)
        # Re-read: a query that held the lock before this one may have rebuilt it.
        runtime = state.org_registry.get(runtime_key(org_id, env))
        if runtime is default or runtime.engine_generation == current:
            return
        if org_id == state.org_id:
            await _rebuild_env_runtime(state, org_id, env, where, current)
            return
        from provisa.api.app import ensure_org_runtime

        state.org_registry.invalidate(runtime_key(org_id, env))
        log.info(
            "rebuilding org %s environment %s runtime: engine coordinator %s restarted",
            org_id,
            env,
            where,
        )
        await ensure_org_runtime(org_id, env)


# ── Reaper ──────────────────────────────────────────────────────────────────────


async def _stop_shard(shard: str) -> None:
    try:
        await k8s.scale_shard_to_zero(shard)
    finally:
        # Whatever the outcome — stopped, cancelled by a wake, or failed — the shard is no longer
        # known to be serving, so the next query re-checks instead of trusting a stale sighting.
        _ready_seen.pop(shard, None)


async def release_isolated_shard(org_id: str) -> None:
    """Take ``org_id``'s dedicated engine down and forget it — the org no longer has one (REQ-1510).

    Distinct from the reaper's idle scale-down, which leaves the shard in the tables because a query
    for it is expected again. A shard released because its org moved back to the shared lane is not
    coming back, so the reaper is not left measuring the idleness of something nobody dispatches to.
    The primary's Deployment object is scaled to zero rather than deleted: on Autopilot the pod is
    the bill, and keeping the object means a return to Pro is the same rollout as any other size
    change. REQ-1459: its Pro HA standby shard, if it has one, goes with the org
    (:func:`k8s.deprovision_isolated_shard`), and so does the pin that kept the pair from idling.
    """
    primary = k8s.isolated_shard(org_id)
    standby = k8s.standby_shard(primary)
    async with _lock_for(primary):
        await k8s.deprovision_isolated_shard(org_id)
        for shard in (primary, standby):
            _ready_seen.pop(shard, None)
            _last_activity.pop(shard, None)


async def idle_reaper() -> None:
    """Scale to zero any shard that has not served traffic for the idle window.

    ``scale_shard_to_zero`` patches the Deployment to zero replicas and waits for the pod to go, and
    the pod going is what stops the meter — Autopilot bills pod requests, so a shard with no pod is
    free and Autopilot removes the node it had provisioned for it (REQ-1448, REQ-1464).
    """
    interval = _int_env("PROVISA_ENGINE_IDLE_CHECK_SECONDS", 60)
    idle_after = _int_env("PROVISA_ENGINE_IDLE_SECONDS", 900)
    while True:
        await asyncio.sleep(interval)
        for shard, last in list(_last_activity.items()):
            if time.monotonic() - last < idle_after:
                continue
            if _stop_tasks.get(shard) is not None:
                continue
            lock = _lock_for(shard)
            if lock.locked():
                # A wake is in progress; this shard is about to be busy by definition.
                continue
            log.info("engine shard %s idle for %ds — scaling it to zero", shard, idle_after)
            # On the process loop by design: the stop is async httpx calls to the GKE/Kubernetes
            # APIs (k8s_provisioner), never a blocking call, so it cannot stall request I/O.
            _stop_tasks[shard] = asyncio.create_task(_stop_shard(shard))


async def stop_provisioned_shards(state: Any) -> None:
    """Take every shard this process woke back to zero, as the control plane shuts down (REQ-1629).

    The reaper is the only thing that scales a shard down and it lives in this process, so a control
    plane that goes away with a shard up leaves a 6 vCPU / 24 GiB pod billing with nothing left that
    can stop it. That is not hypothetical on the SaaS node: the front door stops the coordinator VM
    once its own idle window elapses, and a window shorter than PROVISA_ENGINE_IDLE_SECONDS kills
    the reaper before it ever fires. Ordering the two windows is the first line of defence and this
    is the guarantee behind it — the shard goes down because the process is going down, not because
    a timer happened to win.

    Not waited on: a stopping process has seconds, and the PATCH is the instruction the cluster acts
    on regardless. A shard that fails to go is logged and the rest still go — shutdown does not get
    to be blocked by one unreachable API call.
    """
    if not k8s.provisioning_available():
        return
    task = getattr(state, "_engine_reaper_task", None)
    if task is not None:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
    for shard in list(_last_activity):
        try:
            await k8s.scale_shard_to_zero(shard, await_drain=False)
        except Exception:
            log.exception("could not scale engine shard %s to zero during shutdown", shard)
        _ready_seen.pop(shard, None)
        _last_activity.pop(shard, None)


def start_idle_reaper(state: Any) -> None:
    """Start the reaper, on deployments that can actually scale a shard down."""
    if not k8s.provisioning_available():
        return
    # The reaper measures idleness from _last_activity, which is process state: after a control
    # plane restart it is empty, so a shard whose pod is up but which no query touches was never
    # considered for release and billed indefinitely. Seeding the boot shard here starts its idle
    # window at the restart, so an untouched shard is released one window later (REQ-1463).
    note_activity(boot_shard())
    # On the process loop by design: the reaper sleeps and makes async httpx calls only (see
    # idle_reaper), so it never blocks the loop that relays request I/O (REQ-1882).
    state._engine_reaper_task = asyncio.create_task(idle_reaper())
    log.info("engine idle reaper started")
