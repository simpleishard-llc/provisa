# Copyright (c) 2026 Kenneth Stott
# Canary: b1404964-c568-44d7-b09c-76a1f5e64231
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Hops and walks over the model answer what Neo4j answers for the same graph (REQ-345, REQ-348):
every path of an undirected walk, a walk between two nodes the statement holds, a relationship its
start's label has none of, and a node's ``_id`` wherever the node is read."""

# Requirements: REQ-345, REQ-348, REQ-603, REQ-2136

from __future__ import annotations

from dataclasses import replace

import pytest

from tests.unit.ephemeral_harness import Session
from tests.unit.test_session_label_hops import _MODEL, _OWNS, _REPORTS_TO, node_of, violations

pytestmark = pytest.mark.unit


@pytest.fixture(params=["", "S"], ids=["bare", "in a domain"])
def s(request, monkeypatch) -> Session:
    """Ann owns Rex and reports to Bo, who owns Mia; Cy owns Rex and reports to Ann: a model whose
    types are named as their labels, and one that names them within a domain, as a served one."""
    return Session(monkeypatch, _MODEL, relationships=[_OWNS, _REPORTS_TO], domain=request.param)


def _without_a_key(s: Session, label: str) -> None:
    """The model's table of ``label``, with no primary key registered."""
    node = node_of(s, label)
    s.model.nodes[node.type_name] = replace(node, pk_columns=[])


def _rows(rows) -> list[str]:
    """Each row's values, the rows in no order."""
    return sorted(repr(tuple(r.values())) for r in rows)


_ANN_MIA, _ANN_REX = ("Ann", "Mia"), ("Ann", "Rex")
_BO_MIA, _CY_REX = ("Bo", "Mia"), ("Cy", "Rex")
#: Ann-Rex, Bo-Mia and Cy-Rex by OWNS; Ann-Bo-Mia and Cy-Ann-Rex by way of a REPORTS_TO.
_REACHED = [_ANN_MIA, _ANN_REX, _BO_MIA, _CY_REX, _CY_REX]
#: And, taken either way, Ann-Cy-Rex and Bo-Ann-Rex.
_EITHER_WAY = [*_REACHED, _ANN_REX, ("Bo", "Rex")]

_WALKS = {
    "MATCH (z:Person)-[*1..2]-(g:Pet) RETURN z.name, g.name": _EITHER_WAY,
    "MATCH (g:Pet)-[*1..2]-(z:Person) RETURN z.name, g.name": _EITHER_WAY,
    "MATCH (z:Person)-[*2..2]-(g:Pet) RETURN z.name, g.name": [
        _ANN_MIA,
        _ANN_REX,
        ("Bo", "Rex"),
        _CY_REX,
    ],
    # Cy-Ann-Bo-Mia and Bo-Ann-Cy-Rex.
    "MATCH (z:Person)-[*3..3]-(g:Pet) RETURN z.name, g.name": [("Bo", "Rex"), ("Cy", "Mia")],
    "MATCH (z:Person)-[:OWNS*1..3]-(g:Pet) RETURN z.name, g.name": [_ANN_REX, _BO_MIA, _CY_REX],
    "MATCH p = (z:Person {id: 1})-[*1..2]-(g:Pet) RETURN g.name, length(p)": [
        ("Mia", 2),
        ("Rex", 1),
        ("Rex", 2),
    ],
    # Both ends held.
    "MATCH (z:Person), (g:Pet) MATCH (z)-[*1..2]->(g) RETURN z.name, g.name": _REACHED,
    "MATCH (z:Person), (g:Pet) MATCH (z)-[*1..2]-(g) RETURN z.name, g.name": _EITHER_WAY,
    "MATCH (z:Person), (g:Pet) MATCH (g)<-[*1..2]-(z) RETURN z.name, g.name": _REACHED,
    "MATCH (z:Person), (g:Pet) MATCH (g)-[*1..2]->(z) RETURN z.name, g.name": [],
    "MATCH (z:Person), (g:Pet) MATCH (z)-[:OWNS*1..2]->(g) RETURN z.name, g.name": [
        _ANN_REX,
        _BO_MIA,
        _CY_REX,
    ],
    "MATCH (z:Person), (g:Pet) MATCH (z)-[:REPORTS_TO*1..2]->(g) RETURN z.name, g.name": [],
    "MATCH (z:Person), (g:Person) MATCH (z)-[:REPORTS_TO*1..2]->(g) RETURN z.name, g.name": [
        ("Ann", "Bo"),
        ("Cy", "Ann"),
        ("Cy", "Bo"),
    ],
    "MATCH (z:Person), (g:Pet) OPTIONAL MATCH p = (z)-[*1..2]->(g) "
    "RETURN z.name, g.name, length(p)": [
        ("Ann", "Mia", 2),
        ("Ann", "Rex", 1),
        ("Bo", "Mia", 1),
        ("Bo", "Rex", None),
        ("Cy", "Mia", None),
        ("Cy", "Rex", 1),
        ("Cy", "Rex", 2),
    ],
    "MATCH (z:Person)-[:OWNS]->(g:Pet) MATCH (z)-[*1..2]->(g) RETURN z.name, g.name": [
        _ANN_REX,
        _BO_MIA,
        _CY_REX,
        _CY_REX,
    ],
    # A walk to its own start.
    "MATCH (z:Person)-[*0..3]->(z) RETURN z.name": [("Ann",), ("Bo",), ("Cy",)],
    "MATCH (z:Person)-[*1..3]->(z) RETURN z.name": [],
    # A start a WITH carries is where the walk starts.
    "MATCH (z:Person {id: 1}) WITH z MATCH (z)-[*1..2]->(g) RETURN z.name, g.name": [
        ("Ann", "Bo"),
        _ANN_MIA,
        _ANN_REX,
    ],
}

