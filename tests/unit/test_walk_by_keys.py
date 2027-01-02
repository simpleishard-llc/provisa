# Copyright (c) 2027 Kenneth Stott
# Canary: 3d1f6a52-7c0e-4b8d-9a47-e25b60c9f713
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A walk the statement asks less of than its paths is read by its tables' keys, with no trail
(REQ-603, REQ-348): one asked for its distinct ends alone, and one between two nodes each given by
its key. Each answers as a search of generated graphs does, which hold loops, cycles, links both
ways and links there twice."""

# Requirements: REQ-348, REQ-603

from __future__ import annotations

import dataclasses
import functools
from collections import Counter

import duckdb
import pytest
import sqlglot
from sqlglot import exp

from provisa.compiler import walk_checks
from provisa.compiler.sql_types import ALIAS_HOLE
from provisa.core.source_indexes import Reference, TableValues
from provisa.cypher.parser import parse_cypher
from provisa.gql.label_map import CypherLabelMap
from provisa.gql.translator import cypher_to_sql
from provisa.transpiler.key_only_nodes import without_key_only_nodes
from tests.unit.shortest_path_graphs import (
    COMPANIES,
    PEOPLE,
    Graph,
    generated,
    label_map,
    sql_of,
)

pytestmark = pytest.mark.unit

_SEEDS = range(12)
_ARROWS = {"right": ("-", "->"), "left": ("<-", "-"), "none": ("-", "-")}
_IDS = {"Person": range(1, PEOPLE + 1), "Company": range(1, COMPANIES + 1)}
#: A graph of two-way pairs, a cycle of three, a loop and a link there twice, each on the others.
_KNOT = Graph(
    -1,
    tuple(
        ("KNOWS", a, b)
        for a, b in ((1, 2), (2, 1), (2, 3), (3, 1), (3, 3), (3, 4), (4, 3), (4, 5), (1, 2))
    ),
    dict.fromkeys(_IDS["Person"]),
    dict.fromkeys(_IDS["Company"]),
)


def _walk(kinds: str, direction: str, hops: str, ends=("Person", "Person")) -> str:
    left, right = _ARROWS[direction]
    return f"(a:{ends[0]}){left}[:{kinds}*{hops}]{right}(b:{ends[1]})"


@functools.cache
def _graphs() -> list[Graph]:
    return [_KNOT, *(generated(seed) for seed in _SEEDS)]


@functools.cache
def _held(graph_id: int) -> duckdb.DuckDBPyConnection:
    """The tables of the graph of :func:`_graphs` with that seed, built once."""
    return next(g for g in _graphs() if g.seed == graph_id).tables()


def _ends(graph: Graph, kinds: str, direction: str, least: int, most: int, ends) -> Counter:
    """How many paths of ``graph`` join each two nodes of the labels ``ends``."""
    found: Counter = Counter()
    for start in _IDS[ends[0]]:
        trails = graph.trails((ends[0], start), tuple(kinds.split("|")), direction, least, most)
        for (nodes, _), n in trails.items():
            if nodes[-1][0] == ends[1]:
                found[(start, nodes[-1][1])] += n
    return found


def _rows(graph: Graph, sql: str, values: list) -> list[tuple]:
    con = _held(graph.seed) if any(graph is g for g in _graphs()) else graph.tables()
    return con.execute(sql, values).fetchall()


def _form(sql: str) -> str:
    """How the walk of ``sql`` is written."""
    tree = sqlglot.parse_one(sql, read="duckdb")
    if tree.args["with_"].recursive:
        return "recursion"
    if any(
        name in ("__trail", "trail") for s in tree.find_all(exp.Select) for name in s.named_selects
    ):
        return "trail"
    hops = [c.this for c in tree.find_all(exp.CTE) if c.alias.startswith("_traverse__t_")]
    assert all(hop.args.get("distinct") for hop in hops)
    return "each hop" if hops else "chains"


@pytest.mark.parametrize("direction", ["right", "left"])
@pytest.mark.parametrize("most", [1, 2, 3, 4, 5, 6])
@pytest.mark.parametrize(
    ("kinds", "ends"),
    [
        ("KNOWS", ("Person", "Person")),
        ("KNOWS|LIKES", ("Person", "Person")),
        ("WORKS_AT|RUN_BY", ("Person", "Person")),
        ("KNOWS|WORKS_AT", ("Person", "Company")),
    ],
)
def test_the_distinct_ends_of_a_walk_are_those_of_its_paths(direction, most, kinds, ends):
    if direction == "left":
        ends = ends[::-1]
    walk = _walk(kinds, direction, f"1..{most}", ends)
    all_ends = sql_of(f"MATCH {walk} RETURN DISTINCT a.id, b.id")
    counted = sql_of(f"MATCH {walk} RETURN a.id, count(DISTINCT b.id)")
    given = sql_of(f"MATCH {walk} WHERE a.id = 1 RETURN DISTINCT b.id")
    to_one = sql_of(f"MATCH {walk} WHERE b.id = 3 RETURN DISTINCT a.id")
    for graph in _graphs():
        pairs = set(_ends(graph, kinds, direction, 1, most, ends))
        assert sorted(_rows(graph, *all_ends)) == sorted(pairs), graph.seed
        starts = Counter(a for a, _ in pairs)
        assert sorted(_rows(graph, *counted)) == sorted(starts.items()), graph.seed
        assert sorted(_rows(graph, *given)) == sorted((b,) for a, b in pairs if a == 1)
        assert sorted(_rows(graph, *to_one)) == sorted((a,) for a, b in pairs if b == 3)


@pytest.mark.parametrize("direction", ["right", "left"])
@pytest.mark.parametrize("hops", [(1, 1), (1, 2), (1, 3), (2, 3), (3, 3), (1, 4)])
@pytest.mark.parametrize("kinds", ["KNOWS", "KNOWS|LIKES", "WORKS_AT|RUN_BY"])
def test_the_paths_between_two_nodes_given_are_each_counted_once(direction, hops, kinds):
    walk = _walk(kinds, direction, f"{hops[0]}..{hops[1]}")
    made: dict[tuple[int, int], tuple] = {}
    for graph in _graphs():
        joined = _ends(graph, kinds, direction, *hops, ("Person", "Person"))
        for a in range(1, 6):
            for b in range(1, 6):
                if (a, b) not in made:
                    query = f"MATCH p = {walk} WHERE a.id = {a} AND b.id = {b} RETURN"
                    made[a, b] = (
                        sql_of(f"{query} count(b.id)"),
                        sql_of(f"{query} length(p) AS n"),
                        sql_of(f"{query} count(DISTINCT b.id)"),
                    )
                count, lengths, distinct = made[a, b]
                assert _rows(graph, *count) == [(joined[a, b],)], (graph.seed, a, b)
                trails = graph.trails(("Person", a), tuple(kinds.split("|")), direction, *hops)
                each = Counter()
                for (nodes, types), n in trails.items():
                    if nodes[-1] == ("Person", b):
                        each[(len(types),)] += n
                assert Counter(_rows(graph, *lengths)) == each, (graph.seed, a, b)
                assert _rows(graph, *distinct) == [(int(joined[a, b] > 0),)], (graph.seed, a, b)


@pytest.mark.parametrize(
    ("query", "form"),
    [
        # From a node given by its key, one chain for each length up to four hops.
        ("MATCH {1..3} WHERE a.id = 1 RETURN count(DISTINCT b.id)", "chains"),
        ("MATCH {1..4} WHERE a.id = 1 RETURN DISTINCT b.name", "chains"),
        ("MATCH {1..4} WHERE b.id = 1 RETURN DISTINCT a.name", "chains"),
        ("MATCH (a:Person) WHERE a.id = 1 MATCH {1..3} RETURN DISTINCT b.id", "chains"),
        ("MATCH {1..5} WHERE a.id = 1 RETURN count(DISTINCT b.id)", "each hop"),
        # From many.
        ("MATCH {1..3} RETURN a.id, count(DISTINCT b.id)", "each hop"),
        ("MATCH {1..3} WHERE a.name = 'p1' RETURN DISTINCT b.id", "each hop"),
        ("MATCH {1..3} WHERE a.id = 1 RETURN min(b.id), max(b.id)", "chains"),
        # Between two nodes given.
        ("MATCH {1..3} WHERE a.id = 1 AND b.id = 2 RETURN count(*)", "chains"),
        ("MATCH p = {2..3} WHERE a.id = 1 AND b.id = 2 RETURN length(p)", "chains"),
        # Asked for more, or not known to be the same.
        ("MATCH {1..4} WHERE a.id = 1 AND b.id = 2 RETURN count(*)", "recursion"),
        ("MATCH p = {1..3} WHERE a.id = 1 AND b.id = 2 RETURN p", "recursion"),
        ("MATCH {1..3} WHERE a.id = 1 RETURN count(b.id)", "recursion"),
        ("MATCH {1..3} WHERE a.id = 1 RETURN b.id", "recursion"),
        ("MATCH {1..3} WHERE a.id = 1 RETURN DISTINCT b.id, rand()", "recursion"),
        ("MATCH {1..3} WHERE a.id = 1 RETURN count(DISTINCT b.id), count(*)", "recursion"),
        ("MATCH p = {1..3} WHERE a.id = 1 RETURN DISTINCT b.id, length(p)", "recursion"),
        ("MATCH p = {1..3} WHERE a.id = 1 AND length(p) > 1 RETURN DISTINCT b.id", "recursion"),
        ("MATCH p = {1..3} WHERE a.id = 1 RETURN DISTINCT *", "recursion"),
        ("MATCH {2..3} WHERE a.id = 1 RETURN DISTINCT b.id", "recursion"),
        ("MATCH {0..3} WHERE a.id = 1 RETURN DISTINCT b.id", "recursion"),
        ("MATCH {} WHERE a.id = 1 RETURN DISTINCT b.id", "recursion"),
        ("MATCH {1..3} WHERE a.id = 1 WITH b RETURN DISTINCT b.id", "recursion"),
        (
            "MATCH {1..3}, (b)-[:KNOWS]->(c:Person) WHERE a.id = 1 RETURN DISTINCT c.id",
            "recursion",
        ),
    ],
)
def test_the_form_a_walk_is_read_in(query, form):
    """Which the hops, the ends' keys and what is asked say."""
    hops = query[query.index("{") + 1 : query.index("}")]
    sql, _ = sql_of(query.replace(f"{{{hops}}}", _walk("KNOWS", "right", hops)))
    assert _form(sql) == form, sql


