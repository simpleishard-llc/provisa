# Copyright (c) 2026 Kenneth Stott
# Canary: 3f7c9e21-b84d-46a0-97e3-d1c05a6f2b78
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""How each engine is told a statement's zone, and that nothing it shares keeps it (REQ-2171): Trino
in the statement's own session through the proxy (its call header), ClickHouse in the request's settings, PostgreSQL in a SET
LOCAL that ends with the transaction. chdb is ClickHouse, so its answers here are ClickHouse's. What
these engines then answer of a stored instant is tests/integration/test_engine_session_zone.py's."""

# Requirements: REQ-2171

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from typing import Any
from unittest.mock import MagicMock

import pytest

from tests.bound_statements import authored, ch_authored
from provisa.core.pg_error import PostgresError
from provisa.core.session_time_zone import StatementZone, bind_zone, reset_zone
from provisa.executor import trino as trino_exec
from provisa.executor.trino_flight import (
    EngineUnreachable,
    TrinoContext,
    execute_trino_flight,
    execute_trino_flight_sync,
)
from provisa.executor.drivers import postgresql
from provisa.federation import clickhouse_runtime, pg_runtime
from tests.embedded_pg import DATABASE, PASSWORD, ROLE
from tests.zaychik_double import ProxyConnection, backend_state, trino_backend

_TOKYO = StatementZone("Asia/Tokyo", name="Asia/Tokyo", posix="Asia/Tokyo")
_HALF = StatementZone("<+05:30>-05:30", offset="+05:30", posix="<+05:30>-05:30")
_RULED = StatementZone("FOO5BAR", posix="FOO5BAR")


@pytest.fixture
def on_zone(request: pytest.FixtureRequest) -> Iterator[None]:
    token = bind_zone(request.param)
    yield
    reset_zone(token)


def _no_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(trino_exec, "_retry_budget", lambda: 30.0)
    monkeypatch.setattr(trino_exec, "_backoff_secs", lambda attempt, cap=30.0: 0.0)


_ORG = TrinoContext(source="provisa/org-1", catalog="system", schema="org_1")


@pytest.mark.parametrize("on_zone", [_TOKYO], indirect=True)
def test_trino_gets_the_zone_in_the_statements_own_session(on_zone):
    proxy = ProxyConnection()
    execute_trino_flight(proxy, authored("SELECT 1", "trino"), context=_ORG)
    (session,) = proxy.sessions
    assert session["timeZone"] == "Asia/Tokyo"
    assert session["source"] == "provisa/org-1"
    assert "timeZone" not in _ORG.body()  # the context another statement is given is unchanged


@pytest.mark.parametrize("on_zone", [_HALF], indirect=True)
def test_trino_reads_an_offset_where_the_tz_database_names_none(on_zone):
    proxy = ProxyConnection()
    execute_trino_flight(proxy, authored("SELECT 1", "trino"), context=_ORG)
    assert proxy.sessions[0]["timeZone"] == "+05:30"


@pytest.mark.parametrize("on_zone", [_TOKYO], indirect=True)
def test_trino_gets_the_zone_on_a_statement_sent_with_no_context(on_zone):
    proxy = ProxyConnection()
    execute_trino_flight(proxy, authored("SELECT 1", "trino"))
    assert proxy.sessions == [{"timeZone": "Asia/Tokyo"}]


def test_trino_on_utc_names_no_zone():
    proxy = ProxyConnection()
    execute_trino_flight(proxy, authored("SELECT 1", "trino"), context=_ORG)
    assert "timeZone" not in proxy.sessions[0]
    bare = ProxyConnection()
    execute_trino_flight(bare, authored("SELECT 1", "trino"))
    assert bare.sessions == []  # nothing to send: the proxy's own session


@pytest.mark.parametrize("on_zone", [_TOKYO], indirect=True)
def test_a_trino_retry_keeps_the_zone(on_zone, monkeypatch):
    _no_wait(monkeypatch)
    failures = [EngineUnreachable("gone")]

    def fail_once(sql: str, session: dict | None) -> None:
        if failures:
            raise failures.pop()

    proxy = ProxyConnection(on_execute=fail_once)
    execute_trino_flight(proxy, authored("SELECT 1", "trino"), context=_ORG)
    assert [session["timeZone"] for session in proxy.sessions] == ["Asia/Tokyo"] * 2


@pytest.mark.parametrize("on_zone", [_TOKYO], indirect=True)
def test_the_streamed_read_gets_the_zone(on_zone):
    proxy = ProxyConnection()
    execute_trino_flight_sync(proxy, authored("SELECT 1", "trino"), context=_ORG)
    assert proxy.sessions[0]["timeZone"] == "Asia/Tokyo"


