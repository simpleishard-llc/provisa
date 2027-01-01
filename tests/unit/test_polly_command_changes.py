# Copyright (c) 2026 Kenneth Stott
# Canary: 3d9a6f27-81c4-4e5b-a0f2-6b7c1e84d935
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Polly shows a command that changes data and runs it only once the person confirms (REQ-2114).

Her call_command of a mutation is handed to the person's browser as the admin_request it is, as
her admin mutations are, and nothing runs until their own session sends it. A command that reads,
or that changes only the person's own graph session, runs at once; another MCP client's call runs
as before.
"""

# Requirements: REQ-2114, REQ-2246, REQ-2253

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from provisa.api.mcp import chat, command_tools, status, tool_commands
from provisa.core import builtin_commands
from provisa.security import selected_domains
from tests.unit.test_mcp_chat import (
    _a_configured_vendor_key,  # noqa: F401  (autouse fixture: the readiness check needs a key)
    _block,
    _install_fake_aisuite,
    _install_fake_anthropic,
    _state,
)

_REGISTERED = {
    "archive_orders": {
        "name": "archive_orders",
        "description": "Archives the orders placed before a day. One row: archived.",
        "domain_id": "sales",
        "kind": "mutation",
        "impl_kind": "python",
        "arguments": [{"name": "before", "type": "text"}],
        "visible_to": ["analyst"],
        "language_bindings": {"mcp": {"name": "archive_old_orders"}},
    },
    "count_orders": {
        "name": "count_orders",
        "description": "Counts the orders.",
        "domain_id": "sales",
        "kind": "query",
        "impl_kind": "python",
        "arguments": [],
        "visible_to": ["analyst"],
        "language_bindings": {"mcp": {"name": "count_orders"}},
    },
}
_HOOK = {
    "name": "notify_buyer",
    "description": "",
    "domain_id": "sales",
    "arguments": [],
    "visible_to": ["analyst"],
    "language_bindings": {"mcp": {"name": "notify_buyer"}},
}


@pytest.fixture
def state():
    """The chat's stand-in, its analyst granted every command Provisa ships and three of the
    organization's own: a change, a read and a webhook."""
    st = _state()
    st.tracked_functions = {
        **{f["name"]: {**f, "visible_to": ["analyst"]} for f in builtin_commands.declared()},
        **_REGISTERED,
    }
    st.tracked_webhooks = {"notify_buyer": _HOOK}
    st.roles = {
        "analyst": {
            "id": "analyst",
            "description": "Reads and changes sales.",
            "capabilities": ["command_execution", "query_development"],
            "domain_access": ["sales", "meta"],
        }
    }
    return st


@pytest.fixture
def ran(monkeypatch):
    """Each command run: its registered name, its arguments, the role and the domains bound."""
    from provisa.api.data import action_exec

    calls: list[tuple] = []

    async def invoke(name, args, _state, role):
        calls.append((name, dict(args), role, selected_domains.current()))
        return [{"done": 1}]

    monkeypatch.setattr(action_exec, "invoke_tracked_function", invoke)
    return calls


@pytest.fixture(params=["anthropic", "openai"])
def turn(request, monkeypatch, state):
    """Runs a turn whose model makes one call_command and then answers; returns its events."""

    async def _run(call_input: dict, **kwargs) -> list[dict]:
        if request.param == "anthropic":
            called = SimpleNamespace(
                content=[_block(type="tool_use", name="call_command", input=call_input, id="c1")],
                stop_reason="tool_use",
            )
            said = SimpleNamespace(
                content=[_block(type="text", text="That is all.")], stop_reason="end_turn"
            )
            _install_fake_anthropic(monkeypatch, [called, said])
        else:

            async def _vendor(_state):
                return "openai"

            async def _model(_state):
                return "gpt-x"

            async def _routing(_state, _vendor, _model):
                return "openai:gpt-x", {"openai": {"api_key": "k"}}

            async def _ready(_state):
                return True, ""

            monkeypatch.setattr(chat, "_resolve_vendor", _vendor)
            monkeypatch.setattr(chat, "_resolve_model", _model)
            monkeypatch.setattr(chat, "_resolve_aisuite_routing", _routing)
            monkeypatch.setattr(chat, "_llm_configured", _ready)
            function = SimpleNamespace(name="call_command", arguments=json.dumps(call_input))
            replies = [
                SimpleNamespace(
                    content=None, tool_calls=[SimpleNamespace(id="c1", function=function)]
                ),
                SimpleNamespace(content="That is all.", tool_calls=[]),
            ]
            _install_fake_aisuite(
                monkeypatch,
                [
                    SimpleNamespace(choices=[SimpleNamespace(message=m, finish_reason=reason)])
                    for m, reason in zip(replies, ["tool_calls", "stop"], strict=True)
                ],
            )
        asked = [{"role": "user", "content": "go"}]
        return [ev async for ev in chat.run_chat(state, "analyst", asked, **kwargs)]

    return _run


