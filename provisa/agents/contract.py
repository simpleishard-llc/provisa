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
writes the figures of its prose from the results they name, so that the prose and the table beside
it never disagree. A figure is written for a person, rounded and with its thousands separated; the
result it comes from keeps the full value, which is what a calling program reads.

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
from decimal import ROUND_HALF_UP, Decimal, localcontext
from typing import Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)

#: The columns of the one row an image is, its content in base64.
IMAGE_COLUMNS = ("media_type", "content", "caption")

ValueType = Literal["text", "number", "boolean", "date", "choice", "choices", "domains"]
ResultType = Literal["rows", "estimates", "text", "image"]
Width = Literal["whole", "half", "third"]
#: How a person sees the one conversation: its results as they stand now, or all of it.
View = Literal["results", "chat"]

#: The value every start takes; no further value may be called this.
QUESTION = "question"
#: What a call of the agent as a command (``agents.as_command``) names the wanted result by; no
#: value a call passes may be called this either.
RESULT = "result"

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


class ChartOf(_Declared):
    """A chart Provisa draws from a result of rows of the same answer, as the chart widget draws
    it: no model is called, so picture and rows agree (REQ-2478)."""

    result: str
    kind: Literal["bar"] = "bar"
    # The columns of the result: what each bar is of, and how long it is.
    category: str = Field(min_length=1)
    measure: str = Field(min_length=1)


class ImageSource(_Declared):
    """Where an image comes from: a chart of a result, or a command the agent uses."""

    chart: ChartOf | None = None
    command: str | None = None

    @model_validator(mode="after")
    def _is_one_of_them(self) -> "ImageSource":
        if (self.chart is None) == (not self.command):
            raise ValueError("an image comes from a chart of a result or from a command: name one")
        return self


class AgentResult(_Named):
    """A named typed value the agent returns and keeps current. How it is drawn is the layout's."""

    type: ResultType
    # What it holds and what should change it, in plain words: what the agent judges by.
    description: str = ""
    # Of an image, where it comes from.
    source: ImageSource | None = None

    @model_validator(mode="after")
    def _an_image_has_a_source(self) -> "AgentResult":
        if (self.type == "image") != (self.source is not None):
            raise ValueError(
                f"the image {self.name!r} says where it comes from"
                if self.type == "image"
                else f"the result {self.name!r} is no image and has no source"
            )
        return self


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
        name="image",
        group="answer",
        shows="an image, with its caption",
        parameters=(_of("image"),),
    ),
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
            ("value", [QUESTION, RESULT, *(v.name for v in self.ask)]),
            ("result", [r.name for r in self.results]),
        ):
            if twice := named_twice(names):
                raise ValueError(f"the contract declares the {what} {twice} more than once")
        return self

    @model_validator(mode="after")
    def _charts_are_of_its_rows(self) -> "AgentContract":
        rows = {r.name for r in self.results if r.type == "rows"}
        for result in self.images():
            assert result.source is not None  # an image has one
            chart = result.source.chart
            if chart is not None and chart.result not in rows:
                raise ValueError(
                    f"the image {result.name!r} is a chart of {chart.result!r}, which is no result "
                    "of rows of the contract"
                )
        return self

    def images(self) -> list[AgentResult]:
        return [r for r in self.results if r.type == "image"]


def images_refusal(contract: AgentContract, commands: Iterable[str]) -> str | None:
    """Why an agent that uses ``commands`` cannot have the images of ``contract``, or None."""
    used = set(commands)
    for result in contract.images():
        command = result.source.command if result.source else None
        if command and command not in used:
            return f"the image {result.name!r} comes from the command {command!r}, which it does not use"
    return None


def settings_refusal(settings: Sequence[AgentSetting], contract: AgentContract) -> str | None:
    """Why ``settings`` cannot be those of an agent with ``contract``, or None when they can."""
    if twice := named_twice([s.name for s in settings]):
        return f"the setting {twice} is declared more than once"
    asked = {QUESTION, RESULT, *(v.name for v in contract.ask)}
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


def views_refusal(views: Sequence[View]) -> str | None:
    """Why ``views`` cannot be the views a page offers, or None when they can."""
    twice = named_twice(list(views))
    return f"names the view {twice} more than once" if twice else None


def views_offered(
    contract: AgentContract, layout: Sequence[LayoutBlock], views: Sequence[View]
) -> list[View]:
    """The views the agent's page offers, the one it opens in first: those it names, else Results
    and Chat for an agent with a result to keep current, and Chat alone for one that has none."""
    if views:
        return list(views)
    draws = any(_WIDGETS[b.widget].group == "answer" for b in layout)
    return ["results", "chat"] if contract.results or draws else ["chat"]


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


