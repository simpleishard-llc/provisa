# Copyright (c) 2026 Kenneth Stott
# Canary: bae0b12d-255c-47a8-916d-a46248b5d271
# Canary: PLACEHOLDER
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Unit tests for provisa/gql/label_map.py — focus on _resolve_id_column and cross-domain traversal."""

from dataclasses import replace

import pytest

from provisa.gql.label_map import CypherLabelMap, NodeMapping, _resolve_id_column
from provisa.compiler.introspect import ColumnMetadata
from provisa.compiler.sql_types import CompilationContext, TableMeta


# ---------------------------------------------------------------------------
# _resolve_id_column
# ---------------------------------------------------------------------------


def test_join_target_wins_over_all():
    # target_pk explicitly says "user_id" — must win even if "id" is present
    assert _resolve_id_column("User", ["id", "user_id", "name"], {"User": "user_id"}) == "user_id"


def test_exact_id_column():
    assert _resolve_id_column("Person", ["id", "name", "age"], {}) == "id"


def test_exact_underscore_id():
    assert _resolve_id_column("Event", ["_id", "title"], {}) == "_id"


def test_exact_pk():
    assert _resolve_id_column("Record", ["pk", "value"], {}) == "pk"


def test_exact_oid():
    assert _resolve_id_column("Doc", ["oid", "body"], {}) == "oid"


def test_exact_id_case_insensitive():
    assert _resolve_id_column("Table", ["ID", "name"], {}) == "ID"


def test_single_suffix_id():
    # Only one column ending in _id — unambiguous
    assert _resolve_id_column("Order", ["order_id", "amount", "created_at"], {}) == "order_id"


def test_ambiguous_suffix_falls_through_to_first_col():
    # Two _id columns — suffix heuristic is ambiguous; falls to first column
    result = _resolve_id_column("Link", ["source_id", "target_id", "weight"], {})
    assert result == "source_id"


def test_single_prefix_id():
    assert _resolve_id_column("Record", ["id_hash", "value"], {}) == "id_hash"


def test_first_column_fallback():
    assert _resolve_id_column("Thing", ["ref", "name", "code"], {}) == "ref"


def test_a_table_with_no_column_is_refused_naming_it():
    # No identity is invented for a node with no column (no "id" it does not have).
    with pytest.raises(ValueError, match="'Ghost' has no column to identify its rows by"):
        _resolve_id_column("Ghost", [], {})


def test_type_not_in_target_pk_uses_column_heuristic():
    # target_pk has a different type — should not affect this one
    assert _resolve_id_column("Person", ["id", "name"], {"Company": "cid"}) == "id"


def test_join_target_overrides_exact_id():
    # Even if "id" is in columns, the join-declared PK wins
    assert _resolve_id_column("Company", ["id", "cid"], {"Company": "cid"}) == "cid"


# ---------------------------------------------------------------------------
# NodeMapping.traversal_only default
# ---------------------------------------------------------------------------


def test_node_mapping_traversal_only_defaults_false():
    nm = NodeMapping(
        label="Orders",
        type_name="Orders",
        domain_label=None,
        table_label="Orders",
        table_id=1,
        source_id="pg",
        id_column="id",
        pk_columns=[],
        catalog_name="postgresql",
        schema_name="public",
        table_name="orders",
        properties={},
    )
    assert nm.traversal_only is False


def test_node_mapping_traversal_only_can_be_set():
    nm = NodeMapping(
        label="Logistics:Shipments",
        type_name="Logistics_Shipments",
        domain_label="Logistics",
        table_label="Shipments",
        table_id=99,
        source_id="pg2",
        id_column="shipment_id",
        pk_columns=[],
        catalog_name="pg2",
        schema_name="logistics",
        table_name="shipments",
        properties={"shipmentId": "shipment_id"},
        traversal_only=True,
    )
    assert nm.traversal_only is True


# ---------------------------------------------------------------------------
# CypherLabelMap.from_schema — cross-domain traversal_only nodes (REQ-440–444)
# ---------------------------------------------------------------------------


def _make_ctx(owned_table_id: int = 1):
    """Minimal fake CompilationContext with one table in 'sales' domain."""
    table = TableMeta(
        type_name="Sales_Orders",
        table_id=owned_table_id,
        source_id="pg",
        catalog_name="postgresql",
        source_type="postgresql",
        schema_name="public",
        table_name="sa_orders",
        domain_id="sales",
        # A TableMeta carries the names it is queried by (label_map reads its _name_ from them).
        field_name="sales__orders",
        display_name="",
        original_table_name="",
    )
    ctx = CompilationContext(
        tables={"sales__orders": table},
        joins={},
        aggregate_columns={owned_table_id: [("id", "integer"), ("amount", "float")]},
        pk_columns={},
        native_filter_columns={},
        parameters={},
        parameter_names={},
        physical_to_sql={},
        gql_governed_object_cols=set(),
        gql_json_columns=set(),
        exposed_to_physical={},
        column_aliases={},
    )
    return ctx


def test_from_schema_no_cross_domain_params_no_traversal_only():
    """Without cross-domain params, no traversal_only nodes added."""
    ctx = _make_ctx()
    lm = CypherLabelMap.from_schema(ctx, domain_access=["*"])
    assert all(not nm.traversal_only for nm in lm.nodes.values())


def test_from_schema_cross_domain_adds_traversal_only_node():
    """Cross-domain target reachable via relationship gets traversal_only=True.

    Table name "l_shipments" has domain initials "l" (logistics → "l"), so
    _strip_domain_prefix strips "l_" prefix → table_label = "Shipments",
    type_name = "Logistics_Shipments".
    """
    ctx = _make_ctx(owned_table_id=1)
    all_tables = [
        {
            "id": 1,
            "table_name": "sa_orders",
            "schema_name": "public",
            "source_id": "pg",
            "domain_id": "sales",
        },
        # "l_" prefix matches domain initials for "logistics" (first letter = "l")
        {
            "id": 2,
            "table_name": "l_shipments",
            "schema_name": "logistics_schema",
            "source_id": "pg2",
            "domain_id": "logistics",
        },
    ]
    all_relationships = [
        {
            "source_table_id": 1,
            "target_table_id": 2,
            "source_column": "shipment_id",
            "target_column": "id",
            "alias": "SHIPPED_VIA",
            "computed_cypher_alias": None,
            "graphql_alias": "l_shipments",
            "disable_cypher": False,
            "hide_target_meta": False,
        }
    ]
    all_column_types = {
        2: [ColumnMetadata("id", "integer", False), ColumnMetadata("status", "varchar", True)],
    }
    lm = CypherLabelMap.from_schema(
        ctx,
        domain_access=["sales"],
        all_tables=all_tables,
        all_relationships=all_relationships,
        all_column_types=all_column_types,
    )
    # Cross-domain node should exist and be traversal_only
    assert "Logistics_Shipments" in lm.nodes
    xnode = lm.nodes["Logistics_Shipments"]
    assert xnode.traversal_only is True
    assert xnode.domain_label == "Logistics"
    assert xnode.table_label == "Shipments"
    # Owned node must not be traversal_only
    assert not lm.nodes["Sales_Orders"].traversal_only
    # Cross-domain relationship should be registered
    assert any(r.rel_type == "SHIPPED_VIA" for r in lm.relationships.values())


def test_traversal_node_properties_use_alias_not_inline_conversion():
    """A cross-domain traversal node names the column it is joined on by its configured alias, not
    by apply_sql_name."""
    ctx = _make_ctx(owned_table_id=1)
    all_tables = [
        {
            "id": 1,
            "table_name": "sa_orders",
            "schema_name": "public",
            "source_id": "pg",
            "domain_id": "sales",
        },
        {
            "id": 2,
            "table_name": "l_shipments",
            "schema_name": "logistics_schema",
            "source_id": "pg2",
            "domain_id": "logistics",
            # Column with explicit alias that differs from apply_sql_name result
            "columns": [
                {"column_name": "id", "alias": None},
                {"column_name": "breedName", "alias": "breed_label"},
            ],
        },
    ]
    all_relationships = [
        {
            "source_table_id": 1,
            "target_table_id": 2,
            "source_column": "shipment_id",
            "target_column": "breedName",
            "alias": "SHIPPED_VIA",
            "computed_cypher_alias": None,
            "graphql_alias": "l_shipments",
            "disable_cypher": False,
            "hide_target_meta": False,
        }
    ]
    all_column_types = {
        2: [ColumnMetadata("id", "integer", False), ColumnMetadata("breedName", "varchar", True)],
    }
    lm = CypherLabelMap.from_schema(
        ctx,
        domain_access=["sales"],
        all_tables=all_tables,
        all_relationships=all_relationships,
        all_column_types=all_column_types,
    )
    xnode = lm.nodes["Logistics_Shipments"]
    # breedName has alias "breed_label": the alias is its property, as it is its GraphQL and SQL
    # name, and the column it reads is the alias, never an inline conversion.
    assert xnode.properties.get("breed_label") == "breed_label"
    assert "breedName" not in xnode.properties


def _hop_table(table_id: int, name: str, domain: str, columns: list[dict]) -> dict:
    return {
        "id": table_id,
        "table_name": name,
        "schema_name": "public",
        "source_id": "pg",
        "domain_id": domain,
        "columns": columns,
    }


def _hop(
    source: int,
    source_column: str,
    target: int,
    target_column: str,
    alias: str,
    *,
    hide_target_meta: bool = False,
) -> dict:
    return {
        "source_table_id": source,
        "target_table_id": target,
        "source_column": source_column,
        "target_column": target_column,
        "alias": alias,
        "computed_cypher_alias": None,
        "graphql_alias": None,
        "disable_cypher": False,
        "hide_target_meta": hide_target_meta,
    }


def _hop_map(ctx, tables: list[dict], relationships: list[dict]) -> CypherLabelMap:
    return CypherLabelMap.from_schema(
        ctx,
        domain_access=["sales"],
        all_tables=tables,
        all_relationships=relationships,
        all_column_types={
            t["id"]: [ColumnMetadata(c["column_name"], "varchar", True) for c in t["columns"]]
            for t in tables
        },
    )


_ORDERS = _hop_table(
    1,
    "sa_orders",
    "sales",
    [
        {"column_name": "id", "visible_to": ["seller"]},
        {"column_name": "shipment_id", "visible_to": ["seller"]},
    ],
)
_SHIPMENTS = _hop_table(
    2,
    "l_shipments",
    "logistics",
    [
        {"column_name": "id", "visible_to": []},
        {"column_name": "shipment_key", "visible_to": []},
        {"column_name": "depot_id", "visible_to": ["shipper"]},
        {"column_name": "declaredValue", "alias": "insured_for", "visible_to": ["shipper"]},
    ],
)


def test_a_traversal_node_names_the_key_its_hop_joins_on_and_no_other_column():
    """REQ-442, REQ-1132: the role is served no column of a table outside its compilation."""
    lm = _hop_map(
        _make_ctx(), [_ORDERS, _SHIPMENTS], [_hop(1, "shipment_id", 2, "shipment_key", "SHIPS")]
    )
    node = lm.nodes["Logistics_Shipments"]
    assert node.traversal_only
    assert list(node.physical_properties.values()) == ["shipment_key"]
    assert set(node.properties) == set(node.physical_properties)
    assert node.property_of(node.id_column) in node.properties
    assert node.property_aliases == ()
    assert not node.key_readable


def test_a_traversal_node_types_the_key_columns_it_names():
    """Each property a node names has its registered type, a far node's as any other's."""
    lm = _hop_map(
        _make_ctx(),
        [_ORDERS, _SHIPMENTS],
        [_hop(1, "id,shipment_id", 2, "id,declaredValue", "SHIPS")],
    )
    node = lm.nodes["Logistics_Shipments"]
    assert dict(node.property_types) == {"id": "varchar", "insured_for": "varchar"}


def test_no_node_is_reached_by_a_relationship_on_a_column_that_is_not_registered():
    """REQ-2400: a stored relationship whose column was dropped since joins nothing."""
    lm = _hop_map(
        _make_ctx(), [_ORDERS, _SHIPMENTS], [_hop(1, "shipment_id", 2, "dropped", "SHIPS")]
    )
    assert list(lm.nodes) == ["Sales_Orders"] and lm.relationships == {}


def test_a_traversal_node_names_each_column_of_a_composite_key():
    lm = _hop_map(
        _make_ctx(),
        [_ORDERS, _SHIPMENTS],
        [_hop(1, "id,shipment_id", 2, "id,depot_id", "SHIPS")],
    )
    node = lm.nodes["Logistics_Shipments"]
    assert list(node.physical_properties.values()) == ["id", "depot_id"]
    assert node.id_column == "id"


_DEPOTS = _hop_table(
    3,
    "l_depots",
    "logistics",
    [{"column_name": "id", "visible_to": []}, {"column_name": "address", "visible_to": []}],
)
_IN_EITHER_ORDER = pytest.mark.parametrize("listed", [list, lambda rels: rels[::-1]])


@_IN_EITHER_ORDER
def test_only_a_table_one_hop_from_a_served_table_is_a_node(listed):
    """REQ-1132: a role is described its tables' neighbours, never a neighbour's, and a
    neighbour's node names no column the hop on from it would join on."""
    lm = _hop_map(
        _make_ctx(),
        [_ORDERS, _SHIPMENTS, _DEPOTS],
        listed([_hop(1, "shipment_id", 2, "id", "SHIPS"), _hop(2, "depot_id", 3, "id", "FROM")]),
    )
    assert set(lm.nodes) == {"Sales_Orders", "Logistics_Shipments"}
    assert [r.rel_type for r in lm.relationships.values()] == ["SHIPS"]
    assert set(lm.aliases) == {"SHIPS"}
    assert lm.domains["Logistics"] == ["Logistics_Shipments"]
    assert "Depots" not in lm.nodes_by_table
    shipments = lm.nodes["Logistics_Shipments"].physical_properties
    assert list(shipments.values()) == ["id"]


