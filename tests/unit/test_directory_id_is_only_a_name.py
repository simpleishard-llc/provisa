# Copyright (c) 2026 Kenneth Stott
# Canary: 52cacf46-9240-4063-9aac-87813f6bccde
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A user id a directory gives is only a name: whoever holds it has the rights their roles carry.
The gates treat a caller as the one of a deployment with no sign-in only where none is configured
(``_platform_guard.is_unsecured_user``), and nothing else under ``provisa.api`` compares the id.

The application is ``create_app``'s, signing people in from an LDAP directory.
"""

# Requirements: REQ-1265, REQ-1266, REQ-1327, REQ-1337

from __future__ import annotations

import ast
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy import delete, insert, select

import provisa.api.app as app_mod
from provisa.api.admin import _platform_guard as guard
from provisa.api.admin import capabilities, orgs_router
from provisa.api.errors import ApiError
from provisa.auth.wiring import bind_auth_config
from provisa.core.schema_admin import orgs, user_org_memberships
from provisa.core.schema_org import user_role_assignments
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
from tests.unit.test_org_status_audience import (
    PLATFORM,
    TENANT,
    served,  # noqa: F401 -- a fixture
)

#: The word a deployment with no sign-in calls its one caller, and an ordinary name.
WORD, PLAIN = "anonymous", "alice"
AT_DEFAULT = {"x-org-provisa": "default"}


@pytest.fixture
async def as_person(served, directory, monkeypatch):  # noqa: F811
    """Asks as a person the directory names, both of whom are analysts of birch."""
    monkeypatch.setattr(orgs_router, "_spawn_provisioning", lambda *_a: None)
    for who in (WORD, PLAIN):
        await _hold(served, who, ORG, "analyst")
    bind_auth_config(
        app_mod.state,
        {
            "provider": "ldap",
            "assignments_source": "provisa",
            "ldap": {**_where(directory), "user_id_attribute": "uid"},
        },
    )

    async def ask(who: str, method: str, path: str, *, host: str = TENANT, **sent):
        directory.found[_PEOPLE] = [_entry(f"uid={who},{_PEOPLE}", "uid", who), _done(0x65)]
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=served.app, raise_app_exceptions=False),
            base_url=f"http://{host}",
        ) as client:
            return await client.request(method, path, auth=(who, _PASSWORD), **sent)

    return ask


async def _hold(served, who: str, org_id: str, role_id: str) -> None:  # noqa: F811
    """``who`` is a member of ``org_id`` holding ``role_id`` there and nothing else."""
    async with served.platform.acquire() as conn:
        held = await conn.execute_core(
            select(user_org_memberships.c.org_id).where(
                user_org_memberships.c.user_id == who, user_org_memberships.c.org_id == org_id
            )
        )
        if held.fetchone() is None:
            await conn.execute_core(insert(user_org_memberships).values(user_id=who, org_id=org_id))
    async with app_mod.state.org_registry.get(org_id).model_db.acquire() as conn:
        await conn.execute_core(
            delete(user_role_assignments).where(user_role_assignments.c.user_id == who)
        )
        await conn.execute_core(
            insert(user_role_assignments).values(user_id=who, role_id=role_id, domain_id="*")
        )


def _mutation(text: str) -> dict:
    return {"json": {"query": "mutation { %s { success message } }" % text}}


#: One request or more for each kind of gate, none of which an analyst may make.
GATES = {
    "members": ("GET", f"/admin/orgs/{ORG}/members", {}),
    "org settings": ("GET", f"/admin/orgs/{ORG}/settings", {}),
    "rename": ("PUT", f"/admin/orgs/{ORG}", {"json": {"name": "Other"}}),
    "invites": ("GET", "/admin/invites/", {}),
    "platform": ("PUT", "/admin/encryption", {"json": {}}),
    "deployment": ("GET", "/admin/security", {}),
    "security": ("PUT", "/admin/security", {"json": {"mode": "high"}}),
    "traces": ("GET", "/admin/platform/debug-trace", {}),
    "users": ("GET", "/admin/users/", {}),
    "accounts": ("PUT", "/admin/users/lee", {"json": {"display_name": "Other"}}),
    "entitlements": ("GET", "/admin/entitlements/pending", {}),
    "mutation": ("POST", "/admin/graphql", _mutation('deleteDomain(id: "nosuch")')),
    "environment": ("PATCH", f"/admin/orgs/{ORG}/environments/dev", {"json": {"protected": True}}),
    "environments": ("DELETE", f"/admin/orgs/{ORG}/environments/qa", {}),
    "secrets": ("GET", f"/admin/orgs/{ORG}/secrets", {}),
}


@pytest.mark.parametrize("kind", GATES)
async def test_a_gate_answers_both_people_alike(as_person, kind):
    method, path, sent = GATES[kind]
    said = {}
    for who in (PLAIN, WORD):
        answer = await as_person(who, method, path, **sent)
        said[who] = (answer.status_code, answer.text.replace(who, "<who>"))
    assert said[WORD] == said[PLAIN]
    status, text = said[PLAIN]
    if path == "/admin/graphql":
        assert "Missing capability" in text
    else:
        assert status == 403, text


async def test_an_organization_is_created_by_whoever_is_signed_in(as_person, served):  # noqa: F811
    for who in (PLAIN, WORD):
        body = {"json": {"id": f"by{who}", "name": who}}
        answer = await as_person(who, "POST", "/admin/orgs/", host=PLATFORM, **body)
        assert answer.status_code == 200, answer.text
        async with served.platform.acquire() as conn:
            row = await conn.execute_core(select(orgs.c.created_by).where(orgs.c.id == f"by{who}"))
            assert row.fetchone()[0] == who


async def test_a_retry_says_nothing_of_the_organization_to_who_may_not_make_it(as_person):
    for who in (PLAIN, WORD):
        said = set()
        for org in ("cedar", "elm", "nosuch", "default", ORG):
            answer = await as_person(who, "POST", f"/admin/orgs/{org}/retry", host=PLATFORM)
            said.add((answer.status_code, answer.text))
        assert len(said) == 1, said
        assert said.pop()[0] == 403


async def test_a_retry_is_refused_to_a_request_nobody_makes(as_person):
    """Sign-in is configured and the request carries no identity: no gate is open to it."""
    request = SimpleNamespace(state=SimpleNamespace(identity=None), headers={})
    with pytest.raises(ApiError) as refused:
        await orgs_router.retry_provisioning("cedar", request)
    assert refused.value.status_code == 401


@pytest.mark.parametrize("who", [PLAIN, WORD])
async def test_a_platform_administrator_acts_as_one(as_person, served, who):  # noqa: F811
    await _hold(served, who, "default", "platform_admin")
    at = {"host": PLATFORM, "headers": AT_DEFAULT}
    listed = await as_person(who, "GET", "/admin/orgs/", **at)
    assert listed.status_code == 200, listed.text
    assert {"cedar", "elm"} <= {o["id"] for o in listed.json()}
    shown = await as_person(who, "GET", "/admin/security", **at)
    assert shown.status_code == 200, shown.text
    gone = await as_person(who, "POST", "/admin/orgs/nosuch/retry", **at)
    assert (gone.status_code, gone.json()["code"]) == (404, "orgs.not_found")
    built = await as_person(who, "POST", "/admin/orgs/elm/retry", **at)
    assert (built.status_code, built.json()["code"]) == (409, "orgs.retry_not_failed")


@pytest.mark.parametrize("who", [PLAIN, WORD])
async def test_an_org_administrator_acts_as_one(as_person, served, who):  # noqa: F811
    await _hold(served, who, ORG, "org_admin")
    for path in ("members", "settings", "secrets", "environments"):
        answer = await as_person(who, "GET", f"/admin/orgs/{ORG}/{path}")
        assert answer.status_code == 200, (path, answer.text)
    users = await as_person(who, "GET", "/admin/users/")
    assert users.status_code == 200, users.text


async def test_the_boots_own_queries_are_answered_with_sign_in_configured(as_person):
    """They carry no request: the process asks itself, and no gate judges it."""
    capabilities.require_capability(SimpleNamespace(context={}), "org_settings")
    capabilities.require_domain(SimpleNamespace(context={}), "sales")
    nobody = SimpleNamespace(context={"request": SimpleNamespace(state=SimpleNamespace())})
    with pytest.raises(PermissionError):
        capabilities.require_capability(nobody, "org_settings")


@pytest.mark.parametrize("identity", [None, SimpleNamespace(user_id=WORD)])
def test_with_no_sign_in_configured_every_gate_is_open(monkeypatch, identity):
    monkeypatch.setattr(app_mod.state, "auth_middleware_active", False)
    request = SimpleNamespace(state=SimpleNamespace(identity=identity), headers={})
    guard.require_platform_settings(request)
    guard.require_deployment_settings(request)
    guard.require_org_settings(request)
    guard.require_observability(request)
    capabilities.require_capability_request(request, "org_settings")
    capabilities.require_capability(SimpleNamespace(context={"request": request}), "org_settings")
    assert guard.is_anonymous(request)


@pytest.mark.parametrize("identity", [None, SimpleNamespace(user_id=WORD, acting_roles=[])])
def test_with_sign_in_configured_none_is(monkeypatch, identity):
    monkeypatch.setattr(app_mod.state, "auth_middleware_active", True)
    monkeypatch.setattr(guard, "platform_rights", lambda _identity: set())
    request = SimpleNamespace(state=SimpleNamespace(identity=identity), headers={})
    for gate in (
        guard.require_platform_settings,
        guard.require_deployment_settings,
        lambda r: capabilities.require_capability_request(r, "org_settings"),
    ):
        with pytest.raises(ApiError) as refused:
            gate(request)
        assert refused.value.status_code == 403
    assert not guard.is_anonymous(request)


_API = Path(guard.__file__).parents[1]
_NAMES = {"_ANONYMOUS", "ANONYMOUS", "ANONYMOUS_USER"}


def _compares_the_word(node: ast.AST) -> bool:
    """Whether ``node`` compares a value with the word, spelled out or by a constant's name."""
    if not isinstance(node, ast.Compare):
        return False
    return any(
        (isinstance(part, ast.Constant) and part.value == WORD)
        or (isinstance(part, ast.Name) and part.id in _NAMES)
        or (isinstance(part, ast.Attribute) and part.attr in _NAMES)
        for side in (node.left, *node.comparators)
        for part in (side.elts if isinstance(side, (ast.Tuple, ast.List, ast.Set)) else (side,))
    )


def test_one_function_compares_a_user_id_with_the_word():
    found = sorted(
        f"{path.relative_to(_API)}:{node.lineno}"
        for path in _API.rglob("*.py")
        for node in ast.walk(ast.parse(path.read_text()))
        if _compares_the_word(node)
    )
    assert len(found) == 1, found
    assert found[0].startswith("admin/_platform_guard.py:")
