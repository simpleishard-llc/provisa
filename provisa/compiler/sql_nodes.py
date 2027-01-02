# Copyright (c) 2026 Kenneth Stott
# Canary: 7c45ab20-8fbd-48e5-913a-46ca4e1886cd
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The GraphQL compiler's SQLGlot node builders: identifiers, columns, bound parameters, a
relationship's join sides and junction hops, and the SELECT parts every compiler module builds
its statement from (REQ-913).

Leaf layer under ``sql_where``, ``sql_selection``, ``sql_gen`` and ``aggregates``: each builds
its SQL as these expressions, never as text. Each node is built exactly as the PostgreSQL reader
(``sql_validator.READ``) reads the SQL the compiler used to write, so governance sees the same
statement.
"""

# Requirements: REQ-913, REQ-1586

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

import sqlglot.expressions as exp

from provisa.compiler.params import ParamCollector, ValueRead
from provisa.compiler.sql_rewrite import _common_cast_type, _types_compatible
from provisa.compiler.sql_types import CompilationContext, JoinMeta, TableMeta, fill_alias

#: The virtual columns (``sql_where._VIRTUAL_COLS``), answered at compile time.
_VIRTUAL_COLS = frozenset({"_name_", "_domain_"})


def ident(name: str) -> exp.Identifier:
    """``name`` as one double-quoted identifier."""
    return exp.to_identifier(name, quoted=True)


def col(name: str, alias: str | None = None) -> exp.Column:
    """The column ``name`` (of ``alias``, when given), both double-quoted."""
    return exp.column(name, table=alias, quoted=True)


def as_(node: exp.Expr, name: str) -> exp.Alias:
    """``node AS "name"``."""
    return exp.Alias(this=node, alias=ident(name))


def table_alias(name: str) -> exp.TableAlias:
    return exp.TableAlias(this=ident(name))


def bare_type(kind: exp.DType) -> exp.DataType:
    """The type ``kind`` as the reader reads its bare name. Built directly: ``exp.DataType.build``
    given a name tokenizes and parses it, once for every value of every role's context."""
    return exp.DataType(this=kind, nested=False)


def str_value(value: str) -> exp.Expr:
    """A string value as the compiler writes it (``sql_rewrite._sql_str_literal``'s
    ``VARCHAR '...'``, which the reader reads as a cast of the literal)."""
    return exp.Cast(this=exp.Literal.string(value), to=bare_type(exp.DType.VARCHAR))


def param(
    collector: ParamCollector,
    value: object,  # object-ok: any bound value
    read: ValueRead | None = None,
) -> exp.Parameter:
    """``value``, as ``read`` makes it, bound as the collector's next positional parameter ($N)."""
    placeholder = collector.add(value, read)
    return exp.Parameter(this=exp.Literal.number(int(placeholder.removeprefix("$"))))


def all_of(conditions: Sequence[exp.Expr]) -> exp.Expr:
    """``a AND b AND c`` as the reader nests it (left-deep). Built by hand: ``exp.and_`` wraps an
    operand that is itself a connective in parentheses, which the written form never had."""
    combined = conditions[0]
    for condition in conditions[1:]:
        combined = exp.And(this=combined, expression=condition)
    return combined


def json_key(base: exp.Expr, key: str, *, scalar: bool) -> exp.Expr:
    """``base -> 'key'`` (``->>`` when ``scalar``). A chained base is parenthesized, as SQLGlot
    writes it (``("a" -> 'b') ->> 'c'``), so the tree reads back as itself from its text."""
    if isinstance(base, (exp.JSONExtract, exp.JSONExtractScalar)):
        base = exp.Paren(this=base)
    path = exp.JSONPath(expressions=[exp.JSONPathRoot(), exp.JSONPathKey(this=key)])
    kind = exp.JSONExtractScalar if scalar else exp.JSONExtract
    return kind(this=base, expression=path, only_json_types=True)


