# Copyright (c) 2026 Kenneth Stott
# Canary: c58e1a9f-3b74-4d26-8e0b-1f9d6a2c7e43
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2495, its scenario: given a Power BI source over a workspace with a semantic model holding a
relationship between Sales and Customers and a measure Total Revenue, when discovery runs on it, a
relationship Sales to Customers and a metric Total Revenue are proposed -- each a proposal a person
accepts -- with its backing tables and its descriptions' glossary terms. Against the recorded API
fixture (tests/fixtures/powerbi/recorded_api.json)."""

# Requirements: REQ-2495
from __future__ import annotations

from typing import Any, cast

import httpx
import pytest
from sqlalchemy import insert, select

from provisa.core.database import Database
from provisa.core.schema_org import (
    domains,
    glossary_term_drafts,
    glossary_term_scans,
    metrics,
    registered_tables,
    relationship_candidates,
    sources,
    table_columns,
)
from provisa.discovery import bi_proposals, candidates
from provisa.discovery.analyzer import RelationshipCandidate
from provisa.discovery.bi_model import BIModel
from provisa.powerbi import api
from provisa.powerbi.scan import snapshot
from tests.unit.test_powerbi_source import NOW, Replay, _settings

#: The warehouse the model's tables are read from, as registered in Provisa.
_WAREHOUSE = {
    "sales": ("order_id", "customer_id", "amount", "order_date"),
    "customers": ("id", "name"),
}


async def _models() -> tuple[BIModel, ...]:
    async def pause(_seconds: float) -> None:
        return None

    async with httpx.AsyncClient(transport=httpx.MockTransport(Replay())) as client:
        result, definitions, events = await api.read(client, _settings(), NOW, pause)
    return snapshot("pbi", result, definitions, events).models


@pytest.fixture
async def plane(control_plane) -> Database:
    db = control_plane.org()
    async with db.acquire() as conn:
        await conn.execute_core(
            insert(sources).values(
                id="salesdb", type="sqlserver", host="sql.contoso.com", database="SalesDB"
            )
        )
        await conn.execute_core(
            insert(sources).values(id="pbi", type="powerbi", path="https://api.powerbi.com")
        )
        await conn.execute_core(insert(domains).values(id="sales"))
        for table_id, (table, columns) in enumerate(_WAREHOUSE.items(), 1):
            await conn.execute_core(
                insert(registered_tables).values(
                    id=table_id,
                    source_id="salesdb",
                    domain_id="sales",
                    schema_name="dbo",
                    table_name=table,
                )
            )
            for column in columns:
                await conn.execute_core(
                    insert(table_columns).values(
                        table_id=table_id, domain_id="sales", column_name=column, data_type="text"
                    )
                )
    return db


async def _discover(db: Database, monkeypatch: pytest.MonkeyPatch) -> list[bi_proposals.Kept]:
    models = await _models()

    async def read(_state: Any, source_id: str) -> tuple[BIModel, ...]:
        assert source_id == "pbi"
        return models

    # The type's bi_models reader, as its descriptor names it, answering from the recording.
    monkeypatch.setattr("provisa.powerbi.discovery.models", read)
    async with db.acquire() as conn:
        return await bi_proposals.discover(object(), cast(Any, conn), "pbi", "steward@contoso.com")


@pytest.mark.asyncio
async def test_relationship_sales_to_customers_is_proposed(
    plane: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    (kept,) = await _discover(plane, monkeypatch)
    async with plane.acquire() as conn:
        rows = (await conn.execute_core(select(relationship_candidates))).fetchall()
    (rel,) = rows
    assert (rel.source_table_id, rel.source_column, rel.target_table_id, rel.target_column) == (
        1,
        "customer_id",
        2,
        "id",
    )
    assert (rel.cardinality, rel.status, rel.scope) == ("many-to-one", "suggested", "bi:pbi")
    assert kept.relationships == (rel.id,)
    # Sales to Targets: Targets is read from a workbook, no registered table.
    assert [u["reason"] for u in kept.unresolved] == ["Targets is backed by no registered table"]


@pytest.mark.asyncio
async def test_metric_total_revenue_is_proposed_and_accepted(
    plane: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _discover(plane, monkeypatch)
    async with plane.acquire() as conn:
        held = {
            r["name"]: r
            for r in await bi_proposals.listed(cast(Any, conn), "pbi")
            if r["kind"] == "metric"
        }
        assert set(held) == {"total_revenue", "revenue_yo_y", "order_count"}
        total = held["total_revenue"]
        assert total["payload"]["expression"] == "SUM(sales.amount)"
        assert total["payload"]["definition"] == "SUM(Sales[Amount])"
        assert total["unresolved"] is None
        accepted = await bi_proposals.accept(cast(Any, conn), total["id"], "steward@contoso.com")
        assert accepted["status"] == "accepted"
        saved = (
            await conn.execute_core(select(metrics).where(metrics.c.name == "total_revenue"))
        ).fetchone()
    assert saved is not None
    assert saved.expression == "SUM(sales.amount)"
    assert saved.description == "Revenue from every order line"
    assert "SUM(Sales[Amount])" in saved.ai_context


@pytest.mark.asyncio
async def test_a_measure_not_read_exactly_cannot_be_accepted(
    plane: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _discover(plane, monkeypatch)
    async with plane.acquire() as conn:
        (yoy,) = [
            r
            for r in await bi_proposals.listed(cast(Any, conn), "pbi")
            if r["kind"] == "metric" and r["payload"]["name"] == "Revenue YoY"
        ]
        with pytest.raises(bi_proposals.ProposalRefused, match="cannot be accepted"):
            await bi_proposals.accept(cast(Any, conn), yoy["id"], None)


@pytest.mark.asyncio
async def test_backing_tables_are_proposed_with_their_sources(
    plane: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _discover(plane, monkeypatch)
    async with plane.acquire() as conn:
        tables = {
            r["name"]: r
            for r in await bi_proposals.listed(cast(Any, conn), "pbi")
            if r["kind"] == "table"
        }
        assert tables["Sales"]["payload"]["source_id"] == "salesdb"
        assert tables["Sales"]["payload"]["table_id"] == 1
        assert tables["Targets"]["unresolved"] == "its source expression names no database table"
        accepted = await bi_proposals.accept(cast(Any, conn), tables["Sales"]["id"], None)
    assert accepted["status"] == "accepted"


@pytest.mark.asyncio
async def test_descriptions_are_proposed_as_glossary_term_drafts(
    plane: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    (kept,) = await _discover(plane, monkeypatch)
    async with plane.acquire() as conn:
        scan = (
            await conn.execute_core(
                select(glossary_term_scans).where(glossary_term_scans.c.id == kept.term_scan)
            )
        ).fetchone()
        drafts = (
            await conn.execute_core(
                select(glossary_term_drafts).where(glossary_term_drafts.c.scan_id == kept.term_scan)
            )
        ).fetchall()
    assert (scan.status, scan.document_source) == ("done", "bi:pbi")
    assert {(d.name, d.definition, d.status) for d in drafts} == {
        ("Sales", "One row per order line", "draft"),
        ("CustomerKey", "The customer who placed the order", "draft"),
        ("Customer Name", "The customer's legal name", "draft"),
        ("Total Revenue", "Revenue from every order line", "draft"),
    }


@pytest.mark.asyncio
async def test_reading_again_keeps_a_decision(
    plane: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _discover(plane, monkeypatch)
    async with plane.acquire() as conn:
        (order_count,) = [
            r
            for r in await bi_proposals.listed(cast(Any, conn), "pbi")
            if r["kind"] == "metric" and r["payload"]["name"] == "Order Count"
        ]
        await bi_proposals.reject(cast(Any, conn), order_count["id"], None)
    await _discover(plane, monkeypatch)
    async with plane.acquire() as conn:
        again = [
            r
            for r in await bi_proposals.listed(cast(Any, conn), "pbi")
            if r["id"] == order_count["id"]
        ]
    assert [r["status"] for r in again] == ["rejected"]


async def _candidate_rows(db: Database) -> list[Any]:
    async with db.acquire() as conn:
        return list((await conn.execute_core(select(relationship_candidates))).fetchall())


@pytest.mark.asyncio
async def test_reading_again_keeps_a_rejected_relationship_until_rejections_are_cleared(
    plane: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _discover(plane, monkeypatch)
    (proposed,) = await _candidate_rows(plane)
    async with plane.acquire() as conn:
        await candidates.reject(cast(Any, conn), proposed.id, "not a real join")
    (rejected,) = await _candidate_rows(plane)

    (kept,) = await _discover(plane, monkeypatch)
    assert await _candidate_rows(plane) == [rejected]
    assert (rejected.status, rejected.rejection_reason) == ("rejected", "not a real join")
    assert kept.relationships == (rejected.id,)

    async with plane.acquire() as conn:
        assert await candidates.clear_rejections(cast(Any, conn)) == 1
    await _discover(plane, monkeypatch)
    assert [r.status for r in await _candidate_rows(plane)] == ["suggested"]


@pytest.mark.asyncio
async def test_a_discovery_run_storing_a_rejected_pair_suggests_it_again(
    plane: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The other callers of store_candidates: a run stores the pair a person is deciding now, and
    deciding it needs it suggested."""
    await _discover(plane, monkeypatch)
    (proposed,) = await _candidate_rows(plane)
    async with plane.acquire() as conn:
        await candidates.reject(cast(Any, conn), proposed.id, "not a real join")
        stored = await candidates.store_candidates(
            cast(Any, conn),
            [RelationshipCandidate(1, "customer_id", 2, "id", "many-to-one", 0.7, "asked again")],
            "run:1",
        )
    (again,) = await _candidate_rows(plane)
    assert stored == [proposed.id]
    assert (again.status, again.scope, again.confidence) == ("suggested", "run:1", 0.7)


@pytest.mark.asyncio
async def test_a_source_that_reads_no_bi_model_is_refused(plane: Database) -> None:
    async with plane.acquire() as conn:
        with pytest.raises(bi_proposals.ProposalRefused, match="reads no BI model"):
            await bi_proposals.discover(object(), cast(Any, conn), "salesdb", None)
