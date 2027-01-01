# Copyright (c) 2026 Kenneth Stott
# Canary: 9391fe31-f2b4-438a-baf1-61cbf18ab95a
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An agent is a command (REQ-2478): called wherever a function is, by the path a function takes.

The org, its people, its entitlement lists and its stored agents are real; the model and the data
are faked. Each surface is entered where a client's request enters it.
"""

# Requirements: REQ-2478

# ruff: noqa: F811  (a fixture imported from another test file is named by its argument)
from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import insert, update

from provisa.agents import as_command
from provisa.agents.as_command import command_of

# Imported before a test stands in for app.state, which a call reaches (tests/stand_in_state.py).
from provisa.api import startup_seed  # noqa: F401
from provisa.api.data import action_exec
from provisa.api.errors import ApiError
from provisa.api.mcp import chat as chat_mod
from provisa.api.mcp import command_tools, polly_helpers
from provisa.audit.context import audit_identity_scope
from provisa.core import command_hints, config_stamp
from provisa.core.command_bindings import CommandBindingRefused
from provisa.core.models import Agent, Function
from provisa.core.repositories import agent as agent_repo
from provisa.core.request_context import reset_current_org, set_current_org
from provisa.core.schema_org import agents, tracked_functions, tracked_webhooks
from provisa.entitlements import runtime
from tests.unit.improvement_news import no_improvement_news  # noqa: F401  (autouse)
from tests.unit.test_agents_chat_page import (  # noqa: F401  (fixtures)
    CONTRACT,
    DRIVERS,
    ROWS,
    SALES,
    _update,
    data,
    model,
)
from tests.unit.test_agents_entitlement_kind import _hold, _identity, org  # noqa: F401
from tests.unit.test_entitlements_api import api  # noqa: F401
from tests.unit.test_mcp_chat import (
    _a_configured_vendor_key,  # noqa: F401  (autouse)
    _state,
)

ASK = [
    {"name": "region", "type": "text", "required": True},
    {"name": "top", "type": "number", "required": False, "default": 5},
    {"name": "since", "type": "date", "required": False},
]
WHOLE = ([SALES, DRIVERS], [_update()], "The north leads.")
QUESTION = "How are sales?"


class _Desk:
    """The org with sales_desk's contract, served as the build serves it."""

    def __init__(self, org_: Any) -> None:
        self.org, self.db, self.state = org_, org_.db, org_.state

    async def store(self, name: str = "sales_desk", **values: Any) -> None:
        async with self.db.acquire() as conn:
            await conn.execute_core(update(agents).where(agents.c.name == name).values(**values))
        await self.build()

    async def build(self) -> None:
        async with self.db.acquire() as conn:
            stored = await agent_repo.list_all(conn)
        kept = {n: f for n, f in self.state.tracked_functions.items() if not as_command.is_agent(f)}
        self.state.tracked_functions = kept | {a["name"]: command_of(a, kept) for a in stored}


@pytest.fixture
async def desk(org, monkeypatch):
    for name, value in vars(_state()).items():
        if name not in vars(org.state):
            setattr(org.state, name, value)
    org.state.roles["viewer"] |= {
        "capabilities": ["query_development", "command_execution"],
        "description": "",
    }
    org.state.contexts = {r: SimpleNamespace(tables={}, joins={}) for r in org.state.roles}
    org.state.model_stamp = 1  # the model version a call's record names (REQ-2410)
    org.state.multitenancy = False  # an install of one org: its vendor key is the env's
    # What a call records is not asked here (tests/unit/test_audit_pipeline.py asks it).
    monkeypatch.setattr("provisa.audit.pipeline.enqueue_audit", lambda *a, **k: None)
    served = _Desk(org)
    await served.store(contract=CONTRACT, purpose="Says how sales are.")
    token = set_current_org("acme")
    command_hints._held.clear()
    command_hints._written.clear()
    try:
        yield served
    finally:
        reset_current_org(token)


class _As:
    """The block runs as ``user`` acting as ``role``, bound as a surface binds its caller."""

    def __init__(self, user: str = "alice", role: str = "viewer") -> None:
        self._scopes = [
            runtime.entitlements_scope(_identity(user, role)),
            audit_identity_scope(user, "pgwire"),
        ]

    def __enter__(self) -> None:
        for scope in self._scopes:
            scope.__enter__()

    def __exit__(self, *exc: Any) -> None:
        for scope in reversed(self._scopes):
            scope.__exit__(*exc)


