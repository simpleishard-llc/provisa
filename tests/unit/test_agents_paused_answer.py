# Copyright (c) 2026 Kenneth Stott
# Canary: 18a4fde5-3620-4469-a0d8-2afb8f18bfe2
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An agent's answer that pauses for a person's browser goes on with all it had said and read, which
the server keeps for that person, role and agent, while the role reads each table it read as it did.

The model and the data are faked, on both vendor paths; what is kept is in a control plane."""

# Requirements: REQ-2469, REQ-1850

from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace
from typing import Any

import pytest
import sqlglot
from sqlalchemy import select, update

from provisa.agents import paused
from provisa.api.mcp import chat as chat_mod, standing_approval, tools as mcp_tools
from provisa.api.mcp.polly_person import Person
from provisa.audit.context import TablesRead, note_command_run, note_plan_read
from provisa.core.db import init_schema
from provisa.core.schema_org import paused_agent_answers
from provisa.security.masking import MaskingRule, MaskType
from tests.pg_control_plane import SCHEMA_SQL
from tests.unit import test_agent_review6_req2471 as model_of_two_domains
from tests.unit.test_agents_chat_page import (
    _a_configured_vendor_key,  # noqa: F401 - autouse
    DRIVERS,
    SALES,
    _turn,
    data,  # noqa: F811, F401 - a fixture
    model,  # noqa: F401 - a fixture
)
from tests.unit.test_mcp_chat import _developer_state

QUESTION = {"role": "user", "content": "How are sales?"}
CHOICE = ("present_choice", {"question": "Which?", "options": ["a", "b"], "mode": "single"})
STATEMENT = SALES[1]["sql"]
#: The registered tables the statements read, by id.
IDS = {"sales.orders": 1, "sales.drivers": 2, "sales.new": 3}


#: As the product has it: ``desk`` stands another in its place.
_REAL_READING_OF = standing_approval.reading_of


def _reads(**tables: str) -> str:
    """What ``standing_approval.reads_as_every`` says of a role that reads ``tables`` so."""
    return json.dumps({"role": "analyst", "tables": {"sales.orders": "whole", **tables}})


def _reading(reads: str) -> standing_approval.Reading:
    return standing_approval.Reading(reads, IDS, lambda ids: ids, lambda: False)


def _note_reads(monkeypatch: Any) -> None:
    """A statement's plan notes the tables it names, as the pipeline does."""
    answered = mcp_tools.run_sql

    async def run_sql(state, role, sql, **given):
        ids = tuple(
            IDS[f"{t.db}.{t.name}"] for t in sqlglot.parse_one(sql).find_all(sqlglot.exp.Table)
        )
        plan = {"table_ids": ids, "read_table_ids": ids, "views_expanded": (), "classes_read": ()}
        note_plan_read(SimpleNamespace(**plan))
        return await answered(state, role, sql, **given)

    monkeypatch.setattr(mcp_tools, "run_sql", run_sql)


@pytest.fixture
def desk(control_plane, monkeypatch, data):  # noqa: F811
    """``say(messages, ...)``: one request of a person who holds the chat right alone, its events.
    ``db`` is the organization's state store and ``reads`` how the role reads its tables."""
    monkeypatch.setattr(Person, "explores", lambda _self: False)
    held = SimpleNamespace(reads=_reads(), db=control_plane.org(holds="state"))
    monkeypatch.setattr(standing_approval, "reading_of", lambda _state, _role: _reading(held.reads))
    _note_reads(monkeypatch)

    async def say(
        messages: list[dict],
        *,
        reader: str | None = "ada",
        role: str = "analyst",
        db: Any = None,
        **agent,
    ) -> list[dict]:
        state = _developer_state()
        state.roles["clerk"] = {**state.roles["analyst"], "id": "clerk"}
        state.role_chains = {"clerk": ["clerk"], "analyst": ["analyst"]}
        state.contexts["clerk"] = state.contexts["analyst"]
        # A handle of its own for each request, as another worker has.
        state.tenant_db = db or control_plane.org(holds="state")
        asked = replace(_turn(**agent), reader=reader)
        turn = chat_mod.run_chat(state, role, messages, agent=asked)
        return [event async for event in turn]

    held.say = say
    return held


def _sent(events: list[dict]) -> str:
    return "".join(f"data: {json.dumps(event)}\n\n" for event in events)


def _pause(events: list[dict]) -> dict:
    [event] = [e for e in events if e["type"] == "awaiting_client_tools"]
    return event


