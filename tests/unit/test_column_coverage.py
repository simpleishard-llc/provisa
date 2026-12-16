# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 7a6d8077-75f8-4d73-a6f8-08ad44cfc1dd
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1387 (amended 2026-12-07, COVERAGE STATES): a non-technical column is in exactly one
coverage state -- covered (an identifier of a class, or grounding a property term that is not
draft), provisional (grounding a draft term), not modeled (carrying the not modeled system tag) or
uncovered (described or undescribed). The coverage percentage is covered and provisional over every
non-technical column that is not not-modeled.

Asserted here: the state rule, the percentage, the not modeled system tag (column only, applied and
removed as technical is, leaving the column out of the ontology), and the counts and named
uncovered columns Context Health reads, over a registered table.
"""

# Requirements: REQ-1387, REQ-1375

from __future__ import annotations

import types
from contextlib import asynccontextmanager
from typing import Any, cast

import pytest
from sqlalchemy import delete, insert, update

from provisa.api.admin import context_views_router
from provisa.core.column_coverage import Coverage, RefTerm, coverage_state
from provisa.core.models import SYSTEM_TAGS, Column, Table, TagAssignment
from provisa.core.ontology_exclusion import NOT_MODELED_TAG, excluded_columns, excludes
from provisa.core.repositories import glossary as glossary_repo
from provisa.core.repositories import table as table_repo
from provisa.core.repositories import tag as tag_repo
from provisa.core.schema_org import domains, glossary_term_refs, registered_tables, sources

from tests.unit.gate_identity import serve_every_column

# ---------------------------------------------------------------------------
# The state rule
# ---------------------------------------------------------------------------


def test_a_column_identifying_a_class_is_covered():
    assert coverage_state(not_modeled=False, ref=RefTerm(is_class=True, status="draft")) == (
        "covered"
    )


def test_a_column_grounding_an_approved_property_term_is_covered():
    assert coverage_state(not_modeled=False, ref=RefTerm(is_class=False, status="approved")) == (
        "covered"
    )


def test_a_column_grounding_a_draft_term_is_provisional():
    assert coverage_state(not_modeled=False, ref=RefTerm(is_class=False, status="draft")) == (
        "provisional"
    )


def test_a_column_tagged_not_modeled_is_not_modeled():
    assert coverage_state(not_modeled=True, ref=None) == "not_modeled"


def test_a_column_with_no_term_and_no_tag_is_uncovered():
    assert coverage_state(not_modeled=False, ref=None) == "uncovered"


def test_the_percentage_counts_neither_part_for_not_modeled():
    shown = Coverage(
        covered=3, provisional=1, not_modeled=5, uncovered_described=2, uncovered_undescribed=2
    )
    assert shown.uncovered == 4
    # (3 + 1) / (3 + 1 + 4): the five not modeled columns are in neither part.
    assert shown.percent == 50.0


def test_no_column_to_count_has_no_percentage():
    assert Coverage(0, 0, 4, 0, 0).percent is None


# ---------------------------------------------------------------------------
# The not modeled system tag
# ---------------------------------------------------------------------------


def test_not_modeled_is_a_column_system_tag_like_technical():
    tag = next(t for t in SYSTEM_TAGS if t.id == NOT_MODELED_TAG)
    technical = next(t for t in SYSTEM_TAGS if t.id == "technical")
    assert tag.is_system
    assert tag.applies_to == ["column"]
    assert (tag.reason_policy, tag.expires_policy) == (
        technical.reason_policy,
        technical.expires_policy,
    )
    assert ";" not in tag.description  # inlined into view DDL split on ';'


def test_not_modeled_excludes_only_a_column():
    assert excludes(NOT_MODELED_TAG, "column")
    assert not excludes(NOT_MODELED_TAG, "table")
    assert not excludes(NOT_MODELED_TAG, "domain")


# ---------------------------------------------------------------------------
# Over a registered table
# ---------------------------------------------------------------------------


@asynccontextmanager
async def _conn(control_plane):
    with control_plane.engine().begin() as c:
        c.exec_driver_sql('SET LOCAL search_path TO "org_default"')
        c.execute(insert(domains).values(id="d", description=""))
        c.execute(insert(domains).values(id="other", description=""))
        # REQ-1387 (amended 2026-12-15): Context Health reads no derived table, so these are a data source's.
        c.execute(insert(sources).values(id="pg", type="postgresql"))
    async with control_plane.org().acquire() as conn:
        yield conn


_DESCRIBED = {"remarks": "Free text the clerk wrote", "notes": "What the buyer asked for"}


def _tbl(name: str, columns: list[str], domain: str = "d") -> Table:
    return Table(
        source_id="pg",
        domain_id=domain,
        schema_name="s",
        table_name=name,
        columns=[
            Column(name=c, data_type="text", visible_to=[], description=_DESCRIBED.get(c))
            for c in columns
        ],
    )


def _tag(tag_id: str, table_id: int, column: str) -> TagAssignment:
    return TagAssignment(tag_id=tag_id, object_type="column", table_id=table_id, column_name=column)


async def _term_id(conn, table_id: int, column: str) -> int:
    term = await glossary_repo.get_term_by_ref(conn, table_id, column)
    assert term is not None, column
    return term["id"]


async def _release(conn, table_id: int, column: str) -> None:
    """The column's ref released to no term (REQ-1387: a ref moved off and placed nowhere)."""
    await conn.execute_core(
        delete(glossary_term_refs).where(
            (glossary_term_refs.c.table_id == table_id)
            & (glossary_term_refs.c.column_name == column)
        )
    )


