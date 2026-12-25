# Copyright (c) 2026 Kenneth Stott
# Canary: 4e9d1b37-62ac-4f08-b5d3-91c7e02fa86b
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A client that leaves while an event of Polly's answer is being sent leaves none of its lookups
running, and every tool event names its call, on every vendor path (REQ-2470)."""

import asyncio
import json
from types import SimpleNamespace

import pytest
from starlette.requests import ClientDisconnect

from provisa.api.mcp import chat as chat_mod
from provisa.api.mcp import status
from tests.unit.test_mcp_chat import _a_configured_vendor_key  # noqa: F401  (autouse fixture)
from tests.unit.test_polly_lookups_together import (
    SOON,
    _Statements,
    ask,  # noqa: F401  (a fixture)
    look,
    tools,  # noqa: F401  (a fixture)
)


async def _response(turn, monkeypatch):
    """The chat endpoint's response, whose turn is ``turn``."""
    monkeypatch.setattr(chat_mod, "run_chat", lambda *_a, **_kw: turn)

    async def _body():
        return {"role": "analyst", "messages": [{"role": "user", "content": "compare them"}]}

    return await status.mcp_chat(SimpleNamespace(state=SimpleNamespace(), json=_body))


def _starts_a_call(message):
    body = message.get("body", b"")
    return body.startswith(b"data:") and json.loads(body[5:])["type"] == "tool_use"


# ``turn`` and ``response`` are held to the end of each test below, so that nothing but the
# response's own end can have closed them.


async def test_a_client_dropped_while_an_event_is_sent_leaves_no_lookup_running(
    ask,  # noqa: F811
    tools,  # noqa: F811
    monkeypatch,
):
    """As uvicorn serves it: the send waits on the client, and the disconnect cancels it."""
    statements = _Statements(2)
    tools(statements.work)
    turn, _ = ask(look("a"), look("b"))
    response = await _response(turn, monkeypatch)
    sending, started = asyncio.Event(), 0

    async def _send(message):
        nonlocal started
        started += _starts_a_call(message)
        if started == 2:
            sending.set()
            await asyncio.Event().wait()

    async def _receive():
        await sending.wait()
        await asyncio.to_thread(statements.running.wait, SOON)
        return {"type": "http.disconnect"}

    await response({"type": "http", "asgi": {"spec_version": "2.3"}}, _receive, _send)
    assert await asyncio.to_thread(statements.all_over, 2)
    assert turn.ag_frame is None  # the turn itself is closed


async def test_a_send_that_fails_leaves_no_lookup_running(
    ask,  # noqa: F811
    tools,  # noqa: F811
    monkeypatch,
):
    """As a server of ASGI 2.4 says the client left: its send raises."""
    statements = _Statements(2)
    tools(statements.work)
    turn, _ = ask(look("a"), look("b"))
    response = await _response(turn, monkeypatch)
    started = 0

    async def _send(message):
        nonlocal started
        started += _starts_a_call(message)
        if started == 2:
            await asyncio.to_thread(statements.running.wait, SOON)
            raise OSError("the client left")

    with pytest.raises(ClientDisconnect):
        await response({"type": "http", "asgi": {"spec_version": "2.4"}}, None, _send)
    assert await asyncio.to_thread(statements.all_over, 2)
    assert turn.ag_frame is None


async def test_an_answer_read_to_its_end_is_sent_whole(
    ask,  # noqa: F811
    tools,  # noqa: F811
    monkeypatch,
):
    tools(lambda _name, args: args["schema"])
    turn, _ = ask(look("a"), look("b"))
    response = await _response(turn, monkeypatch)
    sent = []

    async def _send(message):
        sent.append(message)

    await response({"type": "http", "asgi": {"spec_version": "2.4"}}, None, _send)
    events = [json.loads(m["body"][5:]) for m in sent[1:-1]]
    assert events[-1] == {"type": "done"}
    assert {"type": "text", "text": "Here it is."} in events
    assert sent[-1] == {"type": "http.response.body", "body": b"", "more_body": False}


async def test_a_call_the_browser_runs_names_itself(ask):  # noqa: F811
    turn, _ = ask(("navigate", {"route": "/sources"}))
    events = [e async for e in turn]
    (began,) = [e for e in events if e["type"] == "tool_use"]
    (paused,) = [e for e in events if e["type"] == "awaiting_client_tools"]
    assert began["client"] is True
    assert began["id"] == paused["pending"][0]["id"] == "t0"


async def test_a_call_refused_before_the_browser_names_itself(ask):  # noqa: F811
    turn, _ = ask(("navigate", {"route": "/query"}))  # the analyst may not open Explore
    (refused,) = [e async for e in turn if e["type"] == "tool_result"]
    assert refused == {"type": "tool_result", "id": "t0", "name": "navigate", "is_error": True}