_ARCHIVE = {"name": "archive_old_orders", "arguments": {"before": "2026-01-31"}}


class TestInTheChat:
    async def test_a_change_waits_for_the_persons_yes(self, turn, ran):
        events = await turn(_ARCHIVE)
        [waiting] = [e for e in events if e["type"] == "awaiting_client_tools"]
        [call] = waiting["pending"]
        assert (call["id"], call["name"]) == ("c1", "admin_request")
        assert call["input"] == {
            "method": "POST",
            "path": "/admin/mcp/call-command",
            "body": _ARCHIVE,
            "summary": (
                "Run the command archive_old_orders: Archives the orders placed before a day."
            ),
        }
        assert ran == []

    async def test_the_proposal_carries_the_domains_selected(self, turn, ran):
        events = await turn(_ARCHIVE, domains=["sales", "hr"])
        [waiting] = [e for e in events if e["type"] == "awaiting_client_tools"]
        assert waiting["pending"][0]["input"]["body"] == {**_ARCHIVE, "domains": ["sales"]}
        assert ran == []

    async def test_a_read_runs_at_once(self, turn, ran):
        events = await turn({"name": "count_orders", "arguments": {}})
        assert "awaiting_client_tools" not in {e["type"] for e in events}
        assert ran == [("count_orders", {}, "analyst", None)]

    async def test_a_change_to_the_persons_graph_session_alone_runs_at_once(self, turn, ran):
        events = await turn({"name": "clear_graph_session", "arguments": {}})
        assert "awaiting_client_tools" not in {e["type"] for e in events}
        assert ran == [("provisa.graph_clear", {}, "analyst", None)]

    async def test_arguments_it_does_not_take_are_refused_before_the_person_is_asked(
        self, turn, ran
    ):
        events = await turn({"name": "archive_old_orders", "arguments": {"since": "x"}})
        assert "awaiting_client_tools" not in {e["type"] for e in events}
        assert [e["is_error"] for e in events if e["type"] == "tool_result"] == [True]
        assert ran == []

    async def test_a_name_that_is_no_text_is_a_failed_call_not_a_failed_turn(self, turn, ran):
        events = await turn({"name": ["archive_old_orders"], "arguments": {}})
        assert [e["is_error"] for e in events if e["type"] == "tool_result"] == [True]
        assert events[-1]["type"] == "done" and ran == []


class TestWhichAreChanges:
    def test_every_change_provisa_ships_is_confirmed_but_the_graph_sessions_own(self, state):
        """Each shipped command by the name call_command takes for it."""
        confirmed, at_once = set(), set()
        for command in builtin_commands.declared():
            name = command_tools.mcp_name(command) or command["language_bindings"].get(
                "cypher", {}
            ).get("name", command["name"])
            asks = command_tools.change(state, "analyst", name) is not None
            (confirmed if asks else at_once).add(command["name"])
        mutations = {c["name"] for c in builtin_commands.declared() if c["kind"] == "mutation"}
        # Each algorithm's write mode sets its result in the caller's own graph session.
        writes = {n for n in mutations if n.startswith("gds_") and n.endswith("_write")}
        assert {"gds_page_rank_write", "gds_louvain_write", "gds_k_core_write"} <= writes
        own = {"provisa.graph_clear", *writes}
        assert confirmed == mutations - own
        assert {"provisa.remove_table", "provisa.refresh_mv"} <= confirmed
        assert "gds_graph_project" in at_once

    def test_a_webhook_is_a_change(self, state):
        assert command_tools.change(state, "analyst", "notify_buyer") is _HOOK

    async def test_the_tool_itself_never_runs_one(self, state, ran):
        with pytest.raises(ValueError, match="must confirm it"):
            await chat._execute_tool(state, "analyst", "call_command", _ARCHIVE, scope=None)
        assert ran == []

    async def test_a_command_the_role_is_not_granted_is_refused_and_never_proposed(self, state):
        state.tracked_functions["provisa.refresh_mv"]["visible_to"] = []
        call = {"id": "c", "name": "call_command"}
        given = {"name": "refresh_mv", "arguments": {"mv_id": "m"}}
        assert chat._proposed_commands(state, "analyst", [{**call, "input": given}], None) == (
            {},
            {},
        )
        with pytest.raises(Exception, match="Unknown command"):
            await chat._execute_tool(state, "analyst", "call_command", given, scope=None)

    async def test_another_mcp_clients_call_runs_as_before(self, state, ran):
        answer = await command_tools.call(state, "analyst", *_ARCHIVE.values())
        assert answer == {"rows": [{"done": 1}]}
        assert ran == [("archive_orders", {"before": "2026-01-31"}, "analyst", None)]


