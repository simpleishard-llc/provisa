# Copyright (c) 2026 Kenneth Stott
# Canary: 5b5a8fb6-c34f-4294-8b5e-7427b9e72e68
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2403, pay for what you use: what depends on the model is answered when the model changes.

A single-source model on an in-process engine, with no view, replica, region or scale-to-zero
engine, runs a repeated request with no call into routing, materialization, view answering,
residency or the engine's wake. Each thing a model can come to use -- a floored table, a view, rows
held hot, an engine of its own process, a source whose rows Provisa fetches -- is asked about by
the next request."""

# Requirements: REQ-2403, REQ-863, REQ-849, REQ-1448, REQ-1661

from __future__ import annotations

import inspect
import time
from collections import Counter
from types import SimpleNamespace

import pytest

from provisa.api.data import materialization
from provisa.cache import hot_tables
from provisa.cache.hot_tables import HotTableEntry, HotTableManager
from provisa.compiler.directives import NO_CACHE_HINT
from provisa.federation import engine_wake, query_residency, registry_view
from provisa.federation.engine import build_duckdb_engine, build_trino_engine
from provisa.federation.replica_address import ReplicaRoutes
from provisa.mv.models import MVDefinition
from provisa.pgwire import _pipeline
from provisa.transpiler import router
from provisa.transpiler.router import Route
from tests.sql_text import entry_statement
from tests.unit.test_buffered_auto_threshold import _Source
from tests.unit.test_load_window_residency_per_version import _source, _table
from tests.unit.test_req_913_compiled_repeat_no_copy import planning  # noqa: F401
from tests.unit.test_req_913_one_parse import CUSTOMERS, ORDERS, _graphql_compiled
from tests.helpers import stand_in_plan
from tests.hot_rows import ProcessMarks, hold

SQL = "SELECT o.id, o.amount FROM sales.orders o ORDER BY o.id LIMIT 50"

#: What a lean request makes no call into, by the module that holds it.
_ASKED = (
    (_pipeline, "_optimize_and_route_cached"),
    (_pipeline, "_optimize_and_route"),
    (_pipeline, "_view_answering"),
    (router, "decide_route"),
    (materialization, "would_materialize_optimize"),
    (query_residency, "ensure_resident"),
    (query_residency, "ensure_rows_resident"),
    (query_residency, "pushdown_row_materialize"),
    (query_residency, "read_home_views"),
    (engine_wake, "ensure_engine_awake"),
    (engine_wake, "dispatch_recovering_lost_coordinator"),
)


class _Engine(_Source):
    """The engine as the pipeline reads it, over a real engine's declarations and backend."""

    def __init__(self, engine) -> None:  # type: ignore[no-untyped-def]
        super().__init__(lambda _sql, _params: [(1,)])
        self.engine = engine

    def connector_pushdown(self, source):  # type: ignore[no-untyped-def]
        return self.engine.connector_pushdown(source)


def _sales(stype: str = "postgresql") -> SimpleNamespace:
    source = _source("sales-pg")
    source.type = SimpleNamespace(value=stype)
    source.max_live_concurrency = None
    return source


@pytest.fixture
async def lean(planning, monkeypatch):  # noqa: F811
    """The lean model, published as a schema build publishes it, with every call into what it
    does not use counted."""
    for name in ("PROVISA_SANDBOX_TIER", "PROVISA_ENGINE_CLUSTER_MODE"):
        monkeypatch.delenv(name, raising=False)
    state = planning
    state.config = SimpleNamespace()
    state.model_db = state.tenant_db = object()
    state.federation_engine = _Engine(build_duckdb_engine())
    state.sources = [_sales()]
    state.registered = [_table(ORDERS, "sales-pg"), _table(CUSTOMERS, "sales-pg")]

    async def _sources(_state, conn=None):
        return state.sources

    async def _tables(_state, conn=None, *, catalog=False):
        return state.registered

    monkeypatch.setattr(registry_view, "registered_sources", _sources)
    monkeypatch.setattr(registry_view, "registered_tables", _tables)
    calls: Counter[str] = Counter()
    for module, name in _ASKED:
        monkeypatch.setattr(module, name, _counted(getattr(module, name), name, calls))
    await registry_view.read_registry(state)
    return state, calls


