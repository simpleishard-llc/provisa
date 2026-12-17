# Copyright (c) 2026 Kenneth Stott
# Canary: 2d7f5a93-1c4e-4b08-9e6a-f38b0c2d7a51
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A library documents or sections table is never an entity's source (REQ-2281, amended
2026-12-16): Make entity refuses, by name, a term whose only grounding is a library table; a
grounding on one takes no role and is not listed; and it never feeds an entity's canonical record,
even beside the term's data groundings. A real control plane (embedded PostgreSQL) through the
entities store.

The model: domain crm's library sections table (as the library registers it) and a customers table
of crm.
"""

# Requirements: REQ-2281

from __future__ import annotations

import pytest
from sqlalchemy import insert, select

from provisa.core.models import DERIVED_SOURCE_ID
from provisa.core.schema_org import (
    domains,
    glossary_term_refs,
    registered_tables,
    sources,
    table_columns,
)
from provisa.entities import groundings, store
from provisa.entities.model import EntityRefused
from provisa.reference_library import domain_tables as dt
from tests.unit.test_entities_store import _conn, _table, _term

DOMAIN = "crm"


async def _library_sections(conn) -> int:
    """Domain crm's sections table, registered as the library registers it."""
    if (
        await conn.execute_core(select(domains.c.id).where(domains.c.id == DOMAIN))
    ).first() is None:
        await conn.execute_core(insert(domains).values(id=DOMAIN))
    held = select(sources.c.id).where(sources.c.id == DERIVED_SOURCE_ID)
    if (await conn.execute_core(held)).first() is None:
        await conn.execute_core(insert(sources).values(id=DERIVED_SOURCE_ID, type="postgresql"))
    table_id = await conn.insert_returning(
        registered_tables,
        {
            "source_id": DERIVED_SOURCE_ID,
            "domain_id": DOMAIN,
            "schema_name": dt.VIEW_SCHEMA,
            "table_name": dt.table_name(dt.SECTIONS, DOMAIN),
            "view_sql": dt.view_sql(dt.SECTIONS, DOMAIN),
        },
        returning="id",
    )
    for name, data_type in dt.SECTION_COLUMNS:
        await conn.execute_core(
            insert(table_columns).values(
                table_id=table_id,
                column_name=name,
                data_type=data_type,
                is_primary_key=name == "id",
            )
        )
    return table_id


async def _ground(conn, term_id: int, table_id: int, column: str) -> None:
    await conn.execute_core(
        insert(glossary_term_refs).values(term_id=term_id, table_id=table_id, column_name=column)
    )


@pytest.mark.asyncio
async def test_a_term_grounded_only_on_a_library_table_is_refused_by_name(control_plane):
    async with _conn(control_plane) as conn:
        sections = await _library_sections(conn)
        term_id = await _term(conn, "beneficial owner")
        await _ground(conn, term_id, sections, "heading")
        with pytest.raises(EntityRefused) as refused:
            await store.create_entity(conn, term_id, by="steward")
    assert refused.value.code == "entity.library_grounding_only"
    assert refused.value.params["term"] == "beneficial owner"
    assert refused.value.params["tables"] == dt.table_name(dt.SECTIONS, DOMAIN)
    assert "Ground it to a table that holds its records first" in str(refused.value)


@pytest.mark.asyncio
async def test_a_library_table_takes_no_role_and_is_not_listed(control_plane):
    async with _conn(control_plane) as conn:
        sections = await _library_sections(conn)
        term_id = await _term(conn, "beneficial owner")
        await _ground(conn, term_id, sections, "heading")
        with pytest.raises(EntityRefused) as refused:
            await groundings.confirm_role(
                conn, sections, "heading", role="name", key_space=None, by="steward"
            )
        listed = await groundings.term_groundings(conn, [term_id])
    assert refused.value.code == "entity.library_table_source"
    assert refused.value.params["table"] == dt.table_name(dt.SECTIONS, DOMAIN)
    assert listed == []


@pytest.mark.asyncio
async def test_a_library_table_never_feeds_the_canonical_record(control_plane):
    async with _conn(control_plane) as conn:
        sections = await _library_sections(conn)
        term_id = await _term(conn, "party")
        customers = await _table(
            conn, "party_customers", (("id", "integer"), ("email", "varchar")), id="primary"
        )
        await _ground(conn, term_id, customers, "email")
        await groundings.confirm_role(
            conn, customers, "email", role="name", key_space=None, by="steward"
        )
        await _ground(conn, term_id, sections, "heading")
        # A role confirmed on the library column before this rule was in force feeds nothing.
        from provisa.core.schema_org import entity_groundings

        await conn.execute_core(
            insert(entity_groundings).values(
                table_id=sections,
                column_name="heading",
                term_id=term_id,
                role="name",
                confirmed_by="steward",
            )
        )
        await store.create_entity(conn, term_id, by="steward")
        fed = await groundings.entity_sources(conn, "party")
    assert {(s["table_id"], s["column_name"]) for s in fed} == {(customers, "email")}
