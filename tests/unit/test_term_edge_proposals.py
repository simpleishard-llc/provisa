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
cardinality), related and identity none. A steward confirms a proposal; a proposed edge is
read nowhere but the term edge list until then; every edge a person states is confirmed. A steward
may reject a proposal instead: it stays rejected (never proposed again), is read nowhere but the
term's rejected list, and is restored from there to a proposal."""

# Requirements: REQ-2281, REQ-2371

from __future__ import annotations

import asyncio
import threading

import pytest
from sqlalchemy import insert, select, update
from sqlalchemy.exc import IntegrityError

from provisa.api.admin import glossary_router
from provisa.api.errors import ApiError
from provisa.core.repositories import glossary as glossary_repo
from provisa.core.schema_org import (
    glossary_term_edges,
    glossary_terms,
    registered_tables,
    relationships,
)
from provisa.core.term_edge_proposals import (
    CONFIRMED,
    PROPOSED,
    REJECTED,
    proposals,
    proposed_edge,
)
from provisa.entities.edge_derivation import confirmed_term_edges
from tests.unit.gate_identity import serve_every_column
from tests.unit.test_glossary_class_grounding import _request, _surface, _with_json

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
    assert proposed_edge(_rel(1, 2, "related"), (10, 20)) is None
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
        _rel(1, 2, "hierarchical"),
        _rel(1, 2, "hierarchical"),  # a second relationship stating the same pair and type
        _rel(2, 1, "hierarchical"),  # the same pair the other way round
        _rel(1, 2, "lookup"),  # another type: its own proposal
        _rel(1, 2, "related"),  # proposes none
        _rel(1, 3, "lookup"),
        _rel(1, 1, "hierarchical"),  # one term at both ends
        _rel(1, 4, "hierarchical"),  # regions' term is not approved
        _rel(1, 5, "hierarchical"),  # table 5 grounds no term
        _rel(1, 2, "identity"),
    ]
    assert proposals(rels, CLASS_TERMS, APPROVED, []) == [
        (10, 20, "PART_OF"),
        (20, 10, "VALID_VALUE_OF"),
        (30, 10, "VALID_VALUE_OF"),
    ]


def test_a_pair_already_holding_an_edge_of_the_type_gets_no_proposal():
    rels = [_rel(1, 2, "lookup"), _rel(1, 2, "hierarchical")]
    held = [(10, 20, "VALID_VALUE_OF")]  # either direction, proposed, confirmed or rejected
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


