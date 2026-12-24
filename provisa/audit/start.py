# Copyright (c) 2026 Kenneth Stott
# Canary: 27e5f0b3-6c1a-4d87-b2f9-84d0a97c5e16
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The record that a statement started, committed before it runs (REQ-2410, Guaranteed).

A statement governed at Guaranteed carries a :class:`Start`. Every terminal commits it before the
statement is sent anywhere (:func:`commit_start`, which ``pgwire._pipeline.require_governed_plan``
calls): the request waits for that commit, and a statement whose start cannot be committed is
refused with :class:`AuditUnavailable`. Its outcome follows as a ``query_audit_log`` row of the
same id, handed to the audit writer without waiting.

One thread a record store commits the starts (:class:`StartLane`), so an org whose store is stuck
holds up its own statements only. It takes every start waiting when it is free, so requests that
arrive during one commit share the next. The commit runs on that thread, not on a request's: it
serves many requests, and none of their deadlines may end it.

Requests do not pile up behind a store that is down. The first commit to fail, or to take longer
than ``COMMIT_S``, refuses everything waiting; from then on a statement is refused at once. The
thread itself asks the store every ``PROBE_S``, with an insert of no row, whether it answers, until
it does or its org has been deleted.

A statement that gives up waiting leaves no start, or, where the store was already saving it, one
whose outcome is the refusal.
"""

# Requirements: REQ-2410

from __future__ import annotations

import asyncio
import contextvars
import hashlib
import logging
import queue
import threading
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from provisa.audit.level import LEVEL_SETTING, guaranteed
from provisa.audit.store_call import store_call
from provisa.core import request_deadline
from provisa.core.read_refusal import ReadRefused

if TYPE_CHECKING:
    from provisa.audit.pipeline import PendingAudit
    from provisa.audit.writer import AuditRecord
    from provisa.core.connection_loop import LongLived

log = logging.getLogger(__name__)

#: How long one commit of starts may take before the store counts as down.
COMMIT_S = 5.0
#: How often a store that is down is asked whether it answers.
PROBE_S = 1.0
#: How often a store that stays down is reported again.
SAY_S = 60.0
#: Starts one commit carries.
BATCH_SIZE = 1_000
# How often a lane with nothing to commit looks whether its thread has been cancelled.
_IDLE_S = 1.0
# How long a store's thread stays with nothing to commit; the next start begins another.
_STAY_S = 60.0


class AuditUnavailable(ReadRefused):
    """The record that a statement started could not be committed, so the statement was not run."""

    code = "query.audit_unavailable"

    def __init__(self) -> None:
        super().__init__(
            "the statement was not run: its audit record could not be saved, and this deployment "
            f"runs no statement without one ({LEVEL_SETTING} is guaranteed). Try again shortly"
        )
        self.params = {"setting": LEVEL_SETTING}


class Start:
    """One statement's start: not committed, committed under :attr:`id`, or refused."""

    __slots__ = (
        "_answered",
        "_outcome",
        "_refusal",
        "_row",
        "_taken",
        "_turn",
        "id",
        "record_db",
        "refused",
        "row",
    )

    def __init__(
        self,
        record_db: Any,
        row: Callable[[], dict[str, Any]],
        refusal: "Callable[[], AuditRecord]",
    ) -> None:
        self.record_db = record_db
        self._row = row
        # The record of this statement refused, made on the request's thread.
        self._refusal = refusal
        self.row: dict[str, Any] = {}
        self.id: int | None = None
        self.refused = False
        # Who has it: the lane takes it to save it, the request may give it up. One at a time.
        self._turn = threading.Lock()
        self._taken = False
        self._outcome: "AuditRecord | None" = None
        # Released by the lane once it has answered. A lock, not an Event: releasing one never
        # waits, wherever a deadline interrupts the request that waits on it.
        self._answered = threading.Lock()
        self._answered.acquire()

    def take(self) -> bool:
        """The lane's, before it saves this start: False when its statement gave up already, and
        nothing of it is saved."""
        with self._turn:
            self._taken = not self.refused
            return self._taken

    def answer(self, audit_id: int | None) -> "AuditRecord | None":
        """The lane's: committed as ``audit_id``, or (None) refused. The outcome to record when it
        was committed for a statement that gave up meanwhile."""
        with self._turn:
            outcome = self._outcome
            if audit_id is None:
                self.refused = True
            elif not self.refused:
                self.id = audit_id
        self._answered.release()
        if audit_id is None or outcome is None:
            return None
        return replace(outcome, start_id=audit_id)

    def wait(self, seconds: float) -> bool:
        """Whether the lane answered within ``seconds`` and the request's own deadline. Called in
        the request's shield; a request ended early leaves by its deadline's own error."""
        left = request_deadline.remaining()
        most = seconds if left is None else min(seconds, max(left, 0.0))
        return request_deadline.take_turn(self._answered, most)

    def give_up(self) -> "AuditRecord | None":
        """The statement will not run. The outcome to record when its start is committed already;
        one being committed has it from the lane (:meth:`answer`)."""
        outcome = self._refusal()
        with self._turn:
            committed, self.id = self.id, None
            if committed is None and self._taken and not self.refused:
                self._outcome = outcome
            self.refused = True
        return None if committed is None else replace(outcome, start_id=committed)

    def commit(self) -> None:
        """Commit this start and wait until it is, once; raise :class:`AuditUnavailable` when it
        cannot be."""
        if self.id is not None:
            return
        if self.refused:
            raise AuditUnavailable
        from provisa.audit.writer import store_refuses

        try:
            self.row = self._row()
        except Exception as exc:
            if not store_refuses(exc):
                raise
            self.refused = True
            log.error("audit start refused: %s: %s", type(exc).__name__, exc)
            raise AuditUnavailable from exc
        start_lane().commit(self)


