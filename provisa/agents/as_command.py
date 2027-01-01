# Copyright (c) 2026 Kenneth Stott
# Canary: 791862a5-0e1e-486e-9b61-f3d7a143af3c
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An agent is a command (REQ-2478): a type beside function, called wherever a function is.

Saving an agent is all the registering there is: :func:`command_of` reads its stored row as the
command the model is built with (``app_loaders.read_tracked_commands``), and from there every
surface takes it by the path a function takes, each ending in ``action_exec.invoke_command``:

* SQL (pgwire, Flight SQL, HTTP), on its own: ``pgwire.function_call.maybe_invoke_registered_function``;
  in a FROM of a larger statement: ``pgwire._pipeline._localize_inline_commands``;
* Cypher (Bolt, HTTP), on its own: ``action_exec.run_cypher_call``; in a larger statement:
  ``cypher_commands.put_command_rows``; SPARQL: ``cypher_commands.put_service_rows``;
* GraphQL: the field ``compiler.actions_schema`` builds, run by ``api.data.mutations``;
* REST: ``api.rest.generator``, ``api.jsonapi.generator``; gRPC: ``grpc.server``;
* MCP, Polly and another agent: ``api.mcp.command_tools``, by its own tool or ``call_command``.

``invoke_command`` admits the caller, records the call and hands it to
``executor.function_dispatch``, whose executor for this type is :func:`run`: one ask, answered by
the one chat engine (``api.mcp.chat.run_chat``), and the rows of the result asked for.

