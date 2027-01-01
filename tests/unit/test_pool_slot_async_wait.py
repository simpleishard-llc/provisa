# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 5b0e6f0a-3c1d-4e57-9a86-d2f47c81b9e3
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1882, REQ-1900: a coroutine waiting for a control-plane connection leaves its loop running.

The wait blocked the loop's thread, so a coroutine of the same loop that held the connection could
not give it back: every such wait ended in ``PoolBusy``. The wait is now the coroutine's alone, with
the same limit on the pool, the same bound on the wait and the same refusal."""

# Requirements: REQ-1882, REQ-1900, REQ-1905

from __future__ import annotations

import asyncio
import threading
import time

import pytest
from sqlalchemy import create_engine
from sqlalchemy.pool import QueuePool, StaticPool

from provisa.core import database, request_deadline

pytestmark = [pytest.mark.unit]


def _db(tmp_path, **pool) -> database.Database:
    options = pool or {"poolclass": QueuePool, "pool_size": 1, "max_overflow": 0}
    engine = create_engine(
        f"sqlite:///{tmp_path / 'plane.db'}",
        connect_args={"check_same_thread": False},
        **options,
    )
    return database.Database(engine, "model")


async def _take(db: database.Database, wait: float = 5.0) -> int:
    with database.checkout_wait(wait):
        async with db.acquire() as conn:
            return await conn.fetchval("SELECT 1")


async def _waiting(db: database.Database, count: int = 1) -> None:
    """Until ``count`` coroutines wait for a slot of ``db``."""
    async with asyncio.timeout(5):
        while len(database._gate_for(db.engine)._waiters) != count:
            await asyncio.sleep(0.01)


async def test_a_waiting_coroutine_leaves_the_loop_running_and_gets_the_freed_slot(tmp_path):
    db = _db(tmp_path)
    held, release = asyncio.Event(), asyncio.Event()
    ticks = 0

    async def hold() -> None:
        async with db.acquire():
            held.set()
            await release.wait()

    async def tick() -> None:
        nonlocal ticks
        while ticks < 20:
            await asyncio.sleep(0.005)
            ticks += 1
        release.set()  # only a loop that kept running gets here

    holder = asyncio.create_task(hold())
    await held.wait()
    waiter = asyncio.create_task(_take(db, wait=2.0))
    await asyncio.gather(holder, waiter, tick())
    assert waiter.result() == 1
    assert ticks == 20


async def test_a_wait_past_its_bound_is_refused_as_busy_with_the_loop_running(tmp_path):
    db = _db(tmp_path)
    ticks = 0

    async def tick() -> None:
        nonlocal ticks
        while True:
            await asyncio.sleep(0.01)
            ticks += 1

    async with db.acquire():
        ticker = asyncio.create_task(tick())
        with pytest.raises(
            database.PoolBusy, match=r"^no control-plane connection freed within 0\.4s$"
        ):
            await _take(db, wait=0.4)
        ticker.cancel()
    assert ticks > 1
    assert await _take(db) == 1


async def test_the_pool_lends_no_more_than_its_size(tmp_path):
    db = _db(tmp_path, poolclass=QueuePool, pool_size=1, max_overflow=1)
    out = most = 0

    async def use() -> None:
        nonlocal out, most
        async with db.acquire():
            out += 1
            most = max(most, out)
            await asyncio.sleep(0.005)
            out -= 1

    with database.checkout_wait(5.0):
        await asyncio.gather(*(use() for _ in range(12)))
    assert most == 2


async def test_a_slot_a_thread_gives_back_wakes_the_coroutine(tmp_path):
    db = _db(tmp_path)
    held, release = threading.Event(), threading.Event()

    def hold() -> None:
        with database.bounded_connection(db.engine):
            held.set()
            release.wait(10)

    thread = threading.Thread(target=hold)
    thread.start()
    held.wait(10)
    waiter = asyncio.create_task(_take(db))
    await _waiting(db)
    release.set()
    assert await waiter == 1
    thread.join()


async def test_the_one_connection_of_an_in_memory_store_is_waited_for_too(tmp_path):
    db = _db(tmp_path, poolclass=StaticPool)
    held, release = threading.Event(), threading.Event()

    def hold() -> None:
        with database.bounded_connection(db.engine):
            held.set()
            release.wait(10)

    thread = threading.Thread(target=hold)
    thread.start()
    held.wait(10)
    waiter = asyncio.create_task(_take(db))
    await _waiting(db)
    release.set()
    assert await waiter == 1
    thread.join()
    async with db.acquire(), db.acquire():  # the thread holding it takes it again
        pass


async def test_a_cancelled_wait_takes_no_slot_and_leaves_no_waiter(tmp_path):
    db = _db(tmp_path)
    async with db.acquire():
        gone, stays = asyncio.create_task(_take(db)), asyncio.create_task(_take(db))
        await _waiting(db, 2)
        gone.cancel()
        with pytest.raises(asyncio.CancelledError):
            await gone
        await _waiting(db, 1)
    assert await stays == 1
    assert database._gate_for(db.engine)._waiters == []
    assert await _take(db) == 1


async def test_a_wait_ends_at_once_when_the_request_is_ended_early(tmp_path):
    db = _db(tmp_path)

    async def request() -> None:
        dl = request_deadline.Deadline(45.0)
        request_deadline.bind(dl)
        try:
            asyncio.get_running_loop().call_later(0.05, dl.expire, "the client left")
            await _take(db, wait=30.0)
        finally:
            dl.stop()

    async with db.acquire():
        started = time.monotonic()
        with pytest.raises(TimeoutError, match="request cancelled: the client left"):
            await asyncio.create_task(request())
        assert time.monotonic() - started < 10
    assert await _take(db) == 1


def test_with_no_loop_running_the_wait_blocks_its_thread(tmp_path):
    """A surface that runs a coroutine to its end on its own thread, with no event loop."""
    db = _db(tmp_path)
    held, release = threading.Event(), threading.Event()

    def hold() -> None:
        with database.bounded_connection(db.engine):
            held.set()
            release.wait(10)

    thread = threading.Thread(target=hold)
    thread.start()
    held.wait(10)
    threading.Timer(0.1, release.set).start()
    taking = _take(db)
    with pytest.raises(StopIteration) as done:
        taking.send(None)
    assert done.value.value == 1
    thread.join()
