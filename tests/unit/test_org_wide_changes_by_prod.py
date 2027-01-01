# Copyright (c) 2026 Kenneth Stott
# Canary: 7c41e9b2-5d08-4a6f-b3e1-92f0d4a8c517
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A change to the organization itself is decided by prod's roles and assignments (REQ-1539),
whichever environment serves the request, and a token acts only in the environment it was issued
for (REQ-1503): its members and administrators, its invitations, its deletion and its vault.

The deployment is ``test_environment_rights_by_environment``'s: Lee is an analyst in prod and an
administrator in dev, Boss the reverse.
"""

# Requirements: REQ-1327, REQ-1503, REQ-1539

from __future__ import annotations

from typing import Any

import bcrypt
import httpx
import pytest
from sqlalchemy import func, insert, select

from provisa.api.org_runtime import runtime_key
from provisa.core import secrets_store
from provisa.core.schema_admin import local_users, org_invites, orgs, user_org_memberships
from provisa.core.schema_org import roles as roles_table
from provisa.core.schema_org import user_role_assignments
from provisa.security.inheritance import flatten_role_dicts
from tests.unit.test_environment_rights_by_environment import (  # noqa: F401 -- the fixture
    _PASSWORD,
    ORG,
    _code,
    deployment,
)

#: Each change to the organization and what it sends.
CHANGES: dict[str, tuple[str, str, dict | None]] = {
    "add_member": ("POST", f"/admin/orgs/{ORG}/members", {"user_id": "ada"}),
    "remove_member": ("DELETE", f"/admin/orgs/{ORG}/members/ada", None),
    "grant_org_admin": ("POST", f"/admin/orgs/{ORG}/admins/ada", None),
    "revoke_org_admin": ("DELETE", f"/admin/orgs/{ORG}/admins/boss", None),
    "delete_org": ("DELETE", f"/admin/orgs/{ORG}?confirm={ORG}", None),
    "create_invite": ("POST", "/admin/invites/", {"org_id": ORG, "role_id": "analyst"}),
    "put_secret": ("PUT", f"/admin/orgs/{ORG}/secrets/PROBE", {"value": "v"}),
    "put_org_key": ("PUT", "/admin/org-encryption", {"key_b64": None}),
    "put_org_files": (
        "PUT",
        "/admin/org-files",
        {"encrypted": False, "key_reference": "${secret:FOLDER_KEY}"},
    ),
    "put_redaction": ("PUT", "/admin/redaction", {"rules": [{"name": "r", "pattern": "x-\\d+"}]}),
    "create_account": ("POST", "/admin/users/", {"username": "zoe", "password": "p"}),
    "set_password": ("PATCH", "/admin/users/ada/password", {"password": "another"}),
}


async def _ask(
    who: str,
    method: str,
    path: str,
    *,
    app: Any,
    served: str | None = None,
    token: str | None = None,
    json: dict | None = None,
) -> httpx.Response:
    headers = {} if served is None else {"x-provisa-env": served}
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
        base_url=f"http://{ORG}.provisa.org",
    ) as client:
        return await client.request(
            method,
            path,
            headers=headers,
            json=json,
            auth=None if token is not None else (who, _PASSWORD),
        )


async def _org_as_it_stands(deployment) -> dict[str, Any]:  # noqa: F811
    """Everything a change in CHANGES writes: who is in the org, who administers it, whether it
    exists, its invitations, its vault, key, file folder and redaction rules, and the accounts."""
    from provisa.core.org_encryption import org_key_status
    from provisa.core.org_folder_crypt import read_settings
    from provisa.core.org_settings import read_org_overrides

    async with deployment.platform.acquire() as conn:
        members = (
            await conn.execute_core(
                select(user_org_memberships.c.user_id).where(user_org_memberships.c.org_id == ORG)
            )
        ).fetchall()
        exists = (await conn.execute_core(select(orgs.c.id).where(orgs.c.id == ORG))).fetchall()
        invites = (
            await conn.execute_core(
                select(func.count()).select_from(org_invites).where(org_invites.c.org_id == ORG)
            )
        ).scalar_one()
        accounts = (
            await conn.execute_core(select(local_users.c.username, local_users.c.password_hash))
        ).fetchall()
    async with deployment.stores["prod"].acquire() as conn:
        admins = (
            await conn.execute_core(
                select(user_role_assignments.c.user_id).where(
                    user_role_assignments.c.role_id == "org_admin"
                )
            )
        ).fetchall()
    vault = await secrets_store.listing(deployment.platform, ORG, owner_id=secrets_store.ORG_OWNER)
    return {
        "members": sorted(r[0] for r in members),
        "exists": bool(exists),
        "invites": invites,
        "admins": sorted(r[0] for r in admins),
        "vault": sorted(s.name for s in vault),
        "key": await org_key_status(deployment.platform, ORG),
        "files": await read_settings(deployment.platform, ORG),
        "redaction": [
            (await read_org_overrides(deployment.stores[env])).get("redaction")
            for env in ("prod", "dev")
        ],
        "accounts": sorted(tuple(r) for r in accounts),
    }


#: Roles the tests add, as each environment defines them.
_ROLES = {
    # user_management and no other right of an administrator.
    "people": {"prod": ["user_management", "usage", "environment_switch"]},
    # The organization's rights in dev's definition alone.
    "steward": {
        "prod": ["usage", "environment_switch"],
        "dev": ["usage", "environment_switch", "user_management", "org_settings"],
    },
}
#: Who the tests add, and what each holds where. Max manages people in prod and administers dev;
#: Sam holds steward in both.
_HELD = {
    "max": {"prod": ["people"], "dev": ["org_admin"]},
    "sam": {"prod": ["steward"], "dev": ["steward"]},
}


@pytest.fixture
async def people(deployment):  # noqa: F811
    from provisa.api.app import state

    password = bcrypt.hashpw(_PASSWORD.encode(), bcrypt.gensalt(4)).decode()
    async with deployment.platform.acquire() as conn:
        for who in _HELD:
            await conn.execute_core(
                insert(local_users).values(id=who, username=who, password_hash=password)
            )
            await conn.execute_core(insert(user_org_memberships).values(user_id=who, org_id=ORG))
    for env in ("prod", "dev"):
        async with deployment.stores[env].acquire() as conn:
            for role_id, defined in _ROLES.items():
                if env in defined:
                    await conn.execute_core(
                        insert(roles_table).values(
                            id=role_id,
                            description="t",
                            capabilities=defined[env],
                            domain_access=["*"],
                        )
                    )
            for who, held in _HELD.items():
                for role_id in held.get(env, []):
                    await conn.execute_core(
                        insert(user_role_assignments).values(
                            user_id=who, role_id=role_id, domain_id="*"
                        )
                    )
            rows = (await conn.execute_core(select(roles_table))).fetchall()
        # The runtime serving the environment holds its definitions as they now stand.
        state.org_registry._runtimes[runtime_key(ORG, env)].roles = {
            r["id"]: r for r in flatten_role_dicts([dict(r._mapping) for r in rows])
        }
    return deployment


@pytest.mark.parametrize("change", CHANGES)
async def test_an_administrator_of_dev_alone_changes_nothing_in_the_org(deployment, change):  # noqa: F811
    """Lee administers dev and is an analyst in prod: served by dev, the org is unchanged."""
    before = await _org_as_it_stands(deployment)
    method, path, body = CHANGES[change]
    answer = await _ask("lee", method, path, app=deployment.app, served="dev", json=body)
    assert answer.status_code == 403, answer.text
    assert await _org_as_it_stands(deployment) == before


@pytest.mark.parametrize("change", CHANGES)
async def test_a_token_issued_for_dev_changes_nothing_in_the_org(deployment, change):  # noqa: F811
    """Lee's dev token acts as the administrator Lee is there, and Boss's as prod's: neither
    changes the organization."""
    before = await _org_as_it_stands(deployment)
    method, path, body = CHANGES[change]
    for who, scope in (("lee", "org_admin"), ("boss", "analyst")):
        token = await deployment.token(who, "dev", scope)
        answer = await _ask(who, method, path, app=deployment.app, token=token, json=body)
        assert answer.status_code == 403, answer.text
    assert await _org_as_it_stands(deployment) == before


async def test_a_token_issued_for_another_environment_is_told_so(deployment):  # noqa: F811
    token = await deployment.token("boss", "dev", "analyst")
    method, path, body = CHANGES["add_member"]
    answer = await _ask("boss", method, path, app=deployment.app, token=token, json=body)
    assert (answer.status_code, _code(answer)) == (403, "orgs.token_addresses_another")


@pytest.mark.parametrize("served", [None, "dev"])
async def test_prods_administrator_changes_the_org_wherever_the_request_is_served(
    deployment,  # noqa: F811
    served,
):
    """Boss administers prod and is an analyst in dev."""
    for change in (
        "add_member",
        "create_invite",
        "put_secret",
        "grant_org_admin",
        "create_account",
        # Last: it sets the org's runtimes to be built again, which this deployment cannot.
        "put_org_files",
    ):
        method, path, body = CHANGES[change]
        answer = await _ask("boss", method, path, app=deployment.app, served=served, json=body)
        assert answer.status_code == 200, (change, answer.text)
    after = await _org_as_it_stands(deployment)
    assert "ada" in after["members"]
    assert "ada" in after["admins"]
    assert after["invites"] == 1
    assert after["vault"] == ["PROBE"]
    assert after["files"].key_reference == "${secret:FOLDER_KEY}"
    assert "zoe" in {name for name, _hash in after["accounts"]}


async def test_a_token_issued_for_prod_changes_the_org(deployment):  # noqa: F811
    token = await deployment.token("boss", "prod", "org_admin")
    method, path, body = CHANGES["grant_org_admin"]
    answer = await _ask("boss", method, path, app=deployment.app, token=token, json=body)
    assert answer.status_code == 200, answer.text
    assert "ada" in (await _org_as_it_stands(deployment))["admins"]


async def test_a_manager_of_people_in_prod_grants_and_removes_as_prod_gives(people):
    """Max manages people in prod and administers dev. Served by dev, Kit still invites an
    analyst, and neither invites an administrator nor removes one: what Kit grants and removes
    is prod's."""
    invite = {"org_id": ORG, "role_id": "analyst"}
    answer = await _ask("max", "POST", "/admin/invites/", app=people.app, served="dev", json=invite)
    assert answer.status_code == 200, answer.text
    before = await _org_as_it_stands(people)
    answer = await _ask(
        "max",
        "POST",
        "/admin/invites/",
        app=people.app,
        served="dev",
        json={"org_id": ORG, "role_id": "org_admin"},
    )
    assert answer.status_code == 403, answer.text
    answer = await _ask(
        "max", "DELETE", f"/admin/orgs/{ORG}/members/boss", app=people.app, served="dev"
    )
    assert answer.status_code == 403, answer.text
    assert await _org_as_it_stands(people) == before


