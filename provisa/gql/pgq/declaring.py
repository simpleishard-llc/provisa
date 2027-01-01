# Copyright (c) 2026 Kenneth Stott
# Canary: c96d2e07-5f1a-4b83-90de-7a41bb5e2515
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""``CREATE PROPERTY GRAPH`` held to its author's model and made whole (REQ-2515).

What the standard lets a declaration leave out is written in it, as the author reads it when it is
made: each table's domain, its key, the columns an edge joins on, its label, the columns ALL COLUMNS
are. So a column added to a table later is no property of a graph declared before, and one the author
is not served is none either. A name the author's model has not is refused, whether or not another
role has it.

What a graph reads as is one thing, so the standard's rules on labels are held here: a label of
several tables has one set of properties, a property two labels of a table share is one value, and a
property has one type in the whole graph."""

# Requirements: REQ-2515

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Any

import sqlglot
import sqlglot.expressions as exp
from sqlglot.errors import SqlglotError

from provisa.compiler.cte_utils import folded_identifier
from provisa.compiler.naming import domain_to_sql_name
from provisa.compiler.sql_types import key_list
from provisa.gql.label_map import NodeMapping
from provisa.gql.pgq.declared import Declared, element_name, own_end
from provisa.gql.pgq.names import MODEL_GRAPH, is_reserved, written
from provisa.gql.pgq.tables import ModelTables, column_of, stored, type_of
from provisa.gql.translator_union import _one_type  # pyright: ignore[reportPrivateUsage]
from provisa.transpiler.property_graph import PropertyGraphRefused
from provisa.transpiler.sqlglot_nodes import (
    CreatePropertyGraph,
    GraphEdgeEnd,
    GraphElementTable,
    GraphLabelClause,
    GraphName,
    GraphProperties,
)

#: A join, whichever end it is read from: each pair of columns it holds equal, a column as its table's
#: id and the name it is stored under.
Pairs = frozenset[frozenset[tuple[int, str]]]


def _refuse_value(said: exp.Expr, name: str) -> None:
    """Refuse the property ``said`` of the table ``name`` where it is more than an expression of one
    row."""
    for part, why in (
        (exp.Query, "a subquery"),
        (exp.Window, "a window function"),
        (exp.AggFunc, "an aggregate"),
        (exp.Star, "*"),
        (exp.Placeholder, "a parameter"),
        (exp.Parameter, "a parameter"),
        (exp.Anonymous, "a call of a function that is none of SQL's own"),
    ):
        if said.find(part) is not None:
            raise PropertyGraphRefused(f"{why} in a property of {name} is not served")


def declaration_problem(name: str, domain_id: str, definition: str) -> str | None:
    """Why ``definition`` is not what the graph ``name`` of a domain is kept as, None where it is: a declaration
    :func:`whole` made, which a model is built from as it stands. One a tree brings may be anything."""
    try:
        # REQ-913: admin-rule -- a declaration a tree brings is the model's, read before it is kept.
        tree = sqlglot.parse_one(definition, read="postgres")
        if isinstance(tree, CreatePropertyGraph):
            refuse_reserved(tree.this.this)
    except (SqlglotError, PropertyGraphRefused) as unread:
        return str(unread)
    if not isinstance(tree, CreatePropertyGraph):
        return "its definition is no CREATE PROPERTY GRAPH"
    said = [part for part in (tree.this.args.get("db"), tree.this.this) if part is not None]
    declared = Declared(domain_id, domain_to_sql_name(domain_id), tree.this.name, tree)
    if declared.called != name or [p.name for p in said] != [declared.schema, declared.name]:
        return f"its definition is of the graph {written(said)}"
    vertices = {element_name(v) for v in tree.args["vertices"]}
    edges = tree.args.get("edges") or []
    elements = [*tree.args["vertices"], *edges]
    if len({element_name(e) for e in elements}) != len(elements):
        return "two of its tables have one name"
    for element in elements:
        called = element_name(element)
        labels = element.args.get("labels") or []
        held = [clause.args.get("properties") for clause in labels]
        if not element.args.get("key") or not labels or None in held:
            return f"its table {called} is written in part: its key, labels and properties are kept"
        if any(clause.this is None for clause in labels) or any(
            p.args.get("columns") for p in held
        ):
            return f"a label of its table {called} is written in part"
        for prop in (value for properties in held for value in properties.expressions):
            if not isinstance(prop, exp.Alias):
                return f"a property of its table {called} is given no name"
            try:
                _refuse_value(prop.this, called)
            except PropertyGraphRefused as refused:
                return str(refused)
    for edge in edges:
        for side in ("source", "destination"):
            end = edge.args[side]
            if not end.args.get("key") or not end.args.get("references"):
                return f"the {side} of its table {element_name(edge)} is written in part"
            if folded_identifier(end.this) not in vertices:
                return f"the {side} of its table {element_name(edge)} is none of its vertex tables"
    return None


@dataclass(frozen=True)
class Join:
    """A join an edge of a graph makes: ``left``'s columns hold ``right``'s, by what each is stored
    under."""

    left: NodeMapping
    left_columns: tuple[str, ...]
    right: NodeMapping
    right_columns: tuple[str, ...]

    @property
    def pairs(self) -> Pairs:
        return _pairs(
            self.left.table_id, self.left_columns, self.right.table_id, self.right_columns
        )


def _pairs(
    left: int, left_columns: Iterable[str], right: int, right_columns: Iterable[str]
) -> Pairs:
    return frozenset(
        frozenset({(left, one), (right, other)})
        for one, other in zip(left_columns, right_columns, strict=True)
    )


def registered_joins(relationships: Iterable[Mapping[str, Any]]) -> set[Pairs]:
    """Each join the registered ``relationships`` make, from either end: one through a junction
    makes two."""
    found: set[Pairs] = set()
    for rel in relationships:
        source, target = rel["source_table_id"], rel["target_table_id"]
        if target is None or not rel["source_column"] or not rel["target_column"]:
            continue  # the target is a command's rows, or the source a constant
        keys = key_list(rel["source_column"]), key_list(rel["target_column"])
        via = rel.get("via_table_id")
        if via is None:
            ends = [(source, keys[0], target, keys[1])]
        else:
            ends = [
                (source, keys[0], via, key_list(rel["via_source_column"])),
                (target, keys[1], via, key_list(rel["via_target_column"])),
            ]
        found |= {_pairs(*end) for end in ends if len(end[1]) == len(end[3])}
    return found


@dataclass(frozen=True)
class Whole:
    """A declaration made whole: ``tree``, each table it reads, and each join its edges make."""

    tree: CreatePropertyGraph
    tables: tuple[NodeMapping, ...]
    joins: tuple[Join, ...]


def refuse_reserved(name: exp.Expr) -> None:
    if is_reserved(name):
        raise PropertyGraphRefused(
            f"the name {MODEL_GRAPH} is the registered model's own graph, and no other takes it"
        )


def _quoted(name: str) -> exp.Identifier:
    return exp.to_identifier(name, quoted=True)


class _Whole:
    def __init__(
        self,
        said: CreatePropertyGraph,
        tables: ModelTables,
        relationships: Iterable[Mapping[str, Any]],
    ) -> None:
        self._said = said
        self._tables = tables
        self._relationships = list(relationships)
        self._read: dict[str, NodeMapping] = {}

    def made(self, name: GraphName) -> Whole:
        vertices = [self._element(v) for v in self._said.args["vertices"]]
        self._vertices = {element_name(v): v for v in vertices}
        edges = [self._element(e) for e in self._said.args.get("edges") or ()]
        _hold_labels(vertices)
        _hold_labels(edges)
        _hold_types([*vertices, *edges], self._type)
        tree = CreatePropertyGraph(this=name, vertices=vertices, edges=edges or None)
        joins = [join for edge in edges for join in self._joins(edge)]
        tables = {nm.table_id: nm for nm in self._read.values()}
        return Whole(tree, tuple(tables.values()), tuple(joins))

    def _type(self, element: GraphElementTable, value: exp.Expr) -> str | None:
        return type_of(self._read[element_name(element)], value)

    def _element(self, said: GraphElementTable) -> GraphElementTable:
        nm, table = self._table(said.this)
        name = element_name(said)
        if name in self._read:
            raise PropertyGraphRefused(
                f"two of its tables are named {name}; name one of them with AS"
            )
        self._read[name] = nm
        ends = {}
        if said.args.get("source") is not None:
            for side in ("source", "destination"):
                ends[side] = self._end(said.args[side], name, nm, side)
        return GraphElementTable(
            this=table,
            alias=_quoted(name),
            key=self._key(said, name, nm),
            **ends,
            labels=self._labels(said, name, nm),
        )

    def _table(self, said: exp.Table) -> tuple[NodeMapping, exp.Table]:
        found = self._tables.address(said)
        named = written(said.parts)
        if not found:
            raise PropertyGraphRefused(f"{named} is no table this role reads rows of")
        if len(found) > 1:
            held = ", ".join(sorted(".".join(address) for address in found))
            raise PropertyGraphRefused(
                f"the name {named} is of several tables ({held}); write its domain too"
            )
        schema, table = found[0]
        return self._tables.at(found[0]), exp.Table(this=_quoted(table), db=_quoted(schema))

    @staticmethod
    def _column(nm: NodeMapping, of: str, name: exp.Expr) -> exp.Identifier:
        column = column_of(nm, name)
        if column is None:
            raise PropertyGraphRefused(f"{of} has no column {name.name}")
        return _quoted(column)

    def _key(self, said: GraphElementTable, name: str, nm: NodeMapping) -> list[exp.Identifier]:
        if said.args.get("key"):
            return [self._column(nm, name, k) for k in said.args["key"]]
        if not nm.pk_columns or not nm.key_readable:
            raise PropertyGraphRefused(
                f"{name} has no primary key this role reads; name what tells its rows apart with "
                "KEY (...)"
            )
        return [_quoted(nm.read_as(k)) for k in nm.pk_columns]

    def _end(self, said: GraphEdgeEnd, edge: str, nm: NodeMapping, side: str) -> GraphEdgeEnd:
        vertex = folded_identifier(said.this)
        if vertex not in self._vertices:
            raise PropertyGraphRefused(
                f"the {side} of {edge} is {said.this.name}, which is none of its vertex tables"
            )
        of = self._read[vertex]
        if said.args.get("key") is None:
            key, references = self._joined(edge, nm, vertex, of, side)
        else:
            key = [self._column(nm, edge, k) for k in said.args["key"]]
            references = [self._column(of, vertex, r) for r in said.args["references"]]
        return GraphEdgeEnd(this=_quoted(vertex), key=key, references=references)

    def _joined(
        self, edge: str, nm: NodeMapping, vertex: str, of: NodeMapping, side: str
    ) -> tuple[list[exp.Identifier], list[exp.Identifier]]:
        """The columns of ``nm`` and of ``of`` the one relationship between them joins."""
        served = {nm.table_id: set(nm.physical_properties.values())}
        served.setdefault(of.table_id, set()).update(of.physical_properties.values())
        found: set[tuple[tuple[str, str], ...]] = set()
        for pairs in registered_joins(self._relationships):
            ways = [
                tuple(sorted((one[1], other[1]) for one, other in way))
                for way in _ways(pairs, nm.table_id, of.table_id)
            ]
            found |= {
                way
                for way in ways
                if all(a in served[nm.table_id] and b in served[of.table_id] for a, b in way)
            }
        if len(found) != 1:
            many = "no relationship joins" if not found else "several relationships join"
            raise PropertyGraphRefused(
                f"{many} {edge} and its {side} {vertex}; write the columns, "
                f"{side.upper()} KEY (...) REFERENCES {vertex} (...)"
            )
        way = found.pop()
        return (
            [_quoted(nm.read_as(a)) for a, _ in way],
            [_quoted(of.read_as(b)) for _, b in way],
        )

    def _labels(self, said: GraphElementTable, name: str, nm: NodeMapping) -> list[exp.Expr]:
        clauses = said.args.get("labels") or [GraphLabelClause()]
        made: dict[str, exp.Expr] = {}
        for clause in clauses:
            label = name if clause.this is None else folded_identifier(clause.this)
            if label in made:
                raise PropertyGraphRefused(f"{name} has the label {label} twice")
            made[label] = GraphLabelClause(
                this=_quoted(label),
                properties=self._properties(clause.args.get("properties"), name, label, nm),
            )
        return list(made.values())

    def _properties(
        self, said: GraphProperties | None, name: str, label: str, nm: NodeMapping
    ) -> GraphProperties:
        if said is None or said.args.get("columns"):
            left_out = {
                self._column(nm, name, c).name
                for c in (said.args.get("exclude") or () if said is not None else ())
            }
            listed = [
                exp.Alias(this=exp.column(c, quoted=True), alias=_quoted(c))
                for c in nm.properties.values()
                if c not in left_out
            ]
            return GraphProperties(expressions=listed)
        made: dict[str, exp.Expr] = {}
        for prop in said.expressions:
            value = self._value(prop.this if isinstance(prop, exp.Alias) else prop, name, nm)
            called = folded_identifier(
                prop.args["alias"] if isinstance(prop, exp.Alias) else prop.this
            )
            if called in made:
                raise PropertyGraphRefused(f"the label {label} of {name} has {called} twice")
            made[called] = exp.Alias(this=value, alias=_quoted(called))
        return GraphProperties(expressions=list(made.values()))

    def _value(self, said: exp.Expr, name: str, nm: NodeMapping) -> exp.Expr:
        """A property's expression: of one row of its table, by its own columns alone."""
        _refuse_value(said, name)

        def read(node: exp.Expr) -> exp.Expr:
            if not isinstance(node, exp.Column):
                return node
            if node.args.get("table") is not None:
                raise PropertyGraphRefused(
                    f"{node.sql('postgres')}: a property of {name} names its own table's columns, "
                    "each alone"
                )
            return exp.Column(this=self._column(nm, name, node.this))

        value = said.transform(read)
        if not isinstance(value, exp.Column) and type_of(nm, value) is None:
            raise PropertyGraphRefused(
                f"the type of {said.sql('postgres')}, a property of {name}, is not told by its "
                "parts: write CAST(... AS type)"
            )
        return value

    def _joins(self, edge: GraphElementTable) -> list[Join]:
        """What an edge of ``edge`` joins: nothing of the end whose own row it is."""
        nm = self._read[element_name(edge)]
        own = own_end(edge, self._vertices, nm)
        joins = []
        for side in ("source", "destination"):
            if side == own:
                continue
            end = edge.args[side]
            of = self._read[folded_identifier(end.this)]
            joins.append(
                Join(
                    nm,
                    tuple(stored(nm, k.name) for k in end.args["key"]),
                    of,
                    tuple(stored(of, r.name) for r in end.args["references"]),
                )
            )
        return joins