@_IN_EITHER_ORDER
def test_a_neighbour_is_reached_from_the_served_table_and_not_through_another(listed):
    lm = _hop_map(
        _make_ctx(),
        [_ORDERS, _SHIPMENTS, _DEPOTS],
        listed(
            [
                _hop(1, "shipment_id", 2, "id", "SHIPS"),
                _hop(2, "depot_id", 3, "id", "FROM"),
                _hop(1, "id", 3, "id", "STORED_AT"),
            ]
        ),
    )
    assert set(lm.nodes) == {"Sales_Orders", "Logistics_Shipments", "Logistics_Depots"}
    assert {r.rel_type for r in lm.relationships.values()} == {"SHIPS", "STORED_AT"}


def test_a_relationship_hiding_its_targets_metadata_adds_no_node():
    """REQ-1132: the per-relationship opt-out suppresses the target from discovery."""
    lm = _hop_map(
        _make_ctx(),
        [_ORDERS, _SHIPMENTS],
        [_hop(1, "shipment_id", 2, "id", "SHIPS", hide_target_meta=True)],
    )
    assert list(lm.nodes) == ["Sales_Orders"]
    assert lm.relationships == {} and lm.aliases == {} and "Logistics" not in lm.domains


@_IN_EITHER_ORDER
def test_a_target_one_relationship_hides_is_reached_by_another_that_does_not(listed):
    lm = _hop_map(
        _make_ctx(),
        [_ORDERS, _SHIPMENTS],
        listed(
            [
                _hop(1, "shipment_id", 2, "shipment_key", "HIDDEN", hide_target_meta=True),
                _hop(1, "shipment_id", 2, "id", "SHIPS"),
            ]
        ),
    )
    assert [r.rel_type for r in lm.relationships.values()] == ["SHIPS"]
    shipments = lm.nodes["Logistics_Shipments"].physical_properties
    assert list(shipments.values()) == ["id"]


