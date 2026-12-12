# Copyright (c) 2026 Kenneth Stott
# Canary: 0d6f3c1e-58a4-4c2b-9e77-2b1f9a6c4d80
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2320: one rule table for JSON operations. The same statement runs on PostgreSQL (the
session's embedded server) and on DuckDB, and selects the same rows; a typed extraction short of
the column's depth is refused when it is compiled; a value compared with or written into a natively
nested column is cast into the column's own type. Trino's answers are
tests/integration/test_json_rules_trino.py's."""

# Requirements: REQ-2320, REQ-1965

from __future__ import annotations

import psycopg
import pytest

from provisa.core.json_refusal import JsonPathNotScalar
from provisa.federation import duckdb_extensions, duckdb_pg_functions
from provisa.transpiler.function_macros import FunctionRefused
from provisa.transpiler.native_json import NativeJsonUnsupported, NestedColumn, strip_native_json
from provisa.transpiler.transpile import transpile, transpile_to_duckdb
from tests.sql_text import mark_native_nested_reads

pytestmark = pytest.mark.unit

_PG = {
    "tags": NestedColumn("varchar[]", 1, "text", "postgresql"),
    "nums": NestedColumn("integer[]", 1, "integer", "postgresql"),
    "amounts": NestedColumn("numeric(10,2)[]", 1, "numeric(10,2)", "postgresql"),
    "ship_to": NestedColumn("rules.addr", 0, None, "postgresql"),
}
_DUCK = {
    "tags": NestedColumn("varchar[]", 1, "text", "duckdb"),
    "nums": NestedColumn("integer[]", 1, "integer", "duckdb"),
    "amounts": NestedColumn("decimal(10,2)[]", 1, "numeric(10,2)", "duckdb"),
    "ship_to": NestedColumn("struct(city varchar, zip varchar)", 0, None, "duckdb"),
    "grid": NestedColumn("integer[][]", 2, "integer", "duckdb"),
}
_TRINO = {
    "tags": NestedColumn("array(varchar)", 1, "text", "trino"),
    "nums": NestedColumn("array(integer)", 1, "integer", "trino"),
    "ship_to": NestedColumn("row(city varchar, zip varchar)", 0, None, "trino"),
    "grid": NestedColumn("array(array(integer))", 2, "integer", "trino"),
}


def _nested(columns):
    return {("rules", "o"): columns}


# id, tags, nums, amounts, ship_to (city, zip), doc
_ROWS = [
    (1, "['a','b']", "[1,2]", "[1.50,2]", ("x", "1"), '{"a":"x","n":1.5,"l":[1,2,3],"z":null}'),
    (2, "['a']", "[5]", "[2.25]", ("y", "2"), '{"a":"y","n":7,"o":{"k":1}}'),
    (3, "['b',NULL]", "[3,NULL]", "[NULL]", ("x", "1"), '{"a":{"b":1},"l":[2]}'),
    (4, "[]", "[]", "[]", (None, None), "{}"),
    (5, None, None, None, None, None),
]


@pytest.fixture(scope="module")
def engines(embedded_postgres):
    duck = duckdb_extensions.connect()
    duckdb_pg_functions.register(duck)
    duck.execute("CREATE SCHEMA rules")
    duck.execute(
        "CREATE TABLE rules.o (id INTEGER, tags VARCHAR[], nums INTEGER[], amounts DECIMAL(10,2)[],"
        " ship_to STRUCT(city VARCHAR, zip VARCHAR), doc JSON)"
    )
    with psycopg.connect(embedded_postgres.dsn(), autocommit=True) as pg:
        pg.execute("DROP SCHEMA IF EXISTS rules CASCADE")
        pg.execute("CREATE SCHEMA rules")
        pg.execute("CREATE TYPE rules.addr AS (city varchar, zip varchar)")
        pg.execute(
            "CREATE TABLE rules.o (id int, tags varchar[], nums int[], amounts numeric(10,2)[], "
            "ship_to rules.addr, doc jsonb)"
        )
        for row_id, tags, nums, amounts, ship_to, doc in _ROWS:

            def array(text, to):
                return "NULL" if text is None else f"CAST(ARRAY{text} AS {to})"

            held = "NULL" if doc is None else f"'{doc}'"
            address = (
                "NULL"
                if ship_to is None
                else "ROW({}, {})".format(*("NULL" if v is None else f"'{v}'" for v in ship_to))
            )
            pg.execute(
                f"INSERT INTO rules.o VALUES ({row_id}, {array(tags, 'varchar[]')}, "
                f"{array(nums, 'int[]')}, {array(amounts, 'numeric(10,2)[]')}, {address}, {held})"
            )
            duck.execute(
                f"INSERT INTO rules.o VALUES ({row_id}, {tags or 'NULL'}, {nums or 'NULL'}, "
                f"{amounts or 'NULL'}, {address}, {held})"
            )
        yield pg, duck
        pg.execute("DROP SCHEMA rules CASCADE")
    duck.close()


_WHERE = [
    ("o.tags = ARRAY['a','b']", [1]),
    ("o.tags <> ARRAY['a','b']", [2, 3, 4]),
    ("o.tags = '{a,b}'", [1]),
    ('o.tags = \'["a", "b"]\'::jsonb', [1]),  # the JSON value, cast into the column's type
    ("o.tags = '[\"a\"]'", [2]),
    ("o.tags @> ARRAY['a']", [1, 2]),
    ("o.tags <@ ARRAY['a']", [2, 4]),
    ("o.tags && ARRAY['a','z']", [1, 2]),
    ("o.tags @> '[\"a\"]'::jsonb", [1, 2]),
    ("'a' = ANY(o.tags)", [1, 2]),
    ("3 > ANY(o.nums)", [1]),
    ("3 > ALL(o.nums)", [1, 4]),
    ("o.tags[1] = 'a'", [1, 2]),
    ("o.tags[0] IS NULL", [1, 2, 3, 4, 5]),
    ("o.nums[2] = 2", [1]),
    ("o.nums[9] IS NULL", [1, 2, 3, 4, 5]),
    ("cardinality(o.tags) = 2", [1, 3]),
    ("array_length(o.tags, 1) = 1", [2]),
    ("o.tags || ARRAY['b'] = ARRAY['a','b']", [2]),
    ("o.tags ->> 0 = 'a'", [1, 2]),
    ("JSON_VALUE(o.tags, '$[0]') = 'a'", [1, 2]),
    ("JSON_VALUE(o.nums, '$[0]') > 2", [2, 3]),
    ("JSON_VALUE(o.amounts, '$[0]') = 1.5", [1]),
    ("JSON_EXISTS(o.tags, '$[*] ? (@ == $v)' PASSING 'a' AS v)", [1, 2]),
    ("JSON_EXISTS(o.amounts, '$[*] ? (@ == 2.25)')", [2]),
    ("JSON_EXISTS(o.tags, '$[*] ? (@ == \"b\")')", [1, 3]),
    ('o.ship_to = \'{"city": "x", "zip": "1"}\'', [1, 3]),
    ("o.ship_to ->> 'city' = 'y'", [2]),
    ("EXISTS (SELECT 1 FROM unnest(o.tags) AS e(v) WHERE e.v = 'b')", [1, 3]),
    ("o.doc ->> 'a' = 'x'", [1]),
    ("JSON_VALUE(o.doc, '$.a') = 'x'", [1]),
    ("JSON_VALUE(o.doc, '$.a') IS NULL", [3, 4, 5]),  # an object is no scalar
    ("JSON_VALUE(o.doc, '$.n' RETURNING numeric(5,2)) = 1.5", [1]),
    ("JSON_VALUE(o.doc, '$.n' RETURNING int) = 7", [2]),
    ("JSON_VALUE(o.doc, '$.n' RETURNING int) IS NULL", [1, 3, 4, 5]),  # 1.5 is no integer
    ("JSON_VALUE(o.doc, '$.q' DEFAULT 'none' ON EMPTY) = 'none'", [1, 2, 3, 4]),
    ("JSON_VALUE(o.doc, '$.a' DEFAULT 'bad' ON ERROR) = 'bad'", [3]),
    ("JSON_VALUE(o.doc, '$.l[*]') IS NULL", [1, 2, 4, 5]),  # several items are no scalar
    ("JSON_QUERY(o.doc, '$.o') ->> 'k' = '1'", [2]),
    ("JSON_QUERY(o.doc, '$.l[*]' WITH WRAPPER) IS NOT NULL", [1, 3]),
    ("JSON_EXISTS(o.doc, '$.l[*] ? (@ == $v)' PASSING 2 AS v)", [1, 3]),
    ("NOT JSON_EXISTS(o.doc, '$.l')", [2, 4]),
]


def _statement(where: str) -> str:
    return f'SELECT "o"."id" FROM "rules"."o" AS "o" WHERE {where} ORDER BY "o"."id"'


@pytest.mark.parametrize(("where", "ids"), _WHERE)
def test_one_statement_selects_the_same_rows_on_each_engine(engines, where, ids):
    pg, duck = engines
    on_pg = transpile(
        mark_native_nested_reads(_statement(where), _nested(_PG)), "postgres", generated=False
    )
    on_duck = transpile_to_duckdb(
        mark_native_nested_reads(_statement(where), _nested(_DUCK)), generated=False
    )
    assert [r[0] for r in pg.execute(on_pg).fetchall()] == ids, on_pg
    assert [r[0] for r in duck.execute(on_duck).fetchall()] == ids, on_duck


@pytest.mark.parametrize(
    "where", [w for w, _ in _WHERE if "ship_to" not in w and "amounts" not in w]
)
def test_a_replica_that_holds_the_column_as_json_selects_the_same_rows(engines, where):
    import sqlglot

    _, duck = engines
    duck.execute("CREATE SCHEMA IF NOT EXISTS held")
    duck.execute(
        "CREATE OR REPLACE TABLE held.o AS SELECT id, to_json(tags) AS tags, to_json(nums) AS nums, "
        "doc FROM rules.o"
    )
    tree = sqlglot.parse_one(
        mark_native_nested_reads(_statement(where), _nested(_PG)), dialect="postgres"
    )
    strip_native_json(tree, lambda _column: True)
    said = tree.sql("postgres").replace('"rules"."o"', '"held"."o"')
    ids = dict(_WHERE)[where]
    sql = transpile_to_duckdb(said, generated=False)
    assert [r[0] for r in duck.execute(sql).fetchall()] == ids, sql


@pytest.mark.parametrize(
    ("expression", "steps"),
    [
        ("JSON_VALUE(o.grid, '$[0]')", 1),
        ("JSON_VALUE(o.grid, '$' RETURNING int)", 0),
        ("CAST(o.grid ->> 0 AS int)", 1),
        ("CAST(o.grid #>> '{0}' AS int)", 1),
        ("o.grid[1]", 1),
    ],
)
def test_a_typed_extraction_short_of_the_depth_is_refused(expression, steps):
    with pytest.raises(JsonPathNotScalar) as refused:
        mark_native_nested_reads(f'SELECT {expression} FROM "rules"."o" AS o', _nested(_DUCK))
    assert refused.value.code == "query.json_path_not_scalar"
    assert refused.value.params == {"column": "grid", "depth": "2", "steps": str(steps)}


def test_a_short_extraction_through_a_governed_relation_is_refused():
    with pytest.raises(JsonPathNotScalar):
        mark_native_nested_reads(
            'SELECT JSON_VALUE(o.grid, \'$[0]\') FROM (SELECT t.id, t.grid FROM "rules"."o" AS t) AS o',
            _nested(_DUCK),
        )


@pytest.mark.parametrize(
    ("expression", "answer"),
    [
        ("JSON_VALUE(o.grid, '$[0][1]')", 2),
        ("CAST(o.grid -> 0 ->> 1 AS int)", 2),
        ("o.grid[1][2]", 2),
        ("o.grid ->> 0", "[1,2]"),  # ->> names no type
        ("JSON_QUERY(o.grid, '$[0]')", "[1,2]"),
    ],
)
def test_an_extraction_of_the_whole_depth_is_answered(engines, expression, answer):
    _, duck = engines
    duck.execute("CREATE OR REPLACE TABLE rules.g AS SELECT [[1, 2], [3]] AS grid")
    sql = transpile_to_duckdb(
        mark_native_nested_reads(
            f'SELECT {expression} AS v FROM "rules"."g" AS o',
            {("rules", "g"): {"grid": _DUCK["grid"]}},
        ),
        generated=False,
    )
    assert duck.execute(sql).fetchone() == (answer,)


@pytest.mark.parametrize(
    ("columns", "dialect", "written"),
    [
        (_PG, "postgres", "o.tags = CAST(ARRAY['a'] AS VARCHAR[])"),
        (_PG, "duckdb", "o.tags = CAST(['a'] AS TEXT[])"),
        (_TRINO, "trino", "CAST(ARRAY['a'] AS ARRAY(VARCHAR))"),
    ],
)
def test_the_value_takes_the_columns_type_and_the_column_stays_bare(columns, dialect, written):
    sql = transpile(
        mark_native_nested_reads(
            'SELECT o.id FROM "rules"."o" AS o WHERE o.tags = ARRAY[\'a\']', _nested(columns)
        ),
        dialect,
        generated=False,
    )
    assert written in sql
    assert "JSON" not in sql.upper()


def test_a_governed_relation_is_compared_by_its_array(engines):
    _, duck = engines
    sql = transpile_to_duckdb(
        mark_native_nested_reads(
            'SELECT o.id FROM (SELECT s.id, s.tags FROM (SELECT t.id, t.tags FROM "rules"."o" AS t)'
            " AS s) AS o WHERE o.tags = ARRAY['a']",
            _nested(_DUCK),
        ),
        generated=False,
    )
    assert duck.execute(sql).fetchall() == [(2,)]


# --- writes -----------------------------------------------------------------------------------


def test_a_json_value_is_written_as_the_columns_type(engines):
    pg, duck = engines
    statement = (
        'INSERT INTO "rules"."o" (id, tags, nums, ship_to, doc) VALUES '
        '(9, \'["p",null]\', \'[4,5]\', \'{"city":"q","zip":"7"}\', \'{}\')'
    )
    update = 'UPDATE "rules"."o" SET tags = \'["r"]\', amounts = \'["1.10"]\' WHERE id = 9'
    read = "SELECT tags, nums, amounts FROM rules.o WHERE id = 9"
    written = "SELECT (ship_to).city FROM rules.o WHERE id = 9"
    try:
        pg.execute(
            transpile(
                mark_native_nested_reads(statement, _nested(_PG)), "postgres", generated=False
            )
        )
        duck.execute(
            transpile_to_duckdb(
                mark_native_nested_reads(statement, _nested(_DUCK)), generated=False
            )
        )
        assert pg.execute(read).fetchone() == (["p", None], [4, 5], None)
        assert duck.execute(read).fetchone() == (["p", None], [4, 5], None)
        pg.execute(
            transpile(mark_native_nested_reads(update, _nested(_PG)), "postgres", generated=False)
        )
        duck.execute(
            transpile_to_duckdb(mark_native_nested_reads(update, _nested(_DUCK)), generated=False)
        )
        assert [str(v) for v in pg.execute(read).fetchone()[2]] == ["1.10"]
        assert [str(v) for v in duck.execute(read).fetchone()[2]] == ["1.10"]
        assert pg.execute(written).fetchone() == duck.execute(written).fetchone() == ("q",)
    finally:
        pg.execute("DELETE FROM rules.o WHERE id = 9")
        duck.execute("DELETE FROM rules.o WHERE id = 9")


# --- Trino's form -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("said", "written"),
    [
        ("JSON_VALUE(doc, '$.a')", "'lax $.a'"),
        ("JSON_VALUE(doc, 'lax $.a')", "'lax $.a'"),
        ("JSON_EXISTS(doc, ' strict $.a')", "' strict $.a'"),
        ("JSON_QUERY(doc, '$.lax')", "'lax $.lax'"),
        ("JSON_EXISTS(doc, '$[*] ? (@ == $V)' PASSING 2 AS \"V\")", 'PASSING 2 AS "V"'),
    ],
)
def test_trinos_path_states_its_mode(said, written):
    sql = transpile(f"SELECT {said} FROM t", "trino", generated=False)
    assert written in sql


