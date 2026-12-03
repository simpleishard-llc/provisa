# Copyright (c) 2026 Kenneth Stott
# Canary: 0e7c4b95-61a3-4d2f-8f5e-b2d9a1c73e46
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281 (amended 2026-11-30) entity graph admin surface: the closed list of relationship
types, the relationships whose kind yields edges and their review, the review's thresholds, and
edge exclusions.

* The list is kept in the Entities domain: reading it is reaching that domain; adding or removing
  a type, excluding an edge, and deciding a relationship's edge type in the review (accept, reject,
  reopen, undo) is the right that registers a hub there (``table_registration`` in the Entities
  domain), as creating an entity is.
* Edges follow from the relationship kind (amended 2026-12-01, :mod:`provisa.entities.edge_derivation`):
  nothing is declared on a relationship. A relationship in a domain the caller cannot reach is
  counted, never shown.
* The review's thresholds are an org setting (``entity_edges``), saved by the org's administrators.
"""

# Requirements: REQ-2281

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

from fastapi import APIRouter, Request

from provisa.api.admin._guards import require_active_org_id
from provisa.api.admin._platform_guard import has_right, require_org_settings
from provisa.api.admin.capabilities import (
    allowed_domains_request,
    require_domain_request,
    require_right_in_domains_request,
    right_domain_refusal,
)
from provisa.api.admin.entities_router import _servable, _unservable
from provisa.api.engine_error_names import client_value
from provisa.api.errors import ApiError
from provisa.compiler.context import ModelNotServable
from provisa.entities import edge_derivation, graph_store
from provisa.entities.graph import EdgeCycle, EdgeType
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
    "entity.edge_type_name_taken": 409,
    "entity.edge_type_in_use": 409,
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


def _holds(request: Request, right: str, domain_id: str) -> bool:
    from provisa.api.app import state

    return right_domain_refusal(_identity(request), state, right, {domain_id}) is None


def _type_row(t: EdgeType) -> dict:
    return {
        "name": t.name,
        "from_entity": t.from_entity,
        "to_entity": t.to_entity,
        "inverse_name": t.inverse_name,
        "hierarchical": t.hierarchical,
        "transitive": t.transitive,
        "description": t.description,
        "cypher_type": t.cypher_type,
    }


def _scan() -> dict:
    from provisa.api import _entity_tables

    status = _entity_tables.scan_book().edges
    return {
        "state": status.state,
        "refreshed_at": status.refreshed_at,
        "domains": list(status.domains),
        "error": client_value(status.error),
    }


@router.get("/types")
async def list_types(request: Request) -> dict:
    require_active_org_id(request)
    require_domain_request(request, ENTITIES_DOMAIN_ID)
    pool = await _pool()
    async with pool.acquire() as conn:
        types = await graph_store.list_types(cast("Connection", conn))
    return {
        "can_create": _holds(request, STEWARD_RIGHT, ENTITIES_DOMAIN_ID),
        "types": [_type_row(t) for t in types],
        "scan": _scan(),
    }


@router.post("/types")
async def create_type(request: Request) -> dict:
    require_active_org_id(request)
    require_right_in_domains_request(request, STEWARD_RIGHT, {ENTITIES_DOMAIN_ID})
    body = await request.json()
    new = EdgeType(
        name=str(body["name"]),
        from_entity=str(body["from_entity"]),
        to_entity=str(body["to_entity"]),
        inverse_name=str(body["inverse_name"]),
        hierarchical=bool(body.get("hierarchical", False)),
        transitive=bool(body.get("transitive", False)),
        description=body.get("description"),
    )
    pool = await _pool()
    async with pool.acquire() as conn:
        try:
            name = await graph_store.create_type(cast("Connection", conn), new, by=_by(request))
        except EntityRefused as exc:
            raise _refused(exc) from exc
    return {"name": name}


@router.delete("/types/{name}")
async def remove_type(request: Request, name: str) -> dict:
    require_active_org_id(request)
    require_right_in_domains_request(request, STEWARD_RIGHT, {ENTITIES_DOMAIN_ID})
    pool = await _pool()
    async with pool.acquire() as conn:
        try:
            await graph_store.remove_type(cast("Connection", conn), name)
        except EntityRefused as exc:
            raise _refused(exc) from exc
    return {"removed": name}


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
        rows = await edge_derivation.stating_relationships(cast("Connection", conn))
    shown, hidden = _reached(request, rows)
    return {"relationships": shown, "hidden_count": hidden}


async def _after_change() -> dict:
    """After a decision: the edges are refreshed, and the schema rebuilt, so the relationships
    it yields are served or retired. A hierarchical type's cycle is the graph's scan status,
    returned to the caller by name."""
    from provisa.api import _entity_tables
    from provisa.api.admin import schema_helpers

    try:
        rebuilt = await _entity_tables.refresh_entities(set(), edges=True)
    except EdgeCycle:
        rebuilt = False  # recorded as the graph's scan status (runner.refresh_edges), shown below
    if not rebuilt:
        await schema_helpers._rebuild_schemas()
    return _scan()


def _thresholds_view(t: edge_derivation.Thresholds, can_edit: bool) -> dict:
    return {**t.as_dict(), "can_edit": can_edit}


@router.get("/review")
async def get_review(request: Request) -> dict:
    """The entity relationship review: the relationships waiting for a type by score, the
    automatic applications (undoable), the rejected ones (reversible), every relationship whose
    edges follow, and the thresholds."""
    require_active_org_id(request)
    require_domain_request(request, ENTITIES_DOMAIN_ID)
    pool = await _pool()
    async with pool.acquire() as conn:
        c = cast("Connection", conn)
        derived = await edge_derivation.derived_relationships(c)
        thresholds = await edge_derivation.load_thresholds(c)
        types = await graph_store.list_types(c)
    listed = edge_derivation.review(derived, thresholds)
    out: dict[str, Any] = {}
    hidden = 0
    for key, rows in listed.items():
        out[key], n = _reached(request, rows)
        hidden += n
    return {
        **out,
        "hidden_count": hidden,
        "thresholds": _thresholds_view(
            thresholds, has_right(request, Capability.ORG_SETTINGS.value)
        ),
        "types": [_type_row(t) for t in types],
        "can_decide": _holds(request, STEWARD_RIGHT, ENTITIES_DOMAIN_ID),
    }


async def _decide(request: Request) -> "Database":
    require_active_org_id(request)
    require_right_in_domains_request(request, STEWARD_RIGHT, {ENTITIES_DOMAIN_ID})
    return await _pool()


@router.post("/review/accept")
async def accept(request: Request) -> dict:
    """Accept a type for each relationship named (``choices``: relationship id -> a type's name or
    inverse name among its options), in one step."""
    pool = await _decide(request)
    body = await request.json()
    choices = {str(k): str(v) for k, v in dict(body.get("choices") or {}).items()}
    if not choices:
        raise ApiError(400, "entity.edge_review_empty", "Name a relationship and its type")
    async with pool.acquire() as conn:
        try:
            c = cast("Connection", conn)
            async with c.transaction():
                done = await edge_derivation.accept(c, choices, by=_by(request))
                await _servable(c)  # REQ-2281: refused before it is stored
        except EntityRefused as exc:
            raise _refused(exc) from exc
        except ModelNotServable as exc:
            raise _unservable(exc) from exc
    return {"accepted": done, "scan": await _after_change()}


@router.post("/review/reject")
async def reject(request: Request) -> dict:
    """Reject the edges of each relationship named, with a reason: it yields none until
    reopened."""
    pool = await _decide(request)
    body = await request.json()
    ids = [str(i) for i in body.get("relationship_ids") or []]
    if not ids:
        raise ApiError(400, "entity.edge_review_empty", "Name a relationship")
    async with pool.acquire() as conn:
        try:
            done = await edge_derivation.reject(
                cast("Connection", conn),
                ids,
                reason=str(body.get("reason") or ""),
                by=_by(request),
            )
        except EntityRefused as exc:
            raise _refused(exc) from exc
    return {"rejected": done, "scan": await _after_change()}


def _not_found(relationship_id: str, what: str) -> ApiError:
    return ApiError(
        404,
        "entity.edge_decision_not_found",
        f"Relationship {relationship_id!r} has no {what}",
        relationship=relationship_id,
    )


@router.post("/review/{relationship_id}/undo")
async def undo(request: Request, relationship_id: str) -> dict:
    """Undo an automatic application: back to the review, never applied automatically again."""
    pool = await _decide(request)
    async with pool.acquire() as conn:
        done = await edge_derivation.undo(
            cast("Connection", conn), relationship_id, by=_by(request)
        )
    if not done:
        raise _not_found(relationship_id, "automatic application")
    return {"undone": relationship_id, "scan": await _after_change()}


@router.post("/review/{relationship_id}/reopen")
async def reopen(request: Request, relationship_id: str) -> dict:
    """Reverse a rejection: the relationship's edges follow again as derived."""
    pool = await _decide(request)
    async with pool.acquire() as conn:
        done = await edge_derivation.reopen(
            cast("Connection", conn), relationship_id, by=_by(request)
        )
    if not done:
        raise _not_found(relationship_id, "rejection")
    return {"reopened": relationship_id, "scan": await _after_change()}


