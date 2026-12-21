# Copyright (c) 2026 Kenneth Stott
# Canary: 7185050d-3181-4842-a8b2-0a8ba21b8cff
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""This process's facts of the replicas it reads, so a read of a fresh replica costs no
control-plane read (REQ-1661, REQ-1915, REQ-1920, REQ-2404).

``query_residency.ensure_resident`` runs before every statement on every surface. For each
replica the statement reads it must know when the replica was last built. The facts are held in
one table per org environment (``provisa._encoders.freshness.Table``, rust/ops/freshness): what
each replica's record last said, the record itself beside them, and the permission to answer
from an old copy while its refresh runs. A read takes its verdict from that table first.

The rule that makes a copy safe: a copy can only be OLDER than the truth. A build completes,
never un-completes, so a replica the copy says is fresh for a reader is at least that fresh. A
replica the copy says is stale may have been rebuilt since: the caller re-reads that ONE
record, under the per-replica lock here, before it asks for a build. So the mistake a copy can
make is one extra read, never serving something staler than believed, and a burst of stale
reads of one replica makes one control-plane read and one build request per process.

An old copy is served from the table only while the permission Python gave it lasts
(:data:`OLD_S`), and only the background reader (:func:`keep`) extends it, by re-reading the
record and finding its refresh still asked for. When the reader stops, the permission lapses and
reads go back to Python: an old copy is never served unless its refresh has been asked for.

