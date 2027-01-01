# Copyright (c) 2026 Kenneth Stott
# Canary: 3a9e6c14-8d27-4b50-9f13-c7d2e85a0b69
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Each environment answers for itself (REQ-1539): a change to an environment asks the roles and
the assignments of the environment it changes, whichever one serves the request.

The application is ``create_app``'s: its sign-in, its organization and environment routing and its
guards, over one PostgreSQL holding the platform registry and, for one organization, prod, dev and
qa, each with its own roles and assignments.
"""

# Requirements: REQ-1504, REQ-1528, REQ-1539, REQ-2465

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import bcrypt
import httpx
import pytest
from fastapi import Request
from sqlalchemy import insert, select

from provisa.api import data_change_commands
from provisa.api.admin import (  # noqa: F401 -- each binds the app's state as it is imported
    bi_discovery,
    discovery,
    environments_router,
    fakes_router,
    profiler_checks_router,
    profiler_router,
    regulation_checks_router,
    synthetic_router,
    table_profile_router,
)
from provisa.api.admin.capabilities import _resolved_capabilities
from provisa.api.admin.env_rights import rights_in
from provisa.api.app import AppState
from provisa.api.mcp import server
from provisa.api.org_runtime import OrgRuntime, runtime_key
from provisa.auth.models import AuthIdentity
from provisa.auth.pat import PersonalAccessTokenStore
from provisa.auth.wiring import bind_auth_config
from provisa.core import env_approvals, org_files
from provisa.core.database import Database
from provisa.core.db import apply_tenancy_role_grants, init_schema
from provisa.core.environments import org_schema
from provisa.core.request_context import serving
from provisa.core.schema_admin import environments, local_users, orgs, user_org_memberships
from provisa.core.schema_org import roles as roles_table
from provisa.core.schema_org import user_role_assignments
from provisa.security.inheritance import flatten_role_dicts
from tests.pg_control_plane import SCHEMA_SQL
from tests.unit.test_agents_definition import _load_model

ORG = "birch"
ENVS = ("prod", "dev", "qa")
PEOPLE = ("ada", "boss", "kit", "lee")
_PASSWORD = "a-test-password"

_SWITCHES = ["usage", "environment_switch"]
_MANAGES = [*_SWITCHES, "environment_management", "environment_data", "agent_rw"]
#: The one role each environment defines for itself: a manager in dev, a reader in prod and qa.
#: A second role manages in each and defines agents in dev alone.
_KEEPER = {"prod": _SWITCHES, "dev": _MANAGES, "qa": _SWITCHES}
_APPROVER = {
    "prod": [*_SWITCHES, "environment_management"],
    "dev": _MANAGES,
    "qa": [*_SWITCHES, "environment_management"],
}

#: Every act that changes the environment named in its path, and what it sends.
ACTS: dict[str, tuple[str, str, dict | None]] = {
    "patch": ("PATCH", "/{env}", {"protected": False}),
    "delete": ("DELETE", "/{env}", None),
    "deploy": ("POST", "/{env}/deploy", {"ref": "dev", "message": "m"}),
    "undo": ("POST", "/{env}/undo", None),
    "redo": ("POST", "/{env}/redo", None),
    "pull": ("POST", "/{env}/pull", None),
    "push": ("POST", "/{env}/push", None),
    "rebuild": ("POST", "/{env}/rebuild", None),
    "review": ("POST", "/{env}/review", {"title": "t"}),
    "data": ("PATCH", "/{env}/data", {"data_mode": "unbound"}),
    "recopy": ("POST", "/{env}/sources/recopy", {}),
    "reset": ("POST", "/{env}/mutations/reset", None),
}
REFUSED = (403, "environments.capability_required")
#: The answer to a token issued for another environment than the one its request changes.
ELSEWHERE = (403, "environments.token_addresses_another")


class _Deployment:
    def __init__(self, app: Any, platform: Database, stores: dict[str, Database]) -> None:
        self.app, self.platform, self.stores = app, platform, stores

    async def ask(
        self,
        who: str,
        method: str,
        path: str,
        *,
        served: str | None = None,
        token: str | None = None,
        role: str | None = None,
        json: dict | None = None,
    ) -> tuple[int, Any]:
        """``who``'s answer to a request served by ``served``, with a password or a ``token``."""
        headers = {} if served is None else {"x-provisa-env": served}
        if role is not None:
            headers["X-Provisa-Role"] = role
        if token is not None:
            headers["Authorization"] = f"Bearer {token}"
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app, raise_app_exceptions=False),
            base_url=f"http://{ORG}.provisa.org",
        ) as client:
            answer = await client.request(
                method,
                f"/admin/orgs/{ORG}/environments{path}",
                headers=headers,
                json=json,
                auth=None if token is not None else (who, _PASSWORD),
            )
        return answer.status_code, answer

    async def token(self, who: str, env: str, *scopes: str) -> str:
        secret, _row = await PersonalAccessTokenStore(self.platform).issue(
            user_id=who, org_id=ORG, name=f"{who}-{env}", env_name=env, scopes=list(scopes)
        )
        return secret

    async def proposed(self, target: str, *, by: str = "boss") -> int:
        row = await env_approvals.request_merge(
            self.platform,
            self.stores["prod"],
            ORG,
            source_env="dev",
            target_env=target,
            requested_by=by,
        )
        return row["id"]

    async def state_of(self, request_id: int) -> str:
        row = await env_approvals.get_request(self.platform, ORG, request_id)
        assert row is not None
        return row["state"]

    async def protected(self, env: str) -> bool:
        async with self.platform.acquire() as conn:
            held = await conn.execute_core(
                select(environments.c.protected).where(
                    environments.c.org_id == ORG, environments.c.name == env
                )
            )
            return held.fetchone()[0]


