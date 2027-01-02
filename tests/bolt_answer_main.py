# Copyright (c) 2026 Kenneth Stott
# Canary: 7b1f0a4d-52c6-4e8b-93ad-1c60e7f5d284
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""``tests.kept_reads_main:app`` with a route that has Bolt's reads answered as they were before
their batches were packed (REQ-2404), and says how each was (tests/unit/test_bolt_answer.py). None is
kept, nor answered from a kept read, unless it is told to (tests/unit/test_bolt_kept_reads.py)."""

from __future__ import annotations

import collections
import logging
import sys
import threading
import traceback
from typing import Any

from sqlalchemy import select
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from provisa.api import http_graphql, otel_setup
from provisa.bolt import answer, kept, session
from provisa.core import model_epochs, trace_scope
from provisa.gql import assembler
from provisa.pgwire import _pipeline
from tests import kept_reads_main

_from_rows = [False]
_keeps = [False]
_late = [False]
_counted: collections.Counter[str] = collections.Counter()
_read = answer.read
_from_cursor = answer._from_cursor
_assemble = assembler.assemble_rows


async def _switched(
    plan: Any, state: Any, translation: Any, version: tuple[int, int], ran: Any = None
) -> Any:
    if _from_rows[0]:
        return await _pipeline._execute_plan(plan)
    given = await _read(plan, state, translation, version, ran)
    _counted["packed"] += isinstance(given, tuple)
    return given


async def _counted_cursor(*args: Any) -> Any:
    _counted["cursor"] += 1
    return await _from_cursor(*args)


def _counted_assemble(*args: Any, **kwargs: Any) -> Any:
    _counted["assembled"] += 1
    return _assemble(*args, **kwargs)


_adapter = kept.adapter
_observe = kept.observe
_run_kept = session.BoltSession._run_kept
_may_lend = session.BoltSession.may_lend
_lends = [True]
_lent_before = [0]


def _adapter_when_told() -> Any:
    return _adapter() if _keeps[0] else None


def _observed_when_told(message: bytes) -> Any:
    return _observe(message) if _keeps[0] else kept.Ran()


def _counted_kept(self: Any, message: bytes, *asked: Any) -> Any:
    answered, failure = _run_kept(self, message, *asked)
    if answered:
        _counted["kept"] += 1
    elif _keeps[0]:
        _counted["pythons"] += 1
    return answered, failure


def _lends_when_told(self: Any) -> bool:
    return _lends[0] and _may_lend(self)


class _Ahead(threading.local):
    """How far ahead this thread finds the clock by which the debug-trace windows age."""

    by = 0.0


_ahead = _Ahead()
_clock = trace_scope._monotonic
_keep_read = kept.Ran.keep


async def _kept_when_told(self: kept.Ran, *args: Any) -> None:
    _ahead.by = trace_scope.SNAPSHOT_TTL_SECONDS if _late[0] else 0.0
    try:
        await _keep_read(self, *args)
    finally:
        _ahead.by = 0.0


trace_scope._monotonic = lambda: _clock() + _ahead.by
kept.Ran.keep = _kept_when_told  # type: ignore[method-assign]
kept.adapter = _adapter_when_told
kept.observe = _observed_when_told
session.BoltSession._run_kept = _counted_kept  # type: ignore[method-assign]
session.BoltSession.may_lend = _lends_when_told  # type: ignore[method-assign]

# Why a read was not kept, or not answered from a kept one: in the server's log and its state.
for _name in ("provisa.bolt.kept", "provisa.bolt.session"):
    _why = logging.getLogger(_name)
    _why.setLevel(logging.DEBUG)
    _why.addHandler(logging.StreamHandler())


class _Last(kept_reads_main._Last):
    def emit(self, record: logging.LogRecord) -> None:
        if "is not kept" in record.getMessage() or "is Python's" in record.getMessage():
            super().emit(record)


for _name in ("provisa.bolt.kept", "provisa.bolt.session"):
    logging.getLogger(_name).addHandler(_Last())


answer.read = _switched
answer._from_cursor = _counted_cursor
assembler.assemble_rows = _counted_assemble


async def _bolt(request: Request) -> JSONResponse:
    """``{"rows": true}``: answer from rows; false: from batches. ``{"keep": true}``: keep reads,
    and answer from them; without it, neither. ``{"lend": false}``: lend no connection's socket.
    ``{"late": true}``: the debug-trace windows a read was served under have passed their time once
    it is to be kept. The counts since the last call; ``kept``: of ``lent`` RUNs, answered on a
    lent socket, too."""
    told = await request.json()
    _from_rows[0], _keeps[0] = told["rows"], told.get("keep", False)
    _lends[0] = told.get("lend", True)
    _late[0] = told.get("late", False)
    serving = http_graphql.serving_now()
    if serving is not None:
        if lent := serving.adapter.lent - _lent_before[0]:
            _lent_before[0] += lent
            _counted.update(lent=lent, kept=lent)
        # A socket lent before is given back at its next RUN.
        serving.adapter.under(model_epochs.current() if _keeps[0] and _lends[0] else 0)
    counts = dict(_counted)
    _counted.clear()
    return JSONResponse(counts)


async def _index_unbuilt(request: Request) -> JSONResponse:
    """The index built on the engine's copy of ``{"table": name}`` is recorded as still to build,
    as a landing of the table records it, and this worker reads the record, as its watcher does.
    How many indexes were recorded as built before."""
    from provisa.api.app import state
    from provisa.auth.wiring import resolve_default_org_id
    from provisa.core import source_indexes
    from provisa.core.request_context import current_org
    from provisa.federation import replica_state

    current_org.set(resolve_default_org_id(state.config))
    key = replica_state.replica_key("fares-pg", "public", (await request.json())["table"])
    table, row = replica_state._index_row(key)
    built: list[str] = []

    def unbuilt(held: dict[str, Any]) -> None:
        built.extend(held["built"])
        held["built"] = []

    async with state._active_runtime().tenant_db.acquire() as conn:
        held = (await conn.execute_core(select(table.c.index_state).where(row))).scalar_one()
        assert await replica_state.settle_index_state(conn, key, held["for"], unbuilt)
    await source_indexes.read_copies(state)
    return JSONResponse(len(built))


async def _where(_request: Request) -> JSONResponse:
    """Where each Bolt connection's thread is, the innermost frames last, and how many are there."""
    frames = sys._current_frames()
    at = collections.Counter(
        "".join(traceback.format_stack(frames[thread.ident])[-14:])
        for thread in threading.enumerate()
        if thread.name == "bolt-conn" and thread.ident in frames
    )
    return JSONResponse(at.most_common(6))


async def _runs(_request: Request) -> JSONResponse:
    """The spans of the RUNs, newest first, and what was counted."""
    assert otel_setup.spans_handed_on()
    spans = [s for s in otel_setup.span_buffer.recent() if s["name"] == "bolt.run"]
    return JSONResponse({"spans": spans, "counted": kept_reads_main._counted.given})


# Beside the routes of the app it adds to: that app answers every path of a test's own.
kept_reads_main._OWN.routes.append(Route("/test/bolt", _bolt, methods=["PUT"]))
kept_reads_main._OWN.routes.append(Route("/test/index", _index_unbuilt, methods=["PUT"]))
kept_reads_main._OWN.routes.append(Route("/test/where", _where))
kept_reads_main._OWN.routes.append(Route("/test/runs", _runs))
app = kept_reads_main.app
