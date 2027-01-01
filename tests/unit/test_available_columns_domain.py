# Copyright (c) 2026 Kenneth Stott
# Canary: 963b6507-3fa4-48cb-99eb-0bc752547ddd
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A derived view's columns are listed with the tags its registration supplies (REQ-1426,
REQ-2281). The derived source is typed like any other in a running server, and what it supplies
goes by the view's domain and alias (an entity view is named by them), which its registration
states. The listing asked without them, so it raised for every derived view."""

# Requirements: REQ-1426, REQ-1923, REQ-2281

from __future__ import annotations

from contextlib import asynccontextmanager

import pytest
from sqlalchemy import insert

from provisa.api.admin import schema_query
from provisa.api.app import state
from provisa.core.models import DERIVED_SOURCE_ID
from provisa.core.repositories import table as table_repo
from provisa.core.schema_org import registered_tables, table_columns
from provisa.entities import served, views
from tests.unit.test_entity_machinery_technical import _pets, _views
from tests.unit.test_entity_owned_properties import _conn

pytestmark = pytest.mark.asyncio


@pytest.fixture
def listing(monkeypatch):
    """``resolve_available_columns_metadata`` for a derived view of a connection's control plane,
    the derived source typed as a schema build types it."""
    monkeypatch.setitem(state.source_types, DERIVED_SOURCE_ID, "derived")

    async def listed(conn, schema_name: str, table_name: str):
        class _Pool:
            @asynccontextmanager
            async def acquire(self):
                yield conn

        monkeypatch.setattr("provisa.api.app.state.model_db", _Pool())
        return await schema_query.resolve_available_columns_metadata(
            DERIVED_SOURCE_ID, schema_name, table_name
        )

    return listed


async def test_a_persons_view_lists_its_typed_columns_and_no_tag(control_plane, listing):
    async with _conn(control_plane) as conn:
        await _pets(conn)
        view = await conn.insert_returning(
            registered_tables,
            {
                "source_id": DERIVED_SOURCE_ID,
                "domain_id": "pet_store",
                "schema_name": "views",
                "table_name": "dim_pet",
            },
            returning="id",
        )
        for name, data_type in (("id", "bigint"), ("name", "varchar")):
            await conn.execute_core(
                insert(table_columns).values(table_id=view, column_name=name, data_type=data_type)
            )
        columns = await listing(conn, "views", "dim_pet")
    assert [(c.name, c.data_type, c.supplied_tags) for c in columns] == [
        ("id", "bigint", []),
        ("name", "varchar", []),
    ]


async def test_an_entity_views_columns_are_listed_technical(control_plane, listing):
    """A link view is known by its domain, a hub or values view by its alias."""
    async with _conn(control_plane) as conn:
        await _pets(conn)
        await views.sync(conn)
        registered = await _views(conn)
        kinds = {v.kind for v in registered.values()}
        assert kinds >= {served.HUB, served.LINKS, served.VALUES, served.GOLDEN}
        for table_id, view in registered.items():
            # A golden record's columns are its entity's, so its registration names them.
            names = (
                [c["column_name"] for c in await table_repo.load_columns(conn, table_id)]
                if view.kind == served.GOLDEN
                else [name for name, _ in view.columns]
            )
            columns = await listing(conn, view.schema_name, view.table_name)
            assert {c.name: c.supplied_tags for c in columns} == {n: ["technical"] for n in names}


async def test_a_view_not_registered_lists_none(control_plane, listing):
    async with _conn(control_plane) as conn:
        assert await listing(conn, "views", "not_registered") == []