def _rows_named(rows: list[dict[str, Any]], path: str) -> tuple[Any, str]:
    """By its place, ``.0.total``, which follows whatever row is there; or by a value it holds,
    ``[region=east].total``, which follows that row wherever it stands. A row holds no units, so the
    unit is what the column's name ends in: ``growth_pct``, ``total_eur``, ``fiscal_year``."""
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
    words = re.findall(r"%|[A-Z]?[a-z]+|[A-Z]+", column)
    return found[0][column], words[-1] if words else ""


def _image_made(value: Any) -> dict[str, str]:
    refusal = "takes an image: its media type, its content in base64 and a caption in words"
    if not isinstance(value, Mapping) or value.keys() != set(IMAGE_COLUMNS):
        raise ValueError(refusal)
    if any(not isinstance(v, str) for v in value.values()):
        raise ValueError(refusal)
    if not value["media_type"].startswith("image/"):
        raise ValueError(f"{refusal}; {value['media_type']!r} is no type of image")
    return {column: value[column] for column in IMAGE_COLUMNS}


def image_of(rows: Any) -> dict[str, str] | None:
    """The image ``rows`` are, one row of :data:`IMAGE_COLUMNS`, or None when they are none."""
    if not isinstance(rows, list) or len(rows) != 1:
        return None
    try:
        return _image_made(rows[0])
    except ValueError:  # any other row of any other command
        return None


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


def _estimates_named(estimates: list[dict[str, Any]], path: str) -> tuple[Any, str]:
    start, _, rest = path.partition(".")
    name, dot, field = rest.partition(".")
    field = field if dot else "value"
    held = None if start else next((e for e in estimates if e["name"] == name), None)
    if held is None or field not in ("value", "unit", "low", "high", "basis"):
        raise LookupError("which is no estimate of it, nor the unit, low, high or basis of one")
    return held[field], held["unit"]


@dataclass(frozen=True)
class ResultKind:
    """What a type of result is: the widget a plain page draws it with; ``made``, its value checked
    (ValueError says what it takes); and ``named``, the value a text names by a path in it, with its
    unit (LookupError when there is none), or None for a type no text names a value of."""

    widget: str
    made: Callable[[Any], Any]
    named: Callable[[Any, str], tuple[Any, str]] | None = None


#: Every type of result, in one place. A further one is an entry here and in :data:`ResultType`,
#: and the widget that draws it.
RESULT_KINDS: dict[ResultType, ResultKind] = {
    "rows": ResultKind("table", _rows_made, _rows_named),
    "estimates": ResultKind("estimates", _estimates_made, _estimates_named),
    "text": ResultKind("text", _text_made),
    "image": ResultKind("image", _image_made),
}

#: How a text names the value it writes: ``{{result.estimate}}``, ``{{result.estimate.low}}``,
#: ``{{result[column=value].column}}``, or ``{{result.row.column}}`` with rows counted from 0. A
#: figure may be followed by one of :data:`FORMS`: ``{{result.estimate|millions}}``.
_REFERENCE = re.compile(r"\{\{(.*?)\}\}", re.DOTALL)

_SYMBOLS = "$€£¥₹"
_CURRENCIES = (
    "AED|AUD|BRL|CAD|CHF|CNY|CZK|DKK|EUR|GBP|HKD|HUF|IDR|ILS|INR|JPY|KRW|MXN|MYR|NOK|NZD|PHP|PLN|"
    "RON|SAR|SEK|SGD|THB|TRY|TWD|USD|VND|ZAR"
)
_PERCENT = ("%", "percent", "per cent", "percentage", "pct")


def _places(number: Decimal, unit: str) -> int:
    """The decimals the size and the unit of ``number`` call for: none from a thousand up, one for a
    percentage, else two; below 1, as many as three significant digits take, so that what is not
    zero never reads as zero."""
    size = abs(number)
    if size >= 1000 or not size:
        return 0
    if size < 1:
        return 2 - size.adjusted()
    return 1 if unit.lower() in _PERCENT else 2


def _to(number: Decimal, places: int) -> str:
    with localcontext(rounding=ROUND_HALF_UP):
        return f"{number:z,.{places}f}"


def _short(number: Decimal, unit: str) -> str:
    """``number`` with the decimals it calls for, less the zeros they end in."""
    written = _to(number, _places(number, unit))
    if "." not in written:
        return written
    whole, _, decimals = written.partition(".")
    decimals = decimals.rstrip("0")
    if decimals and (unit in tuple(_SYMBOLS) or re.fullmatch(_CURRENCIES, unit.upper())):
        decimals = decimals.ljust(2, "0")  # 12.50 EUR
    return f"{whole}.{decimals}" if decimals else whole


