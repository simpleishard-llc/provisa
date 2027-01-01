# Copyright (c) 2026 Kenneth Stott
# Canary: 10348573-1cd4-463a-8eb6-b50885aa54cd
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A token's owner rights are what its scopes reach among the roles its owner holds now, at every
gate: the request's, a wire session's and a data-change command's on any surface (REQ-1263,
amended 2026-12-15 twice; REQ-1528, REQ-1596)."""

# Requirements: REQ-1263, REQ-1528, REQ-1596

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from provisa.auth.models import AuthIdentity, RoleAssignment

_ORG = "acme"
_USER = "grace"
#: What owning the environment confers.
_OWNED = frozenset({"model_write", "env_admin"})
#: The org's prod role definitions: what each scope reaches.
_ROLES = {
    "analyst": {"capabilities": ["model_write"]},
    "admin": {"capabilities": ["model_write", "env_admin"]},
}


@pytest.fixture(autouse=True)
def _owner(monkeypatch) -> None:
    """``_USER`` owns every environment and holds analyst in each; the org's prod roles are
    ``_ROLES``."""
    monkeypatch.setattr(
        "provisa.core.env_authority.capabilities_within", AsyncMock(return_value=_OWNED)
    )
    monkeypatch.setattr("provisa.auth.middleware._org_roles", AsyncMock(return_value=_ROLES))
    monkeypatch.setattr("provisa.auth.derived_roles.declared_derived_roles", lambda _state: [])

    async def _read_held(_pool, _identity, _source, _defaults):
        return [RoleAssignment("analyst", "*")]

    monkeypatch.setattr("provisa.auth.held_assignments.read_held", _read_held)
    monkeypatch.setattr("provisa.auth.held_assignments.org_roles", AsyncMock(return_value=_ROLES))


def _token(scopes: list[str], roles: list[str]) -> AuthIdentity:
    """``_USER``'s personal access token scoped to ``scopes``; ``roles``: what the request's
    roles were settled to (empty on a wire session, which reads what its owner holds)."""
    return AuthIdentity(
        user_id=_USER,
        email=None,
        display_name=None,
        roles=roles,
        acting_roles=roles,
        active_org_id=_ORG,
        credential="pat",
        credential_id="hash",
        raw_claims={"scopes": scopes},
    )


def test_a_scope_its_owner_no_longer_holds_reaches_no_owner_right() -> None:
    """The token names analyst and admin; its owner holds only analyst now. Owning the environment
    gives it no right only admin carries."""
    from provisa.api.env_routing import bind_owner_capabilities

    identity = _token(["analyst", "admin"], roles=["analyst"])
    asyncio.run(bind_owner_capabilities(object(), _ORG, "dev", identity))  # type: ignore[arg-type]
    assert identity.env_capabilities == frozenset({"model_write"})


def test_a_wire_session_reads_what_its_owner_holds_now(monkeypatch) -> None:
    """A wire session's token identity carries no roles: its owner rights are narrowed by the
    scopes its owner holds as each statement is admitted, read in the served environment."""
    from provisa.api import env_routing
    from provisa.core.request_context import active_env

    read_in: list[str] = []

    async def _held(_state, identity, org_id):
        assert (identity.user_id, org_id) == (_USER, _ORG)
        read_in.append(active_env())
        return [RoleAssignment("analyst", "*")]

    monkeypatch.setattr("provisa.auth.held_assignments.held_assignments", _held)
    identity = _token(["analyst", "admin"], roles=[])
    state = SimpleNamespace(admin_db=object())
    asyncio.run(env_routing._settle_owner(state, _ORG, "dev", identity))
    assert identity.env_capabilities == frozenset({"model_write"})
    assert read_in == ["dev"]


def _rights_at_a_command(identity: AuthIdentity, surface: str) -> set[str]:
    """The rights a data-change command's admin route judges ``identity``'s call by, on a surface
    that binds its caller as every non-MCP wire surface does (principal_scope)."""
    from provisa.api.admin.capabilities import _resolved_capabilities
    from provisa.api.data_change_commands import caller_request
    from provisa.audit.context import audit_identity_scope
    from provisa.auth.derived_roles import principal_scope
    from provisa.core.request_context import serving

    state = SimpleNamespace(
        org_id="root",
        multitenancy=True,
        admin_db=object(),
        roles={"analyst": {"id": "analyst", "capabilities": [], "domain_access": ["*"]}},
        auth_config={"assignments_source": "provisa"},
        surfaces={"analyst": object()},
        contexts={"analyst": object()},
        user_attributes={},
        meta_qualifiers={},
    )

    async def _call() -> set[str]:
        with (
            serving(_ORG, "dev"),
            audit_identity_scope(identity.user_id, surface),
            principal_scope(state, identity, "analyst"),
        ):
            request = await caller_request(state, "analyst")
            return _resolved_capabilities(request.state.identity, state)

    return asyncio.run(_call())


@pytest.mark.parametrize("surface", ["pgwire", "bolt", "flight", "grpc", "http"])
def test_a_command_on_any_surface_is_judged_by_the_tokens_scopes(surface: str) -> None:
    """A token scoped to analyst calls a data-change command: owning the environment gives its
    admin route no right analyst does not reach, whichever surface carried the call."""
    rights = _rights_at_a_command(_token(["analyst"], roles=["analyst"]), surface)
    assert "model_write" in rights
    assert "env_admin" not in rights, sorted(rights)


def test_a_command_of_an_interactive_sign_in_holds_every_owner_right() -> None:
    """A sign-in that is not a token is given all ownership confers."""
    identity = AuthIdentity(
        user_id=_USER,
        email=None,
        display_name=None,
        roles=["analyst"],
        acting_roles=["analyst"],
        active_org_id=_ORG,
    )
    assert {"model_write", "env_admin"} <= _rights_at_a_command(identity, "pgwire")


def test_a_command_whose_credential_names_another_caller_is_refused() -> None:
    """The audit identity and the bound credential name one caller; a call where they differ is
    a binding fault, refused rather than judged as either."""
    from provisa.api.data_change_commands import caller_request
    from provisa.audit.context import audit_identity_scope
    from provisa.core.request_context import serving
    from provisa.entitlements.runtime import entitlements_scope

    state = SimpleNamespace(roles={"analyst": {}}, contexts={"analyst": object()}, admin_db=None)

    async def _call() -> Any:
        with (
            serving(_ORG, "dev"),
            audit_identity_scope("mallory", "pgwire"),
            entitlements_scope(_token(["analyst"], roles=["analyst"])),
        ):
            return await caller_request(state, "analyst")

    with pytest.raises(RuntimeError, match="credential bound"):
        asyncio.run(_call())
