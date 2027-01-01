# Copyright (c) 2026 Kenneth Stott
# Canary: 7d2b9f64-1c0e-4e55-8a3d-95f0b7c216aa
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An agent's contract, its settings and the layout of its page (REQ-2465): three parts, kept apart.

The contract is what it asks and the named typed results it returns, all that a caller is told. The
layout draws the results: a block draws one, and one may have several. All three are checked
whichever way the agent is saved, and travel with it. One that declares nothing takes a question and
answers in text. A person's own values for the settings they may set are kept for them.

A figure in the prose of an answer names the result it comes from and is written from it, for a
person to read; the result beside it keeps the full value. Years, dates and the numbers of a list are
no figures and stand as written.
"""

# Requirements: REQ-2465

from __future__ import annotations

import asyncio
import copy
import json
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from decimal import Decimal
from typing import Any, get_args

import pytest
import yaml
from pydantic import ValidationError
from sqlalchemy import insert, select

from provisa.agents import contract as parts
from provisa.agents.contract import QUERY_LANGUAGES, WIDGETS, AgentContract, value_refusal
from provisa.api.admin import agents_admin
from provisa.api.admin.env_rights import bound_rights
from provisa.api.errors import ApiError
from provisa.auth.models import public_visitor_id
from provisa.core.env_deploy import deploy_tree
from provisa.core.env_project import project
from provisa.core.models import Agent
from provisa.core.repositories import agent as agent_repo
from provisa.core.schema_org import agent_setting_values, agents
from provisa.nl.job import NlTarget
from provisa.security.rights import PUBLIC_ROLE
from tests.unit import test_agents_definition as definition
from tests.unit import test_apply_writes_org_naming as apply_tests
from tests.unit.test_admin_deletes_need_the_domain import plane  # noqa: F401
from tests.unit.test_agents_definition import _held, _request, _save, org  # noqa: F401
from tests.unit.test_apply_writes_org_naming import db, runtime  # noqa: F401


@pytest.fixture(autouse=True)
def _chooses_strict(monkeypatch):
    """A role that may choose it; one held to it is test_agents_ask_your_data.py's (REQ-603)."""
    monkeypatch.setattr("provisa.nl.runner.nl_may_bypass", lambda *_: True)


SETTINGS: list[dict[str, Any]] = [
    {"name": "within", "type": "domains", "setter": "person"},
    {
        "name": "strict",
        "type": "choice",
        "options": ["api", "sql_cypher", "any_join"],
        "default": "api",
        "setter": "person",
    },
    {
        "name": "languages",
        "type": "choices",
        "options": ["sql", "graphql"],
        "default": ["sql"],
        "setter": "person",
    },
    {"name": "rows", "type": "number", "default": 100, "setter": "definer"},
]
CONTRACT: dict[str, Any] = {
    "ask": [
        {"name": "as_of", "type": "date"},
        {"name": "region", "type": "choice", "options": ["east", "west"], "required": True},
    ],
    "results": [
        {"name": "sales", "type": "rows"},
        {"name": "outlook", "type": "estimates"},
        {"name": "summary", "type": "text"},
    ],
}
LAYOUT: list[dict[str, Any]] = [
    {"widget": "heading", "parameters": {"text": "Sales"}},
    {"widget": "question_box", "width": "half"},
    {"widget": "setting", "width": "half", "parameters": {"setting": "strict"}},
    # One result, drawn twice.
    {"widget": "table", "width": "half", "parameters": {"result": "sales"}},
    {"widget": "chart", "width": "half", "parameters": {"result": "sales"}},
    {"widget": "estimates", "parameters": {"result": "outlook", "basis": False}},
    {"widget": "text", "parameters": {"result": "summary"}},
    {"widget": "explanation", "parameters": {"expanded": True}},
    {"widget": "conversation"},
]
PARTS: dict[str, Any] = {"contract": CONTRACT, "settings": SETTINGS, "layout": LAYOUT}


def _agent(**changed: Any) -> Agent:
    held = {"name": "sales_desk", "domain_id": "sales", "roles": ["seller"], **PARTS, **changed}
    return Agent.model_validate(copy.deepcopy(held))


def _stored(**changed: Any) -> dict[str, Any]:
    """The three parts as an agent holds them."""
    return _agent(**changed).model_dump(include=set(PARTS))


def _parts_of(held: dict[str, Any] | None) -> dict[str, Any]:
    assert held is not None
    return {part: held[part] for part in PARTS}


# --- what is refused ------------------------------------------------------------------------------


def _setting(**changed: Any) -> dict[str, Any]:
    setting = {
        "name": "strict",
        "type": "choice",
        "options": ["api", "sql_cypher", "any_join"],
        "default": "api",
        "setter": "person",
    }
    return {"settings": [{**setting, **changed}], "layout": []}


def _block(widget: str, **parameters: Any) -> dict[str, Any]:
    return {"layout": [{"widget": widget, "parameters": parameters}]}


def _contract(**changed: Any) -> dict[str, Any]:
    return {"contract": {**CONTRACT, **changed}, "layout": []}


