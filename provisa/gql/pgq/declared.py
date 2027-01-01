# Copyright (c) 2026 Kenneth Stott
# Canary: a3c17f58-e204-4b6d-9b1f-28d6e07c2515
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A declared property graph as a label map of its own (REQ-2515): what ``GRAPH_TABLE`` over it is
written out from, by the one front end and back end the registered model's graph is.

Each vertex table is a node type and each edge table a relationship, by the name it has in the graph,
so a table named twice is two. An edge table is the junction its edges go through; one that is also
the vertex table at its own source (or destination), by that table's primary key, is a foreign key of
that row, which is read once.

The joins name what the declaration names, whoever reads the graph: they are governed after, as the
same joins written by hand are, so a table, a column or a relationship the reader is not served is
refused, masked and filtered as it is there.
"""

# Requirements: REQ-2515

from __future__ import annotations

import threading
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, NamedTuple

import sqlglot
import sqlglot.expressions as exp

from provisa.compiler.cte_utils import folded_identifier, registered_spelling
from provisa.compiler.naming import domain_to_sql_name
from provisa.gql.label_map import (
    CypherLabelMap,
    JunctionMapping,
    NodeMapping,
    RelationshipMapping,
)
from provisa.gql.pgq.names import Kind, Names, NotInGraph, Source, no_such_graph, written
from provisa.gql.pgq.tables import ModelTables, column_of, property_of, stored, type_of
from provisa.gql.translator_union import (
    _one_type,  # pyright: ignore[reportPrivateUsage]
)
from provisa.security.rights import reaches_domain
from provisa.transpiler.graph_table import GraphTableRefused
from provisa.transpiler.sqlglot_nodes import (
    CreatePropertyGraph,
    GraphEdgeEnd,
    GraphElementTable,
    GraphLabel,
    GraphLabelAnd,
    GraphLabelNot,
    GraphLabelOr,
    GraphName,
)

if TYPE_CHECKING:
    from provisa.compiler.sql_types import CompilationContext

_SOURCE, _DESTINATION = "source", "destination"


@dataclass
class DeclaredEdge(RelationshipMapping):
    """An edge table's relationship. ``labels``: those a pattern names it by, none for every one;
    ``row_of``: the end whose own row the edge is, where its table is that end's."""

    labels: frozenset[str] = frozenset()
    row_of: str = ""


class Element(NamedTuple):
    """An element table of a graph: ``table`` the one it reads, ``labels`` each label's properties,
    a value over the table's SQL columns by the property's name."""

    name: str
    table: NodeMapping
    labels: Mapping[str, Mapping[str, exp.Expr]]


def element_name(element: GraphElementTable) -> str:
    """The name ``element`` has in its graph: its alias, else its table's."""
    return folded_identifier(element.args.get("alias") or element.this.this)


def _columns(nm: NodeMapping, names: Iterable[exp.Expr]) -> list[str] | None:
    """The SQL columns ``names`` are of ``nm``; None where the model serves one of them not."""
    found = [column_of(nm, name) for name in names]
    return None if None in found else found  # type: ignore[return-value]


def own_end(
    edge: GraphElementTable, vertices: Mapping[str, GraphElementTable], table: NodeMapping
) -> str:
    """The end of ``edge``, of ``table``, whose own row each edge is: its table is that end's, joined
    on the whole primary key of it. "" where neither is."""
    primary = {table.read_as(k) for k in table.pk_columns} if table.key_readable else set()
    for side in (_SOURCE, _DESTINATION):
        end = edge.args[side]
        vertex = vertices[folded_identifier(end.this)]
        own = [folded_identifier(k) for k in end.args["key"]]
        if (
            vertex.this == edge.this
            and own == [folded_identifier(k) for k in end.args["references"]]
            and set(own) == primary
        ):
            return side
    return ""


