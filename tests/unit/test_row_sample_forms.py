# Copyright (c) 2026 Kenneth Stott
# Canary: acfe0f35-0e16-4962-b902-a9f126d4f5d5
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A root field's sample (REQ-478) on each engine's dialect: PostgreSQL's per-row
TABLESAMPLE BERNOULLI, written as the dialect's own clause where it has one, and as a per-row
random filter where SQLGlot would drop the clause (every row read) or write one the engine
refuses."""

# Requirements: REQ-478

from __future__ import annotations

import duckdb
import pytest
import sqlglot
import sqlglot.expressions as exp

from provisa.transpiler.transpile import transpile

_SAMPLED = (
    'SELECT "t0"."id" FROM (SELECT "s"."id" AS "id" FROM "graphql"."employees" AS "s" '
    'TABLESAMPLE BERNOULLI (21.5)) AS "t0" LIMIT 10'
)

#: Each dialect whose own clause is a per-row percentage sample, and that clause.
_NATIVE = {
    "duckdb": "TABLESAMPLE BERNOULLI (21.5 PERCENT)",
    "trino": "TABLESAMPLE BERNOULLI (21.5)",
    "athena": "TABLESAMPLE BERNOULLI (21.5)",
    "postgres": "TABLESAMPLE BERNOULLI (21.5)",
    "snowflake": "TABLESAMPLE BERNOULLI (21.5)",
    "databricks": "TABLESAMPLE (21.5 PERCENT)",
}

#: Each dialect with none, and its per-row filter on the sampled table.
_FILTERED = {
    "mysql": "FROM (SELECT * FROM `graphql`.`employees` WHERE RAND() < 0.215) AS `s`",
    "singlestore": "FROM (SELECT * FROM `graphql`.`employees` WHERE RAND() < 0.215) AS `s`",
    "redshift": 'FROM (SELECT * FROM "graphql"."employees" WHERE RANDOM() < 0.215) AS "s"',
    "clickhouse": 'FROM (SELECT * FROM "graphql"."employees" WHERE randCanonical() < 0.215) AS "s"',
    "bigquery": "FROM (SELECT * FROM `graphql`.`employees` WHERE RAND() < 0.215) AS `s`",
    "tsql": "FROM (SELECT * FROM [graphql].[employees] WHERE RAND(CHECKSUM(NEWID())) < 0.215) AS [s]",
    "fabric": "FROM (SELECT * FROM [graphql].[employees] WHERE RAND(CHECKSUM(NEWID())) < 0.215) AS [s]",
    "oracle": 'FROM (SELECT * FROM "graphql"."employees" WHERE DBMS_RANDOM.VALUE() < 0.215) "s"',
}


@pytest.mark.parametrize("dialect", sorted(_NATIVE))
def test_a_dialect_with_a_row_sample_writes_its_own(dialect):
    sql = transpile(_SAMPLED, dialect, generated=True)
    assert _NATIVE[dialect] in sql, sql


@pytest.mark.parametrize("dialect", sorted(_FILTERED))
def test_a_dialect_without_one_keeps_each_row_by_a_per_row_draw(dialect):
    sql = transpile(_SAMPLED, dialect, generated=True)
    assert _FILTERED[dialect] in sql, sql
    assert "TABLESAMPLE" not in sql.upper() and " SAMPLE " not in sql.upper(), sql


@pytest.mark.parametrize("dialect", sorted(_FILTERED))
def test_the_filtered_form_reads_back_as_one_sampled_table(dialect):
    # The derived table keeps the sampled table's alias and reads only that table.
    tree = sqlglot.parse_one(transpile(_SAMPLED, dialect, generated=True), read=dialect)
    derived = [s for s in tree.find_all(exp.Subquery) if s.alias == "s"]
    assert len(derived) == 1
    assert [t.name for t in derived[0].find_all(exp.Table)] == ["employees"]


def test_a_sample_of_a_bound_percentage_is_its_fraction():
    sql = transpile(
        'SELECT "id" FROM "t" AS "s" TABLESAMPLE BERNOULLI ($1)', "mysql", generated=True
    )
    # MySQL's writer spells PostgreSQL's $1 as @1; the driver's bind style places the value.
    assert "WHERE RAND() < @1 / 100.0) AS `s`" in sql, sql


def test_a_block_sample_is_left_to_the_writer():
    # SYSTEM samples blocks, not rows: no per-row draw stands for it.
    sql = transpile('SELECT "id" FROM "t" AS "s" TABLESAMPLE SYSTEM (10)', "mysql", generated=True)
    assert "RAND()" not in sql


def test_duckdb_keeps_about_the_percentage_of_rows():
    # The written clause run: 50 percent of 2000 rows keeps between 800 and 1200 (about 9
    # standard deviations either side), never none.
    con = duckdb.connect()
    con.execute(
        "CREATE SCHEMA graphql; CREATE TABLE graphql.employees AS SELECT range AS id FROM range(2000)"
    )
    sql = transpile(
        'SELECT count(*) FROM "graphql"."employees" AS "s" TABLESAMPLE BERNOULLI (50)',
        "duckdb",
        generated=True,
    )
    (kept,) = con.execute(sql).fetchone()
    assert 800 < kept < 1200
