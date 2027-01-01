# Copyright (c) 2026 Kenneth Stott
# Canary: 9b9fca17-b590-4cee-8b74-bd1eb8db6909
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-603, REQ-348: a shortestPath or allShortestPaths with a hop limit is searched one length at
a time from its two ends, and answers the shortest paths of each pair of ends (issue 448).

Each answer is held to the shortest paths worked out from the graph itself
(shortest_path_graphs), over generated graphs.
"""

# Requirements: REQ-603, REQ-348

import functools
import itertools
import json
import re
import time
from collections import Counter

import duckdb
import pytest
import sqlglot

from provisa.gql import shortest_by_length
from tests.unit.shortest_path_graphs import (
    PEOPLE,
    Graph,
    answered,
    generated,
    label_map,
    sql_of,
)

pytestmark = pytest.mark.unit

_ARROWS = {"right": ("-", "->"), "left": ("<-", "-"), "none": ("-", "-")}
_ENDS = {
    "both": "WHERE a.id IN [1, 2, 3, 4] AND b.id IN [3, 4, 5, 6, 7]",
    "one pair": "WHERE a.id = 2 AND b.id = 5",
    "start": "WHERE a.id IN [1, 5]",
    "end": "WHERE b.id = 4",
}
_KEPT = {
    "both": (range(1, 5), range(3, 8)),
    "one pair": ((2,), (5,)),
    "start": ((1, 5), range(1, PEOPLE + 1)),
    "end": (range(1, PEOPLE + 1), (4,)),
}


def _query(function: str, types: tuple[str, ...], direction: str, hops: int, ends: str) -> str:
    left, right = _ARROWS[direction]
    named = ":" + "|".join(types) if types else ""
    return (
        f"MATCH p = {function}((a:Person){left}[{named}*..{hops}]{right}(b:Person)) "
        f"{_ENDS[ends]} RETURN a.id, b.id, length(p), p"
    )


@functools.cache
def _worlds() -> list[tuple[Graph, duckdb.DuckDBPyConnection]]:
    return [(graph, graph.tables()) for graph in map(generated, range(8))]


@pytest.mark.parametrize(
    ("types", "hops"),
    [(("KNOWS",), 4), (("KNOWS", "LIKES"), 1), (("KNOWS", "LIKES"), 3), ((), 2), ((), 5)],
    ids=str,
)
@pytest.mark.parametrize("ends", _ENDS)
@pytest.mark.parametrize("direction", _ARROWS)
@pytest.mark.parametrize("function", ["shortestPath", "allShortestPaths"])
def test_each_pair_of_ends_has_its_own_shortest_paths(
    function: str, direction: str, ends: str, types: tuple[str, ...], hops: int
) -> None:
    query = _query(function, types, direction, hops, ends)
    sql, _ = sql_of(query)
    assert "RECURSIVE" not in sql
    for graph, con in _worlds():
        got = answered(con, query, sql=sql)
        for pair in itertools.product(*_KEPT[ends]):
            right = graph.shortest(*pair, types, direction, hops)
            mine = got.pop(pair, Counter())
            if function == "allShortestPaths":
                assert mine == right, (graph.seed, pair, query)
            else:
                # Any one of them.
                assert sum(mine.values()) == min(1, len(right)), (graph.seed, pair, query)
                assert set(mine) <= set(right), (graph.seed, pair, query)
        assert not got, (graph.seed, query)


def test_a_limit_of_the_statement_does_not_let_a_longer_path_in() -> None:
    for seed in range(4):
        graph = generated(seed)
        query = _query("shortestPath", (), "none", 4, "both") + " LIMIT 100"
        got = answered(graph.tables(), query)
        for pair, paths in got.items():
            assert sum(paths.values()) == 1
            assert set(paths) <= set(graph.shortest(*pair, (), "none", 4)), (seed, pair)


@pytest.mark.parametrize(
    "query",
    [
        "MATCH p = shortestPath((a:Person {id: $id})-[*..4]->(b:Person {id: $other}))",
        "MATCH (a:Person {id: $id}), (b:Person {id: $other}) "
        "MATCH p = shortestPath((a)-[*..4]->(b))",
        "MATCH (a:Person {id: $id}) MATCH (b:Person {id: $other}) "
        "MATCH p = shortestPath((a)-[*..4]->(b))",
    ],
)
def test_both_ends_narrow_the_search_however_they_are_written(query: str) -> None:
    query += " RETURN a.id, b.id, length(p), p"
    params = {"id": 1, "other": 2}
    sql, order = sql_of(query, params)
    assert "RECURSIVE" not in sql, sql
    # Each end is one node of the table, read by its key where its side of the search starts.
    for side in ("_near_t_", "_far_t_"):
        seed = sql.split(f"{side}0 AS (")[1].split(f"{side}1")[0]
        assert re.search(r'WHERE _seed\."id" = \$\d\)', seed), seed
    for graph, con in _worlds():
        for start, end in itertools.permutations(range(1, 6), 2):
            values = [{1: start, 2: end}[v] for v in order]
            got = answered(con, query, sql=sql, values=values)
            right = graph.shortest(start, end, (), "right", 4)
            mine = got.get((start, end), {})
            assert len(mine) == min(1, len(right)) and set(mine) <= set(right), (
                graph.seed,
                start,
                end,
            )


def test_an_optional_search_that_finds_nothing_keeps_its_row() -> None:
    graph = generated(0)
    con = graph.tables()
    query = (
        "MATCH (a:Person {id: $id}), (b:Person {id: $other}) "
        "OPTIONAL MATCH p = shortestPath((a)-[:KNOWS*..4]->(b)) RETURN a.id, b.id, p"
    )
    for start, end in itertools.permutations(range(1, PEOPLE + 1), 2):
        sql, values = sql_of(query, {"id": start, "other": end})
        rows = con.execute(sql, values).fetchall()
        assert [r[:2] for r in rows] == [(start, end)]
        assert (rows[0][2] is not None) == bool(graph.shortest(start, end, ("KNOWS",), "right", 4))


def test_a_condition_on_the_path_or_no_hop_limit_keeps_the_recursive_walk() -> None:
    """Choosing the shortest and then filtering it would lose the longer path the condition keeps."""
    ends = "WHERE a.id = 1 AND b.id = 2"
    for query in (
        f"MATCH p = shortestPath((a:Person)-[*..4]->(b:Person)) {ends} AND length(p) > 1 RETURN p",
        f"MATCH p = shortestPath((a:Person)-[*]->(b:Person)) {ends} RETURN p",
        f"MATCH p = shortestPath((a:Person)-[r*..4]->(b:Person)) {ends} AND size(r) > 1 RETURN p",
    ):
        assert "RECURSIVE" in sql_of(query)[0], query


def test_the_nodes_and_relationships_of_the_path_are_read_from_it() -> None:
    graph = generated(1)
    con = graph.tables()
    query = _query("shortestPath", (), "left", 4, "both")
    listed = query.replace("length(p), p", "nodes(p), relationships(p)")
    sql, values = sql_of(listed)
    got = con.execute(sql, values).fetchall()
    assert len(got) == len(answered(con, query)) > 0
    assert all(len(nodes) == len(rels) + 1 for *_, nodes, rels in got)


@pytest.mark.parametrize("function", ["shortestPath", "allShortestPaths"])
@pytest.mark.parametrize("ends", _ENDS)
@pytest.mark.parametrize("direction", _ARROWS)
def test_the_relationship_guard_admits_it(function: str, direction: str, ends: str) -> None:
    from provisa.compiler import join_guard
    from provisa.cypher.parser import parse_cypher
    from provisa.gql.graph_rewriter import apply_graph_rewrites
    from provisa.gql.translator import cypher_to_sql

    lm = label_map()
    query = _query(function, (), direction, 4, ends)
    ast, _, graph_vars = cypher_to_sql(parse_cypher(query), lm, {})
    ids = {"people": 1, "companies": 2, "links": 3}
    way = {(1, 3, "id", "from_id"), (1, 3, "id", "to_id"), (1, 2, "company_id", "id")}
    way |= {(2, 1, "head_id", "id")}
    columns = {
        1: ["id", "name", "company_id"],
        2: ["id", "name", "head_id"],
        3: ["id", "from_id", "to_id", "kind", "since"],
    }

    def outside(registered: set) -> list:
        return join_guard.unrelated_tables(
            apply_graph_rewrites(ast.copy(), graph_vars, lm),
            resolve_table_id=lambda table: ids.get(table.name),
            columns_of=columns.get,
            registered=registered | {(b, a, y, x) for a, b, x, y in registered},
            exempt_table=lambda _id: False,
            same_remote_source=lambda _a, _b: False,
            primary_keys={i: frozenset({"id"}) for i in ids.values()},
        )

    assert outside(way) == []
    # The hops are still checked: one whose relationship is not registered is refused.
    assert outside(way - {(2, 1, "head_id", "id")}) != []


@pytest.mark.parametrize("ends", _ENDS)
@pytest.mark.parametrize("direction", _ARROWS)
def test_a_role_s_row_rule_and_mask_hold_for_everyone_on_the_way(direction: str, ends: str) -> None:
    """A person the role may not see is on no path it is answered, and a masked name is masked on
    each person of one: the search is that of the graph without the people hidden."""
    from provisa.compiler.stage2 import GovernanceContext, apply_governance
    from provisa.cypher.parser import parse_cypher
    from provisa.gql.graph_rewriter import apply_graph_rewrites
    from provisa.gql.translator import cypher_to_sql
    from provisa.security.masking import MaskingRule, MaskType
    from provisa.transpiler.transpile import transpile

    hidden = 6
    columns = {
        1: [("id", "integer"), ("name", "varchar"), ("company_id", "integer")],
        2: [("id", "integer"), ("name", "varchar"), ("head_id", "integer")],
        3: [(c, "integer") for c in ("id", "from_id", "to_id", "since")] + [("kind", "varchar")],
    }
    names = {"people": 1, "companies": 2, "links": 3}
    gov = GovernanceContext(
        rls_rules={1: f"id <> {hidden}"},
        masking_rules={
            (1, "name"): (MaskingRule(mask_type=MaskType.constant, value="***"), "varchar")
        },
        visible_columns=dict.fromkeys(columns),
        table_map={
            f"{prefix}{n}": i for n, i in names.items() for prefix in ("", "public.", "cat.public.")
        },
        all_columns=columns,
    )
    lm = label_map()
    query = _query("allShortestPaths", (), direction, 4, ends)
    ast, _, graph_vars = cypher_to_sql(parse_cypher(query), lm, {})
    written = apply_graph_rewrites(ast, graph_vars, lm).sql(dialect="postgres")
    governed = apply_governance(sqlglot.parse_one(written, read="postgres"), gov)
    sql = transpile(governed, "duckdb", generated=True)
    met = 0
    for graph, con in _worlds():
        got = answered(con, query, sql=sql)
        seen = graph.without(hidden)
        for pair in itertools.product(*_KEPT[ends]):
            right = Counter() if hidden in pair else seen.shortest(*pair, (), direction, 4)
            assert got.pop(pair, Counter()) == right, (graph.seed, pair)
        assert not got
        for *_, path in con.execute(sql).fetchall():
            people = [n for n in json.loads(path)["nodes"] if n["label"] == "Person"]
            assert {n["properties"]["name"] for n in people} == {"***"}
            met += len(people)
    assert met


@pytest.mark.parametrize("function", ["shortestPath", "allShortestPaths"])
@pytest.mark.parametrize("kinds", [":KNOWS", ""])
@pytest.mark.parametrize("ends", ["a.id = 2", "a.id = 2 AND b.id = 5"])
@pytest.mark.parametrize("most", [100, 400, 5000])
def test_a_search_too_long_to_write_is_told_before_any_of_it_is_written(
    monkeypatch, function, kinds, ends, most
):
    """A statement compiles while other requests wait: a high hop limit is the recursive walk's at
    once, not a search of thousands of steps written and thrown away."""

    def written(*_args: object) -> None:
        raise AssertionError("a step was written")

    monkeypatch.setattr(shortest_by_length._Search, "walk", written)
    query = f"MATCH p = {function}((a:Person)-[{kinds}*..{most}]->(b:Person)) WHERE {ends} RETURN p"
    started = time.perf_counter()
    sql, _ = sql_of(query)
    assert time.perf_counter() - started < 5
    assert "RECURSIVE" in sql and "_near_t" not in sql


@pytest.mark.parametrize("kinds", [":KNOWS", ""])
@pytest.mark.parametrize("ends", ["a.id = 2", "a.id = 2 AND b.id = 5"])
def test_ten_hops_are_searched_by_length(kinds, ends):
    query = f"MATCH p = shortestPath((a:Person)-[{kinds}*..10]->(b:Person)) WHERE {ends} RETURN p"
    assert "RECURSIVE" not in sql_of(query)[0]


@pytest.mark.parametrize("second", ["(b)-[:KNOWS*..4]->(c:Person)", "(b)-[:KNOWS*]->(c:Person)"])
def test_the_length_of_each_of_two_paths_is_its_own(second):
    """1 -> 2 -> 3 -> 4: each path's length is counted by its own search or walk."""
    links = tuple(("KNOWS", n, n + 1) for n in (1, 2, 3))
    con = Graph(0, links, dict.fromkeys(range(1, 5)), {1: None}).tables()
    sql, values = sql_of(
        "MATCH p = shortestPath((a:Person {id: 1})-[:KNOWS*..4]->(b:Person)) "
        f"MATCH q = shortestPath({second}) RETURN b.id, c.id, length(p), length(q)"
    )
    rows = [row[:4] for row in con.execute(sql, values).fetchall()]
    assert sorted(rows) == [(2, 3, 1, 1), (2, 4, 1, 2), (3, 4, 2, 1)]
