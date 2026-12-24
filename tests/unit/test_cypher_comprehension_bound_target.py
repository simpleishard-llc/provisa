# Copyright (c) 2026 Kenneth Stott
# Canary: 5b1f8e2a-7c3d-4e96-a0b4-2d6f91c8e357
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A pattern comprehension whose target the statement already binds (REQ-347): in
``MATCH (a), (b) RETURN [(a)-->(b) | ...]`` the target is that b, not any node the relationship
reaches. The comprehension had read the target's table under b's own name, shadowing the bound
b, so every b the source reached was listed. Run on DuckDB, over a session graph and over model
tables joined by a foreign key."""

# Requirements: REQ-347, REQ-2167

from __future__ import annotations

import pytest
import sqlglot

from provisa.compiler.name_binding import bind_written_columns
from provisa.compiler.cte_utils import unregistered
from provisa.gql.label_map import RelationshipMapping
from tests.unit.ephemeral_harness import Session

pytestmark = pytest.mark.unit

_GRAPH = (
    "CREATE (a:A {name: 'a'}), (b:B {name: 'b'}), (c:B {name: 'c'}), (d:B {name: 'd'}), "
    "(a)-[:T]->(b), (a)-[:T]->(c)"
)


def test_a_bound_target_is_that_node(monkeypatch):
    s = Session(monkeypatch, {})
    s.run(_GRAPH)
    rows = s.run("MATCH (a:A), (b:B) RETURN b.name AS b, [(a)-[:T]->(b) | b.name] AS r ORDER BY b")
    assert rows == [{"b": "b", "r": ["b"]}, {"b": "c", "r": ["c"]}, {"b": "d", "r": []}]


def test_a_bound_unlabelled_target_is_that_node(monkeypatch):
    s = Session(monkeypatch, {})
    s.run(_GRAPH)
    rows = s.run("MATCH (a:A), (b {name: 'c'}) RETURN [(a)-->(b) | b.name] AS r")
    assert rows == [{"r": ["c"]}]


def test_an_unbound_target_is_every_node_reached(monkeypatch):
    s = Session(monkeypatch, {})
    s.run(_GRAPH)
    rows = s.run("MATCH (a:A) RETURN [(a)-[:T]->(x) | x.name] AS r")
    assert sorted(rows[0]["r"]) == ["b", "c"]


_STAFF = {
    "Person": (
        {"id": "integer", "name": "text", "boss": "integer"},
        "(1, 'Ann', NULL), (2, 'Bo', 1), (3, 'Cy', 1)",
    )
}
_BOSS = RelationshipMapping("REPORTS_TO", "Person", "Person", "boss", "id", "reports_to")


def test_a_bound_target_on_model_tables(monkeypatch):
    s = Session(monkeypatch, _STAFF, relationships=[_BOSS])
    rows = s.run(
        "MATCH (e:Person {name: 'Bo'}), (m:Person) "
        "RETURN m.name AS m, [(e)-[:REPORTS_TO]->(m) | m.name] AS r ORDER BY m"
    )
    assert rows == [
        {"m": "Ann", "r": ["Ann"]},
        {"m": "Bo", "r": []},
        {"m": "Cy", "r": []},
    ]


_MOVES = {
    "Paper": ({"id": "integer", "was": "integer", "now": "integer"}, "(10, 2, 3), (11, 1, 1)"),
    "Venue": ({"id": "integer", "name": "text"}, "(1, 'north'), (2, 'south'), (3, 'east')"),
}
_MOVED = [
    RelationshipMapping("MOVES", "Paper", "Venue", "was", "id", "moved_from"),
    RelationshipMapping("MOVES", "Paper", "Venue", "now", "id", "moved_to"),
]


@pytest.mark.parametrize(
    "comprehension",
    [
        "[(p)-[:MOVES]->(v) | v.name]",
        "[(p)-[:MOVES]->(v:Venue) | v.name]",
        "[(p)-->(v) | v.name]",
        "[(p)-->(v:Venue) | v.name]",
    ],
)
def test_both_relationships_of_one_type_between_two_tables_are_read(monkeypatch, comprehension):
    """Each is an edge, as the MATCH of the same pattern reads them: a paper's venue before and
    after, twice where it is one venue."""
    s = Session(monkeypatch, _MOVES, relationships=_MOVED)
    rows = s.run(f"MATCH (p:Paper) RETURN p.id AS id, {comprehension} AS names ORDER BY id")
    assert [(r["id"], sorted(r["names"])) for r in rows] == [
        (10, ["east", "south"]),
        (11, ["north", "north"]),
    ]
    matched = s.run(f"MATCH {comprehension[1:].split(' | ')[0]} RETURN p.id AS id, v.name AS name")
    assert sorted((r["id"], r["name"]) for r in matched) == [
        (10, "east"),
        (10, "south"),
        (11, "north"),
        (11, "north"),
    ]


def test_a_predicate_holds_over_both_relationships_of_one_type(monkeypatch):
    s = Session(monkeypatch, _MOVES, relationships=_MOVED)
    rows = s.run(
        "MATCH (p:Paper) RETURN p.id AS id, "
        "[(p)-[:MOVES]->(v) WHERE v.name <> 'south' | v.name] AS names ORDER BY id"
    )
    assert [(r["id"], sorted(r["names"])) for r in rows] == [
        (10, ["east"]),
        (11, ["north", "north"]),
    ]


def test_a_hop_to_an_unlabelled_target_reads_the_relationship_of_its_type(monkeypatch):
    """Never another relationship of the same source, whichever was registered first."""
    s = Session(
        monkeypatch,
        _MOVES,
        relationships=[
            RelationshipMapping("WAS_AT", "Paper", "Venue", "was", "id", "was_at"),
            RelationshipMapping("IS_AT", "Paper", "Venue", "now", "id", "is_at"),
        ],
    )
    rows = s.run(
        "MATCH (p:Paper) RETURN p.id AS id, [(p)-[:WAS_AT]->(v) | v.name] AS was, "
        "[(p)-[:IS_AT]->(v) | v.name] AS now ORDER BY id"
    )
    assert rows == [
        {"id": 10, "was": ["south"], "now": ["east"]},
        {"id": 11, "was": ["north"], "now": ["north"]},
    ]


def _bound(sql: str) -> None:
    """``sql``'s columns bound as PostgreSQL binds them: refused where the nearest relation of a
    qualifier's name has no such column (DuckDB looks further out, so it answers either way)."""
    bind_written_columns(sqlglot.parse_one(sql, read="postgres"), unregistered)


