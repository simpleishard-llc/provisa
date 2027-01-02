# Copyright (c) 2027 Kenneth Stott
# Canary: 9c4f3ea9-de52-4bed-a056-c87a025a1c7b
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""One relationship is taken once in a whole MATCH (openCypher): by a walk and by the patterns beside
it too, each statement held to a search of generated graphs in memory."""

# Requirements: REQ-348

from __future__ import annotations

import dataclasses
import re
from collections import Counter
from collections.abc import Iterator
from typing import NamedTuple

import pytest

from provisa.gql.label_map import CypherLabelMap
from tests.unit import shortest_path_graphs
from tests.unit.shortest_path_graphs import COMPANIES, PEOPLE, Graph, Link, generated, sql_of

pytestmark = pytest.mark.unit

_SEEDS = range(5)
_Node = tuple[str, int]


class P(NamedTuple):
    """One pattern of a MATCH: its two nodes, each a name and a label ("" for any), the types of
    its relationships ("" for any), which way the arrow points, and its hops (None: one)."""

    left: tuple[str, str]
    kinds: str
    way: str
    hops: tuple[int, int] | None
    right: tuple[str, str]

    def written(self, held: set[str]) -> str:
        def node(name: str, label: str) -> str:
            return f"({name})" if name in held or not label else f"({name}:{label})"

        before, after = {"right": ("-", "->"), "left": ("<-", "-"), "none": ("-", "-")}[self.way]
        typed = f":{self.kinds}" if self.kinds else ""
        ranged = f"*{self.hops[0]}..{self.hops[1]}" if self.hops else ""
        first = node(*self.left)
        held.add(self.left[0])
        return f"{first}{before}[{typed}{ranged}]{after}{node(*self.right)}"


def _text(patterns: list[P]) -> str:
    held: set[str] = set()
    parts = []
    for p in patterns:
        parts.append(p.written(held))
        held.add(p.right[0])
    return ", ".join(parts)


def _matches(
    graph: Graph, patterns: list[P], held: dict[str, _Node] | None = None
) -> Counter[tuple]:
    """The nodes ``patterns``, of one MATCH, bind in each match, by name: no relationship is taken
    by two of them, or twice by one. ``held``: the nodes the statement holds already."""
    every = [("Person", i) for i in range(1, PEOPLE + 1)]
    every += [("Company", i) for i in range(1, COMPANIES + 1)]

    def steps(at: _Node, kinds: str, way: str) -> Iterator[tuple[Link, _Node]]:
        for link in graph.relationships():
            kind, start, end = link
            if kinds and kind not in kinds.split("|"):
                continue
            if way != "left" and start == at:
                yield link, end
            if way != "right" and end == at and not (way == "none" and start == end):
                yield link, start

    def bound(  # every match of the patterns left, from the nodes held
        rest: list[P], held: dict[str, _Node], taken: frozenset[Link]
    ) -> Iterator[dict[str, _Node]]:
        if not rest:
            yield held
            return
        p = rest[0]
        (left, left_label), (right, right_label) = p.left, p.right
        least, most = p.hops or (1, 1)

        def onward(
            at: _Node, hops: int, used: frozenset[Link]
        ) -> Iterator[tuple[_Node, frozenset]]:
            if hops >= least:
                yield at, used
            if hops < most:
                for link, to in steps(at, p.kinds, p.way):
                    if link not in used:
                        yield from onward(to, hops + 1, used | {link})

        for start in [held[left]] if left in held else every:
            if left_label and start[0] != left_label:
                continue
            at_start = {**held, left: start}
            for end, used in onward(start, 0, taken):
                if (right_label and end[0] != right_label) or at_start.get(right, end) != end:
                    continue
                yield from bound(rest[1:], {**at_start, right: end}, used)

    names = sorted({n for p in patterns for n in (p.left[0], p.right[0])})
    return Counter(tuple(m[n][1] for n in names) for m in bound(patterns, held or {}, frozenset()))


def _names(patterns: list[P]) -> str:
    return ", ".join(
        f"{n}.id" for n in sorted({n for p in patterns for n in (p.left[0], p.right[0])})
    )


A, B, C, D = ("a", "Person"), ("b", "Person"), ("c", "Person"), ("d", "Company")
ANY = ("x", "")

_MATCHES = {
    "walk, hop from its start": [
        P(A, "KNOWS", "right", (1, 2), B),
        P(A, "KNOWS", "right", None, C),
    ],
    "walk, hop to its end": [P(A, "KNOWS", "right", (1, 2), B), P(C, "KNOWS", "right", None, B)],
    "walk, hop from its end": [P(A, "KNOWS", "right", (1, 2), B), P(B, "KNOWS", "right", None, C)],
    "walk of no direction": [P(A, "KNOWS", "none", (1, 2), B), P(B, "KNOWS", "none", None, C)],
    "walk back": [P(A, "KNOWS", "left", (1, 2), B), P(B, "KNOWS", "right", None, C)],
    "walk of none or more": [P(A, "KNOWS", "none", (0, 2), B), P(A, "KNOWS", "right", None, C)],
    "walk of two types, hop of one": [
        P(A, "KNOWS|LIKES", "right", (1, 2), B),
        P(A, "LIKES", "right", None, C),
    ],
    "walk of one type, hop of two": [
        P(A, "KNOWS", "right", (1, 2), B),
        P(A, "KNOWS|LIKES", "right", None, C),
    ],
    "walk of other types": [P(A, "KNOWS", "right", (1, 2), B), P(A, "LIKES", "right", None, C)],
    "hop first": [P(A, "KNOWS", "right", None, B), P(B, "KNOWS", "none", (1, 2), C)],
    "two hops between": [
        P(A, "KNOWS", "right", None, B),
        P(B, "KNOWS", "none", (1, 2), C),
        P(C, "KNOWS", "right", None, ("e", "Person")),
    ],
    "two walks": [P(A, "KNOWS", "right", (1, 2), B), P(B, "KNOWS", "none", (1, 2), C)],
    "two walks of two types": [
        P(A, "KNOWS|LIKES", "right", (1, 2), B),
        P(A, "KNOWS", "right", (1, 2), C),
    ],
    "between two labels, hop": [
        P(A, "", "right", (1, 3), D),
        P(A, "WORKS_AT", "right", None, ("e", "Company")),
    ],
    "between two labels, hop back": [P(A, "", "none", (1, 2), D), P(D, "RUN_BY", "right", None, C)],
    "between two labels, walk": [
        P(A, "", "none", (1, 2), D),
        P(A, "WORKS_AT", "right", (1, 1), ("e", "Company")),
    ],
    "one join, hop": [
        P(A, "WORKS_AT", "right", (1, 1), D),
        P(A, "WORKS_AT", "right", None, ("e", "Company")),
    ],
    "one join, hop of no type": [
        P(A, "WORKS_AT", "right", (1, 1), D),
        P(A, "", "right", None, ANY),
    ],
    "to any node, hop": [P(A, "KNOWS", "right", (1, 2), ANY), P(A, "KNOWS", "right", None, C)],
    "to any node, hop from it": [P(A, "", "none", (1, 2), ANY), P(A, "WORKS_AT", "right", None, D)],
    "hop of no type": [P(A, "KNOWS", "right", (1, 2), B), P(B, "", "right", None, ANY)],
    "hop of no type or direction": [
        P(A, "KNOWS|LIKES", "none", (1, 2), B),
        P(B, "", "none", None, ANY),
    ],
    "hop of no type first": [P(A, "", "right", None, B), P(B, "KNOWS", "none", (1, 2), C)],
    "hop of no type, key": [P(A, "", "none", (1, 2), D), P(A, "", "none", None, ANY)],
}


@pytest.mark.parametrize("named", [False, True], ids=["", "named"])
@pytest.mark.parametrize("match", _MATCHES)
def test_no_relationship_is_taken_twice_in_a_match(match, named):
    patterns = _MATCHES[match]
    text = _text(patterns)
    read = _names(patterns)
    if named:
        at = next(i for i, p in enumerate(patterns) if p.hops)
        parts = text.split("), ")
        parts[at] = f"p = {parts[at]}"
        text, read = "), ".join(parts), f"{read}, p"
    sql, values = sql_of(f"MATCH {text} RETURN {read}")
    for seed in _SEEDS:
        graph = generated(seed)
        rows = graph.tables().execute(sql, values).fetchall()
        got = Counter(r[: len(r) - named] for r in rows)
        assert got == _matches(graph, patterns), (seed, text)


_KNOWS_TWICE = [P(A, "KNOWS", "right", (1, 2), B), P(A, "KNOWS", "right", None, C)]


def _on_every_graph(text: str, expected, **params) -> None:
    sql, values = sql_of(text, params)
    for seed in _SEEDS:
        graph = generated(seed)
        got = Counter(graph.tables().execute(sql, values).fetchall())
        assert got == expected(graph), (seed, text)


def _by_person(graph: Graph, patterns: list[P], name: str) -> Iterator[tuple[int, Counter[tuple]]]:
    for i in range(1, PEOPLE + 1):
        yield i, _matches(graph, patterns, {name: ("Person", i)})


def test_a_second_match_takes_a_relationship_the_first_took():
    """Each MATCH takes its relationships anew: a walk of one is held apart from no other's."""
    walk, hop = _KNOWS_TWICE

    def expected(graph: Graph) -> Counter[tuple]:
        rows: Counter[tuple] = Counter()
        hops = {i: found for i, found in _by_person(graph, [hop], "a")}
        for (a, b), n in _matches(graph, [walk]).items():
            for (_, c), m in hops[a].items():
                rows[(a, b, c)] += n * m
        return rows

    text = f"MATCH {_text([walk])} MATCH (a)-[:KNOWS]->(c:Person) RETURN a.id, b.id, c.id"
    _on_every_graph(text, expected)


