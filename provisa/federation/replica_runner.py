# Copyright (c) 2026 Kenneth Stott
# Canary: a97dceeb-cc3a-4e91-a07c-98acff4f6ba7
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The replica build runner (REQ-1915, REQ-1916).

Every process that does background work (``process_mode.runs_background_work``) runs a runner.
A runner claims requested builds from the central record and runs them, so a deployment builds
more replicas at once by running more such nodes. Three limits apply, each a lock the holder's
death releases (``replica_locks``):

- ``replication.builds_per_node``: builds on this host at once;
- ``replication.engine_jobs``: background jobs on one engine at once, across every node;
- a source's live-read cap (REQ-1909): a build is one more reader of its source.

One pass tries, in order, a node slot, the engine's job slot, a replica's lock, and the source's
permit. Every one is a try. Whatever was taken is given back as soon as a later one is not
available, and the build stays requested with the reason recorded, so nothing is held while
waiting. The source permit is tried last because it is the only one of the four a request can
see being held.

Node count is capacity for streamed copies, whose rows pass through the building node. For a
copy the engine performs as its own statement the node only submits and follows it, and the
capacity is the engine's.
"""

# Requirements: REQ-1915, REQ-1916, REQ-1909

from __future__ import annotations

import gc
import logging
import os
import random
import socket
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from provisa.core import process_mode, request_deadline
from provisa.core.http_failure import connection_refused
from provisa.core.runtime_gone import RuntimeNotBuilt, left_to_the_next_runtime
from provisa.federation import replica_state as build_state
from provisa.federation.data_replicator import (
    INDEXES_NOT_PLANNED,
    PLACE_NOT_KEPT,
    BuildNote,
    BuildOutcome,
    GroupReadFailed,
    Progress,
)
from provisa.federation.replica_errors import (
    WAITING_ENGINE,
    WAITING_SHUTDOWN,
    WAITING_WINDOW,
    WAITING_SOURCE,
    coded,
)
from provisa.federation.replica_locks import BuildClaim, BuildLocks
from provisa.federation.replica_state import ReplicaKey

log = logging.getLogger(__name__)
# Each build's start and end, at WARNING where the server log shows it: a build holds its node's
# slot from one to the other, and what held it while others waited is named by these lines.
_builds_log = logging.getLogger(f"{__name__}.builds")


# How many of the oldest candidates one pass considers, per free slot it is filling.
_CANDIDATES_PER_PASS = 16
# The running build's progress is written to the record no more often than this.
_PROGRESS_EVERY_S = 1.0
# REQ-1911: whether this process froze its heap once boot's replica builds were done.
_boot_builds_frozen = False


def _freeze_after_boot_builds() -> None:
    """Move what boot's replica builds left behind -- the model rows, compiled plans and imports
    their reads made -- to the permanent generation, once per process. The warm-up's freeze runs
    before these builds end when the warm-up is fast, and a full collection then walks them on
    every request's behalf (the stall rounds measured the gen-2 median 16.6 -> 27.4 ms)."""
    global _boot_builds_frozen
    if _boot_builds_frozen:
        return
    _boot_builds_frozen = True
    gc.freeze()


def engine_job_key(kind: str, address: str | None) -> str:
    """What identifies one engine for the job cap: its kind and the address jobs run against.
    No org is in the key, so an engine several orgs share counts once. An engine embedded in
    the Provisa process has no address; each host has its own, so the key carries the host."""
    return f"{kind}@{address if address is not None else socket.gethostname()}"


