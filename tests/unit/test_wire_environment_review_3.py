# Copyright (c) 2026 Kenneth Stott
# Canary: 6f2d9a41-83c7-4e5b-a1d0-c47b92e5f318
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A wire session is held to its environment as HTTP holds a request (REQ-1523, REQ-1596,
REQ-1600).

HTTP reads the environment's row on every request, so an expiry written while a client is
connected ends that client's next request, a pin is honoured in a single-tenant deployment as in a
multi-tenant one, and every request an idle-TTL environment serves pushes its deadline out. A
pgwire or Bolt session signs in once; these hold it to the same answers."""

# Requirements: REQ-1523, REQ-1596, REQ-1600

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import time
from datetime import timedelta
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from provisa.auth.models import AuthIdentity, RoleAssignment

_ORG = "acme"
_USER = "grace"
_PIN = "sbx"
#: The idle allowance of the idle-TTL environment, in seconds.
_TTL_S = 2


class _Memberships:
    """The admin plane's membership row for the user, pinned to the sandbox environment."""

    @contextlib.asynccontextmanager
    async def acquire(self):
        yield self

    async def execute_core(self, _statement):
        return SimpleNamespace(fetchone=lambda: (_PIN,))


class _Watch:
    """Access stamps that never move: no grant, membership, account or token is written."""

    def planes(self, _home: str, _org: str) -> object:
        return object()

    def env_planes(self, _org: str, _env: str) -> object:
        return object()

    def reading(self, _planes: object) -> Any:
        return SimpleNamespace(platform=1, home=1, org=1, at=int(time.time()))


