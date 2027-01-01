# Copyright (c) 2026 Kenneth Stott
# Canary: 9cf0546d-3445-4b09-8f03-c31366f3939b
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281 (amended 2026-12-04, AN ENTITY OWNS ITS PROPERTIES): an entity's sources are the
groundings of its Class term, of every term that is a kind of it, and of the Property terms
grounded on columns of the tables its Class grounds or of reference tables related to them (an
identifier column with a key space, a name column), none of them modelled as a kind of the entity.
A term stays either a Class or a Property (REQ-2141). A real control plane (embedded PostgreSQL)."""

# Requirements: REQ-2281, REQ-2141

from __future__ import annotations

from contextlib import asynccontextmanager

import pytest
from sqlalchemy import insert, select, update

from provisa.core.repositories import glossary as glossary_repo
from provisa.core.schema_org import (
    domains,
    glossary_term_refs,
    registered_tables,
    relationships,
    sources,
    table_columns,
)
from provisa.entities import declared, groundings, store
from provisa.entities.model import ENTITIES_DOMAIN_ID

RULES = {"identifier": {"lei": ["trim"]}}


@asynccontextmanager
async def _conn(control_plane):
    async with control_plane.org().acquire() as conn:
        yield conn


async def _term(conn, name: str) -> int:
    return await glossary_repo.create_abstract_term(
        conn, name, definition=f"A {name}", domains={ENTITIES_DOMAIN_ID}
    )


async def _table(conn, table: str, key: str, *columns: str, cls: int | None = None) -> int:
    """A registered table of domain crm keyed by integer-or-text ``key``, with varchar
    ``columns``, grounded on Class term ``cls``."""
    if (await conn.execute_core(select(sources.c.id).where(sources.c.id == "pg"))).first() is None:
        await conn.execute_core(insert(sources).values(id="pg", type="postgresql"))
    if (await conn.execute_core(select(domains.c.id).where(domains.c.id == "crm"))).first() is None:
        await conn.execute_core(insert(domains).values(id="crm"))
    table_id = await conn.insert_returning(
        registered_tables,
        {"source_id": "pg", "domain_id": "crm", "schema_name": "public", "table_name": table},
        returning="id",
    )
    for name in (key, *columns):
        await conn.execute_core(
            insert(table_columns).values(
                table_id=table_id,
                column_name=name,
                data_type="varchar",
                is_primary_key=name == key,
            )
        )
    if cls is not None:
        await conn.execute_core(
            update(registered_tables)
            .where(registered_tables.c.id == table_id)
            .values(class_term_id=cls)
        )
    return table_id


async def _ground(conn, term_id: int, table_id: int, column: str, role: str, key_space=None):
    await conn.execute_core(
        insert(glossary_term_refs).values(term_id=term_id, table_id=table_id, column_name=column)
    )
    await groundings.confirm_role(
        conn, table_id, column, role=role, key_space=key_space, by="steward"
    )


async def _customer(conn) -> dict:
    """The customer Class grounding crm customers (its name a name the Class holds), with the LEI
    sales recorded grounded on the Property term "customer lei"; GLEIF's entities, a reference
    table whose Class is "gleif entity", sharing the lei key space, with their legal name grounded
    on the Property term "legal name"; and vendors, a table related to nothing, whose name is
    grounded on the Property term "vendor name". No term is a kind of customer."""
    customer = await _term(conn, "customer")
    customers = await _table(
        conn, "customers", "customer_ref", "customer_name", "lei", cls=customer
    )
    await _ground(conn, customer, customers, "customer_name", "name")
    await _ground(conn, await _term(conn, "customer lei"), customers, "lei", "identifier", "lei")
    gleif_entity = await _term(conn, "gleif entity")
    gleif = await _table(conn, "gleif_entities", "lei", "legal_name", cls=gleif_entity)
    await _ground(conn, gleif_entity, gleif, "lei", "identifier", "lei")
    legal_name = await _term(conn, "legal name")
    await _ground(conn, legal_name, gleif, "legal_name", "name")
    vendor = await _term(conn, "vendor")
    vendors = await _table(conn, "vendors", "vendor_ref", "vendor_name", cls=vendor)
    await _ground(conn, await _term(conn, "vendor name"), vendors, "vendor_name", "name")
    await store.create_entity(conn, customer, normalization=RULES, by="steward")
    return {
        "customer": customer,
        "customers": customers,
        "gleif": gleif,
        "vendors": vendors,
        "legal name": legal_name,
    }


async def _sources(conn, entity: str = "customer") -> set[tuple]:
    return {
        (s["table_name"], s["column_name"], s["role"], s["key_space"])
        for s in await groundings.entity_sources(conn, entity)
    }


@pytest.mark.asyncio
async def test_an_identifier_property_on_the_entitys_own_table_is_a_source(control_plane):
    async with _conn(control_plane) as conn:
        await _customer(conn)
        held = await _sources(conn)
    assert ("customers", "customer_name", "name", None) in held
    assert ("customers", "lei", "identifier", "lei") in held


@pytest.mark.asyncio
async def test_a_reference_table_sharing_a_key_space_gives_its_identifier_and_name(
    control_plane,
):
    async with _conn(control_plane) as conn:
        await _customer(conn)
        held = await _sources(conn)
    assert ("gleif_entities", "lei", "identifier", "lei") in held
    assert ("gleif_entities", "legal_name", "name", None) in held


@pytest.mark.asyncio
@pytest.mark.parametrize("of_the_class", [True, False])
async def test_a_view_of_the_entitys_own_hub_is_no_source_of_it(control_plane, of_the_class):
    """Golden records adopted under the entity's own name are of its Class (REQ-2141), and their
    lei holds the key space: the entity's links would then read what is built from them."""
    async with _conn(control_plane) as conn:
        ids = await _customer(conn)
        before = await _sources(conn)
        cls = ids["customer"] if of_the_class else await _term(conn, "golden customer")
        view = await _table(conn, "customer", "hub_key", "lei", cls=cls)
        await conn.execute_core(
            update(registered_tables)
            .where(registered_tables.c.id == view)
            .values(
                view_sql="SELECT h.hub_key, v.lei FROM entities.customer AS h "
                "JOIN (SELECT hub_key, MAX(value) AS lei FROM entities.customer__values "
                "GROUP BY hub_key) AS v ON v.hub_key = h.hub_key"
            )
        )
        await _ground(conn, await _term(conn, "golden lei"), view, "lei", "identifier", "lei")
        assert await _sources(conn) == before


