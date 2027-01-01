# Copyright (c) 2026 Kenneth Stott
# Canary: 0f4d7c92-6b18-4e35-a7d1-c83e52f9b064
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A response-cache hit answers exactly what its miss did, for every engine's own types (REQ-1867,
REQ-1897). An engine's Arrow carries some types in a form only its own reader knows (DuckDB's
TIMETZ, HUGEINT, UHUGEINT, VARINT and BIT as its own bytes, ClickHouse's addresses and wide
integers, Trino's text and JSON columns), and a hit read the entry's Arrow with another reader:
a DuckDB TIMETZ was written as its raw bytes. The entry keeps the name of the reader its miss's
rows were built by, and a hit is read by that one."""

# Requirements: REQ-1867, REQ-1897, REQ-1961, REQ-2194

from __future__ import annotations

import asyncio
import functools
import ipaddress
import json
import struct
import uuid
from collections.abc import Callable
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

import duckdb
import pyarrow as pa
import pytest
from buenavista.core import wire_type_name

from provisa._encoders import pgwire as encoder
from provisa.api.json_response import dumps
from provisa.bolt.packstream import pack
from provisa.cache.raw_sql import (
    arrow_client_stream,
    decode_entry,
    encode_arrow_entry,
    entry_as_arrow,
    streamed_form,
)
from provisa.core.ir_types import (
    calendar_text,
    infinite_date,
    infinite_timestamp,
    interval_value,
)
from provisa.executor import json_encoders as je
from provisa.executor import trino_flight
from provisa.executor.drivers.arrow_result import arrow_table_rows
from provisa.executor.drivers.duckdb_arrow import (
    LOSSLESS_ARROW,
    arrow_rows,
    client_export,
    engine_rows,
)
from provisa.executor.result import ArrowResult, ArrowStreamResult, QueryResult
from provisa.gql.assembler import to_serializable
from provisa.pgwire._pipeline import (
    check_response_cache,
    check_response_cache_arrow,
    response_cache_tee,
    store_executed_result,
)
from provisa.pgwire.client_statement import ClientStatement
from provisa.pgwire.server import ProvisaQueryResult
from tests.bound_statements import authored
from tests.unit.json_encoder.cases import C
from tests.unit.test_buffered_auto_threshold import _Source
from tests.unit.test_cache_before_route import pipe  # noqa: F401  (served's own fixture)
from tests.unit.test_clickhouse_arrow_result import _PARITY, _ChdbStreamClient, _driver, _execute
from tests.unit.test_grpc_values_exact import _Aborted, _answered
from tests.unit.test_http_temporal_forms import (
    _cypher,
    _sql,
    served,  # noqa: F401  (the shared pipeline fixture)
)
from tests.unit.test_raw_sql_response_cache import _plan, _state
from tests.unit.test_response_cache_shared import FakeCacheStore
from tests.unit.test_trino_flight_arrow import _CORPUS, _corpus_table


@pytest.fixture(autouse=True)
def _cache_bound(monkeypatch):
    monkeypatch.setattr("provisa.pgwire._pipeline._response_cache_bound", lambda: 1_000)

    async def _noop(pending, status_code, state=None, **outcome):
        return None

    monkeypatch.setattr("provisa.audit.pipeline.write_audit", _noop)


# -- each protocol's answer ----------------------------------------------------------------------


def _pgwire(result: Any, fmt: int) -> tuple[str, Any]:
    """The wire type pgwire describes the column as, and its DataRows in text or binary."""
    answer = ProvisaQueryResult(result, ClientStatement("SELECT v"))
    kinds = [wire_type_name(answer.column(0)[1])]
    described = f"{kinds} {answer.column_type_oid(0)} {answer.column_typmod(0)}"
    try:
        data = answer.data()
        sent = b"".join(
            encoder.encode_rows(batch, kinds, [fmt], answer.coercers(), answer.kinds())
            if data.rows
            else encoder.encode_batch(batch, kinds, [fmt], answer.coercers())
            for batch in data.take(0)
        )
    except (ValueError, TypeError, OverflowError) as refused:
        return described, f"refused: {refused}"
    return described, sent


def _json(result: Any) -> Any:
    try:
        return je.rest(je.result_batches(result), [C("v")])
    except ValueError as refused:
        return f"refused: {refused}"


def _refusable(write: Callable[[], Any]) -> Any:
    try:
        return write()
    except (TypeError, ValueError, struct.error) as refused:
        return f"refused: {refused}"


async def _grpc(result: Any) -> Any:
    if isinstance(result, ArrowResult):
        table = result.table.rename_columns(["payload"])
        renamed = ArrowResult(table, result.column_types, to_rows=result._to_rows)
    else:
        renamed = QueryResult(result.rows, ["payload"], result.column_types)
    try:
        return [m.SerializeToString() for m in await _answered(renamed)]
    except _Aborted as refused:
        return f"refused: {refused.details}"


async def _answers(result: QueryResult) -> dict[str, Any]:
    """What every protocol sends of ``result``'s one column ``v``: the clients that take Python
    rows (SQL and Cypher over HTTP, Bolt, MCP), and those encoded from its Arrow or its rows."""
    rows = result.rows
    return {
        "types": result.column_types,
        "rows": repr(rows),
        "http": _refusable(lambda: dumps([list(r) for r in rows])),
        "bolt": _refusable(lambda: [pack(to_serializable(v, keep_values=True)) for (v,) in rows]),
        "rest": _json(result),
        "pgwire text": _pgwire(result, 0),
        "pgwire binary": _pgwire(result, 1),
        "grpc": await _grpc(result),
    }


async def _hit_of(result: ArrowResult, *, streamed: bool) -> tuple[ArrowResult, Any]:
    """The hits of an answer kept as its miss was served: the result a row or Arrow encoder is
    given, and the table Flight SQL streams."""
    state = _state(FakeCacheStore())
    if streamed:
        tee = response_cache_tee(_plan(), state, run=None)
        assert tee is not None
        stream = ArrowStreamResult(
            result.table.schema,
            iter(result.table.to_batches()),
            result.column_types,
            to_rows=result._to_rows,
        )
        assert [r for b in tee.rows(stream).batches() for r in b] or not result.rows
        await tee.commit()
    else:
        await store_executed_result(_plan(), state, result)
    hit = await check_response_cache(_plan(), state)
    assert isinstance(hit, ArrowResult)
    return hit, await check_response_cache_arrow(_plan(), state)


async def _assert_hit_is_miss(miss: ArrowResult) -> None:
    wanted = await _answers(miss)
    for streamed in (False, True):
        hit, _flight = await _hit_of(miss, streamed=streamed)
        assert await _answers(hit) == wanted


# -- DuckDB --------------------------------------------------------------------------------------

_DUCKDB = {
    "timetz": ["'01:02:03.5+02'::TIMETZ", "'24:00:00-05:30'::TIMETZ", "'00:00:00+00'::TIMETZ"],
    "hugeint": [f"({2**127 - 1})::HUGEINT", f"({-(2**127) + 1})::HUGEINT", "7::HUGEINT"],
    "uhugeint": [f"({2**128 - 1})::UHUGEINT", "0::UHUGEINT"],
    "varint": ["'-123456789012345678901234567890123456789012345'::VARINT", "'12'::VARINT"],
    "bit": ["'101010'::BIT", "'1'::BIT"],
    "uuid": ["'a0eebc99-9c0b-4ef8-bb6d-6bb9bd380a11'::UUID"],
    "interval": ["INTERVAL '1 year 2 months 3 days 4.5 seconds'", "INTERVAL '-5 days'"],
    "time": ["TIME '01:02:03.5'", "TIME '24:00:00'"],
    "time_ns": ["'01:02:03.123456789'::TIME_NS"],
    "enum": ["'a'::ENUM('a', 'b')", "'b'::ENUM('a', 'b')"],
    "date": ["DATE '2026-01-01'", "DATE '0044-03-15 (BC)'", "'infinity'::DATE"],
    "timestamp": ["TIMESTAMP '2026-01-01 12:00:00.25'", "'-infinity'::TIMESTAMP"],
    "timestamp_ns": ["'2024-01-01 01:02:03.123456789'::TIMESTAMP_NS"],
    "timestamptz": ["TIMESTAMPTZ '2026-01-01 17:00:00.5+00'"],
    "decimal": ["1.50::DECIMAL(10, 2)"],
    "json": ["'{\"a\": 1}'::JSON"],
    "blob": ["'ab'::BLOB"],
    "real": ["0.1::REAL"],
    "boolean": ["true"],
    "ubigint": ["18446744073709551615::UBIGINT"],
}
_SHAPES = {
    "top": "{v}",
    "list": "[{v}, NULL]",
    "array": "array_value({v}, NULL)",
    "struct": "{{'f': {v}, 'g': 1}}",
    "map": "MAP {{'k': {v}}}",
    "nested": "[{{'f': [{v}], 'm': MAP {{'k': {v}}}}}]",
}


#: The types whose value DuckDB's default export loses (a TIMETZ's offset, a UHUGEINT past
#: 2**127), types past what they hold (a HUGEINT of 39 digits) or leaves in DuckDB's own bytes (a
#: VARINT, a BIT), and an expression that gives one as Flight SQL sends it: DuckDB's own text, of a
#: HUGEINT or UHUGEINT the digits, which are what the test reads (``_digits``).
_WRONG_IN_THE_DEFAULT_EXPORT = {
    name: "({v})::VARCHAR" for name in ("timetz", "hugeint", "uhugeint", "varint", "bit")
}


def _column(type_name: str, shape: str, as_: str = "{v}") -> str:
    """Every value of the type (as ``as_`` writes one) in the shape, then NULL."""
    values = [_SHAPES[shape].format(v=as_.format(v=v)) for v in _DUCKDB[type_name]]
    return " UNION ALL ".join(f"(SELECT {v} AS v)" for v in [*values, "NULL"])


def _digits(value: Any) -> Any:
    """``value`` with each Decimal, at any depth, as its digits."""
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, dict):
        return {k: _digits(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return type(value)(_digits(v) for v in value)
    return value


def _duck(sql: str, *, lossless: bool = True) -> tuple[pa.Table, list[str]]:
    """What DuckDB's reading cursor answers ``sql`` with, and the type names it gives; not
    ``lossless``, what the engine's Arrow stream (Flight SQL) does."""
    with duckdb.connect() as con:
        con.execute("SET TimeZone = 'UTC'")
        if lossless:
            con.execute(LOSSLESS_ARROW)
        relation = con.sql(sql)
        return relation.to_arrow_table(), [str(t) for t in relation.types]


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["engine", "direct"])
@pytest.mark.parametrize("shape", list(_SHAPES))
@pytest.mark.parametrize("type_name", list(_DUCKDB))
async def test_a_duckdb_hit_is_its_miss(type_name, shape, route):
    """The engine names its column types; a DuckDB source read directly names none."""
    table, types = _duck(_column(type_name, shape))
    engine = route == "engine"
    await _assert_hit_is_miss(
        ArrowResult(table, types if engine else None, to_rows=engine_rows if engine else arrow_rows)
    )