def _code(answer: httpx.Response) -> str | None:
    body = answer.json()
    return body.get("code") if isinstance(body, dict) else None


@pytest.fixture
async def deployment(control_plane, monkeypatch, tmp_path):
    from opentelemetry.sdk.resources import Resource

    import provisa.api.app as app_mod
    from provisa.api import otel_setup

    config = tmp_path / "provisa.yaml"
    config.write_text("{}\n")
    monkeypatch.setenv("PROVISA_CONFIG", str(config))
    monkeypatch.setenv("VITE_ORG_BASE_DOMAIN", "provisa.org")
    otel_setup._process_tracer_provider(
        otel_setup._trace_detail_sampler(1.0), Resource.create({"service.name": "provisa"})
    )
    monkeypatch.setenv("OTEL_SDK_DISABLED", "true")

    monkeypatch.setenv("PROVISA_DATA_DIR", str(tmp_path))
    await org_files.prepare(ORG)
    platform = control_plane.platform
    stores: dict[str, Database] = {}
    for env in ENVS:
        schema = org_schema(ORG, env)
        store = Database(
            control_plane.engine(f"{control_plane.url}?options=-csearch_path%3D{schema}"),
            name="org-model",
            search_path=schema,
        )
        await init_schema(store, SCHEMA_SQL, org_id=ORG, env=env)
        await apply_tenancy_role_grants(store, ORG, multitenancy=True, env=env)
        stores[env] = store

    password = bcrypt.hashpw(_PASSWORD.encode(), bcrypt.gensalt(4)).decode()
    async with platform.acquire() as conn:
        await conn.execute_core(insert(orgs).values(id=ORG, name=ORG))
        await conn.execute_core(
            insert(environments).values(
                [
                    {"org_id": ORG, "name": "prod", "parent": None, "data_mode": None},
                    {"org_id": ORG, "name": "dev", "parent": "prod", "data_mode": "inherit"},
                    {"org_id": ORG, "name": "qa", "parent": "prod", "data_mode": "inherit"},
                ]
            )
        )
        for who in PEOPLE:
            await conn.execute_core(
                insert(local_users).values(id=who, username=who, password_hash=password)
            )
            await conn.execute_core(insert(user_org_memberships).values(user_id=who, org_id=ORG))
    # Who is assigned what, where.
    assigned = {
        "prod": {"ada": ["keeper"], "boss": ["org_admin"], "kit": ["approver"], "lee": ["analyst"]},
        "dev": {
            "ada": ["keeper", "org_admin"],
            "boss": ["analyst"],
            "kit": ["approver"],
            "lee": ["analyst", "org_admin"],
        },
        "qa": {"ada": ["keeper"], "boss": ["org_admin"], "kit": ["approver"]},
    }
    for env, store in stores.items():
        async with store.acquire() as conn:
            for role_id, rights in (("keeper", _KEEPER[env]), ("approver", _APPROVER[env])):
                await conn.execute_core(
                    insert(roles_table).values(
                        id=role_id, description="t", capabilities=rights, domain_access=["*"]
                    )
                )
            for who, held in assigned[env].items():
                for role_id in held:
                    await conn.execute_core(
                        insert(user_role_assignments).values(
                            user_id=who, role_id=role_id, domain_id="*"
                        )
                    )

    state = AppState()
    state.org_id = "default"
    state.multitenancy = True
    state.config = SimpleNamespace(multitenancy=True, default_org_id=None)
    state.admin_db = platform
    monkeypatch.setattr(app_mod, "state", state)
    for org_id, env, store in (
        ("default", "prod", control_plane.org()),
        *((ORG, env, store) for env, store in stores.items()),
    ):
        key = runtime_key(org_id, env)
        runtime = state.org_registry.get(key)
        if runtime is None:
            runtime = OrgRuntime(org_id=org_id, env=env)
            state.org_registry._runtimes[key] = runtime
        runtime.model_db = store
        async with store.acquire() as conn:
            rows = (await conn.execute_core(select(roles_table))).fetchall()
        runtime.roles = {r["id"]: r for r in flatten_role_dicts([dict(r._mapping) for r in rows])}
        runtime.settings_overrides = {"derived_roles": []}
    app = app_mod.create_app()
    bind_auth_config(state, {"provider": "basic", "assignments_source": "provisa"})
    return _Deployment(app, platform, stores)


