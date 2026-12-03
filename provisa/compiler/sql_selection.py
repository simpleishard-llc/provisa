# Copyright (c) 2026 Kenneth Stott
# Canary: 904fdd9e-fb95-4daf-adf0-29e56059fec4
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Lateral-join, aggregate-subquery, and nested-JSON selection builders for sql_gen.

Depends on sql_where (WHERE/ORDER BY + field-arg helpers) and the sql_rewrite/
sql_types leaves; never calls back into sql_gen's root-field compiler.

REQ-913 (amended 2026-12-02): every builder here returns SQLGlot expressions, built with the
expression builders (``exp.column``, ``exp.Select`` ...): the statement is handed to the pipeline
as the tree it is (``CompiledQuery.statement_tree``), never written as text and parsed again. Each
node is built exactly as the PostgreSQL reader (``sql_validator.READ``) reads the SQL the compiler
used to write, so governance sees the same statement.
"""

from __future__ import annotations

import functools
from collections.abc import Sequence
from dataclasses import dataclass

import sqlglot
import sqlglot.expressions as exp
from graphql import (
    FieldNode,
)

from provisa.compiler.params import ParamCollector
from provisa.core.source_type_descriptor import types_with
from provisa.compiler.sql_types import (
    ColumnRef,
    CompilationContext,
    JoinMeta,
    StatementSources,
    TableMeta,
    registered_type,
)
from provisa.compiler.sql_rewrite import (
    _common_cast_type,
    _table_ref,
    _types_compatible,
    travel_ref,
)

from provisa.compiler.sql_where import (
    _VIRTUAL_COLS,
    _compile_order_by,
    _compile_where,
    _explicit_limit,
    _extract_non_negative_int,
    _field_args,
    _below_takes_lateral_args,
    _grouped_read_refuses,
    _has_lateral_force_args,
    _joins_row_level_to_one,
    JunctionHop,
    RelationshipConditions,
    junction_hop,
    where_names_relationship,
)


# --- Nodes ---------------------------------------------------------------------------------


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


def str_value(value: str) -> exp.Expr:
    """A string value as the compiler writes it (``sql_rewrite._sql_str_literal``'s
    ``VARCHAR '...'``, which the reader reads as a cast of the literal)."""
    return exp.Cast(this=exp.Literal.string(value), to=exp.DataType.build("VARCHAR"))


def param(collector: ParamCollector, value: object) -> exp.Parameter:  # object-ok: any bound value
    """``value`` bound as the collector's next positional parameter ($N)."""
    placeholder = collector.add(value)
    return exp.Parameter(this=exp.Literal.number(int(placeholder.removeprefix("$"))))


def all_of(conditions: list[exp.Expr]) -> exp.Expr:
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
    return exp.JSONObject(expressions=pairs, return_type=False, encoding=False)


def key_value(key: str, value: exp.Expr) -> exp.JSONKeyValue:
    """``KEY 'key' VALUE value`` of a json_object."""
    return exp.JSONKeyValue(this=exp.Literal.string(key), expression=value)


def empty_json_list() -> exp.Cast:
    """``CAST('[]' AS JSON)`` (:data:`EMPTY_JSON_LIST`)."""
    return exp.Cast(this=exp.Literal.string("[]"), to=exp.DataType.build("JSON"))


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


def distinct_on(columns: Sequence[exp.Expr]) -> exp.Distinct:
    return exp.Distinct(on=exp.Tuple(expressions=list(columns)))


def table_node(meta: TableMeta, use_catalog: bool, alias: str | None = None) -> exp.Table:
    """The table ``meta`` names (``sql_rewrite._table_ref``), under ``alias``."""
    node = exp.Table(
        this=ident(meta.table_name),
        db=ident(meta.schema_name),
        catalog=ident(meta.catalog_name) if use_catalog else None,
    )
    if alias is not None:
        node.set("alias", table_alias(alias))
    return node


def relation(
    meta: TableMeta,
    use_catalog: bool,
    field_node: FieldNode,
    variables: dict | None,
    alias: str | None = None,
) -> exp.Table:
    """The table ``meta`` names, read at the time its field's ``as_of`` / ``as_recorded`` say
    (REQ-1163, ``sql_rewrite.travel_ref``), under ``alias``."""
    travels = any(a.name.value in ("as_of", "as_recorded") for a in field_node.arguments or ())
    if not travels:
        return table_node(meta, use_catalog, alias)
    node = sql_text(travel_ref(_table_ref(meta, use_catalog), field_node, variables), exp.Table)
    assert isinstance(node, exp.Table)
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


