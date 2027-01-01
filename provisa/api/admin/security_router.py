# Copyright (c) 2026 Kenneth Stott
# Canary: 0cfd48db-9a06-4435-8b2b-fbb9b4d6b131
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""Admin security REST endpoints: the posture (security.mode) and the effective-access explainer."""

# Requirements: REQ-693, REQ-2410, REQ-2211

import dataclasses
import types

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import or_, select

from provisa.api.admin._platform_guard import is_anonymous, require_deployment_settings
from provisa.api.admin.settings_catalog_router import store_settings
from provisa.api.admin.capabilities import role_definitions_visible
from provisa.api.errors import ApiError
from provisa.core import settings_registry
from provisa.core.schema_org import roles, table_columns

router = APIRouter()

_SECURITY_MODES = [
    {
        "key": "standard",
        "label": "Standard",
        "description": "Default posture. Data APIs (REST/GraphQL/pgwire) reachable subject to auth + governance.",
    },
    {
        "key": "high",
        "label": "High (zero-trust)",
        "description": "pgwire server disabled; REST & GraphQL data endpoints return 403; only clients that decrypt locally (kms_key_arn configured) may reach data.",
    },
]


@router.get("/admin/security")
async def get_security(request: Request):  # REQ-693, REQ-1913
    """Security posture (security.mode) for the admin UI. A deployment setting: the platform
    administrator's, in every deployment."""
    require_deployment_settings(request)
    return {
        "mode": settings_registry.resolve("security.mode").value,
        "modes": _SECURITY_MODES,
        "restart_required_note": "The security posture binds at startup — changes take effect after a service restart.",
    }


@router.put("/admin/security")
async def set_security(request: Request):  # REQ-693, REQ-1913
    """Store the security posture (security.mode). Applied on service restart. Refused, naming the
    setting it conflicts with, where a start on it would stop (REQ-2410).

    REQ-1913: the mode is an operator setting stored in the control plane (it used to be written
    to this node's config file), and this endpoint carried no authorization check at all. It is a
    guarded setting — high mode refuses every client that cannot decrypt results itself — so it is
    the platform administrator's, and not the anonymous caller's on a deployment with no auth
    provider.
    """
    from provisa.api.app import state

    require_deployment_settings(request)
    if is_anonymous(request):
        raise ApiError(
            403,
            "settings.auth_required",
            "the security mode can only be changed by an authenticated platform administrator",
            field="security.mode",
            reason="auth_required",
        )
    body = await request.json()
    mode = body.get("mode")
    if mode not in {m["key"] for m in _SECURITY_MODES}:
        raise ApiError(
            400, "security.unknown_mode", f"unknown security mode {mode!r}", mode=str(mode)
        )
    assert state.admin_db is not None, "the security mode needs the platform control plane"
    await store_settings(state, {"security.mode": mode}, updated_by=request.state.identity.user_id)
    return {"success": True, "restart_required": True}


class EffectiveAccessBody(BaseModel):
    """What the explained request carries (REQ-2211). ``region`` left out is this node's region."""

    model_config = ConfigDict(extra="forbid")

    roles: list[str] = Field(min_length=1)
    session: dict[str, str] = {}
    region: str | None = None
    tables: list[int] = Field(min_length=1)


def _sendable(text: str) -> bool:
    """Whether a request can carry ``text`` and a statement hold it."""
    return "\x00" not in text and not any("\ud800" <= c <= "\udfff" for c in text)


@router.post("/admin/security/effective-access")
async def explain_effective_access(request: Request, body: EffectiveAccessBody):  # REQ-2211
    """What a request acting as these roles, with these session values, answered in this region,
    may read and write of each table, and why, by the functions that govern it.

    Answered as the role's effective access (REQ-2161) and the table's access (REQ-2162) are: for
    roles whose definition the caller may read, on the columns the caller may read, and with the
    grants, masks and rules named only to a caller holding the governance right. Anything else is
    not found, so it is not marked as existing."""
    from provisa._encoders.token import role_names
    from provisa.api.admin.catalog_scope import catalog_scope
    from provisa.api.admin.derived_roles_router import may_list_derived_roles
    from provisa.api.admin.roles_router import _active_org, _pool
    from provisa.api.app import state
    from provisa.core.db import STANDARD_ROLES
    from provisa.core.repositories import domain as domain_repo
    from provisa.federation.registry_view import registered_sources, registered_tables
    from provisa.security import domain_tree, effective_access

    if not all(_sendable(text) for given in body.session.items() for text in given):
        raise ApiError(
            422,
            "security.session_value_refused",
            "a session value holds a character no statement can",
            field="session",
        )
    org_id = _active_org(request)
    identity = getattr(request.state, "identity", None)
    full = role_definitions_visible(request, getattr(identity, "roles", []))
    # An id of no served table is not looked up: it is not found below, whatever its size.
    served = [t["id"] for t in state.tables if t["id"] in body.tables]
    async with _pool(request).acquire() as conn:
        rows = [
            dict(r._mapping)
            for r in (
                await conn.execute_core(
                    select(
                        roles.c.id, roles.c.capabilities, roles.c.parents, roles.c.residency_values
                    ).where(or_(roles.c.org_id.is_(None), roles.c.org_id == org_id))
                )
            ).fetchall()
        ]
        grants = {
            (r.table_id, r.column_name): list(r.visible_to or [])
            for r in (
                await conn.execute_core(
                    select(
                        table_columns.c.table_id,
                        table_columns.c.column_name,
                        table_columns.c.visible_to,
                    ).where(table_columns.c.table_id.in_(served))
                )
            ).fetchall()
        }
        domain_parents = domain_tree.parent_map(await domain_repo.list_all(conn))
    asked = effective_access.asked(state, body.roles, body.session)
    known = {r["id"] for r in rows}
    # As a request is resolved, a role of the org is never read as a derived one.
    derived = asked.derived if may_list_derived_roles(request) else {}
    asked = dataclasses.replace(
        asked, derived={name: parent for name, parent in derived.items() if name not in known}
    )

    def found_role(name: str) -> bool:
        # A name a request cannot carry (X-Provisa-Role is comma-separated, trimmed) is no role.
        if not _sendable(name) or role_names(name) != [name]:
            return False
        return full(name) if name in known else name in asked.derived

    if all(r in asked.derived for r in asked.roles) or not all(map(found_role, asked.roles)):
        raise ApiError(404, "roles.not_found", "Role not found")
    scope = catalog_scope(types.SimpleNamespace(context={"request": request}))
    model = effective_access.Model(
        roles=rows,
        grants=grants,
        domain_parents=domain_parents,
        sources={s.id: s for s in await registered_sources(state)},
        tables={t.id: t for t in await registered_tables(state)},
    )
    try:
        explained = effective_access.explain(
            state,
            asked,
            region=effective_access.reader_region(state, body.region),
            table_ids=body.tables,
            model=model,
            readable=lambda tid, column: scope.whole or column in scope.served.get(tid, set()),
            governance=scope.governance,
            standard=STANDARD_ROLES,
        )
    except effective_access.RegionNotServed as refused:
        raise ApiError(422, "regions.refused", str(refused), field="region") from refused
    found = {t["table_id"] for t in explained["tables"]}
    for table_id in body.tables:
        if table_id not in found:
            raise ApiError(
                404, "schema.table_not_found", f"Table {table_id} not found", table=table_id
            )
    return explained
