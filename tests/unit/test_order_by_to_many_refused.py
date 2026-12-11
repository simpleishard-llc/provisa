# Copyright (c) 2026 Kenneth Stott
# Canary: 8285eb8a-201f-44a2-8ff7-1a5910388598
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A GraphQL order_by may name a to-one relationship, one value per row, but not a to-many one:
a to-many relationship has many values per row and no alias in the statement, so its entry is
not in the order_by input type and validation refuses it by name (REQ-202)."""

# Requirements: REQ-202

from graphql import parse, validate

from provisa.compiler.sql_gen import compile_query
from tests.unit.test_sql_gen import _build_schema_and_ctx
from tests.unit.test_sql_gen_root_key_order import _CUSTOMERS_ORDERS


def test_order_by_a_to_many_relationship_is_refused_at_validation():
    schema, _ = _build_schema_and_ctx(**_CUSTOMERS_ORDERS)
    errors = validate(
        schema, parse("{ customers(order_by: [{ orders: { amount: desc } }]) { id } }")
    )
    assert [e.message for e in errors] == [
        "Field 'orders' is not defined by type 'CustomersOrderBy'."
    ]


def test_the_order_by_input_has_no_to_many_relationship():
    schema, _ = _build_schema_and_ctx(**_CUSTOMERS_ORDERS)
    fields = schema.type_map["CustomersOrderBy"].fields  # pyright: ignore[reportAttributeAccessIssue]
    assert set(fields) == {"id", "name"}


def test_order_by_a_to_one_relationship_still_compiles():
    schema, ctx = _build_schema_and_ctx()
    order_by = schema.type_map["OrdersOrderBy"].fields  # pyright: ignore[reportAttributeAccessIssue]
    [to_one] = [
        name
        for name in order_by
        if name not in {"id", "customerId", "amount", "region", "status", "createdAt"}
    ]
    doc = parse(f"{{ orders(order_by: [{{ {to_one}: {{ name: asc }} }}]) {{ id }} }}")
    assert not validate(schema, doc)
    [compiled] = compile_query(doc, ctx)
    assert "ORDER BY" in compiled.sql
