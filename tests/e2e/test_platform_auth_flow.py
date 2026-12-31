# Copyright (c) 2026 Kenneth Stott
# Canary: 67675c68-136b-46da-878f-1af930493895
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""E2E: the multitenant auth plane over the full app against the live stack.

One app, auth ENFORCED (basic provider, HTTP Basic credentials against the real
``local_users`` control-plane table), multitenancy on, bootstrap claiming enabled.
The module walks the real deployment lifecycle in order; later classes depend on the
state earlier ones created (pytest runs them in file order):

- REQ-1290: platform-admin bootstrap is an explicit POST /auth/claim-bootstrap —
  authenticating alone never claims the slot; the first writer wins; a losing claim
  reads back the holder; no identity answers 401.
- REQ-1284: an org email-address rule gates invite redemption — matching email joins,
  mismatching email is refused with a stable code, no rule accepts any email.
- REQ-1295: X-Provisa-Role is honored only for a role the caller is actually ASSIGNED.
- REQ-1327: platform_admin is control-plane only — zero data-plane capability anywhere
  (no data surface, and no admin data route: its two platform rights stand in for no
  other right), no entry into an org without membership, and the audited
  grant_org_admin recovery operation.
- REQ-1293: the tenant plane is isolated by SCHEMA; admin resolvers apply no row-level
  org_id filter, so rows seeded into an org schema that carry org_id='root' stay
  visible to that org's admin, while another org's rows never appear.
"""

import asyncio
import base64
import copy
import os
import uuid

import bcrypt
import psycopg2
import pytest
import yaml
from httpx import ASGITransport, AsyncClient

pytestmark = [pytest.mark.e2e, pytest.mark.asyncio]

_PASSWORD = "e2e-pass"
_ORG2 = "acmeco"  # the self-created tenant org (REQ-1293)

# Seeded local accounts: username -> email. Emails drive the REQ-1284 rule checks.
_USERS = {
    "founder": "founder@acme.com",
    "alice": "alice@acme.com",
    "bob": "bob@rival.com",
    "carol": "carol@newco.com",
    "erin": "erin@rival.com",
    "dave": "dave@newco.com",
    "opsbot": "ops@acme.com",
}

# Cross-test state (tests run in file order and build on one another).
_ctx: dict = {}

# The data-plane capabilities the org_admin template role carries (schema.sql seed);
# platform_admin must hold NONE of them (REQ-1327).
_DATA_PLANE_CAPS = {
    "source_registration",
    "table_registration",
    "create_relationship",
    "create_view",
    "materialize_view",
    "approve_view",
    "approve_relationship",
    "access_config",
    "user_management",
    "masking_config",
    "column_grant",
    "view_governance",
    "query_development",
    "full_results",
    "write",
    "usage",
}


def _basic(username: str) -> dict[str, str]:
    raw = f"{username}:{_PASSWORD}".encode()
    return {"Authorization": "Basic " + base64.b64encode(raw).decode()}


def _in_org(username: str, org_id: str) -> dict[str, str]:
    """The same credentials on a tenant-plane request, which names its org (REQ-1235). This
    client's host names none, so the org rides in X-Org-Provisa, as it does from the UI on the
    control-plane host. Platform-plane routes (/auth, /admin/orgs) name no org."""
    return {**_basic(username), "X-Org-Provisa": org_id}


def _as_scheduler() -> dict[str, str]:
    """alice's request acting as ``scheduler``, the role that carries query_development and
    table_registration (TestScheduledTriggerRunsAsAHeldRole). Rights come from the roles a
    request acts as, the default role when it names none (REQ-2060), so a request using
    scheduler's rights names it. Every role alice holds still counts as held: a trigger or test
    call may run as analyst."""
    return {**_in_org("alice", _ctx["org1"]), "X-Provisa-Role": "scheduler"}


def _pg_conn():
    """Connect to the SAME Postgres the app's control planes use.

    Derived from PLATFORM_DATABASE_URL when set (the session conftest exports it for the
    isolated stack) so a port re-allocation can never point the test at a different
    server than the app."""
    url = os.environ.get("PLATFORM_DATABASE_URL")
    if url:
        from sqlalchemy.engine import make_url

        u = make_url(url)
        return psycopg2.connect(
            host=u.host or "localhost",
            port=u.port or 5432,
            dbname=u.database,
            user=u.username,
            password=u.password,
        )
    return psycopg2.connect(
        host=os.environ.get("PG_HOST", "localhost"),
        port=int(os.environ.get("PG_PORT", "5432")),
        dbname="provisa",
        user="provisa",
        password="provisa",
    )


def _admin_schema(cur) -> str:
    """The schema the app's platform plane created its registry tables in."""
    cur.execute(
        "SELECT table_schema FROM information_schema.tables WHERE table_name = 'local_users'"
    )
    rows = [r[0] for r in cur.fetchall()]
    assert rows, "platform plane did not create local_users — app startup is broken"
    return rows[0]


