# Copyright (c) 2026 Kenneth Stott
# Canary: 6d2b8e41-93a7-4c5f-b0e8-2a71f4c9d356
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Editing a fact-derived metric keeps its from_fact marker (REQ-1320, REQ-1319). from_fact is
server-owned: MetricInput carries no such field, so an update keeps the stored value rather
than writing it empty."""

# Requirements: REQ-1319, REQ-1320

from __future__ import annotations

from sqlalchemy import insert, select

from provisa.api.admin import schema_mutation
from provisa.api.admin.types import MetricInput
from provisa.core.schema_org import metrics
from tests.unit.test_admin_deletes_need_the_domain import _info, plane  # noqa: F401


async def _from_fact(db, name: str) -> str | None:
    async with db.acquire() as conn:
        return (
            await conn.execute_core(select(metrics.c.from_fact).where(metrics.c.name == name))
        ).scalar_one()


async def test_editing_a_fact_metrics_description_keeps_its_from_fact(plane):  # noqa: F811
    async with plane.acquire() as conn:
        await conn.execute_core(
            insert(metrics).values(
                name="order_total", expression="SUM(orders.amount)", from_fact="orders"
            )
        )
    result = await schema_mutation.Mutation().update_metric(
        _info("everywhere"),
        MetricInput(
            name="order_total", expression="SUM(orders.amount)", description="All order amounts"
        ),
    )
    assert result.success is True, result.message
    assert await _from_fact(plane, "order_total") == "orders"


async def test_editing_a_hand_authored_metric_leaves_from_fact_empty(plane):  # noqa: F811
    created = await schema_mutation.Mutation().create_metric(
        _info("everywhere"), MetricInput(name="order_max", expression="MAX(orders.amount)")
    )
    assert created.success is True, created.message
    result = await schema_mutation.Mutation().update_metric(
        _info("everywhere"),
        MetricInput(name="order_max", expression="MAX(orders.amount)", description="Largest"),
    )
    assert result.success is True, result.message
    assert await _from_fact(plane, "order_max") is None
