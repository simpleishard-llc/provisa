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
the orgs' plan set, the hot tier changed, and the process's GIL held for a while."""

from __future__ import annotations

import asyncio
import collections
import ctypes
import logging
import os
import threading
from pathlib import Path
from typing import Any

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route, Router

import main
from provisa import otel_compat
from provisa.api import (
    build_after_answer,
    http_cypher,
    http_documents,
    http_graphql,
    http_rest,
    http_sparql,
    otel_setup,
)
from provisa.core import config_watch, egress, model_epochs
from provisa.encryption import org_encryption_loaded
from provisa.federation.duckdb_runtime import DuckDBFederationRuntime
from provisa.pgwire import _pipeline, served_plan
from tests.settled_main import WithRoutes, epoch_moves, settled

#: Why the last read that was not kept was not.
_last: list[str] = [""]


class _Last(logging.Handler):
    def emit(self, record: logging.LogRecord) -> None:
        _last[0] = record.getMessage()


# Why a read was not kept, in the server's log and in its state.
for _front in (
    "http_graphql",
    "http_sql",
    "http_cypher",
    "http_sparql",
    "http_rest",
    "http_documents",
):
    _why = logging.getLogger(f"provisa.api.{_front}")
    _why.setLevel(logging.DEBUG)
    _why.addHandler(logging.StreamHandler())
    _why.addHandler(_Last())

_begun_cypher = http_cypher.begun


async def _begun_where_kept(raw_request: Request, path: str, kind: Any) -> Any:
    """No Cypher read is kept, nor looked at to be kept, of a request that carries ``baggage``, nor
    any at all where KEPT_READS_NO_CYPHER is set: those are answered as if there were no adapter, so
    that what keeping a read does to its answer is seen beside them."""
    if os.environ.get("KEPT_READS_NO_CYPHER") == "1" or "baggage" in raw_request.headers:
        return None
    return await _begun_cypher(raw_request, path, kind)


http_cypher.begun = _begun_where_kept  # type: ignore[assignment]

_begun_sparql = http_sparql.begun


async def _sparql_begun_where_kept(raw_request: Request, path: str, kind: Any) -> Any:
    """As :func:`_begun_where_kept`, of a SPARQL read: none where KEPT_READS_NO_SPARQL is set."""
    if os.environ.get("KEPT_READS_NO_SPARQL") == "1" or "baggage" in raw_request.headers:
        return None
    return await _begun_sparql(raw_request, path, kind)


http_sparql.begun = _sparql_begun_where_kept  # type: ignore[assignment]

_begun_rest = http_rest.begun


async def _rest_begun_where_kept(raw_request: Request, path: str, kind: Any) -> Any:
    """As :func:`_begun_where_kept`, of a table read by GET: none where KEPT_READS_NO_REST is set."""
    if os.environ.get("KEPT_READS_NO_REST") == "1" or "baggage" in raw_request.headers:
        return None
    return await _begun_rest(raw_request, path, kind)


http_rest.begun = _rest_begun_where_kept  # type: ignore[assignment]
http_documents.begun = _rest_begun_where_kept  # type: ignore[assignment]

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


#: The statements the DuckDB engine has begun to run (``run_sync`` and ``run_kept``), whoever asked,
#: those whose first rows it has found, or that have ended, those its Rust driver answered, and those
#: it was given in any way, a buffered one (``run``) too.
_duckdb_runs: collections.Counter[str] = collections.Counter()
_run_sync = DuckDBFederationRuntime._run_sync
_driven = DuckDBFederationRuntime._driven
_prepared = DuckDBFederationRuntime._prepared


def _counted_run(self: DuckDBFederationRuntime, statement: Any, driver: Any) -> Any:
    _duckdb_runs["begun"] += 1
    try:
        return _run_sync(self, statement, driver)
    finally:
        _duckdb_runs["opened"] += 1


def _counted_driven(self: DuckDBFederationRuntime, *args: Any) -> Any:
    opened = _driven(self, *args)
    _duckdb_runs["driven"] += opened is not None
    return opened


def _counted_prepared(self: DuckDBFederationRuntime, *args: Any, **how: Any) -> Any:
    _duckdb_runs["prepared"] += 1
    return _prepared(self, *args, **how)


def _duckdb_open(state: Any) -> int:
    """The DuckDB engine's statements that have not ended: each holds a cursor until it has."""
    runtime = getattr(state.federation_engine._backend, "_runtime", None)
    return len(runtime._cursors) if isinstance(runtime, DuckDBFederationRuntime) else 0


DuckDBFederationRuntime._prepared = _counted_prepared  # type: ignore[method-assign]
DuckDBFederationRuntime._run_sync = _counted_run  # type: ignore[method-assign]
DuckDBFederationRuntime._driven = _counted_driven  # type: ignore[method-assign]


#: Whether the deployment org's encryption ring was resolved (REQ-1574) when this worker's watcher
#: started, which is before anything reloads the model.
_ring_at_start: list[bool] = []
_start_watch = config_watch.start


def _recorded_start(targets: Any) -> None:
    from provisa.api.app import state

    _ring_at_start.append(org_encryption_loaded(state.org_id))
    _start_watch(targets)


