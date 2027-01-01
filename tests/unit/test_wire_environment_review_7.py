# Copyright (c) 2026 Kenneth Stott
# Canary: 3b8e5f17-2c94-4d6a-9e0b-71f4a6c2d853
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A wire session served an environment is held to the grants made there (REQ-1602, REQ-2404).

A member pinned to an environment -- or holding a token for one -- has its roles read in that
environment's own schema (``held_assignments``: "a pinned or sandbox environment holds its members'
assignments in its own schema"), as HTTP reads them. HTTP reads them again on every request, so a
role revoked in that environment stops applying at the principal's next request. A pgwire or Bolt
session reads them once and again only when an access stamp it watches moves: what it watches must
include the schema its roles were read from, or a revocation there never reaches it."""

# Requirements: REQ-1602, REQ-2404, REQ-1596

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import time
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from provisa.auth import access_watch
from provisa.auth.models import AuthIdentity, RoleAssignment
from provisa.core.environments import PROD, org_schema

_ORG = "acme"
_USER = "grace"
_PIN = "sbx"


class _Memberships:
    """The admin plane's membership row for the user, pinned to the sandbox environment."""

    @contextlib.asynccontextmanager
    async def acquire(self):
        yield self

    async def execute_core(self, _statement):
        return SimpleNamespace(fetchone=lambda: (_PIN,))


class _StampedWatch(access_watch.AccessWatch):
    """This worker's watch, its planes chosen as the product chooses them, each schema's access
    stamp the one ``written`` names (1 where none was written): a test advances a schema's stamp as
    a write there would."""

    def __init__(self, written: dict[str, int]) -> None:  # no control plane to connect to
        from provisa._encoders.token import Watch

        self._platform_schema = "provisa_platform"
        self._planes = {}
        self._failing = False
        self.stamps = Watch()
        self._written = written

    def reading(self, planes):
        from provisa._encoders.token import Moment

        self.stamps.current(planes)  # the schemas a request rests on are the ones read
        began = Moment()
        for schema in planes.schemas:
            self.stamps.saw(schema, self._written.get(schema, 1), int(time.time()), began)
        return super().reading(planes)


def _state() -> Any:
    return SimpleNamespace(
        org_id="root",
        multitenancy=True,
        admin_db=_Memberships(),
        auth_config={
            "provider": "basic",
            "assignments_source": "provisa",
            "default_role": "analyst",
        },
        auth_reconfig_generation=0,
        platform_roles={},
        roles={},
        contexts={"analyst": object()},
        meta_qualifiers={},
        held_entitlements={},
        user_attributes={},
        settings_overrides={"derived_roles": []},
    )


def _member() -> AuthIdentity:
    return AuthIdentity(user_id=_USER, email=None, display_name=None, roles=[])


@pytest.fixture
def grants(monkeypatch) -> dict[str, Any]:
    """The world the session signs in to: the member pinned to ``sbx``, holding ``analyst`` there,
    and every access stamp at 1. ``grants["held"]`` is what the member holds now;
    ``grants["stamps"]`` the access stamp of each schema."""
    world: dict[str, Any] = {"held": [RoleAssignment("analyst", "*")], "stamps": {}}

    async def _get_env(_db, org_id, name):
        assert (org_id, name) == (_ORG, _PIN)
        return {"org_id": _ORG, "name": _PIN, "expires_at": None, "idle_ttl_seconds": None}

    async def _resolve(_state, **_kw):
        return _ORG

    async def _read_held(_pool, _identity, _source, _defaults):
        return list(world["held"])

    async def _identity_now(_state, identity):
        return identity

    watch = _StampedWatch(world["stamps"])
    monkeypatch.setattr("provisa.core.env_store.get_env", _get_env)
    monkeypatch.setattr("provisa.core.env_store.renew_idle_expiry", AsyncMock(return_value=None))
    monkeypatch.setattr("provisa.api.app.ensure_serving_runtime", AsyncMock(return_value=None))
    monkeypatch.setattr("provisa.api.org_resolve.resolve_session_org", _resolve)
    monkeypatch.setattr("provisa.auth.held_assignments.read_held", _read_held)
    monkeypatch.setattr(
        "provisa.auth.held_assignments.may_act_cross_org", AsyncMock(return_value=False)
    )
    monkeypatch.setattr("provisa.bolt.session.may_act_cross_org", AsyncMock(return_value=False))
    monkeypatch.setattr("provisa.auth.access_watch.of", lambda _state: watch)
    monkeypatch.setattr("provisa.auth.standing._identity_now", _identity_now)
    monkeypatch.setattr("provisa.auth.standing._loaded", AsyncMock(return_value=None))
    from provisa.security import role_probe

    monkeypatch.setattr(role_probe, "suspended", AsyncMock(return_value=False))
    return world


