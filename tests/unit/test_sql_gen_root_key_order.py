# Copyright (c) 2026 Kenneth Stott
# Canary: 74c02e17-19ed-444b-9abd-6c2c45519812
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A GraphQL read whose rows can repeat a root is ordered by the root key (REQ-2399, amended
2026-12-10): the writer closes a root object when its key changes, so a root's rows must arrive
together. The root key is what the writer keys a root by, its selected root columns. A user order
comes first and the root key breaks its ties; a read whose rows never repeat a root keeps its
order as it was."""

# Requirements: REQ-2399

import pytest
from graphql import parse, validate

from provisa.compiler.sql_gen import compile_query
from tests.unit.test_sql_gen import _build_schema_and_ctx, _col

_CUSTOMERS_ORDERS = {
    "tables": [
        {
            "id": 1,
            "source_id": "sales-pg",
            "domain_id": "sales",
            "schema_name": "public",
            "table_name": "customers",
            "columns": [
                {"column_name": "id", "visible_to": ["admin"]},
                {"column_name": "name", "visible_to": ["admin"]},
            ],
            "write_ops": ["delete", "insert", "update"],
            "write_returns_rows": True,
            "write_refused_forms": [],
        },
        {
            "id": 2,
            "source_id": "sales-pg",
            "domain_id": "sales",
            "schema_name": "public",
            "table_name": "orders",
            "columns": [
                {"column_name": "id", "visible_to": ["admin"]},
                {"column_name": "customer_id", "visible_to": ["admin"]},
                {"column_name": "amount", "visible_to": ["admin"]},
            ],
            "write_ops": ["delete", "insert", "update"],
            "write_returns_rows": True,
            "write_refused_forms": [],
        },
    ],
    "relationships": [
        {
            "id": "cust-orders",
            "source_table_id": 1,
            "target_table_id": 2,
            "source_column": "id",
            "target_column": "customer_id",
            "cardinality": "one-to-many",
        },
    ],
    "column_types": {
        1: [_col("id", "integer"), _col("name")],
        2: [_col("id", "integer"), _col("customer_id", "integer"), _col("amount", "integer")],
    },
}

#: The customers of the default model.
_TARGET = 2


def _compile(
    text: str,
    *,
    flat: bool = False,
    row_ids: bool = True,
    model: dict | None = None,
    row_level: frozenset[int] = frozenset(),
) -> str:
    schema, ctx = _build_schema_and_ctx(**(model or {}))
    ctx.row_level_tables = row_level
    doc = parse(text)
    assert not validate(schema, doc)
    [compiled] = compile_query(doc, ctx, flat=flat, row_ids=row_ids)
    return compiled.sql


def test_a_flat_joined_to_many_is_ordered_by_the_root_key():
    sql = _compile(
        "{ customers { id name orders { amount } } }", flat=True, model=_CUSTOMERS_ORDERS
    )
    assert 'LEFT JOIN "public"."orders"' in sql
    assert sql.endswith('ORDER BY "t0"."id" ASC, "t0"."name" ASC')


def test_a_lateral_to_many_is_ordered_by_the_root_key():
    sql = _compile(
        "{ customers { id orders(limit: 2, offset: 1) { amount } } }",
        flat=True,
        model=_CUSTOMERS_ORDERS,
    )
    assert "LEFT JOIN LATERAL" in sql
    assert sql.endswith('ON TRUE ORDER BY "t0"."id" ASC')


def test_a_root_is_keyed_by_its_row_s_number_where_it_answers_objects():
    """REQ-2405: the number is of the root rows chosen, where a table replicated row by row is
    joined to them (REQ-1915); where the statement's rows are the answer it has none."""
    text = "{ orders(limit: 5) { id customer { name } } }"
    customers = frozenset({_TARGET})
    sql = _compile(text, row_level=customers)
    assert (
        'FROM (SELECT *, ROW_NUMBER() OVER () AS "__provisa_row_t0" FROM '
        '(SELECT * FROM "public"."orders" AS "t0" LIMIT 5) AS "t0") AS "t0"'
    ) in sql
    assert sql.endswith('ORDER BY "t0"."id" ASC, "t0"."__provisa_row_t0" ASC')
    assert "__provisa_row" not in _compile(text, row_level=customers, row_ids=False)


def test_a_user_order_comes_first_and_the_root_key_breaks_its_ties():
    sql = _compile(
        "{ customers(order_by: [{ name: desc }]) { id orders(limit: 2, offset: 1) { amount } } }",
        flat=True,
        model=_CUSTOMERS_ORDERS,
    )
    assert sql.endswith('ON TRUE ORDER BY "t0"."name" DESC, "t0"."id" ASC')


def test_a_user_order_on_the_root_key_is_not_repeated():
    sql = _compile(
        "{ customers(order_by: [{ id: desc }]) { id orders(limit: 2, offset: 1) { amount } } }",
        flat=True,
        model=_CUSTOMERS_ORDERS,
    )
    assert sql.endswith('ON TRUE ORDER BY "t0"."id" DESC')


def test_a_flat_joined_to_one_is_ordered_by_the_root_key():
    """A to-one joined flat fans out when its target repeats a key."""
    sql = _compile("{ orders { id amount customer { name } } }", flat=True)
    assert 'LEFT JOIN "public"."customers"' in sql
    assert sql.endswith('ORDER BY "t0"."id" ASC, "t0"."amount" ASC')


@pytest.mark.parametrize("args", ["", "(limit: 2, offset: 1)"])
def test_a_grouped_read_keeps_one_row_per_root_and_no_order(args):
    sql = _compile(f"{{ customers {{ id orders{args} {{ amount }} }} }}", model=_CUSTOMERS_ORDERS)
    assert "JSON_AGG" in sql
    assert "ORDER BY" not in sql
    assert "__provisa_row" not in sql


def test_a_read_with_no_relationship_keeps_no_order():
    assert "ORDER BY" not in _compile("{ orders { id amount } }")


_KEYED_CUSTOMERS_ORDERS = {
    **_CUSTOMERS_ORDERS,
    "tables": [
        {
            **_CUSTOMERS_ORDERS["tables"][0],
            "columns": [
                {"column_name": "id", "visible_to": ["admin"], "is_primary_key": True},
                {"column_name": "name", "visible_to": ["admin"]},
            ],
        },
        _CUSTOMERS_ORDERS["tables"][1],
    ],
}


def test_a_flat_join_with_no_root_column_is_ordered_by_the_primary_key():
    """A root selecting no scalar column beside its join is keyed by its primary key, unselected."""
    sql = _compile("{ customers { orders { amount } } }", flat=True, model=_KEYED_CUSTOMERS_ORDERS)
    assert 'LEFT JOIN "public"."orders"' in sql
    assert sql.endswith('ORDER BY "t0"."id" ASC')


def test_a_joined_read_with_no_root_column_is_ordered_by_its_row_s_number():
    sql = _compile("{ orders { customer { name } } }", row_level=frozenset({_TARGET}))
    assert 'LEFT JOIN "public"."customers"' in sql
    assert sql.endswith('ORDER BY "t0"."__provisa_row_t0" ASC')
