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
each replica's record last said, the record itself beside them, and whether the copy may be read
once it is past its freshness. A read takes its verdict from that table first, and so does the
compiled adapter, which asks nothing else.

The rule that makes a copy of the facts safe: it can only be OLDER than the truth. A build
completes, never un-completes, so a replica it says is fresh for a reader is at least that fresh.

A replica it says is past its freshness (REQ-860, REQ-2404 amended 2026-12-24):

- Its source gives no freshness guarantee: the read is answered from the copy it holds, at once.
  The table remembers that it was, and the background reader (:func:`keep`) takes that up at its
  next pass, off the request: it re-reads the record, which may have been rebuilt since, and asks
  for the refresh if none is coming. A burst of reads makes one request; one that fails is owed
  until it is made. A copy may be read so only while the reader runs (:attr:`ReplicaStateView.kept`):
  an old copy is never served with nobody to ask for its refresh.
- Its source gives the guarantee: the caller re-reads that ONE record, under the per-replica lock
  here, asks for the build and waits. So does a read of a copy that is missing or cannot answer
  the model, and any read in a process with no reader.
- Its source is a feed whose failed fetch refuses its reads (REQ-1661,
  ``query_residency.refuses_after_failure``): the caller re-reads the record too, since these
  facts may be older than a failure. It is answered from the copy, without waiting for the
  refresh, while the record says none has failed.

