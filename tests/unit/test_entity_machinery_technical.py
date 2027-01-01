# Copyright (c) 2026 Kenneth Stott
# Canary: 5d2a8c71-0e4b-4f39-a6d7-3b91e8f2c045
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281 (amended 2026-12-21, ENTITY MACHINERY IS TECHNICAL): the columns of the tables Provisa
builds to resolve entities carry the technical tag from the moment they are registered, so they
reach no term and seed none; draft terms already derived from them are removed. The entity and
the source columns it reads keep their terms, and a steward's removal of the tag sticks. A pet
entity on the pet store's pets table, on a real control plane (embedded PostgreSQL)."""

# Requirements: REQ-2281

from __future__ import annotations

import pytest
from sqlalchemy import delete, insert, select, update

from provisa.core.models import DERIVED_SOURCE_ID, TagAssignment
from provisa.core.repositories import glossary as glossary_repo
from provisa.core.repositories import table as table_repo
from provisa.core.repositories import tag as tag_repo
from provisa.core.schema_org import (
    domains,
    glossary_term_refs,
    glossary_terms,
    registered_tables,
    sources,
    table_columns,
    tag_assignments,
)
from provisa.entities import groundings, served, store, views
from provisa.entities.model import ENTITIES_DOMAIN_ID
from tests.unit.test_entity_owned_properties import _conn

pytestmark = pytest.mark.asyncio

#: The terms the entity machinery's columns derived before they were technical.
_MACHINERY_TERMS = (
    "entity",
    "hub",
    "identifier space",
    "key space",
    "match",
    "norm value",
    "raw value",
    "row",
    "rung",
    "score",
    "seen at",
    "source",
    "source column",
    "source table",
)


async def _pets(conn) -> dict:
    """The pet Class grounding the pet store's pets by their name, and an entity of it."""
    for table, row in (
        (sources, {"id": "petstore", "type": "postgresql"}),
        (sources, {"id": DERIVED_SOURCE_ID, "type": "derived"}),
        (domains, {"id": "pet_store"}),
    ):
        held = (await conn.execute_core(select(table.c.id).where(table.c.id == row["id"]))).first()
        if held is None:
            await conn.execute_core(insert(table).values(**row))
    pet = await glossary_repo.create_abstract_term(
        conn, "pet", definition="A pet", domains={ENTITIES_DOMAIN_ID}
    )
    pets = await conn.insert_returning(
        registered_tables,
        {
            "source_id": "petstore",
            "domain_id": "pet_store",
            "schema_name": "main",
            "table_name": "pets",
        },
        returning="id",
    )
    for name in ("pet_id", "pet_name"):
        await conn.execute_core(
            insert(table_columns).values(
                table_id=pets,
                column_name=name,
                data_type="varchar",
                is_primary_key=name == "pet_id",
            )
        )
    await conn.execute_core(
        update(registered_tables).where(registered_tables.c.id == pets).values(class_term_id=pet)
    )
    await conn.execute_core(
        insert(glossary_term_refs).values(term_id=pet, table_id=pets, column_name="pet_name")
    )
    await groundings.confirm_role(conn, pets, "pet_name", role="name", key_space=None, by="steward")
    await store.create_entity(conn, pet, by="steward")
    return {"pet": pet, "pets": pets}


async def _views(conn) -> dict[int, served.ServedTable]:
    """The registered entity views, by table id."""
    held = await views.registered(conn)
    out: dict[int, served.ServedTable] = {}
    for row in held.values():
        view = served.view_of(row)
        assert view is not None
        out[row["id"]] = view
    return out


async def _refs_on(conn, table_ids) -> list[tuple]:
    rows = await conn.execute_core(
        select(
            glossary_term_refs.c.table_id, glossary_term_refs.c.column_name, glossary_terms.c.name
        )
        .join(glossary_terms, glossary_terms.c.id == glossary_term_refs.c.term_id)
        .where(glossary_term_refs.c.table_id.in_(list(table_ids)))
    )
    return [tuple(r) for r in rows.fetchall()]


