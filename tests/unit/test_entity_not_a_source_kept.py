# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 3c7e9a14-52d8-4b0f-a6e1-8f2b7d4c9e05
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281 (amended 2026-12-08, NOT A SOURCE IS KEPT): setting a column Not a source records that
choice as a withdrawn grounding for the entity, not as the absence of one. A withdrawn column is
never an attribute of the entity and never feeds its build, even on a table of the entity's Class,
until a person grounds it again. A column nobody has decided on keeps the earlier rule, so a Class
table's other columns are still attributes. A real control plane (embedded PostgreSQL) and a build
on DuckDB."""

# Requirements: REQ-2281

from __future__ import annotations

import pytest
from sqlalchemy import select

from provisa.core.schema_org import entity_groundings
from provisa.entities import groundings, store
from provisa.entities.model import WITHDRAWN_ROLE
from tests.unit.test_entity_attributes_from_term import (
    _attributes,
    _built_values,
    _conn,
    _pets,
    _source_db,
)


def _columns(rows: list[dict]) -> set[tuple[str, str]]:
    return {(r["table_name"], r["column_name"]) for r in rows}


async def _stored_role(conn, table_id: int, column: str) -> str | None:
    return (
        await conn.execute_core(
            select(entity_groundings.c.role).where(
                (entity_groundings.c.table_id == table_id)
                & (entity_groundings.c.column_name == column)
            )
        )
    ).scalar()


@pytest.mark.asyncio
async def test_a_confirmed_column_set_not_a_source_is_kept_withdrawn(control_plane):
    async with _conn(control_plane) as conn:
        ids = await _pets(conn)
        await groundings.confirm_role(
            conn, ids["pets"], "color", role="name", key_space=None, by="s"
        )
        await store.create_entity(conn, ids["pet"], by="s")
        assert await groundings.remove_role(conn, ids["pets"], "color", by="s") is True
        stored = await _stored_role(conn, ids["pets"], "color")
        attributes = await groundings.entity_attributes(conn, ids["pet"])
        sources = await groundings.entity_sources(conn, "pet")
    assert stored == WITHDRAWN_ROLE
    # pets is a table of the pet Class, yet the withdrawn column comes back as no attribute.
    assert ("pets", "color") not in _columns(attributes)
    assert ("pets", "color") not in _columns(sources)
    assert ("pets", "pet_name") in _columns(sources)


@pytest.mark.asyncio
async def test_an_undecided_column_set_not_a_source_leaves_the_class_attributes(control_plane):
    async with _conn(control_plane) as conn:
        ids = await _pets(conn)
        await store.create_entity(conn, ids["pet"], by="s")
        # Undecided, color is an attribute of the pet Class (the earlier rule).
        assert await _attributes(conn, "pet") == {("pets", "color", "pet color", "most_complete")}
        assert await groundings.remove_role(conn, ids["pets"], "color", by="s") is True
        held = await _attributes(conn, "pet")
        sources = await groundings.entity_sources(conn, "pet")
    assert held == set()
    assert ("pets", "color") not in _columns(sources)


@pytest.mark.asyncio
async def test_a_withdrawn_column_feeds_no_build(control_plane):
    con = _source_db()
    async with _conn(control_plane) as conn:
        ids = await _pets(conn)
        await store.create_entity(conn, ids["pet"], by="s")
        await groundings.remove_role(conn, ids["pets"], "color", by="s")
        values = await _built_values(conn, con, "pet")
    assert values
    assert not {v for v in values if v[1] == "pet color" or v[2] in ("brown", "grey")}


@pytest.mark.asyncio
async def test_grounding_a_withdrawn_column_again_brings_it_back(control_plane):
    async with _conn(control_plane) as conn:
        ids = await _pets(conn)
        await store.create_entity(conn, ids["pet"], by="s")
        await groundings.remove_role(conn, ids["pets"], "color", by="s")
        await groundings.confirm_role(
            conn, ids["pets"], "color", role="name", key_space=None, by="s"
        )
        stored = await _stored_role(conn, ids["pets"], "color")
        sources = await groundings.entity_sources(conn, "pet")
        withdrawn = await groundings.withdrawn_columns(conn, ids["pet"])
    assert stored == "name"
    assert withdrawn == set()
    assert [s["role"] for s in sources if s["column_name"] == "color"] == ["name"]


@pytest.mark.asyncio
async def test_the_grounding_list_reports_a_withdrawn_column(control_plane):
    from provisa.api.admin.entities_router import _term_listing

    async with _conn(control_plane) as conn:
        ids = await _pets(conn)
        await store.create_entity(conn, ids["pet"], by="s")
        before = await _term_listing(conn, ids["pet"], None)
        await groundings.remove_role(conn, ids["pets"], "color", by="s")
        after = await _term_listing(conn, ids["pet"], None)

    def color(listing: dict) -> dict:
        [row] = [g for g in listing["groundings"] if g["column_name"] == "color"]
        return row

    assert color(before)["not_a_source"] == "role_unconfirmed"
    assert (color(after)["role"], color(after)["source"], color(after)["not_a_source"]) == (
        None,
        False,
        "withdrawn",
    )


@pytest.mark.asyncio
async def test_a_column_grounded_to_no_term_has_nothing_to_withdraw(control_plane):
    async with _conn(control_plane) as conn:
        ids = await _pets(conn)
        assert await groundings.remove_role(conn, ids["pets"], "tag_code", by="s") is False
        assert await _stored_role(conn, ids["pets"], "tag_code") is None
