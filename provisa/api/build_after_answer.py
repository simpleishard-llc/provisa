# Copyright (c) 2026 Kenneth Stott
# Canary: 7e0c1a54-93bd-4f2e-8a6b-5d21c9f0e3a7
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The after-answer pass of a runtime's schema builds (REQ-1914, REQ-2129).

A build answers its caller once the compiled model is published. What it derives that no request
is governed by -- the lineage edges and checker targets, the stored names table, the offers'
contracts and the catalog notice, the lifecycle wiring, the role surfaces' warm-up -- is the
build's :class:`Pass`, run after the answer:

* one runtime runs one pass at a time, on a background worker (``spawn_background``);
* a build that publishes supersedes the pass of every build before it: one that has not begun
  never runs, one that is running stops before its next phase, and the newest build's pass runs
  every phase. Two quick builds give one pass, for the newer build's stamps;
* a pass has one runner. A build that runs its own pass (below) takes it as it publishes it
  (``claimed``), so a worker still draining the runtime leaves it alone until it is let go;
* a phase that raises ends the pass: it is recorded on the pass with the phase and logged with
  its traceback. The write it followed was already answered and stands. Nothing is put in its
  place: the next build's pass runs every phase again;
* a pass is held until it ends, and no longer. Its steps hold the runtime it is for and what its
  build read: held past its end, a runtime no longer served was never freed, and a process that
  opened and deleted demo sandboxes grew by each one's whole model until the machine's memory ran
  out (REQ-2006, REQ-2149; Docker Image run 49225080847);
