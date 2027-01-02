# Copyright (c) 2026 Kenneth Stott
# Canary: 97eddbcc-e082-4c18-9d25-916b653d1d3d
# Canary: placeholder
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Dynamic per-table OpenAPI 3.1 spec for /data/jsonapi endpoints."""

from __future__ import annotations

from typing import Any

from graphql import (
    GraphQLBoolean,
    GraphQLFloat,
    GraphQLInt,
    GraphQLList,
    GraphQLNonNull,
    GraphQLObjectType,
    GraphQLScalarType,
    GraphQLString,
)

from provisa.api.command_fields import CommandField, command_fields
from provisa.api.jsonapi.naming import (
    attribute_fields,
    command_name_map,
    is_sentinel,
    scalar_name_maps,
)
from provisa.api.jsonapi.resource_id import NullReads, resource_id_columns
from provisa.api.role_surface import role_surface
from provisa.api.value_schemas import (
    BIGINT_SCHEMA,
    FLOAT_SCHEMA,
    JSON_SCHEMA,
    command_float_arrays,
    command_float_fields,
    float_array_fields,
    float_array_schema,
    float_fields,
    nullable,
)
from provisa.compiler.type_map import BigInt, JSONScalar
from provisa.core.ir_arrays import ArrayType

_FILTER_OPS = ["eq", "neq", "gt", "gte", "lt", "lte", "like"]


def _gql_to_schema(gql_type: Any) -> dict[str, Any]:
    """The schema of a served value of a GraphQL type. A type that is not NonNull may be served
    as null, so its schema admits null, as REST's does (REQ-2171)."""
    if isinstance(gql_type, GraphQLNonNull):
        return _non_null_schema(gql_type.of_type)
    return nullable(_non_null_schema(gql_type))


def _non_null_schema(gql_type: Any) -> dict[str, Any]:
    if isinstance(gql_type, GraphQLList):
        return {"type": "array", "items": _gql_to_schema(gql_type.of_type)}
    if isinstance(gql_type, GraphQLScalarType):
        if gql_type == GraphQLInt:
            return {"type": "integer"}
        if gql_type == GraphQLFloat:
            return {"type": "number"}
        if gql_type == GraphQLBoolean:
            return {"type": "boolean"}
        if gql_type == GraphQLString:
            return {"type": "string"}
        if gql_type == BigInt:
            return BIGINT_SCHEMA
        if gql_type == JSONScalar:
            return JSON_SCHEMA
    if isinstance(gql_type, GraphQLObjectType):  # an object column
        return {
            "type": "object",
            "properties": {n: _gql_to_schema(f.type) for n, f in gql_type.fields.items()},
        }
    return {"type": "string"}


def _column_schema(
    name: str, gql_type: Any, floats: frozenset[str], float_arrays: dict[str, ArrayType]
) -> dict[str, Any]:
    """The schema of the column field ``name``, as the body writes its values: a float and a
    float array (``floats``, ``float_arrays``) from the column types, which GraphQL's do not say."""
    if name in float_arrays:
        schema = float_array_schema(float_arrays[name])
    elif name in floats:
        schema = FLOAT_SCHEMA
    else:
        return _gql_to_schema(gql_type)
    return schema if isinstance(gql_type, GraphQLNonNull) else nullable(schema)


def _filter_schema(name: str, gql_type: Any, float_arrays: dict[str, ArrayType]) -> dict[str, Any]:
    """The schema of a value the column field ``name`` is compared with: never null, a float's a
    number (its filter is a GraphQL Float, which takes no NaN or infinity) and a JSON column's
    the text the query string gives, which is not read as JSON."""
    of_value = gql_type.of_type if isinstance(gql_type, GraphQLNonNull) else gql_type
    if of_value == JSONScalar or isinstance(of_value, GraphQLObjectType):
        return {"type": "string"}
    return _column_schema(name, GraphQLNonNull(of_value), frozenset(), float_arrays)


