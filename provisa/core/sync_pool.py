# Copyright (c) 2026 Kenneth Stott
# Canary: 5c0e9a41-2d7b-4f63-9b8e-7a1d3c6e4f20
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""One shared, thread-safe, bounded connection pool per resource per worker (REQ-1882).

Every request runs on its own thread (REQ-1882, amended 2026-09-29), so a source's pool is a shared
resource used by many threads at once. When every connection is checked out, the next borrower
WAITS for one to be returned (bounded by ``wait_s``) — it never fails with a pool-exhausted error.
The wait bound turns a leaked connection into a clear error instead of an indefinite hang.
"""

# Requirements: REQ-1882

from __future__ import annotations

import sys
import threading
import time
import weakref
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, Generic, TypeVar

from provisa.core import request_deadline

C = TypeVar("C")

#: The most connections a source's pool opens in each worker when the source sets no ``pool_max``
#: (REQ-1882, amended 2026-12-14: five held one worker to about 4.7 of PostgreSQL's CPUs). The one
#: definition; provisa/core/schema.sql repeats it (tests/unit/test_source_pool_default.py).
SOURCE_POOL_MAX = 10


class PoolTimeout(RuntimeError):
    """No pooled connection was returned within the pool's wait bound."""


@dataclass(frozen=True)
class _LineWait:
    left_s: float
    whole_s: float


# A run its source's line held before a thread took it (REQ-2404): what is left of the pool's
# wait, and the whole wait it is told of when no connection is returned.
_line_wait: ContextVar[_LineWait | None] = ContextVar("sync_pool_line_wait", default=None)


@contextmanager
def line_waited(*, left_s: float, whole_s: float) -> Iterator[None]:
    """A borrower inside waits for a connection only for ``left_s``, what is left of a wait of
    ``whole_s`` that began in its source's line, and is told none was returned within ``whole_s``
    (REQ-2404): as long as a borrower of Python's own path waits, and what it is told."""
    token = _line_wait.set(_LineWait(left_s, whole_s))
    try:
        yield
    finally:
        _line_wait.reset(token)


def waits(wait_s: float) -> tuple[float, float]:
    """How long a borrower of a pool whose wait is ``wait_s`` waits for a connection, and the wait
    it is told of when none is returned: no longer than the request's deadline, nor than what is
    left of a wait that began in its source's line (``line_waited``, REQ-2404)."""
    budget = request_deadline.remaining()
    if budget is not None:
        wait_s = min(wait_s, budget)
    named_s = wait_s
    line = _line_wait.get()
    if line is not None:
        wait_s = min(wait_s, line.left_s)
        named_s = line.whole_s
    return wait_s, named_s


def no_connection(name: str, wait_s: float, maxsize: int) -> PoolTimeout:
    """What a borrower of pool ``name`` of ``maxsize`` connections that waited ``wait_s`` for one
    is told when none was returned."""
    return PoolTimeout(
        f"{name}: no connection returned within {wait_s:.1f}s (all {maxsize} checked out)"
    )


# Every pool still referenced, for ``/debug/leak-probe`` (REQ-2149): a soak reads each one's
# connections over hours.
_live: weakref.WeakSet[BlockingPool] = weakref.WeakSet()


def pools() -> list[dict[str, int | str]]:
    """Each live pool's name, open connections, the ones checked out and its maxsize."""
    return [pool.counts() for pool in list(_live)]