async def _call(desk_: _Desk, name: str = "sales_desk", role: str = "viewer", **given: Any) -> list:
    args = action_exec.bind_named_args(name, {"question": QUESTION, **given}, desk_.state, role)
    return await action_exec.invoke_tracked_function(name, args, desk_.state, role)


# -- its signature ---------------------------------------------------------------------------------


def _stored(**over: Any) -> dict[str, Any]:
    given = {"name": "sales_desk", "domain_id": "sales", "roles": ["viewer"], "contract": CONTRACT}
    return Agent.model_validate({**given, **over}).model_dump()


def test_its_typed_ask_is_its_arguments_and_the_first_result_the_default():
    settings = [
        {"name": "depth", "type": "number", "setter": "person", "default": 3},
        {"name": "house", "type": "text", "setter": "definer", "default": "x"},
    ]
    command = command_of(_stored(contract={**CONTRACT, "ask": ASK}, settings=settings), {})
    arguments = [(a["name"], a["type"], a.get("default", "required")) for a in command["arguments"]]
    assert arguments == [
        ("question", "text", "required"),
        ("region", "text", "required"),
        ("top", "double", 5),
        ("since", "date", None),
        ("depth", "double", None),
        ("result", "text", "sales"),
    ]
    assert (command["impl_kind"], command["kind"]) == ("agent", "query")
    assert "sales (rows), drivers (estimates), summary (text)" in command["description"]


def test_a_changed_contract_is_a_change_of_the_model_and_changed_instructions_are_none():
    unread = config_stamp.NOT_READ_BY_THE_BUILD["agents"]
    assert not {"contract", "settings", "purpose"} & set(unread)
    assert "instructions" in unread


def test_an_agent_is_not_configured_as_a_function():
    with pytest.raises(ValueError, match="defined under agents"):
        Function(name="f", source_id="", function_name="f", returns="", impl_kind="agent")


@pytest.mark.parametrize("taken", ["question", "result"])
def test_a_contract_names_no_argument_the_call_has(taken):
    with pytest.raises(ValueError, match=taken):
        _stored(contract={**CONTRACT, "ask": [{"name": taken, "type": "text"}]})


# -- one call --------------------------------------------------------------------------------------


async def test_a_call_returns_the_rows_of_the_result_it_names(desk, model, data):
    for wanted, rows in (
        ({}, ROWS),
        ({"result": "summary"}, [{"text": "The north leads with 1.2 million."}]),
    ):
        model.script(*WHOLE)
        with _As():
            assert await _call(desk, **wanted) == rows
    model.script(*WHOLE)
    with _As():
        [estimate] = await _call(desk, result="drivers")
    assert (estimate["name"], estimate["value"], estimate["unit"]) == ("churn", 4.5, "%")
    assert {(d.agent, d.role) for d in data} == {("sales_desk", "viewer")}


async def test_the_values_of_its_ask_are_checked_and_told_to_it(desk, model, data):
    await desk.store(contract={**CONTRACT, "ask": ASK})
    model.script(*WHOLE)
    with _As():
        await _call(desk, region="north")
        told = json.dumps(model.calls()[0].messages, default=str)
        assert "north" in told and "top" in told
        for given, why in (
            ({"region": None}, "it needs a value for 'region'"),
            ({"region": "n", "since": "soon"}, "'since'"),
            ({"region": "n", "result": "profit"}, "its results are sales, drivers, summary"),
        ):
            with pytest.raises(ApiError, match=why):
                await _call(desk, **given)


async def test_with_no_results_declared_its_answer_is_the_row(desk, model):
    await desk.store(contract={})
    model.script("Fine.")
    with _As():
        assert await _call(desk) == [{"text": "Fine."}]


async def test_a_call_that_ends_without_its_results_is_an_error_naming_it(desk, model):
    model.script("The sales table is gone.")
    with _As(), pytest.raises(ApiError, match="'sales_desk' gave no answer: The sales table") as no:
        await _call(desk)
    assert (no.value.status_code, no.value.code) == (502, "agents.call_failed")


async def test_it_has_no_tool_that_asks_a_person(desk, model, data):
    model.script(*WHOLE)
    with _As():
        await _call(desk)
    [first, *_] = model.calls()
    assert not chat_mod._CLIENT_TOOL_NAMES & {*first.tools}
    assert "admin_request" not in first.tools  # no admin route is open to a called agent
    assert "CALLED AS A COMMAND" in first.system


# -- each surface, by the path a function takes ----------------------------------------------------


