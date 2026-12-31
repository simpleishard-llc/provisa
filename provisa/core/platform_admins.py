# Copyright (c) 2026 Kenneth Stott
# Canary: 532911fb-d3d5-4326-a1ab-54cfb9a3b688
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The deployment is never left with zero platform administrators (REQ-1299, REQ-2291).

platform_admin is held by a role assignment in the deployment org's model store (the platform
plane, where every platform grant lives) or by the bootstrap claimant. Who holds it is read here
once, for the uses of the count: refusing an act that would take it from its last holder,
refusing an expiry that could lapse it to no holder, the standing warning while exactly one holds
it, and the host-side grant that recovers a deployment whose only holder is unreachable.
"""

# Requirements: REQ-1299, REQ-2291, REQ-1298

from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING, Any

from sqlalchemy import Select, select

from provisa.auth.role_grants import in_force as grant_in_force
from provisa.core.schema_org import user_role_assignments
from provisa.security.rights import DEPLOYMENT_GRANTER, PLATFORM_ADMIN_ROLE

if TYPE_CHECKING:
    from provisa.core.database import Database

#: The code the single-administrator warning carries on /health and the admin overview.
SINGLE_PLATFORM_ADMIN = "single_platform_admin"

#: The warning's wording: the risk, and the two-step fix of REQ-1298.
SINGLE_PLATFORM_ADMIN_MESSAGE = (
    "This deployment has a single platform administrator. If that account becomes unreachable, "
    "only an operator with host access can restore administration. Add a second: invite them "
    "into the root org, then assign them platform_admin there."
)

#: Who the host-side grant is recorded as in the root org's administrative trail.
HOST_ACTOR = "host"


async def platform_admin_user_ids(
    admin_db: "Database", platform_db: "Database", *, lasting: bool = False
) -> set[str]:
    """Every holder of platform_admin: an assignment in force in ``platform_db`` (the deployment
    org's model store) or the bootstrap claimant recorded in ``admin_db``. ``lasting``: only the
    holders whose hold has no end, an assignment without an expiry or the bootstrap claim."""
    async with platform_db.acquire() as conn:
        result = await conn.execute_core(granted(user_role_assignments, lasting=lasting))
        holders = {r[0] for r in result.fetchall()}
    async with admin_db.acquire() as conn:
        claimant = (await conn.execute_core(bootstrap_claimant())).scalar()
    return all_holders(holders, claimant)


def granted(grants: Any, *, lasting: bool = False) -> Select[Any]:
    """The read of who is assigned platform_admin, from ``grants``: the deployment org's
    assignments table as the statement addresses it."""
    held = grants.c.expires_at.is_(None) if lasting else grant_in_force(grants)
    return select(grants.c.user_id).where(grants.c.role_id == PLATFORM_ADMIN_ROLE, held)


def bootstrap_claimant() -> Select[Any]:
    """The read of who claimed the deployment at its bootstrap, on the platform plane."""
    from provisa.core.schema_admin import superadmin_bootstrap

    return select(superadmin_bootstrap.c.user_id).where(superadmin_bootstrap.c.id == 1)


def all_holders(assigned: Iterable[str], claimant: str | None) -> set[str]:
    """Every holder, of what :func:`granted` and :func:`bootstrap_claimant` read."""
    holders = set(assigned)
    if claimant is not None:
        holders.add(claimant)
    return holders


class LastPlatformAdminError(Exception):  # REQ-2291
    """Raised when an act would take platform_admin from its last holder. Nothing was changed."""

    def __init__(self, user_id: str) -> None:
        self.user_id = user_id
        super().__init__(
            f"{user_id} is the last platform_admin of this deployment. Grant platform_admin to "
            "another user first."
        )


class LastPlatformAdminExpiryError(Exception):  # REQ-2291
    """Raised when an expiry on a platform_admin grant could lapse the deployment to no platform
    administrator: no other holder's hold runs without end. Nothing was changed."""

    def __init__(self, user_id: str) -> None:
        self.user_id = user_id
        super().__init__(
            f"An expiry on {user_id}'s platform_admin grant could leave this deployment with no "
            "platform_admin. Grant platform_admin without an expiry to another user first.",
        )


async def assert_expiry_keeps_a_platform_admin(
    admin_db: "Database", platform_db: "Database", user_id: str
) -> None:
    """Raise :class:`LastPlatformAdminExpiryError` unless someone other than ``user_id`` holds
    platform_admin without an end. An expiry is refused like a revoke (REQ-2291, amended
    2026-12-09): an expiring grant of the last holder lapses to zero on its date, with nobody
    asked. Asked before granting platform_admin with an expiry and before ending a grant of it."""
    if not await platform_admin_user_ids(admin_db, platform_db, lasting=True) - {user_id}:
        raise LastPlatformAdminExpiryError(user_id)


async def assert_not_last_platform_admin(
    admin_db: "Database", platform_db: "Database", user_id: str
) -> None:
    """Raise :class:`LastPlatformAdminError` when ``user_id`` is the deployment's only
    platform_admin. Asked before revoking the role, removing them from the root org, and
    disabling their account alike."""
    holders = await platform_admin_user_ids(admin_db, platform_db)
    if holders == {user_id}:
        raise LastPlatformAdminError(user_id)


def single_platform_admin_warning(holders: set[str]) -> dict[str, str] | None:
    """The standing warning while exactly one platform_admin exists, else None. A warning, not a
    block (REQ-1299): a solo operator is not made to invent a second account. It names the risk
    and the fix, never the holder: /health answers without a credential."""
    if len(holders) != 1:
        return None
    return {"code": SINGLE_PLATFORM_ADMIN, "message": SINGLE_PLATFORM_ADMIN_MESSAGE}


async def grant_platform_admin(
    admin_db: "Database", platform_db: "Database", user_id: str, root_org_id: str
) -> None:
    """Make ``user_id`` a platform_admin: a member of the root org holding platform_admin there.

    The host-side recovery of REQ-1299: run by an operator with access to the control plane, so it
    is the deployment granting on its own behalf (``DEPLOYMENT_GRANTER``), not a signed-in holder.
    Recorded in the root org's administrative trail. Idempotent.
    """
    from provisa.core.org_membership import (
        JOINED_VIA_ADMIN,
        grant_membership,
        grant_org_role,
        record_admin_action,
    )

    await grant_membership(admin_db, user_id, root_org_id, joined_via=JOINED_VIA_ADMIN)
    await grant_org_role(
        platform_db, user_id, PLATFORM_ADMIN_ROLE, granter_capabilities=DEPLOYMENT_GRANTER
    )
    await record_admin_action(
        platform_db,
        org_id=root_org_id,
        action="grant_platform_admin",
        actor_id=HOST_ACTOR,
        subject_id=user_id,
        detail={"org_id": root_org_id, "role_id": PLATFORM_ADMIN_ROLE},
    )