_COUNTED = "MATCH (n)-->(b) WITH [p = (n)-->() | p] AS ps, count(b) AS c RETURN ps, c"
_READ_INSIDE = [
    _COUNTED,
    "MATCH (n)-->(b) RETURN [p = (n)-->() | p] AS ps, count(b) AS c",
    "MATCH (n)-->(b) RETURN [p = (n)-->() | p] AS ps",
    "MATCH (n)-->(b) RETURN [(n)-->(x) | [(x)-->() | 1]] AS ps",
    "MATCH (n)-->(b) WHERE EXISTS { MATCH (n)-->(x) } RETURN count(b) AS c",
]


def test_a_comprehension_beside_a_count_reads_the_node_matched(monkeypatch):
    """openCypher Pattern2 [8]."""
    s = Session(monkeypatch, {})
    s.run("CREATE (a:A), (b:B) CREATE (a)-[:T]->(b), (b)-[:T]->(:C)")
    rows = s.run(_COUNTED)
    assert [(len(r["ps"]), r["c"]) for r in rows] == [(1, 1), (1, 1)]


@pytest.mark.parametrize("query", _READ_INSIDE)
def test_a_statement_read_inside_names_its_own_union_in_a_session(monkeypatch, query):
    """The outer node is read of the outer statement's union, by a name the inner statement's
    union does not take."""
    s = Session(monkeypatch, {})
    s.run("CREATE (a:A), (b:B) CREATE (a)-[:T]->(b), (b)-[:T]->(:C)")
    _bound(s.sql(query))


@pytest.mark.parametrize("query", _READ_INSIDE)
def test_a_statement_read_inside_names_its_own_union_over_the_model(monkeypatch, query):
    s = Session(monkeypatch, _STAFF, relationships=[_BOSS])
    _bound(s.sql(query))
    assert s.run(query)