async def test_sql_calls_it_on_its_own_and_in_a_from(desk, model, data):
    import sqlglot

    from provisa.executor.command_localize import localize_commands
    from provisa.pgwire.client_statement import ClientStatement
    from provisa.pgwire.function_call import maybe_invoke_registered_function

    model.script(*WHOLE)
    with _As():
        sql = f"SELECT * FROM sales_desk('{QUESTION}', 'sales')"
        result = await maybe_invoke_registered_function(ClientStatement(sql), "viewer", desk.state)
        assert result is not None
        assert result.column_names == ["region", "total"]
        assert [tuple(r) for r in result.rows] == [("north", 1200000), ("south", 340.5)]

        model.script(*WHOLE)
        commands = action_exec.usable_commands(desk.state, "viewer")
        asked: list[tuple[str, dict]] = []

        async def _run(name: str, args: dict) -> list:
            asked.append((name, args))
            return await action_exec.invoke_tracked_function(name, args, desk.state, "viewer")

        tree = sqlglot.parse_one(
            f"SELECT s.region FROM sales_desk('{QUESTION}') AS s WHERE s.total > 1000",
            read="postgres",
        )
        assert await localize_commands(tree, commands, _run)
        assert [name for name, _ in asked] == ["sales_desk"]
        assert "'north'" in tree.sql(dialect="duckdb")


def _composed(*nodes: str) -> Any:
    """A larger statement's CALL as the Cypher translator leaves it for its rows."""
    import sqlglot
    from sqlglot import exp

    from provisa.api.data.cypher_commands import CALL_MARKER

    parts = ["sales_desk", '["region"]', json.dumps([QUESTION]), *nodes]
    marker = exp.Anonymous(this=CALL_MARKER, expressions=[exp.Literal.string(p) for p in parts])
    tree = sqlglot.parse_one("SELECT c.region FROM t AS c", read="postgres")
    [table] = tree.find_all(exp.Table)
    table.set("this", marker)
    return tree


async def test_cypher_calls_it_on_its_own_and_in_a_statement(desk, model, data):
    from provisa.api.data.cypher_commands import put_command_rows
    from provisa.cypher.command_call import parse_command_call

    model.script(*WHOLE)
    call = parse_command_call(
        "CALL sales_desk($q, 'summary') YIELD text RETURN text", {"q": QUESTION}
    )
    with _As():
        columns, rows = await action_exec.run_cypher_call(call, desk.state, "viewer")
        assert (columns, rows) == (["text"], [{"text": "The north leads with 1.2 million."}])
        model.script(*WHOLE)
        tree = await put_command_rows(_composed(), "viewer", desk.state)
    assert "'north'" in tree.sql(dialect="postgres")


async def test_graphql_and_rest_reads_run_its_field(desk, model, data):
    from graphql import parse

    from provisa.api.data.mutations import _execute_action_field

    [field] = [
        parse(f'{{ sales_desk(question: "{QUESTION}", result: "sales", limit: 1) }}')
        .definitions[0]
        .selection_set.selections[0]  # type: ignore[attr-defined]
    ]
    model.script(*WHOLE)
    with _As():
        rows = await _execute_action_field("sales_desk", field, desk.state, {}, role_id="viewer")
    assert rows == ROWS[:1]


async def test_mcp_lists_it_and_calls_it_by_its_own_tool(desk, model, data):
    model.script(*WHOLE)
    with _As():
        listed = {
            c["name"]: c for c in action_exec.list_visible_commands(desk.state, "viewer", "mcp")
        }
        assert [a["name"] for a in listed["sales_desk"]["arguments"]] == ["question", "result"]
        answer = await command_tools.call_served(
            desk.state, "viewer", "sales_desk", {"question": QUESTION}
        )
    assert "north" in json.dumps(answer, default=str)


# -- who may call it -------------------------------------------------------------------------------


async def test_of_two_people_of_one_role_the_one_entitled_calls_it(desk, model, data):
    await _hold(desk.org, ["sales.refund_desk"])
    for user, reaches in (("alice", False), ("bob", True), ("alice", False)):
        with _As(user):
            listed = action_exec.list_visible_commands(desk.state, "viewer", "sql")
            assert ("sales_desk" in {c["name"] for c in listed}) is reaches
            assert ("sales_desk" in action_exec.usable_commands(desk.state, "viewer")) is reaches
            if reaches:
                model.script(*WHOLE)
                assert await _call(desk) == ROWS
                continue
            with pytest.raises(ApiError) as unknown:
                await _call(desk)
            with pytest.raises(ApiError) as none_such:
                await action_exec.invoke_tracked_function("no_such", {}, desk.state, "viewer")
            assert unknown.value.code == none_such.value.code