def _seed_users() -> dict[str, str]:
    """Insert the module's local accounts into the REAL platform plane; return user ids."""
    ids: dict[str, str] = {}
    pw_hash = bcrypt.hashpw(_PASSWORD.encode(), bcrypt.gensalt(rounds=4)).decode()
    with _pg_conn() as conn, conn.cursor() as cur:
        schema = _admin_schema(cur)
        # Idempotence against a rerun on a reused stack: this module owns these rows.
        cur.execute(f"DELETE FROM {schema}.local_users WHERE username = ANY(%s)", (list(_USERS),))
        cur.execute(f"DELETE FROM {schema}.superadmin_bootstrap")
        cur.execute(f"DELETE FROM {schema}.orgs WHERE id = %s", (_ORG2,))
        cur.execute(f"DROP SCHEMA IF EXISTS org_{_ORG2} CASCADE")
        for username, email in _USERS.items():
            uid = str(uuid.uuid4())
            ids[username] = uid
            cur.execute(
                f"INSERT INTO {schema}.local_users"
                " (id, username, password_hash, email, display_name, roles, attributes, is_active)"
                " VALUES (%s, %s, %s, %s, %s, '[]', '{}', TRUE)",
                (uid, username, pw_hash, email, username),
            )
    return ids


@pytest.fixture(scope="module")
async def client(tmp_path_factory):
    """The full app with auth enforced: basic provider + bootstrap claiming + multitenancy."""
    os.environ.setdefault("PG_PASSWORD", "provisa")

    base_cfg_path = os.environ["PROVISA_CONFIG"]
    with open(base_cfg_path) as f:
        cfg = yaml.safe_load(f)
    cfg = copy.deepcopy(cfg)
    cfg["multitenancy"] = True
    cfg["auth"] = {
        "provider": "basic",
        "assignments_source": "provisa",
        "bootstrap_superadmin": True,
    }
    cfg_path = tmp_path_factory.mktemp("auth-cfg") / "provisa-auth-e2e.yaml"
    cfg_path.write_text(yaml.safe_dump(cfg, sort_keys=False))

    prev_config = os.environ["PROVISA_CONFIG"]
    os.environ["PROVISA_CONFIG"] = str(cfg_path)
    try:
        from provisa.api.app import create_app

        app = create_app()
        async with app.router.lifespan_context(app):
            _ctx["user_ids"] = _seed_users()
            transport = ASGITransport(app=app)
            async with AsyncClient(transport=transport, base_url="http://test") as c:
                yield c
    finally:
        os.environ["PROVISA_CONFIG"] = prev_config
        _ctx.clear()


class TestBootstrapClaimIsExplicit:
    """REQ-1290: claiming the sole platform-admin slot is an explicit POST, never a side
    effect of authentication."""

    async def test_unauthenticated_claim_is_401(self, client):
        resp = await client.post("/auth/claim-bootstrap")
        assert resp.status_code == 401, resp.text

    async def test_authenticating_does_not_claim(self, client):
        before = await client.get("/auth/bootstrap-status")
        assert before.status_code == 200
        assert before.json() == {"unclaimed": True}

        # A fully authenticated request — the middleware validates founder's credential.
        me = await client.get("/auth/me", headers=_basic("founder"))
        assert me.status_code == 200, me.text
        assert me.json()["user_id"] == _ctx["user_ids"]["founder"]

        # The slot must STILL be unclaimed: authentication alone never claims it.
        after = await client.get("/auth/bootstrap-status")
        assert after.json() == {"unclaimed": True}

    async def test_explicit_claim_wins_and_seats_claimant(self, client):
        resp = await client.post("/auth/claim-bootstrap", headers=_basic("founder"))
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["claimed"] is True
        assert body["claimed_by"] == _ctx["user_ids"]["founder"]
        assert body["org_id"]
        _ctx["org1"] = body["org_id"]

        status = await client.get("/auth/bootstrap-status")
        assert status.json() == {"unclaimed": False}

    async def test_losing_claim_reads_back_holder(self, client):
        resp = await client.post("/auth/claim-bootstrap", headers=_basic("alice"))
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["claimed"] is False
        assert body["claimed_by"] == _ctx["user_ids"]["founder"]
        # The loser is granted nothing.
        me = await client.get("/auth/me", headers=_basic("alice"))
        assert me.json()["assignments"] == []


