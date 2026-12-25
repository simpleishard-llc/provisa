# Copyright (c) 2026 Kenneth Stott
# Canary: 5d0f7c1e-93b4-4a26-8e57-1c6b2f9a0d43
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""In a graph session a UNION keeps each node, relationship and path once, by what it is, as Neo4j
does (REQ-2168): one that a branch reads by its label or type and another reads open, and a node of
several labels that two branches read by different ones. Each branch's reading holds the columns of
the label it named, so two readings of one node were two rows."""

# Requirements: REQ-2168, REQ-2176

from __future__ import annotations

from collections import Counter
from typing import Any

import psycopg
import pytest
import sqlglot
from psycopg.rows import dict_row
from sqlglot import exp

from provisa.cypher.parser import parse_cypher
from provisa.ephemeral import seam
from provisa.gql.assembler import assemble_rows, to_serializable
from provisa.gql.label_map import JunctionMapping, RelationshipMapping
from provisa.gql.translator import cypher_to_sql
from provisa.transpiler.transpile import transpile
from tests.unit.ephemeral_harness import Session

pytestmark = pytest.mark.unit

#: A node of two labels, others of one of them with properties it has not, two relationships of
#: one type between one pair, their properties written out of name order.
_GRAPH = (
    "CREATE (a:A {x: 1})-[:R {w: 2, k: 'p'}]->(c:C {x: 2}), (a)-[:R {w: 3, k: 'q'}]->(c)",
    "CREATE (:A {x: 9.5, other: 'o'})",
    "CREATE (:A:B {x: 7})-[:S {z: 1, b: 2}]->(:C:D {x: 8})",
    "CREATE (:B {x: 1, only: 'b'}), (:B {x: 1, only: 'b'})",
)


def said(value: Any) -> Any:
    """What a returned value is: a relationship by its id, a path by its nodes' ids and its
    relationships', a list by its items, a node by its id, any other as it is."""
    if isinstance(value, list):
        return tuple(map(said, value))
    if not isinstance(value, dict):
        return value
    if "startNode" in value:
        return ("rel", value.get("identity", value.get("id")))
    if "nodes" in value:
        return ("path", said(value["nodes"]), said(value["edges"]))
    return ("node", value["id"]) if "label" in value else tuple(sorted(value.items()))


def _reading(value: Any) -> Any:
    """What a reading of a node (its label and properties) or of a relationship (its type,
    properties and ends) says; a path or a list by its items', any other value as it is."""
    if isinstance(value, list):
        return [_reading(v) for v in value]
    if not isinstance(value, dict):
        return value
    if "startNode" in value:
        ends = _reading([value["startNode"], value["endNode"]])
        return value["type"], value["properties"], ends
    if "nodes" in value:
        return _reading(value["nodes"]), _reading(value["edges"])
    return (value["label"], value["properties"]) if "label" in value else value


def _counted(rows: list[dict]) -> Counter:
    return Counter(tuple(said(v) for v in row.values()) for row in rows)


#: Two readings, each answering some rows of the other.
READINGS = {
    "a hop's ends and relationship": (
        "MATCH (a:A)-[r:R]->(b:C) RETURN a, r, b",
        "MATCH (a)-[r]->(b) RETURN a, r, b",
    ),
    "a path of one hop": (
        "MATCH p = (a:A)-[:R]->(b:C) RETURN p",
        "MATCH p = (a)-[]->(b) RETURN p",
    ),
    "a path and a walk": (
        "MATCH p = (a:A)-[:R]->(b:C) RETURN p",
        "MATCH p = (a)-[*1..2]->(b) RETURN p",
    ),
    "a walk and an open hop": (
        "MATCH p = (a)-[*1..2]->(b) RETURN p",
        "MATCH p = (a)-[]->(b) RETURN p",
    ),
    "a relationship": ("MATCH (:A)-[r:S]->(:C) RETURN r", "MATCH ()-[r]->() RETURN r"),
    "a relationship by its ends' other labels": (
        "MATCH (:A)-[r:S]->(:C) RETURN r",
        "MATCH (:B)-[r:S]->(:D) RETURN r",
    ),
    "a path by its ends' other labels": (
        "MATCH p = (:A)-[:S]->(:C) RETURN p",
        "MATCH p = (:B)-[:S]->(:D) RETURN p",
    ),
    "a node of several labels": ("MATCH (n:A) RETURN n", "MATCH (n:B) RETURN n"),
    "a node by its labels and by none": ("MATCH (n:B) RETURN n", "MATCH (n) RETURN n"),
    "a node and a hop's end": ("MATCH (n:D) RETURN n", "MATCH (:A)-[]->(n) RETURN n"),
    "a path of one node": ("MATCH p = (n:A) RETURN p", "MATCH p = (n:B) RETURN p"),
    "a node beside a value": (
        "MATCH (n:A) RETURN n, n.x AS x",
        "MATCH (n:B) RETURN n, n.x AS x",
    ),
    "a node beside a map": (
        "MATCH (n:A) RETURN n, {x: n.x} AS m",
        "MATCH (n:B) RETURN n, {x: n.x} AS m",
    ),
    "a node a WITH carries": ("MATCH (n:A) WITH n RETURN n", "MATCH (n:B) RETURN n"),
    "a path a WITH carries": (
        "MATCH p = (:A)-[:S]->(:C) WITH p RETURN p",
        "MATCH p = ()-[:S]->() RETURN p",
    ),
    "nodes and relationships": ("MATCH (n:A) RETURN n", "MATCH ()-[n]->() RETURN n"),
    "a list of relationships": (
        "MATCH (:A)-[r:S*1..1]->(:C) RETURN r",
        "MATCH ()-[r*1..2]->() RETURN r",
    ),
    "a path's nodes": (
        "MATCH p = (:A)-[:S]->(:C) RETURN nodes(p) AS n",
        "MATCH p = ()-[*1..2]->() RETURN nodes(p) AS n",
    ),
    "none and a node": (
        "OPTIONAL MATCH (n:A {x: 404}) RETURN n",
        "OPTIONAL MATCH (n:B) RETURN n",
    ),
    "none and a relationship": (
        "OPTIONAL MATCH (:A {x: 404})-[r:S]->(:C) RETURN r",
        "OPTIONAL MATCH ()-[r:S]->(:D) RETURN r",
    ),
}


