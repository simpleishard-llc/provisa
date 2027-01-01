# Copyright (c) 2026 Kenneth Stott
# Canary: 0b7e4c2a-6d1f-4e38-9a57-c3f8e21d9b46
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An environment owner's rights reach a scope-narrowed personal access token only as far as its
scopes reach, at every gate a wire session reaches -- the data-change commands' included
(REQ-1263, REQ-1528).

REQ-1263 (amended 2026-12-15, OWNER RIGHTS FOLLOW THE TOKEN'S SCOPES) says a right the token's
scopes do not include is not given by ownership, on HTTP, MCP and every other surface alike. The
environment a session is served by settles what owning it confers on the session's identity
(``env_routing.bind_owner_capabilities``), narrowed there by the token's scopes. A data-change
command (``CALL provisa.create_relationship(...)``, the MCP tools that call one) hands its admin
route a request whose identity is rebuilt from the caller's user id and acting role
(``data_change_commands.caller_request``); that identity carries no credential, so the owner
rights settled on it are not narrowed by the scopes of the token the caller signed in with.

The session here is an MCP request bound as ``mcp.server._wrap_role_auth`` binds it: the token's
identity, its owner rights settled for the environment it is served by, the request identity, the
principal scope, the audit identity and the org and environment."""

# Requirements: REQ-1263, REQ-1528

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from provisa.auth.models import AuthIdentity, RoleAssignment
from provisa.core.env_authority import ENVIRONMENT_OWNER_CAPABILITIES

_ORG = "acme"
_ENV = "dev"
_OWNER = "grace"
#: The one scope the token carries: it registers sources and tables, and builds no relationship.
_SCOPE = "source_admin"

_ROLES: dict[str, dict] = {
    "source_admin": {
        "id": "source_admin",
        "capabilities": [
            "catalog_read",
            "source_registration",
            "table_registration",
            "lineage_report",
            "command_execution",
        ],
        "domain_access": ["*"],
    },
}


def _state() -> Any:
    return SimpleNamespace(
        org_id="root",
        multitenancy=True,
        admin_db=object(),
        auth_config={"assignments_source": "provisa"},
        roles=_ROLES,
        surfaces={_SCOPE: object()},
        contexts={_SCOPE: object()},
        user_attributes={},
        meta_qualifiers={},
    )


def _token(credential: str | None) -> AuthIdentity:
    """The environment's owner, signed in with a token scoped to ``_SCOPE`` (``credential``
    ``"pat"``), or with a credential that names no scope (None)."""
    claims: dict[str, Any] = {"scopes": [_SCOPE]} if credential == "pat" else {}
    return AuthIdentity(
        user_id=_OWNER,
        email=None,
        display_name=None,
        roles=[_SCOPE],
        acting_roles=[_SCOPE],
        active_org_id=_ORG,
        credential=credential,
        credential_id="hash" if credential == "pat" else None,
        raw_claims=claims,
    )


@pytest.fixture(autouse=True)
def _owner_of_dev(monkeypatch) -> None:
    """``_OWNER`` created ``_ENV`` and holds ``_SCOPE`` there; the org's prod role definitions are
    ``_ROLES``."""
    from provisa.auth import derived_roles, middleware
    from provisa.core import env_authority

    async def _within(_db, org_id, env, user_id):
        assert (org_id, env) == (_ORG, _ENV), (org_id, env)
        return ENVIRONMENT_OWNER_CAPABILITIES if user_id == _OWNER else frozenset()

    async def _org_roles(org_id):
        assert org_id == _ORG, org_id
        return _ROLES

    async def _read_held(_pool, _identity, _source, _defaults):
        return [RoleAssignment(_SCOPE, "*")]

    monkeypatch.setattr("provisa.auth.held_assignments.read_held", _read_held)
    monkeypatch.setattr("provisa.auth.held_assignments.org_roles", AsyncMock(return_value=_ROLES))
    monkeypatch.setattr(env_authority, "capabilities_within", _within)
    monkeypatch.setattr(middleware, "_org_roles", _org_roles)
    monkeypatch.setattr(derived_roles, "declared_derived_roles", lambda _state: [])


async def _command_rights(identity: AuthIdentity) -> set[str]:
    """The rights a data-change command's admin route judges ``identity``'s MCP call by."""
    from provisa.api.admin.capabilities import _resolved_capabilities
    from provisa.api.data_change_commands import caller_request
    from provisa.api.env_routing import bind_owner_capabilities
    from provisa.api.mcp import server as mcp_server
    from provisa.audit.context import audit_identity_scope
    from provisa.auth.derived_roles import principal_scope
    from provisa.core.request_context import serving

    state = _state()
    # What serve_session_env settles for the environment the MCP request is served by.
    await bind_owner_capabilities(state.admin_db, _ORG, _ENV, identity)
    held = mcp_server._request_identity.set(identity)
    try:
        with (
            serving(_ORG, _ENV),
            audit_identity_scope(identity.user_id, "mcp"),
            principal_scope(state, identity, _SCOPE),
        ):
            request = await caller_request(state, _SCOPE)
            return _resolved_capabilities(request.state.identity, state)
    finally:
        mcp_server._request_identity.reset(held)


def test_the_session_identity_is_narrowed_by_the_tokens_scopes() -> None:
    """The control: what the environment settles on the token's identity is ownership narrowed to
    what ``source_admin`` reaches, so no relationship right."""
    from provisa.api.env_routing import bind_owner_capabilities

    identity = _token("pat")
    asyncio.run(bind_owner_capabilities(object(), _ORG, _ENV, identity))  # type: ignore[arg-type]
    assert "create_relationship" not in identity.env_capabilities


def test_owner_rights_reach_a_command_of_an_unscoped_owner() -> None:
    """Ownership reaches the command's gate for an owner whose credential names no scope."""
    rights = asyncio.run(_command_rights(_token(None)))
    assert "create_relationship" in rights