async def test_work_no_person_does_is_offered_none(desk):
    assert "sales_desk" not in action_exec.usable_commands(desk.state, "viewer")
    listed = action_exec.list_visible_commands(desk.state, None, "sql")
    assert "sales_desk" not in {c["name"] for c in listed}


async def test_the_commands_of_an_entitlement_list_name_no_agent():
    from provisa.entitlements.index import _add_flat_objects
    from tests.unit.test_entitlements_api import _names

    out: list = []
    _add_flat_objects(_names(), (), {"sales_desk"}, out)
    assert "sales_desk" not in {o.oid for o in out}


# -- a chain ---------------------------------------------------------------------------------------


async def test_an_agent_that_calls_another_is_held_to_the_first_ones_budget(
    desk,
    model,
    data,
    monkeypatch,
):
    """refund_desk calls sales_desk: one conversation begins inside the other, under its budget."""
    await desk.store("refund_desk", contract={}, commands=["sales_desk"])
    asks = ("call_command", {"name": "sales_desk", "arguments": {"question": QUESTION}})
    # Each conversation has a model client of its own, so each is told its own replies.
    replies = {"refund_desk": ([asks], "All is well."), "sales_desk": WHOLE}
    budgets: list[Any] = []
    clients: dict[str, dict[str, Any]] = {}
    real = chat_mod.run_chat

    def run_chat(*args: Any, **given: Any) -> Any:
        name = given["agent"].name
        budgets.append((name, given["budget"], polly_helpers.shared_budget()))
        clients[name] = model.script(*replies[name])
        return real(*args, **given)

    monkeypatch.setattr(chat_mod, "run_chat", run_chat)
    with _As():
        assert await _call(desk, "refund_desk") == [{"text": "All is well."}]
    assert [(name, budget is None) for name, budget, _ in budgets] == [
        ("refund_desk", True),
        ("sales_desk", False),
    ]
    # What sales_desk answered is what refund_desk was told last.
    refund = clients["refund_desk"]
    sent = refund["provider"].calls if "provider" in refund else refund["client"].messages.calls
    assert "north" in json.dumps(sent[-1]["messages"], default=str)


async def test_the_entitlement_to_each_agent_in_the_chain_is_asked(desk, model, data):
    await desk.store("refund_desk", contract={}, commands=["sales_desk"])
    await _hold(desk.org, ["sales.refund_desk"])
    asks = ("call_command", {"name": "sales_desk", "arguments": {"question": QUESTION}})
    model.script([asks], "It could not be asked.")
    with _As():
        assert await _call(desk, "refund_desk") == [{"text": "It could not be asked."}]
    assert "sales_desk" in json.dumps(model.calls()[-1].messages, default=str)
    assert data == []


async def test_one_at_work_already_is_refused_naming_the_circle(desk):
    token = as_command._AT_WORK.set(("sales_desk", "refund_desk"))
    try:
        with _As(), pytest.raises(ApiError, match="sales_desk -> refund_desk -> sales_desk"):
            await _call(desk)
    finally:
        as_command._AT_WORK.reset(token)


async def test_a_circle_is_refused_on_saving_and_named(desk):
    async with desk.db.acquire() as conn:
        await agent_repo.upsert(conn, Agent(**_named("refund_desk", ["sales_desk"])))
        await agent_repo.upsert(conn, Agent(**_named("tax_desk", ["refund_desk"])))
        with pytest.raises(
            agent_repo.AgentCircle, match="sales_desk -> tax_desk -> refund_desk -> sales_desk"
        ):
            await agent_repo.upsert(conn, Agent(**_named("sales_desk", ["tax_desk"])))
        with pytest.raises(agent_repo.AgentCircle, match="sales_desk -> sales_desk"):
            await agent_repo.upsert(conn, Agent(**_named("sales_desk", ["sales_desk"])))


def _named(name: str, commands: list[str], domain: str = "sales") -> dict[str, Any]:
    return {"name": name, "domain_id": domain, "roles": ["viewer"], "commands": commands}


