# Copyright (c) 2026 Kenneth Stott
# Canary: 8d4f2a61-c3e7-4b95-9f10-6a2e7b5c0d34
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-913 (amended 2026-12-04, BIND STYLE AT THE ONE RENDER): the transpiler writes each
parameter node in the target driver's bind style at the one render, and the wrappers a driver
runs a statement in are tree wrappers applied before it.

Each driver's statement is written on the tree (``transpile_bound``): its text and its values in
the order the driver binds them. The drivers keep no text rewrite (amended 2026-12-04, ORDER AND
NATIVE STATEMENTS): a ``$1`` inside a string literal or a comment is text, never a placeholder."""

# Requirements: REQ-913

from __future__ import annotations

from types import SimpleNamespace
from datetime import date
from typing import Any

import oracledb  # pyright: ignore[reportMissingImports]
import pytest
import sqlglot
import sqlglot.expressions as exp

from provisa.compiler.params import ParametersDoNotFit
from provisa.executor import trino_write
from provisa.executor.drivers.oracle_arrow import _CAST_IN_DATABASE
from provisa.executor.trino_flight import render_param
from provisa.federation.clickhouse_runtime import _parameter_type
from provisa.transpiler import bind_style
from provisa.transpiler.bind_style import BindStyle, BoundStatement
from provisa.transpiler.function_macros import FunctionRefused
from provisa.transpiler.transpile import lowered_statement, transpile, transpile_bound
from tests.bound_statements import authored

#: A WITH clause the generator writes after the body it heads, a ``$N`` used twice and out of
#: order, a literal ``%`` and a modulo (a formatting driver's escape), a colon in a string
#: (SQLAlchemy's), and a value of each kind.
STATEMENT = (
    "WITH x AS (SELECT a, b FROM t WHERE a = $2) "
    "SELECT a % 2 AS m, b FROM x JOIN u ON u.k = $1 "
    "WHERE b LIKE 'a%:z' AND x.a <> $3 AND x.b = $2 ORDER BY a LIMIT 5"
)
VALUES: list[Any] = [10, "it's", 2.5]


#: The statement as the Trino client runs it with VALUES (``EXECUTE IMMEDIATE ... USING``): each
#: parameter ``?`` in the order the text holds it, its value a literal of the client's.
_TRINO_IMMEDIATE = (
    "EXECUTE IMMEDIATE 'WITH x AS (SELECT a, b FROM t WHERE a = ?) SELECT a % 2 AS m, b FROM x "
    "JOIN u ON u.k = ? WHERE b LIKE ''a%:z'' ESCAPE ''\\'' AND x.a <> ? AND x.b = ? ORDER BY a "
    "LIMIT 5' USING 'it''s',10,DOUBLE '2.5','it''s'"
)


_CH_TYPED = bind_style.clickhouse_typed(_parameter_type)
_SNOWFLAKE_TEXT = (
    'WITH "x" AS (SELECT "a", "b" FROM "t" WHERE "a" = :p2) SELECT "a" % 2 AS "m", "b" FROM "x" '
    'JOIN "u" ON "u"."k" = :p1 WHERE "b" LIKE \'a%\\:z\' AND "x"."a" <> :p3 AND "x"."b" = :p2 '
    'ORDER BY "a" LIMIT 5'
)
_PERCENT_NAMED = (
    "WITH x AS (SELECT a, b FROM t WHERE a = %(p2)s) SELECT a %% 2 AS m, b FROM x JOIN u ON "
    "u.k = %(p1)s WHERE b LIKE 'a%%:z' AND x.a <> %(p3)s AND x.b = %(p2)s ORDER BY a LIMIT 5"
)
_BY_NUMBER = (10, "it's", 2.5)
_BY_OCCURRENCE = ("it's", 10, 2.5, "it's")

#: Each driver: its dialect, its bind style, and the statement written for it with VALUES.
DRIVERS: list[tuple[str, str, BindStyle, str, tuple[Any, ...]]] = [
    ("psycopg", "postgres", bind_style.PYFORMAT, _PERCENT_NAMED, _BY_NUMBER),
    ("pyathena", "athena", bind_style.PYFORMAT, _PERCENT_NAMED, _BY_NUMBER),
    (
        "sqlalchemy",
        "postgres",
        bind_style.NAMED,
        "WITH x AS (SELECT a, b FROM t WHERE a = :p2) SELECT a % 2 AS m, b FROM x JOIN u ON "
        "u.k = :p1 WHERE b LIKE 'a%\\:z' AND x.a <> :p3 AND x.b = :p2 ORDER BY a LIMIT 5",
        _BY_NUMBER,
    ),
    ("sqlalchemy-snowflake", "snowflake", bind_style.NAMED, _SNOWFLAKE_TEXT, _BY_NUMBER),
    # clickhouse-connect formats the statement with Python's % when values are sent: the
    # literal % is doubled, as for psycopg.
    ("clickhouse-connect", "clickhouse", bind_style.CLICKHOUSE_CONNECT, _PERCENT_NAMED, _BY_NUMBER),
    (
        "clickhouse-server",
        "clickhouse",
        _CH_TYPED,
        "WITH x AS (SELECT a, b FROM t WHERE a = {p2:String}) SELECT a % 2 AS m, b FROM x JOIN u "
        "ON u.k = {p1:Int64} WHERE b LIKE 'a%:z' AND x.a <> {p3:Float64} AND x.b = {p2:String} "
        "ORDER BY a LIMIT 5",
        _BY_NUMBER,
    ),
    (
        "pyodbc",
        "tsql",
        bind_style.QMARK,
        "WITH x AS (SELECT a AS a, b AS b FROM t WHERE a = ?) SELECT TOP 5 a % 2 AS m, b FROM x "
        "JOIN u ON u.k = ? WHERE b LIKE 'a%:z' AND x.a <> ? AND x.b = ? ORDER BY CASE WHEN a IS "
        "NULL THEN 1 ELSE 0 END, a",
        _BY_OCCURRENCE,
    ),
    (
        "trino",
        "trino",
        bind_style.QMARK,
        "WITH x AS (SELECT a, b FROM t WHERE a = ?) SELECT a % 2 AS m, b FROM x JOIN u ON u.k = ? "
        "WHERE b LIKE 'a%:z' ESCAPE '\\' AND x.a <> ? AND x.b = ? ORDER BY a LIMIT 5",
        _BY_OCCURRENCE,
    ),
    (
        "mysql",
        "mysql",
        bind_style.FORMAT,
        "WITH x AS (SELECT a, b FROM t WHERE a = %s) SELECT a %% 2 AS m, b FROM x JOIN u ON "
        "u.k = %s WHERE b LIKE 'a%%:z' AND x.a <> %s AND x.b = %s ORDER BY CASE WHEN a IS NULL "
        "THEN 1 ELSE 0 END, a LIMIT 5",
        _BY_OCCURRENCE,
    ),
    (
        "oracledb",
        "oracle",
        bind_style.NUMERIC,
        'WITH "x" AS (SELECT "a", "b" FROM "t" WHERE "a" = :1) SELECT MOD("a", 2) AS "m", "b" '
        'FROM "x" JOIN "u" ON "u"."k" = :2 WHERE "b" LIKE \'a%:z\' AND "x"."a" <> :3 AND '
        '"x"."b" = :4 ORDER BY "a" FETCH FIRST 5 ROWS ONLY',
        _BY_OCCURRENCE,
    ),
    (
        "duckdb",
        "duckdb",
        bind_style.DOLLAR,
        "WITH x AS (SELECT a, b FROM t WHERE a = $2) SELECT a % 2 AS m, b FROM x JOIN u ON "
        "u.k = $1 WHERE b LIKE 'a%:z' ESCAPE '\\' AND x.a <> $3 AND x.b = $2 ORDER BY a LIMIT 5",
        _BY_NUMBER,
    ),
    (
        "databricks",
        "databricks",
        bind_style.DATABRICKS,
        "WITH x AS (SELECT a, b FROM t WHERE a = ?) SELECT a % 2 AS m, b FROM x JOIN u ON "
        "u.k = ? WHERE b LIKE 'a%:z' AND x.a <> ? AND x.b = ? ORDER BY a NULLS LAST LIMIT 5",
        _BY_OCCURRENCE,
    ),
    (
        "bigquery",
        "bigquery",
        bind_style.BIGQUERY,
        "WITH x AS (SELECT a, b FROM t WHERE a = @p2) SELECT MOD(a, 2) AS m, b FROM x JOIN u ON "
        "u.k = @p1 WHERE b LIKE 'a%:z' AND x.a <> @p3 AND x.b = @p2 ORDER BY a NULLS LAST LIMIT 5",
        _BY_NUMBER,
    ),
]


def _tree(sql: str = STATEMENT) -> exp.Expr:
    return sqlglot.parse_one(sql, read="postgres")


def _text(dialect: str, sql: str = STATEMENT) -> str:
    return transpile(_tree(sql), dialect, generated=False)


def _bound(
    dialect: str, style: BindStyle, values: list[Any], sql: str = STATEMENT, **kw: Any
) -> BoundStatement:
    return transpile_bound(_tree(sql), dialect, style, values, generated=False, **kw)


@pytest.mark.parametrize(
    ("dialect", "style", "text", "values"),
    [d[1:] for d in DRIVERS],
    ids=[d[0] for d in DRIVERS],
)
def test_the_statement_is_written_for_each_drivers_bind_style(
    dialect: str, style: BindStyle, text: str, values: tuple[Any, ...]
) -> None:
    bound = _bound(dialect, style, VALUES)
    assert bound.text == text
    assert bound.values == values
    assert bound.args(style) == (text, bound.parameters)


@pytest.mark.parametrize(
    ("said", "written"),
    [
        ("a = ANY($1)", "(a IN UNNEST(@p1))"),
        ("a <> ALL($1)", "(NOT a IN UNNEST(@p1))"),
        ("a <> ALL($1) IS NULL", "(NOT a IN UNNEST(@p1)) IS NULL"),
        ("a = ANY($1::text[])", "(a IN UNNEST(CAST(@p1 AS ARRAY<STRING>)))"),
        ("a <> ALL(ARRAY['x', 'y'])", "(NOT a IN ('x', 'y'))"),
        ("a = ANY(ARRAY[]::text[])", "FALSE"),
        (
            "a > ALL(ARRAY['1', NULL]::int[])",
            "(a > CAST('1' AS INT64) AND a > CAST(NULL AS INT64))",
        ),
        ("a > ANY(ARRAY[1, NULL])", "(a > 1 OR CAST(NULL AS BOOL))"),
        ("a < SOME(VALUES (1), (2))", "(a < 1 OR a < 2)"),
        ("a = ANY('{x,\"y,z\",NULL}')", "(a IN ('x', 'y,z', NULL))"),
        ("a = ANY('{1,2}'::int[])", "(a IN (CAST('1' AS INT64), CAST('2' AS INT64)))"),
        ("a::int = ANY('{1}')", "(CAST(a AS INT64) IN (CAST('1' AS INT64)))"),
        ("MAX(a) > ANY(ARRAY[1, 2])", "(MAX(a) > 1 OR MAX(a) > 2)"),
        ("a = ANY(NULL::text[])", "CAST(NULL AS BOOL)"),
        ("$1 = ANY(tags)", "CASE WHEN NOT tags IS NULL THEN @p1 IN UNNEST(tags) END"),
        ("a = ANY(SELECT b FROM u)", "(a IN (SELECT b FROM u))"),
        ("a <> ALL(SELECT b FROM u)", "(NOT a IN (SELECT b FROM u))"),
        ("a = ANY(ARRAY(SELECT b FROM u))", "(a IN (SELECT b FROM u))"),
        (
            "a > ANY($1)",
            "(SELECT CASE WHEN LOGICAL_OR(_held) THEN TRUE WHEN COUNT(_held) = COUNT(*) THEN FALSE "
            "END FROM (SELECT a > _element AS _held FROM UNNEST(@p1) AS _element))",
        ),
        (
            "a = ALL(SELECT b FROM u)",
            "(SELECT CASE WHEN NOT LOGICAL_AND(_held) THEN FALSE WHEN COUNT(_held) = COUNT(*) THEN "
            "TRUE END FROM (SELECT a = _element AS _held FROM UNNEST(ARRAY(SELECT b FROM u)) AS "
            "_element))",
        ),
    ],
)
def test_bigquery_reads_a_quantified_comparison_in_a_form_it_has(said: str, written: str) -> None:
    """REQ-913, REQ-2236: BigQuery compares with no ANY or ALL, so each is written as a membership
    or as the comparisons with its elements; a computed list that is null, which ``UNNEST`` reads
    as an empty one, answers null, as PostgreSQL does."""
    bound = _bound("bigquery", bind_style.BIGQUERY, [["x"]], f"SELECT 1 FROM t WHERE {said}")
    assert bound.text == f"SELECT 1 FROM t WHERE {written}"


@pytest.mark.parametrize(
    ("value", "any_of", "all_of"),
    [
        (None, "CAST(NULL AS BOOL)", "CAST(NULL AS BOOL)"),
        ([], "FALSE", "TRUE"),
        ([None], "CAST(NULL AS BOOL)", "CAST(NULL AS BOOL)"),
    ],
)
@pytest.mark.parametrize("listed", ["$1", "$1::int[]"])
@pytest.mark.parametrize("kept", [False, True])
def test_bigquery_is_told_the_answer_of_a_list_bound_to_no_value(
    value: object, any_of: str, all_of: str, listed: str, kept: bool
) -> None:
    """REQ-913: a list bound to a null, to none or to nulls names no type BigQuery could compare
    by; the statement says PostgreSQL's answer of it, and one kept reads its next list."""
    sql = f"SELECT a = ANY({listed}), NOT a > ALL({listed}) FROM t WHERE b = $2"
    if kept:
        lowered = lowered_statement(_tree(sql), "bigquery", generated=False)
        before = lowered.bound(bind_style.BIGQUERY, [[1], 2]).text
        bound = lowered.bound(bind_style.BIGQUERY, [value, 2])
        assert lowered.bound(bind_style.BIGQUERY, [[1], 2]).text == before
        assert "UNNEST" in before
    else:
        bound = _bound("bigquery", bind_style.BIGQUERY, [value, 2], sql)
    assert bound.text == f"SELECT {any_of}, NOT {all_of} FROM t WHERE b = @p2"
    assert bound.parameters == {"p1": value, "p2": 2}


