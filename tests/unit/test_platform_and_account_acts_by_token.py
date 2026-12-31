# Copyright (c) 2026 Kenneth Stott
# Canary: 8d25f6c1-4b7e-4a39-9c08-e17a3f52b6d4
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The platform's routes and an account's own acts are no environment's, so a token acts on them
from prod alone (REQ-1503), whatever its owner may do there.

The deployment is ``test_environment_rights_by_environment``'s. Lee stands in for a platform
administrator: every platform right is Lee's here, so what answers is the token's environment.
"""

# Requirements: REQ-1503, REQ-1913, REQ-516, REQ-1478, REQ-1568

from __future__ import annotations

import datetime

import pytest
from sqlalchemy import insert, select

from provisa.core.schema_admin import (
    local_users,
    org_auto_join_optouts,
    org_invites,
    orgs,
    superadmin_bootstrap,
    user_org_memberships,
)
from provisa.security.rights import PLATFORM_RIGHTS
from tests.unit.test_environment_rights_by_environment import (  # noqa: F401 -- the fixture
    ORG,
    _code,
    deployment,
)
from tests.unit.test_org_wide_changes_by_prod import _ask

#: The org whose invitation is open to Lee, and that Lee is no member of.
_OTHER = "cedar"
_INVITE = "an-open-invitation"

PLATFORM_ROUTES: dict[str, tuple[str, str, dict | None]] = {
    "list_orgs": ("GET", "/admin/orgs/", None),
    "read_storage": ("GET", f"/admin/platform/orgs/{ORG}/storage", None),
    "put_storage": ("PUT", f"/admin/platform/orgs/{ORG}/storage", {"storage_url": "not a dsn"}),
    "read_grants": ("GET", "/admin/platform/orgs", None),
    "read_regions": ("GET", f"/admin/platform/orgs/{ORG}/regions", None),
    "put_regions": ("PUT", f"/admin/platform/orgs/{ORG}/regions", {"stores": [], "regions": []}),
    "read_settings_catalog": ("GET", "/admin/settings/catalog", None),
    "put_deployment_redaction": ("PUT", "/admin/redaction/deployment", {"rules": []}),
}

ACCOUNT_ACTS: dict[str, tuple[str, str, dict | None]] = {
    "redeem_invite": ("POST", "/auth/redeem-invite", {"token": _INVITE}),
    "accept_auto_join": ("POST", "/auth/auto-join", {"org_id": _OTHER}),
    "decline_auto_join": ("POST", "/auth/auto-join/decline", None),
    "acknowledge_join": ("POST", "/auth/acknowledge-join", {"org_id": ORG}),
    "claim_bootstrap": ("POST", "/auth/claim-bootstrap", None),
    "delete_sandbox_account": ("DELETE", "/auth/sandbox-account", None),
    "register": ("POST", "/auth/register", {"username": "zoe", "password": "p"}),
    "create_org": ("POST", "/admin/orgs/", {"id": "elm", "name": "elm"}),
}


@pytest.fixture
async def lee(deployment, monkeypatch):  # noqa: F811
    from provisa.api.admin import _platform_guard, orgs_router
    from provisa.api.app import state

    for module in (_platform_guard, orgs_router):
        monkeypatch.setattr(module, "platform_rights", lambda _identity: set(PLATFORM_RIGHTS))
    monkeypatch.setitem(state.auth_config, "bootstrap_superadmin", True)
    monkeypatch.setitem(state.auth_config, "provider", "basic")
    tomorrow = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(days=1)
    async with deployment.platform.acquire() as conn:
        await conn.execute_core(insert(orgs).values(id=_OTHER, name=_OTHER))
        await conn.execute_core(
            insert(org_invites).values(
                token=_INVITE,
                org_id=_OTHER,
                role_id="analyst",
                created_by="boss",
                expires_at=tomorrow,
            )
        )
    return deployment


async def _accounts_and_orgs(platform) -> list[object]:
    async with platform.acquire() as conn:
        return [
            sorted((await conn.execute_core(select(*columns))).fetchall(), key=repr)
            for columns in (
                (orgs.c.id, orgs.c.storage_url_enc),
                (org_invites.c.token, org_invites.c.uses, org_invites.c.used_by),
                (
                    user_org_memberships.c.user_id,
                    user_org_memberships.c.org_id,
                    user_org_memberships.c.acknowledged_at,
                ),
                (org_auto_join_optouts.c.user_id, org_auto_join_optouts.c.org_id),
                (superadmin_bootstrap.c.user_id,),
                (local_users.c.id,),
            )
        ]


@pytest.mark.parametrize("act", [*PLATFORM_ROUTES, *ACCOUNT_ACTS])
async def test_a_token_issued_for_dev_is_told_it_addresses_another(lee, act):
    token = await lee.token("lee", "dev", "org_admin")
    before = await _accounts_and_orgs(lee.platform)
    method, path, body = {**PLATFORM_ROUTES, **ACCOUNT_ACTS}[act]
    answer = await _ask("lee", method, path, app=lee.app, token=token, json=body)
    assert (answer.status_code, _code(answer)) == (403, "orgs.token_addresses_another"), answer.text
    assert await _accounts_and_orgs(lee.platform) == before


async def test_a_token_issued_for_prod_and_a_session_still_act(lee):
    token = await lee.token("lee", "prod", "analyst")
    for given in ({"token": token}, {}):
        for act in ("list_orgs", "acknowledge_join", "decline_auto_join"):
            method, path, body = {**PLATFORM_ROUTES, **ACCOUNT_ACTS}[act]
            answer = await _ask("lee", method, path, app=lee.app, json=body, **given)
            assert answer.status_code == 200, (act, answer.text)
