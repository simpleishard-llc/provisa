# Copyright (c) 2026 Kenneth Stott
# Canary: c6f48bc9-6477-43b3-a972-96503536e0ed
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1251's scenario on the deployment's PostgreSQL: the whole application, its sign-in included,
with the requests answered through its HTTP surface. tests/unit/test_org_join_request_approval.py
holds each refusal."""

# Requirements: REQ-1251

from __future__ import annotations

import pytest
from sqlalchemy import select

from provisa.core.repositories import org_join_request as jr
from provisa.core.schema_admin import org_join_requests
from tests.unit.test_environment_rights_by_environment import (  # noqa: F401 -- the fixture
    ORG,
    deployment,
)
from tests.unit.test_org_admin_other_accounts import _ask
from tests.unit.test_org_join_request_approval import (  # noqa: F401 -- the fixture
    JANE,
    _asked,
    _decide,
    _joined,
    _roles,
    world,
)
from tests.unit.test_platform_rights_deployment_org import both  # noqa: F401 -- the fixture

pytestmark = [pytest.mark.integration]


async def _recorded(world) -> list[tuple]:  # noqa: F811
    asked = org_join_requests.c
    async with world.platform.acquire() as conn:
        rows = await conn.execute_core(
            select(asked.status, asked.decided_by, asked.decided_at).order_by(asked.requested_at)
        )
        return [tuple(r) for r in rows.fetchall()]


async def test_a_denied_person_asks_again_and_is_approved(world):  # noqa: F811
    path = f"/admin/orgs/{ORG}/join-requests"
    denied = await _asked(world)
    listed = await _ask(world.app, "boss", "GET", path)
    assert [(r["id"], r["user_id"], r["email"]) for r in listed.json()] == [
        (denied, JANE, "jane@example.test")
    ]
    assert (await _decide(world, denied, "deny")).status_code == 200
    assert not await _joined(world)
    assert await _roles(world) == []

    approved = await _asked(world)
    assert (await _decide(world, approved, "approve")).status_code == 200
    assert await _joined(world)
    assert await _roles(world) == ["viewer"]
    assert (await _ask(world.app, "boss", "GET", path)).json() == []

    recorded = await _recorded(world)
    assert [r[:2] for r in recorded] == [(jr.DENIED, "boss"), (jr.APPROVED, "boss")]
    assert all(r[2] is not None for r in recorded)
