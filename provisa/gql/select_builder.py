# Copyright (c) 2026 Kenneth Stott
# Canary: 8f2c4a7e-1b5d-4e9a-3c6f-7d0b2e4a8f1c
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""SelectBuilderMixin — SELECT clause and path object construction.

Extracted from translator.py to stay under 1000 lines.
Mixed into _Translator; relies on _var_table, _graph_vars, _path_vars, and _parse_expr.
"""

from __future__ import annotations

from dataclasses import replace
from functools import partial
from typing import TYPE_CHECKING

import sqlglot.expressions as exp

from provisa.compiler.walk_checks import as_key
from provisa.gql import object_reads, spatial, temporal
from provisa.gql.expr_ast import (
    CypherExpr,
    FunctionCall,
    Literal,
    Property,
    Term,
    Variable,
)
from provisa.gql.label_map import (
    IDENTITY_COLUMN,
    LABELS_COLUMN,
    CypherLabelMap,
    JunctionMapping,
    NodeMapping,
    is_session_node,
    own_id_column,
)
from provisa.gql.ir import ReturnClause
from provisa.gql.translator_helpers import (  # REQ-1586, REQ-348
    EitherWay,
    RelEndpoints,
    junction_edge_fields,
    oriented_rel,
    via_column,
    where_matched,
)
from provisa.gql.translator_types import NODE_COLUMN

# Requirements: REQ-345, REQ-347, REQ-349, REQ-350, REQ-351

if TYPE_CHECKING:
    from provisa.gql.expr_context import TranslatorExprContext
    from provisa.gql.translator_types import GraphVarKind


def _variable_property(expr: CypherExpr) -> tuple[str, str] | None:
    """``(var, prop)`` when ``expr`` is a variable's property, ``var.prop``."""
    if isinstance(expr, Property) and isinstance(expr.obj, Variable):
        return expr.obj.name, expr.name
    return None


#: A graph function whose aliased value the assembler reads back as edges or nodes.
#: The graph kind of each item of a list of graph elements (translator._element_list_kind) whose
#: items the answer reads as nodes or relationships.
#: "element" is one of a path's nodes and relationships, which its JSON says (REQ-2168).
_ELEMENT_KINDS = {"node": "NODE", "rel": "EDGE", "element": "ELEMENT"}

_GRAPH_FUNCTIONS = {
    "relationship": "EDGE",
    "relationships": "EDGE",
    "nodes": "NODE",
    "startnode": "NODE",
    "endnode": "NODE",
    "properties": "PROPERTIES",
}


#: The built-in property every node has (REQ-2136): its key. The one name a label need not publish.
NODE_KEY_PROPERTY = "_id"


def _key_column(alias: str | None, column: str) -> exp.Column:
    return exp.Column(
        this=exp.Identifier(this=column, quoted=True),
        table=exp.Identifier(this=alias) if alias else None,
    )


def _escaped(value: exp.Expression) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    """``value`` as text in which a ``|`` separates, and so is never one of its own characters:
    a backslash and a ``|`` of the value each escaped by a backslash."""
    text = exp.Cast(this=value, to=exp.DataType.build("VARCHAR"))
    backslashes = _anon_fn("replace", text, exp.Literal.string("\\"), exp.Literal.string("\\\\"))
    return _anon_fn("replace", backslashes, exp.Literal.string("|"), exp.Literal.string("\\|"))


def _anon_fn(name: str, *args: exp.Expression) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    return exp.Anonymous(this=name, expressions=list(args))


def node_key_text(alias: str | None, nm: NodeMapping) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    """The node's key as text: its key column's value, or each column of a compound key in key
    order, escaped and separated by ``|`` -- two rows that share a column are two keys."""
    if len(nm.key_columns) <= 1:
        return exp.Cast(this=_key_column(alias, nm.id_column), to=exp.DataType.build("VARCHAR"))
    parts = [_escaped(_key_column(alias, c)) for c in nm.key_columns]
    text = parts[0]
    for part in parts[1:]:
        text = exp.DPipe(
            safe=True,
            this=exp.DPipe(safe=True, this=text, expression=exp.Literal.string("|")),
            expression=part,
        )
    return text


def node_identity(alias: str | None, nm: NodeMapping) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    """The node's identity in the graph: ``label|key`` (node_key_text). A graph session's node
    relation names it, the same under each of its labels (IDENTITY_COLUMN)."""
    if is_session_node(nm):
        return _key_column(alias, IDENTITY_COLUMN)
    return exp.DPipe(
        safe=True,
        this=exp.DPipe(
            safe=True, this=exp.Literal.string(nm.label), expression=exp.Literal.string("|")
        ),
        expression=node_key_text(alias, nm),
    )


def node_key(alias: str | None, nm: NodeMapping) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    """``alias``'s ``_id``: its key column, or for a compound key its identity."""
    if len(nm.key_columns) <= 1:
        return _key_column(alias, own_id_column(nm))
    return node_identity(alias, nm)


def node_labels(alias: str | None, nm: NodeMapping) -> exp.Expression | None:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    """The labels of ``alias``'s node, every one, where its relation names them: a graph
    session's node (LABELS_COLUMN, REQ-2176); None for a model node, whose label is its type's."""
    return _key_column(alias, LABELS_COLUMN) if is_session_node(nm) else None


def node_properties_json(alias: str, nm: NodeMapping) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    """The properties of the node ``alias`` reads, as a returned node carries them: each one the
    label publishes, and its ``_id``."""
    exprs: list[exp.Expression] = []  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    for prop_name, col_name in nm.properties.items():
        exprs.append(exp.Literal.string(prop_name))
        exprs.append(
            exp.Column(
                this=exp.Identifier(this=col_name, quoted=True), table=exp.Identifier(this=alias)
            )
        )
    exprs += [exp.Literal.string(NODE_KEY_PROPERTY), node_key(alias, nm)]
    return exp.Anonymous(this="JSON_OBJECT", expressions=exprs)