@pytest.mark.parametrize(
    ("changed", "reason"),
    [
        (_setting(name="Strict mode"), "Strict mode.*snake_case"),
        (_setting(type="colour"), "type"),
        (_setting(setter="anyone"), "setter"),
        (_setting(default=None), "'strict' needs a default"),
        (
            _setting(name="loud", type="boolean", options=[], default="yes"),
            "'loud' takes true or false",
        ),
        (_setting(name="loud", options=[], default="a"), "'loud'.*needs its options"),
        (_setting(name="loud", type="boolean", default=True), "'loud'.*takes no options"),
        (_setting(type="text", options=[], default="yes"), "is a choice"),
        (_setting(options=["api", "anything"]), "anything|api, sql_cypher"),
        (_setting(name="tone", options=["a", "a"], default="a"), "each once"),
        (_setting(name="tone", options=["a"], default="b"), "takes one of 'a'"),
        (
            _setting(name="within", type="domains", options=[], default=["sales"]),
            "'within' takes no default",
        ),
        ({"settings": [SETTINGS[1]] * 2}, "setting strict is declared more than once"),
        # A setting the person may change is an argument of a call, beside the values asked for.
        (_setting(name="as_of"), "setting as_of has the name of a value"),
        (_setting(name="question"), "setting question has the name of a value"),
        (_contract(ask=[{"name": "question", "type": "text"}]), "value question more than once"),
        (_contract(results=[{"name": "a", "type": "video"}]), "type"),
        (_contract(results=[{"name": "a", "type": "chart"}]), "type"),
        (_contract(results=[{"name": "a", "type": "text"}] * 2), "result a more than once"),
        (_block("carousel"), r"block 1 \(carousel\) is no widget"),
        (_block("setting", setting="tone"), r"\(setting\) names the setting 'tone'"),
        (_block("setting"), r"\(setting\) needs its 'setting'"),
        (_block("table", result="profit"), r"\(table\) names the result 'profit'"),
        (_block("table"), r"\(table\) needs its 'result'"),
        (_block("chart", result="summary"), r"\(chart\) draws a result of type rows.*is text"),
        (_block("estimates", result="sales"), r"\(estimates\) draws a result of type estimates"),
        (_block("heading", text=" "), r"\(heading\) parameter 'text' is empty"),
        (_block("heading", text=4), r"\(heading\) parameter 'text' takes text"),
        (_block("conversation", place="left"), r"parameter 'place' takes one of"),
        (_block("domains", colour="red"), r"\(domains\) has no parameter 'colour'"),
        ({"layout": [{"widget": "domains", "width": "quarter"}]}, "width"),
        # The contract holds nothing but what is asked and returned.
        (_contract(settings=SETTINGS), "contract.settings"),
        (_contract(layout=LAYOUT), "contract.layout"),
        (_contract(code="<App/>"), "code"),
        # The view is named Results for every agent.
        ({"view_name": "Dashboard"}, "view_name"),
    ],
)
def test_parts_that_do_not_hold_together_are_refused_saying_why(changed, reason):
    with pytest.raises(ValidationError, match=f"(?s){reason}"):
        _agent(**changed)


def test_one_result_may_be_drawn_by_several_blocks():
    drawn = [b.widget for b in _agent().layout if b.parameters.get("result") == "sales"]
    assert drawn == ["table", "chart"]


@pytest.mark.parametrize(
    ("type_", "good", "bad"),
    [
        ("text", ["", "a"], [1, None]),
        ("number", [1, 0.5], [True, "1", float("nan"), float("inf")]),
        ("boolean", [True, False], [0, "true"]),
        ("date", ["2026-12-25"], ["20261225", "2026-02-30", 7]),
        ("choice", ["a"], ["c", ["a"]]),
        ("choices", [[], ["a", "b"]], ["a", ["c"], ["a", "a"], [["a"]]]),
        ("domains", [[], ["sales"]], [["finance"], "sales"]),
    ],
)
def test_a_value_is_held_to_its_type(type_, good, bad):
    for value in good:
        assert value_refusal(type_, value, ["a", "b"], ["sales"]) is None, value
    for value in bad:
        assert value_refusal(type_, value, ["a", "b"], ["sales"]) is not None, value


def test_a_date_written_without_quotes_in_yaml_is_kept_as_written():
    written = yaml.safe_load("{name: since, type: date, default: 2026-12-25, setter: person}")
    [setting] = _agent(settings=[written], layout=[]).settings
    assert setting.default == "2026-12-25"
    with pytest.raises(ValidationError, match="takes a date"):
        _agent(settings=[{**written, "default": yaml.safe_load("2026-12-25 10:00:00")}], layout=[])


async def test_refused_parts_save_nothing_and_say_which_block(org):  # noqa: F811
    with pytest.raises(ApiError) as refused:
        await _save("sales_steward", **{**PARTS, **_block("table", result="profit")})
    assert (refused.value.status_code, refused.value.code) == (422, "agents.invalid")
    assert "layout block 1 (table) names the result 'profit'" in refused.value.params["reason"]
    with pytest.raises(ApiError) as refused:
        await _save("sales_steward", settings=[{"name": "strict"}])
    assert "settings.0.setter" in refused.value.params["reason"]
    assert await _held(org) is None


