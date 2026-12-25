# Copyright (c) 2026 Kenneth Stott
# Canary: 9c4e7b21-5a3f-4d86-b0e2-7f18a6c3d945
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A wire session is served one environment, held to it, and holds what owning it confers
(REQ-1523, REQ-1528, REQ-1596).

- A Bolt session on a single-tenant deployment reads its roles at HELLO in the environment it is
  served then. Re-pinned before its first RUN, it must not be served the new environment with the
  roles read in the old one: the session ends, as a re-pinned session ends on every other path.
- A code call's minted pgwire connection is served its caller's environment: it is admitted only
  while that environment still serves, as the Flight SQL minted path and every HTTP request are.
- Owning the environment an MCP session is served by confers rights at every gate, the
  tools/list offer and the tools/call gate included, as on HTTP.
"""

# Requirements: REQ-1523, REQ-1528, REQ-1596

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


class _Memberships:
    """The admin plane's membership row for the user: pinned to ``pin`` (None: to nothing)."""

    def __init__(self, pin: str | None) -> None:
        self.pin = pin

    @contextlib.asynccontextmanager
    async def acquire(self):
        yield self

    async def execute_core(self, _statement):
        return SimpleNamespace(fetchone=lambda: (self.pin,))


class _Watch:
    """The access stamps; a write to a membership advances ``org``."""

    def __init__(self) -> None:
        self.org = 1

    def planes(self, _home: str, _org: str) -> object:
        return object()

    def env_planes(self, _org: str, _env: str) -> object:
        return object()

    def reading(self, _planes: object) -> Any:
        return SimpleNamespace(platform=1, home=1, org=self.org, at=int(time.time()))


def _member() -> AuthIdentity:
    return AuthIdentity(user_id=_USER, email=None, display_name=None, roles=[])


# --- Bolt, single-tenant: the roles read at HELLO are the environment's they were read in --------


def test_a_bolt_session_re_pinned_before_its_first_run_is_not_served_with_the_old_roles(
    monkeypatch,
):
    """grace is pinned to the sandbox, where she holds ``analyst``; in production she holds only
    ``viewer``. Her driver says HELLO (roles read in the sandbox), then an org_admin removes the
    pin. Her first RUN must not be served production as ``analyst``: the rule now serves her
    production, so either the session ends or what it acts as is read again there."""
    from provisa.auth.standing import SignInEnded
    from provisa.bolt.session import BoltSession
    from provisa.core.request_context import active_env

    memberships = _Memberships(_PIN)
    watch = _Watch()
    state = SimpleNamespace(
        org_id=_ORG,
        multitenancy=False,
        admin_db=memberships,
        auth_config={"provider": "simple", "assignments_source": "provisa", "default_role": "x"},
        auth_middleware_active=True,
        auth_reconfig_generation=0,
        platform_roles={},
        roles={},
        contexts={"analyst": object(), "viewer": object()},
        meta_qualifiers={},
        held_entitlements={},
        user_attributes={},
        settings_overrides={"derived_roles": []},
    )
    monkeypatch.setattr("provisa.api.app.state", state, raising=False)
    read_in: list[str] = []

    async def _read_held(_pool, _identity, _source, _defaults):
        env = active_env()
        read_in.append(env)
        return [RoleAssignment("analyst" if env == _PIN else "viewer", "*")]

    async def _get_env(_db, org_id, name):
        assert (org_id, name) == (_ORG, _PIN)
        return {"org_id": _ORG, "name": _PIN, "expires_at": None, "idle_ttl_seconds": None}

    async def _nothing(*_a, **_kw):
        return None

    async def _identity_now(_state, identity):
        return identity

    async def _authenticate(_app_state, _scheme, _principal, _credentials):
        return _member()

    monkeypatch.setattr("provisa.core.env_store.get_env", _get_env)
    monkeypatch.setattr("provisa.core.env_store.renew_idle_expiry", _nothing)
    monkeypatch.setattr("provisa.api.app.ensure_serving_runtime", _nothing)
    monkeypatch.setattr("provisa.auth.held_assignments.read_held", _read_held)
    monkeypatch.setattr(
        "provisa.core.env_authority.capabilities_within", AsyncMock(return_value=frozenset())
    )
    monkeypatch.setattr("provisa.auth.access_watch.of", lambda _state: watch)
    monkeypatch.setattr("provisa.auth.standing._identity_now", _identity_now)
    monkeypatch.setattr("provisa.auth.standing._loaded", AsyncMock(return_value=None))
    from provisa.security import role_probe

    monkeypatch.setattr(role_probe, "suspended", AsyncMock(return_value=False))
    session = BoltSession(MagicMock(), (5, 4))  # type: ignore[arg-type]
    monkeypatch.setattr(session, "_authenticate", _authenticate)
    monkeypatch.setattr(session, "_requested_org", lambda: None)
    failures: list[tuple[str, str]] = []
    monkeypatch.setattr(session, "send_failure", lambda code, msg: failures.append((code, msg)))
    monkeypatch.setattr(session, "_end_session", lambda code, msg: failures.append((code, msg)))
    monkeypatch.setattr(session, "_sign_out", lambda: failures.append(("signed out", "")))

    async def _run() -> Any:
        signed = await session._resolve_platform_user("basic", _USER, "pw")
        assert signed is not None and signed[1] == ["analyst"], signed
        session._sign_in.user_id, session._sign_in.roles = signed
        assert read_in == [_PIN]
        # The org_admin removes the pin: a membership write, which advances the access stamp.
        memberships.pin = None
        watch.org += 1
        if not await session._admitted():
            return "ended"
        try:
            await session._ensure_org(None)
        except SignInEnded:
            return "ended"
        except Exception as refused:  # the RUN's own refusal (EnvironmentRefused et al.)
            return f"refused: {refused!r}"
        return session._serving(), list(session._sign_in.roles), read_in[-1]

    outcome = contextvars.copy_context().run(asyncio.run, _run())
    if isinstance(outcome, tuple):
        serving, roles, last_read_in = outcome
        assert last_read_in == serving[1], (
            f"the session is served {serving!r} acting as {roles!r}, roles last read in "
            f"environment {last_read_in!r}"
        )
        assert "analyst" not in roles, (
            f"served {serving!r} with the sandbox's role analyst after the pin was removed"
        )