def sql_text(text: str, into: type[exp.Expr] | None = None) -> exp.Expr:
    """A fragment another compiler module still writes as text, read into its node.

    The bridge of the GraphQL compiler's AST conversion (REQ-913, ast-graphql-compiler): the
    WHERE and ORDER BY of ``sql_where``, its relationship join sides and junction hops, the
    cursor's page condition and a time-travel reference are text until those modules build
    expressions; this one site reads each, and goes with the last of them."""
    from provisa.compiler.sql_validator import READ

    return sqlglot.parse_one(text, read=READ, into=into)


@functools.lru_cache(maxsize=1024)
def _alias_template(template: str) -> exp.Expr:
    # REQ-913: admin-rule an administrator's relationship expression with its {alias} hole, read
    # once per expression (memoized) and the alias set as a node per use (``aliased``).
    return sql_text(template.replace("{alias}", _ALIAS_HOLE))


#: The hole an administrator's relationship expression has for its table's alias.
_ALIAS_HOLE = "__provisa_alias__"


def aliased(template: str, alias: str) -> exp.Expr:
    """An administrator's relationship expression (a join's ``source_expr``/``target_expr``) with
    its ``{alias}`` hole filled by ``alias``, as a node. The node walk sets the table of each
    column the hole qualifies (``Expression.transform`` was considered: it rebuilds every node of
    the expression for a change to a few columns' table)."""
    node = _alias_template(template).copy()
    for column in node.find_all(exp.Column):
        if column.table == _ALIAS_HOLE:
            column.set("table", ident(alias))
    return node


def order_items(
    order_by_list: list[dict],
    alias: str | None,
    table_id: int | None = None,
    exposed_to_physical: dict | None = None,
    reverse: bool = False,
) -> list[exp.Ordered]:
    """``sql_where._compile_order_by``'s ORDER BY items, one node each: each item is compiled on
    its own (one column, one direction) and read as an ordered term."""
    items: list[exp.Ordered] = []
    for item in order_by_list:
        for name, direction in item.items():
            singles = (
                [{name: {k: v}} for k, v in direction.items()]
                if isinstance(direction, dict)
                else [{name: direction}]
            )
            for single in singles:
                text = _compile_order_by([single], alias, table_id, exposed_to_physical, reverse)
                items.append(sql_text(text, exp.Ordered))  # pyright: ignore[reportArgumentType]
    return items


def where_node(*args: object, **kwargs: object) -> exp.Expr:  # object-ok: _compile_where's
    """``sql_where._compile_where``'s condition, as a node."""
    return sql_text(_compile_where(*args, **kwargs))  # pyright: ignore[reportArgumentType]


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


def hop_nodes(
    join_meta: JoinMeta,
    source_alias: str,
    target_alias: str,
    use_catalog: bool,
    sources: StatementSources,
) -> Hop | None:
    """``sql_where.junction_hop`` (the junction added to ``sources``) as nodes; None for a
    relationship with no junction."""
    hop = junction_hop(join_meta, source_alias, target_alias, use_catalog, sources)
    if hop is None:
        return None
    return _hop_of(hop, join_meta, target_alias, use_catalog)


def _hop_of(hop: JunctionHop, join_meta: JoinMeta, target_alias: str, use_catalog: bool) -> Hop:
    assert join_meta.via is not None
    return Hop(
        # The junction under junction_hop's alias for it (``<target>_via``).
        via=table_node(join_meta.via.table, use_catalog, f"{target_alias}_via"),
        to_target=sql_text(hop.to_target),
        to_source=sql_text(hop.to_source),
        joined=sql_text(hop.joined),
        source_keys=tuple((sql_text(v), sql_text(s)) for v, s in hop.source_keys),
        type_filter=sql_text(hop.type_filter) if hop.type_filter is not None else None,
    )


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
        source = aliased(join_meta.source_expr, source_alias)
    else:
        source = _source_side(join_meta, source_alias, source_table_id, ctx)
    return source, _target_side(join_meta, target_alias, ctx)


# --- Builders ------------------------------------------------------------------------------


