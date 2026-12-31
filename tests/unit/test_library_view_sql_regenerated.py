# Copyright (c) 2026 Kenneth Stott
# Canary: 6ee19dcb-3586-4ef6-bec2-203cdbb2201a
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281 (amended 2026-12-29, A GENERATED VIEW'S SQL IS NOT EDITED), REQ-2282: a library table
whose stored definition is not the one Provisa generates, as a file or another environment's model
may bring it, is given that definition, and keeps its access and its removal."""

# Requirements: REQ-2281, REQ-2282

from __future__ import annotations

import pytest
from sqlalchemy import select, update

from provisa.core.models import DERIVED_SOURCE_ID, Column, Table
from provisa.core.repositories import table as table_repo
from provisa.core.schema_org import registered_tables, table_columns
from provisa.reference_library import domain_tables
from tests.unit.test_library_domain_tables import db  # noqa: F401

STALE = "SELECT 1 AS id"


@pytest.fixture
def wanted(monkeypatch):
    """The domains a kept document relates to: ``a``."""

    async def needing(conn) -> set[str]:
        return {"a"}

    monkeypatch.setattr(domain_tables, "domains_needing_tables", needing)


async def _registered(conn) -> int:
    """Domain a's documents table, registered by the library, read by one role a steward chose."""
    assert await domain_tables.sync(conn)
    table_id = (await domain_tables.registered(conn))[(domain_tables.DOCUMENTS, "a")]
    await conn.execute_core(
        update(table_columns)
        .where(table_columns.c.table_id == table_id)
        .values(visible_to=["auditor"])
    )
    return table_id


async def _stale(conn, table_id: int) -> None:
    await conn.execute_core(
        update(registered_tables).where(registered_tables.c.id == table_id).values(view_sql=STALE)
    )


async def _row(conn, table_id: int):
    return (
        await conn.execute_core(select(registered_tables).where(registered_tables.c.id == table_id))
    ).one()


async def _readers(conn, table_id: int) -> set[tuple[str, ...]]:
    rows = await conn.execute_core(
        select(table_columns.c.visible_to).where(table_columns.c.table_id == table_id)
    )
    return {tuple(r.visible_to) for r in rows.fetchall()}


async def test_a_stale_definition_is_written_again_and_the_access_kept(db, wanted):  # noqa: F811
    async with db.acquire() as conn:
        table_id = await _registered(conn)
        await _stale(conn, table_id)
        assert await domain_tables.sync(conn)
        row = await _row(conn, table_id)
        assert row.view_sql == domain_tables.view_sql(domain_tables.DOCUMENTS, "a")
        assert await _readers(conn, table_id) == {("auditor",)}
        # Settled: nothing is written when nothing differs.
        assert not await domain_tables.sync(conn)


async def test_a_removed_table_with_a_stale_definition_stays_removed(db, wanted):  # noqa: F811
    async with db.acquire() as conn:
        table_id = await _registered(conn)
        await _stale(conn, table_id)
        await conn.execute_core(
            update(registered_tables).where(registered_tables.c.id == table_id).values(retired=True)
        )
        await domain_tables.sync(conn)
        assert (await _row(conn, table_id)).retired


async def test_a_persons_view_is_not_written_over(db, wanted):  # noqa: F811
    async with db.acquire() as conn:
        await _registered(conn)
        mine = await table_repo.upsert(
            conn,
            Table(
                source_id=DERIVED_SOURCE_ID,
                domain_id="a",
                schema_name="views",
                table_name="my_documents",
                view_sql=STALE,
                columns=[Column(name="id", data_type="integer", visible_to=["auditor"])],
            ),
        )
        await domain_tables.sync(conn)
        assert (await _row(conn, mine)).view_sql == STALE
