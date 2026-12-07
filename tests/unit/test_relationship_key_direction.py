# Copyright (c) 2026 SimpleIsHard LLC
# Canary: bcd94775-8dd6-480e-a117-dad376f566f3
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A relationship marks the referencing column the foreign key and the column it points at a key
(REQ-2141, amended 2026-12-07, THE REFERENCED SIDE IS A KEY; issue #399).

The foreign key is the many side: the target of a one-to-many, the source of a many-to-one, the
source of a one-to-one as declared. The referenced column is its table's primary key when the
table has none, otherwise an alternate key; a relationship never applies the identifier tag and
never adds a column to an existing primary key."""

# Requirements: REQ-2141

from __future__ import annotations

import contextlib
from pathlib import Path

import pytest
import yaml
from sqlalchemy import insert, select

import provisa.api.app  # noqa: F401  (says whether the deployment holds many organizations)
from provisa.core import config_loader, secrets_store
from provisa.core.class_identifiers import IDENTIFIER_TAG
from provisa.core.models import (
    Cardinality,
    Column,
    Relationship,
    Table,
    TagAssignment,
    UniqueConstraint,
)
from provisa.core.repositories import relationship as relationship_repo
from provisa.core.repositories import table as table_repo
from provisa.core.repositories import tag as tag_repo
from provisa.core.schema_org import (
    domains,
    registered_tables,
    sources,
    table_columns,
    tag_assignments,
)

pytestmark = pytest.mark.asyncio

_INSTALL_CONFIG = Path(__file__).resolve().parents[2] / "config" / "provisa-install.yaml"


@pytest.fixture(autouse=True)
def no_vault(monkeypatch):
    @contextlib.asynccontextmanager
    async def _unbound():
        yield

    monkeypatch.setattr(secrets_store, "bound_to_request_org", _unbound)


def _table(name: str, *columns: str, pk: tuple[str, ...] = (), unique: tuple[str, ...] = ()):
    return Table(
        source_id="pet-store-sqlite",
        domain_id="zoo",
        schema_name="pet_store",
        table_name=name,
        columns=[
            Column(name=c, data_type="text", visible_to=["admin"], is_primary_key=c in pk)
            for c in columns
        ],
        unique_constraints=[UniqueConstraint(name=f"{name}_{c}_key", columns=[c]) for c in unique],
    )


@pytest.fixture
async def db(control_plane):
    db = control_plane.org()
    async with db.acquire() as conn:
        await conn.execute_core(insert(domains).values(id="zoo"))
        await conn.execute_core(insert(sources).values(id="pet-store-sqlite", type="sqlite"))
        for table in (
            _table("pets", "id", "name", "tag", pk=("id",), unique=("tag",)),
            _table("inquiries", "id", "pet_id", pk=("id",)),
            _table("pet_by_status", "id", "name", "status"),
            _table("listings", "id", "pet_name", "pet_tag", pk=("id",)),
        ):
            await table_repo.upsert(conn, table)
    return db


async def _relate(db, rel_id, source, source_column, target, target_column, cardinality):
    async with db.acquire() as conn:
        await relationship_repo.upsert(
            conn,
            Relationship(
                id=rel_id,
                source_table_id=source,
                target_table_id=target,
                source_column=source_column,
                target_column=target_column,
                cardinality=cardinality,
            ),
        )


async def _marks(db, table: str) -> dict[str, tuple[bool, bool, bool]]:
    """Each column of ``table``: (primary key, alternate key, foreign key)."""
    async with db.acquire() as conn:
        rows = (
            await conn.execute_core(
                select(
                    table_columns.c.column_name,
                    table_columns.c.is_primary_key,
                    table_columns.c.is_alternate_key,
                    table_columns.c.is_foreign_key,
                )
                .join(registered_tables, registered_tables.c.id == table_columns.c.table_id)
                .where(registered_tables.c.table_name == table)
            )
        ).fetchall()
    return {r[0]: (bool(r[1]), bool(r[2]), bool(r[3])) for r in rows}


async def _identifiers(db, table: str) -> set[str]:
    async with db.acquire() as conn:
        rows = (
            await conn.execute_core(
                select(tag_assignments.c.column_name)
                .join(registered_tables, registered_tables.c.id == tag_assignments.c.table_id)
                .where(
                    (registered_tables.c.table_name == table)
                    & (tag_assignments.c.base_tag_id == IDENTIFIER_TAG)
                    & (tag_assignments.c.object_type == "column")
                )
            )
        ).fetchall()
    return {r[0] for r in rows}


async def test_one_to_many_marks_the_target_the_foreign_key_and_the_source_a_key(db):
    await _relate(db, "pets-inq", "pets", "id", "inquiries", "pet_id", Cardinality.one_to_many)
    assert (await _marks(db, "inquiries"))["pet_id"] == (False, False, True)
    assert (await _marks(db, "pets"))["id"] == (True, False, False)


async def test_many_to_one_marks_the_source_the_foreign_key(db):
    await _relate(db, "inq-pets", "inquiries", "pet_id", "pets", "id", Cardinality.many_to_one)
    assert (await _marks(db, "inquiries"))["pet_id"] == (False, False, True)
    assert (await _marks(db, "pets"))["id"] == (True, False, False)


async def test_one_to_one_marks_the_source_as_declared(db):
    await _relate(db, "inq-pet", "inquiries", "pet_id", "pets", "id", Cardinality.one_to_one)
    assert (await _marks(db, "inquiries"))["pet_id"] == (False, False, True)
    assert (await _marks(db, "pets"))["id"] == (True, False, False)


async def test_a_referenced_column_on_a_keyed_table_is_an_alternate_key_never_a_second_pk(db):
    await _relate(db, "lst-tag", "listings", "pet_tag", "pets", "tag", Cardinality.many_to_one)
    await _relate(db, "pets-lst", "pets", "name", "listings", "pet_name", Cardinality.one_to_many)
    marks = await _marks(db, "pets")
    assert marks["tag"] == (False, True, False)
    assert marks["name"] == (False, True, False)
    assert [c for c, (pk, _, _) in marks.items() if pk] == ["id"]
    assert await _identifiers(db, "pets") == set()
    assert (await _marks(db, "listings"))["pet_name"] == (False, False, True)


async def test_a_referenced_column_on_a_table_with_no_primary_key_becomes_it(db):
    await _relate(
        db, "lst-stat", "listings", "pet_name", "pet_by_status", "id", Cardinality.many_to_one
    )
    marks = await _marks(db, "pet_by_status")
    assert marks["id"] == (True, False, False)
    assert [c for c, (pk, _, _) in marks.items() if pk] == ["id"]


async def test_a_composite_reference_to_an_unkeyed_table_is_one_composite_primary_key(db):
    await _relate(
        db,
        "lst-comp",
        "listings",
        "pet_name,pet_tag",
        "pet_by_status",
        "name,status",
        Cardinality.many_to_one,
    )
    marks = await _marks(db, "pet_by_status")
    assert {c for c, (pk, _, _) in marks.items() if pk} == {"name", "status"}
    listings = await _marks(db, "listings")
    assert listings["pet_name"][2] and listings["pet_tag"][2]


async def _tag_identifier(db, table: str, column: str) -> None:
    async with db.acquire() as conn:
        table_id = (
            await conn.execute_core(
                select(registered_tables.c.id).where(registered_tables.c.table_name == table)
            )
        ).scalar_one()
        await tag_repo.assign(
            conn,
            TagAssignment(
                tag_id=IDENTIFIER_TAG, object_type="column", table_id=table_id, column_name=column
            ),
        )


async def test_a_declared_identifier_tag_is_kept_over_the_derived_key(db):
    """The derived keys are defaults: a column the operator or the config tagged identifier
    keeps the tag and is made no key, on a keyed table or on one with no primary key."""
    await _tag_identifier(db, "pets", "name")
    await _tag_identifier(db, "pet_by_status", "name")
    await _relate(db, "pets-lst", "pets", "name", "listings", "pet_name", Cardinality.one_to_many)
    await _relate(
        db, "lst-st", "listings", "pet_name", "pet_by_status", "name", Cardinality.many_to_one
    )
    assert (await _marks(db, "pets"))["name"] == (False, False, False)
    assert await _identifiers(db, "pets") == {"name"}
    assert (await _marks(db, "pet_by_status"))["name"] == (False, False, False)
    assert await _identifiers(db, "pet_by_status") == {"name"}


async def test_a_declared_key_is_kept(db):
    """A primary key the registration declares stays the primary key, and an alternate key stays
    one: a relationship neither moves nor removes either."""
    await _relate(db, "lst-tag", "listings", "pet_tag", "pets", "tag", Cardinality.many_to_one)
    await _relate(db, "inq-pets", "inquiries", "pet_id", "pets", "id", Cardinality.many_to_one)
    await _relate(db, "lst-tag2", "listings", "pet_tag", "pets", "tag", Cardinality.many_to_one)
    marks = await _marks(db, "pets")
    assert marks["id"] == (True, False, False)
    assert marks["tag"] == (False, True, False)


async def test_the_demo_pets_keep_id_as_the_key_and_name_is_an_identifier(db):
    """config/provisa-install.yaml as shipped: pets.name carries the identifier tag (a pet's name
    is not unique), and pet_by_status.name references it; pets.id stays the primary key and
    pets.name is neither a foreign key nor an alternate key. The config's column tags are placed
    before its relationships, as the load places them."""
    config = yaml.safe_load(_INSTALL_CONFIG.read_text())
    [declared] = [r for r in config["relationships"] if r["id"] == "pets-to-find-pets-by-status"]
    [tagged] = [
        t
        for t in config["tag_assignments"]
        if t["tag_id"] == IDENTIFIER_TAG and t["table_ref"].endswith(".pets")
    ]
    async with db.acquire() as conn:
        await tag_repo.assign(
            conn, await config_loader._resolve_tag_assignment_table(conn, TagAssignment(**tagged))
        )
        await relationship_repo.upsert(conn, Relationship(**declared))
    pets = await _marks(db, "pets")
    assert pets["id"] == (True, False, False)
    assert pets["name"] == (False, False, False)
    assert await _identifiers(db, "pets") == {"name"}
    assert (await _marks(db, "pet_by_status"))["name"] == (False, False, True)
