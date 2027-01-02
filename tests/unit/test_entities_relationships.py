# Copyright (c) 2026 Kenneth Stott
# Canary: 04b8f2cc-fa18-4f68-bfd1-f86dbcbe714c
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""REQ-2281: each source table's one relationship to its entity's hub, through its domain's link
table as a junction and its most decisive grounded column, generated and marked so, with the score
as an edge property -- and none where a registered relationship already joins the table to the hub
on one of its grounded columns."""

# Requirements: REQ-2281

from __future__ import annotations

from sqlglot import exp

from provisa.entities.build import LINK_COLUMNS, Grounding
from provisa.entities.plans import GroundedColumn
from provisa.entities.relationships import JOIN_ROLE_ORDER, generated_relationships

CRM = GroundedColumn(
    7,
    "pg",
    "public",
    Grounding(
        "crm", "customers", exp.table_("customers", quoted=True), "email", "identifier", "email"
    ),
)
BILLING = GroundedColumn(
    9,
    "pg",
    "public",
    Grounding(
        "billing", "accounts", exp.table_("accounts", quoted=True), "email", "identifier", "email"
    ),
)
HUB = -100
LINKS = {"crm": -201, "billing": -202}


def _gleif(column: str, role: str) -> GroundedColumn:
    return GroundedColumn(
        11,
        "pg",
        "ref",
        Grounding("crm", "gleif", exp.table_("gleif", quoted=True), column, role, None),
    )


def _gen(registered=()):
    return generated_relationships(
        "party",
        [CRM, BILLING],
        hub_table_id=HUB,
        link_table_id=LINKS.__getitem__,
        registered=list(registered),
        owned=frozenset(),
    )


def test_each_grounded_column_generates_one_relationship_through_its_domains_links():
    rels = {r.source_table_id: r for r in _gen()}
    assert set(rels) == {7, 9}
    crm = rels[7]
    assert crm.generated is True
    assert (crm.source_column, crm.target_table_id, crm.target_column) == ("email", HUB, "hub_key")
    assert crm.via_table_id == LINKS["crm"]
    assert (crm.via_source_column, crm.via_target_column) == ("raw_value", "hub_key")
    # The junction reads only its own column's links.
    assert (crm.via_type_column, crm.via_type_value) == ("source_ref", "customers.email")
    assert rels[9].via_table_id == LINKS["billing"]


def test_the_score_is_a_property_of_the_edge():
    # A junction's columns other than the two it joins on are the edge's attributes.
    assert "score" in {name for name, _ in LINK_COLUMNS}


def test_a_registered_relationship_on_the_same_columns_suppresses_the_generated_one():
    registered = {
        "id": "r1",
        "source_table_id": HUB,
        "source_column": "hub_key",
        "target_table_id": 7,
        "target_column": "email",
    }
    assert {r.source_table_id for r in _gen([registered])} == {9}


def test_a_registered_relationship_on_other_columns_does_not():
    registered = {
        "id": "r1",
        "source_table_id": 7,
        "source_column": "id",
        "target_table_id": HUB,
        "target_column": "hub_key",
    }
    assert {r.source_table_id for r in _gen([registered])} == {7, 9}


def test_a_generated_relationship_is_a_relationship_row_the_schema_build_reads():
    row = _gen()[0].as_row(
        target_table_name="party", via_table_name="entity_links", naming_rules=[]
    )
    assert row["generated"] is True
    assert row["id"] == "entity:party:crm:customers:7"
    assert (row["source_table_id"], row["target_table_id"], row["via_table_id"]) == (
        7,
        HUB,
        LINKS["crm"],
    )
    assert row["cardinality"] == "many-to-one"
    # Served under the entity's type: IS_PARTY.
    assert row["cypher_type"] == "IS_PARTY"
    assert row["computed_cypher_alias"] is None
    assert row["graphql_alias"] == row["graphql_field"]
    assert row["target_table_name"] == "party"
    assert row["via_table_name"] == "entity_links"


def test_two_domains_tables_of_one_name_each_have_their_own_relationship_id():
    accounts = exp.table_("accounts", quoted=True)
    crm_accounts = GroundedColumn(
        12, "pg", "crm", Grounding("crm", "accounts", accounts, "email", "identifier", "email")
    )
    rels = generated_relationships(
        "party",
        [BILLING, crm_accounts],
        hub_table_id=HUB,
        link_table_id=LINKS.__getitem__,
        registered=[],
        owned=frozenset(),
    )
    assert {r.source_table_id: r.id for r in rels} == {
        9: "entity:party:billing:accounts:9",
        12: "entity:party:crm:accounts:12",
    }


def test_no_grounded_column_generates_nothing():
    assert (
        generated_relationships(
            "party",
            [],
            hub_table_id=HUB,
            link_table_id=LINKS.__getitem__,
            registered=[],
            owned=frozenset(),
        )
        == []
    )


def test_a_table_with_several_grounded_columns_relates_to_the_hub_once():
    # lei as identifier and legal_name as name: one row resolves to one hub row whichever column
    # resolved it, so the table relates to the entity once, through its identifier.
    rels = generated_relationships(
        "lei",
        [_gleif("legal_name", "name"), _gleif("lei", "identifier")],
        hub_table_id=HUB,
        link_table_id=LINKS.__getitem__,
        registered=[],
        owned=frozenset(),
    )
    assert [(r.id, r.source_column, r.via_type_value) for r in rels] == [
        ("entity:lei:crm:gleif:11", "lei", "gleif.lei")
    ]


def test_an_identifier_joins_before_a_name_whatever_the_column_order():
    # REQ-2281 (amended 2026-12-02): the join roles are identifier, then name; there is no
    # surrogate role. A keyed entity's authoritative key comes before both (amended 2026-12-03).
    assert JOIN_ROLE_ORDER == ("key", "identifier", "name")
    rels = generated_relationships(
        "lei",
        [_gleif("legal_name", "name"), _gleif("code", "identifier")],
        hub_table_id=HUB,
        link_table_id=LINKS.__getitem__,
        registered=[],
        owned=frozenset(),
    )
    assert [r.source_column for r in rels] == ["code"]


def test_a_registered_relationship_on_any_grounded_column_suppresses_the_tables_one():
    registered = {
        "id": "r1",
        "source_table_id": 11,
        "source_column": "legal_name",
        "target_table_id": HUB,
        "target_column": "hub_key",
    }
    assert (
        generated_relationships(
            "lei",
            [_gleif("lei", "identifier"), _gleif("legal_name", "name")],
            hub_table_id=HUB,
            link_table_id=LINKS.__getitem__,
            registered=[registered],
            owned=frozenset(),
        )
        == []
    )


def test_the_generated_relationships_of_one_table_take_one_graphql_field():
    rows = [
        r.as_row(target_table_name="lei", via_table_name="entity_links", naming_rules=[])
        for r in generated_relationships(
            "lei",
            [_gleif("lei", "identifier"), _gleif("legal_name", "name")],
            hub_table_id=HUB,
            link_table_id=LINKS.__getitem__,
            registered=[],
            owned=frozenset(),
        )
    ]
    assert len({(r["source_table_id"], r["graphql_field"]) for r in rows}) == len(rows) == 1


def test_a_keyed_entitys_authoritative_table_joins_its_hub_through_its_key():
    # REQ-2281 (amended 2026-12-03, cddda6318b): a keyed entity's hub row is its authoritative
    # row, linked from its key, so the authoritative table relates to the hub through the key,
    # before any name or identifier it also holds; the junction reads only the key's links.
    def inquiry(column: str, role: str) -> GroundedColumn:
        return GroundedColumn(
            21,
            "pg",
            "public",
            Grounding("crm", "inquiries", exp.table_("inquiries", quoted=True), column, role, None),
        )

    [rel] = generated_relationships(
        "inquiry",
        [inquiry("subject", "name"), inquiry("id", "key")],
        hub_table_id=HUB,
        link_table_id=LINKS.__getitem__,
        registered=[],
        owned=frozenset(),
    )
    assert (rel.source_table_id, rel.source_column, rel.target_table_id) == (21, "id", HUB)
    assert (rel.via_table_id, rel.via_source_column, rel.via_target_column) == (
        LINKS["crm"],
        "raw_value",
        "hub_key",
    )
    assert (rel.via_type_column, rel.via_type_value) == ("source_ref", "inquiries.id")


def test_a_table_relates_through_its_class_grounding_before_an_owned_property():
    # REQ-2281 (amended 2026-12-04, AN ENTITY OWNS ITS PROPERTIES): the CRM's customer_name grounds
    # the customer term itself, its lei a Property the customer owns, recorded on some rows only.
    # Through the lei the hub would reach only the rows carrying one, so the table relates through
    # its name.
    def crm(column: str, role: str) -> GroundedColumn:
        return GroundedColumn(
            7, "pg", "public", Grounding("crm", "customers", '"customers"', column, role, None)
        )

    [rel] = generated_relationships(
        "customer",
        [crm("customer_name", "name"), crm("lei", "identifier")],
        hub_table_id=HUB,
        link_table_id=LINKS.__getitem__,
        registered=[],
        owned={(7, "lei")},
    )
    assert (rel.source_column, rel.via_type_value) == ("customer_name", "customers.customer_name")


def test_the_reverse_runs_from_the_hub_to_the_source_through_the_same_links():
    # REQ-2281 (amended 2026-12-20, THE HUB REACHES ITS SOURCES).
    crm = {r.source_table_id: r for r in _gen()}[7]
    back = crm.reverse(
        id="entity-source:party:crm:customers:7", alias="HAS_CUSTOMER", graphql_alias="customers"
    )
    assert (back.source_table_id, back.source_column) == (HUB, "hub_key")
    assert (back.target_table_id, back.target_column) == (7, "email")
    assert back.via_table_id == crm.via_table_id
    assert (back.via_source_column, back.via_target_column) == ("hub_key", "raw_value")
    assert (back.via_type_column, back.via_type_value) == ("source_ref", "customers.email")
    assert back.cardinality == "one-to-many"
    assert back.generated is True
    row = back.as_row(target_table_name="customers", via_table_name="entity_links", naming_rules=[])
    assert (row["cypher_type"], row["graphql_field"]) == ("HAS_CUSTOMER", "customers")
    # The forward relationship is kept as it was.
    assert (crm.source_table_id, crm.cardinality) == (7, "many-to-one")