@pytest.mark.parametrize("change", CHANGES)
async def test_a_role_is_read_as_prod_defines_it(people, change):
    """Sam's steward role carries the organization's rights in dev's definition alone: served by
    dev, the org is unchanged."""
    before = await _org_as_it_stands(people)
    method, path, body = CHANGES[change]
    answer = await _ask("sam", method, path, app=people.app, served="dev", json=body)
    assert answer.status_code == 403, answer.text
    assert await _org_as_it_stands(people) == before


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("PATCH", "/admin/users/lee/password", {"password": "another"}),
        ("POST", f"/admin/orgs/{ORG}/leave", None),
    ],
)
async def test_a_token_issued_for_dev_acts_on_its_own_owner_nowhere_but_dev(
    deployment,  # noqa: F811
    method,
    path,
    body,
):
    """Setting one's own password and leaving the org are the account's and the org's, which a
    token issued for dev does not reach."""
    before = await _org_as_it_stands(deployment)
    token = await deployment.token("lee", "dev", "org_admin")
    answer = await _ask("lee", method, path, app=deployment.app, token=token, json=body)
    assert (answer.status_code, _code(answer)) == (403, "orgs.token_addresses_another")
    assert await _org_as_it_stands(deployment) == before


async def test_a_setting_dev_holds_is_still_changed_by_devs_administrator(deployment):  # noqa: F811
    """Lee administers dev: with a token issued for dev, a setting dev keeps for itself is Lee's
    to change there, and prod's stays as it was."""
    from provisa.api.admin.request_queue import SETTINGS_KEY
    from provisa.core.org_settings import read_org_overrides

    prod_before = (await read_org_overrides(deployment.stores["prod"])).get(SETTINGS_KEY)
    token = await deployment.token("lee", "dev", "org_admin")
    answer = await _ask(
        "lee",
        "PUT",
        "/admin/settings/request-delivery",
        app=deployment.app,
        token=token,
        json={"delivery": "events"},
    )
    assert answer.status_code == 200, answer.text
    assert (await read_org_overrides(deployment.stores["dev"]))[SETTINGS_KEY] == {
        "delivery": "events"
    }
    assert (await read_org_overrides(deployment.stores["prod"])).get(SETTINGS_KEY) == prod_before


async def test_account_management_names_the_missing_org():
    """A request bound to no org manages no account, and is told so."""
    from types import SimpleNamespace

    from provisa.api.admin.local_users_router import _require_account_management
    from provisa.api.errors import ApiError
    from provisa.auth.models import AuthIdentity

    identity = AuthIdentity(
        user_id="lee", email=None, display_name=None, roles=["org_admin"], raw_claims={}
    )
    request = SimpleNamespace(state=SimpleNamespace(identity=identity, active_org_id=None))
    with pytest.raises(ApiError) as refused:
        await _require_account_management(request)  # pyright: ignore[reportArgumentType]
    assert refused.value.status_code == 409
    assert refused.value.code == "users.no_active_org"
