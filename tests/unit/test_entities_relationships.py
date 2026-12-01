# Copyright (c) 2026 Kenneth Stott
# Canary: 04b8f2cc-fa18-4f68-bfd1-f86dbcbe714c
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""REQ-2281: each source table's relationship to its entity's hub, through its domain's link table
as a junction, generated and marked so, with the score as an edge property -- and none where a
registered relationship already joins the same tables on the same columns."""

# Requirements: REQ-2281

from __future__ import annotations

from provisa.entities.build import LINK_COLUMNS, Grounding
from provisa.entities.plans import GroundedColumn
from provisa.entities.relationships import generated_relationships

CRM = GroundedColumn(
    7, "pg", "public", Grounding("crm", "customers", '"customers"', "email", "identifier", "email")
)
BILLING = GroundedColumn(
    9,
    "pg",
    "public",
    Grounding("billing", "accounts", '"accounts"', "email", "identifier", "email"),
)
HUB = -100
LINKS = {"crm": -201, "billing": -202}


def _gen(registered=()):
    return generated_relationships(
        "party",
        [CRM, BILLING],
        hub_table_id=HUB,
        link_table_id=LINKS.__getitem__,
        registered=list(registered),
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
    assert row["id"] == "entity:party:customers.email"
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


def test_no_grounded_column_generates_nothing():
    assert (
        generated_relationships(
            "party", [], hub_table_id=HUB, link_table_id=LINKS.__getitem__, registered=[]
        )
        == []
    )
