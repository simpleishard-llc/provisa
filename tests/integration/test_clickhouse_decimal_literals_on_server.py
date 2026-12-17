# Copyright (c) 2026 Kenneth Stott
# Canary: f3074930-d8ab-438d-9093-37b624e465e0
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""TPC-H Q6's decimal literals on ClickHouse's server (issue #429, REQ-2171).

ClickHouse reads a bare ``0.06`` as a Float64, so ``l_discount BETWEEN 0.06 - 0.01 AND 0.06 + 0.01``
compared each Decimal(15, 2) discount with 0.06999999999999999 and dropped every 0.07: Q6
answered 75207768.1855 at scale factor 1 where PostgreSQL answers 123141078.2283. Provisa writes
each literal it computes or compares in as the decimal of its digits
(provisa.transpiler.pg_literals.numeric_operands); the statement Provisa writes is run on the
server against a lineitem of each discount around the bounds."""

# Requirements: REQ-2171

from __future__ import annotations

import os
from decimal import Decimal

import pytest

from provisa.transpiler.transpile import transpile

pytestmark = [pytest.mark.integration]

_TABLE = "provisa_q6_lineitem"
_Q6 = (
    f"SELECT sum(l_extendedprice * l_discount) AS revenue FROM {_TABLE} "
    "WHERE l_shipdate >= date '1994-01-01' "
    "AND l_shipdate < date '1994-01-01' + interval '1' year "
    "AND l_discount BETWEEN 0.06 - 0.01 AND 0.06 + 0.01 AND l_quantity < 24"
)
#: (l_extendedprice, l_discount, l_quantity): the discounts at and past each bound.
_ROWS = [
    ("100.00", "0.04", "1"),
    ("200.00", "0.05", "2"),
    ("300.00", "0.06", "3"),
    ("400.00", "0.07", "4"),
    ("500.00", "0.08", "5"),
    ("600.00", "0.07", "24"),
]
#: PostgreSQL's answer: 200 * 0.05 + 300 * 0.06 + 400 * 0.07.
_REVENUE = Decimal("56.0000")


@pytest.mark.requires_clickhouse
def test_q6_keeps_each_discount_at_its_bounds_on_the_clickhouse_server():
    """One test: requires_clickhouse starts and removes the service per test."""
    import clickhouse_connect

    client = clickhouse_connect.get_client(
        host=os.environ.get("CLICKHOUSE_HOST", "localhost"),
        port=int(os.environ.get("CLICKHOUSE_PORT", "8123")),
        username=os.environ.get("CLICKHOUSE_USER", "default"),
        password=os.environ.get("CLICKHOUSE_PASSWORD", ""),
    )
    version = client.query("SELECT version()").result_rows[0][0]
    client.command(f"DROP TABLE IF EXISTS {_TABLE}")
    client.command(
        f"CREATE TABLE {_TABLE} (l_extendedprice Decimal(15, 2), l_discount Decimal(15, 2), "
        "l_quantity Decimal(15, 2), l_shipdate Date) ENGINE = MergeTree ORDER BY tuple()"
    )
    try:
        values = ", ".join(f"({p}, {d}, {q}, '1994-06-01')" for p, d, q in _ROWS)
        client.command(f"INSERT INTO {_TABLE} VALUES {values}")
        written = transpile(_Q6, "clickhouse", generated=False)
        (revenue,) = client.query(written).result_rows[0]
        assert revenue == _REVENUE, (version, written, revenue)
    finally:
        client.command(f"DROP TABLE IF EXISTS {_TABLE}")
