# Copyright (c) 2026 Kenneth Stott
# Canary: f9e238be-fe85-424f-88a4-6aa0652ee30d
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Read-only MCP server status for the admin UI (REQ-1008).

Reflects the SAME runtime/env configuration ``start_mcp_server`` reads
(PROVISA_MCP_PORT / PROVISA_MCP_ROLE / PROVISA_MCP_PRINCIPAL / PROVISA_MCP_MAX_ROWS). No new persisted
config is invented and no fallback is applied: an unset port means the server is
disabled, an unset stdio role is reported as null (the transport fails loud on
use, exactly as ``_pinned_stdio_role`` does), and so is an unset principal (REQ-1105: a local
call is refused until one is named).
"""

# complexity-gate: allow-ble=1 reason="the SSE chat stream converts any LLM/transport failure into a
# terminal error event so the browser sees a clean message instead of a broken stream — the error
# text is surfaced to the client, never swallowed"

from __future__ import annotations

import contextlib
import json
import os
from collections.abc import AsyncGenerator
from typing import TYPE_CHECKING, Annotated

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from starlette.types import Receive, Scope, Send

from provisa.api.admin.capabilities import (
    acting_role_of_request,
    has_capability_request,
    require_capability_request,
)
from provisa.api.engine_error_names import client_text
from provisa.api.mcp.command_tools import CONFIRMED_PATH
from provisa.usage.delivery import by_frame

if TYPE_CHECKING:
    from provisa.agents.chat_page import AgentTurn

router = APIRouter()


def _first_sentence(name: str, description: str | None) -> str:
    """A tool description's first sentence, its whitespace collapsed as the server lists it. Every
    tool the server lists is described (FastMCP requires it; a command's tool always carries one)."""
    if description is None:
        raise RuntimeError(f"MCP tool {name} has no description")
    text = " ".join(description.split())
    head, stop, _rest = text.partition(". ")
    return head + "." if stop else text


def exposed_tools(role: str | None) -> list[dict]:
    """The tools the MCP server exposes: every tool ``server.build_mcp_server`` registers, and,
    with a bound stdio ``role`` (one, or a set), the tool of each command it sees (REQ-2246). Read from a
    server built on the running state, so there is no second list to drift."""
    from provisa.api.app import state
    from provisa.api.mcp import command_tools
    from provisa.api.mcp.server import build_mcp_server
    from provisa.auth.derived_roles import declared_derived_roles, named_unsecured, role_names

    builtins = build_mcp_server(state)._tool_manager.list_tools()
    # The pin may be a set of roles, a derived role among them, split as a local call's is (server);
    # a set sees each command any role of it sees.
    pinned: list[str] = []
    if role is not None:
        pinned, _held, _attributes = named_unsecured(
            role_names(role), declared_derived_roles(state)
        )
    commands = {t.name: t for r in pinned for t in command_tools.tools_for(state, r)}.values()
    return [
        {"name": t.name, "description": _first_sentence(t.name, t.description)}
        for t in [*builtins, *commands]
    ]


def bridge_command() -> str | None:
    """The host-accessible interpreter that runs the bundled mcp-proxy stdio bridge for Claude
    Desktop (REQ-1104). Set ONLY by the native launchers (scripts/provisa,
    packaging/windows/provisa-native.ps1): the ~/.provisa/runtime python that ships mcp-proxy.
    Deliberately NOT sys.executable: on the container tier that would be the in-VM python, which
    host Claude Desktop cannot launch. Set, the install's local MCP connector is always on -- the
    desktop tier (REQ-1105)."""
    return os.environ.get("PROVISA_MCP_BRIDGE_COMMAND") or None


def _resolve_mcp_url(request: Request | None, port: int) -> str | None:
    """The Streamable HTTP URL a client (e.g. Claude Desktop) connects to (REQ-1102).

    Server-side we cannot authoritatively know our externally-reachable domain (reverse proxy,
    k8s ingress, NAT), so this is best-effort and the UI renders it EDITABLE — never a silently
    wrong URL. Resolution order:
      1. PROVISA_MCP_EXTERNAL_URL — an explicit operator override for proxied deployments.
      2. The host the browser reached the UI on (X-Forwarded-Host / Host, port stripped) — correct
         for the native/desktop tier (localhost) and a sane default elsewhere. The MCP server runs
         on its OWN port, so only the hostname is reused; the port is always PROVISA_MCP_PORT.
    """
    if not port:
        return None
    from provisa.core import settings_registry  # REQ-1913: `mcp.external_url`

    override = settings_registry.value("mcp.external_url")
    if override is not None:
        return override
    # Scheme: the MCP server's ACTUAL transport wins. start_mcp_server publishes PROVISA_MCP_ACTIVE_
    # SCHEME (https when TLS is on, http on the fallback), and the MCP port's scheme is independent
    # of the UI request. Fall back to the request's forwarded scheme for a proxied/remote deployment
    # where the in-process MCP server didn't run (REQ-1106).
    active = os.environ.get("PROVISA_MCP_ACTIVE_SCHEME")
    req_proto = "http"
    hostname = "localhost"
    if request is not None:
        req_proto = request.headers.get("x-forwarded-proto") or request.url.scheme or "http"
        raw_host = request.headers.get("x-forwarded-host") or request.headers.get("host") or ""
        # Strip any UI port from the host header — MCP has its own port. IPv6 hosts are bracketed.
        if raw_host:
            hostname = (
                raw_host.rsplit(":", 1)[0]
                if ":" in raw_host and not raw_host.endswith("]")
                else raw_host
            )
    return f"{active or req_proto}://{hostname}:{port}/mcp"


def connect_url(request: Request | None) -> str | None:
    """The address clients reach the MCP server at (:func:`_resolve_mcp_url`); None when it is off."""
    from provisa.core import settings_registry

    return _resolve_mcp_url(request, settings_registry.value("mcp.port"))


def mcp_status(request: Request | None = None) -> dict:
    """The MCP server's effective config, read from the same env the start hook uses."""
    from provisa.api.mcp import local_principal
    from provisa.core import settings_registry

    port = settings_registry.value("mcp.port")  # REQ-1913; 0 = not started
    enabled = bool(port)

    role = settings_registry.value("mcp.role")

    max_rows = settings_registry.value("mcp.max_rows")  # REQ-1913

    url = connect_url(request)
    # TLS (REQ-1106): when the MCP server serves https, the UI's primary path is Claude Desktop's
    # "Add custom connector" (https-only, no bridge). The mcp-proxy bridge fallback then needs
    # --no-verify-ssl because the cert is a per-machine self-signed one.
    tls = bool(url and url.startswith("https://"))
    bridge_args = ["-m", "mcp_proxy", "--transport", "streamablehttp"]
    if tls:
        bridge_args.append("--no-verify-ssl")

    return {
        "enabled": enabled,
        "port": port if enabled else None,
        # Streamable HTTP is the only transport start_mcp_server binds a port for.
        "transport": "streamable-http" if enabled else None,
        # The connect URL (editable in the UI) — None when disabled. REQ-1102.
        "url": url,
        # Whether that URL is https -> the UI leads with the native custom-connector flow. REQ-1106.
        "tls": tls,
        # The stdio bridge's interpreter (REQ-1104). None -> the panel shows the "supply your own
        # bridge" note instead of a broken config.
        "bridge_command": bridge_command(),
        "bridge_args": bridge_args,
        "stdio_role": role,
        # REQ-1105: the principal local calls act for, beside the role; null -> they are refused.
        "principal": settings_registry.value(local_principal.SETTING),
        "max_rows": max_rows,
        "tools": exposed_tools(role),
        "enable_env_var": "PROVISA_MCP_PORT",
        "role_env_var": "PROVISA_MCP_ROLE",
        "principal_env_var": local_principal.ENV,
    }


@router.get("/admin/mcp-server")
async def get_mcp_server(request: Request):  # REQ-1008
    """Effective MCP server status.

    Open to every org member (the Explore page reads the connect address), trimmed for a caller
    without ``observability`` to that address and the bridge needed to use it; the port,
    transport, bound role, local principal, row cap, tool list and environment variable names
    are the observer's.
    """
    status = mcp_status(request)
    if has_capability_request(request, "observability"):
        return status
    return {key: status[key] for key in ("enabled", "url", "tls", "bridge_command", "bridge_args")}


@router.get("/admin/mcp/chat/status")
async def mcp_chat_status(request: Request, agent: str | None = None):  # REQ-1804
    """Whether Polly (the chat assistant, REQ-1008) has a usable vendor/model/credential.

    A cheap preflight the UI calls BEFORE opening the chat panel (REQ-1804), so an unconfigured
    LLM shows an explanatory modal at the toggle button instead of an open, seemingly-broken panel
    that only reveals the problem after the user has already typed a message and sent it.

    ``agent`` asks it of that agent's chat, whose model step may name its own provider (REQ-2479).
    """
    from provisa.agents.chat_page import plan_of
    from provisa.agents.plan import model_named
    from provisa.api.admin.agents_admin import agent_to_use
    from provisa.api.app import state
    from provisa.api.mcp.chat import turn_configured

    named = None
    if agent is not None:
        held = await agent_to_use(acting_role_of_request(request), agent)
        named = model_named(plan_of(held))
    configured, reason = await turn_configured(state, named)
    # The reason names the missing vendor, model or credential: the org administrator's to read.
    return {
        "configured": configured,
        "reason": reason if has_capability_request(request, "org_settings") else None,
    }


@router.post("/admin/mcp/search-catalog")
async def mcp_search_catalog(  # REQ-1008, REQ-2376
    request: Request, domains: Annotated[list[str] | None, Query()] = None
):
    """Browser-callable wrapper over the MCP ``search_catalog`` tool.

    ``domains`` (repeated): the navbar domain filter's selection. A search is a wildcard, so it
    reaches only those domains and the system domains (REQ-2376); a request sending none is
    narrowed by nothing.

    The MCP transport speaks the MCP protocol; the UI Explore page needs plain
    HTTP, so this exposes the same governed tool. Role comes from
    ``request.state.role`` — set by AuthMiddleware after verifying the caller
    actually holds it (never a raw, unverified header/body value) — and results
    are filtered to that role's accessible domains exactly as the MCP tool does.
    """
    require_capability_request(request, "chat")  # REQ-2469
    from provisa.api import search_commands
    from provisa.api.app import state
    from provisa.api.mcp import tool_commands
    from provisa.security.selected_domains import wildcards_within

    body = await request.json()
    role = getattr(request.state, "role", None) or body.get("role") or ""
    query = body.get("query", "")
    k = int(body.get("k", 5))
    try:
        # REQ-1008: the system command provisa.search_catalog, as the caller.
        with wildcards_within(None if domains is None else frozenset(domains)):
            rows = await tool_commands.call(state, role, "search_catalog", {"query": query, "k": k})
        results = search_commands.catalog_from_rows(rows)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"results": results}