@pytest.mark.parametrize(
    "expr,value",
    [
        ("'01:02:03.5+02'::TIMETZ", time(1, 2, 3, 500000, timezone(timedelta(hours=2)))),
        (f"({2**127 - 1})::HUGEINT", 2**127 - 1),
        (f"({2**128 - 1})::UHUGEINT", 2**128 - 1),
        ("'-12345678901234567890'::VARINT", "-12345678901234567890"),
        ("'101010'::BIT", "101010"),
        ("['01:02:03+02'::TIMETZ]", [time(1, 2, 3, tzinfo=timezone(timedelta(hours=2)))]),
        ("{'f': 7::HUGEINT}", {"f": 7}),
        ("MAP {'k': '101'::BIT}", {"k": "101"}),
    ],
)
@pytest.mark.asyncio
async def test_a_hit_decodes_what_duckdb_carries_as_its_own_bytes(expr, value):
    table, types = _duck(f"SELECT {expr} AS v")
    hit, _flight = await _hit_of(ArrowResult(table, types, to_rows=engine_rows), streamed=True)
    assert hit.rows == [(value,)]


@pytest.mark.asyncio
@pytest.mark.parametrize("shape", list(_SHAPES))
@pytest.mark.parametrize("type_name", list(_DUCKDB))
async def test_flight_sql_is_streamed_the_engines_own_export_of_a_kept_read(type_name, shape):
    """Flight SQL's miss streams DuckDB's default export but for what that gets wrong (below); a hit
    on the answer another protocol kept, which is the lossless one, streams the same."""
    sql = _column(type_name, shape)
    table, types = _duck(sql)
    _hit, flight = await _hit_of(ArrowResult(table, types, to_rows=engine_rows), streamed=True)
    # In full where the values are ours: DuckDB's own 24:00:00 is past Arrow's time64.
    flight.validate(full=type_name in _WRONG_IN_THE_DEFAULT_EXPORT)
    if type_name in _WRONG_IN_THE_DEFAULT_EXPORT:
        written = _duck(_column(type_name, shape, _WRONG_IN_THE_DEFAULT_EXPORT[type_name]))[0]
        assert _digits(flight.to_pylist()) == written.to_pylist()
        return
    exported, _types = _duck(sql, lossless=False)
    assert flight.schema == exported.schema
    assert flight.equals(exported)