# --- an answer ------------------------------------------------------------------------------------

ROWS = [{"region": "east", "total": 1200.5}, {"region": "west 3", "total": 80}]
OUTLOOK = [{"name": "next_quarter", "value": 1300, "unit": "EUR", "low": 1100, "high": 1500}]


def _made(summary: str, /, **changed: Any) -> dict[str, Any]:
    given = {"sales": ROWS, "outlook": OUTLOOK, "summary": summary, **changed}
    return parts.answer_made(AgentContract.model_validate(CONTRACT), given)


def _filled(answer: dict[str, Any]) -> dict[str, Any]:
    return parts.answer_filled(AgentContract.model_validate(CONTRACT), answer)


def test_the_numbers_of_a_text_are_written_from_the_results_they_name():
    answer = _filled(
        _made(
            "{{sales.0.region}} sold {{sales.0.total}} in Q4 and {{ sales.1.region }} the rest. "
            "Expect {{outlook.next_quarter}} {{outlook.next_quarter.unit}}, from "
            "{{outlook.next_quarter.low}} to {{outlook.next_quarter.high}}."
        )
    )
    assert answer["summary"] == (
        "east sold 1,201 in Q4 and west 3 the rest. Expect 1,300 EUR, from 1,100 to 1,500."
    )
    # What a caller reads beside the text is the value in full.
    assert answer["sales"] == ROWS
    assert answer["outlook"] == [{**OUTLOOK[0], "basis": None}]


def test_a_text_is_written_again_when_the_result_it_names_changes():
    kept = _made("East sold {{sales[region=east].total}}; the first is {{sales.0.region}}.")
    assert _filled(kept)["summary"] == "East sold 1,201; the first is east."
    # East is followed to where it now stands, and the first row is whichever is first.
    again = _made(kept["summary"], sales=[ROWS[1], {"region": "east", "total": 7}])
    assert _filled(again)["summary"] == "East sold 7; the first is west 3."
    for rows, picked in (([ROWS[1]], 0), ([ROWS[0]] * 2, 2)):
        with pytest.raises(parts.AnswerRefused, match=f"picks {picked} rows of it"):
            _made(kept["summary"], sales=rows)
    with pytest.raises(parts.AnswerRefused, match=r"'sales\.0\.total'.*no row"):
        _made("The first sold {{sales.0.total}}.", sales=[])


@pytest.mark.parametrize(
    ("summary", "named"),
    [
        ("East sold 1200.5.", "1200.5"),
        ("East sold {{sales.0.total}}, up 12%.", "12%"),
        ("It sold €1,200 and 5m more, 5m in all.", "€1,200, 5m"),
        ("It sold USD5m and 7 EUR.", "USD 5m, 7 EUR"),
        # Beside what is no figure, only the figures are named.
        ("1. In 2026 it sold 40.\n2. On 2026-12-25, 12.5 percent.", "40, 12.5 percent"),
        ("1. 5 customers", "5"),
        # What looks like a year or a date and is an amount.
        ("It sold €2026.", "€2026"),
        ("It sold USD 2000.", "USD 2000"),
        ("It sold 2000 EUR.", "2000 EUR"),
        ("It sold 2000 tonnes.", "2000 tonnes"),
        ("It grew 2026%.", "2026%"),
        ("It sold 2000 million.", "2000 million"),
        ("It sold 2000kg.", "2000kg"),
        ("It fell by -2000.", "2000"),
        ("It sold 2,026.", "2,026"),
        ("It sold 2026.5.", "2026.5"),
        ("It sold 12026.", "12026"),
        ("It sold 1850.", "1850"),
        ("In March 12% left.", "12%"),
        ("In May 12.5 left.", "12.5"),
        ("On 2026-13-45 it grew.", "2026-13-45"),
        ("It won 3/4 of them.", "3/4"),
        # A figure a reference stands before is no number of a list.
        ("{{sales.0.total}} 12. Next", "12"),
    ],
)
def test_a_figure_that_names_no_result_is_refused_and_said_so(summary, named):
    outlook = [*OUTLOOK, {"name": "volume", "value": 9, "unit": "tonnes"}]
    with pytest.raises(
        parts.AnswerRefused,
        match=f"text 'summary' writes {re.escape(named)} without naming the result",
    ):
        _made(summary, outlook=outlook)


@pytest.mark.parametrize(
    "summary",
    [
        "In 2026 it grew, as in 2025-2026, 2025/26, FY2024, 2026Q4 and the 1990s.",
        "From 2024–2026, mid-2026 and **2026**.",
        "On 2026-12-25, at 2026-12-25T10:00:30Z and by 2026-12.",
        "On 25/12/2026, 12/25/2026, 25.12.2026 and 2026/12/25.",
        "On 25 December 2026, December 25, 2026, Dec 25, 3-5 May, the 1st of June and 25-Dec-2026.",
        "1. East\n2) West\n  (3) North\n**4.** South\n## 10. The rest",
    ],
)
def test_years_dates_and_the_numbers_of_a_list_stand_as_written(summary):
    assert _filled(_made(summary))["summary"] == summary


