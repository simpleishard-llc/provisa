# Copyright (c) 2026 Kenneth Stott
# Canary: 18427f44-4843-47fb-ac54-6c6708133b7d
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2163 step 3: SPARQL serves the ontology schema as RDFS/OWL/SKOS. A pattern whose predicate
is rdfs:subClassOf, rdfs:subPropertyOf, rdfs:domain, rdfs:range, skos:prefLabel or
skos:definition, or rdf:type with an OWL class, is lowered to ontology._axioms (a table SQL alone
serves, reached here through the label map's SQL-only nodes); a term is answered by its vocabulary
IRI, built from its name."""

from __future__ import annotations

import dataclasses

import duckdb
import pytest
from rdflib import Literal as RdfLiteral

from provisa.gql.assembler import assemble_rows, take_cut
from provisa.gql.graph_rewriter import apply_graph_rewrites
from provisa.gql.iri import subject_iri
from provisa.gql.label_map import CypherLabelMap
from provisa.gql.translator import cypher_to_sql
from provisa.security.rights import ONTOLOGY_DOMAIN_ID
from provisa.sparql_query.compiler import compile_sparql
from provisa.sparql_query.results import rdf_term
from provisa.sparql_query.vocabulary import (
    DCTERMS,
    OWL,
    RDF,
    RDFS,
    SKOS,
    XSD,
    Grounding,
    build_vocabulary,
    table_class_iri,
    term_iri,
)
from provisa.transpiler.transpile import transpile_to_duckdb
from tests.unit.table_ids import table_id
from tests.unit.test_cypher_min_hops import _node

BASE = "https://data.example.com"
PREFIXES = f"""
PREFIX rdf: <{RDF}>
PREFIX rdfs: <{RDFS}>
PREFIX owl: <{OWL}>
PREFIX skos: <{SKOS}>
PREFIX xsd: <{XSD}>
PREFIX dcterms: <{DCTERMS}>
PREFIX term: <{BASE}/vocab/term/>
"""
_COLUMNS = (
    "id",
    "subject",
    "predicate",
    "object",
    "object_iri",
    "object_literal",
    "object_table_id",
)
_AXIOMS = [
    ("Customer", f"{RDF}type", None, f"{OWL}Class", None),
    ("Order", f"{RDF}type", None, f"{OWL}Class", None),
    ("segment", f"{RDF}type", None, f"{OWL}DatatypeProperty", None),
    ("customer", f"{RDF}type", None, f"{OWL}ObjectProperty", None),
    ("Customer", f"{RDFS}subClassOf", "Party", None, None),
    ("Organisation", f"{RDFS}subClassOf", "Party", None, None),
    ("segment", f"{RDFS}domain", "Customer", None, None),
    ("segment", f"{RDFS}range", None, f"{XSD}string", None),
    ("customer", f"{RDFS}range", "Customer", None, None),
    ("Customer", f"{SKOS}prefLabel", None, None, "Customer"),
    ("Party", f"{SKOS}prefLabel", None, None, "Party"),
    ("Customer", f"{SKOS}definition", None, None, "Someone who buys"),
    # REQ-1387: a retired term, replaced by the one a person named.
    ("client", f"{SKOS}prefLabel", None, None, "client"),
    ("client", f"{OWL}deprecated", None, None, "true"),
    ("client", f"{DCTERMS}isReplacedBy", "Customer", None, None),
]


@pytest.fixture(autouse=True)
def public_url(monkeypatch):
    monkeypatch.setenv("PROVISA_PUBLIC_URL", BASE)


#: The instance tables: persons grounded in Customer, companies in Organisation, each name bound
#: to the property term "legal name".
_DATA = {"Person": "persons", "Company": "companies"}
_CLASS_TERMS = {"Person": "Customer", "Company": "Organisation"}
#: The closure the ontology states: Customer and Organisation are kinds of Party; legal name is a
#: kind of name. Reflexive pairs are hops 0 (rdfs:subClassOf*), the rest hops 1 or more.
_CLOSURE = [
    ("Customer", "Customer", f"{RDFS}subClassOf", 0),
    ("Organisation", "Organisation", f"{RDFS}subClassOf", 0),
    ("Party", "Party", f"{RDFS}subClassOf", 0),
    ("Customer", "Party", f"{RDFS}subClassOf", 1),
    ("Organisation", "Party", f"{RDFS}subClassOf", 1),
    ("legal name", "legal name", f"{RDFS}subPropertyOf", 0),
    ("name", "name", f"{RDFS}subPropertyOf", 0),
    ("legal name", "name", f"{RDFS}subPropertyOf", 1),
]


def _maps(readable=tuple(_DATA)) -> tuple[CypherLabelMap, CypherLabelMap]:
    """The role's graph (its readable tables, no SQL-only node) and SPARQL's (with the ontology's
    SQL-only tables)."""
    sql_only = {
        "Axioms": dataclasses.replace(
            _node("Axioms", "_axioms_ontology"),
            domain_id=ONTOLOGY_DOMAIN_ID,
            properties={c: c for c in _COLUMNS},
        ),
        "Closure": dataclasses.replace(
            _node("Closure", "_closure_ontology"),
            domain_id=ONTOLOGY_DOMAIN_ID,
            properties={c: c for c in ("subject", "object", "predicate", "hops")},
        ),
    }
    nodes = {
        label: dataclasses.replace(
            _node(label, _DATA[label]), domain_id="hr", properties={"id": "id", "name": "name"}
        )
        for label in readable
    }
    graph = CypherLabelMap(
        nodes=nodes,
        relationships={},
        sql_only_nodes=sql_only,
        sql_only_tables={
            (ONTOLOGY_DOMAIN_ID, "_axioms"): "Axioms",
            (ONTOLOGY_DOMAIN_ID, "_closure"): "Closure",
        },
    )
    return graph, graph.with_sql_only()


def _grounding(readable) -> Grounding:
    return Grounding(
        class_terms={label: _CLASS_TERMS[label] for label in readable},
        property_terms={(label, "name"): ("legal name",) for label in readable},
    )


@pytest.fixture
def con() -> duckdb.DuckDBPyConnection:
    c = duckdb.connect()
    c.execute("ATTACH ':memory:' AS pg")
    c.execute("CREATE SCHEMA pg.public")
    c.execute(
        "CREATE TABLE pg.public._axioms_ontology (id VARCHAR, subject VARCHAR, predicate VARCHAR, "
        "object VARCHAR, object_iri VARCHAR, object_literal VARCHAR, object_table_id INTEGER)"
    )
    for i, row in enumerate(_AXIOMS):
        c.execute(
            "INSERT INTO pg.public._axioms_ontology VALUES (?, ?, ?, ?, ?, ?, NULL)", [i, *row]
        )
    # The Class term of each table a column binds "legal name" of is its domain too, as the view says.
    for i, term in enumerate(("Customer", "Organisation"), start=len(_AXIOMS) + len(_DATA)):
        c.execute(
            "INSERT INTO pg.public._axioms_ontology VALUES (?, 'legal name', ?, ?, NULL, NULL, NULL)",
            [i, f"{RDFS}domain", term],
        )
    # REQ-2163: a Property term is also the rdfs:domain of each table class a column binds it of.
    for i, label in enumerate(_DATA, start=len(_AXIOMS)):
        c.execute(
            "INSERT INTO pg.public._axioms_ontology VALUES (?, 'legal name', ?, NULL, NULL, NULL, ?)",
            [i, f"{RDFS}domain", table_id(label)],
        )
    c.execute(
        "CREATE TABLE pg.public._closure_ontology (subject VARCHAR, object VARCHAR, "
        "predicate VARCHAR, hops INTEGER)"
    )
    for row in _CLOSURE:
        c.execute("INSERT INTO pg.public._closure_ontology VALUES (?, ?, ?, ?)", list(row))
    c.execute("CREATE TABLE pg.public.persons (id INTEGER, name VARCHAR)")
    c.execute("INSERT INTO pg.public.persons VALUES (1, 'Ann'), (2, 'Bo')")
    c.execute("CREATE TABLE pg.public.companies (id INTEGER, name VARCHAR)")
    c.execute("INSERT INTO pg.public.companies VALUES (1, 'Acme')")
    return c


def _value(term):
    if term is None:
        return None
    if "node" in term:
        n = term["node"]
        return subject_iri(BASE, n["domain"], n["table"], n["key"])
    if "term" in term:
        return term_iri(BASE, term["term"])
    if "iri" in term:
        return term["iri"]
    return term["literal"]


def _run(con, query: str, readable) -> tuple[list[str], list[dict]]:
    graph, sparql = _maps(readable)
    vocab = build_vocabulary(graph, BASE, {}, _grounding(readable))
    compiled = compile_sparql(PREFIXES + query, vocab, sparql)
    assert compiled.ast is not None
    sql, _, graph_vars = cypher_to_sql(compiled.ast, sparql, {})
    sql = apply_graph_rewrites(sql, graph_vars, sparql)
    cur = con.execute(transpile_to_duckdb(sql.sql(dialect="postgres"), generated=True))
    names = [d[0] for d in cur.description]
    rows = assemble_rows(take_cut([dict(zip(names, r)) for r in cur.fetchall()], []), graph_vars)
    return compiled.variables or ["s", "p", "o"], rows


def _terms_of(con, query: str) -> list[dict]:
    """The answer's rows as RDF terms, each with its datatype."""
    return _run(con, query, tuple(_DATA))[1]


def _answer(con, query: str, readable=tuple(_DATA)) -> list[tuple]:
    keep, rows = _run(con, query, readable)
    return sorted(
        (tuple(_value(r[k]) for k in keep) for r in rows), key=lambda t: tuple(map(str, t))
    )


def t(name: str) -> str:
    return term_iri(BASE, name)


def test_the_classes(con):
    assert _answer(con, "SELECT ?c WHERE { ?c a owl:Class }") == [(t("Customer"),), (t("Order"),)]


def test_a_subclass(con):
    rows = _answer(con, "SELECT ?c ?d WHERE { ?c rdfs:subClassOf ?d }")
    assert rows == [(t("Customer"), t("Party")), (t("Organisation"), t("Party"))]


def test_a_named_terms_label(con):
    assert _answer(con, "SELECT ?l WHERE { term:Customer skos:prefLabel ?l }") == [("Customer",)]


def test_a_datatype_property_and_its_range(con):
    rows = _answer(con, "SELECT ?p ?r WHERE { ?p a owl:DatatypeProperty ; rdfs:range ?r }")
    assert rows == [(t("segment"), f"{XSD}string")]


def test_an_object_propertys_range_is_a_class(con):
    rows = _answer(con, "SELECT ?r WHERE { ?p a owl:ObjectProperty ; rdfs:range ?r }")
    assert rows == [(t("Customer"),)]


def test_a_chain_through_a_shared_term(con):
    rows = _answer(con, "SELECT ?c ?l WHERE { ?c rdfs:subClassOf ?d . ?d skos:prefLabel ?l }")
    assert rows == [(t("Customer"), "Party"), (t("Organisation"), "Party")]


def test_a_construct_of_the_classes(con):
    rows = _answer(con, "CONSTRUCT { ?c a owl:Class } WHERE { ?c a owl:Class }")
    assert rows == [
        (t("Customer"), f"{RDF}type", f"{OWL}Class"),
        (t("Order"), f"{RDF}type", f"{OWL}Class"),
    ]


def person(k: int) -> str:
    return subject_iri(BASE, "hr", "persons", [k])


def company(k: int) -> str:
    return subject_iri(BASE, "hr", "companies", [k])


def test_instances_of_a_superclass_include_its_subclasses_instances(con):
    rows = _answer(con, "SELECT ?x WHERE { ?x a ?c . ?c rdfs:subClassOf* term:Party }")
    assert rows == sorted([(person(1),), (person(2),), (company(1),)])


def test_a_role_that_cannot_read_a_subclasss_table_gets_none_of_its_instances(con):
    rows = _answer(
        con, "SELECT ?x WHERE { ?x a ?c . ?c rdfs:subClassOf* term:Party }", readable=("Person",)
    )
    assert rows == [(person(1),), (person(2),)]


def test_the_class_an_instance_is_found_by_is_answered(con):
    rows = _answer(con, "SELECT ?x ?c WHERE { ?x a ?c . ?c rdfs:subClassOf term:Party }")
    assert rows == sorted(
        [(company(1), t("Organisation")), (person(1), t("Customer")), (person(2), t("Customer"))]
    )


def test_values_of_a_superproperty_include_its_subproperties_values(con):
    rows = _answer(con, "SELECT ?x ?v WHERE { ?x ?p ?v . ?p rdfs:subPropertyOf* term:name }")
    assert rows == sorted([(person(1), "Ann"), (person(2), "Bo"), (company(1), "Acme")])


def test_a_one_or_more_path_leaves_the_class_itself_out(con):
    rows = _answer(con, "SELECT ?c WHERE { ?c rdfs:subClassOf+ term:Party }")
    assert rows == [(t("Customer"),), (t("Organisation"),)]


def _table_class(domain: str, table: str) -> str:
    return table_class_iri(BASE, domain, table)


def test_a_term_is_the_domain_of_each_table_class_whose_column_binds_it(con):
    rows = _answer(con, "SELECT ?c WHERE { term:legal%20name rdfs:domain ?c }")
    assert rows == sorted(
        [
            (_table_class("hr", "persons"),),
            (_table_class("hr", "companies"),),
            (t("Customer"),),
            (t("Organisation"),),
        ]
    )


def test_a_term_bound_class_domain_is_still_answered_with_its_table_classes(con):
    rows = _answer(con, "SELECT ?p ?c WHERE { ?p rdfs:domain ?c }")
    assert (t("segment"), t("Customer")) in rows
    assert (t("legal name"), _table_class("hr", "persons")) in rows


def test_a_role_that_cannot_read_a_table_gets_no_domain_triple_for_its_class(con):
    rows = _answer(
        con, "SELECT ?c WHERE { term:legal%20name rdfs:domain ?c }", readable=("Person",)
    )
    assert rows == sorted(
        [(_table_class("hr", "persons"),), (t("Customer"),), (t("Organisation"),)]
    )


def test_a_table_class_asked_by_its_iri_finds_the_terms_bound_to_it(con):
    rows = _answer(con, f"SELECT ?p WHERE {{ ?p rdfs:domain <{_table_class('hr', 'companies')}> }}")
    assert rows == [(t("legal name"),)]
    assert (
        _answer(
            con,
            f"SELECT ?p WHERE {{ ?p rdfs:domain <{_table_class('hr', 'companies')}> }}",
            readable=("Person",),
        )
        == []
    )


def test_a_retired_term_is_found_by_its_ending_and_its_successor(con):
    """REQ-1387: an ending is published as owl:deprecated true and dcterms:isReplacedBy."""
    assert _answer(con, "SELECT ?t WHERE { ?t owl:deprecated true }") == [(t("client"),)]
    assert _answer(con, "SELECT ?t WHERE { ?t owl:deprecated false }") == []
    # The value is the boolean, not its text.
    assert _answer(con, 'SELECT ?t WHERE { ?t owl:deprecated "true" }') == []
    assert _answer(con, "SELECT ?t ?by WHERE { ?t dcterms:isReplacedBy ?by }") == [
        (t("client"), t("Customer"))
    ]
    assert _answer(con, "SELECT ?t WHERE { ?t dcterms:isReplacedBy term:Customer }") == [
        (t("client"),)
    ]


def test_an_endings_value_is_a_boolean(con):
    assert _answer(con, "SELECT ?d WHERE { term:client owl:deprecated ?d }") == [(True,)]
    assert _answer(con, "SELECT ?t WHERE { ?t owl:deprecated ?d FILTER(?d = true) }") == [
        (t("client"),)
    ]
    assert _answer(con, "SELECT ?t WHERE { ?t owl:deprecated ?d ; skos:prefLabel ?d }") == []
    assert _answer(con, "SELECT ?t WHERE { ?t skos:prefLabel ?d ; owl:deprecated ?d }") == []
    rows = _answer(con, "CONSTRUCT { ?t owl:deprecated ?d } WHERE { ?t owl:deprecated ?d }")
    assert rows == [(t("client"), f"{OWL}deprecated", True)]
    term = _terms_of(con, "SELECT ?d WHERE { ?t owl:deprecated ?d }")[0]["d"]
    assert rdf_term(term, BASE) == RdfLiteral(True)


def test_a_live_term_has_no_ending(con):
    rows = _answer(
        con, "SELECT ?t ?d WHERE { ?t skos:prefLabel ?l OPTIONAL { ?t owl:deprecated ?d } }"
    )
    assert rows == sorted(
        [(t("Customer"), None), (t("Party"), None), (t("client"), True)],
        key=lambda r: tuple(map(str, r)),
    )


def test_an_optional_reads_what_the_ontology_states_of_a_term_already_found(con):
    """Every ending with its successor where one was named, and the successor's label: an OPTIONAL
    about a term an axiom bound was answered as if the term were a literal, always unbound."""
    con.execute(
        "INSERT INTO pg.public._axioms_ontology VALUES (90, 'fax', ?, NULL, NULL, 'true', NULL)",
        [f"{OWL}deprecated"],
    )
    rows = _answer(
        con,
        "SELECT ?t ?by ?l WHERE { ?t owl:deprecated true "
        "OPTIONAL { ?t dcterms:isReplacedBy ?by OPTIONAL { ?by skos:prefLabel ?l } } }",
    )
    assert rows == [(t("client"), t("Customer"), "Customer"), (t("fax"), None, None)]
    # A label is a literal, which nothing is stated of, though a term is named by the same text.
    rows = _answer(
        con,
        "SELECT ?l ?d WHERE { term:client skos:prefLabel ?l OPTIONAL { ?l owl:deprecated ?d } }",
    )
    assert rows == [("client", None)]
