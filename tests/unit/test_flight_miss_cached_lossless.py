# Copyright (c) 2026 Kenneth Stott
# Canary: c4d5563b-6166-419b-8633-25b437b6525e
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What a Flight SQL miss on the engine streams, and what it leaves in the response cache (REQ-1867,
REQ-1897). Flight's Arrow types hold less than the engine's read of some values: the entry is the
engine's read, so a later hit on any protocol answers as that protocol's own miss does. The values
Flight itself streams are the engine's: a ``UHUGEINT`` past 2**127 its value, a ``TIMETZ`` its text
with its offset, a ``UNION``'s each read by the member it holds."""

# Requirements: REQ-1867, REQ-1897, REQ-1961, REQ-2171, REQ-2194

from __future__ import annotations

import asyncio
from datetime import time, timedelta, timezone
from decimal import Decimal
from typing import Any

import pyarrow as pa
import pytest
import sqlglot

from provisa.api.flight.server import ProvisaFlightServer
from provisa.compiler.result_shape import RegisteredType
from provisa.core.request_context import require_current_org
from provisa.core.rpc_loop import run_rpc
from provisa.executor import trino_flight
from provisa.executor.drivers.arrow_result import arrow_table_rows
from provisa.executor.result import ArrowResult, ArrowStreamResult, QueryResult
from provisa.federation.duckdb_runtime import DuckDBFederationRuntime
from provisa.federation.runtime_support import ColumnTypeMismatch, arrow_batches_from_rows
from provisa.pgwire._pipeline import _mint_stamp, check_response_cache, check_response_cache_arrow
from tests.bound_statements import duck
from tests.helpers import RendersTrees
from tests.unit.test_cache_hit_same_as_miss import (  # noqa: F401  (_cache_bound: autouse)
    _DUCKDB,
    _SHAPES,
    _answers,
    _cache_bound,
    _column,
)
from tests.unit.test_raw_sql_response_cache import _plan, _state
from tests.unit.test_response_cache_shared import FakeCacheStore
from tests.unit.test_trino_flight_arrow import _CORPUS, _corpus_table


@pytest.fixture(autouse=True)
def _no_residency(monkeypatch):
    async def none(_state, _plan):
        return None

    monkeypatch.setattr("provisa.api.flight.server._prepare_engine_residency", none)


class _DuckDB(RendersTrees):
    """The DuckDB engine: its runtime's own reads, of a statement in its own dialect."""

    dialect = "duckdb"

    def __init__(self, runtime: DuckDBFederationRuntime, sql: str) -> None:
        self._runtime, self._sql = runtime, sql

    def execute_engine_read(self, _statement, *, kept, authorization):
        return self._runtime.run_sync(duck(self._sql))

    def miss(self) -> ArrowResult:
        """What every other protocol's miss reads."""
        read = self._runtime.run_sync(duck(self._sql))
        assert isinstance(read, ArrowStreamResult)
        table = pa.Table.from_batches(read.arrow_batches(), schema=read.schema)
        return ArrowResult(table, read.column_types, to_rows=read._to_rows)


class _Arrow(RendersTrees):
    """An engine whose read is ``result``'s batches."""

    dialect = "duckdb"

    def __init__(self, result: ArrowResult) -> None:
        self._result = result

    def execute_engine_read(self, _statement, *, kept, authorization):
        table = self._result.table
        return ArrowStreamResult(
            table.schema,
            iter(table.to_batches()),
            self._result.column_types,
            to_rows=self._result._to_rows,
        )


@pytest.fixture
def runtime():
    rt = DuckDBFederationRuntime()
    yield rt
    rt.close()


def _shaped(shape: list[tuple[str, str]] | None) -> Any:
    if shape is None:
        return None

    class _Kept:
        def now(self):
            return shape

        async def __call__(self):
            return shape

    return _Kept()


def _org_state() -> Any:
    """The state of the org the suite's work is bound to."""
    state = _state(FakeCacheStore())
    state.org_id = require_current_org()
    return state


async def _kept(engine: Any, shape: list[tuple[str, str]] | None = None) -> tuple[Any, Any, Any]:
    """What a cacheable Flight SQL miss on ``engine`` streams, then the hits of what it kept: a row
    or Arrow encoder's, and Flight SQL's own."""
    state = _org_state()
    state.federation_engine = engine
    state.flight_global_cap = None
    server = ProvisaFlightServer.__new__(ProvisaFlightServer)
    server._state = state

    def plan() -> Any:
        return _plan(
            physical_sql="SELECT 1",
            physical_tree=sqlglot.parse_one("SELECT 1"),
            stamp=_mint_stamp(),
            result_shape=_shaped(shape),
        )

    def miss() -> pa.Table:
        def stream():
            cached, schema, batches = server._engine_arrow_through_cache(plan(), [])
            assert cached is None
            return schema, batches

        schema, batches = run_rpc(stream)
        return pa.Table.from_batches(list(batches), schema=schema)

    streamed = await asyncio.to_thread(miss)
    return (
        streamed,
        await check_response_cache(plan(), state),
        await check_response_cache_arrow(plan(), state),
    )