@pytest.mark.parametrize("said", ["MAX(a) > ANY($1)", "ROW_NUMBER() OVER () = ALL($1)"])
def test_bigquery_refuses_by_name_an_aggregate_compared_with_a_list(said: str) -> None:
    """REQ-2236: in the subquery that counts the comparisons it would be of the list's elements."""
    with pytest.raises(FunctionRefused, match="ANY or ALL has no form on BigQuery") as refused:
        _bound("bigquery", bind_style.BIGQUERY, [[1]], f"SELECT {said} FROM t")
    assert refused.value.sqlstate == "0A000"


@pytest.mark.parametrize(
    ("dialect", "style", "said", "written"),
    [
        ("duckdb", bind_style.DIALECT, "a = ANY($1)", "a = ANY($1)"),
        ("duckdb", bind_style.DIALECT, "a <> ALL($1)", "a <> ALL($1)"),
        ("duckdb", bind_style.DIALECT, "a > ANY($1)", "a > ANY($1)"),
        ("duckdb", bind_style.DIALECT, "a = ANY(tags)", "a = ANY(tags)"),
        (
            "duckdb",
            bind_style.DIALECT,
            "a <> ALL(tags)",
            "CASE WHEN NOT tags IS NULL THEN a <> ALL(tags) END",
        ),
        ("duckdb", bind_style.DIALECT, "a = ANY('{x,y}')", "(a IN ('x', 'y'))"),
        ("duckdb", bind_style.DIALECT, "a = ANY(SELECT b FROM u)", "a = ANY (SELECT b FROM u)"),
        ("clickhouse", bind_style.DIALECT, "a = ANY($1)", "has(@1, a)"),
        ("clickhouse", bind_style.DIALECT, "a = SOME($1)", "has(@1, a)"),
        ("clickhouse", bind_style.DIALECT, "a = ANY(tags)", "(NOT (a IS NULL) AND has(tags, a))"),
        (
            "clickhouse",
            bind_style.DIALECT,
            "a <> ANY($1)",
            "CASE WHEN (a <> arrayMin(@1) OR a <> arrayMax(@1)) THEN TRUE "
            "WHEN a IS NULL OR has(@1, NULL) THEN NULL ELSE FALSE END",
        ),
        (
            "clickhouse",
            bind_style.DIALECT,
            "a > ALL($1)",
            "CASE WHEN NOT (a > arrayMax(@1)) THEN FALSE "
            "WHEN a IS NULL OR has(@1, NULL) THEN NULL ELSE TRUE END",
        ),
        ("clickhouse", bind_style.DIALECT, "a = ANY(SELECT b FROM u)", "(a IN (SELECT b FROM u))"),
        ("clickhouse", bind_style.DIALECT, "a <> ALL(ARRAY['x', 'y'])", "(NOT (a IN ('x', 'y')))"),
    ],
)
def test_an_engines_own_quantified_comparison_stands_where_it_answers_alike(
    dialect: str, style: BindStyle, said: str, written: str
) -> None:
    """REQ-2236: a comparison DuckDB or ClickHouse answers as PostgreSQL does is sent as it was;
    any other is written in a form that does."""
    bound = _bound(dialect, style, [["x"]], f"SELECT 1 FROM t WHERE {said}")
    assert bound.text == f"SELECT 1 FROM t WHERE {written}"


