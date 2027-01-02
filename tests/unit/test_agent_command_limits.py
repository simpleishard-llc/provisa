# Copyright (c) 2026 Kenneth Stott
# Canary: 5e2a9d4c-1f7b-4c83-a6e0-9b3d8f12c4a7
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The limits on an agent called as a command (REQ-2478).

* In an agent's turn only the commands and agents the agent names are called, however the call is
  made, and one it does not name is refused by name.
* Every agent one SQL statement or GraphQL document calls shares one budget.
* A called agent and its tool calls keep what is left of the start's deadline, never a fresh one,
  and stop when it passes.
* An agent a person is not entitled to is absent from the schema, descriptions and proto they get.
* A command's image is served so that it never runs as a page; SVG as a file.
* A view calls no agent.
"""

# Requirements: REQ-2478

# ruff: noqa: F811  (a fixture imported from another test file is named by its argument)
from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import time
from types import SimpleNamespace
from typing import Any

import pytest
import sqlglot

from provisa.agents import as_command
from provisa.api.data import action_exec
from provisa.api.errors import ApiError
from provisa.api.mcp import chat as chat_mod
from provisa.api.mcp import polly_helpers, polly_lookups
from provisa.core import request_deadline
from provisa.core.limits import request_timeout_for
from provisa.core.models import Agent
from provisa.core.repositories import agent as agent_repo
from tests.unit.test_agent_as_command import (  # noqa: F401  (fixtures)
    QUESTION,
    WHOLE,
    _a_configured_vendor_key,
    _As,
    _call,
    _named,
    api,
    data,
    desk,
    model,
    no_improvement_news,
    org,
)

# -- helpers ---------------------------------------------------------------------------------------


def _scripted(model: Any, monkeypatch: Any, replies: dict[str, tuple]) -> dict[str, Any]:
    """Each agent's conversation told its own replies; ``order`` records who was asked, with the
    budget it was held to."""
    seen: dict[str, Any] = {"order": []}
    real = chat_mod.run_chat

    def run_chat(*args: Any, **given: Any) -> Any:
        name = given["agent"].name
        seen["order"].append((name, given["budget"]))
        seen[name] = model.script(*replies[name])
        return real(*args, **given)

    monkeypatch.setattr(chat_mod, "run_chat", run_chat)
    return seen


def _sent(client: dict) -> str:
    sent = client["provider"].calls if "provider" in client else client["client"].messages.calls
    return json.dumps([c["messages"] for c in sent], default=str)


def _asked(seen: dict[str, Any]) -> list[str]:
    return [name for name, _ in seen["order"]]


# -- in an agent's turn, only what it names --------------------------------------------------------


async def test_an_agent_calls_no_agent_it_does_not_name(desk, model, data, monkeypatch):
    """refund_desk names nothing; asked (by its model, or text it read) to call sales_desk, the
    call is refused naming sales_desk, and sales_desk is never asked."""
    await desk.store("refund_desk", contract={}, commands=[])
    asks = ("call_command", {"name": "sales_desk", "arguments": {"question": QUESTION}})
    seen = _scripted(model, monkeypatch, {"refund_desk": ([asks], "done"), "sales_desk": WHOLE})
    with _As():
        await _call(desk, "refund_desk")
    assert _asked(seen) == ["refund_desk"]
    told = _sent(seen["refund_desk"])
    assert "does not name 'sales_desk'" in told
    assert "north" not in told


async def test_an_agent_calls_an_agent_it_names(desk, model, data, monkeypatch):
    await desk.store("refund_desk", contract={}, commands=["sales_desk"])
    asks = ("call_command", {"name": "sales_desk", "arguments": {"question": QUESTION}})
    seen = _scripted(model, monkeypatch, {"refund_desk": ([asks], "done"), "sales_desk": WHOLE})
    with _As():
        await _call(desk, "refund_desk")
    assert _asked(seen) == ["refund_desk", "sales_desk"]
    assert "north" in _sent(seen["refund_desk"])


async def test_sql_of_an_agents_turn_calls_no_agent_it_does_not_name(desk, model, data):
    """Every way a call is made ends in the one admission: a statement naming an agent the turn's
    agent does not name is refused by name there, as call_command is."""
    from provisa.executor.command_localize import localize_commands

    tree = sqlglot.parse_one(f"SELECT s.region FROM sales_desk('{QUESTION}') AS s", read="postgres")
    with _As(), as_command.naming("refund_desk", []):
        commands = action_exec.usable_commands(desk.state, "viewer")

        async def _run(name: str, args: dict) -> list:
            return await action_exec.invoke_tracked_function(name, args, desk.state, "viewer")

        with pytest.raises(ApiError) as refused:
            await localize_commands(tree, commands, _run)
    assert refused.value.code == "agents.command_not_named"
    assert "'refund_desk'" in str(refused.value)
    assert "'sales_desk'" in str(refused.value)


async def test_an_agent_it_names_is_called_by_sql_too(desk, model, data):
    model.script(*WHOLE)
    with _As(), as_command.naming("refund_desk", ["sales_desk"]):
        rows = await _call(desk)
    assert rows


async def test_what_a_named_command_calls_is_its_own(desk, model, data, monkeypatch):
    """A command the agent names runs as itself: what it calls in turn is not held to the names of
    the turn that called it."""
    inside: list[Any] = []
    real = chat_mod.run_chat

    def run_chat(*args: Any, **given: Any) -> Any:
        inside.append(as_command._NAMING.get())
        return real(*args, **given)

    monkeypatch.setattr(chat_mod, "run_chat", run_chat)
    model.script(*WHOLE)
    with _As(), as_command.naming("refund_desk", ["sales_desk"]):
        await _call(desk)
    assert inside == [None]


def test_a_command_provisa_ships_is_called_only_when_named():
    command = {"name": "provisa.remove_source", "system": True}
    assert as_command.not_named("refund_desk", (), command) is not None
    assert as_command.not_named("refund_desk", ("provisa.remove_source",), command) is None
    assert as_command.not_named("refund_desk", (), {"name": "find_pets"}) is not None
    assert as_command.not_named("refund_desk", ("find_pets",), {"name": "find_pets"}) is None


async def test_the_catalog_a_turns_own_tool_reads_is_the_turns_own(monkeypatch):
    from provisa.api.mcp import tool_commands

    asked: list[Any] = []

    async def call(_state: Any, _role: str, tool: str, _arguments: dict) -> list[dict]:
        command = {"name": f"provisa.{tool}", "system": True}
        asked.append(as_command._NAMING.get())
        as_command.refuse_unnamed(command)
        return []

    monkeypatch.setattr(tool_commands, "call", call)
    with as_command.naming("refund_desk", ()):
        assert await chat_mod._turns_own_tool(None, "viewer", "list_schemas", {}) == []
        for tool, args in (("list_schemas", {}), ("list_tables", {"schema": "sales"})):
            await chat_mod._dispatch_tool(None, "viewer", tool, args, scope=None)  # type: ignore[arg-type]
        with pytest.raises(ApiError) as refused:
            await call(None, "viewer", "remove_source", {})
    assert refused.value.code == "agents.command_not_named"
    assert asked == [None, None, None, ("refund_desk", frozenset())]


@pytest.mark.parametrize("names", [(), ("add_note",)])
def test_a_change_is_put_to_the_person_only_of_a_command_the_agent_names(monkeypatch, names):
    from provisa.api.mcp import command_tools

    command = {"name": "add_note", "kind": "mutation", "arguments": [], "description": "Adds."}
    monkeypatch.setattr(command_tools, "change", lambda *_: command)
    agent = SimpleNamespace(
        name="refund_desk", served=SimpleNamespace(commands=names), called=False, attended=True
    )
    calls = [{"id": "1", "name": "call_command", "input": {"name": "add_note", "arguments": {}}}]
    tools = [{"name": "call_command"}]
    proposed, refused, *_ = chat_mod._calls_of(
        None, "viewer", calls, None, helper=False, agent=agent, tools=tools
    )
    if names:
        assert "1" in proposed and "1" not in refused
    else:
        assert "1" not in proposed
        assert "does not name 'add_note'" in refused["1"]


async def test_a_circle_between_agents_that_name_each_other_is_refused_at_run_time(
    desk, model, data, monkeypatch
):
    """Stored as they are (saving refuses the circle); refund -> sales -> refund at run time."""
    await desk.store("refund_desk", contract={}, commands=["sales_desk"])
    await desk.store("sales_desk", commands=["refund_desk"])
    to_sales = ("call_command", {"name": "sales_desk", "arguments": {"question": QUESTION}})
    to_refund = ("call_command", {"name": "refund_desk", "arguments": {"question": QUESTION}})
    seen = _scripted(
        model,
        monkeypatch,
        {"refund_desk": ([to_sales], "r done"), "sales_desk": ([to_refund], "s done")},
    )
    with _As():
        await _call(desk, "refund_desk")
    assert _asked(seen) == ["refund_desk", "sales_desk"]
    assert "refund_desk -> sales_desk -> refund_desk" in _sent(seen["sales_desk"])


# -- one budget for a statement --------------------------------------------------------------------


class _Guard:
    """A role's budget, recording what it was asked."""

    def __init__(self) -> None:
        self.admitted = 0
        self.caps: list[int] = []
        self.debited: list[int] = []

    async def admit(self, model: str) -> None:
        self.admitted += 1

    def over_cap(self, usage: Any, model: str) -> str | None:
        self.caps.append(usage.input_tokens + usage.output_tokens)
        return None

    async def debit(self, usage: Any, model: str) -> None:
        self.debited.append(usage.input_tokens + usage.output_tokens)


