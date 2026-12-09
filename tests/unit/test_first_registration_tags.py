# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 5c1e8a37-b04d-4f29-9e63-d8a2f17c4b90
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""REQ-2141 (amended 2026-12-07, FIRST REGISTRATION TAGS): a table's first registration applies the
identifier tag to its derived soft identifiers and the technical tag to the columns Provisa
suggests are technical, both of origin model. A later sync applies, re-applies and removes neither,
and a column a later sync adds is not tagged.

A real tenant DB through the table repository (the single registration write path) and the tag
repository.
"""

# Requirements: REQ-2141, REQ-1387, REQ-1375

from __future__ import annotations

import ast
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from sqlalchemy import insert, select

from provisa.core.class_identifiers import IDENTIFIER_TAG
from provisa.core.models import Column, Table, TagAssignment
from provisa.core.ontology_exclusion import EXCLUDING_TAG
from provisa.core.registration_tags import (
    MODEL,
    PERSON,
    RegisteredColumn,
    registration_tags,
    soft_identifier,
    suggested_technical,
)
from provisa.core.repositories import table as table_repo
from provisa.core.repositories import tag as tag_repo
from provisa.core.schema_org import domains, sources, tag_assignments


@asynccontextmanager
async def _conn(control_plane):
    with control_plane.engine().begin() as c:
        c.exec_driver_sql('SET LOCAL search_path TO "org_default"')
        c.execute(insert(domains).values(id="d", description=""))
        c.execute(insert(sources).values(id="__derived__", type="postgresql"))
    async with control_plane.org().acquire() as conn:
        yield conn


_TYPES = {
    "pet_id": "integer",
    "pet_name": "text",
    "breed_code": "text",
    "weight": "numeric",
    "loaded_at": "timestamp",
    "row_hash": "text",
    "nickname": "text",
}


def _tbl(columns: list[str]) -> Table:
    return Table(
        source_id="__derived__",
        domain_id="d",
        schema_name="s",
        table_name="pets",
        columns=[
            Column(
                name=c,
                data_type=_TYPES[c],
                visible_to=[],
                is_primary_key=c == "pet_id",
            )
            for c in columns
        ],
        view_sql="SELECT 1",
    )


async def _tags(conn, table_id: int) -> dict[tuple[str, str], str]:
    rows = (
        await conn.execute_core(
            select(
                tag_assignments.c.column_name,
                tag_assignments.c.base_tag_id,
                tag_assignments.c.tag_origin,
            ).where(
                (tag_assignments.c.table_id == table_id)
                & (tag_assignments.c.object_type == "column")
            )
        )
    ).fetchall()
    return {(r.column_name, r.base_tag_id): r.tag_origin for r in rows}


def _column_key(table_id: int, column: str) -> str:
    return TagAssignment(
        tag_id=IDENTIFIER_TAG, object_type="column", table_id=table_id, column_name=column
    ).object_key()


_FIRST = ["pet_id", "pet_name", "breed_code", "weight", "loaded_at", "row_hash"]
_TAGGED = {
    ("pet_name", IDENTIFIER_TAG): MODEL,
    ("breed_code", IDENTIFIER_TAG): MODEL,
    ("loaded_at", EXCLUDING_TAG): MODEL,
    ("row_hash", EXCLUDING_TAG): MODEL,
}


@pytest.mark.asyncio
async def test_first_registration_tags_soft_identifiers_and_technical_columns(control_plane):
    async with _conn(control_plane) as conn:
        table_id = await table_repo.upsert(conn, _tbl(_FIRST))
        assert await _tags(conn, table_id) == _TAGGED


@pytest.mark.asyncio
async def test_a_resync_changes_no_tag(control_plane):
    async with _conn(control_plane) as conn:
        table_id = await table_repo.upsert(conn, _tbl(_FIRST))
        await table_repo.upsert(conn, _tbl(_FIRST))
        assert await _tags(conn, table_id) == _TAGGED


@pytest.mark.asyncio
async def test_a_removed_tag_stays_removed_and_an_added_tag_stays(control_plane):
    async with _conn(control_plane) as conn:
        table_id = await table_repo.upsert(conn, _tbl(_FIRST))
        assert await tag_repo.unassign(
            conn, IDENTIFIER_TAG, _column_key(table_id, "pet_name"), "column"
        )
        await tag_repo.assign(
            conn,
            TagAssignment(
                tag_id=IDENTIFIER_TAG,
                object_type="column",
                table_id=table_id,
                column_name="weight",
            ),
        )
        await table_repo.upsert(conn, _tbl(_FIRST))
        expected = {k: v for k, v in _TAGGED.items() if k != ("pet_name", IDENTIFIER_TAG)}
        expected[("weight", IDENTIFIER_TAG)] = PERSON
        assert await _tags(conn, table_id) == expected


@pytest.mark.asyncio
async def test_a_person_saving_a_model_tag_makes_it_theirs(control_plane):
    async with _conn(control_plane) as conn:
        table_id = await table_repo.upsert(conn, _tbl(_FIRST))
        await tag_repo.assign(
            conn,
            TagAssignment(
                tag_id=EXCLUDING_TAG,
                object_type="column",
                table_id=table_id,
                column_name="row_hash",
            ),
        )
        assert (await _tags(conn, table_id))[("row_hash", EXCLUDING_TAG)] == PERSON


@pytest.mark.asyncio
async def test_a_column_a_later_sync_adds_is_not_tagged(control_plane):
    async with _conn(control_plane) as conn:
        table_id = await table_repo.upsert(conn, _tbl(["pet_id", "weight"]))
        assert await _tags(conn, table_id) == {}
        await table_repo.upsert(conn, _tbl(_FIRST))
        assert await _tags(conn, table_id) == {}


@pytest.mark.asyncio
async def test_an_origin_other_than_model_person_or_source_is_refused(control_plane):
    """The store holds only the three origins: who applied the tag, Provisa, the table's source
    (REQ-1375 SOURCE-SUPPLIED TAGS) or a person."""
    from sqlalchemy.exc import IntegrityError

    async with _conn(control_plane) as conn:
        table_id = await table_repo.upsert(conn, _tbl(["pet_id", "weight"]))
        assignment = TagAssignment(
            tag_id=EXCLUDING_TAG, object_type="column", table_id=table_id, column_name="weight"
        )
        with pytest.raises(IntegrityError):
            async with conn.transaction():
                await conn.execute_core(
                    insert(tag_assignments).values(
                        tag_id=EXCLUDING_TAG,
                        base_tag_id=EXCLUDING_TAG,
                        object_type="column",
                        table_id=table_id,
                        column_name="weight",
                        object_key=assignment.object_key(),
                        tag_origin="sync",
                    )
                )


@pytest.mark.parametrize(
    "name,data_type,expected",
    [
        ("pet_name", "text", True),
        ("breed_code", "text", True),
        ("order_number", "text", True),
        ("customer_key", "text", True),
        ("job_title", "text", True),
        ("order_number", "integer", False),  # an integer counter locates rows, it identifies none
        ("first_name", "text", False),  # a part of a person's name, not the thing's name
        ("nickname", "text", False),
        ("description", "text", False),
        ("weight", "numeric", False),
        ("pet_id", "integer", False),
    ],
)
def test_soft_identifier_derivation(name, data_type, expected):
    assert soft_identifier(RegisteredColumn(name, name, data_type, key=False)) is expected


def test_a_key_is_never_a_soft_identifier():
    assert not soft_identifier(RegisteredColumn("pet_name", "pet_name", "text", key=True))


def test_the_alias_is_the_name_derived_from():
    assert soft_identifier(RegisteredColumn("c7", "pet_name", "text", key=False))


@pytest.mark.parametrize(
    "name,data_type,expected",
    [
        ("loaded_at", "timestamp", True),
        ("load_ts", "text", True),
        ("load_date", "date", True),
        ("row_hash", "text", True),
        ("hash_diff", "text", True),
        ("record_checksum", "text", True),
        ("etl_batch", "integer", True),
        ("batch_id", "integer", True),
        ("_fivetran_synced", "timestamp", True),
        ("_airbyte_raw_id", "text", True),
        ("_sdc_received_at", "timestamp", True),
        ("ingested_at", "timestamp", True),
        ("truck_load", "numeric", False),
        ("created_at", "timestamp", False),
        ("password_hash", "text", False),
        ("order_total", "numeric", False),
    ],
)
def test_technical_suggestion(name, data_type, expected):
    assert suggested_technical(name, data_type) is expected


def test_a_technical_column_is_not_also_an_identifier():
    batch = RegisteredColumn("batch_number", "batch_number", "text", key=False)
    assert soft_identifier(batch)
    assert registration_tags([batch]) == [("batch_number", EXCLUDING_TAG)]


def test_no_other_path_applies_a_tag_as_the_model():
    """Only a table's first registration applies a tag of origin model: the one caller of
    ``apply_first_registration`` is the table repository, and the one caller of
    ``assign_at_first_registration`` is registration_tags. Every other assignment goes through
    ``assign``, which takes no origin and records a person's (REQ-1919)."""
    root = Path(__file__).resolve().parents[2] / "provisa"
    importers, model_assigns = set(), set()
    for path in root.rglob("*.py"):
        where = str(path.relative_to(root))
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.ImportFrom) and node.module == "provisa.core.registration_tags":
                if "apply_first_registration" in {a.name for a in node.names}:
                    importers.add(where)
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "assign_at_first_registration"
            ):
                model_assigns.add(where)
    assert importers == {"core/repositories/table.py"}
    assert model_assigns == {"core/registration_tags.py"}
