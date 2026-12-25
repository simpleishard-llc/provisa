# Copyright (c) 2026 Kenneth Stott
# Canary: fc40f392-67e8-47c8-b0be-564b35677d9a
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Unit tests for SQLGlot PG SQL → target dialect transpilation."""

import pytest
import sqlglot
from sqlglot.errors import ParseError

from provisa.core.pg_error import raised_text
from provisa.transpiler.function_macros import FunctionRefused
from provisa.transpiler.transpile import (
    transpile,
    transpile_to_duckdb,
    transpile_to_trino,
    rewrite_correlated_subqueries_for_trino,
    rewrite_prometheus_labels_for_trino,
)


class TestTranspileToTrino:
    def test_to_json_becomes_cast_as_json(self):
        # Cypher map literals emit to_json (Postgres/DuckDB encode); Trino has no to_json — its
        # CAST(x AS JSON) already encodes. Regression for "Malformed JSON" on bare strings.
        pg = 'SELECT to_json("b"."breed_name") AS x FROM "public"."breeds" "b"'
        trino_sql = transpile_to_trino(pg, generated=False).lower()
        assert "to_json" not in trino_sql
        assert "cast(" in trino_sql and "as json)" in trino_sql

    def test_nested_to_json_becomes_cast_as_json(self):
        # A map literal nested in a map literal (group-by nodes with a relationship field) emits
        # to_json inside to_json. sqlglot's transform walks pre-order and skips a replaced node's
        # children, so the inner call reached Trino as "Function 'to_json' not registered".
        pg = (
            "SELECT MAP(ARRAY['user'], ARRAY[to_json(MAP(ARRAY['id'], "
            'ARRAY[to_json("b"."id")]))]) AS x FROM "public"."users" "b"'
        )
        assert "to_json" not in transpile_to_trino(pg, generated=False).lower()

    def test_to_json_in_a_json_object_is_its_json_text_marked_format_json(self):
        # REQ-2176: Trino's JSON_OBJECT takes a JSON value only as text marked FORMAT JSON; a
        # value of type JSON it casts to varchar, which no array or object survives ("Cannot
        # cast '["Small"]' to varchar"). A session node's labels are such a list.
        pg = "SELECT JSON_OBJECT('labels': to_json(\"__labels\"), 'k': \"k\") AS n FROM t"
        assert transpile_to_trino(pg, generated=False) == (
            "SELECT JSON_OBJECT('labels': JSON_FORMAT(CAST(\"__labels\" AS JSON)) FORMAT JSON, "
            "'k': \"k\") AS n FROM t"
        )

    def test_to_json_in_a_built_object_is_its_json_text_marked_format_json(self):
        pg = "SELECT json_build_object('labels', to_json(\"__labels\")) AS n FROM t"
        assert transpile_to_trino(pg, generated=False) == (
            "SELECT JSON_OBJECT('labels': JSON_FORMAT(CAST(\"__labels\" AS JSON)) FORMAT JSON) "
            "AS n FROM t"
        )

    def test_nested_json_build_object_is_rewritten(self):
        pg = (
            'SELECT json_build_object(\'u\', json_build_object(\'id\', "b"."id")) AS x FROM "t" "b"'
        )
        assert "json_build_object" not in transpile_to_trino(pg, generated=False).lower()

    def test_jsonb_build_object_is_rewritten(self):
        # NL-generated SQL uses the jsonb spelling; Trino registers neither jsonb_build_object nor
        # jsonb_agg. Regression for "line 1:237: Function 'jsonb_build_object' not registered".
        pg = (
            "SELECT users.id AS user_id, (SELECT JSON_AGG(JSONB_BUILD_OBJECT("
            "'pet_id', pets.id, 'pet_name', pets.name)) FROM \"pet_store\".\"inquiries\" AS "
            'inquiries JOIN "pet_store"."pets" AS pets ON inquiries.pet_id = pets.id '
            "WHERE inquiries.user_id = users.id) AS pet_details "
            'FROM "pet_store"."users" AS users LIMIT 100'
        )
        out = transpile_to_trino(pg, generated=False).lower()
        assert "jsonb_build_object" not in out
        assert "json_object(" in out

    def test_jsonb_agg_is_refused_by_name(self):
        # REQ-2171: Trino's aggregate writes json's text, not the spacing of PostgreSQL's jsonb.
        pg = (
            "SELECT (SELECT JSONB_AGG(JSONB_BUILD_OBJECT('a', pets.id)) FROM "
            '"pet_store"."pets" AS pets WHERE pets.user_id = users.id) AS d '
            'FROM "pet_store"."users" AS users'
        )
        with pytest.raises(FunctionRefused, match=r"jsonb_agg\(\) has no form on trino"):
            transpile_to_trino(pg, generated=False)

    def test_json_agg_is_rewritten(self):
        pg = (
            "SELECT (SELECT JSON_AGG(JSONB_BUILD_OBJECT('a', pets.id)) FROM "
            '"pet_store"."pets" AS pets WHERE pets.user_id = users.id) AS d '
            'FROM "pet_store"."users" AS users'
        )
        out = transpile_to_trino(pg, generated=False).lower()
        assert "json_agg" not in out
        assert "jsonb_build_object" not in out
        assert "array_agg(json_parse(" in out

    def test_simple_select(self):
        pg = 'SELECT "id", "amount" FROM "public"."orders"'
        trino_sql = transpile_to_trino(pg, generated=False)
        assert "id" in trino_sql.lower()
        assert "amount" in trino_sql.lower()
        assert "orders" in trino_sql.lower()

    def test_where_with_placeholder(self):
        pg = 'SELECT "id" FROM "public"."orders" WHERE "region" = $1'
        trino_sql = transpile_to_trino(pg, generated=False)
        assert "region" in trino_sql.lower()

    def test_left_join(self):
        pg = (
            'SELECT "t0"."id", "t1"."name" '
            'FROM "public"."orders" "t0" '
            'LEFT JOIN "public"."customers" "t1" '
            'ON "t0"."customer_id" = "t1"."id"'
        )
        trino_sql = transpile_to_trino(pg, generated=False)
        assert "left" in trino_sql.lower() or "LEFT" in trino_sql
        assert "join" in trino_sql.lower()

    def test_limit_offset(self):
        pg = 'SELECT "id" FROM "public"."orders" LIMIT 10 OFFSET 20'
        trino_sql = transpile_to_trino(pg, generated=False)
        assert "10" in trino_sql
        assert "20" in trino_sql

    def test_order_by(self):
        pg = 'SELECT "id" FROM "public"."orders" ORDER BY "created_at" DESC'
        trino_sql = transpile_to_trino(pg, generated=False)
        assert "desc" in trino_sql.lower()

    def test_in_clause(self):
        pg = 'SELECT "id" FROM "public"."orders" WHERE "region" IN ($1, $2)'
        trino_sql = transpile_to_trino(pg, generated=False)
        assert "in" in trino_sql.lower()

    def test_is_null(self):
        pg = 'SELECT "id" FROM "public"."orders" WHERE "region" IS NULL'
        trino_sql = transpile_to_trino(pg, generated=False)
        assert "is null" in trino_sql.lower()

    def test_empty_sql_raises(self):
        with pytest.raises(ParseError):
            transpile_to_trino("", generated=False)

    def test_combined_query(self):
        pg = (
            'SELECT "t0"."id", "t0"."amount", "t1"."name" '
            'FROM "public"."orders" "t0" '
            'LEFT JOIN "public"."customers" "t1" '
            'ON "t0"."customer_id" = "t1"."id" '
            'WHERE "t0"."region" = $1 '
            'ORDER BY "t0"."amount" DESC '
            "LIMIT 10 OFFSET 5"
        )
        trino_sql = transpile_to_trino(pg, generated=False)
        lower = trino_sql.lower()
        assert "left" in lower
        assert "join" in lower
        assert "order by" in lower or "order" in lower
        assert "10" in trino_sql


class TestMultiDialect:
    """Test PG SQL → various target dialects (REQ-068)."""

    PG_SQL = 'SELECT "id", "name" FROM "public"."orders" WHERE "id" = $1 LIMIT 10'

    def test_to_postgres(self):
        result = transpile(self.PG_SQL, "postgres", generated=False)
        assert "id" in result.lower()
        assert "orders" in result.lower()

    def test_to_mysql(self):
        result = transpile(self.PG_SQL, "mysql", generated=False)
        assert "orders" in result.lower()
        # MySQL uses backticks or no quotes
        assert "10" in result

    def test_to_tsql(self):
        result = transpile(self.PG_SQL, "tsql", generated=False)
        assert "orders" in result.lower()

    def test_to_duckdb(self):
        result = transpile(self.PG_SQL, "duckdb", generated=False)
        assert "orders" in result.lower()

    def test_to_snowflake(self):
        result = transpile(self.PG_SQL, "snowflake", generated=False)
        assert "orders" in result.lower()

    def test_to_bigquery(self):
        result = transpile(self.PG_SQL, "bigquery", generated=False)
        assert "orders" in result.lower()


class TestPgDuckdbJsonEmission:
    """REQ-902: pg_duckdb's DuckDB executor rejects PG16 JSON_OBJECT('k': v) colon syntax and requires
    flat json_build_object('k', v). The pg engine's transpile_physical collapses it."""

    def test_flat_json_object_collapses_to_build_object(self):
        pg = "SELECT json_object(KEY 'name' VALUE a.name) AS obj FROM authors a"
        out = transpile(pg, "postgres", generated=False, json_build_object=True)
        assert "JSON_BUILD_OBJECT" in out.upper()
        assert "JSON_OBJECT(" not in out.upper()
        assert "':'" not in out and "':" not in out.replace("'name'", "")

    def test_nested_json_object_all_levels_collapse(self):
        pg = (
            "SELECT json_object(KEY 'name' VALUE a.name, KEY 'posts' VALUE "
            "(SELECT json_agg(json_object(KEY 'title' VALUE p.title)) "
            "FROM posts p WHERE p.author_id = a.id)) AS obj FROM authors a"
        )
        out = transpile(pg, "postgres", generated=False, json_build_object=True)
        assert out.upper().count("JSON_BUILD_OBJECT") == 2
        assert "JSON_OBJECT(" not in out.upper()

    def test_no_json_object_unchanged(self):
        sql = 'SELECT "id", "name" FROM "public"."orders"'
        built = transpile(sql, "postgres", generated=False, json_build_object=True)
        assert built == transpile(sql, "postgres", generated=False)

    def test_overlaps_reaches_postgresql_as_its_own_call(self):
        """REQ-2167: the pg engine sends pg_catalog."overlaps", never the routine's name, which
        PostgreSQL has no function of."""
        pg = (
            'SELECT pg_catalog."overlaps"(NULL::time, NULL::interval, NULL::time, NULL::interval)'
            " AS v"
        )
        for wrapped in (pg, f"SELECT json_object(KEY 'v' VALUE ({pg}))"):
            out = transpile(wrapped, "postgres", generated=False, json_build_object=True)
            assert 'pg_catalog."overlaps"(' in out
            assert "overlaps_timestamp" not in out.lower()

    def test_a_quoted_table_function_keeps_its_name(self):
        """REQ-2167: PostgreSQL resolves a quoted name as written; "JSON_TO_RECORD" is no
        function there."""
        pg = 'SELECT t.a FROM pg_catalog."json_to_record"(\'{"a": 1}\'::json) AS t(a integer)'
        assert 'pg_catalog."json_to_record"(' in transpile(pg, "postgres", generated=False)

    def test_pg_backend_transpile_physical_emits_build_object(self):
        from provisa.federation.engine import build_pg_engine

        backend = build_pg_engine().backend
        pg = "SELECT json_object(KEY 'name' VALUE a.name) AS obj FROM authors a"
        out = backend.transpile_physical(pg, generated=False)
        assert "JSON_BUILD_OBJECT" in out.upper()
        assert "JSON_OBJECT(" not in out.upper()

    def test_invalid_sql_raises(self):
        with pytest.raises(ParseError):
            transpile("SELECT FROM WHERE ((", "postgres", generated=False, json_build_object=True)


