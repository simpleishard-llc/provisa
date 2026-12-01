# Copyright (c) 2026 Kenneth Stott
# Canary: 4373d8f2-687c-4903-92a3-9d42894f720d
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281 Entities admin surface: the Context > Entities page's data.

Who may see or act in the Entities domain is ordinary rights. Reading the page is reaching the
Entities domain; creating an entity, and editing its rules, aliases, exclusions and disclosure, is
the right that registers its hub there (``table_registration`` in the Entities domain): a steward
of the entity. A feeding table in a domain the caller cannot reach is counted, never named.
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
from provisa.api.errors import ApiError
from provisa.entities import store
from provisa.entities.model import ENTITIES_DOMAIN_ID, EntityRefused
from provisa.entities.normalize import UnknownRule
from provisa.security.rights import Capability

if TYPE_CHECKING:
    from provisa.core.database import Connection, Database

#: The right of an entity's steward, in the Entities domain: its hub is a table registered there.
ENTITY_RIGHT = Capability.TABLE_REGISTRATION.value

router = APIRouter(prefix="/admin/entities", tags=["admin", "entities"])

_STATUS = {
    "entity.not_found": 404,
    "entity.term_not_found": 404,
    "entity.name_taken": 409,
}


async def _pool() -> "Database":
    from provisa.api.app import state

    assert state.model_db is not None
    return state.model_db


def _refused(exc: Exception) -> ApiError:
    if isinstance(exc, EntityRefused):
        error = ApiError(_STATUS.get(exc.code, 400), exc.code, str(exc))
        error.params = dict(exc.params)
        return error
    assert isinstance(exc, UnknownRule)
    return ApiError(400, exc.code, str(exc), rule=exc.rule)


def _require_reader(request: Request) -> None:
    require_active_org_id(request)
    require_domain_request(request, ENTITIES_DOMAIN_ID)


def _require_steward(request: Request) -> None:
    require_active_org_id(request)
    require_right_in_domains_request(request, ENTITY_RIGHT, {ENTITIES_DOMAIN_ID})


def _is_steward(request: Request) -> bool:
    from provisa.api.app import state

    identity = getattr(request.state, "identity", None)
    return right_domain_refusal(identity, state, ENTITY_RIGHT, {ENTITIES_DOMAIN_ID}) is None


def _feeding(columns: list[dict], allowed: frozenset[str] | None) -> dict[str, Any]:
    """The tagged columns the caller may name, by domain, and how many others there are."""
    named = [c for c in columns if allowed is None or c["domain_id"] in allowed]
    return {
        "sources": [
            {
                "domain_id": c["domain_id"],
                "table_id": c["table_id"],
                "table_name": c["table_name"],
                "column_name": c["column_name"],
            }
            for c in named
        ],
        "hidden_sources": len(columns) - len(named),
    }


def _threshold(value: Any) -> float | None:
    """A request's fuzzy-matching threshold: a number, or null for none."""
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ApiError(
            400,
            "entity.bad_fuzzy_threshold",
            f"A fuzzy-matching threshold is a number, not {value!r}",
            threshold=str(value),
        )
    return float(value)


@router.get("")
async def list_entities(request: Request) -> dict:
    _require_reader(request)
    allowed = allowed_domains_request(request)
    pool = await _pool()
    async with pool.acquire() as conn:
        c = cast("Connection", conn)
        entities = await store.list_entities(c)
        columns = await store.declared_columns(c)
    by_entity: dict[str, list[dict]] = {}
    for col in columns:
        by_entity.setdefault(col["entity"], []).append(col)
    return {
        "can_create": _is_steward(request),
        "entities": [
            {**_public(e), **_feeding(by_entity.get(e["name"], []), allowed)} for e in entities
        ],
    }


def _scan(name: str) -> dict:
    """The entity's last refresh, as the page's scan status column shows it."""
    from provisa.api import _entity_tables

    status = _entity_tables.scan_book().status(name)
    return {
        "state": status.state,
        "refreshed_at": status.refreshed_at,
        "domains": list(status.domains),
        "error": status.error,
    }


