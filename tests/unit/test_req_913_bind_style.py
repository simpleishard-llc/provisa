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

Each test binds one statement both ways: on the tree (``transpile_bound``) and with the driver's
current text rewrite over ``transpile``'s text. The two give the same text and the same values in
the same order. A ``$1`` inside a string literal is text, which the tree leaves as it is and the
text rewrites do not."""

# Requirements: REQ-913

from __future__ import annotations

from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import oracledb  # pyright: ignore[reportMissingImports]
import pytest
import sqlglot
import sqlglot.expressions as exp

from provisa.compiler.params import (
    ParametersDoNotFit,
    bind_positionally,
    substitute_positional_placeholders,
)
from provisa.executor import trino_write
from provisa.executor.drivers.athena import _to_pyformat
from provisa.executor.drivers.oracle_arrow import _CAST_IN_DATABASE, _cast_select
from provisa.executor.drivers.postgresql import _exec_args
from provisa.executor.drivers.sqlalchemy_driver import _to_named_params
from provisa.executor.drivers.zoned import _zoned_select
from provisa.executor.trino_flight import bound_statement, render_param
from provisa.federation.clickhouse_runtime import _parameter_type, bind_parameters
from provisa.transpiler import bind_style
from provisa.transpiler.bind_style import BindStyle, BoundStatement
from provisa.transpiler.transpile import transpile, transpile_bound

#: A WITH clause the generator writes after the body it heads, a ``$N`` used twice and out of
#: order, a literal ``%`` and a modulo (a formatting driver's escape), a colon in a string
#: (SQLAlchemy's), and a value of each kind.
STATEMENT = (
    "WITH x AS (SELECT a, b FROM t WHERE a = $2) "
    "SELECT a % 2 AS m, b FROM x JOIN u ON u.k = $1 "
    "WHERE b LIKE 'a%:z' AND x.a <> $3 AND x.b = $2 ORDER BY a LIMIT 5"
)
VALUES: list[Any] = [10, "it's", 2.5]

#: Each driver's text rewrite of ``transpile``'s text, as the driver writes it today.
Rewrite = Callable[[str, list[Any]], tuple[str, Any]]


def _psycopg(text: str, values: list[Any]) -> tuple[str, Any]:
    return _exec_args(text, values)


def _athena(text: str, values: list[Any]) -> tuple[str, Any]:
    # SQLGlot's athena dialect writes a parameter @N, which _to_pyformat (written for $N) does not
    # read; the statement it binds is the one with its parameters written $N.
    return _to_pyformat(text.replace("@", "$"), values)


def _sqlalchemy(text: str, values: list[Any]) -> tuple[str, Any]:
    return _to_named_params(text, values)


def _clickhouse_connect(text: str, values: list[Any]) -> tuple[str, Any]:
    # clickhouse.ClickHouseDriver.execute
    bound = substitute_positional_placeholders(text, values, lambda i: f"%(p{i})s")
    return bound, {f"p{i}": v for i, v in enumerate(values, start=1)}


def _clickhouse_typed(text: str, values: list[Any]) -> tuple[str, Any]:
    return bind_parameters(text, values)


def _qmark(text: str, values: list[Any]) -> tuple[str, Any]:
    # sqlserver.SQLServerDriver, trino_write.execute_ctas_redirect
    return bind_positionally(text, values, "?")


def _mysql(text: str, values: list[Any]) -> tuple[str, Any]:
    # mysql.MySQLDriver
    return bind_positionally(text.replace("%", "%%"), values, "%s")


def _oracle(text: str, values: list[Any]) -> tuple[str, Any]:
    # oracle.OracleDriver
    return bind_positionally(text, values, lambda k: f":{k}")


DRIVERS: list[tuple[str, str, BindStyle, Rewrite]] = [
    ("psycopg", "postgres", bind_style.PYFORMAT, _psycopg),
    ("pyathena", "athena", bind_style.PYFORMAT, _athena),
    ("sqlalchemy", "postgres", bind_style.NAMED, _sqlalchemy),
    ("sqlalchemy-snowflake", "snowflake", bind_style.NAMED, _sqlalchemy),
    ("clickhouse-connect", "clickhouse", bind_style.CLICKHOUSE_CONNECT, _clickhouse_connect),
    (
        "clickhouse-server",
        "clickhouse",
        bind_style.clickhouse_typed(_parameter_type),
        _clickhouse_typed,
    ),
    ("pyodbc", "tsql", bind_style.QMARK, _qmark),
    ("trino", "trino", bind_style.QMARK, _qmark),
    ("mysql", "mysql", bind_style.FORMAT, _mysql),
    ("oracledb", "oracle", bind_style.NUMERIC, _oracle),
]


def _tree(sql: str = STATEMENT) -> exp.Expr:
    return sqlglot.parse_one(sql, read="postgres")


def _text(dialect: str, sql: str = STATEMENT) -> str:
    return transpile(_tree(sql), dialect, generated=False)


def _bound(
    dialect: str, style: BindStyle, values: list[Any], sql: str = STATEMENT, **kw: Any
) -> BoundStatement:
    return transpile_bound(_tree(sql), dialect, style, values, generated=False, **kw)


def _driver_values(style: BindStyle, driver: Any) -> list[Any] | dict[str, Any]:
    return list(driver) if style.positional else dict(driver)


@pytest.mark.parametrize(
    ("dialect", "style", "rewrite"), [d[1:] for d in DRIVERS], ids=[d[0] for d in DRIVERS]
)
def test_bound_statement_is_the_drivers_rewrite(
    dialect: str, style: BindStyle, rewrite: Rewrite
) -> None:
    bound = _bound(dialect, style, VALUES)
    text, driver = rewrite(_text(dialect), VALUES)
    assert bound.text == text
    assert bound.parameters == _driver_values(style, driver)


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
    ("dialect", "style", "rewrite"), [d[1:] for d in DRIVERS], ids=[d[0] for d in DRIVERS]
)
def test_a_placeholder_in_a_string_literal_stays_text(
    dialect: str, style: BindStyle, rewrite: Rewrite
) -> None:
    bound = _bound(dialect, style, [7], IN_A_LITERAL)
    assert "'$1'" in bound.text
    assert "'x@1'" in bound.text
    # The driver's text rewrite matches but for the literal it rewrote as a placeholder.
    text, _ = rewrite(_text(dialect, IN_A_LITERAL), [7])
    assert "'$1'" not in text or "'x@1'" not in text


def test_trino_execute_immediate_is_the_flight_drivers_statement() -> None:
    style = bind_style.trino_execute_immediate(render_param)
    bound = _bound("trino", style, VALUES, wrap=bind_style.execute_immediate)
    assert bound.text == bound_statement(_text("trino"), VALUES)
    assert bound.values == ()


def test_trino_execute_immediate_without_values_is_the_statement() -> None:
    sql = "SELECT a FROM t WHERE b = 'x'"
    style = bind_style.trino_execute_immediate(render_param)
    bound = _bound("trino", style, [], sql, wrap=bind_style.execute_immediate)
    assert bound.text == bound_statement(_text("trino", sql), [])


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
    text, values = _oracle(_cast_select(_text("oracle", WRAPPED), described), WRAPPED_VALUES)
    assert bound.text == text
    assert list(bound.values) == values


def test_oracle_cast_select_without_casts_is_the_statement() -> None:
    described = [SimpleNamespace(type_code=oracledb.DB_TYPE_NUMBER, name="A")]
    bound = _bound(
        "oracle",
        bind_style.NUMERIC,
        WRAPPED_VALUES,
        WRAPPED,
        wrap=lambda tree: bind_style.oracle_cast_select(tree, [None]),
    )
    assert (
        bound.text == _oracle(_cast_select(_text("oracle", WRAPPED), described), WRAPPED_VALUES)[0]
    )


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
    zoned_text = _zoned_select(_text("oracle", WRAPPED), described)
    assert zoned_text is not None
    text, values = _oracle(zoned_text, WRAPPED_VALUES)
    assert bound.text == text
    assert list(bound.values) == values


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
    text, values = _qmark(ctas, WRAPPED_VALUES)
    assert bound.text == text
    assert list(bound.values) == values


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
    sql = "SELECT a % 2 FROM t WHERE b LIKE 'a%'"
    for _name, dialect, style, _rewrite in DRIVERS:
        bound = _bound(dialect, style, [], sql)
        expected = _text(dialect, sql)
        if style.percent_escaped:
            expected = expected.replace("%", "%%")
        assert bound.text == expected
        assert bound.values == ()


ROUTINES = "SELECT point(1, 2) <-> point($1, 4) AS d FROM t WHERE a = $1"


def test_trino_routines_are_written_ahead_of_the_bound_statement() -> None:
    text = _text("trino", ROUTINES)
    assert text.startswith("WITH FUNCTION ")
    bound = _bound("trino", bind_style.QMARK, [5], ROUTINES)
    assert (bound.text, list(bound.values)) == _qmark(text, [5])
    style = bind_style.trino_execute_immediate(render_param)
    inline = _bound("trino", style, [5], ROUTINES, wrap=bind_style.execute_immediate)
    assert inline.text == bound_statement(text, [5])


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
    assert (bound.text, list(bound.values)) == _qmark(ctas, [5])
