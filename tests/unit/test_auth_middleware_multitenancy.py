# Copyright (c) 2026 Kenneth Stott
# Canary: 3fc1caa2-e863-4f77-81ef-1999d858ea19
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""AuthMiddleware multitenancy paths: assignment→identity.roles mirroring, X-Org-Id
membership enforcement, the REQ-1266 bootstrap fall-through under multitenancy,
and REQ-1276 Host subdomain-based org resolution."""

from __future__ import annotations

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from sqlalchemy.sql.dml import Delete, Insert
from sqlalchemy.sql.selectable import Join

from provisa.auth.middleware import AuthMiddleware
from provisa.auth.models import AuthIdentity, AuthProvider


@pytest.fixture(autouse=True)
def _deployment_org_is_root(serve_deployment_org):
    """The middleware's deployment org is 'root'; the app state serves it (REQ-1266)."""
    serve_deployment_org("root")


@pytest.fixture(autouse=True)
def _stub_org_runtime(monkeypatch):
    """REQ-1266: for a non-default org member the middleware re-reads assignments from that org's
    schema, pre-building its data-plane runtime via ensure_org_runtime. That build is an integration
    concern (needs the real admin plane); here the fake db_pool ignores the bound org, so stub it."""

    async def _noop(_org_id: str, _env: str | None = None):
        return None

    monkeypatch.setattr("provisa.api.app.ensure_org_runtime", _noop, raising=False)


@pytest.fixture(autouse=True)
def _no_owner_rewrite(monkeypatch):
    """REQ-2219: a sign-in that changes a person's entitlement rows rewrites object_owners
    (effective_store.write_person). That rewrite reads the org's model tables, which this fake
    pool does not hold; who owns what is tested over a real store in test_owner_roles."""

    async def _unread(_conn, _principal: str | None = None) -> None:
        return None

    monkeypatch.setattr("provisa.entitlements.owners.write_object_owners", _unread)


@pytest.fixture(autouse=True)
def _seeded_roles(monkeypatch):
    """REQ-1337: the middleware decides nothing from a role NAME — it resolves the assigned role ids
    to the RIGHTS those roles carry. That resolution reads the loaded roles registry, which in a real
    process comes from the schema.sql seed; these tests never build app state, so mirror the seed
    here. ``cross_org`` is what makes platform_admin control-plane."""
    seeded = {
        "platform_admin": {
            "id": "platform_admin",
            "capabilities": ["platform_settings", "cross_org"],
        },
        "org_admin": {"id": "org_admin", "capabilities": ["user_management"]},
        "developer": {"id": "developer", "capabilities": ["query_development"]},
        "analyst": {"id": "analyst", "capabilities": ["usage"]},
    }
    monkeypatch.setattr("provisa.auth.middleware._loaded_roles", lambda: seeded)
    # The platform plane's definitions are the deployment org's, the same seed (REQ-1327).
    monkeypatch.setattr("provisa.auth.middleware._platform_roles", lambda: seeded)
    # Nor does any org here record attributes for its members (REQ-1382).
    monkeypatch.setattr("provisa.auth.middleware._loaded_user_attributes", lambda _user_id: {})
    # Nor declares a claim type (REQ-2057).
    monkeypatch.setattr("provisa.auth.middleware._loaded_derived_roles", lambda: [])


class _Provider(AuthProvider):
    """Accepts 'tok:<user_id>' → identity for that user; rejects anything else."""

    provider_name = "firebase"

    async def validate_token(self, token: str) -> AuthIdentity:
        if token.startswith("tok:"):
            uid = token[len("tok:") :]
            return AuthIdentity(
                user_id=uid, email=f"{uid}@x.io", display_name=uid, roles=[], raw_claims={}
            )
        raise ValueError("Invalid token")


class _Row:
    def __init__(self, mapping: dict) -> None:
        self._mapping = mapping

    def __getitem__(self, idx: int):
        return list(self._mapping.values())[idx]


class _Result:
    def __init__(self, rows: list[dict]) -> None:
        self._rows = [_Row(m) for m in rows]

    def fetchall(self):
        return self._rows

    def fetchone(self):
        return self._rows[0] if self._rows else None


class _Conn:
    """Fake pooled connection. execute_core returns preconfigured rows keyed by the
    queried table name; the superadmin_bootstrap row is whoever already holds the slot."""

    def __init__(self, pool: "_Pool") -> None:
        self._pool = pool

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    def transaction(self):
        return self

    async def advisory_xact_lock(self, key: int) -> None:
        """One request at a time reaches this fake: there is no other writer to wait for."""

    async def fetch(self, sql: str) -> list[dict]:
        """The stored stamps, read before a save reads its rows again (REQ-1914)."""
        assert "config_stamp" in sql
        return [{"kind": "build", "stamp": 0}]

    async def execute_core(self, stmt):
        # REQ-1383: rewriting a member's provider record at sign-in is a write this fake keeps.
        if isinstance(stmt, (Insert, Delete)):
            self._pool.writes.append(stmt.table.name)
            return _Result([])
        source = stmt.get_final_froms()[0]
        # REQ-1476: bindable_memberships selects from a join, so walk down to the driving table.
        while isinstance(source, Join):
            source = source.left
        table = source.name
        # REQ-1290: the middleware READS this table and never writes it, so the claimant is just
        # another preconfigured row — an unclaimed deployment is the empty list.
        if table == "superadmin_bootstrap":
            claimant = self._pool.claimant
            return _Result([{"user_id": claimant}] if claimant is not None else [])
        rows = self._pool.rows_by_table.get(table, [])
        if table == "user_role_assignments":  # a grant with no end, where a test names none
            rows = [{"expires_at": None, **row} for row in rows]
        if _selects_only_the_pin(stmt):
            # REQ-1596: the membership's environment pin, read by its column; a row that names
            # none is a membership confined to no environment.
            rows = [{"env_name": row.get("env_name")} for row in rows]
        return _Result(rows)

    async def read_alone(self, stmt):
        """A read sent alone in autocommit (REQ-2176), as env_store.get_env sends it: the same
        preconfigured rows execute_core answers, since this fake holds no transaction."""
        return await self.execute_core(stmt)

    async def upsert(self, *a, **k):
        return None

    async def upsert_returning(self, *a, **k):
        raise AssertionError(
            "REQ-1290: the middleware must never claim the platform-admin slot — claiming is an "
            "explicit POST /auth/claim-bootstrap from the first-login page"
        )


def _selects_only_the_pin(stmt) -> bool:
    """Whether ``stmt`` reads only a membership's environment pin (env_routing._membership_pin)."""
    return [c.name for c in stmt.selected_columns] == ["env_name"]


class _Pool:
    def __init__(self, rows_by_table=None, claimant=None) -> None:
        self.rows_by_table = rows_by_table or {}
        self.claimant = claimant
        self.writes: list[str] = []

    def acquire(self):
        return _Conn(self)


def _make_app(**kw):
    app = FastAPI()
    app.add_middleware(AuthMiddleware, provider=_Provider(), **kw)

    @app.get("/test")
    async def _test(request: Request):
        return {
            "user_id": request.state.identity.user_id,
            "roles": request.state.identity.roles,
            "role": request.state.role,
            "active_org_id": request.state.active_org_id,
        }

    @app.get("/auth/me")
    async def _me(request: Request):
        return {
            "roles": request.state.identity.roles,
            "active_org_id": request.state.active_org_id,
        }

    @app.get("/billing/reservation")
    async def _reservation(request: Request):
        return {"active_org_id": request.state.active_org_id}

    return app


def _auth(uid: str) -> dict:
    return {"Authorization": f"Bearer tok:{uid}"}


def _auth_in(uid: str, org: str) -> dict:
    """The same credential on a request that names its org, as every multi-tenant request does
    (REQ-1235): on the control-plane host the org is named by the X-Org-Provisa header."""
    return {**_auth(uid), "x-org-provisa": org}


# --- assignment → identity.roles mirroring (provisa mode) ----------------------


