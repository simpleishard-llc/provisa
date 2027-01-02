# Copyright (c) 2026 Kenneth Stott
# Canary: 6f0a7c1e-2b94-4d35-8c57-91e3f5a0d2b8
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The PostgreSQL engine keeps the connections its concurrent reads opened (REQ-1895), each wiped
of its session state before its next user, and closes the ones left unused. A real PostgreSQL."""

# Requirements: REQ-1895

from __future__ import annotations

import datetime
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from typing import Any

import psycopg2
import pytest

import provisa.federation.pg_runtime as pg_runtime
from provisa.federation.pg_runtime import PgFederationRuntime
from tests.bound_statements import pg
from tests.embedded_pg import own_database

_AT_ONCE = 5
_ROUNDS = 4


class _Engine:
    """A runtime whose connections the server can tell from any other's."""

    def __init__(self, dsn: str) -> None:
        self.name = f"keeps_{uuid.uuid4().hex[:8]}"
        self._dsn = dsn
        self.runtime = PgFederationRuntime(
            engine_dsn=psycopg2.extensions.make_dsn(dsn, application_name=self.name)
        )

    def pids(self) -> set[int]:
        """The server's sessions of the runtime's read pools (all but its own connection)."""
        con = psycopg2.connect(self._dsn)
        try:
            cur = con.cursor()
            cur.execute(
                "SELECT pid FROM pg_stat_activity WHERE application_name = %s", (self.name,)
            )
            return {pid for (pid,) in cur} - {self.runtime.connection.info.backend_pid}
        finally:
            con.close()

    def until_open(self, count: int) -> set[int]:
        until = time.monotonic() + 20
        while len(pids := self.pids()) != count and time.monotonic() < until:
            time.sleep(0.05)
        return pids


@pytest.fixture
def engine(embedded_postgres) -> Iterator[_Engine]:
    made = _Engine(embedded_postgres.dsn())
    yield made
    if not made.runtime._read_pool.closed:  # the test of closing has closed it
        made.runtime.close()


_PID = "SELECT pg_backend_pid() AS pid"


def _rows(runtime: PgFederationRuntime) -> Callable[[], int]:
    stream = runtime.run_sync(pg(_PID))
    return lambda: stream.rows[0][0]


def _arrow(runtime: PgFederationRuntime) -> Callable[[], int]:
    _, batches = runtime.run_arrow_stream(pg(_PID))
    return lambda: [pid for batch in batches for pid in batch.column(0).to_pylist()][0]


