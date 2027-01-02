# Copyright (c) 2027 Kenneth Stott
# Canary: ec4a9127-1123-43b6-9f58-bbadb322515d
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A PostgreSQL source's pooled connection is given back as it was opened, whatever the statement
that ran on it did to its session (REQ-2404, REQ-1863). A real PostgreSQL, one connection."""

# Requirements: REQ-2404, REQ-1863

from __future__ import annotations

import asyncio
import logging
import struct
import time
import uuid
from collections.abc import Callable, Iterator
from typing import Any

import psycopg
import pytest

from provisa.core.pg_session import UNDO
from provisa.executor.drivers.pgwire_server import PgwireServerDriver
from provisa.executor.drivers.postgresql import PostgreSQLDriver
from provisa.executor.pool import close_connected, connected
from provisa.pgwire.pg_passthrough import open_passthrough
from tests.bound_statements import bound
from tests.embedded_pg import DATABASE, PASSWORD, ROLE, own_database

_KEY = 97531
_MADE = f"""
CREATE SCHEMA leaving;
CREATE FUNCTION leaving.changes() RETURNS integer LANGUAGE plpgsql VOLATILE AS $$
BEGIN
    PERFORM set_config('TimeZone', 'Asia/Tokyo', false), set_config('search_path', 'leaving', false);
    PERFORM pg_try_advisory_lock({_KEY});
    PERFORM setseed(0.5);
    CREATE TEMP TABLE IF NOT EXISTS left_behind (a integer);
    EXECUTE 'LISTEN left_behind';
    RETURN 1;