def test_provisa_db_assignments_mirror_into_identity_roles():
    # A Firebase token carries no roles claim; the DB row must surface to identity.roles
    # so the capability layer sees the granted org role.
    db = _Pool(
        rows_by_table={"user_role_assignments": [{"role_id": "org_admin", "domain_id": "*"}]}
    )
    admin = _Pool(rows_by_table={"user_org_memberships": [{"org_id": "acme"}]})
    app = _make_app(assignments_source="provisa", db_pool=db, admin_pool=admin, multitenancy=True)
    client = TestClient(app)
    resp = client.get("/test", headers=_auth_in("u1", "acme"))
    assert resp.status_code == 200
    assert resp.json()["roles"] == ["org_admin"]
    assert resp.json()["active_org_id"] == "acme"


def test_domain_scoped_assignment_renders_colon_claim():
    db = _Pool(
        rows_by_table={"user_role_assignments": [{"role_id": "analyst", "domain_id": "sales"}]}
    )
    admin = _Pool(rows_by_table={"user_org_memberships": [{"org_id": "acme"}]})
    app = _make_app(assignments_source="provisa", db_pool=db, admin_pool=admin, multitenancy=True)
    resp = TestClient(app).get("/test", headers=_auth_in("u1", "acme"))
    assert resp.json()["roles"] == ["analyst:sales"]


def test_empty_db_rows_fall_back_to_default_assignments():
    db = _Pool(rows_by_table={"user_role_assignments": []})
    admin = _Pool(rows_by_table={"user_org_memberships": [{"org_id": "acme"}]})
    app = _make_app(
        assignments_source="provisa",
        db_pool=db,
        admin_pool=admin,
        multitenancy=True,
        default_assignments=[{"role_id": "viewer", "domain_id": "*"}],
    )
    resp = TestClient(app).get("/test", headers=_auth_in("u1", "acme"))
    assert resp.json()["roles"] == ["viewer"]


def test_no_org_selection_required_on_tenant_path():
    # Member of two orgs, no subdomain org, non-platform path → must choose.
    db = _Pool(
        rows_by_table={"user_role_assignments": [{"role_id": "org_admin", "domain_id": "*"}]}
    )
    admin = _Pool(rows_by_table={"user_org_memberships": [{"org_id": "acme"}, {"org_id": "beta"}]})
    app = _make_app(assignments_source="provisa", db_pool=db, admin_pool=admin, multitenancy=True)
    resp = TestClient(app).get("/test", headers=_auth("u1"))
    assert resp.status_code == 401
    assert "Org selection" in resp.json()["detail"]


def test_member_less_user_allowed_on_platform_plane():
    # Just-authenticated invitee with no membership yet: /auth/* must not 401; active org None.
    db = _Pool(rows_by_table={"user_role_assignments": []})
    admin = _Pool(rows_by_table={"user_org_memberships": []})
    app = _make_app(assignments_source="provisa", db_pool=db, admin_pool=admin, multitenancy=True)
    resp = TestClient(app).get("/auth/me", headers=_auth("newbie"))
    assert resp.status_code == 200
    assert resp.json()["active_org_id"] is None


def test_member_less_user_allowed_on_billing():
    # REQ-1476: the buyer signing up holds no membership — the org is a reservation until the
    # checkout completes — so the org-selection gate must not stand between them and /billing.
    db = _Pool(rows_by_table={"user_role_assignments": []})
    admin = _Pool(rows_by_table={"user_org_memberships": []})
    app = _make_app(assignments_source="provisa", db_pool=db, admin_pool=admin, multitenancy=True)
    resp = TestClient(app).get("/billing/reservation", headers=_auth("newbie"))
    assert resp.status_code == 200
    assert resp.json()["active_org_id"] is None


def test_member_less_user_blocked_on_tenant_plane():
    db = _Pool(rows_by_table={"user_role_assignments": []})
    admin = _Pool(rows_by_table={"user_org_memberships": []})
    app = _make_app(assignments_source="provisa", db_pool=db, admin_pool=admin, multitenancy=True)
    resp = TestClient(app).get("/test", headers=_auth("newbie"))
    assert resp.status_code == 401


# --- REQ-1266 bootstrap fall-through under multitenancy ------------------------


def test_bootstrap_claimant_is_granted_platform_admin():
    # The claim seats the claimant in the bootstrap org (_seat_claimant_in_root), which every
    # request then names (REQ-1935: no org is implied).
    admin = _Pool(rows_by_table={"user_org_memberships": [{"org_id": "root"}]}, claimant="first")
    # A tenant pool is bound on every real request — REQ-1439 writes the user_directory mirror
    # through it on the same sign-in that upserts the platform profile.
    db = _Pool(rows_by_table={"user_role_assignments": []})
    app = _make_app(
        bootstrap_superadmin=True,
        db_pool=db,
        admin_pool=admin,
        multitenancy=True,
        default_org_id="root",
    )
    resp = TestClient(app).get("/test", headers=_auth_in("first", "root"))
    assert resp.status_code == 200
    assert resp.json()["roles"] == ["platform_admin"]  # REQ-1297


# --- REQ-1338: the claimant keeps the org_admin seat the claim writes ----------------
#
# _seat_claimant_in_root (api/auth_router.py) grants the claimant BOTH platform_admin and org_admin
# in the bootstrap org. The middleware used to short-circuit the claimant with a hard-coded
# [platform_admin] and return, so that org_admin seat was never read: every data request from the
# deployment's own administrator resolved the control-plane role, and REQ-1327 builds no data schema
# for a cross_org role — /data/graphql answered 400 "No schema available for role 'platform_admin'".


def _claimant_app(assignment_rows, **kw):
    db = _Pool(rows_by_table={"user_role_assignments": assignment_rows})
    admin = _Pool(rows_by_table={"user_org_memberships": [{"org_id": "root"}]}, claimant="first")
    return _make_app(
        bootstrap_superadmin=True,
        assignments_source="provisa",
        db_pool=db,
        admin_pool=admin,
        multitenancy=True,
        default_org_id="root",
        **kw,
    )


_SEATED = [
    {"role_id": "platform_admin", "domain_id": "*"},
    {"role_id": "org_admin", "domain_id": "*"},
]


def test_bootstrap_claimant_keeps_the_org_admin_seat_granted_by_the_claim():
    resp = TestClient(_claimant_app(_SEATED)).get("/test", headers=_auth_in("first", "root"))
    assert resp.status_code == 200
    assert sorted(resp.json()["roles"]) == ["org_admin", "platform_admin"]
    assert resp.json()["active_org_id"] == "root"


def test_the_acting_role_is_one_the_caller_holds_not_the_configured_default():
    # REQ-1338: default_role answers from deployment config, not from this user. With no header the
    # claimant acted as "analyst" — a role nobody granted them — instead of their org_admin seat.
    resp = TestClient(_claimant_app(_SEATED, default_role="analyst")).get(
        "/test", headers=_auth_in("first", "root")
    )
    assert resp.status_code == 200
    assert resp.json()["role"] == "org_admin"


def test_an_ordinary_user_also_acts_as_an_assigned_role_not_the_default():
    db = _Pool(
        rows_by_table={"user_role_assignments": [{"role_id": "developer", "domain_id": "*"}]}
    )
    admin = _Pool(rows_by_table={"user_org_memberships": [{"org_id": "acme"}]})
    app = _make_app(
        assignments_source="provisa",
        db_pool=db,
        admin_pool=admin,
        multitenancy=True,
        default_role="analyst",
    )
    resp = TestClient(app).get("/test", headers=_auth_in("u1", "acme"))
    assert resp.status_code == 200
    assert resp.json()["role"] == "developer"


def test_bootstrap_claimant_acts_as_a_data_plane_role_not_platform_admin():
    # The acting role is what data/endpoint.py resolves the schema by. platform_admin here is the
    # 400 the user saw.
    resp = TestClient(_claimant_app(_SEATED, default_role="platform_admin")).get(
        "/test", headers=_auth_in("first", "root")
    )
    assert resp.status_code == 200
    assert resp.json()["role"] == "org_admin"


