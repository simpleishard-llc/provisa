# Copyright (c) 2026 Kenneth Stott
# Canary: 4c7e2a19-8b3d-4f60-9a15-d2e6b8f03c71
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""mod, to_date and to_timestamp on the MySQL family (MySQL, MariaDB, TiDB: the mysql dialect)
answer as PostgreSQL does or are refused by name (REQ-2236, REQ-2171).

Conformance (functions) run 49286077762 measured each as a wrong answer, where it had been an engine
error: a3f3f29940 sent a statement with no values unformatted, so PyMySQL no longer read the % of
``a % b`` and of STR_TO_DATE's '%Y' as its markers ("not enough arguments for format string").

- mod of a zero divisor: MySQL's % answers NULL, PostgreSQL raises 22012. A call of two constants
  raises it as the statement is read (PostgreSQL's planner folds the constant call and raises there
  too); a NULL operand answers NULL (mod is strict); any other call is guarded row by row by an
  addition past BIGINT UNSIGNED where the divisor is zero, whose error 1690 echoes the expression it
  overflowed, PostgreSQL's error marked in it (pg_error.from_engine).
- mod of a numeric literal past 38 digits: a DECIMAL of no precision is DECIMAL(10, 0) there, so
  the literal was read as 9999999999 and the remainder was of that (run 51725902566). The literal is
  cast to the DECIMAL of its digits; past 65 digits or 30 past the point, and of NaN or infinity,
  the call is refused by name.
