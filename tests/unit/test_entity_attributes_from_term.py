# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 61f0c3a8-9b2d-4e75-8c14-d7a3e5b90f27
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281 (amended 2026-12-07, ATTRIBUTES FROM THE TERM): an entity's attributes come from its
term, never from groundings declared on it. A Class entity has its Class's attribute columns --
its definition tables' columns other than keys, identifiers and foreign identifiers (REQ-2141
amended 2026-12-07), each named by the Property grounded in it where there is one; a Property
entity has none; an entity spanning Classes has their union. Survivorship stays per attribute,
most complete unless a steward chooses another. A real control plane (embedded PostgreSQL) and a
build on DuckDB."""

# Requirements: REQ-2281, REQ-2141

from __future__ import annotations

from contextlib import asynccontextmanager

import duckdb
import pytest
from sqlalchemy import insert, select, update
from sqlglot import exp

from provisa.core.class_attributes import class_attribute_columns
from provisa.core.repositories import glossary as glossary_repo
from provisa.core.schema_org import (
    domains,
    glossary_term_edges,
    glossary_term_refs,
    registered_tables,
    relationships,
    sources,
    table_columns,
    tag_assignments,
)
from provisa.entities import groundings, store
from provisa.entities.model import ENTITIES_DOMAIN_ID, EntityRefused
from tests.helpers import KEYRING

# Each source table: its columns (name, type) and rows; the first column is its primary key.
PETS = (
    [
        ("id", "integer"),
        ("pet_name", "varchar"),
        ("color", "varchar"),
        ("owner_id", "integer"),
        ("tag_code", "varchar"),
    ],
    [
        (1, "Rex", "brown", 10, "T-1"),
        (2, "Tom", "grey", 10, "T-2"),
    ],
)
OWNERS = ([("id", "integer"), ("owner_name", "varchar")], [(10, "Ann")])
VETS = (
    [("id", "integer"), ("vet_name", "varchar"), ("clinic", "varchar")],
    [(1, "Rex", "Northside"), (2, "Tom", "Southside")],
)


REGISTRY = ([("id", "integer"), ("animal_name", "varchar")], [(1, "Rex")])


@asynccontextmanager
async def _conn(control_plane):
    async with control_plane.org().acquire() as conn:
        yield conn


async def _term(conn, name: str) -> int:
    return await glossary_repo.create_abstract_term(
        conn, name, definition=f"A {name}", domains={ENTITIES_DOMAIN_ID}
    )


async def _table(conn, table: str, spec, *, cls: int | None = None) -> int:
    """Registered table ``table`` of domain crm (source pg, schema src) with ``spec``'s columns,
    keyed by the first, grounded on Class ``cls``."""
    if (await conn.execute_core(select(sources.c.id).where(sources.c.id == "pg"))).first() is None:
        await conn.execute_core(insert(sources).values(id="pg", type="postgresql"))
    if (await conn.execute_core(select(domains.c.id).where(domains.c.id == "crm"))).first() is None:
        await conn.execute_core(insert(domains).values(id="crm"))
    table_id = await conn.insert_returning(
        registered_tables,
        {"source_id": "pg", "domain_id": "crm", "schema_name": "src", "table_name": table},
        returning="id",
    )
    columns, _ = spec
    for i, (name, data_type) in enumerate(columns):
        await conn.execute_core(
            insert(table_columns).values(
                table_id=table_id, column_name=name, data_type=data_type, is_primary_key=i == 0
            )
        )
    if cls is not None:
        await conn.execute_core(
            update(registered_tables)
            .where(registered_tables.c.id == table_id)
            .values(class_term_id=cls)
        )
    return table_id


async def _ref(conn, term_id: int, table_id: int, column: str) -> None:
    await conn.execute_core(
        insert(glossary_term_refs).values(term_id=term_id, table_id=table_id, column_name=column)
    )


async def _pets(conn) -> dict:
    """The pet Class grounding pets: its name a name grounding the Class holds, its color grounded
    on the Property "pet color", owner_id a foreign identifier of owners (many-to-one), and
    tag_code tagged identifier."""
    pet = await _term(conn, "pet")
    owner = await _term(conn, "owner")
    pets = await _table(conn, "pets", PETS, cls=pet)
    owners = await _table(conn, "owners", OWNERS, cls=owner)
    await _ref(conn, pet, pets, "pet_name")
    await groundings.confirm_role(conn, pets, "pet_name", role="name", key_space=None, by="s")
    color = await _term(conn, "pet color")
    await _ref(conn, color, pets, "color")
    await conn.execute_core(
        insert(relationships).values(
            relation_kind="related",
            id="pets_owner",
            source_table_id=pets,
            target_table_id=owners,
            source_column="owner_id",
            target_column="id",
            cardinality="many-to-one",
        )
    )
    await conn.execute_core(
        insert(tag_assignments).values(
            tag_id="identifier",
            base_tag_id="identifier",
            object_type="column",
            object_key="pets.tag_code",
            table_id=pets,
            column_name="tag_code",
        )
    )
    return {"pet": pet, "pets": pets, "owners": owners, "pet color": color}


async def _attributes(conn, entity: str) -> set[tuple]:
    return {
        (s["table_name"], s["column_name"], s["key_space"], s["survivorship"])
        for s in await groundings.entity_sources(conn, entity)
        if s["role"] == "attribute"
    }


@pytest.mark.asyncio
async def test_a_classs_attributes_are_its_non_key_non_identifier_columns(control_plane):
    async with _conn(control_plane) as conn:
        ids = await _pets(conn)
        found = await class_attribute_columns(conn, ids["pet"])
    assert [(a.table_name, a.column_name, a.name) for a in found] == [
        ("pets", "pet_name", "pet_name"),
        ("pets", "color", "pet color"),
    ]
    assert [a.property_term_id for a in found] == [None, ids["pet color"]]


@pytest.mark.asyncio
async def test_a_property_or_concept_has_no_class_attributes(control_plane):
    async with _conn(control_plane) as conn:
        ids = await _pets(conn)
        concept = await _term(conn, "companion")
        assert await class_attribute_columns(conn, ids["pet color"]) == []
        assert await class_attribute_columns(conn, concept) == []


@pytest.mark.asyncio
async def test_a_class_entity_takes_its_classs_attributes_most_complete(control_plane):
    async with _conn(control_plane) as conn:
        ids = await _pets(conn)
        await store.create_entity(conn, ids["pet"], by="s")
        held = await _attributes(conn, "pet")
    # pet_name is the entity's name grounding, so it is not also its attribute (amended 2026-12-07).
    assert held == {("pets", "color", "pet color", "most_complete")}


@pytest.mark.asyncio
async def test_a_column_grounding_the_entity_is_not_also_its_attribute(control_plane):
    async with _conn(control_plane) as conn:
        ids = await _pets(conn)
        await store.create_entity(conn, ids["pet"], by="s")
        attributes = await groundings.entity_attributes(conn, ids["pet"])
        sources = await groundings.entity_sources(conn, "pet")
    assert [(a["table_name"], a["column_name"]) for a in attributes] == [("pets", "color")]
    assert [s["role"] for s in sources if s["column_name"] == "pet_name"] == ["name"]


@pytest.mark.asyncio
async def test_a_property_entity_has_no_attributes(control_plane):
    async with _conn(control_plane) as conn:
        await _pets(conn)
        # A Property grounded across Classes: the name of a person, on pets and on owners.
        nickname = await _term(conn, "nickname")
        tables = {
            r.table_name: r.id
            for r in (
                await conn.execute_core(
                    select(registered_tables.c.id, registered_tables.c.table_name)
                )
            ).fetchall()
        }
        await conn.execute_core(
            insert(table_columns).values(
                table_id=tables["owners"], column_name="nick", data_type="varchar"
            )
        )
        await _ref(conn, nickname, tables["owners"], "nick")
        await groundings.confirm_role(
            conn, tables["owners"], "nick", role="name", key_space=None, by="s"
        )
        await store.create_entity(conn, nickname, by="s")
        assert await _attributes(conn, "nickname") == set()
        assert await groundings.entity_attributes(conn, nickname) == []


@pytest.mark.asyncio
async def test_an_entity_spanning_properties_and_classes_takes_its_classes_attributes(
    control_plane,
):
    async with _conn(control_plane) as conn:
        ids = await _pets(conn)
        animal = await _term(conn, "animal")
        vet_patient = await _term(conn, "vet patient")
        await _table(conn, "vets", VETS, cls=vet_patient)
        for narrower in (ids["pet"], vet_patient):
            await conn.execute_core(
                insert(glossary_term_edges).values(
                    from_term_id=narrower, to_term_id=animal, rel_type="KIND_OF"
                )
            )
        tables = {
            r.table_name: r.id
            for r in (
                await conn.execute_core(
                    select(registered_tables.c.id, registered_tables.c.table_name)
                )
            ).fetchall()
        }
        await _ref(conn, vet_patient, tables["vets"], "vet_name")
        await groundings.confirm_role(
            conn, tables["vets"], "vet_name", role="name", key_space=None, by="s"
        )
        # The entity's term is itself a Property (an animal's registered name), spanning the
        # two Classes that are kinds of it.
        registry = await _table(conn, "registry", REGISTRY)
        await _ref(conn, animal, registry, "animal_name")
        await groundings.confirm_role(
            conn, registry, "animal_name", role="name", key_space=None, by="s"
        )
        await store.create_entity(conn, animal, by="s")
        held = await _attributes(conn, "animal")
    # pet_name and vet_name are name groundings of the closure, so neither is also an attribute.
    assert {(t, c, k) for t, c, k, _ in held} == {
        ("pets", "color", "pet color"),
        ("vets", "clinic", "clinic"),
    }


@pytest.mark.asyncio
async def test_a_stewards_survivorship_choice_on_an_attribute_holds(control_plane):
    async with _conn(control_plane) as conn:
        ids = await _pets(conn)
        await store.create_entity(conn, ids["pet"], by="s")
        await store.update_entity(conn, "pet", attribute_survivorship={"pet color": "most_recent"})
        held = await _attributes(conn, "pet")
        assert (await store.get_entity(conn, "pet"))["attribute_survivorship"] == {
            "pet color": "most_recent"
        }
        with pytest.raises(EntityRefused) as unknown:
            await store.update_entity(
                conn, "pet", attribute_survivorship={"owner_id": "most_recent"}
            )
        with pytest.raises(EntityRefused) as bad:
            await store.update_entity(conn, "pet", attribute_survivorship={"pet color": "longest"})
    assert ("pets", "color", "pet color", "most_recent") in held
    assert not any(c == "pet_name" for _, c, _, _ in held)
    assert unknown.value.code == "entity.unknown_attribute"
    assert bad.value.code == "entity.bad_survivorship"


@pytest.mark.asyncio
async def test_the_attribute_role_is_refused_and_a_stored_one_feeds_nothing(control_plane):
    from provisa.core.schema_org import entity_groundings

    async with _conn(control_plane) as conn:
        ids = await _pets(conn)
        with pytest.raises(EntityRefused) as refused:
            await groundings.confirm_role(
                conn, ids["pets"], "color", role="attribute", key_space="color", by="s"
            )
        # One stored before the amendment (V1: no migration rewrites it) is read as unconfirmed.
        await conn.execute_core(
            insert(entity_groundings).values(
                table_id=ids["pets"],
                column_name="color",
                term_id=ids["pet color"],
                role="attribute",
                key_space="colour",
                survivorship="most_recent",
            )
        )
        await store.create_entity(conn, ids["pet"], by="s")
        held = await _attributes(conn, "pet")
    assert refused.value.code == "entity.attribute_role_superseded"
    assert ("pets", "color", "pet color", "most_complete") in held
    assert not any(k == "colour" for _, _, k, _ in held)


def _source_db() -> duckdb.DuckDBPyConnection:
    con = duckdb.connect()
    con.execute("CREATE SCHEMA src")
    for name, (columns, rows) in {"pets": PETS, "owners": OWNERS, "vets": VETS}.items():
        con.execute(
            f"CREATE TABLE src.{name} ({', '.join(f'{c} {t.upper()}' for c, t in columns)})"
        )
        for row in rows:
            con.execute(f"INSERT INTO src.{name} VALUES ({', '.join('?' * len(row))})", row)
    return con


async def _built_values(conn, con, entity: str) -> set[tuple]:
    from provisa.entities.plans import load_plans
    from provisa.entities.runner import EngineStore, ScanBook, refresh_plan
    from provisa.entities.served import values_table
    from tests.unit.test_entities_runner import FakeRuntime, Signals

    async def table_ref(row: dict) -> exp.Table:
        return exp.table_(row["table_name"], db="src")

    plans = [p for p in await load_plans(conn, table_ref) if p.entity.name == entity]
    built = EngineStore(FakeRuntime(con), catalog=None, reason="test")
    for plan in plans:
        await refresh_plan(
            plan, built, book=ScanBook(), now="2026-12-07 10:00:00", signals=Signals(), keys=KEYRING
        )
    [plan] = plans
    served = values_table(entity)
    table = built.table(served.schema_name, served.table_name).sql("duckdb")
    return {tuple(r) for r in con.execute(f"SELECT role, key_space, value FROM {table}").fetchall()}


@pytest.mark.asyncio
async def test_a_class_entitys_values_hold_its_attributes_never_its_keys(control_plane):
    con = _source_db()
    async with _conn(control_plane) as conn:
        ids = await _pets(conn)
        await store.create_entity(conn, ids["pet"], by="s")
        values = await _built_values(conn, con, "pet")
    attributes = {(k, v) for role, k, v in values if role == "attribute"}
    assert attributes == {
        ("pet color", "brown"),
        ("pet color", "grey"),
    }
    held = {k for _, k, _ in values}
    assert not held & {"id", "owner_id", "tag_code"}


@pytest.mark.asyncio
async def test_a_property_entitys_values_hold_no_attributes(control_plane):
    con = _source_db()
    con.execute("ALTER TABLE src.owners ADD COLUMN nick VARCHAR")
    con.execute("UPDATE src.owners SET nick = 'Annie'")
    async with _conn(control_plane) as conn:
        ids = await _pets(conn)
        nickname = await _term(conn, "nickname")
        await conn.execute_core(
            insert(table_columns).values(
                table_id=ids["owners"], column_name="nick", data_type="varchar"
            )
        )
        await _ref(conn, nickname, ids["owners"], "nick")
        await groundings.confirm_role(
            conn, ids["owners"], "nick", role="name", key_space=None, by="s"
        )
        await store.create_entity(conn, nickname, by="s")
        values = await _built_values(conn, con, "nickname")
    assert values
    assert not [v for v in values if v[0] == "attribute"]
