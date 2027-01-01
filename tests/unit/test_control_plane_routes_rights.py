# Copyright (c) 2026 Kenneth Stott
# Canary: 73037e58-d5d7-43e6-a998-d019f6991fe8
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""Every control-plane route answers a platform administrator, reads included."""

# Requirements: REQ-073, REQ-1337, REQ-1503, REQ-1913

from __future__ import annotations

import types

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import provisa.api.app as appmod
import provisa.control_plane.router as cp
from provisa.control_plane.models import DataPlane, Org
from provisa.control_plane.store import ControlPlaneStore
from provisa.core.db import STANDARD_ROLE_RIGHTS
from provisa.security.rights import ORG_ADMIN_ROLE

pytestmark = [pytest.mark.unit]

_PLATFORM_ROLES = {
    "analyst": {"capabilities": ["query_development"], "domain_access": ["*"]},
    ORG_ADMIN_ROLE: {
        "capabilities": sorted(STANDARD_ROLE_RIGHTS[ORG_ADMIN_ROLE]),
        "domain_access": ["*"],
    },
    # What a single-tenant deployment's organization administrator holds: not the platform's both.
    "settings_only": {"capabilities": ["platform_settings"], "domain_access": []},
    "platform_admin": {"capabilities": ["platform_settings", "cross_org"], "domain_access": []},
}

_ORG = {"id": "o2", "name": "Birch", "data_plane_id": "dp1", "tier": "premium"}
_DATA_PLANE = {
    "id": "dp2",
    "org_id": "o1",
    "endpoint": "https://dp2.example.com",
    "region": "us-east-1",
}

# (method, route, path asked, body)
ROUTES = [
    ("POST", "/control-plane/orgs", "/control-plane/orgs", _ORG),
    ("GET", "/control-plane/orgs", "/control-plane/orgs", None),
    ("GET", "/control-plane/orgs/{org_id}/route", "/control-plane/orgs/o1/route", None),
    ("POST", "/control-plane/data-planes", "/control-plane/data-planes", _DATA_PLANE),
    ("GET", "/control-plane/data-planes", "/control-plane/data-planes", None),
]
_each_route = pytest.mark.parametrize(
    ("method", "path", "body"),
    [(m, p, b) for m, _, p, b in ROUTES],
    ids=[f"{m} {r}" for m, r, _, _ in ROUTES],
)


@pytest.fixture
def store(monkeypatch) -> ControlPlaneStore:
    held = ControlPlaneStore()
    held.register_data_plane(
        DataPlane(
            id="dp1",
            org_id="o1",
            endpoint="https://dp1.example.com",
            region="us-east-1",
            active=True,
        )
    )
    held.register_org(
        Org(
            id="o1",
            name="Acme",
            data_plane_id="dp1",
            created_at="2026-01-01T00:00:00+00:00",
            tier="premium",
        )
    )
    monkeypatch.setattr(cp, "_store", held)
    monkeypatch.setattr(appmod.state, "multitenancy", True)
    monkeypatch.setattr(
        type(appmod.state), "platform_roles", property(lambda _self: _PLATFORM_ROLES)
    )
    return held


def _client(role: str, credential_env: str | None = None) -> TestClient:
    """A client signed in as someone acting with ``role``."""
    app = FastAPI()
    app.include_router(cp.router)

    @app.middleware("http")
    async def _signed_in(request, call_next):
        request.state.identity = types.SimpleNamespace(
            user_id="lee", roles=[role], acting_roles=[role], credential_env=credential_env
        )
        return await call_next(request)

    return TestClient(app)


def _held(store: ControlPlaneStore) -> tuple[list[str], list[str]]:
    return [o.id for o in store.list_orgs()], [d.id for d in store.list_data_planes()]


def test_every_route_is_listed():
    mounted = {(m, r.path) for r in cp.router.routes for m in r.methods}  # type: ignore[attr-defined]
    assert mounted == {(m, r) for m, r, _, _ in ROUTES}


@_each_route
@pytest.mark.parametrize("role", ["analyst", ORG_ADMIN_ROLE, "settings_only"])
def test_a_caller_without_both_platform_rights_is_refused(store, role, method, path, body):
    resp = _client(role).request(method, path, json=body)
    assert resp.status_code == 403, resp.text
    assert "platform administrator" in resp.text
    assert _held(store) == (["o1"], ["dp1"])


@_each_route
def test_a_platform_administrators_token_acts_from_prod_alone(store, method, path, body):
    resp = _client("platform_admin", "dev").request(method, path, json=body)
    assert resp.status_code == 403, resp.text
    assert "issued for environment 'dev'" in resp.text
    assert _held(store) == (["o1"], ["dp1"])


@_each_route
@pytest.mark.parametrize("credential_env", [None, "prod"])
def test_a_platform_administrator_is_answered(store, credential_env, method, path, body):
    resp = _client("platform_admin", credential_env).request(method, path, json=body)
    assert resp.status_code == 200, resp.text


@pytest.mark.parametrize("path", ["/control-plane/orgs", "/control-plane/data-planes"])
def test_the_right_is_asked_before_the_body_is_judged(store, path):
    assert _client("analyst").post(path, json={}).status_code == 403


def test_an_unknown_organization_is_not_told_from_a_known_one(store):
    asked = _client("analyst")
    known = asked.get("/control-plane/orgs/o1/route")
    unknown = asked.get("/control-plane/orgs/none/route")
    assert (known.status_code, known.json()) == (unknown.status_code, unknown.json())
    assert known.status_code == 403
