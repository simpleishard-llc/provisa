# Copyright (c) 2026 Kenneth Stott
# Canary: 3f0d4c1e-8b2a-4e57-9a61-5c7e2d9b4a10
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A wire session served a non-production environment reads nothing of another one (REQ-1503,
REQ-1596, REQ-1602).

HTTP reads a tenant member's role assignments in the environment the request is served by
(provisa.auth.middleware: the read is bound to ``resolve_selected_env``'s answer), because a
pinned or sandbox environment holds its members' assignments in its own schema. A wire session
served that environment must read them there too, and build a role set's meta-role there: the
roles it holds in production are not what it holds in the environment it is served. A code call's
table reads, made by a session served an environment, are read from that environment through the
minted-token listener, never from production. And Flight SQL's ticketless metadata answers a
credential issued for an environment from that environment's catalog."""

# Requirements: REQ-1503, REQ-1596, REQ-1602, REQ-2226

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from provisa.auth.models import AuthIdentity, RoleAssignment
from provisa.core.request_context import current_env

_ORG = "acme"
_USER = "grace"


class _Memberships:
    """The admin plane's membership row for the user: pinned to ``pin``, or to nothing."""

    def __init__(self, pin: str | None) -> None:
        self._pin = pin

    @contextlib.asynccontextmanager
    async def acquire(self):
        yield self

    async def execute_core(self, _statement):
        return SimpleNamespace(fetchone=lambda: (self._pin,))


def _issued_for_dev() -> AuthIdentity:
    return AuthIdentity(
        user_id=_USER, email=None, display_name=None, roles=[], credential_env="dev"
    )


def _member() -> AuthIdentity:
    return AuthIdentity(user_id=_USER, email=None, display_name=None, roles=[])


#: (identity, the membership's pin, the environment HTTP serves the principal)
_CASES = {
    "credential for dev": (_issued_for_dev, None, "dev"),
    "member pinned to sbx": (_member, "sbx", "sbx"),
}


def _state(pin: str | None, *, multitenancy: bool = True) -> Any:
    return SimpleNamespace(
        org_id="root",
        multitenancy=multitenancy,
        admin_db=_Memberships(pin),
        auth_config={"assignments_source": "provisa", "default_role": "analyst"},
        platform_roles={},
        roles={},
        contexts={"analyst": object()},
        meta_qualifiers={},
    )


@pytest.fixture
def read_in(monkeypatch) -> list[Any]:
    """The environment bound each time a principal's role assignments were read."""
    seen: list[Any] = []

    async def _get_env(_admin_db, org_id, name):
        # The org's environments table: dev and sbx, neither carrying an expiry.
        if name not in ("dev", "sbx"):
            return None
        return {"org_id": org_id, "name": name, "expires_at": None, "idle_ttl_seconds": None}

    async def _build(_org_id, _env=None):
        return None

    async def _resolve(_state, **_kw):
        return _ORG

    async def _read_held(_pool, _identity, _source, _defaults):
        seen.append(current_env.get())
        return [RoleAssignment("analyst", "*")]

    monkeypatch.setattr("provisa.core.env_store.get_env", _get_env)
    monkeypatch.setattr("provisa.core.env_store.renew_idle_expiry", AsyncMock(return_value=None))
    monkeypatch.setattr("provisa.api.app.ensure_serving_runtime", _build)
    monkeypatch.setattr("provisa.api.org_resolve.resolve_session_org", _resolve)
    monkeypatch.setattr("provisa.auth.held_assignments.read_held", _read_held)
    monkeypatch.setattr(
        "provisa.auth.held_assignments.may_act_cross_org", AsyncMock(return_value=False)
    )
    monkeypatch.setattr("provisa.bolt.session.may_act_cross_org", AsyncMock(return_value=False))
    from provisa.security import role_probe

    monkeypatch.setattr(role_probe, "suspended", AsyncMock(return_value=False))
    return seen


# --- each protocol's sign-in reads the roles held where the session is served ----------------


def _pgwire(state: Any, identity: AuthIdentity, monkeypatch) -> None:
    from provisa.core.connection_loop import connection_loop
    from provisa.pgwire import server as pg

    handler = object.__new__(pg.ProvisaHandler)
    handler.send_authentication_ok = MagicMock()
    handler.handle_post_auth = MagicMock()
    handler._send_pg_error = MagicMock()
    handler._meter = MagicMock()
    monkeypatch.setattr(handler, "_requested_org", lambda: None, raising=False)
    monkeypatch.setattr(pg, "state", state)
    monkeypatch.setattr(pg, "_acting", lambda *_a: ("analyst", ("analyst",), ()))
    ctx = MagicMock()
    ctx.params = {"user": _USER}
    ctx.session = pg.ProvisaSession()
    with connection_loop():
        handler._complete_auth(ctx, identity, {"default_role": "analyst"})
    assert not handler._send_pg_error.called, handler._send_pg_error.call_args


def _bolt(state: Any, identity: AuthIdentity, monkeypatch) -> None:
    from provisa.bolt.session import BoltSession

    session = BoltSession(None, (5, 4))  # type: ignore[arg-type]
    session._sign_in.identity = identity
    session._sign_in.user_id = _USER
    session._sign_in.standing = MagicMock()
    session._sign_in.roles_unread = True
    monkeypatch.setattr(session, "_requested_org", lambda: None)
    monkeypatch.setattr("provisa.api.app.state", state, raising=False)

    async def _sign_in():
        await session._ensure_org()
        await session._read_org_roles(state)

    asyncio.run(_sign_in())


def _grpc(state: Any, identity: AuthIdentity, monkeypatch) -> None:
    from provisa.grpc import auth as grpc_auth
    from provisa.usage.delivery import Answer
    from provisa.grpc.rpc_scope import rpc_scope

    monkeypatch.setattr(grpc_auth, "validate_grpc_credential", AsyncMock(return_value=identity))
    monkeypatch.setattr("provisa.auth.bearer.authorize_role", lambda *a: a[2])
    monkeypatch.setattr("provisa.auth.derived_roles.bind_principal_session_vars", lambda *_a: None)
    context = MagicMock()
    context.peer.return_value = "ipv4:127.0.0.1:1"
    with rpc_scope() as rpc:
        grpc_auth._authenticate(rpc, context, state, "t", None, None, "m", Answer())
    assert not context.abort.called, context.abort.call_args


def _flight(state: Any, identity: AuthIdentity, monkeypatch) -> None:
    from provisa.api.flight.server import ProvisaFlightServer

    monkeypatch.setattr("provisa.auth.bearer.authorize_role", lambda *a: a[2])
    server = ProvisaFlightServer.__new__(ProvisaFlightServer)
    server._state = state
    monkeypatch.setattr(server, "_authenticate", lambda _credential: identity, raising=False)
    server.do_handshake(MagicMock(), [json.dumps({"token": "t"}).encode()])


def _mcp(state: Any, identity: AuthIdentity, monkeypatch, resolve=None) -> None:
    from provisa.api.mcp import server as mcp_server

    monkeypatch.setattr(mcp_server, "_validate_mcp_token", AsyncMock(return_value=identity))
    monkeypatch.setattr(
        "provisa.auth.derived_roles.principal_scope", lambda *_a: contextlib.nullcontext()
    )
    monkeypatch.setattr(
        "provisa.security.meta_role.resolve_requested_role",
        resolve or (lambda _s, _held, named: named),
    )

    async def _app(_scope, _receive, _send):
        return None

    async def _send(message):
        raise AssertionError(f"the transport refused the call: {message}")

    middleware = mcp_server._wrap_role_auth(_app, state, require_token=True)
    scope = {"type": "http", "headers": [(b"authorization", b"Bearer t")]}
    asyncio.run(middleware(scope, None, _send))


_TRANSPORTS = {
    "pgwire": _pgwire,
    "bolt": _bolt,
    "grpc": _grpc,
    "flight": _flight,
    "mcp": _mcp,
}


@pytest.mark.parametrize("case", _CASES)
@pytest.mark.parametrize("transport", _TRANSPORTS)
def test_a_sign_in_reads_the_roles_held_in_the_environment_it_is_served(
    transport, case, read_in, monkeypatch
):
    identity, pin, env = _CASES[case]
    contextvars.copy_context().run(_TRANSPORTS[transport], _state(pin), identity(), monkeypatch)
    # HTTP reads a tenant member's assignments with the served environment bound; so must every
    # wire sign-in, or a role held only in production is held in the environment it serves.
    assert read_in, "the sign-in read no assignments"
    assert set(read_in) == {env}


def test_mcp_builds_a_role_sets_meta_role_in_the_environment_it_serves(read_in, monkeypatch):
    """A set of held roles acts as its meta-role, which must exist in the runtime the tool calls
    run in: built in production's, it is unknown where the session is served (the failure HTTP
    fixed in provisa.auth.middleware for "meta:analyst+sandbox")."""
    built_in: list[Any] = []

    def _resolve(_state, _held, named):
        built_in.append(current_env.get())
        return named

    contextvars.copy_context().run(_mcp, _state("sbx"), _member(), monkeypatch, _resolve)
    assert built_in == ["sbx"]


# --- a code call's table reads are read where its caller is served ---------------------------


def test_a_code_calls_minted_pgwire_session_reads_its_callers_environment(monkeypatch):
    """A visitor pinned to a sandbox environment runs a code function whose tables are read
    through the minted-token pgwire listener. The listener must serve the sandbox, never prod:
    served prod, the pin that exists to keep the visitor out of production is bypassed."""
    from provisa.codesource import table_reads
    from provisa.core.connection_loop import connection_loop
    from provisa.core.request_context import serving
    from provisa.pgwire import server as pg
    from provisa.pgwire.minted import MintedTokenStore
    from provisa.pgwire.minted_server import MintedTokenHandler

    minted: list[Any] = []

    async def _mint(_self, call, **_kw):
        minted.append(call)
        return "tok"

    async def _retire(_self, _token):
        return None

    async def _resolve(_self, _token, _call_id):
        return minted[0]

    monkeypatch.setattr(MintedTokenStore, "mint", _mint)
    monkeypatch.setattr(MintedTokenStore, "retire", _retire)
    monkeypatch.setattr(MintedTokenStore, "resolve", _resolve)
    monkeypatch.setattr(table_reads, "_address", lambda _state, remote: ("127.0.0.1", 1, "disable"))
    monkeypatch.setattr("provisa.security.meta_role.acting_roles", lambda _s, role: (role,))
    monkeypatch.setattr("provisa.audit.context.asking_user", lambda: _USER)
    built: list[tuple[str, str]] = []

    async def _build(org_id, env):
        built.append((org_id, env))

    # The minted connection may reach a worker that has not built the caller's runtime (REQ-1900).
    monkeypatch.setattr("provisa.api.app.ensure_serving_runtime", _build)

    async def _get_env(_admin_db, org_id, name):
        # The org's environments table: the sandbox, carrying no expiry. The minted connection is
        # admitted only while it serves (REQ-1523).
        assert (org_id, name) == (_ORG, "sbx")
        return {"org_id": org_id, "name": name, "expires_at": None, "idle_ttl_seconds": None}

    monkeypatch.setattr("provisa.core.env_store.get_env", _get_env)
    monkeypatch.setattr("provisa.core.env_store.renew_idle_expiry", AsyncMock(return_value=None))
    monkeypatch.setattr("provisa.entitlements.runtime.captured_entitlements", lambda: None)

    state = _state("sbx")
    caller = SimpleNamespace(role_id="analyst", correlation_id="call-1")
    payload = {"t": {"kind": "table_ref", "ref": "orders"}}

    async def _call():
        async with table_reads.readable(state, caller, payload, remote=None, local="pgwire"):  # type: ignore[arg-type]
            pass

    with serving(_ORG, "sbx"):
        asyncio.run(_call())
    assert minted, "no token was minted for the call"

    handler = object.__new__(MintedTokenHandler)
    handler.send_authentication_ok = MagicMock()
    handler.handle_post_auth = MagicMock()
    handler._send_pg_error = MagicMock()
    handler._meter = MagicMock()
    monkeypatch.setattr(handler, "_app_state", lambda: state, raising=False)
    ctx = MagicMock()
    ctx.params = {"user": "call-1"}
    ctx.session = pg.ProvisaSession()
    with connection_loop():
        handler.handle_md5_password(ctx, b"tok\x00")
    assert not handler._send_pg_error.called, handler._send_pg_error.call_args
    assert ctx.session.serving() == (_ORG, "sbx")
    assert built == [(_ORG, "sbx")]


# --- Flight SQL's ticketless metadata answers from the credential's environment ---------------


def test_flight_catalog_metadata_is_answered_from_the_credentials_environment(read_in, monkeypatch):
    """list_flights / get_flight_info / get_schema on a single-tenant deployment, presented a
    credential issued for dev: HTTP serves that credential dev (resolve_selected_env), and so does
    a Flight ticket (serve_session_env). The catalog it is listed must be dev's, read as the roles
    held in dev -- not production's."""
    from provisa.api.flight.server import ProvisaFlightServer

    monkeypatch.setattr("provisa.auth.bearer.authorize_role", lambda *a: a[2])
    server = ProvisaFlightServer.__new__(ProvisaFlightServer)
    server._state = _state(None, multitenancy=False)
    monkeypatch.setattr(server, "_auth_active", lambda: True, raising=False)
    monkeypatch.setattr(server, "_authenticate", lambda _c: _issued_for_dev(), raising=False)
    context = MagicMock()
    context.get_middleware.return_value = SimpleNamespace(headers={"authorization": ["Bearer t"]})
    listed_in: list[Any] = []

    def _body(_role):
        listed_in.append(current_env.get())

    from provisa.core.connection_loop import connection_loop

    with connection_loop():
        contextvars.copy_context().run(server._as_catalog_role, context, _body)
    assert listed_in == ["dev"]


# --- owning the environment a wire session is served confers what it does on HTTP -------------


@pytest.mark.parametrize("transport", _TRANSPORTS)
def test_a_wire_session_holds_what_owning_its_environment_confers(transport, read_in, monkeypatch):
    """HTTP settles what owning the served environment confers once the environment is bound
    (provisa.api.env_routing.bind_owner_capabilities, REQ-1528). A wire session served the same
    environment by the same principal holds the same rights there."""
    from provisa.core import env_authority

    monkeypatch.setattr(env_authority, "environment_owner", AsyncMock(return_value=_USER))
    identity = _issued_for_dev()
    contextvars.copy_context().run(_TRANSPORTS[transport], _state(None), identity, monkeypatch)
    assert identity.env_capabilities == env_authority.ENVIRONMENT_OWNER_CAPABILITIES


# --- a Bolt RUN lets go of the org and environment it bound, whatever it raised ----------------


def test_a_bolt_run_that_raises_before_it_executes_lets_go_of_its_serving(monkeypatch):
    """The org and environment a RUN binds are reset however it ends: a raise between the
    binding and the statement's execution leaves neither bound on the connection's task."""
    from provisa.bolt.session import BoltSession, State
    from provisa.core.request_context import current_org

    app_state = SimpleNamespace(multitenancy=False, federation_engine=None)
    monkeypatch.setattr("provisa.api.app.state", app_state, raising=False)
    monkeypatch.setattr("provisa.executor.redirect.delivery_from_request", lambda **_kw: None)
    from provisa.security import role_probe

    monkeypatch.setattr(role_probe, "suspended", AsyncMock(return_value=False))
    session = BoltSession(MagicMock(), (5, 4))  # type: ignore[arg-type]
    session.state = State.READY
    session._sign_in.roles = ["analyst"]
    session._sign_in.role_id = "analyst"
    session._sign_in.org_id, session._sign_in.env = _ORG, "dev"
    session._sign_in.org_resolved = True
    monkeypatch.setattr(session, "_derived_held", lambda _s: lambda _r: False)
    monkeypatch.setattr(session, "_resolve_db", lambda _db, _held: ("analyst", False))

    def _fails() -> None:
        raise RuntimeError("ending the last request failed")

    monkeypatch.setattr(session, "_end_request", _fails)

    async def _run():
        before = current_org.get(), current_env.get()
        with pytest.raises(RuntimeError, match="ending the last request failed"):
            await session.handle_run(["MATCH (n) RETURN n", {}, {"db": "provisa_analyst"}])
        return before, (current_org.get(), current_env.get())

    before, after = asyncio.run(_run())
    assert after == before != (_ORG, "dev")