# --- pgwire minted: admitted only while the caller's environment serves -----------------------


def _minted_handler(monkeypatch, row: dict[str, Any]) -> tuple[Any, Any]:
    from provisa.pgwire import server as pg
    from provisa.pgwire.minted import MintedCall, MintedTokenStore
    from provisa.pgwire.minted_server import MintedTokenHandler

    call = MintedCall(
        call_id="call-1",
        role_id="analyst",
        members=("analyst",),
        qualifiers=(),
        user_id=_USER,
        org_id=_ORG,
        env=_PIN,
        tables=("orders",),
        session_vars={},
        entitlements=None,
    )

    async def _resolve(_self, _token, _call_id):
        return call

    async def _live(_self, _hash):
        return True

    async def _get_env(_db, org_id, name):
        assert (org_id, name) == (_ORG, _PIN)
        return dict(row)

    async def _nothing(*_a, **_kw):
        return None

    monkeypatch.setattr(MintedTokenStore, "resolve", _resolve)
    monkeypatch.setattr(MintedTokenStore, "live", _live)
    monkeypatch.setattr("provisa.core.env_store.get_env", _get_env)
    monkeypatch.setattr("provisa.core.env_store.renew_idle_expiry", _nothing)
    monkeypatch.setattr("provisa.api.app.ensure_serving_runtime", _nothing)
    state = SimpleNamespace(
        org_id="root", multitenancy=True, admin_db=object(), roles={}, contexts={}
    )
    handler = object.__new__(MintedTokenHandler)
    handler.send_authentication_ok = MagicMock()
    handler.handle_post_auth = MagicMock()
    handler._send_pg_error = MagicMock()
    handler._meter = MagicMock()
    monkeypatch.setattr(handler, "_app_state", lambda: state, raising=False)
    monkeypatch.setattr(handler, "_open_request", lambda: None, raising=False)
    monkeypatch.setattr(pg, "state", state)
    ctx = MagicMock()
    ctx.params = {"user": "call-1"}
    ctx.has_error = False
    ctx.session = pg.ProvisaSession()
    return handler, ctx