def _resumed(events: list[dict], answer: str = "a") -> list[dict]:
    """The turns a client of format 1 adds to go on, as docs/embedded-agents.md says."""
    event = json.loads(json.dumps(_pause(events)))
    results = [
        {"type": "tool_result", "tool_use_id": p["id"], "content": answer, "is_error": False}
        for p in event["pending"]
    ]
    return [
        *event["prior_messages"],
        {"role": "assistant", "content": event["assistant_content"]},
        {"role": "user", "content": [*event["server_tool_results"], *results]},
    ]


def _calls(content: list[dict]) -> list[dict]:
    return [b for b in content if b["type"] == "tool_use"]


def _told(model: Any) -> str:  # noqa: F811
    """What the model was first sent."""
    return json.dumps(model.calls()[0].messages, default=str)


@pytest.mark.parametrize("script", [[[SALES], [CHOICE]], [[SALES, CHOICE]]])
async def test_the_page_is_sent_a_mark_and_the_answer_goes_on(
    model,  # noqa: F811
    data,  # noqa: F811
    desk,
    script,
):
    """Whether the statement ran in an earlier round of the answer or beside the question."""
    model.script(*script)
    events = await desk.say([QUESTION])
    sent = _sent(events)
    assert "SELECT" not in sent and "north" not in sent
    pause = _pause(events)
    [mark] = pause["assistant_content"]
    assert mark == {"type": paused.MARK, "id": mark["id"]}
    assert (pause["server_tool_results"], pause["prior_messages"]) == ([], [])
    model.script("The north leads.")
    events = await desk.say([QUESTION, *_resumed(events, "the answer chosen")])
    assert [e["text"] for e in events if e["type"] == "text"] == ["The north leads."]
    told = _told(model)
    assert (STATEMENT in told, "north" in told, "the answer chosen" in told) == (True,) * 3
    assert paused.MARK not in told


async def test_the_turns_are_those_the_answer_had(model, data, desk):  # noqa: F811
    model.script([SALES], [DRIVERS, CHOICE])
    model_turns = _resumed(await desk.say([QUESTION]))
    state = _developer_state()
    state.tenant_db = desk.db
    whole = await paused.restored(
        state,
        [QUESTION, *model_turns],
        person="ada",
        role="analyst",
        agent="sales_desk",
        reading=_reading(desk.reads),
        read=TablesRead(),
    )
    assert [m["role"] for m in whole] == ["user", "assistant", "user", "assistant", "user"]
    ran = [c["name"] for m in whole if m["role"] == "assistant" for c in _calls(m["content"])]
    assert ran == ["run_sql", "run_sql", "present_choice"]
    [_, drivers, chosen] = [b for m in whole[1:] if m["role"] == "user" for b in m["content"]]
    asked = {c["name"]: c["id"] for c in _calls(whole[3]["content"])}
    assert drivers["tool_use_id"] == asked["run_sql"]
    assert chosen["tool_use_id"] == asked["present_choice"]


async def test_an_answer_that_pauses_twice_and_a_later_question(model, data, desk):  # noqa: F811
    model.script([SALES, CHOICE])
    talk = [QUESTION, *_resumed(await desk.say([QUESTION]))]
    model.script([DRIVERS, CHOICE])
    second = await desk.say(talk)
    assert "SELECT" not in _sent(second)
    talk += _resumed(second)
    model.script("The north leads.")
    await desk.say(talk)
    later = [
        *talk,
        {"role": "assistant", "content": "The north leads."},
        {"role": "user", "content": "And why?"},
    ]
    model.script("Churn.")
    await desk.say(later)
    told = _told(model)
    assert (STATEMENT in told, DRIVERS[1]["sql"] in told) == (True, True)


@pytest.mark.parametrize(
    "other", [{"reader": "bo"}, {"role": "clerk"}, {"name": "vault"}], ids=lambda o: next(iter(o))
)
async def test_nobody_else_can_use_it(model, data, desk, other):  # noqa: F811
    model.script([SALES, CHOICE])
    talk = [QUESTION, *_resumed(await desk.say([QUESTION]))]
    begun = model.script("The north leads.")
    with pytest.raises(paused.NotKept, match="Start a new conversation"):
        await desk.say(talk, **other)
    assert begun == {}, "no model is asked"


async def test_what_is_gone_is_said_to_be_and_a_later_pause_deletes_it(
    model,  # noqa: F811
    data,  # noqa: F811
    desk,
):
    model.script([SALES, CHOICE])
    talk = [QUESTION, *_resumed(await desk.say([QUESTION]))]
    async with desk.db.acquire() as conn:
        await conn.execute_core(
            update(paused_agent_answers).values(
                used_at=paused_agent_answers.c.used_at - paused.IDLE - timedelta(minutes=1)
            )
        )
    model.script("The north leads.")
    with pytest.raises(paused.NotKept):
        await desk.say(talk)
    model.script([SALES, CHOICE])
    [mark] = _pause(await desk.say([QUESTION]))["assistant_content"]
    async with desk.db.acquire() as conn:
        kept = (await conn.execute_core(select(paused_agent_answers.c.ref))).fetchall()
    assert [row.ref for row in kept] == [mark["id"]]


