# Copyright (c) 2026 Kenneth Stott
# Canary: 1f7c4e2a-9d3b-4a68-b5e1-0c8f6d2a7b93
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A statement's result columns are derived from registered metadata alone (REQ-589, amended
2026-10-01): registered columns keep the registry's own type, computed expressions are typed by
annotation, and a column that cannot be typed is an error naming it."""

# Requirements: REQ-589

from __future__ import annotations

from types import SimpleNamespace

import pytest

from provisa.compiler.introspect import ColumnMetadata
from provisa.compiler.result_shape import UnderivableColumn, table_columns
from tests.sql_text import derive_result_shape

_COLUMNS = {
    1: [
        ColumnMetadata(column_name="order_id", data_type="integer", is_nullable=False),
        ColumnMetadata(column_name="amount", data_type="numeric(18,2)", is_nullable=True),
        ColumnMetadata(column_name="region", data_type="varchar", is_nullable=True),
        ColumnMetadata(
            column_name="placed", data_type="timestamp with time zone", is_nullable=True
        ),
        ColumnMetadata(column_name="blob", data_type="LowCardinality(Nonsense)", is_nullable=True),
    ],
    2: [
        ColumnMetadata(column_name="id", data_type="bigint", is_nullable=False),
        ColumnMetadata(column_name="name", data_type="text", is_nullable=True),
    ],
}
_TABLES = {"sales.orders": 1, "orders": 1, "sales.customers": 2, "customers": 2}
_CTX = SimpleNamespace(
    physical_to_sql={},
    virtual_columns={},
    columns_outside_relation=set(),
    tables={},
    nested_columns={},
)


def _shape(sql: str, ctx=_CTX):
    return derive_result_shape(sql, _TABLES, ctx, _COLUMNS)


def test_registered_columns_keep_the_registrys_own_type():
    assert _shape(
        "SELECT order_id, amount AS total, placed FROM sales.orders WHERE order_id = 7"
    ) == [
        ("order_id", "integer"),
        ("total", "numeric(18,2)"),
        ("placed", "timestamp with time zone"),
    ]


def test_a_star_expands_to_the_tables_registered_columns_in_order():
    assert [name for name, _ in _shape("SELECT * FROM orders")] == [
        "order_id",
        "amount",
        "region",
        "placed",
        "blob",
    ]


def test_a_column_with_an_unparsable_registered_type_still_describes_by_that_type():
    assert _shape("SELECT blob FROM sales.orders") == [("blob", "LowCardinality(Nonsense)")]


def test_aggregates_and_expressions_are_typed_without_a_source():
    assert _shape(
        "SELECT count(*), max(order_id) AS top, region || '-x' AS tag, order_id + 1, "
        "CAST(amount AS TEXT), CASE WHEN order_id > 1 THEN 'a' ELSE 'b' END FROM sales.orders"
    ) == [
        ("count", "BIGINT"),
        ("top", "INT"),
        ("tag", "VARCHAR"),
        ("?column?", "INT"),
        ("amount", "TEXT"),
        ("case", "VARCHAR"),
    ]


def test_joined_tables_resolve_each_column_to_its_own_table():
    assert _shape(
        "SELECT o.order_id, c.name, c.id FROM sales.orders AS o JOIN customers AS c ON c.id = o.order_id"
    ) == [("order_id", "integer"), ("name", "text"), ("id", "bigint")]


def test_a_cte_and_a_subquery_carry_types_through():
    assert _shape(
        "WITH w AS (SELECT region, count(*) AS n FROM orders GROUP BY region) SELECT * FROM w"
    ) == [("region", "VARCHAR"), ("n", "BIGINT")]
    assert _shape("SELECT x.order_id FROM (SELECT order_id FROM orders) AS x") == [
        ("order_id", "INT")
    ]


def test_a_column_named_around_its_statement_keeps_the_type_the_statement_gives_it():
    """REQ-2131: a stored view's build names its columns around the definition as written."""
    from sqlglot import exp, parse_one

    from provisa.mv.item_names import built_by_name, stored_names

    body = (
        "SELECT (order_id)::text, amount, amount::numeric(9,1) AS cut, amount + 1 AS more, placed"
        " FROM sales.orders WHERE order_id = 7"
    )
    columns = ["order_id", "amount", "region", "placed", "blob"]
    built = built_by_name(
        parse_one(body, read="postgres"),
        stored_names(parse_one(body, read="postgres"), {}, lambda _table: columns),
        {},
    )
    assert built is not None and built.find(exp.CTE)
    named = body.replace("::text,", "::text AS order_id,")
    around, plain = _shape(built.sql(dialect="postgres")), _shape(named)
    assert around == plain
    assert [type(t) for _, t in around] == [type(t) for _, t in plain]


