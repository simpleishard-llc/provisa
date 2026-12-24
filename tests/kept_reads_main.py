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
from provisa.api import build_after_answer, column_drift, http_graphql, otel_setup
from provisa.core import egress, model_epochs
from provisa.pgwire import _pipeline, served_plan

# Why a read was not kept, in the server's log.
for _front in ("http_graphql", "http_sql"):
    _why = logging.getLogger(f"provisa.api.{_front}")
    _why.setLevel(logging.DEBUG)
    _why.addHandler(logging.StreamHandler())

# PyDLL keeps the GIL through the call, as no Python code can.
_usleep = ctypes.PyDLL(None).usleep


#: The pgwire requests given a kept plan (pgwire/served_plan.py), since the start.
_pgwire: collections.Counter[str] = collections.Counter()
_plan_served = served_plan.served


def _counted_served(*args: Any) -> Any:
    plan = _plan_served(*args)
    _pgwire["served"] += plan is not None
    return plan


served_plan.served = _counted_served


async def _state(_request: Request) -> JSONResponse:
    from provisa.api.app import state
    from provisa.auth.wiring import resolve_default_org_id
    from provisa.core import source_indexes
    from provisa.core.request_context import current_org

    serving = http_graphql._serving
    assert serving is not None
    current_org.set(resolve_default_org_id(state.config))
    return JSONResponse(
        {
            "declared": len(source_indexes._held(state).declared),
            "pid": os.getpid(),
            "served": http_graphql.served(),
            "pgwire_served": _pgwire["served"],
            "generation": model_epochs.current(),
            "kept": sum(len(org) for org in serving._orgs.values()),
            "refused": len(serving._refused),
            "passes": build_after_answer.pending(),
        }
    )


#: Where each move of the model's epochs came from, the latest last: what ended the kept reads.
_moves: collections.deque[tuple[float, str]] = collections.deque(maxlen=50)
_moved = model_epochs.moved


def _recorded_move() -> None:
    _moves.append((time.time(), "".join(traceback.format_stack(limit=8)[:-1])))
    _moved()


model_epochs.moved = _recorded_move


#: Why the engine was left the latest reads of a SQLite file, and the statement of each (REQ-1660).
_engines: collections.deque[tuple[str, str]] = collections.deque(maxlen=20)
_file_keeps = _pipeline.file_keeps


def _recorded_reason(physical: Any, state: Any, source_id: str, declared: Any) -> str | None:
    why = _file_keeps(physical, state, source_id, declared)
    if why is not None:
        _engines.append((why, physical.sql("postgres")))
    return why


_pipeline.file_keeps = _recorded_reason


async def _left_to_the_engine(_request: Request) -> JSONResponse:
    return JSONResponse(list(_engines))


async def _epoch_moves(_request: Request) -> JSONResponse:
    """When each of the latest moves of the epochs was, and where it came from, oldest first."""
    return JSONResponse(list(_moves))


#: The checks of the columns' types against their sources (REQ-2320): how many were asked for since
#: this worker's start, and how many of them have ended.
_checks: collections.Counter[str] = collections.Counter()
_check = column_drift._check_logged


def _counted_check(state: Any) -> Any:
    _checks["asked"] += 1  # when it is asked for: one still queued has not ended

    async def _run() -> None:
        try:
            await _check(state)
        finally:
            _checks["ended"] += 1

    return _run()


column_drift._check_logged = _counted_check


async def _settled(_request: Request) -> JSONResponse:
    """Whether this worker is done with what its start leaves behind: its sources have been asked
    the types of their columns, and the model is built as stored. The types first recorded are a
    change of the model (REQ-2320), and no read is kept while the build they cause runs. Loaded
    here where it is not yet: a server told to look for changes every ten minutes would else serve
    another model than the worker beside it."""
    from provisa.api import model_reload
    from provisa.api.app import rebuild_in_progress, state
    from provisa.auth.wiring import resolve_default_org_id
    from provisa.core.request_context import current_org

    current_org.set(resolve_default_org_id(state.config))
    checking = not _checks["asked"] or _checks["asked"] != _checks["ended"]
    if not checking:
        await model_reload.catch_up_within(state._active_runtime(), 30)
    model = (await model_reload.health())["model"]
    waits_on = {
        "checks": checking or _checks["asked"] != _checks["ended"],
        "model": model["loaded"] != model["stored"],
        "build": rebuild_in_progress(),
        "passes": build_after_answer.pending() > 0,
    }
    return JSONResponse(
        {
            "pid": os.getpid(),
            "settled": not any(waits_on.values()),
            "waits_on": waits_on,
            "checks": _checks,
            "model": model,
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


async def _signals(request: Request) -> JSONResponse:
    """The server spans of the requests to ``path`` (GraphQL's when it names none), newest first,
    and what was counted."""
    name = f"POST {request.query_params.get('path', '/data/graphql')}"
    # REQ-2442: a span is put in the recent-spans view off the request path, after its response.
    assert otel_setup.spans_handed_on()
    spans = [s for s in otel_setup.span_buffer.recent() if s["name"] == name]
    return JSONResponse({"spans": spans, "counted": _counted.given})


#: The bytes each org's answers were metered as (REQ-1452), by either path, since the start.
_metered: collections.Counter[str] = collections.Counter()
_report = egress.report


def _recorded_report(org_id: str | None, n_bytes: int) -> None:
    if org_id is not None:
        _metered[org_id] += n_bytes
    _report(org_id, n_bytes)


egress.report = _recorded_report


async def _egress(_request: Request) -> JSONResponse:
    return JSONResponse(_metered)


_OWN = Router(
    [
        Route("/test/state", _state),
        Route("/test/settled", _settled),
        Route("/test/hold", _hold),
        Route("/test/moves", _epoch_moves),
        Route("/test/engines", _left_to_the_engine),
        Route("/test/watcher", _watcher, methods=["PUT"]),
        Route("/test/scratch", _scratch),
        Route("/test/signals", _signals),
        Route("/test/egress", _egress),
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