def _log_failure(
    key: ReplicaKey,
    exc: BaseException,
    failure: build_state.Failure,
    retry: build_state.RetryPolicy,
    failed_at: datetime,
) -> None:
    """A failed build in the log. The first failure of a run of them, and any failure whose
    error differs from the one before, is an error with its traceback. A repeat of the same
    error says so in one line -- the table, how many in a row, when it is tried next: a source
    that stays down is retried for as long as its table is registered, and a traceback each
    time buries the one that says why.

    A source that refused the connection is one line at WARNING every time, first included:
    nothing listens at its address -- a source that is down, an outage the retry is for -- and
    the traceback of a refused connect says nothing the line does not."""
    name = ".".join(key)
    again = retry.next_attempt_at(failed_at, failure.attempts).isoformat(timespec="seconds")
    if connection_refused(exc):
        log.warning(
            "replica build of %s failed: source %s refused the connection (%s); "
            "%d failure(s) in a row; next attempt at %s",
            name,
            key[0],
            _named(exc),
            failure.attempts,
            again,
        )
        return
    if failure.repeat:
        log.warning(
            "replica build of %s failed again (%d in a row): %s; next attempt at %s",
            name,
            failure.attempts,
            _named(exc),
            again,
        )
        return
    log.error(
        "replica build of %s failed: %s; next attempt at %s", name, _named(exc), again, exc_info=exc
    )


def _named(exc: BaseException) -> str:
    """A failure as the log names it: its type, and its message where it has one."""
    message = str(exc)
    return f"{type(exc).__name__}: {message}" if message else type(exc).__name__


@dataclass
class _Job:
    key: ReplicaKey
    claim: BuildClaim
    permit: tuple[str, str] | None  # the source permit's (set key, token), when one was taken
    slot: Any = None
    # Whether ``key`` is one of several tables its source gives from one read. Such a table
    # is always built by the group read, even when it is the only one this job holds, so a
    # source has one reader.
    grouped: bool = False
    # The other replicas the same read builds, each claimed like ``key``.
    siblings: list[ReplicaKey] = field(default_factory=list)
    # The model the build was claimed under.
    loaded: build_state.ModelLoaded | None = None


