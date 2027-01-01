# Copyright (c) 2026 Kenneth Stott
# Canary: 8212d533-9b43-4a30-984b-b161b3d7a3b5
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
"""REQ-603: a shortest path search by length as an engine that computes a CTE at each read of it is
given it (Trino): each step reads the one before it alone, and the answers are the same."""

# Requirements: REQ-603, REQ-348

import functools
import itertools
import re
from collections import Counter

import duckdb
import pytest
import sqlglot
import sqlglot.expressions as exp

from provisa.cypher.parser import parse_cypher
from provisa.gql.graph_rewriter import apply_graph_rewrites
from provisa.gql.translator import cypher_to_sql
from provisa.transpiler.shortest_steps import each_step_read_once
from provisa.transpiler.transpile import transpile, transpile_to_trino, trino_lowered
from tests.unit.shortest_path_graphs import PEOPLE, Graph, answered, generated, label_map

pytestmark = pytest.mark.unit

_FUNCTIONS = ("shortestPath", "allShortestPaths")


def _governed(query: str) -> str:
    """The statement as the engine's lowering is given it: PostgreSQL text."""
    lm = label_map()
    ast, _, graph_vars = cypher_to_sql(parse_cypher(query), lm, {})
    return apply_graph_rewrites(ast, graph_vars, lm).sql(dialect="postgres")


def _on_duckdb(query: str) -> str:
    """The form Trino is given, written for DuckDB, which runs it."""
    said = _governed(query)
    tree = each_step_read_once(said, sqlglot.parse_one(said, read="postgres"), "trino")
    assert "NOT EXISTS" not in tree.sql(dialect="postgres")
    return transpile(tree, "duckdb", generated=True)


@functools.cache
def _worlds() -> list[tuple[Graph, duckdb.DuckDBPyConnection]]:
    return [(graph, graph.tables()) for graph in map(generated, range(4))]


@pytest.mark.parametrize("function", _FUNCTIONS)
@pytest.mark.parametrize(
    ("types", "hops", "direction"),
    [
        (("KNOWS",), 5, "right"),
        (("KNOWS", "LIKES"), 4, "left"),
        (("KNOWS", "LIKES"), 3, "none"),
        ((), 4, "right"),
        ((), 3, "none"),
    ],
    ids=str,
)
@pytest.mark.parametrize("ends", ["both", "start", "end"])
def test_the_paths_are_the_graphs_shortest(function, types, hops, direction, ends):
    left, right = {"right": ("-", "->"), "left": ("<-", "-"), "none": ("-", "-")}[direction]
    named = ":" + "|".join(types) if types else ""
    where = {
        "both": "a.id IN [1, 2, 3] AND b.id IN [3, 4, 5]",
        "start": "a.id IN [1, 2]",
        "end": "b.id IN [1, 2]",
    }[ends]
    everyone = range(1, PEOPLE + 1)
    starts, targets = {
        "both": ((1, 2, 3), (3, 4, 5)),
        "start": ((1, 2), everyone),
        "end": (everyone, (1, 2)),
    }[ends]
    query = (
        f"MATCH p = {function}((a:Person){left}[{named}*..{hops}]{right}(b:Person)) "
        f"WHERE {where} RETURN a.id, b.id, length(p), p"
    )
    sql = _on_duckdb(query)
    for graph, con in _worlds():
        got = answered(con, query, sql=sql)
        for a, b in itertools.product(starts, targets):
            held = graph.shortest(a, b, types, direction, hops)
            mine = got.pop((a, b), Counter())
            if function == "allShortestPaths":
                assert mine == held, (graph.seed, a, b)
            else:
                assert sum(mine.values()) == min(1, len(held)), (graph.seed, a, b)
                assert set(mine) <= set(held), (graph.seed, a, b)
        assert not got, graph.seed


