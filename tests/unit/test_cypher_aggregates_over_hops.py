# Copyright (c) 2026 Kenneth Stott
# Canary: 001990fc-b0bd-4b45-9431-5873608da062
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Rows combined over a hop several relationships serve: an aggregate, a WITH that picks rows, and
an OPTIONAL MATCH read the edges of every relationship of the type together. Each statement is
compiled as a Cypher read is and run on DuckDB; the rows expected are worked out from the edges the
tables hold (test_cypher_hops_of_one_type)."""

# Requirements: REQ-345, REQ-347, REQ-348

from __future__ import annotations

import asyncio
from collections import Counter, defaultdict

import pytest
import sqlglot
from rdflib import Literal

from provisa.compiler.context import build_context
from provisa.compiler.introspect import ColumnMetadata
from provisa.compiler.schema_gen import SchemaInput
from provisa.core import engine_memory
from provisa.cypher.parser import parse_cypher
from provisa.gql.assembler import assemble_rows
from provisa.gql.graph_rewriter import apply_graph_rewrites
from provisa.gql.label_map import CypherLabelMap
from provisa.gql.translator import cypher_to_sql
from provisa.sparql_query.results import rdf_term
from provisa.sparql_query.vocabulary import column_iri

from tests.unit import node_numbers_in_duckdb
from tests.unit.test_cypher_hops_of_one_type import (
    PAIRS,
    PAPER_IDS,
    ROWS,
    VENUES,
    _answer,
    _edges,
    _sql,
    con,  # noqa: F401, F811
)
from tests.unit.test_rdf_export import (
    _MOVED,
    _MOVES,
    BASE,
    ORDER,
    _end,
    _moves_model,
)

HOP = "MATCH (p:Papers)-[r:MOVES]->(v:Venues)"
NAMES = dict(ROWS[VENUES])
#: One relationship, where each query is answered without putting readings together, and several.
COLUMNS = [("a",), ("f",), *PAIRS, ("f", "a", "b")]


def _held(columns) -> list[int]:
    """The g of each edge whose relationship holds it as a property: one by the junction's own
    column f (a relationship does not hold the column it joins by, and a foreign key holds none)."""
    return [g for _, _, g in _edges([c for c in columns if c == "f"]) if g is not None]


def _by(columns, key, value):
    groups = defaultdict(list)
    for edge in _edges(columns):
        groups[key(edge)].append(value(edge))
    return groups


# --- an aggregate in RETURN ---------------------------------------------------------------------


@pytest.mark.parametrize("columns", COLUMNS)
def test_one_row_counts_every_edge(con, columns):  # noqa: F811
    edges = _edges(columns)
    got = _answer(
        con,
        columns,
        f"{HOP} RETURN count(*), count(p), count(r), count(DISTINCT p), count(DISTINCT v), "
        "sum(v.id), avg(v.id), min(v.name), max(p.id)",
    )
    venues = [v for _, v, _ in edges]
    assert got == [
        (
            len(edges),
            len(edges),
            len(edges),
            len({p for p, _, _ in edges}),
            len(set(venues)),
            sum(venues),
            pytest.approx(sum(venues) / len(venues)),
            min(NAMES[v] for v in venues),
            max(p for p, _, _ in edges),
        )
    ]


@pytest.mark.parametrize("columns", COLUMNS)
def test_a_group_holds_the_edges_of_every_relationship(con, columns):  # noqa: F811
    groups = _by(columns, lambda e: e[1], lambda e: e[0])
    got = _answer(con, columns, f"{HOP} RETURN v.id, count(p) AS n, collect(p.id) AS papers")
    assert sorted((v, n, sorted(ps)) for v, n, ps in got) == sorted(
        (v, len(ps), sorted(ps)) for v, ps in groups.items()
    )


@pytest.mark.parametrize("columns", COLUMNS)
def test_a_group_is_ordered_and_cut_over_every_relationship(con, columns):  # noqa: F811
    groups = _by(columns, lambda e: e[1], lambda e: e[0])
    ordered = sorted(((len(ps), v) for v, ps in groups.items()), key=lambda g: (-g[0], g[1]))
    rest = "RETURN v.id, count(p) AS n ORDER BY count(p) DESC, v.id SKIP 1 LIMIT 1"
    assert _answer(con, columns, f"{HOP} {rest}") == [(v, n) for n, v in ordered][1:2]


@pytest.mark.parametrize("columns", COLUMNS)
def test_a_node_and_a_relationship_are_grouped_by_and_collected(con, columns):  # noqa: F811
    groups = _by(columns, lambda e: e[1], lambda e: e[0])
    for v, n, rels in _answer(con, columns, f"{HOP} RETURN v, count(*) AS n, collect(r) AS rels"):
        assert v.label == "Shop:Venues" and v.properties["name"] == NAMES[v.properties["id"]]
        assert n == len(groups[v.properties["id"]]) == len(rels)
        assert {r.type for r in rels} == {"MOVES"}
        starts = sorted(r.start_node.properties["id"] for r in rels)
        assert starts == sorted(groups[v.properties["id"]])
    # One node carried alone is a node too.
    ((nodes,),) = _answer(con, columns, f"{HOP} RETURN collect(v) AS nodes")
    assert Counter(v.properties["id"] for v in nodes) == Counter(v for _, v, _ in _edges(columns))
    assert {v.label for v in nodes} == {"Shop:Venues"}


@pytest.mark.parametrize("columns", COLUMNS)
def test_a_relationships_property_is_aggregated_where_it_has_one(con, columns):  # noqa: F811
    """A foreign key's edge has no property: null, which an aggregate leaves out."""
    held = _held(columns)
    got = _answer(con, columns, f"{HOP} RETURN sum(r.g) AS s, count(r.g) AS n, type(r) AS t")
    assert got == [(sum(held) if held else None, len(held), "MOVES")]


