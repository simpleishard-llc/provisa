# Copyright (c) 2026 Kenneth Stott
# Canary: 0f6c1b7e-52d3-4a7b-9f0e-6b1a3c9d4e28
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An agent's contract, its settings and the layout of its page (REQ-2465): three parts of an agent,
kept apart (``core.models.Agent`` holds them beside its instructions and its roles).

* :class:`AgentContract` is what a caller sees, and only a change of it can break one: ``ask``, the
  typed values a start takes beside the question, and ``results``, the named typed values it
  returns. An agent that declares no result returns one text.
* The settings are part of its behaviour: what may be changed without changing the agent, by whoever
  defines it or by the person using it (``setter``). One the person may set is also an optional
  argument of a call.
* The layout is its presentation: blocks in order, each a widget of :data:`WIDGETS` with a width and
  that widget's parameters. A block draws one result, and one result may have several blocks. It is
  data; nothing in it is run. An agent with none gets a plain page.

:func:`layout_refusal` checks a layout against the results and the settings it names. Every way of
saving an agent checks all three (the admin API, a configuration, a deploy). They name no object of
the model, so no rename or removal reaches into them: a setting of domains stands for the domains
the agent itself names.

:func:`answer_made` checks what an agent returns against its contract and :func:`answer_filled`
writes the numbers of its prose from the results they name, so that the prose and the table beside
it never disagree.

:func:`describe` is the one description a caller reads, and :func:`describe_page` the one the page
and the embedded chat read. :data:`WIDGETS` is the one list of widgets that the layout form, this
check, the page and the embedded chat read. This module imports nothing of Provisa: ``core.models``
imports it.
"""

# Requirements: REQ-2465

from __future__ import annotations

import math
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)

ValueType = Literal["text", "number", "boolean", "date", "choice", "choices", "domains"]
ResultType = Literal["rows", "estimates", "text"]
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
    """A part of an agent that others refer to by its name."""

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


class AgentResult(_Named):
    """A named typed value the agent returns and keeps current. How it is drawn is the layout's."""

    type: ResultType


class Estimate(_Named):
    """One of a result of estimates. A text refers to it by its name."""

    value: int | float
    unit: str
    # The range it lies in, both ends or neither, and what it rests on, where the agent gives them.
    low: int | float | None = None
    high: int | float | None = None
    basis: str | None = None

    @field_validator("value", "low", "high", mode="before")
    @classmethod
    def _is_a_number(cls, value: Any) -> Any:
        refusal = None if value is None else value_refusal("number", value)
        if refusal is not None:
            raise ValueError(refusal)
        return value

    @model_validator(mode="after")
    def _is_whole(self) -> "Estimate":
        if not self.unit.strip():
            raise ValueError(f"the estimate {self.name!r} needs its unit")
        if (self.low is None) != (self.high is None):
            raise ValueError(f"the range of {self.name!r} needs both its ends")
        if self.low is not None and self.high is not None:
            if not self.low <= self.value <= self.high:
                raise ValueError(f"the estimate {self.name!r} lies outside its own range")
        return self


class Parameter(BaseModel):
    """A parameter of a widget. ``setting`` names one of the agent's settings, and ``result`` one of
    its contract's results, of the type ``result_type``."""

    model_config = ConfigDict(frozen=True)

    name: str
    type: Literal["text", "boolean", "choice", "choices", "setting", "result"]
    required: bool = False
    default: Any = None
    options: tuple[str, ...] = ()
    result_type: ResultType | None = None


class Widget(BaseModel):
    """What a layout block can be."""

    model_config = ConfigDict(frozen=True)

    name: str
    group: Literal["page", "ask", "answer", "conversation"]
    shows: str
    parameters: tuple[Parameter, ...] = ()


def _shown(name: str, default: bool = True) -> Parameter:
    return Parameter(name=name, type="boolean", default=default)


