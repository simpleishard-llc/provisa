# Copyright (c) 2027 Kenneth Stott
# Canary: 6835afaa-1415-421c-b1ee-3c36d0888307
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A walk starts from the end the statement narrows most, and answers as one from its start does:
the same rows, paths and order of each path, held to a search of generated graphs in memory."""

# Requirements: REQ-348, REQ-603

from __future__ import annotations

from collections import Counter

import pytest
import sqlglot
from sqlglot import exp

from tests.unit.shortest_path_graphs import (
    COMPANIES,
    PEOPLE,
    Graph,
    Path,
    answered,
    generated,
    sql_of,
)

pytestmark = pytest.mark.unit

_SEEDS = range(4)
_PAIR = "RETURN a.id, b.id, length(p), p"


def _searched(
    graph: Graph, kinds: str, direction: str, hops: tuple[int, int], ends: tuple[str, str], keeps
) -> dict[tuple[int, int], Counter[Path]]:
    """Every walk of ``graph`` between nodes of the two labels ``ends`` whose ids ``keeps``."""
    types = tuple(kinds.split("|")) if kinds else ()
    found: dict[tuple[int, int], Counter[Path]] = {}
    ids = {"Person": range(1, PEOPLE + 1), "Company": range(1, COMPANIES + 1)}
    for start in ids[ends[0]]:
        for path, n in graph.trails((ends[0], start), types, direction, *hops).items():
            label, end = path[0][-1]
            if label == ends[1] and keeps(start, end):
                found.setdefault((start, end), Counter())[path] += n
    return found


def _seeded_by(sql: str) -> set[str]:
    """The condition on its start alone each relation that starts the walk has; "" for none."""
    starts = [n for n in sqlglot.parse_one(sql, read="duckdb").find_all(exp.Select) if _seeds(n)]
    found = set()
    for start in starts:
        where = start.args.get("where")
        kept = [] if where is None else _all_of(where.this)
        alone = [c for c in kept if {n.table for n in c.find_all(exp.Column)} == {"_seed"}]
        found.add(" AND ".join(c.sql("duckdb").replace('"', "") for c in alone))
    return found


def _all_of(condition: exp.Expression) -> list[exp.Expression]:
    """The conditions ``condition`` is made of, all of which hold."""
    condition = condition.unnest()
    if isinstance(condition, exp.And):
        return [*_all_of(condition.left), *_all_of(condition.right)]
    return [condition]


def _seeds(select: exp.Select) -> bool:
    return select.args["from_"].this.alias == "_seed"


#: How a statement narrows the walk's ends: what it matches, the pairs it keeps, and what its walk
#: starts by.
_NARROWED = {
    "key": ("MATCH p = {walk} WHERE b.id = 3", lambda a, b: b == 3, "_seed.id = 3"),
    "keys": (
        "MATCH p = {walk} WHERE b.id IN [1, 3]",
        lambda a, b: b in (1, 3),
        "_seed.id IN (1, 3)",
    ),
    "a column": (
        "MATCH p = {walk} WHERE b.name = '{named}3'",
        lambda a, b: b == 3,
        "_seed.name = '{named}3'",
    ),
    "start less": (
        "MATCH p = {walk} WHERE a.id > 2 AND b.id = 3",
        lambda a, b: a > 2 and b == 3,
        "_seed.id = 3",
    ),
    "start more": (
        "MATCH p = {walk} WHERE a.id = 2 AND b.id IN [1, 3]",
        lambda a, b: a == 2 and b in (1, 3),
        "_seed.id = 2",
    ),
    "earlier match": (
        "MATCH (b:{end}) WHERE b.id = 3 MATCH p = {walk}",
        lambda a, b: b == 3,
        "_seed.id = 3",
    ),
    "both held": (
        "MATCH (a:{start}), (b:{end}) WHERE b.id = 3 MATCH p = {walk}",
        lambda a, b: b == 3,
        "_seed.id = 3",
    ),
    "start held": (
        "MATCH (a:{start}) MATCH p = {walk} WHERE b.id = 3",
        lambda a, b: b == 3,
        "_seed.id = 3",
    ),
    "end held, start narrowed": (
        "MATCH (b:{end}) MATCH p = {walk} WHERE a.id = 2",
        lambda a, b: a == 2,
        "_seed.id = 2",
    ),
    "end held, both narrowed": (
        "MATCH (b:{end}) WHERE b.id > 1 MATCH p = {walk} WHERE a.id = 2",
        lambda a, b: a == 2 and b > 1,
        "_seed.id = 2",
    ),
    "carried": (
        "MATCH (b:{end}) WHERE b.id = 3 WITH b MATCH p = {walk}",
        lambda a, b: b == 3,
        "_seed.id = 3",
    ),
    "carried, renamed": (
        "MATCH (b:{start}), (x:{end}) WHERE x.id = 3 AND b.id = 1 WITH x AS b MATCH p = {walk}",
        lambda a, b: b == 3,
        "_seed.id = 3",
    ),
    "carried, kept after": (
        "MATCH (b:{end}) WITH b WHERE b.id = 3 WITH b MATCH p = {walk}",
        lambda a, b: b == 3,
        "_seed.id = 3",
    ),
    "carried, kept here": (
        "MATCH (b:{end}) WITH b MATCH p = {walk} WHERE b.id = 3",
        lambda a, b: b == 3,
        "_seed.id = 3",
    ),
}

_ARROWS = {"right": ("-", "->"), "left": ("<-", "-"), "none": ("-", "-")}


def _walk(kinds: str, direction: str, hops: str, ends: tuple[str, str]) -> str:
    left, right = _ARROWS[direction]
    typed = f":{kinds}" if kinds else ""
    return f"(a:{ends[0]}){left}[{typed}*{hops}]{right}(b:{ends[1]})"


def _written(text: str, walk: str, ends: tuple[str, str]) -> str:
    """``text`` of ``walk`` between ``ends``: a person is named p1, a company c1."""
    return text.format(walk=walk, start=ends[0], end=ends[1], named=ends[1][0].lower())


@pytest.mark.parametrize("narrowed", _NARROWED)
@pytest.mark.parametrize("direction", _ARROWS)
@pytest.mark.parametrize(
    ("kinds", "hops", "ends"),
    [
        ("KNOWS", (1, 3), ("Person", "Person")),
        ("KNOWS|LIKES", (0, 2), ("Person", "Person")),
        ("KNOWS|LIKES", (2, 3), ("Person", "Person")),
        ("", (1, 3), ("Person", "Company")),
        ("", (1, 2), ("Company", "Person")),
        ("WORKS_AT", (1, 2), ("Person", "Company")),
        ("WORKS_AT", (0, 1), ("Person", "Person")),
        ("WORKS_AT|RUN_BY", (1, 4), ("Person", "Person")),
    ],
)
def test_it_answers_every_walk_the_graph_holds(narrowed, direction, kinds, hops, ends):
    text, keeps, _ = _NARROWED[narrowed]
    walk = _walk(kinds, direction, f"{hops[0]}..{hops[1]}", ends)
    sql, values = sql_of(f"{_written(text, walk, ends)} {_PAIR}")
    for seed in _SEEDS:
        graph = generated(seed)
        got = answered(graph.tables(), "", sql, values)
        assert got == _searched(graph, kinds, direction, hops, ends, keeps), (seed, walk)


@pytest.mark.parametrize("narrowed", _NARROWED)
@pytest.mark.parametrize("direction", _ARROWS)
@pytest.mark.parametrize(
    ("kinds", "ends"),
    [
        ("KNOWS", ("Person", "Person")),
        ("WORKS_AT", ("Person", "Company")),
        ("WORKS_AT|RUN_BY", ("Company", "Person")),
    ],
)
def test_a_walk_of_no_bound_is_every_walk_or_says_it_was_cut(
    monkeypatch, narrowed, direction, kinds, ends
):
    """Taken from either end, one that goes on past the depth limit is never answered in part."""
    monkeypatch.setenv("PROVISA_GRAPH_DEPTH_LIMIT", "4")
    text, keeps, _ = _NARROWED[narrowed]
    walk = _walk(kinds, direction, "", ends)
    sql, values = sql_of(f"{_written(text, walk, ends)} {_PAIR}")
    for seed in _SEEDS:
        graph = generated(seed)
        con = graph.tables()
        if any(any(row[4:]) for row in con.execute(sql, values).fetchall()):
            continue
        got = answered(con, "", sql, values)
        assert got == _searched(graph, kinds, direction, (1, 5), ends, keeps), (seed, walk)


@pytest.mark.parametrize("narrowed", _NARROWED)
@pytest.mark.parametrize("direction", _ARROWS)
@pytest.mark.parametrize(
    ("kinds", "ends"),
    [("KNOWS", ("Person", "Person")), ("", ("Person", "Company"))],
    ids=["recursion", "written out"],
)
def test_it_starts_from_the_end_the_statement_narrows_most(narrowed, direction, kinds, ends):
    text, _, seeded_by = _NARROWED[narrowed]
    walk = _walk(kinds, direction, "1..3", ends)
    sql, _ = sql_of(f"{_written(text, walk, ends)} {_PAIR}")
    assert _seeded_by(sql) == {_written(seeded_by, walk, ends)}


@pytest.mark.parametrize(
    "text",
    [
        "MATCH p = {walk} WHERE b.id <> 3",
        "MATCH p = {walk} WHERE a.id = 2 AND b.id = 3",
        "MATCH p = {walk} WHERE a.id IN [1, 2] AND b.name = 'p3'",
        "MATCH p = {walk} WHERE a.id = 2 OR b.id = 3",
        "MATCH (a:Person) OPTIONAL MATCH p = {walk} WHERE b.id = 3",
        "MATCH (b:Person) WHERE b.id = 3 WITH b.name AS n MATCH p = {walk}",
        "MATCH (x:Person), (b:Person) WHERE b.id = 3 WITH x AS b MATCH p = {walk}",
    ],
)
def test_it_starts_from_its_start_where_its_end_is_narrowed_no_more(text):
    walk = _walk("KNOWS", "right", "1..3", ("Person", "Person"))
    sql, _ = sql_of(f"{text.format(walk=walk)} {_PAIR}")
    assert "_t.src_id = a.id" in sql.replace('"', "")
