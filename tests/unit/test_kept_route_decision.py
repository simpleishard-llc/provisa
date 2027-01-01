# Copyright (c) 2026 Kenneth Stott
# Canary: 5e2b9c41-7a3d-4f86-b0d2-91c4e6a8f357
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2403, REQ-1877: a kept GraphQL plan keeps its route decision.

The first request of a shape decides its route; a repeat under the same registry (schema
generation, replica generation, bound engine) and settings reads the decision kept with the
governed plan and goes from bound statement to the driver: it neither walks the statement for
tables the API stage might fill (``would_materialize_optimize``) nor asks the routing cache. A
registry or settings change, rows held hot for a table the statement reads, or a materialized view
that now answers it, decides the route again. The hot tier and the views are asked only when their
generation (or a view's load window) has moved since they last answered nothing."""

# Requirements: REQ-2403, REQ-1877

from __future__ import annotations

import dataclasses
import time

import pytest

from provisa.cache import hot_tables
from provisa.cache.hot_tables import HotTableEntry, HotTableManager
from provisa.mv.models import JoinPattern, MVDefinition, MVStatus
from provisa.mv.registry import MVRegistry
from provisa.pgwire import _pipeline
from provisa.transpiler.router import Route
from tests.unit.test_req_913_compiled_repeat_no_copy import _plan, planning  # noqa: F401
from tests.unit.test_req_913_one_parse import ORDERS, _graphql_compiled
from tests.hot_rows import ProcessMarks, hold


@pytest.fixture
def decided(planning, monkeypatch):  # noqa: F811
    """The stand-in state, with every full route decision and every routing-cache read counted."""
    calls = {"decide": 0, "would_materialize": 0, "routing_cache": 0}
    real_decide = _pipeline._optimize_and_route

    async def decide(*args, **kwargs):  # type: ignore[no-untyped-def]
        calls["decide"] += 1
        return await real_decide(*args, **kwargs)

    from provisa.api.data import materialization

    real_would = materialization.would_materialize_optimize

    def would(*args, **kwargs):  # type: ignore[no-untyped-def]
        calls["would_materialize"] += 1
        return real_would(*args, **kwargs)

    real_get = planning.routing_cache.get

    def get(key):  # type: ignore[no-untyped-def]
        calls["routing_cache"] += 1
        return real_get(key)

    monkeypatch.setattr(_pipeline, "_optimize_and_route", decide)
    monkeypatch.setattr(materialization, "would_materialize_optimize", would)
    monkeypatch.setattr(planning.routing_cache, "get", get)
    return planning, calls


def _reset(calls: dict[str, int]) -> None:
    for name in calls:
        calls[name] = 0


async def test_a_repeat_reads_the_kept_decision(decided):
    state, calls = decided
    compiled = _graphql_compiled(state)
    first = await _plan(state, compiled)
    assert calls["decide"] == 1
    _reset(calls)
    again = await _plan(state, compiled)
    third = await _plan(state, compiled)
    assert first.route == again.route == third.route == Route.DIRECT
    assert first.source_id == again.source_id == third.source_id
    assert first.sql == again.sql == third.sql
    assert first.sources == again.sources == third.sources
    assert first.route_reason == again.route_reason
    assert calls == {"decide": 0, "would_materialize": 0, "routing_cache": 0}, calls


async def test_a_replica_generation_change_decides_again(decided):
    state, calls = decided
    compiled = _graphql_compiled(state)
    await _plan(state, compiled)
    _reset(calls)
    # A promotion, demotion or landed replica swaps the routes with the next generation.
    state.replica_routes = dataclasses.replace(
        state.replica_routes, generation=state.replica_routes.generation + 1
    )
    again = await _plan(state, compiled)
    assert again.route == Route.DIRECT
    assert calls["would_materialize"] == 1
    _reset(calls)
    await _plan(state, compiled)
    assert calls == {"decide": 0, "would_materialize": 0, "routing_cache": 0}, calls


async def test_a_schema_change_decides_again(decided):
    state, calls = decided
    compiled = _graphql_compiled(state)
    await _plan(state, compiled)
    _reset(calls)
    state.schema_version += 1
    await _plan(state, compiled)
    assert calls["would_materialize"] == 1


async def test_a_settings_change_decides_again(decided, monkeypatch):
    state, calls = decided
    compiled = _graphql_compiled(state)
    await _plan(state, compiled)
    _reset(calls)
    state.security_high = True  # a governance setting outside the schema generation
    await _plan(state, compiled)
    assert calls["would_materialize"] == 1


# --- the hot tier and the materialized views ------------------------------------------------------


@pytest.fixture
def kept(decided, monkeypatch):
    """``decided`` with a hot tier and one fresh view that answers nothing, every live question
    put to either counted."""
    state, _calls = decided
    monkeypatch.setattr(hot_tables, "_scope_parts", lambda: ("acme", 7))
    state.hot_manager = HotTableManager(
        redis_url=None, auto_threshold=100, max_rows=1000, marks=ProcessMarks()
    )
    state.mv_registry = MVRegistry()
    state.mv_registry.register(_view("v1"))
    asked = {"hot": 0, "views": 0}
    real_entries, real_view = state.hot_manager.entries_for, _pipeline._view_answering

    def entries_for(ids):  # type: ignore[no-untyped-def]
        asked["hot"] += 1
        return real_entries(ids)

    def view_answering(*args, **kwargs):  # type: ignore[no-untyped-def]
        asked["views"] += 1
        return real_view(*args, **kwargs)

    monkeypatch.setattr(state.hot_manager, "entries_for", entries_for)
    monkeypatch.setattr(_pipeline, "_view_answering", view_answering)
    return state, asked


def _view(mv_id: str, **fields) -> MVDefinition:  # type: ignore[no-untyped-def]
    """A fresh join view over two tables no statement here reads."""
    return MVDefinition(
        id=mv_id,
        source_tables=["parts", "bins"],
        target_catalog="store",
        target_schema="mv",
        join_pattern=JoinPattern("parts", "bin_id", "bins", "id"),
        status=MVStatus.FRESH,
        refresh_interval=3600,
        last_refresh_at=time.time(),
        **fields,
    )


def _hot(table_id: int, name: str) -> HotTableEntry:
    return HotTableEntry(table_id, name, "sales_pg", "sales", "id", rows=[{"id": 1}], is_api=True)


async def _settled(state, asked):  # type: ignore[no-untyped-def]
    """The compiled statement, planned until its repeats ask nothing."""
    compiled = _graphql_compiled(state)
    for _ in range(3):
        await _plan(state, compiled)
    _reset(asked)
    return compiled


async def test_a_repeat_asks_neither_the_hot_tier_nor_the_views(kept):
    state, asked = kept
    compiled = await _settled(state, asked)
    for _ in range(5):
        assert (await _plan(state, compiled)).route == Route.DIRECT
    assert asked == {"hot": 0, "views": 0}


async def test_hot_rows_for_a_read_table_decide_again(kept, monkeypatch):
    state, asked = kept
    compiled = await _settled(state, asked)
    from provisa.api.data import materialization

    decided_again = []

    def would(*_args, **_kwargs):  # type: ignore[no-untyped-def]
        decided_again.append(1)
        return False  # the stand-in engine holds nothing: the read stays where it was

    monkeypatch.setattr(materialization, "would_materialize_optimize", would)
    hold(state.hot_manager, _hot(ORDERS, "orders"))
    # Rows held hot may inline into the statement: the full check runs, on every request.
    await _plan(state, compiled)
    await _plan(state, compiled)
    assert len(decided_again) == 2
    await state.hot_manager.invalidate(ORDERS)
    await _plan(state, compiled)  # no longer hot: the decision kept holds again
    assert len(decided_again) == 2


async def test_a_kept_route_promotes_its_table_again_once_the_model_stamp_moved(
    decided, monkeypatch
):
    """REQ-236: the stamp empties the hot tier and leaves the statement's route kept. The table is
    declared ``hot: true``: any read makes it hot, one sent to its source as here too."""
    from provisa.api.data import materialization

    state, calls = decided
    model = {"stamp": 7}
    monkeypatch.setattr(hot_tables, "_scope_parts", lambda: ("acme", model["stamp"]))
    manager = state.hot_manager = HotTableManager(
        redis_url=None, auto_threshold=100, max_rows=1000, marks=ProcessMarks()
    )
    manager.register_candidate(
        hot_tables.HotTableCandidate(
            ORDERS, "orders", "id", "sales_pg", "sales", {}, every_read=True
        )
    )
    started: list = []

    def spawn(coro, *, name):  # type: ignore[no-untyped-def]
        coro.close()
        started.append(name)

    monkeypatch.setattr(materialization, "spawn_background", spawn)
    # The stand-in engine reads its PostgreSQL source in place.
    monkeypatch.setattr("provisa.federation.strategy.engine_attaches", lambda *_a: True)
    compiled = _graphql_compiled(state)
    await _plan(state, compiled)
    assert started == ["hot-table-promote"]
    hold(manager, _hot(ORDERS, "orders"))  # what that promotion does
    model["stamp"] = 8
    assert not manager.is_hot(ORDERS)
    started.clear()
    _reset(calls)
    for _ in range(3):
        await _plan(state, compiled)
    assert calls["decide"] == 0  # the route was kept throughout
    assert started == ["hot-table-promote"] * 3


async def test_hot_rows_for_another_table_are_asked_once_and_keep_the_decision(kept):
    state, asked = kept
    compiled = await _settled(state, asked)
    hold(state.hot_manager, _hot(999, "colours"))
    await _plan(state, compiled)
    await _plan(state, compiled)
    assert asked == {"hot": 1, "views": 1}


def _registers(registry):  # type: ignore[no-untyped-def]
    registry.register(_view("v2"))


def _becomes_fresh(registry):  # type: ignore[no-untyped-def]
    registry.mark_refreshed("v1", 10, built=registry.get("v1").definition)


def _is_set_directly(registry):  # type: ignore[no-untyped-def]
    registry.get("v1").refresh_interval = 60


def _is_defined_anew(registry):  # type: ignore[no-untyped-def]
    registry.get("v1").sql = "SELECT 1 AS n"


@pytest.mark.parametrize(
    "change",
    [_registers, _becomes_fresh, _is_set_directly, _is_defined_anew],
    ids=lambda f: f.__name__,
)
async def test_a_changed_view_is_asked_again(kept, change):
    state, asked = kept
    compiled = await _settled(state, asked)
    change(state.mv_registry)
    await _plan(state, compiled)
    await _plan(state, compiled)
    assert asked["views"] == 1


async def test_a_stale_view_is_offered_to_the_repeat_once_refreshed(kept, monkeypatch):
    state, asked = kept
    compiled = await _settled(state, asked)
    stale = _view("v3")
    stale.status = MVStatus.STALE
    state.mv_registry.register(stale)
    compared = []

    def reinject(_tree, fresh, _ctx, *, held, exclude=None):  # type: ignore[no-untyped-def]
        compared.append([mv.id for mv in fresh])
        return None

    from provisa.mv import view_reinject

    monkeypatch.setattr(view_reinject, "reinject", reinject)
    await _plan(state, compiled)
    state.mv_registry.mark_refreshed("v3", 1, built=state.mv_registry.get("v3").definition)
    await _plan(state, compiled)
    await _plan(state, compiled)
    assert compared == [["v1"], ["v1", "v3"]]


async def test_a_load_window_that_opens_is_asked_again(kept, monkeypatch):
    # REQ-2066: the window opens with time alone; nothing registered or refreshed the view.
    state, asked = kept
    from provisa.mv import load_window

    closed = frozenset({"v1"})
    monkeypatch.setattr(load_window, "closed_to_reader", lambda _state: closed)
    compiled = await _settled(state, asked)
    await _plan(state, compiled)
    assert asked["views"] == 0
    closed = frozenset()
    await _plan(state, compiled)
    await _plan(state, compiled)
    assert asked["views"] == 1


# --- the stamp ------------------------------------------------------------------------------------


async def test_a_repeat_carries_a_stamp_of_its_own(decided):
    """REQ-1176: a provenance stamp is issued per plan. A repeat keeps the route, not the stamp."""
    state, _calls = decided
    compiled = _graphql_compiled(state)
    first = await _plan(state, compiled)
    again = await _plan(state, compiled)
    assert again.stamp != first.stamp
    _pipeline.require_governed_plan(first)
    _pipeline.require_governed_plan(again)


async def test_a_repeat_is_stamped_anew_after_the_ring_passed_the_first(decided):
    """The ring of issued stamps is bounded and a kept statement outlives it: a repeat made after
    the first plan's stamp left the ring still carries a valid one."""
    state, _calls = decided
    compiled = _graphql_compiled(state)
    first = await _plan(state, compiled)
    size = _pipeline._ISSUED_STAMPS.maxlen
    assert size is not None
    for _ in range(size - 1):
        _pipeline._mint_stamp()
    assert _pipeline.stamp_is_valid(first.stamp)
    _pipeline._mint_stamp()
    assert not _pipeline.stamp_is_valid(first.stamp)
    _pipeline.require_governed_plan(await _plan(state, compiled))


# --- what it costs --------------------------------------------------------------------------------


async def _per_call(state, compiled) -> float:  # type: ignore[no-untyped-def]
    """µs per repeated request through ``_govern_and_route_compiled``: the best of five runs."""
    for _ in range(50):
        await _plan(state, compiled)
    best = float("inf")
    for _ in range(5):
        start = time.perf_counter()
        for _ in range(200):
            await _plan(state, compiled)
        best = min(best, (time.perf_counter() - start) / 200 * 1e6)
    return best


async def test_fresh_views_and_a_hot_tier_cost_a_repeat_nothing(planning, monkeypatch):  # noqa: F811
    """Micro-benchmark: a fresh view and a hot tier that answer nothing of the statement were
    ten times the rest of a repeat when each was asked live."""
    state = planning
    compiled = _graphql_compiled(state)
    bare = await _per_call(state, compiled)
    monkeypatch.setattr(hot_tables, "_scope_parts", lambda: ("acme", 7))
    state.hot_manager = HotTableManager(
        redis_url=None, auto_threshold=100, max_rows=1000, marks=ProcessMarks()
    )
    state.mv_registry = MVRegistry()
    for n in range(20):
        state.mv_registry.register(_view(f"v{n}"))
    held = await _per_call(state, compiled)
    print(f"\nkept-plan repeat: {bare:.1f} us bare, {held:.1f} us with 20 fresh views, hot tier")
    assert held < 2 * bare
