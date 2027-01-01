# Copyright (c) 2026 Kenneth Stott
# Canary: 5b0d7f3e-6c41-4a92-9e8d-2f17a4c3b860
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A relationship a MATCH after a WITH starts at a node the WITH carries: returned whole, matched
either way, and in a path (REQ-347, #293)."""

from __future__ import annotations

import pytest

from provisa.gql.label_map import RelationshipMapping
from tests.unit.ephemeral_harness import Session

MODEL = {
    "Golden": ({"id": "integer", "name": "text"}, "(1, 'g1'), (2, 'g2')"),
    "Pets": (
        {"id": "integer", "golden_id": "integer", "mate": "integer", "name": "text"},
        "(1, 1, 2, 'p1'), (2, 2, NULL, 'p2')",
    ),
}
RELS = [
    RelationshipMapping("HAS_PET", "Golden", "Pets", "id", "golden_id", "hp"),
    RelationshipMapping("MATE", "Pets", "Pets", "mate", "id", "mt"),
]


@pytest.fixture
def session(monkeypatch):
    return Session(monkeypatch, MODEL, relationships=RELS)


def _ends(rel: dict) -> tuple[str, str]:
    return tuple(rel[e]["properties"]["name"] for e in ("startNode", "endNode"))


@pytest.mark.parametrize("carry", ["WITH b LIMIT 5", "WITH * LIMIT 5", "WITH b, 1 AS one"])
@pytest.mark.parametrize(
    ("start", "hop", "ends"),
    [
        ("Golden", "(b)-[r:HAS_PET]->(m:Pets)", [("g1", "p1"), ("g2", "p2")]),
        ("Golden", "(b)-[r:HAS_PET]-(m:Pets)", [("g1", "p1"), ("g2", "p2")]),
        ("Golden", "(m:Pets)<-[r:HAS_PET]-(b)", [("g1", "p1"), ("g2", "p2")]),
        ("Pets", "(b)<-[r:HAS_PET]-(m:Golden)", [("g1", "p1"), ("g2", "p2")]),
        ("Pets", "(m:Golden)-[r:HAS_PET]->(b)", [("g1", "p1"), ("g2", "p2")]),
        ("Pets", "(b)-[r:MATE]->(m:Pets)", [("p1", "p2")]),
        ("Pets", "(b)<-[r:MATE]-(m:Pets)", [("p1", "p2")]),
        ("Pets", "(b)-[r:MATE]-(m:Pets)", [("p1", "p2"), ("p1", "p2")]),
    ],
)
def test_it_is_returned_whole(session, carry, start, hop, ends):
    rows = session.run(f"MATCH (b:{start}) {carry} MATCH {hop} RETURN b, r, m")
    assert sorted(_ends(row["r"]) for row in rows) == ends
    for row in rows:
        assert {row["b"]["properties"]["name"], row["m"]["properties"]["name"]} == set(
            _ends(row["r"])
        )


def test_an_optional_one_is_null_where_it_matched_nothing(session):
    rows = session.run(
        "MATCH (b:Pets) WITH b LIMIT 5 OPTIONAL MATCH (b)-[r:MATE]->(m:Pets) RETURN b, r, m"
    )
    assert sorted((r["b"]["properties"]["name"], r["r"] and _ends(r["r"])) for r in rows) == [
        ("p1", ("p1", "p2")),
        ("p2", None),
    ]


def test_its_path_is_returned_whole(session):
    rows = session.run(
        "MATCH (b:Golden) WITH b LIMIT 5 MATCH p = (b)-[:HAS_PET]->(m:Pets) RETURN p"
    )
    assert sorted(tuple(n["properties"]["name"] for n in r["p"]["nodes"]) for r in rows) == [
        ("g1", "p1"),
        ("g2", "p2"),
    ]


def test_each_node_carried_beside_another_is_whole_when_it_is_matched_either_way(session):
    rows = session.run(
        "MATCH (a:Golden)-[h:HAS_PET]->(b:Pets) WITH * LIMIT 5 "
        "MATCH (b)-[r:MATE]-(m:Pets) RETURN a, h, b, r, m"
    )
    assert sorted(
        (*(r[v]["properties"]["name"] for v in "abm"), _ends(r["h"]), _ends(r["r"])) for r in rows
    ) == [
        ("g1", "p1", "p2", ("g1", "p1"), ("p1", "p2")),
        ("g2", "p2", "p1", ("g2", "p2"), ("p1", "p2")),
    ]
