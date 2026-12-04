# Copyright (c) 2026 Kenneth Stott
# Canary: 8ee565f8-b272-4bbc-854e-ec32545e81d5
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
"""REQ-2281 rule 2 (amended 2026-12-03, THE KIND DECIDES THE TERM EDGE) and REQ-2371: a table
relationship between tables grounded to different approved terms proposes one term edge per pair
of terms and type -- lookup VALID_VALUE_OF, hierarchical PART_OF (the parent the one side by
cardinality), related RELATED_TO, identity none. A steward confirms a proposal; a proposed edge is
read nowhere but the term edge list until then; every edge a person states is confirmed."""

# Requirements: REQ-2281, REQ-2371

from __future__ import annotations

import pytest

from provisa.core.repositories import glossary as glossary_repo
from provisa.core.schema_org import glossary_term_edges
from provisa.core.term_edge_proposals import CONFIRMED, PROPOSED, proposals, proposed_edge
from tests.unit.gate_identity import serve_every_column
from tests.unit.test_glossary_class_grounding import _surface

#: Tables 1 (orders), 2 (customers), 3 (statuses), 4 (regions); their class terms 10, 20, 30, 40.
CLASS_TERMS = {1: 10, 2: 20, 3: 30, 4: 40}
APPROVED = frozenset({10, 20, 30})


def _rel(source: int, target: int, kind: str | None, cardinality: str = "many-to-one", **over):
    return {
        "source_table_id": source,
        "target_table_id": target,
        "cardinality": cardinality,
        "relation_kind": kind,
        "via_table_id": None,
        **over,
    }


# -- the kind decides the type ---------------------------------------------------------------------


def test_each_kind_proposes_its_term_edge_type():
    assert proposed_edge(_rel(1, 2, "related"), (10, 20)) == (10, 20, "RELATED_TO")
    assert proposed_edge(_rel(1, 2, "hierarchical"), (10, 20)) == (10, 20, "PART_OF")
    assert proposed_edge(_rel(1, 3, "lookup"), (10, 30)) == (30, 10, "VALID_VALUE_OF")
    assert proposed_edge(_rel(1, 2, "identity"), (10, 20)) is None
    assert proposed_edge(_rel(1, 2, None), (10, 20)) is None


def test_the_parent_is_the_one_side_by_cardinality():
    # Many to one: the target is the parent, so PART_OF reads from the source's term.
    assert proposed_edge(_rel(1, 2, "hierarchical"), (10, 20)) == (10, 20, "PART_OF")
    # One to many: the source is the parent, so PART_OF reads from the target's term.
    one_to_many = _rel(2, 1, "hierarchical", "one-to-many")
    assert proposed_edge(one_to_many, (20, 10)) == (10, 20, "PART_OF")
    # A one-to-one hierarchical relationship has no parent (refused, REQ-2371): no proposal.
    assert proposed_edge(_rel(1, 2, "hierarchical", "one-to-one"), (10, 20)) is None
    # A lookup's value is its one side too.
    assert proposed_edge(_rel(3, 1, "lookup", "one-to-many"), (30, 10)) == (
        30,
        10,
        "VALID_VALUE_OF",
    )


def test_one_proposal_per_pair_of_approved_different_terms_and_type():
    rels = [
        _rel(1, 2, "related"),
        _rel(1, 2, "related"),  # a second relationship stating the same pair and type
        _rel(2, 1, "related"),  # the same pair the other way round
        _rel(1, 2, "hierarchical"),  # another type: its own proposal
        _rel(1, 3, "lookup"),
        _rel(1, 1, "hierarchical"),  # one term at both ends
        _rel(1, 4, "related"),  # regions' term is not approved
        _rel(1, 5, "related"),  # table 5 grounds no term
        _rel(1, 2, "identity"),
    ]
    assert proposals(rels, CLASS_TERMS, APPROVED, []) == [
        (10, 20, "PART_OF"),
        (10, 20, "RELATED_TO"),
        (30, 10, "VALID_VALUE_OF"),
    ]