@pytest.mark.parametrize("function", _FUNCTIONS)
def test_a_path_of_no_hops_is_a_nodes_own(function):
    query = (
        f"MATCH p = {function}((a:Person)-[:KNOWS*0..3]->(b:Person)) WHERE a.id = 1 "
        "RETURN a.id, b.id, length(p), p"
    )
    for graph, con in _worlds():
        assert answered(con, query, sql=_on_duckdb(query))[(1, 1)] == {((("Person", 1),), ()): 1}


@pytest.mark.parametrize("hops", [3, 5])
@pytest.mark.parametrize("function", _FUNCTIONS)
def test_a_path_held_to_a_length_is_found_past_a_shorter_one(function, hops):
    """REQ-603: the shorter way that does not meet the condition hides no longer one that does."""
    query = (
        f"MATCH p = {function}((a:Person)-[:WORKS_AT|RUN_BY*..{hops}]->(b:Company)) WHERE length(p) >= 2 "
        "RETURN a.id, b.id, length(p)"
    )
    for _, con in _worlds():
        given = Counter(
            con.execute(transpile(_governed(query), "duckdb", generated=True)).fetchall()
        )
        assert given and Counter(con.execute(_on_duckdb(query)).fetchall()) == given


def _reads(tree: exp.Expr) -> int:
    """The tables ``tree`` reads where each CTE is written out wherever it is read."""
    queries = {c.alias: c.this for c in tree.find_all(exp.CTE)}

    @functools.cache
    def of(name: str) -> int:
        return sum(
            of(t.name) if t.name in queries else 1 for t in queries[name].find_all(exp.Table)
        )

    within = {id(t) for c in tree.find_all(exp.CTE) for t in c.find_all(exp.Table)}
    return sum(
        of(t.name) if t.name in queries else 1
        for t in tree.find_all(exp.Table)
        if id(t) not in within
    )


@pytest.mark.parametrize("where", ["a.id = 1 AND b.id = 2", "a.id = 1"])
@pytest.mark.parametrize(("hops", "most"), [(5, 60), (10, 190)])
def test_trino_reads_no_step_again_for_the_steps_after_it(where, hops, most):
    query = (
        f"MATCH p = shortestPath((a:Person)-[:KNOWS*..{hops}]->(b:Person)) "
        f"WHERE {where} RETURN length(p)"
    )
    given = _reads(sqlglot.parse_one(_governed(query), read="postgres"))
    written = _reads(
        sqlglot.parse_one(transpile_to_trino(_governed(query), generated=True), read="trino")
    )
    assert written <= most < given, (written, given)


@pytest.mark.parametrize("dialect", ["postgres", "duckdb", "sqlite"])
def test_an_engine_that_computes_a_step_once_is_given_the_search_as_it_is(dialect):
    said = _governed(
        "MATCH p = shortestPath((a:Person)-[:KNOWS*..4]->(b:Person)) WHERE a.id = 1 RETURN p"
    )
    tree = sqlglot.parse_one(said, read="postgres")
    assert each_step_read_once(said, tree.copy(), dialect) == tree


def _written_in_steps(query: str) -> Counter[str]:
    """What a search's steps say: the reads of a step, the node objects, and all of it."""
    steps = [
        cte
        for cte in sqlglot.parse_one(_governed(query), read="postgres").find_all(exp.CTE)
        if re.match(r"_(near|far|met)_t", cte.alias)
    ]
    assert steps, "a search by length writes its steps"
    names = {cte.alias for cte in steps}
    counts: Counter[str] = Counter()
    for cte in steps:
        counts["reads"] += sum(t.name in names for t in cte.this.find_all(exp.Table))
        counts["nodes"] += cte.this.sql(dialect="postgres").count("'tableLabel'")
        counts["written"] += len(cte.this.sql(dialect="postgres"))
    return counts


