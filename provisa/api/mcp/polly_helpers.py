# Copyright (c) 2026 Kenneth Stott
# Canary: 3e8d51f6-0b7a-4c29-9f64-a2c7d10e5b98
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Polly works on independent parts of a request at once (REQ-2470), and the plan shows it: each
part running with its name, then its time and result.

A part one statement answers is a lookup that carries the part's name (``part`` of run_sql): the
lookups of one reply already run together (``polly_lookups``). A part that takes several lookups,
each needing the last, may go to a HELPER, through one tool, ``run_helpers``: a conversation of its
own with the same model, which holds that part's task alone and hands back a short result with the
queries behind it. That is worth its extra model calls only where a part is itself several rounds
of work. Measured on the default demo (2026-12-24, Claude Opus 4.8): for parts of one statement each,
helpers took 1.3 to 2 times as long as named lookups. For three investigations they cost about half
as much again; told which to use, the times overlapped (43 to 57 s against 42 to 75 s, seven runs
each), and left to choose, Polly took 62 to 68 s with helpers and 74 to 92 s without (four each).

A helper acts as the same person, role and domains. It has only the tools that read
(:func:`helper_tools`), and a call of any other is refused as it is made (:func:`only`), whatever
the model names; it starts no helper. What it spends is held to the turn's own limit with the rest
of the turn (:class:`Spent`) and is counted in the turn's usage. ``AT_ONCE`` work at a time, each
on a thread and loop of its own (REQ-1882) and each running one lookup at a time, so that a turn
holds no more connections with helpers than without; each has ``ROUNDS`` replies of the model.
Stopping the answer stops them all.
"""

# Requirements: REQ-2470, REQ-2455, REQ-1882, REQ-1174

from __future__ import annotations

import asyncio
import contextlib
import json
import threading
import time
from collections.abc import AsyncGenerator, Callable, Collection, Iterator
from contextvars import ContextVar
from dataclasses import dataclass, field
from itertools import groupby
from typing import Any

from provisa.api.mcp import polly_lookups, polly_plan
from provisa.api.mcp.polly_usage import Usage

RUN_HELPERS = "run_helpers"

#: How many helpers of one turn work at the same time; a request's further parts wait their turn.
AT_ONCE = polly_lookups.AT_ONCE
#: How many replies of the model one helper takes; its last calls no tool.
ROUNDS = 6
#: How many parts one call may give out.
MOST_PARTS = 8

_RESULT_SHOWN = 200  # characters of a helper's first line the plan shows

SPEC: dict[str, Any] = {
    "name": RUN_HELPERS,
    "description": (
        "Give two or more independent parts of a request to helpers, which work on them at the "
        "same time: each is a separate conversation that can only read, sees nothing but the task "
        "you write for it, and returns a short result with the queries behind it. Only for parts "
        "that each take several statements, a later one built on what an earlier one returned. A "
        "part one statement answers, joined or grouped as it may be, is a run_sql with its "
        "`part`, which is quicker. The user sees each part running."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "parts": {
                "type": "array",
                "minItems": 2,
                "maxItems": MOST_PARTS,
                "items": {
                    "type": "object",
                    "properties": {
                        "part": {
                            "type": "string",
                            "description": "The part's name, in a few plain words; a plan step's "
                            "own words when it is one",
                        },
                        "task": {
                            "type": "string",
                            "description": "All the helper needs: what to find out, the tables "
                            "and names you already know, and what to return",
                        },
                    },
                    "required": ["part", "task"],
                },
            }
        },
        "required": ["parts"],
    },
}

SYSTEM_SECTION = (
    "HELPERS: when two or more independent parts are investigations, each taking several "
    "statements, a later one built on what an earlier one returned (why did one "
    "store's sales fall: find the store, then the products that fell there, then what changed for "
    "them), give them "
    "all to run_helpers, in one call, as soon as you see it; do not work through them yourself in "
    "turn. A helper finds everything out anew, so for parts one statement answers it is slower: "
    "those are PARTS AT ONCE. Nothing that changes something, asks the user or moves the page "
    "goes to a helper: that you do yourself, in order. Answer from what the helpers "
    "return, one section for each part headed with its name, and say of a part that failed that "
    "it did and why. The user "
    "has seen one line of each part at most, never what a helper returned: state every finding, "
    "with its names and figures, in your answer. Do not run their queries again."
)

#: The first words of a reply that says the task could not be done.
_COULD_NOT = "FAILED:"

HELPER_PROMPT = (
    "You are a helper of Polly, the assistant of Provisa, a governed query layer over the "
    "organization's data. Polly gave you one part of a larger request; others work on the rest. Do "
    "this part and nothing else. You can only read, and there is nobody to ask: where the task "
    "leaves something open, take the plainest reading and say which you took.\n\n"
    "Find tables with search_catalog, see their columns with describe_table and read rows with "
    "run_sql, using schema, table and column names exactly as those tools give them; there is no "
    "information_schema. Ask for lookups that do not need each other in one reply. State only what "
    "the tools returned. Never let a row limit cut a tie or a count: read them all, or count.\n\n"
    "Your reply goes to Polly. Its first line is the finding in one plain sentence, without "
    "markup; under it the figures it rests on, briefly, a table where there are rows to show. No "
    f"preamble, no offers. If the task cannot be done, reply with one line: {_COULD_NOT} and why."
)


def helper_tools(tools: list[dict], browser: Collection[str]) -> list[dict]:
    """Of the ``tools`` this person's turn offers, those a helper has: the ones that only read.
    ``browser``: the tools the person's browser runs, none of which is a helper's."""
    return [t for t in tools if polly_lookups.ONLY_READS[t["name"]] and t["name"] not in browser]


def only(offered: Collection[str], execute: polly_lookups.Execute) -> polly_lookups.Execute:
    """``execute`` for a helper: a tool it was not given is refused, whatever the model named."""

    async def _execute(
        call: dict, within: contextlib.AbstractContextManager[Any]
    ) -> polly_lookups.Outcome:
        if call["name"] in offered:
            return await execute(call, within)
        said = f"Error: a helper has no tool {call['name']!r}: it only reads. Leave that to Polly."
        return polly_lookups.Outcome(said, True, None)

    return _execute


class Spent:
    """What the helpers of a turn have used, counted with what the turn itself had when they
    began, so that all of it is held to the turn's one per-call limit (REQ-1174)."""

    def __init__(self, guard: Any, before: Usage) -> None:
        self._guard = guard
        self._before = before
        self._lock = threading.Lock()
        self._used: dict[int, Usage] = {}
        self._billed: dict[int, float | None] = {}
        self._called = 0

    def total(self) -> Usage:
        """What the helpers used, those that failed or were stopped too."""
        with self._lock:
            return sum(self._used.values(), Usage())

    def billed(self) -> float | None:
        """What the provider said it billed for them, where it says."""
        with self._lock:
            said = [b for b in self._billed.values() if b is not None]
        return sum(said) if said else None

    def bill(self, helper: int, billed: float | None) -> None:
        with self._lock:
            self._billed[helper] = billed

    def budget(self, helper: int) -> "_HelperBudget":
        return _HelperBudget(self, helper)

    def shared(self, execute: polly_lookups.Execute) -> polly_lookups.Execute:
        """``execute``, an agent it calls (REQ-2478) held to this budget (:func:`shared_budget`)."""

        async def _execute(
            call: dict, within: contextlib.AbstractContextManager[Any]
        ) -> polly_lookups.Outcome:
            token = _SHARED.set(self)
            try:
                return await execute(call, within)
            finally:
                _SHARED.reset(token)

        return _execute

    def called(self) -> "_HelperBudget":
        """The budget of an agent one of the turn's calls called. Numbered apart from the helpers,
        which count up from 0."""
        with self._lock:
            self._called -= 1
            return self.budget(self._called)

    def over_cap(self, helper: int, usage: Usage, model: str) -> str | None:
        with self._lock:
            self._used[helper] = usage
            # Summed as it is counted: of two that end a call together, one passes the limit first.
            now = sum(self._used.values(), self._before)
        return self._guard.over_cap(now, model)


