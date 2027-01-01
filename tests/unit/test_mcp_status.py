# Copyright (c) 2026 Kenneth Stott
# Canary: 2f68455f-6808-42ba-8d07-f1aa02713b2e
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Unit tests for the MCP server status endpoint (REQ-1008).

The status reflects the SAME env config start_mcp_server reads. No fallback:
unset port => disabled/None, unset stdio role => None.
"""

from __future__ import annotations

import pytest

from provisa.api.mcp.server import build_mcp_server
from provisa.api.mcp.status import get_mcp_server, mcp_status
from tests.role_state import RoleState


def _registered_names() -> set[str]:
    """The tools the MCP server registers, read from the server the status describes."""
    from provisa.api.app import state

    return {t.name for t in build_mcp_server(state)._tool_manager.list_tools()}


class _FakeURL:
    def __init__(self, scheme: str) -> None:
        self.scheme = scheme


class _FakeRequest:
    """Minimal stand-in for the header/scheme access _resolve_mcp_url needs."""

    def __init__(self, headers: dict[str, str], scheme: str = "http") -> None:
        self.headers = headers
        self.url = _FakeURL(scheme)


@pytest.fixture(autouse=True)
def _clean_mcp_env(monkeypatch):
    # These process-env signals (set by start_mcp_server / the native launcher) leak across tests;
    # clear them so every case is deterministic with or without TLS (REQ-1106).
    for var in (
        "PROVISA_MCP_ACTIVE_SCHEME",
        "PROVISA_MCP_EXTERNAL_URL",
        "PROVISA_MCP_BRIDGE_COMMAND",
    ):
        monkeypatch.delenv(var, raising=False)


def test_disabled_when_port_unset(monkeypatch):
    monkeypatch.delenv("PROVISA_MCP_PORT", raising=False)
    monkeypatch.delenv("PROVISA_MCP_ROLE", raising=False)
    monkeypatch.delenv("PROVISA_MCP_MAX_ROWS", raising=False)
    s = mcp_status()
    assert s["enabled"] is False
    assert s["port"] is None
    assert s["transport"] is None
    assert s["stdio_role"] is None
    assert s["max_rows"] == 1000
    assert s["enable_env_var"] == "PROVISA_MCP_PORT"


# -- The exposed tools are the ones the server registers, not a second list ----------------------


def test_tools_are_the_servers_registered_tools(monkeypatch):
    monkeypatch.delenv("PROVISA_MCP_ROLE", raising=False)
    tools = mcp_status()["tools"]
    assert {t["name"] for t in tools} == _registered_names()
    assert len(tools) == len(_registered_names())


def test_each_tool_carries_the_first_sentence_of_its_registered_description(monkeypatch):
    from provisa.api.app import state

    monkeypatch.delenv("PROVISA_MCP_ROLE", raising=False)
    registered = {t.name: t.description for t in build_mcp_server(state)._tool_manager.list_tools()}
    for tool in mcp_status()["tools"]:
        assert tool["description"]
        assert registered[tool["name"]].startswith(tool["description"])


def _command(name: str, visible_to: list[str]) -> dict:
    return {
        "name": name,
        "domain_id": "sales",
        "kind": "query",
        "impl_kind": "python",
        "visible_to": visible_to,
        "arguments": [],
        "description": f"The {name} command. Ranks regions.",
    }


def test_the_bound_roles_command_tools_are_listed(monkeypatch):
    import provisa.api.app as app_mod

    state = RoleState(
        roles={
            "analyst": {
                "id": "analyst",
                "capabilities": ["command_execution"],
                "domain_access": ["*"],
            }
        },
        tracked_functions={
            "top_regions": _command("top_regions", ["analyst"]),
            "restock": _command("restock", ["steward"]),
        },
        tracked_webhooks={},
    )
    monkeypatch.setattr(app_mod, "state", state)
    monkeypatch.setenv("PROVISA_MCP_ROLE", "analyst")
    tools = {t["name"]: t["description"] for t in mcp_status()["tools"]}
    assert tools["top_regions"] == "The top_regions command."
    assert "restock" not in tools
    assert set(tools) == _registered_names() | {"top_regions"}


def test_the_tools_of_every_pinned_role_are_listed(monkeypatch):
    """The pin may be a set of roles, and a set sees what any role of it sees."""
    import provisa.api.app as app_mod

    role = {"capabilities": ["command_execution"], "domain_access": ["*"]}
    state = RoleState(
        roles={name: {"id": name, **role} for name in ("analyst", "clerk", "steward")},
        tracked_functions={
            "top_regions": _command("top_regions", ["analyst"]),
            "open_till": _command("open_till", ["clerk"]),
            "restock": _command("restock", ["steward"]),
        },
        tracked_webhooks={},
    )
    monkeypatch.setattr(app_mod, "state", state)
    monkeypatch.setenv("PROVISA_MCP_ROLE", "analyst,clerk")
    tools = {t["name"] for t in mcp_status()["tools"]}
    assert tools == _registered_names() | {"top_regions", "open_till"}


def test_disabled_when_port_zero(monkeypatch):
    monkeypatch.setenv("PROVISA_MCP_PORT", "0")
    s = mcp_status()
    assert s["enabled"] is False
    assert s["port"] is None


def test_enabled_reports_port_transport_role(monkeypatch):
    monkeypatch.setenv("PROVISA_MCP_PORT", "9100")
    monkeypatch.setenv("PROVISA_MCP_ROLE", "analyst")
    monkeypatch.setenv("PROVISA_MCP_MAX_ROWS", "250")
    s = mcp_status()
    assert s["enabled"] is True
    assert s["port"] == 9100
    assert s["transport"] == "streamable-http"
    assert s["stdio_role"] == "analyst"
    assert s["max_rows"] == 250


def test_enabled_without_role_reports_none(monkeypatch):
    monkeypatch.setenv("PROVISA_MCP_PORT", "9100")
    monkeypatch.delenv("PROVISA_MCP_ROLE", raising=False)
    s = mcp_status()
    assert s["enabled"] is True
    assert s["stdio_role"] is None


# -- REQ-1105: the principal local calls act for, shown beside the role ---------------------------


def test_reports_the_configured_principal_beside_the_role(monkeypatch):
    monkeypatch.setenv("PROVISA_MCP_PORT", "9100")
    monkeypatch.setenv("PROVISA_MCP_ROLE", "analyst")
    monkeypatch.setenv("PROVISA_MCP_PRINCIPAL", "alice")
    s = mcp_status()
    assert s["stdio_role"] == "analyst"
    assert s["principal"] == "alice"
    assert s["role_env_var"] == "PROVISA_MCP_ROLE"
    assert s["principal_env_var"] == "PROVISA_MCP_PRINCIPAL"


def test_an_unnamed_principal_reports_none(monkeypatch):
    monkeypatch.setenv("PROVISA_MCP_PORT", "9100")
    monkeypatch.delenv("PROVISA_MCP_PRINCIPAL", raising=False)
    s = mcp_status()
    assert s["principal"] is None
    assert s["principal_env_var"] == "PROVISA_MCP_PRINCIPAL"


@pytest.mark.asyncio
async def test_the_principal_is_the_observers(monkeypatch):
    monkeypatch.setenv("PROVISA_MCP_PORT", "9100")
    monkeypatch.setenv("PROVISA_MCP_PRINCIPAL", "alice")
    from tests.unit.gate_identity import grant

    request = _FakeRequest({"host": "localhost:3000"})
    request.state = grant(monkeypatch, "observability")[1].state
    assert (await get_mcp_server(request))["principal"] == "alice"
    request.state = grant(monkeypatch)[1].state
    assert "principal" not in await get_mcp_server(request)


@pytest.mark.asyncio
async def test_endpoint_returns_status(monkeypatch):
    monkeypatch.setenv("PROVISA_MCP_PORT", "9100")
    monkeypatch.setenv("PROVISA_MCP_ROLE", "analyst")
    from tests.unit.gate_identity import grant

    request = _FakeRequest({"host": "localhost:3000"})
    # The full status is the observer's; a caller without the right gets the connect address only.
    request.state = grant(monkeypatch, "observability")[1].state
    result = await get_mcp_server(request)
    assert result["enabled"] is True
    assert result["port"] == 9100
    assert result["stdio_role"] == "analyst"
    assert result["url"] == "http://localhost:9100/mcp"


# -- REQ-1102: connect-URL resolution ------------------------------------------
def test_url_none_when_disabled(monkeypatch):
    monkeypatch.delenv("PROVISA_MCP_PORT", raising=False)
    assert mcp_status(_FakeRequest({"host": "example.com"}))["url"] is None


def test_url_reuses_request_host_stripping_ui_port(monkeypatch):
    # The MCP server has its OWN port; only the hostname from the UI's host header is reused.
    monkeypatch.setenv("PROVISA_MCP_PORT", "8009")
    s = mcp_status(_FakeRequest({"host": "provisa.acme.com:3000"}))
    assert s["url"] == "http://provisa.acme.com:8009/mcp"


def test_url_honors_forwarded_headers(monkeypatch):
    monkeypatch.setenv("PROVISA_MCP_PORT", "8009")
    s = mcp_status(
        _FakeRequest({"x-forwarded-proto": "https", "x-forwarded-host": "data.acme.com"})
    )
    assert s["url"] == "https://data.acme.com:8009/mcp"


def test_url_explicit_override_wins(monkeypatch):
    monkeypatch.setenv("PROVISA_MCP_PORT", "8009")
    monkeypatch.setenv("PROVISA_MCP_EXTERNAL_URL", "https://mcp.acme.com/mcp")
    s = mcp_status(_FakeRequest({"host": "ignored:3000"}))
    assert s["url"] == "https://mcp.acme.com/mcp"


def test_url_localhost_when_no_request(monkeypatch):
    monkeypatch.setenv("PROVISA_MCP_PORT", "8009")
    monkeypatch.delenv("PROVISA_MCP_EXTERNAL_URL", raising=False)
    assert mcp_status()["url"] == "http://localhost:8009/mcp"


# -- REQ-1104: bundled-bridge command gate -------------------------------------
def test_bridge_command_none_unless_native_launcher_sets_it(monkeypatch):
    monkeypatch.setenv("PROVISA_MCP_PORT", "8009")
    monkeypatch.delenv("PROVISA_MCP_BRIDGE_COMMAND", raising=False)
    s = mcp_status(_FakeRequest({"host": "localhost:3000"}))
    assert s["bridge_command"] is None  # container/remote tier -> panel shows "supply your own"
    assert s["bridge_args"] == ["-m", "mcp_proxy", "--transport", "streamablehttp"]


def test_bridge_command_is_the_bundled_interpreter_on_native(monkeypatch):
    monkeypatch.setenv("PROVISA_MCP_PORT", "8009")
    monkeypatch.setenv("PROVISA_MCP_BRIDGE_COMMAND", "/home/u/.provisa/venv/bin/python3")
    s = mcp_status(_FakeRequest({"host": "localhost:3000"}))
    assert s["bridge_command"] == "/home/u/.provisa/venv/bin/python3"


# -- REQ-1106: TLS scheme + bridge --no-verify-ssl -----------------------------
def test_no_tls_by_default(monkeypatch):
    monkeypatch.setenv("PROVISA_MCP_PORT", "8009")
    s = mcp_status(_FakeRequest({"host": "localhost:3000"}))
    assert s["tls"] is False
    assert s["url"] == "http://localhost:8009/mcp"
    assert "--no-verify-ssl" not in s["bridge_args"]


def test_active_scheme_https_makes_url_https_and_bridge_skip_verify(monkeypatch):
    monkeypatch.setenv("PROVISA_MCP_PORT", "8009")
    monkeypatch.setenv("PROVISA_MCP_ACTIVE_SCHEME", "https")
    s = mcp_status(_FakeRequest({"host": "localhost:3000"}))
    assert s["url"] == "https://localhost:8009/mcp"
    assert s["tls"] is True
    assert s["bridge_args"][-1] == "--no-verify-ssl"


def test_active_scheme_overrides_request_proto(monkeypatch):
    # The MCP server's own scheme (https) wins over the UI request's forwarded proto (http).
    monkeypatch.setenv("PROVISA_MCP_PORT", "8009")
    monkeypatch.setenv("PROVISA_MCP_ACTIVE_SCHEME", "https")
    s = mcp_status(_FakeRequest({"x-forwarded-proto": "http", "host": "acme.com:3000"}))
    assert s["url"] == "https://acme.com:8009/mcp"
    assert s["tls"] is True


# -- REQ-1804: chat preflight status, checked before the UI opens the panel ----------


class TestMcpChatStatus:
    def _client(self, monkeypatch, configured: bool, reason: str = ""):
        from types import SimpleNamespace

        import provisa.api.app as app_mod
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from provisa.api.mcp import chat as chat_mod
        from provisa.api.mcp.status import router

        monkeypatch.setattr(
            app_mod, "state", SimpleNamespace(auth_middleware_active=False), raising=False
        )

        async def fake_llm_configured(_state):
            return configured, reason

        monkeypatch.setattr(chat_mod, "_llm_configured", fake_llm_configured)
        app = FastAPI()
        app.include_router(router)
        return TestClient(app)

    def test_reports_configured_true_with_no_reason(self, monkeypatch):
        client = self._client(monkeypatch, True, "")
        r = client.get("/admin/mcp/chat/status")
        assert r.status_code == 200
        assert r.json() == {"configured": True, "reason": ""}

    def test_reports_configured_false_with_reason(self, monkeypatch):
        client = self._client(monkeypatch, False, "ANTHROPIC_API_KEY is not set")
        r = client.get("/admin/mcp/chat/status")
        assert r.status_code == 200
        assert r.json() == {"configured": False, "reason": "ANTHROPIC_API_KEY is not set"}
