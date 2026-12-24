# Copyright (c) 2026 Kenneth Stott
# Canary: 5e7b1c94-2d63-4f08-b7a5-9c3e60d81f42
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Polly answers which commands exist from the running server's own list, and runs one.

Maintainer defect 2026-12-23: asked for graph algorithms, Polly said Provisa has no gds
procedures, though the server served them. Her tools are called here as the chat calls them: the
list holds every graph algorithm the caller's role is served, and a graph algorithm runs over a
projection of the demo's pets, whose labels are a domain's (``PetStore:Pets``), in the graph
session of the person behind the chat.
"""

# Requirements: REQ-1156, REQ-2114, REQ-2246, REQ-2448

from __future__ import annotations

from contextlib import asynccontextmanager
from dataclasses import replace
from types import SimpleNamespace

import pytest

from provisa.api import graph_session
from provisa.api.mcp import chat
from provisa.core import builtin_commands
from provisa.gql.label_map import CypherLabelMap
from tests.unit import test_gds_procedures as gds
from tests.unit.test_gds_procedures import cypher, reads, session_of  # noqa: F401

_PLAIN_GRAPH = gds._graph


def _demo_graph(pets_table: str) -> CypherLabelMap:
    """The gds tests' graph with the demo's labels: nodes keyed by their type, each labelled by
    its domain and its table, as a compiled model's are."""
    plain = _PLAIN_GRAPH(pets_table)
    return CypherLabelMap(
        nodes={
            key: replace(
                node,
                label=f"PetStore:{key}s",
                domain_label="PetStore",
                table_label=f"{key}s",
            )
            for key, node in plain.nodes.items()
        },
        relationships=plain.relationships,
        domains={"PetStore": list(plain.nodes)},
        nodes_by_table={f"{key}s": [key] for key in plain.nodes},
    )


@pytest.fixture(autouse=True)
def _demo_labels(monkeypatch):
    monkeypatch.setattr(gds, "_graph", _demo_graph)


@pytest.fixture
def state(control_plane):
    functions = {f["name"]: f for f in builtin_commands.declared()}
    for fn in functions.values():
        fn["visible_to"] = ["analyst"]  # as the build widens viewer's grant
    role = {"capabilities": ["catalog_read"], "domain_access": ["meta"]}
    roles = ("analyst", "outsider")
    return SimpleNamespace(
        tracked_functions=functions,
        tracked_webhooks={},
        undefined_commands={},
        ruled_columns={},
        meta_roles={},
        role_chains={},
        rls_contexts={},
        contexts={r: SimpleNamespace() for r in roles},
        roles={r: {"id": r, **role} for r in roles},
        federation_engine=gds._Engine(),
        model_db=control_plane.org(holds="model"),
        tenant_db=control_plane.org(holds="state"),
    )


@pytest.fixture
def sessions(monkeypatch, session_of):  # noqa: F811
    """Each principal's graph session, bound when a statement asks for it; who asked. None is
    bound until one does."""
    asked: list[tuple[str, list[str]]] = []

    @asynccontextmanager
    async def session_for(_state, user_id, claims, *, writes):
        assert not writes
        asked.append((user_id, claims))
        with session_of(user_id) as held:
            yield held

    monkeypatch.setattr(graph_session, "session_for", session_for)
    return asked


def _request(user_id: str = "ann"):
    identity = SimpleNamespace(user_id=user_id, roles=["analyst"], derived_roles={})
    return SimpleNamespace(state=SimpleNamespace(identity=identity))


async def _tool(state, name: str, args: dict, *, role: str = "analyst", user: str = "ann"):
    return await chat._execute_tool(state, role, name, args, scope=None, request=_request(user))


async def _command(state, name: str, arguments: dict, **who):
    return await _tool(state, "call_command", {"name": name, "arguments": arguments}, **who)


async def _project(state, **who) -> dict:
    answer = await _command(
        state,
        "gds.graph.project",
        {
            "graphName": "pets",
            "nodeProjection": ["PetStore:Pets", "PetStore:Vets"],
            "relationshipProjection": "TREATED_BY",
        },
        **who,
    )
    return answer["rows"][0]


