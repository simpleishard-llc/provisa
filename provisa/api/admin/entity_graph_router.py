# Copyright (c) 2026 Kenneth Stott
# Canary: 0e7c4b95-61a3-4d2f-8f5e-b2d9a1c73e46
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281 (amended 2026-11-30) entity graph admin surface: the relationships whose kind yields
edges, what one relationship yields, edge exclusions and the edge refresh.

* Reading is reaching the Entities domain; excluding an edge and refreshing is the right that
  registers a hub there (``table_registration`` in the Entities domain), as creating an entity is.
* Edges follow from the relationship kind (amended 2026-12-01, :mod:`provisa.entities.edge_derivation`):
  nothing is declared on a relationship. A relationship in a domain the caller cannot reach is
  counted, never shown.
* REQ-2281 rule 11 (amended 2026-12-03): the relationship types list, the review of proposed
  unifications and its thresholds are retired, with their routes.
* The instance graph (amended 2026-12-03) opens on one hub row, found here by name, alias or
  identifier; its hops are the reader's own Cypher queries (``/data/cypher``).
"""

# Requirements: REQ-2281

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

from fastapi import APIRouter, Request

from provisa.api.admin._guards import require_active_org_id
from provisa.api.admin.capabilities import (
    allowed_domains_request,
    require_domain_request,
    require_right_in_domains_request,
)
from provisa.api.engine_error_names import client_value
from provisa.api.errors import ApiError
from provisa.entities import edge_derivation, graph_store, groundings
from provisa.entities.graph import EdgeCycle
from provisa.entities.model import ENTITIES_DOMAIN_ID, EntityRefused
from provisa.security.rights import Capability

if TYPE_CHECKING:
    from provisa.core.database import Connection, Database

#: The right of an entity steward, in the Entities domain (as entities_router.ENTITY_RIGHT).
STEWARD_RIGHT = Capability.TABLE_REGISTRATION.value

router = APIRouter(prefix="/admin/entity-graph", tags=["admin", "entities"])

_STATUS = {
    "entity.not_found": 404,
    "entity.edge_type_not_found": 404,
    "entity.edge_relationship_not_found": 404,
}


async def _pool() -> "Database":
    from provisa.api.app import state

    assert state.model_db is not None
    return state.model_db


def _refused(exc: EntityRefused) -> ApiError:
    error = ApiError(_STATUS.get(exc.code, 400), exc.code, str(exc))
    error.params = dict(exc.params)
    return error


def _identity(request: Request) -> Any:
    return getattr(request.state, "identity", None)


def _by(request: Request) -> str | None:
    return getattr(_identity(request), "user_id", None)


def _scan() -> dict:
    from provisa.api import _entity_tables

    status = _entity_tables.scan_book().edges
    return {
        "state": status.state,
        "refreshed_at": status.refreshed_at,
        "domains": list(status.domains),
        "error": client_value(status.error),
    }


def _reached(request: Request, rows: list[dict]) -> tuple[list[dict], int]:
    """The rows (each naming its ``domain_id``) in domains the caller reaches, and how many
    others there are."""
    allowed = allowed_domains_request(request)
    shown = [r for r in rows if allowed is None or r["domain_id"] in allowed]
    return shown, len(rows) - len(shown)


@router.get("/stating")
async def list_stating(request: Request) -> dict:
    """The relationships whose edges follow from their kind, in domains the caller reaches, each
    with its edge type and how it follows (rule, auto or accepted), and how many others there
    are."""
    require_active_org_id(request)
    require_domain_request(request, ENTITIES_DOMAIN_ID)
    pool = await _pool()
    async with pool.acquire() as conn:
        c = cast("Connection", conn)
        rows = await edge_derivation.stating_relationships(c)
        shown, hidden = _reached(request, rows)
        # The names SQL serves each end's table and column by, which the page shows.
        aliases = await groundings.served_aliases(
            c,
            [
                place
                for r in shown
                for place in (
                    (r["table_id"], r["source_column"]),
                    (r["target_table_id"], r["target_column"]),
                )
            ],
        )
    return {
        "relationships": [
            {
                **r,
                **aliases[(r["table_id"], r["source_column"])],
                "target_alias": target["alias"],
                "target_column_alias": target["column_alias"],
            }
            for r in shown
            for target in (aliases[(r["target_table_id"], r["target_column"])],)
        ],
        "hidden_count": hidden,
    }


@router.get("/rows")
async def find_rows(request: Request, entity: str, q: str) -> dict:
    """The hub rows of ``entity`` whose name, alias or identifier ``q`` finds, as the caller reads
    them (the instance graph opens on one); the first by name where ``q`` is blank."""
    from provisa.api import _entity_rows

    require_active_org_id(request)
    require_domain_request(request, ENTITIES_DOMAIN_ID)
    try:
        return await _entity_rows.find_rows(await _pool(), entity, q, request.state.role)
    except EntityRefused as exc:
        raise _refused(exc) from exc


@router.post("/edges")
async def describe_edges(request: Request) -> dict:
    """REQ-2281 rule 4: the table relationship each of ``edges`` (its ``source_ref`` and
    ``source_row``) comes from, and a junction-backed one's attributes, read now under the
    caller's rights (:mod:`provisa.api._entity_edges`)."""
    from provisa.api import _entity_edges
    from provisa.api.app import state

    require_active_org_id(request)
    require_domain_request(request, ENTITIES_DOMAIN_ID)
    asked = (await request.json())["edges"]
    if len(asked) > _entity_edges.EDGES_READ:
        raise ApiError(
            400,
            "entity.too_many_edges",
            f"At most {_entity_edges.EDGES_READ} edges are described at once",
            limit=_entity_edges.EDGES_READ,
        )
    edges = [
        {"source_ref": str(e["source_ref"]), "source_row": str(e["source_row"])} for e in asked
    ]
    return {
        "edges": await _entity_edges.describe(
            state, edges, request.state.role, allowed_domains_request(request)
        )
    }