def _read_at_once(runtime: PgFederationRuntime, read: Callable[..., Any]) -> list[int]:
    """The session that served each of ``_AT_ONCE`` threads' reads, ``_ROUNDS`` each, every
    round's reads holding their connections together."""
    together = threading.Barrier(_AT_ONCE, timeout=30)
    served: list[int] = []
    failed: list[BaseException] = []

    def work() -> None:
        try:
            for _ in range(_ROUNDS):
                finish = read(runtime)
                together.wait()
                served.append(finish())
                together.wait()
        except BaseException as exc:
            failed.append(exc)
            together.abort()

    threads = [threading.Thread(target=work) for _ in range(_AT_ONCE)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert not failed, failed
    return served


@pytest.mark.parametrize("read", [_rows, _arrow])
def test_concurrent_reads_open_each_connection_once(engine: _Engine, read) -> None:
    assert len(engine.pids()) == 1  # the maximum is not opened at start
    before = engine.pids()
    served = _read_at_once(engine.runtime, read)
    assert len(served) == _AT_ONCE * _ROUNDS
    assert len(set(served)) == _AT_ONCE
    assert set(served) <= engine.pids()  # and all are still open
    assert len(engine.pids() | before) == _AT_ONCE + (read is _arrow)  # Arrow has its own pool


_LEAVES = (
    "SET TimeZone TO 'Asia/Tokyo'",
    "SET DateStyle TO 'German'",
    "SET search_path TO pg_catalog",
    "SELECT pg_advisory_lock(424242)",
    "CREATE TEMP TABLE left_behind AS SELECT 1 AS a",
    "LISTEN left_behind",
    "DECLARE left_open CURSOR WITH HOLD FOR SELECT 1",
)
_STATE = (
    "SELECT pg_backend_pid(), current_setting('TimeZone'), current_setting('DateStyle'), "
    "current_setting('search_path'), "
    "(SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND pid = pg_backend_pid()), "
    "to_regclass('pg_temp.left_behind') IS NULL, "
    "(SELECT count(*) FROM pg_listening_channels()), "
    "(SELECT count(*) FROM pg_cursors WHERE name = 'left_open')"
)


def _executed(con: Any, *statements: str) -> Any:
    cur = con.cursor()
    try:
        for statement in statements:
            cur.execute(statement)
        return cur.fetchone() if cur.description else None
    finally:
        cur.close()


@pytest.mark.parametrize("ended", ["COMMIT", "open"])
def test_a_connection_given_back_carries_no_session_state(engine: _Engine, ended: str) -> None:
    pool = engine.runtime._read_pool
    con = pool.getconn()
    fresh = _executed(con, _STATE)
    _executed(con, *_LEAVES)
    assert _executed(con, _STATE) != fresh
    if ended == "COMMIT":
        con.commit()
    pool.putconn(con)
    again = pool.getconn()
    assert _executed(again, _STATE) == fresh  # the same session, as it was
    assert again.autocommit is False
    pool.putconn(again)


def test_an_arrow_connection_given_back_carries_no_session_state(engine: _Engine) -> None:
    pool = engine.runtime._get_adbc_pool()
    con = pool.getconn()
    fresh = _executed(con, _STATE)
    _executed(con, *_LEAVES[:-1])  # autocommit: each its own transaction
    assert _executed(con, _STATE) != fresh
    pool.putconn(con)
    again = pool.getconn()
    assert again is con and _executed(again, _STATE) == fresh
    pool.putconn(again)


@pytest.mark.parametrize("arrow", [False, True], ids=["rows", "arrow"])
def test_a_seed_set_on_a_connection_ends_when_it_is_given_back(engine: _Engine, arrow) -> None:
    pool = engine.runtime._get_adbc_pool() if arrow else engine.runtime._read_pool
    drawn, sessions = [], set()
    for _ in range(4):
        con = pool.getconn()
        _executed(con, "SELECT setseed(0.5)")
        drawn.append(_executed(con, "SELECT random()")[0])
        pool.putconn(con)
        con = pool.getconn()
        pid, number = _executed(con, "SELECT pg_backend_pid(), random()")
        sessions.add(pid)
        drawn.append(number)
        pool.putconn(con)
    assert len(sessions) == 1
    assert len(set(drawn[::2])) == 1  # the seed's own
    assert len(set(drawn[1::2])) == 4
    con = pool.getconn()
    _executed(con, "SELECT setseed(0.5)")
    follow = {_executed(con, "SELECT random()")[0] for _ in range(200)}
    pool.putconn(con)
    assert follow.isdisjoint(drawn[1::2])


@pytest.mark.parametrize("read", [_rows, _arrow])
def test_an_engine_with_no_way_to_end_a_seed_keeps_its_connection(embedded_postgres, read) -> None:
    """A server before 13 has no gen_random_uuid(): it is sent the statements it takes."""
    with own_database(embedded_postgres, "older") as database:
        admin = psycopg2.connect(embedded_postgres.dsn(database))
        admin.autocommit = True
        _executed(
            admin,
            "SET allow_system_table_mods = on",
            "ALTER FUNCTION pg_catalog.gen_random_uuid() RENAME TO gone_uuid",
        )
        admin.close()
        older = _Engine(embedded_postgres.dsn(database))
        try:
            assert len({read(older.runtime)() for _ in range(6)}) == 1
            pool = older.runtime._get_adbc_pool() if read is _arrow else older.runtime._read_pool
            con = pool.getconn()
            fresh = _executed(con, _STATE)
            _executed(con, *_LEAVES[:-1])
            pool.putconn(con)
            con = pool.getconn()
            assert _executed(con, _STATE) == fresh
            pool.putconn(con)
            rows = older.runtime.run_sync(pg("SELECT CAST('2026-12-14' AS DATE) AS d")).rows
            assert rows == [(datetime.date(2026, 12, 14),)]
        finally:
            older.runtime.close()


def test_dates_are_read_again_where_the_database_writes_another_style(embedded_postgres) -> None:
    """psycopg2 sets the ISO style as it connects; a wiped connection keeps it."""
    database = f"german_{uuid.uuid4().hex[:8]}"
    admin = psycopg2.connect(embedded_postgres.dsn())
    admin.autocommit = True
    _executed(
        admin, f"CREATE DATABASE {database}", f"ALTER DATABASE {database} SET DateStyle = 'German'"
    )
    runtime = PgFederationRuntime(engine_dsn=embedded_postgres.dsn(database))
    try:
        for _ in range(3):
            rows = runtime.run_sync(pg("SELECT CAST('2026-12-14' AS DATE) AS d")).rows
            assert rows == [(datetime.date(2026, 12, 14),)]
    finally:
        runtime.close()
        _executed(admin, f"DROP DATABASE {database}")
        admin.close()


def test_the_passthroughs_prepared_statements_stay_with_their_connection(engine: _Engine) -> None:
    from provisa.pgwire.pg_passthrough import open_passthrough

    def read() -> None:
        result = open_passthrough(engine.runtime.borrow_raw, "SELECT 1 AS a", [], [0], None)
        while result.cursor.fetch(10):
            pass

    read()
    con = engine.runtime._read_pool.getconn()
    held = "SELECT count(*) FROM pg_prepared_statements WHERE name LIKE '_provisa_pt_%'"
    assert _executed(con, held) == (1,)
    engine.runtime._read_pool.putconn(con)
    read()
    con = engine.runtime._read_pool.getconn()
    assert _executed(con, held) == (1,)
    engine.runtime._read_pool.putconn(con, close=True)
    assert engine.runtime._raw_statements == {}  # forgotten with the connection


@pytest.mark.parametrize("read", [_rows, _arrow])
def test_connections_left_unused_are_closed_down_to_the_first(
    engine: _Engine, monkeypatch, read
) -> None:
    monkeypatch.setattr(pg_runtime, "_POOL_IDLE_S", 1.0)
    others = int(read is _arrow)  # the row pool's first connection stays, beside the Arrow pool's
    _read_at_once(engine.runtime, read)
    assert len(engine.pids()) == _AT_ONCE + others
    held = read(engine.runtime)
    assert len(engine.until_open(1 + others)) == 1 + others
    assert held() in engine.pids()  # one in use is never closed
    assert read(engine.runtime)() in engine.pids()


def test_a_closed_runtime_closes_every_connection_and_watches_none(engine: _Engine) -> None:
    _read_at_once(engine.runtime, _rows)
    timer = engine.runtime._read_pool._timer
    assert timer is not None
    engine.runtime.close()
    assert engine.runtime._read_pool._timer is None and timer.finished.is_set()
    con = psycopg2.connect(engine._dsn)
    try:
        until = time.monotonic() + 20
        sessions = "SELECT count(*) FROM pg_stat_activity WHERE application_name = %s"
        left = None
        while left != 0 and time.monotonic() < until:
            con.rollback()
            cur = con.cursor()
            cur.execute(sessions, (engine.name,))
            (left,) = cur.fetchone()
            time.sleep(0.05)
        assert left == 0
    finally:
        con.close()