#: Every walk of one or two hops: Ann-Rex, Ann-Bo-Mia, Bo-Mia, Cy-Rex, Cy-Ann, Cy-Ann-Rex, Cy-Ann-Bo.
_FREE = [("Ann", "Bo"), _ANN_MIA, _ANN_REX, _BO_MIA, ("Cy", "Ann"), ("Cy", "Bo"), _CY_REX, _CY_REX]

#: Walks over several relationship types, or to an end no label names.
_ACROSS = {
    "MATCH (z:Person)-[*1..2]->(g:Pet) RETURN z.name, g.name": _REACHED,
    "MATCH (z:Person)-[:OWNS|REPORTS_TO*1..2]->(g:Pet) RETURN z.name, g.name": _REACHED,
    "MATCH (z:Person)-[*1..2]->(g) RETURN z.name, g.name": _FREE,
    "MATCH (g)<-[*1..2]-(z:Person) RETURN z.name, g.name": _FREE,
    "MATCH (z:Person)-[:REPORTS_TO*1..2]->(g) RETURN z.name, g.name": [
        ("Ann", "Bo"),
        ("Cy", "Ann"),
        ("Cy", "Bo"),
    ],
    "MATCH (z:Person)-[*0..1]->(g) RETURN z.name, g.name": [
        ("Ann", "Ann"),
        ("Ann", "Bo"),
        _ANN_REX,
        ("Bo", "Bo"),
        _BO_MIA,
        ("Cy", "Ann"),
        ("Cy", "Cy"),
        _CY_REX,
    ],
    "MATCH p = (z:Person {id: 1})-[*1..2]->(g) "
    "RETURN length(p), [n IN nodes(p) | n.name], [r IN relationships(p) | type(r)]": [
        (1, ["Ann", "Bo"], ["REPORTS_TO"]),
        (1, ["Ann", "Rex"], ["OWNS"]),
        (2, ["Ann", "Bo", "Mia"], ["REPORTS_TO", "OWNS"]),
    ],
    "MATCH p = (g:Pet)<-[*1..2]-(z) RETURN [n IN nodes(p) | n.name]": [
        (["Mia", "Bo"],),
        (["Mia", "Bo", "Ann"],),
        (["Rex", "Ann"],),
        (["Rex", "Ann", "Cy"],),
        (["Rex", "Cy"],),
    ],
    "MATCH (z:Person)-[*1..2]->(g) WHERE g.name = 'Rex' RETURN z.name": [
        ("Ann",),
        ("Cy",),
        ("Cy",),
    ],
    "MATCH (z:Person)-[*1..2]->() RETURN z.name, count(*)": [("Ann", 3), ("Bo", 1), ("Cy", 4)],
    "MATCH (z:Person)-[*1..2]->(g) WITH g AS h RETURN DISTINCT labels(h), h._id": [
        (["Person"], 1),
        (["Person"], 2),
        (["Pet"], 1),
        (["Pet"], 2),
    ],
    "MATCH (z:Person) OPTIONAL MATCH (z)-[*2..2]->(g) RETURN z.name, g.name": [
        _ANN_MIA,
        ("Bo", None),
        ("Cy", "Bo"),
        _CY_REX,
    ],
    # The name a walk's end had is another node's after a WITH that leaves it out.
    "MATCH (z:Person {id: 3})-[*1..2]->(g) WITH count(g) AS n MATCH (g) RETURN n, g.name": [
        (4, name) for name in ("Ann", "Bo", "Cy", "Mia", "Rex")
    ],
    "MATCH (z:Person {id: 1})-[*1..2]->(g) WITH DISTINCT z MATCH (z)-[x]->(g) RETURN g.name": [
        ("Bo",),
        ("Rex",),
    ],
    "MATCH p = (z:Person)-[*1..2]->(g) WITH p RETURN length(p)": [(1,)] * 5 + [(2,)] * 3,
    # Two walks to one node are one node to a DISTINCT and to a group.
    "MATCH (z:Person)-[*1..2]->(g) WITH g, count(*) AS n WHERE n > 1 MATCH (g)-[x]->(k) RETURN g.name, n, k.name": [
        ("Bo", 2, "Mia")
    ],
    "MATCH (z:Person)-[*1..2]->(g) WITH DISTINCT g WHERE g.name <> 'Rex' MATCH (g)-[x]->(k) RETURN g.name, k.name": [
        ("Ann", "Bo"),
        _ANN_REX,
        _BO_MIA,
    ],
    "MATCH (z:Person)-[*1..2]->(g) WITH DISTINCT g RETURN g.name": [
        ("Ann",),
        ("Bo",),
        ("Mia",),
        ("Rex",),
    ],
    "MATCH (z:Person)-[*1..2]->(g) WITH g, count(*) AS n RETURN g.name, n": [
        ("Ann", 1),
        ("Bo", 2),
        ("Mia", 2),
        ("Rex", 3),
    ],
    "MATCH (z:Person)-[*1..2]->(g) WITH g, count(*) AS n MATCH (g)-[x]->(k) RETURN g.name, n, k.name": [
        ("Ann", 1, "Bo"),
        ("Ann", 1, "Rex"),
        ("Bo", 2, "Mia"),
    ],
    "MATCH (z:Person)-[*4..5]->(g) RETURN z.name, g.name": [],
    # No bound written, over types none of which leads back to itself.
    "MATCH (z:Person)-[:OWNS*]->(g) RETURN z.name, g.name": [_ANN_REX, _BO_MIA, _CY_REX],
    # No way through the model of so many hops.
    "MATCH (z:Person)-[:OWNS*2..3]->(g) RETURN z.name, g.name": [],
    "MATCH (z:Person)-[:OWNS*2..]->() RETURN z.name": [],
    "MATCH (z:Person) OPTIONAL MATCH p = (z)-[:OWNS*2..2]->(g) RETURN z.name, g.name, length(p)": [
        (name, None, None) for name in ("Ann", "Bo", "Cy")
    ],
    "MATCH (z:Person) OPTIONAL MATCH p = (z)-[:OWNS*2..2]->(g:Pet) RETURN z.name, length(p)": [
        (name, None) for name in ("Ann", "Bo", "Cy")
    ],
    "MATCH (z:Person) OPTIONAL MATCH p = (z)-[:OWNS*3..3]-(g:Person) RETURN z.name, length(p)": [
        (name, None) for name in ("Ann", "Bo", "Cy")
    ],
    "MATCH (z:Person)-[*4..5]->(g:Pet) RETURN z.name, g.name": [],
    "MATCH (z:Person) WHERE EXISTS { (z)-[*2..2]->(:Pet) } RETURN z.name": [("Ann",), ("Cy",)],
    "MATCH (z:Person) RETURN z.name, COUNT { (z)-[*1..2]->() }": [("Ann", 3), ("Bo", 1), ("Cy", 4)],
    "MATCH (z:Person) RETURN z.name, size([(z)-[*1..2]->(g:Pet) | g.name])": [
        ("Ann", 2),
        ("Bo", 1),
        ("Cy", 2),
    ],
    # Two walks from one node.
    "MATCH (z:Person {id: 1})-[*1..2]->(g) MATCH (z)-[*1..1]->(h) RETURN g.name, h.name": [
        (g, h) for g in ("Bo", "Mia", "Rex") for h in ("Bo", "Rex")
    ],
    "MATCH p = shortestPath((z:Person)-[*1..3]-(g:Pet)) RETURN count(p) > 0": [(True,)],
}

