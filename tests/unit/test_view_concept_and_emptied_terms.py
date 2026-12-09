# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 3f6a2d81-7c4e-4b19-a5d0-e82c9b17f463
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2141 (amended 2026-12-08, VIEW CONCEPT AND EMPTIED TERMS).

- A view's class concept is named from its business name the way a table's is: the view_ prefix
  its registered name carries is not part of the concept (view_slowest_pages proposes "slowest
  page").
- First registration tags no column that a relationship in the configuration being registered
  makes a foreign key.
- When a column's ref moves onto its table's Class, a draft term table sync derived that is left
  grounding nothing is removed; a curated or approved term is never removed this way.

A real tenant DB through the table repository, the tag repository and the configuration apply.
"""

# Requirements: REQ-2141

from __future__ import annotations

import contextlib
from typing import Any

import pytest
from sqlalchemy import insert, select

from provisa.core.class_identifiers import IDENTIFIER_TAG
from provisa.core.models import Column, Table, TagAssignment
from provisa.core.repositories import glossary as glossary_repo
from provisa.core.repositories import table as table_repo
from provisa.core.repositories import tag as tag_repo
from provisa.core.schema_org import (
    domains,
    glossary_term_refs,
    glossary_terms,
    registered_tables,
    sources,
    tag_assignments,
)

pytestmark = pytest.mark.asyncio


@contextlib.asynccontextmanager
async def _conn(control_plane):
    async with control_plane.org().acquire() as conn:
        await conn.execute_core(insert(domains).values(id="shop", description=""))
        await conn.execute_core(insert(sources).values(id="__derived__", type="trino"))
        yield conn


async def _term_names(conn) -> set[str]:
    return {r.name for r in (await conn.execute_core(select(glossary_terms.c.name))).fetchall()}


async def _class_name(conn, table_id: int) -> str:
    row = (
        await conn.execute_core(
            select(glossary_terms.c.name)
            .join(registered_tables, registered_tables.c.class_term_id == glossary_terms.c.id)
            .where(registered_tables.c.id == table_id)
        )
    ).fetchone()
    assert row is not None, "the table has no Class"
    return row.name


async def _ref_term(conn, table_id: int, column: str) -> str:
    row = (
        await conn.execute_core(
            select(glossary_terms.c.name)
            .join(glossary_term_refs, glossary_term_refs.c.term_id == glossary_terms.c.id)
            .where(
                glossary_term_refs.c.table_id == table_id,
                glossary_term_refs.c.column_name == column,
            )
        )
    ).fetchone()
    assert row is not None, f"{column} holds no ref"
    return row.name


# --- a view's concept --------------------------------------------------------------------------


def test_a_views_business_name_drops_its_registered_prefix():
    from provisa.core.glossary import table_business_name

    assert table_business_name(None, "view_slowest_pages", view=True) == "slowest_pages"
    # a table is named as it is registered, prefix or not
    assert table_business_name(None, "view_counts", view=False) == "view_counts"
    # an alias is the business name of either
    assert table_business_name("pages", "view_slowest_pages", view=True) == "pages"


async def test_a_keyed_view_proposes_its_concept_without_the_view_prefix(control_plane):
    async with _conn(control_plane) as conn:
        view_id = await table_repo.upsert(
            conn,
            Table(
                source_id="__derived__",
                domain_id="shop",
                schema_name="views",
                table_name="view_slowest_pages",
                view_sql="SELECT 'r' AS request_id, 1.0 AS page_ms",
                columns=[
                    Column(
                        name="request_id", data_type="varchar", visible_to=[], is_primary_key=True
                    ),
                    Column(name="page_ms", data_type="double", visible_to=[]),
                ],
            ),
        )
        assert await _class_name(conn, view_id) == "slowest page"
        assert not [n for n in await _term_names(conn) if n.startswith("view ")]


# --- first registration and the configuration's foreign keys -----------------------------------


def _raw() -> dict[str, Any]:
    role = {"capabilities": [], "domain_access": ["shop"]}
    return {
        "sources": [
            {"id": "logs", "type": "postgresql", "host": "h", "port": 5432, "database": "d"}
        ],
        "domains": [{"id": "shop"}],
        "roles": [{"id": "log_reader", "description": "Reads.", **role}],
        "tables": [
            {
                "source_id": "logs",
                "domain_id": "shop",
                "schema": "public",
                "table": "requests",
                "columns": [
                    {
                        "name": "request_id",
                        "data_type": "varchar",
                        "is_primary_key": True,
                        "visible_to": ["log_reader"],
                    },
                ],
            },
            {
                "source_id": "logs",
                "domain_id": "shop",
                "schema": "public",
                "table": "db_log",
                "columns": [
                    {
                        "name": "id",
                        "data_type": "integer",
                        "is_primary_key": True,
                        "visible_to": ["log_reader"],
                    },
                    {
                        "name": "application_name",
                        "data_type": "varchar",
                        "visible_to": ["log_reader"],
                    },
                    {"name": "host_name", "data_type": "varchar", "visible_to": ["log_reader"]},
                ],
            },
        ],
        "relationships": [
            {
                "id": "db-log-to-request",
                "cardinality": "many-to-one",
                "source_table_id": "db_log",
                "source_column": "application_name",
                "target_table_id": "requests",
                "target_column": "request_id",
            }
        ],
    }


async def test_first_registration_tags_no_foreign_key_of_the_configs_relationships(
    control_plane, monkeypatch
):
    from provisa.core import secrets_providers, secrets_store
    from provisa.core.config_loader import apply_config, parse_config_dict

    monkeypatch.setattr(secrets_providers, "_many_organisations", lambda: False)

    @contextlib.asynccontextmanager
    async def _unbound():
        yield

    monkeypatch.setattr(secrets_store, "bound_to_request_org", _unbound)
    async with control_plane.org().acquire() as conn:
        await apply_config(parse_config_dict(_raw()), conn)
        db_log = (
            await conn.execute_core(
                select(registered_tables.c.id).where(registered_tables.c.table_name == "db_log")
            )
        ).scalar_one()
        tagged = {
            r.column_name
            for r in (
                await conn.execute_core(
                    select(tag_assignments.c.column_name).where(
                        tag_assignments.c.table_id == db_log,
                        tag_assignments.c.base_tag_id == IDENTIFIER_TAG,
                    )
                )
            ).fetchall()
        }
    # host_name is a soft identifier the first registration tags; application_name is the foreign
    # key of db-log-to-request, mechanical, and never tagged
    assert tagged == {"host_name"}


# --- a term a ref leaves for its table's Class -------------------------------------------------


def _events() -> Table:
    return Table(
        source_id="__derived__",
        domain_id="shop",
        schema_name="s",
        table_name="events",
        view_sql="SELECT 1",
        columns=[
            Column(name="id", data_type="integer", visible_to=[], is_primary_key=True),
            Column(name="channel", data_type="varchar", visible_to=[]),
        ],
    )


async def _identify_channel(conn, table_id: int) -> None:
    await tag_repo.assign(
        conn,
        TagAssignment(
            tag_id=IDENTIFIER_TAG, object_type="column", table_id=table_id, column_name="channel"
        ),
    )


async def test_a_draft_term_a_ref_leaves_for_its_tables_class_is_removed(control_plane):
    async with _conn(control_plane) as conn:
        table_id = await table_repo.upsert(conn, _events())
        assert await _ref_term(conn, table_id, "channel") == "channel"
        await _identify_channel(conn, table_id)
        assert await _ref_term(conn, table_id, "channel") == "event"
        assert "channel" not in await _term_names(conn)


async def test_a_curated_term_a_ref_leaves_for_its_tables_class_is_kept(control_plane):
    async with _conn(control_plane) as conn:
        table_id = await table_repo.upsert(conn, _events())
        term_id = (
            await conn.execute_core(
                select(glossary_terms.c.id).where(glossary_terms.c.name == "channel")
            )
        ).scalar_one()
        await glossary_repo.set_definition(conn, term_id, "Where an event came in.")
        await glossary_repo.approve_term(conn, term_id, by="steward")
        await _identify_channel(conn, table_id)
        # the curator's term keeps its column, as a curated column term does
        assert await _ref_term(conn, table_id, "channel") == "channel"
        assert "channel" in await _term_names(conn)