@pytest.fixture
def guards(monkeypatch) -> list[_Guard]:
    from provisa.security import llm_budget

    made: list[_Guard] = []

    def guard(*_: Any) -> _Guard:
        made.append(_Guard())
        return made[-1]

    monkeypatch.setattr(llm_budget, "guard", guard)
    return made


async def test_one_statement_calling_an_agent_four_times_holds_them_to_one_budget(
    desk, model, data, monkeypatch, guards
):
    from provisa.pgwire._pipeline import _localize_inline_commands

    seen = _scripted(model, monkeypatch, {"sales_desk": WHOLE})
    n = 4
    parts = " UNION ALL ".join(
        f"SELECT s.region FROM sales_desk('{QUESTION} {i}') AS s" for i in range(n)
    )
    tree = sqlglot.parse_one(parts, read="postgres")
    with _As():
        assert await _localize_inline_commands(tree, "viewer", desk.state)
    budgets = [b for _, b in seen["order"]]
    assert len(budgets) == n
    assert all(isinstance(b, polly_helpers._StatementCall) for b in budgets)
    assert len({id(b._statement) for b in budgets}) == 1
    (guard,) = guards  # one budget, the statement's
    assert guard.admitted == n
    # Each call is debited with its own use, once; the cap counts all the calls' use together.
    assert len(guard.debited) == n
    assert max(guard.caps) >= sum(guard.debited[:-1]) + 1


