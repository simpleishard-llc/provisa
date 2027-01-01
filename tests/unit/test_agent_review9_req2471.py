# Copyright (c) 2026 Kenneth Stott
# Canary: 5d0f6a83-9c2e-47b1-8e64-1fb7a90c3d52
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2471 review 9: how a failed action's error is kept when a row rule changed while it ran.

The error is kept as the rest of the action is: shown while the role reads as it did when the
action was kept, withheld when a rule changed in between, whichever way.
"""

# Requirements: REQ-2471

from __future__ import annotations

import json
from decimal import Decimal

import pytest
import sqlglot

from provisa.agents import approvals
from provisa.api.mcp import standing_approval
from provisa.api.mcp import tools as mcp_tools
from tests.unit.improvement_news import no_improvement_news  # noqa: F401
from tests.unit.test_agent_approval_rows_kept import COVERS, _write
from tests.unit.test_agent_standing_approval import desk  # noqa: F401
from tests.unit.test_agents_chat_page import model  # noqa: F401
from tests.unit.test_agents_entitlement_kind import org  # noqa: F401
from tests.unit.test_entitlements_api import api  # noqa: F401
from tests.unit.test_mcp_chat import _a_configured_vendor_key  # noqa: F401

QUOTED = "west 987654"
INSERT = "INSERT INTO sales.orders (id, status) VALUES (99, 'x')"
UPDATE = "UPDATE sales.orders SET status = 'closed' WHERE id = 7"


def _runs(desk, monkeypatch, matches, run, *, rule_moves: bool) -> None:  # noqa: F811
    """The statements ``matches`` names are answered by ``run(read, args, kwargs)``;
    ``rule_moves``: the row rule of the orders is lifted while each runs and restored after it."""
    read = mcp_tools.run_sql
    east = sqlglot.parse_one("region = 'east'")
    if rule_moves:
        desk.governance.rls_rules[1] = east

    async def routed(*args, **kwargs):
        if not matches(args[2]):
            return await read(*args, **kwargs)
        if rule_moves:
            desk.governance.rls_rules.pop(1)
            desk.state.schema_version += 1
        try:
            return await run(read, args, kwargs)
        finally:
            if rule_moves:
                desk.governance.rls_rules[1] = east
                desk.state.schema_version += 1

    monkeypatch.setattr(mcp_tools, "run_sql", routed)


def _is_insert(sql: str) -> bool:
    return sql.lstrip().upper().startswith("INSERT")


async def _failing(_read, _args, _kwargs):
    raise RuntimeError(f"duplicate key: {QUOTED}")


async def test_a_key_refused_after_its_read_met_another_rule_is_withheld(desk, model, monkeypatch):  # noqa: F811
    async def odd_key(read, args, kwargs):
        answer = await read(*args, **kwargs)
        return {**answer, "rows": [{**r, "id": Decimal("987654.321")} for r in answer["rows"]]}

    _runs(desk, monkeypatch, lambda sql: "OVER" in sql, odd_key, rule_moves=True)
    await desk.approve(COVERS)
    model.script([_write(UPDATE)], "Done.")
    await desk.say()
    [did] = await desk.kept()
    assert did["outcome"] == approvals.FAILED
    assert did["withheld"] is True
    assert "987654.321" not in json.dumps(did)


async def test_an_error_made_while_a_rule_moved_is_withheld(desk, model, monkeypatch):  # noqa: F811
    _runs(desk, monkeypatch, _is_insert, _failing, rule_moves=True)
    await desk.approve(COVERS)
    model.script([_write(INSERT)], "Done.")
    await desk.say()
    [did] = await desk.kept()
    assert did["outcome"] == approvals.FAILED
    assert did["withheld"] is True
    assert QUOTED not in json.dumps(did)


async def test_an_error_made_while_no_rule_moved_is_shown(desk, model, monkeypatch):  # noqa: F811
    _runs(desk, monkeypatch, _is_insert, _failing, rule_moves=False)
    await desk.approve(COVERS)
    model.script([_write(INSERT)], "Done.")
    await desk.say()
    [did] = await desk.kept()
    assert did["outcome"] == approvals.FAILED
    assert did["withheld"] is False
    assert QUOTED in did["error"]


async def test_an_error_made_as_the_role_is_taken_is_kept_and_withheld(desk, model, monkeypatch):  # noqa: F811
    governance = standing_approval._governance
    taken: list[str] = []

    def held(state, role):
        if role in taken:
            raise KeyError(role)
        return governance(state, role)

    async def failing_as_taken(_read, _args, _kwargs):
        taken.append("viewer")
        raise RuntimeError(f"duplicate key: {QUOTED}")

    monkeypatch.setattr(standing_approval, "_governance", held)
    _runs(desk, monkeypatch, _is_insert, failing_as_taken, rule_moves=False)
    await desk.approve(COVERS)
    model.script([_write(INSERT)], "Done.")
    await desk.say()
    assert taken == ["viewer"]
    taken.clear()
    [did] = await desk.kept()
    assert did["outcome"] == approvals.FAILED
    assert did["withheld"] is True
    assert QUOTED not in json.dumps(did)


@pytest.mark.parametrize("rule_moves", [True, False])
async def test_an_answered_questions_error_is_kept_the_same_way(
    desk,  # noqa: F811
    model,  # noqa: F811
    monkeypatch,
    rule_moves,
):
    _runs(desk, monkeypatch, _is_insert, _failing, rule_moves=rule_moves)
    await desk.approve(COVERS)
    model.script([(approvals.ASK, {"question": "Add 99?", "sql": INSERT})], "Asked.")
    await desk.fire()
    [question] = [a for a in await desk.kept() if a["outcome"] == approvals.WAITING]
    answered = await desk.client.post(
        f"/admin/agents/sales_desk/questions/{question['id']}", json={"run": True}
    )
    assert answered.status_code == 200
    [did] = [a for a in answered.json()["actions"] if a["id"] == question["id"]]
    assert did["outcome"] == approvals.FAILED
    assert did["withheld"] is rule_moves
    assert (QUOTED in answered.text) is not rule_moves