@pytest.mark.parametrize(
    ("types", "direction", "where", "hops"),
    [
        (":KNOWS", "->", "a.id = 1", 6),
        (":KNOWS", "->", "a.id = 1 AND b.id = 2", 12),
        (":KNOWS|LIKES", "-", "a.id = 1 AND b.id = 2", 5),
        ("", "-", "a.id = 1", 3),
    ],
    ids=["one-end", "both-ends", "two-types", "through-companies"],
)
@pytest.mark.parametrize("function", _FUNCTIONS)
def test_a_search_of_twice_the_hops_says_twice_as_much(function, types, direction, where, hops):
    """REQ-603: the first run of a search compiles all it says. Each step said again every step
    before it, and each node three times over, so a search near the limit took seconds."""
    one, two = (
        _written_in_steps(
            f"MATCH p = {function}((a:Person)-[{types}*..{limit}]{direction}(b:Person)) "
            f"WHERE {where} RETURN p"
        )
        for limit in (hops, 2 * hops)
    )
    for said in ("reads", "nodes", "written"):
        assert two[said] <= 2.7 * one[said], (said, one, two)


@pytest.mark.parametrize("function", _FUNCTIONS)
def test_a_step_writes_the_node_it_reaches_once_a_way(function):
    """REQ-603: the path's nodes and both ends of the relationship read the one object."""
    query = f"MATCH p = {function}((a:Person)-[:KNOWS*..4]->(b:Person)) WHERE a.id = 1 RETURN p"
    said = sqlglot.parse_one(_governed(query), read="postgres")
    steps = {c.alias: c.this.sql(dialect="postgres") for c in said.find_all(exp.CTE)}
    assert [steps[f"_near_t_{n}"].count("'tableLabel'") for n in range(1, 5)] == [1, 1, 1, 1]


def _json_lists(sql: str) -> list[exp.Expression]:
    """Each item of each list Trino is given as ARRAY(JSON)."""
    return [
        item
        for cast in sqlglot.parse_one(sql, read="trino").find_all(exp.Cast)
        if cast.to.sql(dialect="trino") == "ARRAY(JSON)" and isinstance(cast.this, exp.Array)
        for item in cast.this.expressions
    ]


@pytest.mark.parametrize(
    "pattern",
    [
        "shortestPath((a:Person)-[:KNOWS*..4]->(b:Person))",
        "(a:Person)-[:KNOWS*..3]->(b:Person)",
        "(a:Person)-[*..3]->(b)",
    ],
    ids=["shortest", "any", "untyped"],
)
def test_trino_is_given_a_walks_nodes_as_objects_and_its_path_as_json(pattern):
    """REQ-348: Trino's JSON_OBJECT is text, a JSON string where it is cast to JSON, and takes no
    list as a value."""
    sql = transpile_to_trino(
        _governed(f"MATCH p = {pattern} WHERE a.id = 1 RETURN p"), generated=True
    )
    items = _json_lists(sql)
    assert items and all(isinstance(item, exp.ParseJSON) for item in items), items
    for key in ("nodes", "edges"):
        assert re.search(
            rf"'{key}': JSON_FORMAT\(CAST\(\w+\.\"\w+\" AS JSON\)\) FORMAT JSON", sql
        ), sql


@pytest.mark.parametrize("types", [":KNOWS", ":WORKS_AT|RUN_BY|KNOWS"], ids=["one", "several"])
def test_trino_is_given_a_relationships_ends_and_properties_as_json(types):
    """REQ-348: what a step holds of a node or a relationship is text on Trino, a JSON string where
    an object takes it unless it is said to be JSON."""
    tree = trino_lowered(
        _governed(
            f"MATCH p = shortestPath((a:Person)-[{types}*..3]-(b:Person)) WHERE a.id = 1 RETURN p"
        ),
        generated=True,
    )
    held = [
        pair
        for pair in tree.find_all(exp.JSONKeyValue)
        if pair.this.name in ("startNode", "endNode", "properties")
    ]
    assert {pair.this.name for pair in held} == {"startNode", "endNode", "properties"}
    assert all(isinstance(pair.expression, exp.FormatJson) for pair in held), held


def test_trino_is_given_an_item_that_is_json_already_as_it_is():
    sql = transpile_to_trino(
        "SELECT CAST(ARRAY[TO_JSON(t.a), t.b] AS JSON[]) AS v FROM c.s.t AS t", generated=True
    )
    assert "JSON_PARSE" not in sql