def test_bootstrap_claimant_asking_for_platform_admin_gets_their_data_role():
    # REQ-1327 at the header: the UI may send platform_admin (it is a genuinely assigned role); the
    # data surfaces must still act as the caller's data-plane role rather than refuse the request.
    resp = TestClient(_claimant_app(_SEATED)).get(
        "/test", headers={**_auth_in("first", "root"), "X-Provisa-Role": "platform_admin"}
    )
    assert resp.status_code == 200
    assert resp.json()["role"] == "org_admin"


def test_bootstrap_claimant_may_still_name_a_specific_data_role():
    resp = TestClient(_claimant_app([*_SEATED, {"role_id": "analyst", "domain_id": "*"}])).get(
        "/test", headers={**_auth_in("first", "root"), "X-Provisa-Role": "analyst"}
    )
    assert resp.status_code == 200
    assert resp.json()["role"] == "analyst"


def test_holding_the_bootstrap_slot_grants_platform_admin_even_with_no_tenant_row():
    # The slot IS the grant (REQ-1297): on a deployment whose tenant plane holds nothing for the
    # claimant, the control plane must still be reachable.
    resp = TestClient(_claimant_app([])).get("/test", headers=_auth_in("first", "root"))
    assert resp.status_code == 200
    assert resp.json()["roles"] == ["platform_admin"]


def test_a_non_claimant_is_not_handed_platform_admin():
    db = _Pool(
        rows_by_table={"user_role_assignments": [{"role_id": "org_admin", "domain_id": "*"}]}
    )
    admin = _Pool(
        rows_by_table={"user_org_memberships": [{"org_id": "root"}]}, claimant="somebody-else"
    )
    app = _make_app(
        bootstrap_superadmin=True,
        assignments_source="provisa",
        db_pool=db,
        admin_pool=admin,
        multitenancy=True,
        default_org_id="root",
    )
    resp = TestClient(app).get("/test", headers=_auth_in("second", "root"))
    assert resp.status_code == 200
    assert resp.json()["roles"] == ["org_admin"]


def test_an_unclaimed_slot_is_not_taken_by_merely_authenticating():
    # REQ-1290: this is the defect that reached production. Claiming on any authenticated request
    # meant a browser holding a still-valid token took platform admin on a page refresh, before the
    # first-login disclosure (REQ-1288) could render. _Conn.upsert_returning now fails the test if
    # the middleware writes the slot at all.
    admin = _Pool(rows_by_table={"user_org_memberships": [{"org_id": "acme"}]}, claimant=None)
    db = _Pool(rows_by_table={"user_role_assignments": [{"role_id": "analyst", "domain_id": "*"}]})
    app = _make_app(
        bootstrap_superadmin=True,
        admin_pool=admin,
        db_pool=db,
        assignments_source="provisa",
        multitenancy=True,
    )
    resp = TestClient(app).get("/test", headers=_auth_in("passer-by", "acme"))
    assert resp.status_code == 200
    assert resp.json()["roles"] == ["analyst"], "authenticating must not confer admin"


def test_bootstrap_second_user_403_when_single_tenant():
    admin = _Pool(rows_by_table={"user_org_memberships": []}, claimant="first")
    app = _make_app(bootstrap_superadmin=True, admin_pool=admin, multitenancy=False)
    resp = TestClient(app).get("/test", headers=_auth("second"))
    assert resp.status_code == 403
    assert "single administrator" in resp.json()["detail"]


def test_bootstrap_second_user_falls_through_when_multitenant():
    # Not the claimant → not 403; resolves via DB assignments + redeem-invite flow.
    admin = _Pool(rows_by_table={"user_org_memberships": [{"org_id": "acme"}]}, claimant="first")
    db = _Pool(
        rows_by_table={"user_role_assignments": [{"role_id": "org_admin", "domain_id": "*"}]}
    )
    app = _make_app(
        bootstrap_superadmin=True,
        admin_pool=admin,
        db_pool=db,
        assignments_source="provisa",
        multitenancy=True,
    )
    resp = TestClient(app).get("/test", headers=_auth_in("second", "acme"))
    assert resp.status_code == 200
    assert resp.json()["roles"] == ["org_admin"]
    assert resp.json()["active_org_id"] == "acme"


# --- REQ-1276 Host subdomain-based org resolution ------


def test_subdomain_host_resolves_org():
    # REQ-1276: acme.provisa.org → org "acme"
    db = _Pool(rows_by_table={"user_role_assignments": [{"role_id": "analyst", "domain_id": "*"}]})
    admin = _Pool(rows_by_table={"user_org_memberships": [{"org_id": "acme"}]})
    app = _make_app(assignments_source="provisa", db_pool=db, admin_pool=admin, multitenancy=True)
    resp = TestClient(app, base_url="http://acme.provisa.org").get("/test", headers=_auth("u1"))
    assert resp.status_code == 200
    assert resp.json()["active_org_id"] == "acme"


def test_apex_host_resolves_to_none():
    # REQ-1276: provisa.org → no org (None)
    db = _Pool(
        rows_by_table={"user_role_assignments": [{"role_id": "platform_admin", "domain_id": "*"}]}
    )
    admin = _Pool(rows_by_table={"user_org_memberships": []})
    app = _make_app(assignments_source="provisa", db_pool=db, admin_pool=admin, multitenancy=True)
    resp = TestClient(app, base_url="http://provisa.org").get("/auth/me", headers=_auth("u1"))
    assert resp.status_code == 200
    assert resp.json()["active_org_id"] is None


def test_localhost_resolves_to_none():
    # REQ-1276: localhost → no org (None)
    db = _Pool(
        rows_by_table={"user_role_assignments": [{"role_id": "platform_admin", "domain_id": "*"}]}
    )
    admin = _Pool(rows_by_table={"user_org_memberships": []})
    app = _make_app(assignments_source="provisa", db_pool=db, admin_pool=admin, multitenancy=True)
    resp = TestClient(app, base_url="http://localhost:3000").get("/auth/me", headers=_auth("u1"))
    assert resp.status_code == 200
    assert resp.json()["active_org_id"] is None


def test_control_plane_host_cloud_uses_x_org_provisa_header():
    # REQ-1276: cloud.provisa.dev requires x-org-provisa header for org. The member holds a data
    # role there: holding none, it is refused by name (REQ-802).
    db = _Pool(
        rows_by_table={
            "user_role_assignments": [
                {"role_id": "platform_admin", "domain_id": "*"},
                {"role_id": "developer", "domain_id": "*"},
            ]
        }
    )
    admin = _Pool(rows_by_table={"user_org_memberships": [{"org_id": "acme"}]})
    app = _make_app(assignments_source="provisa", db_pool=db, admin_pool=admin, multitenancy=True)
    resp = TestClient(app, base_url="http://cloud.provisa.dev").get(
        "/test",
        headers={**_auth("u1"), "x-org-provisa": "acme"},
    )
    assert resp.status_code == 200
    assert resp.json()["active_org_id"] == "acme"


def test_control_plane_host_cloud_without_header_resolves_to_none():
    # REQ-1276: cloud.provisa.dev with no header → None (platform-plane auth allowed)
    db = _Pool(
        rows_by_table={"user_role_assignments": [{"role_id": "platform_admin", "domain_id": "*"}]}
    )
    admin = _Pool(rows_by_table={"user_org_memberships": []})
    app = _make_app(assignments_source="provisa", db_pool=db, admin_pool=admin, multitenancy=True)
    resp = TestClient(app, base_url="http://cloud.provisa.dev").get("/auth/me", headers=_auth("u1"))
    assert resp.status_code == 200
    assert resp.json()["active_org_id"] is None


def test_subdomain_non_member_rejected_req1276():
    # REQ-1276: user not a member of org from subdomain → 403
    db = _Pool(rows_by_table={"user_role_assignments": [{"role_id": "analyst", "domain_id": "*"}]})
    admin = _Pool(rows_by_table={"user_org_memberships": [{"org_id": "acme"}]})
    app = _make_app(assignments_source="provisa", db_pool=db, admin_pool=admin, multitenancy=True)
    resp = TestClient(app, base_url="http://evil.provisa.org").get(
        "/test",
        headers=_auth("u1"),
    )
    assert resp.status_code == 403
    assert "evil" in resp.json()["detail"]