@pytest.mark.asyncio
@pytest.mark.parametrize("shape", list(_SHAPES))
@pytest.mark.parametrize("type_name", ["timetz", "hugeint", "uhugeint", "varint", "bit", "uuid"])
async def test_flight_sql_is_streamed_a_source_read_directly_as_the_engine(type_name, shape):
    """The miss and the hit of a DuckDB source's own batches, and what the engine's are sent as."""
    table, _types = _duck(_column(type_name, shape))
    direct = ArrowResult(table, to_rows=arrow_rows)
    schema, batches = arrow_client_stream(direct)
    sent = pa.Table.from_batches(batches, schema=schema)
    _hit, flight = await _hit_of(direct, streamed=True)
    _hit, engine = await _hit_of(ArrowResult(table, to_rows=engine_rows), streamed=True)
    assert sent.schema == flight.schema == engine.schema
    assert "opaque" not in str(sent.schema)
    assert sent.equals(flight) and flight.equals(engine)


@pytest.mark.parametrize("shape", list(_SHAPES))
@pytest.mark.parametrize("type_name", ["timetz", "hugeint", "uhugeint", "bit", "uuid", "json"])
def test_the_client_export_of_a_slice_is_the_slice_of_the_client_export(type_name, shape):
    sql = f"SELECT v FROM ({_column(type_name, shape)}), range(3)"
    whole = _duck(sql)[0].combine_chunks().to_batches()[0]
    _schema, convert = client_export(whole.schema)
    assert convert is not None
    got = convert(whole.slice(1, whole.num_rows - 2))
    got.validate()
    assert got.equals(convert(whole).slice(1, whole.num_rows - 2))