@pytest.mark.parametrize(
    ("value", "unit", "written"),
    [
        (1234567.89, "EUR", "1,234,568"),
        (-1234567.89, "EUR", "-1,234,568"),
        (12.4321, "percent", "12.4"),
        (12.0, "%", "12"),
        (0.4567, "percent", "0.457"),
        (19.99, "EUR", "19.99"),
        (12.5, "EUR", "12.50"),
        (12.5, "tonnes", "12.5"),
        (3.14159, "tonnes", "3.14"),
        (999.996, "EUR", "1,000"),
        (0.00012345, "tonnes", "0.000123"),
        (0, "EUR", "0"),
        (-0.0, "EUR", "0"),
        (10**30, "EUR", "1" + ",000" * 10),
        (2031, "year", "2031"),
        (2031.0, "year", "2031"),
        (2031, "years", "2,031"),
    ],
)
def test_a_figure_is_rounded_as_its_size_and_unit_call_for(value, unit, written):
    answer = _made("{{outlook.a}}", outlook=[{"name": "a", "value": value, "unit": unit}])
    assert _filled(answer)["summary"] == written
    assert _filled(answer)["outlook"][0]["value"] == value


@pytest.mark.parametrize(
    ("column", "value", "written"),
    [
        ("total", Decimal("1234567.891"), "1,234,568"),
        ("total_eur", Decimal("12.50"), "12.50"),
        ("growth_pct", 12.4321, "12.4"),
        ("fiscal_year", 2026, "2026"),
        ("fiscalYear", 2026, "2026"),
        ("orders_last_year", 1234567, "1,234,567"),
        ("order_id", 1234567, "1234567"),
        ("day", date(2026, 12, 25), "2026-12-25"),
        ("code", "1234567", "1234567"),
    ],
)
def test_a_figure_of_a_row_has_the_unit_its_column_ends_in(column, value, written):
    answer = _filled(_made(f"{{{{sales.0.{column}}}}}", sales=[{column: value}]))
    assert answer["summary"] == written
    assert answer["sales"] == [{column: value}]


@pytest.mark.parametrize(
    ("form", "value", "written"),
    [
        ("whole", 12.5, "13"),
        ("whole", -0.4, "0"),
        ("one decimal", 1234567.89, "1,234,567.9"),
        ("one decimal", 80, "80.0"),
        ("thousands", 1234567.89, "1,235 thousand"),
        ("thousands", 12345, "12.3 thousand"),
        ("millions", 1234567.89, "1.2 million"),
        ("millions", 12345, "0.0123 million"),
        (" millions ", 3000000, "3 million"),
    ],
)
def test_a_text_asks_for_the_form_of_a_figure(form, value, written):
    rows = [{"region": "a|b", "total": value}]
    for row in ("[region=a|b]", ".0"):
        answer = _made(f"{{{{sales{row}.total|{form}}}}}", sales=rows)
        assert _filled(answer)["summary"] == written
        assert _filled(answer)["sales"] == rows


@pytest.mark.parametrize(
    ("reference", "reason"),
    [
        ("sales.0.total|billions", "in the form 'billions'.*whole, one decimal, thousands, mill"),
        ("sales.0.total|", "in the form ''"),
        ("sales.0.region|whole", "holds no figure"),
        ("sales.0.bad", "holds no figure"),
    ],
)
def test_a_form_that_is_none_and_a_value_that_is_no_figure_are_refused(reference, reason):
    rows = [{"region": "east", "total": 1, "bad": float("nan")}]
    with pytest.raises(parts.AnswerRefused, match=f"names '{re.escape(reference)}'.*{reason}"):
        _made(f"It is {{{{{reference}}}}}.", sales=rows)


def test_a_refused_text_is_told_how_to_write_a_figure():
    with pytest.raises(parts.AnswerRefused) as refused:
        _made("It sold 40.")
    for told in ("{{sales.0.column}}", "{{sales[column=value].column|millions}}", *parts.FORMS):
        assert told in str(refused.value)


@pytest.mark.parametrize(
    ("reference", "told"),
    [
        ("sales.0.count", "its columns are region, total"),
        ("result.0.total", "those are sales, outlook"),
    ],
)
def test_a_reference_to_nothing_is_told_what_there_is(reference, told):
    with pytest.raises(parts.AnswerRefused, match=told):
        _made(f"It sold {{{{{reference}}}}}.")


@pytest.mark.parametrize(
    "reference",
    [
        "profit.0.total",
        "summary",
        "sales",
        "sales.2.total",
        "sales.-1.total",
        "sales[region=north].total",
        "sales[area=east].total",
        "sales[region=east].profit",
        "sales[region=east]",
        "outlook[name=next_quarter].value",
        "sales.0.profit",
        "sales.0.note",
        "outlook.next_year",
        "outlook.next_quarter.basis",
        "outlook.next_quarter.name",
    ],
)
def test_a_reference_to_nothing_is_refused_by_name(reference):
    rows = [{**r, "note": None} for r in ROWS]
    with pytest.raises(parts.AnswerRefused, match=re.escape(f"names '{reference}', which")):
        _made(f"It is {{{{{reference}}}}}.", sales=rows)


