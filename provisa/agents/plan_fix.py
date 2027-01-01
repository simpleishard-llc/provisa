# Copyright (c) 2026 Kenneth Stott
# Canary: 8b2e6d41-7c3a-4f19-b0d5-2a9e4c6f1e83
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Fix the plan (REQ-2479): the steps of a run that answered become the agent's plan.

The run is the conversation of a message the agent answered by reasoning, ending in a call of
``update_results`` that succeeded. Each result it named is taken from a step: a query becomes a
query step, a command a command step, and a text is kept as written, its figures named, so that it
is filled in on each run. Each value of the ask the run was given is turned into a parameter where
the run used it: a literal of a statement (found in its syntax tree, never in its text), an
argument of a command, or a word of a text. A step that cannot be written this way is named and the
plan is not fixed. The plan is shown to the author, who reads, edits and saves it as any change of
the agent; nothing here keeps it.
"""

# Requirements: REQ-2479

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

import sqlglot
from sqlglot import exp
from sqlglot.errors import ParseError

from provisa.agents.chat_page import (
    UPDATE_RESULTS,
    _asked_by_a_person,
    _field,
    _Step,
    _steps,
)
from provisa.agents.contract import contract_of
from provisa.agents.plan import (
    DIALECT,
    CommandStep,
    FromAsk,
    Given,
    PlanStep,
    QueryStep,
    TextStep,
)


class PlanNotFixed(ValueError):
    """Why the run cannot be the agent's plan, naming the step."""


@dataclass(frozen=True)
class PlanFixed:
    """The plan a run makes, and what the author should read before saving it: a value the run
    took from an earlier step and the plan keeps as written, or a value of the ask no step uses."""

    steps: list[PlanStep]
    notes: list[str]


@dataclass
class _Fixing:
    """One run being made a plan: the values it was asked for, and the values its steps returned,
    by the number of the step."""

    asked: Mapping[str, Any]
    steps: Mapping[int, _Step]
    notes: list[str] = field(default_factory=list)

    def matching(self, name: str, value: Any, what: str) -> FromAsk | None:
        """The value of the ask ``value`` is, or None; PlanNotFixed when it is more than one."""
        named = [k for k, v in self.asked.items() if _equal(v, value)]
        if len(named) > 1:
            raise PlanNotFixed(
                f"the step {name!r}: {what} {json.dumps(value, default=str)} is the value of "
                f"{' and '.join(named)}; give them different values and fix the plan again"
            )
        return FromAsk(ask=named[0]) if named else None

    def kept(self, name: str, number: int, value: Any, what: str) -> None:
        """Note ``value``, kept as written in the step ``name``, when a step before it returned
        it: the model may have taken it from there, and the plan will not."""
        for earlier, step in self.steps.items():
            if earlier < number and value in _returned_values(step):
                self.notes.append(
                    f"the step {name!r} keeps {what} {json.dumps(value, default=str)} as written, "
                    f"which step {earlier} ({step.name}) returned: take it from that step if it "
                    "should follow it"
                )
                return

    def query(
        self, name: str, number: int, given: Mapping[str, Any], gives: str | None
    ) -> QueryStep:
        """The run's statement as a query step, each literal that is a value of the ask a ``$N``."""
        try:
            tree = sqlglot.parse_one(given["sql"], read=DIALECT)
        except ParseError as exc:
            raise PlanNotFixed(f"the step {name!r}: its statement does not parse: {exc}") from exc
        if tree.find(exp.Parameter, exp.Placeholder) is not None:
            raise PlanNotFixed(f"the step {name!r}: its statement already has parameters")
        params: list[Given] = []
        for literal in list(tree.find_all(exp.Literal)):
            if _not_a_value(literal):
                continue
            value = literal.this if literal.is_string else float(literal.this)
            named = [k for k, v in self.asked.items() if _same(literal, v)]
            if len(named) > 1:
                raise PlanNotFixed(
                    f"the step {name!r}: the literal {literal.sql(dialect=DIALECT)} is the value "
                    f"of {' and '.join(named)}; give them different values and fix the plan again"
                )
            if not named:
                self.kept(name, number, value, "the literal")
                continue
            params.append(FromAsk(ask=named[0]))
            literal.replace(exp.Parameter(this=exp.Literal.number(len(params))))
        paged: dict[str, Given] = {}
        for key in ("limit", "offset"):
            if given.get(key) is not None:  # a call that asked for no page sends none
                parameter = self.matching(name, given[key], f"the {key}")
                paged[key] = given[key] if parameter is None else parameter
        return QueryStep(
            name=name,
            does="query",
            # A function keeps its name as written: a command is called by its own (sql_quoting).
            sql=tree.sql(dialect=DIALECT, normalize_functions=False),
            params=params,
            gives=gives,
            **paged,
        )

    def command(self, name: str, number: int, step: _Step, gives: str | None) -> CommandStep:
        arguments: dict[str, Given] = {}
        for key, value in step.arguments["arguments"].items():
            if isinstance(value, list | dict):
                raise PlanNotFixed(
                    f"the step {name!r}: the argument {key!r} is a list or an object, which a "
                    "plan does not yet write; give the command a value of its own"
                )
            parameter = self.matching(name, value, f"the argument {key!r}")
            if parameter is None:
                self.kept(name, number, value, f"the argument {key!r}")
            arguments[key] = value if parameter is None else parameter
        return CommandStep(
            name=name,
            does="command",
            command=step.arguments["name"],
            arguments=arguments,
            gives=gives,
        )

    def text(self, name: str, text: str) -> TextStep:
        """The text as written, each word of its prose, and each value a reference picks a row by
        (``[region=north]``), that is a value of the ask standing for it. A reference's path is
        left as it is: ``{{sales.1.total}}`` names a row, whatever is asked."""
        parts = _REFERENCE_PARTS.split(text)
        for at, part in enumerate(parts):
            if at % 2:
                within = _SELECTOR.sub(
                    lambda m: f"[{m[1]}={self._standing(m[2], whole=True)}]", part
                )
                parts[at] = f"{{{{{within}}}}}"
            else:
                parts[at] = self._standing(part, whole=False)
        return TextStep(name=name, does="text", text="".join(parts), gives=name)

    def _standing(self, words: str, *, whole: bool) -> str:
        for key, value in self.asked.items():
            if (
                not isinstance(value, str | int | float)
                or isinstance(value, bool)
                or not str(value)
            ):
                continue
            if whole:
                if words == str(value):
                    return f"${{{key}}}"
                continue
            words = re.sub(rf"(?<!\w){re.escape(str(value))}(?!\w)", f"${{{key}}}", words)
        return words

    def step(self, name: str, number: int, gives: str | None) -> PlanStep:
        step = self.steps.get(number)
        if step is None:
            raise PlanNotFixed(
                f"the result {name!r} names step {number}, which the run does not have"
            )
        if step.name == "run_sql":
            return self.query(name, number, step.arguments, gives)
        if step.name == "call_command":
            return self.command(name, number, step, gives)
        raise PlanNotFixed(
            f"the result {name!r} came from step {number}, a call of {step.name}, which a plan "
            "cannot make: replace it with a query or a command"
        )