@pytest.mark.parametrize("columns", PAIRS)
def test_functions_of_the_pattern_beside_an_aggregate(con, columns):  # noqa: F811
    edges = _edges(columns)
    numbers = node_numbers_in_duckdb.register(con)
    got = _answer(
        con, columns, f"{HOP} RETURN id(v), labels(v), startNode(r).id AS s, count(*) + 1 AS n"
    )
    key_of = {number: int(identity.split("|")[1]) for identity, number in numbers.items()}
    assert {(key_of[v], s): n for v, _labels, s, n in got} == {
        (v, p): n + 1 for (p, v), n in Counter((p, v) for p, v, _ in edges).items()
    }
    assert {tuple(labels) for _, labels, _, _ in got} == {("Shop:Venues",)}


@pytest.mark.parametrize("columns", PAIRS)
def test_two_hops_count_every_combination(con, columns):  # noqa: F811
    edges = _edges(columns)
    pairs = Counter(p for p, _, _ in edges for q, _, _ in edges if p == q)
    got = _answer(
        con,
        columns,
        f"{HOP} MATCH (p)-[:MOVES]->(w:Venues) RETURN p.id, count(*)",
    )
    assert dict(got) == dict(pairs)


@pytest.mark.parametrize("columns", PAIRS)
def test_an_aggregate_over_a_hop_between_two_nodes_held(con, columns):  # noqa: F811
    edges = _edges(columns)
    got = _answer(con, columns, f"{HOP} MATCH (p)-[:MOVES]->(v) RETURN count(*)")
    assert got == [(sum(a[:2] == b[:2] for a in edges for b in edges),)]


@pytest.mark.parametrize("columns", PAIRS)
def test_a_paths_length_is_aggregated(con, columns):  # noqa: F811
    edges = _edges(columns)
    # Two edges of a paper, never one twice: a MATCH takes a relationship once (issue #443).
    pairs = sum(a[0] == b[0] and i != j for i, a in enumerate(edges) for j, b in enumerate(edges))
    got = _answer(
        con,
        columns,
        "MATCH x = (v:Venues)<-[:MOVES]-(p:Papers)-[:MOVES]->(w:Venues) "
        "RETURN count(x), sum(length(x)), collect(x) AS xs",
    )
    assert got[0][:2] == (pairs, 2 * pairs)
    assert len(got[0][2]) == pairs


def test_an_empty_match_counts_none(con):  # noqa: F811
    got = _answer(con, ("a", "f"), f"{HOP} WHERE p.id > 99 RETURN count(*), sum(v.id)")
    assert got == [(0, None)]


