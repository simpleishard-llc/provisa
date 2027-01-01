# Copyright (c) 2026 Kenneth Stott
# Canary: 1a152f45-62b2-46e6-95f9-740fca277227
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Opening a demo sandbox from the live demos page (REQ-2006).

``POST /public/demos/{name}`` needs no sign-in: it opens a visitor's sandbox of the published demo
``name`` and answers the sandbox's org and the visitor's token, which the page keeps and the
sandbox's own address is then used with. ``GET /public/demos/{name}/status`` says whether the
demo can be opened now and how many places are free, and opens nothing. Served by the sandbox tier only (the UI server routes the
path there, ui_server.DEMO_OPEN_PREFIXES); every other process refuses it by name."""

# Requirements: REQ-2006, REQ-1035

from __future__ import annotations

import asyncio
import logging

from fastapi import APIRouter, Query, Request

from provisa.api.admin._platform_guard import is_unsecured
from provisa.api.demo_visits import CAME_FROM
from provisa.api.errors import ApiError

log = logging.getLogger(__name__)

#: How long an open asks whether its visitor is still there. A client gone is answered at once.
_LEFT_WAIT_S = 0.25

router = APIRouter(prefix="/public/demos", tags=["demo sandboxes"])
#: The ticket a page sends with its open and with its status asks while it waits: a random id the
#: page mints for each open, by which the status says where its sandbox is in line.
_TICKET = Query(default=None, pattern=r"^[A-Za-z0-9-]{8,64}$")
#: The link that brought a visit, which the demo page sends with its open (demo_visits.py). An open
#: with none is the deployment's own (demo_template_prepare.py, scripts/demo_walk.py): no visit.
_FROM = Query(default=None, alias="from", pattern=CAME_FROM)
#: A named ("Try it Out") sandbox, opened by a signed-in person (REQ-2006).
named_router = APIRouter(prefix="/sandboxes", tags=["demo sandboxes"])
#: What a sandbox's address is asked before anyone is signed in. Served by the deployment's own API,
#: never the sandbox tier: an ended sandbox has no process, and asking for one would start it
#: (ui_server.SANDBOX_ADDRESS_PREFIX).
address_router = APIRouter(prefix="/public/sandboxes", tags=["demo sandboxes"])


@address_router.get("/{org_id}")
async def sandbox_address(org_id: str) -> dict:
    """The demo a visitor's sandbox ``org_id`` is or was of, and whether it has ended, so its address
    opened with no visit, or after the sandbox is gone, offers the demo again (REQ-2006). Every other
    org, existing or not, is answered alike: ``demo`` null."""
    from provisa.api.demo_sandbox import visitors_demo

    demo, ended = await visitors_demo(org_id)
    return {"demo": demo, "ended": ended}


def _require_tier() -> None:
    from provisa.api.sandbox_tier import serves_sandboxes

    if not serves_sandboxes():
        raise ApiError(
            421,
            "sandbox.wrong_tier",
            "Demo sandboxes are opened by the sandbox tier only",
        )


async def _visitor_left(request: Request) -> bool:
    """Whether the visitor's connection has ended. Not ``request.is_disconnected()``: its first
    receive is handed the unread request, and it cancels its receive before it can be answered,
    while a request thread's receive is a relay to the accepting loop (core/request_thread.py), so
    on the tier it answered False whoever had gone."""
    await request.body()
    try:
        async with asyncio.timeout(_LEFT_WAIT_S):
            message = await request.receive()
    except TimeoutError:
        return False
    return message["type"] == "http.disconnect"


@router.post("/{name}")
async def open_demo(
    name: str, request: Request, ticket: str | None = _TICKET, came_from: str | None = _FROM
) -> dict:
    from provisa.api.demo_sandbox import VISITOR, mark_closing, open_sandbox, warm
    from provisa.api.demo_visits import record_open

    _require_tier()
    opened = await open_sandbox(name, kind=VISITOR, ticket=ticket)
    assert opened.token is not None  # a visitor's sandbox is always opened with its token
    if await _visitor_left(request):
        # The visitor is gone before the sandbox could be handed over, and its token with them:
        # nobody can reach it or close it. It is closing as a closed tab's is (REQ-2065), so the
        # grace passes with no request and its place is freed, rather than held to the idle expiry.
        log.warning(
            "demo sandbox %s of %s: its visitor left before it opened; closing it",
            opened.org_id,
            opened.demo,
        )
        await mark_closing(opened.org_id)
        return {"org_id": opened.org_id, "demo": opened.demo, "token": opened.token}
    if came_from is not None:
        try:
            await record_open(opened.org_id, opened.demo, came_from)
        except Exception:  # allow-ble: REQ-2006 (maintainer 2026-12-28), a visit that cannot be counted still gets its demo; logged with its cause
            log.exception("the visit to demo %s was not counted", opened.demo)
    await warm(request.app, opened, {"Authorization": f"Bearer {opened.token}"})
    return {"org_id": opened.org_id, "demo": opened.demo, "token": opened.token}


@router.get("/{name}/status")
async def demo_status(name: str, ticket: str | None = _TICKET) -> dict:
    """Whether the published demo ``name`` can be opened now, and how many places are free: a
    probe for the live demos page and for monitoring, which opens nothing (REQ-2006). With the
    ticket of an open under way, where its sandbox waits in line for a start (``queued``)."""
    from provisa.api.demo_sandbox import demo_status as _status

    _require_tier()
    return await _status(name, ticket)


@named_router.post("/closing", status_code=204)
async def closing(request: Request) -> None:
    """The visitor's tab of this sandbox is closing (REQ-2065), said by the tab as it unloads. A
    visitor's sandbox is deleted unless a request reaches it within the grace period; a named
    sandbox, a signed-in person's, is never deleted for it -- marked nothing, answered the same."""
    from provisa.api.demo_sandbox import VISITOR, mark_closing, visitor_user_id
    from provisa.api.sandbox_tier import is_sandbox_tier_org, is_template_org
    from provisa.core.request_context import require_current_org

    _require_tier()
    org_id = require_current_org()
    if not is_sandbox_tier_org(org_id) or is_template_org(org_id):
        raise ApiError(404, "sandbox.not_a_sandbox", "This organization is not a demo sandbox")
    identity = getattr(request.state, "identity", None)
    if identity is not None and identity.user_id == visitor_user_id(org_id):
        await mark_closing(org_id)
        return
    if await _kind_of(org_id) == VISITOR:
        raise ApiError(403, "sandbox.not_its_visitor", "Only the sandbox's visitor closes it")


