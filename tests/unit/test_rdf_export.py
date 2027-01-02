# Copyright (c) 2026 Kenneth Stott
# Canary: 5d0e2c71-9a4f-4f8e-b3a6-2e7c1d9f4a10
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The bulk RDF export (REQ-2165): a role that reads Customer with email masked exports class
Customer as Turtle; the file declares Customer an owl:Class with its properties' domains and
ranges, holds every instance the role reads with each email masked, and an export at the same
as_recorded yields the same triples. A property has one rdfs:domain: its class, or the
owl:unionOf of its classes when several have it, and one rdfs:range: its range, or the union of
its ranges when it has several (REQ-2163, amended 2026-12-07). Each CONSTRUCT query is compiled as /data/sparql compiles it,
governed (masks applied) and run on DuckDB; the route's own wiring is run with its pipeline seam
(export_read) answered by that model."""

# Requirements: REQ-2163, REQ-2165, REQ-2194

from __future__ import annotations

import asyncio
import dataclasses
import json
from collections import Counter
from types import SimpleNamespace

import duckdb
import httpx
import pytest
import sqlglot
from rdflib import BNode, Graph, Literal, URIRef
from rdflib.collection import Collection
from starlette.requests import Request

from provisa.compiler.context import build_context
from provisa.compiler.introspect import ColumnMetadata
from provisa.compiler.rls import RLSContext
from provisa.compiler.schema_gen import SchemaInput, generate_schema
from provisa.compiler.sql_rewrite import make_semantic_sql
from tests.sql_text import lower_to_catalog_physical
from provisa.compiler.stage2 import build_governance_context
from tests.sql_text import apply_governance
from tests.unit.rdflib_writers import batch_of, exported, runner
from provisa.gql.assembler import assemble_rows, take_cut
from provisa.gql.graph_rewriter import apply_graph_rewrites
from provisa.gql.label_map import CypherLabelMap
from provisa.gql.translator import cypher_to_sql
from provisa.mv.bitemporal import request_as_of
from provisa.pgwire import governed_plan
from provisa.security.masking import MaskingRule, MaskType
from provisa.sparql_query.compiler import compile_sparql
from provisa.sparql_query.rdf_export import (
    ScopeRefused,
    load,
    plan_export,
)
from provisa.sparql_query.results import rdf_term
from provisa.sparql_query.vocabulary import (
    DCTERMS,
    OWL,
    RDF_TYPE,
    RDFS,
    XSD,
    Grounding,
    build_vocabulary,
    column_iri,
    column_types_of,
    table_class_iri,
    term_iri,
)

BASE = "https://data.example.com"
ROLE = {"id": "analyst", "capabilities": ["query_development"], "domain_access": ["*"]}
CUSTOMERS, ORDERS = 1, 2
MASK = "***"
EMAILS = ("ada@example.com", "bob@example.com", "cy@example.com")
RELATIONSHIPS = [
    {
        "id": 1,
        "source_table_id": ORDERS,
        "target_table_id": CUSTOMERS,
        "source_column": "customer_id",
        "target_column": "id",
        "cardinality": "many-to-one",
        "alias": "customer",
    },
]


@pytest.fixture(autouse=True)
def public_url(monkeypatch):
    monkeypatch.setenv("PROVISA_PUBLIC_URL", BASE)


def _table(table_id: int, name: str, columns: list[str]) -> dict:
    return {
        "id": table_id,
        "source_id": "pg",
        "domain_id": "shop",
        "schema_name": "public",
        "table_name": name,
        "columns": [
            {"column_name": c, "visible_to": ["analyst"], "is_primary_key": c == "id"}
            for c in columns
        ],
        "write_ops": [],
        "write_returns_rows": False,
        "write_refused_forms": [],
    }


def _meta(*names: tuple[str, str]) -> list[ColumnMetadata]:
    return [ColumnMetadata(column_name=n, data_type=t, is_nullable=True) for n, t in names]


class Model:
    """The analyst's view of customers (email masked) and orders, governed and run on DuckDB as
    the one pipeline runs a SPARQL statement. ``tables``, ``relationships``, ``column_types`` and
    ``rows`` (each table's DuckDB DDL and inserts) give another model the same way."""

    def __init__(
        self,
        tables: list[dict] | None = None,
        relationships: list[dict] | None = None,
        column_types: dict | None = None,
        rows: list[str] | None = None,
    ) -> None:
        relationships = RELATIONSHIPS if relationships is None else relationships
        self.tables = tables or [
            _table(CUSTOMERS, "customers", ["id", "name", "email"]),
            _table(ORDERS, "orders", ["id", "customer_id", "total"]),
        ]
        si = SchemaInput(
            tables=self.tables,
            relationships=relationships,
            column_types=column_types
            or {
                CUSTOMERS: _meta(("id", "integer"), ("name", "varchar"), ("email", "varchar")),
                ORDERS: _meta(("id", "integer"), ("customer_id", "integer"), ("total", "integer")),
            },
            naming_rules=[],
            role=ROLE,
            domains=[{"id": "shop", "description": "Shop"}],
        )
        generate_schema(si)
        self.ctx = build_context(si)
        self.gov = build_governance_context(
            "analyst",
            RLSContext(rules={}),
            {
                (CUSTOMERS, "analyst"): {
                    "email": (MaskingRule(mask_type=MaskType.constant, value=MASK), "varchar")
                }
            },
            self.ctx,
            self.tables,
            ROLE,
            relationships,
        )
        self.graph = CypherLabelMap.from_schema(
            self.ctx, domain_access=["*"], all_tables=self.tables
        )
        self.vocab = build_vocabulary(
            self.graph, BASE, column_types_of(self.graph, self.ctx), Grounding()
        )
        self.con = duckdb.connect()
        self.con.execute("ATTACH ':memory:' AS pg")
        self.con.execute("CREATE SCHEMA pg.public")
        if rows is not None:
            for statement in rows:
                self.con.execute(statement)
            return
        self.con.execute(
            "CREATE TABLE pg.public.customers (id INTEGER, name VARCHAR, email VARCHAR)"
        )
        self.con.execute(
            "CREATE TABLE pg.public.orders (id INTEGER, customer_id INTEGER, total INTEGER)"
        )
        for i, email in enumerate(EMAILS):
            self.con.execute(
                f"INSERT INTO pg.public.customers VALUES ({7001 + i}, 'name{i}', '{email}')"
            )
        self.con.execute("INSERT INTO pg.public.orders VALUES (8001, 7001, 90)")

    def lowered(self, query: str) -> tuple[str, dict]:
        compiled = compile_sparql(query, self.vocab, self.graph)
        assert compiled.ast is not None
        sql, _, graph_vars = cypher_to_sql(compiled.ast, self.graph, {})
        sql = apply_graph_rewrites(sql, graph_vars, self.graph)
        return make_semantic_sql(sql, self.ctx).sql(dialect="postgres"), graph_vars

    def rows_of(self, lowered: tuple[str, dict]) -> list[dict]:
        sql, graph_vars = lowered
        physical = lower_to_catalog_physical(apply_governance(sql, self.gov), self.ctx)
        cur = self.con.execute(sqlglot.transpile(physical, read="postgres", write="duckdb")[0])
        names = [d[0] for d in cur.description]
        rows = [dict(zip(names, r)) for r in cur.fetchall()]
        return assemble_rows(take_cut(rows, []), graph_vars)

    async def run(self, query: str) -> list[dict]:
        return self.rows_of(self.lowered(query))

    def domains(self) -> dict[str, str | None]:
        return {label: nm.domain_id for label, nm in self.graph.nodes.items()}


CUSTOMER = table_class_iri(BASE, "shop", "customers")
ORDER = table_class_iri(BASE, "shop", "orders")


def _email() -> URIRef:
    return URIRef(column_iri(BASE, "shop", "customers", "email"))


def _instance_plan(model: Model, scope: str, value: str | None):
    """The plan without the ontology queries, which read ontology._axioms (a control-plane table
    this DuckDB model does not hold)."""
    plan = plan_export(model.vocab, model.domains(), scope, value)  # type: ignore[arg-type]
    return dataclasses.replace(
        plan,
        queries=[q for q in plan.queries if "/vocab/" in q],
        domain_query=None,
        range_query=None,
    )


def _customer_export(model: Model) -> Graph:
    plan = _instance_plan(model, "class", CUSTOMER)
    doc = asyncio.run(exported(plan, model.run, BASE, "turtle", model.vocab.prefixes))
    return Graph().parse(data=doc, format="turtle")


def test_the_export_declares_customer_an_owl_class_with_domains_and_ranges():
    g = _customer_export(Model())
    customer = URIRef(CUSTOMER)
    assert (customer, URIRef(RDF_TYPE), URIRef(f"{OWL}Class")) in g
    for column, datatype in (("id", "integer"), ("name", "string"), ("email", "string")):
        prop = URIRef(column_iri(BASE, "shop", "customers", column))
        assert (prop, URIRef(RDF_TYPE), URIRef(f"{OWL}DatatypeProperty")) in g
        assert (prop, URIRef(f"{RDFS}domain"), customer) in g
        assert (prop, URIRef(f"{RDFS}range"), URIRef(f"{XSD}{datatype}")) in g


def test_every_instance_the_role_reads_is_in_the_file_with_each_email_masked():
    g = _customer_export(Model())
    instances = set(g.subjects(URIRef(RDF_TYPE), URIRef(CUSTOMER)))
    assert len(instances) == len(EMAILS)
    emails = {o for s in instances for o in g.objects(s, _email())}
    assert emails == {Literal(MASK, datatype=URIRef(f"{XSD}string"))} or emails == {Literal(MASK)}
    text = g.serialize(format="turtle")
    assert not any(email in text for email in EMAILS)


LEGAL_ID = term_iri(BASE, "Legal id")
DOMAIN = URIRef(f"{RDFS}domain")


def _ground(model: Model, *tables: str) -> Model:
    """``model`` with the ``id`` column of each of ``tables`` bound to the Property term
    "Legal id" (REQ-2163: one IRI shared by every class whose column binds it)."""
    label = {CUSTOMER: model.vocab.classes[CUSTOMER][0], ORDER: model.vocab.classes[ORDER][0]}
    grounding = Grounding(property_terms={(label[t], "id"): ("Legal id",) for t in tables})
    model.vocab = build_vocabulary(
        model.graph, BASE, column_types_of(model.graph, model.ctx), grounding
    )
    return model


def _graph_of(model: Model, plan) -> Graph:
    return Graph().parse(
        data=asyncio.run(exported(plan, model.run, BASE, "turtle", model.vocab.prefixes)),
        format="turtle",
    )


def test_a_term_property_of_two_classes_has_one_domain_the_union_of_both():
    """REQ-2163 (amended 2026-12-07): several rdfs:domain statements mean their intersection, so
    a property two classes have states one domain, an owl:unionOf class over both."""
    model = _ground(Model(), CUSTOMER, ORDER)
    g = _graph_of(model, _instance_plan(model, "class", CUSTOMER))
    (union,) = list(g.objects(URIRef(LEGAL_ID), DOMAIN))
    assert isinstance(union, BNode)
    assert (union, URIRef(RDF_TYPE), URIRef(f"{OWL}Class")) in g
    (members,) = list(g.objects(union, URIRef(f"{OWL}unionOf")))
    assert set(Collection(g, members)) == {URIRef(CUSTOMER), URIRef(ORDER)}


def test_a_term_property_of_one_class_has_that_class_as_its_domain():
    model = _ground(Model(), CUSTOMER)
    g = _graph_of(model, _instance_plan(model, "class", CUSTOMER))
    assert list(g.objects(URIRef(LEGAL_ID), DOMAIN)) == [URIRef(CUSTOMER)]


def test_the_classes_the_ontology_states_join_the_vocabularys_in_the_one_domain():
    """The ontology's rdfs:domain rows (ontology._axioms: the Class term of each table whose
    column binds the term) join the vocabulary's classes in the one union."""
    model = _ground(Model(), CUSTOMER)
    party = term_iri(BASE, "Party")
    plan = dataclasses.replace(
        _instance_plan(model, "class", CUSTOMER), domain_query="ontology domains"
    )

    async def run(query: str) -> list[dict]:
        if query == "ontology domains":
            return [{"s": {"term": "Legal id"}, "p": {"iri": str(DOMAIN)}, "o": {"term": "Party"}}]
        return await model.run(query)

    g = Graph().parse(
        data=asyncio.run(exported(plan, run, BASE, "turtle", model.vocab.prefixes)), format="turtle"
    )
    (union,) = list(g.objects(URIRef(LEGAL_ID), DOMAIN))
    (members,) = list(g.objects(union, URIRef(f"{OWL}unionOf")))
    assert set(Collection(g, members)) == {URIRef(CUSTOMER), URIRef(party)}


def test_a_scoped_export_states_the_whole_domain_and_the_same_document_each_time():
    """A class-scoped export states the property's classes outside its scope too, and its union
    is named from the property, so two exports are the same N-Triples."""
    model = _ground(Model(), CUSTOMER, ORDER)
    plan = plan_export(model.vocab, model.domains(), "class", CUSTOMER)
    assert plan.domains[LEGAL_ID] == sorted([CUSTOMER, ORDER])
    assert not any(p == str(DOMAIN) for _s, p, _o in plan.declarations)
    assert plan.domain_query is not None and str(DOMAIN) in plan.domain_query
    assert not any(str(DOMAIN) in q for q in plan.queries)
    plan = _instance_plan(model, "class", CUSTOMER)

    async def collect() -> bytes:
        return await exported(plan, model.run, BASE, "nt", {})

    first, second = asyncio.run(collect()), asyncio.run(collect())
    assert sorted(first.splitlines()) == sorted(second.splitlines())


RANGE = URIRef(f"{RDFS}range")
AMOUNT = term_iri(BASE, "Amount")


def _ground_columns(model: Model, term: str, *columns: tuple[str, str]) -> Model:
    """``model`` with each (table class, column) of ``columns`` bound to the Property term
    ``term``."""
    grounding = Grounding(
        property_terms={(model.vocab.classes[t][0], c): (term,) for t, c in columns}
    )
    model.vocab = build_vocabulary(
        model.graph, BASE, column_types_of(model.graph, model.ctx), grounding
    )
    return model


def _union_members(g: Graph, prop: str, predicate: URIRef, kind: str) -> set:
    """The members of ``prop``'s one ``predicate``, a blank node of type ``kind`` that is their
    owl:unionOf."""
    (union,) = list(g.objects(URIRef(prop), predicate))
    assert isinstance(union, BNode)
    assert (union, URIRef(RDF_TYPE), URIRef(kind)) in g
    (members,) = list(g.objects(union, URIRef(f"{OWL}unionOf")))
    return set(Collection(g, members))


def _with_ontology_ranges(model: Model, rows: list[tuple[str, dict]]):
    """The customer export whose plan's rdfs:range query the ontology answers with ``rows``
    (each a term's name and its range, as ontology._axioms states it)."""
    plan = dataclasses.replace(
        _instance_plan(model, "class", CUSTOMER), range_query="ontology ranges"
    )

    async def run(query: str) -> list[dict]:
        if query == "ontology ranges":
            return [{"s": {"term": s}, "p": {"iri": str(RANGE)}, "o": o} for s, o in rows]
        return await model.run(query)

    return plan, run


def test_a_term_property_of_two_datatypes_has_one_range_their_datatype_union():
    """REQ-2163 (amended 2026-12-07): several rdfs:range statements mean their intersection, so a
    property whose values are of two datatypes states one range, an rdfs:Datatype owl:unionOf."""
    model = _ground_columns(Model(), "Amount", (CUSTOMER, "name"), (ORDER, "total"))
    g = _graph_of(model, _instance_plan(model, "class", CUSTOMER))
    assert _union_members(g, AMOUNT, RANGE, f"{RDFS}Datatype") == {
        URIRef(f"{XSD}string"),
        URIRef(f"{XSD}integer"),
    }


def test_a_term_property_of_two_classes_has_one_range_their_owl_union():
    """The ontology's rdfs:range rows (ontology._axioms: one per range) join in the one range: a
    property ranging over two classes states an owl:unionOf class over both."""
    model = Model()
    plan, run = _with_ontology_ranges(
        model, [("Owner", {"term": "Party"}), ("Owner", {"term": "Organization"})]
    )
    g = Graph().parse(
        data=asyncio.run(exported(plan, run, BASE, "turtle", model.vocab.prefixes)), format="turtle"
    )
    assert _union_members(g, term_iri(BASE, "Owner"), RANGE, f"{OWL}Class") == {
        URIRef(term_iri(BASE, "Party")),
        URIRef(term_iri(BASE, "Organization")),
    }


def test_a_property_of_one_range_states_that_range_alone():
    """The vocabulary's range and the ontology's same range are one range, stated as is."""
    model = _ground(Model(), CUSTOMER, ORDER)
    plan, run = _with_ontology_ranges(model, [("Legal id", {"iri": f"{XSD}integer"})])
    g = Graph().parse(
        data=asyncio.run(exported(plan, run, BASE, "turtle", model.vocab.prefixes)), format="turtle"
    )
    assert list(g.objects(URIRef(LEGAL_ID), RANGE)) == [URIRef(f"{XSD}integer")]
    for prop in set(g.subjects(RANGE, None)):
        assert len(list(g.objects(prop, RANGE))) == 1, prop


def test_the_ranges_are_read_as_the_domains_are_and_stated_once():
    """No declaration and no ontology query states a range of its own: the plan gathers the
    vocabulary's ranges of every class (in scope or not) and reads the ontology's in
    ``range_query``, which the route lowers with the plan's other queries."""
    model = _ground_columns(Model(), "Amount", (CUSTOMER, "name"), (ORDER, "total"))
    plan = plan_export(model.vocab, model.domains(), "class", CUSTOMER)
    assert plan.ranges[AMOUNT] == sorted([f"{XSD}string", f"{XSD}integer"])
    assert not any(p == str(RANGE) for _s, p, _o in plan.declarations)
    assert plan.range_query is not None and str(RANGE) in plan.range_query
    assert not any(str(RANGE) in q for q in plan.queries)
    assert plan.range_query in plan.runs()


def test_a_property_ranging_over_classes_and_datatypes_is_refused():
    """No one rdfs:range states a property that is both an object and a datatype property."""
    model = _ground(Model(), CUSTOMER)
    plan, run = _with_ontology_ranges(model, [("Legal id", {"term": "Party"})])
    with pytest.raises(ValueError, match="both classes and datatypes"):
        asyncio.run(exported(plan, run, BASE, "turtle", model.vocab.prefixes))


def test_an_edge_out_of_the_class_is_exported_and_declared_an_object_property():
    model = Model()
    plan = _instance_plan(model, "class", ORDER)
    g = Graph().parse(
        data=asyncio.run(exported(plan, model.run, BASE, "turtle", model.vocab.prefixes)),
        format="turtle",
    )
    edges = [
        (s, p, o) for s, p, o in g if (p, URIRef(RDF_TYPE), URIRef(f"{OWL}ObjectProperty")) in g
    ]
    assert len(edges) == 1
    _, edge, _ = edges[0]
    assert (edge, URIRef(f"{RDFS}range"), URIRef(CUSTOMER)) in g


@pytest.mark.parametrize(
    ("kind", "axioms"),
    [
        ("identity", {(f"{RDFS}subPropertyOf", f"{OWL}sameAs")}),
        ("lookup", {(RDF_TYPE, f"{OWL}FunctionalProperty")}),
        ("hierarchical", {(RDF_TYPE, f"{OWL}TransitiveProperty")}),
        ("related", set()),
        (None, set()),
    ],
)
def test_an_edge_declares_what_its_relationships_kind_lets_a_reasoner_infer(
    monkeypatch, kind, axioms
):
    """REQ-2371 (amended 2026-12-03, four kinds for inference): identity is equivalence, lookup
    functional, hierarchical transitive; related states nothing beyond the edge."""
    monkeypatch.setitem(RELATIONSHIPS[0], "relation_kind", kind)
    plan = plan_export(Model().vocab, {}, "class", ORDER)
    (edge,) = {s for s, p, o in plan.declarations if o == f"{OWL}ObjectProperty"}
    inferred = {
        (p, o)
        for s, p, o in plan.declarations
        if s == edge
        and o not in (f"{OWL}ObjectProperty", CUSTOMER, ORDER)
        and p not in (f"{RDFS}domain", f"{RDFS}range")
    }
    assert inferred == axioms


def _moved(rel_id: int, column: str, through_junction: bool) -> dict:
    """One of the two relationships an order has of the type MOVES to customers: by its own
    ``column``, or by that column of the junction ``moves``."""
    rel = {
        "id": rel_id,
        "source_table_id": ORDERS,
        "target_table_id": CUSTOMERS,
        "source_column": column,
        "target_column": "id",
        "cardinality": "many-to-one",
        "alias": "MOVES",
        "graphql_alias": f"moved{rel_id}",
    }
    if not through_junction:
        return rel
    return {
        **rel,
        "source_column": "id",
        "via_table_id": MOVES,
        "via_source_column": "order_id",
        "via_target_column": column,
        "via_label_source": "fixed",
    }


MOVES = 3


def _moves_model(from_junction: bool, to_junction: bool) -> Model:
    """Order 8001 moved from 7001 to 7002; 8002 from 7003 to 7003, the one edge by both; order
    8003 states it in its own columns alone, and the junction has no row of it."""
    ways = ["from_id", "to_id"]
    return Model(
        tables=[
            _table(CUSTOMERS, "customers", ["id", "name"]),
            _table(ORDERS, "orders", ["id", *ways]),
            _table(MOVES, "moves", ["id", "order_id", *ways]),
        ],
        relationships=[_moved(1, "from_id", from_junction), _moved(2, "to_id", to_junction)],
        column_types={
            CUSTOMERS: _meta(("id", "integer"), ("name", "varchar")),
            ORDERS: _meta(*((c, "integer") for c in ("id", *ways))),
            MOVES: _meta(*((c, "integer") for c in ("id", "order_id", *ways))),
        },
        rows=[
            "CREATE TABLE pg.public.customers (id INTEGER, name VARCHAR)",
            "CREATE TABLE pg.public.orders (id INTEGER, from_id INTEGER, to_id INTEGER)",
            "CREATE TABLE pg.public.moves "
            "(id INTEGER, order_id INTEGER, from_id INTEGER, to_id INTEGER)",
            "INSERT INTO pg.public.customers VALUES (7001, 'a'), (7002, 'b'), (7003, 'c')",
            "INSERT INTO pg.public.orders VALUES "
            "(8001, 7001, 7002), (8002, 7003, 7003), (8003, 7001, 7002)",
            "INSERT INTO pg.public.moves VALUES (1, 8001, 7001, 7002), (2, 8002, 7003, 7003)",
        ],
    )


_MOVES = f"{BASE}/vocab/rel/MOVES"


@pytest.mark.parametrize(
    ("from_junction", "to_junction", "of_8003"),
    [
        (False, False, {("8003", "7001"), ("8003", "7002")}),
        (True, True, set()),
        (True, False, {("8003", "7002")}),
        (False, True, {("8003", "7001")}),
    ],
)
def test_each_edge_of_two_relationships_of_one_type_is_exported_once(
    from_junction, to_junction, of_8003
):
    """Issue #416: the export of a class with two relationships of one type to one table answers
    every edge of the type once, whichever relationship it came from."""
    model = _moves_model(from_junction, to_junction)
    plan = _instance_plan(model, "class", ORDER)

    async def collect() -> bytes:
        return await exported(plan, model.run, BASE, "nt", {})

    lines = asyncio.run(collect()).decode().splitlines()
    edges = [line.split() for line in lines if f" <{_MOVES}> <" in line]
    ends = sorted((s[:-1].rsplit("/")[-1], o[:-1].rsplit("/")[-1]) for s, _, o, _ in edges)
    assert ends == sorted({("8001", "7001"), ("8001", "7002"), ("8002", "7003")} | of_8003)


def test_a_construct_of_several_triples_answers_each_over_both_relationships():
    model = _moves_model(True, True)
    name = column_iri(BASE, "shop", "customers", "name")
    rows = asyncio.run(
        model.run(
            f"CONSTRUCT {{ ?s <{_MOVES}> ?o . ?o <{name}> ?n }} "
            f"WHERE {{ ?s a <{ORDER}> ; <{_MOVES}> ?o . ?o <{name}> ?n }}"
        )
    )
    terms = [tuple(rdf_term(r[k], BASE) for k in ("s", "p", "o")) for r in rows]
    assert {str(o) for _, p, o in terms if str(p) == name} == {"a", "b", "c"}
    assert len({t for t in terms if str(t[1]) == _MOVES}) == 3


#: Each edge of the model's two relationships, by which of them go through the junction.
_MOVED = {
    (False, False): [
        (8001, 7001),
        (8002, 7003),
        (8003, 7001),
        (8001, 7002),
        (8002, 7003),
        (8003, 7002),
    ],
    (True, True): [(8001, 7001), (8002, 7003), (8001, 7002), (8002, 7003)],
    (True, False): [(8001, 7001), (8002, 7003), (8001, 7002), (8002, 7003), (8003, 7002)],
    (False, True): [(8001, 7001), (8002, 7003), (8003, 7001), (8001, 7002), (8002, 7003)],
}


def _end(iri: object) -> int:
    """The key of the order or the customer an IRI names."""
    return int(str(iri).rsplit("/")[-1])


@pytest.mark.parametrize("ways", _MOVED)
def test_a_select_over_one_and_two_hops_answers_every_combination_of_relationships(ways):
    """Issues #417 and #418: a SELECT answers each edge of each relationship once, and two hops
    each pair of them."""
    model = _moves_model(*ways)
    edges = _MOVED[ways]
    one = asyncio.run(model.run(f"SELECT ?s ?o WHERE {{ ?s a <{ORDER}> ; <{_MOVES}> ?o }}"))
    assert Counter(
        (_end(rdf_term(r["s"], BASE)), _end(rdf_term(r["o"], BASE))) for r in one
    ) == Counter(edges)
    two = asyncio.run(
        model.run(f"SELECT ?s ?o ?w WHERE {{ ?s a <{ORDER}> ; <{_MOVES}> ?o . ?s <{_MOVES}> ?w }}")
    )
    assert Counter(
        (_end(rdf_term(r["s"], BASE)), _end(rdf_term(r["o"], BASE)), _end(rdf_term(r["w"], BASE)))
        for r in two
    ) == Counter((s, o, w) for s, o in edges for t, w in edges if s == t)


@pytest.mark.parametrize("ways", _MOVED)
def test_a_construct_over_two_hops_answers_every_combination_of_relationships(ways):
    """Issue #418: the pairs both of whose hops use the second relationship are read too, so a
    triple between a pair's two ends is answered for each of them."""
    model = _moves_model(*ways)
    beside = f"{BASE}/vocab/beside"
    rows = asyncio.run(
        model.run(
            f"CONSTRUCT {{ ?s <{_MOVES}> ?o . ?o <{beside}> ?w }} "
            f"WHERE {{ ?s a <{ORDER}> ; <{_MOVES}> ?o . ?s <{_MOVES}> ?w }}"
        )
    )
    terms = {tuple(str(rdf_term(r[k], BASE)) for k in ("s", "p", "o")) for r in rows}
    pairs = {(_end(s), _end(o)) for s, p, o in terms if p == beside}
    edges = _MOVED[ways]
    assert pairs == {(o, w) for s, o in edges for t, w in edges if s == t}
    moved = {(_end(s), _end(o)) for s, p, o in terms if p == _MOVES}
    assert moved == set(edges)


STATUSES = 3


def _lookup_model(declared_from_orders: bool = True) -> Model:
    """Orders whose status code is a lookup onto statuses (its code ``id``, its ``label``),
    declared from orders (many-to-one) or from statuses (one-to-many)."""
    rel = (
        {
            "id": 2,
            "source_table_id": ORDERS,
            "target_table_id": STATUSES,
            "source_column": "status_code",
            "target_column": "id",
            "cardinality": "many-to-one",
            "alias": "status_of",
            "relation_kind": "lookup",
        }
        if declared_from_orders
        else {
            "id": 2,
            "source_table_id": STATUSES,
            "target_table_id": ORDERS,
            "source_column": "id",
            "target_column": "status_code",
            "cardinality": "one-to-many",
            "alias": "orders_in",
            "relation_kind": "lookup",
        }
    )
    return Model(
        tables=[
            _table(ORDERS, "orders", ["id", "status_code", "total"]),
            _table(STATUSES, "statuses", ["id", "label"]),
        ],
        relationships=[rel],
        column_types={
            ORDERS: _meta(("id", "integer"), ("status_code", "varchar"), ("total", "integer")),
            STATUSES: _meta(("id", "varchar"), ("label", "varchar")),
        },
        rows=[
            "CREATE TABLE pg.public.orders (id INTEGER, status_code VARCHAR, total INTEGER)",
            "CREATE TABLE pg.public.statuses (id VARCHAR, label VARCHAR)",
            "INSERT INTO pg.public.statuses VALUES ('S', 'Shipped'), ('P', 'Pending')",
            "INSERT INTO pg.public.orders VALUES (8001, 'S', 90), (8002, 'P', 10), (8003, 'S', 5)",
        ],
    )


@pytest.mark.parametrize("declared_from_orders", [True, False])
def test_a_lookups_label_is_exported_as_a_datatype_property_of_the_referencing_class(
    declared_from_orders,
):
    """REQ-2371 (amended 2026-12-03, a third kind, lookup): the ontology and SPARQL serve the
    referenced label as a datatype property of the referencing class -- each order carries its
    status's label, under a predicate of orders named by the lookup table and column; the lookup's
    key is no label."""
    model = _lookup_model(declared_from_orders)
    plan = _instance_plan(model, "class", ORDER)
    g = Graph().parse(
        data=asyncio.run(exported(plan, model.run, BASE, "turtle", model.vocab.prefixes)),
        format="turtle",
    )
    label = URIRef(column_iri(BASE, "shop", "orders", "statuses.label"))
    assert (label, URIRef(RDF_TYPE), URIRef(f"{OWL}DatatypeProperty")) in g
    assert (label, URIRef(f"{RDFS}domain"), URIRef(ORDER)) in g
    assert (label, URIRef(f"{RDFS}range"), URIRef(f"{XSD}string")) in g
    orders = set(g.subjects(URIRef(RDF_TYPE), URIRef(ORDER)))
    assert len(orders) == 3
    by_order = {str(s).rsplit("/", 1)[-1]: str(o) for s, o in g.subject_objects(label)}
    assert sorted(by_order.values()) == ["Pending", "Shipped", "Shipped"]
    assert {s for s in g.subjects(label, None)} == orders
    key = URIRef(column_iri(BASE, "shop", "orders", "statuses.id"))
    assert not any(True for _ in g.triples((None, key, None)))


def test_a_class_with_no_lookup_exports_no_lookup_label():
    model = Model()
    assert model.vocab.lookup_labels_of == {}


def test_a_scope_the_role_reads_nothing_of_is_refused():
    model = Model()
    with pytest.raises(ScopeRefused):
        plan_export(model.vocab, model.domains(), "class", f"{BASE}/vocab/shop/nothing")
    with pytest.raises(ScopeRefused):
        plan_export(model.vocab, model.domains(), "domain", "hr")


def test_a_domain_scope_holds_every_class_of_the_domain_and_the_ontology_queries():
    model = Model()
    plan = plan_export(model.vocab, model.domains(), "domain", "shop")
    owl_classes = {s for s, p, o in plan.declarations if o == f"{OWL}Class"}
    assert owl_classes == {CUSTOMER, ORDER}
    assert any(f"{RDFS}subClassOf" in q for q in plan.queries)
    # REQ-1387: a retired term's ending is in the file, as every statement of the ontology is.
    for predicate in (f"{OWL}deprecated", f"{DCTERMS}isReplacedBy"):
        assert any(predicate in q for q in plan.queries)


def test_ntriples_batches_concatenate_to_one_document():
    model = Model()
    plan = _instance_plan(model, "class", CUSTOMER)

    async def collect() -> bytes:
        return await exported(plan, model.run, BASE, "nt", {})

    whole = Graph().parse(data=asyncio.run(collect()), format="nt")
    assert set(whole) == set(_customer_export(model))


def test_the_graph_store_load_posts_each_batch_and_reports_loaded_and_refused():
    model = Model()
    plan = _instance_plan(model, "class", CUSTOMER)
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if len(seen) == 2:
            return httpx.Response(400, text="Parse error")
        return httpx.Response(201)

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await load(
                plan, runner(model.run), BASE, client, "http://store/ds/data", "urn:g", {}, 5.0
            )

    report = asyncio.run(go())
    sizes = [len(Graph().parse(data=r.content, format="nt")) for r in seen]
    assert all(r.headers["content-type"] == "application/n-triples" for r in seen)
    assert all(r.url.params["graph"] == "urn:g" for r in seen)
    assert report.loaded == sum(sizes) - sizes[1]
    assert report.errors == [f"{sizes[1]} triples refused: HTTP 400: Parse error"]


def test_the_default_graph_is_loaded_when_no_graph_is_named():
    from provisa.sparql_query.rdf_export import graph_store_url

    assert graph_store_url("http://s/ds/data", None) == ("http://s/ds/data", {"default": ""})


# --- the route: every query through export_read (the one pipeline), at the request's time travel


def _request(body: dict) -> Request:
    raw = json.dumps(body).encode()

    async def receive():
        return {"type": "http.request", "body": raw, "more_body": False}

    return Request(
        {
            "type": "http",
            "method": "POST",
            "path": "/data/sparql/export",
            "query_string": b"",
            "headers": [(b"content-type", b"application/json")],
        },
        receive,
    )


@pytest.fixture
def routed(monkeypatch):
    """The route with its role and pipeline answered by the model; ``calls`` is the as_of each
    query was run at, and ``versions`` the rows the store holds as of each recorded time."""
    import provisa.api.app as app_mod
    from provisa.api import role_surface as role_surface_mod
    from provisa.api.rest import sparql_router
    from tests.role_state import RoleState

    model = Model()
    calls: list[str | None] = []
    surface = SimpleNamespace(context=model.ctx)

    async def vocabulary_for(state, role_id, ctx, label_map):
        return model.vocab

    async def semantic_statement(query, compiled, read, surface, role_id, state):
        assert compiled.ast is not None
        sql, _, graph_vars = cypher_to_sql(compiled.ast, read.graph, {})
        sql = apply_graph_rewrites(sql, graph_vars, read.graph)
        return make_semantic_sql(sql, model.ctx).sql(dialect="postgres"), graph_vars

    async def export_read(query, lowered, role_id, state, as_of, take):
        calls.append(as_of)
        rows = model.rows_of(lowered)
        if rows:
            columns = list(rows[0])
            yield take(columns, batch_of(rows, columns))

    # A compiled query is kept under the role's surface and governance objects (REQ-2403).
    state = RoleState(contexts={"analyst": model.ctx}, masking_rules={}, tables=model.tables)
    monkeypatch.setattr(app_mod, "state", state)
    monkeypatch.setattr(sparql_router, "_resolve_role_id", lambda request, state: "analyst")
    monkeypatch.setattr(role_surface_mod, "role_surface", lambda state, role_id: surface)
    monkeypatch.setattr(sparql_router, "_build_label_map", lambda *_a: model.graph)
    monkeypatch.setattr(sparql_router, "vocabulary_for", vocabulary_for)
    monkeypatch.setattr(sparql_router, "semantic_statement", semantic_statement)
    monkeypatch.setattr(sparql_router, "export_read", export_read)
    monkeypatch.setattr(governed_plan, "role_governance", lambda *_a: model.gov)
    # The ontology queries read ontology._axioms, a control-plane table this DuckDB model does
    # not hold: the route exports the instance queries here; the integration run reads the axioms.
    from provisa.sparql_query import rdf_export

    monkeypatch.setattr(
        rdf_export,
        "plan_export",
        lambda vocab, domains, scope, value=None: _instance_plan(model, scope, value),
    )
    return SimpleNamespace(model=model, calls=calls, router=sparql_router)


def _export(routed, body: dict):
    from provisa.api.rest.sparql_router import RdfFileRequest

    return asyncio.run(routed.router.sparql_export(_request(body), RdfFileRequest(**body)))


def test_every_query_runs_through_the_pipeline_at_the_requests_as_recorded(routed):
    body = {"scope": "class", "value": CUSTOMER, "as_recorded": "2026-11-01T00:00:00"}
    response = _export(routed, body)
    assert response.status_code == 200, bytes(response.body)
    assert response.media_type == "text/turtle"
    key = request_as_of(None, "2026-11-01T00:00:00")
    assert routed.calls and set(routed.calls) == {key}


def test_an_export_at_the_same_as_recorded_yields_the_same_triples(routed):
    body = {"scope": "class", "value": CUSTOMER, "as_recorded": "2026-11-01T00:00:00"}
    first = Graph().parse(data=bytes(_export(routed, body).body), format="turtle")
    second = Graph().parse(data=bytes(_export(routed, body).body), format="turtle")
    assert len(first) > 0 and set(first) == set(second)


def test_a_malformed_as_recorded_is_refused(routed):
    response = _export(routed, {"scope": "graph", "as_recorded": "yesterday"})
    assert response.status_code == 400
    assert json.loads(bytes(response.body))["code"] == "sparql.bad_time_travel"


def test_an_unknown_class_scope_is_refused_by_name(routed):
    response = _export(routed, {"scope": "class", "value": f"{BASE}/vocab/shop/nothing"})
    assert response.status_code == 404
    assert json.loads(bytes(response.body))["code"] == "sparql.export_scope_refused"


def test_the_route_lowers_the_plans_domain_query_with_its_other_queries(routed, monkeypatch):
    """The plan's rdfs:domain query is run by ``document`` apart from ``queries``: the route lowers
    every query the plan runs (``ExportPlan.runs``), so the export and the Graph Store load answer
    it rather than fail looking it up. The DuckDB model holds no ontology._axioms, so the query
    stands in with a column of the role's classes, as the ontology's rows stand in above."""
    from provisa.sparql_query import rdf_export

    stand_in = f"CONSTRUCT {{ ?s <{DOMAIN}> <{CUSTOMER}> }} WHERE {{ ?s <{_email()}> ?o }}"
    ran: list[str] = []
    export_read = routed.router.export_read

    def recording(query, lowered, role_id, state, as_of, take):
        ran.append(query)
        return export_read(query, lowered, role_id, state, as_of, take)

    monkeypatch.setattr(routed.router, "export_read", recording)
    monkeypatch.setattr(
        rdf_export,
        "plan_export",
        lambda vocab, domains, scope, value=None: dataclasses.replace(
            _instance_plan(routed.model, scope, value), domain_query=stand_in
        ),
    )
    response = _export(routed, {"scope": "class", "value": CUSTOMER})
    assert response.status_code == 200, bytes(response.body)
    assert stand_in in ran


@pytest.mark.parametrize(
    ("role_limit", "table_limits", "streamed"),
    [(None, {}, True), (None, {ORDERS: 5}, False), (100_000, {}, False)],
    ids=["no limit", "a later table's", "the role's"],
)
def test_a_long_export_is_streamed_only_where_no_row_limit_may_cut_it(
    routed, role_limit, table_limits, streamed
):
    """REQ-1949: the headers say a query was cut, so a file one may cut is answered whole: also one
    whose first classes, past what is held, have no limit and a later table has one."""
    from fastapi.responses import StreamingResponse

    routed.model.con.execute(
        "INSERT INTO pg.public.customers SELECT i, 'name' || i, 'x' FROM range(10000, 16000) t(i)"
    )
    routed.model.gov.limit_ceiling = role_limit
    routed.model.gov.table_ceilings = table_limits
    answer = _export(routed, {"scope": "graph", "format": "ntriples"})
    assert answer.status_code == 200
    assert isinstance(answer, StreamingResponse) is streamed
