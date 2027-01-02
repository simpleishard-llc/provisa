# Copyright (c) 2026 Kenneth Stott
# Canary: 44032c4f-2697-47ab-96cf-e56459dff2d0
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Free-function AST/expression helpers for the Cypher translator (REQ-345, REQ-409).

Join/column expression builders, OPTIONAL-MATCH where-folding, and Cypher
expression/string rewrites. Extracted from translator.py; leaf module (no _Translator).
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import fields, is_dataclass

import sqlglot.expressions as exp

from provisa.compiler.sql_rewrite import join_equality
from provisa.compiler.sql_types import fill_alias, key_list
from provisa.gql import node_keys
from provisa.gql.expr_ast import CypherExpr
from provisa.gql.ir import MatchClause, PathPattern
from provisa.gql.label_map import JunctionMapping, NodeMapping, RelationshipMapping
from provisa.gql.translator_types import AS_NODES, NODE_ID_FUNCTIONS

#: A relationship variable's ends: (src_alias, src_nm, tgt_alias, tgt_nm, is_reversed).
RelEndpoints = tuple[str, NodeMapping, str, NodeMapping, bool]


#: The column of either_way_joins' directions table: true for the forward direction.
WAY_FORWARD = "forward"

#: Where a relationship matched either way (either_way_joins) matched forward, and backward.
EitherWay = tuple["exp.Expression", "exp.Expression"]  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__


def either_way_joins(
    forward: "list[dict]",
    backward: "list[dict]",
    same_node: "exp.Expression",  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    way_alias: str,
) -> "tuple[list[dict], EitherWay]":
    """REQ-348: an undirected hop of a self-referential type, under OPTIONAL MATCH, as one outer
    join matching either direction, and the conditions a row matched it forward and backward
    under.

    ``forward`` and ``backward`` are the two ways' joins (_make_rel_joins) over the same tables
    and aliases: one FK join, or a junction join and its far end's. The junction joins a row by
    either of its two keys; the far end is the one across from the key that joined it, so each
    junction row is one relationship and one row.

    An FK pair of nodes can hold two relationships, one each way (a.fk = b and b.fk = a): the
    matched row is joined to ``way_alias``, the directions it matched (one row each), so each
    relationship is its own row. A self-loop (``same_node``: the two ends are one row) matches
    both ways and is one relationship, read forward. A row that matched neither way stays one
    row, its direction null.
    """
    if len(forward) == 1:
        (fwd,), (bwd,) = forward, backward
        # Unquoted as the table's alias is, so a mixed-case alias names it on every engine.
        way = exp.Column(
            this=exp.to_identifier(WAY_FORWARD, quoted=True), table=exp.to_identifier(way_alias)
        )
        ways = exp.Values(
            expressions=[exp.Tuple(expressions=[exp.true()]), exp.Tuple(expressions=[exp.false()])],
            alias=exp.TableAlias(
                this=exp.to_identifier(way_alias),
                columns=[exp.to_identifier(WAY_FORWARD, quoted=True)],
            ),
        )
        way_join = {
            "table": ways,
            "on": exp.or_(
                exp.and_(way.copy(), fwd["on"].copy()),
                exp.and_(exp.not_(way.copy()), bwd["on"].copy(), exp.not_(same_node.copy())),
            ),
            "join_type": fwd["join_type"],
        }
        node_join = {**fwd, "on": exp.or_(fwd["on"].copy(), bwd["on"].copy())}
        return [node_join, way_join], (way.copy(), exp.not_(way.copy()))
    (fwd_via, fwd_far), (bwd_via, bwd_far) = forward, backward
    via = {**fwd_via, "on": exp.or_(fwd_via["on"].copy(), bwd_via["on"].copy())}
    far = {
        **fwd_far,
        "on": exp.or_(
            exp.and_(fwd_via["on"].copy(), fwd_far["on"].copy()),
            exp.and_(bwd_via["on"].copy(), bwd_far["on"].copy()),
        ),
    }
    return [via, far], (fwd_via["on"].copy(), bwd_via["on"].copy())


def oriented_rel(
    endpoints: RelEndpoints,
    either_way: "EitherWay | None",
    build: "Callable[[RelEndpoints], exp.Expression]",  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
) -> "exp.Expression":  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    """``build`` over a relationship's ends; for one matched either way (either_way_joins), the
    ends as each row matched it: as recorded where it matched forward, reversed where it matched
    backward, and null where the OPTIONAL hop matched nothing (the relationship is null)."""
    if either_way is None:
        return build(endpoints)
    forward_when, backward_when = either_way
    src_alias, src_nm, tgt_alias, tgt_nm, is_reversed = endpoints
    return exp.Case(
        ifs=[
            exp.If(this=forward_when.copy(), true=build(endpoints)),
            exp.If(
                this=backward_when.copy(),
                true=build((src_alias, src_nm, tgt_alias, tgt_nm, not is_reversed)),
            ),
        ],
        default=exp.Null(),
    )


def _properties_of(var: str, exprs: "list[CypherExpr]") -> list[str]:
    """The properties ``exprs`` read of ``var`` (``var.prop``, ``var['prop']``, ``var {.prop}``, or
    ``properties(var).prop``, which is read as it), each once, in the order written."""
    from provisa.gql.expr_ast import (
        FunctionCall,
        Index,
        Literal,
        MapProjection,
        Property,
        Variable,
        walk,
    )

    seen: dict[str, None] = {}
    for expr in exprs:
        for node in walk(expr):
            if isinstance(node, MapProjection) and node.var == var:
                seen.update(dict.fromkeys(node.properties))
            if (
                isinstance(node, Index)
                and isinstance(node.obj, Variable)
                and node.obj.name == var
                and isinstance(node.index, Literal)
                and node.index.kind == "string"
            ):
                seen.setdefault(str(node.index.value), None)
            if not isinstance(node, Property):
                continue
            obj = node.obj
            if isinstance(obj, FunctionCall) and obj.name.lower() == "properties" and obj.args:
                obj = obj.args[0]
            if isinstance(obj, Variable) and obj.name == var:
                seen.setdefault(node.name, None)
    return list(seen)


#: The functions that read a node, a relationship or a path for something other than its value: its
#: identity, its labels or type, whether it is there, or its number of hops.
_READ_OF_NO_VALUE = frozenset({"id", "elementid", "labels", "type", "count", "exists", "length"})


