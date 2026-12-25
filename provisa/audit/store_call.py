# Copyright (c) 2026 Kenneth Stott
# Canary: 3c9f41d7-58ab-4e06-9d72-b1e60f7a24c8
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A call of the audit threads to a store, that ends when its time is up (REQ-2410).

A request deadline ends a statement through its driver's cancel, which a server that has stopped
answering never answers, and the ROLLBACK that follows waits for the same server. Here the end of a
call is the end of its connection: the statement is cancelled, for at most ``_CANCEL_S``, so a server
that does answer drops it, and then the connection's socket is shut down, which ends whatever its
thread waits for: a statement, a COMMIT, a ROLLBACK or the pool's own check of the connection. The
pool closes a connection ended this way.

The cut runs on a thread of its own. The process's one watchdog, which every request's deadline
relies on, and a process that is stopping, never wait for it.
"""

# Requirements: REQ-2410

from __future__ import annotations

import contextlib
import logging
import math
import socket
import threading
import time
import weakref
from collections.abc import Iterator
from typing import Any

from sqlalchemy import event

from provisa.core import request_deadline
from provisa.core.database import Database, checkout_wait

log = logging.getLogger(__name__)

#: How long one call may take: well past what a whole batch does.
CALL_S = 30.0
#: How long a server is asked to cancel the statement before its connection is ended.
_CANCEL_S = 1.0
#: How long a call that was cut waits for the cut to be over: past it, nothing of the call is used.
_CUT_S = 5.0
#: The least a connection attempt is given; the driver counts in whole seconds.
_CONNECT_S = 2


class _Call:
    """The connections one thread uses during one call."""

    def __init__(self, seconds: float) -> None:
        self.ends = time.monotonic() + seconds
        self._lock = threading.Lock()
        # Each connection, and a second handle on its socket: held, it keeps the descriptor's
        # number from naming another connection meanwhile.
        self._used: dict[int, tuple[Any, socket.socket]] = {}
        self._cutter: threading.Thread | None = None

    def uses(self, conn: Any) -> None:
        with self._lock:
            if self._cutter is not None:
                raise TimeoutError("the call to the audit store was ended")
            if id(conn) not in self._used:
                held = socket.fromfd(conn.fileno(), socket.AF_INET, socket.SOCK_STREAM)
                self._used[id(conn)] = (conn, held)

    def returns(self, conn: Any) -> None:
        """``conn`` goes back to its pool: a cut that has begun is over first, so it never reaches
        what the pool's next borrower runs."""
        self._after_cut()
        with self._lock:
            used = self._used.pop(id(conn), None)
        if used is not None:
            used[1].close()

    def end(self) -> None:
        """Cut the call. From any thread; never waits."""
        with self._lock:
            if self._cutter is not None:
                return
            used = list(self._used.values())
            self._cutter = threading.Thread(
                target=self._cut, args=(used,), name="audit-call-cut", daemon=True
            )
            self._cutter.start()

    @staticmethod
    def _cut(used: list[tuple[Any, socket.socket]]) -> None:
        for conn, held in used:
            try:
                conn.cancel_safe(timeout=_CANCEL_S)
            except Exception as exc:
                # A server that cannot be asked is what this is for: the connection is ended.
                log.info("an audit statement could not be cancelled: %s", type(exc).__name__)
            try:
                held.shutdown(socket.SHUT_RDWR)
            except OSError:
                log.debug("the connection had already ended", exc_info=True)

    def _after_cut(self) -> None:
        cutter = self._cutter
        if cutter is not None:
            cutter.join(_CUT_S)

    def over(self) -> None:
        self._after_cut()
        with self._lock:
            used, self._used = list(self._used.values()), {}
        for _conn, held in used:
            held.close()


class _Here(threading.local):
    call: _Call | None = None


_here = _Here()
_known: "weakref.WeakSet[Any]" = weakref.WeakSet()
_known_lock = threading.Lock()


def _uses(conn: Any, *_event: Any) -> None:
    if _here.call is not None:
        _here.call.uses(conn)


def _returns(conn: Any, _record: Any) -> None:
    if _here.call is not None and conn is not None:
        _here.call.returns(conn)


def _connects(_dialect: Any, _record: Any, _args: Any, params: dict[str, Any]) -> None:
    """A connection attempt ends with the call it is for. ``params`` are this attempt's own."""
    call = _here.call
    if call is not None:
        left = max(_CONNECT_S, math.ceil(call.ends - time.monotonic()))
        params["connect_timeout"] = min(int(params.get("connect_timeout") or left), left)


def _know(engine: Any) -> None:
    """Have ``engine`` tell the call of the thread that uses it which connection it uses: from the
    pool's check of it, before it is handed out, until it is given back."""
    if engine.dialect.name != "postgresql":
        return  # no server that can stop answering
    with _known_lock:
        if engine in _known:
            return
        _known.add(engine)
        ping = engine.dialect.do_ping

        def do_ping(conn: Any) -> bool:
            _uses(conn)
            return ping(conn)

        # SQLAlchemy has no event before its pre-ping, the first thing to wait on a stuck server.
        engine.dialect.do_ping = do_ping
        event.listen(engine, "do_connect", _connects)
        # First of its listeners: the dialect's own ask the server things.
        event.listen(engine, "connect", _uses, insert=True)
        event.listen(engine, "checkout", _uses)
        event.listen(engine, "checkin", _returns)


@contextlib.contextmanager
def store_call(
    seconds: float, *stores: Any, ends_at_stop: bool = True
) -> Iterator[request_deadline.Deadline]:
    """The block calls ``stores`` and has ended ``seconds`` from now, or when the deadline given is
    expired. Not for a request's thread, whose own deadline bounds it. ``ends_at_stop``: whether the
    stop signal ends it, as it ends the requests."""
    for store in stores:
        if isinstance(store, Database):
            _know(store.engine)
    shield = request_deadline.shielded()
    call = _Call(seconds)
    with request_deadline.within(seconds, ends_at_stop=ends_at_stop) as deadline:
        try:
            with request_deadline.cancel_on_deadline(call.end), checkout_wait(seconds):
                _here.call = call
                # The statements of the block are ended by the cut, not by a driver's cancel that
                # the watchdog would wait for.
                request_deadline.unbind()
                yield deadline
        finally:
            with shield.lock:
                shield.settle()
                _here.call = None
                call.over()
