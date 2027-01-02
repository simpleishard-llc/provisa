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
import struct
from collections.abc import Callable
from typing import Any

import psycopg
import pytest

from provisa.core.pg_session import UNDO
from provisa.executor.drivers.pgwire_server import PgwireServerDriver
from provisa.executor.drivers.postgresql import PostgreSQLDriver
from provisa.executor.pool import close_connected, connected
from provisa.pgwire.pg_passthrough import open_passthrough
from tests.bound_statements import bound
from tests.embedded_pg import DATABASE, PASSWORD, ROLE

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


def test_a_connection_shared_by_a_pooler_or_of_another_server_is_not_told_to_undo(made):
    """A pooler may run it on another session, and a source's own pgwire server has none to undo."""
    for drv in (PostgreSQLDriver(use_pgbouncer=True, undo=UNDO), PgwireServerDriver()):
        asyncio.run(drv.connect("127.0.0.1", made.port, DATABASE, ROLE, PASSWORD, 1, 1))
        try:
            _whole(drv, "SELECT set_config('TimeZone', 'Asia/Tokyo', false)")
            assert _whole(drv, "SELECT current_setting('TimeZone')") == "Asia/Tokyo"
        finally:
            asyncio.run(drv.close())


def test_a_server_is_sent_what_it_takes_alone(made):
    """One that refuses a statement by name has none of what it would undo."""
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
