# Copyright (c) 2026 Kenneth Stott
# Canary: 6d0a5f0e-2b1c-4c57-9a7e-3f64b8c91d25
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The git id on a user record (REQ-1551): who may set it, for whom, and what is kept."""

# Requirements: REQ-1551

from __future__ import annotations

from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from sqlalchemy import insert, select

from provisa.api.admin.local_users_router import router
from provisa.api.errors import ApiError
from provisa.core.schema_admin import orgs, user_org_memberships, user_profiles
from provisa.core.schema_org import admin_audit_log, user_role_assignments
from provisa.entitlements import runtime
from provisa.security.rights import Capability
from tests.pg_control_plane import ORG
from tests.unit.test_entitlements_api import _identity, _role, _state

pytestmark = pytest.mark.asyncio


@pytest.fixture
async def api(control_plane, monkeypatch):
    state = _state(control_plane.org())
    state.admin_db = control_plane.platform
    state.roles["member_admin"] = _role([Capability.USER_MANAGEMENT.value])
    state.role_chains["member_admin"] = ["member_admin"]
    # A deployment of one organization: its own store and roles are the deployment's.
    state.platform_model_db, state.platform_roles = state.model_db, state.roles
    monkeypatch.setattr("provisa.api.app.state", state, raising=False)
    caller: dict = {"identity": _identity("admin", "member_admin")}
    async with state.admin_db.acquire() as conn:
        held = await conn.execute_core(select(orgs.c.id).where(orgs.c.id == ORG))
        if held.fetchone() is None:
            await conn.execute_core(insert(orgs).values(id=ORG, name=ORG))
        await conn.execute_core(insert(user_org_memberships).values(user_id="ann", org_id=ORG))
        await conn.execute_core(insert(user_profiles).values(user_id="ann", email="ann@x.io"))
        await conn.execute_core(insert(user_profiles).values(user_id="elsewhere"))

    app = FastAPI()
    app.include_router(router)

    @app.exception_handler(ApiError)
    async def _coded(_request, exc):  # pyright: ignore[reportUnusedFunction]
        return JSONResponse({"detail": exc.detail, "code": exc.code}, status_code=exc.status_code)

    @app.middleware("http")
    async def _bind(request, call_next):  # pyright: ignore[reportUnusedFunction]
        request.state.identity = caller["identity"]
        request.state.active_org_id = ORG
        with runtime.entitlements_scope(caller["identity"]):
            return await call_next(request)

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as client:
        yield SimpleNamespace(client=client, state=state, caller=caller)


async def _put(api_, user: str, git_id: str | None) -> httpx.Response:
    return await api_.client.put(f"/admin/users/{user}/git-id", json={"git_id": git_id})


async def test_it_is_set_read_back_and_cleared(api):
    assert (await api.client.get("/admin/users/ann/git-id")).json() == {"git_id": None}
    saved = await _put(api, "ann", " ann-gh ")
    assert (saved.status_code, saved.json()) == (200, {"git_id": "ann-gh"})
    assert (await api.client.get("/admin/users/ann/git-id")).json() == {"git_id": "ann-gh"}
    assert (await _put(api, "ann", "  ")).json() == {"git_id": None}
    async with api.state.admin_db.acquire() as conn:
        row = await conn.execute_core(
            select(user_profiles.c.email, user_profiles.c.git_id).where(
                user_profiles.c.user_id == "ann"
            )
        )
        assert tuple(row.fetchone()) == ("ann@x.io", None)


async def test_the_change_is_on_the_orgs_trail(api):
    await _put(api, "ann", "ann-gh")
    async with api.state.model_db.acquire() as conn:
        rows = await conn.execute_core(
            select(
                admin_audit_log.c.actor_id, admin_audit_log.c.subject_id, admin_audit_log.c.detail
            ).where(admin_audit_log.c.action == "set_git_id")
        )
        assert [tuple(r) for r in rows.fetchall()] == [("admin", "ann", {"git_id": "ann-gh"})]


async def test_a_local_user_holding_a_role_who_has_never_signed_in_can_have_one(api):
    async with api.state.model_db.acquire() as conn:
        await conn.execute_core(
            insert(user_role_assignments).values(user_id="lee", role_id="viewer", domain_id="*")
        )
    assert (await _put(api, "lee", "lee-gh")).status_code == 200
    assert (await api.client.get("/admin/users/lee/git-id")).json() == {"git_id": "lee-gh"}


async def test_a_person_of_another_org_is_not_found(api):
    refused = await _put(api, "elsewhere", "x")
    assert (refused.status_code, refused.json()["code"]) == (404, "users.user_not_found")
    assert (await api.client.get("/admin/users/elsewhere/git-id")).status_code == 404


async def test_it_takes_user_management(api):
    api.caller["identity"] = _identity("vic", "viewer")
    assert (await _put(api, "ann", "ann-gh")).status_code == 403
