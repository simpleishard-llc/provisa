# Copyright (c) 2026 Kenneth Stott
# Canary: 769b1c14-bbf6-4843-98e9-85cd1c984336
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Input-type and column-field builders for the generated GraphQL schema.

Leaf layer below schema_gen: turns a _TableInfo into GraphQL column fields,
WHERE/order_by/distinct_on inputs, and db-field argument maps. Depends only on
schema_directives, naming, type_map, and enum_detect — never on schema_gen.
"""

import weakref
from collections.abc import Callable
from typing import cast

from graphql import (
    GraphQLArgument,
    GraphQLEnumType,
    GraphQLEnumValue,
    GraphQLField,
    GraphQLInputField,
    GraphQLInputObjectType,
    GraphQLList,
    GraphQLNonNull,
    GraphQLObjectType,
    GraphQLOutputType,
    GraphQLScalarType,
)

from provisa.compiler import hasura_schema
from provisa.compiler.enum_detect import resolve_column_type
from provisa.compiler.naming import (
    POSTGRAPHILE_LOGICALS,
    POSTGRAPHILE_OPERATORS,
    SYSTEM_SCHEMA_GQL_PREFIX,
    apply_gql_name,
    hasura_argument_name,
    postgraphile_comparison_type,
    postgraphile_filter_type,
    to_type_name,
)
from provisa.compiler.object_columns import object_field_name
from provisa.compiler.type_map import (
    FILTER_TYPE_MAP,
    NativeArrayFilter,
    array_filter_type,
    array_graphql_type,
    native_array_type,
    nested_column_graphql_type,
    registered_filter_type,
    served_graphql_type,
    served_nested_graphql_type,
)
from provisa.compiler.schema_types import _TableInfo
from provisa.core.modeling_tags import column_comment
from provisa.core.native_types import natively_nested
from provisa.compiler.schema_directives import (
    GraphQLBoolean,
    GraphQLFloat,
    GraphQLInt,
    GraphQLString,
    OrderDirection,
)

_OBJECT_FIELD_TYPE_MAP: dict[str, GraphQLScalarType] = {
    "string": GraphQLString,
    "integer": GraphQLInt,
    "number": GraphQLFloat,
    "boolean": GraphQLBoolean,
}


def _build_object_type(
    col_name: str,
    object_fields: list[dict],
    override: str | None,
    registry: dict[str, GraphQLObjectType],
    owner: str,
    type_prefix: str = "",
) -> GraphQLObjectType:
    """The GraphQLObjectType of an object column, or of an object inside one.

    Named for the column alone (``ContactObject``), and shared under that name by every column of
    the name served the same fields. One served other fields, as where a role is hidden a field of
    one table's column and not of another's, is a type of its own, named for its ``owner`` too:
    its table's type and the path to it (``Pets_ContactObject``)."""
    sub_fields: dict[str, GraphQLField] = {}
    for sf in object_fields:
        sf_name = sf["name"]
        sf_alias = object_field_name(sf, override)
        nested = sf.get("fields") or []
        if nested and sf.get("type") == "object":
            sf_gql: GraphQLOutputType = _build_object_type(
                sf_name, nested, override, registry, f"{owner}_{to_type_name(col_name)}"
            )
        else:
            sf_gql = _OBJECT_FIELD_TYPE_MAP.get(sf.get("type", "string"), GraphQLString)
        sub_fields[sf_alias] = GraphQLField(sf_gql, description=sf.get("description"))
    served = {name: field.type for name, field in sub_fields.items()}
    shared_name = type_prefix + to_type_name(col_name) + "Object"
    own_name = f"{owner}_{to_type_name(col_name)}Object"
    for type_name in (shared_name, own_name):
        held = registry.get(type_name)
        if held is None:
            obj_type = cast(GraphQLObjectType, GraphQLObjectType(type_name, lambda: sub_fields))
            registry[type_name] = obj_type
            return obj_type
        if {name: field.type for name, field in held.fields.items()} == served:
            return held
    raise ValueError(f"object type {own_name!r} is already that of a column with other fields")


