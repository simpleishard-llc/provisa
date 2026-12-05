# Copyright (c) 2026 Kenneth Stott
# Canary: 1f7f5978-fa8a-4884-9ec8-7fcdc0b84035
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A metric's domains are derived from what it references, never declared (REQ-1319, amended
2026-12-04): the domains of the tables its fact and expression read, and through any metric it
references, that metric's. Editing it needs the edit right in every one of them; the reserved
metrics schema is only its SQL address and never a domain."""

# Requirements: REQ-1319, REQ-1531

from __future__ import annotations

import pytest
from sqlalchemy import insert, select

from provisa.api.admin import schema_mutation
from provisa.api.admin.domain_guard import derived_metric_domains, metric_domains
from provisa.api.admin.types import MetricInput
from provisa.compiler.metric_expand import metric_read_tables
from provisa.core.models import Metric
from provisa.core.schema_org import metrics
from tests.unit.test_admin_deletes_need_the_domain import _info, plane  # noqa: F401

TABLE_DOMAINS = {"orders": "sales", "customers": "sales", "invoices": "finance", "staff": "hr"}


def _registry(*items: Metric) -> dict[str, Metric]:
    return {m.name: m for m in items}


def _domains(metric: Metric, registry: dict[str, Metric]) -> set[str]:
    return derived_metric_domains(
        metric.name, metric.expression, metric.from_fact, registry, TABLE_DOMAINS
    )


# --- derived from the model (pure) ---------------------------------------------------------------


def test_a_metric_is_in_the_domain_of_the_table_it_reads():
    revenue = Metric(name="revenue", expression="SUM(orders.amount)")
    assert _domains(revenue, _registry(revenue)) == {"sales"}


def test_a_metric_reading_tables_of_two_domains_is_in_both():
    net = Metric(name="net", expression="SUM(orders.amount) - SUM(invoices.amount)")
    assert _domains(net, _registry(net)) == {"sales", "finance"}


def test_a_dimension_its_expression_reads_adds_its_domain():
    per_head = Metric(name="per_head", expression="SUM(orders.amount) / COUNT(staff.id)")
    assert _domains(per_head, _registry(per_head)) == {"sales", "hr"}


def test_a_fact_metric_is_in_its_facts_domain():
    billed = Metric(name="billed", expression="SUM(invoices.amount)", from_fact="invoices")
    assert metric_read_tables(billed.name, billed.expression, billed.from_fact, {}) == ["invoices"]
    assert _domains(billed, _registry(billed)) == {"finance"}


def test_a_metric_of_metrics_takes_each_referenced_metrics_domains():
    revenue = Metric(name="revenue", expression="SUM(orders.amount)")
    billed = Metric(name="billed", expression="SUM(invoices.amount)")
    margin = Metric(name="margin", expression="metric('revenue') - metric('billed')")
    registry = _registry(revenue, billed, margin)
    assert metric_read_tables(margin.name, margin.expression, None, registry) == [
        "orders",
        "invoices",
    ]
    assert _domains(margin, registry) == {"sales", "finance"}


def test_metric_references_are_followed_through_every_level():
    headcount = Metric(name="headcount", expression="COUNT(staff.id)")
    ratio = Metric(name="ratio", expression="SUM(orders.amount) / metric('headcount')")
    top = Metric(name="top", expression="MAX(customers.score) * metric('ratio')")
    registry = _registry(headcount, ratio, top)
    assert _domains(top, registry) == {"sales", "hr"}


def test_the_metrics_schema_is_never_a_domain():
    revenue = Metric(name="revenue", expression="SUM(orders.amount)")
    alias = Metric(name="alias", expression="metric('revenue')")
    domains = _domains(alias, _registry(revenue, alias))
    assert domains == {"sales"}
    assert "metrics" not in domains


def test_a_reference_to_an_unknown_metric_is_a_named_error():
    lost = Metric(name="lost", expression="SUM(orders.amount) - metric('nowhere')")
    with pytest.raises(ValueError, match="unknown metric 'nowhere'"):
        _domains(lost, _registry(lost))


def test_a_reference_cycle_is_a_named_error():
    a = Metric(name="a", expression="SUM(orders.amount) + metric('b')")
    b = Metric(name="b", expression="SUM(invoices.amount) + metric('a')")
    with pytest.raises(ValueError, match="cycle: a -> b -> a"):
        _domains(a, _registry(a, b))


# --- stored metrics: the edit gate ----------------------------------------------------------------


async def _store(db, name: str, expression: str) -> None:
    async with db.acquire() as conn:
        await conn.execute_core(insert(metrics).values(name=name, expression=expression))


async def _expression(db, name: str) -> str:
    async with db.acquire() as conn:
        return (
            await conn.execute_core(select(metrics.c.expression).where(metrics.c.name == name))
        ).scalar_one()


async def test_a_stored_metric_of_metrics_is_in_the_referenced_metrics_domains(plane):  # noqa: F811
    await _store(plane, "margin", "metric('revenue') - metric('billed')")
    async with plane.acquire() as conn:
        assert await metric_domains(conn, "margin") == {"sales", "finance"}
        assert await metric_domains(conn, "revenue") == {"sales"}


async def test_editing_a_metric_needs_the_right_in_every_one_of_its_domains(plane):  # noqa: F811
    """collected reads sales and finance; a sales steward may not edit it, even to read only
    sales."""
    with pytest.raises(PermissionError, match="No access to domain 'finance'"):
        await schema_mutation.Mutation().update_metric(
            _info("sales_steward"), MetricInput(name="collected", expression="SUM(orders.amount)")
        )
    assert await _expression(plane, "collected") == "SUM(orders.amount) - SUM(invoices.amount)"


async def test_editing_a_metric_of_metrics_needs_the_referenced_metrics_domains(plane):  # noqa: F811
    await _store(plane, "margin", "metric('revenue') - metric('billed')")
    with pytest.raises(PermissionError, match="No access to domain 'finance'"):
        await schema_mutation.Mutation().update_metric(
            _info("sales_steward"),
            MetricInput(name="margin", expression="MAX(orders.amount) + metric('revenue')"),
        )
    assert await _expression(plane, "margin") == "metric('revenue') - metric('billed')"
    result = await schema_mutation.Mutation().update_metric(
        _info("everywhere"),
        MetricInput(name="margin", expression="MAX(orders.amount) + metric('revenue')"),
    )
    assert result.success is True


async def test_saving_a_metric_that_references_another_domains_metric_is_refused(plane):  # noqa: F811
    with pytest.raises(PermissionError, match="No access to domain 'finance'"):
        await schema_mutation.Mutation().create_metric(
            _info("sales_steward"),
            MetricInput(name="owed_share", expression="SUM(orders.amount) / metric('billed')"),
        )