#: Statements that pair nodes by no relationship themselves: a product, which the guard refuses
#: whatever the walk beside it.
_PAIRED_ALONE = {
    "MATCH (z:Person {id: 3})-[*1..2]->(g) WITH count(g) AS n MATCH (g) RETURN n, g.name",
    "MATCH (z:Person), (g:Pet) MATCH (g)-[*1..2]->(z) RETURN z.name, g.name",
    "MATCH (z:Person), (g:Pet) MATCH (z)-[:REPORTS_TO*1..2]->(g) RETURN z.name, g.name",
}

_NO_SUCH_HOP = {
    "MATCH (z:Pet)-[:REPORTS_TO]->(g:Person) RETURN z.name, g.name": [],
    "MATCH (z:Pet)-[:REPORTS_TO]->(g) RETURN z.name, g.name": [],
    "MATCH (z:Pet)-[:OWNS]->(g) RETURN z.name, g.name": [],
    "MATCH (z:Pet)-[:REPORTS_TO]->(a)-[:OWNS]->(b) RETURN z.name, b.name": [],
    "MATCH (z:Pet) WITH z MATCH (z)-[:OWNS]->(g) RETURN z.name, g.name": [],
    "MATCH (z:Pet) OPTIONAL MATCH (z)-[:REPORTS_TO]->(g:Person) RETURN z.name, g.name": [
        ("Mia", None),
        ("Rex", None),
    ],
    "MATCH (z:Pet) OPTIONAL MATCH (z)-[:REPORTS_TO]->(g) OPTIONAL MATCH (g)-[:OWNS]->(p) "
    "RETURN z.name, p.name": [("Mia", None), ("Rex", None)],
    # A condition that reads the end that is null is no hop from it.
    "MATCH (z:Pet) OPTIONAL MATCH (z)-[:OWNS]->(g) OPTIONAL MATCH (z)<-[:OWNS]-(p) "
    "WHERE g.name IS NULL RETURN z.name, p.name": [("Mia", "Bo"), ("Rex", "Ann"), ("Rex", "Cy")],
    "MATCH (z:Pet) RETURN z.name, [(z)-[:REPORTS_TO]->(g) | g.name]": [("Mia", []), ("Rex", [])],
    "MATCH (z:Pet) WHERE EXISTS { (z)-[:REPORTS_TO]->() } RETURN z.name": [],
    "MATCH (z:Pet) RETURN z.name, COUNT { (z)-[:OWNS]->() }": [("Mia", 0), ("Rex", 0)],
}

