# Copyright (c) 2026 Kenneth Stott
# Canary: 5e0b9d1a-7c42-4f86-b3a5-91d27f6ec048
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A response-cache hit is the reader's own miss whichever protocol's miss wrote the entry, on the
PostgreSQL and the ClickHouse engine (REQ-1867, REQ-1897). Each has two reads of a statement: the
one the row protocols take (buffered, as HTTP and Bolt; streamed, as pgwire and gRPC) and the one
Flight SQL does. PostgreSQL's two were two drivers, whose values are not the same ones: a numeric
was text, a uuid its sixteen bytes."""

# Requirements: REQ-1867, REQ-1897, REQ-1961, REQ-2167, REQ-2194

from __future__ import annotations

import asyncio
from collections.abc import Callable
from decimal import Decimal
from typing import Any

import psycopg2
import pyarrow as pa
import pytest
import sqlglot

from provisa.api.flight.server import ProvisaFlightServer
from provisa.compiler.result_shape import RegisteredType
from provisa.core.request_context import require_current_org
from provisa.core.rpc_loop import run_rpc
from provisa.executor.result import ArrowResult, QueryResult, is_arrow
from provisa.federation.clickhouse_runtime import ClickHouseFederationRuntime
from provisa.federation.native_backend import NativeEngineBackend
from provisa.federation.pg_runtime import PgFederationRuntime
from provisa.federation.runtime_support import ColumnTypeMismatch
from provisa.pgwire._pipeline import (
    _mint_stamp,
    check_response_cache,
    check_response_cache_arrow,
    response_cache_tee,
    store_executed_result,
)
from tests.bound_statements import ch_authored, pg
from tests.embedded_pg import start_local_postgres
from tests.helpers import RendersTrees
from tests.unit.test_cache_hit_same_as_miss import (  # noqa: F401  (_cache_bound: autouse)
    _answers,
    _cache_bound,
)
from tests.unit.test_clickhouse_arrow_result import _PARITY
from tests.unit.test_raw_sql_response_cache import _plan, _state
from tests.unit.test_response_cache_shared import FakeCacheStore

pytestmark = pytest.mark.unit

WRITERS = ("buffered", "streamed", "flight")


@pytest.fixture(autouse=True)
def _no_residency(monkeypatch):
    async def none(_state, _plan):
        return None

    monkeypatch.setattr("provisa.api.flight.server._prepare_engine_residency", none)


class _Engine(RendersTrees):
    """An engine as its terminals read it, of one statement in its own dialect."""

    dialect = "postgres"

    def __init__(self, runtime: Any, statement: Any) -> None:
        self.runtime, self.statement = runtime, statement
        backend: Any = NativeEngineBackend.__new__(NativeEngineBackend)
        backend._reading = lambda _state, _statement: runtime
        backend._runtime_call = lambda bound: (bound,)
        self._backend = backend

    def execute_engine_read(self, _statement, *, kept, authorization):
        return self._backend.execute_read(None, self.statement, kept=kept)


@pytest.fixture(scope="module")
def postgres():
    server = start_local_postgres()
    con = psycopg2.connect(server.dsn())
    con.autocommit = True
    con.cursor().execute(
        "CREATE TYPE mood AS ENUM ('ok'); CREATE TYPE pair AS (a int, b text);"
        " CREATE DOMAIN price AS numeric(5, 2)"
    )
    con.close()
    runtime = PgFederationRuntime(engine_dsn=server.dsn())
    yield lambda sql: _Engine(runtime, pg(sql))
    runtime.close()
    server.stop()


@pytest.fixture(scope="module")
def clickhouse():
    runtime = ClickHouseFederationRuntime.embedded()
    yield lambda sql: _Engine(runtime, ch_authored(sql))
    runtime.close()


def _whole(result: Any) -> Any:
    """``result``, streamed or not, as the materialized one a protocol's answer is read from."""
    if is_arrow(result) and not isinstance(result, ArrowResult):
        table = pa.Table.from_batches(result.arrow_batches(), schema=result.schema)
        return ArrowResult(table, result.column_types, to_rows=result._to_rows)
    if is_arrow(result):
        return result
    oids = result.column_type_oids
    whole = result.materialize()
    whole.column_type_oids = oids
    # A bytea is the driver's own view of its bytes, which no two reads write alike.
    whole.rows = [
        tuple(bytes(v) if isinstance(v, memoryview) else v for v in row) for row in whole.rows
    ]
    return whole