#: A text split at its references: the odd parts are what stands between ``{{`` and ``}}``.
_REFERENCE_PARTS = re.compile(r"\{\{(.*?)\}\}", re.DOTALL)
#: Where a reference picks a row by a value: ``[column=value]``.
_SELECTOR = re.compile(r"\[([^=\]]+)=([^\]]*)\]")


def _not_a_value(literal: exp.Literal) -> bool:
    """Whether ``literal`` is no value a run could be asked for: the number of a column an ORDER
    BY or GROUP BY names, or a size of a type."""
    parent = literal.parent
    return isinstance(parent, exp.Ordered | exp.Group | exp.DataTypeParam) or (
        parent is not None and literal.find_ancestor(exp.DataType) is not None
    )


def _returned_values(step: _Step) -> set[Any]:
    """Every value of the rows ``step`` returned that a plan could have written."""
    returned = json.loads(step.content)  # a call's result is told as JSON (chat._outcome)
    rows = returned.get("rows") if isinstance(returned, dict) else None
    if not isinstance(rows, list):
        return set()  # it returned no rows, so no value of one
    return {
        v
        for row in rows
        if isinstance(row, dict)
        for v in row.values()
        if isinstance(v, str | int | float) and not isinstance(v, bool)
    }


def _same(literal: exp.Literal, value: Any) -> bool:
    if isinstance(value, bool):
        return False
    if literal.is_string:
        return isinstance(value, str) and literal.this == value
    return isinstance(value, int | float) and float(literal.this) == float(value)


def _equal(given: Any, value: Any) -> bool:
    if isinstance(given, bool) or isinstance(value, bool):
        return given is value
    return given == value


def _last_update(convo: list[Any]) -> Mapping[str, Any]:
    """The arguments of the run's last call of update_results that succeeded."""
    calls: dict[str, Mapping[str, Any]] = {}
    last = None
    for message in convo:
        if isinstance(message["content"], str):
            continue
        for block in message["content"]:
            kind = _field(block, "type")
            if kind == "tool_use" and _field(block, "name") == UPDATE_RESULTS:
                calls[_field(block, "id")] = _field(block, "input")
            elif kind == "tool_result" and _field(block, "tool_use_id") in calls:
                if not _field(block, "is_error"):
                    last = calls[_field(block, "tool_use_id")]
    if last is None:
        raise PlanNotFixed("the run gave no results; a plan is fixed from a run that answered")
    return last


def fixed(
    agent: Mapping[str, Any], convo: list[Any], asked: Mapping[str, Any], nudge: str
) -> PlanFixed:
    """The plan the run ``convo`` of ``agent`` makes, for the values ``asked`` it was given (the
    question not among them); ``nudge`` is the chat's own message, which no person wrote.
    PlanNotFixed names what keeps it from being one."""
    contract = contract_of(agent)
    if not contract.results:
        raise PlanNotFixed("the agent declares no results, so a run of it has no steps to keep")
    named = _last_update(convo)["results"]
    fixing = _Fixing(asked, _steps(convo, _asked_by_a_person(nudge)))
    taken: list[tuple[int, PlanStep]] = []
    texts: list[PlanStep] = []
    for result in contract.returned():
        if result.type == "text":
            texts.append(fixing.text(result.name, named[result.name]))
        elif result.type == "image":
            command = None if result.source is None else result.source.command
            if command is None:
                continue  # a chart: Provisa draws it from its result, and no step makes it
            calls = [
                n
                for n, s in fixing.steps.items()
                if s.current and s.name == "call_command" and s.arguments["name"] == command
            ]
            if not calls:
                raise PlanNotFixed(f"the image {result.name!r}: the run did not call {command!r}")
            taken.append((calls[-1], fixing.step(result.name, calls[-1], None)))
        else:
            number = named[result.name]
            taken.append((number, fixing.step(result.name, number, result.name)))
    steps = [step for _, step in sorted(taken, key=lambda t: t[0])] + texts
    used = json.dumps([s.model_dump() for s in steps])
    for key in asked:
        if json.dumps({"ask": key}) not in used and f"${{{key}}}" not in used:
            fixing.notes.append(
                f"no step uses the value {key!r} of the ask: the run wrote it nowhere the plan "
                "could find it, so every run gives the same results whatever it is"
            )
    return PlanFixed(steps, fixing.notes)
