# Copyright (c) 2026 Kenneth Stott
# Canary: a7b8c9d0-e1f2-3456-0123-567890123456
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Admin routes for Neo4j source registration (Phase AO).

Endpoints:
  POST /admin/sources/neo4j              — register a Neo4j source's address and login
  POST /admin/sources/neo4j/{id}/preview — preview a Cypher query (sample rows) on a source
                                           ``createSource`` or the configuration registered

A table is registered with the ``registerTable`` mutation, its Cypher as ``queryTemplate``
(provisa/api/admin/_query_api_registration.py).
"""

# Requirements: REQ-295, REQ-296, REQ-298, REQ-299

from __future__ import annotations

import logging

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from provisa.api.errors import ApiError
from provisa.api_source.openapi_endpoint import store_openapi_auth
from provisa.api_source.persist import persist_api_source
from provisa.core.secrets import note_entered
from provisa.neo4j.persist import neo4j_auth
from provisa.neo4j.source import (
    Neo4jSourceConfig,
    build_api_source,
)
from provisa.api.admin.capabilities import require_capability_request

log = logging.getLogger(__name__)
router = APIRouter(prefix="/admin/sources/neo4j", tags=["admin", "neo4j"])


def _control_plane(state):
    """The tenant control plane the rows land in; registration without one is a 503, not a dict."""
    db = getattr(state, "model_db", None)
    if db is None:
        raise ApiError(503, "neo4j.database_not_connected", "Database not connected")
    return db


class Neo4jSourceRequest(BaseModel):
    source_id: str
    host: str
    port: int = 7474
    database: str = "neo4j"
    use_https: bool = False
    # The login, each part a value or a ${provider:name} reference; none when both are left out
    username: str | None = None
    password: str | None = None


class Neo4jPreviewRequest(BaseModel):
    cypher: str


@router.post("")
async def register_neo4j_source(body: Neo4jSourceRequest, request: Request):  # REQ-295
    """Register a Neo4j source."""
    require_capability_request(request, "source_registration")
    note_entered({"username": body.username, "password": body.password})  # REQ-2087
    # Issue #345: this read `request.app.state` (Starlette's per-request State, which has none of
    # provisa's attributes, so `model_db` was always missing and every call answered 503). Provisa's
    # app-state singleton is imported directly, as grpc_remote_router does since REQ-1742.
    from provisa.api.app import state
    from provisa.api.org_runtime import count_source_moves, saved_to_its_end

    auth = neo4j_auth(body.username, body.password)
    cfg = Neo4jSourceConfig(
        source_id=body.source_id,
        host=body.host,
        port=body.port,
        database=body.database,
        auth=auth,
        use_https=body.use_https,
    )
    api_source = build_api_source(cfg)

    async def _save() -> dict[str, str]:
        """Store the source, and have this worker follow it."""
        # REQ-1668: the source is a control-plane row, not a process-lifetime dict entry.
        async with _control_plane(state).acquire() as conn, conn.transaction():
            await persist_api_source(conn, api_source)
            # REQ-295, REQ-686: this route writes no ``sources`` row, so its login is kept here,
            # as entered and encrypted; one registered again without a login keeps none.
            await store_openapi_auth(
                conn, api_source.id, None if auth is None else auth.model_dump()
            )
        # REQ-1914: a source registered again at another address is refused to the model in force
        # before its reads go there, and until the model read with it is.
        await count_source_moves(state, _control_plane(state))
        state.api_sources[api_source.id] = api_source
        log.info("Registered Neo4j source %s at %s:%d", body.source_id, body.host, body.port)
        return {"source_id": api_source.id, "base_url": api_source.base_url}

    return await saved_to_its_end(_save())


@router.post("/{source_id}/preview")
async def preview_neo4j_query(  # REQ-296, REQ-298, REQ-299
    source_id: str,
    body: Neo4jPreviewRequest,
    request: Request,
):
    """Preview a Cypher query (LIMIT 5).

    Returns sample rows or a shape validation error if node objects are returned.
    """
    require_capability_request(request, "source_registration")
    # REQ-1670: the same preview the registerTable form runs (a Source row registered through
    # createSource resolves here too, not only one registered through this router).
    from provisa.api.admin._neo4j_registration import preview_neo4j

    # Issue #345: this read `request.app.state` (Starlette's per-request State, which has none of
    # provisa's attributes, so `model_db` was always missing and every call answered 503). Provisa's
    # app-state singleton is imported directly, as grpc_remote_router does since REQ-1742.
    from provisa.api.app import state

    async with _control_plane(state).acquire() as conn:
        result = await preview_neo4j(conn, source_id, body.cypher)
    if result.error is not None:
        raise HTTPException(status_code=422, detail=result.error)
    return {
        "rows": result.rows,
        "columns": [{"name": c.name, "data_type": c.data_type} for c in result.columns],
    }
