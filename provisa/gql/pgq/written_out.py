# Copyright (c) 2026 Kenneth Stott
# Canary: 1578a07c-f655-45d9-aff5-418d1b2d62bf
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A ``GRAPH_TABLE`` replaced by the joins it stands for (REQ-2515).

Each way its pattern matches (``matching``) is a statement of the graph IR that returns the
properties read, lowered by the back end Cypher and SPARQL are lowered by (gql.translator): that
gives the tables, the conditions joining them and each property's column. The statement's own
conditions and columns are SQL and stay the nodes they were read as: each property in them becomes
its column. Every way is a SELECT, the ways a UNION ALL, and the whole a derived table standing where
the GRAPH_TABLE stood, before the statement is governed: it is governed, routed and run as the same
joins written by hand are, and no engine is sent a graph.
"""

# Requirements: REQ-2515

from __future__ import annotations

import copy
from collections.abc import Iterable, Mapping
from dataclasses import replace
from typing import TYPE_CHECKING, Any

import sqlglot
import sqlglot.expressions as exp

from provisa.compiler.cte_utils import folded_identifier
from provisa.compiler.names_table import context_names
from provisa.compiler.ontology_classes import IN_CLASS
from provisa.compiler.sql_rewrite import make_semantic_sql, physical_relations, tables_named
from provisa.compiler.sql_types import key_list
from provisa.compiler.sql_validator import built_as_read
from provisa.compiler.view_expand import BY_REGISTERED_NAME
from provisa.core import settings_registry
from provisa.gql.expr_ast import Literal, Property, Variable
from provisa.gql.ir import (
    CypherAST,
    MatchClause,
    MatchStep,
    NodePattern,
    PathPattern,
    RelPattern,
    ReturnClause,
    ReturnItem,
)
from provisa.gql.label_map import CypherLabelMap, NodeMapping, RelationshipMapping
from provisa.gql.pgq.matching import Edge, Match, Pattern, matches, read
from provisa.gql.pgq.names import Kind, Names, NotInGraph, Source, refuse_other_graph
from provisa.gql.translator import cypher_to_sql
from provisa.gql.translator_union import attribute_type, union_type
from provisa.transpiler.graph_table import GraphTableRefused, not_served
from provisa.transpiler.sqlglot_nodes import GraphTable

if TYPE_CHECKING:
    from provisa.compiler.sql_types import CompilationContext

#: The parts of an item of FROM a derived table holds as a table does.
_KEPT = ("alias", "joins", "laterals", "pivots", "sample")
#: A property of a pattern's element: (the element's name, the name the statement reads it by).
Read = tuple[str, str]


def mentions(text: str) -> bool:
    """Whether ``text`` may hold a GRAPH_TABLE."""
    return "graph_table" in text.lower()


def refuse_left(tree: exp.Expr) -> None:
    """Refuse ``tree`` where a GRAPH_TABLE is still in it: no engine is sent one."""
    if tree.find(GraphTable) is not None:
        raise GraphTableRefused("write it as an item of FROM: FROM GRAPH_TABLE (...) AS name")


def plain_definition(
    sql: str,
    graph: CypherLabelMap,
    ctx: CompilationContext,
    classes: Iterable[dict[str, Any]],
) -> str:
    """A view's definition with each GRAPH_TABLE in it as the joins it stands for over ``graph``, its
    author's, as :func:`rewrite` takes it. Who reads the view is governed on those joins, as on a
    view that has them written by hand.

    Refused where one reads a table's rows as an ontology Class's: the Class's own rules are each
    reader's, and the joins a definition is kept as name the table alone."""
    # REQ-913: admin-rule -- a view's definition is the administrator's, read once where it is saved.
    tree = sqlglot.parse_one(sql, read="postgres")
    if not rewrite(tree, graph, ctx, classes):
        return sql
    if any(IN_CLASS in table.meta for table in tree.find_all(exp.Table)):
        not_served(
            "an ontology Class at the end of an edge, or beside a table's label, in a view's "
            "definition"
        )
    _refuse_crossed_names(tree, ctx)
    return tree.sql(dialect="postgres")