def _build_column_fields(  # REQ-008, REQ-010, REQ-039, REQ-155, REQ-156, REQ-221
    table: _TableInfo,
    override: str | None = None,
    enum_types: dict | None = None,
    object_type_registry: dict[str, GraphQLObjectType] | None = None,
    governed_gql_types: set[str] | None = None,
    masked: frozenset[tuple[int, str]] = frozenset(),
) -> dict[str, GraphQLField]:
    """Build GraphQL fields for visible columns.

    Naming priority: explicit alias > convention-based alias > raw column name.
    Enum columns are mapped to GraphQLEnumType when enum_types is provided (REQ-221).
    A column the role reads under a mask (``masked``: table id, column) is nullable, whatever its
    declaration (REQ-2131).
    """
    fields: dict[str, GraphQLField] = {}
    _enums = enum_types or {}
    _obj_registry: dict[str, GraphQLObjectType] = (
        object_type_registry if object_type_registry is not None else {}
    )
    _governed = governed_gql_types or set()
    for col in table.visible_columns:
        col_name = col["column_name"]
        if _governed and col.get("gql_object_type") in _governed:
            continue
        meta = table.column_metadata.get(col_name.lower())
        if meta is None:
            import logging as _clog

            _clog.getLogger(__name__).warning(
                "Registered column %r on table %r not found in the engine metadata — skipping.",
                col_name,
                table.table_name,
            )
            continue
        object_fields = col.get("object_fields")
        if isinstance(object_fields, str):
            import json as _json

            object_fields = _json.loads(object_fields)
        nested_type = served_nested_graphql_type(  # REQ-1965, REQ-2171
            col, exact_decimals=table.exact_decimals
        )
        if col.get("embedding"):
            # REQ-424: an embedding is the list of its components, never REQ-1965's JSON value
            gql_type = array_graphql_type(meta.data_type)
        elif nested_type is not None and not object_fields:
            gql_type = nested_type
        elif object_fields and meta.data_type in ("json", "jsonb"):
            _type_prefix = ""
            if table.domain_id in SYSTEM_SCHEMA_GQL_PREFIX:
                # REQ-2163: a system schema's object types carry its prefix as its table types do.
                _type_prefix = SYSTEM_SCHEMA_GQL_PREFIX[table.domain_id].upper() + "_"
            elif "__" in table.type_name:
                _type_prefix = table.type_name.split("__", 1)[0] + "__"
            gql_type: GraphQLOutputType = _build_object_type(
                col_name, object_fields, override, _obj_registry, table.type_name, _type_prefix
            )
        else:
            nullable = meta.is_nullable or (table.table_id, col_name) in masked  # REQ-2131
            enum_gql = resolve_column_type(meta.data_type, _enums)
            if enum_gql is not None:
                gql_type = enum_gql if nullable else GraphQLNonNull(enum_gql)
            else:
                scalar_type = served_graphql_type(
                    meta.data_type, meta.subtype, exact_decimals=table.exact_decimals
                )
                if not nullable and not isinstance(scalar_type, GraphQLList):
                    gql_type = GraphQLNonNull(scalar_type)
                else:
                    gql_type = scalar_type
        # Naming priority: explicit alias > convention > raw name
        explicit_alias = col.get("alias")
        if explicit_alias:
            field_name = explicit_alias
        else:
            conv_alias = apply_gql_name(col_name, override)
            field_name = conv_alias if conv_alias else col_name
        # REQ-1415: a tagged column's description lists the table's role and the column's tags.
        col_tags = col.get("tags") or ()
        description = (
            column_comment(col.get("description"), table.modeling_role, col_tags)
            if col_tags
            else col.get("description")
        )
        fields[field_name] = GraphQLField(
            gql_type,
            description=description,
            # REQ-1375: the 'deprecated' tag's reason (+ removal date) as the standard
            # @deprecated directive, which Apollo and every SDL consumer honors natively.
            deprecation_reason=col.get("deprecation_reason"),
        )
    return fields