config_watch.start = _recorded_start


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
            "duckdb_runs": _duckdb_runs["begun"],
            "duckdb_driven": _duckdb_runs["driven"],
            "duckdb_prepared": _duckdb_runs["prepared"],
            "duckdb_open": _duckdb_open(state),
            "duckdb_running": _duckdb_runs["begun"] - _duckdb_runs["opened"],
            "generation": model_epochs.current(),
            "kept": sum(len(org) for org in serving._orgs.values()),
            "refused": len(serving._refused),
            "passes": build_after_answer.pending(),
            "why": _last[0],
            "passed": http_graphql.passed(),
            "ring_at_start": _ring_at_start[0],
        }
    )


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


async def _reload(_request: Request) -> JSONResponse:
    """Reload the default org's model as this worker's watcher does when it looked while a save's
    model was being built (REQ-1914): it saw a newer stamp, and by its turn the save has built it."""
    from provisa.api import model_reload
    from provisa.api.app import state
    from provisa.auth.wiring import resolve_default_org_id
    from provisa.core.connection_loop import spawn_background
    from provisa.core.request_context import current_org

    current_org.set(resolve_default_org_id(state.config))
    reloading = spawn_background(
        model_reload.reload_model(state._active_runtime()), name="test-reload"
    )
    await asyncio.wrap_future(reloading)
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


async def _hot(request: Request) -> JSONResponse:
    """Change the default org's hot tier as a busy server does, and say which tables are held hot
    after: ``{"change": "refresh"}`` loads every held and configured table again from its source,
    as the refresh interval does; ``{"change": "drop", "table": name}`` stops holding one, as a
    write does; ``{"change": "moved", "table": name}`` says a registered table's rows held hot for
    every read changed, as the hot tier says it (``model_epochs.tables_moved``), whether or not it
    holds any; ``{"change": "look"}`` changes nothing."""
    from provisa.api.app import state
    from provisa.auth.wiring import resolve_default_org_id
    from provisa.core.request_context import current_org

    current_org.set(resolve_default_org_id(state.config))
    manager = state.hot_manager
    assert manager is not None, "the hot tier is off"
    asked = await request.json()
    if asked["change"] == "refresh":
        await manager.refresh(state.federation_engine)
    elif asked["change"] == "drop":
        (table_id,) = [
            e["table_id"] for e in manager.snapshot() if e["table_name"] == asked["table"]
        ]
        await manager.invalidate(table_id)
    elif asked["change"] == "moved":
        (table_id,) = [int(t["id"]) for t in state.tables if t["table_name"] == asked["table"]]
        model_epochs.tables_moved([table_id])
    else:
        assert asked["change"] == "look", asked
    return JSONResponse(sorted(e["table_name"] for e in manager.snapshot() if e["loaded"]))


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
    """The query instruments, in the place of those a collector is sent: what each was given. A
    request gives both on its own thread, and other requests theirs meanwhile."""

    def __init__(self) -> None:
        self.given: list[dict[str, Any]] = []
        self._own = threading.local()

    def add(self, _count: int, attributes: dict[str, Any]) -> None:
        self.given.append(attributes)
        self._own.last = attributes

    def record(self, took_ms: float, attributes: dict[str, Any]) -> None:
        assert took_ms > 0 and attributes == self._own.last


_counted = _Counted()
otel_setup.query_counter = _counted
otel_compat.register_query_instruments(_counted, _counted)


async def _signals(request: Request) -> JSONResponse:
    """The server spans of the requests to ``path`` (GraphQL's when it names none) by ``method``
    (POST when it names none), newest first, and what was counted."""
    method = request.query_params.get("method", "POST")
    path = request.query_params.get("path", "/data/graphql")
    # REQ-2442: a span is put in the recent-spans view off the request path, after its response.
    assert otel_setup.spans_handed_on()
    spans = [
        s
        for s in otel_setup.span_buffer.recent()
        if s["name"].split(" ")[0] == method and s["attrs"].get("http.target") == path
    ]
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


async def _recorded(_request: Request) -> JSONResponse:
    """Wait until every audit record this process has accepted is written: a request's, by either
    path, are accepted before its answer ends."""
    from provisa.audit import writer

    written = await asyncio.to_thread(writer.flush_audit, 30.0)
    return JSONResponse({"written": written, "status": writer.audit_writer_status()})


_OWN = Router(
    [
        Route("/test/recorded", _recorded),
        Route("/test/state", _state),
        Route("/test/settled", settled),
        Route("/test/hold", _hold),
        Route("/test/moves", epoch_moves),
        Route("/test/engines", _left_to_the_engine),
        Route("/test/watcher", _watcher, methods=["PUT"]),
        Route("/test/reload", _reload, methods=["PUT"]),
        Route("/test/scratch", _scratch),
        Route("/test/signals", _signals),
        Route("/test/egress", _egress),
        Route("/test/setting", _setting, methods=["PUT"]),
        Route("/test/approval-hook", _approval_hook, methods=["PUT"]),
        Route("/test/plan", _plan, methods=["GET", "PUT"]),
        Route("/test/hot", _hot, methods=["PUT"]),
    ]
)


app = WithRoutes(main.app, _OWN)
