# Copyright (c) 2026 Kenneth Stott
# Canary: 3b7e1c52-9a4d-4f08-b6e2-7d51c0a8f934
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A control-plane session that died under a long-lived holder is replaced, never reused
(REQ-2006).

Found on cloud-dev after the sandbox VM resumed from a suspend: the process's one delta claim (the
session every push listener takes its replica's lock on) had died while the VM slept. The first
lock after the resume failed with the disconnect, SQLAlchemy invalidated the connection inside its
transaction, and every later lock on that same connection raised PendingRollbackError ("Can't
reconnect until invalid transaction is rolled back") -- each listener crashed and restarted every
60 s until the container was restarted. Here the server ends those sessions itself
(``pg_terminate_backend``), as a peer that gave up on them does."""

# Requirements: REQ-2006, REQ-1915

from __future__ import annotations

import asyncio
import uuid

import pytest
from sqlalchemy import text

from provisa import vm_resume
from provisa.core.database import Database, create_engine_from_url
from provisa.federation import replica_locks
from provisa.federation.replica_locks import BuildLocks, replica_write_lock
from provisa.scheduler.holder import SchedulerHolder

pytestmark = pytest.mark.unit

# Advisory locks are server-wide and every xdist worker's control plane is a database on one
# server: each worker process names an org of its own.
ORG = f"org{uuid.uuid4().hex[:8]}"
KEY = ("src", "public", "orders")


def _terminate(url: str, pid: int) -> None:
    """End backend ``pid`` from the server's side, and wait until it is gone."""
    engine = create_engine_from_url(url, pool_size=1, max_overflow=0)
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT pg_terminate_backend(:pid, 5000)"), {"pid": pid})
    finally:
        engine.dispose()


def _pid(conn) -> int:
    return conn.execute(text("SELECT pg_backend_pid()")).scalar()


@pytest.fixture
def url(monkeypatch, control_plane):
    monkeypatch.setattr(replica_locks, "_delta_claims", {})
    monkeypatch.setattr(replica_locks, "_DELTA_POLL_S", 0.01)
    yield control_plane.url
    replica_locks.drop_delta_claims()


async def test_a_delta_after_its_claims_session_died_takes_a_fresh_one(url):
    async with replica_write_lock(url, ORG, KEY):
        pass
    claim = replica_locks._delta_claims[url]
    _terminate(url, _pid(claim._conn))
    # Every later delta finds its lock, on a new session: no disconnect, no PendingRollbackError.
    for _ in range(3):
        async with replica_write_lock(url, ORG, KEY):
            probe = BuildLocks(url).claim()
            try:
                assert not probe.try_replica(ORG, KEY), "the delta does not hold its lock"
            finally:
                probe.close()
    assert replica_locks._delta_claims[url] is not claim


async def test_a_delta_whose_session_died_while_it_held_the_lock_releases_cleanly(url):
    async with replica_write_lock(url, ORG, KEY):
        _terminate(url, _pid(replica_locks._delta_claims[url]._conn))
    # The lock went with its session; the next delta takes it on a new one.
    async with replica_write_lock(url, ORG, KEY):
        pass


async def test_a_resume_drops_the_delta_claims_session(url):
    async with replica_write_lock(url, ORG, KEY):
        pass
    claim = replica_locks._delta_claims[url]
    replica_locks.drop_delta_claims()
    assert url not in replica_locks._delta_claims
    assert claim._conn is None
    async with replica_write_lock(url, ORG, KEY):
        pass


def test_a_request_after_its_pooled_sessions_died_is_served(control_plane):
    engine = create_engine_from_url(control_plane.url, pool_size=2, max_overflow=0)
    db = Database(engine, name="probe")
    try:

        async def pids() -> int:
            return await db.fetchval("SELECT pg_backend_pid()")

        first = asyncio.run(pids())
        _terminate(control_plane.url, first)
        for _ in range(3):
            assert asyncio.run(pids()) != first
    finally:
        engine.dispose()


def test_the_scheduler_holder_takes_its_lock_again_on_a_new_session(control_plane):
    holder = SchedulerHolder(control_plane.url, f"scope-{uuid.uuid4().hex[:8]}")
    try:
        assert holder.holds()
        _terminate(control_plane.url, _pid(holder._conn))
        holder.holds()  # the firing that finds the session gone: not the holder this once
        assert holder.holds() and holder.holds()
    finally:
        holder.close()


def test_a_resume_drops_held_sessions_with_the_pools(monkeypatch):
    """vm_resume.Reconnect drops each engine's pool and then each held session (the delta claims,
    the scheduler holders), once per resume seen."""
    resumed = vm_resume.datetime(2026, 11, 29, tzinfo=vm_resume.UTC)
    monkeypatch.setattr(vm_resume, "resumed_at", lambda: resumed)
    dropped: list[str] = []

    class _Engine:
        def dispose(self) -> None:
            dropped.append("pool")

    reconnect = vm_resume.Reconnect(
        lambda: [_Engine()], sessions=lambda: [lambda: dropped.append("session")]
    )
    assert reconnect.after_resume()
    assert not reconnect.after_resume()
    assert dropped == ["pool", "session"]


async def _notified(db: Database, channel: str, got: asyncio.Queue, payload: str) -> str:
    """NOTIFY ``payload`` on ``channel`` until the listener hands one over (a NOTIFY sent before
    its connection LISTENs again is not delivered)."""
    for _ in range(100):
        await db.execute(f"SELECT pg_notify('{channel}', '{payload}')")
        try:
            return await asyncio.wait_for(got.get(), 0.1)
        except TimeoutError:
            continue
    raise AssertionError(f"no NOTIFY on {channel!r} reached the listener")


@pytest.mark.parametrize("how", ["server ended it", "resume watch replaced it"])
async def test_a_listen_connection_is_replaced_and_listens_again(control_plane, monkeypatch, how):
    from provisa.core import database

    monkeypatch.setattr(database, "_LISTENER_RETRY_S", 0.05)
    engine = create_engine_from_url(control_plane.url, pool_size=2, max_overflow=0)
    db = Database(engine, name="listen")
    channel = f"ch_{uuid.uuid4().hex[:8]}"
    got: asyncio.Queue = asyncio.Queue()
    await db.add_listener(channel, lambda _db, _pid, _ch, payload: got.put_nowait(payload))
    listener = db._pg_listener()
    try:
        assert await _notified(db, channel, got, "before") == "before"
        before = listener._conn.info.backend_pid
        if how == "server ended it":
            _terminate(control_plane.url, before)
        else:
            assert listener.reconnect in database.reconnect_listeners()
            listener.reconnect()
        assert await _notified(db, channel, got, "after") == "after"
        assert listener._conn.info.backend_pid != before
    finally:
        listener.close()
        engine.dispose()


def test_the_resume_watch_names_every_pool_and_kept_session(control_plane, monkeypatch):
    from provisa.api import app_startup
    from provisa.api.app import state
    from provisa.core import database

    store = create_engine_from_url(control_plane.url, pool_size=1, max_overflow=0)
    holder = SchedulerHolder(control_plane.url, f"scope-{uuid.uuid4().hex[:8]}")
    monkeypatch.setattr(state, "_scheduler_holder", holder)
    monkeypatch.setattr(state, "_region_holder", holder)
    db = Database(store, name="listen")
    try:
        assert store in app_startup.resume_engines()
        sessions = app_startup.kept_sessions()
        assert replica_locks.drop_delta_claims in sessions
        assert sessions.count(holder.reconnect) == 1  # one claim, held for both
        assert all(drop in sessions for drop in database.reconnect_listeners())
        del db
    finally:
        holder.close()
        store.dispose()


async def test_a_request_cut_inside_its_transaction_leaves_the_next_one_served(control_plane):
    from sqlalchemy.exc import OperationalError

    engine = create_engine_from_url(control_plane.url, pool_size=2, max_overflow=0)
    db = Database(engine, name="probe")
    try:
        with pytest.raises(OperationalError):
            async with db.acquire() as conn:
                async with conn.transaction():
                    _terminate(control_plane.url, await conn.fetchval("SELECT pg_backend_pid()"))
                    await conn.fetchval("SELECT 1")
        for _ in range(3):
            assert await db.fetchval("SELECT 1") == 1
    finally:
        engine.dispose()
