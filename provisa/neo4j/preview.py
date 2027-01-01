# Copyright (c) 2026 Kenneth Stott
# Canary: ad65930b-989a-4517-b82a-eae7e383a809
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the COPYRIGHT holder.

"""Neo4j query preview and shape validation (Phase AO).

Before registering a Neo4j table, stewards preview the Cypher query to
confirm it returns flat scalar projections. Node objects are rejected.
"""

# Requirements: REQ-296, REQ-1905

from __future__ import annotations

import re

import httpx

from provisa.api_source.normalizers import neo4j_tabular
from provisa.core.auth_models import ApiAuth
from provisa.neo4j.stop import cancellable


class Neo4jNodeObjectError(ValueError):
    """Raised when a Cypher RETURN clause yields non-scalar (node/map) values."""


def _ensure_limit(cypher: str, limit: int = 5) -> str:
    """Append LIMIT N to a Cypher query if not already present.

    If LIMIT already appears (case-insensitive), leaves the query unchanged.
    """
    if re.search(r"\bLIMIT\b", cypher, re.IGNORECASE):
        return cypher
    return cypher.rstrip().rstrip(";") + f" LIMIT {limit}"


async def preview_query(  # REQ-296
    base_url: str,
    database: str,
    cypher: str,
    auth: ApiAuth | None = None,
    timeout: float = 10.0,
) -> list[dict]:
    """Execute a Cypher preview (LIMIT 5) and return flat row dicts.

    Args:
        base_url: e.g. "http://neo4j-host:7474"
        database: target database name
        cypher: steward-supplied Cypher SELECT query
        auth: the source's login, as held; its references are resolved here (REQ-295)
        timeout: request timeout in seconds

    Returns:
        List of row dicts produced by the neo4j_tabular normalizer.

    Raises:
        httpx.HTTPError: on network or HTTP errors
    """
    preview_cypher = _ensure_limit(cypher, limit=5)
    from provisa.api_source.caller import _apply_auth
    from provisa.core.secrets import resolve_secrets

    # The source's address is stored as written; a reference in it is resolved here.
    url = f"{resolve_secrets(base_url)}/db/{database}/tx/commit"
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    _apply_auth(auth, headers, {})

    from provisa.security import sandbox_egress

    # REQ-2006: a held org's source is checked at each connection, each request.
    async with httpx.AsyncClient(event_hooks=sandbox_egress.http_event_hooks()) as client:
        with cancellable(url, headers=headers) as mark:  # REQ-1905
            resp = await client.post(
                url,
                json={"statements": [{"statement": preview_cypher, "parameters": mark}]},
                headers=headers,
                timeout=timeout,
            )
        resp.raise_for_status()

    return neo4j_tabular(resp.json())


def validate_shape(rows: list[dict], columns: list[str] | None = None) -> None:  # REQ-296
    """Validate that all values in the preview rows are scalars.

    Raises Neo4jNodeObjectError if any value is a dict or list, indicating
    a Cypher RETURN clause that returns node objects rather than scalar
    projections.

    Args:
        rows: preview rows from preview_query()
        columns: optional list of expected column names (ignored if None)

    Raises:
        Neo4jNodeObjectError: if any value is a dict or list
    """
    for row in rows:
        for col_name, value in row.items():
            if isinstance(value, (dict, list)):
                raise Neo4jNodeObjectError(
                    f"Column {col_name!r} returned a node object or list. "
                    "Cypher queries must project scalar values only "
                    "(e.g. RETURN n.name AS name, n.age AS age). "
                    "Use property accessors (n.prop) instead of returning the node itself."
                )