def test_a_reference_left_open_is_refused():
    with pytest.raises(parts.AnswerRefused, match="does not close it"):
        _made("East sold {{outlook.next_quarter")


@pytest.mark.parametrize(
    ("changed", "reason"),
    [
        ({"profit": []}, "no result 'profit'"),
        ({"summary": 4}, "'summary' takes text"),
        ({"sales": "none"}, "'sales' takes a list of rows"),
        ({"sales": [["east", 1]]}, "'sales' takes rows"),
        ({"sales": [{"a": 1}, {"b": 1}]}, "all of the same columns"),
        ({"outlook": [{"name": "x", "value": 1}]}, "'outlook'.*unit"),
        ({"outlook": [{"name": "x", "value": "1", "unit": "EUR"}]}, "takes a number"),
        ({"outlook": [{"name": "x", "value": 1, "unit": " "}]}, "needs its unit"),
        ({"outlook": [{"name": "x", "value": 1, "unit": "EUR", "low": 0}]}, "both its ends"),
        (
            {"outlook": [{"name": "x", "value": 9, "unit": "EUR", "low": 0, "high": 2}]},
            "outside its own range",
        ),
        ({"outlook": OUTLOOK * 2}, "estimate next_quarter more than once"),
    ],
)
def test_a_value_that_is_not_its_result_is_refused(changed, reason):
    with pytest.raises(parts.AnswerRefused, match=f"(?s){reason}"):
        _made("Good.", **changed)


def test_an_answer_holds_every_result():
    with pytest.raises(parts.AnswerRefused, match="lacks its result 'sales'"):
        parts.answer_made(AgentContract.model_validate(CONTRACT), {"summary": "Good."})


def test_the_text_of_an_agent_with_no_other_result_stands_as_written():
    said = {"answer": "There are 42 of them, written {{so}}."}
    made = parts.answer_made(AgentContract(), said)
    assert parts.answer_filled(AgentContract(), made) == said


# --- the widgets ----------------------------------------------------------------------------------


def test_the_widget_list_is_whole():
    names = [w.name for w in WIDGETS]
    assert len(set(names)) == len(names)
    by_name = {w.name: w for w in WIDGETS}
    assert set(parts.RESULT_KINDS) == set(get_args(parts.ResultType))
    for type_, kind in parts.RESULT_KINDS.items():
        # A widget draws its result, or (a data widget, REQ-2465) a source of its own instead.
        widget = by_name[kind.widget]
        drawn = [p for p in widget.parameters if p.required or p.name in widget.drawn_from]
        assert [p.result_type for p in drawn if p.type == "result"] == [type_]
    # What names a part of the agent or of its page, and a filter's typed default, has no default
    # of a type of value.
    named = ("setting", "result", "source", "value", "filters", "list", "typed")
    for widget in WIDGETS:
        assert set(widget.drawn_from) <= {p.name for p in widget.parameters}
        for p in widget.parameters:
            typed = p.type not in named
            assert p.required or not typed or value_refusal(p.type, p.default, p.options) is None
            assert (p.type == "result") == (p.result_type is not None)


def test_the_queries_widget_offers_the_languages_queries_are_written_in():
    assert set(QUERY_LANGUAGES) == set(get_args(NlTarget))


async def test_the_widget_list_is_published_to_a_person(org):  # noqa: F811
    listed = (await agents_admin.list_widgets(_request("seller")))["widgets"]
    assert [w["name"] for w in listed] == [w.name for w in WIDGETS]
    assert json.loads(json.dumps(listed)) == listed
    with pytest.raises(ApiError) as refused:
        await agents_admin.list_widgets(_request(PUBLIC_ROLE, public_visitor_id("acme")))
    assert refused.value.code == "auth.required"


# --- what is read ---------------------------------------------------------------------------------


async def _told(request: Any = None) -> dict[str, Any]:
    return await agents_admin.get_contract(request or _request("seller"), "sales_desk")


async def _page(request: Any = None) -> dict[str, Any]:
    return await agents_admin.get_page(request or _request("seller"), "sales_desk")


async def test_one_that_declares_nothing_takes_a_question_and_answers_in_text(org):  # noqa: F811
    await _save("sales_steward")
    told = await _told()
    assert [(v["name"], v["type"], v["required"]) for v in told["ask"]] == [
        ("question", "text", True)
    ]
    assert told["results"] == [{"name": "answer", "type": "text", "description": ""}]
    page = await _page()
    assert (page["settings"], page["page"]) == ([], "plain")
    assert [b["widget"] for b in page["layout"]] == ["question_box", "text", "conversation"]
    # Its page may still be laid out, from the text it answers in.
    await _save("sales_steward", **_block("text", result="answer"))


