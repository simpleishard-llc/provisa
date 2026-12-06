# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 93141b1d-07df-4ef2-8186-aa0f3dc191f5
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281 rule 3 (amended 2026-12-06, A HIERARCHY WITHIN ONE TERM): a PART_OF term edge may run
from a term to itself, stating a hierarchy among its own members (a customer CHILD_OF its parent
customer). It is the only term edge allowed from a term to itself; every other self-edge is
refused. The rows it states stay acyclic: a cycle among them is refused by name."""

# Requirements: REQ-2281

from __future__ import annotations

import pytest

from provisa.core.glossary import TERM_EDGE_TYPES
from provisa.core.repositories import glossary as glossary_repo
from provisa.entities.graph import find_cycle
from tests.unit.gate_identity import serve_every_column
from tests.unit.test_glossary_class_grounding import _surface


@pytest.fixture(autouse=True)
def _served(monkeypatch):
    serve_every_column(monkeypatch)


async def _term(conn, name: str) -> int:
    return await glossary_repo.create_abstract_term(
        conn, name, definition="Defined.", domains={"sales"}
    )


def test_part_of_is_the_one_self_edge_type():
    assert glossary_repo.SELF_EDGE_TYPE == "PART_OF"
    assert glossary_repo.SELF_EDGE_TYPE in TERM_EDGE_TYPES


@pytest.mark.asyncio
async def test_a_part_of_edge_from_a_term_to_itself_is_accepted(control_plane, monkeypatch):
    async with _surface(control_plane, monkeypatch) as (db, _ids, _notified):
        async with db.acquire() as conn:
            customer = await _term(conn, "client")
            await glossary_repo.add_edge(conn, customer, customer, "PART_OF", "CHILD_OF")
            assert await glossary_repo.edge_alias(conn, customer, customer, "PART_OF") == (
                "CHILD_OF"
            )
            [out] = (await glossary_repo.get_term(conn, customer))["edges_out"]
            assert (out["rel_type"], out["alias"]) == ("PART_OF", "CHILD_OF")


@pytest.mark.asyncio
@pytest.mark.parametrize("rel_type", [t for t in TERM_EDGE_TYPES if t != "PART_OF"])
async def test_every_other_self_edge_is_refused_by_its_type(rel_type, control_plane, monkeypatch):
    async with _surface(control_plane, monkeypatch) as (db, _ids, _notified):
        async with db.acquire() as conn:
            term = await _term(conn, "client")
            with pytest.raises(
                ValueError, match=f"a term cannot relate to itself by {rel_type}; only PART_OF can"
            ):
                await glossary_repo.add_edge(conn, term, term, rel_type)
            assert (await glossary_repo.get_term(conn, term))["edges_out"] == []


def test_rows_under_a_self_edge_stay_acyclic():
    # Child to parent, as CHILD_OF reads: a chain is acyclic; a row that is its own parent, or a
    # loop among rows, is a cycle named by its keys.
    assert find_cycle([("bank", "holding"), ("holding", "group")]) is None
    assert find_cycle([("bank", "bank")]) == ["bank", "bank"]
    assert find_cycle([("bank", "holding"), ("holding", "bank")]) == ["bank", "holding", "bank"]
