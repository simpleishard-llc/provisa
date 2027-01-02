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
  predicate it states, a retired term's owl:deprecated and dcterms:isReplacedBy among them
  (REQ-1387);
- each table class in scope declared an owl:Class, each column predicate and lookup label an
  owl:DatatypeProperty and each edge an owl:ObjectProperty, with their domains and ranges.

A property has one rdfs:domain (REQ-2163, amended 2026-12-07): the class that has it when there is
one, and an owl:unionOf class over the classes when there are several, since several rdfs:domain
statements mean their intersection. Its classes are every class of the vocabulary that has it and
every class the ontology states as its domain, so a scoped export states the same domain as a
whole-graph one. The same holds for its one rdfs:range (REQ-2163, amended 2026-12-07): its
vocabulary ranges (a column's or lookup label's datatype, an edge's target class) and those the
ontology states, the one range when there is one, else an owl:unionOf class over classes or an
rdfs:Datatype owl:unionOf over datatypes. A union is a blank node named from the property's IRI,
so an export is the same document each time.

Scope is the whole graph, a domain, or one class. The triples are written as Turtle or N-Triples,
streamed as the queries' rows come, or loaded into a running store over the SPARQL 1.1 Graph Store
HTTP Protocol, one query's triples per request (a long query's in several), reporting the triples
loaded and each request the store refused. The Rust encoder writes each row's triple from the read's
own batches (REQ-2194, :func:`provisa.sparql_query.results.open_graph`).
"""

# Requirements: REQ-1387, REQ-2165, REQ-2194, REQ-2371

from __future__ import annotations

import hashlib
from contextlib import aclosing
from collections.abc import AsyncGenerator, Callable
from dataclasses import dataclass, field
from typing import Any, Literal

from provisa.executor.json_encoders import _encoded as encoded
from provisa.sparql_query.results import open_graph
from provisa.sparql_query.vocabulary import (
    DCTERMS,
    OWL,
    RDF,
    RDF_TYPE,
    RDFS,
    SKOS,
    XSD,
    Vocabulary,
)

Scope = Literal["graph", "domain", "class"]
#: A triple of the vocabulary: IRIs, and blank nodes as ``_:`` and a label.
Triple = tuple[str, str, str]

_DOMAIN = f"{RDFS}domain"
_RANGE = f"{RDFS}range"

#: The ontology schema's predicates, each read from ontology._axioms in a query of its own: the
#: compiler's axiom predicates (provisa.sparql_query.compiler._AXIOM_OBJECTS) but rdfs:domain and
#: rdfs:range, whose rows are each property's members, read by the plan's ``domain_query`` and
#: ``range_query`` and stated as one domain and one range.
_AXIOM_PREDICATES = (
    f"{RDFS}subClassOf",
    f"{RDFS}subPropertyOf",
    f"{SKOS}prefLabel",
    f"{SKOS}definition",
    f"{OWL}equivalentClass",
    f"{OWL}equivalentProperty",
    f"{SKOS}exactMatch",
    # REQ-1387: a retired term's ending, and the successor a person named.
    f"{OWL}deprecated",
    f"{DCTERMS}isReplacedBy",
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
#: The bytes of one query's triples past which the load sends them, and goes on with another request.
_REQUEST_BYTES = 8 * 1024 * 1024


@dataclass(frozen=True)
class ExportPlan:
    """The CONSTRUCT queries an export answers, and the vocabulary triples it declares:
    ``declarations`` but domains and ranges, ``domains`` and ``ranges`` each declared property's
    classes and ranges in the vocabulary, and ``domain_query`` and ``range_query`` the ontology's
    rdfs:domain and rdfs:range rows, whose members join the vocabulary's (None in a plan that
    reads no ontology)."""

    queries: list[str]
    declarations: list[tuple[str, str, str]]
    domains: dict[str, list[str]]
    domain_query: str | None
    ranges: dict[str, list[str]]
    range_query: str | None

    def runs(self) -> list[str]:
        """Every query :func:`batches` asks its runner to answer: ``queries``, ``domain_query``
        and ``range_query``. A runner that lowers its queries ahead of the export lowers these."""
        return self.queries + [q for q in (self.domain_query, self.range_query) if q is not None]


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
    edges owl:ObjectProperty (their domains are :func:`_domains`, their ranges :func:`_ranges`)."""
    out: set[tuple[str, str, str]] = set()
    for label in labels:
        out.add((vocab.classes_of[label][0], RDF_TYPE, f"{OWL}Class"))
        for iri, _cp in vocab.columns_of.get(label, []):
            out.add((iri, RDF_TYPE, f"{OWL}DatatypeProperty"))
        for iri, ep in vocab.edges_of.get(label, []):
            out.add((iri, RDF_TYPE, f"{OWL}ObjectProperty"))
            out.update((iri, p, o) for p, o in _KIND_AXIOMS.get(ep.relation_kind, ()))
        for ll in vocab.lookup_labels_of.get(label, []):
            out.add((ll.iri, RDF_TYPE, f"{OWL}DatatypeProperty"))
    return sorted(out)