def test_a_union_takes_its_shape_from_its_first_branch():
    assert _shape("SELECT order_id FROM orders UNION ALL SELECT id FROM customers") == [
        ("order_id", "INT")
    ]


def test_an_untyped_null_or_parameter_is_text_as_postgres_resolves_it():
    assert _shape(
        "SELECT NULL AS masked, $1 AS given, $2::int FROM orders JOIN customers ON true"
    ) == [
        ("masked", "text"),
        ("given", "text"),
        ("int4", "INT"),
    ]


def test_an_underivable_column_is_an_error_naming_it():
    with pytest.raises(UnderivableColumn, match="'mystery'.*UNDECLARED_UDF"):
        _shape("SELECT undeclared_udf(order_id) AS mystery FROM sales.orders")


def test_an_expression_over_an_unparsable_type_is_an_error_not_a_guess():
    with pytest.raises(UnderivableColumn, match="'doubled'"):
        _shape("SELECT blob * 2 AS doubled FROM sales.orders")


def test_a_write_describes_no_columns_and_returning_describes_the_tables():
    assert _shape("DELETE FROM sales.orders WHERE order_id = 9") == []
    assert _shape(
        "UPDATE sales.orders SET region = 'x' WHERE order_id = 1 RETURNING order_id, region"
    ) == [
        ("order_id", "integer"),
        ("region", "varchar"),
    ]
    with pytest.raises(UnderivableColumn, match="RETURNING"):
        _shape("DELETE FROM sales.orders RETURNING order_id + 1")


def test_a_statement_that_is_not_a_query_cannot_be_described():
    with pytest.raises(UnderivableColumn, match="Command"):
        _shape("VACUUM orders")


def test_only_columns_the_role_can_see_are_described_under_their_exposed_names():
    ctx = SimpleNamespace(
        physical_to_sql={(1, "order_id"): "orderId", (1, "region"): "region"},
        virtual_columns={1: {"_source": "orders"}},
        columns_outside_relation=set(),
        tables={},
        nested_columns={},
    )
    assert table_columns(1, ctx, _COLUMNS) == {
        "orderId": "integer",
        "region": "varchar",
        "_source": "varchar",
    }
    assert _shape("SELECT * FROM sales.orders", ctx) == [
        ("orderId", "integer"),
        ("region", "varchar"),
        ("_source", "varchar"),
    ]


# --- a read's shape: each column on its own (REQ-1961) ----------------------------------------------


def test_a_read_keeps_the_registered_columns_beside_one_that_cannot_be_typed():
    """One untypable expression does not lose the typing of the registered columns beside it:
    in a read's shape it is ``Underived``, saying why, and the rest are as they would be."""
    from provisa.compiler.result_shape import RegisteredType, Underived

    sql = "SELECT order_id, date_trunc('day', placed) AS d, amount FROM sales.orders"
    with pytest.raises(UnderivableColumn, match="result column 'd'"):
        _shape(sql)  # a description of the result must be whole
    shape = derive_result_shape(sql, _TABLES, _CTX, _COLUMNS, each=True)
    assert [name for name, _ in shape] == ["order_id", "d", "amount"]
    assert shape[0] == ("order_id", "integer") and isinstance(shape[0][1], RegisteredType)
    assert isinstance(shape[1][1], Underived) and "cannot describe result column 'd'" in shape[1][1]
    assert shape[2] == ("amount", "numeric(18,2)") and isinstance(shape[2][1], RegisteredType)