@pytest.mark.parametrize(
    ("dialect", "values", "written"),
    [
        (
            "duckdb",
            [None],
            "THEN a = ANY($1) END FROM t WHERE CASE WHEN NOT $1 IS NULL THEN b = ANY($1) END",
        ),
        ("duckdb", [[None]], None),
        ("duckdb", [[]], None),
        (
            "clickhouse",
            [None],
            "CAST(NULL AS Nullable(Bool)) FROM t WHERE CAST(NULL AS Nullable(Bool))",
        ),
        ("clickhouse", [[]], "FALSE FROM t WHERE FALSE"),
        ("clickhouse", [["x", None]], "(NOT (b IS NULL) AND has(@1, b))"),
        (
            "clickhouse",
            [[date(2026, 1, 1)]],
            "has(CAST(@1 AS Array(Nullable(Date32))), b)",
        ),
    ],
)
def test_a_kept_statement_is_told_of_the_nulls_of_the_list_bound_to_it(
    dialect: str, values: list[Any], written: str | None
) -> None:
    """REQ-913, REQ-2236: a list bound to a null, to none or with a null in it is compared as
    PostgreSQL compares it, and the same statement's next list in the form it had."""
    lowered = lowered_statement(
        _tree("SELECT a = ANY($1) FROM t WHERE b = ANY($1)"), dialect, generated=False
    )
    before = lowered.bound(bind_style.DIALECT, [["x"]]).text
    told = lowered.bound(bind_style.DIALECT, values).text
    assert lowered.bound(bind_style.DIALECT, [["x"]]).text == before
    if written is None:
        assert told == before
    else:
        assert told != before
        assert told.endswith(written)


