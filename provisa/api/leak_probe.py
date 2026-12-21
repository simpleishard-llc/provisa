# Copyright (c) 2026 Kenneth Stott
# Canary: a0433b57-85f9-4dec-b2f0-30ef45580ae3
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What a leak test reads of this process from outside it (REQ-2149): ``GET /debug/leak-probe``.

Mounted only when ``PROVISA_LEAK_PROBE=1`` -- the leak test's server sets it, and no deployment
does -- because what it answers is the process's own: its asyncio tasks across every loop, its
threads, how many entries each org-kept map holds (``org_forget.sizes``, the same set an org's
deletion clears) and each process-wide map (``held_sizes``), each connection pool's open and
checked-out connections, and, when the process was started under ``PYTHONTRACEMALLOC``, the memory its
Python allocations hold and the allocation sites that grew since the last call. ``?runtimes=true``
answers the org runtimes the process still holds, the ones it serves no more by what keeps them
(REQ-2006). Resident memory, file descriptors and
sockets the test reads of the process from outside.
"""

from __future__ import annotations

import asyncio
import collections
import gc
import os
import re
import sys
import threading
import time
import tracemalloc
import types
from typing import Any, Literal

#: The flag that mounts the probe.
ENV = "PROVISA_LEAK_PROBE"


def enabled() -> bool:
    return os.environ.get(ENV) == "1"


def _grew(
    last: list[tracemalloc.Snapshot], top: int, hold: bool = False
) -> tuple[int, list[dict[str, Any]]]:
    """What the program's allocations hold now, and the ``top`` allocation sites that grew since
    ``last`` (none on the first call) -- in any module, a library's included: growth a library
    holds for Provisa is Provisa's to find -- with ``last`` replaced by this snapshot unless
    ``hold`` keeps it, so every held reading compares with the last one not held. Both leave
    out tracemalloc's own blocks: the snapshot kept for the next call is as large as the number
    of blocks traced, and counted it read as growth of the program."""
    gc.collect()
    snapshot = tracemalloc.take_snapshot().filter_traces(
        [tracemalloc.Filter(False, tracemalloc.__file__), tracemalloc.Filter(False, "<unknown>")]
    )
    held = sum(stat.size for stat in snapshot.statistics("filename"))
    grew: list[dict[str, Any]] = []
    if last:
        # Growth only, then the top: the largest changes were often shrinks, which left none.
        growing = [stat for stat in snapshot.compare_to(last[0], "lineno") if stat.size_diff > 0]
        grew = [
            {
                "site": str(stat.traceback[0]),
                "size_diff": stat.size_diff,
                "count_diff": stat.count_diff,
            }
            for stat in growing[:top]
        ]
    if not (hold and last):
        last[:] = [snapshot]
    return held, grew


def _thread_names() -> dict[str, int]:
    """Live threads by name, a pool's worker number left off: which pool or server a rise in
    ``threads`` is in."""
    return dict(
        collections.Counter(re.sub(r"(_\d+|-\d+.*)$", "", t.name) for t in threading.enumerate())
    )


def _thread_stacks() -> list[dict[str, Any]]:
    """Every live thread's name and stack, innermost frame last: what a thread that never goes
    idle is waiting on."""
    import sys
    import traceback

    frames = sys._current_frames()  # noqa: SLF001 - the interpreter's own per-thread frames
    return [
        {"name": t.name, "stack": traceback.format_stack(frames[t.ident])}
        for t in threading.enumerate()
        if t.ident in frames
    ]


def _link(holder: Any, held: Any) -> str:
    """``holder`` and what it holds ``held`` under, in a line: a module by its name, a map by the
    key, an object by its type and attribute."""
    if isinstance(holder, types.FrameType):
        return f"frame {holder.f_code.co_filename}:{holder.f_lineno} {holder.f_code.co_name}"
    if isinstance(holder, dict):
        key = next((k for k, v in holder.items() if v is held), None)
        named = f"module {holder['__name__']}" if "__spec__" in holder else f"dict[{len(holder)}]"
        return f"{named}[{str(key)[:80]!r}]"
    name = getattr(holder, "__qualname__", None)
    said = f"{type(holder).__module__}.{type(holder).__qualname__}" + (f" {name}" if name else "")
    under = next((k for k, v in getattr(holder, "__dict__", {}).items() if v is held), None)
    return f"{said}.{under}" if under else said


def holders(target: Any, depth: int = 16, ignore: tuple[Any, ...] = ()) -> list[str]:
    """The shortest chain of objects keeping ``target`` alive, nearest first: up to a module, a
    running frame, or the last one found, then what is held from where the collector does not see.
    ``ignore``: the caller's own containers of it."""
    walked, held_by, rooted = _walk(target, depth, ignore)
    chain, place = [], len(walked) - 1
    while place:
        chain.append(_link(walked[place], walked[held_by[place]]))
        place = held_by[place]
    chain.reverse()
    return chain if rooted else [*chain, *_held_unseen(walked)]