def test_a_read_of_a_statement_every_column_of_which_is_typed_is_the_whole_description():
    sql = (
        "SELECT o.order_id, c.name FROM sales.orders AS o JOIN customers AS c ON c.id = o.order_id"
    )
    assert derive_result_shape(sql, _TABLES, _CTX, _COLUMNS, each=True) == _shape(sql)


def test_a_statement_that_cannot_be_described_at_all_still_raises_for_a_read():
    with pytest.raises(UnderivableColumn):
        derive_result_shape("SET search_path TO x", _TABLES, _CTX, _COLUMNS, each=True)


def test_a_registered_table_whose_columns_are_not_known_leaves_its_columns_underived():
    """A registered table the registry holds no column types for is no schema error: its columns
    are underived, and the columns of the tables beside it keep their types. The integration lane
    failed every Flight read of such a table with sqlglot's "Table _t1 must have at least one
    column" (main 15bd4bf1b)."""
    from provisa.compiler.result_shape import RegisteredType, Underived

    tables = {**_TABLES, "sales.lines": 3}
    sql = (
        "SELECT o.order_id, l.qty FROM sales.orders AS o JOIN sales.lines AS l ON l.id = o.order_id"
    )
    shape = derive_result_shape(sql, tables, _CTX, _COLUMNS, each=True)
    assert shape[0] == ("order_id", "integer") and isinstance(shape[0][1], RegisteredType)
    assert shape[1][0] == "qty" and isinstance(shape[1][1], Underived)
    with pytest.raises(UnderivableColumn):
        derive_result_shape(sql, tables, _CTX, _COLUMNS)


def test_a_star_over_a_governed_relation_describes_its_masked_column():
    """A masked column is part of the result (REQ-2270): ``SELECT *`` over the governed relation
    that serves it masked describes it beside the columns served as they are, in the relation's
    order. The Spark data source's e2e failed every read with "rows arrived with columns
    ['id','region','amount','email'], the table declares ['id','region','amount']" -- Flight SQL
    GetSchema dropped the masked column that DoGet returned (run 45192100927)."""
    sql = (
        "SELECT * FROM (SELECT orders.order_id AS order_id, orders.amount AS amount, "
        "REGEXP_REPLACE(orders.region, '^.', '*') AS region FROM sales.orders AS orders "
        "WHERE orders.order_id > 0) AS orders"
    )
    assert _shape(sql) == [
        ("order_id", "integer"),
        ("amount", "numeric(18,2)"),
        ("region", "TEXT"),
    ]


def test_a_star_over_a_governed_relation_describes_a_masked_column_by_its_declared_type():
    """A mask keeps its column's declared type (REQ-2131), so ``SELECT *`` over the governed
    relation describes each masked column -- a regex, a constant, a complete (NULL) and a truncate
    mask -- by the type the registry declares for it (REQ-2270). The Spark data source's e2e had
    Flight SQL GetSchema refuse "cannot all be typed before it runs" over a regex-masked column
    (run 45209467199)."""
    sql = (
        "SELECT * FROM (SELECT orders.order_id AS order_id, NULL AS amount, "
        "provisa_regex_replace(orders.region, '^[^@]+', '***', NULL) AS region, "
        "DATE_TRUNC('day', orders.placed) AS placed, '***' AS blob "
        "FROM sales.orders AS orders WHERE orders.order_id > 0) AS orders"
    )
    assert _shape(sql) == [
        ("order_id", "integer"),
        ("amount", "numeric(18,2)"),
        ("region", "varchar"),
        ("placed", "timestamp with time zone"),
        ("blob", "LowCardinality(Nonsense)"),
    ]


def test_a_computed_column_of_a_governed_relation_keeps_its_own_typing():
    """Only a mask takes its column's declared type: a value the relation computes otherwise is
    typed by annotation."""
    sql = (
        "SELECT * FROM (SELECT orders.order_id AS order_id, orders.order_id + 1 AS amount "
        "FROM sales.orders AS orders) AS orders"
    )
    assert _shape(sql) == [("order_id", "integer"), ("amount", "INT")]
