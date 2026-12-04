# Copyright (c) 2026 SimpleIsHard LLC
# Canary: b91e2890-8fb0-4a69-9f06-729c5cc065fc
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2259 (amended 2026-12-04): Context Health takes the navbar Domains filter. Asserted here:
the documents card counts the documents of the selected domains, a whole-org (*) document under
every selection; the classification card counts the detections on tables of the selected
domains; and clearing the selection counts everything the caller reads."""

# Requirements: REQ-2259

from __future__ import annotations

import types
import uuid
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any, cast

import pytest
from sqlalchemy import insert

from provisa.api.admin import context_views_router, reference_library_router
from provisa.core.schema_org import domains, registered_tables, sources
from provisa.profiler.schema import ensure_result_table

from tests.unit.gate_identity import serve_every_column

pytestmark = pytest.mark.asyncio

_REQUEST = cast(Any, types.SimpleNamespace(state=types.SimpleNamespace(role="admin")))


async def test_the_documents_card_counts_the_selected_domains(monkeypatch):
    docs = [
        types.SimpleNamespace(id=1, title="Sales handbook", domains=["sales"]),
        types.SimpleNamespace(id=2, title="HR policy", domains=["hr"]),
        types.SimpleNamespace(id=3, title="Code of conduct", domains=["*"]),
    ]

    class _Pool:
        @asynccontextmanager
        async def acquire(self):
            yield object()

    async def documents(conn):
        return docs

    async def cited_by(document_id, request):
        return {"terms": [], "drifted": 1, "tags": [], "tag_assignments": []}

    monkeypatch.setattr(reference_library_router, "_read_scope", lambda request: None)
    monkeypatch.setattr(reference_library_router, "_pool", lambda: _Pool())
    monkeypatch.setattr(reference_library_router.store, "documents", documents)
    monkeypatch.setattr(reference_library_router, "cited_by", cited_by)

    async def titles(selected: list[str] | None) -> list[str]:
        found = await reference_library_router.documents_reviews_due(_REQUEST, domains=selected)
        return [d["title"] for d in found["documents"]]

    assert await titles(["hr"]) == ["HR policy", "Code of conduct"]
    assert await titles(["ops"]) == ["Code of conduct"]
    assert await titles(None) == ["Sales handbook", "HR policy", "Code of conduct"]


async def test_the_classification_card_counts_the_selected_domains(control_plane, monkeypatch):
    serve_every_column(monkeypatch)
    db = control_plane.org()
    ids: dict[str, int] = {}
    async with db.acquire() as conn:
        await conn.execute_core(insert(sources).values(id="pg", type="postgresql"))
        for domain_id in ("sales", "hr"):
            await conn.execute_core(insert(domains).values(id=domain_id))
        for name, domain_id in (("orders", "sales"), ("payroll", "hr")):
            table_id = (
                await conn.execute_core(
                    insert(registered_tables)
                    .values(
                        source_id="pg", domain_id=domain_id, schema_name="public", table_name=name
                    )
                    .returning(registered_tables.c.id)
                )
            ).scalar_one()
            ids[name] = table_id
            runs = await ensure_result_table(conn, name, table_id, "runs")
            found = await ensure_result_table(conn, name, table_id, "classifications")
            run_id = str(uuid.uuid4())
            await conn.execute_core(
                insert(runs).values(
                    run_id=run_id,
                    run_time=datetime.now(UTC).replace(tzinfo=None),
                    status="succeeded",
                    sample_method="whole",
                )
            )
            await conn.execute_core(
                insert(found).values(
                    run_id=run_id,
                    run_time=datetime.now(UTC).replace(tzinfo=None),
                    physical_column="email",
                    kind="email",
                    status="suggested",
                )
            )

    async def _pool():
        return db

    monkeypatch.setattr(context_views_router, "_pool", _pool)
    monkeypatch.setattr(context_views_router, "_require_glossary_read", lambda request: None)
    monkeypatch.setattr(context_views_router, "require_active_org_id", lambda request: "acme")

    async def tables(selected: list[str] | None) -> list[int]:
        read = await context_views_router.classification_awaiting(_REQUEST, domains=selected)
        assert read["hidden"] == 0
        return sorted(t["tableId"] for t in read["tables"])

    try:
        assert await tables(["hr"]) == [ids["payroll"]]
        assert await tables(["sales"]) == [ids["orders"]]
        assert await tables(["ops"]) == []
        assert await tables(None) == sorted(ids.values())
    finally:
        await db.close()
