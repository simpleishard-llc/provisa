# Copyright (c) 2026 Kenneth Stott
# Canary: a091b843-d009-4a94-9fe9-089d72b8ad22
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A bare decimal literal in arithmetic or a comparison on ClickHouse (issue #429, REQ-2171).

ClickHouse reads ``0.06`` as a Float64, where PostgreSQL reads a numeric: ``0.06 + 0.01`` was
0.06999999999999999, so TPC-H Q6's ``l_discount BETWEEN 0.06 - 0.01 AND 0.06 + 0.01`` dropped
every row of a 0.07 discount on both engines. The literal is written as the decimal of its digits
(pg_literals.numeric_operands), so the arithmetic and the comparison are exact. A literal under a
division keeps ClickHouse's Float64, whose quotient is nearer PostgreSQL's than a Decimal's (its
scale is the dividend's)."""

# Requirements: REQ-2171

from __future__ import annotations

from decimal import Decimal

import pytest

from provisa.transpiler.transpile import transpile
from tests.bound_statements import ch  # noqa: E402

_Q6 = (
    "SELECT sum(l_extendedprice * l_discount) AS revenue FROM lineitem "
    "WHERE l_discount BETWEEN 0.06 - 0.01 AND 0.06 + 0.01 AND l_quantity < 24"
)


def _rows(runtime, sql: str) -> list[object]:
    return [row[0] for row in runtime.run_sync(ch(sql)).iter_rows()]


def _answers(got: object, want: object) -> bool:
    """``got`` is ``want``, of its type; a comparison reaches Python as ClickHouse's UInt8."""
    if isinstance(want, bool):
        return got in (0, 1) and bool(got) is want
    return got == want and type(got) is type(want)


def test_q6_s_bounds_are_written_as_decimals():
    written = transpile(_Q6, "clickhouse", generated=False)
    assert "0.06 - 0.01" not in written and "0.06 + 0.01" not in written, written
    assert (
        "BETWEEN CAST('0.06' AS Nullable(Decimal(20, 2))) - CAST('0.01' AS Nullable(Decimal(20, 2))) "
        "AND CAST('0.06' AS Nullable(Decimal(20, 2))) + CAST('0.01' AS Nullable(Decimal(20, 2)))"
    ) in written, written


@pytest.mark.parametrize(
    ("sql", "want"),
    [
        ("SELECT 0.06 + 0.01 AS v", Decimal("0.07")),
        ("SELECT 0.06 - 0.01 AS v", Decimal("0.05")),
        ("SELECT 1.1 * 1.1 AS v", Decimal("1.21")),
        ("SELECT -0.1 + 0.3 AS v", Decimal("0.2")),
        ("SELECT CAST(0.07 AS numeric(15,2)) BETWEEN 0.06 - 0.01 AND 0.06 + 0.01 AS v", True),
        ("SELECT CAST(0.05 AS numeric(15,2)) BETWEEN 0.06 - 0.01 AND 0.06 + 0.01 AS v", True),
        ("SELECT CAST(0.08 AS numeric(15,2)) BETWEEN 0.06 - 0.01 AND 0.06 + 0.01 AS v", False),
        ("SELECT CAST(0.07 AS numeric(15,2)) = 0.06 + 0.01 AS v", True),
        ("SELECT 0.1 + 0.2 = 0.3 AS v", True),
        (
            "SELECT CAST('0.123456789012345678' AS numeric(38,18)) = 0.123456789012345678 AS v",
            True,
        ),
        ("SELECT 3 * 0.1 AS v", Decimal("0.3")),
    ],
)
def test_literal_arithmetic_answers_postgresql_s(runtime, sql, want):
    (got,) = _rows(runtime, sql)
    assert _answers(got, want), (want, got)


@pytest.mark.parametrize(
    ("sql", "want"),
    [
        # A double's arithmetic with a decimal is a double, as PostgreSQL's float8 * numeric.
        ("SELECT CAST(1.5 AS double precision) * 0.5 AS v", 0.75),
        ("SELECT CAST(0.3 AS double precision) = 0.3 AS v", True),
        ("SELECT CAST(2.5 AS double precision) > 0.5 AS v", True),
    ],
)
def test_a_double_s_arithmetic_with_a_literal_answers(runtime, sql, want):
    (got,) = _rows(runtime, sql)
    assert _answers(got, want), (want, got)


@pytest.mark.parametrize(
    ("sql", "kept"),
    [
        ("SELECT 1 / 3.0 AS v", "1 / 3.0"),
        ("SELECT 100.00 * x / y AS v FROM t", "100.00 * x / y"),
        ("SELECT (x + 0.5) / 2 AS v FROM t", "(x + 0.5) / 2"),
        ("SELECT x % 2.5 AS v FROM t", "2.5"),
        ("SELECT x IN (0.5, 1.5) AS v FROM t", "IN (0.5, 1.5)"),
        ("SELECT 1e3 + x AS v FROM t", "1e3 + x"),
        ("SELECT 0.5 AS v", "SELECT 0.5 AS v"),
    ],
)
def test_a_literal_outside_arithmetic_and_comparison_is_written_as_before(sql, kept):
    """A quotient's literal keeps the Float64 (a Decimal's quotient has the dividend's scale), an
    IN list's (a Float64 column's IN list takes no Decimal), an exponent's (its decimal can pass
    38 digits) and a lone value's."""
    written = transpile(sql, "clickhouse", generated=False)
    assert kept in written and "Decimal" not in written, written


def test_a_cast_literal_is_its_cast_s():
    """A literal cast to a type is read by that type's reader, not as a numeric first."""
    written = transpile(
        "SELECT CAST(0.1 AS double precision) + x AS v FROM t", "clickhouse", generated=False
    )
    assert "Decimal" not in written, written


@pytest.mark.parametrize("dialect", ["duckdb", "trino", "postgres"])
def test_another_engine_is_unchanged(dialect):
    assert "0.06 - 0.01" in transpile(_Q6, dialect, generated=False)