The facts are derived state: never written anywhere, and rebuilt by the reads themselves.
"""

# Requirements: REQ-1661, REQ-1915, REQ-1920, REQ-2404

from __future__ import annotations

import asyncio
import logging
import threading
import time
from typing import Any

from sqlalchemy.exc import InterfaceError, OperationalError

from provisa._encoders import freshness as _facts
from provisa.core import model_epochs
from provisa.core.connection_loop import CrossLoopLock
from provisa.core.request_context import current_env, current_org
from provisa.federation.replica_state import (
    BUILDING,
    FAILED,
    REQUESTED,
    ReplicaKey,
    ReplicaRecord,
)

log = logging.getLogger(__name__)

#: An org environment: the org and the environment bound (None: prod), as a request binds them.
_Scope = tuple[str | None, str | None]
_Scoped = tuple[str | None, ReplicaKey]

#: How long a permission to answer from the old copy lasts: the window in which a burst joins the
#: refresh one read asked for (``query_residency._BUILD_POLL_S``), so the reads that come while
#: that read waits on the record are answered without it (REQ-2404, design section 3).
OLD_S = 0.2
#: How often the background reader wakes: it re-reads the records of the entries being served old
#: every time, and of every entry read recently every :data:`EVERY_TICKS` times (once a second).
TICK_S = 0.1
EVERY_TICKS = 10
#: A replica a read asked about within this many seconds is one the reader keeps current. An org
#: environment with none costs nothing.
RECENT_S = 60.0


def _at(value: Any) -> float | None:
    return None if value is None else value.timestamp()


class ReplicaStateView:
    """One worker's replica facts, a table per org environment."""

    def __init__(self) -> None:
        self._guard = threading.Lock()
        self._tables: dict[_Scope, Any] = {}
        self._locks: dict[_Scoped, CrossLoopLock] = {}
        self._awaited: dict[_Scoped, str] = {}

    def _table(self, org_id: str | None) -> Any:
        """The table of ``org_id`` in the environment bound to this context."""
        scope = (org_id, current_env.get())
        table = self._tables.get(scope)
        if table is None:
            with self._guard:
                table = self._tables.setdefault(scope, _facts.Table())
        return table

    def scopes(self) -> list[tuple[_Scope, Any]]:
        """Every org environment this worker holds facts of, with its table."""
        with self._guard:
            return list(self._tables.items())

    def known(self, org_id: str | None, key: ReplicaKey) -> tuple[bool, ReplicaRecord | None]:
        """``(True, record)`` when this process has read the replica's record (None: it has no
        row), ``(False, None)`` when it never has."""
        held = self._table(org_id).known(key)
        return (False, None) if held is None else (True, held[0])

    def age(self, org_id: str | None, key: ReplicaKey) -> float | None:
        """Seconds since this process last read the replica's record; None when it never has."""
        held = self._table(org_id).known(key)
        return None if held is None else time.monotonic() - held[1]

    def judge(
        self,
        org_id: str | None,
        key: ReplicaKey,
        rule: Any,
        *,
        protected: bool,
        store: str,
        now: float,
    ) -> tuple[int, ReplicaRecord | None]:
        """The table's verdict on a read of ``key`` at ``now`` by an engine reading the store
        ``store`` (``freshness.FRESH``, ``OLD``, ``OLD_WARNED`` or ``PYTHON``), and the record it
        was judged on."""
        return self._table(org_id).judge(key, rule, protected=protected, store=store, now=now)

    def read(
        self,
        org_id: str | None,
        key: ReplicaKey,
        record: ReplicaRecord | None,
        *,
        by_read: bool = True,
        old: tuple[float, bool] | None = None,
    ) -> None:
        """What the control plane just returned for this replica, published whole with its facts.
        ``by_read``: a read asked for it (False: the
        background reader, which does not make the replica one read recently). ``old``: the
        permission (until, warn) published with it; none ends any held.

        A new generation of it (a build completed, or its probe found the source unchanged,
        since the copy held) ends the reads kept under the one before (REQ-2404): their records
        say when it was built, and their freshness is reckoned from then."""
        before = self._table(org_id).publish(
            key,
            record,
            completed_at=_at(record.completed_at) if record is not None else None,
            current_at=_at(record.current_at) if record is not None else None,
            built_store=record.built_store if record is not None else None,
            fits=self.serves(org_id, key, record),
            failed=record is not None and record.build_state == FAILED,
            read_at=time.monotonic(),
            judged_at=time.time() if by_read else None,
            old_until=None if old is None else old[0],
            old_warn=False if old is None else old[1],
        )
        if before is not None and _generation(before[0]) != _generation(record):
            model_epochs.moved()

    def grant_old(self, org_id: str | None, key: ReplicaKey, *, warn: bool, now: float) -> None:
        """Python answered a read of ``key`` from its old copy, with its refresh asked for (and,
        when ``warn``, its last build failed): reads in the next :data:`OLD_S` do the same
        without asking Python."""
        self._table(org_id).grant_old(key, until=now + OLD_S, warn=warn)

    def await_definition(self, org_id: str | None, key: ReplicaKey, wanted: str | None) -> None:
        """Convergence found that the standing replica cannot answer the model any more (a
        column was added or retyped): until a build of the definition ``wanted`` completes, a
        read treats the table as having no replica. None: the standing replica serves."""
        with self._guard:
            if wanted is None:
                moved = self._awaited.pop((org_id, key), None) is not None
            else:
                moved = self._awaited.get((org_id, key)) != wanted
                self._awaited[(org_id, key)] = wanted
            tables = [t for (org, _env), t in self._tables.items() if org == org_id]
        if moved:
            # What the facts say of whether the copy fits the model was published before: the
            # next read of the replica reads its record again.
            for table in tables:
                table.forget(key)
            model_epochs.moved()  # REQ-2404: a kept read of the replica decided it serves

    def serves(self, org_id: str | None, key: ReplicaKey, record: ReplicaRecord | None) -> bool:
        """Whether the replica ``record`` describes can answer the model this process has
        loaded: it is not waiting for a definition, or the record is of that definition."""
        with self._guard:
            wanted = self._awaited.get((org_id, key))
        return wanted is None or (record is not None and record.definition_hash == wanted)

    def forget(self, org_id: str | None) -> None:
        """Drop every entry held for ``org_id`` (REQ-826), in each of its environments: the
        replica-state stamp moved — a busy table was promoted or demoted, or a promoted table's
        first replica completed — so the next read of each replica re-reads its record rather
        than trust a copy taken before."""
        for (org, _env), table in self.scopes():
            if org == org_id:
                table.clear()

    def lock(self, org_id: str | None, key: ReplicaKey) -> CrossLoopLock:
        """The lock one replica's re-read and build request are made under, across the request
        threads of this process."""
        with self._guard:
            return self._locks.setdefault((org_id, key), CrossLoopLock())

    async def reread(self, state: Any, *, everything: bool) -> None:
        """One pass of the background reader: in each org environment, one statement re-reads the
        records of the replicas read in the last :data:`RECENT_S` (``everything``), or of those
        among them being served old, and publishes them. A permission to serve an old copy is
        extended while its record says the copy still may answer (:func:`_still_old`); otherwise
        it lapses with the publish."""
        for (org_id, env), table in self.scopes():
            now = time.time()
            since = now - RECENT_S
            keys = [
                tuple(k)
                for k in (table.recent(since) if everything else table.served_old(since, now))
            ]
            if not keys:
                continue
            # Bound as the reads that published them were: an org environment, or none.
            tokens = current_org.set(org_id), current_env.set(env)
            try:
                await self._reread(state, org_id, table, keys)
            except (OSError, TimeoutError, OperationalError, InterfaceError) as e:
                # Design section 4 (REQ-2404): with the control plane unreachable the entries keep
                # their last facts; timed ones expire to Python, which fails as it does without
                # the reader, and permissions lapse. Said, and tried again on the next pass.
                log.warning(
                    "re-reading replica records of org %s (%s): control plane unreachable: %s",
                    org_id,
                    env,
                    e,
                )
            finally:
                current_env.reset(tokens[1])
                current_org.reset(tokens[0])

    async def _reread(self, state: Any, org_id: str | None, table: Any, keys: list) -> None:
        from provisa.federation import replica_builds, replica_state

        store = replica_builds.store_identity(state)
        async with state.tenant_db.acquire() as conn:
            records = await replica_state.read_many(conn, keys)
        now = time.time()
        for key in keys:
            held = table.known(key)
            if held is None:
                continue  # dropped since it was listed: the next read reads it
            record = records.get(key)
            old = table.old(key)
            # A permission that has lapsed stays lapsed: a read gives the next one.
            kept = (
                old is not None
                and now < old[0]
                and _still_old(org_id, key, held[0], record, store, warn=old[1], view=self)
            )
            self.read(
                org_id,
                key,
                record,
                by_read=False,
                old=(now + OLD_S, old[1]) if kept and old is not None else None,
            )


