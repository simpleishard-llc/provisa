# Copyright (c) 2026 Kenneth Stott
# Canary: b169b29b-cc1f-4627-abf4-8fd7bb2c6279
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The vocabulary a SPARQL query is read against (REQ-2135, REQ-2141): which IRI names which
class, which property and which edge of the graph mapping Cypher uses.

Data and vocabulary are kept apart, instances under ``/id/`` (:mod:`provisa.gql.iri`) and the
vocabulary under ``/vocab/``:

- a table's class, ``{base}/vocab/{domain}/{table}``; every table is a class, its rows its
  instances (the W3C Direct Mapping);
- a column's predicate, ``{base}/vocab/{domain}/{table}#{column}``, for a column bound to no
  property term: two columns of one name need not mean the same thing;

  ``{table}`` and ``{column}`` are model names (REQ-1385, THE IDENTIFIER IS THE NAME): the alias
  when one is set, never the physical name, so a physical rename under an alias leaves the IRI as
  it was and a change of the alias changes it;
- a term's class or property, ``{base}/vocab/term/{name}``: a class term types the instances of
  the tables it grounds besides their table class, and a property term is the predicate of the
  columns it grounds, in place of their own (REQ-2163, A TERM-BOUND COLUMN'S PROPERTY IS THE
  TERM'S): one IRI shared by every class that has it, as a Cypher property key is. Its
  rdfs:domain is the class when one has it, and an owl:unionOf class over them when several do
  (REQ-2163, amended 2026-12-07: several rdfs:domain statements mean their intersection). A term
  the ontology states an owl:ObjectProperty (every column it binds a many-to-one key to a table a
  Class types, ontology._axioms) is an edge predicate instead, over the relationships of those
  keys: its values are the referenced instances' IRIs, not literals (REQ-2163, amended
  2026-12-09);
- an edge type, ``{base}/vocab/rel/{relationship type}``;
- a lookup's label on the referencing class (REQ-2371, amended 2026-12-03: the ontology and SPARQL
  serve the referenced label as a datatype property of the referencing class),
  ``{base}/vocab/{domain}/{table}#{lookup table}.{column}``, named by the lookup table and column
  as entity resolution names a lookup's attributes: a text column of the lookup table besides the
  key it is referenced on (:class:`LookupLabel`).

