# Copyright (c) 2026 Kenneth Stott
# Canary: 9d3f6a21-7c4e-4b58-a0e2-5f1b8c7d2e94
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Table renames in the SQL pipeline are made on the syntax tree (REQ-913).

``make_semantic_sql``, ``rewrite_semantic_to_physical``, ``rewrite_semantic_to_catalog_physical``
and ``qualify_with_catalogs`` rename a table reference by the name it denotes, never by its text:
a CTE, a derived table's alias, a column of either, and a string literal spelled like a table keep
their names; an unquoted reference is the name PostgreSQL folds it to; a reference under another
catalog is another table.
"""

# Requirements: REQ-913, REQ-641

from __future__ import annotations

import sqlglot
import sqlglot.expressions as exp

from provisa.compiler.params import (
    extract_params_comment,
    params_of,
    render_with_params,
    with_params,
)
from provisa.compiler.sql_rewrite import make_semantic_sql
from tests.sql_text import (
    qualify_with_catalogs,
    rewrite_semantic_to_catalog_physical,
    rewrite_semantic_to_physical,
)
from provisa.compiler.sql_types import CompilationContext, TableMeta

_ORDERS = TableMeta(
    table_id=1,
    field_name="orders",
    type_name="Orders",
    source_id="pg",
    catalog_name="pg",
    schema_name="public",
    table_name="order_rows",
    domain_id="sales",
)
_CUSTOMERS = TableMeta(
    table_id=2,
    field_name="customers",
    type_name="Customers",
    source_id="pg",
    catalog_name="pg",
    schema_name="public",
    table_name="customer_rows",
    domain_id="sales",
)
_MIXED = TableMeta(
    table_id=3,
    field_name="mixed",
    type_name="Mixed",
    source_id="pg",
    catalog_name="pg",
    schema_name="Public",
    table_name="MixedRows",
    domain_id="sales",
)

_SEMANTIC = '"sales"."orders"'
_CATALOG_PHYSICAL = '"pg"."public"."order_rows"'


def _ctx() -> CompilationContext:
    ctx = CompilationContext()
    ctx.tables = {"orders": _ORDERS, "customers": _CUSTOMERS, "mixed": _MIXED}
    return ctx


def _tables(sql: str) -> list[str]:
    return [
        t.sql(dialect="postgres").split(" AS ")[0]
        for t in sqlglot.parse_one(sql, read="postgres").find_all(exp.Table)
    ]


def _semantic(sql: str) -> str:
    """``sql`` (a test's literal) through :func:`make_semantic_sql`, written as text."""
    return make_semantic_sql(sqlglot.parse_one(sql, read="postgres"), _ctx()).sql(
        dialect="postgres"
    )


def _same(a: str, b: str) -> bool:
    return sqlglot.parse_one(a, read="postgres") == sqlglot.parse_one(b, read="postgres")


# -- CTEs and derived tables keep their names -----------------------------------------------------


def test_a_cte_named_like_the_semantic_schema_is_not_renamed():
    sql = 'WITH "sales" AS (SELECT 1 AS "orders") SELECT "sales"."orders" FROM "sales"'
    out = rewrite_semantic_to_catalog_physical(sql, _ctx())
    assert _same(out, sql), out


def test_a_cte_named_like_a_table_is_not_renamed():
    sql = (
        'WITH "orders" AS (SELECT "o"."id" FROM "sales"."orders" AS "o") '
        'SELECT "orders"."id" FROM "orders"'
    )
    out = rewrite_semantic_to_catalog_physical(sql, _ctx())
    assert sorted(_tables(out)) == sorted([_CATALOG_PHYSICAL, '"orders"']), out
    assert '"orders"."id"' in out


def test_a_derived_table_alias_named_like_the_semantic_schema_is_not_renamed():
    sql = 'SELECT "sales"."orders" FROM (SELECT 1 AS "orders") AS "sales"'
    out = rewrite_semantic_to_catalog_physical(sql, _ctx())
    assert _same(out, sql), out


def test_a_string_literal_spelled_like_a_table_is_kept():
    sql = 'SELECT \'"sales"."orders"\' AS "label" FROM "sales"."orders" AS "o"'
    out = rewrite_semantic_to_catalog_physical(sql, _ctx())
    literal = sqlglot.parse_one(out, read="postgres").find(exp.Literal)
    assert literal is not None and literal.this == '"sales"."orders"', out
    assert _tables(out) == [_CATALOG_PHYSICAL]


# -- quoting and case ------------------------------------------------------------------------------


def test_an_unquoted_reference_is_the_name_it_folds_to():
    out = rewrite_semantic_to_catalog_physical('SELECT "o"."id" FROM Sales.Orders AS "o"', _ctx())
    assert _tables(out) == [_CATALOG_PHYSICAL], out


def test_a_mixed_case_quoted_name_matches_only_as_written():
    ctx = _ctx()
    assert _tables(qualify_with_catalogs('SELECT 1 FROM "Public"."MixedRows"', ctx)) == [
        '"pg"."Public"."MixedRows"'
    ]
    # Another table to PostgreSQL: the quoted lower-case name, and the unquoted one folded to it.
    for other in ('"public"."mixedrows"', "Public.MixedRows"):
        out = qualify_with_catalogs(f"SELECT 1 FROM {other}", ctx)
        assert _same(out, f"SELECT 1 FROM {other}"), out


# -- catalogs --------------------------------------------------------------------------------------


def test_a_reference_under_another_catalog_is_another_table():
    sql = 'SELECT 1 FROM "othercat"."public"."order_rows"'
    assert _same(_semantic(sql), sql)
    assert _same(qualify_with_catalogs(sql, _ctx()), sql)
    assert _same(rewrite_semantic_to_catalog_physical(sql, _ctx()), sql)


def test_a_catalog_qualified_reference_of_the_model_is_renamed():
    out = _semantic(f'SELECT 1 FROM {_CATALOG_PHYSICAL} AS "o"')
    assert _tables(out) == [_SEMANTIC], out
    out = rewrite_semantic_to_catalog_physical('SELECT 1 FROM "public"."order_rows" AS "o"', _ctx())
    assert _tables(out) == [_CATALOG_PHYSICAL], out


# -- every place a table stands --------------------------------------------------------------------


def test_a_table_in_a_join_and_a_subquery_is_renamed():
    sql = (
        'SELECT "o"."id" FROM "sales"."orders" AS "o" '
        'JOIN "sales"."customers" AS "c" ON "o"."customer_id" = "c"."id" '
        'WHERE "o"."id" IN (SELECT "x"."id" FROM "sales"."orders" AS "x")'
    )
    out = rewrite_semantic_to_catalog_physical(sql, _ctx())
    assert _tables(out) == [
        _CATALOG_PHYSICAL,
        '"pg"."public"."customer_rows"',
        _CATALOG_PHYSICAL,
    ], out
    direct = rewrite_semantic_to_physical(sql, _ctx())
    assert _tables(direct) == [
        '"public"."order_rows"',
        '"public"."customer_rows"',
        '"public"."order_rows"',
    ], direct


def test_an_unaliased_table_keeps_the_name_its_columns_bind_to():
    sql = 'SELECT "order_rows"."id" FROM "public"."order_rows"'
    out = _semantic(sql)
    tree = sqlglot.parse_one(out, read="postgres")
    table = tree.find(exp.Table)
    assert table is not None and table.alias == "order_rows", out
    assert _tables(out) == [_SEMANTIC]
    assert '"order_rows"."id"' in out


def test_a_relation_read_in_the_time_travel_call_form_is_renamed():
    sql = 'SELECT "o"."id" FROM "sales"."orders"(as_of => \'2026-01-01\') AS "o"'
    out = rewrite_semantic_to_catalog_physical(sql, _ctx())
    assert '"pg"."public"."order_rows"(' in out, out


# -- the params directive --------------------------------------------------------------------------


def test_the_params_directive_survives_the_rename():
    # REQ-603, REQ-913: the values ride on the tree as metadata, and the directive is written from
    # them where the statement leaves as text.
    tree = with_params(
        sqlglot.parse_one(
            'SELECT "o"."id" FROM "public"."order_rows" AS "o" WHERE "o"."id" = $1',
            read="postgres",
        ),
        [5],
    )
    renamed = make_semantic_sql(tree, _ctx())
    assert renamed is tree
    assert params_of(renamed.copy()) == [5]
    out = render_with_params(renamed)
    body, params = extract_params_comment(out)
    assert params == [5], out
    assert _tables(body) == [_SEMANTIC]


def test_a_tree_without_params_writes_no_directive():
    tree = make_semantic_sql(sqlglot.parse_one('SELECT 1 FROM "public"."order_rows"'), _ctx())
    assert params_of(tree) == []
    assert "provisa-params" not in render_with_params(tree)


def test_node_comments_survive_the_rename():
    # REQ-913: a Cypher statement's comments are node comments on the tree, kept by the rename.
    tree = sqlglot.parse_one('SELECT "o"."id" FROM "public"."order_rows" AS "o"', read="postgres")
    tree.comments = ["@provisa cache=true"]
    out = make_semantic_sql(tree, _ctx()).sql(dialect="postgres")
    assert out.startswith("/* @provisa cache=true */ SELECT"), out
    assert _tables(out) == [_SEMANTIC]


# -- the rename step itself: a naming function, and names it keeps ---------------------------------


def test_the_rename_step_takes_a_naming_function_and_keeps_named_tables():
    from provisa.compiler.sql_rewrite import rename_tables

    def address(key):
        catalog, schema, table = key
        if schema != "sales":
            return None
        return exp.table_(f"{table}_rows", db="store", catalog="pg", quoted=True)

    tree = sqlglot.parse_one(
        'SELECT "o"."id" FROM "sales"."orders" AS "o" '
        'JOIN "sales"."staging_orders" AS "s" ON "o"."id" = "s"."id" '
        'JOIN "other"."t" AS "t" ON "t"."id" = "o"."id"',
        read="postgres",
    )
    rename_tables(tree, address, keep={(None, "sales", "staging_orders")})
    assert _tables(tree.sql(dialect="postgres")) == [
        '"pg"."store"."orders_rows"',
        '"sales"."staging_orders"',
        '"other"."t"',
    ]
