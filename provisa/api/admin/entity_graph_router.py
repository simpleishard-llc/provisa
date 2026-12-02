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
types, the declarations that tables state edges, and edge exclusions.

* The list is kept in the Entities domain: reading it is reaching that domain; adding or removing
  a type, and excluding an edge, is the right that registers a hub there (``table_registration``
  in the Entities domain), as creating an entity is.
* A declaration names a registered relationship (amended 2026-12-01) and is made by a steward of
  its source table's domain with the same right as an entity grounding: ``create_relationship``
  there declares it; a holder of only the ordinary tag right there raises an ``entity_edge``
  request to that domain's stewards, whose approval declares it; with neither right there is
  nothing to ask for.
* A declaration in a domain the caller cannot reach is counted, never shown.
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
    right_domain_refusal,
)
from provisa.api.admin.entities_router import _servable, _unservable
from provisa.api.errors import ApiError
from provisa.compiler.context import ModelNotServable
from provisa.entities import graph_store
from provisa.entities.groundings import GROUNDING_RIGHT as DECLARE_RIGHT
from provisa.entities.graph import EdgeCycle, EdgeType
from provisa.entities.model import ENTITIES_DOMAIN_ID, EntityRefused
from provisa.security.rights import Capability

if TYPE_CHECKING:
    from provisa.core.database import Connection, Database

#: The right of an entity steward, in the Entities domain (as entities_router.ENTITY_RIGHT).
STEWARD_RIGHT = Capability.TABLE_REGISTRATION.value
#: The request type of a declaration raised by someone without :data:`DECLARE_RIGHT`.
REQUEST_TYPE = "entity_edge"
#: The ordinary right to tag a column (``schema_mutation._require_tag_assignment_right``): who
#: holds it in the source table's domain without :data:`DECLARE_RIGHT` raises a request.
TAG_RIGHT = Capability.TABLE_REGISTRATION.value

router = APIRouter(prefix="/admin/entity-graph", tags=["admin", "entities"])

_STATUS = {
    "entity.not_found": 404,
    "entity.edge_type_not_found": 404,
    "entity.edge_relationship_not_found": 404,
    "entity.edge_type_name_taken": 409,
    "entity.edge_type_in_use": 409,
}

#: The declaration fields a request carries.
_DECLARATION_FIELDS = graph_store.DECLARATION_FIELDS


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
        "error": status.error,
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


def _declaration_row(d: dict) -> dict:
    return {
        "id": d["id"],
        "relationship_id": d["relationship_id"],
        "table_id": d["table_id"],
        "table_name": d["table_name"],
        "domain_id": d["domain_id"],
        "source_column": d["source_column"],
        "target_table_id": d["target_table_id"],
        "target_table_name": d["target_table_name"],
        "target_column": d["target_column"],
        "edge_type": d["edge_type"],
        "kind_column": d["kind_column"],
        "kind_map": d["kind_map"],
        "valid_from_column": d["valid_from_column"],
        "valid_to_column": d["valid_to_column"],
        "declared_by": d["declared_by"],
    }


@router.get("/declarations")
async def list_declarations(request: Request) -> dict:
    """The declarations in domains the caller reaches, how many others there are, and the
    registered relationships the caller may declare edges of."""
    require_active_org_id(request)
    allowed = allowed_domains_request(request)
    pool = await _pool()
    async with pool.acquire() as conn:
        rows = await graph_store.list_declarations(cast("Connection", conn))
        rels = await graph_store.declarable_relationships(cast("Connection", conn), allowed)
    shown = [d for d in rows if allowed is None or d["domain_id"] in allowed]
    return {
        # The relationships the caller may declare (or ask to declare) edges of.
        "relationships": [
            t
            for t in rels
            if _holds(request, DECLARE_RIGHT, t["domain_id"])
            or _holds(request, TAG_RIGHT, t["domain_id"])
        ],
        "declarations": [
            {**_declaration_row(d), "can_withdraw": _holds(request, DECLARE_RIGHT, d["domain_id"])}
            for d in shown
        ],
        "hidden_count": len(rows) - len(shown),
    }


def _payload(body: dict) -> dict:
    return {k: body.get(k) for k in _DECLARATION_FIELDS}


async def _table_domain(conn: "Connection", table_id: int) -> str:
    from provisa.api.admin.domain_guard import table_domain

    return await table_domain(conn, table_id)


