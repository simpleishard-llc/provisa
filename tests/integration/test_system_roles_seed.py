# Copyright (c) 2026 Kenneth Stott
# Canary: 5a41c9e2-77b0-4d16-9c83-2f6e0b1d4a77
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1297, REQ-2155: every org schema seeds exactly the standard roles, and the retired ids are
gone.

The ids are provisa/core/standard_roles.yaml's.
'admin' and 'superadmin' survive only as CAPABILITY strings; as ROLE ids they are retired, and an
assignment naming one is rewritten to platform_admin the next time the seed runs over the schema.

Driven against a live Postgres schema built by the real ``init_schema`` so the real seed SQL runs.
"""

from __future__ import annotations

import os

import pytest
from sqlalchemy import text

from provisa.core.database import Database, create_engine_from_url
from provisa.core.db import STANDARD_ROLES, init_schema
from provisa.security.inheritance import effective_capabilities
from provisa.security.rights import PUBLIC_READ_RIGHTS, PUBLIC_ROLE

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

_PG_HOST = os.environ.get("PG_HOST", "localhost")
_PG_PORT = os.environ.get("PG_PORT", "5432")
_ASYNC_URL = f"postgresql+psycopg://provisa:provisa@{_PG_HOST}:{_PG_PORT}/provisa"

_ORG_ID = "req1297"
_SCHEMA = f"org_{_ORG_ID}"

_SCHEMA_SQL = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "..", "provisa", "core", "schema.sql")
)


async def _seed(tenant_db: Database) -> None:
    with open(_SCHEMA_SQL, encoding="utf-8") as fh:
        await init_schema(tenant_db, fh.read(), org_id=_ORG_ID)


@pytest.fixture
async def tenant_db():
    engine = create_engine_from_url(_ASYNC_URL)
    db = Database(engine, name="tenant", search_path=_SCHEMA)
    async with db.acquire() as conn:
        await conn.execute(f"DROP SCHEMA IF EXISTS {_SCHEMA} CASCADE")
        await conn.execute(f"DROP SCHEMA IF EXISTS {_SCHEMA}_mv_cache CASCADE")
    await _seed(db)
    yield db
    async with db.acquire() as conn:
        await conn.execute(f"DROP SCHEMA IF EXISTS {_SCHEMA} CASCADE")
        await conn.execute(f"DROP SCHEMA IF EXISTS {_SCHEMA}_mv_cache CASCADE")
    engine.dispose()


async def _system_roles(db: Database) -> dict[str, list[str]]:
    """Each seeded role's rights: its own and every ancestor's (REQ-2155)."""
    async with db.acquire() as conn:
        result = await conn.execute_core(
            text("SELECT id, capabilities, parents FROM roles WHERE org_id IS NULL ORDER BY id")
        )
        rows = [{"id": r[0], "capabilities": r[1] or [], "parents": r[2] or []} for r in result]
    return {r["id"]: effective_capabilities(r["id"], rows) for r in rows}


async def test_the_system_roles_and_nothing_else_are_seeded(tenant_db):
    seeded = await _system_roles(tenant_db)

    # REQ-2155: the standard roles, as provisa/core/standard_roles.yaml defines them.
    assert set(seeded) == set(STANDARD_ROLES)


async def test_no_seeded_role_carries_the_bypass_capabilities(tenant_db):
    """platform_admin is the control plane: it holds the two platform rights and nothing that
    reaches data, and no seeded role holds ``admin`` or ``superadmin`` (REQ-1297, REQ-1337)."""
    seeded = await _system_roles(tenant_db)

    assert set(seeded["platform_admin"]) == {"platform_settings", "cross_org"}
    for role_id in ("platform_admin", "org_admin", "developer", "analyst", "modeler", "sandbox"):
        assert not ({"admin", "superadmin"} & set(seeded[role_id])), role_id


async def test_the_public_role_is_seeded_read_only(tenant_db):
    """REQ-1058: the role an unauthenticated visitor is bound to is seeded in every org with the
    other standard roles, and holds no write capability -- nothing at all until the org publishes
    to it (REQ-1059)."""
    seeded = await _system_roles(tenant_db)

    assert PUBLIC_ROLE in seeded
    assert set(seeded[PUBLIC_ROLE]) <= PUBLIC_READ_RIGHTS
    assert "write" not in seeded[PUBLIC_ROLE]
    assert seeded[PUBLIC_ROLE] == []


async def test_modeler_is_the_only_system_role_that_may_join_outside_the_catalog(tenant_db):
    """ignore_relationships is the discovery knob and belongs to exactly one seeded role.

    A role holding it can join relations the approved relationship catalog does not cover — that is
    how a model is determined. Enforcing the model means querying as a role WITHOUT it, so every
    other default (analyst included) must not carry it.
    """
    seeded = await _system_roles(tenant_db)

    holders = {rid for rid, caps in seeded.items() if "ignore_relationships" in caps}
    assert holders == {"modeler"}


async def test_the_tenant_roles_hold_the_authority_the_requirement_names(tenant_db):
    seeded = await _system_roles(tenant_db)

    # org_admin administers one org: members, invites, sources, governance.
    assert {"user_management", "source_registration", "masking_config", "access_config"} <= set(
        seeded["org_admin"]
    )
    # developer authors the model; REQ-2155 (amended 2026-11-20): one job per role, so writing data
    # and full results are data_writer's, not developer's.
    assert {"query_development", "create_view", "create_relationship"} <= set(seeded["developer"])
    assert not ({"write", "full_results"} & set(seeded["developer"]))
    assert {"write", "full_results"} <= set(seeded["data_writer"])
    # analyst reads: no authoring, no governance, no member management.
    # glossary_read is read access to the org's term definitions — reading, which is what the role
    # is for; it authors nothing (glossary_rw and org_glossary_rw stay out). data_product_read
    # (REQ-1638) mirrors glossary_read for data products — read-only; data_product_rw stays out.
    # command_execution (REQ-870): a command assigned to the role, reaching its domain, may be
    # called by it; developer, data_steward, org_admin and the sandbox hold it through analyst.
    # environment_switch is every role's floor and dq_read is reading data (REQ-2155, amended
    # 2026-11-20). chat is every role's built on viewer (REQ-2469).
    assert set(seeded["analyst"]) == {
        "chat",
        "usage",
        "query_development",
        "command_execution",
        "dq_read",
        "glossary_read",
        "data_product_read",
        "environment_switch",
    }
    assert "data_product_rw" not in set(seeded["analyst"])
    assert not ({"create_view", "user_management", "write"} & set(seeded["analyst"]))


async def test_retired_role_ids_are_absent_from_a_freshly_seeded_schema(tenant_db):
    async with tenant_db.acquire() as conn:
        result = await conn.execute_core(
            text("SELECT id FROM roles WHERE id IN ('admin', 'superadmin')")
        )
        assert result.fetchall() == []


async def test_an_assignment_naming_a_retired_id_is_rewritten_to_platform_admin(tenant_db):
    """A deployment seeded before REQ-1297 holds roles rows named admin/superadmin and assignments
    pointing at them. Re-running the seed must carry those users over to platform_admin, not orphan
    them — and must not trip the (user_id, role_id, domain_id) uniqueness for a user who already
    holds platform_admin on the same domain."""
    async with tenant_db.acquire() as conn:
        await conn.execute_core(
            text(
                "INSERT INTO roles (id, capabilities, domain_access, org_id) "
                "VALUES ('admin', '[\"admin\"]'::jsonb, '[\"*\"]'::jsonb, NULL), "
                "('superadmin', '[\"superadmin\"]'::jsonb, '[\"*\"]'::jsonb, NULL)"
            )
        )
        await conn.execute_core(
            text(
                "INSERT INTO user_role_assignments (user_id, role_id, domain_id) VALUES "
                "('legacy-admin', 'admin', '*'), "
                "('legacy-super', 'superadmin', 'sales'), "
                "('already-platform', 'admin', '*'), "
                "('already-platform', 'platform_admin', '*')"
            )
        )

    await _seed(tenant_db)

    async with tenant_db.acquire() as conn:
        result = await conn.execute_core(
            text("SELECT user_id, role_id, domain_id FROM user_role_assignments ORDER BY user_id")
        )
        rows = [tuple(r) for r in result.fetchall()]
        remaining = await conn.execute_core(
            text("SELECT id FROM roles WHERE id IN ('admin', 'superadmin')")
        )

    assert rows == [
        ("already-platform", "platform_admin", "*"),
        ("legacy-admin", "platform_admin", "*"),
        ("legacy-super", "platform_admin", "sales"),
    ]
    assert remaining.fetchall() == []


async def test_reseeding_leaves_the_four_roles_untouched(tenant_db):
    """init_schema runs on every startup and on every org provision; the seed is idempotent."""
    before = await _system_roles(tenant_db)

    await _seed(tenant_db)

    assert await _system_roles(tenant_db) == before


async def test_an_upgrade_gives_chat_to_the_standard_roles_and_to_no_org_made_role(tenant_db):
    """REQ-2469 (6): an org seeded before the chat right gains it on its standard roles when the
    seed next runs; a role the org made keeps exactly the rights its administrator gave it."""
    made = ["query_development", "usage"]
    async with tenant_db.acquire() as conn:
        await conn.execute_core(
            text(
                "UPDATE roles SET capabilities = capabilities::jsonb - 'chat' "
                "WHERE capabilities::jsonb @> '[\"chat\"]'::jsonb"
            )
        )
        await conn.execute_core(
            text(
                "INSERT INTO roles (id, capabilities, domain_access, parents, org_id) VALUES "
                "('org_made', '[\"query_development\", \"usage\"]'::jsonb, '[\"*\"]'::jsonb, "
                "'[\"analyst\"]'::jsonb, :org)"
            ),
            {"org": _ORG_ID},
        )
    before = await _system_roles(tenant_db)
    assert not [r for r, held in before.items() if "chat" in held]

    await _seed(tenant_db)

    after = await _system_roles(tenant_db)
    assert {r for r, held in after.items() if "chat" not in held} == {"platform_admin", "public"}
    async with tenant_db.acquire() as conn:
        result = await conn.execute_core(
            text("SELECT capabilities FROM roles WHERE id = 'org_made'")
        )
        assert [r[0] for r in result] == [made]
