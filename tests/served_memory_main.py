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
import ctypes
import functools
import gc
import sys
import threading
import tracemalloc
from typing import Any

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from tests import kept_reads_main


class _Mallinfo2(ctypes.Structure):
    """glibc's ``struct mallinfo2``."""

    _fields_ = [
        (name, ctypes.c_size_t)
        for name in (
            "arena ordblks smblks hblks hblkhd usmblks fsmblks uordblks fordblks keepcost".split()
        )
    ]


_mallinfo2 = ctypes.CDLL(None).mallinfo2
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
    from provisa.api import http_graphql
    from provisa.api.app import state
    from provisa.compiler import compiled_query_cache, prepared
    from provisa.observability import redaction_otel
    from provisa.pgwire import client_statement
    from provisa.security import redaction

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
    for cache in [o for o in gc.get_objects() if type(o) is functools._lru_cache_wrapper]:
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


def _read(grown: bool) -> dict[str, Any]:
    gc.collect()
    traced, _peak = tracemalloc.get_traced_memory()
    native = _mallinfo2()
    return {
        "traced": traced,
        # What the C allocator has given out and not been given back: Rust's and the libraries'.
        "native": native.uordblks + native.hblkhd,
        "stores": _stores(),
        "caches": _function_caches(),
        "grown": _grown() if grown else [],
    }


async def _memory(request: Request) -> JSONResponse:
    grown = request.query_params.get("grown") == "true"
    return JSONResponse(await asyncio.to_thread(_read, grown))


kept_reads_main._OWN.routes.append(Route("/test/memory", _memory))
app = kept_reads_main.app