#: The budget of the turn whose tool call is running; None outside one.
_SHARED: ContextVar[Spent | None] = ContextVar("provisa_shared_llm_budget", default=None)


def shared_budget() -> "_HelperBudget | _StatementCall | None":
    """What an agent called now is held to: the budget of the turn that calls it, so that the
    limits of the start hold for the whole chain, or else that of the statement or document that
    calls it, which all of its calls share (REQ-2478). None where neither does: the call is the
    start."""
    spent = _SHARED.get()
    if spent is not None:
        return spent.called()
    statement = _STATEMENT.get()
    return None if statement is None else statement.called()


class _Statement:
    """The one budget every agent one SQL statement or GraphQL document calls is held to
    (REQ-2478): each call is admitted, its role's per-call cap counts what all of them have used,
    and each is debited with its own use."""

    def __init__(self, state: Any, role_id: str) -> None:
        self._state = state
        self._role_id = role_id
        self._lock = threading.Lock()
        self._guard: Any = None
        self._used: dict[int, Usage] = {}
        self._calls = 0

    def called(self) -> "_StatementCall":
        from provisa.security import llm_budget

        with self._lock:
            if self._guard is None:
                self._guard = llm_budget.guard(self._state, self._role_id, self._state.model_db)
            self._calls += 1
            return _StatementCall(self, self._guard, self._calls)

    def over_cap(self, call: int, usage: Usage, model: str) -> str | None:
        with self._lock:
            self._used[call] = usage
            now = sum(self._used.values(), Usage())
        return self._guard.over_cap(now, model)