def open_start(pending: "PendingAudit", state: Any = None) -> "PendingAudit":
    """``pending``, carrying its start to commit when the level is Guaranteed. What the start holds
    of the request's context (its org, the org's record store and key) is read here."""
    if not guaranteed():
        return pending
    if state is None:
        from provisa.api.app import state  # type: ignore[assignment]
    from provisa.audit.pipeline import build_audit_record
    from provisa.audit.query_log import qualified_table_names
    from provisa.audit.writer import RecordRefused
    from provisa.core import process_region
    from provisa.core.request_context import require_current_org
    from provisa.encryption.runtime import encryption_service
    from provisa.otel_compat import current_udf_correlation_id
    from provisa.security.redaction import redact_statement

    record_db = state.record_db
    if record_db is None:
        raise RuntimeError("a statement's start has no record database: no org runtime is bound")
    org_id = require_current_org()
    tables = state.tables
    encryption = encryption_service()
    region = process_region.region()
    trace_id = current_udf_correlation_id()
    started_at = datetime.now(timezone.utc)

    def row() -> dict[str, Any]:
        try:
            ids = pending.table_ids() if callable(pending.table_ids) else pending.table_ids
            names = qualified_table_names(list(ids), tables)
        except ValueError as exc:
            raise RecordRefused(str(exc)) from exc
        text = redact_statement(pending.query_text, org_id, pending.language)
        return {
            "tenant_id": org_id,
            "user_id": pending.user_id,
            "role_id": pending.role_id,
            "query_hash": hashlib.sha256(text.encode()).hexdigest(),
            "query_text_enc": encryption.encrypt(text.encode("utf-8")),
            "table_ids": list(ids),
            "table_names": names,
            "source": pending.surface,
            "region": region,
            "model_stamp": pending.model_stamp,
            "trace_id": trace_id,
            "started_at": started_at,
        }

    def refusal() -> "AuditRecord":
        return build_audit_record(pending, 503, state)

    pending.start = Start(record_db, row, refusal)
    return pending


def commit_start(pending: "PendingAudit | None") -> None:
    """Commit the start ``pending`` carries, if it carries one that is not committed yet. Called
    before a statement is sent to an engine or a source, and before a kept answer is given."""
    if pending is not None and pending.start is not None:
        pending.start.commit()


def begin_started(pending: "PendingAudit", state: Any = None) -> "PendingAudit":
    """``pending`` with its start committed, when the level is Guaranteed: for what runs at a
    terminal of its own (a command, an admin's engine SQL, a GraphQL request)."""
    commit_start(open_start(pending, state))
    return pending


async def _insert(record_db: Any, rows: list[dict[str, Any]]) -> list[int]:
    from provisa.audit.query_log import log_starts

    return await log_starts(record_db, rows)


async def _schema_exists(record_db: Any) -> bool:
    from provisa.audit.writer import schema_exists

    return await schema_exists(record_db)


@dataclass(eq=False)
class _Store:
    """One record store and the thread that commits its starts."""

    record_db: Any
    waiting: "queue.SimpleQueue[Start | None]" = field(default_factory=queue.SimpleQueue)
    down: bool = False
    # When it was last said that it is still down.
    said_at: float = 0.0
    # Its org or environment has been deleted, and that was said.
    gone: bool = False
    # Its thread takes no more starts.
    ended: bool = False
    thread: "LongLived | None" = None