@pytest.mark.asyncio
async def test_a_property_on_an_unrelated_table_is_not_taken(control_plane):
    async with _conn(control_plane) as conn:
        await _customer(conn)
        held = await _sources(conn)
    assert {t for t, *_ in held} == {"customers", "gleif_entities"}


@pytest.mark.asyncio
async def test_an_identity_relationship_relates_a_reference_table(control_plane):
    async with _conn(control_plane) as conn:
        ids = await _customer(conn)
        profile = await _term(conn, "customer profile")
        profiles = await _table(conn, "profiles", "customer_ref", "nickname", cls=profile)
        await _ground(conn, await _term(conn, "nickname"), profiles, "nickname", "name")
        assert ("profiles", "nickname", "name", None) not in await _sources(conn)
        await conn.execute_core(
            insert(relationships).values(
                id="profile-is-customer",
                source_table_id=profiles,
                source_column="customer_ref",
                target_table_id=ids["customers"],
                target_column="customer_ref",
                cardinality="one-to-one",
                relation_kind="identity",
                relation_kind_confirmed=True,
            )
        )
        assert ("profiles", "nickname", "name", None) in await _sources(conn)


@pytest.mark.asyncio
async def test_another_entitys_table_sharing_the_key_space_is_not_a_reference(control_plane):
    async with _conn(control_plane) as conn:
        await _customer(conn)
        supplier = await _term(conn, "supplier")
        suppliers = await _table(
            conn, "suppliers", "supplier_ref", "supplier_name", "lei", cls=supplier
        )
        await _ground(conn, supplier, suppliers, "supplier_name", "name")
        await _ground(
            conn, await _term(conn, "supplier lei"), suppliers, "lei", "identifier", "lei"
        )
        await store.create_entity(conn, supplier, normalization=RULES, by="steward")
        customer = await _sources(conn)
        held = await _sources(conn, "supplier")
    assert "suppliers" not in {t for t, *_ in customer}
    assert ("suppliers", "lei", "identifier", "lei") in held
    # GLEIF is reference data for both.
    assert ("gleif_entities", "legal_name", "name", None) in held


