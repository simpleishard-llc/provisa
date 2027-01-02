# Copyright (c) 2026 Kenneth Stott
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

# REQ-2404: provisa._encoders.audit (rust/ops/audit), the audit queue.

from datetime import datetime
from typing import Any, final

class AuditQueueFull(RuntimeError):
    """The audit queue stayed full for the request's whole remaining deadline."""

@final
class Limits:
    """The queue's bounds. ValueError for a queue or a batch of no records, or a wait that is not
    a length of time."""

    def __new__(
        cls, *, capacity: int, batch: int, batch_wait_s: float, no_deadline_wait_s: float
    ) -> Limits: ...

@final
class Event:
    """What a request adds to a record made before its outcome was known. ``region`` None: the
    record's own. ``cache_age``: how old the rows are, in seconds, when the response cache
    answered it. ``cache_reads``: with it, what each statement of that answer was read from, the
    list as the JSON its entry keeps. ``bytes_sent``: of its answer, sent to the caller (REQ-1174)."""

    def __new__(
        cls,
        *,
        user_id: str,
        status_code: int,
        duration_ms: int,
        logged_at: datetime,
        trace_id: str | None,
        row_count: int | None,
        bytes_sent: int | None = None,
        region: str | None = None,
        cache_age: int | None = None,
        cache_reads: str | None = None,
    ) -> Event: ...
    @property
    def status_code(self) -> int: ...
    @property
    def row_count(self) -> int | None: ...
    def answered(self, bytes_sent: int) -> Event:
        """This event, with the bytes of its answer sent to the caller."""

@final
class Queue:
    """The bounded queue between requests and the one thread that drains it, first in, first out.
    It accepts records between ``open`` and ``close`` alone."""

    def __new__(cls, limits: Limits) -> Queue: ...
    def open(self) -> bool:
        """Called by the draining thread before it drains. False when it was closed first."""
    @property
    def is_open(self) -> bool: ...
    @property
    def is_waiting(self) -> bool:
        """Whether the draining thread sleeps until records come."""
    def try_enqueue(self, record: object, event: Event | None = None, *, wake: bool = True) -> bool:
        """Accepts ``record`` now; False when the queue is full. RuntimeError when not open.
        ``wake`` False: the draining thread is not woken for it, and takes it when it next looks,
        or once a whole batch is queued."""
    def enqueue(
        self, record: object, event: Event | None, wait_s: float | None, *, wake: bool = True
    ) -> None:
        """Accepts ``record``, waiting up to ``wait_s`` for room (None: the limits' wait for a
        caller with no deadline), then raises AuditQueueFull. RuntimeError when not open, or
        closed while it waits."""
    def drain(self, most: int, idle_s: float) -> list[Any]:
        """Up to ``most`` records (never more than a batch) in the order accepted, waiting
        ``idle_s`` for the first. A record that came with an event is a copy of ``record``
        with the event's fields, and its ``data_age`` from ``record.answered_age(...)`` when a cache
        or replicas answered it."""
    def take_dropped(self) -> list[tuple[Any, str, bool, int, datetime, datetime]]:
        """What an adapter's requests dropped at a full queue since the last call, each as (the
        plan's record, the user, whether served, how many, the first's time, the last's)."""
    @property
    def dropped(self) -> int:
        """How many records an adapter's requests dropped that take_dropped has not taken yet."""
    def settle(self, n: int) -> None:
        """``n`` drained records are dealt with."""
    @property
    def pending(self) -> int:
        """The records accepted and not settled."""
    def flush(self, timeout_s: float) -> bool:
        """Waits until every record accepted before the call is settled. False on timeout."""
    def close(self) -> None:
        """Accepts no more, and refuses callers a full queue holds. What is queued is drained."""