END $$;
CREATE VIEW leaving.told AS SELECT leaving.changes() AS v;
"""
_CHANGES = "SELECT v FROM leaving.told"
_SESSION = (
    "SELECT concat_ws('|', pg_backend_pid(), current_setting('TimeZone'), "
    "current_setting('search_path'), "
    "(SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND pid = pg_backend_pid()), "
    "to_regclass('pg_temp.left_behind') IS NULL, "
    "(SELECT count(*) FROM pg_listening_channels())) AS s"
)


@pytest.fixture(scope="module")
def made(embedded_postgres):
    with psycopg.connect(embedded_postgres.dsn(), autocommit=True) as conn:
        conn.execute(_MADE.encode())
        yield embedded_postgres
        conn.execute("DROP SCHEMA leaving CASCADE")


@pytest.fixture
def source(made):
    drv = asyncio.run(
        connected("left", "postgresql", "127.0.0.1", made.port, DATABASE, ROLE, PASSWORD, 1, 1)
    )
    assert type(drv) is PostgreSQLDriver
    yield drv
    asyncio.run(close_connected(drv))


def _whole(drv: PostgreSQLDriver, sql: str) -> Any:
    return asyncio.run(drv.execute(bound(sql, (), style=drv.bind_style))).rows[0][0]


def _streamed(drv: PostgreSQLDriver, sql: str) -> Any:
    async def read() -> Any:
        stream = await drv.open_stream(bound(sql, (), style=drv.bind_style))
        rows = await stream.fetch(10)
        await stream.close()
        return rows[0][0]

    return asyncio.run(read())


def _passed_through(drv: PostgreSQLDriver, sql: str) -> Any:
    (row,) = open_passthrough(drv.borrow_raw, sql, [], [], None).cursor.fetch(10)
    (length,) = struct.unpack_from("!i", row, 7)
    return row[11 : 11 + length].decode()


_WAYS: dict[str, Callable[[PostgreSQLDriver, str], Any]] = {
    "whole": _whole,
    "streamed": _streamed,
    "passed through": _passed_through,
}


@pytest.mark.parametrize("then", _WAYS)
@pytest.mark.parametrize("first", _WAYS)
def test_a_sources_connection_is_lent_as_it_was_opened(source, first, then):
    opened = _WAYS[then](source, _SESSION)
    for _ in range(3):
        assert int(_WAYS[first](source, _CHANGES)) == 1
        assert _WAYS[then](source, _SESSION) == opened  # the same session, as it was


@pytest.mark.parametrize("way", _WAYS)
def test_a_seed_set_in_a_read_ends_with_it(source, made, way):
    with psycopg.connect(made.dsn(), autocommit=True) as conn:
        conn.execute("SELECT setseed(0.5)")
        follow = {conn.execute("SELECT random()::text").fetchone()[0] for _ in range(200)}
    drawn = []
    for _ in range(4):
        _WAYS[way](source, _CHANGES)
        drawn.append(_WAYS[way](source, "SELECT random()::text AS r"))
    assert len(set(drawn)) == 4
    assert follow.isdisjoint(drawn)


def test_a_lock_a_read_takes_is_free_once_its_connection_is_given_back(source, made):
    _whole(source, _CHANGES)
    _whole(source, "SELECT 1")  # its connection has been put back to its first state by now
    with psycopg.connect(made.dsn(), autocommit=True) as conn:
        assert conn.execute("SELECT pg_try_advisory_lock(%s)", (_KEY,)).fetchone() == (True,)


def test_the_passthrough_keeps_what_it_prepared(source):
    prepared = "SELECT count(*)::int FROM pg_prepared_statements WHERE name LIKE '_provisa_pt_%'"
    for _ in range(3):
        _passed_through(source, _CHANGES)
    assert _whole(source, prepared) == 1


def test_the_passthrough_is_lent_no_connection_that_could_not_be_put_back(source, made):
    """The server ended the session while it was idle, or refused to undo what was left."""
    pid = _whole(source, "SELECT pg_backend_pid()")
    with source._borrow() as held:
        held.session.settle()
        with psycopg.connect(made.dsn(), autocommit=True) as conn:
            conn.execute("SELECT pg_terminate_backend(%s, 10000)", (pid,))
    assert int(_passed_through(source, "SELECT pg_backend_pid()")) != pid


@pytest.mark.parametrize("way", ["whole", "streamed"])
def test_a_read_after_a_refused_wipe_is_told_why_and_the_next_is_answered(made, way):
    """It is not sent to a session still as it was left, which is closed."""
    may_undo = "SELECT 1 / (current_setting('TimeZone') <> 'Asia/Tokyo')::int"
    drv = PostgreSQLDriver(undo=(may_undo,))
    asyncio.run(drv.connect("127.0.0.1", made.port, DATABASE, ROLE, PASSWORD, 1, 1))
    try:
        pid = int(_WAYS[way](drv, _PID))
        _whole(drv, "SELECT set_config('TimeZone', 'Asia/Tokyo', false)")
        with pytest.raises(psycopg.errors.DivisionByZero) as refused:
            _WAYS[way](drv, _PID)
        assert refused.value.sqlstate == "22012"
        assert int(_WAYS[way](drv, _PID)) != pid
    finally:
        asyncio.run(drv.close())


def test_a_connection_shared_by_a_pooler_or_of_another_server_is_not_told_to_undo(made):
    """A pooler may run it on another session, and a source's own pgwire server has none to undo."""
    for drv in (PostgreSQLDriver(use_pgbouncer=True, undo=UNDO), PgwireServerDriver()):
        asyncio.run(drv.connect("127.0.0.1", made.port, DATABASE, ROLE, PASSWORD, 1, 1))
        try:
            _whole(drv, "SELECT set_config('TimeZone', 'Asia/Tokyo', false)")
            assert _whole(drv, "SELECT current_setting('TimeZone')") == "Asia/Tokyo"
        finally:
            asyncio.run(drv.close())


_PID = "SELECT pg_backend_pid()"


@pytest.fixture
def wiped_slowly(made):
    """A driver of two connections whose wipe takes 0.8 s."""
    drv = PostgreSQLDriver(undo=("RESET ALL", "SELECT pg_sleep(0.8)"))
    asyncio.run(drv.connect("127.0.0.1", made.port, DATABASE, ROLE, PASSWORD, 1, 2))
    yield drv
    asyncio.run(drv.close())


@pytest.mark.parametrize("way", _WAYS)
def test_a_read_is_lent_a_connection_already_wiped(wiped_slowly, way):
    """The one given back last is still being wiped: the read takes the other, and waits for none."""
    drv = wiped_slowly
    first, last = drv._lend(), drv._lend()
    drv._release(first, None)
    first.session.settle()
    drv._release(last, None)
    began = time.monotonic()
    assert int(_WAYS[way](drv, _PID)) == first.conn.info.backend_pid
    assert time.monotonic() - began < 0.5