# --- refused by name ----------------------------------------------------------------------------


def test_a_backend_with_no_row_is_refused_by_name():
    with pytest.raises(FunctionRefused, match="json_value"):
        transpile("SELECT JSON_VALUE(doc, '$.a') FROM t", "clickhouse", generated=False)


def test_a_write_a_backend_has_no_cast_for_is_refused_by_name():
    nested = _nested({"tags": NestedColumn("varchar[]", 1, "text", "postgresql")})
    sql = mark_native_nested_reads(
        'INSERT INTO "rules"."o" (id, tags) VALUES (1, \'["a"]\')', nested
    )
    with pytest.raises(NativeJsonUnsupported) as refused:
        transpile(sql, "mysql", generated=False)
    assert refused.value.code == "query.json_operation_unsupported"
    assert refused.value.params["operation"] == "from_json"


def test_an_array_of_an_enum_is_written_from_json(engines):
    pg, _ = engines
    nested = {("rules", "m"): {"moods": NestedColumn("rules.mood[]", 0, None, "postgresql")}}
    pg.execute("CREATE TYPE rules.mood AS ENUM ('sad', 'ok')")
    pg.execute("CREATE TABLE rules.m (moods rules.mood[])")
    said = mark_native_nested_reads(
        'INSERT INTO "rules"."m" (moods) VALUES (\'["ok","sad"]\')', nested
    )
    pg.execute(transpile(said, "postgres", generated=False))
    assert pg.execute("SELECT CAST(moods AS text[]) FROM rules.m").fetchone() == (["ok", "sad"],)