@pytest.mark.parametrize("act", ACTS)
async def test_the_definitions_asked_are_those_of_the_environment_changed(deployment, act):
    """Served by dev, where the role manages, a change to prod is judged as prod defines it."""
    method, path, body = ACTS[act]
    status, answer = await deployment.ask(
        "ada", method, path.format(env="prod"), served="dev", json=body
    )
    assert (status, _code(answer)) == REFUSED, answer.text


@pytest.mark.parametrize("act", ACTS)
async def test_the_assignments_asked_are_those_of_the_environment_changed(deployment, act):
    """A token issued for dev acts as the administrator its owner is there, and nowhere else."""
    token = await deployment.token("ada", "dev", "org_admin")
    method, path, body = ACTS[act]
    status, answer = await deployment.ask(
        "ada", method, path.format(env="prod"), token=token, json=body
    )
    assert (status, _code(answer)) == REFUSED, answer.text


@pytest.mark.parametrize("how", ["header", "token"])
async def test_a_request_is_decided_by_the_environment_it_changes(deployment, how):
    held = await deployment.proposed("prod")
    given: dict = {"served": "dev"}
    if how == "token":
        given = {"token": await deployment.token("ada", "dev", "org_admin")}
    path = f"/-/merge-requests/{held}/decide"
    for approve in (True, False):
        status, answer = await deployment.ask(
            "ada", "POST", path, json={"approve": approve}, **given
        )
        assert (status, _code(answer)) == REFUSED, answer.text
    assert await deployment.state_of(held) == env_approvals.REQUESTED

    status, answer = await deployment.ask(
        "kit", "POST", path, served="dev", json={"approve": False, "note": "no"}
    )
    assert status == 200, answer.text
    assert await deployment.state_of(held) == env_approvals.REJECTED


async def test_a_request_the_org_does_not_hold_is_told_to_its_administrator_alone(deployment):
    path = "/-/merge-requests/999/decide"
    status, answer = await deployment.ask("ada", "POST", path, served="dev", json={"approve": True})
    assert (status, _code(answer)) == REFUSED, answer.text
    status, answer = await deployment.ask("boss", "POST", path, json={"approve": True})
    assert status == 404, answer.text


async def test_a_merge_that_lands_at_once_asks_its_target_and_a_proposal_does_not(deployment):
    merge = {"from_env": "dev", "message": "done"}
    status, answer = await deployment.ask("ada", "POST", "/qa/merge", served="dev", json=merge)
    assert (status, _code(answer)) == REFUSED, answer.text
    # prod waits for an approval, so the merge is proposed: that asks the source alone (REQ-1504).
    status, answer = await deployment.ask("ada", "POST", "/prod/merge", served="dev", json=merge)
    assert status == 200, answer.text
    assert answer.json()["requires_approval"] is True


