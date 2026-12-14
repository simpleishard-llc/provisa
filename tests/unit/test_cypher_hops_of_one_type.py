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
several hops every combination of them. Each statement is compiled as a Cypher read is and run on
DuckDB; the rows expected are enumerated from the edges the tables hold."""

# Requirements: REQ-345, REQ-347, REQ-348, REQ-1586

from __future__ import annotations

from collections import Counter

import pytest
import sqlglot

from provisa.compiler.context import build_context
from provisa.compiler.introspect import ColumnMetadata
from provisa.compiler.schema_gen import SchemaInput
from provisa.core import engine_memory
from provisa.cypher.parser import parse_cypher
from provisa.gql.assembler import assemble_rows
from provisa.gql.graph_rewriter import apply_graph_rewrites
from provisa.gql.label_map import CypherLabelMap
from provisa.gql.translator import cypher_to_sql
from provisa.gql.translator_types import CypherTranslateError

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


def _label_map(columns: tuple[str, ...]) -> CypherLabelMap:
    tables = [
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
    si = SchemaInput(
        tables=tables,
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
    return CypherLabelMap.from_schema(build_context(si), domain_access=["*"], all_tables=tables)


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


def _sql(columns: tuple[str, ...], query: str) -> tuple[str, dict]:
    label_map = _label_map(columns)
    sql, _, graph_vars = cypher_to_sql(parse_cypher(query), label_map, {})
    return apply_graph_rewrites(sql, graph_vars, label_map).sql(dialect="postgres"), graph_vars


def _answer(con, columns: tuple[str, ...], query: str) -> list[tuple]:
    sql, graph_vars = _sql(columns, query)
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


@pytest.mark.parametrize("columns", PAIRS)
@pytest.mark.parametrize(
    "pattern",
    [
        "MATCH (p:Papers)-[:MOVES]->(v:Venues) MATCH (p)-[:MOVES]->(w:Venues)",
        "MATCH (v:Venues)<-[:MOVES]-(p:Papers)-[:MOVES]->(w:Venues)",
        "MATCH (p:Papers)-[:MOVES]->(v:Venues) WITH p, v MATCH (p)-[:MOVES]->(w:Venues)",
    ],
)
def test_two_hops_answer_every_combination_of_their_relationships(con, columns, pattern):
    """#418: both hops read by a relationship other than the first as well."""
    got = _answer(con, columns, f"{pattern} RETURN p.id, v.id, w.id")
    edges = _edges(columns)
    assert Counter(got) == Counter((p, v, w) for p, v, _ in edges for q, w, _ in edges if p == q)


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
    edges = _edges(columns)
    assert len(got) == sum(p == q for p, _, _ in edges for q, _, _ in edges)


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