def _operands(node: object, bare: "Callable[[object], bool]", renamed: bool) -> list[object]:
    """What ``node`` (a statement, a clause or an expression) reads, less the variable ``bare``
    names where ``node`` reads no value of it (:func:`read_as_value`)."""
    from provisa.gql.expr_ast import (
        AxiomObject,
        Binary,
        FunctionCall,
        IsNull,
        LabelPredicate,
        Property,
        TermIri,
    )
    from provisa.gql.ir import WithClause

    if isinstance(node, AxiomObject):
        return []  # an IRI built from the node's identity
    if isinstance(node, Property):
        return [] if bare(node.obj) else [node.obj]
    if isinstance(node, (LabelPredicate, IsNull)):
        return [] if bare(node.operand) else [node.operand]
    if isinstance(node, TermIri):
        return [] if bare(node.value) else [node.value]
    if isinstance(node, FunctionCall):
        identity = node.name.lower() in _READ_OF_NO_VALUE
        return [a for a in node.args if not (identity and bare(a))]
    if isinstance(node, Binary) and node.op in ("=", "<>"):
        return [e for e in (node.left, node.right) if not bare(e)]
    if isinstance(node, WithClause):
        # Carried under its own name, it is read where the clauses after this one read that name.
        read = [
            i
            for i in node.items
            if not (
                bare(i.expression) and (not renamed or i.alias in (None, i.expression.name))  # type: ignore[attr-defined]
            )
        ]
        return [*read, node.where, *node.order_by]
    if is_dataclass(node) and not isinstance(node, type):
        return [getattr(node, f.name) for f in fields(node)]
    return list(node) if isinstance(node, (list, tuple)) else []


def read_as_value(var: str, node: object, *, renamed: bool = True) -> bool:
    """Whether ``node`` (a statement, a clause or an expression) reads the node, relationship or
    path ``var`` as a value, which holds every property it has: returned, carried under another
    name, put in a list or a map, or given to a function that answers it or its properties. A read
    of one property (``var.prop``), of its identity, labels or type, or a WITH carrying it under
    its own name, is not; nor, without ``renamed``, one carrying it under another."""
    from provisa.gql.expr_ast import MapProjection, Variable
    from provisa.gql.ir import CallSubquery

    if isinstance(node, Variable):
        return node.name == var
    if isinstance(node, MapProjection) and node.var == var:
        return True
    if isinstance(node, CallSubquery) and var in node.imported_vars:
        return True

    def bare(expr: object) -> bool:
        return isinstance(expr, Variable) and expr.name == var

    return any(
        read_as_value(var, operand, renamed=renamed) for operand in _operands(node, bare, renamed)
    )


def ids_answered(node: object, of: "set[str] | None" = None) -> bool:
    """Whether ``node`` (a statement, a clause or an expression) reads the identity of any node as
    a value: id(n), elementId(n), or a term's IRI, built from it. ``of``: that of a variable only
    where it is one of these."""
    from provisa.gql.expr_ast import AxiomObject, FunctionCall, TermIri, Variable

    if isinstance(node, (AxiomObject, TermIri)):
        return True
    if isinstance(node, FunctionCall) and node.name.lower() in NODE_ID_FUNCTIONS:
        named = [a.name for a in node.args if isinstance(a, Variable)]
        if of is None or len(named) != len(node.args) or not of.isdisjoint(named):
            return True
    if is_dataclass(node) and not isinstance(node, type):
        return any(ids_answered(getattr(node, f.name), of) for f in fields(node))
    if isinstance(node, dict):
        return any(ids_answered(v, of) for v in node.values())
    return isinstance(node, (list, tuple)) and any(ids_answered(v, of) for v in node)


#: The comparisons that are null, and so filter the row out, when an operand is null.
_NULL_REJECTING = {
    "=",
    "<>",
    "<",
    "<=",
    ">",
    ">=",
    "IN",
    "STARTS WITH",
    "ENDS WITH",
    "CONTAINS",
    "=~",
}


def _required_properties(var: str, wheres: "list[CypherExpr]") -> list[str]:
    """The properties of ``var`` without which a row fails one of ``wheres`` (REQ-347): each is
    an operand of a comparison, or of an IS NOT NULL, that is one of the WHERE's top-level AND
    conjuncts. A node lacking one of them is filtered out; any other property it lacks it reads
    as null, and is still matched."""
    from provisa.gql.expr_ast import Binary, IsNull, Paren, Property, Variable

    def of_var(e: "CypherExpr") -> "str | None":
        while isinstance(e, Paren):
            e = e.inner
        if isinstance(e, Property) and isinstance(e.obj, Variable) and e.obj.name == var:
            return e.name
        return None

    seen: dict[str, None] = {}
    pending = list(wheres)
    while pending:
        e = pending.pop(0)
        if isinstance(e, Paren):
            pending.insert(0, e.inner)
        elif isinstance(e, Binary) and e.op == "AND":
            pending[:0] = [e.left, e.right]
        elif isinstance(e, Binary) and e.op in _NULL_REJECTING:
            for p in (of_var(e.left), of_var(e.right)):
                if p is not None:
                    seen.setdefault(p, None)
        elif isinstance(e, IsNull) and e.negated and (p := of_var(e.operand)) is not None:
            seen.setdefault(p, None)
    return list(seen)


def _collects_maps(expr: "CypherExpr") -> bool:
    """Whether ``expr`` collects map literals (``collect({...})``): its value is a list of maps."""
    from provisa.gql.expr_ast import FunctionCall, MapLiteral, walk

    return any(
        isinstance(node, FunctionCall)
        and node.name.lower() == "collect"
        and bool(node.args)
        and isinstance(node.args[0], MapLiteral)
        for node in walk(expr)
    )


def _safe_alias(expr: str) -> str:
    return re.sub(r"[^A-Za-z0-9_]", "_", expr)


def _const_literal(v: int | str) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    return exp.Literal.string(v) if isinstance(v, str) else exp.Literal.number(v)


def _node_table_expr(nm: "NodeMapping", alias: str) -> "exp.Expression":  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    """The table of a NodeMapping, read as ``alias``. Governance exposes its columns under the
    names they are published under (stage2), which every clause writes them by."""
    return exp.alias_(  # pyright: ignore[reportReturnType]
        exp.Table(
            this=exp.Identifier(this=nm.sql_table_name, quoted=True),
            db=exp.Identifier(this=nm.schema_name, quoted=True),
            catalog=exp.Identifier(this=nm.catalog_name, quoted=True),
        ),
        alias=alias,
        table=True,
    )


def _tgt_col_expr_for_rm(rm: "RelationshipMapping", alias: str) -> exp.Expr:
    """Build the target column expression for a RelationshipMapping."""
    if rm.target_expr is not None:
        return fill_alias(rm.target_expr, alias, quoted=False)
    return exp.Column(
        this=exp.Identifier(this=rm.target_read, quoted=True),
        table=exp.Identifier(this=alias),
    )


