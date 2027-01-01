# Copyright (c) 2026 Kenneth Stott
# Canary: 5c9d1e27-3a84-4b6f-8e02-7f1b4a9c3d68
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An agent with a fixed plan (REQ-2479): what it worked out by reasoning runs again with no model.

The org, its people and its stored agents are real; the model and the data are faked, as in
``test_agent_as_command``. The data answers each statement for the value bound to its ``$1``.
"""

# Requirements: REQ-2479

# ruff: noqa: F811  (a fixture imported from another test file is named by its argument)
from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import ValidationError

from provisa.agents import plan_fix
from provisa.agents.chat_page import CalledTurn
from provisa.agents.plan import CommandStep, FromAsk, QueryStep, TextStep
from provisa.api.mcp import chat as chat_mod
from provisa.api.mcp import tools as mcp_tools
from provisa.core.models import Agent
from provisa.core.repositories import agent as agent_repo
from tests.unit.improvement_news import no_improvement_news  # noqa: F401  (autouse)
from tests.unit.test_agent_as_command import _As, _call, desk  # noqa: F401  (fixtures)
from tests.unit.test_agents_chat_page import CONTRACT, DRIVERS, _update, model  # noqa: F401
from tests.unit.test_agents_entitlement_kind import org  # noqa: F401
from tests.unit.test_entitlements_api import api  # noqa: F401
from tests.unit.test_mcp_chat import _a_configured_vendor_key  # noqa: F401  (autouse)

ASKED = {**CONTRACT, "ask": [{"name": "region", "type": "text", "required": True}]}
SALES = ("run_sql", {"sql": "SELECT region, total FROM sales.orders WHERE region = 'north'"})
SUMMARY = "The north leads with {{sales[region=north].total|millions}}."
BY_REGION = {"north": 1200000, "south": 3400000}


@pytest.fixture
def data(monkeypatch):
    """What run_sql returns: a region's sales for the value bound to $1, or the drivers."""
    seen: list[SimpleNamespace] = []

    async def run_sql(_state, role, sql, params=None, **_):
        seen.append(SimpleNamespace(role=role, sql=sql, params=params))
        if "drivers" in sql:
            rows = [{"name": "churn", "value": 4.5, "unit": "%"}]
        else:
            region = params[0] if params else "north"
            rows = [{"region": region, "total": BY_REGION[region]}]
        return {
            "columns": list(rows[0]),
            "rows": rows,
            "row_count": len(rows),
            "total_rows": len(rows),
            "truncated": False,
        }

    monkeypatch.setattr(mcp_tools, "run_sql", run_sql)
    return seen


@pytest.fixture
def runs(monkeypatch):
    """The conversation each answer gave its results from, as the browser keeps it."""
    held: list[list[Any]] = []
    updated = CalledTurn.updated

    def _kept(self, arguments, convo, nudge, *, with_queries):
        held.append(convo)  # the turn's own, which goes on to hold this call and its result
        return updated(self, arguments, convo, nudge, with_queries=with_queries)

    monkeypatch.setattr(CalledTurn, "updated", _kept)
    return held


@pytest.fixture
def shown(monkeypatch):
    """The events each turn of an agent gave, as Chat is sent them."""
    held: list[list[dict]] = []
    run_chat = chat_mod.run_chat

    async def _seen(*args: Any, **kwargs: Any):
        events: list[dict] = []
        held.append(events)
        async for event in run_chat(*args, **kwargs):
            events.append(event)
            yield event

    monkeypatch.setattr(chat_mod, "run_chat", _seen)
    return held


async def _reasoned_then_fixed(desk_, model_, runs_) -> list:
    await desk_.store(contract=ASKED)
    model_.script([SALES, DRIVERS], [_update(summary=SUMMARY)], "The north leads.")
    with _As():
        await _call(desk_, region="north")
    async with desk_.db.acquire() as conn:
        stored = await agent_repo.get(conn, "sales_desk")
    assert stored is not None
    fixed = plan_fix.fixed(stored, runs_[-1], {"region": "north"}, chat_mod.ANSWER_NOW_PREFIX)
    assert fixed.notes == []
    plan = fixed.steps
    dumped = [step.model_dump() for step in plan]
    Agent.model_validate({**stored, "plan": dumped})  # it is a plan the agent can have
    await desk_.store(plan=dumped)
    return plan


