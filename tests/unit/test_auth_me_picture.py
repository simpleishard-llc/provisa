# Copyright (c) 2026 Kenneth Stott
# Canary: 0890137a-0ecc-4ab2-94c1-c307ffe32535
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1795 (amended 2026-12-17, AVATARS AND EMOJI): ``/auth/me`` reports the picture the
sign-in provider gives the signed-in person (the OIDC/Firebase ``picture`` claim), so Polly's panel
shows it as their avatar; a provider that gives none reports null and the UI shows initials."""

# Requirements: REQ-1795

from __future__ import annotations

from typing import Any, cast

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from provisa.api.middleware.rate_limit_middleware import RateLimitMiddleware
from provisa.api.rate_limit import NoopRateLimiter
from provisa.auth.middleware import AuthMiddleware
from provisa.auth.models import AuthIdentity
from tests.unit.test_auth_middleware_multitenancy import (  # noqa: F401 (an autouse fixture)
    _no_owner_rewrite,
    _Pool,
    _Provider,
)

pytestmark = pytest.mark.unbound

_PICTURE = "https://lh3.googleusercontent.com/a/ada-photo"


class _PictureProvider(_Provider):
    """'tok:pic:<uid>' carries a picture claim; 'tok:<uid>' carries none."""

    async def validate_token(self, token: str) -> AuthIdentity:
        if token.startswith("tok:pic:"):
            uid = token[len("tok:pic:") :]
            return AuthIdentity(
                user_id=uid,
                email=f"{uid}@x.io",
                display_name=uid,
                roles=[],
                raw_claims={"sub": uid, "picture": _PICTURE},
            )
        return await super().validate_token(token)


@pytest.fixture
def client(monkeypatch) -> TestClient:
    from provisa.api.app import AppState
    from provisa.api.auth_router import router as auth_router

    state = AppState()
    state.org_id = "default"
    state.multitenancy = True
    state.auth_config = {"provider": "basic"}
    root = state.org_registry.get("default")
    assert root is not None
    root.model_db = cast("Any", _Pool(rows_by_table={"roles": [{"id": "org_admin"}]}))
    root.roles = {
        "platform_admin": {
            "id": "platform_admin",
            "description": "Test role.",
            "capabilities": ["platform_settings", "cross_org"],
        },
        "org_admin": {
            "id": "org_admin",
            "description": "Test role.",
            "capabilities": ["user_management"],
        },
    }
    root.settings_overrides = {"derived_roles": []}
    state.rate_limiter = NoopRateLimiter()
    monkeypatch.setattr("provisa.api.app.state", state)
    monkeypatch.setattr("provisa.core.control_plane_id.current", lambda: "cp-1")
    admin = _Pool(rows_by_table={"user_org_memberships": [], "user_profiles": []})
    state.admin_db = cast("Any", admin)
    app = FastAPI()
    app.add_middleware(RateLimitMiddleware)
    app.add_middleware(
        AuthMiddleware,
        provider=_PictureProvider(),
        assignments_source="provisa",
        db_pool=_Pool(
            rows_by_table={"user_role_assignments": [{"role_id": "org_admin", "domain_id": "*"}]}
        ),
        admin_pool=admin,
        multitenancy=True,
        default_org_id="default",
    )
    app.include_router(auth_router)
    return TestClient(app, raise_server_exceptions=False)


def test_the_sign_in_providers_picture_is_reported(client):
    resp = client.get("/auth/me", headers={"Authorization": "Bearer tok:pic:ada"})
    assert resp.status_code == 200, resp.text
    assert resp.json()["picture"] == _PICTURE


def test_no_picture_claim_reports_null(client):
    resp = client.get("/auth/me", headers={"Authorization": "Bearer tok:bob"})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert "picture" in body
    assert body["picture"] is None
