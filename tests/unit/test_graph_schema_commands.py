# Copyright (c) 2026 Kenneth Stott
# Canary: 4a8d2f61-7e39-4c15-b0a7-6d3e9f1c2b84
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1159 (amended 2026-11-27): /data/graph-schema lists every command the role may use, by its
GraphQL root and field (None when its schema offers no field for it) and its name on each surface a
call names it by, so a command's Query it line offers exactly the surfaces the command is called on
and writes its call by the names the compiler gave it."""

# Requirements: REQ-1159, REQ-2168

from __future__ import annotations

from types import SimpleNamespace

from graphql import GraphQLField, GraphQLObjectType, GraphQLSchema, GraphQLString

from provisa.api.rest.cypher_router import served_commands

ROLE = {"id": "analyst", "capabilities": ["command_execution"], "domain_access": ["*", "meta"]}

ENRICH = {
    "name": "enrich_set",
    "domain_id": "derived",
    "kind": "query",
    "impl_kind": "python",
    "visible_to": ["analyst"],
    "language_bindings": {},
}
MOVE = {
    "name": "move_rows",
    "domain_id": "sales",
    "kind": "mutation",
    "impl_kind": "sql",
    "visible_to": ["analyst"],
    "language_bindings": {"sql": {"name": "move_them"}, "cypher": {"exclude": True}},
}
# Excluded from GraphQL, REST and MCP (the APOC functions, REQ-2168): no GraphQL field.
TO_FLOAT = {
    "name": "apoc_convert_to_float",
    "domain_id": "meta",
    "kind": "query",
    "impl_kind": "sql_expression",
    "visible_to": ["analyst"],
    "language_bindings": {
        "cypher": {"name": "apoc.convert.toFloat"},
        "graphql": {"exclude": True},
        "rest": {"exclude": True},
        "mcp": {"exclude": True},
    },
}
# Not assigned to the role.
HIDDEN = {**ENRICH, "name": "hidden_cmd", "visible_to": ["other"]}


def _field(definition: dict) -> GraphQLField:
    return GraphQLField(
        GraphQLString,
        extensions={"provisa_command": definition["name"], "provisa_command_def": definition},
    )


def _schema() -> GraphQLSchema:
    query = GraphQLObjectType(
        "Query",
        {"derived__enrichSet": _field(ENRICH), "plain": GraphQLField(GraphQLString)},
    )
    mutation = GraphQLObjectType("Mutation", {"sales__moveRows": _field(MOVE)})
    return GraphQLSchema(query=query, mutation=mutation)


def _state(*commands: dict) -> SimpleNamespace:
    functions = {c["name"]: c for c in commands}
    # The registry also keys a command by its domain-prefixed name (app_loaders).
    functions.update({f"{c['domain_id']}.{c['name']}": c for c in commands})
    return SimpleNamespace(
        roles={"analyst": ROLE}, tracked_functions=functions, tracked_webhooks={}
    )


def test_each_command_the_role_may_use_is_listed_with_its_names():
    state = _state(ENRICH, MOVE, TO_FLOAT, HIDDEN)
    assert served_commands(_schema(), state, "analyst") == [
        {
            "command": "enrich_set",
            "domain_id": "derived",
            "impl_kind": "python",
            "graphql_root": "Query",
            "graphql_field": "derived__enrichSet",
            "names": {
                "sql": "enrich_set",
                "cypher": "enrich_set",
                "mcp": "enrich_set",
                "rest": "enrich_set",
                "grpc": "enrich_set",
            },
        },
        {
            "command": "move_rows",
            "domain_id": "sales",
            "impl_kind": "sql",
            "graphql_root": "Mutation",
            "graphql_field": "sales__moveRows",
            # Renamed in SQL, excluded from Cypher (REQ-2168).
            "names": {
                "sql": "move_them",
                "cypher": None,
                "mcp": "move_rows",
                "rest": "move_rows",
                "grpc": "move_rows",
            },
        },
        {
            "command": "apoc_convert_to_float",
            "domain_id": "meta",
            "impl_kind": "sql_expression",
            # No GraphQL field, so no GraphQL, gRPC, REST or JSON:API call; SQL and Cypher call it.
            "graphql_root": None,
            "graphql_field": None,
            "names": {
                "sql": "apoc_convert_to_float",
                "cypher": "apoc.convert.toFloat",
                "mcp": None,
                "rest": None,
                "grpc": None,
            },
        },
    ]


def test_a_table_field_is_no_command():
    schema = GraphQLSchema(query=GraphQLObjectType("Query", {"plain": GraphQLField(GraphQLString)}))
    assert served_commands(schema, _state(), "analyst") == []


def test_grpc_names_a_command_by_its_graphql_binding():
    """gRPC's CallCommand binds a command by its GraphQL binding (endpoint_grpc_proxy), not its
    registered name: provisa.list_schemas is called there as provisa_list_schemas."""
    list_schemas = {
        "name": "provisa.list_schemas",
        "domain_id": "meta",
        "kind": "query",
        "impl_kind": "builtin",
        "visible_to": ["analyst"],
        "language_bindings": {"graphql": {"name": "provisa_list_schemas"}},
    }
    schema = GraphQLSchema(
        query=GraphQLObjectType("Query", {"provisa_list_schemas": _field(list_schemas)})
    )
    [served] = served_commands(schema, _state(list_schemas), "analyst")
    assert served["names"]["grpc"] == "provisa_list_schemas"
    assert served["names"]["rest"] == "provisa.list_schemas"


def test_a_system_commands_mcp_name_is_its_tool_face():
    """provisa.list_schemas excludes its MCP binding because the list_schemas tool is its MCP face
    (core/system_commands.yaml): MCP calls it as that tool."""
    list_schemas = {
        "name": "provisa.list_schemas",
        "domain_id": "meta",
        "kind": "query",
        "impl_kind": "builtin",
        "visible_to": ["analyst"],
        "language_bindings": {
            "graphql": {"name": "provisa_list_schemas"},
            "mcp": {"exclude": True},
        },
    }
    schema = GraphQLSchema(
        query=GraphQLObjectType("Query", {"provisa_list_schemas": _field(list_schemas)})
    )
    [served] = served_commands(schema, _state(list_schemas), "analyst")
    assert served["names"]["mcp"] == "list_schemas"
