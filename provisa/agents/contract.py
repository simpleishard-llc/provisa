# Copyright (c) 2026 Kenneth Stott
# Canary: 0f6c1b7e-52d3-4a7b-9f0e-6b1a3c9d4e28
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An agent's contract (REQ-2465): what may be set, what a start of it takes, what it answers, and
how its page is laid out.

* ``settings`` are what may be changed without changing the agent, by whoever defines it or by the
  person using it (``setter``).
* ``ask`` is the typed values a start takes beside the question, which every start takes.
* ``answer`` is the named parts it returns, each of a kind Provisa draws. An agent that declares
  none answers in one text.
* ``layout`` is its page: blocks in order, each a widget of :data:`WIDGETS` with a width and that
  widget's parameters. It is data; nothing in it is run. An agent with none gets a plain page.

A contract is checked when it is made, which every way of saving an agent does (the admin API, a
configuration, a deploy). It names no object of the model, so no rename or removal reaches into it:
a setting of domains stands for the domains the agent itself names.

:func:`describe` is the one description of it that the chat page, the MCP address and the embedded
chat read, and :data:`WIDGETS` the one list of widgets that the layout form, this check, the page
and the embedded chat read. This module imports nothing of Provisa: ``core.models`` imports it.
"""

# Requirements: REQ-2465

from __future__ import annotations

import math
import re
from collections.abc import Iterable, Mapping
from datetime import date, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

ValueType = Literal["text", "number", "boolean", "date", "choice", "choices", "domains"]
PartKind = Literal["text", "table", "chart", "queries", "explanation"]
Width = Literal["whole", "half", "third"]

#: The value every start takes; no further value may be called this.
QUESTION = "question"

#: The languages an answer's queries are written in (``provisa.nl.job.NlTarget``).
QUERY_LANGUAGES = ("cypher", "graphql", "sql", "grpc", "jsonapi", "openapi")


def value_refusal(
    type_: str, value: Any, options: Iterable[str] = (), domains: Iterable[str] = ()
) -> str | None:
    """Why ``value`` is not one of ``type_``, or None when it is. ``options`` are what a choice is
    made from, ``domains`` what a value of domains is."""

    def _several(allowed: list[str], noun: str) -> str | None:
        if (
            not isinstance(value, list)
            or any(not isinstance(v, str) or v not in allowed for v in value)
            or len(set(value)) != len(value)
        ):
            return f"takes a list of {noun}, each once: {', '.join(map(repr, allowed))}"
        return None

    if type_ == "text":
        return None if isinstance(value, str) else "takes text"
    if type_ == "number":
        number = isinstance(value, int | float) and not isinstance(value, bool)
        return None if number and math.isfinite(value) else "takes a number"
    if type_ == "boolean":
        return None if isinstance(value, bool) else "takes true or false"
    if type_ == "date":
        try:
            # Written back the one way it is read, so 20260102 is not a second spelling of a date.
            good = isinstance(value, str) and date.fromisoformat(value).isoformat() == value
        except ValueError:
            good = False
        return None if good else "takes a date written YYYY-MM-DD"
    if type_ == "choice":
        allowed = list(options)
        if isinstance(value, str) and value in allowed:
            return None
        return f"takes one of {', '.join(map(repr, allowed))}"
    if type_ == "choices":
        return _several(list(options), "options")
    if type_ == "domains":
        return _several(list(domains), "the agent's domains")
    raise ValueError(f"no type of value is called {type_!r}")


class _Declared(BaseModel):
    model_config = ConfigDict(extra="forbid")


class _Named(_Declared):
    """A part of a contract that others refer to by its name."""

    name: str

    @model_validator(mode="after")
    def _is_named(self) -> "_Named":
        if not re.fullmatch(r"[a-z][a-z0-9_]*", self.name):
            raise ValueError(f"{self.name!r} must be snake_case (letters, digits, underscores)")
        return self


class _TypedValue(_Named):
    type: ValueType
    default: Any = None
    # What a choice or choices is made from; no other type has any.
    options: list[str] = Field(default_factory=list)

    @field_validator("default", mode="before")
    @classmethod
    def _date_as_written(cls, value: Any) -> Any:
        """YAML reads an unquoted 2026-12-25 as a date; it is kept as it was written."""
        dated = isinstance(value, date) and not isinstance(value, datetime)
        return value.isoformat() if dated else value

    @model_validator(mode="after")
    def _is_typed(self) -> "_TypedValue":
        chosen = self.type in ("choice", "choices")
        if chosen != bool(self.options):
            raise ValueError(
                f"{self.name!r} is a {self.type} and "
                + ("needs its options" if chosen else "takes no options")
            )
        if any(not o.strip() for o in self.options) or len(set(self.options)) != len(self.options):
            raise ValueError(f"{self.name!r}: its options are named, each once")
        if self.default is None:
            return self
        if self.type == "domains":
            raise ValueError(
                f"{self.name!r} takes no default: it starts as every domain the agent names"
            )
        refusal = value_refusal(self.type, self.default, self.options)
        if refusal is not None:
            raise ValueError(f"the default of {self.name!r} {refusal}")
        return self


class AgentSetting(_TypedValue):
    """What may be changed without changing the agent."""

    # Who may set it: whoever defines the agent, by its default, or the person using it, for
    # themselves.
    setter: Literal["definer", "person"]

    @model_validator(mode="after")
    def _has_a_default(self) -> "AgentSetting":
        if self.default is None and self.type != "domains":
            raise ValueError(f"setting {self.name!r} needs a default")
        return self


class AskValue(_TypedValue):
    """A typed value a start of the agent takes beside the question."""

    required: bool = False


class AnswerPart(_Named):
    """A named part of the answer, of a kind Provisa draws."""

    kind: PartKind


class Parameter(BaseModel):
    """A parameter of a widget. ``setting`` and ``part`` name one the contract declares, a part of
    the kind ``kind``."""

    model_config = ConfigDict(frozen=True)

    name: str
    type: Literal["text", "boolean", "choice", "choices", "setting", "part"]
    required: bool = False
    default: Any = None
    options: tuple[str, ...] = ()
    kind: PartKind | None = None


class Widget(BaseModel):
    """What a layout block can be."""

    model_config = ConfigDict(frozen=True)

    name: str
    group: Literal["page", "ask", "answer", "conversation"]
    shows: str
    parameters: tuple[Parameter, ...] = ()


def _shown(name: str, default: bool = True) -> Parameter:
    return Parameter(name=name, type="boolean", default=default)


def _of(kind: PartKind) -> Parameter:
    return Parameter(name="part", type="part", kind=kind, required=True)


_EXPANDED = _shown("expanded", False)

WIDGETS: tuple[Widget, ...] = (
    Widget(
        name="heading",
        group="page",
        shows="a heading",
        parameters=(Parameter(name="text", type="text", required=True),),
    ),
    Widget(
        name="guidance",
        group="ask",
        shows="text for the person asking",
        parameters=(Parameter(name="text", type="text", required=True),),
    ),
    Widget(
        name="question_box",
        group="ask",
        shows="the question, and the further values the agent asks for",
        parameters=(Parameter(name="placeholder", type="text", default=""),),
    ),
    Widget(
        name="suggested_questions",
        group="ask",
        shows="questions to start from: the agent's own written list, or ones made from the model",
        parameters=(
            Parameter(
                name="source", type="choice", options=("written", "model"), default="written"
            ),
        ),
    ),
    Widget(name="domains", group="ask", shows="the domains the question is asked within"),
    Widget(name="role", group="ask", shows="the role the question is asked as"),
    Widget(
        name="setting",
        group="ask",
        shows="one of the agent's settings",
        parameters=(Parameter(name="setting", type="setting", required=True),),
    ),
    Widget(
        name="answer_heading",
        group="answer",
        shows="the question answered, with its rows, its time and its route",
        parameters=(_shown("rows"), _shown("time"), _shown("route")),
    ),
    Widget(name="text", group="answer", shows="a text of the answer", parameters=(_of("text"),)),
    Widget(name="table", group="answer", shows="a table of the answer", parameters=(_of("table"),)),
    Widget(name="chart", group="answer", shows="a chart of the answer", parameters=(_of("chart"),)),
    Widget(
        name="queries",
        group="answer",
        shows="the queries behind the answer, one language at a time",
        parameters=(
            _of("queries"),
            Parameter(
                name="languages",
                type="choices",
                options=QUERY_LANGUAGES,
                default=list(QUERY_LANGUAGES),
            ),
            _shown("copy"),
            _shown("open"),  # opens the query in its own page
            _EXPANDED,
        ),
    ),
    Widget(
        name="explanation",
        group="answer",
        shows="how the question was answered",
        parameters=(_of("explanation"), _EXPANDED),
    ),
    Widget(
        name="steps",
        group="answer",
        shows="the agent's plan and the steps it took",
        parameters=(_EXPANDED,),
    ),
    Widget(
        name="conversation",
        group="conversation",
        shows="the chat, as the whole page or as follow-up under an answer",
        parameters=(
            Parameter(
                name="place", type="choice", options=("page", "follow_up"), default="follow_up"
            ),
        ),
    ),
)
_WIDGETS = {w.name: w for w in WIDGETS}


class LayoutBlock(_Declared):
    """One block of an agent's page: a widget, its width in the row, and its parameters."""

    widget: str
    width: Width = "whole"
    parameters: dict[str, Any] = Field(default_factory=dict)