@pytest.mark.parametrize("name", ["a", "b", "c"])
@pytest.mark.parametrize(
    "patterns",
    [
        _KNOWS_TWICE,
        [P(A, "KNOWS", "none", (1, 3), B), P(B, "KNOWS", "right", None, C)],
        [P(A, "KNOWS", "right", (2, 3), B), P(A, "KNOWS", "none", None, C)],
        [P(A, "KNOWS|LIKES", "right", (1, 2), B), P(B, "KNOWS", "left", (1, 2), C)],
        [P(C, "KNOWS", "right", None, A), P(A, "KNOWS", "none", (1, 2), B)],
    ],
    ids=["hop", "either way", "two or more", "walk", "hop first"],
)
def test_it_holds_from_whichever_end_the_walk_starts(patterns, name):
    """A walk taken from the end the statement narrows names what it took as one from its start."""
    at = sorted("abc").index(name)

    def expected(graph: Graph) -> Counter[tuple]:
        return Counter({k: n for k, n in _matches(graph, patterns).items() if k[at] == 2})

    text = f"MATCH {_text(patterns)} WHERE {name}.id = $id RETURN {_names(patterns)}"
    _on_every_graph(text, expected, id=2)


@pytest.mark.parametrize(
    "patterns",
    [
        _KNOWS_TWICE,
        [P(A, "KNOWS", "none", (1, 2), B), P(B, "KNOWS", "none", None, C)],
        [P(A, "KNOWS", "right", None, C), P(C, "KNOWS", "none", (1, 2), B)],
        [P(A, "KNOWS", "right", (1, 2), B), P(B, "KNOWS", "none", (1, 2), C)],
    ],
    ids=["hop", "from its end", "hop first", "walk"],
)
@pytest.mark.parametrize("carried", ["", "WITH a "], ids=["", "with"])
def test_an_optional_match_is_null_where_only_a_taken_relationship_is_left(patterns, carried):
    def expected(graph: Graph) -> Counter[tuple]:
        rows: Counter[tuple] = Counter()
        for i, found in _by_person(graph, patterns, "a"):
            rows += found or Counter({(i, None, None): 1})
        return rows

    first, *rest = (p.written({"a", "b", "c"} - {p.right[0]}) for p in patterns)
    text = f"MATCH (a:Person) {carried}OPTIONAL MATCH {', '.join([first, *rest])}"
    _on_every_graph(f"{text} RETURN a.id, b.id, c.id", expected)