async def test_an_agent_is_approved_by_one_who_may_define_it_there(deployment, monkeypatch):
    await _load_model(deployment.stores["prod"], monkeypatch, agents=[])
    await _load_model(deployment.stores["dev"], monkeypatch)
    held = await deployment.proposed("prod")
    status, answer = await deployment.ask(
        "kit", "POST", f"/-/merge-requests/{held}/decide", served="dev", json={"approve": True}
    )
    assert (status, _code(answer)) == (403, "agents.change_not_permitted"), answer.text
    assert await deployment.state_of(held) == env_approvals.REQUESTED


async def test_the_right_held_there_is_enough_wherever_the_request_is_served(deployment):
    """Boss administers prod and is an analyst in dev; ada manages dev and reads prod."""
    status, answer = await deployment.ask(
        "boss", "PATCH", "/prod", served="dev", json={"protected": True}
    )
    assert status == 200, answer.text
    assert await deployment.protected("prod") is True
    for served in (None, "dev"):
        status, answer = await deployment.ask(
            "ada", "PATCH", "/dev", served=served, json={"protected": True}
        )
        assert status == 200, answer.text
    assert await deployment.protected("dev") is True
    status, answer = await deployment.ask("boss", "PATCH", "/dev", json={"protected": False})
    assert (status, _code(answer)) == REFUSED, answer.text
    assert await deployment.protected("dev") is True


@pytest.mark.parametrize("served", [None, "dev"])
async def test_a_role_assigned_in_the_environment_changed_alone_is_enough_there(deployment, served):
    """Lee is an analyst in prod and administers dev: the request acts as what Lee holds in the
    environment changed, or as the role it names."""
    body = {"protected": True}
    status, answer = await deployment.ask("lee", "PATCH", "/dev", served=served, json=body)
    assert status == 200, answer.text
    for path, role in (("/dev", "analyst"), ("/prod", None)):
        status, answer = await deployment.ask(
            "lee", "PATCH", path, served=served, role=role, json=body
        )
        assert (status, _code(answer)) == REFUSED, answer.text


async def test_a_token_acts_as_its_first_scope_held_in_the_environment_changed(deployment):
    body = {"protected": True}
    token = await deployment.token("lee", "dev", "analyst", "org_admin")
    status, answer = await deployment.ask("lee", "PATCH", "/dev", token=token, json=body)
    assert (status, _code(answer)) == REFUSED, answer.text
    status, answer = await deployment.ask(
        "lee", "PATCH", "/dev", token=token, role="org_admin", json=body
    )
    assert status == 200, answer.text


@pytest.mark.parametrize(
    ("role", "manages"), [("analyst", False), ("org_admin", True), ("meta:analyst+org_admin", True)]
)
async def test_a_tool_call_acts_there_as_the_role_it_acts_as(deployment, role, manages):
    """An MCP call has no HTTP request: the one it hands an admin route names its role."""
    identity = AuthIdentity(
        user_id="lee", email=None, display_name=None, roles=["analyst"], raw_claims={}
    )
    named = server._request_identity.set(identity)
    may_name = server._request_may_name.set(["analyst", "org_admin"])
    org = server._request_org_id.set(ORG)
    try:
        with serving(ORG, "prod"):
            held = await rights_in(server._capability_request(role), ORG, "dev")
            assert (
                "environment_management" in _resolved_capabilities(held.identity, held)
            ) is manages
    finally:
        server._request_org_id.reset(org)
        server._request_may_name.reset(may_name)
        server._request_identity.reset(named)


async def _created(deployment, env: str, who: str) -> None:
    async with deployment.platform.acquire() as conn:
        await conn.execute_core(
            environments.update().where(environments.c.name == env).values(created_by=who)
        )


@pytest.mark.parametrize("served", [None, "dev"])
async def test_an_owner_acts_as_the_roles_held_in_the_environment_owned(deployment, served):
    """REQ-1528 (amended 2026-11-14): Lee holds two roles in dev, which Lee created, and acts as
    both by naming none. Holding both in prod too, the sign-in lets Lee name either: one named
    alone is that role there, whichever environment serves the request."""
    await _created(deployment, "dev", "lee")
    merge = {"from_env": "dev", "message": "done"}
    status, answer = await deployment.ask("lee", "POST", "/prod/merge", served=served, json=merge)
    assert status == 200, answer.text
    await _assigned(deployment, "prod", "lee", "org_admin")
    status, answer = await deployment.ask(
        "lee", "POST", "/prod/merge", served=served, role="analyst", json=merge
    )
    assert (status, _code(answer)) == REFUSED, answer.text


