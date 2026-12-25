# Copyright (c) 2026 Kenneth Stott
# Canary: 3210aaf0-e519-49b0-a2bf-3b9e89a6df2e
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-232, REQ-1877: a statement whose rows held hot turn a cross-source join into a direct one
is planned once while the hot rows stay as they are.

The routing bench (demo/named/perf/bench/results/routing-2026-12-18.md) found such a statement
cost Provisa about 50 ms a request: it was never served from the routing cache, so every repeat
put the hot rows in again (a VALUES CTE built from every row) and lowered the result for its
source again. The route and its lowering are now kept with the governed statement under the hot
tier's generation, which moves whenever a table's held rows change."""

# Requirements: REQ-232, REQ-1877

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from provisa.audit.context import audit_identity_scope
from provisa.cache import hot_tables
from provisa.cache.hot_tables import HotTableCandidate, HotTableEntry, HotTableManager
from provisa.compiler.directives import NO_CACHE_HINT
from provisa.pgwire import _pipeline, governed_plan
from provisa.transpiler import transpile
from provisa.transpiler.bind_style import DOLLAR
from provisa.transpiler.router import Route
from tests.sql_text import entry_statement
from tests.unit import test_req_913_one_parse as one_parse
from tests.unit.test_req_913_compiled_repeat_no_copy import _Engine
from tests.hot_rows import ProcessMarks, hold

pytestmark = pytest.mark.asyncio

_TYPES = {
    "id": "integer",
    "customer_id": "integer",
    "amount": "decimal(10,2)",
    "name": "varchar(100)",
    "email": "varchar(100)",
    "region": "varchar(10)",
}
_HOT_COLUMNS = ("id", "name", "email", "region")
# orders on supply, customers (the dimension) on sales: a cross-source join.
_JOIN = one_parse.GOVERNED_JOIN


def _rows(prefix: str) -> list[dict]:
    return [
        {"id": i, "name": f"{prefix}{i}", "email": f"{prefix}{i}@x", "region": "EU"}
        for i in range(25)
    ]


def _entry(prefix: str) -> HotTableEntry:
    return HotTableEntry(
        one_parse.CUSTOMERS,
        "customers",
        "sales_pg",
        "sales",
        "id",
        rows=_rows(prefix),
        column_names=list(_HOT_COLUMNS),
        column_types={c: _TYPES[c] for c in _HOT_COLUMNS},
    )


@pytest.fixture
def counted(monkeypatch):
    """The one-parse stand-in state with orders moved to a second source and customers held hot,
    served as the app's; every optimize-and-route and every direct lowering counted."""
    import provisa.api.app as app_mod

    tables_of = one_parse._tables

    def tables() -> list[dict]:
        tables = tables_of()
        tables[0]["source_id"] = "supply-pg"
        for table in tables:
            for column in table["columns"]:
                column["data_type"] = _TYPES[column["column_name"]]
        return tables

    monkeypatch.setattr(one_parse, "_tables", tables)
    state = one_parse._state()
    state.source_types = {"sales-pg": "postgresql", "supply-pg": "postgresql"}
    state.source_dialects = {"sales-pg": "postgres", "supply-pg": "postgres"}
    state.source_catalogs = {"sales-pg": "sales_pg", "supply-pg": "supply_pg"}
    state.source_pools = SimpleNamespace(
        source_ids=["sales-pg", "supply-pg"],
        bind_style=lambda _sid: DOLLAR,
        has=lambda _sid: True,
        vector_capability=lambda _sid: None,
    )
    state.federation_engine = _Engine()
    state.federation_engine.engine = SimpleNamespace(
        name="duckdb", dialect="duckdb", catalog_qualified=True
    )
    monkeypatch.setattr(app_mod, "state", state, raising=False)
    monkeypatch.setattr(governed_plan, "_rebuild_in_progress", lambda: False)
    monkeypatch.setattr("provisa.audit.pipeline.write_audit", AsyncMock(return_value=None))
    monkeypatch.setattr(hot_tables, "_scope_parts", lambda: ("acme", 1))
    state.hot_manager = HotTableManager(
        redis_url=None, auto_threshold=100, max_rows=1000, marks=ProcessMarks()
    )
    hold(state.hot_manager, _entry("a"))

    calls = {"route": 0, "lower": 0}
    real_route, real_lower = _pipeline._optimize_and_route, transpile.lowered_statement

    async def route(*args, **kwargs):  # type: ignore[no-untyped-def]
        calls["route"] += 1
        return await real_route(*args, **kwargs)

    def lower(*args, **kwargs):  # type: ignore[no-untyped-def]
        calls["lower"] += 1
        return real_lower(*args, **kwargs)

    monkeypatch.setattr(_pipeline, "_optimize_and_route", route)
    monkeypatch.setattr(transpile, "lowered_statement", lower)
    with audit_identity_scope("u-1", "test"):
        yield state, calls


async def _plan(sql: str = _JOIN):
    return await _pipeline._govern_and_route(sql, "analyst")