def _counted(real, name: str, calls: Counter[str]):  # type: ignore[no-untyped-def]
    if inspect.iscoroutinefunction(real):

        async def asked(*args, **kwargs):  # type: ignore[no-untyped-def]
            calls[name] += 1
            return await real(*args, **kwargs)

        return asked

    def asked_now(*args, **kwargs):  # type: ignore[no-untyped-def]
        calls[name] += 1
        return real(*args, **kwargs)

    return asked_now


async def _plan(state, compiled):  # type: ignore[no-untyped-def]
    return await _pipeline._govern_and_route_compiled(
        entry_statement(compiled.sql, compiled.params),
        "analyst",
        state=state,
        cache_hint=NO_CACHE_HINT,
        sdl_joins=True,
        compiled=compiled,
    )


async def _raw(state):  # type: ignore[no-untyped-def]
    return await _pipeline._govern_and_route(SQL, "analyst")


async def _run(state, plan):  # type: ignore[no-untyped-def]
    return await _pipeline._execute_plan(plan, state)


async def _compiled_request(state, compiled):  # type: ignore[no-untyped-def]
    plan = await _plan(state, compiled)
    return plan, await _run(state, plan)


async def test_a_lean_compiled_request_asks_nothing_its_model_does_not_use(lean):
    state, calls = lean
    compiled = _graphql_compiled(state)
    first, _ = await _compiled_request(state, compiled)
    calls.clear()
    again, result = await _compiled_request(state, compiled)
    assert first.route == again.route == Route.DIRECT
    assert (first.sql, first.sources, first.route_reason) == (
        again.sql,
        again.sources,
        again.route_reason,
    )
    assert result.rows == [(1,)]
    assert calls == Counter(), dict(calls)


async def test_a_lean_sql_request_asks_nothing_its_model_does_not_use(lean):
    state, calls = lean
    await _run(state, await _raw(state))
    calls.clear()
    plan = await _raw(state)
    assert (await _run(state, plan)).rows == [(1,)]
    assert plan.route == Route.DIRECT
    assert calls == Counter(), dict(calls)


async def test_a_new_shape_on_a_lean_model_decides_its_route_once(lean):
    """The statement's own gates are judged when it is compiled; the model's are not asked."""
    state, calls = lean
    await _run(state, await _raw(state))
    assert calls["decide_route"] == 1
    assert calls["ensure_engine_awake"] == 0
    assert calls["ensure_resident"] == 0


async def test_an_engine_plan_is_fixed_when_it_is_compiled(lean):
    """No source is held for a direct read, so the engine runs it: the route is kept and the
    tables the engine reads in place wait on nothing."""
    state, calls = lean
    state.source_pools.has = lambda _sid: False
    compiled = _graphql_compiled(state)
    assert (await _plan(state, compiled)).route == Route.ENGINE
    calls.clear()
    plan = await _plan(state, compiled)
    await query_residency.prepare_engine_residency(state, plan)
    assert plan.route == Route.ENGINE
    assert calls == Counter(), dict(calls)


async def _warm(state, calls):  # type: ignore[no-untyped-def]
    compiled = _graphql_compiled(state)
    for _ in range(2):
        await _compiled_request(state, compiled)
    calls.clear()
    return compiled


async def test_a_floored_table_is_asked_about_by_the_next_request(lean):
    state, calls = lean
    compiled = await _warm(state, calls)
    state.replica_routes = ReplicaRoutes(floored={ORDERS: ("sales-pg", "replicate")}, generation=1)
    plan = await _plan(state, compiled)
    assert plan.route == Route.ENGINE
    assert calls["decide_route"] == 1
    assert (await _answers(state)).judged == {ORDERS}


async def _answers(state):  # type: ignore[no-untyped-def]
    from provisa.federation.model_answers import model_answers

    return await model_answers(state)


