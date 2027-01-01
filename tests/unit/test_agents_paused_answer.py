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
the server keeps for that person, role and agent, while the role reads each table as it did.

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
from sqlalchemy import select, update

from provisa.agents import paused
from provisa.api.mcp import chat as chat_mod, standing_approval
from provisa.api.mcp.polly_person import Person
from provisa.core.db import init_schema
from provisa.core.schema_org import paused_agent_answers
from tests.pg_control_plane import SCHEMA_SQL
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


def _reads(**tables: str) -> str:
    """What ``standing_approval.reads_as_every`` says of a role that reads ``tables`` so."""
    return json.dumps({"role": "analyst", "tables": {"sales.orders": "whole", **tables}})


@pytest.fixture
def desk(control_plane, monkeypatch):
    """``say(messages, ...)``: one request of a person who holds the chat right alone, its events.
    ``db`` is the organization's state store and ``reads`` how the role reads its tables."""
    monkeypatch.setattr(Person, "explores", lambda _self: False)
    held = SimpleNamespace(reads=_reads(), db=control_plane.org(holds="state"))
    monkeypatch.setattr(standing_approval, "reads_as_every", lambda _state, _role: held.reads)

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
        read_as=desk.reads,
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
            state, talk, person="ada", role="analyst", agent="sales_desk", read_as=desk.reads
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
