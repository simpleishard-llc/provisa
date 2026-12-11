# Copyright (c) 2026 Kenneth Stott
# Canary: 5e713d50-5644-423f-b3b5-51add0d2608e
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1312: deleting an account scrubs the person and keeps the record.

Every reference to the deleted user id -- the orgs and invitations they created or used, their
query and admin audit attributions -- carries one opaque tombstone instead. Their profile, local
sign-in and the org's directory entry (name and email, a cache of the identity provider's) are
gone. The orgs and invitations themselves stay, and no audit entry is removed. Run against a
control plane of the test's own (tests/pg_control_plane.py).
"""

# Requirements: REQ-1312

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import func, insert, select

from provisa.core.org_membership import remove_account, tombstone_id
from provisa.core.schema_admin import (
    local_users,
    org_invites,
    orgs,
    user_org_memberships,
    user_profiles,
)
from provisa.core.schema_org import (
    admin_audit_log,
    query_audit_log,
    user_directory,
    user_role_assignments,
)
from provisa.security.rights import PLATFORM_ADMIN_ROLE
from tests.pg_control_plane import ORG

pytestmark = pytest.mark.unit

_GONE = "alice"
_ORG_SHE_MADE = "alicecorp"


async def _async(value):
    return value


async def _seed(plane) -> None:
    """alice made an org and two invitations, redeemed a third, ran a query and was audited; pat
    is the platform administrator, so the removal is not refused for want of one."""
    admin_db, model_db = plane.platform, plane.org()
    later = datetime.now(timezone.utc) + timedelta(days=7)
    async with admin_db.acquire() as conn:
        for user_id in (_GONE, "pat"):
            await conn.execute_core(
                insert(local_users).values(
                    id=user_id,
                    username=user_id,
                    password_hash="x",
                    email=f"{user_id}@example.test",
                    display_name=user_id.title(),
                    roles=[],
                    attributes={},
                )
            )
            await conn.execute_core(
                insert(user_org_memberships).values(user_id=user_id, org_id=ORG)
            )
        await conn.execute_core(
            insert(user_profiles).values(
                user_id=_GONE,
                email="alice@example.test",
                display_name="Alice Example",
                given_name="Alice",
                family_name="Example",
            )
        )
        await conn.execute_core(
            insert(orgs).values(id=_ORG_SHE_MADE, name="Alice Corp", created_by=_GONE)
        )
        for token in ("inv-1", "inv-2"):
            await conn.execute_core(
                insert(org_invites).values(
                    token=token, org_id=_ORG_SHE_MADE, created_by=_GONE, expires_at=later
                )
            )
        await conn.execute_core(
            insert(org_invites).values(
                token="inv-redeemed",
                org_id=ORG,
                created_by="pat",
                expires_at=later,
                used_by=_GONE,
                used_at=datetime.now(timezone.utc),
            )
        )
    async with model_db.acquire() as conn:
        await conn.execute_core(
            insert(user_role_assignments).values(
                user_id="pat", role_id=PLATFORM_ADMIN_ROLE, domain_id="*"
            )
        )
        await conn.execute_core(
            insert(user_directory).values(
                user_id=_GONE, display_name="Alice Example", email="alice@example.test"
            )
        )
        await conn.execute_core(
            insert(query_audit_log).values(
                user_id=_GONE,
                role_id="analyst",
                query_hash="h1",
                region="default",
                table_names=["orders"],
                source="graphql",
                status_code=200,
                duration_ms=3,
            )
        )
        await conn.execute_core(
            insert(admin_audit_log).values(
                action="role.granted", actor_id="pat", subject_id=_GONE, detail={}
            )
        )
        await conn.execute_core(
            insert(admin_audit_log).values(
                action="domain.created", actor_id=_GONE, subject_id="sales", detail={}
            )
        )


async def _remove(plane) -> dict:
    model_db = plane.org()
    return await remove_account(
        plane.platform,
        model_db,
        _GONE,
        model_db_of=lambda _org: _async(model_db),
        record_db_of=lambda _org: _async(model_db),
    )


async def _column(db, column, *where) -> list:
    async with db.acquire() as conn:
        result = await conn.execute_core(select(column).where(*where))
        return [r[0] for r in result.fetchall()]


async def _count(db, table) -> int:
    async with db.acquire() as conn:
        return (await conn.execute_core(select(func.count()).select_from(table))).scalar()


async def test_every_reference_to_the_deleted_id_carries_one_tombstone(control_plane):
    await _seed(control_plane)
    admin_db, model_db = control_plane.platform, control_plane.org()

    removed = await _remove(control_plane)

    tomb = tombstone_id(_GONE)
    assert removed["tombstone"] == tomb
    assert tomb != _GONE and _GONE not in tomb
    assert await _column(admin_db, orgs.c.created_by, orgs.c.id == _ORG_SHE_MADE) == [tomb]
    assert sorted(
        await _column(admin_db, org_invites.c.created_by, org_invites.c.org_id == _ORG_SHE_MADE)
    ) == [tomb, tomb]
    assert await _column(
        admin_db, org_invites.c.used_by, org_invites.c.token == "inv-redeemed"
    ) == [tomb]
    assert await _column(model_db, query_audit_log.c.user_id) == [tomb]
    actors = await _column(model_db, admin_audit_log.c.actor_id)
    subjects = await _column(model_db, admin_audit_log.c.subject_id)
    assert _GONE not in actors and _GONE not in subjects
    assert tomb in actors and tomb in subjects


async def test_the_persons_attributes_are_erased(control_plane):
    await _seed(control_plane)
    admin_db, model_db = control_plane.platform, control_plane.org()

    await _remove(control_plane)

    assert await _column(admin_db, user_profiles.c.user_id, user_profiles.c.user_id == _GONE) == []
    assert await _column(admin_db, local_users.c.id, local_users.c.id == _GONE) == []
    assert (
        await _column(model_db, user_directory.c.user_id, user_directory.c.user_id == _GONE) == []
    )
    assert (
        await _column(
            admin_db, user_org_memberships.c.org_id, user_org_memberships.c.user_id == _GONE
        )
        == []
    )


async def test_the_orgs_invitations_and_audit_entries_stay(control_plane):
    await _seed(control_plane)
    admin_db, model_db = control_plane.platform, control_plane.org()
    audit_before = await _count(model_db, admin_audit_log)
    queries_before = await _count(model_db, query_audit_log)

    await _remove(control_plane)

    assert await _column(admin_db, orgs.c.id, orgs.c.id == _ORG_SHE_MADE) == [_ORG_SHE_MADE]
    assert sorted(await _column(admin_db, org_invites.c.token)) == [
        "inv-1",
        "inv-2",
        "inv-redeemed",
    ]
    # No audit entry is removed by an erasure.
    assert await _count(model_db, admin_audit_log) >= audit_before
    assert await _count(model_db, query_audit_log) >= queries_before