def test_a_scoped_token_gets_no_owner_right_outside_its_scopes_at_a_command() -> None:
    """A token scoped to source_admin, held by the environment's owner, calls a data-change
    command: its admin route judges it by the token's rights, which owning the environment does
    not widen past its scopes -- as every HTTP gate judges the same token."""
    rights = asyncio.run(_command_rights(_token("pat")))
    assert "create_relationship" not in rights, sorted(rights)


# -- a Flight session's temporary tables stay in the environment they were made in -----------------
#
# REQ-1523 (amended 2026-12-15, A WIRE SESSION ENDS WHEN ITS ENVIRONMENT DOES): a Flight SQL
# session is served one environment, and once its member is pinned elsewhere it is never served
# that environment again. A Flight session (REQ-2175) outlives each call: its cookie names it, and
# its temporary tables (REQ-615) hold what its statements wrote -- rows read from the environment
# the calls were served then. Each call picks its environment again (``_resolve_and_bind_org``),
# but the session it presents is held by its user and org alone (``_session_owner``), so a call
# served the new environment is handed the old environment's tables.

_PINNED_BEFORE = "dev"
_PINNED_AFTER = "sbx"


def _flight_server() -> Any:
    """What ``ProvisaFlightServer._in_flight_session`` reads of its server: the session store and
    who the caller is (``_session_owner``)."""
    from provisa.api.flight import sessions
    from provisa.api.flight.server import ProvisaFlightServer

    return SimpleNamespace(
        _sessions=sessions.SessionStore(), _session_owner=ProvisaFlightServer._session_owner
    )


def test_a_flight_session_made_in_one_environment_is_not_served_in_another() -> None:
    """The member's Flight session holds a temporary table written while served ``dev``. Pinned to
    ``sbx`` since, its next call -- served ``sbx`` -- presents the same session: it is not handed
    the table written in ``dev``."""
    import pyarrow.flight as flight

    from provisa.api.flight.server import ProvisaFlightServer
    from provisa.audit.context import audit_identity_scope
    from provisa.compiler import temp_tables
    from provisa.core.request_context import serving

    server = _flight_server()
    with audit_identity_scope(_OWNER, "flight"), serving(_ORG, _PINNED_BEFORE):
        made = server._sessions.begin("cookie-1", ProvisaFlightServer._session_owner())
        made.temp.tables["written_in_dev"] = temp_tables.TempTable("written_in_dev", [])

    handed: list[Any] = []
    with audit_identity_scope(_OWNER, "flight"), serving(_ORG, _PINNED_AFTER):
        try:
            ProvisaFlightServer._in_flight_session(
                server,  # pyright: ignore[reportArgumentType]
                {"flight_session": "cookie-1"},
                lambda: handed.append(temp_tables.current()),
            )
        except flight.FlightUnauthorizedError:
            return  # refused: the session is not served in this environment
    assert handed and handed[0] is not made.temp, (
        "a call served environment 'sbx' was handed the Flight session whose temporary tables "
        "were written while it was served 'dev'"
    )