@router.post(CONFIRMED_PATH)
async def mcp_call_command(request: Request):  # REQ-2114
    """Run a command Polly proposed, sent by the person's own browser once they confirmed it.

    The body is the call as they read it: ``name`` and ``arguments`` as call_command takes them,
    and ``domains``, the ones the turn worked within, when the domain filter selected any. It runs
    as the caller's verified acting role, admitted and governed as every call of the command is.
    """
    require_capability_request(request, "chat")  # REQ-2469
    from fastapi.responses import Response

    from provisa.api.app import state
    from provisa.api.json_response import dumps_plain
    from provisa.api.mcp.chat import run_confirmed_command
    from provisa.compiler.complexity import ComplexityLimitExceeded
    from provisa.core.parameter_binding import ParameterBindingRefused

    role = getattr(request.state, "role", None)
    if not role:
        raise HTTPException(status_code=401, detail="authenticated role required")
    body = await request.json()
    if not (
        isinstance(body, dict)
        and isinstance(body.get("name"), str)
        and isinstance(body.get("arguments"), dict)
    ):
        raise HTTPException(status_code=400, detail="the body is {name, arguments, domains?}")
    domains = _selected_domains(body)
    try:
        answer = await run_confirmed_command(
            state, role, body["name"], body["arguments"], domains=domains, request=request
        )
    except (ComplexityLimitExceeded, ParameterBindingRefused):
        raise  # the app answers each under its own code
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=client_text(str(exc))) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=client_text(str(exc))) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=client_text(str(exc))) from exc
    return Response(dumps_plain(answer), media_type="application/json")


