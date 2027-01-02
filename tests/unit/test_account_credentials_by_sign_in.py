# Copyright (c) 2026 Kenneth Stott
# Canary: 64368e36-12b8-43a6-8f27-da69d76e2ce9
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A person's own password and access tokens are made from a sign-in (REQ-1263).

The deployment is ``test_environment_rights_by_environment``'s: Boss administers prod, where Lee is
an analyst.
"""

# Requirements: REQ-124, REQ-1263, REQ-2053

from __future__ import annotations

from typing import Any

import httpx
import pytest
from sqlalchemy import select

from provisa.core.schema_admin import local_users, personal_access_tokens
from tests.unit.test_environment_rights_by_environment import (  # noqa: F401 -- the fixture
    _PASSWORD,
    ORG,
    _code,
    deployment,
)

NEW = "another-test-password"
SIGN_IN = (403, "auth.sign_in_needed")


async def _ask(
    app: Any,
    who: str,
    method: str,
    path: str,
    json: dict | None = None,
    *,
    token: str | None = None,
    password: str = _PASSWORD,
) -> httpx.Response:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
        base_url=f"http://{ORG}.provisa.org",
    ) as client:
        return await client.request(
            method,
            path,
            json=json,
            headers={} if token is None else {"Authorization": f"Bearer {token}"},
            auth=None if token is not None else (who, password),
        )


async def _kept(deployment) -> tuple[list, list]:  # noqa: F811
    """Every account's password hash and every token's name."""
    async with deployment.platform.acquire() as conn:
        passwords = await conn.execute_core(select(local_users.c.id, local_users.c.password_hash))
        tokens = await conn.execute_core(select(personal_access_tokens.c.name))
        return (
            sorted(tuple(r) for r in passwords.fetchall()),
            sorted(r[0] for r in tokens.fetchall()),
        )


@pytest.mark.parametrize(("who", "scope"), [("lee", "analyst"), ("boss", "org_admin")])
async def test_an_own_password_is_not_set_with_a_token(deployment, who, scope):  # noqa: F811
    """Whatever role the token names, the administrator's included."""
    token = await deployment.token(who, "prod", scope)
    before = await _kept(deployment)
    answer = await _ask(
        deployment.app, who, "PATCH", f"/admin/users/{who}/password", {"password": NEW}, token=token
    )
    assert (answer.status_code, _code(answer)) == SIGN_IN, answer.text
    assert "Sign in" in answer.json()["detail"]
    assert await _kept(deployment) == before


async def test_a_signed_in_person_sets_their_own_password(deployment):  # noqa: F811
    path = "/admin/users/lee/password"
    answer = await _ask(deployment.app, "lee", "PATCH", path, {"password": NEW})
    assert answer.status_code == 200, answer.text
    old = await _ask(deployment.app, "lee", "GET", "/auth/tokens")
    assert old.status_code == 401, old.text
    now = await _ask(deployment.app, "lee", "GET", "/auth/tokens", password=NEW)
    assert now.status_code == 200, now.text


@pytest.mark.parametrize("how", ["session", "token"])
async def test_an_administrator_sets_anothers_password(deployment, how):  # noqa: F811
    token = await deployment.token("boss", "prod", "org_admin") if how == "token" else None
    path = "/admin/users/lee/password"
    answer = await _ask(deployment.app, "boss", "PATCH", path, {"password": NEW}, token=token)
    assert answer.status_code == 200, answer.text
    now = await _ask(deployment.app, "lee", "GET", "/auth/tokens", password=NEW)
    assert now.status_code == 200, now.text


@pytest.mark.parametrize("env", ["prod", "dev"])
async def test_a_token_is_not_issued_with_a_token(deployment, env):  # noqa: F811
    token = await deployment.token("lee", env, "analyst")
    before = await _kept(deployment)
    body = {"name": "second", "scopes": ["analyst"]}
    answer = await _ask(deployment.app, "lee", "POST", "/auth/tokens", body, token=token)
    assert (answer.status_code, _code(answer)) == SIGN_IN, answer.text
    assert await _kept(deployment) == before


async def test_a_signed_in_person_issues_a_token(deployment):  # noqa: F811
    body = {"name": "second", "scopes": ["analyst"]}
    answer = await _ask(deployment.app, "lee", "POST", "/auth/tokens", body)
    assert answer.status_code == 200, answer.text
    assert (await _kept(deployment))[1] == ["second"]


async def test_a_demo_sandboxs_visitor_issues_a_token(deployment, monkeypatch):  # noqa: F811
    """Its token is the visitor's only sign-in, and the sandbox is theirs alone (REQ-2053)."""
    token = await deployment.token("lee", "prod", "analyst")
    for module in ("provisa.auth.pat", "provisa.api.pat_router"):
        monkeypatch.setattr(f"{module}.is_demo_sandbox", lambda org: org == ORG)
    body = {"name": "second", "scopes": ["analyst"]}
    answer = await _ask(deployment.app, "lee", "POST", "/auth/tokens", body, token=token)
    assert answer.status_code == 200, answer.text