async def _orders(conn) -> int:
    """orders: order_ref the class's identifier (a draft class), total grounding an approved
    property term, status a draft one, notes not modeled, remarks uncovered and described, misc
    uncovered and undescribed, load_ts technical by its first registration."""
    columns = ["order_ref", "total", "status", "notes", "remarks", "misc", "load_ts"]
    table_id = await table_repo.upsert(conn, _tbl("orders", columns))
    assert await excluded_columns(conn, table_id) == {"load_ts"}
    await conn.execute_core(
        update(registered_tables)
        .where(registered_tables.c.id == table_id)
        .values(class_term_id=await _term_id(conn, table_id, "order_ref"))
    )
    total = await _term_id(conn, table_id, "total")
    await glossary_repo.set_definition(conn, total, "What the buyer pays for the order")
    await glossary_repo.approve_term(conn, total, by=None)
    await tag_repo.assign(conn, _tag(NOT_MODELED_TAG, table_id, "notes"))
    await _release(conn, table_id, "remarks")
    await _release(conn, table_id, "misc")
    return table_id


@pytest.mark.asyncio
async def test_tagging_a_column_not_modeled_takes_it_out_of_the_ontology(control_plane):
    async with _conn(control_plane) as conn:
        table_id = await table_repo.upsert(conn, _tbl("orders", ["total", "notes"]))
        assert await glossary_repo.get_term_by_ref(conn, table_id, "notes") is not None
        await tag_repo.assign(conn, _tag(NOT_MODELED_TAG, table_id, "notes"))
        assert await excluded_columns(conn, table_id) == {"notes"}
        assert await glossary_repo.get_term_by_ref(conn, table_id, "notes") is None
        # Removed as the technical tag is: the column derives its term again.
        removed = await tag_repo.unassign(
            conn, NOT_MODELED_TAG, f"column:{table_id}:notes", "column"
        )
        assert removed
        assert await glossary_repo.get_term_by_ref(conn, table_id, "notes") is not None


@pytest.mark.asyncio
async def test_each_column_is_in_exactly_one_state(control_plane):
    from provisa.core.column_coverage import column_coverage

    async with _conn(control_plane) as conn:
        table_id = await _orders(conn)
        rows = await column_coverage(conn)
    states = {(r.column, r.state, r.described) for r in rows if r.table_id == table_id}
    assert states == {
        ("order_ref", "covered", False),
        ("total", "covered", False),
        ("status", "provisional", False),
        ("notes", "not_modeled", True),
        ("remarks", "uncovered", True),
        ("misc", "uncovered", False),
    }


@pytest.mark.asyncio
async def test_a_technical_table_has_no_column_to_cover(control_plane):
    from provisa.core.column_coverage import column_coverage

    async with _conn(control_plane) as conn:
        table_id = await table_repo.upsert(conn, _tbl("loads", ["batch_note"]))
        await tag_repo.assign(
            conn, TagAssignment(tag_id="technical", object_type="table", table_id=table_id)
        )
        rows = await column_coverage(conn)
    assert [r for r in rows if r.table_id == table_id] == []


_REQUEST = cast(Any, types.SimpleNamespace(state=types.SimpleNamespace(role="admin")))


@pytest.mark.asyncio
async def test_context_health_reads_the_four_counts_and_the_uncovered_columns(
    control_plane, monkeypatch
):
    serve_every_column(monkeypatch)
    async with _conn(control_plane) as conn:
        table_id = await _orders(conn)
        other = await table_repo.upsert(conn, _tbl("visits", ["misc"], domain="other"))
        await _release(conn, other, "misc")
    db = control_plane.org()

    async def _pool():
        return db

    monkeypatch.setattr(context_views_router, "_pool", _pool)
    monkeypatch.setattr(context_views_router, "_require_glossary_read", lambda request: None)
    monkeypatch.setattr(context_views_router, "require_active_org_id", lambda request: "acme")
    try:
        read = await context_views_router.column_coverage_in_context(_REQUEST, domains=["d"])
        assert read["counts"] == {
            "covered": 2,
            "provisional": 1,
            "notModeled": 1,
            "uncoveredDescribed": 1,
            "uncoveredUndescribed": 1,
        }
        # (2 + 1) / (2 + 1 + 2)
        assert read["percent"] == 60.0
        assert read["target"] is None  # the operator's; unset unless set
        assert read["uncovered"] == [
            {
                "tableId": table_id,
                "tableRef": "pg.s.orders",
                "column": "misc",
                "described": False,
            },
            {
                "tableId": table_id,
                "tableRef": "pg.s.orders",
                "column": "remarks",
                "described": True,
            },
        ]
        assert read["hidden"] == 0
        everything = await context_views_router.column_coverage_in_context(_REQUEST, domains=None)
        assert everything["counts"]["uncoveredUndescribed"] == 2
    finally:
        await db.close()


