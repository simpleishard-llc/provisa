# Copyright (c) 2026 Kenneth Stott
# Canary: 0d60e591-e564-440e-b552-4bef7b22ac57
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An agent's improvement request and what was run for the answer it is about (REQ-2467, REQ-2469):
what its person is sent, and what the request holds once they send it. On both vendor paths."""

# Requirements: REQ-2467, REQ-2469, REQ-1850

from __future__ import annotations

import json
from dataclasses import replace
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI, HTTPException

import provisa.api.app as appmod
from provisa.agents import paused
from provisa.api.admin import creation_requests_router as queue
from provisa.api.admin import improvement_requests_router as router
from provisa.api.mcp import chat, improvement_tools
from provisa.entitlements.runtime import entitlements_scope
from tests.unit.test_access_requests import (  # noqa: F401 -- the fixtures
    BEA,
    BEN,
    UNA,
    _as,
    acme,
    db,
    mailer,
)
from tests.unit.test_agents_chat_page import (
    _a_configured_vendor_key,  # noqa: F401 - autouse
    _turn,
    data,  # noqa: F401 - a fixture
    model,  # noqa: F401 - a fixture
)
from tests.unit.test_agents_paused_answer import _note_reads, _pause, _reading, _resumed
from tests.unit.test_improvement_requests import ORDERS, _call, _listed, org  # noqa: F401
from tests.unit.test_mcp_chat import _developer_state

pytestmark = pytest.mark.unit

AGENT = "helper"
ROLE = "data_buyer"
STATEMENT = "SELECT id FROM sales.orders"
RUN = ("run_sql", {"sql": STATEMENT})
ASK = ("request_improvement", {"text": "a region is missing", "kind": "not_sure"})
CHOICE = ("present_choice", {"question": "Which?", "options": ["a", "b"], "mode": "single"})
QUESTION = {"role": "user", "content": "How are sales?"}


def _reads(**tables: str) -> str:
    """How the role reads its tables: these, and the one the statement reads."""
    whole = {"sales.orders": "whole", "sales.drivers": "whole"}
    return json.dumps({"role": ROLE, "tables": {**whole, **tables}})


@pytest.fixture
def explores(monkeypatch):
    """Whether the person may open the Explore pages; they may not until it is set."""
    held = SimpleNamespace(value=False)
    monkeypatch.setattr(chat.Person, "explores", lambda _self: held.value)
    return held


@pytest.fixture
def reads(monkeypatch, data):  # noqa: F811
    """How the role reads its tables now; a statement notes those it names."""
    held = SimpleNamespace(value=_reads())
    monkeypatch.setattr(chat.standing_approval, "reading_of", lambda *_a: _reading(held.value))
    _note_reads(monkeypatch)
    return held


@pytest.fixture
def say(org, acme, control_plane, explores, reads, monkeypatch):  # noqa: F811
    """``say(messages)``: one chat request of bea's to the agent, its events."""
    acme.setattr(appmod.state, "tenant_db", control_plane.org(holds="state"), raising=False)

    async def _key(_state: Any, _vendor: str) -> str:
        return "k"

    monkeypatch.setattr(chat, "_vendor_key", _key)

    async def _say(messages: list[dict]) -> list[dict]:
        state = _developer_state()
        state.tenant_db = appmod.state.tenant_db
        state.model_db = appmod.state.model_db
        state.roles[ROLE] = {**state.roles["analyst"], "id": ROLE}
        state.role_chains = {ROLE: [ROLE]}
        state.contexts = appmod.state.contexts
        asker = await _as(BEA)
        asker.state.role = ROLE
        asker.app = FastAPI()
        agent = replace(_turn(name=AGENT, roles=[ROLE]), reader=BEA)
        with entitlements_scope(asker.state.identity):
            turn = chat.run_chat(state, ROLE, messages, agent=agent, request=asker)
            return [event async for event in turn]

    return _say


async def _drafted(model: Any, say: Any, *, earlier: bool) -> list[dict]:  # noqa: F811
    """The events of the turn that drafts the request: about what this turn ran, or about an answer
    that paused before."""
    if not earlier:
        model.script([RUN], [ASK])
        return await say([QUESTION])
    model.script([RUN, CHOICE])
    talk = [QUESTION, *_resumed(await say([QUESTION]))]
    talk += [
        {"role": "assistant", "content": "Two regions."},
        {"role": "user", "content": "A region is missing, ask them"},
    ]
    model.script([ASK])
    return await say(talk)


