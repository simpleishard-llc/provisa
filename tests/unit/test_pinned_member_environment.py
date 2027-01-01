# Copyright (c) 2026 Kenneth Stott
# Canary: 3f0c9a51-6b7e-4d1a-9e24-8c5d2f71a0b6
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A member pinned to an environment is given that environment's attributes and derived roles,
on every protocol, when the request names no environment (REQ-1596, REQ-1382, REQ-2057, REQ-2440).

The pinned environment is the one that serves the request, so what a row filter reads of the
person (their attributes) and the derived roles those attributes make them hold come from the
same environment, never production's, and never another org's. The middleware reads the pin once
a request."""

from __future__ import annotations

import asyncio
import contextlib
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import Request
from fastapi.testclient import TestClient

import provisa.auth.middleware as mw
from provisa.api import env_routing as er
from provisa.auth.models import AuthIdentity
from provisa.core.request_context import current_env, current_session_vars
from tests.unit.test_auth_middleware_multitenancy import _Pool, _Provider, _auth_in, _make_app

_USER = "u1"
#: What each environment of the org records of the person's area; the deployment org's own
#: runtime records ROOT-ORG, so a read made in the wrong org shows.
_AREA = {"prod": "US", "sbx": "SBX"}
#: The org declares ``area`` a derived role in the pinned environment only, so a derived role
#: read from production's declarations shows as none.
_DECLARED = {"prod": [], "sbx": [{"attribute": "area", "description": "Area"}]}
_SBX_DERIVED = ["area", "area__SBX"]
_ROLES = {
    "analyst": {"id": "analyst", "capabilities": ["usage"]},
    "steward": {"id": "steward", "capabilities": ["usage"]},
}

# --- HTTP ----------------------------------------------------------------------------------------


@pytest.fixture
def http(monkeypatch, serve_deployment_org):
    """``ask(multitenant, source, pin)``: one request naming no environment, answered with the
    area and derived roles it was given, the environment that serves it, the runtimes built and
    the membership reads the middleware made."""
    from provisa.api.app import state
    from provisa.api.org_runtime import OrgRuntime, runtime_key

    def ask(
        *, multitenant: bool, source: str, pin: str | None, roles: tuple[str, ...] = ("analyst",)
    ) -> dict[str, Any]:
        serve_deployment_org("root" if multitenant else "acme")
        # The runtimes below go in a copy of the registry's, put back when the test ends, before
        # the org id is (monkeypatch undoes its attributes newest first, and every attribute before
        # any item): the deployment org's own runtime, moved to this org's key just above, holds
        # the deployment's cache store, and replaced in place it was lost to every later test of
        # the worker.
        monkeypatch.setattr(state.org_registry, "_runtimes", dict(state.org_registry._runtimes))
        for org in ("root", "acme"):
            for env, area in _AREA.items():
                # The deployment's own runtime is the one served as "root" or "acme" here
                # (serve_deployment_org): given the org's values, and put back at teardown,
                # never replaced, so the tests after this one keep the deployment's stores.
                key = runtime_key(org, env)
                rt = state.org_registry._runtimes.get(key)
                if rt is None:
                    rt = OrgRuntime(org_id=org, env=env)
                    monkeypatch.setitem(state.org_registry._runtimes, key, rt)
                for name, value in (
                    ("user_attributes", {_USER: {"area": area if org == "acme" else "ROOT-ORG"}}),
                    ("roles", _ROLES),
                    ("settings_overrides", {"derived_roles": _DECLARED[env]}),
                ):
                    monkeypatch.setattr(rt, name, value)
        monkeypatch.setattr(mw, "_loaded_roles", lambda: _ROLES)
        monkeypatch.setattr(mw, "_platform_roles", lambda: _ROLES)
        monkeypatch.setattr(mw, "_org_roles", AsyncMock(return_value=_ROLES))
        # The entitlement lists' store write, which the fixed rows cannot hold: not what is asked.
        monkeypatch.setattr(mw, "_record_idp_entitlements", AsyncMock())
        built: list[tuple[str, Any]] = []

        async def build(org, env=None):
            built.append((org, env))

        monkeypatch.setattr("provisa.api.app.ensure_org_runtime", build)
        meta_built: list[Any] = []

        def meta_role(acting_set, org_binding, qualifiers=()):
            # Where a role set's meta-role is built: the runtime the request is served from.
            meta_built.append(org_binding)
            return "meta:" + "+".join(sorted(acting_set))

        monkeypatch.setattr(mw.AuthMiddleware, "_meta_role", staticmethod(meta_role))

        async def env_row(_admin, _org, name):
            if name == "prod":
                return None
            if name not in _AREA:
                raise er.EnvironmentSelectionError(f"no environment {name}")
            return {"expires_at": None}

        monkeypatch.setattr(er, "_open_env_row", env_row)
        pin_reads: list[str] = []

        async def membership_pin(_admin, org, _identity):
            pin_reads.append(org)
            return pin

        monkeypatch.setattr(er, "_membership_pin", membership_pin)

        async def validate(_self, _token):
            claimed = list(roles) if source == "claims" else []
            return AuthIdentity(
                user_id=_USER,
                email=f"{_USER}@x.io",
                display_name=_USER,
                roles=claimed,
                raw_claims={"roles": claimed} if claimed else {},
            )

        monkeypatch.setattr(_Provider, "validate_token", validate)
        db = _Pool(
            rows_by_table={
                "user_role_assignments": [{"role_id": r, "domain_id": "*"} for r in roles]
            }
        )
        admin = _Pool(rows_by_table={"user_org_memberships": [{"org_id": "acme"}]})
        app = _make_app(
            assignments_source=source,
            db_pool=db,
            admin_pool=admin,
            multitenancy=multitenant,
            default_org_id="root" if multitenant else "acme",
        )
        got: dict[str, Any] = {}

        @app.get("/held")
        async def held(request: Request):
            identity = request.state.identity
            got["area"] = current_session_vars.get().get("area")
            got["derived"] = sorted(identity.derived_roles)
            got["pin_reads"] = list(pin_reads)
            # What _OrgRoutingMiddleware serves the request from, asked with what the middleware left.
            got["served"] = await er.resolve_selected_env(
                admin,
                "acme",
                identity,
                er.env_header_value(request.scope["headers"]),
                await mw.org_env_capabilities(identity, "acme"),
            )
            return {}

        resp = TestClient(app, base_url="http://cloud.provisa.dev").get(
            "/held", headers=_auth_in(_USER, "acme")
        )
        assert resp.status_code == 200, resp.text
        got["built"] = built
        got["meta_built"] = meta_built
        return got

    return ask


_DEPLOYMENTS = {
    "single-tenant, roles from provisa": (False, "provisa"),
    "single-tenant, roles from claims": (False, "claims"),
    "tenant org, roles from provisa": (True, "provisa"),
    "tenant org, roles from claims": (True, "claims"),
}


@pytest.mark.parametrize("deployment", _DEPLOYMENTS)
def test_http_pinned_member_naming_no_environment_gets_the_pinned_environments_attributes(
    http, deployment
):
    multitenant, source = _DEPLOYMENTS[deployment]
    got = http(multitenant=multitenant, source=source, pin="sbx")
    assert got["served"] == "sbx"
    assert got["area"] == "SBX"
    assert got["derived"] == _SBX_DERIVED
    assert ("acme", "sbx") in got["built"]
    # One membership read in the middleware for the request.
    assert got["pin_reads"] == ["acme"]


@pytest.mark.parametrize("deployment", _DEPLOYMENTS)
def test_http_unpinned_member_naming_no_environment_gets_the_orgs_production_attributes(
    http, deployment
):
    multitenant, source = _DEPLOYMENTS[deployment]
    got = http(multitenant=multitenant, source=source, pin=None)
    assert got["served"] == "prod"
    # The org's own production record, never the deployment org's.
    assert got["area"] == "US"
    assert got["derived"] == []
    assert got["pin_reads"] == ["acme"]
    # No other environment's runtime is built.
    assert all(env in (None, "prod") for _org, env in got["built"])


@pytest.mark.parametrize("deployment", _DEPLOYMENTS)
@pytest.mark.parametrize("pin", ["sbx", None])
def test_http_role_set_meta_role_is_built_where_the_request_is_served_with_one_pin_read(
    http, deployment, pin
):
    multitenant, source = _DEPLOYMENTS[deployment]
    got = http(multitenant=multitenant, source=source, pin=pin, roles=("analyst", "steward"))
    assert got["served"] == (pin or "prod")
    assert got["pin_reads"] == ["acme"]
    # Built once, in the serving environment; the default org's prod is the unbound runtime.
    if pin is not None:
        assert got["meta_built"] == [("acme", "sbx")]
    elif multitenant:
        assert got["meta_built"] == [("acme", "prod")]
    else:
        assert got["meta_built"] == [None]


# --- pgwire and Bolt -----------------------------------------------------------------------------


class _Memberships:
    """The admin plane's membership row for the user: pinned to ``pin``."""

    def __init__(self, pin: str | None) -> None:
        self._pin = pin

    @contextlib.asynccontextmanager
    async def acquire(self):
        yield self

    async def execute_core(self, _statement):
        return SimpleNamespace(fetchone=lambda: (self._pin,))


