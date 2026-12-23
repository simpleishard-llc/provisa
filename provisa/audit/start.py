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

One thread a process commits the starts (:class:`StartLane`). It takes every start waiting when it
is free, so requests that arrive during one commit share the next. The commit runs on that thread,
not on a request's: it serves many requests, and none of their deadlines may end it.

Requests do not pile up behind a store that is down. The first commit to fail, or to take longer
than ``COMMIT_S``, refuses everything waiting; from then on a statement is refused at once, except
one every ``PROBE_S`` that is let through to try the store again.
"""

# Requirements: REQ-2410

from __future__ import annotations

import asyncio
import collections
import contextvars
import hashlib
import logging
import queue
import threading
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from provisa.audit.level import LEVEL_SETTING, guaranteed
from provisa.core import request_deadline
from provisa.core.read_refusal import ReadRefused

if TYPE_CHECKING:
    from provisa.audit.pipeline import PendingAudit
    from provisa.core.connection_loop import LongLived

log = logging.getLogger(__name__)

#: How long one commit of starts may take before the store counts as down.
COMMIT_S = 5.0
#: How often one statement is let through to a store that is down.
PROBE_S = 1.0
#: Starts one commit carries.
BATCH_SIZE = 1_000
# How often a lane with nothing to commit looks whether its thread has been cancelled.
_IDLE_S = 1.0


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

    __slots__ = ("_answered", "_row", "id", "record_db", "refused", "row")

    def __init__(self, record_db: Any, row: Callable[[], dict[str, Any]]) -> None:
        self.record_db = record_db
        self._row = row
        self.row: dict[str, Any] = {}
        self.id: int | None = None
        self.refused = False
        # Released by the lane once it has answered. A lock, not an Event: releasing one never
        # waits, wherever a deadline interrupts the request that waits on it.
        self._answered = threading.Lock()
        self._answered.acquire()

    def answer(self, audit_id: int | None) -> None:
        """The lane's: committed as ``audit_id``, or (None) refused."""
        if audit_id is None:
            self.refused = True
        else:
            self.id = audit_id
        self._answered.release()

    def wait(self, seconds: float) -> bool:
        """Whether the lane answered within ``seconds`` and the request's own deadline."""
        left = request_deadline.remaining()
        most = seconds if left is None else min(seconds, max(left, 0.0))
        shield = request_deadline.shielded()
        with shield.lock:
            shield.settle()
            answered = request_deadline.take_turn(self._answered, most)
        if not answered:
            self.refused = True
            request_deadline.check()
        return answered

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

    pending.start = Start(record_db, row)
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


@dataclass
class _Down:
    """A record store that did not take a commit."""

    record_db: Any
    probe_at: float
    # One item: a statement may be let through to try the store. Taken with pop(), which no other
    # thread can also do.
    probe: "collections.deque[bool]" = field(default_factory=lambda: collections.deque(maxlen=1))


