# Copyright (c) 2026 Kenneth Stott
# Canary: d6a9b334-9335-43a2-97cd-e15b925d98ba
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""GraphQL schema introspection (REQ-307)."""

# Requirements: REQ-307, REQ-311
from __future__ import annotations

from provisa.graphql_remote.by_keys import ENTITY_KEYS, entity_keys
from provisa.security import sandbox_egress  # REQ-2006
import httpx

INTROSPECTION_QUERY = """
query IntrospectionQuery {
  __schema {
    queryType { name }
    mutationType { name }
    types {
      kind name description
      fields(includeDeprecated: false) {
        name description
        type { kind name ofType { kind name ofType { kind name ofType { kind name } } } }
        args {
          name description defaultValue
          type { kind name ofType { kind name ofType { kind name ofType { kind name } } } }
        }
      }
      inputFields {
        name
        type { kind name ofType { kind name ofType { kind name ofType { kind name } } } }
      }
      possibleTypes { name }
    }
  }
}
"""


def _build_headers(auth: dict | None) -> dict:
    if not auth:
        return {}
    auth_type = auth.get("type", "none")
    if auth_type == "bearer":
        return {"Authorization": f"Bearer {auth.get('token', '')}"}
    if auth_type == "basic":
        import base64

        creds = base64.b64encode(
            f"{auth.get('username', '')}:{auth.get('password', '')}".encode()
        ).decode()
        return {"Authorization": f"Basic {creds}"}
    if auth_type == "header":
        # A token sent bare in a header the source names (Shopify: X-Shopify-Access-Token).
        return {auth["header"]: auth.get("token", "")}
    return {}


async def introspect_schema(url: str, auth: dict | None = None) -> dict:  # REQ-307, REQ-311
    """POST introspection query; return parsed __schema dict.

    Raises httpx.HTTPError on network/HTTP failure.
    """
    headers = {"Content-Type": "application/json", **_build_headers(auth)}
    async with httpx.AsyncClient(
        timeout=30.0, event_hooks=sandbox_egress.http_event_hooks()
    ) as client:
        resp = await client.post(url, json={"query": INTROSPECTION_QUERY}, headers=headers)
        resp.raise_for_status()
        data = resp.json()
    if "errors" in data:
        raise ValueError(f"Introspection errors: {data['errors']}")
    schema = data["data"]["__schema"]
    if _serves_entities(schema):
        schema[ENTITY_KEYS] = entity_keys(await _subgraph_sdl(url, headers))
    return schema


def _serves_entities(schema: dict) -> bool:
    """Whether the remote is an Apollo Federation subgraph: its query root serves ``_service``
    and ``_entities`` (REQ-2100)."""
    root = (schema.get("queryType") or {}).get("name")
    query = next((t for t in schema.get("types") or [] if t.get("name") == root), None)
    names = {f["name"] for f in (query or {}).get("fields") or []}
    return {"_service", "_entities"} <= names


async def _subgraph_sdl(url: str, headers: dict) -> str:
    """A federated subgraph's SDL, which carries its entities' ``@key`` directives that
    introspection does not (REQ-2100)."""
    async with httpx.AsyncClient(
        timeout=30.0, event_hooks=sandbox_egress.http_event_hooks()
    ) as client:
        resp = await client.post(url, json={"query": "{ _service { sdl } }"}, headers=headers)
        resp.raise_for_status()
        data = resp.json()
    if "errors" in data:
        raise ValueError(f"Subgraph SDL errors: {data['errors']}")
    return data["data"]["_service"]["sdl"]
