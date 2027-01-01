# Copyright (c) 2026 Kenneth Stott
# Canary: b0005e97-002b-4700-9d69-007b7db6917c
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Every protocol serves a session the environment HTTP would (REQ-1503, REQ-1596).

pgwire, Bolt, Flight SQL, gRPC and MCP name no environment, so each is served by HTTP's rule for
a request naming none: the environment a credential was issued for, else the one a membership is
pinned to, else prod. The runtime built is that environment's, and the session's work runs with
it bound. And pgwire's pg_cancel_backend / pg_terminate_backend judge the user_management right
from the roles the principal holds in the org, not from the role claims its credential carries
(REQ-2167)."""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from provisa.api.env_routing import EnvironmentSelectionError
from provisa.auth.models import AuthIdentity
from provisa.core.request_context import current_env

_ORG = "acme"
_USER = "grace"


class _Memberships:
    """The admin plane's membership rows for the user: pinned to pin, or to nothing."""

    def __init__(self, pin: str | None) -> None:
        self._pin = pin

    @contextlib.asynccontextmanager
    async def acquire(self):
        yield self

    async def execute_core(self, _statement):
        return SimpleNamespace(fetchone=lambda: (self._pin,))


def _issued_for_dev() -> AuthIdentity:
    """A credential issued into the org's dev environment."""
    return AuthIdentity(
        user_id=_USER, email=None, display_name=None, roles=[], credential_env="dev"
    )


def _member() -> AuthIdentity:
    return AuthIdentity(user_id=_USER, email=None, display_name=None, roles=[])


#: (identity, the membership's pin, the environment the session is served by)
_CASES = {
    "credential": (_issued_for_dev, None, "dev"),
    "pinned member": (_member, "sbx", "sbx"),
    "unpinned member": (_member, None, None),
}


@pytest.fixture
def built(monkeypatch) -> list[tuple[str, Any]]:
    """Each runtime an entrypoint built: (org, environment). The org has dev and sbx."""
    runtimes: list[tuple[str, Any]] = []

    async def _exists(_admin_db, org_id, name):
        if name not in ("dev", "sbx"):
            raise EnvironmentSelectionError(f"org {org_id!r} has no environment named {name!r}")
        return name

    async def _build(org_id, env=None):
        runtimes.append((org_id, env))

    async def _resolve(_state, **_kw):
        return _ORG

    monkeypatch.setattr("provisa.api.env_routing._existing_env", _exists)
    monkeypatch.setattr("provisa.api.app.ensure_serving_runtime", _build)
    monkeypatch.setattr("provisa.api.org_resolve.resolve_session_org", _resolve)
    monkeypatch.setattr(
        "provisa.auth.held_assignments.may_act_cross_org", AsyncMock(return_value=False)
    )
    monkeypatch.setattr("provisa.bolt.session.may_act_cross_org", AsyncMock(return_value=False))
    return runtimes


def _state(pin: str | None) -> Any:
    return SimpleNamespace(
        org_id="root",
        multitenancy=True,
        admin_db=_Memberships(pin),
        auth_config={"assignments_source": "provisa"},
        platform_roles={},
        roles={},
    )


# --- each protocol's sign-in, and the environment its work runs in --------------------------


class _Refused(Exception):
    """A transport refused the session, however its wire says so."""


def _pgwire(state: Any, identity: AuthIdentity, monkeypatch) -> Any:
    from provisa.auth.held_assignments import SignIn
    from provisa.core.connection_loop import connection_loop
    from provisa.pgwire import server as pg
    from provisa.security import role_probe

    handler = object.__new__(pg.ProvisaHandler)
    handler.send_authentication_ok = MagicMock()
    handler.handle_post_auth = MagicMock()
    handler._send_pg_error = MagicMock()
    handler._meter = MagicMock()
    monkeypatch.setattr(handler, "_requested_org", lambda: None, raising=False)
    monkeypatch.setattr(pg, "state", state)
    monkeypatch.setattr(
        "provisa.auth.held_assignments.sign_in",
        AsyncMock(return_value=SignIn("analyst", ["analyst"], None, ("analyst",))),
    )
    monkeypatch.setattr(pg, "_acting", lambda *_a: ("analyst", ("analyst",), ()))
    monkeypatch.setattr(role_probe, "suspended", AsyncMock(return_value=False))
    monkeypatch.setattr(
        "provisa.auth.derived_roles.principal_scope", lambda *_a: contextlib.nullcontext()
    )
    ctx = MagicMock()
    ctx.params = {"user": _USER}
    ctx.session = pg.ProvisaSession()
    with connection_loop():
        handler._complete_auth(ctx, identity, {"default_role": "analyst"})
    if handler._send_pg_error.called:
        raise _Refused(handler._send_pg_error.call_args)
    return ctx.session._with_org(current_env.get)


def _bolt(state: Any, identity: AuthIdentity, monkeypatch) -> Any:
    from provisa.bolt.session import BoltSession

    session = BoltSession(None, (5, 4))  # type: ignore[arg-type]
    session._sign_in.identity = identity
    session._sign_in.user_id = _USER
    session._sign_in.roles = ["analyst"]
    monkeypatch.setattr(session, "_requested_org", lambda: None)
    monkeypatch.setattr("provisa.api.app.state", state, raising=False)
    seen: list[Any] = []

    def _resolve(_state, _held, named, _derived=None):
        seen.append(current_env.get())
        return named

    monkeypatch.setattr("provisa.security.meta_role.resolve_requested_role", _resolve)
    asyncio.run(session._ensure_org())
    session._meta_role(state, "analyst")
    return seen[0]