async def test_agents_saved_together_name_each_other_in_any_order(desk):
    first, second = Agent(**_named("one", ["two"])), Agent(**_named("two", []))
    async with desk.db.acquire() as conn:
        await agent_repo.upsert(conn, first, beside=[first, second])
        with pytest.raises(agent_repo.AgentReferenceUnknown, match="three"):
            await agent_repo.upsert(conn, Agent(**_named("one", ["three"])))


async def test_an_agent_another_uses_is_not_deleted(desk):
    async with desk.db.acquire() as conn:
        await agent_repo.upsert(conn, Agent(**_named("refund_desk", ["sales_desk"])))
        with pytest.raises(agent_repo.AgentDeleteRefused, match="refund_desk"):
            await agent_repo.delete(conn, "sales_desk")


# -- one with no page ------------------------------------------------------------------------------


async def test_one_with_results_and_no_layout_is_not_among_those_to_open(desk):
    from provisa.api.admin import agents_admin
    from tests.unit.test_agents_entitlement_kind import _request

    async def _opened() -> list[str]:
        """The organization's agents offered; the one Provisa ships is test_agents_ask_your_data.py's."""
        request = _request(_identity("alice", "viewer"))
        offers = (await agents_admin.list_agents(request))["agents"]
        return [a["name"] for a in offers if not a["shipped"]]

    laid_out = [{"widget": "table", "width": "full", "parameters": {"result": "sales"}}]
    with _As():
        assert await _opened() == ["refund_desk", "tax_desk"]
        assert "sales_desk" in action_exec.usable_commands(desk.state, "viewer")
        await desk.store(layout=laid_out)
        assert await _opened() == ["refund_desk", "sales_desk", "tax_desk"]


# -- its name --------------------------------------------------------------------------------------


@pytest.mark.parametrize("table", [tracked_functions, tracked_webhooks])
async def test_it_takes_no_name_another_command_holds(desk, table):
    row: dict[str, Any] = {"name": "close_books", "domain_id": "sales"}
    row |= (
        {"source_id": "", "schema_name": "s", "function_name": "f", "returns": ""}
        if table is tracked_functions
        else {"url": "https://x.test"}
    )
    async with desk.db.acquire() as conn:
        await conn.execute_core(insert(table).values(**row))
        with pytest.raises(CommandBindingRefused, match="close_books"):
            await agent_repo.upsert(conn, Agent(**_named("close_books", [])))


async def test_a_command_takes_no_name_an_agent_holds(desk):
    from provisa.api.admin.actions_router import _refuse_taken_name

    async with desk.db.acquire() as conn:
        for table, kind in ((tracked_functions, "function"), (tracked_webhooks, "webhook")):
            with pytest.raises(ApiError) as taken:
                await _refuse_taken_name(conn, table, "sales_desk", kind)
            assert taken.value.code == "actions.agent_exists"


# -- once for a statement --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT o.id, sales_desk(o.region) FROM sales.orders o",
        "SELECT sales_desk('Why?') FROM sales.orders o",
        "SELECT * FROM sales.orders o, LATERAL sales_desk(o.region) AS s",
        "SELECT * FROM sales.orders o CROSS JOIN sales_desk(o.region) AS s",
        "SELECT o.id FROM sales.orders o WHERE o.region IN (SELECT sales_desk('Why?'))",
    ],
)
def test_a_statement_asks_it_never_once_per_row(sql):
    import sqlglot

    from provisa.executor.command_localize import refuse_agents_per_row

    commands = {"sales_desk": command_of(_stored(), {})}
    with pytest.raises(ApiError, match="'sales_desk' is asked once") as refused:
        refuse_agents_per_row(sqlglot.parse_one(sql, read="postgres"), commands)
    assert refused.value.code == "agents.called_per_row"


def test_a_from_with_values_asks_it_once():
    import sqlglot

    from provisa.executor.command_localize import refuse_agents_per_row

    sql = "SELECT * FROM sales.orders o JOIN sales_desk('Why?') AS s ON s.region = o.region"
    refuse_agents_per_row(
        sqlglot.parse_one(sql, read="postgres"), {"sales_desk": command_of(_stored(), {})}
    )


async def test_cypher_asks_it_never_once_per_matched_node(desk):
    from provisa.api.data.cypher_commands import put_command_rows

    with _As(), pytest.raises(ApiError, match="asked once") as refused:
        await put_command_rows(_composed("[]"), "viewer", desk.state)
    assert refused.value.code == "agents.called_per_row"


# -- its hints -------------------------------------------------------------------------------------