_KEYS = {
    "MATCH (z:Person)-[:OWNS]->(g) WITH g RETURN g._id": [(1,), (1,), (2,)],
    "MATCH (z:Person)-[:OWNS]->(g) WITH g AS h RETURN h._id": [(1,), (1,), (2,)],
    "MATCH (z:Person)-[:OWNS]->(g) WITH z AS h RETURN h._id": [(1,), (2,), (3,)],
    "MATCH (z:Person)-[:OWNS]->(g) WITH g AS h WHERE h._id = 1 RETURN h._id": [(1,), (1,)],
    "MATCH (z:Person)-[:OWNS]->(g) WITH g AS h, count(*) AS n RETURN h._id, n": [(1, 2), (2, 1)],
    "MATCH (z:Person)-[x]->(g) RETURN z._id, g._id": [(1, 1), (1, 2), (2, 2), (3, 1), (3, 1)],
    "MATCH (z:Person)-[x]->(g) WITH g AS h RETURN h._id": [(1,), (1,), (1,), (2,), (2,)],
    "MATCH (z:Person)-[x]->(g) WHERE g._id = 1 RETURN g.name": [("Ann",), ("Rex",), ("Rex",)],
    "MATCH (n) RETURN n._id": [(1,), (1,), (2,), (2,), (3,)],
    "MATCH (n:Person|Pet) RETURN n._id": [(1,), (1,), (2,), (2,), (3,)],
    "MATCH (n) WHERE n._id = 1 RETURN n.name": [("Ann",), ("Rex",)],
    "MATCH (n) WHERE n._id IN [1, 3] RETURN n.name": [("Ann",), ("Cy",), ("Rex",)],
    "MATCH (n) WHERE n._id < 2 RETURN n.name": [("Ann",), ("Rex",)],
    "MATCH (n) WHERE n._id <> 1 RETURN n.name": [("Bo",), ("Cy",), ("Mia",)],
}