def _lateral_join(
    field_node: FieldNode,
    join_meta: JoinMeta,
    join_alias: str,
    src_expr: exp.Expr,
    collector: ParamCollector,
    variables: dict | None,
    use_catalog: bool,
    exposed_to_physical: dict | None = None,
    relationships: RelationshipConditions | None = None,
    column_types: dict[int, list[tuple[str, str]]] | None = None,
    hop: Hop | None = None,
) -> exp.Join:
    """``relationships`` are the target's: a where stating a relationship's condition is compiled
    to EXISTS correlated with the target's rows, read here under the join's alias (REQ-2136).
    ``column_types`` types the where's comparison values (``sql_where._compile_where``).
    ``hop`` is a junction-backed relationship's two hops (REQ-1586): the target's rows are those
    its junction rows correlated with the source name, read with the junction beside them, so
    every column of the target is read under the join's alias."""
    args = _field_args(field_node, variables)
    _tid = join_meta.target.table_id
    _e2p = exposed_to_physical or {}
    if join_meta.target_expr is not None:
        _lat_tgt_expr = aliased(join_meta.target_expr, join_alias)
    else:
        _lat_tgt_expr = join_column(
            None,
            join_meta.target_column,
            join_meta.target_column_type,
            join_meta.source_column_type,
        )
    # A where naming a relationship correlates with the target's rows.
    related = (
        relationships is not None
        and "where" in args
        and where_names_relationship(args["where"], relationships.ctx, relationships.type_name)
    )
    # Beside a junction, a bare column could be the junction's: the target's are qualified.
    qualifier = join_alias if hop is not None else None
    # REQ-1163: a target read at its own time keeps it under the join's alias. The rows are always
    # read under it: the star is expanded by its table's alias, and a table with no alias of its
    # own expands under a physical name the statement's FROM no longer holds once it is renamed.
    target = relation(join_meta.target, use_catalog, field_node, variables, join_alias)
    distinct = None
    if "distinct_on" in args:
        distinct_cols = args["distinct_on"]
        if isinstance(distinct_cols, str):
            distinct_cols = [distinct_cols]
        distinct = distinct_on([col(_e2p.get((_tid, c), c), qualifier) for c in distinct_cols])
    if hop is not None:
        star: exp.Expr = exp.Column(this=exp.Star(), table=ident(join_alias))
        joins = hop.from_joins()
        condition = hop.to_source.copy()
    else:
        star = exp.Star()
        joins = []
        condition = exp.EQ(this=_lat_tgt_expr, expression=src_expr)
    if "where" in args:
        where = where_node(
            args["where"],
            collector,
            join_alias if related else qualifier,
            None,
            _tid,
            exposed_to_physical,
            relationships if related else None,
            column_types,
        )
        condition = exp.And(this=condition, expression=exp.Paren(this=where))
    order = None
    if "order_by" in args:
        order_by_val = args["order_by"]
        if isinstance(order_by_val, dict):
            order_by_val = [order_by_val]
        order = order_items(order_by_val, qualifier, _tid, exposed_to_physical)
    limit = None
    limit_value = args.get("limit", join_meta.default_limit)
    if limit_value is not None:
        limit = param(collector, _extract_non_negative_int(limit_value, "limit"))
    offset = None
    if "offset" in args:
        offset = param(collector, _extract_non_negative_int(args["offset"], "offset"))
    rows = select(
        [star],
        target,
        joins=joins,
        where=condition,
        order=order,
        limit=limit,
        offset=offset,
        distinct=distinct,
    )
    # As the reader reads ``LATERAL (...) "alias"``: the alias is the lateral's, not its subquery's.
    lateral = exp.Lateral(
        this=exp.Subquery(this=rows), view=False, outer=False, alias=table_alias(join_alias)
    )
    return left_join(lateral, exp.true())


def _extract_json_blob_kv(sels, blob_base: exp.Expr) -> list[exp.JSONKeyValue]:
    """Recursively build KEY/VALUE pairs by extracting fields from a JSON blob column."""
    pairs: list[exp.JSONKeyValue] = []
    for ss in sels:
        if not isinstance(ss, FieldNode):
            continue
        sn = ss.name.value
        sk = ss.alias.value if ss.alias else sn
        if ss.selection_set:
            sub_pairs = _extract_json_blob_kv(
                ss.selection_set.selections, json_key(blob_base.copy(), sn, scalar=False)
            )
            if sub_pairs:
                pairs.append(key_value(sk, json_object(sub_pairs)))
        else:
            pairs.append(key_value(sk, json_key(blob_base.copy(), sn, scalar=True)))
    return pairs