class _WireState:
    """A single-tenant deployment whose org records and declares per environment: what it
    answers is the environment bound when it is read (prod binds as None)."""

    org_id = "acme"
    multitenancy = False
    auth_config = {"assignments_source": "provisa"}
    platform_roles: dict = {}
    roles = _ROLES
    config = None
    meta_qualifiers: dict = {}

    def __init__(self, pin: str | None) -> None:
        self.admin_db = _Memberships(pin)

    @staticmethod
    def _env() -> str:
        return current_env.get() or "prod"

    @property
    def user_attributes(self) -> dict:
        return {_USER: {"area": _AREA[self._env()]}}

    @property
    def settings_overrides(self) -> dict:
        return {"derived_roles": _DECLARED[self._env()]}


@pytest.fixture
def wire(monkeypatch):
    async def exists(_admin_db, org_id, name):
        if name not in _AREA:
            raise er.EnvironmentSelectionError(f"org {org_id!r} has no environment {name!r}")
        return name

    monkeypatch.setattr(er, "_existing_env", exists)
    monkeypatch.setattr("provisa.api.app.ensure_serving_runtime", AsyncMock())
    monkeypatch.setattr(
        "provisa.auth.held_assignments.may_act_cross_org", AsyncMock(return_value=False)
    )
    monkeypatch.setattr("provisa.bolt.session.may_act_cross_org", AsyncMock(return_value=False))
    state = _WireState("sbx")
    monkeypatch.setattr("provisa.api.app.state", state, raising=False)
    return state