def _ranges_of(vocab: Vocabulary, label: str) -> list[tuple[str, str]]:
    """Each predicate IRI ``label``'s nodes have, with its range there: a column's or lookup
    label's datatype, an edge's target class."""
    return (
        [(iri, cp.datatype) for iri, cp in vocab.columns_of.get(label, [])]
        + [(iri, vocab.classes_of[ep.target][0]) for iri, ep in vocab.edges_of.get(label, [])]
        + [(ll.iri, ll.datatype) for ll in vocab.lookup_labels_of.get(label, [])]
    )


def _ranges(vocab: Vocabulary, labels: list[str]) -> dict[str, list[str]]:
    """Each property declared for ``labels``, with its range on every class of the vocabulary
    that has it -- of any label, in scope or not, so a scoped export states its whole range."""
    in_scope = {iri for label in labels for iri, _r in _ranges_of(vocab, label)}
    out: dict[str, set[str]] = {iri: set() for iri in in_scope}
    for label in vocab.classes_of:
        for iri, rng in _ranges_of(vocab, label):
            if iri in out:
                out[iri].add(rng)
    return {iri: sorted(ranges) for iri, ranges in sorted(out.items())}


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


def _union_triples(prop: str, predicate: str, kind: str, members: list[str]) -> list[Triple]:
    """``prop``'s one ``predicate`` over ``members``: the member when there is one, else a blank
    node of type ``kind`` that is the owl:unionOf them, with its list's cells, named from
    ``prop``'s IRI and ``predicate`` so the export is the same document each time."""
    if len(members) == 1:
        return [(prop, predicate, members[0])]
    tag = predicate.rsplit("#", 1)[-1]
    union = f"_:{tag}{hashlib.sha256(prop.encode()).hexdigest()[:16]}"
    cells = [f"{union}c{i}" for i in range(len(members))]
    out = [
        (prop, predicate, union),
        (union, RDF_TYPE, kind),
        (union, f"{OWL}unionOf", cells[0]),
    ]
    for cell, member, rest in zip(cells, members, [*cells[1:], f"{RDF}nil"], strict=True):
        out.append((cell, f"{RDF}first", member))
        out.append((cell, f"{RDF}rest", rest))
    return out


def domain_triples(prop: str, classes: list[str]) -> list[Triple]:
    """``prop``'s one rdfs:domain over ``classes`` (REQ-2163, amended 2026-12-07): the class when
    there is one, else an owl:unionOf class over them."""
    return _union_triples(prop, _DOMAIN, f"{OWL}Class", classes)


def range_triples(prop: str, ranges: list[str]) -> list[Triple]:
    """``prop``'s one rdfs:range over ``ranges`` (REQ-2163, amended 2026-12-07): the range when
    there is one, else the union of them -- an owl:unionOf class over classes, an rdfs:Datatype
    owl:unionOf over datatypes (OWL 2 DataUnionOf). A property ranging over both classes and
    datatypes is both an object and a datatype property, which no union states: it is refused.
    A range is a datatype when it is an xsd one: the vocabulary's datatypes are
    :func:`provisa.sparql_query.vocabulary.xsd_of`'s and the ontology's ``xsd_of_sql``'s."""
    datatypes = [r for r in ranges if r.startswith(XSD)]
    if datatypes and len(datatypes) < len(ranges):
        raise ValueError(
            f"<{prop}> ranges over both classes and datatypes {sorted(ranges)}: "
            "no one rdfs:range states it"
        )
    kind = f"{RDFS}Datatype" if datatypes else f"{OWL}Class"
    return _union_triples(prop, _RANGE, kind, ranges)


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
        _ranges(vocab, labels),
        f"CONSTRUCT {{ ?s <{_RANGE}> ?o }} WHERE {{ ?s <{_RANGE}> ?o }}",
    )