def test_positional_values_follow_the_written_text() -> None:
    # The WITH clause is written ahead of the body the generator writes first.
    bound = _bound("trino", bind_style.QMARK, VALUES)
    assert bound.values == ("it's", 10, 2.5, "it's")
    oracle = _bound("oracle", bind_style.NUMERIC, VALUES)
    assert [f":{k}" in oracle.text for k in (1, 2, 3, 4)] == [True] * 4


def test_named_values_are_by_number() -> None:
    bound = _bound("postgres", bind_style.PYFORMAT, VALUES)
    assert bound.parameters == {"p1": 10, "p2": "it's", "p3": 2.5}


IN_A_LITERAL = "SELECT a FROM t WHERE a = $1 AND b = '$1' AND c = 'x@1'"


@pytest.mark.parametrize(
    ("dialect", "style"), [d[1:3] for d in DRIVERS], ids=[d[0] for d in DRIVERS]
)
def test_a_placeholder_in_a_string_literal_stays_text(dialect: str, style: BindStyle) -> None:
    bound = _bound(dialect, style, [7], IN_A_LITERAL)
    assert "'$1'" in bound.text
    assert "'x@1'" in bound.text
    assert len(bound.values) == 1


def test_trino_execute_immediate_is_the_flight_drivers_statement() -> None:
    style = bind_style.trino_execute_immediate(render_param)
    bound = _bound("trino", style, VALUES, wrap=bind_style.execute_immediate)
    assert bound.text == _TRINO_IMMEDIATE
    assert bound.values == ()