def _through_a_junction(served: list[tuple[str, str]]):
    """SHIPS from the role's table to a far one through a junction it is served ``served`` of."""
    packing = _hop_table(
        4,
        "packing",
        "sales",
        [
            {"column_name": c, "visible_to": []}
            for c in ("order_id", "shipment_id", "kind", "note", "margin")
        ],
    )
    ctx = _make_ctx()
    ctx.aggregate_columns[4] = served
    rel = {
        **_hop(1, "id", 2, "id", "SHIPS"),
        "via_table_id": 4,
        "via_source_column": "order_id",
        "via_target_column": "shipment_id",
        "via_type_column": "kind",
        "via_type_value": "SHIPS",
        "via_label_source": "column",
    }
    lm = _hop_map(ctx, [_ORDERS, _SHIPMENTS, packing], [rel])
    (edge,) = lm.relationships.values()
    assert edge.via is not None
    return edge.via


def test_a_cross_domain_edge_names_the_junction_columns_the_role_is_served():
    via = _through_a_junction([("order_id", "varchar"), ("kind", "varchar"), ("note", "varchar")])
    assert via.attributes == {"note": "note"}
    assert via.attribute_types == (("note", "varchar"),)
    assert via.type_attribute == "kind"


def test_a_cross_domain_edge_names_no_junction_column_the_role_is_not_served():
    via = _through_a_junction([])
    assert via.attributes == {}
    assert via.attribute_types == () and via.type_attribute is None