def test_two_shortest_paths_take_one_relationship():
    """A shortest path is the shortest there is, whatever else its MATCH takes."""
    text = (
        "MATCH p = shortestPath((a:Person)-[:KNOWS*1..3]->(b:Person)), (a)-[:KNOWS]->(c:Person) "
        "RETURN a.id, b.id, c.id, length(p)"
    )
    sql, values = sql_of(text)
    for seed in _SEEDS:
        graph = generated(seed)
        rows = graph.tables().execute(sql, values).fetchall()
        assert any(b == c and hops == 1 for _, b, c, hops in rows) or not rows, seed


#: How each engine reads the names of a trail of two, its fields 2 and 3: split_part, which is
#: written for Trino of its own split, as PostgreSQL answers a field past the end (REQ-2171).
_TRAIL_NAMES = {
    "postgres": ["SPLIT_PART(_t2.\"trail\", '|', 2)", "SPLIT_PART(_t2.\"trail\", '|', 3)"],
    "duckdb": ["SPLIT_PART(_t2.\"trail\", '|', 2)", "SPLIT_PART(_t2.\"trail\", '|', 3)"],
    "trino": [
        "ELEMENT_AT(CONCAT(SPLIT(_t2.\"trail\", '|'), ARRAY['']), 2)",
        "ELEMENT_AT(CONCAT(SPLIT(_t2.\"trail\", '|'), ARRAY['', '']), 3)",
    ],
}