class DeclaredNames(Names):
    """The names of the declared graph ``tree``, whose tables are ``tables``'s. ``missing``: what it
    names that they have not, left out of it; a whole model has all of a graph in service."""

    def __init__(self, tree: CreatePropertyGraph, tables: ModelTables) -> None:
        self.missing: list[str] = []
        self._tables = tables
        self._elements: dict[str, Element] = {}
        declared = {element_name(v): v for v in tree.args["vertices"]}
        nodes: dict[str, NodeMapping] = {}
        for name, vertex in declared.items():
            element = self._element(name, vertex)
            if element is None:
                continue
            key = _columns(element.table, vertex.args["key"])
            if key is None:
                self._miss(vertex, "a column of its key")
                continue
            self._elements[name] = element
            nodes[name] = replace(
                element.table,
                label=name,
                type_name=name,
                domain_label=None,
                table_label=name,
                id_column=key[0],
                pk_columns=[stored(element.table, k) for k in key],
                key_columns=tuple(key) if len(key) > 1 else (),
                key_readable=True,
                traversal_only=False,
            )
        edges: dict[str, RelationshipMapping] = {}
        for edge in tree.args.get("edges") or ():
            name = element_name(edge)
            element = self._element(name, edge)
            if element is None:
                continue
            made = self._edge(edge, element, declared, nodes)
            if made is not None:
                self._elements[name] = element
                edges[name] = made
        self._vertex_labels = {label for n in nodes for label in self._elements[n].labels}
        self._edge_labels = {label for n in edges for label in self._elements[n].labels}
        self._edges = list(edges.values())
        graph = CypherLabelMap(
            nodes=nodes,
            relationships=edges,
            nodes_by_table={name: [name] for name in nodes},
            aliases={name: [rm] for name, rm in edges.items()},
        )
        super().__init__(graph, {nm.table_id: ("", name) for name, nm in nodes.items()}, ())

    def _miss(self, element: GraphElementTable, what: str) -> None:
        self.missing.append(f"{what} ({written(element.this.parts)})")

    def _element(self, name: str, said: GraphElementTable) -> Element | None:
        nm = self._tables.find(said.this)
        if nm is None:
            self._miss(said, "a table")
            return None
        labels: dict[str, dict[str, exp.Expr]] = {}
        for clause in said.args["labels"]:
            held = labels.setdefault(folded_identifier(clause.this), {})
            for prop in clause.args["properties"].expressions:
                read = {c: column_of(nm, c.this) for c in prop.this.find_all(exp.Column)}
                if None in read.values():
                    self._miss(said, f"a column of the property {prop.alias}")
                else:
                    held[folded_identifier(prop.args["alias"])] = prop.this
        return Element(name, nm, labels)

    def _edge(
        self,
        edge: GraphElementTable,
        element: Element,
        declared: Mapping[str, GraphElementTable],
        nodes: Mapping[str, NodeMapping],
    ) -> DeclaredEdge | None:
        joined: dict[str, tuple[NodeMapping, list[str], list[str]]] = {}
        for side in (_SOURCE, _DESTINATION):
            end: GraphEdgeEnd = edge.args[side]
            node = nodes.get(folded_identifier(end.this))
            if node is None:
                return None  # its own table is told missing
            key = _columns(element.table, end.args["key"])
            references = _columns(node, end.args["references"])
            if key is None or references is None:
                self._miss(edge, f"a column of its {side} key")
                return None
            joined[side] = node, key, references
        nm = element.table
        (source, source_key, source_ref) = joined[_SOURCE]
        (target, target_key, target_ref) = joined[_DESTINATION]
        row_of = own_end(edge, declared, nm)
        # The columns each end's row is joined by: those the edge holds it by, or, of a row that is
        # the edge itself, those it holds the other end by.
        by_source = target_key if row_of == _SOURCE else source_ref
        by_target = source_key if row_of == _DESTINATION else target_ref

        def types(of: NodeMapping, columns: list[str], to: NodeMapping, refs: list[str]) -> Any:
            return tuple(
                (
                    dict(of.property_types)[property_of(of, c)],
                    dict(to.property_types)[property_of(to, r)],
                )
                for c, r in zip(columns, refs, strict=True)
            )

        via = JunctionMapping(
            catalog_name=nm.catalog_name,
            schema_name=nm.schema_name,
            table_name=nm.sql_table_name,
            type_name=element.name,
            source_columns=tuple(stored(nm, c) for c in source_key),
            target_columns=tuple(stored(nm, c) for c in target_key),
            source_types=types(nm, source_key, source, source_ref),
            target_types=types(nm, target_key, target, target_ref),
            attributes=dict(nm.physical_properties),
            attribute_types=nm.property_types,
            published=nm.published,
        )
        return DeclaredEdge(
            rel_type=element.name,
            source_label=source.type_name,
            target_label=target.type_name,
            join_source_column=",".join(stored(source, c) for c in by_source),
            join_target_column=",".join(stored(target, c) for c in by_target),
            field_name=element.name,
            via=None if row_of else via,
            registered=True,
            source_published=source.published,
            target_published=target.published,
            row_of=row_of,
        )

    # ---- labels

    def _labels_of(self, name: str) -> frozenset[str]:
        return frozenset(self._elements[name].labels)

    def _admitted(
        self, label: exp.Expr | None, among: Iterable[str], known: Collection[str], what: str
    ) -> dict[str, frozenset[str]] | None:
        """The elements of ``among`` the label expression admits, each with those of its labels the
        expression names, none for every one; None where it names none."""
        if label is None or (isinstance(label, GraphLabel) and not label.expressions):
            return None

        def resolved(said: exp.Expr) -> str:
            parts = said.expressions
            found = registered_spelling(parts[0], known) if len(parts) == 1 else None
            if found is None:
                raise NotInGraph(f"the label {written(parts)} is of no {what} table of this graph")
            return found

        def holds(said: exp.Expr, of: frozenset[str]) -> bool:
            if isinstance(said, GraphLabelOr):
                return any([holds(part, of) for part in said.expressions])
            if isinstance(said, GraphLabelAnd):
                return all([holds(part, of) for part in said.expressions])
            if isinstance(said, GraphLabelNot):
                return not holds(said.this, of)
            return not said.expressions or resolved(said) in of

        def names(said: exp.Expr) -> set[str]:
            if isinstance(said, GraphLabelNot):
                return set()
            if isinstance(said, (GraphLabelOr, GraphLabelAnd)):
                return {name for part in said.expressions for name in names(part)}
            return {resolved(said)} if said.expressions else set(known)

        named = frozenset(names(label))
        # Every label is resolved, though no element is left to ask it of.
        holds(label, frozenset())
        return {
            name: named & self._labels_of(name)
            for name in among
            if holds(label, self._labels_of(name))
        }

    def _values(self, name: str, labels: frozenset[str]) -> dict[str, exp.Expr]:
        """The properties of the element ``name`` by the ``labels`` it is named by, or by every one.
        A property two of its labels hold is one value: the declaration was held to it."""
        held = self._elements[name].labels
        return {p: value for label in labels or held for p, value in held[label].items()}

    # ---- nodes

    def node_kinds(self, label: exp.Expr | None) -> list[Kind] | None:
        found = self._admitted(label, self.graph.nodes, self._vertex_labels, "vertex")
        return None if found is None else [Kind(t, labels=held) for t, held in found.items()]

    def both(self, first: Iterable[Kind], second: Collection[Kind]) -> list[Kind]:
        return [
            Kind(one.table, labels=_either(one.labels, other.labels))
            for one in first
            for other in second
            if one.table == other.table
        ]

    def end(self, admitted: list[Kind] | None, node_type: str) -> Kind | None:
        if admitted is None or any(kind.table == node_type for kind in admitted):
            return Kind(node_type)
        return None

    def node_property(self, said: Kind, name: exp.Expr) -> Source | None:
        prop = registered_spelling(name, self._values(said.read, said.labels))
        return None if prop is None else Source(said.read, prop)

    def value(self, kind: Kind, source: Source) -> exp.Expr:
        return self._value(source.node_type, source.prop, None)

    def _value(self, name: str, prop: str, row: str | None) -> exp.Expr:
        """What the property ``prop`` of the element ``name`` is, each column in it a property of the
        graph; of the node ``row`` where the element's row is that one's."""
        nm = self._elements[name].table
        of = None if row is None else exp.to_identifier(row, quoted=True)

        def read(node: exp.Expr) -> exp.Expr:
            if not isinstance(node, exp.Column):
                return node
            column = column_of(nm, node.this)
            assert column is not None  # one that is not served is missing, and read by no name
            return exp.column(property_of(nm, column), table=of, quoted=True)

        return self._values(name, frozenset())[prop].transform(read)

    def node_types(self, held: list[Source]) -> tuple[exp.DataType | None, list[str | None]]:
        return self._types([(s.node_type, s.prop) for s in held])

    def _types(self, held: list[tuple[str, str]]) -> tuple[exp.DataType | None, list[str | None]]:
        registered = [
            type_of(self._elements[n].table, self._values(n, frozenset())[p]) for n, p in held
        ]
        return _one_type(registered), registered

    # ---- edges

    def relationships(self, label: exp.Expr | None) -> list[RelationshipMapping] | None:
        found = self._admitted(label, self.graph.relationships, self._edge_labels, "edge")
        if found is None:
            return None
        return [
            replace(rm, labels=found[rm.rel_type])  # type: ignore[type-var]
            for rm in self._edges
            if rm.rel_type in found
        ]

    def same_relationships(
        self, first: list[RelationshipMapping], second: list[RelationshipMapping]
    ) -> list[RelationshipMapping]:
        return [
            replace(one, labels=_either(one.labels, other.labels))  # type: ignore[attr-defined]
            for one in first
            for other in second
            if one.rel_type == other.rel_type
        ]

    def free_relationships(self, named: frozenset[str]) -> list[RelationshipMapping]:
        return self._edges

    def edge_property(self, rm: RelationshipMapping, name: exp.Expr) -> str | None:
        assert isinstance(rm, DeclaredEdge)
        return registered_spelling(name, self._values(rm.field_name, rm.labels))

    def edge_value(self, rm: RelationshipMapping, prop: str, ends: tuple[str, str]) -> exp.Expr:
        assert isinstance(rm, DeclaredEdge)
        row = {"": None, _SOURCE: ends[0], _DESTINATION: ends[1]}[rm.row_of]
        return self._value(rm.field_name, prop, row)

    def edge_types(
        self, held: list[tuple[RelationshipMapping, str]]
    ) -> tuple[exp.DataType | None, list[str | None]]:
        return self._types([(rm.field_name, prop) for rm, prop in held])


