# Copyright (c) 2026 Kenneth Stott
# Canary: 8fcae53e-8f0e-496d-941b-a04721eae752
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Physical ↔ GraphQL name translation for the JSON:API surface.

JSON:API is an API over the SQL plane, so every name it accepts in a query parameter and every
key it emits in a document is the *physical* column or relationship name. The GQL naming
convention (camelCase under ``apollo_graphql``) is the GraphQL surface's alone — REQ-471 keeps the
two authorities separate — and JSON:API only borrows it for the GraphQL text it synthesizes.
Requests translate physical → GQL at that emit boundary and responses translate back, which is the
rule ``?groupBy=`` (REQ-1361) and gRPC's ``include`` (REQ-1408) already follow.
"""

# Requirements: REQ-471, REQ-1361, REQ-1408, REQ-1417

from __future__ import annotations

from typing import Any

from graphql import GraphQLObjectType, GraphQLSchema

from provisa.api._query_helpers import get_scalar_fields
from provisa.api.command_fields import CommandField
from provisa.api.value_schemas import command_table_id
from provisa.compiler.naming import apply_sql_name
from provisa.compiler.object_columns import (
    is_object_column,
    object_type,
    selection_text,
    served_fields,
)


def column_fields(schema: GraphQLSchema, table: str) -> list[str]:
    """The GraphQL names of the columns the root field ``table`` serves, which are the columns the
    router takes and the description declares: its scalar fields without the virtual sentinels."""
    return [f for f in get_scalar_fields(schema, table) if not is_sentinel(f)]


def attribute_fields(schema: GraphQLSchema, ctx: Any, table: str) -> list[str]:
    """The GraphQL names of every column the root field ``table`` serves as an attribute: its scalar
    fields (:func:`column_fields`) and its object columns, each an attribute whose value is an
    object, in the schema's order."""
    query_type = schema.query_type
    if query_type is None or table not in query_type.fields:
        return []
    row_type = object_type(query_type.fields[table].type)
    if row_type is None:
        return []
    meta = ctx.tables[table]
    scalars = set(column_fields(schema, table))
    return [
        name
        for name in row_type.fields
        if name in scalars or is_object_column(ctx, meta.type_name, meta.table_id, name)
    ]


def attribute_selections(row_type: GraphQLObjectType, names: list[str]) -> list[str]:
    """The GraphQL selection of each attribute: its name, an object column's with every field the
    role is served inside it."""
    return [selection_text({n: served_fields(row_type.fields[n].type)}) for n in names]


def is_sentinel(field: str) -> bool:
    """Whether ``field`` is a virtual field, which is no column."""
    return field.startswith("_") and field.endswith("_")


def command_name_map(cf: CommandField, ctx: Any, gql_scalars: list[str]) -> dict[str, str]:
    """``gql → served`` for the columns of a command's rows. The rows of a registered table are
    served by its physical names; a command's own rows by the names its contract declares, which
    are its GraphQL fields' names."""
    table_id = command_table_id(cf, ctx)
    if table_id is None:
        return {g: g for g in gql_scalars}
    return scalar_name_maps(ctx, table_id, gql_scalars)[0]


def scalar_name_maps(
    ctx: Any, table_id: int, gql_scalars: list[str]
) -> tuple[dict[str, str], dict[str, str]]:
    """``(gql → physical, physical → gql)`` for one table's scalar columns.

    ``ctx.exposed_to_physical`` is the compiler's own record of the rename, so it is the authority
    here rather than a second application of the convention. It records a column only when the
    exposed name differs (compiler/context.py::_register_columns ``if gql != phys``), so a column
    absent from it is one the convention left alone and its physical name *is* its GQL name.
    """
    gql_to_physical = {g: ctx.exposed_to_physical.get((table_id, g), g) for g in gql_scalars}
    return gql_to_physical, {p: g for g, p in gql_to_physical.items()}


def physical_rel_name(gql_name: str) -> str:
    """The physical spelling of one relationship field name.

    A relationship field name is minted by ``naming.rel_field_name``, which joins its words with
    ``_`` and then applies the GQL convention, so the physical spelling is that same name under the
    SQL plane's convention (REQ-471) — identity when the two conventions agree. Every surface that
    needs this name calls here rather than transliterating the casing itself; the admin API exposes
    it as ``RelationshipType.physical_name`` so the UI never has to.
    """
    return apply_sql_name(gql_name)


def relationship_name_maps(gql_rels: list[str]) -> tuple[dict[str, str], dict[str, str]]:
    """``(gql → physical, physical → gql)`` for relationship field names."""
    gql_to_physical = {g: physical_rel_name(g) for g in gql_rels}
    return gql_to_physical, {p: g for g, p in gql_to_physical.items()}


def relationship_scalar_maps(
    ctx: Any, type_name: str, rel_scalars: dict[str, list[str]]
) -> tuple[dict[str, dict[str, str]], dict[str, dict[str, str]]]:
    """Per-relationship column maps: ``(gql → physical, physical → gql)`` keyed by GQL rel name.

    The related table's id comes from the join the compiler registered for that field
    (``ctx.joins[(type_name, rel)].target``, compiler/context.py::_register_relationship_joins), so
    the same ``exposed_to_physical`` authority covers a sideloaded table's columns as covers the
    base table's. A relationship field the schema exposes always has that join — it is what
    generated the field — so a missing key is a broken context, not a case to paper over.
    """
    gql_to_physical: dict[str, dict[str, str]] = {}
    physical_to_gql: dict[str, dict[str, str]] = {}
    for rel, columns in rel_scalars.items():
        target_id = ctx.joins[(type_name, rel)].target.table_id
        gql_to_physical[rel], physical_to_gql[rel] = scalar_name_maps(ctx, target_id, columns)
    return gql_to_physical, physical_to_gql
