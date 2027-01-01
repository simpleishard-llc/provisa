# Copyright (c) 2026 Kenneth Stott
# Canary: 0d9b7a34-61fe-4c25-9b0e-5a7f3c18e2d6
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An organization's administrator reaches the accounts of that organization's members alone, and
changes only those that are wholly that organization's (REQ-1305, REQ-1327).

The deployment is ``test_platform_rights_deployment_org``'s: ``boss`` administers the tenant
organization, ``lee`` is its member alone, ``kit`` and ``ada`` are members of the deployment's
organization too (``ada`` its platform administrator), and ``pat`` is a member of that one alone.
"""

# Requirements: REQ-124, REQ-1297, REQ-1305, REQ-1327, REQ-1337

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from sqlalchemy import insert, select

from provisa.api.admin import local_users_router
from provisa.api.org_runtime import runtime_key
from provisa.auth.wiring import bind_auth_config
from provisa.core.db import apply_tenancy_role_grants
from provisa.core.environments import PROD
from provisa.core.request_context import serving
from provisa.core.schema_admin import (
    local_users,
    org_invites,
    superadmin_bootstrap,
    user_org_memberships,
)
from provisa.core.schema_org import roles as roles_table
from provisa.core.schema_org import user_role_assignments
from provisa.security.inheritance import flatten_role_dicts
from tests.unit.test_environment_rights_by_environment import (  # noqa: F401 -- the fixture
    _PASSWORD,
    ORG,
    _code,
    deployment,
)
from tests.unit.test_platform_rights_deployment_org import HOME, both  # noqa: F401 -- the fixture

NEW = "another-test-password"
NOBODY = "no-such-account"
NOT_FOUND = (404, "users.user_not_found")
BEYOND = (403, "users.account_beyond_org")

#: Every route that names an account in its path, and what it sends.
ROUTES: dict[str, tuple[str, str, dict | None]] = {
    "read": ("GET", "", None),
    "update": ("PUT", "", {"email": "x@example.test"}),
    "disable": ("PUT", "", {"is_active": False}),
    "password": ("PATCH", "/password", {"password": NEW}),
    "delete": ("DELETE", "", None),
    "assignments": ("GET", "/assignments", None),
    "assign": ("POST", "/assignments", {"role_id": "analyst", "domain_id": "*"}),
    "access": ("POST", "/access", {"role_ids": ["analyst"], "domain_id": "*"}),
    "unassign": ("DELETE", "/assignments/1", None),
    "git id": ("GET", "/git-id", None),
    "set git id": ("PUT", "/git-id", {"git_id": "x"}),
    "attributes": ("GET", "/attributes", None),
    "set attribute": ("PUT", "/attributes/region", {"value": "eu"}),
    "drop attribute": ("DELETE", "/attributes/region", None),
}


async def _ask(
    app: Any,
    who: str,
    method: str,
    path: str,
    json: dict | None = None,
    *,
    org: str = ORG,
    password: str = _PASSWORD,
    role: str | None = None,
) -> httpx.Response:
    headers = {} if role is None else {"X-Provisa-Role": role}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
        base_url=f"http://{org}.provisa.org",
    ) as client:
        return await client.request(method, path, json=json, headers=headers, auth=(who, password))


def _said(answer: httpx.Response) -> tuple[int, str | None]:
    return answer.status_code, _code(answer)


async def _row(deployment_: Any, user_id: str) -> dict:
    async with deployment_.platform.acquire() as conn:
        found = await conn.execute_core(select(local_users).where(local_users.c.id == user_id))
        return dict(found.fetchone()._mapping)


async def _grant_at_home(user_id: str, role_id: str) -> None:
    from provisa.api.app import state

    async with state.platform_model_db.acquire() as conn:
        await conn.execute_core(
            insert(user_role_assignments).values(user_id=user_id, role_id=role_id, domain_id="*")
        )


@pytest.fixture
async def orgs_people(both):  # noqa: F811
    async with both.platform.acquire() as conn:
        password = (
            await conn.execute_core(
                select(local_users.c.password_hash).where(local_users.c.id == "lee")
            )
        ).fetchone()[0]
        await conn.execute_core(
            insert(local_users).values(
                id="pat", username="pat", password_hash=password, email="pat@example.test"
            )
        )
        await conn.execute_core(insert(user_org_memberships).values(user_id="pat", org_id=HOME))
    await _grant_at_home("pat", "platform_admin")
    return both


async def test_the_list_holds_the_organizations_members_alone(orgs_people):
    answer = await _ask(orgs_people.app, "boss", "GET", "/admin/users/")
    assert answer.status_code == 200, answer.text
    assert {u["id"] for u in answer.json()} == {"ada", "boss", "kit", "lee"}


@pytest.mark.parametrize("route", ROUTES)
async def test_another_organizations_account_is_answered_as_none(orgs_people, route):
    method, path, body = ROUTES[route]
    before = await _row(orgs_people, "pat")
    answers = [
        await _ask(orgs_people.app, "boss", method, f"/admin/users/{who}{path}", body)
        for who in ("pat", NOBODY)
    ]
    assert _said(answers[0]) == NOT_FOUND, answers[0].text
    assert answers[0].json() == answers[1].json()
    assert await _row(orgs_people, "pat") == before


async def test_a_refused_grant_brings_no_account_into_reach(orgs_people):
    await _ask(orgs_people.app, "boss", "POST", "/admin/users/pat/assignments", ROUTES["assign"][2])
    async with orgs_people.stores[PROD].acquire() as conn:
        held = await conn.execute_core(
            select(user_role_assignments.c.id).where(user_role_assignments.c.user_id == "pat")
        )
        assert held.fetchone() is None
    answer = await _ask(orgs_people.app, "boss", "GET", "/admin/users/pat")
    assert _said(answer) == NOT_FOUND


_CHANGES = {
    "email": ("PUT", "", {"email": "x@example.test"}),
    "attributes": ("PUT", "", {"attributes": {"region": "eu"}}),
    "disable": ("PUT", "", {"is_active": False}),
    "password": ("PATCH", "/password", {"password": NEW}),
}


@pytest.mark.parametrize("change", _CHANGES)
@pytest.mark.parametrize("who", ["kit", "ada"])
async def test_an_account_shared_with_another_organization_is_read_and_not_changed(
    orgs_people, who, change
):
    method, path, body = _CHANGES[change]
    assert (await _ask(orgs_people.app, "boss", "GET", f"/admin/users/{who}")).status_code == 200
    before = await _row(orgs_people, who)
    answer = await _ask(orgs_people.app, "boss", method, f"/admin/users/{who}{path}", body)
    assert _said(answer) == BEYOND, answer.text
    assert await _row(orgs_people, who) == before


@pytest.mark.parametrize("change", _CHANGES)
async def test_an_account_wholly_the_organizations_is_changed(orgs_people, change):
    method, path, body = _CHANGES[change]
    before = await _row(orgs_people, "lee")
    answer = await _ask(orgs_people.app, "boss", method, f"/admin/users/lee{path}", body)
    assert answer.status_code == 200, answer.text
    assert await _row(orgs_people, "lee") != before


async def test_a_platform_right_held_by_any_role_puts_the_account_beyond_the_organization(
    orgs_people,
):
    """``lee`` belongs to the tenant organization alone; the role is the deployment's own."""
    from provisa.api.app import state

    role = {"id": "keys", "capabilities": ["platform_settings"], "domain_access": ["*"]}
    async with state.platform_model_db.acquire() as conn:
        await conn.execute_core(insert(roles_table).values(description="t", **role))
    runtime = state.org_registry.get(runtime_key(HOME, PROD))
    assert runtime is not None
    runtime.roles = {**runtime.roles, "keys": role}
    await _grant_at_home("lee", "keys")
    answer = await _ask(
        orgs_people.app, "boss", "PATCH", "/admin/users/lee/password", {"password": NEW}
    )
    assert _said(answer) == BEYOND, answer.text