@pytest.fixture
def session(monkeypatch) -> Session:
    s = Session(monkeypatch, {})
    for statement in _GRAPH:
        s.run(statement)
    return s


@pytest.mark.parametrize("order", [1, -1], ids=["as listed", "reversed"])
@pytest.mark.parametrize("name", READINGS)
def test_union_keeps_each_once_however_a_branch_reads_it(session, name, order):
    first, second = READINGS[name][::order]
    alone = _counted(session.run(first)), _counted(session.run(second))
    # The readings are of rows each answers once, and some row is in both but where none can be.
    both = alone[0] + alone[1]
    assert (alone[0] & alone[1]) or name.startswith(("none", "nodes and"))
    assert _counted(session.run(f"{first} UNION ALL {second}")) == both
    assert _counted(session.run(f"{first} UNION {second}")) == Counter(set(both))


@pytest.mark.parametrize("name", READINGS)
def test_what_is_answered_is_one_branchs_reading(session, name):
    """Each value is the first branch's reading of it that answers it, unchanged."""
    first, second = READINGS[name]
    alone = [_reading(v) for r in session.answer(first) for v in r.values() if v is not None]
    kept = [_reading(v) for r in session.answer(f"{first} UNION {second}") for v in r.values()]
    assert all(value in kept for value in alone)


def test_two_relationships_between_one_pair_are_two(session):
    query = "MATCH (:A)-[r:R]->(:C) RETURN r UNION MATCH ()-[r:R]->() RETURN r"
    rows = session.run(query)
    assert sorted((r["r"]["properties"]["w"], r["r"]["properties"]["k"]) for r in rows) == [
        (2, "p"),
        (3, "q"),
    ]


def test_two_nodes_of_the_same_properties_are_two(session):
    rows = session.run("MATCH (n:B) RETURN n UNION MATCH (n) WHERE n.only = 'b' RETURN n")
    assert sum(r["n"]["properties"].get("only") == "b" for r in rows) == 2


def test_one_node_beside_two_values_is_two_rows(session):
    rows = session.run(
        "MATCH (n:B {x: 7}) RETURN n, 1 AS v UNION MATCH (n:A {x: 7}) RETURN n, 2 AS v"
    )
    assert sorted(r["v"] for r in rows) == [1, 2]


def test_a_branchs_own_rows_are_kept_once_too(session):
    rows = session.run("MATCH (n:C)<-[:R]-() RETURN n UNION MATCH (n:D {x: 404}) RETURN n")
    assert len(rows) == 1


def test_three_branches_and_modifiers_of_their_own(session):
    rows = session.run(
        "MATCH (n:A {x: 7}) RETURN n ORDER BY n.x LIMIT 1 "
        "UNION MATCH (n:B {x: 7}) RETURN n ORDER BY n.x LIMIT 1 "
        "UNION MATCH (n) WHERE n.x = 7 RETURN n"
    )
    assert len(rows) == 1


def test_a_deleted_union_reading_and_label_tests_are_unchanged(session):
    """What a DELETE, a walk and a label test read of the session is as it was."""
    assert session.run("MATCH (n:A)-[r]->(m) WHERE n:B RETURN labels(m) AS l")[0]["l"]
    session.run("MATCH (n:B {x: 7})-[r]->() DELETE r")
    query = "MATCH ()-[r:S]->() RETURN r UNION MATCH ()-[r]->() RETURN r"
    assert len(session.run(query)) == 2


# -- Model nodes and relationships in a session ----------------------------------------------------