def _public(entity: dict) -> dict:
    return {
        "name": entity["name"],
        "term_id": entity["term_id"],
        "definition": entity["definition"],
        "rules": entity["rules"],
        "disclosure": entity["disclosure"],
        "survivorship": entity["survivorship"],
        "fuzzy_threshold": entity["fuzzy_threshold"],
        "owner": entity["created_by"],
        "created_at": entity["created_at"].isoformat() if entity["created_at"] else None,
        "scan": _scan(entity["name"]),
    }


@router.get("/columns")
async def tagged_columns(request: Request) -> dict:
    """The entity each tagged column the caller reaches feeds, by table id and column: what the
    tables page shows beside a column."""
    require_active_org_id(request)
    allowed = allowed_domains_request(request)
    pool = await _pool()
    async with pool.acquire() as conn:
        columns = await store.declared_columns(cast("Connection", conn))
    out: dict[str, dict[str, str]] = {}
    for c in columns:
        if allowed is None or c["domain_id"] in allowed:
            out.setdefault(str(c["table_id"]), {})[c["column_name"]] = c["entity"]
    return out


@router.get("/{name}")
async def get_entity(request: Request, name: str) -> dict:
    _require_reader(request)
    allowed = allowed_domains_request(request)
    pool = await _pool()
    async with pool.acquire() as conn:
        c = cast("Connection", conn)
        entity = await store.get_entity(c, name)
        if entity is None:
            raise ApiError(404, "entity.not_found", f"No entity {name!r}", name=name)
        aliases = await store.aliases(c, name)
        exclusions = await store.exclusions(c, name)
        columns = await store.declared_columns(c, name)
    return {
        **_public(entity),
        **_feeding(columns, allowed),
        "can_edit": _is_steward(request),
        "aliases": [
            {
                "alias": a["alias"],
                "canonical": a["canonical"],
                "negative": a["negative"],
                "reason": a["reason"],
            }
            for a in aliases
        ],
        "exclusions": [
            {
                **{k: e[k] for k in ("id", "hub_key", "reason", "excluded_by", "reversed")},
                "reversal_reason": e["reversal_reason"],
                # A link's place is named only to a caller reaching its domain.
                **(
                    {k: e[k] for k in ("domain_id", "table_name", "column_name", "raw_value")}
                    if e["domain_id"] is None or allowed is None or e["domain_id"] in allowed
                    else {"domain_id": None, "hidden": True}
                ),
            }
            for e in exclusions
        ],
    }


def _input_judge(request: Request):
    """Whether the caller is shown the links drawn from a column: the column is served to one of
    its acting roles. Masks and row rules on the input apply to its links in the governed read of
    their link table (:func:`_entity_tables.governed_links`), never here."""
    from provisa.api.app import state
    from provisa.security.rights import acting_claims, column_served

    identity = getattr(request.state, "identity", None)
    role_ids = [c.split(":", 1)[0] for c in acting_claims(identity)] if identity else []
    roles = [state.roles[r] for r in role_ids if r in state.roles]
    by_place = {(t["domain_id"], t["table_name"]): t for t in state.tables}

    def sees(domain_id: str, table_name: str, column_name: str) -> bool:
        table = by_place.get((domain_id, table_name))
        if table is None:
            return False
        column = next((c for c in table["columns"] if c["column_name"] == column_name), None)
        return column is not None and any(
            column_served(role, domain_id, column, reaches=True) for role in roles
        )

    return sees