async def test_the_bootstrap_administrators_account_is_beyond_the_organization(orgs_people):
    async with orgs_people.platform.acquire() as conn:
        await conn.execute_core(insert(superadmin_bootstrap).values(id=1, user_id="lee"))
    answer = await _ask(
        orgs_people.app, "boss", "PATCH", "/admin/users/lee/password", {"password": NEW}
    )
    assert _said(answer) == BEYOND, answer.text


async def test_a_shared_account_is_its_persons_to_change(orgs_people):
    app = orgs_people.app
    answer = await _ask(app, "kit", "PATCH", "/admin/users/kit/password", {"password": NEW})
    assert answer.status_code == 200, answer.text
    answer = await _ask(
        app, "kit", "PUT", "/admin/users/kit", {"email": "kit@example.test"}, password=NEW
    )
    assert answer.status_code == 200, answer.text


async def test_a_shared_account_is_removed_from_the_callers_organization_alone(orgs_people):
    answer = await _ask(orgs_people.app, "boss", "DELETE", "/admin/users/kit")
    assert (answer.status_code, answer.json().get("scope")) == (200, "org"), answer.text
    async with orgs_people.platform.acquire() as conn:
        left = await conn.execute_core(
            select(user_org_memberships.c.org_id).where(user_org_memberships.c.user_id == "kit")
        )
        assert [r[0] for r in left.fetchall()] == [HOME]
    assert await _row(orgs_people, "kit")


async def test_an_account_the_organization_creates_is_its_member(orgs_people):
    app = orgs_people.app
    made = await _ask(app, "boss", "POST", "/admin/users/", {"username": "new", "password": NEW})
    assert made.status_code == 200, made.text
    user_id = made.json()["id"]
    listed = await _ask(app, "boss", "GET", "/admin/users/")
    assert user_id in {u["id"] for u in listed.json()}
    granted = await _ask(
        app, "boss", "POST", f"/admin/users/{user_id}/assignments", ROUTES["assign"][2]
    )
    assert granted.status_code == 200, granted.text
    # The person signs in to the organization with the password they were given, and changes it.
    own = await _ask(
        app,
        "new",
        "PATCH",
        f"/admin/users/{user_id}/password",
        {"password": _PASSWORD},
        password=NEW,
    )
    assert own.status_code == 200, own.text


