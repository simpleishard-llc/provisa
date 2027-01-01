# Copyright (c) 2026 Kenneth Stott
# Canary: 586bb924-8dac-48fa-955d-dd98e14d6b5e
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""Short-output catalog roles on a reasoning-by-default model behind OpenRouter (REQ-2006, REQ-355).

A sandbox's table_description, column_description and glossary_definition roles run the tier's
model through OpenRouter (default anthropic/claude-haiku-5.5), which reasons by default and spends
a 128- or 256-token budget before any text. Each call of these roles turns the model's reasoning
off with OpenRouter's documented ``reasoning`` object, as the NL query roles do.

Source: provisa/llm/client.py (ProvisaLLMClient, _REASONING_OFF_OPERATIONS).
"""

from __future__ import annotations

import asyncio
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from provisa.llm.client import ProvisaLLMClient

_MODEL = "anthropic/claude-haiku-5.5"
_ROLES = ("table_description", "column_description", "glossary_definition")
_CONFIG = {
    "ai_models": {role: {"vendor": "gw", "model": _MODEL} for role in _ROLES},
    "ai_endpoints": [{"id": "gw", "style": "openai", "base_url": "https://openrouter.ai/api/v1"}],
}
_KEYS = {"gw": "sk-test"}


def _endpoint_module(sent: list[dict]) -> MagicMock:
    """aisuite stand-in: an OpenAI-compatible endpoint that records each request and answers."""

    class _Client:
        def __init__(self, config=None):
            self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

        def create(self, **request):
            sent.append(request)
            return SimpleNamespace(
                choices=[
                    SimpleNamespace(
                        message=SimpleNamespace(content="A short description."),
                        finish_reason="stop",
                    )
                ],
                usage=SimpleNamespace(completion_tokens=4),
            )

    stub = MagicMock()
    stub.Client = _Client
    return stub


@pytest.mark.parametrize("role", _ROLES)
def test_complete_turns_the_models_reasoning_off(role: str):
    sent: list[dict] = []
    llm = ProvisaLLMClient(role, config=_CONFIG, api_keys=_KEYS)
    with pytest.MonkeyPatch.context() as patched:
        patched.setitem(sys.modules, "aisuite", _endpoint_module(sent))
        text = asyncio.run(llm.complete("Describe orders.", system="catalog", max_tokens=128))
    assert text == "A short description."
    assert len(sent) == 1
    assert sent[0]["model"] == f"openai:{_MODEL}"
    assert sent[0]["extra_body"] == {"reasoning": {"enabled": False}}


@pytest.mark.parametrize("role", _ROLES)
def test_complete_detailed_turns_the_models_reasoning_off(role: str):
    sent: list[dict] = []
    llm = ProvisaLLMClient(role, config=_CONFIG, api_keys=_KEYS)
    with pytest.MonkeyPatch.context() as patched:
        patched.setitem(sys.modules, "aisuite", _endpoint_module(sent))
        answer = asyncio.run(
            llm.complete_detailed("Describe orders.", system="catalog", max_tokens=256)
        )
    assert answer.text == "A short description."
    assert len(sent) == 1
    assert sent[0]["extra_body"] == {"reasoning": {"enabled": False}}
