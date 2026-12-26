# Copyright (c) 2026 Kenneth Stott
# Canary: fb46787c-d17e-4fb2-9459-ead37dfa43aa
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2462: a metric's condition is also the statement's WHERE where that cannot change the
result. Every statement is run on DuckDB with and without the added WHERE: the values match."""

from __future__ import annotations

import duckdb
import pytest
import sqlglot
from sqlglot import expressions as exp

from provisa.compiler.metric_expand import expand_metric_query, generate_view_metrics_sql
from provisa.compiler.metric_where import METRIC_CONDITION, with_metric_condition
from provisa.core.models import Metric, ViewMetricsSpec

PAID = "SUM(CASE WHEN orders.status = 'paid' THEN orders.amount END)"
PENDING = "COUNT(CASE WHEN orders.status = 'pending' THEN orders.id END)"

METRICS = {
    "paid_total": Metric(name="paid_total", expression=PAID),
    "pending_count": Metric(name="pending_count", expression=PENDING),
    "order_count": Metric(name="order_count", expression="COUNT(orders.id)"),
    "paid_share": Metric(name="paid_share", expression=f"{PAID} / SUM(orders.amount)"),
    "paid_or_zero": Metric(
        name="paid_or_zero",
        expression="SUM(CASE WHEN orders.status = 'paid' THEN orders.amount ELSE 0 END)",
    ),
}

TABLES = {
    "orders": {"id": 1, "columns": ["id", "amount", "region", "status"]},
}


def _duck(rows: str | None = None):
    conn = duckdb.connect()
    conn.execute("CREATE TABLE orders (id INT, amount DOUBLE, region VARCHAR, status VARCHAR)")
    conn.execute(
        "INSERT INTO orders VALUES "
        + (
            rows
            or "(1, 100, 'east', 'paid'), (2, 200, 'east', 'pending'), "
            "(3, 50, 'west', 'pending'), (4, 75, 'east', NULL), (5, 25, 'north', 'paid')"
        )
    )
    return conn


def _expand(sql: str) -> exp.Select:
    out = expand_metric_query(sqlglot.parse_one(sql, read="postgres"), METRICS, TABLES, [])
    assert isinstance(out, exp.Select)
    return out


def _added(select: exp.Select) -> exp.Expr | None:
    """The condition REQ-2462 added to ``select``'s WHERE, or None."""
    where = select.args.get("where")
    if where is None:
        return None
    return next((n for n in where.walk() if n.meta.get(METRIC_CONDITION)), None)


def _without_added(select: exp.Select) -> exp.Select:
    """``select`` as it was before REQ-2462: its added condition taken out of the WHERE."""
    out = select.copy()
    added = _added(out)
    assert added is not None
    if out.args["where"].this is added:
        out.set("where", None)
    else:
        conj = added.parent
        assert isinstance(conj, exp.And)
        other = conj.this if conj.expression is added else conj.expression
        conj.replace(other.unnest() if isinstance(other, exp.Paren) else other)
    return out


def _same_rows(select: exp.Select, conn=None) -> list:
    conn = conn or _duck()
    with_where = sorted(conn.execute(select.sql(dialect="duckdb")).fetchall(), key=repr)
    without = sorted(
        conn.execute(_without_added(select).sql(dialect="duckdb")).fetchall(), key=repr
    )
    assert with_where == without
    return with_where


# ── the requirement's scenario ──────────────────────────────────────────────────────────────────


def test_metric_on_its_own_sends_its_condition_as_where():
    out = _expand("SELECT value FROM metrics.paid_total")
    added = _added(out)
    assert added is not None
    assert added.unnest() == sqlglot.parse_one("orders.status = 'paid'")
    assert _same_rows(out) == [(125.0,)]


def test_two_metrics_join_their_conditions_by_or():
    sql = generate_view_metrics_sql(
        ViewMetricsSpec(metrics=["paid_total", "pending_count"], dimensions=[]),
        METRICS,
        TABLES,
        [],
    )
    out = sqlglot.parse_one(sql, read="postgres")
    where = out.args["where"].this.unnest()
    assert where == sqlglot.parse_one("orders.status = 'paid' OR orders.status = 'pending'")
    assert sorted(_duck().execute(out.sql(dialect="duckdb")).fetchall()) == [(125.0, 2)]


def test_metric_beside_a_count_of_all_rows_adds_no_where():
    sql = generate_view_metrics_sql(
        ViewMetricsSpec(metrics=["paid_total", "order_count"], dimensions=[]),
        METRICS,
        TABLES,
        [],
    )
    assert sqlglot.parse_one(sql, read="postgres").args.get("where") is None


