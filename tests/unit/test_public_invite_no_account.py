# Copyright (c) 2026 Kenneth Stott
# Canary: 26552727-9b81-4e14-87b8-1da3a98c084a
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2006 (amended 2026-12-13): the deployment's public invite needs no account.

The public site links it, and the page it opens asks what the invitation opens: the public invite
names the demo whose sandbox a visitor gets with no sign-in; every other invitation, one into the
sandbox org included, names none and is redeemed by an account."""

# Requirements: REQ-2006

from __future__ import annotations

import datetime

import httpx
import pytest
from sqlalchemy import insert

from provisa.api.sandbox_org import (
    SANDBOX_ORG_ID,
    SANDBOX_PUBLIC_INVITE_TOKEN,
    ensure_public_invite,
)
from provisa.core.schema_admin import org_invites, orgs


@pytest.fixture
async def ask(control_plane, monkeypatch):
    from provisa.api.app import create_app, state

    app = create_app()
    monkeypatch.setattr(state, "admin_db", control_plane.platform)
    async with control_plane.platform.acquire() as conn:
        await conn.execute_core(insert(orgs).values(id=SANDBOX_ORG_ID, name="Sandbox"))
        await conn.execute_core(insert(orgs).values(id="acme", name="Acme"))
        for org_id in (SANDBOX_ORG_ID, "acme"):
            await conn.execute_core(
                insert(org_invites).values(
                    token=f"to-{org_id}",
                    org_id=org_id,
                    role_id="viewer",
                    created_by="kim",
                    expires_at=datetime.datetime.now(tz=datetime.UTC) + datetime.timedelta(days=1),
                )
            )
    await ensure_public_invite(control_plane.platform)

    async def _ask(token: str) -> httpx.Response:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            return await client.get(f"/public/invite-info/{token}")

    return _ask


async def test_the_public_invite_names_the_demo_it_opens(ask):
    answer = await ask(SANDBOX_PUBLIC_INVITE_TOKEN)
    assert answer.status_code == 200, answer.text
    assert answer.json()["demo"] == "starthere"


@pytest.mark.parametrize("org_id", ["acme", SANDBOX_ORG_ID])
async def test_any_other_invitation_names_none(ask, org_id):
    answer = await ask(f"to-{org_id}")
    assert answer.status_code == 200, answer.text
    assert answer.json()["demo"] is None


def test_the_demo_it_opens_is_published():
    from pathlib import Path

    import yaml

    from provisa.api.sandbox_org import SANDBOX_PUBLIC_INVITE_DEMO

    named = Path(__file__).resolve().parents[2] / "demo" / "named"
    card = yaml.safe_load((named / SANDBOX_PUBLIC_INVITE_DEMO / "demo.yaml").read_text())
    assert card["published"] is True
