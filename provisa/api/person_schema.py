# Copyright (c) 2026 Kenneth Stott
# Canary: 3b8f0c2e-6a1d-4e57-9f04-8d2c71a5e9b6
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What of a role's GraphQL schema and proto the bound person is served (REQ-2478).

A role's surface is built once for the role, with no person (``api.role_surface``). An agent is
offered to a person: one the person is not entitled to (``agents.as_command.withheld``) is no
field of the schema they introspect, no operation of the REST and JSON:API descriptions derived
from it, and no RPC of the proto they download or reflect -- as absent as a name never registered,
the way SQL and MCP already list commands for a person. Each is derived from the built surface,
never baked into it, and kept per set of agents withheld, so a person entitled to every agent
gets the role's own objects.
"""

# Requirements: REQ-2478

from __future__ import annotations

import threading
import weakref
from typing import Any, cast

from graphql import GraphQLObjectType, GraphQLSchema

from provisa.agents import as_command

_lock = threading.Lock()
_schemas: weakref.WeakKeyDictionary[GraphQLSchema, dict[frozenset[str], GraphQLSchema]] = (
    weakref.WeakKeyDictionary()
)


def withheld_agents(state: Any, role_id: str) -> frozenset[str]:
    """The agents the bound person, acting as ``role_id``, is not entitled to, by name."""
    return frozenset(
        name
        for name, command in state.tracked_functions.items()
        if as_command.is_agent(command) and as_command.withheld(state, role_id, command)
    )


def _without(schema: GraphQLSchema, fields: frozenset[str]) -> GraphQLSchema:
    """``schema`` with its Query type less ``fields``."""
    query = schema.query_type
    assert query is not None  # a field of it was found to drop
    kept = cast(
        GraphQLObjectType,
        GraphQLObjectType(
            query.name,
            fields={name: f for name, f in query.fields.items() if name not in fields},
            interfaces=query.interfaces,
            description=query.description,
            extensions=query.extensions,
        ),
    )
    named = [
        t for name, t in schema.type_map.items() if not name.startswith("__") and t is not query
    ]
    return GraphQLSchema(
        query=kept,
        mutation=schema.mutation_type,
        subscription=schema.subscription_type,
        types=named,
        directives=schema.directives,
        description=schema.description,
        extensions=schema.extensions,
    )


def served_schema(state: Any, role_id: str, schema: GraphQLSchema) -> GraphQLSchema:
    """``schema``, built for ``role_id``, as the bound person is served it: without the field of an
    agent they are not entitled to. The same object where they are withheld none of its agents."""
    query = schema.query_type
    offered = {
        name: called
        for name, f in (query.fields.items() if query is not None else ())
        if (called := (f.extensions or {}).get("provisa_command")) is not None
    }
    if not offered:  # a schema offering no command offers no agent
        return schema
    hidden = withheld_agents(state, role_id)
    fields = frozenset(name for name, called in offered.items() if called in hidden)
    if not fields:
        return schema
    with _lock:
        kept = _schemas.setdefault(schema, {})
        served = kept.get(fields)
        if served is None:
            served = kept[fields] = _without(schema, fields)
    return served


def served_proto(state: Any, role_id: str, proto: str) -> str:
    """The proto text built for ``role_id`` as the bound person is served it: without the RPC and
    request message of an agent they are not entitled to."""
    from provisa.core import command_bindings
    from provisa.grpc.proto_gen import command_rpc_name

    commands = state.tracked_functions
    rpcs = {
        command_rpc_name(command_bindings.offered_name(commands[name], "graphql"))
        for name in withheld_agents(state, role_id)
    }
    if not rpcs:
        return proto
    return without_rpcs(proto, rpcs)


def without_rpcs(proto: str, rpcs: set[str]) -> str:
    """``proto`` (as ``grpc.proto_gen`` writes it) less each command RPC of ``rpcs``: its
    ``rpc Call{name}`` line and its ``message {name}Request`` block."""
    lines = proto.splitlines(keepends=True)
    out: list[str] = []
    dropping = False
    for line in lines:
        stripped = line.strip()
        if dropping:
            if stripped == "}":
                dropping = False
            continue
        if any(stripped == f"message {rpc}Request {{" for rpc in rpcs):
            dropping = True
            continue
        if any(stripped.startswith(f"rpc Call{rpc}({rpc}Request)") for rpc in rpcs):
            continue
        out.append(line)
    return "".join(out)
