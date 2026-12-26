# Copyright (c) 2026 Kenneth Stott
# Canary: 8a3f6c21-7d4e-4b19-9e52-3c0d1f7a6b84
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Background work never runs on the process (front) loop (REQ-1882, amended 2026-09-29).

Detached work runs on background worker threads with their own connection loops; delayed work
waits on a timer thread, not a worker; long-lived loops get their own thread; APScheduler jobs run
on workers too. The process loop keeps relaying request I/O while any of them blocks."""

# Requirements: REQ-1882, REQ-2149

from __future__ import annotations

import asyncio
import contextvars
import gc
import importlib
import logging
import threading
import time
import weakref
from types import SimpleNamespace

import pytest

from provisa.core import connection_loop as cl_mod
from provisa.core.connection_loop import (
    DEFAULT_BACKGROUND_WORKERS,
    BackgroundShuttingDown,
    cancel_background,
    configure_background_workers,
    reopen_background,
    shutdown_background,
    spawn_after,
    spawn_background,
    spawn_long_lived,
)

pytestmark = pytest.mark.asyncio

_probe: contextvars.ContextVar[str | None] = contextvars.ContextVar("bg_probe", default=None)


@pytest.fixture(autouse=True)
def fresh_background():
    shutdown_background(timeout=5)
    configure_background_workers(DEFAULT_BACKGROUND_WORKERS)
    yield
    shutdown_background(timeout=5)
    configure_background_workers(DEFAULT_BACKGROUND_WORKERS)


async def _tick_while(fut, interval: float = 0.05) -> int:
    ticks = 0
    wrapped = asyncio.wrap_future(fut)
    while not wrapped.done():
        await asyncio.sleep(interval)
        ticks += 1
    await wrapped
    return ticks


async def test_a_blocking_background_task_does_not_block_the_process_loop():
    ran_on: list[int] = []

    async def _blocking() -> None:
        ran_on.append(threading.get_ident())
        time.sleep(1.0)  # a synchronous control-plane / engine call

    started = time.monotonic()
    ticks = await _tick_while(spawn_background(_blocking(), name="blocking"))

    assert time.monotonic() - started >= 1.0
    assert ticks >= 10  # the process loop kept ticking every 50ms throughout the 1s block
    assert ran_on and ran_on[0] != threading.get_ident()


async def test_the_spawned_task_sees_the_callers_context():
    seen: list[str | None] = []

    async def _read() -> None:
        seen.append(_probe.get())

    token = _probe.set("org-42")
    try:
        fut = spawn_background(_read(), name="ctx")
    finally:
        _probe.reset(token)
    await asyncio.wrap_future(fut)
    assert seen == ["org-42"]


async def test_a_failure_is_logged_with_the_task_name(caplog):
    async def _boom() -> None:
        raise RuntimeError("kaput")

    with caplog.at_level(logging.ERROR, logger="provisa.core.connection_loop"):
        await asyncio.wrap_future(spawn_background(_boom(), name="named-job"))

    assert any(
        "background task named-job failed" in r.getMessage() and r.exc_info for r in caplog.records
    )


async def test_a_delayed_task_does_not_hold_a_worker_during_its_delay():
    shutdown_background(timeout=5)
    configure_background_workers(1)  # one worker: a sleeping delay would starve everything else
    order: list[str] = []
    done = threading.Event()

    async def _delayed() -> None:
        order.append("delayed")
        done.set()

    async def _immediate() -> None:
        order.append("immediate")

    started = time.monotonic()
    spawn_after(1.0, _delayed(), name="delayed-drop")
    await asyncio.wrap_future(spawn_background(_immediate(), name="immediate"))
    assert not done.is_set()  # ran before the delay ended — the delay pinned no worker
    assert await asyncio.to_thread(done.wait, 5)
    assert order == ["immediate", "delayed"]
    assert time.monotonic() - started >= 1.0


async def test_work_submitted_before_the_shutdown_reopens_is_refused():
    """REQ-1316: the app's shutdown closes its databases and engines after background work has
    stopped. Work submitted in between (a callback the process loop runs while the shutdown
    awaits) is refused until the shutdown reopens it, never started on a fresh pool that would
    open a connection after they closed."""
    ran: list[str] = []

    async def _late() -> None:
        ran.append("ran")

    shutdown_background(timeout=5, reopen=False)
    with pytest.raises(BackgroundShuttingDown):
        spawn_background(_late(), name="late")
    with pytest.raises(BackgroundShuttingDown):
        spawn_after(0, _late(), name="late-delayed")
    assert cl_mod._bg_pool is None, "a refused submission started no pool"  # noqa: SLF001
    reopen_background()
    await asyncio.wrap_future(spawn_background(_late(), name="after-reopen"))
    assert ran == ["ran"]


async def test_delayed_entries_not_yet_due_are_dropped_at_shutdown(caplog):
    ran: list[str] = []

    async def _later() -> None:
        ran.append("ran")

    spawn_after(60, _later(), name="far-future")
    with caplog.at_level(logging.WARNING, logger="provisa.core.connection_loop"):
        shutdown_background(timeout=5)
    assert ran == []
    assert any("far-future" in r.getMessage() for r in caplog.records)


async def test_running_work_is_cancelled_and_has_ended_when_shutdown_returns():
    """What a running task uses closes once shutdown returns (the lifespan closes its pools and
    engines next), so the task is cancelled and its own cleanup has run by then -- not left
    streaming from a Flight client, or connecting through a pool, that is about to close."""
    started = threading.Event()
    events: list[str] = []

    async def _long_build() -> None:
        started.set()
        try:
            for _ in range(10_000):
                await asyncio.sleep(0.01)  # one batch at a time, as a replica build streams
            events.append("finished")
        finally:
            events.append("cleaned up")

    spawn_background(_long_build(), name="replica-build")
    assert await asyncio.to_thread(started.wait, 5)
    began = time.monotonic()
    await asyncio.to_thread(shutdown_background, 30)
    assert events == ["cleaned up"]
    assert time.monotonic() - began < 5  # cancelled, not waited out


@pytest.mark.parametrize("submit", ["spawn_background", "spawn_after", "spawn_long_lived"])
async def test_work_submitted_while_shutdown_runs_is_refused_and_never_runs_after_it(
    caplog, submit
):
    """A task still running when shutdown begins (the config watcher mid-reload, whose control-plane
    read blocks its thread so the cancel lands only at its next await) may submit more work: a
    replica reload spawns its convergence. Shutdown has already taken the pool and the timer, so
    that submission is refused by name -- never run on a fresh pool after shutdown returns, where it
    reopened control-plane connections the lifespan had already disposed (release 510: two backends
    left connected after an in-process app's shutdown)."""
    entered = threading.Event()
    ran: list[str] = []

    async def _converge() -> None:
        ran.append("converged")

    async def _watcher() -> None:
        entered.set()
        time.sleep(0.5)  # a blocking control-plane read: shutdown begins meanwhile
        coro = _converge()
        if submit == "spawn_background":
            spawn_background(coro, name="replica-converge")
        elif submit == "spawn_after":
            spawn_after(0, coro, name="replica-converge")
        else:
            spawn_long_lived(coro, name="replica-converge")
        await asyncio.sleep(0)

    spawn_long_lived(_watcher(), name="config-watch")
    assert await asyncio.to_thread(entered.wait, 5)
    with caplog.at_level(logging.ERROR, logger="provisa.core.connection_loop"):
        await asyncio.to_thread(shutdown_background, 5)
    await asyncio.sleep(0.5)  # anything submitted on a fresh pool would have run by now
    assert ran == []
    assert any(
        r.exc_info is not None
        and isinstance(r.exc_info[1], cl_mod.BackgroundShuttingDown)
        and "replica-converge" in str(r.exc_info[1])
        for r in caplog.records
    ), [r.getMessage() for r in caplog.records]
    # Once shutdown has returned, a later start (a test re-running the lifespan) submits again.
    await asyncio.wait_for(asyncio.wrap_future(spawn_background(_converge(), name="next")), 5)
    assert ran == ["converged"]


async def test_a_task_cancelled_by_name_ends_and_others_run_on():
    """Work keyed to something going away (a deleted source's catalog walk) is stopped by its
    name: the named task is cancelled at its next await and its future is done once it ended; a
    queued one of that name never starts; a task of another name is left running."""
    configure_background_workers(1)
    started = threading.Event()
    release = threading.Event()
    events: list[str] = []

    async def _walk(label: str) -> None:
        started.set()
        try:
            while not release.is_set():
                await asyncio.sleep(0.01)
            events.append(f"{label} finished")
        finally:
            events.append(f"{label} ended")

    running = spawn_background(_walk("gone"), name="catalog-index:org:gone")
    assert await asyncio.to_thread(started.wait, 5)
    queued = spawn_background(_walk("queued"), name="catalog-index:org:gone")
    other = spawn_background(_walk("kept"), name="catalog-index:org:kept")

    stopped = cancel_background("catalog-index:org:gone")

    assert stopped == [running]
    assert queued.cancelled()
    await asyncio.wait_for(asyncio.wrap_future(running), 5)
    assert events == ["gone ended"]
    release.set()
    await asyncio.wait_for(asyncio.wrap_future(other), 5)
    assert events == ["gone ended", "kept finished", "kept ended"]
    assert cancel_background("catalog-index:org:gone") == []


async def test_a_long_lived_loop_runs_on_its_own_thread_and_stops_at_shutdown():
    beats: list[int] = []

    async def _forever() -> None:
        while True:
            beats.append(threading.get_ident())
            await asyncio.sleep(0.02)

    handle = spawn_long_lived(_forever(), name="heartbeat")
    await asyncio.sleep(0.2)
    assert beats and beats[0] != threading.get_ident()
    assert not handle.done()

    await asyncio.to_thread(shutdown_background, 5)
    assert handle.done()


async def test_a_long_lived_handle_cancels_and_is_awaitable_from_a_loop():
    async def _forever() -> None:
        while True:
            await asyncio.sleep(0.02)

    handle = spawn_long_lived(_forever(), name="cancellable")
    await asyncio.sleep(0.05)
    handle.cancel()
    assert await handle.wait(5)


async def test_scheduled_jobs_run_on_a_worker_not_the_scheduler_loop():
    from apscheduler.events import EVENT_JOB_EXECUTED

    from provisa.scheduler.executor import background_scheduler

    ran_on: list[int] = []
    executed = threading.Event()

    async def _job() -> None:
        ran_on.append(threading.get_ident())
        time.sleep(0.5)  # blocking, as a real refresh tick would be

    scheduler = background_scheduler()
    scheduler.add_listener(lambda _: executed.set(), EVENT_JOB_EXECUTED)
    scheduler.start()
    try:
        scheduler.add_job(_job, id="probe")
        loop_ident = threading.get_ident()
        ticks = 0
        deadline = time.monotonic() + 5
        while not executed.is_set() and time.monotonic() < deadline:
            await asyncio.sleep(0.05)
            ticks += 1
        assert executed.is_set()
        assert ran_on and ran_on[0] != loop_ident
        assert ticks >= 8  # the scheduler's loop ticked through the job's 0.5s block
    finally:
        scheduler.shutdown(wait=False)


async def test_resizing_a_running_pool_is_refused():
    await asyncio.wrap_future(spawn_background(asyncio.sleep(0), name="start-pool"))
    with pytest.raises(RuntimeError, match="configure it before first use"):
        configure_background_workers(DEFAULT_BACKGROUND_WORKERS + 1)
    assert cl_mod._bg_workers == DEFAULT_BACKGROUND_WORKERS


async def test_run_on_own_thread_returns_result_on_a_separate_thread_in_parallel():
    """REQ-1882: fanned-out units each run on their own thread + loop, in parallel, and the
    future carries each unit's result or exception."""
    import asyncio
    import threading

    from provisa.core.connection_loop import run_on_own_thread

    caller = threading.get_ident()
    both_running = threading.Barrier(2)

    async def _unit(value: int) -> tuple[int, int]:
        both_running.wait(timeout=5)  # blocks this unit's thread; proves the two run in parallel
        return value, threading.get_ident()

    async def _boom() -> None:
        raise ValueError("unit failed")

    a = run_on_own_thread(lambda: _unit(1), name="unit-a")
    b = run_on_own_thread(lambda: _unit(2), name="unit-b")
    (va, ta), (vb, tb) = await asyncio.gather(asyncio.wrap_future(a), asyncio.wrap_future(b))
    assert (va, vb) == (1, 2)
    assert ta != tb and caller not in (ta, tb)
    with pytest.raises(ValueError, match="unit failed"):
        await asyncio.wrap_future(run_on_own_thread(_boom, name="unit-boom"))


_STUCK_AT_EXIT = r"""
import asyncio, logging, threading, time
from provisa.core import connection_loop as cl
logging.basicConfig(level=logging.WARNING, format="%(message)s")
started = threading.Event()
def _block():
    started.set()
    time.sleep(120)  # a driver call that never returns in time: no await, nothing to cancel
async def _stuck():
    await asyncio.to_thread(_block)  # runs inline on the worker's own thread
cl.spawn_background(_stuck(), name="stuck-build")
assert started.wait(10)
cl.shutdown_background(timeout=0.5)
print("shutdown returned", flush=True)
"""


async def test_a_task_still_running_past_the_shutdown_bound_does_not_keep_the_process_alive():
    """Shutdown gives running background work ``timeout`` seconds and logs what did not end; the
    process must then exit. A worker stuck in a blocking call (a source connect, a server it waits
    for) is not joined at interpreter exit: joined, it held the process for as long as the call
    took -- a Ctrl+C that never completed."""
    import subprocess
    import sys

    began = time.monotonic()
    done = subprocess.run(
        [sys.executable, "-c", _STUCK_AT_EXIT],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    took = time.monotonic() - began
    assert done.returncode == 0, done.stdout + done.stderr
    assert "shutdown returned" in done.stdout
    assert "shutdown: 1 background task(s) still running: ['stuck-build']" in done.stderr
    assert took < 30, f"the process took {took:.0f}s to exit after its shutdown returned"


async def test_an_idle_worker_keeps_nothing_of_the_work_it_finished():
    """REQ-2149: work is submitted in a copy of its caller's context, which can hold an org's whole
    runtime; a worker waiting for more work kept the last one's until it was given another."""

    class _Runtime: ...

    bound: contextvars.ContextVar[_Runtime] = contextvars.ContextVar("bg_bound")
    runtime = _Runtime()
    gone = weakref.ref(runtime)

    async def _work() -> None: ...

    ctx = contextvars.copy_context()
    ctx.run(bound.set, runtime)
    await asyncio.wrap_future(ctx.run(lambda: spawn_background(_work(), name="done")))
    del ctx, runtime
    deadline = time.monotonic() + 2
    while gone() is not None and time.monotonic() < deadline:
        await asyncio.sleep(0.02)  # the worker ends its turn just after the future resolves
        gc.collect()
    assert gone() is None


@pytest.mark.parametrize(
    ("module", "each"),
    [
        ("provisa.api.admin.term_finding_router", "give_up_on_left_behind"),
        ("provisa.api.graph_session", "sweep"),
        ("provisa.pgwire.temp_keeper", "_reap_here"),
    ],
)
async def test_a_keeper_waiting_for_its_next_pass_holds_no_runtime(monkeypatch, module, each):
    """REQ-2149: a keeper's loop held the last runtime it looked at until its next pass."""

    class _Runtime:
        org_id = "sbx1"
        env = "prod"

    looked_at: list[str] = []

    async def _look(*_args):
        looked_at.append(each)
        return []

    keeper = importlib.import_module(module)
    monkeypatch.setattr(keeper, each, _look)
    served = [_Runtime()]
    gone = weakref.ref(served[0])
    state = SimpleNamespace(
        org_registry=SimpleNamespace(runtimes=lambda: list(served)), model_db=None
    )
    task = asyncio.ensure_future(keeper.keep(state))
    await asyncio.sleep(0.05)
    assert looked_at == [each]
    served.clear()
    gc.collect()
    assert gone() is None
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


async def test_what_the_pools_keep_idle_is_let_go_and_what_works_goes_on():
    """REQ-2149: more jobs due at one time than ever before leave their workers and loops behind,
    idle. Let go before the process is measured, they do not read as a leak."""
    together = threading.Barrier(4)
    hold = threading.Event()

    async def _job() -> None:
        together.wait(10)

    async def _under_way() -> None:
        assert hold.wait(30)

    def _workers() -> int:
        return sum(t.name.startswith("provisa-bg_") for t in threading.enumerate())

    jobs = [spawn_background(_job(), name="due-together") for _ in range(4)]
    for job in jobs:
        await asyncio.wrap_future(job)
    assert _workers() == 4
    assert cl_mod.LOOP_POOL.idle_count() >= 4
    await asyncio.to_thread(cl_mod.release_idle, 5.0)
    assert _workers() == 0
    assert cl_mod.LOOP_POOL.idle_count() == 0

    running = spawn_background(_under_way(), name="under-way")
    try:
        await asyncio.to_thread(cl_mod.release_idle, 0.2)
        assert _workers() == 1  # it is not idle
    finally:
        hold.set()
    await asyncio.wrap_future(running)
    # The next work starts a worker again.
    again: list[str] = []

    async def _named() -> None:
        again.append(threading.current_thread().name)

    await asyncio.wrap_future(spawn_background(_named(), name="again"))
    assert again and again[0].startswith("provisa-bg_")


async def test_a_worker_whose_work_has_just_ended_is_let_go_with_the_idle_ones():
    """REQ-2149: the work's end is seen (its future done, nothing under way) while its worker is
    still handing the result over. That worker is already one with nothing to do, so letting go of
    the idle ones then lets it go too (main Unit Tests run 51966649243 kept it: ``assert 1 == 0``)."""
    resolved = threading.Event()
    go = threading.Event()

    async def _job() -> None:
        assert go.wait(10)  # ends only once the callback below is in place

    def _handing_over(_fut) -> None:
        assert threading.current_thread().name.startswith("provisa-bg_")
        resolved.set()
        time.sleep(0.3)  # the worker is still in the future's callbacks

    def _workers() -> int:
        return sum(t.name.startswith("provisa-bg_") for t in threading.enumerate())

    job = spawn_background(_job(), name="just-ended")
    job.add_done_callback(_handing_over)
    go.set()
    assert await asyncio.to_thread(resolved.wait, 5)
    await asyncio.to_thread(cl_mod.release_idle, 5.0)
    assert _workers() == 0
