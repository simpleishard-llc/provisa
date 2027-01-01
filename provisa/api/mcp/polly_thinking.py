# Copyright (c) 2026 Kenneth Stott
# Canary: 58db8ecd-42c7-4b5d-aa54-c30fe4efd3ed
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Which thinking of a conversation goes back to the Claude model that did it.

A model with preserved thinking ties each thinking block to exactly what was sent before it: the
system prompt, the tools and every earlier message. It refuses the whole request once any of that
differs ("The block is bound to a different conversation"), and here it may: the system prompt
names the page the person is on and an agent's results, a deployment changes the tools, and what a
person chose while a tool waited joins the history afterwards.

So a reply carries a :data:`STAMP`, a digest of what was sent before it, as one more block of its
content, which the browser returns with the rest. The next request sends a reply's thinking only
where what comes before it now has that digest, and never the stamp. What was said, called and
returned always goes."""

# Requirements: REQ-1008, REQ-1838

from __future__ import annotations

import hashlib
import json
from typing import Any

from provisa.llm.anthropic_thinking import binds_thinking

#: The block type of a stamp. No vendor is sent one.
STAMP = "provisa_sent_before"

_THINKING = ("thinking", "redacted_thinking")


def stamp(digest: str) -> dict[str, str]:
    """The block that says a reply came after what ``digest`` (:func:`sent`) is of."""
    return {"type": STAMP, "digest": digest}


def _told(content: Any) -> Any:
    """``content`` without its thinking, which the check does not compare."""
    if isinstance(content, str):
        return content
    return [b for b in content if b["type"] not in _THINKING]


def _bytes(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True).encode() + b"\n"


def sent(
    convo: list[dict], *, model: str, system: str, tools: list[dict]
) -> tuple[list[dict], str]:
    """``convo`` as ``model`` is sent it after ``system`` and ``tools``, and the digest of all of
    it, for the stamp of the reply. A thinking block with no stamp beside it is of a conversation
    begun before there were any, and is left out."""
    binds = binds_thinking(model)
    before = hashlib.sha256(_bytes([system, tools]))
    out: list[dict] = []
    for message in convo:
        role, content = message["role"], message["content"]
        if role == "assistant" and not isinstance(content, str):
            stamped = [b["digest"] for b in content if b["type"] == STAMP]
            content = [b for b in content if b["type"] != STAMP]
            if binds and stamped != [before.hexdigest()]:
                content = _told(content)
        before.update(_bytes([role, _told(content)]))
        out.append({**message, "content": content})
    return out, before.hexdigest()
