# Copyright (c) 2026 Kenneth Stott
# Canary: 0b7c4c55-5a1e-4f3b-9d0e-7e2471a7c0d9
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2471 review 8: the person's provider lists read again before each step of an unattended
run, and the rows a write reads, when the store does not keep them.

Lists the identity provider sends that change mid-run end the run, as changed attributes do (B1).
A refused keep of the rows a write reads, or of how it ended, is told, kept and logged by a fixed
text, never the store's own, which quotes them (B2).
"""

# Requirements: REQ-2471, REQ-2219

from __future__ import annotations

import json
from dataclasses import replace


import sqlglot
from sqlalchemy import select

from provisa.agents import approvals
from provisa.api.mcp import tools as mcp_tools
from provisa.auth.models import OWNER_LISTS_CLAIM, lists_claim
from provisa.core.schema_org import agent_own_actions
from provisa.entitlements import runtime as ent_runtime
from tests.unit.improvement_news import no_improvement_news  # noqa: F401
from tests.unit.test_agent_approval_rows_kept import COVERS, _write
from tests.unit.test_agent_standing_approval import desk  # noqa: F401
from tests.unit.test_agents_chat_page import model  # noqa: F401
from tests.unit.test_agents_entitlement_kind import org  # noqa: F401
from tests.unit.test_entitlements_api import api  # noqa: F401
from tests.unit.test_mcp_chat import _a_configured_vendor_key  # noqa: F401

SECRET = "987654-SECRET"
WIDE = {"viewer": {"domains": ["sales", "hr"]}}
NARROW = {"viewer": {"domains": ["sales"]}}


async def _kept_rows(desk) -> list:  # noqa: F811
    async with desk.db.acquire() as conn:
        return (await conn.execute_core(select(agent_own_actions))).fetchall()


def _as_lists(lists: dict) -> dict:
    return {r: {k: tuple(v) for k, v in ks.items()} for r, ks in lists.items()}


def _provider_sending(monkeypatch, sent: dict, asked: list) -> None:
    """An identity provider that sends ``sent["lists"]`` each time it is asked."""

    class _Provider:
        async def with_owner_lists(self, token):
            asked.append(sent["lists"])
            return replace(
                token,
                raw_claims={**token.raw_claims, **lists_claim(_as_lists(sent["lists"]))},
                entitlements_claim=OWNER_LISTS_CLAIM,
                owner_roles=[],
            )

    monkeypatch.setattr("provisa.auth.wiring.build_auth_provider", lambda *_a, **_k: _Provider())


def _reads_bound(monkeypatch, sent: dict, then: dict | None) -> list[dict]:
    """The lists each read is bound to; after the first read the provider sends ``then``."""
    read = mcp_tools.run_sql
    bound: list[dict] = []

    async def recording(*args, **kwargs):
        request = ent_runtime._current.get()
        assert request is not None
        bound.append({r: {k: list(v) for k, v in ks.items()} for r, ks in request.idp.items()})
        answer = await read(*args, **kwargs)
        if then is not None:
            sent["lists"] = then
        return answer

    monkeypatch.setattr(mcp_tools, "run_sql", recording)
    return bound


# -- B1: the provider's lists ----------------------------------------------------------------------


async def test_provider_lists_narrowed_mid_run_end_the_run_before_its_next_read(
    desk,  # noqa: F811
    model,  # noqa: F811
    monkeypatch,
):
    """alice's provider sends wide lists at the run's start and narrow ones after its first read.
    The second read is not made under the wide lists: the run ends, as a changed attribute ends
    it, its record names no list, and its closing words are not kept."""
    sent = {"lists": WIDE}
    asked: list[dict] = []
    _provider_sending(monkeypatch, sent, asked)
    bound = _reads_bound(monkeypatch, sent, NARROW)
    await desk.approve()
    model.script(
        [("run_sql", {"sql": "SELECT * FROM sales.stock"})],
        [("run_sql", {"sql": "SELECT * FROM sales.stock"})],
        f"Read twice: {SECRET}.",
    )
    record = await desk.fire()
    assert record.outcome == "refused"
    assert NARROW in asked
    assert bound == [WIDE]
    assert "hr" not in (record.error or "") and "domains" not in (record.error or "")
    assert all(r.outcome != approvals.SAID for r in await _kept_rows(desk))
    assert SECRET not in json.dumps(await desk.kept())


async def test_provider_lists_unchanged_mid_run_let_it_finish(
    desk,  # noqa: F811
    model,  # noqa: F811
    monkeypatch,
):
    """The lists are compared, not just read: unchanged, both reads run under them and the
    closing words are kept."""
    sent = {"lists": WIDE}
    asked: list[dict] = []
    _provider_sending(monkeypatch, sent, asked)
    bound = _reads_bound(monkeypatch, sent, None)
    await desk.approve()
    model.script(
        [("run_sql", {"sql": "SELECT * FROM sales.stock"})],
        [("run_sql", {"sql": "SELECT * FROM sales.stock"})],
        "Read twice.",
    )
    record = await desk.fire()
    assert record.outcome == "succeeded"
    assert bound == [WIDE, WIDE]
    [said] = [r for r in await _kept_rows(desk) if r.outcome == approvals.SAID]
    assert said.says == "Read twice." and said.read_as is not None


# -- B2: the rows a write reads, refused by the store ----------------------------------------------


def _rows_with_a_nul(monkeypatch) -> None:
    """Each row the write touches holds a NUL, which the store's JSONB refuses."""
    read = mcp_tools.run_sql

    async def nul_row(*args, **kwargs):
        answer = await read(*args, **kwargs)
        if "OVER" not in args[2]:
            return answer
        return {**answer, "rows": [{**r, "status": f"west {SECRET}\x00"} for r in answer["rows"]]}

    monkeypatch.setattr(mcp_tools, "run_sql", nul_row)


