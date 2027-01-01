# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 5f0c9e27-8a4b-4d1e-b6c3-2e7a91d4f058
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281: an entity's hub, values, link and edge tables, registered as materialized views, are
the entity build's own output and system tables for term generation, as a domain's library tables
are (REQ-2282): no Class term for the table, no column term for its columns. A hub registered
while its entity's term shares its name would otherwise be grounded in that term, and its build
columns (display_name, hub_key ...) published as Property terms of an ontology Class beside the
hub's own. A real control plane (embedded PostgreSQL) through the table and glossary
repositories."""

# Requirements: REQ-2281

from __future__ import annotations

from contextlib import asynccontextmanager

import pytest
from sqlalchemy import insert, select

from provisa.core.repositories import glossary as glossary_repo
from provisa.core.repositories import table as table_repo
from provisa.core.schema_org import (
    domains,
    glossary_term_refs,
    glossary_terms,
    registered_tables,
    sources,
)
from provisa.entities import served
from provisa.entities.views import _registration

ENTITY = "lei"
SOURCE_DOMAIN = "gleif"


@asynccontextmanager
async def _conn(control_plane):
    with control_plane.engine().begin() as c:
        c.exec_driver_sql('SET LOCAL search_path TO "org_default"')
        c.execute(insert(domains).values(id=SOURCE_DOMAIN, description=""))
        c.execute(insert(sources).values(id="__derived__", type="postgresql"))
    async with control_plane.org().acquire() as conn:
        yield conn


def _view(kind: str) -> served.ServedTable:
    if kind == served.PAIRS:  # named by its two domains, a table of the first
        return served.pair_table(SOURCE_DOMAIN, "sales")
    key = SOURCE_DOMAIN if kind in (served.LINKS, served.EDGES) else ENTITY
    return served.entity_view(kind, key)


async def _register(conn, kind: str) -> int:
    table_id = await table_repo.upsert(conn, _registration(_view(kind), "SELECT 1", []))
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


@pytest.mark.parametrize("kind", served.KINDS)
async def test_an_entity_view_gets_no_class_or_column_terms(control_plane, kind):
    async with _conn(control_plane) as conn:
        table_id = await _register(conn, kind)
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


async def test_a_hub_is_not_grounded_in_its_entitys_term(control_plane):
    async with _conn(control_plane) as conn:
        # The entity's own term, of the Entities domain, as an entity's creation makes it.
        term = await conn.insert_returning(
            glossary_terms,
            {"name": ENTITY, "definition": "A legal entity, by its LEI"},
            returning="id",
        )
        hub = await _register(conn, served.HUB)
        assert await _class_term(conn, hub) is None
        assert await _ref_columns(conn, hub) == set()
        assert await _term_names(conn) == {ENTITY}
        assert term is not None
