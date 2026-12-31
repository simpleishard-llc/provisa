# Copyright (c) 2026 Kenneth Stott
# Canary: f00251ed-6de6-48e8-a86b-26a2caa59345
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2291 (the undelivered rules of REQ-1299): never zero platform admins.

The last platform_admin is refused by name (revoking the role, leaving the root org and disabling
the account all ask this); while exactly one exists a standing single-administrator warning names
the risk and the invite-into-root-then-assign fix, on /health as on the admin overview; and the
host-side ``provisa platform-admin grant`` command makes a named user a platform_admin directly in
the control plane. An expiry on a platform_admin grant is refused like a revoke unless another
holder's hold runs without end (amended 2026-12-09), so an expiring grant never lapses to zero. Run against a control plane of the test's own (tests/pg_control_plane.py).
"""

# Requirements: REQ-2291, REQ-1299

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
import yaml
from sqlalchemy import insert, select

from provisa.api.errors import ApiError
from provisa.core.platform_admins import (
    SINGLE_PLATFORM_ADMIN,
    LastPlatformAdminError,
    LastPlatformAdminExpiryError,
    assert_expiry_keeps_a_platform_admin,
    assert_not_last_platform_admin,
    grant_platform_admin,
    platform_admin_user_ids,
    single_platform_admin_warning,
)
from provisa.core.schema_admin import superadmin_bootstrap, user_org_memberships
from provisa.core.schema_org import admin_audit_log, user_role_assignments
from provisa.security.rights import PLATFORM_ADMIN_ROLE
from tests.deployment_state import DeploymentState
from tests.pg_control_plane import ORG

pytestmark = pytest.mark.unit


async def _grant(model_db, user_id: str, expires_at: datetime | None = None) -> None:
    async with model_db.acquire() as conn:
        await conn.execute_core(
            insert(user_role_assignments).values(
                user_id=user_id, role_id=PLATFORM_ADMIN_ROLE, domain_id="*", expires_at=expires_at
            )
        )


_NEXT_WEEK = datetime.now(UTC) + timedelta(days=7)


async def _platform_admins(model_db) -> set[str]:
    async with model_db.acquire() as conn:
        result = await conn.execute_core(
            select(user_role_assignments.c.user_id).where(
                user_role_assignments.c.role_id == PLATFORM_ADMIN_ROLE
            )
        )
        return {r[0] for r in result.fetchall()}


async def test_the_last_platform_admin_is_refused_by_name(control_plane):
    admin_db, model_db = control_plane.platform, control_plane.org()
    await _grant(model_db, "ada")

    with pytest.raises(LastPlatformAdminError) as refused:
        await assert_not_last_platform_admin(admin_db, model_db, "ada")

    assert refused.value.user_id == "ada"
    assert "ada is the last platform_admin" in str(refused.value)


async def test_the_bootstrap_claimant_is_counted(control_plane):
    admin_db, model_db = control_plane.platform, control_plane.org()
    async with admin_db.acquire() as conn:
        await conn.execute_core(insert(superadmin_bootstrap).values(id=1, user_id="founder"))

    with pytest.raises(LastPlatformAdminError):
        await assert_not_last_platform_admin(admin_db, model_db, "founder")


async def test_with_two_platform_admins_neither_is_refused(control_plane):
    admin_db, model_db = control_plane.platform, control_plane.org()
    await _grant(model_db, "ada")
    await _grant(model_db, "bea")

    await assert_not_last_platform_admin(admin_db, model_db, "ada")
    await assert_not_last_platform_admin(admin_db, model_db, "bea")


async def test_someone_who_holds_no_platform_admin_is_never_refused(control_plane):
    admin_db, model_db = control_plane.platform, control_plane.org()
    await _grant(model_db, "ada")

    await assert_not_last_platform_admin(admin_db, model_db, "bob")


async def test_one_platform_admin_carries_the_standing_warning(control_plane):
    admin_db, model_db = control_plane.platform, control_plane.org()
    await _grant(model_db, "ada")

    warning = single_platform_admin_warning(await platform_admin_user_ids(admin_db, model_db))

    assert warning is not None
    assert warning["code"] == SINGLE_PLATFORM_ADMIN
    # It names the risk and the two-step fix (REQ-1298), never the holder: /health needs no login.
    assert "single platform administrator" in warning["message"]
    assert "invite them into the root org, then assign them platform_admin" in warning["message"]
    assert "ada" not in warning["message"]


async def test_two_platform_admins_carry_no_warning(control_plane):
    admin_db, model_db = control_plane.platform, control_plane.org()
    await _grant(model_db, "ada")
    await _grant(model_db, "bea")

    holders = await platform_admin_user_ids(admin_db, model_db)
    assert single_platform_admin_warning(holders) is None


async def test_the_health_report_lists_the_warning(control_plane, monkeypatch):
    from provisa.api.health_report import health_report

    monkeypatch.delenv("PROVISA_LAUNCH_ID", raising=False)
    state = DeploymentState(control_plane.engine(), control_plane.engine())
    await _grant(state.model_db, "ada")

    warnings = (await health_report(state))["warnings"]
    assert [w["code"] for w in warnings] == [SINGLE_PLATFORM_ADMIN]

    await _grant(state.model_db, "bea")

    assert (await health_report(state))["warnings"] == []


async def _members_of_root(admin_db) -> set[str]:
    async with admin_db.acquire() as conn:
        result = await conn.execute_core(
            select(user_org_memberships.c.user_id).where(user_org_memberships.c.org_id == ORG)
        )
        return {r[0] for r in result.fetchall()}


async def test_the_host_grant_makes_a_root_member_holding_platform_admin(control_plane):
    admin_db, model_db = control_plane.platform, control_plane.org()
    await _grant(model_db, "ada")

    await grant_platform_admin(admin_db, model_db, "bea", ORG)

    assert await _platform_admins(model_db) == {"ada", "bea"}
    assert "bea" in await _members_of_root(admin_db)
    async with model_db.acquire() as conn:
        trail = (
            await conn.execute_core(
                select(
                    admin_audit_log.c.action,
                    admin_audit_log.c.actor_id,
                    admin_audit_log.c.subject_id,
                )
            )
        ).fetchall()
    assert [tuple(r) for r in trail] == [("grant_platform_admin", "host", "bea")]
    # A second holder ends the single-administrator warning and frees ada.
    holders = await platform_admin_user_ids(admin_db, model_db)
    assert single_platform_admin_warning(holders) is None
    await assert_not_last_platform_admin(admin_db, model_db, "ada")


def test_the_cli_grants_platform_admin_in_the_configured_control_plane(control_plane, tmp_path):
    """``provisa platform-admin grant`` reads the control plane from the deployment's config and
    grants there: no API, no token."""
    import asyncio

    from provisa.cli import main

    config = tmp_path / "provisa.yaml"
    config.write_text(
        yaml.safe_dump(
            {
                "control_plane": {
                    "org_id": ORG,
                    "platform_url": control_plane.url,
                    "tenant_url": control_plane.url,
                }
            }
        )
    )

    assert main(["platform-admin", "grant", "rescuer", "--config", str(config)]) == 0

    model_db = control_plane.org()
    assert asyncio.run(_platform_admins(model_db)) == {"rescuer"}
    assert "rescuer" in asyncio.run(_members_of_root(control_plane.platform))


async def test_an_expiry_on_the_only_platform_admin_grant_is_refused_by_name(control_plane):
    admin_db, model_db = control_plane.platform, control_plane.org()
    await _grant(model_db, "ada")

    with pytest.raises(LastPlatformAdminExpiryError) as refused:
        await assert_expiry_keeps_a_platform_admin(admin_db, model_db, "ada")

    assert refused.value.user_id == "ada"
    assert "could leave this deployment with no platform_admin" in str(refused.value)


async def test_a_holder_whose_own_grant_expires_does_not_keep_the_deployment(control_plane):
    """bea holds platform_admin until next week: on that date she is gone, so she is no reason to
    let ada's grant end too."""
    admin_db, model_db = control_plane.platform, control_plane.org()
    await _grant(model_db, "ada")
    await _grant(model_db, "bea", expires_at=_NEXT_WEEK)

    with pytest.raises(LastPlatformAdminExpiryError):
        await assert_expiry_keeps_a_platform_admin(admin_db, model_db, "ada")