def _model_session(monkeypatch) -> Session:
    visits = JunctionMapping(
        catalog_name="memory",
        schema_name="s",
        table_name="visit",
        type_name="Visit",
        source_columns=("pet_id",),
        target_columns=("vet_id",),
        source_types=(("integer", "integer"),),
        target_types=(("integer", "integer"),),
        attributes={"reason": "reason"},
        attribute_types=(("reason", "varchar"),),
    )
    rel = RelationshipMapping(
        rel_type="TREATED_BY",
        source_label="Pet",
        target_label="Vet",
        join_source_column="id",
        join_target_column="id",
        field_name="treatedBy",
        via=visits,
    )
    named = {"id": "integer", "name": "varchar"}
    s = Session(
        monkeypatch,
        {
            "Pet": (named, "(1, 'Rex'), (2, 'Tom')"),
            "Vet": (named, "(1, 'Dr A')"),
            "Visit": (
                {"id": "integer", "pet_id": "integer", "vet_id": "integer", "reason": "varchar"},
                "(1, 1, 1, 'checkup'), (2, 1, 1, 'limp')",
            ),
        },
        relationships=[rel],
    )
    s.run("CREATE (:Note {text: 't'})")
    s.run("MATCH (p:Pet {id: 1}) SET p:Star")
    return s


def test_a_tagged_model_node_is_one(monkeypatch):
    s = _model_session(monkeypatch)
    rows = s.run("MATCH (n:Star) RETURN n UNION MATCH (n:Pet) RETURN n UNION MATCH (n) RETURN n")
    assert Counter(r["n"]["id"] for r in rows) == Counter(
        s_["n"]["id"] for s_ in s.run("MATCH (n) RETURN n")
    )


def test_a_models_relationships_between_one_pair_stay_two(monkeypatch):
    s = _model_session(monkeypatch)
    query = "MATCH (:Pet)-[r:TREATED_BY]->(:Vet) RETURN r UNION MATCH ()-[r]->() RETURN r"
    assert sorted(r["r"]["properties"]["reason"] for r in s.run(query)) == ["checkup", "limp"]
    paths = "MATCH p = (:Pet)-[:TREATED_BY]->(:Vet) RETURN p UNION MATCH p = ()-[]->() RETURN p"
    held = [r["p"]["edges"][0]["properties"]["reason"] for r in s.run(paths)]
    assert sorted(held) == ["checkup", "limp"]


def test_a_union_in_a_session_holding_nothing_is_the_models(monkeypatch):
    s = Session(monkeypatch, {"Pet": ({"id": "integer"}, "(1), (2)")})
    query = "MATCH (n:Pet) RETURN n UNION MATCH (n) RETURN n"
    lm = seam.label_map(s.model, s.session)
    in_session = cypher_to_sql(parse_cypher(query, lm), lm, {})[0].sql()
    assert in_session == cypher_to_sql(parse_cypher(query, s.model), s.model, {})[0].sql()
    assert len(s.run(query)) == 2


# -- PostgreSQL ------------------------------------------------------------------------------------


@pytest.fixture
def pg(embedded_postgres, session):
    """The session's tables on a real PostgreSQL, in a schema of this test's own."""
    with psycopg.connect(embedded_postgres.dsn(), autocommit=True, row_factory=dict_row) as conn:
        conn.execute("CREATE SCHEMA session_union")
        conn.execute("SET search_path TO session_union")
        tables = session.duck.execute(
            "SELECT table_name FROM duckdb_tables() WHERE schema_name = 'main' AND NOT temporary"
        ).fetchall()
        for (table,) in tables:
            columns = session.duck.execute(
                "SELECT column_name, data_type FROM duckdb_columns() "
                "WHERE table_name = ? ORDER BY column_index",
                [table],
            ).fetchall()
            kinds = {"VARCHAR": "text", "DOUBLE": "double precision"}
            ddl = ", ".join(f'"{c}" {kinds.get(t, t)}' for c, t in columns)
            conn.execute(f'CREATE TABLE "{table}" ({ddl})'.encode())
            marks = ", ".join("%s" for _ in columns)
            for row in session.duck.execute(f'SELECT * FROM "{table}"').fetchall():
                conn.execute(f'INSERT INTO "{table}" VALUES ({marks})'.encode(), row)
        yield conn
        conn.execute("DROP SCHEMA session_union CASCADE")


@pytest.mark.parametrize("order", [1, -1], ids=["as listed", "reversed"])
@pytest.mark.parametrize("name", READINGS)
def test_postgresql_keeps_each_once(pg, session, name, order):
    query = " UNION ".join(READINGS[name][::order])
    lm = seam.label_map(session.model, session.session)
    kinds = cypher_to_sql(parse_cypher(query, lm), lm, {})[2]
    sql = transpile(session.sql(query), "postgres", generated=True, json_build_object=True)
    tree = sqlglot.parse_one(sql, read="postgres")
    assert tree.find(exp.Select)
    rows = [
        to_serializable(r, keep_values=True)
        for r in assemble_rows(pg.execute(sql.encode()).fetchall(), kinds)
    ]
    wanted = Counter(set(sum((_counted(session.run(q)) for q in READINGS[name]), Counter())))
    assert _counted(rows) == wanted