def test_trino_execute_immediate_without_values_is_the_statement() -> None:
    sql = "SELECT a FROM t WHERE b = 'x'"
    style = bind_style.trino_execute_immediate(render_param)
    bound = _bound("trino", style, [], sql, wrap=bind_style.execute_immediate)
    assert bound.text == _text("trino", sql)


def test_trino_execute_immediate_keeps_a_literal_placeholder() -> None:
    style = bind_style.trino_execute_immediate(render_param)
    bound = _bound("trino", style, [7], IN_A_LITERAL, wrap=bind_style.execute_immediate)
    assert bound.text == (
        "EXECUTE IMMEDIATE 'SELECT a FROM t WHERE a = ? AND b = ''$1'' AND c = ''x@1''' USING 7"
    )


# -- tree wrappers ------------------------------------------------------------------------------

WRAPPED = "SELECT a, b, c, d, e FROM t WHERE a = $1 AND f = $2 AND g = $1"
WRAPPED_VALUES: list[Any] = [3, "x"]


def _description() -> list[SimpleNamespace]:
    kinds = [
        oracledb.DB_TYPE_NUMBER,
        oracledb.DB_TYPE_TIMESTAMP_TZ,
        oracledb.DB_TYPE_JSON,
        oracledb.DB_TYPE_XMLTYPE,
        oracledb.DB_TYPE_ROWID,
    ]
    return [SimpleNamespace(type_code=kind, name=name) for kind, name in zip(kinds, "ABCDE")]


