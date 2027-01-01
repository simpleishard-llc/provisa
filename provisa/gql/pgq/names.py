# Copyright (c) 2026 Kenneth Stott
# Canary: bd616533-df64-47c1-96b3-474863c09332
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What the names of a ``GRAPH_TABLE`` stand for (REQ-2515): a graph, a label, a relationship, a
property. Each is spelled as SQL spells it and found in the label map every graph language reads
(gql.label_map), by the one rule a node's labels are resolved by (translator.resolve_node_type).

A row answers to its table's label and to the label of the ontology Class its table is grounded in,
so what a node may be is a :class:`Kind`: a table, a Class, or a table's rows that are in a Class.
"""

# Requirements: REQ-2515

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass
from typing import Any, NoReturn

import sqlglot.expressions as exp

from provisa.compiler.cte_utils import folded_identifier, registered_spelling
from provisa.compiler.ontology_classes import class_view_key, is_class_table_id, member_value
from provisa.core.domain_policy import MODEL_GRAPH
from provisa.gql.label_map import CypherLabelMap, NodeMapping, RelationshipMapping
from provisa.gql.translator import resolve_node_type
from provisa.gql.translator_union import attribute_type, union_type
from provisa.transpiler.graph_table import GraphTableRefused, not_served
from provisa.transpiler.sqlglot_nodes import (
    GraphLabelAnd,
    GraphLabelNot,
    GraphLabelOr,
    GraphName,
)


def written(identifiers: Iterable[exp.Expr]) -> str:
    """A name as the statement writes it, for a refusal."""
    return ".".join(i.name for i in identifiers)


def is_model_graph(name: GraphName) -> bool:
    return name.args.get("db") is None and is_reserved(name.this)


def is_reserved(name: exp.Expr) -> bool:
    """Whether ``name`` is the model graph's, which no table and no declared graph may take."""
    return registered_spelling(name, (MODEL_GRAPH,)) is not None


def no_such_graph(name: GraphName) -> NoReturn:
    """Refuse a graph that is not there, or that its reader may not know is."""
    parts = [name.args[part] for part in ("db", "this") if name.args.get(part) is not None]
    raise GraphTableRefused(
        f"there is no property graph {written(parts)!r}; the registered model is the graph "
        f"{MODEL_GRAPH}"
    )


class NotInGraph(GraphTableRefused):
    """A name of a GRAPH_TABLE that the role's graph has not: one never registered, or one the role
    may not read, of which it says no more. ``label``: a node's label as written;
    ``relationships``: the names of relationships; ``tables``: tables, by id. A property is of the
    tables, or along the relationships, that its element may be."""

    def __init__(
        self,
        why: str,
        *,
        label: Iterable[exp.Expr] = (),
        relationships: Iterable[str] = (),
        tables: Iterable[int] = (),
    ) -> None:
        super().__init__(why)
        self.label = [folded_identifier(i) for i in label]
        self.relationships = {name.lower() for name in relationships}
        self.tables = set(tables)

    def tables_named(  # REQ-1386
        self, registered: Mapping[str, int], relationships: Iterable[Mapping[str, Any]]
    ) -> list[int]:
        """The ids of the registered tables the refused name is of, whoever may read them, as the
        record of the same read by hand names them: ``registered``, each table's id by the names a
        statement knows it by; ``relationships``, the registry's."""
        found = set(self.tables)
        for name, table_id in registered.items():
            parts = name.split(".")
            if self.label and self.label in (parts[-len(self.label) :], parts[:-1]):
                found.add(table_id)
        for rel in relationships:
            if (rel.get("alias") or rel["computed_cypher_alias"]).lower() in self.relationships:
                ends = rel["source_table_id"], rel["target_table_id"], rel.get("via_table_id")
                found |= {t for t in ends if t is not None}
        return sorted(found)


@dataclass(frozen=True)
class Kind:
    """What a node is a row of, by its node types: the table ``table``, the ontology Class
    ``of_class``, or, with both, the table's rows that are in the Class. ``labels``: of a declared
    graph, those of the table's labels a pattern names it by, none for every one."""

    table: str | None = None
    of_class: str | None = None
    labels: frozenset[str] = frozenset()

    @property
    def read(self) -> str:
        """The node type whose rows are read: the table's, where it is known."""
        node_type = self.table or self.of_class
        assert node_type is not None
        return node_type


