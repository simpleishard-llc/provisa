# Copyright (c) 2026 Kenneth Stott
# Canary: 5c0e7a92-1f4b-4d36-9b83-e27d6a40c8f1
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-236: a statement that reads a small candidate table makes it hot. The API stage, which every
protocol's reads pass, asks for it (``materialization._ApiStage._promote_on_read``)."""

# Requirements: REQ-236

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
import sqlglot

from provisa.api.data import materialization
from provisa.cache import hot_tables
from provisa.cache.hot_tables import HotTableCandidate, HotTableManager
from provisa.executor.result import QueryResult
from provisa.federation.replica_address import ReplicaRoutes
from provisa.transpiler.bind_style import BoundStatement
from tests.bound_statements import held_remote

REGIONS = 11  # pg's public.regions, a candidate
ORDERS = 12  # pg's public.orders, none

READ = 'SELECT * FROM "pg"."public"."regions" WHERE "id" = 1'
COUNT = 'SELECT COUNT(*) FROM (SELECT 1 FROM "pg"."public"."regions" LIMIT 101) AS sized'
LOAD = 'SELECT * FROM "pg"."public"."regions"'


class _Engine:
    """An engine reading PostgreSQL in place, whose ``regions`` holds ``rows``."""

    def __init__(self) -> None:
        self.engine = SimpleNamespace(
            dialect="duckdb", connectors={"postgresql": SimpleNamespace(reads_in_place=True)}
        )
        self.rows: list[tuple] = [(1, "north"), (2, "south")]
        self.sent: list[str] = []
        self.on_load = None

    def engine_physical(self, tree) -> str:
        return tree.sql(dialect="postgres")

    def bound(self, physical: str, values) -> BoundStatement:
        return BoundStatement(physical, tuple(values), None)

    async def execute_engine(self, statement, *_args, **_kwargs):
        self.sent.append(statement.text)
        if statement.text == COUNT:
            return QueryResult(rows=[(len(self.rows),)], column_names=["count"])
        answer = QueryResult(rows=list(self.rows), column_names=["id", "name"])
        if self.on_load is not None:
            on_load, self.on_load = self.on_load, None
            await on_load()
        return answer


@pytest.fixture
def engine() -> _Engine:
    return _Engine()


@pytest.fixture
async def manager(monkeypatch):
    monkeypatch.setattr(hot_tables, "_scope_parts", lambda: ("acme", 7))
    mgr = HotTableManager(redis_url=None, auto_threshold=100, max_rows=1000)
    await mgr._connect()
    await mgr._redis.flushall()
    mgr.register_candidate(HotTableCandidate(REGIONS, "regions", "id", "pg", "public", {}))
    yield mgr
    await mgr._redis.flushall()
    await mgr.close()


@pytest.fixture
def state(engine, manager) -> SimpleNamespace:
    return SimpleNamespace(
        tables=[
            {
                "id": table_id,
                "source_id": "pg",
                "schema_name": "public",
                "table_name": name,
                "columns": [],
            }
            for table_id, name in ((REGIONS, "regions"), (ORDERS, "orders"))
        ],
        hot_manager=manager,
        federation_engine=engine,
        api_endpoints={},
        source_types={"pg": "postgresql"},
        source_catalogs={"pg": "pg"},
        replica_routes=ReplicaRoutes(),
        graphql_remote_sources=held_remote({}),
        grpc_remote_sources=held_remote({}),
    )


@pytest.fixture
def spawned(monkeypatch) -> list:
    """The futures of the promotions reads started."""
    started: list = []
    real = materialization.spawn_background

    def spawn(coro, *, name):
        assert name == "hot-table-promote"
        started.append(real(coro, name=name))
        return started[-1]

    monkeypatch.setattr(materialization, "spawn_background", spawn)
    return started


async def _read(state, sql: str = READ) -> dict:
    """What the API stage puts in for ``sql``."""
    _landed, inline, _dropped = await materialization._materialize_api_to_engine_cache(
        sqlglot.parse_one(sql, read="postgres"), state, table_ids=(REGIONS, ORDERS)
    )
    return inline


