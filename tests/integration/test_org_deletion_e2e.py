# Copyright (c) 2026 Kenneth Stott
# Canary: f62f235e-97e5-46c0-b6a0-7cbe6a6358e4
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1300: deleting an organization, through a started server's HTTP API.

A person creates an org (its tenant schema is provisioned), adds a member and issues an invitation.
The platform_admin deletes it with the typed confirmation. Afterwards the org's schemas are gone
from the database, its membership and invitation rows and its registry row are gone from the
control plane, and a request naming the org -- from the member who could act in it a moment ago,
and from the platform_admin -- resolves to no org: the runtime the server held for it is evicted,
and nothing those requests do builds the org back.

Lands on the TEST instance only: one real server over a database the harness creates."""

# Requirements: REQ-1300

from __future__ import annotations

import time

import pytest
import sqlalchemy as sa

from tests.integration import tenancy_e2e_support as tenancy

pytestmark = [pytest.mark.integration]

_ORG = "doomedco"


@pytest.fixture(scope="module")
def server():
    boot = tenancy.boot_server()
    try:
        yield boot
    finally:
        boot.cleanup()


@pytest.fixture(scope="module")
def database(server):
    engine = sa.create_engine(server.url, pool_pre_ping=True)
    try:
        yield engine
    finally:
        engine.dispose()


def _ready(server, token: str, org_id: str) -> None:
    deadline = time.monotonic() + 300
    while True:
        status, record = tenancy.call(server, "GET", f"/admin/orgs/{org_id}/status", token=token)
        assert status == 200, tenancy.said(server, "org status", status, record)
        if record["provisioning_state"] != "provisioning":
            break
        assert time.monotonic() < deadline, tenancy.said(server, "never ready", status, record)
        time.sleep(1)
    assert record["provisioning_state"] == "ready", tenancy.said(server, "org", status, record)


def _org_schemas(database) -> list[str]:
    """Every schema of the org: its model (org_<id>) and each store beside it (org_<id>_...)."""
    with database.connect() as conn:
        rows = conn.execute(
            sa.text(
                "SELECT nspname FROM pg_namespace "
                "WHERE nspname = :base OR nspname LIKE :stores ORDER BY nspname"
            ),
            {"base": f"org_{_ORG}", "stores": f"org\\_{_ORG}\\_%"},
        ).fetchall()
    return [r[0] for r in rows]


def _admin_schema(database) -> str:
    """The platform control plane's schema: the one holding the org registry's base tables."""
    with database.connect() as conn:
        rows = conn.execute(
            sa.text(
                "SELECT table_schema FROM information_schema.tables "
                "WHERE table_name = 'org_invites' AND table_type = 'BASE TABLE'"
            )
        ).fetchall()
    assert len(rows) == 1, rows
    return rows[0][0]


def _count(database, schema: str, table: str) -> int:
    with database.connect() as conn:
        return conn.execute(
            sa.text(
                f'SELECT count(*) FROM "{schema}".{table} WHERE '
                + ("id" if table == "orgs" else "org_id")
                + " = :org"
            ),
            {"org": _ORG},
        ).scalar_one()


def test_the_platform_admin_deletes_an_org_and_nothing_of_it_remains(server, database):
    operator = tenancy.operator_token(server)
    tenancy.register(server, operator, "founder", "founder@hq.test")
    tenancy.register(server, operator, "carol", "carol@doomed.test")
    tenancy.register(server, operator, "dave", "dave@doomed.test")
    founder = tenancy.sign_in(server, "founder")
    tenancy.claim_platform_admin(server, founder)

    # Carol creates the org and is its org_admin; it is provisioned with a tenant schema.
    carol = tenancy.sign_in(server, "carol")
    status, created = tenancy.call(
        server,
        "POST",
        "/admin/orgs/",
        token=carol,
        body={"id": _ORG, "name": "Doomed Co", "include_demo": False},
    )
    assert status == 200, tenancy.said(server, "create the org", status, created)
    _ready(server, carol, _ORG)

    # A member, who joined by invitation, and an outstanding invitation.
    status, invited = tenancy.call(
        server,
        "POST",
        "/admin/invites/",
        token=carol,
        org=_ORG,
        body={"org_id": _ORG, "role_id": tenancy.MEMBER_ROLE},
    )
    assert status == 200, tenancy.said(server, "invite a member", status, invited)
    dave = tenancy.sign_in(server, "dave")
    status, joined = tenancy.call(
        server, "POST", "/auth/redeem-invite", token=dave, body={"token": invited["token"]}
    )
    assert status == 200, tenancy.said(server, "redeem the invitation", status, joined)
    status, invited = tenancy.call(
        server,
        "POST",
        "/admin/invites/",
        token=carol,
        org=_ORG,
        body={"org_id": _ORG, "role_id": tenancy.MEMBER_ROLE, "email": "erin@doomed.test"},
    )
    assert status == 200, tenancy.said(server, "invite", status, invited)

    status, before = tenancy.call(server, "GET", "/auth/me", token=dave, org=_ORG)
    assert status == 200, tenancy.said(server, "dave acts in the org", status, before)

    admin = _admin_schema(database)
    assert f"org_{_ORG}" in _org_schemas(database)
    assert _count(database, admin, "orgs") == 1
    assert _count(database, admin, "user_org_memberships") == 2  # carol and dave
    assert _count(database, admin, "org_invites") == 2  # dave's, redeemed, and erin's

    # The platform admin deletes it, repeating its id; the org-administration path acts on the
    # platform plane and names no org. It names the platform role: a held control-plane role
    # acts only when the request names it (REQ-2060).
    status, deleted = tenancy.call(
        server,
        "DELETE",
        f"/admin/orgs/{_ORG}?confirm={_ORG}",
        token=founder,
        role="platform_admin",
    )
    assert (status, deleted) == (200, {"deleted": _ORG}), tenancy.said(
        server, "delete the org", status, deleted
    )

    # Its schemas are dropped; its registry, membership and invitation rows are gone.
    assert _org_schemas(database) == []
    assert _count(database, admin, "orgs") == 0
    assert _count(database, admin, "user_org_memberships") == 0
    assert _count(database, admin, "org_invites") == 0

    # A request naming the org resolves to no org: not for the member who acted in it, not for
    # the platform admin.
    status, body = tenancy.call(server, "GET", "/auth/me", token=dave, org=_ORG)
    assert status == 403, tenancy.said(server, "dave names the deleted org", status, body)
    assert _ORG not in tenancy.member_of(tenancy.me(server, dave))
    status, body = tenancy.call(server, "GET", "/auth/me", token=carol, org=_ORG)
    assert status == 403, tenancy.said(server, "carol names the deleted org", status, body)
    status, body = tenancy.call(
        server, "GET", f"/admin/orgs/{_ORG}/status", token=founder, role="platform_admin"
    )
    assert status == 404, tenancy.said(server, "status of the deleted org", status, body)
    status, listed = tenancy.call(
        server, "GET", "/admin/orgs/", token=founder, role="platform_admin"
    )
    assert status == 200, tenancy.said(server, "list orgs", status, listed)
    assert _ORG not in {o["id"] for o in listed}, listed

    # The evicted runtime is not rebuilt by any of those requests: the schemas stay gone.
    assert _org_schemas(database) == []
