# Copyright (c) 2026 Kenneth Stott
# Canary: e9f53522-a226-44f5-b605-a1b20ef0fac9
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""OpenAI's newer models are held to the limits OpenAI publishes, not to the default 4,096 output
tokens (REQ-464), and a custom endpoint at OpenAI's own host is sent what OpenAI takes (REQ-1790).

The OpenAI SDK is real here and its HTTP transport is faked: no vendor is called.

Source: provisa/llm/limits.py, provisa/llm/client.py
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import httpx2
import pytest

from provisa.llm.client import ProvisaLLMClient
from provisa.llm.limits import Limits, limits_for

#: (max input tokens, or the context window where the page prints no max input; max output tokens),
#: from developers.openai.com/api/docs/models/<id>, read 2026-12-28.
PUBLISHED = {
    "gpt-6.3-astra": (922_000, 128_000),
    "gpt-6.2-astra": (922_000, 128_000),
    "gpt-6.2-sol": (922_000, 128_000),
    "gpt-6.2-cyber": (922_000, 128_000),
    "gpt-6.1-sol": (1_050_000, 128_000),
    "gpt-6.1-terra": (1_050_000, 128_000),
    "gpt-6-astra": (1_050_000, 128_000),
    "gpt-6-sol": (1_050_000, 128_000),
    "gpt-6-luna": (1_050_000, 128_000),
    "gpt-6-cyber": (1_050_000, 128_000),
    "gpt-5.6-sol": (1_050_000, 128_000),
    "gpt-5.6-terra": (1_050_000, 128_000),
    "gpt-5.6-luna": (1_050_000, 128_000),
    "gpt-5.6-cyber": (400_000, 128_000),
    "gpt-5.5": (1_050_000, 128_000),
    "gpt-5.5-pro": (1_050_000, 128_000),
    "gpt-5.4": (1_050_000, 128_000),
    "gpt-5.4-pro": (1_050_000, 128_000),
    "gpt-5.4-mini": (400_000, 128_000),
    "gpt-5.4-nano": (400_000, 128_000),
    "gpt-5.3-codex": (400_000, 128_000),
    "gpt-5.2": (400_000, 128_000),
    "gpt-5.2-pro": (400_000, 128_000),
    "gpt-5.1": (400_000, 128_000),
}

SCHEMA = {
    "type": "object",
    "properties": {"a": {"type": "string"}},
    "required": ["a"],
    "additionalProperties": False,
}


@pytest.mark.parametrize("model", PUBLISHED)
def test_a_newer_openai_model_takes_openais_published_figures(model):
    assert limits_for("openai", model, {}) == Limits(*PUBLISHED[model], "known")


def test_a_dated_snapshot_of_a_newer_model_takes_its_figures():
    assert limits_for("openai", "gpt-5.5-2026-04-23", {}) == Limits(1_050_000, 128_000, "known")


def _sent(monkeypatch, base_url: str, model: str, **asked: Any) -> dict[str, Any]:
    """What a call through a custom OpenAI-style endpoint at ``base_url`` puts on the wire."""
    bodies: list[dict[str, Any]] = []

    def handle(_transport, request: httpx2.Request) -> httpx2.Response:
        assert str(request.url) == f"{base_url.rstrip('/')}/chat/completions"
        request.read()
        bodies.append(json.loads(request.content))
        return httpx2.Response(
            200,
            json={
                "id": "c1",
                "object": "chat.completion",
                "created": 1,
                "model": model,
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

    monkeypatch.setattr(httpx2.HTTPTransport, "handle_request", handle)
    monkeypatch.setattr("provisa.core.secrets_providers._many_organisations", lambda: False)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    endpoint = {
        "id": "gw",
        "style": "openai",
        "base_url": base_url,
        "api_key_env": "OPENAI_API_KEY",
    }
    client = ProvisaLLMClient(
        "column_description",
        config={
            "ai_models": {"column_description": {"vendor": "gw", "model": model}},
            "ai_endpoints": [endpoint],
        },
    )
    assert asyncio.run(client.complete_detailed("p", "s", 256, **asked)).text == "ok"
    return bodies[-1]


@pytest.mark.parametrize("base_url", ["https://api.openai.com/v1", "https://api.openai.com/v1/"])
@pytest.mark.parametrize("model", ["gpt-6-luna", "gpt-4.1-mini"])
def test_an_endpoint_at_openais_host_is_sent_what_openai_takes(monkeypatch, base_url, model):
    sent = _sent(monkeypatch, base_url, model, json_schema=SCHEMA)

    assert sent["max_completion_tokens"] == 256
    assert sent["response_format"]["json_schema"]["schema"] == SCHEMA
    # Reasoning stays at the vendor's default (maintainer, 2026-11-04).
    assert not {"max_tokens", "reasoning_effort", "reasoning"} & sent.keys()


@pytest.mark.parametrize(
    "base_url",
    [
        "https://api.openai.com.gateway.internal/v1",
        "https://gateway.internal/api.openai.com/v1",
        # Azure's v1 API serves models that take only one name or the other, under deployment
        # names the customer chose: neither the address nor the name says which to send.
        "https://acme.openai.azure.com/openai/v1",
    ],
)
def test_an_endpoint_at_another_host_keeps_max_tokens(monkeypatch, base_url):
    sent = _sent(monkeypatch, base_url, "gpt-6-luna")

    assert sent["max_tokens"] == 256
    assert "max_completion_tokens" not in sent
