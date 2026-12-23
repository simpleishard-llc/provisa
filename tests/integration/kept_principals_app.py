# Copyright (c) 2026 Kenneth Stott
# Canary: f3eed734-27ec-414b-94f9-6a02ad907e55
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The application with one compiled path in front of it, for ``test_kept_principals_e2e``.

``/probe`` answers who the caller is, as what role, and what that role may do. The path does what a
compiled adapter does (docs/arch/compiled-operations.md): a principal its store holds and the
control plane's access stamps still bear out answers from there (``"kept": true``); every other
request goes to the application, whose middleware resolves it and refuses it. ``/probe-cost``
times the lookup the first needs."""

# Requirements: REQ-2404

from __future__ import annotations

import asyncio
import time

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from main import app as provisa
from provisa.api.app import state
from provisa.auth import kept_principals
from provisa.auth.middleware import _requested_org_from_host


def _answer(kept: bool, user_id: str, org_id: str, role: str) -> dict:
    roles = state.org_registry.get(org_id).roles
    held = sorted(roles[role]["capabilities"])
    return {"kept": kept, "user": user_id, "org": org_id, "role": role, "capabilities": held}


async def _probe(request: Request) -> JSONResponse:
    s = request.state
    return JSONResponse(_answer(False, s.identity.user_id, s.active_org_id, s.role))


provisa.router.routes.insert(0, Route("/probe", _probe))


def _find(request: Request):
    store = kept_principals.opened()
    assert store is not None, "the platform and tenant planes are one database here"
    return store.find(
        request.headers["authorization"].partition(" ")[2],
        org=_requested_org_from_host(request),
        roles=request.headers.get("x-provisa-role"),
        env=request.headers.get("x-provisa-env"),
    )


def _cost(request: Request, times: int) -> dict:
    """Seconds one lookup takes, as elapsed time and as this thread's processor time.

    The processor interval is read inside the elapsed one (wall, cpu ... cpu, wall): a thread that
    never leaves the processor spends as much processor time as elapsed time, so an interval read
    around the other's end would count time the elapsed one did not."""
    wall_start = time.perf_counter()
    cpu_start = time.thread_time()
    for _ in range(times):
        assert _find(request) is not None
    cpu_end = time.thread_time()
    wall_end = time.perf_counter()
    return {
        "wall_us": (wall_end - wall_start) / times * 1e6,
        "cpu_us": (cpu_end - cpu_start) / times * 1e6,
    }


async def app(scope, receive, send):
    if scope["type"] == "lifespan":

        async def started(message):
            if message["type"] == "lifespan.startup.complete":
                kept_principals.open_store(state)
            elif message["type"] == "lifespan.shutdown.complete":
                kept_principals.close_store()
            await send(message)

        return await provisa(scope, receive, started)
    if scope["type"] == "http" and scope["path"] == "/probe-cost":
        answer = JSONResponse(await asyncio.to_thread(_cost, Request(scope), 2000))
        return await answer(scope, receive, send)
    if scope["type"] == "http" and scope["path"] == "/probe":
        found = await asyncio.to_thread(_find, Request(scope))
        if found is not None:
            answer = JSONResponse(_answer(True, found.user_id, found.org_id, found.role_id))
            return await answer(scope, receive, send)
    return await provisa(scope, receive, send)