def test_a_union_is_exported_as_duckdb_exports_it():
    """But a HUGEINT member's type, which is wide enough for its values."""
    sql = (
        "SELECT v::UNION(h HUGEINT, t VARCHAR) AS v FROM (SELECT 5::HUGEINT AS v) "
        "UNION ALL SELECT 'x'::UNION(h HUGEINT, t VARCHAR)"
    )
    table, want = _duck(sql)[0], _duck(sql, lossless=False)[0]
    schema, convert = client_export(table.schema)
    assert convert is not None
    codes = want.schema.field("v").type.type_codes
    members = [pa.field("h", pa.decimal256(39, 0)), pa.field("t", pa.string())]
    assert schema == pa.schema([pa.field("v", pa.sparse_union(members, type_codes=codes))])
    (batch,) = table.combine_chunks().to_batches()
    assert convert(batch).to_pylist() == want.to_pylist()
    # A slice of a union: pyarrow reads its type codes from the array's start, so it is read by
    # taking each value out of the slice's own copy.
    tail = convert(batch.slice(1, 1)).take(pa.array([0]))
    assert tail.to_pylist() == want.to_pylist()[1:]


def test_a_read_holding_none_of_those_types_is_handed_back_untouched():
    table, _types = _duck("SELECT 1 AS a, 'x' AS b, [1.5::DOUBLE] AS c")
    schema, convert = client_export(table.schema)
    assert schema is table.schema or schema == table.schema
    assert convert is None