#: How many objects the collector is asked about in one call. It compares every reference of the heap
#: with each object asked about, so past about this many one pass over the heap here is quicker.
_ASKED_AT_ONCE = 100


def _walk(
    target: Any, depth: int, ignore: tuple[Any, ...]
) -> tuple[list[Any], dict[int, int], bool]:
    """What refers to ``target``, nearest first, each with the place of what it holds; and whether
    the last of them is a module or a running frame, where the walk ends. A frame whose function
    has returned is held by something else, a traceback kept with its exception for one, and the
    walk goes on to that: ended there, it told a returned request's frame as the holder."""
    running = _running_frames()
    walked: list[Any] = [target]  # kept alive, so no id below is reused during the walk
    held_by: dict[int, int] = {}
    place = {id(target): 0}
    front: list[Any] = [target]
    for _ in range(depth):
        # Every object, for a wide front: the loop below passes over the ones that hold none of it.
        referrers = gc.get_referrers(*front) if len(front) <= _ASKED_AT_ONCE else gc.get_objects()
        own = {id(walked), id(front), id(referrers), id(place), id(held_by), id(ignore)}
        own.update(map(id, ignore))
        begun = len(walked)
        for holder in referrers:
            if id(holder) in place or id(holder) in own:
                continue
            of = next((place[id(r)] for r in gc.get_referents(holder) if id(r) in place), None)
            if of is None:
                continue
            place[id(holder)] = len(walked)
            held_by[len(walked)] = of
            walked.append(holder)
            if id(holder) in running or (isinstance(holder, dict) and "__spec__" in holder):
                return walked, held_by, True
        front = walked[begun:]
        if not front:
            break
    return walked, held_by, False


def _running_frames() -> set[int]:
    """The ids of the frames some thread is running now, each thread's callers included."""
    running: set[int] = set()
    for frame in sys._current_frames().values():  # noqa: SLF001 - the interpreter's own frames
        while frame is not None:
            running.add(id(frame))
            frame = frame.f_back
    return running


def _held_unseen(walked: list[Any], most: int = 12) -> list[str]:
    """Of ``walked``, nearest first, the objects with more references than the collector can see:
    what a running function's variable or a native library's object holds, which no referrer names."""
    seen = dict.fromkeys(map(id, walked), 0)
    for holder in gc.get_objects():
        for held in gc.get_referents(holder):
            if id(held) in seen:
                seen[id(held)] += 1
    unseen = []
    for place in range(len(walked)):
        # Its own argument is the one reference getrefcount adds; ``walked`` is seen above.
        more = sys.getrefcount(walked[place]) - 1 - seen[id(walked[place])]
        if more > 0 and not isinstance(walked[place], (type, types.ModuleType)):
            unseen.append(f"unseen x{more}: {_told(walked[place])}")
            if len(unseen) == most:
                break
    return unseen


def _told(held: Any) -> str:
    """``held`` in a line: its type, its name where it has one, a map's first keys."""
    name = getattr(held, "__qualname__", None)
    said = f"{type(held).__module__}.{type(held).__qualname__}" + (f" {name}" if name else "")
    return f"{said} {[str(k)[:40] for k in list(held)[:5]]}" if isinstance(held, dict) else said


#: How many of the objects new since they were marked are traced to what holds them.
_TRACED = 24


def _mark(marked: set[int]) -> dict[str, Any]:
    """Remember the objects there are now, in ``marked``, for a later :func:`_grown`."""
    gc.collect()
    marked.clear()
    marked.update(map(id, gc.get_objects()))
    return {"marked": len(marked)}


def _named_type(o: Any) -> str:
    return f"{type(o).__module__}.{type(o).__qualname__}"