async def _after_change() -> dict:
    """After a declaration was made or withdrawn: the edges are refreshed, and the schema rebuilt,
    so the relationships it states are served or retired. A hierarchical type's cycle is the
    graph's scan status, returned to the caller by name."""
    from provisa.api import _entity_tables
    from provisa.api.admin import schema_helpers

    try:
        rebuilt = await _entity_tables.refresh_entities(set(), edges=True)
    except EdgeCycle:
        rebuilt = False  # recorded as the graph's scan status (runner.refresh_edges), shown below
    if not rebuilt:
        await schema_helpers._rebuild_schemas()
    return _scan()


async def _relationship_domain(conn: "Connection", payload: dict) -> str:
    """The domain of the declared relationship's source table; an unknown one is refused."""
    if payload["relationship_id"] is None:
        raise ApiError(
            400, "entity.edge_relationship_not_found", "A declaration names its relationship"
        )
    try:
        await graph_store.check_declaration(conn, payload)
    except EntityRefused as exc:
        raise _refused(exc) from exc
    rel = await graph_store._relationship(conn, str(payload["relationship_id"]))
    return await _table_domain(conn, rel.source_table_id)


@router.post("/declarations")
async def declare(request: Request) -> dict:
    """Declare that a registered relationship states edges: as a steward of its source table's
    domain, or as a request to them."""
    from provisa.api.admin.request_queue import raise_request
    from provisa.api.app import state

    require_active_org_id(request)
    payload = _payload(await request.json())
    pool = await _pool()
    async with pool.acquire() as conn:
        c = cast("Connection", conn)
        domain = await _relationship_domain(c, payload)
        if not _holds(request, DECLARE_RIGHT, domain):
            if not _holds(request, TAG_RIGHT, domain):
                raise ApiError(
                    403,
                    "entity.edge_request_needs_tag_right",
                    f"Declaring a relationship's edges needs {DECLARE_RIGHT!r} in domain {domain!r}, "
                    f"or {TAG_RIGHT!r} there to ask its stewards",
                    domain=domain,
                )
            rid = await raise_request(c, REQUEST_TYPE, payload, _by(request), state=state)
            return {"requested": rid}
        try:
            async with c.transaction():
                declaration_id = await graph_store.declare(c, payload, by=_by(request))
                await _servable(c)  # REQ-2281: refused before it is stored
        except EntityRefused as exc:
            raise _refused(exc) from exc
        except ModelNotServable as exc:
            raise _unservable(exc) from exc
    return {"id": declaration_id, "scan": await _after_change()}


@router.delete("/declarations/{declaration_id}")
async def withdraw(request: Request, declaration_id: int) -> dict:
    require_active_org_id(request)
    pool = await _pool()
    async with pool.acquire() as conn:
        c = cast("Connection", conn)
        found = await graph_store.get_declaration(c, declaration_id)
        if found is None:
            raise ApiError(
                404,
                "entity.edge_declaration_not_found",
                f"No declaration {declaration_id}",
                id=declaration_id,
            )
        require_right_in_domains_request(request, DECLARE_RIGHT, {found["domain_id"]})
        await graph_store.withdraw(c, declaration_id)
    return {"withdrawn": declaration_id, "scan": await _after_change()}


async def carry_out_request(info: Any, payload: dict) -> Any:
    """Declare what an approved ``entity_edge`` request asks for. The decider holds
    :data:`DECLARE_RIGHT` in the table's domain, or nothing is declared."""
    from provisa.api.admin.capabilities import _identity_from_info, holds_right_in_domains
    from provisa.api.admin.types import MutationResult

    pool = await _pool()
    async with pool.acquire() as conn:
        c = cast("Connection", conn)
        try:
            rel = await graph_store._relationship(c, str(payload["relationship_id"]))
        except EntityRefused as exc:
            return MutationResult(
                success=False, message=str(exc), code=exc.code, params=dict(exc.params)
            )
        domain = await _table_domain(c, rel.source_table_id)
        if not holds_right_in_domains(info, DECLARE_RIGHT, {domain}):
            return MutationResult(
                success=False,
                message=(
                    f"Declaring a relationship's edges needs {DECLARE_RIGHT!r} in domain {domain!r}"
                ),
                code="auth.domain_denied",
                params={"domain": domain, "right": DECLARE_RIGHT},
            )
        by = getattr(_identity_from_info(info), "user_id", None)
        try:
            async with c.transaction():
                declaration_id = await graph_store.declare(c, _payload(payload), by=by)
                await _servable(c)  # REQ-2281: refused before it is stored
        except (EntityRefused, ModelNotServable) as exc:
            return MutationResult(
                success=False, message=str(exc), code=exc.code, params=dict(exc.params)
            )
    await _after_change()
    return MutationResult(
        success=True,
        message=(
            f"Declared edges of relationship {payload['relationship_id']} "
            f"(declaration {declaration_id})"
        ),
        code="entity.edge_declared",
        params={"id": declaration_id},
    )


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