@pytest.mark.parametrize("ref", [None, 7, "", "of-nothing"])
async def test_a_mark_that_names_nothing_is_refused(model, desk, ref):  # noqa: F811
    model.script("The north leads.")
    marked = {"role": "assistant", "content": [{"type": paused.MARK, "id": ref}]}
    with pytest.raises(paused.NotKept):
        await desk.say([QUESTION, marked, {"role": "user", "content": []}])


async def test_another_organization_cannot_use_it(model, data, desk, control_plane):  # noqa: F811
    await init_schema(control_plane.org("birch"), SCHEMA_SQL, org_id="birch")
    birch = control_plane.org("birch", holds="state")
    model.script([SALES, CHOICE])
    talk = [QUESTION, *_resumed(await desk.say([QUESTION]))]
    model.script("The north leads.")
    with pytest.raises(paused.NotKept):
        await desk.say(talk, db=birch)


async def test_a_mark_that_was_altered_is_refused(model, data, desk):  # noqa: F811
    model.script([SALES, CHOICE])
    talk = [QUESTION, *_resumed(await desk.say([QUESTION]))]
    [mark] = talk[1]["content"]
    first = "B" if mark["id"][0] == "A" else "A"
    for ref in (first + mark["id"][1:], mark["id"][:-1], mark["id"] + "A", mark["id"].swapcase()):
        talk[1]["content"] = [{**mark, "id": ref}]
        model.script("The north leads.")
        with pytest.raises(paused.NotKept):
            await desk.say(talk)


async def test_it_can_be_resumed_twice_and_on_two_workers_at_once(
    model,  # noqa: F811
    data,  # noqa: F811
    desk,
    control_plane,
):
    model.script([SALES, CHOICE])
    talk = [QUESTION, *_resumed(await desk.say([QUESTION]))]
    for _ in range(2):
        model.script("The north leads.")
        await desk.say(talk)
        assert STATEMENT in _told(model)

    async def restored() -> list[dict]:
        state = SimpleNamespace(tenant_db=control_plane.org(holds="state"))
        return await paused.restored(
            state,
            talk,
            person="ada",
            role="analyst",
            agent="sales_desk",
            reading=_reading(desk.reads),
            read=TablesRead(),
        )

    first, second = await asyncio.gather(restored(), restored())
    assert first == second and STATEMENT in json.dumps(first)


async def test_a_right_changed_since_ends_it_and_a_table_added_does_not(
    model,  # noqa: F811
    data,  # noqa: F811
    desk,
):
    model.script([SALES, CHOICE])
    talk = [QUESTION, *_resumed(await desk.say([QUESTION]))]
    desk.reads = _reads(**{"sales.new": "whole"})
    model.script("The north leads.")
    await desk.say(talk)
    for changed in (
        _reads(**{"sales.orders": "one column less"}),
        json.dumps({"role": "analyst", "tables": {}}),
    ):
        desk.reads = changed
        model.script("The north leads.")
        with pytest.raises(paused.NotKept):
            await desk.say(talk)


async def _goes_on(model: Any, desk: Any, talk: list[dict]) -> bool:  # noqa: F811
    """Whether ``talk`` is gone on with as the role reads its tables now."""
    begun = model.script("The north leads.")
    try:
        await desk.say(talk)
    except paused.NotKept:
        assert begun == {}, "no model is asked"
        return False
    return True


async def test_a_table_it_did_not_read_changes_nothing(model, data, desk):  # noqa: F811
    desk.reads = _reads(**{"sales.drivers": "whole"})
    model.script([SALES, CHOICE])
    talk = [QUESTION, *_resumed(await desk.say([QUESTION]))]
    for drivers in ({"sales.drivers": "one column more"}, {}):
        desk.reads = _reads(**drivers)
        assert await _goes_on(model, desk, talk)
    desk.reads = _reads(**{"sales.orders": "a row rule", "sales.drivers": "whole"})
    assert not await _goes_on(model, desk, talk)


async def test_an_answer_that_read_no_table_is_ended_by_none(model, data, desk):  # noqa: F811
    model.script([CHOICE])
    talk = [QUESTION, *_resumed(await desk.say([QUESTION]))]
    desk.reads = json.dumps({"role": "analyst", "tables": {}})
    assert await _goes_on(model, desk, talk)


