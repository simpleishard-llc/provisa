# Copyright (c) 2026 Kenneth Stott
# Canary: 6651847a-27eb-4bc6-beac-825eb71ead07
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A node of the model has the labels a graph session gave it wherever a statement tests or names
them (REQ-2176): ``z:Star`` of a node read by its own label, and ``(z:Person:Star)``, the nodes
holding both, as Neo4j reads them."""

# Requirements: REQ-2176

from __future__ import annotations

from dataclasses import replace

import pytest

from provisa.gql.label_map import RelationshipMapping
from tests.unit.ephemeral_harness import Session
from tests.unit.test_session_label_hops import _MODEL, _OWNS, _REPORTS_TO, violations

pytestmark = pytest.mark.unit


@pytest.fixture
def s(monkeypatch) -> Session:
    """Ann owns Rex and reports to Bo, who owns Mia; Cy owns Rex and reports to Ann. The session
    labels Ann and Rex, whose keys are the same, Star."""
    s = Session(monkeypatch, _MODEL, relationships=[_OWNS, _REPORTS_TO])
    s.run("MATCH (p:Person {id: 1}) SET p:Star")
    s.run("MATCH (p:Pet {id: 1}) SET p:Star")
    return s


def _rows(rows) -> list[str]:
    """Each row's values, the rows in no order."""
    return sorted(repr(tuple(r.values())) for r in rows)


_TESTED = {
    "MATCH (z:Person) WHERE z:Star RETURN z.name": [("Ann",)],
    "MATCH (z:Person) WHERE NOT z:Star RETURN z.name": [("Bo",), ("Cy",)],
    "MATCH (z:Person) WHERE z:Star OR z.id = 2 RETURN z.name": [("Ann",), ("Bo",)],
    "MATCH (z:Person) WHERE z:Star:Person RETURN z.name": [("Ann",)],
    "MATCH (z:Person) RETURN z.name, z:Star": [("Ann", True), ("Bo", False), ("Cy", False)],
    "MATCH (z:Person) RETURN z:Star AS s, count(*) AS n": [(False, 2), (True, 1)],
    "MATCH (z:Person) WITH z WHERE z:Star RETURN z.name": [("Ann",)],
    "MATCH (z:Person) WITH z AS h, 1 AS n WHERE h:Star RETURN h.name, labels(h)": [
        ("Ann", ["Person", "Star"])
    ],
    "MATCH (z:Person)-[:OWNS]->(g:Pet) WHERE g:Star RETURN z.name, g.name": [
        ("Ann", "Rex"),
        ("Cy", "Rex"),
    ],
    "MATCH (z:Person)-[:OWNS]->(g:Pet) WITH z, g WHERE g:Star RETURN z.name, g.name": [
        ("Ann", "Rex"),
        ("Cy", "Rex"),
    ],
    "MATCH (z:Person) OPTIONAL MATCH (z)-[:OWNS]->(g:Pet) WHERE g:Star RETURN z.name, g.name": [
        ("Ann", "Rex"),
        ("Bo", None),
        ("Cy", "Rex"),
    ],
    "MATCH (z:Person) WHERE EXISTS { (z)-[:OWNS]->(g:Pet) WHERE g:Star } RETURN z.name": [
        ("Ann",),
        ("Cy",),
    ],
    "MATCH (z:Person) RETURN z.name, [(z)-[:OWNS]->(g:Pet) WHERE g:Star | g.name]": [
        ("Ann", ["Rex"]),
        ("Bo", []),
        ("Cy", ["Rex"]),
    ],
    "MATCH (n:Person|Pet) WHERE n:Star RETURN n.name, labels(n)": [
        ("Ann", ["Person", "Star"]),
        ("Rex", ["Pet", "Star"]),
    ],
    "MATCH (n) WHERE n:Star RETURN n.name, labels(n)": [
        ("Ann", ["Person", "Star"]),
        ("Rex", ["Pet", "Star"]),
    ],
}

_BOTH = {
    "MATCH (z:Person:Star) RETURN z.name, labels(z)": [("Ann", ["Person", "Star"])],
    "MATCH (z:Star:Person) RETURN z.name": [("Ann",)],
    "MATCH (z:Pet:Star) RETURN z.name": [("Rex",)],
    "MATCH (z:Person:Pet) RETURN z.name": [],
    "MATCH (z:Person:Star {name: 'Bo'}) RETURN z.name": [],
    "MATCH (z:Person:Star) WHERE z.name = 'Bo' OR z.name = 'Ann' RETURN z.name": [("Ann",)],
    "MATCH (z:Person:Star)-[:OWNS]->(g) RETURN z.name, g.name": [("Ann", "Rex")],
    "MATCH (:Person:Star)-[:OWNS]->(g) RETURN g.name": [("Rex",)],
    "MATCH (z:Person:Star)-[x]->(g) RETURN z.name, g.name": [("Ann", "Bo"), ("Ann", "Rex")],
    "MATCH (z:Person)-[:OWNS]->(g:Pet:Star) RETURN z.name, g.name": [
        ("Ann", "Rex"),
        ("Cy", "Rex"),
    ],
    "MATCH (z:Person)-[:REPORTS_TO*1..2]->(g:Person:Star) RETURN z.name, g.name": [("Cy", "Ann")],
    "MATCH (z:Person) OPTIONAL MATCH (z)-[:REPORTS_TO]->(g:Person:Star) RETURN z.name, g.name": [
        ("Ann", None),
        ("Bo", None),
        ("Cy", "Ann"),
    ],
    "MATCH (z:Person) RETURN z.name, [(z)-[:REPORTS_TO]->(g:Person:Star) | g.name]": [
        ("Ann", []),
        ("Bo", []),
        ("Cy", ["Ann"]),
    ],
    "MATCH (z:Person) WHERE EXISTS { (z)-[:REPORTS_TO]->(:Person:Star) } RETURN z.name": [("Cy",)],
    "MATCH (z:Person) WHERE (z)-[:REPORTS_TO]->(:Person:Star) RETURN z.name": [("Cy",)],
    # An anonymous node's inline property map introduces no variable either.
    "MATCH (z:Person) WHERE (z)-[:OWNS]->(:Pet {name: 'Mia'}) RETURN z.name": [("Bo",)],
}