class _DuckDB(_Source):
    """The source's read: ``sql`` as DuckDB answers it, under the statement's four columns."""

    sql = ""

    async def execute_native(self, pools, source_id, statement, span_attrs=None):
        self.statements.append((source_id, statement.text, list(statement.values)))
        table, types = _duck(self.sql)
        return ArrowResult(table, types, to_rows=engine_rows)


@pytest.mark.asyncio
@pytest.mark.parametrize("ask,body", [(_sql, "data"), (_cypher, "rows")], ids=["sql", "cypher"])
@pytest.mark.parametrize("shape", ["top", "list", "struct", "map"])
@pytest.mark.parametrize(
    "names",
    [
        ("timetz", "hugeint", "uhugeint", "varint"),
        ("bit", "uuid", "interval", "time"),
        ("enum", "json", "time_ns", "timestamp_ns"),
    ],
    ids=lambda n: "-".join(n),
)
async def test_a_cached_http_answer_is_its_miss(served, names, shape, ask, body):  # noqa: F811
    engine = _DuckDB(lambda sql, params: [])
    columns = zip(("d", "ts", "tz", "clock"), names)
    engine.sql = "SELECT " + ", ".join(
        f"{_SHAPES[shape].format(v=_DUCKDB[name][0])} AS {c}" for c, name in columns
    )
    served.state.federation_engine = engine
    miss = await ask(cached=True)
    assert miss.headers["X-Provisa-Cache"] == "MISS"
    wanted = json.loads(miss.body)[body]
    uncached = json.loads((await ask(cached=False)).body)[body]
    assert wanted == uncached
    # The first hit is encoded from the entry's rows, the second is the bytes kept beside it.
    for _ in range(2):
        hit = await ask(cached=True)
        assert hit.headers["X-Provisa-Cache"] == "HIT"
        assert json.loads(hit.body)[body] == wanted


# -- ClickHouse ----------------------------------------------------------------------------------


def _clickhouse_stream(sql: str) -> tuple[pa.Table, Any]:
    """A streamed read: its batches as one table, and the reader the stream names."""

    async def read() -> tuple[pa.Table, Any]:
        stream = await _driver(_ChdbStreamClient()).open_stream(authored(sql, "clickhouse"))
        batches = []
        while (batch := await stream.fetch_arrow()) is not None:
            batches.append(batch)
        return pa.Table.from_batches(batches, schema=stream.schema), stream.to_rows

    return asyncio.run(read())


@pytest.mark.parametrize("read", ["whole", "streamed"])
@pytest.mark.parametrize("values", list(_PARITY.values()), ids=list(_PARITY))
def test_a_clickhouse_hit_is_its_miss(values, read):
    sql = f"SELECT arrayJoin({values}) AS v"
    if read == "whole":
        miss = _execute(sql)
    else:
        table, to_rows = _clickhouse_stream(sql)
        miss = ArrowResult(table, to_rows=to_rows)
    asyncio.run(_assert_hit_is_miss(miss))


@pytest.mark.asyncio
async def test_a_clickhouse_stream_of_text_and_bytes_is_served_and_not_kept():
    """Text that is not UTF-8 is bytes in the batches it is in: no one schema holds the stream."""
    sql = "SELECT if(number < 3, 'a', unhex('ff')) AS v FROM numbers(6)"
    stream = await _driver(_ChdbStreamClient({"max_block_size": "2"})).open_stream(
        authored(sql, "clickhouse")
    )
    batches = []
    while (batch := await stream.fetch_arrow()) is not None:
        batches.append(batch)
    state = _state(FakeCacheStore())
    tee = response_cache_tee(_plan(), state, run=None)
    assert tee is not None
    answer = ArrowStreamResult(stream.schema, iter(batches), to_rows=stream.to_rows)
    served_rows = [r for b in tee.rows(answer).batches() for r in b]
    assert served_rows == [("a",), ("a",), (b"a",), (b"\xff",), (b"\xff",), (b"\xff",)]
    await tee.commit()
    assert await check_response_cache(_plan(), state) is None


