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
from provisa.compiler.context import build_context
from provisa.compiler.introspect import ColumnMetadata
from provisa.compiler.schema_types import SchemaInput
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
# CypherLabelMap.from_schema — tables one relationship from a served one (REQ-440–444)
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


def test_from_schema_adds_no_traversal_only_node_of_a_data_domain():
    lm = CypherLabelMap.from_schema(_make_ctx(), domain_access=["*"])
    assert all(not nm.traversal_only for nm in lm.nodes.values())


def _hop_table(table_id: int, name: str, domain: str, columns: list[dict]) -> dict:
    return {
        "id": table_id,
        "table_name": name,
        "schema_name": "public",
        "source_id": "pg",
        "domain_id": domain,
        "columns": columns,
        "write_ops": [],
        "write_returns_rows": False,
        "write_refused_forms": [],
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
        "id": alias,
        "source_table_id": source,
        "target_table_id": target,
        "source_column": source_column,
        "target_column": target_column,
        "cardinality": "many-to-one",
        "alias": alias,
        "computed_cypher_alias": None,
        "graphql_alias": alias.lower(),
        "disable_cypher": False,
        "hide_target_meta": hide_target_meta,
    }


def _hop_map(tables: list[dict], relationships: list[dict]) -> CypherLabelMap:
    """The graph of a role of ``sales`` alone, as the server builds it: its compiled context over
    the whole registry."""
    domain_access = ["sales"]
    ctx = build_context(
        SchemaInput(
            tables=tables,
            relationships=relationships,
            column_types={
                t["id"]: [ColumnMetadata(c["column_name"], "varchar", True) for c in t["columns"]]
                for t in tables
            },
            naming_rules=[],
            role={"id": "seller", "capabilities": ["usage"], "domain_access": domain_access},
            domains=[{"id": "sales"}, {"id": "logistics"}],
        )
    )
    return CypherLabelMap.from_schema(ctx, domain_access=domain_access, all_tables=tables)


def _described(lm: CypherLabelMap) -> set[str]:
    return {nm.table_label for nm in lm.nodes.values()}


def _unserved(lm: CypherLabelMap) -> set[tuple[str, str]]:
    return {(node.label, node.rel_type) for node in lm.unserved}


_ORDERS = _hop_table(
    1,
    "orders",
    "sales",
    [
        {"column_name": "id", "visible_to": ["seller"]},
        {"column_name": "shipment_id", "visible_to": ["seller"]},
    ],
)
_SHIPMENTS = _hop_table(
    2,
    "shipments",
    "logistics",
    [
        {"column_name": "id", "visible_to": []},
        {"column_name": "shipment_key", "visible_to": []},
        {"column_name": "depot_id", "visible_to": ["shipper"]},
        {"column_name": "declaredValue", "alias": "insured_for", "visible_to": ["shipper"]},
    ],
)


@pytest.mark.parametrize(
    ("source_key", "far_key"),
    [
        ("shipment_id", "shipment_key"),
        ("shipment_id", "declaredValue"),  # a column with an alias
        ("id,shipment_id", "id,depot_id"),
        ("id,shipment_id", "id,declaredValue"),
    ],
)
def test_a_table_the_role_is_served_no_column_of_is_no_node_whatever_its_hop_joins_on(
    source_key, far_key
):
    """REQ-442: every hop to it is refused, so the graph describes neither it, nor its key, nor the
    relationship; what a refusal knows it by names no column."""
    lm = _hop_map([_ORDERS, _SHIPMENTS], [_hop(1, source_key, 2, far_key, "SHIPS")])
    assert _described(lm) == {"Orders"}
    assert lm.relationships == {} and lm.aliases == {}
    assert "Logistics" not in lm.domains and "Shipments" not in lm.nodes_by_table
    assert _unserved(lm) == {("Logistics:Shipments", "SHIPS")}


def _published(table: dict, column: str) -> dict:
    """``table`` with ``column`` published to the role across domains."""
    return {
        **table,
        "columns": [
            {**c, "scope": "public", "visible_to": ["seller"]} if c["column_name"] == column else c
            for c in table["columns"]
        ],
    }


