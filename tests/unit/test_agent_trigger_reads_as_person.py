# Copyright (c) 2026 Kenneth Stott
# Canary: 9a4e7c21-5b36-4f80-a2d9-6e1f03b7c845
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An agent a trigger starts reads what it is given as the person reads it (REQ-2471, review 5).

A trigger gives the agent the table and the event, never the rows a change carried: it reads them
through ``run_sql`` as the person's role. What it keeps is fingerprinted before its first read and
again when kept, so a rule changed in between withholds it; a run's error is kept the same way,
and the trigger's record says only that the run failed. The fingerprint holds the person's
entitlement mask and the session values a row rule reads.
"""

# Requirements: REQ-2471, REQ-2054, REQ-2219, REQ-1682

from __future__ import annotations

import json
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
import sqlglot

from provisa.agents import approvals
from provisa.api.mcp import chat as chat_mod
from provisa.api.mcp import standing_approval
from provisa.api.mcp import tools as mcp_tools
from provisa.auth.derived_roles import session_vars_scope
from provisa.compiler.stage2 import GovernanceContext
from provisa.entitlements import runtime
from provisa.scheduler.trigger_runs import run_trigger
from provisa.security.masking import MaskingRule, MaskType
from tests.pg_control_plane import ORG
from tests.unit.improvement_news import no_improvement_news  # noqa: F401  (autouse)
from tests.unit.test_agent_standing_approval import _act, desk  # noqa: F401
from tests.unit.test_agents_chat_page import model  # noqa: F401
from tests.unit.test_agents_entitlement_kind import _identity, org  # noqa: F401
from tests.unit.test_entitlements_api import api  # noqa: F401
from tests.unit.test_mcp_chat import _a_configured_vendor_key  # noqa: F401  (autouse)

SECRET = "987654-SECRET"
EAST = sqlglot.parse_one("region = 'east'")


def _said(kept: list[dict]) -> dict:
    [said] = [a for a in kept if a["outcome"] == approvals.SAID]
    return said


async def _fire(table: str, given: dict, event: str = "change") -> str:
    trigger = {
        "id": "stock",
        "kind": "agent",
        "agent": "sales_desk",
        "person": "alice",
        "args": {},
        "on_table": table,
        "on_event": event,
    }
    return await run_trigger(
        trigger, ORG, given=given, fired_by=f"{event}:{table}", due_at=datetime.now(UTC)
    )


# -- B1: the rows of a change are read, not given ---------------------------------------------------


async def test_the_rows_a_change_carried_are_not_given_to_the_agent(desk, model):  # noqa: F811
    """sales.stock's status is masked for the role. The landed rows reached the model whole."""
    rule = MaskingRule(mask_type=MaskType.constant, value="***")
    desk.governance.masking_rules[(2, "status")] = (rule, "text")
    await desk.approve()
    model.script("Looked.")
    table = "pg.sales.stock"
    given = {"table": table, "changes": [{"operation": "insert", "row": {"status": SECRET}}]}
    assert await _fire(table, given) == "succeeded"
    [sent] = model.calls()
    opening = json.dumps(sent.messages, default=str)
    assert SECRET not in opening
    assert table in opening and "run_sql" in opening


async def test_a_trigger_on_a_table_the_role_does_not_read_does_not_run(desk, model):  # noqa: F811
    """REQ-2471 (review 6, N6): a trigger on hr.salaries, which the role does not read (written by
    config, or saved before the role lost it), is refused before the run starts: the run's record
    names only the person, the role and the table, nothing is read, and nothing is kept. A run
    that started would have ended otherwise (the model is given no reply to make)."""
    desk.state.tables.append(
        {"id": 5, "source_id": "pg", "schema_name": "hr", "table_name": "salaries", "columns": []}
    )
    await desk.approve()
    record = await desk.fire(on_table="pg.hr.salaries")
    assert record.outcome == "refused"
    assert record.error == (
        "'alice' acting as 'viewer' does not read pg.hr.salaries, so sales_desk does not run on "
        "its changes"
    )
    assert desk.ran == []
    assert await desk.kept() == []


async def test_the_reason_and_error_of_an_event_are_not_given_to_the_agent(desk, model):  # noqa: F811
    await desk.approve()
    model.script("Looked.")
    given = {
        "table": "pg.sales.stock",
        "event": "quarantine",
        "reason": f"row {SECRET} broke a rule",
        "error": f"value {SECRET}",
    }
    assert await _fire("pg.sales.stock", given, "quarantine") == "succeeded"
    [sent] = model.calls()
    opening = json.dumps(sent.messages, default=str)
    assert SECRET not in opening
    assert "quarantine" in opening and "sales.stock" in opening