def test_grouped_metric_keeps_a_region_with_no_paid_order():
    out = _expand("SELECT region, value FROM metrics.paid_total")
    assert out.args.get("where") is None
    rows = dict(_duck().execute(out.sql(dialect="duckdb")).fetchall())
    assert rows == {"east": 100.0, "west": None, "north": 25.0}


# ── when the result cannot change ───────────────────────────────────────────────────────────────


def test_caller_where_is_kept_and_anded():
    out = _expand("SELECT value FROM metrics.paid_total WHERE region = 'east' OR region = 'north'")
    assert _added(out) is not None
    assert _same_rows(out) == [(125.0,)]


def test_no_matching_row_reads_null_either_way():
    conn = _duck("(1, 100, 'east', 'pending')")
    out = _expand("SELECT value FROM metrics.paid_total")
    assert _same_rows(out, conn) == [(None,)]
    count = sqlglot.parse_one(f"SELECT {PENDING} AS v FROM orders", read="postgres")
    counted = with_metric_condition(count)
    assert _same_rows(counted, _duck("(1, 100, 'east', 'paid')")) == [(0,)]


def test_one_unconditioned_aggregate_adds_no_where():
    assert _added(_expand("SELECT value FROM metrics.paid_share")) is None


def test_else_value_adds_no_where():
    assert _added(_expand("SELECT value FROM metrics.paid_or_zero")) is None


def _rewritten(sql: str) -> exp.Select:
    return with_metric_condition(sqlglot.parse_one(sql, read="postgres"))


def test_filter_clause_is_a_condition():
    out = _rewritten("SELECT COUNT(*) FILTER (WHERE status = 'paid') AS n FROM orders")
    assert _added(out) is not None
    assert _same_rows(out) == [(2,)]


def test_count_star_adds_no_where():
    out = _rewritten(f"SELECT {PAID} AS p, COUNT(*) AS n FROM orders")
    assert out.args.get("where") is None


@pytest.mark.parametrize(
    "sql",
    [
        # a volatile condition would be evaluated twice
        "SELECT SUM(CASE WHEN random() < 0.5 THEN amount END) FROM orders",
        # an aggregate that keeps NULLs
        "SELECT ARRAY_AGG(CASE WHEN status = 'paid' THEN amount END) FROM orders",
        # a column outside every aggregate
        f"SELECT region, {PAID} FROM orders GROUP BY region",
        "SELECT SUM(CASE WHEN status = 'paid' THEN amount END) OVER () FROM orders",
        "SELECT SUM(CASE WHEN status = 'paid' THEN amount END) FROM orders HAVING COUNT(*) > 1",
        "SELECT SUM(CASE status WHEN 'paid' THEN amount END) FROM orders",
        "SELECT my_agg(CASE WHEN status = 'paid' THEN amount END) FROM orders",
    ],
)
def test_statement_unchanged_where_it_cannot_be_shown(sql: str):
    tree = sqlglot.parse_one(sql, read="postgres")
    before = tree.copy()
    assert with_metric_condition(tree) == before


def test_null_condition_rows_are_left_out_either_way():
    out = _rewritten("SELECT SUM(CASE WHEN status <> 'paid' THEN amount END) AS s FROM orders")
    assert _added(out) is not None
    assert _same_rows(out) == [(250.0,)]


# ── the GraphQL aggregate and the prepared-statement cache ──────────────────────────────────────


@pytest.mark.asyncio
async def test_prepared_cache_hit_keeps_the_condition_and_the_callers_literal():
    from types import SimpleNamespace

    from provisa.compiler import prepared

    async def _no_localize(tree, role_id, state):  # noqa: ARG001 - the injected signature
        return False

    state = SimpleNamespace(
        schema_boot_id="boot-1",
        schema_version=1,
        metrics={"paid_total": METRICS["paid_total"]},
        tables=[
            {
                "id": 1,
                "table_name": "orders",
                "columns": [{"column_name": c} for c in ("id", "amount", "region", "status")],
            }
        ],
        relationships=[],
    )
    prepared.clear()
    try:
        calls = [
            await prepared.prepare_front_end(
                f"SELECT value FROM metrics.paid_total WHERE region = '{region}'",
                "org_admin",
                state,
                _no_localize,
            )
            for region in ("east", "north")
        ]
    finally:
        prepared.clear()
    assert [c.cache_hit for c in calls] == [False, True]
    second = calls[1].parsed
    assert _added(second) is not None
    sql = second.sql(dialect="postgres")
    assert "'north'" in sql
    assert "'east'" not in sql
    assert "'paid'" in sql
    assert _duck().execute(second.sql(dialect="duckdb")).fetchall() == [(25.0,)]