async def test_rows_a_write_reads_that_the_store_refuses_are_not_in_its_error(
    desk,  # noqa: F811
    model,  # noqa: F811
    monkeypatch,
    caplog,
):
    """The store refuses the rows the write reads: the action's row, the model and the log are
    told a fixed text, and none of the store's, which quotes the rows."""
    _rows_with_a_nul(monkeypatch)
    await desk.approve(COVERS)
    model.script([_write("UPDATE sales.orders SET status = 'closed' WHERE id = 7")], "Done.")
    with caplog.at_level("INFO"):
        await desk.say()
    [did] = await desk.kept()
    assert did["outcome"] == "failed"
    assert "SECRET" not in did["error"] and "UntranslatableCharacter" not in did["error"]
    assert "could not be kept" in did["error"]
    told = json.dumps(model.calls()[-1].messages, default=str)
    assert "SECRET" not in told and "UntranslatableCharacter" not in told
    assert SECRET not in caplog.text and "UntranslatableCharacter" not in caplog.text


async def test_answering_a_question_logs_no_text_of_a_refused_keep(
    desk,  # noqa: F811
    model,  # noqa: F811
    monkeypatch,
    caplog,
):
    """The person answers a waiting question whose rows the store refuses to keep: the log holds
    no traceback and none of the store's text; the question's row says it could not be kept."""
    await desk.approve(COVERS)
    ask = (
        approvals.ASK,
        {"question": "Close order 7?", "sql": "UPDATE sales.orders SET status = 'x' WHERE id = 7"},
    )
    model.script([ask], "Asked.")
    await desk.fire()
    [question] = [a for a in await desk.kept() if a["outcome"] == "waiting"]
    _rows_with_a_nul(monkeypatch)
    with caplog.at_level("INFO"):
        answered = await desk.client.post(
            f"/admin/agents/sales_desk/questions/{question['id']}", json={"run": True}
        )
    assert answered.status_code == 200, answered.text
    assert not [r for r in caplog.records if r.exc_info]
    assert SECRET not in caplog.text and "UntranslatableCharacter" not in caplog.text
    [failed] = [a for a in await desk.kept() if a["id"] == question["id"]]
    assert failed["outcome"] == "failed"
    assert "SECRET" not in failed["error"] and "could not be kept" in failed["error"]


