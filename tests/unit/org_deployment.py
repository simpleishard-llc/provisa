# Copyright (c) 2026 Kenneth Stott
# Canary: b17d5e02-4c8f-4a36-8e91-0f6a2d73c5b8
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Admin routers served by two organizations, each its own store, behind the real auth middleware and
the real routing of ``state.model_db``. A request is a signed-in person's (``user``), or, with no
credential on an organization's host, that organization's public visitor (REQ-1058)."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import httpx
from fastapi import FastAPI
from fastapi.responses import JSONResponse

from provisa.api.errors import ApiError
from tests.unit.test_auth_middleware_multitenancy import _Pool, _Provider

_ANALYST = {
    "id": "analyst",
    "description": "Test role.",
    "capabilities": ["query_development"],
}


async def serve(
    control_plane: Any, monkeypatch: Any, *routers: Any, roles: tuple[dict, ...] = (_ANALYST,)
) -> SimpleNamespace:
    """The deployment: ``ask`` sends a request, ``stores`` holds each organization's store. Every
    signed-in person is a member of both organizations and holds the one role analyst; ``roles``
    are the roles each organization defines."""
    from provisa.api.app import AppState
    from provisa.api.org_runtime import OrgRuntime
    from provisa.auth.middleware import AuthMiddleware
    from provisa.core.db import init_schema
    from provisa.core.request_context import reset_current_org, set_current_org
    from tests.pg_control_plane import SCHEMA_SQL

    monkeypatch.setenv("VITE_ORG_BASE_DOMAIN", "provisa.org")
    stores = {"default": control_plane.org(), "birch": control_plane.org("birch")}
    await init_schema(stores["birch"], SCHEMA_SQL, org_id="birch")

    state = AppState()
    state.org_id = "default"
    state.multitenancy = True
    state.auth_config = {"provider": "basic"}
    state.admin_db = control_plane.platform
    for org_id, store in stores.items():
        runtime = state.org_registry.get(org_id)
        if runtime is None:
            runtime = OrgRuntime(org_id=org_id)
            state.org_registry._runtimes[org_id] = runtime
        runtime.model_db = store
        runtime.roles = {role["id"]: role for role in roles}
        runtime.settings_overrides = {"derived_roles": []}
    monkeypatch.setattr("provisa.api.app.state", state)

    app = FastAPI()
    for router in routers:
        app.include_router(router)

    @app.exception_handler(ApiError)
    async def _coded(_request, exc):  # pyright: ignore[reportUnusedFunction]
        return JSONResponse({"code": exc.code}, status_code=exc.status_code)

    @app.middleware("http")
    async def _route(request, call_next):  # pyright: ignore[reportUnusedFunction]
        # What the server's org routing does with the org the auth middleware settled.
        token = set_current_org(request.state.active_org_id)
        try:
            return await call_next(request)
        finally:
            reset_current_org(token)

    app.add_middleware(
        AuthMiddleware,
        provider=_Provider(),
        assignments_source="provisa",
        db_pool=_Pool(
            rows_by_table={"user_role_assignments": [{"role_id": "analyst", "domain_id": "*"}]}
        ),
        admin_pool=_Pool(
            rows_by_table={
                "orgs": [{"id": o} for o in stores],
                "user_org_memberships": [{"org_id": o} for o in stores],
            }
        ),
        multitenancy=True,
        default_org_id="default",
    )

    async def ask(method: str, path: str, *, user: str | None, org: str, **kwargs: Any):
        headers = {} if user is None else {"Authorization": f"Bearer tok:{user}"}
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url=f"http://{org}.provisa.org"
        ) as client:
            return await client.request(method, path, headers=headers, **kwargs)

    return SimpleNamespace(ask=ask, stores=stores, state=state)
