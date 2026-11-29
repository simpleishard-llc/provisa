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
pool is dropped all the same, as a drop costs one connect."""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from collections.abc import Callable, Iterable
from datetime import UTC, datetime
from typing import Any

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
    resume seen. ``engines`` names them at the time of the look (the process's engines are built by
    its boot, after this is made)."""

    def __init__(self, engines: Callable[[], Iterable[Any]]) -> None:
        self._engines = engines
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
        # Only once every pool is dropped: a drop that raised is tried again at the next look.
        self._done_for = resumed
        _log.warning(
            "this VM resumed from a suspend at %s; %d control-plane pool(s) reconnected",
            resumed.isoformat(),
            len(seen),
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