class _Cached:
    """One statement's response cache, empty until a miss fills it."""

    def __init__(self, engine: _Engine, shape: list[tuple[str, str]] | None = None) -> None:
        self.engine = engine
        self.state = _state(FakeCacheStore())
        self.state.org_id = require_current_org()
        self.state.federation_engine = engine
        self.state.flight_global_cap = None
        self._shape = shape

    def _plan(self) -> Any:
        shape = self._shape

        class _Kept:
            def now(self):
                return shape

            async def __call__(self):
                return shape

        return _plan(
            physical_sql="SELECT 1",
            physical_tree=sqlglot.parse_one("SELECT 1"),
            stamp=_mint_stamp(),
            result_shape=None if shape is None else _Kept(),
        )

    async def buffered(self) -> QueryResult:
        result = await self.engine.runtime.run(self.engine.statement)
        await store_executed_result(self._plan(), self.state, result)
        return result

    async def streamed(self) -> Any:
        tee = response_cache_tee(self._plan(), self.state, run=None)
        assert tee is not None
        result = _whole(tee.rows(self.engine.runtime.run_sync(self.engine.statement)))
        await tee.commit()
        return result

    async def flight(self) -> pa.Table:
        server = ProvisaFlightServer.__new__(ProvisaFlightServer)
        server._state = self.state

        def miss() -> pa.Table:
            def stream():
                cached, schema, batches = server._engine_arrow_through_cache(self._plan(), [])
                assert cached is None
                return schema, batches

            schema, batches = run_rpc(stream)
            return pa.Table.from_batches(list(batches), schema=schema)

        return await asyncio.to_thread(miss)

    async def hit(self) -> Any:
        return await check_response_cache(self._plan(), self.state)

    async def flight_hit(self) -> Any:
        return await check_response_cache_arrow(self._plan(), self.state)


async def _read(result: Any) -> dict[str, Any]:
    """Every protocol's answer of ``result``. Python has two objects for the one zone UTC."""
    answers = await _answers(_whole(result))
    return {**answers, "rows": answers["rows"].replace("<UTC>", "datetime.timezone.utc")}


def _sent(table: pa.Table) -> tuple[str, str]:
    """What Flight SQL streamed: the schema and the values (by repr: a NaN is not itself)."""
    return str(table.schema), repr(table.to_pylist())


async def _assert_every_hit_is_its_own_miss(
    of: Callable[[str], _Engine], sql: str, shape: list[tuple[str, str]] | None = None
) -> None:
    rows = await _read(await _Cached(of(sql), shape).buffered())
    assert await _read(await _Cached(of(sql), shape).streamed()) == rows
    flight = _sent(await _Cached(of(sql), shape).flight())
    for writer in WRITERS:
        cached = _Cached(of(sql), shape)
        await getattr(cached, writer)()
        hit, flight_hit = await cached.hit(), await cached.flight_hit()
        assert hit is not None and flight_hit is not None, f"{writer} kept nothing"
        assert await _read(hit) == rows, f"a hit on what {writer} kept"
        assert _sent(flight_hit) == flight, f"a Flight SQL hit on what {writer} kept"


