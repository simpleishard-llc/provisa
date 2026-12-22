# Copyright (c) 2026 Kenneth Stott
# Canary: 3f6c1a8e-52d4-4b7e-9a10-7d2e8c4b1f63
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
"""The backend with timing marks on a GraphQL read's phases, for ui_query_time.py.

Started in place of ``main:app`` (``uvicorn ui_query_time_server:app --app-dir
demo/named/perf/bench``), on a test instance only. It imports ``main`` (the same application, the
compiled listener in front of it as main puts it there) and then wraps named functions of the
GraphQL path with ``perf_counter`` marks. Nothing under ``provisa/`` is changed: each mark is a
wrapper set on the module or class the call site reads the name from.

Every request that reaches Python leaves one record: its time in the server from the first ASGI
call to the end of the body, the time to its response's start, and for each marked phase the
summed milliseconds and calls. A read the compiled HTTP adapter answers never reaches Python and
leaves none; ``http_graphql.served()`` counts those. ``GET /__bench/phases`` answers the records
taken since the last call and that count, and is never recorded itself.

Why a read is not kept for the adapter is logged by ``Observed.keep`` at DEBUG on
``provisa.api.http_graphql``; that line is put on the request's record too."""

from __future__ import annotations

import functools
import inspect
import json
import logging
import sys
import threading
import time
from collections.abc import AsyncIterator, Callable
from contextvars import ContextVar
from typing import Any

import main  # noqa: F401 -- the application, built as uvicorn main:app builds it

from provisa.api import http_graphql
from provisa.api.data import endpoint, graphql_plan
from provisa.audit import graphql as audit_graphql
from provisa.cache import parts
from provisa.executor import json_encoders
from provisa.pgwire import _pipeline

PHASES_PATH = "/__bench/phases"


class _Record:
    """One request's marks."""

    def __init__(self, method: str, path: str) -> None:
        self.method = method
        self.path = path
        self.started = time.perf_counter()
        self.response_start_ms: float | None = None
        self.body_end_ms: float | None = None
        self.phases: dict[str, list[float]] = {}
        self.routes: list[str] = []
        self.not_kept: list[str] = []
        self.lock = threading.Lock()

    def add(self, name: str, ms: float) -> None:
        with self.lock:
            entry = self.phases.setdefault(name, [0.0, 0])
            entry[0] += ms
            entry[1] += 1

    def as_dict(self, total_ms: float) -> dict[str, Any]:
        return {
            "method": self.method,
            "path": self.path,
            "total_ms": total_ms,
            "response_start_ms": self.response_start_ms,
            "body_end_ms": self.body_end_ms,
            "phases": {k: {"ms": v[0], "calls": v[1]} for k, v in self.phases.items()},
            "routes": self.routes,
            "not_kept": self.not_kept,
        }


#: The request being served. The request thread runs it in a copy of this context, so the record
#: object (not the variable) is what the phases reach.
_current: ContextVar[_Record | None] = ContextVar("ui_query_time_record", default=None)
_done: list[dict[str, Any]] = []
_done_lock = threading.Lock()


def _mark(name: str, fn: Callable[..., Any]) -> Callable[..., Any]:
    """``fn`` with its calls' wall time added to the current request's ``name``."""
    if inspect.iscoroutinefunction(fn):

        @functools.wraps(fn)
        async def timed_async(*args: Any, **kwargs: Any) -> Any:
            record = _current.get()
            t0 = time.perf_counter()
            try:
                return await fn(*args, **kwargs)
            finally:
                if record is not None:
                    record.add(name, (time.perf_counter() - t0) * 1000)

        return timed_async

    @functools.wraps(fn)
    def timed(*args: Any, **kwargs: Any) -> Any:
        record = _current.get()
        t0 = time.perf_counter()
        try:
            return fn(*args, **kwargs)
        finally:
            if record is not None:
                record.add(name, (time.perf_counter() - t0) * 1000)

    return timed


def _patch(owner: Any, attr: str, name: str) -> None:
    """Mark ``owner.attr`` as phase ``name``, and every loaded ``provisa`` module that bound the
    same function under the same name at import."""
    original = getattr(owner, attr)  # a missing name fails the start: the mark list is stale
    wrapped = _mark(name, original)
    setattr(owner, attr, wrapped)
    if inspect.isclass(owner):
        return
    for module_name, module in list(sys.modules.items()):
        if module is owner or not module_name.startswith("provisa"):
            continue
        if getattr(module, attr, None) is original:
            setattr(module, attr, wrapped)


