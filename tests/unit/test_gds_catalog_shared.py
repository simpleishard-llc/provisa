# Copyright (c) 2026 Kenneth Stott
# Canary: c5d90e27-4b1a-4f38-8a6e-92e7d1f0b354
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2448: a projected graph is held with its principal's graph session (REQ-2176), so every
worker finds it, and it ends when that session does: by a clear, by the sweep, or by a change of
the principal's rights.

Two workers are two handles on two engines of one control-plane database
(tests/unit/test_graph_session_cache.py).
"""

# Requirements: REQ-2448, REQ-2176

from __future__ import annotations

import asyncio
import contextvars
from datetime import UTC, datetime, timedelta

import networkx as nx
import pytest
from sqlalchemy import select

from provisa.api import graph_session
from provisa.api.errors import ApiError
from provisa.core.schema_org import graph_projections
from provisa.graph_analytics import catalog
from tests.unit.gds_graphs import compiled_graph, nodes_of, relationships_of, scored
from tests.unit.test_cypher_page_session import _state, ended  # noqa: F401
from tests.unit.test_graph_session_cache import worker, workers  # noqa: F401

pytestmark = [pytest.mark.asyncio(loop_scope="session")]


def _projected(name: str = "g") -> catalog.Projection:
    graph = nx.MultiDiGraph()
    graph.add_node(1, labels=("Pet",), properties={"age": 3})
    graph.add_node(-2, labels=("Note", "Vet"), properties={})
    graph.add_edge(1, -2, type="TREATED_BY")
    graph.add_edge(1, -2, type="TREATED_BY")
    return catalog.Projection(
        name=name,
        graph=compiled_graph(graph),
        projected={"nodeQuery": "q"},
        configuration={"parameters": {}},
        orientations={"TREATED_BY": "NATURAL"},
    )


def _bound(state, user="ada", claims=("analyst",), *, writes=False):
    return graph_session.session_for(state, user, list(claims), writes=writes)


async def _project(state, name="g", **who) -> None:
    async with _bound(state, **who):
        await catalog.add(state, _projected(name))


async def _names(state, **who) -> list[str]:
    async with _bound(state, **who):
        return await catalog.names(state)


async def _held(state) -> set[tuple[str, str]]:
    async with state.tenant_db.acquire() as conn:
        found = await conn.execute_core(
            select(graph_projections.c.user_id, graph_projections.c.name)
        )
        return {tuple(r) for r in found.fetchall()}


async def test_a_projection_made_on_one_worker_is_read_on_another(workers):  # noqa: F811
    one, two = workers
    await _project(one)
    async with _bound(two):
        assert await catalog.names(two) == ["g"]
        held = await catalog.get(two, "g")
    made = _projected()
    assert nodes_of(held.graph) == {
        1: {"labels": ("Pet",), "properties": {"age": 3}},
        -2: {"labels": ("Note", "Vet"), "properties": {}},
    }
    assert relationships_of(held.graph) == [(1, -2, {"type": "TREATED_BY"})] * 2
    assert (held.projected, held.orientations) == (made.projected, made.orientations)


async def test_a_property_set_on_one_worker_is_read_on_another(workers):  # noqa: F811
    one, two = workers
    await _project(one)
    async with _bound(two):
        held = await catalog.get(two, "g")
        assert (
            await catalog.mutate(two, "gds.x.mutate", held, "pr", *scored({1: 0.5, -2: 1.5})) == 2
        )
    async with _bound(one):
        read = await catalog.get(one, "g")
        with pytest.raises(ApiError) as caught:
            await catalog.mutate(one, "gds.x.mutate", held, "pr", *scored({1: 0.1}))
    properties = {node: of["properties"] for node, of in nodes_of(read.graph).items()}
    assert properties == {1: {"age": 3, "pr": 0.5}, -2: {"pr": 1.5}}
    assert read.modified > read.created
    assert caught.value.code == "gds.property_exists"


async def test_a_name_held_on_another_worker_is_refused(workers):  # noqa: F811
    one, two = workers
    await _project(one)
    with pytest.raises(ApiError) as caught:
        await _project(two)
    assert caught.value.code == "gds.graph_exists"


async def test_a_projection_lasts_while_its_session_goes_on(workers):  # noqa: F811
    one, two = workers
    await _project(one)
    for _ in range(2):
        async with _bound(two, writes=True) as held:
            held.wrote = True
    assert await _names(one) == ["g"]


async def test_a_clear_on_one_worker_ends_its_principals_projections_alone(workers):  # noqa: F811
    one, two = workers
    await _project(one)
    await _project(one, user="bob")
    await graph_session.clear(two, "ada")
    assert await _held(one) == {("bob", "g")}
    assert await _names(one) == [] and await _names(two) == []
    await _project(one)  # the name is free in the session that begins
    assert await _names(two) == ["g"]


async def test_a_clear_within_a_statement_ends_them(worker, ended):  # noqa: F811
    await _project(worker)
    async with _bound(worker, writes=True):
        await graph_session.clear(worker, "ada")
        assert await catalog.names(worker) == []
        await catalog.add(worker, _projected())
    assert await _names(worker) == ["g"]


async def test_the_sweep_of_a_lapsed_session_ends_them(worker):  # noqa: F811
    await _project(worker)
    assert await graph_session.sweep(worker, datetime.now(UTC)) == []
    assert await _names(worker) == ["g"]
    lapsed = datetime.now(UTC) + timedelta(days=3650)
    assert await graph_session.sweep(worker, lapsed) == ["ada"]
    assert await _held(worker) == set()


async def test_a_change_of_rights_ends_them(worker):  # noqa: F811
    await _project(worker)
    async with _bound(worker, claims=()):
        assert await catalog.names(worker) == []
        # The statement that begins the new session may take the name at once.
        await catalog.add(worker, _projected())
    assert await _held(worker) == {("ada", "g")}


async def test_a_graph_projected_as_its_session_ended_is_not_held(worker):  # noqa: F811
    async with _bound(worker, writes=True):
        pass  # the session's row
    async with _bound(worker) as held:
        assert not held.locked
        # Another request's clear: no session is bound where it runs.
        await asyncio.create_task(graph_session.clear(worker, "ada"), context=contextvars.Context())
        with pytest.raises(ApiError) as caught:
            await catalog.add(worker, _projected())
    assert caught.value.code == "gds.graph_session_ended"
    assert await _held(worker) == set()