async def test_an_agent_saved_before_it_had_these_parts_still_reads(org):  # noqa: F811
    async with org.acquire() as conn:
        await conn.execute_core(
            insert(agents).values(name="sales_desk", domain_id="sales", roles=["seller"])
        )
    assert (await _told())["results"] == [{"name": "answer", "type": "text", "description": ""}]
    assert (await _page())["page"] == "plain"


async def test_a_plain_page_is_drawn_from_the_contract_and_is_itself_a_layout(org):  # noqa: F811
    """What the form starts a layout with. Saved without one, the agent has no page (REQ-2478)."""
    parts = {**PARTS, "layout": []}
    await _save("sales_steward", **parts)
    with pytest.raises(ApiError) as none:
        await _page()
    assert (none.value.status_code, none.value.code) == (404, "agents.no_page")
    body = agents_admin.AgentBody(domain_id="sales", roles=["seller"], **parts)
    page = (await agents_admin.preview_page(_request("sales_steward"), "sales_desk", body))["page"]
    assert page["page"] == "plain"
    assert [(b["widget"], b["parameters"].get("setting")) for b in page["layout"][:3]] == [
        ("setting", "within"),
        ("setting", "strict"),
        ("setting", "languages"),
    ]
    assert [(b["widget"], b["parameters"].get("result")) for b in page["layout"][3:]] == [
        ("question_box", None),
        ("table", "sales"),
        ("estimates", "outlook"),
        ("text", "summary"),
        ("conversation", None),
    ]
    await _save("sales_steward", **{**PARTS, "layout": page["layout"]})


async def test_the_page_beside_the_form_is_the_page_once_saved_and_nothing_is_kept(org):  # noqa: F811
    async def _seen(role="sales_steward", **changed):
        body = agents_admin.AgentBody(domain_id="sales", roles=["seller"], **{**PARTS, **changed})
        return await agents_admin.preview_page(_request(role), "sales_desk", body)

    # Saved with no layout it has no page: the test above reads the one its form starts from.
    for changed in ({}, {"views": ["chat"]}):
        seen = await _seen(**changed)
        if not changed:
            assert await _held(org) is None  # asked before anything is saved
        await _save("sales_steward", **{**PARTS, **changed})
        page = await _page(_request("seller"))
        assert seen["page"]["layout"] == page["layout"]
        assert (seen["page"]["views"], seen["page"]["page"]) == (page["views"], page["page"])
        assert [v["name"] for v in seen["contract"]["ask"]] == [
            v["name"] for v in (await _told())["ask"]
        ]
    with pytest.raises(ApiError) as refused:
        await _seen(layout=[{"widget": "table", "parameters": {"result": "profit"}}])
    assert (refused.value.code, "profit" in str(refused.value)) == ("agents.invalid", True)
    with pytest.raises(ApiError):
        await _seen(role="seller")


async def test_a_caller_is_told_what_a_call_takes_and_its_results_and_nothing_else(org):  # noqa: F811
    await _save("sales_steward", **PARTS)
    await _set("u1", strict="any_join")
    told = await _told()
    assert told.keys() == {"ask", "results"}
    assert told["results"] == [{**r, "description": ""} for r in CONTRACT["results"]]
    # What the person may set is an argument that may be left out; what the definer sets is not one.
    assert [(v["name"], v["required"], v["default"]) for v in told["ask"]] == [
        ("question", True, None),
        ("as_of", False, None),
        ("region", True, None),
        ("within", False, ["sales"]),
        ("strict", False, "any_join"),
        ("languages", False, ["sql"]),
    ]
    # The agent names sales and finance; seller reaches sales alone.
    assert told["ask"][3]["options"] == ["sales"]


async def test_the_page_says_which_views_it_offers_and_which_it_opens_in(org):  # noqa: F811
    await _save("sales_steward")
    assert (await _page())["views"] == ["chat"]  # nothing declared to keep up to date
    await _save("sales_steward", **PARTS)
    assert (await _page())["views"] == ["results", "chat"]
    for views in (["chat", "results"], ["results"], ["chat"]):
        await _save("sales_steward", **PARTS, views=views)
        assert (await _page())["views"] == views
    for wrong in (["chat", "chat"], ["dashboard"]):
        with pytest.raises(ApiError) as refused:
            await _save("sales_steward", **PARTS, views=wrong)
        assert refused.value.code == "agents.invalid"


async def test_a_change_of_the_layout_alone_changes_nothing_a_caller_is_told(org):  # noqa: F811
    await _save("sales_steward", **PARTS)
    told, held = await _told(), await _held(org)
    await _save("sales_steward", **{**PARTS, "layout": LAYOUT[:4]})
    changed = await _held(org)
    assert held is not None and changed is not None
    assert {part for part in held if held[part] != changed[part]} == {"layout"}
    assert await _told() == told


async def test_the_page_is_whole_and_narrowed_to_the_person(org):  # noqa: F811
    await _save("sales_steward", **PARTS)
    page = await _page()
    assert page["page"] == "own"
    assert page["layout"][1] == {
        "widget": "question_box",
        "width": "half",
        "parameters": {"placeholder": ""},
    }
    assert page["layout"][5]["parameters"] == {"result": "outlook", "range": True, "basis": False}
    within = page["settings"][0]
    assert (within["options"], within["default"], within["value"]) == (["sales"],) * 3
    assert {s["name"]: s["value"] for s in page["settings"]} == {
        "within": ["sales"],
        "strict": "api",
        "languages": ["sql"],
        "rows": 100,
    }