@pytest.mark.parametrize("columns", PAIRS)
def test_a_parameter_and_an_unwind_are_read_beside_the_hop(con, columns):  # noqa: F811
    got = _answer(con, columns, f"{HOP} UNWIND [1, 2] AS x RETURN x, count(*) ORDER BY x")
    assert got == [(1, len(_edges(columns))), (2, len(_edges(columns)))]


# --- a WITH that combines rows ------------------------------------------------------------------


@pytest.mark.parametrize("columns", COLUMNS)
def test_a_with_aggregates_every_relationship(con, columns):  # noqa: F811
    groups = _by(columns, lambda e: e[1], lambda e: e[0])
    got = _answer(con, columns, f"{HOP} WITH v, count(p) AS n WHERE n > 1 RETURN v.name, n")
    assert Counter(got) == Counter((NAMES[v], len(ps)) for v, ps in groups.items() if len(ps) > 1)


@pytest.mark.parametrize("columns", COLUMNS)
def test_a_with_distinct_keeps_one_row_of_each(con, columns):  # noqa: F811
    edges = _edges(columns)
    distinct = _answer(con, columns, f"{HOP} WITH DISTINCT p RETURN p.id")
    assert sorted(distinct) == sorted({(p,) for p, _, _ in edges})
    assert _answer(con, columns, f"{HOP} WITH DISTINCT p RETURN count(p)") == [(len(distinct),)]


@pytest.mark.parametrize("columns", COLUMNS)
def test_a_with_picks_its_rows_over_every_relationship(con, columns):  # noqa: F811
    edges = sorted(((v, p) for p, v, _ in _edges(columns)), reverse=True)
    got = _answer(
        con,
        columns,
        f"{HOP} WITH p, v ORDER BY v.id DESC, p.id DESC SKIP 1 LIMIT 2 RETURN v.id, p.id",
    )
    assert Counter(got) == Counter(edges[1:3])
    assert len(_answer(con, columns, f"{HOP} WITH p LIMIT 2 RETURN p.id")) == 2


@pytest.mark.parametrize("columns", PAIRS)
def test_a_collect_keeps_the_order_of_the_with_before_it(con, columns):  # noqa: F811
    ordered = sorted((p for p, _, _ in _edges(columns)), reverse=True)
    got = _answer(con, columns, f"{HOP} WITH p.id AS x ORDER BY x DESC RETURN collect(x)")
    assert got == [(ordered,)]


@pytest.mark.parametrize("columns", PAIRS)
def test_a_hop_after_an_aggregating_with_and_an_aggregate_over_it(con, columns):  # noqa: F811
    edges = _edges(columns)
    degree = Counter(p for p, _, _ in edges)
    hop = f"{HOP} WITH p, count(v) AS n MATCH (p)-[:MOVES]->(w:Venues)"
    got = _answer(con, columns, f"{hop} RETURN p.id, n, w.id")
    assert Counter(got) == Counter((p, degree[p], w) for p, w, _ in edges)
    got = _answer(con, columns, f"{hop} RETURN p.id, n, count(w)")
    assert Counter(got) == Counter((p, n, n) for p, n in degree.items())


@pytest.mark.parametrize("columns", PAIRS)
def test_a_relationship_is_carried_through_a_with_that_combines(con, columns):  # noqa: F811
    edges = _edges(columns)
    got = _answer(con, columns, f"{HOP} WITH DISTINCT p, r RETURN p.id, r.g, type(r)")
    assert {row[0] for row in got} == {p for p, _, _ in edges}
    assert sorted(g for _, g, _ in got if g is not None) == sorted(_held(columns))
    assert {row[2] for row in got} == {"MOVES"}


@pytest.mark.parametrize("columns", PAIRS)
def test_a_subquery_combines_every_relationship(con, columns):  # noqa: F811
    degree = Counter(p for p, _, _ in _edges(columns))
    got = _answer(
        con,
        columns,
        "MATCH (p:Papers) CALL { WITH p MATCH (p)-[:MOVES]->(v:Venues) RETURN count(v) AS n } "
        "RETURN p.id, n",
    )
    assert dict(got) == {p: degree[p] for p in PAPER_IDS}