def _build_rel_json_kv(
    selections,
    ctx: CompilationContext,
    type_name: str,
    table_meta: TableMeta,
    table_alias: str,
    use_catalog: bool,
    alias_counter: int,
    sources: StatementSources,
    variables: dict | None,
    joins: list[exp.Join],
    json_text: set[str] | None = None,
    key_prefix: str = "",
    *,
    collector: ParamCollector,
) -> tuple[list[exp.JSONKeyValue], int]:
    """Build the KEY/VALUE pairs of json_object(KEY k VALUE v, ...) for a relationship.

    Returns (pairs, alias_counter). A nested relationship is its own grouped read
    (``rel_read``), left-joined to ``table_alias``'s rows by appending to ``joins``; its value is
    the read's column. SQL-standard json_object, which sqlglot transpiles to the engine.
    ``json_text`` collects the key paths (under ``key_prefix``) whose value is JSON an engine
    may embed as text: a nested relationship, a declared object -- each always an object, an
    array or null, so a string there is the engine's text of one (REQ-1867, ColumnRef.json_text).
    A json or jsonb column is not among them: the engine embeds it as the JSON it is, a JSON
    string included.
    """
    kv_pairs: list[exp.JSONKeyValue] = []
    for sel in selections:
        if not isinstance(sel, FieldNode):
            continue
        name = sel.name.value
        key = sel.alias.value if sel.alias else name
        join_key = (type_name, name)

        if join_key in ctx.joins:
            if not sel.selection_set:
                continue
            sub_join_meta = ctx.joins[join_key]
            sub_alias = f"t{alias_counter}"
            alias_counter += 1
            sources.add_table(sub_join_meta.target)
            sub_src, sub_tgt = join_sides(
                sub_join_meta, table_alias, sub_alias, ctx, table_meta.table_id
            )
            sub_value, sub_join, alias_counter = grouped_read(
                sel,
                sub_join_meta,
                ctx,
                sub_alias,
                sub_src,
                sub_tgt,
                hop_nodes(sub_join_meta, table_alias, sub_alias, use_catalog, sources),
                use_catalog,
                alias_counter,
                sources,
                variables,
                json_text=json_text,
                key_prefix=f"{key_prefix}{key}.",
                collector=collector,
            )
            joins.append(sub_join)
            if json_text is not None:
                json_text.add(f"{key_prefix}{key}")
            kv_pairs.append(key_value(key, sub_value))
        else:
            if sel.selection_set and (table_meta.table_id, name) in ctx.gql_json_columns:
                sub_kv = _extract_json_blob_kv(sel.selection_set.selections, col(name, table_alias))
                if sub_kv:
                    kv_pairs.append(key_value(key, json_object(sub_kv)))
                    if json_text is not None:
                        json_text.add(f"{key_prefix}{key}")
            elif name == "__typename":  # the object's GraphQL type, not a column
                kv_pairs.append(key_value(key, str_value(type_name)))
            else:
                phys_col = ctx.exposed_to_physical.get((table_meta.table_id, name), name)
                sql_col = ctx.physical_to_sql.get((table_meta.table_id, phys_col), phys_col)
                kv_pairs.append(key_value(key, col(sql_col, table_alias)))

    return kv_pairs, alias_counter


#: A list field with no rows is [], never null: json_agg of no rows is NULL (#286). Each engine's
#: transpile reads this literal as an empty JSON array (Trino: transpile.py).
EMPTY_JSON_LIST = "CAST('[]' AS JSON)"

#: The columns of a relationship's grouped read (``rel_read``): its join key, one per key column
#: (_key0, _key1, ...), and the field's JSON value.
READ_KEY = "_key"
READ_VALUE = "_value"
#: A row's place among its key's rows, in a read that keeps the head of each key's rows, and the
#: derived table of those numbered rows.
READ_ROW = "_row"
READ_ROWS = "_rows"


def empty_list_if_none(value: exp.Expr) -> exp.Coalesce:
    """``COALESCE(value, CAST('[]' AS JSON))``: a list field's value, [] for no rows."""
    return exp.Coalesce(this=value, expressions=[empty_json_list()])


def _empty_list_if_none(subquery_sql: str) -> str:
    """:func:`empty_list_if_none` for a caller still writing text (``aggregates``, until the
    ast-graphql-compiler job's aggregates part builds expressions)."""
    return empty_list_if_none(sql_text(subquery_sql)).sql(dialect="postgres")