async def test_a_fixed_plan_runs_its_steps_with_other_values_and_no_model(
    desk, model, data, runs, shown
):
    plan = await _reasoned_then_fixed(desk, model, runs)
    assert plan == [
        QueryStep(
            name="sales",
            does="query",
            sql="SELECT region, total FROM sales.orders WHERE region = $1",
            params=[FromAsk(ask="region")],
            gives="sales",
        ),
        QueryStep(name="drivers", does="query", sql=DRIVERS[1]["sql"], gives="drivers"),
        TextStep(
            name="summary",
            does="text",
            text="The ${region} leads with {{sales[region=${region}].total|millions}}.",
            gives="summary",
        ),
    ]
    asked_model = len(model.calls())
    data.clear()
    with _As():
        first = await _call(desk, region="south")
        again = await _call(desk, region="south")
        summary = await _call(desk, region="south", result="summary")
    assert len(model.calls()) == asked_model  # no model was called
    assert first == again == [{"region": "south", "total": 3400000}]
    assert summary == [{"text": "The south leads with 3.4 million."}]
    # Each statement runs as the chat runs one, its identifiers quoted, its $1 bound apart.
    assert [(d.sql, d.params) for d in data[:2]] == [
        ('SELECT "region", "total" FROM "sales"."orders" WHERE "region" = $1', ["south"]),
        ('SELECT "name", "value", "unit" FROM "sales"."drivers"', None),
    ]
    # Chat shows each step, as it shows one the model took.
    steps = [(e["type"], e["name"]) for e in shown[-1] if e["type"] in ("tool_use", "tool_result")]
    assert steps == [("tool_use", "run_sql"), ("tool_result", "run_sql")] * 2
    assert [e["type"] for e in shown[-1]][-2:] == ["results", "done"]


async def test_a_fixed_plan_needs_no_model_configured(desk, model, data, runs, monkeypatch):
    await _reasoned_then_fixed(desk, model, runs)

    async def _none(_state: Any) -> tuple[bool, str]:
        return False, "no key"

    monkeypatch.setattr(chat_mod, "_llm_configured", _none)
    with _As():
        assert await _call(desk, region="south") == [{"region": "south", "total": 3400000}]


async def test_a_step_that_fails_ends_the_run_naming_it(desk, model, data, runs, monkeypatch):
    from provisa.api.errors import ApiError

    await _reasoned_then_fixed(desk, model, runs)
    with _As(), pytest.raises(ApiError, match="'sales' of the plan failed"):
        await _call(desk, region="west")  # the data knows no west


# -- what a plan may be ----------------------------------------------------------------------------


def _agent(plan: list[dict], **over: Any) -> Agent:
    given = {"name": "sales_desk", "domain_id": "sales", "roles": ["viewer"], "contract": ASKED}
    return Agent.model_validate({**given, "plan": plan, **over})


_ROWS = {"name": "sales", "does": "query", "sql": "SELECT 1", "gives": "sales"}
_DRIVERS = {"name": "drivers", "does": "query", "sql": "SELECT 2", "gives": "drivers"}
_TEXT = {"name": "summary", "does": "text", "text": "Fine.", "gives": "summary"}


def test_a_whole_plan_is_an_agents():
    agent = _agent([_ROWS, _DRIVERS, _TEXT])
    assert [s.does for s in agent.plan] == ["query", "query", "text"]


@pytest.mark.parametrize(
    ("plan", "why"),
    [
        ([_ROWS, _DRIVERS], "no step gives the result 'summary'"),
        ([_ROWS, _DRIVERS, _TEXT, {**_TEXT, "name": "again"}], "two steps give"),
        ([_ROWS, {**_DRIVERS, "name": "sales"}, _TEXT], "names the step 'sales' more than once"),
        (
            [{**_ROWS, "params": [{"step": "drivers", "column": "x"}]}, _DRIVERS, _TEXT],
            "not a step before it",
        ),
        ([{**_ROWS, "params": [{"ask": "country"}]}, _DRIVERS, _TEXT], "does not ask"),
        ([_ROWS, _DRIVERS, {**_TEXT, "text": "In ${country}."}], "does not ask"),
        (
            [{"name": "sales", "does": "command", "command": "of_sales", "gives": "sales"}],
            "a command the agent does not use",
        ),
        ([_ROWS, _DRIVERS, {"name": "answer", "does": "model"}], "done by the model"),
        ([{**_ROWS, "gives": "summary"}, _DRIVERS, {**_TEXT, "gives": "sales"}], "is a rows"),
    ],
)
def test_a_plan_that_cannot_run_is_refused_with_its_reason(plan, why):
    with pytest.raises(ValidationError, match=why):
        _agent(plan)