#: The forms a text may ask for a figure in. One that scales says so in words: 1.2 million.
FORMS: dict[str, Callable[[Decimal], str]] = {
    "whole": lambda n: _to(n, 0),
    "one decimal": lambda n: _to(n, 1),
    "thousands": lambda n: f"{_short(n.scaleb(-3), 'percent')} thousand",
    "millions": lambda n: f"{_short(n.scaleb(-6), 'percent')} million",
}


def _written(value: Any, unit: str, form: str | None) -> str:
    """``value`` as a text writes it for a person: a figure in ``form``, or rounded as its size and
    unit call for; a text, a date, a year and an identifier as they are."""
    if form is not None and form not in FORMS:
        raise LookupError(f"in the form {form!r}; the forms are {', '.join(FORMS)}")
    if isinstance(value, str | date) and form is None:
        return str(value)
    if isinstance(value, bool) or not isinstance(value, int | float | Decimal):
        raise LookupError("which holds no figure" + (" and no text" if form is None else ""))
    number = Decimal(str(value))
    if not number.is_finite():
        raise LookupError("which holds no figure")
    if form is not None:
        return FORMS[form](number)
    whole = number == number.to_integral_value()
    if whole and (unit.lower() == "id" or (unit.lower() == "year" and 1000 <= number <= 2999)):
        return f"{number:.0f}"
    return _short(number, unit)


# What makes the number before it an amount, whatever it looks like.
_SCALES = r"(?i:per ?cent|pct|hundred|thousand|million|billion|trillion|bn|mn|k|m)"
_AFTER = rf"%|[{_SYMBOLS}]|(?:{_SCALES}|{_CURRENCIES})(?!\w)"
_BEFORE = rf"(?:[{_SYMBOLS}]|\b(?:{_CURRENCIES}))"
#: A number written out: digits that do not continue a word, as those of Q4 and CO2 do.
_NUMBER = r"(?<![^\W\d_])(?<!\d)\d+(?:[.,:/-]?\d+)*"

_YEAR = r"(?:19|20)[0-9]{2}"
_MONTH = r"(?:0?[1-9]|1[0-2])"
_DAY = r"(?:0?[1-9]|[12][0-9]|3[01])"
_DAYS = rf"{_DAY}(?:st|nd|rd|th|\.)?(?:[-–]{_DAY}(?:st|nd|rd|th|\.)?)?"
_MONTH_NAME = (
    r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|June?|July?|Aug(?:ust)?|"
    r"Sept?(?:ember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\.?"
)
_TIME = r"[0-9]{2}:[0-9]{2}(?::[0-9]{2}(?:\.[0-9]+)?)?(?:Z|[+-][0-9]{2}:?[0-9]{2})?"
#: A date or a year, standing by itself: no part of a longer number, and without a sign.
_DATE = re.compile(
    r"(?<![\w\0])(?<!\d[.,:/'’–-])(?<!\W[+−-])(?<!^[+−-])(?:"
    + "|".join(
        (
            rf"{_YEAR}-(?:0[1-9]|1[0-2])-(?:0[1-9]|[12][0-9]|3[01])(?:[T ]{_TIME})?",
            rf"{_YEAR}/{_MONTH}/{_DAY}",
            rf"{_DAY}([./-]){_MONTH}\1{_YEAR}",
            rf"{_MONTH}([./-]){_DAY}\2{_YEAR}",
            rf"{_MONTH}/{_YEAR}",
            rf"{_DAYS}[ -](?:of )?{_MONTH_NAME}(?:,?[ -]{_YEAR})?",
            rf"{_MONTH_NAME} {_DAYS}(?:,? {_YEAR})?",
            rf"{_YEAR}[/–-](?:{_YEAR}|[0-9]{{2}})",
            rf"{_YEAR}(?:s|[ -]?[QH][1-4])?",
        )
    )
    + r")(?![\w\0])(?![.,:/'’–-]\d)"
)
#: The number of an item of a list, at the start of its line.
_LIST_NUMBER = re.compile(r"^[ \t>#*]*\(?\d{1,2}[.)](?=[\s*])", re.MULTILINE)


