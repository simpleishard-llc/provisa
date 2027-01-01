# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 5b8e1f37-46d2-4a9c-b0e7-2c93d6f8a154
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2141 (amended 2026-12-07, CLASSES AND PROPERTIES SHOWN): what a term's card lists. A
Property's Classes; a Class's Properties (its tables' attribute columns, never its keys or
identifiers) and its related Classes, from foreign identifiers in both directions. Only what the
reader may see is listed (REQ-2152). A real control plane (embedded PostgreSQL)."""

# Requirements: REQ-2141, REQ-2152

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest
from sqlalchemy import insert, update

from provisa.api.admin import glossary_router
from provisa.api.errors import ApiError
from provisa.core.schema_org import registered_tables, relationships
from tests.unit.test_entity_attributes_from_term import _conn, _pets, _ref, _table, _term


class _Reader:
    """Reads everything but what ``hidden`` names: a table id, a (table id, column), or the
    domains of a term."""

    def __init__(self, *hidden: object) -> None:
        self.hidden = set(hidden)

    def column(self, table_id: int, column: str | None) -> bool:
        return table_id not in self.hidden and (table_id, column) not in self.hidden

    def term(self, domains: set[str]) -> bool:
        return not (domains & cast("set[str]", self.hidden))


@pytest.fixture
def listed(control_plane, monkeypatch):
    """The route's answer for a term, as ``reader`` reads it."""
    monkeypatch.setattr(glossary_router, "_require_glossary_read", lambda request: None)
    monkeypatch.setattr(glossary_router, "require_active_org_id", lambda request: "acme")
    monkeypatch.setattr(glossary_router, "_authority", lambda request: None)

    async def _pool():
        return control_plane.org()

    monkeypatch.setattr(glossary_router, "_pool", _pool)

    async def read(term_id: int, reader: _Reader | None = None) -> dict:
        held = reader or _Reader()
        monkeypatch.setattr(
            "provisa.api.admin.read_rights.reader_for_request", lambda request: held
        )
        return await glossary_router.class_properties(cast(Any, SimpleNamespace()), term_id)

    return read


def _names(entries: list[dict]) -> list[str]:
    return [e["name"] if e["name"] is not None else e["column_name"] for e in entries]


async def _relate(conn, rel_id: str, source: int, column: str, target: int) -> None:
    await conn.execute_core(
        insert(relationships).values(
            relation_kind="related",
            id=rel_id,
            source_table_id=source,
            target_table_id=target,
            source_column=column,
            target_column="id",
            cardinality="many-to-one",
        )
    )


@pytest.mark.asyncio
async def test_a_class_lists_its_properties_and_no_identifier(control_plane, listed):
    async with _conn(control_plane) as conn:
        ids = await _pets(conn)
    found = await listed(ids["pet"])
    # id (key), owner_id (foreign identifier) and tag_code (identifier) are never Properties.
    assert _names(found["properties"]) == ["pet_name", "pet color"]
    assert [p["term_id"] for p in found["properties"]] == [None, ids["pet color"]]
    assert found["classes"] == []


@pytest.mark.asyncio
async def test_related_classes_are_listed_in_both_directions(control_plane, listed):
    async with _conn(control_plane) as conn:
        ids = await _pets(conn)
    pet, owner = ids["pet"], (await listed(ids["pet"]))["refers_to"][0]["term_id"]
    assert (await listed(pet))["refers_to"] == [{"term_id": owner, "name": "owner"}]
    assert (await listed(pet))["referred_to_by"] == []
    assert (await listed(owner))["refers_to"] == []
    assert (await listed(owner))["referred_to_by"] == [{"term_id": pet, "name": "pet"}]


@pytest.mark.asyncio
async def test_a_property_lists_its_classes_or_none(control_plane, listed):
    async with _conn(control_plane) as conn:
        ids = await _pets(conn)
        loose = await _term(conn, "loose colour")
        unclassed = await _table(conn, "swatches", ([("id", "integer"), ("hue", "varchar")], []))
        await _ref(conn, loose, unclassed, "hue")
    found = await listed(ids["pet color"])
    assert found["classes"] == [{"term_id": ids["pet"], "name": "pet"}]
    assert found["properties"] == found["refers_to"] == found["referred_to_by"] == []
    assert (await listed(loose))["classes"] == []


@pytest.mark.asyncio
async def test_a_property_over_two_of_a_classs_tables_is_listed_once(control_plane, listed):
    async with _conn(control_plane) as conn:
        ids = await _pets(conn)
        more = await _table(
            conn, "dim_pet", ([("id", "integer"), ("shade", "varchar")], []), cls=ids["pet"]
        )
        await _ref(conn, ids["pet color"], more, "shade")
    assert _names((await listed(ids["pet"]))["properties"]).count("pet color") == 1
    assert (await listed(ids["pet color"]))["classes"] == [{"term_id": ids["pet"], "name": "pet"}]


@pytest.mark.asyncio
async def test_a_class_is_not_related_to_itself(control_plane, listed):
    async with _conn(control_plane) as conn:
        ids = await _pets(conn)
        await _relate(conn, "pets_self", ids["pets"], "pet_name", ids["pets"])
    found = await listed(ids["pet"])
    assert _names(found["refers_to"]) == ["owner"]
    assert found["referred_to_by"] == []


@pytest.mark.asyncio
async def test_a_retired_tables_class_is_not_listed(control_plane, listed):
    async with _conn(control_plane) as conn:
        ids = await _pets(conn)
        await conn.execute_core(
            update(registered_tables)
            .where(registered_tables.c.id == ids["owners"])
            .values(retired=True)
        )
    assert (await listed(ids["pet"]))["refers_to"] == []


@pytest.mark.asyncio
async def test_what_the_reader_may_not_see_is_not_listed(control_plane, listed):
    async with _conn(control_plane) as conn:
        ids = await _pets(conn)
    pet, pets, owners = ids["pet"], ids["pets"], ids["owners"]
    # A hidden attribute column lists no Property, and makes its Property no Property of the Class.
    color = _Reader((pets, "color"))
    assert _names((await listed(pet, color))["properties"]) == ["pet_name"]
    assert (await listed(ids["pet color"], color))["classes"] == []
    # A hidden referring column, or a hidden table at the other end, relates no Class.
    assert (await listed(pet, _Reader((pets, "owner_id"))))["refers_to"] == []
    assert (await listed(pet, _Reader(owners)))["refers_to"] == []
    # Terms the reader does not read: no Class is named, and a Property is named by its column.
    terms = _Reader("entities", "crm")
    hidden = await listed(pet, terms)
    assert hidden["refers_to"] == []
    assert _names(hidden["properties"]) == ["pet_name", "color"]
    assert [p["term_id"] for p in hidden["properties"]] == [None, None]
    assert (await listed(ids["pet color"], terms))["classes"] == []


@pytest.mark.asyncio
async def test_a_term_that_is_not_there_is_refused(control_plane, listed):
    with pytest.raises(ApiError) as refused:
        await listed(99999)
    assert refused.value.status_code == 404