def test_a_command_step_calls_a_command_the_agent_uses():
    step = {"name": "sales", "does": "command", "command": "of_sales", "gives": "sales"}
    agent = _agent([step, _DRIVERS, _TEXT], commands=["of_sales"])
    assert isinstance(agent.plan[0], CommandStep)


# -- fixing the plan -------------------------------------------------------------------------------


def _run(*calls: tuple[str, dict, str], results: dict) -> list[dict]:
    """A run as the browser keeps it: the question, each call and its numbered result, the update."""
    convo: list[dict] = [{"role": "user", "content": "How are sales?"}]
    for at, (name, given, content) in enumerate(calls, 1):
        convo.append(
            {
                "role": "assistant",
                "content": [{"type": "tool_use", "id": f"t{at}", "name": name, "input": given}],
            }
        )
        convo.append(
            {
                "role": "user",
                "content": [
                    {
                        "type": "tool_result",
                        "tool_use_id": f"t{at}",
                        "content": f"Step {at}\n{content}",
                    }
                ],
            }
        )
    update = {"shows": "s", "changed": "c", "results": results}
    convo.append(
        {
            "role": "assistant",
            "content": [{"type": "tool_use", "id": "u", "name": "update_results", "input": update}],
        }
    )
    convo.append(
        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "u", "content": "ok"}]}
    )
    return convo


_ROWS_RETURNED = '{"rows": [{"region": "north", "total": 1}], "total_rows": 1, "truncated": false}'


def test_a_step_a_plan_cannot_make_is_named():
    convo = _run(
        ("render_graph", {"cypher": "MATCH (n) RETURN n"}, _ROWS_RETURNED),
        ("run_sql", {"sql": "SELECT 2"}, _ROWS_RETURNED),
        results={"sales": 1, "drivers": 2, "summary": "Fine."},
    )
    stored = _agent([{"name": "answer", "does": "model"}]).model_dump()
    with pytest.raises(plan_fix.PlanNotFixed, match="step 1, a call of render_graph"):
        plan_fix.fixed(stored, convo, {}, chat_mod.ANSWER_NOW_PREFIX)


def test_a_command_argument_that_is_a_value_of_the_ask_becomes_it():
    convo = _run(
        (
            "call_command",
            {"name": "of_sales", "arguments": {"region": "north", "top": 3}},
            _ROWS_RETURNED,
        ),
        ("run_sql", {"sql": "SELECT 2"}, _ROWS_RETURNED),
        results={"sales": 1, "drivers": 2, "summary": "Fine."},
    )
    stored = _agent([{"name": "answer", "does": "model"}], commands=["of_sales"]).model_dump()
    [sales, *_] = plan_fix.fixed(
        stored, convo, {"region": "north"}, chat_mod.ANSWER_NOW_PREFIX
    ).steps
    assert sales == CommandStep(
        name="sales",
        does="command",
        command="of_sales",
        arguments={"region": FromAsk(ask="region"), "top": 3},
        gives="sales",
    )


def test_two_values_of_the_ask_alike_are_named_and_not_guessed():
    convo = _run(
        ("run_sql", {"sql": "SELECT 1 WHERE a = 'x'"}, _ROWS_RETURNED),
        ("run_sql", {"sql": "SELECT 2"}, _ROWS_RETURNED),
        results={"sales": 1, "drivers": 2, "summary": "Fine."},
    )
    contract = {**ASKED, "ask": [*ASKED["ask"], {"name": "country", "type": "text"}]}
    stored = _agent([{"name": "answer", "does": "model"}], contract=contract).model_dump()
    with pytest.raises(plan_fix.PlanNotFixed, match="region and country"):
        plan_fix.fixed(stored, convo, {"region": "x", "country": "x"}, chat_mod.ANSWER_NOW_PREFIX)


def test_a_run_that_gave_no_results_fixes_no_plan():
    convo = [{"role": "user", "content": "How are sales?"}, {"role": "assistant", "content": "Hm."}]
    stored = _agent([{"name": "answer", "does": "model"}]).model_dump()
    with pytest.raises(plan_fix.PlanNotFixed, match="gave no results"):
        plan_fix.fixed(stored, convo, {}, chat_mod.ANSWER_NOW_PREFIX)


# -- the hint follows from the steps ---------------------------------------------------------------

