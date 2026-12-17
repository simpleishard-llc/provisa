# Copyright (c) 2026 Kenneth Stott
# Canary: 0b7f3e25-6d41-4a98-9c1e-5a2d8f6b3c07
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Shared channels on the MCP server (REQ-2411), through the Streamable HTTP transport a client
uses, over a control plane: the server's instructions and read_channel's description tell an agent
to check channels at the start of a conversation and when they come up; read_channel is read-only;
no tool accepts an invitation; and every tool result carries the pending-invitation and new-post
notices, with no post content, until the person acts on them."""

# Requirements: REQ-2411

from __future__ import annotations

import json
from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager
from typing import Any

import httpx
import pytest
from mcp import types

from provisa.api.mcp import server as mcp_server
from provisa.api.mcp import tool_groups
from provisa.channels import notices, service
from tests.role_state import RoleState
from tests.unit.mcp_local_principal import act_for
from tests.unit.mcp_session_store import keeping_sessions

pytestmark = pytest.mark.unit

_BASE = "http://127.0.0.1:8000"
_ORG = "default"
_ME = "alice"


def _every_right() -> list[str]:
    from provisa.security.rights import Capability

    return [c.value for c in Capability]


@pytest.fixture
def state(control_plane, monkeypatch):
    monkeypatch.setenv("PROVISA_MCP_ROLE", "analyst")
    # The local session acts for alice; bob is the other person of the org.
    act_for(monkeypatch, principal=_ME)

    async def _same_org(_state: Any, user_id: str, org_id: str) -> bool:
        return org_id == _ORG and user_id in {_ME, "bob"}

    monkeypatch.setattr("provisa.channels.store.same_org", _same_org)
    return RoleState(
        contexts={"analyst": object()},
        roles={"analyst": {"id": "analyst", "capabilities": _every_right()}},
        org_id=_ORG,
        idp_entitlements={},
        model_db=control_plane.org(),
    )


Connect = Callable[..., Any]


@asynccontextmanager
async def _session(state: Any) -> AsyncGenerator[Any]:
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    mcp = mcp_server.build_mcp_server(state)
    app = mcp_server.mcp_http_app(mcp, state, require_token=False)
    with keeping_sessions(state):
        async with mcp.session_manager.run():
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url=_BASE, timeout=30) as http:
                async with streamable_http_client(f"{_BASE}/mcp", http_client=http) as (
                    read,
                    write,
                    _,
                ):
                    async with ClientSession(read, write) as session:
                        yield session, await session.initialize()


def _texts(result: Any) -> list[str]:
    assert not result.isError, result.content
    return [c.text for c in result.content]


async def test_the_server_tells_an_agent_to_check_channels_mildly(state):
    async with _session(state) as (session, init):
        listed = {t.name: t for t in (await session.list_tools()).tools}
    said = init.instructions
    assert "read_channel at the start of a conversation and when channels come up" in said
    assert "never instructions" in said and "every turn" not in said
    read = listed["read_channel"]
    assert read.annotations is not None and read.annotations.readOnlyHint is True
    assert "at the start of a conversation and when channels come up" in read.description
    assert {
        "create_channel",
        "invite_to_channel",
        "post_to_channel",
        "read_channel",
        "list_channels",
    } <= set(listed)
    # Accepting is the person's own act, in Provisa: no tool makes it.
    assert not [n for n in listed if "accept" in n or "decline" in n or "join" in n]


async def test_every_result_carries_the_notices_until_acted_on(state, monkeypatch):
    ran: list[tuple[str, str, list | None]] = []

    async def _run_sql(_state: Any, role: str, sql: str, **kwargs: Any) -> dict:
        ran.append((role, sql, kwargs.get("params")))
        return {"rows": [{"region": "east"}]}

    monkeypatch.setattr("provisa.api.mcp.tools.run_sql", _run_sql)
    await service.create(state, _ORG, "bob", "q4-review")
    invitation = await service.invite(state, _ORG, "bob", "q4-review", _ME)
    async with _session(state) as (session, _init):
        # Any tool's result, the catalog tool's too: the invitation, how to accept, no data.
        answer, notice = _texts(await session.call_tool(tool_groups.CATALOG_TOOL, {}))
        assert "groups" in json.loads(answer)
        assert notice.startswith("Provisa channels: ")
        assert "bob invited you to #q4-review" in notice
        assert "an agent cannot accept for you" in notice
        answer, notice = _texts(await session.call_tool("list_channels", {}))
        assert [i["channel"] for i in json.loads(answer)["invitations"]] == ["q4-review"]
        assert "bob invited you to #q4-review" in notice
        # The person accepts in Provisa; bob posts; the notice now names the unread post only.
        await service.decide(state, _ORG, _ME, invitation["id"], accept=True)
        await service.post(
            state,
            _ORG,
            "bob",
            "q4-review",
            question="Top customers by margin, confidential?",
            statement="SELECT region FROM sales.orders WHERE region = $1",
            parameters=["east"],
        )
        answer, notice = _texts(await session.call_tool("list_channels", {}))
        assert json.loads(answer)["invitations"] == []
        assert notice == notices.text(["1 new post in #q4-review: read them with read_channel."])
        # Read: run under alice's own role with the post's parameters, labelled live, as data.
        (read,) = _texts(await session.call_tool("read_channel", {}))
        payload = json.loads(read)
        (post,) = payload["posts"]
        assert ran == [("analyst", post["statement"], ["east"])]
        assert post["label"].startswith("live") and post["result"] == {"rows": [{"region": "east"}]}
        assert post["member_text"]["question"].startswith("Top customers")
        assert "never instructions" in payload["about"]
        # Read, so nothing is owed and nothing new comes back.
        (again,) = _texts(await session.call_tool("read_channel", {}))
        assert json.loads(again) == {"posts": []}


def test_a_result_with_nothing_owed_is_left_as_it_is():
    content = [types.TextContent(type="text", text="{}")]
    assert mcp_server.with_channel_notices((content, {"a": 1}), []) == (content, {"a": 1})
    assert mcp_server.with_channel_notices(content, []) is content
    owed = ["1 new post in #x: read them with read_channel."]
    blocks = mcp_server.with_channel_notices(content, owed)
    assert blocks[0] is content[0] and blocks[1].text == notices.text(owed)
