# Copyright (c) 2026 Kenneth Stott
# Canary: 59b04710-b647-4ef1-9c27-d8b1e8c008d1
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The call a thread makes to a store, told which connections it uses (REQ-2410).

Every PostgreSQL engine Provisa builds is watched from when it is built (:func:`watch`), before
any thread connects through it: SQLAlchemy's lists of an engine's listeners are not safe to change
while another thread runs them, so a listener added to an engine in use can stop that thread's
connection (``deque mutated during iteration``). A thread with a call bound (:func:`bind`) is
told each connection its engines check, hand out, open and take back; a thread with none is told
nothing.
"""

# Requirements: REQ-2410

from __future__ import annotations

import math
import threading
import time
import weakref
from typing import Any, Protocol

from sqlalchemy import event
from sqlalchemy.engine import Engine

#: The least a connection attempt is given; the driver counts in whole seconds.
_CONNECT_S = 2


class Call(Protocol):
    """What a thread's call is told."""

    #: When the call is over, on the monotonic clock.
    ends: float

    def uses(self, conn: Any) -> None: ...

    def returns(self, conn: Any) -> None: ...


class _Here(threading.local):
    call: Call | None = None


_here = _Here()

_watched: "weakref.WeakSet[Engine]" = weakref.WeakSet()


def bind(call: Call) -> None:
    """``call`` is told this thread's connections until :func:`unbind`."""
    _here.call = call


def unbind() -> None:
    """This thread's connections are told to no call."""
    _here.call = None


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


def watch(engine: Engine) -> None:
    """Have ``engine`` tell the call of the thread that uses it which connection it uses: from the
    pool's check of it, before it is handed out, until it is given back. Called once, as the engine
    is built and before it connects."""
    if engine.dialect.name != "postgresql":
        return  # no server that can stop answering
    ping = engine.dialect.do_ping

    def do_ping(conn: Any) -> bool:
        _uses(conn)
        return ping(conn)

    # SQLAlchemy has no event before its pre-ping, the first thing to wait on a stuck server.
    engine.dialect.do_ping = do_ping  # type: ignore[method-assign]
    event.listen(engine, "do_connect", _connects)
    # First of its listeners: the dialect's own ask the server things.
    event.listen(engine, "connect", _uses, insert=True)
    event.listen(engine, "checkout", _uses)
    event.listen(engine, "checkin", _returns)
    _watched.add(engine)


def watched(engine: Engine) -> bool:
    """Whether ``engine`` tells a call the connections it uses (:func:`watch`)."""
    return engine in _watched
