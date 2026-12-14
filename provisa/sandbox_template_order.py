# Copyright (c) 2026 Kenneth Stott
# Canary: 72373e9f-766a-4336-aec4-0045320ff696
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The order the demos' templates are prepared in, across their processes (REQ-2006, amended
2026-11-30).

Under process-per-sandbox each demo's template is prepared by a process of its own
(provisa/sandbox_supervisor.py), which prepares that demo only (demo_templates.own_demos). The
supervisor holds the one queue in place of the single tier process's (demo_templates.TemplateBuilds),
by the same rule (demo_templates.template_rank): a demo with an ``order`` first, lowest first; then
each demo a visitor asked for, in the order asked; then the rest, as queued; and last each template
that failed. It gives ``sandbox.template_builds_at_once`` templates their turn at a time, starting a
template's process when it has none: a template's process prepares nothing until given its turn
(demo_templates.held_by_supervisor), so one a visitor's request started early waits for its place.

- **A turn ends** when the template's process says its template is ready or failed, or that its
  preparation stepped aside from the queue while it only waits (demo_templates.step_aside).
- **A failed template** is queued again by the supervisor, at the back, by the single queue's rule
  (demo_templates.TEMPLATE_RETRY_DELAY_S after it failed, at most demo_templates.TEMPLATE_RETRIES
  times since it was last ready), each logged with its cause; its turn starts a fresh process, which asks for its stores and prepares it from the
  start. Until then its process refuses a visitor by name with its failure.
- **Queued again in its process** (a visitor's open asks for a failed template, or for a newer
  version, demo_templates.serve_ready): the supervisor takes it into its queue, where the rule
  places it.
