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

_IDLE = {"wait", "select", "poll", "get", "_worker", "accept", "sleep", "_recv", "acquire"}


def _sample() -> None:
    me = threading.get_ident()
    while True:
        names = {t.ident: t.name for t in threading.enumerate()}
        now = time.time()
        for ident, frame in sys._current_frames().items():
            if ident == me or frame.f_code.co_name in _IDLE:
                continue
            stack = []
            f = frame
            while f is not None:
                stack.append(
                    f"{f.f_code.co_filename.split('/provisa/')[-1][-60:]}:{f.f_code.co_name}"
                )
                f = f.f_back
            ours = [s for s in stack if "site-packages" not in s and "lib/python" not in s]
            _OUT.write(
                json.dumps(["s", now, names.get(ident, "?"), stack[0], ours[:5], ours[-5:]]) + "\n"
            )
        time.sleep(0.004)


if os.environ["DIAG_SAMPLE"] == "1":
    threading.Thread(target=_sample, name="diag-sampler", daemon=True).start()