def test_the_rows_are_read_once_per_relationship_and_combined_once():
    """Each stage's hops are read by each of their relationships; the clause after reads the rows
    put together, and a type of one relationship is read as it was."""
    count = f"{HOP} RETURN count(*)"
    assert [_sql(c, count)[0].count("SELECT") for c in [("a",), ("a", "b"), ("f", "a", "b")]] == [
        1,
        3,
        4,
    ]


# --- OPTIONAL MATCH -----------------------------------------------------------------------------


def _optional(columns, keep=lambda p, v: True) -> Counter:
    """(paper, venue) of each edge kept, and (paper, None) for a paper with none."""
    rows: Counter = Counter()
    for p in PAPER_IDS:
        ends = [v for q, v, _ in _edges(columns) if q == p and keep(p, v)]
        rows.update([(p, v) for v in ends] or [(p, None)])
    return rows


OPTIONAL = "MATCH (p:Papers) OPTIONAL MATCH (p)-[r:MOVES]->(v:Venues)"


@pytest.mark.parametrize("columns", COLUMNS)
def test_an_optional_hop_answers_every_edge_or_one_row_of_nulls(con, columns):  # noqa: F811
    got = _answer(con, columns, f"{OPTIONAL} RETURN p.id, v.id")
    assert Counter(got) == _optional(columns)


@pytest.mark.parametrize("columns", COLUMNS)
def test_an_optional_hops_where_conditions_the_match(con, columns):  # noqa: F811
    got = _answer(con, columns, f"{OPTIONAL} WHERE v.id > 1 AND p.id < 12 RETURN p.id, v.id")
    assert Counter(got) == _optional(columns, lambda p, v: v > 1 and p < 12)


@pytest.mark.parametrize("columns", COLUMNS)
def test_an_optional_hop_is_aggregated(con, columns):  # noqa: F811
    rows = _optional(columns)
    expected = {
        p: (
            sum(n for (q, _), n in rows.items() if q == p),
            sum(n for (q, v), n in rows.items() if q == p and v is not None),
        )
        for p in PAPER_IDS
    }
    got = _answer(con, columns, f"{OPTIONAL} RETURN p.id, count(*), count(v), count(r)")
    assert {p: (n, v) for p, n, v, _ in got} == expected
    assert {p: r for p, _, _, r in got} == {p: v for p, (_, v) in expected.items()}


@pytest.mark.parametrize("columns", COLUMNS)
def test_an_optional_relationship_is_null_where_none_matched(con, columns):  # noqa: F811
    got = _answer(con, columns, f"{OPTIONAL} RETURN p.id, v, r")
    assert Counter((p, None if r is None else r.end_node.properties["id"]) for p, _, r in got) == (
        _optional(columns)
    )
    assert all((v is None or v.properties["id"] is None) == (r is None) for _, v, r in got)


@pytest.mark.parametrize("columns", PAIRS)
def test_two_optional_hops_each_answer_their_own(con, columns):  # noqa: F811
    one = _optional(columns, lambda p, v: v < 3)
    other = _optional(columns, lambda p, v: v > 1)
    got = _answer(
        con,
        columns,
        "MATCH (p:Papers) OPTIONAL MATCH (p)-[:MOVES]->(v:Venues) WHERE v.id < 3 "
        "OPTIONAL MATCH (p)-[:MOVES]->(w:Venues) WHERE w.id > 1 RETURN p.id, v.id, w.id",
    )
    expected: Counter = Counter()
    for (p, v), n in one.items():
        for (q, w), m in other.items():
            if p == q:
                expected[(p, v, w)] += n * m
    assert Counter(got) == expected


@pytest.mark.parametrize("columns", PAIRS)
def test_an_optional_pattern_of_two_hops_matches_whole_or_not_at_all(con, columns):  # noqa: F811
    edges = _edges(columns)
    expected: Counter = Counter()
    for p in PAPER_IDS:
        rows = [(p, v, q) for s, v, _ in edges if s == p for q, w, _ in edges if w == v and q != p]
        expected.update(rows or [(p, None, None)])
    got = _answer(
        con,
        columns,
        "MATCH (p:Papers) OPTIONAL MATCH (p)-[:MOVES]->(v:Venues)<-[:MOVES]-(q:Papers) "
        "WHERE q.id <> p.id RETURN p.id, v.id, q.id",
    )
    assert Counter(got) == expected


