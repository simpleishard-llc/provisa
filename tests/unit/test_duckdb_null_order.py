# Copyright (c) 2026 Kenneth Stott
# Canary: 78638d94-980f-4a6e-b224-d65842e42ca1
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A DuckDB statement over an attached PostgreSQL table orders and limits as PostgreSQL does
(#294, REQ-066): DuckDB's postgres scanner answered ORDER BY ... NULLS FIRST LIMIT n with rows
missing, and every DESC was written with NULLS FIRST (PostgreSQL's null order). The null order is
now a sort key of its own, so the scanner never sees NULLS FIRST. Each case is answered by
PostgreSQL itself and by DuckDB over the attached table."""

# Requirements: REQ-066

from typing import LiteralString, cast

import duckdb
import psycopg
import pytest

from provisa.transpiler.transpile import transpile_to_duckdb
from tests.embedded_pg import own_database

_ORDERS = [
    "DESC",
    "DESC NULLS FIRST",
    "DESC NULLS LAST",
    "ASC",
    "ASC NULLS FIRST",
    "ASC NULLS LAST",
]
_LIMITS = ["LIMIT 1", "LIMIT 2", "OFFSET 1 LIMIT 2", ""]


@pytest.fixture(scope="module")
def attached(embedded_postgres):
    with own_database(embedded_postgres, "null_order_294") as name:
        dsn = embedded_postgres.dsn(name)
        with psycopg.connect(dsn, autocommit=True) as conn:
            conn.execute("CREATE TABLE t (d date, v int)")
            conn.execute("CREATE TABLE no_nulls (d date, v int)")
            conn.execute(
                "INSERT INTO t VALUES ('2026-09-30', 1), ('2026-09-01', 2), (NULL, 3), ('2026-09-15', 4)"
            )
            conn.execute("INSERT INTO no_nulls VALUES ('2026-09-30', 1), ('2026-09-01', 2)")
        duck = duckdb.connect()
        duck.execute(f"ATTACH '{dsn}' AS p (TYPE POSTGRES, READ_ONLY)")
        yield dsn, duck
        duck.close()


@pytest.mark.parametrize("table", ["t", "no_nulls"])
@pytest.mark.parametrize("limit", _LIMITS)
@pytest.mark.parametrize("order", _ORDERS)
def test_an_ordered_limited_read_answers_as_postgresql_does(attached, table, order, limit):
    dsn, duck = attached
    sql = f'SELECT "v" FROM "p"."public"."{table}" ORDER BY "d" {order} {limit}'
    with psycopg.connect(dsn) as conn:
        # The same statement on PostgreSQL, the table addressed by its schema.
        expected = conn.execute(cast(LiteralString, sql.replace('"p".', ""))).fetchall()
    assert duck.execute(transpile_to_duckdb(sql, generated=False)).fetchall() == expected


def test_no_statement_order_is_written_with_a_nulls_clause():
    written = transpile_to_duckdb(
        'SELECT "v" FROM "p"."public"."t" ORDER BY "d" DESC LIMIT 1', generated=False
    )
    assert "NULLS" not in written.upper()
    assert written.endswith('ORDER BY ("d" IS NULL) DESC, "d" DESC LIMIT 1')


def test_a_window_and_a_union_keep_their_own_order():
    # A window's ORDER BY is no scan's (and a RANGE frame orders by one key); a UNION's orders
    # the union's rows, which DuckDB orders by its output columns only.
    window = transpile_to_duckdb(
        'SELECT ROW_NUMBER() OVER (ORDER BY "d" DESC) FROM "t"', generated=False
    )
    assert 'OVER (ORDER BY "d" DESC NULLS FIRST)' in window
    union = transpile_to_duckdb(
        'SELECT "d" FROM "t" UNION ALL SELECT "d" FROM "u" ORDER BY "d" DESC', generated=False
    )
    assert union.endswith('ORDER BY "d" DESC NULLS FIRST')


def test_an_ordinal_key_tests_the_item_it_names():
    written = transpile_to_duckdb(
        'SELECT "d" AS "x", "v" FROM "t" ORDER BY 1 DESC LIMIT 2', generated=False
    )
    assert 'ORDER BY ("d" IS NULL) DESC, 1 DESC' in written


@pytest.mark.parametrize("key", ["total", "2"])
def test_a_key_naming_an_aggregates_alias_answers_as_postgresql_does(attached, key):
    """DuckDB binds an alias only as a whole key: the null test of ``ORDER BY total DESC``, total a
    SUM's alias, is the SUM's own expression (a Binder Error before)."""
    dsn, duck = attached
    sql = (
        'SELECT ("v" % 2) AS "odd", SUM(CASE WHEN "v" % 2 = 0 THEN NULL ELSE "v" END) AS "total" '
        f'FROM "p"."public"."t" GROUP BY ("v" % 2) ORDER BY {key} DESC, 1'
    )
    with psycopg.connect(dsn) as conn:
        expected = conn.execute(cast(LiteralString, sql.replace('"p".', ""))).fetchall()
    assert duck.execute(transpile_to_duckdb(sql, generated=False)).fetchall() == expected


def test_a_view_reading_its_latest_row_answers_on_duckdb_as_on_postgresql(embedded_postgres):
    """#294 as a demo met it: groupexposure's exposure view reads the bank's Tier 1 capital as
    (SELECT tier1_eur FROM capital ORDER BY as_of DESC LIMIT 1); on DuckDB that subquery was
    empty, so every borrower's share of Tier 1 was null."""
    import importlib.util
    import sys
    from pathlib import Path

    repo = Path(__file__).resolve().parents[2]
    spec = importlib.util.spec_from_file_location(
        "graphql_golden", repo / "scripts" / "graphql_golden.py"
    )
    assert spec is not None and spec.loader is not None
    golden = importlib.util.module_from_spec(spec)
    sys.modules["graphql_golden"] = golden
    spec.loader.exec_module(golden)
    demo = repo / "demo" / "named" / "groupexposure"
    answers = golden.demo_answers(embedded_postgres, demo, "null_order_294_ge")
    by_sector = {
        e["engine"]: {r[0]: r for r in e["rows"]}
        for e in answers
        if e.get("engine") and e["origin"].endswith("2-by-sector.graphql")
    }
    assert float(by_sector["postgres"]["Utilities"][3]) == 8.1
    assert by_sector["duckdb"]["Utilities"][3] == 8.1


def test_an_output_name_a_source_column_shares_is_ordered_as_the_output():
    """The reviews demo's 'customers': SUM(t.customers) AS customers, ordered by customers. Inside
    an expression DuckDB reads a bare name as the source's column, not the output's, so the null
    key tests the output's own expression -- ungrouped t.customers was a binder error."""
    sql = (
        "SELECT o.category, SUM(t.customers) AS customers FROM t JOIN o ON o.id = t.oid "
        "GROUP BY o.category ORDER BY customers DESC"
    )
    written = transpile_to_duckdb(sql, generated=False)
    assert written.endswith("ORDER BY (SUM(t.customers) IS NULL) DESC, customers DESC"), written
    duck = duckdb.connect()
    duck.execute("CREATE TABLE t (oid int, customers int)")
    duck.execute("CREATE TABLE o (id int, category text)")
    duck.execute("INSERT INTO t VALUES (1, 5), (1, 2), (2, NULL), (3, 1)")
    duck.execute("INSERT INTO o VALUES (1, 'power'), (2, 'cables'), (3, 'cases')")
    # As PostgreSQL orders it: DESC puts the null total first.
    assert duck.execute(written).fetchall() == [("cables", None), ("power", 7), ("cases", 1)]


def _both_answer(attached, sql: str, *, local: bool) -> tuple[list, list]:
    """PostgreSQL's rows for ``sql`` and DuckDB's, over the attached tables or over DuckDB's own
    copies of them (``{t}`` the nulls table, ``{wide}`` the one whose last column has nulls)."""
    dsn, duck = attached
    with psycopg.connect(dsn) as conn:
        conn.execute("CREATE TEMP TABLE wide AS SELECT d, v, nullif(v, 2) AS w, 5 - v AS u FROM t")
        expected = conn.execute(
            cast(LiteralString, sql.format(t='"public"."t"', wide="wide"))
        ).fetchall()
    duck.execute("CREATE OR REPLACE TEMP TABLE own_t AS FROM p.public.t")
    duck.execute(
        "CREATE OR REPLACE TEMP TABLE wide AS SELECT d, v, nullif(v, 2) AS w, 5 - v AS u FROM own_t"
    )
    said = sql.format(t="own_t" if local else '"p"."public"."t"', wide="wide")
    return expected, duck.execute(transpile_to_duckdb(said, generated=False)).fetchall()


@pytest.mark.parametrize("local", [False, True], ids=["attached", "own"])
@pytest.mark.parametrize(
    "sql",
    [
        "(SELECT d, v FROM {t}) ORDER BY d DESC LIMIT 2",
        "(SELECT v FROM {t}) ORDER BY d DESC LIMIT 2",
        "(SELECT d, v FROM {t} LIMIT 2) ORDER BY d DESC",
        "(SELECT d, v FROM {t} LIMIT 2) ORDER BY 1 DESC",
        "((SELECT d, v FROM {t} LIMIT 2)) ORDER BY d DESC",
        "((SELECT d, v FROM {t}) ORDER BY d DESC) LIMIT 2",
        "(SELECT d, v FROM {t} OFFSET 1) ORDER BY d DESC",
        "(SELECT d, v FROM {t} ORDER BY d DESC LIMIT 2) OFFSET 1",
        "SELECT q.v FROM ((SELECT d, v FROM {t} LIMIT 2) ORDER BY d DESC) AS q ORDER BY q.v",
        "(SELECT v FROM {t} UNION ALL SELECT v + 9 FROM {t} LIMIT 2) ORDER BY v DESC",
        "WITH q AS (SELECT * FROM {t}) (SELECT v, d FROM q LIMIT 2) ORDER BY d DESC",
        "(SELECT DISTINCT ON (d) d, v FROM {t}) ORDER BY d DESC, v LIMIT 2",
    ],
)
def test_a_parenthesised_query_is_ordered_then_cut_as_postgresql_does(attached, sql, local):
    """PostgreSQL reads ``(SELECT .. LIMIT 2) ORDER BY d`` as one query, ordered and then cut;
    DuckDB cut its own table first, and refused the attached one's."""
    expected, got = _both_answer(attached, sql, local=local)
    assert got == expected


def test_a_parenthesised_querys_order_is_written_with_no_nulls_clause():
    written = transpile_to_duckdb(
        '(SELECT "d", "v" FROM "t") ORDER BY "d" DESC LIMIT 1', generated=False
    )
    assert written == ('(SELECT "d", "v" FROM "t" ORDER BY ("d" IS NULL) DESC, "d" DESC LIMIT 1)')


def test_a_clause_on_both_sides_of_the_parentheses_is_left_where_it_is():
    # PostgreSQL refuses it ("multiple LIMIT clauses not allowed"): no order of the two is its.
    sql = "(SELECT v FROM t LIMIT 1) ORDER BY v LIMIT 2"
    assert transpile_to_duckdb(sql, generated=False) == sql


@pytest.mark.parametrize("local", [False, True], ids=["attached", "own"])
@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM {t} ORDER BY 1 DESC LIMIT 2",
        "SELECT * FROM {t} ORDER BY 2 DESC LIMIT 2",
        "SELECT v, * FROM {t} ORDER BY 2 DESC LIMIT 2",
        "SELECT v, x.* FROM {t} AS x ORDER BY 2 DESC LIMIT 2",
        "SELECT DISTINCT * FROM {t} ORDER BY 1 DESC LIMIT 2",
        "(SELECT * FROM {t}) ORDER BY 1 DESC LIMIT 2",
        # The place is the third column of the *, not the third item written.
        "SELECT *, v AS a, d AS b FROM {wide} ORDER BY 3 DESC",
        "SELECT *, d AS a FROM {wide} ORDER BY 2 DESC",
        "SELECT d, * FROM {wide} ORDER BY 1 DESC LIMIT 2",
        "SELECT (SELECT * FROM (SELECT x.d) AS one), * FROM {wide} AS x ORDER BY 1 DESC LIMIT 2",
    ],
)
def test_a_place_counted_over_a_star_orders_as_postgresql_does(attached, sql, local):
    expected, got = _both_answer(attached, sql, local=local)
    assert got == expected


@pytest.mark.parametrize("place", [0, 2])
def test_a_place_past_the_items_is_refused_by_duckdb(place):
    written = transpile_to_duckdb(f"SELECT 1 AS v ORDER BY {place} DESC", generated=False)
    with pytest.raises(duckdb.BinderException, match="ORDER term out of range"):
        duckdb.connect().execute(written)