def generate_jsonapi_openapi_spec(
    state: Any, role_id: str, domains: list[str] | None = None
) -> dict[str, Any]:
    """Generate an OpenAPI 3.1 spec for /data/jsonapi endpoints."""
    surface = role_surface(state, role_id)  # one snapshot: the schema and its path map
    if surface is None:
        return _empty_spec()

    from provisa.api.person_schema import served_schema

    schema = served_schema(state, role_id, surface.schema)  # REQ-2478: as the person is served it
    query_type = schema.query_type
    if query_type is None:
        return _empty_spec()

    path_map: dict[str, dict] = surface.table_path_map
    domain_filter = set(domains) if domains else None

    # Build domain description map from schema_build_cache
    raw_domains: list[dict] = (getattr(state, "schema_build_cache", {}) or {}).get("domains", [])
    domain_desc_map: dict[str, str] = {
        d["id"]: d.get("description") or "" for d in raw_domains if d.get("id")
    }

    nulls = NullReads(state, surface, role_id)
    paths: dict[str, Any] = {}
    tags: list[dict[str, str]] = []
    seen_tags: set[str] = set()

    for field_name, field in query_type.fields.items():
        meta = path_map.get(field_name)
        if meta is None:
            continue
        domain_id = meta.get("domain_id", "")
        if domain_filter is not None and domain_id not in domain_filter:
            continue

        table_name = meta["path_name"]  # REQ-2281: its model name, never a stored name
        table_description = field.description or ""

        # Accumulate tags (one per domain) with domain description
        if domain_id and domain_id not in seen_tags:
            seen_tags.add(domain_id)
            tag_entry: dict[str, str] = {"name": domain_id}
            domain_description = domain_desc_map.get(domain_id, "")
            if domain_description:
                tag_entry["description"] = domain_description
            tags.append(tag_entry)

        inner = field.type
        while isinstance(inner, (GraphQLNonNull, GraphQLList)):
            inner = inner.of_type
        if not isinstance(inner, GraphQLObjectType):
            continue

        table = surface.context.tables[field_name]
        table_id = table.table_id
        floats = float_fields(surface.context, table_id)
        float_arrays = float_array_fields(surface.context, table_id)
        # REQ-1417: every name below is the physical one the router takes and serves.
        to_physical, physical_to_gql = scalar_name_maps(
            surface.context, table_id, attribute_fields(schema, surface.context, field_name)
        )
        id_columns = resource_id_columns(surface.context, table, physical_to_gql, nulls)
        columns: list[tuple[str, dict[str, Any], str]] = [
            (
                physical,
                _column_schema(gql_name, inner.fields[gql_name].type, floats, float_arrays),
                inner.fields[gql_name].description or "",
            )
            for gql_name, physical in to_physical.items()
        ]

        attributes_props: dict[str, Any] = {}
        for col, col_schema, col_desc in columns:
            if col == "id" and id_columns == ["id"]:
                continue  # the resource's id; beside another key, a column named id is served
            prop = dict(col_schema)
            if col_desc:
                prop["description"] = col_desc
            attributes_props[col] = prop

        resource_schema = {
            "type": "object",
            "properties": {
                "type": {"type": "string", "example": table_name},
                "id": {"type": "string"},
                "attributes": {
                    "type": "object",
                    "properties": attributes_props,
                },
            },
        }

        parameters: list[dict[str, Any]] = [
            {
                "name": "page[size]",
                "in": "query",
                "schema": {"type": "integer", "minimum": 1, "default": 20},
                "description": "Page size",
            },
            {
                "name": "page[number]",
                "in": "query",
                "schema": {"type": "integer", "minimum": 1, "default": 1},
                "description": "Page number",
            },
            {
                "name": "page[offset]",
                "in": "query",
                "schema": {"type": "integer", "minimum": 0, "default": 0},
                "description": "Rows skipped before the first page",
            },
            {
                "name": "page[total]",
                "in": "query",
                "schema": {"type": "boolean", "default": False},
                "description": (
                    "true counts the rows the filter matches and returns meta.total and "
                    "links.last; without it neither is returned and no count is run"
                ),
            },
            {
                "name": f"fields[{table_name}]",
                "in": "query",
                "schema": {"type": "string"},
                "description": "Sparse fieldset — comma-separated list of attributes to return",
                "example": ",".join(col for col, _, _ in columns[:3] if col != "id"),
            },
            {
                "name": "sort",
                "in": "query",
                "schema": {"type": "string"},
                "description": (
                    "Sort fields, prefix with '-' for descending. A field may be a "
                    "'relationship.column' dot-path through to-one relationships, and may end in "
                    "':nulls_first' or ':nulls_last'. On a groupBy request it is a groupBy column, "
                    "'aggregate.count' or 'aggregate.<function>.<column>'"
                ),
                "example": columns[0][0] if columns else "",
            },
            {
                "name": "filter",
                "in": "query",
                "content": {"application/json": {"schema": {"type": "object", "default": {}}}},
                "description": (
                    "The whole condition, in place of filter[...]: a JSON object shaped as the "
                    "GraphQL where is, its names this API's. It takes _and, _or, _not, every "
                    "operator, and a relationship's condition under the relationship's name"
                ),
            },
            {
                "name": "fieldArgs",
                "in": "query",
                "content": {"application/json": {"schema": {"type": "object", "default": {}}}},
                "description": (
                    "The arguments of the fields read, by the field's dot-path: which related "
                    'rows, in what order, how many, e.g. `{"<relationship>": {"where": {...}, '
                    '"order_by": [{"<field>": "desc"}], "limit": 3}}`. The path `""` is the rows '
                    "themselves, for an argument with no parameter of its own (`distinct_on`, a "
                    "groupBy's `having`). Each argument is as GraphQL's field takes it, its names this API's."
                ),
            },
            {
                "name": "include",
                "in": "query",
                "schema": {"type": "string"},
                "description": (
                    "Comma-separated relationship names to sideload. On a groupBy request with "
                    "includeNodes=true, an entry may also be a 'relationship.column' dot-path, "
                    "selecting just that column inside nodes"
                ),
            },
        ]
        for col, _, col_desc in columns:
            gql_name = physical_to_gql[col]
            filter_schema = _filter_schema(gql_name, inner.fields[gql_name].type, float_arrays)
            parameters.append(
                {
                    "name": f"filter[{col}]",
                    "in": "query",
                    "schema": filter_schema,
                    "description": f"Filter {col} (equality)"
                    + (f" — {col_desc}" if col_desc else ""),
                    "required": False,
                }
            )
            for op in _FILTER_OPS:
                if op == "eq":
                    continue
                parameters.append(
                    {
                        "name": f"filter[{col}][{op}]",
                        "in": "query",
                        "schema": filter_schema,
                        "description": f"Filter {col} where {op}"
                        + (f" — {col_desc}" if col_desc else ""),
                        "required": False,
                    }
                )

        get_op: dict[str, Any] = {
            "summary": f"List {table_name}",
            "operationId": f"list_{field_name}",
            "tags": [domain_id] if domain_id else [table_name],
            "parameters": parameters,
        }
        if table_description:
            get_op["description"] = table_description

        paths[f"/{domain_id}/{table_name}"] = {
            "get": {
                **get_op,
                "responses": {
                    "200": {
                        "description": "JSON:API document",
                        "content": {
                            "application/vnd.api+json": {
                                "schema": {
                                    "type": "object",
                                    "properties": {
                                        "data": {
                                            "type": "array",
                                            "items": resource_schema,
                                        },
                                        "links": {
                                            "type": "object",
                                            "properties": {
                                                "self": {"type": "string"},
                                                "first": {"type": "string"},
                                                "last": {"type": "string"},
                                                # null on the first and the last page
                                                "prev": nullable({"type": "string"}),
                                                "next": nullable({"type": "string"}),
                                            },
                                        },
                                        "meta": {
                                            "type": "object",
                                            "properties": {
                                                "total": {
                                                    "type": "integer",
                                                    "description": "Present with page[total]=true",
                                                },
                                            },
                                        },
                                    },
                                }
                            }
                        },
                    },
                    "400": {"description": "Bad request / invalid filter"},
                    "403": {"description": "Governance policy violation"},
                    "404": {"description": "Resource type not found"},
                },
            }
        }

        # REQ-1929: GET /<type>/<id> only for a type whose id is a real identifier.
        if id_columns:
            paths[f"/{domain_id}/{table_name}/{{id}}"] = _lookup_path(
                field_name, domain_id, table_name, id_columns, resource_schema, parameters
            )

    # REQ-1929: the role's GraphQL command fields, under their REST command bindings: GET reads a
    # Query field, POST runs a Mutation field.
    for cf in command_fields(schema):
        if domain_filter is not None and cf.domain_id not in domain_filter:
            continue
        cmd_name = cf.name_in("rest")
        if cmd_name is None:
            continue
        if cf.domain_id not in seen_tags:
            seen_tags.add(cf.domain_id)
            tag_entry = {"name": cf.domain_id}
            if domain_desc_map.get(cf.domain_id):
                tag_entry["description"] = domain_desc_map[cf.domain_id]
            tags.append(tag_entry)
        paths[f"/{cf.domain_id}/commands/{cmd_name}"] = _command_path(cf, cmd_name, surface.context)

    return {
        "openapi": "3.1.0",
        "info": {
            "title": "Provisa JSON:API",
            "version": "0.1.0",
            "description": (
                "Auto-generated JSON:API endpoints per resource type. "
                "Supports sparse fieldsets, filtering, sorting, pagination, and inclusion. "
                "Governance applies uniformly across all query interfaces."
            ),
        },
        "servers": [{"url": "/data/jsonapi"}],
        "tags": tags,
        "paths": paths,
    }