def _revoke(grants: dict[str, Any], schema: str) -> None:
    """The member's only role is taken away, written in ``schema``: its access stamp advances in
    the transaction of the write (provisa/core/config_stamp.py, user_role_assignments: access)."""
    grants["held"] = []
    grants["stamps"][schema] = grants["stamps"].get(schema, 1) + 1


def _pgwire_after_revoke(monkeypatch, grants: dict[str, Any], schema: str) -> Any:
    """Sign a pgwire session in, run a statement, revoke in ``schema``; the next statement: True
    when it is served, else what refused it."""
    from provisa.auth import standing
    from provisa.core.connection_loop import connection_loop
    from provisa.pgwire import server as pg

    state = _state()
    handler = object.__new__(pg.ProvisaHandler)
    handler.send_authentication_ok = MagicMock()
    handler.handle_post_auth = MagicMock()
    handler._send_pg_error = MagicMock()
    handler._meter = MagicMock()
    monkeypatch.setattr(handler, "_requested_org", lambda: None, raising=False)
    monkeypatch.setattr(handler, "_open_request", lambda: None, raising=False)
    monkeypatch.setattr(handler, "_app_state", lambda: state, raising=False)
    monkeypatch.setattr(pg, "state", state)
    monkeypatch.setattr(pg, "_acting", lambda *_a: ("analyst", ("analyst",), ()))
    ctx = MagicMock()
    ctx.params = {"user": _USER}
    ctx.has_error = False
    ctx.session = pg.ProvisaSession()

    def _statement() -> Any:
        try:
            return handler._admitted(ctx)
        except pg._SignedOut:
            return "signed out"

    def _run() -> Any:
        with connection_loop():
            ctx.session.standing = standing.begin(state)
            handler._complete_auth(ctx, _member(), {"default_role": "analyst"})
            assert not handler._send_pg_error.called, handler._send_pg_error.call_args
            assert ctx.session.serving() == (_ORG, _PIN)
            assert _statement() is True
            _revoke(grants, schema)
            return _statement()

    return contextvars.copy_context().run(_run)


def _bolt_after_revoke(monkeypatch, grants: dict[str, Any], schema: str) -> bool:
    """As :func:`_pgwire_after_revoke`, for a Bolt RUN: whether the RUN after the revoke is
    admitted."""
    from provisa.auth import standing
    from provisa.bolt.session import BoltSession

    state = _state()
    monkeypatch.setattr("provisa.api.app.state", state, raising=False)
    session = BoltSession(MagicMock(), (5, 4))  # type: ignore[arg-type]
    session._sign_in.identity = _member()
    session._sign_in.user_id = _USER
    session._sign_in.roles_unread = True
    monkeypatch.setattr(session, "_requested_org", lambda: None)
    monkeypatch.setattr(session, "send_failure", lambda _code, _msg: None)

    async def _run() -> bool:
        session._sign_in.standing = standing.begin(state)
        await session._ensure_org()
        await session._read_org_roles(state)
        assert session._serving() == (_ORG, _PIN)
        assert await session._admitted() is True
        _revoke(grants, schema)
        return await session._admitted()

    return contextvars.copy_context().run(asyncio.run, _run())


def test_a_pgwire_session_ends_once_its_role_is_revoked_in_its_environment(grants, monkeypatch):
    """The member's role is revoked in the environment the session is served by -- where the
    session read it. HTTP refuses the member's next request; the session's next statement is
    refused too, not served as the role revoked."""
    served = _pgwire_after_revoke(monkeypatch, grants, org_schema(_ORG, _PIN))
    assert served is not True, (
        f"a statement was served as 'analyst' in environment {_PIN!r} after that role was revoked "
        "there: the session watches only the org's production schema"
    )


