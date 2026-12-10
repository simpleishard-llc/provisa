# Copyright (c) 2026 Kenneth Stott
# Canary: 5b9e1d47-2c83-4f6a-9e0b-7d14a3c28f61
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1602: platform rights are the union across the roles a request ACTS as, never every role
the caller holds.

A user holding platform_admin who acts only as org_admin has no ``cross_org``: the orgs and invites
gates refuse it. The orgs and invites routers used to read ``identity.roles`` (every held role)
through their own reader; they now read ``_platform_guard.platform_rights``, the one reader.
"""

# Requirements: REQ-1602, REQ-1327, REQ-1337

from __future__ import annotations

import types
from typing import cast

import pytest
from fastapi import Request

import provisa.api.app as appmod
from provisa.api.admin import invites_router as inv
from provisa.api.admin import orgs_router
from provisa.api.errors import ApiError
from provisa.core.db import STANDARD_ROLE_RIGHTS
from provisa.security.rights import ORG_ADMIN_ROLE

# The platform plane: no org is bound around these tests (tests/unit/conftest.py).
pytestmark = [pytest.mark.unbound]

ORG = "acme"
PLATFORM_ADMIN = "platform_admin"
HELD = [PLATFORM_ADMIN, ORG_ADMIN_ROLE]

_PLATFORM_ROLES = {
    ORG_ADMIN_ROLE: {
        "capabilities": sorted(STANDARD_ROLE_RIGHTS[ORG_ADMIN_ROLE]),
        "domain_access": ["*"],
    },
    PLATFORM_ADMIN: {"capabilities": ["platform_settings", "cross_org"], "domain_access": []},
}


def _request(*, acting: list[str], held: list[str] = HELD) -> Request:
    identity = types.SimpleNamespace(user_id="pat", roles=list(held), acting_roles=list(acting))
    return cast(
        Request,
        types.SimpleNamespace(state=types.SimpleNamespace(identity=identity, active_org_id=None)),
    )


@pytest.fixture(autouse=True)
def _platform_plane(monkeypatch):
    monkeypatch.setattr(
        type(appmod.state), "platform_roles", property(lambda _self: _PLATFORM_ROLES)
    )


class _OrgRowPool:
    """The admin plane holding one org, created by someone other than the caller."""

    def acquire(self):
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc):
        return False

    async def execute_core(self, _stmt):
        row = types.SimpleNamespace(
            _mapping={
                "id": ORG,
                "name": ORG,
                "created_by": "someone-else",
                "provisioning_state": "ready",
                "provisioning_error": None,
                "isolated_engine": False,
            }
        )
        return types.SimpleNamespace(fetchone=lambda: row)


# --- orgs: the lifecycle gate ---------------------------------------------------------------------


def test_holding_platform_admin_but_acting_as_org_admin_is_refused_the_orgs_gate():
    with pytest.raises(ApiError) as err:
        orgs_router._require_platform_admin(_request(acting=[ORG_ADMIN_ROLE]))  # noqa: SLF001
    assert (err.value.status_code, err.value.code) == (403, "orgs.platform_admin_required")


def test_acting_as_platform_admin_passes_the_orgs_gate():
    orgs_router._require_platform_admin(_request(acting=[PLATFORM_ADMIN]))  # noqa: SLF001


# --- orgs: the inline cross-org view check -------------------------------------------------------


async def test_holding_platform_admin_but_acting_as_org_admin_cannot_view_anothers_org(
    monkeypatch,
):
    monkeypatch.setattr(orgs_router, "_admin_pool", _OrgRowPool)
    with pytest.raises(ApiError) as err:
        await orgs_router.org_status(ORG, _request(acting=[ORG_ADMIN_ROLE]))
    assert (err.value.status_code, err.value.code) == (403, "orgs.view_not_permitted")


async def test_acting_as_platform_admin_views_anothers_org(monkeypatch):
    monkeypatch.setattr(orgs_router, "_admin_pool", _OrgRowPool)
    record = await orgs_router.org_status(ORG, _request(acting=[PLATFORM_ADMIN]))
    assert record["id"] == ORG


# --- invites: the cross-org bypass ---------------------------------------------------------------


async def test_holding_platform_admin_but_acting_as_org_admin_gets_no_cross_org_bypass():
    request = _request(acting=[ORG_ADMIN_ROLE])
    assert inv._holds_cross_org(request.state.identity) is False  # noqa: SLF001
    with pytest.raises(ApiError) as err:
        await inv._require_org_admin(request, ORG, allow_cross_org=True)  # noqa: SLF001
    assert err.value.status_code == 403


async def test_acting_as_platform_admin_takes_the_cross_org_bypass():
    request = _request(acting=[PLATFORM_ADMIN])
    assert inv._holds_cross_org(request.state.identity) is True  # noqa: SLF001
    await inv._require_org_admin(request, ORG, allow_cross_org=True)  # noqa: SLF001