def test_control_plane_host_with_non_member_org_header_rejected():
    # REQ-1276: x-org-provisa header with non-member org → 403
    db = _Pool(rows_by_table={"user_role_assignments": [{"role_id": "analyst", "domain_id": "*"}]})
    admin = _Pool(rows_by_table={"user_org_memberships": [{"org_id": "acme"}]})
    app = _make_app(assignments_source="provisa", db_pool=db, admin_pool=admin, multitenancy=True)
    resp = TestClient(app, base_url="http://cloud.provisa.dev").get(
        "/test",
        headers={**_auth("u1"), "x-org-provisa": "evil"},
    )
    assert resp.status_code == 403
    assert "evil" in resp.json()["detail"]


def test_platform_admin_subdomain_nonmember_org_denied_req1327():
    # REQ-1327: membership is the ONLY way into an org — the platform_admin role is control-plane
    # and confers no tenant binding. Naming a non-member org via subdomain is rejected, same as
    # for any other identity (the audited REQ-1303 recovery grant is the sanctioned way in).
    db = _Pool(
        rows_by_table={"user_role_assignments": [{"role_id": "platform_admin", "domain_id": "*"}]}
    )
    admin = _Pool(rows_by_table={"user_org_memberships": []})
    app = _make_app(assignments_source="provisa", db_pool=db, admin_pool=admin, multitenancy=True)
    resp = TestClient(app, base_url="http://anyorg.provisa.org").get(
        "/test",
        headers=_auth("root"),
    )
    assert resp.status_code == 403
    assert "anyorg" in resp.json()["detail"]


# --- REQ-1935: a session names its org on every plane but the platform plane ---
#
# The class of defect these cover: the client decides "am I signed in?" from one endpoint and then
# issues requests to another. When the two planes disagree — /auth/me says platform_admin, the data
# plane says 401 — the UI reads the 401 as a dead credential, drops the token and forces a fresh
# sign-in. Every case below asserts plane AGREEMENT for one identity, which is the property that was
# actually broken; asserting only the happy endpoint is what let it ship.


def test_platform_admin_naming_no_org_is_refused_by_name_on_the_tenant_plane():
    # REQ-1935: no org is implied, the deployment's own included. The platform
    # operator's session works on the platform plane (/auth/me) and is refused, by name and with the
    # code the UI answers with a prompt to select an org, on every request that needs an org.
    db = _Pool(
        rows_by_table={"user_role_assignments": [{"role_id": "platform_admin", "domain_id": "*"}]}
    )
    admin = _Pool(rows_by_table={"user_org_memberships": []})
    app = _make_app(
        assignments_source="provisa",
        db_pool=db,
        admin_pool=admin,
        multitenancy=True,
        default_org_id="root",
    )
    client = TestClient(app)
    assert client.get("/auth/me", headers=_auth("root")).status_code == 200
    tenant = client.get("/test", headers=_auth("root"))
    assert tenant.status_code == 401
    assert tenant.json()["code"] == "auth.org_selection_required"
    assert "X-Org-Provisa" in tenant.json()["detail"]


def test_bootstrap_platform_admin_naming_no_org_is_refused_by_name():
    # REQ-1935: the identity that just claimed the bootstrap slot is a platform
    # principal like any other: usable on the platform plane, and refused by name where an org is
    # needed until it names one.
    admin = _Pool(rows_by_table={"user_org_memberships": []}, claimant="first")
    db = _Pool(rows_by_table={"user_role_assignments": []})
    app = _make_app(
        bootstrap_superadmin=True,
        db_pool=db,
        admin_pool=admin,
        multitenancy=True,
        default_org_id="root",
    )
    client = TestClient(app)
    assert client.get("/auth/me", headers=_auth("first")).status_code == 200
    tenant = client.get("/test", headers=_auth("first"))
    assert tenant.status_code == 401
    assert tenant.json()["code"] == "auth.org_selection_required"


def test_platform_admin_named_org_requires_membership_req1327():
    # REQ-1327: naming a tenant org selects it ONLY for members. A platform admin who was granted
    # membership + a role in that org (the audited REQ-1303 path) binds it and resolves the role
    # THAT org assigned — the platform set never carries across. (This fake pool answers every
    # org's read alike: acme's platform_admin row is dropped there, developer is what acme assigns.
    # Without it the admin holds no role in acme and is refused by name, REQ-802.)
    db = _Pool(
        rows_by_table={
            "user_role_assignments": [
                {"role_id": "platform_admin", "domain_id": "*"},
                {"role_id": "developer", "domain_id": "*"},
            ]
        }
    )
    admin = _Pool(rows_by_table={"user_org_memberships": [{"org_id": "acme"}]})
    app = _make_app(
        assignments_source="provisa",
        db_pool=db,
        admin_pool=admin,
        multitenancy=True,
        default_org_id="root",
    )
    resp = TestClient(app, base_url="http://cloud.provisa.dev").get(
        "/test", headers={**_auth("root"), "x-org-provisa": "acme"}
    )
    assert resp.status_code == 200
    assert resp.json()["active_org_id"] == "acme"
    assert resp.json()["role"] == "developer"


def test_non_admin_member_less_user_is_still_blocked_on_the_tenant_plane():
    # The platform-admin branch must not widen into "anyone with no memberships gets the default
    # org" — that would hand every just-authenticated stranger the default org's data.
    db = _Pool(rows_by_table={"user_role_assignments": [{"role_id": "analyst", "domain_id": "*"}]})
    admin = _Pool(rows_by_table={"user_org_memberships": []})
    app = _make_app(
        assignments_source="provisa",
        db_pool=db,
        admin_pool=admin,
        multitenancy=True,
        default_org_id="root",
    )
    assert TestClient(app).get("/test", headers=_auth("stranger")).status_code == 401


# --- REQ-1297 platform_admin is actively ignored in a tenant org ----------------


def test_tenant_org_assignment_naming_platform_admin_is_stripped():
    # The tenant schema CAN hold an assignment naming platform_admin — an org_admin can grant it via
    # user_management, and a config load carried it in. In a tenant org it must resolve to nothing:
    # not in identity.roles, so no capability, and /auth/me never reports it there.
    db = _Pool(
        rows_by_table={
            "user_role_assignments": [
                {"role_id": "platform_admin", "domain_id": "*"},
                {"role_id": "analyst", "domain_id": "*"},
            ]
        }
    )
    admin = _Pool(rows_by_table={"user_org_memberships": [{"org_id": "acme"}]})
    app = _make_app(
        assignments_source="provisa",
        db_pool=db,
        admin_pool=admin,
        multitenancy=True,
        default_org_id="root",
    )
    resp = TestClient(app).get("/test", headers=_auth_in("u1", "acme"))
    assert resp.status_code == 200
    assert resp.json()["roles"] == ["analyst"]
    assert resp.json()["active_org_id"] == "acme"


def test_platform_admin_only_assignment_in_tenant_org_is_refused():
    # Nothing remains once platform_admin is dropped, so there is no role to act as. Refusing is the
    # design: silently acting as platform_admin would be exactly the tenant-data access REQ-1297
    # forbids, and inventing a data role would be a fallback.
    db = _Pool(
        rows_by_table={"user_role_assignments": [{"role_id": "platform_admin", "domain_id": "*"}]}
    )
    admin = _Pool(rows_by_table={"user_org_memberships": [{"org_id": "acme"}]})
    app = _make_app(
        assignments_source="provisa",
        db_pool=db,
        admin_pool=admin,
        multitenancy=True,
        default_role="platform_admin",
        default_org_id="root",
    )
    resp = TestClient(app).get("/test", headers=_auth_in("u1", "acme"))
    assert resp.status_code == 403
    assert "confers no rights" in resp.json()["detail"]


def test_platform_admin_survives_in_the_root_org():
    # Root IS the control plane's org, so the strip must not reach it — otherwise the deployment's
    # own administrator loses the platform surfaces.
    db = _Pool(
        rows_by_table={"user_role_assignments": [{"role_id": "platform_admin", "domain_id": "*"}]}
    )
    admin = _Pool(rows_by_table={"user_org_memberships": [{"org_id": "root"}]})
    app = _make_app(
        assignments_source="provisa",
        db_pool=db,
        admin_pool=admin,
        multitenancy=True,
        default_org_id="root",
    )
    resp = TestClient(app).get("/test", headers=_auth_in("u1", "root"))
    assert resp.status_code == 200
    assert resp.json()["roles"] == ["platform_admin"]
    assert resp.json()["active_org_id"] == "root"