def _written(sql: str) -> str:
    return sqlglot.parse_one(sql, read="postgres").sql(dialect="postgres")


def _correlated(sql: str) -> str:
    """``sql`` with its correlated subqueries lifted (rewrite_correlated_subqueries_for_trino)."""
    tree = sqlglot.parse_one(sql, read="postgres")
    return rewrite_correlated_subqueries_for_trino(tree).sql(dialect="postgres")


class TestRewriteCorrelatedSubqueries:
    """Unit tests for rewrite_correlated_subqueries_for_trino (REQ-066 general path)."""

    # ── passthrough ──────────────────────────────────────────────────────────

    def test_no_correlated_subquery_unchanged(self):
        sql = "SELECT p.name FROM pets p"
        assert _correlated(sql) == _written(sql)

    def test_non_select_unchanged(self):
        sql = "INSERT INTO foo VALUES (1)"
        assert _correlated(sql) == _written(sql)

    def test_invalid_sql_raises(self):
        sql = "NOT VALID SQL %%% ###"
        with pytest.raises(ParseError):
            _correlated(sql)

    def test_uncorrelated_subquery_unchanged(self):
        # Subquery has no WHERE correlation to outer table
        sql = "SELECT p.name, (SELECT MAX(e.salary) FROM employees e) AS max_sal FROM pets p"
        result = _correlated(sql)
        assert result == _written(sql)

    # ── scalar correlated subquery ────────────────────────────────────────────

    def test_scalar_correlated_produces_cte(self):
        sql = "SELECT p.name, (SELECT e.last_name FROM employees e WHERE e.id = p.employee_id) AS emp FROM pets p"
        result = _correlated(sql)
        assert "WITH" in result
        assert "_grel_0" in result
        assert "LEFT JOIN" in result.upper()
        assert "ARBITRARY" in result.upper()
        assert "GROUP BY" in result.upper()

    def test_scalar_correlated_cte_contains_join_key(self):
        sql = "SELECT p.name, (SELECT e.last_name FROM employees e WHERE e.id = p.employee_id) AS emp FROM pets p"
        result = _correlated(sql)
        # join key column aliased as _jk0
        assert "_jk0" in result
        # ARBITRARY wraps the selected column
        assert "ARBITRARY" in result.upper()

    def test_scalar_correlated_replacement_references_cte(self):
        sql = "SELECT p.name, (SELECT e.last_name FROM employees e WHERE e.id = p.employee_id) AS emp FROM pets p"
        result = _correlated(sql)
        assert "_grel_0._val" in result or ("_grel_0" in result and "_val" in result)

    # ── local filter preserved ────────────────────────────────────────────────

    def test_local_filter_stays_in_cte_where(self):
        sql = "SELECT p.name, (SELECT e.last_name FROM employees e WHERE e.id = p.employee_id AND e.active = TRUE) AS emp FROM pets p"
        result = _correlated(sql)
        # local condition ends up inside the CTE, not in the LEFT JOIN ON
        assert "TRUE" in result.upper()
        # only one join key (_jk0 for e.id)
        assert "_jk0" in result
        assert "_jk1" not in result

    # ── aggregate (json_agg) path ─────────────────────────────────────────────

    def test_json_agg_uses_group_by_no_arbitrary(self):
        sql = "SELECT p.name, (SELECT JSON_AGG(JSON_OBJECT('n': e.last_name)) FROM employees e WHERE e.dept_id = p.dept_id) AS emps FROM pets p"
        result = _correlated(sql)
        assert "GROUP BY" in result.upper()
        assert "ARBITRARY" not in result.upper()

    def test_json_agg_cte_placed_before_join(self):
        sql = "SELECT p.name, (SELECT JSON_AGG(JSON_OBJECT('n': e.last_name)) FROM employees e WHERE e.dept_id = p.dept_id) AS emps FROM pets p"
        result = _correlated(sql)
        # CTE must appear before the SELECT
        with_pos = result.find("WITH")
        select_pos = result.rfind("SELECT")
        assert with_pos < select_pos

    # ── json_object (many-to-one) ─────────────────────────────────────────────

    def test_json_object_correlated_rewrites(self):
        sql = "SELECT p.name, (SELECT JSON_OBJECT('breed': b.name) FROM breeds b WHERE b.id = p.breed_id) AS breed_obj FROM pets p"
        result = _correlated(sql)
        assert "WITH" in result
        assert "_grel_0" in result
        assert "ARBITRARY" in result.upper()

    # ── multiple correlated subqueries ───────────────────────────────────────

    def test_two_correlated_subqueries_produce_two_ctes(self):
        sql = (
            "SELECT p.name,"
            " (SELECT e.last_name FROM employees e WHERE e.id = p.employee_id) AS emp,"
            " (SELECT b.name FROM breeds b WHERE b.id = p.breed_id) AS breed"
            " FROM pets p"
        )
        result = _correlated(sql)
        assert "_grel_0" in result
        assert "_grel_1" in result

    # ── hot table CTEs preserved in order ────────────────────────────────────

    def test_existing_hot_ctes_remain_first(self):
        sql = (
            "WITH _hot_shelter__employees AS (VALUES (1, 'Smith')) "
            "SELECT p.name, (SELECT e.last_name FROM employees e WHERE e.id = p.employee_id) AS emp "
            "FROM pets p"
        )
        result = _correlated(sql)
        hot_pos = result.find("_hot_shelter__employees")
        rel_pos = result.find("_grel_0")
        assert hot_pos != -1
        assert rel_pos != -1
        assert hot_pos < rel_pos

    # ── sampling wrapper ──────────────────────────────────────────────────────

    def test_sampling_wrapper_ctes_hoisted_to_outer(self):
        sql = (
            "SELECT * FROM ("
            "SELECT p.name, (SELECT e.last_name FROM employees e WHERE e.id = p.employee_id) AS emp "
            "FROM pets p"
            ") AS _sample LIMIT 100"
        )
        result = _correlated(sql)
        # CTE must be at the top-level WITH, before the outer SELECT *
        assert result.startswith("WITH ")
        assert "_grel_0" in result
        assert "LIMIT 100" in result

    def test_sampling_wrapper_inner_still_has_join(self):
        sql = (
            "SELECT * FROM ("
            "SELECT p.name, (SELECT e.last_name FROM employees e WHERE e.id = p.employee_id) AS emp "
            "FROM pets p"
            ") AS _sample LIMIT 50"
        )
        result = _correlated(sql)
        assert "LEFT JOIN" in result.upper()

    def test_sampling_wrapper_no_correlated_unchanged(self):
        sql = "SELECT * FROM (SELECT p.name FROM pets p) AS _sample LIMIT 10"
        assert _correlated(sql) == _written(sql)

    # ── transpile_to_trino integration (rewired) ──────────────────────────────

    def test_transpile_to_trino_handles_correlated(self):
        # transpile_to_trino now routes through the general rewriter
        sql = "SELECT p.name, (SELECT e.last_name FROM employees e WHERE e.id = p.employee_id) AS emp FROM pets p"
        result = transpile_to_trino(sql, generated=False)
        assert "WITH" in result
        assert "_grel_0" in result
        assert "LEFT JOIN" in result.upper()

    def test_transpile_to_trino_plain_query_unaffected(self):
        sql = 'SELECT "id", "name" FROM "public"."orders" LIMIT 10'
        result = transpile_to_trino(sql, generated=False)
        assert "orders" in result.lower()
        assert "WITH" not in result


