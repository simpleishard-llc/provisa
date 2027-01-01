# Copyright (c) 2026 Kenneth Stott
# Canary: 7d9de8fd-f10a-4725-b3ee-21be1cc00bcd
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""POST /data/sql/search_text: a text search over SQL's HTTP transport, streamed by source
(REQ-2282, SEARCH STREAMS BY DATABASE).

The same call as ``SELECT * FROM provisa.search_text(...)`` sent to ``/data/sql``: the same role,
admission, approval, record, column rules and request timeout, and the same hits. Its answer is a
``text/event-stream`` of the messages :func:`provisa.vector.text_runtime.search_text_stream` gives,
one ``data:`` line of JSON each, a source's as soon as it has finished. A call refused before the
first message is an ordinary HTTP error; a search that fails later, or whose request time ends
(REQ-1905, amended 2026-12-24), ends in a message of type ``error`` with that error's ``detail``,
``code`` and ``params``. What was sent before it stands.

To cancel, the client closes the request: the transport ends the request's deadline, which stops
every statement still running (``provisa.vector.by_source``).
"""

# Requirements: REQ-2282, REQ-1905

from __future__ import annotations

import functools
from collections.abc import AsyncGenerator
from contextlib import aclosing

from fastapi import APIRouter, Header, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from starlette.types import Receive, Scope, Send

from provisa.api.errors import ApiError
from provisa.api.request_timeout import stream_document

router = APIRouter(prefix="/data/sql", tags=["data"])


class TextSearchRequest(BaseModel):
    """The arguments of ``provisa.search_text``; one left out takes the command's default."""

    question: str
    k: int | None = None
    domains: str | None = None
    tables: str | None = None
    role: str = "org_admin"  # as SQLRequest's


def _message(content: dict) -> bytes:
    from provisa.api.json_response import dumps

    return b"data: " + dumps(content) + b"\n\n"


def _failed(exc: Exception) -> dict:
    """The last message of a search that failed after it began, in the words an HTTP answer of the
    same error has, redacted as one is (REQ-2087): it is sent with a 200, past the error-response
    middleware."""
    from provisa.api.data.endpoint_dev import _sql_error
    from provisa.api.engine_error_names import client_value

    mapped = _sql_error(exc)
    code, params = (mapped.code, mapped.params) if isinstance(mapped, ApiError) else (None, {})
    return client_value(
        {
            "type": "error",
            "detail": getattr(mapped, "detail", str(mapped)),
            "code": code,
            "params": params,
        }
    )


class _SearchStream(StreamingResponse):
    """The messages of a search. A request time that ends while they are sent ends the search, whose
    last message says so; the connection is not cut (REQ-1905)."""

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        await stream_document(functools.partial(super().__call__, scope, receive, send))


@router.post("/search_text")
async def search_text_stream(  # REQ-2282
    raw_request: Request, request: TextSearchRequest, x_provisa_role: str | None = Header(None)
) -> StreamingResponse:
    from provisa.api.app import state
    from provisa.api.data.endpoint_dev import _resolve_role_id, _sql_error
    from provisa.vector import text_runtime

    role_id = _resolve_role_id(raw_request, x_provisa_role, request)
    if role_id not in state.schemas:
        raise ApiError(
            400, "data.no_schema_for_role", f"No schema for role {role_id!r}", role_id=role_id
        )
    given = request.model_dump(exclude={"role"}, exclude_none=True)
    messages = text_runtime.search_text_stream(state, role_id, given)
    try:
        first = await anext(messages)
    except Exception as exc:  # allow-ble: request boundary -- answered as _sql_error maps it
        mapped = _sql_error(exc)
        if mapped is exc:
            raise
        raise mapped from exc

    async def body() -> AsyncGenerator[bytes]:
        async with aclosing(messages):
            yield _message(first)
            try:
                async for message in messages:
                    yield _message(message)
            except Exception as exc:  # allow-ble: request boundary -- the stream's last message
                yield _message(_failed(exc))

    return _SearchStream(
        body(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