def test_a_pair_already_holding_an_edge_of_the_type_gets_no_proposal():
    rels = [_rel(1, 2, "related"), _rel(1, 2, "hierarchical")]
    held = [(20, 10, "RELATED_TO")]  # either direction, proposed or confirmed
    assert proposals(rels, CLASS_TERMS, APPROVED, held) == [(10, 20, "PART_OF")]


# -- stored, confirmed, read only when confirmed ---------------------------------------------------


@pytest.fixture(autouse=True)
def _served(monkeypatch):
    serve_every_column(monkeypatch)


async def _term(conn, name: str) -> int:
    return await glossary_repo.create_abstract_term(
        conn, name, definition="Defined.", domains={"sales"}
    )


async def _propose(conn, a: int, b: int, rel_type: str) -> None:
    await conn.upsert(
        glossary_term_edges,
        {"from_term_id": a, "to_term_id": b, "rel_type": rel_type, "status": PROPOSED},
        index_elements=["from_term_id", "to_term_id", "rel_type"],
        update_columns=[],
    )


@pytest.mark.asyncio
async def test_a_proposal_is_listed_with_its_status_and_read_nowhere_else_until_confirmed(
    control_plane, monkeypatch
):
    async with _surface(control_plane, monkeypatch) as (db, _ids, _notified):
        async with db.acquire() as conn:
            line = await _term(conn, "order line")
            order = await _term(conn, "order")
            await _propose(conn, line, order, "PART_OF")
            [out] = (await glossary_repo.get_term(conn, line))["edges_out"]
            assert (out["rel_type"], out["status"]) == ("PART_OF", PROPOSED)
            # A proposed PART_OF neither states the relationship nor conducts grounding.
            assert (line, order, "PART_OF") not in await glossary_repo.term_edges(conn)
            assert await glossary_repo.confirm_edge(conn, line, order, "PART_OF")
            [out] = (await glossary_repo.get_term(conn, line))["edges_out"]
            assert out["status"] == CONFIRMED
            assert (line, order, "PART_OF") in await glossary_repo.term_edges(conn)
            # Nothing proposed is left to confirm.
            assert not await glossary_repo.confirm_edge(conn, line, order, "PART_OF")


@pytest.mark.asyncio
async def test_a_person_stating_a_proposed_edge_confirms_it_and_a_proposal_never_downgrades(
    control_plane, monkeypatch
):
    async with _surface(control_plane, monkeypatch) as (db, _ids, _notified):
        async with db.acquire() as conn:
            person = await _term(conn, "employee")
            company = await _term(conn, "employer")
            await _propose(conn, person, company, "RELATED_TO")
            await glossary_repo.add_edge(conn, person, company, "RELATED_TO", "WORKS_FOR")
            [out] = (await glossary_repo.get_term(conn, person))["edges_out"]
            assert (out["status"], out["alias"]) == (CONFIRMED, "WORKS_FOR")
            await _propose(conn, person, company, "RELATED_TO")
            [out] = (await glossary_repo.get_term(conn, person))["edges_out"]
            assert out["status"] == CONFIRMED


@pytest.mark.asyncio
async def test_only_a_part_of_or_related_to_edge_may_relate_a_term_to_itself(
    control_plane, monkeypatch
):
    # A hierarchy or relation within one concept (a party's subsidiary) is a term edge from the
    # term to itself, which entity edges are read from (rule 3); no other type relates a term to
    # itself.
    async with _surface(control_plane, monkeypatch) as (db, _ids, _notified):
        async with db.acquire() as conn:
            party = await _term(conn, "trading party")
            await glossary_repo.add_edge(conn, party, party, "PART_OF", "SUBSIDIARY_OF")
            assert await glossary_repo.edge_alias(conn, party, party, "PART_OF") == "SUBSIDIARY_OF"
            with pytest.raises(ValueError, match="cannot relate to itself"):
                await glossary_repo.add_edge(conn, party, party, "KIND_OF")
