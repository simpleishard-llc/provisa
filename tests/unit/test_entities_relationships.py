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

from provisa.core.models import Relationship
from provisa.entities.build import LINK_COLUMNS, SourceColumn
from provisa.entities.relationships import generated_relationships

CRM = SourceColumn("crm", "customers", '"customers"', "email")
BILLING = SourceColumn("billing", "accounts", '"accounts"', "email")


def _gen(registered=()):
    return generated_relationships(
        "party",
        [CRM, BILLING],
        hub_table="party",
        link_table=lambda d: f"entity_links_{d}",
        registered=list(registered),
    )


def test_each_tagged_column_generates_one_relationship_through_its_domains_links():
    rels = {r.source_table_id: r for r in _gen()}
    assert set(rels) == {"customers", "accounts"}
    crm = rels["customers"]
    assert crm.generated is True
    assert (crm.target_table_id, crm.target_column) == ("party", "hub_key")
    assert crm.via_table == "entity_links_crm"
    assert (crm.via_source_column, crm.via_target_column) == ("raw_value", "hub_key")
    # The junction reads only its own column's links.
    assert (crm.via_type_column, crm.via_type_value) == ("source_ref", "customers.email")
    assert rels["accounts"].via_table == "entity_links_billing"


def test_the_score_is_a_property_of_the_edge():
    # A junction's columns other than the two it joins on are the edge's attributes.
    assert "score" in {name for name, _ in LINK_COLUMNS}


def test_a_registered_relationship_on_the_same_columns_suppresses_the_generated_one():
    registered = {
        "id": "r1",
        "source_table_id": "party",
        "source_column": "hub_key",
        "target_table_id": "customers",
        "target_column": "email",
    }
    assert {r.source_table_id for r in _gen([registered])} == {"accounts"}


def test_a_registered_relationship_on_other_columns_does_not():
    registered = {
        "id": "r1",
        "source_table_id": "customers",
        "source_column": "id",
        "target_table_id": "party",
        "target_column": "hub_key",
    }
    assert {r.source_table_id for r in _gen([registered])} == {"customers", "accounts"}


def test_a_generated_relationship_is_an_ordinary_relationship_marked_generated():
    rel = Relationship.model_validate(_gen()[0].as_config())
    assert rel.generated is True
    assert rel.via_table.startswith("entity_links_")


def test_an_untagged_column_generates_nothing():
    assert (
        generated_relationships(
            "party", [], hub_table="party", link_table=lambda d: d, registered=[]
        )
        == []
    )
