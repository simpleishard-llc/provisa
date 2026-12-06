# Copyright (c) 2026 Kenneth Stott
# Canary: 3c9e1f47-8a2d-4b6e-9d05-7f1a2c4e8b63
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-913 (amended 2026-12-04, ORDER AND NATIVE STATEMENTS): the DIRECT statement is kept as its
lowered tree and written for the source's driver at execute time; no driver rewrites a statement's
text. The defects the drivers' text rewrites had:

- a ``$1`` inside a string literal or a comment was rewritten as a placeholder;
- the Athena and SQLAlchemy rewrites read ``$N`` only, so a statement whose dialect writes a
  parameter ``@N`` or ``${N}`` was sent with its values unbound;
- clickhouse-connect formats the statement with ``%`` when values are sent, but its rewrite left
  a literal ``%`` (``LIKE 'a%'``) undoubled."""

# Requirements: REQ-913

from __future__ import annotations

from typing import Any

import pytest
import sqlglot

from provisa.executor.drivers.athena import AthenaDriver
from provisa.executor.drivers.clickhouse import ClickHouseDriver, _client_args
from provisa.executor.drivers.postgresql import _exec_args
from provisa.executor.drivers.sqlalchemy_driver import SQLAlchemyDriver, _executable
from provisa.transpiler import bind_style
from provisa.transpiler.bind_style import BoundStatement
from provisa.transpiler.transpile import Lowered, lowered_statement


def _lowered(sql: str, dialect: str, read: str = "postgres") -> Lowered:
    if read == "postgres":
        return lowered_statement(sql, dialect, generated=False)
    return Lowered(sqlglot.parse_one(sql, read=read), dialect)


def test_a_placeholder_inside_a_literal_or_a_comment_is_never_rewritten() -> None:
    lowered = _lowered(
        "SELECT a /* b = $1 */ FROM t WHERE a = $1 AND b = '$1' AND c = '@1'", "postgres"
    )
    bound = lowered.bound(bind_style.PYFORMAT, [7])
    assert "b = $1" in bound.text  # the comment, as written
    assert "'$1'" in bound.text and "'@1'" in bound.text
    assert bound.text.count("%(p1)s") == 1
    assert _exec_args(bound) == (bound.text, {"p1": 7})


@pytest.mark.parametrize(
    ("sql", "read"),
    [("SELECT a FROM t WHERE b = @1", "tsql"), ("SELECT a FROM t WHERE b = ${1}", "spark")],
    ids=["at-N", "dollar-brace-N"],
)
def test_athena_binds_a_parameter_its_dialect_writes_otherwise(sql: str, read: str) -> None:
    bound = _lowered(sql, "athena", read).bound(AthenaDriver.bind_style, ["x"])
    assert bound.text == "SELECT a FROM t WHERE b = %(p1)s"
    assert bound.args(AthenaDriver.bind_style) == (bound.text, {"p1": "x"})


@pytest.mark.parametrize(
    ("sql", "read"),
    [("SELECT a FROM t WHERE b = @1", "tsql"), ("SELECT a FROM t WHERE b = ${1}", "spark")],
    ids=["at-N", "dollar-brace-N"],
)
def test_sqlalchemy_binds_a_parameter_its_dialect_writes_otherwise(sql: str, read: str) -> None:
    bound = _lowered(sql, "postgres", read).bound(SQLAlchemyDriver.bind_style, [3])
    executable, bind = _executable(bound, SQLAlchemyDriver.bind_style)
    assert str(executable) == "SELECT a FROM t WHERE b = :p1"
    assert bind == {"p1": 3}


def test_clickhouse_connect_doubles_a_literal_percent_when_values_are_sent() -> None:
    lowered = _lowered("SELECT a FROM t WHERE b LIKE 'a%' AND c = $1", "clickhouse")
    bound = lowered.bound(ClickHouseDriver.bind_style, [1])
    assert _client_args(bound, ClickHouseDriver.bind_style) == (
        "SELECT a FROM t WHERE b LIKE 'a%%' AND c = %(p1)s",
        {"p1": 1},
    )
    # With no values the client does not format the statement: written as it is.
    unformatted = _lowered("SELECT a FROM t WHERE b LIKE 'a%'", "clickhouse").bound(
        ClickHouseDriver.bind_style, []
    )
    assert _client_args(unformatted, ClickHouseDriver.bind_style) == (
        "SELECT a FROM t WHERE b LIKE 'a%'",
        None,
    )


def test_a_statement_for_another_bind_style_is_refused_by_the_driver() -> None:
    bound = _lowered("SELECT a FROM t WHERE b = $1", "postgres").bound(bind_style.QMARK, [1])
    with pytest.raises(TypeError, match="qmark binding was sent to a pyformat driver"):
        bound.args(bind_style.PYFORMAT)


def test_the_lowered_tree_is_kept_unchanged_by_each_render() -> None:
    lowered = _lowered("SELECT a FROM t WHERE b = $1 AND c = $2", "mysql")
    kept = lowered.tree.sql(dialect="mysql")
    first = lowered.bound(bind_style.FORMAT, [1, 2])
    second = lowered.bound(bind_style.FORMAT, ["x", "y"])
    assert first.text == second.text == "SELECT a FROM t WHERE b = %s AND c = %s"
    assert (first.values, second.values) == ((1, 2), ("x", "y"))
    assert lowered.tree.sql(dialect="mysql") == kept


def test_an_authored_statement_puts_each_placeholder_where_its_author_left_it() -> None:
    pieces = ("SELECT x FROM t WHERE s = ", " AND n LIKE 'a%' AND m = ", "")
    values: list[Any] = ["s", 2]
    assert BoundStatement.authored(pieces, values, bind_style.FORMAT).args(bind_style.FORMAT) == (
        "SELECT x FROM t WHERE s = %s AND n LIKE 'a%%' AND m = %s",
        ["s", 2],
    )
    assert BoundStatement.authored(pieces, values, bind_style.NUMERIC).text == (
        "SELECT x FROM t WHERE s = :1 AND n LIKE 'a%' AND m = :2"
    )
    assert BoundStatement.authored(("SELECT 1",), [], bind_style.QMARK) == BoundStatement.native(
        "SELECT 1"
    )
    with pytest.raises(ValueError, match="holds a colon"):
        BoundStatement.authored(("SELECT ':' WHERE a = ", ""), [1], bind_style.NAMED)


def test_inline_writes_each_value_as_a_literal_and_sends_none() -> None:
    bound = _lowered("SELECT a FROM t WHERE b = $1 AND c = $2", "duckdb").bound(
        bind_style.INLINE, ["it's", 3]
    )
    assert bound.text == "SELECT a FROM t WHERE b = 'it''s' AND c = 3"
    assert bound.args(bind_style.INLINE) == (bound.text,)
