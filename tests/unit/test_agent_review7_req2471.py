# Copyright (c) 2026 Kenneth Stott
# Canary: 0b7c4c55-5a1e-4f3b-9d0e-7e2471a7c0d7
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2471 review 7: what an unattended run keeps when the store refuses it, the person's
attributes read again before each step, and the person's lists saved inside a run.

A run whose words the store refuses ends with the trigger's record saying only that it did not
finish (B1). An attribute of the person changed mid-run ends the run, as a role taken does (B2).
A part of the model a save puts in force at once (SAVED_AT_ONCE) moves the model's version, so
lists loosened and restored inside one run withhold its words (N7-bis).
"""

# Requirements: REQ-2471, REQ-1682, REQ-2219

from __future__ import annotations

import json
from types import SimpleNamespace

import sqlglot
from sqlalchemy import select

from provisa.agents import approvals
from provisa.api.governed_model import SAVED_AT_ONCE
from provisa.api.mcp import chat as chat_mod
from provisa.api.mcp import standing_approval
from provisa.api.mcp import tools as mcp_tools
from provisa.api.org_runtime import OrgRuntime
from provisa.core.schema_org import agent_own_actions
from tests.unit.improvement_news import no_improvement_news  # noqa: F401
from tests.unit.test_agent_standing_approval import desk  # noqa: F401
from tests.unit.test_agents_chat_page import model  # noqa: F401
from tests.unit.test_agents_entitlement_kind import org  # noqa: F401
from tests.unit.test_entitlements_api import api  # noqa: F401
from tests.unit.test_mcp_chat import _a_configured_vendor_key  # noqa: F401

SECRET = "987654-SECRET"
NOT_KEPT = "sales_desk did not finish its run for 'alice': what it did could not be kept"


async def _kept_rows(desk) -> list:  # noqa: F811
    async with desk.db.acquire() as conn:
        return (await conn.execute_core(select(agent_own_actions))).fetchall()


# -- B1: words the store refuses ------------------------------------------------------------------


async def test_closing_words_the_store_refuses_leave_the_record_saying_only_that(
    desk,  # noqa: F811
    model,  # noqa: F811
):
    """PostgreSQL text holds no NUL: the closing words are refused by the store. The trigger's
    record, which everyone who sees the trigger sees, carries none of the driver's text."""
    await desk.approve()
    model.script(
        [("run_sql", {"sql": "SELECT * FROM sales.stock"})],
        f"West order 7 holds {SECRET}.\x00",
    )
    record = await desk.fire()
    assert record.outcome == "failed"
    assert record.error == NOT_KEPT
    assert all(r.outcome != approvals.SAID for r in await _kept_rows(desk))


async def test_a_failed_runs_words_the_store_refuses_leave_the_record_saying_only_that(
    desk,  # noqa: F811
    model,  # noqa: F811
    monkeypatch,
):
    """The same where the run ended with an error and what it said is kept as FAILED."""
    await desk.approve()

    async def turn(*_a, **_k):
        yield {"type": "text", "text": f"West order 7 holds {SECRET}.\x00"}
        yield {"type": "error", "error": "the vendor stopped"}

    monkeypatch.setattr(chat_mod, "run_chat", turn)
    model.script("unused")
    record = await desk.fire()
    assert record.outcome == "failed"
    assert record.error == NOT_KEPT
    assert await _kept_rows(desk) == []


# -- B2: the person's attributes read again before each step ---------------------------------------


async def test_an_attribute_changed_mid_run_ends_the_run_before_its_next_read(
    desk,  # noqa: F811
    model,  # noqa: F811
    monkeypatch,
):
    """A row rule reads alice's ``desk``, changed from west to east after the run's first read.
    The run's second read does not happen under the value bound at its start: the run ends, as a
    role taken does, and its closing words are not kept."""
    desk.governance.rls_rules[2] = sqlglot.parse_one("status = current_setting('provisa.desk')")
    desk.state.user_attributes = {"alice": {"desk": "west"}}
    read = mcp_tools.run_sql
    seen: list[str | None] = []

    async def recording(*args, **kwargs):
        seen.append(standing_approval._values(desk.state, "viewer").get("desk"))
        answer = await read(*args, **kwargs)
        desk.state.user_attributes = {"alice": {"desk": "east"}}
        return answer

    monkeypatch.setattr(mcp_tools, "run_sql", recording)
    await desk.approve()
    model.script(
        [("run_sql", {"sql": "SELECT * FROM sales.stock"})],
        [("run_sql", {"sql": "SELECT * FROM sales.stock"})],
        f"Read twice: {SECRET}.",
    )
    record = await desk.fire()
    assert record.outcome == "refused"
    assert seen == ["west"]
    assert "east" not in (record.error or "") and "west" not in (record.error or "")
    assert all(r.outcome != approvals.SAID for r in await _kept_rows(desk))
    assert SECRET not in json.dumps(await desk.kept())


