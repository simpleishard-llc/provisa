# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 32c8e124-2f9d-4367-8bb6-7bda924139e3
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""TEMPORARY diagnostic: the deployed app with a thread sampler (removed before the fix lands)."""

import gc
import json
import os
import sys
import threading
import time

from provisa.core import connection_loop as _cl

_OUT = open(os.environ["DIAG_OUT"], "a", buffering=1)
_real = _cl._submit


def _submit(coro, name, ctx):
    asked = time.time()

    async def timed():
        began = time.time()
        try:
            return await coro
        finally:
            _OUT.write(json.dumps(["bg", name, asked, began, time.time()]) + "\n")

    return _real(timed(), name, ctx)


_cl._submit = _submit

_gc = [0.0]


def _on_gc(phase, info):
    if phase == "start":
        _gc[0] = time.time()
    elif time.time() - _gc[0] > 0.01:
        _OUT.write(json.dumps(["gc", info["generation"], _gc[0], time.time()]) + "\n")


gc.callbacks.append(_on_gc)

from main import app  # noqa: E402,F401

from provisa.api import model_reload as _mr  # noqa: E402
from provisa.api.admin import db_queries as _dq  # noqa: E402
from provisa.core import registry_generation as _rg  # noqa: E402


def _caller() -> list:
    out, f = [], sys._getframe(2)
    while f is not None and len(out) < 9:
        out.append(f"{f.f_code.co_filename.split('/')[-1]}:{f.f_code.co_name}")
        f = f.f_back
    return out


_advance = _rg.advance


def _advanced() -> None:
    _OUT.write(json.dumps(["ev", "advance", time.time(), 0, _caller()]) + "\n")
    _advance()


_rg.advance = _advanced


def _span(module, name) -> None:
    real = getattr(module, name)

    async def timed(*args, **kwargs):
        began, who = time.time(), _caller()
        try:
            return await real(*args, **kwargs)
        finally:
            _OUT.write(json.dumps(["ev", name, began, time.time() - began, who]) + "\n")

    setattr(module, name, timed)


_span(_dq, "fetch_tables")
_span(_mr, "reload_model")

import asyncio  # noqa: E402

from provisa.api.app import state as _state  # noqa: E402
from provisa.core.repositories import table as _tr  # noqa: E402

if os.environ["DIAG_ARM"] == "nofix":
    _rg.NOT_CARRIED.clear()
if os.environ["DIAG_ARM"] != "natural":
    _record = _tr.record_first_listed

    async def _after_ready(conn, listed):
        while not _state.is_warm:
            await asyncio.sleep(0.01)
        await _record(conn, listed)

    _tr.record_first_listed = _after_ready

_seen = set(sys.modules)


def _imports() -> None:
    while not _state.is_warm:
        time.sleep(0.01)
    seen = set(sys.modules)
    while True:
        now = set(sys.modules)
        if now - seen:
            _OUT.write(json.dumps(["ev", "imported", time.time(), 0, sorted(now - seen)]) + "\n")
        seen = now
        time.sleep(0.02)


threading.Thread(target=_imports, name="diag-imports", daemon=True).start()

_IDLE = {"wait", "select", "poll", "get", "_worker", "accept", "sleep", "_recv", "acquire"}
_IDLE |= {
    "_work",
    "_main",
    "_cancel",
    "_tend",
    "run",
    "_expire_when_told",
    "_sweep",
    "_take",
    "_serve",
}


def _sample() -> None:
    me = threading.get_ident()
    while True:
        names = {t.ident: t.name for t in threading.enumerate()}
        now, cpu = time.time(), time.process_time()
        active = []
        for ident, frame in sys._current_frames().items():
            name = names.get(ident, "?")
            leaf = frame.f_code.co_name
            if ident == me or (
                leaf == "_main" if name.startswith("provisa-request") else leaf in _IDLE
            ):
                continue
            stack = []
            f = frame
            while f is not None:
                stack.append(
                    f"{f.f_code.co_filename.split('/')[-1]}:{f.f_code.co_name}:{f.f_lineno}"
                )
                f = f.f_back
            active.append([name, stack[:14]])
        _OUT.write(json.dumps(["s", now, cpu, active]) + "\n")
        time.sleep(0.004)


threading.Thread(target=_sample, name="diag-sampler", daemon=True).start()
