# Copyright (c) 2026 Kenneth Stott
# Canary: 1e2dde09-15bb-4939-bdb9-023742184d44
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Small generated graphs and the shortest paths between every pair of their nodes, worked out by
walking the graph itself: what any form of shortestPath and allShortestPaths is held to."""

from __future__ import annotations

import dataclasses
import json
import random
from collections import Counter, defaultdict
from collections.abc import Callable

import duckdb

from provisa.cypher.parser import parse_cypher
from provisa.gql.graph_rewriter import apply_graph_rewrites
from provisa.gql.label_map import CypherLabelMap, JunctionMapping, NodeMapping, RelationshipMapping
from provisa.gql.translator import cypher_to_sql
from provisa.transpiler.transpile import transpile

#: A path as compared: its nodes as (label, id), and the types of its relationships.
Path = tuple[tuple[tuple[str, int], ...], tuple[str, ...]]

#: A relationship: its type and the nodes it leads from and to.
Link = tuple[str, tuple[str, int], tuple[str, int]]

PEOPLE, COMPANIES = 9, 3


def _node(label: str, table_id: int, table: str, *columns: str) -> NodeMapping:
    return NodeMapping(
        label=label,
        type_name=label,
        domain_label=None,
        table_label=label,
        table_id=table_id,
        source_id="src",
        id_column="id",
        pk_columns=["id"],
        catalog_name="cat",
        schema_name="public",
        table_name=table,
        properties={c: c for c in ("id", "name", *columns)},
        physical_properties={c: c for c in ("id", "name", *columns)},
        property_types=tuple((c, "integer") for c in ("id", *columns)),
    )


def _link(rel_type: str) -> RelationshipMapping:
    return RelationshipMapping(
        rel_type=rel_type,
        source_label="Person",
        target_label="Person",
        join_source_column="id",
        join_target_column="id",
        field_name=rel_type.lower(),
        via=JunctionMapping(
            catalog_name="cat",
            schema_name="public",
            table_name="links",
            type_name="Links",
            source_columns=("from_id",),
            target_columns=("to_id",),
            source_types=(("integer", "integer"),),
            target_types=(("integer", "integer"),),
            type_column="kind",
            type_value=rel_type,
            attributes={"since": "since"},
        ),
    )


def _key(rel_type: str, source: str, target: str, column: str) -> RelationshipMapping:
    return RelationshipMapping(
        rel_type=rel_type,
        source_label=source,
        target_label=target,
        join_source_column=column,
        join_target_column="id",
        field_name=rel_type.lower(),
    )


def label_map() -> CypherLabelMap:
    """People who know and like each other (rows of one table), each at a company one of them
    runs: a walk between two people may pass through a company."""
    rels = {
        "KNOWS": _link("KNOWS"),
        "LIKES": _link("LIKES"),
        "WORKS_AT": _key("WORKS_AT", "Person", "Company", "company_id"),
        "RUN_BY": _key("RUN_BY", "Company", "Person", "head_id"),
    }
    return CypherLabelMap(
        nodes={
            "Person": _node("Person", 1, "people", "company_id"),
            "Company": _node("Company", 2, "companies", "head_id"),
        },
        relationships=rels,
        aliases={k: [v] for k, v in rels.items()},
    )


@dataclasses.dataclass(frozen=True)
class Graph:
    """Its relationships, each (type, from, to), a node being (label, id)."""

    seed: int
    links: tuple[tuple[str, int, int], ...]
    works_at: dict[int, int | None]
    run_by: dict[int, int | None]

    def relationships(self) -> list[tuple[str, tuple[str, int], tuple[str, int]]]:
        return [
            *((kind, ("Person", a), ("Person", b)) for kind, a, b in self.links),
            *(
                ("WORKS_AT", ("Person", p), ("Company", c))
                for p, c in self.works_at.items()
                if c is not None
            ),
            *(
                ("RUN_BY", ("Company", c), ("Person", p))
                for c, p in self.run_by.items()
                if p is not None
            ),
        ]

    def without(self, person: int) -> Graph:
        """The graph a reader who may not see ``person`` reads."""
        return Graph(
            self.seed,
            tuple(link for link in self.links if person not in link[1:]),
            {p: c for p, c in self.works_at.items() if p != person},
            {c: None if p == person else p for c, p in self.run_by.items()},
        )

    def shortest(
        self, start: int, end: int, types: tuple[str, ...], direction: str, max_hops: int
    ) -> Counter[Path]:
        """Every shortest path from person ``start`` to person ``end``, in the pattern's order
        (``direction``: right, left or none). Between different ends none can use a relationship
        twice; a person has no shortest path to themself, as in Neo4j."""
        if start == end:
            return Counter()
        steps: dict[tuple[str, int], list[tuple[str, tuple[str, int]]]] = defaultdict(list)
        for kind, a, b in self.relationships():
            if types and kind not in types:
                continue
            if direction in ("right", "none"):
                steps[a].append((kind, b))
            if direction in ("left", "none") and not (direction == "none" and a == b):
                steps[b].append((kind, a))
        paths: Counter[Path] = Counter({((("Person", start),), ()): 1})
        for _ in range(max_hops):
            longer: Counter[Path] = Counter()
            for (nodes, kinds), n in paths.items():
                for kind, to in steps[nodes[-1]]:
                    longer[((*nodes, to), (*kinds, kind))] += n
            found = Counter({p: n for p, n in longer.items() if p[0][-1] == ("Person", end)})
            if found:
                return found
            paths = longer
        return Counter()

    def shortest_kept(
        self,
        start: int,
        end: int,
        types: tuple[str, ...],
        direction: str,
        max_hops: int,
        keeps: Callable[[Path], bool],
    ) -> Counter[Path]:
        """The shortest of the paths from ``start`` to ``end`` that ``keeps`` holds of: a path may
        pass a node twice to meet it, and takes no relationship twice."""
        if start == end:
            return Counter()
        steps: dict[tuple[str, int], list[tuple[int, str, tuple[str, int]]]] = defaultdict(list)
        for n, (kind, a, b) in enumerate(self.relationships()):
            if types and kind not in types:
                continue
            if direction in ("right", "none"):
                steps[a].append((n, kind, b))
            if direction in ("left", "none") and not (direction == "none" and a == b):
                steps[b].append((n, kind, a))
        walks: list[tuple[Path, frozenset[int]]] = [
            (((("Person", start),), ()), frozenset()),
        ]
        for _ in range(max_hops):
            walks = [
                (((*nodes, to), (*kinds, kind)), taken | {n})
                for (nodes, kinds), taken in walks
                for n, kind, to in steps[nodes[-1]]
                if n not in taken
            ]
            found = Counter(p for p, _ in walks if p[0][-1] == ("Person", end) and keeps(p))
            if found:
                return found
        return Counter()

    def trails(
        self,
        start: tuple[str, int],
        types: tuple[str, ...],
        direction: str,
        least: int,
        most: int,
    ) -> Counter[Path]:
        """Every path of ``least`` to ``most`` relationships from ``start``, wherever it ends, that
        takes no relationship twice (openCypher). Two rows that join the same two nodes by one type
        are told apart by nothing a walk reads: each is a path's own, and no path takes both."""
        steps: dict[tuple[str, int], list[tuple[Link, tuple[str, int]]]] = defaultdict(list)
        for link in self.relationships():
            kind, a, b = link
            if types and kind not in types:
                continue
            if direction in ("right", "none"):
                steps[a].append((link, b))
            if direction in ("left", "none") and not (direction == "none" and a == b):
                steps[b].append((link, a))
        walks: list[tuple[Path, frozenset[Link]]] = [(((start,), ()), frozenset())]
        found: Counter[Path] = Counter()
        for hops in range(most + 1):
            if hops >= least:
                found.update(path for path, _ in walks)
            walks = [
                (((*nodes, to), (*kinds, link[0])), taken | {link})
                for (nodes, kinds), taken in walks
                for link, to in steps[nodes[-1]]
                if link not in taken
            ]
        return found

    def tables(self) -> duckdb.DuckDBPyConnection:
        con = duckdb.connect()
        con.execute("ATTACH ':memory:' AS cat")
        con.execute("CREATE SCHEMA cat.public")
        con.execute("CREATE TABLE cat.public.people (id INT, name TEXT, company_id INT)")
        con.execute("CREATE TABLE cat.public.companies (id INT, name TEXT, head_id INT)")
        con.execute(
            "CREATE TABLE cat.public.links (id INT, from_id INT, to_id INT, kind TEXT, since INT)"
        )
        people = [(p, f"p{p}", c) for p, c in self.works_at.items()]
        con.executemany("INSERT INTO cat.public.people VALUES (?, ?, ?)", people)
        companies = [(c, f"c{c}", p) for c, p in self.run_by.items()]
        con.executemany("INSERT INTO cat.public.companies VALUES (?, ?, ?)", companies)
        links = [(n, a, b, kind, 2000 + n) for n, (kind, a, b) in enumerate(self.links)]
        con.executemany("INSERT INTO cat.public.links VALUES (?, ?, ?, ?, ?)", links)
        return con


