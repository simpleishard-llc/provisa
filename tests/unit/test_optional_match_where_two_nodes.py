# Copyright (c) 2026 Kenneth Stott
# Canary: d5bccba9-0055-4fba-bd55-53875ec82577
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An OPTIONAL MATCH whose WHERE has one condition over two of its nodes (REQ-345), answered on
DuckDB and counted by hand. As Neo4j answers it: the WHERE is part of the optional pattern, so a
row keeps each match the condition holds for, or, where it holds for none, one row of nulls.

People: Ann 40, Bo 30, Cy 50, Di 20. Companies: Acme 35, Beta 60. LIKES and OWNS are rows of a
junction table, KNOWS a column of the person:
  LIKES  Ann->Bo, Ann->Cy, Bo->Cy, Cy->Di
  KNOWS  Ann->Bo, Bo->Cy
  OWNS   Bo->Acme, Cy->Acme, Cy->Beta, Di->Beta"""

# Requirements: REQ-345, REQ-603

import dataclasses

import duckdb
import pytest

from provisa.compiler import join_guard
from provisa.cypher.parser import parse_cypher
from provisa.gql.graph_rewriter import apply_graph_rewrites
from provisa.gql.label_map import CypherLabelMap, JunctionMapping, RelationshipMapping
from provisa.gql.translator import cypher_to_sql
from tests.unit.test_cypher_min_hops import _node, _rel


def _junction(rel_type: str, table: str, target: str) -> RelationshipMapping:
    via = JunctionMapping(
        catalog_name="pg",
        schema_name="public",
        table_name=table,
        type_name=table,
        source_columns=("from_id",),
        target_columns=("to_id",),
        source_types=(("integer", "integer"),),
        target_types=(("integer", "integer"),),
        attributes={"weight": "weight"},
    )
    return dataclasses.replace(_rel(rel_type, "Person", target, "id"), via=via)


_PROPERTIES = {"id": "id", "name": "name", "age": "age"}
_MODEL = CypherLabelMap(
    nodes={
        "Person": dataclasses.replace(_node("Person", "persons"), properties=_PROPERTIES),
        "Company": dataclasses.replace(_node("Company", "companies"), properties=_PROPERTIES),
    },
    relationships={
        "KNOWS": _rel("KNOWS", "Person", "Person", "knows_id"),
        "LIKES": _junction("LIKES", "likes", "Person"),
        "OWNS": _junction("OWNS", "owns", "Company"),
    },
)


@pytest.fixture(scope="module")
def con():
    c = duckdb.connect()
    c.execute("ATTACH ':memory:' AS pg")
    for statement in (
        "CREATE SCHEMA pg.public",
        "CREATE TABLE pg.public.persons (id INTEGER, name VARCHAR, age INTEGER, knows_id INTEGER)",
        "INSERT INTO pg.public.persons VALUES (1, 'Ann', 40, 2), (2, 'Bo', 30, 3), "
        "(3, 'Cy', 50, NULL), (4, 'Di', 20, NULL)",
        "CREATE TABLE pg.public.companies (id INTEGER, name VARCHAR, age INTEGER)",
        "INSERT INTO pg.public.companies VALUES (1, 'Acme', 35), (2, 'Beta', 60)",
        "CREATE TABLE pg.public.likes (from_id INTEGER, to_id INTEGER, weight INTEGER)",
        "INSERT INTO pg.public.likes VALUES (1, 2, 5), (1, 3, 5), (2, 3, 45), (3, 4, 5)",
        "CREATE TABLE pg.public.owns (from_id INTEGER, to_id INTEGER, weight INTEGER)",
        "INSERT INTO pg.public.owns VALUES (2, 1, 1), (3, 1, 1), (3, 2, 1), (4, 2, 1)",
    ):
        c.execute(statement)
    yield c
    c.close()


def _rows(con, cypher: str) -> list[tuple]:
    sql, _, graph_vars = cypher_to_sql(parse_cypher(cypher), _MODEL, {})
    sql = apply_graph_rewrites(sql, graph_vars, _MODEL)
    return sorted(con.execute(sql.sql(dialect="duckdb")).fetchall(), key=repr)


# --- one hop --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("rel_type", "matched"),
    [
        ("LIKES", [("Ann", "Cy"), ("Bo", "Cy"), ("Cy", None), ("Di", None)]),
        ("KNOWS", [("Ann", None), ("Bo", "Cy"), ("Cy", None), ("Di", None)]),
    ],
)
def test_one_hop(con, rel_type, matched):
    assert (
        _rows(
            con,
            f"MATCH (a:Person) OPTIONAL MATCH (a)-[:{rel_type}]->(b:Person) WHERE a.age < b.age "
            "RETURN a.name, b.name",
        )
        == matched
    )


def test_one_hop_a_condition_over_the_relationship_and_its_far_node(con):
    # Bo's LIKES of Cy weighs 45, over 50 - 10; the others weigh 5, under every age less ten.
    assert _rows(
        con,
        "MATCH (a:Person) OPTIONAL MATCH (a)-[r:LIKES]->(b:Person) WHERE r.weight > b.age - 10 "
        "RETURN a.name, r.weight, b.name",
    ) == [("Ann", None, None), ("Bo", 45, "Cy"), ("Cy", None, None), ("Di", None, None)]


@pytest.mark.parametrize("arrow", ["->", "-"])
@pytest.mark.parametrize(
    ("rel_type", "of"),
    [("LIKES", {("Ann", "Cy"), ("Bo", "Cy")}), ("KNOWS", {("Bo", "Cy")})],
)
def test_one_hop_between_two_nodes_matched_before_it_removes_no_row(con, rel_type, of, arrow):
    """Sixteen pairs, each one row, the relationship counted where the condition holds. Undirected,
    the younger of a pair is still the one on the left: Di likes no one but is liked by Cy."""
    held = of | ({("Di", "Cy"), ("Bo", "Ann")} if arrow == "-" else set())
    if arrow == "-" and rel_type == "KNOWS":
        held -= {("Di", "Cy")}
    counted = _rows(
        con,
        f"MATCH (a:Person), (b:Person) OPTIONAL MATCH (a)-[r:{rel_type}]{arrow}(b) "
        "WHERE a.age < b.age RETURN a.name, b.name, count(*), count(r)",
    )
    assert len(counted) == 16
    assert {n for _, _, n, _ in counted} == {1}
    assert {(a, b) for a, b, _, matched in counted if matched} == held


def test_a_condition_on_nodes_already_matched_removes_no_row(con):
    # The pattern is a node the statement holds: it binds nothing, so its WHERE changes nothing.
    pairs = _rows(
        con,
        "MATCH (a:Person), (b:Person) OPTIONAL MATCH (a) WHERE a.age < b.age RETURN a.name, b.name",
    )
    assert len(pairs) == 16


# --- several hops ---------------------------------------------------------------------------------


def test_two_hops_a_condition_over_the_two_nodes_they_bind(con):
    # Only Cy (50) is over a company of hers (Acme, 35). Ann likes Bo too, who is over none: that
    # path is no row of its own beside the one that matches.
    assert _rows(
        con,
        "MATCH (a:Person) OPTIONAL MATCH (a)-[:LIKES]->(b:Person)-[:OWNS]->(c:Company) "
        "WHERE b.age > c.age RETURN a.name, b.name, c.name",
    ) == [("Ann", "Cy", "Acme"), ("Bo", "Cy", "Acme"), ("Cy", None, None), ("Di", None, None)]


def test_two_hops_a_condition_over_the_first_and_the_last_node(con):
    # Ann (40) and Bo (30): Ann is over Acme alone, reached by Bo and by Cy; Cy (50) over none.
    assert _rows(
        con,
        "MATCH (a:Person) OPTIONAL MATCH (a)-[:LIKES]->(b:Person)-[:OWNS]->(c:Company) "
        "WHERE a.age > c.age RETURN a.name, b.name, c.name",
    ) == [
        ("Ann", "Bo", "Acme"),
        ("Ann", "Cy", "Acme"),
        ("Bo", None, None),
        ("Cy", None, None),
        ("Di", None, None),
    ]


def test_two_hops_an_or_and_a_negated_and_over_two_nodes(con):
    for condition in ("b.age > 45 OR c.age > 100", "NOT (b.age <= 45 AND c.age <= 100)"):
        assert _rows(
            con,
            "MATCH (a:Person) OPTIONAL MATCH (a)-[:LIKES]->(b:Person)-[:OWNS]->(c:Company) "
            f"WHERE {condition} RETURN a.name, b.name, c.name",
        ) == [
            ("Ann", "Cy", "Acme"),
            ("Ann", "Cy", "Beta"),
            ("Bo", "Cy", "Acme"),
            ("Bo", "Cy", "Beta"),
            ("Cy", None, None),
            ("Di", None, None),
        ]


def test_two_hops_through_a_node_no_variable_names(con):
    assert _rows(
        con,
        "MATCH (a:Person) OPTIONAL MATCH (a)-[:LIKES]->(:Person)-[:OWNS]->(c:Company) "
        "WHERE a.age > c.age RETURN a.name, c.name",
    ) == [("Ann", "Acme"), ("Ann", "Acme"), ("Bo", None), ("Cy", None), ("Di", None)]


def test_two_hops_ending_at_a_node_matched_before_them(con):
    # KNOWS then KNOWS: Ann reaches Cy through Bo, and Ann (40) is over Bo (30).
    rows = _rows(
        con,
        "MATCH (a:Person), (c:Person) OPTIONAL MATCH (a)-[:KNOWS]->(b:Person)-[:KNOWS]->(c) "
        "WHERE a.age > b.age RETURN a.name, c.name, b.name",
    )
    assert len(rows) == 16
    assert [r for r in rows if r[2] is not None] == [("Ann", "Cy", "Bo")]


def test_two_hops_the_second_read_backward(con):
    # Who knows someone Ann or Bo likes: Bo is known by Ann, Cy by Bo. Neither Ann nor Bo is 45.
    for condition in ("b.age > 45 OR c.age > 45", "NOT (b.age <= 45 AND c.age <= 45)"):
        assert _rows(
            con,
            "MATCH (a:Person) OPTIONAL MATCH (a)-[:LIKES]->(b:Person)<-[:KNOWS]-(c:Person) "
            f"WHERE {condition} RETURN a.name, b.name, c.name",
        ) == [("Ann", "Cy", "Bo"), ("Bo", "Cy", "Bo"), ("Cy", None, None), ("Di", None, None)]


@pytest.mark.parametrize(
    ("condition", "found"), [("s IS NOT NULL", [("Ann", "Cy", "Bo")]), ("s IS NULL", [])]
)
def test_two_hops_a_condition_on_the_relationship_to_a_node_matched_before(con, condition, found):
    rows = _rows(
        con,
        "MATCH (a:Person), (c:Person) OPTIONAL MATCH (a)-[:KNOWS]->(b:Person)-[s:KNOWS]->(c) "
        f"WHERE {condition} RETURN a.name, c.name, b.name",
    )
    assert len(rows) == 16
    assert [r for r in rows if r[2] is not None] == found


def test_three_hops_a_condition_over_the_second_and_the_last_node(con):
    # Bo (30) is twenty years under Beta alone; Cy (50) is under neither company by that much.
    assert _rows(
        con,
        "MATCH (a:Person) OPTIONAL MATCH (a)-[:LIKES]->(b:Person)-[:LIKES]->(c:Person)"
        "-[:OWNS]->(d:Company) WHERE b.age + 20 < d.age RETURN a.name, b.name, c.name, d.name",
    ) == [("Ann", "Bo", "Cy", "Beta"), *((n, None, None, None) for n in ("Bo", "Cy", "Di"))]


def test_a_second_optional_match_after_one_that_matched_nothing(con):
    assert _rows(
        con,
        "MATCH (a:Person) OPTIONAL MATCH (a)-[:LIKES]->(b:Person)-[:OWNS]->(c:Company) "
        "WHERE b.age > c.age OPTIONAL MATCH (a)-[:OWNS]->(d:Company) WHERE a.age > d.age "
        "RETURN a.name, b.name, c.name, d.name",
    ) == [
        ("Ann", "Cy", "Acme", None),
        ("Bo", "Cy", "Acme", None),
        ("Cy", None, None, "Acme"),
        ("Di", None, None, None),
    ]


# --- comma-separated parts ------------------------------------------------------------------------


def test_a_part_matches_only_where_the_part_before_it_does(con):
    # Cy and Di know no one, though each owns a company; Ann owns none, though she knows Bo.
    assert _rows(
        con,
        "MATCH (a:Person) OPTIONAL MATCH (a)-[:KNOWS]->(b:Person), (a)-[:OWNS]->(c:Company) "
        "RETURN a.name, b.name, c.name",
    ) == [("Ann", None, None), ("Bo", "Cy", "Acme"), ("Cy", None, None), ("Di", None, None)]


def test_a_condition_over_a_node_of_each_part(con):
    assert _rows(
        con,
        "MATCH (a:Person) OPTIONAL MATCH (a)-[:LIKES]->(b:Person), (a)-[:OWNS]->(c:Company) "
        "WHERE b.age > 45 OR c.age > 100 RETURN a.name, b.name, c.name",
    ) == [("Ann", None, None), ("Bo", "Cy", "Acme"), ("Cy", None, None), ("Di", None, None)]


@pytest.mark.parametrize(
    "pattern",
    [
        "(a)-[r:KNOWS]->(b), (b)-[:OWNS]->(c:Company)",
        "(b)-[:OWNS]->(c:Company), (a)-[r:KNOWS]->(b)",
    ],
)
@pytest.mark.parametrize(
    ("condition", "found"),
    [
        ("r IS NOT NULL", [("Ann", "Bo", "Acme"), ("Bo", "Cy", "Acme"), ("Bo", "Cy", "Beta")]),
        ("r IS NULL", []),
    ],
)
def test_a_condition_on_the_relationship_of_one_part(con, pattern, condition, found):
    # Sixteen pairs; Bo and Cy match twice, Cy owning two companies. A matched relationship is
    # never null, so that condition leaves every pair its one row of nulls.
    rows = _rows(
        con,
        f"MATCH (a:Person), (b:Person) OPTIONAL MATCH {pattern} WHERE {condition} "
        "RETURN a.name, b.name, c.name",
    )
    assert len(rows) == (17 if found else 16)
    assert [r for r in rows if r[2] is not None] == found


# --- the relationship guard -----------------------------------------------------------------------

_TABLES = {"persons": 1, "companies": 2, "likes": 3, "owns": 4}
_COLUMNS = {
    1: {"id", "name", "age", "knows_id"},
    2: {"id", "name", "age"},
    3: {"from_id", "to_id", "weight"},
    4: {"from_id", "to_id", "weight"},
}
#: The model's relationships as registered: each junction to both its ends, and KNOWS.
_ONE_WAY = {
    (1, 1, "knows_id", "id"),
    (1, 3, "id", "from_id"),
    (1, 3, "id", "to_id"),
    (1, 4, "id", "from_id"),
    (2, 4, "id", "to_id"),
}
_REGISTERED = _ONE_WAY | {(b, a, y, x) for a, b, x, y in _ONE_WAY}


@pytest.mark.parametrize(
    "optional",
    [
        "(a)-[:LIKES]->(b:Person)-[:OWNS]->(c:Company) WHERE b.age > 45",
        "(a)-[:LIKES]->(b:Person)-[:LIKES]->(d:Person)-[:OWNS]->(c:Company) WHERE d.age > 45",
        "(a)-[:LIKES]->(b:Person)<-[:KNOWS]-(d:Person) WHERE d.age > 45",
        "(a)-[:KNOWS]->(b:Person), (a)-[:OWNS]->(c:Company)",
        "(a)-[:OWNS]->(c:Company), (a)-[:KNOWS]->(b:Person) WHERE c.age > 45",
        "(a)-[:LIKES]->(b:Person), (a)-[:OWNS]->(c:Company), (a)-[:KNOWS]->(d:Person)",
    ],
)
def test_the_joins_relate_tables_along_registered_relationships_alone(optional):
    # What a role with no right to relate tables freely may send, whatever the pattern's length.
    sql, _, graph_vars = cypher_to_sql(
        parse_cypher(f"MATCH (a:Person) OPTIONAL MATCH {optional} RETURN a.name"), _MODEL, {}
    )
    assert (
        join_guard.unrelated_tables(
            apply_graph_rewrites(sql, graph_vars, _MODEL),
            resolve_table_id=lambda table: _TABLES[table.name],
            columns_of=_COLUMNS.get,
            registered=_REGISTERED,
            exempt_table=lambda _table_id: False,
            same_remote_source=lambda _a, _b: False,
        )
        == []
    )


def test_three_parts_match_together_or_not_at_all(con):
    # Bo alone knows someone, likes someone and owns a company.
    assert _rows(
        con,
        "MATCH (a:Person) OPTIONAL MATCH (a)-[:LIKES]->(b:Person), (a)-[:OWNS]->(c:Company), "
        "(a)-[:KNOWS]->(d:Person) RETURN a.name, b.name, c.name, d.name",
    ) == [
        ("Ann", None, None, None),
        ("Bo", "Cy", "Acme", "Cy"),
        *((n, None, None, None) for n in ("Cy", "Di")),
    ]
