# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 7a1c3e95-2b48-4f06-9d71-c5e28b4a0f63
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281 rules 7 and 8 (CURRENT RULES, 2026-12-03): the consistency counts -- uncovered table
relationships per pair of terms, counted at the most specific pair and rolled up to broader
concepts; confirmed term edges no table relationship states; term edges between entities with no
entity edges (keyed entities never); relationships waiting on term approval and proposed term
edges."""

# Requirements: REQ-2281, REQ-2371

from __future__ import annotations

from typing import Any

import pytest
from sqlalchemy import insert, update

from provisa.core import relationship_consistency as rc
from provisa.core.models import Cardinality, Column, RelationKind, Relationship, Table
from provisa.core.repositories import relationship as rel_repo
from provisa.core.repositories import table as table_repo
from provisa.core.schema_org import (
    domains,
    glossary_term_edges,
    glossary_terms,
    registered_tables,
    sources,
)

# Terms: Party is broader than Customer and Supplier; Order and Invoice; Draft is not approved.
PARTY, CUSTOMER, SUPPLIER, ORDER, INVOICE, DRAFT = 1, 2, 3, 4, 5, 6
# Tables: each grounds the term with its number (table 10 + n grounds term n).
STATUSES = {
    PARTY: "approved",
    CUSTOMER: "approved",
    SUPPLIER: "approved",
    ORDER: "approved",
    INVOICE: "approved",
    DRAFT: "draft",
}
CLASS_TERMS = {10 + t: t for t in STATUSES}
KIND_OF = [(CUSTOMER, PARTY, "KIND_OF", "confirmed"), (SUPPLIER, PARTY, "KIND_OF", "confirmed")]


def _rel(rel_id: str, source: int, target: int, kind: str = "hierarchical", **more: Any) -> dict:
    return {
        "id": rel_id,
        "source_table_id": 10 + source,
        "target_table_id": 10 + target,
        "cardinality": "many-to-one",
        "relation_kind": kind,
        "via_table_id": None,
        **more,
    }


def _model(rels: list[dict], edges: list[tuple[int, int, str, str]] = ()) -> rc.Model:
    return rc.Model(rels, CLASS_TERMS, STATUSES, [*KIND_OF, *edges])


def test_a_relationship_no_confirmed_term_edge_covers_is_uncovered_at_its_own_pair():
    model = _model([_rel("o-c", ORDER, CUSTOMER), _rel("i-c", INVOICE, CUSTOMER)])
    assert rc.uncovered(model) == {(CUSTOMER, ORDER): ["o-c"], (CUSTOMER, INVOICE): ["i-c"]}


def test_a_confirmed_term_edge_of_the_kinds_type_covers_it_either_way_round():
    rels = [_rel("o-c", ORDER, CUSTOMER)]
    assert rc.uncovered(_model(rels, [(CUSTOMER, ORDER, "PART_OF", "confirmed")])) == {}
    # A proposed edge covers nothing until a steward confirms it.
    proposed = _model(rels, [(ORDER, CUSTOMER, "PART_OF", "proposed")])
    assert rc.uncovered(proposed) == {(CUSTOMER, ORDER): ["o-c"]}
    # An edge of another type than the kind proposes does not cover it.
    other = _model(rels, [(ORDER, CUSTOMER, "RELATED_TO", "confirmed")])
    assert rc.uncovered(other) == {(CUSTOMER, ORDER): ["o-c"]}


def test_a_term_edge_between_broader_concepts_covers_their_narrower_terms():
    rels = [_rel("o-c", ORDER, CUSTOMER), _rel("o-s", ORDER, SUPPLIER)]
    model = _model(rels, [(ORDER, PARTY, "PART_OF", "confirmed")])
    assert rc.uncovered(model) == {}


def test_identity_lookup_and_related_are_never_uncovered_nor_one_term_on_both_ends():
    rels = [
        _rel("same", CUSTOMER, ORDER, "identity"),
        _rel("code", ORDER, INVOICE, "lookup"),
        _rel("between", ORDER, CUSTOMER, "related"),
        _rel("self", CUSTOMER, CUSTOMER, "hierarchical"),
        {**_rel("loose", ORDER, CUSTOMER), "target_table_id": 99},  # ungrounded end
    ]
    assert rc.uncovered(_model(rels)) == {}


def test_a_related_relationship_waits_on_no_approval():
    # It proposes no term edge, so approving a draft term changes nothing about it.
    assert rc.waiting_on_approval(_model([_rel("o-d", ORDER, DRAFT, "related")])) == {}


def test_an_identity_between_two_terms_is_listed_unless_one_is_a_kind_of_the_other():
    # REQ-2281 rule 9: the steward makes the two one term, makes one a kind of the other, or
    # changes the relationship's kind; each of the three clears it.
    rels = [
        _rel("order-customer", ORDER, CUSTOMER, "identity"),
        _rel("siblings", CUSTOMER, SUPPLIER, "identity"),
        _rel("narrower", CUSTOMER, PARTY, "identity"),
        _rel("broader", PARTY, SUPPLIER, "identity"),
        _rel("one-term", ORDER, ORDER, "identity"),
        _rel("changed", ORDER, INVOICE, "related"),
        {**_rel("loose", ORDER, CUSTOMER, "identity"), "target_table_id": 99},  # ungrounded end
        _rel("draft", ORDER, DRAFT, "identity"),
    ]
    model = _model(rels)
    assert rc.identities_across_terms(model) == [
        ("order-customer", (ORDER, CUSTOMER)),
        ("siblings", (CUSTOMER, SUPPLIER)),
    ]
    # A term not yet approved puts it in waiting on approval, as any other relationship.
    assert rc.waiting_on_approval(model) == {"draft": [DRAFT]}


def test_uncovered_counts_roll_up_to_broader_concepts_once_per_relationship():
    rels = [
        _rel("o-c", ORDER, CUSTOMER),
        _rel("o-s", ORDER, SUPPLIER),
        _rel("o-s2", ORDER, SUPPLIER),
        _rel("c-s", CUSTOMER, SUPPLIER),
    ]
    model = _model(rels)
    specific = rc.uncovered(model)
    assert specific == {
        (CUSTOMER, ORDER): ["o-c"],
        (SUPPLIER, ORDER): ["o-s", "o-s2"],
        (CUSTOMER, SUPPLIER): ["c-s"],
    }
    rolled = rc.rolled_up(specific, model.closure(up=True))
    # Counted at the most specific pair ...
    assert rolled[(CUSTOMER, ORDER)] == ["o-c"]
    assert rolled[(SUPPLIER, ORDER)] == ["o-s", "o-s2"]
    # ... and summed for the broader concept.
    assert rolled[(PARTY, ORDER)] == ["o-c", "o-s", "o-s2"]
    assert rolled[(PARTY, SUPPLIER)] == ["c-s"]
    assert rolled[(PARTY, CUSTOMER)] == ["c-s"]
    assert rolled[(PARTY, PARTY)] == ["c-s"]


def test_a_draft_term_puts_its_relationships_in_waiting_on_approval_not_uncovered():
    rels = [_rel("o-d", ORDER, DRAFT), _rel("o-c", ORDER, CUSTOMER)]
    model = _model(rels)
    assert rc.uncovered(model) == {(CUSTOMER, ORDER): ["o-c"]}
    # Each waiting relationship names its draft class terms, the approved one not.
    assert rc.waiting_on_approval(model) == {"o-d": [DRAFT]}
    # A retired term is not waiting on anything.
    retired = rc.Model(rels, CLASS_TERMS, {**STATUSES, DRAFT: "retired"}, KIND_OF)
    assert rc.waiting_on_approval(retired) == {}


def test_a_relationship_between_two_drafts_names_both_its_draft_terms():
    other = 7
    statuses = {**STATUSES, other: "draft"}
    model = rc.Model(
        [_rel("d-o", DRAFT, other), _rel("o-d", ORDER, DRAFT)],
        {**CLASS_TERMS, 10 + other: other},
        statuses,
        KIND_OF,
    )
    assert rc.waiting_on_approval(model) == {"d-o": [DRAFT, other], "o-d": [DRAFT]}


def test_proposed_term_edges_are_waiting_on_a_steward():
    model = _model([], [(ORDER, CUSTOMER, "PART_OF", "proposed")])
    assert rc.proposed_edges(model) == [(ORDER, CUSTOMER, "PART_OF")]


def test_a_related_to_a_table_relationship_once_proposed_is_not_waiting_on_a_steward():
    model = _model([], [(ORDER, CUSTOMER, "RELATED_TO", "proposed")])
    assert rc.proposed_edges(model) == []


def test_a_confirmed_term_edge_no_table_relationship_states_is_unstated():
    edges = [
        (ORDER, CUSTOMER, "PART_OF", "confirmed"),  # stated by o-c
        (INVOICE, ORDER, "PART_OF", "confirmed"),  # no relationship
        (INVOICE, CUSTOMER, "PART_OF", "confirmed"),  # stated with another kind only
        (INVOICE, SUPPLIER, "RELATED_TO", "confirmed"),  # a see-also, which no table states
        (ORDER, PARTY, "PART_OF", "confirmed"),  # stated through a narrower term
        (ORDER, DRAFT, "PART_OF", "confirmed"),  # a draft end: not in the meaning graph
        (CUSTOMER, SUPPLIER, "SYNONYM_OF", "confirmed"),  # a lexical type states nothing
        (SUPPLIER, INVOICE, "PART_OF", "proposed"),  # not confirmed
    ]
    rels = [
        _rel("o-c", ORDER, CUSTOMER),
        _rel("i-c", INVOICE, CUSTOMER, "related"),
        _rel("o-s", ORDER, SUPPLIER),
    ]
    assert rc.unstated_edges(_model(rels, edges)) == [
        (INVOICE, CUSTOMER, "PART_OF"),
        (INVOICE, ORDER, "PART_OF"),
    ]


def test_an_edge_between_ungrounded_terms_is_not_unstated():
    statuses = {**STATUSES, 7: "approved", 8: "approved"}
    model = rc.Model([], CLASS_TERMS, statuses, [(7, 8, "PART_OF", "confirmed")])
    assert rc.unstated_edges(model) == []


def test_a_term_edge_between_resolved_entities_with_no_entity_edges_is_listed_keyed_never():
    edges = [
        (ORDER, CUSTOMER, "RELATED_TO", "confirmed"),  # states entity edges
        (INVOICE, CUSTOMER, "RELATED_TO", "confirmed"),  # none
        (INVOICE, SUPPLIER, "PART_OF", "confirmed"),  # Supplier is keyed
        (ORDER, PARTY, "RELATED_TO", "confirmed"),  # Party has no entity
        (CUSTOMER, INVOICE, "KIND_OF", "confirmed"),  # not an entity edge type
        (ORDER, INVOICE, "PART_OF", "proposed"),  # not confirmed
    ]
    kinds = {ORDER: "resolved", CUSTOMER: "resolved", INVOICE: "resolved", SUPPLIER: "keyed"}
    stated = {(ORDER, CUSTOMER, "RELATED_TO")}
    assert rc.edges_without_entity_edges(edges, kinds, stated) == [
        (INVOICE, CUSTOMER, "RELATED_TO")
    ]


def test_the_term_edge_list_counts_per_other_term_rolled_up():
    rels = [
        _rel("o-c", ORDER, CUSTOMER),
        _rel("o-s", ORDER, SUPPLIER),
        _rel("i-c", INVOICE, CUSTOMER),
    ]
    model = _model(rels, [(ORDER, INVOICE, "PART_OF", "confirmed")])
    specific = rc.uncovered(model)
    # Order: each narrower term it reaches, and the broader concept its edge partners hold.
    assert rc.term_counts(ORDER, model, specific) == {CUSTOMER: ["o-c"], SUPPLIER: ["o-s"]}
    # Party: what its narrower terms reach, summed.
    assert rc.term_counts(PARTY, model, specific) == {
        ORDER: ["o-c", "o-s"],
        INVOICE: ["i-c"],
    }
    # Customer: its kind-of edge to Party holds no uncovered relationship between the two.
    assert rc.term_counts(CUSTOMER, model, specific) == {ORDER: ["o-c"], INVOICE: ["i-c"]}


def test_counts_follow_the_model_without_a_rebuild():
    rels = [_rel("o-c", ORDER, CUSTOMER)]
    assert rc.uncovered(_model(rels)) == {(CUSTOMER, ORDER): ["o-c"]}
    # Mapping it (a confirmed edge), removing it, or a grounding change each change the count.
    assert rc.uncovered(_model(rels, [(ORDER, CUSTOMER, "PART_OF", "confirmed")])) == {}
    assert rc.uncovered(_model([])) == {}
    moved = rc.Model(rels, {**CLASS_TERMS, 10 + CUSTOMER: INVOICE}, STATUSES, KIND_OF)
    assert rc.uncovered(moved) == {(ORDER, INVOICE): ["o-c"]}


# -- read from the control plane ---------------------------------------------------------------


def _tbl(name: str) -> Table:
    return Table(
        source_id="__derived__",
        domain_id="sales",
        schema_name="s",
        table_name=name,
        columns=[
            Column(name="id", data_type="integer", visible_to=[], is_primary_key=True),
            Column(name="ref_id", data_type="integer", visible_to=[]),
        ],
        view_sql="SELECT 1",
    )


@pytest.fixture
async def plane(control_plane):
    db = control_plane.org()
    async with db.acquire() as conn:
        await conn.execute_core(insert(domains).values(id="sales", description=""))
        await conn.execute_core(insert(sources).values(id="__derived__", type="derived"))
        for name in ("orders", "customers"):
            await table_repo.upsert(conn, _tbl(name))
    return db


async def test_the_model_is_read_from_the_control_plane(plane):
    async with plane.acquire() as conn:
        ids = []
        for name in ("Order", "Customer"):
            inserted = await conn.execute_core(
                insert(glossary_terms)
                .values(name=name, approved=True)
                .returning(glossary_terms.c.id)
            )
            ids.append(inserted.scalar_one())
        order, customer = ids
        for table, term in (("orders", order), ("customers", customer)):
            await conn.execute_core(
                update(registered_tables)
                .where(registered_tables.c.table_name == table)
                .values(class_term_id=term)
            )
        await rel_repo.upsert(
            conn,
            Relationship(
                id="order-customer",
                source_table_id="orders",
                target_table_id="customers",
                source_column="ref_id",
                target_column="id",
                cardinality=Cardinality.many_to_one,
                relation_kind=RelationKind.hierarchical,
            ),
        )
        model = await rc.load_model(conn)
        assert rc.uncovered(model) == {rc.pair(order, customer): ["order-customer"]}
        await conn.execute_core(
            insert(glossary_term_edges).values(
                from_term_id=order, to_term_id=customer, rel_type="PART_OF", status="confirmed"
            )
        )
        assert rc.uncovered(await rc.load_model(conn)) == {}