class BlockingPool(Generic[C]):
    """A LIFO pool of at most ``maxsize`` connections; ``getconn`` waits when all are checked out."""

    def __init__(
        self,
        create: Callable[[], C],
        close: Callable[[C], None],
        *,
        minsize: int,
        maxsize: int,
        wait_s: float,
        name: str,
    ) -> None:
        if maxsize < 1:
            raise ValueError(f"{name}: maxsize must be >= 1, got {maxsize}")
        self._create = create
        self._close = close
        self._maxsize = maxsize
        self._wait_s = wait_s
        self._name = name
        self._idle: list[C] = []
        self._created = 0
        self._closed = False
        self._cond = threading.Condition(threading.Lock())
        for _ in range(minsize):
            self._idle.append(self._new())
        _live.add(self)

    @property
    def maxsize(self) -> int:
        return self._maxsize

    def counts(self) -> dict[str, int | str]:
        with self._cond:
            return {
                "name": self._name,
                "open": self._created,
                "checked_out": self._created - len(self._idle),
                "maxsize": self._maxsize,
            }

    def _new(self) -> C:
        conn = self._create()
        self._created += 1
        return conn

    def getconn(self) -> C:
        wait_s, named_s = waits(self._wait_s)
        deadline = time.monotonic() + wait_s
        with self._cond:
            while True:
                if self._closed:
                    raise RuntimeError(f"{self._name}: pool is closed")
                if self._idle:
                    return self._idle.pop()
                if self._created < self._maxsize:
                    # Reserve the slot before connecting (outside the lock) so concurrent
                    # borrowers never overshoot maxsize.
                    self._created += 1
                    break
                remaining = deadline - time.monotonic()
                if remaining <= 0 or not self._cond.wait(remaining):
                    raise self.timed_out(named_s)
        try:
            return self._create()
        except BaseException:
            with self._cond:
                self._created -= 1
                self._cond.notify()
            raise

    def timed_out(self, wait_s: float) -> PoolTimeout:
        """What a borrower that waited ``wait_s`` for a connection is told when none was returned."""
        return no_connection(self._name, wait_s, self._maxsize)

    def putconn(self, conn: C) -> None:
        with self._cond:
            if not self._closed:
                self._idle.append(conn)
                self._cond.notify()
                return
            self._created -= 1
        self._close(conn)

    def discard(self, conn: C) -> None:
        """Close a broken connection instead of returning it; frees its slot."""
        try:
            self._close(conn)
        finally:
            with self._cond:
                self._created -= 1
                self._cond.notify()

    @contextmanager
    def connection(self, *, is_broken: Callable[[BaseException], bool]) -> Iterator[C]:
        """Borrow a connection; a failure ``is_broken`` classifies as fatal discards it.

        Taking it and giving it back are each a section the request's deadline does not
        interrupt (REQ-1905, ``request_deadline.shielded``): a raise landing after the connection
        left the pool and before this block owned its return would lose the slot for good. So a
        timed-out request never leaves a slot of this pool taken. A connection whose statement
        the deadline's raise cut short is discarded — its protocol state is unknown — and so is
        one a cancel was sent for, which could stop the next borrower's statement
        (``request_deadline.spoiled``)."""
        shield = request_deadline.shielded()
        conn: C | None = None
        failure: BaseException | None = None
        try:
            with shield.lock:
                shield.settle()
                conn = self.getconn()
            yield conn
        except BaseException as exc:
            failure = exc
            raise
        finally:
            with shield.lock:
                shield.settle()
                if conn is None:
                    pass  # nothing was taken
                elif failure is not None and (
                    request_deadline.spoiled(failure) or is_broken(failure)
                ):
                    self.discard(conn)
                else:
                    self.putconn(conn)

    def closeall(self) -> None:
        with self._cond:
            self._closed = True
            idle, self._idle = self._idle, []
            self._created -= len(idle)
            self._cond.notify_all()
        for conn in idle:
            self._close(conn)


_sqlalchemy_watched = threading.Lock()
_sqlalchemy_watching = False


def _close_spoiled(dbapi_connection: object, connection_record: Any) -> None:  # noqa: ANN401
    """SQLAlchemy's ``checkin``: a connection given back as its work fails with an error that
    leaves it spoiled (``request_deadline.spoiled``: cut by the deadline's raise, or a cancel was
    sent for its statement) is closed, and its pool opens another for the next borrower."""
    if dbapi_connection is not None and request_deadline.spoiled(sys.exception()):
        connection_record.invalidate()


def watch_sqlalchemy_pools() -> None:
    """Every SQLAlchemy pool takes a connection back as :class:`BlockingPool` does: one whose
    work ended spoiled is closed rather than lent again (:func:`_close_spoiled`). A SQLAlchemy
    connection is given back as the block that holds it unwinds, so the error it ends with is the
    one being handled then. Registered once, on every pool of the process."""
    global _sqlalchemy_watching
    with _sqlalchemy_watched:
        if _sqlalchemy_watching:
            return
        from sqlalchemy import event
        from sqlalchemy.pool import Pool

        event.listen(Pool, "checkin", _close_spoiled)
        _sqlalchemy_watching = True