_ORDERED = {**_ROWS, "sql": "SELECT region, total FROM sales.orders ORDER BY region"}
_OF_SALES = {"name": "sales", "does": "command", "command": "of_sales", "gives": "sales"}


@pytest.mark.parametrize(
    ("plan", "hints", "deterministic"),
    [
        ([{"name": "answer", "does": "model"}], {}, False),
        ([_ORDERED, {**_DRIVERS, "sql": "SELECT 2 ORDER BY 1"}, _TEXT], {}, True),
        ([_ORDERED, _DRIVERS, _TEXT], {}, False),  # a query that declares no order
        (
            [_OF_SALES, {**_DRIVERS, "sql": "SELECT 2 ORDER BY 1"}, _TEXT],
            {"deterministic": True},
            True,
        ),
        ([_OF_SALES, {**_DRIVERS, "sql": "SELECT 2 ORDER BY 1"}, _TEXT], {}, False),
    ],
)
def test_it_is_deterministic_when_its_steps_are(plan, hints, deterministic):
    from provisa.agents.as_command import command_of
    from provisa.core import command_hints

    stored = _agent(plan, commands=["of_sales"]).model_dump()
    commands = {"of_sales": {"name": "of_sales", "hints": hints}}
    command = command_of(stored, commands)
    assert command_hints.declared(command)["deterministic"] is deterministic


def test_it_never_declares_whether_it_is_deterministic():
    with pytest.raises(ValidationError, match="follows from its plan"):
        _agent([_ROWS, _DRIVERS, _TEXT], hints={"deterministic": True})


# -- what a fixed plan keeps of a run --------------------------------------------------------------


def _fix(convo: list[dict], asked: dict, **over: Any) -> plan_fix.PlanFixed:
    stored = _agent([{"name": "answer", "does": "model"}], **over).model_dump()
    return plan_fix.fixed(stored, convo, asked, chat_mod.ANSWER_NOW_PREFIX)


def test_a_statement_that_cannot_run_with_its_params_is_refused():
    for step, why in (
        ({**_ROWS, "sql": "SELECT FROM WHERE ("}, "does not parse"),
        ({**_ROWS, "sql": "SELECT 1 WHERE a = $1"}, r"takes \$1 and is given 0"),
        ({**_ROWS, "params": ["x"]}, "takes no parameter and is given 1"),
    ):
        with pytest.raises(ValidationError, match=why):
            _agent([step, _DRIVERS, _TEXT])


def test_the_page_a_run_asked_for_is_kept_and_names_keep_their_case():
    convo = _run(
        ("run_sql", {"sql": "SELECT myCmd(a) FROM t ORDER BY 1", "limit": 5}, _ROWS_RETURNED),
        ("run_sql", {"sql": "SELECT 2"}, _ROWS_RETURNED),
        results={"sales": 1, "drivers": 2, "summary": "Fine."},
    )
    [sales, *_] = _fix(convo, {"region": "north"}).steps
    assert isinstance(sales, QueryStep)
    assert (sales.sql, sales.params, sales.limit) == ("SELECT myCmd(a) FROM t ORDER BY 1", [], 5)


def test_a_number_that_names_a_column_or_a_row_is_no_value_of_the_ask():
    convo = _run(
        ("run_sql", {"sql": "SELECT a, b FROM t WHERE n = 1 ORDER BY 1"}, _ROWS_RETURNED),
        ("run_sql", {"sql": "SELECT 2"}, _ROWS_RETURNED),
        results={"sales": 1, "drivers": 2, "summary": "Top 1: {{sales.1.total}} {{sales[n=1].t}}."},
    )
    contract = {**ASKED, "ask": [{"name": "top", "type": "number"}]}
    sales, _, summary = _fix(convo, {"top": 1}, contract=contract).steps
    assert isinstance(sales, QueryStep) and isinstance(summary, TextStep)
    assert sales.sql == "SELECT a, b FROM t WHERE n = $1 ORDER BY 1"
    assert summary.text == "Top ${top}: {{sales.1.total}} {{sales[n=${top}].t}}."


def test_a_value_an_earlier_step_returned_is_named_for_the_author():
    convo = _run(
        ("run_sql", {"sql": "SELECT 9"}, _ROWS_RETURNED),
        ("run_sql", {"sql": "SELECT total FROM t WHERE region = 'north'"}, _ROWS_RETURNED),
        ("run_sql", {"sql": "SELECT 2"}, _ROWS_RETURNED),
        results={"sales": 2, "drivers": 3, "summary": "Fine."},
    )
    fixed = _fix(convo, {"region": "south"})
    assert fixed.notes == [
        "the step 'sales' keeps the literal \"north\" as written, which step 1 (run_sql) returned: "
        "take it from that step if it should follow it",
        "no step uses the value 'region' of the ask: the run wrote it nowhere the plan could find "
        "it, so every run gives the same results whatever it is",
    ]