def node_json(alias: str, nm: NodeMapping) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    """The node ``alias`` reads, as RETURN n and an edge's startNode and endNode are: its
    identity (node_identity), labels (a graph session's node's every one, labels_pair) and
    properties."""
    from provisa.gql.translator_union import labels_pair

    return exp.Anonymous(
        this="JSON_OBJECT",
        expressions=[
            exp.Literal.string("id"),
            node_identity(alias, nm),
            exp.Literal.string("label"),
            exp.Literal.string(nm.label),
            exp.Literal.string("tableLabel"),
            exp.Literal.string(nm.table_label),
            exp.Literal.string("properties"),
            node_properties_json(alias, nm),
            *labels_pair(nm, alias),
        ],
    )


def _type_value(rel_type: "str | exp.Expression") -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    """An edge's type: its relationship's name, or for a single-hop alternation the type its row
    names (a CASE on the junction's type column)."""
    return rel_type.copy() if isinstance(rel_type, exp.Expression) else exp.Literal.string(rel_type)


def path_edge_json(
    rel_type: "str | exp.Expression",  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    src_alias: str,
    src_nm: "NodeMapping",
    tgt_alias: str,
    tgt_nm: "NodeMapping",
    is_reversed: bool = False,
    via: "tuple[str, JunctionMapping] | None" = None,
    with_id: bool = False,
    ends: "tuple[exp.Expression, exp.Expression] | None" = None,  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    """A path's relationship as its JSON object: the relationship as stored, from ``src_alias``'s
    node to ``tgt_alias``'s, or the other way round where the path traversed it against its stored
    direction (``is_reversed``). ``with_id``: beside the ``id`` a hop of no one type names it by
    (translator_union), which id(r) reads -- the one shape a distinct UNION's parts give it.
    ``ends``: the two nodes' objects, ``src_alias``'s first, where the statement holds them."""
    src_node, tgt_node = ends or (node_json(src_alias, src_nm), node_json(tgt_alias, tgt_nm))
    if is_reversed:
        # Traversed against its stored direction: the relationship as stored, its start
        # the node it leaves and its end the node it enters (Neo4j), and its identity
        # the same either way (as show-children names it).
        src_alias, src_nm, tgt_alias, tgt_nm = tgt_alias, tgt_nm, src_alias, src_nm
        src_node, tgt_node = tgt_node, src_node
    src_id_cast = node_key_text(src_alias, src_nm)
    tgt_id_cast = node_key_text(tgt_alias, tgt_nm)
    identity = exp.DPipe(
        safe=True,
        this=exp.DPipe(
            safe=True,
            this=exp.DPipe(
                safe=True,
                this=exp.DPipe(
                    safe=True,
                    this=_type_value(rel_type),
                    expression=exp.Literal.string(":"),
                ),
                expression=src_id_cast,
            ),
            expression=exp.Literal.string("-"),
        ),
        expression=tgt_id_cast,
    )
    # Its identity: two relationships of two types between the same rows are two (REQ-394).
    own_id: exp.Expression = identity.copy()  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    if via is not None and via[1].identity_column is not None:
        # REQ-2176: an edge of its own row is named by it, as a bare edge is.
        identity = via_column(via[0], via[1].identity_column)
        own_id = identity.copy()
        if with_id:
            # In name order, as an open hop and a walk read a session's relationship (path_walk).
            in_order = dict(sorted(via[1].attributes.items()))
            via = (via[0], replace(via[1], attributes=in_order))
    return exp.Anonymous(
        this="JSON_OBJECT",
        expressions=[
            *([exp.Literal.string("id"), own_id] if with_id else []),
            exp.Literal.string("identity"),
            identity,
            exp.Literal.string("type"),
            _type_value(rel_type),
            exp.Literal.string("start"),
            src_id_cast,
            exp.Literal.string("end"),
            tgt_id_cast,
            exp.Literal.string("startNode"),
            src_node,
            exp.Literal.string("endNode"),
            tgt_node,
            # REQ-1586: a path step over a junction carries the junction's columns as the
            # step edge's properties, the same as a single-hop edge does.
            *junction_edge_fields(via),
        ],
    )


#: meta key: the NodeMapping of the variable a ``table.*`` selects (graph_rewriter reads it)
NODE_OF_STAR = "provisa_node"
#: meta key: set on a ``table.*`` that selects a node of a union of labels' rows, whose node value
#: is the table's NODE_COLUMN (graph_rewriter reads it)
UNION_NODE_OF_STAR = "provisa_union_node"
#: Meta key on a node's star: whether its value names its every label (a graph session's node's), as
#: one of a union of labels does, which a distinct UNION's part compares it with.
LABELS_OF_STAR = "provisa_node_labels"
#: Meta key on a selected expression whose value is a session walk's nodes or relationships, each
#: its JSON object already (REQ-751): graph_rewriter passes it through as it is.
ELEMENTS_BUILT = "provisa_elements_built"
#: Meta key on a projection of a distinct UNION's part: what tells its value apart (value_identity),
#: "node", "edge" or "path", and whether it is a list of them.
TOLD_APART_AS = "provisa_told_apart_as"


def _member(value: exp.Expression, member: str) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    return _anon_fn("JSON_EXTRACT_SCALAR", value.copy(), exp.Literal.string(f"$.{member}"))


def _member_of_each(items: exp.Expression, member: str) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    """``member`` of each item of ``items`` (a list of JSON values), in order."""
    each = _member(exp.column("_item"), member)
    listed = exp.Cast(this=items.copy(), to=exp.DataType.build("JSON[]", dialect="postgres"))
    return exp.Transform(
        this=listed, expression=exp.Lambda(this=each, expressions=[exp.to_identifier("_item")])
    )


#: What an edge is told apart by: a session's by its own id; a model's by its type and ends, and its
#: properties, which two between one pair differ in.
_EDGE_TOLD_BY = ("identity", "startNode.id", "endNode.id", "properties")


def value_identity(value: exp.Expression, kind: str, listed: bool) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    """What tells the node, edge or path ``value`` (its JSON object; ``listed``: a list of them)
    apart, as a list of text: the same whichever of a graph session's labels, or none, it was read
    by. Null for null, and for a path that names no nodes."""
    named = exp.Literal.string(f"{kind}s" if listed else kind)
    head = exp.Array(value_constructor=False, expressions=[named])
    known: exp.Expression = value  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    if kind == "path":
        known = _anon_fn("JSON_EXTRACT", value.copy(), exp.Literal.string("$.nodes"))
        edges = _anon_fn("JSON_EXTRACT", value.copy(), exp.Literal.string("$.edges"))
        lists = [_member_of_each(known, "id")]
        lists += [_member_of_each(edges, member) for member in ("identity", "properties")]
    elif listed:
        members = ("id",) if kind == "node" else _EDGE_TOLD_BY
        items = _anon_fn("JSON_EXTRACT", value.copy(), exp.Literal.string("$"))
        lists = [_member_of_each(items, member) for member in members]
    else:
        members = ("id",) if kind == "node" else _EDGE_TOLD_BY
        for member in members:
            head.append("expressions", _member(value, member))
        lists = []
    told = exp.ArrayConcat(null_propagation=False, this=head, expressions=lists) if lists else head
    return exp.Case(
        ifs=[exp.If(this=exp.Is(this=known.copy(), expression=exp.null()), true=exp.null())],
        default=told,
    )


class SelectBuilderMixin:  # REQ-345, REQ-349, REQ-350, REQ-351
    """Mixin for _Translator: builds SELECT expressions and path objects."""

    _var_table: dict
    _graph_vars: dict
    _path_vars: dict
    _path_steps: dict[str, tuple[list, list]]
    _optional_paths: dict[str, list[exp.Expression]]  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    _carried_paths: set[str]
    _split_carried: dict[str, tuple[str, list[str]]]
    _lm: CypherLabelMap
    _rel_var_types: dict
    _rel_var_type_exprs: dict
    _rel_var_endpoints: dict
    _rel_var_via: dict  # REQ-1586: rel variable → (junction alias, JunctionMapping)
    _domain_nodes: dict[str, str]
    _union_columns: dict[str, list[str]]
    _all_rels_rel_vars: set[str]
    _varlen_rel_vars: dict  # varlen rel variable → outer path variable
    _one_shape: bool
    _walk_trails: dict  # session walk's path or rel variable → (its nodes, its relationships)

    def _parse_expr(self, expr: CypherExpr) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        raise NotImplementedError(expr)

    def _zero_hop_paths(self) -> dict[str, str]:
        raise NotImplementedError

    def _temporal_context(self) -> "TranslatorExprContext":  # REQ-2173
        raise NotImplementedError

    def _build_edge_object(
        self,
        rel_type: "str | exp.Expression",  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        src_alias: str,
        src_nm: NodeMapping,
        tgt_alias: str,
        tgt_nm: NodeMapping,
        is_reversed: bool = False,
        via: "tuple[str, JunctionMapping] | None" = None,
    ) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        """Emit a JSON edge object for RETURN r.

        REQ-1586: ``via`` is the (junction alias, JunctionMapping) of a junction-backed edge; its
        columns become the edge's properties. An FK/PK edge has no junction and no properties.

        Neo4j-compatible format:
        JSON_OBJECT(
            'identity', CAST(src.id AS VARCHAR) || '-' || CAST(tgt.id AS VARCHAR),
            'start', src.id,
            'end', tgt.id,
            'type', 'REL_TYPE',
            'properties', JSON_OBJECT(),
            'startNode', JSON_OBJECT('id', src.id, 'label', 'SrcLabel', 'properties', JSON_OBJECT()),
            'endNode', JSON_OBJECT('id', tgt.id, 'label', 'TgtLabel', 'properties', JSON_OBJECT()))
        startNode/endNode are Provisa extensions for graph visualization.
        When is_reversed=True the pattern traverses the canonical edge backward; identity, start,
        end, startNode and endNode all use canonical (src→tgt) order, matching imputed-edge
        identities and Neo4j semantics (a relationship's direction is intrinsic, not dependent on
        which end the query pattern named first).
        """
        if self._one_shape:
            return path_edge_json(
                rel_type, src_alias, src_nm, tgt_alias, tgt_nm, is_reversed, via, with_id=True
            )
        src_id_col = exp.Column(
            this=exp.Identifier(this=src_nm.id_column, quoted=True),
            table=exp.Identifier(this=src_alias),
        )
        tgt_id_col = exp.Column(
            this=exp.Identifier(this=tgt_nm.id_column, quoted=True),
            table=exp.Identifier(this=tgt_alias),
        )
        # identity: rel_type || ':' || CAST(canonical_src.id AS VARCHAR) || '-' || CAST(canonical_tgt.id AS VARCHAR)
        # When traversed backward, swap src/tgt so identity matches canonical (imputed) direction.
        # Include rel_type so edges of different types between same node pair get distinct identities.
        # Each end's key text holds every column of a compound key (node_key_text).
        src_key, tgt_key = node_key_text(src_alias, src_nm), node_key_text(tgt_alias, tgt_nm)
        identity_first = tgt_key if is_reversed else src_key
        identity_second = src_key if is_reversed else tgt_key
        identity = exp.DPipe(
            safe=True,
            this=exp.DPipe(
                safe=True,
                this=exp.DPipe(
                    safe=True,
                    this=exp.DPipe(
                        safe=True,
                        this=_type_value(rel_type),
                        expression=exp.Literal.string(":"),
                    ),
                    expression=identity_first,
                ),
                expression=exp.Literal.string("-"),
            ),
            expression=identity_second,
        )
        if via is not None and via[1].identity_column is not None:
            # REQ-2176: an edge of its own row is named by it, two between one pair apart.
            identity = via_column(via[0], via[1].identity_column)
        # REQ-1586: a junction-backed edge's properties are its junction's columns, and the edge
        # names the table they were read from.
        edge_fields = junction_edge_fields(via)

        # Canonical (src->tgt) display order: when is_reversed, the pattern's src/tgt aliases
        # are swapped relative to the canonical relationship, so start/end/startNode/endNode
        # must swap too (mirroring identity_first/identity_second above).
        disp_src_alias, disp_src_nm = (tgt_alias, tgt_nm) if is_reversed else (src_alias, src_nm)
        disp_tgt_alias, disp_tgt_nm = (src_alias, src_nm) if is_reversed else (tgt_alias, tgt_nm)
        disp_src_id_col = tgt_id_col if is_reversed else src_id_col
        disp_tgt_id_col = src_id_col if is_reversed else tgt_id_col
        start_node = node_json(disp_src_alias, disp_src_nm)
        end_node = node_json(disp_tgt_alias, disp_tgt_nm)
        return exp.Anonymous(
            this="JSON_OBJECT",
            expressions=[
                exp.Literal.string("identity"),
                identity,
                exp.Literal.string("start"),
                disp_src_id_col,
                exp.Literal.string("end"),
                disp_tgt_id_col,
                exp.Literal.string("type"),
                _type_value(rel_type),
                *edge_fields,
                exp.Literal.string("startNode"),
                start_node,
                exp.Literal.string("endNode"),
                end_node,
            ],
        )

    def _build_path_object(self, path_var: str) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        """Emit a JSON path object for RETURN p.

        Flat-JOIN paths: full {nodes:[...], edges:[...]} JSON via _build_path_json.
        Recursive CTE paths: JSON_OBJECT('start', src.id, 'end', tgt.id, 'length', hops)
        """
        src_var, tgt_var, is_recursive = self._path_vars[path_var]
        every_rel_hops = getattr(self, "_every_rel_paths", {}).get(path_var)
        if every_rel_hops:
            return self._every_rel_path_json(every_rel_hops)
        trail = self._walk_trails.get(path_var)
        if trail is not None:
            # REQ-751: a session walk's path, every node and relationship of its trail.
            nodes, rels = trail
            # As JSON: a list is no value Trino's JSON_OBJECT takes (to_json is CAST AS JSON there).
            path = exp.Anonymous(
                this="JSON_OBJECT",
                expressions=[
                    exp.Literal.string("nodes"),
                    exp.Anonymous(this="to_json", expressions=[nodes.copy()]),
                    exp.Literal.string("edges"),
                    exp.Anonymous(this="to_json", expressions=[rels.copy()]),
                ],
            )
            # An OPTIONAL MATCH's walk that found nothing is no row of it (its LEFT JOIN's
            # nulls): the path is null, never a path of null nodes.
            from provisa.gql.written_walk import WALKED_NODES

            walked = [c for c in nodes.find_all(exp.Column) if c.name.rstrip("_") in WALKED_NODES]
            if not walked:
                return path
            absent = exp.or_(*(exp.Is(this=c.copy(), expression=exp.Null()) for c in walked))
            return exp.Case(ifs=[exp.If(this=absent, true=exp.Null())], default=path)
        walk_ends = getattr(self, "_walk_paths", {}).get(path_var)
        if walk_ends is not None:
            # REQ-348: a session walk's path, from its start to its end, of its hops.
            start, end = walk_ends
            return exp.Anonymous(
                this="JSON_OBJECT",
                expressions=[
                    exp.Literal.string("start"),
                    start.copy(),
                    exp.Literal.string("end"),
                    end.copy(),
                    exp.Literal.string("length"),
                    exp.Column(this=exp.Identifier(this="hops"), table=exp.Identifier(this="_t")),
                ],
            )
        path_step_info = getattr(self, "_path_steps", {}).get(path_var)
        if path_step_info is not None:
            step_nodes, step_edges = path_step_info
            path = self._build_path_json(
                step_nodes, step_edges, getattr(self, "_path_step_either_way", {}).get(path_var)
            )
            return self._where_path_matched(path_var, path)
        one_node = self._zero_hop_paths().get(path_var)
        if one_node is not None:
            return self._one_node_path(one_node)
        # All-rels union path (anonymous or unlabeled-rel): build from _all_rels subquery columns.
        all_rels_alias = getattr(self, "_all_rels_alias", None)
        all_rels_src_col = getattr(self, "_all_rels_src_col", None)
        all_rels_rel_col = getattr(self, "_all_rels_rel_col", None)
        all_rels_tgt_col = getattr(self, "_all_rels_tgt_col", None)
        if (
            (not src_var or not tgt_var)
            and all_rels_alias
            and all_rels_src_col
            and all_rels_tgt_col
            and all_rels_rel_col
        ):
            n_expr = exp.Column(
                this=exp.Identifier(this=all_rels_src_col),
                table=exp.Identifier(this=all_rels_alias),
            )
            m_expr = exp.Column(
                this=exp.Identifier(this=all_rels_tgt_col),
                table=exp.Identifier(this=all_rels_alias),
            )
            r_expr = exp.Column(
                this=exp.Identifier(this=all_rels_rel_col),
                table=exp.Identifier(this=all_rels_alias),
            )
            return exp.Anonymous(
                this="JSON_OBJECT",
                expressions=[
                    exp.Literal.string("nodes"),
                    exp.Anonymous(this="JSON_ARRAY", expressions=[n_expr, m_expr]),
                    exp.Literal.string("edges"),
                    exp.Anonymous(this="JSON_ARRAY", expressions=[r_expr]),
                ],
            )
        # Recursive CTE or fallback
        src_nm: NodeMapping | None = self._var_table.get(src_var, (src_var, None))[1]
        tgt_nm: NodeMapping | None = self._var_table.get(tgt_var, (tgt_var, None))[1]
        src_id_col_name = src_nm.id_column if src_nm else "id"
        tgt_id_col_name = tgt_nm.id_column if tgt_nm else "id"
        src_id: exp.Expression = (
            exp.Column(
                this=exp.Identifier(this=src_id_col_name, quoted=True),
                table=exp.Identifier(this=src_var),
            )
            if src_var
            else exp.Identifier(this=src_id_col_name, quoted=True)
        )
        if is_recursive:
            tgt_id: exp.Expression = exp.Column(
                this=exp.Identifier(this="cur_id"),
                table=exp.Identifier(this="_t"),
            )
            length_val: exp.Expression = exp.Column(
                this=exp.Identifier(this="hops"),
                table=exp.Identifier(this="_t"),
            )
        else:
            tgt_id = (
                exp.Column(
                    this=exp.Identifier(this=tgt_id_col_name, quoted=True),
                    table=exp.Identifier(this=tgt_var),
                )
                if tgt_var
                else exp.Identifier(this=tgt_id_col_name, quoted=True)
            )
            length_val = exp.Literal.number(1)
        return exp.Anonymous(
            this="JSON_OBJECT",
            expressions=[
                exp.Literal.string("start"),
                src_id,
                exp.Literal.string("end"),
                tgt_id,
                exp.Literal.string("length"),
                length_val,
            ],
        )

    def _where_path_matched(self, path_var: str, value: exp.Expression) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        """``value``, read of the fixed path ``path_var``: null where its OPTIONAL MATCH matched
        nothing, never one of a path of null nodes. A node is told by its key's real value: one the
        role reads masked may be null of every node (walk_checks.as_key)."""
        matched = self._optional_paths.get(path_var)
        if matched is None or path_var not in self._path_steps:
            return value
        # A hop between two nodes the statement holds (#303) leaves both where it matched none.
        for where in matched:
            value = where_matched(where, value)
        if isinstance(value, exp.Null):
            return value
        absent = exp.or_(
            *(
                exp.Is(
                    this=as_key(
                        exp.Column(
                            this=exp.Identifier(this=nm.id_column, quoted=True),
                            table=exp.Identifier(this=alias),
                        )
                    ),
                    expression=exp.Null(),
                )
                for alias, nm in self._path_steps[path_var][0]
            )
        )
        return exp.Case(ifs=[exp.If(this=absent, true=exp.Null())], default=value)

    def _one_node_path(self, var: str) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        """A path of no hops (MATCH p = (a)): its one node, as RETURN a answers it, and no edge."""
        alias, nm = self._var_table[var]
        node = (
            node_json(alias, nm)
            if nm is not None
            # A node of a union of labels: the value its union's row carries (translator_union).
            else exp.Column(
                this=exp.Identifier(this=NODE_COLUMN, quoted=True),
                table=exp.Identifier(this=alias),
            )
        )
        return exp.Anonymous(
            this="JSON_OBJECT",
            expressions=[
                exp.Literal.string("nodes"),
                exp.Anonymous(this="JSON_ARRAY", expressions=[node]),
                exp.Literal.string("edges"),
                exp.Anonymous(this="JSON_ARRAY", expressions=[]),
                *self._path_length(0),
            ],
        )

    def _path_length(self, hops: int) -> list[exp.Expression]:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        """The key and value of a path's length; none in the one shape a distinct UNION's parts
        give a path, which a path of hops of no one type has no length in."""
        if self._one_shape:
            return []
        return [exp.Literal.string("length"), exp.Literal.number(hops)]

    def _build_path_json(
        self,
        step_nodes: list,
        step_edges: list,
        step_ways: "list[EitherWay | None] | None" = None,
    ) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        """Build JSON_OBJECT('nodes', JSON_ARRAY(...), 'edges', JSON_ARRAY(...)) for a flat-JOIN path.

        ``step_ways`` (REQ-348): for each step edge one outer join matched either way, where it
        matched forward and backward (either_way_joins). Its edge is oriented as each row matched
        it, and the path is null where such a step matched neither way.
        """

        _node_obj = node_json
        _edge_obj = partial(path_edge_json, with_id=self._one_shape)

        if not step_nodes and step_edges:
            seen: set[str] = set()
            step_nodes = []
            for rt, sa, snm, ta, tnm, rev, _via in step_edges:
                if sa not in seen:
                    step_nodes.append((sa, snm))
                    seen.add(sa)
                if ta not in seen:
                    step_nodes.append((ta, tnm))
                    seen.add(ta)
        nodes_array = exp.Anonymous(
            this="JSON_ARRAY",
            expressions=[_node_obj(alias, nm) for alias, nm in step_nodes],
        )
        ways = step_ways or [None] * len(step_edges)

        def _step_edge(edge: tuple, way: "EitherWay | None") -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
            rt, sa, snm, ta, tnm, rev, via = edge
            if way is None:
                return _edge_obj(rt, sa, snm, ta, tnm, rev, via)

            def as_stored(ends: "RelEndpoints") -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
                # The relationship as stored, whichever end the pattern named first: its start
                # the end it leaves.
                s_alias, s_nm, t_alias, t_nm, reversed_ = ends
                if reversed_:
                    s_alias, s_nm, t_alias, t_nm = t_alias, t_nm, s_alias, s_nm
                return _edge_obj(rt, s_alias, s_nm, t_alias, t_nm, False, via)

            return oriented_rel((sa, snm, ta, tnm, rev), way, as_stored)

        edges_array = exp.Anonymous(
            this="JSON_ARRAY",
            expressions=[_step_edge(edge, way) for edge, way in zip(step_edges, ways, strict=True)],
        )
        path = exp.Anonymous(
            this="JSON_OBJECT",
            expressions=[
                exp.Literal.string("nodes"),
                nodes_array,
                exp.Literal.string("edges"),
                edges_array,
                *self._path_length(len(step_edges)),
            ],
        )
        matched = [exp.or_(fwd.copy(), bwd.copy()) for fwd, bwd in (w for w in ways if w)]
        if not matched:
            return path
        return exp.Case(ifs=[exp.If(this=exp.and_(*matched), true=path)], default=exp.Null())

    def _every_rel_path_json(self, hops: "list[tuple[str, str, str]]") -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        """A path of hops each read from its own union (translator_every_rel): its nodes in the
        pattern's order and its edges, each the value its union's column carries; null where an
        OPTIONAL MATCH matched none of it."""
        aliases = getattr(self, "_all_rels_var_alias", {})

        def col(name: str) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
            return exp.Column(
                this=exp.Identifier(this=name), table=exp.Identifier(this=aliases[name])
            )

        nodes = [col(hops[0][0])] + [col(last) for _, _, last in hops]
        edges = [col(edge) for _, edge, _ in hops]
        path = exp.Anonymous(
            this="JSON_OBJECT",
            expressions=[
                exp.Literal.string("nodes"),
                exp.Anonymous(this="JSON_ARRAY", expressions=nodes),
                exp.Literal.string("edges"),
                exp.Anonymous(this="JSON_ARRAY", expressions=edges),
            ],
        )
        return exp.Case(
            ifs=[exp.If(this=exp.Is(this=edges[0].copy(), expression=exp.Null()), true=exp.Null())],
            default=path,
        )

    def _select_passthrough_var(
        self,
        expr_text: str,
        alias: str | None,
        graph_var_kind_edge: GraphVarKind,
        graph_var_kind_passthrough: GraphVarKind,
    ) -> exp.Expr:
        """Emit SELECT expression for a passthrough variable from _all_rels subquery."""
        # The union that gives the variable: a statement may read several (translator_every_rel).
        all_rels_alias = getattr(self, "_all_rels_var_alias", {}).get(
            expr_text, getattr(self, "_all_rels_alias", "_all_rels")
        )
        rel_var_types = getattr(self, "_rel_var_types", {})
        if expr_text in rel_var_types:
            self._graph_vars[alias or expr_text] = graph_var_kind_edge
        else:
            self._graph_vars[alias or expr_text] = graph_var_kind_passthrough
        col = exp.Column(
            this=exp.Identifier(this=expr_text, quoted=True),
            table=exp.Identifier(this=all_rels_alias),
        )
        return exp.alias_(col, alias or expr_text)

    def _select_path_var(
        self,
        expr_text: str,
        alias: str | None,
        graph_var_kind_path: GraphVarKind,
    ) -> exp.Expr:
        """Emit SELECT expression for a path variable."""
        self._graph_vars[alias or expr_text] = graph_var_kind_path
        path_expr = self._build_path_object(expr_text)
        return exp.alias_(path_expr, alias or expr_text)

    def _select_rel_var(
        self,
        expr_text: str,
        alias: str | None,
        graph_var_kind_edge: GraphVarKind,
    ) -> exp.Expr:
        """Emit SELECT expression for a bare relationship variable."""
        self._graph_vars[alias or expr_text] = graph_var_kind_edge
        return exp.alias_(self._rel_value(expr_text), alias or expr_text)

    def _rel_value(self, expr_text: str) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        """The relationship ``expr_text`` between labelled nodes, as RETURN answers it."""
        endpoints = getattr(self, "_rel_var_endpoints", {}).get(expr_text)
        if endpoints:
            _, _, tgt_alias, tgt_nm, _ = endpoints
            edge_expr: exp.Expression = self._temporal_context().resolve_graph_element(expr_text)  # pyright: ignore[reportPrivateImportUsage, reportAssignmentType]  # lib omits __all__; a typed relationship always resolves
            matched = getattr(self, "_rel_var_matched", {}).get(expr_text)
            if matched is not None:
                # Between two nodes the statement holds (#303): an edge where its condition holds.
                edge_expr = where_matched(matched, edge_expr)
            elif expr_text in getattr(self, "_optional_rel_vars", set()):
                # An OPTIONAL MATCH that matched no relationship binds none: null, not an edge
                # of null ends.
                far = exp.Column(
                    this=exp.Identifier(this=tgt_nm.id_column, quoted=True),
                    table=exp.Identifier(this=tgt_alias),
                )
                edge_expr = exp.Case(
                    ifs=[exp.If(this=exp.Is(this=far, expression=exp.null()), true=exp.null())],
                    default=edge_expr,
                )
        else:
            edge_expr = exp.Null()
        return edge_expr

    def _select_node_var(
        self,
        expr_text: str,
        alias: str | None,
        graph_var_kind_node: GraphVarKind,
    ) -> exp.Expr | None:
        """Emit SELECT expression for a bare node variable. Returns None if not handled."""
        var_info = self._var_table[expr_text]
        if var_info[1] is not None:
            self._graph_vars[alias or expr_text] = graph_var_kind_node
            table_alias = var_info[0]
            tbl_col = exp.Column(
                this=exp.Star(),
                table=exp.Identifier(this=table_alias),
            )
            tbl_col.meta[LABELS_OF_STAR] = self._one_shape
            # The node's mapping, whatever name the statement gives it.
            tbl_col.meta[NODE_OF_STAR] = var_info[1]
            if alias or table_alias != expr_text or expr_text in self._split_carried:
                # A node a WITH carries is a row of that WITH, beside what else it carries: named
                # by its variable, it is the node (graph_rewriter) and not every column carried.
                return exp.alias_(tbl_col, alias or expr_text)
            return tbl_col
        if expr_text in getattr(self, "_union_columns", {}):
            self._graph_vars[alias or expr_text] = graph_var_kind_node
            table_alias = var_info[0]
            tbl_col = exp.Column(
                this=exp.Star(),
                table=exp.Identifier(this=table_alias),
            )
            # Its union's columns are a row of its own alias, or of the WITH's CTE carrying them;
            # its value is the NODE_COLUMN there (graph_rewriter).
            tbl_col.meta[UNION_NODE_OF_STAR] = True
            if alias or table_alias != expr_text:
                return exp.alias_(tbl_col, alias or expr_text)
            return tbl_col
        return None

    def _select_prop_expr(
        self,
        expr: CypherExpr,
        alias: str | None,
        written: str = "",
    ) -> exp.Expr:
        """Emit SELECT expression for a property access or arbitrary expression. Unaliased, it is
        named as the statement writes it, as openCypher names a column: ``a.name``, ``min(x)``."""
        from provisa.gql.translator_types import GraphVarKind

        name = alias or (written if written and not isinstance(expr, Variable) else None)
        if name:
            fields = object_reads.selected_fields(expr, self._temporal_context().served_object)
            if fields is not None:  # REQ-1929: decoded as the column itself is, below
                expr = fields
                self._graph_vars[name.lower()] = GraphVarKind.MAP
        parsed = self._parse_expr(expr)
        if name is None and isinstance(expr, Variable):
            name = expr.name if self._temporal_context().temporal_kind(expr) else None
        held = self._temporal_context().temporal_kind(expr) if name else None
        if name and held == spatial.POINT:
            self._graph_vars[name.lower()] = GraphVarKind.POINT
        elif name and held == temporal.DURATION:
            # REQ-2173: a duration leaves the engine as its parts, written as ISO-8601 in the answer.
            parsed = temporal.returned(parsed)
            self._graph_vars[name.lower()] = GraphVarKind.DURATION
        elif name and self._temporal_context().temporal_list_kind(expr) == temporal.DURATION:
            # REQ-2173: a list of durations leaves the engine as each item's parts.
            parsed = temporal.returned_list(parsed)
            self._graph_vars[name.lower()] = GraphVarKind.DURATION_LIST
        elif name and held == temporal.DATETIME:
            # REQ-2173: a date time the query names a zone for is written in that zone.
            zone = self._temporal_context().temporal_zone(expr)
            if zone is not None:
                parsed = temporal.returned_in_zone(parsed, zone)
                self._graph_vars[name.lower()] = GraphVarKind.ZONED
        key = self._temporal_context().map_key(expr)
        if name and key is not None and key.mixed and isinstance(expr, Property):
            # Integers and floats: each as the map gives it, not both as the float they are
            # computed with.
            parsed = self._temporal_context().map_key_json(self._parse_expr(expr.obj), expr.name)
            self._graph_vars[name.lower()] = GraphVarKind.JSON_VALUE
        _prop_m = _variable_property(expr)
        if _prop_m:
            _var, _prop = _prop_m
            _info = self._var_table.get(_var)
            if _info and _info[1] and _prop in _info[1].map_properties:
                # REQ-1991: returned as a map on every engine, whatever form it arrives in.
                self._graph_vars[(name or _prop).lower()] = GraphVarKind.MAP
            elif (
                str(self._temporal_context().property_type(exp.column(_var), _prop) or "").lower()
                == "json"
            ):
                # REQ-2176: a property held as one JSON value (a session label's property written
                # with values of several kinds): its value, decoded by the answer.
                self._graph_vars[(name or _prop).lower()] = GraphVarKind.JSON_VALUE
        if alias:
            return exp.alias_(parsed, alias)
        if name:
            return exp.alias_(parsed, name, quoted=True)
        return parsed

    def _select_varlen_rel_var(
        self,
        expr_text: str,
        alias: str | None,
        graph_var_kind_edge: "GraphVarKind",
    ) -> exp.Expr:
        """Emit SELECT expression for a variable-length relationship variable (e.g. c from [c*..5])."""
        self._graph_vars[alias or expr_text] = graph_var_kind_edge
        return exp.alias_(self._varlen_rel_value(expr_text), alias or expr_text)

    def _varlen_rel_value(self, expr_text: str) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        """The relationships of a variable-length hop, as RETURN answers them.

        Flat-join paths: JSON_ARRAY of edge objects from the resolved schema path steps.
        A session walk: the relationships of its trail (path_walk).
        Other recursive CTE paths: NULL (intermediate edges are not projected by the recursive CTE).
        """
        path_var = self._varlen_rel_vars[expr_text]
        path_step_info = getattr(self, "_path_steps", {}).get(path_var)
        trail = self._walk_trails.get(expr_text)
        if trail is not None:
            # REQ-751: a session walk's relationships, in the order it took them.
            return trail[1].copy()
        if path_step_info is not None:
            return self._where_path_matched(path_var, self._step_edges_json(path_step_info[1]))
        return exp.Null()

    def _step_edges_json(self, step_edges: list) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        """The relationships of a path's fixed steps, as a JSON array of edge objects."""
        return exp.Anonymous(this="JSON_ARRAY", expressions=self._step_edge_objects(step_edges))

    def _step_edge_objects(self, step_edges: list) -> list[exp.Expression]:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        """Each relationship of a path's fixed steps, as its edge object."""
        return [
            self._build_edge_object(rt, sa, snm, ta, tnm, rev, via)
            for rt, sa, snm, ta, tnm, rev, via in step_edges
        ]

    def _element_list_kind(self, expr: CypherExpr) -> str | None:
        raise NotImplementedError(expr)

    def _element_item_kind(self, expr: CypherExpr) -> str | None:
        raise NotImplementedError(expr)

    def _trail_kind(self, expr: CypherExpr) -> str | None:
        """The graph kind of a list of nodes or relationships ``expr`` is, each its JSON object
        (translator._element_list_kind), or of one item of one (translator._element_item_kind);
        None for any other expression."""
        kind = self._element_item_kind(expr) or self._element_list_kind(expr)
        if (
            kind is None
            and isinstance(expr, FunctionCall)
            and expr.name.lower() == "collect"
            and len(expr.args) == 1
            and isinstance(expr.args[0], FunctionCall)
        ):
            # collect(nodes(p)) of a walk: one list of them per row, each read as theirs is.
            kind = self._element_list_kind(expr.args[0])
        return _ELEMENT_KINDS.get(kind or "")

    def _build_node_object_expr(self, alias: str, nm: NodeMapping) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        """A node graph functions return (startNode(r), nodes(p)), with the identity every node
        object carries: the graph draws each node once."""
        return node_json(alias, nm)

    def _told_apart_as(self, expr: CypherExpr) -> tuple[str, bool] | None:
        """What tells the value of ``expr`` apart where it is a node, an edge or a path, and
        whether it is a list of them (TOLD_APART_AS); None for any other value."""
        name = expr.name if isinstance(expr, Variable) else ""
        if name in getattr(self, "_varlen_rel_vars", {}):
            return "edge", True
        if name in self._path_vars or name in self._carried_paths:
            return "path", False
        if name in self._rel_var_types or name in self._all_rels_rel_vars:
            return "edge", False
        if name in getattr(self, "_passthrough_vars", set()) or name in self._union_columns:
            return "node", False
        if self._var_table.get(name, (name, None))[1] is not None:
            return "node", False
        kinds = {"node": "node", "rel": "edge", "path": "path"}
        item = kinds.get(self._element_item_kind(expr) or "")
        if item is not None:
            return item, False
        held = kinds.get(self._element_list_kind(expr) or "")
        if (
            held is None
            and isinstance(expr, FunctionCall)
            and expr.name.lower() in ("nodes", "relationships")
        ):
            held = "node" if expr.name.lower() == "nodes" else "edge"
        # A list of paths is compared as it is: each is a list of its own.
        return None if held in (None, "path") else (held, True)

    def _build_select(self, return_clause: ReturnClause) -> list[exp.Expr]:
        """The RETURN's select list; in a distinct UNION's part, each projection of a node, an edge
        or a path says what tells its value apart (TOLD_APART_AS)."""
        exprs = self._select_list(return_clause)
        if self._one_shape:
            for item, selected in zip(return_clause.items, exprs, strict=True):
                told = self._told_apart_as(item.expression)
                if told is not None:
                    selected.meta[TOLD_APART_AS] = told
        return exprs

    def _select_list(self, return_clause: ReturnClause) -> list[exp.Expr]:
        from provisa.gql.translator_types import GraphVarKind  # avoid circular at module level

        exprs: list[exp.Expr] = []
        passthrough_vars = getattr(self, "_passthrough_vars", set())

        for item in return_clause.items:
            # properties(m) of a map is the map m, answered as m is, under the name written.
            expr = self._temporal_context().map_itself(item.expression)
            alias = item.alias if expr is item.expression else item.alias or item.name.strip()
            is_bare = isinstance(expr, Variable)
            expr_text = expr.name if isinstance(expr, Variable) else ""

            # REQ-2135: an RDF term, a variable a triple binds or a Term the front end wrote
            term_vars = getattr(self, "_term_vars", {})
            if (is_bare and expr_text in term_vars) or isinstance(expr, Term):
                name = alias or expr_text or item.name.strip()
                self._graph_vars[name] = GraphVarKind.TERM
                exprs.append(exp.alias_(self._parse_expr(expr), alias=name, quoted=True))
                continue

            # Passthrough variable: pre-built JSON from all-rels union subquery
            if is_bare and expr_text in passthrough_vars:
                exprs.append(
                    self._select_passthrough_var(
                        expr_text, alias, GraphVarKind.EDGE, GraphVarKind.PASSTHROUGH
                    )
                )
                continue

            # Varlen relationship variable: RETURN c where c is from [c*..5]
            varlen_rel_vars = getattr(self, "_varlen_rel_vars", {})
            if is_bare and expr_text in varlen_rel_vars:
                exprs.append(self._select_varlen_rel_var(expr_text, alias, GraphVarKind.EDGE))
                continue

            # Path variable: RETURN p where p = shortestPath(...)
            if is_bare and expr_text in self._path_vars:
                exprs.append(self._select_path_var(expr_text, alias, GraphVarKind.PATH))
                continue

            # A path a WITH carried on: its object, the one column of the WITH that holds it
            if is_bare and expr_text in self._carried_paths:
                self._graph_vars[alias or expr_text] = GraphVarKind.PATH
                exprs.append(exp.alias_(self._parse_expr(expr), alias or expr_text, quoted=True))
                continue

            # Bare relationship variable: RETURN r
            if is_bare and hasattr(self, "_rel_var_types") and expr_text in self._rel_var_types:
                exprs.append(self._select_rel_var(expr_text, alias, GraphVarKind.EDGE))
                continue

            # Bare node variable: RETURN n
            if is_bare and expr_text in self._var_table:
                node_expr = self._select_node_var(expr_text, alias, GraphVarKind.NODE)
                if node_expr is not None:
                    exprs.append(node_expr)
                    continue

            # Graph function expression: register alias kind for assembler deserialization
            null_arg = (
                isinstance(expr, FunctionCall)
                and len(expr.args) == 1
                and isinstance(expr.args[0], Literal)
                and expr.args[0].kind == "null"
            )
            # nodes(null) and its like are null, no graph value to decode.
            if isinstance(expr, FunctionCall) and alias and not null_arg:
                kind = _GRAPH_FUNCTIONS.get(expr.name.lower())
                if kind == "PROPERTIES" and not isinstance(expr.args[0], Variable):
                    kind = None  # properties() of a map is the map, decoded as a map is
                if kind is not None:
                    self._graph_vars[alias.lower()] = GraphVarKind[kind]
            trail_kind = self._trail_kind(expr)
            if trail_kind is not None:
                # REQ-751: a session walk's nodes or relationships, or one relationship of them.
                self._graph_vars[(alias or item.name.strip()).lower()] = GraphVarKind[trail_kind]

            # Property access or expression
            selected = self._select_prop_expr(expr, alias, item.name.strip())
            if trail_kind is not None:
                (selected.this if isinstance(selected, exp.Alias) else selected).meta[
                    ELEMENTS_BUILT
                ] = True
            exprs.append(selected)

        return exprs