def test_the_calls_of_one_statement_count_together_against_the_cap(guards):
    state = SimpleNamespace(model_db=None)
    with polly_helpers.one_budget(state, "viewer"):
        first, second = polly_helpers.shared_budget(), polly_helpers.shared_budget()
    from provisa.api.mcp.polly_usage import Usage

    assert isinstance(first, polly_helpers._StatementCall)
    assert isinstance(second, polly_helpers._StatementCall)
    first.over_cap(Usage(input_tokens=10), "m")
    second.over_cap(Usage(input_tokens=5), "m")
    first.over_cap(Usage(input_tokens=12), "m")
    assert guards[0].caps == [10, 15, 17]
    assert first.debits_itself


def test_outside_a_statement_or_turn_a_call_is_a_start():
    assert polly_helpers.shared_budget() is None


def test_a_statement_inside_a_turns_call_keeps_the_turns_budget(guards):
    spent = polly_helpers.Spent(_Guard(), polly_helpers.Usage())
    token = polly_helpers._SHARED.set(spent)
    try:
        with polly_helpers.one_budget(SimpleNamespace(model_db=None), "viewer"):
            held = polly_helpers.shared_budget()
    finally:
        polly_helpers._SHARED.reset(token)
    assert isinstance(held, polly_helpers._HelperBudget)
    assert not held.debits_itself
    assert guards == []


# -- the start's deadline --------------------------------------------------------------------------


async def _remaining_in_lookup() -> request_deadline.Deadline:
    seen: dict[str, Any] = {}

    async def execute(call: dict, within: contextlib.AbstractContextManager[Any]) -> Any:
        with within:
            seen["deadline"] = request_deadline.current()
            seen["left"] = request_deadline.remaining()
        return polly_lookups.Outcome("ok", False, None)

    lookup = polly_lookups._Lookup({"id": "1", "name": "run_sql", "input": {}}, execute)
    await lookup.ended
    return seen  # type: ignore[return-value]