def _gql_col_name(col: dict, table: _TableInfo) -> str:
    """Return the GQL-exposed name for a column (alias > convention > raw physical)."""
    if alias := col.get("alias"):
        return alias
    raw = col["column_name"]
    conv = apply_gql_name(raw, table.gql_convention_override)
    return conv if conv else raw


def _comparison(
    table: _TableInfo, provisa_filter: GraphQLInputObjectType
) -> GraphQLInputObjectType:
    """The comparison a column of ``table`` is filtered by: Provisa's filter, for a Hasura-preset
    table its Hasura comparison expression (REQ-194), for a PostGraphile-preset table its
    connection-filter comparison (REQ-2398)."""
    if table.postgraphile:
        return postgraphile_comparison(provisa_filter)
    if table.hasura is None:
        return provisa_filter
    return hasura_schema.hasura_comparison(table.hasura, provisa_filter)


#: REQ-2398: each Provisa filter's connection-filter comparison, one instance per filter
#: instance, so a schema holds each name once, as it holds each filter once.
_POSTGRAPHILE_COMPARISONS: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()


def postgraphile_comparison(  # REQ-2398
    provisa_filter: GraphQLInputObjectType,
) -> GraphQLInputObjectType:
    """The connection-filter comparison of ``provisa_filter``: each of its operators that
    PostGraphile names, under that name (``eq`` is ``equalTo``), of the same type. An operator
    PostGraphile has no name for (``regex``) is not offered."""
    found = _POSTGRAPHILE_COMPARISONS.get(provisa_filter)
    if found is not None:
        return found

    def fields() -> dict[str, GraphQLInputField]:
        return {
            POSTGRAPHILE_OPERATORS[op]: GraphQLInputField(field.type)
            for op, field in provisa_filter.fields.items()
            if op in POSTGRAPHILE_OPERATORS
        }

    comparison = cast(
        GraphQLInputObjectType,
        GraphQLInputObjectType(postgraphile_comparison_type(provisa_filter.name), fields),
    )
    _POSTGRAPHILE_COMPARISONS[provisa_filter] = comparison
    return comparison


def _refuse_combinator_names(table: _TableInfo, fields: dict[str, GraphQLInputField]) -> None:
    """REQ-2398: a PostGraphile-preset table's filter field under a combinator's name (``and``,
    ``or``, ``not``) would be read as the combinator, so the table is refused naming it."""
    taken = sorted(set(fields) & set(POSTGRAPHILE_LOGICALS))
    if taken:
        raise ValueError(
            f"table {table.type_name!r} has fields named {taken}: the PostGraphile preset's "
            f"filter names its combinators so"
        )