@pytest.mark.parametrize("columns", PAIRS)
@pytest.mark.parametrize("rel", ["", "r"])
def test_an_optional_hop_between_two_nodes_held(con, columns, rel):  # noqa: F811
    edges = Counter((p, v) for p, v, _ in _edges(columns))
    held = "MATCH (p:Papers), (v:Venues) OPTIONAL MATCH"
    got = _answer(con, columns, f"{held} (p)-[{rel}:MOVES]->(v) RETURN p.id, v.id")
    assert Counter(got) == Counter({(p, v): edges[(p, v)] or 1 for p in PAPER_IDS for v in NAMES})
    if rel:
        got = _answer(
            con, columns, f"{held} (p)-[r:MOVES]->(v) WHERE v.id > 1 RETURN p.id, v.id, count(r)"
        )
        assert {(p, v): n for p, v, n in got} == {
            (p, v): edges[(p, v)] if v > 1 else 0 for p in PAPER_IDS for v in NAMES
        }


@pytest.mark.parametrize("columns", PAIRS)
def test_a_statement_that_opens_with_an_optional_match(con, columns):  # noqa: F811
    edges = _edges(columns)
    opening = "OPTIONAL MATCH (p:Papers)-[:MOVES]->(v:Venues)"
    got = _answer(con, columns, f"{opening} RETURN p.id, v.id")
    assert Counter(got) == Counter((p, v) for p, v, _ in edges)
    assert _answer(con, columns, f"{opening} WHERE p.id > 99 RETURN p.id, v.id") == [(None, None)]
    assert _answer(con, columns, f"{opening} WHERE p.id > 99 RETURN count(*), count(v)") == [(1, 0)]


@pytest.mark.parametrize("columns", PAIRS)
def test_an_optional_hop_after_a_with_and_a_match_after_it(con, columns):  # noqa: F811
    got = _answer(
        con,
        columns,
        "MATCH (p:Papers) WITH p WHERE p.id > 10 OPTIONAL MATCH (p)-[:MOVES]->(v:Venues) "
        "WITH p, v MATCH (p)-[:MOVES]->(w:Venues) RETURN p.id, v.id, w.id",
    )
    edges = _edges(columns)
    assert Counter(got) == Counter(
        (p, v, w) for p, v, _ in edges for q, w, _ in edges if p == q and p > 10
    )


@pytest.mark.parametrize("columns", PAIRS)
def test_an_optional_match_in_a_subquery(con, columns):  # noqa: F811
    got = _answer(
        con,
        columns,
        "MATCH (p:Papers) CALL { WITH p OPTIONAL MATCH (p)-[:MOVES]->(v:Venues) "
        "RETURN v.id AS at } RETURN p.id, at",
    )
    assert Counter(got) == _optional(columns)


# --- an undirected hop of a self-referential type ----------------------------------------------

#: People, and the edges of KNOWS between them: a foreign key (boss), a second one (mentor), and a
#: table of pairs. Person 4 is their own boss: one edge, which an undirected hop reads once.
PEOPLE = {1: (None, 2), 2: (1, 1), 3: (1, None), 4: (4, 3), 5: (None, None)}
KNOWN = [(1, 1, 2), (2, 3, 5), (3, 5, 5)]
KINDS = [("boss",), ("pair",), ("boss", "mentor"), ("pair", "boss")]


def _known(kinds) -> list[tuple[int, int]]:
    out = [(p, at[0]) for p, at in PEOPLE.items() if "boss" in kinds and at[0]]
    out += [(p, at[1]) for p, at in PEOPLE.items() if "mentor" in kinds and at[1]]
    return out + ([(x, y) for _, x, y in KNOWN] if "pair" in kinds else [])


def _around(kinds) -> dict[int, list[int]]:
    """Each person's neighbours, an edge read from either end."""
    ends = _known(kinds)
    back = [(b, a) for a, b in ends if a != b]
    return {p: [b for a, b in ends + back if a == p] for p in PEOPLE}


