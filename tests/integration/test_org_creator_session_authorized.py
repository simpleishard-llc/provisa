# Copyright (c) 2026 Kenneth Stott
# Canary: 5f21c8a4-3b7e-49d0-92c6-8a1e07b4dd63
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1320: the org creator is fully authorized in the SAME session, from the control-plane host.

Reported failure: a second user signed in, created an org, and the app answered "No roles
configured — you do not have permission to view this page." Signing out and back in fixed it.
Nothing in the suite caught that, because every existing onboarding test proves the creator's
``org_admin`` only by acting from the ORG subdomain (``acme.provisa.org``). Production
(``cloud.provisa.dev``) has no subdomain at all: the browser stays on the control-plane host for
the whole flow, so the org there is named by the X-Org-Provisa header rather than the Host
header (REQ-1235: belonging to one org does not name it), and ``/auth/me`` — the single call the UI trusts for "what may I do" — is answered on
that host too.

So this pins the control-plane-host path specifically, with no re-authentication anywhere: the
same Basic credentials that created the org must, once provisioning reports ``ready``, resolve
the new org, carry ``org_admin``, be reported as such by ``/auth/me``, and be accepted by an
org_admin-gated endpoint.

Like ``test_multi_org_onboarding_flow``, the data-plane build and physical provisioning are
stubbed — this is the control plane. DDL/verification run on a synchronous psycopg2 engine so the
async engines are only ever driven inside the TestClient's event loop.
"""

from __future__ import annotations

import base64
import os
import time

import bcrypt
import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, insert, text

from provisa.api.admin.invites_router import router as invites_router
from provisa.api.admin.orgs_router import router as orgs_router
from provisa.api.auth_router import router as auth_router
from provisa.auth.middleware import AuthMiddleware
from provisa.auth.providers.basic import BasicAuthProvider
from provisa.core import pgvector
from provisa.core.database import Database, create_engine_from_url
from provisa.transpiler.metadata_settings import CLIENT_ROLE
from provisa.core.schema_admin import REGISTRY_TABLES, local_users, orgs
from provisa.core.schema_admin import metadata as admin_metadata
from provisa.core.schema_org import metadata as org_metadata
from provisa.core.schema_org import domains, roles, sources
from tests.served_config import served_config
from tests.integration.signin_tables import stamp_plane

# The middleware here is built without the wiring, so it serves its own default org, root; the app
# serves root as its own org to match (REQ-1266) -- every request reads that org's runtime.
pytestmark = [pytest.mark.integration, pytest.mark.deployment_org("root")]

_PG_HOST = os.environ.get("PG_HOST", "localhost")
_PG_PORT = os.environ.get("PG_PORT", "5432")
_SYNC_URL = f"postgresql+psycopg://provisa:provisa@{_PG_HOST}:{_PG_PORT}/provisa"
_ASYNC_URL = f"postgresql+psycopg://provisa:provisa@{_PG_HOST}:{_PG_PORT}/provisa"

_ADMIN_SCHEMA = "test_req1320_admin"
_TENANT_SCHEMA = "test_req1320_tenant"

_ACCOUNTS = {"founder": "pw-founder", "creator": "pw-creator"}
# The control-plane host — no org subdomain. This is what production serves; the whole point.
_CONTROL_HOST = "cloud.provisa.org"
_ORG_ID = "widgets"


def _basic(username: str) -> dict[str, str]:
    raw = f"{username}:{_ACCOUNTS[username]}".encode()
    return {"Authorization": "Basic " + base64.b64encode(raw).decode()}


def _headers(username: str) -> dict[str, str]:
    return {**_basic(username), "host": _CONTROL_HOST}


def _in_org(username: str) -> dict[str, str]:
    """The same credentials on a request that names the org (REQ-1235). On the control-plane
    host there is no org subdomain, so the UI names the org it selected with X-Org-Provisa; a
    request that names none is refused there, sole membership or not."""
    return {**_headers(username), "x-org-provisa": _ORG_ID}


def _prepare_sync():
    engine = create_engine(_SYNC_URL, pool_pre_ping=True)
    with engine.begin() as conn:
        conn.execute(text(f"DROP SCHEMA IF EXISTS {_ADMIN_SCHEMA} CASCADE"))
        conn.execute(text(f"DROP SCHEMA IF EXISTS {_TENANT_SCHEMA} CASCADE"))
        conn.execute(text(f"CREATE SCHEMA {_ADMIN_SCHEMA}"))
        conn.execute(text(f"CREATE SCHEMA {_TENANT_SCHEMA}"))

        conn.execute(text(f"SET search_path TO {_ADMIN_SCHEMA}"))
        admin_metadata.create_all(conn, tables=REGISTRY_TABLES)
        # REQ-1296: the bootstrap claim seats the claimant in the bootstrap org (state.org_id),
        # whose registry row exists at runtime before any claim — the membership row's FK names it.
        from provisa.api.app import state as app_state

        conn.execute(insert(orgs).values(id=app_state.org_id, name="Root", created_by="system"))
        for username, password in _ACCOUNTS.items():
            pw_hash = bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")
            conn.execute(
                insert(local_users).values(
                    id=username,
                    username=username,
                    password_hash=pw_hash,
                    email=f"{username}@example.com",
                    display_name=username,
                    is_active=True,
                )
            )

        # REQ-2190: a node start creates the admin terminal's client role once per database
        # (startup_seed._seed_catalog_client); provisioning grants it the new org's registry view.
        conn.execute(
            text(
                f"DO $$ BEGIN CREATE ROLE {CLIENT_ROLE} NOLOGIN NOINHERIT; "
                "EXCEPTION WHEN duplicate_object THEN NULL; END $$"
            )
        )
        # REQ-2185: the org's library passages are pgvector columns; a node creates the extension
        # in public before an org's schema is laid out (pgvector.require), as it is here.
        conn.execute(text(f'CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA "{pgvector.SCHEMA}"'))
        conn.execute(text(f"SET search_path TO {_TENANT_SCHEMA}"))
        org_metadata.create_all(conn)
        stamp_plane(conn)
        # schema.sql seeds org_admin/analyst/platform_admin per org; provisioning is stubbed here, so
        # the FK targets for user_role_assignments have to exist up front. The bootstrap claim
        # grants platform_admin as well as org_admin (REQ-1297).
        conn.execute(insert(roles).values(id="org_admin"))
        conn.execute(insert(roles).values(id="analyst"))
        conn.execute(insert(roles).values(id="platform_admin"))
        # REQ-1301: provisioning refreshes the root org-registry view, registered under the
        # provisa-admin source in the meta domain — rows the startup seeder writes before any org
        # is provisioned.
        conn.execute(insert(sources).values(id="provisa-admin", type="postgresql"))
        conn.execute(insert(domains).values(id="meta"))
    return engine


@pytest.fixture
def planes(monkeypatch):
    sync_engine = _prepare_sync()

    admin_db = Database(create_engine_from_url(_ASYNC_URL), name="admin", search_path=_ADMIN_SCHEMA)
    tenant_db = Database(
        create_engine_from_url(_ASYNC_URL), name="tenant", search_path=_TENANT_SCHEMA
    )

    from provisa.api.app import state as app_state

    default_rt = app_state.org_registry.get(app_state.org_id)
    monkeypatch.setattr(app_state, "admin_db", admin_db, raising=False)
    # REQ-2008: /auth/me reports the control plane's id, which the platform start creates; this
    # app is assembled from its routers and skips that start.
    monkeypatch.setattr("provisa.core.control_plane_id.current", lambda: "cp-test")
    monkeypatch.setattr(app_state, "multitenancy", True, raising=False)
    monkeypatch.setattr(default_rt, "tenant_db", tenant_db)
    # REQ-1919: an org's role assignments are its model, kept in its model store; the claim and the
    # auth middleware both reach them through model_db. This test's one schema holds both stores.
    monkeypatch.setattr(default_rt, "model_db", tenant_db)
    monkeypatch.setattr(
        default_rt,
        "roles",
        {
            "platform_admin": {"capabilities": ["platform_settings", "cross_org"]},
            "org_admin": {"capabilities": ["user_management", "source_registration"]},
            "analyst": {"capabilities": ["query_development"]},
        },
    )
    # A served app always holds its parsed config. Provisioning reads the platform's default region
    # grant from it (REQ-1922), which a hand-built namespace does not carry.
    monkeypatch.setattr(
        app_state,
        "config",
        served_config(auth={"provider": "basic"}, derived_roles=[]),
        raising=False,
    )
    monkeypatch.setattr(
        app_state, "auth_config", {"provider": "basic", "bootstrap_superadmin": True}, raising=False
    )

    # Mirrors build_org_runtime's keyword-only tail (include_demo, isolated_engine, external_engine,
    # engine_kind, engine_url, shard, storage_url) without restating it: this stub cares about none
    # of them, and naming a subset means every new build argument breaks the fixture instead of the
    # code under test.
    async def _fake_build(org_id, **_kwargs):
        from provisa.api.org_runtime import OrgRuntime
        from tests.helpers import ready_org_folder

        # The org's folder, as the real build makes it ready first (REQ-1992).
        ready_org_folder(org_id)

        return OrgRuntime(
            org_id=org_id, model_db=tenant_db, tenant_db=tenant_db, record_db=tenant_db
        )

    async def _noop_provision(*_args, **_kwargs):
        return None

    monkeypatch.setattr("provisa.api.app.build_org_runtime", _fake_build, raising=False)
    monkeypatch.setattr(
        "provisa.core.org_provisioning.provision_org", _noop_provision, raising=False
    )

    # The org registry is process-wide and has no TTL, so a runtime cached by an earlier test in
    # this module would hand this one a Database bound to that test's (now-closed) event loop —
    # "attached to a different loop". Each test creates the org afresh; evict on both sides.
    app_state.org_registry.invalidate(_ORG_ID)

    yield admin_db, tenant_db, sync_engine

    app_state.org_registry.invalidate(_ORG_ID)
    with sync_engine.begin() as conn:
        conn.execute(text(f"DROP SCHEMA IF EXISTS {_ADMIN_SCHEMA} CASCADE"))
        conn.execute(text(f"DROP SCHEMA IF EXISTS {_TENANT_SCHEMA} CASCADE"))
    sync_engine.dispose()

    # admin_db/tenant_db are never disposed by the code under test (the app they back is torn
    # down by TestClient's own finalizer, which closes its portal loop before this one runs), so
    # each test leaks a pool's worth of connections into the shared Postgres unless disposed here.
    admin_db.engine.dispose()
    tenant_db.engine.dispose()


def _make_app(admin_db: Database, tenant_db: Database) -> FastAPI:
    app = FastAPI()
    app.add_middleware(
        AuthMiddleware,
        provider=BasicAuthProvider(admin_db),
        admin_pool=admin_db,
        db_pool=tenant_db,
        assignments_source="provisa",
        default_assignments=[],
        multitenancy=True,
        bootstrap_superadmin=True,
        default_org_id="root",
    )
    app.include_router(auth_router)
    app.include_router(orgs_router)
    app.include_router(invites_router)

    @app.get("/whoami")
    async def _whoami(request: Request):  # noqa: RUF029 — Starlette route must be async
        return {
            "roles": request.state.identity.roles,
            "active_org_id": request.state.active_org_id,
        }

    return app


def _poll_ready(client: TestClient, org_id: str, headers: dict[str, str]) -> dict:
    for _ in range(50):
        resp = client.get(f"/admin/orgs/{org_id}/status", headers=headers)
        assert resp.status_code == 200, resp.text
        record = resp.json()
        if record["provisioning_state"] != "provisioning":
            return record
        time.sleep(0.02)
    raise AssertionError("org never left 'provisioning' state")


@pytest.fixture
def created_org(planes):
    """Seat the platform superadmin, then have ``creator`` self-create an org and reach ``ready``.

    The returned client keeps NO session state of its own — every call re-sends the same Basic
    credentials, so "the same session" here means literally the same identity with no re-login."""
    admin_db, tenant_db, sync_engine = planes
    with TestClient(_make_app(admin_db, tenant_db), raise_server_exceptions=True) as client:
        claim = client.post("/auth/claim-bootstrap", headers=_headers("founder"))
        assert claim.status_code == 200, claim.text

        created = client.post(
            "/admin/orgs/",
            json={"id": _ORG_ID, "name": "Widgets", "include_demo": False},
            headers=_headers("creator"),
        )
        assert created.status_code == 200, created.text
        assert created.json()["provisioning_state"] == "provisioning"

        status = _poll_ready(client, _ORG_ID, _headers("creator"))
        assert status["provisioning_state"] == "ready", status
        assert status["provisioning_error"] is None, status

        yield client, sync_engine


def test_creator_resolves_the_new_org_on_the_control_plane_host(created_org):
    # REQ-1235: with no subdomain to read, the org is the one the request names. The UI selects
    # the org it just created (OnboardOrgPage: selectOrg, then refresh) and names it on every
    # request; without that the UI gets a 401 "Org selection required" and renders the
    # permission-denied page even though the org exists and is ready.
    client, _ = created_org
    who = client.get("/whoami", headers=_in_org("creator"))
    assert who.status_code == 200, who.text
    assert who.json()["active_org_id"] == _ORG_ID, who.json()


def test_creator_carries_org_admin_in_the_same_session(created_org):
    # No re-authentication between create and this call — the identity resolved for THIS request
    # must already carry the tenant-plane grant the provisioning task wrote.
    client, _ = created_org
    who = client.get("/whoami", headers=_in_org("creator"))
    assert who.status_code == 200, who.text
    assert "org_admin" in who.json()["roles"], who.json()


def test_auth_me_reports_the_new_org_and_role(created_org):
    # /auth/me is the only thing the UI consults to decide what to render; "No roles configured"
    # is literally an empty `assignments` here. Membership must list the new org too, or the org
    # switcher has nothing to select.
    client, _ = created_org
    me = client.get("/auth/me", headers=_in_org("creator"))
    assert me.status_code == 200, me.text
    body = me.json()
    assert body["active_org_id"] == _ORG_ID, body
    assert "org_admin" in {a["role_id"] for a in body["assignments"]}, body
    assert _ORG_ID in {m["org_id"] for m in body["org_memberships"]}, body


def test_creator_may_immediately_use_an_org_admin_endpoint(created_org):
    # Authorization proven by effect, not by self-report: an org_admin-gated write must succeed
    # from the control-plane host, with no org subdomain and no re-login.
    client, _ = created_org
    invite = client.post(
        "/admin/invites/",
        json={"org_id": _ORG_ID, "role_id": "analyst"},
        headers=_in_org("creator"),
    )
    assert invite.status_code == 200, invite.text
    assert invite.json()["role_id"] == "analyst"


def test_a_request_naming_no_org_is_refused_and_told_what_to_send(created_org):
    # REQ-1235: the creator belongs to exactly one org, and that still does not name it.
    client, _ = created_org
    who = client.get("/whoami", headers=_headers("creator"))
    assert who.status_code == 401, who.text
    assert "X-Org-Provisa" in who.json()["detail"], who.json()
