# Copyright (c) 2026 Kenneth Stott
# Canary: 2d64a447-3257-42f8-977c-73532c3acb87
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Aggregate type generation for GraphQL schema (Phase AD3).

Generates <Table>_aggregate root query fields with count, sum, avg, min, max.
"""

# Requirements: REQ-196, REQ-197, REQ-1961

from __future__ import annotations

from typing import cast

from graphql import (
    GraphQLField,
    GraphQLFloat as _GraphQLFloat,
    GraphQLInputField,
    GraphQLInputObjectType,
    GraphQLInt as _GraphQLInt,
    GraphQLList,
    GraphQLNonNull,
    GraphQLObjectType,
    GraphQLScalarType,
)

from provisa.compiler.introspect import ColumnMetadata
from provisa.compiler.naming import hasura_type_name
from provisa.compiler.type_map import (
    FILTER_TYPE_MAP,
    DecimalFilter,
    column_type_to_graphql,
    registered_filter_type,
    served_graphql_type,
)
from provisa.core.numeric_type import numeric_size

GraphQLFloat: GraphQLScalarType = cast(GraphQLScalarType, _GraphQLFloat)
GraphQLInt: GraphQLScalarType = cast(GraphQLScalarType, _GraphQLInt)

# the engine types eligible for SUM/AVG (numeric only)
NUMERIC_TYPES = {
    "tinyint",
    "smallint",
    "integer",
    "int",
    "bigint",
    "real",
    "double",
    "decimal",
    "numeric",
}

# the engine types eligible for MIN/MAX (numeric + comparable string/temporal)
COMPARABLE_TYPES = NUMERIC_TYPES | {
    "varchar",
    "char",
    "date",
    "timestamp",
    "timestamp with time zone",
    "timestamptz",  # REQ-2050
}


def _base_type(column_type: str) -> str:
    """Normalize parameterized types: varchar(100) -> varchar."""
    return column_type.lower().split("(")[0].strip()


def _is_numeric(column_type: str) -> bool:
    return _base_type(column_type) in NUMERIC_TYPES


def _is_comparable(column_type: str) -> bool:
    return _base_type(column_type) in COMPARABLE_TYPES


def _classify_columns(
    visible_columns: list[dict],
    column_metadata: dict[str, ColumnMetadata],
) -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
    """Return (numeric_cols, comparable_cols) as (col_name, column_type) tuples."""
    numeric_cols: list[tuple[str, str]] = []
    comparable_cols: list[tuple[str, str]] = []
    for col in visible_columns:
        col_name = col["column_name"]
        meta = column_metadata.get(col_name.lower())
        if meta is None:
            continue
        if _is_numeric(meta.data_type):
            numeric_cols.append((col_name, meta.subtype or meta.data_type))  # REQ-2171
        if _is_comparable(meta.data_type):
            comparable_cols.append((col_name, meta.subtype or meta.data_type))  # REQ-2171
    return numeric_cols, comparable_cols


def _is_exact(column_type: str) -> bool:
    """Whether a classified column is a sized numeric, whose sum is exact and carried as the
    column is: its digits, declared and compared as the column's (REQ-1961). Money is not one."""
    return numeric_size(column_type) is not None


def _named(
    numeric_cols: list[tuple[str, str]],
    comparable_cols: list[tuple[str, str]],
    field_names: dict[str, str],
) -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
    """The classified columns under their GraphQL field names (REQ-196): the aggregate of a
    column is named as the column is on the row type."""
    return (
        [(field_names[c], t) for c, t in numeric_cols],
        [(field_names[c], t) for c, t in comparable_cols],
    )


def _agg_type_name(
    type_name: str, provisa_suffix: str, hasura_suffix: str, hasura: str | None
) -> str:
    """An aggregate type's name: Provisa's (``OrdersSumFields``), or for a Hasura-preset table
    Hasura's (``orders_sum_fields`` / ``OrdersSumFields``, REQ-194)."""
    if hasura is None:
        return f"{type_name}{provisa_suffix}"
    return hasura_type_name(hasura, type_name, hasura_suffix)


