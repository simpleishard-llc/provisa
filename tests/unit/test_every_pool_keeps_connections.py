# Copyright (c) 2026 Kenneth Stott
# Canary: e9f304b6-0492-4f6b-b2e1-9ab39170e142
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Every connection pool keeps what it opens, up to its maximum, and closes one unused for
``POOL_IDLE_S`` down to its least (REQ-1895, amended 2026-12-14).

SQLAlchemy's pool closes a returned connection once ``pool_size`` are idle, so a pool kept 2 of
10 reconnected on every round of 5 concurrent users. Each pool here is measured the same way: 5
threads each hold one connection at once, 4 rounds over; the connections opened are counted."""

# Requirements: REQ-1895

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from typing import Any

import pytest
from sqlalchemy import Engine, event

_THREADS = 5
_ROUNDS = 4


def _opened_by_rounds(engine: Engine, threads: int) -> int:
    """How many connections ``engine`` opens while ``threads`` threads each hold one at once, 4
    times."""
    opened: list[Any] = []
    event.listen(engine, "connect", lambda con, _rec: opened.append(con))
    at_once = threading.Barrier(threads, timeout=10)
    failures: list[BaseException] = []

    def _use() -> None:
        try:
            for _ in range(_ROUNDS):
                with engine.connect() as conn:
                    conn.exec_driver_sql("SELECT 1")
                    at_once.wait()
                at_once.wait()  # every connection is back before the next round takes one
        except BaseException as exc:  # reported below
            failures.append(exc)
            at_once.abort()

    users = [threading.Thread(target=_use) for _ in range(threads)]
    for thread in users:
        thread.start()
    for thread in users:
        thread.join(30)
    assert not failures, failures
    return len(opened)


def _open(engine: Engine) -> int:
    """The connections ``engine``'s pool holds open now, idle or checked out."""
    return engine.pool.opened()  # type: ignore[attr-defined]


def _after_idle(engine: Engine, seconds: float) -> int:
    """The connections still open once the pool's idle sweep runs ``seconds`` from now."""
    engine.pool.close_idle(time.monotonic() + seconds)  # type: ignore[attr-defined]
    return _open(engine)


def _sqlite(tmp_path, name: str) -> str:
    return f"sqlite:///{tmp_path / name}"


def _keeps_and_closes(
    engine: Engine, least: int, *, threads: int = _THREADS, held: int = 0, measured: bool = False
) -> None:
    """``threads`` users at once, 4 rounds over, open ``threads`` connections, all kept; once
    unused for ``POOL_IDLE_S`` the pool closes them down to ``least``. ``held`` are checked out
    throughout."""
    try:
        if not measured:
            assert _opened_by_rounds(engine, threads) == threads
        from provisa.core.sync_pool import POOL_IDLE_S

        assert _after_idle(engine, POOL_IDLE_S - 1) == threads + held
        assert _after_idle(engine, POOL_IDLE_S + 1) == least
        # A connection the sweep closed is opened again when it is next wanted.
        with engine.connect() as conn:
            assert conn.exec_driver_sql("SELECT 1").scalar() == 1
    finally:
        engine.dispose()


def test_the_control_plane_pool_keeps_its_connections(tmp_path):
    """The control-plane and tenant pools are built from ``pool_min`` 2 and ``pool_max`` 10
    (startup_seed._init_control_planes)."""
    from provisa.core.database import create_engine_from_url

    engine = create_engine_from_url(_sqlite(tmp_path, "cp.db"), pool_size=2, max_overflow=8)
    _keeps_and_closes(engine, 2)


@contextmanager
def _background_process(control_plane) -> Iterator[None]:
    """A process of the server's own in the control plane's database while the block runs, which
    pg_stat_activity lists beside the clients as it does an autovacuum worker. It is a parallel
    worker, which a statement can start."""
    import psycopg

    dsn = control_plane.pg.dsn(control_plane.name)
    with (
        psycopg.connect(dsn, autocommit=True) as leader,
        psycopg.connect(dsn, autocommit=True) as look,
        ThreadPoolExecutor(1) as runner,
    ):
        leader.execute("SET debug_parallel_query = on")
        runner.submit(leader.execute, "SELECT pg_sleep(60)")
        try:
            until = time.monotonic() + 30
            workers = (
                "SELECT count(*) FROM pg_stat_activity"
                " WHERE datname = current_database() AND backend_type = 'parallel worker'"
            )
            while look.execute(workers).fetchone() != (1,):
                assert time.monotonic() < until, "no background process started"
                time.sleep(0.02)
            yield
        finally:
            leader.cancel()