def test_duckdb_json_agg_rewritten_to_json_group_array_and_executes():
    """REQ-066/REQ-068: a one-to-many relationship selection must run on DuckDB.

    SQLGlot writes Postgres json_agg as JSON_ARRAYAGG, which DuckDB does not register —
    unrewritten, every nested-relationship GraphQL query failed with
    "Catalog Error: Scalar Function with name json_arrayagg does not exist".
    """
    import duckdb

    from provisa.transpiler.transpile import transpile_to_duckdb

    pg_sql = (
        'SELECT "t0"."name", '
        '(SELECT json_agg(json_object(KEY \'message\' VALUE "t1"."message")) '
        'FROM "inquiries" "t1" WHERE "t1"."pet_id" = "t0"."id") AS "inquiries" '
        'FROM "pets" "t0" ORDER BY 1'
    )
    physical = transpile_to_duckdb(pg_sql, generated=False)
    assert "JSON_ARRAYAGG" not in physical.upper()
    assert "JSON_GROUP_ARRAY" in physical.upper()

    con = duckdb.connect()
    con.execute("CREATE TABLE pets(id INT, name VARCHAR)")
    con.execute("INSERT INTO pets VALUES (1, 'Rex'), (2, 'Mia')")
    con.execute("CREATE TABLE inquiries(pet_id INT, message VARCHAR)")
    con.execute("INSERT INTO inquiries VALUES (1, 'hi'), (1, 'yo'), (2, 'hey')")
    assert con.sql(physical).fetchall() == [
        ("Mia", '[{"message":"hey"}]'),
        ("Rex", '[{"message":"hi"},{"message":"yo"}]'),
    ]