def _src_col_expr_for_rm(
    rm: "RelationshipMapping",
    src_table_ref: str,
    src_nm: "NodeMapping | None",
) -> exp.Expr:
    """Build the source column expression for a RelationshipMapping (forward direction)."""
    if rm.source_constant is not None:
        return _const_literal(rm.source_constant)
    if rm.source_expr is not None:
        return fill_alias(rm.source_expr, src_table_ref, quoted=False)
    if rm.join_source_column == "_name_" and src_nm is not None:
        # The table's _name_: its name as queried (compiler.context), as SQL and GraphQL read it.
        if not src_nm.query_name:
            raise ValueError(f"node {src_nm.label!r} carries no name to join its _name_ on")
        return exp.Literal.string(src_nm.query_name)
    return exp.Column(
        this=exp.Identifier(this=rm.source_read, quoted=True),
        table=exp.Identifier(this=src_table_ref),
    )


def composite_key_on(
    rm: "RelationshipMapping", src_ref: str, tgt_ref: str
) -> "exp.Expression | None":  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    """The join condition of a relationship a foreign key of several columns gives (REQ-1094), read
    from ``src_ref`` to ``tgt_ref``: each column equal to the one it is paired with. None for any
    other, which one equality joins."""
    sources, targets = key_list(rm.source_read), key_list(rm.target_read)
    if len(sources) < 2 or rm.source_expr is not None or rm.target_expr is not None:
        return None
    return _and_all(
        [
            exp.EQ(this=via_column(src_ref, s), expression=via_column(tgt_ref, t))
            for s, t in zip(sources, targets, strict=True)
        ]
    )


def edge_properties_column(rel_col: str) -> str:  # REQ-603
    """The all-relationships union's column holding one edge's own properties, beside its JSON."""
    return f"{rel_col}__properties"


def edge_type_column(rel_col: str) -> str:  # REQ-603
    """The all-relationships union's column holding one edge's type alone, beside its JSON, which
    type(r) reads: the JSON carries an id built from both endpoints' keys, and a condition on it
    would match the two tables by their keys as well as by the relationship."""
    return f"{rel_col}__type"


def via_alias_for(rm: "RelationshipMapping", seed: "str | None") -> str:  # REQ-1586
    """Deterministic SQL alias for a junction-backed relationship's junction table.

    The seed is the relationship variable when the pattern names one, and the hop's target alias
    when it does not; both are unique within a query, so two junction hops never collide.
    """
    assert rm.via is not None, "via_alias_for called on a relationship with no junction"
    return f"{seed}__via" if seed else f"{rm.via.table_name}__via"


def junction_edge_fields(  # REQ-1586
    via: "tuple[str, JunctionMapping] | None",
) -> "list[exp.Expression]":  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    """The ``properties`` and ``junctionTable`` fields of an emitted edge object.

    A junction-backed edge exposes its junction's own columns as the edge's properties and names
    the table they were read from; the name sits beside properties rather than inside it, so it can
    never collide with a junction column. An FK/PK edge has no junction, so it carries an empty
    properties object and no table name.
    """
    if via is None:
        return [
            exp.Literal.string("properties"),
            exp.Anonymous(this="JSON_OBJECT", expressions=[]),
        ]
    via_alias, via_map = via
    prop_exprs: list[exp.Expression] = []
    for prop_name, col_name in via_map.attributes.items():
        prop_exprs.append(exp.Literal.string(prop_name))
        prop_exprs.append(via_column(via_alias, via_map.read_as(col_name)))
    return [
        exp.Literal.string("properties"),
        exp.Anonymous(this="JSON_OBJECT", expressions=prop_exprs),
        exp.Literal.string("junctionTable"),
        exp.Literal.string(via_map.table_name),
    ]


def _via_table_expr(via: "JunctionMapping", alias: str) -> "exp.Expression":  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    """Aliased table expression for a junction table (REQ-1586)."""
    return exp.alias_(  # pyright: ignore[reportReturnType]
        exp.Table(
            this=exp.Identifier(this=via.table_name, quoted=True),
            db=exp.Identifier(this=via.schema_name, quoted=True),
            catalog=exp.Identifier(this=via.catalog_name, quoted=True),
        ),
        alias=alias,
    )


def via_column(alias: str, column: str) -> "exp.Expression":  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    """A column on the junction alias — the anchor for edge properties and edge filters."""
    return exp.Column(
        this=exp.Identifier(this=column, quoted=True),
        table=exp.Identifier(this=alias),
    )


def is_bound(alias: str, column: str) -> "exp.Expression":  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    """Whether an outer join found a row under ``alias``: its ``column``, null in no row of the
    table, is not null."""
    return exp.not_(exp.Is(this=via_column(alias, column), expression=exp.null()))


def is_there(alias: str, nm: "NodeMapping") -> "exp.Expression":  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    """:func:`is_bound` of ``alias``, a row of ``nm``'s table, by its key's real value: a role may
    read it masked, null of every row."""
    return exp.not_(exp.Is(this=node_keys.told(alias, nm, nm.id_column), expression=exp.null()))


def where_matched(matched: "exp.Expression", value: "exp.Expression") -> "exp.Expression":  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    """``value`` where an OPTIONAL MATCH's hop between held nodes ``matched``, else null; null alone
    for a hop that never does."""
    if never_matches(matched):
        return exp.Null()
    return exp.Case(ifs=[exp.If(this=matched.copy(), true=value)], default=exp.Null())


def never_matches(matched: "exp.Expression") -> bool:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    """Whether ``matched`` is the condition of a hop no relationship joins the ends of."""
    return isinstance(matched, exp.Boolean) and matched.this is False


def _and_all(conds: list[exp.Expression]) -> exp.Expression:  # REQ-1586
    """AND a non-empty list of conditions together, left to right."""
    head, *rest = conds
    for cond in rest:
        head = exp.And(this=head, expression=cond)
    return head


