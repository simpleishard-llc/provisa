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

import logging
import os
import sys
import threading
import time
import weakref
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, Generic, Protocol, TypeVar, cast

from sqlalchemy.pool import QueuePool
from sqlalchemy.util.queue import Queue

from provisa.core import request_deadline

C = TypeVar("C")

#: The most connections a source's pool opens in each worker when the source sets no ``pool_max``
#: (REQ-1882, amended 2026-12-14: five held one worker to about 4.7 of PostgreSQL's CPUs). The one
#: definition; provisa/core/schema.sql repeats it (tests/unit/test_source_pool_default.py).
SOURCE_POOL_MAX = 10

#: How long a pooled connection may sit unused before it is closed, down to its pool's least
#: (REQ-1895, amended 2026-12-14; psycopg_pool's ``max_idle``). Every pool keeps each connection it
#: opened, up to its maximum, until then: a pool that closed one as soon as a few were idle
#: reconnected under every burst above that few.
POOL_IDLE_S = 600.0

#: How often the one sweeper looks at every pool for connections unused for ``POOL_IDLE_S``: one is
#: closed between ``POOL_IDLE_S`` and ``POOL_IDLE_S + _SWEEP_S`` after it was given back.
_SWEEP_S = 30.0

_log = logging.getLogger(__name__)


class _ClosesIdle(Protocol):
    def close_idle(self, now: float) -> None: ...


# Every pool that closes idle connections (REQ-1895), swept by one daemon thread per process. A
# pool with no traffic is the one with connections to close, so nothing waits for its next use.
_closing: weakref.WeakSet[Any] = weakref.WeakSet()
_closing_lock = threading.Lock()
_sweeper_pid: int | None = None


def _swept(pool: _ClosesIdle) -> None:
    """``pool`` is swept from now on. The sweeper starts with the first pool in each process (a
    forked process has none of its parent's threads)."""
    global _sweeper_pid
    with _closing_lock:
        _closing.add(pool)
        if _sweeper_pid != os.getpid():
            _sweeper_pid = os.getpid()
            threading.Thread(target=_sweep, name="pool-idle-sweep", daemon=True).start()


def _sweep() -> None:
    while True:
        time.sleep(_SWEEP_S)
        sweep_once(time.monotonic())


def sweep_once(now: float) -> None:
    """One look at every pool: each closes what was unused since ``now`` less its idle bound."""
    with _closing_lock:
        pools = list(_closing)
    for pool in pools:
        try:
            pool.close_idle(now)
        except Exception:  # one pool's failed close must not end every pool's sweep
            _log.exception("closing the idle connections of %r failed", pool)