class StartLane:
    """The threads that commit this process's starts, one a record store that has any."""

    def __init__(
        self,
        *,
        insert: Callable[[Any, list[dict[str, Any]]], Awaitable[list[int]]] = _insert,
        exists: Callable[[Any], Awaitable[bool]] = _schema_exists,
        commit_s: float = COMMIT_S,
        probe_s: float = PROBE_S,
    ) -> None:
        self._insert = insert
        self._exists = exists
        self._commit_s = commit_s
        self._probe_s = probe_s
        # By the id of its record store, which the entry holds, so no id is reused meanwhile.
        self._stores: dict[int, _Store] = {}
        # Held to find, add or take away a store, and to hand one a start: a thread that ends for
        # want of work leaves none behind.
        self._lock = threading.Lock()
        self._open = False
        self._stopping = threading.Event()

    # -- request side ---------------------------------------------------------------------------

    def commit(self, start: Start) -> None:
        from provisa.audit.writer import audit_writer

        shield = request_deadline.shielded()
        with shield.lock:
            shield.settle()
            if not self._hand(start):
                start.refused = True
                _count_refused()
                raise AuditUnavailable
            answered = False
            try:
                # Longer than the lane allows a commit, so this wait ends by itself only when the
                # lane is held up; the store then counts as down for the statements behind this
                # one too.
                answered = start.wait(self._commit_s + self._probe_s)
            finally:
                if not answered:
                    outcome = start.give_up()
                    if outcome is not None:
                        audit_writer().enqueue(outcome)
        if not answered:
            request_deadline.check()
            self._mark_down(start.record_db, "no answer")
        if start.id is None:
            _count_refused()
            raise AuditUnavailable

    def _hand(self, start: Start) -> bool:
        """Give ``start`` to its store's thread; False when the store is down."""
        with self._lock:
            store = self._store(start.record_db)
            if store.down:
                return False
            store.waiting.put(start)
            return True

    def _store(self, record_db: Any) -> _Store:
        """The entry of ``record_db``, its thread running. Called with the lock held."""
        from provisa.core.connection_loop import spawn_long_lived

        if not self.running():
            raise RuntimeError("audit starts are not being committed: the audit writer is stopped")
        store = self._stores.get(id(record_db))
        if store is None or store.ended:
            store = _Store(record_db)
            # An empty context: the thread carries no request's org, identity or deadline.
            store.thread = contextvars.Context().run(
                spawn_long_lived, self._run(store), name="audit-starts"
            )
            self._stores[id(record_db)] = store
        return store

    def down(self) -> bool:
        """Whether a record store is refusing starts now."""
        return any(store.down for store in list(self._stores.values()))

    def running(self) -> bool:
        return self._open and not self._stopping.is_set()

    def start(self) -> "StartLane":
        self._open = True
        return self

    def close(self, timeout: float) -> None:
        """Stop: what is waiting is refused."""
        ends = time.monotonic() + timeout
        with self._lock:
            self._stopping.set()
            stores = list(self._stores.values())
        for store in stores:
            store.waiting.put(None)
        for store in stores:
            left = max(ends - time.monotonic(), 0.0)
            if store.thread is not None and not store.thread.join(left):
                log.error("a thread committing audit starts did not finish within %.1fs", timeout)

    def _mark_down(self, record_db: Any, why: str) -> None:
        with request_deadline.holding(self._lock.acquire, self._lock.release):
            # A store known already is marked while the lane stops too.
            store = self._stores.get(id(record_db)) or self._store(record_db)
            was, store.down = store.down, True
        if not was:
            log.error(
                "ALERT: the audit store takes no record (%s): statements are refused until it does "
                "(%s is guaranteed)",
                why,
                LEVEL_SETTING,
            )

    # -- a store's thread -----------------------------------------------------------------------

    def _take(self, store: _Store) -> list[Start]:
        idle = min(self._probe_s, _IDLE_S) if store.down else _IDLE_S
        try:
            first = store.waiting.get(timeout=idle)
        except queue.Empty:
            return []
        batch = [] if first is None else [first]
        while len(batch) < BATCH_SIZE:
            try:
                more = store.waiting.get_nowait()
            except queue.Empty:
                break
            if more is not None:
                batch.append(more)
        return batch

    def _leave(self, store: _Store) -> bool:
        """Whether ``store`` has nothing for its thread to do, and is taken away."""
        with self._lock:
            if store.down or not store.waiting.empty():
                return False
            store.ended = True
            del self._stores[id(store.record_db)]
            return True

    async def _run(self, store: _Store) -> None:
        from opentelemetry.instrumentation.utils import suppress_instrumentation

        try:
            with suppress_instrumentation():  # REQ-1910: a shared commit is in no request's trace
                used = asked = time.monotonic()
                while not self._stopping.is_set():
                    batch = [start for start in self._take(store) if start.take()]
                    now = time.monotonic()
                    if batch:
                        await self._commit_group(store, batch)
                        used = asked = time.monotonic()
                    elif store.down and now - asked >= self._probe_s:
                        await self._probe(store)
                        used = asked = time.monotonic()
                    elif now - used >= _STAY_S and self._leave(store):
                        return
                    # A suspension point per pass, so a cancel of this task is delivered here.
                    await asyncio.sleep(0)
        finally:
            with self._lock:
                store.ended = True
            self._refuse_waiting(store)

    def _refuse_waiting(self, store: _Store) -> None:
        while not store.waiting.empty():
            start = store.waiting.get_nowait()
            if start is not None:
                start.answer(None)

    async def _probe(self, store: _Store) -> None:
        """Ask a store that is down for an insert of no row."""
        from provisa.audit.writer import refusal

        try:
            with store_call(self._commit_s, store.record_db):
                await self._insert(store.record_db, [])
        except Exception as exc:
            if not await self._is_gone(store, exc) and time.monotonic() - store.said_at >= SAY_S:
                store.said_at = time.monotonic()
                log.warning("the audit store still takes no record: %s", refusal(exc))
        else:
            self._answers(store)

    async def _is_gone(self, store: _Store, exc: Exception) -> bool:
        """Whether ``exc`` came of the org or environment of ``store`` having been deleted. Such a
        store is not down, and is asked no more; what still names it is refused."""
        from provisa.audit.writer import names_no_log, refusal

        if not names_no_log(exc):
            return False
        try:
            with store_call(self._commit_s, store.record_db):
                if await self._exists(store.record_db):
                    return False
        except Exception as failed:  # asked again with the next failure
            log.warning("whether an audit log still exists is not known: %s", refusal(failed))
            return False
        store.down = False
        if not store.gone:
            store.gone = True
            log.error(
                "the audit log in %s is gone: its organization or environment has been deleted. "
                "What is still asked of it is refused",
                store.record_db.search_path,
            )
        return True

    def _answers(self, store: _Store) -> None:
        if store.down:
            store.down = False
            log.warning("the audit store takes records again: statements run")

    async def _commit_group(self, store: _Store, group: list[Start]) -> None:
        from provisa.audit.writer import audit_writer, refusal, store_refuses

        try:
            with store_call(self._commit_s, store.record_db):
                ids = await self._insert(store.record_db, [start.row for start in group])
        except Exception as exc:
            if await self._is_gone(store, exc):
                self._refuse_waiting(store)
            elif store_refuses(exc):
                # The store works and refuses a value: the statement at fault alone is refused.
                if len(group) > 1:
                    half = len(group) // 2
                    await self._commit_group(store, group[:half])
                    await self._commit_group(store, group[half:])
                    return
                log.error("audit start refused by the store: %s", refusal(exc))
                self._answers(store)
            else:
                log.warning("audit starts not committed: %s", refusal(exc))
                self._mark_down(store.record_db, refusal(exc))
                # Those that wait for it are refused with them: none waits out a commit of its own.
                self._refuse_waiting(store)
            for start in group:
                start.answer(None)
            return
        except BaseException:
            for start in group:
                start.answer(None)
            raise
        self._answers(store)
        given_up = [start.answer(audit_id) for start, audit_id in zip(group, ids, strict=True)]
        for outcome in given_up:
            if outcome is not None:
                audit_writer().enqueue(outcome)


def _count_refused() -> None:
    from provisa.audit.alerts import count_refused

    count_refused()


_lane: StartLane | None = None


def open_lane() -> None:
    """Start this process's lane, or a fresh one when its thread has ended. Called with the audit
    writer's start."""
    global _lane
    if _lane is None or not _lane.running():
        _lane = StartLane().start()


def close_lane(timeout: float) -> None:
    global _lane
    lane, _lane = _lane, None
    if lane is not None:
        lane.close(timeout)


def forget_parents_lane() -> None:
    """A forked child has the parent's lane without its thread."""
    global _lane
    _lane = None


def start_lane() -> StartLane:
    lane = _lane
    if lane is None:
        raise RuntimeError(
            "audit starts are not being committed: start_audit_writer() is called at application "
            "startup"
        )
    return lane


def store_down() -> bool:
    """Whether this process is refusing statements because its audit store takes no record."""
    return _lane is not None and _lane.down()