async def test_a_repeated_hot_table_statement_is_planned_once(counted):
    state, calls = counted
    first = await _plan()
    assert (first.route, first.source_id) == (Route.DIRECT, "supply-pg")
    assert "a0@x" in first.sql
    for _ in range(5):
        again = await _plan()
        assert (again.route, again.source_id, again.sql) == (
            first.route,
            first.source_id,
            first.sql,
        )
    assert calls == {"route": 1, "lower": 1}


async def test_another_value_is_planned_under_its_own_value(counted):
    """A statement with another value is kept for itself: no value of one reaches the other."""
    state, calls = counted
    first = await _plan()
    other = await _plan(_JOIN.replace("o.amount > 10", "o.amount > 777"))
    assert "777" in other.sql or 777 in (other.exec_params or ())
    assert "777" not in first.sql and 777 not in (first.exec_params or ())
    again = await _plan()
    assert (again.sql, again.exec_params) == (first.sql, first.exec_params)
    assert calls["route"] == calls["lower"] <= 2


async def test_changed_hot_rows_plan_the_statement_again(counted):
    state, calls = counted
    await _plan()
    hold(state.hot_manager, _entry("b"))  # loaded again: the generation moves
    again = await _plan()
    assert calls == {"route": 2, "lower": 2}
    assert "b0@x" in again.sql and "a0@x" not in again.sql
    await _plan()
    assert calls == {"route": 2, "lower": 2}


async def test_a_table_no_longer_hot_is_federated_again(counted):
    state, calls = counted
    assert (await _plan()).route == Route.DIRECT
    await state.hot_manager.invalidate(one_parse.CUSTOMERS)
    assert (await _plan()).route == Route.ENGINE
    assert calls["route"] == 2


async def test_the_kept_statement_is_never_handed_out(counted):
    """Each request is given its own routed tree: a stage that changes it changes no other's."""
    state, calls = counted
    await _plan()
    trees = []
    real = _pipeline._hot_routed

    async def routed(*args, **kwargs):  # type: ignore[no-untyped-def]
        result = await real(*args, **kwargs)
        trees.append(result[0])
        return result

    _pipeline._hot_routed = routed  # type: ignore[assignment]
    try:
        await _plan()
        await _plan()
    finally:
        _pipeline._hot_routed = real  # type: ignore[assignment]
    assert len(trees) == 2 and trees[0] is not trees[1]
    assert trees[0].sql(dialect="postgres") == trees[1].sql(dialect="postgres")


_ONE_TABLE = "SELECT c.id, c.name FROM sales.customers c ORDER BY c.id"


def _marks_asked(state, monkeypatch) -> list:  # type: ignore[no-untyped-def]
    """The write marks looked up from now on, by the tables asked of."""
    asked: list = []
    real = state.hot_manager._marks.standing

    async def standing(place, table_ids):  # type: ignore[no-untyped-def]
        asked.append(set(table_ids))
        return await real(place, table_ids)

    monkeypatch.setattr(state.hot_manager._marks, "standing", standing)
    return asked


def _candidate(state, *, every_read: bool) -> None:  # type: ignore[no-untyped-def]
    state.hot_manager.register_candidate(
        HotTableCandidate(
            one_parse.CUSTOMERS,
            "customers",
            "id",
            "sales_pg",
            "sales",
            {c: _TYPES[c] for c in _HOT_COLUMNS},
            every_read=every_read,
        )
    )


def _declared_hot(state) -> None:  # type: ignore[no-untyped-def]
    _candidate(state, every_read=True)


@pytest.fixture
def promoted(monkeypatch) -> list:
    """The tables whose promotion a read starts from now on."""
    from provisa.api.data import materialization

    started: list = []

    def spawn(coro, *, name):  # type: ignore[no-untyped-def]
        assert name == "hot-table-promote"
        started.append(coro.cr_frame.f_locals["table_id"])
        coro.close()

    monkeypatch.setattr(materialization, "spawn_background", spawn)
    # The stand-in engine reads its PostgreSQL sources in place.
    monkeypatch.setattr("provisa.federation.strategy.engine_attaches", lambda *_a: True)
    return started


async def test_a_direct_read_of_a_table_a_join_made_hot_keeps_its_route(counted, monkeypatch):
    """REQ-236: held for the engine's joins, the table is read from its source by a statement that
    goes straight there: no rows put in, no write mark looked up, and one route kept throughout."""
    state, calls = counted
    _candidate(state, every_read=False)
    assert "a0@x" in (await _plan()).sql
    calls.update(route=0, lower=0)
    asked = _marks_asked(state, monkeypatch)
    for _ in range(3):
        read = await _plan(_ONE_TABLE)
        assert (read.route, read.source_id) == (Route.DIRECT, "sales-pg")
        assert "a0" not in read.sql and not read.optimizations and not read.held_read
    assert asked == [] and calls == {"route": 1, "lower": 1}
    assert "a0@x" in (await _plan()).sql  # the join still reads the rows held
    assert asked == [{one_parse.CUSTOMERS}]


