# Copyright (c) 2026 Kenneth Stott
# Canary: 7c3e9a14-5b2d-4f81-a6e0-d93b1c47f528
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""NL query generation on a reasoning-by-default model behind OpenRouter (REQ-2006, REQ-355).

A sandbox's NL roles (table selection, SQL generation) run the tier's model through OpenRouter,
default anthropic/claude-haiku-5.5, which reasons by default. Sent no reasoning setting, it spent
the whole output budget reasoning and answered no text on every NL surface. Each NL call turns
the model's reasoning off with OpenRouter's documented ``reasoning`` object; a model that still
answers no text is reported by name.

Source: provisa/llm/client.py (ProvisaLLMClient), provisa/api/data/endpoint_dev.py
(_run_table_selection), provisa/nl/loop.py (generation_loop).
"""

from __future__ import annotations

import asyncio
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from provisa.llm.client import LLMEmptyResponseError, ProvisaLLMClient
from provisa.nl.loop import CompileResult, generation_loop

_MODEL = "anthropic/claude-haiku-5.5"
_CONFIG = {
    "ai_models": {
        "table_selection": {"vendor": "gw", "model": _MODEL},
        "sql_generation": {"vendor": "gw", "model": _MODEL},
    },
    "ai_endpoints": [{"id": "gw", "style": "openai", "base_url": "https://openrouter.ai/api/v1"}],
}
_KEYS = {"gw": "sk-test"}


class _FakeOpenAIEndpoint:
    """An OpenAI-compatible endpoint standing in for aisuite's client: records each request and
    answers ``content`` with ``finish_reason`` stop, as OpenRouter does when the model's reasoning
    spent the budget (content None)."""

    def __init__(self, content: str | None) -> None:
        self.sent: list[dict] = []
        self._content = content

    def module(self) -> MagicMock:
        endpoint = self

        class _Client:
            def __init__(self, config=None):
                self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

            def create(self, **request):
                endpoint.sent.append(request)
                return SimpleNamespace(
                    choices=[
                        SimpleNamespace(
                            message=SimpleNamespace(content=endpoint._content),
                            finish_reason="stop",
                        )
                    ],
                    usage=SimpleNamespace(completion_tokens=0),
                )

        stub = MagicMock()
        stub.Client = _Client
        return stub


def _select_tables(endpoint: _FakeOpenAIEndpoint) -> set[str]:
    from provisa.api.data.endpoint_dev import _run_table_selection

    nodes = {"Orders": SimpleNamespace(domain_id="sales", table_name="orders", parameters=())}
    with pytest.MonkeyPatch.context() as patched:
        patched.setitem(sys.modules, "aisuite", endpoint.module())
        return asyncio.run(
            _run_table_selection(
                nodes,
                "how many orders?",
                lambda d: d or "default",
                {"orders": "Orders"},
                config=_CONFIG,
                api_keys=_KEYS,
            )
        )


def _generate(endpoint: _FakeOpenAIEndpoint) -> tuple[str | None, str | None]:
    llm = ProvisaLLMClient("sql_generation", config=_CONFIG, api_keys=_KEYS)
    with pytest.MonkeyPatch.context() as patched:
        patched.setitem(sys.modules, "aisuite", endpoint.module())
        return asyncio.run(
            generation_loop(
                "how many orders?",
                "sql",
                "type Query { orders: [Int] }",
                lambda _q: CompileResult(valid=True),
                llm,
                max_iterations=1,
            )
        )


def test_table_selection_turns_the_models_reasoning_off():
    endpoint = _FakeOpenAIEndpoint("orders")
    assert _select_tables(endpoint) == {"Orders"}
    assert len(endpoint.sent) == 1
    assert endpoint.sent[0]["model"] == f"openai:{_MODEL}"
    assert endpoint.sent[0]["extra_body"] == {"reasoning": {"enabled": False}}
    assert endpoint.sent[0]["max_tokens"] == 1024


def test_query_generation_turns_the_models_reasoning_off():
    endpoint = _FakeOpenAIEndpoint("SELECT COUNT(*) FROM orders")
    assert _generate(endpoint) == ("SELECT COUNT(*) FROM orders", None)
    assert len(endpoint.sent) == 1
    assert endpoint.sent[0]["extra_body"] == {"reasoning": {"enabled": False}}


def test_a_table_selection_answer_with_no_text_is_reported_by_model():
    with pytest.raises(LLMEmptyResponseError, match=f"openai:{_MODEL} returned no message"):
        _select_tables(_FakeOpenAIEndpoint(None))


def test_a_generation_answer_with_no_text_is_reported_by_model():
    query, error = _generate(_FakeOpenAIEndpoint(None))
    assert query is None
    assert error is not None
    assert f"openai:{_MODEL} returned no message content" in error