@pytest.mark.parametrize("target", ["postgres", "trino", "duckdb"])
@pytest.mark.parametrize("match", ["walk, hop from its start", "two walks", "hop of no type"])
def test_no_engine_is_given_a_function_of_another(match, target):
    """What holds a walk apart is written in the engine's own functions, and a trail is split only to
    tell two walks apart."""
    patterns = _MATCHES[match]
    sql, _ = sql_of(f"MATCH {_text(patterns)} RETURN {_names(patterns)}", target=target)
    assert not {"STRING_SPLIT", "LIST_FILTER", "UNNEST"} & set(re.findall(r"[A-Z_]+", sql))
    split = re.findall(r"\b(?:SPLIT_PART|SPLIT|ELEMENT_AT)\(", sql)
    if match != "two walks":
        assert not split
        return
    names = _TRAIL_NAMES[target]
    assert [sql.count(name) for name in names] == [1, 1]
    assert len(split) == sum(len(re.findall(r"SPLIT_PART|SPLIT|ELEMENT_AT", n)) for n in names)


_IN_DOMAIN = ("x", "Social")


@pytest.mark.parametrize(
    "patterns",
    [
        [P(A, "KNOWS", "right", (1, 2), B), P(A, "KNOWS", "right", None, _IN_DOMAIN)],
        [P(A, "KNOWS", "right", None, _IN_DOMAIN), P(A, "KNOWS", "right", (1, 2), B)],
        [P(A, "", "none", (1, 2), D), P(A, "WORKS_AT", "right", None, _IN_DOMAIN)],
        [P(A, "KNOWS", "right", (1, 2), B), P(B, "", "none", None, _IN_DOMAIN)],
    ],
    ids=["hop", "hop first", "foreign key", "no type"],
)
def test_it_holds_of_a_node_a_domain_names(monkeypatch, patterns):
    tables = shortest_path_graphs.label_map()
    in_domain = CypherLabelMap(
        nodes=tables.nodes,
        relationships=tables.relationships,
        aliases=tables.aliases,
        domains={"Social": ["Person", "Company"]},
    )
    monkeypatch.setattr(shortest_path_graphs, "label_map", lambda: in_domain)
    # Both labels are of the domain: every node is.
    anywhere = [
        p._replace(right=(p.right[0], "")) if p.right == _IN_DOMAIN else p for p in patterns
    ]
    _on_every_graph(
        f"MATCH {_text(patterns)} RETURN {_names(patterns)}",
        lambda graph: _matches(graph, anywhere),
    )


def test_a_key_that_holds_the_trails_own_bar_names_one_relationship(monkeypatch):
    """Two walks are told apart name by name: a key's ``|`` parts no name from the next."""
    people = shortest_path_graphs.label_map()
    nodes = {
        label: dataclasses.replace(nm, property_types=(("id", "varchar"),))
        for label, nm in people.nodes.items()
    }
    lettered = CypherLabelMap(
        nodes=nodes, relationships=people.relationships, aliases=people.aliases
    )
    monkeypatch.setattr(shortest_path_graphs, "label_map", lambda: lettered)
    patterns = _MATCHES["two walks"]
    sql, values = sql_of(f"MATCH {_text(patterns)} RETURN {_names(patterns)}")
    for seed in _SEEDS:
        graph = generated(seed)
        con = graph.tables()
        for table, columns in (("people", ["id"]), ("links", ["from_id", "to_id"])):
            read = ", ".join(f"'p|~' || {c} || '|' AS {c}" for c in columns)
            con.execute(
                f"CREATE OR REPLACE TABLE cat.public.{table} AS "
                f"SELECT * REPLACE ({read}) FROM cat.public.{table}"
            )
        got = Counter(
            tuple(int(key.strip("p|~")) for key in row)
            for row in con.execute(sql, values).fetchall()
        )
        assert got == _matches(graph, patterns), seed


