# Copyright (c) 2026 Kenneth Stott
# Canary: 5ebb4b68-bbf0-4794-a0d8-cc20d612b296
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The tool ids of a chat's history, as the vendor it is sent to takes them.

The browser resends the tool rounds of the conversation (REQ-1795), and an id is whatever the vendor
of that round made. When the chat's vendor changes, the new one may refuse the old one's ids."""

from __future__ import annotations

import hashlib
import re
from typing import Any

# What each API accepts as a tool call's id, from its own refusals (none documents it in full).
# Anthropic: "String should match pattern '^[a-zA-Z0-9_-]+$'", at most 64 characters on Bedrock.
_ANTHROPIC = re.compile(r"[a-zA-Z0-9_-]{1,64}")
# OpenAI, and Groq after it: "string too long. Expected a string with maximum length 40".
_OPENAI = re.compile(r".{1,40}", re.DOTALL)
# Mistral: "must be a-z, A-Z, 0-9, with a length of 9".
_MISTRAL = re.compile(r"[a-zA-Z0-9]{9}")


def _accepted(provider: str, model: str) -> re.Pattern[str] | None:
    """The ids ``provider`` accepts for ``model``; None for one with no known limit. A Claude or
    Mistral model behind an OpenAI-wire gateway is held to its own vendor's."""
    if provider == "anthropic" or "claude" in model:
        return _ANTHROPIC
    if provider == "mistral" or model.startswith("mistralai/"):
        return _MISTRAL
    if provider in ("openai", "groq"):
        return _OPENAI
    return None


def _new_id(old: str, nth: int) -> str:
    """An id every vendor accepts. The same for the same call each time the conversation is sent,
    so the vendor's prompt cache still matches."""
    return hashlib.sha256(f"{nth}:{old}".encode()).hexdigest()[:9]


def accepted_ids(messages: list[dict], provider: str, model: str) -> list[dict]:
    """``messages`` with each tool id the vendor refuses rewritten, alike in the call and its
    result: one it does not accept, or one an earlier round used (ids must be unique)."""
    accepted = _accepted(provider, model)
    if accepted is None:
        return messages
    uses: dict[str, int] = {}
    # The ids of the latest assistant turn: its results are the user turn that follows it.
    current: dict[str, str] = {}

    def _call(block: dict) -> dict:
        old = block["id"]
        if old not in current:
            nth = uses.get(old, 0)
            uses[old] = nth + 1
            keep = nth == 0 and accepted.fullmatch(old) is not None
            current[old] = old if keep else _new_id(old, nth)
        return {**block, "id": current[old]}

    def _block(block: Any) -> Any:
        kind = block.get("type")
        if kind == "tool_use":
            return _call(block)
        if kind == "tool_result":
            return {**block, "tool_use_id": current[block["tool_use_id"]]}
        return block

    out: list[dict] = []
    for message in messages:
        if message["role"] == "assistant":
            current = {}
        content = message["content"]
        if isinstance(content, list):
            message = {**message, "content": [_block(b) for b in content]}
        out.append(message)
    return out
