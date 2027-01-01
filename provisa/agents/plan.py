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

A new agent starts as that one step. A FIXED PLAN is a list of steps no model decides, each done by
a governed query, a command or a text written once with its figures named:

* a query step runs its statement, its ``$1``, ``$2``... bound to its ``params``;
* a command step calls a command of the agent with its ``arguments``;
* a text step writes a result of the contract, its figures named as a model names them
  (``{{sales[region=north].total}}``), and ``${region}`` standing for a value of the ask.

Each value a step is given is written as it is, or is taken from the ask (``{"ask": "region"}``),
the settings (``{"setting": "depth"}``) or a step before it (``{"step": "sales", "column":
"total"}``, its first row unless ``row`` says another). A step may name only steps before it, so the
plan is the graph of what depends on what and no circle can be written. Each step that ``gives`` a
result is where that result of the contract is taken from.

A plan that mixes model steps with others is refused until its model steps run (REQ-2479's model
steps are a job of their own). This module imports nothing of Provisa but the contract:
``core.models`` imports it.
"""

# Requirements: REQ-2465, REQ-2479

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from typing import Annotated, Any, Literal

import sqlglot
from pydantic import BaseModel, ConfigDict, Field, model_serializer, model_validator
from sqlglot import exp
from sqlglot.errors import ParseError

from provisa.agents.contract import QUESTION, AgentContract, AgentSetting


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class FromAsk(_Strict):
    """A value of the ask, by its name."""

    ask: str = Field(min_length=1)


class FromSetting(_Strict):
    """A setting of the agent, by its name."""

    setting: str = Field(min_length=1)


class FromStep(_Strict):
    """A value an earlier step returned: its column, of its first row unless another is named."""

    step: str = Field(min_length=1)
    column: str = Field(min_length=1)
    row: int = Field(default=0, ge=0)


#: What a step is given: a value written as it is, or one taken from the ask, a setting or a step.
Given = FromAsk | FromSetting | FromStep | str | int | float | bool | None


class ModelStep(_Strict):
    """A step the model does: today only the one step of an agent that reasons.

    It may name its ``provider`` (one the organization has set up) and that provider's ``model``;
    with neither, it is done by the organization's model. A model is one of a provider's, so they
    are named together. A step that names none is written without them."""

    name: str
    does: Literal["model"]
    provider: str | None = Field(default=None, min_length=1)
    model: str | None = Field(default=None, min_length=1)

    @model_validator(mode="after")
    def _named_together(self) -> ModelStep:
        if (self.provider is None) != (self.model is None):
            raise ValueError(
                f"the step {self.name!r} names a provider and a model together, or neither"
            )
        return self

    @model_serializer
    def _as_written(self) -> dict[str, str]:
        step = {"name": self.name, "does": self.does}
        if self.provider is not None and self.model is not None:
            step |= {"provider": self.provider, "model": self.model}
        return step


class QueryStep(_Strict):
    """A governed query, run as the caller, its ``$N`` bound to ``params`` in order."""

    name: str
    does: Literal["query"]
    sql: str = Field(min_length=1)
    params: list[Given] = Field(default_factory=list)
    #: The rows it returns at most, and from which, as the run it was fixed from asked for them;
    #: None for as many as a call returns (``mcp.max_rows``).
    limit: Given = None
    offset: Given = None
    #: The result of the contract it gives; None for a step another one reads.
    gives: str | None = None


class CommandStep(_Strict):
    """A command of the agent, called as the caller."""

    name: str
    does: Literal["command"]
    command: str = Field(min_length=1)
    arguments: dict[str, Given] = Field(default_factory=dict)
    gives: str | None = None


class TextStep(_Strict):
    """A text result written once, its figures named and filled in on each run."""

    name: str
    does: Literal["text"]
    text: str = Field(min_length=1)
    gives: str


PlanStep = Annotated[ModelStep | QueryStep | CommandStep | TextStep, Field(discriminator="does")]

#: How a text step stands for a value of the ask.
ASKED = re.compile(r"\$\{([a-z_][a-z0-9_]*)\}")


def reasoning() -> list[PlanStep]:
    """The plan of an agent that reasons."""
    return [ModelStep(name="answer", does="model")]


def model_named(plan: Sequence[PlanStep]) -> tuple[str, str] | None:
    """The provider and model the step of ``plan`` done by the model names, or None when no step
    names one and the organization's is used."""
    for step in plan:
        if isinstance(step, ModelStep) and step.provider is not None and step.model is not None:
            return step.provider, step.model
    return None


def is_fixed(plan: Sequence[PlanStep]) -> bool:
    """Whether ``plan`` is a fixed one: no step of it is done by the model."""
    return not any(isinstance(s, ModelStep) for s in plan)


def _given(step: PlanStep) -> Iterable[Given]:
    if isinstance(step, QueryStep):
        return [*step.params, step.limit, step.offset]
    if isinstance(step, CommandStep):
        return step.arguments.values()
    return ()


def _gives(step: PlanStep) -> str | None:
    return None if isinstance(step, ModelStep) else step.gives