@router.get("/{name}/references")
async def entity_references(request: Request, name: str) -> dict:
    """The entity's references the caller may see, grouped by domain, table and column, each a
    link with its score; references in domains the caller cannot read are a count, unless the
    entity's disclosure hides even that."""
    from provisa.api import _entity_tables
    from provisa.entities.references import references

    _require_reader(request)
    allowed = allowed_domains_request(request)
    pool = await _pool()
    async with pool.acquire() as conn:
        c = cast("Connection", conn)
        entity = await store.get_entity(c, name)
        if entity is None:
            raise ApiError(404, "entity.not_found", f"No entity {name!r}", name=name)
        columns = await store.declared_columns(c, name)
    # Read as the system only to count the links in domains the caller cannot read; a readable
    # domain's links are read as the caller, through its link table's governance.
    links = await _entity_tables.entity_links(name, sorted({col["domain_id"] for col in columns}))
    readable = sorted({lk.domain_id for lk in links if allowed is None or lk.domain_id in allowed})
    governed = await _entity_tables.governed_links(name, readable, request.state.role)
    seen = references(
        [*governed, *(lk for lk in links if lk.domain_id not in readable)],
        reads_domain=lambda d: allowed is None or d in allowed,
        sees_column=_input_judge(request),
        disclosure=entity["disclosure"],
    )
    return {
        "references": {
            domain: {
                table: {
                    column: [
                        {"raw_value": link.raw_value, "hub_key": link.hub_key, "score": link.score}
                        for link in found
                    ]
                    for column, found in by_column.items()
                }
                for table, by_column in by_table.items()
            }
            for domain, by_table in seen.grouped.items()
        },
        "hidden_count": seen.hidden_count,
    }


@router.post("")
async def create_entity(request: Request) -> dict:
    _require_steward(request)
    body = await request.json()
    by = getattr(getattr(request.state, "identity", None), "user_id", None)
    pool = await _pool()
    async with pool.acquire() as conn:
        try:
            name = await store.create_entity(
                cast("Connection", conn),
                int(body["term_id"]),
                rules=list(body.get("rules") or []),
                disclosure=str(body.get("disclosure", "count")),
                survivorship=str(body.get("survivorship", "preferred_source")),
                fuzzy_threshold=_threshold(body.get("fuzzy_threshold")),
                by=by,
            )
        except (EntityRefused, UnknownRule) as exc:
            raise _refused(exc) from exc
    return {"name": name}


@router.patch("/{name}")
async def update_entity(request: Request, name: str) -> dict:
    _require_steward(request)
    body = await request.json()
    pool = await _pool()
    async with pool.acquire() as conn:
        try:
            await store.update_entity(
                cast("Connection", conn),
                name,
                rules=body.get("rules"),
                disclosure=body.get("disclosure"),
                survivorship=body.get("survivorship"),
                fuzzy_threshold=_threshold(body.get("fuzzy_threshold")),
                no_fuzzy="fuzzy_threshold" in body and body["fuzzy_threshold"] is None,
            )
        except (EntityRefused, UnknownRule) as exc:
            raise _refused(exc) from exc
    return {"name": name}


@router.post("/{name}/aliases")
async def add_alias(request: Request, name: str) -> dict:
    _require_steward(request)
    body = await request.json()
    by = getattr(getattr(request.state, "identity", None), "user_id", None)
    pool = await _pool()
    async with pool.acquire() as conn:
        try:
            if body.get("negative"):
                await store.add_negative_alias(
                    cast("Connection", conn),
                    name,
                    str(body["alias"]),
                    reason=str(body.get("reason") or ""),
                    by=by,
                )
            else:
                await store.add_alias(
                    cast("Connection", conn),
                    name,
                    str(body["alias"]),
                    canonical=str(body["canonical"]),
                    by=by,
                )
        except EntityRefused as exc:
            raise _refused(exc) from exc
    return {"name": name}


@router.delete("/{name}/aliases/{alias}")
async def remove_alias(request: Request, name: str, alias: str) -> dict:
    _require_steward(request)
    pool = await _pool()
    async with pool.acquire() as conn:
        removed = await store.remove_alias(cast("Connection", conn), name, alias)
    if not removed:
        raise ApiError(404, "entity.alias_not_found", f"No alias {alias!r}", alias=alias)
    return {"removed": alias}