@pytest.mark.parametrize(("hops", "form"), [("1..3", "chains"), ("1..5", "recursion")])
def test_a_hop_keeps_no_value_a_relationship_computes_its_join_from(hops, form):
    """It may be one an engine tells no two of apart (PostgreSQL's json): a chain tells its ends
    apart by their keys alone."""
    lm = label_map()
    (knows,) = lm.aliases["KNOWS"]
    column = exp.Column(
        this=exp.to_identifier("name", quoted=True), table=exp.Placeholder(this=ALIAS_HOLE)
    )
    computed = dataclasses.replace(knows, via=None, join_source_column="name", source_expr=column)
    lm = CypherLabelMap(
        nodes=lm.nodes, relationships={"KNOWS": computed}, aliases={"KNOWS": [computed]}
    )
    query = f"MATCH {_walk('KNOWS', 'right', hops)} WHERE a.id = 1 RETURN DISTINCT b.id"
    ast, _, _ = cypher_to_sql(parse_cypher(query), lm, {})
    assert _form(ast.sql("duckdb")) == form


def test_a_walk_in_either_direction_keeps_its_trail():
    """Back over the one relationship it came by, it would end where it started."""
    walk = _walk("KNOWS", "none", "1..2")
    sql = sql_of(f"MATCH {walk} WHERE a.id = 4 RETURN DISTINCT b.id")
    assert _form(sql[0]) == "recursion"
    graph = Graph(0, (("KNOWS", 4, 5),), _KNOT.works_at, _KNOT.run_by)
    assert _rows(graph, *sql) == [(5,)]