# -- Trino ---------------------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("column", range(len(_CORPUS)), ids=[c[0] for c in _CORPUS])
async def test_a_trino_hit_is_its_miss(column):
    """A column the proxy sends as text or as JSON names how it is read in its field's metadata,
    which the entry keeps with the batches."""
    table = _corpus_table().select([column]).rename_columns(["v"])
    field = _corpus_table().schema.field(column).with_name("v")
    table = pa.Table.from_arrays(table.columns, schema=pa.schema([field]))
    await _assert_hit_is_miss(
        ArrowResult(table, trino_flight.column_types(table.schema), to_rows=trino_flight.trino_rows)
    )


# -- Oracle --------------------------------------------------------------------------------------

_NANOS = 1_704_071_523_123_456_789


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "column",
    [
        pa.array([_NANOS, None], pa.int64()).cast(pa.timestamp("ns")),
        pa.array([_NANOS, None], pa.int64()).cast(pa.timestamp("ns", tz="UTC")),
        pa.array([(14, 3, 5_000_000_000), None], pa.month_day_nano_interval()),
        pa.array(['{"a":1}', None]).cast(pa.json_()),
        pa.array([Decimal("1.50"), None], pa.decimal128(10, 2)),
        pa.array([b"\x00\xff", None]),
    ],
    ids=["timestamp(9)", "timestamp(9) tz", "interval", "json", "number", "raw"],
)
async def test_an_oracle_hit_is_its_miss(column):
    from provisa.executor.drivers.oracle_arrow import oracle_rows

    await _assert_hit_is_miss(ArrowResult(pa.table({"v": column}), to_rows=oracle_rows))


# -- every other source's Arrow ------------------------------------------------------------------

