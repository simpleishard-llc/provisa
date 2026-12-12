# TEMPORARY diagnostic (REQ-2403), removed before the job ends: main:app, each request after ready
# sampled: wall and CPU time, GC pauses, imports and every busy thread's stack.
import gc
import sys
import threading
import time
import traceback

from main import app  # noqa: F401
from provisa.core import request_thread as rt

_real = rt._serve
_t0: list[float] = []


def _say(text: str) -> None:
    print(f"DIAG {time.time():.4f} {text}", file=sys.stderr, flush=True)


def _gc(phase: str, info: dict) -> None:
    if phase == "start":
        _t0.append(time.perf_counter())
    elif _t0:
        ms = (time.perf_counter() - _t0.pop()) * 1000
        if ms > 1:
            _say(f"server gc gen{info['generation']} {ms:.1f} ms")


gc.callbacks.append(_gc)


def _stacks(me: set[int]) -> list[str]:
    names = {t.ident: t.name for t in threading.enumerate()}
    out = []
    for ident, frame in sys._current_frames().items():
        if ident in me:
            continue
        stack = traceback.extract_stack(frame)
        if stack[-1].name in ("wait", "get", "select", "_worker", "poll", "accept", "run_forever"):
            continue
        tail = " < ".join(
            f"{f.filename.rsplit('/', 2)[-2]}/{f.filename.rsplit('/', 1)[-1]}:{f.lineno}:{f.name}"
            for f in reversed(stack[-7:])
        )
        out.append(f"[{names.get(ident)}] {tail}")
    return out


def _serve(make_coro, ctx):
    from provisa.api.app import state

    if not state.is_warm:
        return _real(make_coro, ctx)
    stop = threading.Event()
    samples: list[tuple[float, list[str]]] = []

    def _sample() -> None:
        me = {threading.get_ident()}
        while not stop.is_set():
            samples.append((time.perf_counter(), _stacks(me)))
            time.sleep(0.001)

    sampler = threading.Thread(target=_sample, daemon=True)
    before = set(sys.modules)
    sampler.start()
    began, wall, cpu, whole = (
        time.time(),
        time.perf_counter(),
        time.thread_time(),
        time.process_time(),
    )
    try:
        return _real(make_coro, ctx)
    finally:
        ended = time.perf_counter()
        line = (
            f"request began {began:.4f} wall {(ended - wall) * 1000:.1f} ms thread cpu "
            f"{(time.thread_time() - cpu) * 1000:.1f} ms process cpu "
            f"{(time.process_time() - whole) * 1000:.1f} ms imports {sorted(set(sys.modules) - before)}"
        )
        stop.set()
        sampler.join()
        _say(line)
        if ended - wall > 0.004:
            for at, stacks in samples:
                _say(f"  +{(at - wall) * 1000:.1f} ms " + " || ".join(stacks))


rt._serve = _serve
