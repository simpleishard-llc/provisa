# Copyright (c) 2026 Kenneth Stott
# Canary: da291a87-53ac-4c8b-8cdb-4d513ed0df2a
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A table registered again keeps its primary key when the registration says nothing of one
(REQ-2141, REQ-1919): the key a relationship derived, whole, and one a person set. A key the
registration states replaces it, and one a person removed stays removed."""

# Requirements: REQ-2141, REQ-1919

from __future__ import annotations

import pytest
from sqlalchemy import insert, select

import provisa.api.app  # noqa: F401  (says whether the deployment holds many organizations)
from provisa.core.models import Cardinality, Column, Relationship, Table
from provisa.core.repositories import relationship as relationship_repo
from provisa.core.repositories import table as table_repo
from provisa.core.schema_org import domains, registered_tables, sources, table_columns
from provisa.discovery.declared_keys import DeclaredKeys

pytestmark = pytest.mark.asyncio


def _table(name: str, /, *columns: str, **keys: bool) -> Table:
    """``name`` as a configuration writes it: a column states is_primary_key only in ``keys``."""
    return Table(
        source_id="shop",
        domain_id="zoo",
        schema_name="public",
        table_name=name,
        columns=[
            Column.model_validate(
                {
                    "name": c,
                    "data_type": "text",
                    "visible_to": ["admin"],
                    **({"is_primary_key": keys[c]} if c in keys else {}),
                }
            )
            for c in columns
        ],
    )


_BREEDS = ("name", "species", "size")


@pytest.fixture
async def conn(control_plane):
    async with control_plane.org().acquire() as conn:
        await conn.execute_core(insert(domains).values(id="zoo"))
        await conn.execute_core(insert(sources).values(id="shop", type="sqlite"))
        await table_repo.upsert(conn, _table("breeds", *_BREEDS))
        await table_repo.upsert(conn, _table("pets", "id", "breed", "kind", id=True))
        yield conn


async def _relate(conn, source_column: str = "breed", target_column: str = "name") -> None:
    await relationship_repo.upsert(
        conn,
        Relationship(
            id="pets-to-breeds",
            source_table_id="pets",
            target_table_id="breeds",
            source_column=source_column,
            target_column=target_column,
            cardinality=Cardinality.many_to_one,
        ),
    )


async def _key(conn) -> set[str]:
    rows = await conn.execute_core(
        select(table_columns.c.column_name)
        .join(registered_tables, registered_tables.c.id == table_columns.c.table_id)
        .where(
            registered_tables.c.table_name == "breeds",
            table_columns.c.is_primary_key.is_(True),
            table_columns.c.retired.is_(False),
        )
    )
    return {r[0] for r in rows.fetchall()}


async def test_a_derived_primary_key_is_kept(conn):
    await _relate(conn)
    assert await _key(conn) == {"name"}
    await table_repo.upsert(conn, _table("breeds", *_BREEDS))
    assert await _key(conn) == {"name"}


async def test_a_derived_composite_primary_key_is_kept_whole(conn):
    await _relate(conn, "breed,kind", "name,species")
    await table_repo.upsert(conn, _table("breeds", *_BREEDS))
    assert await _key(conn) == {"name", "species"}


async def test_no_part_of_a_composite_key_is_kept_as_a_key(conn):
    """Half of a composite key does not identify a row."""
    await _relate(conn, "breed,kind", "name,species")
    await table_repo.upsert(conn, _table("breeds", *_BREEDS, species=False))
    assert await _key(conn) == set()


async def test_a_primary_key_a_person_set_is_kept_over_a_derived_one(conn):
    await table_repo.upsert(conn, _table("breeds", *_BREEDS, size=True))
    await _relate(conn)
    await table_repo.upsert(conn, _table("breeds", *_BREEDS))
    await _relate(conn)
    assert await _key(conn) == {"size"}


async def test_a_derived_primary_key_a_person_removed_stays_removed(conn):
    await _relate(conn)
    await table_repo.upsert(conn, _table("breeds", *_BREEDS, name=False))
    assert await _key(conn) == set()
    await table_repo.upsert(conn, _table("breeds", *_BREEDS))
    assert await _key(conn) == set()


async def test_a_primary_key_the_registration_states_replaces_the_derived_one(conn):
    await _relate(conn)
    await table_repo.upsert(conn, _table("breeds", *_BREEDS, size=True))
    assert await _key(conn) == {"size"}


async def test_a_primary_key_the_source_declares_replaces_the_derived_one(conn):
    await _relate(conn)
    await table_repo.upsert(
        conn, _table("breeds", *_BREEDS), declared=DeclaredKeys(primary_key=("size",))
    )
    assert await _key(conn) == {"size"}
