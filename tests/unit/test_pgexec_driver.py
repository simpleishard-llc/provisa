# Copyright (c) 2026 Kenneth Stott
# Canary: 590a3c06-9a90-4ce2-bc86-e40eb4c87215
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The PostgreSQL driver's statements run through the compiled execute (REQ-2404): never psycopg's
cursor, never the GIL while a statement runs, and an error, a lost connection, a deadline and a
client that leaves each end as they did. Against a server of this session's own."""

# Requirements: REQ-2404, REQ-1905

from __future__ import annotations

import asyncio
import os
import signal
import sys
import threading
import time
from typing import Any

import psycopg
import pytest
from psycopg_pool import ConnectionPool

from provisa.core import request_deadline
from provisa.core.pg_session import UNDO
from provisa.executor.drivers.postgresql import PgRows, PostgreSQLDriver
from tests.bound_statements import authored, bound
from tests.embedded_pg import DATABASE, PASSWORD, ROLE


@pytest.fixture
def source(embedded_postgres):
    """The driver over one connection, so the next statement is on the one the last left."""
    drv = PostgreSQLDriver()
    asyncio.run(drv.connect("127.0.0.1", embedded_postgres.port, DATABASE, ROLE, PASSWORD, 1, 1))
    yield drv
    asyncio.run(drv.close())


def _ask(drv: PostgreSQLDriver, sql: str, *values: Any) -> Any:
    return asyncio.run(drv.execute(bound(sql, values, style=drv.bind_style)))


def _pid(drv: PostgreSQLDriver) -> int:
    return _ask(drv, "SELECT pg_backend_pid()").rows[0][0]


def _when_running(dsn: str, text: str, then: Any) -> threading.Thread:
    """``then(pid)`` once a session is running a statement holding ``text``."""

    def _watch() -> None:
        with psycopg.connect(dsn, autocommit=True) as conn:
            for _ in range(500):
                row = conn.execute(
                    "SELECT pid FROM pg_stat_activity WHERE state = 'active' "
                    "AND query ILIKE %s AND pid <> pg_backend_pid()",
                    (f"%{text}%",),
                ).fetchone()
                if row is not None:
                    then(conn, row[0])
                    return
                time.sleep(0.01)

    thread = threading.Thread(target=_watch)
    thread.start()
    return thread


def test_no_read_or_write_goes_through_psycopgs_cursor(source, monkeypatch):
    def _refuse(*_: Any, **__: Any) -> None:
        raise AssertionError("a statement went through psycopg's cursor")

    monkeypatch.setattr(psycopg.Cursor, "execute", _refuse)
    monkeypatch.setattr(psycopg.Connection, "execute", _refuse)
    style = source.bind_style

    async def _all() -> None:
        await source.execute_ddl(authored("CREATE TEMP TABLE pgexec_t (id int)"))
        wrote = await source.execute(
            bound("INSERT INTO pgexec_t SELECT generate_series(1, $1)", [1500], style=style)
        )
        assert wrote.rowcount == 1500
        async with asyncio.timeout(30):
            for sql in ("SELECT id FROM pgexec_t", "SELECT id FROM pgexec_t LIMIT 10"):
                stream = await source.open_stream(authored(sql, "postgres", style))
                first = await stream.fetch_raw(1000)
                assert isinstance(first, PgRows)  # libpq's own result, for the encoders
                await stream.close()
        one = await source.execute_in_one_transaction(
            [("SELECT %(p1)s::int", {"p1": 1}), ("SELECT count(*) FROM pgexec_t", {})],
            read_only=True,
        )
        assert one.rows == [(1500,)]
        await source.fetch_enums()

    asyncio.run(_all())


def test_the_gil_is_free_while_a_statement_runs(source):
    """Another thread keeps running from the moment a statement is sent to the moment it ends."""
    ticks: list[float] = []
    stop = threading.Event()

    def _count() -> None:
        while not stop.is_set():
            ticks.append(time.perf_counter())
            time.sleep(0.001)

    thread = threading.Thread(target=_count)
    thread.start()
    try:
        start = time.perf_counter()
        _ask(source, "SELECT pg_sleep(0.5)")
        end = time.perf_counter()
    finally:
        stop.set()
        thread.join()
    points = [start, *(t for t in ticks if start <= t <= end), end]
    assert max(b - a for a, b in zip(points, points[1:])) < 0.2