def test_a_list_given_to_a_command_is_named_and_not_fixed():
    convo = _run(
        ("call_command", {"name": "of_sales", "arguments": {"regions": ["n"]}}, _ROWS_RETURNED),
        ("run_sql", {"sql": "SELECT 2"}, _ROWS_RETURNED),
        results={"sales": 1, "drivers": 2, "summary": "Fine."},
    )
    with pytest.raises(plan_fix.PlanNotFixed, match="'regions' is a list or an object"):
        _fix(convo, {}, commands=["of_sales"])


# -- a run of the plan -----------------------------------------------------------------------------

_BY_REGION = {
    "name": "sales",
    "does": "query",
    "sql": "SELECT region, total FROM sales.orders WHERE region = $1 AND note <> $2",
    "params": [{"ask": "region"}, {"ask": "question"}],
    "gives": "sales",
}


async def test_a_step_is_given_the_question_and_a_text_a_value_left_out_is_an_error(desk, data):
    contract = {**ASKED, "ask": [*ASKED["ask"], {"name": "since", "type": "date"}]}
    text = {**_TEXT, "text": "Since ${since}."}
    drivers = {**_DRIVERS, "sql": DRIVERS[1]["sql"]}
    await desk.store(contract=contract, plan=[_BY_REGION, drivers, _TEXT])
    with _As():
        await _call(desk, region="south")
    assert data[0].params == ["south", "How are sales?"]
    from provisa.api.errors import ApiError

    await desk.store(contract=contract, plan=[_BY_REGION, drivers, text])
    with _As(), pytest.raises(ApiError, match=r"writes \$\{since\}, which was not given"):
        await _call(desk, region="south")


async def test_in_chat_a_message_with_the_values_of_its_ask_runs_the_plan(data):
    from provisa.agents.chat_page import AgentTurn
    from provisa.agents.mcp_address import ServedAgent
    from tests.unit.test_agents_chat_page import _say

    drivers = {**_DRIVERS, "sql": DRIVERS[1]["sql"]}
    fixed = [{**_BY_REGION, "params": [{"ask": "region"}, "x"]}, drivers, _TEXT]
    agent = Agent.model_validate(
        {
            "name": "sales_desk",
            "domain_id": "sales",
            "roles": ["analyst"],
            "contract": ASKED,
            "chat_page": True,
            "plan": fixed,
        }
    ).model_dump()
    asked = {"question": "And the south?", "region": "south"}
    events = await _say(AgentTurn(ServedAgent(agent, ("sales",), (), {}), asked=asked))
    steps = [(e["type"], e["name"]) for e in events if e["type"] in ("tool_use", "tool_result")]
    assert steps == [("tool_use", "run_sql"), ("tool_result", "run_sql")] * 2
    [results] = [e["version"] for e in events if e["type"] == "results"]
    assert results["results"]["sales"]["value"] == [{"region": "south", "total": 3400000}]
    assert results["shows"] == "sales_desk: region south"
    # A message without them is the chat's: the model answers it, saying it is outside the plan.
    told = AgentTurn(ServedAgent(agent, ("sales",), (), {})).instructions("Rules.")
    assert "This message is outside that plan" in told


def test_a_query_that_reads_a_clock_or_an_unknown_call_is_not_deterministic():
    from provisa.agents.as_command import command_of
    from provisa.core import command_hints

    for sql in ("SELECT now() ORDER BY 1", "SELECT random() ORDER BY 1", "SELECT f(1) ORDER BY 1"):
        step = {**_ORDERED, "sql": sql}
        stored = _agent([step, {**_DRIVERS, "sql": "SELECT 2 ORDER BY 1"}, _TEXT]).model_dump()
        assert command_hints.declared(command_of(stored, {}))["deterministic"] is False
    step = {**_ORDERED, "sql": "SELECT f(1) ORDER BY 1"}
    stored = _agent([step, {**_DRIVERS, "sql": "SELECT 2 ORDER BY 1"}, _TEXT]).model_dump()
    declared_f = {"f": {"name": "f", "hints": {"deterministic": True}}}
    assert command_hints.declared(command_of(stored, declared_f))["deterministic"] is True
