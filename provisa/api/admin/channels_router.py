# Copyright (c) 2026 Kenneth Stott
# Canary: 8c2f5d16-3e79-4b0a-a6d4-1f9b7e2c5a38
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Shared channels over REST (REQ-2411), for the signed-in person:

- ``GET /admin/channels``: my channels with their members, and my pending invitations.
- ``POST /admin/channels``: create a channel I own.
- ``POST /admin/channels/{name}/invitations``: invite people of the same org.
- ``POST /admin/channels/invitations/{id}/accept`` and ``.../decline``: my own answer to my own
  invitation. This is where a person accepts; no MCP tool does, so an agent cannot accept for them.
- ``DELETE /admin/channels/{name}/members/{user_id}``: the owner removes a member; a member names
  themselves to leave.
- ``POST /admin/channels/{name}/archive`` and ``.../unarchive``: the owner archives or restores it.
- ``POST /admin/channels/{name}/posts``: post a question and its request.
- ``GET /admin/channels/{name}/posts?after=``: the posts after my last-seen post (or ``after``),
  each run as a new request under my own role, labelled live.

A channel is seen only by its members; there is no browsing of other people's channels.
"""

# Requirements: REQ-2411

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict

from provisa.api.admin._guards import require_active_org_id
from provisa.api.errors import ApiError
from provisa.channels import service, store

router = APIRouter(prefix="/admin/channels", tags=["channels"])

_ANONYMOUS = "anonymous"


class CreateBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    members_may_invite: bool = False


class InviteBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    people: list[str]


class PostBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question: str
    sql: str
    parameters: list[Any] = []


def _state() -> Any:
    from provisa.api.app import state

    return state


def _channel_person(request: Request) -> str:
    """The signed-in person: a channel is a person's, so an anonymous caller is refused."""
    user_id = getattr(getattr(request.state, "identity", None), "user_id", _ANONYMOUS)
    if user_id == _ANONYMOUS:
        raise ApiError(401, "channel.sign_in_required", "sign in to use channels")
    return user_id


_STATUS = {
    "channel.not_found": 404,
    "channel.invitation_not_found": 404,
    "channel.not_a_member": 404,
    "channel.owner_only": 403,
    "channel.name_invalid": 422,
    "channel.parameter_invalid": 422,
    "channel.question_required": 422,
    "channel.statement_required": 422,
    "channel.invitee_not_in_org": 422,
}


def _refused(exc: store.ChannelRefused) -> ApiError:
    return ApiError(_STATUS.get(exc.code, 409), exc.code, str(exc), **exc.params)


@router.get("")
async def my_channels(request: Request) -> dict[str, Any]:
    return await service.listing(_state(), _channel_person(request))


@router.post("")
async def create_channel(body: CreateBody, request: Request) -> dict[str, Any]:
    person = _channel_person(request)
    try:
        return await service.create(
            _state(),
            require_active_org_id(request),
            person,
            body.name,
            members_may_invite=body.members_may_invite,
        )
    except store.ChannelRefused as refused:
        raise _refused(refused) from refused


@router.post("/invitations/{invitation_id}/accept")
async def accept_invitation(invitation_id: int, request: Request) -> dict[str, Any]:
    """The person's own accept: they join the channel."""
    return await _decide(request, invitation_id, accept=True)


@router.post("/invitations/{invitation_id}/decline")
async def decline_invitation(invitation_id: int, request: Request) -> dict[str, Any]:
    return await _decide(request, invitation_id, accept=False)


async def _decide(request: Request, invitation_id: int, *, accept: bool) -> dict[str, Any]:
    person = _channel_person(request)
    try:
        return await service.decide(
            _state(), require_active_org_id(request), person, invitation_id, accept=accept
        )
    except store.ChannelRefused as refused:
        raise _refused(refused) from refused


@router.post("/{name}/invitations")
async def invite(name: str, body: InviteBody, request: Request) -> dict[str, Any]:
    person = _channel_person(request)
    org_id = require_active_org_id(request)
    try:
        return {
            "invited": [
                await service.invite(_state(), org_id, person, name, p) for p in body.people
            ]
        }
    except store.ChannelRefused as refused:
        raise _refused(refused) from refused


@router.delete("/{name}/members/{user_id}")
async def remove_member(name: str, user_id: str, request: Request) -> dict[str, Any]:
    """The owner removes ``user_id``; a member naming themselves leaves."""
    person = _channel_person(request)
    org_id = require_active_org_id(request)
    try:
        if user_id == person:
            return await service.leave(_state(), org_id, person, name)
        return await service.remove(_state(), org_id, person, name, user_id)
    except store.ChannelRefused as refused:
        raise _refused(refused) from refused


@router.post("/{name}/archive")
async def archive(name: str, request: Request) -> dict[str, Any]:
    return await _archive(request, name, archived=True)


@router.post("/{name}/unarchive")
async def unarchive(name: str, request: Request) -> dict[str, Any]:
    return await _archive(request, name, archived=False)


async def _archive(request: Request, name: str, *, archived: bool) -> dict[str, Any]:
    person = _channel_person(request)
    try:
        return await service.archive(
            _state(), require_active_org_id(request), person, name, archived=archived
        )
    except store.ChannelRefused as refused:
        raise _refused(refused) from refused


@router.post("/{name}/posts")
async def post(name: str, body: PostBody, request: Request) -> dict[str, Any]:
    person = _channel_person(request)
    try:
        return await service.post(
            _state(),
            require_active_org_id(request),
            person,
            name,
            question=body.question,
            statement=body.sql,
            parameters=body.parameters,
        )
    except store.ChannelRefused as refused:
        raise _refused(refused) from refused


@router.get("/{name}/posts")
async def read_posts(name: str, request: Request, after: int | None = None) -> dict[str, Any]:
    """The posts I have not read, each run now under my own role (the request's), labelled live."""
    from provisa.api.mcp import tools

    person = _channel_person(request)
    role = getattr(request.state, "role", None)
    if not role:
        raise ApiError(400, "channel.role_required", "name the role to read the posts as")
    state = _state()

    async def _run(statement: str, parameters: list[Any]) -> dict:
        return await tools.run_sql(state, role, statement, params=parameters or None)

    try:
        return await service.read(state, person, _run, name=name, after=after)
    except store.ChannelRefused as refused:
        raise _refused(refused) from refused