def _refuse_crossed_names(tree: exp.Expr, ctx: CompilationContext) -> None:
    """Refuse joins, to be kept as text, that read a column by a name another column of its table is
    stored or registered under: a definition's names are read as either, so the text would not say
    which column the pattern named."""
    names = [*ctx.physical_to_sql.items(), *ctx.withheld_to_sql.items()]
    places = physical_relations(ctx)
    for table in tree.find_all(exp.Table):
        if not table.meta.get(BY_REGISTERED_NAME):
            continue
        named = set(tables_named(ctx, table))
        ids = {table_id for table_id, place in places.items() if place in named}
        held = [(stored.lower(), name.lower()) for (tid, stored), name in names if tid in ids]
        select = table.find_ancestor(exp.Select)
        assert select is not None  # an item of a pattern's own FROM
        for column in select.find_all(exp.Column):
            if column.table != table.alias:
                continue
            meant = {pair for pair in held if column.name.lower() in pair}
            if len({pair for pair in held if any(stored in pair for stored, _name in meant)}) > 1:
                not_served(
                    f"the column {column.name} of {table.name}, whose name another of its columns "
                    "is stored or registered under, in a view's definition"
                )


def rewrite(
    tree: exp.Expr,
    graph: CypherLabelMap,
    ctx: CompilationContext,
    classes: Iterable[dict[str, Any]],
) -> bool:
    """Replace each GRAPH_TABLE of ``tree`` by the derived table it stands for, in place; whether
    there was any. ``graph`` and ``ctx``: the label map and the model of whoever reads it;
    ``classes``: the model's Class tables. A table read for its rows in a Class says so
    (``ontology_classes.IN_CLASS``), for the Class's rules to be put on it with its own."""
    found = list(tree.find_all(GraphTable))
    if not found:
        return False
    table_names = context_names(ctx)
    names = Names(graph, _Addresses(table_names), classes)
    for table in found:
        item = table.parent
        if not isinstance(item, (exp.Table, exp.Lateral)) or item.this is not table:
            refuse_left(tree)
        assert item is not None
        other = [p for p, value in item.args.items() if value and p not in ("this", *_KEPT)]
        if other:
            not_served(f"{other[0].upper()} after it")
        derived = exp.Subquery(this=_query(table, names, ctx))
        for part in _KEPT:
            if item.args.get(part):
                derived.set(part, item.args[part])
        if derived.args.get("alias") is None:
            derived.set("alias", exp.TableAlias(this=_free_name(item)))
        item.replace(derived)
    refuse_left(tree)
    return True


class _Addresses(Mapping[int, tuple[str, str]]):
    """Each table's SQL schema and name, read from the names table as it is asked for."""

    def __init__(self, names: Any) -> None:
        self._names = names

    def __getitem__(self, table_id: int) -> tuple[str, str]:
        return self._names.sql_address(table_id)

    def __iter__(self) -> Any:
        raise NotImplementedError("a table's address is asked for by its id")

    def __len__(self) -> int:
        raise NotImplementedError("a table's address is asked for by its id")


def _free_name(item: exp.Expr) -> exp.Identifier:
    """A name for a GRAPH_TABLE given none, as PostgreSQL names a function's rows for the function,
    told apart from the other items of its FROM."""
    select = item.find_ancestor(exp.Select)
    taken = {t.alias_or_name for t in (select or item).find_all(exp.Table, exp.Subquery)}
    name, n = "graph_table", 0
    while name in taken:
        n += 1
        name = f"graph_table_{n}"
    return exp.to_identifier(name)


# ---- one GRAPH_TABLE ---------------------------------------------------------------------------


def _query(table: GraphTable, names: Names, ctx: CompilationContext) -> exp.Query:
    refuse_other_graph(table.this)
    pattern = read(table, names)
    columns = _columns(table)
    reads = _reads(pattern, columns)
    limit = settings_registry.value("graph.union_limit")
    ways = matches(pattern, names, limit)
    held = _Properties(pattern, names, ways, reads)
    selects = [_select(way, pattern, columns, held, names, ctx) for way in ways]
    if not selects:
        nothing = {of: held.null(of) for of in reads}
        return _projected(exp.select(), columns, [], nothing).where(exp.false())
    if len(selects) == 1:
        return selects[0]
    return exp.union(*selects, distinct=False, copy=False)