def _refuse_twice(what: str, names: list[str]) -> None:
    twice = sorted({n for n in names if names.count(n) > 1})
    if twice:
        raise ValueError(f"the contract declares the {what} {', '.join(twice)} more than once")


class AgentContract(_Declared):
    settings: list[AgentSetting] = Field(default_factory=list)
    ask: list[AskValue] = Field(default_factory=list)
    answer: list[AnswerPart] = Field(default_factory=list)
    layout: list[LayoutBlock] = Field(default_factory=list)

    def parts(self) -> list[AnswerPart]:
        """The parts it answers in: those declared, or one text (REQ-2465: an agent that declares
        nothing answers in text, as a chat does)."""
        return self.answer or [AnswerPart(name="answer", kind="text")]

    @model_validator(mode="after")
    def _holds_together(self) -> "AgentContract":
        _refuse_twice("setting", [s.name for s in self.settings])
        _refuse_twice("value", [QUESTION, *(v.name for v in self.ask)])
        _refuse_twice("part", [p.name for p in self.answer])
        for at, block in enumerate(self.layout, start=1):
            refusal = self._block_refusal(block)
            if refusal is not None:
                raise ValueError(f"layout block {at} ({block.widget}) {refusal}")
        return self

    def _block_refusal(self, block: LayoutBlock) -> str | None:
        widget = _WIDGETS.get(block.widget)
        if widget is None:
            return f"is no widget; the widgets are {', '.join(_WIDGETS)}"
        known = {p.name: p for p in widget.parameters}
        for name, value in block.parameters.items():
            if name not in known:
                return f"has no parameter {name!r}"
            refusal = self._parameter_refusal(known[name], value)
            if refusal is not None:
                return refusal
        missing = [n for n, p in known.items() if p.required and n not in block.parameters]
        return f"needs its {missing[0]!r}" if missing else None

    def _parameter_refusal(self, parameter: Parameter, value: Any) -> str | None:
        if parameter.type == "setting":
            if value not in [s.name for s in self.settings]:
                return f"names the setting {value!r}, which the contract does not declare"
            return None
        if parameter.type == "part":
            kind = next((p.kind for p in self.parts() if p.name == value), None)
            if kind is None:
                return f"names the part {value!r}, which the answer does not have"
            if kind != parameter.kind:
                return f"draws a part of kind {parameter.kind}, and {value!r} is a {kind}"
            return None
        refusal = value_refusal(parameter.type, value, parameter.options)
        if refusal is None and parameter.required and not value.strip():
            refusal = "is empty"
        return None if refusal is None else f"parameter {parameter.name!r} {refusal}"