class TestWhatExists:
    def test_the_chat_offers_the_servers_command_list(self):
        assert "list_commands" in {t["name"] for t in chat._TOOLS}

    async def test_every_graph_algorithm_served_is_listed_with_its_arguments(self, state):
        listed = {c["cypher"]: c for c in await _tool(state, "list_commands", {})}
        served = {
            f["language_bindings"]["cypher"]["name"]: f
            for f in builtin_commands.declared()
            if f["name"].startswith("gds_")
        }
        assert {"gds.graph.project", "gds.pageRank.stream", "gds.wcc.stream"} <= served.keys()
        assert served.keys() <= listed.keys()
        for name, fn in served.items():
            assert [a["name"] for a in listed[name]["arguments"]] == [
                a["name"] for a in fn["arguments"]
            ]
            assert listed[name]["mcp"] is None and not listed[name]["function"]

    async def test_every_command_provisa_ships_is_listed(self, state):
        listed = {c["command"]: c for c in await _tool(state, "list_commands", {})}
        assert listed.keys() == {f["name"] for f in builtin_commands.declared()}
        # each one a CALL runs has a name call_command takes
        assert not [n for n, c in listed.items() if not (c["function"] or c["mcp"] or c["cypher"])]
        assert listed["provisa.list_schemas"]["mcp"] == "list_schemas"
        functions = {c["cypher"] for c in listed.values() if c["function"]}
        assert "apoc.text.join" in functions and "gds.pageRank.stream" not in functions

    async def test_a_command_the_role_is_not_granted_is_not_listed(self, state):
        state.tracked_functions["gds_page_rank_stream"]["visible_to"] = []
        listed = {c["cypher"] for c in await _tool(state, "list_commands", {})}
        assert "gds.pageRank.stream" not in listed and "gds.wcc.stream" in listed

    def test_she_answers_what_exists_from_the_list_never_the_docs_or_memory(self):
        said = " ".join(chat._SYSTEM.split())
        assert "is answered from list_commands, never from the docs and never from memory" in said
        assert "does not exist without having asked the server for it in this turn" in said
        assert "never offer a script in place of a command the server has" in said


class TestSheRunsOne:
    async def test_page_rank_over_a_projection_of_the_demos_pets_answers_rows(
        self,
        state,
        cypher,  # noqa: F811
        sessions,
    ):
        assert graph_session.bound() is None
        made = await _project(state)
        assert (made["nodeCount"], made["relationshipCount"]) == (6, 4)
        answer = await _command(state, "gds.pageRank.stream", {"graphName": "pets"})
        known = await gds._known(state)
        scores = {known[r["nodeId"]]: r["score"] for r in answer["rows"]}
        assert answer["row_count"] == 6
        assert scores["PetStore:Vets|10"] > scores["PetStore:Pets|1"]
        assert sessions == [("ann", ["analyst"])] * 2

    @pytest.mark.parametrize(
        ("name", "writes"), [("gds.pageRank.write", True), ("gds.pageRank.stream", False)]
    )
    async def test_a_write_mode_holds_the_session_for_writing(
        self, state, monkeypatch, name, writes
    ):
        held: list[bool] = []

        @asynccontextmanager
        async def session_for(_state, _user_id, _claims, *, writes):
            held.append(writes)
            yield

        async def called(_state, _role, _name, _arguments):
            return {"rows": []}

        monkeypatch.setattr(graph_session, "session_for", session_for)
        monkeypatch.setattr(chat.command_tools, "call_cypher_only", called)
        await _command(state, name, {"graphName": "pets"})
        assert held == [writes]

    async def test_a_projection_is_not_another_persons(self, state, cypher, sessions):  # noqa: F811
        await _project(state)
        with pytest.raises(Exception, match="does not exist in the caller's graph session"):
            await _command(state, "gds.pageRank.stream", {"graphName": "pets"}, user="bo")

    async def test_a_role_not_granted_it_is_refused_by_name(self, state, sessions):
        with pytest.raises(LookupError, match="gds.pageRank.stream"):
            await _command(state, "gds.pageRank.stream", {"graphName": "g"}, role="outsider")
        assert sessions == []

    async def test_an_argument_it_does_not_declare_is_refused(self, state, sessions):
        with pytest.raises(ValueError, match="gds.pageRank.stream: .*graph_name"):
            await _command(state, "gds.pageRank.stream", {"graph_name": "g"})

    async def test_a_function_is_refused_as_a_call(self, state, sessions):
        with pytest.raises(ValueError, match="apoc.text.join is a function"):
            await _command(state, "apoc.text.join", {})

    async def test_a_deployments_command_kept_from_mcp_is_neither_listed_nor_called(
        self, state, sessions
    ):
        state.roles["analyst"]["capabilities"].append("command_execution")
        state.tracked_functions["payroll"] = {
            "name": "payroll",
            "domain_id": "meta",
            "kind": "query",
            "impl_kind": "python",
            "arguments": [],
            "visible_to": ["analyst"],
            "language_bindings": {"mcp": {"exclude": True}},
        }
        assert "payroll" not in {c["command"] for c in await _tool(state, "list_commands", {})}
        with pytest.raises(LookupError, match="payroll"):
            await _command(state, "payroll", {})