class KeptQueuePool(QueuePool):
    """SQLAlchemy's ``QueuePool`` keeping every connection it opens, up to ``pool_size`` (the
    maximum; no overflow), and closing one unused for ``pool_idle_s`` while more than
    ``pool_least`` are open (REQ-1895). Built through :func:`kept_pool`.

    Last in, first out, so a burst's extra connections go unused and close; the queue holds the
    one unused longest first. A closed one stays in the queue as an empty record and is opened
    again when it is next checked out, so no slot is ever lost to the close. With ``pool_idle_s``
    0 a returned connection past ``pool_least`` is closed at once (a sandbox child, REQ-2006)."""

    # SQLAlchemy names a pool's logger after its class's module; under ``provisa`` its per-checkout
    # DEBUG records would follow the provisa logger's level. Under ``sqlalchemy.pool`` it logs like
    # every other pool: the ``sqlalchemy`` logger's level (WARNING unless set) and ``echo_pool``.
    _sqla_logger_namespace = "sqlalchemy.pool.impl.KeptQueuePool"

    # Not keyword-only: create_engine passes a poolclass only the arguments its signature names
    # positionally (sqlalchemy.util.get_cls_kwargs).
    def __init__(self, creator: Any, pool_least: int, pool_idle_s: float, **kw: Any) -> None:
        kw["use_lifo"] = True
        super().__init__(creator, **kw)
        self._least = pool_least
        self._idle_s = pool_idle_s
        self._since: dict[int, float] = {}  # id(record) -> when it was given back
        _swept(self)

    @property
    def _queue(self) -> Queue[Any]:
        """The pool's queue: QueuePool builds it from ``_queue_class``, ``Queue``."""
        return cast("Queue[Any]", self._pool)

    def checkedin(self) -> int:
        """Idle connections open now. A record whose connection was closed stays queued, empty,
        and is no connection (``QueuePool.checkedin`` counts every queued record)."""
        with self._queue.mutex:
            return sum(1 for rec in self._queue.queue if rec.dbapi_connection is not None)

    def opened(self) -> int:
        """Connections open now, checked out or idle."""
        with self._queue.mutex:
            return self.checkedout() + self.checkedin()

    def _do_return_conn(self, record: Any) -> None:
        with self._queue.mutex:
            self._since[id(record)] = time.monotonic()
            if self._idle_s == 0 and self.opened() > self._least:
                record.close()
            super()._do_return_conn(record)

    def close_idle(self, now: float) -> None:
        """Close each connection unused since ``now - pool_idle_s``, oldest first, while more than
        ``pool_least`` are open. Closed under the queue's lock, so none is checked out meanwhile."""
        unused_since = now - self._idle_s
        with self._queue.mutex:
            opened = self.opened()
            for rec in list(self._queue.queue):
                if opened <= self._least or self._since[id(rec)] > unused_since:
                    break
                if rec.dbapi_connection is not None:
                    rec.close()
                    opened -= 1

    def dispose(self) -> None:
        super().dispose()
        self._since.clear()

    def recreate(self) -> KeptQueuePool:
        # QueuePool.recreate rebuilds with its own arguments only; this pool's least and idle bound
        # go with it (Engine.dispose and the resume watch rebuild every pool this way).
        self.logger.info("Pool recreating")
        return self.__class__(
            self._creator,
            pool_size=self._pool.maxsize,
            max_overflow=self._max_overflow,
            pre_ping=self._pre_ping,
            timeout=self._timeout,
            recycle=self._recycle,
            echo=self.echo,
            logging_name=self._orig_logging_name,
            reset_on_return=self._reset_on_return,
            _dispatch=self.dispatch,
            dialect=self._dialect,
            pool_least=self._least,
            pool_idle_s=self._idle_s,
        )


def kept_pool(url: Any, *, least: int, most: int, idle_s: float = POOL_IDLE_S) -> dict[str, Any]:
    """``create_engine`` arguments for a pool over ``url`` that opens at most ``most`` connections,
    keeps each it opens, and closes one unused for ``idle_s`` while more than ``least`` are open
    (REQ-1895): the one rule every SQLAlchemy pool Provisa builds follows.

    An in-memory SQLite or DuckDB database exists only inside its one connection, so it is given
    no pool here and keeps its dialect's own (one connection, never closed while in use)."""
    from sqlalchemy import make_url

    parsed = make_url(url)
    if parsed.get_backend_name() in ("sqlite", "duckdb") and parsed.database in (
        None,
        "",
        ":memory:",
    ):
        return {}
    if not 0 <= least <= most:
        raise ValueError(f"a pool keeps between 0 and its most: least {least}, most {most}")
    return {
        "poolclass": KeptQueuePool,
        "pool_size": most,
        "max_overflow": 0,
        "pool_least": least,
        "pool_idle_s": idle_s,
    }


class PoolTimeout(RuntimeError):
    """No pooled connection was returned within the pool's wait bound. A wait the request's deadline
    ended is the request's timeout instead (:class:`Wait`)."""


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