@pytest.mark.asyncio
async def test_the_owned_properties_feed_the_entity_and_read_back_as_declared(control_plane):
    async with _conn(control_plane) as conn:
        ids = await _customer(conn)
        assert await groundings.entities_fed_by_term(conn, ids["legal name"]) == ["customer"]
        names = {
            r.id: r.table_name
            for r in (
                await conn.execute_core(
                    select(registered_tables.c.id, registered_tables.c.table_name)
                )
            ).fetchall()
        }
        block = (await declared.declared(conn, names))[ids["customer"]]
    assert {(g["table"], g["column"], g.get("term")) for g in block["groundings"]} == {
        ("customers", "customer_name", None),
        ("customers", "lei", "customer lei"),
        ("gleif_entities", "lei", "gleif entity"),
        ("gleif_entities", "legal_name", "legal name"),
    }


@pytest.mark.asyncio
async def test_a_class_term_still_owns_no_property_column(control_plane):
    # REQ-2141: a term is either a Class, grounding tables, or a Property, owning column refs.
    async with _conn(control_plane) as conn:
        ids = await _customer(conn)
        with pytest.raises(glossary_repo.TermIsClass):
            await groundings.move_grounding(conn, ids["gleif"], "legal_name", ids["customer"])


@pytest.mark.asyncio
async def test_with_no_key_space_an_unrelated_table_is_not_read(control_plane, monkeypatch):
    # A start declaring the demo's entities (names only, no key space) read every reference
    # table's groundings for each entity, at about 0.1 s a time, then kept none of them.
    async with _conn(control_plane) as conn:
        pet = await _term(conn, "pet")
        pets = await _table(conn, "pets", "pet_ref", "pet_name", cls=pet)
        await _ground(conn, pet, pets, "pet_name", "name")
        vendor = await _term(conn, "vendor")
        vendors = await _table(conn, "vendors", "vendor_ref", "vendor_name", cls=vendor)
        vendor_name = await _term(conn, "vendor name")
        await _ground(conn, vendor_name, vendors, "vendor_name", "name")
        await store.create_entity(conn, pet, normalization=RULES, by="steward")
        asked: list[int] = []
        read = groundings.term_groundings

        async def recorded(c, term_ids):
            asked.extend(term_ids)
            return await read(c, term_ids)

        monkeypatch.setattr(groundings, "term_groundings", recorded)
        owned = await groundings.owned_groundings(conn, pet)
    assert owned == []
    assert vendor_name not in asked


@pytest.mark.asyncio
async def test_one_read_of_an_entitys_sources_asks_each_question_once(control_plane, monkeypatch):
    # Each step of a read of an entity's sources asked for its groundings again (its own and its
    # owned ones, each table traced for the hubs it reads): a start declaring the demo's entities
    # spent seconds on the same answers.
    async with _conn(control_plane) as conn:
        await _customer(conn)
        asked: list[tuple[int, ...]] = []
        select_groundings = groundings._grounding_select

        def recorded(term_ids):
            asked.append(tuple(term_ids))
            return select_groundings(term_ids)

        monkeypatch.setattr(groundings, "_grounding_select", recorded)
        held = await _sources(conn)
    assert ("gleif_entities", "legal_name", "name", None) in held
    assert sorted(asked) == sorted(set(asked))
