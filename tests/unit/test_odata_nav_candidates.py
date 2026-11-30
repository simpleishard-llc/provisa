# Copyright (c) 2026 Kenneth Stott
# Canary: 819f100e-0855-4af7-9311-f4bd19e387b7
# Canary: placeholder
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2192 (amended): an OData navigation property that states its referential constraint
gives the column pair; one that does not is offered for the steward to supply the columns, never
dropped and never written as a relationship on registration."""

from __future__ import annotations

import pytest

from provisa.api.admin import _code_source_relationships as code_rels
from provisa.codesource.manifest import Relationship
from provisa.discovery.analyzer import RelationshipCandidate, UnpairedCandidate
from provisa.discovery.collector import _code_candidates
from provisa.odata_source import uri as ou
from provisa.odata_source.code_source import relationships_of

ROOT = "https://example.test/odata"

#: Customers and Orders related by navigation properties neither of which states a referential
#: constraint; Orders and Lines related by one that does.
METADATA = """<?xml version="1.0" encoding="utf-8"?>
<edmx:Edmx Version="4.0" xmlns:edmx="http://docs.oasis-open.org/odata/ns/edmx">
  <edmx:DataServices>
    <Schema Namespace="Shop" xmlns="http://docs.oasis-open.org/odata/ns/edm">
      <EntityType Name="Customer">
        <Key><PropertyRef Name="CustomerID"/></Key>
        <Property Name="CustomerID" Type="Edm.String" Nullable="false"/>
        <NavigationProperty Name="Orders" Type="Collection(Shop.Order)" Partner="Customer"/>
      </EntityType>
      <EntityType Name="Order">
        <Key><PropertyRef Name="OrderID"/></Key>
        <Property Name="OrderID" Type="Edm.Int32" Nullable="false"/>
        <Property Name="BuyerRef" Type="Edm.String"/>
        <NavigationProperty Name="Customer" Type="Shop.Customer" Partner="Orders"/>
      </EntityType>
      <EntityType Name="Line">
        <Key><PropertyRef Name="LineID"/></Key>
        <Property Name="LineID" Type="Edm.Int32" Nullable="false"/>
        <Property Name="OrderID" Type="Edm.Int32"/>
        <NavigationProperty Name="Order" Type="Shop.Order">
          <ReferentialConstraint Property="OrderID" ReferencedProperty="OrderID"/>
        </NavigationProperty>
      </EntityType>
      <EntityContainer Name="Container">
        <EntitySet Name="Customers" EntityType="Shop.Customer">
          <NavigationPropertyBinding Path="Orders" Target="Orders"/>
        </EntitySet>
        <EntitySet Name="Orders" EntityType="Shop.Order">
          <NavigationPropertyBinding Path="Customer" Target="Customers"/>
        </EntitySet>
        <EntitySet Name="Lines" EntityType="Shop.Line">
          <NavigationPropertyBinding Path="Order" Target="Orders"/>
        </EntitySet>
      </EntityContainer>
    </Schema>
  </edmx:DataServices>
</edmx:Edmx>
"""


async def _fetch(url: str) -> tuple[int, str]:
    assert url.endswith("$metadata"), url
    return 200, METADATA


@pytest.mark.asyncio
async def test_a_navigation_with_no_constraint_is_offered_with_no_columns():
    interpreted = await ou.interpret(ROOT, _fetch)
    by_name = {r["name"]: r for r in relationships_of(interpreted)}
    assert by_name["Orders_Customer"] == {
        "name": "Orders_Customer",
        "source_table": "Orders",
        "source_column": None,
        "target_table": "Customers",
        "target_column": None,
        "cardinality": "many-to-one",
    }
    assert by_name["Customers_Orders"] == {
        "name": "Customers_Orders",
        "source_table": "Customers",
        "source_column": None,
        "target_table": "Orders",
        "target_column": None,
        "cardinality": "one-to-many",
    }
    # One that states its referential constraint gives the column pair.
    assert by_name["Lines_Order"] == {
        "name": "Lines_Order",
        "source_table": "Lines",
        "source_column": "OrderID",
        "target_table": "Orders",
        "target_column": "OrderID",
        "cardinality": "many-to-one",
    }


_UNPAIRED = (
    Relationship("Orders_Customer", "Orders", None, "Customers", None, "many-to-one"),
    Relationship("Customers_Orders", "Customers", None, "Orders", None, "one-to-many"),
    Relationship("Lines_Order", "Lines", "OrderID", "Orders", "OrderID", "many-to-one"),
)
_TABLES = [
    {"id": 1, "source_id": "od", "table_name": "Orders"},
    {"id": 2, "source_id": "od", "table_name": "Customers"},
    {"id": 3, "source_id": "od", "table_name": "Lines"},
]


async def _declared(source_id: str):
    assert source_id == "od"
    return _UNPAIRED


@pytest.mark.asyncio
async def test_a_relationship_with_no_columns_is_a_candidate_needing_them():
    found = await _code_candidates(_TABLES, _TABLES, set(), _declared)
    # The navigation and its partner name the same two tables: one candidate, from the many side.
    assert [c for c in found if isinstance(c, UnpairedCandidate)] == [
        UnpairedCandidate(
            source_table_id=1,
            target_table_id=2,
            cardinality="many-to-one",
            reasoning="Declared by the source's code, which names no columns",
            suggested_name="Orders_Customer",
        )
    ]
    assert [
        (c.source_table_id, c.source_column, c.target_table_id, c.target_column)
        for c in found
        if isinstance(c, RelationshipCandidate)
    ] == [(3, "OrderID", 1, "OrderID")]


@pytest.mark.asyncio
async def test_no_candidate_needing_columns_where_a_relationship_joins_the_two_tables():
    existing = {(1, "BuyerRef", 2, "CustomerID")}
    found = await _code_candidates(_TABLES, _TABLES, existing, _declared)
    assert not [c for c in found if isinstance(c, UnpairedCandidate)]


def test_registration_never_writes_a_relationship_with_no_columns():
    registered = {"Orders": "Orders", "Customers": "Customers", "Lines": "Lines"}
    completed = code_rels.completed_relationships("od", _UNPAIRED, registered, "Orders")
    assert [r["id"] for r in completed] == ["od__Lines_Order"]