async def test_an_expiring_grant_is_accepted_beside_a_lasting_platform_admin(control_plane):
    admin_db, model_db = control_plane.platform, control_plane.org()
    await _grant(model_db, "ada")

    # A second, expiring platform_admin: ada's hold has no end.
    await assert_expiry_keeps_a_platform_admin(admin_db, model_db, "bea")

    await _grant(model_db, "bea")

    # With two lasting holders either one's grant may be given an end.
    await assert_expiry_keeps_a_platform_admin(admin_db, model_db, "ada")
    await assert_expiry_keeps_a_platform_admin(admin_db, model_db, "bea")


async def test_the_bootstrap_claim_is_a_lasting_hold(control_plane):
    admin_db, model_db = control_plane.platform, control_plane.org()
    async with admin_db.acquire() as conn:
        await conn.execute_core(insert(superadmin_bootstrap).values(id=1, user_id="founder"))

    # The claim alone: an expiring grant to the founder would be the only grant, and refused.
    with pytest.raises(LastPlatformAdminExpiryError):
        await assert_expiry_keeps_a_platform_admin(admin_db, model_db, "founder")
    # Beside the claim, which has no end, another admin's grant may expire.
    await assert_expiry_keeps_a_platform_admin(admin_db, model_db, "ada")


@pytest.fixture
def grant_routes(control_plane, monkeypatch):
    """The app state the grant routes read: the root org (``ORG``) whose model store holds the
    platform grants, and the roles, platform_admin recognised by its cross_org right."""
    model_db = control_plane.org()
    state = SimpleNamespace(
        admin_db=control_plane.platform,
        platform_model_db=model_db,
        org_id=ORG,
        roles={
            PLATFORM_ADMIN_ROLE: {"capabilities": ["cross_org"]},
            "viewer": {"capabilities": []},
        },
    )
    monkeypatch.setattr("provisa.api.app.state", state, raising=False)
    return model_db


