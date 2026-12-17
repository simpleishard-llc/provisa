# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 9b4e2d71-3c58-4a06-b1f7-5e8d0c2a6f93
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2282 (amended 2026-12-16): a domain's library documents and sections tables get no
automatic terms -- no Class term for the table, no column term for its columns. They are
Provisa's own and are system tables for term generation. An ordinary table of the same domain
still derives its terms, and what a steward made by hand on a library table stays. A real control
plane (embedded PostgreSQL) through the table and glossary repositories."""

# Requirements: REQ-2282

from __future__ import annotations

from contextlib import asynccontextmanager

import pytest
from sqlalchemy import insert, select, update

from provisa.core.models import Column, Table
from provisa.core.repositories import glossary as glossary_repo
from provisa.core.repositories import table as table_repo
from provisa.core.schema_org import (
    domains,
    glossary_term_refs,
    glossary_terms,
    registered_tables,
    sources,
)
from provisa.reference_library import domain_tables

DOMAIN = "sales"


@asynccontextmanager
async def _conn(control_plane):
    with control_plane.engine().begin() as c:
        c.exec_driver_sql('SET LOCAL search_path TO "org_default"')
        c.execute(insert(domains).values(id=DOMAIN, description=""))
        c.execute(insert(sources).values(id="__derived__", type="postgresql"))
    async with control_plane.org().acquire() as conn:
        yield conn


async def _register_library(conn, kind: str) -> int:
    table_id = await table_repo.upsert(conn, domain_tables._table(kind, DOMAIN))
    assert table_id is not None
    return table_id


async def _register_ordinary(conn) -> int:
    table_id = await table_repo.upsert(
        conn,
        Table(
            source_id="__derived__",
            domain_id=DOMAIN,
            schema_name="s",
            table_name="invoices",
            columns=[
                Column(name="id", data_type="integer", visible_to=[], is_primary_key=True),
                Column(name="amount_due", data_type="integer", visible_to=[]),
                Column(name="billing_city", data_type="varchar", visible_to=[]),
            ],
            view_sql="SELECT 1",
        ),
    )
    assert table_id is not None
    return table_id


async def _ref_columns(conn, table_id: int) -> set[str]:
    rows = (
        await conn.execute_core(
            select(glossary_term_refs.c.column_name).where(
                glossary_term_refs.c.table_id == table_id
            )
        )
    ).fetchall()
    return {r.column_name for r in rows}


async def _class_term(conn, table_id: int) -> int | None:
    return (
        await conn.execute_core(
            select(registered_tables.c.class_term_id).where(registered_tables.c.id == table_id)
        )
    ).scalar_one()


async def _term_names(conn) -> set[str]:
    rows = (await conn.execute_core(select(glossary_terms.c.name))).fetchall()
    return {r.name for r in rows}


@pytest.mark.parametrize("kind", [domain_tables.DOCUMENTS, domain_tables.SECTIONS])
async def test_library_table_gets_no_class_or_column_terms(control_plane, kind):
    async with _conn(control_plane) as conn:
        table_id = await _register_library(conn, kind)
        assert await glossary_repo.library_table(conn, table_id)
        assert await _ref_columns(conn, table_id) == set()
        assert await _class_term(conn, table_id) is None
        assert await _term_names(conn) == set()
        # A resync, as a tag change or a relationship runs, derives nothing either.
        await glossary_repo.resync_table_refs(conn, table_id)
        await glossary_repo.rehome_keys(conn, {table_id})
        assert await _ref_columns(conn, table_id) == set()
        assert await _class_term(conn, table_id) is None
        assert await _term_names(conn) == set()


async def test_ordinary_table_still_gets_its_terms(control_plane):
    async with _conn(control_plane) as conn:
        await _register_library(conn, domain_tables.DOCUMENTS)
        await _register_library(conn, domain_tables.SECTIONS)
        table_id = await _register_ordinary(conn)
        assert not await glossary_repo.library_table(conn, table_id)
        assert await _ref_columns(conn, table_id) == {"id", "amount_due", "billing_city"}
        assert await _class_term(conn, table_id) is not None


async def test_a_stewards_work_on_a_library_table_stays(control_plane):
    async with _conn(control_plane) as conn:
        table_id = await _register_library(conn, domain_tables.SECTIONS)
        # A Class a steward grounds by hand.
        cls = await conn.insert_returning(
            glossary_terms,
            {"name": "policy section", "definition": "A passage of a policy."},
            returning="id",
        )
        await glossary_repo.ground_table(conn, cls, table_id)
        # A column ref on a term a steward curated (a definition is a steward's work).
        heading = await conn.insert_returning(
            glossary_terms,
            {"name": "section heading", "definition": "The heading over a passage."},
            returning="id",
        )
        await conn.execute_core(
            insert(glossary_term_refs).values(
                term_id=heading, table_id=table_id, column_name="heading"
            )
        )
        # A ref the system derived before, on a blank draft, departs.
        draft = await conn.insert_returning(glossary_terms, {"name": "ordinal"}, returning="id")
        await conn.execute_core(
            insert(glossary_term_refs).values(
                term_id=draft, table_id=table_id, column_name="ordinal"
            )
        )
        await glossary_repo.resync_table_refs(conn, table_id)
        assert await _class_term(conn, table_id) == cls
        assert await _ref_columns(conn, table_id) == {"heading"}
        assert {"policy section", "section heading"} <= await _term_names(conn)
        assert "ordinal" not in await _term_names(conn)


async def test_a_class_the_system_derived_before_is_withdrawn(control_plane):
    async with _conn(control_plane) as conn:
        table_id = await _register_library(conn, domain_tables.DOCUMENTS)
        draft = await conn.insert_returning(
            glossary_terms, {"name": "library document"}, returning="id"
        )
        await conn.execute_core(
            update(registered_tables)
            .where(registered_tables.c.id == table_id)
            .values(class_term_id=draft, class_term_derived=True)
        )
        await glossary_repo.resync_table_refs(conn, table_id)
        assert await _class_term(conn, table_id) is None
        assert "library document" not in await _term_names(conn)
