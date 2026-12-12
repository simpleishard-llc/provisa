# TEMPORARY diagnostic (REQ-2403), removed before the job ends: main:app, each data request's
# arrival, thread start, thread end and answer, its CPU and GC pauses, and (from faulthandler's own
# C thread, which takes no GIL) every thread's stack each 6 ms of it.
import faulthandler
import gc
import sys
import time

from main import app as _app
from provisa.core import request_thread as rt

_real = rt._serve
_notes: list[str] = []
_t0: list[float] = []


def _gc(phase: str, info: dict) -> None:
    if phase == "start":
        _t0.append(time.perf_counter())
    elif _t0:
        ms = (time.perf_counter() - _t0.pop()) * 1000
        _notes.append(f"gc gen{info['generation']} {ms:.2f} ms at {time.time():.4f}")


gc.callbacks.append(_gc)


def _serve(make_coro, ctx):
    cpu = time.thread_time()
    _notes.append(f"thread start {time.time():.4f}")
    try:
        return _real(make_coro, ctx)
    finally:
        _notes.append(
            f"thread end {time.time():.4f} cpu {(time.thread_time() - cpu) * 1000:.1f} ms"
        )


rt._serve = _serve


async def app(scope, receive, send):
    if scope["type"] != "http" or scope["path"] != "/data/graphql":
        await _app(scope, receive, send)
        return
    _notes.clear()
    began, whole = time.time(), time.process_time()
    faulthandler.dump_traceback_later(0.006, repeat=True, file=sys.stderr)
    try:
        await _app(scope, receive, send)
    finally:
        faulthandler.cancel_dump_traceback_later()
        print(
            f"DIAG arrived {began:.4f} answered {time.time():.4f} process cpu "
            f"{(time.process_time() - whole) * 1000:.1f} ms; " + "; ".join(_notes),
            file=sys.stderr,
            flush=True,
        )
