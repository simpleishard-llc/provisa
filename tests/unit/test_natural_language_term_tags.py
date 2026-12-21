# Copyright (c) 2026 Kenneth Stott
# Canary: 3a4eb8ed-3eb9-438f-ac32-c57303a245e2
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2282, REQ-2145 (amended 2026-12-21, NATURAL_LANGUAGE FLOWS FROM A TERM TO ITS TEXT COLUMNS).

A steward may put natural_language (bare or natural_language:<name>,...) on a Property term, as
pii. It reaches each column the term holds whose type is text, with its parameter unchanged and its
origin the term; a linked column of any other type does not take it, and the term's detail lists
those columns as linked but not text. A text column linked later takes it. Removing it from the
term removes it from the columns it reached, but not where a person tagged the column directly. On
a term that is not a Property it is reported as tag on wrong kind, as pii is.
"""

# Requirements: REQ-2282, REQ-2145

from __future__ import annotations

import datetime

import pytest
from sqlalchemy import insert

from provisa.compiler.sql_types import is_text_type
from provisa.core.models import SYSTEM_TAGS, Column, Table, TagAssignment
from provisa.core.repositories import glossary as glossary_repo
from provisa.core.repositories import table as table_repo
from provisa.core.repositories import tag as tag_repo
from provisa.core.schema_org import glossary_term_sources
from provisa.core.term_tags import (
    KIND_TERM_CATALOG,
    TermTagRefused,
    effective_column_tags,
    refuse_term_tag,
)
from provisa.entities.text.scope import load_targets
from tests.unit.gate_identity import serve_every_column
from tests.unit.test_pii_term_moves import _model, _table_id

NL = "natural_language"


@pytest.fixture(autouse=True)
def _served(monkeypatch):
    serve_every_column(monkeypatch)


def _table(name: str, column: str, data_type: str) -> Table:
    return Table(
        source_id="__derived__",
        domain_id="sales",
        schema_name="s",
        table_name=name,
        columns=[
            Column(name="id", data_type="integer", visible_to=[], is_primary_key=True),
            Column(name=column, data_type=data_type, visible_to=[]),
        ],
        view_sql="SELECT 1",
    )


async def _nl_of(conn, table_id: int, column: str) -> list[dict]:
    tags = (await effective_column_tags(conn, {table_id})).get((table_id, column), [])
    return [t for t in tags if t["base_tag_id"] == NL]


async def _tag_term(conn, term_id: int, tag_id: str = NL) -> None:
    await tag_repo.assign(conn, TagAssignment(tag_id=tag_id, object_type="term", term_id=term_id))


# --- the tag -------------------------------------------------------------------------------------


def test_natural_language_goes_on_columns_and_terms():
    (tag,) = [t for t in SYSTEM_TAGS if t.id == NL]
    assert tag.applies_to == ["column", "term"]
    assert tag.param_policy == "optional"


@pytest.mark.parametrize(
    ("data_type", "text"),
    [
        ("varchar", True),
        ("VARCHAR(255)", True),
        ("character varying(40)", True),
        ("char(3)", True),
        ("text", True),
        ("string", True),
        ("clob", True),
        ("bpchar", True),
        ("integer", False),
        ("varbinary", False),
        ("json", False),
        ("timestamp", False),
        (None, False),
    ],
)
def test_a_text_type_is_varchar_char_text_string_or_clob(data_type, text):
    assert is_text_type(data_type) is text


# --- the flow ------------------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("tag_id", [NL, "natural_language:customer,order"])
async def test_it_reaches_each_text_column_the_term_holds_with_its_parameter(
    control_plane, monkeypatch, tag_id
):
    async with _model(control_plane, monkeypatch) as (db, ids):
        async with db.acquire() as conn:
            await _tag_term(conn, ids["address"], tag_id)
            for table in ("customers", "accounts"):
                assert await _nl_of(conn, ids[table], "home_address") == [
                    {
                        "tag_id": tag_id,
                        "base_tag_id": NL,
                        "via": "term",
                        "term": "home address",
                        "term_id": ids["address"],
                    }
                ]


@pytest.mark.asyncio
async def test_a_linked_column_of_another_type_does_not_take_it(control_plane, monkeypatch):
    async with _model(control_plane, monkeypatch) as (db, ids):
        async with db.acquire() as conn:
            await table_repo.upsert(conn, _table("parcels", "home_address", "integer"))
            parcels = await _table_id(conn, "parcels")
            assert (await glossary_repo.get_term_by_ref(conn, parcels, "home_address"))[
                "id"
            ] == ids["address"]
            await _tag_term(conn, ids["address"])
            assert await _nl_of(conn, parcels, "home_address") == []
            # pii flows to every column the term holds, whatever its type
            tags = (await effective_column_tags(conn, {parcels}))[(parcels, "home_address")]
            assert {t["base_tag_id"] for t in tags} == {"pii"}


@pytest.mark.asyncio
async def test_a_text_column_linked_later_takes_it(control_plane, monkeypatch):
    async with _model(control_plane, monkeypatch) as (db, ids):
        async with db.acquire() as conn:
            await _tag_term(conn, ids["address"])
            await table_repo.upsert(conn, _table("suppliers", "home_address", "varchar(80)"))
            suppliers = await _table_id(conn, "suppliers")
            assert [t["term"] for t in await _nl_of(conn, suppliers, "home_address")] == [
                "home address"
            ]


@pytest.mark.asyncio
async def test_removing_it_from_the_term_keeps_it_where_a_person_tagged_the_column(
    control_plane, monkeypatch
):
    async with _model(control_plane, monkeypatch) as (db, ids):
        async with db.acquire() as conn:
            await _tag_term(conn, ids["address"])
            await tag_repo.assign(
                conn,
                TagAssignment(
                    tag_id=NL,
                    object_type="column",
                    table_id=ids["accounts"],
                    column_name="home_address",
                ),
            )
            assert await tag_repo.unassign(conn, NL, f"term:{ids['address']}", "term")
            assert await _nl_of(conn, ids["customers"], "home_address") == []
            assert [t["via"] for t in await _nl_of(conn, ids["accounts"], "home_address")] == [
                "column"
            ]


@pytest.mark.asyncio
async def test_the_scanner_reads_the_text_columns_it_reached(control_plane, monkeypatch):
    async with _model(control_plane, monkeypatch) as (db, ids):
        async with db.acquire() as conn:
            await table_repo.upsert(conn, _table("parcels", "home_address", "integer"))
            parcels = await _table_id(conn, "parcels")
            await _tag_term(conn, ids["address"], "natural_language:customer")
            scanned = {(t.table_id, t.column_name): t.names for t in await load_targets(conn)}
    assert scanned == {
        (ids["customers"], "home_address"): frozenset({"customer"}),
        (ids["accounts"], "home_address"): frozenset({"customer"}),
    }
    assert (parcels, "home_address") not in scanned


# --- where it may go -----------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("role", ["class", "concept", "kind concept"])
async def test_a_term_that_is_not_a_property_is_refused(control_plane, monkeypatch, role):
    async with _model(control_plane, monkeypatch) as (db, ids):
        async with db.acquire() as conn:
            term = await glossary_repo.create_abstract_term(
                conn, "party", definition="A person or company", domains={"sales"}
            )
            if role == "class":
                await glossary_repo.ground_table(conn, term, ids["customers"])
            if role == "kind concept":  # pii's exception for a classification kind's term only
                await conn.execute_core(
                    insert(glossary_term_sources).values(
                        term_id=term,
                        catalog=KIND_TERM_CATALOG,
                        catalog_ref="party",
                        sourced_at=datetime.datetime.now(datetime.timezone.utc),
                    )
                )
                await refuse_term_tag(conn, term, "pii")  # not refused
            with pytest.raises(TermTagRefused) as refused:
                await refuse_term_tag(conn, term, "natural_language:customer")
    assert refused.value.code == "tag.term_not_property"


@pytest.mark.asyncio
async def test_on_a_term_that_stops_being_a_property_it_is_tag_on_wrong_kind(
    control_plane, monkeypatch
):
    async with _model(control_plane, monkeypatch) as (db, ids):
        async with db.acquire() as conn:
            await _tag_term(conn, ids["body"], "natural_language:customer")
            await glossary_repo.move_ref(conn, ids["notes"], "body", ids["address"])
            assert await glossary_repo.term_role(conn, ids["body"]) == "concept"
            misplaced = await glossary_repo.misplaced_tags(conn)
    assert {"term_id": ids["body"], "term": "body", "tag_id": "natural_language:customer",
            "role": "concept"} in misplaced  # fmt: skip


# --- the term's detail ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_the_terms_detail_says_which_linked_columns_are_text(control_plane, monkeypatch):
    async with _model(control_plane, monkeypatch) as (db, ids):
        async with db.acquire() as conn:
            await table_repo.upsert(conn, _table("parcels", "home_address", "integer"))
            term = await glossary_repo.get_term(conn, ids["address"])
    assert term is not None
    assert {r["table_name"]: r["text"] for r in term["refs"]} == {
        "accounts": True,
        "customers": True,
        "parcels": False,
    }
