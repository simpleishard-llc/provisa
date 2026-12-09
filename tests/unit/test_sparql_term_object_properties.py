# Copyright (c) 2026 Kenneth Stott
# Canary: 30e2eac2-3707-4368-8cdd-19294eba19cd
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2163 (amended 2026-12-09): a term bound to a many-to-one key column whose target table
has a Class is an owl:ObjectProperty everywhere. ontology._axioms already states it one, ranging
over the Class; SPARQL's vocabulary serves it as an edge predicate over the key's relationship, so
its values are the referenced instances' IRIs, not literals, and a query on it joins to the
target's triples. A key column bound to a term the ontology does not state an object property
(its target has no Class) is a column predicate, with literal values, as before.

The model (tests.unit.test_sparql_compiler): Person.company_id is the key of WORKS_AT to Company,
typed by the Class term Organisation; Company.parent_id is the key of PARENT to Company."""

# Requirements: REQ-2163

from __future__ import annotations

import asyncio
import dataclasses

import pytest
from rdflib import URIRef

from provisa.gql.iri import subject_iri
from provisa.gql.label_map import CypherLabelMap
from provisa.sparql_query.rdf_export import batches, plan_export
from provisa.sparql_query.vocabulary import (
    OWL,
    RDF_TYPE,
    RDFS,
    XSD,
    EdgePredicate,
    Grounding,
    build_vocabulary,
    column_iri,
    grounding_from_refs,
    term_iri,
    vocabulary_document,
)
from tests.unit import test_sparql_compiler as _sparql
from tests.unit.test_sparql_compiler import (  # noqa: F401 -- fixtures
    BASE,
    COMPANY,
    PERSON,
    _TYPES,
    ann,
    public_url,
)

con = _sparql.con  # the model's DuckDB fixture

EMPLOYER = term_iri(BASE, "Employer")
ORG_REF = term_iri(BASE, "Organisation ref")
PARENT_REF = term_iri(BASE, "Parent ref")
ORGANISATION = term_iri(BASE, "Organisation")
COMPANY_ID = column_iri(BASE, "hr", "persons", "company_id")
ACME, BETA, CORP = (subject_iri(BASE, "hr", "companies", [k]) for k in (1, 2, 3))
BO, CY = (subject_iri(BASE, "hr", "persons", [k]) for k in (2, 3))


def _model() -> CypherLabelMap:
    """test_sparql_compiler's model, with each key column a property of its node."""
    lm = _sparql._model()
    person, company = lm.nodes["Person"], lm.nodes["Company"]
    lm.nodes["Person"] = dataclasses.replace(
        person, properties={**person.properties, "company_id": "company_id"}
    )
    lm.nodes["Company"] = dataclasses.replace(
        company, properties={**company.properties, "parent_id": "parent_id"}
    )
    return lm


_KEY_TYPES = {
    **_TYPES,
    ("Person", "company_id"): "INTEGER",
    ("Company", "parent_id"): "INTEGER",
}
_CLASSES = {"Person": "Employee", "Company": "Organisation"}
#: Person.company_id bound to Employer, an object property ranging over Organisation; and
#: Company.parent_id bound to Parent ref, which the ontology states no object property.
_OBJECT = Grounding(
    class_terms=_CLASSES,
    property_terms={
        ("Person", "company_id"): ("Employer",),
        ("Company", "parent_id"): ("Parent ref",),
    },
    object_terms={("Person", "company_id", "Employer"): ("Company",)},
)
#: One object property bound to both keys: Person.company_id and Company.parent_id.
_SHARED = Grounding(
    class_terms=_CLASSES,
    property_terms={
        ("Person", "company_id"): ("Organisation ref",),
        ("Company", "parent_id"): ("Organisation ref",),
    },
    object_terms={
        ("Person", "company_id", "Organisation ref"): ("Company",),
        ("Company", "parent_id", "Organisation ref"): ("Company",),
    },
)


def _vocab(grounding: Grounding = _OBJECT):
    return build_vocabulary(_model(), BASE, _KEY_TYPES, grounding)


def _answer(con, query: str, grounding: Grounding = _OBJECT) -> list[dict]:
    from provisa.gql.assembler import assemble_rows, take_cut
    from provisa.gql.graph_rewriter import apply_graph_rewrites
    from provisa.gql.translator import cypher_to_sql
    from provisa.sparql_query.compiler import compile_sparql
    from provisa.transpiler.transpile import transpile_to_duckdb

    lm = _model()
    vocab = build_vocabulary(lm, BASE, _KEY_TYPES, grounding)
    compiled = compile_sparql(_sparql.PREFIXES + query, vocab, lm)
    assert compiled.ast is not None
    sql, _, graph_vars = cypher_to_sql(compiled.ast, lm, {})
    sql = apply_graph_rewrites(sql, graph_vars, lm)
    cur = con.execute(transpile_to_duckdb(sql.sql(dialect="postgres"), generated=True))
    names = [d[0] for d in cur.description]
    rows = assemble_rows(take_cut([dict(zip(names, r)) for r in cur.fetchall()], []), graph_vars)
    keep = compiled.variables or ["s", "p", "o"]
    return [{k: _sparql._value(r[k]) for k in keep} for r in rows]