@router.get("/thresholds")
async def get_thresholds(request: Request) -> dict:
    require_active_org_id(request)
    require_domain_request(request, ENTITIES_DOMAIN_ID)
    pool = await _pool()
    async with pool.acquire() as conn:
        t = await edge_derivation.load_thresholds(cast("Connection", conn))
    return _thresholds_view(t, has_right(request, Capability.ORG_SETTINGS.value))


@router.put("/thresholds")
async def put_thresholds(request: Request) -> dict:
    """Replace the org's thresholds; refused by name when one is out of range or the floor is
    above the auto threshold. The waiting relationships are judged by them at once."""
    from provisa.core.org_settings import write_org_overrides

    require_active_org_id(request)
    require_org_settings(request)
    body = await request.json()
    block = {"auto_threshold": body.get("auto_threshold"), "floor": body.get("floor")}
    try:
        t = edge_derivation.parse_thresholds(block)
    except EntityRefused as exc:
        raise _refused(exc) from exc
    pool = await _pool()
    await write_org_overrides(
        pool, {edge_derivation.SETTINGS_KEY: t.as_dict()}, updated_by=_by(request) or "anonymous"
    )
    return _thresholds_view(t, True)


@router.get("/relationships/{relationship_id}")
async def relationship_edges(request: Request, relationship_id: str) -> dict:
    """What one relationship yields, for its form: its kind, and as an association whose ends
    resolve to entities its edge type and how it follows, or the review it waits in."""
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
        state = edge_derivation.relationship_state(
            await edge_derivation.derived_relationships(c), relationship_id
        )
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