@pytest.mark.parametrize(
    ("sql", "values"),
    [
        ("SELECT * FROM pgexec_absent", ()),
        ("SELECT 1 / $1::int", (0,)),
        ("SELECT 'x'::int", ()),
        ("SELECT repeat('é', 3) || pgexec_nofunction()", ()),
    ],
)
def test_a_refused_statement_keeps_its_text_and_sqlstate(source, embedded_postgres, sql, values):
    """The error is the one psycopg's own cursor raises for the same text, and the connection
    serves the next statement."""
    statement = bound(sql, values, style=source.bind_style)
    text, *args = statement.args(source.bind_style)
    with psycopg.connect(embedded_postgres.dsn(), autocommit=True) as conn:
        with pytest.raises(psycopg.Error) as psycopgs:
            conn.execute(text, *args, prepare=True)
    before = _pid(source)
    with pytest.raises(psycopg.Error) as ours:
        asyncio.run(source.execute(statement))
    assert type(ours.value) is type(psycopgs.value)
    assert str(ours.value) == str(psycopgs.value)
    assert ours.value.sqlstate == psycopgs.value.sqlstate
    assert ours.value.diag.message_primary == psycopgs.value.diag.message_primary
    assert _pid(source) == before


def test_copy_is_refused_and_its_connection_is_not_lent_again(source):
    with pytest.raises(psycopg.ProgrammingError, match="COPY cannot be used with this method"):
        with source._borrow() as held:
            held.run("COPY (SELECT 1) TO STDOUT")
    assert _ask(source, "SELECT 1").rows == [(1,)]


def test_the_deadline_cancels_the_statement_and_closes_its_connection(source):
    # A cancel names the connection, not the statement: one sent for it could stop the next
    # borrower's statement, so the pool closes that connection rather than lending it again
    # (request_deadline.spoiled) and the next statement runs on a new one.
    before = _pid(source)
    started = time.monotonic()
    with pytest.raises(TimeoutError, match="0.3s budget"), request_deadline.within(0.3):
        _ask(source, "SELECT pg_sleep(30)")
    assert time.monotonic() - started < 2.0
    assert _pid(source) != before
    assert _ask(source, "SELECT 1").rows == [(1,)]


def test_a_cancel_that_comes_before_its_statement_is_sent_again(source, embedded_postgres):
    """The server is slow to read the statement, so the cancel finds the session idle, which drops
    it. The request ends at its deadline and its connection is closed; the statement, begun after
    that, waits on a lock, where the server sees no closed connection."""
    waiting = (
        "SELECT count(*) FROM pg_stat_activity WHERE wait_event_type = 'Lock' "
        "AND query LIKE '%pgexec_held%' AND pid <> pg_backend_pid()"
    )
    _ddl(source, "CREATE TABLE pgexec_held (id int)")
    try:
        with (
            psycopg.connect(embedded_postgres.dsn()) as holder,
            psycopg.connect(embedded_postgres.dsn(), autocommit=True) as watcher,
        ):
            holder.execute("LOCK TABLE pgexec_held IN ACCESS EXCLUSIVE MODE")
            session = _pid(source)
            os.kill(session, signal.SIGSTOP)
            try:
                with pytest.raises(TimeoutError, match="0.3s budget"), request_deadline.within(0.3):
                    _ask(source, "SELECT id FROM pgexec_held")
            finally:
                os.kill(session, signal.SIGCONT)
            ends = time.monotonic() + 10
            left = "SELECT count(*) FROM pg_stat_activity WHERE pid = %s"
            while watcher.execute(left, (session,)).fetchone() != (0,):
                assert time.monotonic() < ends, watcher.execute(waiting).fetchone()
                time.sleep(0.02)
    finally:
        _ddl(source, "DROP TABLE pgexec_held")