async def _settled(spawned: list) -> None:
    for future in spawned:
        await asyncio.wrap_future(future)


async def test_a_read_of_a_small_candidate_makes_it_hot_whole(state, engine, manager, spawned):
    assert await _read(state) == {}
    await _settled(spawned)
    assert engine.sent == [COUNT, LOAD]
    assert manager.get_entry(REGIONS).rows == [
        {"id": 1, "name": "north"},
        {"id": 2, "name": "south"},
    ]
    assert await _read(state) == {"regions": manager.get_entry(REGIONS)}
    assert len(spawned) == 1


async def test_a_read_of_a_table_that_is_no_candidate_asks_nothing(state, engine, spawned):
    await _read(state, 'SELECT * FROM "pg"."public"."orders"')
    assert spawned == [] and engine.sent == []


async def test_a_candidate_above_the_threshold_is_counted_once(state, engine, manager, spawned):
    engine.rows = [(i, "x") for i in range(101)]
    await _read(state)
    await _settled(spawned)
    await _read(state)
    assert not manager.is_hot(REGIONS)
    assert engine.sent == [COUNT] and len(spawned) == 1


async def test_a_candidate_past_the_byte_ceiling_is_loaded_once(state, engine, manager, spawned):
    manager._max_bytes = 10
    await _read(state)
    await _settled(spawned)
    await _read(state)
    assert not manager.is_hot(REGIONS)
    assert engine.sent == [COUNT, LOAD] and len(spawned) == 1


async def test_an_empty_candidate_is_loaded_once(state, engine, spawned):
    engine.rows = []
    await _read(state)
    await _settled(spawned)
    await _read(state)
    assert engine.sent == [COUNT, LOAD] and len(spawned) == 1


async def test_a_read_while_the_table_is_promoted_loads_it_no_second_time(
    state, engine, manager, spawned
):
    async def read_again():
        await _read(state)
        await manager.promote_on_read(engine, REGIONS)

    engine.on_load = read_again
    await _read(state)
    await _settled(spawned)
    assert engine.sent == [COUNT, LOAD] and len(spawned) == 1


async def test_a_write_while_the_table_is_promoted_is_in_the_rows_held(
    state, engine, manager, spawned
):
    """The rows read are those before the write: the table is loaded again, not left stale."""

    async def write():
        engine.rows = [(1, "written")]
        await manager.refresh_after_write(engine, REGIONS)

    engine.on_load = write
    await _read(state)
    await _settled(spawned)
    assert manager.get_entry(REGIONS).rows == [{"id": 1, "name": "written"}]


async def test_a_promotion_that_fails_is_tried_by_the_next_read(state, engine, manager, spawned):
    async def unreachable():
        raise RuntimeError("source unreachable")

    engine.on_load = unreachable
    await _read(state)
    await _settled(spawned)
    assert not manager.is_hot(REGIONS)
    await _read(state)
    await _settled(spawned)
    assert manager.is_hot(REGIONS)


@pytest.mark.parametrize(
    "write",
    [
        """UPDATE "pg"."public"."regions" SET "name" = 'x' WHERE "id" = 1""",
        'INSERT INTO "pg"."public"."orders" SELECT * FROM "pg"."public"."regions"',
    ],
)
async def test_a_write_promotes_nothing(state, engine, spawned, write):
    await _read(state, write)
    assert spawned == [] and engine.sent == []


async def test_a_table_read_from_its_replica_is_not_loaded_from_its_source(state, engine, spawned):
    """REQ-030: the operator's floor keeps its reads off the source; so does promotion."""
    state.replica_routes = ReplicaRoutes(floored={REGIONS: ("pg", "replicate")})
    await _read(state)
    assert spawned == [] and engine.sent == []


async def test_a_source_the_engine_does_not_read_in_place_is_not_asked(state, engine, spawned):
    engine.engine.connectors = {}
    await _read(state)
    assert spawned == [] and engine.sent == []