def plan_refusal(
    plan: Sequence[PlanStep],
    contract: AgentContract,
    settings: Sequence[AgentSetting],
    commands: Iterable[str],
) -> str | None:
    """Why ``plan`` cannot be the plan of an agent with ``contract``, ``settings`` and
    ``commands``, or None when it can."""
    if not plan:
        return "its plan has no step"
    models = [s for s in plan if isinstance(s, ModelStep)]
    if models:
        if len(plan) != 1:
            return (
                f"its plan has {len(plan)} steps and {len(models)} done by the model; a plan is "
                "one step done by the model or steps done by none"
            )
        return None
    names = [s.name for s in plan]
    if twice := sorted({n for n in names if names.count(n) > 1}):
        return f"its plan names the step {twice[0]!r} more than once"
    asked = {v.name for v in contract.ask} | {QUESTION}
    own = {s.name for s in settings}
    used = set(commands)
    before: set[str] = set()
    for step in plan:
        refusal = _step_refusal(step, asked, own, used, before)
        if refusal is not None:
            return refusal
        before.add(step.name)
    return _results_refusal(plan, contract)


def _step_refusal(
    step: PlanStep, asked: set[str], own: set[str], used: set[str], before: set[str]
) -> str | None:
    for value in _given(step):
        if isinstance(value, FromAsk) and value.ask not in asked:
            return f"the step {step.name!r} takes {value.ask!r}, which the agent does not ask"
        if isinstance(value, FromSetting) and value.setting not in own:
            return f"the step {step.name!r} takes the setting {value.setting!r}, which it lacks"
        if isinstance(value, FromStep) and value.step not in before:
            return (
                f"the step {step.name!r} takes a value of {value.step!r}, which is not a step "
                "before it"
            )
    if isinstance(step, QueryStep):
        refusal = _statement_refusal(step)
        if refusal is not None:
            return refusal
    if isinstance(step, CommandStep) and step.command not in used:
        return f"the step {step.name!r} calls {step.command!r}, a command the agent does not use"
    if isinstance(step, TextStep):
        unknown = [n for n in ASKED.findall(step.text) if n not in asked]
        if unknown:
            return f"the step {step.name!r} writes ${{{unknown[0]}}}, which the agent does not ask"
    return None


#: The dialect a step's statement is written in, as the chat's are (``api.mcp.sql_quoting``).
DIALECT = "postgres"


def _statement_refusal(step: QueryStep) -> str | None:
    """Why the statement of ``step`` cannot run with its params, or None."""
    try:
        tree = sqlglot.parse_one(step.sql, read=DIALECT)
    except ParseError as exc:
        return f"the statement of the step {step.name!r} does not parse: {exc}"
    named = {p.name for p in tree.find_all(exp.Parameter)}
    if not all(n.isdigit() for n in named):
        return f"the statement of the step {step.name!r} names its parameters $1, $2..."
    numbers = sorted(int(n) for n in named)
    if numbers != list(range(1, len(step.params) + 1)):
        taken = ", ".join(f"${n}" for n in numbers) or "no parameter"
        return (
            f"the statement of the step {step.name!r} takes {taken} and is given {len(step.params)}"
        )
    return None


def _results_refusal(plan: Sequence[PlanStep], contract: AgentContract) -> str | None:
    """Why the steps of ``plan`` do not give each result of ``contract`` once, or None."""
    declared = {r.name: r for r in contract.returned()}
    by_result = {g: s for s in plan if (g := _gives(s)) is not None}
    given = [g for s in plan if (g := _gives(s)) is not None]
    for name in given:
        if name not in declared:
            return f"a step gives {name!r}, which the contract does not return"
    if twice := sorted({n for n in given if given.count(n) > 1}):
        return f"two steps give the result {twice[0]!r}"
    for result in declared.values():
        if result.type == "image":
            if result.name in by_result:
                return f"the image {result.name!r} is drawn by Provisa, never given by a step"
            command = None if result.source is None else result.source.command
            if command and not any(
                isinstance(s, CommandStep) and s.command == command for s in plan
            ):
                return (
                    f"the image {result.name!r} is what {command!r} returns, and no step calls it"
                )
            continue
        step = by_result.get(result.name)
        if step is None:
            return f"no step gives the result {result.name!r}"
        if (result.type == "text") != isinstance(step, TextStep):
            return (
                f"the result {result.name!r} is a {result.type} and the step {step.name!r} "
                f"a {step.does}"
            )
    return None


def resolved(
    value: Given,
    asked: Mapping[str, Any],
    settings: Mapping[str, Any],
    returned: Mapping[str, Mapping[str, Any]],
) -> Any:
    """The value a step is given on this run: from the ``asked`` values, the ``settings`` in force
    or what an earlier step ``returned`` (its rows, by the step's name). A value of the ask or a
    setting the run was not given is None, as a call that leaves out an optional value gives it.
    LookupError says why a step's value is not there."""
    if isinstance(value, FromAsk):
        return asked.get(value.ask)  # an optional value left out is None (as_command._asked)
    if isinstance(value, FromSetting):
        return settings.get(value.setting)  # a setting with no value and no default is None
    if isinstance(value, FromStep):
        rows = returned[value.step]["rows"]
        if value.row >= len(rows):
            raise LookupError(f"the step {value.step!r} returned {len(rows)} rows")
        row = rows[value.row]
        if value.column not in row:
            raise LookupError(f"the step {value.step!r} returned no column {value.column!r}")
        return row[value.column]
    return value


def text_of(step: TextStep, asked: Mapping[str, Any]) -> str:
    """The text of ``step`` with each value of the ask it stands for written in; LookupError
    names one the run was not given."""

    def _value(match: re.Match[str]) -> str:
        if asked.get(match[1]) is None:
            raise LookupError(f"the step {step.name!r} writes ${{{match[1]}}}, which was not given")
        return str(asked[match[1]])

    return ASKED.sub(_value, step.text)
