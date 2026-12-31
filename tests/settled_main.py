# Copyright (c) 2026 Kenneth Stott
# Canary: 7b0d6f2e-93c1-4c5a-8e47-51f2a6d09b3c
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""``main:app`` with a route that says when a server is done with what its start leaves behind.

A fresh server answers before its sources have been asked the types of their columns. The first
types recorded are a change of the model (REQ-2320), so it lists the sources' columns and builds the
model once more just after its start. A test that counts what reaches a source, or that expects an
answer to be kept, starts after that (``tests.integration.worker_boot_harness.model_settled``)."""

# Requirements: REQ-2320, REQ-120

from __future__ import annotations

import asyncio
import collections
import os
import time
import traceback
from collections.abc import Collection
from typing import Any

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route, Router

import main
from provisa.api import build_after_answer, column_drift
from provisa.core import model_epochs
from tests.copies_settled import copies_settled

#: Where each move of the model's epochs came from, the latest last: what ended the kept reads.
_moves: collections.deque[tuple[float, str]] = collections.deque(maxlen=50)
_moved = model_epochs.moved


def _recorded_move() -> None:
    _moves.append((time.time(), "".join(traceback.format_stack(limit=8)[:-1])))
    _moved()


model_epochs.moved = _recorded_move

_sources_moved = model_epochs.sources_moved


def _recorded_sources_move(org_id: str, source_ids: Collection[str]) -> None:
    """A change of what is known of some sources, which ends the kept reads run on them."""
    _moves.append((time.time(), "".join(traceback.format_stack(limit=8)[:-1])))
    _sources_moved(org_id, source_ids)


model_epochs.sources_moved = _recorded_sources_move


async def epoch_moves(_request: Request) -> JSONResponse:
    """When each of the latest moves of the epochs was, and where it came from, oldest first."""
    return JSONResponse(list(_moves))


#: The checks of the columns' types against their sources (REQ-2320): how many were asked for since
#: this worker's start, and how many of them have ended.
_checks: collections.Counter[str] = collections.Counter()
_check = column_drift._check_one_at_a_time


def _counted_check(state: Any) -> Any:
    _checks["asked"] += 1  # when it is asked for: one still queued has not ended

    async def _run() -> None:
        try:
            await _check(state)
        finally:
            _checks["ended"] += 1

    return _run()


column_drift._check_one_at_a_time = _counted_check


def _read_access(state: Any) -> None:
    """Read the access stamps the default org's requests rest on, as the watcher's next look does.
    The launcher seats an account in the control plane once a worker is up
    (``WorkerBoot._seat``, REQ-1105). A request answered on a reading taken before that would be
    followed by one that finds the stamp moved, which ends what a deployment with no sign-in had
    kept (REQ-120)."""
    from provisa.auth import access_watch, sign_in_turned_on
    from provisa.core import database

    watch = access_watch.of(state)
    for engine, schemas in watch._by_database(sign_in_turned_on._planes(state).schemas):
        with database.bounded_connection(engine) as conn:
            watch._read(conn, schemas)


async def settled(_request: Request) -> JSONResponse:
    """Whether this worker is done with what its start leaves behind: its sources have been asked
    the types of their columns, and the model is built as stored. The types first recorded are a
    change of the model (REQ-2320), and no read is kept while the build they cause runs. Loaded
    here where it is not yet: a server told to look for changes every ten minutes would else serve
    another model than the worker beside it. So are the access stamps (:func:`_read_access`), and the
    indexes built on the engine's copies (``tests.copies_settled``)."""
    from provisa.api import model_reload
    from provisa.api.app import rebuild_in_progress, state
    from provisa.auth.wiring import resolve_default_org_id
    from provisa.core import config_stamp
    from provisa.core.request_context import current_org

    current_org.set(resolve_default_org_id(state.config))
    checking = not _checks["asked"] or _checks["asked"] != _checks["ended"]
    if not checking:
        await model_reload.catch_up_within(state._active_runtime(), 30)
    await asyncio.to_thread(_read_access, state)
    rt = state._active_runtime()
    stored = await config_stamp.read(rt.model_db)
    model = {"loaded": rt.model_stamp, "stored": stored[config_stamp.MODEL]}
    waits_on = {
        "checks": checking or _checks["asked"] != _checks["ended"],
        "model": model["loaded"] != model["stored"],
        "build": rebuild_in_progress(),
        "passes": build_after_answer.pending() > 0,
        "copies": not await copies_settled(state),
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


class WithRoutes:
    """The test's routes, which ask no one to sign in, and every other request as it is served."""

    def __init__(self, app: Any, own: Router) -> None:
        self._own = own
        self.app = app  # where http_listener finds the application it is to stand in front of

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        own = scope["type"] == "http" and scope["path"].startswith("/test/")
        await (self._own if own else self.app)(scope, receive, send)


#: This module's own routes: what a server launched on it answers beside the application.
app = WithRoutes(
    main.app, Router([Route("/test/settled", settled), Route("/test/moves", epoch_moves)])
)