def test_duckdb_nested_json_agg_rewritten_at_every_depth():
    """A one-to-many inside a one-to-many: the transform is pre-order and skips a replaced
    node's children, so the inner aggregate needs the explicit recursion."""
    from provisa.transpiler.transpile import transpile_to_duckdb

    pg_sql = (
        "SELECT json_agg(json_object(KEY 'k' VALUE "
        '(SELECT json_agg("t2"."v") FROM "b" "t2"))) FROM "a" "t1"'
    )
    physical = transpile_to_duckdb(pg_sql, generated=False)
    assert "JSON_ARRAYAGG" not in physical.upper()
    assert physical.upper().count("JSON_GROUP_ARRAY") == 2


def _labels(sql: str, label_columns: dict[tuple[str, str], set[str]]) -> str:
    tree = sqlglot.parse_one(sql, read="trino")
    return rewrite_prometheus_labels_for_trino(tree, label_columns).sql(dialect="trino")


class TestRewritePrometheusLabelsForTrino:
    """REQ-1730: Trino's prometheus connector has a FIXED schema per metric (labels
    MAP(VARCHAR,VARCHAR), timestamp, value) with no per-label flat columns under any
    configuration — verified directly against a live coordinator. A registered label column must
    become labels['col'] for exactly the (catalog, table) pairs known to be prometheus."""

    def test_no_label_columns_known_leaves_sql_untouched(self):
        sql = 'SELECT job FROM "cat1"."default"."up"'
        assert _labels(sql, {}) == sqlglot.parse_one(sql, read="trino").sql(dialect="trino")

    def test_unrelated_table_is_untouched(self):
        sql = 'SELECT job FROM "other_cat"."default"."up"'
        out = _labels(sql, {("cat1", "up"): {"job"}})
        assert "labels[" not in out

    def test_label_column_rewritten_in_select_group_and_order(self):
        sql = 'SELECT job, CAST(MAX(value) AS INTEGER) AS healthy FROM "cat1"."default"."up" GROUP BY job ORDER BY job'
        out = _labels(sql, {("cat1", "up"): {"job"}})
        assert out.count("labels['job']") == 3
        # the value column is untouched — it is real, not a label
        assert "labels['value']" not in out

    def test_aliased_table_qualifies_the_rewrite(self):
        sql = 'SELECT "u"."job" FROM "cat1"."default"."up" AS "u"'
        out = _labels(sql, {("cat1", "up"): {"job"}})
        assert "labels['job']" in out

    def test_a_name_two_relations_read_their_tables_by_is_each_ones_own(self):
        """Every governed relation reads its table by one name (REQ-039): a column of another
        source's table called as a label is stays that table's."""
        sql = (
            'SELECT "u"."job", "p"."job" FROM '
            '(SELECT "x"."job" AS "job" FROM "cat1"."default"."up" AS "x") AS "u" JOIN '
            '(SELECT "x"."job" AS "job" FROM "pg"."hr"."people" AS "x") AS "p" ON "u"."job" = "p"."job"'
        )
        assert _labels(sql, {("cat1", "up"): {"job"}}) == sql.replace(
            '"x"."job" AS "job" FROM "cat1"', '"x".labels[\'job\'] AS "job" FROM "cat1"'
        )