def _ways(pairs: Pairs, left: int, right: int) -> list[list[Any]]:
    """The ways a join's ``pairs`` read from the table ``left`` to ``right``: two for a join of a
    table to itself."""
    ways: list[list[Any]] = [[]]
    for pair in pairs:
        columns = sorted(pair)
        ends = [columns[0], columns[-1]]
        turned = [e for e in (ends, ends[::-1]) if (e[0][0], e[1][0]) == (left, right)]
        ways = [[*way, end] for way in ways for end in turned]
    return ways


def _properties_of(clause: GraphLabelClause) -> dict[str, exp.Expr]:
    return {p.alias: p.this for p in clause.args["properties"].expressions}


_Type = Callable[[GraphElementTable, exp.Expr], "str | None"]


def _hold_labels(elements: list[GraphElementTable]) -> None:
    """A label has one set of properties, whichever table has it; and a property of several labels
    of one table is one value."""
    held: dict[str, tuple[str, set[str]]] = {}
    for element in elements:
        name = element_name(element)
        values: dict[str, exp.Expr] = {}
        for clause in element.args["labels"]:
            label, properties = clause.this.name, _properties_of(clause)
            other, listed = held.setdefault(label, (name, set(properties)))
            if listed != set(properties):
                differ = ", ".join(sorted(listed ^ set(properties)))
                raise PropertyGraphRefused(
                    f"the label {label} has not the same properties in {other} and {name} "
                    f"({differ}); list them with PROPERTIES (...)"
                )
            for prop, value in properties.items():
                if values.setdefault(prop, value) != value:
                    raise PropertyGraphRefused(
                        f"the property {prop} of {name} is two values under two of its labels"
                    )


def _hold_types(elements: list[GraphElementTable], type_: _Type) -> None:
    """A property has one type in a graph, or types of one kind (integers, numbers)."""
    held: dict[str, dict[str, str | None]] = {}
    for element in elements:
        for clause in element.args["labels"]:
            for prop, value in _properties_of(clause).items():
                held.setdefault(prop, {})[element_name(element)] = type_(element, value)
    for prop, types in held.items():
        if len(set(types.values())) > 1 and _one_type(list(types.values())) is None:
            said = ", ".join(f"{kind or 'no known type'} in {of}" for of, kind in types.items())
            raise PropertyGraphRefused(
                f"the property {prop} is of several types ({said}); give one of them another name "
                "or CAST it"
            )


def whole(
    said: CreatePropertyGraph,
    name: GraphName,
    tables: ModelTables,
    relationships: Iterable[Mapping[str, Any]],
) -> Whole:
    """The declaration ``said`` made whole over its author's ``tables``, under ``name``."""
    return _Whole(said, tables, relationships).made(name)