_POSTGRES = {
    "numeric": ["1.50::numeric", "-12345678901234567890.123456789::numeric"],
    "numeric_sized": ["1.50::numeric(10,2)"],
    "numeric_special": ["'NaN'::numeric", "1.5::numeric", "'Infinity'::numeric"],
    "numeric_long": ["(10::numeric ^ 60)"],
    "int2": ["1::int2"],
    "int4": ["1::int4"],
    "int8": ["9007199254740993::int8"],
    "oid": ["5::oid"],
    "float4": ["0.1::float4"],
    "float8": ["0.1::float8"],
    "bool": ["true"],
    "text": ["'x'::text", "''::text"],
    "bpchar": ["'x'::char(3)"],
    "varchar": ["'x'::varchar(3)"],
    "name": ["'x'::name"],
    "bytea": ["'\\x00ff'::bytea"],
    "uuid": ["'a0eebc99-9c0b-4ef8-bb6d-6bb9bd380a11'::uuid"],
    "json": ["'{\"a\" : 1.10}'::json"],
    "jsonb": ["'{\"a\": 1.10}'::jsonb", "'5'::jsonb"],
    "date": ["'2026-01-01'::date"],
    "timestamp": ["'2026-01-01 12:00:00.25'::timestamp"],
    "timestamptz": ["'2026-01-01 17:00:00.5+00'::timestamptz"],
    "time": ["'01:02:03.5'::time"],
    "timetz": ["'01:02:03+02'::timetz"],
    "interval": ["'1 year 2 months 3 days 4.5 seconds'::interval"],
    "inet": ["'10.0.0.1/24'::inet"],
    "cidr": ["'10.0.0.0/24'::cidr"],
    "macaddr": ["'08:00:2b:01:02:03'::macaddr"],
    "varbit": ["B'101'::varbit"],
    "point": ["'(1,2)'::point"],
    "int4range": ["'[1,3)'::int4range"],
    "money": ["'1.50'::money"],
    "regclass": ["'pg_class'::regclass"],
    "tsvector": ["'a b'::tsvector"],
    "enum": ["'ok'::mood"],
    "domain": ["1.5::price"],
    "composite": ["ROW(1, 'a')::pair"],
    "record": ["ROW(1, 'a')"],
    "int4_array": ["ARRAY[1, NULL]", "ARRAY[]::int[]"],
    "int4_array_2d": ["ARRAY[[1, 2], [3, 4]]"],
    "int4_array_bounds": ["'[0:1]={1,2}'::int[]"],
    "text_array": ["ARRAY['a', NULL]"],
    "numeric_array": ["ARRAY[1.50, 2]::numeric[]"],
    "uuid_array": ["ARRAY['a0eebc99-9c0b-4ef8-bb6d-6bb9bd380a11'::uuid]"],
    "jsonb_array": ["ARRAY['1'::jsonb]"],
    "timestamptz_array": ["ARRAY['2026-01-01 17:00:00.5+00'::timestamptz]"],
}


def _of(values: list[str]) -> str:
    """The values, then NULL, as the column ``v``."""
    return " UNION ALL ".join(f"(SELECT {v} AS v)" for v in [*values, "NULL"])


@pytest.mark.parametrize("values", list(_POSTGRES.values()), ids=list(_POSTGRES))
async def test_a_postgresql_hit_is_its_own_miss_whoever_wrote_it(postgres, values):
    await _assert_every_hit_is_its_own_miss(postgres, _of(values))


@pytest.mark.parametrize(
    "registered,value",
    [
        ("numeric", "1.50::numeric"),
        ("numeric(10,2)", "1.50::numeric(10,2)"),
        ("uuid", "'a0eebc99-9c0b-4ef8-bb6d-6bb9bd380a11'::uuid"),
        ("integer", "7::int4"),
        ("timetz", "'01:02:03+02'::timetz"),
        ("inet", "'10.0.0.1/24'::inet"),
        ("text", "'x'::text"),
    ],
)
async def test_a_registered_postgresql_column_is_the_same_whoever_wrote_it(
    postgres, registered, value
):
    shape = [("v", RegisteredType(registered))]
    await _assert_every_hit_is_its_own_miss(postgres, _of([value]), shape)


async def test_a_kept_flight_read_of_postgresql_holds_the_value(postgres):
    """What the two readers gave: text and bytes to one, the value to the other."""
    sql = "SELECT 1.50::numeric AS v"
    cached = _Cached(postgres(sql))
    assert (await cached.flight()).to_pylist() == [{"v": 1.5}]
    (row,) = (await cached.hit()).rows
    assert repr(row) == repr((Decimal("1.50"),))