_SOURCE = {
    "numeric": pa.array([Decimal("1.50"), None], pa.decimal128(38, 9)),
    "bignumeric": pa.array([Decimal("1.5"), None], pa.decimal256(76, 38)),
    "timestamp": pa.array([datetime(2026, 1, 1, tzinfo=timezone.utc), None]),
    "time": pa.array([time(1, 2, 3, 5), None]),
    "date": pa.array([date(2026, 1, 1), None]),
    "struct": pa.array([{"a": 1, "b": [{"c": "x"}]}, None]),
    "map": pa.array([[("k", 1)], None], pa.map_(pa.string(), pa.int64())),
    "list": pa.array([[Decimal("1.5"), None], None], pa.list_(pa.decimal128(5, 2))),
    "uuid": pa.ExtensionArray.from_storage(
        pa.uuid(), pa.array([uuid.UUID(int=7).bytes, None], pa.binary(16))
    ),
    "dictionary": pa.array(["a", "b", None]).dictionary_encode(),
    "bytes": pa.array([b"\x00", None]),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("column", list(_SOURCE.values()), ids=list(_SOURCE))
async def test_a_warehouse_sources_hit_is_its_miss(column):
    """Snowflake, Databricks, BigQuery and Athena read as a source."""
    await _assert_hit_is_miss(ArrowResult(pa.table({"v": column}), to_rows=arrow_table_rows))


@pytest.mark.asyncio
@pytest.mark.parametrize("column", list(_SOURCE.values()), ids=list(_SOURCE))
async def test_an_engine_streaming_rows_of_its_arrow_is_answered_the_same_by_a_hit(column):
    """Snowflake, Databricks, BigQuery, ClickHouse and SQL Server as the engine: their rows
    terminal reads its Arrow into rows (stream_rows_from_arrow), which the entry keeps as rows."""
    from provisa.federation.runtime_support import stream_rows_from_arrow

    table = pa.table({"v": column})
    state = _state(FakeCacheStore())
    tee = response_cache_tee(_plan(), state, run=None)
    assert tee is not None
    stream = stream_rows_from_arrow(table.schema, iter(table.to_batches()))
    served_rows = [r for b in tee.rows(stream).batches() for r in b]
    await tee.commit()
    hit = await check_response_cache(_plan(), state)
    assert hit is not None and hit.column_types == stream.column_types
    assert repr(hit.rows) == repr(served_rows)
    assert dumps([list(r) for r in hit.rows]) == dumps([list(r) for r in served_rows])
    miss = QueryResult(served_rows, ["v"], stream.column_types)
    assert _json(hit) == _json(miss)


# -- rows a driver or an engine hands over as Python values ---------------------------------------

_TWO = timezone(timedelta(hours=2))
_VALUE = {
    "integer": 1,
    "huge integer": 2**100,
    "float": 1.5,
    "nan": float("nan"),
    "text": "x",
    "boolean": True,
    "bytes": b"\x00\xff",
    "uuid": uuid.UUID(int=7),
    "numeric": Decimal("1.50"),
    "date": date(2026, 1, 1),
    "infinite date": infinite_date(1),
    "date BC": calendar_text("0044-03-15 BC"),
    "timestamp": datetime(2026, 1, 1, 1),
    "timestamptz": datetime(2026, 1, 1, 1, tzinfo=timezone.utc),
    "timestamptz in a region": datetime(
        2026, 10, 25, 2, 30, tzinfo=ZoneInfo("Europe/Paris"), fold=1
    ),
    "infinite timestamptz": infinite_timestamp(-1, aware=True),
    "time": time(1, 2, 3, 500000),
    "timetz": time(1, 2, 3, tzinfo=_TWO),
    "end of day": "24:00:00",
    "address": ipaddress.ip_address("1.2.3.4"),
    "network": ipaddress.ip_network("10.0.0.0/8"),
    "interval": timedelta(days=1, seconds=3),
    "interval of months": interval_value(14, 3, 5_000_000),
    "interval of its own fields": interval_value(0, 0, 93_660_000_000),
}
_HOLDS: dict[str, Callable[[Any], Any]] = {
    "top": lambda v: v,
    "list": lambda v: [v, None],
    "tuple": lambda v: (v, 1),
    "map": lambda v: [("k", v)],
    "struct": lambda v: {"f": v, "g": 1},
    "struct of map": lambda v: {"f": [("k", v)]},
}


def _form(value: Any) -> Any:
    """A value as every writer sees it: what it is, of which type, at which offset."""
    if isinstance(value, (list, tuple)):
        return type(value).__name__, [_form(v) for v in value]
    if isinstance(value, dict):
        return "dict", [(k, _form(v)) for k, v in value.items()]
    offset = value.utcoffset() if isinstance(value, (datetime, time)) else None
    infinite, parts = getattr(value, "pg_infinity", 0), getattr(value, "pg_parts", None)
    plain = value.replace(tzinfo=None) if isinstance(value, (datetime, time)) else value
    return type(value).__name__, repr(plain), offset, infinite, parts


async def _rows_hit(rows: list[tuple], check: Any = check_response_cache) -> Any:
    """What ``check``, a protocol's own look in the cache, gives of a row result kept."""
    state = _state(FakeCacheStore())
    await store_executed_result(_plan(), state, QueryResult(rows, ["v"]))
    return await check(_plan(), state)


@pytest.mark.asyncio
@pytest.mark.parametrize("shape", list(_HOLDS))
@pytest.mark.parametrize("name", list(_VALUE))
async def test_a_row_results_hit_holds_the_values_its_miss_did(name, shape):
    rows = [(_HOLDS[shape](_VALUE[name]),), (None,)]
    hit = await _rows_hit(rows)
    assert [_form(r) for r in hit.rows] == [_form(r) for r in rows]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "values",
    [
        [{"a": 1}, {"b": [2]}],
        [{"a": 1, "b": 2}, {"b": 1, "a": 2}],
        [1, "x"],
        [1, 1.5],
        [True, 1],
        [Decimal("1.5"), 2],
        [[1], [1.5]],
        [time(1, 2, tzinfo=_TWO), time(1, 2, tzinfo=timezone.utc)],
        [time(1, 2), "24:00:00"],
        [date(2026, 1, 1), calendar_text("10000-01-01")],
        [],
    ],
    ids=repr,
)
async def test_a_column_of_differing_values_is_each_the_value_it_was(values):
    """A JSON column's documents, and a source whose column holds more than one type (SQLite)."""
    hit = await _rows_hit([(v,) for v in values])
    assert [_form(v) for (v,) in hit.rows] == [_form(v) for v in values]


