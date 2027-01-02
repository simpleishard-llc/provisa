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
import functools
import gc
import operator
import os
import re
import sys
import threading
import time
import tracemalloc
import types
from array import array
from collections.abc import Callable, Iterable, Iterator
from concurrent.futures import Executor, ThreadPoolExecutor
from typing import Any, Literal

from fastapi import HTTPException, Request

#: The flag that mounts the probe.
ENV = "PROVISA_LEAK_PROBE"


def enabled() -> bool:
    return os.environ.get(ENV) == "1"


#: What the program's allocations hold by site: its file and line -> bytes and blocks.
_Sites = dict[tuple[str, int], tuple[int, int]]

#: Whose blocks are the reading's, not the program's: the tracer's, and what is kept here of a
#: reading for the next.
_READERS = frozenset({tracemalloc.__file__, "<unknown>", __file__})


def _sites() -> _Sites:
    """What each site's allocations hold now, the reading's own blocks left out: counted, they
    read as growth of the program. One pass over the blocks: a filter's own passes, and the
    grouping again of the reading before, made a reading of a whole server 88 s, and the leak
    loop's 32 readings outlasted its hour (run 51655053875)."""
    found: _Sites = {}
    for stat in tracemalloc.take_snapshot().statistics("lineno"):
        site = stat.traceback[0]
        if site.filename not in _READERS:
            found[site.filename, site.lineno] = (stat.size, stat.count)
    return found


def _grew(last: list[_Sites], top: int, hold: bool = False) -> tuple[int, list[dict[str, Any]]]:
    """What the program's allocations hold now, and the ``top`` allocation sites that grew since
    ``last`` (none on the first call) -- in any module, a library's included: growth a library
    holds for Provisa is Provisa's to find -- with ``last`` replaced by this reading unless
    ``hold`` keeps it, so every held reading compares with the last one not held."""
    gc.collect()
    now = _sites()
    held = sum(size for size, _count in now.values())
    grew: list[dict[str, Any]] = []
    if last:
        # Growth only, then the top: the largest changes were often shrinks, which left none.
        growing = []
        for site, (size, count) in now.items():
            was_size, was_count = last[0].get(site, (0, 0))
            if size > was_size:
                growing.append((size - was_size, count - was_count, site))
        growing.sort(reverse=True)
        grew = [
            {"site": f"{filename}:{line}", "size_diff": size, "count_diff": count}
            for size, count, (filename, line) in growing[:top]
        ]
    if not (hold and last):
        last[:] = [now]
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


def holders(target: Any, ignore: tuple[Any, ...] = ()) -> list[str]:
    """The shortest chain of objects keeping ``target`` alive, nearest first, up to a module; when
    none leads to one, the chain to what is held from where the collector does not see, and those
    holders. ``ignore``: the caller's own containers of it."""
    return _all_holders([target], ignore, threading.Event())[0]


def _all_holders(
    targets: list[Any], ignore: tuple[Any, ...], gone: threading.Event
) -> list[list[str]]:
    """The :func:`holders` of each of ``targets``, in two passes over the heap however many they
    are and however far their holders. Walked up from each on its own, a pass a level, the
    runtimes earlier tests had left took a probe past five minutes (run 51633745189)."""
    if not targets:
        return []
    mine = {id(targets), *map(id, ignore)}
    reached, held_by, passed, places = _down_from_modules(targets, mine, gone)
    missed = [target for target in targets if id(target) not in places]
    passed -= mine
    unseen = iter(_up_to_unseen(missed, passed, mine | {id(missed)}, gone) if missed else ())
    told = []
    for target in targets:
        place = places.get(id(target))
        if place is None:
            told.append(next(unseen))
            continue
        chain = []
        while (holder := held_by[place]) >= 0:
            chain.append(_link(reached[holder], reached[place]))
            place = holder
        told.append(chain)
    return told


class _ClientGone(Exception):
    """The probe's client has left: nobody is there to answer."""


#: After how many objects a walk looks whether its client is still there.
_LOOKS_EVERY = 10_000


def _looked(objects: Iterable[Any], gone: threading.Event) -> Iterator[tuple[int, Any]]:
    """``objects`` with their places, ending in :class:`_ClientGone` once ``gone`` is set."""
    for place, each in enumerate(objects):
        if place % _LOOKS_EVERY == 0 and gone.is_set():
            raise _ClientGone
        yield place, each


def _referents(holder: Any) -> list[Any]:
    """What ``holder`` refers to. Of the ``_asyncio`` module, its names only: before Python 3.12.6
    the collector's answer for it lists the future iterators the module has freed and keeps for
    reuse. Listing them frees them a second time, which ties that list into a ring, and the next
    listing, or the next collection, never ends: a process took 62 GB in 75 s in that one call
    (CPython gh-122695)."""
    if holder is sys.modules.get("_asyncio"):
        return [holder.__dict__]
    return gc.get_referents(holder)


