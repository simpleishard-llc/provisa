# Copyright (c) 2026 Kenneth Stott
# Canary: cb33cdd9-e261-4068-b081-f4faf5220073
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""``tests.kept_reads_main:app`` with a route that says what the process keeps between requests: each
store of answers, plans and translations with its limit, every function cache with its own, and
every other container that grew since it was last asked (tests/integration/test_served_query_memory.py)."""

# Requirements: REQ-2149

from __future__ import annotations

import asyncio
import collections
import contextlib
import ctypes
import functools
import gc
import os
import sys
import threading
import time
import tracemalloc
import weakref
from pathlib import Path
from typing import Any

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

#: The limit every store of answers, plans and translations has here, a library's function caches
#: too, where its own is more: each fills within a few hundred requests, so what grows past it is
#: seen in minutes. That each store holds to a limit does not depend on which it is.
LIMIT = 256
_lru_cache = functools.lru_cache
#: Every function cache made since. The collector does not tell of them: a server freezes what its
#: start made (gc.freeze).
_made: weakref.WeakSet[Any] = weakref.WeakSet()


def _limited(maxsize: Any = 128, typed: bool = False) -> Any:
    made = _lru_cache(min(maxsize, LIMIT) if type(maxsize) is int else maxsize, typed)
    if callable(maxsize):  # the decorator with no arguments: what it made is the cache
        _made.add(made)
        return made

    def kept(function: Any) -> Any:
        cache = made(function)
        _made.add(cache)
        return cache

    return kept


functools.lru_cache = _limited  # type: ignore[assignment]  # before the modules that use it

from provisa.api import http_graphql, kept_reads  # noqa: E402
from provisa.audit import writer  # noqa: E402
from provisa.compiler import compiled_query_cache, prepared, walk_checks  # noqa: E402
from provisa.core.database import bounded_connection  # noqa: E402
from provisa.observability import redaction_otel  # noqa: E402
from provisa.pgwire import _pipeline, client_statement  # noqa: E402
from provisa.security import redaction  # noqa: E402

for _module, _limit in (
    (http_graphql, "_ENTRIES"),
    (compiled_query_cache, "_MAX_ENTRIES"),
    (prepared, "_MAX_ENTRIES"),
    (walk_checks, "_KEPT"),
    (client_statement, "_KEPT_MAX"),
    (redaction, "STATEMENT_MEMO_SIZE"),
    (redaction_otel, "CLEAN_MEMO_SIZE"),
):
    assert getattr(_module, _limit) > LIMIT
    setattr(_module, _limit, LIMIT)

from tests import kept_reads_main  # noqa: E402


def _counted(self: Any, _count: int, attributes: dict[str, Any]) -> None:
    self._own.last = attributes


# That app's own list of every query it counted would be the growth this reads.
kept_reads_main._Counted.add = _counted  # type: ignore[method-assign]


class _Mallinfo2(ctypes.Structure):
    """glibc's ``struct mallinfo2``."""

    _fields_ = [
        (name, ctypes.c_size_t)
        for name in (
            "arena ordblks smblks hblks hblkhd usmblks fsmblks uordblks fordblks keepcost".split()
        )
    ]


_libc = ctypes.CDLL(None)
_mallinfo2 = _libc.mallinfo2
_mallinfo2.restype = _Mallinfo2

#: A container of fewer entries is not looked at.
_SMALL = 64
#: How many containers that grew are traced to what holds them.
_TRACED = 12
_KINDS = (dict, set, list, collections.deque, collections.OrderedDict)
#: Each container's length when last asked, by its id.
_lengths: dict[int, int] = {}


def _stores() -> dict[str, tuple[int, int | None]]:
    """The entries and the limit of each store of the served path that has one of its own."""
    from provisa.api.app import state

    serving = http_graphql._serving
    assert serving is not None
    plans = compiled_query_cache._MAX_ENTRIES
    found: dict[str, tuple[int, int | None]] = {
        "metric front end": (len(prepared._cache), prepared._MAX_ENTRIES),
        "redacted statements": (
            len(redaction._statement_memo.kept),
            redaction.STATEMENT_MEMO_SIZE,
        ),
        "redacted span values": (len(redaction_otel._clean.kept), redaction_otel.CLEAN_MEMO_SIZE),
        "requests not kept": (len(serving._refused), http_graphql._ENTRIES),
        "access log lines waiting": (len(serving._unlogged), None),
        "spans waiting": (len(serving._untraced), None),
        "issued stamps": (len(_pipeline._ISSUED_SET), _pipeline._ISSUED_STAMPS.maxlen),
    }
    for org_id, org in serving._orgs.items():
        # Its plans, and apart from them its answers from the response cache.
        found[f"Rust repeats {org_id}"] = (len(org), 2 * http_graphql._ENTRIES)
    for runtime in state.org_registry.every_runtime():
        at = f"{runtime.org_id}/{runtime.env}"
        found[f"governed plans {at}"] = (len(runtime.compiled_query_cache.plans), plans)
        found[f"compiled outcomes {at}"] = (len(runtime.compiled_query_cache._entries), plans)
        found[f"routes {at}"] = (len(runtime.routing_cache._entries), plans)
        found[f"roles governed {at}"] = (len(runtime.surfaces), len(runtime.roles))
    for name, cache in _per_text().items():
        found[f"per text {name}"] = (len(cache), client_statement._KEPT_MAX)
    return found


