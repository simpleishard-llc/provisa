# Copyright (c) 2026 Kenneth Stott
# Canary: 5d6b1f0e-7a1c-4f0e-9b3e-2f8a3c1d4e52
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Review probe (review-plan-per-shape-2, REQ-1877): a ClickHouse ``Date32`` column, which
``_BOUND_ALIKE`` lifts, compared with a date outside ``Date``'s range (1970-01-01..2149-06-06).
The engine binds a ``datetime.date`` as ``{pN:Date}``, which saturates; the text reads it as the
column's ``Date32``. Expected red on perf/plan-per-shape-dates at 2a9c8ff190."""

# Requirements: REQ-1877

from __future__ import annotations

import pytest

from tests.statement_forms import on_its_own_text
from tests.unit.test_governed_plan_stages import pipeline  # noqa: F401
from tests.unit.test_statement_shape import _built, _sql
from tests.unit.test_statement_shape_source_moments import _on

_TABLE = "CREATE TABLE sales.orders (id Int32, placed Date32) ENGINE = MergeTree ORDER BY id"
_ROWS = (
    "INSERT INTO sales.orders VALUES (1, '1960-01-01'), (2, '1970-01-01'),"
    " (3, '2200-01-01'), (4, '2149-06-06'), (5, '2024-01-01')"
)
_PLACED = "SELECT o.id FROM sales.orders AS o WHERE o.placed = '{}'"


@pytest.fixture(scope="module")
def clickhouse():
    from provisa.federation.clickhouse_runtime import ClickHouseFederationRuntime

    runtime = ClickHouseFederationRuntime.embedded()
    for statement in (
        "CREATE DATABASE IF NOT EXISTS sales",
        "DROP TABLE IF EXISTS sales.orders",
        _TABLE,
        _ROWS,
    ):
        runtime.run_sync(_bound(statement, []))
    yield runtime
    runtime.close()


def _bound(sql: str, values: list):
    import sqlglot

    from provisa.federation.engine import build_clickhouse_engine

    read = "clickhouse" if sql.startswith(("CREATE", "DROP", "INSERT")) else "postgres"
    return build_clickhouse_engine().backend.bound_physical(
        sqlglot.parse_one(sql, read=read), values
    )


@pytest.mark.parametrize("ask", [_sql, _built])
async def test_a_date32_outside_date_range_answers_as_its_text(pipeline, clickhouse, ask):  # noqa: F811
    p = _on(pipeline, "clickhouse")

    async def answered(plan):
        made = await plan
        return sorted(clickhouse.run_sync(_bound(made.sql, list(made.exec_params or []))).rows)

    # The first two make and prove the shape; the later ones are bound in it.
    for day in ("2024-01-01", "2149-06-06", "1960-01-01", "2200-01-01"):
        sql = _PLACED.format(day)
        own = await answered(on_its_own_text(p, ask, sql))
        assert await answered(ask(p, sql)) == own, (day, sql)