async def test_an_agent_trigger_is_saved_only_on_a_table_the_persons_role_reads(
    desk,  # noqa: F811
    monkeypatch,
):
    from provisa.api.admin import schema_mutation_ops as ops

    async def _pool():
        return desk.db

    monkeypatch.setattr("provisa.api.admin._table_ops._get_pool", _pool)
    monkeypatch.setattr(ops, "reschedule_org_triggers", AsyncMock())
    columns = [{"column_name": "id", "is_primary_key": True}]
    desk.state.tables = [
        {"id": 2, "source_id": "pg", "schema_name": "sales", "table_name": "stock", "columns": []},
        {"id": 5, "source_id": "pg", "schema_name": "hr", "table_name": "salaries", "columns": []},
    ]
    desk.state.tables[0]["columns"] = columns
    identity = _identity("alice", "viewer")
    request: Any = SimpleNamespace(
        headers={}, state=SimpleNamespace(identity=identity, active_org_id=ORG, role="viewer")
    )

    async def save(trigger_id: str, on_table: str):
        given = (trigger_id, "Stock", None, "agent", None, None, None)
        return await ops.create_scheduled_task_op(
            request, *given, on_table=on_table, agent="sales_desk"
        )

    with runtime.entitlements_scope(identity):
        refused = await save("salaries", "pg.hr.salaries")
        assert (refused.success, refused.code) == (False, "schema.trigger_table_unread")
        assert "pg.hr.salaries" in refused.message
        saved = await save("stock", "pg.sales.stock")
    assert saved.success, saved.message


def test_a_table_every_column_of_which_is_withheld_is_not_read():
    gov = GovernanceContext()
    gov.role_id = "viewer"
    gov.table_map = {"sales.stock": 2, "stock": 2, "sales.notes": 4}
    gov.visible_columns = {2: None, 4: frozenset()}
    state = SimpleNamespace(
        tables=[
            {"id": 2, "source_id": "pg", "schema_name": "sales", "table_name": "stock"},
            {"id": 4, "source_id": "pg", "schema_name": "sales", "table_name": "notes"},
            {"id": 5, "source_id": "pg", "schema_name": "hr", "table_name": "salaries"},
        ]
    )
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(standing_approval, "_governance", lambda _state, _role: gov)
        reads = standing_approval.reads_table
        assert reads(state, "viewer", "pg.sales.stock")
        assert not reads(state, "viewer", "pg.sales.notes")
        assert not reads(state, "viewer", "pg.hr.salaries")


# -- B2: fingerprinted before the first read and again when kept ------------------------------------


def _then_rule(desk, rule: Any):  # noqa: F811
    """run_sql that reads, then sets sales.stock's row rule to ``rule`` (None: removes it)."""
    read = mcp_tools.run_sql

    async def read_then_rule(*args, **kwargs):
        try:
            return await read(*args, **kwargs)
        finally:
            if rule is None:
                desk.governance.rls_rules.pop(2, None)
            else:
                desk.governance.rls_rules[2] = rule

    return read_then_rule


async def test_words_read_before_a_rule_tightened_mid_run_are_withheld(desk, model, monkeypatch):  # noqa: F811
    monkeypatch.setattr(mcp_tools, "run_sql", _then_rule(desk, EAST))
    await desk.approve()
    model.script([("run_sql", {"sql": "SELECT * FROM sales.stock"})], "Order 7 is open.")
    await desk.fire()
    assert desk.governance.rls_rules.get(2) is not None
    said = _said(await desk.kept())
    assert (said["says"], said["withheld"]) == (None, True)


async def test_words_read_while_a_rule_was_loosened_stay_withheld_once_it_is_restored(
    desk,  # noqa: F811
    model,  # noqa: F811
    monkeypatch,
):
    desk.governance.rls_rules[2] = EAST
    monkeypatch.setattr(mcp_tools, "run_sql", _then_rule(desk, None))
    await desk.approve()
    model.script([("run_sql", {"sql": "SELECT * FROM sales.stock"})], "Order 7 is open.")
    await desk.fire()
    desk.governance.rls_rules[2] = EAST  # restored: the role reads as it did when the run began
    said = _said(await desk.kept())
    assert (said["says"], said["withheld"]) == (None, True)


async def test_an_action_after_a_rule_changed_mid_turn_is_kept_withheld(desk, model, monkeypatch):  # noqa: F811
    monkeypatch.setattr(mcp_tools, "run_sql", _then_rule(desk, EAST))
    await desk.approve()
    model.script(
        [("run_sql", {"sql": "SELECT * FROM sales.stock"})], [_act(10)], "Reordered for order 7."
    )
    await desk.say()
    [did] = [a for a in await desk.kept() if a["outcome"] == approvals.SUCCEEDED]
    assert (did["arguments"], did["withheld"]) == (None, True)