def test_a_client_that_leaves_ends_its_statement(source, embedded_postgres):
    deadline = request_deadline.Deadline(60.0, transport="http", setting="limits.test")
    watcher = _when_running(
        embedded_postgres.dsn(),
        "pg_sleep(31)",
        lambda _conn, _pid: deadline.expire(request_deadline.CLIENT_DISCONNECTED),
    )
    started = time.monotonic()
    try:
        with pytest.raises(TimeoutError, match="disconnected"), request_deadline.bound(deadline):
            _ask(source, "SELECT pg_sleep(31)")
    finally:
        deadline.stop()
        watcher.join()
    assert time.monotonic() - started < 10.0
    with psycopg.connect(embedded_postgres.dsn()) as conn:
        left = conn.execute(
            "SELECT count(*) FROM pg_stat_activity WHERE state = 'active' "
            "AND query ILIKE '%pg_sleep(31)%' AND pid <> pg_backend_pid()"
        ).fetchone()
    assert left == (0,)
    assert _ask(source, "SELECT 1").rows == [(1,)]


def test_a_connection_lost_mid_statement_is_replaced(source, embedded_postgres):
    before = _pid(source)
    killer = _when_running(
        embedded_postgres.dsn(),
        "pg_sleep(32)",
        lambda conn, pid: conn.execute("SELECT pg_terminate_backend(%s)", (pid,)),
    )
    with pytest.raises(psycopg.OperationalError) as lost:
        _ask(source, "SELECT pg_sleep(32)")
    killer.join()
    assert lost.value.sqlstate == "57P01"
    assert _pid(source) != before


def test_a_statement_is_prepared_once_and_the_oldest_gives_up_its_place(source):
    held = "SELECT count(*) FROM pg_prepared_statements WHERE statement LIKE '%pgexec_probe%'"
    for i in range(3):
        assert _ask(source, "SELECT $1::int AS pgexec_probe", i).rows == [(i,)]
    assert _ask(source, f"{held} AND statement NOT LIKE '%count(%'").rows == [(1,)]
    for i in range(120):
        _ask(source, f"SELECT {i} AS pgexec_many")
    # The one a new statement displaces is closed once that statement has run.
    _ask(source, "SELECT count(*) FROM pg_prepared_statements")
    assert _ask(source, "SELECT count(*) FROM pg_prepared_statements").rows == [(100,)]
    assert _ask(source, "SELECT $1::int AS pgexec_probe", 7).rows == [(7,)]


def test_a_failed_statement_still_gives_up_the_one_it_displaced(source):
    """The oldest statement loses its place to one that then fails: it is closed all the same, so
    it can be prepared again."""
    for i in range(100):
        _ask(source, f"SELECT {i} AS pgexec_full")
    with pytest.raises(psycopg.errors.DivisionByZero):
        _ask(source, "SELECT 1 / $1::int", 0)
    for i in range(3):
        assert _ask(source, f"SELECT {i} AS pgexec_full").rows == [(i,)]


def test_dropping_what_a_statement_read_lets_it_be_prepared_again(source):
    """A statement's plan names the table it read: a new table of that name is read anew."""
    for column in ("a", "b"):
        _ddl(source, f"CREATE TABLE pgexec_again ({column} int)")
        assert _ask(source, "SELECT * FROM pgexec_again").column_names == [column]
        _ddl(source, "DROP TABLE pgexec_again")


def _ddl(drv: PostgreSQLDriver, sql: str) -> None:
    asyncio.run(drv.execute_ddl(authored(sql, "postgres", drv.bind_style)))


def test_a_failed_transaction_rolls_back_and_its_connection_is_kept(source):
    _ddl(source, "CREATE TABLE pgexec_tx (id int PRIMARY KEY)")
    try:
        before = _pid(source)
        insert = ("INSERT INTO pgexec_tx VALUES (%(p1)s)", {"p1": 1})
        with pytest.raises(psycopg.errors.UniqueViolation):
            asyncio.run(source.execute_in_one_transaction([insert, insert]))
        assert _ask(source, "SELECT count(*) FROM pgexec_tx").rows == [(0,)]
        assert _pid(source) == before
    finally:
        _ddl(source, "DROP TABLE pgexec_tx")


def test_a_request_with_no_budget_left_takes_no_connection(source):
    """psycopg's pool refuses a wait of no length whoever is idle; so does the lender."""
    from psycopg_pool import PoolTimeout

    _pid(source)  # one idle connection
    with pytest.raises(PoolTimeout):
        source._lender.lend(0.0)
    assert _ask(source, "SELECT 1").rows == [(1,)]