def _make_junction_joins(  # REQ-1586
    rm: "RelationshipMapping",
    is_bwd: bool,
    tgt_nm: "NodeMapping",
    tgt_alias: str,
    src_table_ref: str,
    join_type: str,
    via_alias: str,
) -> list[dict]:
    """Build the two join dicts a junction-backed relationship emits.

    Source hop first (source table → junction), then junction → target. The discriminator, when
    the junction carries several relationship types, is ANDed onto the source hop so it restricts
    the junction scan rather than the target scan.
    """
    via = rm.via
    assert via is not None
    # A junction edge is a plain two-key-pair join; the expression escapes exist for FK edges
    # whose join value is computed, and there is no declaration path that sets both.
    assert rm.source_expr is None and rm.target_expr is None and rm.source_constant is None, (
        f"junction relationship {rm.rel_type!r} may not also carry a computed join expression"
    )
    if is_bwd:
        src_keys, tgt_keys = via.target_columns, via.source_columns
        src_types, tgt_types = via.target_types, via.source_types
        src_node_cols = key_list(rm.target_read)
        tgt_node_cols = key_list(rm.source_read)
    else:
        src_keys, tgt_keys = via.source_columns, via.target_columns
        src_types, tgt_types = via.source_types, via.target_types
        src_node_cols = key_list(rm.source_read)
        tgt_node_cols = key_list(rm.target_read)
    # A composite end pairs its columns positionally, so the two lists must be the same length —
    # a mismatch is a malformed declaration, not a case to truncate around.
    if len(src_keys) != len(src_node_cols) or len(tgt_keys) != len(tgt_node_cols):
        raise ValueError(
            f"junction relationship {rm.rel_type!r} pairs {len(src_keys)} source and "
            f"{len(tgt_keys)} target junction columns against {len(src_node_cols)} and "
            f"{len(tgt_node_cols)} node columns"
        )

    # REQ-1586: each pair cast as a foreign-key join's columns are (join_equality), where its two
    # types are not implicitly coercible: a keyed entity's integer key against its link row's text.
    src_cond: exp.Expression = _and_all(
        [
            join_equality(
                exp.Column(
                    this=exp.Identifier(this=node_col, quoted=True),
                    table=exp.Identifier(this=src_table_ref),
                ),
                node_type,
                via_column(via_alias, via.read_as(via_col)),
                via_type,
            )
            for node_col, via_col, (via_type, node_type) in zip(
                src_node_cols, src_keys, src_types, strict=True
            )
        ]
    )
    # An untyped hop's junction (type_value and type_values both unset) reads every row of it.
    if via.type_column is not None and (via.type_values or via.type_value is not None):
        discriminator = via_column(via_alias, via.read_as(via.type_column))
        src_cond = exp.And(
            this=src_cond,
            expression=(
                # An alternation's rows are of any of its types.
                exp.In(
                    this=discriminator,
                    expressions=[exp.Literal.string(v) for v in via.type_values],
                )
                if via.type_values
                else exp.EQ(this=discriminator, expression=exp.Literal.string(via.type_value))
            ),
        )
    if via.hop_conditions:
        # REQ-348: a walk's hop, filtered by the walk's inline property map.
        src_cond = _and_all(
            [
                src_cond,
                *(
                    exp.EQ(this=via_column(via_alias, via.read_as(column)), expression=value.copy())
                    for column, value in via.hop_conditions
                ),
            ]
        )
    tgt_cond = _and_all(
        [
            join_equality(
                via_column(via_alias, via.read_as(via_col)),
                via_type,
                exp.Column(
                    this=exp.Identifier(this=node_col, quoted=True),
                    table=exp.Identifier(this=tgt_alias),
                ),
                node_type,
            )
            for via_col, node_col, (via_type, node_type) in zip(
                tgt_keys, tgt_node_cols, tgt_types, strict=True
            )
        ]
    )
    return [
        {"table": _via_table_expr(via, via_alias), "on": src_cond, "join_type": join_type},
        {
            "table": _node_table_expr(tgt_nm, tgt_alias),
            "on": tgt_cond,
            "join_type": join_type,
            # The junction row it is the far end of: one relationship, two joins.
            "junction_alias": via_alias,
        },
    ]


def _make_rel_joins(
    rm: "RelationshipMapping",
    is_bwd: bool,
    tgt_nm: "NodeMapping",
    tgt_alias: str,
    src_table_ref: str,
    src_nm: "NodeMapping | None",
    join_type: str,
    rel_var: "str | None" = None,
) -> list[dict]:
    """Build the join dicts for a relationship mapping candidate.

    One dict for an FK/PK edge; two for a junction-backed edge (REQ-1586), junction first.
    """
    if rm.source_label != rm.target_label and src_nm is not None:
        is_bwd = src_nm.type_name == rm.target_label
    if rm.via is not None:
        return _make_junction_joins(
            rm,
            is_bwd,
            tgt_nm,
            tgt_alias,
            src_table_ref,
            join_type,
            via_alias_for(rm, rel_var or tgt_alias),
        )
    return [_make_rel_join(rm, is_bwd, tgt_nm, tgt_alias, src_table_ref, src_nm, join_type)]


def _make_rel_join(
    rm: "RelationshipMapping",
    is_bwd: bool,
    tgt_nm: "NodeMapping",
    tgt_alias: str,
    src_table_ref: str,
    src_nm: "NodeMapping | None",
    join_type: str,
) -> dict:
    """Build a join dict for a single relationship mapping candidate."""
    jt = _node_table_expr(tgt_nm, tgt_alias)
    # The join condition between two fixed tables is identical regardless of which way
    # the pattern is traversed; orientation is determined by which label the source
    # table holds, not the traversal flag. For an undirected pattern the candidate
    # resolver emits a backward variant without swapping src_nm/tgt_nm, so is_bwd alone
    # would place the source column on the target table (REQ-575 regression). Recompute
    # from labels for non-self-referential rels; keep is_bwd for self-refs (same label
    # on both sides, where direction genuinely selects the column pair).
    if rm.source_label != rm.target_label and src_nm is not None:
        is_bwd = src_nm.type_name == rm.target_label
    ends = (tgt_alias, src_table_ref) if is_bwd else (src_table_ref, tgt_alias)
    composite = composite_key_on(rm, *ends)
    if composite is not None:
        return {"table": jt, "on": composite, "join_type": join_type}
    if is_bwd:
        # The joined table holds the relationship's SOURCE side and the table already in the
        # statement its TARGET side. The condition is the relationship's own in either
        # direction: its source side as registered -- a constant, an expression, the column --
        # never the bare column an expression is computed from (#148).
        cond = exp.EQ(
            this=_src_col_expr_for_rm(rm, tgt_alias, tgt_nm),
            expression=_tgt_col_expr_for_rm(rm, src_table_ref),
        )
    else:
        src_col = _src_col_expr_for_rm(rm, src_table_ref, src_nm)
        tgt_col = _tgt_col_expr_for_rm(rm, tgt_alias)
        cond = exp.EQ(this=src_col, expression=tgt_col)
    return {"table": jt, "on": cond, "join_type": join_type}


