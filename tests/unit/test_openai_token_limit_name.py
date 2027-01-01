# Copyright (c) 2026 Kenneth Stott
# Canary: 6b1f9d34-2e7a-4c85-9a60-d3f7b8152ce9
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Each OpenAI model is sent the settings it takes (REQ-355, REQ-356, REQ-1797).

gpt-5.4-mini and gpt-6-luna refused every call with a 400 ("Unsupported parameter: 'max_tokens' is
not supported with this model. Use 'max_completion_tokens' instead."), and gpt-6-luna refused every
call with tools ("function tools conflict with the default 'reasoning_effort' in Chat
Completions"). The OpenAI SDK is real here and its HTTP transport is faked to refuse what
OpenAI refuses: no vendor is called.

Source: provisa/llm/client.py, provisa/api/mcp/chat.py
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import httpx2
import pytest
import yaml

from provisa.api.mcp import chat as chat_mod
from provisa.llm.client import ProvisaLLMClient
from tests.role_state import RoleState
from tests.system_commands import grant_system_commands

OPENAI = "https://api.openai.com/v1"
OLDER = ["gpt-4.1-mini", "gpt-4o-2024-08-06"]
NEWER = ["gpt-5.4-mini", "gpt-5.5-2026-04-23", "gpt-6-luna"]
#: The newer models whose reasoning is on unless a call turns it off.
REASONS_BY_DEFAULT = ["gpt-5.5-2026-04-23", "gpt-6-luna"]

SCHEMA = {
    "type": "object",
    "properties": {"a": {"type": "string"}},
    "required": ["a"],
    "additionalProperties": False,
}


def _refusal(param: str) -> httpx2.Response:
    return httpx2.Response(400, json={"error": {"message": f"refused: {param}", "param": param}})


def _openai(request: httpx2.Request) -> httpx2.Response:
    """OpenAI's Chat Completions, as far as these settings go."""
    sent = json.loads(request.content)
    model = sent["model"]
    if model in NEWER and "max_tokens" in sent:
        return _refusal("max_tokens")
    if model in OLDER and "reasoning_effort" in sent:
        return _refusal("reasoning_effort")
    if model in REASONS_BY_DEFAULT and "tools" in sent and sent.get("reasoning_effort") != "none":
        return _refusal("reasoning_effort")
    return _answer(request)


def _answer(request: httpx2.Request) -> httpx2.Response:
    return httpx2.Response(
        200,
        json={
            "id": "c1",
            "object": "chat.completion",
            "created": 1,
            "model": json.loads(request.content)["model"],
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": "ok"},
                    "finish_reason": "stop",
                }
            ],
            "usage": {"prompt_tokens": 5, "completion_tokens": 1, "total_tokens": 6},
        },
    )


class _Wire:
    """The OpenAI SDK's transport: ``answer`` for ``url``, and no other address."""

    def __init__(self, monkeypatch, url: str, answer: Callable[[httpx2.Request], httpx2.Response]):
        self.sent: list[dict[str, Any]] = []

        def handle(_transport, request: httpx2.Request) -> httpx2.Response:
            assert str(request.url) == url
            request.read()
            self.sent.append(json.loads(request.content))
            return answer(request)

        monkeypatch.setattr(httpx2.HTTPTransport, "handle_request", handle)


@pytest.fixture(autouse=True)
def _one_organization_with_a_key(monkeypatch):
    monkeypatch.setattr("provisa.core.secrets_providers._many_organisations", lambda: False)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)


def _client(vendor: str, model: str, endpoints: list[dict] | None = None) -> ProvisaLLMClient:
    return ProvisaLLMClient(
        "column_description",
        config={
            "ai_models": {"column_description": {"vendor": vendor, "model": model}},
            "ai_endpoints": endpoints or [],
        },
    )