async def test_attributes_unchanged_mid_run_let_it_finish(
    desk,  # noqa: F811
    model,  # noqa: F811
    monkeypatch,
):
    """The attributes are compared, not just read: unchanged, both reads run under them and the
    words are kept with how the role read (the routes here bind no attributes of alice's, so the
    words are read back from the store, not shown)."""
    desk.governance.rls_rules[2] = sqlglot.parse_one("status = current_setting('provisa.desk')")
    desk.state.user_attributes = {"alice": {"desk": "west"}}
    read = mcp_tools.run_sql
    seen: list[str | None] = []

    async def recording(*args, **kwargs):
        seen.append(standing_approval._values(desk.state, "viewer").get("desk"))
        return await read(*args, **kwargs)

    monkeypatch.setattr(mcp_tools, "run_sql", recording)
    await desk.approve()
    model.script(
        [("run_sql", {"sql": "SELECT * FROM sales.stock"})],
        [("run_sql", {"sql": "SELECT * FROM sales.stock"})],
        "Read twice.",
    )
    record = await desk.fire()
    assert record.outcome == "succeeded"
    assert seen == ["west", "west"]
    [said] = [r for r in await _kept_rows(desk) if r.outcome == approvals.SAID]
    assert said.says == "Read twice." and said.read_as is not None


# -- N7-bis: lists saved in force at once ----------------------------------------------------------


def _mask(columns_of_stock: set[str] | None):
    """A person's entitlement mask: None is no narrowing; otherwise only those columns of
    sales.stock (table 2)."""
    if columns_of_stock is None:
        return None
    return SimpleNamespace(
        full=False,
        knows_table=lambda tid: tid == 2,
        has_column=lambda tid, c: tid == 2 and c in columns_of_stock,
    )


async def test_lists_loosened_and_restored_inside_one_run_withhold_its_words(
    desk,  # noqa: F811
    model,  # noqa: F811
    monkeypatch,
):
    """The person's held lists are loosened for the read and restored before the closing words
    are kept, each by a save that puts them in force at once (``OrgRuntime.save_read``: its
    ``saved_at`` stamp moves, ``schema_version`` does not). Both fingerprints match, but the
    model's version holds the stamps, so the words are withheld."""
    tight = _mask({"id"})
    desk.governance.entitlement_mask = tight
    read = mcp_tools.run_sql
    at = desk.state.schema_version
    stamps = iter(range(10, 100))

    def saved() -> None:
        # What OrgRuntime.save_read does to the model in force: the stamp the save read at.
        desk.state.saved_at["held_entitlements"] = next(stamps)

    async def lifted_for_the_read(*args, **kwargs):
        desk.governance.entitlement_mask = None
        saved()
        try:
            return await read(*args, **kwargs)
        finally:
            desk.governance.entitlement_mask = tight
            saved()

    monkeypatch.setattr(mcp_tools, "run_sql", lifted_for_the_read)
    await desk.approve()
    model.script([("run_sql", {"sql": "SELECT * FROM sales.stock"})], f"Stock {SECRET}.")
    await desk.fire()
    assert desk.state.schema_version == at
    [said] = [a for a in await desk.kept() if a["outcome"] == approvals.SAID]
    assert said["withheld"] is True
    assert SECRET not in json.dumps(said)


async def test_lists_tightened_inside_one_run_and_left_tight_withhold_its_words(
    desk,  # noqa: F811
    model,  # noqa: F811
    monkeypatch,
):
    """Control: the lists tightened after the read and left so, with no save stamp moved: the
    fingerprint differs, and the words are withheld."""
    read = mcp_tools.run_sql

    async def tightened_after_the_read(*args, **kwargs):
        try:
            return await read(*args, **kwargs)
        finally:
            desk.governance.entitlement_mask = _mask({"id"})

    monkeypatch.setattr(mcp_tools, "run_sql", tightened_after_the_read)
    await desk.approve()
    model.script([("run_sql", {"sql": "SELECT * FROM sales.stock"})], f"Stock {SECRET}.")
    await desk.fire()
    [said] = [a for a in await desk.kept() if a["outcome"] == approvals.SAID]
    assert said["withheld"] is True
    assert SECRET not in json.dumps(said)


async def test_a_trigger_on_a_name_spelled_otherwise_than_registered_is_refused(
    desk,  # noqa: F811
    model,  # noqa: F811
):
    """Control (review 6, N6): ``PG.SALES.STOCK`` is not the registered ``pg.sales.stock``; the
    trigger fails closed and the agent does nothing."""
    await desk.approve()
    model.script([("run_sql", {"sql": "SELECT * FROM sales.stock"})], "Done.")
    record = await desk.fire(on_table="PG.SALES.STOCK")
    assert record.outcome == "refused"
    assert desk.ran == []


class _Routed:
    """A state that routes the governed model to the bound org's runtime, as AppState does."""

    schema_boot_id = "boot"
    schema_version = 3

    def __init__(self, runtime: OrgRuntime) -> None:
        self._runtime = runtime

    def _active_runtime(self) -> OrgRuntime:
        return self._runtime


def test_a_save_put_in_force_at_once_moves_the_models_version():
    """``model_now`` reads the stamps a save of each SAVED_AT_ONCE part leaves on the model in
    force of the bound org's runtime: a save that restores what an earlier one loosened still
    moves it on, with no rebuild."""
    runtime = OrgRuntime(org_id="acme")
    state = _Routed(runtime)
    before = standing_approval.model_now(state)
    for part in SAVED_AT_ONCE - {"idp_entitlements"}:
        assert runtime.save_read({part: getattr(runtime.served_model, part)}, 5) is None
        loosened = standing_approval.model_now(state)
        assert runtime.save_read({part: getattr(runtime.served_model, part)}, 6) is None
        restored = standing_approval.model_now(state)
        assert before != loosened != restored != before
        before = restored
    assert runtime.save_idp_lists("alice", None, 7) is None
    assert standing_approval.model_now(state) != before
    assert state.schema_version == 3
