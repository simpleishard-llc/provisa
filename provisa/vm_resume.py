# Copyright (c) 2026 Kenneth Stott
# Canary: 13fa6d35-4b88-4482-8dde-0f63a71173ae
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Seeing this VM resume from a suspend, and reconnecting after it (REQ-2006).

The cloud's idle VMs -- the coordinator, suspended by its front door, and the sandbox VM, which
suspends itself -- are suspended, not stopped: a resume brings back every process as it was, with
no boot and no startup script. The guest's wall clock is put right at the resume (the kernel adds
the time slept), so every deadline and expiry read off it -- tokens, sessions, certificates --
holds; CLOCK_MONOTONIC does not count the time slept, which is how a process sees that it was
(:func:`resumed_at`).

What does not come back is a connection to another machine: its peer, or the VPC's connection
tracking between them, gave up on it while this VM was paused, and a pooled one can hang on its
first use until TCP gives up. So each process, on seeing a resume, drops its control-plane pools
(:func:`reconnect_after_resume`); the next checkout opens fresh connections. A control-plane
database on the same VM (the coordinator's) was suspended with it and would have survived; its
pool is dropped all the same, as a drop costs one connect.

Nor does every container on the VM serve again as it was: the sandbox VM's demo stores can come
back unhealthy (cloud-dev, 2026-11-29: the demo Kafka broker lost its partition leadership and its
producer retried for hours). So each process, on seeing a resume, also signals what watches for one
(``Reconnect``'s ``signals``): the sandbox tier touches its bundles directory's ``.resumed``, and
the node checks its demo stores and restarts what fails (scripts/demo_stores.py heal).

Before the sandbox VM suspends itself, each of its sessions on the control plane must have ended:
a frozen session keeps every lock it holds until the server sees its peer gone, and a lock another
node's boot waits for then holds that boot. So the suspend first asks the server whether any session
from this VM is doing work, and suspends only when none is, after dropping its pools so the server
sees their sessions close (:func:`quiesce`)."""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from collections.abc import Callable, Iterable
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import text as sa_text

#: A wall clock that advanced this many seconds more than the monotonic clock between two looks
#: (:func:`resumed_at`) says the VM was suspended between them: CLOCK_MONOTONIC does not count the
#: time a suspended VM is paused, and the wall clock does. Far above any scheduling delay.
RESUME_GAP_S = 60.0
#: How often each process looks (:func:`watch`). Well under the shortest idle window, so no
#: suspend goes unseen, and the first requests after a resume meet pools already dropped or, in
#: the seconds before that, pre-pinged on checkout (provisa/core/database.py).
LOOK_EVERY_S = 5.0

_log = logging.getLogger(__name__)
_claim = threading.Lock()
#: The clocks at this process's last look (wall, monotonic), and when it last saw the VM resume.
_clocks: tuple[float, float] | None = None
_resumed: datetime | None = None
_wall = time.time
_monotonic = time.monotonic

#: The sessions from this VM (the address the server sees this session come from) doing work on the
#: control plane: in a statement or a transaction, or holding a lock taken for a block, keyed by one
#: bigint (``objsubid`` 1). A claim held for the life of a process -- the scheduler holder's, keyed
#: by two ints -- is not work in progress, and it is not this VM's to give up.
_BUSY_SESSIONS_SQL = (
    "SELECT a.pid, a.state, a.application_name FROM pg_stat_activity a"
    " WHERE a.client_addr IS NOT DISTINCT FROM inet_client_addr()"
    " AND a.pid <> pg_backend_pid() AND a.backend_type = 'client backend'"
    " AND (a.state <> 'idle' OR EXISTS (SELECT 1 FROM pg_locks l WHERE l.pid = a.pid"
    " AND l.locktype = 'advisory' AND l.granted AND l.objsubid = 1))"
)


def resumed_at() -> datetime | None:
    """When this VM last resumed from a suspend, as far as this process has seen: None when it has
    not been suspended since the process started (or since the first look). Looked at often (the
    sandbox tier's idle job each minute, :func:`watch` every few seconds): a suspend is seen at the
    first look after the resume."""
    global _clocks, _resumed
    wall, mono = _wall(), _monotonic()
    with _claim:
        if _clocks is not None and (wall - _clocks[0]) - (mono - _clocks[1]) > RESUME_GAP_S:
            _resumed = datetime.fromtimestamp(wall, UTC)
        _clocks = (wall, mono)
        return _resumed


class Reconnect:
    """One process's response to a resume: each control-plane engine's pool dropped once per
    resume seen, then each session the process keeps open outside a pool let go, then each signal
    sent. ``engines`` names the engines at the time of the look (the process's engines are built by
    its boot, after this is made); ``sessions`` names how to let go of each kept session (a push
    listener's delta claim, a scheduler holder's claim, a LISTEN connection), each opening a new
    one on its next use; ``signals`` names what to tell of the resume (the node's demo stores
    check)."""

    def __init__(
        self,
        engines: Callable[[], Iterable[Any]],
        sessions: Callable[[], Iterable[Callable[[], None]]] = lambda: (),
        signals: Callable[[], Iterable[Callable[[], None]]] = lambda: (),
    ) -> None:
        self._engines = engines
        self._sessions = sessions
        self._signals = signals
        self._done_for: datetime | None = None

    def after_resume(self) -> bool:
        """Drop the pools if the VM has resumed since the last drop; whether it did. Engine.dispose
        closes every pooled connection that is checked in and replaces the pool, so the next
        checkout connects again; one checked out now is discarded when it is returned."""
        resumed = resumed_at()
        if resumed is None or resumed == self._done_for:
            return False
        seen: set[int] = set()
        for engine in self._engines():
            if id(engine) in seen:
                continue
            seen.add(id(engine))
            engine.dispose()
        dropped = 0
        for drop in self._sessions():
            drop()
            dropped += 1
        signalled = 0
        for signal in self._signals():
            signal()
            signalled += 1
        # Only once every pool and session is dropped: a drop that raised is tried again at the
        # next look.
        self._done_for = resumed
        _log.warning(
            "this VM resumed from a suspend at %s; %d control-plane pool(s) and %d kept "
            "session(s) reconnected, %d signal(s) sent",
            resumed.isoformat(),
            len(seen),
            dropped,
            signalled,
        )
        return True


async def watch(reconnect: Reconnect) -> None:
    """Look for a resume every :data:`LOOK_EVERY_S` seconds for the life of the process, and
    reconnect after each. A failed drop is logged with its cause and tried again at the next look;
    the watch goes on, as the next resume is still to be seen."""
    while True:
        await asyncio.sleep(LOOK_EVERY_S)
        try:
            reconnect.after_resume()
        except Exception:
            _log.exception("reconnecting the control-plane pools after a resume failed")


def quiesce(engines: Iterable[Any]) -> list[str]:
    """Ready this VM to suspend (REQ-2006): when no session from it is doing work on any of the
    control planes of ``engines`` (:data:`_BUSY_SESSIONS_SQL`), drop every pool, so the server sees
    their sessions close, and return no sessions; else return the busy ones, one line each, and
    drop nothing -- the VM is not idle, and suspended now it would freeze them with their locks."""
    from provisa.core.database import control_plane_lock_connection

    distinct = list({id(engine): engine for engine in engines}.values())
    busy: list[str] = []
    for engine in distinct:
        if engine.dialect.name != "postgresql":
            continue
        with control_plane_lock_connection(engine) as conn:
            rows = conn.execute(sa_text(_BUSY_SESSIONS_SQL)).fetchall()
        busy += [f"pid {pid} {state} ({app or 'no application name'})" for pid, state, app in rows]
    if busy:
        return busy
    for engine in distinct:
        engine.dispose()
    return []
