# Copyright (c) 2026 Kenneth Stott
# Canary: 15220d04-2f61-4712-af02-7fbc2784eed3
# Canary: placeholder
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""Relationship discovery on a reasoning-by-default model behind OpenRouter (REQ-413, REQ-2006).

A discovery call lists as many table pairs as its output limit answers at
provisa.discovery.windows.TOKENS_PER_PAIR tokens each. The sandbox tier's model
(anthropic/claude-haiku-5.5 on OpenRouter) reasons by default, and its reasoning is spent from that
same limit before the answer, so the answer stopped mid-list and the pairs after the cut went
unanswered. Each relationship_inference call turns the model's reasoning off.

Source: provisa/llm/client.py (ProvisaLLMClient, _REASONING_OFF_OPERATIONS).
"""

from __future__ import annotations

import sys
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from provisa.discovery.run import OPERATION, SYSTEM_PROMPT
from provisa.llm.client import ProvisaLLMClient

_MODEL = "anthropic/claude-haiku-5.5"
_CONFIG = {
    "ai_models": {OPERATION: {"vendor": "gw", "model": _MODEL}},
    "ai_endpoints": [{"id": "gw", "style": "openai", "base_url": "https://openrouter.ai/api/v1"}],
}
_KEYS = {"gw": "sk-test"}
_ANSWER = '[{"pair":1,"column_pairs":"none"}]'


def _endpoint_module(sent: list[dict]) -> MagicMock:
    """aisuite stand-in: an OpenAI-compatible endpoint that records each request and answers."""

    class _Client:
        def __init__(self, config=None):
            self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

        def create(self, **request):
            sent.append(request)
            return SimpleNamespace(
                choices=[
                    SimpleNamespace(message=SimpleNamespace(content=_ANSWER), finish_reason="stop")
                ],
                usage=SimpleNamespace(completion_tokens=12),
            )

    stub = MagicMock()
    stub.Client = _Client
    return stub


def test_a_discovery_call_turns_the_models_reasoning_off():
    sent: list[dict] = []
    llm = ProvisaLLMClient(OPERATION, config=_CONFIG, api_keys=_KEYS)
    with pytest.MonkeyPatch.context() as patched:
        patched.setitem(sys.modules, "aisuite", _endpoint_module(sent))
        answer = llm.complete_sync_detailed("## Tables\n[]", SYSTEM_PROMPT, 4_096)
    assert answer.text == _ANSWER
    assert len(sent) == 1
    assert sent[0]["model"] == f"openai:{_MODEL}"
    assert sent[0]["extra_body"] == {"reasoning": {"enabled": False}}