def test_the_control_plane_pool_on_postgresql_keeps_its_connections(control_plane):
    """The same pool on the PostgreSQL control plane it runs on in production (pg_engine), its
    sessions counted on the server: the pool's own, by its application name, whatever else the
    server runs in the database (Unit Tests run 52632249816 counted a sixth process)."""
    from sqlalchemy import text

    engine = control_plane.engine(
        f"{control_plane.url}?application_name=pool-under-test", pool_size=2, max_overflow=8
    )
    watcher = control_plane.engine(pool_size=1, max_overflow=0)
    sessions = text(
        "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database()"
        " AND backend_type = 'client backend' AND application_name = 'pool-under-test'"
    )

    def _sessions() -> int:
        # Each count in a transaction of its own: pg_stat_activity is read once per transaction.
        with watcher.connect() as conn:
            return conn.execute(sessions).scalar_one()

    with _background_process(control_plane):
        assert _opened_by_rounds(engine, _THREADS) == _THREADS
        assert _sessions() == _THREADS
    _keeps_and_closes(engine, 2, held=0, measured=True)


def test_a_disposed_control_plane_pool_keeps_the_rule(tmp_path):
    """``Engine.dispose`` rebuilds the pool (the resume watch drops every pool this way)."""
    from provisa.core.database import create_engine_from_url

    engine = create_engine_from_url(_sqlite(tmp_path, "cp.db"), pool_size=2, max_overflow=8)
    engine.dispose()
    _keeps_and_closes(engine, 2)


def test_a_kept_pool_logs_under_sqlalchemy_not_provisa(tmp_path, caplog):
    """The pool's per-checkout DEBUG records follow the ``sqlalchemy`` logger's level like every
    other pool's, not ``provisa``'s: under ``provisa`` they filled other tests' captured logs."""
    import logging

    from provisa.core.database import create_engine_from_url

    engine = create_engine_from_url(_sqlite(tmp_path, "cp.db"), pool_size=2, max_overflow=8)
    assert engine.pool.logger.name.startswith("sqlalchemy.pool.")
    with caplog.at_level(logging.DEBUG, logger="provisa"):
        with engine.connect():
            pass
        engine.dispose()
    assert [r.name for r in caplog.records if r.name.startswith("provisa")] == []


def test_a_region_store_pool_keeps_its_connections(tmp_path):
    from provisa.core import region_stores

    engine = region_stores._engine_for(_sqlite(tmp_path, "region.db"), pool_size=2, max_overflow=8)
    try:
        _keeps_and_closes(engine, 2)
    finally:
        region_stores._engines.clear()


def test_the_row_cache_store_pool_keeps_its_connections(tmp_path):
    from provisa.federation import store_writer

    store = store_writer.shared_store(_sqlite(tmp_path, "store.db"))
    try:
        # It keeps 5 unused: 3 users more than that show whether the others are kept.
        _keeps_and_closes(store.db.engine, 5, threads=8)
    finally:
        store_writer._shared.clear()


def test_the_ingest_pool_keeps_its_connections(tmp_path):
    from provisa.ingest import engine as ingest

    url = _sqlite(tmp_path, "ingest.db")
    engine = ingest._cached("every-pool-ingest", lambda: url, None, use_pgbouncer=False)
    try:
        _keeps_and_closes(engine, 5, threads=8)
    finally:
        ingest._engines.pop("every-pool-ingest", None)


def test_the_sqlalchemy_engine_runtime_pool_keeps_its_connections(tmp_path):
    from provisa.federation.sqlalchemy_runtime import SqlAlchemyFederationRuntime

    runtime = SqlAlchemyFederationRuntime(url=_sqlite(tmp_path, "engine.db"))
    # Its own long-lived connection stays checked out through the rounds.
    _keeps_and_closes(runtime._sa, 5, threads=8, held=1)


@pytest.mark.parametrize(("least", "most"), [(1, 7), (3, 6)])
def test_the_sqlalchemy_source_driver_obeys_the_sources_sizes(tmp_path, least, most):
    """The generic driver opens at most the source's ``pool_max`` and keeps its ``pool_min``."""
    import asyncio

    from provisa.executor.drivers.sqlalchemy_driver import SQLAlchemyDriver

    driver = SQLAlchemyDriver("sqlite")
    (tmp_path / "source.db").touch()  # REQ-1660: connecting makes no file
    asyncio.run(
        driver.connect("", 0, str(tmp_path / "source.db"), "", "", min_pool=least, max_pool=most)
    )
    engine = driver._engine
    assert engine.pool.size() + max(engine.pool._max_overflow, 0) == most
    _keeps_and_closes(engine, least)


def test_a_sandbox_childs_control_plane_pool_closes_past_its_steady_few_on_return(
    tmp_path, monkeypatch
):
    """REQ-2006: a sandbox child's planes keep their steady few and close the rest when returned
    (31 idle templates held 1,116 of the control plane's connections)."""
    from provisa.core.database import create_engine_from_url
    from provisa.core.sandbox_pg_budget import (
        CHILD_POOL_ENV,
        CHILD_POOL_FLOOR,
        CHILD_POOL_STEADY,
        plane_idle_s,
    )

    monkeypatch.setenv("PROVISA_SANDBOX_ORG", "sbxtplweblogs")
    monkeypatch.setenv(CHILD_POOL_ENV, str(CHILD_POOL_FLOOR))
    engine = create_engine_from_url(
        _sqlite(tmp_path, "cp.db"),
        pool_size=CHILD_POOL_STEADY,
        max_overflow=CHILD_POOL_FLOOR - CHILD_POOL_STEADY,
        idle_s=plane_idle_s(),
    )
    try:
        held = [engine.connect() for _ in range(CHILD_POOL_FLOOR)]
        assert _open(engine) == CHILD_POOL_FLOOR
        for conn in held:
            conn.close()
        assert _open(engine) == CHILD_POOL_STEADY
    finally:
        engine.dispose()


