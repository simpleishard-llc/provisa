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
import math
import threading
import time
from dataclasses import dataclass
from typing import Any

from sqlalchemy.exc import InterfaceError, OperationalError

from provisa._encoders import freshness as _facts
from provisa.core import model_epochs, request_deadline
from provisa.core.connection_loop import CrossLoopLock
from provisa.core.database import PoolBusy, checkout_wait
from provisa.core.request_context import current_env, current_org
from provisa.core.runtime_gone import RuntimeNotBuilt, left_to_the_next_runtime
from provisa.federation import replica_state
from provisa.federation.replica_state import (
    BUILDING,
    FAILED,
    IDLE,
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
#: environment with none costs nothing, and its table is dropped.
RECENT_S = 60.0
#: The most replica keys one re-read statement names: more are read in several statements.
READ_BATCH = 200
#: While the control plane is unreachable, an org environment's re-reads wait this long after a
#: failed one, doubling up to :data:`DOWN_MAX_S`, instead of trying every :data:`TICK_S`.
DOWN_FIRST_S = 0.5
DOWN_MAX_S = 5.0
#: The longest the reader waits for a control-plane connection. A pass that waits longer than a
#: permission lasts extends none of them: past this, the pool is busy and the pass is given up.
CHECKOUT_WAIT_S = OLD_S
#: The longest a pass's control-plane statements may run: the interval of the passes that re-read
#: every entry (:data:`TICK_S` times :data:`EVERY_TICKS`). A control plane that takes a statement
#: and then stalls holds the reader no longer; the pass fails as the control plane unreachable,
#: and the org environment waits (:data:`DOWN_FIRST_S`). Not :data:`OLD_S`: a pass of many keys on
#: a slow, working control plane still re-reads the facts reads are judged on.
READ_S = TICK_S * EVERY_TICKS

#: A permission as published with a record: (until, warn, the build state it was given on).
_Old = tuple[float, bool, str]


@dataclass(frozen=True)
class _Declared:
    """What this process's model declares of a table served from a replica."""

    table: Any  #: the registered table it was taken from, one object for each registry generation
    platform: str | None
    stamp: int | None  #: the stamp of the model
    #: The columns a build would land now; None while one has no resolved type.
    columns: list[tuple[str, str]] | None


def _at(value: Any) -> float | None:
    return None if value is None else value.timestamp()


class ReplicaStateView:
    """One worker's replica facts, a table per org environment."""

    def __init__(self) -> None:
        self._guard = threading.Lock()
        self._tables: dict[_Scope, Any] = {}
        self._locks: dict[_Scoped, CrossLoopLock] = {}
        self._awaited: dict[_Scoped, str] = {}
        #: What the model of each org environment declares of each replica read here. Kept when
        #: the environment's table is dropped: a read under way there still judges by it.
        self._declared: dict[tuple[_Scope, ReplicaKey], _Declared] = {}
        #: Org environments whose re-read failed: when to try again (``time.monotonic()``), how
        #: long it waited last, and the cause last said.
        self._down: dict[_Scope, tuple[float, float, str]] = {}

    def facts(self, org_id: str | None) -> Any:
        """The table a read kept for the compiled adapter is judged by on each request
        (``http_graphql.Field``, REQ-2404): that of ``org_id`` in the environment bound to this
        context. Retired when it is dropped (:meth:`_drop`), which has Python keep the read again."""
        return self._table(org_id)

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
        was judged on.

        Whether the copy fits the model is judged here, at the read, as the read judged it before
        the facts answered it: the ``fits`` published with the record was true when it was read,
        and convergence, or a read, may have found since that the copy cannot answer the model
        (:meth:`await_definition`, :meth:`model_declares`). A copy that does not fit is Python's to
        decide."""
        verdict, record = self._table(org_id).judge(
            key, rule, protected=protected, store=store, now=now
        )
        if verdict != _facts.PYTHON and not self.serves(org_id, key, record):
            return _facts.PYTHON, record
        return verdict, record

    def read(
        self,
        org_id: str | None,
        key: ReplicaKey,
        record: ReplicaRecord | None,
        *,
        by_read: bool = True,
        old: _Old | None = None,
        read_at: float | None = None,
        if_seq: int | None = None,
    ) -> None:
        """What the control plane just returned for this replica, published whole with its facts.
        ``by_read``: a read asked for it (False: the
        background reader, which does not make the replica one read recently). ``old``: the
        permission (until, warn, build state) published with it; none ends any held. ``read_at``:
        when the record was read (``time.monotonic()``); None: now. ``if_seq``: publish only in
        place of the entry that publish put in place (the third item of ``Table.known``), as the
        background reader listed it; a record published since by a read is newer than the
        reader's, and stays (None: whatever is held).

        A new generation (a build completed, or its probe found the source unchanged) ends no kept
        read: the compiled adapter judges each request by these facts, and records what they say
        the copy was built (REQ-2404, amended 2026-12-14)."""
        table, fits = self._table(org_id), self.serves(org_id, key, record)
        table.publish(
            key,
            record,
            completed_at=_at(record.completed_at) if record is not None else None,
            current_at=_at(record.current_at) if record is not None else None,
            built_store=record.built_store if record is not None else None,
            fits=fits,
            failed=record is not None and record.build_state == FAILED,
            read_at=time.monotonic() if read_at is None else read_at,
            judged_at=time.time() if by_read else None,
            old_until=None if old is None else old[0],
            old_warn=False if old is None else old[1],
            old_state=None if old is None else old[2],
            if_seq=if_seq,
        )
        if fits and not self.serves(org_id, key, record):
            # Convergence or a read may have found so since it was judged above, and forgotten
            # the entry before this one took its place (:meth:`await_definition`,
            # :meth:`model_declares`): the adapter, which reads ``fits`` alone, is never left
            # one that says otherwise.
            table.forget(key)

    def grant_old_on(
        self,
        org_id: str | None,
        key: ReplicaKey,
        record: ReplicaRecord,
        *,
        warn: bool,
        now: float,
    ) -> None:
        """Python answered a read of ``key`` from its old copy by ``record``, with its refresh
        asked for (and, when ``warn``, its last build failed): reads in the :data:`OLD_S` after
        ``record`` was read do the same without asking Python. Given only while the entry held is
        the one of ``record``: a record another read or the background reader published since
        was never judged by this read, and gets no permission from it (the read goes on; the next
        one asks Python). Reckoned from when ``record`` was read, not from ``now``: a read that
        joined a record another read took moments before gives no longer a permission than that
        read could have."""
        table = self._table(org_id)
        held = table.known(key)
        if held is None or held[0] is not record:
            return
        self._grant(table, key, held, warn=warn, now=now)

    @staticmethod
    def _grant(table: Any, key: ReplicaKey, held: tuple, *, warn: bool, now: float) -> None:
        """Grant onto the entry ``held`` (record, when it was read, the number of its publish)
        if its record allows the permission (:func:`_allows`), and only while that entry is the
        one held: the crate compares the number of its publish, under its lock. Not when it was
        read: a clock of coarse ticks gives two publishes one instant. A warned permission given
        on a failed build lasts no longer than the build's retry wait (:func:`_until`)."""
        record, read_at, seq = held
        if not _allows(record, warn=warn, now=now):
            return
        table.grant_old(
            key,
            seq=seq,
            until=_until(record, now - (time.monotonic() - read_at) + OLD_S),
            warn=warn,
            state=record.build_state,
        )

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
            model_epochs.moved()  # REQ-2404: a kept read is of the model the replica answered

    def model_declares(
        self,
        org_id: str | None,
        key: ReplicaKey,
        table: Any,
        *,
        platform: str | None,
        stamp: int | None,
    ) -> None:
        """The model a read of ``key`` runs under, at ``stamp``, registers ``table`` for it, on an
        engine of the dialect ``platform``. Every read says so before it judges the replica, so a
        worker that only answers queries, where no convergence runs, judges the copy by its own
        model too. An entry whose copy does not fit any more is dropped at once: the adapter reads
        what the entry says, and asks Python when there is none."""
        scope = (org_id, current_env.get())
        held = self._declared.get((scope, key))
        if (
            held is not None
            and held.table is table
            and held.platform == platform
            and held.stamp == stamp
        ):
            return
        from provisa.federation.residency import declared_columns

        declared = _Declared(table, platform, stamp, declared_columns(table, platform))
        with self._guard:
            self._declared[(scope, key)] = declared
        facts = self._table(org_id)
        entry = facts.known(key)
        if entry is not None and not self.serves(org_id, key, entry[0]):
            facts.forget(key)

    def serves(self, org_id: str | None, key: ReplicaKey, record: ReplicaRecord | None) -> bool:
        """Whether the replica ``record`` describes can answer the model this process has
        loaded: it is not waiting for a definition, or the record is of that definition; and it
        has the columns the model declares (:func:`_answers`)."""
        with self._guard:
            wanted = self._awaited.get((org_id, key))
            declared = self._declared.get(((org_id, current_env.get()), key))
        if wanted is not None and (record is None or record.definition_hash != wanted):
            return False
        return record is None or declared is None or _answers(record, declared)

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
        it lapses with the publish. An org environment none of whose replicas was read in the
        last :data:`RECENT_S` is dropped, and so is one whose runtime this process no longer
        holds: a read there builds its table again."""
        for scope, table in self.scopes():
            org_id, env = scope
            now = time.time()
            since = now - RECENT_S
            keys = [
                tuple(k)
                for k in (table.recent(since) if everything else table.served_old(since, now))
            ]
            if not keys:
                if everything:
                    self._drop(scope, table)
                continue
            down = self._down.get(scope)
            if down is not None and time.monotonic() < down[0]:
                continue
            # Bound as the reads that published them were: an org environment, or none.
            tokens = current_org.set(org_id), current_env.set(env)
            try:
                await self._reread(state, org_id, table, keys)
            except RuntimeNotBuilt as gone:
                left_to_the_next_runtime(gone, "re-reading replica records")
                self._drop(scope, table)
                continue
            except Exception as e:  # noqa: BLE001 — design section 4 (REQ-2404), said below
                # The entries of this org environment keep their last facts: timed ones expire to
                # Python, which fails as it does without the reader, and permissions lapse. The
                # other org environments are re-read as before. Said once per cause, tried again
                # after a wait that doubles while it lasts, said again when it re-reads.
                self._failed(scope, down, e)
                continue
            finally:
                current_env.reset(tokens[1])
                current_org.reset(tokens[0])
            if self._down.pop(scope, None) is not None:
                log.info(
                    "re-reading replica records of org %s (%s): the control plane answers",
                    org_id,
                    env,
                )

    def _failed(self, scope: _Scope, down: tuple[float, float, str] | None, e: Exception) -> None:
        """An org environment's re-read failed with ``e``: wait before the next, and say why
        when the cause is new."""
        if isinstance(e, PoolBusy):
            cause = "control plane busy"
        elif isinstance(e, (OSError, TimeoutError, OperationalError, InterfaceError)):
            cause = "control plane unreachable"
        else:
            cause = f"failed ({type(e).__qualname__})"
        waited = DOWN_FIRST_S if down is None else min(down[1] * 2, DOWN_MAX_S)
        self._down[scope] = (time.monotonic() + waited, waited, cause)
        if down is None or down[2] != cause:
            log.warning(
                "re-reading replica records of org %s (%s): %s: %s; tried again while it lasts, "
                "said again when it re-reads",
                scope[0],
                scope[1],
                cause,
                e,
                exc_info=cause.startswith("failed"),
            )

    def _drop(self, scope: _Scope, table: Any) -> None:
        """Drop the table of ``scope`` if it is still the one held for it. Nobody re-reads its
        records from now on, so a kept read that holds it is Python's (``Table.retire``)."""
        with self._guard:
            if self._tables.get(scope) is table:
                del self._tables[scope]
                table.retire()
            self._down.pop(scope, None)

    async def _reread(self, state: Any, org_id: str | None, table: Any, keys: list) -> None:
        from provisa.federation import replica_builds

        store = replica_builds.store_identity(state)
        # What each entry held before the records were read: a read that publishes one after this
        # read a newer record, and the reader leaves it (below).
        before = {key: table.known(key) for key in keys}
        asked_wall, asked_at = time.time(), time.monotonic()
        records: dict = {}
        with request_deadline.within(READ_S), checkout_wait(CHECKOUT_WAIT_S):
            async with state.tenant_db.acquire() as conn:
                for at in range(0, len(keys), READ_BATCH):
                    records.update(await replica_state.read_many(conn, keys[at : at + READ_BATCH]))
        for key in keys:
            held = before[key]
            if held is None:
                continue  # dropped since it was listed: the next read reads it
            lock = self.lock(org_id, key)
            if lock.locked():
                continue  # a read is re-reading it now, and publishes what it reads
            async with lock:
                now_held = table.known(key)
                if now_held is None or now_held[2] != held[2]:
                    continue  # dropped, or published from a later read, since it was listed
                record = records.get(key)
                old = table.old(key)
                # A permission that has lapsed stays lapsed: a read gives the next one.
                now = time.time()
                kept = (
                    old is not None
                    and now < old[0]
                    and _still_old(
                        org_id,
                        key,
                        held[0],
                        record,
                        store,
                        warn=old[1],
                        since=old[2],
                        now=now,
                        view=self,
                    )
                )
                # Only in place of the entry listed: a read that published without the replica's
                # lock (a read waiting on a build) since the check above read a newer record.
                self.read(
                    org_id,
                    key,
                    record,
                    by_read=False,
                    old=(
                        (_until(record, asked_wall + OLD_S), old[1], old[2])
                        if kept and old is not None
                        else None
                    ),
                    read_at=asked_at,
                    if_seq=held[2],
                )


def _answers(record: ReplicaRecord, declared: _Declared) -> bool:
    """Whether the copy ``record`` describes can answer what the model ``declared`` is of asks of
    it, by the rule convergence keeps (``replica_converge.still_answers``). A table with a column of
    no resolved type is not judged, as convergence does not judge it, and one that declares no
    column asks nothing of its copy.

    A copy built for a newer model than this process has loaded is not judged by the older one: a
    build could make no other, so to refuse it would ask for builds until this process loads that
    model (the guard convergence retires a replica under). Only of a record with no build asked
    for, running or failed: the stamp is written when a build is asked for, and until it completes
    the columns are still those of the copy before, which any model may find wanting."""
    from provisa.federation.replica_converge import still_answers

    if record.completed_at is None or not declared.columns:
        return True
    if (
        record.build_state == IDLE
        and record.model_stamp is not None
        and (declared.stamp is None or declared.stamp < record.model_stamp)
    ):
        return True
    return still_answers(record.built_columns, declared.columns)


def _still_old(
    org_id: str | None,
    key: ReplicaKey,
    before: ReplicaRecord | None,
    record: ReplicaRecord | None,
    store: str,
    *,
    warn: bool,
    since: str,
    now: float,
    view: ReplicaStateView,
) -> bool:
    """Whether the old copy a permission was given for may still answer, by the record just read
    (``query_residency``'s rules for it, REQ-860): no build has completed since, the copy is in
    this engine's store and fits the model, and the record allows the permission
    (:func:`_allows`, at ``now``); a warned one also only while the build state is ``since``, the
    one the permission was given on.

    A warned permission lapses when the build state moves: a failed build whose retry is now asked
    for or running is answered as the read answers it, which for a table read live while it builds
    (``replica_routing.live_while_building``) is live, not the old copy."""
    if record is None or _generation(before) != _generation(record):
        return False
    if not record.exists_in(store) or not view.serves(org_id, key, record):
        return False
    return _allows(record, warn=warn, now=now) and (not warn or record.build_state == since)


def _allows(record: ReplicaRecord | None, *, warn: bool, now: float) -> bool:
    """Whether ``record`` allows a permission to answer from the old copy at ``now``
    (REQ-860): warned, its last build failed and left the copy as it was (``written_in_place``: a
    copy of two builds is never served), and, while the build stands failed, its retry is not yet
    due (:func:`_until`); unwarned, its refresh is asked for or running and has not failed."""
    if record is None:
        return False
    if warn:
        return (
            record.last_error is not None
            and not record.written_in_place
            and now < _until(record, math.inf)
        )
    return record.last_error is None and record.build_state in (REQUESTED, BUILDING)


def _until(record: ReplicaRecord | None, until: float) -> float:
    """``until``, or the instant the retry of ``record``'s failed build is due if that is
    sooner. A read in the retry wait answers from the old copy with the warning; once the retry
    is due, the next read asks for it (``replica_state.request_build``) and is answered as the
    read of a refresh asked for, which for a table read live while it builds is live. So the
    permission a read in the wait gives, and the reader's extension of it, end with the wait."""
    if record is None or record.build_state != FAILED:
        return until
    if record.failed_at is None:
        # Due now: request_build retries a failed build with no failed_at at once
        # (replica_state.py, ``_t.failed_at.is_(None)`` in its retriable predicate).
        return -math.inf
    policy = replica_state.retry_policy()  # the module's: the settings are live
    due = policy.next_attempt_at(record.failed_at, record.failed_attempts).timestamp()
    return min(until, due)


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
    shield = request_deadline.shielded()
    tick = 0
    while True:
        await asyncio.sleep(TICK_S)
        tick += 1
        try:
            await view.reread(state, everything=tick % EVERY_TICKS == 0)
        except Exception:  # noqa: BLE001 — the reader outlives a pass that failed; it says so
            log.exception("replica-record re-read pass failed; it runs again")
        finally:
            # The pass's deadline (READ_S) is over: a raise that landed in the door of its scope's
            # exit leaves this thread inside none, as a worker thread is left after its job.
            with shield.lock:
                shield.settle()
                shield.quiesce()
