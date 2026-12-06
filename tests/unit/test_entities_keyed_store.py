# Copyright (c) 2026 Kenneth Stott
# Canary: 8e2d4b19-c7a5-4f03-9b6e-1d57a3f80c26
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281 (amended 2026-12-03, AN ENTITY MAY BE KEYED BY ITS AUTHORITATIVE SOURCE), the store:
a table's key is grounded with the role ``key`` (the authoritative key) and the term becomes a
keyed entity with no name or identifier grounding, its authoritative source its one canonical
source. The key role is refused on any column that is not its table's whole key, on a resolved
entity, and a second time on a keyed one; a keyed entity's key is its last grounding. A real
control plane (embedded PostgreSQL) through the entities store."""

# Requirements: REQ-2281

from __future__ import annotations

import pytest

from provisa.entities import groundings, store
from provisa.entities.model import KEY_ROLE, EntityRefused
from tests.unit.test_entities_store import _conn, _entity_term, _ground, _table, _term

pytestmark = pytest.mark.asyncio


async def _inquiries(conn, name: str = "inquiries") -> int:
    return await _table(
        conn, name, (("id", "integer"), ("subject", "varchar"), ("pet_id", "integer")), id="primary"
    )


async def _keyed_term(conn, table: str = "inquiries") -> tuple[int, int]:
    """Term ``inquiry`` grounded to the key of a table of inquiries, confirmed as its
    authoritative key: what a keyed entity is made of."""
    term_id = await _term(conn, "inquiry", "A prospective adopter's question")
    table_id = await _inquiries(conn, table)
    await _ground(conn, term_id, table_id, "id")
    await groundings.confirm_role(conn, table_id, "id", role=KEY_ROLE, key_space=None, by="steward")
    return term_id, table_id


async def test_an_integer_key_is_confirmed_as_the_authoritative_key(control_plane):
    async with _conn(control_plane) as conn:
        term_id, table_id = await _keyed_term(conn)
        [key] = await groundings.authoritative_keys(conn, term_id)
        assert (key["table_id"], key["column_name"], key["role"]) == (table_id, "id", KEY_ROLE)


async def test_a_keyed_entity_needs_no_name_or_identifier_grounding(control_plane):
    async with _conn(control_plane) as conn:
        term_id, table_id = await _keyed_term(conn)
        name = await store.create_entity(conn, term_id, kind="keyed", by="steward")
        entity = await store.get_entity(conn, name)
        assert entity is not None
        assert (entity["name"], entity["kind"]) == ("inquiry", "keyed")
        # Its authoritative source is its one canonical source.
        assert entity["canonical"] == [{"table_id": table_id, "column_name": "id"}]
        built = await store.entity_for_build(conn, name)
        assert (built.kind, built.keyed, built.canonical) == ("keyed", True, ("inquiries.id",))
        assert built.mints_from_canonical


async def test_the_same_term_is_no_resolved_entity(control_plane):
    async with _conn(control_plane) as conn:
        term_id, _ = await _keyed_term(conn)
        with pytest.raises(EntityRefused) as refused:
            await store.create_entity(conn, term_id, by="steward")
        assert refused.value.code == "entity.term_without_name_or_identifier"


async def test_a_keyed_entity_needs_an_authoritative_key(control_plane):
    async with _conn(control_plane) as conn:
        term_id = await _entity_term(conn, "party")
        with pytest.raises(EntityRefused) as refused:
            await store.create_entity(conn, term_id, kind="keyed", by="steward")
        assert refused.value.code == "entity.keyed_without_key"


async def test_an_unknown_kind_is_refused_by_name(control_plane):
    async with _conn(control_plane) as conn:
        term_id, _ = await _keyed_term(conn)
        with pytest.raises(EntityRefused) as refused:
            await store.create_entity(conn, term_id, kind="matched", by="steward")
        assert refused.value.code == "entity.bad_kind"


async def test_the_authoritative_key_is_only_a_tables_key(control_plane):
    async with _conn(control_plane) as conn:
        term_id = await _term(conn, "inquiry")
        table_id = await _inquiries(conn)
        for column in ("subject", "pet_id"):
            await _ground(conn, term_id, table_id, column)
            with pytest.raises(EntityRefused) as refused:
                await groundings.confirm_role(
                    conn, table_id, column, role=KEY_ROLE, key_space=None, by="steward"
                )
            assert refused.value.code == "entity.key_not_table_key"


async def test_an_integer_key_takes_no_other_role(control_plane):
    async with _conn(control_plane) as conn:
        term_id = await _term(conn, "inquiry")
        table_id = await _inquiries(conn)
        await _ground(conn, term_id, table_id, "id")
        with pytest.raises(EntityRefused) as refused:
            await groundings.confirm_role(
                conn,
                table_id,
                "id",
                role="attribute",
                key_space="id",
                survivorship="most_complete",
                by="steward",
            )
        assert refused.value.code == "entity.integer_key"


async def test_an_authoritative_key_has_no_key_space(control_plane):
    with pytest.raises(EntityRefused) as refused:
        groundings.check_role(KEY_ROLE, "inquiry", None)
    assert refused.value.code == "entity.bad_key_space"


async def test_a_resolved_entity_takes_no_authoritative_key(control_plane):
    async with _conn(control_plane) as conn:
        term_id = await _entity_term(conn, "party")
        await store.create_entity(conn, term_id, by="steward")
        table_id = await _inquiries(conn, "party_inquiries")
        await _ground(conn, term_id, table_id, "id")
        with pytest.raises(EntityRefused) as refused:
            await groundings.confirm_role(
                conn, table_id, "id", role=KEY_ROLE, key_space=None, by="steward"
            )
        assert refused.value.code == "entity.key_on_resolved"


async def test_a_keyed_entity_has_one_authoritative_source(control_plane):
    async with _conn(control_plane) as conn:
        term_id, _ = await _keyed_term(conn)
        await store.create_entity(conn, term_id, kind="keyed", by="steward")
        other = await _inquiries(conn, "web_inquiries")
        await _ground(conn, term_id, other, "id")
        with pytest.raises(EntityRefused) as refused:
            await groundings.confirm_role(
                conn, other, "id", role=KEY_ROLE, key_space=None, by="steward"
            )
        assert refused.value.code == "entity.second_authoritative_key"


async def test_a_keyed_entitys_authoritative_key_is_its_last_grounding(control_plane):
    async with _conn(control_plane) as conn:
        term_id, table_id = await _keyed_term(conn)
        await store.create_entity(conn, term_id, kind="keyed", by="steward")
        with pytest.raises(EntityRefused) as refused:
            await groundings.remove_role(conn, table_id, "id")
        assert refused.value.code == "entity.last_grounding"


async def test_a_keyed_entitys_canonical_source_is_its_authoritative_key_alone(control_plane):
    async with _conn(control_plane) as conn:
        term_id, table_id = await _keyed_term(conn)
        await _ground(conn, term_id, table_id, "subject")
        await groundings.confirm_role(
            conn, table_id, "subject", role="name", key_space=None, by="steward"
        )
        await store.create_entity(conn, term_id, kind="keyed", by="steward")
        with pytest.raises(EntityRefused) as refused:
            await store.update_entity(
                conn, "inquiry", canonical=[{"table_id": table_id, "column_name": "subject"}]
            )
        assert refused.value.code == "entity.keyed_canonical"
        # Its name grounding is no longer its last one: a keyed entity needs none.
        assert await groundings.remove_role(conn, table_id, "subject")
