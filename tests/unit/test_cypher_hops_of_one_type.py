# Copyright (c) 2026 Kenneth Stott
# Canary: df6047dc-77ec-4a5f-8ecd-443761346aa2
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Hops of a type several relationships have (issues #417 and #418): each relationship is an edge
of its own, so a hop answers every edge of every relationship of its type once, and a pattern of
several hops every combination of them -- but the hops of one MATCH never one edge twice (issue
#443), which two MATCH clauses may. Each statement is compiled as a Cypher read is and run on
DuckDB, both as the relationship guard judges it and as the pipeline runs it once judged
(row_pairs); the rows expected are enumerated from the edges the tables hold."""

# Requirements: REQ-345, REQ-347, REQ-348, REQ-1586

from __future__ import annotations

import dataclasses
import sys
from collections import Counter

import duckdb
import pytest
import sqlglot

from provisa.compiler import join_guard
from provisa.compiler.context import build_context
from provisa.compiler.introspect import ColumnMetadata
from provisa.compiler.row_pairs import compared_directly
from provisa.compiler.schema_gen import SchemaInput
from provisa.compiler.sql_types import CompilationContext
from provisa.core import engine_memory
from provisa.cypher.parser import parse_cypher
from provisa.gql.assembler import assemble_rows
from provisa.gql.graph_rewriter import apply_graph_rewrites
from provisa.gql.label_map import CypherLabelMap
from provisa.gql.translator import cypher_to_sql
from provisa.gql.translator_types import CypherTranslateError
from tests.unit.ephemeral_harness import Session
from tests.unit.test_cypher_min_hops import _node, _rel
from tests.unit.test_cypher_translator_correctness import terms  # noqa: F401  (fixture)
from tests.unit.test_optional_match_where_two_nodes import _MODEL as PEOPLE
from tests.unit.test_optional_match_where_two_nodes import con as four_people  # noqa: F401  (fixture)

PAPERS, VENUES, MV = 1, 2, 3
COLUMNS = {
    PAPERS: ("papers", ["id", "a", "b"]),
    VENUES: ("venues", ["id", "name"]),
    MV: ("mv", ["id", "paper_id", "f", "g"]),
}
#: Paper 11 has no junction row, 12 names one venue in both its columns, 13 names none, and 10 has
#: two junction rows.
ROWS = {
    PAPERS: [(10, 1, 2), (11, 1, 2), (12, 3, 3), (13, None, None)],
    VENUES: [(1, "x"), (2, "y"), (3, "z")],
    MV: [(91, 10, 1, 3), (92, 10, 3, 1), (93, 12, 2, 2)],
}
VENUE_IDS = [r[0] for r in ROWS[VENUES]]
PAPER_IDS = [r[0] for r in ROWS[PAPERS]]

#: A relationship of MOVES: the foreign key on a column of papers, or the junction's own column.
PAIRS = [("a", "b"), ("f", "b"), ("a", "f"), ("f", "g")]


def _edges(columns: tuple[str, ...]) -> list[tuple[int, int, int | None]]:
    """Each edge of MOVES the rows hold: (paper, venue, its junction row's g)."""
    out: list[tuple[int, int, int | None]] = []
    for column in columns:
        table = PAPERS if column in "ab" else MV
        at = COLUMNS[table][1].index(column)
        for row in ROWS[table]:
            if row[at] is not None:
                key, g = (row[0], None) if table == PAPERS else (row[1], row[3])
                out.append((key, row[at], g))
    return out


def _relationship(rel_id: int, column: str) -> dict:
    rel = {
        "id": rel_id,
        "source_table_id": PAPERS,
        "target_table_id": VENUES,
        "source_column": column,
        "target_column": "id",
        "cardinality": "many-to-one",
        "alias": "MOVES",
        "graphql_alias": f"moves{rel_id}",
    }
    if column in "ab":
        return rel
    return {
        **rel,
        "source_column": "id",
        "via_table_id": MV,
        "via_source_column": "paper_id",
        "via_target_column": column,
        "via_label_source": "fixed",
    }


#: The tables as the registry holds them.
TABLES = [
    {
        "id": table_id,
        "source_id": "pg",
        "domain_id": "shop",
        "schema_name": "public",
        "table_name": name,
        "columns": [{"column_name": c, "visible_to": ["admin"]} for c in cols],
        "write_ops": [],
        "write_returns_rows": False,
        "write_refused_forms": [],
    }
    for table_id, (name, cols) in COLUMNS.items()
]


def model_context(columns: tuple[str, ...]) -> CompilationContext:
    si = SchemaInput(
        tables=TABLES,
        relationships=[_relationship(i, c) for i, c in enumerate(columns, 1)],
        column_types={
            table_id: [
                ColumnMetadata(
                    column_name=c,
                    data_type="varchar" if c == "name" else "integer",
                    is_nullable=True,
                )
                for c in cols
            ]
            for table_id, (_name, cols) in COLUMNS.items()
        },
        naming_rules=[],
        role={"id": "admin", "capabilities": ["query_development"], "domain_access": ["*"]},
        domains=[{"id": "shop", "description": "Shop"}],
    )
    return build_context(si)


def _label_map(columns: tuple[str, ...]) -> CypherLabelMap:
    return CypherLabelMap.from_schema(
        model_context(columns), domain_access=["*"], all_tables=TABLES
    )


#: The statement a test runs, of the one translated: as judged, or as run (``form``).
_run = compared_directly


@pytest.fixture(autouse=True, params=["as judged", "as run"])
def form(request, monkeypatch):
    if request.param == "as judged":
        monkeypatch.setattr(sys.modules[__name__], "_run", lambda tree: tree)


@pytest.fixture(scope="module")
def con():
    con = engine_memory.connect()
    con.execute("ATTACH ':memory:' AS pg")
    con.execute("CREATE SCHEMA pg.public")
    for table_id, (name, cols) in COLUMNS.items():
        defs = ", ".join(f"{c} {'VARCHAR' if c == 'name' else 'INTEGER'}" for c in cols)
        con.execute(f"CREATE TABLE pg.public.{name} ({defs})")
        marks = ", ".join("?" for _ in cols)
        con.executemany(f"INSERT INTO pg.public.{name} VALUES ({marks})", ROWS[table_id])
    return con


def _translated(columns: tuple[str, ...], query: str) -> tuple[sqlglot.exp.Expr, dict]:
    label_map = _label_map(columns)
    sql, _, graph_vars = cypher_to_sql(parse_cypher(query), label_map, {})
    return apply_graph_rewrites(sql, graph_vars, label_map), graph_vars


def _sql(columns: tuple[str, ...], query: str) -> tuple[str, dict]:
    tree, graph_vars = _translated(columns, query)
    return tree.sql(dialect="postgres"), graph_vars


def _answer(con, columns: tuple[str, ...], query: str) -> list[tuple]:
    tree, graph_vars = _translated(columns, query)
    sql = _run(tree).sql(dialect="postgres")
    cur = con.execute(sqlglot.transpile(sql, read="postgres", write="duckdb")[0])
    names = [d[0] for d in cur.description]
    rows = [dict(zip(names, r)) for r in cur.fetchall()]
    return [tuple(r.values()) for r in assemble_rows(rows, graph_vars)]


@pytest.mark.parametrize("columns", PAIRS)
def test_one_hop_answers_each_edge_of_each_relationship_once(con, columns):
    """#417: a type served by a junction and by a foreign key answers the foreign key's edges of a
    row the junction holds none of, and each once where it holds several, in either order."""
    got = _answer(con, columns, "MATCH (p:Papers)-[:MOVES]->(v:Venues) RETURN p.id, v.id")
    assert Counter(got) == Counter((p, v) for p, v, _ in _edges(columns))


def _from_one_paper(columns: tuple[str, ...], one_match: bool) -> list[tuple]:
    """(paper, venue, venue) of each two edges of a paper: of one MATCH, two different edges."""
    edges = list(enumerate(_edges(columns)))
    return [
        (p, v, w)
        for i, (p, v, _) in edges
        for j, (q, w, _) in edges
        if p == q and not (one_match and i == j)
    ]


@pytest.mark.parametrize("columns", [*PAIRS, ("a",), ("f",)])
@pytest.mark.parametrize(
    ("pattern", "one_match"),
    [
        ("MATCH (p:Papers)-[:MOVES]->(v:Venues) MATCH (p)-[:MOVES]->(w:Venues)", False),
        ("MATCH (v:Venues)<-[:MOVES]-(p:Papers)-[:MOVES]->(w:Venues)", True),
        ("MATCH (p:Papers)-[:MOVES]->(v:Venues), (p)-[:MOVES]->(w:Venues)", True),
        ("MATCH (p:Papers) WITH p MATCH (p)-[:MOVES]->(v:Venues), (p)-[:MOVES]->(w:Venues)", True),
        ("MATCH (p:Papers)-[:MOVES]->(v:Venues) WITH p, v MATCH (p)-[:MOVES]->(w:Venues)", False),
    ],
)
def test_two_hops_answer_every_combination_of_their_relationships(con, columns, pattern, one_match):
    """#418: both hops read by a relationship other than the first as well. #443: two hops of one
    MATCH never by one edge."""
    expected = _from_one_paper(columns, one_match)
    got = _answer(con, columns, f"{pattern} RETURN p.id, v.id, w.id")
    assert Counter(got) == Counter(expected)
    assert _answer(con, columns, f"{pattern} RETURN count(*)") == [(len(expected),)]


def test_two_hops_of_one_match_never_go_out_and_back_over_one_relationship(con):
    """Issue #443, as reported: paper 12 has one relationship, so it matches nothing."""
    got = _answer(
        con,
        ("f",),
        "MATCH (v:Venues)<-[:MOVES]-(p:Papers)-[:MOVES]->(w:Venues) RETURN v.id, p.id, w.id",
    )
    assert sorted(got) == [(1, 10, 3), (3, 10, 1)]


@pytest.mark.parametrize("columns", [*PAIRS, ("a",), ("f",)])
def test_an_optional_match_of_two_hops_matches_two_relationships_or_none(con, columns):
    """A paper whose one relationship the first hop took keeps its row, both venues null."""
    found = _from_one_paper(columns, one_match=True)
    alone = [(p, None, None) for p in PAPER_IDS if p not in {p for p, _, _ in found}]
    for hops in (
        "(p)-[:MOVES]->(v:Venues), (p)-[:MOVES]->(w:Venues)",
        "(p)-[:MOVES]->(v:Venues), (w:Venues)<-[:MOVES]-(p)",
    ):
        got = _answer(
            con, columns, f"MATCH (p:Papers) OPTIONAL MATCH {hops} RETURN p.id, v.id, w.id"
        )
        assert Counter(got) == Counter(found + alone)


@pytest.mark.parametrize("columns", [*PAIRS, ("a",), ("f",)])
def test_the_parts_of_an_optional_match_from_two_nodes_match_together(con, columns):
    """The second part's relationship is not the first's, and it matches only where the first did:
    papers 11 and 13 have none of some relationships."""
    edges = list(enumerate(_edges(columns)))
    expected: list[tuple] = []
    for p in PAPER_IDS:
        for q in PAPER_IDS:
            found = [
                (p, q, v, w)
                for i, (x, v, _) in edges
                for j, (y, w, _) in edges
                if x == p and y == q and i != j
            ]
            expected += found or [(p, q, None, None)]
    got = _answer(
        con,
        columns,
        "MATCH (p:Papers), (q:Papers) OPTIONAL MATCH (p)-[:MOVES]->(v:Venues), "
        "(q)-[:MOVES]->(w:Venues) RETURN p.id, q.id, v.id, w.id",
    )
    assert Counter(got) == Counter(expected)


@pytest.mark.parametrize("columns", [*PAIRS, ("a",), ("f",)])
def test_an_optional_match_between_nodes_held_takes_two_relationships(con, columns):
    """No hop joins a node's table: each of its two relationships is between nodes already held."""
    edges = list(enumerate(_edges(columns)))
    expected: list[tuple] = []
    for p in PAPER_IDS:
        for v in VENUE_IDS:
            of = [i for i, (x, y, _) in edges if (x, y) == (p, v)]
            expected += [(p, v, 1)] * (len(of) * (len(of) - 1)) or [(p, v, 0)]
    got = _answer(
        con,
        columns,
        "MATCH (p:Papers), (v:Venues) OPTIONAL MATCH (p)-[r:MOVES]->(v), (p)-[s:MOVES]->(v) "
        "RETURN p.id, v.id, CASE WHEN r IS NULL OR s IS NULL THEN 0 ELSE 1 END AS both",
    )
    assert Counter(got) == Counter(expected)


@pytest.mark.parametrize("columns", [*PAIRS, ("a",), ("f",)])
def test_a_hop_beside_a_relationship_named_again_takes_another(con, columns):
    """r is of the second MATCH too, which names it: that MATCH's other hop is another one."""
    edges = list(enumerate(_edges(columns)))
    got = _answer(
        con,
        columns,
        "MATCH (p:Papers)-[r:MOVES]->(v:Venues) MATCH (x:Papers)-[r]->(v)<-[:MOVES]-(q:Papers) "
        "RETURN x.id, v.id, q.id",
    )
    assert Counter(got) == Counter(
        (p, v, q) for i, (p, v, _) in edges for j, (q, w, _) in edges if v == w and i != j
    )


@pytest.mark.parametrize("columns", [*PAIRS, ("a",), ("f",)])
def test_two_hops_between_two_carried_nodes_take_two_relationships(con, columns):
    """The ends each hop is told apart by are nodes a WITH carries."""
    edges = list(enumerate(_edges(columns)))
    got = _answer(
        con,
        columns,
        "MATCH (p:Papers), (q:Papers) WITH p, q "
        "MATCH (p)-[:MOVES]->(v:Venues)<-[:MOVES]-(q) RETURN p.id, v.id, q.id",
    )
    assert Counter(got) == Counter(
        (p, v, q) for i, (p, v, _) in edges for j, (q, w, _) in edges if v == w and i != j
    )


@pytest.mark.parametrize("columns", [*PAIRS, ("a",), ("f",)])
def test_a_subquery_of_two_hops_takes_two_relationships(con, columns):
    found = Counter(p for p, _, _ in _from_one_paper(columns, one_match=True))
    hops = "(v:Venues)<-[:MOVES]-(p)-[:MOVES]->(w:Venues)"
    counted = _answer(con, columns, f"MATCH (p:Papers) RETURN p.id, COUNT {{ {hops} }} AS n")
    assert Counter(counted) == Counter((p, found[p]) for p in PAPER_IDS)
    held = _answer(con, columns, f"MATCH (p:Papers) WHERE EXISTS {{ {hops} }} RETURN p.id")
    assert Counter(held) == Counter((p,) for p in PAPER_IDS if found[p])


#: people KNOWS people by a column, LIKES people by a junction: Ann, Bo, Cy, Di of
#: test_optional_match_where_two_nodes, by name.
_SELF = {
    "KNOWS": [("Ann", "Bo"), ("Bo", "Cy")],
    "LIKES": [("Ann", "Bo"), ("Ann", "Cy"), ("Bo", "Cy"), ("Cy", "Di")],
}
_ARROWS = {">": ("-", "->"), "<": ("<-", "-"), "-": ("-", "-")}


@pytest.fixture(scope="module")
def people(four_people):  # noqa: F811
    """Those people with Lo, who knows and likes herself, and Cy who likes Ann back."""
    four_people.execute("INSERT INTO pg.public.persons VALUES (5, 'Lo', 9, 5)")
    four_people.execute("INSERT INTO pg.public.likes VALUES (5, 5, 1), (3, 1, 2)")
    return four_people


def _self_steps(rel_type: str, way: str, start: str) -> list[tuple[str, tuple[str, int]]]:
    """Each (person reached, relationship) of a hop of ``rel_type`` read ``way`` from ``start``."""
    back = [("Lo", "Lo")] + ([("Cy", "Ann")] if rel_type == "LIKES" else [])
    out = []
    for i, (source, target) in enumerate(_SELF[rel_type] + back):
        if way in ">-" and source == start:
            out.append((target, (rel_type, i)))
        if way in "<-" and target == start and not (way == "-" and source == target):
            out.append((source, (rel_type, i)))
    return out


@pytest.mark.parametrize("ways", [a + b for a in "><-" for b in "><-"])
@pytest.mark.parametrize("types", [(a, b) for a in _SELF for b in _SELF])
def test_two_hops_between_nodes_of_one_table(people, types, ways):
    """A relationship of a table to itself, read along, against and either way, a self-loop
    included: taken once by a MATCH and by an OPTIONAL MATCH."""
    names = ["Ann", "Bo", "Cy", "Di", "Lo"]
    expected = [
        (a, b, c)
        for a in names
        for b, first in _self_steps(types[0], ways[0], a)
        for c, second in _self_steps(types[1], ways[1], b)
        if first != second
    ]
    hops = "".join(
        f"{_ARROWS[way][0]}[:{rel_type}]{_ARROWS[way][1]}({node}:Person)"
        for rel_type, way, node in zip(types, ways, "bc")
    )
    returned = "RETURN a.name, b.name, c.name"
    assert Counter(_people(people, f"MATCH (a:Person){hops} {returned}")) == Counter(expected)
    alone = [(a, None, None) for a in names if a not in {a for a, _, _ in expected}]
    got = _people(people, f"MATCH (a:Person) OPTIONAL MATCH (a){hops} {returned}")
    assert Counter(got) == Counter(expected + alone)


#: Books and shelves: a book is IN a shelf's room, one column of the shelf's key of two, and ABOUT
#: a shelf's topic, which is the key of neither.
_BOOKS = [(1, 7, 1, "art"), (2, 7, 1, "art"), (3, 7, 2, "law"), (4, 8, 1, "sea")]
_SHELVES = [(7, 1, "art"), (7, 2, "art"), (8, 1, "law")]


def _library() -> CypherLabelMap:
    shelf = dataclasses.replace(
        _node("Shelf", "shelves"),
        id_column="room",
        key_columns=("room", "num"),
        properties={"room": "room", "num": "num", "topic": "topic"},
    )
    book = dataclasses.replace(_node("Book", "books"), properties={"id": "id", "topic": "topic"})
    in_room = dataclasses.replace(_rel("IN", "Book", "Shelf", "room"), join_target_column="room")
    about = dataclasses.replace(_rel("ABOUT", "Book", "Shelf", "topic"), join_target_column="topic")
    return CypherLabelMap(
        nodes={"Book": book, "Shelf": shelf}, relationships={"IN": in_room, "ABOUT": about}
    )


@pytest.mark.parametrize("rel_type", ["IN", "ABOUT"])
@pytest.mark.parametrize("optional", [False, True])
def test_a_foreign_key_on_no_whole_key(rel_type, optional):
    """Each is told by both its ends: a book has several of its shelves, a shelf several books."""
    library = _library()
    con = duckdb.connect()
    con.execute("ATTACH ':memory:' AS pg")
    con.execute("CREATE SCHEMA pg.public")
    con.execute("CREATE TABLE pg.public.books (id INT, room INT, num INT, topic VARCHAR)")
    con.execute("CREATE TABLE pg.public.shelves (room INT, num INT, topic VARCHAR)")
    con.executemany("INSERT INTO pg.public.books VALUES (?, ?, ?, ?)", _BOOKS)
    con.executemany("INSERT INTO pg.public.shelves VALUES (?, ?, ?)", _SHELVES)
    edges = [
        (b, (room, num))
        for b, at_room, _num, of in _BOOKS
        for room, num, topic in _SHELVES
        if (at_room == room if rel_type == "IN" else of == topic)
    ]

    def answer(query: str) -> Counter:
        sql, _, graph_vars = cypher_to_sql(parse_cypher(query), library, {})
        sql = _run(apply_graph_rewrites(sql, graph_vars, library))
        return Counter(con.execute(sql.sql(dialect="duckdb")).fetchall())

    for hops, expected in (
        (
            f"(b)-[:{rel_type}]->(s:Shelf)<-[:{rel_type}]-(c:Book)",
            [
                (a, *s, c, None, None)
                for i, (a, s) in enumerate(edges)
                for j, (c, t) in enumerate(edges)
                if s == t and i != j
            ],
        ),
        (
            f"(b)-[:{rel_type}]->(s:Shelf), (b)-[:{rel_type}]->(t:Shelf)",
            [
                (a, *s, None, *t)
                for i, (a, s) in enumerate(edges)
                for j, (c, t) in enumerate(edges)
                if a == c and i != j
            ],
        ),
    ):
        far = "c.id, NULL AS x, NULL AS y" if "c:Book" in hops else "NULL AS x, t.room, t.num"
        returned = f"RETURN b.id, s.room, s.num, {far}"
        if optional:
            held = {row[0] for row in expected}
            alone = [(b, *[None] * 5) for b, *_ in _BOOKS if b not in held]
            got = answer(f"MATCH (b:Book) OPTIONAL MATCH {hops} {returned}")
            assert got == Counter(expected + alone)
        else:
            assert answer(f"MATCH {hops.replace('(b)', '(b:Book)', 1)} {returned}") == Counter(
                expected
            )
    con.close()


def _people(con, query: str) -> list[tuple]:
    return con.execute(_run(_people_sql(query)).sql(dialect="duckdb")).fetchall()


def _people_sql(query: str) -> sqlglot.exp.Expr:
    sql, _, graph_vars = cypher_to_sql(parse_cypher(query), PEOPLE, {})
    return apply_graph_rewrites(sql, graph_vars, PEOPLE)


def test_hops_of_two_types_are_compared_with_nothing():
    """Two relationships of the model are never one: no condition is added for them."""
    for query in (
        "MATCH (a:Person)-[:KNOWS]->(b:Person)-[:LIKES]->(c:Person) RETURN a.name",
        "MATCH (a:Person)-[:LIKES]->(b:Person)-[:OWNS]->(c:Company) RETURN a.name",
        "MATCH (a:Person)-[:LIKES]->(b:Person) MATCH (b)-[:LIKES]->(c:Person) RETURN a.name",
    ):
        assert "EXISTS" not in _people_sql(query).sql(dialect="postgres")
    # Two relationships of one type: a hop read by each is no pair to compare.
    sql, _ = _sql(("a", "b"), "MATCH (v:Venues)<-[:MOVES]-(p:Papers)-[:MOVES]->(w:Venues) RETURN 1")
    for arm in sqlglot.parse_one(sql, read="postgres").find_all(sqlglot.exp.Select):
        assert not arm.find(sqlglot.exp.Exists)


def _term_rows(terms, query: str) -> list[tuple]:  # noqa: F811
    label_map, con = terms
    sql, _, graph_vars = cypher_to_sql(parse_cypher(query), label_map, {})
    sql = _run(apply_graph_rewrites(sql, graph_vars, label_map))
    return con.execute(sql.sql(dialect="duckdb")).fetchall()


def test_an_alternation_and_one_of_its_types_take_two_relationships(terms):  # noqa: F811
    """One junction's rows, told apart by type: the hop of KIND_OF may take one the hop of either
    type took, and ledger's KIND_OF and PART_OF of party are two."""
    edges = [
        ("customer", "KIND_OF", "party"),
        ("ledger", "PART_OF", "party"),
        ("ledger", "KIND_OF", "customer"),
        ("ledger", "KIND_OF", "party"),
    ]
    for first, second in (
        ("KIND_OF|PART_OF", "KIND_OF"),
        ("KIND_OF", "PART_OF"),
        ("KIND_OF|PART_OF", "KIND_OF|PART_OF"),
    ):
        got = _term_rows(
            terms,
            f"MATCH (a:GlossaryTerm)-[:{first}]->(b:GlossaryTerm)<-[:{second}]-(c:GlossaryTerm) "
            "RETURN a.name, b.name, c.name",
        )
        assert Counter(got) == Counter(
            (a, b, c)
            for a, t, b in edges
            for c, u, d in edges
            if b == d and (a, t) != (c, u) and t in first.split("|") and u in second.split("|")
        )


def test_a_sessions_two_relationships_between_one_pair_are_two(monkeypatch):
    """REQ-2176: each is a row with an id of its own, whichever label its ends are named by."""
    s = Session(monkeypatch, {})
    s.run("CREATE (a:A:X)-[:T]->(b:B), (a)-[:T]->(b), (:A)-[:T]->(:B)")
    for near, far in (("A", "A"), ("A", "X")):
        query = f"MATCH (x:{near})-[:T]->(b:B)<-[:T]-(y:{far}) RETURN count(*) AS n"
        assert s.run(query) == [{"n": 2}]
    apart = "MATCH (x:A)-[:T]->(b:B) MATCH (b)<-[:T]-(y:A) RETURN count(*) AS n"
    assert s.run(apart) == [{"n": 5}]


#: Each table of the fixture, and the column pairs its relationships register.
_TABLE_IDS = {name: table_id for table_id, (name, _columns) in COLUMNS.items()}


def _registered(columns: tuple[str, ...]) -> set[tuple[int, int, str, str]]:
    pairs = set()
    for column in columns:
        if column in "ab":
            pairs.add((PAPERS, VENUES, column, "id"))
        else:
            pairs |= {(PAPERS, MV, "id", "paper_id"), (MV, VENUES, column, "id")}
    return pairs | {(b, a, y, x) for a, b, x, y in pairs}


@pytest.mark.parametrize("columns", [*PAIRS, ("a",), ("f",)])
@pytest.mark.parametrize(
    "pattern",
    [
        "MATCH (v:Venues)<-[:MOVES]-(p:Papers)-[:MOVES]->(w:Venues)",
        "MATCH (p:Papers)-[:MOVES]->(v:Venues)<-[:MOVES]-(q:Papers)",
        "MATCH (p:Papers) OPTIONAL MATCH (p)-[:MOVES]->(v:Venues)<-[:MOVES]-(q:Papers)",
    ],
)
def test_a_role_held_to_the_relationships_is_answered(columns, pattern):
    """REQ-603: that two relationships are two relates no table to another."""
    sql, _ = _sql(columns, f"{pattern} RETURN p.id, v.id")
    refused = join_guard.unrelated_tables(
        sqlglot.parse_one(sql, read="postgres"),
        resolve_table_id=lambda table: _TABLE_IDS.get(table.name),
        columns_of=lambda table_id: COLUMNS[table_id][1],
        registered=_registered(columns),
        exempt_table=lambda _table_id: False,
        same_remote_source=lambda _a, _b: False,
    )
    assert refused == []


@pytest.mark.parametrize("columns", PAIRS)
def test_two_hops_through_one_venue(con, columns):
    got = _answer(
        con,
        columns,
        "MATCH (p:Papers)-[:MOVES]->(v:Venues)<-[:MOVES]-(q:Papers) "
        "WHERE p.id <> q.id RETURN p.id, v.id, q.id",
    )
    edges = _edges(columns)
    assert Counter(got) == Counter(
        (p, v, q) for p, v, _ in edges for q, w, _ in edges if v == w and p != q
    )


def test_three_hops_of_three_relationships(con):
    columns = ("f", "a", "b")
    got = _answer(
        con,
        columns,
        "MATCH (p:Papers)-[:MOVES]->(u:Venues) MATCH (p)-[:MOVES]->(v:Venues) "
        "MATCH (p)-[:MOVES]->(w:Venues) RETURN p.id, u.id, v.id, w.id",
    )
    of: dict[int, list[int]] = {p: [] for p in PAPER_IDS}
    for p, v, _ in _edges(columns):
        of[p].append(v)
    assert Counter(got) == Counter(
        (p, u, v, w) for p, ends in of.items() for u in ends for v in ends for w in ends
    )


@pytest.mark.parametrize("columns", PAIRS)
def test_a_hop_between_two_nodes_held_and_one_from_a_new_node(con, columns):
    """Each was refused where its type had several relationships; a reading holds one of each."""
    edges = _edges(columns)
    between = _answer(
        con,
        columns,
        "MATCH (p:Papers)-[:MOVES]->(v:Venues) MATCH (p)-[:MOVES]->(v) RETURN p.id, v.id",
    )
    assert Counter(between) == Counter(
        (p, v) for p, v, _ in edges for q, w, _ in edges if (p, v) == (q, w)
    )
    beside = _answer(
        con,
        columns,
        "MATCH (p:Papers)-[:MOVES]->(v:Venues) MATCH (q:Papers)-[:MOVES]->(w:Venues) "
        "RETURN p.id, v.id, q.id, w.id",
    )
    assert Counter(beside) == Counter((p, v, q, w) for p, v, _ in edges for q, w, _ in edges)


@pytest.mark.parametrize("columns", PAIRS)
def test_the_relationship_is_the_one_its_row_was_read_by(con, columns):
    """The edge's properties are its own junction row's, and a foreign key's edge has none."""
    got = _answer(con, columns, "MATCH (p:Papers)-[r:MOVES]->(v:Venues) RETURN p.id, v.id, r")
    assert all(r.type == "MOVES" and r.end_node.id == f"Shop:Venues|{v}" for _, v, r in got)
    junction_rows = {row[0]: (row[1], row[2], row[3]) for row in ROWS[MV]}
    held = Counter((p, v, r.properties.get("id")) for p, v, r in got)
    expected: Counter = Counter()
    for column in columns:
        if column in "ab":
            expected += Counter((p, v, None) for p, v, _ in _edges((column,)))
        else:
            end = 1 if column == "f" else 2
            expected += Counter((m[0], m[end], i) for i, m in junction_rows.items())
    assert held == expected


def test_a_condition_on_the_relationship_reads_its_own_property(con):
    """A foreign key's edge has no property, so a condition on one keeps the junction's alone."""
    got = _answer(
        con, ("f", "b"), "MATCH (p:Papers)-[r:MOVES]->(v:Venues) WHERE r.g = 3 RETURN p.id, v.id"
    )
    assert got == [(10, 1)]


@pytest.mark.parametrize("columns", PAIRS)
def test_subpatterns_read_every_relationship(con, columns):
    edges = _edges(columns)
    counted = _answer(
        con, columns, "MATCH (p:Papers) RETURN p.id, COUNT { (p)-[:MOVES]->(v:Venues) } AS n"
    )
    assert dict(counted) == {p: sum(q == p for q, _, _ in edges) for p in PAPER_IDS}
    both_two = _answer(
        con,
        columns,
        "MATCH (p:Papers) WHERE EXISTS { MATCH (p)-[:MOVES]->(v:Venues) "
        "MATCH (p)-[:MOVES]->(w:Venues) WHERE v.id = 2 AND w.id = 2 } RETURN p.id",
    )
    assert sorted(both_two) == sorted({(p,) for p, v, _ in edges if v == 2})


@pytest.mark.parametrize("columns", PAIRS)
def test_a_path_of_two_hops_holds_the_relationships_it_was_read_by(con, columns):
    got = _answer(
        con,
        columns,
        "MATCH x = (v:Venues)<-[:MOVES]-(p:Papers)-[:MOVES]->(w:Venues) RETURN x, v.id, w.id",
    )
    ends = [
        (x.edges[0].end_node.properties["id"], x.edges[1].end_node.properties["id"], v, w)
        for x, v, w in got
    ]
    assert all(first == v and last == w for first, last, v, w in ends)
    # Two edges of a paper, never one twice (#443).
    assert Counter((v, w) for _, v, w in got) == Counter(
        (v, w) for _, v, w in _from_one_paper(columns, one_match=True)
    )


def test_distinct_is_distinct_over_every_relationship(con):
    got = _answer(
        con, ("a", "b"), "MATCH (p:Papers)-[:MOVES]->(v:Venues) RETURN DISTINCT p.id, v.id"
    )
    assert sorted(got) == [(10, 1), (10, 2), (11, 1), (11, 2), (12, 3)]


@pytest.mark.parametrize("columns", PAIRS)
@pytest.mark.parametrize(
    ("returned", "answer"),
    [
        # A key returned, one not returned, one read through a name the RETURN gives.
        ("v.id AS at, p.id ORDER BY v.id DESC, p.id", lambda p, v: (v, p)),
        ("p.id ORDER BY v.id DESC, p.id", lambda p, v: (p,)),
        ("v.id AS v, p.id AS x ORDER BY v * 100 - x DESC", lambda p, v: (v, p)),
        ("{at: v.id} AS m ORDER BY m.at DESC, p.id", lambda p, v: ({"at": v},)),
    ],
)
def test_order_by_orders_the_rows_of_every_relationship(con, columns, returned, answer):
    """Issue #419: the key reads a pattern's variable, which each relationship's rows have and
    the rows put together have not."""
    match = f"MATCH (p:Papers)-[:MOVES]->(v:Venues) RETURN {returned}"
    ordered = sorted(((p, v) for p, v, _ in _edges(columns)), key=lambda e: (-e[1], e[0]))
    expected = [answer(p, v) for p, v in ordered]
    assert _answer(con, columns, match) == expected
    assert _answer(con, columns, f"{match} SKIP 1 LIMIT 3") == expected[1:4]


def test_order_by_a_nodes_property_answers_the_node_alone(con):
    got = _answer(
        con,
        ("a", "b"),
        "MATCH (p:Papers)-[r:MOVES]->(v:Venues) RETURN v, r ORDER BY v.name DESC, p.id LIMIT 3",
    )
    assert [(v.properties["name"], r.start_node.properties["id"]) for v, r in got] == [
        ("z", 12),
        ("z", 12),
        ("y", 10),
    ]
    _sql_text, graph_vars = _sql(
        ("a", "b"), "MATCH (p:Papers)-[:MOVES]->(v:Venues) RETURN v ORDER BY v.name"
    )
    assert set(graph_vars) == {"v"}


def test_order_by_a_property_one_relationship_has(con):
    """The foreign key has no g: its rows' key is null, which sorts last ascending."""
    got = _answer(
        con,
        ("a", "f"),
        "MATCH (p:Papers)-[r:MOVES]->(v:Venues) RETURN p.id, r.g ORDER BY r.g, p.id",
    )
    edges = _edges(("a", "f"))
    assert got == sorted(((p, g) for p, _, g in edges), key=lambda e: (e[1] is None, e[1], e[0]))


def test_distinct_rows_of_every_relationship_are_ordered(con):
    got = _answer(
        con,
        ("a", "b"),
        "MATCH (p:Papers)-[:MOVES]->(v:Venues) RETURN DISTINCT v.id ORDER BY v.id DESC LIMIT 2",
    )
    assert got == [(3,), (2,)]


def test_the_first_part_of_a_union_is_ordered_before_the_next_is_added(con):
    got = _answer(
        con,
        ("a", "b"),
        "MATCH (p:Papers)-[:MOVES]->(v:Venues) RETURN p.id AS id ORDER BY v.id DESC LIMIT 1 "
        "UNION ALL MATCH (v:Venues) RETURN v.id AS id",
    )
    assert sorted(got) == [(1,), (2,), (3,), (12,)]


@pytest.mark.parametrize("columns", PAIRS)
def test_rows_combined_over_several_relationships_are_combined_together(con, columns):
    """Each relationship's rows are read apart and put together before a clause combines them
    (test_cypher_aggregates_over_hops)."""
    edges = _edges(columns)
    hop = "MATCH (p:Papers)-[:MOVES]->(v:Venues)"
    per_venue = Counter(Counter(v for _, v, _ in edges).items())
    papers = Counter((p,) for p in {p for p, _, _ in edges})
    for rest, expected in {
        "RETURN count(*)": Counter([(len(edges),)]),
        "RETURN v.id, count(p) AS n": per_venue,
        "WITH v, count(p) AS n RETURN v.id, n": per_venue,
        "WITH DISTINCT p RETURN p.id": papers,
    }.items():
        assert Counter(_answer(con, columns, f"{hop} {rest}")) == expected
    (one,) = _answer(con, columns, f"{hop} WITH p LIMIT 1 RETURN p.id")
    assert one in papers


def test_an_aggregate_in_order_by_alone_is_refused_by_name():
    """The rows are not grouped, so there is none to order by (openCypher refuses it)."""
    for columns in (("a",), ("a", "b")):
        with pytest.raises(CypherTranslateError, match="An aggregate in ORDER BY"):
            _sql(columns, "MATCH (p:Papers)-[:MOVES]->(v:Venues) RETURN v.id ORDER BY count(p)")
