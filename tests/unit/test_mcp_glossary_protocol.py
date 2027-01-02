# Copyright (c) 2026 Kenneth Stott
# Canary: 4e8b2d61-9c5f-4a7e-b0d3-7f2c6a1e8d99
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""REQ-1387: search_terms through the MCP protocol layer, not just the tools module.

FastMCP's call_tool drives the registered closure with real argument marshalling, so
this pins what an MCP client actually receives: the tool is registered, the role gate
fires through the protocol, and the term payload round-trips serialization.
"""

# Requirements: REQ-1387

from __future__ import annotations

import json
import types
from contextlib import asynccontextmanager
from typing import Any

import pytest
import sqlglot
from sqlalchemy import insert

import provisa.api.app as appmod
from provisa.core.models import Column, Table
from provisa.core.repositories import glossary as glossary_repo
from provisa.core.repositories import table as table_repo
from provisa.core.schema_org import domains, sources
from tests.role_state import RoleState
from tests.system_commands import grant_system_commands
from tests.unit.mcp_local_principal import act_for

pytestmark = pytest.mark.asyncio


@asynccontextmanager
async def _server(control_plane):
    from provisa.api.mcp.server import build_mcp_server

    with control_plane.engine().begin() as c:
        c.exec_driver_sql('SET LOCAL search_path TO "org_default"')
        c.execute(insert(domains).values(id="d", description=""))
        c.execute(insert(sources).values(id="__derived__", type="postgresql"))
    db = control_plane.org()
    async with db.acquire() as conn:
        await table_repo.upsert(
            conn,
            Table(
                source_id="__derived__",
                domain_id="d",
                schema_name="s",
                table_name="orders",
                columns=[Column(name="cust_id", data_type="text", visible_to=[])],
                view_sql="SELECT 1",
            ),
        )
    state = grant_system_commands(
        RoleState(
            contexts={"analyst": object()},
            model_db=db,
            tenant_db=db,
            # REQ-1591: the search narrows to the domains the ROLE reaches; "*" is unlimited.
            roles={"analyst": {"domain_access": ["*"]}},
            idp_entitlements={},
            # A command call is audited (REQ-1008): the model generation its record names, the
            # org's record database it lands in, and no meter or Hot-count store.
            model_stamp=1,
            record_db=db,
            admin_db=None,
            hot_counts=None,
            tables=[],
        ),
        "analyst",
    )
    yield build_mcp_server(state), state


def _reader() -> Any:
    """The assistant's request: a person acting as ``analyst``, who may read the glossary."""
    identity = types.SimpleNamespace(user_id="u1", roles=["analyst"], acting_roles=["analyst"])
    return types.SimpleNamespace(
        state=types.SimpleNamespace(identity=identity, active_org_id="acme", role="analyst")
    )


async def test_search_terms_is_a_registered_tool(control_plane):
    async with _server(control_plane) as (server, _state):
        names = {t.name for t in await server.list_tools()}
        assert "search_terms" in names


async def test_search_terms_round_trips_through_the_protocol(control_plane, monkeypatch):
    monkeypatch.setenv("PROVISA_MCP_ROLE", "analyst")  # stdio names roles within its pin
    act_for(monkeypatch)  # REQ-1105: and the principal it acts for
    async with _server(control_plane) as (server, state):
        # Derived and a draft, so the protocol offers nothing: an agent sees what a steward
        # approved (REQ-1387).
        empty = await server.call_tool("search_terms", {"query": "customer", "role": "analyst"})
        # No hits serializes as no content blocks, so the structured half carries the answer.
        assert empty[1] == {"result": []}
        async with state.model_db.acquire() as conn:
            term = (await glossary_repo.list_terms(conn))[0]
            await glossary_repo.set_definition(conn, term["id"], "The buyer.")
            await glossary_repo.approve_term(conn, term["id"], by=None)
        content = await server.call_tool("search_terms", {"query": "customer", "role": "analyst"})
        blocks = content[0] if isinstance(content, tuple) else content
        payload = json.loads(blocks[0].text)
        term = payload[0] if isinstance(payload, list) else payload
        assert term["name"] == "customer"
        assert (term["status"], term["grounding"]) == ("approved", "grounded")
        assert term["refs"][0]["column_name"] == "cust_id"


async def test_an_ungrounded_approved_term_is_the_same_hit_on_every_surface(
    control_plane, monkeypatch
):
    """REQ-1387 (TWO KINDS OF SEARCH): an approved term tied to no data is found, told as not
    grounded, alike by the MCP tool, by the statement HTTP runs, and by the assistant's statement
    (every identifier quoted, so its call is composed by localization) and its term tool."""
    from provisa.api import search_commands
    from provisa.api.mcp import chat
    from provisa.api.mcp.sql_quoting import quote_identifiers
    from provisa.pgwire._pipeline import _localize_inline_commands, execute_sql_batch

    monkeypatch.setenv("PROVISA_MCP_ROLE", "analyst")
    act_for(monkeypatch)
    async with _server(control_plane) as (server, state):
        state.roles["analyst"] |= {"capabilities": ["glossary_read"], "own_domain_access": ["*"]}
        monkeypatch.setattr(appmod.state, "roles", state.roles, raising=False)
        monkeypatch.setattr(
            appmod.state, "role_build_inputs", {"withdrawn_tables": []}, raising=False
        )
        async with state.model_db.acquire() as conn:
            term_id = await glossary_repo.create_abstract_term(
                conn, "churn risk", definition="How likely a buyer leaves.", domains={"d"}
            )
            await glossary_repo.approve_term(conn, term_id, by=None)
        answered = await server.call_tool("search_terms", {"query": "churn", "role": "analyst"})
        [hit] = answered[1]["result"]
        sql = "SELECT * FROM provisa.search_terms('churn')"
        over_http = await execute_sql_batch(sql, "analyst", state)
        quoted, error = quote_identifiers(sql)
        assert error is None
        composed = sqlglot.parse_one(quoted, read="postgres")
        assert await _localize_inline_commands(composed, "analyst", state)
        listed = await chat._dispatch_tool(
            state, "analyst", "list_glossary_terms", {"q": "churn"}, scope=None, request=_reader()
        )
    assert (hit["id"], hit["status"], hit["grounding"]) == (term_id, "approved", "not_grounded")
    assert [hit[k] for k in ("refs", "bindings", "paths", "commands")] == [[], [], [], []]
    rows = [dict(zip(over_http.column_names, row)) for row in over_http.rows]
    assert search_commands.terms_from_rows(rows) == [hit]
    told = {literal.this for literal in composed.find_all(sqlglot.exp.Literal)}
    assert {"churn risk", "approved", "not_grounded"} <= told
    assert [(t["id"], t["status"], t["grounding"]) for t in listed] == [
        (term_id, "approved", "not_grounded")
    ]


async def test_unknown_role_fails_through_the_protocol(control_plane, monkeypatch):
    monkeypatch.setenv("PROVISA_MCP_ROLE", "nobody")  # pinned, yet no role the model knows
    act_for(monkeypatch)
    async with _server(control_plane) as (server, _state):
        # REQ-1008: provisa.search_terms admits no role the model does not hold.
        with pytest.raises(Exception, match="no acting role"):
            await server.call_tool("search_terms", {"query": "customer", "role": "nobody"})