Each segment is percent-encoded as an instance key is. The vocabulary is built for one role, from
the label map built for it, so a class or predicate the role cannot read is not in it.
"""

# Requirements: REQ-1385, REQ-2135, REQ-2141, REQ-2163, REQ-2371

from __future__ import annotations

from collections import defaultdict
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote

from provisa.core.parameters import given_names
from provisa.gql.label_map import CypherLabelMap

RDF = "http://www.w3.org/1999/02/22-rdf-syntax-ns#"
RDFS = "http://www.w3.org/2000/01/rdf-schema#"
OWL = "http://www.w3.org/2002/07/owl#"
SKOS = "http://www.w3.org/2004/02/skos/core#"
XSD = "http://www.w3.org/2001/XMLSchema#"
RDF_TYPE = f"{RDF}type"

# A column's SQL type as the xsd datatype of its literals.
_XSD_OF_SQL = (
    (
        ("tinyint", "smallint", "integer", "int", "bigint", "hugeint", "int2", "int4", "int8"),
        "integer",
    ),
    (("decimal", "numeric", "number"), "decimal"),
    (("double", "float", "real", "float4", "float8"), "double"),
    (("boolean", "bool"), "boolean"),
    (("timestamp", "datetime", "timestamptz"), "dateTime"),
    (("date",), "date"),
    (("time",), "time"),
)


def xsd_of(sql_type: str) -> str:
    """The xsd datatype of a column of ``sql_type``; text, and anything else, is a string."""
    head = sql_type.strip().lower().split("(")[0].split(" ")[0]
    for names, xsd in _XSD_OF_SQL:
        if head in names:
            return f"{XSD}{xsd}"
    return f"{XSD}string"


def xsd_of_sql(column: str) -> str:
    """:func:`xsd_of` as a PostgreSQL expression over the SQL type held in ``column`` (REQ-2163:
    a Property's range in ontology._axioms), from the same table."""
    head = f"LOWER(SPLIT_PART(SPLIT_PART(TRIM({column}), '(', 1), ' ', 1))"
    whens = " ".join(
        f"WHEN {head} IN ({', '.join(repr(n) for n in names)}) THEN '{XSD}{xsd}'"
        for names, xsd in _XSD_OF_SQL
    )
    return f"CASE {whens} ELSE '{XSD}string' END"


def under_base(iri: str, base: str) -> bool:
    """Whether ``iri`` is in the model's namespace: the base IRI or under it (REQ-2135, amended
    2026-11-23: a graph IRI there is the model's own graph, any other a session graph)."""
    return iri == base or iri.startswith(f"{base}/")


def _seg(value: str) -> str:
    return quote(value, safe="")


@dataclass(frozen=True)
class ColumnPredicate:
    """A predicate read from a property of nodes of ``label``."""

    label: str
    prop: str
    datatype: str


@dataclass(frozen=True)
class EdgePredicate:
    """A predicate read from edges of ``rel_type``, ``source`` to ``target``."""

    rel_type: str
    source: str
    target: str
    #: What it joins: the same for a join declared from both ends (RelationshipMapping.join).
    join: str = field(compare=False)
    #: REQ-2371: the declaring relationship's kind (RelationshipMapping.relation_kind), None when
    #: no relationship with a kind declares it.
    relation_kind: str | None = field(default=None, compare=False)


@dataclass(frozen=True)
class LookupLabel:
    """REQ-2371: a lookup table's label served as a datatype property of the class referencing
    it. ``iri`` is the referencing class's predicate, ``edge`` the lookup relationship's edge
    predicate and ``referencing_is_source`` which end of it the referencing class is, and
    ``referenced`` the lookup table's column predicate the label is read by."""

    iri: str
    edge: str
    referencing_is_source: bool
    referenced: str
    datatype: str


@dataclass(frozen=True)
class Grounding:
    """The curated terms (REQ-2141), by the labels and properties of the label map: the class term
    of a label's table, and the property terms of a label's properties."""

    class_terms: dict[str, str] = field(default_factory=dict)  # label → term name
    property_terms: dict[tuple[str, str], tuple[str, ...]] = field(default_factory=dict)
    #: REQ-2163 (amended 2026-12-09): (label, property, term) for each property bound to a term
    #: the ontology states an owl:ObjectProperty → the labels of the tables the property is a
    #: many-to-one key to (none when the role reads none of them).
    object_terms: dict[tuple[str, str, str], tuple[str, ...]] = field(default_factory=dict)


@dataclass(frozen=True)
class SessionPart:
    """What a query reads of the principal's graph session (REQ-2135, amended 2026-11-23;
    provisa.sparql_query.session_graph.read_over): its labels a node is read by, its graph tags,
    and the node each IRI names in each graph."""

    #: The session's own labels (no model table): a class's, a graph tag's, and "" for a node
    #: with neither. A node of one is told apart by its graph identity (``__graph_id``).
    labels: frozenset[str]
    #: Each session graph's IRI -> its tag (a label every node of that graph carries).
    tags: Mapping[str, str]
    #: (IRI, graph IRI, "" for the default graph) -> the session node that IRI names there.
    nodes: Mapping[tuple[str, str], str]
    #: A model label the overlay reads from the session (a relationship ends on its rows) -> its
    #: model table's name, which its subjects' IRIs name.
    model_tables: Mapping[str, str]

    def nodes_of(self, iri: str, graph: str | None) -> list[str]:
        """The session nodes ``iri`` names in ``graph`` (None: the default graph)."""
        held = self.nodes.get((iri, graph or ""))
        return [held] if held is not None else []


@dataclass
class Vocabulary:
    base: str
    #: class IRI → the labels whose nodes it types
    classes: dict[str, list[str]]
    #: label → every class IRI typing its nodes (its table class first)
    classes_of: dict[str, list[str]]
    columns: dict[str, list[ColumnPredicate]]
    edges: dict[str, list[EdgePredicate]]
    #: label → (predicate IRI, ColumnPredicate) for each predicate its nodes have
    columns_of: dict[str, list[tuple[str, ColumnPredicate]]]
    edges_of: dict[str, list[tuple[str, EdgePredicate]]]
    prefixes: dict[str, str]
    #: the labels whose tables are read by arguments, which no path includes (REQ-2135)
    parameterized: frozenset[str]
    #: The graph session's part, when the principal's session holds objects (REQ-2135).
    session: SessionPart | None = None
    #: REQ-2371: label → each lookup label served as a datatype property of its class.
    lookup_labels_of: dict[str, list[LookupLabel]] = field(default_factory=dict)

    def labels_of_class(self, iri: str) -> list[str]:
        return self.classes.get(iri, [])

    def property_iri(self, label: str, prop: str) -> str | None:
        """The predicate ``label``'s property ``prop`` is published under: its first property
        term's IRI when a term binds it, else its column's own; None when it has none."""
        return next((iri for iri, cp in self.columns_of.get(label, []) if cp.prop == prop), None)


def table_class_iri(base: str, domain: str, table: str) -> str:
    return f"{base}/vocab/{_seg(domain)}/{_seg(table)}"


def column_iri(base: str, domain: str, table: str, column: str) -> str:
    return f"{table_class_iri(base, domain, table)}#{_seg(column)}"


def term_iri(base: str, name: str) -> str:
    return f"{base}/vocab/term/{_seg(name)}"


def edge_iri(base: str, rel_type: str) -> str:
    return f"{base}/vocab/rel/{_seg(rel_type)}"


def build_vocabulary(
    lm: CypherLabelMap,
    base: str,
    column_types: dict[tuple[str, str], str],
    grounding: Grounding,
) -> Vocabulary:
    """The vocabulary of ``lm``'s nodes and relationships. ``column_types`` is each
    (label, property)'s SQL type. A node with no domain has no IRI and so no vocabulary."""
    classes: dict[str, list[str]] = defaultdict(list)
    classes_of: dict[str, list[str]] = defaultdict(list)
    columns: dict[str, list[ColumnPredicate]] = defaultdict(list)
    columns_of: dict[str, list[tuple[str, ColumnPredicate]]] = defaultdict(list)
    edges: dict[str, list[EdgePredicate]] = defaultdict(list)
    edges_of: dict[str, list[tuple[str, EdgePredicate]]] = defaultdict(list)
    prefixes = {"rdf": RDF, "rdfs": RDFS, "owl": OWL, "skos": SKOS, "xsd": XSD}

    for label, nm in lm.nodes.items():
        if not nm.domain_id or nm.traversal_only:
            continue
        own = table_class_iri(base, nm.domain_id, nm.model_name)
        prefixes.setdefault(nm.domain_id, f"{base}/vocab/{_seg(nm.domain_id)}/")
        class_iris = [own]
        if label in grounding.class_terms:
            class_iris.append(term_iri(base, grounding.class_terms[label]))
        for c in class_iris:
            classes[c].append(label)
            classes_of[label].append(c)
        for prop in nm.properties:
            datatype = xsd_of(column_types.get((label, prop), "varchar"))
            cp = ColumnPredicate(label, prop, datatype)
            terms = grounding.property_terms.get((label, prop), ())
            iris = (
                # An object property's term is an edge predicate (_term_edges), no column's.
                [term_iri(base, t) for t in terms if (label, prop, t) not in grounding.object_terms]
                if terms
                else [column_iri(base, nm.domain_id, nm.model_name, nm.property_model_name(prop))]
            )
            for iri in iris:
                columns[iri].append(cp)
                columns_of[label].append((iri, cp))
        # REQ-1986: a parameter is given a value under its own name and its alias alike; a name
        # one of the node's columns is published under stays that column's.
        for fact in nm.parameters:
            cp = ColumnPredicate(label, fact.column, xsd_of(fact.type or "varchar"))
            for name in given_names(fact):
                iri = column_iri(base, nm.domain_id, nm.model_name, name)
                if any(iri == held for held, _ in columns_of[label]):
                    continue
                columns[iri].append(cp)
                columns_of[label].append((iri, cp))

    all_rels = [*lm.relationships.values(), *(r for rs in lm.aliases.values() for r in rs)]
    for rel in all_rels:
        if rel.source_label not in classes_of or rel.target_label not in classes_of:
            continue
        ep = EdgePredicate(
            rel.rel_type, rel.source_label, rel.target_label, rel.join, rel.relation_kind
        )
        iri = edge_iri(base, rel.rel_type)
        if ep not in edges[iri]:
            edges[iri].append(ep)
            edges_of[rel.source_label].append((iri, ep))
    for iri, ep in _term_edges(lm, base, all_rels, classes_of, grounding):
        if ep not in edges[iri]:
            edges[iri].append(ep)
            edges_of[ep.source].append((iri, ep))
    prefixes.setdefault("rel", f"{base}/vocab/rel/")
    prefixes.setdefault("term", f"{base}/vocab/term/")
    lookup_labels_of = _lookup_labels(lm, base, all_rels, classes_of, columns_of)
    return Vocabulary(
        base=base,
        classes=dict(classes),
        classes_of=dict(classes_of),
        columns=dict(columns),
        edges=dict(edges),
        columns_of=dict(columns_of),
        edges_of=dict(edges_of),
        prefixes=prefixes,
        parameterized=frozenset(
            label for label, nm in lm.nodes.items() if label in classes_of and nm.parameterized
        ),
        lookup_labels_of=lookup_labels_of,
    )


def _term_edges(
    lm: CypherLabelMap,
    base: str,
    rels: list[Any],
    classes_of: Mapping[str, list[str]],
    grounding: Grounding,
) -> list[tuple[str, EdgePredicate]]:
    """REQ-2163 (amended 2026-12-09): each term the ontology states an owl:ObjectProperty as an
    edge predicate of the relationships its key columns join on: a relationship of the column's
    label, many-to-one onto a table the key references, joined on that column alone. Its object is
    the referenced instance, named by its IRI, as the relationship's own edge predicate names it.
    The edge states no relationship kind: the term spans relationships of any kind."""
    out: list[tuple[str, EdgePredicate]] = []
    for (label, prop, term), targets in grounding.object_terms.items():
        if label not in classes_of:
            continue
        nm = lm.nodes[label]
        columns = {nm.properties.get(prop), nm.physical_properties.get(prop)} - {None}
        for rel in rels:
            if (
                rel.source_label == label
                and rel.target_label in targets
                and rel.target_label in classes_of
                and not rel.many
                and rel.via is None
                and rel.source_expr is None
                and rel.target_expr is None
                and rel.source_constant is None
                and rel.join_source_column in columns
            ):
                ep = EdgePredicate(rel.rel_type, label, rel.target_label, rel.join, None)
                out.append((term_iri(base, term), ep))
    return out


def _lookup_labels(
    lm: CypherLabelMap,
    base: str,
    rels: list[Any],
    classes_of: Mapping[str, list[str]],
    columns_of: Mapping[str, list[tuple[str, ColumnPredicate]]],
) -> dict[str, list[LookupLabel]]:
    """REQ-2371: each lookup relationship's labels, by the label of the class referencing it. A
    lookup is many-to-one onto the lookup table's key: declared from the referencing table, the
    lookup table is its target; declared one-to-many, its source. Its labels are the lookup
    table's text columns besides that key. A junction-backed or expression-joined relationship
    names no one key column, and serves none."""
    out: dict[str, dict[str, LookupLabel]] = defaultdict(dict)
    for rel in rels:
        if rel.relation_kind != "lookup" or rel.via is not None:
            continue
        if rel.source_expr or rel.target_expr or rel.source_constant is not None:
            continue
        if rel.source_label not in classes_of or rel.target_label not in classes_of:
            continue
        if rel.many:
            referencing, lookup, key = rel.target_label, rel.source_label, rel.join_source_column
        else:
            referencing, lookup, key = rel.source_label, rel.target_label, rel.join_target_column
        ref_nm, lookup_nm = lm.nodes[referencing], lm.nodes[lookup]
        assert ref_nm.domain_id is not None  # a class: a node with no domain has none
        seen: set[str] = set()
        for referenced, cp in columns_of.get(lookup, []):
            if cp.prop in seen or cp.datatype != f"{XSD}string":
                continue
            if key in (
                lookup_nm.properties.get(cp.prop),
                lookup_nm.physical_properties.get(cp.prop),
            ):
                continue
            seen.add(cp.prop)
            name = f"{lookup_nm.model_name}.{lookup_nm.property_model_name(cp.prop)}"
            iri = column_iri(base, ref_nm.domain_id, ref_nm.model_name, name)
            out[referencing].setdefault(
                iri,
                LookupLabel(
                    iri, edge_iri(base, rel.rel_type), not rel.many, referenced, cp.datatype
                ),
            )
    return {label: list(held.values()) for label, held in out.items()}


def _props_by_column(nm) -> dict[str, str]:
    """A node's properties by the column each reads: its physical name, and its SQL one."""
    out = {col: prop for prop, col in nm.properties.items()}
    out.update({col: prop for prop, col in nm.physical_properties.items()})
    return out


def property_terms_of(terms: Iterable[str], class_names: Collection[str]) -> tuple[str, ...]:
    """The terms a column is published under: those it is bound to that are no Class term.
    REQ-2163 (amended 2026-12-17): a column grounded to an entity's Class term as its name or
    identifier (REQ-2281) keeps its own property IRI, so a Class term's IRI names the class alone
    and is never also a property; only a plain term's binding takes the term's IRI."""
    return tuple(t for t in terms if t not in class_names)


def grounding_from_refs(
    lm: CypherLabelMap,
    table_terms: dict[int, str],
    column_terms: dict[tuple[int, str], list[str]],
    object_terms: set[str],
    key_targets: dict[tuple[int, str], list[int]],
) -> Grounding:
    """The grounding of ``lm`` from the glossary's references: ``table_terms`` the class term of
    each registered table by its id, ``column_terms`` the terms of each (table id, column) a term
    reference names, ``object_terms`` the terms the ontology states an owl:ObjectProperty and
    ``key_targets`` the tables each column they bind is a many-to-one key to
    (glossary.object_key_targets). A reference to what ``lm`` does not hold (a table the role
    cannot read) grounds nothing here."""
    class_terms: dict[str, str] = {}
    property_terms: dict[tuple[str, str], tuple[str, ...]] = {}
    objects: dict[tuple[str, str, str], tuple[str, ...]] = {}
    labels_of_table: dict[int, list[str]] = defaultdict(list)
    for label, nm in lm.nodes.items():
        labels_of_table[nm.table_id].append(label)
    class_names = set(table_terms.values())
    for label, nm in lm.nodes.items():
        if nm.table_id in table_terms:
            class_terms[label] = table_terms[nm.table_id]
        by_column = _props_by_column(nm)
        for (table_id, column), terms in column_terms.items():
            kept = property_terms_of(terms, class_names)
            if table_id == nm.table_id and column in by_column and kept:
                prop = by_column[column]
                property_terms[(label, prop)] = kept
                for term in kept:
                    if term in object_terms:
                        # An object property's every bound column is such a key (_axioms).
                        objects[(label, prop, term)] = tuple(
                            t
                            for tid in key_targets[(table_id, column)]
                            for t in labels_of_table[tid]
                        )
    return Grounding(class_terms, property_terms, objects)


def column_types_of(lm: CypherLabelMap, ctx: Any) -> dict[tuple[str, str], str]:
    """Each (label, property)'s SQL type, from the compilation context's columns."""
    aggregate_columns: dict[int, list[tuple[str, str]]] = ctx.aggregate_columns
    out: dict[tuple[str, str], str] = {}
    for label, nm in lm.nodes.items():
        by_column = _props_by_column(nm)
        for column, sql_type in aggregate_columns.get(nm.table_id, []):
            if column in by_column:
                out[(label, by_column[column])] = sql_type
    return out


def concepts_of(base: str, terms: list[dict]) -> list[dict]:
    """The Concept terms of ``terms`` (glossary list rows) an agent may see by name: a term that
    grounds no table and no column (REQ-2141) and that ``agent_visible`` admits (REQ-1387), as
    IRIs."""
    return [
        {
            "iri": term_iri(base, t["name"]),
            "name": t["name"],
            "definition": t["definition"],
            "domains": list(t["domains"]),
        }
        for t in terms
        if t["is_abstract"] and t["agent_visible"]
    ]


def superclasses_of(
    base: str, terms: list[dict], edges: list[tuple[int, int, str]]
) -> dict[str, list[str]]:
    """Each term's superclasses (REQ-2135, VISUALIZER VOCABULARY): the terms it is a KIND_OF, as
    IRIs. ``terms`` are the glossary rows the role reads (``id``, ``name``); an edge to or from a
    term outside them is no superclass, so the role learns no term it cannot read. ``edges`` are
    (from term id, to term id, relationship type)."""
    names = {t["id"]: t["name"] for t in terms}
    out: dict[str, list[str]] = {}
    for from_id, to_id, rel_type in edges:
        if rel_type == "KIND_OF" and from_id in names and to_id in names:
            out.setdefault(term_iri(base, names[from_id]), []).append(term_iri(base, names[to_id]))
    return out


def term_domains_of(base: str, terms: list[dict]) -> dict[str, list[str]]:
    """Each term's domains (REQ-1591, ``domains`` on a glossary list row) by its IRI, so a client
    shows a term when one of its domains is checked (REQ-1723)."""
    return {term_iri(base, t["name"]): list(t["domains"]) for t in terms}


def vocabulary_document(
    vocab: Vocabulary,
    concepts: list[dict],
    superclasses: Mapping[str, list[str]],
    term_domains: Mapping[str, list[str]],
) -> dict:
    """The vocabulary as GET /data/sparql/vocabulary answers it: its base and prefixes; each class
    (a table's own, or a Class term) with the labels it types and, for a Class term, the terms it
    is a KIND_OF (:func:`superclasses_of`); each predicate: a column's own once per column, with
    its label, property and datatype, and a Property term once, with ``classes``, one per class
    whose column binds it -- the members of its rdfs:domain, a union when there are several --
    each that class's IRI with its label, property and datatype (REQ-2163); each edge type with its source, its target and its ``join``, the same for a join
    declared from both ends; and the live Concept terms (:func:`concepts_of`). A class says it is
    ``parameterized`` when every label it types is read by arguments, and ``parameterized_labels``
    names those it types that are, which no path includes (REQ-2135). A Class or Property term, and
    a Concept, carries its ``domains`` (:func:`term_domains_of`); a term with none is in no domain,
    and a client shows it under every selection (REQ-1723, REQ-2163)."""
    term_root = f"{vocab.base}/vocab/term/"

    def kind(iri: str, own: str) -> str:
        return "term" if iri.startswith(term_root) else own

    def terms_part(iri: str) -> dict:
        return {"domains": list(term_domains.get(iri, []))} if iri.startswith(term_root) else {}

    def predicate(iri: str, cps: list[ColumnPredicate]) -> list[dict]:
        if not iri.startswith(term_root):
            return [
                {
                    "iri": iri,
                    "kind": "column",
                    "label": cp.label,
                    "property": cp.prop,
                    "datatype": cp.datatype,
                }
                for cp in cps
            ]
        classes = [
            {
                "class": vocab.classes_of[cp.label][0],
                "label": cp.label,
                "property": cp.prop,
                "datatype": cp.datatype,
            }
            for cp in cps
        ]
        return [{"iri": iri, "kind": "term", "classes": classes, **terms_part(iri)}]

    return {
        "base": vocab.base,
        "prefixes": dict(vocab.prefixes),
        "classes": [
            {
                "iri": iri,
                "kind": kind(iri, "table"),
                "labels": list(labels),
                "parameterized": all(label in vocab.parameterized for label in labels),
                "parameterized_labels": [x for x in labels if x in vocab.parameterized],
                "superclasses": list(superclasses.get(iri, [])),
                **terms_part(iri),
            }
            for iri, labels in vocab.classes.items()
        ],
        "predicates": [
            entry for iri, cps in vocab.columns.items() for entry in predicate(iri, cps)
        ],
        "edges": [
            {
                "iri": iri,
                "type": ep.rel_type,
                "source": ep.source,
                "target": ep.target,
                "join": ep.join,
            }
            for iri, eps in vocab.edges.items()
            for ep in eps
        ],
        "concepts": concepts,
    }
