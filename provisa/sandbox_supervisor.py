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

- **Start.** On the first ``PUT /children/<org>``: the lowest free port of the range, the child
  started there, and the call answered once the child's ``/live`` answers (its startup has run).
  Concurrent calls for one org wait on the same start: never two processes for one org.
- **Stop.** ``DELETE /children/<org>``: on a sandbox's close or reap, before its folder and file are
  deleted.
- **Crash.** A child that exits without being stopped is started again on its port; one that exits
  ``MAX_RESTARTS`` times in a row without becoming ready is left stopped, and the next call for it
  is refused with its exit code.
- **Templates.** The demos' templates are prepared in the tier's order,
  ``sandbox.template_builds_at_once`` at a time, each by its own process, which this supervisor
  starts when its turn comes (provisa/sandbox_template_order.py).
- **Memory.** Each child is a full API process: about 350-450 MB RSS idle with one org's runtime
  built, a template's more while it lands. ``PROVISA_SANDBOX_MAX_PROCESSES`` bounds how many run at
  once; past it a call is refused (503), as an open past ``sandbox.max_concurrent`` is.
"""

# Requirements: REQ-2006

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import secrets
import sys
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from dataclasses import dataclass, field

import httpx
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from provisa.core.org_ids import TEMPLATE_PREFIX, is_sandbox_tier_org, is_template_org
from provisa.sandbox_template_order import TemplateOrder

log = logging.getLogger(__name__)

#: Consecutive exits before a child is ready, after which it is left stopped.
MAX_RESTARTS = 5
#: How long a child may take from its start to its ``/live`` answering: a template's first build
#: starts its demo's stores and lands nothing yet, so its startup is the API's own (~60 s on the
#: sandbox VM, cold).
READY_TIMEOUT_S = 240.0
_READY_POLL_S = 0.5
#: How long a stopped child is given to exit after SIGTERM before it is killed.
STOP_GRACE_S = 20.0
#: The key the children of one supervisor prove themselves to each other with: a template's
#: process asks a sandbox's own to finish its open (provisa/api/sandbox_process.py). Minted by the
#: supervisor at its start and given to every child it starts, so no request from outside the
#: sandbox machine carries it.
OPEN_KEY_ENV = "PROVISA_SANDBOX_OPEN_KEY"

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
        ready_timeout_s: float = READY_TIMEOUT_S,
        env: dict[str, str] | None = None,
    ) -> None:
        if max_children > len(ports):
            raise ValueError(
                f"{max_children} children need {max_children} ports; the range has {len(ports)}"
            )
        self._command = command
        self._ports = ports
        self._probe = probe
        self._admit = admit
        self._max = max_children
        self._ready_timeout = ready_timeout_s
        self._env = dict(os.environ if env is None else env)
        self._env[OPEN_KEY_ENV] = secrets.token_urlsafe(32)
        self._children: dict[str, Child] = {}
        self._lock = asyncio.Lock()

    @property
    def key(self) -> str:
        """The key its children prove themselves with (:data:`OPEN_KEY_ENV`)."""
        return self._env[OPEN_KEY_ENV]

    def ports(self) -> dict[str, int]:
        """Each org with a child, ready or not, and its port."""
        return {org: c.port for org, c in self._children.items()}

    def routes(self) -> dict[str, dict[str, int | None | bool]]:
        """Each org with a child, its port, pid and readiness."""
        return {
            org: {"port": c.port, "pid": c.pid, "ready": c.ready.is_set()}
            for org, c in self._children.items()
        }

    async def ensure(self, org: str) -> Child:
        """The ready child serving ``org``, started if it has none."""
        if not is_sandbox_tier_org(org):
            raise SupervisorError(
                400, "sandbox.not_sandbox_org", f"Org {org!r} is not served by the sandbox tier"
            )
        refused = self._admit(org)
        if refused is not None:
            raise SupervisorError(404, "sandbox.unknown_org", refused)
        async with self._lock:
            child = self._children.get(org)
            if child is None:
                if len(self._children) >= self._max:
                    raise SupervisorError(
                        503,
                        "sandbox.at_capacity",
                        f"Every sandbox process is in use ({self._max}); try again shortly",
                    )
                taken = {c.port for c in self._children.values()}
                port = next(p for p in self._ports if p not in taken)
                child = Child(org=org, port=port)
                self._children[org] = child
                await self._spawn(child)
        await self._wait_ready(child)
        return child

    async def stop(self, org: str) -> bool:
        """Stop ``org``'s child; whether it had one."""
        async with self._lock:
            child = self._children.pop(org, None)
        if child is None:
            return False
        child.stopping = True
        await _terminate(child.process)
        if child.monitor is not None:
            await child.monitor
        log.warning("sandbox process for %s (port %d) stopped", org, child.port)
        return True

    async def stop_all(self) -> None:
        for org in list(self._children):
            await self.stop(org)

    async def _spawn(self, child: Child) -> None:
        env = {**self._env, "PROVISA_SANDBOX_TIER": "true", "PROVISA_SANDBOX_ORG": child.org}
        child.ready.clear()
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

    async def _wait_ready(self, child: Child) -> None:
        deadline = time.monotonic() + self._ready_timeout
        while not child.ready.is_set():
            if self._children.get(child.org) is not child:
                raise _gave_up(child)
            if time.monotonic() >= deadline:
                raise SupervisorError(
                    504,
                    "sandbox.process_not_ready",
                    f"The sandbox process for {child.org!r} did not become ready in "
                    f"{self._ready_timeout:.0f}s",
                )
            if child.process is not None and child.process.returncode is None:
                if await self._probe(child.port):
                    child.ready.set()
                    child.failures = 0
                    break
            await asyncio.sleep(_READY_POLL_S)

    async def _watch(self, child: Child) -> None:
        """Start ``child`` again when it exits unasked, until it has failed ``MAX_RESTARTS``
        times in a row without becoming ready."""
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
        async with self._lock:
            if self._children.get(child.org) is not child:
                return
            if child.failures >= MAX_RESTARTS:
                del self._children[child.org]
                log.error(
                    "sandbox process for %s failed %d times before ready; left stopped",
                    child.org,
                    child.failures,
                )
                return
            await self._spawn(child)