def test_waiting_requests_share_the_pools_connections(embedded_postgres):
    drv = PostgreSQLDriver()
    pg = embedded_postgres
    asyncio.run(drv.connect("127.0.0.1", pg.port, DATABASE, ROLE, PASSWORD, 1, 3))
    pids: list[int] = []
    failures: list[BaseException] = []

    def _request() -> None:
        try:
            for _ in range(5):
                pids.append(_ask(drv, "SELECT pg_backend_pid() FROM pg_sleep(0.005)").rows[0][0])
        except BaseException as exc:  # reported by the assertion below
            failures.append(exc)

    threads = [threading.Thread(target=_request) for _ in range(12)]
    try:
        for t in threads:
            t.start()
        for t in threads:
            t.join(30)
    finally:
        asyncio.run(drv.close())
    assert failures == []
    assert len(pids) == 60 and len(set(pids)) <= 3


def test_the_connections_a_quiet_source_does_not_need_go_back_to_the_pool(embedded_postgres):
    drv = PostgreSQLDriver()
    pg = embedded_postgres
    asyncio.run(drv.connect("127.0.0.1", pg.port, DATABASE, ROLE, PASSWORD, 1, 3))
    try:
        drv._pool.max_idle = 0.2
        with drv._borrow(), drv._borrow(), drv._borrow():
            assert drv._lender.above_min()
        until = time.monotonic() + 10
        while drv._lender.above_min() and time.monotonic() < until:
            time.sleep(0.05)
        assert not drv._lender.above_min()
        assert _ask(drv, "SELECT 1").rows == [(1,)]
    finally:
        asyncio.run(drv.close())


def test_steady_reads_keep_open_only_the_connections_they_use(embedded_postgres, monkeypatch):
    """One read after another takes the last connection wiped, so the others of a burst stay idle
    and are closed while the reads go on; the rest are once they end."""

    class _ClosesSoon(ConnectionPool):
        def __init__(self, **kw: Any) -> None:
            super().__init__(max_idle=0.3, **kw)

    monkeypatch.setattr("provisa.executor.drivers.postgresql.ConnectionPool", _ClosesSoon)
    drv = PostgreSQLDriver(undo=UNDO)
    pg = embedded_postgres
    asyncio.run(drv.connect("127.0.0.1", pg.port, DATABASE, ROLE, PASSWORD, 1, 6))
    try:
        burst = [drv._lend() for _ in range(6)]
        pids = [held.conn.info.backend_pid for held in burst]
        for held in burst:
            drv._release(held, None)
        with psycopg.connect(pg.dsn(), autocommit=True) as conn:

            def _open() -> int:
                asked = "SELECT count(*) FROM pg_stat_activity WHERE pid = ANY(%s)"
                return conn.execute(asked, (pids,)).fetchone()[0]

            assert _open() == 6
            until = time.monotonic() + 30
            while _open() > 3 and time.monotonic() < until:
                for _ in range(50):
                    _pid(drv)
            assert _open() <= 3
            while _open() > 1 and time.monotonic() < until:
                time.sleep(0.05)
            assert _open() == 1
        assert _pid(drv) in pids
    finally:
        asyncio.run(drv.close())


def test_the_idle_shrink_is_scheduled_as_background_work_not_a_thread_of_the_request(
    embedded_postgres, monkeypatch
):
    """A release past the pool's smallest size starts no thread of its own on the request's
    thread: the shrink is deferred through the background timer (``spawn_after``), the one
    sanctioned hand-off for work that outlives the request."""
    scheduled: list[tuple[float, Any, str]] = []

    def _spawn_after(delay: float, coro: Any, *, name: str) -> None:
        scheduled.append((delay, coro, name))

    monkeypatch.setattr("provisa.core.connection_loop.spawn_after", _spawn_after)
    started: list[str] = []
    real_start = threading.Thread.start

    def _start(thread: threading.Thread) -> None:
        started.append(thread.name)
        real_start(thread)

    drv = PostgreSQLDriver()
    pg = embedded_postgres
    asyncio.run(drv.connect("127.0.0.1", pg.port, DATABASE, ROLE, PASSWORD, 1, 3))
    try:
        drv._pool.max_idle = 0.0
        with drv._borrow(), drv._borrow():
            monkeypatch.setattr(threading.Thread, "start", _start)
        monkeypatch.setattr(threading.Thread, "start", real_start)
        assert started == []
        assert [(delay, name) for delay, _coro, name in scheduled] == [
            (0.0, f"{drv._pool.name}-idle")
        ]
        assert drv._lender.above_min()
        asyncio.run(scheduled.pop()[1])
        assert not drv._lender.above_min()
        assert scheduled == []
        assert _ask(drv, "SELECT 1").rows == [(1,)]
    finally:
        for _delay, coro, _name in scheduled:
            coro.close()
        asyncio.run(drv.close())


