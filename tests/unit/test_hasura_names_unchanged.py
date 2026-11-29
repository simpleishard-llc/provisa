# Copyright (c) 2026 Kenneth Stott
# Canary: dacbba71-fc02-4e59-8987-39e8640722dc
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An imported Hasura v2 app's GraphQL queries run unchanged (REQ-627, amended 2026-11-29).

The hasuramigration demo's Hasura export is converted, and the GraphQL schema built from what the
import wrote serves the app's surface as Hasura served it: each table's root field, its
``_by_pk`` and ``_aggregate`` fields and its custom root field under Hasura's names, its columns
and relationships as Hasura named them, no domain prefix. The column types and primary keys are
the ones the import's preview reads from the database, here taken from the demo's config.yaml.
The app's own queries (hasura/app-queries) validate and compile as they are.
"""

# Requirements: REQ-627, REQ-194

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from graphql import get_named_type, parse, validate

from provisa.compiler import naming
from provisa.compiler.context import build_context
from provisa.compiler.introspect import ColumnMetadata
from provisa.compiler.schema_gen import SchemaInput, generate_schema
from provisa.compiler.sql_gen import compile_query
from provisa.hasura_v2.mapper import convert_metadata
from provisa.hasura_v2.parser import parse_metadata_dir
from provisa.import_shared.warnings import WarningCollector

DEMO = Path(__file__).resolve().parents[2] / "demo" / "named" / "hasuramigration"
APP_QUERIES = sorted((DEMO / "hasura" / "app-queries").glob("*.graphql"))
SUPPORT = {"id": "support", "capabilities": [], "domain_access": ["*"]}


def _database_columns() -> dict[str, dict[str, dict]]:
    """Each store table's columns as the database has them (type, primary key)."""
    raw = yaml.safe_load((DEMO / "config.yaml").read_text())
    return {
        t["table"]: {c["name"]: c for c in t["columns"]}
        for t in raw["tables"]
        if t["source_id"] == "outfitters"
    }


@pytest.fixture(scope="module")
def imported():
    collector = WarningCollector()
    metadata = parse_metadata_dir(DEMO / "hasura" / "metadata", collector)
    return convert_metadata(
        metadata, collector, domain_map={"public": "store"}, source_overrides={"outfitters": {}}
    )


def _schema_input(config, role: dict) -> SchemaInput:
    database = _database_columns()
    conventions = {s.id: s.gql_naming_convention for s in config.sources}
    store = [t for t in config.tables if t.source_id == "outfitters"]
    tables, column_types, ids = [], {}, {}
    for i, t in enumerate(store, start=1):
        columns = database[t.table_name]
        ids[t.alias or t.table_name] = i
        tables.append(
            {
                "id": i,
                "source_id": t.source_id,
                "source_gql_naming_convention": conventions[t.source_id],
                "domain_id": t.domain_id,
                "schema_name": t.schema_name,
                "table_name": t.table_name,
                "alias": t.alias,
                "enable_aggregates": t.enable_aggregates,
                "columns": [
                    {
                        "column_name": c.name,
                        "visible_to": c.visible_to,
                        "is_primary_key": bool(columns[c.name].get("is_primary_key")),
                        **({"alias": c.alias} if c.alias else {}),
                    }
                    for c in t.columns
                ],
                "write_ops": [],
                "write_returns_rows": False,
                "write_refused_forms": [],
            }
        )
        column_types[i] = [
            ColumnMetadata(
                column_name=c.name, data_type=columns[c.name]["data_type"], is_nullable=True
            )
            for c in t.columns
        ]
    relationships = [
        {
            "id": n,
            "source_table_id": ids[r.source_table_id],
            "target_table_id": ids[r.target_table_id],
            "source_column": r.source_column,
            "target_column": r.target_column,
            "cardinality": r.cardinality.value,
            "graphql_alias": r.graphql_alias,
        }
        for n, r in enumerate(config.relationships, start=1)
        if r.source_table_id in ids and r.target_table_id in ids
    ]
    naming.configure(gql="apollo_graphql", sql="snake")
    return SchemaInput(
        tables=tables,
        relationships=relationships,
        column_types=column_types,
        naming_rules=[],
        role=role,
        domains=[{"id": d.id, "description": ""} for d in config.domains],
        domain_prefix=config.naming.domain_prefix,
        source_types={"outfitters": "postgresql"},
    )


def _fields(schema, root: str) -> set[str]:
    return set(get_named_type(schema.query_type.fields[root].type).fields)


def test_the_import_serves_hasuras_root_fields_without_a_domain_prefix(imported):
    assert imported.naming.domain_prefix is False
    schema = generate_schema(_schema_input(imported, SUPPORT))
    roots = set(schema.query_type.fields)
    assert {"orders", "orders_by_pk", "orders_aggregate"} <= roots
    assert {"customers", "customers_by_pk", "order_items", "order_items_by_pk"} <= roots
    # products' custom root fields: select and select_aggregate as Hasura set them.
    assert {"catalog", "catalog_aggregate"} <= roots
    assert not [r for r in roots if "__" in r and r != "__typename"]