def _either(one: frozenset[str], other: frozenset[str]) -> frozenset[str]:
    """The labels two occurrences of an element name it by, where none is every one."""
    return one | other if one and other else frozenset()


@dataclass(frozen=True)
class Declared:
    """A graph as the model holds it: its domain, the SQL schema and name it is read by, and its
    declaration, every part of it written."""

    domain_id: str
    schema: str
    name: str
    tree: CreatePropertyGraph

    @property
    def called(self) -> str:
        return f"{self.schema}.{self.name}"


class DeclaredGraphs:
    """The declared graphs of a model, built with it and never changed. ``ctx`` and ``registry``:
    the whole model's context, and every registered table's row."""

    def __init__(
        self,
        graphs: Iterable[Declared] = (),
        ctx: CompilationContext | None = None,
        registry: Iterable[dict[str, Any]] = (),
    ) -> None:
        self.graphs = tuple(graphs)
        self._ctx = ctx
        self._registry = registry
        self._tables: ModelTables | None = None
        self._read: dict[str, DeclaredNames] = {}
        self._lock = threading.Lock()

    def reached(self, name: GraphName, reaches: Any) -> list[Declared]:
        """The graphs of the name ``name`` in a domain ``reaches(domain id)``."""
        schema = name.args.get("db")
        return [
            g
            for g in self.graphs
            if registered_spelling(name.this, (g.name,)) is not None
            and (schema is None or registered_spelling(schema, (g.schema,)) is not None)
            and reaches(g.domain_id)
        ]

    def named(self, name: GraphName, reaches: Any) -> Declared:
        """The graph ``name`` is, of those in a domain ``reaches(domain id)``: one in another is
        refused as one that is not there is."""
        found = self.reached(name, reaches)
        if not found:
            no_such_graph(name)
        if len(found) > 1:
            raise GraphTableRefused(
                f"the name {written([name.this])!r} is of several property graphs "
                f"({', '.join(sorted(g.called for g in found))}); write its domain too"
            )
        return found[0]

    def served(self, ctx: CompilationContext) -> ModelTables:
        """The tables of the model as the role of ``ctx`` is served them."""
        return ModelTables(ctx, self._registry)

    def whole(self, graph: Declared) -> tuple[DeclaredNames, CompilationContext]:
        """``graph`` over the whole model, kept as long as the model is."""
        with self._lock:
            assert self._ctx is not None  # a model that holds a graph was built with its context
            if self._tables is None:
                self._tables = ModelTables(self._ctx, self._registry)
            names = self._read.get(graph.called)
            if names is None:
                names = self._read[graph.called] = DeclaredNames(graph.tree, self._tables)
        if names.missing:
            raise GraphTableRefused(
                f"the property graph {graph.called} names {', '.join(names.missing)}, which is no "
                "longer in the model"
            )
        return names, self._ctx


