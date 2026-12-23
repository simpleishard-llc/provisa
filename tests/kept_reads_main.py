# Copyright (c) 2026 Kenneth Stott
# Canary: ca14b8f1-f005-44e4-9dbe-2309345d7861
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""``main:app`` with routes of a test's own (tests/unit/test_http_graphql_adapter.py): what the
compiled adapter has answered, the signals it left, a setting stored, the approval hook configured,
the orgs' plan set, and the process's GIL held for a while."""

from __future__ import annotations

import collections
import ctypes
import logging
import os
import time
import traceback
from pathlib import Path
from typing import Any

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route, Router

import main
from provisa import otel_compat
from provisa.api import build_after_answer, http_graphql, otel_setup
from provisa.core import model_epochs, source_indexes

# Why a read was not kept, in the server's log.
_why = logging.getLogger("provisa.api.http_graphql")
_why.setLevel(logging.DEBUG)
_why.addHandler(logging.StreamHandler())

#: What ended the kept reads last: each move of the number they are kept under, and who made it.
_ended: collections.deque[tuple[int, float, list[str]]] = collections.deque(maxlen=12)
_epoch_moved = model_epochs.moved


def _moved() -> None:
    _epoch_moved()
    frames = [
        f"{Path(f.filename).name}:{f.lineno} {f.name}"
        for f in traceback.extract_stack()[:-1]
        if "/provisa/" in f.filename and "site-packages" not in f.filename
    ]
    _ended.append((model_epochs.current(), time.monotonic(), frames[-12:]))


model_epochs.moved = _moved

# The scheduled read of the sources' indexes drops the facts of a source no query has asked since
# the last (REQ-2404), which ends every kept read, at an instant no test chooses: a server whose
# test counts each request the adapter answers says how far apart they are.
if "PROVISA_TEST_INDEX_MINUTES" in os.environ:
    source_indexes.MINUTES = int(os.environ["PROVISA_TEST_INDEX_MINUTES"])

# PyDLL keeps the GIL through the call, as no Python code can.
_usleep = ctypes.PyDLL(None).usleep


async def _state(_request: Request) -> JSONResponse:
    serving = http_graphql._serving
    assert serving is not None
    return JSONResponse(
        {
            "served": http_graphql.served(),
            "generation": model_epochs.current(),
            "kept": sum(len(org) for org in serving._orgs.values()),
            "refused": len(serving._refused),
            "passes": build_after_answer.pending(),
            "ended": [
                f"{number}, {time.monotonic() - at:.2f} s ago: {' > '.join(by)}"
                for number, at, by in list(_ended)
            ],
        }
    )


async def _hold(request: Request) -> JSONResponse:
    """Hold the GIL for ``us`` microseconds, once ``began`` is there to say so."""
    Path(request.query_params["began"]).touch()
    _usleep(int(request.query_params["us"]))
    return JSONResponse({})


async def _setting(request: Request) -> JSONResponse:
    """Store a deployment setting as the settings page does, with no one signed in to do it."""
    from provisa.api.app import state
    from provisa.core import settings_registry

    values = await request.json()
    settings_registry.validate(values)
    settings_registry.store(state.admin_db, values, updated_by="test")
    return JSONResponse({})


async def _watcher(request: Request) -> JSONResponse:
    """Stop this worker's watcher from reading the access stamps, as a stalled thread does, or let
    it read again."""
    from provisa.api.app import state
    from provisa.auth import access_watch

    watch = access_watch.of(state)
    if (await request.json())["reads"]:
        vars(watch).pop("_tick", None)
    else:
        vars(watch)["_tick"] = lambda _conns: None
    return JSONResponse({})


async def _scratch(_request: Request) -> JSONResponse:
    """The scratch tables the engine holds (REQ-1986)."""
    from provisa.api.app import state
    from provisa.auth.wiring import resolve_default_org_id
    from provisa.core.request_context import current_org

    current_org.set(resolve_default_org_id(state.config))
    with state.federation_engine.isolated_sync() as engine:
        engine.execute("SELECT table_name FROM information_schema.tables")
        held = [name for (name,) in engine.fetchall() if name.startswith("scratch__")]
    return JSONResponse(held)


async def _approval_hook(request: Request) -> JSONResponse:
    """Write the deployment's approval hook (``auth.approval_hook``: a block, or None for none) in
    its configuration as read from its file, as a read of a changed file does. The next build
    makes the configuration from it (REQ-1919) and puts the hook built from that in force on every
    org (``app_loaders._deploy_approval_hook``)."""
    from provisa.api.app import state

    raw = state.raw_config
    assert raw is not None
    state.raw_config = {**raw, "auth": {**raw["auth"], "approval_hook": await request.json()}}
    return JSONResponse({})


#: The commercial plugin of a test's own, while one is installed (tests/plan_limits_plugin.py).
_plugin: Any = None


async def _plan(request: Request) -> JSONResponse:
    """Put every org on a plan, as the commercial plugin does (``{"plan": "trial"}``; None: no
    plugin), or say how many ops it has metered."""
    global _plugin
    from provisa.core import commerce, model_epochs

    if request.method == "PUT":
        from tests.plan_limits_plugin import Plugin

        plan = (await request.json())["plan"]
        _plugin = None if plan is None else Plugin(plan)
        commerce._PLUGIN, commerce._LOADED = _plugin, True
        # A plugin is loaded at startup, before any read is kept; put in a running process, it
        # stands in for a restart: what was kept without it is dropped.
        model_epochs.moved()
    return JSONResponse({"ops": None if _plugin is None else _plugin.ops})


class _Counted:
    """The query instruments, in the place of those a collector is sent: what each was given."""

    def __init__(self) -> None:
        self.given: list[dict[str, Any]] = []

    def add(self, _count: int, attributes: dict[str, Any]) -> None:
        self.given.append(attributes)

    def record(self, took_ms: float, attributes: dict[str, Any]) -> None:
        assert took_ms > 0 and attributes == self.given[-1]


_counted = _Counted()
otel_setup.query_counter = _counted
otel_compat.register_query_instruments(_counted, _counted)


async def _signals(_request: Request) -> JSONResponse:
    """The GraphQL requests' server spans, newest first, and what was counted."""
    # REQ-2442: a span is put in the recent-spans view off the request path, after its response.
    assert otel_setup.spans_handed_on()
    spans = [s for s in otel_setup.span_buffer.recent() if s["name"] == "POST /data/graphql"]
    return JSONResponse({"spans": spans, "counted": _counted.given})


_OWN = Router(
    [
        Route("/test/state", _state),
        Route("/test/hold", _hold),
        Route("/test/watcher", _watcher, methods=["PUT"]),
        Route("/test/scratch", _scratch),
        Route("/test/signals", _signals),
        Route("/test/setting", _setting, methods=["PUT"]),
        Route("/test/approval-hook", _approval_hook, methods=["PUT"]),
        Route("/test/plan", _plan, methods=["GET", "PUT"]),
    ]
)


class _WithRoutes:
    """The test's routes, which ask no one to sign in, and every other request as it is served."""

    def __init__(self, app: Any) -> None:
        self.app = app  # where http_listener finds the application it is to stand in front of

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        own = scope["type"] == "http" and scope["path"].startswith("/test/")
        await (_OWN if own else self.app)(scope, receive, send)


app = _WithRoutes(main.app)
