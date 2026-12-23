# Copyright (c) 2026 Kenneth Stott
# Canary: 5e0b7c94-2d1f-4c3a-9b68-f4a17d2e6c05
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The conversation a chat request brings back (REQ-1008, REQ-1797): a reply that said nothing never
reaches the model as empty content, which Anthropic refuses, and a round of tools only reaches it as
its calls and results, on both vendor paths."""

from types import SimpleNamespace

import pytest

from provisa.api.mcp import chat as chat_mod
from tests.unit.test_mcp_chat import (  # the chat's fakes, and the key its vendor is configured with
    _a_configured_vendor_key,  # noqa: F401  (autouse fixture: the readiness check needs a key)
    _block,
    _install_fake_aisuite,
    _install_fake_anthropic,
    _state,
)

ASKED = {"role": "user", "content": "open the sources page"}
CALLED = {
    "role": "assistant",
    "content": [
        {"type": "tool_use", "id": "n1", "name": "navigate", "input": {"route": "/sources"}}
    ],
}
OPENED = {
    "role": "user",
    "content": [
        {"type": "tool_result", "tool_use_id": "n1", "content": "opened", "is_error": False}
    ],
}
ANSWERED = {"role": "assistant", "content": "Sources is open."}
NEXT = {"role": "user", "content": "thanks"}


@pytest.fixture(params=["anthropic", "openai"])
def sent(request, monkeypatch):
    """Runs a turn on the conversation given; returns the vendor and the messages, the system
    prompt aside, its model call was sent."""
    vendor = request.param

    async def _run(convo):
        if vendor == "anthropic":
            reply = SimpleNamespace(
                content=[_block(type="text", text="You are welcome.")], stop_reason="end_turn"
            )
            holder = _install_fake_anthropic(monkeypatch, [reply])
        else:

            async def _vendor(_state):
                return "openai"

            async def _model(_state):
                return "gpt-x"

            async def _routing(_state, _vendor, _model):
                return "openai:gpt-x", {"openai": {"api_key": "k"}}

            async def _ready(_state):
                return True, ""

            monkeypatch.setattr(chat_mod, "_resolve_vendor", _vendor)
            monkeypatch.setattr(chat_mod, "_resolve_model", _model)
            monkeypatch.setattr(chat_mod, "_resolve_aisuite_routing", _routing)
            monkeypatch.setattr(chat_mod, "_llm_configured", _ready)
            message = SimpleNamespace(content="You are welcome.", tool_calls=[])
            reply = SimpleNamespace(
                choices=[SimpleNamespace(message=message, finish_reason="stop")]
            )
            holder = _install_fake_aisuite(monkeypatch, [reply])
        events = [ev async for ev in chat_mod.run_chat(_state(), "analyst", convo)]
        assert {"type": "text", "text": "You are welcome."} in events
        made = (holder["client"].messages if vendor == "anthropic" else holder["provider"]).calls
        return vendor, [m for m in made[0]["messages"] if m["role"] != "system"]

    return _run


@pytest.mark.parametrize("nothing", ["", "\n\n", []])
async def test_a_reply_that_said_nothing_is_not_sent(sent, nothing):
    _, messages = await sent([ASKED, {"role": "assistant", "content": nothing}, ANSWERED, NEXT])
    assert messages[:2] == [ASKED, ANSWERED]
    assert [m["role"] for m in messages] == ["user", "assistant", "user"]


async def test_a_round_of_tools_only_is_sent_as_its_calls_and_results(sent):
    vendor, messages = await sent([ASKED, CALLED, OPENED, ANSWERED, NEXT])
    assert [m["role"] for m in messages] == [
        "user",
        "assistant",
        "user" if vendor == "anthropic" else "tool",
        "assistant",
        "user",
    ]
    if vendor == "anthropic":
        assert messages[1:3] == [CALLED, OPENED]
    else:
        assert messages[1]["tool_calls"][0]["id"] == messages[2]["tool_call_id"] == "n1"
        assert messages[1]["tool_calls"][0]["function"]["name"] == "navigate"