@router.get("/relationships/{relationship_id}")
async def relationship_edges(request: Request, relationship_id: str) -> dict:
    """What one relationship yields, for its form: its kind, and as a hierarchical or related one
    whose ends resolve to entities the term edge type its kind gives and the edges it states under
    confirmed term edges (REQ-2281 rules 2 and 3)."""
    from sqlalchemy import select

    from provisa.core.schema_org import registered_tables, relationships

    require_active_org_id(request)
    pool = await _pool()
    async with pool.acquire() as conn:
        c = cast("Connection", conn)
        row = (
            await c.execute_core(
                select(
                    relationships.c.relation_kind,
                    relationships.c.relation_kind_confirmed,
                    registered_tables.c.domain_id,
                )
                .join(registered_tables, relationships.c.source_table_id == registered_tables.c.id)
                .where(relationships.c.id == relationship_id)
            )
        ).fetchone()
        if row is None:
            raise ApiError(
                404,
                "entity.edge_relationship_not_found",
                f"No relationship {relationship_id!r}",
                relationship=relationship_id,
            )
        require_domain_request(request, row.domain_id)
        state = await edge_derivation.relationship_edges(c, relationship_id)
    return {
        "relation_kind": row.relation_kind,
        "relation_kind_confirmed": bool(row.relation_kind_confirmed),
        "edges": state,
    }


@router.get("/exclusions")
async def list_exclusions(request: Request) -> dict:
    require_active_org_id(request)
    require_domain_request(request, ENTITIES_DOMAIN_ID)
    allowed = allowed_domains_request(request)
    pool = await _pool()
    async with pool.acquire() as conn:
        rows = await graph_store.edge_exclusions(cast("Connection", conn))
    return {
        "exclusions": [
            {
                **{
                    k: e[k]
                    for k in (
                        "id",
                        "edge_type",
                        "from_key",
                        "to_key",
                        "reason",
                        "excluded_by",
                        "reversed",
                        "reversal_reason",
                    )
                },
                # An exclusion's domain is named only to a caller reaching it.
                **(
                    {"domain_id": e["domain_id"]}
                    if e["domain_id"] is None or allowed is None or e["domain_id"] in allowed
                    else {"domain_id": None, "hidden": True}
                ),
            }
            for e in rows
        ]
    }


@router.post("/exclusions")
async def exclude(request: Request) -> dict:
    """Exclude an edge, with a reason: in one domain's edge table, or (no domain) in every one."""
    require_active_org_id(request)
    require_right_in_domains_request(request, STEWARD_RIGHT, {ENTITIES_DOMAIN_ID})
    body = await request.json()
    pool = await _pool()
    async with pool.acquire() as conn:
        try:
            exclusion_id = await graph_store.exclude_edge(
                cast("Connection", conn),
                str(body["edge_type"]),
                str(body["from_key"]),
                str(body["to_key"]),
                domain_id=body.get("domain_id"),
                reason=str(body.get("reason") or ""),
                by=_by(request),
            )
        except EntityRefused as exc:
            raise _refused(exc) from exc
    return {"id": exclusion_id}


@router.post("/exclusions/{exclusion_id}/reverse")
async def reverse(request: Request, exclusion_id: int) -> dict:
    require_active_org_id(request)
    require_right_in_domains_request(request, STEWARD_RIGHT, {ENTITIES_DOMAIN_ID})
    body = await request.json()
    pool = await _pool()
    async with pool.acquire() as conn:
        try:
            done = await graph_store.reverse_edge_exclusion(
                cast("Connection", conn),
                exclusion_id,
                reason=str(body.get("reason") or ""),
                by=_by(request),
            )
        except EntityRefused as exc:
            raise _refused(exc) from exc
    if not done:
        raise ApiError(
            404,
            "entity.edge_exclusion_not_found",
            f"No active edge exclusion {exclusion_id}",
            id=exclusion_id,
        )
    return {"id": exclusion_id}


@router.post("/refresh")
async def refresh(request: Request) -> dict:
    """Refresh every domain's edge table now. A hierarchical type's cycle fails the refresh by
    name (409), recorded as the graph's scan status."""
    from provisa.api import _entity_tables

    require_active_org_id(request)
    require_right_in_domains_request(request, STEWARD_RIGHT, {ENTITIES_DOMAIN_ID})
    try:
        rebuilt = await _entity_tables.refresh_entities(set(), edges=True)
    except EdgeCycle as exc:
        error = ApiError(409, exc.code, str(exc))
        error.params = dict(exc.params)
        raise error from exc
    return {"schema_rebuilt": rebuilt, "scan": _scan()}
