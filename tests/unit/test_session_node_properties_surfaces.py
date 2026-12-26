# Copyright (c) 2026 Kenneth Stott
# Canary: 182c493a-38b2-4625-83fe-855e0d15c6b8
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A session node's properties are the same wherever a statement returns it, on each surface that
answers a graph session: Cypher over HTTP, Bolt and SPARQL (REQ-350, REQ-2176). The model beside
the session has a relationship, so a hop of no one type is read from the union of every one."""

# Requirements: REQ-350, REQ-2135, REQ-2176

from __future__ import annotations

import dataclasses

import pytest

from provisa.ephemeral import seam
from tests.unit import test_bolt_graph_session as bolt
from tests.unit import test_cypher_node_properties_everywhere as everywhere
from tests.unit import test_cypher_page_session as page
from tests.unit import test_sparql_session_objects as objects
from tests.unit.ephemeral_harness import Session
from tests.unit.test_sparql_session_reads import select, update

dbs = page.dbs
ended = page.ended

_MADE = [
    "CREATE (:gizmo {name: 'g', x: 1}), (:sprocket {name: 's'}), (:widget {name: 'w'}), "
    "(:cog {name: 'c'})",
    "MATCH (a), (g:gizmo) WHERE a.name IN ['s', 'w', 'c'] CREATE (a)-[:CONNECTED_TO {n: 3}]->(g)",
    "MATCH (g:gizmo) SET g.z = 2",
]
_NODES = {
    "gizmo": {"name": "g", "x": 1, "z": 2},
    "sprocket": {"name": "s"},
    "widget": {"name": "w"},
    "cog": {"name": "c"},
}
_READS = [
    "MATCH (g:gizmo) RETURN g",
    "MATCH (g:gizmo)-[x]-(z) RETURN g, x, z",
    "MATCH (z:cog)-[x]->(g) RETURN g, x, z",
    "MATCH p = (g:gizmo)-[x]-(z) RETURN p",
]


def _whole(rows: list[dict], h: Session) -> None:
    """Every node and relationship the answer holds has the properties it was given; ``rows``
    are given to the client as both surfaces give them (seam.answered)."""
    answer = seam.answered(rows, h.session)
    nodes, rels = everywhere._elements(answer)
    assert nodes, answer
    for n in [*nodes, *(r[end] for r in rels for end in ("startNode", "endNode"))]:
        assert n["properties"] == _NODES[n["label"]], n
    for r in rels:
        assert r["properties"] == {"n": 3}, r


@pytest.fixture
def served(dbs, monkeypatch):
    """The app's state, as test_bolt_graph_session serves it, beside a model with a
    relationship."""
    import provisa.api.app as appmod

    h = Session(monkeypatch, everywhere._MODEL, relationships=[everywhere._HAS])
    state = page._state(dbs, h)
    state.multitenancy = False
    state.user_attributes = {}
    state.settings_overrides, state.config = {}, None  # the org declares no derived role
    h.state.model_db = state.model_db  # where a model node's number is registered
    monkeypatch.setattr(appmod, "state", state)
    return h


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("read", _READS)
async def test_over_http(served, read):
    for statement in _MADE:
        await bolt._http(served, statement)
    _whole(await bolt._http(served, read), served)


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("read", _READS)
async def test_over_bolt(served, read):
    connection = bolt._connection()
    for statement in _MADE:
        await bolt._bolt(connection, served, statement)
    rows = await bolt._bolt(connection, served, read)
    _whole([dict(enumerate(r)) for r in rows], served)


def _sparql(monkeypatch) -> Session:
    s = Session(monkeypatch, everywhere._MODEL, relationships=[everywhere._HAS])
    for label, nm in list(s.model.nodes.items()):
        s.model.nodes[label] = dataclasses.replace(nm, domain_id="hr")
    from provisa.core import settings_registry

    held = settings_registry.value
    monkeypatch.setattr(
        settings_registry,
        "value",
        lambda key: objects.BASE if key == "server.public_url" else held(key),
    )
    return s


@pytest.mark.parametrize(
    "where",
    [
        "?g a ex:gizmo ; ?p ?v",
        "?z ex:connected ?g . ?g a ex:gizmo ; ?p ?v",
        "?z ?x ?g . ?g a ex:gizmo ; ?p ?v",
        "?g a ex:gizmo . ?z a ex:cog ; ex:connected ?g . ?g ?p ?v",
    ],
)
def test_over_sparql(monkeypatch, where):
    s = _sparql(monkeypatch)
    update(
        s,
        """INSERT DATA { _:g a ex:gizmo ; ex:name "g" ; ex:x 1 .
        _:a a ex:cog ; ex:connected _:g . _:b a ex:widget ; ex:connected _:g }""",
    )
    update(s, "INSERT { ?g ex:z 2 } WHERE { ?g a ex:gizmo }")
    rows = select(s, f"SELECT DISTINCT ?p ?v WHERE {{ {where} }}")
    held = {str(r["p"]).removeprefix(objects.EX): r["v"].toPython() for r in rows if "v" in r}
    assert {k: v for k, v in held.items() if k in ("name", "x", "z")} == {
        "name": "g",
        "x": 1,
        "z": 2,
    }