async def _machinery_terms(conn) -> set[str]:
    rows = await conn.execute_core(
        select(glossary_terms.c.name).where(glossary_terms.c.name.in_(_MACHINERY_TERMS))
    )
    return {r.name for r in rows.fetchall()}


async def _technical(conn, table_ids) -> set[tuple[int, str]]:
    rows = await conn.execute_core(
        select(tag_assignments.c.table_id, tag_assignments.c.column_name).where(
            tag_assignments.c.object_type == "column",
            tag_assignments.c.base_tag_id == "technical",
            tag_assignments.c.table_id.in_(list(table_ids)),
        )
    )
    return {(r.table_id, r.column_name) for r in rows.fetchall()}


async def _columns(conn, registered: dict[int, served.ServedTable]) -> set[tuple[int, str]]:
    """Each view's columns: a golden record's are its entity's, so its registration names them."""
    out = {(tid, name) for tid, view in registered.items() for name, _ in view.columns}
    for tid, view in registered.items():
        if view.kind == served.GOLDEN:
            out |= {(tid, c["column_name"]) for c in await table_repo.load_columns(conn, tid)}
    return out


async def test_the_entity_views_columns_are_technical_and_derive_no_term(
    control_plane, monkeypatch
):
    applied_after: list[bool] = []
    technical = views._technical

    async def spied(*args) -> bool:
        applied_after.append(await technical(*args))
        return applied_after[-1]

    monkeypatch.setattr(views, "_technical", spied)
    async with _conn(control_plane) as conn:
        model = await _pets(conn)
        await views.sync(conn)
        # Tagged by the registration itself, before its columns' refs: nothing left to apply.
        assert applied_after and not any(applied_after)
        registered = await _views(conn)
        assert {v.kind for v in registered.values()} >= {served.HUB, served.LINKS, served.VALUES}
        assert await _technical(conn, registered) == await _columns(conn, registered)
        assert await _refs_on(conn, registered) == []
        assert await _machinery_terms(conn) == set()
        # The entity, and the source column it reads, keep their term.
        assert await _refs_on(conn, [model["pets"]]) == [(model["pets"], "pet_name", "pet")]


async def test_a_draft_derived_before_is_removed(control_plane, monkeypatch):
    async with _conn(control_plane) as conn:
        await _pets(conn)
        await views.sync(conn)
        registered = await _views(conn)
        # A store whose entity views were registered before they were technical, and before
        # REQ-2281 made them system tables for term generation (glossary.library_table): their
        # columns untagged, nothing recorded, and the drafts their columns derived.
        system_table = glossary_repo.library_table

        async def before_the_rule(conn, table_id: int) -> bool:
            return table_id not in registered and await system_table(conn, table_id)

        monkeypatch.setattr(glossary_repo, "library_table", before_the_rule)
        await conn.execute_core(
            delete(tag_assignments).where(tag_assignments.c.table_id.in_(list(registered)))
        )
        await conn.execute_core(
            update(registered_tables)
            .where(registered_tables.c.id.in_(list(registered)))
            .values(source_tags=None)
        )
        for table_id in registered:
            await glossary_repo.resync_table_refs(conn, table_id)
        assert await _refs_on(conn, registered)
        assert {"score", "raw value", "norm value"} <= await _machinery_terms(conn)
        monkeypatch.undo()

        await views.sync(conn)
        assert await _technical(conn, registered) == await _columns(conn, registered)
        assert await _refs_on(conn, registered) == []
        assert await _machinery_terms(conn) == set()


async def test_a_stewards_removal_of_the_tag_sticks(control_plane):
    async with _conn(control_plane) as conn:
        await _pets(conn)
        await views.sync(conn)
        registered = await _views(conn)
        hub = next(tid for tid, v in registered.items() if v.kind == served.HUB)
        key = TagAssignment(
            tag_id="technical", object_type="column", table_id=hub, column_name="display_name"
        ).object_key()
        assert await tag_repo.unassign(conn, "technical", key, "column")

        await views.sync(conn)
        assert (hub, "display_name") not in await _technical(conn, registered)
        assert await _technical(conn, registered) == await _columns(conn, registered) - {
            (hub, "display_name")
        }