def test_oracle_cast_select_is_the_arrow_drivers_form() -> None:
    described = _description()
    forms = [_CAST_IN_DATABASE.get(d.type_code) for d in described]
    bound = _bound(
        "oracle",
        bind_style.NUMERIC,
        WRAPPED_VALUES,
        WRAPPED,
        wrap=lambda tree: bind_style.oracle_cast_select(tree, forms),
    )
    assert bound.text == (
        'WITH provisa_read (c0, c1, c2, c3, c4) AS (SELECT "a", "b", "c", "d", "e" FROM "t" '
        'WHERE "a" = :1 AND "f" = :2 AND "g" = :3) SELECT c0, CAST(c1 AS TIMESTAMP WITH LOCAL '
        "TIME ZONE) AS c1, JSON_SERIALIZE(c2 RETURNING CLOB) AS c2, XMLSERIALIZE(CONTENT c3 AS "
        "CLOB) AS c3, CAST(c4 AS VARCHAR2(4000)) AS c4 FROM provisa_read"
    )
    assert bound.values == (3, "x", 3)


def test_oracle_cast_select_without_casts_is_the_statement() -> None:
    bound = _bound(
        "oracle",
        bind_style.NUMERIC,
        WRAPPED_VALUES,
        WRAPPED,
        wrap=lambda tree: bind_style.oracle_cast_select(tree, [None]),
    )
    assert bound.text == _bound("oracle", bind_style.NUMERIC, WRAPPED_VALUES, WRAPPED).text


def test_zoned_select_is_the_zoned_drivers_form() -> None:
    described = _description()
    zoned = [d.type_code is oracledb.DB_TYPE_TIMESTAMP_TZ for d in described]
    bound = _bound(
        "oracle",
        bind_style.NUMERIC,
        WRAPPED_VALUES,
        WRAPPED,
        wrap=lambda tree: bind_style.zoned_select(tree, zoned),
    )
    assert bound.text == (
        'WITH provisa_zoned (c0, c1, c2, c3, c4) AS (SELECT "a", "b", "c", "d", "e" FROM "t" '
        'WHERE "a" = :1 AND "f" = :2 AND "g" = :3) SELECT c0, CAST(c1 AS TIMESTAMP WITH LOCAL '
        "TIME ZONE) AS c1, c2, c3, c4 FROM provisa_zoned"
    )
    assert bound.values == (3, "x", 3)


def test_trino_ctas_is_the_redirects_form() -> None:
    table, location = "r_0123456789abcdef", "s3a://provisa-results/results/0123456789abcdef"
    bound = _bound(
        "trino",
        bind_style.QMARK,
        WRAPPED_VALUES,
        WRAPPED,
        wrap=lambda tree: bind_style.trino_ctas(
            tree, trino_write._result_table(table), "PARQUET", location
        ),
    )
    # trino_write.execute_ctas_redirect's statement over the transpiled select.
    ctas = (
        f'CREATE TABLE {trino_write.RESULTS_CATALOG}.{trino_write.RESULTS_SCHEMA}."{table}" '
        f"WITH (format = 'PARQUET', location = '{location}') "
        f"AS {_text('trino', WRAPPED)}"
    )
    assert bound.text == ctas.replace("@1", "?").replace("@2", "?")
    assert bound.values == (3, "x", 3)


