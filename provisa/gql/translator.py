# Copyright (c) 2026 Kenneth Stott
# Canary: 33f05113-5de7-4d90-ba37-9d18654e4854
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Translate CypherAST to a SQLGlot SELECT AST.

Stage 1 of the Cypher pipeline:
  CypherAST + CypherLabelMap + params → (exp.Select, ordered param list)

Mapping:
  MATCH (n:Label)        → FROM schema.table AS n
  -[:REL]->              → JOIN … ON n.col = m.col
  OPTIONAL MATCH         → LEFT JOIN
  WHERE                  → WHERE
  RETURN                 → SELECT
  ORDER BY / SKIP / LIMIT → SQL equivalents
  WITH                   → CTE / subquery
"""

# Requirements: REQ-345, REQ-346, REQ-347, REQ-348, REQ-349, REQ-350, REQ-351, REQ-352, REQ-353, REQ-394, REQ-397, REQ-409

from __future__ import annotations

import copy
import dataclasses
import re
from collections.abc import Callable
from dataclasses import replace
from typing import TYPE_CHECKING, Any, cast

import sqlglot.expressions as exp

from provisa.gql import given_maps, temporal, virtual
from provisa.gql.expr_ast import (
    Binary,
    CypherExpr,
    FunctionCall,
    Index,
    Literal as ExprLiteral,
    ListLiteral,
    MapLiteral,
    Parameter as ExprParameter,
    Paren,
    Property,
    Variable,
    walk,
)
from provisa.gql.ir import (
    CypherAST,
    MatchClause,
    MatchStep,
    NodePattern,
    PathPattern,
    ProcedureCall,
    RelPattern,
    ReturnItem,
    UnwindClause,
    WhereClause,
    WithClause,
    OrderItem,
)
from provisa.gql.label_map import (
    GRAPH_ID,
    IDENTITY_COLUMN,
    LABELS_COLUMN,
    CypherLabelMap,
    JunctionMapping,
    NodeMapping,
    is_session_node,
)
from provisa.gql.path_expr import PathExprMixin
from provisa.gql.terms import TermsMixin
from provisa.gql.path_functions import PathFunctionsMixin
from provisa.gql.path_walk import SessionWalkMixin
from provisa.gql.select_builder import ELEMENTS_BUILT, SelectBuilderMixin
from provisa.gql.correlated_call import CorrelatedCallMixin
from provisa.gql.group_by import GroupByMixin, _has_aggregate
from provisa.gql.readings import (
    OptionalStep,
    ReadingsMixin,
    StageRows,
    combines_rows,
    refuse_aggregate_order,
)
from provisa.gql.translator_helpers import (
    _json_valued,
    _collects_maps,
    _properties_of,
    _required_properties,
    _fold_where_into_optional_joins,
    is_bound,
    _optional_step_holds_earlier,
    _optional_step_matches_whole,
    _node_table_expr,
    _clause_vars,
    _rewrite_cypher_fn_node,
    _safe_alias,
    EitherWay,
    RelEndpoints,
    edge_properties_column,
    oriented_rel,
    read_as_value,
    via_column,
)
from provisa.compiler.sql_types import LeftOut
from provisa.core.builtin_commands import json_outputs, path_outputs
from provisa.gql.left_out import leave_out
from provisa.gql.mistakes import refuse_unserved_ends, unknown_label
from provisa.gql.translator_types import (
    AS_NODE,
    AS_NODE_ITEMS,
    AS_NODES,
    CALL_MARKER,
    CALL_NODE,
    CUT_COLUMN,
    PART_KINDS,
    CypherCrossSourceError as CypherCrossSourceError,  # re-exported for bolt/flight/neo4j error paths
    CypherTranslateError,
    GivenNode,
    GraphVarKind,
    map_key_column,
)
from provisa.gql.translator_every_rel import _EveryRelMixin
from provisa.gql.translator_rel import _RelJoinMixin
from provisa.gql.translator_union import _UnionMixin, each_value_once, holds_session_nodes


if TYPE_CHECKING:
    from provisa.gql.expr_context import TranslatorExprContext


def cypher_to_sql(  # REQ-345, REQ-347, REQ-352
    ast: CypherAST,
    label_map: CypherLabelMap,
    params: dict[str, Any],
    *,
    one_shape: bool = False,
) -> tuple[exp.Select | exp.Union, list[str], dict[str, GraphVarKind]]:
    """Translate CypherAST to SQLGlot Select. ``one_shape``: ``ast`` is a part of a distinct UNION
    (_Translator._one_shape).

    Returns (sql_ast, ordered_param_names, graph_vars).
    """
    sql_ast, ordered, graph_vars, _left_out = translate_cypher(
        ast, label_map, params, one_shape=one_shape
    )
    return sql_ast, ordered, graph_vars


def translate_cypher(  # REQ-345, REQ-347, REQ-352, REQ-2426
    ast: CypherAST,
    label_map: CypherLabelMap,
    params: dict[str, Any],
    *,
    one_shape: bool = False,
) -> tuple[exp.Select | exp.Union, list[str], dict[str, GraphVarKind], tuple[LeftOut, ...]]:
    """:func:`cypher_to_sql`, with the relationships left out for the reader (gql.left_out): a
    kept translation records them, server-side."""
    # REQ-2426: a hop along a relationship the reader cannot follow matches nothing, before
    # anything else reads the statement.
    ast, left_out = leave_out(ast, label_map)
    ast = _null_bound_matches(_named_nodes(ast))
    # REQ-2176: a path over the session's graph starts from its more selective end.
    from provisa.gql.traversal_order import reordered

    ast = reordered(ast, label_map)
    translator = _Translator(ast, label_map, params)
    translator._one_shape = one_shape or any(not is_all for _, is_all in ast.union_parts)
    sql_ast, ordered, graph_vars = translator.translate()
    return quote_keywords(sql_ast), ordered, graph_vars, left_out


#: The keywords sqlglot reads back as other than a column (``like``, ``qualify``) when its own
#: SQL text writes them bare. Fixed by the pinned sqlglot (pyproject: sqlglot>=30.29,<30.30);
#: tests/unit/test_cypher_first_translation.py probes every Postgres tokenizer keyword and fails when
#: a sqlglot change makes this set differ, so a process never probes at its first translation.
SQL_KEYWORDS: frozenset[str] = frozenset(
    {
        "all",
        "alter",
        "and",
        "any",
        "as",
        "between",
        "case",
        "create",
        "cross",
        "current_catalog",
        "current_date",
        "current_schema",
        "current_time",
        "current_timestamp",
        "current_user",
        "distinct",
        "drop",
        "else",
        "except",
        "false",
        "fetch",
        "for",
        "from",
        "glob",
        "grant",
        "having",
        "ilike",
        # Read back as a column since sqlglot 30.29, but written bare (in.x), which Postgres and
        # DuckDB reject: IN is reserved there.
        "in",
        "inner",
        "insert",
        "intersect",
        "into",
        "join",
        "lateral",
        "like",
        "localtime",
        "localtimestamp",
        "not",
        "notnull",
        "null",
        "on",
        "only",
        "or",
        "outer",
        "partitioned_by",
        "qualify",
        "regexp",
        "returning",
        "revoke",
        "rlike",
        "rollback",
        "select",
        "session_user",
        "tablesample",
        "then",
        "true",
        "uncache",
        "union",
        "using",
        "variadic",
        "when",
        "where",
        "with",
        "xor",
    }
)


def quote_keywords(tree: exp.Expression) -> Any:
    """``tree`` with each unquoted column name or column table that is a SQL keyword quoted: a Cypher variable
    may be named ``like`` or ``order``, which the SQL text sqlglot writes (it quotes no keyword)
    would read back as the keyword (REQ-347)."""
    for column in tree.find_all(exp.Column):
        # A column's name and its table's: an alias (AS like) sqlglot reads back as written.
        for part in (column.args.get("this"), column.args.get("table")):
            if isinstance(part, exp.Identifier) and not part.quoted:
                if part.name.lower() in SQL_KEYWORDS:
                    part.set("quoted", True)
    return tree


#: A value's type as a map literal writes it (expr_visitor._literal_kind) -> its engine type.
_KIND_TYPES = {
    "integer": "BIGINT",
    "float": "DOUBLE",
    "boolean": "BOOLEAN",
    "string": "VARCHAR",
    "list<integer>": "BIGINT[]",
    "list<float>": "DOUBLE[]",
    "list<boolean>": "BOOLEAN[]",
    "list<string>": "VARCHAR[]",
    **{kind: temporal.SQL_TYPES[kind] for kind in temporal.POINTS_IN_TIME},
}


def _schema_procedure_rows(
    call: ProcedureCall, column: str, values: list[str], alias: exp.TableAlias
) -> exp.Expression:  # REQ-572
    """A schema procedure's values (CypherLabelMap.schema_procedure) as a relation of what the
    call yields, under its alias."""
    wrong = [yielded for yielded, _ in call.yields if yielded != column]
    if wrong or not call.yields:
        raise CypherTranslateError(
            f"CALL {call.name}: it yields {column}: CALL {call.name}() YIELD {column}"
        )
    width = len(call.yields)
    if not values:
        empty = [exp.cast(exp.Null(), "TEXT") for _ in range(width)]
        return exp.Subquery(this=exp.select(*empty).where(exp.false()), alias=alias)
    rows = [
        exp.Tuple(expressions=[exp.Literal.string(value) for _ in range(width)]) for value in values
    ]
    return exp.Values(expressions=rows, alias=alias)


#: The domain a node of any one of several labels, (n:A|B), is read as.
ALTERNATION = "__alt_"


def _map_key_types(
    source: CypherExpr, type_of: Callable[[CypherExpr], given_maps.MapKey | None]
) -> dict[str, given_maps.MapKey]:
    """For an UNWIND of map literals written in the statement, or a collect() of one, each key
    whose every value is of one type -> how it is read. ``type_of``: that of a value that is no
    literal. A key it does not name is read as its JSON."""
    from provisa.gql.expr_ast import ListLiteral
    from provisa.gql.expr_visitor import _literal_kind
    from provisa.gql.temporal import constructed_kind

    if isinstance(source, FunctionCall) and source.name.lower() == "collect":
        source = ListLiteral(items=list(source.args))
    if not isinstance(source, ListLiteral) or not all(
        isinstance(item, MapLiteral) for item in source.items
    ):
        return {}

    def read(value: CypherExpr) -> given_maps.MapKey | None:
        if isinstance(value, ExprLiteral) and value.kind == "null":
            return given_maps.MapKey(None)
        kind = constructed_kind(value) or _literal_kind(value)
        if kind is None:
            return type_of(value)
        return given_maps.MapKey(_KIND_TYPES[kind]) if kind in _KIND_TYPES else None

    kinds: dict[str, list[given_maps.MapKey | None]] = {}
    for item in source.items:
        for key, value in cast(MapLiteral, item).entries:
            kinds.setdefault(key, []).append(read(value))
    found = {key: given_maps.one_key(held) for key, held in kinds.items()}
    return {key: held for key, held in found.items() if held is not None}


#: The graph functions of a path, node or relationship: null of null.
_GRAPH_OF = frozenset(
    {
        "nodes",
        "relationships",
        "length",
        "labels",
        "type",
        "startnode",
        "endnode",
        "id",
        "elementid",
    }
)


def _named_nodes(ast: CypherAST) -> CypherAST:  # REQ-2448, REQ-394
    """``ast`` with each ``gds.util.asNode(id(n))`` read as ``n``, the node it is, each
    ``gds.util.asNodes(collect(x))`` as ``collect(gds.util.asNode(x))``: collect leaves out the
    ids that are no node, as asNodes does, and each ``[i IN ids | gds.util.asNode(i).name]`` as
    ``[i IN nodes of ids | i.name]``: an engine reads no relation inside a list's own item."""
    from provisa.gql.expr_ast import ListComprehension
    from provisa.gql.expr_ast import walk as walk_expr

    def of_items(value: Any) -> ListComprehension | None:
        """A comprehension whose variable is only ever the id asNode is given, over the nodes."""
        if not isinstance(value, ListComprehension):
            return None
        item = Variable(name=value.var)

        def is_node(node: Any) -> bool:
            return (
                isinstance(node, FunctionCall)
                and node.name.lower() == AS_NODE.lower()
                and node.args == [item]
            )

        parts = [p for p in (value.predicate, value.projection) if p is not None]
        named = sum(is_node(n) for p in parts for n in walk_expr(p))
        read = sum(n == item for p in parts for n in walk_expr(p))
        if not named or named != read:
            return None

        def put(node: Any) -> Any:
            if is_node(node):
                return item
            if isinstance(node, (list, tuple)):
                return type(node)(put(n) for n in node)
            if dataclasses.is_dataclass(node) and not isinstance(node, type):
                fields = {f.name: getattr(node, f.name) for f in dataclasses.fields(node)}
                return dataclasses.replace(node, **{k: put(v) for k, v in fields.items()})
            return node

        return dataclasses.replace(
            value,
            source=FunctionCall(name=AS_NODE_ITEMS, args=[value.source]),
            predicate=put(value.predicate),
            projection=put(value.projection),
        )

    def of_collected(value: Any) -> FunctionCall | None:
        if not (
            isinstance(value, FunctionCall)
            and value.name.lower() == AS_NODES.lower()
            and len(value.args) == 1
        ):
            return None
        (ids,) = value.args
        if not (
            isinstance(ids, FunctionCall) and ids.name.lower() == "collect" and len(ids.args) == 1
        ):
            return None
        return dataclasses.replace(
            ids, args=[dataclasses.replace(value, name=AS_NODE, args=ids.args)]
        )

    def is_named(value: Any) -> bool:
        if not (
            isinstance(value, FunctionCall)
            and value.name.lower() == AS_NODE.lower()
            and len(value.args) == 1
        ):
            return False
        (of,) = value.args
        return (
            isinstance(of, FunctionCall)
            and of.name.lower() == "id"
            and len(of.args) == 1
            and isinstance(of.args[0], Variable)
        )

    found = False

    def named(value: Any) -> Any:
        nonlocal found
        collected = of_collected(value)
        if collected is not None:
            found = True
            return named(collected)
        if is_named(value):
            found = True
            return value.args[0].args[0]
        items = of_items(value)
        if items is not None:
            found = True
            return named(items)
        if isinstance(value, list):
            return [named(v) for v in value]
        if isinstance(value, tuple):
            return tuple(named(v) for v in value)
        if dataclasses.is_dataclass(value) and not isinstance(value, type):
            held = {f.name: getattr(value, f.name) for f in dataclasses.fields(value)}
            put = {k: named(v) for k, v in held.items()}
            changed = {k: v for k, v in put.items() if v is not held[k] and v != held[k]}
            return dataclasses.replace(value, **changed) if changed else value
        return value

    put = named(ast)
    return put if found else ast


def _null_bound_matches(ast: CypherAST) -> CypherAST:
    """``ast`` with each OPTIONAL MATCH from a variable the last WITH binds to null (WITH null AS a
    OPTIONAL MATCH p = (a)-[r]->()) read as what it is, a match of nothing: a WITH carrying what is
    in scope and binding the match's own variables to null, and each graph function of one of them
    null (REQ-778, amended 2026-10-27: a null binding is no mistake)."""
    import copy

    from provisa.gql.expr_ast import FunctionCall
    from provisa.gql.ir import UnwindClause

    if not any(isinstance(s, WithClause) for s in ast.pipeline):
        return ast
    out = copy.deepcopy(ast)
    scope: list[str] = []
    nulls: set[str] = set()
    pipeline = []
    for step in out.pipeline:
        if isinstance(step, WithClause):
            scope = [i.alias or i.name for i in step.items if i.alias or i.name]
            nulls = {
                i.alias
                for i in step.items
                if i.alias and isinstance(i.expression, ExprLiteral) and i.expression.kind == "null"
            }
        elif isinstance(step, UnwindClause):
            scope.append(step.variable)
        elif isinstance(step, MatchStep):
            named: list[str] = []
            for clause in step.matches:
                pattern = clause.pattern
                if isinstance(pattern, PathPattern):
                    named += [n.variable for n in pattern.nodes if n.variable]
                    named += [r.variable for r in pattern.rels if r.variable]
                if clause.variable:
                    named.append(clause.variable)
            if all(c.optional for c in step.matches) and nulls & set(named):
                fresh = [v for v in dict.fromkeys(named) if v not in scope]
                items = [ReturnItem(expression=Variable(v), alias=v, name=v) for v in scope]
                items += [
                    ReturnItem(expression=ExprLiteral(None, "null"), alias=v, name=v) for v in fresh
                ]
                pipeline.append(WithClause(items=items))
                scope += fresh
                nulls |= set(fresh)
                continue
            scope += [v for v in named if v not in scope]
        pipeline.append(step)
    out.pipeline = pipeline

    def _nulled(node: CypherExpr) -> CypherExpr:
        for n in walk(node):
            if isinstance(n, FunctionCall) and n.name.lower() in _GRAPH_OF and len(n.args) == 1:
                if isinstance(n.args[0], Variable) and n.args[0].name in nulls:
                    n.args[0] = ExprLiteral(None, "null")
        return node

    if out.return_clause is not None:
        for item in out.return_clause.items:
            item.expression = _nulled(item.expression)
    return out


def _projected_order(with_clause: WithClause) -> list[tuple[str, bool, bool]] | None:
    """A WITH's ORDER BY as (column, descending, nulls first) of what it projects -- ORDER BY
    value where it carries value -- or None where it orders by anything else, or not at all."""
    if not with_clause.order_by:
        return None
    names = {
        i.alias or (i.expression.name if isinstance(i.expression, Variable) else None)
        for i in with_clause.items
    }
    order: list[tuple[str, bool, bool]] = []
    for item in with_clause.order_by:
        if not (isinstance(item.expression, Variable) and item.expression.name in names):
            return None
        order.append((item.expression.name, item.descending, item.null_leads))
    return order


def _order_collects(
    select_exprs: list[exp.Expr], carried: str, order: list[tuple[str, bool, bool]] | None
) -> None:
    """Each collect() a stage takes of the rows a WITH ... ORDER BY carries, in that order: the
    ORDER BY into the ARRAY_AGG, as an engine reading the rows in parallel keeps no order
    (openCypher: collect() keeps the order of the rows it reads)."""
    if not order:
        return
    for expr in select_exprs:
        for agg in list(expr.find_all(exp.Anonymous)):
            if agg.name.upper() != "ARRAY_AGG" or len(agg.expressions) != 1:
                continue
            (value,) = agg.expressions
            if isinstance(value, (exp.Distinct, exp.Order)):
                continue  # a distinct list orders by its values alone
            keys = [
                exp.Ordered(
                    this=exp.column(name, table=carried, quoted=True),
                    desc=desc,
                    nulls_first=nulls_first,
                )
                for name, desc, nulls_first in order
            ]
            agg.set("expressions", [exp.Order(this=value, expressions=keys)])