def _lookup_path(  # REQ-1929
    field_name: str,
    domain_id: str,
    table_name: str,
    id_columns: list[str],
    resource_schema: dict[str, Any],
    parameters: list[dict[str, Any]],
) -> dict[str, Any]:
    """The single-resource lookup's path item: the id, and the list's fields[] and include."""
    id_desc = (
        f"The resource's {id_columns[0]}"
        if len(id_columns) == 1
        else f"The resource's {', '.join(id_columns)}, joined by ':' (each ':' and '\\' "
        "escaped by '\\')"
    )
    return {
        "get": {
            "summary": f"Get one {table_name}",
            "operationId": f"get_{field_name}",
            "tags": [domain_id] if domain_id else [table_name],
            "parameters": [
                {
                    "name": "id",
                    "in": "path",
                    "required": True,
                    "schema": {"type": "string"},
                    "description": id_desc,
                },
                *[p for p in parameters if p["name"] in (f"fields[{table_name}]", "include")],
            ],
            "responses": {
                "200": {
                    "description": "JSON:API document",
                    "content": {
                        "application/vnd.api+json": {
                            "schema": {
                                "type": "object",
                                "properties": {
                                    "data": resource_schema,
                                    "links": {
                                        "type": "object",
                                        "properties": {"self": {"type": "string"}},
                                    },
                                },
                            }
                        }
                    },
                },
                "400": {"description": "Bad request / a collection parameter"},
                "403": {"description": "Governance policy violation"},
                "404": {"description": "Resource type or resource not found"},
            },
        }
    }