_U = "UNION(h HUGEINT, u UHUGEINT, t VARCHAR, z TIMETZ)"
_UNION = " UNION ALL ".join(
    f"(SELECT {v}::{_U} AS v)"
    for v in (
        f"({2**100})::HUGEINT",
        f"({2**128 - 1})::UHUGEINT",
        "'x'",
        "'01:02:03+02'::TIMETZ",
        "NULL",
    )
)
_HELD = [2**100, 2**128 - 1, "x", time(1, 2, 3, tzinfo=timezone(timedelta(hours=2))), None]


@pytest.mark.parametrize("shape", list(_SHAPES))
@pytest.mark.parametrize("type_name", list(_DUCKDB))
async def test_a_hit_on_what_a_flight_miss_kept_is_the_protocols_own_miss(
    runtime, type_name, shape
):
    engine = _DuckDB(runtime, _column(type_name, shape))
    streamed, hit, flight_hit = await _kept(engine)
    assert await _answers(hit) == await _answers(engine.miss())
    assert flight_hit.schema == streamed.schema and flight_hit.equals(streamed)


@pytest.mark.parametrize(
    "expr,arrow,value",
    [
        (f"({2**128 - 1})::UHUGEINT", pa.decimal256(39, 0), Decimal(2**128 - 1)),
        (f"({2**127})::UHUGEINT", pa.decimal256(39, 0), Decimal(2**127)),
        ("0::UHUGEINT", pa.decimal256(39, 0), Decimal(0)),
        (f"({2**127 - 1})::HUGEINT", pa.decimal256(39, 0), Decimal(2**127 - 1)),
        (f"({-(2**127) + 1})::HUGEINT", pa.decimal256(39, 0), Decimal(-(2**127) + 1)),
        ("(-7)::HUGEINT", pa.decimal256(39, 0), Decimal(-7)),
        (f"('{-(10**45)}')::VARINT", pa.string(), str(-(10**45))),
        ("'0101'::BIT", pa.string(), "0101"),
        ("'01:02:03.5+02'::TIMETZ", pa.string(), "01:02:03.5+02"),
        ("'24:00:00-05:30'::TIMETZ", pa.string(), "24:00:00-05:30"),
        ("'01:02:03+00'::TIMETZ", pa.string(), "01:02:03+00"),
    ],
)
@pytest.mark.parametrize("terminal", ["flight sql", "run_arrow_stream", "run_arrow"])
async def test_an_arrow_client_is_streamed_the_engines_value(runtime, terminal, expr, arrow, value):
    sql = f"SELECT {expr} AS v"
    if terminal == "flight sql":
        table = (await _kept(_DuckDB(runtime, sql)))[0]
    elif terminal == "run_arrow":
        table = runtime.run_arrow(duck(sql))
    else:
        schema, batches = runtime.run_arrow_stream(duck(sql))
        table = pa.Table.from_batches(batches, schema=schema)
    assert table.schema.field("v").type == arrow
    assert table.to_pylist() == [{"v": value}]
    table.validate(full=True)  # every value within what its type states


_UNION_SHAPES = {
    "top": ("v", lambda v: v),
    "list": ("[v, NULL]", lambda v: [v, None]),
    "array": ("array_value(v, NULL)", lambda v: (v, None)),
    "struct": ("{'f': v, 'g': 1}", lambda v: {"f": v, "g": 1}),
    "map": ("MAP {'k': v}", lambda v: {"k": v}),
    "nested": ("[{'f': [v]}]", lambda v: [{"f": [v]}]),
}


@pytest.mark.parametrize("shape", list(_UNION_SHAPES))
async def test_a_unions_values_are_each_its_members_on_every_protocol(runtime, shape):
    expr, held = _UNION_SHAPES[shape]
    engine = _DuckDB(runtime, f"SELECT {expr} AS v FROM ({_UNION})")
    miss = engine.miss()
    assert miss.rows == [(held(v),) for v in _HELD]
    wanted = await _answers(miss)
    _streamed, hit, _flight = await _kept(engine)
    assert hit.rows == miss.rows
    assert await _answers(hit) == wanted