async def test_rows_read_in_a_loosened_window_are_not_in_the_error_when_their_keep_fails(
    desk,  # noqa: F811
    model,  # noqa: F811
    monkeypatch,
):
    """A rule is lifted for the read of the rows the write touches and restored after it (the
    model rebuilt by each change), and a value read holds a NUL, which the store refuses. The
    rows' own withholding never lands, so nothing of them may reach the action's row, which its
    failure withholds (review 9), or the model."""
    east = sqlglot.parse_one("region = 'east'")
    desk.governance.rls_rules[1] = east
    read = mcp_tools.run_sql

    async def lifted_for_the_rows_read(*args, **kwargs):
        if "OVER" not in args[2]:
            return await read(*args, **kwargs)
        desk.governance.rls_rules.pop(1, None)
        desk.state.schema_version += 1
        try:
            answer = await read(*args, **kwargs)
            return {
                **answer,
                "rows": [{**r, "status": f"west {SECRET}\x00"} for r in answer["rows"]],
            }
        finally:
            desk.governance.rls_rules[1] = east
            desk.state.schema_version += 1

    monkeypatch.setattr(mcp_tools, "run_sql", lifted_for_the_rows_read)
    await desk.approve(COVERS)
    model.script([_write("UPDATE sales.orders SET status = 'closed' WHERE id = 7")], "Done.")
    await desk.say()
    [did] = await desk.kept()
    assert did["outcome"] == "failed"
    assert did["withheld"] is True and did["error"] is None  # a rule changed while it ran
    [row] = await _kept_rows(desk)
    assert "SECRET" not in row.error
    assert "UntranslatableCharacter" not in row.error
    told = json.dumps(model.calls()[-1].messages, default=str)
    assert "SECRET" not in told


async def test_a_failed_write_whose_error_the_store_refuses_is_told_by_a_fixed_text(
    desk,  # noqa: F811
    model,  # noqa: F811
    monkeypatch,
    caplog,
):
    """The write fails with an error the store refuses to keep (a NUL): the model and the log
    are told that why could not be kept, and none of the store's text."""
    read = mcp_tools.run_sql

    async def refused_write(*args, **kwargs):
        if args[2].lstrip().upper().startswith("UPDATE"):
            raise RuntimeError(f"west {SECRET}\x00")
        return await read(*args, **kwargs)

    monkeypatch.setattr(mcp_tools, "run_sql", refused_write)
    await desk.approve(COVERS)
    model.script([_write("UPDATE sales.orders SET status = 'closed' WHERE id = 7")], "Done.")
    with caplog.at_level("INFO"):
        await desk.say()
    told = json.dumps(model.calls()[-1].messages, default=str)
    assert "why could not be kept" in told
    assert "SECRET" not in told
    assert "SECRET" not in caplog.text


async def test_a_made_change_whose_end_the_store_refuses_says_it_was_made(
    desk,  # noqa: F811
    model,  # noqa: F811
    monkeypatch,
    caplog,
):
    """The change is made and the store refuses to keep that it succeeded: the model is told it
    was made and not to make it again, and neither it nor the log gets the store's text."""
    ended = approvals.ended

    async def refused_success(conn, action_id, outcome, **kwargs):
        if outcome == approvals.SUCCEEDED:
            raise RuntimeError(f"refused: {SECRET}")
        await ended(conn, action_id, outcome, **kwargs)

    monkeypatch.setattr(approvals, "ended", refused_success)
    await desk.approve(COVERS)
    model.script([_write("UPDATE sales.orders SET status = 'closed' WHERE id = 7")], "Done.")
    with caplog.at_level("INFO"):
        await desk.say()
    told = json.dumps(model.calls()[-1].messages, default=str)
    assert "the change was made" in told and "do not make it again" in told
    assert "SECRET" not in told
    assert "SECRET" not in caplog.text
