# Copyright (c) 2026 Kenneth Stott
# Canary: bde3267b-6369-40b8-990b-23183909a0b1
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""REQ-2281 DECLARATION: an ``entity:<name>`` tag on a column. It is refused by name on a
non-varchar column; applying it is the right to create relationships in the column's own domain,
and anyone else raises a request to that domain's stewards, whose approval applies it; removing
it needs the same right."""

# Requirements: REQ-2281

from __future__ import annotations

from typing import Any

import pytest
from sqlalchemy import insert, select

import provisa.api.app as appmod
from provisa.api.admin import schema_common, schema_mutation
from provisa.api.admin.types import MutationResult, TagAssignmentInput
from provisa.core.schema_org import (
    registered_tables,
    table_columns,
    tag_assignments,
    tag_param_values,
)
from provisa.entities.declare import REQUEST_TYPE, varchar_refusal
from tests.unit.test_admin_deletes_need_the_domain import ROLES, _info, plane  # noqa: F401

SALES_TAGGER = {
    "id": "sales_tagger",
    "capabilities": ["table_registration"],
    "domain_access": ["sales"],
}


@pytest.mark.parametrize("data_type", ["varchar", "text", "character varying", "varchar(255)"])
def test_a_varchar_column_takes_the_tag(data_type):
    assert varchar_refusal("entity:party", "email", data_type) is None


@pytest.mark.parametrize("data_type", ["integer", "bigint", "date", None])
def test_any_other_type_is_refused_by_name(data_type):
    refused = varchar_refusal("entity:party", "id", data_type)
    assert refused is not None
    assert refused.code == "entity.tag_not_varchar"
    assert "id" in str(refused)


@pytest.fixture
async def columns(plane, monkeypatch):  # noqa: F811
    async def _refresh() -> None:
        return None

    monkeypatch.setattr(schema_mutation, "_refresh_config_tags", _refresh)
    monkeypatch.setattr(appmod.state, "roles", {**ROLES, "sales_tagger": SALES_TAGGER})
    queued: list[tuple[str, Any]] = []

    async def _queue(_info, request_type, input) -> MutationResult:
        queued.append((request_type, input))
        return MutationResult(success=True, message="queued", code="schema.creation_request_queued")

    monkeypatch.setattr(schema_common, "_queue_creation_request", _queue)
    async with plane.acquire() as conn:
        table_id = (
            await conn.execute_core(
                select(registered_tables.c.id).where(registered_tables.c.table_name == "customers")
            )
        ).scalar_one()
        for name, kind in (("email", "varchar"), ("id", "integer")):
            await conn.execute_core(
                insert(table_columns).values(
                    table_id=table_id, domain_id="sales", column_name=name, data_type=kind
                )
            )
        await conn.execute_core(insert(tag_param_values).values(tag_id="entity", value="party"))
    return plane, table_id, queued


def _tag(table_id: int, column: str = "email") -> TagAssignmentInput:
    return TagAssignmentInput(
        tag_id="entity:party", object_type="column", table_id=table_id, column_name=column
    )


async def _assigned(db) -> set[str]:
    async with db.acquire() as conn:
        rows = (await conn.execute_core(select(tag_assignments.c.tag_id))).fetchall()
    return {r[0] for r in rows}


async def test_a_relationship_creator_in_the_columns_domain_applies_the_tag(columns):
    db, table_id, queued = columns
    result = await schema_mutation.Mutation().assign_tag(_info("sales_steward"), _tag(table_id))
    assert result.success, result.message
    assert await _assigned(db) == {"entity:party"}
    assert queued == []


async def test_a_non_varchar_column_is_refused(columns):
    db, table_id, _queued = columns
    result = await schema_mutation.Mutation().assign_tag(
        _info("sales_steward"), _tag(table_id, "id")
    )
    assert (result.success, result.code) == (False, "entity.tag_not_varchar")
    assert await _assigned(db) == set()


async def test_without_the_right_the_tag_becomes_a_request_to_the_stewards(columns):
    db, table_id, queued = columns
    result = await schema_mutation.Mutation().assign_tag(_info("sales_tagger"), _tag(table_id))
    assert result.code == "schema.creation_request_queued"
    assert [kind for kind, _ in queued] == [REQUEST_TYPE]
    assert await _assigned(db) == set()


async def test_approving_the_request_applies_the_tag(columns):
    db, table_id, _queued = columns
    payload = schema_common.request_payload(_tag(table_id))
    result = await schema_mutation.perform_request_creation(
        _info("sales_steward"), {"request_type": REQUEST_TYPE, "payload": payload}
    )
    assert result.success, result.message
    assert await _assigned(db) == {"entity:party"}


async def test_an_approver_without_the_right_in_the_domain_applies_nothing(columns):
    db, table_id, _queued = columns
    payload = schema_common.request_payload(_tag(table_id))
    result = await schema_mutation.perform_request_creation(
        _info("sales_tagger"), {"request_type": REQUEST_TYPE, "payload": payload}
    )
    assert (result.success, result.code) == (False, "auth.domain_denied")
    assert await _assigned(db) == set()


async def test_removing_the_tag_needs_the_same_right(columns):
    db, table_id, _queued = columns
    mutation = schema_mutation.Mutation()
    assert (await mutation.assign_tag(_info("sales_steward"), _tag(table_id))).success
    with pytest.raises(PermissionError):
        await mutation.unassign_tag(_info("sales_tagger"), _tag(table_id))
    assert (await mutation.unassign_tag(_info("sales_steward"), _tag(table_id))).success
    assert await _assigned(db) == set()