# --- REQ-1235: the credential authorizes the org; the request only names it ----------------------


class _OrgScopedProvider(_Provider):
    """Also accepts 'pat:<user_id>:<org_id>' → an identity whose credential is scoped to one org,
    as a personal access token's is."""

    async def validate_token(self, token: str) -> AuthIdentity:
        if token.startswith("pat:"):
            _, uid, org = token.split(":")
            return AuthIdentity(
                user_id=uid,
                email=f"{uid}@x.io",
                display_name=uid,
                roles=[],
                raw_claims={"pat": True},
                active_org_id=org,
            )
        return await super().validate_token(token)


def _org_scoped_app(memberships: list[str]):
    db = _Pool(rows_by_table={"user_role_assignments": [{"role_id": "analyst", "domain_id": "*"}]})
    admin = _Pool(rows_by_table={"user_org_memberships": [{"org_id": o} for o in memberships]})
    app = _make_app(assignments_source="provisa", db_pool=db, admin_pool=admin, multitenancy=True)
    # Swap the provider the helper installed for one that also issues org-scoped identities.
    app.user_middleware[0].kwargs["provider"] = _OrgScopedProvider()
    return app


def _pat(uid: str, org: str) -> dict:
    return {"Authorization": f"Bearer pat:{uid}:{org}"}


def test_org_scoped_credential_is_accepted_for_its_own_org():
    app = _org_scoped_app(["acme", "beta"])
    resp = TestClient(app, base_url="http://acme.provisa.org").get(
        "/test", headers=_pat("u1", "acme")
    )
    assert resp.status_code == 200
    assert resp.json()["active_org_id"] == "acme"


def test_org_scoped_credential_is_refused_for_another_org_the_user_belongs_to():
    # The user IS a member of beta; the credential was issued for acme. Membership does not
    # widen the credential.
    app = _org_scoped_app(["acme", "beta"])
    resp = TestClient(app, base_url="http://beta.provisa.org").get(
        "/test", headers=_pat("u1", "acme")
    )
    assert resp.status_code == 403
    assert "acme" in resp.json()["detail"]


def test_org_scoped_credential_is_refused_for_another_org_named_by_header():
    app = _org_scoped_app(["acme", "beta"])
    resp = TestClient(app, base_url="http://cloud.provisa.org").get(
        "/test", headers={**_pat("u1", "acme"), "x-org-provisa": "beta"}
    )
    assert resp.status_code == 403


def test_org_scoped_credential_names_its_org_when_the_request_names_none():
    # The credential itself names the org, so nothing is guessed.
    app = _org_scoped_app(["acme", "beta"])
    resp = TestClient(app).get("/test", headers=_pat("u1", "acme"))
    assert resp.status_code == 200
    assert resp.json()["active_org_id"] == "acme"


def test_org_scoped_credential_is_refused_once_its_owner_left_the_org():
    app = _org_scoped_app(["beta"])
    resp = TestClient(app).get("/test", headers=_pat("u1", "acme"))
    assert resp.status_code == 403


def test_person_scoped_identity_naming_no_org_is_not_given_one_by_lone_membership():
    # One membership is still not a named org: the request must say which org it is for.
    app = _org_scoped_app(["acme"])
    resp = TestClient(app).get("/test", headers=_auth("u1"))
    assert resp.status_code == 401
    assert "Org selection" in resp.json()["detail"]


def test_single_tenant_request_names_no_org_and_none_is_looked_up():
    """REQ-1235: a single-tenant deployment has no org to name. No request needs one, a named one
    changes nothing, and no membership is read to choose one. The one membership read it makes is
    the environment pin (REQ-1596, amended 2026-12-15: the pin holds on a single-tenant deployment
    too)."""

    class _NoMembershipReads(_Pool):
        def acquire(self):
            pool = self

            class _Guarded(_Conn):
                async def execute_core(self, stmt):
                    source = stmt.get_final_froms()[0]
                    while isinstance(source, Join):
                        source = source.left
                    assert source.name != "user_org_memberships" or _selects_only_the_pin(stmt), (
                        "a single-tenant deployment looked up org memberships"
                    )
                    return await super().execute_core(stmt)

            return _Guarded(pool)

    db = _Pool(rows_by_table={"user_role_assignments": [{"role_id": "analyst", "domain_id": "*"}]})
    app = _make_app(
        assignments_source="provisa",
        db_pool=db,
        admin_pool=_NoMembershipReads(),
        multitenancy=False,
        default_org_id="root",
    )
    plain = TestClient(app).get("/test", headers=_auth("u1"))
    named = TestClient(app, base_url="http://acme.provisa.org").get(
        "/test", headers={**_auth("u1"), "x-org-provisa": "beta"}
    )
    assert plain.status_code == named.status_code == 200
    assert plain.json()["active_org_id"] == named.json()["active_org_id"] == "root"


# --- REQ-1266: a tenant's role ids are judged by the tenant's own definitions ---------------------