def build_agg_fields_type(  # REQ-196
    type_name: str,
    visible_columns: list[dict],
    column_metadata: dict[str, ColumnMetadata],
    field_names: dict[str, str],
    metrics: list[dict] | None = None,
    hasura: str | None = None,
    *,
    exact_decimals: bool,
) -> GraphQLObjectType:
    """Build {TypeName}AggregateFields type (count, sum, avg, stddev, variance, min, max).

    ``field_names`` maps each physical column to the field name the table's row type gives it
    (alias, else the naming convention); a column's aggregate fields carry the same name.

    ``metrics`` (REQ-1319) adds a ``metrics`` block: one typed field per governed metric
    whose expression references this table, documented from the metric's description +
    ai_context so introspection carries the business definition.

    ``exact_decimals`` (REQ-2171) says how a sized numeric's sum, min and max are served, as the
    column is: the string of its exact digits, else the number of them.
    """
    numeric_cols, comparable_cols = _named(
        *_classify_columns(visible_columns, column_metadata), field_names
    )

    metrics_type: GraphQLObjectType | None = None
    if metrics:
        metric_fields: dict[str, GraphQLField] = {}
        for m in metrics:
            datatype = m.get("datatype")
            m_type = column_type_to_graphql(datatype) if datatype else GraphQLFloat
            # REQ-1319: description + ai_context become the introspection field docs.
            m_desc = (
                "\n\n".join(p for p in (m.get("description"), m.get("ai_context")) if p) or None
            )
            metric_fields[m["name"]] = GraphQLField(m_type, description=m_desc)  # type: ignore[arg-type]
        metrics_type = cast(
            GraphQLObjectType,
            GraphQLObjectType(
                _agg_type_name(type_name, "MetricsFields", "metrics_fields", hasura),
                lambda f=metric_fields: f,
            ),
        )

    sum_type: GraphQLObjectType | None = None
    if numeric_cols:
        sum_fields = {
            col_name: GraphQLField(
                served_graphql_type(column_type, None, exact_decimals=exact_decimals)  # type: ignore[arg-type]
                if _is_exact(column_type)
                else GraphQLFloat
            )
            for col_name, column_type in numeric_cols
        }
        sum_type = cast(
            GraphQLObjectType,
            GraphQLObjectType(
                _agg_type_name(type_name, "SumFields", "sum_fields", hasura), lambda f=sum_fields: f
            ),
        )

    avg_type: GraphQLObjectType | None = None
    if numeric_cols:
        avg_fields = {col_name: GraphQLField(GraphQLFloat) for col_name, _ in numeric_cols}
        avg_type = cast(
            GraphQLObjectType,
            GraphQLObjectType(
                _agg_type_name(type_name, "AvgFields", "avg_fields", hasura), lambda f=avg_fields: f
            ),
        )

    stddev_type: GraphQLObjectType | None = None
    variance_type: GraphQLObjectType | None = None
    if numeric_cols:
        stddev_fields = {col_name: GraphQLField(GraphQLFloat) for col_name, _ in numeric_cols}
        stddev_type = cast(
            GraphQLObjectType,
            GraphQLObjectType(
                _agg_type_name(type_name, "StddevFields", "stddev_fields", hasura),
                lambda f=stddev_fields: f,
            ),
        )
        variance_fields = {col_name: GraphQLField(GraphQLFloat) for col_name, _ in numeric_cols}
        variance_type = cast(
            GraphQLObjectType,
            GraphQLObjectType(
                _agg_type_name(type_name, "VarianceFields", "variance_fields", hasura),
                lambda f=variance_fields: f,
            ),
        )

    min_type: GraphQLObjectType | None = None
    if comparable_cols:
        min_fields = {}
        for col_name, column_type in comparable_cols:
            # REQ-1961, REQ-2171: a sized numeric's digits, as the column is served
            gql_type = served_graphql_type(column_type, None, exact_decimals=exact_decimals)
            min_fields[col_name] = GraphQLField(gql_type)  # type: ignore[arg-type]
        min_type = cast(
            GraphQLObjectType,
            GraphQLObjectType(
                _agg_type_name(type_name, "MinFields", "min_fields", hasura), lambda f=min_fields: f
            ),
        )

    max_type: GraphQLObjectType | None = None
    if comparable_cols:
        max_fields = {}
        for col_name, column_type in comparable_cols:
            # REQ-1961, REQ-2171: a sized numeric's digits, as the column is served
            gql_type = served_graphql_type(column_type, None, exact_decimals=exact_decimals)
            max_fields[col_name] = GraphQLField(gql_type)  # type: ignore[arg-type]
        max_type = cast(
            GraphQLObjectType,
            GraphQLObjectType(
                _agg_type_name(type_name, "MaxFields", "max_fields", hasura), lambda f=max_fields: f
            ),
        )

    agg_inner_fields: dict[str, GraphQLField] = {
        "count": GraphQLField(GraphQLNonNull(GraphQLInt)),
    }
    if sum_type:
        agg_inner_fields["sum"] = GraphQLField(sum_type)
    if avg_type:
        agg_inner_fields["avg"] = GraphQLField(avg_type)
    if stddev_type:
        agg_inner_fields["stddev"] = GraphQLField(stddev_type)
    if variance_type:
        agg_inner_fields["variance"] = GraphQLField(variance_type)
    if min_type:
        agg_inner_fields["min"] = GraphQLField(min_type)
    if max_type:
        agg_inner_fields["max"] = GraphQLField(max_type)
    if metrics_type:
        # REQ-1319: governed metric values computed over this table's rows.
        agg_inner_fields["metrics"] = GraphQLField(metrics_type)

    return cast(
        GraphQLObjectType,
        GraphQLObjectType(
            _agg_type_name(type_name, "AggregateFields", "aggregate_fields", hasura),
            lambda f=agg_inner_fields: f,
        ),
    )