async def test_a_direct_read_first_seen_before_the_table_was_hot_keeps_its_route(
    counted, monkeypatch
):
    state, calls = counted
    _candidate(state, every_read=False)
    await state.hot_manager.invalidate(one_parse.CUSTOMERS)
    first = await _plan(_ONE_TABLE)
    hold(state.hot_manager, _entry("a"))
    asked = _marks_asked(state, monkeypatch)
    again = await _plan(_ONE_TABLE)
    assert (again.route, again.sql) == (first.route, first.sql) == (Route.DIRECT, first.sql)
    assert asked == [] and calls["route"] == 1


async def test_a_direct_read_of_a_table_declared_hot_is_answered_from_its_rows(counted):
    state, _ = counted
    _declared_hot(state)
    read = await _plan(_ONE_TABLE)
    assert read.route == Route.ENGINE and read.held_read  # no source is left to send it to


async def test_a_read_of_one_source_the_engine_runs_is_answered_from_the_rows_held(counted):
    state, _ = counted
    state.source_pools.has = lambda _sid: False  # no connection of its own on this node
    read = await _plan(_ONE_TABLE)
    assert read.route == Route.ENGINE and read.held_read


async def test_only_the_engines_reads_promote_a_table(counted, promoted):
    state, _ = counted
    _candidate(state, every_read=False)
    await state.hot_manager.invalidate(one_parse.CUSTOMERS)
    for _ in range(3):  # the last two of a route that was kept
        assert (await _plan(_ONE_TABLE)).route == Route.DIRECT
    assert promoted == []
    for _ in range(3):
        assert (await _plan()).route == Route.ENGINE
    assert promoted == [one_parse.CUSTOMERS] * 3


async def test_a_direct_read_promotes_a_table_declared_hot(counted, promoted):
    state, _ = counted
    _declared_hot(state)
    await state.hot_manager.invalidate(one_parse.CUSTOMERS)
    for _ in range(3):
        assert (await _plan(_ONE_TABLE)).route == Route.DIRECT
    assert promoted == [one_parse.CUSTOMERS] * 3


async def _compiled(*, keeps_compiled: bool):  # type: ignore[no-untyped-def]
    """The join as a compiled surface sends it: over HTTP GraphQL (``keeps_compiled``), whose reads
    on the engine the compiled adapter keeps, or over another."""
    return await _pipeline._govern_and_route_compiled(
        entry_statement(_JOIN),
        "analyst",
        cache_hint=NO_CACHE_HINT,
        sdl_joins=True,
        keeps_compiled=keeps_compiled,
    )


async def test_an_engine_read_the_adapter_keeps_is_given_no_rows_held_for_the_engine(
    counted, monkeypatch
):
    """REQ-236, REQ-2404: whichever surface asks first, each is routed as its own reads are: what
    was kept of the one statement for the one answers none of the other's."""
    state, _ = counted
    state.federation_engine.keeps_reads = True
    _candidate(state, every_read=False)
    for _ in range(2):
        kept = await _compiled(keeps_compiled=True)
        assert kept.route == Route.ENGINE and not kept.optimizations and not kept.held_read
        other = await _compiled(keeps_compiled=False)
        assert other.held_read and "a0@x" in other.sql


async def test_an_engine_read_the_adapter_keeps_promotes_only_a_table_declared_hot(
    counted, promoted
):
    state, _ = counted
    state.federation_engine.keeps_reads = True
    _candidate(state, every_read=False)
    await state.hot_manager.invalidate(one_parse.CUSTOMERS)
    await _compiled(keeps_compiled=True)
    assert promoted == []
    await _compiled(keeps_compiled=False)
    assert promoted == [one_parse.CUSTOMERS]
    _declared_hot(state)
    await _compiled(keeps_compiled=True)
    assert promoted == [one_parse.CUSTOMERS] * 2


async def test_on_an_engine_the_adapter_keeps_no_read_of_the_rows_held_answer_it(counted):
    state, _ = counted
    state.federation_engine.keeps_reads = False
    _candidate(state, every_read=False)
    assert (await _compiled(keeps_compiled=True)).held_read


async def test_a_write_is_given_no_hot_rows(counted):
    """Rows put in for the table a write names are not that table: it would be sent to the engine,
    which refuses it."""
    import sqlglot

    state, _ = counted
    _declared_hot(state)

    async def given(sql: str, *, is_mutation: bool):  # type: ignore[no-untyped-def]
        tree = sqlglot.parse_one(sql, read="postgres")
        gov = SimpleNamespace(rls_rules={}, table_map={})
        return await _pipeline._hot_rows(
            state,
            None,
            (one_parse.CUSTOMERS,),
            (),
            sql,
            tree,
            gov,
            state.contexts["analyst"],
            is_mutation=is_mutation,
        )

    read = await given("SELECT * FROM sales.customers", is_mutation=False)
    assert set(read.entries) == {one_parse.CUSTOMERS}
    write = await given("UPDATE sales.customers SET name = 'n' WHERE id = 1", is_mutation=True)
    assert write.entries == {}
