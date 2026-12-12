# Copyright (c) 2026 Kenneth Stott
# Canary: 2b7e4c9a-1d3f-4a6b-8c5e-7f9a0d2b4e63
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2282: what text scanning leaves in the model store. A name the model adds for a built-in
text entity is approved by default and marked found by the model, and the text entity's hub
holds it (never a negative alias); a name offered for review waits for a steward, and one rejected
is never linked. Found edges are replaced per scan: a curated one keeps its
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
from provisa.entities.model import Entity, EntityRefused
from provisa.entities.plans import builtin_plans
from provisa.entities.text import found
from provisa.entities.text.ner import ADD, REVIEW, Proposal
from provisa.entities.text.scope import ScanTarget

_TARGET = ScanTarget(5, "pg", "public", "notes", "sales", "body")


async def _with_entity(conn, name: str) -> None:
    """Term ``name``, grounded as a name (REQ-2281, amended 2026-12-01: an entity is created from a
    term with a name or identifier grounding)."""
    await conn.execute_core(insert(glossary_terms).values(id=40, name=name))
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


@pytest.mark.asyncio
async def test_an_added_name_is_approved_and_marked_found_by_the_model(control_plane):
    # REQ-2282 (amended 2026-12-02): a built-in text entity needs no entity made first.
    org = "text_organization"
    async with control_plane.org().acquire() as conn:
        proposals = [
            Proposal(org, "Globex", 0.8, ADD, (0, 6)),
            Proposal(org, "GLOBEX", 0.9, ADD, (0, 6)),
            Proposal(org, "Initech", 0.7, REVIEW, (0, 7)),
        ]
        normalized = {
            (org, "Globex"): "globex",
            (org, "GLOBEX"): "globex",
            (org, "Initech"): "initech",
        }
        recorded = await found.record_proposals(conn, proposals, normalized)
        assert recorded.added == frozenset({org}) and recorded.rejected == frozenset()
        rows = {r["norm_value"]: r for r in await found.found_values(conn, org)}
        assert (rows["globex"]["approved"], rows["globex"]["found_by"]) == (True, "model")
        assert (rows["globex"]["mentions"], rows["globex"]["confidence"]) == (2, 0.9)
        assert rows["globex"]["examples"] == ["Globex", "GLOBEX"]
        assert rows["initech"]["approved"] is False
        assert await found.approved_values(conn, org) == [("globex", "Globex")]
        # Only the text entity holding an approved name is built.
        assert [(p.entity.name, p.found, p.grounded) for p in await builtin_plans(conn)] == [
            (org, (("globex", "Globex"),), [])
        ]
        # A steward approves the name offered for review.
        assert await found.decide_value(conn, org, "initech", approve=True, by="s")
        assert [n for n, _ in await found.approved_values(conn, org)] == ["globex", "initech"]


@pytest.mark.asyncio
async def test_a_rejected_name_is_reported_so_it_is_never_linked(control_plane):
    person = "text_person"
    async with control_plane.org().acquire() as conn:
        offered = Proposal(person, "Ada", 0.8, REVIEW, (0, 3))
        await found.record_proposals(conn, [offered], {(person, "Ada"): "ada"})
        assert await found.decide_value(conn, person, "ada", approve=False, by="s")
        recorded = await found.record_proposals(
            conn, [Proposal(person, "ADA", 0.9, ADD, (0, 3))], {(person, "ADA"): "ada"}
        )
        assert recorded.rejected == frozenset({(person, "ada")})
        assert await found.approved_values(conn, person) == []


@pytest.mark.asyncio
async def test_a_term_named_as_a_built_in_text_entity_cannot_be_made_an_entity(control_plane):
    async with control_plane.org().acquire() as conn:
        await _with_entity(conn, name="text_person")
        with pytest.raises(EntityRefused) as refused:
            await store.create_entity(conn, 40, by="steward")
        assert refused.value.code == "entity.name_reserved"


def test_the_hub_holds_the_approved_found_values_never_a_negative_alias():
    # Each approved found value is a name observation the hub resolves (build.found_observations).
    entity = Entity("organization", negative_aliases=frozenset({"initech"}))
    [tree] = found_observations(entity, [("globex", "Globex"), ("initech", "Initech")])
    observed = tree.sql(dialect="postgres")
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
        await found.decide_edge(
            conn, held["1"]["id"], curation_state=found.CURATED, reason=None, by="s"
        )
        await found.decide_edge(
            conn, held["2"]["id"], curation_state=found.EXCLUDED, reason="noise", by="s"
        )
        with pytest.raises(found.EdgeRefused):
            await found.decide_edge(
                conn, held["3"]["id"], curation_state=found.EXCLUDED, reason="", by="s"
            )
        # The next scan finds 1 again with a new score, and neither 2 nor 3.
        await found.store_edges(conn, _TARGET, [edge("1", 0.75), edge("2", 0.9)])
        listed = {e["target_key"]: e for e in await found.list_edges(conn, include_excluded=True)}
        assert (listed["1"]["curation_state"], listed["1"]["score"]) == ("curated", 0.75)
        assert (listed["2"]["curation_state"], listed["2"]["score"]) == ("excluded", 0.5)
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
