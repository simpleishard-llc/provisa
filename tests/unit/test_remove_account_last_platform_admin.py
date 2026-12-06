# Copyright (c) 2026 Kenneth Stott
# Canary: 75b420d0-a5d7-4c2f-bc6c-0f1fa28f4e1f
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1299: the deployment is never left with zero platform_admins.

Removing the account of the last platform_admin is refused and removes nothing: the holder keeps
the role and the membership. platform_admin is held by a role assignment in the platform plane or
by the bootstrap claimant, and either counts. With a second holder the removal goes through.
Run against a control plane of the test's own (tests/pg_control_plane.py).
"""

# Requirements: REQ-1299

from __future__ import annotations

import pytest
from sqlalchemy import insert, select

from provisa.core.org_membership import AccountRemovalRefused, remove_account
from provisa.core.schema_admin import (
    local_users,
    superadmin_bootstrap,
    user_org_memberships,
)
from provisa.core.schema_org import user_role_assignments
from provisa.security.rights import PLATFORM_ADMIN_ROLE
from tests.pg_control_plane import ORG

pytestmark = pytest.mark.unit


async def _account(admin_db, user_id: str) -> None:
    async with admin_db.acquire() as conn:
        await conn.execute_core(
            insert(local_users).values(
                id=user_id,
                username=user_id,
                password_hash="x",
                email=f"{user_id}@example.test",
                display_name=user_id,
                roles=[],
                attributes={},
            )
        )
        await conn.execute_core(insert(user_org_memberships).values(user_id=user_id, org_id=ORG))


async def _grant_platform_admin(model_db, user_id: str) -> None:
    async with model_db.acquire() as conn:
        await conn.execute_core(
            insert(user_role_assignments).values(
                user_id=user_id, role_id=PLATFORM_ADMIN_ROLE, domain_id="*"
            )
        )


async def _platform_admins(model_db) -> set[str]:
    async with model_db.acquire() as conn:
        result = await conn.execute_core(
            select(user_role_assignments.c.user_id).where(
                user_role_assignments.c.role_id == PLATFORM_ADMIN_ROLE
            )
        )
        return {r[0] for r in result.fetchall()}


async def _members(admin_db) -> set[str]:
    async with admin_db.acquire() as conn:
        result = await conn.execute_core(
            select(user_org_memberships.c.user_id).where(user_org_memberships.c.org_id == ORG)
        )
        return {r[0] for r in result.fetchall()}


async def _remove(plane, user_id: str) -> dict:
    model_db = plane.org()
    return await remove_account(
        plane.platform,
        model_db,
        user_id,
        model_db_of=lambda _org: _async(model_db),
        record_db_of=lambda _org: _async(model_db),
    )


async def _async(value):
    return value


async def test_removing_the_last_platform_admins_account_is_refused(control_plane):
    admin_db, model_db = control_plane.platform, control_plane.org()
    await _account(admin_db, "pat")
    await _grant_platform_admin(model_db, "pat")

    with pytest.raises(AccountRemovalRefused) as refused:
        await _remove(control_plane, "pat")

    assert refused.value.reason == "last_platform_admin"
    assert refused.value.user_id == "pat"
    # Nothing was removed: the holder keeps the role and the membership.
    assert await _platform_admins(model_db) == {"pat"}
    assert "pat" in await _members(admin_db)


async def test_the_bootstrap_claimant_counts_as_a_platform_admin(control_plane):
    admin_db = control_plane.platform
    await _account(admin_db, "founder")
    async with admin_db.acquire() as conn:
        await conn.execute_core(insert(superadmin_bootstrap).values(id=1, user_id="founder"))

    with pytest.raises(AccountRemovalRefused) as refused:
        await _remove(control_plane, "founder")

    assert refused.value.reason == "last_platform_admin"
    assert "founder" in await _members(admin_db)


async def test_with_a_second_platform_admin_the_removal_goes_through(control_plane):
    admin_db, model_db = control_plane.platform, control_plane.org()
    for user_id in ("pat", "quinn"):
        await _account(admin_db, user_id)
        await _grant_platform_admin(model_db, user_id)

    removed = await _remove(control_plane, "pat")

    assert removed["deleted"] == "pat"
    assert await _platform_admins(model_db) == {"quinn"}
    assert await _members(admin_db) == {"quinn"}
    # quinn is now the last one, and is refused in turn.
    with pytest.raises(AccountRemovalRefused):
        await _remove(control_plane, "quinn")
