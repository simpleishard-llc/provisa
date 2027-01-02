# Copyright (c) 2026 Kenneth Stott
# Canary: b75a4486-1b80-4f4b-9f87-acb01a4e2feb
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""One process per demo template and per visitor sandbox (REQ-2006, amended 2026-11-30).

The sandbox tier's entry point on the sandbox machine. It serves no org itself: it starts a
single-worker API process (a *child*) per sandbox-tier org -- a demo's template org, a visitor's
sandbox -- on a port of its own, and the UI server asks it which port serves an org
(``PUT /children/<org>``), so each sandbox host reaches its own process. A child serves its own org
only (``PROVISA_SANDBOX_ORG``, sandbox_tier.require_this_tier), so a template's landing and refresh
never share a process (and its GIL) with a visitor's queries, and the org's DuckDB file is opened by
that one process.

- **Start.** On the first ``PUT /children/<org>``: the lowest free port of the range -- none a
  child holds, a child being stopped included until its process has exited, and none another
  process on the machine listens on (``sandbox.no_free_port`` when there is none) -- the child
  started there, and the call answered once the child's ``/live`` answers (its startup has run).
  Concurrent calls for one org wait on the same start: never two processes for one org.
- **Starts at once.** At most ``PROVISA_SANDBOX_STARTS_AT_ONCE`` children are starting (between
  their process's start and their ``/live`` answering, or their ready limit) at a time; the
  deployment's is ``cpus``, the CPUs the supervisor may run on (:func:`starts_at_once_from_env`).
  A start past it waits in the start queue with its port held: a child a request from outside the
  supervisor asked for (a visitor's open, a sandbox's own, a demo's template an open needs) goes
  ahead of every template the templates' order starts in the background, which go in the order
  queued. Measured on the sandbox VM (e2-standard-8, 2026-12-02): ~31 template processes started
  at once spent over 3 minutes each before their app's startup began, past the 240 s ready limit.
  A child's ready limit (:data:`READY_TIMEOUT_S`) counts from its start, not from its queueing: it
  bounds the process's own startup; a queued visitor's child is next to start, and the call's
  wait is the caller's to bound (the UI server's proxy timeout). ``GET /children/<org>`` says, and
  starts nothing, where a waiting child is in line and about how long until its start begins, from
  the recent starts' average (:meth:`Supervisor.queue_place`): a visitor waiting for a demo slot
  is shown it.
- **Stop.** ``DELETE /children/<org>``: on a sandbox's close or reap, before its folder and file are
  deleted.
- **Crash.** A child that exits without being stopped is started again on its port, after a wait
  that doubles with each exit in a row before it was ready (:func:`restart_delay`): a child that
  failed at startup because something it needs is short (the control plane's connections) is not
  started again at once, adding to the shortage with every other such child. One that exits
  ``MAX_RESTARTS`` times in a row without becoming ready is left stopped, and the next call for it
  is refused with its exit code.
- **Control-plane connections.** The tier's children together hold at most the deployment's
  ``PROVISA_SANDBOX_PG_CONNECTIONS`` on the control-plane server: each child is given its share,
  the connections of each of its pools (``PROVISA_SANDBOX_CHILD_PG_POOL``,
  provisa/core/sandbox_pg_budget.py), and a share too small to start a child refuses the
  supervisor's start.
- **Templates.** The demos' templates are prepared in the tier's order,
  ``sandbox.template_builds_at_once`` at a time, each by its own process, which this supervisor
  starts when its turn comes (provisa/sandbox_template_order.py).
- **Idle.** A sandbox's process no request has asked for (``PUT /children/<org>``) for
  ``sandbox.idle_ttl`` seconds is stopped. A prepared template's process is stopped too (REQ-2006,
  amended 2026-12-08) when no sandbox of its demo is open and no request has asked for it for the
  same ``sandbox.idle_ttl``: each held ~0.9 GB and its control-database connections. A sandbox is
  open from its template's open of it, which names its demo (``PUT /children/<org>?demo=<name>``),
  until it is closed or reaped (``DELETE /children/<org>``); its process stopped idle keeps it
  open. The process designated for the tier's once-only work and a template still being
  prepared are kept. Opening a demo whose template's process is stopped starts it again, as any
  child's first ``PUT`` does, before the template's process copies the sandbox: concurrent opens
  wait on the one start, and one that fails to start is refused by name
  (``sandbox.process_failed``).
- **A sandbox's process started ahead.** An open that finds its template's process not ready
  (``PUT /children/<template org>?opening=1``) has the process of the sandbox it will open started
  at the same time, under an id minted here: one after the other, the two starts were half of a
  cold open's time (15 of 30 s, 2026-12-14; tests/integration/test_demo_cold_open.py). The open
  takes the id once it reaches its template's process (``POST /ahead/<demo>``, :meth:`Supervisor.claim`);
  one no open takes within :data:`AHEAD_KEPT_S` is discarded.
- **A process kept for the next open.** Once the tier serves, one sandbox's process is kept
  started for whichever demo is opened next (:meth:`Supervisor.keep_next`): a process's own start,
  its imports and the app's creation, was the longest part of opening a demo whose template was
  ready. The open takes it as one started ahead (``POST /ahead/<demo>``) and the next is started.
  It holds one child's place and memory (below), never the last place: a child that needs it
  (:meth:`Supervisor.ensure`) has it stopped.
- **Once for the tier.** The work a single tier process did once -- reaping the sandboxes past
  their expiry or of an earlier release, and suspending the VM when the tier is idle -- runs once
  a minute in one process the supervisor designates (the first ready template's), given the
  supervisor's last use of any child (:class:`Housekeeping`); no other child runs it.
- **Deployment boot.** At its start, before it serves or starts a child, it runs the tier's
  deployment boot to its end in a process of its own (provisa/api/sandbox_tier_boot.py,
  :meth:`Supervisor.boot_tier`): the default org's schema laid out, the built-in sources seeded,
  the org registry view rebuilt, the configuration applied -- once for the tier. A child builds
  its own org only and takes no boot lock (REQ-2006, amended 2026-12-08), so its start does not
  grow with the number of children running.
- **Settings.** It reads the operator's stored settings from the tier's control plane
  (:func:`bind_stored_settings`): ``sandbox.template_builds_at_once`` and ``sandbox.idle_ttl`` as
  set on the settings page. At its start, before it serves or starts a child, it brings the
  platform plane up as every process of the deployment does: the first of the tier may find it
  not yet laid out.
- **Telemetry.** Each child keeps its trace records in a folder of its own, named by its org,
  under the tier's (``PROVISA_TELEMETRY_DIR``): every server compacts its telemetry folder, and
  servers sharing one compacted each other's files. A sandbox's folder goes with its sandbox
  (``DELETE /children/<org>``); a process stopped idle keeps it. Each housekeeping pass removes
  every child's trace records of the days older than ``sandbox.telemetry_retention_days``, a
  whole day's folder at a time (:meth:`Supervisor.prune_telemetry`): a template is never
  discarded, and its records grew the sandbox VM's disk by some 200 MB a day each until it filled
  (2026-12-05).
- **Connector servers.** A child's pgwire servers -- a dev-mode code source's sidecar
  (provisa/codesource/pgwire_sidecar.py), a connector's Calcite server
  (provisa/federation/pgwire_replica.py) -- listen on ports of its own block: the deployment's
  ``PROVISA_SANDBOX_PGWIRE_PORTS`` range is carved into equal blocks, one per child port, and a
  child is given its port's block as its ``PROVISA_PGWIRE_PORTS``, so two children starting at
  once never pick the same port. The deployment's range gives each block
  :data:`CHILD_PGWIRE_PORTS`. A child whose block is used up refuses
  the next server by name (``PortAllocationError``).
- **Protocols.** A child is reached over HTTP only, through the UI server: it starts no gRPC,
  Arrow Flight, pgwire, Bolt, MCP or airport listener (provisa/api/app_startup.py,
  ``_start_protocol_listeners``), so the children of one machine never contend for those ports.
- **Memory.** Each child is a full API process: measured on the supervised walk (CI, Linux) at
  860-910 MB RSS idle with one org's runtime built, a template's up to ~1020 MB while it lands;
  most of it is the process itself (its imports, the org's built-in catalog), not the demo's data.
  The VM's budget per child is tests/integration/sandbox_rss.py's. A child keeps two glibc malloc
  arenas (:data:`CHILD_MALLOC_ARENAS`) and builds a role's surface only when a request acts as it
  (app._after_answer_steps). ``PROVISA_SANDBOX_MAX_PROCESSES`` bounds how many run at once; past it
  a call is refused (503), as an open past ``sandbox.max_concurrent`` is.
"""

# Requirements: REQ-2006

from __future__ import annotations

import asyncio
import collections
import contextlib
import logging
import os
import secrets
import shutil
import socket
import sys
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Collection, Sequence
from dataclasses import dataclass, field
from pathlib import Path

import httpx
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from datetime import UTC, date, datetime, timedelta

from provisa.core.org_ids import TEMPLATE_PREFIX, is_org_id, is_sandbox_tier_org, is_template_org
from provisa.core.sandbox_pg_budget import BUDGET_ENV, CHILD_POOL_ENV, child_pool
from provisa.sandbox_template_order import (
    LINE_HISTORY,
    TemplateOrder,
    average_of,
    place_in_line,
)
from provisa.security.redaction import note_live_credential

log = logging.getLogger(__name__)

#: Consecutive exits before a child is ready, after which it is left stopped.
MAX_RESTARTS = 5
#: The wait before a child that exited before it was ready is started again, doubled with each
#: exit in a row (:func:`restart_delay`), up to :data:`RESTART_BACKOFF_MAX_S`.
RESTART_BACKOFF_S = 2.0
RESTART_BACKOFF_MAX_S = 60.0
#: How long a child may take from its start to its ``/live`` answering: a template's first build
#: starts its demo's stores and lands nothing yet, so its startup is the API's own (~60 s on the
#: sandbox VM, cold).
READY_TIMEOUT_S = 240.0
_READY_POLL_S = 0.5
#: How long a stopped child is given to exit after SIGTERM before it is killed.
STOP_GRACE_S = 20.0
#: How long a child's open requests go on after SIGTERM: what is left of the grace is for the
#: child's own shutdown, which writes its audit records (REQ-2410).
_REQUESTS_END_S = 5
#: The key the children of one supervisor prove themselves to each other with: a template's
#: process asks a sandbox's own to finish its open (provisa/api/sandbox_process.py). Minted by the
#: supervisor at its start and given to every child it starts, so no request from outside the
#: sandbox machine carries it.
OPEN_KEY_ENV = "PROVISA_SANDBOX_OPEN_KEY"

#: The pgwire servers one child may run at once (each takes two ports, its pgwire endpoint and
#: its Calcite child): the most any published demo's template runs is 4 (customer360: Jira,
#: Salesforce, ServiceNow and a code source; worldcup: three file sources and a code source), and
#: a visitor's sandbox may add its own beside them -- twice that
#: (tests/unit/test_sandbox_supervisor_deploy.py).
CHILD_PGWIRE_SERVERS = 8
#: The ports the deployment's range gives each child's block (first-launch.sh).
CHILD_PGWIRE_PORTS = 2 * CHILD_PGWIRE_SERVERS
#: The fewest ports a block may have: one server's two.
_MIN_BLOCK = 2
#: The tier's range of connector-server ports (``first-last``, inclusive), carved into the blocks.
PGWIRE_RANGE_ENV = "PROVISA_SANDBOX_PGWIRE_PORTS"

#: How many children may be starting at once (:func:`starts_at_once_from_env`): a count, or
#: :data:`STARTS_CPUS`.
STARTS_ENV = "PROVISA_SANDBOX_STARTS_AT_ONCE"
STARTS_CPUS = "cpus"

#: The glibc malloc arenas a child may keep (``MALLOC_ARENA_MAX``): see :meth:`Supervisor._spawn`.
CHILD_MALLOC_ARENAS = 2

#: How long a sandbox's process started ahead of its open waits to be taken by it, from when it is
#: ready: an open takes it as soon as its template's process is ready, unless its visitor left.
AHEAD_KEPT_S = 300.0

#: How often the tier's once-only work runs in its designated process (:class:`Housekeeping`): the
#: cadence of the single tier process's reaper and VM idle stop jobs.
HOUSEKEEP_S = 60.0

#: The child command for ``port``: argv, without the interpreter's environment.
Command = Callable[[str, int], Sequence[str]]
#: Whether the process on ``port`` is ready.
Probe = Callable[[int], Awaitable[bool]]
#: Why ``org`` is given no process (an unknown demo's template, an id never minted), or None.
Admit = Callable[[str], str | None]


class SupervisorError(Exception):
    """A child that could not be served, with the HTTP status the supervisor answers it with."""

    def __init__(self, status: int, code: str, detail: str) -> None:
        self.status = status
        self.code = code
        super().__init__(detail)


@dataclass
class Child:
    org: str
    port: int
    process: asyncio.subprocess.Process | None = None
    ready: asyncio.Event = field(default_factory=asyncio.Event)
    stopping: bool = False
    #: Consecutive exits without becoming ready.
    failures: int = 0
    #: The last exit code, once it has exited unasked.
    exit_code: int | None = None
    monitor: asyncio.Task | None = None
    #: When it was last asked for from outside the supervisor (``PUT /children/<org>``), or
    #: started: wall-clock seconds.
    used_at: float = 0.0
    #: Asked for by a request from outside the supervisor: it starts ahead of the templates the
    #: templates' order starts in the background.
    urgent: bool = False
    #: Its place in the start queue, in the order queued.
    queued: int = 0
    #: When its process was last started (monotonic seconds); None while it waits to start.
    started_at: float | None = None
    #: How long its last start took, from its process's start to its ``/live`` answering, in
    #: seconds; None until a start of it has been ready.
    start_s: float | None = None
    #: When it was queued to start (monotonic seconds), how long its last start waited in the start
    #: queue, in seconds, and when it last became ready (wall-clock seconds).
    queued_at: float = 0.0
    waited_s: float | None = None
    ready_at: float | None = None
    #: Whether it holds one of the starts at once (:meth:`Supervisor._start_queued`).
    starting: bool = False
    #: Each start of its process: a start's readiness watch releases its own start only.
    generation: int = 0
    prober: asyncio.Task | None = None

    @property
    def pid(self) -> int | None:
        return None if self.process is None else self.process.pid


class Supervisor:
    """The children of one sandbox machine, by org."""

    def __init__(
        self,
        command: Command,
        ports: range,
        probe: Probe,
        *,
        admit: Admit,
        max_children: int,
        telemetry_root: Path,
        pg_connections: int,
        starts_at_once: int,
        ready_timeout_s: float = READY_TIMEOUT_S,
        restart_backoff_s: float = RESTART_BACKOFF_S,
        env: dict[str, str] | None = None,
        clock: Callable[[], float] = time.time,
        pgwire_ports: range | None = None,
    ) -> None:
        """``pg_connections``: the control-plane connections the children may hold together
        (provisa/core/sandbox_pg_budget.py), divided over ``max_children``. ``pgwire_ports``: the
        tier's connector-server range (:data:`PGWIRE_RANGE_ENV`), divided into equal blocks, one
        per port of ``ports``; the deployment always gives it
        (:func:`deployment_app`), and a supervisor built without it (a test of the children's
        lifecycle alone) gives its children no block. ``starts_at_once``: how many children may be
        starting at a time (:data:`STARTS_ENV`)."""
        if starts_at_once < 1:
            raise ValueError(f"at least one child starts at a time, not {starts_at_once}")
        if max_children > len(ports):
            raise ValueError(
                f"{max_children} children need {max_children} ports; the range has {len(ports)}"
            )
        self._pgwire_ports = pgwire_ports
        self._block = 0 if pgwire_ports is None else len(pgwire_ports) // len(ports)
        if pgwire_ports is not None and self._block < _MIN_BLOCK:
            raise ValueError(
                f"{len(ports)} child ports need at least {len(ports) * _MIN_BLOCK} connector-server "
                f"ports ({_MIN_BLOCK} each); {PGWIRE_RANGE_ENV} has {len(pgwire_ports)}"
            )
        #: Each child's pool on the control-plane server: its share of ``pg_connections``.
        self.pg_pool = child_pool(pg_connections, max_children)
        self._restart_backoff = restart_backoff_s
        self._command = command
        self._ports = ports
        self._probe = probe
        self._admit = admit
        self._max = max_children
        self._ready_timeout = ready_timeout_s
        self._env = dict(os.environ if env is None else env)
        self._env[OPEN_KEY_ENV] = note_live_credential(
            "sandbox_key", secrets.token_urlsafe(32), platform=True
        )
        #: The tier's telemetry folder: each child's own is a folder of it, named by its org.
        self._telemetry_root = telemetry_root
        self._children: dict[str, Child] = {}
        #: The ports of children being stopped: their processes may still listen on them, so none
        #: is given to another child until its process has exited.
        self._releasing: set[int] = set()
        self._starts_at_once = starts_at_once
        #: The children waiting for a start, by org; and the orgs of those starting.
        self._queue: dict[str, Child] = {}
        self._starting: set[str] = set()
        self._queued = 0
        #: The last :data:`LINE_HISTORY` starts' durations (a child's process start to its
        #: ``/live`` answering), in seconds: a queued child's wait is estimated from them.
        self._start_times: collections.deque[float] = collections.deque(maxlen=LINE_HISTORY)
        self._lock = asyncio.Lock()
        self._clock = clock
        #: When this supervisor started, the tier's start: wall-clock seconds.
        self._started_at = clock()
        #: When any child was last asked for, or this supervisor started: wall-clock seconds.
        self._used_at = self._started_at
        #: Each open sandbox's demo, as its template's open named it, until the sandbox is closed
        #: or reaped (:meth:`discard`): its process stopped idle keeps it.
        self._sandbox_demos: dict[str, str] = {}
        #: The sandbox whose process was started ahead of its open, by its demo, until the open
        #: takes it (:meth:`claim`), and the tasks starting and keeping them.
        self._ahead: dict[str, str] = {}
        self._ahead_tasks: set[asyncio.Task[None]] = set()
        #: The sandbox whose process is kept for the next open of any demo, whether one is, and
        #: every sandbox whose process was started so, until it is discarded.
        self._next: str | None = None
        self._keeps_next = False
        self._kept: set[str] = set()

    @property
    def key(self) -> str:
        """The key its children prove themselves with (:data:`OPEN_KEY_ENV`)."""
        return self._env[OPEN_KEY_ENV]

    def ports(self) -> dict[str, int]:
        """Each org with a child, ready or not, and its port."""
        return {org: c.port for org, c in self._children.items()}

    def routes(self) -> dict[str, dict[str, int | float | None | bool]]:
        """Each org with a child, its port, pid, readiness, whether it waits to start and how long
        its last start took (``start_s``)."""
        return {
            org: {
                "port": c.port,
                "pid": c.pid,
                "ready": c.ready.is_set(),
                "queued": org in self._queue,
                "start_s": c.start_s,
            }
            for org, c in self._children.items()
        }

    def start_queue(self) -> list[str]:
        """The orgs waiting to start, in the order they will start."""
        return [c.org for c in sorted(self._queue.values(), key=_start_rank)]

    def starting(self) -> set[str]:
        """The orgs whose processes are starting: started, not yet ready."""
        return set(self._starting)

    def average_start_s(self) -> float | None:
        """The mean of the recent starts' durations, start to ready; None while there are too few
        (sandbox_template_order.LINE_HISTORY_MIN)."""
        return average_of(self._start_times)

    def queue_place(self, org: str) -> dict[str, int | None] | None:
        """``org``'s place in the start queue while its child waits to start, else None: its
        ``position`` (1 is next; a child a request asked for counts only those ahead of it, the
        others a request asked for) and ``estimated_seconds`` until its start begins -- each
        position's turn a recent average start, ``starts_at_once`` turns at a time -- or None
        while there are too few recent starts to estimate from."""
        child = self._queue.get(org)
        if child is None:
            return None
        rank = _start_rank(child)
        position = 1 + sum(1 for c in self._queue.values() if _start_rank(c) < rank)
        return place_in_line(position, self._starts_at_once, self._start_times)

    def child_state(self, org: str) -> dict | None:
        """``org``'s child -- its port, pid, readiness and place in the start queue -- or None
        when it has none."""
        child = self._children.get(org)
        if child is None:
            return None
        return {
            "org": org,
            "port": child.port,
            "pid": child.pid,
            "ready": child.ready.is_set(),
            "queued": self.queue_place(org),
        }

    def start_record(self, org: str) -> dict[str, float | None] | None:
        """How ``org``'s running process came up: how long it waited in the start queue, how long
        its start took, and when it was ready (wall-clock seconds); None when it has none."""
        child = self._children.get(org)
        if child is None:
            return None
        return {
            "waited_s": child.waited_s,
            "start_s": child.start_s,
            "ready_at": child.ready_at,
        }

    async def ensure(self, org: str, *, background: bool = False, demo: str | None = None) -> Child:
        """The ready child serving ``org``, started if it has none. ``background``: asked for by
        the templates' order, not by a request from outside the supervisor; such a child starts
        after every other waiting to start, until a request asks for it. ``demo``: the demo a
        sandbox's template opens it from (the sandbox is open from now until :meth:`discard`);
        given for a sandbox only."""
        if not is_sandbox_tier_org(org):
            raise SupervisorError(
                400, "sandbox.not_sandbox_org", f"Org {org!r} is not served by the sandbox tier"
            )
        if demo is not None and is_template_org(org):
            raise SupervisorError(
                400,
                "sandbox.demo_of_template",
                f"Org {org!r} is a demo's template; only a sandbox is opened from a demo",
            )
        refused = self._admit(org)
        if refused is not None:
            raise SupervisorError(404, "sandbox.unknown_org", refused)
        if (
            self._next not in (None, org)
            and org not in self._children
            and len(self._children) >= self._max
        ):
            kept, self._next = self._next, None
            await self.discard(kept)
        async with self._lock:
            if demo is not None:
                self._sandbox_demos[org] = demo
            child = self._children.get(org)
            if child is None:
                if len(self._children) >= self._max:
                    raise SupervisorError(
                        503,
                        "sandbox.at_capacity",
                        f"Every sandbox process is in use ({self._max}); try again shortly",
                    )
                child = Child(org=org, port=self._free_port(), used_at=self._clock())
                self._children[org] = child
                child.urgent = not background
                self._enqueue(child)
            elif not background and not child.urgent:
                # A request asks for a child the templates' order queued: it goes ahead now.
                child.urgent = True
            await self._start_queued()
        await self._wait_ready(child)
        return child

    def start_ahead(self, demo: str) -> None:
        """An open of ``demo`` has come: while its template's process is not ready, start the
        process of the sandbox it will open too, unless one is started already or the places left
        are not enough for both."""
        from provisa.api.sandbox_tier import new_sandbox_org_id

        template = self._children.get(f"{TEMPLATE_PREFIX}{demo}")
        if template is not None and template.ready.is_set():
            return
        needed = 1 if template is not None else 2
        if demo in self._ahead or len(self._children) + needed > self._max:
            return
        if self._next in self._children:
            return  # the one kept for the next open is this open's (:meth:`claim`)
        org = new_sandbox_org_id()
        self._ahead[demo] = org
        task = asyncio.create_task(self._keep_ahead(org, demo), name=f"sandbox-process-ahead-{org}")
        self._ahead_tasks.add(task)
        task.add_done_callback(self._ahead_tasks.discard)

    async def _keep_ahead(self, org: str, demo: str) -> None:
        """Start ``org``'s process ahead of its open and discard it if none takes it."""
        try:
            await self.ensure(org, demo=demo)
            await asyncio.sleep(AHEAD_KEPT_S)
        except SupervisorError as exc:
            # One already taken is refused to its open by the same start; else the open starts one.
            log.warning("sandbox process for %s, started ahead, did not start: %s", org, exc)
        if self._ahead.get(demo) == org:
            del self._ahead[demo]
            await self.discard(org)

    def claim(self, demo: str) -> str | None:
        """The sandbox whose process was started ahead for an open of ``demo``, else the one kept
        for the next open, now that open's; None when there is neither."""
        ahead = self._ahead.pop(demo, None)
        if ahead is None and self._next in self._children:
            ahead, self._next = self._next, None
            self._start_next()
        return ahead

    def keep_next(self) -> None:
        """From now on keep a sandbox's process started for the next open, whichever its demo."""
        self._keeps_next = True
        self._start_next()

    def _start_next(self) -> None:
        """Start the process kept for the next open, unless there is one or it would take the last
        place."""
        from provisa.api.sandbox_tier import new_sandbox_org_id

        if not self._keeps_next or self._next is not None or len(self._children) + 1 >= self._max:
            return
        org = self._next = new_sandbox_org_id()
        self._kept.add(org)
        task = asyncio.create_task(self._until_kept(org), name=f"sandbox-process-next-{org}")
        self._ahead_tasks.add(task)
        task.add_done_callback(self._ahead_tasks.discard)

    async def _until_kept(self, org: str) -> None:
        try:
            await self.ensure(org, background=True)
        except SupervisorError as exc:
            # One already taken is refused to its open by the same start; else the next open
            # starts its own, and the one after has one kept again.
            log.warning(
                "sandbox process for %s, kept for the next open, did not start: %s", org, exc
            )
            if self._next == org:
                self._next = None

    def _enqueue(self, child: Child) -> None:
        """Queue ``child`` to start. Caller holds the lock."""
        self._queued += 1
        child.queued = self._queued
        child.queued_at = time.monotonic()
        child.started_at = None
        self._queue[child.org] = child

    async def _start_queued(self) -> None:
        """Start the next waiting children while fewer than the starts at once are starting.
        Caller holds the lock."""
        while len(self._starting) < self._starts_at_once and self._queue:
            child = min(self._queue.values(), key=_start_rank)
            del self._queue[child.org]
            self._starting.add(child.org)
            child.starting = True
            await self._spawn(child)
        if self._queue:
            log.warning(
                "sandbox processes waiting to start: %s (%d starting)",
                ", ".join(self.start_queue()),
                len(self._starting),
            )

    async def _release(self, child: Child, generation: int | None = None) -> None:
        """``child``'s start is over (ready, exited, stopped or past its ready limit): its place
        goes to the next waiting. With ``generation``, only that start's. Caller holds the lock."""
        if not child.starting or (generation is not None and generation != child.generation):
            return
        child.starting = False
        self._starting.discard(child.org)
        await self._start_queued()

    def _free_port(self) -> int:
        """The lowest port of the range no child of this supervisor holds -- a child being stopped
        included, until its process has exited -- and nothing else on the machine listens on.
        Caller holds the lock."""
        taken = {c.port for c in self._children.values()} | self._releasing
        for port in self._ports:
            if port not in taken and _bindable(port):
                return port
        raise SupervisorError(
            503,
            "sandbox.no_free_port",
            f"Every port of the sandbox processes' range {self._ports.start}-"
            f"{self._ports.stop - 1} is in use; try again shortly",
        )

    def pgwire_block(self, port: int) -> range:
        """The connector-server ports of the child on ``port``: the block at its port's place in
        the range. Disjoint from every other port's, and the same each time a child is started
        there."""
        if self._pgwire_ports is None:
            raise ValueError("this supervisor was given no connector-server range")
        slot = self._ports.index(port)
        first = self._pgwire_ports.start + slot * self._block
        return range(first, first + self._block)

    def note_use(self, org: str) -> None:
        """A request from outside the supervisor asked for ``org``'s child: a visitor's request
        through the UI server, or an open in a template's process starting its sandbox's."""
        now = self._clock()
        self._used_at = now
        child = self._children.get(org)
        if child is not None:
            child.used_at = now

    def started(self) -> datetime:
        """When this supervisor started: every sandbox opened since is this release's."""
        return datetime.fromtimestamp(self._started_at, UTC)

    def last_used(self) -> datetime:
        """When any child was last asked for, or this supervisor started."""
        return datetime.fromtimestamp(self._used_at, UTC)

    def open_sandboxes(self, demo: str) -> set[str]:
        """The sandboxes of ``demo`` open now: opened from its template and not yet closed or
        reaped, their processes running or stopped idle."""
        return {org for org, of in self._sandbox_demos.items() if of == demo}

    async def stop_idle(self, idle_s: float, *, prepared: Collection[str]) -> list[str]:
        """Stop each process not asked for in ``idle_s`` seconds; those stopped. A sandbox's, and
        a template's of a demo in ``prepared`` (its template ready, not being prepared) with no
        sandbox of it open (REQ-2006, amended 2026-12-08): opening the demo starts it again
        (:meth:`ensure`). The process designated for the tier's once-only work
        (:meth:`housekeeper`) is kept."""
        now = self._clock()
        keeper = self.housekeeper()
        idle = [
            org
            for org, child in self._children.items()
            if now - child.used_at >= idle_s
            and org != self._next
            and (not is_template_org(org) or self._template_idle(org, child, prepared, keeper))
        ]
        stopped = [org for org in idle if await self.stop(org)]
        for org in stopped:
            log.warning("sandbox process for %s idle for %ds; stopped", org, int(idle_s))
        self._start_next()  # where no place was left for it, or its start failed
        return stopped

    def _template_idle(
        self, org: str, child: Child, prepared: Collection[str], keeper: int | None
    ) -> bool:
        """Whether template ``org``'s process may be stopped idle: its template prepared, no
        sandbox of its demo open, and it is not the designated process."""
        demo = org[len(TEMPLATE_PREFIX) :]
        return (
            demo in prepared
            and child.ready.is_set()
            and child.port != keeper
            and not self.open_sandboxes(demo)
        )

    def housekeeper(self) -> int | None:
        """The port of the process designated for the tier's once-only work: the first ready
        template's, by org; None while no template's is ready."""
        ready = sorted(
            org for org, c in self._children.items() if is_template_org(org) and c.ready.is_set()
        )
        return None if not ready else self._children[ready[0]].port

    async def stop(self, org: str) -> bool:
        """Stop ``org``'s child; whether it had one."""
        async with self._lock:
            child = self._children.pop(org, None)
            if child is None:
                return False
            self._releasing.add(child.port)
            child.stopping = True
            self._queue.pop(org, None)
            await self._release(child)
        if child.prober is not None:
            child.prober.cancel()
        try:
            await _terminate(child.process)
            if child.monitor is not None:
                await child.monitor
        finally:
            async with self._lock:
                self._releasing.discard(child.port)
        log.warning("sandbox process for %s (port %d) stopped", org, child.port)
        return True

    def telemetry_folder(self, org: str) -> Path:
        """The folder ``org``'s child keeps its trace records in (``PROVISA_TELEMETRY_DIR``)."""
        if not (is_org_id(org) and is_sandbox_tier_org(org)):
            raise SupervisorError(
                400, "sandbox.not_sandbox_org", f"Org {org!r} is not served by the sandbox tier"
            )
        return self._telemetry_root / org

    async def discard(self, org: str) -> bool:
        """``org``'s sandbox is closed or reaped: its child is stopped and its telemetry folder
        deleted; whether it had a child."""
        folder = self.telemetry_folder(org)
        stopped = await self.stop(org)
        self._sandbox_demos.pop(org, None)
        if folder.exists():  # a folder of an earlier start of the tier, or none ever written
            shutil.rmtree(folder)
        self._kept.discard(org)
        self._start_next()
        return stopped

    def prune_telemetry(self, days: int, today: date) -> list[str]:
        """Remove each child's trace records of the days more than ``days`` days before
        ``today``, one whole day's folder at a time; the folders removed. Every org folder under
        the tier's is pruned, a stopped child's too: its records are kept with it otherwise."""
        # Here, not at the module's top: the supervisor's process keeps out of the observability
        # package's imports (pyarrow) until a pass prunes.
        from provisa.observability.native_traces import prune_days

        before = today - timedelta(days=days)
        removed: list[str] = []
        # The tier's folder is made by the first child's start (_spawn): a pass before it has
        # nothing to prune.
        if not self._telemetry_root.is_dir():
            return removed
        for org in sorted(self._telemetry_root.iterdir()):
            # A child's traces folder, as native_traces.traces_dir names it under the child's
            # PROVISA_TELEMETRY_DIR; prune_days passes over one not yet written.
            removed += prune_days(str(org / "parquet" / "traces"), before)
        return removed

    async def boot_tier(self, command: Sequence[str]) -> None:
        """Run the tier's deployment boot (``command``: :func:`boot_command`) to its end, once,
        before any child starts (REQ-2006, amended 2026-12-08): a process of the tier serving no
        one org, in the environment its children are started in. None of the children does that
        work at its start, so a child's start does not grow with the children running. A boot
        that fails stops the supervisor's start, naming its exit code."""
        if self._children:
            raise RuntimeError("The tier's deployment boot runs before any child starts")
        env = {**self._env, "PROVISA_SANDBOX_TIER": "true"}
        started = time.monotonic()
        process = await asyncio.create_subprocess_exec(*command, env=env)
        code = await process.wait()
        if code != 0:
            raise RuntimeError(f"The sandbox tier's deployment boot exited with {code}")
        log.warning("sandbox tier's deployment boot done in %.1fs", time.monotonic() - started)

    async def stop_all(self) -> None:
        for task in list(self._ahead_tasks):
            task.cancel()
        for org in list(self._children):
            await self.stop(org)

    async def _spawn(self, child: Child) -> None:
        from provisa.api.sandbox_tier import SANDBOX_DEMO_ENV

        folder = self.telemetry_folder(child.org)
        folder.mkdir(parents=True, exist_ok=True)
        env = {
            **self._env,
            # glibc's malloc keeps up to eight arenas per core, one per thread that contends: a
            # child's request, engine and loader threads each grow one and free little of it
            # back, so on the sandbox VM (8 vCPUs, ~40 children) the arenas, not the objects in
            # them, set much of a child's resident memory. Two serve a single-org process.
            "MALLOC_ARENA_MAX": str(CHILD_MALLOC_ARENAS),
            "PROVISA_SANDBOX_TIER": "true",
            "PROVISA_SANDBOX_ORG": child.org,
            "PROVISA_TELEMETRY_DIR": str(folder),
            CHILD_POOL_ENV: str(self.pg_pool),
        }
        if self._pgwire_ports is not None:
            # Here, not at the module's top: the supervisor never runs a connector server, and
            # its process keeps out of the federation package's imports.
            from provisa.federation.pgwire_replica import PORTS_ENV

            env[PORTS_ENV] = ",".join(str(p) for p in self.pgwire_block(child.port))
        if child.org in self._sandbox_demos:
            # A sandbox's process started ahead of its open has no record to read its demo from.
            env[SANDBOX_DEMO_ENV] = self._sandbox_demos[child.org]
        elif child.org in self._kept:
            env[SANDBOX_DEMO_ENV] = ""  # no demo yet: its open names it
        child.ready.clear()
        child.generation += 1
        child.started_at = time.monotonic()
        child.waited_s = child.started_at - child.queued_at
        child.process = await asyncio.create_subprocess_exec(
            *self._command(child.org, child.port), env=env
        )
        log.warning(
            "sandbox process for %s started on port %d (pid %d)",
            child.org,
            child.port,
            child.process.pid,
        )
        child.monitor = asyncio.create_task(self._watch(child), name=f"sandbox-process-{child.org}")
        child.prober = asyncio.create_task(
            self._until_ready(child, child.process, child.generation),
            name=f"sandbox-process-ready-{child.org}",
        )

    async def _until_ready(
        self, child: Child, process: asyncio.subprocess.Process, generation: int
    ) -> None:
        """Probe the process of ``child``'s start ``generation`` until it is ready or exits. Its
        start is released when it is ready, when it exits (:meth:`_watch` queues it again), or at
        its ready limit: a process that never answers holds no start past it, and is still
        probed, so it is seen ready if it ever answers."""
        assert child.started_at is not None
        limit = child.started_at + self._ready_timeout
        try:
            while process.returncode is None and not child.stopping:
                if await self._probe(child.port):
                    if generation == child.generation and child.started_at is not None:
                        child.start_s = time.monotonic() - child.started_at
                        self._start_times.append(child.start_s)
                        child.ready_at = self._clock()
                        log.warning(
                            "sandbox process for %s ready: waited %.1fs to start, started in %.1fs",
                            child.org,
                            child.waited_s,
                            child.start_s,
                        )
                    child.ready.set()
                    child.failures = 0
                    return
                if child.starting and time.monotonic() >= limit:
                    log.error(
                        "sandbox process for %s (port %d) not ready %ds after its start; its "
                        "start goes to the next waiting",
                        child.org,
                        child.port,
                        int(self._ready_timeout),
                    )
                    async with self._lock:
                        await self._release(child, generation)
                await asyncio.sleep(_READY_POLL_S)
        finally:
            if not child.stopping:
                async with self._lock:
                    await self._release(child, generation)

    async def _wait_ready(self, child: Child) -> None:
        """Wait for ``child`` to be ready: up to :data:`READY_TIMEOUT_S` from its start, or from
        this call when it started before -- never counting its wait in the start queue."""
        called = time.monotonic()
        while not child.ready.is_set():
            if self._children.get(child.org) is not child:
                raise _gave_up(child)
            started = child.started_at
            if (
                started is not None
                and time.monotonic() >= max(called, started) + self._ready_timeout
            ):
                raise SupervisorError(
                    504,
                    "sandbox.process_not_ready",
                    f"The sandbox process for {child.org!r} did not become ready in "
                    f"{self._ready_timeout:.0f}s",
                )
            await asyncio.sleep(_READY_POLL_S)

    async def _watch(self, child: Child) -> None:
        """Start ``child`` again when it exits unasked, after :func:`restart_delay`, until it has
        failed ``MAX_RESTARTS`` times in a row without becoming ready."""
        assert child.process is not None
        code = await child.process.wait()
        if child.stopping:
            return
        child.exit_code = code
        if not child.ready.is_set():
            child.failures += 1
        log.error(
            "sandbox process for %s (port %d) exited with %d (%d in a row before ready)",
            child.org,
            child.port,
            code,
            child.failures,
        )
        if 0 < child.failures < MAX_RESTARTS:
            # Outside the lock: the other children are started and stopped meanwhile.
            await asyncio.sleep(restart_delay(child.failures, self._restart_backoff))
            if child.stopping:
                return
        async with self._lock:
            if self._children.get(child.org) is not child:
                return
            await self._release(child)
            if child.failures >= MAX_RESTARTS:
                del self._children[child.org]
                if self._next == child.org:
                    self._next = None
                log.error(
                    "sandbox process for %s failed %d times before ready; left stopped",
                    child.org,
                    child.failures,
                )
                return
            self._enqueue(child)
            await self._start_queued()


def _start_rank(child: Child) -> tuple[bool, int]:
    """A waiting child's place in the start queue: those a request asked for first, then the
    templates' order's, each in the order queued."""
    return (not child.urgent, child.queued)


def restart_delay(failures: int, base_s: float) -> float:
    """The wait before a child that has exited ``failures`` times in a row before it was ready is
    started again: ``base_s`` doubled with each exit after the first, up to
    :data:`RESTART_BACKOFF_MAX_S`. A child that exited once it was ready (``failures`` 0) is
    started again at once."""
    if failures == 0:
        return 0.0
    return min(base_s * 2 ** (failures - 1), RESTART_BACKOFF_MAX_S)


def _gave_up(child: Child) -> SupervisorError:
    """Why a call waiting for ``child`` gets no process: it exited ``MAX_RESTARTS`` times in a row
    before it was ready and was left stopped, or it was stopped (:meth:`Supervisor.stop`: its
    sandbox closed or reaped) while the call waited."""
    if child.failures >= MAX_RESTARTS:
        return SupervisorError(
            502,
            "sandbox.process_failed",
            f"The sandbox process for {child.org!r} exited {child.failures} times in a row "
            f"before it was ready, the last time with exit code {child.exit_code}",
        )
    return SupervisorError(
        409,
        "sandbox.process_stopped",
        f"The sandbox process for {child.org!r} was stopped before it was ready: its sandbox was "
        "closed or reaped meanwhile",
    )


def _bindable(port: int) -> bool:
    """Whether a child could bind ``port`` now: as uvicorn binds (``SO_REUSEADDR``, so a closed
    connection's TIME_WAIT does not hold it), on every address and on the loopback. On Linux the
    first fails for a listener on any address; on macOS a listener on the loopback is seen only
    by the second."""
    for host in ("", "127.0.0.1"):
        with socket.socket() as probe:
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                probe.bind((host, port))
            except OSError:
                return False
    return True


async def _terminate(process: asyncio.subprocess.Process | None) -> None:
    if process is None or process.returncode is not None:
        return
    process.terminate()
    try:
        await asyncio.wait_for(process.wait(), STOP_GRACE_S)
    except TimeoutError:
        process.kill()
        await process.wait()


class Housekeeping:
    """The tier's once-only work under process-per-sandbox: each pass stops the sandboxes'
    processes idle past ``idle_s()``, removes the children's trace records older than
    ``telemetry_days()`` days (:meth:`Supervisor.prune_telemetry`), then has the designated process (:meth:`Supervisor.housekeeper`)
    reap the sandboxes past their expiry or of an earlier release and suspend the VM when the tier
    is idle, given when any child was last asked for and whether templates are being prepared."""

    def __init__(
        self,
        supervisor: Supervisor,
        *,
        idle_s: Callable[[], float],
        busy: Callable[[], bool],
        prepared: Callable[[], Collection[str]],
        housekeep: Callable[[int, dict], Awaitable[dict]],
        telemetry_days: Callable[[], int],
        today: Callable[[], date] = lambda: datetime.now(UTC).date(),
    ) -> None:
        """``idle_s``: the sandbox idle limit, read at each pass. ``busy``: whether templates are
        being prepared or wait to be. ``housekeep``: post the pass's body to the process on a port.
        ``telemetry_days``: the trace records' retention in days, read at each pass.
        ``prepared``: the demos whose templates are ready (TemplateOrder.ready), read at each
        pass: only their processes may be stopped idle. ``today``:
        the UTC date a trace record's day folder is named by (ops_schema.trace_row)."""
        self._supervisor = supervisor
        self._idle_s = idle_s
        self._busy = busy
        self._prepared = prepared
        self._housekeep = housekeep
        self._telemetry_days = telemetry_days
        self._today = today

    async def step(self) -> dict | None:
        """One pass; the designated process's answer, None when no process is designated."""
        await self._supervisor.stop_idle(self._idle_s(), prepared=self._prepared())
        pruned = await asyncio.to_thread(
            self._supervisor.prune_telemetry, self._telemetry_days(), self._today()
        )
        if pruned:
            log.warning("removed %d day folders of the sandbox tier's trace records", len(pruned))
        port = self._supervisor.housekeeper()
        if port is None:
            log.warning("no demo template's process is ready; the tier's reaper waits for one")
            return None
        body = {
            "last_used": self._supervisor.last_used().isoformat(),
            "busy": self._busy(),
            # The release's reap spares every sandbox opened since: it runs a minute and more
            # after the tier started, while visitors may be opening sandboxes.
            "started": self._supervisor.started().isoformat(),
        }
        return await self._housekeep(port, body)

    async def run(self, every_s: float = HOUSEKEEP_S) -> None:
        while True:
            await asyncio.sleep(every_s)
            try:
                await self.step()
            except Exception:  # allow-ble: one failed pass (a child restarting, the control plane away) is logged with its cause and the next pass runs it again, as the single tier process's scheduled jobs did
                log.exception("the sandbox tier's housekeeping pass failed")


# ── the deployment's supervisor ───────────────────────────────────────────────


def _range_from_env(name: str) -> range:
    """``name``: ``first-last``, inclusive."""
    first, last = (int(part) for part in os.environ[name].split("-", 1))
    return range(first, last + 1)


def _ports_from_env() -> range:
    """``PROVISA_SANDBOX_PORTS``, published by the sandbox compose."""
    return _range_from_env("PROVISA_SANDBOX_PORTS")


def starts_at_once_from_env() -> int:
    """How many children may be starting at a time (:data:`STARTS_ENV`): a count, or ``cpus``,
    the CPUs this process may run on -- a child's start (its interpreter and imports) is CPU-bound,
    and more at once than there are CPUs only slows every one of them."""
    value = os.environ[STARTS_ENV]
    if value == STARTS_CPUS:
        return machine_cpus()
    count = int(value)
    if count < 1:
        raise ValueError(f"{STARTS_ENV} is a count of at least 1 or {STARTS_CPUS!r}, not {value!r}")
    return count


def machine_cpus() -> int:
    """The CPUs this process may run on: its affinity where the OS has one (Linux, a container's
    cpuset), else the machine's."""
    if sys.platform == "linux":
        return len(os.sched_getaffinity(0))
    count = os.cpu_count()
    if count is None:
        raise RuntimeError("the machine's CPU count cannot be read")
    return count


def _tls() -> tuple[str, str] | None:
    """The children's certificate and key (``PROVISA_SANDBOX_TLS_CERT``/``_KEY``), both or none."""
    cert = os.environ.get("PROVISA_SANDBOX_TLS_CERT")
    key = os.environ.get("PROVISA_SANDBOX_TLS_KEY")
    if (cert is None) != (key is None):
        raise ValueError("PROVISA_SANDBOX_TLS_CERT and PROVISA_SANDBOX_TLS_KEY are set together")
    return None if cert is None or key is None else (cert, key)


def uvicorn_command(org: str, port: int) -> list[str]:
    """A child: the API, one worker, on ``port`` (the supervisor's TLS files, if any)."""
    del org  # the child's org is its environment's (PROVISA_SANDBOX_ORG)
    # The address the children listen on (PROVISA_SANDBOX_CHILD_HOST): the sandbox compose's,
    # where the UI server on the other machine reaches the published ports.
    host = os.environ["PROVISA_SANDBOX_CHILD_HOST"]
    argv = [sys.executable, "-m", "uvicorn", "main:app", "--host", host, "--port", str(port)]
    argv += ["--timeout-keep-alive", "620", "--workers", "1"]
    argv += ["--timeout-graceful-shutdown", str(_REQUESTS_END_S)]
    tls = _tls()
    if tls is not None:
        argv += ["--ssl-certfile", tls[0], "--ssl-keyfile", tls[1]]
    return argv


def boot_command() -> list[str]:
    """The tier's deployment boot (provisa/api/sandbox_tier_boot.py), run once by
    :meth:`Supervisor.boot_tier` at the supervisor's start."""
    return [sys.executable, "-m", "provisa.api.sandbox_tier_boot"]


def child_url(port: int) -> str:
    """The child on ``port``, as a process on the sandbox machine reaches it: on the loopback, with
    the supervisor's TLS when it has any."""
    return f"{'http' if _tls() is None else 'https'}://127.0.0.1:{port}"


def child_verify() -> bool:
    """How a child's certificate is checked on the loopback: not at all (it names the sandbox
    host, not 127.0.0.1); plain HTTP has none."""
    return _tls() is None


async def live_probe(port: int) -> bool:
    """Whether the child on ``port`` answers ``/live`` (its startup has run)."""
    try:
        async with httpx.AsyncClient(verify=child_verify(), timeout=3.0) as client:
            return (await client.get(f"{child_url(port)}/live")).status_code == 200
    except httpx.HTTPError:
        return False


def admit_org(org: str) -> str | None:
    """A template's process is started for a published demo's template only, and a sandbox's
    for an id as the tier mints them (sandbox_tier.new_sandbox_org_id): a request naming any
    other id starts nothing."""
    from provisa.api.sandbox_tier import is_minted_sandbox, is_template_org
    from provisa.core.org_ids import TEMPLATE_PREFIX

    if is_template_org(org):
        from provisa.api.demo_templates import published_demos

        demo = org[len(TEMPLATE_PREFIX) :]
        return None if demo in published_demos() else f"No published demo is named {demo!r}"
    return None if is_minted_sandbox(org) else f"Org {org!r} is not a demo sandbox's id"


async def _template_call(
    method: str, port: int, path: str, key: str, body: dict | None = None, timeout: float = 10.0
) -> dict:
    """``method`` ``path`` of the template process on ``port``, with the children's key."""
    from provisa.api.sandbox_process import KEY_HEADER

    async with httpx.AsyncClient(verify=child_verify(), timeout=timeout) as client:
        answer = await client.request(
            method, f"{child_url(port)}{path}", headers={KEY_HEADER: key}, json=body
        )
    answer.raise_for_status()
    return answer.json()


def template_order(supervisor: Supervisor, at_once: int) -> TemplateOrder:
    """The order the published demos' templates are prepared in, each by its process of
    ``supervisor``'s, ``at_once`` at a time."""
    from provisa.api.demo_templates import published_demos
    from provisa.api.sandbox_process import PREPARE_PATH, TEMPLATE_PATH

    async def _start(org: str) -> int:
        return (await supervisor.ensure(org, background=True)).port

    async def _grant(port: int) -> dict:
        return await _template_call("POST", port, PREPARE_PATH, supervisor.key)

    async def _report(port: int) -> dict:
        return await _template_call("GET", port, TEMPLATE_PATH, supervisor.key)

    return TemplateOrder(
        demos=lambda: published_demos().values(),
        children=supervisor.ports,
        start=_start,
        stop=supervisor.stop,
        grant=_grant,
        report=_report,
        at_once=at_once,
    )


def housekeeping(supervisor: Supervisor, order: TemplateOrder) -> Housekeeping:
    """The tier's once-only work, in the process ``supervisor`` designates, with the sandbox idle
    limit as stored (:func:`bind_stored_settings`)."""
    from provisa.api.sandbox_process import HOUSEKEEP_PATH

    async def _post(port: int, body: dict) -> dict:
        # A pass reaps sandboxes one by one: longer than a report's call.
        return await _template_call(
            "POST", port, HOUSEKEEP_PATH, supervisor.key, body, timeout=HOUSEKEEP_S * 5
        )

    return Housekeeping(
        supervisor,
        idle_s=_stored_idle_ttl,
        busy=order.busy,
        prepared=order.ready,
        housekeep=_post,
        telemetry_days=_stored_telemetry_days,
    )


async def bind_stored_settings(platform_url: str, org_id: str) -> None:
    """Bring the tier's platform control plane at ``platform_url`` up, as every other process of
    the deployment does (provisa/api/startup_seed.py: ``bring_up_platform``, which lays its
    registry out when no process has yet), and read the operator's stored settings (the settings
    page's) from it (provisa/core/deployment_settings.py). The supervisor writes no setting."""
    from provisa.core import deployment_settings
    from provisa.core.control_plane import bring_up_platform
    from provisa.core.database import create_engine_from_url
    from provisa.observability.redaction_otel import install_on_every_handler

    install_on_every_handler()  # REQ-2087: what this process logs, as the server's
    engine = create_engine_from_url(platform_url, pool_size=1, max_overflow=0)
    deployment_settings.bind(await bring_up_platform(engine, org_id=org_id))


def _stored_idle_ttl() -> float:
    """``sandbox.idle_ttl`` as stored now: a live setting, its rows read again at each pass."""
    from provisa.core import deployment_settings, settings_registry

    deployment_settings.reload()
    return float(settings_registry.value("sandbox.idle_ttl"))


def _stored_telemetry_days() -> int:
    """``sandbox.telemetry_retention_days`` as stored now: a live setting, read at each pass."""
    from provisa.core import deployment_settings, settings_registry

    deployment_settings.reload()
    return int(settings_registry.value("sandbox.telemetry_retention_days"))


#: The tier's work beside serving, made at the app's start: the templates' order and the tier's
#: once-only work.
Tier = Callable[[], Awaitable[tuple[TemplateOrder, Housekeeping]]]


def build_app(supervisor: Supervisor, tier: Tier | None = None) -> Starlette:
    """The supervisor's HTTP surface, for the UI server and the tier's own processes; with
    ``tier``, made at the app's start before it serves, the templates' preparation in their order
    and the tier's once-only work (each run for the app's life)."""
    made: dict[str, TemplateOrder] = {}

    async def live(_request: Request) -> Response:
        return JSONResponse({"status": "ok"})

    async def routes(_request: Request) -> Response:
        return JSONResponse(supervisor.routes())

    async def ensure(request: Request) -> Response:
        org = request.path_params["org"]
        demo = request.query_params.get("demo")
        order = made.get("order")
        if order is not None and is_template_org(org):
            # A visitor's request reaches the demo's template: it is prepared next among those
            # waiting (its process, started now, waits for its turn).
            order.prefer(org[len(TEMPLATE_PREFIX) :])
        if is_template_org(org) and request.query_params.get("opening") is not None:
            supervisor.start_ahead(org[len(TEMPLATE_PREFIX) :])
        try:
            child = await supervisor.ensure(org, demo=demo)
            supervisor.note_use(org)
        except SupervisorError as exc:
            return JSONResponse(
                {"detail": str(exc), "code": exc.code, "params": {"org": org}},
                status_code=exc.status,
            )
        answer = {
            "org": org,
            "port": child.port,
            "pid": child.pid,
            "start": supervisor.start_record(org),
        }
        if demo is not None:
            # REQ-2006: a sandbox's open logs how its demo's template's process came up too.
            answer["template_start"] = supervisor.start_record(f"{TEMPLATE_PREFIX}{demo}")
        return JSONResponse(answer)

    async def child(request: Request) -> Response:
        """An org's child as it is now, its place in the start queue among it and, a demo's
        template waiting for its turn to be prepared, its place in that line (``turn``); starts
        nothing."""
        org = request.path_params["org"]
        state = supervisor.child_state(org)
        if state is None:
            return JSONResponse(
                {
                    "detail": f"Org {org!r} has no sandbox process",
                    "code": "sandbox.no_process",
                    "params": {"org": org},
                },
                status_code=404,
            )
        order = made.get("order")
        turn = None
        if order is not None and is_template_org(org):
            turn = order.place(org[len(TEMPLATE_PREFIX) :])
        return JSONResponse({**state, "turn": turn})

    async def claim(request: Request) -> Response:
        """The sandbox whose process was started ahead for this demo's open (``org``), if any."""
        return JSONResponse({"org": supervisor.claim(request.path_params["demo"])})

    async def discard(request: Request) -> Response:
        org = request.path_params["org"]
        try:
            stopped = await supervisor.discard(org)
        except SupervisorError as exc:
            return JSONResponse(
                {"detail": str(exc), "code": exc.code, "params": {"org": org}},
                status_code=exc.status,
            )
        return JSONResponse({"org": org, "stopped": stopped})

    @contextlib.asynccontextmanager
    async def lifespan(_app: Starlette) -> AsyncIterator[None]:
        running = []
        if tier is not None:
            order, keeping = await tier()
            made["order"] = order
            supervisor.keep_next()
            running.append(asyncio.create_task(order.run(), name="the demo templates' order"))
            running.append(asyncio.create_task(keeping.run(), name="the tier's housekeeping"))
        for task in running:
            task.add_done_callback(_order_ended)
        yield
        for task in running:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        await supervisor.stop_all()

    return Starlette(
        routes=[
            Route("/live", live),
            Route("/routes", routes),
            Route("/children/{org}", child, methods=["GET"]),
            Route("/children/{org}", ensure, methods=["PUT"]),
            Route("/children/{org}", discard, methods=["DELETE"]),
            Route("/ahead/{demo}", claim, methods=["POST"]),
        ],
        lifespan=lifespan,
    )


def _order_ended(task: asyncio.Task) -> None:
    """The templates' order and the housekeeping stop only with the supervisor: anything else is
    said, with why."""
    if not task.cancelled() and task.exception() is not None:
        log.error("%s stopped", task.get_name(), exc_info=task.exception())


def deployment_app() -> Starlette:
    """The sandbox machine's supervisor, from its environment: ``uvicorn
    provisa.sandbox_supervisor:deployment_app --factory``."""
    from provisa.core import process_region, settings_registry
    from provisa.core.config_loader import load_control_plane, read_config_with_includes
    from provisa.core.config_location import config_path_str

    supervisor = Supervisor(
        uvicorn_command,
        _ports_from_env(),
        live_probe,
        admit=admit_org,
        max_children=int(os.environ["PROVISA_SANDBOX_MAX_PROCESSES"]),
        telemetry_root=Path(os.environ["PROVISA_TELEMETRY_DIR"]),
        pg_connections=int(os.environ[BUDGET_ENV]),
        starts_at_once=starts_at_once_from_env(),
        pgwire_ports=_range_from_env(PGWIRE_RANGE_ENV),
    )

    async def tier() -> tuple[TemplateOrder, Housekeeping]:
        # The settings page's values, as the tier's processes read them (REQ-1913: every operator
        # setting is honoured from its UI), from the plane once it is up: uvicorn calls this
        # factory inside its event loop, so the plane is brought up at the app's start.
        # REQ-2006 (amended 2026-12-08): the deployment boot, once for the tier, before any
        # child starts; no child does it.
        await supervisor.boot_tier(boot_command())
        # The launch its children run in (``_spawn``): the id of a sandbox whose process is
        # started ahead of its open is minted here, and names the node's region (REQ-2068).
        # With no config file the launch declares nothing, as a child's reads it (api/app.py).
        config = Path(config_path_str())
        process_region.bind_from_environment(
            read_config_with_includes(config) if config.exists() else {}
        )
        plane = load_control_plane(config)
        await bind_stored_settings(plane.resolved_platform_url(), plane.resolved_org_id())
        at_once = int(settings_registry.value("sandbox.template_builds_at_once"))
        order = template_order(supervisor, at_once)
        return order, housekeeping(supervisor, order)

    return build_app(supervisor, tier)
