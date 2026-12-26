# Copyright (c) 2026 Kenneth Stott
# Canary: 3f6b1d82-7c4e-4a95-9e21-b8d05c7a4e63
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A member pinned to one environment is served that one only, whatever credential they present
(REQ-1503, REQ-1523, REQ-1596).

REQ-1596 makes the pin the only place a confined member can be served: naming any other
environment, prod included, is refused. REQ-1503 makes a personal access token address the
environment it was issued into. A token issued before its owner was pinned still addresses its
own environment, so the two meet when a member holding one is pinned elsewhere. REQ-1523 (amended
2026-12-15) settles it for a session that is already open: once the member is pinned elsewhere,
the session ends at its next statement and is never served that environment again. The same rule
picks the environment of a new session, so a session opened after the pin is not served the
token's environment either."""

# Requirements: REQ-1503, REQ-1523, REQ-1596

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import time
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from provisa.auth.models import AuthIdentity, RoleAssignment

_ORG = "acme"
_USER = "grace"
#: The environment the member's token was issued into, before the pin.
_TOKEN_ENV = "dev"
#: The environment the member is confined to afterwards.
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


def _token_holder() -> AuthIdentity:
    """The member, signed in with a personal access token issued into ``_TOKEN_ENV``."""
    return AuthIdentity(
        user_id=_USER,
        email=None,
        display_name=None,
        roles=[],
        credential_env=_TOKEN_ENV,
    )


def _state(memberships: _Memberships) -> Any:
    return SimpleNamespace(
        org_id="root",
        multitenancy=True,
        admin_db=memberships,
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


@pytest.fixture
def environments(monkeypatch) -> _Watch:
    """Both environments stand and carry no expiry; the member holds analyst throughout; the
    returned watch is the access stamps a pin write advances."""
    watch = _Watch()

    async def _get_env(_db, org_id, name):
        assert org_id == _ORG and name in (_TOKEN_ENV, _PIN), (org_id, name)
        return {"org_id": org_id, "name": name, "expires_at": None, "idle_ttl_seconds": None}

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
    monkeypatch.setattr(
        "provisa.core.env_authority.capabilities_within", AsyncMock(return_value=frozenset())
    )
    monkeypatch.setattr("provisa.api.app.ensure_serving_runtime", _build)
    monkeypatch.setattr("provisa.api.org_resolve.resolve_session_org", _resolve)
    monkeypatch.setattr("provisa.auth.held_assignments.read_held", _read_held)
    monkeypatch.setattr(
        "provisa.auth.held_assignments.may_act_cross_org", AsyncMock(return_value=False)
    )
    monkeypatch.setattr("provisa.auth.access_watch.of", lambda _state: watch)
    monkeypatch.setattr("provisa.auth.standing._identity_now", _identity_now)
    monkeypatch.setattr("provisa.auth.standing._loaded", AsyncMock(return_value=None))
    from provisa.security import role_probe

    monkeypatch.setattr(role_probe, "suspended", AsyncMock(return_value=False))
    return watch


def test_a_pinned_member_is_not_served_the_environment_their_token_addresses(environments):
    """The rule every protocol picks a session's environment by (HTTP's, for a request naming
    none): a member pinned to ``sbx`` presenting a token issued into ``dev`` is served ``sbx`` or
    refused -- never ``dev``, which the pin exists to keep them out of."""
    from provisa.api.env_routing import EnvironmentRefused, serve_session_env

    state = _state(_Memberships(pin=_PIN))

    async def _serve() -> str:
        try:
            return await serve_session_env(state, _ORG, _token_holder())
        except EnvironmentRefused:
            return "refused"

    served = asyncio.run(_serve())
    assert served != _TOKEN_ENV, (
        f"a member pinned to {_PIN!r} was served {_TOKEN_ENV!r}, the environment their token "
        "addresses"
    )


def test_a_pgwire_session_on_a_token_ends_once_its_member_is_pinned_elsewhere(
    environments, monkeypatch
):
    """REQ-1523: a session served the token's environment while its member was unpinned ends at
    its next statement once the member is pinned to another environment -- the pin write moves
    the access stamps, the session reads its sign-in again, and it is served ``dev`` no more."""
    from provisa.auth import standing
    from provisa.core.connection_loop import connection_loop
    from provisa.pgwire import server as pg

    memberships = _Memberships(pin=None)
    state = _state(memberships)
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
            handler._complete_auth(ctx, _token_holder(), {"default_role": "analyst"})
            assert not handler._send_pg_error.called, handler._send_pg_error.call_args
            assert ctx.session.serving() == (_ORG, _TOKEN_ENV)
            assert handler._admitted(ctx) is True  # unpinned: the token's environment serves
            # The member is pinned to another environment: the write advances the stamps.
            memberships.pin = _PIN
            environments.org += 1
            try:
                return handler._admitted(ctx)
            except pg._SignedOut:
                return "signed out"

    served = contextvars.copy_context().run(_run)
    assert served == "signed out", (
        f"the session was still served {_TOKEN_ENV!r} after its member was pinned to {_PIN!r}"
    )
