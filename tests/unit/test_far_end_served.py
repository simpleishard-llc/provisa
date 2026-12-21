# Copyright (c) 2026 Kenneth Stott
# Canary: 6f1d2b84-0c5e-4b7a-9e39-d27a51f8c0b6
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A registered relationship into another domain is followed only when the role is served a column
of the far table; with none a hand-written SQL join is refused saying so, a Cypher hop is left out
(REQ-2426, amended 2026-12-20, EVERY RELATIONSHIP IS OPTIONAL, NO ATTRIBUTE), GraphQL has no field
for it, and the graph a role is described leaves the far table out (THE FAR END MUST BE
SERVED)."""

# Requirements: REQ-440, REQ-441, REQ-442, REQ-443, REQ-444, REQ-1132, REQ-2426

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import pytest
import sqlglot
from graphql import GraphQLSchema, parse, validate

from provisa.compiler.context import build_context
from provisa.compiler.introspect import ColumnMetadata
from provisa.compiler.rls import RLSContext
from provisa.compiler.schema_gen import generate_schema
from provisa.compiler.schema_types import SchemaInput
from provisa.compiler.sql_rewrite import make_semantic_sql
from provisa.compiler.sql_types import CompilationContext
from provisa.compiler.sql_validator import GovernanceRefused, validate_sql
from provisa.compiler.stage2 import GovernanceContext, build_governance_context
from provisa.cypher.parser import parse_cypher
from provisa.gql.label_map import CypherLabelMap
from provisa.gql.mistakes import UnservedHopRefused
from provisa.gql.translator import cypher_to_sql
from provisa.gql.translator_types import CypherTranslateError

_ROLE = "seller"
_ORDERS, _PRODUCTS, _DEPOTS, _LINES = 1, 2, 3, 4


def _column(name: str, scope: str = "domain", visible_to: tuple[str, ...] = ()) -> dict:
    return {
        "column_name": name,
        "visible_to": list(visible_to),
        "scope": scope,
        "native_filter_type": None,
        "data_type": "integer",
        "is_primary_key": name == "id",
    }


def _table(table_id: int, domain: str, name: str, columns: list[dict]) -> dict:
    return {
        "id": table_id,
        "domain_id": domain,
        "source_id": "pg",
        "schema_name": "public",
        "table_name": name,
        "columns": columns,
        "write_ops": [],
        "write_returns_rows": True,
        "write_refused_forms": [],
    }


def _relationship(
    rel_id: str, source: int, source_column: str, target: int, target_column: str, **more: Any
) -> dict:
    return {
        "id": rel_id,
        "source_table_id": source,
        "target_table_id": target,
        "source_column": source_column,
        "target_column": target_column,
        "cardinality": "many-to-one",
        "alias": None,
        # The stored type, as the loader serves it where no alias is pinned.
        "computed_cypher_alias": "IS_PRODUCT" if target == _PRODUCTS else rel_id.upper(),
        "hide_target_meta": False,
        **more,
    }


_TO_PRODUCT = _relationship("orders-to-products", _ORDERS, "product_id", _PRODUCTS, "id")


@dataclass
class _Surfaces:
    """What one role is served, on each of the three languages."""

    schema: GraphQLSchema
    ctx: CompilationContext
    gov: GovernanceContext
    role: dict
    tables: list[dict]
    graph: CypherLabelMap

    def sql(self, statement: str) -> list[tuple[str, str]]:
        return self._violations(sqlglot.parse_one(statement, read="postgres"))

    def cypher(self, statement: str) -> list[tuple[str, str]]:
        tree, _, _ = cypher_to_sql(parse_cypher(statement, self.graph), self.graph, {})
        return self._violations(make_semantic_sql(tree, self.ctx))

    def graphql(self, statement: str) -> list[str]:
        return [e.message for e in validate(self.schema, parse(statement))]

    def _violations(self, tree: Any) -> list[tuple[str, str]]:
        found = validate_sql(tree, self.ctx, self.gov, self.role, self.tables)
        return [(v.code, v.message) for v in found]


def _surfaces(
    scope: str = "domain",
    granted: tuple[str, ...] = (),
    relationships: tuple[dict, ...] = (_TO_PRODUCT,),
) -> _Surfaces:
    """A role of ``sales`` alone, served every column of orders; ``products.name`` is granted to
    ``granted`` at ``scope``, and no other column outside ``sales`` is granted to anyone."""
    own = (_ROLE,)
    tables = [
        _table(
            _ORDERS,
            "sales",
            "orders",
            [_column(c, visible_to=own) for c in ("id", "product_id", "data")],
        ),
        _table(
            _PRODUCTS,
            "catalog",
            "products",
            [_column("id"), _column("name", scope, granted), _column("price"), _column("depot_id")],
        ),
        _table(_DEPOTS, "catalog", "depots", [_column("id")]),
        _table(
            _LINES,
            "sales",
            "order_lines",
            [_column(c, visible_to=own) for c in ("order_id", "product_id")],
        ),
    ]
    role = {
        "id": _ROLE,
        "description": "",
        "domain_access": ["sales"],
        "capabilities": ["usage", "query_development"],
    }
    si = SchemaInput(
        tables=tables,
        relationships=list(relationships),
        column_types={
            t["id"]: [ColumnMetadata(c["column_name"], "integer", True) for c in t["columns"]]
            for t in tables
        },
        naming_rules=[],
        role=role,
        domains=[{"id": "sales"}, {"id": "catalog"}],
    )
    ctx = build_context(si)
    return _Surfaces(
        schema=generate_schema(si),
        ctx=ctx,
        gov=build_governance_context(
            _ROLE,
            RLSContext(rules={}, domain_rules={}, action_rules={}),
            {},
            ctx,
            tables,
            role,
        ),
        role=role,
        tables=tables,
        graph=CypherLabelMap.from_schema(ctx, role["domain_access"], all_tables=tables),
    )


_JOIN = "SELECT o.id FROM sales.orders o JOIN catalog.products p ON o.product_id = p.id"
_HOP = "MATCH (o:Orders)-[]->(p:Products) RETURN o.id"
_SAID = "Role 'seller' is served no column of {}, so no relationship to it can be followed"
_PRODUCT_SAID = _SAID.format("'catalog.products'")

_UNSERVED = pytest.mark.parametrize(
    ("scope", "granted"),
    [("domain", ()), ("domain", (_ROLE,)), ("public", ("shipper",))],
    ids=["no grant", "granted at scope domain", "public, granted to another role"],
)


def _v002(violations: list[tuple[str, str]]) -> list[str]:
    return [message for code, message in violations if code == "V002"]


# --- SQL ------------------------------------------------------------------------------------------


@_UNSERVED
@pytest.mark.parametrize(
    "statement",
    [
        _JOIN,
        "SELECT o.id FROM catalog.products p JOIN sales.orders o ON p.id = o.product_id",
        "SELECT o.id FROM sales.orders o WHERE EXISTS "
        "(SELECT 1 FROM catalog.products p WHERE p.id = o.product_id)",
        "WITH p AS (SELECT id AS k FROM catalog.products) "
        "SELECT o.id FROM sales.orders o JOIN p ON p.k = o.product_id",
    ],
)
def test_a_join_to_a_table_the_role_is_served_no_column_of_says_so(scope, granted, statement):
    assert _v002(_surfaces(scope, granted).sql(statement)) == [f"Invalid JOIN: {_PRODUCT_SAID}"]


def test_a_join_to_a_table_that_publishes_a_column_to_the_role_is_allowed():
    served = _surfaces("public", (_ROLE,))
    assert served.sql(_JOIN) == []
    assert served.sql(_JOIN.replace("o.id FROM", "p.name FROM")) == []
    refused = served.sql(_JOIN.replace("o.id FROM", "p.price FROM"))
    assert [code for code, _ in refused] == ["V003"]


@pytest.mark.parametrize(
    "condition", ["o.product_id = p.depot_id", "o.id = p.id", "o.product_id > p.id"]
)
def test_a_join_along_no_registered_relationship_is_refused_as_before(condition):
    (said,) = _v002(_surfaces().sql(_JOIN.replace("o.product_id = p.id", condition)))
    assert "served no column" not in said


def test_a_table_no_relationship_reaches_is_not_said_to_be_unserved():
    surfaces = _surfaces(
        relationships=(
            _TO_PRODUCT,
            _relationship("products-to-depots", _PRODUCTS, "depot_id", _DEPOTS, "id"),
        )
    )
    said = _v002(
        surfaces.sql(
            "SELECT o.id FROM sales.orders o JOIN catalog.products p ON o.product_id = p.id "
            "JOIN catalog.depots d ON p.depot_id = d.id"
        )
    )
    assert f"Invalid JOIN: {_PRODUCT_SAID}" in said
    assert not any("depots" in message for message in said), said


def test_a_relationship_hiding_its_target_is_refused_as_an_unregistered_one():
    """REQ-1132: the opt-out suppresses the target, so nothing is said of the relationship."""
    hidden = _surfaces(relationships=({**_TO_PRODUCT, "hide_target_meta": True},))
    none = _surfaces(relationships=())
    assert hidden.sql(_JOIN) == none.sql(_JOIN)
    assert "no approved relationship exists" in _v002(hidden.sql(_JOIN))[0]


def test_the_source_of_a_relationship_into_a_served_table_is_a_far_end_too():
    """REQ-1132: a neighbour is one in either direction, and only a target is ever hidden."""
    surfaces = _surfaces(
        relationships=(
            _relationship(
                "products-to-orders", _PRODUCTS, "id", _ORDERS, "product_id", hide_target_meta=True
            ),
        )
    )
    assert _v002(surfaces.sql(_JOIN)) == [f"Invalid JOIN: {_PRODUCT_SAID}"]


def test_a_composite_key_is_one_relationship_to_the_far_table():
    surfaces = _surfaces(
        relationships=(_relationship("both", _ORDERS, "id,product_id", _PRODUCTS, "depot_id,id"),)
    )
    said = _v002(surfaces.sql(f"{_JOIN} AND o.id = p.depot_id"))
    assert said == [f"Invalid JOIN: {_PRODUCT_SAID}"]


def test_a_json_key_side_is_a_relationship_to_the_far_table():
    surfaces = _surfaces(
        relationships=({**_TO_PRODUCT, "source_column": "data", "source_json_key": "product"},)
    )
    said = _v002(
        surfaces.sql(
            "SELECT o.id FROM sales.orders o JOIN catalog.products p ON JSON_EXTRACT_SCALAR(o.data, '$.product') = p.id"
        )
    )
    assert said == [f"Invalid JOIN: {_PRODUCT_SAID}"]


_THROUGH_LINES = _relationship(
    "orders-to-products",
    _ORDERS,
    "id",
    _PRODUCTS,
    "id",
    via_table_id=_LINES,
    via_source_column="order_id",
    via_target_column="product_id",
    via_label_source="table",
)


def test_the_join_from_a_junction_to_the_far_table_says_so():
    surfaces = _surfaces(relationships=(_THROUGH_LINES,))
    said = _v002(
        surfaces.sql(
            "SELECT l.order_id FROM sales.order_lines l "
            "JOIN catalog.products p ON l.product_id = p.id"
        )
    )
    assert said == [f"Invalid JOIN: {_PRODUCT_SAID}"]


# --- Cypher ---------------------------------------------------------------------------------------


@_UNSERVED
@pytest.mark.parametrize(
    "statement",
    [
        _HOP,
        "MATCH (o:Orders)-[:IS_PRODUCT]->(p:Products) RETURN p.name",
        "MATCH (o:Orders)-[:IS_PRODUCT]->(p) RETURN o.id",
        "MATCH (o:Orders)-[]->(p:Catalog:Products) RETURN o.id",
        "MATCH (p:Products)<-[]-(o:Orders) RETURN o.id",
        "MATCH (o:Orders) WHERE EXISTS { (o)-[]->(p:Products) } RETURN o.id",
        "MATCH (o:Orders) RETURN [(o)-[:IS_PRODUCT]->(p:Products) | p.id] AS ids",
    ],
)
def test_a_hop_to_a_node_the_role_is_served_no_column_of_is_left_out(scope, granted, statement):
    """REQ-2426 (amended 2026-12-20, EVERY RELATIONSHIP IS OPTIONAL, NO ATTRIBUTE): the hop is
    left out for the role, matching nothing, and the statement runs over the rest; it was refused
    here before the amendment (tests/unit/test_relationship_left_out.py holds what it reads as)."""
    assert _surfaces(scope, granted).cypher(statement) == []


def test_a_node_alone_names_its_unserved_table_and_a_hop_beside_it_is_left_out():
    """A pattern naming the unserved table with no hop to it is no traversal and stays refused,
    naming that table alone; the hop to another unserved table beside it is left out (REQ-2426,
    amended 2026-12-20)."""
    surfaces = _surfaces(
        relationships=(
            _TO_PRODUCT,
            _relationship("lines-to-products", _LINES, "product_id", _PRODUCTS, "id"),
            _relationship("orders-to-depots", _ORDERS, "id", _DEPOTS, "id"),
        )
    )
    with pytest.raises(UnservedHopRefused) as raised:
        surfaces.cypher("MATCH (p:Products)<-[]-(l:OrderLines) MATCH (d:Depots) RETURN l.order_id")
    assert [v.message for v in raised.value.violations] == [_SAID.format("'Catalog:Depots'")]
    # An access denial, as SQL's V002 is; the left-out hop's table is named nowhere.
    assert isinstance(raised.value, GovernanceRefused)
    assert _DEPOTS in raised.value.table_ids and _PRODUCTS not in raised.value.table_ids
    # The near end written with no label: the hop is left out all the same.
    assert surfaces.cypher("MATCH (x)-[:IS_PRODUCT]->(p) RETURN x.id") == []


def test_a_hop_to_a_node_that_publishes_a_property_to_the_role_is_allowed():
    served = _surfaces("public", (_ROLE,))
    assert served.cypher(_HOP) == []
    assert served.cypher("MATCH (o:Orders)-[]->(p:Products) RETURN p.name") == []


def test_a_label_no_relationship_reaches_is_unknown_as_before():
    surfaces = _surfaces()
    with pytest.raises(CypherTranslateError, match="There is no label :Depots"):
        surfaces.cypher("MATCH (o:Orders)-[]->(d:Depots) RETURN o.id")
    hidden = _surfaces(relationships=({**_TO_PRODUCT, "hide_target_meta": True},))
    with pytest.raises(CypherTranslateError, match="There is no label :Products"):
        hidden.cypher(_HOP)


@pytest.mark.parametrize("relationship", [_TO_PRODUCT, _THROUGH_LINES])
@_UNSERVED
def test_the_graph_describes_no_node_whose_hop_is_always_refused(scope, granted, relationship):
    graph = _surfaces(scope, granted, (relationship,)).graph
    assert "Catalog:Products" not in {nm.label for nm in graph.nodes.values()}
    assert "Products" not in graph.nodes_by_table and "Catalog" not in graph.domains
    assert graph.relationships == {} and graph.aliases == {}
    for procedure in ("db.labels", "db.relationshipTypes"):
        listed = graph.schema_procedure(procedure)
        assert listed is not None and "product" not in " ".join(listed[1]).lower()


def test_the_graph_describes_a_far_node_that_serves_the_role_a_property():
    graph = _surfaces("public", (_ROLE,)).graph
    assert {nm.label: set(nm.properties) for nm in graph.nodes.values()}["Catalog:Products"] == {
        "name"
    }
    assert [r.rel_type for r in graph.relationships.values()] == ["IS_PRODUCT"]


def test_a_wildcard_hop_reaches_past_the_unserved_table():
    """A hop that names no far label is not refused for a table the graph never offered."""
    surfaces = _surfaces(
        relationships=(
            _TO_PRODUCT,
            _relationship("lines-to-orders", _LINES, "order_id", _ORDERS, "id"),
        )
    )
    assert surfaces.cypher("MATCH (l:OrderLines)-[]->(x) RETURN l.order_id") == []


# --- GraphQL --------------------------------------------------------------------------------------


@_UNSERVED
def test_graphql_has_no_field_for_a_table_the_role_is_served_no_column_of(scope, granted):
    surfaces = _surfaces(scope, granted)
    assert "Products" not in surfaces.schema.type_map
    (said,) = surfaces.graphql("{ orders { id product { name } } }")
    assert said.startswith("Cannot query field 'product' on type 'Orders'.")


def test_graphql_serves_the_published_column_of_the_far_table_and_no_other():
    surfaces = _surfaces("public", (_ROLE,))
    assert surfaces.graphql("{ orders { id product { name } } }") == []
    (said,) = surfaces.graphql("{ orders { product { price } } }")
    assert said.startswith("Cannot query field 'price' on type")
