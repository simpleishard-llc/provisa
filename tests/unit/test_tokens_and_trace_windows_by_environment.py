# Copyright (c) 2026 Kenneth Stott
# Canary: b61e0c74-29d5-4f83-a7c2-5e90d8f3416b
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A person's tokens and an org's debug-trace settings, by the environment a request comes from.

A token issued for an environment other than prod lists and revokes the tokens of its own org and
environment (REQ-1503). An org's debug-trace windows and hint roles are kept beside every
environment, so they are asked of prod's roles and assignments (REQ-1539).

The deployment is ``test_environment_rights_by_environment``'s: Lee is an analyst in prod and an
administrator in dev, Boss the reverse. Sam holds one role in both, which carries the org's
rights in dev's definition alone.
"""

# Requirements: REQ-1263, REQ-1327, REQ-1503, REQ-1539, REQ-1910, REQ-2053

from __future__ import annotations

import pytest
from sqlalchemy import insert, select

from provisa.auth.pat import PersonalAccessTokenStore
from provisa.core import trace_scope
from provisa.core.schema_admin import orgs, personal_access_tokens, user_org_memberships
from tests.unit.test_environment_rights_by_environment import (  # noqa: F401 -- the fixture
    ORG,
    _code,
    deployment,
)
from tests.unit.test_org_wide_changes_by_prod import _ask, people  # noqa: F401 -- the fixture

_OTHER = "cedar"
_TRACE = "/admin/platform/debug-trace"


# ── Tokens ──────────────────────────────────────────────────────────────────────────────────────


@pytest.fixture
async def held(deployment):  # noqa: F811
    """Lee's tokens: one for dev and one for prod in each of two orgs. The first org's secrets, by
    environment."""
    async with deployment.platform.acquire() as conn:
        await conn.execute_core(insert(orgs).values(id=_OTHER, name=_OTHER))
        await conn.execute_core(insert(user_org_memberships).values(user_id="lee", org_id=_OTHER))
    for env in ("dev", "prod"):
        await PersonalAccessTokenStore(deployment.platform).issue(
            user_id="lee", org_id=_OTHER, name=f"cedar-{env}", env_name=env, scopes=["analyst"]
        )
    return {
        "dev": await deployment.token("lee", "dev", "org_admin", "analyst"),
        "prod": await deployment.token("lee", "prod", "analyst"),
    }


async def _live(deployment) -> dict[str, str]:  # noqa: F811
    """The hash of every token not revoked, by name."""
    t = personal_access_tokens
    async with deployment.platform.acquire() as conn:
        rows = await conn.execute_core(
            select(t.c.name, t.c.token_hash).where(t.c.revoked_at.is_(None))
        )
        return {name: token_hash for name, token_hash in rows.fetchall()}


async def test_a_token_issued_for_dev_lists_devs_tokens(deployment, held):  # noqa: F811
    answer = await _ask("lee", "GET", "/auth/tokens", app=deployment.app, token=held["dev"])
    assert answer.status_code == 200, answer.text
    assert [row["name"] for row in answer.json()] == ["lee-dev"]


@pytest.mark.parametrize("name", ["lee-prod", "cedar-prod", "cedar-dev"])
async def test_a_token_issued_for_dev_finds_no_token_elsewhere(deployment, held, name):  # noqa: F811
    before = await _live(deployment)
    answer = await _ask(
        "lee", "DELETE", f"/auth/tokens/{before[name]}", app=deployment.app, token=held["dev"]
    )
    assert (answer.status_code, _code(answer)) == (404, "auth.token_not_found"), answer.text
    assert await _live(deployment) == before


async def test_a_token_issued_for_dev_revokes_one_of_devs(deployment, held):  # noqa: F811
    await PersonalAccessTokenStore(deployment.platform).issue(
        user_id="lee", org_id=ORG, name="lee-dev-2", env_name="dev", scopes=["analyst"]
    )
    before = await _live(deployment)
    path = f"/auth/tokens/{before['lee-dev-2']}"
    answer = await _ask("lee", "DELETE", path, app=deployment.app, token=held["dev"])
    assert answer.status_code == 200, answer.text
    assert set(before) - set(await _live(deployment)) == {"lee-dev-2"}


@pytest.mark.parametrize("how", ["session", "session_in_dev", "prod_token", "sandbox_token"])
async def test_a_session_and_a_prod_token_reach_every_environments(
    deployment,  # noqa: F811
    held,
    monkeypatch,
    how,
):
    given: dict = {
        "session": {},
        "session_in_dev": {"served": "dev"},
        "prod_token": {"token": held["prod"]},
        "sandbox_token": {"token": held["dev"]},
    }[how]
    if how == "sandbox_token":
        monkeypatch.setattr("provisa.auth.pat.is_demo_sandbox", lambda org: org == ORG)
    listed = await _ask("lee", "GET", "/auth/tokens", app=deployment.app, **given)
    assert listed.status_code == 200, listed.text
    assert sorted(row["name"] for row in listed.json()) == ["lee-dev", "lee-prod"]
    other = "lee-dev" if how == "prod_token" else "lee-prod"
    path = f"/auth/tokens/{(await _live(deployment))[other]}"
    answer = await _ask("lee", "DELETE", path, app=deployment.app, **given)
    assert answer.status_code == 200, answer.text
    assert other not in await _live(deployment)


# ── Debug-trace windows and hint roles ──────────────────────────────────────────────────────────


@pytest.fixture
async def traced(deployment):  # noqa: F811
    """The org with a role window, a source window and a hint role already set."""
    trace_scope.invalidate()
    for scope, target in (("role", "analyst"), ("source", "sales")):
        await trace_scope.start_window(
            deployment.platform,
            scope=scope,
            org_id=ORG,
            target=target,
            minutes=5,
            created_by="seed",
        )
    await trace_scope.set_hint_permission(
        deployment.platform, ORG, "keeper", True, updated_by="seed"
    )
    yield deployment
    trace_scope.invalidate()


async def _kept(deployment) -> tuple[set[tuple[str, str | None]], list[tuple[str, str]]]:  # noqa: F811
    windows = await trace_scope.list_windows(deployment.platform)
    return (
        {(w.scope, w.target) for w in windows},
        await trace_scope.list_hint_roles(deployment.platform),
    )


async def _acts(deployment) -> dict[str, tuple[str, str, dict | None]]:  # noqa: F811
    """Each act on the org's debug-trace settings, and what it sends."""
    ids = {w.scope: w.id for w in await trace_scope.list_windows(deployment.platform)}
    window = {"org_id": ORG, "target": "approver", "minutes": 5}
    return {
        "list": ("GET", _TRACE, None),
        "open_role": ("POST", f"{_TRACE}/windows", {"scope": "role", **window}),
        "open_source": ("POST", f"{_TRACE}/windows", {"scope": "source", **window}),
        "stop_role": ("DELETE", f"{_TRACE}/windows/{ids['role']}", None),
        "stop_source": ("DELETE", f"{_TRACE}/windows/{ids['source']}", None),
        "permit_hint": (
            "PUT",
            f"{_TRACE}/hint-roles",
            {"org_id": ORG, "role_id": "analyst", "permitted": True},
        ),
        "withdraw_hint": (
            "PUT",
            f"{_TRACE}/hint-roles",
            {"org_id": ORG, "role_id": "keeper", "permitted": False},
        ),
    }


