# Copyright (c) 2026 Kenneth Stott
# Canary: 7b1de0a4-93c5-4f6e-8a27-52e94c0d3b18
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2268: the TAGGED edge from a table or a column to each tag on it. Its junction, the meta view
``tagged``, holds one row per object and tag, with who applied the tag, when, its origin and the
glossary term a column has it through; a role reads a row where it reads the tag's assignment; and
the edge is one of the seed's own relationships, which nothing but the seed may write.

The model: table 1 (sales.orders: email, total, note) and table 2 (hr.staff). The term "e-mail
address" is bound to email and total; the term "pay grade", which is hr's, to grade."""

# Requirements: REQ-2268

from __future__ import annotations

import pytest
from sqlalchemy import insert, text

from provisa.api._catalog_descriptions import COLUMN_DESCRIPTIONS, TABLE_DESCRIPTIONS
from provisa.api._meta_seed import META_JUNCTION_RELATIONSHIPS
from provisa.api._meta_views import _META_TABLE_VIEWS
from provisa.api.app_loaders import _META_TABLES
from provisa.compiler.rls import RLSContext
from provisa.compiler.sql_types import CompilationContext, TableMeta
from provisa.compiler.stage2 import build_governance_context, tag_row_predicate
from provisa.core.schema_org import (
    domains,
    glossary_term_domains,
    glossary_term_refs,
    glossary_terms,
    registered_tables,
    sources,
    table_columns,
    tag_assignments,
)
from provisa.security.rights import (
    DEFAULT_TIER_META_TABLES,
    META_DOMAIN_ID,
    META_ROW_SCOPED_VIEWS,
    TAG_ROW_VIEWS,
)

APPLIED = "2026-11-22T10:00:00+00:00"


def _assigned(tag_id: str, object_type: str, object_key: str, **more) -> dict:
    return {
        "tag_id": tag_id,
        "base_tag_id": tag_id.split(":")[0],
        "object_type": object_type,
        "object_key": object_key,
        **more,
    }


@pytest.fixture
async def tagged(control_plane):
    """The view's rows, keyed by (table id, column key, tag)."""
    import datetime

    db = control_plane.org()
    at = datetime.datetime.fromisoformat(APPLIED)
    by_ann = {"decided_by": "ann", "decided_at": at}
    async with db.acquire() as conn:
        await conn.execute_core(insert(sources).values(id="pg", type="postgresql"))
        for domain in ("sales", "hr"):
            await conn.execute_core(insert(domains).values(id=domain, description=domain))
        for tid, domain, name in ((1, "sales", "orders"), (2, "hr", "staff")):
            await conn.execute_core(
                insert(registered_tables).values(
                    id=tid, source_id="pg", domain_id=domain, schema_name="public", table_name=name
                )
            )
        for column in ("email", "total", "note", "grade"):
            await conn.execute_core(
                insert(table_columns).values(
                    table_id=1, domain_id="sales", column_name=column, data_type="varchar"
                )
            )
        await conn.execute_core(
            insert(glossary_terms).values(id=7, name="e-mail address", definition="Where to write.")
        )
        await conn.execute_core(
            insert(glossary_terms).values(id=8, name="pay grade", definition="What a job pays.")
        )
        await conn.execute_core(insert(glossary_term_domains).values(term_id=8, domain_id="hr"))
        for term, column in ((7, "email"), (7, "total"), (8, "grade")):
            await conn.execute_core(
                insert(glossary_term_refs).values(term_id=term, table_id=1, column_name=column)
            )
        for row in (
            _assigned("approved", "table", "table:1", table_id=1, **by_ann),
            _assigned("approved", "table", "table:2", table_id=2, tag_origin="source"),
            _assigned("pii", "column", "column:1:email", table_id=1, column_name="email", **by_ann),
            _assigned(
                "entity:customer",
                "column",
                "column:1:note",
                table_id=1,
                column_name="note",
                tag_origin="model",
            ),
            _assigned("pii", "term", "term:7", term_id=7, decided_by="bo", decided_at=at),
            _assigned("pii", "term", "term:8", term_id=8, decided_by="cy", decided_at=at),
            _assigned("reviewed", "domain", "domain:sales", domain_id="sales"),
        ):
            await conn.execute_core(insert(tag_assignments).values(**row))
        for view in ("tag_objects", "effective_column_tags", "tagged"):
            await conn.execute_core(text(_META_TABLE_VIEWS[view]))
        rows = (await conn.execute_core(text("SELECT * FROM tagged"))).mappings().all()
    yield [dict(r) for r in rows]
    await db.close()


