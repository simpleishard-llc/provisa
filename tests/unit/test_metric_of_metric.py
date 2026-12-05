# Copyright (c) 2026 Kenneth Stott
# Canary: 4e8b2d61-9c3a-4f57-b0e1-7a6d5c2f9e83
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A metric composed of metrics by metric('name') (REQ-1318, REQ-1319): it saves (a referenced
metric is an aggregate) and reads (each metric() call expands, to any depth, at the caller's
grain). Unknown names and cycles are refused by name; metrics of different facts drill across."""

# Requirements: REQ-1318, REQ-1319

from __future__ import annotations

import duckdb
import pytest
import sqlglot

from provisa.api.admin import schema_mutation
from provisa.api.admin.types import MetricInput
from provisa.compiler.metric_dimensions import metric_dimensions
from provisa.compiler.metric_expand import (
    expand_metric_calls_in_sql,
    expand_metric_query,
    generate_view_metrics_sql,
    metric_reference_tables,
)
from provisa.core.models import Metric, ViewMetricsSpec
from provisa.core.repositories import metric as metric_repo
from tests.unit.test_admin_deletes_need_the_domain import _info, plane  # noqa: F401

_MAKE = [
    Metric(name="revenue", expression="SUM(orders.amount)"),
    Metric(name="refunded", expression="SUM(orders.refunds)"),
    Metric(name="net", expression="metric('revenue') - metric('refunded')"),
    Metric(name="doubled_net", expression="metric('net') * 2"),
    Metric(name="returned", expression="SUM(returns.qty)"),
    Metric(name="mixed", expression="metric('revenue') - metric('returned')"),
]
METRICS = {m.name: m for m in _MAKE}

TABLES = {
    "orders": {"id": 1, "columns": ["id", "customer_id", "amount", "refunds", "region"]},
    "customers": {"id": 2, "columns": ["id", "segment"]},
    "returns": {"id": 3, "columns": ["id", "order_id", "qty"]},
}

RELATIONSHIPS = [
    {
        "source_table_id": 1,
        "target_table_id": 2,
        "source_column": "customer_id",
        "target_column": "id",
        "cardinality": "many-to-one",
    },
    {
        "source_table_id": 3,
        "target_table_id": 1,
        "source_column": "order_id",
        "target_column": "id",
        "cardinality": "many-to-one",
    },
]


def _duck():
    conn = duckdb.connect()
    conn.execute(
        "CREATE TABLE orders (id INT, customer_id INT, amount DOUBLE, refunds DOUBLE, "
        "region VARCHAR)"
    )
    conn.execute(
        "INSERT INTO orders VALUES (1, 10, 100, 5, 'east'), (2, 10, 200, 0, 'east'), "
        "(3, 20, 50, 10, 'west'), (4, 20, 75, 0, 'west')"
    )
    conn.execute("CREATE TABLE customers (id INT, segment VARCHAR)")
    conn.execute("INSERT INTO customers VALUES (10, 'enterprise'), (20, 'smb')")
    conn.execute("CREATE TABLE returns (id INT, order_id INT, qty INT)")
    conn.execute("INSERT INTO returns VALUES (1, 1, 1), (2, 1, 2)")
    return conn


def _expand(sql: str, metrics: dict[str, Metric] = METRICS):
    out = expand_metric_query(
        sqlglot.parse_one(sql, read="postgres"), metrics, TABLES, RELATIONSHIPS
    )
    assert out is not None
    return out


def _rows(sql: str, metrics: dict[str, Metric] = METRICS):
    return _duck().execute(_expand(sql, metrics).sql(dialect="duckdb")).fetchall()


# --- save ---------------------------------------------------------------------------------------


def test_a_referenced_metric_counts_as_the_aggregate():
    metric_repo.validate_expression("metric('revenue') - metric('refunded')")
    metric_repo.validate_expression("metric('net') * 2")


def test_an_expression_with_neither_aggregate_nor_metric_reference_is_still_refused():
    with pytest.raises(ValueError, match="aggregate function or metric"):
        metric_repo.validate_expression("orders.amount - orders.refunds")


async def test_saving_a_metric_of_metrics_succeeds(plane):  # noqa: F811
    result = await schema_mutation.Mutation().create_metric(
        _info("everywhere"),
        MetricInput(name="gap", expression="metric('revenue') - metric('billed')"),
    )
    assert result.success is True, result.message


async def test_saving_a_reference_to_an_unknown_metric_is_refused_by_name(plane):  # noqa: F811
    result = await schema_mutation.Mutation().create_metric(
        _info("everywhere"),
        MetricInput(name="lost", expression="metric('revenue') - metric('nowhere')"),
    )
    assert result.success is False
    assert "unknown metric 'nowhere'" in result.message


async def test_saving_a_reference_cycle_is_refused_by_name(plane):  # noqa: F811
    created = await schema_mutation.Mutation().create_metric(
        _info("everywhere"), MetricInput(name="gap", expression="metric('revenue') * 2")
    )
    assert created.success is True, created.message
    result = await schema_mutation.Mutation().update_metric(
        _info("everywhere"), MetricInput(name="revenue", expression="metric('gap') + 1")
    )
    assert result.success is False
    assert "cycle: revenue -> gap -> revenue" in result.message


# --- read ---------------------------------------------------------------------------------------


def test_the_grand_total_of_a_metric_of_metrics():
    assert _rows("SELECT value FROM metrics.net") == [(410.0,)]


def test_a_metric_of_metrics_at_a_grain():
    assert dict(_rows("SELECT region, value FROM metrics.net")) == {"east": 295.0, "west": 115.0}


def test_a_metric_of_metrics_at_a_joined_grain():
    rows = dict(_rows("SELECT customers.segment, value FROM metrics.net"))
    assert rows == {"enterprise": 295.0, "smb": 115.0}


def test_references_expand_to_any_depth():
    assert _rows("SELECT value FROM metrics.doubled_net") == [(820.0,)]
    sql = _expand("SELECT value FROM metrics.doubled_net").sql(dialect="postgres")
    assert "metric(" not in sql.lower()


def test_a_read_through_an_unknown_metric_is_refused_by_name():
    lost = {**METRICS, "lost": Metric(name="lost", expression="metric('nowhere') + 1")}
    with pytest.raises(ValueError, match="unknown metric 'nowhere'"):
        _expand("SELECT value FROM metrics.lost", lost)


def test_a_read_through_a_cycle_is_refused_by_name():
    looped = {
        **METRICS,
        "a": Metric(name="a", expression="metric('b') + 1"),
        "b": Metric(name="b", expression="SUM(orders.amount) + metric('a')"),
    }
    with pytest.raises(ValueError, match="cycle: a -> b -> a"):
        _expand("SELECT value FROM metrics.a", looped)


def test_metrics_of_different_facts_are_read_by_drilling_across():
    # REQ-1319 amended 2026-12-04 (METRICS OF DIFFERENT FACTS COMBINE ACROSS) supersedes the
    # refusal: revenue over orders (425) less returned over returns (3), each over its own fact.
    assert _rows("SELECT value FROM metrics.mixed") == [(422.0,)]
    # west has no returns: the group is kept, the expression over its NULL is NULL.
    assert dict(_rows("SELECT region, value FROM metrics.mixed")) == {"east": 297.0, "west": None}


def test_a_view_metric_call_expands_through_its_references():
    sql, names = expand_metric_calls_in_sql(
        "SELECT region, metric('net') AS n FROM orders GROUP BY region", METRICS
    )
    assert names == ["net"]
    assert dict(_duck().execute(sql).fetchall()) == {"east": 295.0, "west": 115.0}


def test_a_metric_composed_view_reads_a_metric_of_metrics():
    spec = ViewMetricsSpec(metrics=["net", "revenue"], dimensions=["region"])
    sql = generate_view_metrics_sql(spec, METRICS, TABLES, RELATIONSHIPS)
    rows = {r[0]: (r[1], r[2]) for r in _duck().execute(sql).fetchall()}
    assert rows == {"east": (295.0, 300.0), "west": (115.0, 125.0)}


# --- what other surfaces read of it -------------------------------------------------------------


def test_a_metric_of_only_references_names_no_table_of_its_own():
    assert metric_reference_tables("net", "metric('revenue') - metric('refunded')") == []


def test_its_dimensions_are_its_referenced_metrics_facts():
    tables = [
        {
            "id": 1,
            "table_name": "orders",
            "columns": [
                {"column_name": "id", "is_primary_key": True},
                {"column_name": "customer_id", "is_primary_key": False},
                {"column_name": "amount", "is_primary_key": False},
                {"column_name": "refunds", "is_primary_key": False},
                {"column_name": "region", "is_primary_key": False},
            ],
        },
    ]
    assert metric_dimensions(METRICS["net"], tables, [], METRICS.values()) == [
        "orders.customer_id",
        "orders.region",
    ]
