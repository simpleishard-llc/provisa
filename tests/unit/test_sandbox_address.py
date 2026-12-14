# Copyright (c) 2026 Kenneth Stott
# Canary: dfac5115-6bb7-45f1-aaa6-d34823887777
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A visitor's sandbox address says which demo it is of, while the sandbox is open and after it has
ended, so the page there offers the demo again and never a sign-in (REQ-2006, amended 2026-12-13).
The answer is public and needs no login: it tells no other organization from one that does not exist."""

# Requirements: REQ-2006

from __future__ import annotations

from types import SimpleNamespace

import httpx
import pytest
import sqlalchemy as sa

from provisa.api import demo_sandbox
from provisa.core import schema_admin

VISITOR_ORG = "sbx0123456789ab"
NAMED_ORG = "sbxba9876543210"
TEMPLATE_ORG = "sbxtplsonnets"
NOTHING = {"demo": None, "ended": False}


@pytest.fixture
def plane(control_plane, monkeypatch):
    monkeypatch.setattr("provisa.api.admin.orgs_router._admin_pool", lambda: control_plane.platform)
    with control_plane.engine().begin() as conn:
        for org in (VISITOR_ORG, NAMED_ORG, TEMPLATE_ORG, "acme"):
            conn.execute(sa.insert(schema_admin.orgs).values(id=org, name=org))
        for org, kind, user in (
            (VISITOR_ORG, "visitor", demo_sandbox.visitor_user_id(VISITOR_ORG)),
            (NAMED_ORG, "named", "alice"),
        ):
            conn.execute(
                sa.insert(schema_admin.demo_sandboxes).values(
                    org_id=org, demo="sonnets", kind=kind, user_id=user
                )
            )
    return control_plane


@pytest.fixture
def ask(plane):
    """What the address of ``org_id`` is answered, asked of the whole app with no credential."""
    from provisa.api.app import create_app

    app = create_app()

    async def _ask(org_id: str) -> dict:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            answer = await client.get(f"/public/sandboxes/{org_id}")
        assert answer.status_code == 200, answer.text
        return answer.json()

    return _ask


async def _destroy(monkeypatch, plane, org_id: str) -> None:
    """``destroy_org`` on the test's control plane, its stores and runtimes stood in for."""
    from provisa.api import app
    from provisa.api.admin import orgs_router
    from provisa.core import env_store, org_provisioning, region_purge
    from provisa.scheduler import jobs

    async def _envs(_pool, _org_id):
        return [{"name": "prod"}]

    async def _nothing(*_args, **_kwargs):
        return None

    monkeypatch.setattr(orgs_router, "_pool", lambda: plane.platform)
    monkeypatch.setattr(orgs_router, "_redis_url", lambda: None)
    monkeypatch.setattr(orgs_router, "_drop_from_registry_view", _nothing)
    monkeypatch.setattr(env_store, "list_envs", _envs)
    monkeypatch.setattr(region_purge, "purge_org_regions", _nothing)
    monkeypatch.setattr(org_provisioning, "deprovision_org", _nothing)
    monkeypatch.setattr(jobs, "unschedule_org", lambda scheduler, org: None)
    monkeypatch.setattr(app.state, "org_registry", SimpleNamespace(invalidate_org=lambda o: None))
    await orgs_router.destroy_org(org_id)


async def test_an_open_visitors_sandbox_names_its_demo(ask):
    assert await ask(VISITOR_ORG) == {"demo": "sonnets", "ended": False}


async def test_an_ended_visitors_sandbox_still_names_its_demo(ask, plane, monkeypatch):
    await _destroy(monkeypatch, plane, VISITOR_ORG)
    with plane.engine().connect() as conn:
        left = conn.execute(
            sa.select(schema_admin.orgs.c.id).where(schema_admin.orgs.c.id == VISITOR_ORG)
        ).fetchall()
    assert left == []
    assert await ask(VISITOR_ORG) == {"demo": "sonnets", "ended": True}


async def test_every_other_org_is_answered_alike_existing_or_not(ask, plane, monkeypatch):
    for org in (NAMED_ORG, TEMPLATE_ORG, "acme", "nosuchorg", "sbxffffffffffff"):
        assert await ask(org) == NOTHING, org
    for org in (NAMED_ORG, "acme"):
        await _destroy(monkeypatch, plane, org)
        assert await ask(org) == NOTHING, org


async def test_the_ui_server_asks_the_deployment_and_starts_no_sandbox_for_it(monkeypatch):
    """On the sandbox's own address every other request goes to the sandbox's process, which the
    supervisor starts when there is none: the answer must not bring an ended sandbox's back."""
    import provisa.ui_server as ui_server

    async def _started(org: str) -> str:
        raise AssertionError(f"a process was asked for {org}")

    monkeypatch.setattr(ui_server, "API_BASE_URL", "http://provisa:8000")
    monkeypatch.setattr(ui_server, "child_base_for", _started)
    path = f"public/sandboxes/{VISITOR_ORG}"
    for org in (VISITOR_ORG, "sbxrus0123456789ab"):
        headers = {"host": f"{org}.provisa.dev", "x-org-provisa": org}
        monkeypatch.setattr(ui_server, "SANDBOX_API_URL", None)
        monkeypatch.setattr(ui_server, "SANDBOX_SUPERVISOR_URL", "http://sandbox:8100")
        assert await ui_server.resolve_api_base("GET", path, headers) == "http://provisa:8000"
        monkeypatch.setattr(ui_server, "SANDBOX_SUPERVISOR_URL", None)
        monkeypatch.setattr(ui_server, "SANDBOX_API_URL", "http://provisa-sandbox:8000")
        assert await ui_server.resolve_api_base("GET", path, headers) == "http://provisa:8000"