def _selected_domains(body: dict) -> list[str] | None:
    """REQ-2253: the domain filter's selection a request's ``domains`` carries, a list; absent is
    no selection (every domain the role reaches), the one case the UI sends none."""
    domains = body.get("domains")
    if domains is not None and not (
        isinstance(domains, list) and all(isinstance(d, str) for d in domains)
    ):
        raise HTTPException(status_code=400, detail="domains must be a list of domain ids")
    return domains


async def _agent_of(request: Request, body: dict) -> "AgentTurn | None":
    """The agent the chat of ``body`` is with (REQ-2465), None for Polly's. ``agent`` names it, and
    whether the caller may chat with it is asked with every message; ``showing`` is what its results
    show now, as the last version of them said, and ``values`` the page values its filters are set
    to. ``context`` (REQ-2468) is what the application the chat is embedded in says of its screen:
    data to the model."""
    from provisa.agents.as_command import asked_of
    from provisa.agents.chat_page import CONTEXT_LIMIT, AgentTurn
    from provisa.agents.contract import QUESTION, contract_of
    from provisa.api.admin.agents_admin import agent_to_chat_with
    from provisa.api.admin.capabilities import acting_role_of_request, require_person
    from provisa.api.app import state
    from provisa.api.mcp.standing_approval import standing_of

    name, showing, values = body.get("agent"), body.get("showing"), body.get("values")
    given = body.get("asked")
    context = body.get("context")
    if name is None:
        if context is not None:
            raise HTTPException(status_code=400, detail="context is told to an agent: name it")
        return None
    if not isinstance(name, str) or not all(
        v is None or isinstance(v, dict) for v in (showing, values, given)
    ):
        raise HTTPException(
            status_code=400,
            detail="agent is an agent's name, and showing, values and asked are objects",
        )
    if context is not None and len(json.dumps(context, ensure_ascii=False)) > CONTEXT_LIMIT:
        raise HTTPException(
            status_code=413, detail=f"context is over {CONTEXT_LIMIT} characters: send less of it"
        )
    served = await agent_to_chat_with(request, name)
    person = require_person(
        request, "auth.required", "Authentication required", unsecured="anonymous"
    )
    # REQ-2471: read with every message, so an approval withdrawn covers nothing from then on.
    standing = await standing_of(state, name, person, acting_role_of_request(request))
    # REQ-2479: a message sent with the values of the agent's ask starts it with them, and one with
    # a fixed plan runs its steps; a message without them is a question of the chat.
    asked = (
        None
        if given is None
        else {
            QUESTION: _question(body),
            **asked_of(contract_of(served.agent), name, given, served.domains),
        }
    )
    turn = AgentTurn(
        served, showing, values, context=context, asked=asked, standing=standing, reader=person
    )
    try:
        turn.page_values()  # REQ-2465: the page values it is told are its filters', each of its type
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return turn