async def test_a_role_not_granted_it_reads_and_sets_nothing_of_it(org):  # noqa: F811
    await _save("sales_steward", **PARTS)
    body = agents_admin.SettingValuesBody(values={"strict": "any_join"})
    for request, code in (
        (_request("outsider"), "agents.not_found"),
        (_request(PUBLIC_ROLE, public_visitor_id("acme")), "auth.required"),
    ):
        for asked in (
            _told(request),
            _page(request),
            agents_admin.save_setting_values(request, "sales_desk", body),
        ):
            with pytest.raises(ApiError) as refused:
                await asked
            assert refused.value.code == code


# --- a person's own values ------------------------------------------------------------------------


async def _set(user: str, **values: Any) -> dict[str, Any]:
    body = agents_admin.SettingValuesBody(values=values)
    told = await agents_admin.save_setting_values(_request("seller", user), "sales_desk", body)
    return {s["name"]: s["value"] for s in told["settings"]}


async def _values(user: str) -> dict[str, Any]:
    told = await _page(_request("seller", user))
    return {s["name"]: s["value"] for s in told["settings"]}


async def test_a_persons_values_are_kept_for_them_alone(org):  # noqa: F811
    await _save("sales_steward", **PARTS)
    defaults = await _values("ann")
    assert await _set("ann", strict="any_join", languages=["graphql"]) == {
        **defaults,
        "strict": "any_join",
        "languages": ["graphql"],
    }
    assert await _values("ann") == {**defaults, "strict": "any_join", "languages": ["graphql"]}
    assert await _values("bob") == defaults
    # The values sent are all of them: one left out goes back to its default.
    await _set("ann", strict="any_join")
    assert await _values("ann") == {**defaults, "strict": "any_join"}
    held = await _held(org)
    assert _parts_of(held) == _stored()


@pytest.mark.parametrize(
    ("values", "reason"),
    [
        ({"rows": 5}, "is set by whoever defines the agent"),
        ({"tone": "dry"}, "is not a setting of this agent"),
        ({"strict": "no"}, "takes one of"),
        ({"languages": ["cypher"]}, "takes a list of options"),
        ({"within": ["finance"]}, "takes a list of the agent's domains"),
    ],
)
async def test_a_value_they_may_not_set_is_refused_and_none_is_saved(
    org,  # noqa: F811
    values,
    reason,
):
    await _save("sales_steward", **PARTS)
    before = await _set("ann", strict="any_join")
    with pytest.raises(ApiError) as refused:
        await _set("ann", **{"strict": "api", **values})
    assert (refused.value.status_code, refused.value.code) == (422, "agents.setting_refused")
    assert refused.value.params["setting"] == next(iter(values))
    assert reason in refused.value.params["reason"]
    assert await _values("ann") == before


async def test_a_kept_value_the_agent_no_longer_takes_is_not_in_force(org):  # noqa: F811
    await _save("sales_steward", **PARTS)
    await _set("ann", strict="any_join", languages=["graphql"])
    changed = copy.deepcopy(SETTINGS)
    changed[1]["setter"] = "definer"
    changed[2]["options"] = ["sql"]
    await _save("sales_steward", **{**PARTS, "settings": changed})
    values = await _values("ann")
    assert (values["strict"], values["languages"]) == ("api", ["sql"])


async def test_a_kept_list_of_domains_is_what_of_it_they_are_still_offered(org):  # noqa: F811
    await _save("sales_steward", **PARTS)
    async with org.acquire() as conn:
        await agent_repo.keep_values(conn, "sales_desk", "ann", {"within": ["sales", "finance"]})
        await agent_repo.keep_values(conn, "sales_desk", "bob", {"within": ["finance"]})
    assert (await _values("ann"))["within"] == ["sales"]
    assert (await _values("bob"))["within"] == []


async def test_two_saves_of_one_person_at_once_both_succeed(org):  # noqa: F811
    await _save("sales_steward", **PARTS)

    async def _second() -> None:
        async with org.acquire() as conn, conn.transaction():
            await agent_repo.keep_values(conn, "sales_desk", "ann", {"strict": "api"})

    # A statement runs on its caller's thread, so the save that waits is on a thread of its own.
    with ThreadPoolExecutor(1) as pool:
        async with org.acquire() as conn, conn.transaction():
            await agent_repo.keep_values(conn, "sales_desk", "ann", {"strict": "any_join"})
            later = pool.submit(asyncio.run, _second())
            with pytest.raises(TimeoutError):
                later.result(0.5)  # it waits on the first, which has not committed
        later.result(30)
    assert (await _values("ann"))["strict"] == "api"


async def test_deleting_the_agent_takes_the_values_kept_for_it(org):  # noqa: F811
    await _save("sales_steward", **PARTS)
    await _set("ann", strict="any_join")
    await agents_admin.delete_definition(_request("sales_steward"), "sales_desk")
    async with org.acquire() as conn:
        assert (await conn.execute_core(select(agent_setting_values))).fetchall() == []