def test_the_not_modeled_rows_never_reach_an_uncovered_list():
    from provisa.core.column_coverage import ColumnCoverage, tally

    rows = [
        ColumnCoverage(1, "s.p.t", "d", "a", "covered", False),
        ColumnCoverage(1, "s.p.t", "d", "b", "not_modeled", True),
        ColumnCoverage(1, "s.p.t", "d", "c", "uncovered", True),
    ]
    assert tally(rows) == Coverage(1, 0, 1, 1, 0)


# ---------------------------------------------------------------------------
# A described uncovered column offered as a draft property term (REQ-1387, amended 2026-12-07)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_described_uncovered_column_drafts_a_property_term_from_its_description(
    control_plane,
):
    from provisa.core.column_coverage import column_coverage

    async with _conn(control_plane) as conn:
        table_id = await _orders(conn)
        drafted = await glossary_repo.draft_term_from_description(conn, table_id, "remarks")
        term = await glossary_repo.get_term_by_ref(conn, table_id, "remarks")
        rows = await column_coverage(conn)
    assert term is not None
    assert term["id"] == drafted["id"]
    assert term["name"] == drafted["name"]
    # Its definition is the column's description, and it is left a draft for the steward.
    assert term["definition"] == _DESCRIBED["remarks"]
    assert term["status"] == "draft"
    states = {r.column: r.state for r in rows if r.table_id == table_id}
    assert states["remarks"] == "provisional"


@pytest.mark.asyncio
async def test_an_undescribed_uncovered_column_drafts_no_term(control_plane):
    async with _conn(control_plane) as conn:
        table_id = await _orders(conn)
        with pytest.raises(glossary_repo.ColumnNotDraftable) as refused:
            await glossary_repo.draft_term_from_description(conn, table_id, "misc")
        assert await glossary_repo.get_term_by_ref(conn, table_id, "misc") is None
    assert refused.value.code == "glossary.column_undescribed"


@pytest.mark.asyncio
async def test_a_column_already_grounding_a_term_drafts_no_other(control_plane):
    async with _conn(control_plane) as conn:
        table_id = await _orders(conn)
        held = await _term_id(conn, table_id, "total")
        with pytest.raises(glossary_repo.ColumnNotDraftable) as refused:
            await glossary_repo.draft_term_from_description(conn, table_id, "total")
        assert await _term_id(conn, table_id, "total") == held
    assert refused.value.code == "glossary.column_covered"


@pytest.mark.asyncio
async def test_a_not_modeled_column_drafts_no_term(control_plane):
    async with _conn(control_plane) as conn:
        table_id = await _orders(conn)
        with pytest.raises(glossary_repo.ColumnNotDraftable) as refused:
            await glossary_repo.draft_term_from_description(conn, table_id, "notes")
    assert refused.value.code == "glossary.column_excluded"


@pytest.mark.asyncio
async def test_context_health_drafts_the_term_in_one_action(control_plane, monkeypatch):
    from unittest.mock import AsyncMock

    from provisa.api.admin import glossary_router

    serve_every_column(monkeypatch)
    async with _conn(control_plane) as conn:
        table_id = await _orders(conn)
    db = control_plane.org()

    async def _pool():
        return db

    async def _notify(org_id: str, reason: str) -> None:
        return None

    for router in (glossary_router, context_views_router):
        monkeypatch.setattr(router, "_pool", _pool)
        monkeypatch.setattr(router, "require_active_org_id", lambda request: "acme")
    monkeypatch.setattr(glossary_router, "_notify", _notify)
    monkeypatch.setattr("provisa.api.admin.reference_library_router.embed_terms", AsyncMock())
    monkeypatch.setattr(glossary_router, "_require_glossary_rw", lambda request: None)
    monkeypatch.setattr(glossary_router, "_authority", lambda request: None)
    monkeypatch.setattr(glossary_router, "_is_org_curator", lambda request: True)
    monkeypatch.setattr(context_views_router, "_require_glossary_read", lambda request: None)

    async def _json():
        return {"table_id": table_id, "column_name": "remarks"}

    request = cast(Any, types.SimpleNamespace(state=_REQUEST.state, json=_json))
    try:
        drafted = await glossary_router.draft_term_from_description(request)
        read = await context_views_router.column_coverage_in_context(_REQUEST, domains=["d"])
        assert read["counts"]["provisional"] == 2
        assert read["counts"]["uncoveredDescribed"] == 0
        assert [c["column"] for c in read["uncovered"]] == ["misc"]
        async with db.acquire() as conn:
            term = await glossary_repo.get_term_by_ref(conn, table_id, "remarks")
        assert term is not None and term["id"] == drafted["id"]
        assert term["status"] == "draft"
    finally:
        await db.close()