async def _timed_batches(inner: AsyncIterator[list[tuple]]) -> AsyncIterator[list[tuple]]:
    """``inner``'s batches, the wait for each one added to ``execute.fetch``."""
    record = _current.get()
    try:
        while True:
            t0 = time.perf_counter()
            try:
                batch = await anext(inner)
            except StopAsyncIteration:
                return
            finally:
                if record is not None:
                    record.add("execute.fetch", (time.perf_counter() - t0) * 1000)
            yield batch
    finally:
        aclose = getattr(inner, "aclose", None)
        if aclose is not None:
            await aclose()


def _patch_open_plan_rows() -> None:
    """``open_plan_rows`` marked as ``execute.open``, its route noted and its batches timed."""
    original = _pipeline.open_plan_rows

    @functools.wraps(original)
    async def opened(plan: Any, state: Any) -> Any:
        record = _current.get()
        t0 = time.perf_counter()
        try:
            rows = await original(plan, state)
        finally:
            if record is not None:
                record.add("execute.open", (time.perf_counter() - t0) * 1000)
        if record is not None:
            record.routes.append(f"{plan.route.name.lower()}:{plan.source_id or '-'}")
            rows.batches = _timed_batches(rows.batches)
        return rows

    _pipeline.open_plan_rows = opened


#: (owner, attribute, phase). Phases nest: a parent's time includes its children's.
_MARKS: tuple[tuple[Any, str, str], ...] = (
    (http_graphql, "observe", "observe"),
    (http_graphql.Observed, "keep", "adapter.keep"),
    (endpoint, "_graphql_post_request", "request.body"),
    (endpoint, "graphql_endpoint", "handler"),
    (endpoint, "role_surface", "role_surface"),
    (endpoint, "_resolve_apq", "apq"),
    (graphql_plan.PlanRequest, "cached", "plan.lookup"),
    (graphql_plan.PlanRequest, "document", "parse"),
    (graphql_plan.PlanRequest, "compiled", "plan.compiled"),
    (endpoint, "compile_query", "compile"),
    (_pipeline, "resolve_trace_scope", "trace_scope"),
    (endpoint, "_handle_query", "handle_query"),
    (endpoint, "_streamed_answer", "streamed_answer"),
    (_pipeline, "govern_graphql_stream", "govern"),
    (_pipeline, "_govern_and_route_compiled", "govern.and_route"),
    (_pipeline, "engine_statement", "sql.engine_statement"),
    (_pipeline, "route_held", "route"),
    (_pipeline, "graphql_part_keep", "cache.keep_key"),
    (parts, "answer_parts", "cache.parts_store"),
    (parts.PartsStore, "kept", "cache.lookup"),
    (parts.PartsStore, "land", "answer.land"),
    (parts.Landing, "finish", "answer.finish"),
    (json_encoders, "_encoded", "encode"),
    (_pipeline, "finalize_audit", "audit.finalize"),
    (audit_graphql, "audit_graphql_request", "audit.request"),
)


class _NotKept(logging.Handler):
    """The reason ``Observed.keep`` gives for not keeping a read, on the request's record."""

    def emit(self, record: logging.LogRecord) -> None:
        current = _current.get()
        message = record.getMessage()
        if current is not None and "not kept" in message:
            current.not_kept.append(message)


def _install() -> None:
    for owner, attr, name in _MARKS:
        _patch(owner, attr, name)
    _patch_open_plan_rows()
    adapter_log = logging.getLogger("provisa.api.http_graphql")
    adapter_log.setLevel(logging.DEBUG)
    adapter_log.addHandler(_NotKept(logging.DEBUG))


class TimedApp:
    """The application, each HTTP request recorded. ``app`` is the application itself, which the
    compiled listener's start looks for under this wrapper (``http_listener._startup``)."""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: dict, receive: Callable, send: Callable) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        if scope["path"] == PHASES_PATH:
            await self._phases(send)
            return
        record = _Record(scope["method"], scope["path"])
        token = _current.set(record)

        async def timed_send(message: dict) -> None:
            await send(message)
            now = (time.perf_counter() - record.started) * 1000
            if message["type"] == "http.response.start":
                record.response_start_ms = now
            elif message["type"] == "http.response.body" and not message.get("more_body"):
                record.body_end_ms = now

        try:
            await self.app(scope, receive, timed_send)
        finally:
            _current.reset(token)
            total = (time.perf_counter() - record.started) * 1000
            with _done_lock:
                _done.append(record.as_dict(total))

    async def _phases(self, send: Callable) -> None:
        with _done_lock:
            records = list(_done)
            _done.clear()
        body = json.dumps({"records": records, "served": http_graphql.served()}).encode()
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [(b"content-type", b"application/json")],
            }
        )
        await send({"type": "http.response.body", "body": body})


_install()
app = TimedApp(main.app)