* at lifespan startup (``run_lifecycle_work``'s rule: off a connection loop) the build runs its
  pass itself, up to the warm-up, so boot stays ordered and a failure there fails the boot build.

What a request reads between a build's answer and its pass is stated where the phases are
defined (``app._after_answer_steps``).
"""

# Requirements: REQ-1914, REQ-2129

from __future__ import annotations

import concurrent.futures
import contextvars
import logging
import threading
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass, field

from provisa.api import rebuild_trace
from provisa.core.connection_loop import spawn_background
from provisa.core.runtime_gone import RuntimeNotBuilt, left_to_the_next_runtime

log = logging.getLogger(__name__)

#: A pass that took this long is logged at WARNING, as a slow build is.
SLOW_PASS_S = 2.0


@dataclass
class Pass:
    """One build's after-answer work: a step per phase of ``rebuild_trace.AFTER_PHASES``."""

    record: rebuild_trace.AfterAnswer
    steps: dict[str, Callable[[], Awaitable[None]]]
    answered: float = field(default_factory=time.perf_counter)
    _began: float | None = None
    _running: bool = False
    _done: int = 0  # the phases it has run

    def __post_init__(self) -> None:
        if tuple(self.steps) != rebuild_trace.AFTER_PHASES:
            raise ValueError(
                f"a pass runs the after-answer phases in order {rebuild_trace.AFTER_PHASES}, "
                f"not {tuple(self.steps)}"
            )

    @property
    def key(self) -> str:
        """The runtime it is the pass of, as the runtime is registered (``runtime_key``)."""
        return self.record.runtime

    @property
    def ended(self) -> bool:
        return self.record.outcome != rebuild_trace.PENDING


_guard = threading.Lock()
_latest: dict[str, Pass] = {}  # the newest build's pass, per runtime, until it ends
_draining: dict[str, concurrent.futures.Future[None]] = {}  # the worker running a runtime's passes
#: The runtimes whose passes wait for :func:`after_an_open`, each with the org and environment its
#: build ran bound to, which its pass runs bound to.
_waiting: dict[str, contextvars.Context] | None = None


def publish(new: Pass, *, claimed: bool = False) -> None:
    """``new``'s build has published its model: it is the runtime's pass, and the pass of every
    build before it is superseded. One that is not running ends here; one that is running finds
    out before its next phase (:func:`run`). ``claimed``: the caller runs it itself, next, so no
    worker takes it in between."""
    with _guard:
        new._running = claimed
        old = _latest.get(new.key)
        _latest[new.key] = new
        if old is not None and not old.ended and not old._running:
            _end(old, rebuild_trace.SUPERSEDED)


def superseded(held: Pass) -> bool:
    with _guard:
        return _latest.get(held.key) is not held


def _end(held: Pass, outcome: str) -> None:
    """``held`` has ended so, and is let go. Called with ``_guard`` held."""
    record = held.record
    now = time.perf_counter()
    began = held._began if held._began is not None else now
    record.waited_s = began - held.answered
    record.took_s = now - began
    if outcome == rebuild_trace.SUPERSEDED:
        record.stopped_before = rebuild_trace.AFTER_PHASES[held._done]
    record.outcome = outcome
    if _latest.get(held.key) is held:
        del _latest[held.key]
    rebuild_trace.pass_ended(record, slow_s=SLOW_PASS_S)


async def run(held: Pass, *, before: str | None = None) -> None:
    """Run ``held``'s phases in order from where it stands, to its end or to the phase ``before``.
    It stops before a phase once a newer build has superseded it. A phase that raises ends it,
    recorded with the phase, and raises here."""
    with _guard:
        if held.ended:
            return
        held._running = True
        if held._began is None:
            held._began = time.perf_counter()
    try:
        for name in rebuild_trace.AFTER_PHASES[held._done :]:
            if name == before:
                return
            if superseded(held):
                return
            began = time.perf_counter()
            try:
                await held.steps[name]()
            except RuntimeNotBuilt as gone:
                # The runtime this pass is for was dropped while it ran: the one built in its
                # place runs its own pass.
                held.record.phases.append((name, time.perf_counter() - began))
                left_to_the_next_runtime(gone, f"the after-answer pass ({name})")
                with _guard:
                    _end(held, rebuild_trace.SUPERSEDED)
                return
            except BaseException as failure:
                held.record.phases.append((name, time.perf_counter() - began))
                held.record.failed_in = name
                held.record.error = repr(failure)
                with _guard:
                    _end(held, rebuild_trace.FAILED)
                raise
            held.record.phases.append((name, time.perf_counter() - began))
            held._done += 1
        with _guard:
            _end(held, rebuild_trace.RAN)
    finally:
        with _guard:
            held._running = False
            if not held.ended and _latest.get(held.key) is not held:
                _end(held, rebuild_trace.SUPERSEDED)


def start(key: str) -> None:
    """Have the runtime's passes run on a background worker, unless one already is, or once the
    open under way in this process is over (:func:`after_an_open`)."""
    with _guard:
        if _waiting is not None:
            _waiting[key] = contextvars.copy_context()
            return
        if key in _draining:
            return
        held = _latest.get(key)
        if held is None or held.ended:
            return
        _draining[key] = spawn_background(_drain(key), name=f"after-answer pass {key}")


async def _drain(key: str) -> None:
    """Run the runtime's newest pass, and then any published meanwhile, until none is left or the
    build that published it is running it itself; that build starts a worker for what it leaves."""
    try:
        while True:
            with _guard:
                held = _latest.get(key)
                if held is None or held.ended or held._running:
                    del _draining[key]
                    return
            try:
                await run(held)
            except Exception:
                # Recorded on the pass (``failed_in``, ``error``). The build it follows was
                # answered and stands; the next build's pass runs every phase again.
                log.exception(
                    "after-answer pass of %s failed in %s; %s",
                    key,
                    held.record.failed_in,
                    held.record.line(),
                )
    except BaseException:
        # Cancelled (shutdown): the worker is gone, so a later build starts another.
        with _guard:
            _draining.pop(key, None)
        raise


@contextmanager
def after_an_open() -> Iterator[None]:  # REQ-2006
    """Held while a demo sandbox's own process finishes its open: the passes of its builds start
    when it is over, failed or not. None of them governs what its visitor reads, and run beside
    the open each took its time from it, on the one interpreter."""
    global _waiting
    with _guard:
        if _waiting is not None:
            raise RuntimeError("a sandbox's own process finishes one open")
        _waiting = {}
    try:
        yield
    finally:
        with _guard:
            waited, _waiting = _waiting, None
        for key, context in waited.items():
            context.run(start, key)


def pending() -> int:
    """How many runtimes' newest passes have not ended: what their builds derive after the answer
    (the role surfaces' warm-up among it) is still to be made."""
    with _guard:
        return len(_latest)


def draining(key: str) -> concurrent.futures.Future[None] | None:
    """The worker running the runtime's passes now, done once none is left; None when idle."""
    with _guard:
        return _draining.get(key)


@asynccontextmanager
async def quiesced(org_id: str, env: str) -> AsyncIterator[None]:  # REQ-2006, REQ-2068
    """Held while work must meet no write of one environment's runtime of an org: its rebuild
    lock, taken once the pass of the last build published has run. No rebuild starts while it is
    held, so no pass is published after it; one the config watcher began before finishes first.

    * An org being destroyed drops its schemas under it: dropped under a running rebuild, the
      rebuild's notify-trigger install (CREATE OR REPLACE FUNCTION in the org's schema) and DROP
      SCHEMA ... CASCADE deadlocked on the catalog.
    * A demo template's seed is written under it (demo_replicas.export_seed): the pass's entity
      view builds drop and make their stage tables in the replica store the seed is copied from,
      so a table listed for the copy was gone when it was read (ui-core-provisioning, e2e-core
      runs 50559335304 and 50668446453)."""
    import asyncio

    from provisa.api.app import _rebuild_lock
    from provisa.api.org_runtime import runtime_key
    from provisa.core.request_context import (
        reset_current_env,
        reset_current_org,
        set_current_env,
        set_current_org,
    )

    # The lock is the runtime's, keyed by the org and environment bound (``_rebuild_lock``).
    org_token = set_current_org(org_id)
    env_token = set_current_env(env)
    try:
        lock = _rebuild_lock()
    finally:
        reset_current_env(env_token)
        reset_current_org(org_token)
    async with lock:
        # The pass of the last build published, started here if its build has not started it yet,
        # and awaited either way.
        key = runtime_key(org_id, env)
        start(key)
        running = draining(key)
        if running is not None:
            await asyncio.wrap_future(running)
        yield