@pytest.mark.parametrize("column", range(len(_CORPUS)), ids=[c[0] for c in _CORPUS])
async def test_a_hit_on_what_a_flight_miss_on_trino_kept_is_the_protocols_own_miss(column):
    """A Trino column the proxy sends as text or as JSON is read by its field's metadata."""
    table = _corpus_table().select([column]).rename_columns(["v"])
    field = _corpus_table().schema.field(column).with_name("v")
    table = pa.Table.from_arrays(table.columns, schema=pa.schema([field]))
    miss = ArrowResult(
        table, trino_flight.column_types(table.schema), to_rows=trino_flight.trino_rows
    )
    streamed, hit, flight_hit = await _kept(_Arrow(miss))
    assert await _answers(hit) == await _answers(miss)
    for sent in (streamed, flight_hit):  # by repr: an array of the corpus holds a NaN
        assert sent.schema == table.schema and repr(sent.to_pylist()) == repr(table.to_pylist())


async def test_a_column_flight_reads_as_its_registered_type_is_kept_as_the_engine_read_it():
    """A numeric registered with no size is floating point to Flight and exact to the others."""
    exact = pa.table({"v": pa.array([Decimal("0.10"), None], pa.decimal128(38, 2))})
    miss = ArrowResult(exact, ["DECIMAL(38,2)"], to_rows=arrow_table_rows)
    streamed, hit, flight_hit = await _kept(_Arrow(miss), [("v", RegisteredType("numeric"))])
    assert streamed.schema.field("v").type == pa.float64() and flight_hit.equals(streamed)
    assert await _answers(hit) == await _answers(miss)


async def test_a_registered_zoned_time_is_streamed_with_its_offset(runtime):
    engine = _DuckDB(runtime, "SELECT '01:02:03.5+02'::TIMETZ AS v")
    streamed, _hit, flight_hit = await _kept(engine, [("v", RegisteredType("timetz"))])
    assert streamed.to_pylist() == [{"v": "01:02:03.5+02"}] and flight_hit.equals(streamed)


@pytest.mark.parametrize("registered", [None, "timetz", "text"])
def test_a_row_sources_zoned_time_is_streamed_with_its_offset(registered):
    two = time(1, 2, 3, tzinfo=timezone(timedelta(hours=2)))
    shape = None if registered is None else [("v", RegisteredType(registered))]
    rows = [(two,), (None,), ("24:00:00+00",)]
    schema, batches = arrow_batches_from_rows(QueryResult(rows, ["v"]), shape=shape, batch_rows=1)
    table = pa.Table.from_batches(batches, schema=schema)
    assert table.column("v").to_pylist() == ["01:02:03+02", None, "24:00:00+00"]


def test_a_nested_zoned_time_of_a_row_source_is_streamed_with_its_offset():
    two = time(1, 2, 3, tzinfo=timezone(timedelta(hours=2)))
    rows = [({"a": [two], "b": time(4, 5)},)]
    _schema, batches = arrow_batches_from_rows(QueryResult(rows, ["v"]))
    assert [b.to_pylist() for b in batches] == [[{"v": {"a": ["01:02:03+02"], "b": time(4, 5)}}]]


def test_a_zoned_time_in_a_column_registered_as_a_time_is_refused_by_name():
    rows = [(time(1, 2, 3, tzinfo=timezone(timedelta(hours=2))),)]
    with pytest.raises(ColumnTypeMismatch, match="'v'"):
        arrow_batches_from_rows(QueryResult(rows, ["v"]), shape=[("v", RegisteredType("time"))])


def test_a_flight_read_dropped_before_its_end_is_closed_and_keeps_nothing(runtime):
    """The client cancels: the engine's read ends, and no entry is written of half an answer."""
    state = _org_state()
    state.federation_engine = _DuckDB(runtime, "SELECT * FROM range(1000000) t(v)")
    state.flight_global_cap = 1
    server = ProvisaFlightServer.__new__(ProvisaFlightServer)
    server._state = state
    plan = _plan(
        physical_sql="SELECT 1", physical_tree=sqlglot.parse_one("SELECT 1"), stamp=_mint_stamp()
    )
    for pulled in (0, 1):
        _hit, _schema, batches = run_rpc(lambda: server._engine_arrow_through_cache(plan, []))
        for _ in range(pulled):
            next(batches)
        assert len(runtime._streams) == 1
        batches.release()
        assert len(runtime._streams) == 0
    assert state.response_cache_store._data == {}