def _build_where_input(  # REQ-008, REQ-221, REQ-2136
    table: _TableInfo,
    type_name: str,
    enum_filters: dict[str, GraphQLInputObjectType],
    relationships: Callable[[], dict[str, GraphQLInputField]] | None = None,
) -> GraphQLInputObjectType | None:
    """Build a typed WHERE input for a table's visible columns, and (``relationships``, read when
    the schema is built) a condition per relationship: a row with a related row matching it.

    ``enum_filters`` (pg enum name -> its filter type) is built once per schema
    (build_enum_filter_types): a filter type is named after its enum, so two tables whose columns
    one enum types must share it, or the schema holds two types of one name (REQ-221)."""
    input_fields: dict[str, GraphQLInputField] = {}
    for col in table.visible_columns:
        col_name = col["column_name"]
        gql_name = _gql_col_name(col, table)
        meta = table.column_metadata.get(col_name.lower())
        if meta is None:
            continue  # already validated in _build_column_fields
        # Normalize to unqualified pg_name for filter lookup (REQ-221)
        pg_name = meta.data_type.lower().strip()
        if "." in pg_name:
            pg_name = pg_name.rsplit(".", 1)[1]
        enum_filter = enum_filters.get(pg_name)
        if natively_nested(col.get("native_type")):
            # REQ-1965: a natively nested column is filtered with the JSON operations, not with
            # a scalar comparison of its element type. REQ-2398: a typed array is compared by
            # containment of a list of its element type.
            nested_type = nested_column_graphql_type(col)
            if isinstance(nested_type, GraphQLList):
                array_filter = array_filter_type(nested_type)
                input_fields[gql_name] = GraphQLInputField(_comparison(table, array_filter))
            elif native_array_type(col) is not None:
                # REQ-2398: PostgreSQL's array of an enum or a composite, compared with a list.
                input_fields[gql_name] = GraphQLInputField(_comparison(table, NativeArrayFilter))
            continue
        if enum_filter:
            input_fields[gql_name] = GraphQLInputField(_comparison(table, enum_filter))
        else:
            filter_type = registered_filter_type(meta.data_type, meta.subtype)
            if filter_type:
                input_fields[gql_name] = GraphQLInputField(_comparison(table, filter_type))

    # Virtual columns support eq/neq filtering
    _str_filter = FILTER_TYPE_MAP.get(GraphQLString)
    if _str_filter:
        input_fields["_name_"] = GraphQLInputField(_comparison(table, _str_filter))
        input_fields["_domain_"] = GraphQLInputField(_comparison(table, _str_filter))

    if not input_fields:
        return None

    # REQ-194: a Hasura-preset table has one bool_exp, which every field filtering it takes.
    # REQ-2398: a PostGraphile-preset table's is <Type>Filter, combined by and / or / not.
    if table.hasura:
        name = hasura_schema.type_name(table, "bool_exp")
    elif table.postgraphile:
        name = postgraphile_filter_type(type_name)
    else:
        name = f"{type_name}Where"
    logical = (
        {compiled: key for key, compiled in POSTGRAPHILE_LOGICALS.items()}
        if table.postgraphile
        else {compiled: compiled for compiled in POSTGRAPHILE_LOGICALS.values()}
    )
    if table.postgraphile:
        _refuse_combinator_names(table, input_fields)
    where_input_holder: list[GraphQLInputObjectType] = []

    def thunk():
        wi = where_input_holder[0]
        fields = dict(input_fields)
        related = relationships() if relationships is not None else {}
        if table.postgraphile:
            _refuse_combinator_names(table, related)
        fields[logical["_and"]] = GraphQLInputField(GraphQLList(GraphQLNonNull(wi)))
        fields[logical["_or"]] = GraphQLInputField(GraphQLList(GraphQLNonNull(wi)))
        # The rows the condition does not hold for: plain SQL NOT, as Hasura's _not.
        fields[logical["_not"]] = GraphQLInputField(wi)
        fields.update(related)
        return fields

    where_input = cast(GraphQLInputObjectType, GraphQLInputObjectType(name, thunk))
    where_input_holder.append(where_input)
    return where_input


