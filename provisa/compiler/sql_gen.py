# Copyright (c) 2026 Kenneth Stott
# Canary: 88835731-3381-43e1-b017-0aff20e5f4bc
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Walk validated GraphQL AST → PG-style SQL (REQ-009, REQ-066).

Single SQL statement per query field. No resolver chain, no N+1.
Double-quoted identifiers, $1-style positional parameters.
Table aliases (t0, t1, ...) used when JOINs are present.

REQ-913 (amended 2026-12-02): each statement is built as a SQLGlot expression and handed to the
pipeline as that tree (``CompiledQuery.statement_tree``); ``CompiledQuery.sql`` is its rendering.
"""

# Requirements: REQ-007, REQ-008, REQ-009, REQ-010, REQ-011, REQ-032, REQ-033, REQ-034, REQ-035, REQ-036, REQ-037, REQ-066, REQ-151, REQ-152, REQ-153, REQ-196, REQ-197, REQ-198, REQ-199, REQ-252, REQ-253, REQ-259, REQ-262, REQ-263, REQ-264, REQ-265, REQ-301, REQ-367, REQ-372, REQ-393, REQ-403, REQ-411, REQ-412, REQ-416, REQ-423, REQ-426, REQ-429, REQ-478, REQ-913, REQ-2399
# complexity-gate: allow-cc=85 allow-ble=1 allow-magic=1 reason="_compile_root_field is the GraphQL root-field compiler — an inherently large dispatch over field/argument kinds (aggregate, sample, relationship, pagination, …), pre-existing; the REQ-913 AST change builds the same statement as expressions. The one blind-except is the best-effort PROVISA_DEFAULT_ROW_LIMIT env read (falls back to the documented default limit); the one magic literal is the 100 upper bound of a sample percentage. Separate refactor tracked for the root-field compiler."

from __future__ import annotations

import dataclasses
from collections import Counter
from collections.abc import Iterable, Mapping
from typing import TYPE_CHECKING, Protocol

import sqlglot.expressions as exp

from provisa.otel_compat import get_tracer as _get_tracer
from provisa.otel_compat import stage as _stage

if TYPE_CHECKING:
    from provisa.cache.values_cte import HotEntry

    pass

from graphql import (
    DocumentNode,
    FieldNode,
    OperationDefinitionNode,
    VariableDefinitionNode,
)

from provisa.compiler import hasura_dialect, names_table
from provisa.compiler.conditional_selection import is_emptied
from provisa.compiler.left_out import leave_out_root
from provisa.compiler.params import ParamCollector, value_as_given, whole_number
from provisa.core.source_type_descriptor import types_with

from provisa.compiler.sql_types import (
    BuiltJson,
    ColumnRef,
    CompilationContext,
    CompiledQuery,
    JoinMeta,  # noqa: F401 — re-exported; many modules import JoinMeta from sql_gen
    StatementSources,
    TableMeta,  # noqa: F401 — re-exported; many modules import TableMeta from sql_gen
    registered_type,
)
from provisa.compiler.sql_rewrite import _q  # noqa: F401 — re-exported; mutation_gen imports it
from provisa.compiler.sql_where import (
    RelationshipConditions,
    _compile_where,
    _order_items,
    junction_hop,
    order_names_relationship,
    where_names_relationship,
    _as_list,
    native_arg_conditions,
    native_args,
    _VIRTUAL_COLS,
    _extract_value,
    _has_joins,
    _has_lateral_force_args,
    _joins_row_level_to_one,
)
from provisa.compiler.sql_selection import (
    ROW_ID,
    JoinedField,
    RowOrder,
    _build_gql_selection,
    _collect_nested_columns,
    _lateral_join,
    all_of,
    as_,
    col,
    emit_json_columns,
    emptied_field,
    grouped_read,
    identify_rows,
    join_sides,
    joined_order,
    json_decimals,
    left_join,
    param,
    relation,
    row_number,
    select,
    star_of,
    str_value,
    subquery,
    table_node,
    distinct_on,
    distinct_order,
    numbered_distinct,
    table_key,
)

_tracer = _get_tracer(__name__)


# Hard cap on rows returned when the caller supplies no explicit LIMIT — REQ-1678: read from
# core.limits, which the API layer publishes at config load, never from api.app.
from provisa.core.limits import default_row_limit as _get_default_row_limit  # noqa: E402


def compiled_statement(tree: exp.Query, **fields: object) -> CompiledQuery:  # object-ok: fields
    """A compiled query of the statement ``tree``: its SQL is the tree's rendering, and the tree
    travels with it to the pipeline (REQ-913, ``CompiledQuery.statement_tree``)."""
    sql = tree.sql(dialect="postgres")
    return CompiledQuery(sql=sql, built=(sql, tree), **fields)  # pyright: ignore[reportArgumentType]


def _ordered(node: exp.Expr, desc: bool) -> exp.Ordered:
    """``node ASC`` / ``node DESC`` as the PostgreSQL reader reads it: nulls sort large, so first
    under DESC."""
    return exp.Ordered(this=node, desc=desc, nulls_first=desc)


def _rows_repeat_a_root(columns: list[ColumnRef]) -> bool:  # REQ-2399
    """Whether the statement's rows can repeat a root: a relationship joined flat or laterally,
    to-many or a to-one whose target repeats a key, answers its columns nested in the root with
    the relationship's cardinality. A grouped read is one value per root and nests nothing, and a
    JSON object column of the root nests its leaves with no cardinality."""
    return any(c.nested_in is not None and c.cardinality is not None for c in columns)


def _distinct_rows(
    read: exp.Select, distinct: list[exp.Expr], order: list[exp.Ordered], table: TableMeta
) -> exp.Select:
    """``read``'s rows, one per value of ``distinct``: the first of each in ``order`` (a
    ``distinct_order``), and those in ``order`` too. A source that answers DISTINCT ON does (its
    type's ``distinct_on``, REQ-2251); for any other (the engine, Iceberg, etc.) the rows are
    numbered (``numbered_distinct``)."""
    if not table.source_type or table.source_type in types_with("distinct_on"):
        read.set("distinct", distinct_on(distinct))
        read.set("order", exp.Order(expressions=[o.copy() for o in order]))
        return read
    return numbered_distinct(read, distinct, order)


def _then_by_root_key(order: list[exp.Ordered], root_key: list[exp.Expr]) -> list[exp.Ordered]:
    """``order``, then each root key value it does not already order by (REQ-2399): the writer
    closes a root object when its key changes, so a root's rows arrive together. A user order of
    the root's own values ties a root's rows, and the root key breaks those ties."""
    held = [o.this for o in order]
    out = list(order)
    for value in root_key:
        if value not in held:
            held.append(value)
            out.append(_ordered(value.copy(), desc=False))
    return out


def _compile_root_field(  # REQ-009, REQ-011, REQ-032, REQ-033, REQ-034, REQ-035, REQ-036, REQ-151, REQ-152, REQ-153, REQ-262, REQ-264, REQ-265, REQ-300, REQ-301, REQ-372, REQ-403, REQ-478
    field_node: FieldNode,
    ctx: CompilationContext,
    variables: dict | None,
    use_catalog: bool = False,
    flat: bool = False,
    row_ids: bool = True,
) -> CompiledQuery:
    """Compile a single root query field to SQL."""
    root_name = field_node.alias.value if field_node.alias else field_node.name.value
    table = names_table.root_table(ctx, field_node.name.value)  # REQ-467
    collector = ParamCollector()
    sources = StatementSources(table)

    # A where stating a relationship's condition correlates an EXISTS with the rows (REQ-2136).
    use_aliases = _has_joins(field_node, ctx, table.type_name) or any(
        arg.name.value == "where"
        and where_names_relationship(
            _extract_value(arg.value, variables, value_as_given), ctx, table.type_name
        )
        for arg in field_node.arguments or ()
    )
    # REQ-213: PostgreSQL reads a bare name of a DISTINCT ON or its ORDER BY as a column of the
    # answer before one of the table, so beside a renamed field the table's are read under an alias.
    use_aliases = use_aliases or (
        field_node.selection_set is not None
        and any(arg.name.value == "distinct_on" for arg in field_node.arguments or ())
        and any(isinstance(s, FieldNode) and s.alias for s in field_node.selection_set.selections)
    )
    # REQ-202: an order by a related object's field reads the rows beside that object's.
    use_aliases = use_aliases or any(
        arg.name.value == "order_by"
        and order_names_relationship(_extract_value(arg.value, variables, value_as_given))
        for arg in field_node.arguments or ()
    )
    root_alias: str | None = "t0" if use_aliases else None
    alias_counter = 1
    has_lateral_ops_joins = False

    # Collect SELECT columns and JOINs
    select_parts: list[exp.Expr] = []
    columns: list[ColumnRef] = []
    # REQ-2399: the root key, what the writer keys a root by -- its selected root values.
    root_key: list[exp.Expr] = []
    join_clauses: list[exp.Join] = []
    joined_fields: list[JoinedField] = []
    # REQ-430: a ``similar`` search ranks the rows by this score, and _similarity reads it.
    similar = _similarity_expr(field_node, variables, ctx, table, root_alias, collector)

    assert field_node.selection_set is not None
    for sel in field_node.selection_set.selections:
        if not isinstance(sel, FieldNode):
            continue
        if sel.name.value == "_similarity":
            if similar is None:
                raise ValueError(
                    f"_similarity is the score of a similar search; give {root_name} a similar "
                    "argument"
                )
            response_key = sel.alias.value if sel.alias else sel.name.value
            select_parts.append(as_(similar.copy(), response_key))
            root_key.append(similar.copy())
            columns.append(
                ColumnRef(
                    alias=None,
                    column=response_key,
                    field_name=response_key,
                    nested_in=None,
                )
            )
            continue

        sel_name = sel.name.value
        if sel_name == "__typename":
            # The object's GraphQL type, not a column of its table: emitted as its value.
            response_key = sel.alias.value if sel.alias else sel_name
            select_parts.append(as_(str_value(table.type_name), response_key))
            columns.append(
                ColumnRef(
                    alias=root_alias if use_aliases else None,
                    column=response_key,
                    field_name=response_key,
                    nested_in=None,
                )
            )
            continue
        join_key = (table.type_name, sel_name)

        if join_key in ctx.joins:
            # Relationship field → JOIN
            assert root_alias is not None  # joins only exist when use_aliases=True
            join_meta = ctx.joins[join_key]
            join_alias = f"t{alias_counter}"
            alias_counter += 1
            sources.add_table(join_meta.target)

            src_expr, tgt_expr = join_sides(join_meta, root_alias, join_alias, ctx, table.table_id)
            # REQ-1586: a junction-backed relationship reaches its rows through its junction.
            hop = junction_hop(
                join_meta, root_alias, join_alias, use_catalog, sources, ctx, table.table_id
            )
            joined = (
                hop.joined
                if hop is not None
                else exp.EQ(this=tgt_expr.copy(), expression=src_expr.copy())
            )
            lateral: exp.Join | None = None
            _use_agg = not flat and not _joins_row_level_to_one(sel, join_meta, ctx)
            if (
                join_meta.default_limit is not None or _has_lateral_force_args(sel)
            ) and not _use_agg:
                # A lateral join repeats each root row once per joined row, so the root's own
                # WHERE, ORDER BY and LIMIT are applied to the root rows before it.
                has_lateral_ops_joins = True
                lateral = _lateral_join(
                    sel,
                    join_meta,
                    join_alias,
                    src_expr,
                    collector,
                    variables,
                    use_catalog,
                    ctx.exposed_to_physical,
                    RelationshipConditions(ctx, join_meta.target.type_name, use_catalog, sources),
                    ctx.aggregate_columns,
                    hop,
                    ctx.array_columns,
                    ctx.postgraphile_tables,
                    ctx.where_values,
                    ctx.virtual_columns,
                )
                join_clauses.append(lateral)
                if sel.selection_set:
                    joined_fields.append(
                        JoinedField(
                            sel.alias.value if sel.alias else sel_name,
                            join_alias,
                            join_meta.cardinality,
                            lateral,
                            joined_order(
                                sel, join_meta, join_alias, variables, ctx, use_catalog, sources
                            ),
                        )
                    )
                    if is_emptied(sel):
                        emptied_field(
                            sel.alias.value if sel.alias else sel_name,
                            None,
                            None,
                            joined,
                            select_parts,
                            columns,
                        )
                    alias_counter, _child_lateral = _collect_nested_columns(
                        sel.selection_set.selections,
                        join_alias,
                        join_meta.target.type_name,
                        join_meta.target,
                        # The field's response key: the path its rows are answered under.
                        sel.alias.value if sel.alias else sel_name,
                        ctx,
                        select_parts,
                        columns,
                        join_clauses,
                        sources,
                        alias_counter,
                        use_catalog,
                        collector,
                        variables,
                        cardinality=join_meta.cardinality,
                        flat=flat,
                        joined=joined,
                        joined_fields=joined_fields,
                    )
                    has_lateral_ops_joins |= _child_lateral
            elif _use_agg and sel.selection_set:
                _rel_key = sel.alias.value if sel.alias else sel_name
                _built = BuiltJson()
                json_expr, read_join, alias_counter = grouped_read(
                    sel,
                    join_meta,
                    ctx,
                    join_alias,
                    src_expr,
                    tgt_expr,
                    hop,
                    use_catalog,
                    alias_counter,
                    sources,
                    variables,
                    built=_built,
                    collector=collector,
                )
                join_clauses.append(read_join)
                select_parts.append(as_(json_expr, _rel_key))
                columns.append(
                    ColumnRef(
                        alias=join_alias,
                        column=_rel_key,
                        field_name=_rel_key,
                        nested_in=None,
                        cardinality=join_meta.cardinality,
                        is_agg=True,
                        **_built.stated(),
                    )
                )
            else:
                _target = relation(join_meta.target, use_catalog, sel, variables, join_alias)
                if hop is None:
                    join_clauses.append(
                        left_join(_target, exp.EQ(this=src_expr, expression=tgt_expr))
                    )
                else:
                    join_clauses.extend(hop.left_joins(_target))
                if sel.selection_set:
                    joined_fields.append(
                        JoinedField(
                            sel.alias.value if sel.alias else sel_name,
                            join_alias,
                            join_meta.cardinality,
                            lateral,
                            joined_order(
                                sel, join_meta, join_alias, variables, ctx, use_catalog, sources
                            ),
                        )
                    )
                    if is_emptied(sel):
                        emptied_field(
                            sel.alias.value if sel.alias else sel_name,
                            None,
                            None,
                            joined,
                            select_parts,
                            columns,
                        )
                    alias_counter, _child_lateral = _collect_nested_columns(
                        sel.selection_set.selections,
                        join_alias,
                        join_meta.target.type_name,
                        join_meta.target,
                        # The field's response key: the path its rows are answered under.
                        sel.alias.value if sel.alias else sel_name,
                        ctx,
                        select_parts,
                        columns,
                        join_clauses,
                        sources,
                        alias_counter,
                        use_catalog,
                        collector,
                        variables,
                        cardinality=join_meta.cardinality,
                        flat=flat,
                        joined=joined,
                        joined_fields=joined_fields,
                    )
                    has_lateral_ops_joins |= _child_lateral
        else:
            # Undeclared OBJECT field on a graphql_remote table — hydrate from remote endpoint
            if (
                sel.selection_set
                and table.source_type in types_with("forwards_nested_selection")
                and (table.table_id, sel_name) not in ctx.gql_json_columns
            ):
                _gql_sel = _build_gql_selection(sel_name, sel.selection_set)
                ctx.gql_json_columns.add((table.table_id, sel_name))
                ctx.gql_remote_extra_selections.setdefault(table.table_name, {})[sel_name] = (
                    _gql_sel
                )
            # GQL OBJECT column stored as JSON — expand sub-selections recursively via -> / ->>
            if sel.selection_set and (table.table_id, sel_name) in ctx.gql_json_columns:
                emit_json_columns(
                    sel.selection_set.selections,
                    col(sel_name, root_alias if use_aliases else None),
                    sel_name,
                    sel_name,
                    root_alias,
                    None,
                    select_parts,
                    columns,
                )
                continue
            # Scalar field. A column registered at a path in its document is read by its own
            # name: its governed relation serves it so (stage2; on Trino's MongoDB catalog the
            # routed statement reads it at its path, sql_rewrite.read_document_paths).
            response_key = sel.alias.value if sel.alias else sel_name
            gql_field_name = response_key
            phys_name = ctx.exposed_to_physical.get((table.table_id, sel_name), sel_name)
            sql_name = ctx.physical_to_sql.get((table.table_id, phys_name), phys_name)
            if phys_name in _VIRTUAL_COLS:
                vval = (ctx.virtual_columns.get(table.table_id) or {}).get(phys_name, "")
                select_parts.append(as_(str_value(vval), response_key))
            else:
                column = col(sql_name, root_alias if use_aliases else None)
                select_parts.append(as_(column, response_key) if sel.alias else column)
                root_key.append(column.copy())
            columns.append(
                ColumnRef(
                    alias=root_alias if use_aliases else None,
                    column=sql_name,
                    field_name=gql_field_name,
                    nested_in=None,
                    json=(table.table_id, phys_name.lower()) in ctx.json_columns,
                    json_decimals=json_decimals(ctx, table.table_id, phys_name),
                    integer=(table.table_id, phys_name.lower()) in ctx.integer_columns,
                    number=(table.table_id, phys_name.lower()) in ctx.number_columns,
                    data_type=registered_type(ctx, table.table_id, phys_name),
                )
            )

    if is_emptied(field_node):
        # Each of the root's rows is an object with no field. Its number is carried as a row's
        # identity is (REQ-2405), which no answer holds; where the rows themselves are the answer,
        # a statement still selects something.
        if row_ids:
            number = f"{ROW_ID}_{table.field_name}"
            select_parts.append(as_(row_number(), number))
            columns.append(
                ColumnRef(
                    alias=root_alias,
                    column=number,
                    field_name=number,
                    nested_in=None,
                    row_id="number",
                )
            )
        else:
            select_parts.append(exp.Literal.number(1))

    # FROM clause. REQ-1163: a relation that has versions is read at the time its field's
    # as_of / as_recorded say, written as the SQL call form the pipeline lifts per reference.
    from_node: exp.Expr = relation(table, use_catalog, field_node, variables, root_alias)

    args = {}
    if field_node.arguments:
        for arg in field_node.arguments:
            args[arg.name.value] = _extract_value(arg.value, variables)

    result_limit: int | None = None

    # REQ-263a: statistical sampling — TABLESAMPLE BERNOULLI(<pct>) on the base table.
    # PG places TABLESAMPLE after the (optional) alias; SQLGlot transpiles per dialect.
    # Not compatible with time-travel or lateral op-join wrapping.
    if "sample" in args:
        if "as_of" in args or "as_recorded" in args or has_lateral_ops_joins:
            raise SampleRefused("sample cannot be combined with as_of or op-relationship joins")
        _pct = float(args["sample"])
        if not 0 < _pct <= 100:
            raise SampleRefused(
                f"sample is a percentage of the rows, greater than 0 and at most 100; got {args['sample']}"
            )
        from_node.set(
            "sample",
            exp.TableSample(method=exp.var("BERNOULLI"), percent=exp.Literal.number(_pct)),
        )

    # Native filter args (any arg not handled by SQL compilation): each a _nf_-prefixed condition
    # of the root's WHERE, so the SQL/CQL preview shows the filter. nf_extractor strips them before
    # the engine runs the statement; endpoint.py uses api_args for the REST call.
    api_args = native_args(
        args,
        _STANDARD_ARGS,
        ctx.parameter_names.get(table.table_id, {}),
        ctx.native_filter_columns.get(table.table_id, {}),
    )

    # WHERE
    where_parts: list[exp.Expr] = []
    if "where" in args:
        _vvals = ctx.virtual_columns.get(table.table_id)
        where_parts.append(
            _compile_where(
                args["where"],
                collector,
                root_alias,
                _vvals,
                table.table_id,
                ctx.exposed_to_physical,
                RelationshipConditions(ctx, table.type_name, use_catalog, sources),
                ctx.aggregate_columns,
                ctx.array_columns,
                ctx.postgraphile_tables,
                ctx.where_values,
                ctx.written,
            )
        )
    where_parts += native_arg_conditions(api_args)
    where = all_of(where_parts) if where_parts else None

    # ORDER BY -- a similar search first: the rows most like the query lead (REQ-430).
    order = [_ordered(similar.copy(), desc=True)] if similar is not None else []
    row_order: RowOrder | None = None
    order_joins: list[exp.Join] = []
    if "order_by" in args:
        order_by_val = args["order_by"]
        if isinstance(order_by_val, dict):
            order_by_val = [order_by_val]
        if root_alias is None:
            order += _order_items(
                order_by_val, None, table.table_id, ctx.exposed_to_physical, written=ctx.written
            )
        else:
            row_order = RowOrder(ctx, table, root_alias, use_catalog, sources)
            order += row_order.terms(order_by_val)
            order_joins = row_order.joins()

    distinct: list[exp.Expr] = []
    if "distinct_on" in args:
        distinct_cols = args["distinct_on"]
        if isinstance(distinct_cols, str):
            distinct_cols = [distinct_cols]
        distinct = [
            col(
                ctx.written(table.table_id, ctx.exposed_to_physical.get((table.table_id, c), c)),
                root_alias,
            )
            for c in distinct_cols
        ]

        order = distinct_order(distinct, order, table_key(ctx, table.table_id, root_alias))

    # REQ-2405: the joined rows of an answer built of nested objects are grouped back to the rows
    # they came from by those rows' numbers, never by their values.
    numbered = row_ids and not flat and bool(joined_fields)
    reads_base = has_lateral_ops_joins or numbered
    # #406: each ordered list's own terms, a list's before those of the lists nested in it.
    nested_order = [term for f in joined_fields for term in f.order]
    if reads_base:
        # A join repeats each root row once per joined row: the root rows are chosen first --
        # filtered, made distinct, ordered and limited in a subquery -- and only those are
        # expanded. With no limit asked, the default row limit caps a lateral join's, so one
        # lateral scan runs per row it keeps, not per row of the table. result_limit truncates the
        # grouped rows.
        base_limit: int | None = int(args["limit"]) if "limit" in args else None
        result_limit = base_limit
        if base_limit is None and has_lateral_ops_joins:
            base_limit = _get_default_row_limit()
        rows_read: list[exp.Expr] = [exp.Star()]
        rows_order = order
        if row_order is not None and order_joins:
            # REQ-202: the rows carry what they are ordered by of a related object.
            carried, order = row_order.carried(order)
            rows_read = [star_of(row_order.alias), *carried]
        base = select(rows_read, from_node, joins=order_joins, where=where)
        if distinct:
            base = _distinct_rows(base, distinct, rows_order, table)
        elif rows_order:
            base.set("order", exp.Order(expressions=[o.copy() for o in rows_order]))
        if base_limit is not None:
            base.set("limit", exp.Limit(expression=exp.Literal.number(base_limit)))
        if "offset" in args:
            base.set(
                "offset", exp.Offset(expression=param(collector, whole_number(args["offset"])))
            )
        if numbered:
            assert root_alias is not None  # a joined field reads the root under its alias
            number = f"{ROW_ID}_{root_alias}"
            base = select(
                [exp.Star(), as_(row_number(order if nested_order else None), number)],
                subquery(base, root_alias),
            )
            if nested_order:
                # #406: the roots are numbered in their order and joined in that of their numbers,
                # so PostgreSQL sorts the rows of one root at a time, by their own terms alone.
                base.set("order", exp.Order(expressions=[_ordered(col(number), desc=False)]))
        from_node = (
            subquery(base, root_alias) if root_alias is not None else exp.Subquery(this=base)
        )
        where = None

    if numbered:
        identify_rows(joined_fields, select_parts, columns)
        root_number = f"{ROW_ID}_{root_alias}"
        select_parts.append(as_(col(root_number, root_alias), root_number))
        columns.append(
            ColumnRef(
                alias=root_alias,
                column=root_number,
                field_name=root_number,
                nested_in=None,
                row_id="number",
            )
        )
        root_key.append(col(root_number, root_alias))
        if nested_order:
            order, root_key = [], root_key[-1:]  # the number is the root's place in the order

    if not reads_base:
        join_clauses += order_joins
    statement = select(select_parts, from_node, joins=join_clauses)

    # The root rows' order holds over the expanded rows too.
    if where is not None:
        held = statement.args.get("where")
        statement.set(
            "where",
            exp.Where(this=where if held is None else exp.And(this=held.this, expression=where)),
        )
    if numbered or (not distinct and _rows_repeat_a_root(columns)):
        if not root_key:
            # REQ-2399: a root selecting no scalar column beside its join is keyed by its
            # primary key, selected or not, so every such read has a root key.
            root_key = table_key(ctx, table.table_id, root_alias)
        order = _then_by_root_key(order, root_key)
    order += nested_order
    if distinct and not reads_base:
        statement = _distinct_rows(statement, distinct, order, table)
    elif order:
        statement.set("order", exp.Order(expressions=order))

    # LIMIT / OFFSET: over joined rows they chose the root rows in the subquery above.
    if not reads_base:
        # Always parameterized, never interpolated. No compile-time default LIMIT:
        # the row cap is applied by governance (stage2 resolve_row_cap) so it is
        # role-aware — FULL_RESULTS roles get no default row limit, others get the
        # configured default_row_limit. (The lateral-ops base guard above is a
        # Cartesian-explosion guard, not the governance cap, and is kept.)
        if "limit" in args:
            statement.set(
                "limit", exp.Limit(expression=param(collector, whole_number(args["limit"])))
            )
        if "offset" in args:
            statement.set(
                "offset", exp.Offset(expression=param(collector, whole_number(args["offset"])))
            )

    return compiled_statement(
        statement,
        params=collector.params,
        value_reads=collector.value_reads,
        root_field=root_name,
        canonical_field=field_node.name.value,
        columns=columns,
        sources=set(sources),
        table_ids=frozenset(sources.table_ids),
        api_args=api_args,
        result_limit=result_limit,
        gql_remote_extra_selections=ctx.gql_remote_extra_selections,
    )


class HotTableSource(Protocol):  # REQ-1678
    """What the hot-join rewrite needs from the cache: the manager satisfies it structurally, so
    the compiler never imports the cache manager (which pulls the file-source and DuckDB stack)."""

    def entries_for(self, table_ids: Iterable[int]) -> "Mapping[int, HotEntry]": ...


def rewrite_hot_joins(  # REQ-230, REQ-232
    compiled: CompiledQuery, hot_manager: HotTableSource
) -> CompiledQuery:
    """Rewrite references to hot-cached tables to use VALUES-based CTEs.

    When the query reads a hot-cached table, replace the table reference with a CTE containing
    the cached rows as VALUES. This works cross-source since the data travels as constants in the
    query. The hot tables are those among the tables the query reads (``compiled.table_ids``),
    each under the name the SQL carries for it. A name the query reads two tables by is left as
    it is: an entry does not say which of the two its rows are.

    REQ-913: structural, AST-only, on the compiler's statement tree: the set of hot tables is
    read from it and the rewrite (``with_values_ctes``) renames each table node and attaches its
    CTE on a copy of it.
    """
    from provisa.cache.values_cte import with_values_ctes
    from provisa.compiler.cte_utils import read_tables

    tree = compiled.statement_tree
    if tree is None:
        raise ValueError("rewrite_hot_joins rewrites a statement as the compiler built it")
    held = list(hot_manager.entries_for(compiled.table_ids).values())
    named = Counter(entry.table_name for entry in held)
    # read_tables keys a table by its name only when the query reads no other of that name.
    read = read_tables(tree)
    hot = {e.table_name: e for e in held if named[e.table_name] == 1 and e.column_names}
    entries = {key: hot[key] for key in read if key in hot}
    if not entries:
        return compiled
    rewritten = with_values_ctes(tree.copy(), entries)
    return compiled_statement(
        rewritten,
        params=compiled.params,
        root_field=compiled.root_field,
        canonical_field=compiled.canonical_field,
        columns=compiled.columns,
        sources=compiled.sources,
        table_ids=compiled.table_ids,
    )


def _extract_node_selections(field_node: FieldNode) -> list:
    """Extract selections from edges.node in a connection field."""
    if not field_node.selection_set:
        return []
    for sel in field_node.selection_set.selections:
        if isinstance(sel, FieldNode) and sel.name.value == "edges":
            if sel.selection_set:
                for edge_sel in sel.selection_set.selections:
                    if isinstance(edge_sel, FieldNode) and edge_sel.name.value == "node":
                        if edge_sel.selection_set:
                            return list(edge_sel.selection_set.selections)
    return []


def _compile_connection_field(  # REQ-218
    field_node: FieldNode,
    ctx: CompilationContext,
    variables: dict | None,
    use_catalog: bool = False,
) -> CompiledQuery:
    """Compile a _connection root query field to SQL with cursor pagination."""
    from provisa.compiler.cursor import apply_cursor_pagination, extract_sort_columns

    root_name = field_node.alias.value if field_node.alias else field_node.name.value
    table = names_table.root_table(ctx, field_node.name.value)  # REQ-467
    collector = ParamCollector()
    sources = StatementSources(table)

    select_parts: list[exp.Expr] = []
    columns: list[ColumnRef] = []
    for sel in _extract_node_selections(field_node):
        if not isinstance(sel, FieldNode):
            continue
        sel_name = sel.name.value
        if sel_name == "__typename":  # the node's GraphQL type, not a column
            response_key = sel.alias.value if sel.alias else sel_name
            select_parts.append(as_(str_value(table.type_name), response_key))
            columns.append(ColumnRef(None, response_key, response_key, None))
            continue
        phys_name = ctx.exposed_to_physical.get((table.table_id, sel_name), sel_name)
        sql_name = ctx.written(table.table_id, phys_name)
        select_parts.append(col(sql_name))
        columns.append(
            ColumnRef(
                None,
                sql_name,
                sel_name,
                None,
                json=(table.table_id, phys_name.lower()) in ctx.json_columns,
                json_decimals=json_decimals(ctx, table.table_id, phys_name),
                integer=(table.table_id, phys_name.lower()) in ctx.integer_columns,
                number=(table.table_id, phys_name.lower()) in ctx.number_columns,
                data_type=registered_type(ctx, table.table_id, phys_name),
            )
        )

    if not select_parts:
        select_parts.append(exp.Literal.number(1))

    args = {}
    if field_node.arguments:
        for arg in field_node.arguments:
            args[arg.name.value] = _extract_value(arg.value, variables)

    sort_columns = extract_sort_columns(args)
    sort_physical = [ctx.exposed_to_physical.get((table.table_id, sc), sc) for sc in sort_columns]
    sort_written = [ctx.written(table.table_id, phys) for phys in sort_physical]
    for sc, phys_sc, sql_sc in zip(sort_columns, sort_physical, sort_written, strict=True):
        if sc not in [c.field_name for c in columns]:
            select_parts.append(col(sql_sc))
            columns.append(
                ColumnRef(
                    None, sql_sc, sc, None, data_type=registered_type(ctx, table.table_id, phys_sc)
                )
            )

    where_parts: list[exp.Expr] = []
    if "where" in args:
        _conn_vvals = ctx.virtual_columns.get(table.table_id)
        where_parts.append(
            _compile_where(
                args["where"],
                collector,
                None,
                _conn_vvals,
                table.table_id,
                ctx.exposed_to_physical,
                column_types=ctx.aggregate_columns,
                array_types=ctx.array_columns,
                postgraphile_tables=ctx.postgraphile_tables,
                where_values=ctx.where_values,
                written=ctx.written,
            )
        )

    cursor_where, effective_limit, is_backward = apply_cursor_pagination(
        args,
        sort_written,
        collector,
        None,
    )
    if cursor_where is not None:
        where_parts.append(cursor_where)

    if "order_by" in args:
        order_by_val = args["order_by"]
        if isinstance(order_by_val, dict):
            order_by_val = [order_by_val]
        order = _order_items(
            order_by_val,
            None,
            table.table_id,
            ctx.exposed_to_physical,
            reverse=is_backward,
            written=ctx.written,
        )
    else:
        order = [_ordered(col(ctx.written(table.table_id, "id")), desc=is_backward)]

    page_size = args.get("first") or args.get("last")
    statement = select(
        select_parts,
        table_node(table, use_catalog),
        where=all_of(where_parts) if where_parts else None,
        order=order,
        limit=param(collector, int(effective_limit)) if effective_limit is not None else None,
    )

    return compiled_statement(
        statement,
        params=collector.params,
        value_reads=collector.value_reads,
        root_field=root_name,
        canonical_field=field_node.name.value,
        columns=columns,
        sources=set(sources),
        table_ids=frozenset(sources.table_ids),
        is_connection=True,
        is_backward=is_backward,
        sort_columns=sort_columns,
        page_size=int(page_size) if page_size is not None else None,
        has_cursor=("after" in args or "before" in args),
    )


class SampleRefused(ValueError):
    """A root field's ``sample`` argument the compiler cannot apply (REQ-478): a percentage
    outside (0, 100], or one combined with ``as_of``/``as_recorded`` or an op-relationship join.
    The argument is at fault: every surface answers it as a GraphQL error naming the argument,
    never an empty answer or a server error. A ``ValueError``, so a surface that already answers
    the compiler's refusals answers this one."""


class UnknownRootField(ValueError):
    """A query names a root field the role's compilation context does not have.

    The statement is at fault, not the server: the role is not served a table by that name (it
    was never registered for it, or was removed since the client learned the schema). Every
    surface answers it as a client error naming the field — over HTTP a 400 with code
    ``data.unknown_root_field`` (api/app.py) — never as an unhandled exception. A ``ValueError``,
    so a surface that already answers the compiler's refusals answers this one."""

    code = "data.unknown_root_field"

    def __init__(self, field_name: str) -> None:
        self.field_name = field_name
        self.params = {"field": field_name}
        super().__init__(f"Unknown root query field: {field_name!r}")


#: A root field's arguments that are not a table's parameters (REQ-1986).
_STANDARD_ARGS = frozenset(
    {
        "where",
        "order_by",
        "limit",
        "offset",
        "distinct_on",
        "as_of",
        "as_recorded",
        "sample",
        "similar",
    }
)


def _similarity_expr(
    field_node: FieldNode,
    variables: dict | None,
    ctx: CompilationContext,
    table: TableMeta,
    root_alias: str | None,
    collector: ParamCollector,
) -> exp.Expr | None:  # REQ-430
    """The field's ``similar: {column, text | vector}`` as ``cosine_similarity(<column>, $N)``,
    the query a bound value; None when the field has no such argument. Governance completes the
    call and the pipeline makes the value a vector of the column's model."""
    arg = next((a for a in field_node.arguments or [] if a.name.value == "similar"), None)
    if arg is None:
        return None
    spec = _extract_value(arg.value, variables)
    assert isinstance(spec, dict)
    text, vector = spec.get("text"), spec.get("vector")
    if (text is None) == (vector is None):
        raise ValueError("similar takes a text or a vector -- exactly one of them")
    column = str(spec["column"])
    physical = ctx.exposed_to_physical.get((table.table_id, column), column)
    sql_name = ctx.physical_to_sql.get((table.table_id, physical), physical)
    query = param(collector, text if text is not None else _as_list(vector))
    return exp.Anonymous(this="cosine_similarity", expressions=[col(sql_name, root_alias), query])


def compile_query(  # REQ-007, REQ-009, REQ-010, REQ-011, REQ-262, REQ-263, REQ-266, REQ-300
    document: DocumentNode,
    ctx: CompilationContext,
    variables: dict | None = None,
    use_catalog: bool = False,
    flat: bool = False,
    row_ids: bool = True,
) -> list[CompiledQuery]:
    """Compile a validated GraphQL document to SQL queries.

    Args:
        document: Validated GraphQL DocumentNode.
        ctx: Compilation context mapping GraphQL names to physical metadata.
        variables: Optional GraphQL variable values.
        use_catalog: If True, emit catalog-qualified table names (for the engine).
        row_ids: False for a statement whose rows are themselves the answer, not read into nested
            objects: it carries no row identities (REQ-2405).

    Returns one CompiledQuery per root query field in the document.
    """
    results: list[CompiledQuery] = []

    for definition in document.definitions:
        if not isinstance(definition, OperationDefinitionNode):
            continue
        # Merge variable defaults (from operation definition) under provided values.
        # Defaults apply only when the variable is absent from the caller's dict.
        effective_variables: dict | None = variables
        if definition.variable_definitions:
            defaults: dict = {}
            for vd in definition.variable_definitions:
                if isinstance(vd, VariableDefinitionNode) and vd.default_value is not None:
                    var_name = vd.variable.name.value
                    if variables is None or var_name not in variables:
                        defaults[var_name] = _extract_value(vd.default_value, None, value_as_given)
            if defaults:
                effective_variables = {**(variables or {}), **defaults}
        variables = effective_variables
        for sel in definition.selection_set.selections:
            if isinstance(sel, FieldNode):
                field_name = sel.name.value
                # REQ-467: a root field resolves through the names table (REQ-194); its surface
                # says which of the table's root fields it is.
                resolved = names_table.root_field(ctx, field_name)
                if resolved is None:
                    raise UnknownRootField(field_name)
                surface, root_table = resolved
                # REQ-2426: the relationships left out for the reader are compiled out, and each
                # is recorded on the root it was named under.
                sel, left_out = leave_out_root(sel, root_table.type_name, ctx)
                # REQ-194: a Hasura-preset table's fields are read with Hasura's spellings.
                sel = hasura_dialect.compiled_field(sel, root_table, ctx)
                if surface == "graphql_by_pk":
                    by_pk = _compile_root_field(
                        hasura_dialect.by_pk_as_read(sel, root_table),
                        ctx,
                        variables,
                        use_catalog,
                        row_ids=row_ids,
                    )
                    results.append(dataclasses.replace(by_pk, single_row=True, left_out=left_out))
                    continue
                with _stage(_tracer, "compiler.compile_query", name="compile") as span:
                    from provisa.compiler.aggregates import (
                        _compile_aggregate_field,
                        _compile_group_by_field,
                    )

                    span.set_attribute("graphql.field", field_name)
                    if surface == "graphql_aggregate":
                        compiled = _compile_aggregate_field(
                            sel,
                            ctx,
                            variables,
                            use_catalog,
                        )
                    elif surface == "graphql_group_by":
                        compiled = _compile_group_by_field(
                            sel,
                            ctx,
                            variables,
                            use_catalog,
                        )
                    elif surface == "graphql_connection":
                        compiled = _compile_connection_field(
                            sel,
                            ctx,
                            variables,
                            use_catalog,
                        )
                    else:
                        compiled = _compile_root_field(
                            sel,
                            ctx,
                            variables,
                            use_catalog,
                            flat=flat,
                            row_ids=row_ids,
                        )
                    span.set_attribute("db.statement", compiled.sql[:1000])
                results.append(
                    dataclasses.replace(compiled, left_out=left_out) if left_out else compiled
                )

    if not ctx.exact_decimals:
        return results
    return [_with_exact_decimals(compiled) for compiled in results]  # REQ-2171


def _with_exact_decimals(compiled: CompiledQuery) -> CompiledQuery:
    """``compiled`` with each column's decimal written as the string of its exact digits."""
    columns = [dataclasses.replace(c, exact_decimals=True) for c in compiled.columns]
    return dataclasses.replace(compiled, columns=columns)