# --- the vocabulary ----------------------------------------------------------------------------


def test_the_vocabulary_serves_an_object_term_as_an_edge_to_the_target_class():
    vocab = _vocab()
    works_at = _model().relationships["WORKS_AT"]
    assert vocab.edges[EMPLOYER] == [
        EdgePredicate("WORKS_AT", "Person", "Company", works_at.join, None)
    ]
    assert EMPLOYER not in vocab.columns
    # Its object is a Company instance, which the Class term types.
    assert ORGANISATION in vocab.classes_of["Company"]


def test_the_key_column_is_read_as_no_literal_under_any_predicate():
    vocab = _vocab()
    assert all(cp.prop != "company_id" for _iri, cp in vocab.columns_of["Person"])
    assert COMPANY_ID not in vocab.columns


def test_the_vocabulary_document_lists_the_object_term_as_an_edge_not_a_datatype_predicate():
    doc = vocabulary_document(_vocab(), [], {}, {})
    assert EMPLOYER not in {p["iri"] for p in doc["predicates"]}
    assert [(e["source"], e["target"]) for e in doc["edges"] if e["iri"] == EMPLOYER] == [
        ("Person", "Company")
    ]


def _export_triples(vocab) -> set[tuple]:
    plan = plan_export(vocab, {"Person": "hr", "Company": "hr"}, "graph")

    async def run(_query: str) -> list[dict]:
        return []

    async def collect() -> set[tuple]:
        out: set[tuple] = set()
        async for batch in batches(plan, run, BASE):
            out.update(batch)
        return out

    return asyncio.run(collect())


def test_the_export_declares_the_object_term_an_object_property_ranging_over_the_target():
    triples = _export_triples(_vocab())
    prop = URIRef(EMPLOYER)
    assert (prop, URIRef(RDF_TYPE), URIRef(f"{OWL}ObjectProperty")) in triples
    assert (prop, URIRef(RDF_TYPE), URIRef(f"{OWL}DatatypeProperty")) not in triples
    ranges = {o for s, p, o in triples if s == prop and p == URIRef(f"{RDFS}range")}
    assert ranges == {URIRef(COMPANY)}


def test_a_key_term_the_ontology_states_no_object_property_is_unchanged():
    vocab = _vocab()
    parent = [cp for cp in vocab.columns[PARENT_REF]]
    assert [(cp.label, cp.prop, cp.datatype) for cp in parent] == [
        ("Company", "parent_id", f"{XSD}integer")
    ]
    assert PARENT_REF not in vocab.edges
    triples = _export_triples(vocab)
    assert (
        URIRef(PARENT_REF),
        URIRef(RDF_TYPE),
        URIRef(f"{OWL}DatatypeProperty"),
    ) in triples


def test_the_grounding_marks_only_the_terms_the_ontology_states_object_properties():
    lm = _model()
    person, company = lm.nodes["Person"].table_id, lm.nodes["Company"].table_id
    grounding = grounding_from_refs(
        lm,
        {person: "Employee", company: "Organisation"},
        {(person, "company_id"): ["Employer"], (company, "parent_id"): ["Parent ref"]},
        {"Employer"},
        {(person, "company_id"): [company]},
    )
    assert grounding.object_terms == {("Person", "company_id", "Employer"): ("Company",)}
    assert grounding.property_terms[("Company", "parent_id")] == ("Parent ref",)


def test_an_object_terms_key_to_a_table_the_role_cannot_read_has_no_target():
    lm = _model()
    person = lm.nodes["Person"].table_id
    grounding = grounding_from_refs(
        lm,
        {},
        {(person, "company_id"): ["Employer"]},
        {"Employer"},
        {(person, "company_id"): [99999]},
    )
    assert grounding.object_terms == {("Person", "company_id", "Employer"): ()}
    vocab = build_vocabulary(lm, BASE, _KEY_TYPES, grounding)
    assert EMPLOYER not in vocab.edges and EMPLOYER not in vocab.columns


# --- SPARQL ------------------------------------------------------------------------------------


def test_a_select_on_the_object_term_answers_instance_iris(con):
    rows = _answer(con, "SELECT ?s ?c WHERE { ?s term:Employer ?c }")
    assert sorted((r["s"], r["c"]) for r in rows) == sorted([(ann(), ACME), (BO, ACME), (CY, BETA)])