async def test_a_lookup_keeps_what_is_left_of_the_start():
    with request_deadline.within(2.0):
        seen = await _remaining_in_lookup()
    assert seen["left"] <= 2.0  # type: ignore[index]


async def test_a_lookup_ended_by_the_start_names_the_starts_timeout():
    outer = request_deadline.Deadline(2.0, transport="graphql", setting="limits.graphql_timeout")
    try:
        with request_deadline.bound(outer):
            seen = await _remaining_in_lookup()
    finally:
        outer.stop()
    inner = seen["deadline"]  # type: ignore[index]
    assert (inner.transport, inner.setting, inner.timeout) == (
        "graphql",
        "limits.graphql_timeout",
        2.0,
    )


async def test_a_lookup_of_a_start_with_no_time_left_has_none(monkeypatch):
    # The watchdog acts on no expiry: what it would end is this test's own wait for the lookup,
    # and the lookup, before it has said what it has left.
    monkeypatch.setattr(request_deadline.Deadline, "_at_expiry", lambda _: None)
    outer = request_deadline.Deadline(0.0, transport="graphql", setting="limits.graphql_timeout")
    try:
        with request_deadline.bound(outer):
            seen = await _remaining_in_lookup()
    finally:
        outer.stop()
    assert seen["left"] == 0.0  # type: ignore[index]


async def test_a_lookup_with_no_start_deadline_has_the_mcp_timeout():
    seen = await _remaining_in_lookup()
    assert seen["left"] > request_timeout_for("mcp") - 5  # type: ignore[index]


async def test_a_called_agent_stops_when_the_starts_deadline_passes(desk, monkeypatch):
    """Its turn is closed then, which stops the tool calls it has at work."""
    closed: list[bool] = []

    async def hanging(*_: Any, **__: Any) -> Any:
        try:
            await asyncio.sleep(30)
            yield {"type": "text", "text": "late"}
        finally:
            closed.append(True)

    monkeypatch.setattr(chat_mod, "run_chat", hanging)
    began = time.monotonic()
    with _As(), request_deadline.within(0.5), pytest.raises(ApiError) as failed:
        await _call(desk)
    assert time.monotonic() - began < 10
    assert failed.value.code == "agents.call_failed"
    assert closed == [True]


# -- absent from what a person not entitled to it gets ---------------------------------------------


@pytest.fixture
def entitled(monkeypatch):
    """``entitled(False)``: the person is withheld every agent; True: none."""

    def _set(value: bool) -> None:
        def withheld(_state: Any, _role: str, command: Any) -> bool:
            return not value and as_command.is_agent(command)

        monkeypatch.setattr(as_command, "withheld", withheld)
        monkeypatch.setattr(action_exec, "withheld", withheld)

    return _set


def _role_schema() -> Any:
    from provisa.compiler import naming
    from provisa.compiler.schema_gen import generate_schema
    from tests.unit.test_req1929_command_routes import _si

    naming.configure(gql="apollo_graphql", sql="snake")
    return generate_schema(_si("analyst"))


def _pets_state() -> Any:
    from tests.unit.test_req1929_command_routes import _ADD_PET, _FIND_PETS, _PET_DESK

    return SimpleNamespace(
        tracked_functions={"find_pets": _FIND_PETS, "add_pet": _ADD_PET, "pet_desk": _PET_DESK}
    )


@pytest.mark.parametrize("is_entitled", [False, True])
def test_the_graphql_schema_has_an_agent_only_for_a_person_entitled_to_it(entitled, is_entitled):
    from graphql import graphql_sync

    entitled(is_entitled)
    from provisa.api import person_schema

    schema = _role_schema()
    served = person_schema.served_schema(_pets_state(), "analyst", schema)
    fields = served.query_type.fields  # type: ignore[union-attr]
    assert ("petDesk" in fields) is is_entitled
    assert "findPets" in fields
    assert (served is schema) is is_entitled
    result = graphql_sync(served, "{ __schema { queryType { fields { name } } } }")
    named = {f["name"] for f in result.data["__schema"]["queryType"]["fields"]}  # type: ignore[index]
    assert ("petDesk" in named) is is_entitled
    if not is_entitled:
        # Kept: one derived schema for each set of agents withheld.
        assert person_schema.served_schema(_pets_state(), "analyst", schema) is served