@pytest.mark.asyncio
async def test_flight_sql_types_a_kept_row_value_as_its_miss_does():
    from provisa.federation.runtime_support import arrow_batches_from_rows

    for rows in ([(uuid.UUID(int=7),)], [({"a": 1},), ({"b": 2},)], [(time(1, 2),), (None,)]):
        schema, batches = arrow_batches_from_rows(QueryResult(rows, ["v"]))
        flight = await _rows_hit(rows, check_response_cache_arrow)
        assert flight.schema == schema
        assert flight.to_pylist() == pa.Table.from_batches(batches, schema=schema).to_pylist()


@pytest.mark.asyncio
async def test_an_answer_the_cache_cannot_hold_exactly_is_served_and_not_kept():
    hit = await _rows_hit([(object(),)])
    assert hit is None


# -- the reader an entry keeps -------------------------------------------------------------------


def test_every_drivers_and_engines_reader_has_a_name():
    """Each reader an Arrow result of the product is built with is kept by name and is the same
    function when it is read back, whatever it was bound with."""
    from clickhouse_connect.datatypes.registry import get_from_name

    from provisa.cache.raw_sql import _READERS, _reader, _reader_named
    from provisa.codesource.direct import code_rows
    from provisa.executor.drivers.clickhouse import rows_reader
    from provisa.executor.drivers.oracle_arrow import oracle_rows
    from provisa.federation.pg_runtime import postgres_rows

    plain = [
        arrow_table_rows,
        arrow_rows,
        engine_rows,
        trino_flight.trino_rows,
        oracle_rows,
        code_rows,
    ]
    for reader in plain:
        assert _reader(_reader_named(reader)) is reader
    bound_readers = [
        rows_reader([get_from_name("Nullable(UUID)"), get_from_name("Tuple(a IPv4)")]),
        functools.partial(postgres_rows, oids=[23, 1700, 1266], zone="America/New_York"),
    ]
    for bound in bound_readers:
        name, arguments = _reader_named(bound)
        back: Any = _reader((name, json.loads(json.dumps(arguments))))
        assert isinstance(bound, functools.partial)
        assert back.func is bound.func and back.keywords == bound.keywords
    assert {_reader_named(r)[0] for r in [*plain, *bound_readers]} == set(_READERS)


def test_a_reader_with_no_name_is_refused():
    table = pa.table({"v": [1]})
    with pytest.raises(ValueError, match="no name for the reader"):
        encode_arrow_entry(table.schema, table.to_batches(), None, to_rows=lambda t: [])


def test_flight_sqls_own_batches_are_streamed_as_they_were_kept():
    table, _types = _duck("SELECT '01:02:03+02'::TIMETZ AS v", lossless=False)
    entry = decode_entry(encode_arrow_entry(table.schema, table.to_batches(), None))
    assert entry.rows_reader is None and entry_as_arrow(entry, None).equals(table)


@pytest.mark.parametrize("column", ["true", "1"], ids=["converted", "as it is"])
def test_a_streamed_form_closed_early_closes_the_batches_under_it(column):
    """A Flight client that stops early: the source's cursor is closed with the stream."""
    table, _types = _duck(f"SELECT {column} AS v FROM range(3)")
    closed: list[bool] = []

    def batches():
        try:
            yield from table.to_batches(max_chunksize=1)
        finally:
            closed.append(True)

    _schema, streamed = streamed_form(table.schema, batches(), "duckdb")
    next(streamed)
    assert closed == []
    streamed.close()  # type: ignore[attr-defined]
    assert closed == [True]
