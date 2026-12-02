# Copyright (c) 2026 Kenneth Stott
# Canary: 4c7e1a92-6b3d-4f58-a0e9-d2f81b6c3e47
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1387 (amended 2026-12-01, "table sync folds a thing's name and ids onto one term") and
REQ-2281 (amended 2026-12-01, "name-like columns ground to the class term", "prose columns are
never name groundings").

Table sync grounds a thing's id, code and name columns to one term, each with its suggested role
(code an identifier, integer key a surrogate, name a name); a nickname stays its own column; a
prose column (tagged natural_language, or text longer than 1024 characters, declared or measured)
is suggested an attribute and a name or identifier role on it is refused. A real control plane
(embedded PostgreSQL) through the table repository and the groundings module.
"""

# Requirements: REQ-1387, REQ-2281

from __future__ import annotations

from contextlib import asynccontextmanager

import pytest
from sqlalchemy import insert, select

from provisa.core.models import Column, Table
from provisa.core.repositories import glossary as glossary_repo
from provisa.core.repositories import table as table_repo
from provisa.core.schema_org import (
    domains,
    glossary_term_refs,
    glossary_terms,
    registered_tables,
    sources,
    tag_assignments,
)
from provisa.entities import groundings
from provisa.entities.model import EntityRefused


@asynccontextmanager
async def _conn(control_plane):
    with control_plane.engine().begin() as c:
        c.exec_driver_sql('SET LOCAL search_path TO "org_default"')
        c.execute(insert(domains).values(id="d", description=""))
        c.execute(insert(sources).values(id="__derived__", type="postgresql"))
    async with control_plane.org().acquire() as conn:
        yield conn


def _col(name: str, data_type: str = "varchar", **kw) -> Column:
    return Column(name=name, data_type=data_type, visible_to=[], **kw)


async def _breeds(conn) -> int:
    await table_repo.upsert(
        conn,
        Table(
            source_id="__derived__",
            domain_id="d",
            schema_name="s",
            table_name="breeds",
            columns=[
                _col("breed_id", "integer", is_primary_key=True),
                _col("breed_code"),
                _col("breed_name"),
                _col("label"),
                _col("full_name"),
                _col("shortname"),
                _col("nickname"),
                _col("description", "varchar(4000)"),
                _col("notes", "text"),
            ],
            view_sql="SELECT 1",
        ),
    )
    return (
        await conn.execute_core(
            select(registered_tables.c.id).where(registered_tables.c.table_name == "breeds")
        )
    ).scalar_one()


async def _term_of(conn, table_id: int) -> dict[str, str]:
    rows = (
        await conn.execute_core(
            select(glossary_term_refs.c.column_name, glossary_terms.c.name)
            .join(glossary_terms, glossary_terms.c.id == glossary_term_refs.c.term_id)
            .where(glossary_term_refs.c.table_id == table_id)
        )
    ).fetchall()
    return {r.column_name: r.name for r in rows}


async def _suggested(conn, term_ids: list[int]) -> dict[str, dict]:
    rows = await groundings.with_suggestions(conn, await groundings.term_groundings(conn, term_ids))
    return {r["column_name"]: r["suggested"] for r in rows}


@pytest.mark.asyncio
async def test_a_things_names_and_ids_sync_to_one_term_with_roles(control_plane):
    async with _conn(control_plane) as conn:
        table_id = await _breeds(conn)
        terms = await _term_of(conn, table_id)
        names = {t["name"] for t in await glossary_repo.list_terms(conn)}
        breed = (
            await conn.execute_core(
                select(glossary_terms.c.id).where(glossary_terms.c.name == "breed")
            )
        ).scalar_one()
        suggested = await _suggested(conn, [breed])
    one = ("breed_id", "breed_code", "breed_name", "label", "full_name", "shortname")
    assert {c: terms[c] for c in one} == dict.fromkeys(one, "breed")
    assert "breed name" not in names
    assert terms["nickname"] == "nickname"
    # REQ-2281 (amended 2026-12-02): a surrogate has no key space.
    assert suggested["breed_id"] == {"role": "surrogate", "key_space": None}
    assert suggested["breed_code"] == {"role": "identifier", "key_space": None}
    for column in ("breed_name", "label", "full_name", "shortname"):
        assert suggested[column] == {"role": "name", "key_space": None}, column


@pytest.mark.asyncio
async def test_a_resync_keeps_the_one_term(control_plane):
    async with _conn(control_plane) as conn:
        table_id = await _breeds(conn)
        await _breeds(conn)
        terms = await _term_of(conn, table_id)
        names = {t["name"] for t in await glossary_repo.list_terms(conn)}
    assert terms["breed_name"] == terms["breed_code"] == terms["breed_id"] == "breed"
    assert "breed name" not in names


@pytest.mark.asyncio
async def test_a_nickname_is_suggested_an_attribute(control_plane):
    async with _conn(control_plane) as conn:
        await _breeds(conn)
        nickname = (
            await conn.execute_core(
                select(glossary_terms.c.id).where(glossary_terms.c.name == "nickname")
            )
        ).scalar_one()
        suggested = await _suggested(conn, [nickname])
    assert suggested["nickname"] == {
        "role": "attribute",
        "key_space": "nickname",
        "survivorship": "most_complete",
    }


async def _ground_to_breed(conn, table_id: int, column: str) -> int:
    """Re-point ``column``'s grounding to the term "breed", as a steward may by hand."""
    breed = (
        await conn.execute_core(select(glossary_terms.c.id).where(glossary_terms.c.name == "breed"))
    ).scalar_one()
    from sqlalchemy import update

    await conn.execute_core(
        update(glossary_term_refs)
        .where(
            (glossary_term_refs.c.table_id == table_id)
            & (glossary_term_refs.c.column_name == column)
        )
        .values(term_id=breed)
    )
    return breed


@pytest.mark.asyncio
async def test_a_long_description_is_an_attribute_and_never_a_name(control_plane):
    async with _conn(control_plane) as conn:
        table_id = await _breeds(conn)
        breed = await _ground_to_breed(conn, table_id, "description")
        suggested = await _suggested(conn, [breed])
        for role, key_space in (("name", None), ("identifier", "lei")):
            with pytest.raises(EntityRefused) as refused:
                await groundings.confirm_role(
                    conn, table_id, "description", role=role, key_space=key_space, by="s"
                )
            assert refused.value.code == "entity.prose_not_name"
            assert refused.value.params["column"] == "description"
        await groundings.confirm_role(
            conn,
            table_id,
            "description",
            role="attribute",
            key_space="description",
            survivorship="most_complete",
            by="s",
        )
    assert suggested["description"] == {
        "role": "attribute",
        "key_space": "description",
        "survivorship": "most_complete",
    }


@pytest.mark.asyncio
async def test_a_natural_language_column_is_never_a_name(control_plane):
    # notes is description-like, an attribute by its name alone (REQ-1387 amended 2026-12-02), so
    # label shows the tag turning a name into an attribute.
    async with _conn(control_plane) as conn:
        table_id = await _breeds(conn)
        breed = await _ground_to_breed(conn, table_id, "label")
        assert (await _suggested(conn, [breed]))["label"]["role"] == "name"
        await conn.execute_core(
            insert(tag_assignments).values(
                tag_id="natural_language",
                base_tag_id="natural_language",
                object_type="column",
                table_id=table_id,
                column_name="label",
                object_key=f"column:{table_id}:label",
            )
        )
        assert (await _suggested(conn, [breed]))["label"]["role"] == "attribute"
        with pytest.raises(EntityRefused) as refused:
            await groundings.confirm_role(
                conn, table_id, "label", role="name", key_space=None, by="s"
            )
    assert refused.value.code == "entity.prose_not_name"


def test_prose_is_tagged_or_longer_than_1024_declared_or_measured():
    assert groundings.is_prose("varchar(1025)", False, None)
    assert not groundings.is_prose("varchar(1024)", False, 5000)  # declared wins
    assert groundings.is_prose("text", False, 1025)  # undeclared: measured
    assert not groundings.is_prose("text", False, 80)
    assert not groundings.is_prose("text", False, None)  # never profiled
    assert groundings.is_prose("varchar(10)", True, None)  # tagged
    assert not groundings.is_prose("integer", False, 99999)


@pytest.mark.asyncio
async def test_the_name_of_the_thing_a_key_refers_to_is_that_things_term(control_plane):
    """pets.breed_id refers to breeds, so pets.breed_name beside it names that breed: both land on
    "breed". Without the relationship breed_id is an undeclared foreign key whose concept is the
    breed Class's, so both land there already (REQ-2141 amended 2026-12-02, "keys are inferred
    where a table declares none")."""
    from provisa.core.models import Cardinality, Relationship
    from provisa.core.repositories import relationship as relationship_repo

    async with _conn(control_plane) as conn:
        await _breeds(conn)
        pets = Table(
            source_id="__derived__",
            domain_id="d",
            schema_name="s",
            table_name="pets",
            columns=[
                _col("id", "integer", is_primary_key=True),
                _col("breed_id", "integer"),
                _col("breed_name"),
            ],
            view_sql="SELECT 1",
        )
        await table_repo.upsert(conn, pets)
        pets_id = (
            await conn.execute_core(
                select(registered_tables.c.id).where(registered_tables.c.table_name == "pets")
            )
        ).scalar_one()
        before = await _term_of(conn, pets_id)
        await relationship_repo.upsert(
            conn,
            Relationship(
                id="pet-breed",
                source_table_id="pets",
                target_table_id="breeds",
                source_column="breed_id",
                target_column="breed_id",
                cardinality=Cardinality.many_to_one,
            ),
        )
        after = await _term_of(conn, pets_id)
        await table_repo.upsert(conn, pets)  # a resync keeps it there
        resynced = await _term_of(conn, pets_id)
    assert before["breed_id"] == before["breed_name"] == "breed"
    assert after["breed_id"] == after["breed_name"] == "breed"
    assert resynced == after


@pytest.mark.asyncio
async def test_a_column_naming_a_thing_of_its_own_keeps_its_term(control_plane):
    """pets.species (the e2e PetStore model's column, provisa-ui/e2e/glossary.spec.ts) names no
    thing the table holds or a key refers to: it carries no name-kind suffix and its phrase is
    neither "pet" nor "breed", so it stays the term "species" while pets.name folds onto "pet" and
    pets.breed_name onto "breed" (REQ-1387 amended 2026-12-01)."""
    from provisa.core.models import Cardinality, Relationship
    from provisa.core.repositories import relationship as relationship_repo

    async with _conn(control_plane) as conn:
        await _breeds(conn)
        pets = Table(
            source_id="__derived__",
            domain_id="d",
            schema_name="s",
            table_name="pets",
            columns=[
                _col("id", "integer", is_primary_key=True),
                _col("name"),
                _col("breed_id", "integer"),
                _col("breed_name"),
                _col("species"),
            ],
            view_sql="SELECT 1",
        )
        await table_repo.upsert(conn, pets)
        await relationship_repo.upsert(
            conn,
            Relationship(
                id="pet-breed",
                source_table_id="pets",
                target_table_id="breeds",
                source_column="breed_id",
                target_column="breed_id",
                cardinality=Cardinality.many_to_one,
            ),
        )
        await table_repo.upsert(conn, pets)
        pets_id = (
            await conn.execute_core(
                select(registered_tables.c.id).where(registered_tables.c.table_name == "pets")
            )
        ).scalar_one()
        terms = await _term_of(conn, pets_id)
        found = [t["name"] for t in await glossary_repo.list_terms(conn, q="species")]
    assert terms["species"] == "species"
    assert terms["name"] == terms["id"] == "pet"
    assert terms["breed_name"] == terms["breed_id"] == "breed"
    assert found == ["species"]