def _is_bwd_for_candidate(
    rm: "RelationshipMapping",
    bidir: bool,
    backward: bool,
    src_nm: "NodeMapping | None",
    tgt_nm: "NodeMapping | None",
    tgt_nm_explicit: bool,
) -> "bool | None":
    """Determine backward-ness for a relationship mapping candidate.

    Returns None if the candidate should be filtered out (direction mismatch).
    """
    if rm.directed and not bidir:
        # REQ-2176: a stored edge is matched only along its direction: the pattern's source
        # (its target when written backward) is the edge's source.
        if src_nm is not None:
            along = rm.target_label if backward else rm.source_label
            return backward if along == src_nm.type_name else None
        if tgt_nm is not None:
            along = rm.source_label if backward else rm.target_label
            return backward if along == tgt_nm.type_name else None
        return backward
    if bidir:
        if src_nm is not None:
            canonical_fwd = rm.source_label == src_nm.type_name
            canonical_bwd = rm.target_label == src_nm.type_name
            chains_from_tgt = tgt_nm is not None and rm.source_label == tgt_nm.type_name
            if not canonical_fwd and not canonical_bwd and not chains_from_tgt:
                return None
            return rm.source_label != src_nm.type_name
        return False
    if src_nm is not None:
        canonical_fwd = rm.source_label == src_nm.type_name
        canonical_bwd = rm.target_label == src_nm.type_name
        chains_from_tgt = tgt_nm is not None and rm.source_label == tgt_nm.type_name
        if not canonical_fwd and not canonical_bwd and not chains_from_tgt:
            return None
        if tgt_nm is not None and tgt_nm_explicit:
            # For non-self-referential rels, backward on a fwd-canonical rel is invalid
            # and forward on a bwd-only rel is invalid.  For self-referential rels
            # (canonical_fwd AND canonical_bwd both true), both directions are valid.
            if backward and canonical_fwd and not canonical_bwd:
                return None
            if not backward and not canonical_fwd and canonical_bwd:
                return None
        if canonical_fwd and canonical_bwd:
            # Self-referential: both ends hold the label, so the arrow alone picks the side.
            return backward
        return not canonical_fwd
    return backward


def _clause_vars(clause: "MatchClause") -> "set[str]":
    """The node and relationship variables a MATCH or OPTIONAL MATCH clause's pattern names."""
    if not isinstance(clause.pattern, PathPattern):
        return set()
    return {n.variable for n in clause.pattern.nodes if n.variable} | {
        r.variable for r in clause.pattern.rels if r.variable
    }


def _join_alias(table_expr: "exp.Expression") -> "str | None":  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    """Extract the SQL alias from a join table expression."""
    alias = getattr(table_expr, "alias", None)
    return str(alias) if alias else None


def _split_and(expr: "exp.Expression") -> "list[exp.Expression]":  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    """Flatten top-level AND conjuncts into a list."""
    if isinstance(expr, exp.And):
        return _split_and(expr.this) + _split_and(expr.expression)
    return [expr]


def _both(first: "exp.Expression", second: "exp.Expression") -> "exp.Expression":  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    """Both conditions, one that is an OR (a hop matched either way, either_way_joins) as one."""
    first, second = (exp.paren(c) if isinstance(c, exp.Or) else c for c in (first, second))
    return exp.And(this=first, expression=second)


def _fold_where_into_optional_joins(
    where_expr: "exp.Expression",  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    step_vars: "set[str]",
    joins: "list[dict]",
) -> "tuple[list[dict], exp.Expression | None]":  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    """An OPTIONAL MATCH's own WHERE in the ON of the last LEFT JOIN the match introduces
    (``step_vars``: the aliases of its joins). openCypher scopes the WHERE to the match,
    so every conjunct conditions it, whatever it names, and none removes a row (REQ-345): as a
    global WHERE it would turn the LEFT JOIN into an inner one. A ``_nf_`` condition stays in the
    WHERE, where nf_extractor strips it before the SQL runs.

    Returns (modified_joins, what stays in the WHERE).
    """
    order = {
        alias: i
        for i, join in enumerate(joins)
        if join["join_type"] == "LEFT" and (alias := _join_alias(join["table"])) in step_vars
    }
    if not order:
        # The OPTIONAL MATCH is the statement's FROM, not a join: there is no join to condition,
        # so its WHERE filters its own rows, as it always has here.
        return joins, where_expr
    last = max(order, key=lambda a: order[a])
    by_target: dict[str, list] = {}
    remaining: "exp.Expression | None" = None  # pyright: ignore[reportPrivateImportUsage]
    for cond in _split_and(where_expr):
        text = cond.sql(dialect="postgres")
        if "_nf_" in text:
            remaining = cond if remaining is None else exp.And(this=remaining, expression=cond)
            continue
        # The join of the last of the match's variables it names, where they are all in scope;
        # one naming none of them conditions the match's last join.
        idents = {i.name for i in cond.find_all(exp.Identifier)}
        named = [a for a in order if a in idents]
        target = max(named, key=lambda a: order[a]) if named else last
        by_target.setdefault(target, []).append(cond)
    if not by_target:
        return joins, remaining
    modified: list[dict] = []
    for join in joins:
        if (target := _join_alias(join["table"])) in by_target:
            new_on = join["on"]
            for cond in by_target[target]:
                if new_on is None or (
                    hasattr(new_on, "sql") and new_on.sql() in ("TRUE", "true", "1 = 1")
                ):
                    new_on = cond
                else:
                    new_on = _both(new_on, cond)
            modified.append({**join, "on": new_on})
        else:
            modified.append(join)
    return modified, remaining


def _step_span(joins: "list[dict]", step_vars: "set[str]") -> list[int]:
    """The places of an OPTIONAL MATCH's joins (``step_vars``: their aliases) among ``joins``."""
    return [
        i
        for i, join in enumerate(joins)
        if join["join_type"] == "LEFT" and _join_alias(join["table"]) in step_vars
    ]


def _optional_step_holds_earlier(joins: "list[dict]", step_vars: "set[str]") -> "list[dict]":
    """An OPTIONAL MATCH's joins, each matching only where the ones before it did (REQ-345). A hop
    from a node the match itself binds does so by its own condition, null where that node is; one
    that reads none of the match's earlier joins (a comma-separated part from a node bound before
    the match) takes the condition of the join before it, as its ``held``, which
    _optional_step_matches_whole writes in its ON. The other half of matching whole: that function
    holds what comes after a join. Read before the match's WHERE is folded in
    (_fold_where_into_optional_joins), which may name an earlier join and hold on its nulls, as may
    that a hop takes another relationship: the join's ``own`` condition is the one without it
    (translator_every_rel._match_joined_once)."""
    out = list(joins)
    earlier: set[str | None] = set()
    before: dict | None = None
    for i in _step_span(joins, step_vars):
        join = out[i]
        own = join.get("own", join["on"])
        if before is not None and not earlier & {c.table for c in own.find_all(exp.Column)}:
            join = out[i] = {**join, "held": before.get("bound", _on_held(before)).copy()}
        earlier.add(_join_alias(join["table"]))
        before = join
    return out