def test_a_process_outside_the_sandbox_tier_keeps_its_plane_connections(monkeypatch):
    from provisa.core.sandbox_pg_budget import plane_idle_s
    from provisa.core.sync_pool import POOL_IDLE_S

    monkeypatch.delenv("PROVISA_SANDBOX_ORG", raising=False)
    assert plane_idle_s() == POOL_IDLE_S


class _Conn:
    def __init__(self, closed: list[_Conn]) -> None:
        self._closed = closed

    def close(self) -> None:
        self._closed.append(self)


def _blocking_pool(least: int, most: int) -> tuple[Any, list[_Conn], list[_Conn]]:
    from provisa.core.sync_pool import BlockingPool

    opened: list[_Conn] = []
    closed: list[_Conn] = []

    def _create() -> _Conn:
        conn = _Conn(closed)
        opened.append(conn)
        return conn

    pool = BlockingPool(
        _create, lambda conn: conn.close(), minsize=least, maxsize=most, wait_s=5, name="t"
    )
    return pool, opened, closed


def _rounds(take: Callable[[], Any], give: Callable[[Any], None]) -> None:
    at_once = threading.Barrier(_THREADS, timeout=10)

    def _use() -> None:
        for _ in range(_ROUNDS):
            conn = take()
            at_once.wait()
            give(conn)
            at_once.wait()

    threads = [threading.Thread(target=_use) for _ in range(_THREADS)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)


def test_a_blocking_source_pool_closes_a_connection_unused_too_long():
    """MySQL, Oracle, SQL Server, ClickHouse, DuckDB and the other ``BlockingPool`` drivers kept
    every connection for good; one unused for ``POOL_IDLE_S`` now closes, down to the least."""
    from provisa.core.sync_pool import POOL_IDLE_S

    pool, opened, closed = _blocking_pool(1, 10)
    _rounds(pool.getconn, pool.putconn)
    assert len(opened) == _THREADS
    pool.close_idle(time.monotonic() + POOL_IDLE_S - 1)
    assert (closed, pool.counts()["open"]) == ([], _THREADS)
    pool.close_idle(time.monotonic() + POOL_IDLE_S + 1)
    assert (len(closed), pool.counts()["open"]) == (_THREADS - 1, 1)
    # The one kept is the one used last; a borrower after the sweep takes it, opening none.
    conn = pool.getconn()
    assert conn not in closed and len(opened) == _THREADS
    pool.putconn(conn)
    pool.closeall()


def test_a_blocking_pool_closes_only_what_was_unused_too_long():
    from provisa.core.sync_pool import POOL_IDLE_S

    pool, opened, closed = _blocking_pool(1, 10)
    first, second, third = pool.getconn(), pool.getconn(), pool.getconn()
    pool.putconn(first)
    pool.putconn(second)
    swept_at = time.monotonic() + POOL_IDLE_S + 1
    pool.putconn(third)
    # Only ``third`` was given back late enough to be spared by a sweep just past the others' due.
    pool._since[id(third)] = swept_at - 1  # given back one second before the sweep
    pool.close_idle(swept_at)
    assert closed == [first, second]
    assert pool.counts()["open"] == 1
    pool.closeall()


def test_the_sweep_closes_what_a_pool_nobody_uses_left_open(tmp_path):
    """The sweeper's one look closes the old connections of pools that had no traffic since."""
    from provisa.core import sync_pool
    from provisa.core.database import create_engine_from_url

    blocking, _opened, closed = _blocking_pool(1, 10)
    _rounds(blocking.getconn, blocking.putconn)
    engine = create_engine_from_url(_sqlite(tmp_path, "cp.db"), pool_size=2, max_overflow=8)
    try:
        assert _opened_by_rounds(engine, _THREADS) == _THREADS
        sync_pool.sweep_once(time.monotonic() + sync_pool.POOL_IDLE_S + 1)
        assert (len(closed), blocking.counts()["open"]) == (_THREADS - 1, 1)
        assert (_open(engine), engine.pool.checkedin()) == (2, 2)
    finally:
        blocking.closeall()
        engine.dispose()


def test_every_pool_is_swept_by_one_thread():
    """Pools are swept whether used or not: one daemon thread looks every ``_SWEEP_S``."""
    from provisa.core import sync_pool

    pool, _opened, _closed = _blocking_pool(1, 2)
    try:
        assert pool in sync_pool._closing
        sweepers = [t for t in threading.enumerate() if t.name == "pool-idle-sweep"]
        assert len(sweepers) == 1 and sweepers[0].daemon
    finally:
        pool.closeall()
