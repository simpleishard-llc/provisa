# Copyright (c) 2026 Kenneth Stott
# Canary: 173ea0f8-2236-491a-964c-4acec8d301b1
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The read overlay (REQ-2176): a label with session matches reads the session's part beside the
model's own rows; a relationship the session made joins its ends wherever they are."""

# Requirements: REQ-2176

from __future__ import annotations

import pytest

from provisa.cypher.parser import CypherParseError
from tests.unit.ephemeral_harness import Session

pytestmark = pytest.mark.unit

_PEOPLE = {
    "Person": ({"id": "integer", "name": "text", "age": "integer"}, "(1, 'Ann', 30), (2, 'Bo', 40)")
}


def _values(rows) -> list[tuple]:
    return sorted((tuple(r.values()) for r in rows), key=repr)


def test_an_ephemeral_label_is_read_from_the_session(monkeypatch):
    s = Session(monkeypatch, _PEOPLE)
    s.run("CREATE (:Temp {k: 1}), (:Temp {k: 2.5, w: 'x'})")
    assert _values(s.run("MATCH (n:Temp) RETURN n.k, n.w")) == [(1.0, None), (2.5, "x")]


def test_a_model_label_reads_its_rows_beside_the_sessions(monkeypatch):
    s = Session(monkeypatch, _PEOPLE)
    s.run("CREATE (:Person:Temp {name: 'Cy', mood: 'ok'})")
    assert _values(s.run("MATCH (n:Person) RETURN n.name, n.age, n.mood")) == [
        ("Ann", 30, None),
        ("Bo", 40, None),
        ("Cy", None, "ok"),
    ]
    assert _values(s.run("MATCH (n:Temp) RETURN n.name")) == [("Cy",)]


def test_a_relationship_joins_a_model_node_to_a_session_node(monkeypatch):
    s = Session(monkeypatch, _PEOPLE)
    s.run("MATCH (p:Person) WHERE p.name = 'Ann' CREATE (p)-[:OWNS {since: 1}]->(:Robot {m: 'R2'})")
    rows = s.run("MATCH (p:Person)-[o:OWNS]->(r:Robot) RETURN p.name, o.since, r.m")
    assert _values(rows) == [("Ann", 1, "R2")]


def test_relationships_between_session_nodes(monkeypatch):
    s = Session(monkeypatch, _PEOPLE)
    s.run("CREATE (a:City {n: 'X'}), (b:City {n: 'Y'}), (a)-[:ROAD]->(b), (b)-[:ROAD]->(a)")
    rows = s.run("MATCH (a:City)-[:ROAD]->(b:City) RETURN a.n, b.n")
    assert _values(rows) == [("X", "Y"), ("Y", "X")]


def test_a_model_node_keeps_its_identity_in_an_answer(monkeypatch):
    s = Session(monkeypatch, _PEOPLE)
    before = s.run("MATCH (n:Person) WHERE n.name = 'Ann' RETURN n")
    s.run("CREATE (:Person:Temp {name: 'Cy'})")
    after = s.run("MATCH (n:Person) WHERE n.name = 'Ann' RETURN n")
    assert after[0]["n"]["id"] == before[0]["n"]["id"]


def test_a_label_without_session_matches_compiles_as_it_does_without_the_session(monkeypatch):
    s = Session(monkeypatch, {**_PEOPLE, "Pet": ({"id": "integer", "name": "text"}, "(1, 'Rex')")})
    before = s.sql("MATCH (p:Pet) WHERE p.name = 'Rex' RETURN p.name")
    s.run("CREATE (:Person:Temp {name: 'Cy'})")
    assert s.sql("MATCH (p:Pet) WHERE p.name = 'Rex' RETURN p.name") == before


def test_a_match_of_any_node_returns_each_node_once(monkeypatch):
    # Ann is tagged by no session label; Cy carries Person and Temp; Dee carries two free labels;
    # the last node carries none. Each is one row (REQ-2176).
    s = Session(monkeypatch, _PEOPLE)
    s.run("CREATE (:Person:Temp {name: 'Cy'}), (:Temp:Scratch {name: 'Dee'}), ({name: 'Eve'})")
    rows = s.run("MATCH (n) RETURN n.name")
    assert _values(rows) == [("Ann",), ("Bo",), ("Cy",), ("Dee",), ("Eve",)]