def test_from_schema_star_domain_access_skips_cross_domain():
    """domain_access=['*'] means all tables are owned; no traversal_only nodes added."""
    ctx = _make_ctx(owned_table_id=1)
    all_tables = [
        {
            "id": 1,
            "table_name": "sa_orders",
            "schema_name": "public",
            "source_id": "pg",
            "domain_id": "sales",
        },
        {
            "id": 2,
            "table_name": "l_shipments",
            "schema_name": "logistics_schema",
            "source_id": "pg2",
            "domain_id": "logistics",
        },
    ]
    all_relationships = [
        {
            "source_table_id": 1,
            "target_table_id": 2,
            "source_column": "shipment_id",
            "target_column": "id",
            "alias": "SHIPPED_VIA",
            "computed_cypher_alias": None,
            "graphql_alias": "l_shipments",
            "disable_cypher": False,
            "hide_target_meta": False,
        }
    ]
    all_column_types = {2: [ColumnMetadata("id", "integer", False)]}
    lm = CypherLabelMap.from_schema(
        ctx,
        domain_access=["*"],
        all_tables=all_tables,
        all_relationships=all_relationships,
        all_column_types=all_column_types,
    )
    # No traversal_only nodes because * access means everything is owned
    assert "Logistics_Shipments" not in lm.nodes