class StartLane:
    """The one thread that commits this process's starts."""

    def __init__(
        self,
        *,
        insert: Callable[[Any, list[dict[str, Any]]], Awaitable[list[int]]] = _insert,
        commit_s: float = COMMIT_S,
        probe_s: float = PROBE_S,
    ) -> None:
        self._insert = insert
        self._commit_s = commit_s
        self._probe_s = probe_s
        self._waiting: "queue.SimpleQueue[Start | None]" = queue.SimpleQueue()
        self._down: dict[int, _Down] = {}
        self._stopping = threading.Event()
        self._thread: "LongLived | None" = None

    # -- request side ---------------------------------------------------------------------------

    def commit(self, start: Start) -> None:
        down = self._down.get(id(start.record_db))
        if down is not None:
            try:
                down.probe.pop()
            except IndexError:
                start.refused = True
                _count_refused()
                raise AuditUnavailable from None
        if not self.running():
            raise RuntimeError("audit starts are not being committed: the audit writer is stopped")
        self._waiting.put(start)
        # Longer than the lane allows a commit, so this wait ends by itself only when the lane is
        # held up; the store then counts as down for the statements behind this one too.
        if not start.wait(self._commit_s + self._probe_s):
            self._mark_down(start.record_db, "no answer")
        if start.id is None:
            _count_refused()
            raise AuditUnavailable

    def down(self) -> bool:
        """Whether a record store is refusing starts now."""
        return bool(self._down)

    def running(self) -> bool:
        return self._thread is not None and not self._thread.done() and not self._stopping.is_set()

    # -- lane side ------------------------------------------------------------------------------

    def start(self) -> "StartLane":
        from provisa.core.connection_loop import spawn_long_lived

        # An empty context: the lane carries no request's org, identity or deadline.
        self._thread = contextvars.Context().run(spawn_long_lived, self._run(), name="audit-starts")
        return self

    def close(self, timeout: float) -> None:
        """Stop: what is waiting is refused."""
        self._stopping.set()
        self._waiting.put(None)
        if self._thread is not None and not self._thread.join(timeout):
            log.error("the thread committing audit starts did not finish within %.1fs", timeout)

    def _mark_down(self, record_db: Any, why: str) -> None:
        if id(record_db) not in self._down:
            log.error(
                "ALERT: the audit store takes no record (%s): statements are refused until it does "
                "(%s is guaranteed)",
                why,
                LEVEL_SETTING,
            )
        self._down[id(record_db)] = _Down(record_db, time.monotonic() + self._probe_s)

    def _grant_probes(self) -> None:
        now = time.monotonic()
        for down in list(self._down.values()):
            if now >= down.probe_at:
                down.probe_at = now + self._probe_s
                down.probe.append(True)

    def _take(self) -> list[Start]:
        idle = min(self._probe_s, _IDLE_S) if self._down else _IDLE_S
        try:
            first = self._waiting.get(timeout=idle)
        except queue.Empty:
            return []
        batch = [] if first is None else [first]
        while len(batch) < BATCH_SIZE:
            try:
                more = self._waiting.get_nowait()
            except queue.Empty:
                break
            if more is not None:
                batch.append(more)
        return batch

    def _take_waiting(self, record_db: Any) -> list[Start]:
        """The starts that wait for a store found down: refused with those it did not take, so none
        waits out a commit of its own."""
        taken: list[Start] = []
        others: list[Start | None] = []
        while not self._waiting.empty():
            start = self._waiting.get_nowait()
            if start is not None and start.record_db is record_db:
                taken.append(start)
            else:
                others.append(start)
        for start in others:
            self._waiting.put(start)
        return taken

    async def _run(self) -> None:
        from opentelemetry.instrumentation.utils import suppress_instrumentation

        try:
            with suppress_instrumentation():  # REQ-1910: a shared commit is in no request's trace
                while not self._stopping.is_set():
                    self._grant_probes()
                    by_db: dict[int, list[Start]] = {}
                    for start in self._take():
                        by_db.setdefault(id(start.record_db), []).append(start)
                    for group in by_db.values():
                        await self._commit_group(group)
                    # A suspension point per pass, so a cancel of this task is delivered here.
                    await asyncio.sleep(0)
        finally:
            self._stopping.set()
            while not self._waiting.empty():
                start = self._waiting.get_nowait()
                if start is not None:
                    start.answer(None)

    async def _commit_group(self, group: list[Start]) -> None:
        from provisa.audit.writer import refusal, store_refuses

        record_db = group[0].record_db
        try:
            with request_deadline.within(self._commit_s):
                ids = await self._insert(record_db, [start.row for start in group])
        except Exception as exc:
            if store_refuses(exc):
                # The store works and refuses a value: the statement at fault alone is refused.
                if len(group) > 1:
                    half = len(group) // 2
                    await self._commit_group(group[:half])
                    await self._commit_group(group[half:])
                    return
                log.error("audit start refused by the store: %s", refusal(exc))
            else:
                self._mark_down(record_db, refusal(exc))
                log.warning("audit starts not committed", exc_info=True)
                group = group + self._take_waiting(record_db)
            for start in group:
                start.answer(None)
            return
        except BaseException:
            for start in group:
                start.answer(None)
            raise
        if self._down.pop(id(record_db), None) is not None:
            log.warning("the audit store takes records again: statements run")
        for start, audit_id in zip(group, ids, strict=True):
            start.answer(audit_id)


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