def _is_mixed_list(
    expr: CypherExpr,
    json_lists: set[str],
    is_graph_element: Callable[[str], bool] = lambda _name: False,
) -> bool:
    """Whether ``expr`` is a list of values of several types: a list literal of them, or a
    variable bound to one. A node, relationship or path ([n, r, p, 1, 'a']) is a type beside any
    other item: the list holds each as its JSON (ExprLowering._lower_ListLiteral)."""
    from provisa.gql.expr_ast import ListLiteral
    from provisa.gql.expr_visitor import _mixed_literal_kinds

    if isinstance(expr, Variable):
        return expr.name in json_lists
    if not isinstance(expr, ListLiteral):
        return False
    graph = [
        is_graph_element(i.name) if isinstance(i, Variable) else virtual.kind_of(i) is not None
        for i in expr.items
    ]
    if len({virtual.kind_of(i) for i in expr.items} - {None}) > 1:
        return True  # a virtual node beside a virtual relationship
    if any(graph) and not all(graph):
        return True
    return _mixed_literal_kinds(expr.items)


def _lists_mixed_lists(
    expr: CypherExpr,
    json_lists: set[str],
    json_list_lists: set[str],
    is_graph_element: Callable[[str], bool] = lambda _name: False,
) -> bool:
    """Whether ``expr`` is a list of lists of several types: a collect() of one, or a variable
    bound to one."""
    from provisa.gql.expr_ast import FunctionCall

    if isinstance(expr, Variable):
        return expr.name in json_list_lists
    return (
        isinstance(expr, FunctionCall)
        and expr.name.lower() == "collect"
        and len(expr.args) == 1
        and _is_mixed_list(expr.args[0], json_lists, is_graph_element)
    )


def _comprehends_elements(expr: CypherExpr) -> bool:
    """Whether ``expr`` is a pattern comprehension of paths, nodes or relationships of its
    pattern: a list each item of which is its JSON (expr_context.resolve_pattern_comprehension)."""
    from provisa.gql.expr_ast import PatternComprehension

    if not isinstance(expr, PatternComprehension) or not isinstance(expr.projection, Variable):
        return False
    named = {expr.path_var} | {
        item.variable for item in [*expr.pattern.nodes, *expr.pattern.rels] if item.variable
    }
    return expr.projection.name in named


def _is_json_list(e: exp.Expression) -> bool:
    """Whether ``e`` is a list of JSON-encoded values (GraphVarKind.JSON_LIST): a list literal of
    them, or a list built from one -- appended to, prepended to, joined, sliced or reversed."""
    return _json_valued(e) == "list"


def _holds_json_maps(e: exp.Expression) -> bool:
    """Whether ``e`` answers a map literal (``MAP(keys, to_json values)``) or a list of them: an
    ARRAY[...] of maps, an ARRAY_AGG of one, or an ARRAY(SELECT map) -- COLLECT { }'s rows -- or a
    CASE whose every result is one or null."""
    while isinstance(e, (exp.Alias, exp.Paren)):
        e = e.this
    if isinstance(e, exp.Coalesce):
        # collect(): its ARRAY_AGG, nulls filtered out, else [] (translator_helpers).
        e = e.this
    if isinstance(e, exp.Filter):
        e = e.this
    # The translator builds MAP, ARRAY_AGG and ARRAY(SELECT ...) as calls by name; a parse of its
    # SQL makes them their own node types.
    called = str(e.this).upper() if isinstance(e, exp.Anonymous) else None
    if isinstance(e, exp.Map) or called == "MAP":
        return True
    if isinstance(e, exp.Case):
        # A map or null by a condition -- an OPTIONAL MATCH's map of what matched nothing.
        results = [i.args["true"] for i in e.args.get("ifs") or []] + [e.args.get("default")]
        found = [r for r in results if r is not None and not isinstance(r, exp.Null)]
        return bool(found) and all(_holds_json_maps(r) for r in found)
    if isinstance(e, exp.ArrayAgg):
        return _holds_json_maps(e.this)
    if called == "ARRAY_AGG":
        return len(e.expressions) == 1 and _holds_json_maps(e.expressions[0])
    if (isinstance(e, exp.Array) or called == "ARRAY") and e.expressions:
        (first, *rest) = e.expressions
        if isinstance(first, (exp.Select, exp.Subquery)) and not rest:
            inner = first.this if isinstance(first, exp.Subquery) else first
            return (
                isinstance(inner, exp.Select)
                and len(inner.expressions) == 1
                and _holds_json_maps(inner.expressions[0])
            )
        return all(_holds_json_maps(x) for x in e.expressions)
    return False


def refuse_unregistered_relationship_types(ast: CypherAST, label_map: CypherLabelMap) -> None:
    """REQ-603: refuse a statement whose MATCH names a relationship type that is not registered.

    The translator lowers an unknown type to a predicate that is never true (best effort, no
    crash), which answers no rows where the statement should be refused; so the types are checked
    on the AST, before anything is lowered. Called by ``_Translator.translate`` -- the one
    translation every Cypher surface performs (HTTP, Bolt, Flight), and the one every statement
    inside a statement goes through too (EXISTS { }, COUNT { }, COLLECT { }, CALL { }) -- so none
    checks it for itself and none goes without. A pattern comprehension has no statement of its
    own and is checked where it is lowered (``expr_context.resolve_pattern_comprehension``)."""
    from provisa.gql.ir import PathFunction, PathPattern
    from provisa.gql.translator_types import UnregisteredRelationshipType

    # A registered type: one the label map holds a relationship of, by its type or by an alias.
    registered = set(label_map.aliases) | {r.rel_type for r in label_map.relationships.values()}
    unknown: set[str] = set()
    for clause in ast.match_clauses:
        pattern = clause.pattern
        path = pattern.pattern if isinstance(pattern, PathFunction) else pattern
        if isinstance(path, PathPattern):
            for rel in path.rels:
                if len(rel.types) > 1 and not rel.variable_length:
                    continue  # refused as an alternation on a single hop, by its own message
                unknown.update(t for t in rel.types if t not in registered)
    if unknown:
        raise UnregisteredRelationshipType(sorted(unknown), registered)


def cypher_calls_to_sql_list(  # REQ-571
    ast: CypherAST,
    label_map: CypherLabelMap,
    params: dict[str, Any],
) -> list[tuple[exp.Select | exp.Union, list[str], dict[str, GraphVarKind]]]:
    """Translate each CALL {} subquery independently.

    Returns one (sql_ast, ordered_params, graph_vars) tuple per CALL {} block.
    """
    results = []
    for call_sq in ast.call_subqueries:
        sql_ast, ordered_params, graph_vars = cypher_to_sql(call_sq.body, label_map, params)
        results.append((sql_ast, ordered_params, graph_vars))
    return results


_FLIPPED = {"right": "left", "left": "right", "none": "none"}


def _inlined(node: Any, values: dict[str, CypherExpr]) -> Any:
    """``node`` (an IR tree) with each variable ``values`` holds read as its expression there."""
    if isinstance(node, Variable) and node.name in values:
        return copy.deepcopy(values[node.name])
    if isinstance(node, list):
        return [_inlined(item, values) for item in node]
    if isinstance(node, tuple):
        return tuple(_inlined(item, values) for item in node)
    if not dataclasses.is_dataclass(node) or isinstance(node, type):
        return node
    changed = {
        f.name: _inlined(getattr(node, f.name), values) for f in dataclasses.fields(node) if f.init
    }
    return replace(node, **changed)


def _reads_before_with(with_clause: WithClause) -> set[str]:  # REQ-347
    """The variables the WITH's WHERE reads that the WITH does not carry: openCypher's WHERE of a
    WITH sees the scope before the WITH as well as the names it gives (WithWhere7). A name a
    comprehension, quantifier, reduce or pattern comprehension binds is its own, not read."""
    from provisa.gql.expr_ast import (
        ListComprehension,
        MapProjection,
        PatternComprehension,
        Quantifier,
        Reduce,
    )

    if with_clause.where is None:
        return set()
    read: set[str] = set()
    bound: set[str] = set()
    for node in walk(with_clause.where.expression):
        if isinstance(node, Variable):
            read.add(node.name)
        elif isinstance(node, MapProjection):
            read.add(node.var)
        elif isinstance(node, (ListComprehension, Quantifier)):
            bound.add(node.var)
        elif isinstance(node, Reduce):
            bound.update((node.var, node.accumulator))
        elif isinstance(node, PatternComprehension):
            pattern = node.pattern
            bound.update(p.variable for p in [*pattern.nodes, *pattern.rels] if p.variable)
            if node.path_var:
                bound.add(node.path_var)
    carried = {
        i.alias or (i.expression.name if isinstance(i.expression, Variable) else i.name)
        for i in with_clause.items
    }
    return read - bound - carried


def _properties_read(node: Any, var: str) -> bool:
    """Whether ``node`` (an IR tree) reads the variable ``var``'s properties by name at run
    time: keys(var), properties(var), or var[key] of a key that is not a literal."""
    if (
        isinstance(node, FunctionCall)
        and node.name.lower() in ("keys", "properties")
        and len(node.args) == 1
        and isinstance(node.args[0], Variable)
        and node.args[0].name == var
    ):
        return True
    if (
        isinstance(node, Index)
        and isinstance(node.obj, Variable)
        and node.obj.name == var
        and not isinstance(node.index, ExprLiteral)
    ):
        return True
    if isinstance(node, (list, tuple)):
        return any(_properties_read(item, var) for item in node)
    if not dataclasses.is_dataclass(node) or isinstance(node, type):
        return False
    return any(_properties_read(getattr(node, f.name), var) for f in dataclasses.fields(node))


def labels_read(node: Any, var: str) -> bool:
    """Whether ``node`` (an IR tree) reads the labels of ``var``: ``labels(var)``, or a label
    test of it (``var:L``)."""
    from provisa.gql.expr_ast import LabelPredicate

    if (
        isinstance(node, FunctionCall)
        and node.name.lower() == "labels"
        and len(node.args) == 1
        and isinstance(node.args[0], Variable)
        and node.args[0].name == var
    ):
        return True
    if (
        isinstance(node, LabelPredicate)
        and isinstance(node.operand, Variable)
        and node.operand.name == var
    ):
        return True
    if isinstance(node, (list, tuple)):
        return any(labels_read(item, var) for item in node)
    if not dataclasses.is_dataclass(node) or isinstance(node, type):
        return False
    return any(labels_read(getattr(node, f.name), var) for f in dataclasses.fields(node))


def _from_carried(clause: MatchClause, carried: set[str]) -> MatchClause:
    """A pattern after a WITH, read from the node the WITH carries: ``(b)-[:K]->(a)`` with ``a``
    carried is ``(a)<-[:K]-(b)``, which goes on from ``a``'s rows instead of reading ``a`` again
    beside them. A pattern that reaches a carried node only in its middle, or names its path,
    has no such reading and is refused."""
    pattern = clause.pattern
    if not isinstance(pattern, PathPattern) or not carried:
        return clause
    names = [n.variable for n in pattern.nodes]
    if names[0] in carried or not set(names) & carried:
        return clause
    if names[-1] not in carried or clause.variable is not None:
        raise CypherTranslateError(
            "A pattern after WITH goes on from a node the WITH carries: start it (or end it) at "
            "that node"
        )
    return replace(
        clause,
        pattern=PathPattern(
            nodes=pattern.nodes[::-1],
            rels=[replace(r, direction=_FLIPPED[r.direction]) for r in pattern.rels[::-1]],
        ),
    )


#: An ISO 8601 date-time written as a string (REQ-409).
_ISO_TIMESTAMP = re.compile(r"\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}(?:\.\d+)?")


def _with_uncut_column(query: "exp.Select | exp.Union") -> "exp.Select | exp.Union":
    """A union part with the cut column added as 0, to line up with a part that carries it."""
    if isinstance(query, exp.Union):
        query.set("this", _with_uncut_column(query.this))
        query.set("expression", _with_uncut_column(query.expression))
        return query
    return query.select(exp.alias_(exp.Literal.number(0), alias=CUT_COLUMN))


def _placeholders(query: exp.Expression) -> list[tuple[exp.Expression, int]]:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    """Each ``$N`` of ``query`` with its N. REQ-913: every ``$N`` the translator builds is a
    Parameter(this=Literal(N)) node."""
    return [
        (node, int(node.this.this))
        for node in query.find_all(exp.Parameter)
        if isinstance(node.this, exp.Literal) and not node.this.is_string
    ]


def _as_union_part(query: "exp.Select | exp.Union", alias: str) -> "exp.Select | exp.Union":
    """``query`` as one part of a UNION: its own ORDER BY, SKIP and LIMIT stand in a subquery, as
    SQL reads one written after UNION as the whole statement's."""
    if all(query.args.get(modifier) is None for modifier in ("order", "limit", "offset")):
        return query
    return _in_subquery(query, alias)


def _in_subquery(query: "exp.Select | exp.Union", alias: str) -> exp.Select:
    return exp.select(exp.Star()).from_(
        exp.alias_(exp.Subquery(this=query), alias=alias, table=True)
    )


def _each_row_once(union: "exp.Select | exp.Union") -> exp.Select:
    """The rows of a UNION that removes duplicates, each once: a SELECT DISTINCT, whose graph
    values are compared as every engine can (graph_rewriter._distinct_below_json). The cut column
    is made the same on every row: each part carries its own, and two rows that differ only in it
    are one row (REQ-2135)."""
    names = _answered_names(union)
    columns: list[exp.Expr] = []
    for name in names:
        if name.name == CUT_COLUMN:
            continue
        column = exp.column(name.copy(), table="_parts")
        # Each part has built its graph values.
        column.meta[ELEMENTS_BUILT] = True
        columns.append(column)
    if len(columns) < len(names):
        cut = exp.Window(this=exp.Max(this=exp.column(CUT_COLUMN, table="_parts", quoted=True)))
        columns.append(exp.alias_(cut, alias=CUT_COLUMN))
    return (
        exp.select(*columns)
        .distinct()
        .from_(exp.alias_(exp.Subquery(this=union), alias="_parts", table=True))
    )


def _one_level(parts: list[tuple[CypherAST, bool]]) -> list[tuple[CypherAST, bool]]:
    """A UNION's ``parts`` with those of each part that is a UNION itself (the parser holds the
    third part in the second) beside it, where duplicates are removed from them all."""
    flat: list[tuple[CypherAST, bool]] = []
    for ast, is_all in parts:
        if is_all or not ast.union_parts or ast.modifiers_of_whole:
            flat.append((ast, is_all))
            continue
        below = _one_level([(part, False) for part, _ in ast.union_parts])
        flat += [(replace(ast, union_parts=[]), False), *below]
    return flat


def _answered_names(query: exp.Expression) -> list[exp.Identifier]:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    """The name of each column ``query`` answers, as the SELECT that names it writes it."""
    return [name for name, _ in _answered_projections(query)]


def _answered_projections(query: exp.Expression) -> list[tuple[exp.Identifier, exp.Expr]]:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    """The name of each column ``query`` answers and its projection, as the SELECT that names it
    writes it: a part with modifiers of its own is a SELECT * over one that does
    (_as_union_part)."""
    while isinstance(query, (exp.Union, exp.Subquery)):
        query = query.this
    answered: list[tuple[exp.Identifier, exp.Expr]] = []
    for item in query.expressions:
        if isinstance(item, exp.Star):
            answered += _answered_projections(query.args["from_"].this)
        else:
            answered.append((_projected_name(item), item))
    return answered


#: What a returned node, relationship or path is.
_ELEMENTS = frozenset(
    {
        GraphVarKind.NODE,
        GraphVarKind.EDGE,
        GraphVarKind.PATH,
        GraphVarKind.PASSTHROUGH,
        GraphVarKind.ELEMENT,
    }
)


def _merge_kinds(held: dict[str, GraphVarKind], part: dict[str, GraphVarKind]) -> None:
    """Add to ``held``, the kinds of a UNION's columns so far, those of its next ``part``: a column
    of nodes in one and relationships in another holds either (PASSTHROUGH), one of paths and
    another kind an ELEMENT; each value is what its JSON says."""
    names = {name.lower(): name for name in held}
    for name, kind in part.items():
        name = names.get(name.lower(), name)
        before = held.get(name, kind)
        both = {before, kind}
        if len(both) == 1 or not both <= _ELEMENTS:
            held[name] = kind
        elif both <= _ELEMENTS - {GraphVarKind.PATH, GraphVarKind.ELEMENT}:
            held[name] = GraphVarKind.PASSTHROUGH
        else:
            held[name] = GraphVarKind.ELEMENT


def _timestamp_literal(node: exp.Expression) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    """REQ-409: a WHERE's ISO 8601 date-time string is the timestamp it writes, so it compares with
    a timestamp column on every engine (Trino refuses a varchar there)."""
    if isinstance(node, exp.Literal) and node.is_string and _ISO_TIMESTAMP.fullmatch(node.this):
        return exp.Cast(this=node, to=exp.DataType.build("TIMESTAMP"))
    return node


#: A segment's WHEREs: the MATCHes' (filtering the rows) and each OPTIONAL MATCH's own, with the
#: variables it introduces and the places of its patterns among the segment's (_steps_where).
_StageWheres = tuple["WhereClause | None", list[tuple[set[str], "WhereClause | None", range]]]


#: A column each reading of a statement adds to its select list for an ORDER BY's key
#: (_order_across_readings), by the key's place.
_KEY_PREFIX = "__key"


def _projected_name(item: "exp.Expr") -> exp.Identifier:
    """The name of a select list's ``item``, as the select writes it. A node's star (``n.*``) is
    the node, named by its variable (graph_rewriter)."""
    if isinstance(item, exp.Alias):
        return item.args["alias"]
    assert isinstance(item, exp.Column), "a RETURN item is named or a column"
    return exp.to_identifier(item.table) if isinstance(item.this, exp.Star) else item.this


#: The one row a statement that opens with an OPTIONAL MATCH starts from (_optional_start).
_OPTIONAL_START = "_optional_start"


