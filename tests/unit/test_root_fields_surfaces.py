# Copyright (c) 2026 Kenneth Stott
# Canary: 36db1777-c342-4dd9-8557-f5e0a8c1e0a0
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-627, REQ-194: a table's root_fields reach every surface, and a served-name clash is refused.

gRPC and REST synthesize aggregate GraphQL text; each must query the root field the schema serves,
a Hasura-preset table's custom select_aggregate included. Two tables served under one GraphQL name
(domain_prefix off, one table name in two domains) are refused at the build by name, never one
silently replacing the other in the schema or the compilation context.
"""

# Requirements: REQ-627, REQ-194

from __future__ import annotations

import pytest
from graphql import parse, validate

from provisa.api._query_helpers import NO_VARIABLES
from provisa.api.rest.generator import _build_aggregate_graphql_query
from provisa.compiler import naming
from provisa.compiler.context import build_context
from provisa.compiler.introspect import ColumnMetadata
from provisa.compiler.schema_gen import SchemaInput, generate_schema
from provisa.grpc.query_ir import grpc_table_to_aggregate_graphql_text

SUPPORT = {"id": "support", "capabilities": [], "domain_access": ["*"]}


def _table(i: int, domain: str, table: str, *, hasura: bool, **extra) -> dict:
    return {
        "id": i,
        "source_id": "store" if hasura else "warehouse",
        "source_gql_naming_convention": "hasura_graphql" if hasura else None,
        "domain_id": domain,
        "schema_name": "public",
        "table_name": table,
        "enable_aggregates": True,
        "columns": [
            {"column_name": "id", "visible_to": ["support"], "is_primary_key": True},
            {"column_name": "amount", "visible_to": ["support"]},
        ],
        "write_ops": [],
        "write_returns_rows": False,
        "write_refused_forms": [],
        **extra,
    }


def _schema_input(tables: list[dict], *, domain_prefix: bool) -> SchemaInput:
    naming.configure(gql="apollo_graphql", sql="snake")
    return SchemaInput(
        tables=tables,
        relationships=[],
        column_types={
            t["id"]: [
                ColumnMetadata(column_name="id", data_type="integer", is_nullable=False),
                ColumnMetadata(column_name="amount", data_type="integer", is_nullable=True),
            ]
            for t in tables
        },
        naming_rules=[],
        role=SUPPORT,
        domains=[{"id": d, "description": ""} for d in sorted({t["domain_id"] for t in tables})],
        domain_prefix=domain_prefix,
        source_types={"store": "postgresql", "warehouse": "postgresql"},
    )


CUSTOM = _schema_input(
    [
        _table(
            1,
            "store",
            "products",
            hasura=True,
            alias="catalog",
            root_fields={"select_by_pk": "catalog_item", "select_aggregate": "catalog_stats"},
        ),
        _table(2, "finance", "ledger", hasura=False),
    ],
    domain_prefix=True,
)


def test_grpc_aggregate_text_queries_the_custom_select_aggregate():
    ctx = build_context(CUSTOM)
    text = grpc_table_to_aggregate_graphql_text(ctx, ctx.tables["catalog"].type_name, ["count"])
    assert text is not None
    assert text.startswith("{ catalog_stats {"), text
    assert validate(generate_schema(CUSTOM), parse(text)) == [], text


def test_grpc_aggregate_text_of_a_table_without_root_fields_is_unchanged():
    ctx = build_context(CUSTOM)
    text = grpc_table_to_aggregate_graphql_text(ctx, ctx.tables["f__ledger"].type_name, ["count"])
    assert text is not None
    assert text.startswith("{ f__ledgerAggregate {"), text
    assert validate(generate_schema(CUSTOM), parse(text)) == [], text


def test_rest_aggregate_query_targets_the_custom_select_aggregate():
    schema = generate_schema(CUSTOM)
    text = _build_aggregate_graphql_query(schema, "catalog", ["count"], NO_VARIABLES, None)
    assert "catalog_stats" in text and "catalog_aggregate" not in text, text
    assert validate(schema, parse(text)) == [], text


def test_rest_aggregate_query_of_a_table_without_root_fields_is_unchanged():
    schema = generate_schema(CUSTOM)
    text = _build_aggregate_graphql_query(schema, "f__ledger", ["count"], NO_VARIABLES, None)
    assert "f__ledgerAggregate" in text, text
    assert validate(schema, parse(text)) == [], text


UNPREFIXED_CLASH = _schema_input(
    [_table(1, "sales", "orders", hasura=False), _table(2, "archive", "orders", hasura=False)],
    domain_prefix=False,
)
CLASH = "sales.orders and archive.orders|archive.orders and sales.orders"


def test_unprefixed_tables_of_one_name_in_two_domains_are_refused_by_name():
    with pytest.raises(ValueError, match=CLASH):
        generate_schema(UNPREFIXED_CLASH)


def test_the_compilation_context_refuses_the_same_clash():
    with pytest.raises(ValueError, match=CLASH):
        build_context(UNPREFIXED_CLASH)


def test_prefixed_tables_of_one_name_in_two_domains_both_serve():
    si = _schema_input(
        [_table(1, "sales", "orders", hasura=False), _table(2, "archive", "orders", hasura=False)],
        domain_prefix=True,
    )
    roots = set(generate_schema(si).query_type.fields)
    # Each domain's prefix tells the two apart (a domain's prefix is its GraphQL alias).
    assert len({r for r in roots if r.endswith("__orders")}) == 2, roots


# --- the table form's root_fields setting, judged on save (REQ-627) ---------------------------


def _refusal(root_fields: dict[str, str], table_id: int | None):
    from provisa.api.admin._table_settings import root_fields_refusal
    from provisa.compiler.names_table import context_names

    return root_fields_refusal(root_fields, table_id, context_names(build_context(CUSTOM)))


def test_root_fields_that_are_graphql_names_and_free_are_saved():
    assert (
        _refusal({"select_by_pk": "catalog_one", "select_aggregate": "catalog_totals"}, 1) is None
    )


def test_a_table_keeps_its_own_root_field_names():
    assert (
        _refusal({"select_by_pk": "catalog_item", "select_aggregate": "catalog_stats"}, 1) is None
    )


@pytest.mark.parametrize("name", ["1catalog", "catalog-item", "__catalog", "", "catalog item"])
def test_a_root_field_that_is_not_a_graphql_name_is_refused(name):
    refusal = _refusal({"select_by_pk": name}, 1)
    assert refusal is not None and refusal.code == "schema.root_field_invalid"
    assert repr(name) in refusal.message


def test_one_name_for_both_root_fields_is_refused():
    refusal = _refusal({"select_by_pk": "catalog_x", "select_aggregate": "catalog_x"}, 1)
    assert refusal is not None and refusal.code == "schema.root_field_taken"
    assert "'catalog_x'" in refusal.message


def test_a_root_field_another_table_is_served_under_is_refused_by_name():
    refusal = _refusal({"select_aggregate": "f__ledger"}, 1)
    assert refusal is not None and refusal.code == "schema.root_field_taken"
    assert "'f__ledger'" in refusal.message and "ledger" in refusal.params["table"]


def test_a_root_field_the_table_serves_on_another_surface_is_refused():
    # catalog_item is this table's by_pk field: its aggregate may not take it.
    refusal = _refusal({"select_aggregate": "catalog_item"}, 1)
    assert refusal is not None and refusal.code == "schema.root_field_taken"