class _StatementCall:
    """The budget of one agent a statement or document calls: the statement's."""

    #: Whether the turn held to it debits what it used: nobody else does.
    debits_itself = True

    def __init__(self, statement: _Statement, guard: Any, call: int) -> None:
        self._statement = statement
        self._guard = guard
        self._call = call

    async def admit(self, model: str) -> None:
        await self._guard.admit(model)

    def over_cap(self, usage: Usage, model: str) -> str | None:
        return self._statement.over_cap(self._call, usage, model)

    async def debit(self, usage: Usage, model: str) -> None:
        await self._guard.debit(usage, model)


#: The statement or document being run; None outside one.
_STATEMENT: ContextVar[_Statement | None] = ContextVar("provisa_statement_llm_budget", default=None)


@contextlib.contextmanager
def one_budget(state: Any, role_id: str) -> Iterator[None]:
    """The block runs one SQL statement or GraphQL document as ``role_id``: every agent it calls
    shares one budget (REQ-2478). Where it runs inside a turn's call or another statement, their
    budget holds it already."""
    if _SHARED.get() is not None or _STATEMENT.get() is not None:
        yield
        return
    token = _STATEMENT.set(_Statement(state, role_id))
    try:
        yield
    finally:
        _STATEMENT.reset(token)


class _HelperBudget:
    """The budget one helper's conversation is held to: the turn's."""

    #: Whether the turn held to it debits what it used: the turn it works in counts it.
    debits_itself = False

    def __init__(self, spent: Spent, helper: int) -> None:
        self._spent = spent
        self._helper = helper

    async def admit(self, model: str) -> None:
        """Nothing to do: the turn it works in was admitted, for the same model."""

    def over_cap(self, usage: Usage, model: str) -> str | None:
        return self._spent.over_cap(self._helper, usage, model)


#: A helper's conversation: its task and the budget it is held to, giving the chat's events.
Converse = Callable[[str, _HelperBudget], AsyncGenerator[dict]]


@dataclass
class _Reply:
    """What a helper came to."""

    text: str = ""
    failure: str | None = None
    queries: list[str] = field(default_factory=list)