def test_a_walk_counted_within_an_expression_is_not_the_statements():
    walk = _walk("KNOWS", "right", "1..3").replace("a:Person", "a")
    sql = sql_of(f"MATCH (a:Person) WHERE a.id = 1 RETURN DISTINCT COUNT {{ {walk} }} AS n")
    trails = _ends(_KNOT, "KNOWS", "right", 1, 3, ("Person", "Person"))
    assert _rows(_KNOT, *sql) == [(sum(n for (a, _), n in trails.items() if a == 1),)]


def test_an_optional_walk_gives_no_end_where_there_is_none():
    walk = _walk("KNOWS", "right", "1..3").replace("a:Person", "a")
    query = f"MATCH (a:Person) OPTIONAL MATCH {walk} RETURN a.id, count(DISTINCT b.id)"
    sql = sql_of(query)
    for graph in _graphs():
        pairs = set(_ends(graph, "KNOWS", "right", 1, 3, ("Person", "Person")))
        expected = [(a, sum(p[0] == a for p in pairs)) for a in _IDS["Person"]]
        assert sorted(_rows(graph, *sql)) == expected


def test_a_walk_back_to_its_start_is_a_cycle():
    for query in (
        "MATCH (a:Person)-[:KNOWS*1..3]->(a) RETURN DISTINCT a.id",
        "MATCH (a:Person)-[:KNOWS*1..3]->(a) WHERE a.id = 3 RETURN DISTINCT a.id",
    ):
        sql = sql_of(query)
        for graph in _graphs():
            pairs = _ends(graph, "KNOWS", "right", 1, 3, ("Person", "Person"))
            on_cycle = [(a,) for a, b in pairs if a == b and ("= 3" not in query or a == 3)]
            assert sorted(_rows(graph, *sql)) == sorted(on_cycle)