def test_execute_immediate_over_ctas_writes_the_ctas_inside() -> None:
    style = bind_style.trino_execute_immediate(render_param)
    table = trino_write._result_table("r_1")
    bound = _bound(
        "trino",
        style,
        [3, "x"],
        "SELECT a FROM t WHERE a = $1 AND b = $2",
        wrap=lambda tree: bind_style.execute_immediate(
            bind_style.trino_ctas(tree, table, "ORC", "s3a://b/r")
        ),
    )
    assert bound.text == (
        'EXECUTE IMMEDIATE \'CREATE TABLE results.provisa_results."r_1" '
        "WITH (format = ''ORC'', location = ''s3a://b/r'') "
        "AS SELECT a FROM t WHERE a = ? AND b = ?' USING 3,'x'"
    )


# -- refusals -----------------------------------------------------------------------------------


def test_a_parameter_without_a_value_is_refused() -> None:
    with pytest.raises(ParametersDoNotFit, match=r"\$3 has no value"):
        _bound("postgres", bind_style.PYFORMAT, [1, 2])


def test_values_with_no_placeholder_are_refused_positionally() -> None:
    with pytest.raises(ParametersDoNotFit, match="no placeholder"):
        _bound("tsql", bind_style.QMARK, [1], "SELECT 1")


def test_a_marker_in_the_statements_own_text_is_refused() -> None:
    with pytest.raises(ParametersDoNotFit, match="marker"):
        _bound(
            "trino", bind_style.QMARK, [1], "SELECT a FROM t WHERE a = $1 AND b = '\ue0000\ue001'"
        )


def test_bare_placeholders_bind_in_order() -> None:
    tree = (
        exp.select("a")
        .from_("t")
        .where(
            exp.and_(
                exp.EQ(this=exp.column("a"), expression=exp.Placeholder()),
                exp.EQ(this=exp.column("b"), expression=exp.Placeholder()),
            )
        )
    )
    bound = transpile_bound(tree, "postgres", bind_style.PYFORMAT, [1, 2], generated=False)
    assert bound.text == "SELECT a FROM t WHERE a = %(p1)s AND b = %(p2)s"


def test_a_statement_without_parameters_writes_as_transpile_writes_it() -> None:
    # A statement with no values is run by its driver as its text, unformatted: no escape.
    sql = "SELECT a % 2 FROM t WHERE b LIKE 'a%'"
    for _name, dialect, style, _text_, _values in DRIVERS:
        bound = _bound(dialect, style, [], sql)
        assert bound.text == _text(dialect, sql)
        assert bound.values == ()
        assert bound.args(style) == (bound.text,)


ROUTINES = "SELECT point(1, 2) <-> point($1, 4) AS d FROM t WHERE a = $1"


def test_trino_routines_are_written_ahead_of_the_bound_statement() -> None:
    text = _text("trino", ROUTINES)
    assert text.startswith("WITH FUNCTION ")
    uses = text.count("@1")  # the dialect writes $1 as @1, each time the lowering uses it
    assert uses >= 2
    bound = _bound("trino", bind_style.QMARK, [5], ROUTINES)
    assert (bound.text, bound.values) == (text.replace("@1", "?"), (5,) * uses)
    style = bind_style.trino_execute_immediate(render_param)
    inline = _bound("trino", style, [5], ROUTINES, wrap=bind_style.execute_immediate)
    quoted = text.replace("@1", "?").replace("'", "''")
    assert inline.text == f"EXECUTE IMMEDIATE '{quoted}' USING {','.join(['5'] * uses)}"


def test_trino_routines_go_inside_the_ctas() -> None:
    table, location = "r_2", "s3a://b/r2"
    bound = _bound(
        "trino",
        bind_style.QMARK,
        [5],
        ROUTINES,
        wrap=lambda tree: bind_style.trino_ctas(
            tree, trino_write._result_table(table), "PARQUET", location
        ),
    )
    ctas = (
        f'CREATE TABLE {trino_write.RESULTS_CATALOG}.{trino_write.RESULTS_SCHEMA}."{table}" '
        f"WITH (format = 'PARQUET', location = '{location}') "
        f"AS {_text('trino', ROUTINES)}"
    )
    uses = ctas.count("@1")
    assert (bound.text, bound.values) == (ctas.replace("@1", "?"), (5,) * uses)