def contract_of(agent: Mapping[str, Any]) -> AgentContract:
    """The contract of a stored agent; one that declares none has the empty one, which takes a
    question and answers in text."""
    held = agent["contract"]
    return AgentContract() if held is None else AgentContract.model_validate(held)


def setting_refusal(
    contract: AgentContract, name: str, value: Any, domains: Iterable[str]
) -> str | None:
    """Why the person using the agent may not set ``name`` to ``value``, or None when they may.
    ``domains`` are the agent's domains as they are offered to that person."""
    setting = next((s for s in contract.settings if s.name == name), None)
    if setting is None:
        return "is not a setting of this agent"
    if setting.setter != "person":
        return "is set by whoever defines the agent"
    return value_refusal(setting.type, value, setting.options, domains)


def values_in_force(
    contract: AgentContract, domains: list[str], kept: Mapping[str, Any]
) -> dict[str, Any]:
    """Each setting's value for the person who kept ``kept``: their own where they may set it, else
    its default.

    A value kept before the agent was changed is theirs only while the setting still takes it
    (REQ-2465: only what an agent declares is asked for), and a list of domains is what of it they
    are still offered: a setting narrows and never widens."""
    values: dict[str, Any] = {}
    for setting in contract.settings:
        default = list(domains) if setting.type == "domains" else setting.default
        value = kept.get(setting.name)
        if setting.type == "domains" and isinstance(value, list):
            value = [d for d in value if d in domains]
        own = value is not None and (
            setting_refusal(contract, setting.name, value, domains) is None
        )
        values[setting.name] = value if own else default
    return values