def _question(body: dict) -> str:
    """The person's last message of ``body``, the question an agent started with its ask's values
    answers (REQ-2479)."""
    messages = body.get("messages")
    if not isinstance(messages, list):
        raise HTTPException(status_code=400, detail="messages is a list")
    said = [
        m["content"]
        for m in messages
        if isinstance(m, dict) and m.get("role") == "user" and isinstance(m.get("content"), str)
    ]
    if not said:
        raise HTTPException(status_code=400, detail="asked goes with a question the person wrote")
    return said[-1]


class _ChatStream(StreamingResponse):  # REQ-2470
    """The chat's events, closed whenever the response ends. A client that leaves while an event is
    being sent leaves the generator waiting at that event, where nothing else would end it: closing
    it closes the turn, which stops the lookups still running."""

    def __init__(self, events: AsyncGenerator[str]) -> None:
        self._events = events
        super().__init__(events, media_type="text/event-stream")

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        async with contextlib.aclosing(self._events):
            await super().__call__(scope, receive, send)


@router.post("/admin/mcp/chat")
async def mcp_chat(request: Request):  # REQ-1008
    """Stream an LLM chat that drives the MCP tools, governed by the caller's role.

    Server-Sent Events: each line is ``data: {json}`` with a ``type`` of text / plan /
    tool_use / tool_result / done / error. Role comes from ``request.state.role`` — set by AuthMiddleware
    after verifying the caller actually holds it, never a raw client-supplied header/body value
    (a spoofed header here would otherwise let a caller pick which role's governance the chat
    tools run under). The real request is threaded into run_chat too, so a tool that needs the
    caller's verified identity (e.g. a capability check before bypassing a review queue) can use
    the SAME trust boundary the admin GraphQL mutations do, not the bare role string.
    """
    require_capability_request(request, "chat")  # REQ-2469
    from provisa.agents.embedding import CHAT_FORMAT
    from provisa.api.app import state
    from provisa.api.mcp.chat import run_chat

    # REQ-2468: the role is the verified one, never one the body names.
    role = getattr(request.state, "role", None)
    if not role:
        raise HTTPException(status_code=401, detail="authenticated role required")
    body = await request.json()
    # One that names no format was written for the first and only one.
    if body.get("format", CHAT_FORMAT) != CHAT_FORMAT:
        raise HTTPException(
            status_code=400,
            detail=f"this server speaks chat format {CHAT_FORMAT}, not {body['format']!r}",
        )
    messages = body.get("messages") or []
    current_route = body.get("current_route") or None  # REQ-1800
    domains = _selected_domains(body)
    agent = await _agent_of(request, body)
    if agent is not None:  # REQ-2465: within the agent's domains, narrowed by any chosen
        chosen = agent.served.scope()
        domains = sorted(chosen if domains is None else chosen & set(domains))
    # REQ-2114: the files the person attached in the chat, held in this request only, never at a
    # path; one over the stated size limit is refused here, before any model call.
    from provisa.api.mcp import polly_files

    try:
        attachments = polly_files.parse_attachments(body.get("attachments"))
    except polly_files.FileTooLarge as exc:
        raise HTTPException(status_code=413, detail=str(exc)) from exc
    except polly_files.FileRefused as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    async def _events():
        try:
            turn = run_chat(
                state,
                role,
                messages,
                request=request,
                current_route=current_route,
                domains=domains,
                attachments=attachments,
                agent=agent,
            )
            async with contextlib.aclosing(turn) as events:
                async for event in events:
                    yield f"data: {json.dumps(event)}\n\n"
        except (PermissionError, ValueError) as exc:
            yield f"data: {json.dumps({'type': 'error', 'error': client_text(str(exc))})}\n\n"
        except Exception as exc:  # noqa: BLE001 - surface any LLM/transport failure to the client
            yield f"data: {json.dumps({'type': 'error', 'error': client_text(str(exc))})}\n\n"

    return _ChatStream(by_frame(_events()))