class ReplicaRunner:
    """One process's build runner for one org's replicas.

    ``build`` runs one replica's build and returns its outcome; it is the data replicator's
    job for that replica. ``source_cap`` gives a replica's source's live-read cap (None: no
    cap). ``next_refresh_at`` gives when a replica completed now is next due (None: only on
    request). ``store`` identifies the store the builds write into. ``housekeeping`` runs at
    the start of each pass (dropping retired replicas whose wait is over). ``spawn`` runs a build detached from the pass that claimed it."""

    def __init__(
        self,
        *,
        db: Any,
        org_id: str,
        locks: BuildLocks,
        engine_key: Callable[[], str],
        build: Callable[[ReplicaKey, Progress], Awaitable[BuildOutcome]],
        source_cap: Callable[[ReplicaKey], Awaitable[int | None]],
        permits: Any,
        next_refresh_at: Callable[[ReplicaKey, datetime], Awaitable[datetime | None]],
        kept_for_good: Callable[[ReplicaKey], Awaitable[bool]],
        store: Callable[[], str],
        retry: Callable[[], build_state.RetryPolicy],
        housekeeping: Callable[[BuildLocks, str], Awaitable[Any]] | None = None,
        builds_per_node: Callable[[], int],
        engine_jobs: Callable[[], int],
        spawn: Callable[..., Any],
        group_of: Callable[[ReplicaKey], Awaitable[list[ReplicaKey] | None]] | None = None,
        build_group: Callable[
            [list[ReplicaKey], Callable[[ReplicaKey, int], Awaitable[None]]],
            Awaitable[dict[ReplicaKey, "BuildOutcome | BaseException"]],
        ]
        | None = None,
        plan_indexes: Callable[[ReplicaKey, datetime], Awaitable[None]] | None = None,
        deferred_until: Callable[[ReplicaKey, datetime], Awaitable[datetime | None]] | None = None,
        build_indexes: Callable[[Any], Awaitable[None]] | None = None,
        changed: Callable[[ReplicaKey], None] | None = None,
        model_stamp: Callable[[], int | None] | None = None,
        converge: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        self._db = db
        self._org_id = org_id
        self._locks = locks
        self._engine_key = engine_key
        self._build = build
        self._source_cap = source_cap
        self._permits = permits
        self._next_refresh_at = next_refresh_at
        self._kept_for_good = kept_for_good
        self._store = store
        self._retry = retry
        self._housekeeping = housekeeping
        self._builds_per_node = builds_per_node
        self._engine_jobs = engine_jobs
        self._spawn = spawn
        # ``group_of`` gives the other replicas one read of ``key``'s source builds with it,
        # or None for a table read on its own (every table of most sources); ``build_group``
        # runs that one read for the claimed ones.
        self._group_of = group_of
        self._build_group = build_group
        # REQ-2015: ``plan_indexes`` records the indexes a landing asks for once it is recorded;
        # ``build_indexes`` builds those still due, after the landing, under the replica's index
        # lock (never its build lock: a landing does not wait on its indexes).
        self._plan_indexes = plan_indexes
        # REQ-1141: when a build that may not run now may run (a load-protected table's
        # off-peak window), or None when it may run now.
        self._deferred_until = deferred_until
        self._build_indexes = build_indexes
        # REQ-2054: told of each landing whose rows differ from the replica's last, after it is
        # recorded -- what runs the commands declared to run on the table's changes.
        self._changed = changed
        # The stamp of the model this process builds under: a build asked for under a newer one is
        # left until that one is loaded here. None: the builds are of no model.
        self._model_stamp = model_stamp
        # Bring the records in line with the model again, after a build during which it changed.
        self._converge = converge
        self._holder = f"{socket.gethostname()}:{os.getpid()}"
        # Set when the process shuts down: no build is claimed or started after it, so nothing
        # rebuilds the engine's runtime after the engine has been closed.
        self._stopped = False
        # This runner's builds still running: a pass that starts none while none run is idle.
        self._running = 0
        # Each hold a requested build is waiting on, said once (_held) until it clears.
        self._holds: set[tuple[Any, ...]] = set()

    def _loaded(self) -> build_state.ModelLoaded | None:
        return None if self._model_stamp is None else build_state.ModelLoaded(self._model_stamp())

    async def _model_moved_since(self, under: build_state.ModelLoaded | None) -> None:
        """A build that was made ``under`` a model is recorded. When this process has loaded
        another since, that model's convergence found the build running and could ask for none:
        it runs again, now that the record says what was built. A model loaded after this has its
        own convergence, which finds the build recorded."""
        if self._converge is not None and self._loaded() != under:
            await self._converge()

    def _held(self, hold: tuple[Any, ...], message: str, *args: Any) -> None:
        """A requested build waiting on ``hold``, said once at WARNING until the hold clears
        (``_cleared``): a build held without a word looks like one never asked for."""
        if hold not in self._holds:
            self._holds.add(hold)
            log.warning(message, *args)

    def _cleared(self, *holds: tuple[Any, ...]) -> None:
        self._holds.difference_update(holds)

    def stop(self) -> None:
        """Start no more builds (process shutdown). A build already running ends as it ends; the
        pass it would chain into does not run."""
        self._stopped = True

    async def run_pass(self) -> int:
        """Start as many requested builds as the limits allow. Returns how many it started.

        REQ-1266: the pass is its org's work, bound here whoever started it (the scheduled pass, or
        a read's kick); the builds it spawns copy the binding."""
        from provisa.core.request_context import reset_current_org, set_current_org

        token = set_current_org(self._org_id)
        try:
            return await self._run_pass_bound()
        finally:
            reset_current_org(token)

    async def _run_pass_bound(self) -> int:
        if not process_mode.runs_background_work() or self._stopped:
            return 0
        if self._housekeeping is not None:
            # What the pass does besides building: dropping the replicas the model retired,
            # once their wait is over. A failure there must not stop the builds.
            try:
                await self._housekeeping(self._locks, self._org_id)
            except RuntimeNotBuilt as gone:
                # Detached from the build that kicked it, the pass can outlive that build's
                # runtime (an environment's data changed under it): it has no runtime to build for.
                left_to_the_next_runtime(gone, "replica housekeeping")
                return 0
            except Exception as exc:  # allow-ble: logged with its cause; the next pass tries again, and builds must not wait on a drop
                log.error("replica housekeeping failed: %s", exc, exc_info=exc)
        started = 0
        while True:
            slot = self._locks.try_node_slot(self._builds_per_node())
            if slot is None:
                if started == 0 and await self._has_requests():
                    self._held(
                        ("node",),
                        "replica builds of org %s wait for a build slot on this node: all %d "
                        "are in use",
                        self._org_id,
                        self._builds_per_node(),
                    )
                break
            self._cleared(("node",))
            job = None
            try:
                job = await self._claim_one()
            finally:
                if job is None:
                    slot.release()
            if job is None:
                break
            job.slot = slot
            if self._stopped:
                # Stopped while this claim was being made: hand it back for the next pass.
                await self._abandon(job)
                break
            self._running += 1
            self._spawn(self._run_counted(job), name=f"replica-build:{'.'.join(job.key)}")
            started += 1
        await self._start_index_builds()
        if started == 0 and self._running == 0:
            _freeze_after_boot_builds()
        return started

    async def _run_counted(self, job: _Job) -> None:
        try:
            await self._run(job)
        finally:
            self._running -= 1

    async def _start_index_builds(self) -> None:
        """REQ-2015: start building the indexes each view's landing, and that of each replica
        standing in this engine's store, asked for and has not had, one job
        per object, under its index lock (one whose indexes another process is building is left to
        it, and taken up by the first pass after it is done)."""
        from provisa.federation import replica_indexes

        if self._build_indexes is None:
            return
        async with self._db.acquire() as conn:
            items = await replica_indexes.due(conn, self._store)
        for item in items:
            claim = self._locks.claim()
            if not claim.try_indexes(self._org_id, item.key):
                claim.close()
                continue
            self._spawn(self._index_job(item, claim), name=f"replica-index:{'.'.join(item.key)}")

    async def _index_job(self, item: Any, claim: BuildClaim) -> None:
        assert self._build_indexes is not None
        try:
            await self._build_indexes(item)
        except Exception:  # allow-ble: an index job that cannot start (its table gone, its store unreachable) leaves its indexes due, logged; the next pass tries again and the landing stands
            log.exception("replica of %s: its index builds did not run", ".".join(item.key))
        finally:
            claim.close()

    async def _planned(self, key: ReplicaKey, landed_at: datetime) -> None:
        """Record the indexes the landing of ``key`` at ``landed_at`` asks for (REQ-2015). A
        plan that cannot be made leaves the replica without index builds: logged, and noted on
        its record, never undoing the landing."""
        if self._plan_indexes is None:
            return
        try:
            await self._plan_indexes(key, landed_at)
        except Exception as failed:  # allow-ble: the replica is built and recorded; its indexes are its read speed, not its rows, and a failure to plan them is put on the record for the operator
            log.exception("replica of %s is built, but its indexes were not planned", ".".join(key))
            note = BuildNote(INDEXES_NOT_PLANNED, {"reason": str(failed) or type(failed).__name__})
            async with self._db.acquire() as conn:
                await build_state.add_note(conn, key, note)

    async def _abandon(self, job: _Job) -> None:
        """Release a claimed build that will not run, and put its row back to requested."""
        try:
            async with self._db.acquire() as conn:
                await build_state.unclaim(conn, job.key, waiting_on=WAITING_SHUTDOWN)
        finally:
            if job.permit is not None:
                self._permits.release(*job.permit)
            job.claim.close()
            if job.slot is not None:
                job.slot.release()

    async def _has_requests(self) -> bool:
        async with self._db.acquire() as conn:
            return bool(
                await build_state.candidates(
                    conn,
                    now=datetime.now(UTC),
                    limit=1,
                    retry=self._retry(),
                    loaded=self._loaded(),
                )
            )

    async def _claim_one(self) -> _Job | None:
        """Claim one build: the engine's slot, a replica's lock and row, its source's permit."""
        now = datetime.now(UTC)
        # Taken before the build reads the model, which can only be newer than it says.
        loaded = self._loaded()
        async with self._db.acquire() as conn:
            awaited, rest = await build_state.awaited_first(
                conn, now=now, limit=_CANDIDATES_PER_PASS, retry=self._retry(), loaded=loaded
            )
        if not awaited and not rest:
            return None
        # REQ-2031: a build a read waits on is tried first, oldest wait first. Every runner sees
        # the same oldest of the rest; a shuffle keeps them from all trying the same one first.
        random.shuffle(rest)
        keys = awaited + rest
        claim = self._locks.claim()
        job: _Job | None = None
        try:
            if not claim.try_engine_slot(self._engine_key(), self._engine_jobs()):
                self._held(
                    ("engine",),
                    "replica builds of org %s wait for a job slot on engine %s: all %d are in "
                    "use (waiting: %s)",
                    self._org_id,
                    self._engine_key(),
                    self._engine_jobs(),
                    ", ".join(".".join(k) for k in keys),
                )
                async with self._db.acquire() as conn:
                    await build_state.set_waiting(conn, keys, waiting_on=WAITING_ENGINE)
                return None
            self._cleared(("engine",))
            for key in keys:
                job = await self._claim_key(claim, key, now, loaded)
                if job is not None:
                    return job
            return None
        finally:
            if job is None:
                claim.close()

    async def _claim_key(
        self,
        claim: BuildClaim,
        key: ReplicaKey,
        now: datetime,
        loaded: build_state.ModelLoaded | None,
    ) -> _Job | None:
        name = ".".join(key)
        if not claim.try_replica(self._org_id, key):
            self._held(
                ("lock", key),
                "replica %s of org %s waits on its build lock: another build of it holds it",
                name,
                self._org_id,
            )
            return None  # another runner is building it
        if self._deferred_until is not None:
            until = await self._deferred_until(key, now)
            if until is not None:
                self._held(
                    ("deferred", key),
                    "replica %s of org %s is deferred to its build window, until %s",
                    name,
                    self._org_id,
                    until.isoformat(timespec="seconds"),
                )
                claim.release_replica(self._org_id, key)
                async with self._db.acquire() as conn:
                    await build_state.defer(conn, key, until=until, waiting_on=WAITING_WINDOW)
                return None
        started = False
        try:
            async with self._db.acquire() as conn:
                if not await build_state.claim(
                    conn,
                    key,
                    holder=self._holder,
                    now=now,
                    retry=self._retry(),
                    loaded=loaded,
                ):
                    return None  # built by another runner since this pass selected it
                cap = await self._source_cap(key)
                permit: tuple[str, str] | None = None
                if cap is not None:
                    permit_key = self._permits.key(self._org_id, key[0])
                    token = self._permits.try_acquire(permit_key, cap)
                    if token is None:
                        self._held(
                            ("source", key),
                            "replica %s of org %s waits for a read permit of source %s: all %d "
                            "are in use",
                            name,
                            self._org_id,
                            key[0],
                            cap,
                        )
                        await build_state.unclaim(conn, key, waiting_on=WAITING_SOURCE)
                        return None
                    permit = (permit_key, token)
            started = True
            self._cleared(("lock", key), ("deferred", key), ("source", key))
            siblings = await self._claim_siblings(claim, key, now, loaded)
            return _Job(
                key=key,
                claim=claim,
                permit=permit,
                grouped=siblings is not None,
                siblings=siblings or [],
                loaded=loaded,
            )
        finally:
            if not started:
                claim.release_replica(self._org_id, key)

    async def _claim_siblings(
        self,
        claim: BuildClaim,
        key: ReplicaKey,
        now: datetime,
        loaded: build_state.ModelLoaded | None,
    ) -> list[ReplicaKey] | None:
        """Claim the other replicas the read of ``key``'s source builds with it, so one read
        serves them all; None when ``key`` is a table read on its own. Every sibling is tried
        BEFORE the read starts, since one left out costs a second read of the source. Each lock
        is TRIED, never waited for, in sorted key order: a runner holding one replica's lock
        never blocks on another's, so two runners that start from different tables of one group
        cannot wait on each other. A sibling another runner holds is left out; its rows from
        this read are dropped and it is built by a group read of its own. When every sibling
        is held the answer is an empty list, and ``key`` is still built by the group read."""
        if self._group_of is None or self._build_group is None:
            return None
        group = await self._group_of(key)
        if group is None:
            return None
        taken: list[ReplicaKey] = []
        for sibling in sorted(group):
            if sibling == key or not claim.try_replica(self._org_id, sibling):
                continue
            async with self._db.acquire() as conn:
                claimed = await build_state.claim_sibling(
                    conn, sibling, holder=self._holder, now=now, loaded=loaded
                )
            if claimed:
                taken.append(sibling)
            else:
                claim.release_replica(self._org_id, sibling)
        return taken

    async def _record_failed(self, key: ReplicaKey, exc: BaseException) -> None:
        code, params = coded(exc)
        failed_at = datetime.now(UTC)
        async with self._db.acquire() as conn:
            failure = await build_state.record_failed(
                conn,
                key,
                error=str(exc) or type(exc).__name__,
                code=code,
                params=params,
                now=failed_at,
            )
        _log_failure(key, exc, failure, self._retry(), failed_at)

    def _landed(self, key: ReplicaKey, before: Any, outcome: BuildOutcome) -> None:
        """REQ-2054: a landing whose rows differ from the last one is a change to the table. A
        landing whose content hash matches the last one's changed nothing; one with no hash on
        side is taken as a change."""
        if self._changed is None:
            return
        last = before.content_hash if before is not None else None
        if last is not None and outcome.content_hash == last:
            return
        self._changed(key)

    async def _committed(self, keys: list[ReplicaKey], outcome: BuildOutcome) -> None:
        """Tell the source the build of ``keys`` is recorded as completed, when it asked to be
        told (``BuildOutcome.committed``). The build stays completed whatever this does: a
        source that could not keep where its read reached keeps what it had, which is behind
        the copy, never ahead of it -- its next check finds a change and the read is made
        again. That is said on each table's record, as a note of its build, and logged."""
        if outcome.committed is None:
            return
        try:
            await outcome.committed()
        except Exception as failed:  # allow-ble: the copy is built and recorded; what the source keeps for its next read is its own, and a failure to keep it must not undo or fail a completed build -- it is put on the record for the operator instead
            log.exception(
                "replica of %s is built, but its source could not keep where the read reached",
                ", ".join(".".join(key) for key in keys),
            )
            note = BuildNote(PLACE_NOT_KEPT, {"reason": str(failed) or type(failed).__name__})
            async with self._db.acquire() as conn:
                for key in keys:
                    await build_state.add_note(conn, key, note)

    async def _run_group(self, job: _Job) -> None:
        """Run one read that builds ``job.key`` and its claimed siblings, record each table's
        outcome on its own record, release what the job holds, and look for the next build.
        A read that fails is recorded once on every claimed table, with the same reason: a
        sibling that was idle and not due is then failed like the rest, and when its wait is
        over whichever of them a runner claims first brings the others into one read again."""
        assert self._build_group is not None  # siblings are claimed only when it is given
        keys = [job.key, *job.siblings]
        last_write = dict.fromkeys(keys, 0.0)

        async def progress(key: ReplicaKey, rows_copied: int) -> None:
            if time.monotonic() - last_write[key] < _PROGRESS_EVERY_S:
                return
            last_write[key] = time.monotonic()
            async with self._db.acquire() as conn:
                await build_state.record_progress(conn, key, rows_copied=rows_copied)

        name = ", ".join(".".join(key) for key in keys)
        _builds_log.warning("replica build of %s started (org %s)", name, self._org_id)
        began = time.monotonic()
        ended = "failed"
        shield = request_deadline.shielded()
        try:
            try:
                outcomes = await self._build_group(keys, progress)
            except BaseException as exc:  # allow-ble: the read's failure, whatever its type, is recorded on every table it was building; it is re-raised below when it is not an ordinary error
                # A table that had its own answer before the read began keeps that reason.
                settled = exc.settled if isinstance(exc, GroupReadFailed) else {}
                cause = exc.cause if isinstance(exc, GroupReadFailed) else exc
                for key in keys:
                    own = settled.get(key)
                    await self._record_failed(key, own if isinstance(own, BaseException) else cause)
                if not isinstance(exc, Exception):
                    raise
            else:
                for key in keys:
                    outcome = outcomes[key]
                    if isinstance(outcome, BaseException):
                        await self._record_failed(key, outcome)
                        continue
                    now = datetime.now(UTC)
                    due = await self._next_refresh_at(key, now)
                    kept = await self._kept_for_good(key)
                    async with self._db.acquire() as conn:
                        before = await build_state.read(conn, key)
                        await build_state.record_completed(
                            conn,
                            key,
                            rows_copied=outcome.rows_copied,
                            method=outcome.method,
                            content_hash=outcome.content_hash,
                            store=self._store(),
                            definition_hash=outcome.definition_hash,
                            built_columns=outcome.built_columns,
                            notes=outcome.notes,
                            source_token=outcome.source_token,
                            next_refresh_at=due,
                            now=now,
                            kept_for_good=kept,
                        )
                    await self._planned(key, now)
                    self._landed(key, before, outcome)
                    log.info(
                        "replica of %s built: %d rows (%s, one read of %d tables)",
                        ".".join(key),
                        outcome.rows_copied,
                        outcome.method,
                        len(keys),
                    )
                done = [o for o in outcomes.values() if not isinstance(o, BaseException)]
                ended = f"built {len(done)} of {len(keys)} tables"
                if len(done) == len(keys):
                    # One read, one source: its ``committed`` is the same on every outcome.
                    await self._committed(keys, done[0])
                if done:
                    await self._model_moved_since(job.loaded)
        finally:
            _builds_log.warning(
                "replica build of %s %s in %.1f s", name, ended, time.monotonic() - began
            )
            with shield.lock:
                shield.settle()
                if job.permit is not None:
                    self._permits.release(*job.permit)
                job.claim.close()
                if job.slot is not None:
                    job.slot.release()
        await self.run_pass()

    async def _run(self, job: _Job) -> None:
        """Run one claimed build to its end, record the outcome, release what it holds, and
        look for the next build."""
        if job.grouped:
            await self._run_group(job)
            return
        last_write = 0.0

        async def progress(rows_copied: int) -> None:
            nonlocal last_write
            if time.monotonic() - last_write < _PROGRESS_EVERY_S:
                return
            last_write = time.monotonic()
            async with self._db.acquire() as conn:
                await build_state.record_progress(conn, job.key, rows_copied=rows_copied)

        name = ".".join(job.key)
        _builds_log.warning("replica build of %s started (org %s)", name, self._org_id)
        began = time.monotonic()
        ended = "failed"
        shield = request_deadline.shielded()
        try:
            try:
                outcome = await self._build(job.key, progress)
            except BaseException as exc:  # allow-ble: a build's failure, whatever its type, is recorded on the replica for the operator and the next read; it is re-raised below when it is not an ordinary error
                code, params = coded(exc)
                failed_at = datetime.now(UTC)
                async with self._db.acquire() as conn:
                    failure = await build_state.record_failed(
                        conn,
                        job.key,
                        error=str(exc) or type(exc).__name__,
                        code=code,
                        params=params,
                        now=failed_at,
                    )
                _log_failure(job.key, exc, failure, self._retry(), failed_at)
                if not isinstance(exc, Exception):
                    raise
            else:
                now = datetime.now(UTC)
                due = await self._next_refresh_at(job.key, now)
                kept = await self._kept_for_good(job.key)
                async with self._db.acquire() as conn:
                    before = await build_state.read(conn, job.key)
                    await build_state.record_completed(
                        conn,
                        job.key,
                        rows_copied=outcome.rows_copied,
                        method=outcome.method,
                        content_hash=outcome.content_hash,
                        store=self._store(),
                        definition_hash=outcome.definition_hash,
                        built_columns=outcome.built_columns,
                        notes=outcome.notes,
                        source_token=outcome.source_token,
                        next_refresh_at=due,
                        now=now,
                        kept_for_good=kept,
                    )
                await self._planned(job.key, now)
                self._landed(job.key, before, outcome)
                log.info(
                    "replica of %s built: %d rows (%s)",
                    ".".join(job.key),
                    outcome.rows_copied,
                    outcome.method,
                )
                ended = f"built {outcome.rows_copied} rows"
                await self._committed([job.key], outcome)
                await self._model_moved_since(job.loaded)
        finally:
            _builds_log.warning(
                "replica build of %s %s in %.1f s", name, ended, time.monotonic() - began
            )
            with shield.lock:
                shield.settle()
                if job.permit is not None:
                    self._permits.release(*job.permit)
                job.claim.close()
                if job.slot is not None:
                    job.slot.release()
        await self.run_pass()