_ACTS = (
    "list",
    "open_role",
    "open_source",
    "stop_role",
    "stop_source",
    "permit_hint",
    "withdraw_hint",
)


@pytest.mark.parametrize("act", _ACTS)
async def test_a_token_issued_for_dev_is_told_the_settings_are_the_orgs(traced, act):
    token = await traced.token("lee", "dev", "org_admin")
    before = await _kept(traced)
    method, path, body = (await _acts(traced))[act]
    answer = await _ask("lee", method, path, app=traced.app, token=token, json=body)
    assert (answer.status_code, _code(answer)) == (403, "orgs.token_addresses_another"), answer.text
    assert await _kept(traced) == before


@pytest.mark.parametrize("who", ["lee", "sam"])
@pytest.mark.parametrize("act", _ACTS)
async def test_an_administrator_of_dev_alone_leaves_the_settings_as_they_are(
    people,  # noqa: F811
    traced,
    act,
    who,
):
    before = await _kept(traced)
    method, path, body = (await _acts(traced))[act]
    answer = await _ask(who, method, path, app=traced.app, served="dev", json=body)
    expected = (
        "debug_trace.org_settings_in_org_required"
        if act.startswith(("open", "permit", "withdraw"))
        else "debug_trace.no_reach"
    )
    assert (answer.status_code, _code(answer)) == (403, expected), answer.text
    assert await _kept(traced) == before


@pytest.mark.parametrize("how", ["session", "session_in_dev", "prod_token"])
async def test_prods_administrator_keeps_the_settings(traced, how):
    """Boss administers prod and is an analyst in dev."""
    given: dict = {
        "session": {},
        "session_in_dev": {"served": "dev"},
        "prod_token": {},
    }[how]
    if how == "prod_token":
        given = {"token": await traced.token("boss", "prod", "org_admin")}
    acts = await _acts(traced)
    for act in _ACTS:
        method, path, body = acts[act]
        answer = await _ask("boss", method, path, app=traced.app, json=body, **given)
        assert answer.status_code == 200, (act, answer.text)
    assert await _kept(traced) == (
        {("role", "approver"), ("source", "approver")},
        [(ORG, "analyst")],
    )
