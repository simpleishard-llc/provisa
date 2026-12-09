# Copyright (c) 2026 Kenneth Stott
# Canary: e25e2482-14ae-4ea4-b4a1-2b25b6f9a7c9
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1300, REQ-1327: the platform administrator deletes an org from the platform plane, where its
request is bound to no org.

``cross_org`` is a platform right, read from the deployment org's role definitions
(``state.platform_roles``). The org-admin gate used to read it from the BOUND org's definitions
(``state.roles``), which with no org bound refuses with "No active org bound" -- the delete
answered 500. Here ``state.roles`` is the real property and no org is bound, so reading it is the
same failure the server met.
"""

# Requirements: REQ-1300, REQ-1327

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


def _stop(*_a, **_k):
    raise RuntimeError("past the gate")


def _no_membership_read(_request):
    raise AssertionError("the gate read a membership row for a caller acting in no org")


@pytest.fixture(autouse=True)
def _platform_plane(monkeypatch):
    assert current_org.get() is None  # the platform plane: no org bound
    monkeypatch.setattr(
        type(appmod.state), "platform_roles", property(lambda _self: _PLATFORM_ROLES)
    )
    monkeypatch.setattr(inv, "_pool", _no_membership_read)
    monkeypatch.setattr(orgs_router, "_admin_pool", _stop)


async def test_the_platform_admin_deletes_an_org_with_no_org_bound():
    with pytest.raises(RuntimeError, match="past the gate"):
        await orgs_router.delete_org(ORG, _request("p", "platform_admin"), confirm=ORG)


async def test_the_platform_admin_appoints_an_org_admin_with_no_org_bound():
    with pytest.raises(RuntimeError, match="past the gate"):
        await orgs_router.grant_org_admin_role(ORG, "bob", _request("p", "platform_admin"))


async def test_a_caller_acting_in_no_org_without_cross_org_is_refused_not_failed():
    with pytest.raises(ApiError) as err:
        await orgs_router.delete_org(ORG, _request("carol", ORG_ADMIN_ROLE), confirm=ORG)
    assert err.value.status_code == 403
