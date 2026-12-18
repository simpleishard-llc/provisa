# Copyright (c) 2026 Kenneth Stott
# Canary: 6d688dab-f844-4bc0-9eed-83be726b26f7
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Ninth review probes (REQ-1366, A DOMAIN-QUALIFIED NAME IS THE DOMAIN'S TABLE): where
``sales.payments`` names both domain sales' table ``payments`` (physical ``public.payments``) and
domain hr's table whose physical schema.table is ``sales.payments``, governance reads it as
domain sales' table and applies that table's row rule. The statement the engine runs must then
read domain sales' table too: never hr's, which that rule does not hold, under the other
table's rule."""

# Requirements: REQ-1366, REQ-039

from __future__ import annotations

import copy
import dataclasses

from unittest.mock import AsyncMock, patch

import pytest

from provisa.compiler.rls import RLSContext, read_rule
from tests.unit.asked_as import _a_person_asks  # noqa: F401
from tests.unit.test_approval_hook_holds import _PATHS, _every_path, two  # noqa: F401
from tests.unit.test_governed_plan_stages import _no_rebuild, _route, pipeline  # noqa: F401

#: Domain sales' payments (table 2) is physical ``pg.public.payments``; domain hr's payments
#: (table 3) is physical ``pg.sales.payments``.
_SALES_PAYMENTS = '"public"."payments"'
_HR_PAYMENTS = '"sales"."payments"'


@pytest.fixture
def collide(two):  # noqa: F811
    """``two`` with table 2 (domain sales' ``payments``) stored as ``public.payments``, and table
    3, domain hr's ``payments``, stored as ``sales.payments``. The analyst reaches domain sales
    only."""
    state = two.state
    state.tables[1].update(schema_name="public")
    hr = copy.deepcopy(state.tables[1])
    hr.update(id=3, domain_id="hr", schema_name="sales", table_name="payments")
    state.tables.append(hr)
    ctx = state.contexts["analyst"]
    ctx.tables["payments"] = dataclasses.replace(ctx.tables["payments"], schema_name="public")
    ctx.tables["hr__payments"] = dataclasses.replace(
        ctx.tables["payments"],
        table_id=3,
        domain_id="hr",
        schema_name="sales",
        field_name="payments",
        type_name="HrPayments",
    )
    state.roles["analyst"]["domain_access"] = ["sales"]
    return two


async def engine_bound(p, path: str, sql: str) -> tuple[str, str]:
    """``sql`` governed on ``path`` for the analyst, and the statement the engine is handed for it:
    the tree routing is given (``_optimize_and_route``'s ``exec_sql``), catalogs included, in
    PostgreSQL text -- one line per statement routed. Read from the tree itself: the governed SQL
    of a DIRECT route has lost its catalogs, and lowering it again reads its names afresh."""
    bound: list[str] = []

    async def _capture(exec_sql, governed_sql, gov_ctx, ctx, state, **kwargs):
        bound.append(exec_sql.sql(dialect="postgres"))
        return await _route(exec_sql, governed_sql, gov_ctx, ctx, state, **kwargs)

    # patch.object, never monkeypatch: the pipeline fixture already holds this attribute under
    # its own patch.object, and monkeypatch's undo (run after the fixture's exit) would put the
    # fixture's stub back on the module for every later test in the worker.
    with patch.object(p.mod, "_optimize_and_route", AsyncMock(side_effect=_capture)):
        governed = await _PATHS[path](p, sql)
    assert bound, "the statement was never routed"
    return governed, "\n".join(bound)


@pytest.mark.asyncio
@_every_path
async def test_a_read_held_by_the_domain_tables_rule_reads_the_domain_table(collide, path):
    """``SELECT id FROM sales.payments`` is held by table 2's rule (``amount > 100``); the engine
    must read table 2 (``public.payments``), not table 3 (``sales.payments``), which the analyst
    cannot reach and whose rows that rule was never written for."""
    collide.state.rls_contexts["analyst"] = RLSContext({2: read_rule("amount > 100")})
    governed, lowered = await engine_bound(collide, path, "SELECT id FROM sales.payments")
    assert "> 100" in governed, governed  # governance read it as domain sales' table
    assert _SALES_PAYMENTS in lowered, lowered
    assert _HR_PAYMENTS not in lowered, lowered


@pytest.mark.asyncio
@_every_path
async def test_a_rule_reading_the_domain_table_reads_it_at_the_engine(collide, path):
    """A row rule on orders naming ``sales.payments`` is named as table 2 (governance); the
    engine must read table 2 for it, not hr's table 3."""
    collide.state.rls_contexts["analyst"] = RLSContext(
        {1: read_rule("id IN (SELECT id FROM sales.payments)")}
    )
    _, lowered = await engine_bound(collide, path, "SELECT id FROM sales.orders")
    assert _SALES_PAYMENTS in lowered, lowered
    assert _HR_PAYMENTS not in lowered, lowered