def answer_made(contract: AgentContract, given: Mapping[str, Any]) -> dict[str, Any]:
    """``given``, the value of each result by its name, as the answer that is kept.
    :class:`AnswerRefused` when it is not what ``contract`` declares.

    Beside a result that a text can name a value of (rows, estimates) a text is prose about it: each
    figure it writes names the result it comes from, and one that names none is refused. Years,
    dates and the numbers of a list are no figures. An agent whose results are all text has nothing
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
        units = {e["unit"] for n, t in declared.items() if t == "estimates" for e in made[n]}
        for name, type_ in declared.items():
            if type_ == "text":
                _refuse_unnamed_figures(name, made[name], units)
        answer_filled(contract, made)  # every reference is to a value that is there
    return made


def answer_filled(contract: AgentContract, answer: Mapping[str, Any]) -> dict[str, Any]:
    """``answer``, as :func:`answer_made` made it, with each value its texts name written in for a
    person: what a caller is given and a page draws. The results named keep their values in full."""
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


def _refuse_unnamed_figures(name: str, text: str, units: Iterable[str]) -> None:
    """``units`` are those of the answer's estimates: a number before one of them is an amount."""
    # A reference leaves a mark, so that what follows it does not read as the start of a line.
    written = _REFERENCE.sub("\0", text)
    if "{{" in written:
        raise AnswerRefused(f"the text {name!r} opens a reference with {{{{ and does not close it")
    after = "|".join((_AFTER, *(rf"{re.escape(u.strip())}(?!\w)" for u in units)))
    amount_after = re.compile(rf"\s?(?:{after})")

    def _unless_amount(m: re.Match[str]) -> str:
        before = m.string[max(0, m.start() - 5) : m.start()]  # a currency, written before it
        amount = amount_after.match(m.string, m.end()) or re.search(rf"{_BEFORE}\s?$", before)
        return m[0] if amount else " "

    written = re.sub(rf"\b({_CURRENCIES})(?=\d)", r"\1 ", written)  # USD5m
    written = _LIST_NUMBER.sub(" ", written)
    written = _DATE.sub(_unless_amount, written)
    figure = rf"(?:{_BEFORE}\s?)?{_NUMBER}(?:[^\W\d_]+|\s?(?:{after}))?"
    unnamed = dict.fromkeys(m[0] for m in re.finditer(figure, written))
    if unnamed:
        raise AnswerRefused(
            f"the text {name!r} writes {', '.join(unnamed)} without naming the result it comes "
            "from; write each of these as {{result.estimate}}, {{result[column=value].column}} "
            "or, for the row at a place whatever it is, {{result.0.column}}. It is rounded for "
            "reading; to choose how, add a form, as in {{result.estimate|millions}}: "
            f"{', '.join(FORMS)}. Years, dates and the numbers of a list are written as they are"
        )


def _named_value(
    text: str, reference: str, types: Mapping[str, ResultType], answer: Mapping[str, Any]
) -> str:
    """What ``reference`` in the text ``text`` stands for, written for a person."""
    # A "|" within the path, as in [region=a|b].total, has more of the path after it; a form has none.
    named_by, bar, asked = reference.rpartition("|")
    has_form = bool(bar) and not re.search(r"[.\[\]]", asked)
    place = named_by.rstrip() if has_form else reference
    # The path is what follows the result's name, from its first "." or "[".
    result = re.split(r"[.\[]", place, maxsplit=1)[0]
    path = place[len(result) :]
    named = RESULT_KINDS[types[result]].named if result in types else None
    try:
        if named is None:
            raise LookupError("which is no result a text can name a value of")
        return _written(*named(answer[result], path), asked.strip() if has_form else None)
    except LookupError as exc:
        raise AnswerRefused(f"the text {text!r} names {reference!r}, {exc.args[0]}") from exc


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
        # Where an image comes from is the definer's: a caller is given the image.
        "results": [r.model_dump(exclude={"source"}) for r in contract.returned()],
    }


def is_headless(agent: Mapping[str, Any]) -> bool:
    """Whether the stored ``agent`` has results and lays none of them out (REQ-2478): it has no
    page, and is called as a command or by another agent."""
    return bool(contract_of(agent).results) and not agent["layout"]


def _plain_layout(contract: AgentContract, settings: Sequence[AgentSetting]) -> list[LayoutBlock]:
    """The page of an agent that lays out none, drawn from its contract and settings; and what the
    form starts a layout with."""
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
    views: Sequence[View],
    domains: list[str],
    kept: Mapping[str, Any],
) -> dict[str, Any]:
    """The agent's page as whatever draws it reads it, for the person of :func:`describe`: each
    setting with its value, and the blocks, each with every parameter of its widget."""
    values = values_in_force(settings, domains, kept)
    return {
        "settings": [{**_typed(s, domains), "value": values[s.name]} for s in settings],
        "page": "own" if layout else "plain",
        "views": views_offered(contract, layout, views),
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