def _columns(table: GraphTable) -> list[exp.Alias]:
    """What COLUMNS answers, each named: by AS, or for a property written alone, by it."""
    columns: list[exp.Alias] = []
    for said in table.args["columns"]:
        if isinstance(said, exp.Alias):
            column = said
        elif isinstance(said, exp.Column) and isinstance(said.this, exp.Star):
            not_served("every property of an element (variable.*)")
        elif isinstance(said, exp.Column):
            column = exp.Alias(this=said.copy(), alias=said.this.copy())
        else:
            raise GraphTableRefused(
                f"the column {said.sql('postgres')} is no property written alone, so it has no "
                "name: give it one with AS"
            )
        columns.append(column)
    answered = [folded_identifier(c.args["alias"]) for c in columns]
    for name in answered:
        if answered.count(name) > 1:
            raise GraphTableRefused(f"two of its columns are named {name}; name one with AS")
    return columns


def _reads(pattern: Pattern, columns: list[exp.Alias]) -> dict[Read, exp.Expr]:
    """Each property the conditions and columns read, with the identifier it is written by."""
    reads: dict[Read, exp.Expr] = {}
    for said in [*pattern.conditions, *(c.this for c in columns)]:
        for part, why in (
            (exp.Query, "a subquery"),
            (exp.Window, "a window function"),
            (exp.AggFunc, "an aggregate, over a pattern of fixed length,"),
        ):
            if said.find(part) is not None:
                not_served(why)
        for column in said.find_all(exp.Column):
            of = column.args.get("table")
            element = None if of is None else folded_identifier(of)
            if column.args.get("db") is not None or of is None or element is None:
                name = folded_identifier(column.this)
                if element is None and (name in pattern.nodes or name in pattern.edges):
                    not_served(f"an element itself ({name}) as a value; read its properties, which")
                raise GraphTableRefused(
                    f"{column.sql('postgres')} is no property of its pattern: write variable.name"
                )
            if element not in pattern.nodes and element not in pattern.edges:
                raise GraphTableRefused(
                    f"{column.sql('postgres')} reads {of.name}, which is no variable of its "
                    "pattern; a column of the statement around it is not served here"
                )
            if isinstance(column.this, exp.Star):
                not_served("every property of an element (variable.*)")
            reads.setdefault(_read(column), column.this)
    return reads


def _read(column: exp.Column) -> Read:
    """The property ``column`` reads, by the names both it and its element are written by."""
    quoted = '"' if column.this.quoted else ""
    return folded_identifier(column.args["table"]), quoted + column.this.name