def json_object(pairs: list[exp.JSONKeyValue]) -> exp.JSONObject:
    """``json_object(pairs)``. A name given twice is one member, the last one's value in the first
    one's place: the object is the answer's as it is (REQ-2404)."""
    named = {pair.this.this: pair for pair in pairs}
    return exp.JSONObject(expressions=list(named.values()), return_type=False, encoding=False)


def key_value(key: str, value: exp.Expr) -> exp.JSONKeyValue:
    """``KEY 'key' VALUE value`` of a json_object."""
    return exp.JSONKeyValue(this=exp.Literal.string(key), expression=value)


def empty_json_list() -> exp.Cast:
    """``CAST('[]' AS JSON)`` (:data:`EMPTY_JSON_LIST`)."""
    return exp.Cast(this=exp.Literal.string("[]"), to=bare_type(exp.DType.JSON))


def select(
    expressions: Sequence[exp.Expr],
    from_: exp.Expr,
    *,
    joins: list[exp.Join] | None = None,
    where: exp.Expr | None = None,
    group: Sequence[exp.Expr] | None = None,
    order: Sequence[exp.Ordered] | None = None,
    limit: exp.Expr | None = None,
    offset: exp.Expr | None = None,
    distinct: exp.Distinct | None = None,
) -> exp.Select:
    """A SELECT of its parts, set directly (the builder methods would combine a where with
    ``exp.and_`` and parse any text they are given)."""
    node = exp.Select(expressions=list(expressions), from_=exp.From(this=from_))
    if distinct is not None:
        node.set("distinct", distinct)
    if joins:
        node.set("joins", joins)
    if where is not None:
        node.set("where", exp.Where(this=where))
    if group:
        node.set("group", exp.Group(expressions=list(group)))
    if order:
        node.set("order", exp.Order(expressions=list(order)))
    if limit is not None:
        node.set("limit", exp.Limit(expression=limit))
    if offset is not None:
        node.set("offset", exp.Offset(expression=offset))
    return node


def subquery(query: exp.Query, alias: str) -> exp.Subquery:
    """``(query) "alias"``."""
    return exp.Subquery(this=query, alias=table_alias(alias))


def left_join(this: exp.Expr, on: exp.Expr) -> exp.Join:
    return exp.Join(this=this, side="LEFT", on=on)


def named_row(columns: Sequence[tuple[str, exp.Expr]]) -> exp.Struct:
    """A record of ``columns``, each by its name: an engine's own struct, which PostgreSQL has as
    the whole row of a query of them (``transpile.postgres_rows``)."""
    return exp.Struct(
        expressions=[exp.PropertyEQ(this=ident(name), expression=value) for name, value in columns]
    )


def distinct_on(columns: Sequence[exp.Expr]) -> exp.Distinct:
    return exp.Distinct(on=exp.Tuple(expressions=list(columns)))


def table_node(meta: TableMeta, use_catalog: bool, alias: str | None = None) -> exp.Table:
    """The table ``meta`` names (``sql_rewrite._table_ref``), under ``alias``. A table whose
    ``schema.table`` names another table (``TableMeta.named_by_catalog``) is named with its
    catalog whatever ``use_catalog`` says (REQ-039, REQ-1366)."""
    node = exp.Table(
        this=ident(meta.table_name),
        db=ident(meta.schema_name),
        catalog=ident(meta.catalog_name) if use_catalog or meta.named_by_catalog else None,
    )
    if alias is not None:
        node.set("alias", table_alias(alias))
    return node


def join_column(alias: str | None, column: str, my_type: str, other_type: str) -> exp.Expr:
    """A join key column, cast where the two sides' types are incompatible
    (``sql_rewrite._join_column_expr_for``)."""
    node: exp.Expr = col(column, alias)
    if not _types_compatible(my_type, other_type):
        node = exp.Cast(this=node, to=exp.DataType.build(_common_cast_type(my_type, other_type)))
    return node