@pytest.mark.parametrize("way", _WAYS)
def test_a_read_with_no_connection_wiped_waits_for_the_wipe(wiped_slowly, way):
    drv = wiped_slowly
    zone = "SELECT current_setting('TimeZone')"
    opened = _WAYS[way](drv, zone)
    _whole(drv, "SELECT set_config('TimeZone', 'Asia/Tokyo', false)")
    assert _WAYS[way](drv, zone) == opened != "Asia/Tokyo"


def test_a_server_is_sent_what_it_takes_alone(made):
    """A statement it has not is left out; the others still undo theirs."""
    drv = PostgreSQLDriver(undo=("RESET ALL", "SELECT no_such_function()", "NO SUCH STATEMENT"))
    asyncio.run(drv.connect("127.0.0.1", made.port, DATABASE, ROLE, PASSWORD, 1, 1))
    try:
        opened = _whole(drv, "SELECT concat_ws('|', pg_backend_pid(), current_setting('TimeZone'))")
        for _ in range(3):
            _whole(drv, "SELECT set_config('TimeZone', 'Asia/Tokyo', false)")
            session = "SELECT concat_ws('|', pg_backend_pid(), current_setting('TimeZone'))"
            assert _whole(drv, session) == opened
    finally:
        asyncio.run(drv.close())


def test_a_server_that_refuses_for_another_reason_is_not_connected(made):
    drv = PostgreSQLDriver(undo=("RESET ALL", "SELECT 1 / 0"))
    with pytest.raises(psycopg.errors.DivisionByZero):
        asyncio.run(drv.connect("127.0.0.1", made.port, DATABASE, ROLE, PASSWORD, 1, 1))
    assert not drv.is_connected


_UNLOCK_ALL = "pg_advisory_unlock_all()"
_SETSEED = "setseed(double precision)"


@pytest.fixture
def denied(embedded_postgres) -> Iterator[tuple[str, str, Callable[[str], None]]]:
    """A database, a login of it that is no superuser, and what denies that login a function."""
    login = f"plain_{uuid.uuid4().hex[:8]}"
    with own_database(embedded_postgres, "denied") as database:
        with psycopg.connect(embedded_postgres.dsn(database), autocommit=True) as admin:
            admin.execute(f"CREATE ROLE {login} LOGIN PASSWORD '{PASSWORD}'".encode())

            def deny(function: str) -> None:
                admin.execute(
                    f"REVOKE EXECUTE ON FUNCTION pg_catalog.{function} FROM PUBLIC".encode()
                )

            yield database, login, deny
            admin.execute(f"DROP ROLE {login}".encode())


@pytest.mark.parametrize(
    "functions, stays",
    [
        ([_UNLOCK_ALL], ["advisory locks"]),
        ([_SETSEED], ["the seed of random()"]),
        ([_UNLOCK_ALL, _SETSEED], ["advisory locks", "the seed of random()"]),
    ],
    ids=["lock", "seed", "both"],
)
def test_a_login_denied_the_lock_or_the_seed_function_still_connects(
    embedded_postgres, denied, caplog, functions, stays
):
    database, login, deny = denied
    for function in functions:
        deny(function)
    drv = PostgreSQLDriver(undo=UNDO)
    with caplog.at_level(logging.WARNING):
        asyncio.run(
            drv.connect("127.0.0.1", embedded_postgres.port, database, login, PASSWORD, 1, 1)
        )
    try:
        (warning,) = [r.getMessage() for r in caplog.records if r.name.startswith("provisa.")]
        for what in ("advisory locks", "the seed of random()"):
            assert (what in warning) == (what in stays), warning
        session = "SELECT concat_ws('|', pg_backend_pid(), current_setting('TimeZone'))"
        opened = _whole(drv, session)
        for _ in range(3):
            _whole(drv, "SELECT set_config('TimeZone', 'Asia/Tokyo', false)")
            assert _whole(drv, session) == opened
    finally:
        asyncio.run(drv.close())


def test_a_login_denied_another_function_is_not_connected(embedded_postgres, denied):
    database, login, deny = denied
    deny("pg_backend_pid()")
    drv = PostgreSQLDriver(undo=(*UNDO, "SELECT pg_backend_pid()"))
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        asyncio.run(
            drv.connect("127.0.0.1", embedded_postgres.port, database, login, PASSWORD, 1, 1)
        )
    assert not drv.is_connected