def _optional_start(
    from_clause: "exp.Expression",  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    joins: list[dict],
    matches: list[MatchClause],
    carried: str | None,
    lateral_bound: set[str],
) -> "tuple[exp.Expression, list[dict]]":  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    """A statement that opens with an OPTIONAL MATCH answers one row, its variables null, where
    the pattern matches nothing (REQ-345): it starts from one row and the pattern is joined to it as
    any OPTIONAL MATCH is, so its WHERE conditions the match (_fold_where_into_optional_joins) and
    it matches whole or not at all (_optional_step_matches_whole). After a WITH, the rows the WITH
    carries are where it starts; in a CALL body, the outer row its imported variables are bound to
    (``lateral_bound``)."""
    if lateral_bound or not matches or not matches[0].optional:
        return from_clause, joins
    if carried is not None:
        read = {
            t.name
            for part in [from_clause, *(j["table"] for j in joins)]
            for t in part.find_all(exp.Table)
            if not t.db
        }
        if carried in read:
            return from_clause, joins  # its pattern goes on from the carried rows already
        # The rows the WITH carries are where it starts: the pattern is joined to each, so a row
        # it matches nothing for is kept, its variables null.
        start = exp.Table(this=exp.Identifier(this=carried))
        return start, [{"table": from_clause, "on": exp.true(), "join_type": "LEFT"}, *joins]
    one = exp.Subquery(
        this=exp.select(exp.alias_(exp.Literal.number(1), "_one")),
        alias=exp.TableAlias(this=exp.to_identifier(_OPTIONAL_START)),
    )
    return one, [{"table": from_clause, "on": exp.true(), "join_type": "LEFT"}, *joins]


def _and(
    left: "exp.Expression | None",  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    right: "exp.Expression | None",  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
) -> "exp.Expression | None":  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    if left is None:
        return right
    if right is None:
        return left
    return exp.And(this=left, expression=right)


def _is_node_alone(clause: MatchClause) -> bool:
    """Whether ``clause``'s pattern is one named node and no relationship."""
    pattern = clause.pattern
    return isinstance(pattern, PathPattern) and not pattern.rels and bool(pattern.nodes[0].variable)


def _steps_where(
    steps: list,
    carried: set[str],
) -> _StageWheres:
    """A segment's MATCH steps' WHEREs, each its own clause's, as openCypher scopes it (REQ-345).
    A WHERE after a MATCH filters the rows: those WHEREs ANDed, none dropped for another, returned
    first. A WHERE after an OPTIONAL MATCH is that match's condition and never removes a row,
    whatever it names: returned with the variables the OPTIONAL MATCH introduces, whose join it
    conditions (_fold_where_into_optional_joins). Every OPTIONAL MATCH is returned, with its WHERE
    or None and the places of its patterns among the segment's: its pattern -- every
    comma-separated part of it -- matches whole or not at all (_optional_step_matches_whole). One
    of nodes the statement holds already (``carried``: those a WITH carries) binds nothing whether
    its WHERE holds or not, so its WHERE is left out."""
    required: list[CypherExpr] = []
    optional: list[tuple[set[str], WhereClause | None, range]] = []
    seen: set[str] = set(carried)
    read = 0
    for step in steps:
        new: set[str] = set()
        clauses = range(read, read + len(step.matches))
        read = clauses.stop
        for m in step.matches:
            mine = _clause_vars(m)
            new |= mine - seen
            seen |= mine
        if step.matches and step.matches[-1].optional:
            binds = new or any(not _is_node_alone(m) for m in step.matches)
            optional.append((new, step.where if binds else None, clauses))
        elif step.where is not None:
            required.append(step.where.expression)
    if not required:
        return None, optional
    if len(required) == 1:
        return WhereClause(required[0]), optional
    joined: CypherExpr = Paren(required[0])
    for w in required[1:]:
        joined = Binary("AND", joined, Paren(w))
    return WhereClause(joined), optional


def _statement_exprs(ast: CypherAST) -> list[CypherExpr]:
    """The expressions of ``ast``'s WHEREs, WITHs and RETURN, and of each statement embedded in
    one of them, in the order written."""
    from provisa.gql.expr_ast import SubqueryExpr, walk

    exprs: list[CypherExpr] = []
    for step in ast.pipeline:
        if isinstance(step, MatchStep) and step.where:
            exprs.append(step.where.expression)
        elif isinstance(step, WithClause):
            exprs.extend(i.expression for i in step.items)
            exprs.extend(o.expression for o in step.order_by)
            if step.where:
                exprs.append(step.where.expression)
    if ast.return_clause:
        exprs.extend(i.expression for i in ast.return_clause.items)
    exprs.extend(o.expression for o in ast.order_by)
    embedded = [
        node.body for expr in exprs for node in walk(expr) if isinstance(node, SubqueryExpr)
    ]
    for body in embedded:
        exprs.extend(_statement_exprs(body))
    return exprs


def _held_whole(expr: Any, var: str) -> bool:
    """Whether ``expr`` (a WITH's or RETURN's item) is ``var`` bare, or a list or map literal
    holding it as one of its elements ([a, 1], {key: a}), at any depth."""
    if isinstance(expr, Variable):
        return expr.name == var
    if isinstance(expr, ListLiteral):
        return any(_held_whole(i, var) for i in expr.items)
    if isinstance(expr, MapLiteral):
        return any(_held_whole(v, var) for _, v in expr.entries)
    return False