_E, _F = ("e", "Person"), ("f", "Person")
_ALONE = {
    "walk": P(C, "KNOWS", "right", (1, 2), B),
    "either way": P(C, "KNOWS|LIKES", "none", (1, 2), B),
    "none or more": P(C, "KNOWS", "right", (0, 2), B),
    "written back": P(C, "KNOWS", "left", (1, 2), B),
    "back to its start": P(C, "KNOWS", "right", (1, 3), C),
    "to any node": P(C, "KNOWS", "right", (1, 2), ANY),
    "from any node": P(ANY, "", "right", (1, 2), D),
    "between two labels": P(C, "", "right", (1, 2), D),
    "one join": P(C, "WORKS_AT", "right", (1, 1), D),
    "nothing leads there": P(D, "KNOWS", "right", (1, 2), B),
}


def _each(graph: Graph, patterns: list[P]) -> list[tuple[dict[str, int], int]]:
    """Each match of ``patterns``, of one MATCH, the ids it binds by name, and how many there are."""
    names = sorted({n for p in patterns for n in (p.left[0], p.right[0])})
    return [(dict(zip(names, m)), n) for m, n in _matches(graph, patterns).items()]


def _beside(graph: Graph, walk: P, keep=lambda row: True, *, optional: bool) -> Counter[tuple]:
    """Every person, ``e``, beside every match of ``walk`` that ``keep`` keeps; one beside none is
    beside nulls where ``optional``."""
    names = sorted({walk.left[0], walk.right[0]})
    rows: Counter[tuple] = Counter()
    for e in range(1, PEOPLE + 1):
        found = [(m, n) for m, n in _each(graph, [walk]) if keep({**m, "e": e})]
        for m, n in found:
            rows[(e, *(m[name] for name in names))] += n
        if optional and not found:
            rows[(e, *(None for _ in names))] += 1
    return rows


def _asked(walk: P) -> str:
    return f"RETURN e.id, {_names([walk])}"


@pytest.mark.parametrize("walk", _ALONE)
@pytest.mark.parametrize(
    "between",
    [" MATCH ", ", ", " WITH e MATCH ", " OPTIONAL MATCH ", " WITH e OPTIONAL MATCH "],
    ids=["match", "comma", "with", "optional", "with optional"],
)
def test_a_walk_from_a_node_nothing_else_holds_is_beside_every_row(walk, between):
    of = _ALONE[walk]
    _on_every_graph(
        f"MATCH (e:Person){between}{_text([of])} {_asked(of)}",
        lambda graph: _beside(graph, of, optional="OPTIONAL" in between),
    )


@pytest.mark.parametrize("before", ["MATCH", "OPTIONAL MATCH"])
@pytest.mark.parametrize("walk", ["walk", "between two labels", "one join"])
@pytest.mark.parametrize(
    "where",
    ["{0}.id = e.id", "{1}.id = e.id", "{1}.id = 2", "{0}.id = 2 AND e.id > 1", "e.id = 3"],
    ids=["start is the row's", "end is the row's", "end", "start", "the row alone"],
)
def test_its_where_relates_it_to_the_rows_beside_it(before, walk, where):
    of = _ALONE[walk]
    start, end = of.left[0], of.right[0]
    keep = {
        "{0}.id = e.id": lambda m: m[start] == m["e"],
        "{1}.id = e.id": lambda m: m[end] == m["e"],
        "{1}.id = 2": lambda m: m[end] == 2,
        "{0}.id = 2 AND e.id > 1": lambda m: m[start] == 2 and m["e"] > 1,
        "e.id = 3": lambda m: m["e"] == 3,
    }[where]
    _on_every_graph(
        f"MATCH (e:Person) {before} {_text([of])} WHERE {where.format(start, end)} {_asked(of)}",
        lambda graph: _beside(graph, of, keep, optional=before.startswith("OPTIONAL")),
    )