async def _assigned(deployment, env: str, who: str, role: str) -> None:
    async with deployment.stores[env].acquire() as conn:
        await conn.execute_core(
            insert(user_role_assignments).values(user_id=who, role_id=role, domain_id="*")
        )


@pytest.fixture
def commanded(deployment, monkeypatch):
    """A route that runs a command as the role its request acts as, and answers whether the
    command's caller has the rights owning the environment confers."""
    from provisa.api.app import state
    from provisa.core import control_plane_id

    monkeypatch.setattr(control_plane_id, "current", lambda: "cp")
    for env in ENVS:
        with serving(ORG, env):
            for role in state.roles:
                state.contexts[role] = object()

    async def _command(request: Request) -> dict:
        caller = (await data_change_commands.caller_request(state, request.state.role)).state
        return {
            "command": "create_view" in _resolved_capabilities(caller.identity, state),
            "route": "create_view" in _resolved_capabilities(request.state.identity, state),
        }

    deployment.app.add_api_route("/admin/commanded", _command)
    deployment.app.router.routes.insert(0, deployment.app.router.routes.pop())

    async def _ask(path: str, who: str, served: str | None, role: str | None = None) -> Any:
        headers = {} if served is None else {"x-provisa-env": served}
        if role is not None:
            headers["X-Provisa-Role"] = role
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=deployment.app, raise_app_exceptions=False),
            base_url=f"http://{ORG}.provisa.org",
        ) as client:
            answer = await client.get(path, headers=headers, auth=(who, _PASSWORD))
        assert answer.status_code == 200, answer.text
        return answer.json()

    return _ask


@pytest.mark.parametrize("served", [None, "dev"])
async def test_an_owner_naming_every_role_they_are_told_of_acts_as_all(
    deployment, commanded, served
):
    """Lee holds the analyst in prod, and org_admin beside it in dev, which Lee created. The UI
    names every role /auth/me tells of: the sign-in lets Lee name no other."""
    await _created(deployment, "dev", "lee")
    told = [a["role_id"] for a in (await commanded("/auth/me", "lee", served))["assignments"]]
    assert told == ["analyst"]
    status, answer = await deployment.ask(
        "lee",
        "POST",
        "/prod/merge",
        served=served,
        role=",".join(told),
        json={"from_env": "dev", "message": "done"},
    )
    assert status == 200, answer.text
    owns = served == "dev"
    assert await commanded("/admin/commanded", "lee", served, ",".join(told)) == {
        "command": owns,
        "route": owns,
    }


@pytest.mark.parametrize(("role", "owns"), [(None, True), ("keeper", True), ("analyst", False)])
async def test_a_request_acting_as_the_default_role_has_the_owners_rights(
    deployment, commanded, monkeypatch, role, owns
):
    """Roles from claims: a caller who names none acts as the default role, which the claims do not
    name, and as all they hold. One who picks one of several has that role's rights alone."""
    from provisa.api.app import state
    from provisa.auth.providers.basic import BasicAuthProvider

    await _created(deployment, "dev", "ada")
    bind_auth_config(
        state, {"provider": "basic", "assignments_source": "claims", "default_role": "analyst"}
    )
    identity_of = BasicAuthProvider._identity

    def _claiming(row: Any) -> AuthIdentity:
        identity = identity_of(row)
        identity.roles = ["keeper"] if role != "analyst" else ["keeper", "analyst"]
        return identity

    monkeypatch.setattr(BasicAuthProvider, "_identity", staticmethod(_claiming))
    assert await commanded("/admin/commanded", "ada", "dev", role) == {
        "command": owns,
        "route": owns,
    }


async def test_an_owners_one_role_there_is_every_role_though_they_hold_more_elsewhere(deployment):
    await _created(deployment, "qa", "ada")
    await _assigned(deployment, "prod", "ada", "analyst")
    status, answer = await deployment.ask(
        "ada",
        "POST",
        "/prod/merge",
        role="keeper",
        json={"from_env": "qa", "message": "done"},
    )
    assert status == 200, answer.text