def _per_text() -> dict[str, dict[str, Any]]:
    """What each ``client_statement.kept_per_text`` keeps, by the function it keeps it of."""
    found = {}
    for module in [m for n, m in sys.modules.items() if n.startswith("provisa.pgwire.")]:
        for read in list(vars(module).values()):
            code = getattr(read, "__code__", None)
            if code is not None and code.co_qualname == "kept_per_text.<locals>.answer":
                cells = dict(zip(code.co_freevars, read.__closure__, strict=True))
                found[f"{read.__module__}.{read.__qualname__}"] = cells["kept"].cell_contents
    return found


def _function_caches() -> dict[str, tuple[int, int | None]]:
    """The entries and the limit of each ``functools`` cache that holds any, a library's too."""
    found: dict[str, tuple[int, int | None]] = {}
    for cache in list(_made):
        info = cache.cache_info()
        if info.currsize:
            name = f"{cache.__module__}.{cache.__qualname__}"
            held = found.get(name, (0, 0))[0]
            found[name] = (max(held, info.currsize), info.maxsize)
    return found


def _grown() -> list[dict[str, Any]]:
    """The containers that gained entries since this was last asked, most first, with what holds
    each."""
    from provisa.api.leak_probe import _all_holders

    held = [o for o in gc.get_objects() if type(o) in _KINDS and len(o) >= _SMALL]
    was = dict(_lengths)
    _lengths.clear()
    _lengths.update((id(o), len(o)) for o in held)
    gained = sorted(
        ((len(o) - was.get(id(o), 0), o) for o in held if len(o) > was.get(id(o), 0)),
        key=lambda each: -each[0],
    )[:_TRACED]
    if not was:
        return []
    targets = [o for _, o in gained]
    told = _all_holders(targets, (held, gained), threading.Event())
    return [
        {"gained": n, "entries": len(o), "kind": type(o).__name__, "held_by": by[:6]}
        for (n, o), by in zip(gained, told, strict=True)
    ]


#: The bytes each line of Python held when last asked, by where it is.
_lines: dict[str, int] = {}


def _lines_grown() -> list[tuple[str, int]]:
    """The lines that hold more than when this was last asked, and by how much, most first."""
    held = {
        f"{s.traceback[0].filename}:{s.traceback[0].lineno}": s.size
        for s in tracemalloc.take_snapshot().statistics("lineno")
        if s.traceback[0].filename not in (__file__, tracemalloc.__file__)
    }
    was = dict(_lines)
    _lines.clear()
    _lines.update(held)
    gained = sorted(((n - was.get(at, 0), at) for at, n in held.items()), reverse=True)
    return [(at, n) for n, at in gained[:_TRACED] if n > 0] if was else []


#: The longest a reading waits for what the requests before it left to be written.
_CAUGHT_UP_S = 120.0
#: Within this the adapter hands Python what it owes.
_HANDED_S = 2 * kept_reads.TEND_S
#: More than half of 8 MiB, as the largest audit batch is: libpq doubles a connection's send buffer
#: until what is sent fits, and keeps it at that while the connection is open.
_SENT = "x" * (5 * 2**20)


def _caught_up() -> None:
    """Wait until nothing of the requests answered is still to be written: their audit records,
    access log lines and spans. Those in flight are not what the server keeps."""
    serving = http_graphql._serving
    assert serving is not None
    ends = time.monotonic() + _CAUGHT_UP_S
    empty = 0
    while empty < 2:  # what the adapter still had at the first look is with Python at the second
        time.sleep(_HANDED_S)
        waiting = len(serving._unlogged) + len(serving._untraced)
        empty = 0 if waiting else empty + 1
        assert time.monotonic() < ends, f"{waiting} access log lines and spans still to be written"
    assert writer.flush_audit(ends - time.monotonic()), writer.audit_writer_status()


def _fill_send_buffers() -> None:
    """Open every connection an audit batch may be sent on, and have each send as much as the
    largest batch. Each would else take its 8 MiB whenever it first carried one, which is at no
    step in particular. All are held at once: the pool lends the one given back last."""
    for engine in {store.record_db.engine for store in writer.audit_writer()._all()}:
        with contextlib.ExitStack() as held:
            for _ in range(engine.pool.size()):
                conn = held.enter_context(bounded_connection(engine))
                conn.exec_driver_sql("SELECT length(%s::text)", (_SENT,))


def _read(grown: bool, lines: bool) -> dict[str, Any]:
    _caught_up()
    _fill_send_buffers()
    gc.collect()
    traced, _peak = tracemalloc.get_traced_memory()
    native = _mallinfo2()
    # What is free goes back to the system first, so the process's resident memory is what it
    # holds; and it is read before the walks below, which take memory of their own.
    _libc.malloc_trim(0)
    resident = int(Path("/proc/self/statm").read_text().split()[1]) * os.sysconf("SC_PAGE_SIZE")
    return {
        "resident": resident,
        "traced": traced,
        # The tables tracemalloc keeps of what it traces, which double as they fill.
        "tracer": tracemalloc.get_tracemalloc_memory(),
        # What the C allocator has given out and not been given back: Rust's and the libraries'.
        "native": native.uordblks + native.hblkhd,
        "stores": _stores(),
        "caches": _function_caches(),
        "grown": _grown() if grown else [],
        "lines": _lines_grown() if lines else [],
    }


async def _memory(request: Request) -> JSONResponse:
    grown = request.query_params.get("grown") == "true"
    lines = request.query_params.get("lines") == "true"
    return JSONResponse(await asyncio.to_thread(_read, grown, lines))


kept_reads_main._OWN.routes.append(Route("/test/memory", _memory))
app = kept_reads_main.app