@pytest.mark.parametrize("is_entitled", [False, True])
def test_the_proto_has_an_agents_rpc_only_for_a_person_entitled_to_it(entitled, is_entitled):
    from provisa.grpc.proto_gen import generate_proto
    from tests.unit.test_req1929_command_routes import _si

    from provisa.api import person_schema

    entitled(is_entitled)
    proto = generate_proto(_si("analyst"))
    assert "rpc CallPetDesk(PetDeskRequest)" in proto  # the role's, built with no person
    served = person_schema.served_proto(_pets_state(), "analyst", proto)
    assert ("CallPetDesk" in served) is is_entitled
    assert ("message PetDeskRequest" in served) is is_entitled
    assert "rpc CallFindPets(FindPetsRequest)" in served
    if not is_entitled:
        from provisa.grpc.descriptor import OrgDescriptor

        assert OrgDescriptor(served).method("CallPetDesk") is None  # it compiles, without it


@pytest.mark.anyio
@pytest.mark.parametrize("is_entitled", [False, True])
async def test_rest_and_jsonapi_describe_and_serve_an_agent_only_for_a_person_entitled_to_it(
    api_1929, entitled, is_entitled
):
    from tests.unit.test_req1929_command_routes import _as

    entitled(is_entitled)
    for prefix in ("/data/rest", "/data/jsonapi"):
        headers = _as("analyst", {"accept": "application/vnd.api+json"} if "json" in prefix else {})
        spec = await api_1929.client.get(f"{prefix}/openapi.json", headers=_as("analyst"))
        assert spec.status_code == 200, spec.text
        paths = spec.json()["paths"]
        assert ("/petstore/commands/pet_desk" in paths) is is_entitled, prefix
        assert "/petstore/commands/find_pets" in paths
        read = await api_1929.client.get(
            f"{prefix}/petstore/commands/pet_desk",
            params={"question": "Which pets?"},
            headers=headers,
        )
        assert (read.status_code == 200) is is_entitled, (prefix, read.text)


@pytest.mark.parametrize("is_entitled", [False, True])
def test_the_cypher_page_lists_an_agent_only_for_a_person_entitled_to_it(entitled, is_entitled):
    from provisa.api import person_schema
    from provisa.api.rest.cypher_router import served_commands
    from tests.unit.test_req1929_command_routes import _ROLES

    entitled(is_entitled)
    state = _pets_state()
    state.roles = _ROLES
    state.tracked_webhooks = {}
    schema = person_schema.served_schema(state, "analyst", _role_schema())
    listed = {c["command"] for c in served_commands(schema, state, "analyst")}
    assert ("pet_desk" in listed) is is_entitled
    assert "find_pets" in listed


# -- an image never runs as a page ----------------------------------------------------------------


@pytest.fixture
def api_1929(monkeypatch):
    from tests.unit import test_req1929_command_routes as routes

    return routes.api.__wrapped__(monkeypatch)  # type: ignore[attr-defined]


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("media_type", "accept", "attached"),
    [
        ("image/svg+xml", "image/*", True),
        ("image/svg+xml", "image/svg+xml", True),
        ("image/SVG+XML; charset=utf-8", "image/svg+xml", True),
        ("image/png", "image/png", False),
    ],
)
async def test_a_commands_image_is_served_so_it_never_runs_as_a_page(
    api_1929, media_type, accept, attached
):
    from tests.unit.test_req1929_command_routes import _as

    body = b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'
    api_1929.answer[:] = [
        {"media_type": media_type, "content": base64.b64encode(body).decode(), "caption": "c"}
    ]
    resp = await api_1929.client.get(
        "/data/rest/petstore/commands/find_pets",
        params={"status": "available"},
        headers=_as("analyst", {"accept": accept}),
    )
    assert resp.status_code == 200, resp.text
    assert resp.content == body
    assert resp.headers["x-content-type-options"] == "nosniff"
    assert "sandbox" in resp.headers["content-security-policy"]
    assert "default-src 'none'" in resp.headers["content-security-policy"]
    assert (resp.headers.get("content-disposition") == "attachment") is attached


# -- a view calls no agent -------------------------------------------------------------------------


async def test_a_view_calling_an_agent_is_refused_naming_both(desk):
    from provisa.core.repositories.integrity import ViewCallsAgent, refuse_view_calling_agent

    async with desk.db.acquire() as conn:
        with pytest.raises(ViewCallsAgent, match="'sales_view'.*'sales_desk'"):
            await refuse_view_calling_agent(
                conn, "sales_view", f"SELECT s.region FROM sales_desk('{QUESTION}') AS s"
            )
        # A view calling a set-returning function that is no agent is not refused for it.
        await refuse_view_calling_agent(conn, "numbers", "SELECT * FROM generate_series(1, 3)")


