# Copyright (c) 2026 Kenneth Stott
# Canary: 3f47ab88-30bd-4e40-a328-1a6a2a5312a2
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A Cypher variable-length walk between nodes of a label no relationship reaches is answered as
Cypher answers it, never refused V002 (REQ-603, amended 2026-12-07): no path of a hop or more,
each node its own path where the range includes zero hops, and a relationship that does reach the
label followed. V002 still refuses tables combined with no condition."""

# Requirements: REQ-603, REQ-348

import dataclasses
import json

import duckdb
import pytest
import sqlglot

from provisa.cypher.parser import parse_cypher
from provisa.gql.graph_rewriter import apply_graph_rewrites
from provisa.gql.label_map import CypherLabelMap
from provisa.gql.translator import cypher_to_sql
from provisa.transpiler.transpile import transpile_to_duckdb
from tests.unit.test_cypher_find_paths_by_mapping import _node, _rel
from tests.unit.test_join_guard import _computed_model, _guard


@pytest.fixture
def staff():
    """S walks to itself along BOSS (s3 -> s2 -> s1); D, a label like an ontology Class, is
    reached by no relationship."""
    lm = CypherLabelMap(
        nodes={"S": _node("S", "s"), "D": dataclasses.replace(_node("D", "d"), table_id=2)},
        relationships={
            "BOSS::S→S": dataclasses.replace(_rel("S", "S", "boss_id", "id"), rel_type="BOSS"),
        },
    )
    con = duckdb.connect()
    con.execute("ATTACH ':memory:' AS cat")
    con.execute("CREATE SCHEMA cat.public")
    con.execute("CREATE TABLE cat.public.s (id INTEGER, name VARCHAR, boss_id INTEGER)")
    con.execute("CREATE TABLE cat.public.d (id INTEGER, name VARCHAR)")
    con.execute("INSERT INTO cat.public.s VALUES (1, 's1', NULL), (2, 's2', 1), (3, 's3', 2)")
    con.execute("INSERT INTO cat.public.d VALUES (3, 'd3'), (4, 'd4')")
    return lm, con


def _rows(chain, cypher: str) -> list[tuple]:
    lm, con = chain
    sql_ast, _, graph_vars = cypher_to_sql(parse_cypher(cypher), lm, {})
    sql = apply_graph_rewrites(sql_ast, graph_vars, lm).sql(dialect="postgres")
    return con.execute(transpile_to_duckdb(sql, generated=False)).fetchall()


@pytest.mark.parametrize(
    "query",
    [
        "MATCH p = allShortestPaths((a:D)-[*..4]->(b:D)) WHERE a.id = 3 RETURN b.name",
        "MATCH p = shortestPath((a:D)-[*..4]->(b:D)) WHERE a.id = 3 RETURN b.name",
        "MATCH p = (a:D)-[*1..4]->(b:D) WHERE a.id = 3 RETURN b.name",
        "MATCH (a:D)-[*1..4]-(b:D) RETURN b.name",
        "MATCH (a:D)-[:BOSS*1..4]->(b:D) RETURN b.name",
    ],
    ids=["all-shortest", "shortest", "any-path", "undirected", "named-type"],
)
def test_a_walk_of_a_hop_or_more_no_relationship_reaches_has_no_path(staff, query):
    assert _rows(staff, query) == []


@pytest.mark.parametrize(
    "query",
    [
        "MATCH p = (a:D)-[*1..4]->(n) WHERE a.id = 3 RETURN p",
        "MATCH (a:D)-[*1..4]-(n) WHERE a.id = 3 RETURN n",
    ],
    ids=["path", "node"],
)
def test_a_walk_to_any_node_no_relationship_takes_has_no_path(staff, query):
    """REQ-2402 (provisa.neighbors of a node): no relationship leaves D, so a walk from d3 to
    whatever node it reaches reaches none. Answered as no path, never as SQL that does not parse."""
    assert _rows(staff, query) == []


def test_a_walk_including_zero_hops_is_each_node_alone(staff):
    rows = _rows(staff, "MATCH (a:D)-[*0..4]->(b:D) RETURN a.name, b.name ORDER BY a.name")
    assert rows == [("d3", "d3"), ("d4", "d4")]


def test_a_zero_hop_path_is_its_one_node(staff):
    (row,) = _rows(staff, "MATCH p = (a:D)-[*0..4]->(b:D) WHERE a.id = 3 RETURN b.name, p")
    assert row[0] == "d3"
    path = json.loads(row[1])
    assert [n["id"] for n in path["nodes"]] == ["D|3"]
    assert path["edges"] == []


def test_an_optional_walk_no_relationship_reaches_keeps_its_start(staff):
    rows = _rows(
        staff,
        "MATCH (a:D) OPTIONAL MATCH (a)-[*1..4]->(b:D) RETURN a.name, b.name ORDER BY a.name",
    )
    assert rows == [("d3", None), ("d4", None)]


def test_a_walk_over_a_label_a_relationship_reaches_follows_it(staff):
    one = _rows(staff, "MATCH (a:S)-[*1..4]->(b:S) WHERE a.id = 3 RETURN b.name")
    assert sorted(r[0] for r in one) == ["s1", "s2"]
    zero = _rows(staff, "MATCH (a:S)-[*0..4]->(b:S) WHERE a.id = 3 RETURN b.name")
    assert sorted(r[0] for r in zero) == ["s1", "s2", "s3"]


@pytest.mark.parametrize(
    "query",
    [
        "MATCH p = allShortestPaths((a:Regions)-[*..4]->(b:Regions)) WHERE a.id = 3 RETURN b.name",
        "MATCH (a:Regions)-[*1..4]->(b:Regions) RETURN b.name",
        "MATCH (a:Regions)-[*0..4]->(b:Regions) RETURN b.name",
        "MATCH p = (a:Regions)-[*0..4]->(b:Regions) RETURN p",
        "MATCH (a:Regions) OPTIONAL MATCH (a)-[*1..4]->(b:Regions) RETURN a.name, b.name",
    ],
    ids=["all-shortest", "any-path", "zero-hop", "zero-hop-path", "optional"],
)
def test_a_walk_no_relationship_reaches_passes_the_relationship_guard(query):
    """No relationship leaves Regions: the walk's SQL combines no two tables outside one."""
    ctx, gov, label_map = _computed_model()
    sql_tree, _, _ = cypher_to_sql(parse_cypher(query), label_map, {})
    assert _guard(sql_tree, ctx, gov) == [], sql_tree.sql(dialect="postgres")


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT c.name FROM customers c CROSS JOIN regions r",
        "SELECT c.name FROM customers c JOIN regions r ON TRUE",
        "SELECT c.name FROM customers c JOIN (SELECT * FROM regions) r ON TRUE",
        "SELECT c.name FROM customers c, regions r WHERE c.id > 0",
    ],
)
def test_tables_combined_with_no_condition_are_still_refused(sql):
    ctx, gov, _ = _computed_model()
    (said,) = _guard(sqlglot.parse_one(sql, read="postgres"), ctx, gov)
    assert "combined with no condition" in said, said


def test_a_table_read_with_no_row_is_combined_with_nothing():
    ctx, gov, _ = _computed_model()
    sql = "SELECT c.name FROM customers c JOIN (SELECT * FROM regions WHERE FALSE) r ON TRUE"
    assert _guard(sqlglot.parse_one(sql, read="postgres"), ctx, gov) == []