@pytest.mark.parametrize(("role", "owns"), [("analyst", False), ("meta:analyst+org_admin", True)])
async def test_a_command_served_by_prod_has_the_owners_rights_as_every_role_there(
    deployment, source, role, owns
):
    """A command's caller is settled for the environment serving it, and may change another."""
    from provisa.api.app import state
    from provisa.audit.context import audit_identity_scope
    from provisa.auth.derived_roles import principal_scope

    await _created(deployment, "dev", "lee")
    identity = _caller("lee", ["analyst", "org_admin"])
    with (
        serving(ORG, "prod"),
        audit_identity_scope("lee", "pgwire"),
        principal_scope(state, identity, role),
    ):
        for member in ("analyst", "org_admin", role):
            state.contexts[member] = object()
        request = await data_change_commands.caller_request(state, role)
        held = await rights_in(request, ORG, "dev")
    assert held.identity.env_capabilities
    assert bool(held.identity.owner_rights) is owns


async def test_owning_the_serving_environment_gives_nothing_in_another(deployment):
    async with deployment.platform.acquire() as conn:
        await conn.execute_core(
            environments.update().where(environments.c.name == "qa").values(created_by="ada")
        )
    # The owner acts in it, and its merge proposal needs no right over prod.
    status, answer = await deployment.ask(
        "ada", "POST", "/prod/merge", served="qa", json={"from_env": "qa", "message": "done"}
    )
    assert status == 200, answer.text
    status, answer = await deployment.ask(
        "ada", "POST", "/prod/deploy", served="qa", json={"ref": "qa", "message": "m"}
    )
    assert (status, _code(answer)) == REFUSED, answer.text
    # Deleting it takes a right a role gives its owner there, which this one does not.
    status, answer = await deployment.ask("ada", "DELETE", "/qa", served="qa")
    assert (status, _code(answer)) == REFUSED, answer.text


async def test_one_who_is_no_member_of_the_org_is_refused(deployment):
    async with deployment.platform.acquire() as conn:
        await conn.execute_core(
            user_org_memberships.delete().where(user_org_memberships.c.user_id == "ada")
        )
    status, _answer = await deployment.ask("ada", "PATCH", "/prod", json={"protected": False})
    assert status == 403


async def _not_serving(*_args: Any, **_kwargs: Any) -> str:
    """The refresh of an environment no runtime serves here: nothing to rebuild."""
    return "none"


# -- a token addresses the environment it was issued for (REQ-1503) --------------------------------


@pytest.mark.parametrize("act", ACTS)
async def test_a_token_changes_no_environment_but_its_own(deployment, act):
    """Boss administers prod and qa, and a token of prod's changes nothing in qa."""
    method, path, body = ACTS[act]
    token = await deployment.token("boss", "prod", "org_admin")
    status, answer = await deployment.ask(
        "boss", method, path.format(env="qa"), token=token, json=body
    )
    assert (status, _code(answer)) == ELSEWHERE, answer.text


async def test_a_token_manages_the_environment_it_was_issued_for(deployment):
    body = {"protected": True}
    for env, other in (("dev", "prod"), ("prod", "dev"), ("qa", "dev")):
        token = await deployment.token("kit", env, "approver")
        status, answer = await deployment.ask("kit", "PATCH", f"/{env}", token=token, json=body)
        assert status == 200, answer.text
        status, answer = await deployment.ask("kit", "PATCH", f"/{other}", token=token, json=body)
        assert (status, _code(answer)) == ELSEWHERE, answer.text
        status, answer = await deployment.ask("kit", "PATCH", f"/{other}", served=env, json=body)
        assert status == 200, answer.text


async def test_a_sandbox_token_changes_any_environment_of_its_sandbox(deployment, monkeypatch):
    monkeypatch.setattr("provisa.auth.pat.is_demo_sandbox", lambda org_id: org_id == ORG)
    token = await deployment.token("kit", "dev", "approver")
    status, answer = await deployment.ask(
        "kit", "PATCH", "/qa", token=token, json={"protected": True}
    )
    assert status == 200, answer.text


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("POST", "", {"name": "mine", "data_mode": "unbound"}),
        ("GET", "/-/repo-integration", None),
        ("PUT", "/-/repo-integration", {"remote": None}),
        ("GET", "/-/repo/history?ref=prod", None),
        ("GET", "/-/repo/files?ref=prod", None),
    ],
)
async def test_an_act_on_the_organization_takes_a_token_of_prod(deployment, method, path, body):
    token = await deployment.token("kit", "dev", "approver")
    status, answer = await deployment.ask("kit", method, path, token=token, json=body)
    assert (status, _code(answer)) == ELSEWHERE, answer.text