@dataclass(frozen=True)
class Source:
    """The property ``prop`` of the graph's node type ``node_type``."""

    node_type: str
    prop: str


def _any_of(label: exp.Expr | None) -> list[exp.Expr] | None:
    """The labels an element of the model's graph may have any one of; None for any label at all. A
    table has one label there, and a relationship one name, so no more is asked of them."""
    if label is None:
        return None
    for kind, said in ((GraphLabelAnd, "conjunction (&)"), (GraphLabelNot, "negation (!)")):
        if label.find(kind) is not None:
            not_served(f"a label {said} over the graph {MODEL_GRAPH}")
    options = label.expressions if isinstance(label, GraphLabelOr) else [label]
    return None if any(not option.expressions for option in options) else options


class Names:
    """The names of one role's graph. ``graph``: its label map; ``addresses``: each table's SQL
    schema and name (``NamesTable.sql_address``) by its id; ``classes``: the model's Class tables
    (``ontology_classes.class_tables``)."""

    def __init__(
        self,
        graph: CypherLabelMap,
        addresses: Mapping[int, tuple[str, str]],
        classes: Iterable[dict[str, Any]],
    ) -> None:
        self.graph = graph
        self._sql = graph.sql_named(addresses)
        types = {nm.table_id: t for t, nm in graph.nodes.items()}
        self._classes: dict[str, dict[str, Any]] = {
            types[row["id"]]: row for row in classes if row["id"] in types
        }
        #: Each Class's node type -> its tables' this role reads.
        self._members = {
            of_class: {
                types[b["table_id"]]
                for b in row["class_bindings"]
                if b["table_id"] in types and graph.end_reads(types[b["table_id"]])
            }
            for of_class, row in self._classes.items()
        }

    def label_of(self, node_type: str) -> str:
        return self._sql.nodes[node_type].label

    # ---- nodes

    def kind(self, node_type: str) -> Kind:
        if is_class_table_id(self.graph.nodes[node_type].table_id):
            return Kind(of_class=node_type)
        return Kind(node_type)

    def meet(self, one: Kind, other: Kind) -> Kind | None:
        """What a node that is both is; None where no row is both. A table is grounded in one
        Class, so no row is in two."""
        if one.table and other.table and one.table != other.table:
            return None
        if one.of_class and other.of_class and one.of_class != other.of_class:
            return None
        met = Kind(one.table or other.table, one.of_class or other.of_class)
        if met.table and met.of_class and met.table not in self._members[met.of_class]:
            return None
        return met

    def both(self, first: Iterable[Kind], second: Collection[Kind]) -> list[Kind]:
        """What a node both ``first`` and ``second`` admit may be."""
        met = (self.meet(one, other) for one in first for other in second)
        return list(dict.fromkeys(kind for kind in met if kind is not None))

    def end(self, admitted: list[Kind] | None, node_type: str) -> Kind | None:
        """What a node is that stands at an end of ``node_type`` of a relationship, its pattern's
        labels admitting ``admitted`` (None: it names none); None where it cannot stand there."""
        if admitted is None:
            # The table at the end of a relationship a pattern names is read by the role's rights.
            return self.kind(node_type) if self.graph.free_end_reads(node_type) else None
        return next(iter(self.both(admitted, [self.kind(node_type)])), None)

    def named_types(self, kinds: Iterable[Kind]) -> frozenset[str]:
        """The node types a pattern names by the labels that admit ``kinds``: a Class names each of
        its tables."""
        named: set[str] = set()
        for kind in kinds:
            named.add(kind.read)
            if kind.table is None:
                named |= self._members.get(kind.read, set())
        return frozenset(named)

    def free_kinds(self) -> list[Kind]:
        """What a node of no label may be: a row of any table. An ontology Class holds rows of the
        tables grounded in it, which are nodes already."""
        return [Kind(t) for t in self.graph.nodes if self.free_end(t)]

    def free_end(self, node_type: str) -> bool:
        """Whether a node of no label may be of ``node_type``."""
        nm = self.graph.nodes[node_type]
        return (
            not is_class_table_id(nm.table_id)
            and not nm.traversal_only
            and self.graph.free_end_reads(node_type)
        )

    def node_kinds(self, label: exp.Expr | None) -> list[Kind] | None:
        """What a node pattern's label expression admits; None where it names none."""
        options = _any_of(label)
        if options is None:
            return None
        found = [self._labelled(option) for option in options]
        if len(options) > 1:
            for option, types in zip(options, found, strict=True):
                if any(is_class_table_id(self.graph.nodes[t].table_id) for t in types):
                    raise GraphTableRefused(
                        f"the label {written(option.expressions)} is of an ontology Class, whose "
                        "rows other labels may hold too; a row is one node, so it is not read "
                        "beside another label: name it alone"
                    )
        return [self.kind(t) for t in dict.fromkeys(t for types in found for t in types)]

    def _labelled(self, label: exp.Expr) -> list[str]:
        """The node types one label names: a table's, a domain's or a Class's."""
        said = label.expressions
        domains = registered_spelling(said[0], self._sql.domains)
        if len(said) == 2 and domains is not None:
            held = {self._sql.nodes[t].table_label for t in self._sql.domains[domains]}
            table = registered_spelling(said[1], held)
            if table is not None:
                return self._resolved([domains, table])
        elif len(said) == 1:
            table = registered_spelling(said[0], self._sql.nodes_by_table)
            if table is not None and domains is not None:
                raise GraphTableRefused(
                    f"the label {written(said)} names a table and a domain; write the table as "
                    "domain.table"
                )
            if table is not None or domains is not None:
                return self._resolved([table or domains])  # type: ignore[list-item]
        raise NotInGraph(
            f"the label {written(said)} names no table, domain or ontology Class of this graph",
            label=said,
        )

    def _resolved(self, labels: list[str]) -> list[str]:
        held, node_type, domain = resolve_node_type(labels, self._sql)
        if node_type is not None:
            return [node_type]
        types = held.domains[domain or ""]
        if domain not in self._sql.domains:
            tables = ", ".join(sorted(self.label_of(t) for t in types))
            raise GraphTableRefused(
                f"the label {labels[0]} names several tables ({tables}); write its domain too"
            )
        # A table read by arguments has no rows of its own that a domain could find.
        return [t for t in types if held.end_reads(t)]

    @staticmethod
    def said(admitted: list[Kind], kind: Kind) -> Kind:
        """Of what a node's own labels admit, what they say of a node found to be ``kind``: its
        properties are those of the labels it is written with."""
        return next(
            k
            for k in admitted
            if k.table in (None, kind.table) and k.of_class in (None, kind.of_class)
        )

    def node_property(self, said: Kind, name: exp.Expr) -> Source | None:
        """The property the column ``name`` of a node with the labels of ``said`` is; None where
        neither its table nor its Class has one."""
        found = [
            Source(node_type, prop)
            for node_type in (said.table, said.of_class)
            if node_type is not None
            and (prop := self._property(self.graph.nodes[node_type], name)) is not None
        ]
        if len(found) == 2 and not self._one_column(said, *found):
            tables = " and ".join(self.label_of(s.node_type) for s in found)
            raise GraphTableRefused(
                f"{tables} each have a property {name.name}, of different columns; read it of a "
                "variable that names one of the two labels"
            )
        return found[0] if found else None

    def _one_column(self, said: Kind, of_table: Source, of_class: Source) -> bool:
        """Whether a table's property and its Class's are the one column."""
        value = self.value(said, of_class)
        return isinstance(value, exp.Column) and value.name == of_table.prop

    def value(self, kind: Kind, source: Source) -> exp.Expr:
        """What the property ``source`` is on a row of ``kind``, each column in it a property of
        the node type the row is read as (``kind.read``)."""
        if source.node_type == kind.read:
            return exp.column(source.prop, quoted=True)
        nm = self.graph.nodes[kind.read]
        props = {written: prop for prop, written in nm.properties.items()}
        read = member_value(
            self._classes[source.node_type],
            nm.table_id,
            self.graph.nodes[source.node_type].physical_properties[source.prop],
            lambda stored: nm.read_as(stored) in props,
        )
        for of in read.find_all(exp.Column):
            of.set("this", exp.to_identifier(props[nm.read_as(of.name)], quoted=True))
        return read

    def class_key(self, of_class: str) -> str:
        """The view the Class ``of_class`` is read as (``ontology_classes.class_view_key``)."""
        return class_view_key(self._classes[of_class])

    def _property(self, nm: NodeMapping, name: exp.Expr) -> str | None:
        """The property of ``nm`` the graph keeps the SQL column ``name`` as; None where it has
        none. A parameter of its table is one, by any name it is bound under (REQ-1986)."""
        columns = {column: prop for prop, column in nm.properties.items()}
        column = registered_spelling(name, columns)
        if column is not None:
            return columns[column]
        return name.name if nm.parameter_column(name.name) is not None else None

    def node_types(self, held: list[Source]) -> tuple[exp.DataType | None, list[str | None]]:
        """The one type the properties ``held`` have, None where they have none in common, and the
        type each is registered as."""
        common = [
            union_type(p, [s.node_type for s in held if s.prop == p], self.graph)
            for p in {s.prop for s in held}
        ]
        registered = [dict(self.graph.nodes[s.node_type].property_types).get(s.prop) for s in held]
        return _agreed(common), registered

    # ---- edges

    def same_relationships(
        self, first: list[RelationshipMapping], second: list[RelationshipMapping]
    ) -> list[RelationshipMapping]:
        """What an edge both ``first`` and ``second`` admit may be."""
        return [rm for rm in first if rm in second]

    def edge_value(self, rm: RelationshipMapping, prop: str, ends: tuple[str, str]) -> exp.Expr:
        """What the property ``prop`` of ``rm`` is, each column in it a property of the edge, or of
        the one of its ``ends`` (the nodes at its source and target) it is qualified by."""
        return exp.column(prop, quoted=True)

    def edge_types(
        self, held: list[tuple[RelationshipMapping, str]]
    ) -> tuple[exp.DataType | None, list[str | None]]:
        """:meth:`node_types` of the relationships' properties ``held``."""
        common = [attribute_type(p, [rm for rm, q in held if q == p]) for p in {q for _, q in held}]
        registered = [
            dict(rm.via.attribute_types).get(prop) for rm, prop in held if rm.via is not None
        ]
        return _agreed(common), registered

    def relationships(self, label: exp.Expr | None) -> list[RelationshipMapping] | None:
        """The registered relationships an edge pattern's label expression admits; None where it
        names none."""
        options = _any_of(label)
        if options is None:
            return None
        found: list[RelationshipMapping] = []
        for option in options:
            said = option.expressions
            name = registered_spelling(said[0], self.graph.aliases) if len(said) == 1 else None
            if name is None:
                raise NotInGraph(
                    f"the label {written(said)} names no registered relationship of this graph",
                    relationships=[folded_identifier(i) for i in said],
                )
            found += [rm for rm in self.graph.aliases[name] if rm not in found]
        return found

    def free_relationships(self, named: frozenset[str]) -> list[RelationshipMapping]:
        """The registered relationships an edge of no label may be, each end a table of ``named``
        or one a node of no label may be. One that ties every row of a table to one row of another
        is an edge only where it is named."""
        return [
            rm
            for rm in self.graph.relationships.values()
            if not rm.constant_source
            and self.graph.wildcard_rel(rm, named)
            and all(e in named or self.free_end(e) for e in (rm.source_label, rm.target_label))
        ]

    def edge_property(self, rm: RelationshipMapping, name: exp.Expr) -> str | None:
        """The property of ``rm`` the graph keeps its junction's SQL column ``name`` as; None where
        it has none, as a relationship along a key has not."""
        if rm.via is None:
            return None
        columns = {rm.via.read_as(column): prop for prop, column in rm.via.attributes.items()}
        column = registered_spelling(name, columns)
        return None if column is None else columns[column]


def _agreed(common: list[exp.DataType | None]) -> exp.DataType | None:
    return common[0] if all(kind == common[0] for kind in common) else None
