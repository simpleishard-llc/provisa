# Copyright (c) 2026 Kenneth Stott
# Canary: 7e3f2c91-b4a0-4d87-9c56-1f2e8d05a3c9
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1327, REQ-1337: platform rights in SECTION_RIGHTS are checked with no org bound.

``stores`` and ``regions`` require ``platform_settings`` + ``cross_org``, which are platform rights
read from the DEPLOYMENT org's definitions (``state.platform_roles``). Before the fix,
``_require_rights_of`` called ``has_capability_request`` for every right; for a platform right that
path called ``state.roles`` which raises "No active org bound" with no org bound. The correct answer
is a 403 (caller lacks the right), never a 500.
"""

# Requirements: REQ-1327, REQ-1337

from __future__ import annotations

import types
from typing import cast

import pytest
from fastapi import Request

import provisa.api.app as appmod
from provisa.api.admin import import_router as ir
from provisa.api.errors import ApiError
from provisa.core.db import STANDARD_ROLE_RIGHTS
from provisa.security.rights import ORG_ADMIN_ROLE

# The platform plane: no org is bound around these tests (tests/unit/conftest.py).
pytestmark = [pytest.mark.unbound]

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


@pytest.fixture(autouse=True)
def _platform_plane(monkeypatch):
    assert True  # no org bound (pytestmark unbound handles it)
    monkeypatch.setattr(
        type(appmod.state), "platform_roles", property(lambda _self: _PLATFORM_ROLES)
    )


def test_an_unbound_caller_without_platform_rights_gets_403_not_500():
    """An org_admin caller with no org bound declaring ``stores`` is refused (403), never 500.

    Before the fix: ``has_capability_request`` reached ``state.roles`` which raised
    "No active org bound". After the fix: platform rights are read from ``state.platform_roles``
    via ``platform_rights()``, which never consults the bound org.
    """
    with pytest.raises(ApiError) as err:
        ir._require_rights_of(
            _request("carol", ORG_ADMIN_ROLE), {"stores": ir.SECTION_RIGHTS["stores"]}
        )
    assert err.value.status_code == 403


def test_an_unbound_platform_admin_passes_the_stores_check():
    """A platform_admin with no org bound is allowed to import ``stores``."""
    ir._require_rights_of(_request("p", "platform_admin"), {"stores": ir.SECTION_RIGHTS["stores"]})


def test_anonymous_passes_the_stores_check():
    """Dev mode (no auth configured) is allowed, matching every other admin gate."""
    ir._require_rights_of(
        cast(
            Request,
            types.SimpleNamespace(state=types.SimpleNamespace(identity=None, active_org_id=None)),
        ),
        {"stores": ir.SECTION_RIGHTS["stores"]},
    )


@pytest.mark.parametrize("section", ["stores", "regions"])
def test_a_token_imports_the_platforms_sections_from_prod_alone(section):  # REQ-1503
    """As the platform's own regions and storage routes answer it."""
    request = _request("p", "platform_admin")
    request.state.identity.credential_env = "dev"
    with pytest.raises(ApiError) as err:
        ir._require_rights_of(request, {section: ir.SECTION_RIGHTS[section]})
    assert (err.value.status_code, err.value.code) == (403, "orgs.token_addresses_another")
    request.state.identity.credential_env = "prod"
    ir._require_rights_of(request, {section: ir.SECTION_RIGHTS[section]})
