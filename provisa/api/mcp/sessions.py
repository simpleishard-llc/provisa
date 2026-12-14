# Copyright (c) 2026 Kenneth Stott
# Canary: 62e1f7bc-9e60-45c7-b4b1-5d94d0a7e3e1
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""MCP sessions any worker answers (REQ-1900).

The MCP library keeps a session in the process that opened it, so behind several workers a request
reaching another one was told its session did not exist. Here the library answers each request on
its own (its stateless mode) and :func:`serving`, around it, keeps the sessions: it opens one for a
client's ``initialize``, finds the one every later request names, and ends one its client deletes.
The session itself is a row of the platform state store (``platform_state.mcp_sessions``), read for
each request, and only its own principal's requests are served in it. It proves nothing about the
caller: the transport authenticates every request before this (``server._wrap_role_auth``)."""

# Requirements: REQ-1900, REQ-2076, REQ-2246

from __future__ import annotations

import json
from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import replace
from typing import Any

from provisa.api.engine_error_names import client_value
from provisa.core.platform_state import mcp_sessions as store
from provisa.core.platform_state.mcp_sessions import McpSession
from provisa.core.request_thread import Scope, run_on_request_thread

_HEADER = b"mcp-session-id"

#: The session the request being served belongs to; None for the request that opens one.
_current: ContextVar[McpSession | None] = ContextVar("provisa_mcp_session", default=None)


def current() -> McpSession:
    """The session of the request being served."""
    session = _current.get()
    if session is None:
        raise RuntimeError("no MCP session is being served")
    return session


# Each of these runs its statement on a request thread: the MCP loop only receives and relays
# (REQ-1882).


async def add_tool_group(state: Any, group: str) -> McpSession:
    """Add ``group`` to the current session's tool groups; the session as it then is."""
    session = current()
    groups = await run_on_request_thread(
        lambda: store.add_tool_group(state.platform_state_db, session.session_id, group)
    )
    return replace(session, tool_groups=groups)


async def set_log_level(state: Any, level: str) -> None:
    session = current()
    await run_on_request_thread(
        lambda: store.set_log_level(state.platform_state_db, session.session_id, level)
    )


async def claim_license_notice(state: Any) -> bool:
    """Whether the license notice is this request's to send: the first to ask in its session."""
    session = current()
    return await run_on_request_thread(
        lambda: store.claim_license_notice(state.platform_state_db, session.session_id)
    )


async def end_current(state: Any) -> None:
    """End the session of the request being served, where it is served in one: a tool called in
    process, not over the transport, has none."""
    session = _current.get()
    if session is not None:
        await run_on_request_thread(lambda: store.end(state.platform_state_db, session.session_id))


async def _answer(send: Any, status: int, error: str | None = None) -> None:
    """Answer with ``status``: a JSON-RPC error naming no request, as the library answers a
    request it refuses before reading it, or an empty body when there is no ``error``."""
    body = b""
    if error is not None:
        # -32600: JSON-RPC's "invalid request".
        answer = client_value(
            {"jsonrpc": "2.0", "id": "server-error", "error": {"code": -32600, "message": error}}
        )
        body = json.dumps(answer).encode()
    headers = [(b"content-type", b"application/json"), (b"content-length", b"%d" % len(body))]
    await send({"type": "http.response.start", "status": status, "headers": headers})
    await send({"type": "http.response.body", "body": body})


def _outside_a_session(body: bytes) -> bool:
    """Whether ``body`` is a message only a session's client may send: any but ``initialize``.
    What is no JSON is left to the library, which refuses it for that."""
    try:
        message = json.loads(body)
    except ValueError:
        return False
    return not (isinstance(message, dict) and message.get("method") == "initialize")


def serving(
    app: Any, state: Any, *, path: str, principal: Callable[[], str | None], max_body: int
) -> Any:
    """``app``, the library's stateless transport at ``path``, with its sessions kept in the
    platform state store. ``principal`` names the request's authenticated user (None: a local client), whose
    sessions alone it is served in. A body over ``max_body`` bytes is refused unread."""
    from mcp.server.transport_security import RequestBodyLimitMiddleware

    async def _opening(scope: Scope, receive: Any, send: Any) -> None:
        if scope["method"] != "POST":
            await _answer(send, 400, "Bad Request: Missing session ID")
            return
        # RequestBodyLimitMiddleware, around this, hands over a whole body as one message.
        request = await receive()
        if _outside_a_session(request.get("body", b"")):
            await _answer(send, 400, "Bad Request: Missing session ID")
            return

        read = [request]

        async def _again() -> Any:
            return read.pop() if read else await receive()

        async def _send(message: Any) -> None:
            if message["type"] == "http.response.start" and message["status"] < 400:
                # Opened once the library has accepted the request: one it refuses opens none.
                user_id = principal()
                opened = await run_on_request_thread(
                    lambda: store.open_session(state.platform_state_db, user_id)
                )
                headers = [*message.get("headers", ()), (_HEADER, opened.encode("ascii"))]
                message = {**message, "headers": headers}
            await send(message)

        await app(scope, _again, _send)

    async def _served(scope: Scope, receive: Any, send: Any) -> None:
        if scope["type"] != "http" or scope["path"] != path:
            await app(scope, receive, send)
            return
        named = dict(scope["headers"]).get(_HEADER)
        if named is None:
            await _opening(scope, receive, send)
            return
        user_id = principal()
        session = await run_on_request_thread(
            lambda: store.find(state.platform_state_db, named.decode("latin-1"), user_id)
        )
        if session is None:
            # What tells an MCP client to open another.
            await _answer(send, 404, "Session not found")
            return
        reset = _current.set(session)
        try:
            if scope["method"] == "DELETE":
                await end_current(state)
                await _answer(send, 200)
                return
            await app(scope, receive, send)
        finally:
            _current.reset(reset)

    return RequestBodyLimitMiddleware(_served, max_body)