- to_date: STR_TO_DATE answers NULL of a template that leaves a field out (PostgreSQL's 1999-01-01
  of to_date('1999', 'YYYY')), NULL of a day the month has not (PostgreSQL's 22008), and MariaDB's
  is a text. Refused by name.
- to_timestamp: the MySQL family holds no zoned instant (PostgreSQL's '...+00'), and FROM_UNIXTIME
  answers NULL before 1970. Refused by name."""

# Requirements: REQ-2236, REQ-2171

from __future__ import annotations

import pytest
import sqlglot
import sqlglot.expressions as exp

from provisa.core.pg_error import PostgresError, from_engine
from provisa.transpiler.function_macros import FunctionRefused
from provisa.transpiler.transpile import transpile

pytestmark = pytest.mark.unit

_FAMILY = ("mysql", "mariadb", "tidb")
_MOD = 'SELECT pg_catalog."mod"({a}, {b}) AS v'


def _written(sql: str, kind: str) -> str:
    return transpile(sql, "mysql", generated=False, engine_kind=kind)


@pytest.mark.parametrize("kind", _FAMILY)
@pytest.mark.parametrize(
    ("a", "b"),
    [
        ("3::bigint", "'0'::bigint"),
        ("3::integer", "'0'::integer"),
        ("2.5::numeric", "'0'::numeric"),
        ("3::smallint", "'0'::smallint"),
        ("3::integer", "0"),
        ("2.5::numeric", "'0.000'::numeric"),
    ],
)
def test_mod_of_a_constant_zero_raises_division_by_zero(kind, a, b):
    with pytest.raises(PostgresError) as raised:
        _written(_MOD.format(a=a, b=b), kind)
    assert (raised.value.sqlstate, str(raised.value)) == ("22012", "division by zero")


@pytest.mark.parametrize("kind", _FAMILY)
def test_the_operator_of_a_constant_zero_raises_division_by_zero(kind):
    with pytest.raises(PostgresError) as raised:
        _written("SELECT 7 % 0 AS v", kind)
    assert raised.value.sqlstate == "22012"


@pytest.mark.parametrize("kind", _FAMILY)
@pytest.mark.parametrize(
    ("a", "b"),
    [
        ("7::bigint", "'2'::bigint"),
        ("7::bigint", "NULL::bigint"),
        ("7::bigint", "-3"),
        ("NULL::integer", "'0'::integer"),
        ("NULL", "0"),
    ],
)
def test_mod_of_another_constant_is_the_engines(kind, a, b):
    written = _written(_MOD.format(a=a, b=b), kind)
    tree = sqlglot.parse_one(written, read="mysql")
    assert not list(tree.find_all(exp.Case)), written
    assert len(list(tree.find_all(exp.Mod))) == 1, written


_WIDE = "123456789012345678901234567890.123456789012345678901234567890"


@pytest.mark.parametrize("kind", _FAMILY)
@pytest.mark.parametrize(
    ("statement", "size"),
    [
        (f"SELECT pg_catalog.\"mod\"('{_WIDE}'::numeric, 2.5::numeric) AS v", "60, 30"),
        (f"SELECT pg_catalog.\"mod\"(2.5::numeric, '{_WIDE}'::numeric) AS v", "60, 30"),
        (f"SELECT mod(-({_WIDE}::numeric), 2.5) AS v", "60, 30"),
        (f"SELECT '{'9' * 65}'::numeric % 7 AS v", "65, 0"),
        (f"SELECT mod(a, '{_WIDE}'::numeric) AS v FROM t", "60, 30"),
        (f"SELECT mod('{_WIDE}'::numeric, a) AS v FROM t", "60, 30"),
    ],
)
def test_mod_reads_every_digit_of_a_wide_numeric_literal(kind, statement, size):
    written = _written(statement, kind)
    assert f"AS DECIMAL({size}))" in written, written
    assert "AS DECIMAL)" not in written, written


@pytest.mark.parametrize("kind", _FAMILY)
@pytest.mark.parametrize(
    ("literal", "said"),
    [
        ("9" * 66, "mod() of a numeric literal past its DECIMAL"),
        ("0." + "1" * 31, "mod() of a numeric literal past its DECIMAL"),
        ("1e30", "mod() of a numeric literal past its DECIMAL"),
        ("1e65", "mod() of a numeric literal past its DECIMAL"),
        ("NaN", "mod() of NaN or infinity has no form on mysql"),
        ("-Infinity", "mod() of NaN or infinity has no form on mysql"),
    ],
)
@pytest.mark.parametrize("call", ["mod({x}, 2.5)", "mod(2.5, {x})", "mod(a, {x})", "mod({x}, a)"])
def test_mod_of_a_numeric_literal_no_decimal_holds_is_refused_by_name(kind, literal, said, call):
    with pytest.raises(FunctionRefused) as refused:
        _written(f"SELECT {call.format(x=f"'{literal}'::numeric")} AS v FROM t", kind)
    assert refused.value.sqlstate == "0A000"
    assert str(refused.value).startswith(said)


@pytest.mark.parametrize("kind", _FAMILY)
def test_mod_of_a_wide_literal_by_a_constant_zero_raises_division_by_zero(kind):
    with pytest.raises(PostgresError) as raised:
        _written(_MOD.format(a=f"'{_WIDE}'::numeric", b="'0'::numeric"), kind)
    assert raised.value.sqlstate == "22012"


#: MySQL 8.4's error 1690 of the guard, as PyMySQL raises it: the expression the addition
#: overflowed, as the server prints it (Item::print, QT_NO_DATA_EXPANSION).
_MYSQL_1690 = (
    "(1690, \"BIGINT UNSIGNED value is out of range in '(length(concat(_utf8mb4'{text}',"
    "left(`provisa`.`t`.`a`,0),left(`provisa`.`t`.`b`,0))) + (18446744073709551615 * "
    "((`provisa`.`t`.`b` = 0) and (`provisa`.`t`.`a` is not null))))'\")"
)


@pytest.mark.parametrize("kind", _FAMILY)
@pytest.mark.parametrize(
    "statement",
    [
        "SELECT mod(a, b) AS v FROM t",
        "SELECT a % b AS v FROM t",
        "SELECT a % 0 AS v FROM t",
        "SELECT pg_catalog.\"mod\"(a, '0'::integer) AS v FROM t",
    ],
)
def test_mod_of_a_column_is_guarded_where_the_divisor_is_zero(kind, statement):
    """Row by row: a statement that reads no row raises nothing, as PostgreSQL's does. The
    message is concatenated with a column's empty text, so no engine folds it to a number."""
    written = _written(statement, kind)
    tree = sqlglot.parse_one(written, read="mysql")
    (mod,) = [m for m in tree.find_all(exp.Mod) if isinstance(m.expression.unnest(), exp.Case)]
    assert mod.this.sql(dialect="mysql") == "a", written
    assert "18446744073709551615" in written, written
    (message,) = [
        concat
        for concat in tree.find_all(exp.Concat, exp.Anonymous)
        if any(
            isinstance(e, exp.Literal) and "postgresql-error" in e.this for e in concat.expressions
        )
    ]
    assert any(column.name == "a" for column in message.find_all(exp.Column)), written
    (text,) = [
        literal.this
        for literal in tree.find_all(exp.Literal)
        if literal.is_string and "postgresql-error" in literal.this
    ]
    error = Exception(_MYSQL_1690.format(text=text))
    answered = from_engine(error)
    assert answered is not None
    assert (answered.sqlstate, str(answered)) == ("22012", "division by zero")


@pytest.mark.parametrize("kind", _FAMILY)
@pytest.mark.parametrize(
    ("statement", "name"),
    [
        ("SELECT pg_catalog.\"to_date\"('1999'::text, 'YYYY'::text) AS v", "to_date"),
        ("SELECT to_date('2024-06-15', 'YYYY-MM-DD') AS v", "to_date"),
        (
            "SELECT pg_catalog.\"to_timestamp\"('2024-06-15 12:30:45'::text, "
            "'YYYY-MM-DD HH24:MI:SS'::text) AS v",
            "to_timestamp",
        ),
        ("SELECT pg_catalog.\"to_timestamp\"('1999'::double precision) AS v", "to_timestamp"),
        ("SELECT to_timestamp(c) AS v FROM t", "to_timestamp"),
    ],
)
def test_to_date_and_to_timestamp_are_refused_by_name(kind, statement, name):
    with pytest.raises(FunctionRefused) as refused:
        _written(statement, kind)
    assert str(refused.value) == f"{name}() has no form on mysql"