def test_a_far_table_that_publishes_a_column_to_the_role_is_a_node_with_that_column():
    lm = _hop_map(
        [_ORDERS, _published(_SHIPMENTS, "declaredValue")],
        [_hop(1, "shipment_id", 2, "shipment_key", "SHIPS")],
    )
    (node,) = [nm for nm in lm.nodes.values() if nm.table_label == "Shipments"]
    assert not node.traversal_only
    # The alias is its property, as it is its GraphQL and SQL name, never an inline conversion.
    assert node.properties == {"insured_for": "insured_for"}
    assert dict(node.property_types) == {"insured_for": "varchar"}
    assert [r.rel_type for r in lm.relationships.values()] == ["SHIPS"]
    assert lm.unserved == []


_DEPOTS = _hop_table(
    3,
    "depots",
    "logistics",
    [{"column_name": "id", "visible_to": []}, {"column_name": "address", "visible_to": []}],
)
_IN_EITHER_ORDER = pytest.mark.parametrize("listed", [list, lambda rels: rels[::-1]])


@_IN_EITHER_ORDER
def test_only_a_table_one_hop_from_a_served_table_is_said_to_be_unserved(listed):
    """REQ-1132: a role is told of its tables' neighbours, never of a neighbour's."""
    lm = _hop_map(
        [_ORDERS, _SHIPMENTS, _DEPOTS],
        listed([_hop(1, "shipment_id", 2, "id", "SHIPS"), _hop(2, "depot_id", 3, "id", "FROM")]),
    )
    assert _described(lm) == {"Orders"}
    assert _unserved(lm) == {("Logistics:Shipments", "SHIPS")}


@_IN_EITHER_ORDER
def test_a_neighbour_is_reached_from_the_served_table_and_not_through_another(listed):
    lm = _hop_map(
        [_ORDERS, _SHIPMENTS, _DEPOTS],
        listed(
            [
                _hop(1, "shipment_id", 2, "id", "SHIPS"),
                _hop(2, "depot_id", 3, "id", "FROM"),
                _hop(1, "id", 3, "id", "STORED_AT"),
            ]
        ),
    )
    assert _described(lm) == {"Orders"}
    assert _unserved(lm) == {("Logistics:Shipments", "SHIPS"), ("Logistics:Depots", "STORED_AT")}


def test_a_relationship_hiding_its_targets_metadata_tells_of_no_table():
    """REQ-1132: the per-relationship opt-out suppresses the target from discovery."""
    lm = _hop_map(
        [_ORDERS, _SHIPMENTS],
        [_hop(1, "shipment_id", 2, "id", "SHIPS", hide_target_meta=True)],
    )
    assert _described(lm) == {"Orders"} and lm.unserved == []
    assert lm.relationships == {} and lm.aliases == {} and "Logistics" not in lm.domains


@_IN_EITHER_ORDER
def test_a_target_one_relationship_hides_is_told_of_by_another_that_does_not(listed):
    lm = _hop_map(
        [_ORDERS, _SHIPMENTS],
        listed(
            [
                _hop(1, "shipment_id", 2, "shipment_key", "HIDDEN", hide_target_meta=True),
                _hop(1, "shipment_id", 2, "id", "SHIPS"),
            ]
        ),
    )
    assert _unserved(lm) == {("Logistics:Shipments", "SHIPS")}


def _through_a_junction(served: set[str], shipments: dict) -> CypherLabelMap:
    """The graph with SHIPS from the role's table to ``shipments`` through a junction it is served
    ``served`` of."""
    packing = _hop_table(
        4,
        "packing",
        "sales",
        [
            {"column_name": c, "visible_to": ["seller"] if c in served else []}
            for c in ("order_id", "shipment_id", "kind", "note", "margin")
        ],
    )
    rel = {
        **_hop(1, "id", 2, "id", "SHIPS"),
        "via_table_id": 4,
        "via_source_column": "order_id",
        "via_target_column": "shipment_id",
        "via_type_column": "kind",
        "via_type_value": "SHIPS",
        "via_label_source": "column",
    }
    return _hop_map([_ORDERS, shipments, packing], [rel])


