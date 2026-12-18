# Copyright (c) 2026 Kenneth Stott
# Canary: 3d8f1a62-7c4e-4b95-a0d3-6e2b9f147c58
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A single-tenant Bolt session is served an environment at HELLO and reads its roles there. At
its first RUN the org is resolved and the environment worked out again: served another now, or
that one no more, the session ends (EnvironmentEnded) rather than act in the new one as the roles
read in the old (REQ-1523, REQ-1596). A session that chose none at HELLO is refused as before."""

# Requirements: REQ-1523, REQ-1596

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from provisa.api.env_routing import EnvironmentSelectionError
from provisa.auth.models import AuthIdentity
from provisa.auth.standing import EnvironmentEnded

_ORG = "acme"


def _session(monkeypatch, served_at_hello: str | None, serve) -> object:
    from provisa.bolt.session import BoltSession

    state = SimpleNamespace(org_id=_ORG, multitenancy=False, admin_db=object())
    monkeypatch.setattr("provisa.api.app.state", state, raising=False)

    async def _resolve(_state, **_kw):
        return _ORG

    monkeypatch.setattr("provisa.api.org_resolve.resolve_session_org", _resolve)
    monkeypatch.setattr("provisa.api.env_routing.serve_session_env", serve)
    session = BoltSession(MagicMock(), (5, 4))  # type: ignore[arg-type]
    monkeypatch.setattr(session, "_requested_org", lambda: None)
    session._sign_in.user_id = "grace"
    session._sign_in.identity = AuthIdentity(
        user_id="grace", email=None, display_name=None, roles=[]
    )
    session._sign_in.env = served_at_hello
    return session


def test_served_another_environment_at_the_first_run_ends_the_session(monkeypatch):
    async def _now_prod(_state, _org, _identity):
        return "prod"

    session = _session(monkeypatch, "sbx", _now_prod)
    with pytest.raises(EnvironmentEnded, match="'sbx'"):
        asyncio.run(session._ensure_org(None))  # type: ignore[attr-defined]
    assert not session._sign_in.org_resolved  # type: ignore[attr-defined]


def test_the_hello_environment_gone_at_the_first_run_ends_the_session(monkeypatch):
    async def _gone(_state, _org, _identity):
        raise EnvironmentSelectionError("environment 'sbx' expired")

    session = _session(monkeypatch, "sbx", _gone)
    with pytest.raises(EnvironmentEnded, match="expired"):
        asyncio.run(session._ensure_org(None))  # type: ignore[attr-defined]


def test_the_same_environment_at_the_first_run_serves_it(monkeypatch):
    async def _same(_state, _org, _identity):
        return "sbx"

    session = _session(monkeypatch, "sbx", _same)
    asyncio.run(session._ensure_org(None))  # type: ignore[attr-defined]
    assert session._serving() == (_ORG, "sbx")  # type: ignore[attr-defined]


def test_a_session_served_none_at_hello_is_refused_as_before(monkeypatch):
    async def _gone(_state, _org, _identity):
        raise EnvironmentSelectionError("environment 'sbx' expired")

    session = _session(monkeypatch, None, _gone)
    with pytest.raises(EnvironmentSelectionError):
        asyncio.run(session._ensure_org(None))  # type: ignore[attr-defined]
