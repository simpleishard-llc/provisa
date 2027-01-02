# Copyright (c) 2026 Kenneth Stott
# Canary: 5b1f6a0e-7c43-4d0b-9a52-3e8d41c7b6f9
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What tables a governed statement read is noted as its plan runs, for an agent's paused answer
(REQ-2469): those it names, those a row rule reads and those behind a view. What a command read
is not known."""

# Requirements: REQ-2469

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from provisa.api.data import action_exec
from provisa.api.errors import ApiError
from provisa.api.mcp import standing_approval
from provisa.audit.context import TablesRead, note_plan_read, noting_tables_read
from provisa.compiler.rls import RLSContext
from provisa.pgwire import _pipeline
from tests.unit import test_view_route as views
from tests.unit.test_buffered_auto_threshold import _decision
from tests.unit.test_req_913_one_parse import CUSTOMERS, ORDERS, as_rule, planning  # noqa: F401


async def _ran(sql: str) -> TablesRead:
    """What is noted of ``sql``, governed, as a terminal is about to run its plan."""
    read = TablesRead()
    with noting_tables_read(read):
        plan = await _pipeline._govern_and_route(sql, "analyst")
        _pipeline.require_governed_plan(plan)
    return read


async def test_the_tables_a_statement_names(planning):  # noqa: F811
    assert await _ran("SELECT id FROM sales.orders") == TablesRead({ORDERS})


async def test_a_table_a_row_rule_reads(planning):  # noqa: F811
    rule = as_rule("id IN (SELECT customer_id FROM sales.orders)")
    planning.rls_contexts = {"analyst": RLSContext(rules={CUSTOMERS: rule})}
    read = await _ran("SELECT name FROM sales.customers")
    assert read == TablesRead({CUSTOMERS, ORDERS})


@pytest.fixture
def _org(bind_org):
    bind_org("org-a")


@pytest.mark.usefixtures("_org")
@pytest.mark.parametrize("kept", [False, True], ids=["expanded", "stored rows"])
async def test_a_view_and_the_table_behind_it(monkeypatch, kept):
    import provisa.api.app as app_mod
    from provisa.pgwire import governed_plan

    monkeypatch.setattr(governed_plan, "_rebuild_in_progress", lambda: False)
    state = views._state(kept=kept)
    monkeypatch.setattr(app_mod, "state", state, raising=False)
    decided = AsyncMock(side_effect=_decision("DIRECT"))
    with patch.object(_pipeline, "_optimize_and_route", new=decided):
        read = await _ran("SELECT id FROM sales.order_totals")
    assert read == TablesRead({2} if kept else {1, 2})
    reading = standing_approval.reading_of(state, "analyst")
    assert reading.with_behind(read.ids) == {1, 2}


def test_a_plan_that_did_not_say_what_it_reads_may_have_read_any_table():
    for unsaid in ({"read_table_ids": None}, {"views_expanded": None}):
        plan = {"table_ids": (1,), "read_table_ids": (1,), "views_expanded": ()} | unsaid
        read = TablesRead()
        with noting_tables_read(read):
            note_plan_read(SimpleNamespace(**plan))
        assert read == TablesRead({1}, any_table=True)


async def test_a_command_may_have_read_any_table():
    read = TablesRead()
    state = SimpleNamespace(tracked_functions={}, tracked_webhooks={}, undefined_commands={})
    with noting_tables_read(read), pytest.raises(ApiError):
        await action_exec.invoke_tracked_function("sales.stock", {}, state, "analyst")
    assert read.any_table