_CLICKHOUSE = {
    name: f"SELECT arrayJoin({values}) AS v"
    for name, values in _PARITY.items()
    if "generateUUIDv4" not in values
} | {
    "uuid": "SELECT toUUID('a0eebc99-9c0b-4ef8-bb6d-6bb9bd380a11') AS v",
    "text": "SELECT arrayJoin(['a', 'é', '']) AS v",
    "wide_decimal": "SELECT toDecimal128('12345678901234567890.12', 2) AS v",
    "bytes": "SELECT arrayJoin([unhex('ff'), unhex('000000ff')]) AS v",
    "bytes_beside_text": "SELECT arrayJoin(['a', unhex('ff')]) AS v",
    "nullable_bytes": "SELECT arrayJoin([unhex('ff'), NULL]) AS v",
    "utc_list": "SELECT [toDateTime64('2026-01-01 00:00:00.5', 3, 'UTC')] AS v",
    "utc_list_or_null": "SELECT if(number = 0, [toDateTime64('2026-01-01 00:00:00.5', 3, 'UTC')],"
    " NULL) AS v FROM numbers(2)",
    "zoned_list": "SELECT [toDateTime64('2026-01-01 00:00:00.5', 3, 'Asia/Tokyo')] AS v",
}


@pytest.mark.parametrize("sql", list(_CLICKHOUSE.values()), ids=list(_CLICKHOUSE))
async def test_a_clickhouse_hit_is_its_own_miss_whoever_wrote_it(clickhouse, sql):
    await _assert_every_hit_is_its_own_miss(clickhouse, sql)


_CLICKHOUSE_MORE = _CLICKHOUSE | {
    "list": "SELECT [1, 2] AS v",
    "list_or_null": "SELECT if(number = 0, [1, 2], NULL) AS v FROM numbers(2)",
    "decimal_list": "SELECT [toDecimal64(1.5, 2)] AS v",
    "text_map": "SELECT map('k', 'x') AS v",
    "named_tuple": "SELECT CAST((1, 'x') AS Tuple(a Int32, b String)) AS v",
    "interval": "SELECT INTERVAL 3 DAY AS v",
    "float32": "SELECT toFloat32(0.1) AS v",
    "uint64": "SELECT toUInt64(18446744073709551615) AS v",
    "null": "SELECT NULL AS v",
    "zoned": "SELECT toDateTime64('2026-01-01 00:00:00.5', 3, 'Asia/Tokyo') AS v",
    "utc": "SELECT toDateTime64('2026-01-01 00:00:00.5', 3, 'UTC') AS v",
}
#: What an encoder writes of the Arrow that the rows did not say: a map is an object to gRPC, a
#: 32-bit float its own shortest digits to REST.
_SAID_BY_ARROW = {
    "map_ipv4": ("grpc", '{"a":16909060,"b":84281096}'),
    "map_array_uuid": ("grpc", '{"k":["61f0c404-5cb3-11e7-907b-a6006ad3dba0"]}'),
    "text_map": ("grpc", '{"k":"x"}'),
    "float32": ("rest", '{"v":0.1}'),
}


@pytest.mark.parametrize("name", list(_CLICKHOUSE_MORE))
async def test_clickhouses_arrow_is_answered_as_the_rows_of_it_are(clickhouse, name):
    """The engine's answer reaches every encoder as the Arrow it came as."""
    engine = clickhouse(_CLICKHOUSE_MORE[name])
    answer = await engine.runtime.run(engine.statement)
    assert isinstance(answer, ArrowResult)
    sent = await _read(answer)
    rows = await _read(QueryResult(answer.rows, answer.column_names, answer.column_types))
    if name in _SAID_BY_ARROW:
        protocol, said = _SAID_BY_ARROW[name]
        assert said in str(sent.pop(protocol))
        del rows[protocol]
    assert sent == rows


def _blocks(*values: str) -> str:
    """Each value in a block, so in a record batch, of its own."""
    cases = " ".join(f"WHEN {i} THEN {v}" for i, v in enumerate(values))
    return (
        f"SELECT CASE number {cases} END AS v FROM numbers({len(values)})"
        " ORDER BY number SETTINGS max_block_size = 1"
    )


