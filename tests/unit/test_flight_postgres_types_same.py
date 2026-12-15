# Copyright (c) 2026 Kenneth Stott
# Canary: 8d3f61a2-4b7e-4c95-a0e6-2f19c7b5d384
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
# ruff: noqa: F811 -- a fixture imported here is redefined by each test that takes it

"""A Flight SQL read on the PostgreSQL engine streams the same Arrow types and values whether the
response cache keeps its answer or not (REQ-1867, REQ-1222). The read the cache keeps is the rows
every other protocol reads; the one it does not is ADBC's batches, with each type ADBC would give
in its own wire form cast in the statement to one it gives as the rows do."""

# Requirements: REQ-1222, REQ-1867, REQ-1897, REQ-1961

from __future__ import annotations

import asyncio
from decimal import Decimal

import pyarrow as pa
import pytest

from provisa.api.flight.server import ProvisaFlightServer
from provisa.compiler.result_shape import RegisteredType
from provisa.core.rpc_loop import run_rpc
from provisa.executor.result import is_arrow
from tests.unit.test_cache_hit_same_as_miss import _cache_bound  # noqa: F401  (autouse)
from tests.unit.test_cached_entry_same_per_engine import (  # noqa: F401  (fixtures)
    _POSTGRES,
    _Cached,
    _no_residency,
    _of,
    _sent,
    postgres,
)

pytestmark = pytest.mark.unit


async def _uncached_flight(cached: _Cached) -> pa.Table:
    """What Flight SQL streams of ``cached``'s statement when the response cache keeps nothing."""
    server = ProvisaFlightServer.__new__(ProvisaFlightServer)
    server._state = cached.state

    def miss() -> pa.Table:
        def stream():
            from provisa.pgwire import _pipeline

            tee = _pipeline.response_cache_tee
            _pipeline.response_cache_tee = lambda *_a, **_k: None  # type: ignore[assignment]
            try:
                kept, schema, batches = server._engine_arrow_through_cache(cached._plan(), [])
            finally:
                _pipeline.response_cache_tee = tee
            assert kept is None
            return schema, batches

        schema, batches = run_rpc(stream)
        return pa.Table.from_batches(list(batches), schema=schema)

    return await asyncio.to_thread(miss)


async def _assert_uncached_is_kept(postgres, sql: str, shape=None) -> None:
    kept = _sent(await _Cached(postgres(sql), shape).flight())
    assert _sent(await _uncached_flight(_Cached(postgres(sql), shape))) == kept


@pytest.mark.parametrize("values", list(_POSTGRES.values()), ids=list(_POSTGRES))
async def test_an_uncached_postgresql_flight_read_is_the_kept_one(postgres, values):
    await _assert_uncached_is_kept(postgres, _of(values))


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
async def test_an_uncached_registered_postgresql_column_is_the_kept_one(
    postgres, registered, value
):
    shape = [("v", RegisteredType(registered))]
    await _assert_uncached_is_kept(postgres, _of([value]), shape)


async def test_columns_of_one_name_keep_their_own_types(postgres):
    sql = "SELECT 1.5::numeric AS v, 'a0eebc99-9c0b-4ef8-bb6d-6bb9bd380a11'::uuid AS v, 2 AS w"
    await _assert_uncached_is_kept(postgres, sql)


async def test_an_ordered_read_keeps_its_order(postgres):
    sql = "SELECT g::numeric AS v FROM generate_series(1, 5000) AS g ORDER BY g DESC"
    await _assert_uncached_is_kept(postgres, sql)


async def test_an_empty_read_of_registered_columns_has_the_kept_types(postgres):
    sql = "SELECT 1.5::numeric AS v, 7 AS w WHERE false"
    shape = [("v", RegisteredType("numeric(10,2)")), ("w", RegisteredType("integer"))]
    await _assert_uncached_is_kept(postgres, sql, shape)


async def test_a_registered_wide_decimal_keeps_its_digits(postgres):
    """A numeric is cast in no statement: the double of an unregistered one is read from its
    text, and a registered one is read exact from the same text."""
    sql = _of(["12345678901234567.89::numeric(19,2)", "0.29::numeric(19,2)"])
    shape = [("v", RegisteredType("numeric(19,2)"))]
    await _assert_uncached_is_kept(postgres, sql, shape)
    await _assert_uncached_is_kept(postgres, sql)


async def test_an_array_column_has_the_statement_read_as_rows(postgres):
    """ADBC reads an array of two dimensions as one, and no description says how many: rows."""
    read = postgres("SELECT ARRAY[[1, 2], [3, 4]] AS v").execute_engine_read(
        None, kept=False, authorization=None
    )
    assert not is_arrow(read) and read.rows == [([[1, 2], [3, 4]],)]


async def test_an_uncached_read_of_castable_types_is_still_adbc_s_batches(postgres):
    """REQ-1222: the zero-copy read is kept; its statement casts what ADBC would get wrong, and a
    numeric comes as ADBC's exact text of it, typed as the plan's registration says."""
    engine = postgres("SELECT 1.5::numeric AS v, 7 AS w, 'x' AS v")
    read = engine.execute_engine_read(None, kept=False, authorization=None)
    assert is_arrow(read)
    assert read.schema.names == ["v", "w", "v"]
    assert read.schema.field(1).type == pa.int64()
    assert read.column_types == ["numeric", "int4", "text"]
    # Its rows are psycopg2's (pg_runtime.postgres_rows): the numeric a Decimal (REQ-1867).
    assert repr(read.rows) == repr([(Decimal("1.5"), 7, "x")])
