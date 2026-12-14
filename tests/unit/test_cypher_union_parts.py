# Copyright (c) 2026 Kenneth Stott
# Canary: be03472b-c57c-4d06-ac32-24ef2848c550
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Each part of a Cypher UNION orders, skips and limits its own rows before the parts are put
together (openCypher), by keys that read its own variables, with its own parameters. Each
statement is compiled as a Cypher read is and run on DuckDB."""

# Requirements: REQ-345, REQ-347

from __future__ import annotations

from collections import Counter

import pytest
import sqlglot

from provisa.cypher.parser import CypherParseError, parse_cypher
from provisa.gql.assembler import assemble_rows, take_overrun
from provisa.gql.expr_ast import Parameter
from provisa.gql.graph_rewriter import apply_graph_rewrites
from provisa.gql.translator import cypher_to_sql
from tests.unit.test_cypher_hops_of_one_type import _label_map, con  # noqa: F401
from tests.unit.test_cypher_unbounded_paths import _TRIANGLE, _run

PAPERS = "MATCH (p:Papers) RETURN p.id AS id"  # 10, 11, 12, 13, of venues 1, 1, 3 and none
VENUES = "MATCH (v:Venues) RETURN v.id AS id"  # 1 x, 2 y, 3 z

#: A part's rows chosen by its own modifiers, and the ids they leave.
PARTS = [
    (f"{PAPERS} ORDER BY p.id DESC LIMIT 2", [13, 12]),
    (f"{PAPERS} ORDER BY id DESC SKIP 1 LIMIT 1", [12]),
    (f"{PAPERS} ORDER BY p.a, p.id DESC LIMIT 3", [11, 10, 12]),
    (f"{PAPERS} ORDER BY p.id DESC SKIP 3", [10]),
    (f"{VENUES} ORDER BY v.name DESC LIMIT 1", [3]),
    (f"{VENUES} ORDER BY v.name DESC", [3, 2, 1]),
    ("MATCH (p:Papers) RETURN DISTINCT p.a AS id ORDER BY id DESC SKIP 1 LIMIT 1", [3]),
    (
        "MATCH (p:Papers) WITH p ORDER BY p.id DESC LIMIT 3 RETURN p.id AS id ORDER BY p.id LIMIT 1",
        [11],
    ),
    ("MATCH (p:Papers)-[:MOVES]->(v:Venues) RETURN p.id AS id ORDER BY v.name DESC LIMIT 1", [12]),
]


def _answer(db, query: str, params: dict | None = None) -> list[tuple]:
    label_map = _label_map(("a",))
    tree, names, graph_vars = cypher_to_sql(parse_cypher(query), label_map, params or {})
    sql = apply_graph_rewrites(tree, graph_vars, label_map).sql(dialect="postgres")
    cur = db.execute(
        sqlglot.transpile(sql, read="postgres", write="duckdb")[0],
        [(params or {})[name] for name in names],
    )
    columns = [d[0] for d in cur.description]
    rows = [dict(zip(columns, r)) for r in cur.fetchall()]
    return [tuple(r.values()) for r in assemble_rows(rows, graph_vars)]


@pytest.mark.parametrize(("part", "ids"), PARTS)
def test_a_parts_modifiers_choose_its_own_rows_in_any_place(con, part, ids):  # noqa: F811
    chosen = Counter((i,) for i in ids)
    papers, venues = Counter([(10,), (11,), (12,), (13,)]), Counter([(1,), (2,), (3,)])
    assert _answer(con, part) == [(i,) for i in ids]
    union = " UNION ALL "
    assert Counter(_answer(con, union.join([part, VENUES]))) == chosen + venues
    assert Counter(_answer(con, union.join([PAPERS, part, VENUES]))) == papers + chosen + venues
    assert Counter(_answer(con, union.join([PAPERS, part]))) == papers + chosen


@pytest.mark.parametrize(("part", "ids"), PARTS)
def test_union_keeps_one_of_each_row_its_parts_chose(con, part, ids):  # noqa: F811
    got = _answer(con, " UNION ".join([part, f"{VENUES} ORDER BY v.id LIMIT 2", part]))
    assert sorted(got) == sorted({(i,) for i in [*ids, 1, 2]})


def test_every_part_has_modifiers_of_its_own(con):  # noqa: F811
    got = _answer(
        con,
        f"{PAPERS} ORDER BY p.id DESC LIMIT 1 UNION ALL {VENUES} ORDER BY v.name DESC SKIP 1 "
        f"LIMIT 1 UNION ALL {PAPERS} ORDER BY p.id SKIP 1 LIMIT 2",
    )
    assert got == [(13,), (2,), (11,), (12,)]


def test_a_part_that_returns_a_node_is_ordered_by_its_property(con):  # noqa: F811
    got = _answer(
        con,
        "MATCH (n:Venues) RETURN n ORDER BY n.name DESC LIMIT 1 "
        "UNION ALL MATCH (n:Venues) RETURN n ORDER BY n.name LIMIT 1",
    )
    assert [n.properties["name"] for (n,) in got] == ["z", "x"]


def test_each_part_reads_its_own_parameters(con):  # noqa: F811
    query = (
        "MATCH (p:Papers) WHERE p.id > $low RETURN p.id AS id ORDER BY p.id DESC LIMIT 2 "
        "UNION ALL MATCH (v:Venues) WHERE v.id < $high RETURN v.id AS id ORDER BY v.id DESC "
        "LIMIT 1 UNION ALL MATCH (v:Venues) WHERE v.name = $name AND v.id < $high "
        "RETURN v.id AS id ORDER BY v.id LIMIT $one"
    )
    params = {"low": 10, "high": 3, "one": 1, "name": "x"}
    assert _answer(con, query, params) == [(13,), (12,), (2,), (1,)]


@pytest.mark.parametrize("union", ["UNION ALL", "UNION"])
def test_every_part_counts_its_rows_by_parameters_of_its_own(con, union):  # noqa: F811
    parts = [
        f"{PAPERS} ORDER BY p.id DESC SKIP $s1 LIMIT $l1",
        f"{VENUES} ORDER BY v.id SKIP $s2 LIMIT $l2",
        f"{PAPERS} ORDER BY p.id SKIP $s3 LIMIT $l3",
    ]
    params = {"s1": 1, "l1": 2, "s2": 2, "l2": 1, "s3": 0, "l3": 1}
    got = _answer(con, f" {union} ".join(parts), params)
    assert sorted(got) == [(3,), (10,), (11,), (12,)]


@pytest.mark.parametrize(
    ("modifier", "ids"),
    [
        ("SKIP $n", [12, 13]),
        ("LIMIT $n", [10, 11]),
        ("SKIP 1 LIMIT $n", [11, 12]),
        ("SKIP $n LIMIT 1", [12]),
        ("LIMIT toInteger(ceil(1.7))", [10, 11]),
        ("SKIP toInteger(2.5)", [12, 13]),
    ],
)
@pytest.mark.parametrize("union", ["UNION ALL", "union"])
def test_an_expression_count_ends_at_the_union(con, modifier, ids, union):  # noqa: F811
    params = {"n": 2} if "$n" in modifier else {}
    got = _answer(con, f"{PAPERS} ORDER BY p.id {modifier} {union} {VENUES}", params)
    assert sorted(got) == sorted((i,) for i in [*ids, 1, 2, 3])


def test_a_subquerys_expression_count_ends_at_its_union():
    body = f"{PAPERS} LIMIT $n UNION {VENUES} SKIP $n"
    (call,) = parse_cypher(f"CALL {{ {body} }} RETURN id").call_subqueries
    ((second, is_all),) = call.body.union_parts
    assert (call.body.limit, second.skip, is_all) == (Parameter("n"), Parameter("n"), False)


def test_a_where_without_a_return_is_refused_at_the_union():
    with pytest.raises(CypherParseError, match="^Missing RETURN clause$"):
        parse_cypher(f"MATCH (p:Papers) WHERE p.id > 1 UNION {VENUES}")


@pytest.mark.parametrize("where", ["p.union = 1", "p:Union", "p.a = 1 AND p.union IS NULL"])
def test_a_property_or_label_named_union_does_not_end_a_where(where):
    (match,) = parse_cypher(f"MATCH (p:Papers) WHERE {where} RETURN p.id AS id").pipeline
    (spaced,) = parse_cypher(
        f"MATCH (p:Papers) WHERE {where.replace('union', 'onion').replace('Union', 'Onion')} "
        "RETURN p.id AS id"
    ).pipeline
    assert repr(match).replace("union", "onion").replace("Union", "Onion") == repr(spaced)


@pytest.mark.parametrize("last", [False, True])
def test_a_shortest_path_is_chosen_within_its_own_part(last):
    shortest = (
        "MATCH p = shortestPath((a:Person {name: 'p1'})-[:KNOWS*]->(b:Person {name: 'p3'})) "
        "RETURN b.name AS name"
    )
    parts = [shortest, "MATCH (a:Person) RETURN a.name AS name"]
    rows = take_overrun(_run(_TRIANGLE, " UNION ALL ".join(parts[::-1] if last else parts)))
    assert sorted(r["name"] for r in rows) == ["p1", "p2", "p3", "p3"]


def test_translating_a_statement_leaves_its_modifiers():
    statement = parse_cypher(f"{PAPERS} ORDER BY p.id DESC LIMIT 2 UNION ALL {VENUES}")
    label_map = _label_map(("a",))
    first, second = (cypher_to_sql(statement, label_map, {})[0].sql() for _ in range(2))
    assert first == second
