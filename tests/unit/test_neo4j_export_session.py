# Copyright (c) 2026 Kenneth Stott
# Canary: 71d3e0a9-52fb-4c68-9e14-a6b8c0f2d735
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-715: the values a graph session holds are exported as the types the session holds them as,
read from the caller's own session as the export's request finds it."""

# Requirements: REQ-715, REQ-2176

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from provisa.api.rest import graph_tools_router
from tests.unit.ephemeral_harness import Session
from tests.unit.test_cypher_page_session import _MODEL, _run, _state

pytestmark = [pytest.mark.asyncio(loop_scope="session")]

_MADE = (
    "CREATE (a:Stop {name: 'North', days: [date('2024-03-01')], wait: duration('PT1H30M'), "
    "at: datetime('2024-03-01T10:00:00+02:00')})-[:LEG {on: date('2024-03-02')}]->(b:Stop {name: 'S'})"
)


async def test_a_sessions_values_are_exported_as_their_types(control_plane, monkeypatch):
    h = Session(monkeypatch, _MODEL)
    dbs = control_plane.org(holds="model"), control_plane.org(holds="state")
    state = _state(dbs, h)
    state.contexts = {"analyst": object()}
    await _run(state, h, _MADE)
    monkeypatch.setattr("provisa.api.app.state", state)
    monkeypatch.setattr(graph_tools_router, "_build_label_map", lambda *_a: h.model)
    monkeypatch.setattr(graph_tools_router, "_resolve_role_id", lambda *_a: "analyst")
    identity = SimpleNamespace(user_id="ada", roles=["analyst"], derived_roles=[])
    request = SimpleNamespace(state=SimpleNamespace(identity=identity, role="analyst"))
    properties = {
        "days": ["2024-03-01"],
        "wait": "01:30:00",
        "at": "2024-03-01T10:00:00+02:00",
    }
    node = {"id": -1, "label": "Stop", "tableLabel": "Stop", "properties": properties}
    ends = {"start": -1, "end": -2, "startLabel": "Stop", "endLabel": "Stop"}
    edge = {"id": -3, "type": "LEG", **ends, "properties": {"on": "2024-03-02"}}
    answer = await graph_tools_router.neo4j_export_script(
        request,  # pyright: ignore[reportArgumentType]
        graph_tools_router.Neo4jGraph.model_validate({"nodes": [node], "edges": [edge]}),
    )
    script = json.loads(bytes(answer.body))["script"]
    assert 'days: [date("2024-03-01")]' in script
    assert 'wait: duration("PT1H30M")' in script
    assert 'at: datetime("2024-03-01T10:00:00+02:00")' in script
    assert 'on: date("2024-03-02")' in script