class _Helper(polly_lookups.OnOwnThread):
    """One part at work: its conversation on a thread of its own, its tools' events handed to the
    turn's loop as they come."""

    def __init__(
        self,
        number: int,
        task: str,
        converse: Converse,
        spent: Spent,
        events: "asyncio.Queue[dict | int]",
    ) -> None:
        self._number = number
        self._task_text = task
        self._converse = converse
        self._spent = spent
        self._events = events
        self._turn = asyncio.get_running_loop()
        self.began = time.monotonic()
        super().__init__(self._work_through, name="polly-helper")
        # Its number, after all it showed, says it ended.
        self.ended.add_done_callback(lambda _: events.put_nowait(number))

    def _show(self, event: dict) -> None:
        with self._lock:
            if not self._stopped:  # the turn's loop may be gone once it is
                self._turn.call_soon_threadsafe(self._events.put_nowait, event)

    async def _work_through(self) -> tuple[_Reply, float]:
        reply = _Reply()
        asked: dict[str, dict] = {}
        try:
            conversation = self._converse(self._task_text, self._spent.budget(self._number))
            async with contextlib.aclosing(conversation) as events:
                async for event in events:
                    self._take(event, reply, asked)
        except Exception as exc:  # noqa: BLE001 - a helper that fails fails its own part, by name
            reply.failure = str(exc) or type(exc).__name__
        return reply, time.monotonic() - self.began

    def _take(self, event: dict, reply: _Reply, asked: dict[str, dict]) -> None:
        kind = event["type"]
        if kind == "error":
            reply.failure = event["error"]
        elif kind == "text":
            if event.get("unanswered"):
                reply.failure = event["text"].strip()
            else:
                reply.text += event["text"]
        elif kind == "usage":
            self._spent.bill(self._number, event["provider_cost_usd"])
        elif kind == "artifact":
            self._show(event)
        elif kind in ("tool_use", "tool_result"):
            # Two helpers' calls may carry one id: a vendor numbers each conversation's its own way.
            if "id" in event:
                if kind == "tool_use":
                    asked[event["id"]] = event["input"]
                elif not event["is_error"] and "sql" in asked[event["id"]]:
                    reply.queries.append(asked[event["id"]]["sql"])
                event = {**event, "id": f"helper-{self._number}:{event['id']}"}
            self._show(event)


def _parts(args: dict) -> list[tuple[str, str]]:
    """The (part, task) pairs a call gives out; one that cannot be worked on is refused, saying
    why."""
    given = args.get("parts")
    if not isinstance(given, list) or not 2 <= len(given) <= MOST_PARTS:
        raise ValueError(
            f"parts lists 2 to {MOST_PARTS} independent parts; do one line of work yourself"
        )
    parts: list[tuple[str, str]] = []
    for item in given:
        pair = (item.get("part"), item.get("task")) if isinstance(item, dict) else (None, None)
        if not all(isinstance(text, str) and text.strip() for text in pair):
            raise ValueError("each part needs its name (part) and its task")
        parts.append((str(pair[0]).strip(), str(pair[1])))
    if len({name for name, _ in parts}) != len(parts):
        raise ValueError("each part needs a name of its own")
    return parts


def _finding(text: str) -> str:
    """A helper's first line, as the plan shows it."""
    line = next(line for line in text.splitlines() if line.strip()).strip(" #*")
    return line if len(line) <= _RESULT_SHOWN else f"{line[: _RESULT_SHOWN - 1]}…"


def _failure(reply: _Reply) -> str | None:
    if reply.failure is not None:
        return reply.failure
    said = reply.text.strip()
    if not said:
        return "it returned nothing"
    return said.removeprefix(_COULD_NOT).strip() if said.startswith(_COULD_NOT) else None


async def _help(
    parts: list[tuple[str, str]],
    converse: Converse,
    spent: Spent,
    board: polly_plan.Board,
    told: list[dict],
) -> AsyncGenerator[dict]:
    """``parts`` worked on at the same time, each part's outcome added to ``told`` in the order
    given. Closing this, or cancelling who reads it, stops those at work and starts no other."""
    board.add(name for name, _ in parts)
    waiting = list(enumerate(parts))
    working: dict[int, _Helper] = {}
    outcomes: dict[int, dict] = {}
    events: asyncio.Queue[dict | int] = asyncio.Queue()
    try:
        while waiting or working:
            while waiting and len(working) < AT_ONCE:
                number, (name, task) = waiting.pop(0)
                working[number] = _Helper(number, task, converse, spent, events)
                yield board.running(name)
            shown = await events.get()
            if isinstance(shown, dict):
                yield shown
                continue
            number = shown
            reply, seconds = working.pop(number).ended.result()
            name, why = parts[number][0], _failure(reply)
            outcomes[number] = (
                {"part": name, "result": reply.text.strip(), "queries": reply.queries}
                if why is None
                else {"part": name, "failed": why}
            )
            yield board.ended(
                name,
                failed=why is not None,
                seconds=seconds,
                result=_finding(reply.text) if why is None else why,
            )
    finally:
        for helper in working.values():
            helper.stop()
    told.extend(outcomes[number] for number in sorted(outcomes))