def _down_from_modules(
    targets: list[Any], mine: set[int], gone: threading.Event
) -> tuple[list[Any], array[int], set[int], dict[int, int]]:
    """What the modules hold, nearest first, until every one of ``targets`` is reached: the objects,
    the place of each one's holder (-1 for a module), the ids passed, and the targets' places.
    A frame whose function has returned is held by something else, a traceback kept with its
    exception for one, and is told with what that is. A running one shows the collector none of
    its variables: what only they hold is not reached."""
    wanted = set(map(id, targets))
    # Kept alive, so no id below is reused during the walk.
    reached = [
        o for o in gc.get_objects() if type(o) is dict and "__spec__" in o and id(o) not in wanted
    ]
    held_by = array("q", [-1]) * len(reached)
    passed = mine.union(map(id, reached))
    places: dict[int, int] = {}
    for place, holder in _looked(reached, gone):  # goes on over what is appended below
        for held in _referents(holder):
            if id(held) in passed or not (gc.is_tracked(held) or id(held) in wanted):
                continue
            passed.add(id(held))
            if id(held) in wanted:
                places[id(held)] = len(reached)
            reached.append(held)
            held_by.append(place)
        if len(places) == len(wanted):
            break
    return reached, held_by, passed, places


#: How many holders the collector does not see are told of one object.
_UNSEEN_TOLD = 12


def _up_to_unseen(
    missed: list[Any], reached: set[int], mine: set[int], gone: threading.Event
) -> list[list[str]]:
    """Of each of ``missed``, which no module holds: the chain up to the farthest told of its
    holders with more references than the collector can see, then those holders, nearest first.
    A running function's variable or a native library's object holds them, which no referrer
    names. One pass over the objects not ``reached`` finds what refers to each, and one walk goes
    up from all of ``missed`` together: a bit for each says whose holder an object is."""
    objects = gc.get_objects()
    # A tuple of plain values is listed no more after a collection, and still held.
    objects.extend(target for target in missed if not gc.is_tracked(target))
    referrers: dict[int, list[int]] = {id(o): [] for o in objects if id(o) not in reached}
    wanted = set(map(id, missed))
    starts: dict[int, int] = {}
    held = None
    for place, holder in _looked(objects, gone):
        if id(holder) in reached:
            continue
        if id(holder) in wanted:
            starts[id(holder)] = place
        for held in _referents(holder):
            if (known := referrers.get(id(held))) is not None:
                known.append(place)
    held = holder = None  # neither is a reference to count below

    unseen: list[list[str]] = [[] for _ in missed]
    ends: dict[int, int] = {}  # where each one's chain ends
    arrived: dict[int, int] = {}  # whose holder each place is
    below: dict[int, list[tuple[int, int]]] = {}  # for whom a place was arrived at, from which
    front: dict[int, int] = {}
    for one, target in enumerate(missed):
        front[starts[id(target)]] = 1 << one
    arrived.update(front)
    target = None
    open_yet = (1 << len(missed)) - 1
    while front:
        above: dict[int, int] = {}
        for _, (place, whose) in _looked(front.items(), gone):
            # Seen are its referrers; the call's argument and ``objects`` are the other two.
            more = sys.getrefcount(objects[place]) - 2 - len(referrers[id(objects[place])])
            if more > 0 and not isinstance(objects[place], (type, types.ModuleType)):
                line = f"unseen x{more}: {_told(objects[place])}"
                for one in _bits(whose & open_yet):
                    unseen[one].append(line)
                    ends[one] = place
                    if len(unseen[one]) == _UNSEEN_TOLD:
                        open_yet &= ~(1 << one)
            for up in referrers[id(objects[place])]:
                new = whose & open_yet & ~arrived.get(up, 0)
                if new and id(objects[up]) not in mine:
                    arrived[up] = arrived.get(up, 0) | new
                    above[up] = above.get(up, 0) | new
                    below.setdefault(up, []).append((new, place))
        # One none of whose holders was told ends at the last there is.
        gone_on = functools.reduce(operator.or_, above.values(), 0)
        for one in _bits(open_yet & functools.reduce(operator.or_, front.values()) & ~gone_on):
            ends.setdefault(one, next(p for p, whose in front.items() if whose >> one & 1))
        front = above

    told = []
    for one in range(len(missed)):
        chain, place = [], ends[one]
        while place != starts[id(missed[one])]:
            under = next(p for whose, p in below[place] if whose >> one & 1)
            chain.append(_link(objects[place], objects[under]))
            place = under
        told.append([*reversed(chain), *unseen[one]])
    return told


def _bits(number: int) -> Iterator[int]:
    """The places of the bits set in ``number``."""
    while number:
        yield (number & -number).bit_length() - 1
        number &= number - 1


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