def _function(**over: Any) -> dict[str, Any]:
    """A registered function as the build holds it."""
    return {
        **Function(name="reprice", source_id="", function_name="reprice", returns="").model_dump(),
        "visible_to": ["viewer"],
        "domain_id": "sales",
        "kind": "mutation",
        **over,
    }


def test_an_agent_always_may_vary_and_declares_the_other_hints():
    hints = {"idempotent": True, "reachesOutside": False}
    assert command_hints.declared(command_of(_stored(hints=hints), {})) == {
        "deterministic": False,
        "idempotent": True,
        "reversible": None,
        "reaches_outside": False,
    }
    with pytest.raises(ValueError, match="deterministic"):
        _stored(hints={"deterministic": True})


async def test_the_hints_of_an_agent_are_kept(desk):
    given = _stored(name="scout", hints={"reversible": True})
    async with desk.db.acquire() as conn:
        await agent_repo.upsert(conn, Agent.model_validate(given))
        kept = await agent_repo.get(conn, "scout")
    assert command_hints.declared(kept) == {
        "deterministic": None,
        "idempotent": None,
        "reversible": True,
        "reaches_outside": None,
    }


@pytest.mark.parametrize(
    ("hints", "said"),
    [
        ({}, {}),
        (
            {"idempotent": True, "reversible": False, "reaches_outside": True},
            {"idempotentHint": True, "destructiveHint": True, "openWorldHint": True},
        ),
        ({"reversible": True, "deterministic": True}, {"destructiveHint": False}),
    ],
)
async def test_mcp_is_told_what_is_declared_and_nothing_that_is_not(desk, hints, said):
    desk.state.tracked_functions["reprice"] = _function(hints=hints)
    with _As():
        [listed] = [
            c
            for c in action_exec.list_visible_commands(desk.state, "viewer", "mcp")
            if c["name"] == "reprice"
        ]
    told = command_tools.hint_annotations(listed).model_dump(exclude_none=True)
    assert told == {"readOnlyHint": False, **said}


async def test_sql_reads_the_hints_and_what_its_calls_took(desk, model, data, monkeypatch):
    from provisa.api.catalog_commands import commands_from_rows, list_commands_command

    async def _listed() -> dict[str, dict]:
        rows = await list_commands_command({}, desk.state, "viewer")
        return {r["command"].rpartition(".")[2]: r for r in rows}

    from provisa.api.mcp import polly_usage

    price = polly_usage.Price(input=3.0, output=15.0, cache_read=0.3, cache_write=3.75)
    # The models the two vendors' fakes answer as (chat._resolve_model, the model fixture).
    priced = {"claude-opus-4-8": price, "gpt-x": price}
    monkeypatch.setattr(polly_usage, "prices", lambda: priced)
    desk.state.tracked_functions["reprice"] = _function(hints={"idempotent": True})
    with _As():
        before = await _listed()
        model.script(*WHOLE)
        await _call(desk)
        after = await _listed()
    function, agent = before["reprice"], before["sales_desk"]
    assert (function["type"], function["idempotent"], function["deterministic"]) == (
        "function",
        True,
        None,
    )
    assert (function["uses_model"], function["usual_seconds"]) == (False, None)
    assert (agent["type"], agent["deterministic"], agent["uses_model"]) == ("agent", False, True)
    assert agent["usual_seconds"] is None
    assert after["sales_desk"]["usual_seconds"] > 0
    assert after["sales_desk"]["usual_cost_usd"] > 0
    [told] = [r for r in commands_from_rows([function])]
    assert told["idempotent"] is True
    assert not {"deterministic", "reversible", "reaches_outside", "usual_seconds"} & set(told)


async def test_a_call_that_failed_says_nothing_of_the_usual(desk):
    with pytest.raises(RuntimeError, match="down"):
        async with command_hints.metered("reprice", desk.state):
            raise RuntimeError("down")
    assert await command_hints.usages(desk.db) == {}


async def test_the_usual_is_the_mean_of_its_calls(desk, monkeypatch):
    monkeypatch.setattr(command_hints, "_EVERY_S", 0.0)
    for usd in (0.1, 0.3, None):
        async with command_hints.metered("reprice", desk.state):
            command_hints.used_model(usd)
    async with command_hints.metered("sum_up", desk.state):
        pass
    usual = await command_hints.usages(desk.db)
    assert usual["reprice"]["usual_cost_usd"] == pytest.approx(0.2)
    assert usual["reprice"]["uses_model"] is True
    assert (usual["sum_up"]["uses_model"], usual["sum_up"]["usual_cost_usd"]) == (False, None)