class TestOnceConfirmed:
    @pytest.fixture
    def client(self, state, monkeypatch):
        import provisa.api.app as app_mod

        monkeypatch.setattr(app_mod, "state", state, raising=False)
        monkeypatch.setattr(status, "require_capability_request", lambda *a: None)
        app = FastAPI()

        @app.middleware("http")
        async def _verified(request, call_next):
            if "x-test-role" in request.headers:
                request.state.role = request.headers["x-test-role"]
            return await call_next(request)

        app.include_router(status.router)
        return TestClient(app, headers={"x-test-role": "analyst"})

    def test_it_runs_as_the_person_within_the_domains_selected(self, client, ran):
        body = {**_ARCHIVE, "domains": ["sales"]}
        answer = client.post("/admin/mcp/call-command", json=body)
        assert answer.status_code == 200, answer.text
        assert answer.json()["rows"] == [{"done": 1}]
        assert ran == [
            ("archive_orders", {"before": "2026-01-31"}, "analyst", frozenset({"sales"}))
        ]

    def test_one_with_a_template_answers_it_for_the_chat_to_show(self, client, state, ran):
        """REQ-2466: the page and the rows it is given, beside the rows the model is told."""
        template = {"name": "archived.html", "html": "<p>archived</p>", "columns": ["done"]}
        archive = state.tracked_functions["archive_orders"]
        state.tracked_functions["archive_orders"] = {
            **archive,
            "language_bindings": {"mcp": {"name": "archive_old_orders", "template": template}},
        }
        answer = client.post("/admin/mcp/call-command", json=_ARCHIVE).json()
        assert answer["rows"] == [{"done": 1}]
        shown = answer["artifact"]
        assert (shown["kind"], shown["name"]) == ("template", "archived.html")
        assert shown["rows"] == [{"done": 1}]
        assert "archived\\u003c/p>" in shown["html"]

    def test_a_tools_command_runs(self, client, ran):
        body = {"name": "refresh_mv", "arguments": {"mv_id": "m"}}
        assert client.post("/admin/mcp/call-command", json=body).status_code == 200
        assert ran == [(tool_commands.COMMAND_OF["refresh_mv"], {"mv_id": "m"}, "analyst", None)]

    @pytest.mark.parametrize(
        ("body", "refused"),
        [
            ({"name": "no_such", "arguments": {}}, 404),
            ({"name": "archive_old_orders", "arguments": {}}, 400),
            ({"name": "archive_old_orders"}, 400),
            ({**_ARCHIVE, "domains": "sales"}, 400),
        ],
    )
    def test_a_call_it_cannot_run_is_refused(self, client, ran, body, refused):
        assert client.post("/admin/mcp/call-command", json=body).status_code == refused
        assert ran == []

    def test_no_verified_role_runs_nothing(self, client, ran):
        del client.headers["x-test-role"]
        answer = client.post("/admin/mcp/call-command", json={**_ARCHIVE, "role": "analyst"})
        assert answer.status_code == 401 and ran == []


def test_her_guidance_says_a_change_is_confirmed():
    said = " ".join(chat._SYSTEM.split())
    assert "command of kind mutation is a change: call_command shows it to the user" in said
    assert "runs at once: call it only" not in said
