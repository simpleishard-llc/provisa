# Copyright (c) 2026 Kenneth Stott
# Canary: bde3267b-6369-40b8-990b-23183909a0b1
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""REQ-2281 (amended 2026-12-01): an entity's sources are its term's groundings, not the
``entity:<name>`` column tag. The tag is an ordinary tag again (REQ-1467's retrieval vocabulary):
no varchar refusal, no request, no relationship. A grounding's role confirmed by someone without
the right in the column's domain is an ``entity_grounding`` request, which an approver holding
that right carries out -- the column moved to the term it names and its role confirmed -- and an
approver without it carries out nothing."""

# Requirements: REQ-2281

from __future__ import annotations

import pytest
from sqlalchemy import insert, select

import provisa.api.app as appmod
from provisa.api import _entity_tables
from provisa.api.admin import schema_mutation
from provisa.api.admin.types import TagAssignmentInput
from provisa.core.models import DERIVED_SOURCE_ID
from provisa.core.repositories import glossary as glossary_repo
from provisa.core.schema_org import (
    glossary_term_refs,
    registered_tables,
    sources,
    table_columns,
    tag_assignments,
    tag_param_values,
)
from provisa.entities import groundings
from tests.unit.test_admin_deletes_need_the_domain import ROLES, _info, plane  # noqa: F401

SALES_TAGGER = {
    "id": "sales_tagger",
    "capabilities": ["table_registration"],
    "domain_access": ["sales"],
}


@pytest.fixture
async def columns(plane, monkeypatch):  # noqa: F811
    async def _refresh() -> None:
        return None

    async def _rebuild(*_a, **_k) -> None:
        return None

    changed: list[set[str]] = []

    async def after_grounding_change(names: set[str]) -> bool:
        changed.append(set(names))
        return bool(names)

    monkeypatch.setattr(schema_mutation, "_refresh_config_tags", _refresh)
    monkeypatch.setattr(schema_mutation, "_rebuild_if_tag_governs", _rebuild)
    monkeypatch.setattr(_entity_tables, "after_grounding_change", after_grounding_change)
    monkeypatch.setattr(appmod.state, "roles", {**ROLES, "sales_tagger": SALES_TAGGER})
    async with plane.acquire() as conn:
        # Every server registers the derived source the entities' tables are served from
        # (startup_seed); the build judging a change reads each served table's source type.
        await conn.execute_core(insert(sources).values(id=DERIVED_SOURCE_ID, type="derived"))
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
        party = await glossary_repo.create_abstract_term(
            conn, "party", definition="Someone we deal with", domains={"entities"}
        )
        other = await glossary_repo.create_abstract_term(
            conn, "contact address", definition="Where we write", domains={"sales"}
        )
        await conn.execute_core(
            insert(glossary_term_refs).values(term_id=other, table_id=table_id, column_name="email")
        )
    return plane, table_id, party, changed


async def _assigned(db) -> set[str]:
    async with db.acquire() as conn:
        rows = (await conn.execute_core(select(tag_assignments.c.tag_id))).fetchall()
    return {r[0] for r in rows}


async def test_the_entity_tag_is_an_ordinary_tag_with_no_varchar_refusal(columns):
    db, table_id, _party, changed = columns
    tag = TagAssignmentInput(
        tag_id="entity:party", object_type="column", table_id=table_id, column_name="id"
    )
    result = await schema_mutation.Mutation().assign_tag(_info("sales_steward"), tag)
    assert result.success, result.message
    assert await _assigned(db) == {"entity:party"}
    # Tagging feeds no entity: the sources are the term's groundings.
    assert changed == []


def _request(table_id: int, party: int) -> dict:
    return {
        "request_type": groundings.REQUEST_TYPE,
        "payload": {
            "table_id": table_id,
            "column_name": "email",
            "to_term_id": party,
            "role": "identifier",
            "key_space": "email_address",
            "survivorship": None,
        },
    }


async def test_approving_a_grounding_request_grounds_the_column_and_confirms_its_role(columns):
    db, table_id, party, _changed = columns
    result = await schema_mutation.perform_request_creation(
        _info("sales_steward"), _request(table_id, party)
    )
    assert result.success, result.message
    async with db.acquire() as conn:
        [row] = await groundings.term_groundings(conn, [party])
    assert (row["column_name"], row["role"], row["key_space"]) == (
        "email",
        "identifier",
        "email_address",
    )


async def test_an_approver_without_the_right_in_the_domain_carries_out_nothing(columns):
    db, table_id, party, _changed = columns
    result = await schema_mutation.perform_request_creation(
        _info("sales_tagger"), _request(table_id, party)
    )
    assert (result.success, result.code) == (False, "auth.domain_denied")
    async with db.acquire() as conn:
        assert await groundings.term_groundings(conn, [party]) == []
