# Copyright (c) 2026 Kenneth Stott
# Canary: 13de253a-4d76-4b9c-a4fc-87bb06bd9d7a
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A node has the same properties wherever it is returned (REQ-350, REQ-2176): by its label, as
either end of a relationship, in a path, after a WITH. A session beside a model with relationships
reads a hop of no one type from the union of every relationship, whose ends carried no properties
for a labelled node returned bare."""

# Requirements: REQ-350, REQ-2176

from __future__ import annotations

from typing import Any

import pytest

from provisa.gql.label_map import RelationshipMapping
from tests.unit.ephemeral_harness import Session

pytestmark = pytest.mark.unit

_MODEL = {
    "Person": ({"id": "INTEGER", "name": "TEXT"}, "(1, 'Ada'), (2, 'Bo')"),
    "Pet": ({"id": "INTEGER", "person_id": "INTEGER", "breed": "TEXT"}, "(7, 1, 'Pug')"),
}
_HAS = RelationshipMapping(
    rel_type="HAS",
    source_label="Person",
    target_label="Pet",
    join_source_column="id",
    join_target_column="person_id",
    field_name="pets",
)

#: Each node's properties, by its label: what MATCH (n:Label) RETURN n answers.
_NODES = {
    "gizmo": {"name": "g", "x": 1, "z": 2, "id": 40, "label": "own"},
    "sprocket": {"name": "s", "teeth": 9},
    "widget": {"name": "w"},
    "cog": {"name": "c"},
}
_RELS = {"sprocket": {"since": 5}, "widget": {}, "cog": {"late": 9}}


def _session(monkeypatch: Any, *, modelled: bool) -> Session:
    s = Session(monkeypatch, _MODEL, relationships=[_HAS]) if modelled else Session(monkeypatch, {})
    s.run("CREATE (:gizmo {name: 'g', x: 1, id: 40, label: 'own'})")
    s.run("CREATE (:sprocket {name: 's', teeth: 9}), (:widget {name: 'w'}), (:cog {name: 'c'})")
    s.run("MATCH (a:sprocket), (g:gizmo) CREATE (a)-[:CONNECTED_TO {since: 5}]->(g)")
    s.run("MATCH (a:widget), (g:gizmo) CREATE (a)-[:CONNECTED_TO]->(g)")
    s.run("MATCH (a:cog), (g:gizmo) CREATE (a)-[:CONNECTED_TO]->(g)")
    # Properties added after the node, and the relationship, were created.
    s.run("MATCH (g:gizmo) SET g.z = 2")
    s.run("MATCH (:cog)-[r:CONNECTED_TO]->(:gizmo) SET r.late = 9")
    return s


@pytest.fixture(params=[True, False], ids=["beside a model", "alone"])
def session(monkeypatch, request):
    return _session(monkeypatch, modelled=request.param)


def _elements(value: Any) -> tuple[list[dict], list[dict]]:
    """Every node and every relationship an answer holds, at any depth."""
    nodes: list[dict] = []
    rels: list[dict] = []
    if isinstance(value, dict):
        if "startNode" in value:
            rels.append(value)
        elif "label" in value and "properties" in value:
            return [value], []
        value = list(value.values())
    if isinstance(value, list):
        for item in value:
            n, r = _elements(item)
            nodes += n
            rels += r
    return nodes, rels


_EVERY_WAY = [
    "MATCH (g:gizmo) RETURN g",
    "MATCH (g) RETURN g",
    # either end, either direction, labelled and not
    "MATCH (g:gizmo)-[x]-(z) RETURN g, x, z",
    "MATCH (g:gizmo)<-[x]-(z) RETURN g, x, z",
    "MATCH (z)-[x]->(g:gizmo) RETURN g, x, z",
    "MATCH (z)-[x]-(g:gizmo) RETURN g, x, z",
    "MATCH (z)-[x]-(g) RETURN g, x, z",
    "MATCH (z:cog)-[x]->(g) RETURN g, x, z",
    "MATCH (z:cog)-[x]-(g) RETURN z, x, g",
    "MATCH (z:cog)-[x:CONNECTED_TO]->(g:gizmo) RETURN g, x, z",
    "MATCH (g:gizmo)-[x:CONNECTED_TO]-(z) RETURN g, x, z",
    "MATCH (g:gizmo)-[x]-(z) RETURN *",
    # one element of the hop alone
    "MATCH (g:gizmo)-[]-() RETURN g",
    "MATCH (:gizmo)-[x]-() RETURN x",
    "MATCH ()-[x]->() RETURN x",
    "MATCH (:cog)-[x]->() RETURN startNode(x) AS a, endNode(x) AS b",
    # beside a read of one property
    "MATCH (g:gizmo)-[x]-(z) WHERE g.z = 2 RETURN g, x, z",
    "MATCH (z)-[x]->(g) WHERE z.name = 'c' RETURN g, x, z",
    "MATCH (g:gizmo)-[x]-(z) RETURN g, g.name AS name, z, z.name AS other ORDER BY z.name",
    # a path value
    "MATCH p = (g:gizmo)-[x]-(z) RETURN p",
    "MATCH p = (z:cog)-[x]->(g) RETURN p, nodes(p) AS n, z, g",
    "MATCH p = (:gizmo)--() RETURN p, nodes(p) AS n, relationships(p) AS r",
    "MATCH p = (:cog)-->(g)<--(z) RETURN p, g, z",
    # a variable-length path
    "MATCH (z:cog)-[x*1..2]-(g) RETURN g, x, z",
    "MATCH p = (z:cog)-[*1..2]-(g) RETURN p",
    "MATCH p = shortestPath((z:cog)-[*..3]-(g:widget)) RETURN p",
    # two hops, and two patterns
    "MATCH (z:cog)-[x]->(g)<-[y]-(w) RETURN z, x, g, y, w",
    "MATCH (g:gizmo) MATCH (g)-[x]-(z) RETURN g, x, z",
    # OPTIONAL MATCH
    "MATCH (g:gizmo) OPTIONAL MATCH (g)-[x]-(z) RETURN g, x, z",
    "MATCH (z) OPTIONAL MATCH (z)-[x]->(g) RETURN g, x, z",
    # after a WITH
    "MATCH (g:gizmo)-[x]-(z) WITH g, x, z RETURN g, x, z",
    "MATCH (g:gizmo)-[x]-(z) WITH g AS a, x AS b, z AS c RETURN a, b, c",
    "MATCH (g:gizmo) WITH g MATCH (g)-[x]-(z) RETURN g, x, z",
    "MATCH (g:gizmo)-[x]-(z) WITH g, collect(x) AS xs, collect(z) AS zs RETURN g, xs, zs",
    "MATCH (g:gizmo)-[x]-(z) RETURN [g, z] AS both",
    "MATCH (g:gizmo)-[x]-(z) RETURN {a: g, b: z} AS both",
]


@pytest.mark.parametrize("query", _EVERY_WAY)
def test_a_session_nodes_and_relationships_have_their_properties_however_read(session, query):
    nodes, rels = _elements(session.answer(query))
    own = [n for n in nodes if n["label"] in _NODES]
    assert own
    for n in own:
        assert n["properties"] == _NODES[n["label"]], n
    for r in (r for r in rels if r["type"] == "CONNECTED_TO"):
        assert r["properties"] == _RELS[r["startNode"]["label"]], r


@pytest.mark.parametrize(
    ("query", "want"),
    [
        ("MATCH (g:gizmo)--(z:cog) RETURN properties(g) AS v", _NODES["gizmo"]),
        ("MATCH (n) WHERE n.name = 'c' RETURN properties(n) AS v", {"name": "c"}),
        ("MATCH (g)<-[x]-(z:sprocket) RETURN keys(z) AS v", ["name", "teeth"]),
        ("MATCH (n) WITH n AS m WHERE m.name = 'g' RETURN m.z AS v", 2),
        ("MATCH (z:cog)-[x]->() WITH x AS y WHERE y.late = 9 RETURN y.late AS v", 9),
        ("MATCH (g:gizmo)-[x]-(z) WITH g AS h, z WHERE z.name = 'c' RETURN h.z AS v", 2),
        ("MATCH (g:gizmo)-[x]-(z) WHERE z.name = 'c' RETURN z{.name} AS v", {"name": "c"}),
    ],
)
def test_a_hops_end_is_read_by_property_under_any_form(session, query, want):
    assert [r["v"] for r in session.answer(query)] == [want]


def test_a_model_node_has_its_every_column_at_the_end_of_any_hop(monkeypatch):
    s = _session(monkeypatch, modelled=True)
    rows = s.answer("MATCH (a:Person)-[x]->(b) RETURN a, x, b")
    nodes, _ = _elements(rows)
    held = {n["label"]: {k: v for k, v in n["properties"].items() if k != "_id"} for n in nodes}
    assert held == {
        "Person": {"id": 1, "name": "Ada"},
        "Pet": {"id": 7, "person_id": 1, "breed": "Pug"},
    }


def test_an_end_no_part_of_the_answer_holds_reads_only_what_the_statement_does(monkeypatch):
    s = _session(monkeypatch, modelled=True)
    sql = s.sql("MATCH (a:Person)-[x]->(b) RETURN type(x) AS t, count(b) AS n")
    assert '"breed"' not in sql and '"name"' not in sql
    sql = s.sql("MATCH (a:Person)-[x]->(b) RETURN a.name AS name, labels(b) AS b")
    assert '"breed"' not in sql and '"name"' in sql