def test_a_tenant_role_is_judged_by_the_tenants_definition_not_the_deployments(monkeypatch):
    """The deployment org defines ``org_admin`` with cross_org; acme defines it as a data role. A
    member of acme acting as acme's org_admin keeps it: acme's definition decides, and the
    deployment's would have stripped it as a control-plane role."""
    from provisa.core.request_context import current_org

    deployment = {"org_admin": {"id": "org_admin", "capabilities": ["cross_org"]}}
    acme = {"org_admin": {"id": "org_admin", "capabilities": ["user_management"]}}
    monkeypatch.setattr(
        "provisa.auth.middleware._loaded_roles",
        lambda: acme if current_org.get() == "acme" else deployment,
    )
    monkeypatch.setattr("provisa.auth.middleware._platform_roles", lambda: deployment)

    async def _prod(*_a, **_k):
        return None

    monkeypatch.setattr("provisa.api.env_routing.resolve_selected_env", _prod)
    db = _Pool(
        rows_by_table={"user_role_assignments": [{"role_id": "org_admin", "domain_id": "*"}]}
    )
    admin = _Pool(rows_by_table={"user_org_memberships": [{"org_id": "acme"}]})
    app = _make_app(
        assignments_source="provisa",
        db_pool=db,
        admin_pool=admin,
        multitenancy=True,
        default_org_id="root",
    )
    resp = TestClient(app, base_url="http://cloud.provisa.dev").get(
        "/test", headers={**_auth("u1"), "x-org-provisa": "acme", "x-provisa-role": "org_admin"}
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["active_org_id"] == "acme"
    assert resp.json()["role"] == "org_admin"


def test_break_glass_naming_no_org_under_multitenancy_is_refused_by_name():
    """REQ-1935: break-glass names its org by its subdomain like everyone; with
    none it is refused, never placed in the deployment's own org."""
    import base64

    app = _make_app(
        multitenancy=True,
        default_org_id="root",
        superuser={"username": "breakglass", "password": "pw"},
        admin_pool=_Pool(),
    )
    basic = base64.b64encode(b"breakglass:pw").decode()
    resp = TestClient(app).get("/test", headers={"Authorization": f"Basic {basic}"})
    assert resp.status_code == 401
    assert resp.json()["code"] == "auth.org_selection_required"


def test_a_role_sets_meta_role_is_built_in_the_environment_the_request_names(monkeypatch):
    """A role set acts as its meta-role, built in the runtime the request is bound to: the
    environment it names (x-provisa-env), as _OrgRoutingMiddleware binds it. Built in the one the
    role read resolves without the header, it was missing where the request ran: a sandbox
    visitor's "Role: All" in pre-prod was refused "unknown role 'meta:analyst+sandbox'"."""
    built: list[tuple] = []
    runtimes: list[tuple] = []

    async def selected(_admin, _org, _identity, requested, _caps):
        return requested or "prod"

    async def runtime(org_id, env=None):
        runtimes.append((org_id, env))

    async def caps(_identity, _org, _claims=None):
        return set()

    def meta_role(acting_set, org_binding, qualifiers=()):
        built.append((tuple(sorted(acting_set)), org_binding))
        return "meta:" + "+".join(sorted(acting_set))

    monkeypatch.setattr("provisa.api.env_routing.resolve_selected_env", selected)
    monkeypatch.setattr("provisa.api.app.ensure_org_runtime", runtime, raising=False)
    monkeypatch.setattr("provisa.auth.middleware.org_env_capabilities", caps)
    monkeypatch.setattr(AuthMiddleware, "_meta_role", staticmethod(meta_role))
    db = _Pool(
        rows_by_table={
            "user_role_assignments": [
                {"role_id": "analyst", "domain_id": "*"},
                {"role_id": "developer", "domain_id": "*"},
            ]
        }
    )
    admin = _Pool(rows_by_table={"user_org_memberships": [{"org_id": "acme"}]})
    app = _make_app(assignments_source="provisa", db_pool=db, admin_pool=admin, multitenancy=True)
    resp = TestClient(app, base_url="http://cloud.provisa.dev").get(
        "/test",
        headers={
            **_auth_in("u1", "acme"),
            "x-provisa-env": "preprod",
            "X-Provisa-Role": "analyst,developer",
        },
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["role"] == "meta:analyst+developer"
    assert built == [(("analyst", "developer"), ("acme", "preprod"))]
    assert ("acme", "preprod") in runtimes


@pytest.mark.parametrize(
    ("refusal", "status", "code"),
    [
        ("EnvironmentSelectionError", 404, "env.unknown"),
        ("EnvironmentRightError", 403, "env.switch_forbidden"),
    ],
)
def test_an_environment_the_request_cannot_be_served_by_is_refused_before_any_role_is_built(
    monkeypatch, refusal, status, code
):
    """The environment a request names is resolved where its meta-role would be built, and a
    refusal there stands, by name, as _OrgRoutingMiddleware gives it: nothing is built elsewhere."""
    from provisa.api import env_routing

    built: list = []

    async def selected(_admin, _org, _identity, requested, _caps):
        if requested is not None:
            raise getattr(env_routing, refusal)(f"org 'acme' cannot serve {requested!r}")
        return "prod"

    async def caps(_identity, _org, _claims=None):
        return set()

    monkeypatch.setattr("provisa.api.env_routing.resolve_selected_env", selected)
    monkeypatch.setattr("provisa.auth.middleware.org_env_capabilities", caps)
    monkeypatch.setattr(
        AuthMiddleware, "_meta_role", staticmethod(lambda *a, **k: built.append(a) or "meta:x")
    )
    db = _Pool(
        rows_by_table={
            "user_role_assignments": [
                {"role_id": "analyst", "domain_id": "*"},
                {"role_id": "developer", "domain_id": "*"},
            ]
        }
    )
    admin = _Pool(rows_by_table={"user_org_memberships": [{"org_id": "acme"}]})
    app = _make_app(assignments_source="provisa", db_pool=db, admin_pool=admin, multitenancy=True)
    resp = TestClient(app, base_url="http://cloud.provisa.dev").get(
        "/test",
        headers={
            **_auth_in("u1", "acme"),
            "x-provisa-env": "gone",
            "X-Provisa-Role": "analyst,developer",
        },
    )
    assert resp.status_code == status, resp.text
    assert resp.json()["error"]["code"] == code
    assert "'gone'" in resp.json()["error"]["message"]
    assert built == []


@pytest.mark.parametrize(
    ("capabilities", "status"), [(["environment_switch"], 200), (["query_development"], 403)]
)
def test_the_right_to_a_named_environment_is_judged_by_the_roles_the_org_assigns(
    monkeypatch, capabilities, status
):
    """REQ-1573: a bearer token carries no roles; the member's rights come from their assignments
    in the org. The environment the request names is judged by those, once read: a member whose
    role carries environment_switch is served it, one whose role does not is refused by name, and
    nothing is built in it then."""
    from provisa.api import env_routing

    runtimes: list[tuple] = []

    async def selected(_admin, _org, _identity, requested, caps):
        if requested is not None and caps is not None and "environment_switch" not in caps:
            raise env_routing.EnvironmentRightError(
                f"being served by environment {requested!r} requires the 'environment_switch' "
                "capability"
            )
        return requested or "prod"

    async def runtime(org_id, env=None):
        runtimes.append((org_id, env))

    async def org_roles(_org):
        return {"member": {"id": "member", "capabilities": capabilities}}

    monkeypatch.setattr("provisa.api.env_routing.resolve_selected_env", selected)
    monkeypatch.setattr("provisa.api.app.ensure_org_runtime", runtime, raising=False)
    monkeypatch.setattr("provisa.auth.middleware._org_roles", org_roles)
    db = _Pool(rows_by_table={"user_role_assignments": [{"role_id": "member", "domain_id": "*"}]})
    admin = _Pool(rows_by_table={"user_org_memberships": [{"org_id": "acme"}]})
    app = _make_app(assignments_source="provisa", db_pool=db, admin_pool=admin, multitenancy=True)
    resp = TestClient(app, base_url="http://cloud.provisa.dev").get(
        "/test", headers={**_auth_in("u1", "acme"), "x-provisa-env": "qa"}
    )
    assert resp.status_code == status, resp.text
    if status == 403:
        assert resp.json()["error"]["code"] == "env.switch_forbidden"
        assert ("acme", "qa") not in runtimes
    else:
        assert ("acme", "qa") in runtimes


def _meta_built(monkeypatch) -> tuple[list[tuple], list[tuple]]:
    """Every meta-role built with the runtime it was built in, and every runtime made ready."""
    built: list[tuple] = []
    runtimes: list[tuple] = []

    async def selected(_admin, _org, _identity, requested, _caps):
        return requested or "prod"

    async def runtime(org_id, env=None):
        runtimes.append((org_id, env))

    async def caps(_identity, _org, _claims=None):
        return set()

    def meta_role(acting_set, org_binding, qualifiers=()):
        built.append((tuple(sorted(acting_set)), org_binding))
        return "meta:" + "+".join(sorted(acting_set))

    monkeypatch.setattr("provisa.api.env_routing.resolve_selected_env", selected)
    monkeypatch.setattr("provisa.api.app.ensure_org_runtime", runtime, raising=False)
    monkeypatch.setattr("provisa.auth.middleware.org_env_capabilities", caps)
    monkeypatch.setattr(AuthMiddleware, "_meta_role", staticmethod(meta_role))
    return built, runtimes


def test_an_unsecured_role_sets_meta_role_is_built_in_the_environment_the_request_names(
    monkeypatch,
):
    """The demo's "Role: All" in its synthetic environment (unsecured, the default org): the
    meta-role was built unbound, in prod's runtime, and the request -- bound to synthetic by
    _OrgRoutingMiddleware -- was refused "unknown role 'meta:...'"."""
    built, runtimes = _meta_built(monkeypatch)
    from provisa.core.request_context import current_env, current_org

    def ensure(_state, members, quals=()):
        # Unsecured, the set resolves through the transports' one resolver
        # (derived_roles.unsecured_acting_role), which builds where the request is bound.
        built.append((tuple(sorted(members)), (current_org.get(), current_env.get())))
        return "meta:" + "+".join(sorted(members))

    monkeypatch.setattr("provisa.security.meta_role.ensure_meta_role", ensure)
    app = FastAPI()
    app.add_middleware(AuthMiddleware, provider=None, default_org_id="default")

    @app.get("/test")
    async def _test(request: Request):
        return {"role": request.state.role}

    resp = TestClient(app).get(
        "/test",
        headers={"x-provisa-env": "synthetic", "X-Provisa-Role": "analyst,data_steward"},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["role"] == "meta:analyst+data_steward"
    assert built == [(("analyst", "data_steward"), ("default", "synthetic"))]
    assert ("default", "synthetic") in runtimes


def test_a_default_org_role_sets_meta_role_is_built_in_the_environment_the_request_names(
    monkeypatch,
):
    """A signed-in member of the default org acting as several roles in a named environment: the
    meta-role is built there, as a tenant org's is."""
    built, runtimes = _meta_built(monkeypatch)
    db = _Pool(
        rows_by_table={
            "user_role_assignments": [
                {"role_id": "analyst", "domain_id": "*"},
                {"role_id": "developer", "domain_id": "*"},
            ]
        }
    )
    app = _make_app(assignments_source="provisa", db_pool=db, default_org_id="default")
    resp = TestClient(app).get(
        "/test",
        headers={
            **_auth("u1"),
            "x-provisa-env": "synthetic",
            "X-Provisa-Role": "analyst,developer",
        },
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["role"] == "meta:analyst+developer"
    assert built == [(("analyst", "developer"), ("default", "synthetic"))]
    assert ("default", "synthetic") in runtimes


class _RecordedByEnvironment:
    """An org whose environments record another area for u1, and declare other derived roles."""

    auth_config = {"provider": "firebase", "assignments_source": "claims"}
    config = None

    @staticmethod
    def _env() -> str:
        from provisa.core.request_context import current_env

        return current_env.get() or "prod"

    @property
    def user_attributes(self) -> dict:
        return {"u1": {"area": {"prod": "north", "preprod": "south"}[self._env()]}}

    @property
    def settings_overrides(self) -> dict:
        declared = {"prod": [], "preprod": [{"attribute": "area", "description": "Area"}]}
        return {"derived_roles": declared[self._env()]}


@pytest.fixture
def environments(monkeypatch):
    """Requests of u1 for an org with a preprod environment, which a developer may be served."""
    from provisa.api import env_routing
    from provisa.auth.derived_roles import declared_derived_roles

    state = _RecordedByEnvironment()
    runtimes: list[tuple] = []

    async def selected(_admin, _org, identity, requested, caps):
        named = requested or identity.credential_env
        if named not in (None, "prod", "preprod"):
            raise env_routing.EnvironmentSelectionError(f"no environment named {named!r}")
        if requested == "preprod" and caps is not None and "query_development" not in caps:
            raise env_routing.EnvironmentRightError(f"cannot be served by {requested!r}")
        return named or "prod"

    async def runtime(org_id, env=None):
        runtimes.append((org_id, env))

    async def org_roles(_org):
        from provisa.auth import middleware

        return middleware._loaded_roles()

    monkeypatch.setattr("provisa.api.env_routing.resolve_selected_env", selected)
    monkeypatch.setattr("provisa.api.app.ensure_org_runtime", runtime, raising=False)
    monkeypatch.setattr("provisa.auth.middleware._org_roles", org_roles)
    monkeypatch.setattr(
        "provisa.auth.middleware._loaded_user_attributes",
        lambda user_id: dict(state.user_attributes[user_id]),
    )
    monkeypatch.setattr(
        "provisa.auth.middleware._loaded_derived_roles", lambda: declared_derived_roles(state)
    )

    def client(multitenancy: bool, role: str = "developer") -> TestClient:
        db = _Pool(rows_by_table={"user_role_assignments": [{"role_id": role, "domain_id": "*"}]})
        admin = _Pool(rows_by_table={"user_org_memberships": [{"org_id": "acme"}]})
        app = _make_app(
            assignments_source="provisa",
            db_pool=db,
            admin_pool=admin if multitenancy else None,
            multitenancy=multitenancy,
            default_org_id="root" if multitenancy else "acme",
        )

        @app.get("/held")
        async def _held(request: Request):
            from provisa.core.request_context import current_session_vars

            return {
                "area": current_session_vars.get()["area"],
                "derived": sorted(request.state.identity.derived_roles),
            }

        @app.get("/stream")
        async def _stream(request: Request):
            """The area a stream's reads compare, as it opens and after its owner check."""
            from provisa.core.request_context import current_session_vars, serving
            from provisa.subscriptions.owner import Owner, ReadsAs, ensure_held

            owner = Owner(request.state.identity, "acme", (role,))
            with serving("acme", request.headers.get("x-provisa-env", "prod")):
                reads = ReadsAs()
                areas = []
                for check in (False, True):
                    if check:
                        await ensure_held(state, owner, reads)
                    with reads.scope():
                        areas.append(current_session_vars.get()["area"])
            return areas

        return TestClient(app, base_url="http://cloud.provisa.dev")

    return client, runtimes, state


_deployment = pytest.mark.parametrize("multitenancy", [True, False], ids=["tenant", "single"])


@_deployment
@pytest.mark.parametrize(
    ("env", "area", "derived"),
    [
        (None, "north", []),
        ("prod", "north", []),
        ("preprod", "south", ["area", "area__south"]),
    ],
)
def test_a_request_compares_the_attributes_of_the_environment_it_names(
    environments, multitenancy, env, area, derived
):
    """REQ-1382, REQ-2057: what an environment records of a member, and the derived roles it
    declares, are its own answer, as on every wire protocol."""
    client, _runtimes, _state = environments
    named = {} if env is None else {"x-provisa-env": env}
    resp = client(multitenancy).get("/held", headers={**_auth_in("u1", "acme"), **named})
    assert resp.status_code == 200, resp.text
    assert resp.json() == {"area": area, "derived": derived}


@pytest.mark.parametrize("env", ["prod", "preprod"])
def test_a_credential_issued_into_an_environment_compares_that_environments_attributes(
    environments, monkeypatch, env
):
    client, _runtimes, _state = environments
    validate = _Provider.validate_token

    async def issued(self, token):
        identity = await validate(self, token)
        identity.credential_env = env
        return identity

    monkeypatch.setattr(_Provider, "validate_token", issued)
    resp = client(False).get("/held", headers=_auth("u1"))
    assert resp.json()["area"] == {"prod": "north", "preprod": "south"}[env]


@_deployment
@pytest.mark.parametrize(("env", "area"), [("prod", "north"), ("preprod", "south")])
def test_a_stream_keeps_the_attributes_of_the_environment_it_was_opened_in(
    environments, monkeypatch, multitenancy, env, area
):
    """As it opens, after its owner check, and as a new request there is given."""
    from provisa.subscriptions import owner as owner_mod
    from tests.unit.test_subscription_owner_bound import _Held

    client, _runtimes, _state = environments
    provider = _Provider()
    monkeypatch.setattr(owner_mod, "_provider", lambda _state: provider)
    monkeypatch.setattr(_Provider, "rereads", True)

    async def reread(_self, identity):
        return identity

    monkeypatch.setattr(_Provider, "reread", reread)
    monkeypatch.setattr("provisa.auth.bearer.auth_active", lambda *_args: True)
    monkeypatch.setattr("provisa.auth.held_assignments.held_assignments", _Held("developer"))
    asks = client(multitenancy)
    headers = {**_auth_in("u1", "acme"), "x-provisa-env": env}
    resp = asks.get("/stream", headers=headers)
    assert resp.status_code == 200, resp.text
    assert resp.json() == [area, area]
    assert asks.get("/held", headers=headers).json()["area"] == area


@_deployment
@pytest.mark.parametrize(
    ("env", "role", "status", "code"),
    [
        ("gone", "developer", 404, "env.unknown"),
        ("preprod", "analyst", 403, "env.switch_forbidden"),
    ],
)
def test_an_environment_that_does_not_serve_the_request_is_not_read(
    environments, multitenancy, env, role, status, code
):
    client, runtimes, _state = environments
    headers = {**_auth_in("u1", "acme"), "x-provisa-env": env}
    resp = client(multitenancy, role).get("/held", headers=headers)
    assert (resp.status_code, resp.json()["error"]["code"]) == (status, code)
    assert ("acme", env) not in runtimes


@pytest.fixture(autouse=True)
def _declared_org_base_domain(monkeypatch):
    """REQ-1276: a host names an org only under the deployment's declared base domain."""
    monkeypatch.setenv("VITE_ORG_BASE_DOMAIN", "provisa.org")


# --- a sign-in holding no role (REQ-120, REQ-802) --------------------------------------------------
#
# Where Provisa holds the assignments, a sign-in holding no role acts as none: it is refused by
# name (auth.no_role_held), as every wire sign-in refuses it, rather than acting as the default
# role nobody granted it. The platform-plane endpoints still serve it.


def _holds_nothing(multitenancy: bool, member_of: list[str]):
    db = _Pool(rows_by_table={"user_role_assignments": []})
    admin = _Pool(rows_by_table={"user_org_memberships": [{"org_id": o} for o in member_of]})
    return _make_app(
        assignments_source="provisa",
        db_pool=db,
        admin_pool=admin,
        multitenancy=multitenancy,
        default_org_id="root",
    )


def _refused_by_name(resp) -> None:
    assert resp.status_code == 403
    assert resp.json() == {
        "detail": "'u1' holds no role in this organization",
        "code": "auth.no_role_held",
        "params": {"user": "u1"},
    }


def test_a_single_tenant_sign_in_holding_no_role_is_refused_by_name():
    """It acted as the default role, analyst."""
    _refused_by_name(TestClient(_holds_nothing(False, [])).get("/test", headers=_auth("u1")))


def test_a_member_holding_no_role_in_its_org_is_refused_by_name():
    app = _holds_nothing(True, ["acme"])
    _refused_by_name(TestClient(app).get("/test", headers=_auth_in("u1", "acme")))


@pytest.mark.parametrize("multitenancy", [False, True])
def test_a_sign_in_holding_no_role_still_reaches_the_platform_plane(multitenancy):
    resp = TestClient(_holds_nothing(multitenancy, [])).get("/auth/me", headers=_auth("u1"))
    assert resp.status_code == 200
    assert resp.json()["roles"] == []


def test_a_sign_in_holding_a_default_assignment_acts_as_it():
    db = _Pool(rows_by_table={"user_role_assignments": []})
    app = _make_app(
        assignments_source="provisa",
        db_pool=db,
        admin_pool=_Pool(),
        default_org_id="root",
        default_assignments=[{"role_id": "developer", "domain_id": "*"}],
    )
    resp = TestClient(app).get("/test", headers=_auth("u1"))
    assert resp.status_code == 200
    assert resp.json()["role"] == "developer"


# --- REQ-1058 anonymous public access: the org comes from the Host subdomain ------


@pytest.fixture
def _org_base(monkeypatch):
    """The deployment addresses its orgs under provisa.org (REQ-1276)."""
    monkeypatch.setenv("VITE_ORG_BASE_DOMAIN", "provisa.org")


def _public_app(orgs: list[str]):
    """A multi-tenant app whose admin plane holds ``orgs``; no caller is a member of any."""
    admin = _Pool(
        rows_by_table={
            "orgs": [{"id": o} for o in orgs],
            "user_org_memberships": [{"org_id": "acme"}],
        }
    )
    db = _Pool(rows_by_table={"user_role_assignments": [{"role_id": "analyst", "domain_id": "*"}]})
    return _make_app(assignments_source="provisa", db_pool=db, admin_pool=admin, multitenancy=True)


def test_tokenless_request_on_an_org_host_is_bound_to_that_org_req1058(_org_base):
    from provisa.security.rights import PUBLIC_ROLE

    resp = TestClient(_public_app(["acme"]), base_url="http://acme.provisa.org").get("/test")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["active_org_id"] == "acme"
    assert body["role"] == PUBLIC_ROLE
    assert body["roles"] == [PUBLIC_ROLE]


def test_the_public_visitor_is_not_the_unsecured_dev_principal_req1058(_org_base):
    # "anonymous" is the unsecured dev principal every capability gate exempts; a visitor on a
    # secured deployment must never be mistaken for it.
    from provisa.audit.context import ANONYMOUS_USER

    resp = TestClient(_public_app(["acme"]), base_url="http://acme.provisa.org").get("/test")
    assert resp.status_code == 200, resp.text
    assert resp.json()["user_id"] != ANONYMOUS_USER


def test_tokenless_request_on_a_host_naming_no_org_stays_401_req1058(_org_base):
    resp = TestClient(_public_app(["acme"]), base_url="http://provisa.org").get("/test")
    assert resp.status_code == 401


def test_tokenless_request_on_a_host_naming_an_unknown_org_stays_401_req1058(_org_base):
    # The fake admin plane ignores the WHERE clause, so "no such org" is an empty registry.
    resp = TestClient(_public_app([]), base_url="http://ghost.provisa.org").get("/test")
    assert resp.status_code == 401


def test_tokenless_request_naming_its_org_by_header_stays_401_req1058(_org_base):
    # REQ-1058: the anonymous org comes from the Host subdomain only.
    resp = TestClient(_public_app(["acme"]), base_url="http://cloud.provisa.org").get(
        "/test", headers={"x-org-provisa": "acme"}
    )
    assert resp.status_code == 401


def test_invalid_credential_on_an_org_host_is_not_laundered_into_a_visitor_req1058(_org_base):
    resp = TestClient(_public_app(["acme"]), base_url="http://acme.provisa.org").get(
        "/test", headers={"Authorization": "Bearer not-a-token"}
    )
    assert resp.status_code == 401


def test_tokenless_request_on_the_platform_plane_stays_401_req1058(_org_base):
    resp = TestClient(_public_app(["acme"]), base_url="http://acme.provisa.org").get("/auth/me")
    assert resp.status_code == 401


def test_a_token_on_an_org_host_is_resolved_as_before_req1058(_org_base):
    resp = TestClient(_public_app(["acme"]), base_url="http://acme.provisa.org").get(
        "/test", headers=_auth("u1")
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["user_id"] == "u1"
    assert body["role"] == "analyst"
    assert body["active_org_id"] == "acme"


def test_a_caller_with_no_org_has_no_environments_roles_read(monkeypatch):
    """A sign-in that belongs to no org yet is bound to none: a per-org read is refused there."""

    def _unbound():
        raise AssertionError("an environment's roles were read with no org bound")

    monkeypatch.setattr("provisa.auth.middleware._loaded_roles", _unbound)
    db = _Pool(rows_by_table={"user_role_assignments": []})
    admin = _Pool(rows_by_table={"user_org_memberships": []})
    app = _make_app(assignments_source="provisa", db_pool=db, admin_pool=admin, multitenancy=True)
    resp = TestClient(app).get("/auth/me", headers=_auth("newbie"))
    assert resp.status_code == 200, resp.text
    assert resp.json()["active_org_id"] is None


@pytest.mark.parametrize(
    ("held", "named", "owns"),
    [
        (["analyst", "developer"], None, True),
        (["analyst", "developer"], "analyst,developer", True),
        (["analyst", "developer"], "analyst", False),
        (["analyst"], None, True),
        (["analyst"], "analyst", True),
        # The default org's administrator: the control-plane role is counted only when picked alone.
        (["platform_admin", "analyst"], None, True),
        (["platform_admin", "analyst"], "analyst", True),
        (["platform_admin", "analyst"], "platform_admin", False),
        # A role the org does not define is none of the roles acted as.
        (["analyst", "undefined"], "analyst", True),
    ],
)
def test_the_owner_of_an_environment_acting_as_one_role_has_that_role_alone(
    monkeypatch, held, named, owns
):
    """REQ-1528 (amended 2026-11-14): what owning the environment confers is added only when the
    request acts as every role held; acting as fewer, a check reads exactly those roles."""
    from types import SimpleNamespace

    from provisa.api.admin.capabilities import _resolved_capabilities

    _meta_built(monkeypatch)
    db = _Pool(
        rows_by_table={
            "user_role_assignments": [{"role_id": r, "domain_id": "*"} for r in held],
        }
    )
    app = _make_app(assignments_source="provisa", db_pool=db, default_org_id="default")
    roles = {"analyst": {"capabilities": ["usage"]}, "developer": {"capabilities": []}}

    @app.get("/rights")
    async def _rights(request: Request):
        # Settled where the environment is bound (env_routing.bind_owner_capabilities).
        request.state.identity.env_capabilities = frozenset({"create_view"})
        return sorted(_resolved_capabilities(request.state.identity, SimpleNamespace(roles=roles)))

    headers = {**_auth("u1"), **({} if named is None else {"X-Provisa-Role": named})}
    resp = TestClient(app).get("/rights", headers=headers)
    assert resp.status_code == 200, resp.text
    assert resp.json() == (["create_view", "usage"] if owns else ["usage"])
