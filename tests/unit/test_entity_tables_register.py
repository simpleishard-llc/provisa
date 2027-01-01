# Copyright (c) 2026 Kenneth Stott
# Canary: 0f7e2b94-6a1d-4c38-b5e3-92d8417ac06f
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281: the schema build's entity step reads what feeds the entities once, however many of its
parts ask for it, and serves what it served when each part read it again. Each build reads the
model anew, so a changed entity is served by the next one: its views registered (amended
2026-12-01, ``entities.views.sync``) and read with the build's tables."""

# Requirements: REQ-2281

from __future__ import annotations

import contextlib
from collections import Counter

import pytest

from provisa.api import _entity_tables
from provisa.core.database import Connection
from provisa.entities import groundings, reading, served, store, views
from tests.unit.test_entity_owned_properties import _conn, _customer, _ground, _table, _term

pytestmark = pytest.mark.asyncio

ORG = ("register-test", "prod")


@pytest.fixture(autouse=True)
def every_table_stands(monkeypatch):
    """The bound org environment's store, holding every table the entities could have built."""

    class _Store:
        async def exists(self, table) -> bool:
            return True

    monkeypatch.setattr(_entity_tables, "bound", lambda: ORG)
    monkeypatch.setattr(_entity_tables, "entity_store", lambda state, reason: _Store())


async def _model(conn) -> None:
    """Two entities in service, customer and supplier, each on tables of its own."""
    await _customer(conn)
    supplier = await _term(conn, "supplier")
    suppliers = await _table(conn, "suppliers", "supplier_ref", "supplier_name", cls=supplier)
    await _ground(conn, supplier, suppliers, "supplier_name", "name")
    await store.create_entity(conn, supplier, by="steward")


async def _tables(conn) -> list[dict]:
    """The build's tables, its entity views registered first as the build registers them."""
    from sqlalchemy import insert, select

    from provisa.api.admin.db_queries import fetch_tables
    from provisa.core.models import DERIVED_SOURCE_ID
    from provisa.core.schema_org import sources

    held = select(sources.c.id).where(sources.c.id == DERIVED_SOURCE_ID)
    if (await conn.execute_core(held)).first() is None:
        await conn.execute_core(insert(sources).values(id=DERIVED_SOURCE_ID, type="postgresql"))
    await views.sync(conn)
    return await fetch_tables(conn)


async def _register(conn, tables: list[dict] | None = None) -> dict:
    """What one build's entity step adds, publishes and hands to governance."""
    from provisa.api.app import state

    tables = await _tables(conn) if tables is None else tables
    relationships: list[dict] = []
    await _entity_tables.register_entity_tables(conn, tables, relationships, [])
    return {
        "tables": [t for t in tables if served.view_of(t) is not None],
        "relationships": relationships,
        "served": served.served_mentions(*ORG),
        "link_inputs": state.entity_link_inputs,
    }


@pytest.fixture
def statements(monkeypatch) -> Counter:
    """How many times each statement, with its values, was sent to the model."""
    sent: Counter = Counter()
    execute = Connection.execute_core

    async def counted(self, stmt, *args, **kwargs):
        compiled = stmt.compile()
        sent[(str(compiled), repr(sorted(compiled.params.items())))] += 1
        return await execute(self, stmt, *args, **kwargs)

    monkeypatch.setattr(Connection, "execute_core", counted)
    return sent


async def test_a_build_derives_what_feeds_the_entities_once(control_plane, statements):
    async with _conn(control_plane) as conn:
        await _model(conn)
        tables = await _tables(conn)
        statements.clear()
        await _register(conn, tables)
    lineage = {k: n for k, n in statements.items() if "registered_tables.source_definition" in k[0]}
    assert lineage, "no grounded table's lineage was read"
    assert set(lineage.values()) == {1}
    sources = [n for k, n in statements.items() if "entities.attribute_survivorship" in k[0]]
    assert sources
    assert statements.total() < 2 * len(statements), statements.most_common(5)


async def test_it_serves_what_it_serves_with_every_part_reading_the_model(
    control_plane, monkeypatch
):
    async with _conn(control_plane) as conn:
        await _model(conn)
        once = await _register(conn)
        monkeypatch.setattr(reading, "one_reading", lambda conn: contextlib.nullcontext())
        each = await _register(conn)
    assert {t["alias"] for t in once["tables"]} >= {"customer", "supplier"}
    assert once["relationships"]
    assert once["link_inputs"]
    assert once == each


async def test_a_changed_entity_is_served_by_the_next_build(control_plane):
    async with _conn(control_plane) as conn:
        await _customer(conn)
        before = {t["alias"] for t in (await _register(conn))["tables"]}
        supplier = await _term(conn, "supplier")
        suppliers = await _table(conn, "suppliers", "supplier_ref", "supplier_name", cls=supplier)
        await _ground(conn, supplier, suppliers, "supplier_name", "name")
        await store.create_entity(conn, supplier, by="steward")
        after = {t["alias"] for t in (await _register(conn))["tables"]}
    assert "supplier" not in before
    assert "supplier" in after


async def test_a_reading_hands_each_asker_its_own_list(control_plane):
    async with _conn(control_plane) as conn:
        ids = await _customer(conn)
        with reading.one_reading(conn):
            closure = await groundings.kind_of_closure(conn, ids["customer"])
            closure.append(-1)
            assert await groundings.kind_of_closure(conn, ids["customer"]) == [ids["customer"]]


async def test_a_reload_registers_the_entity_views_in_a_model_change(control_plane, monkeypatch):
    """REQ-1524: a worker reloading another's change runs the build outside any model change scope,
    where a model write is refused (ModelChangeOutsideScope) and the reload fails at every check.
    What the build finds to write -- a view, the columns an entity's values are read from -- is a
    change of its own."""
    from sqlalchemy.sql.dml import UpdateBase

    from provisa.core import model_change

    outside: list[str] = []
    writes = 0
    execute = Connection.execute_core

    async def watched(self, stmt, *args, **kwargs):
        nonlocal writes
        if isinstance(stmt, UpdateBase):
            writes += 1
            if model_change._SCOPE.get() is None:
                outside.append(str(stmt))
        return await execute(self, stmt, *args, **kwargs)

    async with _conn(control_plane) as conn:
        await _model(conn)
        await _tables(conn)  # the derived source, and every view registered once
        supplier = await store.get_entity(conn, "supplier")
        assert supplier is not None and supplier["value_sources"]
        from sqlalchemy import update

        from provisa.core.schema_org import entities

        await conn.execute_core(
            update(entities).where(entities.c.name == "supplier").values(value_sources=[])
        )
        monkeypatch.setattr(Connection, "execute_core", watched)
        await views.sync(conn)
        again = await store.get_entity(conn, "supplier")
    assert again is not None and again["value_sources"] == supplier["value_sources"]
    assert writes and outside == []
