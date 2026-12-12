# Copyright (c) 2026 Kenneth Stott
# Canary: 4d8d25fa-6013-4597-8fc4-5040f58dbe0c
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The compiled PostgreSQL execute (REQ-2404) against the stack's PostgreSQL and its PgBouncer in
transaction mode: the request's deadline, a client that leaves, a lost connection, a failed
statement and a repeated one, on a connection of its own and through the pooler. What the source
holds is read over a connection of the test's own, on the server itself."""

# Requirements: REQ-2404, REQ-1905, REQ-053

from __future__ import annotations

import asyncio
import os
import threading
import time
from collections.abc import Callable
from typing import Any

import psycopg
import pytest

from provisa.core import request_deadline
from provisa.executor.drivers.postgresql import PostgreSQLDriver
from tests.bound_statements import bound

pytestmark = [pytest.mark.integration]


def _server(port_env: str) -> dict[str, Any]:
    return {
        "host": os.environ.get("PG_HOST", "localhost"),
        "port": int(os.environ[port_env]),
        "database": os.environ.get("PG_DATABASE", "provisa"),
        "user": os.environ.get("PG_USER", "provisa"),
        "password": os.environ.get("PG_PASSWORD", "provisa"),
    }


@pytest.fixture(params=["direct", "pgbouncer"])
def source(request):
    """The driver over one connection, to the server or through PgBouncer."""
    pooled = request.param == "pgbouncer"
    drv = PostgreSQLDriver(use_pgbouncer=pooled)
    server = _server("PGBOUNCER_PORT" if pooled else "PG_PORT")
    asyncio.run(drv.connect(min_pool=1, max_pool=1, **server))
    yield drv
    asyncio.run(drv.close())


@pytest.fixture
def server():
    at = _server("PG_PORT")
    with psycopg.connect(dbname=at.pop("database"), autocommit=True, **at) as conn:
        yield conn


def _ask(drv: PostgreSQLDriver, sql: str, *values: Any) -> Any:
    return asyncio.run(drv.execute(bound(sql, values, style=drv.bind_style)))


_RUNNING = (
    "SELECT pid FROM pg_stat_activity WHERE state = 'active' AND query LIKE %s "
    "AND pid <> pg_backend_pid()"
)


def _once_running(
    server: psycopg.Connection, text: str, then: Callable[[int], Any]
) -> threading.Thread:
    def _watch() -> None:
        for _ in range(1000):
            row = server.execute(_RUNNING, (f"%{text}%",)).fetchone()
            if row is not None:
                then(row[0])
                return
            time.sleep(0.01)

    thread = threading.Thread(target=_watch)
    thread.start()
    return thread


def _ended(server: psycopg.Connection, text: str) -> bool:
    for _ in range(300):
        if server.execute(_RUNNING, (f"%{text}%",)).fetchone() is None:
            return True
        time.sleep(0.01)
    return False


def test_the_deadline_ends_the_statement_on_the_server(source, server):
    started = time.monotonic()
    with request_deadline.within(0.5), pytest.raises(TimeoutError, match="0.5s budget"):
        _ask(source, "SELECT pg_sleep($1) AS pgexec_deadline", 30)
    assert time.monotonic() - started < 3.0
    assert _ended(server, "pgexec_deadline")
    assert _ask(source, "SELECT 1").rows == [(1,)]


def test_a_client_that_leaves_ends_the_statement_on_the_server(source, server):
    deadline = request_deadline.Deadline(60.0, transport="http", setting="limits.test")
    watcher = _once_running(
        server,
        "pgexec_left",
        lambda _: deadline.expire(request_deadline.CLIENT_DISCONNECTED),
    )
    started = time.monotonic()
    try:
        with request_deadline.bound(deadline), pytest.raises(TimeoutError, match="disconnected"):
            _ask(source, "SELECT pg_sleep($1) AS pgexec_left", 30)
    finally:
        deadline.stop()
        watcher.join()
    assert time.monotonic() - started < 15.0
    assert _ended(server, "pgexec_left")
    assert _ask(source, "SELECT 1").rows == [(1,)]


def test_a_lost_connection_fails_its_statement_alone(source, server):
    killer = _once_running(
        server,
        "pgexec_lost",
        lambda pid: server.execute("SELECT pg_terminate_backend(%s)", (pid,)),
    )
    with pytest.raises(psycopg.OperationalError):
        _ask(source, "SELECT pg_sleep($1) AS pgexec_lost", 30)
    killer.join()
    assert _ask(source, "SELECT 1").rows == [(1,)]


def test_a_failed_statement_names_its_error(source):
    with pytest.raises(psycopg.errors.DivisionByZero, match="division by zero") as raised:
        _ask(source, "SELECT 1 / $1::int", 0)
    assert raised.value.sqlstate == "22012"
    with pytest.raises(psycopg.errors.UndefinedTable) as raised:
        _ask(source, "SELECT * FROM pgexec_absent")
    assert raised.value.sqlstate == "42P01"
    assert 'relation "pgexec_absent" does not exist' in str(raised.value)
    assert _ask(source, "SELECT 1").rows == [(1,)]


def test_a_repeated_statement_is_prepared_once_and_never_through_pgbouncer(source):
    for i in range(5):
        assert _ask(source, "SELECT $1::int + 1 AS pgexec_repeated", i).rows == [(i + 1,)]
    held = _ask(
        source,
        "SELECT count(*) FROM pg_prepared_statements WHERE statement LIKE '%AS pgexec_repeated%' "
        "AND statement NOT LIKE '%pg_prepared_statements%'",
    ).rows
    assert held == [(0 if source._use_pgbouncer else 1,)]


def test_requests_through_pgbouncer_share_its_server_connections():
    """Transaction mode gives each statement whichever server connection is free: statements of
    many requests at once, with values and in a session's zone, each answer their own."""
    from provisa.core.session_time_zone import StatementZone, bind_zone, reset_zone

    drv = PostgreSQLDriver(use_pgbouncer=True)
    asyncio.run(drv.connect(min_pool=1, max_pool=4, **_server("PGBOUNCER_PORT")))
    wrong: list[Any] = []

    def _request(n: int) -> None:
        name = ("Asia/Tokyo", "UTC")[n % 2]
        token = bind_zone(StatementZone(name, name=name, posix=name))
        try:
            for i in range(20):
                rows = _ask(drv, "SELECT $1::int, current_setting('TimeZone')", n * 100 + i).rows
                if rows != [(n * 100 + i, name)]:
                    wrong.append(rows)
        except Exception as exc:  # reported by the assertion below
            wrong.append(exc)
        finally:
            reset_zone(token)

    threads = [threading.Thread(target=_request, args=(n,)) for n in range(8)]
    try:
        for t in threads:
            t.start()
        for t in threads:
            t.join(60)
        assert wrong == []
    finally:
        asyncio.run(drv.close())
