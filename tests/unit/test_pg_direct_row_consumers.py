# Copyright (c) 2026 Kenneth Stott
# Canary: d13579f8-7e38-4ece-a6dc-6b4c8ab90189
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Every consumer of a direct PostgreSQL read gets Python rows, and only one that asks gets libpq's
own result (REQ-2194). Each consumer is run over the real driver's stream, for a statement read
through a cursor and for one bounded by its LIMIT: pgwire (a whole read, a portal read a few rows
at a time, a scrolled cursor, query_to_xml's rows, the messages the encoder writes), Flight SQL,
the response cache's capture, a replica build and GraphQL's stream."""

# Requirements: REQ-2194, REQ-1190

from __future__ import annotations

import asyncio
import datetime
import uuid
from typing import Any

import psycopg
import pytest

from provisa.executor.drivers.postgresql import PgRows, PostgreSQLDriver
from provisa.federation.runtime import EngineRuntime
from provisa.pgwire.server import (
    ClientStatement,
    ProvisaQueryResult,
    _cursor_move,
    _CursorState,
    _python_rows,
    _RowBuffer,
)
from tests.bound_statements import authored
from tests.embedded_pg import DATABASE, PASSWORD, ROLE

# The cursor gives them in two batches: the driver's first 1,000, then the rest.
_COUNT = 1200
_WANTED = [(i, f"v{i}") for i in range(_COUNT)]


@pytest.fixture(autouse=True)
def _no_connection_waits_for_ever(monkeypatch):
    """Every connection of this file, the driver's too (libpq reads these), gives up by itself."""
    monkeypatch.setenv("PGCONNECT_TIMEOUT", "10")
    monkeypatch.setenv("PGOPTIONS", "-c statement_timeout=10000 -c lock_timeout=5000")


@pytest.fixture
def loop():
    made = asyncio.new_event_loop()
    yield made
    made.close()


@pytest.fixture
def driver(embedded_postgres, loop):
    made = PostgreSQLDriver()
    loop.run_until_complete(
        made.connect("127.0.0.1", embedded_postgres.port, DATABASE, ROLE, PASSWORD)
    )
    yield made
    loop.run_until_complete(made.close())


@pytest.fixture
def table(embedded_postgres):
    name = f"direct_{uuid.uuid4().hex[:8]}"
    with psycopg.connect(embedded_postgres.dsn(), autocommit=True) as conn:
        conn.execute(f"CREATE TABLE {name} (id integer PRIMARY KEY, label text)")
        conn.execute(
            f"INSERT INTO {name} SELECT g, 'v' || g FROM generate_series(0, {_COUNT - 1}) g"
        )
        yield name
        conn.execute(f"DROP TABLE {name}")


@pytest.fixture(params=["cursor", "bounded"])
def statement(request, table):
    limit = f" LIMIT {_COUNT}" if request.param == "bounded" else ""
    return authored(
        f"SELECT id, label FROM {table} ORDER BY id{limit}", "postgres", PostgreSQLDriver.bind_style
    )


class _Pools:
    def __init__(self, driver: PostgreSQLDriver) -> None:
        self._driver = driver

    def dialect_for(self, _source_id: str) -> str:
        return "postgres"

    async def open_stream(self, _source_id: str, statement: Any) -> Any:
        return await self._driver.open_stream(statement)


@pytest.fixture
def stream(driver, statement, loop):
    """The DIRECT streaming terminal's answer, as pgwire, Flight SQL and the airport take it."""
    runtime = EngineRuntime.__new__(EngineRuntime)  # only execute_native_stream is exercised
    opened = runtime.execute_native_stream(
        _Pools(driver), "pg", statement, run=loop.run_until_complete
    )
    yield opened
    opened.close()


def _pgwire(stream: Any) -> ProvisaQueryResult:
    return ProvisaQueryResult(stream, ClientStatement("SELECT 1"))


def _flat(batches: Any) -> list[tuple]:
    return [tuple(row) for batch in batches for row in batch]


def test_the_drivers_fetch_gives_lists_of_rows(driver, statement, loop):
    async def read() -> list[Any]:
        opened = await driver.open_stream(statement)
        out = []
        try:
            while batch := await opened.fetch(500):
                out.append(batch)
        finally:
            await opened.close()  # an open cursor's transaction holds the table against its DROP
        return out

    batches = loop.run_until_complete(read())
    assert {type(b) for b in batches} == {list}
    assert _flat(batches) == _WANTED


def test_a_consumer_that_asks_gets_libpqs_result(driver, statement, loop):
    async def read() -> list[Any]:
        opened = await driver.open_stream(statement)
        out = []
        try:
            while batch := await opened.fetch_raw(500):
                out.append(batch)
        finally:
            await opened.close()  # an open cursor's transaction holds the table against its DROP
        return out

    batches = loop.run_until_complete(read())
    assert {type(b) for b in batches} == {PgRows}
    assert _flat(batches) == _WANTED


def test_pgwire_reads_it_whole(stream):
    assert _flat(_pgwire(stream).data().take()) == _WANTED


def test_pgwire_reads_a_portal_a_limit_at_a_time(stream):
    data = _pgwire(stream).data()
    read: list[tuple] = []
    while part := _flat(data.take(7)):
        assert len(part) == 7 or len(read) + len(part) == _COUNT
        read.extend(part)
    assert read == _WANTED


def test_pgwire_writes_its_messages(stream):
    from buenavista.core import wire_type_name

    from provisa._encoders import pgwire as encoder

    result = _pgwire(stream)
    sent: list[bytes] = []
    types = [wire_type_name(result.column(i)[1]) for i in range(2)]
    count = encoder.encode_rows_stream(
        result.data().take(), types, sent.append, None, result.coercers(), result.kinds()
    )
    assert count == _COUNT
    assert b"".join(sent).endswith(b"\x00\x00\x00\x041199\x00\x00\x00\x05v1199")


def test_a_pgwire_cursor_scrolls_both_ways(stream):
    result = _pgwire(stream)
    data = result.data()
    cursor = _CursorState(
        name="c",
        query_result=result,
        source=data.take(),
        buffer=_RowBuffer(data.raw, data.rows),
        scrollable=True,
    )
    assert _flat(_cursor_move(cursor, "forward", 5)) == _WANTED[:5]
    assert _flat(_cursor_move(cursor, "backward", 2)) == [_WANTED[4], _WANTED[3]]
    assert _flat(_cursor_move(cursor, "last", None)) == _WANTED[-1:]


def test_query_to_xml_reads_its_rows(stream):
    result = _pgwire(stream)
    data = result.data()
    assert _python_rows(result, data.take(), data.raw, data.rows) == _WANTED


def test_flight_sql_reads_it_as_arrow(stream):
    from provisa.federation.runtime_support import arrow_batches_from_rows

    _schema, batches = arrow_batches_from_rows(stream)
    assert [tuple(r.values()) for b in batches for r in b.to_pylist()] == _WANTED


def test_the_response_cache_captures_it(stream):
    from provisa.cache.raw_sql import ResponseCacheTee, entry_as_result

    tee = ResponseCacheTee(None, _COUNT, None)  # type: ignore[arg-type]  # nothing is stored
    assert _flat(tee.rows(stream).batches()) == _WANTED
    entry = tee.stored_entry
    assert entry is not None
    assert [tuple(r) for r in entry_as_result(entry).rows] == _WANTED


def test_a_replica_build_reads_it(driver, statement, loop):
    from provisa.federation.replica_source import DirectTableSource

    source = DirectTableSource(
        lambda: driver.open_stream(statement), [("id", "integer"), ("label", "text")]
    )

    async def read() -> list[Any]:
        return [b async for b in source.batches(500)]

    batches = loop.run_until_complete(read())
    assert [tuple(r.values()) for b in batches for r in b.to_pylist()] == _WANTED


def test_graphqls_stream_encodes_its_batches(stream):
    import json

    from provisa.compiler.sql_types import ColumnRef
    from provisa.executor.json_encoders import _encoders, plan_tuples

    columns = [
        ColumnRef(alias=None, column=n, field_name=n, nested_in=None) for n in ("id", "label")
    ]
    writer = _encoders().graphql.open_field(plan_tuples(columns), None)
    kinds = [str(t) for t in stream.column_types]
    body = b"".join(
        writer.push(_encoders().RowBatches([batch], kinds)) for batch in stream.batches()
    )
    body += writer.finish()[0]
    assert [tuple(r.values()) for r in json.loads(body)] == _WANTED


@pytest.mark.parametrize("limit", ["", " LIMIT 1"])
def test_a_timestamptz_is_read_in_the_sessions_zone(driver, loop, limit):
    """The rows are the ones the statement's own connection settings give, although a bounded
    read's connection is back in the pool, on its own zone, before its batch is taken."""
    from provisa.core.session_time_zone import StatementZone, bind_zone, reset_zone

    told = authored(
        f"SELECT TIMESTAMPTZ '2024-07-01 12:00:00+00' AS at{limit}",
        "postgres",
        PostgreSQLDriver.bind_style,
    )

    async def read() -> Any:
        opened = await driver.open_stream(told)
        try:
            batch = await opened.fetch(10)
        finally:
            await opened.close()
        return batch[0][0]

    token = bind_zone(StatementZone("Asia/Tokyo", name="Asia/Tokyo", posix="Asia/Tokyo"))
    try:
        at = loop.run_until_complete(read())
    finally:
        reset_zone(token)
    assert at.utcoffset() == datetime.timedelta(hours=9)
