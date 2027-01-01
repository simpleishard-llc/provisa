# Copyright (c) 2026 Kenneth Stott
# Canary: 5cf56f93-06db-43ea-958e-019042750970
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An organization's status is served to its creator and to a platform administrator; everyone else
gets one answer, whichever organization the path names. The organization routes treat a caller as
the one of a deployment with no sign-in only where none is configured.

The application is ``create_app``'s, with its own sign-in and routing.
"""

# Requirements: REQ-1265, REQ-1266, REQ-1327, REQ-1337

from __future__ import annotations

import json
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy import insert, select

import provisa.api.app as app_mod
from provisa.api.admin import orgs_router
from provisa.api.org_runtime import runtime_key
from provisa.auth.wiring import bind_auth_config
from provisa.core.db import apply_tenancy_role_grants
from provisa.core.schema_admin import local_users, orgs, user_org_memberships
from provisa.core.schema_org import roles as roles_table
from provisa.core.schema_org import user_role_assignments
from provisa.security.inheritance import flatten_role_dicts
from tests.unit.test_environment_rights_by_environment import (
    _PASSWORD,
    ORG,
    deployment,  # noqa: F401 -- a fixture
)
from tests.unit.test_ldap_directory_calls import (
    _PEOPLE,
    _done,
    _entry,
    _where,
    directories,  # noqa: F401 -- a fixture
    directory,  # noqa: F401 -- a fixture
)

TENANT, PLATFORM = f"{ORG}.provisa.org", "cloud.provisa.org"
#: cedar records no creator, elm was created by lee, and nobody holds nosuch.
ORGS = ("cedar", "elm", "nosuch", "default", ORG)


@pytest.fixture
async def served(deployment, control_plane):  # noqa: F811
    """The deployment with cedar and elm, and pat its platform administrator."""
    root = control_plane.org()
    await apply_tenancy_role_grants(root, "default", multitenancy=True)
    async with deployment.platform.acquire() as conn:
        password = (
            await conn.execute_core(
                select(local_users.c.password_hash).where(local_users.c.id == "lee")
            )
        ).fetchone()[0]
        held = {r[0] for r in (await conn.execute_core(select(orgs.c.id))).fetchall()}
        if "default" not in held:
            await conn.execute_core(insert(orgs).values(id="default", name="default"))
        await conn.execute_core(
            insert(orgs).values(id="cedar", name="Cedar", provisioning_state="failed")
        )
        await conn.execute_core(insert(orgs).values(id="elm", name="Elm", created_by="lee"))
        await conn.execute_core(
            insert(local_users).values(id="pat", username="pat", password_hash=password)
        )
        await conn.execute_core(
            insert(user_org_memberships).values(user_id="pat", org_id="default")
        )
    async with root.acquire() as conn:
        await conn.execute_core(
            insert(user_role_assignments).values(
                user_id="pat", role_id="platform_admin", domain_id="*"
            )
        )
        rows = (await conn.execute_core(select(roles_table))).fetchall()
    app_mod.state.org_registry.get(runtime_key("default", "prod")).roles = {
        r["id"]: r for r in flatten_role_dicts([dict(r._mapping) for r in rows])
    }
    return deployment


async def _ask(served, method: str, path: str, *, host: str, who: str | None, **sent):
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=served.app, raise_app_exceptions=False),
        base_url=f"http://{host}",
    ) as client:
        auth = None if who is None else (who, _PASSWORD)
        return await client.request(method, f"/admin/orgs/{path}", auth=auth, **sent)


@pytest.mark.parametrize(
    ("who", "named"),
    [
        ("boss", ORGS),  # birch's org_admin, who did not create it
        ("kit", ORGS),
        ("lee", tuple(o for o in ORGS if o != "elm")),
    ],
)
async def test_everyone_else_gets_one_answer(served, who, named):
    answers = {}
    for org in named:
        said = await _ask(served, "GET", f"{org}/status", host=TENANT, who=who)
        answers[org] = (said.status_code, said.text)
    assert len(set(answers.values())) == 1, answers
    status, text = answers["cedar"]
    assert (status, json.loads(text)["code"]) == (403, "orgs.view_not_permitted")


async def test_with_no_credential_sign_in_refuses_before_any_org_is_read(served):
    answers = set()
    for org in ORGS:
        said = await _ask(served, "GET", f"{org}/status", host=TENANT, who=None)
        answers.add((said.status_code, said.text))
    assert [status for status, _ in answers] == [401], answers


@pytest.mark.parametrize("host", [TENANT, PLATFORM])
async def test_the_creator_is_served(served, host):
    said = await _ask(served, "GET", "elm/status", host=host, who="lee")
    assert said.status_code == 200, said.text
    assert said.json()["id"] == "elm"


async def test_a_platform_administrator_is_served_every_org(served):
    acting = {"x-org-provisa": "default"}
    for org in ("cedar", "elm", "default", ORG):
        said = await _ask(served, "GET", f"{org}/status", host=PLATFORM, who="pat", headers=acting)
        assert (said.status_code, said.json().get("id")) == (200, org), said.text
    said = await _ask(served, "GET", "nosuch/status", host=PLATFORM, who="pat", headers=acting)
    assert (said.status_code, said.json()["code"]) == (404, "orgs.not_found")


@pytest.mark.parametrize(
    ("method", "path", "sent", "code"),
    [
        ("GET", "cedar/status", {}, "orgs.view_not_permitted"),
        ("PUT", "cedar", {"json": {"name": "Other"}}, "orgs.platform_admin_required"),
        ("POST", "cedar/retry", {}, "orgs.platform_admin_required"),
    ],
)
async def test_a_directory_user_id_is_only_a_name(
    served,
    directory,  # noqa: F811
    monkeypatch,
    method,
    path,
    sent,
    code,
):
    """The directory's id for this person is the word the unsecured caller goes by."""
    monkeypatch.setattr(orgs_router, "_spawn_provisioning", lambda *_a: None)
    directory.found[_PEOPLE] = [
        _entry(f"uid=anonymous,{_PEOPLE}", "uid", "anonymous"),
        _done(0x65),
    ]
    bind_auth_config(
        app_mod.state,
        {
            "provider": "ldap",
            "assignments_source": "provisa",
            "ldap": {**_where(directory), "user_id_attribute": "uid"},
        },
    )
    said = await _ask(served, method, path, host=PLATFORM, who="anonymous", **sent)
    assert (said.status_code, said.json().get("code")) == (403, code), said.text


@pytest.mark.parametrize("identity", [None, SimpleNamespace(user_id="anonymous")])
async def test_with_no_sign_in_configured_the_one_caller_is_served(served, identity):
    bind_auth_config(app_mod.state, {"provider": "none"})
    request = SimpleNamespace(state=SimpleNamespace(identity=identity))
    assert (await orgs_router.org_status("cedar", request))["id"] == "cedar"