def _plain_layout(contract: AgentContract) -> list[LayoutBlock]:
    """The page of an agent that lays out none, drawn from its contract."""
    return [
        *(
            LayoutBlock(widget="setting", parameters={"setting": s.name})
            for s in contract.settings
            if s.setter == "person"
        ),
        LayoutBlock(widget="question_box"),
        # The widget that draws a part is called by the part's kind.
        *(LayoutBlock(widget=p.kind, parameters={"part": p.name}) for p in contract.parts()),
        LayoutBlock(widget="conversation"),
    ]


def describe(
    contract: AgentContract, domains: list[str], kept: Mapping[str, Any]
) -> dict[str, Any]:
    """The contract as every surface reads it, for a person offered ``domains`` of the agent who
    keeps ``kept`` as their own setting values. The question and the answer's parts are named
    whether or not the agent declares them, and each block carries every parameter of its widget."""
    values = values_in_force(contract, domains, kept)

    def _typed(declared: AgentSetting | AskValue) -> dict[str, Any]:
        of_domains = {"default": list(domains), "options": list(domains)}
        return declared.model_dump() | (of_domains if declared.type == "domains" else {})

    return {
        "settings": [{**_typed(s), "value": values[s.name]} for s in contract.settings],
        "ask": [
            AskValue(name=QUESTION, type="text", required=True).model_dump(),
            *(_typed(v) for v in contract.ask),
        ],
        "answer": [p.model_dump() for p in contract.parts()],
        "page": "own" if contract.layout else "plain",
        "layout": [
            {
                "widget": b.widget,
                "width": b.width,
                "parameters": {p.name: p.default for p in _WIDGETS[b.widget].parameters}
                | b.parameters,
            }
            for b in contract.layout or _plain_layout(contract)
        ],
    }
