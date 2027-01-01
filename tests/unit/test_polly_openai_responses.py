# Copyright (c) 2026 Kenneth Stott
# Canary: f893143a-0ff5-44cd-bc94-6af464285ea2
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Polly reaches the OpenAI models that call tools only through the Responses API (REQ-1797).

gpt-6-astra, gpt-6.1-sol and the models after them answer a Chat Completions call that has function
tools with a 400 ("On this model, function tools conflict with the default 'reasoning_effort' in
Chat Completions"), so every turn failed. The OpenAI SDK is real here and its HTTP transport is
faked to refuse what OpenAI refuses: no vendor is called.

Source: provisa/api/mcp/chat.py
"""

from __future__ import annotations

import copy
import json
from types import SimpleNamespace
from typing import Any

import httpx2
import pytest
import yaml
from aisuite.provider import LLMError

from provisa.api.mcp import chat as chat_mod
from provisa.api.mcp import polly_usage
from tests.role_state import RoleState
from tests.system_commands import grant_system_commands

RESPONSES = "https://api.openai.com/v1/responses"
CHAT = "https://api.openai.com/v1/chat/completions"
MODEL = "gpt-6.1-sol"

TOOLS_ONLY_THERE = [
    "gpt-6-astra",
    "gpt-6-astra-healthcare",
    "gpt-6.1-sol",
    "gpt-6.1-terra",
    "gpt-6.2-astra",
    "gpt-6.2-sol",
    "gpt-6.3-astra",
    "gpt-5.5-pro",
    "gpt-5.5-pro-2026-04-23",
    "gpt-5.3-codex",
    "gpt-6.2-cyber",
]
CHAT_MODELS = ["gpt-4.1-mini", "gpt-5.4-mini", "gpt-5.5", "gpt-6-sol", "gpt-6-luna"]

REASONING = {
    "id": "rs_1",
    "type": "reasoning",
    "summary": [],
    "encrypted_content": "gAAAA-sealed",
}
COMMENTARY = {
    "id": "msg_1",
    "type": "message",
    "role": "assistant",
    "status": "completed",
    "phase": "commentary",
    "content": [{"type": "output_text", "text": "Looking.", "annotations": []}],
}


def _call(name: str, arguments: str, call_id: str = "call_1") -> dict:
    return {
        "id": f"fc_{call_id}",
        "type": "function_call",
        "status": "completed",
        "call_id": call_id,
        "name": name,
        "arguments": arguments,
    }


def _says(text: str) -> dict:
    return {
        **COMMENTARY,
        "id": "msg_2",
        "phase": "final_answer",
        "content": [{"type": "output_text", "text": text, "annotations": []}],
    }


# The spacing is the model's own: the arguments go back as it wrote them.
LOOKUP = [REASONING, COMMENTARY, _call("list_tables", '{ "schema":"sales" }')]
GO = [REASONING, _call("navigate", '{"route":"/tables"}', "call_2")]


def _reply(output: list[dict], **more: Any) -> dict:
    return {
        "id": "resp_1",
        "object": "response",
        "created_at": 1,
        "model": MODEL,
        "status": "completed",
        "error": None,
        "incomplete_details": None,
        "output": output,
        "parallel_tool_calls": True,
        "tool_choice": "auto",
        "tools": [],
        "usage": {
            "input_tokens": 1000,
            "input_tokens_details": {"cached_tokens": 600, "cache_write_tokens": 300},
            "output_tokens": 50,
            "output_tokens_details": {"reasoning_tokens": 40},
            "total_tokens": 1050,
        },
        **more,
    }


CUT = {"status": "incomplete", "incomplete_details": {"reason": "max_output_tokens"}}


class _OpenAI:
    """OpenAI's two APIs behind the SDK's transport: the Responses API gives ``replies`` in order;
    Chat Completions refuses tools for a model that takes them only there."""

    def __init__(self, monkeypatch, *replies: dict) -> None:
        self.sent: list[tuple[str, dict[str, Any]]] = []
        self.replies = list(replies)

        def handle(_transport, request: httpx2.Request) -> httpx2.Response:
            request.read()
            sent = json.loads(request.content)
            self.sent.append((str(request.url), sent))
            if str(request.url) == RESPONSES:
                return httpx2.Response(200, json=self.replies.pop(0))
            if str(request.url) == CHAT and sent["model"] in TOOLS_ONLY_THERE:
                message = "On this model, function tools conflict with 'reasoning_effort'"
                return httpx2.Response(400, json={"error": {"message": message}})
            choice = {
                "index": 0,
                "message": {"role": "assistant", "content": "from chat"},
                "finish_reason": "stop",
            }
            return httpx2.Response(
                200,
                json={
                    "id": "c1",
                    "object": "chat.completion",
                    "created": 1,
                    "model": sent["model"],
                    "choices": [choice],
                    "usage": {"prompt_tokens": 5, "completion_tokens": 1, "total_tokens": 6},
                },
            )

        monkeypatch.setattr(httpx2.HTTPTransport, "handle_request", handle)

    @property
    def inputs(self) -> list[list[dict]]:
        return [sent["input"] for _url, sent in self.sent]


@pytest.fixture(autouse=True)
def _one_organization_with_a_key(monkeypatch):
    monkeypatch.setattr("provisa.core.secrets_providers._many_organisations", lambda: False)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)


@pytest.fixture(autouse=True)
def lookups(monkeypatch) -> list[tuple[str, dict]]:
    """The tools Polly's server runs, faked: each call run, and an answer for it."""
    ran: list[tuple[str, dict]] = []

    async def _run(_state, _role, name, args, **_kwargs):
        ran.append((name, args))
        return ["orders"]

    monkeypatch.setattr(chat_mod, "_dispatch_tool", _run)
    return ran


@pytest.fixture
def ask(monkeypatch, tmp_path):
    """A turn of Polly's on ``model``, as the browser gets it: every event as JSON."""

    async def _ask(convo: Any = "hi", model: str = MODEL, config: Any = None, **kwargs):
        path = tmp_path / "provisa.yaml"
        roles = {"ai_models": {"mcp_chat": {"vendor": "openai", "model": model}}}
        path.write_text(yaml.safe_dump({"sources": [], **(config or roles)}))
        monkeypatch.setenv("PROVISA_CONFIG", str(path))
        state = grant_system_commands(
            RoleState(
                contexts={"analyst": SimpleNamespace(tables={}, joins={})},
                config=SimpleNamespace(
                    roles=[SimpleNamespace(id="analyst", domain_access=["sales"])]
                ),
            ),
            "analyst",
        )
        if isinstance(convo, str):
            convo = [{"role": "user", "content": convo}]
        turn = chat_mod.run_chat(state, "analyst", copy.deepcopy(convo), **kwargs)
        return [json.loads(json.dumps(event)) async for event in turn]

    return _ask


def _texts(events: list[dict]) -> list[str]:
    return [e["text"] for e in events if e["type"] == "text"]


@pytest.mark.parametrize("model", TOOLS_ONLY_THERE)
async def test_a_tool_call_and_the_answer_after_it(monkeypatch, ask, lookups, model):
    openai = _OpenAI(monkeypatch, _reply(LOOKUP), _reply([REASONING, _says("One table.")]))

    events = await ask(model=model)

    assert [e["type"] for e in events] == ["tool_use", "tool_result", "text", "usage", "done"]
    assert _texts(events) == ["One table."]
    assert lookups == [("list_tables", {"schema": "sales"})]
    assert [url for url, _ in openai.sent] == [RESPONSES, RESPONSES]
    assert {sent["model"] for _, sent in openai.sent} == {model}


async def test_what_each_call_is_sent(monkeypatch, ask):
    openai = _OpenAI(monkeypatch, _reply([_says("Hello.")]))

    await ask()

    sent = openai.sent[0][1]
    assert sent["store"] is False
    assert sent["max_output_tokens"] == 32000
    assert sent["tool_choice"] == "auto"
    # From GPT-6.2 on, `instructions` are never read from the prompt cache.
    assert "instructions" not in sent
    assert sent["input"][0]["role"] == "developer"
    assert sent["input"][1:] == [{"role": "user", "content": "hi"}]
    # Some of these models refuse an effort of none, and none takes a temperature.
    assert not {"reasoning", "temperature", "top_p"} & sent.keys()
    tool = next(t for t in sent["tools"] if t["name"] == "list_tables")
    assert tool["type"] == "function"
    assert tool["description"] and tool["parameters"]["type"] == "object"
    assert all(t["strict"] is False for t in sent["tools"])


async def test_the_reply_goes_back_as_it_was_with_the_result(monkeypatch, ask):
    openai = _OpenAI(monkeypatch, _reply(LOOKUP), _reply([_says("One table.")]))

    await ask()

    before, after = openai.inputs
    assert after[: len(before)] == before
    *items, result = after[len(before) :]
    assert items == LOOKUP
    assert (result["type"], result["call_id"]) == ("function_call_output", "call_1")
    assert "orders" in result["output"]


async def test_a_pause_for_the_browser_keeps_the_reasoning(monkeypatch, ask):
    openai = _OpenAI(monkeypatch, _reply(LOOKUP), _reply(GO), _reply([_says("There.")]))
    asked = [{"role": "user", "content": "show me the tables"}]

    paused = next(e for e in await ask(asked) if e["type"] == "awaiting_client_tools")
    assert [c["name"] for c in paused["pending"]] == ["navigate"]
    done = {"type": "tool_result", "tool_use_id": "call_2", "content": "opened"}
    resumed = [  # as useMcpChat.ts sends it
        *asked,
        *paused["prior_messages"],
        {"role": "assistant", "content": paused["assistant_content"]},
        {"role": "user", "content": [*paused["server_tool_results"], done]},
    ]
    events = await ask(resumed)

    assert _texts(events) == ["There."]
    assert openai.inputs[2][: len(openai.inputs[1])] == openai.inputs[1]
    assert openai.inputs[2][len(openai.inputs[1]) :] == [
        *GO,
        {"type": "function_call_output", "call_id": "call_2", "output": "opened"},
    ]


# A turn as each vendor's path leaves it with the browser.
ROUND = [
    {"role": "user", "content": "hi"},
    {
        "role": "assistant",
        "content": [
            {"type": "text", "text": "Looking."},
            {"type": "tool_use", "id": "t1", "name": "list_tables", "input": {"schema": "sales"}},
        ],
    },
    {
        "role": "user",
        "content": [
            {
                "type": "tool_result",
                "tool_use_id": "t1",
                "content": [{"type": "text", "text": "orders"}],
            },
            {"type": "text", "text": "go on"},
        ],
    },
]


async def test_another_vendors_rounds_are_told_to_it(monkeypatch, ask):
    openai = _OpenAI(monkeypatch, _reply([_says("One table.")]))

    await ask(ROUND)

    assert openai.inputs[0][1:] == [
        {"role": "user", "content": "hi"},
        {"role": "assistant", "content": "Looking."},
        {
            "type": "function_call",
            "call_id": "t1",
            "name": "list_tables",
            "arguments": '{"schema": "sales"}',
        },
        {"type": "function_call_output", "call_id": "t1", "output": "orders"},
        {"role": "user", "content": "go on"},
    ]


async def test_a_rewritten_id_is_the_same_in_the_call_and_its_result(monkeypatch, ask):
    openai = _OpenAI(monkeypatch, _reply([_says("One table.")]))
    long = "call_" + "x" * 50
    convo = copy.deepcopy(ROUND)
    convo[1]["content"][1]["id"] = convo[2]["content"][0]["tool_use_id"] = long
    kept = [REASONING, _call("list_tables", '{"schema":"sales"}', long)]
    convo[1]["content"].append({"type": "openai_items", "items": kept})

    await ask(convo)

    ids = [item["call_id"] for item in openai.inputs[0] if "call_id" in item]
    assert len(ids) == 2
    assert len(set(ids)) == 1
    assert len(ids[0]) <= 40


async def test_no_other_api_is_sent_its_items(monkeypatch, ask):
    convo = copy.deepcopy(ROUND)
    convo[1]["content"].append({"type": "openai_items", "items": LOOKUP})
    openai = _OpenAI(monkeypatch)

    assert _texts(await ask(convo, model="gpt-6-luna")) == ["from chat"]
    assert "openai_items" not in json.dumps(openai.sent[0][1]["messages"])

    assert chat_mod._without_openai_items(convo) == ROUND


async def test_anthropic_is_not_sent_its_items(monkeypatch, ask):
    from tests.unit.test_mcp_chat import _block, _install_fake_anthropic

    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    answer = SimpleNamespace(content=[_block(type="text", text="Yes.")], stop_reason="end_turn")
    holder = _install_fake_anthropic(monkeypatch, [answer])
    convo = copy.deepcopy(ROUND)
    convo[1]["content"].append({"type": "openai_items", "items": LOOKUP})
    config = {"ai_models": {"mcp_chat": {"vendor": "anthropic", "model": "claude-haiku-5-5"}}}

    assert _texts(await ask(convo, config=config)) == ["Yes."]

    assert "openai_items" not in json.dumps(holder["client"].messages.calls[0]["messages"])


async def test_the_turns_usage_and_cost(monkeypatch, ask):
    price = polly_usage.Price(input=2, output=10, cache_read=0.1, cache_write=2.5)
    monkeypatch.setattr(polly_usage, "prices", lambda: {MODEL: price})
    _OpenAI(monkeypatch, _reply(LOOKUP), _reply([_says("One table.")]))

    usage = next(e for e in await ask() if e["type"] == "usage")

    assert usage == {
        "type": "usage",
        "model": MODEL,
        "calls": 2,
        "input_tokens": 200,
        "output_tokens": 100,
        "cache_read_tokens": 1200,
        "cache_write_tokens": 600,
        "cost_usd": pytest.approx((200 * 2 + 100 * 10 + 1200 * 0.1 + 600 * 2.5) / 1_000_000),
        "provider_cost_usd": None,
    }


async def test_a_turn_over_its_roles_cap_ends(monkeypatch, ask, lookups):
    from provisa.security import llm_budget

    class _Spent:
        async def admit(self, _model):
            pass

        def over_cap(self, usage, _model):
            return "over the cap" if usage.output_tokens >= 50 else None

        async def debit(self, _usage, _model):
            pass

    monkeypatch.setattr(llm_budget, "guard", lambda *_a: _Spent())
    openai = _OpenAI(monkeypatch, _reply(LOOKUP))

    assert [e["type"] for e in await ask()] == ["error", "usage", "done"]
    assert len(openai.sent) == 1
    assert lookups == []


async def test_the_last_round_calls_no_tool(monkeypatch, ask):
    openai = _OpenAI(monkeypatch, _reply(LOOKUP), _reply([_says("One table.")]))

    assert _texts(await ask(max_iterations=2)) == ["One table."]

    first, last = (sent for _, sent in openai.sent)
    assert (first["tool_choice"], last["tool_choice"]) == ("auto", "none")
    assert last["tools"] == first["tools"]
    assert "no tool calls left" in last["input"][-1]["content"]


async def test_a_reply_cut_at_the_limit_runs_no_call(monkeypatch, ask, lookups):
    cut = {**_call("list_tables", '{"sche'), "status": "incomplete"}
    openai = _OpenAI(monkeypatch, _reply([cut], **CUT), _reply([], **CUT))

    (text,) = _texts(await ask())

    assert "'length'" in text
    assert lookups == []
    assert "Your last reply was empty" in openai.inputs[1][-1]["content"]


async def test_a_refusal_is_shown(monkeypatch, ask):
    refusal = {**COMMENTARY, "content": [{"type": "refusal", "refusal": "I can't do that."}]}
    _OpenAI(monkeypatch, _reply([refusal]))

    assert _texts(await ask()) == ["I can't do that."]


async def test_a_failed_reply_raises_what_openai_said(monkeypatch, ask):
    error = {"code": "server_error", "message": "The model broke."}
    _OpenAI(monkeypatch, _reply([], status="failed", error=error, usage=None))

    with pytest.raises(LLMError, match="The model broke"):
        await ask()


async def test_a_refused_call_raises_as_a_chat_call_does(monkeypatch, ask):
    def refuse(_transport, _request):
        return httpx2.Response(400, json={"error": {"message": "no such model"}})

    monkeypatch.setattr(httpx2.HTTPTransport, "handle_request", refuse)

    with pytest.raises(LLMError, match="no such model"):
        await ask()


@pytest.mark.parametrize("model", CHAT_MODELS)
async def test_every_other_model_keeps_chat_completions(monkeypatch, ask, model):
    openai = _OpenAI(monkeypatch)

    assert _texts(await ask(model=model)) == ["from chat"]
    assert [url for url, _ in openai.sent] == [CHAT]


@pytest.mark.parametrize("endpoint_id", ["gw", "openai"])
async def test_a_custom_endpoint_keeps_chat_completions(monkeypatch, ask, endpoint_id):
    openai = _OpenAI(monkeypatch)
    endpoint = {
        "id": endpoint_id,
        "style": "openai",
        "base_url": "http://gateway.internal:8000/v1",
        "api_key_env": "OPENAI_API_KEY",
    }
    config = {
        "ai_endpoints": [endpoint],
        "ai_models": {"mcp_chat": {"vendor": endpoint_id, "model": MODEL}},
    }

    assert _texts(await ask(config=config)) == ["from chat"]
    assert [url for url, _ in openai.sent] == ["http://gateway.internal:8000/v1/chat/completions"]