def _grpc(state: Any, identity: AuthIdentity, _monkeypatch) -> Any:
    from provisa.grpc.auth import _bind_principal_org

    async def _rpc():
        await _bind_principal_org(state, identity, None)
        return current_env.get()

    return asyncio.run(_rpc())


def _flight(state: Any, identity: AuthIdentity, _monkeypatch) -> Any:
    from provisa.api.flight.server import ProvisaFlightServer
    from provisa.core.connection_loop import connection_loop

    server = ProvisaFlightServer.__new__(ProvisaFlightServer)
    server._state = state

    def _ticket():
        server._resolve_and_bind_org({}, identity)
        return current_env.get()

    with connection_loop():
        return contextvars.copy_context().run(_ticket)


def _mcp(state: Any, identity: AuthIdentity, monkeypatch) -> Any:
    from provisa.api.mcp import server as mcp_server
    from provisa.security import role_probe

    monkeypatch.setattr(mcp_server, "_validate_mcp_token", AsyncMock(return_value=identity))
    monkeypatch.setattr(
        mcp_server, "_roles_for_identity", AsyncMock(return_value=("analyst", ["analyst"]))
    )
    monkeypatch.setattr(role_probe, "suspended", AsyncMock(return_value=False))
    monkeypatch.setattr(
        "provisa.auth.derived_roles.principal_scope", lambda *_a: contextlib.nullcontext()
    )
    seen: list[Any] = []

    async def _app(_scope, _receive, _send):
        seen.append(current_env.get())

    async def _send(message):
        raise AssertionError(f"the transport refused the call: {message}")

    middleware = mcp_server._wrap_role_auth(_app, state, require_token=True)
    scope = {"type": "http", "headers": [(b"authorization", b"Bearer t")]}
    asyncio.run(middleware(scope, None, _send))
    return seen[0]


_TRANSPORTS = {
    "pgwire": _pgwire,
    "bolt": _bolt,
    "grpc": _grpc,
    "flight": _flight,
    "mcp": _mcp,
}


@pytest.mark.parametrize("case", _CASES)
@pytest.mark.parametrize("transport", _TRANSPORTS)
def test_a_session_is_served_the_environment_http_would_serve(transport, case, built, monkeypatch):
    identity, pin, env = _CASES[case]
    bound = _TRANSPORTS[transport](_state(pin), identity(), monkeypatch)
    # The runtime built is that environment's; prod is the org's own.
    assert [(org, built_env or "prod") for org, built_env in built] == [(_ORG, env or "prod")]
    # And the work runs with it bound; prod binds as the unbound environment.
    assert bound == env


@pytest.mark.parametrize("transport", _TRANSPORTS)
def test_a_credential_for_an_environment_that_is_gone_is_refused(transport, built, monkeypatch):
    from provisa.api.env_routing import EnvironmentRefused

    gone = AuthIdentity(
        user_id=_USER, email=None, display_name=None, roles=[], credential_env="removed"
    )
    if transport == "mcp":
        from provisa.api.mcp import server as mcp_server

        answered: list[dict] = []

        async def _sent(message):
            answered.append(message)

        monkeypatch.setattr(mcp_server, "_validate_mcp_token", AsyncMock(return_value=gone))
        middleware = mcp_server._wrap_role_auth(AsyncMock(), _state(None), require_token=True)
        scope = {"type": "http", "headers": [(b"authorization", b"Bearer t")]}
        asyncio.run(middleware(scope, None, _sent))
        assert answered[0]["status"] == 401
    else:
        import pyarrow.flight as flight

        with pytest.raises((_Refused, EnvironmentRefused, flight.FlightUnauthorizedError)):
            _TRANSPORTS[transport](_state(None), gone, monkeypatch)
    assert built == []


def test_the_serving_runtime_names_its_environment():
    """No default: an entrypoint that names none does not pass the type check."""
    import inspect

    from provisa.api.app import ensure_serving_runtime

    env = inspect.signature(ensure_serving_runtime).parameters["env"]
    assert env.default is inspect.Parameter.empty
    assert env.annotation in (str, "str")


# --- pgwire: ending another user's statement takes a right the principal holds -----------------


def _pg_session(user_id: str, claims: list[str], held: tuple[str, ...]):
    from provisa.pgwire.server import ProvisaSession

    session = ProvisaSession()
    session.org_id, session.env, session.user_id = _ORG, "prod", user_id
    session.identity = AuthIdentity(user_id=user_id, email=None, display_name=None, roles=claims)
    session.held_roles = held
    return session


@pytest.fixture
def org_roles(monkeypatch):
    roles = {"admin": {"capabilities": ["user_management"]}, "analyst": {"capabilities": []}}
    monkeypatch.setattr(
        "provisa.api.app.state", SimpleNamespace(org_id="root", roles=roles), raising=False
    )


@pytest.mark.usefixtures("org_roles")
def test_a_role_claim_the_org_does_not_grant_ends_no_other_users_statement():
    caller = _pg_session(_USER, claims=["admin"], held=("analyst",))
    assert not caller._may_end(_pg_session("other", claims=[], held=("analyst",)))


@pytest.mark.usefixtures("org_roles")
def test_a_held_user_management_role_ends_another_users_statement_whatever_is_claimed():
    caller = _pg_session(_USER, claims=[], held=("admin",))
    assert caller._may_end(_pg_session("other", claims=[], held=("analyst",)))


@pytest.mark.usefixtures("org_roles")
def test_a_user_ends_their_own_statement_and_never_another_orgs():
    caller = _pg_session(_USER, claims=[], held=("analyst",))
    assert caller._may_end(_pg_session(_USER, claims=[], held=("analyst",)))
    elsewhere = _pg_session("other", claims=[], held=("analyst",))
    elsewhere.org_id = "other-org"
    assert not _pg_session(_USER, claims=[], held=("admin",))._may_end(elsewhere)