def test_a_cross_domain_edge_names_the_junction_columns_the_role_is_served():
    served = {"order_id", "kind", "note"}
    (edge,) = _through_a_junction(served, _published(_SHIPMENTS, "id")).relationships.values()
    assert edge.via is not None
    assert edge.via.attributes == {"note": "note"}
    assert edge.via.attribute_types == (("note", "varchar"),)
    assert edge.via.type_attribute == "kind"


def test_a_cross_domain_edge_names_no_junction_column_the_role_is_not_served():
    (edge,) = _through_a_junction({"order_id"}, _published(_SHIPMENTS, "id")).relationships.values()
    assert edge.via is not None
    assert edge.via.attributes == {}
    assert edge.via.attribute_types == () and edge.via.type_attribute is None


def test_a_relationship_through_a_junction_the_role_is_served_no_column_of_is_no_edge():
    """REQ-1132: nothing the role is described names the junction."""
    lm = _through_a_junction(set(), _published(_SHIPMENTS, "id"))
    assert _described(lm) == {"Orders", "Shipments"}
    assert lm.relationships == {} and lm.aliases == {} and lm.unserved == []


def test_two_relationships_of_one_type_between_two_tables_are_two_edges():
    """Two relationships through one junction, on different columns of it, are both named for it."""
    moves = _hop_table(
        4,
        "moves",
        "sales",
        [
            {"column_name": c, "visible_to": ["seller"]}
            for c in ("order_id", "from_shipment", "to_shipment")
        ],
    )
    rels = [
        {
            **_hop(1, "id", 2, "id", f"moved_{way}"),
            "alias": None,
            "via_table_id": 4,
            "via_source_column": "order_id",
            "via_target_column": f"{way}_shipment",
            "via_type_column": None,
            "via_type_value": None,
            "via_label_source": "table",
        }
        for way in ("from", "to")
    ]
    lm = _hop_map([_ORDERS, _published(_SHIPMENTS, "id"), moves], rels)
    assert {(r.rel_type, r.field_name) for r in lm.relationships.values()} == {
        ("MOVES", "moved_from"),
        ("MOVES", "moved_to"),
    }
    assert lm.aliases["MOVES"] == list(lm.relationships.values())


def test_a_junction_to_an_unserved_table_is_no_node_either():
    """REQ-1586: a declared junction is an edge, and no entity where its edge is not served."""
    lm = _through_a_junction({"order_id", "note"}, _SHIPMENTS)
    assert _described(lm) == {"Orders"} and lm.relationships == {}
    assert _unserved(lm) == {("Logistics:Shipments", "SHIPS")}


def test_a_table_of_the_roles_own_domain_it_is_served_no_column_of_is_unserved_too():
    """Reaching a table's domain serves no column of it."""
    lm = _hop_map(
        [_ORDERS, {**_SHIPMENTS, "domain_id": "sales"}],
        [_hop(1, "shipment_id", 2, "id", "SHIPS")],
    )
    assert _described(lm) == {"Orders"}
    assert [node.rel_type for node in lm.unserved] == ["SHIPS"]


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
    lm = CypherLabelMap.from_schema(
        ctx,
        domain_access=["sales"],
        all_tables=all_tables,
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
    )
    nm = lm.nodes["Sales_Orders"]
    assert nm.modeling_role == "fact"
    assert nm.role_label == "Fact"


def test_from_schema_without_all_tables_leaves_role_unset():
    ctx = _make_ctx()
    lm = CypherLabelMap.from_schema(ctx, domain_access=["*"])
    assert all(nm.modeling_role is None for nm in lm.nodes.values())


def test_from_schema_tags_a_far_node_with_its_role():
    """A node of another domain also gets its modeling_role from all_tables."""
    lm = _hop_map(
        [
            {**_ORDERS, "modeling_role": "fact"},
            {**_published(_SHIPMENTS, "id"), "modeling_role": "dimension"},
        ],
        [_hop(1, "shipment_id", 2, "id", "SHIPS")],
    )
    assert {nm.table_label: nm.role_label for nm in lm.nodes.values()} == {
        "Orders": "Fact",
        "Shipments": "Dimension",
    }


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
