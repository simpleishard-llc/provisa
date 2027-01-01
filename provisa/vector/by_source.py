# Copyright (c) 2026 Kenneth Stott
# Canary: f6e93fb0-dd55-4f02-b035-a754b8a308bf
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Work over several sources at once, each source answered as soon as it has finished (REQ-2282).

A search reads many columns of many databases. Each column is read on a thread and connection loop
of its own (REQ-1882: a driver call blocks its thread, so two reads on one loop would wait for one
another), and a source is answered when the last of its columns is done, so a slow database keeps
no other waiting.

HOW MUCH AT ONCE. Every search of this server process shares one :class:`Room`: AT_ONCE_PER_SOURCE
columns of one source and AT_ONCE columns of all of them, however many searches are running. A slow
source therefore holds its own places and leaves the others theirs.

EACH ORG ITS SHARE. The places are shared out among the orgs searching: an org's share is AT_ONCE
divided among the orgs holding or waiting for places, at least one. An org alone may take every
place. An org below its share enters at once even when the room is full, so one more org asking is
never left waiting behind another's slow databases; an org at or past its share waits for a free
place, and a free place goes to the org holding fewest. A place is never taken back from a running
column, so the room holds more than AT_ONCE only until the orgs past their share have given back
the difference: at most AT_ONCE plus one share per org that came while the room was full.
Provisa has no in-process request share to reuse: requests are shared out among orgs by the
engine's resource groups (REQ-1040), the fewest-running-first pick this follows.