def _still_old(
    org_id: str | None,
    key: ReplicaKey,
    before: ReplicaRecord | None,
    record: ReplicaRecord | None,
    store: str,
    *,
    warn: bool,
    view: ReplicaStateView,
) -> bool:
    """Whether the old copy a permission was given for may still answer, by the record just read
    (``query_residency``'s rules for it, REQ-860): no build has completed since, the copy is in
    this engine's store and fits the model, and either its refresh is still asked for and has not
    failed, or (``warn``) its last build failed and left the copy as it was."""
    if record is None or _generation(before) != _generation(record):
        return False
    if not record.exists_in(store) or not view.serves(org_id, key, record):
        return False
    if warn:
        return record.last_error is not None and not record.written_in_place
    return record.last_error is None and record.build_state in (REQUESTED, BUILDING)


def _generation(record: ReplicaRecord | None) -> tuple[Any, ...]:
    """What a read of the replica is answered from and reckons its freshness by: the build that
    made the copy, where it is, and when the copy was last found current."""
    if record is None:
        return ()
    return (record.completed_at, record.built_store, record.current_at)


_ATTR = "_req_1915_replica_state_view"


def view_for(state: Any) -> ReplicaStateView:
    """The view bound to this ``state`` instance, created on first use — per instance, never a
    module-global, so two unrelated states (two tests, two processes) share nothing."""
    view = getattr(state, _ATTR, None)
    if view is None:
        view = ReplicaStateView()
        setattr(state, _ATTR, view)
    return view


async def keep(state: Any) -> None:
    """This worker's background reader of the replica records it has read recently
    (:meth:`ReplicaStateView.reread`). Runs until the worker stops; cancelling it lets every
    permission to serve an old copy lapse within :data:`OLD_S`."""
    view = view_for(state)
    tick = 0
    while True:
        await asyncio.sleep(TICK_S)
        tick += 1
        await view.reread(state, everything=tick % EVERY_TICKS == 0)
