# Copyright (c) 2026 Kenneth Stott
# Canary: 3f0c2a8e-5d41-4b7e-9a63-1c7e9b2d4f15
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An agent with a fixed plan answers (REQ-2479): its steps run in order and no model is called.

Each step is a call of a tool the chat already has, ``run_sql`` or ``call_command``, made by the
same ``execute`` an agent's turn is given (``api.mcp.chat._as_agent``), so it runs as the caller,
within the agent's domains, under the same governance, and Chat shows it as it shows a step the
model took. The results are then made by :meth:`AgentTurn.updated` from the numbered steps, exactly
as a call of ``update_results`` makes them: checked against the contract, figures filled in, a
chart drawn, a cut result refused to a caller. Nothing here is a second engine.
"""

# Requirements: REQ-2479

from __future__ import annotations

import asyncio
import contextlib
import functools
import json
from collections.abc import AsyncGenerator, Callable, Mapping
from typing import Any

from provisa.agents.chat_page import _STEP, AgentTurn
from provisa.agents.contract import QUESTION
from provisa.agents.plan import (
    CommandStep,
    ModelStep,
    PlanStep,
    QueryStep,
    TextStep,
    resolved,
    text_of,
)

#: The tool each kind of step is a call of.
_TOOL = {"query": "run_sql", "command": "call_command"}


def _call(
    number: int,
    step: QueryStep | CommandStep,
    asked: Mapping[str, Any],
    settings: Mapping[str, Any],
    returned: Mapping[str, Mapping[str, Any]],
) -> dict[str, Any]:
    """The tool call ``step`` is on this run."""
    if isinstance(step, QueryStep):
        given: dict[str, Any] = {"sql": step.sql}
        if step.params:
            given["params"] = [resolved(v, asked, settings, returned) for v in step.params]
        for paged in ("limit", "offset"):
            value = resolved(getattr(step, paged), asked, settings, returned)
            if value is not None:
                given[paged] = value
    else:
        given = {
            "name": step.command,
            "arguments": {
                k: resolved(v, asked, settings, returned) for k, v in step.arguments.items()
            },
        }
    return {"id": f"plan_{number}_{step.name}", "name": _TOOL[step.does], "input": given}


def _conditions(turn: AgentTurn, asked: Mapping[str, Any]) -> str:
    """What the results show, with the values they were made for."""
    said = ", ".join(f"{k} {v}" for k, v in asked.items() if k != QUESTION)
    return f"{turn.name}: {said}" if said else turn.name


async def run(
    turn: AgentTurn,
    plan: list[PlanStep],
    asked: Mapping[str, Any],
    execute: Callable[..., Any],
    run_calls: Callable[..., AsyncGenerator[dict]],
    *,
    with_queries: bool,
    nudge: str,
) -> AsyncGenerator[dict]:
    """Run ``plan`` for the ``asked`` values, the question among them, yielding the events of a chat turn: each step's
    ``tool_use`` and ``tool_result``, then ``results``, then ``done``. ``run_calls`` runs calls
    with ``execute`` as the chat runs them (``polly_lookups.run``). A step that fails ends the run
    with an error naming it, and no results."""
    settings = dict(turn.served.settings)
    convo: list[Any] = [{"role": "user", "content": _conditions(turn, asked)}]
    numbers: dict[str, int] = {}
    returned: dict[str, Mapping[str, Any]] = {}
    texts: dict[str, str] = {}
    for at, step in enumerate(plan, 1):
        assert not isinstance(step, ModelStep)  # a fixed plan has none
        try:
            if isinstance(step, TextStep):
                texts[step.gives] = text_of(step, asked)
                continue
            call = _call(at, step, asked, settings, returned)
        except LookupError as exc:
            yield {"type": "error", "error": f"The step {step.name!r} of the plan: {exc}"}
            yield {"type": "done"}
            return
        results: list[dict] = []
        async with contextlib.aclosing(run_calls([call], execute, results, at_once=1)) as events:
            async for event in events:
                yield event
        [result] = results
        if result["is_error"]:
            yield {
                "type": "error",
                "error": f"The step {step.name!r} of the plan failed: {result['content']}",
            }
            yield {"type": "done"}
            return
        returned[step.name] = json.loads(result["content"])
        turn.number(convo, [call], results)
        convo.append({"role": "assistant", "content": [{"type": "tool_use", **call}]})
        convo.append({"role": "user", "content": results})
        numbered = _STEP.match(result["content"])
        if numbered is not None:  # numbered where there are results to name it (keeps_results)
            numbers[step.name] = int(numbered[1])
    if not turn.keeps_results():
        # Its one result is a text, said as a chat says its answer (as_command reads it so).
        [answer] = turn.contract.returned()
        yield {"type": "text", "text": texts[answer.name]}
        yield {"type": "done"}
        return
    given: dict[str, Any] = dict(texts)
    for step in plan:
        if isinstance(step, QueryStep | CommandStep) and step.gives is not None:
            given[step.gives] = numbers[step.name]
    arguments = {
        "shows": _conditions(turn, asked),
        "changed": "Made by its plan",
        "results": given,
    }
    try:
        # On a thread, as a call of update_results is made: a chart is drawn by a process of its own.
        version = await asyncio.to_thread(
            functools.partial(turn.updated, with_queries=with_queries), arguments, convo, nudge
        )
    except ValueError as exc:
        yield {"type": "error", "error": f"The plan's results: {exc}"}
        yield {"type": "done"}
        return
    yield {"type": "results", "version": version}
    yield {"type": "done"}