async def test_an_agent_a_view_calls_is_refused_naming_both(desk):
    from sqlalchemy import insert

    from provisa.core.repositories.integrity import ViewCallsAgent
    from provisa.core.schema_org import metadata

    tables = metadata.tables["registered_tables"]
    async with desk.db.acquire() as conn:
        await conn.execute_core(
            insert(metadata.tables["sources"]).values(id="__derived__", type="derived")
        )
        await conn.execute_core(
            insert(tables).values(
                source_id="__derived__",
                domain_id="sales",
                schema_name="public",
                table_name="desk_view",
                view_sql="SELECT * FROM tax_desk('What is owed?')",
            )
        )
        with pytest.raises(ViewCallsAgent, match="'desk_view'.*'tax_desk'"):
            await agent_repo.upsert(conn, Agent(**_named("tax_desk", [])))


# -- the wiring: each surface reads the schema and proto as the person is served them -------------


@pytest.mark.parametrize("endpoint", ["get_sdl", "get_introspection"])
@pytest.mark.parametrize("is_entitled", [False, True])
async def test_sdl_and_introspection_show_an_agent_only_to_a_person_entitled_to_it(
    monkeypatch, entitled, endpoint, is_entitled
):
    import provisa.api.app as appmod
    from provisa.api.data import sdl

    entitled(is_entitled)
    pets = _pets_state()
    monkeypatch.setattr(appmod.state, "schemas", {"analyst": _role_schema()}, raising=False)
    monkeypatch.setattr(appmod.state, "tracked_functions", pets.tracked_functions, raising=False)
    monkeypatch.setattr(appmod.state, "config", None, raising=False)
    request = SimpleNamespace(state=SimpleNamespace(role="analyst"))
    resp = await getattr(sdl, endpoint)(request, None, None, x_role=None)
    said = resp if isinstance(resp, str) else json.dumps(resp, default=str)
    if hasattr(resp, "body"):
        said = resp.body.decode()
    assert ("petDesk" in said) is is_entitled
    assert "findPets" in said


@pytest.mark.parametrize("is_entitled", [False, True])
async def test_the_proto_download_has_an_agents_rpc_only_for_a_person_entitled_to_it(
    monkeypatch, entitled, is_entitled
):
    import provisa.api.app as appmod
    from provisa.api import acting_role
    from provisa.api.data import endpoint_dev
    from provisa.grpc.proto_gen import generate_proto
    from tests.unit.test_req1929_command_routes import _si

    entitled(is_entitled)
    _role_schema()  # the naming convention the proto is written in
    pets = _pets_state()
    monkeypatch.setattr(acting_role, "named_role", lambda _request, named: named)
    monkeypatch.setattr(
        appmod.state, "proto_files", {"analyst": generate_proto(_si("analyst"))}, raising=False
    )
    monkeypatch.setattr(appmod.state, "tracked_functions", pets.tracked_functions, raising=False)
    resp = await endpoint_dev.proto_endpoint("analyst", SimpleNamespace(), "")
    said = resp.body.decode()
    assert ("CallPetDesk" in said) is is_entitled
    assert "CallFindPets" in said


def test_two_people_of_one_role_each_get_their_own_service(monkeypatch):
    from provisa.grpc.descriptor import role_descriptor
    from provisa.grpc.proto_gen import generate_proto
    from tests.unit.test_req1929_command_routes import _si

    who = {"entitled": True}

    def withheld(_state: Any, _role: str, command: Any) -> bool:
        return not who["entitled"] and as_command.is_agent(command)

    monkeypatch.setattr(as_command, "withheld", withheld)
    _role_schema()  # the naming convention the proto is written in
    state = _pets_state()
    state.proto_files = {"analyst": generate_proto(_si("analyst"))}
    state.grpc_role_descriptors = {}
    for entitled_now in (True, False, True, False):
        who["entitled"] = entitled_now
        served = role_descriptor(state, "analyst")
        assert served is not None
        assert (served.method("CallPetDesk") is not None) is entitled_now
        assert served.method("CallFindPets") is not None
    assert len(state.grpc_role_descriptors) == 2  # one for each set of agents withheld