#: What is made of one batch of a query's rows: the rows' columns, and the batch as the encoders
#: read it.
Take = Callable[[list[str], Any], Any]
#: One CONSTRUCT query answered through the one pipeline: what its second argument makes of each
#: batch of its rows, whose columns are ``s``, ``p`` and ``o``.
Runner = Callable[[str, Take], AsyncGenerator[Any, None]]


async def _members(
    of_vocab: dict[str, list[str]], query: str | None, run: Runner, base: str
) -> dict[str, set[str]]:
    """Each property's members in the vocabulary (``of_vocab``) and in the ontology rows
    ``query`` answers."""
    from provisa._encoders.json import sparql  # pyright: ignore[reportMissingModuleSource]

    out = {iri: set(members) for iri, members in of_vocab.items()}
    if query is not None:

        def pairs(columns: list[str], batch: Any) -> list[tuple[str, str]]:
            return encoded(lambda: sparql.pairs(batch, base, columns))

        async with aclosing(run(query, pairs)) as answered:
            async for found in answered:
                for prop, member in found:
                    out.setdefault(prop, set()).add(member)
    return out


async def declared(plan: ExportPlan, run: Runner, base: str) -> list[Triple]:
    """The vocabulary's triples: the declarations, with each property's one domain and one range
    (its vocabulary members and those the ontology states, :func:`domain_triples`,
    :func:`range_triples`)."""
    domains = await _members(plan.domains, plan.domain_query, run, base)
    ranges = await _members(plan.ranges, plan.range_query, run, base)
    out: list[Triple] = list(plan.declarations)
    for prop in sorted(domains):
        out += domain_triples(prop, sorted(domains[prop]))
    for prop in sorted(ranges):
        out += range_triples(prop, sorted(ranges[prop]))
    return out


def _pushed(writer: Any) -> Take:
    def push(columns: list[str], batch: Any) -> bytes:
        writer.read(columns)
        return encoded(lambda: writer.push(batch))

    return push


async def document(
    plan: ExportPlan, run: Runner, base: str, fmt: str, prefixes: dict[str, str]
) -> AsyncGenerator[bytes, None]:
    """The export as one document in ``fmt`` (``results.open_graph``'s), a piece at a time: the
    vocabulary's triples, then each query's as ``run`` answers it."""
    writer = open_graph([], base, prefixes, fmt)
    triples = await declared(plan, run, base)
    yield encoded(lambda: writer.state(triples))
    for query in plan.queries:
        async with aclosing(run(query, _pushed(writer))) as chunks:
            async for chunk in chunks:
                yield chunk
    yield encoded(writer.finish)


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
    graph): the vocabulary's triples in one request, which holds its blank nodes, then each query's
    in one, or in several of no more than about ``_REQUEST_BYTES``. A request the store refuses is
    reported with its reason and the load goes on, as the Neo4j export reports each statement it
    could not import."""
    url, params = graph_store_url(endpoint, graph)
    report = LoadReport()

    async def post(chunks: list[bytes], triples: int) -> None:
        if not triples:
            return
        resp = await client.post(
            url,
            params=params,
            content=b"".join(chunks),
            headers={**headers, "Content-Type": NTRIPLES},
            timeout=timeout,
        )
        if resp.status_code // 100 == 2:
            report.loaded += triples
        else:
            report.errors.append(
                f"{triples} triples refused: HTTP {resp.status_code}: {resp.text[:200]}"
            )

    writer = open_graph([], base, {}, "nt")
    triples = await declared(plan, run, base)
    await post([encoded(lambda: writer.state(triples))], writer.triples)
    for query in plan.queries:
        writer = open_graph([], base, {}, "nt")
        chunks: list[bytes] = []
        sent = size = 0
        async with aclosing(run(query, _pushed(writer))) as written:
            async for chunk in written:
                chunks.append(chunk)
                size += len(chunk)
                if size >= _REQUEST_BYTES:
                    await post(chunks, writer.triples - sent)
                    chunks, sent, size = [], writer.triples, 0
        await post(chunks, writer.triples - sent)
    return report


__all__ = [
    "NTRIPLES",
    "ExportPlan",
    "LoadReport",
    "Runner",
    "Scope",
    "ScopeRefused",
    "declared",
    "document",
    "graph_store_url",
    "load",
    "plan_export",
]
