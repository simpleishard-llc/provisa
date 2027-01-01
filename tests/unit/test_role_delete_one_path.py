# Copyright (c) 2026 Kenneth Stott
# Canary: d0e1b18b-635e-4a57-a8fd-6f2a1ca48283
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""One delete path for a role (REQ-042, REQ-1677).

The GraphQL ``deleteRole`` mutation and REST ``DELETE /admin/roles/{id}`` both call
``role_repo.delete``, so both refuse a role the deployment defines and a role other roles
inherit from, holds, or names in a grant (REQ-1918), and both rebuild the schemas when a role
goes. A role the deployment defines is
one whose row carries no org — what the seed writes; a role an administrator creates records
the org it was created in.

Run here on a PostgreSQL control plane of its own; ``tests/integration/test_role_delete_paths.py`` runs the
same cases on PostgreSQL through a served instance.
"""

# Requirements: REQ-042, REQ-1677, REQ-1297

from __future__ import annotations

import types
from typing import Any

import pytest
from sqlalchemy import select

import provisa.api.app as appmod
from provisa.api.admin import roles_router, schema_mutation
from provisa.api.errors import ApiError
from provisa.core.database import Database
from provisa.core.models import Role
from provisa.core.repositories import role as role_repo
from provisa.core.schema_org import roles
from tests.unit.gate_identity import serve_every_column

ORG = "acme"


@pytest.fixture(autouse=True)
def _served(monkeypatch):
    """Every column is served here: which dependents a caller may be told of is REQ-2152's own
    tests (test_refusal_read_rights)."""
    serve_every_column(monkeypatch)


def _role(role_id: str, parent: str | None = None) -> Role:
    return Role(
        id=role_id,
        description="Test role.",
        capabilities=["query_development"],
        domain_access=["*"],
        parents=[parent] if parent else [],
    )


@pytest.fixture
async def plane(monkeypatch, control_plane) -> Database:
    """A seeded control plane holding: the seeded roles; ``from_config`` (declared by the
    deployment's config); ``base`` with its heir ``derived``; and ``loose``, which nothing
    inherits from. The last three were created by an administrator of ORG."""
    db = control_plane.org()
    async with db.acquire() as conn:
        await role_repo.upsert(conn, _role("from_config"), org_id=None)
        await role_repo.upsert(conn, _role("base"), org_id=ORG)
        await role_repo.upsert(conn, _role("derived", parent="base"), org_id=ORG)
        await role_repo.upsert(conn, _role("loose"), org_id=ORG)
    monkeypatch.setattr(appmod.state, "tenant_db", db, raising=False)
    monkeypatch.setattr(appmod.state, "model_db", appmod.state.tenant_db, raising=False)
    return db


@pytest.fixture
def rebuilds(monkeypatch) -> list[int]:
    seen: list[int] = []

    async def _rebuild() -> None:
        seen.append(1)

    monkeypatch.setattr(appmod, "_rebuild_schemas", _rebuild)
    monkeypatch.setattr(schema_mutation, "_rebuild_schemas", _rebuild)
    return seen


async def _ids(db: Database) -> set[str]:
    async with db.acquire() as conn:
        return {r[0] for r in (await conn.execute_core(select(roles.c.id))).fetchall()}


# --- the rule ------------------------------------------------------------------------------------


async def test_the_seed_marks_its_roles_with_no_org_and_a_created_role_records_one(plane):
    async with plane.acquire() as conn:
        rows = {r["id"]: r["org_id"] for r in await role_repo.list_all(conn)}
    for seeded in ("org_admin", "analyst", "developer", "platform_admin"):
        assert rows[seeded] is None, seeded
    assert rows["from_config"] is None
    assert (rows["base"], rows["derived"], rows["loose"]) == (ORG, ORG, ORG)


async def test_a_role_records_no_origin(plane):
    """REQ-1919: a role carries no record of whether a configuration seeded it."""
    async with plane.acquire() as conn:
        rows = await role_repo.list_all(conn)
    assert rows and all("origin" not in r for r in rows)


async def test_an_admin_edit_of_a_seeded_role_stands(plane):
    """REQ-1919: after the seed the store alone owns the model; an edit of a role a configuration
    seeded is the role's definition from then on."""
    async with plane.acquire() as conn:
        await role_repo.upsert(
            conn,
            Role(
                id="from_config",
                description="Test role.",
                capabilities=["usage", "write"],
                domain_access=["*"],
            ),
            org_id=ORG,
        )
        held = await role_repo.get(conn, "from_config")
    assert held is not None and set(held["capabilities"]) == {"usage", "write"}


async def test_redefining_a_role_does_not_change_the_org_it_was_created_in(plane):
    async with plane.acquire() as conn:
        await role_repo.upsert(conn, _role("loose"), org_id=None)
        await role_repo.upsert(conn, _role("from_config"), org_id=ORG)
        rows = {r["id"]: r["org_id"] for r in await role_repo.list_all(conn)}
    assert (rows["loose"], rows["from_config"]) == (ORG, None)


@pytest.mark.parametrize("role_id", ["org_admin", "analyst", "platform_admin"])
async def test_a_role_the_deployment_seeds_is_refused(plane, role_id):
    async with plane.acquire() as conn:
        with pytest.raises(role_repo.RoleDeleteRefused) as err:
            await role_repo.delete(conn, role_id)
    assert (err.value.reason, err.value.role_id) == ("system", role_id)
    assert role_id in await _ids(plane)


async def test_a_role_a_config_declared_may_be_deleted(plane):
    """Only a seeded role is a system role. A config's role may go; the next load of a file that
    still declares it brings it back, which the delete's answer says."""
    async with plane.acquire() as conn:
        assert await role_repo.delete(conn, "from_config") is True
    assert "from_config" not in await _ids(plane)


def _named(refused: role_repo.RoleDeleteRefused) -> list[tuple[str, object, tuple[str, ...]]]:
    return [(d.ref.kind, d.ref.id, d.via) for d in refused.dependents]


async def test_a_role_others_inherit_from_is_refused_naming_them(plane):
    async with plane.acquire() as conn:
        with pytest.raises(role_repo.RoleDeleteRefused) as err:
            await role_repo.delete(conn, "base")
    assert err.value.reason == "dependents"
    assert _named(err.value) == [("role", "derived", ("roles.parents",))]
    assert "role derived" in str(err.value)
    assert "base" in await _ids(plane)


async def test_a_role_someone_holds_or_a_grant_names_is_refused_naming_each(plane):
    from provisa.core.schema_org import metrics, rls_rules, user_role_assignments

    async with plane.acquire() as conn:
        await conn.execute_core(
            user_role_assignments.insert().values(user_id="u1", role_id="loose", domain_id="*")
        )
        await conn.execute_core(
            metrics.insert().values(name="revenue", expression="SUM(o.a)", visible_to=["loose"])
        )
        await conn.execute_core(rls_rules.insert().values(role_id="loose", filter_expr=b"1=1"))
        with pytest.raises(role_repo.RoleDeleteRefused) as err:
            await role_repo.delete(conn, "loose")
        assert [(kind, via) for kind, _, via in _named(err.value)] == [
            ("metric", ("metrics.visible_to",)),
            ("role_assignment", ("user_role_assignments.role_id",)),
        ]
        assert "loose" in await _ids(plane)

        # Once nobody holds it and no grant names it, it goes, and its row filter with it.
        await conn.execute_core(user_role_assignments.delete())
        await conn.execute_core(metrics.delete())
        assert await role_repo.delete(conn, "loose") is True
        left = (await conn.execute_core(select(rls_rules.c.role_id))).fetchall()
    assert [r[0] for r in left if r[0] == "loose"] == []


async def test_a_created_role_nothing_inherits_from_is_deleted(plane):
    async with plane.acquire() as conn:
        assert await role_repo.delete(conn, "loose") is True
        assert await role_repo.delete(conn, "loose") is False
    assert "loose" not in await _ids(plane)


async def test_a_parent_goes_once_its_heir_has(plane):
    async with plane.acquire() as conn:
        assert await role_repo.delete(conn, "derived") is True
        assert await role_repo.delete(conn, "base") is True


# --- the two entry points ------------------------------------------------------------------------


def _request() -> Any:
    """The anonymous dev identity: the capability gate is not what these cases are about."""
    return types.SimpleNamespace(state=types.SimpleNamespace(identity=None, active_org_id=ORG))


async def _rest(role_id: str) -> dict:
    return await roles_router.delete_role(role_id, _request())


async def _graphql(role_id: str):
    info = types.SimpleNamespace(context={"request": _request()})
    return await schema_mutation.Mutation().delete_role(info, role_id)  # type: ignore[arg-type]


@pytest.mark.parametrize("role_id", ["analyst"])
async def test_rest_refuses_a_role_the_deployment_seeds(plane, rebuilds, role_id):
    with pytest.raises(ApiError) as err:
        await _rest(role_id)
    assert (err.value.status_code, err.value.code) == (400, "roles.standard_locked")
    assert role_id in await _ids(plane) and rebuilds == []


@pytest.mark.parametrize("role_id", ["analyst"])
async def test_graphql_refuses_a_role_the_deployment_seeds(plane, rebuilds, role_id):
    result = await _graphql(role_id)
    assert (result.success, result.code) == (False, "schema.role_standard_locked")
    assert role_id in await _ids(plane) and rebuilds == []


async def test_rest_refuses_a_parent_naming_its_heirs(plane, rebuilds):
    with pytest.raises(ApiError) as err:
        await _rest("base")
    assert (err.value.status_code, err.value.code) == (409, "roles.has_dependents")
    # REQ-2152: the dependents its caller may read, never how many there are.
    assert err.value.params == {
        "role": "base",
        "dependents": [
            {
                "kind": "role",
                "id": "derived",
                "name": "derived",
                "label": "derived",
                "via": ["roles.parents"],
            }
        ],
    }
    assert "base" in await _ids(plane) and rebuilds == []


async def test_graphql_refuses_a_parent_naming_its_heirs(plane, rebuilds):
    result = await _graphql("base")
    assert (result.success, result.code) == (False, "schema.role_has_dependents")
    assert result.params == {
        "role": "base",
        "dependents": [
            {
                "kind": "role",
                "id": "derived",
                "name": "derived",
                "label": "derived",
                "via": ["roles.parents"],
            }
        ],
    }
    assert "base" in await _ids(plane) and rebuilds == []


async def test_rest_deletes_a_created_role_and_rebuilds(plane, rebuilds):
    assert await _rest("loose") == {"deleted": "loose"}
    assert "loose" not in await _ids(plane) and rebuilds == [1]


async def test_graphql_deletes_a_created_role_and_rebuilds(plane, rebuilds):
    result = await _graphql("loose")
    assert (result.success, result.code) == (True, "schema.role_deleted")
    assert "loose" not in await _ids(plane) and rebuilds == [1]


async def test_rest_answers_not_found_for_a_role_that_is_not_there(plane, rebuilds):
    with pytest.raises(ApiError) as err:
        await _rest("nobody")
    assert (err.value.status_code, err.value.code) == (404, "roles.not_found")
    assert rebuilds == []


async def test_graphql_answers_not_found_for_a_role_that_is_not_there(plane, rebuilds):
    result = await _graphql("nobody")
    assert (result.success, result.code) == (False, "schema.role_not_found")
    assert rebuilds == []


# --- a seeded role is deleted like any other, and nothing says whence (REQ-1919) ----------------


async def test_rest_deletes_a_seeded_role_like_any_other(plane, rebuilds):
    assert await _rest("from_config") == {"deleted": "from_config"}
    assert "from_config" not in await _ids(plane)


async def test_graphql_deletes_a_seeded_role_like_any_other(plane, rebuilds):
    result = await _graphql("from_config")
    assert (result.success, result.code) == (True, "schema.role_deleted")
    assert not hasattr(result, "warnings")
    assert "from_config" not in await _ids(plane)


async def test_deleting_a_role_made_through_the_admin_answers_the_same(plane, rebuilds):
    assert await _rest("loose") == {"deleted": "loose"}
    result = await _graphql("derived")
    assert result.success is True


async def test_rest_lists_no_origin(plane):
    listed = await roles_router.list_roles(_request())
    assert listed and all("origin" not in r for r in listed)


# --- create and edit rebuild too ----------------------------------------------------------------
# A role's rights are read from the runtime's roles, which a rebuild refreshes. A REST create or
# edit that did not rebuild granted nothing until some later rebuild happened to run.


async def test_rest_creates_a_role_and_rebuilds(plane, rebuilds):
    body = roles_router.CreateRoleBody(
        id="fresh",
        description="Test role.",
        capabilities=["query_development"],
        domain_access=["*"],
    )
    made = await roles_router.create_role(body, _request())  # type: ignore[arg-type]
    assert made["id"] == "fresh"
    assert "fresh" in await _ids(plane) and rebuilds == [1]


async def test_rest_edits_a_role_and_rebuilds(plane, rebuilds):
    body = roles_router.UpdateRoleBody(capabilities=["query_development", "full_results"])
    await roles_router.update_role("loose", body, _request())  # type: ignore[arg-type]
    assert rebuilds == [1]