@pytest.mark.parametrize("query", [*_TESTED, *_BOTH])
def test_a_model_node_has_its_session_labels(s, query):
    assert _rows(s.run(query)) == sorted(map(repr, {**_TESTED, **_BOTH}[query]))


@pytest.mark.parametrize("query", [*_TESTED, *_BOTH])
def test_a_label_read_passes_governance(s, query):
    assert violations(s, query) == []


@pytest.mark.parametrize("query", _BOTH)
def test_both_labels_beside_a_session_relationship(s, query):
    """A session holding relationships reads its nodes another way: the same nodes hold both."""
    s.run("CREATE (:Man {name: 'Di'})-[:HAS]->(:Hat {name: 'fedora'})")
    assert _rows(s.run(query)) == sorted(map(repr, _BOTH[query]))


def test_a_node_the_session_made_holds_both_its_labels(s):
    s.run("CREATE (:Man:Star {name: 'New'})")
    s.run("CREATE (:Man {name: 'Plain'})")
    assert _rows(s.run("MATCH (z:Man:Star) RETURN z.name")) == ["('New',)"]
    assert _rows(s.run("MATCH (z:Star:Man) RETURN z.name")) == ["('New',)"]


@pytest.fixture
def of_domains(monkeypatch) -> Session:
    """Person is a table of two domains, S (Ann, Bo, Cy) and H (Sue); Pet is of S."""
    staff = ({"id": "integer", "name": "text"}, "(7, 'Sue')")
    s = Session(
        monkeypatch,
        {**_MODEL, "Staff": staff},
        relationships=[RelationshipMapping("OWNS", "S_Person", "S_Pet", "petId", "id", "pet")],
    )
    n = s.model.nodes
    s.model.nodes = {
        "S_Person": replace(n["Person"], label="S:Person", type_name="S_Person", domain_label="S"),
        "S_Pet": replace(n["Pet"], label="S:Pet", type_name="S_Pet", domain_label="S"),
        "H_Person": replace(
            n["Staff"],
            label="H:Person",
            type_name="H_Person",
            domain_label="H",
            table_label="Person",
        ),
    }
    s.model.domains = {"S": ["S_Person", "S_Pet"], "H": ["H_Person"]}
    s.model.nodes_by_table = {"Person": ["S_Person", "H_Person"], "Pet": ["S_Pet"]}
    s.run("MATCH (p:S:Person {id: 1}) SET p:Star")
    s.run("MATCH (p:Pet {id: 1}) SET p:Star")
    return s


@pytest.mark.parametrize(
    ("query", "names"),
    [
        ("MATCH (z:Person:Star) RETURN z.name", ["Ann"]),
        ("MATCH (z:S:Person:Star) RETURN z.name", ["Ann"]),
        ("MATCH (z:Star:S:Person) RETURN z.name", ["Ann"]),
        ("MATCH (z:Star:Person:S) RETURN z.name", ["Ann"]),
        ("MATCH (z:Pet:Star) RETURN z.name", ["Rex"]),
        ("MATCH (z:S:Star) RETURN z.name", ["Ann", "Rex"]),
        ("MATCH (z:H:Star) RETURN z.name", []),
        ("MATCH (z:H:Person:Star) RETURN z.name", []),
        ("MATCH (z:S:H) RETURN z.name", []),
        ("MATCH (z:H:Pet) RETURN z.name", []),
        ("MATCH (z:Person:Pet) RETURN z.name", []),
        ("MATCH (z:S:Person:Pet) RETURN z.name", []),
        ("MATCH (z:Person:S) RETURN z.name", ["Ann", "Bo", "Cy"]),
        ("MATCH (z:S:Person:Star)-[:OWNS]->(g) RETURN g.name", ["Rex"]),
        ("MATCH (z:Person) WHERE z:Star RETURN z.name", ["Ann"]),
        ("MATCH (z:S) WHERE z:Star RETURN z.name", ["Ann", "Rex"]),
        ("MATCH (z:S) WHERE NOT z:Star RETURN z.name", ["Bo", "Cy", "Mia"]),
        ("MATCH (z:S) WITH z WHERE z:Star RETURN z.name", ["Ann", "Rex"]),
    ],
)
def test_labels_of_a_node_of_domains(of_domains, query, names):
    assert sorted(v for r in of_domains.run(query) for v in r.values()) == names


@pytest.mark.parametrize("node", ["Person", "S"])
def test_labels_of_a_domains_node_names_its_tags(of_domains, node):
    read = f"MATCH (z:{node} {{name: 'Ann'}}) RETURN labels(z)"
    assert _rows(of_domains.run(read)) == ["(['S:Person', 'Star'],)"]