def build_having_exp_type(  # REQ-197
    type_name: str,
    visible_columns: list[dict],
    column_metadata: dict[str, ColumnMetadata],
    field_names: dict[str, str],
) -> GraphQLInputObjectType | None:
    """Build {TypeName}HavingExp input type for HAVING clause filtering.

    Mirrors AggregateFields structure, field names included, but uses comparison operator inputs.
    """
    numeric_cols, comparable_cols = _named(
        *_classify_columns(visible_columns, column_metadata), field_names
    )

    int_filter = FILTER_TYPE_MAP.get(GraphQLInt)
    float_filter = FILTER_TYPE_MAP.get(GraphQLFloat)

    fields: dict[str, GraphQLInputField] = {}

    if int_filter:
        fields["count"] = GraphQLInputField(int_filter)

    for fname in ("sum", "avg", "stddev", "variance"):
        if numeric_cols and float_filter:
            sub_fields = {
                col_name: GraphQLInputField(
                    DecimalFilter if fname == "sum" and _is_exact(column_type) else float_filter
                )
                for col_name, column_type in numeric_cols
            }
            sub_type = cast(
                GraphQLInputObjectType,
                GraphQLInputObjectType(
                    f"{type_name}HavingExp{fname.capitalize()}",
                    lambda f=sub_fields: f,
                ),
            )
            fields[fname] = GraphQLInputField(sub_type)

    for fname in ("min", "max"):
        if comparable_cols:
            sub_fields: dict[str, GraphQLInputField] = {}
            for col_name, column_type in comparable_cols:
                filter_type = registered_filter_type(column_type, None)
                if filter_type:
                    sub_fields[col_name] = GraphQLInputField(filter_type)
            if sub_fields:
                sub_type = cast(
                    GraphQLInputObjectType,
                    GraphQLInputObjectType(
                        f"{type_name}HavingExp{fname.capitalize()}",
                        lambda f=sub_fields: f,
                    ),
                )
                fields[fname] = GraphQLInputField(sub_type)

    if not fields:
        return None

    return cast(
        GraphQLInputObjectType, GraphQLInputObjectType(f"{type_name}HavingExp", lambda f=fields: f)
    )


