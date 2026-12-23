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
its calls and results, on both vendor paths. A tool id from the vendor the conversation used before
is rewritten, alike in the call and its result, when the vendor in use now refuses it."""

import copy
import re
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

    async def _run(convo, named="openai", model="gpt-x"):
        if vendor == "anthropic":
            reply = SimpleNamespace(
                content=[_block(type="text", text="You are welcome.")], stop_reason="end_turn"
            )
            holder = _install_fake_anthropic(monkeypatch, [reply])
        else:

            async def _vendor(_state):
                return named

            async def _model(_state):
                return model

            async def _routing(_state, _vendor, _model):
                return f"{named}:{model}", {named: {"api_key": "k"}}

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


def _round(tool_id, result):
    """One tool call and its result, as the browser resends them."""
    call = {"type": "tool_use", "id": tool_id, "name": "search_catalog", "input": {"query": "x"}}
    back = {"type": "tool_result", "tool_use_id": tool_id, "content": result, "is_error": False}
    return [{"role": "assistant", "content": [call]}, {"role": "user", "content": [back]}]


def _ids(vendor, messages):
    """The (call id, result id, result) of each round sent."""
    if vendor == "anthropic":
        calls = [m["content"][0]["id"] for m in messages if _is_block(m, "tool_use")]
        results = [m["content"][0] for m in messages if _is_block(m, "tool_result")]
        return [(c, r["tool_use_id"], r["content"]) for c, r in zip(calls, results, strict=True)]
    calls = [m["tool_calls"][0]["id"] for m in messages if m.get("tool_calls")]
    results = [m for m in messages if m["role"] == "tool"]
    return [(c, r["tool_call_id"], r["content"]) for c, r in zip(calls, results, strict=True)]


def _is_block(message, kind):
    return isinstance(message["content"], list) and message["content"][0]["type"] == kind


# What each vendor accepts, and an id another vendor made that it refuses.
_ANTHROPIC = r"[A-Za-z0-9_-]{1,64}"
_OPENAI = r".{1,40}"
_MISTRAL = r"[A-Za-z0-9]{9}"


async def test_an_id_the_vendor_refuses_is_rewritten_alike_in_call_and_result(sent):
    # Refused by both: Anthropic's characters, OpenAI's length.
    foreign = "functions.search_catalog:0|" + "x" * 30
    history = [ASKED, *_round(foreign, "one"), *_round("call_1", "two"), ANSWERED, NEXT]
    before = copy.deepcopy(history)
    vendor, messages = await sent(history)
    (call, result, content), kept = _ids(vendor, messages)
    assert call == result != foreign
    assert re.fullmatch(_ANTHROPIC if vendor == "anthropic" else _OPENAI, call)
    assert content == "one"
    assert kept == ("call_1", "call_1", "two")  # one it accepts is sent as it is
    assert history == before


async def test_an_id_used_by_two_rounds_is_told_apart(sent):
    vendor, messages = await sent([ASKED, *_round("n1", "one"), *_round("n1", "two"), NEXT])
    first, second = _ids(vendor, messages)
    assert first == ("n1", "n1", "one")
    assert second[0] == second[1] != "n1"
    assert second[2] == "two"


@pytest.mark.parametrize("sent", ["openai"], indirect=True)
@pytest.mark.parametrize(
    ("named", "model", "foreign", "accepted"),
    [
        ("mistral", "mistral-large", "toolu_01A09q90qw90lq917835lq9", _MISTRAL),
        ("openai", "anthropic/claude-x", "functions.search:0", _ANTHROPIC),
        ("groq", "llama", "x" * 41, _OPENAI),
    ],
)
async def test_each_vendor_is_sent_ids_it_accepts(sent, named, model, foreign, accepted):
    history = [ASKED, *_round(foreign, "one"), NEXT]
    vendor, messages = await sent(history, named, model)
    [(call, result, _)] = _ids(vendor, messages)
    assert call == result != foreign
    assert re.fullmatch(accepted, call)
    # The same id every time the conversation is sent, so the vendor's prompt cache still matches.
    _, again = await sent(history, named, model)
    assert _ids(vendor, again) == _ids(vendor, messages)


async def test_a_question_that_says_the_role_changed_is_sent_whole(sent):
    told = {"role": "user", "content": "(The acting role changed.)\n\nthanks"}
    _, messages = await sent([ASKED, ANSWERED, told])
    assert "The acting role changed." in str(messages[-1]["content"])