def _argument_schema(arg: Any) -> dict[str, Any]:
    named = arg.type
    while isinstance(named, (GraphQLNonNull, GraphQLList)):
        named = named.of_type
    # REQ-1924: a JSON argument takes any JSON value, passed to the command as written.
    return {} if named is JSONScalar else _gql_to_schema(arg.type)


def _command_path(cf: CommandField, cmd_name: str, ctx: Any) -> dict[str, Any]:  # REQ-1929
    """A command's path item: GET with a collection's filter[], sort and page[] and the
    command's arguments for a read, POST with the arguments as the body's meta for a write. The
    rows answer under meta.rows: a command's rows are not resources."""
    fields = {n: f for n, f in cf.row_fields.items() if not is_sentinel(n)}
    served = command_name_map(cf, ctx, list(fields))  # REQ-1417
    floats, float_arrays = command_float_fields(cf, ctx), command_float_arrays(cf, ctx)
    row_props = {
        served[n]: _column_schema(n, f.type, floats, float_arrays) for n, f in fields.items()
    }
    rows_doc = {
        "type": "object",
        "properties": {
            "meta": {
                "type": "object",
                "properties": {
                    "rows": {"type": "array", "items": {"type": "object", "properties": row_props}}
                },
            }
        },
    }
    operation: dict[str, Any] = {
        "summary": f"{'Read' if cf.is_read else 'Run'} command {cf.domain_id}.{cmd_name}",
        "operationId": f"call_{cmd_name}",
        "tags": [cf.domain_id],
        **({"description": cf.field.description} if cf.field.description else {}),
        "responses": {
            "200": {
                "description": "JSON:API document",
                "content": {"application/vnd.api+json": {"schema": rows_doc}},
            },
            "400": {"description": "Bad request / invalid parameter"},
            "403": {"description": "Governance policy violation"},
            "404": {"description": "Command not found"},
        },
    }
    arguments = {name: _argument_schema(arg) for name, arg in cf.arguments.items()}
    if not cf.is_read:
        operation["requestBody"] = {
            "required": bool(arguments),
            "content": {
                "application/vnd.api+json": {
                    "schema": {
                        "type": "object",
                        "properties": {"meta": {"type": "object", "properties": arguments}},
                    }
                }
            },
        }
        return {"post": operation}
    parameters: list[dict[str, Any]] = [
        {"name": "page[size]", "in": "query", "schema": {"type": "integer", "minimum": 1}},
        {"name": "page[number]", "in": "query", "schema": {"type": "integer", "minimum": 1}},
        {
            "name": "sort",
            "in": "query",
            "schema": {"type": "string"},
            "description": "Comma-separated columns; a leading '-' sorts descending",
        },
    ]
    for column in row_props:
        parameters.append(
            {"name": f"filter[{column}]", "in": "query", "schema": {"type": "string"}}
        )
    for name, schema in arguments.items():
        parameters.append(
            {
                "name": name,
                "in": "query",
                "required": isinstance(cf.arguments[name].type, GraphQLNonNull),
                "schema": schema,
            }
        )
    operation["parameters"] = parameters
    return {"get": operation}


def _empty_spec() -> dict[str, Any]:
    return {
        "openapi": "3.1.0",
        "info": {"title": "Provisa JSON:API", "version": "0.1.0"},
        "paths": {},
    }