def _grown(marked: set[int], of_type: str | None = None) -> dict[str, Any]:
    """The objects there are now and were not when they were ``marked``: how many of each type, and
    what holds an even sample of them, of ``of_type`` only when it is given (``builtins.list``), each
    chain then told whole, nearest first. One at the address of a marked object freed since is not
    told from it, so the counts are a little low. Before any :func:`_mark` nothing is grown:
    counted, every object of the process was, and a sample of the whole heap walked to its holders
    took minutes of a long process (run 49416069028)."""
    if not marked:
        return {"types": {}, "held_by": {}}
    gc.collect()
    every = gc.get_objects()
    new = [o for o in every if id(o) not in marked]
    by_type = collections.Counter(map(_named_type, new))
    traced = new if of_type is None else [o for o in new if _named_type(o) == of_type]
    sample = traced[:: max(1, len(traced) // _TRACED)][:_TRACED]
    ends = collections.Counter(
        " < ".join(chain if of_type else chain[-5:])
        for chain in (holders(o, ignore=(every, new, traced, sample)) for o in sample)
    )
    return {"types": dict(by_type.most_common(12)), "held_by": dict(ends.most_common())}


def _counted(_marked: set[int]) -> dict[str, Any]:
    """How many objects of each type there are now, every type, the most numerous first: two counts
    taken apart say what grew between them, with no walk to the holders, which a long process
    takes minutes over (:func:`_grown`). Only the most numerous 60 left out a type that grew while
    60 others outnumbered it, and read one that rose into them as grown by all it held
    (run 50789986209)."""
    gc.collect()
    by_type = collections.Counter(map(_named_type, gc.get_objects()))
    return {"types": dict(by_type.most_common())}


def _runtimes() -> dict[str, Any]:
    """The org runtimes this process serves, and the ones it keeps though it serves them no more,
    each with the objects that keep it (:func:`holders`); how many governed models it keeps that
    are in force on none of them, and what keeps the oldest; and what a full collection costs,
    which stops every thread: its seconds, and how many objects it walks; and how many builds'
    after-answer passes have not ended, whose work is the model's in force and not yet made."""
    from provisa.api import build_after_answer
    from provisa.api.app import state
    from provisa.api.governed_model import GovernedModel
    from provisa.api.org_runtime import OrgRuntime

    # What the process froze once it was ready (app_startup) is walked too: it may be what holds.
    gc.unfreeze()
    gc.collect()
    began = time.monotonic()
    gc.collect()
    took = time.monotonic() - began
    served = {id(rt) for rt in state.org_registry.every_runtime()}
    every = [o for o in gc.get_objects() if type(o) is OrgRuntime]
    kept = [rt for rt in every if id(rt) not in served]
    in_force = {id(rt.served_model) for rt in every}
    models = [o for o in gc.get_objects() if type(o) is GovernedModel]
    old = sorted((m for m in models if id(m) not in in_force), key=lambda m: m.serial)
    return {
        "served": sorted(f"{rt.org_id}/{rt.env}" for rt in every if id(rt) in served),
        "kept": [
            {"org": f"{rt.org_id}/{rt.env}", "held_by": holders(rt, ignore=(every, kept))}
            for rt in kept
        ],
        "old_models": len(old),
        "oldest_model_held_by": holders(old[0], ignore=(every, kept, models, old)) if old else [],
        "collection_s": took,
        "objects": len(gc.get_objects()),
        "after_answer_passes": build_after_answer.pending(),
    }


def mount(app: Any) -> None:
    """Mount ``/debug/leak-probe`` on ``app`` when :data:`ENV` is set; otherwise nothing."""
    if not enabled():
        return
    from provisa.core.connection_loop import live_loops
    from provisa.core import held_sizes
    from provisa.core.org_forget import sizes
    from provisa.core.sync_pool import pools

    from concurrent.futures import ThreadPoolExecutor

    last: list[tracemalloc.Snapshot] = []
    marked: set[int] = set()
    # One thread of the probe's own, there from its first call on: work handed to the loop's
    # default executor started threads of its own, read as the process's growth.
    worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="leak-probe")

    @app.get("/debug/leak-probe")
    async def leak_probe(  # pyright: ignore[reportUnusedFunction]
        top: int = 15,
        stacks: bool = False,
        hold: bool = False,
        runtimes: bool = False,
        objects: Literal["mark", "grown", "count"] | None = None,
        of_type: str | None = None,
    ) -> dict[str, Any]:
        if stacks:
            # What each thread is doing, without a snapshot: the next growth reading still
            # compares against the last one.
            return {"stacks": _thread_stacks()}
        if objects is not None:
            if objects == "grown":
                return await asyncio.get_running_loop().run_in_executor(
                    worker, _grown, marked, of_type
                )
            read = _mark if objects == "mark" else _counted
            return await asyncio.get_running_loop().run_in_executor(worker, read, marked)
        if runtimes:
            return await asyncio.get_running_loop().run_in_executor(worker, _runtimes)
        # Garbage first: cyclic garbage awaiting its collection is not held, and counted as if it
        # were it looked like growth (a SPARQL request's vocabulary is freed only by a full pass).
        # The snapshot walks every traced block: off the loop, which goes on serving.
        running = asyncio.get_running_loop()
        if tracemalloc.is_tracing():
            held, grew = await running.run_in_executor(worker, _grew, last, top, hold)
        else:
            await running.run_in_executor(worker, gc.collect)
            held, grew = 0, []
        loops = [loop for loop in live_loops() if not loop.is_closed()]
        return {
            "tasks": sum(len(asyncio.all_tasks(loop)) for loop in loops),
            "loops": len(loops),
            "threads": threading.active_count(),
            "thread_names": _thread_names(),
            "org_maps": sizes(),
            "maps": held_sizes.sizes(),
            "pools": pools(),
            "tracing": tracemalloc.is_tracing(),
            # What Python allocations hold now: beside the process's resident memory, it says
            # whether growth is Python's (and so named in ``grew``) or a native library's.
            "traced_bytes": held,
            "grew": grew,
        }