def test_a_minted_pgwire_connection_is_refused_an_expired_environment(monkeypatch):
    """The caller's sandbox expired after the token was minted: the minted connection is not
    served it, as a Flight SQL minted ticket is not (``admit_served_env``)."""
    from provisa.api.env_routing import utcnow
    from provisa.core.connection_loop import connection_loop

    row = {"org_id": _ORG, "name": _PIN, "expires_at": utcnow() - timedelta(seconds=1)}
    handler, ctx = _minted_handler(monkeypatch, row)
    with connection_loop():
        handler.handle_md5_password(ctx, b"tok\x00")
    assert handler._send_pg_error.called and not handler.send_authentication_ok.called, (
        f"a minted connection was admitted to environment {_PIN!r} after its expiry passed"
    )


def test_a_minted_pgwire_statement_is_refused_once_its_environment_expires(monkeypatch):
    """Admitted while the sandbox stood, a statement after its expiry is not served it."""
    from provisa.api.env_routing import utcnow
    from provisa.core.connection_loop import connection_loop
    from provisa.pgwire import server as pg
    from provisa.pgwire.client_statement import ClientStatement
    from provisa.pgwire.minted import CallTokenRefused

    row = {"org_id": _ORG, "name": _PIN, "expires_at": None}
    handler, ctx = _minted_handler(monkeypatch, row)

    def _run() -> Any:
        with connection_loop():
            handler.handle_md5_password(ctx, b"tok\x00")
            assert not handler._send_pg_error.called, handler._send_pg_error.call_args
            row["expires_at"] = utcnow() - timedelta(seconds=1)
            try:
                if not handler._admitted(ctx):
                    return "refused"
            except pg._SignedOut:
                return "signed out"
            try:
                ctx.session.call_scope.check(ClientStatement("SELECT * FROM orders"))
            except CallTokenRefused:
                return "refused"
            return True

    served = contextvars.copy_context().run(_run)
    assert served is not True, (
        f"a minted statement was served environment {_PIN!r} after its expiry passed"
    )


# --- MCP: owner rights reach the tools/list offer and the tools/call gate --------------------


@pytest.mark.asyncio
async def test_an_mcp_environment_owner_is_offered_and_may_call_what_owning_confers(monkeypatch):
    """grace's credential addresses her own environment ``dev``; owning it confers create_view
    (env_authority.ENVIRONMENT_OWNER_CAPABILITIES), which her role ``analyst`` lacks. HTTP's gates
    read it; over MCP the tools/list offer and the tools/call gate must too, or the rights the
    session settled never reach a tool that asks for them."""
    from provisa.api import app as app_module
    from provisa.api.mcp import server as mcp_server
    from provisa.core.env_authority import ENVIRONMENT_OWNER_CAPABILITIES
    from provisa.security import role_probe
    from tests.unit.test_mcp_tools_by_role import _serving, _state

    assert "create_view" in ENVIRONMENT_OWNER_CAPABILITIES

    async def _validate(_token: str, _state: Any) -> Any:
        return AuthIdentity(
            user_id=_USER, email=None, display_name=None, roles=["analyst"], credential_env="dev"
        )

    async def _roles(identity: Any, _state: Any, _org_id: str, _env: str) -> tuple[str, list[str]]:
        return "analyst", ["analyst"]

    async def _existing(_db, _org, name):
        return name

    async def _owns(_db, _org, env, user_id):
        return env == "dev" and user_id == _USER

    monkeypatch.setattr(mcp_server, "_validate_mcp_token", _validate)
    monkeypatch.setattr(mcp_server, "_roles_for_identity", _roles)
    monkeypatch.setattr(app_module, "ensure_serving_runtime", AsyncMock(return_value=None))
    monkeypatch.setattr(role_probe, "suspended", AsyncMock(return_value=False))
    monkeypatch.setattr("provisa.api.env_routing._existing_env", _existing)
    monkeypatch.setattr("provisa.core.env_authority.owns_environment", _owns)
    state = _state()
    # grace is pinned to nothing: a token's environment serves only once the pin is read
    # (REQ-1596, a pin outranks a token).
    state.admin_db = _Memberships(pin=None)
    async with _serving(state) as (_mcp, connect):
        async with connect("?tools=full", token="grace") as session:
            names = {t.name for t in (await session.list_tools()).tools}
            called = await session.call_tool("upsert_metric", {"name": "m", "expression": "x"})
    refusal = called.content[0].text if called.isError else ""
    assert "not offered" not in refusal, (
        f"tools/call refused the environment owner a tool its owner rights allow: {refusal!r}"
    )
    assert "upsert_metric" in names, (
        "tools/list did not offer the environment owner a tool its owner rights allow"
    )
