# Copyright (c) 2026 Kenneth Stott
# Canary: d6604c22-feb9-4d7e-bdc7-02b859db4c90
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""On a deployment of several organizations, a person joins one by invitation (REQ-1305): its
administrators add and promote its own members alone, and the platform administrator keeps the
audited grant (REQ-1303). The deployment is ``test_org_admin_other_accounts``'s, with ``sol``, whose
account belongs to no organization. ``lee`` manages people in the tenant organization.
"""

# Requirements: REQ-124, REQ-1303, REQ-1305, REQ-1327, REQ-1551

from __future__ import annotations

from typing import Any

import pytest
from sqlalchemy import insert, select

from provisa.api import setup_router
from provisa.auth.wiring import bind_auth_config
from provisa.core.environments import PROD
from provisa.core.schema_admin import local_users, user_org_memberships, user_profiles
from provisa.core.schema_org import admin_audit_log, user_role_assignments
from tests.unit.test_environment_rights_by_environment import (  # noqa: F401 -- the fixture
    _PASSWORD,
    ORG,
    deployment,
)
from tests.unit.test_org_admin_other_accounts import (  # noqa: F401 -- the fixtures
    BEYOND,
    HOME,
    NEW,
    NOBODY,
    NOT_FOUND,
    _ask,
    _grant_at_home,
    _said,
    both,
    one_org,
    orgs_people,
)

INVITE = (403, "orgs.member_by_invitation")


async def _account(world: Any, who: str, *orgs: str) -> None:
    async with world.platform.acquire() as conn:
        password = (
            await conn.execute_core(
                select(local_users.c.password_hash).where(local_users.c.id == "lee")
            )
        ).fetchone()[0]
        await conn.execute_core(
            insert(local_users).values(
                id=who, username=who, password_hash=password, email=f"{who}@example.test"
            )
        )
        for org_id in orgs:
            await conn.execute_core(insert(user_org_memberships).values(user_id=who, org_id=org_id))


@pytest.fixture
async def world(orgs_people):  # noqa: F811
    await _account(orgs_people, "sol")
    return orgs_people


async def _orgs_of(world: Any, who: str) -> list[str]:
    members = user_org_memberships.c
    async with world.platform.acquire() as conn:
        rows = await conn.execute_core(select(members.org_id).where(members.user_id == who))
        return sorted(r[0] for r in rows.fetchall())


async def _roles_of(world: Any, who: str) -> list[str]:
    granted = user_role_assignments.c
    async with world.stores[PROD].acquire() as conn:
        rows = await conn.execute_core(select(granted.role_id).where(granted.user_id == who))
        return sorted(r[0] for r in rows.fetchall())


async def _add(world: Any, by: str, who: str, route: str, *, org: str = ORG, role=None):
    if route == "members":
        path, body = f"/admin/orgs/{org}/members", {"user_id": who}
    else:
        path, body = f"/admin/orgs/{org}/admins/{who}", None
    return await _ask(world.app, by, "POST", path, body, org=org, role=role)


@pytest.mark.parametrize("by,route", [("boss", "members"), ("boss", "admins"), ("lee", "members")])
async def test_an_outsider_is_not_added_and_is_answered_as_no_account(world, by, route):
    answers = [await _add(world, by, who, route) for who in ("sol", "pat", NOBODY)]
    for who, answer in zip(("sol", "pat", NOBODY), answers, strict=True):
        assert _said(answer) == INVITE, answer.text
        assert answer.json() == answers[-1].json()
        assert ORG not in await _orgs_of(world, who)
        assert await _roles_of(world, who) == []
        for method, path, body in (
            ("GET", "", None),
            ("PATCH", "/password", {"password": NEW}),
            ("PUT", "/git-id", {"git_id": "x"}),
        ):
            after = await _ask(world.app, by, method, f"/admin/users/{who}{path}", body)
            assert _said(after) == NOT_FOUND, after.text


async def test_the_organizations_own_members_are_added_again_and_promoted(world):
    answer = await _add(world, "lee", "ada", "members")
    assert answer.status_code == 200, answer.text
    answer = await _add(world, "boss", "lee", "admins")
    assert answer.status_code == 200, answer.text
    assert "org_admin" in await _roles_of(world, "lee")


async def test_no_other_organization_takes_a_member_from_its_administrator(world):
    await _account(world, "hal", HOME)
    await _grant_at_home("hal", "org_admin")
    await _account(world, "mia", ORG)
    for route in ("members", "admins"):
        assert _said(await _add(world, "hal", "mia", route, org=HOME)) == INVITE
    assert await _orgs_of(world, "mia") == [ORG]
    answer = await _ask(world.app, "boss", "PUT", "/admin/users/mia", {"is_active": False})
    assert answer.status_code == 200, answer.text


async def test_the_platform_administrator_keeps_the_audited_grant(world):
    path = f"/admin/orgs/{ORG}/admins/sol"
    answer = await _ask(world.app, "pat", "POST", path, org=HOME, role="platform_admin")
    assert answer.status_code == 200, answer.text
    assert await _orgs_of(world, "sol") == [ORG]
    assert await _roles_of(world, "sol") == ["org_admin"]
    trail = admin_audit_log.c
    async with world.stores[PROD].acquire() as conn:
        rows = await conn.execute_core(select(trail.action, trail.actor_id, trail.subject_id))
        assert ("grant_org_admin", "pat", "sol") in [tuple(r) for r in rows.fetchall()]


async def test_a_deployment_of_one_organization_adds_any_account(one_org):  # noqa: F811
    await _account(one_org, "sol")
    async with one_org.platform.acquire() as conn:
        # What the route asks of its caller: a membership of the organization.
        await conn.execute_core(insert(user_org_memberships).values(user_id="boss", org_id=HOME))
    for route in ("members", "admins"):
        answer = await _add(one_org, "boss", "sol", route, org=HOME)
        assert answer.status_code == 200, answer.text
    assert await _orgs_of(one_org, "sol") == [HOME]


async def _git_id_of(world: Any, who: str) -> str | None:
    async with world.platform.acquire() as conn:
        found = await conn.execute_core(
            select(user_profiles.c.git_id).where(user_profiles.c.user_id == who)
        )
        row = found.fetchone()
        return None if row is None else row[0]


@pytest.mark.parametrize("who", ["ada", "kit"])
async def test_a_shared_persons_git_id_is_read_and_not_set(world, who):
    path = f"/admin/users/{who}/git-id"
    assert (await _ask(world.app, "lee", "GET", path)).status_code == 200
    answer = await _ask(world.app, "lee", "PUT", path, {"git_id": "another"})
    assert _said(answer) == BEYOND, answer.text
    assert await _git_id_of(world, who) is None


async def test_a_git_id_is_set_for_the_organizations_own_member(world):
    answer = await _ask(
        world.app, "boss", "PUT", "/admin/users/lee/git-id", {"git_id": "lee-on-host"}
    )
    assert answer.status_code == 200, answer.text
    assert await _git_id_of(world, "lee") == "lee-on-host"


async def _create(world: Any, by: str):
    return await _ask(world.app, by, "POST", "/admin/users/", {"username": "new", "password": NEW})


async def test_a_new_account_holds_no_role_on_a_deployment_setup_made(world, monkeypatch):
    """The auth section is the one setup writes for several organizations."""
    from provisa.api.app import state

    monkeypatch.setenv("PROVISA_MULTITENANCY", "1")
    monkeypatch.setattr("provisa.api.admin._config_io.read_config_for_setup", lambda: {})
    update = setup_router._idp_config_update("basic")
    assert update is not None
    bind_auth_config(state, update[0]["auth"])
    made = await _create(world, "lee")
    assert made.status_code == 200, made.text
    path = f"/admin/orgs/{ORG}/admins/lee"
    answer = await _ask(world.app, "new", "POST", path, password=NEW)
    assert answer.status_code == 403, answer.text
    assert "org_admin" not in await _roles_of(world, "lee")


async def test_an_account_whose_default_role_is_beyond_its_maker_is_not_made(world):
    """A deployment configured to give every member org_admin: only who may grant it makes one."""
    from provisa.api.app import state

    default = [{"role_id": "org_admin", "domain_id": "*"}]
    bind_auth_config(
        state,
        {"provider": "basic", "assignments_source": "provisa", "default_assignments": default},
    )
    refused = await _create(world, "lee")
    assert _said(refused) == (403, "platform.right_required"), refused.text
    async with world.platform.acquire() as conn:
        found = await conn.execute_core(
            select(local_users.c.id).where(local_users.c.username == "new")
        )
        assert found.fetchone() is None
    assert (await _create(world, "boss")).status_code == 200


@pytest.mark.parametrize(
    "headers",
    [
        {"x-org-provisa": HOME},
        {"X-Provisa-Role": "platform_admin"},
        {"X-Provisa-Role": "org_admin,platform_admin"},
        {"x-org-id": HOME},
        {"x-forwarded-host": f"{HOME}.provisa.org"},
        {"x-provisa-env": "dev"},
        {"Host": f"{HOME}.provisa.org"},
        {"Host": "provisa.org", "x-org-provisa": HOME},
        {"Host": "provisa.org"},
    ],
    ids=str,
)
async def test_no_header_widens_an_administrators_reach(world, headers):
    import httpx

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=world.app, raise_app_exceptions=False),
        base_url=f"http://{ORG}.provisa.org",
        auth=("boss", _PASSWORD),
        headers=headers,
    ) as client:
        listed = await client.get("/admin/users/")
        assert listed.status_code != 200 or "pat" not in {u["id"] for u in listed.json()}
        for method, path, body in (
            ("GET", "/admin/users/pat", None),
            ("PATCH", "/admin/users/pat/password", {"password": NEW}),
            ("PATCH", "/admin/users/ada/password", {"password": NEW}),
            ("DELETE", "/admin/users/pat", None),
            ("POST", f"/admin/orgs/{ORG}/members", {"user_id": "pat"}),
            ("POST", f"/admin/orgs/{ORG}/admins/pat", None),
        ):
            answer = await client.request(method, path, json=body)
            assert answer.status_code >= 400, (method, path, answer.text)
