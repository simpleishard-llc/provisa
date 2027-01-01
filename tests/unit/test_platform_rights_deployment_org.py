# Copyright (c) 2026 Kenneth Stott
# Canary: 6e0f3b92-5d1a-4c78-a3e4-90b7c2f8d615
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Platform rights are those of the roles held in the deployment's own organization (REQ-1297,
REQ-1337): a role of a tenant organization carries that organization's rights alone, whatever the
deployment's organization defines under the same id.

The deployment is ``test_environment_rights_by_environment``'s, with the deployment's own
organization beside its tenant one. Both define a role ``ops``.
"""

# Requirements: REQ-1297, REQ-1327, REQ-1337

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from sqlalchemy import delete, insert, select

from provisa.api.admin import _platform_guard as guard
from provisa.api.org_runtime import runtime_key
from provisa.auth.pat import PersonalAccessTokenStore
from provisa.core.db import apply_tenancy_role_grants
from provisa.core.environments import PROD
from provisa.core.request_context import serving
from provisa.core.schema_admin import orgs, user_org_memberships
from provisa.core.schema_org import roles as roles_table
from provisa.core.schema_org import user_role_assignments
from provisa.security.inheritance import flatten_role_dicts
from provisa.security.rights import PLATFORM_RIGHTS
from tests.unit.test_environment_rights_by_environment import (  # noqa: F401 -- the fixture
    _PASSWORD,
    ORG,
    _code,
    deployment,
)

HOME = "default"
OPS = "ops"
#: Who holds what, and nothing else: ada the platform administrator, kit ``ops`` in both
#: organizations, and lee ``ops`` in the tenant one.
_HELD = {
    HOME: {"ada": ["platform_admin"], "kit": [OPS]},
    ORG: {"kit": [OPS], "lee": [OPS]},
}
_OPS_RIGHTS = {HOME: sorted(PLATFORM_RIGHTS), ORG: ["observability", "usage", "user_management"]}

PLATFORM_READS = (
    "/admin/security",
    "/admin/platform/debug-trace",
    "/admin/orgs/",
)


@pytest.fixture
async def both(deployment, control_plane):  # noqa: F811
    from provisa.api.app import state

    stores = {HOME: control_plane.org(), ORG: deployment.stores[PROD]}
    await apply_tenancy_role_grants(stores[HOME], HOME, multitenancy=True)
    async with deployment.platform.acquire() as conn:
        known = {r[0] for r in (await conn.execute_core(select(orgs.c.id))).fetchall()}
        if HOME not in known:
            await conn.execute_core(insert(orgs).values(id=HOME, name=HOME))
        for who in _HELD[HOME]:
            await conn.execute_core(insert(user_org_memberships).values(user_id=who, org_id=HOME))
    for org_id, store in stores.items():
        async with store.acquire() as conn:
            await conn.execute_core(
                insert(roles_table).values(
                    id=OPS,
                    description="t",
                    capabilities=_OPS_RIGHTS[org_id],
                    domain_access=["*"],
                )
            )
            for who, held in _HELD[org_id].items():
                await conn.execute_core(
                    delete(user_role_assignments).where(user_role_assignments.c.user_id == who)
                )
                for role_id in held:
                    await conn.execute_core(
                        insert(user_role_assignments).values(
                            user_id=who, role_id=role_id, domain_id="*"
                        )
                    )
            rows = (await conn.execute_core(select(roles_table))).fetchall()
        runtime = state.org_registry.get(runtime_key(org_id, PROD))
        assert runtime is not None
        runtime.roles = {r["id"]: r for r in flatten_role_dicts([dict(r._mapping) for r in rows])}
    return deployment


async def _ask(
    app: Any,
    who: str,
    path: str,
    *,
    org: str,
    role: str | None = None,
    token: str | None = None,
    json: dict | None = None,
) -> httpx.Response:
    headers = {} if role is None else {"X-Provisa-Role": role}
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
        base_url=f"http://{org}.provisa.org",
    ) as client:
        return await client.request(
            "GET" if json is None else "POST",
            path,
            headers=headers,
            json=json,
            auth=None if token is not None else (who, _PASSWORD),
        )


@pytest.mark.parametrize("path", PLATFORM_READS)
@pytest.mark.parametrize("who", ["lee", "kit"])
@pytest.mark.parametrize("role", [OPS, None])
async def test_a_tenant_organizations_role_carries_no_platform_right(both, who, path, role):
    answer = await _ask(both.app, who, path, org=ORG, role=role)
    assert answer.status_code == 403, answer.text


async def test_a_tenant_organizations_role_defines_no_platform_role(both):
    body = {
        "id": "wider",
        "description": "t",
        "capabilities": ["cross_org"],
        "domain_access": ["*"],
        "parents": [OPS],
    }
    answer = await _ask(both.app, "lee", "/admin/roles/", org=ORG, json=body)
    assert (answer.status_code, _code(answer)) == (
        403,
        "roles.platform_right_requires_platform_admin",
    ), answer.text


async def test_a_tenant_organizations_role_keeps_its_own_rights(both):
    answer = await _ask(both.app, "lee", "/admin/roles/", org=ORG)
    assert answer.status_code == 200, answer.text
    assert OPS in {r["id"] for r in answer.json()}
    lee = SimpleNamespace(user_id="lee", roles=[OPS], acting_roles=[OPS])
    request: Any = SimpleNamespace(state=SimpleNamespace(identity=lee, active_org_id=ORG))
    with serving(ORG, PROD):
        assert guard.granter_capabilities(request) == frozenset(_OPS_RIGHTS[ORG])


@pytest.mark.parametrize("path", PLATFORM_READS)
@pytest.mark.parametrize("who", ["ada", "kit"])
async def test_a_role_of_the_deployments_organization_carries_them(both, who, path):
    answer = await _ask(both.app, who, path, org=HOME)
    assert answer.status_code == 200, answer.text


async def test_a_platform_administrators_token_carries_them(both):
    token, _row = await PersonalAccessTokenStore(both.platform).issue(
        user_id="ada", org_id=HOME, name="t", env_name=PROD, scopes=["platform_admin"]
    )
    for path in PLATFORM_READS:
        answer = await _ask(both.app, "ada", path, org=HOME, token=token)
        assert answer.status_code == 200, (path, answer.text)


@pytest.mark.unbound
def test_the_organization_bound_decides(monkeypatch):
    """The platform plane binds none; a deployment of one organization has no tenant one."""
    import provisa.api.app as app_mod

    home = {OPS: {"capabilities": sorted(PLATFORM_RIGHTS)}}
    state = SimpleNamespace(platform_roles=home, multitenancy=True, org_id=HOME, config=None)
    monkeypatch.setattr(app_mod, "state", state)
    person = SimpleNamespace(user_id="kit", roles=[OPS], acting_roles=[OPS])
    assert guard.platform_rights(person) == PLATFORM_RIGHTS
    with serving(HOME, PROD):
        assert guard.platform_rights(person) == PLATFORM_RIGHTS
    with serving(ORG, PROD):
        assert guard.platform_rights(person) == set()
        state.multitenancy = False
        assert guard.platform_rights(person) == PLATFORM_RIGHTS
