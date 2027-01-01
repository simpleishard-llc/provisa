# Copyright (c) 2026 Kenneth Stott
# Canary: 3f8c1a52-7d4e-4b96-a0e3-5c9d2b71e846
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The Messages API request arguments that set a Claude model's thinking, decided from its id.

Each model family takes its own form (Anthropic's per-model thinking table):

- Fable and Mythos (every version) and Opus 5.5 and later: thinking is always on. ``disabled`` and
  ``budget_tokens`` are refused with a 400; ``adaptive`` (or no ``thinking`` at all) is accepted.
  There is no off form: depth is set by ``output_config.effort``, so "off" is ``effort: low``.
- Sonnet 5.5 and later: ``disabled`` is refused; thinking off is ``{"type": "between_tools"}``.
- Opus 4.6 to 5, Sonnet 4.6 to 5, Haiku 5.5 and later: ``adaptive`` on, ``disabled`` off.
- Haiku 4.5, Opus and Sonnet before 4.6, Claude 3.7 Sonnet: no ``adaptive``; thinking on is
  ``{"type": "enabled", "budget_tokens": N}``, off is ``disabled``.
- Other Claude 3 models: no thinking at all; off is ``disabled`` (accepted), on sends nothing.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

# Requirements: REQ-355, REQ-356

#: ``claude-<family>-<major>[-<minor>]``: claude-opus-5-5, claude-haiku-4-5-20251001,
#: us.anthropic.claude-sonnet-4-6, claude-opus-4-5@20251101. A minor has one or two digits; the
#: eight-digit snapshot date that may follow is not a minor.
_CURRENT_ID = re.compile(
    r"claude-(fable|mythos|opus|sonnet|haiku)-(\d{1,2})(?:-(\d{1,2}))?(?!\d)", re.IGNORECASE
)
#: ``claude-<major>[-<minor>]-<family>``: the Claude 3 naming (claude-3-7-sonnet-20250219).
_LEGACY_ID = re.compile(r"claude-(\d)(?:-(\d))?-(opus|sonnet|haiku)", re.IGNORECASE)

#: A model with no off form is asked for its least thinking (Anthropic: "omit the param and lower
#: effort instead").
_LEAST_EFFORT = {"output_config": {"effort": "low"}}


@dataclass(frozen=True)
class _Claude:
    family: str
    version: tuple[int, int]


def _parse(model: str) -> _Claude | None:
    current = _CURRENT_ID.search(model)
    if current is not None:
        family, major, minor = current.groups()
        return _Claude(family.lower(), (int(major), int(minor or 0)))
    legacy = _LEGACY_ID.search(model)
    if legacy is not None:
        major, minor, family = legacy.groups()
        return _Claude(family.lower(), (int(major), int(minor or 0)))
    return None


def _always_thinks(claude: _Claude) -> bool:
    return claude.family in ("fable", "mythos") or (
        claude.family == "opus" and claude.version >= (5, 5)
    )


def _takes_adaptive(claude: _Claude) -> bool:
    if _always_thinks(claude):
        return True
    if claude.family == "haiku":
        return claude.version >= (5, 5)
    return claude.version >= (4, 6)


def binds_thinking(model: str) -> bool:
    """Whether ``model`` ties its thinking to what was sent before it, and may refuse a request that
    returns it after anything else (Anthropic's "preserved thinking")."""
    claude = _parse(model)
    if claude is None:
        return True  # not a known id: taken as a current model's, as in thinking_on
    first = {"fable": (5, 1), "mythos": (5, 1)}.get(claude.family, (5, 5))
    return claude.version >= first


def thinking_off(model: str) -> dict[str, Any]:
    """The request arguments that turn ``model``'s thinking off, or as near off as it goes."""
    claude = _parse(model)
    if claude is None:
        # Not a Claude model id (a model behind an Anthropic-style endpoint): the Messages API's
        # standard off form, the one every Claude model before Sonnet 5.5 and Opus 5.5 accepts.
        return {"thinking": {"type": "disabled"}}
    if _always_thinks(claude):
        return dict(_LEAST_EFFORT)
    if claude.family == "sonnet" and claude.version >= (5, 5):
        return {"thinking": {"type": "between_tools"}}
    return {"thinking": {"type": "disabled"}}


def thinking_on(model: str, max_tokens: int) -> dict[str, Any]:
    """The request arguments that let ``model`` think: adaptive where the model takes it, else a
    thinking budget of half of ``max_tokens`` (the other half is left for the answer), else none
    for a model that cannot think."""
    claude = _parse(model)
    if claude is None or _takes_adaptive(claude):
        # An id that is not a Claude model's is sent the current standard form.
        return {"thinking": {"type": "adaptive"}}
    if claude.version >= (4, 0) or (claude.family, claude.version) == ("sonnet", (3, 7)):
        return {"thinking": {"type": "enabled", "budget_tokens": max_tokens // 2}}
    return {}
