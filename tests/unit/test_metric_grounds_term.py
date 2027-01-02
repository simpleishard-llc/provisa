# Copyright (c) 2026 Kenneth Stott
# Canary: 0f6b2d83-41c9-4e7a-b5d2-8c3e91a7f640
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1387 (amended 2026-12-19, A METRIC GROUNDS ITS TERM): a term a metric names (REQ-2243) is
grounded through that metric when the metric's expression reads a registered table that resolves.
A retired metric, a metric whose term is removed, and a metric reading no registered table ground
nothing. The admission rule counts it, the term's detail names the metric, and drift grades it."""

# Requirements: REQ-1387, REQ-2243

from __future__ import annotations

import pytest
from sqlalchemy import insert, update

from provisa.core import env_files, term_drift
from provisa.core.glossary import GROUNDED, NOT_GROUNDED, metric_groundings
from provisa.core.repositories import glossary as glossary_repo
from provisa.core.schema_org import domains, glossary_terms, metrics, registered_tables, sources


# --- the rule ---------------------------------------------------------------------------------


def test_a_metric_grounds_its_term_through_a_table_it_reads():
    found = metric_groundings(
        [
            ("adoption_rate", "COUNT(adopters.id) / COUNT(accounts.id)", 7),
            ("ghost", "SUM(nowhere.amount)", 8),
            ("composed", "metric('adoption_rate') * 100", 9),
        ],
        {"accounts", "orders"},
    )
    assert found == {7: ["adoption_rate"]}


def test_every_metric_grounding_a_term_is_named():
    found = metric_groundings(
        [("b", "SUM(orders.amount)", 1), ("a", "COUNT(orders.id)", 1)], {"orders"}
    )
    assert found == {1: ["a", "b"]}


# --- the live model ---------------------------------------------------------------------------


@pytest.fixture
async def plane(control_plane):
    """A registered table ``accounts`` (aliased ``customer_accounts``) and an approved, defined
    term ``adoption rate`` holding no column and no table, which the metric ``adoption_rate``
    names."""
    db = control_plane.org()
    async with db.acquire() as conn:
        await conn.execute_core(insert(sources).values(id="pg", type="postgresql"))
        await conn.execute_core(insert(domains).values(id="sales"))
        await conn.execute_core(
            insert(registered_tables).values(
                source_id="pg",
                domain_id="sales",
                schema_name="public",
                table_name="accounts",
                alias="customer_accounts",
            )
        )
        term_id = (
            await conn.execute_core(
                insert(glossary_terms)
                .values(
                    name="adoption rate",
                    definition="The share of accounts that adopted the product.",
                    approved=True,
                )
                .returning(glossary_terms.c.id)
            )
        ).scalar_one()
        await conn.execute_core(
            insert(metrics).values(
                name="adoption_rate",
                expression="COUNT(customer_accounts.adopted_at) / COUNT(customer_accounts.id)",
                term_id=term_id,
            )
        )
    try:
        yield db, term_id
    finally:
        await db.close()


async def _read(db, term_id: int) -> tuple[str, bool, dict]:
    async with db.acquire() as conn:
        grounding = (await glossary_repo.grounding(conn))[term_id]
        live = term_id in (await glossary_repo.agent_visible(conn)).named
        term = await glossary_repo.get_term(conn, term_id)
    assert term is not None
    return grounding, live, term


@pytest.mark.asyncio
async def test_a_term_with_only_a_metric_is_grounded_and_live(plane):
    db, term_id = plane
    grounding, live, term = await _read(db, term_id)
    assert grounding == GROUNDED
    assert live
    assert term["grounding_metrics"] == ["adoption_rate"]
    # The metric grounds the term; it holds no column and no table, so it is still a Concept.
    assert term["is_abstract"] is True
    async with db.acquire() as conn:
        summary = await glossary_repo.stewardship_summary(conn)
    assert "adoption rate" not in {t["name"] for t in summary["approved_not_grounded"]}
    assert "adoption rate" in {t["name"] for t in summary["agent_visible"]}


@pytest.mark.asyncio
async def test_retiring_the_metric_withdraws_the_grounding(plane):
    db, term_id = plane
    async with db.acquire() as conn:
        await conn.execute_core(
            update(metrics).where(metrics.c.name == "adoption_rate").values(retired=True)
        )
    grounding, live, term = await _read(db, term_id)
    assert (grounding, live, term["grounding_metrics"]) == (NOT_GROUNDED, False, [])


