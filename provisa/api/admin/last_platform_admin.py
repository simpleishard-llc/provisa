# Copyright (c) 2026 Kenneth Stott
# Canary: 359a14d4-b01b-41db-949c-3f2a9d455902
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The refusal every admin route gives an act that would leave the deployment with zero
platform administrators (REQ-1299, REQ-2291): revoking platform_admin from its last holder,
removing that holder from the root org, or disabling their account; and putting an expiry on a
platform_admin grant when no other holder's hold runs without end.

The count is read from the deployment org's model store, named (``state.platform_model_db``):
the request may act in any org, and the platform grants live in that one.
"""

# Requirements: REQ-1299, REQ-2291

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime
from typing import TYPE_CHECKING

from provisa.api.errors import ApiError

if TYPE_CHECKING:
    from provisa.core.database import Database


def is_root_org(org_id: str | None) -> bool:
    """Whether ``org_id`` is the deployment's own org, the one org where platform_admin is held."""
    from provisa.api.app import state

    return org_id is not None and org_id == state.org_id


def _platform_db() -> "Database":
    from provisa.api.app import state

    platform_db = state.platform_model_db
    assert platform_db is not None, "the deployment org's model store holds the platform grants"
    return platform_db


async def refuse_last_platform_admin_expiry(user_id: str) -> None:
    """409 ``users.last_platform_admin_expiry`` when an expiry on ``user_id``'s platform_admin
    grant could lapse the deployment to zero platform administrators. Asked before anything is
    written, so a refused act changes nothing."""
    from provisa.api.app import state
    from provisa.core.platform_admins import (
        LastPlatformAdminExpiryError,
        assert_expiry_keeps_a_platform_admin,
    )

    assert state.admin_db is not None
    try:
        await assert_expiry_keeps_a_platform_admin(state.admin_db, _platform_db(), user_id)
    except LastPlatformAdminExpiryError as exc:
        raise ApiError(409, "users.last_platform_admin_expiry", str(exc), user=user_id) from exc


async def refuse_expiring_platform_admin(
    org_id: str | None, user_id: str, role_ids: Iterable[str], expires_at: datetime | None
) -> None:
    """The expiry refusal, asked of a grant path: ``user_id`` given ``role_ids`` in ``org_id``
    until ``expires_at``. Only an expiry on platform_admin in the root org is asked, the role
    recognised by the right that makes it platform administration (cross_org), never by its id
    (REQ-1337)."""
    from provisa.api.app import state
    from provisa.security.rights import is_control_plane_role

    if expires_at is None or not is_root_org(org_id):
        return
    if any(is_control_plane_role(r, state.roles) for r in role_ids):
        await refuse_last_platform_admin_expiry(user_id)


async def refuse_last_platform_admin(user_id: str) -> None:
    """409 ``users.last_platform_admin`` when ``user_id`` is the deployment's only platform_admin.
    Asked before anything is written, so a refused act changes nothing."""
    from provisa.api.app import state
    from provisa.core.platform_admins import LastPlatformAdminError, assert_not_last_platform_admin

    assert state.admin_db is not None
    try:
        await assert_not_last_platform_admin(state.admin_db, _platform_db(), user_id)
    except LastPlatformAdminError as exc:
        raise ApiError(409, "users.last_platform_admin", str(exc), user=user_id) from exc