def _on_held(join: "dict") -> "exp.Expression":  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    """``join``'s condition, with the earlier part it is ``held`` to where it is held to one."""
    if "held" not in join:
        return join["on"]
    return join["held"] if _always(join["on"]) else _both(join["on"], join["held"])


def _always(on: "exp.Expression | None") -> bool:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    """Whether a join's condition holds for every row: none, or TRUE."""
    return on is None or (isinstance(on, exp.Boolean) and on.this is True)


def one_row_condition(join: "dict") -> "exp.Expression":  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    """Where ``join``, of one row and no table (translator_rel._held_far_end), finds its row, to be
    read outside it: its condition, its own row's value written where the condition names it (a
    WHERE that reads the relationship reads whether this join matched)."""
    alias = _join_alias(join["table"])
    return join["on"].transform(
        lambda n: exp.Literal.number(1) if isinstance(n, exp.Column) and n.table == alias else n
    )


def _reads_only_others(condition: "exp.Expression", alias: str | None) -> bool:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    """Whether ``condition`` reads columns, none of them of the table read as ``alias``, each by
    its table's name, and no subquery."""
    columns = list(condition.find_all(exp.Column))
    return (
        bool(columns)
        and all(c.table and c.table != alias for c in columns)
        and condition.find(exp.Select) is None
    )


def _optional_step_matches_whole(joins: "list[dict]", step_vars: "set[str]") -> "list[dict]":
    """An OPTIONAL MATCH's pattern -- each of its hops and comma-separated parts, and its own WHERE
    -- matches whole or not at all: where only part of it matches, every variable it introduces is
    null (REQ-345). As plain LEFT JOINs a row would keep the hops that matched beside nulls for the
    rest. ``step_vars`` is the aliases of all its joins, one no variable names (a junction's)
    among them: a junction row whose far node, or a later hop, does not match is no row. Each of
    the match's joins but the last holds the next as an EXISTS, built from the last back, so a
    join matches only where all of the pattern after it does. What a join is ``held`` to is
    written in its own ON alone, not in that EXISTS: the join it is read in states it already, and
    said there it would relate the EXISTS's table to one no relationship relates it to (REQ-603).
    So would a condition of the match's WHERE that reads nothing of the EXISTS's table (one on the
    start alone): it is written beside the EXISTS, which it holds the same for.
    """
    span = _step_span(joins, step_vars)
    if len(span) < 2:
        return joins
    out = list(joins)
    for k in range(span[-1] - 1, span[0] - 1, -1):
        after = out[k + 1]
        on = out[k]["on"]
        if after.get("one_row"):
            whole = one_row_condition(after)
        else:
            rest = exp.select(exp.Literal.number(1)).from_(after["table"].copy())
            beside: list = []
            alias = _join_alias(after["table"])
            for condition in [] if after["on"] is None else _split_and(after["on"]):
                if _reads_only_others(condition, alias):
                    beside.append(condition.copy())
                else:
                    rest = rest.where(condition.copy())
            whole = exp.Exists(this=rest)
            for condition in reversed(beside):
                whole = _both(condition, whole)
        if _always(on):
            out[k] = {**out[k], "on": whole}
        else:
            out[k] = {**out[k], "on": _both(on, whole)}
    for i in span:
        out[i] = {**out[i], "on": _on_held(out[i])}
    return out


# ---------------------------------------------------------------------------
# Cypher → SQL function mapping
# ---------------------------------------------------------------------------

# Simple name renames: Cypher fn (uppercase) → SQL fn name
_CYPHER_FN_RENAMES: dict[str, str] = {
    "TOLOWER": "lower",
    "TOUPPER": "upper",
    "LTRIM": "ltrim",
    "RTRIM": "rtrim",
    "TRIM": "trim",
    "REVERSE": "reverse",
    "REPLACE": "replace",
    "SPLIT": "split",
    "RANGE": "sequence",  # Cypher range(start, end[, step]) → sequence(start, end[, step])
    "LOG": "ln",  # Neo4j log() = natural log = the engine ln()
    "LOG2": "log2",
    "COLLECT": "array_agg",
    "STDEV": "stddev_samp",
    "STDEVP": "stddev_pop",
}

#: Cypher's exact percentiles, percentileCont(x, p) and percentileDisc(x, p): the SQL ordered-set
#: aggregate of each, PERCENTILE_CONT(p) WITHIN GROUP (ORDER BY x), which each engine writes as its
#: own (DuckDB's quantile_cont and quantile_disc, which refuse a percentile outside [0, 1] as
#: openCypher's NumberOutOfRange does).
_CYPHER_PERCENTILES: dict[str, type[exp.Expression]] = {
    "PERCENTILECONT": exp.PercentileCont,
    "PERCENTILEDISC": exp.PercentileDisc,
}

# Cast functions: Cypher fn (uppercase) → (sql_type, use_try_cast)
_CYPHER_CAST_FNS: dict[str, tuple[str, bool]] = {
    "TOSTRING": ("VARCHAR", False),
    "TOSTRINGORNULL": ("VARCHAR", True),
    "TOINTEGER": ("BIGINT", True),
    "TOINTEGERORNULL": ("BIGINT", True),
    "TOFLOAT": ("DOUBLE", True),
    "TOFLOATORNULL": ("DOUBLE", True),
    "TOBOOLEAN": ("BOOLEAN", True),
    "TOBOOLEANORNULL": ("BOOLEAN", True),
    # SPARQL's xsd:decimal, xsd:date and xsd:dateTime casts (REQ-2135)
    "TODECIMAL": ("DECIMAL", True),
    "TODATE": ("DATE", True),
    "TODATETIME": ("TIMESTAMP", True),
}

# Cypher's temporal values: from a string, a cast to the type (date('2015-07-21')); with no
# argument, the engine's current value of the type (datetime()).
_CYPHER_TEMPORAL_FNS: dict[str, tuple[str, exp.Expression]] = {
    "DATE": ("DATE", exp.CurrentDate()),
    "DATETIME": ("TIMESTAMPTZ", exp.CurrentTimestamp()),
    "LOCALDATETIME": ("TIMESTAMP", exp.Localtimestamp()),
    "TIME": ("TIMETZ", exp.CurrentTime()),
    "LOCALTIME": ("TIME", exp.Localtime()),
}

_MINUTE_ONLY = re.compile(r"((?:^|T)\d{2}:\d{2})(?=$|[-+Z])")

# SPARQL's date parts (REQ-2135): its function → the field extracted.
_DATE_PARTS: dict[str, str] = {
    "YEAR": "YEAR",
    "MONTH": "MONTH",
    "DAY": "DAY",
    "HOURS": "HOUR",
    "MINUTES": "MINUTE",
    "SECONDS": "SECOND",
}
_SPARQL_SCALARS = frozenset({*_DATE_PARTS, "STRCONCAT", "STRBEFORE", "STRAFTER"})