def test_a_shrink_due_after_the_driver_closed_does_nothing(embedded_postgres, monkeypatch):
    scheduled: list[Any] = []
    monkeypatch.setattr(
        "provisa.core.connection_loop.spawn_after",
        lambda _delay, coro, *, name: scheduled.append(coro),
    )
    drv = PostgreSQLDriver()
    pg = embedded_postgres
    asyncio.run(drv.connect("127.0.0.1", pg.port, DATABASE, ROLE, PASSWORD, 1, 3))
    with drv._borrow(), drv._borrow():
        pass
    asyncio.run(drv.close())
    assert len(scheduled) == 1
    asyncio.run(scheduled.pop())
    assert scheduled == []


def test_a_closed_driver_leaves_no_session(embedded_postgres):
    drv = PostgreSQLDriver()
    pg = embedded_postgres
    asyncio.run(drv.connect("127.0.0.1", pg.port, DATABASE, ROLE, PASSWORD, 1, 2))
    pid = _pid(drv)
    asyncio.run(drv.close())
    with psycopg.connect(pg.dsn(), autocommit=True) as conn:
        for _ in range(200):
            row = conn.execute("SELECT 1 FROM pg_stat_activity WHERE pid = %s", (pid,)).fetchone()
            if row is None:
                break
            time.sleep(0.01)
    assert row is None


def test_a_statements_zone_is_its_own_transactions_alone(source):
    """The compiled execute's own zoned run, one call with its transaction around the statement."""
    from provisa._encoders import pgexec

    def _zoned(sql: bytes, zone: str | None) -> bytes | None:
        res = held.session.run(held.conn.pgconn, pgexec.Stop(), sql, None, (), None, zone)
        return res.get_value(0, 0)

    show = b"SELECT current_setting('TimeZone')"
    with source._borrow() as held:
        own = _zoned(show, None)
        assert _zoned(show, "Asia/Tokyo") == b"Asia/Tokyo"
        assert _zoned(show, None) == own
        with pytest.raises(psycopg.errors.DivisionByZero):
            _zoned(b"SELECT 1 / 0", "Asia/Tokyo")
        assert held.conn.info.transaction_status == psycopg.pq.TransactionStatus.IDLE
        assert not held.session.discarded
        with pytest.raises(psycopg.errors.InvalidParameterValue):
            _zoned(show, "Nowhere/None")
        assert _zoned(show, None) == own


def test_a_session_runs_statements_of_its_own_connection_alone(source, embedded_postgres):
    from provisa._encoders import pgexec

    with psycopg.connect(embedded_postgres.dsn()) as other, source._borrow() as held:
        with pytest.raises(ValueError, match="another connection"):
            held.session.run(other.pgconn, pgexec.Stop(), b"SELECT 1", None, (), None)
        held.run("SELECT 1")
        references = sys.getrefcount(held.conn)
        for _ in range(50):
            held.run("SELECT 1")
        after = sys.getrefcount(held.conn)  # read outside the assert, which keeps its operands
        assert after == references


# -- a read whose rows are taken as they arrive (REQ-2399) ------------------------------------------


def _stream(drv: PostgreSQLDriver, sql: str, *values: Any) -> Any:
    return asyncio.run(drv.open_stream(bound(sql, values, style=drv.bind_style)))


def _fetch(stream: Any, size: int) -> list[tuple]:
    return asyncio.run(stream.fetch(size))


def _sent(drv: PostgreSQLDriver) -> list[str]:
    """The statements the connection has prepared: every one it was sent, but this."""
    rows = _ask(
        drv,
        "SELECT statement FROM pg_prepared_statements "
        "WHERE statement NOT LIKE '%pg_prepared_statements%' ORDER BY prepare_time",
    ).rows
    return [text for (text,) in rows]


