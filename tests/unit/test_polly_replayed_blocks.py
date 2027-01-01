# Copyright (c) 2026 Kenneth Stott
# Canary: 1678964b-9894-4bf2-a5c1-b21da01211b4
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The model's own blocks go back to it with the fields it sent and no others (REQ-1796, REQ-1838).

Anthropic refuses a field it does not know ("Extra inputs are not permitted"). The real SDK client
reads a recorded wire stream here: the block types it has no class for are the case under test, and
a hand-built block would not show what the SDK adds to them."""

import json

import httpx
import pytest

from provisa.api import search_commands
from provisa.api.mcp import chat as chat_mod
from provisa.api.mcp import polly_thinking
from tests.system_commands import catalog_hit
from tests.unit.test_mcp_chat import (
    _a_configured_vendor_key,  # noqa: F401  (autouse fixture: the readiness check needs a key)
    _state,
)

# What a web search that filters its results in code leaves in the reply.
_SEARCHED = [
    {"type": "thinking", "thinking": "", "signature": "sig"},
    {
        "type": "server_tool_use",
        "id": "srvtoolu_1",
        "name": "code_execution",
        "input": {"code": "await web_search(...)"},
        "caller": {"type": "direct"},
    },
    {
        "type": "code_execution_tool_result",
        "tool_use_id": "srvtoolu_1",
        "content": {
            "type": "encrypted_code_execution_result",
            "encrypted_stdout": "abc",
            "stderr": "",
            "return_code": 0,
            "content": [],
        },
    },
    {"type": "text", "text": "One moment."},
]


def _call(name: str, call_id: str, given: dict) -> dict:
    called = {"type": "direct"}
    return {"type": "tool_use", "id": call_id, "name": name, "input": given, "caller": called}


def _wire(blocks: list[dict]) -> bytes:
    """The event stream Anthropic sends for a reply of ``blocks`` that ends in tool calls."""
    message = {
        "id": "msg_1",
        "type": "message",
        "role": "assistant",
        "model": "claude",
        "content": [],
        "stop_reason": None,
        "stop_sequence": None,
        "usage": {"input_tokens": 1, "output_tokens": 1},
    }
    events: list[dict] = [{"type": "message_start", "message": message}]
    for i, block in enumerate(blocks):
        start, deltas = dict(block), []
        if block["type"] == "text":
            start["text"] = ""
            deltas = [{"type": "text_delta", "text": block["text"]}]
        elif block["type"] == "thinking":
            start["signature"] = ""
            deltas = [{"type": "signature_delta", "signature": block["signature"]}]
        elif "input" in block:
            start["input"] = {}
            deltas = [{"type": "input_json_delta", "partial_json": json.dumps(block["input"])}]
        events.append({"type": "content_block_start", "index": i, "content_block": start})
        events += [{"type": "content_block_delta", "index": i, "delta": d} for d in deltas]
        events.append({"type": "content_block_stop", "index": i})
    ended = {"stop_reason": "tool_use", "stop_sequence": None}
    events.append({"type": "message_delta", "delta": ended, "usage": {"output_tokens": 2}})
    events.append({"type": "message_stop"})
    return "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events).encode()


def _served(monkeypatch, replies: list[list[dict]]) -> list[dict]:
    """The real client over ``replies``; the request bodies it sent, as they are sent."""
    import anthropic

    sent: list[dict] = []
    left = [_wire(blocks) for blocks in replies]

    def answer(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        return httpx.Response(
            200, headers={"content-type": "text/event-stream"}, content=left.pop(0)
        )

    client = anthropic.AsyncAnthropic(
        api_key="test", http_client=httpx.AsyncClient(transport=httpx.MockTransport(answer))
    )
    monkeypatch.setattr(anthropic, "AsyncAnthropic", lambda *_a, **_k: client)
    return sent


async def _turn(ask: str) -> dict:
    said = [{"role": "user", "content": ask}]
    events = [e async for e in chat_mod.run_chat(_state(), "analyst", said)]
    return next(e for e in events if e["type"] == "awaiting_client_tools")


def _unsent(replayed: list[dict], sent: list[dict]) -> list[set[str]]:
    """The fields each replayed block carries that the model never sent, but for a text block's
    ``citations``, which a request may hold as null."""
    replayed = [b for b in replayed if b["type"] != polly_thinking.STAMP]
    assert [b["type"] for b in replayed] == [b["type"] for b in sent]
    may_be_null = [{"citations"} if b["type"] == "text" else set() for b in sent]
    return [set(r) - set(s) - n for r, s, n in zip(replayed, sent, may_be_null, strict=True)]


@pytest.fixture
def catalog(monkeypatch):
    async def found(state, role, query, k=5):
        return [catalog_hit("sales", "orders")]

    monkeypatch.setattr(search_commands, "search_catalog", found)


async def test_a_paused_turn_returns_a_code_result_as_the_model_sent_it(monkeypatch):
    reply = [*_SEARCHED, _call("navigate", "c1", {"route": "/sources"})]
    _served(monkeypatch, [reply])

    paused = (await _turn("go to sources"))["assistant_content"]

    assert paused[2] == reply[2]
    assert paused[4] == reply[4]
    assert _unsent(paused, reply) == [set()] * len(reply)


async def test_an_earlier_round_keeps_a_code_result_as_the_model_sent_it(monkeypatch, catalog):
    first = [*_SEARCHED, _call("search_catalog", "s1", {"query": "orders"})]
    sent = _served(monkeypatch, [first, [_call("navigate", "c1", {"route": "/sources"})]])

    prior = (await _turn("find orders, go to sources"))["prior_messages"]

    assert prior[0]["content"][2] == first[2]
    assert _unsent(prior[0]["content"], first) == [set()] * len(first)
    # The next round's own request, too.
    assert sent[1]["messages"][1]["content"][2] == first[2]


def test_a_cache_mark_leaves_a_code_result_as_the_model_sent_it():
    from anthropic._models import construct_type
    from anthropic.types import ParsedMessage

    message = {"role": "assistant", "content": [_SEARCHED[2]]}
    convo = [construct_type(type_=ParsedMessage, value=message)]

    marked = chat_mod._with_cache_breakpoint(convo)[0]["content"][0]

    assert marked == {**_SEARCHED[2], "cache_control": chat_mod._EPHEMERAL}


# -- a reply's thinking goes back only after what it was done after ------------------------------
# Claude Opus 5.6 refused the question asked after Polly had moved the page: "The block is bound to
# a different conversation. The `system` prompt differs from the one this block was created with."

_THOUGHT = {"type": "thinking", "thinking": "", "signature": "sig"}
_GO = [_THOUGHT, _call("navigate", "c1", {"route": "/sources"})]
_FIND = [{**_THOUGHT, "signature": "sig2"}, _call("search_catalog", "s1", {"query": "orders"})]
_THEN = [{**_THOUGHT, "signature": "sig3"}, _call("navigate", "c2", {"route": "/entities"})]


async def _paused(convo: list[dict], route: str) -> list[dict]:
    """The conversation the browser resumes the turn with, after a call it ran."""
    events = [e async for e in chat_mod.run_chat(_state(), "analyst", convo, current_route=route)]
    assert not [e for e in events if e["type"] == "error"]
    ev = json.loads(json.dumps(next(e for e in events if e["type"] == "awaiting_client_tools")))
    ran = [{"type": "tool_result", "tool_use_id": p["id"], "content": "ok"} for p in ev["pending"]]
    return [
        *convo,
        *ev["prior_messages"],
        {"role": "assistant", "content": ev["assistant_content"]},
        {"role": "user", "content": [*ev["server_tool_results"], *ran]},
    ]


def _signatures(request: dict) -> list[str]:
    assert polly_thinking.STAMP not in json.dumps(request)
    return [
        b["signature"]
        for m in request["messages"]
        if isinstance(m["content"], list)
        for b in m["content"]
        if b["type"] == "thinking"
    ]


@pytest.fixture
def opus(monkeypatch):
    async def model(*_a):
        return "claude-opus-5-6"

    monkeypatch.setattr(chat_mod, "_turn_model", model)


async def test_thinking_goes_back_while_nothing_before_it_changed(monkeypatch, catalog, opus):
    sent = _served(monkeypatch, [_GO, _FIND, _THEN, _GO])
    convo = await _paused([{"role": "user", "content": "go to sources"}], "/sql")
    convo = await _paused(convo, "/sql")  # a round of the server's, then one of the browser's
    await _paused([*convo, {"role": "user", "content": "And back"}], "/sql")
    assert [_signatures(r) for r in sent] == [
        [],
        ["sig"],
        ["sig", "sig2"],
        ["sig", "sig2", "sig3"],
    ]


async def test_a_question_from_another_page_leaves_the_earlier_thinking_out(monkeypatch, opus):
    sent = _served(monkeypatch, [_GO, _THEN, _GO])
    convo = await _paused([{"role": "user", "content": "go to sources"}], "/sql")
    convo = await _paused([*convo, {"role": "user", "content": "Fix it"}], "/sources")
    await _paused(convo, "/sources")
    # What was called and returned still goes, and the thinking done since goes back.
    assert [_signatures(r) for r in sent] == [[], [], ["sig3"]]
    assert "c1" in json.dumps(sent[1]["messages"])


async def test_an_answer_added_before_a_reply_leaves_its_thinking_out(monkeypatch, opus):
    """The page records what the person chose while a call waited, ahead of the later replies."""
    sent = _served(monkeypatch, [_GO, _THEN, _GO])
    convo = await _paused([{"role": "user", "content": "go"}], "/sql")
    first = len(convo)
    convo = await _paused(convo, "/sql")
    chose = {"role": "assistant", "content": "Which page? Sources"}
    await _paused(
        [*convo[:first], chose, *convo[first:], {"role": "user", "content": "On"}], "/sql"
    )
    assert _signatures(sent[2]) == ["sig"]


async def test_thinking_of_a_conversation_begun_before_stamps_is_left_out(monkeypatch, opus):
    sent = _served(monkeypatch, [_GO])
    ran = [{"type": "tool_result", "tool_use_id": "c1", "content": "ok"}]
    old = [{"role": "assistant", "content": _GO}, {"role": "user", "content": ran}]
    await _paused([{"role": "user", "content": "go"}, *old], "/sql")
    assert _signatures(sent[0]) == []


async def test_a_model_that_does_not_tie_its_thinking_is_sent_all_of_it(monkeypatch):
    async def model(*_a):
        return "claude-haiku-4-5-20251001"  # refuses an open tool call without its thinking

    monkeypatch.setattr(chat_mod, "_turn_model", model)
    sent = _served(monkeypatch, [_GO, _THEN])
    convo = await _paused([{"role": "user", "content": "go"}], "/sql")
    await _paused(convo, "/sources")
    assert _signatures(sent[1]) == ["sig"]