class _Properties:
    """The properties a GRAPH_TABLE reads, in every way its pattern matches: each has one type in
    them all, and is null where the element's table has none of its name."""

    def __init__(
        self, pattern: Pattern, names: Names, ways: list[Match], reads: Mapping[Read, exp.Expr]
    ) -> None:
        self._names = names
        self._labelled = pattern.nodes
        self._types: dict[Read, exp.DataType | None] = {}
        self._cast: set[Read] = set()
        self.reads = reads
        for of, identifier in reads.items():
            element = of[0]
            if element in pattern.nodes:
                matched = list(dict.fromkeys(self._said(element, way) for way in ways))
                labelled = pattern.nodes[element]
                # Two labels no row has both of admit none: its properties are then either's.
                admitted = (
                    (matched or names.free_kinds())
                    if labelled is None
                    else (labelled or pattern.labelled[element])
                )
                self._note_nodes(of, identifier, matched, admitted)
            else:
                found = [way.edges[element].relationship for way in ways]
                named = pattern.edges[element]
                every = list(names.graph.relationships.values())
                self._note_edges(
                    of, identifier, found, (found or every) if named is None else named
                )

    def _said(self, element: str, way: Match) -> Kind:
        """The node ``element`` of ``way`` by the labels it is written with."""
        kind, labelled = way.nodes[way.node(element)], self._labelled[element]
        return Kind(kind.table) if labelled is None else self._names.said(labelled, kind)

    def _note_nodes(
        self, of: Read, identifier: exp.Expr, matched: list[Kind], admitted: list[Kind]
    ) -> None:
        graph = self._names.graph

        def holding(kinds: list[Kind]) -> list[Source]:
            read = [self._names.node_property(kind, identifier) for kind in kinds]
            return list(dict.fromkeys(source for source in read if source is not None))

        self._refuse_none(
            of, identifier, holding(admitted), (graph.nodes[k.read].table_id for k in admitted)
        )
        held = holding(matched) or holding(admitted)
        self._note(
            of,
            [
                union_type(p, [s.node_type for s in held if s.prop == p], graph)
                for p in {s.prop for s in held}
            ],
            [dict(graph.nodes[s.node_type].property_types).get(s.prop) for s in held],
        )

    def _note_edges(
        self,
        of: Read,
        identifier: exp.Expr,
        matched: list[RelationshipMapping],
        admitted: list[RelationshipMapping],
    ) -> None:
        def holding(rels: list[RelationshipMapping]) -> list[tuple[RelationshipMapping, str]]:
            read = [(rm, self._names.edge_property(rm, identifier)) for rm in rels]
            return [(rm, prop) for rm, prop in read if prop is not None]

        self._refuse_none(of, identifier, holding(admitted), along=admitted)
        held = holding(matched) or holding(admitted)
        self._note(
            of,
            [attribute_type(p, [rm for rm, q in held if q == p]) for p in {q for _, q in held}],
            [dict(rm.via.attribute_types).get(prop) for rm, prop in held if rm.via is not None],
        )

    @staticmethod
    def _refuse_none(
        of: Read,
        identifier: exp.Expr,
        held: Any,
        tables: Iterable[int] = (),
        along: Iterable[RelationshipMapping] = (),
    ) -> None:
        if not held:
            raise NotInGraph(
                f"{of[0]} has no property {identifier.name}",
                tables=tables,
                relationships=(rm.rel_type for rm in along),
            )

    def _note(self, of: Read, common: list[exp.DataType | None], registered: list) -> None:
        """Hold the one type of ``of``, None where its tables have none in common, and whether a
        value is written in it: where they register it as more than one."""
        self._types[of] = common[0] if all(kind == common[0] for kind in common) else None
        if len(set(registered)) > 1:
            self._cast.add(of)

    def null(self, of: Read) -> exp.Expr:
        """What ``of`` is where the element has no such property."""
        return exp.Cast(this=exp.null(), to=self._type(of))

    def value(self, of: Read, column: exp.Expr) -> exp.Expr:
        return exp.Cast(this=column, to=self._type(of)) if of in self._cast else column

    def _type(self, of: Read) -> exp.DataType:
        # REQ-2135: tables that register it as types of no common one read it as text, as Cypher.
        held = self._types.get(of)
        return exp.DataType.build("TEXT") if held is None else held.copy()

    def read_in(self, of: Read, way: Match) -> exp.Expr | None:
        """What ``of`` reads where the pattern matches as ``way``, each column in it a property of
        the graph; None where the element has none of its name."""
        name = self.reads[of]
        if of[0] in way.edges:
            prop = self._names.edge_property(way.edges[of[0]].relationship, name)
            return None if prop is None else exp.column(prop, quoted=True)
        source = self._names.node_property(self._said(of[0], way), name)
        return None if source is None else self._names.value(way.nodes[way.node(of[0])], source)


# ---- one way it matches ------------------------------------------------------------------------


