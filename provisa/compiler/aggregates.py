# Copyright (c) 2026 Kenneth Stott
# Canary: a06089bd-b453-4daa-8692-7fcbd909b7b1
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Aggregate / group-by / connection-node SQL compilation (REQ-196–199, REQ-213).

Compiles _aggregate / _group_by GraphQL root fields and the nodes subquery.
Extracted from sql_gen.py. WHERE/ORDER BY helpers come from sql_where (_sw) and
nested-JSON builders from sql_selection (_ssel); leaf deps imported directly.
"""

# complexity-gate: allow-cc=47 reason="_compile_group_by_field relocated verbatim from sql_gen.py; its high CC is the GraphQL group-by field-shape dispatch (per-arg where/order/limit + agg-func assembly); per-branch split is separately-tracked debt"

from __future__ import annotations

from typing import Any

import sqlglot.expressions as exp
from graphql import FieldNode  # noqa: F401

from provisa.compiler import names_table
from provisa.compiler import sql_where as _sw
from provisa.compiler.conditional_selection import is_emptied
from provisa.compiler.metric_where import with_metric_condition
from provisa.compiler.params import ParamCollector, whole_number  # noqa: F401
from provisa.compiler.sql_nodes import (
    all_of,
    as_,
    json_object,
    join_sides,
    key_value,
    param,
    select,
    table_node,
)
from provisa.compiler.sql_nodes import col as _col
from provisa.compiler.sql_types import (
    BuiltJson,
    ColumnRef,
    CompilationContext,
    CompiledQuery,
    StatementSources,
    TableMeta,
    registered_type,
)
from provisa.core.json_refusal import JsonColumnDrift
from provisa.core.numeric_type import numeric_size


def _collect_requested_agg_funcs(
    field_node: FieldNode,
) -> tuple[bool, dict[str, list[str]], list[str], bool]:
    """Parse the aggregate selection set to find which functions are requested.

    Returns: (has_count, cols_by_func, metric_names, has_nodes) where cols_by_func maps
    each aggregate function name (sum/avg/stddev/variance/min/max) to its selected columns
    and metric_names lists the metrics block's selected metrics (REQ-1319).
    """
    has_count = False
    cols_by_func: dict[str, list[str]] = {
        "sum": [],
        "avg": [],
        "stddev": [],
        "variance": [],
        "min": [],
        "max": [],
    }
    metric_names: list[str] = []
    has_nodes = False

    def _result() -> tuple[bool, dict[str, list[str]], list[str], bool]:
        return has_count, cols_by_func, metric_names, has_nodes

    if not field_node.selection_set:
        return _result()

    for sel in field_node.selection_set.selections:
        if not isinstance(sel, FieldNode):
            continue
        name = sel.name.value
        if name == "nodes":
            has_nodes = True
        elif name == "aggregate" and sel.selection_set:
            for agg_sel in sel.selection_set.selections:
                if not isinstance(agg_sel, FieldNode):
                    continue
                agg_name = agg_sel.name.value
                if agg_name == "count":
                    has_count = True
                elif agg_name in cols_by_func and agg_sel.selection_set:
                    cols_by_func[agg_name] = [
                        s.name.value
                        for s in agg_sel.selection_set.selections
                        if isinstance(s, FieldNode)
                    ]
                elif agg_name == "metrics" and agg_sel.selection_set:  # REQ-1319
                    metric_names = [
                        s.name.value
                        for s in agg_sel.selection_set.selections
                        if isinstance(s, FieldNode)
                    ]

    return _result()


def _collect_agg_aliases(
    field_node: FieldNode,
) -> tuple[str, dict[str, str], dict[str, dict[str, str]]]:
    """Return (agg_key, func_aliases, col_aliases) from the aggregate selection set."""
    agg_key = "aggregate"
    func_aliases: dict[str, str] = {}
    col_aliases: dict[str, dict[str, str]] = {}
    if not field_node.selection_set:
        return agg_key, func_aliases, col_aliases
    for sel in field_node.selection_set.selections:
        if not isinstance(sel, FieldNode) or sel.name.value != "aggregate":
            continue
        if sel.alias:
            agg_key = sel.alias.value
        if not sel.selection_set:
            continue
        for agg_sel in sel.selection_set.selections:
            if not isinstance(agg_sel, FieldNode):
                continue
            func = agg_sel.name.value
            if agg_sel.alias:
                func_aliases[func] = agg_sel.alias.value
            if agg_sel.selection_set:
                col_aliases[func] = {}
                for col_sel in agg_sel.selection_set.selections:
                    if isinstance(col_sel, FieldNode) and col_sel.alias:
                        col_aliases[func][col_sel.name.value] = col_sel.alias.value
    return agg_key, func_aliases, col_aliases


#: REQ-1867: the aggregates whose result over an integer column is an integer (an engine's SUM of
#: one may be a wider integer, DuckDB's HUGEINT); AVG, STDDEV and VARIANCE are not.
_INTEGER_OF_INTEGER = frozenset({"sum", "min", "max"})


def _integer_result(func_name: str, table_id: int, phys: str, ctx: CompilationContext) -> bool:
    """Whether ``func_name`` over column ``phys`` is an integer (REQ-1867)."""
    return func_name in _INTEGER_OF_INTEGER and (table_id, phys.lower()) in ctx.integer_columns


#: REQ-1961: the aggregates whose result has the type of the column they read.
_SAME_TYPE = frozenset({"min", "max"})


def _result_type(func_name: str, table_id: int, phys: str, ctx: CompilationContext) -> str | None:
    """The registered type of ``func_name`` over column ``phys`` (REQ-1961): MIN and MAX have
    the column's type. SUM, AVG, STDDEV and VARIANCE widen it as each engine chooses, so their
    type is not known at compile time; a decimal result is then written at the precision and
    scale its values carry."""
    return registered_type(ctx, table_id, phys) if func_name in _SAME_TYPE else None


#: The functions whose result is computed, a number on every engine and declared a Float, whatever
#: column they read (REQ-1961).
_COMPUTED = frozenset({"avg", "stddev", "variance"})

#: Each aggregate function a field selects, as its node.
_AGG_FUNCS: dict[str, type[exp.AggFunc]] = {
    "sum": exp.Sum,
    "avg": exp.Avg,
    "stddev": exp.Stddev,
    "variance": exp.Variance,
    "min": exp.Min,
    "max": exp.Max,
}


def _count_all() -> exp.Count:
    """``COUNT(*)``."""
    return exp.Count(this=exp.Star(), big_int=True)


def _written(ctx: CompilationContext, table_id: int, exposed: str) -> str:
    """The name a read writes the column a field ``exposed`` answers by (REQ-040)."""
    return ctx.written(table_id, ctx.exposed_to_physical.get((table_id, exposed), exposed))


def _build_agg_func_parts(
    func_name: str,
    cols: list[str],
    agg_key: str,
    func_aliases: dict[str, str],
    col_aliases: dict[str, dict[str, str]],
    table_id: int,
    ctx: CompilationContext,
) -> tuple[list[exp.Expr], list[ColumnRef]]:
    """Build SELECT items and ColumnRefs for one aggregate function (SUM/AVG/MIN/MAX)."""
    select_parts: list[exp.Expr] = []
    columns: list[ColumnRef] = []
    fn_key = func_aliases.get(func_name, func_name)
    for col_name in cols:
        phys = ctx.exposed_to_physical.get((table_id, col_name), col_name)
        field_name = col_aliases.get(func_name, {}).get(col_name, col_name)
        item: exp.Expr = _AGG_FUNCS[func_name](this=_col(ctx.written(table_id, phys)))
        if field_name != col_name:
            item = as_(item, field_name)
        select_parts.append(item)
        columns.append(
            ColumnRef(
                alias=None,
                column=ctx.written(table_id, phys),
                field_name=field_name,
                nested_in=f"{agg_key}.{fn_key}",
                integer=_integer_result(func_name, table_id, phys, ctx),
                number=func_name in _COMPUTED,
                data_type=_result_type(func_name, table_id, phys, ctx),
            )
        )
    return select_parts, columns


def _row_identity(value: exp.Expr, columns: list[ColumnRef]) -> exp.Expr:
    """``value`` as the identity of a row whose every field was left out (REQ-2405): carried by
    the statement, in no answer. Its column is added to ``columns``."""
    from provisa.compiler.sql_selection import ROW_ID

    columns.append(
        ColumnRef(alias=None, column=ROW_ID, field_name=ROW_ID, nested_in=None, row_id="number")
    )
    return as_(value, ROW_ID)


def _emptied_functions(
    field_node: FieldNode,
    agg_key: str,
    func_aliases: dict[str, str],
    select_parts: list[exp.Expr],
    columns: list[ColumnRef],
) -> None:
    """``{}`` for each function of the ``aggregate`` selection whose every column was left out."""
    from provisa.compiler.sql_selection import emptied_field

    assert field_node.selection_set is not None
    for sel in field_node.selection_set.selections:
        if not isinstance(sel, FieldNode) or sel.name.value != "aggregate":
            continue
        for function in sel.selection_set.selections if sel.selection_set is not None else ():
            if isinstance(function, FieldNode) and is_emptied(function):
                name = function.name.value
                key = func_aliases.get(name, name)
                emptied_field(key, agg_key, None, None, select_parts, columns)


#: An _aggregate / _group_by field's arguments that are not a table's parameters (REQ-1986).
_AGGREGATE_ARGS = frozenset({"where"})
_GROUP_BY_ARGS = frozenset({"by", "where", "order_by", "limit", "offset", "distinct_on", "having"})


def _nodes_column(
    field_node: FieldNode,
    ctx: CompilationContext,
    table: TableMeta,
    variables: dict | None,
    use_catalog: bool,
    collector: ParamCollector,
) -> tuple[exp.Expr, ColumnRef, str | None, list[exp.Join], StatementSources] | None:
    """An _aggregate / _group_by field's ``nodes`` as one column of its own statement: the rows it
    aggregates (a group's, under group-by), each a JSON object of its selected fields --
    ``json_agg(json_object(...)) AS nodes`` -- with each relationship field the grouped read a
    root field's is (``sql_selection.grouped_read``), joined by key. Returns (the column, its
    ColumnRef, the alias the table is read under and the reads joined to it, the tables it
    reads), or None when ``nodes`` is not selected. One statement: the rows are never read again
    beside it, nor joined back to the groups (REQ-196)."""
    from provisa.compiler.object_columns import is_object_column
    from provisa.transpiler.object_lists import object_or_items
    from provisa.compiler.sql_selection import (
        empty_list_if_none,
        grouped_read,
        holds_decimals,
        json_member,
        object_fields,
    )

    assert field_node.selection_set is not None
    nodes_sel: FieldNode | None = None
    for sel in field_node.selection_set.selections:
        if isinstance(sel, FieldNode) and sel.name.value == "nodes" and sel.selection_set:
            nodes_sel = sel
            break
    if nodes_sel is None or nodes_sel.selection_set is None:
        return None

    has_rel = any(
        isinstance(s, FieldNode) and (table.type_name, s.name.value) in ctx.joins
        for s in nodes_sel.selection_set.selections
    )
    root_alias: str | None = "t0" if has_rel else None
    alias_counter = 1
    sources = StatementSources(table)

    pairs: list[exp.JSONKeyValue] = []
    joins: list[exp.Join] = []
    built = BuiltJson()
    for node_sel in nodes_sel.selection_set.selections:
        if not isinstance(node_sel, FieldNode):
            continue
        sel_name = node_sel.name.value
        key = node_sel.alias.value if node_sel.alias else sel_name
        join_key = (table.type_name, sel_name)
        if join_key in ctx.joins and node_sel.selection_set:
            assert root_alias is not None
            join_meta = ctx.joins[join_key]
            join_alias = f"t{alias_counter}"
            alias_counter += 1
            sources.add_table(join_meta.target)
            src_expr, tgt_expr = join_sides(join_meta, root_alias, join_alias, ctx, table.table_id)
            json_expr, read_join, alias_counter = grouped_read(
                node_sel,
                join_meta,
                ctx,
                join_alias,
                src_expr,
                tgt_expr,
                # REQ-1586: a junction-backed relationship reaches its rows through its junction.
                _sw.junction_hop(
                    join_meta, root_alias, join_alias, use_catalog, sources, ctx, table.table_id
                ),
                use_catalog,
                alias_counter,
                sources,
                variables,
                built=built,
                key_prefix=f"{key}.",
                collector=collector,
            )
            joins.append(read_join)
            built.text.add(key)
            pairs.append(key_value(key, json_expr))
        elif node_sel.selection_set and is_object_column(
            ctx, table.type_name, table.table_id, sel_name
        ):
            # An object column: the fields selected inside it, or inside each item of a list. Its
            # whole value only where the engine has no form of a list and the role is served it all.
            phys = ctx.exposed_to_physical.get((table.table_id, sel_name), sel_name)
            held = _col(ctx.written(table.table_id, phys), root_alias)
            served = ctx.served_objects.get((table.table_id, sel_name))
            inside = object_or_items(
                sel_name,
                held,
                object_fields(
                    node_sel.selection_set.selections, served.stored if served is not None else None
                ),
                json_member(ctx, table, phys, held.copy())
                if served is not None and served.whole
                else None,
            )
            built.checked = True
            pairs.append(key_value(key, inside))
        else:
            phys = ctx.exposed_to_physical.get((table.table_id, sel_name), sel_name)
            value = json_member(
                ctx, table, phys, _col(ctx.written(table.table_id, phys), root_alias), built
            )
            if holds_decimals(ctx, table.table_id, phys):
                built.decimals.add(key)
            pairs.append(key_value(key, value))
    if not pairs and not is_emptied(nodes_sel):
        return None
    nodes_key = nodes_sel.alias.value if nodes_sel.alias else "nodes"
    objects = exp.JSONArrayAgg(this=json_object(pairs))
    column = ColumnRef(
        alias=None,
        column=nodes_key,
        field_name=nodes_key,
        nested_in=None,
        cardinality="one-to-many",
        is_agg=True,
        **built.stated(),
    )
    return as_(empty_list_if_none(objects), nodes_key), column, root_alias, joins, sources


#: Each aggregate function a HAVING compares, as its node.
_HAVING_FUNCS: dict[str, type[exp.AggFunc]] = {
    "sum": exp.Sum,
    "avg": exp.Avg,
    "stddev": exp.Stddev,
    "variance": exp.Variance,
    "min": exp.Min,
    "max": exp.Max,
}


def _compile_having(
    having_obj: dict[str, dict[str, Any]],
    collector: ParamCollector,
    table_id: int,
    ctx: CompilationContext,
    column_types: dict[str, str] | None = None,
) -> exp.Expr | None:  # REQ-913
    """Compile a HavingExp input object to a HAVING condition, None for none. ``column_types`` is the table's
    registered type by physical column: a sum, min or max of a sized numeric is compared as the
    number its digits are (REQ-1961).

    Maps aggregate function expressions:
      count: {gt: 3}         → COUNT(*) > $N
      sum: {amount: {gte: 1000}} → SUM("amount") >= $N
    """
    parts: list[exp.Expr] = []
    for key, value in having_obj.items():
        if key == "count":
            parts.extend(_sw._compile_column_filter(_count_all(), value, collector))
        elif key in _HAVING_FUNCS and isinstance(value, dict):
            for col_name, col_filter in value.items():
                phys = ctx.exposed_to_physical.get((table_id, col_name), col_name)
                aggregate = _HAVING_FUNCS[key](this=_col(ctx.written(table_id, phys)))
                # MIN/MAX are the column's type, and so is the SUM of a sized numeric; any other
                # SUM, and AVG/STDDEV/VARIANCE, compare as a Float.
                declared = (column_types or {}).get(phys)
                exact = key in ("min", "max") or (
                    key == "sum" and numeric_size(declared) is not None
                )
                kept = declared if exact else None
                parts.extend(_sw._compile_column_filter(aggregate, col_filter, collector, kept))
    return all_of(parts) if parts else None


def _ordered(node: exp.Expr, direction: str) -> exp.Ordered:
    """``node`` ordered in ``direction`` (one of sql_where's order directions)."""
    held = _sw._ORDERED.get(direction)
    if held is None:
        raise ValueError(f"Unknown order direction: {direction!r}")
    desc, nulls_first = held
    return exp.Ordered(this=node, desc=desc, nulls_first=nulls_first)


def _compile_group_by_order(  # REQ-2007, REQ-913
    order_by: list[dict],
    by_cols: list[str],
    table_id: int,
    ctx: CompilationContext,
) -> list[exp.Ordered]:
    """A group-by's ORDER BY terms, from its ``order_by`` entries in order: ``{aggregate: {count:
    dir}}`` or ``{aggregate: {func: {column: dir}}}`` orders by that aggregate, ``{groupKey: {key:
    dir}}`` by a group key. A key the statement does not group by is refused, naming it."""
    parts: list[exp.Ordered] = []
    for entry in order_by:
        for kind, spec in entry.items():
            if kind == "aggregate":
                for func, value in spec.items():
                    if func == "count":
                        parts.append(_ordered(_count_all(), value))
                        continue
                    for col_name, direction in value.items():
                        name = _written(ctx, table_id, col_name)
                        parts.append(_ordered(_AGG_FUNCS[func](this=_col(name)), direction))
            elif kind == "groupKey":
                for col_name, direction in spec.items():
                    if col_name not in by_cols:
                        raise ValueError(
                            f"order_by groupKey {col_name!r} is not a group key of this "
                            f"statement; it groups by {', '.join(by_cols)}"
                        )
                    parts.append(_ordered(_col(_written(ctx, table_id, col_name)), direction))
            else:
                raise ValueError(f"Unknown group-by order_by entry {kind!r}")
    return parts


def _group_distinct_on(  # REQ-654, REQ-213
    given: str | list[str] | None, by_cols: list[str], table_id: int, ctx: CompilationContext
) -> list[exp.Expr]:
    """The columns a group-by's ``distinct_on`` names. Its rows are its groups, so a column the
    statement does not group by is refused, naming it."""
    distinct: list[exp.Expr] = []
    for name in _sw._as_list(given) or []:
        if name not in by_cols:
            raise ValueError(
                f"distinct_on {name!r} is not a group key of this statement; it groups by "
                f"{', '.join(by_cols)}"
            )
        distinct.append(_col(_written(ctx, table_id, name)))
    return distinct


def _filtered(aggregate: exp.Expr, condition: exp.Expr | None) -> exp.Expr:
    """``aggregate FILTER (WHERE condition)``, each its own copy of the condition; the aggregate
    as it is for none."""
    if condition is None:
        return aggregate
    return exp.Filter(this=aggregate, expression=exp.Where(this=condition.copy()))


def _metric(ctx: CompilationContext, table: TableMeta, name: str) -> exp.Expr:
    """The registered metric ``name``'s aggregate expression, its own copy (REQ-1319)."""
    expression = ctx.metric_exprs.get((table.table_id, name))
    if expression is None:
        raise ValueError(f"metric {name!r} is not registered for table {table.table_name!r}")
    drift = ctx.refused_metrics.get((table.table_id, name))
    if drift is not None:  # REQ-2320
        raise JsonColumnDrift(*drift, reader=("metric", name))
    return expression.copy()


def _compiled(tree: exp.Select, **fields: object) -> CompiledQuery:  # object-ok: CompiledQuery's
    """A compiled query of the statement ``tree``, handed on with it (REQ-913,
    ``CompiledQuery.statement_tree``) as ``sql_gen.compiled_statement`` hands one."""
    sql = tree.sql(dialect="postgres")
    return CompiledQuery(sql=sql, built=(sql, tree), **fields)  # pyright: ignore[reportArgumentType]


def _conditions(  # noqa: PLR0913 -- a where's arguments and the table's parameters
    args: dict,
    table: TableMeta,
    ctx: CompilationContext,
    collector: ParamCollector,
    standard: frozenset[str],
) -> tuple[exp.Expr | None, dict]:
    """The WHERE of an aggregate read: its where's conjuncts, then each of the table's parameters
    (REQ-1986, REQ-1991: as on its base field); and those parameters. None for no condition."""
    conjuncts: list[exp.Expr] = []
    if "where" in args:
        conjuncts += _sw._where_parts(
            args["where"],
            collector,
            None,
            ctx.virtual_columns.get(table.table_id),
            table.table_id,
            ctx.exposed_to_physical,
            column_types=ctx.aggregate_columns,
            array_types=ctx.array_columns,
            postgraphile_tables=ctx.postgraphile_tables,
            where_values=ctx.where_values,
            written=ctx.written,
        )
    api_args = _sw.native_args(
        args,
        standard,
        ctx.parameter_names.get(table.table_id, {}),
        ctx.native_filter_columns.get(table.table_id, {}),
    )
    conjuncts += _sw.native_arg_conditions(api_args)
    return (all_of(conjuncts) if conjuncts else None), api_args


def _compile_group_by_field(  # REQ-196, REQ-197, REQ-213
    field_node: FieldNode,
    ctx: CompilationContext,
    variables: dict | None,
    use_catalog: bool = False,
) -> CompiledQuery:
    """Compile a _group_by root query field to SQL (REQ-654, REQ-655)."""
    root_name = field_node.alias.value if field_node.alias else field_node.name.value
    table = names_table.root_table(ctx, field_node.name.value)  # REQ-467
    collector = ParamCollector()
    sources = StatementSources(table)

    args: dict = {}
    if field_node.arguments:
        for arg in field_node.arguments:
            args[arg.name.value] = _sw._extract_value(arg.value, variables)

    by_cols: list[str] = args.get("by") or []
    if isinstance(by_cols, str):
        by_cols = [by_cols]
    phys_by_cols = [ctx.exposed_to_physical.get((table.table_id, col), col) for col in by_cols]

    sql_by_cols = [ctx.written(table.table_id, phys) for phys in phys_by_cols]

    # Parse aggregates sub-selection for requested functions and optional FILTER WHERE
    agg_filter_where: dict | None = None
    has_count = False
    cols_by_func: dict[str, list[str]] = {
        k: [] for k in ("sum", "avg", "stddev", "variance", "min", "max")
    }
    metric_names: list[str] = []  # REQ-1319

    if field_node.selection_set:
        for row_sel in field_node.selection_set.selections:
            if not isinstance(row_sel, FieldNode):
                continue
            if row_sel.name.value == "aggregate":
                if row_sel.arguments:
                    for agg_arg in row_sel.arguments:
                        if agg_arg.name.value == "where":
                            agg_filter_where = _sw._extract_value(agg_arg.value, variables) or None  # type: ignore[assignment]
                if row_sel.selection_set:
                    for agg_sel in row_sel.selection_set.selections:
                        if not isinstance(agg_sel, FieldNode):
                            continue
                        agg_name = agg_sel.name.value
                        if agg_name == "count":
                            has_count = True
                        elif agg_name in cols_by_func and agg_sel.selection_set:
                            cols_by_func[agg_name] = [
                                s.name.value
                                for s in agg_sel.selection_set.selections
                                if isinstance(s, FieldNode)
                            ]
                        elif agg_name == "metrics" and agg_sel.selection_set:  # REQ-1319
                            metric_names = [
                                s.name.value
                                for s in agg_sel.selection_set.selections
                                if isinstance(s, FieldNode)
                            ]

    # The FILTER (WHERE ...) of each aggregate, from aggregates.where (REQ-655): compiled once,
    # its values bound first, as its FILTER is written first.
    agg_filter: exp.Expr | None = None
    if agg_filter_where:
        agg_filter = _sw._compile_where(
            agg_filter_where,
            collector,
            None,
            ctx.virtual_columns.get(table.table_id),
            table.table_id,
            ctx.exposed_to_physical,
            column_types=ctx.aggregate_columns,
            array_types=ctx.array_columns,
            postgraphile_tables=ctx.postgraphile_tables,
            where_values=ctx.where_values,
            written=ctx.written,
        )

    select_parts: list[exp.Expr] = []
    columns: list[ColumnRef] = []
    _, _, col_aliases = _collect_agg_aliases(field_node)

    for col, phys, name in zip(by_cols, phys_by_cols, sql_by_cols, strict=True):
        select_parts.append(_col(name))
        columns.append(
            ColumnRef(
                alias=None,
                column=name,
                field_name=col,
                nested_in="groupKey",
                integer=(table.table_id, phys.lower()) in ctx.integer_columns,
                number=(table.table_id, phys.lower()) in ctx.number_columns,
                data_type=registered_type(ctx, table.table_id, phys),
            )
        )

    if has_count:
        select_parts.append(_filtered(_count_all(), agg_filter))
        columns.append(
            ColumnRef(alias=None, column="count", field_name="count", nested_in="aggregate")
        )

    for func_name in ("sum", "avg", "stddev", "variance", "min", "max"):
        for col_name in cols_by_func[func_name]:
            phys = ctx.exposed_to_physical.get((table.table_id, col_name), col_name)
            name = ctx.written(table.table_id, phys)
            select_parts.append(_filtered(_AGG_FUNCS[func_name](this=_col(name)), agg_filter))
            columns.append(
                ColumnRef(
                    alias=None,
                    column=name,
                    # A selected column's alias names its result, as on the aggregate root.
                    field_name=col_aliases.get(func_name, {}).get(col_name, col_name),
                    nested_in=f"aggregate.{func_name}",
                    integer=_integer_result(func_name, table.table_id, phys, ctx),
                    number=func_name in _COMPUTED,
                    data_type=_result_type(func_name, table.table_id, phys, ctx),
                )
            )

    # REQ-1319: metrics under group-by — the inlined aggregate expression groups per key.
    # A metric is a compound expression, so a per-function FILTER (WHERE ...) cannot wrap
    # it: requesting both is a hard error, never a silently-unfiltered result.
    if metric_names and agg_filter is not None:
        raise ValueError("metrics fields do not support the aggregate where/FILTER argument")
    for m_name in metric_names:
        select_parts.append(_metric(ctx, table, m_name))
        columns.append(
            ColumnRef(
                alias=None,
                column=m_name,
                field_name=m_name,
                nested_in="aggregate.metrics",
            )
        )

    _emptied_functions(field_node, "aggregate", {}, select_parts, columns)
    assert field_node.selection_set is not None
    if any(
        isinstance(s, FieldNode) and s.name.value == "aggregate" and is_emptied(s)
        for s in field_node.selection_set.selections
    ):
        from provisa.compiler.sql_selection import emptied_field

        emptied_field("aggregate", None, None, None, select_parts, columns)

    if is_emptied(field_node):
        # Each group is an object with no field.
        from provisa.compiler.sql_selection import row_number

        columns.clear()
        select_parts = [_row_identity(row_number(), columns)]

    # Each group's rows, a column of the group's own row.
    nodes = _nodes_column(field_node, ctx, table, variables, use_catalog, collector)
    if nodes is not None:
        select_parts.append(nodes[0])
        columns.append(nodes[1])
        sources.merge(nodes[4])

    if not select_parts:
        select_parts = [_col(sql_by_cols[0])] if sql_by_cols else [exp.Literal.number(1)]

    # After the aggregate filter's and the nodes' values: its where's are bound next.
    where, api_args = _conditions(args, table, ctx, collector, _GROUP_BY_ARGS)

    # REQ-655: HAVING clause
    having = None
    if "having" in args:
        having = _compile_having(
            args["having"],
            collector,
            table.table_id,
            ctx,
            dict(ctx.aggregate_columns.get(table.table_id, [])),
        )

    order: list[exp.Ordered] = []
    if "order_by" in args:
        order_by_val = args["order_by"]
        if isinstance(order_by_val, dict):
            order_by_val = [order_by_val]
        order = _compile_group_by_order(order_by_val, by_cols, table.table_id, ctx)

    from provisa.compiler.sql_selection import distinct_order, numbered_distinct

    distinct = _group_distinct_on(args.get("distinct_on"), by_cols, table.table_id, ctx)

    limit = param(collector, whole_number(args["limit"])) if "limit" in args else None
    offset = param(collector, whole_number(args["offset"])) if "offset" in args else None

    tree = select(
        select_parts,
        table_node(table, use_catalog, nodes[2] if nodes is not None else None),
        joins=nodes[3] if nodes is not None else None,
        where=where,
        group=[_col(c) for c in sql_by_cols],
    )
    if having is not None:
        tree.set("having", exp.Having(this=having))
    if distinct:
        # Its rows are its groups, told apart by what it groups by (REQ-654, REQ-213).
        groups: list[exp.Expr] = [_col(c) for c in sql_by_cols]
        tree = numbered_distinct(tree, distinct, distinct_order(distinct, order, groups))
    elif order:
        tree.set("order", exp.Order(expressions=order))
    # Over the groups kept, as a plain list's are over its rows.
    if limit is not None:
        tree.set("limit", exp.Limit(expression=limit))
    if offset is not None:
        tree.set("offset", exp.Offset(expression=offset))

    return _compiled(
        tree,
        params=collector.params,
        value_reads=collector.value_reads,
        root_field=root_name,
        canonical_field=field_node.name.value,
        columns=columns,
        sources=set(sources),
        table_ids=frozenset(sources.table_ids),
        is_group_by=True,
        group_by_columns=list(by_cols),
        api_args=api_args,
        has_nodes=nodes is not None,
    )


def _compile_aggregate_field(  # REQ-196, REQ-197, REQ-198, REQ-199
    field_node: FieldNode,
    ctx: CompilationContext,
    variables: dict | None,
    use_catalog: bool = False,
) -> CompiledQuery:
    """Compile an _aggregate root query field to SQL."""
    root_name = field_node.alias.value if field_node.alias else field_node.name.value
    table = names_table.root_table(ctx, field_node.name.value)  # REQ-467
    collector = ParamCollector()
    sources = StatementSources(table)

    has_count, cols_by_func, metric_names, has_nodes = _collect_requested_agg_funcs(field_node)

    agg_key, func_aliases, col_aliases = _collect_agg_aliases(field_node)

    # Build SELECT items for aggregate functions
    select_parts: list[exp.Expr] = []
    columns: list[ColumnRef] = []

    if has_count:
        select_parts.append(_count_all())
        columns.append(ColumnRef(alias=None, column="count", field_name="count", nested_in=agg_key))

    for func_name in ("sum", "avg", "stddev", "variance", "min", "max"):
        sp, cr = _build_agg_func_parts(
            func_name,
            cols_by_func[func_name],
            agg_key,
            func_aliases,
            col_aliases,
            table.table_id,
            ctx,
        )
        select_parts.extend(sp)
        columns.extend(cr)

    # REQ-1319: metrics block — each selected metric inlines its precompiled physical
    # aggregate expression as another select item, so a metric lowers into the same
    # aggregate SQL as the sum/avg fields (one pipeline, one governance path).
    _metrics_key = func_aliases.get("metrics", "metrics")
    for m_name in metric_names:
        m_field = col_aliases.get("metrics", {}).get(m_name, m_name)
        metric = _metric(ctx, table, m_name)
        select_parts.append(as_(metric, m_field) if m_field != m_name else metric)
        columns.append(
            ColumnRef(
                alias=None,
                column=m_name,
                field_name=m_field,
                nested_in=f"{agg_key}.{_metrics_key}",
            )
        )

    _emptied_functions(field_node, agg_key, func_aliases, select_parts, columns)

    # The rows it aggregates, a column of its one row.
    nodes = (
        _nodes_column(field_node, ctx, table, variables, use_catalog, collector)
        if has_nodes
        else None
    )
    if nodes is not None:
        select_parts.append(nodes[0])
        columns.append(nodes[1])
        sources.merge(nodes[4])

    emptied = is_emptied(field_node)
    if emptied:
        # Its one row is an object with no field, answered as a row with a row's identity alone.
        select_parts.append(_row_identity(_count_all(), columns))
    elif not select_parts:
        select_parts.append(exp.Literal.number(1))

    # Process arguments (where)
    args = {}
    if field_node.arguments:
        for arg in field_node.arguments:
            args[arg.name.value] = _sw._extract_value(arg.value, variables)
    where, api_args = _conditions(args, table, ctx, collector, _AGGREGATE_ARGS)

    tree = select(
        select_parts,
        table_node(table, use_catalog, nodes[2] if nodes is not None else None),
        joins=nodes[3] if nodes is not None else None,
        where=where,
    )
    if metric_names:
        # REQ-2462: a metric's condition is also the WHERE where that cannot change the result.
        with_metric_condition(tree)
    return _compiled(
        tree,
        params=collector.params,
        value_reads=collector.value_reads,
        root_field=root_name,
        canonical_field=field_node.name.value,
        columns=columns,
        sources=set(sources),
        table_ids=frozenset(sources.table_ids),
        has_nodes=nodes is not None,
        # REQ-196: answered as {aggregate, nodes}, nodes selected or not
        is_aggregate=not emptied,
        single_row=emptied,
        agg_alias=agg_key,
        api_args=api_args,
    )