@router.post("/{name}/exclusions")
async def exclude(request: Request, name: str) -> dict:
    """Exclude a link (or, with no domain, a whole hub entity), with a reason; with
    ``negative_alias`` the link's normalized value never matches the entity anywhere."""
    _require_steward(request)
    body = await request.json()
    by = getattr(getattr(request.state, "identity", None), "user_id", None)
    pool = await _pool()
    async with pool.acquire() as conn:
        c = cast("Connection", conn)
        try:
            async with c.transaction():
                exclusion_id = await store.exclude(
                    c,
                    name,
                    str(body["hub_key"]),
                    domain_id=body.get("domain_id"),
                    table_name=body.get("table_name"),
                    column_name=body.get("column_name"),
                    raw_value=body.get("raw_value"),
                    reason=str(body.get("reason") or ""),
                    by=by,
                )
                if body.get("negative_alias"):
                    if body.get("raw_value") is None:
                        raise EntityRefused(
                            "A negative alias is the value of an excluded link",
                            "entity.negative_alias_needs_link",
                        )
                    await store.add_negative_alias(
                        c, name, str(body["raw_value"]), reason=str(body["reason"]), by=by
                    )
        except EntityRefused as exc:
            raise _refused(exc) from exc
    return {"id": exclusion_id}


async def carry_out_exclusion_request(info: Any, payload: dict) -> Any:
    """Record the exclusion an approved ``entity_exclusion`` request asks for (raised by the MCP
    tool ``request_entity_exclusion``). The decider is a steward of the entity, or nothing is
    excluded."""
    from provisa.api.admin.capabilities import _identity_from_info, holds_right_in_domains
    from provisa.api.admin.types import MutationResult

    if not holds_right_in_domains(info, ENTITY_RIGHT, {ENTITIES_DOMAIN_ID}):
        return MutationResult(
            success=False,
            message=f"Excluding an entity link needs {ENTITY_RIGHT!r} in the Entities domain",
            code="auth.domain_denied",
            params={"domain": ENTITIES_DOMAIN_ID, "right": ENTITY_RIGHT},
        )
    by = getattr(_identity_from_info(info), "user_id", None)
    pool = await _pool()
    async with pool.acquire() as conn:
        try:
            exclusion_id = await store.exclude(
                cast("Connection", conn),
                str(payload["entity"]),
                str(payload["hub_key"]),
                domain_id=payload["domain_id"],
                table_name=payload["table_name"],
                column_name=payload["column_name"],
                raw_value=payload["raw_value"],
                reason=str(payload["reason"]),
                by=by,
            )
        except EntityRefused as exc:
            return MutationResult(
                success=False, message=str(exc), code=exc.code, params=dict(exc.params)
            )
    return MutationResult(
        success=True,
        message=f"Excluded {payload['hub_key']} of entity {payload['entity']!r}",
        code="entity.excluded",
        params={"id": exclusion_id},
    )


@router.post("/{name}/refresh")
async def refresh_entity(request: Request, name: str) -> dict:
    """Refresh the entity's hub and links now; the schema is rebuilt when the refresh first built
    one of its tables."""
    from provisa.api import _entity_tables

    _require_steward(request)
    pool = await _pool()
    async with pool.acquire() as conn:
        if await store.get_entity(cast("Connection", conn), name) is None:
            raise ApiError(404, "entity.not_found", f"No entity {name!r}", name=name)
    rebuilt = await _entity_tables.refresh_entities({name})
    return {"name": name, "schema_rebuilt": rebuilt, "scan": _scan(name)}


@router.post("/exclusions/{exclusion_id}/reverse")
async def reverse_exclusion(request: Request, exclusion_id: int) -> dict:
    _require_steward(request)
    body = await request.json()
    by = getattr(getattr(request.state, "identity", None), "user_id", None)
    pool = await _pool()
    async with pool.acquire() as conn:
        try:
            reversed_ = await store.reverse_exclusion(
                cast("Connection", conn), exclusion_id, reason=str(body.get("reason") or ""), by=by
            )
        except EntityRefused as exc:
            raise _refused(exc) from exc
    if not reversed_:
        raise ApiError(
            404,
            "entity.exclusion_not_found",
            f"No active exclusion {exclusion_id}",
            id=exclusion_id,
        )
    return {"id": exclusion_id}