def test_from_schema_no_cross_domain_rel_when_target_already_owned():
    """No traversal_only node added when target table is already in the role's context."""
    ctx = _make_ctx(owned_table_id=1)
    # Add a second owned table manually to ctx
    table2 = TableMeta(
        type_name="Sales_Products",
        table_id=2,
        source_id="pg",
        catalog_name="postgresql",
        source_type="postgresql",
        schema_name="public",
        table_name="sa_products",
        domain_id="sales",
        field_name="sales__products",
        display_name="",
        original_table_name="",
    )
    ctx.tables["sales__products"] = table2
    ctx.aggregate_columns[2] = [("id", "integer"), ("name", "varchar")]

    all_tables = [
        {
            "id": 1,
            "table_name": "sa_orders",
            "schema_name": "public",
            "source_id": "pg",
            "domain_id": "sales",
        },
        {
            "id": 2,
            "table_name": "sa_products",
            "schema_name": "public",
            "source_id": "pg",
            "domain_id": "sales",
        },
    ]
    all_relationships = [
        {
            "source_table_id": 1,
            "target_table_id": 2,
            "source_column": "product_id",
            "target_column": "id",
            "alias": "HAS_PRODUCT",
            "computed_cypher_alias": None,
            "graphql_alias": "sa_products",
            "disable_cypher": False,
            "hide_target_meta": False,
        }
    ]
    all_column_types = {2: [ColumnMetadata("id", "integer", False)]}
    lm = CypherLabelMap.from_schema(
        ctx,
        domain_access=["sales"],
        all_tables=all_tables,
        all_relationships=all_relationships,
        all_column_types=all_column_types,
    )
    # Both nodes owned — no traversal_only
    assert all(not nm.traversal_only for nm in lm.nodes.values())


