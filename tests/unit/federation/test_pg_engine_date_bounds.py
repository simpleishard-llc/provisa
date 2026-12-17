# Copyright (c) 2026 Kenneth Stott
# Canary: 3f6b2a9e-71c4-4d08-9e5a-c2d81b7f40a6
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Issue #430: on the pg engine a column compared with a constant ``date ± interval`` is compared
with the date that sum is, written as a typed date literal. PostgreSQL folds the sum to a timestamp,
which pg_clickhouse pushes to ClickHouse as the text '1995-01-01 00:00:00' that a Date column
cannot read (TPC-H Q12, Q15, Q20)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from provisa.federation.pg_backend import PgBackend


def _physical(sql: str) -> str:
    engine = SimpleNamespace(native_store="postgres", name="postgres")
    return PgBackend(engine).transpile_physical(sql, generated=False)


@pytest.mark.parametrize(
    ("bound", "date"),
    [
        ("date '1994-01-01' + interval '1' year", "1995-01-01"),  # TPC-H Q12
        ("date '1996-01-01' + interval '3' month", "1996-04-01"),  # TPC-H Q15
        ("date '1998-12-01' - interval '90' day", "1998-09-02"),  # TPC-H Q1
        ("date '1994-01-31' + interval '1 month'", "1994-02-28"),  # month's last day kept
        ("date '1996-01-31' + interval '1 month'", "1996-02-29"),
        ("date '1994-03-31' - interval '1' month", "1994-02-28"),
        ("date '1994-01-01' + interval '1 year 2 mons 3 days'", "1995-03-04"),
        ("date '1994-01-01' + interval '48 hours'", "1994-01-03"),
        ("interval '1' year + date '1994-01-01'", "1995-01-01"),
    ],
)
def test_a_column_compared_with_a_date_plus_an_interval_is_compared_with_its_date(bound, date):
    physical = _physical(f"SELECT 1 FROM lineitem WHERE l_receiptdate < {bound}")
    assert f"l_receiptdate < CAST('{date}' AS DATE)" in physical
    assert "INTERVAL" not in physical


def test_the_bound_on_either_side_and_in_a_between_is_its_date():
    physical = _physical(
        "SELECT 1 FROM lineitem WHERE date '1994-01-01' + interval '1' year > l_shipdate "
        "AND l_commitdate BETWEEN date '1994-01-01' AND date '1994-01-01' + interval '1' month"
    )
    assert "CAST('1995-01-01' AS DATE) > l_shipdate" in physical
    assert "BETWEEN CAST('1994-01-01' AS DATE) AND CAST('1994-02-01' AS DATE)" in physical
    assert "INTERVAL" not in physical


@pytest.mark.parametrize(
    "bound",
    [
        # Not midnight: the timestamp is no date, and stays PostgreSQL's sum.
        "date '1994-01-01' + interval '1 hour'",
        "date '1994-01-01' + interval '1 day 02:00'",
    ],
)
def test_a_sum_that_is_not_midnight_is_left_as_written(bound):
    physical = _physical(f"SELECT 1 FROM lineitem WHERE l_receiptdate < {bound}")
    assert "INTERVAL" in physical


def test_a_sum_compared_with_a_literal_or_selected_is_left_as_written():
    """An untyped literal takes the other side's type, and a selected sum is a timestamp: only a
    column's comparison reads the sum as its date."""
    physical = _physical(
        "SELECT date '1994-01-01' + interval '1' year AS d FROM lineitem "
        "WHERE '1995-01-01 10:00' < date '1994-01-01' + interval '1' year"
    )
    assert physical.count("INTERVAL") == 2
