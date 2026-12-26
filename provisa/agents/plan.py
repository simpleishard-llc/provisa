# Copyright (c) 2026 Kenneth Stott
# Canary: 6fdf6bae-10f5-477b-9903-20667c542206
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The steps an agent is (REQ-2479): every agent is a plan, and one that reasons is a plan of ONE
step done by the model, which has the agent's instructions, all of its tools and all of its results.

A new agent starts as that one step. The chat runs it (``agents.chat_page``), and today a plan is
nothing else: a plan of more steps, or of one done by a command or a query, is refused until
REQ-2479 runs it. The step says what does it and nothing the agent's definition already says. This
module imports nothing of Provisa: ``core.models`` imports it.
"""

# Requirements: REQ-2465, REQ-2479

from __future__ import annotations

from collections.abc import Sequence
from typing import Literal

from pydantic import BaseModel, ConfigDict


class PlanStep(BaseModel):
    """One step of an agent: its name, and what does it."""

    model_config = ConfigDict(extra="forbid")

    name: str
    does: Literal["model"]


def reasoning() -> list[PlanStep]:
    """The plan of an agent that reasons."""
    return [PlanStep(name="answer", does="model")]


def plan_refusal(plan: Sequence[PlanStep]) -> str | None:
    """Why ``plan`` cannot be an agent's, or None when it can."""
    if len(plan) != 1:
        return f"its plan has {len(plan)} steps; an agent is a plan of one step done by the model"
    return None
