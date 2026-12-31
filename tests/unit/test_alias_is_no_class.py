# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 7db6ba85-3f57-43f4-bfc5-d0a16e18590c
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2141 (A SQL ALIAS IS NO CLASS): a table's Class is proposed from the name it was registered
under. Editing its alias later gives it no Class, changes none and takes none away, at that save
or at any later sync, and a table and a Class may have the same name.
"""

# Requirements: REQ-2141

from __future__ import annotations

import contextlib

import pytest
from sqlalchemy import insert, select

from provisa.core.models import Column, Table
from provisa.core.repositories import glossary as glossary_repo
from provisa.core.repositories import table as table_repo
from provisa.core.schema_org import domains, glossary_terms, registered_tables, sources

pytestmark = pytest.mark.asyncio


@contextlib.asynccontextmanager
async def _conn(control_plane):
    async with control_plane.org().acquire() as conn:
        await conn.execute_core(insert(domains).values(id="shop", description=""))
        await conn.execute_core(insert(sources).values(id="crm", type="postgresql"))
        await conn.execute_core(insert(sources).values(id="__derived__", type="trino"))
        yield conn


def _table(name: str, alias: str | None = None, **kw) -> Table:
    return Table(
        source_id="__derived__" if "view_sql" in kw else "crm",
        domain_id="shop",
        schema_name="public",
        table_name=name,
        alias=alias,
        columns=[
            Column(name="id", visible_to=[], data_type="integer", is_primary_key=True),
            Column(name="label", visible_to=[], data_type="varchar"),
        ],
        **kw,
    )


async def _class(conn, table_id: int) -> str | None:
    return (
        await conn.execute_core(
            select(glossary_terms.c.name)
            .select_from(
                registered_tables.outerjoin(
                    glossary_terms, registered_tables.c.class_term_id == glossary_terms.c.id
                )
            )
            .where(registered_tables.c.id == table_id)
        )
    ).scalar_one()


async def test_a_view_renamed_to_a_classs_name_does_not_join_it(control_plane):
    async with _conn(control_plane) as conn:
        party = await table_repo.upsert(conn, _table("party"))
        # derived by lineage from party, it joins the Class of its own name's concept, or none
        sql = "SELECT id, label FROM shop.party"
        view = await table_repo.upsert(conn, _table("party1", view_sql=sql))
        assert await _class(conn, party) == "party"
        assert await _class(conn, view) is None

        await table_repo.upsert(conn, _table("party1", "party_copy_by_id", view_sql=sql))
        await table_repo.upsert(conn, _table("party1", "parties", view_sql=sql))
        assert await _class(conn, view) is None
        # nor at any later sync, where a table without a Class is asked for one again
        await table_repo.upsert(conn, _table("party1", "parties", view_sql=sql))
        await glossary_repo.resync_table_refs(conn, view)
        assert await _class(conn, view) is None


async def test_a_table_keeps_its_class_when_its_alias_changes(control_plane):
    async with _conn(control_plane) as conn:
        table = await table_repo.upsert(conn, _table("customers"))
        assert await _class(conn, table) == "customer"
        await table_repo.upsert(conn, _table("customers", "clients"))
        assert await _class(conn, table) == "customer"


async def test_an_ungrounded_table_goes_back_to_the_class_of_its_first_name(control_plane):
    async with _conn(control_plane) as conn:
        table = await table_repo.upsert(conn, _table("customers"))
        await table_repo.upsert(conn, _table("customers", "clients"))
        [held] = (
            await conn.execute_core(
                select(registered_tables.c.class_term_id).where(registered_tables.c.id == table)
            )
        ).scalars()
        assert await glossary_repo.unground_table(conn, held, table)
        assert await _class(conn, table) == "customer"


async def test_a_first_registration_proposes_from_its_alias(control_plane):
    async with _conn(control_plane) as conn:
        table = await table_repo.upsert(conn, _table("tbl_cst_01", "customers"))
        assert await _class(conn, table) == "customer"
        await table_repo.upsert(conn, _table("tbl_cst_01", "clients"))
        assert await _class(conn, table) == "customer"