# --- where it travels -----------------------------------------------------------------------------


def _config() -> dict[str, Any]:
    raw = definition._config()
    raw["agents"][0] |= copy.deepcopy(PARTS)
    return raw


async def test_a_configuration_carries_it(control_plane, monkeypatch):
    from provisa.core.config_loader import apply_config, parse_config_dict
    from provisa.core.store_config import store_model, with_store_model
    from tests.unit.test_column_rules_in_config import _store

    raw = _config()
    async with _store(control_plane, monkeypatch) as conn:
        await apply_config(parse_config_dict(raw), conn)
        held = await agent_repo.get(conn, "sales_desk")
        assert _parts_of(held) == _stored()
        model = await store_model(conn)
        [written] = model["agents"]
        assert Agent.model_validate(written).model_dump() == held
        await apply_config(parse_config_dict(with_store_model(raw, model)), conn)
        assert await agent_repo.get(conn, "sales_desk") == held


async def test_a_deploy_carries_it_and_leaves_each_persons_values(control_plane, monkeypatch):
    from provisa.core.config_loader import apply_config, parse_config_dict
    from tests.unit.test_column_rules_in_config import _store

    async with _store(control_plane, monkeypatch) as conn:
        await apply_config(parse_config_dict(_config()), conn)
        tree = await project(conn, definition.SCHEMA)
        await agent_repo.keep_values(conn, "sales_desk", "ann", {"strict": "any_join"})
        # A person's values are not the model's.
        assert await project(conn, definition.SCHEMA) == tree
    target = control_plane.org()  # the same store: a deploy clears its agents and writes them again
    definition._serve_roles(monkeypatch)
    right = agents_admin.agent_change_right(bound_rights(_request("sales_steward")))
    for strict in ("any_join", "api"):  # deployed, then deployed again with the agent changed
        tree["agents/sales_desk.yaml"]["settings"][1]["default"] = strict
        await deploy_tree(
            target, "default", None, copy.deepcopy(tree), ref="test", agent_right=right
        )
        async with target.acquire() as conn:
            held = await agent_repo.get(conn, "sales_desk")
            assert held is not None
            assert held["settings"][1]["default"] == strict
            assert held["layout"] == _stored()["layout"]
            assert await agent_repo.kept_values(conn, "sales_desk", "ann") == {"strict": "any_join"}


@pytest.mark.parametrize(
    ("saved", "may_bypass", "in_force"),
    [(True, True, "api"), (False, True, "any_join"), (False, False, "sql_cypher")],
)
async def test_what_a_person_kept_of_strict_is_the_choice_it_became(
    control_plane, monkeypatch, saved, may_bypass, in_force
):
    """REQ-603: their own on or off is read as they meant it, never dropped for the agent's."""
    from provisa.agents.contract import settings_for, settings_of, values_in_force
    from provisa.core.config_loader import apply_config, parse_config_dict
    from tests.unit.test_column_rules_in_config import _store

    async with _store(control_plane, monkeypatch) as conn:
        await apply_config(parse_config_dict(_config()), conn)
        await agent_repo.keep_values(conn, "sales_desk", "ann", {"strict": saved})
        held = await agent_repo.get(conn, "sales_desk")
        kept = await agent_repo.kept_values(conn, "sales_desk", "ann")
    settings = settings_for(settings_of(held), may_bypass)
    strict = next(s for s in settings if s.name == "strict")
    other = "sql_cypher" if in_force == "api" else "api"  # the agent's own is another
    settings[settings.index(strict)] = strict.model_copy(
        update={"default": other, "setter": "person"}
    )
    assert values_in_force(settings, ["sales"], kept, {})["strict"] == in_force


async def test_a_deploy_of_parts_that_do_not_hold_together_is_refused(control_plane, monkeypatch):
    from provisa.core.config_loader import apply_config, parse_config_dict
    from provisa.core.env_deploy import DeployError
    from tests.unit.test_column_rules_in_config import _store

    async with _store(control_plane, monkeypatch) as conn:
        await apply_config(parse_config_dict(_config()), conn)
        tree = await project(conn, definition.SCHEMA)
    tree["agents/sales_desk.yaml"]["layout"][3]["parameters"]["result"] = "profit"
    definition._serve_roles(monkeypatch)
    right = agents_admin.agent_change_right(bound_rights(_request("sales_steward")))
    with pytest.raises(DeployError, match="names the result 'profit'"):
        await deploy_tree(control_plane.org(), "default", None, tree, ref="test", agent_right=right)


async def test_an_import_shows_it_before_it_is_saved(
    runtime,  # noqa: F811
    db,  # noqa: F811
    monkeypatch,
    tmp_path,
):
    definition._acts_as(runtime, monkeypatch, "sales_steward")
    answer = await apply_tests._dry_run(yaml.dump(_config()), monkeypatch, tmp_path)
    [shown] = answer.dry_run.agents
    assert _parts_of(shown.model_dump()) == _stored()