def when_joined(node: exp.Expr, joined: exp.Expr | None) -> exp.Expr:
    """``node`` -- a value a joined row does not hold itself (a list nested in it, a literal) --
    null when no row joined: ``joined`` is its join's condition, null when the row is absent.
    The encoder answers a to-many row of nulls as no element, a to-one as null (J1218)."""
    if joined is None:
        return node
    return exp.Case(ifs=[exp.If(this=joined.copy(), true=node)])


def grouped_read(
    sel: FieldNode,
    join_meta: JoinMeta,
    ctx: CompilationContext,
    target_alias: str,
    src_expr: exp.Expr,
    tgt_expr: exp.Expr,
    hop: Hop | None,
    use_catalog: bool,
    alias_counter: int,
    sources: StatementSources,
    variables: dict | None,
    json_text: set[str] | None = None,
    key_prefix: str = "",
    *,
    collector: ParamCollector,
) -> tuple[exp.Expr, exp.Join, int]:
    """A relationship field as one grouped read of its target, joined back by key: every engine
    reads it so, none correlates a subquery with the outer row (#362).

    The read holds one row per join key -- the key and the field's JSON value -- so the LEFT
    JOIN that brings it to the source's rows repeats none of them, and a source row with no
    match reads NULL, as the subquery it replaces did:

    many-to-one, one-to-one → the head of each key's matched rows (ROW_NUMBER, as LIMIT 1
        took one), its json_object.
    one-to-many → json_agg(json_object(...)) of each key's rows; with a list cap (an explicit
        limit or the relationship's default), the first ``n`` of each key's rows (ROW_NUMBER),
        as LIMIT n took them. A key with no rows is no row of the read: the field is [].

    The governed WHERE of the target moves with the read, as it governs every table reference.
    A junction-backed relationship (REQ-1586) reads its target beside its junction, keyed by the
    junction's source columns. Nested relationships are reads of their own, joined inside this
    one. Returns (the field's value, the LEFT JOIN that reads it, alias_counter)."""
    assert sel.selection_set is not None
    target = relation(join_meta.target, use_catalog, sel, variables, target_alias)
    from_joins: list[exp.Join] = []
    if hop is not None:
        from_joins = hop.from_joins()
        keys = [(inner.copy(), outer.copy()) for inner, outer in hop.source_keys]
    else:
        keys = [(tgt_expr, src_expr)]
    # REQ-2174: the field's where keeps the target's rows the read groups, as the lateral join
    # applied it; the target's columns are read under its alias (beside the junction and the
    # reads nested in it), and a relationship's condition is an EXISTS correlated with them.
    kept = None
    args = _field_args(sel, variables)
    if "where" in args:
        relationships = RelationshipConditions(
            ctx, join_meta.target.type_name, use_catalog, sources
        )
        related = where_names_relationship(args["where"], ctx, join_meta.target.type_name)
        kept = where_node(
            args["where"],
            collector,
            target_alias,
            None,
            join_meta.target.table_id,
            ctx.exposed_to_physical,
            relationships if related else None,
            ctx.aggregate_columns,
        )
    inner_joins: list[exp.Join] = []
    kv_pairs, alias_counter = _build_rel_json_kv(
        sel.selection_set.selections,
        ctx,
        join_meta.target.type_name,
        join_meta.target,
        target_alias,
        use_catalog,
        alias_counter,
        sources,
        variables,
        inner_joins,
        json_text=json_text,
        key_prefix=key_prefix,
        collector=collector,
    )
    jbo = json_object(kv_pairs)
    key_names = [f"{READ_KEY}{i}" for i in range(len(keys))]

    def keyed() -> list[exp.Expr]:
        return [as_(inner.copy(), name) for (inner, _), name in zip(keys, key_names)]

    def partition() -> list[exp.Expr]:
        return [inner.copy() for inner, _ in keys]

    def key_columns(table: str | None = None) -> list[exp.Expr]:
        return [col(name, table) for name in key_names]

    def rows_of(values: list[exp.Expr], **parts: object) -> exp.Select:  # object-ok: parts
        return select(
            values,
            target,
            joins=[*from_joins, *inner_joins],
            where=kept,
            **parts,  # pyright: ignore[reportArgumentType]
        )

    def numbered() -> exp.Select:
        number = exp.Window(this=exp.RowNumber(), partition_by=partition(), over="OVER")
        return rows_of([*keyed(), as_(jbo, READ_VALUE), as_(number, READ_ROW)])

    cardinality = join_meta.cardinality
    if cardinality in ("many-to-one", "one-to-one"):
        read = select(
            [*key_columns(), col(READ_VALUE)],
            subquery(numbered(), READ_ROWS),
            where=exp.EQ(this=col(READ_ROW), expression=exp.Literal.number(1)),
        )
    elif cardinality == "one-to-many":
        limit = _explicit_limit(sel, variables) or join_meta.default_limit
        if limit is None:
            read = rows_of(
                [*keyed(), as_(exp.JSONArrayAgg(this=jbo), READ_VALUE)], group=partition()
            )
        else:
            read = select(
                [
                    *key_columns(),
                    as_(exp.JSONArrayAgg(this=col(READ_VALUE, READ_ROWS)), READ_VALUE),
                ],
                subquery(numbered(), READ_ROWS),
                where=exp.LTE(this=col(READ_ROW), expression=exp.Literal.number(limit)),
                group=key_columns(),
            )
    else:
        raise ValueError(f"unhandled relationship cardinality {cardinality!r}")
    read_alias = f"{target_alias}_read"
    on = all_of(
        [
            exp.EQ(this=col(name, read_alias), expression=outer)
            for (_, outer), name in zip(keys, key_names)
        ]
    )
    field_value: exp.Expr = col(READ_VALUE, read_alias)
    if cardinality == "one-to-many":
        field_value = empty_list_if_none(field_value)
    return field_value, left_join(subquery(read, read_alias), on), alias_counter