async def test_a_registered_view_is_asked_about_by_the_next_request(lean):
    state, calls = lean
    compiled = await _warm(state, calls)
    state.mv_registry.register(
        MVDefinition(id="mv-1", source_tables=["orders"], target_catalog="c", target_schema="s")
    )
    await _plan(state, compiled)
    assert calls["_view_answering"] == 1
    state.mv_registry.unregister("mv-1")
    calls.clear()
    await _compiled_request(state, compiled)
    assert calls == Counter(), dict(calls)


async def test_rows_held_hot_are_asked_about_by_the_next_request(lean, monkeypatch):
    state, calls = lean
    monkeypatch.setattr(hot_tables, "_scope_parts", lambda: ("acme", 7))
    state.hot_manager = HotTableManager(
        redis_url=None, auto_threshold=100, max_rows=1000, marks=ProcessMarks()
    )
    compiled = await _warm(state, calls)
    await _plan(state, compiled)
    assert calls == Counter(), dict(calls)  # a hot tier that holds nothing is asked nothing
    hold(
        state.hot_manager,
        HotTableEntry(
            ORDERS, "nothing_read", "sales_pg", "sales", "id", rows=[{"id": 1}], is_api=True
        ),
    )
    await _plan(state, compiled)
    assert calls["would_materialize_optimize"] == 1


async def test_a_schema_generation_is_answered_again(lean):
    state, calls = lean
    compiled = await _warm(state, calls)
    state.schema_version += 1
    await _compiled_request(state, compiled)
    assert calls["decide_route"] + calls["_optimize_and_route_cached"] >= 1
    assert calls["ensure_engine_awake"] >= 1  # no answers in force: the request asks for itself
    await registry_view.read_registry(state)
    await _plan(state, compiled)
    calls.clear()
    await _compiled_request(state, compiled)
    assert calls == Counter(), dict(calls)


async def test_a_registry_write_is_answered_by_the_first_read_after_it(lean):
    """A write outside a schema build moves the registry alone: the next read asks for itself, and
    its residency check answers the model for those after it."""
    from provisa.core import registry_generation

    state, calls = lean
    compiled = await _warm(state, calls)
    registry_generation.advance()
    await _compiled_request(state, compiled)
    assert calls["ensure_resident"] == 1
    await _plan(state, compiled)
    calls.clear()
    await _compiled_request(state, compiled)
    assert calls == Counter(), dict(calls)


async def test_an_engine_of_its_own_process_is_woken(lean):
    state, _calls = lean
    state.federation_engine = _Engine(build_trino_engine())
    assert (await _answers(state)).wakes


async def test_a_deployment_that_provisions_engines_wakes_them(lean, monkeypatch):
    from provisa.federation import k8s_provisioner

    state, _calls = lean
    monkeypatch.setattr(k8s_provisioner, "provisioning_available", lambda: True)
    state.schema_version += 1
    assert (await _answers(state)).wakes


@pytest.mark.parametrize(
    ("stype", "fills"),
    [("postgresql", False), ("sqlite", False), ("openapi", True), ("graphql_remote", True)],
)
async def test_only_a_source_provisa_fetches_itself_fills_a_statement(lean, stype, fills):
    state, _calls = lean
    state.sources = [_sales(stype)]
    assert (await _answers(state)).fills is fills


async def test_a_row_level_table_is_asked_about_by_every_request(lean):
    """REQ-1865: rows fetched by key, on an engine that cannot attach their source."""
    state, calls = lean
    keyed = _table(ORDERS, "sales-pg")
    keyed.row_materialize = True
    state.sources, state.registered = [_sales("neo4j")], [keyed]
    state.schema_version += 1
    answers = await _answers(state)
    assert answers.row_level
    assert answers.asks_residency(stand_in_plan(pk_bounds=[], table_ids=(CUSTOMERS,)))


async def test_the_lean_repeat_is_timed(lean):
    """Micro-benchmark: microseconds a repeated request spends planning and dispatching."""
    state, calls = lean
    compiled = await _warm(state, calls)
    n = 500
    start = time.perf_counter()
    for _ in range(n):
        await _compiled_request(state, compiled)
    print(f"\nlean repeat: {(time.perf_counter() - start) / n * 1e6:.1f} us per request")
    assert calls == Counter(), dict(calls)
