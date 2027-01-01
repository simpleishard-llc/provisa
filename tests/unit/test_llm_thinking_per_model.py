# Copyright (c) 2026 Kenneth Stott
# Canary: 9e2b7c41-6a3d-4f58-b1e0-8d4c2a7f5e93
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Each Claude model is sent the thinking setting it accepts (REQ-355, REQ-356).

Claude Opus 5.5 refuses ``thinking: disabled`` ("Use thinking.type.adaptive") and Claude Sonnet
5.5 refuses it too ("send thinking: between_tools"); every NL role asked those models with
reasoning off failed with a 400. The Anthropic SDK is real here and its HTTP transport is faked
(respx): no vendor is called.

Source: provisa/llm/anthropic_thinking.py, provisa/llm/client.py, provisa/api/mcp/chat.py
"""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest
import respx

from provisa.llm.anthropic_thinking import binds_thinking, thinking_off, thinking_on
from provisa.llm.client import ProvisaLLMClient

ANTHROPIC_URL = "https://api.anthropic.com/v1/messages"

_DISABLED = {"thinking": {"type": "disabled"}}
_LEAST_EFFORT = {"output_config": {"effort": "low"}}
_ADAPTIVE = {"thinking": {"type": "adaptive"}}

#: (model id, what turns its thinking off, what lets it think at max_tokens=32000)
FAMILIES = [
    ("claude-fable-5-2", _LEAST_EFFORT, _ADAPTIVE),
    ("claude-fable-5", _LEAST_EFFORT, _ADAPTIVE),
    ("claude-mythos-5-2", _LEAST_EFFORT, _ADAPTIVE),
    ("claude-opus-5-5", _LEAST_EFFORT, _ADAPTIVE),
    ("claude-opus-5", _DISABLED, _ADAPTIVE),
    ("claude-opus-4-8", _DISABLED, _ADAPTIVE),
    ("claude-opus-4-6", _DISABLED, _ADAPTIVE),
    (
        "claude-opus-4-5-20251101",
        _DISABLED,
        {"thinking": {"type": "enabled", "budget_tokens": 16000}},
    ),
    ("claude-sonnet-5-5", {"thinking": {"type": "between_tools"}}, _ADAPTIVE),
    ("claude-sonnet-5", _DISABLED, _ADAPTIVE),
    ("claude-sonnet-4-6", _DISABLED, _ADAPTIVE),
    ("claude-haiku-5-5", _DISABLED, _ADAPTIVE),
    (
        "claude-haiku-4-5-20251001",
        _DISABLED,
        {"thinking": {"type": "enabled", "budget_tokens": 16000}},
    ),
    (
        "claude-3-7-sonnet-20250219",
        _DISABLED,
        {"thinking": {"type": "enabled", "budget_tokens": 16000}},
    ),
    ("claude-3-5-haiku-20241022", _DISABLED, {}),
]


@pytest.mark.parametrize(("model", "off", "on"), FAMILIES)
def test_each_family_has_its_own_thinking_forms(model, off, on):
    assert thinking_off(model) == off
    assert thinking_on(model, 32000) == on


@pytest.mark.parametrize(
    "model",
    ["us.anthropic.claude-opus-5-5", "anthropic.claude-opus-5-5", "claude-opus-5-5@20261101"],
)
def test_a_platform_prefix_or_snapshot_does_not_change_the_family(model):
    assert thinking_off(model) == _LEAST_EFFORT


def test_a_later_version_of_a_family_keeps_its_newest_rule():
    assert thinking_off("claude-opus-6") == _LEAST_EFFORT
    assert thinking_off("claude-sonnet-6") == {"thinking": {"type": "between_tools"}}


def test_a_model_that_is_not_claude_keeps_the_standard_forms():
    # An Anthropic-style endpoint serving another vendor's model.
    assert thinking_off("kimi-k2") == _DISABLED
    assert thinking_on("kimi-k2", 32000) == _ADAPTIVE


def _whole(model: str) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "id": "msg_1",
            "type": "message",
            "role": "assistant",
            "model": model,
            "content": [{"type": "text", "text": "ok"}],
            "stop_reason": "end_turn",
            "stop_sequence": None,
            "usage": {"input_tokens": 12, "output_tokens": 3},
        },
    )


def _sse(model: str) -> httpx.Response:
    events = [
        (
            "message_start",
            {
                "type": "message_start",
                "message": {
                    "id": "msg_1",
                    "type": "message",
                    "role": "assistant",
                    "model": model,
                    "content": [],
                    "stop_reason": None,
                    "stop_sequence": None,
                    "usage": {"input_tokens": 12, "output_tokens": 1},
                },
            },
        ),
        (
            "content_block_start",
            {
                "type": "content_block_start",
                "index": 0,
                "content_block": {"type": "text", "text": ""},
            },
        ),
        (
            "content_block_delta",
            {
                "type": "content_block_delta",
                "index": 0,
                "delta": {"type": "text_delta", "text": "ok"},
            },
        ),
        ("content_block_stop", {"type": "content_block_stop", "index": 0}),
        (
            "message_delta",
            {
                "type": "message_delta",
                "delta": {"stop_reason": "end_turn", "stop_sequence": None},
                "usage": {"output_tokens": 3},
            },
        ),
        ("message_stop", {"type": "message_stop"}),
    ]
    body = "".join(f"event: {name}\ndata: {json.dumps(data)}\n\n" for name, data in events)
    return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=body)


def _client(model: str) -> ProvisaLLMClient:
    cfg = {"ai_models": {"x": {"vendor": "anthropic", "model": model}}}
    return ProvisaLLMClient("x", config=cfg, api_keys={"anthropic": "test-key"})


def _thinking_settings(sent: dict) -> dict:
    return {k: sent[k] for k in ("thinking", "output_config") if k in sent}


@pytest.mark.parametrize(("model", "off", "_on"), FAMILIES)
@respx.mock
def test_a_reasoning_off_call_sends_the_models_off_form(model, off, _on):
    route = respx.post(ANTHROPIC_URL).mock(return_value=_whole(model))

    answer = asyncio.run(_client(model).complete_detailed("p", "s", 256, reasoning_off=True))

    assert answer.text == "ok"
    assert _thinking_settings(json.loads(route.calls.last.request.content)) == off


@pytest.mark.parametrize(("model", "off", "_on"), FAMILIES)
@respx.mock
def test_a_streamed_reasoning_off_call_sends_the_models_off_form(model, off, _on):
    route = respx.post(ANTHROPIC_URL).mock(return_value=_sse(model))

    answer = asyncio.run(_client(model).complete_detailed("p", "s", 128_000, reasoning_off=True))

    assert answer.text == "ok"
    assert _thinking_settings(json.loads(route.calls.last.request.content)) == off


@respx.mock
def test_least_effort_and_a_json_answer_share_output_config():
    model = "claude-opus-5-5"
    route = respx.post(ANTHROPIC_URL).mock(return_value=_whole(model))
    schema = {"type": "object", "properties": {"a": {"type": "integer"}}, "required": ["a"]}

    asyncio.run(
        _client(model).complete_detailed(
            "p", "s", 256, reasoning_off=True, json_schema=schema, json_name="x"
        )
    )

    sent = json.loads(route.calls.last.request.content)
    assert "thinking" not in sent
    assert sent["output_config"] == {
        "effort": "low",
        "format": {"type": "json_schema", "schema": schema},
    }


@pytest.mark.parametrize(
    ("model", "binds"),
    [
        ("claude-opus-5-6", True),
        ("claude-opus-5-5", True),
        ("claude-opus-5", False),
        ("claude-sonnet-5-5", True),
        ("claude-sonnet-4-6", False),
        ("claude-haiku-5-5", True),
        ("claude-haiku-4-5-20251001", False),
        ("claude-fable-5-1", True),
        ("claude-fable-5", False),
        ("a-gateway-model", True),
    ],
)
def test_the_models_that_tie_thinking_to_what_came_before_it(model, binds):
    """Anthropic's list of models with preserved thinking."""
    assert binds_thinking(model) is binds