def _of(result_type: ResultType) -> Parameter:
    return Parameter(name="result", type="result", result_type=result_type, required=True)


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
    Widget(name="text", group="answer", shows="a text", parameters=(_of("text"),)),
    Widget(name="table", group="answer", shows="rows as a table", parameters=(_of("rows"),)),
    Widget(name="chart", group="answer", shows="rows as a chart", parameters=(_of("rows"),)),
    Widget(
        name="estimates",
        group="answer",
        shows="estimates, each with its value and unit, and its range and basis where it has them",
        parameters=(_of("estimates"), _shown("range"), _shown("basis")),
    ),
    Widget(
        name="queries",
        group="answer",
        shows="the queries behind the answer, one language at a time",
        parameters=(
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
        parameters=(_EXPANDED,),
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


def named_twice(names: list[str]) -> str:
    """The names that are in ``names`` more than once, as a refusal lists them."""
    return ", ".join(sorted({n for n in names if names.count(n) > 1}))


class AgentContract(_Declared):
    ask: list[AskValue] = Field(default_factory=list)
    results: list[AgentResult] = Field(default_factory=list)

    def returned(self) -> list[AgentResult]:
        """The results it returns: those declared, or one text (REQ-2465: an agent that declares
        nothing answers in text, as a chat does)."""
        return self.results or [AgentResult(name="answer", type="text")]

    @model_validator(mode="after")
    def _names_each_once(self) -> "AgentContract":
        for what, names in (
            ("value", [QUESTION, *(v.name for v in self.ask)]),
            ("result", [r.name for r in self.results]),
        ):
            if twice := named_twice(names):
                raise ValueError(f"the contract declares the {what} {twice} more than once")
        return self


def settings_refusal(settings: Sequence[AgentSetting], contract: AgentContract) -> str | None:
    """Why ``settings`` cannot be those of an agent with ``contract``, or None when they can."""
    if twice := named_twice([s.name for s in settings]):
        return f"the setting {twice} is declared more than once"
    asked = {QUESTION, *(v.name for v in contract.ask)}
    both = [s.name for s in settings if s.setter == "person" and s.name in asked]
    if both:
        # Each is an argument of a call, and a call has one argument of a name.
        return f"the setting {both[0]} has the name of a value the agent asks for"
    return None


def layout_refusal(
    layout: Sequence[LayoutBlock], contract: AgentContract, settings: Sequence[AgentSetting]
) -> str | None:
    """Why ``layout`` cannot lay out the page of an agent with ``contract`` and ``settings``, or
    None when it can."""
    for at, block in enumerate(layout, start=1):
        refusal = _block_refusal(block, contract, settings)
        if refusal is not None:
            return f"layout block {at} ({block.widget}) {refusal}"
    return None


def _block_refusal(
    block: LayoutBlock, contract: AgentContract, settings: Sequence[AgentSetting]
) -> str | None:
    widget = _WIDGETS.get(block.widget)
    if widget is None:
        return f"is no widget; the widgets are {', '.join(_WIDGETS)}"
    known = {p.name: p for p in widget.parameters}
    for name, value in block.parameters.items():
        if name not in known:
            return f"has no parameter {name!r}"
        refusal = _parameter_refusal(known[name], value, contract, settings)
        if refusal is not None:
            return refusal
    missing = [n for n, p in known.items() if p.required and n not in block.parameters]
    return f"needs its {missing[0]!r}" if missing else None


def _parameter_refusal(
    parameter: Parameter, value: Any, contract: AgentContract, settings: Sequence[AgentSetting]
) -> str | None:
    if parameter.type == "setting":
        if value not in [s.name for s in settings]:
            return f"names the setting {value!r}, which the agent does not have"
        return None
    if parameter.type == "result":
        type_ = next((r.type for r in contract.returned() if r.name == value), None)
        if type_ is None:
            return f"names the result {value!r}, which the contract does not have"
        if type_ != parameter.result_type:
            return f"draws a result of type {parameter.result_type}, and {value!r} is {type_}"
        return None
    refusal = value_refusal(parameter.type, value, parameter.options)
    if refusal is None and parameter.required and not value.strip():
        refusal = "is empty"
    return None if refusal is None else f"parameter {parameter.name!r} {refusal}"


class AnswerRefused(ValueError):
    """What an agent returned that is not the answer its contract declares, said so that the agent
    can put it right."""


def _text_made(value: Any) -> str:
    if not isinstance(value, str):
        raise ValueError("takes text")
    return value


def _rows_made(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        raise ValueError("takes a list of rows")
    if any(not isinstance(row, dict) or row.keys() != value[0].keys() for row in value):
        raise ValueError("takes rows, each its values by column, all of the same columns")
    return value


def _rows_named(rows: list[dict[str, Any]], path: str) -> Any:
    """By its place, ``.0.total``, which follows whatever row is there; or by a value it holds,
    ``[region=east].total``, which follows that row wherever it stands."""
    if by_value := re.fullmatch(r"\[([^=\]]+)=([^\]]*)\]\.(.+)", path, re.DOTALL):
        key, wanted, column = by_value.groups()
        found = [r for r in rows if key in r and str(r[key]) == wanted]
        if len(found) != 1:
            raise LookupError(f"which picks {len(found)} rows of it and must pick one")
    elif by_place := re.fullmatch(r"\.([0-9]+)\.(.+)", path, re.DOTALL):
        at, column = int(by_place[1]), by_place[2]
        found = rows[at : at + 1]
    else:
        found, column = [], ""
    if not found or column not in found[0]:
        raise LookupError("which is no row and column of it; rows are counted from 0")
    return found[0][column]


def _estimates_made(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        raise ValueError("takes a list of estimates")
    try:
        estimates = [Estimate.model_validate(e) for e in value]
    except ValidationError as exc:
        reason = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors())
        raise ValueError(f"holds what is no estimate: {reason}") from exc
    if twice := named_twice([e.name for e in estimates]):
        raise ValueError(f"holds the estimate {twice} more than once")
    return [e.model_dump() for e in estimates]


def _estimates_named(estimates: list[dict[str, Any]], path: str) -> Any:
    start, _, rest = path.partition(".")
    name, dot, field = rest.partition(".")
    field = field if dot else "value"
    held = None if start else next((e for e in estimates if e["name"] == name), None)
    if held is None or field not in ("value", "unit", "low", "high", "basis"):
        raise LookupError("which is no estimate of it, nor the unit, low, high or basis of one")
    return held[field]


@dataclass(frozen=True)
class ResultKind:
    """What a type of result is: the widget a plain page draws it with; ``made``, its value checked
    (ValueError says what it takes); and ``named``, the value a text names by a path in it
    (LookupError when there is none), or None for a type no text names a value of."""

    widget: str
    made: Callable[[Any], Any]
    named: Callable[[Any, str], Any] | None = None


#: Every type of result, in one place. A further one is an entry here and in :data:`ResultType`,
#: and the widget that draws it.
RESULT_KINDS: dict[ResultType, ResultKind] = {
    "rows": ResultKind("table", _rows_made, _rows_named),
    "estimates": ResultKind("estimates", _estimates_made, _estimates_named),
    "text": ResultKind("text", _text_made),
}

#: How a text names the value it writes: ``{{result.estimate}}``, ``{{result.estimate.low}}``,
#: ``{{result[column=value].column}}``, or ``{{result.row.column}}`` with rows counted from 0.
_REFERENCE = re.compile(r"\{\{(.*?)\}\}", re.DOTALL)
#: A number written out: digits that do not continue a word, as those of Q4 and CO2 do.
_NUMBER = re.compile(r"(?<![^\W\d_])(?<!\d)\d+(?:[.,:/-]?\d+)*")


def answer_made(contract: AgentContract, given: Mapping[str, Any]) -> dict[str, Any]:
    """``given``, the value of each result by its name, as the answer that is kept.
    :class:`AnswerRefused` when it is not what ``contract`` declares.

    Beside a result that a text can name a value of (rows, estimates) a text is prose about it: each number it writes names the result it
    comes from, and one that names none is refused. An agent whose results are all text has nothing
    to name, and its text stands as written. The texts are kept with their references, so that when
    a later message changes a result, making the answer again from ``{**kept, **changed}`` checks
    them against it and :func:`answer_filled` writes them from it."""
    declared: dict[str, ResultType] = {r.name: r.type for r in contract.returned()}
    unknown = [n for n in given if n not in declared]
    if unknown:
        raise AnswerRefused(f"the contract has no result {unknown[0]!r}")
    missing = [n for n in declared if n not in given]
    if missing:
        raise AnswerRefused(f"the answer lacks its result {missing[0]!r}")
    made: dict[str, Any] = {}
    for name, value in given.items():
        try:
            made[name] = RESULT_KINDS[declared[name]].made(value)
        except ValueError as exc:
            raise AnswerRefused(f"the result {name!r} {exc}") from exc
    if _has_prose(contract):
        for name, type_ in declared.items():
            if type_ == "text":
                _refuse_unnamed_numbers(name, made[name])
        answer_filled(contract, made)  # every reference is to a value that is there
    return made


def answer_filled(contract: AgentContract, answer: Mapping[str, Any]) -> dict[str, Any]:
    """``answer``, as :func:`answer_made` made it, with each value its texts name written in: what
    a caller is given and a page draws."""
    if not _has_prose(contract):
        return dict(answer)
    types: dict[str, ResultType] = {r.name: r.type for r in contract.returned()}
    return {
        name: _REFERENCE.sub(lambda m: _named_value(name, m[1].strip(), types, answer), value)
        if types[name] == "text"
        else value
        for name, value in answer.items()
    }


def _has_prose(contract: AgentContract) -> bool:
    return any(RESULT_KINDS[r.type].named is not None for r in contract.returned())


def _refuse_unnamed_numbers(name: str, text: str) -> None:
    written = _REFERENCE.sub(" ", text)
    if "{{" in written:
        raise AnswerRefused(f"the text {name!r} opens a reference with {{{{ and does not close it")
    unnamed = _NUMBER.findall(written)
    if unnamed:
        raise AnswerRefused(
            f"the text {name!r} writes {', '.join(unnamed)} without naming the result it comes "
            "from; write each number as {{result.estimate}}, {{result[column=value].column}} "
            "or, for the row at a place whatever it is, {{result.0.column}}"
        )


def _named_value(
    text: str, reference: str, types: Mapping[str, ResultType], answer: Mapping[str, Any]
) -> str:
    """What ``reference`` in the text ``text`` stands for, written as the result holds it."""
    # The path is what follows the result's name, from its first "." or "[".
    result = re.split(r"[.\[]", reference, maxsplit=1)[0]
    path = reference[len(result) :]
    named = RESULT_KINDS[types[result]].named if result in types else None
    try:
        if named is None:
            raise LookupError("which is no result a text can name a value of")
        value = named(answer[result], path)
        if isinstance(value, bool) or not isinstance(value, str | int | float | Decimal | date):
            raise LookupError("which holds no number and no text")
    except LookupError as exc:
        raise AnswerRefused(f"the text {text!r} names {reference!r}, {exc.args[0]}") from exc
    return str(value)


def contract_of(agent: Mapping[str, Any]) -> AgentContract:
    """The contract of a stored agent; one that declares none has the empty one, which takes a
    question and answers in text."""
    held = agent["contract"]
    return AgentContract() if held is None else AgentContract.model_validate(held)


def settings_of(agent: Mapping[str, Any]) -> list[AgentSetting]:
    """The settings of a stored agent."""
    return [AgentSetting.model_validate(s) for s in agent["settings"]]


def setting_refusal(
    settings: Sequence[AgentSetting], name: str, value: Any, domains: Iterable[str]
) -> str | None:
    """Why the person using the agent may not set ``name`` to ``value``, or None when they may.
    ``domains`` are the agent's domains as they are offered to that person."""
    setting = next((s for s in settings if s.name == name), None)
    if setting is None:
        return "is not a setting of this agent"
    if setting.setter != "person":
        return "is set by whoever defines the agent"
    return value_refusal(setting.type, value, setting.options, domains)


def values_in_force(
    settings: Sequence[AgentSetting], domains: list[str], kept: Mapping[str, Any]
) -> dict[str, Any]:
    """Each setting's value for the person who kept ``kept``: their own where they may set it, else
    its default.

    A value kept before the agent was changed is theirs only while the setting still takes it
    (REQ-2465: only what an agent declares is asked for), and a list of domains is what of it they
    are still offered: a setting narrows and never widens."""
    values: dict[str, Any] = {}
    for setting in settings:
        default = list(domains) if setting.type == "domains" else setting.default
        value = kept.get(setting.name)
        if setting.type == "domains" and isinstance(value, list):
            value = [d for d in value if d in domains]
        own = value is not None and (
            setting_refusal(settings, setting.name, value, domains) is None
        )
        values[setting.name] = value if own else default
    return values


def _typed(declared: AgentSetting | AskValue, domains: list[str]) -> dict[str, Any]:
    of_domains = {"default": list(domains), "options": list(domains)}
    return declared.model_dump() | (of_domains if declared.type == "domains" else {})


def describe(
    contract: AgentContract,
    settings: Sequence[AgentSetting],
    domains: list[str],
    kept: Mapping[str, Any],
) -> dict[str, Any]:
    """The contract as a caller reads it, for a person offered ``domains`` of the agent who keeps
    ``kept`` as their own setting values: what a call takes and the results it returns, and nothing
    of how they are drawn. The question and the results are named whether or not the agent declares
    them. A setting the person may change is an optional argument, whose default is the value in
    force for them."""
    values = values_in_force(settings, domains, kept)
    return {
        "ask": [
            AskValue(name=QUESTION, type="text", required=True).model_dump(),
            *(_typed(v, domains) for v in contract.ask),
            *(
                {
                    "name": s.name,
                    "type": s.type,
                    "default": values[s.name],
                    "options": _typed(s, domains)["options"],
                    "required": False,
                }
                for s in settings
                if s.setter == "person"
            ),
        ],
        "results": [r.model_dump() for r in contract.returned()],
    }


def _plain_layout(contract: AgentContract, settings: Sequence[AgentSetting]) -> list[LayoutBlock]:
    """The page of an agent that lays out none, drawn from its contract and settings."""
    return [
        *(
            LayoutBlock(widget="setting", parameters={"setting": s.name})
            for s in settings
            if s.setter == "person"
        ),
        LayoutBlock(widget="question_box"),
        *(
            LayoutBlock(widget=RESULT_KINDS[r.type].widget, parameters={"result": r.name})
            for r in contract.returned()
        ),
        LayoutBlock(widget="conversation"),
    ]


def describe_page(
    contract: AgentContract,
    settings: Sequence[AgentSetting],
    layout: Sequence[LayoutBlock],
    domains: list[str],
    kept: Mapping[str, Any],
) -> dict[str, Any]:
    """The agent's page as whatever draws it reads it, for the person of :func:`describe`: each
    setting with its value, and the blocks, each with every parameter of its widget."""
    values = values_in_force(settings, domains, kept)
    return {
        "settings": [{**_typed(s, domains), "value": values[s.name]} for s in settings],
        "page": "own" if layout else "plain",
        "layout": [
            {
                "widget": b.widget,
                "width": b.width,
                "parameters": {p.name: p.default for p in _WIDGETS[b.widget].parameters}
                | b.parameters,
            }
            for b in layout or _plain_layout(contract, settings)
        ],
    }