@dataclass(frozen=True)
class Wait:
    """A borrower's wait for a connection. Whether the request's deadline or the pool's own limit
    ends it is settled as it begins, by which comes first: both may have passed by the time the
    wait is over, and the answer is not left to which is seen first."""

    s: float  # how long it waits
    named_s: float  # the wait it is told of when none is returned
    deadline: request_deadline.Deadline | None  # the request's, when that is what ends the wait

    def ended(self, error: Exception) -> Exception:
        """What the borrower raises when none was returned: the request's timeout when its deadline
        ended the wait (REQ-1905), else ``error``, the pool's own."""
        if self.deadline is None:
            return error
        timeout = self.deadline.spent()
        timeout.__cause__ = error
        return timeout


def cut_by_deadline(waited_s: float, wait_s: float) -> bool:
    """Whether a wait of ``waited_s`` in the line of a source whose pool's wait is ``wait_s`` was
    ended by the request's deadline: the line has a run wait as long as the pool would, or until
    the deadline when that comes first (REQ-2404)."""
    return waited_s < wait_s


def waits(wait_s: float) -> Wait:
    """The wait of a borrower of a pool whose limit is ``wait_s``: no longer than the request's
    deadline, nor than what is left of a wait that began in its source's line (``line_waited``,
    REQ-2404)."""
    deadline = request_deadline.current()
    left_s = named_s = wait_s
    cut = False
    line = _line_wait.get()
    if line is not None:
        left_s, named_s = min(wait_s, line.left_s), line.whole_s
        cut = cut_by_deadline(line.whole_s, wait_s)
    if deadline is None:
        return Wait(left_s, named_s, None)
    budget = deadline.remaining()
    if budget <= left_s:
        cut = True
        left_s = budget
        if line is None:
            named_s = budget
    return Wait(left_s, named_s, deadline if cut else None)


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
    """A LIFO pool of at most ``maxsize`` connections; ``getconn`` waits when all are checked out.
    It keeps each connection given back until one is unused for ``POOL_IDLE_S``, then closes it
    while more than ``minsize`` are open (REQ-1895)."""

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
        self._idle: list[C] = []  # the one unused longest first
        self._since: dict[int, float] = {}  # id(idle connection) -> when it was given back
        self._least = minsize
        self._created = 0
        self._closed = False
        self._cond = threading.Condition(threading.Lock())
        for _ in range(minsize):
            self._idle.append(self._new())
            self._since[id(self._idle[-1])] = time.monotonic()
        _live.add(self)
        _swept(self)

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
        wait = waits(self._wait_s)
        deadline = time.monotonic() + wait.s
        with self._cond:
            while True:
                if self._closed:
                    raise RuntimeError(f"{self._name}: pool is closed")
                if self._idle:
                    conn = self._idle.pop()
                    del self._since[id(conn)]
                    return conn
                if self._created < self._maxsize:
                    # Reserve the slot before connecting (outside the lock) so concurrent
                    # borrowers never overshoot maxsize.
                    self._created += 1
                    break
                remaining = deadline - time.monotonic()
                if remaining <= 0 or not self._cond.wait(remaining):
                    raise wait.ended(self.timed_out(wait.named_s))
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
                self._since[id(conn)] = time.monotonic()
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

    def close_idle(self, now: float) -> None:
        """Close each connection unused since ``now - POOL_IDLE_S``, oldest first, while more than
        ``minsize`` are open."""
        unused_since = now - POOL_IDLE_S
        idle: list[C] = []
        with self._cond:
            while (
                self._idle
                and self._created > self._least
                and self._since[id(self._idle[0])] <= unused_since
            ):
                conn = self._idle.pop(0)
                del self._since[id(conn)]
                self._created -= 1
                idle.append(conn)
            if idle:
                self._cond.notify(len(idle))
        for conn in idle:
            self._close(conn)

    def closeall(self) -> None:
        with self._cond:
            self._closed = True
            idle, self._idle = self._idle, []
            self._since.clear()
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