def _gave_up(child: Child) -> SupervisorError:
    return SupervisorError(
        502,
        "sandbox.process_failed",
        f"The sandbox process for {child.org!r} exited with {child.exit_code} "
        f"{child.failures} times before it was ready",
    )


async def _terminate(process: asyncio.subprocess.Process | None) -> None:
    if process is None or process.returncode is not None:
        return
    process.terminate()
    try:
        await asyncio.wait_for(process.wait(), STOP_GRACE_S)
    except TimeoutError:
        process.kill()
        await process.wait()


# ── the deployment's supervisor ───────────────────────────────────────────────


def _ports_from_env() -> range:
    """``PROVISA_SANDBOX_PORTS``: ``first-last``, inclusive, published by the sandbox compose."""
    raw = os.environ["PROVISA_SANDBOX_PORTS"]
    first, last = (int(part) for part in raw.split("-", 1))
    return range(first, last + 1)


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
    tls = _tls()
    if tls is not None:
        argv += ["--ssl-certfile", tls[0], "--ssl-keyfile", tls[1]]
    return argv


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


async def _template_call(method: str, port: int, path: str, key: str) -> dict:
    """``method`` ``path`` of the template process on ``port``, with the children's key."""
    from provisa.api.sandbox_process import KEY_HEADER

    async with httpx.AsyncClient(verify=child_verify(), timeout=10.0) as client:
        answer = await client.request(method, f"{child_url(port)}{path}", headers={KEY_HEADER: key})
    answer.raise_for_status()
    return answer.json()


def template_order(supervisor: Supervisor, at_once: int) -> TemplateOrder:
    """The order the published demos' templates are prepared in, each by its process of
    ``supervisor``'s, ``at_once`` at a time."""
    from provisa.api.demo_templates import published_demos
    from provisa.api.sandbox_process import PREPARE_PATH, TEMPLATE_PATH

    async def _start(org: str) -> int:
        return (await supervisor.ensure(org)).port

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


def build_app(supervisor: Supervisor, order: TemplateOrder | None = None) -> Starlette:
    """The supervisor's HTTP surface, for the UI server and the tier's own processes; with
    ``order``, the templates' preparation in that order (run for the app's life)."""

    async def live(_request: Request) -> Response:
        return JSONResponse({"status": "ok"})

    async def routes(_request: Request) -> Response:
        return JSONResponse(supervisor.routes())

    async def ensure(request: Request) -> Response:
        org = request.path_params["org"]
        if order is not None and is_template_org(org):
            # A visitor's request reaches the demo's template: it is prepared next among those
            # waiting (its process, started now, waits for its turn).
            order.prefer(org[len(TEMPLATE_PREFIX) :])
        try:
            child = await supervisor.ensure(org)
        except SupervisorError as exc:
            return JSONResponse(
                {"detail": str(exc), "code": exc.code, "params": {"org": org}},
                status_code=exc.status,
            )
        return JSONResponse({"org": org, "port": child.port, "pid": child.pid})

    async def stop(request: Request) -> Response:
        org = request.path_params["org"]
        return JSONResponse({"org": org, "stopped": await supervisor.stop(org)})

    @contextlib.asynccontextmanager
    async def lifespan(_app: Starlette) -> AsyncIterator[None]:
        preparing = None if order is None else asyncio.create_task(order.run())
        if preparing is not None:
            preparing.add_done_callback(_order_ended)
        yield
        if preparing is not None:
            preparing.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await preparing
        await supervisor.stop_all()

    return Starlette(
        routes=[
            Route("/live", live),
            Route("/routes", routes),
            Route("/children/{org}", ensure, methods=["PUT"]),
            Route("/children/{org}", stop, methods=["DELETE"]),
        ],
        lifespan=lifespan,
    )


def _order_ended(task: asyncio.Task) -> None:
    """The templates' order stops only with the supervisor: anything else is said, with why."""
    if not task.cancelled() and task.exception() is not None:
        log.error("the demo templates' order stopped", exc_info=task.exception())


def deployment_app() -> Starlette:
    """The sandbox machine's supervisor, from its environment: ``uvicorn
    provisa.sandbox_supervisor:deployment_app --factory``."""
    from provisa.core import settings_registry

    supervisor = Supervisor(
        uvicorn_command,
        _ports_from_env(),
        live_probe,
        admit=admit_org,
        max_children=int(os.environ["PROVISA_SANDBOX_MAX_PROCESSES"]),
    )
    at_once = int(settings_registry.value("sandbox.template_builds_at_once"))
    return build_app(supervisor, template_order(supervisor, at_once))