def build_aggregate_types(  # REQ-196
    type_name: str,
    visible_columns: list[dict],
    column_metadata: dict[str, ColumnMetadata],
    row_type: GraphQLObjectType,
    field_names: dict[str, str],
    agg_fields_type: GraphQLObjectType | None = None,
    hasura: str | None = None,
    *,
    exact_decimals: bool,
) -> GraphQLObjectType | None:
    """Build <Table>Aggregate type with aggregate fields and nodes.

    Returns None if no columns are eligible for aggregation.
    """
    if agg_fields_type is None:
        agg_fields_type = build_agg_fields_type(
            type_name,
            visible_columns,
            column_metadata,
            field_names,
            hasura=hasura,
            exact_decimals=exact_decimals,
        )

    aggregate_type = cast(
        GraphQLObjectType,
        GraphQLObjectType(
            _agg_type_name(type_name, "Aggregate", "aggregate", hasura),
            lambda: {
                "aggregate": GraphQLField(agg_fields_type),
                "nodes": GraphQLField(GraphQLList(GraphQLNonNull(row_type))),
            },
        ),
    )

    return aggregate_type


def build_group_by_order_by_type(  # REQ-2007
    type_name: str,
    visible_columns: list[dict],
    column_metadata: dict[str, ColumnMetadata],
    field_names: dict[str, str],
    key_names: list[str],
) -> GraphQLInputObjectType:
    """Build {TypeName}GroupByOrderBy: one entry of a group-by's ``order_by`` list, shaped like
    the result and ``having``. ``aggregate`` orders by count or by a function of a column (under
    the column's row-type field name); ``groupKey`` orders by a group key, offered for every
    column ``by`` can name -- one the statement does not group by is refused when it is compiled.
    """
    from provisa.compiler.schema_directives import OrderDirection

    numeric_cols, comparable_cols = _named(
        *_classify_columns(visible_columns, column_metadata), field_names
    )
    agg_fields: dict[str, GraphQLInputField] = {"count": GraphQLInputField(OrderDirection)}
    for fname, cols in (
        ("sum", numeric_cols),
        ("avg", numeric_cols),
        ("stddev", numeric_cols),
        ("variance", numeric_cols),
        ("min", comparable_cols),
        ("max", comparable_cols),
    ):
        if not cols:
            continue
        sub_fields = {name: GraphQLInputField(OrderDirection) for name, _ in cols}
        agg_fields[fname] = GraphQLInputField(
            cast(
                GraphQLInputObjectType,
                GraphQLInputObjectType(
                    f"{type_name}GroupByOrderBy{fname.capitalize()}", lambda f=sub_fields: f
                ),
            )
        )
    aggregate_type = cast(
        GraphQLInputObjectType,
        GraphQLInputObjectType(f"{type_name}GroupByOrderByAggregate", lambda f=agg_fields: f),
    )
    key_fields = {name: GraphQLInputField(OrderDirection) for name in key_names}
    key_type = cast(
        GraphQLInputObjectType,
        GraphQLInputObjectType(f"{type_name}GroupByOrderByKey", lambda f=key_fields: f),
    )
    return cast(
        GraphQLInputObjectType,
        GraphQLInputObjectType(
            f"{type_name}GroupByOrderBy",
            lambda: {
                "aggregate": GraphQLInputField(aggregate_type),
                "groupKey": GraphQLInputField(key_type),
            },
        ),
    )