def _people_map(kinds) -> CypherLabelMap:
    columns = {1: ("people", ["id", "boss", "mentor"]), 2: ("known", ["id", "x", "y"])}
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
        for table_id, (name, cols) in columns.items()
    ]
    relationships = []
    for rel_id, kind in enumerate(kinds, 1):
        relationships.append(
            {
                "id": rel_id,
                "source_table_id": 1,
                "target_table_id": 1,
                "source_column": kind,
                "target_column": "id",
                "cardinality": "many-to-one",
                "alias": "KNOWS",
                "graphql_alias": f"knows{rel_id}",
            }
        )
        if kind == "pair":
            relationships[-1] |= {
                "source_column": "id",
                "via_table_id": 2,
                "via_source_column": "x",
                "via_target_column": "y",
                "via_label_source": "fixed",
            }
    si = SchemaInput(
        tables=tables,
        relationships=relationships,
        column_types={
            t: [ColumnMetadata(column_name=c, data_type="integer", is_nullable=True) for c in cols]
            for t, (_name, cols) in columns.items()
        },
        naming_rules=[],
        role={"id": "admin", "capabilities": ["query_development"], "domain_access": ["*"]},
        domains=[{"id": "shop", "description": "Shop"}],
    )
    return CypherLabelMap.from_schema(build_context(si), domain_access=["*"], all_tables=tables)


@pytest.fixture(scope="module")
def people():
    db = engine_memory.connect()
    db.execute("ATTACH ':memory:' AS pg")
    db.execute("CREATE SCHEMA pg.public")
    db.execute("CREATE TABLE pg.public.people (id INTEGER, boss INTEGER, mentor INTEGER)")
    db.execute("CREATE TABLE pg.public.known (id INTEGER, x INTEGER, y INTEGER)")
    for p, (boss, mentor) in PEOPLE.items():
        db.execute("INSERT INTO pg.public.people VALUES (?, ?, ?)", [p, boss, mentor])
    db.executemany("INSERT INTO pg.public.known VALUES (?, ?, ?)", KNOWN)
    return db


def _among(db, kinds, query: str) -> list[tuple]:
    label_map = _people_map(kinds)
    sql, _, graph_vars = cypher_to_sql(parse_cypher(query), label_map, {})
    text = apply_graph_rewrites(sql, graph_vars, label_map).sql(dialect="postgres")
    cur = db.execute(sqlglot.transpile(text, read="postgres", write="duckdb")[0])
    names = [d[0] for d in cur.description]
    rows = [dict(zip(names, r)) for r in cur.fetchall()]
    return [tuple(r.values()) for r in assemble_rows(rows, graph_vars)]


@pytest.mark.parametrize("kinds", KINDS)
def test_an_undirected_hop_reads_each_edge_from_either_end(people, kinds):
    around = _around(kinds)
    hop = "MATCH (a:People)-[:KNOWS]-(b:People)"
    got = _among(people, kinds, f"{hop} RETURN a.id, b.id")
    assert Counter(got) == Counter((a, b) for a, bs in around.items() for b in bs)
    assert _among(people, kinds, f"{hop} RETURN count(*)") == [(sum(map(len, around.values())),)]
    got = _among(people, kinds, f"{hop} RETURN a.id, count(b) AS n, sum(b.id)")
    assert {a: rest for a, *rest in got} == {
        a: [len(bs), sum(bs)] for a, bs in around.items() if bs
    }
    got = _among(people, kinds, f"{hop} WITH DISTINCT a RETURN a.id")
    assert Counter(got) == Counter((a,) for a, bs in around.items() if bs)
    got = _among(people, kinds, f"{hop} WITH a, b ORDER BY a.id, b.id LIMIT 3 RETURN a.id, b.id")
    assert Counter(got) == Counter(sorted((a, b) for a, bs in around.items() for b in bs)[:3])


@pytest.mark.parametrize("kinds", KINDS)
def test_an_optional_undirected_hop(people, kinds):
    around = _around(kinds)
    hop = "MATCH (a:People) OPTIONAL MATCH (a)-[:KNOWS]-(b:People)"
    got = _among(people, kinds, f"{hop} RETURN a.id, b.id")
    assert Counter(got) == Counter((a, b) for a, bs in around.items() for b in bs or [None])
    got = _among(people, kinds, f"{hop} RETURN a.id, count(b)")
    assert dict(got) == {a: len(bs) for a, bs in around.items()}
    got = _among(people, kinds, f"{hop} WHERE b.id > 2 RETURN a.id, count(b)")
    assert dict(got) == {a: sum(b > 2 for b in bs) for a, bs in around.items()}


