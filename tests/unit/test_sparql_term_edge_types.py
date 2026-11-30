# Copyright (c) 2026 Kenneth Stott
# Canary: 7f2c9a14-3b6e-4d81-9e5a-c0d4b8a26f37
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A term link read over the ontology as the server seeds it (meta_relationship_seed_rows: one
relationship per term link type, each a type of the one _term_edges junction): the ontology
view's untyped term hop, run as Cypher and as its SPARQL export, answers only the links the rows
hold, each with its own type -- not every type between two linked terms."""

# Requirements: REQ-2136, REQ-1586

from __future__ import annotations

import pytest

from provisa.cypher.parser import parse_cypher
from provisa.gql.assembler import assemble_rows, take_cut
from provisa.gql.graph_rewriter import apply_graph_rewrites
from provisa.gql.translator import cypher_to_sql
from provisa.sparql_query.compiler import compile_sparql
from provisa.sparql_query.export import ir_to_sparql
from provisa.sparql_query.vocabulary import Grounding, build_vocabulary
from provisa.transpiler.transpile import transpile_to_duckdb
from tests.unit.test_cypher_meta_relationships import _type
from tests.unit.test_cypher_meta_relationships import meta as _seeded_meta

BASE = "https://data.example.com"

meta = _seeded_meta


@pytest.fixture(autouse=True)
def public_url(monkeypatch):
    monkeypatch.setenv("PROVISA_PUBLIC_URL", BASE)


def _term_label(lm) -> str:
    (label,) = [nm.label for nm in lm.nodes.values() if nm.table_name.startswith("_terms")]
    return label


def _vocabulary(lm):
    types = {
        (type_name, prop): _type(col)
        for type_name, nm in lm.nodes.items()
        for prop, col in nm.properties.items()
    }
    return build_vocabulary(lm, BASE, types, Grounding())


def _rows(con, ast, lm) -> list[dict]:
    sql, _, graph_vars = cypher_to_sql(ast, lm, {})
    sql = apply_graph_rewrites(sql, graph_vars, lm)
    cur = con.execute(transpile_to_duckdb(sql.sql(dialect="postgres"), generated=True))
    names = [d[0] for d in cur.description]
    return assemble_rows(take_cut([dict(zip(names, r)) for r in cur.fetchall()], []), graph_vars)


def _links_of_cypher(rows) -> set[tuple[int, str, int]]:
    return {
        (r["a"].properties["id"], r["r"].type, r["b"].properties["id"])
        for r in rows
        if r["r"] is not None
    }


def _links_of_sparql(rows) -> set[tuple[int, str, int]]:
    def key(v) -> int:
        (k,) = v["node"]["key"]
        return int(k)

    return {
        (key(r["a"]), r["r"]["iri"].removeprefix(f"{BASE}/vocab/rel/"), key(r["b"]))
        for r in rows
        if r["r"] is not None
    }


def _view_hop(label: str) -> str:
    """The ontology view's single untyped hop between the terms it draws (ontologyCypher.ts
    linkHop, every link type kept): terms 1, 2 and 3, of which 1 is a kind of 2 alone."""
    return (
        f"MATCH (a:{label}) WHERE a.id IN [1, 2, 3] "
        f"OPTIONAL MATCH (a)-[r]->(b:{label}) WHERE b.id IN [1, 2, 3] "
        "RETURN DISTINCT a, r, b"
    )


def test_the_seed_holds_one_kind_of_link_among_three_terms(meta):
    _lm, con = meta
    assert sorted(
        con.execute(
            'SELECT from_term_id, to_term_id, rel_type FROM provisa_admin.public."_term_edges_meta"'
        ).fetchall()
    ) == [(1, 2, "KIND_OF")]
    assert {
        r[0] for r in con.execute('SELECT id FROM provisa_admin.public."_terms_meta"').fetchall()
    } == {1, 2, 3}


def test_the_untyped_term_hop_as_cypher_reads_the_one_link(meta):
    lm, con = meta
    rows = _rows(con, parse_cypher(_view_hop(_term_label(lm)), lm), lm)
    assert _links_of_cypher(rows) == {(1, "KIND_OF", 2)}


def test_the_untyped_term_hop_as_sparql_reads_the_one_link_with_its_type(meta):
    lm, con = meta
    cypher = _view_hop(_term_label(lm))
    vocab = _vocabulary(lm)
    sparql = ir_to_sparql(parse_cypher(cypher, lm), vocab, lm)
    compiled = compile_sparql(sparql, vocab, lm)
    assert not compiled.empty, sparql
    assert _links_of_sparql(_rows(con, compiled.ast, lm)) == {(1, "KIND_OF", 2)}, sparql
