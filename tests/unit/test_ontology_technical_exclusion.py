# Copyright (c) 2026 Kenneth Stott
# Canary: a41c7e02-5d98-4b36-8f1e-2c70b9d4e613
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""REQ-1387 (THE TECHNICAL TAG EXCLUDES): a column tagged technical is excluded from the ontology.

A real tenant DB through the table repository and the tag repository: the exclusion rides the
two write paths that can change it -- registration (seeding) and the tag assignment itself.
"""

# Requirements: REQ-1387

from __future__ import annotations

from contextlib import asynccontextmanager

import pytest
from sqlalchemy import insert, select

from provisa.core.models import Column, Table, TagAssignment
from provisa.core.ontology_exclusion import excluded_columns
from provisa.core.repositories import glossary as glossary_repo
from provisa.core.repositories import table as table_repo
from provisa.core.repositories import tag as tag_repo
from provisa.core.schema_org import domains, glossary_term_refs, sources


@asynccontextmanager
async def _conn(control_plane):
    with control_plane.engine().begin() as c:
        c.exec_driver_sql('SET LOCAL search_path TO "org_default"')
        c.execute(insert(domains).values(id="d", description=""))
        c.execute(insert(sources).values(id="__derived__", type="postgresql"))
    async with control_plane.org().acquire() as conn:
        yield conn


def _tbl(columns: list[str]) -> Table:
    return Table(
        source_id="__derived__",
        domain_id="d",
        schema_name="s",
        table_name="orders",
        columns=[Column(name=c, data_type="text", visible_to=[]) for c in columns],
        view_sql="SELECT 1",
    )


def _technical(table_id: int, column: str) -> TagAssignment:
    return TagAssignment(
        tag_id="technical", object_type="column", table_id=table_id, column_name=column
    )


async def _refs(conn, table_id: int) -> set[str]:
    rows = (
        await conn.execute_core(
            select(glossary_term_refs.c.column_name).where(
                glossary_term_refs.c.table_id == table_id
            )
        )
    ).fetchall()
    return {r.column_name for r in rows}


async def _term_of(conn, table_id: int, column: str) -> dict | None:
    return await glossary_repo.get_term_by_ref(conn, table_id, column)


async def _term_names(conn) -> set[str]:
    return {t["name"] for t in await glossary_repo.list_terms(conn)}


@pytest.mark.asyncio
async def test_a_technical_column_seeds_no_term_and_holds_no_ref(control_plane):
    async with _conn(control_plane) as conn:
        table_id = await table_repo.upsert(conn, _tbl(["order_total"]))
        await tag_repo.assign(conn, _technical(table_id, "row_hash"))
        await table_repo.upsert(conn, _tbl(["order_total", "row_hash"]))
        assert await excluded_columns(conn, table_id) == {"row_hash"}
        assert await _refs(conn, table_id) == {"order_total"}
        assert await _term_of(conn, table_id, "row_hash") is None
        assert not any("row hash" in n for n in await _term_names(conn))


@pytest.mark.asyncio
async def test_tagging_an_existing_column_removes_its_ref_and_its_term(control_plane):
    async with _conn(control_plane) as conn:
        # REQ-2141 (FIRST REGISTRATION TAGS): a column a later sync adds is not tagged, so
        # load_ts holds a term until a person tags it.
        table_id = await table_repo.upsert(conn, _tbl(["order_total"]))
        await table_repo.upsert(conn, _tbl(["order_total", "load_ts"]))
        term = await _term_of(conn, table_id, "load_ts")
        assert term is not None
        await tag_repo.assign(conn, _technical(table_id, "load_ts"))
        assert await _refs(conn, table_id) == {"order_total"}
        assert not await glossary_repo.term_exists(conn, term["id"])


@pytest.mark.asyncio
async def test_an_excluded_column_is_in_no_approval_queue_and_not_counted(control_plane):
    async with _conn(control_plane) as conn:
        # REQ-2141 (FIRST REGISTRATION TAGS): a column a later sync adds is not tagged, so
        # load_ts holds a term until a person tags it.
        table_id = await table_repo.upsert(conn, _tbl(["order_total"]))
        await table_repo.upsert(conn, _tbl(["order_total", "load_ts"]))
        term = await _term_of(conn, table_id, "load_ts")
        assert term is not None
        await glossary_repo.set_definition(conn, term["id"], "When the row loaded")
        assert term["id"] in await glossary_repo.bulk_approvable(conn)
        await tag_repo.assign(conn, _technical(table_id, "load_ts"))
        assert term["id"] not in await glossary_repo.bulk_approvable(conn)
        summary = await glossary_repo.stewardship_summary(conn)
        listed = {t["term_id"] for k in summary.values() for t in k}
        assert term["id"] not in listed
        assert await _refs(conn, table_id) == {"order_total"}


@pytest.mark.asyncio
async def test_an_excluded_column_is_not_an_attribute_of_its_table(control_plane):
    async with _conn(control_plane) as conn:
        table_id = await table_repo.upsert(conn, _tbl(["order_total", "load_ts"]))
        await tag_repo.assign(conn, _technical(table_id, "load_ts"))
        bound = {
            column
            for _, ref_table, column in await glossary_repo.bindings(conn)
            if ref_table == table_id and column is not None
        }
        assert bound == {"order_total"}


@pytest.mark.asyncio
async def test_removing_the_tag_reverses_every_effect(control_plane):
    async with _conn(control_plane) as conn:
        table_id = await table_repo.upsert(conn, _tbl(["order_total", "load_ts"]))
        await tag_repo.assign(conn, _technical(table_id, "load_ts"))
        assert await _refs(conn, table_id) == {"order_total"}
        removed = await tag_repo.unassign(conn, "technical", f"column:{table_id}:load_ts", "column")
        assert removed
        assert await excluded_columns(conn, table_id) == frozenset()
        assert await _refs(conn, table_id) == {"order_total", "load_ts"}
        assert await _term_of(conn, table_id, "load_ts") is not None
