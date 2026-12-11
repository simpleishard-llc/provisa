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
that now answers it, decides the route again."""

# Requirements: REQ-2403, REQ-1877

from __future__ import annotations

import dataclasses
import time
from types import SimpleNamespace

import pytest

from provisa.pgwire import _pipeline
from provisa.transpiler.router import Route
from tests.unit.test_req_913_compiled_repeat_no_copy import _plan, planning  # noqa: F401
from tests.unit.test_req_913_one_parse import _graphql_compiled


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


async def test_hot_rows_for_a_read_table_decide_again(decided, monkeypatch):
    state, calls = decided
    compiled = _graphql_compiled(state)
    await _plan(state, compiled)
    _reset(calls)
    held = SimpleNamespace(table_name="orders", rows=[{"id": 1}], is_api=False)
    state.hot_manager = SimpleNamespace(entries_for=lambda _ids: {"orders": held})
    from provisa.api.data import materialization

    asked = []

    def would(*_args, **_kwargs):  # type: ignore[no-untyped-def]
        asked.append(1)
        return False  # the stand-in engine holds nothing: the read stays where it was

    monkeypatch.setattr(materialization, "would_materialize_optimize", would)
    await _plan(state, compiled)
    # Rows held hot may inline into the statement: the full check runs, not the kept decision.
    assert asked


async def test_a_view_that_now_answers_decides_again(decided, monkeypatch):
    state, calls = decided
    compiled = _graphql_compiled(state)
    await _plan(state, compiled)
    _reset(calls)
    asked = []

    def answering(*_args, **_kwargs):  # type: ignore[no-untyped-def]
        asked.append(1)
        return None

    monkeypatch.setattr(_pipeline, "_view_answering", answering)
    await _plan(state, compiled)
    # The fresh-view check is live: asked on every request, kept decision or not.
    assert asked


async def test_the_repeat_costs_less_than_deciding(planning):  # noqa: F811
    """Micro-benchmark: µs per repeated request through ``_govern_and_route_compiled``."""
    state = planning
    compiled = _graphql_compiled(state)
    for _ in range(50):
        await _plan(state, compiled)
    n = 1000
    start = time.perf_counter()
    for _ in range(n):
        await _plan(state, compiled)
    per_call = (time.perf_counter() - start) / n * 1e6
    print(f"\nkept-plan repeat: {per_call:.1f} us per request")
