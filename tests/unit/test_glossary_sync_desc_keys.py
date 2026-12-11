# Copyright (c) 2026 Kenneth Stott
# Canary: ba209b56-849b-4e9a-acbc-fb17be91d466
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1387 (amended 2026-12-02, "description-like columns fold onto the class term as
attributes") and REQ-2141 (amended 2026-12-02, "keys are inferred where a table declares none").

Table sync folds a thing's description, notes, comment(s) and summary onto its class term,
suggested as attributes. A table declaring no primary key takes as its key its first unique
column in the maintainer's ranked list (id, uuid/guid, key, code, number, ref, name); a column
<concept>_<key word> declaring no foreign key is a key on that concept's Class. A real control
plane (embedded PostgreSQL) through the table repository and the groundings module.
"""

# Requirements: REQ-1387, REQ-2141

from __future__ import annotations

from contextlib import asynccontextmanager

import pytest
from sqlalchemy import insert, select

from provisa.core.glossary import infer_key, key_role, key_word, name_role, normalize_term
from provisa.core.models import Column, Table, UniqueConstraint
from provisa.core.repositories import glossary as glossary_repo
from provisa.core.repositories import table as table_repo
from provisa.core.schema_org import (
    domains,
    glossary_term_refs,
    glossary_terms,
    registered_tables,
    sources,
)
from provisa.entities import groundings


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


async def _table(conn, name: str, columns: list[Column], **kw) -> int:
    await table_repo.upsert(
        conn,
        Table(
            source_id="__derived__",
            domain_id="d",
            schema_name="s",
            table_name=name,
            columns=columns,
            view_sql="SELECT 1",
            **kw,
        ),
    )
    return (
        await conn.execute_core(
            select(registered_tables.c.id).where(registered_tables.c.table_name == name)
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


async def _class_name(conn, table_id: int) -> str | None:
    return (
        await conn.execute_core(
            select(glossary_terms.c.name)
            .select_from(registered_tables)
            .outerjoin(glossary_terms, glossary_terms.c.id == registered_tables.c.class_term_id)
            .where(registered_tables.c.id == table_id)
        )
    ).scalar_one()


async def _suggested(conn, term_name: str) -> dict[str, dict]:
    term = (
        await conn.execute_core(
            select(glossary_terms.c.id).where(glossary_terms.c.name == term_name)
        )
    ).scalar_one()
    rows = await groundings.with_suggestions(conn, await groundings.term_groundings(conn, [term]))
    return {r["column_name"]: r["suggested"] for r in rows}


# -- description fold (REQ-1387 amended 2026-12-02) -----------------------------------------------


def test_description_like_columns_fold_onto_the_things_term():
    for column in ("description", "desc", "notes", "comment", "comments", "summary"):
        assert normalize_term(column, table_context="animal_breeds") == "animal breed", column
    for column in (
        "breed_description",
        "breed_desc",
        "breedNotes",
        "breed_comments",
        "breed_summary",
    ):
        assert normalize_term(column) == "breed", column


def test_description_like_columns_suggest_an_attribute_never_a_name():
    for column in ("description", "breed_desc", "notes", "comment", "comments", "summary"):
        assert name_role(column) == "attribute", column


@pytest.mark.asyncio
async def test_a_description_folds_onto_the_class_term_with_no_role(control_plane):
    # REQ-2281 (amended 2026-12-07, ATTRIBUTES FROM THE TERM): no grounding is an attribute.
    async with _conn(control_plane) as conn:
        table_id = await _table(
            conn,
            "animal_breeds",
            [
                _col("animal_breed_id", "integer", is_primary_key=True),
                _col("description", "varchar(200)"),
                _col("notes", "varchar(200)"),
            ],
        )
        terms = await _term_of(conn, table_id)
        names = {t["name"] for t in await glossary_repo.list_terms(conn)}
        suggested = await _suggested(conn, "animal breed")
    assert terms == dict.fromkeys(("animal_breed_id", "description", "notes"), "animal breed")
    assert "animal breed description" not in names
    assert "animal breed notes" not in names
    for column in ("description", "notes"):
        assert suggested[column] is None, column


# -- key inference (REQ-2141 amended 2026-12-02) --------------------------------------------------


def test_the_ranked_key_words_match_bare_or_after_a_concept():
    assert key_word("id") == key_word("ID") and key_word("id").rank == 1
    assert key_word("breed_id").concept == key_word("breed-id").concept == "breed"
    assert key_word("breedId").concept == "breed"
    ranks = {
        w: key_word(w).rank for w in ("uuid", "guid", "key", "code", "no", "num", "ref", "name")
    }
    assert ranks == {
        "uuid": 2,
        "guid": 2,
        "key": 3,
        "code": 4,
        "no": 5,
        "num": 5,
        "ref": 6,
        "name": 7,
    }
    assert key_word("reference").rank == 6 and key_word("order_number").rank == 5
    assert key_word("species") is None
    assert key_word("idea") is None


def test_rank_order_picks_the_key():
    unique = {"name", "code", "id"}
    assert infer_key(["name", "code", "id"], unique, "launches") == "id"
    assert infer_key(["name", "code"], unique, "launches") == "code"
    assert infer_key(["name"], unique, "launches") == "name"
    # Only unique columns are keys; another thing's id is not the table's own.
    assert infer_key(["id", "code"], {"code"}, "launches") == "code"
    assert infer_key(["rocket_id"], {"rocket_id"}, "launches") is None
    assert infer_key(["launch_id"], {"launch_id"}, "launches") == "launch_id"


def test_a_ranks_role():
    # REQ-2281 (amended 2026-12-02): there is no surrogate role; an id or uuid key, and an integer
    # counter of any rank, suggests none and only locates its table's rows.
    assert key_role(1, integer=False) is None
    assert key_role(2, integer=False) is None
    for rank in (3, 4, 5, 6):
        assert key_role(rank, integer=False) == "identifier"
        assert key_role(rank, integer=True) is None
    assert key_role(7, integer=False) == "name"


@pytest.mark.asyncio
async def test_a_unique_id_is_the_key_of_a_table_declaring_none(control_plane):
    """A GraphQL-like table declares no primary key: its unique id grounds on its Class."""
    async with _conn(control_plane) as conn:
        table_id = await _table(
            conn,
            "launches",
            [_col("id", "varchar", is_alternate_key=True), _col("mission_name"), _col("details")],
        )
        cls = await _class_name(conn, table_id)
        terms = await _term_of(conn, table_id)
        suggested = await _suggested(conn, "launch")
    assert cls == "launch"
    assert terms["id"] == "launch"
    # REQ-2281 (amended 2026-12-02): the table's key locates its rows and suggests no role.
    assert suggested["id"] is None


@pytest.mark.asyncio
async def test_rank_order_is_respected_in_sync(control_plane):
    async with _conn(control_plane) as conn:
        table_id = await _table(
            conn,
            "rockets",
            [_col("name"), _col("code"), _col("id", "integer")],
            unique_constraints=[
                UniqueConstraint(name="u_name", columns=["name"]),
                UniqueConstraint(name="u_code", columns=["code"]),
                UniqueConstraint(name="u_id", columns=["id"]),
            ],
        )
        key = await glossary_repo.inferred_key(conn, table_id)
        coded = await _table(
            conn,
            "ships",
            [_col("name"), _col("code")],
            unique_constraints=[
                UniqueConstraint(name="u_sname", columns=["name"]),
                UniqueConstraint(name="u_scode", columns=["code"]),
            ],
        )
        coded_key = await glossary_repo.inferred_key(conn, coded)
        suggested = await _suggested(conn, "ship")
    assert key == ("id", 1)
    assert coded_key == ("code", 4)
    assert suggested["code"] == {"role": "identifier", "key_space": None}


@pytest.mark.asyncio
async def test_a_non_unique_id_is_not_a_key(control_plane):
    async with _conn(control_plane) as conn:
        table_id = await _table(conn, "events", [_col("id", "integer"), _col("kind")])
        key = await glossary_repo.inferred_key(conn, table_id)
        cls = await _class_name(conn, table_id)
    assert key is None
    assert cls is None


@pytest.mark.asyncio
async def test_a_profiled_unique_column_is_a_key(control_plane, monkeypatch):
    """Uniqueness measured by the latest profile run (distinct = row count) counts as declared."""

    async def measured(conn, table_id):
        return {"id"}

    monkeypatch.setattr(glossary_repo, "_profiled_unique", measured)
    async with _conn(control_plane) as conn:
        table_id = await _table(conn, "payloads", [_col("id", "varchar"), _col("name")])
        cls = await _class_name(conn, table_id)
        terms = await _term_of(conn, table_id)
    assert cls == "payload"
    assert terms["id"] == "payload"


def test_profiled_uniqueness_is_distinct_equal_to_rows():
    rows = [("id", 10, 10), ("kind", 10, 3), ("empty", 0, 0)]
    assert glossary_repo.profiled_unique_columns(rows) == {"id"}


@pytest.mark.asyncio
async def test_an_undeclared_foreign_key_lands_on_its_concepts_class(control_plane):
    async with _conn(control_plane) as conn:
        await _table(
            conn, "breeds", [_col("breed_id", "integer", is_primary_key=True), _col("breed_name")]
        )
        pets = await _table(
            conn,
            "pets",
            [_col("id", "integer", is_primary_key=True), _col("breed_id", "integer")],
        )
        terms = await _term_of(conn, pets)
    assert terms["breed_id"] == "breed"
    assert terms["id"] == "pet"


@pytest.mark.asyncio
async def test_an_undeclared_foreign_key_follows_when_its_class_comes_later(control_plane):
    """pets synced before breeds: the breed Class takes the "breed" term pets.breed_id holds."""
    async with _conn(control_plane) as conn:
        pets = await _table(
            conn,
            "pets",
            [_col("id", "integer", is_primary_key=True), _col("breed_id", "integer")],
        )
        breeds = await _table(conn, "breeds", [_col("breed_id", "integer", is_primary_key=True)])
        terms = await _term_of(conn, pets)
        cls = await _class_name(conn, breeds)
    assert cls == "breed"
    assert terms["breed_id"] == "breed"


@pytest.mark.asyncio
async def test_a_wrong_inferred_grounding_is_removed_by_hand(control_plane):
    async with _conn(control_plane) as conn:
        await _table(conn, "breeds", [_col("breed_id", "integer", is_primary_key=True)])
        pets = await _table(
            conn,
            "pets",
            [_col("id", "integer", is_primary_key=True), _col("breed_id", "integer")],
        )
        other = await glossary_repo.create_abstract_term(conn, "pedigree", domains={"d"})
        moved = await glossary_repo.move_ref(conn, pets, "breed_id", other)
        terms = await _term_of(conn, pets)
    assert moved is not None
    assert terms["breed_id"] == "pedigree"
