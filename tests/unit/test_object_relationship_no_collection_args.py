# Copyright (c) 2026 Kenneth Stott
# Canary: 780777f3-1581-46dc-b038-ede5af2e76f1
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-451: a GraphQL object relationship (many-to-one, one-to-one) exposes no collection
arguments -- no limit, offset, where, order_by or distinct_on -- as Hasura v2 object relationships
do not, and a query passing one is rejected by validation. An array relationship (one-to-many)
keeps them, so the absence is the cardinality's, not the schema's."""

# Requirements: REQ-451

from __future__ import annotations

import pytest
from graphql import parse, validate

from provisa.compiler import naming as _naming
from provisa.compiler.introspect import ColumnMetadata
from provisa.compiler.schema_gen import SchemaInput, generate_schema

COLLECTION_ARGS = {"limit", "offset", "where", "order_by", "distinct_on"}


def _col(name: str, data_type: str = "integer") -> ColumnMetadata:
    return ColumnMetadata(column_name=name, data_type=data_type, is_nullable=True)


def _table(table_id: int, name: str, columns: list[str]) -> dict:
    return {
        "id": table_id,
        "source_id": "sales-pg",
        "domain_id": "sales",
        "schema_name": "public",
        "table_name": name,
        "columns": [{"column_name": c, "visible_to": ["admin"]} for c in columns],
        "write_ops": [],
        "write_returns_rows": True,
        "write_refused_forms": [],
    }


def _schema(cardinality: str):
    _naming.configure(gql="snake")
    rel = {
        "id": "orders-customer",
        "source_table_id": 1,
        "target_table_id": 2,
        "source_column": "customer_id",
        "target_column": "id",
        "cardinality": cardinality,
    }
    return generate_schema(
        SchemaInput(
            tables=[
                _table(1, "orders", ["id", "customer_id"]),
                _table(2, "customers", ["id", "name"]),
            ],
            relationships=[rel],
            column_types={
                1: [_col("id"), _col("customer_id")],
                2: [_col("id"), _col("name", "varchar(100)")],
            },
            naming_rules=[],
            role={"id": "admin", "capabilities": [], "domain_access": ["*"]},
            domains=[{"id": "sales", "description": "Sales"}],
        )
    )


def _relationship_field(schema) -> tuple[str, object]:
    """The navigational field on Orders: the one whose type reaches Customers."""
    fields = schema.type_map["Orders"].fields
    found = [(n, f) for n, f in fields.items() if "Customers" in str(f.type)]
    assert len(found) == 1, sorted(fields)
    return found[0]


@pytest.mark.parametrize("cardinality", ["many-to-one", "one-to-one"])
def test_object_relationship_exposes_no_collection_arguments(cardinality):
    schema = _schema(cardinality)
    _name, field = _relationship_field(schema)
    assert not COLLECTION_ARGS & set(field.args), sorted(field.args)


@pytest.mark.parametrize("cardinality", ["many-to-one", "one-to-one"])
@pytest.mark.parametrize("argument", ["limit: 1", "offset: 1", "where: {}", "order_by: {}"])
def test_object_relationship_rejects_a_collection_argument(cardinality, argument):
    schema = _schema(cardinality)
    name, _field = _relationship_field(schema)
    plain = validate(schema, parse(f"{{ orders {{ id {name} {{ id }} }} }}"))
    assert plain == [], plain
    errors = validate(schema, parse(f"{{ orders {{ id {name}({argument}) {{ id }} }} }}"))
    assert errors, f"{name}({argument}) validated on a {cardinality} relationship"
    assert any("Unknown argument" in e.message for e in errors), [e.message for e in errors]


def test_array_relationship_keeps_its_collection_arguments():
    # The contrast: one-to-many is a collection, so it is paged, filtered and ordered.
    _name, field = _relationship_field(_schema("one-to-many"))
    assert {"limit", "offset", "where", "order_by"} <= set(field.args), sorted(field.args)
