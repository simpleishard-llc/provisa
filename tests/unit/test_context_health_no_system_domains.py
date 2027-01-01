# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 31ea652e-2d8f-40a9-a880-1d9cc0ef43d4
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1387 (amended 2026-12-15, CONTEXT HEALTH NEVER INCLUDES THE SYSTEM DOMAINS): Context Health
never counts, lists or links anything in a system domain (meta, ontology, ops) or a derived or
internal table (``__derived__`` and the like), on every card, whatever domains the caller can see.

Asserted here, each card's read with a table of the meta domain (technical taken off it, so only
this rule leaves it out) and a derived table present beside a table of a data domain: coverage and
its uncovered columns, the classification detections awaiting a decision, the tag losses, the
suspicious relationships (the names disagreeing on kind and the data checks) and the consistency
model, the stewardship summary, the drift, the entity tables without a key, the identifier
conflicts and oversized blocks, and the documents with reviews due. With no narrowing, as the
default demo opens the page.
"""

# Requirements: REQ-1387

from __future__ import annotations

import types
import uuid
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any, cast
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import insert
from sqlalchemy.dialects.postgresql import insert as pg_insert

from provisa.api.admin import (
    context_views_router,
    entities_router,
    glossary_router,
    reference_library_router,
    relationship_checks_router,
)
from provisa.core import relationship_checks as checks
from provisa.core.health_scope import health_relationship, health_scope, health_table
from provisa.core.schema_org import (
    domains,
    glossary_tag_losses,
    registered_tables,
    relationships,
    sources,
    table_columns,
)
from provisa.profiler.schema import ensure_result_table

from tests.unit.gate_identity import serve_every_column

_REQUEST = cast(Any, types.SimpleNamespace(state=types.SimpleNamespace(role="admin")))

#: The tables seeded: (name, source, domain). ``tags`` is a meta table, ``fact_pet_inquiries`` a
#: derived one in a data domain (the maintainer's screenshot, 2026-12-15).
_TABLES = (
    ("orders", "pg", "sales"),
    ("tags", "provisa-admin", "meta"),
    ("fact_pet_inquiries", "__derived__", "sales"),
)


# -- the rule -----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("domain", "source", "held"),
    [
        ("sales", "pg", True),
        ("meta", "provisa-admin", False),
        ("ontology", "pg", False),
        ("ops", "provisa-otel", False),
        ("sales", "__derived__", False),
        ("sales", "provisa-otel", False),
    ],
)
def test_a_table_is_in_context_health_unless_system_or_built_in(domain, source, held):
    assert health_table(domain, source) is held


def test_a_term_or_document_is_left_out_only_when_of_system_domains_alone():
    assert health_scope([])
    assert health_scope(["sales"])
    assert health_scope(["sales", "meta"])
    assert health_scope(["*"])
    assert not health_scope(["meta"])
    assert not health_scope(["ops", "ontology"])


def test_a_relationship_is_in_context_health_when_every_table_it_joins_is():
    held = {1, 2}
    assert health_relationship({"source_table_id": 1, "target_table_id": 2}, held)
    assert health_relationship({"source_table_id": 1, "target_table_id": None}, held)
    assert not health_relationship({"source_table_id": 1, "target_table_id": 3}, held)
    assert not health_relationship(
        {"source_table_id": 1, "target_table_id": 2, "via_table_id": 3}, held
    )


# -- over a control plane -----------------------------------------------------------------------


async def _seed(conn) -> dict[str, int]:
    """The three tables of :data:`_TABLES`, each with an ``id`` and a ``note`` column; technical
    taken off the meta table, so its coverage is left out by this rule alone."""
    for source_id, kind in (
        ("pg", "postgresql"),
        ("__derived__", "derived"),
        ("provisa-admin", "postgresql"),
    ):
        await conn.execute_core(
            pg_insert(sources).values(id=source_id, type=kind).on_conflict_do_nothing()
        )
    for domain_id in ("sales", "meta"):
        await conn.execute_core(
            pg_insert(domains).values(id=domain_id, description="").on_conflict_do_nothing()
        )
    ids: dict[str, int] = {}
    for name, source_id, domain_id in _TABLES:
        ids[name] = (
            await conn.execute_core(
                insert(registered_tables)
                .values(
                    source_id=source_id,
                    domain_id=domain_id,
                    schema_name="s",
                    table_name=name,
                    technical_removed=True,
                )
                .returning(registered_tables.c.id)
            )
        ).scalar_one()
        for column in ("id", "note"):
            await conn.execute_core(
                insert(table_columns).values(table_id=ids[name], column_name=column, visible_to=[])
            )
    return ids


@pytest.fixture
async def plane(control_plane, monkeypatch):
    """The org's database with :func:`_seed`'s tables, every column served, and each router's
    pool and guards bound to it."""
    serve_every_column(monkeypatch)
    db = control_plane.org()
    async with db.acquire() as conn:
        ids = await _seed(conn)

    async def _pool():
        return db

    for router in (context_views_router, glossary_router, entities_router):
        monkeypatch.setattr(router, "_pool", _pool)
    monkeypatch.setattr(context_views_router, "_require_glossary_read", lambda request: None)
    monkeypatch.setattr(context_views_router, "require_active_org_id", lambda request: "acme")
    monkeypatch.setattr(glossary_router, "_require_glossary_read", lambda request: None)
    monkeypatch.setattr(glossary_router, "require_active_org_id", lambda request: "acme")
    monkeypatch.setattr(glossary_router, "_authority", lambda request: None)
    monkeypatch.setattr(entities_router, "_require_steward", lambda request: None)
    monkeypatch.setattr(entities_router, "allowed_domains_request", lambda request: None)
    try:
        yield types.SimpleNamespace(db=db, ids=ids)
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_coverage_counts_and_lists_no_system_or_derived_column(plane):
    read = await context_views_router.column_coverage_in_context(_REQUEST, domains=None)
    assert {c["tableRef"] for c in read["uncovered"]} == {"pg.s.orders"}
    assert read["counts"]["uncoveredUndescribed"] == 2
    assert read["hidden"] == 0


@pytest.mark.asyncio
async def test_classification_awaiting_counts_no_system_or_derived_table(plane):
    async with plane.db.acquire() as conn:
        for name, table_id in plane.ids.items():
            runs = await ensure_result_table(conn, name, table_id, "runs")
            found = await ensure_result_table(conn, name, table_id, "classifications")
            run_id = str(uuid.uuid4())
            now = datetime.now(UTC).replace(tzinfo=None)
            await conn.execute_core(
                insert(runs).values(
                    run_id=run_id, run_time=now, status="succeeded", sample_method="whole"
                )
            )
            await conn.execute_core(
                insert(found).values(
                    run_id=run_id,
                    run_time=now,
                    physical_column="note",
                    kind="email",
                    status="suggested",
                )
            )
    read = await context_views_router.classification_awaiting(_REQUEST, domains=None)
    assert [t["tableId"] for t in read["tables"]] == [plane.ids["orders"]]
    assert read["hidden"] == 0


@pytest.mark.asyncio
async def test_tags_lost_lists_no_loss_on_a_system_or_derived_table(plane):
    async with plane.db.acquire() as conn:
        for name, source_id, _domain in _TABLES:
            await conn.execute_core(
                insert(glossary_tag_losses).values(
                    table_id=plane.ids[name],
                    table_ref=f"{source_id}.s.{name}",
                    column_name="note",
                    tag_id="pii",
                    term_name="note",
                )
            )
    read = await context_views_router.tags_lost(_REQUEST, domains=None)
    assert [loss["tableRef"] for loss in read["losses"]] == ["pg.s.orders"]
    assert read["count"] == 1


async def _relationship(conn, rel_id: str, source: int, target: int, kind: str) -> None:
    await conn.execute_core(
        insert(relationships).values(
            id=rel_id,
            source_table_id=source,
            target_table_id=target,
            source_column="id",
            target_column="id",
            cardinality="many-to-one",
            relation_kind=kind,
            cypher_type="TAG",
        )
    )


@pytest.mark.asyncio
async def test_suspicious_relationships_read_no_system_or_derived_relationship(plane):
    """Relationships named TAG disagreeing on kind (the screenshot's meta:derived_tags:tags and
    the like) between system and derived tables are neither named nor checked; the one of the
    data domain is read."""
    orders, tags, facts = (plane.ids[n] for n in ("orders", "tags", "fact_pet_inquiries"))
    async with plane.db.acquire() as conn:
        await _relationship(conn, "meta:tags:tags", tags, tags, "related")
        await _relationship(conn, "order-tag", orders, tags, "lookup")
        await _relationship(conn, "fact-order", facts, orders, "hierarchical")
        await _relationship(conn, "order-order", orders, orders, "lookup")
        served = await checks.served_names(conn)
        checked = await checks.checked_relationships(conn)
        model = await relationship_checks_router.health_model(conn)
    assert [r["id"] for r in served] == ["order-order"]
    assert checks.name_kind_disagreements(served) == []
    assert [r["id"] for r in checked] == ["order-order"]
    assert [r["id"] for r in model.rels] == ["order-order"]


@pytest.mark.asyncio
async def test_the_stewardship_summary_names_no_term_of_the_system_domains_only(plane, monkeypatch):
    summary = {
        "agent_visible": [{"term_id": 1, "name": "order"}, {"term_id": 2, "name": "tag"}],
        "waiting_on_one_approval": [{"term_id": 3, "name": "trace", "approve": []}],
        "approved_not_grounded": [{"term_id": 4, "name": "note"}],
    }

    async def stewardship_summary(conn):
        return summary

    async def term_domains(conn):
        return {1: {"sales"}, 2: {"meta"}, 3: {"ops", "ontology"}, 4: {"sales", "meta"}}

    monkeypatch.setattr(glossary_router.glossary_repo, "stewardship_summary", stewardship_summary)
    monkeypatch.setattr(glossary_router.glossary_repo, "term_domains", term_domains)
    read = await glossary_router.stewardship(_REQUEST)
    assert read == {
        "agent_visible": [{"term_id": 1, "name": "order"}],
        "waiting_on_one_approval": [],
        "approved_not_grounded": [{"term_id": 4, "name": "note"}],
    }


@pytest.mark.asyncio
async def test_the_drift_tells_no_term_of_the_system_domains_only(plane, monkeypatch):
    from provisa.core import term_drift

    def drift(org_id, env):
        return {
            "has_history": True,
            "terms": [
                {"name": "order", "change": "lost"},
                {"name": "tag", "change": "lost"},
            ],
        }

    async def ids(conn):
        return {"order": 1, "tag": 2}

    async def term_domains(conn):
        return {1: {"sales"}, 2: {"meta"}}

    monkeypatch.setattr(term_drift, "drift", drift)
    monkeypatch.setattr(term_drift, "counted", lambda rows: {"lost": len(rows)})
    monkeypatch.setattr(glossary_router, "_term_ids_by_name", ids)
    monkeypatch.setattr(glossary_router.glossary_repo, "term_domains", term_domains)
    read = await glossary_router.ontology_drift(_REQUEST, domains=None)
    assert [t["name"] for t in read["terms"]] == ["order"]
    assert read["counts"] == {"lost": 1}


@pytest.mark.asyncio
async def test_unresolvable_tables_list_no_system_or_derived_table(plane, monkeypatch):
    async def unresolvable_tables(conn):
        return [
            {
                "entity": "party",
                "table_id": plane.ids[name],
                "table_name": name,
                "domain_id": domain_id,
                "columns": ["note"],
            }
            for name, _source, domain_id in _TABLES
        ]

    monkeypatch.setattr(entities_router.groundings, "unresolvable_tables", unresolvable_tables)
    read = await entities_router.unresolvable_tables(_REQUEST, domains=None)
    assert [t["table_name"] for t in read["tables"]] == ["orders"]
    assert read["hidden_count"] == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("route", "reader", "listed"),
    [
        ("vetoed_pairs", "vetoes", "vetoes"),
        ("oversized_blocks", "blocks", "blocks"),
        ("held_hub_rows", "held_hub_rows", "held"),
    ],
)
async def test_identifier_conflicts_and_blocks_read_no_system_or_derived_domain(
    plane, monkeypatch, route, reader, listed
):
    """An entity fed only by a meta table or a derived table is read in no domain; one fed by a
    data table is read in its domain alone. The caller reads every kept value as it is: which
    values a role reads is REQ-203's, asserted in test_entity_reads_governed.py."""
    from provisa.api import _entity_tables

    async def kept_reads(_conn, _role):
        return types.SimpleNamespace(
            table=lambda *_place: True,
            entity=lambda *_place: True,
            approved=AsyncMock(),
        )

    async def entity_sources(conn):
        return [
            {"entity": "party", "domain_id": "sales", "source_id": "pg"},
            {"entity": "party", "domain_id": "meta", "source_id": "provisa-admin"},
            {"entity": "tag", "domain_id": "meta", "source_id": "provisa-admin"},
            {"entity": "fact", "domain_id": "sales", "source_id": "__derived__"},
        ]

    asked: list[tuple[str, list[str]]] = []

    async def read_rows(name, fed):
        asked.append((name, fed))
        # A vetoed pair carries the two rows it holds.
        # A held hub row (REQ-2375) carries its key and the domains it gathers from.
        held = {"entity": name, "hub_key": "k1", "rows": [{"source_table": "orders"}]}
        return [{**held, "domain_id": d, "domains": [{"domain_id": d, "name": None}]} for d in fed]

    monkeypatch.setattr(entities_router.groundings, "entity_sources", entity_sources)
    monkeypatch.setattr(_entity_tables, reader, read_rows)
    monkeypatch.setattr("provisa.api._entity_admission.kept_reads", kept_reads)
    read = await getattr(entities_router, route)(_REQUEST, domains=None)
    assert asked == [("party", ["sales"])]
    assert [(r["entity"], r["domain_id"]) for r in read[listed]] == [("party", "sales")]


@pytest.mark.asyncio
async def test_documents_with_reviews_due_name_none_of_the_system_domains_only(monkeypatch):
    docs = [
        types.SimpleNamespace(id=1, title="Sales handbook", domains=["sales"]),
        types.SimpleNamespace(id=2, title="Tag reference", domains=["meta"]),
        types.SimpleNamespace(id=3, title="Trace guide", domains=["ops", "ontology"]),
        types.SimpleNamespace(id=4, title="Code of conduct", domains=["*"]),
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
    read = await reference_library_router.documents_reviews_due(_REQUEST, domains=None)
    assert [d["title"] for d in read["documents"]] == ["Sales handbook", "Code of conduct"]
