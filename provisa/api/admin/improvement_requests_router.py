# Copyright (c) 2026 Kenneth Stott
# Canary: db6973c7-62da-496e-8dc5-27763229c8bc
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Improvement requests over HTTP (REQ-2467): raising one, sending a draft, and what a data
steward does with one beyond accepting or declining it. They are listed, accepted, declined and
taken back in the request queue, ``/admin/creation-requests``; see
:mod:`provisa.api.admin.improvement_requests`.

Anyone signed in may ask: a request changes nothing, and it names only what the caller sees."""

# Requirements: REQ-2467, REQ-1995

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING, Any, cast

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict

from provisa.agents import paused
from provisa.api.admin import improvement_requests as improvements
from provisa.api.admin._guards import require_active_org_id
from provisa.api.admin.capabilities import require_person
from provisa.api.admin.improvement_objects import Asked, Statement, Viewer
from provisa.api.idempotency import once

if TYPE_CHECKING:
    from provisa.core.database import Connection, Database

router = APIRouter(prefix="/admin/improvement-requests", tags=["creation-requests"])


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ObjectBody(_Body):
    type: str
    name: str


class StatementBody(_Body):
    language: str
    text: str


class CommandBody(_Body):
    name: str
    arguments: dict[str, Any] = {}


class KeptBody(_Body):
    """Where the server keeps what was run for the answer, when its person is shown no statement:
    the paused answer, and the call of it that drafted the request."""

    answer: str
    call: str


class ImprovementBody(_Body):
    """What is wrong, in the person's words, what may need to change, and the answer it is about.
    What that answer used is read from its statements and commands here, never taken from the
    caller."""

    text: str
    kind: str
    object: ObjectBody | None = None
    question: str | None = None
    answer: str | None = None
    statements: list[StatementBody] = []
    commands: list[CommandBody] = []
    agent: str | None = None
    kept: KeptBody | None = None

    def asked(self) -> improvements.Improvement:
        return improvements.Improvement(
            text=self.text,
            kind=self.kind,
            object=None if self.object is None else Asked(self.object.type, self.object.name),
            question=self.question,
            answer=self.answer,
            statements=tuple(Statement(s.language, s.text) for s in self.statements),
            commands=tuple(c.model_dump() for c in self.commands),
            agent=self.agent,
        )


class ReferBody(_Body):
    domain_id: str
    note: str


class KindBody(_Body):
    kind: str


class AcceptBody(_Body):
    """The caller's own model changes that fixed it, by commit; none where the fix was made
    outside the model, at the data's source."""

    changes: list[str]


def _person(request: Request) -> str:
    """Who is asking. ``anonymous`` is the one caller of a deployment with no sign-in."""
    return require_person(
        request,
        "improvement_request.sign_in_required",
        "sign in to ask for a fix",
        unsecured=improvements.ANONYMOUS,
    )


async def _asked(
    body: ImprovementBody, request: Request, requester: str
) -> improvements.Improvement:
    """The request ``body`` states, with what was run for its answer where the server keeps that."""
    from provisa.api.admin.capabilities import acting_role_of_request
    from provisa.api.app import state

    if body.kept is None:
        return body.asked()
    if body.agent is None:
        raise HTTPException(status_code=422, detail="a kept answer is an agent's: name the agent")
    try:
        ran = await paused.request_held(
            state,
            body.kept.answer,
            body.kept.call,
            person=requester,
            role=acting_role_of_request(request),
            agent=body.agent,
        )
    except paused.NotKept as gone:
        raise HTTPException(status_code=409, detail=str(gone)) from gone
    return replace(
        body.model_copy(
            update={
                "statements": [
                    *body.statements,
                    *(StatementBody(**s) for s in ran["statements"]),
                ],
                "commands": [*body.commands, *(CommandBody(**c) for c in ran["commands"])],
            }
        ).asked(),
        withheld=True,
    )


def _db() -> "Database":
    from provisa.api.app import state

    assert state.model_db is not None
    return state.model_db


def viewer_of(request: Request) -> Viewer:
    from provisa.api.admin.capabilities import acting_role_of_request, allowed_domains_request

    return Viewer(acting_role_of_request(request), allowed_domains_request(request))


@router.post("")
async def raise_improvement_request(body: ImprovementBody, request: Request) -> dict:
    """Send a request its person has confirmed."""
    from provisa.api.admin import creation_requests_router as queue
    from provisa.api.app import state

    requester = _person(request)

    async def _raise() -> dict:
        asked = await _asked(body, request, requester)
        async with _db().acquire() as _conn:
            conn = cast("Connection", _conn)
            row = await improvements.raise_improvement(
                conn,
                state,
                require_active_org_id(request),
                viewer_of(request),
                requester,
                asked,
                draft=False,
            )
            return await queue.improvement_shown(conn, request, row)

    return await once(_db(), request, _raise)


@router.post("/{request_id}/send")
async def send_draft(request_id: int, request: Request) -> dict:
    """Send the caller's own draft, which an MCP client wrote for them."""
    from provisa.api.app import state

    requester = _person(request)
    async with _db().acquire() as conn:
        return await improvements.send(
            cast("Connection", conn), state, require_active_org_id(request), request_id, requester
        )


async def _decidable(conn: "Connection", request: Request, request_id: int) -> dict:
    """The pending request, for one of the people who may decide it."""
    from provisa.api.admin import creation_requests_router as queue

    await improvements.stored(conn, request_id)
    row = await queue.pending(conn, request_id)
    await queue.require_decider(conn, request, row)
    return row


@router.post("/{request_id}/refer")
async def refer_request(request_id: int, body: ReferBody, request: Request) -> dict:
    """Refer the request to another domain's stewards with a note; it stays pending."""
    from provisa.api.app import state

    person = _person(request)
    async with _db().acquire() as _conn:
        conn = cast("Connection", _conn)
        row = await _decidable(conn, request, request_id)
        return await improvements.refer(
            conn,
            state,
            require_active_org_id(request),
            row,
            to=body.domain_id,
            note=body.note,
            by=person,
        )


@router.put("/{request_id}/kind")
async def set_request_kind(request_id: int, body: KindBody, request: Request) -> dict:
    """Name what needs to change, where the requester's suggestion was another."""
    person = _person(request)
    async with _db().acquire() as _conn:
        conn = cast("Connection", _conn)
        row = await _decidable(conn, request, request_id)
        return await improvements.set_kind(conn, row, body.kind, by=person)


@router.get("/{request_id}/changes")
async def changes_since(request_id: int, request: Request) -> dict:
    """The model changes the caller has made since the request was raised, to say which fixed it."""
    person = _person(request)
    async with _db().acquire() as _conn:
        row = await _decidable(cast("Connection", _conn), request, request_id)
    return {"changes": improvements.made_since(require_active_org_id(request), row, person)}


@router.post("/{request_id}/accept")
async def accept_request(request_id: int, body: AcceptBody, request: Request) -> dict:
    """Accept the request as made, by the changes named."""
    from provisa.api.admin import creation_requests_router as queue

    person = _person(request)

    async def _accept() -> dict:
        async with _db().acquire() as _conn:
            row = await _decidable(cast("Connection", _conn), request, request_id)
        made = improvements.made_since(require_active_org_id(request), row, person)
        return await queue.approve(
            request_id, request, changes=improvements.chosen(made, body.changes)
        )

    return await once(_db(), request, _accept)