@pytest.mark.asyncio
@pytest.mark.parametrize("on_zone", [_TOKYO], indirect=True)
async def test_the_backend_carries_the_zone_to_the_executor_thread(on_zone):
    proxy = ProxyConnection()
    await trino_backend().execute(backend_state(proxy), authored("SELECT 1", "trino"))
    assert proxy.sessions[0]["timeZone"] == "Asia/Tokyo"


@pytest.mark.parametrize("on_zone", [_RULED], indirect=True)
def test_trino_refuses_what_could_depend_on_a_zone_it_cannot_read(on_zone):
    proxy = ProxyConnection()
    with pytest.raises(PostgresError, match="Trino cannot run this statement"):
        execute_trino_flight(
            proxy, authored("SELECT CAST(c AS VARCHAR) FROM t", "trino"), context=_ORG
        )
    assert proxy.statements == []


# -- ClickHouse ------------------------------------------------------------------------------------


@pytest.mark.parametrize("on_zone", [_TOKYO], indirect=True)
def test_clickhouse_is_told_in_the_requests_own_settings(on_zone):
    assert clickhouse_runtime._settings("q", "SELECT 1") == {
        "query_id": "q",
        "max_query_size": str(clickhouse_runtime.MAX_QUERY_SIZE),
        "session_timezone": "Asia/Tokyo",
    }


def test_clickhouse_on_utc_has_no_zone_setting():
    assert clickhouse_runtime._settings("q", "SELECT 1") == {
        "query_id": "q",
        "max_query_size": str(clickhouse_runtime.MAX_QUERY_SIZE),
    }


@pytest.mark.parametrize("on_zone", [_HALF], indirect=True)
def test_clickhouse_reads_a_fixed_offset_in_cctzs_spelling(on_zone):
    assert clickhouse_runtime._settings("q", "SELECT 1")["session_timezone"] == (
        "Fixed/UTC+05:30:00"
    )


def _chdb_driven(sql: str) -> str:
    """The text the ClickHouse runtime hands chdb for ``sql`` (ClickHouse's own SQL)."""
    runtime = object.__new__(clickhouse_runtime.ClickHouseFederationRuntime)
    runtime._backend = MagicMock(zone_in_statement=True)
    text, _values = runtime._driven(ch_authored(sql))
    return text


@pytest.mark.parametrize("on_zone", [_TOKYO], indirect=True)
@pytest.mark.parametrize(
    "sql, want",
    [
        ("SELECT 1", "SELECT 1 SETTINGS session_timezone = 'Asia/Tokyo'"),
        ("SELECT 1;", "SELECT 1 SETTINGS session_timezone = 'Asia/Tokyo'"),
        ("SELECT 1 SETTINGS a = 1", "SELECT 1 SETTINGS a = 1, session_timezone = 'Asia/Tokyo'"),
        ("SELECT 'SETTINGS'", "SELECT 'SETTINGS' SETTINGS session_timezone = 'Asia/Tokyo'"),
        (
            "SELECT 1 UNION ALL SELECT 2",
            "SELECT 1 UNION ALL SELECT 2 SETTINGS session_timezone = 'Asia/Tokyo'",
        ),
        (
            "INSERT INTO t SELECT 1",
            "INSERT INTO t SELECT 1 SETTINGS session_timezone = 'Asia/Tokyo'",
        ),
        (
            "INSERT INTO t VALUES (1)",
            "INSERT INTO t SETTINGS session_timezone = 'Asia/Tokyo' VALUES ((1))",
        ),
        (
            "CREATE TABLE t (a Int32) ENGINE=Memory",
            "CREATE TABLE t (a Int32) ENGINE=Memory SETTINGS session_timezone = 'Asia/Tokyo'",
        ),
    ],
)
def test_chdb_carries_the_zone_in_the_statement(on_zone, sql, want):
    assert _chdb_driven(sql) == want


def test_chdb_on_utc_runs_the_statement_as_written():
    assert _chdb_driven("SELECT 1") == "SELECT 1"


@pytest.mark.parametrize("on_zone", [_TOKYO], indirect=True)
def test_a_server_takes_the_zone_among_its_settings_not_in_the_statement(on_zone):
    runtime = object.__new__(clickhouse_runtime.ClickHouseFederationRuntime)
    runtime._backend = MagicMock(zone_in_statement=False)
    assert runtime._driven(ch_authored("SELECT 1")) == ("SELECT 1", None)