THE CHAIN. An agent may call another, by any of these ways. Each runs as the person who started
the first, who is asked for the entitlement to each (``action_exec.admit_command``); all are held
to the budget of the first (``polly_helpers.shared_budget``) and to its deadline, which the request
binds; and one that is at work already is refused, naming the circle. A failure names its agent.
"""

# Requirements: REQ-2478, REQ-2465

from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import Collection, Coroutine, Iterable, Iterator, Mapping
from contextvars import ContextVar
from dataclasses import replace
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from provisa.agents.contract import (
    QUESTION,
    RESULT,
    AgentContract,
    AgentResult,
    contract_of,
    setting_refusal,
    settings_of,
    value_refusal,
)

#: The type of command an agent is (``impl_kind``).
AGENT = "agent"

#: The type of a command's argument (``core.ir_types``) for each type a contract's value has.
_ARGUMENT_TYPES = {
    "text": "text",
    "choice": "text",
    "number": "double",
    "boolean": "boolean",
    "date": "date",
    "choices": "json",
    "domains": "json",
}

#: The agents at work in this call, the one that was started first.
_AT_WORK: ContextVar[tuple[str, ...]] = ContextVar("provisa_agents_at_work", default=())

#: The agent whose turn makes the call being served and the commands it names; None outside one.
_NAMING: ContextVar[tuple[str, frozenset[str]] | None] = ContextVar(
    "provisa_agent_naming", default=None
)


def is_agent(command: Mapping[str, Any]) -> bool:
    return command.get("impl_kind") == AGENT


# -- the command an agent is -----------------------------------------------------------------------


def _described(agent: Mapping[str, Any], contract: AgentContract) -> str:
    """Its purpose, and the names a call may ask for as its result."""
    results = ", ".join(f"{r.name} ({r.type})" for r in contract.returned())
    said = (agent["purpose"] or f"The agent {agent['name']}.").strip()
    return f"{said} {RESULT}: which of its results the call returns, the first unless named: {results}."


def deterministic(agent: Mapping[str, Any], commands: Mapping[str, Mapping[str, Any]]) -> bool:
    """Whether the stored ``agent`` gives the same answer for the same ask over the same data
    (REQ-2479): its plan is fixed, every command it calls is declared deterministic among
    ``commands`` (the registered commands by name), and every query declares the order of its
    rows. It is never declared: it follows from the steps."""
    from pydantic import TypeAdapter

    from provisa.agents.plan import CommandStep, PlanStep, QueryStep, is_fixed
    from provisa.core.command_hints import declared

    steps = TypeAdapter(list[PlanStep]).validate_python(agent["plan"])
    if not is_fixed(steps):
        return False
    for step in steps:
        if isinstance(step, CommandStep):
            command = commands.get(step.command)
            if command is None or declared(command)["deterministic"] is not True:
                return False
        if isinstance(step, QueryStep) and not _query_deterministic(step.sql, commands):
            return False
    return True


def _query_deterministic(sql: str, commands: Mapping[str, Mapping[str, Any]]) -> bool:
    """Whether ``sql`` gives the same rows in the same order over the same data: it declares their
    order, reads no clock and draws nothing at random, and calls only functions and commands
    declared deterministic (a call Provisa does not know, it cannot say of)."""
    import sqlglot
    from sqlglot import exp

    from provisa.agents.plan import DIALECT
    from provisa.core.command_hints import declared

    varies = (
        exp.Rand,
        exp.Uuid,
        exp.CurrentTimestamp,
        exp.CurrentDate,
        exp.CurrentTime,
        exp.CurrentDatetime,
        exp.Localtimestamp,
    )
    tree = sqlglot.parse_one(sql, read=DIALECT)
    if tree.args.get("order") is None or tree.find(*varies) is not None:
        return False
    for call in tree.find_all(exp.Anonymous):
        command = commands.get(call.name)
        if command is None or declared(command)["deterministic"] is not True:
            return False
    return True


def command_of(
    agent: Mapping[str, Any], commands: Mapping[str, Mapping[str, Any]]
) -> dict[str, Any]:
    """The stored agent as a registered command reads: its typed ask as the arguments, those a call
    may leave out after those it may not, and last the name of the result wanted. It declares no
    columns: the result asked for has them. A setting left out is the caller's own value.
    ``commands``, the registered commands by name, say whether its plan is deterministic
    (:func:`deterministic`)."""
    from provisa.core.command_hints import CommandHints
    from provisa.core.models import Function, FunctionArgument

    contract = contract_of(agent)
    asked = [
        FunctionArgument(name=v.name, type=_ARGUMENT_TYPES[v.type])
        for v in contract.ask
        if v.required and v.default is None
    ]
    optional = [
        FunctionArgument(name=v.name, type=_ARGUMENT_TYPES[v.type], default=v.default)
        for v in contract.ask
        if not v.required or v.default is not None
    ]
    own = [
        FunctionArgument(name=s.name, type=_ARGUMENT_TYPES[s.type], default=None)
        for s in settings_of(agent)
        if s.setter == "person"
    ]
    wanted = FunctionArgument(name=RESULT, type="text", default=contract.returned()[0].name)
    function = Function(
        name=agent["name"],
        source_id="",
        function_name=agent["name"],
        returns="",
        arguments=[FunctionArgument(name=QUESTION, type="text"), *asked, *optional, *own, wanted],
        visible_to=list(agent["roles"]),
        domain_id=agent["domain_id"],
        description=_described(agent, contract),
        hints=CommandHints.model_validate(
            {**agent["hints"], "deterministic": deterministic(agent, commands)}
        ),
        kind="query",  # called as a command it changes nothing: nobody is there to confirm
    )
    return {
        **function.model_dump(),
        "arguments": [a.stored() for a in function.arguments],
        "impl_kind": AGENT,
        # What an entitlement to it is read from. Its own list of roles: the build widens
        # visible_to to the roles that inherit.
        AGENT: {k: agent[k] for k in ("name", "domain_id")} | {"roles": tuple(agent["roles"])},
    }


def withheld(state: Any, role_id: str, command: Mapping[str, Any]) -> bool:
    """Whether ``command`` is an agent the bound person, acting as ``role_id``, is not entitled to.
    Work no person is doing (a schedule, a view's refresh) is entitled to none."""
    if not is_agent(command):
        return False
    from provisa.entitlements.runtime import bound_request, reaches_agent

    return bound_request() is None or not reaches_agent(state, role_id, command[AGENT])


# -- what an agent's turn may call -----------------------------------------------------------------


@contextlib.contextmanager
def naming(agent: str, commands: Iterable[str]) -> Iterator[None]:
    """The block is a call ``agent``'s turn makes: of a deployment's commands and agents it reaches
    only the ``commands`` the agent names (REQ-2478)."""
    token = _NAMING.set((agent, frozenset(commands)))
    try:
        yield
    finally:
        _NAMING.reset(token)


@contextlib.contextmanager
def as_itself() -> Iterator[None]:
    """The block runs a command that was admitted: what it calls in turn is its own doing, not the
    turn's that called it."""
    token = _NAMING.set(None)
    try:
        yield
    finally:
        _NAMING.reset(token)


def not_named(agent: str, commands: Collection[str], command: dict) -> str | None:
    """Why ``agent``'s turn may not call ``command`` when it names ``commands``, or None when it
    may. A command Provisa ships is held to the same rule (an agent names it like any other); the
    catalog reads the turn's own tools make run as the turn's own (``chat._turns_own_tool``)."""
    name = command["name"]
    if name in commands:
        return None
    return f"the agent {agent!r} calls only the commands it names, and it does not name {name!r}"


def refuse_unnamed(command: dict) -> None:
    """Refuse ``command`` by name where the call is one an agent's turn makes and the agent does not
    name it (:func:`naming`)."""
    at = _NAMING.get()
    if at is None:
        return
    why = not_named(*at, command)
    if why is not None:
        from provisa.api.errors import ApiError

        raise ApiError(
            403,
            "agents.command_not_named",
            f"Refused: {why}",
            agent=at[0],
            name=command["name"],
        )


# -- one call --------------------------------------------------------------------------------------


def _refused(name: str, reason: str) -> Exception:
    from provisa.api.errors import ApiError

    return ApiError(
        400, "agents.call_refused", f"The agent {name!r}: {reason}", name=name, reason=reason
    )


def _failed(name: str, reason: str) -> Exception:
    from provisa.api.errors import ApiError

    return ApiError(
        502,
        "agents.call_failed",
        f"The agent {name!r} gave no answer: {reason}",
        name=name,
        reason=reason,
    )


def _as_declared(type_: str, value: Any) -> Any:
    """A value as SQL and Cypher pass it, in the form a contract's value of ``type_`` has: a date
    as its text, an exact number as a number, and a list from its JSON text."""
    if isinstance(value, date) and not isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if type_ in ("choices", "domains") and isinstance(value, str):
        with contextlib.suppress(json.JSONDecodeError):  # refused below, saying what it takes
            return json.loads(value)
    return value


def asked_of(
    contract: AgentContract, name: str, given: Mapping[str, Any], domains: Iterable[str]
) -> dict[str, Any]:
    """The values of the contract's ask that ``given`` carries, each checked against it."""
    asked: dict[str, Any] = {}
    for declared in contract.ask:
        value = _as_declared(declared.type, given.get(declared.name))
        if value is None:
            if declared.required:
                raise _refused(name, f"it needs a value for {declared.name!r}")
            continue
        refusal = value_refusal(declared.type, value, declared.options, domains)
        if refusal is not None:
            raise _refused(name, f"{declared.name!r} {refusal}")
        asked[declared.name] = value
    return asked


def _wanted(contract: AgentContract, name: str, given: Mapping[str, Any]) -> AgentResult:
    returned = contract.returned()
    asked = given.get(RESULT)
    if asked is None:
        return returned[0]
    for result in returned:
        if result.name == asked:
            return result
    names = ", ".join(r.name for r in returned)
    raise _refused(name, f"it has no result {asked!r}: its results are {names}")


def _message(question: str, asked: Mapping[str, Any]) -> str:
    if not asked:
        return question
    values = json.dumps(asked, ensure_ascii=False)
    return f"{question}\n\nThe values given with it: {values}"


def _rows(result: AgentResult, value: Any) -> list[dict[str, Any]]:
    """A result as rows: rows as they are, an estimate, a text or an image one row each."""
    if result.type == "text":
        return [{"text": value}]
    return [value] if result.type == "image" else list(value)


async def run(fn: Mapping[str, Any], args: Mapping[str, Any], state: Any, role_id: Any) -> list:
    """Ask the agent the command ``fn`` is once, as the bound person acting as ``role_id``, and
    return the rows of the result ``args`` names. Whatever keeps it from answering is an error
    naming it, never fewer rows."""
    from provisa.agents.chat_page import CalledTurn
    from provisa.api.admin.agents_admin import agent_at_mcp_address
    from provisa.api.data_change_commands import caller_request
    from provisa.api.mcp import standing_approval
    from provisa.api.mcp.chat import run_chat
    from provisa.api.mcp.polly_helpers import shared_budget
    from provisa.security import selected_domains

    name = fn["name"]
    at_work = _AT_WORK.get()
    if name in at_work:
        raise _refused(name, f"it would use itself: {' -> '.join((*at_work, name))}")
    request = await caller_request(state, role_id)
    served = await agent_at_mcp_address(request, name)
    contract, settings = contract_of(served.agent), settings_of(served.agent)
    result = _wanted(contract, name, args)
    question = args.get(QUESTION)
    if not isinstance(question, str) or not question.strip():
        raise _refused(name, f"it needs a {QUESTION!r}")
    asked = asked_of(contract, name, args, served.domains)
    own = {}
    for setting in settings:
        value = _as_declared(setting.type, args.get(setting.name))
        if setting.setter != "person" or value is None:
            continue
        refusal = setting_refusal(settings, setting.name, value, served.domains)
        if refusal is not None:
            raise _refused(name, f"{setting.name!r} {refusal}")
        own[setting.name] = value
    served = replace(served, settings={**served.settings, **own})
    # REQ-2253: called by an AI-assisted turn, it stays within the domains that turn works in.
    scope = selected_domains.narrowed(served.scope())
    assert scope is not None  # an agent's domains are named

    turn = run_chat(
        state,
        role_id,
        [{"role": "user", "content": _message(question, asked)}],
        # Called as a command, no HTTP request is behind the turn and no person is there: no
        # admin route is open to it (polly_person.person_of), as for any caller with none.
        request=None,
        domains=sorted(scope),
        agent=CalledTurn(served, asked={QUESTION: question, **asked}),
        budget=shared_budget(),
    )
    token = _AT_WORK.set((*at_work, name))
    try:
        said, version = await _within_the_start(name, _answer(name, turn))
    finally:
        _AT_WORK.reset(token)
    if standing_approval.in_unattended_run():
        # REQ-2471: a statement may take its rows from this answer, and no step of the run is left
        # before it is made: what the run is held to is read again before they are given to it.
        await standing_approval.still_acts(state)
    if not contract.results:
        if not said:
            raise _failed(name, "it said nothing")
        return _rows(result, said)
    if version is None:
        raise _failed(name, said or "it returned none of its results")
    return _rows(result, version["results"][result.name]["value"])


async def _within_the_start[T](name: str, answer: Coroutine[Any, Any, T]) -> T:
    """``answer``, ended when the deadline bound now passes: the start's, or what is left of it in
    a call of the chain (REQ-2478). Its turn is closed then, which stops the tool calls it has at
    work (``polly_lookups``). Work no request times runs as long as it takes."""
    from provisa.core import request_deadline

    dl = request_deadline.current()
    if dl is None:
        return await answer
    timer: asyncio.Timeout | None = None  # set as the timer is entered
    try:
        async with request_deadline.timing_out(dl) as timer:
            return await answer
    except TimeoutError:
        if timer is None or not timer.expired():
            raise  # a timeout of its own, not the start's
        raise _failed(name, str(dl.expired_error())) from None


async def _answer(name: str, turn: Any) -> tuple[str, dict[str, Any] | None]:
    """What the turn said in words, and the last version of its results it gave. Read to its end,
    which is where what it used is counted."""
    from provisa.core.command_hints import used_model

    said: list[str] = []
    version = None
    failure = None
    async with contextlib.aclosing(turn) as events:
        async for event in events:
            kind = event["type"]
            if kind == "error" or (kind == "text" and event.get("unanswered")):
                failure = (event["error"] if kind == "error" else event["text"]).strip()
            elif kind == "text":
                said.append(event["text"])
            elif kind == "results":
                version = event["version"]
            elif kind == "usage":  # REQ-2478: the usual cost of it is read from its calls
                billed = event["provider_cost_usd"]
                used_model(event["cost_usd"] if billed is None else billed)
    if failure is not None and version is None:
        raise _failed(name, failure)
    return "".join(said).strip(), version
