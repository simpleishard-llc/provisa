# Copyright (c) 2026 Kenneth Stott
# Canary: 48c98b4b-c4f1-40d9-9552-1a602f940d7b
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1602: ``identity.acting_roles`` holds the roles the request names (or its default role),
never every control-plane role the caller holds.

Through AuthMiddleware: a user holding platform_admin and org_admin who names org_admin acts as
org_admin alone, and the cross-org orgs endpoint refuses it. Naming platform_admin still acts with
it, so the same endpoint answers.
"""

# Requirements: REQ-1602, REQ-1327, REQ-1337

from __future__ import annotations

import types

import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

import provisa.api.app as appmod
from provisa.api.admin import orgs_router
from provisa.api.errors import ApiError
from provisa.auth.middleware import AuthMiddleware
from provisa.auth.models import AuthIdentity, AuthProvider
from provisa.core.db import STANDARD_ROLE_RIGHTS
from provisa.security.rights import ORG_ADMIN_ROLE

PLATFORM_ADMIN = "platform_admin"
OTHER_ORG = "acme"

_ROLES = {
    ORG_ADMIN_ROLE: {
        "capabilities": sorted(STANDARD_ROLE_RIGHTS[ORG_ADMIN_ROLE]),
        "domain_access": ["*"],
    },
    PLATFORM_ADMIN: {"capabilities": ["platform_settings", "cross_org"], "domain_access": []},
}


class _BothPlanesProvider(AuthProvider):
    """A user holding platform_admin (control plane) and org_admin (data plane)."""

    provider_name = "test"

    async def validate_token(self, token: str) -> AuthIdentity:
        if token == "valid-token":
            return AuthIdentity(
                user_id="pat",
                email="pat@example.com",
                display_name="Pat",
                roles=[PLATFORM_ADMIN, ORG_ADMIN_ROLE],
                raw_claims={},
            )
        raise ValueError("Invalid token")


class _OrgRowPool:
    """The admin plane holding one org, created by someone other than the caller."""

    def acquire(self):
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc):
        return False

    async def execute_core(self, _stmt):
        row = types.SimpleNamespace(
            _mapping={
                "id": OTHER_ORG,
                "name": OTHER_ORG,
                "created_by": "someone-else",
                "provisioning_state": "ready",
                "provisioning_error": None,
                "isolated_engine": False,
            }
        )
        return types.SimpleNamespace(fetchone=lambda: row)


@pytest.fixture(autouse=True)
def _deployment(serve_deployment_org, monkeypatch):
    serve_deployment_org("root")
    monkeypatch.setattr(type(appmod.state), "platform_roles", property(lambda _self: _ROLES))

    async def _org_roles(_org_id):
        return _ROLES

    monkeypatch.setattr("provisa.auth.middleware._org_roles", _org_roles)
    monkeypatch.setattr("provisa.auth.middleware._loaded_derived_roles", lambda: [])
    monkeypatch.setattr(orgs_router, "_admin_pool", _OrgRowPool)


def _client() -> TestClient:
    app = FastAPI()
    app.add_middleware(AuthMiddleware, provider=_BothPlanesProvider(), default_role="analyst")

    @app.exception_handler(ApiError)
    async def _api_error(_req: Request, exc: ApiError):
        return JSONResponse(status_code=exc.status_code, content={"code": exc.code})

    @app.get("/acting")
    async def _acting(request: Request):
        return {"acting": sorted(request.state.identity.acting_roles)}

    app.include_router(orgs_router.router)
    return TestClient(app)


def _headers(role: str) -> dict[str, str]:
    return {"Authorization": "Bearer valid-token", "X-Provisa-Role": role}


def test_naming_org_admin_acts_as_org_admin_alone():
    resp = _client().get("/acting", headers=_headers(ORG_ADMIN_ROLE))
    assert resp.status_code == 200, resp.text
    assert resp.json()["acting"] == [ORG_ADMIN_ROLE]


def test_naming_org_admin_is_refused_the_cross_org_endpoint():
    resp = _client().get(f"/admin/orgs/{OTHER_ORG}/status", headers=_headers(ORG_ADMIN_ROLE))
    assert resp.status_code == 403, resp.text
    assert resp.json()["code"] == "orgs.view_not_permitted"


def test_naming_platform_admin_acts_with_it():
    resp = _client().get("/acting", headers=_headers(PLATFORM_ADMIN))
    assert resp.status_code == 200, resp.text
    assert PLATFORM_ADMIN in resp.json()["acting"]


def test_naming_platform_admin_answers_the_cross_org_endpoint():
    resp = _client().get(f"/admin/orgs/{OTHER_ORG}/status", headers=_headers(PLATFORM_ADMIN))
    assert resp.status_code == 200, resp.text
    assert resp.json()["id"] == OTHER_ORG