async def test_a_person_held_to_one_agent_is_served_no_field_of_another(desk):
    """With the org's own entitlement lists: alice holds refund_desk alone."""
    from graphql import GraphQLField, GraphQLObjectType, GraphQLSchema, GraphQLString

    from provisa.api import person_schema
    from tests.unit.test_agent_as_command import _hold

    await desk.store("refund_desk", contract={}, commands=[])
    fields = {
        name: GraphQLField(GraphQLString, extensions={"provisa_command": name})
        for name in ("sales_desk", "refund_desk")
    }
    schema = GraphQLSchema(query=GraphQLObjectType("Query", fields))
    await _hold(desk.org, ["sales.refund_desk"])
    with _As("alice"):
        served = person_schema.served_schema(desk.state, "viewer", schema)
    assert set(served.query_type.fields) == {"refund_desk"}  # type: ignore[union-attr]
    with _As("bob"):
        assert person_schema.served_schema(desk.state, "viewer", schema) is schema


async def test_one_graphql_document_holds_its_agent_fields_to_one_budget(
    desk, model, data, monkeypatch, guards
):
    from graphql import parse

    from provisa.api.data.endpoint import _answer_mixed_fields

    seen = _scripted(model, monkeypatch, {"sales_desk": WHOLE})
    document = parse(
        f'{{ a: sales_desk(question: "{QUESTION} 1") b: sales_desk(question: "{QUESTION} 2") }}'
    )
    selections = list(document.definitions[0].selection_set.selections)  # type: ignore[attr-defined]
    with _As():
        await _answer_mixed_fields(document, selections, [], None, desk.state, {}, "viewer", {})
    budgets = [b for _, b in seen["order"]]
    assert len(budgets) == 2
    assert len({id(b._statement) for b in budgets}) == 1
    assert len(guards) == 1 and len(guards[0].debited) == 2


async def test_one_cypher_statement_holds_its_agent_calls_to_one_budget(
    desk, model, data, monkeypatch, guards
):
    from sqlglot import exp

    from provisa.api.data.cypher_commands import CALL_MARKER, put_command_rows

    seen = _scripted(model, monkeypatch, {"sales_desk": WHOLE})
    tree = sqlglot.parse_one(
        "SELECT c.region FROM t AS c UNION ALL SELECT d.region FROM t AS d", read="postgres"
    )
    for i, table in enumerate(list(tree.find_all(exp.Table))):
        parts = ["sales_desk", '["region"]', json.dumps([f"{QUESTION} {i}"])]
        table.set(
            "this",
            exp.Anonymous(this=CALL_MARKER, expressions=[exp.Literal.string(p) for p in parts]),
        )
    with _As():
        await put_command_rows(tree, "viewer", desk.state)
    budgets = [b for _, b in seen["order"]]
    assert len(budgets) == 2
    assert len({id(b._statement) for b in budgets}) == 1
    assert len(guards) == 1 and len(guards[0].debited) == 2


async def test_a_called_agents_tool_call_at_work_is_stopped_when_the_start_passes(
    desk, model, data, monkeypatch
):
    """The real turn, its model asking a statement that never ends: the lookup is stopped."""
    from provisa.api.mcp import tools as mcp_tools
    from tests.unit.test_agents_chat_page import SALES

    stopped: list[bool] = []

    async def run_sql(*_: Any, **__: Any) -> Any:
        try:
            await asyncio.sleep(30)
        finally:
            stopped.append(True)

    monkeypatch.setattr(mcp_tools, "run_sql", run_sql)
    model.script([SALES], "done")
    began = time.monotonic()
    with _As(), request_deadline.within(1.0), pytest.raises(ApiError) as failed:
        await _call(desk)
    assert failed.value.code == "agents.call_failed"
    for _ in range(50):  # the lookup's own loop hears its cancel
        if stopped:
            break
        await asyncio.sleep(0.1)
    assert stopped == [True]
    assert time.monotonic() - began < 15


@pytest.mark.parametrize(
    "view_sql",
    [
        "SELECT sales_desk('q') AS answer",
        "SELECT s.* FROM t, LATERAL sales_desk('q') AS s",
        "SELECT * FROM Sales_Desk('q')",
        "SELECT * FROM provisa.sales_desk('q')",
    ],
)
async def test_a_view_calling_an_agent_in_any_form_is_refused(desk, view_sql):
    from provisa.core.repositories.integrity import ViewCallsAgent, refuse_view_calling_agent

    async with desk.db.acquire() as conn:
        with pytest.raises(ViewCallsAgent):
            await refuse_view_calling_agent(conn, "v", view_sql)


