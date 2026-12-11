# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 8e2b4d71-6c39-4a05-b1f7-9d3e5a2c6f48
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1375 (amended 2026-12-08, TECHNICAL TABLES and TECHNICAL DOMAINS) through the tag assignment
API: technical is offered on a table and on a domain; a table editor puts it on a table, a domain's
editor (org_settings) on a domain; meta, ontology and ops carry it built in and immutable; taking it
off a table of a technical domain is a removal the server records and reports in technicalScope."""

# Requirements: REQ-1375

from __future__ import annotations

import types
from typing import Any

import pytest
from sqlalchemy import insert, select

import provisa.api.app as appmod
from provisa.api.admin import schema_mutation
from provisa.api.admin.schema_query import Query
from provisa.api.admin.types import TagAssignmentInput, TagTargetInput
from provisa.core.schema_org import registered_tables, roles, tag_assignments
from tests.unit.test_admin_deletes_need_the_domain import plane  # noqa: F401

ROLES = {
    "steward": {"capabilities": ["table_registration"], "domain_access": ["*"]},
    "domain_admin": {
        "capabilities": ["org_settings", "table_registration"],
        "domain_access": ["*"],
    },
    # A table editor whose roles reach no domain holding the tagged domain or the removal.
    "outsider": {"capabilities": ["table_registration"], "domain_access": ["elsewhere"]},
}


def _info(role_id: str) -> Any:
    identity = types.SimpleNamespace(user_id="u1", roles=[role_id], acting_roles=[role_id])
    request = types.SimpleNamespace(
        state=types.SimpleNamespace(identity=identity, active_org_id="acme", role=role_id)
    )
    return types.SimpleNamespace(context={"request": request})


@pytest.fixture
async def governed(plane, monkeypatch):  # noqa: F811
    async def _quiet() -> None:
        return None

    monkeypatch.setattr(schema_mutation, "_refresh_config_tags", _quiet)
    monkeypatch.setattr(
        appmod.state,
        "roles",
        {k: {"id": k, **v, "own_domain_access": v["domain_access"]} for k, v in ROLES.items()},
        raising=False,
    )
    # technicalScope is answered through the caller's catalog scope, read from the built state.
    monkeypatch.setattr(appmod.state, "tables", [], raising=False)
    monkeypatch.setattr(appmod.state, "role_build_inputs", {"withdrawn_tables": []}, raising=False)
    async with plane.acquire() as conn:
        for role_id in ROLES:
            await conn.execute_core(insert(roles).values(id=role_id, description=role_id))
        orders = (
            await conn.execute_core(
                select(registered_tables.c.id).where(registered_tables.c.table_name == "orders")
            )
        ).scalar_one()
    return plane, orders


def _technical(kind: str, **target: Any) -> TagAssignmentInput:
    return TagAssignmentInput(tag_id="technical", object_type=kind, **target)


async def _keys(db) -> set[str]:
    async with db.acquire() as conn:
        return {
            r[0] for r in (await conn.execute_core(select(tag_assignments.c.object_key))).fetchall()
        }


@pytest.mark.parametrize(
    "target",
    [
        TagTargetInput(object_type="table", table_id=0),
        TagTargetInput(object_type="domain", domain_id="sales"),
    ],
    ids=["table", "domain"],
)
async def test_technical_is_offered_on_a_table_and_a_domain(governed, target):
    _db, orders = governed
    if target.object_type == "table":
        target.table_id = orders
    offered = await Query().offered_tags(_info("domain_admin"), target)
    assert "technical" in offered


async def test_a_table_editor_puts_technical_on_a_table(governed):
    db, orders = governed
    mutation = schema_mutation.Mutation()
    result = await mutation.assign_tag(_info("steward"), _technical("table", table_id=orders))
    assert result.success, result.message
    assert await _keys(db) == {f"table:{orders}"}
    result = await mutation.unassign_tag(_info("steward"), _technical("table", table_id=orders))
    assert result.success, result.message
    assert await _keys(db) == set()


async def test_a_domain_is_tagged_technical_by_its_editor_only(governed):
    db, _orders = governed
    mutation = schema_mutation.Mutation()
    with pytest.raises(PermissionError, match="org_settings"):
        await mutation.assign_tag(_info("steward"), _technical("domain", domain_id="sales"))
    result = await mutation.assign_tag(
        _info("domain_admin"), _technical("domain", domain_id="sales")
    )
    assert result.success, result.message
    assert await _keys(db) == {"domain:sales"}
    listed = await Query().tag_assignments(_info("domain_admin"))
    assert [(a.object_type, a.domain_id) for a in listed] == [("domain", "sales")]
    scope = await Query().technical_scope(_info("domain_admin"))
    assert scope.domains == ["meta", "ontology", "ops", "sales"]
    assert scope.built_in_domains == ["meta", "ontology", "ops"]
    result = await mutation.unassign_tag(
        _info("domain_admin"), _technical("domain", domain_id="sales")
    )
    assert result.success, result.message
    assert await _keys(db) == set()


async def test_a_domain_that_is_not_there_is_refused(governed):
    mutation = schema_mutation.Mutation()
    result = await mutation.assign_tag(
        _info("domain_admin"), _technical("domain", domain_id="nowhere")
    )
    assert not result.success
    assert result.code == "schema.tag_target_not_found"


async def test_a_built_in_technical_domain_is_immutable(governed):
    mutation = schema_mutation.Mutation()
    for change in (mutation.assign_tag, mutation.unassign_tag):
        result = await change(_info("domain_admin"), _technical("domain", domain_id="ops"))
        assert not result.success
        assert result.code == "tag.technical_built_in"
        assert result.params == {"tag": "technical", "domain": "ops"}


async def test_taking_technical_off_a_table_of_a_technical_domain_is_recorded(governed):
    db, orders = governed
    mutation = schema_mutation.Mutation()
    result = await mutation.assign_tag(
        _info("domain_admin"), _technical("domain", domain_id="sales")
    )
    assert result.success, result.message
    # The table has no technical of its own: it is technical through its domain.
    result = await mutation.unassign_tag(_info("steward"), _technical("table", table_id=orders))
    assert result.success, result.message
    scope = await Query().technical_scope(_info("steward"))
    assert scope.removed_table_ids == [orders]
    assert await _keys(db) == {"domain:sales"}
    # Putting it back on the table undoes the removal.
    result = await mutation.assign_tag(_info("steward"), _technical("table", table_id=orders))
    assert result.success, result.message
    scope = await Query().technical_scope(_info("steward"))
    assert scope.removed_table_ids == []


async def test_a_caller_not_reaching_the_domain_is_refused_its_technical_scope(governed):
    """technicalScope is answered by the domains the caller reaches: a caller whose roles do not
    reach sales is told neither that sales is technical nor that a table of it had technical
    taken off; the built-in domains are a constant and answered to every caller."""
    _db, orders = governed
    mutation = schema_mutation.Mutation()
    result = await mutation.assign_tag(
        _info("domain_admin"), _technical("domain", domain_id="sales")
    )
    assert result.success, result.message
    result = await mutation.unassign_tag(_info("steward"), _technical("table", table_id=orders))
    assert result.success, result.message
    granted = await Query().technical_scope(_info("steward"))
    assert granted.domains == ["meta", "ontology", "ops", "sales"]
    assert granted.removed_table_ids == [orders]
    refused = await Query().technical_scope(_info("outsider"))
    assert refused.domains == ["meta", "ontology", "ops"]
    assert refused.built_in_domains == ["meta", "ontology", "ops"]
    assert refused.removed_table_ids == []
