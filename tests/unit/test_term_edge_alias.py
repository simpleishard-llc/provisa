# Copyright (c) 2026 Kenneth Stott
# Canary: fb262e34-a0eb-4f74-90c5-fb515c06bf7f
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
"""REQ-2281 (amended 2026-12-23, TABLE RELATIONSHIPS ARE THE ENTITY EDGES): an entity edge has its
table relationship's name, so a term edge has no name of its own. It is its two terms, its type and
its status: in the store, in the term's detail, in the ontology the model serves (now and at a past
commit), in a configuration, and at the API, where nothing sets one."""

# Requirements: REQ-2281

from __future__ import annotations

import pytest

from provisa.api._catalog_descriptions import COLUMN_DESCRIPTIONS
from provisa.api._ontology_views import ONTOLOGY_TABLE_VIEWS
from provisa.api.admin import glossary_router
from provisa.core.models import GlossaryTermEdgeConfig
from provisa.core.repositories import glossary as glossary_repo
from provisa.core.schema_org import glossary_term_edges
from tests.unit.gate_identity import serve_every_column
from tests.unit.test_glossary_class_grounding import _surface


@pytest.fixture(autouse=True)
def _served(monkeypatch):
    serve_every_column(monkeypatch)


async def _term(conn, name: str) -> int:
    return await glossary_repo.create_abstract_term(
        conn, name, definition="Defined.", domains={"sales"}
    )


def test_the_store_the_model_and_a_configuration_hold_no_name_for_a_term_edge():
    assert "alias" not in glossary_term_edges.c
    assert "alias" not in ONTOLOGY_TABLE_VIEWS["_term_edges"]
    assert "alias" not in COLUMN_DESCRIPTIONS["_term_edges"]
    assert set(GlossaryTermEdgeConfig.model_fields) == {"to", "rel_type"}


def test_no_route_names_a_term_edge():
    paths = {getattr(r, "path", "") for r in glossary_router.router.routes}
    assert any(p.endswith("/terms/{term_id}/edges") for p in paths)
    assert [p for p in paths if p.endswith("/edges/alias")] == []


@pytest.mark.asyncio
async def test_a_terms_detail_lists_an_edge_by_its_type_and_a_retype_changes_that_alone(
    control_plane, monkeypatch
):
    async with _surface(control_plane, monkeypatch) as (db, _ids, _notified):
        async with db.acquire() as conn:
            a = await _term(conn, "employee")
            b = await _term(conn, "employer")
            await glossary_repo.add_edge(conn, a, b, "RELATED_TO")
            expected = {"term_id": b, "status": "confirmed", "name": "employer"}
            for rel_type, following in (("RELATED_TO", "PART_OF"), ("PART_OF", "KIND_OF")):
                [out] = (await glossary_repo.get_term(conn, a))["edges_out"]
                assert out == {**expected, "rel_type": rel_type, "domains": ["sales"]}
                assert await glossary_repo.retype_edge(conn, a, b, rel_type, following)
            [incoming] = (await glossary_repo.get_term(conn, b))["edges_in"]
            assert (incoming["term_id"], incoming["rel_type"]) == (a, "KIND_OF")
            assert "alias" not in incoming