def test_a_node_of_two_model_tables_is_one_node_of_any_match(monkeypatch):
    s = Session(monkeypatch, {**_PEOPLE, "Pet": ({"id": "integer", "name": "text"}, "(1, 'Rex')")})
    s.run("CREATE (:Person:Pet {name: 'Zed'})")
    assert _values(s.run("MATCH (n) WHERE n.name = 'Zed' RETURN n.name")) == [("Zed",)]
    assert _values(s.run("MATCH (n:Pet) RETURN n.name")) == [("Rex",), ("Zed",)]


def test_a_match_of_any_node_keeps_a_model_nodes_identity(monkeypatch):
    s = Session(monkeypatch, _PEOPLE)
    before = s.run("MATCH (n) WHERE n.name = 'Ann' RETURN id(n) AS i")
    s.run("CREATE (:Temp {name: 'Cy'})")
    assert s.run("MATCH (n) WHERE n.name = 'Ann' RETURN id(n) AS i") == before


def test_a_mixed_create_lands_its_governed_row_and_its_session_parts(monkeypatch):
    s = Session(monkeypatch, _PEOPLE)
    s.run("CREATE (c:Person {id: 42, name: 'Cy'}), (n:Note {text: 'x'}), (c)-[:ABOUT]->(n)")
    assert s.duck.execute("SELECT id, name FROM s.person WHERE id = 42").fetchall() == [(42, "Cy")]
    assert _values(s.run("MATCH (n:Note) RETURN n.text")) == [("x",)]
    rows = s.run("MATCH (p:Person)-[:ABOUT]->(n:Note) RETURN p.name, n.text")
    assert _values(rows) == [("Cy", "x")]


def test_set_gives_a_session_node_a_label(monkeypatch):
    s = Session(monkeypatch, _PEOPLE)
    s.run("CREATE (:Temp {k: 1}), (:Temp {k: 2})")
    s.run("MATCH (n:Temp) WHERE n.k = 1 SET n:Hot:Fresh")
    assert _values(s.run("MATCH (n:Hot) RETURN n.k")) == [(1,)]
    assert _values(s.run("MATCH (n:Fresh) RETURN n.k")) == [(1,)]


def test_set_tags_a_model_node_and_remove_untags_it(monkeypatch):
    s = Session(monkeypatch, _PEOPLE)
    s.run("MATCH (p:Person) WHERE p.name = 'Ann' SET p:Vip")
    assert _values(s.run("MATCH (n:Vip) RETURN n.name")) == [("Ann",)]
    assert _values(s.run("MATCH (n:Person) RETURN n.name")) == [("Ann",), ("Bo",)]
    s.run("MATCH (n:Vip) REMOVE n:Vip")
    assert s.run("MATCH (n:Vip) RETURN n.name") == []


def test_a_session_node_whose_last_label_is_removed_is_still_a_node(monkeypatch):
    s = Session(monkeypatch, _PEOPLE)
    s.run("CREATE (:Temp {k: 1})")
    s.run("MATCH (n:Temp) REMOVE n:Temp")
    assert s.run("MATCH (n:Temp) RETURN n.k") == []
    assert _values(s.run("MATCH (n) WHERE n.k = 1 RETURN n.k")) == [(1,)]


def test_a_label_already_carried_is_set_once(monkeypatch):
    s = Session(monkeypatch, _PEOPLE)
    s.run("MATCH (p:Person) WHERE p.name = 'Ann' SET p:Vip")
    s.run("MATCH (p:Person) WHERE p.name = 'Ann' SET p:Vip")
    assert _values(s.run("MATCH (n:Vip) RETURN n.name")) == [("Ann",)]


def test_a_model_nodes_own_label_is_not_removed(monkeypatch):
    s = Session(monkeypatch, _PEOPLE)
    with pytest.raises(CypherParseError, match="its own table"):
        s.run("MATCH (p:Person) REMOVE p:Person")