def test_trino_reads_the_epoch_of_a_timestamp_at_utc_as_postgres_does():
    """REQ-1494: PostgreSQL's EXTRACT(EPOCH FROM <timestamp>) reads the timestamp as UTC; Trino's
    TO_UNIXTIME reads it in the session's zone unless given one."""
    from provisa.transpiler.transpile import transpile_to_trino

    out = transpile_to_trino(
        "SELECT EXTRACT(EPOCH FROM CAST(a AS TIMESTAMP)) + 1, "
        "CAST(TO_TIMESTAMP(3) AT TIME ZONE 'UTC' AS TIMESTAMP) FROM t",
        generated=False,
    )
    assert "TO_UNIXTIME(WITH_TIMEZONE(CAST(a AS TIMESTAMP), 'UTC'))" in out
    assert "CAST(AT_TIMEZONE(FROM_UNIXTIME(3), 'UTC') AS TIMESTAMP)" in out
    assert transpile_to_trino("SELECT a FROM t", generated=False) == "SELECT a FROM t"


# REQ-1731: an Exasol source is addressed as Exasol stores it -- a lowercase registered name in
# uppercase, as the engine's exasol connector does -- and its rows keep their lowercase names.
@pytest.mark.parametrize(
    ("pg_sql", "exasol_sql"),
    [
        (
            'SELECT "id", "name" FROM "provisa"."widgets" AS "widgets" ORDER BY "id"',
            'SELECT "ID" AS "id", "NAME" AS "name" FROM "PROVISA"."WIDGETS" AS "widgets" '
            'ORDER BY "ID"',
        ),
        (
            'SELECT "w"."id" AS "wid", COUNT(*) AS "n" FROM "s"."widgets" AS "w" '
            'GROUP BY "w"."id" ORDER BY "n"',
            'SELECT "w"."ID" AS "wid", COUNT(*) AS "n" FROM "S"."WIDGETS" AS "w" '
            'GROUP BY "w"."ID" ORDER BY "n"',
        ),
        (
            'WITH "c" AS (SELECT "id" FROM "s"."t") SELECT "c"."id" FROM "c"',
            'WITH "c" AS (SELECT "ID" AS "id" FROM "S"."T") SELECT "c"."id" AS "id" FROM "c"',
        ),
        (
            'SELECT "id" FROM (SELECT "id" FROM "s"."t") AS "q"',
            'SELECT "id" AS "id" FROM (SELECT "ID" AS "id" FROM "S"."T") AS "q"',
        ),
        ('SELECT "Mixed" FROM "S"."T"', 'SELECT "Mixed" FROM "S"."T"'),
        # A statement written without quotes over the governed relation: its references name the
        # relation's quoted lowercase outputs, which Exasol would otherwise read as ID and NAME.
        (
            'SELECT id, name FROM (SELECT "widgets"."ID" AS "id", "widgets"."NAME" AS "name" '
            'FROM "PROVISA"."WIDGETS" AS "widgets") AS widgets ORDER BY id',
            'SELECT "id" AS "id", "name" AS "name" FROM (SELECT "widgets"."ID" AS "id", '
            '"widgets"."NAME" AS "name" FROM "PROVISA"."WIDGETS" AS "widgets") AS widgets '
            'ORDER BY "id"',
        ),
        (
            'SELECT q.id FROM (SELECT "ID" AS "id" FROM "S"."T") AS q',
            'SELECT q."id" AS "id" FROM (SELECT "ID" AS "id" FROM "S"."T") AS q',
        ),
        (
            'WITH c AS (SELECT "ID" AS "id" FROM "S"."T") SELECT id FROM c',
            'WITH c AS (SELECT "ID" AS "id" FROM "S"."T") SELECT "id" AS "id" FROM c',
        ),
        # An output the derived relation names without quotes folds the same way on both sides.
        (
            'SELECT foo FROM (SELECT "A" AS foo FROM "S"."T") AS q',
            'SELECT foo AS "foo" FROM (SELECT "A" AS foo FROM "S"."T") AS q',
        ),
    ],
)
def test_an_exasol_source_is_addressed_as_exasol_stores_it(pg_sql, exasol_sql):
    assert transpile(pg_sql, "exasol", generated=False) == exasol_sql