async def test_a_table_registered_as_it_was_answered_ends_it(
    model,  # noqa: F811
    data,  # noqa: F811
    desk,
    monkeypatch,
):
    """How the role read it is not known, so a rule put on it since could not be told."""
    monkeypatch.setitem(IDS, "sales.orders", 9)
    began = _reading(_reads())._replace(ids={"sales.orders": 1})
    monkeypatch.setattr(standing_approval, "reading_of", lambda _state, _role: began)
    model.script([SALES, CHOICE])
    talk = [QUESTION, *_resumed(await desk.say([QUESTION]))]
    assert not await _goes_on(model, desk, talk)


async def test_a_later_pause_holds_what_the_earlier_rounds_read(model, data, desk):  # noqa: F811
    """Its words may say again what they read, and a client may send its mark alone."""
    desk.reads = _reads(**{"sales.drivers": "whole"})
    model.script([SALES, CHOICE])
    talk = [QUESTION, *_resumed(await desk.say([QUESTION]))]
    model.script([DRIVERS, CHOICE])
    alone = [QUESTION, *_resumed(await desk.say(talk))]
    assert await _goes_on(model, desk, alone)
    desk.reads = _reads(**{"sales.orders": "a row rule", "sales.drivers": "whole"})
    assert not await _goes_on(model, desk, alone)


@pytest.mark.parametrize("by", ["a statement", "a tool"])
async def test_what_a_command_read_may_be_any_table(
    model,  # noqa: F811
    data,  # noqa: F811
    desk,
    monkeypatch,
    by,
):
    """Its rows name no table, whether a statement calls it or the model does."""
    desk.reads = _reads(**{"sales.drivers": "whole"})
    if by == "a statement":
        plain = mcp_tools.run_sql

        async def run_sql(*args, **given):
            note_command_run()
            return await plain(*args, **given)

        monkeypatch.setattr(mcp_tools, "run_sql", run_sql)
        asked = SALES
    else:
        asked = ("call_command", {"name": "sales.stock", "arguments": {}})
    model.script([asked, CHOICE])
    talk = [QUESTION, *_resumed(await desk.say([QUESTION]))]
    assert await _goes_on(model, desk, talk)
    desk.reads = _reads(**{"sales.drivers": "one column less"})
    assert not await _goes_on(model, desk, talk)


@pytest.mark.parametrize("change", ["column of another", "row rule", "mask", "column"])
async def test_what_ends_it_as_governance_reads_the_tables(
    model,  # noqa: F811
    data,  # noqa: F811
    desk,
    monkeypatch,
    change,
):
    """The role's real reading: a column added to a table the answer did not read leaves the
    conversation going, and a row rule, a mask or a column of the table it read ends it."""
    two, role = model_of_two_domains, model_of_two_domains.ROLE
    now = two._real_state()
    now.view_sql_map, now.entity_link_inputs, now.entity_value_inputs = {}, [], {}
    real = _REAL_READING_OF
    monkeypatch.setattr(standing_approval, "reading_of", lambda _s, _r: real(now, role))
    monkeypatch.setitem(IDS, "sales.orders", 1)
    model.script([SALES, CHOICE])
    talk = [QUESTION, *_resumed(await desk.say([QUESTION]))]
    assert await _goes_on(model, desk, talk)
    before = real(now, role).read_as
    if change == "row rule":
        rules = {1: sqlglot.parse_one("amount < 10")}
        now.rls_contexts = {role: two.RLSContext(rules=rules, domain_rules={}, action_rules={})}
    elif change == "mask":
        mask = MaskingRule(mask_type=MaskType.constant, value=1)
        now.masking_rules = {(1, role): {"amount": (mask, "integer")}}
    else:
        at = 0 if change == "column" else 3
        tables = list(two.TABLES)
        added = two._column("note", scope="public")
        tables[at] = {**tables[at], "columns": [*tables[at]["columns"], added]}
        monkeypatch.setattr(two, "TABLES", tables)
        now = two._real_state()
        now.view_sql_map, now.entity_link_inputs, now.entity_value_inputs = {}, [], {}
    assert real(now, role).read_as != before
    assert await _goes_on(model, desk, talk) is (change == "column of another")


async def test_an_answer_that_names_no_reader_does_not_pause(model, data, desk):  # noqa: F811
    model.script([SALES, CHOICE])
    with pytest.raises(RuntimeError, match="names its reader"):
        await desk.say([QUESTION], reader=None)


async def test_who_may_open_explore_is_sent_the_rounds_as_they_are(
    model,  # noqa: F811
    data,  # noqa: F811
    desk,
    monkeypatch,
):
    monkeypatch.setattr(Person, "explores", lambda _self: True)
    model.script([SALES], [CHOICE])
    event = _pause(await desk.say([QUESTION]))
    assert STATEMENT in json.dumps(event["prior_messages"])
    assert [c["name"] for c in _calls(event["assistant_content"])] == ["present_choice"]