def rel_read(
    sel: FieldNode,
    join_meta: JoinMeta,
    ctx: CompilationContext,
    target_alias: str,
    src_expr: str,
    tgt_expr: str,
    hop: JunctionHop | None,
    use_catalog: bool,
    alias_counter: int,
    sources: StatementSources,
    variables: dict | None,
    json_text: set[str] | None = None,
    key_prefix: str = "",
    *,
    collector: ParamCollector,
) -> tuple[str, str, int]:
    """:func:`grouped_read` for a caller still writing text (``aggregates``, until the
    ast-graphql-compiler job's aggregates part builds expressions): its join sides and hop are
    read into nodes, and the field's value and its LEFT JOIN written back as text."""
    value, join, alias_counter = grouped_read(
        sel,
        join_meta,
        ctx,
        target_alias,
        sql_text(src_expr),
        sql_text(tgt_expr),
        _hop_of(hop, join_meta, target_alias, use_catalog) if hop is not None else None,
        use_catalog,
        alias_counter,
        sources,
        variables,
        json_text=json_text,
        key_prefix=key_prefix,
        collector=collector,
    )
    return value.sql(dialect="postgres"), join.sql(dialect="postgres"), alias_counter


def _build_gql_selection(field_name: str, selection_set) -> str:
    """Serialize a GQL field + its selection_set back to a GQL selection string."""

    def _sels(ss) -> str:
        parts = []
        for sel in ss.selections:
            if not isinstance(sel, FieldNode):
                continue
            sn = sel.name.value
            if sel.selection_set:
                parts.append(f"{sn} {{ {_sels(sel.selection_set)} }}")
            else:
                parts.append(sn)
        return " ".join(parts)

    return f"{field_name} {{ {_sels(selection_set)} }}"


def emit_json_columns(
    sels,
    json_base: exp.Expr,
    col_prefix: str,
    nesting: str,
    table_alias: str | None,
    cardinality: str | None,
    select_parts: list[exp.Expr],
    columns: list[ColumnRef],
) -> None:
    """A GraphQL OBJECT column stored as JSON, its sub-selections expanded recursively via
    ``->`` / ``->>``: one select column per leaf, named by its path."""
    for ss in sels:
        if not isinstance(ss, FieldNode):
            continue
        sn = ss.name.value
        sk = ss.alias.value if ss.alias else sn
        if ss.selection_set:
            emit_json_columns(
                ss.selection_set.selections,
                json_key(json_base.copy(), sn, scalar=False),
                f"{col_prefix}__{sn}",
                f"{nesting}.{sn}",
                table_alias,
                cardinality,
                select_parts,
                columns,
            )
        else:
            col_alias = f"{col_prefix}__{sn}"
            select_parts.append(as_(json_key(json_base.copy(), sn, scalar=True), col_alias))
            columns.append(
                ColumnRef(
                    alias=table_alias,
                    column=col_alias,
                    field_name=sk,
                    nested_in=nesting,
                    cardinality=cardinality,
                )
            )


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
            this=col(join_meta.source_column, parent_alias), to=exp.DataType.build("JSON")
        )
        return json_key(as_json, join_meta.source_json_key, scalar=True)
    return join_column(
        parent_alias,
        join_meta.source_column,
        join_meta.source_column_type,
        join_meta.target_column_type,
    )