async def _party_part_of_ledger(db, ids: dict[str, int]) -> None:
    """customers -> accounts, hierarchical: party PART_OF ledger, once both are approved and each
    grounds its table as a class."""
    async with db.acquire() as conn:
        for term in ("party", "ledger"):
            await conn.execute_core(
                update(glossary_terms)
                .where(glossary_terms.c.id == ids[term])
                .values(definition=f"The {term}.")
            )
            await glossary_repo.approve_term(conn, ids[term], by="s")
        for table, term in (("customers", "party"), ("accounts", "ledger")):
            await conn.execute_core(
                update(registered_tables)
                .where(registered_tables.c.id == ids[table])
                .values(class_term_id=ids[term])
            )
        await conn.execute_core(
            insert(relationships).values(
                id="customers_accounts",
                source_table_id=ids["customers"],
                target_table_id=ids["accounts"],
                source_column="id",
                target_column="id",
                cardinality="many-to-one",
                relation_kind="hierarchical",
            )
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


# -- rejected: kept, never proposed again, read only on the rejected list, restorable --------------


async def _edge_route(route, term_id: int, to_term_id: int, rel_type: str) -> dict:
    body = {"to_term_id": to_term_id, "rel_type": rel_type}
    return await route(_with_json(_request(), body), term_id)


@pytest.mark.asyncio
async def test_a_rejected_proposal_stays_rejected_across_reads_and_is_restored(
    control_plane, monkeypatch
):
    async with _surface(control_plane, monkeypatch) as (db, ids, notified):
        await _party_part_of_ledger(db, ids)
        party, ledger = ids["party"], ids["ledger"]
        term = await glossary_router.get_term(_request(), party)
        assert [(e["term_id"], e["rel_type"], e["status"]) for e in term["edges_out"]] == [
            (ledger, "PART_OF", PROPOSED)
        ]
        assert term["edges_rejected"] == []

        assert await _edge_route(glossary_router.reject_edge, party, ledger, "PART_OF") == {
            "ok": True
        }
        assert notified[-1] == "ontology edge rejected"
        # Read again (each read proposes what the kinds propose): still rejected, not proposed.
        for _ in range(2):
            term = await glossary_router.get_term(_request(), party)
            assert term["edges_out"] == []
            [rejected] = term["edges_rejected"]
            assert (rejected["term_id"], rejected["rel_type"], rejected["direction"]) == (
                ledger,
                "PART_OF",
                "out",
            )
            other = await glossary_router.get_term(_request(), ledger)
            assert other["edges_in"] == []
            assert [(e["term_id"], e["direction"]) for e in other["edges_rejected"]] == [
                (party, "in")
            ]
        async with db.acquire() as conn:
            assert await glossary_repo.propose_term_edges(conn) == []
            # Nothing proposed is left to reject or confirm.
            assert not await glossary_repo.reject_edge(conn, party, ledger, "PART_OF")
            assert not await glossary_repo.confirm_edge(conn, party, ledger, "PART_OF")
        with pytest.raises(ApiError) as missing:
            await _edge_route(glossary_router.reject_edge, party, ledger, "PART_OF")
        assert (missing.value.status_code, missing.value.code) == (404, "glossary.edge_not_found")

        # Restored, it is a proposal again, to confirm.
        await _edge_route(glossary_router.restore_edge, party, ledger, "PART_OF")
        assert notified[-1] == "ontology edge restored"
        term = await glossary_router.get_term(_request(), party)
        assert [(e["term_id"], e["status"]) for e in term["edges_out"]] == [(ledger, PROPOSED)]
        assert term["edges_rejected"] == []
        with pytest.raises(ApiError) as missing:
            await _edge_route(glossary_router.restore_edge, party, ledger, "PART_OF")
        assert missing.value.status_code == 404
        await _edge_route(glossary_router.confirm_edge, party, ledger, "PART_OF")
        async with db.acquire() as conn:
            assert (party, ledger, "PART_OF") in await glossary_repo.term_edges(conn)


@pytest.mark.asyncio
async def test_a_rejected_edge_never_feeds_term_edges_or_entity_edges(control_plane, monkeypatch):
    async with _surface(control_plane, monkeypatch) as (db, _ids, _notified):
        async with db.acquire() as conn:
            line = await _term(conn, "order line")
            order = await _term(conn, "order")
            await _propose(conn, line, order, "PART_OF")
            assert await glossary_repo.reject_edge(conn, line, order, "PART_OF")
            [row] = (
                await conn.execute_core(
                    glossary_term_edges.select().where(glossary_term_edges.c.from_term_id == line)
                )
            ).fetchall()
            assert row.status == REJECTED
            assert (line, order, "PART_OF") not in await glossary_repo.term_edges(conn)
            assert all(
                (e.from_term_id, e.to_term_id) != (line, order)
                for e in await confirmed_term_edges(conn)
            )
            assert (await glossary_repo.get_term(conn, line))["edges_out"] == []
            # A person stating the edge confirms it, as with a proposal.
            await glossary_repo.add_edge(conn, line, order, "PART_OF")
            assert (line, order, "PART_OF") in await glossary_repo.term_edges(conn)
            assert any(
                (e.from_term_id, e.to_term_id, e.rel_type) == (line, order, "PART_OF")
                for e in await confirmed_term_edges(conn)
            )


# -- related: no proposal, and those once made are removed ------------------------------------------


@pytest.mark.asyncio
async def test_a_related_to_proposal_nobody_confirmed_is_removed_when_proposals_are_next_derived(
    control_plane, monkeypatch
):
    """REQ-2281 (amended 2026-12-23): the kind related once proposed RELATED_TO. Such a proposal is
    removed; a confirmed or a rejected one stays, and other types' proposals do."""
    async with _surface(control_plane, monkeypatch) as (db, ids, _notified):
        await _party_part_of_ledger(db, ids)
        party, ledger = ids["party"], ids["ledger"]
        async with db.acquire() as conn:
            await conn.execute_core(update(relationships).values(relation_kind="related"))
            line = await _term(conn, "order line")
            order = await _term(conn, "order")
            await _propose(conn, party, ledger, "RELATED_TO")
            await _propose(conn, party, line, "RELATED_TO")
            assert await glossary_repo.confirm_edge(conn, party, line, "RELATED_TO")
            await _propose(conn, party, order, "RELATED_TO")
            assert await glossary_repo.reject_edge(conn, party, order, "RELATED_TO")
            await _propose(conn, party, order, "PART_OF")
            # Not counted even before it is removed.
            assert ledger not in await glossary_repo.relationship_counts(conn)
        term = await glossary_router.get_term(_request(), party)
        assert {(e["term_id"], e["rel_type"], e["status"]) for e in term["edges_out"]} == {
            (line, "RELATED_TO", CONFIRMED),
            (order, "PART_OF", PROPOSED),
        }
        assert [(e["term_id"], e["rel_type"]) for e in term["edges_rejected"]] == [
            (order, "RELATED_TO")
        ]
        async with db.acquire() as conn:
            rows = (await conn.execute_core(select(glossary_term_edges))).fetchall()
            assert (party, ledger) not in {(r.from_term_id, r.to_term_id) for r in rows}


# -- two proposals at once -------------------------------------------------------------------------


def _held_after_the_existence_check(conn, in_window: threading.Event, go: threading.Event) -> None:
    """Hold ``conn`` between the model store's insert-if-absent existence check on the term edges
    and its INSERT, until ``go``: the window a concurrent proposer writes the same edge in."""
    run = conn._execute_core

    def held(stmt, *args, **kwargs):
        result = run(stmt, *args, **kwargs)
        sql = str(stmt)
        if sql.startswith("SELECT :param_1") and "glossary_term_edges" in sql:
            in_window.set()
            assert go.wait(30)
        return result

    conn._execute_core = held


@pytest.mark.asyncio
async def test_two_proposals_at_once_write_the_edge_once_and_neither_fails(
    control_plane, monkeypatch
):
    """Two term reads at once both propose (glossary GET): the one that finds its edge written by
    the other between its check and its insert leaves it, rather than failing the read (500)."""
    async with _surface(control_plane, monkeypatch) as (db, ids, _notified):
        await _party_part_of_ledger(db, ids)
        edge = (ids["party"], ids["ledger"], "PART_OF")
        in_window, go = threading.Event(), threading.Event()
        async with db.acquire() as first:
            _held_after_the_existence_check(first, in_window, go)
            racing = asyncio.create_task(
                asyncio.to_thread(asyncio.run, glossary_repo.propose_term_edges(first))
            )
            assert await asyncio.to_thread(in_window.wait, 30)
            async with db.acquire() as second:
                assert await glossary_repo.propose_term_edges(second) == [edge]
            go.set()
            assert await racing == [edge]
        async with db.acquire() as conn:
            rows = (
                await conn.execute_core(
                    select(glossary_term_edges.c.status).where(
                        (glossary_term_edges.c.from_term_id == edge[0])
                        & (glossary_term_edges.c.to_term_id == edge[1])
                        & (glossary_term_edges.c.rel_type == edge[2])
                    )
                )
            ).fetchall()
            assert [r.status for r in rows] == [PROPOSED]
            assert await glossary_repo.propose_term_edges(conn) == []


@pytest.mark.asyncio
async def test_an_insert_if_absent_refused_by_a_constraint_still_raises(control_plane, monkeypatch):
    """Only a row already there is left alone: an insert-if-absent the schema refuses (here a term
    that does not exist) raises as before (REQ-1668)."""
    async with _surface(control_plane, monkeypatch) as (db, _ids, _notified):
        async with db.acquire() as conn:
            line = await _term(conn, "order line")
            with pytest.raises(IntegrityError):
                await _propose(conn, line, 999_999, "PART_OF")