# -- TREE: a driver that reads the statement as a tree (connector-read-tree, option 1) ----------


def _tree_lowered(sql: str):
    from provisa.transpiler.transpile import lowered_statement

    return lowered_statement(sql, "postgres", generated=False)


def test_a_tree_statement_carries_its_tree_with_dollar_parameters_and_the_values_a_list():
    statement = _tree_lowered(STATEMENT).bound(bind_style.TREE, VALUES)
    assert statement.style is bind_style.TREE
    assert statement.values == tuple(VALUES)
    tree, params = statement.read_tree(bind_style.TREE)
    assert params == VALUES
    numbers = sorted(int(p.this.this) for p in tree.find_all(exp.Parameter))
    assert numbers == [1, 2, 2, 3]
    assert not list(tree.find_all(exp.Placeholder))
    # the text is the $N render, written once for the trace and the span
    assert statement.text == tree.sql(dialect="postgres")
    assert "$2" in statement.text and "$1" in statement.text


def test_a_tree_statements_tree_is_its_own_copy_independent_of_the_kept_tree():
    lowered = _tree_lowered(STATEMENT)
    kept = lowered.tree.copy()
    first = lowered.bound(bind_style.TREE, VALUES)
    second = lowered.bound(bind_style.TREE, VALUES)
    assert first.tree is not None and second.tree is not None
    assert first.tree is not lowered.tree and first.tree is not second.tree
    first.tree.find(exp.Limit).set("expression", exp.Literal.number(99))  # type: ignore[union-attr]
    assert lowered.tree == kept
    assert second.tree == kept
    assert "LIMIT 5" in second.text


def test_a_tree_statement_written_again_inside_a_wrapper_carries_the_wrapped_tree():
    statement = _tree_lowered("SELECT a FROM t WHERE a = $1").bound(bind_style.TREE, [1])
    wrapped = statement.wrapped(lambda tree: bind_style.zoned_select(tree, [True]))
    assert wrapped.tree is not None
    assert wrapped.tree.find(bind_style.FactoredAlias) is not None
    assert wrapped.values == (1,)


def test_a_numbered_placeholder_is_a_dollar_parameter_in_the_tree():
    from provisa.transpiler.transpile import Lowered

    tree = sqlglot.parse_one("SELECT a FROM t WHERE a = $1", read="postgres")
    tree.find(exp.Parameter).replace(exp.Placeholder(this="1"))  # type: ignore[union-attr]
    statement = Lowered(tree, "postgres").bound(bind_style.TREE, ["x"])
    assert statement.tree is not None
    assert [p.sql(dialect="postgres") for p in statement.tree.find_all(exp.Parameter)] == ["$1"]
    assert not list(statement.tree.find_all(exp.Placeholder))


def test_a_bare_placeholder_is_refused_for_a_tree_driver():
    from provisa.transpiler.transpile import Lowered

    tree = sqlglot.parse_one("SELECT a FROM t WHERE a = ?", read="trino")
    with pytest.raises(ParametersDoNotFit, match="bare"):
        Lowered(tree, "postgres").bound(bind_style.TREE, ["x"])


def test_a_tree_statement_with_a_parameter_with_no_value_is_refused():
    with pytest.raises(ParametersDoNotFit, match=r"\$3 has no value"):
        _tree_lowered("SELECT a FROM t WHERE a = $3").bound(bind_style.TREE, [1])


def test_only_a_tree_style_statement_has_a_tree():
    assert _tree_lowered(STATEMENT).bound(bind_style.DOLLAR, VALUES).tree is None
    with pytest.raises(TypeError, match="no binding was sent to a tree driver"):
        authored("SELECT 1").read_tree(bind_style.TREE)
    with pytest.raises(TypeError, match="dollar binding was sent to a tree driver"):
        _tree_lowered(STATEMENT).bound(bind_style.DOLLAR, VALUES).read_tree(bind_style.TREE)