@pytest.mark.asyncio
async def test_removing_the_metrics_term_withdraws_the_grounding(plane):
    db, term_id = plane
    async with db.acquire() as conn:
        await conn.execute_core(
            update(metrics).where(metrics.c.name == "adoption_rate").values(term_id=None)
        )
    grounding, live, term = await _read(db, term_id)
    assert (grounding, live, term["grounding_metrics"]) == (NOT_GROUNDED, False, [])


@pytest.mark.asyncio
async def test_a_metric_reading_no_registered_table_grounds_nothing(plane):
    db, term_id = plane
    async with db.acquire() as conn:
        # ``accounts`` is the table's physical name; its virtual name is its alias.
        await conn.execute_core(
            update(metrics)
            .where(metrics.c.name == "adoption_rate")
            .values(expression="COUNT(accounts.id)")
        )
    grounding, live, term = await _read(db, term_id)
    assert (grounding, live, term["grounding_metrics"]) == (NOT_GROUNDED, False, [])


@pytest.mark.asyncio
async def test_an_undefined_draft_a_metric_grounds_is_grounded_but_not_live(plane):
    db, _term_id = plane
    async with db.acquire() as conn:
        draft = (
            await conn.execute_core(
                insert(glossary_terms).values(name="activation rate").returning(glossary_terms.c.id)
            )
        ).scalar_one()
        await conn.execute_core(
            insert(metrics).values(
                name="activation_rate",
                expression="COUNT(customer_accounts.activated_at)",
                term_id=draft,
            )
        )
    grounding, live, term = await _read(db, draft)
    assert (grounding, live, term["grounding_metrics"]) == (GROUNDED, False, ["activation_rate"])


# --- the export -------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_the_export_roots_a_metric_grounded_term_by_a_published_table(plane):
    from provisa.api.metadata_export.builder import _glossary_assets
    from provisa.core.models import Column, Table

    db, term_id = plane
    async with db.acquire() as conn:
        glossary = await glossary_repo.export_graph(conn)
    assert glossary["metric_refs"] == [
        {
            "term_id": term_id,
            "metric": "adoption_rate",
            "source_id": "pg",
            "schema_name": "public",
            "table_name": "accounts",
        }
    ]
    accounts = Table(
        source_id="pg",
        domain_id="sales",
        schema_name="public",
        table_name="accounts",
        columns=[Column(name="id", data_type="integer", visible_to=[])],
    )
    [asset], _edges, retired, replaces = _glossary_assets(glossary, [accounts], set(), "acme")
    assert (asset.name, asset.grounding, asset.role) == ("adoption rate", GROUNDED, "concept")
    assert (retired, replaces) == ([], [])
    # Its table withheld, the metric roots nothing in the export.
    [withheld], _edges, retired, replaces = _glossary_assets(glossary, [], set(), "acme")
    assert withheld.grounding == NOT_GROUNDED
    assert (retired, replaces) == ([], [])


# --- drift ------------------------------------------------------------------------------------


def _tree(metric: dict | None) -> dict[str, str]:
    tree: dict = {
        "terms/adoption_rate.yaml": {
            "name": "adoption rate",
            "definition": "The share of accounts that adopted the product.",
            "approved": True,
            "deprecated": False,
            "retired": False,
            "edges": [],
        },
        "sales/tables/accounts.yaml": {"table_name": "accounts", "domain_id": "sales"},
    }
    if metric is not None:
        tree["metrics/adoption_rate.yaml"] = {
            "name": "adoption_rate",
            "expression": "COUNT(accounts.id)",
            "term": "terms/adoption_rate.yaml",
            **metric,
        }
    return env_files.dump(tree)


def test_drift_grades_a_term_a_metric_grounds():
    assert term_drift.graded(_tree({"retired": False})) == {"adoption rate": GROUNDED}
    assert term_drift.graded(_tree({"retired": True})) == {"adoption rate": NOT_GROUNDED}
    assert term_drift.graded(_tree(None)) == {"adoption rate": NOT_GROUNDED}
    lost = term_drift.compare(
        term_drift.graded(_tree({"retired": False})), term_drift.graded(_tree({"retired": True}))
    )
    assert [r["change"] for r in lost] == ["lost"]