def _row(rows: list[dict], table_id: int, column_key: str | None, tag: str) -> dict:
    [row] = [
        r
        for r in rows
        if (r["table_id"], r["column_key"], r["base_tag_id"]) == (table_id, column_key, tag)
    ]
    return row


async def test_one_row_per_table_or_column_and_tag_on_it(tagged):
    """A column with the tag of its own and through its term is tagged once; a tag on a domain or
    a term is no table's or column's."""
    assert sorted(
        (r["object_type"], r["table_id"], r["column_key"], r["tag_id"]) for r in tagged
    ) == [
        ("column", 1, "1:email", "pii"),
        ("column", 1, "1:grade", "pii"),
        ("column", 1, "1:note", "entity:customer"),
        ("column", 1, "1:total", "pii"),
        ("table", 1, None, "approved"),
        ("table", 2, None, "approved"),
    ]
    assert len({r["id"] for r in tagged}) == len(tagged)


async def test_a_row_says_who_applied_the_tag_when_and_its_origin(tagged):
    for row in (_row(tagged, 1, None, "approved"), _row(tagged, 1, "1:email", "pii")):
        assert (row["applied_by"], row["origin"]) == ("ann", "person")
        assert row["applied_at"].isoformat() == APPLIED
        assert (row["term_id"], row["term"]) == (None, None)
    by_model = _row(tagged, 1, "1:note", "entity")
    assert (by_model["applied_by"], by_model["applied_at"], by_model["origin"]) == (
        None,
        None,
        "model",
    )
    assert _row(tagged, 2, None, "approved")["origin"] == "source"


async def test_a_tag_through_a_term_names_the_term_and_who_tagged_it(tagged):
    row = _row(tagged, 1, "1:total", "pii")
    assert (row["term_id"], row["term"], row["applied_by"]) == (7, "e-mail address", "bo")


async def test_a_tag_carries_its_name(control_plane):
    db = control_plane.org()
    async with db.acquire() as conn:
        await conn.execute_core(text("INSERT INTO tags (id) VALUES ('approved')"))
        await conn.execute_core(text(_META_TABLE_VIEWS["tags"]))
        rows = (await conn.execute_core(text("SELECT id, name FROM tags_meta"))).fetchall()
    await db.close()
    names = {r[0]: r[1] for r in rows}
    assert {"approved", "pii"} <= names.keys()
    assert all(i == name for i, name in names.items())


def test_the_edge_is_the_seeds_and_its_junction_a_described_meta_table():
    edges = {r[0]: (r[2], r[7], r[8]) for r in META_JUNCTION_RELATIONSHIPS if r[8] == "tagged"}
    # "meta:" ids are off the Relationships page and refused to every save (REQ-2268).
    assert edges == {
        "meta:registered_tables:tagged": ("registered_tables", "tags", "tagged"),
        "meta:table_columns:tagged": ("table_columns", "tags", "tagged"),
    }
    assert "tagged" in _META_TABLES
    assert "tagged" in TABLE_DESCRIPTIONS and "tagged" in COLUMN_DESCRIPTIONS


ORDERS, STAFF, TAGGED = 1, 2, 100
READER = {
    "id": "reader",
    "description": "Reads sales.",
    "capabilities": ["catalog_read"],
    "domain_access": ["sales"],
    "acting_chain": ["reader"],
}


def _column(name: str, granted: list[str], scope: str = "domain") -> dict:
    return {"column_name": name, "visible_to": granted, "scope": scope, "native_filter_type": None}


