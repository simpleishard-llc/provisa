# Copyright (c) 2026 Kenneth Stott
# Canary: a83f6c15-2e94-4b7d-8d01-5c6e9f4b2a37
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Pins over REST (REQ-2425), for the signed-in person:

- ``GET /admin/pins``: my pins, each marked whether I can still open it.
- ``POST /admin/pins``: pin a query (its language and text) or a view, metric or report.
- ``PATCH /admin/pins/{id}``: rename my pin.
- ``DELETE /admin/pins/{id}``: remove my pin.

The person is the signed-in identity, or the dev where sign-in is off; no parameter names another,
so the only pins a request reaches are the caller's own. A pin grants nothing: whether it opens is decided by what the caller
reads now (``read_rights.reader_for_request``), and one that no longer opens is listed as
unavailable, naming nothing of its target.
"""

# Requirements: REQ-2425

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict, Field

from provisa.api.errors import ApiError
from provisa.core.repositories import pin as pin_repo

router = APIRouter(prefix="/admin/pins", tags=["pins"])

_ANONYMOUS = "anonymous"
# The one person of a deployment that signs nobody in, for pins only (REQ-2425 amended 2026-12-21).
_DEV = "dev"


class CreateBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["query", "view", "metric", "report"]
    label: str = Field(min_length=1)
    language: Literal["sql", "graphql", "cypher", "sparql"] | None = None
    text: str | None = None
    objectId: str | None = None


class RenameBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    label: str = Field(min_length=1)


def _db() -> Any:
    from provisa.api.app import state

    if state.model_db is None:
        raise ApiError(503, "pin.database_unavailable", "Database unavailable")
    return state.model_db


def _signs_nobody_in() -> bool:
    """Whether this deployment has sign-in off: no auth section, as AuthMiddleware's wiring reads it
    (``provisa.auth.wiring._resolve_auth_settings``)."""
    from provisa.api.app import state

    return state.auth_config is None


def _pin_person(request: Request) -> str:
    """Whose pins a request reaches: a pin is a person's.

    With sign-in on, the signed-in person; an anonymous caller is refused. With sign-in off there is
    one person, the dev (REQ-2425 amended 2026-12-21): the server-wide anonymous identity keeps its
    pins under ``dev``. Only the pins are kept under that name; the request's identity, and every
    other route that reads it, stay anonymous."""
    user_id = getattr(getattr(request.state, "identity", None), "user_id", None)
    if user_id == _ANONYMOUS and _signs_nobody_in():
        return _DEV
    if user_id is None or user_id == _ANONYMOUS:
        raise ApiError(401, "pin.sign_in_required", "sign in to keep pins")
    return user_id


def _reader(request: Request) -> pin_repo.PinReader:
    """What the caller reads, by the rule every admin answer is narrowed by (REQ-2152)."""
    from provisa.api.admin.read_rights import reader_for_request

    reader = reader_for_request(request)
    return pin_repo.PinReader(
        table=lambda table_id: reader.column(table_id, None), metric=reader.metric
    )


_STATUS = {
    "pin.not_found": 404,
    "pin.target_not_found": 404,
    "pin.label_required": 422,
    "pin.target_invalid": 422,
}


def _refused(exc: pin_repo.PinRefused) -> ApiError:
    return ApiError(_STATUS[exc.code], exc.code, str(exc), **exc.params)


def _answer(pin: pin_repo.Pin, opens: dict[int, str]) -> dict[str, Any]:
    available = pin.id in opens
    return {
        "id": pin.id,
        "kind": pin.kind,
        "label": pin.label,
        "language": pin.language,
        "text": pin.text,
        "objectId": pin.object_id,
        "createdAt": pin.created_at.isoformat(),
        "available": available,
        # What the pin opens, by name (a view's or report's table, a metric); only while it opens.
        "target": opens[pin.id] if available and pin.kind != pin_repo.QUERY else None,
    }


@router.get("")
async def my_pins(request: Request) -> dict[str, Any]:
    person = _pin_person(request)
    async with _db().acquire() as conn:
        held = await pin_repo.mine(conn, person)
        opens = await pin_repo.targets(conn, held, _reader(request))
    return {"pins": [_answer(p, opens) for p in held]}


@router.post("")
async def create_pin(body: CreateBody, request: Request) -> dict[str, Any]:
    person = _pin_person(request)
    try:
        async with _db().acquire() as conn:
            async with conn.transaction():
                pin = await pin_repo.create(
                    conn,
                    person,
                    body.kind,
                    body.label,
                    language=body.language,
                    text=body.text,
                    object_id=body.objectId,
                    reader=_reader(request),
                )
            opens = await pin_repo.targets(conn, [pin], _reader(request))
    except pin_repo.PinRefused as refused:
        raise _refused(refused) from refused
    return _answer(pin, opens)


@router.patch("/{pin_id}")
async def rename_pin(pin_id: int, body: RenameBody, request: Request) -> dict[str, Any]:
    person = _pin_person(request)
    try:
        async with _db().acquire() as conn:
            async with conn.transaction():
                pin = await pin_repo.rename(conn, person, pin_id, body.label)
            opens = await pin_repo.targets(conn, [pin], _reader(request))
    except pin_repo.PinRefused as refused:
        raise _refused(refused) from refused
    return _answer(pin, opens)


@router.delete("/{pin_id}")
async def delete_pin(pin_id: int, request: Request) -> dict[str, Any]:
    person = _pin_person(request)
    try:
        async with _db().acquire() as conn:
            async with conn.transaction():
                await pin_repo.remove(conn, person, pin_id)
    except pin_repo.PinRefused as refused:
        raise _refused(refused) from refused
    return {"deleted": pin_id}