class _PartLookups:
    """The lookups of one reply that each answer a named part, as the plan shows them. A part more
    than one lookup answers ends with its last."""

    def __init__(
        self, calls: list[dict], execute: polly_lookups.Execute, board: polly_plan.Board
    ) -> None:
        named = {c["id"]: c["input"]["part"].strip() for c in calls if self._names(c)}
        # One name alone is no part beside another, unless the plan already lists it.
        parts = set(named.values())
        self._part = (
            named if len(parts) > 1 else {i: name for i, name in named.items() if name in board}
        )
        self._execute = execute
        self._board = board
        self._left = {p: [i for i, n in self._part.items() if n == p] for p in parts}
        self._took: dict[str, tuple[float, polly_lookups.Outcome]] = {}
        self._began: dict[str, float] = {}

    @staticmethod
    def _names(call: dict) -> bool:
        part = call["input"].get("part")
        return call["name"] == "run_sql" and isinstance(part, str) and bool(part.strip())

    async def execute(
        self, call: dict, within: contextlib.AbstractContextManager[Any]
    ) -> polly_lookups.Outcome:
        began = time.monotonic()
        outcome = await self._execute(call, within)
        self._took[call["id"]] = time.monotonic() - began, outcome
        return outcome

    def begin(self) -> None:
        self._board.add(self._part.values())

    def shown(self, event: dict) -> dict | None:
        """The ``plan`` event that follows ``event``, a lookup's start or end; None for one that
        changes no part."""
        name = self._part.get(event.get("id", ""))
        if name is None:
            return None
        if event["type"] == "tool_use":
            if name in self._began:
                return None
            self._began[name] = time.monotonic()
            return self._board.running(name)
        if event["type"] != "tool_result":
            return None
        self._left[name].remove(event["id"])
        if self._left[name]:
            return None
        ids = [i for i, n in self._part.items() if n == name]
        ends = [self._took[i][1] for i in ids]
        seconds = self._took[ids[0]][0] if len(ids) == 1 else time.monotonic() - self._began[name]
        wrong = next((e.content for e in ends if e.is_error), None)
        if wrong is not None:
            return self._board.ended(name, failed=True, seconds=seconds, result=wrong)
        rows = sum(json.loads(e.content)["total_rows"] for e in ends)
        return self._board.ended(name, failed=False, seconds=seconds, rows=rows)


async def run(
    calls: list[dict],
    execute: polly_lookups.Execute,
    results: list[dict],
    *,
    board: polly_plan.Board,
    converse: Converse | None,
    spent: Spent,
) -> AsyncGenerator[dict]:
    """Run the server's calls of one reply of Polly's, yielding the browser's events and adding
    each call's ``tool_result`` to ``results``. A plan is taken first, since it states the work
    beside it, and is no tool of the strip; the rest go in the order asked. ``converse`` is None in
    a helper, which states no plan and starts no helper: it has lookups alone."""
    execute = spent.shared(execute)
    if converse is None:
        lookups = polly_lookups.run(calls, execute, results, at_once=1)
        async with contextlib.aclosing(lookups) as events:
            async for event in events:
                yield event
        return
    for call in [c for c in calls if c["name"] == polly_plan.SHOW_PLAN]:
        plan, told = polly_plan.take(call["id"], call["input"])
        if plan is not None:
            yield board.stated(plan)
        results.append(told)
    rest = [c for c in calls if c["name"] != polly_plan.SHOW_PLAN]
    for helping, group in groupby(rest, key=lambda c: c["name"] == RUN_HELPERS):
        asked = list(group)
        if not helping:
            parts = _PartLookups(asked, execute, board)
            parts.begin()
            lookups = polly_lookups.run(asked, parts.execute, results)
            async with contextlib.aclosing(lookups) as events:
                async for event in events:
                    yield event
                    if (plan := parts.shown(event)) is not None:
                        yield plan
            continue
        for call in asked:
            outcomes: list[dict] = []
            try:
                given = _parts(call["input"])
            except ValueError as exc:
                results.append(_result(call, f"Error: {exc}", refused=True))
                continue
            async with contextlib.aclosing(
                _help(given, converse, spent, board, outcomes)
            ) as events:
                async for event in events:
                    yield event
            results.append(_result(call, json.dumps(outcomes, ensure_ascii=False)))


def _result(call: dict, content: str, *, refused: bool = False) -> dict:
    return {
        "type": "tool_result",
        "tool_use_id": call["id"],
        "content": content,
        "is_error": refused,
    }