@pytest.mark.parametrize("kinds", KINDS)
def test_a_directed_hop_of_a_self_referential_type(people, kinds):
    hop = "MATCH (a:People)-[:KNOWS]->(b:People)"
    got = _among(people, kinds, f"{hop} RETURN b.id, count(a)")
    assert dict(got) == dict(Counter(b for _, b in _known(kinds)))


# --- SPARQL ---------------------------------------------------------------------------------------


def _asked(ways, names: str, query: str) -> list[tuple]:
    """The columns ``names`` of a SPARQL query's rows over the export's model, an IRI of an
    instance read as its key and a literal as its value."""

    def value(held):
        if not isinstance(held, dict):
            return held
        term = rdf_term(held, BASE)
        return term.toPython() if isinstance(term, Literal) else _end(term)

    model = _moves_model(*ways)
    text = f"PREFIX c: <{column_iri(BASE, 'shop', 'customers', '')}> {query}"
    text = text.replace(":moves", f"<{_MOVES}>").replace(":Order", f"<{ORDER}>")
    return [tuple(value(row[n]) for n in names) for row in asyncio.run(model.run(text))]


@pytest.fixture(autouse=True)
def public_url(monkeypatch):
    monkeypatch.setenv("PROVISA_PUBLIC_URL", BASE)


@pytest.mark.parametrize("ways", _MOVED)
def test_sparql_aggregates_every_relationship(ways):
    edges = _MOVED[ways]
    hop = "?s a :Order ; :moves ?o"
    assert _asked(ways, "n", f"SELECT (COUNT(*) AS ?n) WHERE {{ {hop} }}") == [(len(edges),)]
    assert _asked(ways, "n", f"SELECT (COUNT(DISTINCT ?o) AS ?n) WHERE {{ {hop} }}") == [
        (len({o for _, o in edges}),)
    ]
    per = Counter(o for _, o in edges)
    grouped = f"SELECT ?o (COUNT(?s) AS ?n) WHERE {{ {hop} }} GROUP BY ?o"
    assert Counter(_asked(ways, "on", grouped)) == Counter(per.items())
    assert Counter(_asked(ways, "on", f"{grouped} HAVING (COUNT(?s) > 1)")) == Counter(
        (o, n) for o, n in per.items() if n > 1
    )
    ordered = _asked(ways, "on", f"{grouped} ORDER BY DESC(COUNT(?s)) ?o LIMIT 1")
    assert ordered == sorted(per.items(), key=lambda g: (-g[1], g[0]))[:1]


@pytest.mark.parametrize("ways", _MOVED)
def test_sparql_groups_by_a_property_of_the_far_end(ways):
    names = {7001: "a", 7002: "b", 7003: "c"}
    got = _asked(
        ways,
        "wn",
        "SELECT ?w (COUNT(?s) AS ?n) WHERE { ?s a :Order ; :moves ?o . ?o c:name ?w } GROUP BY ?w",
    )
    assert Counter(got) == Counter(Counter(names[o] for _, o in _MOVED[ways]).items())


@pytest.mark.parametrize("ways", _MOVED)
def test_a_sparql_optional_answers_every_edge_or_one_unbound_row(ways):
    edges = _MOVED[ways]
    hop = "?s a :Order OPTIONAL { ?s :moves ?o }"
    expected: Counter = Counter()
    for s in (8001, 8002, 8003):
        expected.update([(s, o) for t, o in edges if s == t] or [(s, None)])
    assert Counter(_asked(ways, "so", f"SELECT ?s ?o WHERE {{ {hop} }}")) == expected
    got = _asked(ways, "sn", f"SELECT ?s (COUNT(?o) AS ?n) WHERE {{ {hop} }} GROUP BY ?s")
    assert dict(got) == {s: sum(s == t for t, _ in edges) for s in (8001, 8002, 8003)}