_EVERY_HOP = [("Ann", "Bo"), _ANN_REX, _BO_MIA, ("Cy", "Ann"), _CY_REX]

#: A hop from a node of no one type that a WITH carries: that node's hops, once each.
_CARRIED = {
    # The name a walk's end had is a hop's end after a WITH that leaves it out.
    "MATCH (z:Person)-[*1..2]->(g) WITH count(g) AS c MATCH (a:Person)-[x]->(g) WITH g, count(*) AS n RETURN g.name, n": [
        ("Ann", 1),
        ("Bo", 1),
        ("Mia", 1),
        ("Rex", 2),
    ],
    "MATCH (g) WITH g MATCH (g)-[:OWNS]->(k) RETURN g.name, k.name": [_ANN_REX, _BO_MIA, _CY_REX],
    "MATCH (g) WITH g AS h MATCH (h)-[:OWNS]->(k) RETURN h.name, k.name": [
        _ANN_REX,
        _BO_MIA,
        _CY_REX,
    ],
    "MATCH (g) WITH DISTINCT g MATCH (g)<-[:OWNS]-(k) RETURN k.name, g.name": [
        _ANN_REX,
        _BO_MIA,
        _CY_REX,
    ],
    "MATCH (g) WITH g MATCH (g)-[:REPORTS_TO]->(k) RETURN g.name, k.name": [
        ("Ann", "Bo"),
        ("Cy", "Ann"),
    ],
    "MATCH (g) WITH g MATCH (g:Person)-[x]->(k) RETURN g.name, k.name": _EVERY_HOP,
    "MATCH (g) WITH g MATCH (g)-[x]->(k) RETURN g.name, k.name": _EVERY_HOP,
    "MATCH (g) WITH g, count(*) AS n MATCH (g)-[x]->(k) RETURN g.name, k.name": _EVERY_HOP,
    "MATCH (z:Person)-[*1..2]->(g) WITH DISTINCT g MATCH (g)-[:OWNS]->(k) RETURN g.name, k.name": [
        _ANN_REX,
        _BO_MIA,
    ],
}


@pytest.mark.parametrize("query", [*_WALKS, *_ACROSS, *_NO_SUCH_HOP, *_KEYS, *_CARRIED])
def test_the_rows_are_neo4js(s, query):
    expected = {**_WALKS, **_ACROSS, **_NO_SUCH_HOP, **_KEYS, **_CARRIED}[query]
    assert _rows(s.run(query)) == sorted(map(repr, expected))