def _body(events: list[dict]) -> dict:
    [call] = _pause(events)["pending"]
    assert call["input"]["path"] == improvement_tools.PATH
    return call["input"]["body"]


async def _send(body: dict, who: str = BEA, role: str = ROLE) -> dict:
    asked = router.ImprovementBody(**body)
    return await _call(who, router.raise_improvement_request, asked, role=role)


def _ran(row: dict) -> list[str]:
    return [s["text"] for s in row["payload"]["context"]["statements"]]


@pytest.mark.parametrize("earlier", [False, True], ids=["this-turn", "an-earlier-answer"])
async def test_the_request_is_shown_in_its_own_words_and_sent_whole(
    model,  # noqa: F811
    data,  # noqa: F811
    say,
    earlier,
):
    events = await _drafted(model, say, earlier=earlier)
    assert "SELECT" not in json.dumps(events)
    [shown] = [e for e in events if e["type"] == "tool_use" and e.get("client")]
    assert shown["input"]["body"]["text"] == "a region is missing"
    assert not {"statements", "commands"} & set(shown["input"]["body"])
    body = _body(events)
    assert (body["text"], body["question"]) == ("a region is missing", "How are sales?")
    answered = await _send(body)
    assert "SELECT" not in json.dumps(answered, default=str)
    # Whose it is to decide was read from the statement, and its steward is shown it.
    [row] = (await _listed(BEN)).values()
    assert _ran(row) == [STATEMENT]
    assert [o["uri"] for o in row["payload"]["context"]["objects"]] == [ORDERS]
    [own] = (await _listed(BEA)).values()
    assert "SELECT" not in json.dumps(own, default=str)


@pytest.mark.parametrize("earlier", [False, True], ids=["this-turn", "an-earlier-answer"])
async def test_it_goes_on_while_the_table_it_read_is_read_as_it_was(
    model,  # noqa: F811
    data,  # noqa: F811
    say,
    reads,
    earlier,
):
    """An answer that waits on an improvement request is compared as any other that waits."""
    talk = [QUESTION, *_resumed(await _drafted(model, say, earlier=earlier), "sent")]
    reads.value = _reads(**{"sales.drivers": "a row rule"})
    model.script("It is sent.")
    assert [e["text"] for e in await say(talk) if e["type"] == "text"] == ["It is sent."]
    reads.value = _reads(**{"sales.orders": "a row rule"})
    begun = model.script("It is sent.")
    with pytest.raises(paused.NotKept):
        await say(talk)
    assert begun == {}, "no model is asked"


async def test_who_may_open_explore_is_shown_what_was_run(model, data, say, explores):  # noqa: F811
    explores.value = True
    events = await _drafted(model, say, earlier=False)
    body = _body(events)
    assert body["statements"] == [{"language": "sql", "text": STATEMENT}]
    assert _ran(await _send(body)) == [STATEMENT]


async def test_who_gained_the_right_since_is_shown_what_was_kept(
    model,  # noqa: F811
    data,  # noqa: F811
    say,
    monkeypatch,
):
    body = _body(await _drafted(model, say, earlier=False))
    monkeypatch.setattr(queue, "_explores", lambda _request: True)
    assert _ran(await _send(body)) == [STATEMENT]


@pytest.mark.parametrize(
    "other",
    [
        {"who": UNA},
        {"role": "people"},
        {"agent": "secret"},
        {"call": "of-nothing"},
        {"answer": "of-nothing"},
    ],
    ids=lambda o: next(iter(o)),
)
async def test_nobody_else_sends_what_is_kept(model, data, say, other):  # noqa: F811
    body = _body(await _drafted(model, say, earlier=False))
    given = dict(other)
    sender = {k: given.pop(k) for k in ("who", "role") if k in given}
    if "agent" in given:
        body["agent"] = given.pop("agent")
    body["kept"] = {**body["kept"], **given}
    with pytest.raises(HTTPException) as refused:
        await _send(body, **sender)
    assert refused.value.status_code == 409
    assert await _listed(BEN) == {}


async def test_a_kept_answer_goes_with_its_agents_name(model, data, say):  # noqa: F811
    body = _body(await _drafted(model, say, earlier=False))
    del body["agent"]
    with pytest.raises(HTTPException, match="name the agent"):
        await _send(body)