def _select(
    way: Match,
    pattern: Pattern,
    columns: list[exp.Alias],
    held: _Properties,
    names: Names,
    ctx: CompilationContext,
) -> exp.Select:
    reads = {of: held.read_in(of, way) for of in held.reads}
    #: Each property of the graph those are made of, by its element: the name it is answered under.
    props: dict[tuple[str, str], str] = {}
    for of, value in reads.items():
        for column in [] if value is None else value.find_all(exp.Column):
            props.setdefault((of[0], column.name), f"p{len(props)}")
    variables = {name: f"n{i}" for i, name in enumerate(way.nodes)}
    edges = {name: f"e{i}" for i, name in enumerate(way.edges)}

    def variable(element: str) -> Variable:
        return Variable(edges[element] if element in edges else variables[way.node(element)])

    items = [
        ReturnItem(Property(variable(element), prop), alias=alias)
        for (element, prop), alias in props.items()
    ]
    statement = CypherAST(
        pipeline=[MatchStep(_clauses(way, variables, edges))],
        return_clause=ReturnClause(items or [ReturnItem(Literal(1, "number"), alias="nothing")]),
        order_by=[],
        skip=None,
        limit=None,
    )
    lowered, parameters, _elements = cypher_to_sql(
        statement, _of_this_way(way, edges, names.graph), {}, answers=False
    )
    if (
        not isinstance(lowered, exp.Select)
        or parameters
        or any(lowered.args.get(part) for part in ("with_", "group", "distinct", "limit"))
    ):
        raise AssertionError(f"a fixed pattern lowered to {lowered.sql('postgres')}")
    made = {item.alias: item.this for item in lowered.expressions}
    # Held as a parse of its text would hold it, as the statement it goes into is.
    lowered = built_as_read(make_semantic_sql(lowered, ctx))
    values = {
        of: held.null(of)
        if value is None
        else held.value(
            of,
            value.transform(
                lambda node, element=of[0]: (
                    made[props[element, node.name]].copy() if isinstance(node, exp.Column) else node
                )
            ),
        )
        for of, value in reads.items()
    }
    tables = {table.alias: table for table in lowered.find_all(exp.Table)}
    for table in tables.values():
        table.meta[BY_REGISTERED_NAME] = True
    conditions = [_filled(c, values) for c in pattern.conditions]
    for name in way.no_loops:
        edge = way.edges[name]
        ends = variables[way.node(edge.source)], variables[way.node(edge.target)]
        node = names.graph.nodes[edge.relationship.source_label]
        one_row = _own_key(edge.relationship, ends, node) or _one_row(
            edge, f"{edges[name]}_loop", ends, tables[ends[0]], node
        )
        conditions.append(exp.not_(one_row))
    for name, kind in way.nodes.items():
        if kind.table is not None and kind.of_class is not None:
            tables[variables[name]].meta[IN_CLASS] = names.class_key(kind.of_class)
    return _projected(lowered, columns, conditions, values)


def _own_key(rm: RelationshipMapping, ends: tuple[str, str], node: NodeMapping) -> exp.Expr | None:
    """That ``rm``, a foreign key of a table to its own primary key, joins a row to itself: that the
    row's own two keys are the same, since the row joined is the one that has the key. None where
    neither side of ``rm`` is the primary key, so another row may hold the value too. ``ends``: the
    names the rows at its source and target are read under. No key of a row that is joined is
    null."""
    if rm.via is not None or rm.source_expr is not None or rm.target_expr is not None:
        return None
    source, target = key_list(rm.source_read), key_list(rm.target_read)
    registered = dict(node.property_types)
    types = {read: registered.get(prop) for prop, read in node.properties.items()}
    if not set(source + target) <= types.keys() or any(
        types[one] != types[other] for one, other in zip(source, target, strict=True)
    ):
        return None  # a key the role does not read, or two a join casts to compare
    key = {node.read_as(k) for k in node.pk_columns}
    if set(target) == key:
        held = ends[0]
    elif set(source) == key:
        held = ends[1]
    else:
        return None
    return exp.and_(
        *(
            exp.EQ(
                this=exp.column(one, table=held, quoted=True),
                expression=exp.column(other, table=held, quoted=True),
            )
            for one, other in zip(source, target, strict=True)
        )
    )


