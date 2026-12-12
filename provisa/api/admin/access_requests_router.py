# Copyright (c) 2026 Kenneth Stott
# Canary: 3b286161-ede6-49cb-858f-600180247632
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Role and column requests over HTTP (REQ-2340): the one form that raises them, and the form
prefilled after a request was declined because its role is too broad. They are listed, decided and
taken back in the request queue, ``/admin/creation-requests``; see
:mod:`provisa.api.admin.access_requests`.

Anyone signed in may ask: a request gives nothing until those it goes to accept it, and it names
only columns the caller sees in the catalog."""

# Requirements: REQ-2340, REQ-2180

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict

from provisa.api.admin import access_requests as access
from provisa.api.errors import ApiError
from provisa.api.idempotency import once

if TYPE_CHECKING:
    from provisa.core.database import Connection

router = APIRouter(prefix="/admin/access-requests", tags=["creation-requests"])

_ANONYMOUS = "anonymous"


class ColumnBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    domain_id: str
    table_name: str
    column_name: str


class AccessRequestBody(BaseModel):
    """What is asked for and why: columns for roles the caller holds (``roles``), or for one new
    role (``new_role``), which may also be asked for alone. ``from_bid`` is the caller's bid,
    declined as too broad, the form was prefilled from: its offer's columns may then be named."""

    model_config = ConfigDict(extra="forbid")

    reason: str
    new_role: str | None = None
    roles: list[str] = []
    columns: list[ColumnBody] = []
    from_bid: int | None = None


def _requester(request: Request) -> str:
    user_id = getattr(getattr(request.state, "identity", None), "user_id", _ANONYMOUS)
    if user_id == _ANONYMOUS:
        raise ApiError(401, "access_request.sign_in_required", "sign in to request access")
    return user_id


def _ref(column: "ColumnBody | dict[str, Any]") -> access.ColumnRef:
    return access.ColumnRef(**(column.model_dump() if isinstance(column, ColumnBody) else column))


@router.post("")
async def raise_access_requests(body: AccessRequestBody, request: Request) -> list[dict]:
    """Send the form: a role request, or one column request per domain, or both."""
    from provisa.api.admin.capabilities import allowed_domains_request
    from provisa.api.app import state

    requester = _requester(request)
    assert state.model_db is not None
    db = state.model_db

    async def _raise() -> list[dict]:
        async with db.acquire() as _conn:
            conn = cast("Connection", _conn)
            offered = (
                []
                if body.from_bid is None
                else (await access.draft_of_bid(conn, body.from_bid, requester))["columns"]
            )
            return await access.raise_requests(
                conn,
                state,
                requester=requester,
                reason=body.reason,
                new_role=body.new_role,
                role_ids=list(dict.fromkeys(body.roles)),
                refs=[_ref(c) for c in body.columns],
                reach=allowed_domains_request(request),
                offered=[_ref(c) for c in offered],
            )

    return await once(db, request, _raise)


@router.get("/draft")
async def narrower_role_draft(
    request: Request, request_id: int | None = None, bid_id: int | None = None
) -> dict:
    """The form prefilled from the caller's own column request or bid, declined as too broad."""
    from provisa.api.app import state

    requester = _requester(request)
    if (request_id is None) == (bid_id is None):
        raise ApiError(
            422, "access_request.draft_source_required", "name the declined request or the bid"
        )
    assert state.model_db is not None
    async with state.model_db.acquire() as _conn:
        conn = cast("Connection", _conn)
        if request_id is not None:
            return await access.draft_of_request(conn, request_id, requester)
        assert bid_id is not None
        return await access.draft_of_bid(conn, bid_id, requester)