def _build_order_by_inputs(  # REQ-200, REQ-201, REQ-202
    tables: list[_TableInfo],
    visible_rels: list[dict],
    table_lookup: dict[int, _TableInfo],
) -> dict[int, GraphQLInputObjectType]:
    """Build ORDER BY input types using Hasura v2 pattern: {column: direction}.

    Each visible column becomes a field with OrderDirection type.
    A to-one relationship is a nested order_by input under its own field's name, as Hasura names
    it and as the where names it, so two relationships with one table are told apart.
    Returns table_id → OrderBy input type mapping.
    """
    order_by_types: dict[int, GraphQLInputObjectType] = {}

    for t in tables:
        visible_col_names = [
            _gql_col_name(c, t)
            for c in t.visible_columns
            if c["column_name"].lower() in t.column_metadata
        ]
        if not visible_col_names:
            continue

        # REQ-194: a Hasura-preset table orders by Hasura's order_by enum.
        direction = hasura_schema.hasura_order_by_enum(t.hasura) if t.hasura else OrderDirection

        # Capture t in closure for the thunk
        def make_fields(table=t, cols=visible_col_names, direction=direction):
            # The name the join is registered under, so the order and the field are one name.
            from provisa.compiler.context import _join_field_name

            fields: dict[str, GraphQLInputField] = {
                name: GraphQLInputField(direction) for name in cols
            }
            # Add nested relationship ordering: a to-one relationship only, one value per row. A
            # to-many relationship has many values per row, and a computed one reads its rows
            # through a function, so order_by names neither and validation refuses it by name.
            for rel in visible_rels:
                if (
                    rel["source_table_id"] == table.table_id
                    and rel["cardinality"] != "one-to-many"
                    and not rel.get("target_function_name")
                ):
                    tgt_id = rel["target_table_id"]
                    if tgt_id in order_by_types:
                        name = _join_field_name(rel, table_lookup[tgt_id], table_lookup)
                        fields[name] = GraphQLInputField(order_by_types[tgt_id])
            return fields

        ob_name = hasura_schema.type_name(t, "order_by") if t.hasura else f"{t.type_name}OrderBy"
        ob_type = cast(GraphQLInputObjectType, GraphQLInputObjectType(ob_name, make_fields))
        order_by_types[t.table_id] = ob_type

    return order_by_types


def _build_distinct_on_enum(
    table: _TableInfo,
) -> GraphQLEnumType | None:
    visible_col_names = [
        _gql_col_name(c, table)
        for c in table.visible_columns
        if c["column_name"].lower() in table.column_metadata
    ]
    if not visible_col_names:
        return None
    if table.hasura:
        # REQ-194: Hasura's distinct_on takes its select_column enum.
        return hasura_schema.column_enum(table, "select_column", visible_col_names)
    return cast(
        GraphQLEnumType,
        GraphQLEnumType(
            f"{table.type_name}DistinctOnColumn",
            {name: GraphQLEnumValue(name) for name in visible_col_names},
        ),
    )


def _build_db_field_args(
    where_input: GraphQLInputObjectType | None,
    order_by_input: GraphQLInputObjectType | None,
    distinct_enum: GraphQLEnumType | None,
    hasura: str | None = None,
) -> dict[str, GraphQLArgument]:
    """A table field's filter, order, paging and distinct arguments; for a Hasura-preset table
    (``hasura``, its convention) each named as the convention spells it (``orderBy``, REQ-194)."""
    args = _db_field_args(where_input, order_by_input, distinct_enum)
    if hasura is None:
        return args
    return {hasura_argument_name(hasura, name): arg for name, arg in args.items()}


def _db_field_args(
    where_input: GraphQLInputObjectType | None,
    order_by_input: GraphQLInputObjectType | None,
    distinct_enum: GraphQLEnumType | None,
) -> dict[str, GraphQLArgument]:
    args: dict[str, GraphQLArgument] = {
        "limit": GraphQLArgument(GraphQLInt),
        "offset": GraphQLArgument(GraphQLInt),
        # REQ-263a: statistical row sampling — TABLESAMPLE BERNOULLI(<pct>), 0-100.
        "sample": GraphQLArgument(GraphQLFloat),
    }
    if where_input:
        args["where"] = GraphQLArgument(where_input)
    if order_by_input:
        args["order_by"] = GraphQLArgument(GraphQLList(GraphQLNonNull(order_by_input)))
    if distinct_enum:
        args["distinct_on"] = GraphQLArgument(GraphQLList(GraphQLNonNull(distinct_enum)))
    return args