# ---------------------------------------------------------------------------
# REQ-1320: star-schema modeling roles → Fact/Dimension labels
# ---------------------------------------------------------------------------


def _role_nm(table_id: int, modeling_role: str | None) -> NodeMapping:
    return NodeMapping(
        label="Orders",
        type_name="Orders",
        domain_label=None,
        table_label="Orders",
        table_id=table_id,
        source_id="pg",
        id_column="id",
        pk_columns=[],
        catalog_name="postgresql",
        schema_name="public",
        table_name="orders",
        properties={},
        modeling_role=modeling_role,
    )


def test_role_label_fact():
    assert _role_nm(1, "fact").role_label == "Fact"


def test_role_label_dimension():
    assert _role_nm(1, "dimension").role_label == "Dimension"


def test_role_label_none_when_untagged():
    assert _role_nm(1, None).role_label is None


def test_from_schema_applies_modeling_roles_from_all_tables():
    """all_tables carries modeling_role; every node with a matching table_id is tagged."""
    ctx = _make_ctx(owned_table_id=1)
    all_tables = [
        {
            "id": 1,
            "table_name": "sa_orders",
            "schema_name": "public",
            "source_id": "pg",
            "domain_id": "sales",
            "modeling_role": "fact",
        },
    ]
    lm = CypherLabelMap.from_schema(
        ctx,
        domain_access=["sales"],
        all_tables=all_tables,
        all_relationships=[],
        all_column_types={},
    )
    nm = lm.nodes["Sales_Orders"]
    assert nm.modeling_role == "fact"
    assert nm.role_label == "Fact"


def test_from_schema_without_all_tables_leaves_role_unset():
    ctx = _make_ctx()
    lm = CypherLabelMap.from_schema(ctx, domain_access=["*"])
    assert all(nm.modeling_role is None for nm in lm.nodes.values())


def test_from_schema_tags_cross_domain_traversal_node_role():
    """A cross-domain traversal_only node also gets its modeling_role from all_tables."""
    ctx = _make_ctx(owned_table_id=1)
    all_tables = [
        {
            "id": 1,
            "table_name": "sa_orders",
            "schema_name": "public",
            "source_id": "pg",
            "domain_id": "sales",
            "modeling_role": "fact",
        },
        {
            "id": 2,
            "table_name": "l_shipments",
            "schema_name": "logistics_schema",
            "source_id": "pg2",
            "domain_id": "logistics",
            "modeling_role": "dimension",
        },
    ]
    all_relationships = [
        {
            "source_table_id": 1,
            "target_table_id": 2,
            "source_column": "shipment_id",
            "target_column": "id",
            "alias": "SHIPPED_VIA",
            "computed_cypher_alias": None,
            "graphql_alias": "l_shipments",
            "disable_cypher": False,
            "hide_target_meta": False,
        }
    ]
    all_column_types = {2: [ColumnMetadata("id", "integer", False)]}
    lm = CypherLabelMap.from_schema(
        ctx,
        domain_access=["sales"],
        all_tables=all_tables,
        all_relationships=all_relationships,
        all_column_types=all_column_types,
    )
    assert lm.nodes["Sales_Orders"].role_label == "Fact"
    assert lm.nodes["Logistics_Shipments"].role_label == "Dimension"


