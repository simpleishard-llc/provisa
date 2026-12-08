# Copyright (c) 2026 Kenneth Stott
# Canary: b1b8584b-c743-49dc-a55b-461c12cd8bb4
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Bulk RDF export of the governed graph (REQ-2165): the counterpart of the Neo4j export.

An export is a list of SPARQL CONSTRUCT queries, each answered through the one pipeline as any
SPARQL query is (so it holds exactly what the exporting role reads, masks applied, at the request's
time travel), and the declarations of the role's own vocabulary:

- one query per class in scope: its instances, each typed by every class it has (its table's and
  its class term's), with each column's value -- the columns as OPTIONALs, one row each, so a
  wide table is one query and no union;
- one query per edge predicate leaving the class: its instances' edges;
- one query per lookup label of the class (REQ-2371, amended 2026-12-03: the referenced label is a
  datatype property of the referencing class): each instance's label, read through its lookup
  relationship's edge;
- the ontology schema (REQ-2163), read from ontology._axioms: one query per RDFS/OWL/SKOS
  predicate it states;
- each table class in scope declared an owl:Class, each column predicate and lookup label an
  owl:DatatypeProperty and each edge an owl:ObjectProperty, with their domains and ranges.

A property has one rdfs:domain (REQ-2163, amended 2026-12-07): the class that has it when there is
one, and an owl:unionOf class over the classes when there are several, since several rdfs:domain
statements mean their intersection. Its classes are every class of the vocabulary that has it and
every class the ontology states as its domain, so a scoped export states the same domain as a
whole-graph one. The union is a blank node named from the property's IRI, so an export is the same
document each time.

Scope is the whole graph, a domain, or one class. The triples are written as a Turtle file, as
N-Triples streamed one query's triples at a time, or loaded into a running store over the SPARQL
1.1 Graph Store HTTP Protocol, one query's triples per request, reporting the triples loaded and
each request the store refused.
"""

# Requirements: REQ-2165, REQ-2371

from __future__ import annotations

import hashlib
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Literal

from rdflib import BNode, Graph, URIRef

from provisa.sparql_query.results import rdf_term
from provisa.sparql_query.vocabulary import OWL, RDF, RDF_TYPE, RDFS, SKOS, Vocabulary

Scope = Literal["graph", "domain", "class"]
Triple = tuple[Any, Any, Any]

_DOMAIN = f"{RDFS}domain"

#: The ontology schema's predicates, each read from ontology._axioms in a query of its own: the
#: compiler's axiom predicates (provisa.sparql_query.compiler._AXIOM_OBJECTS) but rdfs:domain,
#: whose rows are each property's classes, read by the plan's ``domain_query`` and stated as one
#: domain.
_AXIOM_PREDICATES = (
    f"{RDFS}subClassOf",
    f"{RDFS}subPropertyOf",
    f"{RDFS}range",
    f"{SKOS}prefLabel",
    f"{SKOS}definition",
    f"{OWL}equivalentClass",
    f"{OWL}equivalentProperty",
    f"{SKOS}exactMatch",
)
_OWL_KINDS = (f"{OWL}Class", f"{OWL}ObjectProperty", f"{OWL}DatatypeProperty")

#: REQ-2371 (amended 2026-12-03, four kinds for inference): what each relationship kind lets a
#: reasoner infer from its edge predicate. Identity is equivalence (a sub-property of
#: owl:sameAs); lookup is functional (one referenced row per row); hierarchical is transitive (a
#: part-of chain read at any depth); related states nothing beyond the edge.
_KIND_AXIOMS: dict[str | None, tuple[tuple[str, str], ...]] = {
    "identity": ((f"{RDFS}subPropertyOf", f"{OWL}sameAs"),),
    "lookup": ((RDF_TYPE, f"{OWL}FunctionalProperty"),),
    "hierarchical": ((RDF_TYPE, f"{OWL}TransitiveProperty"),),
}

#: The Graph Store request body: N-Triples, which every store reads and which one request's
#: batch serializes to without prefixes.
NTRIPLES = "application/n-triples"


@dataclass(frozen=True)
class ExportPlan:
    """The CONSTRUCT queries an export answers, and the vocabulary triples it declares:
    ``declarations`` but domains, ``domains`` each declared property's classes in the vocabulary,
    and ``domain_query`` the ontology's rdfs:domain rows, whose classes join the vocabulary's
    (None in a plan that reads no ontology)."""

    queries: list[str]
    declarations: list[tuple[str, str, str]]
    domains: dict[str, list[str]]
    domain_query: str | None

    def runs(self) -> list[str]:
        """Every query :func:`batches` asks its runner to answer: ``queries`` and
        ``domain_query``. A runner that lowers its queries ahead of the export lowers these."""
        return self.queries + ([self.domain_query] if self.domain_query is not None else [])


class ScopeRefused(ValueError):
    """The scope names no class or domain the role reads."""


def _labels_in_scope(
    vocab: Vocabulary, domains: dict[str, str | None], scope: Scope, value: str | None
) -> list[str]:
    """The labels whose instances the export holds. ``domains`` is each label's domain."""
    if scope == "graph":
        return sorted(vocab.classes_of)
    if scope == "domain":
        found = sorted(label for label in vocab.classes_of if domains.get(label) == value)
        if not found:
            raise ScopeRefused(f"The role reads no class in domain {value}")
        return found
    labels = sorted(vocab.classes.get(value or "", []))
    if not labels:
        raise ScopeRefused(f"The role reads no class <{value}>")
    return labels


def _instances_query(vocab: Vocabulary, label: str, typed_by: str) -> str:
    """A label's instances typed by every class they have, with every column's value."""
    template = [f"?s <{RDF_TYPE}> <{c}> ." for c in vocab.classes_of[label]]
    optionals = []
    for i, (iri, _cp) in enumerate(vocab.columns_of.get(label, [])):
        template.append(f"?s <{iri}> ?o{i} .")
        optionals.append(f"OPTIONAL {{ ?s <{iri}> ?o{i} }}")
    return (
        f"CONSTRUCT {{ {' '.join(template)} }} "
        f"WHERE {{ ?s <{RDF_TYPE}> <{typed_by}> . {' '.join(optionals)} }}"
    )


def _edge_queries(vocab: Vocabulary, label: str, typed_by: str) -> list[str]:
    return [
        f"CONSTRUCT {{ ?s <{iri}> ?o }} WHERE {{ ?s <{RDF_TYPE}> <{typed_by}> ; <{iri}> ?o }}"
        for iri in sorted({iri for iri, _ep in vocab.edges_of.get(label, [])})
    ]


def _lookup_label_queries(vocab: Vocabulary, label: str, typed_by: str) -> list[str]:
    """Each lookup label of ``label``'s instances, read from the lookup row its edge reaches."""
    queries = []
    for ll in vocab.lookup_labels_of.get(label, []):
        edge = f"?s <{ll.edge}> ?t" if ll.referencing_is_source else f"?t <{ll.edge}> ?s"
        queries.append(
            f"CONSTRUCT {{ ?s <{ll.iri}> ?l }} "
            f"WHERE {{ ?s <{RDF_TYPE}> <{typed_by}> . {edge} . ?t <{ll.referenced}> ?l }}"
        )
    return queries


def _axiom_queries() -> list[str]:
    queries = [f"CONSTRUCT {{ ?s <{p}> ?o }} WHERE {{ ?s <{p}> ?o }}" for p in _AXIOM_PREDICATES]
    queries += [
        f"CONSTRUCT {{ ?s <{RDF_TYPE}> <{k}> }} WHERE {{ ?s <{RDF_TYPE}> <{k}> }}"
        for k in _OWL_KINDS
    ]
    return queries


def _properties_of(vocab: Vocabulary, label: str) -> list[str]:
    """Every predicate IRI ``label``'s nodes have: its columns', its edges' and its lookup
    labels'."""
    return (
        [iri for iri, _cp in vocab.columns_of.get(label, [])]
        + [iri for iri, _ep in vocab.edges_of.get(label, [])]
        + [ll.iri for ll in vocab.lookup_labels_of.get(label, [])]
    )


def _declarations(vocab: Vocabulary, labels: list[str]) -> list[tuple[str, str, str]]:
    """Each table class in scope an owl:Class, its column predicates owl:DatatypeProperty and its
    edges owl:ObjectProperty, with their ranges (their domains are :func:`_domains`)."""
    out: set[tuple[str, str, str]] = set()
    for label in labels:
        out.add((vocab.classes_of[label][0], RDF_TYPE, f"{OWL}Class"))
        for iri, cp in vocab.columns_of.get(label, []):
            out.add((iri, RDF_TYPE, f"{OWL}DatatypeProperty"))
            out.add((iri, f"{RDFS}range", cp.datatype))
        for iri, ep in vocab.edges_of.get(label, []):
            out.add((iri, RDF_TYPE, f"{OWL}ObjectProperty"))
            out.add((iri, f"{RDFS}range", vocab.classes_of[ep.target][0]))
            out.update((iri, p, o) for p, o in _KIND_AXIOMS.get(ep.relation_kind, ()))
        for ll in vocab.lookup_labels_of.get(label, []):
            out.add((ll.iri, RDF_TYPE, f"{OWL}DatatypeProperty"))
            out.add((ll.iri, f"{RDFS}range", ll.datatype))
    return sorted(out)


def _domains(vocab: Vocabulary, labels: list[str]) -> dict[str, list[str]]:
    """Each property declared for ``labels``, with every class of the vocabulary that has it --
    of any label, in scope or not, so a scoped export states the property's whole domain."""
    in_scope = {iri for label in labels for iri in _properties_of(vocab, label)}
    out: dict[str, set[str]] = {iri: set() for iri in in_scope}
    for label, classes in vocab.classes_of.items():
        for iri in _properties_of(vocab, label):
            if iri in out:
                out[iri].add(classes[0])
    return {iri: sorted(classes) for iri, classes in sorted(out.items())}


def domain_triples(prop: Any, classes: list[Any]) -> list[Triple]:
    """``prop``'s one rdfs:domain over ``classes`` (REQ-2163, amended 2026-12-07): the class when
    there is one, else an owl:unionOf class over them -- a blank node, with its list's cells,
    named from ``prop``'s IRI so the export is the same document each time."""
    if len(classes) == 1:
        return [(prop, URIRef(_DOMAIN), classes[0])]
    name = hashlib.sha256(str(prop).encode()).hexdigest()[:16]
    union = BNode(f"domain{name}")
    cells = [BNode(f"domain{name}c{i}") for i in range(len(classes))]
    out: list[Triple] = [
        (prop, URIRef(_DOMAIN), union),
        (union, URIRef(RDF_TYPE), URIRef(f"{OWL}Class")),
        (union, URIRef(f"{OWL}unionOf"), cells[0]),
    ]
    for i, (cell, cls) in enumerate(zip(cells, classes)):
        out.append((cell, URIRef(f"{RDF}first"), cls))
        rest = cells[i + 1] if i + 1 < len(cells) else URIRef(f"{RDF}nil")
        out.append((cell, URIRef(f"{RDF}rest"), rest))
    return out


def plan_export(
    vocab: Vocabulary, domains: dict[str, str | None], scope: Scope, value: str | None = None
) -> ExportPlan:
    """The export of ``scope`` (a domain id, or a class IRI, as ``value``) for the role whose
    vocabulary ``vocab`` is."""
    labels = _labels_in_scope(vocab, domains, scope, value)
    queries: list[str] = []
    for label in labels:
        # A label's instances are those of its own table class; a class term's, of every table
        # it grounds, each its own label.
        typed_by = vocab.classes_of[label][0]
        queries.append(_instances_query(vocab, label, typed_by))
        queries += _edge_queries(vocab, label, typed_by)
        queries += _lookup_label_queries(vocab, label, typed_by)
    queries += _axiom_queries()
    return ExportPlan(
        queries,
        _declarations(vocab, labels),
        _domains(vocab, labels),
        f"CONSTRUCT {{ ?s <{_DOMAIN}> ?o }} WHERE {{ ?s <{_DOMAIN}> ?o }}",
    )


#: One CONSTRUCT query answered through the one pipeline: its rows, each an ``s``/``p``/``o``.
Runner = Callable[[str], Awaitable[list[dict]]]


async def _triples(query: str, run: Runner, base: str) -> list[Triple]:
    batch: list[Triple] = []
    for row in await run(query):
        s, p, o = (rdf_term(row.get(k), base) for k in ("s", "p", "o"))
        # A CONSTRUCT template triple an OPTIONAL left unbound is no triple (SPARQL 1.1 16.2).
        if s is not None and p is not None and o is not None:
            batch.append((s, p, o))
    return batch


async def batches(plan: ExportPlan, run: Runner, base: str) -> AsyncIterator[list[Triple]]:
    """The export's triples, a batch at a time: the declarations with each property's one domain
    (its vocabulary classes and those the ontology states, :func:`domain_triples`), then each
    query's triples as ``run`` answers it."""
    domains: dict[Any, set[Any]] = {
        URIRef(iri): {URIRef(c) for c in classes} for iri, classes in plan.domains.items()
    }
    if plan.domain_query is not None:
        for s, _p, o in await _triples(plan.domain_query, run, base):
            domains.setdefault(s, set()).add(o)
    first: list[Triple] = [(URIRef(s), URIRef(p), URIRef(o)) for s, p, o in plan.declarations]
    for prop in sorted(domains):
        first += domain_triples(prop, sorted(domains[prop]))
    yield first
    for query in plan.queries:
        yield await _triples(query, run, base)


def _graph(triples: list[Triple], prefixes: dict[str, str]) -> Graph:
    graph = Graph(bind_namespaces="none")
    for prefix, iri in prefixes.items():
        graph.bind(prefix, iri)
    for triple in triples:
        graph.add(triple)
    return graph


async def turtle(plan: ExportPlan, run: Runner, base: str, prefixes: dict[str, str]) -> bytes:
    """The export as one Turtle document, under the vocabulary's prefixes."""
    triples: list[Triple] = []
    async for batch in batches(plan, run, base):
        triples += batch
    return _graph(triples, prefixes).serialize(format="turtle", encoding="utf-8")


def ntriples(batch: list[Triple]) -> bytes:
    """A batch as N-Triples lines: no prefixes, so batches written one after another are one
    document, and a large export is streamed a batch at a time."""
    return _graph(batch, {}).serialize(format="nt", encoding="utf-8")


@dataclass
class LoadReport:
    """A Graph Store load: the triples the store took, and why each request it refused was."""

    loaded: int = 0
    errors: list[str] = field(default_factory=list)


def graph_store_url(endpoint: str, graph: str | None) -> tuple[str, dict[str, str]]:
    """The Graph Store request's URL and query: the named graph ``graph``, else the default
    graph (SPARQL 1.1 Graph Store HTTP Protocol, 4.2 and 4.3)."""
    return endpoint, ({"graph": graph} if graph else {"default": ""})


async def load(
    plan: ExportPlan,
    run: Runner,
    base: str,
    client: Any,
    endpoint: str,
    graph: str | None,
    headers: dict[str, str],
    timeout: float,
) -> LoadReport:
    """The export POSTed to the Graph Store at ``endpoint`` (merged into ``graph``, or the default
    graph), one batch per request. A batch the store refuses is reported with its reason and the
    load goes on, as the Neo4j export reports each statement it could not import."""
    url, params = graph_store_url(endpoint, graph)
    report = LoadReport()
    async for batch in batches(plan, run, base):
        if not batch:
            continue
        resp = await client.post(
            url,
            params=params,
            content=ntriples(batch),
            headers={**headers, "Content-Type": NTRIPLES},
            timeout=timeout,
        )
        if resp.status_code // 100 == 2:
            report.loaded += len(batch)
        else:
            report.errors.append(
                f"{len(batch)} triples refused: HTTP {resp.status_code}: {resp.text[:200]}"
            )
    return report


__all__ = [
    "NTRIPLES",
    "ExportPlan",
    "LoadReport",
    "Runner",
    "Scope",
    "ScopeRefused",
    "batches",
    "graph_store_url",
    "load",
    "ntriples",
    "plan_export",
    "turtle",
]