The facts are derived state: never written anywhere, and rebuilt by the reads themselves.
"""

# Requirements: REQ-1661, REQ-1915, REQ-1920, REQ-2404

from __future__ import annotations

import asyncio
import logging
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
from provisa.federation.replica_state import FAILED, IDLE, ReplicaKey, ReplicaRecord

log = logging.getLogger(__name__)

#: An org environment: the org and the environment bound (None: prod), as a request binds them.
_Scope = tuple[str | None, str | None]
_Scoped = tuple[str | None, ReplicaKey]

#: How often the background reader wakes: it re-reads the records of the replicas read past their
#: freshness since, and asks for their refresh, every time, and re-reads those of every replica
#: read recently every :data:`EVERY_TICKS` times (once a second).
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
#: The longest the reader waits for a control-plane connection. Past this the pool is busy with
#: requests: the pass is given up, and what it owed is the next one's.
CHECKOUT_WAIT_S = 0.2
#: The longest the reader holds a control-plane connection for one step of a pass (a statement that
#: re-reads up to :data:`READ_BATCH` records, or asks for the refresh of as many): the interval of the passes that re-read
#: every entry (:data:`TICK_S` times :data:`EVERY_TICKS`). A control plane that takes a statement
#: and then stalls holds the reader no longer; the pass fails as the control plane unreachable,
#: and the org environment waits (:data:`DOWN_FIRST_S`).
READ_S = TICK_S * EVERY_TICKS


@dataclass(frozen=True)
class _Declared:
    """What this process's model declares of a table served from a replica."""

    #: The registered source and table it was taken from, one object of each for each registry
    #: generation.
    source: Any
    table: Any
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
        #: Whether this worker's background reader runs (:func:`keep`).
        self.kept = False
        #: The replicas read past their freshness whose refresh has still to be asked for, each
        #: with the rule of a read it was past for. The background reader's alone.
        self._owed: dict[_Scope, dict[ReplicaKey, Any]] = {}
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
        read_at: float | None = None,
        if_seq: int | None = None,
    ) -> None:
        """What the control plane just returned for this replica, published whole with its facts.
        ``by_read``: a read asked for it (False: the
        background reader, which does not make the replica one read recently). ``read_at``:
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
            old=self._old(org_id, key, record),
            if_seq=if_seq,
        )
        if fits and not self.serves(org_id, key, record):
            # Convergence or a read may have found so since it was judged above, and forgotten
            # the entry before this one took its place (:meth:`await_definition`,
            # :meth:`model_declares`): the adapter, which reads ``fits`` alone, is never left
            # one that says otherwise.
            table.forget(key)

    def _old(
        self, org_id: str | None, key: ReplicaKey, record: ReplicaRecord | None
    ) -> bool | None:
        """Whether the copy ``record`` describes may be read once it is past its freshness, its
        refresh asked for after the answer (REQ-860, REQ-2404 amended 2026-12-24): None when not,
        else whether the answer warns that its last refresh failed. Not while nobody would ask
        (:attr:`kept`), nor of a source with the freshness guarantee; nor of a feed whose failures
        refuse its reads (REQ-1661): the facts may be older than its failure, so each read past
        its freshness goes by the record itself; and after a refresh that failed, not of a copy
        that refresh wrote to (``written_in_place``: a copy of two builds is never served). That
        there is a copy, in the reader's store and fitting the model, is the verdict's to judge."""
        from provisa.federation.query_residency import refuses_after_failure

        with self._guard:
            declared = self._declared.get(((org_id, current_env.get()), key))
        if not self.kept or declared is None or declared.source.freshness_gate or record is None:
            return None
        if refuses_after_failure(declared.source):
            return None
        if record.last_error is None:
            return False
        return None if record.written_in_place else True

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
        source: Any,
        table: Any,
        *,
        platform: str | None,
        stamp: int | None,
    ) -> None:
        """The model a read of ``key`` runs under, at ``stamp``, registers ``table`` of ``source`` for it, on an
        engine of the dialect ``platform``. Every read says so before it judges the replica, so a
        worker that only answers queries, where no convergence runs, judges the copy by its own
        model too. An entry whose copy does not fit any more is dropped at once: the adapter reads
        what the entry says, and asks Python when there is none."""
        scope = (org_id, current_env.get())
        held = self._declared.get((scope, key))
        if (
            held is not None
            and held.source is source
            and held.table is table
            and held.platform == platform
            and held.stamp == stamp
        ):
            return
        from provisa.federation.residency import declared_columns

        declared = _Declared(source, table, platform, stamp, declared_columns(table, platform))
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
        """One pass of the background reader: in each org environment, the records of the replicas
        read past their freshness since the last pass, and (``everything``) of those read in the
        last :data:`RECENT_S`, are re-read in one statement and published, and the refresh of
        those still past it is asked for. An org environment none of whose replicas was read in
        the last :data:`RECENT_S`, and that owes no request, is dropped, and so is one whose
        runtime this process no longer holds: a read there builds its table again."""
        for scope, table in self.scopes():
            org_id, env = scope
            owed = self._owe(scope, table)
            recent = table.recent(time.time() - RECENT_S) if everything else []
            keys = list(dict.fromkeys([*owed, *(tuple(k) for k in recent)]))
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
                await self._reread(state, org_id, table, keys, owed)
            except RuntimeNotBuilt as gone:
                left_to_the_next_runtime(gone, "re-reading replica records")
                self._drop(scope, table)
                self._owed.pop(scope, None)
                continue
            except Exception as e:  # noqa: BLE001 — design section 4 (REQ-2404), said below
                # The entries of this org environment keep their last facts, and what it owes is
                # owed still. The other org environments are re-read as before. Said once per cause,
                # tried again after a wait that doubles while it lasts, said again when it re-reads.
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
        records from now on, so a kept read that holds it is Python's (``Table.retire``). A read
        answered from an old copy just before is owed its request: a new table stands for it."""
        with self._guard:
            if self._tables.get(scope) is table:
                del self._tables[scope]
                table.retire()
                if self._owe(scope, table):
                    self._tables[scope] = _facts.Table()
                else:
                    del self._owed[scope]
            self._down.pop(scope, None)

    def _owe(self, scope: _Scope, table: Any) -> dict[ReplicaKey, Any]:
        """What ``scope`` owes a request for, with what its table was read past since."""
        owed = self._owed.setdefault(scope, {})
        owed.update((tuple(key), rule) for key, rule in table.take_past())
        return owed

    async def _reread(
        self,
        state: Any,
        org_id: str | None,
        table: Any,
        keys: list[ReplicaKey],
        owed: dict[ReplicaKey, Any],
    ) -> None:
        """Re-read the records of ``keys`` (those owed a request first) and publish them, a
        statement's worth at a time, asking for the refresh of the owed ones among them before the
        next: however many there are, what is done of a pass that fails is done. ``owed`` loses
        each key once its request is made, or its record says that none is needed."""
        from provisa.federation import replica_builds

        made = False
        try:
            for at in range(0, len(keys), READ_BATCH):
                batch = keys[at : at + READ_BATCH]
                records = await self._publish_reread(state, org_id, table, batch)
                asked = [key for key in batch if key in owed]
                due = [k for k in asked if self._due(org_id, k, records.get(k), owed[k])]
                if due:
                    made |= await self._ask(state, due)
                for key in asked:
                    del owed[key]
        finally:
            if made:
                replica_builds.kick(org_id)

    async def _publish_reread(
        self, state: Any, org_id: str | None, table: Any, keys: list[ReplicaKey]
    ) -> dict[ReplicaKey, ReplicaRecord]:
        """The records of ``keys`` as one statement reads them now, published."""
        # What each entry held before the records were read: a read that publishes one after this
        # read a newer record, and the reader leaves it (below).
        before = {key: table.known(key) for key in keys}
        asked_at = time.monotonic()
        with request_deadline.within(READ_S), checkout_wait(CHECKOUT_WAIT_S):
            async with state.tenant_db.acquire() as conn:
                records = await replica_state.read_many(conn, keys)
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
                # Only in place of the entry listed: a read that published without the replica's
                # lock (a read waiting on a build) since the check above read a newer record.
                self.read(
                    org_id,
                    key,
                    records.get(key),
                    by_read=False,
                    read_at=asked_at,
                    if_seq=held[2],
                )
        return records

    def _due(
        self, org_id: str | None, key: ReplicaKey, record: ReplicaRecord | None, rule: Any
    ) -> bool:
        """Whether a read past its freshness by ``rule`` has its refresh asked for, by the record
        re-read since. Not when one is requested or running, or has completed since; not in the
        retry wait of a failed one, whose retry the build runner makes when it is due; and never of
        a table that never expires (REQ-2031), whose builds are the model's to ask for."""
        from provisa.federation.role_ttl import never_expires

        with self._guard:
            declared = self._declared[((org_id, current_env.get()), key)]
        if record is None or never_expires(declared.table, declared.source):
            return False
        now = time.time()
        if record.build_state == FAILED:
            if record.failed_at is None:
                return True  # request_build retries it at once too
            policy = replica_state.retry_policy()  # the module's: the settings are live
            due_at = policy.next_attempt_at(record.failed_at, record.failed_attempts)
            return due_at.timestamp() <= now
        return record.build_state == IDLE and not rule.allows(_at(record.current_at), now=now)

    @staticmethod
    async def _ask(state: Any, keys: list[ReplicaKey]) -> bool:
        """Ask for the refresh of ``keys``, as the read that waits for one does. True when this
        made a request."""
        with request_deadline.within(READ_S), checkout_wait(CHECKOUT_WAIT_S):
            async with state.tenant_db.acquire() as conn:
                made = await replica_state.request_refreshes(
                    conn, keys, retry=replica_state.retry_policy()
                )
        return made > 0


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
    (:meth:`ReplicaStateView.reread`), which asks for the refresh of those read past their
    freshness. Runs until the worker stops; from then on every read is Python's until it has read
    the record itself, and no copy is served past its freshness without Python asking first."""
    view = view_for(state)
    view.kept = True
    try:
        await _keep(view, state)
    finally:
        view.kept = False
        for _scope, table in view.scopes():
            table.clear()


async def _keep(view: ReplicaStateView, state: Any) -> None:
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