def test_a_kept_translation_records_its_checks_again():
    """Each check that two relationships are two is one the relationship guard passes over, in a
    translation kept past the check's record too."""
    walk = _walk("KNOWS", "right", "1..3")
    query = f"MATCH {walk} WHERE a.id = 1 AND b.id = 2 RETURN count(*)"
    ast, _, _ = cypher_to_sql(parse_cypher(query), label_map(), {})
    checks = walk_checks.checks_of(ast)
    assert len(checks) == 1 + 3  # of two hops, and of three
    walk_checks._RECORDED.clear()
    walk_checks.recall(checks)
    told_apart = [c for c in ast.find_all(exp.Or) if c.find(exp.NEQ)]
    assert len(told_apart) == 4 and all(walk_checks.compiled(c) for c in told_apart)


_PEOPLE, _LINKS = ("public", "people"), ("public", "links")
_COLUMNS = {"people": ("id", "name"), "links": ("from_id", "to_id", "kind")}
#: What a source that holds each link to its two people by foreign keys says of its tables.
_KNOWN = {
    _PEOPLE: TableValues({}, {}),
    _LINKS: TableValues(
        {},
        {},
        references=tuple(Reference(_PEOPLE, ((end, "id"),)) for end in ("from_id", "to_id")),
    ),
}


def _as_sent(sql: str) -> exp.Expr:
    """``sql`` as its source is sent it: each table as governance reads it, and those of nodes read
    for their key alone left out."""
    tree = sqlglot.parse_one(sql, read="postgres")
    for table in [t for t in tree.find_all(exp.Table) if t.db]:
        columns = [exp.column(exp.to_identifier(c, quoted=True)) for c in _COLUMNS[table.name]]
        for column in columns:
            column.set("table", exp.to_identifier("_source"))
        read = exp.select(*columns).from_(f"public.{table.name} AS _source")
        table.replace(exp.alias_(exp.Subquery(this=read), table.alias, table=True))
    return without_key_only_nodes(tree, _KNOWN)


@pytest.mark.parametrize(
    ("hops", "kept", "people"),
    [
        ("1..3", "WHERE a.id = 1 RETURN count(DISTINCT b.id)", 0),
        ("1..3", "WHERE a.id = 1 AND b.id = 2 RETURN count(b.id)", 0),
        # An end more of is read of.
        ("1..3", "WHERE a.id = 1 RETURN DISTINCT b.name", 1),
        # The start, and that of the first hop, which the walk reads of the people themselves.
        ("1..5", "WHERE a.id = 1 RETURN count(DISTINCT b.id)", 2),
    ],
)
def test_the_nodes_a_walk_passes_are_left_unread(hops, kept, people):
    """Each hop reads its tables where it joins them, so a node that a foreign key says is there is
    known to be read for its key alone; and so is an end the walk gives by such a key."""
    sql, _ = sql_of(f"MATCH {_walk('KNOWS', 'right', hops)} {kept}", target="postgres")
    read = Counter(t.name for t in _as_sent(sql).find_all(exp.Table) if t.db)
    assert read["people"] == people, sql
    assert read["links"] == (5 if hops == "1..5" else 1 + 2 + 3)