def generated(seed: int) -> Graph:
    """A graph of its own for each ``seed``: sparse enough that some pairs have no path, with
    loops, cycles, links both ways and several links between the same two people."""
    r = random.Random(seed)
    people = range(1, PEOPLE + 1)
    links = [
        (r.choice(("KNOWS", "LIKES")), r.choice(people), r.choice(people))
        for _ in range(r.randint(6, 13))
    ]
    links += r.sample(links, 2)  # the same link twice: two relationships
    # A company's id is a person's too: a walk tells them apart by label.
    works_at = {p: r.choice((None, *range(1, COMPANIES + 1))) for p in people}
    run_by = {c: r.choice((None, *people)) for c in range(1, COMPANIES + 1)}
    return Graph(seed, tuple(links), works_at, run_by)


def sql_of(query: str, params: dict | None = None, target: str = "duckdb") -> tuple[str, list]:
    """``query`` as ``target`` runs it, and its parameters' values in their placeholders' order."""
    lm = label_map()
    ast, order, graph_vars = cypher_to_sql(parse_cypher(query), lm, params or {})
    sql = apply_graph_rewrites(ast, graph_vars, lm).sql(dialect="postgres")
    return transpile(sql, target, generated=True), [(params or {})[name] for name in order]


def answered(
    con: duckdb.DuckDBPyConnection,
    query: str,
    sql: str | None = None,
    values: list | None = None,
) -> dict[tuple[int, int], Counter[Path]]:
    """The paths ``query`` answers by their two ends: it returns ``a.id, b.id, length(p), p``.
    ``sql``: the query compiled already, with its parameters' ``values``."""
    if sql is None:
        sql, values = sql_of(query)
    out: dict[tuple[int, int], Counter[Path]] = defaultdict(Counter)
    for start, end, length, path, *cut in con.execute(sql, values or []).fetchall():
        # A walk with no hop limit says beside each row whether the depth limit cut it (REQ-2135).
        assert cut in ([], [0], [False]), cut
        held = json.loads(path)
        nodes = tuple((n["label"], n["properties"]["id"]) for n in held["nodes"])
        kinds = tuple(e["type"] for e in held["edges"])
        assert length == len(kinds) == len(nodes) - 1, path
        out[(start, end)][(nodes, kinds)] += 1
    return dict(out)