def aliased(side: exp.Expr, alias: str) -> exp.Expr:
    """A join's computed side (``source_expr``/``target_expr``, a tree with an alias hole) read
    under ``alias``, the alias double-quoted (:func:`sql_types.fill_alias`)."""
    return fill_alias(side, alias)


@dataclass(frozen=True)
class Hop:  # REQ-1586
    """A junction-backed relationship's two hops (``sql_where.JunctionHop``) as nodes. Each use
    takes copies: one node is in one place of a tree."""

    via: exp.Table
    to_target: exp.Expr
    to_source: exp.Expr
    joined: exp.Expr
    source_keys: tuple[tuple[exp.Expr, exp.Expr], ...]
    type_filter: exp.Expr | None

    def _on_via(self, condition: exp.Expr) -> exp.Expr:
        if self.type_filter is None:
            return condition.copy()
        return exp.And(this=condition.copy(), expression=self.type_filter.copy())

    def from_joins(self) -> list[exp.Join]:
        """The junction joined to the target (``JunctionHop.from_clause``)."""
        return [exp.Join(this=self.via.copy(), on=self._on_via(self.to_target))]

    def left_joins(self, target: exp.Expr) -> list[exp.Join]:
        """The junction left-joined to the source's row, then ``target`` to the junction
        (``JunctionHop.left_joins``)."""
        return [
            left_join(self.via.copy(), self._on_via(self.to_source)),
            left_join(target, self.to_target.copy()),
        ]


def join_sides(
    join_meta: JoinMeta,
    source_alias: str,
    target_alias: str,
    ctx: CompilationContext,
    source_table_id: int,
) -> tuple[exp.Expr, exp.Expr]:
    """The two sides of a relationship's join condition (``sql_where.join_exprs``), as nodes: its
    source's value (a column of ``source_alias``, an administrator's expression, a constant or a
    virtual column) and its target's."""
    if join_meta.source_expr is not None:
        source = aliased(ctx.written_side(source_table_id, join_meta.source_expr), source_alias)
    else:
        source = _source_side(join_meta, source_alias, source_table_id, ctx)
    return source, _target_side(join_meta, target_alias, ctx)


def _source_side(
    join_meta: JoinMeta, parent_alias: str, parent_table_id: int, ctx: CompilationContext
) -> exp.Expr:
    """A relationship's source side of its join condition, other than an administrator's
    source expression (:func:`join_sides`)."""
    if join_meta.source_constant is not None:
        if isinstance(join_meta.source_constant, str):
            return str_value(join_meta.source_constant)
        return exp.Literal.number(join_meta.source_constant)
    if join_meta.source_column in _VIRTUAL_COLS:
        return str_value(
            (ctx.virtual_columns.get(parent_table_id) or {}).get(join_meta.source_column, "")
        )
    if join_meta.source_json_key:
        as_json = exp.Cast(
            this=col(ctx.written(parent_table_id, join_meta.source_column), parent_alias),
            to=bare_type(exp.DType.JSON),
        )
        return json_key(as_json, join_meta.source_json_key, scalar=True)
    return join_column(
        parent_alias,
        ctx.written(parent_table_id, join_meta.source_column),
        join_meta.source_column_type,
        join_meta.target_column_type,
    )


def _target_side(join_meta: JoinMeta, alias: str, ctx: CompilationContext) -> exp.Expr:
    """A nested relationship's target side of its join condition."""
    if join_meta.target_expr is not None:
        return aliased(ctx.written_side(join_meta.target.table_id, join_meta.target_expr), alias)
    if join_meta.target_column in _VIRTUAL_COLS:
        return str_value(
            (ctx.virtual_columns.get(join_meta.target.table_id) or {}).get(
                join_meta.target_column, ""
            )
        )
    return join_column(
        alias,
        ctx.written(join_meta.target.table_id, join_meta.target_column),
        join_meta.target_column_type,
        join_meta.source_column_type,
    )