#: The graphs of a model that declares none.
NO_GRAPHS = DeclaredGraphs()


class ReaderGraphs:
    """The declared graphs one statement may read."""

    def __init__(self, graphs: DeclaredGraphs, reaches: Any, served: ModelTables | None) -> None:
        self._graphs = graphs
        self._reaches = reaches
        self._served = served

    def find(self, name: GraphName) -> tuple[DeclaredNames, CompilationContext]:
        """The names of the graph ``name`` and the context its joins are written in."""
        graph = self._graphs.named(name, self._reaches)
        if self._served is None:
            return self._graphs.whole(graph)
        return DeclaredNames(graph.tree, self._served), self._served.ctx


def for_reader(state: Any, domain_access: Iterable[str] | None) -> ReaderGraphs:
    """The declared graphs of ``state``'s model a role that reaches ``domain_access`` may read."""
    return ReaderGraphs(state.property_graphs, lambda d: reaches_domain(domain_access, d), None)


def for_author(
    state: Any, domain_access: Iterable[str] | None, ctx: CompilationContext
) -> ReaderGraphs:
    """Those graphs as the author of a view reads them, whose definition is to hold nothing its
    author may not read: of each, what the role of ``ctx`` is served."""
    graphs: DeclaredGraphs = state.property_graphs
    return ReaderGraphs(graphs, lambda d: reaches_domain(domain_access, d), graphs.served(ctx))


def declared_graph(row: Mapping[str, Any]) -> Declared:
    """A stored graph (``core.repositories.property_graph``), its declaration read."""
    # REQ-913: admin-rule -- a graph's declaration is the model's, read once where the model is built.
    tree = sqlglot.parse_one(row["definition"], read="postgres")
    assert isinstance(tree, CreatePropertyGraph)
    return Declared(
        domain_id=row["domain_id"],
        schema=domain_to_sql_name(row["domain_id"]),
        name=tree.this.name,
        tree=tree,
    )
