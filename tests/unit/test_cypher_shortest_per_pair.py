# Copyright (c) 2026 Kenneth Stott
# Canary: 8cc84b98-b162-4574-8995-e03cd445de24
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-603, REQ-348, issue 448: the recursive walk chooses the shortest path of each pair of ends,
not of the whole statement, and a statement's own ORDER BY and LIMIT apply to what it chose.

These are the searches shortest_by_length leaves to the walk: neither end narrowed, no hop limit,
or a condition on the path. Each answer is held to the shortest paths worked out from the graph
itself (shortest_path_graphs), over generated graphs."""

# Requirements: REQ-603, REQ-348

import dataclasses
import functools
import itertools
from collections import Counter
from collections.abc import Callable

import duckdb
import pytest

from tests.unit.shortest_path_graphs import PEOPLE, Graph, Path, answered, generated, sql_of

pytestmark = pytest.mark.unit

_ARROWS = {"right": ("-", "->"), "left": ("<-", "-"), "none": ("-", "-")}
_FUNCTIONS = ("shortestPath", "allShortestPaths")
_EVERYONE = range(1, PEOPLE + 1)


def _query(function: str, rel: str, direction: str, where: str = "") -> str:
    left, right = _ARROWS[direction]
    return (
        f"MATCH p = {function}((a:Person){left}[{rel}]{right}(b:Person)) "
        f"{where} RETURN a.id, b.id, length(p), p"
    )


@functools.cache
def _worlds() -> list[tuple[Graph, duckdb.DuckDBPyConnection]]:
    return [(graph, graph.tables()) for graph in map(generated, range(4))]


@functools.cache
def _worlds_of_single_links() -> list[tuple[Graph, duckdb.DuckDBPyConnection]]:
    """The same graphs with no two links of one type from one person to the same other: a walk
    takes such a pair for one relationship, and has no path that takes both."""
    single = [
        dataclasses.replace(graph, links=tuple(dict.fromkeys(graph.links)))
        for graph, _ in _worlds()
    ]
    return [(graph, graph.tables()) for graph in single]


def _hold(
    function: str, query: str, pairs: list, right_of: Callable, worlds: Callable = _worlds
) -> None:
    sql, _ = sql_of(query)
    assert "RECURSIVE" in sql, sql
    for graph, con in worlds():
        got = answered(con, query, sql=sql)
        for pair in pairs:
            right = right_of(graph, *pair)
            mine = got.pop(pair, Counter())
            if function == "allShortestPaths":
                assert mine == right, (graph.seed, pair, query)
            else:
                assert sum(mine.values()) == min(1, len(right)), (graph.seed, pair, query)
                assert set(mine) <= set(right), (graph.seed, pair, query)
        assert not got, (graph.seed, query)


@pytest.mark.parametrize("function", _FUNCTIONS)
@pytest.mark.parametrize(
    ("types", "hops", "direction"),
    [
        (("KNOWS",), 4, "right"),
        (("KNOWS", "LIKES"), 3, "left"),
        (("KNOWS", "LIKES"), 3, "none"),
        ((), 3, "right"),
        ((), 2, "none"),
    ],
    ids=str,
)
def test_every_pair_has_its_own_shortest_paths(
    function: str, types: tuple[str, ...], hops: int, direction: str
) -> None:
    named = ":" + "|".join(types) if types else ""
    _hold(
        function,
        _query(function, f"{named}*..{hops}", direction),
        list(itertools.product(_EVERYONE, _EVERYONE)),
        lambda graph, a, b: graph.shortest(a, b, types, direction, hops),
    )


@pytest.mark.parametrize("function", _FUNCTIONS)
@pytest.mark.parametrize("direction", ["right", "left"])
def test_a_search_with_no_hop_limit_has_them_too(function: str, direction: str) -> None:
    _hold(
        function,
        _query(function, ":LIKES*", direction, "WHERE a.id IN [1, 2, 3, 4]"),
        list(itertools.product(range(1, 5), _EVERYONE)),
        lambda graph, a, b: graph.shortest(a, b, ("LIKES",), direction, PEOPLE),
    )


_CONDITIONS: dict[str, Callable[[Path], bool]] = {
    "length(p) >= 2": lambda p: len(p[1]) >= 2,
    "size(relationships(p)) = 3": lambda p: len(p[1]) == 3,
    "size([n IN nodes(p) WHERE n.id = 5]) = 0": lambda p: all(i != 5 for _, i in p[0]),
    "length(p) > a.id": lambda p: len(p[1]) > p[0][0][1],
    "length(p) < b.id AND length(p) > 1": lambda p: 1 < len(p[1]) < p[0][-1][1],
}


@pytest.mark.parametrize("function", _FUNCTIONS)
@pytest.mark.parametrize("condition", _CONDITIONS)
@pytest.mark.parametrize("ends", ["a.id IN [1, 2, 3] AND b.id IN [3, 4, 5, 6]", "a.id IN [1, 2]"])
def test_a_condition_on_the_path_is_met_before_the_shortest_is_chosen(
    function: str, condition: str, ends: str
) -> None:
    starts = (1, 2, 3) if "b.id IN" in ends else (1, 2)
    targets = (3, 4, 5, 6) if "b.id IN" in ends else _EVERYONE
    _hold(
        function,
        _query(function, "*..4", "right", f"WHERE {ends} AND {condition}"),
        list(itertools.product(starts, targets)),
        lambda graph, a, b: graph.shortest_kept(a, b, (), "right", 4, _CONDITIONS[condition]),
        _worlds_of_single_links,
    )


def test_an_order_and_a_limit_of_the_statement_apply_after_the_choice() -> None:
    query = _query("shortestPath", "*..3", "right")
    for graph, con in _worlds():
        every = answered(con, query)
        ordered = f"{query} ORDER BY a.id DESC, b.id DESC LIMIT 5"
        sql, _ = sql_of(ordered)
        rows = [row[:3] for row in con.execute(sql).fetchall()]
        chosen = [(a, b, len(kinds)) for (a, b), paths in every.items() for _, kinds in paths]
        assert rows == sorted(chosen, reverse=True)[:5], graph.seed


def test_issue_448() -> None:
    graph = Graph(
        0, (("KNOWS", 1, 2), ("KNOWS", 1, 3), ("KNOWS", 3, 2)), dict.fromkeys((1, 2, 3)), {1: None}
    )
    con = graph.tables()
    for function, limit in itertools.product(_FUNCTIONS, ("", " LIMIT 10")):
        query = _query(function, ":KNOWS*..3", "right") + limit
        assert {
            pair: [len(k) for _, k in paths] for pair, paths in answered(con, query).items()
        } == {
            (1, 2): [1],
            (1, 3): [1],
            (3, 2): [1],
        }, query


def test_an_optional_search_keeps_the_pairs_it_finds_nothing_for() -> None:
    query = (
        "MATCH (a:Person), (b:Person) WHERE a.id < 4 "
        "OPTIONAL MATCH p = shortestPath((a)-[:KNOWS|LIKES*..3]->(b)) RETURN a.id, b.id, length(p)"
    )
    sql, _ = sql_of(query)
    for graph, con in _worlds():
        rows = con.execute(sql).fetchall()
        assert len(rows) == 3 * PEOPLE, graph.seed
        for a, b, hops in rows:
            right = graph.shortest(a, b, ("KNOWS", "LIKES"), "right", 3)
            assert hops == (len(next(iter(right))[1]) if right else None), (graph.seed, a, b)


def test_every_path_is_not_a_search_for_the_shortest() -> None:
    query = "MATCH p = (a:Person)-[:KNOWS*..3]->(b:Person) RETURN a.id, b.id, length(p), p"
    assert "ROW_NUMBER" not in sql_of(query)[0].upper()


@pytest.mark.parametrize("function", _FUNCTIONS)
@pytest.mark.parametrize(
    ("pattern", "starts"),
    [
        ("(a:Person {id: 1})-[*..3]->(:Person)", (1,)),
        ("(:Person {id: 1})-[*..3]->(b:Person)", (1,)),
        ("(:Person)-[*..3]->(b:Person)", _EVERYONE),
        ("(:Person)-[*..3]->(:Person)", _EVERYONE),
    ],
)
def test_an_end_with_no_name_is_searched_from_as_one_with_a_name(
    function: str, pattern: str, starts: tuple[int, ...]
) -> None:
    sql, _ = sql_of(f"MATCH p = {function}({pattern}) RETURN length(p), size(nodes(p))")
    for graph, con in _worlds():
        lengths = Counter()
        for a, b in itertools.product(starts, _EVERYONE):
            right = graph.shortest(a, b, (), "right", 3)
            hops = [len(kinds) for _, kinds in right.elements()]
            lengths.update(hops if function == "allShortestPaths" else hops[:1])
        rows = con.execute(sql).fetchall()
        assert Counter(n for n, _ in rows) == lengths, graph.seed
        assert all(nodes == n + 1 for n, nodes in rows), graph.seed


@pytest.mark.parametrize("function", _FUNCTIONS)
def test_a_condition_on_the_path_and_another_variable_is_refused_by_name(function: str) -> None:
    from provisa.gql.translator_types import CypherTranslateError

    query = (
        f"MATCH (c:Company) MATCH p = {function}((a:Person)-[*..3]->(b:Person)) "
        "WHERE length(p) > c.id RETURN a.id, b.id, length(p), p"
    )
    with pytest.raises(CypherTranslateError, match="reads c: it may read the path"):
        sql_of(query)
