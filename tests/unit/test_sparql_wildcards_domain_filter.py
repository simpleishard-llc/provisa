# Copyright (c) 2026 Kenneth Stott
# Canary: efae1130-2613-4a0f-8733-9e596cdd3bc4
# Canary: placeholder
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A SPARQL wildcard reaches only the domains the navbar filter selects (REQ-2376).

A triple pattern with an unbound predicate or class, and a negated property path, land only on
tables of the selected domains and the system domains (ontology, meta, ops). A class or predicate
the query names is governed by the role alone. No selection -- an API client, another front door
-- is narrowed by nothing."""

# Requirements: REQ-2376

from __future__ import annotations

import duckdb
import pytest

from provisa.gql.graph_rewriter import apply_graph_rewrites
from provisa.gql.label_map import CypherLabelMap, NodeMapping, RelationshipMapping
from provisa.gql.translator import cypher_to_sql
from provisa.security.selected_domains import wildcards_within
from provisa.sparql_query.compiler import compile_sparql
from provisa.sparql_query.vocabulary import (
    Grounding,
    build_vocabulary,
    edge_iri,
    table_class_iri,
)
from provisa.transpiler.transpile import transpile_to_duckdb

BASE = "https://data.example.com"
SELECTED = frozenset({"pet_store", "shelter"})

#: (domain id, domain label, table label, table, the type relating a term to it)
_TABLES = [
    ("ontology", "Ontology", "Terms", "terms", None),
    ("pet_store", "PetStore", "Pets", "pets", "PET_TERM"),
    ("shelter", "Shelter", "Dogs", "dogs", "DOG_TERM"),
    ("finance", "Finance", "Orders", "orders", "ORDER_TERM"),
    ("meta", "Meta", "Tables", "tables_", "TABLE_TERM"),
    ("ops", "Ops", "Runs", "runs", "RUN_TERM"),
]
#: The tables an open pattern from a term reaches under the selection: the selected domains'
#: and the system domains'.
REACHED = {"pets", "dogs", "tables_", "runs"}


@pytest.fixture(autouse=True)
def public_url(monkeypatch):
    monkeypatch.setenv("PROVISA_PUBLIC_URL", BASE)


def _node(domain: str, domain_label: str, table_label: str, table: str, n: int) -> NodeMapping:
    return NodeMapping(
        label=f"{domain_label}:{table_label}",
        type_name=f"{domain_label}_{table_label}",
        domain_label=domain_label,
        table_label=table_label,
        table_id=n,
        source_id="src",
        id_column="id",
        pk_columns=["id"],
        catalog_name="cat",
        schema_name="public",
        table_name=table,
        properties={"id": "id", "name": "name"},
        physical_properties={"id": "id", "name": "name"},
        domain_id=domain,
    )


def _rel(rel_type: str, tgt: str) -> RelationshipMapping:
    return RelationshipMapping(
        rel_type=rel_type,
        source_label="Ontology_Terms",
        target_label=tgt,
        join_source_column="id",
        join_target_column="term_id",
        field_name=rel_type.lower(),
    )


@pytest.fixture
def model():
    """Terms (ontology) related to a row of each other table by a type each."""
    nodes = {
        f"{dl}_{tl}": _node(d, dl, tl, t, i)
        for i, (d, dl, tl, t, _r) in enumerate(_TABLES, start=1)
    }
    rels = {r: _rel(r, f"{dl}_{tl}") for _d, dl, tl, _t, r in _TABLES if r is not None}
    lm = CypherLabelMap(
        nodes=nodes,
        relationships=rels,
        domains={dl: [f"{dl}_{tl}"] for _d, dl, tl, _t, _r in _TABLES},
        nodes_by_table={tl: [f"{dl}_{tl}"] for _d, dl, tl, _t, _r in _TABLES},
    )
    lm.aliases = {k: [v] for k, v in rels.items()}
    types = {(label, prop): "varchar" for label, nm in nodes.items() for prop in nm.properties}
    vocab = build_vocabulary(lm, BASE, types, Grounding())
    con = duckdb.connect()
    con.execute("ATTACH ':memory:' AS cat")
    con.execute("CREATE SCHEMA cat.public")
    con.execute("CREATE TABLE cat.public.terms (id VARCHAR, name VARCHAR)")
    con.execute("INSERT INTO cat.public.terms VALUES ('29', 'term29')")
    for _d, _dl, _tl, table, _r in _TABLES[1:]:
        con.execute(f"CREATE TABLE cat.public.{table} (id VARCHAR, name VARCHAR, term_id VARCHAR)")
        con.execute(f"INSERT INTO cat.public.{table} VALUES ('1', '{table}1', '29')")
    return lm, vocab, con


def _sql(model, sparql: str, selection: frozenset[str] | None) -> str:
    lm, vocab, _con = model
    with wildcards_within(selection):
        compiled = compile_sparql(sparql, vocab, lm)
        assert compiled.ast is not None
        sql, _, graph_vars = cypher_to_sql(compiled.ast, lm, {})
        return apply_graph_rewrites(sql, graph_vars, lm).sql(dialect="postgres")


def _tables(model, sparql: str, selection: frozenset[str] | None) -> set[str]:
    """The tables the compiled query reads besides the terms, each checked to run on DuckDB."""
    sql = _sql(model, sparql, selection)
    model[2].execute(transpile_to_duckdb(sql, generated=True)).fetchall()
    return {t for _d, _dl, _tl, t, _r in _TABLES[1:] if f'"{t}"' in sql}


TERMS = table_class_iri(BASE, "ontology", "terms")
FROM_A_TERM = f"SELECT ?p ?o WHERE {{ ?t a <{TERMS}> . ?t ?p ?o }}"


def test_an_open_pattern_from_a_term_reaches_only_the_selected_and_system_domains(model):
    assert _tables(model, FROM_A_TERM, SELECTED) == REACHED


def test_an_open_pattern_with_no_selection_is_narrowed_by_nothing(model):
    assert _tables(model, FROM_A_TERM, None) == REACHED | {"orders"}


def test_an_unbound_subject_and_predicate_reach_only_the_selected_and_system_domains(model):
    assert _tables(model, "SELECT * WHERE { ?s ?p ?o }", SELECTED) == REACHED


def test_an_unbound_class_reaches_only_the_selected_and_system_domains(model):
    assert _tables(model, "SELECT ?s ?c WHERE { ?s a ?c }", SELECTED) == REACHED


def test_a_negated_path_reaches_only_the_selected_and_system_domains(model):
    query = f"SELECT ?o WHERE {{ ?t a <{TERMS}> . ?t !<{edge_iri(BASE, 'PET_TERM')}> ?o }}"
    assert _tables(model, query, SELECTED) == REACHED - {"pets"}


def test_an_explicit_predicate_outside_the_selection_follows_the_role(model):
    query = f"SELECT ?o WHERE {{ ?t <{edge_iri(BASE, 'ORDER_TERM')}> ?o }}"
    assert _tables(model, query, SELECTED) == {"orders"}


def test_an_explicit_class_outside_the_selection_follows_the_role(model):
    orders = table_class_iri(BASE, "finance", "orders")
    assert _tables(model, f"SELECT ?o ?p ?v WHERE {{ ?o a <{orders}> . ?o ?p ?v }}", SELECTED) == {
        "orders"
    }