async def test_the_platform_administrator_reaches_every_account(orgs_people):
    """Naming the platform role, as the UI does with every role selected; acting as the
    organization's administrator alone reaches that organization's members alone (REQ-1602)."""
    app, everyone = orgs_people.app, "platform_admin,org_admin"
    await _grant_at_home("pat", "org_admin")
    listed = await _ask(app, "pat", "GET", "/admin/users/", org=HOME, role=everyone)
    assert {u["id"] for u in listed.json()} == {"ada", "boss", "kit", "lee", "pat"}
    listed = await _ask(app, "pat", "GET", "/admin/users/", org=HOME, role="org_admin")
    assert {u["id"] for u in listed.json()} == {"ada", "kit", "pat"}
    for who in ("lee", "kit"):
        path, body = f"/admin/users/{who}/password", {"password": NEW}
        answer = await _ask(app, "pat", "PATCH", path, body, org=HOME, role=everyone)
        assert answer.status_code == 200, answer.text
    # An account made for no organization is reached too, and deleted whole.
    body = {"username": "new", "password": NEW}
    made = await _ask(app, "pat", "POST", "/admin/users/", body, org=HOME, role=everyone)
    path = f"/admin/users/{made.json()['id']}"
    gone = await _ask(app, "pat", "DELETE", path, org=HOME, role=everyone)
    assert (gone.status_code, gone.json().get("scope")) == (200, "account"), gone.text


async def test_a_tenant_organizations_role_acts_across_no_organizations(orgs_people):
    """Whatever the bound organization's definition of a role lists, the cross-org right is the
    deployment's own to give."""
    from provisa.api.app import state

    for org_id in (HOME, ORG):
        runtime = state.org_registry.get(runtime_key(org_id, PROD))
        assert runtime is not None
        ops = {**runtime.roles["ops"], "capabilities": ["cross_org", "user_management"]}
        runtime.roles = {**runtime.roles, "ops": ops}
    person = SimpleNamespace(user_id="lee", roles=["ops"], acting_roles=["ops"])
    request: Any = SimpleNamespace(state=SimpleNamespace(identity=person, active_org_id=ORG))
    with serving(ORG, PROD):
        assert not local_users_router._acts_across_orgs(request)
    with serving(HOME, PROD):
        assert local_users_router._acts_across_orgs(request)


async def test_an_invitation_says_nothing_of_the_account_behind_the_address(
    orgs_people, monkeypatch
):
    from provisa.api.app import state
    from provisa.core import mail

    state.config.mail = SimpleNamespace(provider="smtp", base_url="https://mail.example.test")
    sender = SimpleNamespace(send=lambda _message: None)
    monkeypatch.setattr(mail, "email_sender", lambda _config: sender)
    told = []
    for email in ("pat@example.test", "nobody@example.test"):
        answer = await _ask(
            orgs_people.app,
            "boss",
            "POST",
            "/admin/invites/",
            {"org_id": ORG, "role_id": "analyst", "email": email},
        )
        assert answer.status_code == 200, answer.text
        told.append({k: v for k, v in answer.json().items() if k not in ("token", "expires_at")})
    assert {k: v for k, v in told[0].items() if k != "email"} == {
        k: v for k, v in told[1].items() if k != "email"
    }
    async with orgs_people.platform.acquire() as conn:
        kept = await conn.execute_core(select(org_invites.c.email))
        assert len(kept.fetchall()) == 2


@pytest.fixture
async def one_org(orgs_people):
    """The same accounts on a deployment of one organization, which records no memberships."""
    from provisa.api.app import state

    state.multitenancy = False
    state.config.multitenancy = False
    bind_auth_config(state, {"provider": "basic", "assignments_source": "provisa"})
    store = state.platform_model_db
    await apply_tenancy_role_grants(store, HOME, multitenancy=False)
    async with store.acquire() as conn:
        rows = (await conn.execute_core(select(roles_table))).fetchall()
    runtime = state.org_registry.get(runtime_key(HOME, PROD))
    assert runtime is not None
    runtime.roles = {r["id"]: r for r in flatten_role_dicts([dict(r._mapping) for r in rows])}
    for who in ("boss", "lee"):
        await _grant_at_home(who, "org_admin")
    return orgs_people


async def test_one_organization_holds_every_account(one_org):
    listed = await _ask(one_org.app, "boss", "GET", "/admin/users/", org=HOME)
    assert {u["id"] for u in listed.json()} == {"ada", "boss", "kit", "lee", "pat"}
    body = {"password": NEW}
    peer = await _ask(one_org.app, "boss", "PATCH", "/admin/users/lee/password", body, org=HOME)
    assert peer.status_code == 200, peer.text
    above = await _ask(one_org.app, "boss", "PATCH", "/admin/users/pat/password", body, org=HOME)
    assert _said(above) == BEYOND, above.text