@pytest.mark.parametrize("engine_kind", ["exasol", "sqlalchemy"])
def test_an_exasol_engine_is_addressed_as_its_tables_are_landed(engine_kind):
    """REQ-1730: the engine's own tables are made in quoted lower case, so its statement names them
    so, whether the client quoted a name or not."""
    landed = 'SELECT "id" FROM "replicas"."items" AS "i" WHERE "i"."name" = \'owl\' ORDER BY "id"'
    for sql in (landed, landed.replace('"', "")):
        assert transpile(sql, "exasol", generated=False, engine_kind=engine_kind) == landed


def test_every_identifier_can_be_quoted_for_a_source_without_its_own_dialect():
    """REQ-1671: SAP HANA has no SQLGlot dialect, so its statements are written as PostgreSQL, and
    it folds an unquoted name to upper case: ``id`` never met the governed relation's ``"id"``."""
    assert transpile(
        'SELECT id FROM (SELECT "w"."ID" AS "id" FROM "SYSTEM"."W" AS "w") AS w ORDER BY id',
        "postgres",
        quote_identifiers=True,
        generated=False,
    ) == (
        'SELECT "id" FROM (SELECT "w"."ID" AS "id" FROM "SYSTEM"."W" AS "w") AS "w" ORDER BY "id"'
    )