def _state(*, multitenancy: bool = True) -> Any:
    return SimpleNamespace(
        org_id="root" if multitenancy else _ORG,
        multitenancy=multitenancy,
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
def env_row(monkeypatch) -> dict[str, Any]:
    """The pinned environment's registry row, as the admin plane holds it: a test writes to it as
    the environments router does, and no access stamp moves. ``renew_idle_expiry`` is REQ-1600's
    rule against that row."""
    from provisa.api.env_routing import utcnow

    row: dict[str, Any] = {
        "org_id": _ORG,
        "name": _PIN,
        "expires_at": None,
        "idle_ttl_seconds": None,
    }

    async def _get_env(_db, org_id, name):
        assert (org_id, name) == (_ORG, _PIN)
        return dict(row)

    async def _renew(_db, org_id, name):
        ttl = row["idle_ttl_seconds"]
        if ttl is None:
            return
        now = utcnow()
        if row["expires_at"] is not None and (row["expires_at"] - now).total_seconds() > ttl / 2:
            return
        row["expires_at"] = now + timedelta(seconds=ttl)

    async def _build(_org_id, _env=None):
        return None

    async def _resolve(_state, **_kw):
        return _ORG

    async def _read_held(_pool, _identity, _source, _defaults):
        return [RoleAssignment("analyst", "*")]

    async def _identity_now(_state, identity):
        return identity

    monkeypatch.setattr("provisa.core.env_store.get_env", _get_env)
    monkeypatch.setattr("provisa.core.env_store.renew_idle_expiry", _renew)
    monkeypatch.setattr("provisa.api.app.ensure_serving_runtime", _build)
    monkeypatch.setattr("provisa.api.org_resolve.resolve_session_org", _resolve)
    monkeypatch.setattr("provisa.auth.held_assignments.read_held", _read_held)
    monkeypatch.setattr(
        "provisa.auth.held_assignments.may_act_cross_org", AsyncMock(return_value=False)
    )
    monkeypatch.setattr("provisa.bolt.session.may_act_cross_org", AsyncMock(return_value=False))
    monkeypatch.setattr("provisa.auth.access_watch.of", lambda _state: _Watch())
    monkeypatch.setattr("provisa.auth.standing._identity_now", _identity_now)
    monkeypatch.setattr("provisa.auth.standing._loaded", AsyncMock(return_value=None))
    from provisa.security import role_probe

    monkeypatch.setattr(role_probe, "suspended", AsyncMock(return_value=False))
    return row


def _pgwire(monkeypatch, state: Any) -> tuple[Any, Any]:
    """A pgwire handler and its connection context, ready to sign in."""
    from provisa.pgwire import server as pg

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
    return handler, ctx


def _statement(handler: Any, ctx: Any) -> Any:
    """Admit one statement: True when it is served, else what refused it."""
    from provisa.pgwire import server as pg

    try:
        return handler._admitted(ctx)
    except pg._SignedOut:
        return "signed out"


def test_a_pgwire_session_ends_once_an_expiry_written_while_it_is_connected_passes(
    env_row, monkeypatch
):
    """REQ-1523: the session signed in while its environment carried no expiry. An org_admin then
    sets one (PATCH /environments/{name}, which advances no access stamp) and it passes: HTTP
    refuses the same principal's next request, and the session's next statement is refused too."""
    from provisa.api.env_routing import utcnow
    from provisa.auth import standing
    from provisa.core.connection_loop import connection_loop

    state = _state()
    handler, ctx = _pgwire(monkeypatch, state)

    def _run() -> Any:
        with connection_loop():
            ctx.session.standing = standing.begin(state)
            handler._complete_auth(ctx, _member(), {"default_role": "analyst"})
            assert not handler._send_pg_error.called, handler._send_pg_error.call_args
            assert ctx.session.serving() == (_ORG, _PIN)
            assert _statement(handler, ctx) is True
            env_row["expires_at"] = utcnow() - timedelta(seconds=1)
            return _statement(handler, ctx)

    served = contextvars.copy_context().run(_run)
    assert served is not True, (
        f"a statement was served environment {_PIN!r} after the expiry an org_admin set had passed"
    )


def test_a_bolt_session_ends_once_an_expiry_written_while_it_is_connected_passes(
    env_row, monkeypatch
):
    """As over pgwire: a Bolt RUN after an expiry written mid-session has passed is refused."""
    from provisa.api.env_routing import utcnow
    from provisa.auth import standing
    from provisa.bolt.session import BoltSession

    state = _state()
    monkeypatch.setattr("provisa.api.app.state", state, raising=False)
    session = BoltSession(MagicMock(), (5, 4))  # type: ignore[arg-type]
    session._sign_in.identity = _member()
    session._sign_in.user_id = _USER
    session._sign_in.roles_unread = True
    monkeypatch.setattr(session, "_requested_org", lambda: None)
    failures: list[tuple[str, str]] = []
    monkeypatch.setattr(session, "send_failure", lambda code, msg: failures.append((code, msg)))

    async def _run() -> bool:
        session._sign_in.standing = standing.begin(state)
        await session._ensure_org()
        await session._read_org_roles(state)
        assert session._serving() == (_ORG, _PIN)
        assert await session._admitted() is True
        env_row["expires_at"] = utcnow() - timedelta(seconds=1)
        return await session._admitted()

    served = contextvars.copy_context().run(asyncio.run, _run())
    assert served is not True, (
        f"a RUN was served environment {_PIN!r} after the expiry an org_admin set had passed"
    )


def test_a_single_tenant_wire_session_is_served_the_members_pin_as_http_is(env_row):
    """REQ-1596: the pin is applied at the one selection point, "which is what makes it cover HTTP,
    GraphQL, SQL and the wire protocols at once". HTTP reads it on a single-tenant deployment
    (resolve_selected_env, called by the org routing middleware for every request); a member pinned
    to an environment there -- an invitation with an env policy seats one in any deployment -- is
    served that environment, never production, on a wire protocol too."""
    from provisa.api.env_routing import resolve_selected_env, serve_session_env

    state = _state(multitenancy=False)

    async def _both() -> tuple[str, str]:
        http = await resolve_selected_env(state.admin_db, _ORG, _member(), None, None)
        wire = await serve_session_env(state, _ORG, _member())
        return http, wire

    http, wire = asyncio.run(_both())
    assert http == _PIN
    assert wire == http, (
        f"HTTP serves the pinned member environment {http!r}; a wire session is served {wire!r}"
    )


def test_a_pgwire_session_in_use_keeps_its_idle_ttl_environment(env_row, monkeypatch):
    """REQ-1600: an environment carrying an idle TTL survives as long as it is used -- "an hour of
    work must not end it". A pgwire session that runs a statement inside every TTL is using it, so
    its environment's deadline moves on and the session is still served after the first TTL."""
    from provisa.api.env_routing import utcnow
    from provisa.auth import standing
    from provisa.core.connection_loop import connection_loop

    env_row["idle_ttl_seconds"] = _TTL_S
    env_row["expires_at"] = utcnow() + timedelta(seconds=_TTL_S)
    state = _state()
    handler, ctx = _pgwire(monkeypatch, state)

    def _run() -> Any:
        with connection_loop():
            ctx.session.standing = standing.begin(state)
            handler._complete_auth(ctx, _member(), {"default_role": "analyst"})
            assert not handler._send_pg_error.called, handler._send_pg_error.call_args
            assert ctx.session.serving() == (_ORG, _PIN)
            served = []
            # A statement every 0.6 TTL: the environment is never idle for a whole TTL.
            for _ in range(3):
                time.sleep(_TTL_S * 0.6)
                served.append(_statement(handler, ctx))
            return served

    served = contextvars.copy_context().run(_run)
    assert served == [True, True, True], (
        f"a session using its idle-TTL environment every {_TTL_S * 0.6}s was refused: {served}"
    )