@pytest.mark.parametrize("model", OLDER + NEWER)
def test_openai_is_sent_the_limit_by_the_name_it_takes(monkeypatch, model):
    wire = _Wire(monkeypatch, f"{OPENAI}/chat/completions", _openai)

    assert _client("openai", model).complete_sync("p", "s", 256) == "ok"

    sent = wire.sent[-1]
    assert sent["max_completion_tokens"] == 256
    # Neither is asked for: newer models refuse a temperature, older ones a reasoning effort.
    assert not {"max_tokens", "temperature", "top_p", "reasoning_effort"} & sent.keys()


@pytest.mark.parametrize("model", OLDER + NEWER)
def test_a_schema_held_answer_is_limited_the_same_way(monkeypatch, model):
    wire = _Wire(monkeypatch, f"{OPENAI}/chat/completions", _openai)

    answer = asyncio.run(
        _client("openai", model).complete_detailed(
            "p", "s", 256, reasoning_off=True, json_schema=SCHEMA, json_name="x"
        )
    )

    assert answer.text == "ok"
    sent = wire.sent[-1]
    assert sent["max_completion_tokens"] == 256
    assert "max_tokens" not in sent
    assert sent["response_format"]["json_schema"]["schema"] == SCHEMA


@pytest.mark.parametrize(
    "base_url",
    [
        "http://vllm.internal:8000/v1",
        "http://ollama.internal:11434/v1",
        "https://acme.openai.azure.com/openai/v1",
        "https://openrouter.ai/api/v1",
    ],
)
@pytest.mark.parametrize("endpoint_id", ["gw", "openai"])
def test_an_openai_compatible_server_keeps_max_tokens(monkeypatch, base_url, endpoint_id):
    wire = _Wire(monkeypatch, f"{base_url}/chat/completions", _answer)
    endpoint = {
        "id": endpoint_id,
        "style": "openai",
        "base_url": base_url,
        "api_key_env": "OPENAI_API_KEY",
    }

    _client(endpoint_id, "some-model", [endpoint]).complete_sync("p", "s", 256)

    sent = wire.sent[-1]
    assert sent["max_tokens"] == 256
    assert "max_completion_tokens" not in sent


async def _polly(monkeypatch, tmp_path, config: dict[str, Any]) -> list[dict]:
    path = tmp_path / "provisa.yaml"
    path.write_text(yaml.safe_dump({"sources": [], **config}))
    monkeypatch.setenv("PROVISA_CONFIG", str(path))
    state = grant_system_commands(
        RoleState(
            contexts={"analyst": SimpleNamespace(tables={}, joins={})},
            config=SimpleNamespace(roles=[SimpleNamespace(id="analyst", domain_access=["sales"])]),
        ),
        "analyst",
    )
    convo = [{"role": "user", "content": "hi"}]
    return [event async for event in chat_mod.run_chat(state, "analyst", convo)]


@pytest.mark.parametrize("model", OLDER + NEWER)
async def test_polly_calls_tools_on_each_model(monkeypatch, tmp_path, model):
    wire = _Wire(monkeypatch, f"{OPENAI}/chat/completions", _openai)

    events = await _polly(
        monkeypatch, tmp_path, {"ai_models": {"mcp_chat": {"vendor": "openai", "model": model}}}
    )

    assert [e["text"] for e in events if e["type"] == "text"] == ["ok"]
    sent = wire.sent[-1]
    assert sent["tools"]
    assert ("reasoning_effort" in sent) == (model in REASONS_BY_DEFAULT)


async def test_polly_sends_a_compatible_server_no_reasoning_setting(monkeypatch, tmp_path):
    wire = _Wire(monkeypatch, "http://vllm.internal:8000/v1/chat/completions", _answer)

    await _polly(
        monkeypatch,
        tmp_path,
        {
            "ai_endpoints": [
                {
                    "id": "gw",
                    "style": "openai",
                    "base_url": "http://vllm.internal:8000/v1",
                    "api_key_env": "OPENAI_API_KEY",
                }
            ],
            "ai_models": {"mcp_chat": {"vendor": "gw", "model": "gpt-6-luna"}},
        },
    )

    sent = wire.sent[-1]
    assert sent["tools"]
    assert "reasoning_effort" not in sent
    assert "max_tokens" in sent