# SUBSTRING(str, start[, len]) needs at least the string + start-index args.
_SUBSTRING_MIN_ARGS = 2


def _str_before_after(
    name: str,
    text: exp.Expression,  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    sought: exp.Expression,  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    """SPARQL's STRBEFORE / STRAFTER (REQ-2135): the text before (after) the first ``sought`` in
    ``text``, the empty string where it is not found."""
    # substr, 1-based: an exp.Substring is a Cypher substring, whose start this transform shifts.
    at = exp.StrPosition(this=text.copy(), substr=sought.copy())
    if name == "STRBEFORE":
        part = exp.Anonymous(
            this="substr",
            expressions=[
                text.copy(),
                exp.Literal.number(1),
                exp.Sub(this=at.copy(), expression=exp.Literal.number(1)),
            ],
        )
    else:
        part = exp.Anonymous(
            this="substr",
            expressions=[
                text.copy(),
                exp.Add(this=at.copy(), expression=exp.Length(this=sought.copy())),
            ],
        )
    missing = exp.EQ(this=at, expression=exp.Literal.number(0))
    return exp.Case(ifs=[exp.If(this=missing, true=exp.Literal.string(""))], default=part)


def _rewrite_cypher_fn_node(node: exp.Expression) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    """SQLGlot transform: rewrite Cypher function names to SQL equivalents."""
    # Cypher last(list) → element_at(list, -1) — SQLGlot parses last() as exp.Last
    if isinstance(node, exp.Last):
        inner = node.args.get("this")
        if inner is not None:
            return exp.Anonymous(this="element_at", expressions=[inner, exp.Literal.number(-1)])
        return node

    # log(x) in Cypher = natural log → the engine ln(x)
    # exp.Log with one arg (no base) is natural log in Cypher
    if isinstance(node, exp.Log):
        base = node.args.get("this")
        value = node.args.get("expression")
        # sqlglot Log: Log(this=base, expression=value) for log(base, value)
        # single-arg log(x) → Log(this=x, expression=None) or similar
        if value is None:
            # single argument — natural log
            return exp.Anonymous(this="ln", expressions=[base])
        return node

    # exp.Left / exp.Right — SQLGlot parses left()/right() as these; emit as Anonymous
    # so the engine receives LEFT(str, n) rather than a SUBSTRING expansion.
    # The transform does not descend into the node it is handed back, so its arguments are
    # rewritten here (toLower(x) ENDS WITH y reads right(toLower(x), ...)).
    if isinstance(node, (exp.Left, exp.Right)):
        return exp.Anonymous(
            this="left" if isinstance(node, exp.Left) else "right",
            expressions=[
                node.this.transform(_rewrite_cypher_fn_node),
                node.expression.transform(_rewrite_cypher_fn_node),
            ],
        )

    # Handle built-in exp.Substring — adjust 0-indexed Cypher start to 1-indexed SQL
    if isinstance(node, exp.Substring):
        start = node.args.get("start")
        if start is not None:
            length = node.args.get("length")
            return exp.Substring(
                this=node.this.transform(_rewrite_cypher_fn_node),
                start=exp.Add(
                    this=start.transform(_rewrite_cypher_fn_node),
                    expression=exp.Literal.number(1),
                ),
                length=length.transform(_rewrite_cypher_fn_node) if length is not None else None,
            )
        return node

    if not isinstance(node, exp.Anonymous):
        return node
    name = node.name.upper()
    args: list[exp.Expression] = node.args.get("expressions") or []  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    if name in ("HEAD", "LAST", "TAIL", "ISEMPTY", "SIZE"):
        # Its arguments first, as the transform does not descend into the node it is handed back
        # (size([y IN collect(x) ...]) collects).
        args = [a.transform(_rewrite_cypher_fn_node) for a in args]

    if name == "HEAD" and args:
        return exp.Anonymous(this="element_at", expressions=[args[0], exp.Literal.number(1)])

    if name == "LAST" and args:
        return exp.Anonymous(this="element_at", expressions=[args[0], exp.Literal.number(-1)])

    if name == "TAIL" and args:
        return exp.Anonymous(
            this="slice",
            expressions=[
                args[0],
                exp.Literal.number(2),
                exp.Anonymous(this="cardinality", expressions=[args[0]]),
            ],
        )

    if name == "ISEMPTY" and args:
        return exp.EQ(
            this=exp.Anonymous(this="cardinality", expressions=args),
            expression=exp.Literal.number(0),
        )

    if name == "SIZE" and args:
        arg = args[0]
        if isinstance(arg, exp.Literal) and arg.is_string:
            return exp.Anonymous(this="char_length", expressions=args)
        return exp.Anonymous(this="cardinality", expressions=args)

    if name in _CYPHER_PERCENTILES and len(args) == 2:
        value, percentile = (a.transform(_rewrite_cypher_fn_node) for a in args)
        return exp.WithinGroup(
            this=_CYPHER_PERCENTILES[name](this=percentile),
            expression=exp.Order(expressions=[exp.Ordered(this=value, nulls_first=False)]),
        )

    if name in _CYPHER_FN_RENAMES:
        # Its arguments first, as the transform does not descend into the node it is handed back
        # (collect(size(list)) counts the list).
        args = [a.transform(_rewrite_cypher_fn_node) for a in args]
        renamed = exp.Anonymous(this=_CYPHER_FN_RENAMES[name], expressions=args)
        if name == "COLLECT" and len(args) == 1:
            # collect() skips nulls, and collects nothing as [] (openCypher).
            value = args[0].expressions[0] if isinstance(args[0], exp.Distinct) else args[0]
            kept = exp.Filter(
                this=renamed,
                expression=exp.Where(
                    this=exp.Not(this=exp.Is(this=value.copy(), expression=exp.Null()))
                ),
            )
            return exp.Coalesce(
                this=kept, expressions=[exp.Array(value_constructor=False, expressions=[])]
            )
        return renamed

    if name in _SPARQL_SCALARS or name in _CYPHER_CAST_FNS:
        # The transform does not descend into the node it is handed back: its arguments first
        # (toInteger(substring(x, 1)) shifts the substring's start).
        args = [a.transform(_rewrite_cypher_fn_node) for a in args]

    if name in ("TOINTEGER", "TOINTEGERORNULL") and args:
        # Toward zero, as Cypher truncates (an engine's cast to an integer rounds): read as a
        # decimal (a number, or a string of one), cut, then the integer.
        number = exp.TryCast(safe=True, this=args[0], to=exp.DataType.build("DECIMAL(38, 10)"))
        return exp.TryCast(
            safe=True,
            this=exp.Anonymous(this="TRUNC", expressions=[number]),
            to=exp.DataType.build("BIGINT"),
        )

    if name in _CYPHER_CAST_FNS and args:
        sql_type, use_try = _CYPHER_CAST_FNS[name]
        to = exp.DataType.build(sql_type)
        if use_try:
            return exp.TryCast(safe=True, this=args[0], to=to)
        return exp.Cast(this=args[0], to=to)

    if name in _CYPHER_TEMPORAL_FNS and len(args) <= 1:
        sql_type, current = _CYPHER_TEMPORAL_FNS[name]
        if not args:
            return current.copy()
        value = args[0].transform(_rewrite_cypher_fn_node)
        if isinstance(value, exp.Literal) and value.is_string:
            # A time written to the minute (16:30, 16:30+0100) is the minute's first second, which
            # an engine reads only written out (16:30:00).
            value = exp.Literal.string(_MINUTE_ONLY.sub(r"\1:00", value.this))
        return exp.Cast(this=value, to=exp.DataType.build(sql_type))

    if name in _DATE_PARTS and len(args) == 1:
        return exp.Extract(this=exp.var(_DATE_PARTS[name]), expression=args[0])

    if name == "STRCONCAT" and args:
        # SPARQL's CONCAT: unbound where any part is, as || is (an engine's concat() skips nulls).
        out = args[0]
        for arg in args[1:]:
            out = exp.DPipe(safe=True, this=out, expression=arg)
        return out

    if name in ("STRBEFORE", "STRAFTER") and len(args) == 2:
        return _str_before_after(name, args[0], args[1])

    if name == "SUBSTRING" and len(args) >= _SUBSTRING_MIN_ARGS:
        # Fallback if sqlglot parsed as Anonymous instead of Substring
        start_plus_1 = exp.Add(this=args[1], expression=exp.Literal.number(1))
        return exp.Anonymous(this="substr", expressions=[args[0], start_plus_1, *args[2:]])
    return node


def refused_when_read(message: str, to: str) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    """A value of type ``to`` that is a type error when the engine reads it (openCypher's
    TypeError at runtime): ``message`` cast to a number, which every engine refuses naming it.
    Placed in a CASE branch, it is an error only for the rows that reach it."""
    return exp.Cast(
        this=exp.Cast(this=exp.Literal.string(message), to=exp.DataType.build("INT")),
        to=exp.DataType.build(to),
    )


def _json_valued(
    e: exp.Expression, json_columns: frozenset[str] | set[str] = frozenset()
) -> str | None:
    """ "list" for a list of JSON-encoded values, "value" for one value read from one (its JSON)
    -- a column of ``json_columns``, or the largest or smallest of one -- else None."""
    while isinstance(e, (exp.Alias, exp.Paren)):
        e = e.this
    if isinstance(e, exp.Column) and e.name in json_columns:
        return "value"
    if isinstance(e, exp.Anonymous) and e.name.upper() == "JSON_EXTRACT":
        return "value"  # a key of a JSON-encoded map (expr_visitor._lower_Property)
    if (
        isinstance(e, exp.Cast)
        and e.to.is_type("json")
        and isinstance(e.this, (exp.Literal, exp.Paren))
    ):
        return "value"  # a deep literal as its JSON (expr_visitor._deep_written)
    if isinstance(e, (exp.Max, exp.Min)):
        return "value" if _json_valued(e.this, json_columns) == "value" else None
    if isinstance(e, exp.Anonymous) and e.name.upper() in ("MAX_BY", "MIN_BY") and e.expressions:
        return "value"
    if isinstance(e, exp.Anonymous) and e.name.upper() in ("MAX", "MIN") and e.expressions:
        return "value" if _json_valued(e.expressions[0], json_columns) == "value" else None
    called = str(e.this).upper() if isinstance(e, exp.Anonymous) else None
    if called == "JSON_ITEMS":
        return "list"  # a list of maps the client gives, or a property held as JSON
    if called == "JSON_PARSE":
        return "value"  # a map the client gives (expr_context.resolve_parameter)
    if called == AS_NODES.upper():
        return "list"  # nodes, each its JSON object (REQ-2448)
    if isinstance(e, exp.Array):
        return (
            "list"
            if e.expressions
            and all(
                isinstance(x, exp.Anonymous) and str(x.this).upper() in ("TO_JSON", "JSON_OBJECT")
                for x in e.expressions
            )
            else None
        )
    if called == "ARRAY" and len(e.expressions) == 1 and isinstance(e.expressions[0], exp.Select):
        # A pattern comprehension's rows, each its JSON (expr_context.resolve_pattern_comprehension).
        (row,) = e.expressions[0].expressions or [None]
        held = row.this if isinstance(row, exp.Alias) else row
        is_json = isinstance(held, exp.Anonymous) and str(held.this).upper() == "TO_JSON"
        return "list" if is_json else None
    if called in ("ARRAY_APPEND", "SLICE", "FILTER") and e.expressions:
        return "list" if _json_valued(e.expressions[0]) == "list" else None
    if called == "ARRAY_PREPEND" and len(e.expressions) == 2:
        return "list" if _json_valued(e.expressions[1]) == "list" else None
    if called == "ELEMENT_AT" and e.expressions:
        return "value" if _json_valued(e.expressions[0]) == "list" else None
    if called == "TRANSFORM" and e.expressions:
        # reverse() of a list: its items read back in turn (expr_visitor._reversed_list); or
        # [x IN list | x], its items as they are.
        return _json_valued(e.expressions[0]) if _reads_items(e) else None
    if isinstance(e, (exp.Add, exp.DPipe)):
        sides = {_json_valued(e.this), _json_valued(e.expression)}
        return "list" if "list" in sides else None
    if isinstance(e, exp.Case):
        results = [i.args["true"] for i in e.args.get("ifs") or []] + [e.args.get("default")]
        found = {_json_valued(r) for r in results if r is not None}
        if found == {"value"}:
            return "value"  # one JSON value by a condition (expr_visitor._element_or_map_key)
        return "list" if found == {"list"} or ("list" in found and None not in found) else None
    return None


def _reads_items(e: exp.Expression) -> bool:
    """Whether a TRANSFORM answers a list's items: over its indexes (reverse()), its lambda an
    ELEMENT_AT of a list of JSON-encoded values; or over the items, its lambda the item."""
    if len(e.expressions) != 2 or not isinstance(e.expressions[1], exp.Lambda):
        return False
    body = e.expressions[1].this
    if isinstance(body, exp.Column) and not body.table:
        return [body.name] == [v.name for v in e.expressions[1].expressions]
    return (
        isinstance(body, exp.Anonymous)
        and str(body.this).upper() == "ELEMENT_AT"
        and _json_valued(body.expressions[0]) == "list"
    )