def _member() -> AuthIdentity:
    return AuthIdentity(user_id=_USER, email=None, display_name=None, roles=[])


def test_pgwire_pinned_member_gets_the_pinned_environments_attributes(wire, monkeypatch):
    from provisa.auth.held_assignments import SignIn
    from provisa.core.connection_loop import connection_loop
    from provisa.pgwire import server as pg
    from provisa.security import role_probe

    derived: list[dict[str, str]] = []

    def resolve(_state, _held, named, held_derived=None):
        derived.append(held_derived())
        return named

    monkeypatch.setattr("provisa.security.meta_role.resolve_requested_role", resolve)
    handler = object.__new__(pg.ProvisaHandler)
    handler.send_authentication_ok = MagicMock()
    handler.handle_post_auth = MagicMock()
    handler._send_pg_error = MagicMock()
    handler._meter = MagicMock()
    monkeypatch.setattr(handler, "_requested_org", lambda: None, raising=False)
    monkeypatch.setattr(pg, "state", wire)
    monkeypatch.setattr(
        "provisa.auth.held_assignments.sign_in",
        AsyncMock(return_value=SignIn("analyst", ["analyst"], None, ("analyst",))),
    )
    monkeypatch.setattr(role_probe, "suspended", AsyncMock(return_value=False))
    ctx = MagicMock()
    ctx.params = {"user": _USER}
    ctx.session = pg.ProvisaSession()
    with connection_loop():
        handler._complete_auth(ctx, _member(), {"default_role": "analyst"})
        assert not handler._send_pg_error.called, handler._send_pg_error.call_args
        area = ctx.session._with_org(lambda: current_session_vars.get().get("area"))
    assert ctx.session.env == "sbx"
    assert area == "SBX"
    assert [sorted(d) for d in derived] == [_SBX_DERIVED]


def test_bolt_pinned_member_gets_the_pinned_environments_attributes(wire, monkeypatch):
    from provisa.bolt.session import BoltSession

    session = BoltSession(None, (5, 4))  # type: ignore[arg-type]
    session._sign_in.identity = _member()
    session._sign_in.user_id = _USER
    session._sign_in.roles = ["analyst"]
    monkeypatch.setattr(session, "_requested_org", lambda: None)

    async def org(_state, **_kw):
        return "acme"

    monkeypatch.setattr("provisa.api.org_resolve.resolve_session_org", org)
    derived: list[dict[str, str]] = []

    def resolve(_state, _held, named, held_derived=None):
        derived.append(held_derived())
        return named

    monkeypatch.setattr("provisa.security.meta_role.resolve_requested_role", resolve)
    asyncio.run(session._ensure_org())
    session._meta_role(wire, "analyst")
    # A RUN binds the session's serving, then its principal (BoltSession.handle_run).
    from provisa.core.request_context import serving

    with serving(*session._serving()), session._principal_scope(wire, "analyst", None):
        area = current_session_vars.get().get("area")
    assert session._sign_in.env == "sbx"
    assert [sorted(d) for d in derived] == [_SBX_DERIVED]
    assert area == "SBX"