def test_a_bolt_session_ends_once_its_role_is_revoked_in_its_environment(grants, monkeypatch):
    """As over pgwire: a Bolt RUN after the role is revoked in the session's environment is
    refused."""
    served = _bolt_after_revoke(monkeypatch, grants, org_schema(_ORG, _PIN))
    assert served is not True, (
        f"a RUN was served as 'analyst' in environment {_PIN!r} after that role was revoked there"
    )


def test_a_pgwire_session_ends_once_its_role_is_revoked_in_production(grants, monkeypatch):
    """The control: the same revocation, written where a session served prod reads it, is seen --
    the harness tells a session that re-checks from one that does not."""
    served = _pgwire_after_revoke(monkeypatch, grants, org_schema(_ORG, PROD))
    assert served is not True


@pytest.mark.xfail(
    strict=True,
    reason="job airport-follows-environment: the DuckDB airport listener binds the org alone, so "
    "a pinned member is served production there",
)
def test_an_airport_call_of_a_pinned_member_is_served_the_pinned_environment(monkeypatch):
    """REQ-1596 (amended 2026-12-15, THE PIN HOLDS ON A SINGLE-TENANT DEPLOYMENT TOO): every wire
    protocol serves a pinned member the pinned environment exactly as HTTP does. The DuckDB
    airport listener (REQ-1120) is a wire protocol of a single-tenant deployment: a sandbox visitor
    who ATTACHes it with their credential is served the sandbox, never the org's production data,
    which is the one thing the pin exists to prevent."""
    from provisa.api.airport import server as airport
    from provisa.api.env_routing import resolve_selected_env
    from provisa.core.connection_loop import connection_loop
    from provisa.core.request_context import active_env

    state = SimpleNamespace(
        org_id=_ORG,
        multitenancy=False,
        admin_db=_Memberships(),
        auth_config={
            "provider": "basic",
            "assignments_source": "provisa",
            "default_role": "analyst",
        },
        contexts={"analyst": object()},
        roles={},
        platform_roles={},
        meta_qualifiers={},
        held_entitlements={},
        user_attributes={},
        settings_overrides={"derived_roles": []},
    )

    async def _validated(_state, _credential, _who):
        return _member()

    async def _get_env(_db, org_id, name):
        assert (org_id, name) == (_ORG, _PIN)
        return {"org_id": _ORG, "name": _PIN, "expires_at": None, "idle_ttl_seconds": None}

    monkeypatch.setattr("provisa.auth.bearer.auth_active", lambda _state, _transport: True)
    monkeypatch.setattr("provisa.auth.bearer.validate_bearer_credential", _validated)
    monkeypatch.setattr("provisa.auth.bearer.authorize_role_or_probe", lambda *_a, **_kw: "analyst")
    monkeypatch.setattr(
        "provisa.auth.derived_roles.bind_principal_session_vars", lambda *_a, **_kw: None
    )
    monkeypatch.setattr(airport, "bind_call_principal", lambda _who: None)
    monkeypatch.setattr("provisa.core.env_store.get_env", _get_env)
    monkeypatch.setattr("provisa.core.env_store.renew_idle_expiry", AsyncMock(return_value=None))
    monkeypatch.setattr("provisa.api.app.ensure_serving_runtime", AsyncMock(return_value=None))
    monkeypatch.setattr("provisa.api.app.state", state, raising=False)
    monkeypatch.setattr(
        "provisa.auth.held_assignments.read_held",
        AsyncMock(return_value=[RoleAssignment("analyst", "*")]),
    )

    server = airport.ProvisaAirportServer.__new__(airport.ProvisaAirportServer)
    server._state = state
    headers = {"authorization": ["Bearer a-credential"]}
    context = SimpleNamespace(get_middleware=lambda _name: SimpleNamespace(headers=headers))

    def _call() -> str:
        # As every airport RPC runs: the serving org bound, the caller authorized, then served.
        def _body() -> str:
            server._role(context)
            return active_env()

        with connection_loop():
            return server._in_serving_org(_body)

    wire = contextvars.copy_context().run(_call)
    http = asyncio.run(resolve_selected_env(state.admin_db, _ORG, _member(), None, None))
    assert http == _PIN
    assert wire == http, (
        f"HTTP serves the pinned member environment {http!r}; an airport call is served {wire!r}"
    )