def _rule(staff_columns: list[dict], role: dict = READER) -> str:
    """The rows of the junction ``role`` reads."""
    ctx = CompilationContext()
    ctx.tables["tagged"] = TableMeta(
        table_id=TAGGED,
        field_name="tagged",
        type_name="Tagged",
        source_id="provisa-admin",
        catalog_name="main",
        schema_name="public",
        table_name="tagged",
        domain_id=META_DOMAIN_ID,
    )
    described = [
        {"id": ORDERS, "domain_id": "sales", "columns": [_column("email", ["reader"])]},
        {"id": STAFF, "domain_id": "hr", "columns": staff_columns},
    ]
    gov = build_governance_context(
        "reader", RLSContext.empty(), {}, ctx, described, role, relationships=[]
    )
    return gov.rls_rules[TAGGED].sql(dialect="postgres")


async def _read_under(control_plane, rule: str) -> set[tuple]:
    db = control_plane.org()
    async with db.acquire() as conn:
        read = await conn.execute_core(
            text(f"SELECT table_id, column_key FROM tagged WHERE {rule}")
        )
        rows = {tuple(r) for r in read.fetchall()}
    await db.close()
    return rows


def test_the_junction_is_read_as_a_tag_assignment_is():
    """By its object's domains, never the table scope, and by no role without catalog_read."""
    assert (META_DOMAIN_ID, "tagged") in TAG_ROW_VIEWS
    assert "tagged" not in META_ROW_SCOPED_VIEWS
    assert "tagged" not in DEFAULT_TIER_META_TABLES


SALARY = [_column("salary", ["hr"])]
LISTED = [_column("name", ["hr"], "listed"), _column("salary", ["hr"])]


@pytest.mark.parametrize("staff_columns", [SALARY, LISTED], ids=["unreached", "only listed"])
async def test_a_role_reads_no_tag_of_a_table_outside_its_domains(
    control_plane, tagged, staff_columns
):
    """A table it only lists too: its name is the role's to read, who tagged it is not."""
    rows = await _read_under(control_plane, _rule(staff_columns))
    assert {t for t, _c in rows} == {ORDERS}


async def test_a_tag_through_a_term_is_read_where_the_term_is_too(control_plane, tagged):
    """The row says who tagged the term: grade has its tag through hr's."""
    rows = await _read_under(control_plane, _rule(SALARY))
    assert rows == {(1, None), (1, "1:email"), (1, "1:note"), (1, "1:total")}
    both = {**READER, "domain_access": ["sales", "hr"]}
    assert (1, "1:grade") in await _read_under(control_plane, _rule(SALARY, both))


async def test_a_role_reads_the_edge_exactly_where_it_reads_the_assignment(control_plane, tagged):
    db = control_plane.org()
    read = {}
    async with db.acquire() as conn:
        await conn.execute_core(text(_META_TABLE_VIEWS["tag_assignments"]))
        for view in ("tag_assignments_meta", "tagged"):
            columns = TAG_ROW_VIEWS[(META_DOMAIN_ID, view)]
            rule = tag_row_predicate(READER, frozenset({"sales"}), columns).sql(dialect="postgres")
            own = "object_type IN ('table', 'column')" if view != "tagged" else "term_id IS NULL"
            rows = await conn.execute_core(
                text(f"SELECT object_key, tag_id FROM {view} WHERE {own} AND {rule}")
            )
            read[view] = {tuple(r) for r in rows.fetchall()}
    await db.close()
    assert read["tagged"] == read["tag_assignments_meta"]
    assert ("table:1", "approved") in read["tagged"]


async def test_a_role_that_only_lists_a_table_reads_no_tag_of_its_other_columns(
    control_plane, tagged
):
    """In a domain it reaches, whose table serves it no column."""
    db = control_plane.org()
    async with db.acquire() as conn:
        for column in ("name", "salary"):
            await conn.execute_core(
                insert(table_columns).values(
                    table_id=2, domain_id="hr", column_name=column, data_type="varchar"
                )
            )
            await conn.execute_core(
                insert(tag_assignments).values(
                    **_assigned(
                        "pii", "column", f"column:2:{column}", table_id=2, column_name=column
                    )
                )
            )
    await db.close()
    both = {**READER, "domain_access": ["sales", "hr"]}
    rows = await _read_under(control_plane, _rule(LISTED, both))
    # The table's own tag, and the listed column's; the salary's is not named.
    assert {r for r in rows if r[0] == STAFF} == {(STAFF, None), (STAFF, "2:name")}