def test_a_captured_group_in_a_replacement_is_written_as_trino_names_it():
    # PostgreSQL's \1 in regexp_replace's replacement is Trino's $1. The 'g' flag is every match,
    # which is what Trino's own replaces.
    pg = r"SELECT REGEXP_REPLACE(x, 'a(b)(c)', '\2-\1', 'g') FROM t"
    assert (
        transpile_to_trino(pg, generated=False)
        == "SELECT REGEXP_REPLACE(x, 'a(b)(c)', '$2-$1') AS regexp_replace FROM t"
    )


def test_a_captured_group_of_the_first_match_counts_past_the_text_before_it():
    # With no flag the first match only (function_macros._first_match): the text before the match
    # is group 1 of the form written, so PostgreSQL's \1 is Trino's $2.
    pg = r"SELECT REGEXP_REPLACE(x, 'a(b)(c)', '\2-\1') FROM t"
    assert transpile_to_trino(pg, generated=False) == (
        "SELECT REGEXP_REPLACE(x, '(?s)^(?<before>.*?)(?:a(b)(c))(?<after>.*)$', "
        "'${before}$3-$2${after}') AS regexp_replace FROM t"
    )


def test_a_group_the_pattern_does_not_have_is_empty_in_the_first_match():
    # PostgreSQL's \2 of a pattern of one group is nothing, not the text after the match.
    pg = r"SELECT REGEXP_REPLACE(x, 'a(b)[(]\(', '[\2]') FROM t"
    assert transpile_to_trino(pg, generated=False) == (
        r"SELECT REGEXP_REPLACE(x, '(?s)^(?<before>.*?)(?:a(b)[(]\()(?<after>.*)$', "
        "'${before}[]${after}') AS regexp_replace FROM t"
    )


def test_a_replacement_s_literal_text_stays_literal_beside_a_group():
    # \\ is a backslash and the 1 after it a digit; a $ is a dollar sign.
    pg = r"SELECT REGEXP_REPLACE(x, 'a(b)', '\1$\\1') FROM t"
    assert transpile_to_trino(pg, generated=False) == (
        "SELECT REGEXP_REPLACE(x, '(?s)^(?<before>.*?)(?:a(b))(?<after>.*)$', "
        r"'${before}$2\$\\1${after}') AS regexp_replace FROM t"
    )


def test_a_backslash_and_a_digit_are_literal_when_every_match_is_replaced():
    pg = r"SELECT REGEXP_REPLACE(x, 'a(b)', '\\1\1', 'g') FROM t"
    assert (
        transpile_to_trino(pg, generated=False)
        == r"SELECT REGEXP_REPLACE(x, 'a(b)', '\\1$1') AS regexp_replace FROM t"
    )


@pytest.mark.parametrize(
    "pg",
    [
        r"SELECT REGEXP_REPLACE(x, '(a)\1', '\1') FROM t",  # the pattern's \1 would be the text before
        r"SELECT REGEXP_REPLACE(x, 'a', '\0') FROM t",  # PostgreSQL's \0 names no group
    ],
)
def test_a_first_match_with_no_group_form_is_refused(pg: str):
    with pytest.raises(FunctionRefused, match="regexp_replace"):
        transpile_to_trino(pg, generated=False)


def test_an_empty_array_a_coalesce_falls_back_to_is_typed_by_postgres():
    # collect() of nothing is []: PostgreSQL types no bare ARRAY[], and reads '{}' as the other
    # argument's array type.
    pg = "SELECT COALESCE(ARRAY_AGG(x) FILTER(WHERE NOT x IS NULL), ARRAY[]) FROM t"
    assert transpile(pg, "postgres", generated=False) == (
        "SELECT COALESCE(ARRAY_AGG(x) FILTER(WHERE NOT x IS NULL), '{}') FROM t"
    )


def test_a_json_value_s_size_is_read_by_trino():
    # json_size(x), the size of an item of a list of several types (expr_visitor): a list's
    # items, else a string's characters.
    assert transpile_to_trino("SELECT json_size(x) FROM t", generated=False) == (
        "SELECT COALESCE(JSON_ARRAY_LENGTH(x), LENGTH(JSON_EXTRACT_SCALAR(x, '$'))) FROM t"
    )


