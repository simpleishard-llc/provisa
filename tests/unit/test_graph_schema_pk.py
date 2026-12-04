# Copyright (c) 2026 Kenneth Stott
# Canary: 986c7d3b-2d7c-4c05-a186-4b67d51c8a15
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""REQ-392: /data/graph-schema returns a singular `pk: string|null` per node label."""

from __future__ import annotations

import json
import types
from typing import Any, cast

import pytest
from graphql import GraphQLField, GraphQLObjectType, GraphQLSchema, GraphQLString

import provisa.api.app as appmod
import provisa.api.rest.cypher_router as cr
from provisa.gql.label_map import CypherLabelMap

pytestmark = [pytest.mark.asyncio(loop_scope="session")]

# A built surface has a GraphQL schema; /data/graph-schema lists its commands (REQ-1159).
_SCHEMA = GraphQLSchema(query=GraphQLObjectType("Query", {"plain": GraphQLField(GraphQLString)}))


def _node(label: str, pk_columns: list[str], table_id: int = 0):
    from provisa.gql.label_map import NodeMapping

    # Each column read and written by its published name (the convention's: customerId).
    return NodeMapping(
        label=label,
        type_name=label,
        domain_label=None,
        table_label=label,
        table_id=table_id,
        source_id="pg",
        id_column="id",
        pk_columns=pk_columns,
        catalog_name="pg",
        schema_name="public",
        table_name=label.lower(),
        properties={"id": "id", "customerId": "customer_id"},
        physical_properties={"id": "id", "customerId": "customer_id"},
    )


def _served_role(monkeypatch) -> None:
    """The role the request resolves to, and the commands registered (none), as this test's own:
    /data/graph-schema lists the commands the role may use (REQ-1159)."""
    role = {"id": "admin", "capabilities": ["query_development"], "domain_access": ["*"]}
    monkeypatch.setattr(appmod.state, "roles", {"admin": role})
    monkeypatch.setattr(appmod.state, "tracked_functions", {}, raising=False)
    monkeypatch.setattr(appmod.state, "tracked_webhooks", {}, raising=False)


async def test_graph_schema_includes_singular_pk(monkeypatch):
    label_map = CypherLabelMap(
        nodes={
            "Orders": _node("Orders", ["customer_id"]),
            "Events": _node("Events", []),  # no designated PK → pk is null
        },
        relationships={},
    )
    monkeypatch.setattr(cr, "_resolve_role_id", lambda *_: "admin")
    _served_role(monkeypatch)
    monkeypatch.setattr(cr, "_build_label_map", lambda *_: label_map)
    monkeypatch.setattr(appmod.state, "contexts", {"admin": object()})
    monkeypatch.setattr(appmod.state, "schemas", {"admin": _SCHEMA})
    # A built surface has its root fields too (REQ-2128's graphql_field); none are named here.
    monkeypatch.setattr(appmod.state, "table_path_maps", {"admin": {}})
    monkeypatch.setattr(appmod.state, "schema_build_cache", {"tables": []})

    resp = await cr.graph_schema(cast(Any, types.SimpleNamespace()))
    body = json.loads(bytes(resp.body))
    by_label = {n["label"]: n for n in body["node_labels"]}

    assert "pk" in by_label["Orders"]
    # The property the column is read and written by.
    assert by_label["Orders"]["pk"] == "customerId"
    assert by_label["Events"]["pk"] is None


async def test_graph_schema_names_each_labels_table(monkeypatch):
    """Each node label carries the id of the registered table it reads, so the Cypher canvas
    links a node to that table's page."""
    label_map = CypherLabelMap(
        nodes={"Orders": _node("Orders", ["customer_id"], table_id=42)}, relationships={}
    )
    monkeypatch.setattr(cr, "_resolve_role_id", lambda *_: "admin")
    _served_role(monkeypatch)
    monkeypatch.setattr(cr, "_build_label_map", lambda *_: label_map)
    monkeypatch.setattr(appmod.state, "contexts", {"admin": object()})
    monkeypatch.setattr(appmod.state, "schemas", {"admin": _SCHEMA})
    monkeypatch.setattr(appmod.state, "table_path_maps", {"admin": {}})
    monkeypatch.setattr(appmod.state, "schema_build_cache", {"tables": []})

    resp = await cr.graph_schema(cast(Any, types.SimpleNamespace()))
    body = json.loads(bytes(resp.body))
    assert body["node_labels"][0]["table_id"] == 42