@pytest.mark.parametrize("query", [*_WALKS, *_ACROSS, *_CARRIED])
def test_a_walk_beside_session_labels_answers_the_same(s, query):
    s.run("MATCH (p:Person {id: 1}) SET p:Star")
    s.run("MATCH (p:Pet {id: 1}) SET p:Star")
    expected = {**_WALKS, **_ACROSS, **_CARRIED}[query]
    if "labels(" in query:
        expected = [([*k, "Star"] if n == 1 else k, n) for k, n in expected]
    assert _rows(s.run(query)) == sorted(map(repr, expected))


@pytest.mark.parametrize(
    "query", [q for q in [*_WALKS, *_ACROSS, *_NO_SUCH_HOP, *_KEYS] if q not in _PAIRED_ALONE]
)
def test_a_pattern_of_approved_relationships_passes_governance(s, query):
    """Each hop is an approved relationship's own join, over one type or several (REQ-603)."""
    assert violations(s, query) == []


def test_a_walk_over_a_relationship_that_is_not_approved_is_refused(s, monkeypatch):
    """The guard is what it was: written out, a walk is refused at the hop no approved relationship
    makes."""
    from tests.unit import test_session_label_hops as hops

    walk = "MATCH (z:Person)-[*1..2]->(g) RETURN z.name, g.name"
    join = hops._join
    monkeypatch.setattr(
        hops, "_join", lambda column, target: join("id" if column == "bossId" else column, target)
    )
    assert "V002" in {v.code for v in violations(s, walk)}


def test_a_walk_of_many_hops_recurses(s):
    """A walk is written out for so many ways through the model at most; past it, one recursion."""
    read = "MATCH (z:Person)-[*1..{}]->(g:Pet) RETURN z.name, g.name"
    assert "RECURSIVE" not in s.sql(read.format(8))
    assert "RECURSIVE" in s.sql(read.format(500))
    assert _rows(s.run(read.format(500))) == _rows(s.run(read.format(8)))


def test_the_id_of_nodes_with_keys_of_several_types_compares_as_text(s):
    """A node the session made has its own handle for ``_id``, beside the model's numbers."""
    s.run("CREATE (:Man {name: 'Di'})-[:HAS]->(:Hat {name: 'fedora'})")
    for same in ("n._id = 1", "n._id IN [1]", "n._id < 2", "1 >= n._id"):
        assert _rows(s.run(f"MATCH (n) WHERE {same} RETURN n.name")) == ["('Ann',)", "('Rex',)"]
    listed = s.run("MATCH (n) WHERE n._id IN $ids RETURN n.name", ids=[1])
    assert _rows(listed) == ["('Ann',)", "('Rex',)"]
    read = "MATCH (z:Man)-[x]->(g) RETURN z._id IS NULL, g._id IS NULL"
    assert _rows(s.run(read)) == ["(False, False)"]