def test_columns_and_relationships_keep_hasuras_names(imported):
    schema = generate_schema(_schema_input(imported, SUPPORT))
    assert {"id", "status", "total_cents", "placed_at", "customer", "items"} <= _fields(
        schema, "orders"
    )
    assert {"givenName", "familyName", "email", "orders"} <= _fields(schema, "customers")
    assert {"quantity", "unit_price_cents", "product", "order"} <= _fields(schema, "order_items")
    assert {"name", "sku", "price_cents"} <= _fields(schema, "catalog")


@pytest.mark.parametrize(
    "path", [p for p in APP_QUERIES if p.stem != "my-profile"], ids=lambda p: p.stem
)
def test_the_apps_own_queries_validate_and_compile_unchanged(imported, path):
    # my-profile reads the full_name computed field, which the import lists to redo by hand.
    si = _schema_input(imported, SUPPORT)
    doc = parse(path.read_text())
    assert validate(generate_schema(si), doc) == []
    assert compile_query(doc, build_context(si), {"id": 5})


def test_the_demo_runs_the_apps_support_order_query_as_it_is():
    """The demo's support query is the app's SupportOrder, operation for operation."""
    from graphql import print_ast

    app = parse((DEMO / "hasura" / "app-queries" / "support-order.graphql").read_text())
    shipped = [
        parse(p.read_text())
        for p in sorted((DEMO / "queries").glob("*.graphql"))
        if "SupportOrder" in p.read_text()
    ]
    assert [print_ast(d) for d in shipped] == [print_ast(app)]


# --- a domain-prefixed deployment (REQ-194, amended 2026-11-29) --------------------------------


def _table(i: int, domain: str, table: str, *, hasura: bool, schema: str = "public", **extra):
    return {
        "id": i,
        "source_id": "store" if hasura else "warehouse",
        "source_gql_naming_convention": "hasura_graphql" if hasura else None,
        "domain_id": domain,
        "schema_name": schema,
        "table_name": table,
        "enable_aggregates": True,
        "columns": [
            {"column_name": "id", "visible_to": ["support"], "is_primary_key": True},
            {"column_name": "name", "visible_to": ["support"]},
        ],
        "write_ops": [],
        "write_returns_rows": False,
        "write_refused_forms": [],
        **extra,
    }


def _prefixed(tables: list[dict]) -> SchemaInput:
    naming.configure(gql="apollo_graphql", sql="snake")
    return SchemaInput(
        tables=tables,
        relationships=[],
        column_types={
            t["id"]: [
                ColumnMetadata(column_name="id", data_type="integer", is_nullable=False),
                ColumnMetadata(column_name="name", data_type="text", is_nullable=True),
            ]
            for t in tables
        },
        naming_rules=[],
        role=SUPPORT,
        domains=[{"id": d, "description": ""} for d in sorted({t["domain_id"] for t in tables})],
        domain_prefix=True,
        source_types={"store": "postgresql", "warehouse": "postgresql"},
    )


PREFIXED = [
    _table(1, "store", "orders", hasura=True),
    _table(
        2,
        "store",
        "products",
        hasura=True,
        alias="catalog",
        root_fields={"select_by_pk": "catalog_item", "select_aggregate": "catalog_aggregate"},
    ),
    _table(3, "store", "items", hasura=True, schema="inventory"),
    _table(4, "finance", "ledger", hasura=False),
]


def test_a_prefixed_deployment_serves_hasura_preset_tables_unprefixed():
    roots = set(generate_schema(_prefixed(PREFIXED)).query_type.fields)
    # A Hasura-preset table: its root fields as Hasura names them, no domain prefix.
    assert {"orders", "orders_by_pk", "orders_aggregate"} <= roots
    # Its custom root fields under their exact names.
    assert {"catalog", "catalog_item", "catalog_aggregate"} <= roots
    assert "catalog_by_pk" not in roots
    # A table outside public is named <schema>_<table>, as Hasura names it.
    assert {"inventory_items", "inventory_items_by_pk"} <= roots
    # Every other table keeps the deployment's prefix.
    assert "f__ledger" in roots and "ledger" not in roots
    assert not [r for r in roots if r.startswith("store__")]


def test_the_hasura_names_compile_and_resolve_to_their_tables():
    si = _prefixed(PREFIXED)
    ctx = build_context(si)
    for query in (
        "{ catalog_item(id: 1) { id name } }",
        "{ catalog_aggregate { aggregate { count } } }",
        "{ inventory_items { id } }",
        "{ f__ledger { id } }",
    ):
        doc = parse(query)
        assert validate(generate_schema(si), doc) == [], query
        assert compile_query(doc, ctx, {}), query


def test_cypher_and_sql_names_follow_the_graphql_names():
    from provisa.compiler.names_table import context_names

    names = context_names(build_context(_prefixed(PREFIXED)))
    assert names.table_row(3, "sql").name == "inventory_items"
    assert names.table_row(3, "cypher_label").name == "InventoryItems"
    assert names.table_row(1, "sql").name == "orders"
    assert names.table_row(4, "graphql_field").name == "f__ledger"


def test_a_clash_of_unprefixed_hasura_names_is_refused_by_name():
    si = _prefixed(
        [_table(1, "store", "orders", hasura=True), _table(2, "archive", "orders", hasura=True)]
    )
    with pytest.raises(
        ValueError, match="archive.orders and store.orders|store.orders and archive.orders"
    ):
        generate_schema(si)
