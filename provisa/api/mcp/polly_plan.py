# Copyright (c) 2026 Kenneth Stott
# Canary: c0d34c17-8220-460e-b3b2-dfff5a996050
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Polly's plan: for a request that needs several steps she states them in plain words, and restates
the list as each one ends. The words are the model's own, given through one tool, ``show_plan``,
which runs nothing: each call streams to the browser as a ``plan`` event of its own and is never
among the tools the chat panel's strip names. A call carries the whole list, so a step added or
dropped is a list that differs, and no plan is held on the server between requests. A reply that
works on without restating an open plan is asked for it beside its results (:func:`progress_asked`).

Parts of a request that do not need each other run at once, and there the server says how each
stands (REQ-2470): the model speaks only between its replies, so it cannot tell when one ended. A
part is a step of the plan the model names where it asks for the work, in ``part`` of a lookup or
of run_helpers (``polly_helpers``); the :class:`Board` keeps the turn's plan and each part's state,
time and result on it."""

# Requirements: REQ-2455, REQ-2470

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

SHOW_PLAN = "show_plan"

_ENDED = ("done", "failed")
_STATUSES = ("pending", "running", *_ENDED)

SPEC: dict[str, Any] = {
    "name": SHOW_PLAN,
    "description": (
        "Show the user your plan, or its progress: every step, in order, each time. The user sees "
        "the list, not a tool call."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "steps": {
                "type": "array",
                "minItems": 1,
                "items": {
                    "type": "object",
                    "properties": {
                        "text": {
                            "type": "string",
                            "description": "The step in a few plain words, no tool names",
                        },
                        "status": {"type": "string", "enum": list(_STATUSES)},
                        "result": {
                            "type": "string",
                            "description": "done: what it gave, in one line. failed: why",
                        },
                    },
                    "required": ["text", "status"],
                },
            }
        },
        "required": ["steps"],
    },
}

SYSTEM_SECTION = (
    "YOUR PLAN: when a request needs several steps the user would name themselves (register a "
    "table, relate it, chart the result), call show_plan before you begin, in the same reply as "
    "the first step's tool call; never wait for approval. The user sees only what you state: "
    "running is every step the calls beside it work on, several at once when you work on several. "
    "Whenever a step ends or another begins, call it again, in the same reply as the next tool "
    "calls. Keep a step's words the same from call to call; add or drop steps when the work "
    "changes. Close the plan in your last reply: show_plan with every step done or failed, beside "
    "your full answer as text. A simple question gets no plan, however many lookups it takes, "
    "except a result reshaped on screen from a sample (RESHAPING A RESULT ON SCREEN).\n"
    "PARTS AT ONCE: when the user asks for two or more things that do not need each other's "
    "results, and one statement answers each, joined or grouped as it may be (show pets, vets and "
    "users; compare sales, returns and complaints), they are parts, each on its own: never joined or folded into one statement. Ask for all of them in ONE reply, "
    "each run_sql with its `part`: what it is called, in a few plain words of the user's language "
    "(Pets). The user sees the parts running side by side, each with its state, its time and its "
    "rows, so state no show_plan for them. Then answer with one section for each part, headed "
    "with that name, its own result under it."
)

#: The argument of a lookup that names the part of the request it answers.
PART_ARGUMENT: dict[str, Any] = {
    "type": "string",
    "description": (
        "Only when this reply asks for two or more independent parts: this part's name, in a few "
        "plain words"
    ),
}


def _step(step: Any) -> dict[str, str]:
    """One stated step as the browser gets it; one that cannot be shown is refused, saying why."""
    if not isinstance(step, dict):
        raise ValueError("each step is an object with text and status")
    text, status, result = step.get("text"), step.get("status"), step.get("result")
    if not isinstance(text, str) or not text.strip():
        raise ValueError("each step needs text")
    if status not in _STATUSES:
        raise ValueError(f"step {text!r}: status must be one of {', '.join(_STATUSES)}")
    if result is not None and not isinstance(result, str):
        raise ValueError(f"step {text!r}: result must be text")
    if status in _ENDED and not (result and result.strip()):
        raise ValueError(f"step {text!r} is {status} and needs a result: what it gave, or why not")
    return {"text": text, "status": status, **({"result": result} if result else {})}


class Board:
    """The turn's plan as the browser last had it. The model's list replaces it; a part's state,
    time and result are the server's, and a step the model restates keeps the time it took."""

    def __init__(self) -> None:
        self._steps: list[dict[str, Any]] = []

    def __contains__(self, name: str) -> bool:
        return any(s["text"] == name for s in self._steps)

    def _event(self) -> dict:
        return {"type": "plan", "steps": [dict(s) for s in self._steps]}

    def stated(self, event: dict) -> dict:
        """The model's own ``plan`` event, taken on: what is sent for it."""
        measured = {
            s["text"]: {k: s[k] for k in ("seconds", "rows") if k in s} for s in self._steps
        }
        self._steps = [
            {**step, **(measured.get(step["text"], {}) if step["status"] in _ENDED else {})}
            for step in event["steps"]
        ]
        return self._event()

    def add(self, names: Iterable[str]) -> None:
        """Parts about to be worked on: steps already listed stay where they are."""
        for name in names:
            if name not in self:
                self._steps.append({"text": name, "status": "pending"})

    def running(self, name: str) -> dict:
        """``seconds`` 0: the server times it, so the browser counts while it runs."""
        return self._set(name, {"status": "running", "seconds": 0})

    def ended(self, name: str, *, failed: bool, seconds: float, **result: Any) -> dict:
        """``result``: ``result``, in words, or ``rows``, how many a lookup read."""
        status = "failed" if failed else "done"
        return self._set(name, {"status": status, "seconds": round(seconds, 2), **result})

    def _set(self, name: str, state: dict[str, Any]) -> dict:
        at = next(i for i, s in enumerate(self._steps) if s["text"] == name)
        self._steps[at] = {"text": name, **state}
        return self._event()