@pytest.mark.parametrize("apart", [", ", " MATCH "], ids=["comma", "match"])
@pytest.mark.parametrize("walk_of", ["KNOWS", "KNOWS|LIKES"])
def test_a_walk_beside_a_hop_it_shares_no_node_with(apart, walk_of):
    """Of one MATCH, they take no relationship together; of two, each takes its own."""
    hop, walk = P(_E, "KNOWS", "right", None, _F), P(C, walk_of, "right", (1, 2), B)

    def expected(graph: Graph) -> Counter[tuple]:
        if apart == ", ":
            return _matches(graph, [hop, walk])
        rows: Counter[tuple] = Counter()
        for m, n in _each(graph, [hop]):
            for w, k in _each(graph, [walk]):
                rows[(w["b"], w["c"], m["e"], m["f"])] += n * k
        return rows

    _on_every_graph(
        f"MATCH {_text([hop])}{apart}{_text([walk])} RETURN b.id, c.id, e.id, f.id", expected
    )


def test_two_walks_from_nodes_of_no_name_start_apart():
    walk = P(A, "KNOWS", "right", (1, 2), B)

    def expected(graph: Graph) -> Counter[tuple]:
        ends = [(m["b"], n) for m, n in _each(graph, [walk])]
        rows: Counter[tuple] = Counter()
        for b, n in ends:
            for c, k in ends:
                rows[(b, c)] += n * k
        return rows

    of_no_name = "(:Person)-[:KNOWS*1..2]->"
    _on_every_graph(
        f"MATCH {of_no_name}(b:Person) MATCH {of_no_name}(c:Person) RETURN b.id, c.id", expected
    )


def test_two_walks_to_nodes_of_no_name_end_apart():
    walk = P(A, "KNOWS", "right", (1, 2), B)

    def expected(graph: Graph) -> Counter[tuple]:
        starts = [(m["a"], n) for m, n in _each(graph, [walk])]
        rows: Counter[tuple] = Counter()
        for a, n in starts:
            for c, k in starts:
                rows[(a, c)] += n * k
        return rows

    to_no_name = "-[:KNOWS*1..2]->(:Person)"
    _on_every_graph(
        f"MATCH (a:Person){to_no_name} MATCH (c:Person){to_no_name} RETURN a.id, c.id", expected
    )


@pytest.mark.parametrize("before", ["MATCH", "OPTIONAL MATCH"])
@pytest.mark.parametrize("func", ["shortestPath", "allShortestPaths"])
def test_a_shortest_path_from_a_node_nothing_else_holds_is_beside_every_row(before, func):
    path = f"{func}((c:Person)-[:KNOWS*1..3]->(b:Person))"
    alone, values = sql_of(f"MATCH p = {path} RETURN b.id, c.id, length(p)")

    def expected(graph: Graph) -> Counter[tuple]:
        found = graph.tables().execute(alone, values).fetchall()
        return Counter((e, *row) for e in range(1, PEOPLE + 1) for row in found)

    _on_every_graph(
        f"MATCH (e:Person) {before} p = {path} RETURN e.id, b.id, c.id, length(p)", expected
    )


@pytest.mark.parametrize("before", ["MATCH", "OPTIONAL MATCH"])
def test_a_named_walk_beside_every_row_answers_its_path(before):
    walk = "p = (c:Person)-[r:KNOWS*1..2]->(b:Person)"
    alone, values = sql_of(f"MATCH {walk} RETURN c.id, length(p), size(r), p")

    def expected(graph: Graph) -> Counter[tuple]:
        found = graph.tables().execute(alone, values).fetchall()
        return Counter((e, *row) for e in range(1, PEOPLE + 1) for row in found)

    _on_every_graph(
        f"MATCH (e:Person) {before} {walk} RETURN e.id, c.id, length(p), size(r), p", expected
    )


def test_a_walk_after_a_with_and_another_match():
    walk = _ALONE["walk"]

    def expected(graph: Graph) -> Counter[tuple]:
        people = range(1, PEOPLE + 1)
        beside = _beside(graph, walk, optional=False)
        return Counter({(f, *row): n for row, n in beside.items() for f in people})

    _on_every_graph(
        f"MATCH (f:Person) WITH f MATCH (e:Person) MATCH {_text([walk])} "
        "RETURN f.id, e.id, b.id, c.id",
        expected,
    )