HOW IT ENDS. Each column has a request deadline of its own
(:class:`provisa.core.request_deadline.Deadline`), so ending a search ends its statements through the
cancel each driver registered, as a request's expiry does. They are ended when the time given has
passed (the sources not finished are answered as they stand), when the reader closes the generator,
and when the request they are read for ends: its timeout, or its client leaving. A column still
waiting for a place never starts. A place is given back when its thread has ended, not when the
search stopped waiting for it: a driver that cannot cancel keeps its place until its statement ends.
"""

# Requirements: REQ-2282, REQ-1882, REQ-1905

from __future__ import annotations

import asyncio
import concurrent.futures
import contextvars
import threading
import time
from collections import Counter
from collections.abc import AsyncGenerator, Callable, Coroutine, Hashable, Sequence
from dataclasses import dataclass, field
from typing import Any

from provisa.core import request_deadline
from provisa.core.connection_loop import run_on_own_thread

#: Columns of one source read at a time, by every search of this server process.
AT_ONCE_PER_SOURCE = 8
#: Columns read at a time in this server process, whatever their sources: the threads text search
#: may hold here. A server of N worker processes reads up to N times as many.
AT_ONCE = 32


@dataclass(frozen=True)
class Piece:
    """One source's share of the work: a column to read. ``source`` is None for the reference
    library, whose sections count as one source whatever domains hold them."""

    source: str | None
    work: Callable[[], Coroutine[Any, Any, Any]]


@dataclass
class SourceAnswer:
    """What became of one source's pieces, by their place in the list given: what each that
    finished answered, what each that failed raised, and those that had not finished."""

    source: str | None
    answered: dict[int, Any] = field(default_factory=dict)
    failed: dict[int, BaseException] = field(default_factory=dict)
    unfinished: list[int] = field(default_factory=list)


class Room:
    """The places work is done in: ``per_source`` for one place (an org's source), ``in_all``
    together, shared out among the orgs as the module says. Asked for and given back without
    waiting: ``start`` is called when it is given a place, by whichever thread freed it."""

    def __init__(self, per_source: int, in_all: int) -> None:
        self._per_source = per_source
        self._in_all = in_all
        self._lock = threading.Lock()
        self._waiting: list[tuple[Hashable, Hashable, Callable[[], None]]] = []
        self._inside: Counter[Hashable] = Counter()
        self._org_inside: Counter[Hashable] = Counter()

    @property
    def taken(self) -> int:
        with self._lock:
            return self._inside.total()

    def ask(self, org: Hashable, place: Hashable, start: Callable[[], None]) -> None:
        shield = request_deadline.shielded()
        with shield.lock:
            shield.settle()
            with self._lock:
                self._waiting.append((org, place, start))
            self._admit()

    def withdraw(self, org: Hashable, place: Hashable, start: Callable[[], None]) -> bool:
        """Whether ``start`` was still waiting; it is never called then."""
        shield = request_deadline.shielded()
        with shield.lock:
            shield.settle()
            with self._lock:
                if (org, place, start) not in self._waiting:
                    return False
                self._waiting.remove((org, place, start))
                return True

    def leave(self, org: Hashable, place: Hashable) -> None:
        shield = request_deadline.shielded()
        with shield.lock:
            shield.settle()
            with self._lock:
                for counts, key in ((self._inside, place), (self._org_inside, org)):
                    counts[key] -= 1
                    if not counts[key]:
                        del counts[key]
            self._admit()

    def _next(self) -> Callable[[], None] | None:
        """The waiting that may enter whose org holds fewest (the first asked among equals), its
        place taken. It may enter when its place has room and either the room has a free place or
        its org holds less than its share."""
        with self._lock:
            if not self._waiting:
                return None
            orgs = set(self._org_inside).union(org for org, _, _ in self._waiting)
            share = max(1, self._in_all // len(orgs))
            full = self._inside.total() >= self._in_all
            chosen: int | None = None
            for at, (org, place, _start) in enumerate(self._waiting):
                if self._inside[place] >= self._per_source:
                    continue
                if full and self._org_inside[org] >= share:
                    continue
                if (
                    chosen is None
                    or self._org_inside[org] < self._org_inside[self._waiting[chosen][0]]
                ):
                    chosen = at
            if chosen is None:
                return None
            org, place, start = self._waiting.pop(chosen)
            self._inside[place] += 1
            self._org_inside[org] += 1
            return start

    def _admit(self) -> None:
        shield = request_deadline.shielded()
        with shield.lock:
            while (start := self._next()) is not None:
                start()


#: The one room of this server process.
ROOM = Room(AT_ONCE_PER_SOURCE, AT_ONCE)


def _place_of(source: str | None) -> tuple[Hashable, Hashable]:
    """The org whose share a source's column takes, and the source's place: a source's places are
    its own, the same id in another org or environment is another."""
    from provisa.core.request_context import current_env, current_org

    org = current_org.get()
    return org, (org, current_env.get(), source)


class _Running:
    """One piece on its own thread, in a copy of the caller's context, under a deadline of its
    own. The caller's deadline is left behind: the search ends its pieces when that one ends."""

    def __init__(self, index: int, piece: Piece, seconds: float, ended: "_Ended") -> None:
        self.index = index
        self.source = piece.source
        self._work = piece.work
        self._ended = ended
        self._org, self._place = _place_of(piece.source)
        self._context = contextvars.copy_context()
        self._context.run(request_deadline.unbind)
        self._deadline = self._context.run(request_deadline.Deadline, seconds)

    def ask(self) -> None:
        ROOM.ask(self._org, self._place, self._start)

    def _start(self) -> None:
        """Called with a place taken."""
        try:
            done = self._context.run(run_on_own_thread, self._run, name="text-search")
        except RuntimeError as exc:  # the process can start no more threads: this piece failed
            self._finished(None, exc)
            return
        done.add_done_callback(self._thread_ended)

    async def _run(self) -> Any:
        from provisa.compiler import temp_tables

        # A session of its own: the caller's belongs to one thread.
        temp_tables.bind(temp_tables.TempSession())
        with request_deadline.bound(self._deadline) as deadline:
            deadline.check()
            return await self._work()

    def _thread_ended(self, done: "concurrent.futures.Future[Any]") -> None:
        failure = done.exception()
        self._finished(None if failure else done.result(), failure)

    def _finished(self, result: Any, failure: BaseException | None) -> None:
        shield = request_deadline.shielded()
        with shield.lock:
            shield.settle()
            self._deadline.stop()
        ROOM.leave(self._org, self._place)
        self._ended(self, result, failure)

    def withdraw(self) -> bool:
        """Whether it was still waiting for its place; it is never started then."""
        if not ROOM.withdraw(self._org, self._place, self._start):
            return False
        self._deadline.stop()
        return True

    def stop(self, reason: str) -> None:
        """End it, once started: its statement is cancelled through its driver. On a thread of
        its own: a driver's cancel may be a call to its server, and neither the others nor the
        loop that accepts requests wait for it."""
        threading.Thread(
            target=self._deadline.expire, args=(reason,), name="text-search-stop", daemon=True
        ).start()


_Ended = Callable[[_Running, Any, BaseException | None], None]


class _Search:
    """The pieces of one search, and the loop that reads their answers."""

    def __init__(self, pieces: Sequence[Piece], seconds: float) -> None:
        self._loop = asyncio.get_running_loop()
        self._lock = threading.Lock()
        self._over = False
        self._pieces = pieces
        self._seconds = seconds
        # The pieces begun and not ended.
        self._left: dict[int, _Running] = {}
        # What each piece answered or raised, as it ended; None: the search was stopped.
        self.ended: asyncio.Queue[tuple[_Running, Any, BaseException | None] | None] = (
            asyncio.Queue()
        )

    def begin(self) -> None:
        """Ask for a place for each piece, until the search is stopped. A piece's deadline is made
        as it is asked for, so every deadline made is one ``stop`` finds or the piece's end stops:
        a search stopped before it began has made none."""
        shield = request_deadline.shielded()
        for index, piece in enumerate(self._pieces):
            with shield.lock:
                shield.settle()
                with self._lock:
                    if self._over:
                        return
                    running = _Running(index, piece, self._seconds, self._piece_ended)
                    self._left[index] = running
                # Not under the lock: a piece whose thread cannot start ends in this call.
                running.ask()

    def _piece_ended(self, running: _Running, result: Any, failure: BaseException | None) -> None:
        """On the piece's own thread."""
        with self._lock:
            self._left.pop(running.index, None)
            if not self._over:
                self._loop.call_soon_threadsafe(self.ended.put_nowait, (running, result, failure))

    def stop(self, reason: str) -> None:
        """End every piece begun and not done, begin no other, and wake whoever reads the answers.
        From any thread; what ends later is not heard."""
        shield = request_deadline.shielded()
        with shield.lock:
            shield.settle()
            with self._lock:
                if self._over:
                    return
                self._over = True
                left = list(self._left.values())
                if not self._loop.is_closed():  # closed: nobody is left to wake
                    self._loop.call_soon_threadsafe(self.ended.put_nowait, None)
            # Those waiting first: one that is stopped gives its place to the next waiting.
            for running in [r for r in left if not r.withdraw()]:
                running.stop(reason)


async def as_sources_finish(  # REQ-2282
    pieces: Sequence[Piece], seconds: float
) -> AsyncGenerator[SourceAnswer]:
    """Each source of ``pieces`` as its last piece ends, the first to finish first; after
    ``seconds``, those not finished, as they stand. Closing the generator, or the end of the request
    it is read for, ends what is still running."""
    ends = time.monotonic() + seconds
    answers = {p.source: SourceAnswer(p.source) for p in pieces}
    waiting: dict[str | None, set[int]] = {source: set() for source in answers}
    for index, piece in enumerate(pieces):
        waiting[piece.source].add(index)
    search = _Search(pieces, seconds)
    try:
        with request_deadline.cancel_on_deadline(lambda: search.stop("its request ended")):
            search.begin()
            while waiting:
                try:
                    ended = await asyncio.wait_for(search.ended.get(), ends - time.monotonic())
                except TimeoutError:
                    request_deadline.check()
                    break
                if ended is None:
                    request_deadline.check()
                    raise RuntimeError("a search was stopped by no request's end")
                running, result, failure = ended
                answer = answers[running.source]
                if failure is None:
                    answer.answered[running.index] = result
                else:
                    answer.failed[running.index] = failure
                left = waiting[running.source]
                left.discard(running.index)
                if not left:
                    del waiting[running.source]
                    yield answer
            search.stop("the search's time limit passed")
            for source, left in waiting.items():
                answers[source].unfinished.extend(sorted(left))
                yield answers[source]
    finally:
        search.stop("the search was cancelled")