@named_router.post("/queried", status_code=204)
async def queried(request: Request) -> None:
    """The visitor of this sandbox ran a query, said by their tab: the server alone cannot tell it
    from the queries the pages run for themselves. Counted for the visit (demo_visits.py)."""
    from provisa.api.demo_sandbox import visitor_user_id
    from provisa.api.demo_visits import record_query
    from provisa.core.request_context import require_current_org

    _require_tier()
    org_id = require_current_org()
    identity = getattr(request.state, "identity", None)
    if identity is None or identity.user_id != visitor_user_id(org_id):
        raise ApiError(403, "sandbox.not_its_visitor", "Only the sandbox's visitor says this")
    await record_query(org_id)


async def _kind_of(org_id: str) -> str | None:
    from sqlalchemy import select

    from provisa.api.admin.orgs_router import _admin_pool
    from provisa.core.schema_admin import demo_sandboxes

    async with _admin_pool().acquire() as conn:
        row = (
            await conn.execute_core(
                select(demo_sandboxes.c.kind).where(demo_sandboxes.c.org_id == org_id)
            )
        ).fetchone()
    return None if row is None else row[0]


@named_router.post("/{name}")
async def open_named(name: str, request: Request) -> dict:
    """The signed-in person's own sandbox of the published demo ``name``: the one they already
    have open, from any of their devices, or a new one. Nobody else can be admitted to it -- the
    sandbox role holds no user_management (REQ-1597)."""
    from provisa.api.demo_sandbox import NAMED, named_sandbox_of, open_sandbox, warm

    _require_tier()
    identity = getattr(request.state, "identity", None)
    if identity is None or is_unsecured(identity):
        raise ApiError(401, "sandbox.sign_in_required", "Sign in to open your own sandbox")
    existing = await named_sandbox_of(identity.user_id, name)
    if existing is not None:
        return {"org_id": existing, "demo": name}
    opened = await open_sandbox(name, kind=NAMED, user_id=identity.user_id)
    await warm(request.app, opened, {"Authorization": request.headers["authorization"]})
    return {"org_id": opened.org_id, "demo": opened.demo}


@named_router.get("/limits")
async def limits() -> dict:
    """The limits every demo sandbox runs under, read from the operator settings that enforce them
    -- what the sandbox notice and the hosted-sandbox page tell a person, so the two cannot drift
    apart."""
    from provisa.core import settings_registry

    _require_tier()
    return {
        "engine": "duckdb",
        "memory_limit": int(settings_registry.value("sandbox.memory_limit")),
        "disk_limit": int(settings_registry.value("sandbox.disk_limit")),
        "idle_ttl": int(settings_registry.value("sandbox.idle_ttl")),
        "max_concurrent": int(settings_registry.value("sandbox.max_concurrent")),
    }
