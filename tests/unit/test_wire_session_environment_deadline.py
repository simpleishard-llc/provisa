# Copyright (c) 2026 Kenneth Stott
# Canary: 9c4e2b71-5d3a-4f86-b0e7-2a6d81c5f394
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A long-lived wire session served a non-production environment is not served it past the
environment's deadline (REQ-1503, REQ-1523, REQ-1596, REQ-2404).

HTTP resolves the environment on every request, so an environment whose expiry has passed is
refused at that instant (provisa.api.env_routing._existing_env), not when the reaper next drops
its schemas. A pgwire or Bolt connection signs in once and holds what it signed in under against
the control plane's access stamps before each statement (provisa.auth.standing). An environment's
expiry moves no stamp -- which is why HTTP's kept principals are never kept for an environment
other than production (provisa.auth.kept_principals) -- so a session served one must be held to
its deadline some other way: its next statement after the deadline is refused, as HTTP's is."""

# Requirements: REQ-1503, REQ-1523, REQ-1596, REQ-2404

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
#: How long the pinned environment has left when the session signs in.
_LEFT_S = 3.0


class _Memberships:
    """The admin plane's membership row for the user, pinned to the sandbox environment."""

    @contextlib.asynccontextmanager
    async def acquire(self):
        yield self

    async def execute_core(self, _statement):
        return SimpleNamespace(fetchone=lambda: (_PIN,))


class _Watch:
    """Access stamps that never move: nothing the control plane records changes meanwhile."""

    def planes(self, _home: str, _org: str) -> object:
        return object()

    def env_planes(self, _org: str, _env: str) -> object:
        return object()

    def reading(self, _planes: object) -> Any:
        return SimpleNamespace(platform=1, home=1, org=1, at=int(time.time()))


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
def pinned_env_expiring(monkeypatch) -> None:
    """The member is pinned to an environment that expires ``_LEFT_S`` after the sign-in; the
    access stamps never move, and the member holds the analyst role throughout."""
    from provisa.api.env_routing import utcnow

    deadline: list[Any] = []

    async def _get_env(_db, org_id, name):
        assert (org_id, name) == (_ORG, _PIN)
        if not deadline:  # counted from the sign-in's own read of it
            deadline.append(utcnow() + timedelta(seconds=_LEFT_S))
        return {
            "org_id": org_id,
            "name": name,
            "expires_at": deadline[0],
            "idle_ttl_seconds": None,
        }

    async def _build(_org_id, _env=None):
        return None

    async def _resolve(_state, **_kw):
        return _ORG

    async def _read_held(_pool, _identity, _source, _defaults):
        return [RoleAssignment("analyst", "*")]

    async def _identity_now(_state, identity):
        return identity

    monkeypatch.setattr("provisa.core.env_store.get_env", _get_env)
    monkeypatch.setattr("provisa.core.env_store.renew_idle_expiry", AsyncMock(return_value=None))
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


def _past_the_deadline() -> None:
    time.sleep(_LEFT_S + 0.5)


def test_a_pgwire_session_is_not_served_its_environment_past_its_deadline(
    pinned_env_expiring, monkeypatch
):
    """Signed in while the pinned environment stands, the session's first statement after the
    environment's expiry is refused: HTTP refuses the same principal's request at that instant."""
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

    def _run() -> Any:
        with connection_loop():
            ctx.session.standing = standing.begin(state)
            handler._complete_auth(ctx, _member(), {"default_role": "analyst"})
            assert not handler._send_pg_error.called, handler._send_pg_error.call_args
            assert ctx.session.serving() == (_ORG, _PIN)
            assert handler._admitted(ctx) is True  # the environment stands: served
            _past_the_deadline()
            try:
                return handler._admitted(ctx)
            except pg._SignedOut:
                return "signed out"

    served = contextvars.copy_context().run(_run)
    assert served is not True, (
        f"a statement was served environment {_PIN!r} after its expiry had passed"
    )
    assert handler._send_pg_error.called


def test_a_bolt_session_is_not_served_its_environment_past_its_deadline(
    pinned_env_expiring, monkeypatch
):
    """As over pgwire: a Bolt RUN after the pinned environment's expiry is refused."""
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
        assert await session._admitted() is True  # the environment stands: served
        _past_the_deadline()
        return await session._admitted()

    served = contextvars.copy_context().run(asyncio.run, _run())
    assert served is not True, f"a RUN was served environment {_PIN!r} after its expiry had passed"
    assert failures


def test_a_pgwire_session_read_again_keeps_its_environment_owner_rights(
    pinned_env_expiring, monkeypatch
):
    """REQ-1528: when a moved stamp has the session's sign-in read again, the identity read anew
    holds what owning the environment it is served by confers, as the one it signed in with did."""
    from provisa.auth import standing
    from provisa.core.connection_loop import connection_loop
    from provisa.pgwire import server as pg

    owned = frozenset({"environment_owned_management"})
    monkeypatch.setattr(
        "provisa.core.env_authority.capabilities_within", AsyncMock(return_value=owned)
    )
    stamp = [1]

    class _Moving(_Watch):
        def reading(self, _planes: object) -> Any:
            return SimpleNamespace(platform=1, home=1, org=stamp[0], at=int(time.time()))

    monkeypatch.setattr("provisa.auth.access_watch.of", lambda _state: _Moving())

    async def _read_anew(_state, identity):
        return _member()  # the account read again: nothing settled on it yet

    monkeypatch.setattr("provisa.auth.standing._identity_now", _read_anew)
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

    def _run() -> Any:
        with connection_loop():
            ctx.session.standing = standing.begin(state)
            handler._complete_auth(ctx, _member(), {"default_role": "analyst"})
            assert not handler._send_pg_error.called, handler._send_pg_error.call_args
            assert ctx.session.identity.env_capabilities == owned
            stamp[0] = 2  # a grant was written meanwhile: the sign-in is read again
            assert handler._admitted(ctx) is True
            return ctx.session.identity

    identity = contextvars.copy_context().run(_run)
    assert identity.env_capabilities == owned, (
        "the identity read again lost what owning its environment confers"
    )