def test_a_node_tagged_with_another_tables_label_keeps_apart_from_its_rows(monkeypatch):
    # Rex (Pet 1) tagged Person reads beside Person 1 (Ann) as a node of its own.
    s = Session(monkeypatch, {**_PEOPLE, "Pet": ({"id": "integer", "name": "text"}, "(1, 'Rex')")})
    s.run("MATCH (p:Pet) SET p:Person")
    assert _values(s.run("MATCH (n:Person) RETURN n.name")) == [("Ann",), ("Bo",), ("Rex",)]
    s.run("MATCH (n:Person) WHERE n.name = 'Rex' REMOVE n:Person")
    assert _values(s.run("MATCH (n:Person) RETURN n.name")) == [("Ann",), ("Bo",)]


def test_session_relationships_with_an_unlabeled_end_read_with_no_model_relationships(monkeypatch):
    # The model has no relationship types; the session's are read on their own, an unlabeled end
    # by the session's relation of unlabeled nodes (REQ-2176).
    s = Session(monkeypatch, {})
    s.run("CREATE (:X {k: 1})-[:R {w: 1}]->(), ()-[:R {w: 2}]->(:X {k: 2})")
    assert _values(s.run("MATCH ()-[r:R]->() RETURN r.w")) == [(1,), (2,)]
    assert len(s.run("MATCH ()-[r]->() RETURN r")) == 2


def test_several_create_clauses_are_one_create_of_their_patterns_in_order(monkeypatch):
    # The openCypher TCK's setups: CREATE clauses one after another, a later one reaching back
    # to an earlier one's nodes (REQ-2176).
    s = Session(monkeypatch, _PEOPLE)
    s.run("CREATE (a:A {k: 1}) CREATE (b:B {k: 2}) CREATE (a)-[:R {w: 3}]->(b)")
    rows = s.run("MATCH (a:A)-[r:R]->(b:B) RETURN a.k, r.w, b.k")
    assert _values(rows) == [(1, 3, 2)]


def test_several_create_clauses_after_leading_clauses(monkeypatch):
    s = Session(monkeypatch, _PEOPLE)
    s.run("MATCH (p:Person) WHERE p.name = 'Ann' CREATE (t:Tag {n: 1}) CREATE (p)-[:HAS]->(t)")
    rows = s.run("MATCH (p:Person)-[:HAS]->(t:Tag) RETURN p.name, t.n")
    assert _values(rows) == [("Ann", 1)]


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("MATCH (a:X)-[r:R]->() RETURN a.k, r.w", [(1, 1)]),
        ("MATCH ()-[r:R]->(b:X) RETURN b.k, r.w", [(2, 2)]),
        ("MATCH (a:X)<-[r:R]-() RETURN a.k, r.w", [(2, 2)]),
        ("MATCH (a:X)-[r:R]-() RETURN a.k, r.w", [(1, 1), (2, 2)]),
    ],
)
def test_a_session_relationship_is_matched_along_its_direction(monkeypatch, query, expected):
    s = Session(monkeypatch, {})
    s.run("CREATE (:X {k: 1})-[:R {w: 1}]->(), ()-[:R {w: 2}]->(:X {k: 2})")
    assert _values(s.run(query)) == expected


def test_a_read_of_every_relationship_types_its_edges_and_values(monkeypatch):
    # type(r) on a relationship whose ends name no label, and its and its ends' properties as
    # the one type each is registered as, not their text.
    s = Session(monkeypatch, {})
    s.run("CREATE (:X {k: 1})-[:R {w: 1}]->(), ()-[:S {w: 2}]->(:X {k: 2})")
    assert _values(s.run("MATCH ()-[r]->() RETURN type(r), r.w")) == [("R", 1), ("S", 2)]
    assert _values(s.run("MATCH (a)-[r]->() WHERE a.k = 1 RETURN a.k")) == [(1,)]


def test_stored_edges_of_one_type_between_unnamed_ends_each_keep_their_ends(monkeypatch):
    s = Session(monkeypatch, {})
    s.run("CREATE (:X {k: 1})-[:R {w: 1}]->(), ()-[:R {w: 2}]->(:X {k: 2})")
    assert _values(s.run("MATCH (a)-[r:R]->(b) RETURN a.k, r.w, b.k")) == [
        (1, 1, None),
        (None, 2, 2),
    ]
    assert _values(s.run("MATCH (b)<-[r:R]-(a) RETURN a.k, r.w, b.k")) == [
        (1, 1, None),
        (None, 2, 2),
    ]


# --- reads the MERGE of a session depends on (REQ-347, REQ-2176) --------------------------------


