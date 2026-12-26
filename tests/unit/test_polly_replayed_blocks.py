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
    return {"type": "tool_use", "id": call_id, "name": name, "input": given}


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