async def test_a_token_decides_requests_into_its_own_environment_alone(deployment):
    held = await deployment.proposed("prod")
    path, no = f"/-/merge-requests/{held}/decide", {"approve": False, "note": "no"}
    token = await deployment.token("kit", "dev", "approver")
    status, answer = await deployment.ask("kit", "POST", path, token=token, json=no)
    assert (status, _code(answer)) == ELSEWHERE, answer.text
    assert await deployment.state_of(held) == env_approvals.REQUESTED
    token = await deployment.token("kit", "prod", "approver")
    status, answer = await deployment.ask("kit", "POST", path, token=token, json=no)
    assert status == 200, answer.text


async def test_owning_another_environment_does_not_open_it_to_a_token(deployment):
    async with deployment.platform.acquire() as conn:
        await conn.execute_core(
            environments.update().where(environments.c.name == "qa").values(created_by="ada")
        )
    token = await deployment.token("ada", "dev", "keeper")
    for method, path, body in (
        ("POST", "/qa/deploy", {"ref": "qa", "message": "m"}),
        ("POST", "/qa/rebuild", None),
        ("POST", "/qa/push", None),
    ):
        status, answer = await deployment.ask("ada", method, path, token=token, json=body)
        assert (status, _code(answer)) == ELSEWHERE, answer.text


async def test_deleting_an_owned_environment_takes_a_token_of_it(deployment):
    async with deployment.platform.acquire() as conn:
        await conn.execute_core(
            environments.update().where(environments.c.name == "qa").values(created_by="ada")
        )
    async with deployment.stores["qa"].acquire() as conn:
        await conn.execute_core(
            roles_table.update()
            .where(roles_table.c.id == "keeper")
            .values(capabilities=[*_SWITCHES, "environment_owned_management"])
        )
    token = await deployment.token("ada", "dev", "keeper")
    status, answer = await deployment.ask("ada", "DELETE", "/qa", token=token)
    assert (status, _code(answer)) == ELSEWHERE, answer.text


async def test_a_token_proposes_from_its_environment_and_lands_in_it(deployment, monkeypatch):
    """Proposing changes nothing in prod; a merge that lands at once changes its target."""
    monkeypatch.setattr(environments_router, "_refresh", _not_serving)
    merge = {"from_env": "dev", "message": "done"}
    dev = await deployment.token("kit", "dev", "approver")
    status, answer = await deployment.ask("kit", "POST", "/prod/merge", token=dev, json=merge)
    assert status == 200, answer.text
    assert answer.json()["requires_approval"] is True
    status, answer = await deployment.ask(
        "kit", "GET", "/prod/merge-preview?from_env=dev", token=dev
    )
    assert status == 200, answer.text
    status, answer = await deployment.ask("kit", "POST", "/qa/merge", token=dev, json=merge)
    assert (status, _code(answer)) == ELSEWHERE, answer.text

    qa = await deployment.token("kit", "qa", "approver")
    status, answer = await deployment.ask("kit", "POST", "/qa/merge", token=qa, json=merge)
    assert status == 200, answer.text
    assert answer.json()["applied"] is True
    # Retiring the source changes it too, and a merge between two others is neither's.
    retiring = {**merge, "retire_source": True}
    status, answer = await deployment.ask("kit", "POST", "/qa/merge", token=qa, json=retiring)
    assert (status, _code(answer)) == ELSEWHERE, answer.text
    status, answer = await deployment.ask("kit", "POST", "/prod/merge", token=qa, json=merge)
    assert (status, _code(answer)) == ELSEWHERE, answer.text


# -- a deploy reads the branch it names (REQ-1524) -------------------------------------------------