def test_an_optional_match_after_a_with_keeps_every_carried_row(monkeypatch):
    # REQ-347: a WHERE after an OPTIONAL MATCH conditions it and never removes a row.
    s = Session(monkeypatch, {})
    s.run("CREATE (:N {x: 1, y: 1})")
    rows = s.run("UNWIND [1, 2] AS x WITH x AS x OPTIONAL MATCH (m:N) WHERE m.x = x RETURN m.y, x")
    assert sorted((r["x"], r["m.y"]) for r in rows) == [(1, 1), (2, None)]


def test_an_optional_relationship_between_bound_nodes_keeps_the_row(monkeypatch):
    # REQ-347: its WHERE conditions the relationship's join, never the row.
    s = Session(monkeypatch, {})
    s.run("CREATE (a:A), (b:B) CREATE (a)-[:TYPE {name: 'r1'}]->(b)")
    q = "MATCH (a:A), (b:B) OPTIONAL MATCH (a)-[r:TYPE]->(b) WHERE r.name = $n RETURN r.name AS n"
    assert s.run(q, n="r2") == [{"n": None}]
    assert s.run(q, n="r1") == [{"n": "r1"}]


def test_an_anonymous_node_matches_every_node(monkeypatch):
    s = Session(monkeypatch, {})
    s.run("CREATE (), ()")
    assert s.run("MATCH () RETURN count(*) AS c") == [{"c": 2}]
    assert s.run("MATCH (), () RETURN count(*) AS c") == [{"c": 4}]


def test_keys_of_a_relationship_read_with_any_ends_are_the_properties_it_holds(monkeypatch):
    # Merge6 [3]'s control query: keys(r) and r[key] of every relationship of a type.
    s = Session(monkeypatch, {})
    s.run("CREATE ()-[:T {name: 'foo', n: 1}]->(), ()-[:T]->()")
    s.run("MATCH ()-[r:T]->() WHERE r.n = 1 SET r.gone = null")
    rows = s.run("MATCH ()-[r:T]->() RETURN [key IN keys(r) | key + '->' + r[key]] AS kv")
    assert sorted(sorted(r["kv"]) for r in rows) == [[], ["n->1", "name->foo"]]


def test_a_string_joined_with_a_property_read_by_key_takes_its_text(monkeypatch):
    # 'k->' + n[k]: the value's own text, never its JSON (a string's quotes).
    s = Session(monkeypatch, {})
    s.run("CREATE (:A {name: 'x', on: true})")
    rows = s.run("MATCH (n:A) RETURN [key IN keys(n) | key + '=' + n[key]] AS kv")
    assert sorted(rows[0]["kv"]) == ["name=x", "on=true"]
    assert s.run("MATCH (n:A) RETURN n['name'] AS v") == [{"v": "x"}]


def test_a_label_in_capitals_reads_its_session_table_as_the_session_holds_it(monkeypatch):
    # A read of labels spelled with capitals names their anchor tables as the session holds them,
    # read as written and folded as PostgreSQL folds it (REQ-039): each is the session's own, no
    # relation that is not registered (V006). MATCH (b:Big), (s:Small) ... CREATE (b)-[:R]->(s)
    # over HTTP on Trino was refused naming cypher__anchor__big and cypher__anchor__small.
    from provisa.compiler import temp_tables
    from provisa.compiler.sql_gen import CompilationContext
    from tests.sql_text import validate_sql
    from provisa.compiler.stage2 import GovernanceContext

    s = Session(monkeypatch, {})
    s.run("CREATE (:Big {k: 1}), (:Big {k: 2}), (:Small {k: 1})")
    sql = s.sql("MATCH (b:Big), (s:Small) WHERE b.k = s.k RETURN b.k AS b, s.k AS s")
    role = {"id": "r", "capabilities": [], "domain_access": ["*"]}
    token = temp_tables.bind(s.session)
    try:
        violations = validate_sql(
            sql, CompilationContext(), GovernanceContext(), role, [], bypass_relationship_guard=True
        )
    finally:
        temp_tables.unbind(token)
    assert [v.message for v in violations] == []
    assert _values(s.run("MATCH (b:Big), (s:Small) WHERE b.k = s.k RETURN b.k, s.k")) == [(1, 1)]
