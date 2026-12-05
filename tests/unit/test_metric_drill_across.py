# Copyright (c) 2026 Kenneth Stott
# Canary: 9d2f6a84-1b7e-4c35-a8f0-5e3c7b19d26a
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A metric of metrics of different facts is answered by drilling across (REQ-1319, amended
2026-12-04, METRICS OF DIFFERENT FACTS COMBINE ACROSS): each referenced metric is aggregated over
its own fact at the requested grain, the results are full-outer-joined on the shared dimensions,
and the expression is applied to the joined values. A grain a referenced metric's fact cannot
reach is refused by name. Read on DuckDB with known data."""

# Requirements: REQ-1319

from __future__ import annotations

import duckdb
import pytest
import sqlglot

from provisa.compiler.metric_dimensions import metric_dimensions
from provisa.compiler.metric_expand import (
    expand_metric_calls_in_sql,
    expand_metric_query,
    generate_view_metrics_sql,
)
from provisa.core.models import Metric, ViewMetricsSpec

_MAKE = [
    Metric(name="revenue", expression="SUM(orders.amount)"),
    Metric(name="order_count", expression="COUNT(orders.id)"),
    Metric(name="returned", expression="SUM(returns.qty)"),
    Metric(name="net_of_returns", expression="metric('revenue') - metric('returned')"),
    Metric(name="returns_per_order", expression="metric('returned') * 1.0 / metric('order_count')"),
    Metric(name="own_less_returned", expression="SUM(orders.amount) - metric('returned')"),
    Metric(name="doubled", expression="metric('net_of_returns') * 2"),
]
METRICS = {m.name: m for m in _MAKE}

TABLES = {
    "orders": {"id": 1, "columns": ["id", "region_id", "customer_id", "amount"]},
    "returns": {"id": 2, "columns": ["id", "region_id", "qty"]},
    "regions": {"id": 3, "columns": ["id", "name"]},
    "customers": {"id": 4, "columns": ["id", "segment"]},
}


def _rel(source: int, target: int, column: str) -> dict:
    return {
        "source_table_id": source,
        "target_table_id": target,
        "source_column": column,
        "target_column": "id",
        "cardinality": "many-to-one",
    }


RELATIONSHIPS = [_rel(1, 3, "region_id"), _rel(2, 3, "region_id"), _rel(1, 4, "customer_id")]


def _duck():
    conn = duckdb.connect()
    conn.execute("CREATE TABLE regions (id INT, name VARCHAR)")
    conn.execute("INSERT INTO regions VALUES (1, 'east'), (2, 'west'), (3, 'north')")
    conn.execute("CREATE TABLE customers (id INT, segment VARCHAR)")
    conn.execute("INSERT INTO customers VALUES (10, 'enterprise'), (20, 'smb')")
    conn.execute("CREATE TABLE orders (id INT, region_id INT, customer_id INT, amount DOUBLE)")
    # east 300 over 2 orders, west 125 over 2 orders, north none.
    conn.execute(
        "INSERT INTO orders VALUES (1, 1, 10, 100), (2, 1, 10, 200), (3, 2, 20, 50), (4, 2, 20, 75)"
    )
    conn.execute("CREATE TABLE returns (id INT, region_id INT, qty INT)")
    # east 10, north 5, west none.
    conn.execute("INSERT INTO returns VALUES (1, 1, 4), (2, 1, 6), (3, 3, 5)")
    return conn


def _expand(sql: str):
    out = expand_metric_query(
        sqlglot.parse_one(sql, read="postgres"), METRICS, TABLES, RELATIONSHIPS
    )
    assert out is not None
    return out


def _rows(sql: str):
    return _duck().execute(_expand(sql).sql(dialect="duckdb")).fetchall()


def test_the_grand_total_drills_across():
    assert _rows("SELECT value FROM metrics.net_of_returns") == [(410.0,)]


def test_a_shared_dimension_drills_across_keeping_groups_of_one_fact():
    rows = dict(_rows("SELECT regions.name, value FROM metrics.net_of_returns"))
    # west has no returns and north no orders: each group is kept, and the expression over a
    # metric its fact has no rows for is NULL, as SQL arithmetic on the aggregate's NULL is.
    assert rows == {"east": 290.0, "west": None, "north": None}


def test_each_metric_is_aggregated_over_its_own_fact():
    rows = dict(_rows("SELECT regions.name, value FROM metrics.returns_per_order"))
    # Never the fact-to-fact join: east returned 10 over 2 orders, not over 4 joined rows.
    assert rows == {"east": 5.0, "west": None, "north": None}


def test_a_filter_on_the_shared_dimension_reaches_every_fact():
    rows = _rows(
        "SELECT regions.name, value FROM metrics.net_of_returns WHERE regions.name = 'east'"
    )
    assert rows == [("east", 290.0)]


def test_an_own_aggregate_combines_with_a_metric_of_another_fact():
    assert _rows("SELECT value FROM metrics.own_less_returned") == [(410.0,)]


def test_a_drill_across_metric_referenced_by_another_expands():
    assert dict(_rows("SELECT regions.name, value FROM metrics.doubled"))["east"] == 580.0


def test_order_by_a_dimension_orders_the_joined_rows():
    rows = _rows(
        "SELECT regions.name, value FROM metrics.net_of_returns ORDER BY regions.name LIMIT 2"
    )
    assert rows == [("east", 290.0), ("north", None)]


def test_a_grain_one_fact_cannot_reach_is_refused_by_name():
    with pytest.raises(ValueError) as caught:
        _expand("SELECT customers.segment, value FROM metrics.net_of_returns")
    message = str(caught.value)
    assert "customers.segment" in message
    assert "'returned'" in message
    assert "'returns'" in message


def test_a_metric_composed_view_drills_across():
    spec = ViewMetricsSpec(metrics=["revenue", "returned", "net_of_returns"], dimensions=["name"])
    sql = generate_view_metrics_sql(spec, METRICS, TABLES, RELATIONSHIPS)
    rows = {r[0]: r[1:] for r in _duck().execute(sql).fetchall()}
    assert rows == {
        "east": (300.0, 10, 290.0),
        "west": (125.0, None, None),
        "north": (None, 5, None),
    }


def test_a_view_metric_call_of_a_drill_across_metric_is_refused_by_name():
    with pytest.raises(ValueError, match="'net_of_returns'.*metrics of different facts"):
        expand_metric_calls_in_sql("SELECT metric('net_of_returns') AS n FROM orders", METRICS)


def test_its_dimensions_are_those_every_fact_reaches():
    def table(tid: int, name: str, columns: list[str]) -> dict:
        return {
            "id": tid,
            "table_name": name,
            "columns": [{"column_name": c, "is_primary_key": c == "id"} for c in columns],
        }

    tables = [table(t["id"], name, t["columns"]) for name, t in TABLES.items()]
    assert metric_dimensions(
        METRICS["net_of_returns"], tables, RELATIONSHIPS, METRICS.values()
    ) == ["regions.name"]