def test_a_read_with_no_limit_is_one_statement(source):
    """No transaction and no cursor around it, and its connection goes back with its last row."""
    sql = "SELECT g FROM generate_series(1, $1) AS g"
    stream = _stream(source, sql, 10)
    assert _sent(source) == [
        bound(sql, (10,), style=source.bind_style).text.replace("%(p1)s", "$1")
    ]
    assert _fetch(stream, 1000) == [(n,) for n in range(1, 11)]
    assert _fetch(stream, 1000) == []


@pytest.mark.parametrize("rows", [0, 999, 1000, 1001, 2500])
def test_a_read_gives_every_row_once_whatever_is_asked_for(source, rows):
    stream = _stream(source, "SELECT g FROM generate_series(1, $1) AS g", rows)
    assert (stream.column_names, stream.column_types) == (["g"], ["int4"])
    got = _fetch(stream, 1000)
    while batch := _fetch(stream, 700):
        assert len(batch) <= 700
        got += batch
    assert got == [(n,) for n in range(1, rows + 1)]
    assert _ask(source, "SELECT 1").rows == [(1,)]  # the source's one connection


def test_a_read_closed_part_way_ends_its_statement_and_keeps_its_connection(
    source, embedded_postgres
):
    pid = _pid(source)
    stream = _stream(source, "SELECT g, repeat('x', 500) FROM generate_series(1, 5000000) AS g")
    assert len(_fetch(stream, 1000)) == 1000
    start = time.monotonic()
    asyncio.run(stream.close())
    assert time.monotonic() - start < 3
    assert _pid(source) == pid


def test_a_read_nobody_closes_gives_its_connection_back(source):
    stream = _stream(source, "SELECT g FROM generate_series(1, 5000000) AS g")
    del stream
    assert _ask(source, "SELECT 1").rows == [(1,)]


def test_a_read_that_fails_part_way_is_psycopgs_error_and_keeps_its_connection(source):
    pid = _pid(source)
    stream = _stream(source, "SELECT 1 / (g - 3000) FROM generate_series(1, 5000) AS g")
    assert len(_fetch(stream, 1000)) == 1000
    with pytest.raises(psycopg.errors.DivisionByZero):
        _fetch(stream, 65_536)
    asyncio.run(stream.close())
    assert _pid(source) == pid


def test_a_read_in_a_session_zone_gives_its_connection_back_on_its_own(source):
    from provisa.core.session_time_zone import StatementZone, current_zone

    own = _ask(source, "SELECT current_setting('TimeZone')").rows
    sql = (
        "SELECT TIMESTAMPTZ '2026-01-01 00:00:00+00' + g * interval '1 s' AS t, "
        "current_setting('TimeZone') AS z FROM generate_series(1, $1) AS g"
    )
    for rows, closed_early in ((10, False), (3000, False), (500_000, True)):
        told = current_zone.set(StatementZone("Asia/Tokyo", name="Asia/Tokyo", posix="Asia/Tokyo"))
        try:
            stream = _stream(source, sql, rows)
            (at, zone), *_ = _fetch(stream, 1000)
            if not closed_early:
                while _fetch(stream, 1000):
                    pass
            asyncio.run(stream.close())
        finally:
            current_zone.reset(told)
        assert zone == "Asia/Tokyo" and at.utcoffset().total_seconds() == 9 * 3600
        assert _ask(source, "SELECT current_setting('TimeZone')").rows == own


def test_a_type_the_driver_has_not_seen_is_named_while_its_rows_arrive(source):
    _ask(source, "DROP TYPE IF EXISTS pgexec_mood")
    _ask(source, "CREATE TYPE pgexec_mood AS ENUM ('calm', 'busy')")
    try:
        stream = _stream(
            source, "SELECT g, 'calm'::pgexec_mood AS m FROM generate_series(1, 3000) AS g"
        )
        assert stream.column_types == ["int4", "pgexec_mood"]
        got = _fetch(stream, 1000)
        while batch := _fetch(stream, 1000):
            got += batch
        assert got == [(n, "calm") for n in range(1, 3001)]
    finally:
        _ask(source, "DROP TYPE pgexec_mood")


def test_the_names_of_the_types_psycopg_knows_are_the_servers(source):
    from provisa.executor.drivers.postgresql import _builtin_type_names

    named = {int(o): n for o, n in _ask(source, "SELECT oid::int, typname::text FROM pg_type").rows}
    known = _builtin_type_names()
    assert known and {oid: named[oid] for oid in known} == known