def test_a_json_value_s_place_in_order_is_read_by_trino():
    # json_order_key(x): its kind's rank (map 0, node 1, relationship 2, list 3, path 4, string 5,
    # boolean 6, number 7 -- openCypher's orderability), its number, then its text with a list's
    # end first (expr_visitor). An object's rank reads the keys a node, a relationship and a path
    # are recognised by (REQ-2167); golden re-captured for that, the other ranks are unchanged.
    assert transpile_to_trino("SELECT json_order_key(x) FROM t", generated=False) == (
        "SELECT ROW(CASE SUBSTR(JSON_FORMAT(x), 1, 1) WHEN '{' THEN CASE"
        " WHEN NOT JSON_EXTRACT(x, '$.nodes') IS NULL AND NOT JSON_EXTRACT(x, '$.edges') IS NULL"
        " THEN 4 WHEN NOT JSON_EXTRACT(x, '$.type') IS NULL"
        " AND NOT JSON_EXTRACT(x, '$.startNode') IS NULL"
        " AND NOT JSON_EXTRACT(x, '$.endNode') IS NULL THEN 2"
        " WHEN (NOT JSON_EXTRACT(x, '$.id') IS NULL AND NOT JSON_EXTRACT(x, '$.label') IS NULL"
        " AND NOT JSON_EXTRACT(x, '$.properties') IS NULL)"
        " AND JSON_EXTRACT(x, '$.startNode') IS NULL THEN 1 ELSE 0 END"
        " WHEN '[' THEN 3 WHEN '\"' THEN 5 WHEN 't' THEN 6 WHEN 'f' THEN 6 ELSE 7 END,"
        " TRY_CAST(x AS DOUBLE), REPLACE(JSON_FORMAT(x), ']', CHR(1))) FROM t"
    )


def test_a_range_s_computed_step_fails_on_trino_at_zero():
    # range_step(s): Trino's fail where the step is 0 (expr_visitor), marked as Provisa's own.
    raised = raised_text("22023", "range() takes a step other than 0")
    assert transpile_to_trino("SELECT SEQUENCE(2, 8, RANGE_STEP(s)) FROM t", generated=False) == (
        f"SELECT SEQUENCE(2, 8, CASE WHEN s = 0 THEN FAIL('{raised}') ELSE s END) FROM t"
    )


class TestDirectPostgresJson:
    """A statement sent DIRECT to a PostgreSQL source (the meta domain's control plane among them)
    builds its JSON values as json. PostgreSQL types JSON_OBJECT(...) as jsonb when any argument is
    jsonb and as json otherwise, so a Cypher node union whose arms read jsonb columns in some
    labels and none in others was refused: "UNION could not convert type jsonb to json"."""

    UNION = (
        "SELECT JSON_OBJECT('id': d.id, 'properties': JSON_OBJECT('name': d.name)) AS __node "
        "FROM domains AS d UNION ALL "
        "SELECT JSON_OBJECT('id': r.id, 'properties': JSON_OBJECT('capabilities': r.capabilities)) "
        "AS __node FROM roles AS r"
    )

    def test_postgres_arms_are_built_as_json(self):
        out = transpile(self.UNION, "postgres", generated=False, json_build_object=True)
        assert out.upper().count("JSON_BUILD_OBJECT") == 4
        assert "JSON_OBJECT(" not in out.upper()

    def test_another_dialect_refuses_postgresql_s_form(self):
        with pytest.raises(ValueError, match="json_build_object is PostgreSQL's"):
            transpile('SELECT "id" FROM "orders"', "mysql", generated=False, json_build_object=True)


_JSON_ITEMS_UNWIND = "SELECT t FROM s CROSS JOIN UNNEST(json_items(s.tag)) AS _uw0(t)"


def test_a_json_values_items_are_read_by_each_engine():
    # json_items(x), an UNWIND of a property held as JSON (translator, REQ-2176): a list's items,
    # any other value a list of itself, null an empty list.
    assert transpile_to_trino(_JSON_ITEMS_UNWIND, generated=False) == (
        "SELECT t FROM s CROSS JOIN UNNEST(CASE WHEN (s.tag) IS NULL"
        " THEN CAST(ARRAY[] AS ARRAY(JSON)) WHEN NOT JSON_ARRAY_LENGTH((s.tag)) IS NULL"
        " THEN CAST((s.tag) AS ARRAY(JSON)) ELSE ARRAY[(s.tag)] END) AS _uw0(t)"
    )
    assert transpile(_JSON_ITEMS_UNWIND, "postgres", generated=False) == (
        "SELECT t FROM s CROSS JOIN UNNEST(ARRAY(SELECT JSON_ARRAY_ELEMENTS(CASE"
        " WHEN JSON_TYPEOF((CAST(CAST(s.tag AS TEXT) AS JSON))) = 'array'"
        " THEN (CAST(CAST(s.tag AS TEXT) AS JSON))"
        " ELSE JSON_BUILD_ARRAY((CAST(CAST(s.tag AS TEXT) AS JSON))) END)"
        " WHERE NOT (CAST(CAST(s.tag AS TEXT) AS JSON)) IS NULL)) AS _uw0(t)"
    )


def test_a_json_values_items_are_unwound_by_duckdb():
    import duckdb

    con = duckdb.connect()
    con.execute("CREATE TABLE s (id INTEGER, tag JSON)")
    con.execute("""INSERT INTO s VALUES (1, '["x", "y"]'), (2, '"z"'), (3, NULL)""")
    sql = transpile_to_duckdb(
        "SELECT id, t FROM s CROSS JOIN UNNEST(json_items(s.tag)) AS _uw0(t) ORDER BY id, t",
        generated=False,
    )
    assert con.execute(sql).fetchall() == [(1, '"x"'), (1, '"y"'), (2, '"z"')]