def _grown(marked: set[int], of_type: str | None, gone: threading.Event) -> dict[str, Any]:
    """The objects there are now and were not when they were ``marked``: how many of each type, and
    what holds an even sample of them, of ``of_type`` only when it is given (``builtins.list``), each
    chain then told whole, nearest first. One at the address of a marked object freed since is not
    told from it, so the counts are a little low. Before any :func:`_mark` nothing is grown:
    counted, every object of the process was, and a sample of the whole heap walked to its holders
    took minutes of a long process (run 49416069028)."""
    if not marked:
        return {"types": {}, "held_by": {}}
    gc.collect()
    new = [o for o in gc.get_objects() if id(o) not in marked]
    by_type = collections.Counter(map(_named_type, new))
    traced = new if of_type is None else [o for o in new if _named_type(o) == of_type]
    sample = traced[:: max(1, len(traced) // _TRACED)][:_TRACED]
    ends = collections.Counter(
        " < ".join(chain if of_type else chain[-5:])
        for chain in _all_holders(sample, (new, traced), gone)
    )
    return {"types": dict(by_type.most_common(12)), "held_by": dict(ends.most_common())}


def _counted() -> dict[str, Any]:
    """How many objects of each type there are now, every type: two counts taken apart say what
    grew between them, with no walk to the holders (:func:`_grown`). Only the most numerous left out a type that grew, and read one that entered
    them as grown by all it holds (run 50792426391)."""
    gc.collect()
    by_type = collections.Counter(map(_named_type, gc.get_objects()))
    return {"types": dict(by_type.most_common())}


def _runtimes(gone: threading.Event) -> dict[str, Any]:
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
    objects = len(gc.get_objects())  # before the walk, whose own are not the process's
    traced = [*kept, *old[:1]]
    held_by = _all_holders(traced, (every, kept, models, old), gone)
    return {
        "served": sorted(f"{rt.org_id}/{rt.env}" for rt in every if id(rt) in served),
        "kept": [
            {"org": f"{rt.org_id}/{rt.env}", "held_by": by}
            for rt, by in zip(kept, held_by, strict=False)  # the oldest model's follow
        ],
        "old_models": len(old),
        "oldest_model_held_by": held_by[-1] if old else [],
        "collection_s": took,
        "objects": objects,
        "after_answer_passes": build_after_answer.pending(),
    }


async def _asked(request: Request, worker: Executor, read: Callable[[threading.Event], Any]) -> Any:
    """What ``read`` answers on the ``worker``, which it is told to leave once the client has gone:
    a probe nobody waited for any more went on walking the heap, and the next ones behind it."""
    gone = threading.Event()

    def _read() -> Any:
        try:
            if gone.is_set():  # while it waited for the worker
                raise _ClientGone
            return read(gone)
        except _ClientGone:  # ended here: kept, its traceback would hold what the walk had
            return None

    await request.body()  # what is received after it is that the client has gone
    left = asyncio.ensure_future(request.receive())
    answer = asyncio.get_running_loop().run_in_executor(worker, _read)
    try:
        await asyncio.wait((answer, left), return_when=asyncio.FIRST_COMPLETED)
        if not answer.done():
            raise HTTPException(499, "the client left before the probe had answered")
        return answer.result()
    finally:
        gone.set()
        left.cancel()
        await asyncio.wait((left,))  # ended before the process's tasks are counted


#: How long a reading waits for the background work under way to end.
_SETTLE_S = 5.0


def mount(app: Any) -> None:
    """Mount ``/debug/leak-probe`` on ``app`` when :data:`ENV` is set; otherwise nothing."""
    if not enabled():
        return
    from provisa.core.connection_loop import live_loops, release_idle
    from provisa.core import held_sizes
    from provisa.core.org_forget import sizes
    from provisa.core.sync_pool import pools

    last: list[_Sites] = []
    marked: set[int] = set()
    # One thread of the probe's own, there from its first call on: work handed to the loop's
    # default executor started threads of its own, read as the process's growth.
    worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="leak-probe")

    @app.get("/debug/leak-probe")
    async def leak_probe(  # pyright: ignore[reportUnusedFunction]
        request: Request,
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
        if objects == "grown":
            return await _asked(request, worker, lambda gone: _grown(marked, of_type, gone))
        if objects is not None:
            read = _counted if objects == "count" else functools.partial(_mark, marked)
            return await _asked(request, worker, lambda _gone: read())
        if runtimes:
            from provisa.api.app import builds_due

            # Read before the passes are counted: a build not due has published its own.
            due = await builds_due()
            return {**await _asked(request, worker, _runtimes), "builds_due": due}

        # Garbage first: cyclic garbage awaiting its collection is not held, and counted as if it
        # were it looked like growth (a SPARQL request's vocabulary is freed only by a full pass).
        # What the pools keep idle is let go for the same reason: a loop is 260 KB and six
        # descriptors, and two more jobs due in one second read as a leak (run 51693665469).
        # The snapshot walks every traced block: off the loop, which goes on serving. It stops the
        # other threads, and the jobs that came due meanwhile start together after it: the idle are
        # let go again before the threads and loops are counted.
        def _read(_gone: threading.Event) -> tuple[int, list[dict[str, Any]]]:
            release_idle(_SETTLE_S)
            if tracemalloc.is_tracing():
                read = _grew(last, top, hold)
            else:
                gc.collect()
                read = 0, []
            release_idle(_SETTLE_S)
            return read

        held, grew = await _asked(request, worker, _read)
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
