# TEMPORARY diagnostic (REQ-2403), removed before the job ends: main:app, each data request's
# arrival, hand-off and answer, the wall and CPU time of each stage, and its GC pauses. With
# WARMUP_DIAG_PROFILE the request thread and the off-loop thread also run under cProfile.
import cProfile
import functools
import gc
import inspect
import io
import os
import pstats
import sys
import threading
import time

from main import app as _app
from provisa.api.data import endpoint
from provisa.core import request_thread as rt
from provisa.pgwire import _pipeline

_PROFILE = bool(os.environ.get("WARMUP_DIAG_PROFILE"))
_real = rt._serve
_zero = [0.0]
_notes: list[tuple[float, str]] = []
_t0: list[float] = []


def _note(text: str) -> None:
    _notes.append(((time.perf_counter() - _zero[0]) * 1000, text))


def _gc(phase: str, info: dict) -> None:
    if phase == "start":
        _t0.append(time.perf_counter())
    elif _t0:
        ms = (time.perf_counter() - _t0.pop()) * 1000
        _note(f"gc gen{info['generation']} {ms:.2f} ms on {threading.current_thread().name}")


gc.callbacks.append(_gc)


def _staged(module, name: str) -> None:
    fn = getattr(module, name)

    if inspect.iscoroutinefunction(fn):

        @functools.wraps(fn)
        async def _timed(*args, **kwargs):
            cpu = time.thread_time()
            _note(f"> {name}")
            try:
                return await fn(*args, **kwargs)
            finally:
                _note(f"< {name} cpu {(time.thread_time() - cpu) * 1000:.1f}")
    else:

        @functools.wraps(fn)
        def _timed(*args, **kwargs):
            cpu = time.thread_time()
            _note(f"> {name}")
            try:
                return fn(*args, **kwargs)
            finally:
                _note(f"< {name} cpu {(time.thread_time() - cpu) * 1000:.1f}")

    setattr(module, name, _timed)


for _name in (
    "_govern_and_route_compiled_planned",
    "_govern_compiled",
    "_route_compiled",
    "_optimize_and_route_cached",
    "_execute_plan_in_org",
    "_run_plan_terminal",
    "_off_loop",
    "_kept_lowering",
    "_bound_statement",
):
    _staged(_pipeline, _name)
for _name in ("_handle_query", "_execute_one_field", "_executed"):
    _staged(endpoint, _name)


def _serve(make_coro, ctx):
    cpu = time.thread_time()
    _note("thread start")
    profile = cProfile.Profile() if _PROFILE and _zero[0] else None
    if profile is not None:
        profile.enable()
    try:
        return _real(make_coro, ctx)
    finally:
        if profile is not None:
            profile.disable()
        _note(f"thread end cpu {(time.thread_time() - cpu) * 1000:.1f}")
        if profile is not None:
            out = io.StringIO()
            pstats.Stats(profile, stream=out).sort_stats("tottime").print_stats(14)
            _note(
                "PROFILE " + " | ".join(line.strip()[:170] for line in out.getvalue().splitlines())
            )


rt._serve = _serve


async def app(scope, receive, send):
    if scope["type"] != "http" or scope["path"] != "/data/graphql":
        await _app(scope, receive, send)
        return
    _notes.clear()
    _zero[0] = time.perf_counter()
    began, whole = time.time(), time.process_time()
    try:
        await _app(scope, receive, send)
    finally:
        took = (time.perf_counter() - _zero[0]) * 1000
        line = (
            f"DIAG arrived {began:.4f} took {took:.1f} ms process cpu "
            f"{(time.process_time() - whole) * 1000:.1f} ms;; "
        )
        print(
            line + " ; ".join(f"{at:.1f} {what}" for at, what in _notes),
            file=sys.stderr,
            flush=True,
        )