async def test_a_grant_route_refuses_an_expiry_on_the_last_platform_admin(grant_routes):
    from provisa.api.admin.last_platform_admin import refuse_expiring_platform_admin

    await _grant(grant_routes, "ada")

    with pytest.raises(ApiError) as refused:
        await refuse_expiring_platform_admin(ORG, "ada", [PLATFORM_ADMIN_ROLE], _NEXT_WEEK)

    assert refused.value.status_code == 409
    assert refused.value.code == "users.last_platform_admin_expiry"
    assert refused.value.params == {"user": "ada"}


async def test_a_grant_route_asks_only_of_an_expiry_on_platform_admin_in_root(grant_routes):
    from provisa.api.admin.last_platform_admin import refuse_expiring_platform_admin

    await _grant(grant_routes, "ada")

    await refuse_expiring_platform_admin(ORG, "ada", [PLATFORM_ADMIN_ROLE], None)
    await refuse_expiring_platform_admin(ORG, "ada", ["viewer"], _NEXT_WEEK)
    await refuse_expiring_platform_admin("tenant-org", "ada", [PLATFORM_ADMIN_ROLE], _NEXT_WEEK)


async def test_a_grant_route_accepts_an_expiring_platform_admin_beside_a_lasting_one(grant_routes):
    from provisa.api.admin.last_platform_admin import refuse_expiring_platform_admin

    await _grant(grant_routes, "ada")

    await refuse_expiring_platform_admin(ORG, "bea", [PLATFORM_ADMIN_ROLE], _NEXT_WEEK)