def _one_row(
    edge: Edge, name: str, ends: tuple[str, str], table: exp.Table, node: NodeMapping
) -> exp.Expr:
    """That ``edge``, between nodes of one table, joins a row to itself: that some row of ``table``,
    read under ``name``, has the primary key of both ``ends``, the names the rows at its source and
    target are read under.

    Told by the primary key and by no key the edge joins on: another row may hold the same value of
    one, and a row that is joined may hold none of the other. Told by a third read of the table, as
    a role writes it by hand: a filter of a table by its own rows needs no relationship, and a
    condition across the two ends does (REQ-603)."""
    if not (node.pk_columns and node.key_readable):
        raise GraphTableRefused(
            f"the edge {edge.relationship.rel_type} joins a table to itself, and this role reads no "
            "primary key of it to tell a row joined to itself, which read from either end would be "
            "counted twice: give it an arrow"
        )
    read = table.copy()
    read.set("alias", exp.TableAlias(this=exp.to_identifier(name, quoted=True)))
    read.set("joins", None)
    same = [
        exp.EQ(
            this=exp.column(node.read_as(key), table=name, quoted=True),
            expression=exp.column(node.read_as(key), table=end, quoted=True),
        )
        for end in ends
        for key in node.pk_columns
    ]
    return exp.Exists(this=exp.select(exp.Literal.number(1)).from_(read).where(*same))


def _projected(
    select: exp.Select,
    columns: list[exp.Alias],
    conditions: list[exp.Expr],
    values: Mapping[Read, exp.Expr],
) -> exp.Select:
    """``select`` answering ``columns`` of its rows that meet ``conditions``."""
    select.set(
        "expressions",
        [exp.Alias(this=_filled(c.this, values), alias=c.args["alias"].copy()) for c in columns],
    )
    return select.where(*conditions, copy=False) if conditions else select


def _filled(said: exp.Expr, values: Mapping[Read, exp.Expr]) -> exp.Expr:
    """A copy of the statement's own expression ``said`` with each property its value."""
    return said.transform(
        lambda node: values[_read(node)].copy() if isinstance(node, exp.Column) else node
    )


def _of_this_way(way: Match, edges: Mapping[str, str], graph: CypherLabelMap) -> CypherLabelMap:
    """``graph`` with each edge of ``way`` a relationship of a type of its own, so that a hop is the
    relationship it was told to be and no other between the same tables, matched along its
    direction. Which tables a reader may name is judged of the statement written out, as of any."""
    held = copy.copy(graph)
    held.nodes = {
        t: replace(nm, traversal_only=False) if nm.traversal_only else nm
        for t, nm in graph.nodes.items()
    }
    held.relationships = {
        edges[name]: replace(edge.relationship, rel_type=edges[name], directed=True)
        for name, edge in way.edges.items()
    }
    held.aliases = {rel_type: [rm] for rel_type, rm in held.relationships.items()}
    held.memo = {}
    return held


def _clauses(
    way: Match, variables: Mapping[str, str], edges: Mapping[str, str]
) -> list[MatchClause]:
    """A MATCH for each edge, so that one edge may be matched by two of them; each after the first
    starts from a node an earlier one matched, where one does."""

    def node(name: str) -> NodePattern:
        held = way.node(name)
        return NodePattern(variables[held], [way.nodes[held].read], {})

    clauses: list[MatchClause] = []
    matched: set[str] = set()
    left = list(way.edges)
    while left:
        ends = {e: (way.node(way.edges[e].source), way.node(way.edges[e].target)) for e in left}
        name = next((e for e in left if matched & set(ends[e])), left[0])
        left.remove(name)
        source, target = ends[name]
        backward = bool(matched) and source not in matched and target in matched
        first, second = (target, source) if backward else (source, target)
        hop = RelPattern(edges[name], [edges[name]], None, None, "left" if backward else "right")
        clauses.append(MatchClause(PathPattern([node(first), node(second)], [hop]), None))
        matched |= {source, target}
    for name in way.nodes:
        if name not in matched:
            clauses.append(MatchClause(PathPattern([node(name)], []), None))
    return clauses
