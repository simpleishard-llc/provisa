# Copyright (c) 2026 Kenneth Stott
# Canary: 0da1aafb-3be5-4a71-9458-27566127620e
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The principal's graph session over HTTP (REQ-2176): every Cypher statement a principal sends
here runs in its one graph session (:mod:`provisa.api.graph_session`), as on every other client,
and its answer says when it wrote to it. The Cypher page reads what the session holds, saves the
script that rebuilds it (REQ-2446) and clears it here."""

# Requirements: REQ-2176, REQ-2446

from __future__ import annotations

from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, PlainTextResponse, Response

from provisa.api import graph_session
from provisa.api.graph_session import GraphSession
from provisa.api.json_response import loads

router = APIRouter()


@asynccontextmanager
async def statement(request: Request, query: str) -> AsyncGenerator[GraphSession]:
    """The requesting principal's graph session, bound for one statement ``query``."""
    from provisa.api.app import state
    from provisa.cypher.parser import writes_in

    user_id, claims = graph_session.principal(state, request.state.identity)
    async with graph_session.session_for(state, user_id, claims, writes=writes_in(query)) as held:
        yield held


async def settled(response: Response, state: Any) -> Response:
    """A statement's answer, ``response``, given in ``state``, the app state it ran in. One
    answered with an error failed: what it wrote in the graph session is undone."""
    if response.status_code >= 400:
        await graph_session.undo(state)
    return response


def model_part_said(response: Response) -> Response:
    """``response``, the error of a statement that had written model data, saying that this stays
    written and that what it wrote in the graph session does not."""
    content = loads(bytes(response.body))
    content["detail"] = f"{content['detail']} {graph_session.MODEL_PART_KEPT}"
    content["model_part_kept"] = True
    return JSONResponse(content=content, status_code=response.status_code)


async def read[T](
    request: Request,
    statement: Callable[[GraphSession], Awaitable[T]],
    failed: Callable[[T], bool] = lambda _answer: False,
) -> T:
    """``statement``, one with no write clause, run in the requesting principal's graph session,
    once more when it failed on a copy of it another worker's write had moved past
    (:func:`graph_session.read_statement`)."""
    from provisa.api.app import state

    user_id, claims = graph_session.principal(state, request.state.identity)
    return await graph_session.read_statement(state, user_id, claims, statement, failed)


def answered(response: Response, held: GraphSession) -> Response:
    """The statement's answer, saying it wrote to the graph session when it did."""
    if not held.changed or not isinstance(response, JSONResponse):
        return response
    content = loads(bytes(response.body))
    if not isinstance(content, dict):
        return response
    content["session_changed"] = True
    headers = {k: v for k, v in response.headers.items() if k.lower() != "content-length"}
    return JSONResponse(content=content, status_code=response.status_code, headers=headers)


@router.get("/data/cypher/session")
async def describe(request: Request) -> Response:
    """The principal's graph session: its labels and relationship types with their counts, and
    whether it holds nothing."""
    from provisa.api.app import state

    async def contents(held: GraphSession) -> Response:
        return JSONResponse(content=await graph_session.contents(state, held.session))

    return await read(request, contents)


@router.get("/data/cypher/session/script")
async def script(request: Request) -> Response:  # REQ-2446
    """The write statements that built the principal's graph session, as one Cypher script:
    statements in the order they ran, each ended by a semicolon, its parameters written in."""
    from provisa.api.app import state

    user_id, claims = graph_session.principal(state, request.state.identity)
    return PlainTextResponse(await graph_session.script(state, user_id, claims))


@router.delete("/data/cypher/session")
async def clear(request: Request) -> Response:
    """Clear the principal's graph session: its objects are dropped."""
    from provisa.api.app import state

    await graph_session.clear(state, request.state.identity.user_id)
    return JSONResponse(content={"cleared": True})