class _Translator(  # REQ-345, REQ-347, REQ-348, REQ-349, REQ-350, REQ-351, REQ-352, REQ-353, REQ-394, REQ-409
    PathExprMixin,
    TermsMixin,
    PathFunctionsMixin,
    SessionWalkMixin,
    SelectBuilderMixin,
    CorrelatedCallMixin,
    GroupByMixin,
    _RelJoinMixin,
    _EveryRelMixin,
    _UnionMixin,
    ReadingsMixin,
):
    def __init__(
        self,
        ast: CypherAST,
        label_map: CypherLabelMap,
        params: dict[str, Any],
    ) -> None:
        self._ast = ast
        self._lm = label_map
        # Whether each node, relationship and path returned has one JSON form, however the pattern
        # reads it (by its label, or as one of several): the parts of a UNION that removes
        # duplicates are compared by it.
        self._one_shape = False
        self._params = params
        # variable_name → (alias, NodeMapping | None)
        self._var_table: dict[str, tuple[str, NodeMapping | None]] = {}
        # graph vars in the RETURN clause
        self._graph_vars: dict[str, GraphVarKind] = {}
        self._param_order: list[str] = []
        self._param_seen: set[str] = set()
        self._cte_sources: set[str] = set()
        # var → domain_name for nodes resolved via a domain label only
        self._domain_nodes: dict[str, str] = {}
        # Each variable in scope that is a node of a union of labels' rows (_build_domain_union),
        # under the name it now has, with its union's columns (__label, __id, __node and the
        # properties read of it): read where a MATCH draws it, or from a WITH carrying them.
        self._union_columns: dict[str, list[str]] = {}
        #: A node drawn from a union of types -> the types of its arms, in the union's order.
        self._union_arms: dict[str, list[NodeMapping]] = {}
        #: Such a node a hop goes on from -> the one type this reading of the stage reads it as
        #: (_every_rel_hop).
        self._union_types: dict[str, NodeMapping] = {}
        # Which of its candidates (_choose) each hop of several is read by here, in the order the
        # stage reads them; the first of each where none is named. And how many each has.
        self._choice: tuple[int, ...] = ()
        self._choice_sizes: list[int] = []
        # The place of the pattern being read among the stage's, by such a place the names its
        # joins are read under, and those of an OPTIONAL MATCH: each choice it made, and where
        # the reading matched it (_optional_step).
        self._clause = 0
        # The place of the pattern whose first table is a CALL body's FROM, tied to its outer row.
        self._clause_from_outer: int | None = None
        self._clause_aliases: dict[int, set[str]] = {}
        self._optional_picks: dict[int, list[tuple[int, exp.Expression]]] = {}  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        # Whether the WITH being read carries each node as its own row (WithClause.nodes_apart).
        self._nodes_apart = False
        # #293: each node a WITH carries beside another node, by its variable: (the WITH's CTE,
        # the node's columns). Its columns are carried as "<var>.<column>", and a segment after
        # the WITH reads the node as its own row of them (_expose_split_nodes).
        self._split_carried: dict[str, tuple[str, list[str]]] = {}
        # The required WHERE of the MATCH steps being read, whose conditions on a walk's start
        # alone also narrow the rows the walk starts from (PathFunctionsMixin._seed_filter).
        self._stage_where: WhereClause | None = None
        # WITH RECURSIVE CTEs for self-referential variable-length paths
        self._recursive_ctes: list[tuple[str, exp.Expression]] = []  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        # Set by PathFunctionsMixin when a recursive shortestPath is emitted
        self._shortestpath_hops_col: exp.Expression | None = None  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        self._shortestpath_is_all: bool = False
        # REQ-2135: the variables a triple binds → the column holding each one's RDF term
        self._term_vars: dict[str, exp.Expression] = {}  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        # The columns the statement answers, where its readings carry ORDER BY keys beside them
        # (_order_across_readings).
        self._answered: list[exp.Identifier] | None = None
        # REQ-2135: one check per path bounded by the depth limit, true when it was cut there
        self._cut_checks: list[exp.Expression] = []  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        # Counter for unique UNNEST alias names across the translation
        self._unwind_count: int = 0
        # UNWIND variables whose source array contains MAP elements (e.g. collect({...}))
        self._map_unwind_vars: set[str] = set()
        # A variable that is a map an UNWIND gives, or the client -> each key's type, where every
        # map gives that key a value of one type (a key's value is otherwise read as its text).
        self._map_key_types: dict[str, dict[str, given_maps.MapKey]] = {}
        # A list of maps a WITH collects -> its maps' keys, as an UNWIND of it reads them.
        self._map_array_types: dict[str, dict[str, given_maps.MapKey]] = {}
        # Variables whose value is a MAP array (from collect({...}) or similar)
        self._map_array_vars: set[str] = set()
        #: Each variable bound to a list of graph elements (_element_list_kind): collect(n) of a
        #: node, relationship or path, or a session walk's nodes or relationships; their JSON
        #: values, which the answer decodes.
        self._element_list_vars: dict[str, str] = {}
        #: Each variable a WITH bound to one item of such a list (WITH nodes[i] AS n1): its kind,
        #: its value that item's JSON, which the answer decodes.
        self._element_vars: dict[str, str] = {}
        #: The node types a list of collected nodes draws from, by its variable (union_type).
        self._element_list_labels: dict[str, list[str]] = {}
        # Each UNWIND's UNNEST alias (``UNNEST(a) AS _uw0(x)``): its variable is that alias's column
        self._unwind_aliases: set[str] = set()
        # A map literal a WITH carries -> its keys, each carried as a column of its own, "m.key",
        # which m.key reads (#287)
        self._map_vars: dict[str, dict[str, int]] = {}
        # The columns a WITH carries a map literal's key in whose value is itself a map literal
        # ({name: {name2: 'baz'}}): a key of it is read from its JSON-encoded values.
        self._map_key_maps: set[str] = set()
        # REQ-2173: a variable a WITH or UNWIND binds to a temporal value -> its kind (temporal.py)
        self._temporal_kinds: dict[str, str] = {}
        # REQ-2173: a variable bound to a time or date time a query names a zone for -> the zone
        self._temporal_zones: dict[str, str] = {}
        # A variable a WITH or UNWIND binds to a string (size() of it counts its characters)
        self._text_vars: set[str] = set()
        # A variable a WITH or UNWIND binds to a list (+ appends to it)
        self._list_vars: set[str] = set()
        # A variable a WITH binds to a list of values of several types (each item its JSON), and
        # one an UNWIND or WITH binds to an item of one (its JSON): the answer decodes them.
        self._json_list_vars: set[str] = set()
        # Variables bound to a list of lists of several types (collect() of one): an UNWIND of
        # one binds a list of several types.
        self._json_list_lists: set[str] = set()
        self._json_value_vars: set[str] = set()
        # A variable a WITH binds to null (WITH null AS m): m[k] is null.
        self._null_vars: set[str] = set()
        # A variable an UNWIND binds to each item of a list of nulls, or of none, the client gives:
        # null, of no type (expr_context.resolve_variable).
        self._nothing_vars: set[str] = set()
        # A variable a WITH binds to a parameter (WITH $expr AS expr) -> the parameter's name.
        self._param_vars: dict[str, str] = {}
        # A WITH stage's CTE -> its ORDER BY, where that orders by columns the stage projects:
        # a collect() over its rows collects in that order (_order_collects).
        self._stage_orders: dict[str, list[tuple[str, bool, bool]] | None] = {}
        # REQ-2173: a $param a client gives a temporal value -> its kind, and the zone it names
        self._param_kinds: dict[str, str] = {}
        self._param_zones: dict[str, str] = {}
        for _name, _value in params.items():
            _kind = temporal.value_kind(_value)
            if _kind is not None:
                self._param_kinds[temporal.parameter_key(_name)] = _kind
                _zone = temporal.value_zone(_value)
                if _zone is not None:
                    self._param_zones[temporal.parameter_key(_name)] = _zone
        # path_var → (src_var, tgt_var, is_recursive) for RETURN p support
        self._path_vars: dict[str, tuple[str, str, bool]] = {}
        # A path a WITH carries on: one column of its CTE, its path object (WITH p)
        self._carried_paths: set[str] = set()
        # An embedded statement's names for the outer nodes it matches (expr_context), and each
        # one's identity in the outer statement it is tied to
        self._drawn_vars: set[str] = set()
        # The comprehensions read one row per item so far (expr_context.resolve_element_rows)
        self._element_row_count = 0
        self._outer_identities: dict[str, exp.Expression] = {}  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        # REQ-348: a walk's path variable -> its start's and end's identities (path_walk, path_functions)
        self._walk_paths: dict[str, tuple[exp.Expression, exp.Expression]] = {}  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        # REQ-751: a session walk's path or relationship variable -> the walk's trail, its nodes'
        # and its relationships' lists (path_walk)
        self._walk_trails: dict[str, tuple[exp.Expression, exp.Expression]] = {}  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        # REQ-348: the node unions that name each node's graph identity (translator_union)
        self._graph_id_unions: set[str] = set()
        # REQ-2176: each union holding a graph session's nodes that names every label of its
        # node (``__labels``), read by labels().
        self._labels_unions: set[str] = set()
        # path_var → (step_nodes, step_edges) for flat-JOIN paths
        self._path_steps: dict[str, tuple[list, list]] = {}
        # vars from outer scope bound via CALL { WITH x ... } — skip as FROM source
        self._lateral_bound: set[str] = set()
        # ON conditions from lateral-bound first-node relationships → added as WHERE
        self._lateral_conditions: list[exp.Expression] = []  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        # CALL subquery return variable → lateral alias (e.g. "d_list" → "_call0")
        self._call_var_to_lateral: dict[str, str] = {}
        # relationship variable → resolved rel_type string (for type(r) resolution)
        self._rel_var_types: dict[str, str] = {}
        # A single-hop alternation's relationship variable -> the type its row names (a CASE on
        # the junction's type column), and each alternation's discriminator value -> type.
        self._rel_var_type_exprs: dict[str, exp.Expression] = {}  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        self._alternation_types: dict[int, dict[str, str]] = {}
        # relationship variable → (src_alias, src_nm, tgt_alias, tgt_nm, is_reversed)
        self._rel_var_endpoints: dict[str, tuple[str, "NodeMapping", str, "NodeMapping", bool]] = {}
        self._optional_rel_vars: set[str] = set()
        self._rel_var_matched: dict[str, exp.Expression] = {}  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        # REQ-348: a relationship one outer join matched either way → where it matched forward,
        # and backward.
        self._rel_var_forward_when: dict[str, EitherWay] = {}
        self._rel_step_either_way: dict[int, EitherWay] = {}
        # REQ-348: a path's step edges, each where it matched forward and backward, or None.
        self._path_step_either_way: dict[str, list[EitherWay | None]] = {}
        # A path an OPTIONAL MATCH names: null where it matched nothing.
        self._optional_paths: set[str] = set()
        self._held_end_conditions: list[exp.Expression] = []  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        # REQ-1586: relationship variable → (junction alias, JunctionMapping) for a junction-backed
        # edge. This is what makes the junction row's columns reachable as the relationship's
        # attributes — in RETURN r, in r.attr expressions, and in a WHERE on r.attr.
        self._rel_var_via: dict[str, tuple[str, "JunctionMapping"]] = {}
        # id(RelPattern) → (rel_type, src_alias, src_nm, tgt_alias, tgt_nm, is_reversed) for
        # every resolved rel step, including anonymous/unnamed ones, so flat-JOIN path
        # building can reconstruct full {nodes, edges} even when endpoints have no variable.
        self._rel_step_endpoints: dict[int, tuple] = {}
        # The name of each hop with no variable (_hop_name) → the hop.
        self._hop_names: dict[str, RelPattern] = {}
        # REQ-1586: (id(NodePattern), table) -> alias for a node with no variable. An anonymous endpoint
        # aliases to its table name, so a self-referencing pattern -- ()-[:KIND_OF]->() over one
        # table, which is what a junction edge between two rows of the same entity is -- would
        # otherwise give both ends the same alias and emit an ambiguous self-join.
        self._anon_node_aliases: dict[tuple[int, str], str] = {}
        # vars that are pre-built JSON from an all-rels union subquery
        self._passthrough_vars: set[str] = set()
        # relationship variables whose value is JSON_OBJECT({id,type,startNode,endNode})
        self._all_rels_rel_vars: set[str] = set()
        #: Those of them an UNWIND gave, on through each WITH: a value of its own, made by the
        #: statement (REQ-2168) or not, whose properties no registered type says.
        self._value_rels: set[str] = set()
        # node variables whose value is JSON_OBJECT({id,label,tableLabel,properties:{...}})
        self._all_rels_node_vars: set[str] = set()
        # What this statement names its unions of every relationship by: a statement read inside
        # another takes a name of its own (_embedded_rels_name), as SQL reads a qualifier of the
        # nearest relation of that name (REQ-347).
        self._all_rels_name = "_all_rels"
        # alias of the all-rels union subquery (when built)
        self._all_rels_alias: str | None = None
        # A union column -> the subquery, or the WITH, that gives it: a statement may read several
        # unions of every relationship (translator_every_rel).
        self._all_rels_var_alias: dict[str, str] = {}
        # The labels each end of a read of every relationship may be, and its relationships
        # (translator_union._build_all_rels_union).
        self._all_rels_ends: dict[str, list[str]] = {}
        # An end whose value holds its ``_id`` -> the property that is, by arm; None where it is
        # an identity (translator_union._key_of).
        self._keyed_ends: dict[str, set[str | None]] = {}
        self._all_rels_mappings: list = []
        # column names in the all-rels subquery for src node, rel, tgt node JSON objects
        self._all_rels_src_col: str | None = None
        self._all_rels_rel_col: str | None = None
        self._all_rels_tgt_col: str | None = None
        # varlen rel variable → outer path variable (e.g. c from [c*..5] → r from MATCH r = ...)
        self._varlen_rel_vars: dict[str, str] = {}

    def _with_rows(
        self,
        match_steps: list,
        unwinds: list,
        with_clause: WithClause,
        carried: str | None,
    ) -> StageRows:
        """The rows a WITH segment reads, and what the WITH selects of them.

        ``carried``: the CTE of the WITH before it, whose rows this segment goes on from.
        """
        all_matches = [
            _from_carried(m, self._cte_sources) for step in match_steps for m in step.matches
        ]
        stage_where = _steps_where(match_steps, self._cte_sources)
        self._held_end_conditions = []
        if all_matches:
            self._stage_where = stage_where[0]
            from_clause, joins = self._build_from_joins(all_matches)
            self._stage_where = None
            from_clause, joins = _optional_start(
                from_clause, list(joins), all_matches, carried, self._lateral_bound
            )
            joins = self._beside_carried_rows(from_clause, list(joins), carried)
            if unwinds:
                _, uw_joins = self._build_unwind_joins(unwinds, has_from=True)
                joins.extend(uw_joins)
        elif carried is not None:
            # A WITH right after a WITH goes on from the rows that WITH carries (#288).
            from_clause = exp.Table(this=exp.Identifier(this=carried))
            joins = []
            if unwinds:
                _, uw_joins = self._build_unwind_joins(unwinds, has_from=True)
                joins.extend(uw_joins)
        elif unwinds:
            from_clause, joins = self._build_unwind_joins(unwinds, has_from=False)
            assert from_clause is not None
        else:
            # A WITH that reads no pattern (WITH 1 AS x): one row, read from no table.
            from_clause, joins = None, []
        if from_clause is not None:
            from_clause, joins = self._expose_split_nodes(from_clause, joins)

        select_exprs = self._build_with_select_items(with_clause.items)
        if carried is not None and not all_matches:
            _order_collects(select_exprs, carried, self._stage_orders.get(carried))
        where_expr, joins, optionals = self._apply_where_and_fold(stage_where, joins)
        return StageRows(from_clause, joins, where_expr, [select_exprs], [], optionals)

    def _with_query(self, with_clause: WithClause, rows: StageRows) -> exp.Select:
        """A WITH segment's query over the ``rows`` it reads."""
        select_exprs, where_expr = rows.selects[0], rows.where
        before_with = _reads_before_with(with_clause)
        aggregates = any(_has_aggregate(i.expression) for i in with_clause.items)
        filters_read_rows = bool(before_with) and not aggregates
        if filters_read_rows:
            assert with_clause.where is not None
            if with_clause.skip is not None or with_clause.limit is not None:
                # Its WHERE keeps rows after the SKIP/LIMIT picks them, and reads variables only
                # the rows before them hold.
                raise CypherTranslateError(
                    "A WITH with SKIP or LIMIT whose WHERE reads a variable the WITH does not "
                    f"carry ({', '.join(sorted(before_with))}) is not supported; carry it"
                )
            # The WHERE reads the variables before the WITH, so it filters the rows the WITH
            # reads, a name the WITH gives read as its value. DISTINCT and ORDER BY then act on
            # the rows it keeps.
            given = {
                i.alias: i.expression
                for i in with_clause.items
                if i.alias
                and not (isinstance(i.expression, Variable) and i.expression.name == i.alias)
            }
            read_rows = WhereClause(expression=_inlined(with_clause.where.expression, given))
            where_expr = _and(where_expr, self._lower_where(read_rows))

        stage_query = exp.select(*select_exprs)
        if rows.from_clause is not None:
            stage_query = stage_query.from_(rows.from_clause)
        for join in rows.joins:
            stage_query = stage_query.join(
                join["table"], on=join["on"], join_type=join["join_type"]
            )
        if where_expr:
            stage_query = stage_query.where(where_expr)
        for cond in [*self._lateral_conditions, *self._held_end_conditions]:
            stage_query = stage_query.where(cond)
        # They are the pattern's, which this stage has read.
        self._lateral_conditions, self._held_end_conditions = [], []
        if with_clause.distinct:
            stage_query = stage_query.distinct()
        with_group_exprs = self._build_group_by_for_with(with_clause.items)
        if with_group_exprs:
            stage_query = stage_query.group_by(*with_group_exprs)
        # The WITH's ORDER BY, SKIP and LIMIT pick the rows it carries on, before its WHERE.
        # Each key that orders nothing (a property no row has, null) is dropped: none may be left.
        with_orders = (
            self._build_order_by(with_clause.order_by, with_clause.items)
            if with_clause.order_by
            else []
        )
        if with_orders:
            stage_query = stage_query.order_by(*with_orders)
        if with_clause.limit is not None:
            stage_query = stage_query.limit(self._row_count(with_clause.limit, "LIMIT"))
        if with_clause.skip is not None:
            stage_query = stage_query.offset(self._row_count(with_clause.skip, "SKIP"))
        if with_clause.where is not None and not filters_read_rows:
            # The WITH's WHERE reads what the WITH carries, which here is the wrapped stage.
            before = (
                self._var_table,
                self._cte_sources,
                self._split_carried,
                self._union_columns,
            )
            # What each name is before the WITH, which reading it from the wrapped stage changes in
            # place: a node or relationship carried under another name is still found under its own.
            named = {
                held: getattr(self, held).copy()
                for held in (
                    "_all_rels_node_vars",
                    "_all_rels_rel_vars",
                    "_rel_var_types",
                    "_rel_var_endpoints",
                    "_rel_var_forward_when",
                    "_path_vars",
                    "_path_step_either_way",
                    "_optional_paths",
                )
            }
            self._update_var_table_for_with(with_clause.items, "_inner")
            with_where_expr = self._build_where(with_clause.where)
            exposed = self._split_node_joins()
            (
                self._var_table,
                self._cte_sources,
                self._split_carried,
                self._union_columns,
            ) = before
            for held, value in named.items():
                setattr(self, held, value)
            if with_where_expr:
                # The stage's own columns: a carried node read beside them adds its own (#293).
                star = (
                    exp.Column(this=exp.Star(), table=exp.to_identifier("_inner"))
                    if exposed
                    else exp.Star()
                )
                wrapper = exp.select(star)
                wrapper = wrapper.from_(
                    exp.alias_(exp.Subquery(this=stage_query), alias="_inner", table=True)
                )
                for join in exposed:
                    wrapper = wrapper.join(join["table"], join_type=join["join_type"])
                stage_query = wrapper.where(with_where_expr)

        return stage_query

    def _split_node_joins(self) -> list[dict]:
        """Each node a WITH carries beside another, read from its row of the WITH's CTE as a table
        of its own columns under its own name (#293)."""
        joins = []
        for key, (cte, cols) in self._split_carried.items():
            row = exp.select(
                *(
                    exp.alias_(exp.column(f"{key}.{c}", table=cte, quoted=True), c, quoted=True)
                    for c in cols
                )
            )
            table = exp.alias_(
                exp.Lateral(outer=False, view=False, this=exp.Subquery(this=row)), alias=key
            )
            joins.append({"table": table, "on": None, "join_type": "CROSS"})
        return joins

    def _expose_split_nodes(
        self,
        from_clause: exp.Expression,  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        joins: list[dict],
    ) -> tuple[exp.Expression, list[dict]]:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        """The segment's FROM with the carried nodes read from their WITH's rows (#293): a pattern
        starting at one goes on from that WITH's CTE, and each such node is joined, per row, right
        after it, before any join that reads it."""
        if not self._split_carried:
            return from_clause, joins
        (cte,) = {c for c, _ in self._split_carried.values()}
        exposed = self._split_node_joins()
        # The CTE is read once, first: a join of it _beside_carried_rows set after is dropped.
        rest = [
            j for j in joins if not (isinstance(j["table"], exp.Table) and j["table"].name == cte)
        ]
        if isinstance(from_clause, exp.Table) and from_clause.name in (cte, *self._split_carried):
            return exp.Table(this=exp.Identifier(this=cte)), [*exposed, *rest]
        carried = {
            "table": exp.Table(this=exp.Identifier(this=cte)),
            "on": None,
            "join_type": "CROSS",
        }
        return from_clause, [carried, *exposed, *rest]

    @staticmethod
    def _beside_carried_rows(
        from_clause: exp.Expression,  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        joins: list[dict],
        carried: str | None,
    ) -> list[dict]:
        """A MATCH after a WITH goes on from the rows the WITH carries (#147): where its own
        patterns do not read them, they are set beside its rows as a second MATCH's are, for the
        WHERE to relate."""
        if carried is None:
            return joins
        read = {
            t.name
            for part in [from_clause, *(j["table"] for j in joins)]
            for t in part.find_all(exp.Table)
            if not t.db
        }
        if carried in read:
            return joins
        table = exp.Table(this=exp.Identifier(this=carried))
        beside = {"table": table, "on": None, "join_type": "CROSS"}
        # Set before the first join whose condition reads its rows ((x:X), (a)-->(b) with a
        # carried), which an engine binds only once they are joined.
        first = next(
            (
                n
                for n, j in enumerate(joins)
                if j.get("on") is not None
                and any(c.table == carried for c in j["on"].find_all(exp.Column))
            ),
            len(joins),
        )
        return [*joins[:first], beside, *joins[first:]]

    def _read_parts(self, parts: CypherAST) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        """REQ-2135: the rows of ``parts`` as this statement's FROM, each of its columns a variable
        of the statement."""
        sql, params, graph_vars = cypher_to_sql(parts, self._lm, self._params)
        for p in params:
            if p not in self._param_seen:
                self._param_order.append(p)
                self._param_seen.add(p)
        assert parts.return_clause is not None
        for item in parts.return_clause.items:
            assert item.alias is not None
            self._term_vars[item.alias] = exp.column(item.alias, table="_parts")
        if self._ast.construct is not None and CUT_COLUMN in graph_vars:
            # A CONSTRUCT's solutions carry whether a path of theirs was cut at the depth limit.
            self._cut_checks.append(
                exp.EQ(
                    this=exp.column(CUT_COLUMN, table="_parts"), expression=exp.Literal.number(1)
                )
            )
        return cast(exp.Expression, exp.alias_(exp.Subquery(this=sql), alias="_parts", table=True))  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__

    def _build_final_from(
        self,
        final_match_steps: list,
        final_unwinds: list,
        cte_defs: list[tuple[str, exp.Expression]],  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    ) -> tuple[exp.Expression | None, list[dict], list[MatchClause], "_StageWheres"]:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        """Build FROM/joins for the final segment.

        Returns (from_clause, joins, all_matches, its WHEREs as _steps_where gives them).
        """
        if self._ast.parts is not None:
            return (
                self._read_parts(self._ast.parts),
                [],
                [],
                _steps_where(final_match_steps, self._cte_sources),
            )
        all_matches = [
            _from_carried(m, self._cte_sources) for step in final_match_steps for m in step.matches
        ]
        stage_where = _steps_where(final_match_steps, self._cte_sources)

        if not all_matches and not final_unwinds and cte_defs:
            last_cte_name = cte_defs[-1][0]
            from_clause: exp.Expression = exp.Table(this=exp.Identifier(this=last_cte_name))  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
            joins: list[dict] = []
        elif not all_matches and final_unwinds:
            if cte_defs:
                last_cte_name = cte_defs[-1][0]
                from_clause = exp.Table(this=exp.Identifier(this=last_cte_name))
                _, uw_joins = self._build_unwind_joins(final_unwinds, has_from=True)
                joins = list(uw_joins)
            else:
                uw_from, uw_joins = self._build_unwind_joins(final_unwinds, has_from=False)
                assert uw_from is not None
                from_clause = uw_from
                joins = list(uw_joins)
        elif all_matches:
            self._stage_where = stage_where[0]
            from_clause, joins = self._build_from_joins(all_matches)
            self._stage_where = None
            carried = cte_defs[-1][0] if cte_defs else None
            from_clause, joins = _optional_start(
                from_clause, list(joins), all_matches, carried, self._lateral_bound
            )
            joins = self._beside_carried_rows(from_clause, list(joins), carried)
            if final_unwinds:
                _, uw_joins = self._build_unwind_joins(final_unwinds, has_from=True)
                joins = list(joins) + uw_joins
        else:
            # A statement that reads no pattern (RETURN 1 + 1): one row, read from no table.
            return None, [], [], stage_where

        from_clause, joins = self._expose_split_nodes(from_clause, joins)
        return from_clause, joins, all_matches, stage_where

    def _step_aliases(self, step_vars: set[str]) -> set[str]:
        """The aliases of the joins an OPTIONAL MATCH introducing ``step_vars`` reads: its
        variables', and each derived table of a hop read from a union of relationships
        (translator_every_rel) carrying one of them."""
        held = getattr(self, "_all_rels_var_alias", {})
        return set(step_vars) | {alias for col, alias in held.items() if col in step_vars}

    def _apply_where_and_fold(
        self,
        stage_where: "_StageWheres",
        joins: list[dict],
    ) -> tuple["exp.Expression | None", list[dict], list[OptionalStep]]:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        """Build the WHERE of the MATCHes and fold each OPTIONAL MATCH's own WHERE into its join.
        Returned with them: each OPTIONAL MATCH over a hop several relationships serve."""
        required, optional_wheres = stage_where
        where_expr = self._build_where(required)
        picked: list[tuple[range, set[str]]] = []
        for step_vars, owned, clauses in optional_wheres:
            # Every join of it, named by the pattern or not (a junction's, an unnamed node's).
            step_vars = self._step_aliases(step_vars)
            step_vars |= {a for c in clauses for a in self._clause_aliases[c]}
            if any(c in self._optional_picks for c in clauses):
                picked.append((clauses, step_vars))
            joins = _optional_step_holds_earlier(joins, step_vars)
            if owned is not None:
                joins, kept = _fold_where_into_optional_joins(
                    self._lower_where(owned), step_vars, joins
                )
                where_expr = _and(where_expr, kept)
            joins = _optional_step_matches_whole(joins, step_vars)
        return where_expr, joins, [self._optional_step(*of, joins) for of in picked]

    def _build_main_query(
        self,
        from_clause: "exp.Expression | None",  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        joins: list[dict],
        where_expr: "exp.Expression | None",  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        select_exprs: list["exp.Expr"],
    ) -> "exp.Select":
        """Assemble the main SELECT query from components. ``from_clause`` is None for a statement
        that reads no pattern: a SELECT with no FROM."""
        query = exp.select(*select_exprs)
        if from_clause is not None:
            query = query.from_(from_clause)
        if self._ast.return_clause and self._ast.return_clause.distinct:
            query = query.distinct()
        for join in joins:
            query = query.join(join["table"], on=join["on"], join_type=join["join_type"])
        if where_expr:
            query = query.where(where_expr)
        for lat_cond in self._lateral_conditions:
            query = query.where(lat_cond)
        for held in self._held_end_conditions:
            query = query.where(held)
        group_exprs = (
            self._build_group_by(self._ast.return_clause) if self._ast.return_clause else []
        )
        if group_exprs:
            query = query.group_by(*group_exprs)
        if self._ast.return_clause and self._ast.return_clause.having is not None:
            query = query.having(self._parse_expr(self._ast.return_clause.having))
        return query

    def _construct_union(
        self,
        from_clause: "exp.Expression | None",  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        joins: list[dict],
        where_expr: "exp.Expression | None",  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        selects: list[list["exp.Expr"]],
    ) -> "exp.Select | exp.Union":
        """REQ-2135: a CONSTRUCT's triples, one select per template triple, put together with
        UNION ALL: the graph is a set, and its writer keeps each triple once."""
        if self._ast.parts is not None and len(selects) > 1:
            return self._construct_of_solutions(from_clause, selects)
        result: exp.Select | exp.Union | None = None
        for select_exprs in selects:
            query: exp.Select | exp.Union = self._build_main_query(
                from_clause.copy() if from_clause is not None else None,
                [{**j, "table": j["table"].copy(), "on": j["on"].copy()} for j in joins],
                where_expr.copy() if where_expr is not None else None,
                select_exprs,
            )
            result = (
                query
                if result is None
                else exp.Union(this=result, expression=query, distinct=False)
            )
        assert result is not None
        return result

    @staticmethod
    def _construct_of_solutions(
        from_clause: "exp.Expression | None",  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        selects: list[list["exp.Expr"]],
    ) -> "exp.Select":
        """A CONSTRUCT's triples over the solutions its ORDER BY, LIMIT and OFFSET choose
        (``from_clause``, _read_parts): each solution beside each template triple's number. The
        solutions are read once: read again per triple, an engine may choose others where the
        ORDER BY leaves a tie or there is none."""
        assert from_clause is not None
        number = exp.column("n", table="_triple")
        numbers: exp.Select | exp.Union = exp.select(exp.alias_(exp.Literal.number(0), "n"))
        for n in range(1, len(selects)):
            numbers = exp.Union(
                this=numbers,
                expression=exp.select(exp.alias_(exp.Literal.number(n), "n")),
                distinct=False,
            )
        columns = [
            exp.alias_(
                exp.Case(
                    ifs=[
                        exp.If(
                            this=exp.EQ(this=number.copy(), expression=exp.Literal.number(n)),
                            true=of_triple.this,
                        )
                        for n, of_triple in enumerate(column)
                    ]
                ),
                alias=column[0].alias,
            )
            for column in zip(*selects, strict=True)
        ]
        return (
            exp.select(*columns)
            .from_(from_clause)
            .join(
                exp.alias_(exp.Subquery(this=numbers), alias="_triple", table=True),
                join_type="CROSS",
            )
        )

    def _cut_column(self) -> "exp.Expr":
        """REQ-2135: 1 when any path bounded by the depth limit was cut there, else 0."""
        cut = self._cut_checks[0]
        for check in self._cut_checks[1:]:
            cut = exp.Or(this=cut, expression=check)
        self._graph_vars[CUT_COLUMN] = GraphVarKind.CUT
        return exp.alias_(
            exp.Case(ifs=[exp.If(this=cut, true=exp.Literal.number(1))]).else_(
                exp.Literal.number(0)
            ),
            alias=CUT_COLUMN,
        )

    def _fold_union_parts(self, result: "exp.Select | exp.Union") -> "exp.Select | exp.Union":
        """Fold UNION / UNION ALL parts into result. A part that carries the cut column and one
        that does not are made to match: the one without it is never cut (REQ-2135)."""
        parts = [result]
        joined: list[bool] = []
        in_session = holds_session_nodes(self._lm)
        union_parts = self._ast.union_parts
        if in_session:
            union_parts = _one_level(union_parts)
        for i, (sub_ast, is_all) in enumerate(union_parts):
            sub_sql, sub_params, sub_graph_vars = cypher_to_sql(
                sub_ast, self._lm, self._params, one_shape=self._one_shape
            )
            for p in sub_params:
                if p not in self._param_seen:
                    self._param_order.append(p)
                    self._param_seen.add(p)
            # The part numbered its parameters from 1; the statement has one numbering.
            for node, ordinal in _placeholders(sub_sql):
                at = self._param_order.index(sub_params[ordinal - 1]) + 1
                node.set("this", exp.Literal.number(at))
            head_cut = CUT_COLUMN in self._graph_vars
            if CUT_COLUMN in sub_graph_vars and not head_cut:
                parts = [_with_uncut_column(part) for part in parts]
            elif head_cut and CUT_COLUMN not in sub_graph_vars:
                sub_sql = _with_uncut_column(sub_sql)
            sub_sql.meta[PART_KINDS] = sub_graph_vars
            _merge_kinds(self._graph_vars, sub_graph_vars)
            if sub_sql.args.get("with_") is not None:
                # A part with its own WITH (a walk's recursive CTE) is wrapped too: SQL writes a
                # WITH only at the head of a statement or a subquery, never after UNION.
                sub_sql = _in_subquery(sub_sql, f"_ub{i}")
            else:
                sub_sql = _as_union_part(sub_sql, f"_ub{i}")
            # PostgreSQL's UNION compares no JSON: the rows of parts that return graph values are
            # put together whole, and each kept once by the SELECT over them (_each_row_once).
            joined.append(not is_all and not self._graph_vars)
            parts.append(sub_sql)
        once = bool(self._graph_vars) and not all(is_all for _, is_all in union_parts)
        if once and in_session:
            # REQ-2168: a session's node is read as another value by each of its labels.
            return _each_row_once(each_value_once([(p, _answered_projections(p)) for p in parts]))
        result = parts[0]
        for part, distinct in zip(parts[1:], joined, strict=True):
            result = exp.Union(this=result, expression=part, distinct=distinct)
        return _each_row_once(result) if once else result

    def _order_across_readings(self, select_exprs: list["exp.Expr"]) -> list[exp.Expression]:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        """The ORDER BY of a statement read once per relationship (_every_reading), over the
        readings' rows put together, where no pattern's variable is in scope: a key is a returned
        column, or a column of its own each reading adds to its select list (``select_exprs``),
        which the statement's outer SELECT reads and does not answer."""
        assert self._ast.return_clause is not None
        returned = self._ast.return_clause.items
        answered = [_projected_name(e) for e in select_exprs]
        columns: dict[str, exp.Identifier] = {}
        for r, name in zip(returned, answered):  # the cut column follows the items'
            if r.alias:
                columns[r.alias] = name
            elif isinstance(r.expression, Variable):
                columns[r.expression.name] = name
        out: list[exp.Expression] = []  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        for n, item in enumerate(self._ast.order_by):
            if isinstance(item.expression, Variable) and item.expression.name in columns:
                held = item.expression.name
                key: exp.Expression = exp.Column(this=columns[held].copy())  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
                if held in self._json_value_vars:
                    key = exp.Anonymous(this="json_order_key", expressions=[key])
            else:
                built = self._build_order_by([item], returned, inline=True)
                # A key null for every row of one reading is a value in another's.
                value = built[0].this if built else exp.null()
                select_exprs.append(exp.alias_(value, f"{_KEY_PREFIX}{n}"))
                key = exp.column(f"{_KEY_PREFIX}{n}", table="_union")
                self._answered = answered
            out.append(exp.Ordered(this=key, desc=item.descending, nulls_first=item.null_leads))
        return out

    def _apply_order_limit(
        self,
        result: "exp.Select | exp.Union",
        order_exprs: list["exp.Expression"],  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    ) -> "exp.Select | exp.Union":
        """Apply ORDER BY / LIMIT / OFFSET, wrapping in outer SELECT if needed."""
        if self._shortestpath_hops_col is not None:
            order_exprs = [
                exp.Ordered(this=self._shortestpath_hops_col, nulls_first=False),
                *order_exprs,
            ]
            if not self._shortestpath_is_all and self._ast.limit is None:
                self._ast.limit = 1
        has_ordering = order_exprs or self._ast.limit is not None or self._ast.skip is not None
        of_whole_union = bool(self._ast.union_parts) and self._ast.modifiers_of_whole
        needs_outer = of_whole_union or bool(self._choice_sizes)
        if needs_outer and has_ordering:
            outer = exp.select(*self._answered_columns()).from_(
                exp.alias_(exp.Subquery(this=result), alias="_union", table=True)
            )
            if order_exprs:
                outer = outer.order_by(*order_exprs)
            if self._ast.limit is not None:
                outer = outer.limit(self._row_count(self._ast.limit, "LIMIT"))
            if self._ast.skip is not None:
                outer = outer.offset(self._row_count(self._ast.skip, "SKIP"))
            return outer
        if order_exprs:
            result = result.order_by(*order_exprs)
        if self._ast.limit is not None:
            result = result.limit(self._row_count(self._ast.limit, "LIMIT"))
        if self._ast.skip is not None:
            result = result.offset(self._row_count(self._ast.skip, "SKIP"))
        return result

    def _answered_columns(self) -> list["exp.Expr"]:
        """What the statement answers of its readings' rows: every column, less the ORDER BY's
        own (_order_across_readings)."""
        if self._answered is None:
            return [exp.Star()]
        columns = []
        for name in self._answered:
            column = exp.column(name.copy(), table="_union")
            # A node is its JSON already, built in each reading (graph_rewriter).
            column.meta[ELEMENTS_BUILT] = True
            columns.append(column)
        return columns

    def _return_rows(
        self,
        match_steps: list,
        unwinds: list,
        stages: list[tuple[str, exp.Expression]],  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    ) -> StageRows:
        """The rows the statement's last segment reads, and what its RETURN (or CONSTRUCT)
        selects of them."""
        self._held_end_conditions = []
        from_clause, joins, _all_matches, stage_where = self._build_final_from(
            match_steps, unwinds, stages
        )

        lateral_joins = self._translate_correlated_calls(self._ast.call_subqueries)
        joins = list(joins) + lateral_joins

        if self._ast.construct is not None:
            # REQ-2135: one select list per template triple, over the same matches.
            selects: list[list[exp.Expr]] = self._construct_selects(self._ast.construct)
        else:
            assert self._ast.return_clause is not None
            selects = [self._build_select(self._ast.return_clause)]
        if self._cut_checks:
            cut = self._cut_column()
            for select_exprs in selects:
                select_exprs.append(cut.copy())
        where_expr, joins, optionals = self._apply_where_and_fold(stage_where, joins)

        if self._choice_sizes and self._ast.order_by:
            order_exprs = self._order_across_readings(selects[0])
        else:
            order_exprs = self._build_order_by(
                self._ast.order_by,
                self._ast.return_clause.items if self._ast.return_clause is not None else [],
            )
        return StageRows(from_clause, joins, where_expr, selects, order_exprs, optionals)

    def _return_query(self, rows: StageRows) -> "exp.Select | exp.Union":
        """The statement's last segment over the ``rows`` it reads."""
        if self._ast.construct is not None:
            if not all(is_all for _, is_all in self._ast.union_parts):
                raise CypherTranslateError("A CONSTRUCT's parts are put together with UNION ALL")
            return self._construct_union(rows.from_clause, rows.joins, rows.where, rows.selects)
        return self._build_main_query(rows.from_clause, rows.joins, rows.where, rows.selects[0])

    def _every_reading(self) -> "tuple[exp.Select | exp.Union, list[exp.Expression]]":  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        """The statement's rows and its ORDER BY: each WITH's rows a CTE, every stage read once
        per combination of the relationships that serve its hops (readings). A statement with no
        hop of several is read once."""
        segments = self._group_pipeline()
        stages: list[tuple[str, exp.Expression]] = []  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        # How many recursive CTEs the statement holds once each stage is built: a stage reads the
        # walks it made, so each is defined ahead of it.
        walks_by_stage: list[int] = []
        returned = self._ast.return_clause
        result: exp.Select | exp.Union | None = None
        order_exprs: list[exp.Expression] = []  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        while segments:
            matches, unwinds, clause = segments.pop(0)
            refuse_aggregate_order(clause, self._ast)
            walks = len(self._recursive_ctes)
            carried = stages[-1][0] if stages else None
            self._nodes_apart = clause is not None and clause.nodes_apart

            def read(t: "_Translator") -> StageRows:
                if clause is None:
                    return t._return_rows(matches, unwinds, stages)
                return t._with_rows(matches, unwinds, clause, carried)

            readings = self._stage_readings(read, combines_rows(clause, self._ast))
            if readings is None:
                # The clause combines the rows of several readings: they are carried to it first.
                segments[:0] = [
                    (matches, unwinds, self._carrying(matches, unwinds, clause)),
                    ([], [], clause),
                ]
                continue
            if clause is None:
                order_exprs = readings[0][1].order
                result = self._put_together(
                    [(t, t._return_query(rows)) for t, rows in readings],
                    walks,
                    distinct=returned is not None and returned.distinct,
                )
                continue
            name = f"_w{len(stages)}"
            queries: list[tuple[_Translator, exp.Select | exp.Union]] = []
            for t, rows in readings:
                queries.append((t, t._with_query(clause, rows)))
                t._update_var_table_for_with(clause.items, name)
            stages.append((name, self._put_together(queries, walks)))
            walks_by_stage.append(len(self._recursive_ctes))
            self._stage_orders[name] = _projected_order(clause)
        assert result is not None, "a statement's last segment is its RETURN"

        defined = 0
        for (cte_name, cte_query), made in zip(stages, walks_by_stage, strict=True):
            for walk_name, walk_expr in self._recursive_ctes[defined:made]:
                result = result.with_(walk_name, as_=walk_expr, recursive=True)
            defined = made
            result = result.with_(cte_name, as_=cte_query)
        for cte_name, cte_expr in self._recursive_ctes[defined:]:
            result = result.with_(cte_name, as_=cte_expr, recursive=True)
        if self._recursive_ctes:
            # The statement's WITH is recursive, whichever of its CTEs came first.
            result.args["with_"].set("recursive", True)
        return result, order_exprs

    def translate(self) -> tuple[exp.Select | exp.Union, list[str], dict[str, GraphVarKind]]:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        if self._ast.return_clause is None and self._ast.construct is None:
            raise CypherTranslateError(
                "Cannot translate a CALL {}-only query directly. "
                "Use cypher_calls_to_sql_list() instead."
            )

        refuse_unserved_ends(self._ast, self._lm)
        refuse_unregistered_relationship_types(self._ast, self._lm)
        result, order_exprs = self._every_reading()
        self._mark_json_maps(result)
        if self._ast.union_parts:
            result.meta[PART_KINDS] = dict(self._graph_vars)

        if self._ast.modifiers_of_whole:
            result = self._apply_order_limit(self._fold_union_parts(result), order_exprs)
        else:
            # Each part of a UNION orders, skips and limits its own rows before they are put
            # together (openCypher): its keys read its own variables, which the UNION has not.
            result = self._apply_order_limit(result, order_exprs)
            if self._ast.union_parts:
                result = self._fold_union_parts(_as_union_part(result, "_ub_first"))

        result = self._reconcile_params_with_placeholders(result)
        return result, self._param_order, self._graph_vars

    def _mark_json_maps(self, result: "exp.Select | exp.Union") -> None:
        """REQ-345: name each returned column that holds map literals, so the answer decodes their
        JSON-encoded values. ``result`` is the statement's rows before its ORDER BY, SKIP and
        LIMIT, which may read them as a subquery; a UNION's columns are its first branch's."""
        select: exp.Expression = result
        while isinstance(select, exp.Union):
            select = select.this
        if not isinstance(select, exp.Select):
            return
        element_lists = {
            (i.alias or i.name).lower()
            for i in (self._ast.return_clause.items if self._ast.return_clause else [])
            if self._is_element_list(i.expression) or self._collects_json_keys(i.expression)
        }
        map_lists = {
            (i.alias or i.name).lower()
            for i in (self._ast.return_clause.items if self._ast.return_clause else [])
            if self._collected_map(i.expression) in self._map_unwind_vars
            or (isinstance(i.expression, Variable) and i.expression.name in self._map_array_vars)
        }
        for projection in select.expressions:
            name = projection.alias_or_name
            if not name or name.lower() in self._graph_vars or name.startswith(_KEY_PREFIX):
                continue
            held = projection.this if isinstance(projection, exp.Alias) else projection
            if name.lower() in element_lists:
                self._graph_vars[name.lower()] = GraphVarKind.JSON_LIST
            elif name.lower() in map_lists:
                self._graph_vars[name.lower()] = GraphVarKind.JSON_MAP
            elif _holds_json_maps(projection):
                self._graph_vars[name.lower()] = GraphVarKind.JSON_MAP
            elif isinstance(held, exp.Column) and held.name in self._json_list_vars:
                # A list of several types a WITH carries: each item its JSON.
                self._graph_vars[name.lower()] = GraphVarKind.JSON_LIST
            elif isinstance(held, exp.Column) and held.name in self._map_unwind_vars:
                # A map an UNWIND gives, answered as its JSON: each value as the value it is, where
                # one engine holds the map's values as their JSON (DuckDB) and another as values
                # (PostgreSQL's jsonb, transpile.postgres_maps).
                as_json = exp.Cast(this=held.copy(), to=exp.DataType.build("JSON"))
                projection.replace(exp.alias_(as_json, name, quoted=True))
                self._graph_vars[name.lower()] = GraphVarKind.JSON_VALUE
            elif _is_json_list(projection) or self._lists_union_values(projection):
                self._graph_vars[name.lower()] = GraphVarKind.JSON_LIST
            elif _json_valued(projection, self._json_value_vars) == "value":
                self._graph_vars[name.lower()] = GraphVarKind.JSON_VALUE

    def _collects_json_keys(self, expr: CypherExpr) -> bool:
        """Whether ``expr`` is a collect() of a value held as its JSON (REQ-2448): a map, or a key
        of one a command answered, or a property of no one type of the node an id is."""
        return (
            isinstance(expr, FunctionCall)
            and expr.name.lower() == "collect"
            and len(expr.args) == 1
            and isinstance(expr.args[0], (Property, Variable))
            and self._temporal_context().is_json_value(expr.args[0])
        )

    def _is_element_list(self, expr: CypherExpr) -> bool:
        """Whether ``expr`` is a list of graph elements as their JSON values: collect(x) of a
        node, relationship or path, or a variable a WITH bound to one."""
        return self._element_list_kind(expr) is not None

    def _element_list_kind(self, expr: CypherExpr) -> str | None:
        """ "node", "rel" or "path": what the list of graph elements ``expr`` is holds, each its
        JSON value: collect(x); a session walk's nodes(p) or relationships(p), or its
        relationship variable (REQ-751); a variable a WITH bound to one; its tail, reverse or
        slice; or a comprehension over one projecting its elements or a path's end,
        [x IN collect(p) | head(nodes(x))]. None for any other expression."""
        from provisa.gql.expr_ast import ListComprehension, Paren, Slice

        while isinstance(expr, Paren):
            expr = expr.inner
        if isinstance(expr, Variable):
            if expr.name in self._walk_trails and expr.name in self._varlen_rel_vars:
                return "rel"
            return self._element_list_vars.get(expr.name)
        if isinstance(expr, Slice):
            return self._element_list_kind(expr.obj)
        if isinstance(expr, FunctionCall) and len(expr.args) == 1:
            arg, fn = expr.args[0], expr.name.lower()
            if fn in (AS_NODES.lower(), AS_NODE_ITEMS.lower()) or (
                fn == "collect" and self._is_as_node(arg)
            ):
                return "node"
            if virtual.is_path_elements(expr):
                return "element"  # REQ-2168: a path's nodes and relationships in turn
            if fn == "collect" and self._made_kind(arg) is not None:
                return self._made_kind(arg)
            if fn in ("relationships", "nodes"):
                walked = isinstance(arg, Variable) and (
                    self._element_vars.get(arg.name) == "path"
                    or arg.name in self._walk_trails
                    or arg.name in getattr(self, "_every_rel_paths", {})
                )
                if not walked:
                    return None
                return "node" if fn == "nodes" else "rel"
            if fn in ("tail", "reverse"):
                return self._element_list_kind(arg)
        if isinstance(expr, ListComprehension):
            held = self._element_list_kind(expr.source)
            body = expr.projection
            if held is None or body is None:
                return held
            if isinstance(body, Variable) and body.name == expr.var:
                return held
            if (
                held == "path"
                and isinstance(body, FunctionCall)
                and body.name.lower() in ("head", "last")
                and len(body.args) == 1
                and isinstance(body.args[0], FunctionCall)
                and body.args[0].name.lower() in ("nodes", "relationships")
                and len(body.args[0].args) == 1
                and isinstance(body.args[0].args[0], Variable)
                and body.args[0].args[0].name == expr.var
            ):
                return "node" if body.args[0].name.lower() == "nodes" else "rel"
            return None
        if isinstance(expr, ListLiteral) and expr.items:
            # [a, b] of nodes (or of relationships, or of paths): each item's JSON value.
            kinds = {
                self._element_kind(i.name)
                if isinstance(i, Variable) and self._made_kind(i) is None
                else self._made_kind(i)
                for i in expr.items
            }
            return kinds.pop() if len(kinds) == 1 else None
        if isinstance(expr, Binary) and expr.op == "+":
            # [a] + collect(n) + [b]: lists of one kind of element, joined.
            left, right = self._element_list_kind(expr.left), self._element_list_kind(expr.right)
            return left if left is not None and left == right else None
        if not (
            isinstance(expr, FunctionCall)
            and expr.name.lower() == "collect"
            and len(expr.args) == 1
            and isinstance(expr.args[0], Variable)
        ):
            return None
        return self._element_kind(expr.args[0].name)

    def _element_item_kind(self, expr: CypherExpr) -> str | None:
        """ "node", "rel" or "path": the one graph element ``expr`` is when it is an item of a
        list of them (nodes[i], head(nodes), last(nodes)) or a variable a WITH bound to one; None
        for any other expression."""
        from provisa.gql.expr_ast import Index

        if isinstance(expr, Variable):
            return self._element_vars.get(expr.name)
        if self._endpoint_of(expr) is not None or self._is_as_node(expr):
            return "node"
        if virtual.kind_of(expr) is not None:
            return virtual.kind_of(expr)
        if isinstance(expr, Index):
            return self._element_list_kind(expr.obj)
        if (
            isinstance(expr, FunctionCall)
            and len(expr.args) == 1
            and expr.name.lower() in ("head", "last")
        ):
            return self._element_list_kind(expr.args[0])
        return None

    def _edge_properties(self, var: str, table: str | None = None) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        """The properties, as JSON, of the relationship ``var`` a read of every relationship holds
        as its value: the column beside it, or what its value says where an UNWIND gave it
        (REQ-2168), which has the one column."""
        if var in self._value_rels and var not in self._cte_sources:
            held = exp.column(var, table=table)
            return exp.Anonymous(
                this="JSON_EXTRACT", expressions=[held, exp.Literal.string("$.properties")]
            )
        return exp.column(edge_properties_column(var), table=table)

    def _made_kind(self, expr: CypherExpr) -> str | None:
        """ "node" or "rel" where ``expr`` makes a virtual one, or is a variable a WITH bound to a
        node or relationship held as its JSON; None for any other expression (REQ-2168)."""
        if isinstance(expr, Variable):
            held = self._element_vars.get(expr.name)
            return held if held in ("node", "rel") else None
        return virtual.kind_of(expr)

    def _element_kind(self, name: str) -> str | None:
        """ "node", "rel" or "path": the graph element the variable ``name`` is; None for any
        other variable."""
        if self._temporal_context()._element_of(name) is None:
            return None
        if name in self._path_vars:
            return "path"
        if name in self._rel_var_types or name in self._all_rels_rel_vars:
            return "rel"
        return "node"

    def _endpoint_of(self, expr: CypherExpr) -> tuple[str, bool] | None:
        """(the relationship, whether its start) of startNode(r) or endNode(r); None for any
        other expression."""
        if not (
            isinstance(expr, FunctionCall)
            and expr.name.lower() in ("startnode", "endnode")
            and len(expr.args) == 1
            and isinstance(expr.args[0], Variable)
            and self._element_kind(expr.args[0].name) == "rel"
        ):
            return None
        return expr.args[0].name, expr.name.lower() == "startnode"

    @staticmethod
    def _is_as_node(expr: CypherExpr) -> bool:
        """Whether ``expr`` is ``gds.util.asNode(id)`` (REQ-2448): a node, as its JSON object."""
        return isinstance(expr, FunctionCall) and expr.name.lower() == AS_NODE.lower()

    def _endpoint_types(self, expr: CypherExpr) -> list[str]:
        """The node type of the end startNode(r) or endNode(r) reads, where r joins two
        labelled nodes; else none."""
        found = self._endpoint_of(expr)
        endpoints = self._rel_var_endpoints.get(found[0]) if found is not None else None
        if found is None or endpoints is None:
            return []
        _, src_nm, _, tgt_nm, is_reversed = endpoints
        return [(src_nm if found[1] != is_reversed else tgt_nm).type_name]

    def _element_list_types(self, expr: CypherExpr) -> list[str]:
        """The node types the nodes of the list ``expr`` collects are drawn from, which a
        property read of one of them takes its type from (union_type)."""
        from provisa.gql.expr_ast import ListComprehension, Slice

        if isinstance(expr, Variable):
            return list(self._element_list_labels.get(expr.name, []))
        if isinstance(expr, Slice):
            return self._element_list_types(expr.obj)
        if isinstance(expr, ListLiteral):
            parts = [self._element_types(i.name) for i in expr.items if isinstance(i, Variable)]
            return list(dict.fromkeys(t for part in parts for t in part))
        if isinstance(expr, Binary):
            parts = [self._element_list_types(expr.left), self._element_list_types(expr.right)]
            return list(dict.fromkeys(t for part in parts for t in part))
        if isinstance(expr, ListComprehension):
            return self._element_list_types(expr.source)
        if isinstance(expr, FunctionCall) and len(expr.args) == 1:
            named = (AS_NODES.lower(), AS_NODE_ITEMS.lower())
            if expr.name.lower() in named or self._is_as_node(expr.args[0]):
                return list(self._lm.nodes)
        if not (
            isinstance(expr, FunctionCall) and expr.args and isinstance(expr.args[0], Variable)
        ):
            return []
        if self._element_vars.get(expr.args[0].name) == "path":
            return list(self._lm.nodes)  # a path held as its value: any node may be in it
        return self._element_types(expr.args[0].name)

    def _element_types(self, name: str) -> list[str]:
        """The node types the node ``name`` is drawn from."""
        from provisa.gql.translator_union import union_labels

        nm = self._var_table.get(name, (name, None))[1]
        if nm is not None:
            return [nm.type_name]
        if name in self._domain_nodes:
            return union_labels(self._lm, self._domain_nodes[name])
        return list(self._all_rels_ends.get(name, []))

    def _lists_union_values(self, projection: exp.Expression) -> bool:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        """Whether ``projection`` is a list of nodes and relationships a read of every
        relationship holds as their JSON ([n, r, m] of an unlabelled hop), which the answer
        decodes as a list of maps."""
        held = self._all_rels_node_vars | self._all_rels_rel_vars
        e = projection.this if isinstance(projection, exp.Alias) else projection
        return (
            isinstance(e, exp.Array)
            and bool(e.expressions)
            and all(isinstance(x, exp.Column) and x.name in held for x in e.expressions)
        )

    def _reconcile_params_with_placeholders(
        self,
        result: "exp.Select | exp.Union",  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    ) -> "exp.Select | exp.Union":  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        """Drop/renumber ``$N`` params no longer present in the final query.

        A rewrite that drops part of the statement (a WHERE folded to a literal) discards every
        ``$N`` placeholder that lived inside it while ``self._param_order`` still lists the params
        those placeholders bound to. Left
        alone, the caller's positional ``[parameters.get(name) for name in ordered_params]`` either
        hands the executor more bound values than the query has placeholders for (crash) or, worse,
        shifts every surviving param's value onto the wrong ``$N`` (silent corruption) — so both
        pruning and renumbering must happen together, not just one or the other.
        """

        placeholders = _placeholders(result)
        used_ordinals = {ordinal for _, ordinal in placeholders}
        if not self._param_order or used_ordinals == set(range(1, len(self._param_order) + 1)):
            return result  # common case: every registered param is still referenced, in order
        kept_old_ordinals = sorted(used_ordinals)
        renumber = {old: new for new, old in enumerate(kept_old_ordinals, start=1)}
        for node, old in placeholders:
            if old in renumber:
                node.set("this", exp.Literal(this=renumber[old], is_string=False))
        self._param_order = [self._param_order[old - 1] for old in kept_old_ordinals]
        return result

    def _group_pipeline(
        self,
    ) -> list[tuple[list[MatchStep], list[UnwindClause | ProcedureCall], WithClause | None]]:
        segments: list = []
        current_matches: list[MatchStep] = []
        current_unwinds: list[UnwindClause | ProcedureCall] = []
        for item in self._ast.pipeline:
            if isinstance(item, MatchStep):
                current_matches.append(item)
            elif isinstance(item, (UnwindClause, ProcedureCall)):
                current_unwinds.append(item)  # REQ-2168: a call's rows are a source as UNWIND's
            elif isinstance(item, WithClause):
                segments.append((list(current_matches), list(current_unwinds), item))
                current_matches = []
                current_unwinds = []
        segments.append((list(current_matches), list(current_unwinds), None))
        return segments

    def _build_unwind_expr(self, expr: CypherExpr) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        """An UNWIND source as a SQLGlot expression: a parameter is its Parameter node, as a parse
        of the statement's text reads ``$N`` (REQ-913), and a variable is its bare name, resolved
        by the engine."""
        if isinstance(expr, Variable):
            return exp.Column(this=exp.Identifier(this=expr.name, quoted=False))
        if isinstance(expr, ExprLiteral) and expr.kind == "null":
            # UNWIND null is no rows, as UNWIND [] is (openCypher).
            return exp.Array(value_constructor=False, expressions=[])
        return self._lower_expr(expr)

    def _build_unwind_joins(
        self,
        unwinds: list[UnwindClause | ProcedureCall],
        has_from: bool,
    ) -> tuple[exp.Expression | None, list[dict]]:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        """Build FROM/CROSS JOIN sources for UNWIND clauses.

        If has_from is False, the first UNWIND becomes the FROM expression.
        Returns (from_expr_or_None, [cross_join_dicts]).
        """
        from_expr: exp.Expression | None = None  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        cross_joins: list[dict] = []
        for uw in unwinds:
            if isinstance(uw, ProcedureCall):  # REQ-2168
                source, given = self._procedure_source(uw)
                if given is not None:
                    # Its rows for the nodes this row matched: never those of another row's.
                    cross_joins.append({"table": source, "on": given, "join_type": "INNER"})
                elif not has_from and from_expr is None:
                    from_expr = source
                    has_from = True
                else:
                    cross_joins.append({"table": source, "on": None, "join_type": "CROSS"})
                continue
            alias = f"_uw{self._unwind_count}"
            self._unwind_count += 1
            array_expr = self._build_unwind_expr(uw.expression)
            context = self._temporal_context()
            given, value = context.given_value(uw.expression)
            if given and given_maps.holds_nothing(value):
                # A list of nulls, or none, names no type its items are of: its rows are read of
                # it as text, and each item is null.
                self._nothing_vars.add(uw.variable)
                array_expr = exp.Cast(
                    this=array_expr, to=exp.DataType.build("TEXT[]", dialect="postgres")
                )
            maps = self._maps_listed(uw.expression)
            if maps is not None:
                # REQ-347: rows of maps, each held by the engine as a map or, one the client gives
                # (resolve_parameter), as its JSON.
                as_json, self._map_key_types[uw.variable] = maps
                (self._json_value_vars if as_json else self._map_unwind_vars).add(uw.variable)
            elif context.is_json_property(uw.expression) or context.is_map_value(uw.expression):
                # REQ-2176: a property held as JSON (a session label's, written with values of
                # several kinds or a list of them) unwinds to its items, a value that is no list
                # to itself, null to no rows; each item is one JSON value.
                array_expr = exp.Anonymous(this="json_items", expressions=[array_expr])
                self._json_value_vars.add(uw.variable)
            elif _json_valued(array_expr) == "list" or (
                isinstance(uw.expression, Variable) and uw.expression.name in self._json_list_vars
            ):
                self._json_value_vars.add(uw.variable)
            if isinstance(uw.expression, Variable) and uw.expression.name in self._json_list_lists:
                self._json_list_vars.add(uw.variable)
            unnest = exp.Unnest(
                offset=False,
                expressions=[array_expr],
                alias=exp.TableAlias(
                    this=exp.Identifier(this=alias),
                    columns=[exp.Identifier(this=uw.variable)],
                ),
            )
            self._var_table[uw.variable] = (alias, None)
            self._unwind_aliases.add(alias)
            held = self._element_list_kind(uw.expression)
            if held in ("node", "rel", "element"):
                # A node or relationship of a collected list: its JSON value, read on as a read
                # of every relationship holds one (its properties, its identity, a later hop).
                # One of a path's elements is read as its JSON says, a relationship or a node.
                (self._all_rels_rel_vars if held == "rel" else self._all_rels_node_vars).add(
                    uw.variable
                )
                if held == "rel":
                    self._value_rels.add(uw.variable)
                self._passthrough_vars.add(uw.variable)
                self._all_rels_var_alias[uw.variable] = alias
                self._all_rels_ends[uw.variable] = self._element_list_types(uw.expression)
            element = self._temporal_context().temporal_element_kind(uw.expression)
            if element is not None:
                self._temporal_kinds[uw.variable] = element
                zone = self._temporal_context().temporal_element_zone(uw.expression)
                if zone is not None:
                    self._temporal_zones[uw.variable] = zone
            if self._temporal_context().holds_text_items(uw.expression):
                self._text_vars.add(uw.variable)
            if self._temporal_context().holds_list_items(uw.expression):
                self._list_vars.add(uw.variable)
            if not has_from and from_expr is None:
                from_expr = unnest
                has_from = True
            else:
                cross_joins.append({"table": unnest, "on": None, "join_type": "CROSS"})
        return from_expr, cross_joins

    def _call_node(self, arg: CypherExpr) -> exp.Expr | None:
        """The graph identity of the node a CALL argument names: one the statement matched
        (``sourceNode: n``) or its ``id(n)``; None for any other argument."""
        from provisa.gql.expr_context import graph_identity

        if isinstance(arg, FunctionCall) and arg.name.lower() == "id" and len(arg.args) == 1:
            arg = arg.args[0]
        if not isinstance(arg, Variable) or self._element_kind(arg.name) != "node":
            return None
        return graph_identity(self, arg.name)

    def _call_value(
        self,
        arg: CypherExpr,
        call: ProcedureCall,
        position: int,
        nodes: list[tuple[GivenNode, exp.Expr]],
        at: tuple[Any, ...],
    ) -> Any:
        """A CALL argument's value: a literal, a ``$parameter``'s value, or a list or map of
        them (``apoc.meta.data({sample: $SAMPLE})``). A node the statement matched is null here
        and added to ``nodes``: where it stands in the arguments (``at``) and its identity. So is
        a list of them a WITH names (``[a, b] AS ends``), by its nodes' JSON."""
        from provisa.gql.expr_ast import ListLiteral, Literal, Parameter

        if isinstance(arg, Literal):
            return arg.value
        if isinstance(arg, ListLiteral):
            return [
                self._call_value(item, call, position, nodes, (*at, i))
                for i, item in enumerate(arg.items)
            ]
        if isinstance(arg, MapLiteral):
            return {k: self._call_value(v, call, position, nodes, (*at, k)) for k, v in arg.entries}
        if isinstance(arg, Parameter):
            if arg.name not in self._params:
                raise CypherTranslateError(
                    f"CALL {call.name}: parameter ${arg.name} (argument {position}) was not supplied"
                )
            return self._params[arg.name]
        identity = self._call_node(arg)
        if identity is not None:
            nodes.append(({"at": list(at), "listed": False}, identity))
            return None
        if isinstance(arg, Variable) and self._element_list_kind(arg) == "node":
            listed = exp.Anonymous(this="to_json", expressions=[self._parse_expr(arg)])
            text = exp.Cast(this=listed, to=exp.DataType.build("VARCHAR"))
            nodes.append(({"at": list(at), "listed": True}, text))
            return None
        raise CypherTranslateError(
            f"CALL {call.name}: argument {position} is not a value, a $parameter or a node the "
            "statement matched"
        )

    def _procedure_source(
        self, call: ProcedureCall
    ) -> tuple[exp.Expression, exp.Expression | None]:  # REQ-2168
        """A composed CALL as a source: the marker table function (CALL_MARKER) aliased with the
        variables it yields, filtered by its WHERE. Each argument's value is written into it, so
        a statement holding one is translated for its parameters' values.

        A call given nodes the statement matched (REQ-2448) is made for each of them: its rows
        carry the identity of each node they are for (CALL_NODE columns), and what joins them to
        the rows that matched those nodes is answered beside the source."""
        import json

        alias = f"_call{self._unwind_count}"
        self._unwind_count += 1
        variables = [var for _, var in call.yields]
        table_alias = exp.TableAlias(
            this=exp.Identifier(this=alias),
            columns=[exp.Identifier(this=v, quoted=True) for v in variables],
        )
        schema = self._lm.schema_procedure(call.name)
        joined: list[exp.Expression] = []
        table: exp.Expression
        if schema is not None:
            table = _schema_procedure_rows(call, *schema, table_alias)
        else:
            nodes: list[tuple[GivenNode, exp.Expr]] = []
            values = [
                self._call_value(a, call, i + 1, nodes, (i,)) for i, a in enumerate(call.args)
            ]
            marker = exp.Anonymous(
                this=CALL_MARKER,
                expressions=[
                    exp.Literal.string(call.name),
                    exp.Literal.string(json.dumps([col for col, _ in call.yields])),
                    exp.Literal.string(json.dumps(values, default=str)),
                ],
            )
            if nodes:
                marker.append("expressions", exp.Literal.string(json.dumps([g for g, _ in nodes])))
            for n, (_given, identity) in enumerate(nodes):
                name = f"{CALL_NODE}{n}"
                table_alias.append("columns", exp.to_identifier(name, quoted=True))
                joined.append(
                    exp.EQ(this=exp.column(name, table=alias, quoted=True), expression=identity)
                )
            table = exp.Table(this=marker, alias=table_alias)
        for var in variables:
            self._var_table[var] = (alias, None)
        # A column a shipped command answers a map in: a key of it is read from its JSON.
        maps = json_outputs(call.name)
        self._json_value_vars |= {var for col, var in call.yields if col in maps}
        paths = path_outputs(call.name)
        self._element_vars |= {var: "path" for col, var in call.yields if col in paths}
        self._unwind_aliases.add(alias)
        given = cast("exp.Expression", exp.and_(*joined)) if joined else None
        condition = self._build_where(call.where)
        if condition is None:
            return table, given
        filtered = exp.Subquery(
            this=exp.select(exp.Star()).from_(table).where(condition),
            alias=exp.TableAlias(this=exp.Identifier(this=alias)),
        )
        return filtered, given

    def _register_node(self, node: "NodePattern") -> None:
        """Register a single node into var_table and domain_nodes if not already present."""
        if not node.variable or node.variable in self._var_table:
            return
        if node.label_alternation and len(node.labels) > 1:
            ad_hoc = f"{ALTERNATION}{node.variable}__"
            if ad_hoc not in self._lm.domains:
                self._lm = self._lm.with_domain(ad_hoc, self._types_of_any(node.labels))
            self._domain_nodes[node.variable] = ad_hoc
            self._var_table[node.variable] = (node.variable, None)
        elif node.labels:
            type_label, domain_label = self._resolve_node_type(node.labels)
            if type_label:
                self._var_table[node.variable] = (node.variable, self._lm.nodes[type_label])
            else:
                self._domain_nodes[node.variable] = domain_label  # type: ignore[assignment]
                self._var_table[node.variable] = (node.variable, None)
        else:
            self._domain_nodes[node.variable] = "__all__"
            self._var_table[node.variable] = (node.variable, None)

    def _types_of_any(self, labels: list[str]) -> list[str]:
        """The node types a node of any one of ``labels`` is of: each is written as a label alone
        is, by its table's or its domain's name."""
        types: list[str] = []
        for label in labels:
            type_label, domain_label = self._resolve_node_type([label])
            types += [type_label] if type_label else self._lm.domains[domain_label or ""]
        return list(dict.fromkeys(types))

    def _build_first_node_from(self, first_node: "NodePattern") -> "exp.Expression | None":  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        """Build FROM expr for the first node; None if lateral-bound or not resolvable."""
        fv = first_node.variable
        if fv and fv in self._lateral_bound:
            return None
        if fv and fv in self._cte_sources:
            sql_alias = self._var_table[fv][0]
            return exp.Table(this=exp.Identifier(this=sql_alias))
        if fv and fv in self._domain_nodes:
            return self._build_domain_union(fv, self._domain_nodes[fv])
        if fv and fv in self._var_table and self._var_table[fv][1]:
            nm = self._var_table[fv][1]
            assert nm is not None
            if getattr(nm, "traversal_only", False):
                raise CypherTranslateError(
                    f"Node '{nm.label}' is in a domain outside your access. "
                    f"Start the pattern from a node in your own domain and traverse to '{nm.label}' via a relationship."
                )
            return _node_table_expr(nm, fv)
        if first_node.labels:
            type_label, _ = self._resolve_node_type(first_node.labels)
            nm = self._lm.nodes.get(type_label) if type_label else None
            if nm:
                if getattr(nm, "traversal_only", False):
                    raise CypherTranslateError(
                        f"Node '{nm.label}' is in a domain outside your access. "
                        f"Start the pattern from a node in your own domain and traverse to '{nm.label}' via a relationship."
                    )
                assert type_label is not None
                # An anonymous first node is named as every anonymous node is (_node_alias), so a
                # later anonymous node of its table takes a name of its own (REQ-345).
                alias = fv or self._node_alias(first_node, nm, as_source=True)
                return _node_table_expr(nm, alias)
        return None

    def _build_standalone_node_join(self, fv: "str | None", clause: MatchClause) -> "dict | None":
        """Build a JOIN dict for a standalone node (no relationships) in a non-first clause.
        ``bound``: where it found a row, which its condition, TRUE under an OPTIONAL MATCH, does
        not tell (_optional_step_holds_earlier)."""
        if not fv or fv in self._cte_sources:
            return None
        join_type = "LEFT" if clause.optional else "CROSS"
        on_clause = exp.true() if join_type == "LEFT" else None
        if fv in self._domain_nodes:
            join_table = self._build_domain_union(fv, self._domain_nodes[fv])
            return {
                "table": join_table,
                "on": on_clause,
                "join_type": join_type,
                "bound": is_bound(fv, "__label"),
            }
        if fv in self._var_table and self._var_table[fv][1]:
            nm = self._var_table[fv][1]
            assert nm is not None
            join_table = _node_table_expr(nm, fv)
            return {
                "table": join_table,
                "on": on_clause,
                "join_type": join_type,
                "bound": is_bound(fv, nm.id_column),
            }
        return None

    def _temporal_context(self) -> "TranslatorExprContext":
        """The context temporal kinds are read in (REQ-2173)."""
        from provisa.gql.expr_context import TranslatorExprContext

        return TranslatorExprContext(self)

    def _lower_expr(self, expr: CypherExpr) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        """Lower an expression tree to sqlglot node-to-node against the translator's traversal state
        (REQ-913). Raises on a construct the context cannot handle, so a gap surfaces loudly instead
        of degrading. The tree is the IR's: lowering works on its own copy."""
        from provisa.gql.expr_context import TranslatorExprContext
        from provisa.gql.expr_visitor import ExprLowering

        node = ExprLowering(TranslatorExprContext(self)).lower(copy.deepcopy(expr))
        return node.transform(_rewrite_cypher_fn_node)

    def _build_where(self, where: WhereClause | None) -> exp.Expression | None:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        if where is None:
            return None
        return self._lower_where(where)

    def _lower_where(self, where: WhereClause) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        return self._lower_expr(where.expression).transform(_timestamp_literal)

    def _row_count(self, value: int | CypherExpr, clause: str) -> int | exp.Expression:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        """SKIP's or LIMIT's count as SQL: a whole number written, or an expression that reads no
        variable -- a parameter (bound, so the translation serves any value of its type) or one
        whose value the engine works out, ``toInteger(rand() * 9)`` (the parser refuses one that
        reads a variable). openCypher's rule: a count is a whole number of 0 or more; a parameter
        not one is refused here, and a negative one by the engine when its translation is kept."""
        if isinstance(value, int):
            return value
        if isinstance(value, ExprParameter):
            given = self._params.get(value.name)
            if isinstance(given, bool) or not isinstance(given, int):
                raise CypherTranslateError(
                    f"{clause} ${value.name} is {given!r}: {clause} takes a whole number of 0 or "
                    "more"
                )
            if given < 0:
                raise CypherTranslateError(
                    f"{clause} ${value.name} is {given}: {clause} takes a whole number of 0 or more"
                )
            return self._lower_expr(value)
        return exp.cast(self._lower_expr(value), exp.DataType.build("BIGINT"))

    def _parse_expr(self, expr: CypherExpr) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        """An expression tree as a SQLGlot expression (REQ-913)."""
        return self._lower_expr(expr)

    def _build_order_by(
        self, order_by: list[OrderItem], returned: list[ReturnItem], inline: bool = False
    ) -> list[exp.Expression]:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        """``order_by`` as SQL. ``alias.key`` of a map literal the clause names ``alias`` orders by
        that key's own value: the map's SQL column holds it JSON-encoded. ``inline``: every name
        the clause gives is read as its value, where the key is no ORDER BY's but a column beside
        them, which sees no name of its own select list."""
        maps = {
            r.alias: dict(r.expression.entries)
            for r in returned
            if r.alias and isinstance(r.expression, MapLiteral)
        }
        # A variable the RETURN names anew (RETURN r AS rel): a property of the name is the
        # variable's own.
        renamed = {
            r.alias: r.expression
            for r in returned
            if r.alias
            and isinstance(r.expression, Variable)
            and r.expression.name != r.alias
            and r.alias not in self._var_table
        }
        # A name the clause gives a value that a variable already has (RETURN n.num AS n): the
        # ORDER BY reads the value, not the variable, which the engine would bind it to.
        shadowing = {
            r.alias: r.expression
            for r in returned
            if r.alias
            and (inline or r.alias in self._var_table)
            and not (isinstance(r.expression, Variable) and r.expression.name == r.alias)
        }
        returned_as = {r.alias: r.expression for r in returned if r.alias}
        exprs: list[exp.Expression] = []  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        for item in order_by:
            target = item.expression
            named = returned_as.get(target.name) if isinstance(target, Variable) else None
            key = None if named is None else self._temporal_context().map_key(named)
            if (
                isinstance(target, Property)
                and isinstance(target.obj, Variable)
                and target.name in maps.get(target.obj.name, {})
            ):
                target = maps[target.obj.name][target.name]
            elif named is not None and key is not None and key.mixed:
                # A key of integers and floats, answered as each was given (its JSON): ordered as
                # the numbers they are.
                target = named
            else:
                target = _inlined(target, shadowing)
                if (
                    not inline
                    and isinstance(target, Property)
                    and isinstance(target.obj, Variable)
                    and target.obj.name in renamed
                ):
                    target = dataclasses.replace(target, obj=renamed[target.obj.name])
            inner = self._parse_expr(target)
            if isinstance(inner, exp.Null):
                # A key null for every row (a property the label has not) orders nothing, and an
                # engine refuses a literal one.
                continue
            if (
                isinstance(item.expression, Variable)
                and item.expression.name in self._json_value_vars
            ) or (isinstance(target, Property) and self._temporal_context().is_json_value(target)):
                # Values of several types, each its JSON, in openCypher's order (json_order_key).
                inner = exp.Anonymous(this="json_order_key", expressions=[inner])
            exprs.append(exp.Ordered(this=inner, desc=item.descending, nulls_first=item.null_leads))
        return exprs

    def _carried_map_keys(self, expr: CypherExpr, alias: str) -> list[exp.Expr]:
        """A map literal the WITH carries as ``alias``: each key's own value as a column of its
        own, ``"alias.#n"`` by the key's place, which ``alias.key`` after the WITH reads -- the
        value as it is, not its JSON-encoded copy in the map (#287). Named by place, not by key:
        an engine folds the case of a name, and name and Name are two keys."""
        if not isinstance(expr, MapLiteral):
            return []
        # Its values are read where the WITH reads, before it names the map: WITH {second:
        # m.first} AS m reads the m an earlier WITH carries.
        columns = [
            exp.alias_(self._carried_value(value), map_key_column(alias, n), quoted=True)
            for n, (_key, value) in enumerate(expr.entries)
        ]
        self._map_vars[alias] = {key: n for n, (key, _value) in enumerate(expr.entries)}
        self._map_key_maps |= {
            map_key_column(alias, n)
            for n, (_key, value) in enumerate(expr.entries)
            if isinstance(value, MapLiteral)
        }
        return columns

    def _carried_value(self, value: CypherExpr) -> exp.Expression:
        """A map's value a WITH carries: a node, relationship or path as its JSON object (as
        the map holds it), any other value as it is."""
        if isinstance(value, Variable):
            element = self._temporal_context().resolve_element_value(value.name)
            if element is not None:
                return element
        return self._lower_expr(value)

    def _is_typed_rel(self, name: str) -> bool:
        """Whether ``name`` is a relationship a pattern between labelled nodes bound (its type's
        own join, not a union of every relationship)."""
        return name in self._rel_var_types and name in self._rel_var_endpoints

    def _typed_rel_value(self, name: str) -> exp.Expression:
        """The typed relationship ``name`` as the value a union of every relationship carries:
        its edge object, its ``id`` the union's (its own row's id, else its ends' keys)."""
        from provisa.gql.select_builder import node_key_text

        via = self._rel_var_via.get(name)

        def value(ends: RelEndpoints) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
            src_alias, src_nm, tgt_alias, tgt_nm, is_reversed = ends
            if is_reversed:
                src_alias, src_nm, tgt_alias, tgt_nm = tgt_alias, tgt_nm, src_alias, src_nm
            edge_id: exp.Expression = exp.DPipe(  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
                safe=True,
                this=exp.DPipe(
                    safe=True,
                    this=node_key_text(src_alias, src_nm),
                    expression=exp.Literal.string("-"),
                ),
                expression=node_key_text(tgt_alias, tgt_nm),
            )
            if via is not None and via[1].identity_column is not None:
                edge_id = via_column(via[0], via[1].identity_column)
            edge = self._temporal_context().edge_object(name, ends)
            return exp.Anonymous(
                this="JSON_OBJECT",
                expressions=[
                    exp.Literal.string("id"),
                    edge_id,
                    *(e.copy() for e in edge.expressions),
                ],
            )

        return oriented_rel(
            self._rel_var_endpoints[name], self._rel_var_forward_when.get(name), value
        )

    def _is_graph_element(self, name: str) -> bool:
        """Whether ``name`` is a node, relationship or path of the query."""
        return self._temporal_context().resolve_element_value(name) is not None

    def _carried_nodes(self, items: list[ReturnItem]) -> dict[str, NodeMapping | None]:
        """The nodes a WITH carries by their keys, when it carries two or more: each is carried as
        its own columns, ``<key>.<column>``, so two tables' columns of one name never meet (#293).
        A node of a union of labels has no one mapping (None): its union's columns."""
        nodes: dict[str, NodeMapping | None] = {}
        for item in items:
            expr = item.expression
            if isinstance(expr, Variable) and expr.name in self._var_table:
                meta = self._var_table[expr.name][1]
                if isinstance(meta, NodeMapping):
                    nodes[item.alias or expr.name] = meta
                elif expr.name in self._union_columns:
                    nodes[item.alias or expr.name] = None
        # A node held in an earlier WITH's rows beside a value this WITH names again (WITH a,
        # a.num2 % 3 AS x WITH a, a.num + a.num2 AS x): its row's columns hold the old value too,
        # so it is carried as its own columns, or the new value would meet the old one's name.
        held = {
            self._var_table[i.expression.name][0]
            for i in items
            if isinstance(i.expression, Variable)
            and i.expression.name in self._cte_sources
            and i.expression.name in self._var_table
        }
        shadows = any(
            i.alias
            and not (isinstance(i.expression, Variable) and i.expression.name == i.alias)
            and i.alias in self._var_table
            and self._var_table[i.alias][0] in held
            and self._var_table[i.alias][1] is None
            for i in items
        )
        return nodes if len(nodes) > 1 or shadows or self._nodes_apart else {}

    def _carried_columns(self, items: list[ReturnItem]) -> dict[str, list[str]]:
        """Each node a WITH carries beside another (_carried_nodes), by its key: its columns."""
        split = self._carried_nodes(items)
        names = {
            i.alias or i.expression.name: i.expression.name
            for i in items
            if isinstance(i.expression, Variable)
        }
        return {
            key: self._node_columns(nm) if nm is not None else self._union_columns[names[key]]
            for key, nm in split.items()
        }

    def _node_columns(self, nm: NodeMapping) -> list[str]:
        """Every column of ``nm``'s table a later clause can read: its properties, its keys and
        the join columns of the relationships that reach it."""
        cols = {*nm.properties.values(), nm.id_column, *map(nm.read_as, nm.pk_columns)}
        if is_session_node(nm):
            # A graph session's node: its graph identity, its identity in an answer and its
            # labels (REQ-2176).
            cols.update((GRAPH_ID, IDENTITY_COLUMN, LABELS_COLUMN))
        rels = [
            *self._lm.relationships.values(),
            *(r for rs in self._lm.aliases.values() for r in rs),
        ]
        for rel in rels:
            for end, column, expr in (
                (rel.source_label, rel.source_read, rel.source_expr),
                (rel.target_label, rel.target_read, rel.target_expr),
            ):
                if end not in (nm.label, nm.type_name):
                    continue
                if expr is not None:
                    # A side computed from its table's columns (REQ-913): those it reads.
                    cols.update(read.name for read in expr.find_all(exp.Column))
                    continue
                cols.add(column)
        return sorted(c for c in cols if c)

    def _is_term(self, expr: CypherExpr) -> bool:
        """Whether the variable ``expr`` is a term a triple binds (REQ-2135), not a node's row."""
        return isinstance(expr, Variable) and expr.name in self._term_vars

    def _row_columns(self, held_in: str, nm: NodeMapping) -> list[exp.Column]:
        """A node's row as the columns a grouping names: PostgreSQL groups by no row's star."""
        return [exp.column(c, table=held_in, quoted=True) for c in self._node_columns(nm)]

    def _build_with_select_items(self, items: list[ReturnItem]) -> list[exp.Expr]:
        exprs: list[exp.Expr] = []
        split = self._carried_columns(items)
        grouped = any(_has_aggregate(i.expression) for i in items)
        for item in items:
            expr = item.expression
            alias = item.alias
            bare = expr.name if isinstance(expr, Variable) else None
            if bare is not None and bare in self._term_vars:
                # REQ-2135: a variable a triple binds is the column of its term.
                term = self._term_vars[bare].copy()
                exprs.append(exp.alias_(term, alias or bare, quoted=True))
                continue
            if bare is not None and (alias or bare) in split:
                held_in = self._var_table[bare][0]
                key = alias or bare
                exprs.extend(
                    exp.alias_(exp.column(c, table=held_in, quoted=True), f"{key}.{c}", quoted=True)
                    for c in split[key]
                )
                continue
            if bare is not None and self._is_union_value(bare):
                # A node or an edge a union of every relationship carries is its value column (an
                # edge's own properties beside it), never a table's row.
                held_in = (
                    self._var_table[bare][0]
                    if bare in self._cte_sources
                    else self._all_rels_var_alias.get(
                        bare, self._all_rels_alias or self._all_rels_name
                    )
                )
                key = alias or bare
                exprs.append(exp.alias_(exp.column(bare, table=held_in), key, quoted=True))
                if bare in self._all_rels_rel_vars:
                    exprs.append(
                        exp.alias_(
                            self._edge_properties(bare, held_in),
                            edge_properties_column(key),
                            quoted=True,
                        )
                    )
                continue
            if bare is not None and self._is_typed_rel(bare):
                # A relationship between labelled nodes goes on as its value, as one a union of
                # every relationship carries (its own properties beside it): a later pattern
                # matches it again by it (translator_every_rel).
                key = alias or bare
                value = self._typed_rel_value(bare)
                absent = self._temporal_context().relationship_absent(bare)
                if absent is not None:
                    # One an OPTIONAL MATCH matched none of goes on as null.
                    none = exp.If(this=absent, true=exp.Null())
                    value = exp.Case(ifs=[none], default=value)
                exprs.append(exp.alias_(value, key, quoted=True))
                exprs.append(
                    exp.alias_(
                        exp.Anonymous(
                            this="JSON_EXTRACT",
                            expressions=[value.copy(), exp.Literal.string("$.properties")],
                        ),
                        edge_properties_column(key),
                        quoted=True,
                    )
                )
                continue
            if bare is not None and bare in self._path_vars and bare not in self._var_table:
                # A path goes on as its object, as RETURN p answers it: its nodes and edges are
                # read here, where the pattern that matched them is in scope.
                path = self._build_path_object(bare)
                exprs.append(exp.alias_(path, alias or bare, quoted=True))
                continue
            if bare is not None and bare in self._var_table:
                expr_text = bare
                held_in, meta = self._var_table[expr_text]
                if expr_text in self._union_columns:
                    # A node of a union of labels goes on as its union's columns, read by name.
                    exprs.append(exp.Column(this=exp.Star(), table=exp.Identifier(this=held_in)))
                    continue
                if expr_text in self._cte_sources and meta is None:
                    # A value an earlier WITH carries: one column of that WITH's rows.
                    carried = exp.column(expr_text, table=held_in, quoted=True)
                    exprs.append(exp.alias_(carried, alias or expr_text, quoted=True))
                    # A map literal goes on with the columns its keys are read from (#287).
                    keys = self._map_vars.get(expr_text)
                    if keys is not None:
                        self._map_vars[alias or expr_text] = keys
                        exprs.extend(
                            exp.alias_(
                                exp.column(
                                    map_key_column(expr_text, n), table=held_in, quoted=True
                                ),
                                map_key_column(alias or expr_text, n),
                                quoted=True,
                            )
                            for n in sorted(keys.values())
                        )
                    continue
                if meta is None and held_in in self._unwind_aliases:
                    # An UNWIND's or a CALL's variable is one column of its source, not a row.
                    exprs.append(
                        exp.alias_(self._parse_expr(expr), alias or expr_text, quoted=True)
                    )
                    continue
                if grouped and isinstance(meta, NodeMapping):
                    exprs.extend(self._row_columns(held_in, meta))
                    continue
                # The node's row goes on as its columns: a new name (WITH a AS b) is the
                # variable's (_update_var_table_for_with), never an alias of the star, which an
                # engine reads as one column.
                exprs.append(exp.Column(this=exp.Star(), table=exp.Identifier(this=held_in)))
            else:
                parsed = self._parse_expr(expr)
                if alias:
                    exprs.append(exp.alias_(parsed, alias))
                    exprs.extend(self._carried_map_keys(expr, alias))
                else:
                    exprs.append(parsed)
        return exprs

    def _update_var_table_for_with(self, items: list[ReturnItem], cte_name: str) -> None:
        new_var_table: dict[str, tuple[str, Any]] = {}
        kinds: dict[str, str] = {}
        zones: dict[str, str] = {}
        texts: set[str] = set()
        lists: set[str] = set()
        json_lists: set[str] = set()
        json_list_lists: set[str] = set()
        json_values: set[str] = set()
        #: Each relationship between labelled nodes the WITH carries, as its value from here on.
        typed_carried: set[str] = set()
        nulls = {
            i.alias
            for i in items
            if i.alias and isinstance(i.expression, ExprLiteral) and i.expression.kind == "null"
        }
        nothing = {
            i.alias or i.expression.name
            for i in items
            if isinstance(i.expression, Variable) and i.expression.name in self._nothing_vars
        }
        bound_params: dict[str, str] = {}
        map_vars: set[str] = set()
        map_keys: dict[str, dict[str, given_maps.MapKey]] = {}
        map_arrays: dict[str, dict[str, given_maps.MapKey]] = {}
        for i in items:
            name = i.alias or (i.expression.name if isinstance(i.expression, Variable) else None)
            if not name:
                continue
            if isinstance(i.expression, ExprParameter):
                bound_params[name] = i.expression.name
            elif isinstance(i.expression, Variable) and i.expression.name in self._param_vars:
                bound_params[name] = self._param_vars[i.expression.name]
            if isinstance(i.expression, Variable):
                held_as = i.expression.name
                if held_as in self._map_unwind_vars:
                    map_vars.add(name)
                if held_as in self._map_key_types:
                    map_keys[name] = self._map_key_types[held_as]
                if held_as in self._map_array_types:
                    map_arrays[name] = self._map_array_types[held_as]
            elif (collected := self._collected_map(i.expression)) is not None:
                map_arrays[name] = self._map_key_types.get(collected, {})
            elif _collects_maps(i.expression):
                map_arrays[name] = _map_key_types(i.expression, self._temporal_context().value_type)
            given, client_value = self._temporal_context().given_value(i.expression)
            if given and isinstance(client_value, dict):
                map_keys[name] = given_maps.key_types(client_value)
        split = self._carried_nodes(items)
        self._split_carried = {k: (cte_name, c) for k, c in self._carried_columns(items).items()}
        self._term_vars = {
            i.alias or i.expression.name: exp.column(
                i.alias or i.expression.name, table=cte_name, quoted=True
            )
            for i in items
            if isinstance(i.expression, Variable) and i.expression.name in self._term_vars
        }
        carried_paths: set[str] = set()
        union_columns: dict[str, list[str]] = {}
        element_lists: dict[str, str] = {}
        element_types: dict[str, list[str]] = {}
        element_vars: dict[str, str] = {}
        for item in items:
            name = item.alias or (
                item.expression.name if isinstance(item.expression, Variable) else None
            )
            if name and self._temporal_context().is_text(item.expression):
                texts.add(name)
            if name and self._temporal_context().is_list(item.expression):
                lists.add(name)
            if name and (
                _is_mixed_list(item.expression, self._json_list_vars, self._is_graph_element)
                or _comprehends_elements(item.expression)
                or (self._maps_listed(item.expression) or (False,))[0]
            ):
                json_lists.add(name)
            if name and _lists_mixed_lists(
                item.expression, self._json_list_vars, self._json_list_lists, self._is_graph_element
            ):
                json_list_lists.add(name)
            if name and self._temporal_context().is_json_value(item.expression):
                # A value an item of a list of several types is: its JSON, as the list holds it.
                json_values.add(name)
            found = self._temporal_context().temporal_kind(item.expression)
            if name and found is not None:
                kinds[name] = found
                zone = self._temporal_context().temporal_zone(item.expression)
                if zone is not None:
                    zones[name] = zone
            expr = item.expression
            alias = item.alias
            bare = expr.name if isinstance(expr, Variable) else None
            key = alias or (bare if bare is not None else _safe_alias(item.name.strip()))
            held_kind = self._element_list_kind(expr)
            if held_kind is not None:
                element_lists[key] = held_kind
                element_types[key] = self._element_list_types(expr)
            one_kind = self._element_item_kind(expr)
            if one_kind is not None:
                element_vars[key] = one_kind
                if self._endpoint_of(expr) is not None:
                    # What a property read of it takes its type from.
                    element_types[key] = self._endpoint_types(expr)
                elif self._is_as_node(expr):
                    element_types[key] = list(self._lm.nodes)
            if bare is not None and bare in self._union_columns:
                union_columns[key] = self._union_columns[bare]
            if bare is not None and (bare in self._carried_paths or bare in self._path_vars):
                # From here on the path is the column its WITH carries, not its pattern.
                carried_paths.add(key)
            if key in split:
                # Read as its own row of the carried columns, under its own name.
                new_var_table[key] = (key, split[key])
            elif bare is not None and bare in self._var_table:
                original_meta = self._var_table[bare][1]
                new_var_table[key] = (cte_name, original_meta)
                if bare in self._map_array_vars:
                    self._map_array_vars.add(key)
            else:
                new_var_table[key] = (cte_name, None)
                # collect({...}) produces a MAP array — track the alias for UNWIND resolution
                collected = self._collected_map(expr)
                if key and (_collects_maps(expr) or collected in self._map_unwind_vars):
                    self._map_array_vars.add(key)
        for item in items:
            bare = item.expression.name if isinstance(item.expression, Variable) else None
            if bare is not None and self._is_typed_rel(bare):
                # Carried as its value (_build_with_select_items), read on as a union's edge.
                key = item.alias or bare
                self._passthrough_vars.add(key)
                self._all_rels_rel_vars.add(key)
                self._all_rels_var_alias[key] = cte_name
                typed_carried.add(key)
                # What a property read of it takes its type from (translator_union).
                rel_type = self._rel_var_types[bare]
                self._all_rels_mappings.extend(
                    r
                    for r in [
                        *self._lm.relationships.values(),
                        *(r for rs in self._lm.aliases.values() for r in rs),
                    ]
                    if r.rel_type == rel_type and r not in self._all_rels_mappings
                )
                continue
            if bare is None or not self._is_union_value(bare):
                continue
            # Read on from the WITH's rows as the value it carries (translator_every_rel).
            key = item.alias or bare
            self._passthrough_vars.add(key)
            if bare in self._all_rels_rel_vars:
                self._all_rels_rel_vars.add(key)
                if bare in self._value_rels:
                    self._value_rels.add(key)
            else:
                self._all_rels_node_vars.add(key)
                self._all_rels_ends[key] = list(self._all_rels_ends.get(bare, []))
                if bare in self._keyed_ends:
                    self._keyed_ends[key] = self._keyed_ends[bare]
            self._all_rels_var_alias[key] = cte_name
        # A relationship between labelled nodes is, after the WITH, the value it carries, or out
        # of scope: a later pattern naming it binds it anew.
        for name in [*self._rel_var_types]:
            if name in typed_carried or name not in new_var_table:
                self._rel_var_types.pop(name, None)
                self._rel_var_endpoints.pop(name, None)
                self._rel_var_forward_when.pop(name, None)
        for path in carried_paths:
            self._path_vars.pop(path, None)
            self._path_step_either_way.pop(path, None)
            self._optional_paths.discard(path)
        for key in new_var_table:
            # A name the WITH gives a value of its own (WITH [x IN collect(p) | ...] AS p) is no
            # longer the path that pattern named.
            if key not in carried_paths:
                self._path_vars.pop(key, None)
                self._path_step_either_way.pop(key, None)
                self._optional_paths.discard(key)
        # A relationship or node of a union the WITH does not carry is out of scope after it: a
        # later MATCH naming it binds it anew (MATCH (me)-[r1]->() WITH me MATCH (me)-[r1]->()).
        self._all_rels_rel_vars &= set(new_var_table)
        self._all_rels_node_vars &= set(new_var_table)
        self._carried_paths = carried_paths
        self._element_list_vars = element_lists
        self._element_vars = element_vars
        self._element_list_labels = element_types
        self._var_table = new_var_table
        self._union_columns = union_columns
        # The unions a stage draws nodes from, and the type it reads each as, are that stage's.
        self._union_arms, self._union_types = {}, {}
        self._cte_sources = set(new_var_table.keys())
        self._temporal_kinds = kinds
        self._temporal_zones = zones
        self._text_vars = texts
        self._list_vars = lists
        self._json_list_vars = json_lists
        self._json_list_lists = json_list_lists
        self._json_value_vars = json_values
        self._null_vars = nulls
        self._nothing_vars = nothing
        self._param_vars = bound_params
        self._map_unwind_vars = map_vars
        self._map_key_types = map_keys
        self._map_array_types = map_arrays

    def _maps_listed(self, source: CypherExpr) -> tuple[bool, dict[str, given_maps.MapKey]] | None:
        """Where ``source`` is a list of maps -- the client's, one holding map literals, or one a
        WITH collected -- whether each is held as its JSON, and how its keys are read; else
        None."""
        while isinstance(source, Paren):
            source = source.inner
        context = self._temporal_context()
        given, value = context.given_value(source)
        if given:
            listed = isinstance(value, (list, tuple)) and given_maps.holds_map(value)
            return (True, given_maps.key_types(value)) if listed else None
        if isinstance(source, Variable):
            if source.name in self._map_array_vars:
                return False, self._map_array_types.get(source.name, {})
            if source.name in self._map_array_types:
                return True, self._map_array_types[source.name]
            return None
        collected = self._collected_map(source)
        if collected is not None:
            return collected in self._json_value_vars, self._map_key_types.get(collected, {})
        beside = self._given_beside_written(source)
        if beside is not None:
            return True, beside
        if any(isinstance(node, MapLiteral) for node in walk(source)):
            return False, _map_key_types(source, context.value_type)
        return None

    def _given_beside_written(self, source: CypherExpr) -> dict[str, given_maps.MapKey] | None:
        """Where ``source`` is a list of a map the client gives beside maps the statement writes
        ([$row, {k: 5}]), how each key of its maps is read, a key a map lacks null in it; else
        None."""
        if not isinstance(source, ListLiteral):
            return None
        context = self._temporal_context()
        maps: list[tuple[set[str], dict[str, given_maps.MapKey]]] = []
        given_any = written_any = False
        for item in source.items:
            given, value = context.given_value(item)
            if given and isinstance(value, dict):
                given_any = True
                maps.append(({str(k) for k in value}, given_maps.key_types(value)))
            elif isinstance(item, MapLiteral):
                written_any = True
                typed = _map_key_types(ListLiteral(items=[item]), context.value_type)
                maps.append(({k for k, _ in item.entries}, typed))
            else:
                return None
        if not (given_any and written_any):
            return None
        names = {name for held, _ in maps for name in held}
        found = {
            name: given_maps.one_key(
                typed.get(name) if name in held else given_maps.MapKey(None) for held, typed in maps
            )
            for name in names
        }
        return {name: key for name, key in found.items() if key is not None}

    def _collected_map(self, expr: CypherExpr) -> str | None:
        """The variable, a map an UNWIND or the client gives, ``expr`` collects, or None."""
        if not (isinstance(expr, FunctionCall) and expr.name.lower() == "collect"):
            return None
        held = expr.args[0] if len(expr.args) == 1 else None
        if isinstance(held, Variable) and (
            held.name in self._map_unwind_vars or held.name in self._json_value_vars
        ):
            return held.name
        return None

    def _resolve_node_type(self, labels: list[str]) -> tuple[str | None, str | None]:
        """Return (type_name_key, domain_label). Raises on ambiguity.

        Handles all label combinations regardless of order:
          (n:SalesAnalytics:Orders)  — domain + table
          (n:Orders:SalesAnalytics)  — reversed (AND'd, same result)
          (n:Orders)                 — table only (unique or union)
          (n:SalesAnalytics)         — domain only (union over all tables in domain)
          (n:SalesAnalytics_Orders)  — a full type_name: what the system's own lowerings name
                                       (SPARQL's, a bound end's); a statement's own is refused
                                       at parse (mistakes.type_name_label)
        """
        # Normalize labels to canonical case before lookup
        labels = [self._lm.canonical_label(label) for label in labels]
        # Classify each label
        full_type: list[str] = [label for label in labels if label in self._lm.nodes]
        domain_hits: list[str] = [label for label in labels if label in self._lm.domains]
        table_hits: list[str] = [label for label in labels if label in self._lm.nodes_by_table]
        known = set(full_type) | set(domain_hits) | set(table_hits)
        unknown = [label for label in labels if label not in known]
        if unknown:
            # REQ-778: a label no table has is the user's mistake -- even beside one that is
            # known, which would otherwise widen the read to the whole domain.
            raise unknown_label(unknown[0], self._lm)

        # A domain names its own table: a full type name of another domain's table is no match
        # for Domain:Table (REQ-2163: Ontology:Person is the Class, Person the model table).
        if full_type and domain_hits and full_type[0] not in self._lm.domains[domain_hits[0]]:
            full_type = []
            table_hits = table_hits or [label for label in labels if label not in self._lm.domains]
        # A full type_name (e.g. SalesAnalytics_Orders), as a lowering names it
        if full_type:
            if len(full_type) > 1 and all(is_session_node(self._lm.nodes[t]) for t in full_type):
                # A graph session's node of several labels: those of its labels' nodes having
                # them all (REQ-2176).
                return self._lm.node_of_all(full_type), None
            if len(full_type) > 1:
                raise CypherTranslateError(
                    f"Ambiguous labels — multiple full type labels: {full_type}"
                )
            return full_type[0], domain_hits[0] if domain_hits else None

        # Domain + table (any order): intersect to get unique type_name
        if domain_hits and table_hits:
            candidates = self._lm.domain_table_types(domain_hits[0], table_hits[0])
            if len(candidates) == 1:
                return candidates.pop(), domain_hits[0]
            if len(candidates) > 1:
                raise CypherTranslateError(
                    f"Ambiguous: labels {labels} match multiple types: {sorted(candidates)}"
                )
            raise CypherTranslateError(f"No node type found for labels {labels}")

        # Table only: resolve if unambiguous, otherwise build domain-style union
        if table_hits and not domain_hits:
            candidates = self._lm.nodes_by_table[table_hits[0]]
            if len(candidates) == 1:
                return candidates[0], None
            # Ambiguous table label across domains — treat as ad-hoc domain union
            ad_hoc = f"__tbl_{table_hits[0]}__"
            if ad_hoc not in self._lm.domains:
                self._lm = self._lm.with_domain(ad_hoc, candidates)
            return None, ad_hoc

        # Domain only
        if domain_hits:
            return None, domain_hits[0]

        raise unknown_label(labels[0], self._lm)

    def _referenced_var_props(self, var: str) -> list[str]:
        """The property names referenced as ``var.prop`` in the statement, in order: in a
        statement embedded in it (EXISTS { ... }) too, which reads them from this one's row; and
        those read of it under each name a WITH carries it on by (WITH n AS m ... m.prop)."""
        exprs = _statement_exprs(self._ast)
        names = [var]
        for step in self._ast.pipeline:
            if isinstance(step, WithClause):
                names += [
                    i.alias
                    for i in step.items
                    if i.alias
                    and i.alias not in names
                    and isinstance(i.expression, Variable)
                    and i.expression.name in names
                ]
        return list(dict.fromkeys(p for name in names for p in _properties_of(name, exprs)))

    def _required_var_props(self, var: str) -> list[str]:
        """The properties of ``var`` a MATCH's WHERE filters its rows on (_required_properties):
        a node of a type lacking one of them is never matched. An OPTIONAL MATCH's WHERE removes
        no row (REQ-347), so it requires none."""
        wheres = [
            step.where.expression
            for step in self._ast.pipeline
            if isinstance(step, MatchStep)
            and step.where
            and not any(m.optional for m in step.matches)
        ]
        return _required_properties(var, wheres)

    def _node_as_one_value(self, var: str) -> bool:
        """Whether ``var`` is a domain node the statement returns, or a WITH carries, bare: each
        type's arm of its union then carries the node as one JSON value of its own properties, not
        a column for every property of every type -- beside a column for each property the
        statement reads."""
        if var not in self._domain_nodes:
            return False
        if var in self._zero_hop_paths().values():
            # The one node of a path of no hops (MATCH p = (a)): the path's value is the node's.
            return True
        if _properties_read(self._ast, var):
            # keys(n), n[key]: read from the properties its value holds (expr_context).
            return True
        items = [i for s in self._ast.pipeline if isinstance(s, WithClause) for i in s.items]
        if self._ast.return_clause:
            items.extend(self._ast.return_clause.items)
        if any(_held_whole(i.expression, var) for i in items):
            return True
        # collect(n): a list of the nodes themselves (expr_context._agg_node).
        return any(
            isinstance(node, FunctionCall)
            and node.name.lower() == "collect"
            and len(node.args) == 1
            and isinstance(node.args[0], Variable)
            and node.args[0].name == var
            for i in items
            for node in walk(i.expression)
        )

    def _zero_hop_paths(self) -> dict[str, str]:
        """Each path of no hops the statement names (MATCH p = (a)), to its one node's variable."""
        return {
            m.variable: m.pattern.nodes[0].variable
            for s in self._ast.pipeline
            if isinstance(s, MatchStep)
            for m in s.matches
            if m.variable
            and isinstance(m.pattern, PathPattern)
            and not m.pattern.rels
            and m.pattern.nodes[0].variable
        }

    def _reads_value(self, var: str | None) -> bool:
        """Whether the statement reads ``var`` as a value (read_as_value)."""
        return var is not None and read_as_value(var, self._ast)
