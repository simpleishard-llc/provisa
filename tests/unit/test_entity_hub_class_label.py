# Copyright (c) 2026 Kenneth Stott
# Canary: 3f6b8e2a-91c4-4d7e-b0a5-7c2e9d14f6a3
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An entity's hub and its term's ontology Class share a name (REQ-2281, REQ-2163): the entity is
declared on the term, so the hub ``entities.customer`` and the Class ``ontology.customer`` are two
tables called Customer. ``Entities:Customer`` is the hub on every graph surface: its node is read
from the hub's columns, never the Class's, and ``Ontology:Customer`` is the Class."""

# Requirements: REQ-2281, REQ-2163

from __future__ import annotations

import pytest

from provisa.compiler.ontology_classes import class_table_id, class_tables
from provisa.entities.served import (
    HUB,
    LINKS,
    VALUES,
    hub_table,
    link_table,
    relationships,
    values_table,
)
from tests.unit.test_ontology_classes import (
    CUSTOMER,
    CUSTOMERS,
    _GROUNDINGS,
    _REFS,
    _TERMS,
    _tables,
)

pytestmark = pytest.mark.unit

_ROLE = "analyst"
_DOMAINS = ["sales", "crm", "ontology", "entities"]

#: The customer entity, declared on the customer term, grounded in sales.customers' names.
_ENTITIES = [{"name": "customer", "term_id": CUSTOMER}]
#: Its hub, values and link views, registered (REQ-2281, amended 2026-12-01) under these ids.
_IDS = {(HUB, "customer"): 9101, (VALUES, "customer"): 9102, (LINKS, "sales"): 9201}
_HUB = _IDS[(HUB, "customer")]
_DECLARED = [
    {
        "entity": "customer",
        "table_id": CUSTOMERS,
        "table_name": "customers",
        "source_id": "pg",
        "schema_name": "public",
        "domain_id": "sales",
        "column_name": "name",
        "data_type": "varchar",
        "role": "name",
        "key_space": None,
        "owned": False,
    }
]


@pytest.fixture(params=[False, True], ids=["unprefixed", "domain_prefix"])
def label_map(request, monkeypatch):
    import provisa.api.app as appmod
    from provisa.api import app_loaders
    from provisa.api.role_surface import role_surface
    from provisa.compiler.introspect import ColumnMetadata
    from provisa.core import domain_policy
    from provisa.gql.label_map import CypherLabelMap

    monkeypatch.setattr(domain_policy, "single_domain", lambda: False)
    state = appmod.state
    for name in ("roles", "schemas", "contexts", "rls_contexts", "table_path_maps", "proto_files"):
        monkeypatch.setattr(state, name, {}, raising=False)
    monkeypatch.setattr(state, "graphql_remote_sources", {}, raising=False)
    monkeypatch.setattr(
        state, "source_types", {"pg": "postgresql", "__derived__": "postgresql"}, raising=False
    )
    monkeypatch.setattr(state, "source_catalogs", {"pg": "pg"}, raising=False)
    tables = _tables()
    from tests.unit._entity_view_rows import view_row

    entity_tables = [
        view_row(v, _IDS[(v.kind, v.key)], [_ROLE])
        for v in (hub_table("customer"), values_table("customer"), link_table("sales"))
    ]
    entity_rels = relationships(
        _ENTITIES,
        _DECLARED,
        registered=tables,
        naming_rules=[],
        ids=_IDS,
        tables={t["id"]: t for t in tables},
    )
    classes, refused = class_tables(tables, _GROUNDINGS, _TERMS, _REFS)
    assert refused == {}
    tables = [*tables, *entity_tables, *classes]
    for t in tables:
        t.update(write_ops=[], write_returns_rows=False, write_refused_forms=[])
        t["governance"] = "pre-approved"
    app_loaders._build_and_register_schemas(
        roles=[
            {
                "id": _ROLE,
                "description": "t",
                "capabilities": ["usage"],
                "domain_access": _DOMAINS,
            }
        ],
        tables=tables,
        relationships=entity_rels,
        col_types_converted={
            t["id"]: [
                ColumnMetadata(
                    column_name=c["column_name"], data_type=c["data_type"], is_nullable=True
                )
                for c in t["columns"]
            ]
            for t in tables
        },
        naming_rules=[],
        domains=[{"id": d} for d in _DOMAINS],
        domain_prefix=request.param,
        kafka_physical={},
        tracked_functions=[],
        tracked_webhooks=[],
        gql_object_cols={},
        rls_rules=[],
        metrics=[],
        withdrawn_tables=[],
        withdrawn_relationships=[],
    )
    ctx = role_surface(state, _ROLE).context
    return CypherLabelMap.from_schema(ctx, domain_access=_DOMAINS, all_tables=tables)


def _node_of(label_map, table_id: int):
    (nm,) = [nm for nm in label_map.nodes.values() if nm.table_id == table_id]
    return nm


def _resolved(label_map, *labels: str):
    from provisa.cypher.parser import parse_cypher
    from provisa.gql.translator import _Translator

    type_name = _Translator(parse_cypher("RETURN 1"), label_map, {})._resolve_node_type(
        list(labels)
    )[0]
    return label_map.nodes[type_name]


def test_the_hub_and_the_class_are_each_their_own_node(label_map):
    hub = _node_of(label_map, _HUB)
    klass = _node_of(label_map, class_table_id(CUSTOMER))
    assert hub.type_name != klass.type_name
    assert "hub_key" in hub.properties.values()


def test_entities_customer_is_the_hub(label_map):
    nm = _resolved(label_map, "Entities", "Customer")
    assert nm.table_id == _HUB
    assert nm.label == "Entities:Customer"


def test_ontology_customer_is_the_class(label_map):
    assert _resolved(label_map, "Ontology", "Customer").table_id == class_table_id(CUSTOMER)


@pytest.mark.parametrize("class_first", [False, True], ids=["hub_first", "class_first"])
def test_a_walk_to_the_hub_returns_the_hubs_columns(label_map, class_first):
    # REQ-2281: (c)-[:IS_CUSTOMER]->(h:Entities:Customer) RETURN h reads h from the hub, whose
    # columns its projection names -- never the Class's _source_table, which the hub's relation
    # does not have. The two share the table name customer, under two schemas (entities,
    # ontology), so whichever the map lists first, h's node is the one its relation is read from.
    from provisa.cypher.parser import parse_cypher
    from provisa.gql.graph_rewriter import apply_graph_rewrites
    from provisa.gql.translator import cypher_to_sql

    if class_first:
        label_map.nodes = dict(
            sorted(label_map.nodes.items(), key=lambda kv: kv[1].domain_label != "Ontology")
        )
    sql_ast, _, graph_vars = cypher_to_sql(
        parse_cypher(
            "MATCH (c:Sales:Customers)-[r:IS_CUSTOMER]->(h:Entities:Customer) RETURN c, r, h"
        ),
        label_map,
        {},
    )
    sql = apply_graph_rewrites(sql_ast, graph_vars, label_map).sql(dialect="duckdb")
    assert "_source_table" not in sql, sql
    assert "'Entities:Customer'" in sql, sql
    assert "'Ontology:Customer'" not in sql, sql


def test_the_link_table_serves_the_rung_on_graphql_and_cypher(label_map):
    # REQ-2281 (amended 2026-12-04, THE RUNG IS RECORDED): each link's rung and the key space it
    # resolved in are columns of its domain's link table: a GraphQL type's fields, and properties
    # of the Cypher relationship that walks through it.
    import provisa.api.app as appmod
    from provisa.api.role_surface import role_surface

    (walk,) = [r for k, r in label_map.relationships.items() if k.startswith("IS_CUSTOMER::")]
    assert walk.via is not None
    assert {"rung": "rung", "rungKeySpace": "rung_key_space"}.items() <= walk.via.attributes.items()
    schema = role_surface(appmod.state, _ROLE).schema
    (links,) = [t for name, t in schema.type_map.items() if name.endswith("SalesEntityLinks")]
    assert {"rung", "rungKeySpace"} <= set(links.fields)
