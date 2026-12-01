# Copyright (c) 2026 Kenneth Stott
# Canary: 2b7e4c9a-1d3f-4a6b-8c5e-7f9a0d2b4e63
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2282: what text scanning leaves in the model store. A value the model adds is approved by
default and marked found by the model, and the hub holds it (never a negative alias); a value
offered for review waits for a steward. Found edges are replaced per scan: a curated one keeps its
origin, an excluded one stays excluded, one no longer found is removed."""

# Requirements: REQ-2282

from __future__ import annotations

import pytest
from sqlalchemy import insert

from provisa.core.schema_org import (
    domains,
    glossary_term_refs,
    glossary_terms,
    registered_tables,
    sources,
    table_columns,
)
from provisa.entities import groundings, store
from provisa.entities.build import FOUND_SOURCE, found_observations
from provisa.entities.model import Entity
from provisa.entities.text import found
from provisa.entities.text.ner import ADD, REVIEW, Proposal
from provisa.entities.text.scope import ScanTarget

_TARGET = ScanTarget(5, "pg", "public", "notes", "sales", "body")


async def _with_entity(conn) -> None:
    """Entity ``organization``, made from a term grounded as a name (REQ-2281, amended
    2026-12-01: an entity is created from a term with a name or identifier grounding)."""
    await conn.execute_core(insert(glossary_terms).values(id=40, name="organization"))
    await conn.execute_core(insert(sources).values(id="pg", type="postgresql"))
    await conn.execute_core(insert(domains).values(id="crm"))
    table_id = await conn.insert_returning(
        registered_tables,
        {"source_id": "pg", "domain_id": "crm", "schema_name": "public", "table_name": "orgs"},
        returning="id",
    )
    await conn.execute_core(
        insert(table_columns).values(table_id=table_id, column_name="name", data_type="varchar")
    )
    await conn.execute_core(
        insert(glossary_term_refs).values(term_id=40, table_id=table_id, column_name="name")
    )
    await groundings.confirm_role(conn, table_id, "name", role="name", key_space=None, by="steward")
    await store.create_entity(conn, 40, by="steward")


@pytest.mark.asyncio
async def test_an_added_value_is_approved_and_marked_found_by_the_model(control_plane):
    async with control_plane.org().acquire() as conn:
        await _with_entity(conn)
        proposals = [
            Proposal("organization", "Globex", 0.8, ADD),
            Proposal("organization", "GLOBEX", 0.9, ADD),
            Proposal("organization", "Initech", 0.7, REVIEW),
        ]
        normalized = {
            ("organization", "Globex"): "globex",
            ("organization", "GLOBEX"): "globex",
            ("organization", "Initech"): "initech",
        }
        await found.record_proposals(conn, proposals, normalized)
        rows = {r["norm_value"]: r for r in await found.found_values(conn, "organization")}
        assert (rows["globex"]["approved"], rows["globex"]["found_by"]) == (True, "model")
        assert (rows["globex"]["mentions"], rows["globex"]["confidence"]) == (2, 0.9)
        assert rows["globex"]["examples"] == ["Globex", "GLOBEX"]
        assert rows["initech"]["approved"] is False
        assert await found.approved_values(conn, "organization") == [("globex", "Globex")]
        # A steward approves the value offered for review.
        assert await found.decide_value(conn, "organization", "initech", approve=True, by="s")
        assert [n for n, _ in await found.approved_values(conn, "organization")] == [
            "globex",
            "initech",
        ]


def test_the_hub_holds_the_approved_found_values_never_a_negative_alias():
    # Each approved found value is a name observation the hub resolves (build.found_observations).
    entity = Entity("organization", negative_aliases=frozenset({"initech"}))
    [observed] = found_observations(entity, [("globex", "Globex"), ("initech", "Initech")])
    assert "'globex' AS norm_value" in observed and "'Globex' AS raw_value" in observed
    assert "'name' AS role" in observed and f"'{FOUND_SOURCE}' AS source_ref" in observed
    assert "initech" not in observed


@pytest.mark.asyncio
async def test_found_edges_are_replaced_per_scan_keeping_curated_and_excluded(control_plane):
    def edge(key: str, score: float = 0.5) -> found.FoundEdge:
        return found.FoundEdge("", "term", key, None, score, 1)

    async with control_plane.org().acquire() as conn:
        await found.store_edges(conn, _TARGET, [edge("1"), edge("2"), edge("3")])
        held = {e["target_key"]: e for e in await found.list_edges(conn)}
        await found.decide_edge(conn, held["1"]["id"], origin=found.CURATED, reason=None, by="s")
        await found.decide_edge(
            conn, held["2"]["id"], origin=found.EXCLUDED, reason="noise", by="s"
        )
        with pytest.raises(found.EdgeRefused):
            await found.decide_edge(conn, held["3"]["id"], origin=found.EXCLUDED, reason="", by="s")
        # The next scan finds 1 again with a new score, and neither 2 nor 3.
        await found.store_edges(conn, _TARGET, [edge("1", 0.75), edge("2", 0.9)])
        listed = {e["target_key"]: e for e in await found.list_edges(conn, include_excluded=True)}
        assert (listed["1"]["origin"], listed["1"]["score"]) == ("curated", 0.75)
        assert (listed["2"]["origin"], listed["2"]["score"]) == ("excluded", 0.5)
        assert "3" not in listed
        assert [e["target_key"] for e in await found.list_edges(conn)] == ["1"]


@pytest.mark.asyncio
async def test_the_schema_targets_are_the_tables_and_columns_edges_name(control_plane):
    async with control_plane.org().acquire() as conn:
        await found.store_edges(
            conn,
            _TARGET,
            [
                found.FoundEdge("", "column", "7.customer_email", None, 1.0, 1),
                found.FoundEdge("", "table", "7", None, 1.0, 1),
                found.FoundEdge("", "term", "40", None, 1.0, 1),
            ],
        )
        assert await found.schema_targets(conn) == {"7.customer_email", "7"}