async def test_a_deploy_of_another_environments_branch_asks_to_browse_it(deployment):
    """Ada manages dev and only reads qa; kit manages both."""
    deploy = {"ref": "qa", "message": "m", "dry_run": True}
    status, answer = await deployment.ask("ada", "POST", "/dev/deploy", served="dev", json=deploy)
    assert (status, _code(answer)) == REFUSED, answer.text
    assert answer.json()["params"]["env"] == "qa"
    # Kit may browse it, signed in or with the token of the environment changed: the branch is
    # then looked for, and this repository has none by the name.
    token = await deployment.token("kit", "dev", "approver")
    for given in ({"served": "dev"}, {"token": token}):
        status, answer = await deployment.ask("kit", "POST", "/dev/deploy", json=deploy, **given)
        assert (status, _code(answer)) == (404, "environments.unknown_ref"), answer.text
    # Its own branch, a commit and a remote's branch name no other environment.
    for ref in ("dev", "a" * 40, "origin/main"):
        status, answer = await deployment.ask(
            "ada", "POST", "/dev/deploy", served="dev", json={**deploy, "ref": ref}
        )
        assert status != 403, answer.text


# -- the environment commands ----------------------------------------------------------------------

COMMANDS = {
    "environment_reset_mutations": {},
    "environment_recopy_sources": {"sources": None},
    "environment_generate_model": {"runs": None, "seed": 1, "scale": 1.0, "digest": None},
}


async def _command(
    deployment, name: str, env: str, role: str, identity: AuthIdentity, served: str
) -> str:
    """What the command answers: "done", or the code it is refused with."""
    import provisa.api.app as app_mod
    from provisa.api.errors import ApiError
    from provisa.audit.context import audit_identity_scope
    from provisa.auth.derived_roles import principal_scope

    state = app_mod.state
    with (
        serving(ORG, served),
        audit_identity_scope(identity.user_id, "http"),
        principal_scope(state, identity, role),
    ):
        state.contexts[role] = object()  # the runtime serving the call has a schema for the role
        try:
            await getattr(data_change_commands, name)({"env": env, **COMMANDS[name]}, state, role)
        except ApiError as refused:
            return refused.code
    return "done"


def _caller(who: str, roles: list[str], *, token_of: str | None = None) -> AuthIdentity:
    """``who`` as the sign-in resolved them: by password, or by a token of one environment."""
    pat = token_of is not None
    return AuthIdentity(
        user_id=who,
        email=None,
        display_name=None,
        roles=list(roles),
        acting_roles=list(roles),
        active_org_id=ORG,
        raw_claims={"scopes": list(roles), "token_name": "t"} if pat else {},
        credential="pat" if pat else None,
        credential_env=token_of,
        owner_roles=list(roles) if pat else None,
    )


@pytest.fixture(params=["claims", "provisa"])
def source(request, deployment):
    import provisa.api.app as app_mod

    app_mod.state.auth_config = {
        **(app_mod.state.auth_config or {}),
        "assignments_source": request.param,
    }
    return request.param


#: What each command answers a caller who may give it, in an environment of inherited data.
ALLOWED = {
    "environment_reset_mutations": "done",
    "environment_recopy_sources": "done",
    "environment_generate_model": "environments.not_synthetic",
}


@pytest.mark.parametrize("name", COMMANDS)
async def test_a_command_works_for_a_token(deployment, source, name):
    """Boss administers qa, and prod, whose rows a recopy of qa's sources shows."""
    identity = _caller("boss", ["org_admin"], token_of="qa")
    assert await _command(deployment, name, "qa", "org_admin", identity, "qa") == ALLOWED[name]


@pytest.mark.parametrize("name", COMMANDS)
async def test_a_command_changes_no_environment_but_the_tokens(deployment, source, name):
    """Boss changes qa from prod signed in, and not with a token of prod's."""
    session = _caller("boss", ["org_admin"])
    assert await _command(deployment, name, "qa", "org_admin", session, "prod") == ALLOWED[name]
    token = _caller("boss", ["org_admin"], token_of="prod")
    got = await _command(deployment, name, "qa", "org_admin", token, "prod")
    assert got == ELSEWHERE[1]


@pytest.mark.parametrize("name", COMMANDS)
@pytest.mark.parametrize("token_of", [None, "qa"])
async def test_a_command_acts_as_several_roles_together(deployment, source, name, token_of):
    identity = _caller("boss", ["analyst", "developer"], token_of=token_of)
    got = await _command(deployment, name, "qa", "meta:analyst+developer", identity, "qa")
    assert got == "auth.missing_capability"
    identity = _caller("boss", ["analyst", "org_admin"], token_of=token_of)
    got = await _command(deployment, name, "qa", "meta:analyst+org_admin", identity, "qa")
    assert got == ALLOWED[name]