- **A process restarted** (a crash, sandbox_supervisor's restart) has lost its turn: given it again.
- **A visitor waiting** for a template that waits for its turn is told its place among those waiting
  and, once there is enough history, about how long until its turn (:meth:`TemplateOrder.place`).
"""

# Requirements: REQ-2006

from __future__ import annotations

import asyncio
import collections
import logging
import math
import time
from collections.abc import Awaitable, Callable, Collection, Iterable
from typing import Any, Protocol

import httpx

from provisa.core.org_ids import TEMPLATE_PREFIX

log = logging.getLogger(__name__)

#: How often the template processes are asked where they are.
POLL_S = 2.0

#: The recent durations (a process's starts, a template's turns) a wait in line is estimated from
#: (:func:`place_in_line`), and the fewest that make an estimate: fewer, and a waiting visitor is
#: told their place in line alone.
LINE_HISTORY = 20
LINE_HISTORY_MIN = 3


def average_of(recent: Collection[float]) -> float | None:
    """The mean of the recent durations; None while there are fewer than LINE_HISTORY_MIN."""
    return None if len(recent) < LINE_HISTORY_MIN else sum(recent) / len(recent)


def place_in_line(position: int, at_once: int, recent: Collection[float]) -> dict[str, int | None]:
    """What a waiting visitor is told: their ``position`` (1 is next) and ``estimated_seconds``
    until their wait ends -- each position's a recent average duration, ``at_once`` of them at a
    time -- or None while there are too few recent ones to estimate from."""
    average = average_of(recent)
    estimate = None if average is None else round(math.ceil(position / at_once) * average)
    return {"position": position, "estimated_seconds": estimate}


class Demo(Protocol):
    """A published demo, as the queue ranks it (demo_templates.PublishedDemo)."""

    @property
    def name(self) -> str: ...

    @property
    def order(self) -> int | None: ...


#: Where a template's process is (demo_templates.preparation_report): ``state``, ``waiting``,
#: ``granted`` and ``aside``.
Report = dict[str, Any]


def template_org(name: str) -> str:
    return f"{TEMPLATE_PREFIX}{name}"


class TemplateOrder:
    """The supervisor's queue of templates to prepare, one process each."""

    def __init__(
        self,
        *,
        demos: Callable[[], Iterable[Demo]],
        children: Callable[[], dict[str, int]],
        start: Callable[[str], Awaitable[int]],
        stop: Callable[[str], Awaitable[bool]],
        grant: Callable[[int], Awaitable[Report]],
        report: Callable[[int], Awaitable[Report]],
        at_once: int,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """``demos``: the published demos, in the order they are queued. ``children``: the port of
        each org whose process is ready. ``start``: an org's process, started when it has none;
        its port once ready. ``stop``: stop an org's process. ``grant`` and ``report``: give the
        template's process on a port its turn, and ask it where it is."""
        if at_once < 1:
            raise ValueError(f"at least one template is prepared at a time, not {at_once}")
        self._demos = demos
        self._children = children
        self._start = start
        self._stop = stop
        self._grant = grant
        self._report = report
        self._at_once = at_once
        self._clock = clock
        self._orders: dict[str, int | None] = {}
        #: Waiting for a turn, each with its place in the order queued.
        self._waiting: dict[str, int] = {}
        self._queued = 0
        #: The demos visitors asked for that are not yet given a turn, each with its place in the
        #: order asked.
        self._asked: dict[str, int] = {}
        self._asks = 0
        #: Holding a turn; and given one, then stepped aside (its turn's place given up).
        self._preparing: set[str] = set()
        self._aside: set[str] = set()
        #: Being started (and given its turn), and whether its process is started afresh.
        self._launching: dict[str, asyncio.Task] = {}
        self._fresh: set[str] = set()
        #: Whose last preparation failed; each one's retry due, and its retries since last ready.
        self._failed: set[str] = set()
        self._retry_at: dict[str, float] = {}
        self._retried: dict[str, int] = {}
        #: Whose last preparation is ready.
        self._ready: set[str] = set()
        #: When each turn held now was given, and how long the last turns were held, in seconds.
        self._turn_began: dict[str, float] = {}
        self._turn_times: collections.deque[float] = collections.deque(maxlen=LINE_HISTORY)

    # ── what it says ──────────────────────────────────────────────────────────

    def waiting(self) -> list[str]:
        """The templates waiting for a turn, in the order they will be given one."""
        return sorted(self._waiting, key=self._rank)

    def place(self, name: str) -> dict[str, int | None] | None:
        """Where ``name``'s template waits for its turn (:func:`place_in_line`); None when it
        does not wait for one."""
        if name not in self._waiting:
            return None
        return place_in_line(1 + self.waiting().index(name), self._at_once, self._turn_times)

    def preparing(self) -> set[str]:
        """The templates holding a turn now."""
        return set(self._preparing)

    def ready(self) -> set[str]:
        return set(self._ready)

    def failed(self) -> set[str]:
        return set(self._failed)

    def busy(self) -> bool:
        """Whether templates are being prepared or wait to be: the tier is at work, as the single
        tier process's building_ahead says (demo_templates.building_ahead)."""
        return bool(self._waiting or self._preparing or self._launching)

    # ── what it is told ───────────────────────────────────────────────────────

    def prefer(self, name: str) -> None:
        """A visitor asks for demo ``name`` (the UI server asked for its template's process): it
        goes ahead of every demo not asked for, behind the ones with an order and those asked for
        before it, while it waits; asked before it is queued, it goes there when it is."""
        if name in self._preparing or name in self._asked:
            return
        self._asks += 1
        self._asked[name] = self._asks

    async def step(self) -> None:
        """One pass: the demos published since, the retries due, each template process's report,
        and a turn for each free place."""
        self._take_published()
        self._queue_due_retries()
        self._finish_launches()
        await self._read_reports()
        self._give_turns()

    async def settle(self) -> None:
        """Wait for the processes being started and given their turn (tests)."""
        while self._launching:
            await asyncio.wait(set(self._launching.values()))
            self._finish_launches()

    async def run(self, poll_s: float = POLL_S) -> None:
        while True:
            await self.step()
            await asyncio.sleep(poll_s)

    # ── the pass ──────────────────────────────────────────────────────────────

    def _rank(self, name: str) -> tuple[tuple[int, int], int]:
        from provisa.api.demo_templates import template_rank

        rank = template_rank(
            failed=name in self._failed,
            order=self._orders[name],
            asked=self._asked.get(name),
        )
        return rank, self._waiting[name]

    def _queue(self, name: str) -> None:
        if name in self._waiting or name in self._preparing:
            return
        self._queued += 1
        self._waiting[name] = self._queued

    def _take_published(self) -> None:
        for demo in self._demos():
            if demo.name not in self._orders:
                self._orders[demo.name] = demo.order
                self._queue(demo.name)

    def _queue_due_retries(self) -> None:
        from provisa.api import demo_templates

        now = self._clock()
        for name, due in list(self._retry_at.items()):
            if now < due:
                continue
            del self._retry_at[name]
            if name in self._waiting or name in self._preparing or name not in self._failed:
                # Queued again since (a visitor's open), or prepared.
                continue
            self._retried[name] = self._retried.get(name, 0) + 1
            log.warning(
                "demo template %s queued again by its supervisor (%d of %d)",
                name,
                self._retried[name],
                demo_templates.TEMPLATE_RETRIES,
            )
            self._fresh.add(name)
            self._queue(name)

    def _finish_launches(self) -> None:
        for name, task in list(self._launching.items()):
            if not task.done():
                continue
            del self._launching[name]
            failure = task.exception()
            if failure is not None:
                self._outcome(name, "failed", f"{type(failure).__name__}: {failure}")

    async def _read_reports(self) -> None:
        children = self._children()
        names = [
            name
            for name in self._orders
            if template_org(name) in children and name not in self._launching
        ]
        answers = await asyncio.gather(
            *(self._report(children[template_org(name)]) for name in names),
            return_exceptions=True,
        )
        for name, answer in zip(names, answers, strict=True):
            if isinstance(answer, httpx.HTTPError):
                # Restarting, or stopped since it was listed: asked again at the next pass.
                log.warning("demo template %s's process did not answer: %s", name, answer)
                continue
            if isinstance(answer, BaseException):
                raise answer
            await self._read(name, children[template_org(name)], answer)
        for name in sorted(self._preparing):
            if name not in self._launching and template_org(name) not in children:
                # Its process exited and its supervisor left it stopped (MAX_RESTARTS).
                self._outcome(name, "failed", "its process is not running")

    async def _read(self, name: str, port: int, report: Report) -> None:
        state = report["state"]
        if name in self._preparing or name in self._aside:
            if state == "ready" and not report["waiting"]:
                self._outcome(name, "ready", "")
            elif state == "failed" and not report["waiting"] and not report["granted"]:
                self._outcome(name, "failed", "its preparation failed (its process's log)")
            elif report["aside"] and name in self._preparing:
                # It only waits now (a live landing): its place goes to the next template.
                self._end_turn(name)
                self._aside.add(name)
            elif not report["granted"] and state in ("queued", "unknown"):
                # Its process was started again since its turn was given: given again.
                log.warning("demo template %s's process lost its turn; given it again", name)
                await self._grant(port)
        elif name not in self._waiting and report["waiting"] and not report["granted"]:
            # Queued again in its process: a visitor's open asked for a failed template, or for
            # a newer version (demo_templates.serve_ready).
            self._queue(name)

    def _end_turn(self, name: str) -> None:
        """``name``'s place goes to the next template, and how long it was held is kept."""
        if name in self._preparing:
            self._preparing.discard(name)
            self._turn_times.append(self._clock() - self._turn_began.pop(name))

    def _outcome(self, name: str, state: str, cause: str) -> None:
        from provisa.api import demo_templates

        self._end_turn(name)
        self._aside.discard(name)
        if state == "ready":
            self._failed.discard(name)
            self._retried.pop(name, None)
            self._ready.add(name)
            log.info("demo template %s is ready", name)
            return
        self._ready.discard(name)
        self._failed.add(name)
        tries = self._retried.get(name, 0)
        if tries >= demo_templates.TEMPLATE_RETRIES:
            log.error(
                "demo template %s failed (%s); not queued again: it was queued again %d times "
                "by its supervisor",
                name,
                cause,
                tries,
            )
            return
        self._retry_at[name] = self._clock() + demo_templates.TEMPLATE_RETRY_DELAY_S
        log.warning(
            "demo template %s failed (%s); queued again in %.0f seconds (%d of %d)",
            name,
            cause,
            demo_templates.TEMPLATE_RETRY_DELAY_S,
            tries + 1,
            demo_templates.TEMPLATE_RETRIES,
        )

    def _give_turns(self) -> None:
        while len(self._preparing) < self._at_once and self._waiting:
            name = min(self._waiting, key=self._rank)
            del self._waiting[name]
            self._asked.pop(name, None)
            self._preparing.add(name)
            self._turn_began[name] = self._clock()
            fresh = name in self._fresh
            self._fresh.discard(name)
            self._launching[name] = asyncio.ensure_future(self._launch(name, fresh))

    async def _launch(self, name: str, fresh: bool) -> None:
        """Start ``name``'s template process (afresh, for a retry) and give it its turn."""
        org = template_org(name)
        if fresh:
            await self._stop(org)
        port = await self._start(org)
        report = await self._grant(port)
        log.info("demo template %s: its process on port %d has its turn (%s)", name, port, report)