#: Walks through, or to, a pet whose table registers no primary key.
_KEYLESS = {
    "MATCH (z:Person)-[*2..2]-(y:Person) RETURN z.name, y.name": [
        ("Ann", "Cy"),
        ("Bo", "Cy"),
        ("Cy", "Ann"),
        ("Cy", "Bo"),
    ],
    "MATCH (z:Person)-[*1..2]->(g) RETURN z.name, g.name": _FREE,
    "MATCH (z:Person)-[*1..2]->(g) RETURN z.name, g._id": [
        (z, {"Ann": 1, "Bo": 2, "Rex": 1, "Mia": 2}[g]) for z, g in _FREE
    ],
    "MATCH (z:Person)-[*1..2]->(g:Pet) RETURN z.name, g.name": _REACHED,
    "MATCH (z:Person)-[*1..2]-(g:Pet) RETURN z.name, g.name": _EITHER_WAY,
    "MATCH (g:Pet)-[*1..2]-(z:Person) RETURN z.name, g.name": _EITHER_WAY,
    "MATCH (g:Pet)<-[*1..2]-(z:Person) WHERE g.name = 'Mia' RETURN z.name, g.name": [
        _ANN_MIA,
        _BO_MIA,
    ],
    "MATCH p = (g:Pet)-[*2..2]-(z:Person {id: 1}) RETURN [n IN nodes(p) | n.name], labels(g)": [
        (["Mia", "Bo", "Ann"], ["Pet"]),
        (["Rex", "Cy", "Ann"], ["Pet"]),
    ],
    "MATCH (z:Person) OPTIONAL MATCH (z)-[*2..2]->(g:Pet) RETURN z.name, g.name": [
        _ANN_MIA,
        ("Bo", None),
        _CY_REX,
    ],
    # What a statement goes on to do with the end.
    "MATCH (z:Person {id: 1})-[*1..2]->(g:Pet) MATCH (g)<-[:OWNS]-(y:Person) "
    "RETURN g.name, y.name": [("Mia", "Bo"), ("Rex", "Ann"), ("Rex", "Cy")],
    "MATCH (z:Person)-[*1..2]->(g:Pet) WITH DISTINCT g WITH g, count(*) AS c RETURN g.name, c": [
        ("Mia", 1),
        ("Rex", 1),
    ],
    "MATCH (z:Person)-[*1..2]->(g:Pet) WITH g, count(*) AS c RETURN g.name, c": [
        ("Mia", 2),
        ("Rex", 3),
    ],
    "MATCH (z:Person {id: 1})-[*1..2]->(g:Pet) RETURN g{.*}": [
        ({"id": 1, "name": "Rex"},),
        ({"id": 2, "name": "Mia"},),
    ],
    # As a node read by its label is.
    "MATCH (z:Person {id: 1})-[*2..2]->(g:Pet) RETURN g": [
        (
            {
                "id": "Pet|2",
                "label": "Pet",
                "tableLabel": "Pet",
                "properties": {"id": 2, "name": "Mia", "_id": 2},
            },
        )
    ],
    "MATCH p = (z:Person {id: 1})-[*2..2]-(y:Person) RETURN [n IN nodes(p) | n.name], y.name": [
        (["Ann", "Rex", "Cy"], "Cy"),
    ],
    "MATCH p = (z:Person {id: 1})-[*1..2]->(g) RETURN [n IN nodes(p) | n.name]": [
        (["Ann", "Bo"],),
        (["Ann", "Bo", "Mia"],),
        (["Ann", "Rex"],),
    ],
}


@pytest.mark.parametrize("query", _KEYLESS)
def test_a_walk_by_a_table_with_no_primary_key_passes_governance(s, query):
    # Its row is not read again by a key nothing registers as the row's: each hop is made from the
    # row the walk reached.
    _without_a_key(s, "Pet")
    assert _rows(s.run(query)) == sorted(map(repr, _KEYLESS[query]))
    assert violations(s, query) == []


@pytest.mark.parametrize(
    "end", ["(g:Pet)", "(g)"], ids=["to a labelled end", "to an end of any label"]
)
def test_the_path_of_an_optional_walk_that_finds_nothing_is_null(s, end):
    walk = f"MATCH (z:Person) OPTIONAL MATCH p = (z)-[:OWNS|REPORTS_TO*2..2]->{end}"
    found = {tuple(r.values()) for r in s.run(f"{walk} RETURN z.name, p IS NULL AS n, length(p)")}
    assert found == {("Ann", False, 2), ("Bo", True, None), ("Cy", False, 2)}
    held = {r["z.name"]: r["p"] for r in s.run(f"{walk} RETURN z.name, p")}
    assert held["Bo"] is None
    assert held["Ann"] is not None and held["Cy"] is not None


def test_a_walk_between_held_nodes_of_a_table_with_no_primary_key_answers(s):
    _without_a_key(s, "Pet")
    held = "MATCH (z:Person), (g:Pet) MATCH (z)-[*1..2]->(g) RETURN z.name, g.name"
    assert _rows(s.run(held)) == sorted(map(repr, _REACHED))