async def test_text_after_bytes_is_bytes_in_the_same_column(clickhouse):
    sql = _blocks("unhex('ff')", "'a'", "unhex('fe')")
    streamed = await _Cached(clickhouse(sql)).streamed()
    assert streamed.table.num_rows == 3 and len(streamed.table.column(0).chunks) > 1
    assert streamed.rows == [(b"\xff",), (b"a",), (b"\xfe",)]
    assert streamed.column_types == ["VARCHAR"]  # a String, whatever it holds
    await _assert_every_hit_is_its_own_miss(clickhouse, sql)


async def test_bytes_after_text_are_served_as_rows_and_refused_to_flight_by_name(clickhouse):
    """Arrow has one type for a stream, said before its first batch: no later one is read as text
    that it is not, and nothing is kept of the stream."""
    sql = _blocks("'a'", "unhex('ff')")
    engine = clickhouse(sql)
    stream = engine.runtime.run_sync(engine.statement)
    assert list(stream.iter_rows()) == [("a",), (b"\xff",)]
    cached = _Cached(engine)
    with pytest.raises(ColumnTypeMismatch, match="'v'"):
        await cached.flight()
    assert cached.state.response_cache_store._data == {}


async def test_a_registered_text_column_of_bytes_is_refused_to_flight_whoever_read_it(clickhouse):
    """As a hit on what another protocol kept was already, and a source read directly is."""
    shape = [("v", RegisteredType("text"))]
    for writer in (None, "buffered", "streamed"):
        cached = _Cached(clickhouse("SELECT unhex('ff') AS v"), shape)
        if writer is not None:
            await getattr(cached, writer)()
        with pytest.raises(ColumnTypeMismatch, match="'v'"):
            await (cached.flight() if writer is None else cached.flight_hit())


def test_a_clickhouse_stream_closed_unread_closes_its_source(clickhouse):
    closed = []

    def batches():
        try:
            yield pa.record_batch({"v": ["a"]})
            yield pa.record_batch({"v": ["b"]})
        finally:
            closed.append(True)

    runtime = ClickHouseFederationRuntime.__new__(ClickHouseFederationRuntime)
    runtime.run_arrow_stream = lambda _s: (pa.schema([("v", pa.string())]), batches())  # type: ignore[method-assign]
    runtime.run_sync(ch_authored("SELECT 1")).close()
    assert closed == [True]


@pytest.mark.parametrize("kept", [False, True])
async def test_a_flight_read_of_postgresql_is_its_arrow_driver_s_kept_or_not(postgres, kept):
    """An answer the cache keeps is ADBC's batches too, not psycopg2's rows packed into Arrow
    (twice the time on a large read): an int4 cast in the statement to the 64 bits the rows are
    typed as, its rows psycopg2's."""
    read = postgres("SELECT 7 AS v").execute_engine_read(None, kept=kept, authorization=None)
    assert is_arrow(read) and read.schema.field("v").type == pa.int64() and read.rows == [(7,)]
    assert read.column_type_oids == [23]


async def test_what_a_flight_miss_of_postgresql_keeps_is_its_cast_read(postgres):
    """The entry is the cast read's batches, with each column's type oid and the reader of
    psycopg2's values of them; a row protocol's hit is those values under those oids."""
    from provisa.cache.raw_sql import decode_entry

    cached = _Cached(postgres("SELECT 1.50::numeric AS n, 7::int4 AS i"))
    await cached.flight()
    (kept,) = cached.state.response_cache_store._data.values()
    entry = decode_entry(kept.data)
    assert entry.rows_reader is not None and entry.rows_reader[0] == "postgres"
    assert entry.column_type_oids == [1700, 23]
    assert entry.table.schema.field("i").type == pa.int64()
    hit = await cached.hit()
    assert not is_arrow(hit) and hit.column_type_oids == [1700, 23]
    assert repr(hit.rows) == repr([(Decimal("1.50"), 7)])