class TestOrgEmailRuleOnRedemption:
    """REQ-1572: the org's email-address rule does not gate invite redemption.

    The rule decides who may join on their own initiative. An invitation is an admin naming a
    person — that decision already made, single-use and expiring — so it admits an address the
    rule would refuse.
    """

    async def _invite(self, client) -> str:
        resp = await client.post(
            "/admin/invites/",
            json={"org_id": _ctx["org1"], "role_id": "sales_analytics_analyst"},
            # REQ-1235: /admin/invites is the org's own (tenant plane), so the request names it.
            headers=_in_org("founder", _ctx["org1"]),
        )
        assert resp.status_code == 200, resp.text
        return resp.json()["token"]

    async def test_matching_email_joins(self, client):
        rule = await client.patch(
            f"/admin/orgs/{_ctx['org1']}/settings",
            json={"email_rule": "@acme\\.com$"},
            # REQ-1327: join settings are the org admin's, never the platform's, so the request
            # names the org the founder administers.
            headers=_in_org("founder", _ctx["org1"]),
        )
        assert rule.status_code == 200, rule.text
        assert rule.json()["email_rule"] == "@acme\\.com$"

        token = await self._invite(client)
        resp = await client.post(
            "/auth/redeem-invite", json={"token": token}, headers=_basic("alice")
        )
        assert resp.status_code == 200, resp.text
        assert resp.json() == {
            "user_id": _ctx["user_ids"]["alice"],
            "org_id": _ctx["org1"],
            "role_id": "sales_analytics_analyst",
        }

    async def test_the_rule_reads_back_for_the_admin_who_set_it(self, client):
        """REQ-1569: a rule that decides who joins has to be readable by its owner, or nobody can
        audit or correct what the org is actually admitting."""
        # REQ-1235: an org's settings are its data; org_admin authority is the org the request
        # names, so the reader names it.
        read = await client.get(
            f"/admin/orgs/{_ctx['org1']}/settings", headers=_in_org("founder", _ctx["org1"])
        )
        assert read.status_code == 200, read.text
        assert read.json() == {
            "id": _ctx["org1"],
            "email_rule": "@acme\\.com$",
            "auto_join": False,
            "auto_join_role": None,
            # REQ-1250: the org's join policy reads back with its other settings; an org is
            # invite_only (False) until an admin opens it to requests.
            "open_to_requests": False,
        }

    async def test_an_address_the_rule_would_refuse_joins_by_invitation(self, client):
        """bob@rival.com cannot satisfy `@acme.com$`, and is invited anyway — the contractor or
        auditor case. The invitation is the admission decision, so he joins."""
        token = await self._invite(client)
        resp = await client.post(
            "/auth/redeem-invite", json={"token": token}, headers=_basic("bob")
        )
        assert resp.status_code == 200, resp.text
        assert resp.json() == {
            "user_id": _ctx["user_ids"]["bob"],
            "org_id": _ctx["org1"],
            "role_id": "sales_analytics_analyst",
        }
        me = await client.get("/auth/me", headers=_basic("bob"))
        assert _ctx["org1"] in [m["org_id"] for m in me.json()["org_memberships"]]

    async def test_no_rule_accepts_any_email(self, client):
        cleared = await client.patch(
            f"/admin/orgs/{_ctx['org1']}/settings",
            json={"email_rule": None},
            headers=_in_org("founder", _ctx["org1"]),  # REQ-1327: the org admin's act
        )
        assert cleared.status_code == 200, cleared.text
        assert cleared.json()["email_rule"] is None

        token = await self._invite(client)
        resp = await client.post(
            "/auth/redeem-invite",
            json={"token": token},
            headers=_basic("erin"),
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["user_id"] == _ctx["user_ids"]["erin"]

    async def test_an_admin_cannot_redeem_an_invite_they_issued(self, client):
        # REQ-1308: the self-role-change guard on /admin/users must not be circumvented by issuing
        # an invite and redeeming it yourself. founder (org_admin, with user_management) issues the
        # invite; founder redeeming it would self-grant the role with no second principal. Refused.
        token = await self._invite(client)  # issued BY founder
        resp = await client.post(
            "/auth/redeem-invite", json={"token": token}, headers=_basic("founder")
        )
        assert resp.status_code == 403, resp.text
        assert resp.json()["code"] == "auth.self_invite_redemption"


class TestOnlyAssignedRoleRidesHeader:
    """REQ-1295: with auth enforced, X-Provisa-Role is honored only for an ASSIGNED role."""

    async def test_assigned_role_is_honored(self, client):
        resp = await client.post(
            "/data/graphql",
            json={"query": "{ sa__customers { id name } }"},
            headers={**_in_org("alice", _ctx["org1"]), "X-Provisa-Role": "sales_analytics_analyst"},
        )
        assert resp.status_code == 200, resp.text
        rows = resp.json()["data"]["sa__customers"]
        assert len(rows) > 0

    async def test_unassigned_role_is_403(self, client):
        # org_admin EXISTS but alice is not assigned it — the server must refuse to act as it.
        resp = await client.post(
            "/data/graphql",
            json={"query": "{ sa__customers { id name } }"},
            headers={**_in_org("alice", _ctx["org1"]), "X-Provisa-Role": "org_admin"},
        )
        assert resp.status_code == 403, resp.text
        assert "is not assigned to this user" in resp.json()["detail"]

    async def test_a_role_named_in_the_path_follows_the_same_rule(self, client):
        # REQ-273: a route that addresses a role by id in the URL is the same act as naming it in
        # the header. alice holds analyst and not org_admin.
        own = await client.get(
            "/data/proto/sales_analytics_analyst", headers=_in_org("alice", _ctx["org1"])
        )
        assert own.status_code == 200, own.text
        assert "proto3" in own.text

        for path in (
            "/data/proto/org_admin",
            "/data/proto/org_admin?domains=sales-analytics",
            "/data/grpc-commands/org_admin",
        ):
            resp = await client.get(path, headers=_in_org("alice", _ctx["org1"]))
            assert resp.status_code == 403, f"{path}: {resp.status_code} {resp.text}"
            assert resp.json()["detail"] == "Role 'org_admin' is not assigned to this user"

        ran = await client.post(
            "/data/grpc-command/org_admin",
            json={"name": "anything", "args_json": "{}"},
            headers=_in_org("alice", _ctx["org1"]),
        )
        assert ran.status_code == 403, ran.text
        assert ran.json()["detail"] == "Role 'org_admin' is not assigned to this user"

        # The holder of the role is served.
        held = await client.get("/data/proto/org_admin", headers=_in_org("founder", _ctx["org1"]))
        assert held.status_code == 200, held.text


class TestScheduledTriggerRunsAsAHeldRole:
    """REQ-1003: a scheduled SQL trigger runs as its role on every firing, so it is saved only by
    a caller who holds that role (or holds cross_org). alice holds analyst and is given a role
    carrying query_development, the right that schedules triggers (REQ-1327), and table_registration, the right
    that test-calls a command (the next class); she does not hold org_admin."""

    _SQL = "INSERT INTO audit.d SELECT '{{YYYY-MM-DD}}'"

    async def _create(self, client, task_id: str, role: str):
        query = (
            "mutation($id: String!, $sql: String!, $role: String!) { createScheduledTask("
            'id: $id, name: $id, cron: "0 2 * * *", kind: "sql", sql: $sql, role: $role) '
            "{ success message } }"
        )
        return await client.post(
            "/admin/graphql",
            json={"query": query, "variables": {"id": task_id, "sql": self._SQL, "role": role}},
            headers=_as_scheduler(),
        )

    async def _task_ids(self, client) -> set[str]:
        resp = await client.post(
            "/admin/graphql",
            json={"query": "{ scheduledTasks { id } }"},
            headers=_in_org("founder", _ctx["org1"]),
        )
        assert resp.status_code == 200 and not resp.json().get("errors"), resp.text
        return {t["id"] for t in resp.json()["data"]["scheduledTasks"]}

    async def test_alice_is_given_the_scheduling_and_test_call_rights(self, client):
        org1, ids = _ctx["org1"], _ctx["user_ids"]
        # Defined over REST: the rights it carries are live as soon as it is made.
        made = await client.post(
            "/admin/roles/",
            json={
                "id": "scheduler",
                "description": "Test role.",
                "capabilities": ["query_development", "table_registration"],
                "domain_access": ["*"],
            },
            headers=_in_org("founder", org1),
        )
        assert made.status_code == 200, made.text
        assign = await client.post(
            f"/admin/users/{ids['alice']}/assignments",
            json={"role_id": "scheduler", "domain_id": "*"},
            headers=_in_org("founder", org1),
        )
        assert assign.status_code == 200, assign.text

    async def test_a_role_created_over_rest_grants_at_once(self, client):
        # A REST-created role's right is honoured on the next request, with no other change in
        # between to rebuild the runtime's roles. A webhook trigger needs only query_development, so
        # its refusal for a webhook that does not exist says the right was granted.
        query = (
            'mutation { createScheduledTask(id: "rest-grant", name: "rest-grant", '
            'cron: "0 2 * * *", kind: "webhook", webhookName: "no-such-webhook") '
            "{ success code } }"
        )
        resp = await client.post("/admin/graphql", json={"query": query}, headers=_as_scheduler())
        assert resp.status_code == 200, resp.text
        assert not resp.json().get("errors"), resp.text
        assert resp.json()["data"]["createScheduledTask"]["code"] == "schema.webhook_not_found"

    async def test_a_trigger_cannot_run_as_a_role_its_creator_does_not_hold(self, client):
        resp = await self._create(client, "as-org-admin", "org_admin")
        assert resp.status_code == 200, resp.text
        errors = resp.json().get("errors") or []
        assert errors and "Role 'org_admin' is not assigned to this user" in errors[0]["message"]
        assert "as-org-admin" not in await self._task_ids(client)

    async def test_a_trigger_runs_as_a_role_its_creator_holds(self, client):
        resp = await self._create(client, "as-analyst", "sales_analytics_analyst")
        assert resp.status_code == 200, resp.text
        assert not resp.json().get("errors"), resp.text
        assert resp.json()["data"]["createScheduledTask"]["success"] is True, resp.text
        assert "as-analyst" in await self._task_ids(client)

        removed = await client.post(
            "/admin/graphql",
            json={"query": 'mutation { deleteScheduledTask(taskId: "as-analyst") { success } }'},
            headers=_in_org("founder", _ctx["org1"]),
        )
        assert removed.json()["data"]["deleteScheduledTask"]["success"] is True, removed.text


class TestActionTestCallIsGoverned:
    """REQ-004, REQ-273: the admin test call of a command names a role, the role is one the
    caller holds (or the caller holds access_config), and the call is the governed one: the
    command admission decides. alice holds analyst and table_registration (the class above);
    enrich_orders (sample config) is assigned to org_admin only."""

    async def _test(self, client, monkeypatch, role_id):
        monkeypatch.setenv("PROVISA_ENABLE_TEST_ENDPOINTS", "true")
        body = {"actionType": "function", "name": "enrich_orders", "role_id": role_id}
        return await client.post("/admin/actions/test", json=body, headers=_as_scheduler())

    async def test_a_test_call_names_its_role(self, client, monkeypatch):
        resp = await self._test(client, monkeypatch, None)
        assert resp.status_code == 422, resp.text
        assert resp.json()["code"] == "actions.test_role_required", resp.text

    async def test_a_test_call_runs_only_as_a_role_the_caller_holds(self, client, monkeypatch):
        resp = await self._test(client, monkeypatch, "org_admin")
        assert resp.status_code == 403, resp.text
        assert resp.json()["detail"] == "Role 'org_admin' is not assigned to this user"

    async def test_a_held_role_is_held_to_the_command_admission(self, client, monkeypatch):
        # analyst is alice's own role, and enrich_orders is not assigned to it: the same answer
        # as a command never registered, and nothing runs.
        resp = await self._test(client, monkeypatch, "sales_analytics_analyst")
        assert resp.status_code == 404, resp.text
        assert resp.json()["code"] == "functions.unknown_command", resp.text


class TestPlatformAdminHasZeroDataPlane:
    """REQ-1327: platform_admin is a purely control-plane role — no data surface anywhere,
    and no right it holds passes a data-plane capability check."""

    async def test_grant_platform_admin_only(self, client):
        org1, ids = _ctx["org1"], _ctx["user_ids"]
        # opsbot belongs to no org: the org's administrator does not add them by id (REQ-1305).
        member = await client.post(
            f"/admin/orgs/{org1}/members",
            json={"user_id": ids["opsbot"]},
            headers=_in_org("founder", org1),
        )
        assert member.status_code == 403, member.text
        assert member.json()["code"] == "orgs.member_by_invitation"
        # REQ-1298: an invitation into the deployment's own org confers platform_admin.
        invited = await client.post(
            "/admin/invites/",
            json={"org_id": org1, "role_id": "platform_admin"},
            # Conferring a platform right is the platform administrator's act, and a held
            # control-plane role acts only when the request names it (REQ-2060); inviting is the
            # org administrator's.
            headers={**_in_org("founder", org1), "X-Provisa-Role": "platform_admin,org_admin"},
        )
        assert invited.status_code == 200, invited.text
        joined = await client.post(
            "/auth/redeem-invite", json={"token": invited.json()["token"]}, headers=_basic("opsbot")
        )
        assert joined.status_code == 200, joined.text
        assert joined.json()["role_id"] == "platform_admin"

    async def test_role_carries_no_data_capability(self, client):
        resp = await client.get("/admin/roles/", headers=_in_org("founder", _ctx["org1"]))
        assert resp.status_code == 200, resp.text
        roles = {r["id"]: r for r in resp.json()}
        caps = set(roles["platform_admin"]["capabilities"])
        # Exactly the two platform rights: no data capability, and nothing standing in for one.
        assert caps == {"platform_settings", "cross_org"}, caps
        # ...and no domain scope, which is data-plane scope.
        assert roles["platform_admin"]["domain_access"] == [], roles["platform_admin"]
        assert not caps & _DATA_PLANE_CAPS, f"platform_admin holds data caps: {caps}"
        for role_id, role in roles.items():
            assert not {"admin", "superadmin"} & set(role["capabilities"]), role_id

    async def test_control_plane_works_but_data_surfaces_refuse(self, client):
        # Control plane: the org registry answers a platform_admin.
        orgs = await client.get("/admin/orgs/", headers=_basic("opsbot"))
        assert orgs.status_code == 200, orgs.text
        assert any(o["id"] == _ctx["org1"] for o in orgs.json())

        # Data plane, GraphQL: refused outright — no schema exists for the role.
        gql = await client.post(
            "/data/graphql",
            json={"query": "{ sa__customers { id } }"},
            headers=_in_org("opsbot", _ctx["org1"]),
        )
        assert gql.status_code == 400, gql.text
        body = gql.json()
        assert body["code"] == "data.no_schema_available_for_role"
        assert body["params"] == {"role_id": "platform_admin"}

        # Data plane, JSON:API: the same refusal.
        japi = await client.get(
            "/data/jsonapi/sales-analytics/customers",
            headers={**_in_org("opsbot", _ctx["org1"]), "Accept": "application/vnd.api+json"},
        )
        assert japi.status_code == 400, japi.text
        assert "No schema available" in japi.text

    async def test_admin_data_routes_refuse_the_platform_admin(self, client):
        # The admin surface authorizes on the union of the caller's rights rather than on an
        # acting role's schema, so it is where a right standing in for another would show.
        # opsbot holds platform_admin and nothing else.
        ops = _in_org("opsbot", _ctx["org1"])

        read = await client.post(
            "/admin/graphql", json={"query": "{ rlsRules { __typename } }"}, headers=ops
        )
        assert read.status_code == 200, read.text
        errors = read.json().get("errors") or []
        assert errors and "access_config" in errors[0]["message"], read.text

        write = await client.post(
            "/admin/graphql",
            json={
                "query": 'mutation { createDomain(input: {id: "opsbotdomain", '
                'description: "must not exist"}) { success message } }'
            },
            headers=ops,
        )
        assert write.status_code == 200, write.text
        errors = write.json().get("errors") or []
        assert errors and "org_settings" in errors[0]["message"], write.text

        for method, path, body in (
            ("GET", "/admin/users/", None),
            (
                "POST",
                "/admin/roles/",
                {
                    "description": "Test role.",
                    "id": "opsrole",
                    "capabilities": [],
                    "domain_access": [],
                },
            ),
            ("GET", "/admin/audit/queries/1/text", None),
        ):
            resp = await client.request(method, path, json=body, headers=ops)
            assert resp.status_code == 403, f"{method} {path}: {resp.status_code} {resp.text}"
            assert resp.json()["code"] == "auth.missing_capability", resp.text

        # Nothing was written by the refused calls.
        seen = await client.post(
            "/admin/graphql",
            json={"query": "{ domains { id } }"},
            headers=_in_org("founder", _ctx["org1"]),
        )
        assert "opsbotdomain" not in {d["id"] for d in seen.json()["data"]["domains"]}
        listed = await client.get("/admin/roles/", headers=_in_org("founder", _ctx["org1"]))
        assert "opsrole" not in {r["id"] for r in listed.json()}

    async def test_the_bootstrap_administrator_keeps_both_planes(self, client):
        # founder holds platform_admin AND org_admin (the claim seats both): the same calls pass,
        # each on the org_admin right it names, and the control plane still answers when the
        # request names platform_admin (REQ-2060: a held control-plane role acts only when named).
        founder = _in_org("founder", _ctx["org1"])

        read = await client.post(
            "/admin/graphql", json={"query": "{ rlsRules { __typename } }"}, headers=founder
        )
        assert read.status_code == 200, read.text
        assert not read.json().get("errors"), read.text

        users = await client.get("/admin/users/", headers=founder)
        assert users.status_code == 200, users.text

        # Past the gate: the statement does not exist, which is a 404 and not a refusal.
        text = await client.get("/admin/audit/queries/999999999/text", headers=founder)
        assert text.status_code == 404, text.text

        orgs = await client.get(
            "/admin/orgs/", headers={**_basic("founder"), "X-Provisa-Role": "platform_admin"}
        )
        assert orgs.status_code == 200, orgs.text

    async def test_a_role_definition_is_held_to_the_capability_vocabulary(self, client):
        # The retired wildcard strings are not capabilities, so no role can be defined with them —
        # by anyone, the holder of both planes included.
        founder = _in_org("founder", _ctx["org1"])
        unknown = await client.post(
            "/admin/roles/",
            json={
                "description": "Test role.",
                "id": "wild",
                "capabilities": ["admin"],
                "domain_access": ["*"],
            },
            headers=founder,
        )
        assert unknown.status_code == 422, unknown.text
        assert unknown.json()["code"] == "roles.unknown_capability"
        listed = await client.get("/admin/roles/", headers=founder)
        assert "wild" not in {r["id"] for r in listed.json()}


class TestSchemaIsolatedTenantPlane:
    """REQ-1293 (+ the REQ-1327 membership gate and audited recovery grant, which need a
    second org): the tenant plane is isolated by schema; admin resolvers apply no
    row-level org_id filter."""

    async def test_self_service_org_provisions_ready(self, client):
        created = await client.post(
            "/admin/orgs/",
            json={"id": _ORG2, "name": "Acme Co", "include_demo": False},
            headers=_basic("carol"),
        )
        assert created.status_code == 200, created.text
        assert created.json()["provisioning_state"] == "provisioning"

        deadline = asyncio.get_event_loop().time() + 300
        while True:
            status = await client.get(f"/admin/orgs/{_ORG2}/status", headers=_basic("carol"))
            assert status.status_code == 200, status.text
            record = status.json()
            if record["provisioning_state"] != "provisioning":
                break
            assert asyncio.get_event_loop().time() < deadline, "org never left provisioning"
            await asyncio.sleep(1)
        assert record["provisioning_state"] == "ready", record

    async def test_seeded_rows_with_foreign_org_id_stay_visible(self, client):
        # The org schema's seeded domains carry no org_id of their own; stamp them with
        # 'root' — the exact historical seed state REQ-1293 exists for — and the admin
        # resolver must STILL return them: the schema is the boundary, not the column.
        with _pg_conn() as conn, conn.cursor() as cur:
            cur.execute(f"SELECT id, org_id FROM org_{_ORG2}.domains WHERE id <> ''")
            seeded = dict(cur.fetchall())
            assert "meta" in seeded and "ops" in seeded, seeded
            cur.execute(f"UPDATE org_{_ORG2}.domains SET org_id = 'root'")

        resp = await client.post(
            "/admin/graphql",
            json={"query": "{ domains { id } }"},
            headers=_in_org("carol", _ORG2),
        )
        assert resp.status_code == 200, resp.text
        payload = resp.json()
        assert not payload.get("errors"), payload
        ids = {d["id"] for d in payload["data"]["domains"]}
        assert {"meta", "ops"} <= ids, f"seeded domains vanished behind a row filter: {ids}"

    async def test_isolation_is_the_schema_not_a_row_filter(self, client):
        # A domain created in carol's org must never surface in the default org.
        created = await client.post(
            "/admin/graphql",
            json={
                "query": 'mutation { createDomain(input: {id: "acmeprivate", '
                'description: "Acme-only"}) { success message } }'
            },
            headers=_in_org("carol", _ORG2),
        )
        assert created.status_code == 200, created.text
        result = created.json()["data"]["createDomain"]
        assert result["success"] is True, result

        mine = await client.post(
            "/admin/graphql",
            json={"query": "{ domains { id } }"},
            headers=_in_org("carol", _ORG2),
        )
        assert "acmeprivate" in {d["id"] for d in mine.json()["data"]["domains"]}

        theirs = await client.post(
            "/admin/graphql",
            json={"query": "{ domains { id } }"},
            headers=_in_org("founder", _ctx["org1"]),
        )
        assert theirs.status_code == 200, theirs.text
        founder_ids = {d["id"] for d in theirs.json()["data"]["domains"]}
        assert "acmeprivate" not in founder_ids

    async def test_platform_admin_cannot_enter_org_without_membership(self, client):
        # REQ-1327: membership is the only way into an org — no platform-admin escape. The org is
        # named the way this deployment names one: it declares no base domain, so no host names an
        # org (REQ-1276, amended 2026-11-05) and the org rides in X-Org-Provisa.
        resp = await client.post(
            "/admin/graphql",
            json={"query": "{ domains { id } }"},
            headers=_in_org("opsbot", _ORG2),
        )
        assert resp.status_code == 403, resp.text
        assert f"Not a member of org '{_ORG2}'" in resp.json()["detail"]

    async def test_recovery_runs_through_audited_grant(self, client):
        # REQ-1327: the audited grant_org_admin operation is the named recovery path.
        org2, ids = _ORG2, _ctx["user_ids"]
        # dave belongs to no org, so the org's own administrator cannot; the platform's can.
        own = await client.post(
            f"/admin/orgs/{org2}/admins/{ids['dave']}", headers=_in_org("carol", org2)
        )
        assert own.status_code == 403, own.text
        assert own.json()["code"] == "orgs.member_by_invitation"

        granted = await client.post(
            f"/admin/orgs/{org2}/admins/{ids['dave']}", headers=_basic("opsbot")
        )
        assert granted.status_code == 200, granted.text
        assert granted.json()["role_id"] == "org_admin"

        # The intervention is written into THAT org's audit trail.
        with _pg_conn() as conn, conn.cursor() as cur:
            cur.execute(
                f"SELECT actor_id, subject_id FROM org_{org2}.admin_audit_log"
                " WHERE action = 'grant_org_admin'"
            )
            rows = cur.fetchall()
        assert (ids["opsbot"], ids["dave"]) in rows

        # And it is revocable through the same operation.
        revoked = await client.delete(
            f"/admin/orgs/{org2}/admins/{ids['dave']}", headers=_basic("opsbot")
        )
        assert revoked.status_code == 200, revoked.text