def test_the_object_term_joins_to_the_targets_triples(con):
    rows = _answer(
        con,
        "SELECT ?n ?cn WHERE { ?s p:name ?n ; term:Employer ?c . "
        "?c a term:Organisation ; c:name ?cn }",
    )
    assert sorted((r["n"], r["cn"]) for r in rows) == [
        ("Ann", "Acme"),
        ("Bo", "Acme"),
        ("Cy", "Beta"),
    ]


def test_the_object_term_with_a_named_object(con):
    rows = _answer(con, f"SELECT ?n WHERE {{ ?s term:Employer <{ACME}> ; p:name ?n }}")
    assert sorted(r["n"] for r in rows) == ["Ann", "Bo"]


def test_a_subjects_triples_carry_the_object_term_with_an_iri_value(con):
    rows = _answer(con, f"SELECT ?p ?o WHERE {{ <{ann()}> ?p ?o }}")
    got = {(r["p"], r["o"]) for r in rows}
    assert (EMPLOYER, ACME) in got
    assert all(o != 1 for p, o in got if p in (EMPLOYER, COMPANY_ID))


def test_the_object_term_in_a_property_path(con):
    rows = _answer(con, f"SELECT ?g WHERE {{ <{ann()}> term:Employer/rel:PARENT ?g }}")
    assert [r["g"] for r in rows] == [BETA]


def test_a_key_term_the_ontology_states_no_object_property_answers_literals(con):
    rows = _answer(con, "SELECT ?s ?v WHERE { ?s term:Parent%20ref ?v }")
    assert sorted((r["s"], r["v"]) for r in rows) == [(ACME, 2), (BETA, 3)]


def test_an_object_term_of_several_relationships_reads_each(con):
    rows = _answer(con, "SELECT ?s ?o WHERE { ?s term:Organisation%20ref ?o }", _SHARED)
    assert sorted((r["s"], r["o"]) for r in rows) == sorted(
        [(ann(), ACME), (BO, ACME), (CY, BETA), (ACME, BETA), (BETA, CORP)]
    )


def test_an_object_term_of_several_relationships_in_a_path(con):
    rows = _answer(
        con,
        f"SELECT ?g WHERE {{ <{ann()}> term:Organisation%20ref/term:Organisation%20ref ?g }}",
        _SHARED,
    )
    assert [r["g"] for r in rows] == [BETA]


@pytest.mark.parametrize("label", ["Person", "Company"])
def test_the_shared_object_terms_domain_is_each_class_with_the_key(label):
    vocab = _vocab(_SHARED)
    assert {ep.source for ep in vocab.edges[ORG_REF]} == {"Person", "Company"}
    assert any(iri == ORG_REF for iri, _ep in vocab.edges_of[label])
    assert PERSON in vocab.classes_of["Person"]


# --- the control plane -------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_the_object_terms_and_their_key_targets_are_read_from_the_axioms(control_plane):
    """tests.unit.test_ontology_axioms's model: the term customer binds orders.customer_id, a
    many-to-one key to customers, which the Class Customer types; segment binds a plain column.
    A key to a table no Class types (notes) makes its term no object property."""
    from sqlalchemy import insert

    from provisa.api._meta_views import _META_TABLE_VIEWS
    from provisa.api._ontology_views import ONTOLOGY_TABLE_VIEWS
    from provisa.api.startup_seed import _adapt_view_ddl
    from provisa.core.repositories import glossary as glossary_repo
    from provisa.core.schema_org import (
        glossary_term_refs,
        glossary_terms,
        registered_tables,
        relationships,
        table_columns,
    )
    from tests.unit.test_ontology_axioms import _seed

    db = control_plane.org()
    try:
        async with db.acquire() as conn:
            await _seed(conn)
            await conn.execute_core(
                insert(registered_tables).values(
                    id=23,
                    source_id="erp",
                    domain_id="sales",
                    schema_name="public",
                    table_name="notes",
                )
            )
            await conn.execute_core(
                insert(table_columns).values(
                    table_id=22,
                    domain_id="sales",
                    column_name="note_id",
                    data_type="integer",
                    visible_to=[],
                )
            )
            await conn.execute_core(
                insert(relationships).values(
                    relation_kind="related",
                    id="orders-note",
                    source_table_id=22,
                    target_table_id=23,
                    source_column="note_id",
                    target_column="id",
                    cardinality="many-to-one",
                )
            )
            await conn.execute_core(insert(glossary_terms).values(id=40, name="note ref"))
            await conn.execute_core(
                insert(glossary_term_refs).values(term_id=40, table_id=22, column_name="note_id")
            )
            await conn.execute(_adapt_view_ddl(_META_TABLE_VIEWS["table_columns"]))
            for ddl in ONTOLOGY_TABLE_VIEWS.values():
                await conn.execute(_adapt_view_ddl(ddl))
            names, targets = await glossary_repo.object_key_targets(conn)
    finally:
        await db.close()
    assert names == {"customer"}
    assert targets == {(22, "customer_id"): [21]}
