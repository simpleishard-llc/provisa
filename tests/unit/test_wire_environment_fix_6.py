# Copyright (c) 2026 Kenneth Stott
# Canary: 186007d8-0c2a-4f1a-92ea-275d4fa2d798
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A pin outranks a token, and owner rights follow a token's scopes (REQ-1596 and REQ-1263, both
amended 2026-12-15; REQ-1528).

A member pinned to an environment is served only there: a personal access token of theirs that
addresses another is refused, HTTP and the wire protocols alike (both pick the environment through
``resolve_selected_env``). An environment owner's rights reach a scope-narrowed token only as far
as its scopes reach, and a session served prod carries no owner right."""

# Requirements: REQ-1263, REQ-1503, REQ-1528, REQ-1596

from __future__ import annotations

import asyncio
import contextlib
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from provisa.auth.models import AuthIdentity

_ORG = "acme"
_USER = "grace"


class _Memberships:
    """The admin plane's membership row for the user: pinned to ``pin`` (None: to nothing)."""

    def __init__(self, pin: str | None) -> None:
        self.pin = pin
        self.reads = 0

    @contextlib.asynccontextmanager
    async def acquire(self):
        yield self

    async def execute_core(self, _statement):
        self.reads += 1
        return SimpleNamespace(fetchone=lambda: (self.pin,))


@pytest.fixture
def environments(monkeypatch) -> None:
    """``dev`` and ``sbx`` both stand and carry no expiry."""

    async def _get_env(_db, org_id, name):
        assert org_id == _ORG and name in ("dev", "sbx"), (org_id, name)
        return {"org_id": org_id, "name": name, "expires_at": None, "idle_ttl_seconds": None}

    monkeypatch.setattr("provisa.core.env_store.get_env", _get_env)
    monkeypatch.setattr("provisa.core.env_store.renew_idle_expiry", AsyncMock(return_value=None))


def _member(credential_env: str | None = None, scopes: list[str] | None = None) -> AuthIdentity:
    identity = AuthIdentity(
        user_id=_USER,
        email=None,
        display_name=None,
        roles=[],
        credential_env=credential_env,
    )
    if scopes is not None:
        identity.credential = "pat"
        identity.credential_id = "hash"
        identity.raw_claims = {"scopes": scopes}
        # Its owner holds every scope now, as the request's roles were settled (REQ-1263).
        identity.roles = list(scopes)
    return identity


def _select(pin: str | None, identity: AuthIdentity, requested: str | None = None) -> str:
    from provisa.api.env_routing import resolve_selected_env

    return asyncio.run(
        resolve_selected_env(_Memberships(pin), _ORG, identity, requested, {"environment_switch"})
    )


def test_a_token_addressing_another_environment_than_the_pin_is_refused(environments):
    """REQ-1596: the pin is the only environment a confined member is served; a token issued into
    ``dev`` before the member was pinned to ``sbx`` is refused, never served ``dev``."""
    from provisa.api.env_routing import EnvironmentRightError

    with pytest.raises(EnvironmentRightError, match="confined to environment 'sbx'"):
        _select("sbx", _member(credential_env="dev"))


def test_naming_the_pin_does_not_admit_a_token_addressing_another(environments):
    """Naming the pinned environment in the header does not reconcile the two: the credential
    addresses ``dev`` and the membership is confined to ``sbx``, so neither can be served."""
    from provisa.api.env_routing import EnvironmentRightError

    with pytest.raises(EnvironmentRightError):
        _select("sbx", _member(credential_env="dev"), requested="sbx")


def test_a_token_addressing_the_pinned_environment_is_served_it(environments):
    assert _select("sbx", _member(credential_env="sbx")) == "sbx"


def test_an_unpinned_member_is_served_their_tokens_environment(environments):
    assert _select(None, _member(credential_env="dev")) == "dev"


def test_a_pinned_member_without_a_token_environment_is_served_the_pin(environments):
    """A demo-sandbox visitor's credential addresses no environment: the pin serves, unchanged."""
    assert _select("sbx", _member()) == "sbx"


def _owner(monkeypatch, scope_rights: dict[str, list[str]]) -> None:
    """``_USER`` owns every environment, which confers ``model_write`` and ``env_admin``; the org's
    prod role definitions give each scope role ``scope_rights``."""
    from provisa.core import env_authority

    monkeypatch.setattr(
        env_authority,
        "capabilities_within",
        AsyncMock(return_value=frozenset({"model_write", "env_admin"})),
    )
    roles = {role: {"capabilities": rights} for role, rights in scope_rights.items()}
    monkeypatch.setattr("provisa.auth.middleware._org_roles", AsyncMock(return_value=roles))


def test_owner_rights_reach_a_scoped_token_only_as_far_as_its_scopes(monkeypatch):
    """REQ-1263: a right no scope of the token carries is not given by owning the environment."""
    from provisa.api.env_routing import bind_owner_capabilities

    _owner(monkeypatch, {"analyst": ["model_write"], "admin": ["env_admin", "model_write"]})
    identity = _member(credential_env="dev", scopes=["analyst"])
    asyncio.run(bind_owner_capabilities(object(), _ORG, "dev", identity))
    assert identity.env_capabilities == frozenset({"model_write"})


def test_owner_rights_reach_an_interactive_session_whole(monkeypatch):
    """A session that is not a token carries no scopes: ownership confers all it confers."""
    from provisa.api.env_routing import bind_owner_capabilities

    _owner(monkeypatch, {"analyst": ["model_write"]})
    identity = _member()
    asyncio.run(bind_owner_capabilities(object(), _ORG, "dev", identity))
    assert identity.env_capabilities == frozenset({"model_write", "env_admin"})


def test_a_session_served_prod_holds_no_owner_right(monkeypatch):
    """REQ-1528: prod confers nothing by being owned, whatever an earlier binding of the same
    identity settled -- a wire session served prod clears it."""
    from provisa.api.env_routing import serve_session_env

    identity = _member()
    identity.env_capabilities = frozenset({"model_write"})
    state = SimpleNamespace(admin_db=_Memberships(None), multitenancy=False)
    assert asyncio.run(serve_session_env(state, _ORG, identity)) == "prod"
    assert identity.env_capabilities == frozenset()