async def test_a_question_after_a_rule_changed_mid_run_is_kept_withheld(desk, model, monkeypatch):  # noqa: F811
    monkeypatch.setattr(mcp_tools, "run_sql", _then_rule(desk, EAST))
    await desk.approve()
    ask = (approvals.ASK, {"question": "Order 7 is open: reorder?"})
    model.script([("run_sql", {"sql": "SELECT * FROM sales.stock"})], [ask], "Asked.")
    await desk.fire()
    [question] = [a for a in await desk.kept() if a["outcome"] == approvals.WAITING]
    assert (question["says"], question["withheld"]) == (None, True)


async def test_words_kept_with_nothing_changed_are_shown(desk, model):  # noqa: F811
    await desk.approve()
    model.script([("run_sql", {"sql": "SELECT * FROM sales.stock"})], "Order 7 is open.")
    await desk.fire()
    said = _said(await desk.kept())
    assert (said["says"], said["withheld"]) == ("Order 7 is open.", False)


# -- N4: a run's error is kept as its words are ------------------------------------------------------


@pytest.mark.parametrize("ending", ["error", "unanswered"])
async def test_a_runs_error_is_kept_for_the_person_and_not_on_the_trigger(
    desk,  # noqa: F811
    model,  # noqa: F811
    monkeypatch,
    ending,
):
    await desk.approve()

    async def run_chat(*_, **__):
        if ending == "error":
            yield {"type": "error", "error": f"order {SECRET} could not be read"}
        else:
            yield {"type": "text", "text": f"run_sql failed: {SECRET}", "unanswered": True}
        yield {"type": "done"}

    monkeypatch.setattr(chat_mod, "run_chat", run_chat)
    keep = AsyncMock()
    monkeypatch.setattr("provisa.scheduler.trigger_load.keep", keep)
    record = await desk.fire()
    assert record.outcome == "failed"
    assert SECRET not in record.error
    [[_state, measured], _] = keep.call_args
    assert SECRET not in measured.error
    [failed] = [a for a in await desk.kept() if a["outcome"] == approvals.FAILED]
    assert SECRET in failed["error"] and failed["triggerId"] == "stock"
    desk.governance.rls_rules[2] = EAST
    [failed] = [a for a in await desk.kept() if a["outcome"] == approvals.FAILED]
    assert (failed["error"], failed["withheld"]) == (None, True)


async def test_an_approval_missing_is_still_said_on_the_trigger(desk, model):  # noqa: F811
    model.script("Done.")
    record = await desk.fire()
    assert record.outcome == "refused" and "no approval" in record.error


# -- N5: the person's mask and the values a rule reads -----------------------------------------------


class _Mask:
    """A mask that narrows: of table 2 it leaves ``columns``."""

    full = False
    hash = "h"

    def __init__(self, columns: set[str]) -> None:
        self._columns = columns

    def knows_table(self, table_id: int) -> bool:
        return table_id == 2

    def has_column(self, table_id: int, column: str) -> bool:
        return table_id != 2 or column in self._columns


def _gov() -> GovernanceContext:
    gov = GovernanceContext()
    gov.role_id = "viewer"
    gov.table_map = {"sales.stock": 2}
    gov.all_columns = {2: [("id", "integer"), ("status", "text")]}
    gov.visible_columns = {2: None}
    return gov


def test_a_narrower_entitlement_mask_reads_otherwise():
    gov = _gov()
    state = SimpleNamespace(roles={"viewer": {}})
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(standing_approval, "_governance", lambda _state, _role: gov)
        kept = standing_approval.reads_as_every(state, "viewer")
        gov.entitlement_mask = _Mask({"id", "status"})
        assert standing_approval.still_read_as(state, "viewer", kept) is False
        kept = standing_approval.reads_as_every(state, "viewer")
        gov.entitlement_mask = _Mask({"id"})
        assert standing_approval.still_read_as(state, "viewer", kept) is False
        gov.entitlement_mask = _Mask({"id", "status"})
        assert standing_approval.still_read_as(state, "viewer", kept) is True


def test_another_value_of_what_a_row_rule_reads_reads_otherwise():
    gov = _gov()
    gov.rls_rules = {2: sqlglot.parse_one("region = current_setting('provisa.region')")}
    state = SimpleNamespace(roles={"viewer": {}})
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(standing_approval, "_governance", lambda _state, _role: gov)
        with session_vars_scope({"region": "east", "token_name": "a"}):
            kept = standing_approval.reads_as_every(state, "viewer")
        with session_vars_scope({"region": "west", "token_name": "a"}):
            assert standing_approval.still_read_as(state, "viewer", kept) is False
        # A value no rule reads changes nothing.
        with session_vars_scope({"region": "east", "token_name": "b"}):
            assert standing_approval.still_read_as(state, "viewer", kept) is True