# ---------------------------------------------------------------------------
# A remote GraphQL table's object fields (REQ-1991)
# ---------------------------------------------------------------------------


def test_an_embedded_object_is_a_property_and_a_registered_reference_is_not():
    """An embedded object of an unregistered type is a (map) property of the node; a field pointing
    at a registered type, one object or a list, is reached over its edge instead."""
    from provisa.graphql_remote.relation_columns import table_edge_columns

    sources = {
        "remote": {
            "tables": [
                {
                    "sql_name": "sa_orders",
                    "gql_type_name": "Order",
                    "columns": [
                        {"name": "id", "type": "integer"},
                        {"name": "address", "type": "jsonb", "gql_object_type": "Address"},
                        {"name": "customer", "type": "jsonb", "gql_object_type": "Customer"},
                        {
                            "name": "lines",
                            "type": "jsonb",
                            "gql_object_type": "Line",
                            "gql_is_list": True,
                        },
                    ],
                },
                {"sql_name": "customers", "gql_type_name": "Customer", "columns": []},
                {"sql_name": "lines", "gql_type_name": "Line", "columns": []},
            ]
        }
    }
    ctx = _make_ctx()
    ctx.tables["sales__orders"] = replace(ctx.tables["sales__orders"], source_id="remote")
    ctx.aggregate_columns = {
        1: [("id", "integer"), ("address", "jsonb"), ("customer", "jsonb"), ("lines", "jsonb")]
    }
    ctx.gql_governed_object_cols = table_edge_columns(sources, {("remote", "sa_orders"): 1})
    assert ctx.gql_governed_object_cols == {(1, "customer"), (1, "lines")}

    # The schema names its declared object columns (gql_json_columns) as it spells them.
    ctx.gql_json_columns = {(1, "address"), (1, "customer"), (1, "lines")}
    lm = CypherLabelMap.from_schema(ctx, domain_access=["*"])
    (node,) = lm.nodes.values()
    assert set(node.properties) == {"id", "address"}
    assert node.map_properties == {"address"}


def _map_property_label_map() -> CypherLabelMap:
    ctx = _make_ctx()
    ctx.aggregate_columns = {1: [("id", "integer"), ("ship_to", "jsonb"), ("note", "varchar")]}
    # Spelled by the schema as shipTo, its physical name ship_to.
    ctx.gql_json_columns = {(1, "shipTo")}
    ctx.exposed_to_physical = {(1, "shipTo"): "ship_to"}
    return CypherLabelMap.from_schema(ctx, domain_access=["*"])


@pytest.mark.parametrize(
    "cypher, column",
    [
        # An unaliased property is named as written (o.shipTo); its kind is keyed lower-cased.
        ("MATCH (o:Orders) RETURN o.shipTo, o.note", "o.shipto"),
        ("MATCH (o:Orders) RETURN o.shipTo AS address, o.note", "address"),
    ],
)
def test_a_returned_map_property_is_a_map_whatever_form_the_engine_gives(cypher, column):
    """REQ-1991: a declared object column comes back as JSON text from one engine and decoded
    from another; either way the client receives a map. A text column is left as it is."""
    from provisa.gql.assembler import assemble_rows
    from provisa.cypher.parser import parse_cypher
    from provisa.gql.translator import cypher_to_sql
    from provisa.gql.translator_types import GraphVarKind

    lm = _map_property_label_map()
    (node,) = lm.nodes.values()
    assert node.map_properties == {"shipTo"}
    _, _, graph_vars = cypher_to_sql(parse_cypher(cypher), lm, {})
    assert graph_vars == {column: GraphVarKind.MAP}

    as_text = {column: '{"city": "Oslo"}', "o.note": '{"not": "a map"}'}
    as_decoded = {column: {"city": "Oslo"}, "o.note": '{"not": "a map"}'}
    for row in (as_text, as_decoded):
        assert assemble_rows([row], graph_vars) == [
            {column: {"city": "Oslo"}, "o.note": '{"not": "a map"}'}
        ]