def _target_side(join_meta: JoinMeta, alias: str, ctx: CompilationContext) -> exp.Expr:
    """A nested relationship's target side of its join condition."""
    if join_meta.target_expr is not None:
        return aliased(join_meta.target_expr, alias)
    if join_meta.target_column in _VIRTUAL_COLS:
        return str_value(
            (ctx.virtual_columns.get(join_meta.target.table_id) or {}).get(
                join_meta.target_column, ""
            )
        )
    return join_column(
        alias,
        join_meta.target_column,
        join_meta.target_column_type,
        join_meta.source_column_type,
    )


# complexity-gate: allow-cc=32 reason="relocated verbatim from sql_gen.py; CC is the per-selection nested-relationship dispatch (column vs join vs lateral vs agg-subquery); decomposition is separately-tracked debt"
def _collect_nested_columns(
    selections,
    parent_alias: str,
    parent_type_name: str,
    parent_table: TableMeta,
    nesting_path: str,
    ctx: CompilationContext,
    select_parts: list[exp.Expr],
    columns: list[ColumnRef],
    join_clauses: list[exp.Join],
    sources: StatementSources,
    alias_counter: int,
    use_catalog: bool,
    collector: ParamCollector,
    variables: dict | None,
    cardinality: str | None = None,
    flat: bool = False,
    joined: exp.Expr | None = None,
) -> tuple[int, bool]:
    """Recursively collect columns and JOINs from nested selections. ``joined`` is the condition
    of the join reading ``parent_alias`` (``when_joined``); None for the root's own rows."""
    has_lateral = False
    for nested_sel in selections:
        if not isinstance(nested_sel, FieldNode):
            continue
        nested_name = nested_sel.name.value
        nested_join_key = (parent_type_name, nested_name)

        if nested_join_key in ctx.joins:
            # This nested field is itself a relationship → add another JOIN
            nested_join_meta = ctx.joins[nested_join_key]
            nested_alias = f"t{alias_counter}"
            alias_counter += 1
            sources.add_table(nested_join_meta.target)

            src_expr = _source_side(nested_join_meta, parent_alias, parent_table.table_id, ctx)
            tgt_expr = _target_side(nested_join_meta, nested_alias, ctx)
            # REQ-1586: a junction-backed relationship reaches its rows through its junction.
            hop = hop_nodes(nested_join_meta, parent_alias, nested_alias, use_catalog, sources)
            nested_joined = (
                hop.joined
                if hop is not None
                else exp.EQ(this=tgt_expr.copy(), expression=src_expr.copy())
            )
            nested_key = nested_sel.alias.value if nested_sel.alias else nested_name
            _below = _below_takes_lateral_args(nested_sel, ctx, nested_join_meta.target.type_name)
            _use_agg = (
                not flat
                and not _grouped_read_refuses(nested_sel)
                and not _below
                and not _joins_row_level_to_one(nested_sel, nested_join_meta, ctx)
            )
            if (
                nested_join_meta.default_limit is not None
                or _has_lateral_force_args(nested_sel)
                # A to-many field whose descendants are joined is joined as they are.
                or (_below and nested_join_meta.cardinality == "one-to-many")
            ) and not _use_agg:
                # Each lateral join repeats its parent's rows: the root is limited before it.
                has_lateral = True
                join_clauses.append(
                    _lateral_join(
                        nested_sel,
                        nested_join_meta,
                        nested_alias,
                        src_expr,
                        collector,
                        variables,
                        use_catalog,
                        ctx.exposed_to_physical,
                        RelationshipConditions(
                            ctx, nested_join_meta.target.type_name, use_catalog, sources
                        ),
                        ctx.aggregate_columns,
                        hop,
                    )
                )
            elif _use_agg and nested_sel.selection_set:
                # One JSON value for the field, as at the root: a grouped read nesting its own
                # relationships at any depth (#286, #362).
                _json_text: set[str] = set()
                json_expr, read_join, alias_counter = grouped_read(
                    nested_sel,
                    nested_join_meta,
                    ctx,
                    nested_alias,
                    src_expr,
                    tgt_expr,
                    hop,
                    use_catalog,
                    alias_counter,
                    sources,
                    variables,
                    json_text=_json_text,
                    collector=collector,
                )
                join_clauses.append(read_join)
                json_alias = f"{nesting_path}.{nested_key}".replace(".", "__")
                # A to-one's read is null with its row; a list is [] for none, never null.
                if nested_join_meta.cardinality == "one-to-many":
                    json_expr = when_joined(json_expr, joined)
                select_parts.append(as_(json_expr, json_alias))
                columns.append(
                    ColumnRef(
                        alias=nested_alias,
                        column=json_alias,
                        field_name=nested_key,
                        nested_in=nesting_path,
                        cardinality=cardinality,
                        json=True,
                        json_text=frozenset(_json_text),
                    )
                )
            else:
                nested_from = relation(
                    nested_join_meta.target, use_catalog, nested_sel, variables, nested_alias
                )
                if hop is None:
                    join_clauses.append(
                        left_join(nested_from, exp.EQ(this=src_expr, expression=tgt_expr))
                    )
                else:
                    join_clauses.extend(hop.left_joins(nested_from))

            sub_path = f"{nesting_path}.{nested_key}"  # its response key, as the path
            if nested_sel.selection_set and not _use_agg:
                alias_counter, _child_lateral = _collect_nested_columns(
                    nested_sel.selection_set.selections,
                    nested_alias,
                    nested_join_meta.target.type_name,
                    nested_join_meta.target,
                    sub_path,
                    ctx,
                    select_parts,
                    columns,
                    join_clauses,
                    sources,
                    alias_counter,
                    use_catalog,
                    collector,
                    variables,
                    cardinality=nested_join_meta.cardinality,
                    flat=flat,
                    joined=nested_joined,
                )
                has_lateral |= _child_lateral
        else:
            # Undeclared OBJECT field on a graphql_remote table — hydrate from remote endpoint
            if (
                nested_sel.selection_set
                and parent_table.source_type in types_with("forwards_nested_selection")
                and (parent_table.table_id, nested_name) not in ctx.gql_json_columns
            ):
                _gql_sel = _build_gql_selection(nested_name, nested_sel.selection_set)
                ctx.gql_json_columns.add((parent_table.table_id, nested_name))
                ctx.gql_remote_extra_selections.setdefault(parent_table.table_name, {})[
                    nested_name
                ] = _gql_sel
            # GQL OBJECT column stored as JSON — expand sub-selections recursively via -> / ->>
            if (
                nested_sel.selection_set
                and (parent_table.table_id, nested_name) in ctx.gql_json_columns
            ):
                emit_json_columns(
                    nested_sel.selection_set.selections,
                    col(nested_name, parent_alias),
                    nested_name,
                    f"{nesting_path}.{nested_name}",
                    parent_alias,
                    cardinality,
                    select_parts,
                    columns,
                )
                continue
            # Scalar column from the parent join
            nested_response_key = nested_sel.alias.value if nested_sel.alias else nested_name
            nested_phys = ctx.exposed_to_physical.get(
                (parent_table.table_id, nested_name), nested_name
            )
            nested_sql = ctx.physical_to_sql.get((parent_table.table_id, nested_phys), nested_phys)
            if nested_name == "__typename":  # the object's GraphQL type, not a column
                col_expr = when_joined(str_value(parent_type_name), joined)
                nested_sql = nested_response_key
            elif nested_phys in _VIRTUAL_COLS:
                _nvc = (ctx.virtual_columns.get(parent_table.table_id) or {}).get(nested_phys, "")
                col_expr = when_joined(str_value(_nvc), joined)
            else:
                col_expr = col(nested_sql, parent_alias)
            # Named by its response path (edges_out__target_term__id): the statement reads as the
            # answer it is, each level's columns told apart.
            path_alias = f"{nesting_path}.{nested_response_key}".replace(".", "__")
            select_parts.append(as_(col_expr, path_alias))
            columns.append(
                ColumnRef(
                    alias=parent_alias,
                    column=nested_sql,
                    field_name=nested_response_key,
                    nested_in=nesting_path,
                    cardinality=cardinality,
                    json=(parent_table.table_id, nested_phys.lower()) in ctx.json_columns,
                    integer=(parent_table.table_id, nested_phys.lower()) in ctx.integer_columns,
                    number=(parent_table.table_id, nested_phys.lower()) in ctx.number_columns,
                    data_type=registered_type(ctx, parent_table.table_id, nested_phys),
                )
            )
    return alias_counter, has_lateral