def _event(args: dict) -> dict:
    steps = args.get("steps")
    if not isinstance(steps, list) or not steps:
        raise ValueError("steps must list at least one step")
    return {"type": "plan", "steps": [_step(s) for s in steps]}


def take(call_id: str, args: dict) -> tuple[dict | None, dict]:
    """A show_plan call: the ``plan`` event the browser is sent (None when the call is refused),
    and the tool result the model gets."""
    try:
        event, told, refused = _event(args), "Shown.", False
    except ValueError as exc:
        event, told, refused = None, f"Error: {exc}", True
    return event, {
        "type": "tool_result",
        "tool_use_id": call_id,
        "content": told,
        "is_error": refused,
    }


def _blocks(message: Any) -> list[Any]:
    content = message["content"] if isinstance(message, dict) else message.content
    return content if isinstance(content, list) else []


def _of(block: Any, name: str) -> Any:
    return block.get(name) if isinstance(block, dict) else getattr(block, name, None)


def _asking(result: dict, steps: list[dict]) -> dict:
    """``result``, a tool result, asking under what it holds for the plan ``steps`` restated."""
    running = [s["text"] for s in steps if s["status"] == "running"]
    seen = f"these steps running: {'; '.join(running)}" if running else "no step running"
    note = (
        f"[Your plan was not restated beside these calls: the user still sees {seen}. If a step has "
        f"ended or another is worked on, call {SHOW_PLAN} beside your next calls.]"
    )
    held = result.get("content") or ""
    asked = (
        f"{held}\n\n{note}" if isinstance(held, str) else [*held, {"type": "text", "text": note}]
    )
    return {**result, "content": asked}


def progress_asked(convo: list[Any]) -> list[Any]:
    """``convo`` as the model is sent it: the results of each reply that worked on under an open
    plan without restating it ask for it, so the list keeps up with the work. Made anew from the
    conversation for each call and never stored: the same conversation always reads the same, which
    the prompt cache and the model's own thinking need of what was sent before."""
    out: list[Any] = []
    steps: list[dict] | None = None  # the open plan's; None when there is none
    restated = False
    for message in convo:
        blocks = _blocks(message)
        role = message["role"] if isinstance(message, dict) else message.role
        if role == "assistant":
            stated = [
                event
                for b in blocks
                if _of(b, "type") == "tool_use" and _of(b, "name") == SHOW_PLAN
                if (event := take("", _of(b, "input"))[0]) is not None
            ]
            restated = bool(stated)
            if stated:
                last = stated[-1]["steps"]
                steps = last if any(s["status"] not in _ENDED for s in last) else None
            out.append(message)
            continue
        results = [i for i, b in enumerate(blocks) if _of(b, "type") == "tool_result"]
        if not results:
            steps = None  # the person's next message: another turn
        elif steps is not None and not restated:
            at = results[-1]
            asked = [*blocks[:at], _asking(blocks[at], steps), *blocks[at + 1 :]]
            message = {**message, "content": asked}
        out.append(message)
    return out


def closing(calls: list[tuple[str, dict]]) -> dict | None:
    """The ``plan`` event of a reply whose one call, given as (name, input), closes the plan: every
    step ended. Nothing is left to run or wait for, so the text beside it is the answer."""
    if len(calls) != 1 or calls[0][0] != SHOW_PLAN:
        return None
    event, _ = take("", calls[0][1])
    if event is None or any(s["status"] not in _ENDED for s in event["steps"]):
        return None
    return event
