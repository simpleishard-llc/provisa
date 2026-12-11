# Copyright (c) 2026 Kenneth Stott
# Canary: b105a04c-86b0-4508-8d12-d1acd78d2c5b
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1327, REQ-1337: the platform rights checks decide with no org bound.

``platform_settings`` and ``cross_org`` are platform rights, held in the deployment org's role
definitions (``state.platform_roles``). The deployment check (``has_deployment_settings``) used to
read them from the BOUND org's definitions (``state.roles``), which with no org bound raises "No
active org bound": ``POST /admin/invites/`` from the platform plane answered 500 where it owed the
invitation or a 403. Here ``state.roles`` is the real property and no org is bound, so reading it
is the same failure the server met.
"""

# Requirements: REQ-1327, REQ-1337

from __future__ import annotations

import types
from typing import cast

import pytest
from fastapi import Request

import provisa.api.app as appmod
from provisa.api.admin import _platform_guard as guard
from provisa.api.admin import invites_router as inv
from provisa.api.errors import ApiError
from provisa.core.db import STANDARD_ROLE_RIGHTS
from provisa.core.request_context import current_org
from provisa.security.rights import ORG_ADMIN_ROLE

# The platform plane: no org is bound around these tests (tests/unit/conftest.py).
pytestmark = [pytest.mark.unbound]

ORG = "acme"

_PLATFORM_ROLES = {
    ORG_ADMIN_ROLE: {
        "capabilities": sorted(STANDARD_ROLE_RIGHTS[ORG_ADMIN_ROLE]),
        "domain_access": ["*"],
    },
    "platform_admin": {"capabilities": ["platform_settings", "cross_org"], "domain_access": []},
}


def _request(user_id: str, *roles: str) -> Request:
    identity = types.SimpleNamespace(user_id=user_id, roles=list(roles), acting_roles=list(roles))
    return cast(
        Request,
        types.SimpleNamespace(state=types.SimpleNamespace(identity=identity, active_org_id=None)),
    )


class _Result:
    def fetchone(self):
        return types.SimpleNamespace(_mapping={"id": ORG, "name": "Acme"})


class _Conn:
    async def execute_core(self, _stmt):
        return _Result()


class _Acquire:
    async def __aenter__(self):
        return _Conn()

    async def __aexit__(self, *_exc):
        return False


class _Pool:
    """The control plane holding org ``acme``: every select finds it."""

    def acquire(self):
        return _Acquire()


async def _acme_roles(_org_id):
    return [
        {
            "id": ORG_ADMIN_ROLE,
            "capabilities": sorted(STANDARD_ROLE_RIGHTS[ORG_ADMIN_ROLE]),
            "parents": [],
        }
    ]


@pytest.fixture(autouse=True)
def _platform_plane(monkeypatch):
    assert current_org.get() is None  # the platform plane: no org bound
    monkeypatch.setattr(
        type(appmod.state), "platform_roles", property(lambda _self: _PLATFORM_ROLES)
    )
    monkeypatch.setattr(inv, "_pool", lambda _request: _Pool())
    monkeypatch.setattr(inv, "_org_role_rows", _acme_roles)


async def test_the_platform_admin_invites_an_org_admin_with_no_org_bound(monkeypatch):
    granted_with: list[frozenset[str]] = []

    async def _stop(_org_id, _role_id, *, granter_capabilities):
        granted_with.append(frozenset(granter_capabilities))
        raise RuntimeError("past the gate")

    monkeypatch.setattr(inv, "resolve_invite_role", _stop)
    body = inv.CreateInviteBody(org_id=ORG, role_id=ORG_ADMIN_ROLE)
    with pytest.raises(RuntimeError, match="past the gate"):
        await inv.create_invite(body, _request("p", "platform_admin"))
    # The platform grants with its platform rights alone: it acts in no org.
    assert granted_with == [frozenset({"platform_settings", "cross_org"})]


async def test_a_caller_without_platform_rights_is_refused_not_failed():
    body = inv.CreateInviteBody(org_id=ORG, role_id=ORG_ADMIN_ROLE)
    with pytest.raises(ApiError) as err:
        await inv.create_invite(body, _request("carol", ORG_ADMIN_ROLE))
    assert err.value.status_code == 403


def test_the_deployment_check_decides_with_no_org_bound():
    assert guard.has_deployment_settings(_request("p", "platform_admin")) is True
    guard.require_deployment_settings(_request("p", "platform_admin"))
    assert guard.has_platform_settings(_request("p", "platform_admin")) is True
    assert guard.has_deployment_settings(_request("carol", ORG_ADMIN_ROLE)) is False
    with pytest.raises(ApiError) as err:
        guard.require_deployment_settings(_request("carol", ORG_ADMIN_ROLE))
    assert err.value.status_code == 403