@pytest.mark.parametrize("is_entitled", [False, True])
def test_introspection_over_data_graphql_shows_an_agent_only_to_a_person_entitled_to_it(
    monkeypatch, entitled, is_entitled
):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from graphql import GraphQLField, GraphQLInt, GraphQLObjectType, GraphQLSchema, GraphQLString

    import provisa.api.app as app_module
    from provisa.api.data import endpoint
    from provisa.compiler import parser
    from provisa.compiler.sql_types import CompilationContext
    from tests.role_state import RoleState

    class _NoPlan:  # no plan store: every request parses
        def __init__(self, *_: Any, **__: Any) -> None:
            pass

        def cached(self) -> None:
            return None

        def document(self, schema: Any, query: str, ctx: Any, parse: Any) -> Any:
            return parse(schema, query, ctx=ctx)

    entitled(is_entitled)
    schema = GraphQLSchema(
        query=GraphQLObjectType(
            "Query",
            {
                "orders": GraphQLField(GraphQLInt),
                "petDesk": GraphQLField(GraphQLString, extensions={"provisa_command": "pet_desk"}),
            },
        )
    )
    state = RoleState(
        schemas={"analyst": schema},
        contexts={"analyst": CompilationContext(role_id="analyst")},
        rls_contexts={"analyst": object()},
        roles={"analyst": {"id": "analyst"}},
        compiled_query_cache=None,
        schema_boot_id="boot",
        schema_version=1,
        model_stamp=1,
        config=None,
        tracked_functions=_pets_state().tracked_functions,
    )
    monkeypatch.setattr(app_module, "state", state)
    monkeypatch.setattr(endpoint, "_check_role_capability", lambda role, cap: None)
    monkeypatch.setattr("provisa.security.rights.require_role", lambda roles, rid: roles[rid])
    monkeypatch.setattr(parser, "_refuse_missing_capability", lambda document, ctx: None)
    monkeypatch.setattr(parser, "_refuse_unoffered_writes", lambda document, schema, ctx: None)
    monkeypatch.setattr("provisa.api.data.graphql_plan.PlanRequest", _NoPlan)
    app = FastAPI()
    app.include_router(endpoint.router)
    client = TestClient(app, headers={"x-provisa-role": "analyst"})
    resp = client.post(
        "/data/graphql",
        content=json.dumps({"query": "{ __schema { queryType { fields { name } } } }"}),
        headers={"content-type": "application/json"},
    )
    assert resp.status_code == 200, resp.text
    fields = {f["name"] for f in resp.json()["data"]["__schema"]["queryType"]["fields"]}
    assert ("petDesk" in fields) is is_entitled
    assert "orders" in fields


async def test_a_called_agents_own_timeout_is_not_called_the_starts(desk, monkeypatch):
    """A timeout raised inside the called agent, the start's deadline far off, is its own."""

    async def timing_out_itself(*_: Any, **__: Any) -> Any:
        raise TimeoutError("the provider took too long")
        yield  # a generator, as run_chat is

    monkeypatch.setattr(chat_mod, "run_chat", timing_out_itself)
    with (
        _As(),
        request_deadline.within(60.0),
        pytest.raises(TimeoutError, match="provider took too long"),
    ):
        await _call(desk)


@pytest.mark.parametrize("engine", ["clickhouse", "duckdb"])
async def test_a_view_calling_the_engines_own_is_not_saved(desk, monkeypatch, engine):
    """REQ-001: judged for the engine, as a read of it is."""
    from provisa.core.repositories.integrity import ViewCallsServer, refuse_view_calling_server

    monkeypatch.setattr(
        "provisa.api.app.state",
        SimpleNamespace(
            federation_engine=SimpleNamespace(dialect=engine),
            tracked_functions={},
            tracked_webhooks={},
        ),
    )
    body = "SELECT hostName() AS h FROM sales.orders"
    async with desk.db.acquire() as conn:
        if engine == "clickhouse":
            with pytest.raises(ViewCallsServer, match="'host_view'.*'hostname'"):
                await refuse_view_calling_server(conn, "host_view", body)
        else:
            await refuse_view_calling_server(conn, "host_view", body)
        await refuse_view_calling_server(conn, "numbers", "SELECT lower(region) FROM sales.orders")
