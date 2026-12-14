# Copyright (c) 2026 Kenneth Stott
# Canary: a6079d77-4310-4322-9532-f4d53fedb9b7
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An MCP session is every worker's (REQ-1900): whichever worker a request of it reaches answers it.

Each test serves one platform state store with two MCP servers, as two workers of a deployment
do, and sends a client's requests to them in turn. The caller is authenticated on every request.
"""

from __future__ import annotations

import itertools
import json
from collections.abc import AsyncGenerator
from contextlib import AsyncExitStack, asynccontextmanager
from datetime import timedelta
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from provisa.api.mcp import server as mcp_server
from provisa.api.mcp import tool_groups
from tests.role_state import RoleState
from tests.unit.mcp_local_principal import act_for
from tests.unit.mcp_session_store import session_db

pytestmark = pytest.mark.unit

_BASE = "http://127.0.0.1:8000"
_ACCEPT = {"accept": "application/json, text/event-stream"}
_JSON = {"content-type": "application/json"}


@pytest.fixture
def state(tmp_path, monkeypatch) -> Any:
    from provisa.security.rights import Capability

    monkeypatch.setenv("PROVISA_MCP_ROLE", "analyst")
    built = RoleState(
        contexts={"analyst": object()},
        roles={"analyst": {"id": "analyst", "capabilities": [c.value for c in Capability]}},
        org_id="default",
        idp_entitlements={},
        multitenancy=False,
        platform_state_db=session_db(tmp_path),
    )
    act_for(monkeypatch, built)
    return built


class _InTurn(httpx.AsyncBaseTransport):
    """Each request to the next worker, as the kernel spreads new connections over them."""

    def __init__(self, apps: list[Any], registered: set[str]) -> None:
        self._next = itertools.cycle([httpx.ASGITransport(app=app) for app in apps])
        self.registered = registered  # every tool the servers list in full mode

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        return await next(self._next).handle_async_request(request)


@asynccontextmanager
async def _workers(state: Any, count: int = 2) -> AsyncGenerator[_InTurn]:
    async with AsyncExitStack() as running:
        apps = []
        registered: set[str] = set()
        for _ in range(count):
            mcp = mcp_server.build_mcp_server(state)
            apps.append(mcp_server.mcp_http_app(mcp, state, require_token=False))
            registered = {t.name for t in await mcp.list_tools()}
            await running.enter_async_context(mcp.session_manager.run())
        yield _InTurn(apps, registered)


@asynccontextmanager
async def _client(workers: _InTurn, query: str = "") -> AsyncGenerator[Any]:
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    async with httpx.AsyncClient(transport=workers, base_url=_BASE, timeout=30) as http:
        async with streamable_http_client(f"{_BASE}/mcp{query}", http_client=http) as (r, w, _):
            async with ClientSession(r, w, read_timeout_seconds=timedelta(seconds=20)) as session:
                await session.initialize()
                yield session


async def test_every_worker_answers_a_session_one_of_them_opened(state):
    async with _workers(state) as workers:
        async with _client(workers, "?tools=full") as session:
            for _ in range(4):
                names = {t.name for t in (await session.list_tools()).tools}
                assert names == workers.registered
                await session.send_ping()


async def test_a_group_added_on_one_worker_is_listed_by_every_worker(state):
    async with _workers(state) as workers:
        async with _client(workers, "?tools=sip") as session:
            for add in ("statistics", "graph"):
                await session.call_tool(tool_groups.CATALOG_TOOL, {"add": add})
            wanted = {
                t
                for t in workers.registered
                if tool_groups.GROUP_OF[t] in tool_groups.SIP_GROUPS | {"statistics", "graph"}
            }
            for _ in range(4):
                assert {t.name for t in (await session.list_tools()).tools} == wanted
        async with _client(workers, "?tools=sip") as another:
            names = {t.name for t in (await another.list_tools()).tools}
    assert "describe" not in names  # what one session added is not another's


def _initialize() -> dict[str, Any]:
    return {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "t", "version": "1"},
        },
    }


_PING = {"jsonrpc": "2.0", "id": 2, "method": "ping"}


async def _opened(http: httpx.AsyncClient, **headers: str) -> str:
    answer = await http.post("/mcp", json=_initialize(), headers={**_ACCEPT, **headers})
    assert answer.status_code == 200, answer.text
    return answer.headers["mcp-session-id"]


async def test_a_session_ended_on_one_worker_is_over_on_every_worker(state):
    async with _workers(state) as workers:
        async with httpx.AsyncClient(transport=workers, base_url=_BASE) as http:
            session = {**_ACCEPT, "mcp-session-id": await _opened(http)}
            for _ in range(2):
                assert (await http.post("/mcp", json=_PING, headers=session)).status_code == 200
            assert (await http.delete("/mcp", headers=session)).status_code == 200
            for _ in range(2):
                assert (await http.post("/mcp", json=_PING, headers=session)).status_code == 404


async def test_a_session_ended_by_a_role_probe_is_over_on_every_worker(state, monkeypatch):
    # REQ-2076: the worker that saw the probe is not the only one to refuse the session.
    from provisa.security import role_probe

    async def _recorded(_probe: Any) -> None:
        return None

    monkeypatch.setattr(role_probe, "record", _recorded)
    call = {
        "jsonrpc": "2.0",
        "id": 3,
        "method": "tools/call",
        "params": {"name": "list_schemas", "arguments": {"role": "admin"}},
    }
    async with _workers(state) as workers:
        async with httpx.AsyncClient(transport=workers, base_url=_BASE) as http:
            session = {**_ACCEPT, "mcp-session-id": await _opened(http)}
            refused = await http.post("/mcp", json=call, headers=session)
            assert "not among the roles" in refused.text
            for _ in range(2):
                assert (await http.post("/mcp", json=_PING, headers=session)).status_code == 404


@pytest.fixture
def bearers(monkeypatch) -> dict[str, str]:
    """The bearer tokens now valid, each naming its user; a test removes one to revoke it."""
    valid = {"token-alice": "alice", "token-bob": "bob"}

    async def _validate(token: str, _state: Any) -> Any:
        if token not in valid:
            raise PermissionError("token revoked")
        return SimpleNamespace(
            user_id=valid[token], roles=["analyst"], raw_claims={}, entitlements_claim=None
        )

    async def _roles(_identity: Any, _state: Any, _org_id: str) -> tuple[str, list[str]]:
        return "analyst", ["analyst"]

    async def _ready(_org_id: str) -> None:
        return None

    async def _not_suspended(*_args: Any) -> bool:
        return False

    from provisa.api import app as app_module
    from provisa.security import role_probe

    monkeypatch.setattr(mcp_server, "_validate_mcp_token", _validate)
    monkeypatch.setattr(mcp_server, "_roles_for_identity", _roles)
    monkeypatch.setattr(app_module, "ensure_serving_runtime", _ready)
    monkeypatch.setattr(role_probe, "suspended", _not_suspended)
    return valid


async def test_the_caller_is_authenticated_on_every_request_of_a_session(state, bearers):
    async with _workers(state) as workers:
        async with httpx.AsyncClient(transport=workers, base_url=_BASE) as http:
            alice = {"authorization": "Bearer token-alice"}
            session = {**_ACCEPT, "mcp-session-id": await _opened(http, **alice)}

            async def _ping(**headers: str) -> int:
                return (
                    await http.post("/mcp", json=_PING, headers={**session, **headers})
                ).status_code

            assert [await _ping(**alice) for _ in range(2)] == [200, 200]
            # Another user's credential, or none, does not reach alice's session on any worker:
            # the answer is the one a session that does not exist gets.
            assert [await _ping(authorization="Bearer token-bob") for _ in range(2)] == [404, 404]
            assert [await _ping() for _ in range(2)] == [404, 404]
            del bearers["token-alice"]
            assert [await _ping(**alice) for _ in range(2)] == [401, 401]


async def test_the_log_level_a_client_set_holds_on_every_worker(state, monkeypatch):
    from provisa.core.statement_warnings import ServerWarning, warn

    async def _run_sql(*_args: Any, **_kwargs: Any) -> dict:
        warn(ServerWarning("row_limit", "the answer was cut"))
        return {"rows": []}

    monkeypatch.setattr(mcp_server.tools, "run_sql", _run_sql)
    call = {
        "jsonrpc": "2.0",
        "id": 4,
        "method": "tools/call",
        "params": {"name": "run_sql", "arguments": {"sql": "SELECT 1"}},
    }
    async with _workers(state) as workers:
        async with httpx.AsyncClient(transport=workers, base_url=_BASE) as http:
            session = {**_ACCEPT, "mcp-session-id": await _opened(http)}

            async def _notified() -> list[bool]:
                answers = [await http.post("/mcp", json=call, headers=session) for _ in range(2)]
                return ["notifications/message" in a.text for a in answers]

            assert await _notified() == [True, True]
            level = {"jsonrpc": "2.0", "id": 5, "method": "logging/setLevel"}
            answer = await http.post(
                "/mcp", json={**level, "params": {"level": "error"}}, headers=session
            )
            assert answer.status_code == 200 and "error" not in json.loads(
                next(ln for ln in answer.text.splitlines() if ln.startswith("data:"))[5:]
            )
            assert await _notified() == [False, False]


async def test_the_license_notice_is_sent_once_in_a_session_whichever_workers_serve_it(
    state, monkeypatch
):
    # REQ-1137. Each worker process keeps its own notice limiter; the session's record decides.
    from provisa.licensing import emit

    async def _run_sql(*_args: Any, **_kwargs: Any) -> dict:
        return {"rows": []}

    monkeypatch.setattr(mcp_server.tools, "run_sql", _run_sql)
    call = {
        "jsonrpc": "2.0",
        "id": 6,
        "method": "tools/call",
        "params": {"name": "run_sql", "arguments": {"sql": "SELECT 1"}},
    }
    expired = SimpleNamespace(should_nag=True, nag_text="the trial period has elapsed")
    was = emit.current_state()
    try:
        async with _workers(state) as workers:
            async with httpx.AsyncClient(transport=workers, base_url=_BASE) as http:
                told = []
                for _ in range(2):
                    session = {**_ACCEPT, "mcp-session-id": await _opened(http)}
                    for _ in range(3):
                        emit.set_state(expired)  # type: ignore[arg-type]  # a fresh limiter
                        answer = await http.post("/mcp", json=call, headers=session)
                        told.append("the trial period has elapsed" in answer.text)
    finally:
        emit.set_state(was)
    assert told == [True, False, False] * 2


async def test_a_request_outside_a_session_is_refused_and_a_refused_opening_opens_none(state):
    async with _workers(state) as workers:
        async with httpx.AsyncClient(transport=workers, base_url=_BASE) as http:
            assert (await http.post("/mcp", json=_PING, headers=_ACCEPT)).status_code == 400
            assert (await http.get("/mcp", headers=_ACCEPT)).status_code == 400
            assert (await http.delete("/mcp", headers=_ACCEPT)).status_code == 400
            unaccepted = await http.post(
                "/mcp", json=_initialize(), headers={"accept": "text/plain"}
            )
            assert unaccepted.status_code == 406 and "mcp-session-id" not in unaccepted.headers
            oversized = await http.post(
                "/mcp", content=b" " * (5 * 1024 * 1024), headers=_ACCEPT | _JSON
            )
            assert oversized.status_code == 413
