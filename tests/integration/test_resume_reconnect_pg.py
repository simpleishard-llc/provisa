# Copyright (c) 2026 Kenneth Stott
# Canary: 8d2f6a41-c35e-4b97-a0d1-5e9c7b3f2a68
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Every control-plane connection a process keeps recovers by itself when the server ends its
session mid-use (REQ-2006), as after this VM resumed from a suspend and its peer had given up on
it: the push listeners' delta claim, a request's pooled connection cut inside its transaction,
the scheduler holder's claim and a LISTEN connection. Nothing needs a restart, and no statement
meets PendingRollbackError ("Can't reconnect until invalid transaction is rolled back")."""

# Requirements: REQ-2006, REQ-1915, REQ-1900

from __future__ import annotations

import asyncio
import os
import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.exc import OperationalError

from provisa.core import database
from provisa.core.database import Database, create_engine_from_url
from provisa.federation import replica_locks
from provisa.federation.replica_locks import BuildLocks, replica_write_lock
from provisa.scheduler.holder import SchedulerHolder

pytestmark = [pytest.mark.integration]

_URL = (
    f"postgresql+psycopg://{os.environ.get('PG_USER', 'provisa')}"
    f":{os.environ.get('PG_PASSWORD', 'provisa')}"
    f"@{os.environ.get('PG_HOST', 'localhost')}:{os.environ.get('PG_PORT', '5432')}"
    f"/{os.environ.get('PG_DATABASE', 'provisa')}"
)
ORG = f"org{uuid.uuid4().hex[:8]}"
KEY = ("src", "public", "orders")


def _terminate(pid: int) -> None:
    """End backend ``pid`` from the server's side and wait until it has gone."""
    engine = create_engine_from_url(_URL, pool_size=1, max_overflow=0)
    try:
        with engine.connect() as conn:
            assert conn.execute(text("SELECT pg_terminate_backend(:pid, 5000)"), {"pid": pid})
    finally:
        engine.dispose()


@pytest.fixture
def delta_claims(monkeypatch):
    monkeypatch.setattr(replica_locks, "_delta_claims", {})
    monkeypatch.setattr(replica_locks, "_DELTA_POLL_S", 0.01)
    yield
    replica_locks.drop_delta_claims()


async def test_push_listener_deltas_survive_their_session_ending_mid_lock(delta_claims):
    """A push listener lands each batch under its replica's lock, on the process's one delta
    claim. The server ends that session while a batch holds the lock, and again between batches:
    every later batch takes its lock on a new session."""
    async with replica_write_lock(_URL, ORG, KEY):
        pid = replica_locks._delta_claims[_URL]._conn.execute(text("SELECT pg_backend_pid()"))
        _terminate(pid.scalar())
    async with replica_write_lock(_URL, ORG, KEY):
        pass
    _terminate(
        replica_locks._delta_claims[_URL]._conn.execute(text("SELECT pg_backend_pid()")).scalar()
    )
    for _ in range(3):
        async with replica_write_lock(_URL, ORG, KEY):
            probe = BuildLocks(_URL).claim()
            try:
                assert not probe.try_replica(ORG, KEY), "the batch does not hold its lock"
            finally:
                probe.close()


async def test_a_request_cut_inside_its_transaction_leaves_the_next_one_served():
    engine = create_engine_from_url(_URL, pool_size=2, max_overflow=0)
    db = Database(engine, name="probe")
    try:
        with pytest.raises(OperationalError):
            async with db.acquire() as conn:
                async with conn.transaction():
                    _terminate(await conn.fetchval("SELECT pg_backend_pid()"))
                    await conn.fetchval("SELECT 1")
        for _ in range(3):
            assert await db.fetchval("SELECT 1") == 1
    finally:
        engine.dispose()


def test_the_scheduler_holder_claims_again_on_a_new_session():
    holder = SchedulerHolder(_URL, f"scope-{uuid.uuid4().hex[:8]}")
    try:
        assert holder.holds()
        _terminate(holder._conn.execute(text("SELECT pg_backend_pid()")).scalar())
        holder.holds()  # the firing that finds its session gone
        assert holder.holds() and holder.holds()
    finally:
        holder.close()


async def test_a_listen_connection_ended_by_the_server_listens_again(monkeypatch):
    monkeypatch.setattr(database, "_LISTENER_RETRY_S", 0.05)
    engine = create_engine_from_url(_URL, pool_size=2, max_overflow=0)
    db = Database(engine, name="listen")
    channel = f"ch_{uuid.uuid4().hex[:8]}"
    got: asyncio.Queue = asyncio.Queue()
    await db.add_listener(channel, lambda _db, _pid, _ch, payload: got.put_nowait(payload))
    listener = db._pg_listener()

    async def notified(payload: str) -> str:
        for _ in range(100):
            await db.execute(f"SELECT pg_notify('{channel}', '{payload}')")
            try:
                return await asyncio.wait_for(got.get(), 0.1)
            except TimeoutError:
                continue
        raise AssertionError(f"no NOTIFY on {channel!r} reached the listener")

    try:
        assert await notified("before") == "before"
        before = listener._conn.info.backend_pid
        _terminate(before)
        assert await notified("after") == "after"
        assert listener._conn.info.backend_pid != before
    finally:
        listener.close()
        engine.dispose()