@pytest.fixture(scope="module")
def chdb() -> Iterator[Any]:
    runtime = clickhouse_runtime.ClickHouseFederationRuntime.embedded()
    yield runtime
    runtime.close()


def _first(runtime: Any, sql: str) -> Any:
    table = runtime.run_arrow(ch_authored(sql))
    return table.column(0)[0].as_py()


@pytest.mark.parametrize("on_zone", [_TOKYO], indirect=True)
def test_chdb_runs_the_statement_in_the_zone_told(on_zone, chdb):
    assert _first(chdb, "SELECT timezone()") == "Asia/Tokyo"


def test_nothing_of_the_last_statements_zone_stays_on_the_session(chdb):
    own = _first(chdb, "SELECT timezone()")
    token = bind_zone(_TOKYO)
    try:
        assert _first(chdb, "SELECT timezone()") == "Asia/Tokyo"
    finally:
        reset_zone(token)
    assert _first(chdb, "SELECT timezone()") == own


@pytest.mark.parametrize("on_zone", [_HALF], indirect=True)
def test_chdb_reads_a_fixed_half_hour_offset(on_zone, chdb):
    assert _first(chdb, "SELECT timeZoneOffset(now())") == 19800


# -- PostgreSQL ------------------------------------------------------------------------------------


@pytest.mark.parametrize("on_zone", [_RULED], indirect=True)
def test_postgresql_engine_is_told_as_set_local(on_zone):
    """PostgreSQL alone reads a POSIX daylight rule, and ``true`` ends it with the transaction."""
    connection = MagicMock()
    pg_runtime._tell_zone(connection, "SELECT 1")
    cursor = connection.cursor.return_value.__enter__.return_value
    cursor.execute.assert_called_once_with(
        "SELECT set_config('TimeZone', %s, %s)", ("FOO5BAR", True)
    )


@pytest.mark.parametrize("on_zone", [_RULED], indirect=True)
def test_postgresql_engine_tells_a_read_with_no_transaction_for_its_session(on_zone):
    """A read that is its own transaction (``local`` false) is told for the session; the wipe that
    gives its connection back resets it."""
    connection = MagicMock()
    pg_runtime._tell_zone(connection, "SELECT 1", local=False)
    cursor = connection.cursor.return_value.__enter__.return_value
    cursor.execute.assert_called_once_with(
        "SELECT set_config('TimeZone', %s, %s)", ("FOO5BAR", False)
    )


@pytest.fixture
def pg_source(embedded_postgres):
    """The PostgreSQL driver over one connection, so what a statement leaves on it is seen."""
    driver = postgresql.PostgreSQLDriver()
    asyncio.run(driver.connect("127.0.0.1", embedded_postgres.port, DATABASE, ROLE, PASSWORD, 1, 1))
    yield driver
    asyncio.run(driver.close())


def _source_zone(driver: postgresql.PostgreSQLDriver) -> str:
    sql = "SELECT current_setting('TimeZone') AS zone"
    statement = authored(sql, "postgres", driver.bind_style)
    ((zone,),) = asyncio.run(driver.execute(statement)).rows
    return zone


def _source_sent(driver: postgresql.PostgreSQLDriver) -> list[str]:
    """The first word of each statement the connection has been sent, in order: the source's own
    record, every one being prepared at its first use."""
    # Less the driver's own lookup of a column's type name, and this one.
    sql = (
        "SELECT statement FROM pg_prepared_statements WHERE statement NOT LIKE '%pg_type%' "
        "ORDER BY prepare_time"
    )
    with driver._borrow() as held:
        return [text.split()[0] for (text,) in held.rows(held.run(sql))]


@pytest.mark.parametrize("on_zone", [_TOKYO], indirect=True)
def test_a_postgresql_source_is_told_inside_the_statements_own_transaction(on_zone, pg_source):
    assert _source_zone(pg_source) == "Asia/Tokyo"
    assert _source_sent(pg_source) == ["BEGIN", "SELECT", "SELECT", "COMMIT"]
    token = bind_zone(None)
    try:
        assert _source_zone(pg_source) == "UTC"  # the connection is on its own zone again
    finally:
        reset_zone(token)


def test_a_postgresql_source_on_utc_stays_autocommit(pg_source):
    assert _source_zone(pg_source) == "UTC"
    assert _source_sent(pg_source) == ["SELECT"]


def test_no_source_or_engine_tells_a_zone_with_bare_set():
    """SET without LOCAL would stay on a pooled connection for its next client."""
    for module in (postgresql, pg_runtime):
        source = open(module.__file__).read()
        assert "SET TimeZone" not in source and "SET TIME ZONE" not in source
