# Copyright (c) 2026 Kenneth Stott
# Canary: 6f132421-77ce-42a2-b40e-d1e1d8e304e3
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A row rule on a session variable gives exactly the bound rows on a DIRECT PostgreSQL read.

Nothing runs ``SET LOCAL provisa.<var>`` on a pooled source connection (and under pgBouncer
transaction pooling a session-level SET would not hold anyway), so the statement the source's
driver receives must carry the request's value as a literal, never ``current_setting``. The read
goes through the one pipeline to the DIRECT terminal; a recording driver takes the statement the
source would get and runs it on an in-memory database holding the source's rows, which, like a
PostgreSQL connection no one SET, knows no ``provisa.<var>`` setting."""

# Requirements: REQ-001, REQ-041, REQ-1682

from __future__ import annotations

from typing import Any, cast

import duckdb
import pytest

from provisa.cache.store import NoopCacheStore
from provisa.compiler.rls import RLSContext
from provisa.core.request_context import current_session_vars
from provisa.executor.pool import SourcePool
from provisa.executor.result import QueryResult
from provisa.federation.runtime import EngineRuntime
from provisa.transpiler.bind_style import PYFORMAT, BoundStatement
from provisa.transpiler.router import Route
from tests.unit.test_governed_plan_stages import _SQL
from tests.unit.test_governed_plan_stages import pipeline  # noqa: F401  (the pipeline fixture)

_RULE = "region = current_setting('provisa.user_region')"
_ROWS = [(1, "east"), (2, "west"), (3, "east"), (4, "west")]


class _RecordingPostgres:
    """The source's driver as the DIRECT terminal sees it: PostgreSQL's bind style, and each
    statement it is handed recorded and run over the source's rows."""

    bind_style = PYFORMAT

    def __init__(self) -> None:
        self.statements: list[str] = []
        self._db = duckdb.connect()
        self._db.execute("CREATE SCHEMA sales")
        self._db.execute("CREATE TABLE sales.orders (id INTEGER, region VARCHAR)")
        self._db.executemany("INSERT INTO sales.orders VALUES (?, ?)", _ROWS)

    async def execute(self, statement: BoundStatement) -> QueryResult:
        assert not statement.values, statement
        self.statements.append(statement.text)
        cur = self._db.execute(statement.text)
        return QueryResult(rows=cur.fetchall(), column_names=[d[0] for d in cur.description])

    async def close(self) -> None:
        self._db.close()


class _DirectTerminal:
    """The runtime's DIRECT terminal itself, with no federation engine behind it: a single-source
    read never reaches one."""

    execute_native = EngineRuntime.execute_native


@pytest.fixture
async def direct_pg(pipeline):  # noqa: F811
    """The pipeline's analyst under the session-variable rule, its source on a recording driver."""
    state = pipeline.state
    state.rls_contexts["analyst"] = RLSContext(rules={state.tables[0]["id"]: _RULE})
    driver = _RecordingPostgres()
    pools = SourcePool()
    await pools.add_driver("pg", cast(Any, driver), "postgres", made_at=0)
    state.source_pools = pools
    state.federation_engine = _DirectTerminal()
    state.response_cache_store = NoopCacheStore()  # AppState always holds a store
    yield pipeline, driver
    await driver.close()


async def _read(pipe, bound: dict[str, str]) -> set[int]:
    token = current_session_vars.set(bound)
    try:
        plan = await pipe.mod._govern_and_route(_SQL, "analyst")
        assert plan.route == Route.DIRECT and plan.source_id == "pg"
        result = await pipe.mod._execute_plan(plan, pipe.state)
    finally:
        current_session_vars.reset(token)
    return {row[0] for row in result.rows}


async def test_the_bound_region_gets_exactly_its_rows(direct_pg):
    pipe, driver = direct_pg
    assert await _read(pipe, {"user_region": "east"}) == {1, 3}
    assert await _read(pipe, {"user_region": "west"}) == {2, 4}
    for text in driver.statements:
        assert "current_setting" not in text.lower(), text


async def test_an_unbound_region_gets_no_row(direct_pg):
    pipe, driver = direct_pg
    assert await _read(pipe, {}) == set()
    assert "current_setting" not in driver.statements[-1].lower()


async def test_a_value_is_data_never_sql(direct_pg):
    pipe, _driver = direct_pg
    assert await _read(pipe, {"user_region": "east' OR '1'='1"}) == set()
