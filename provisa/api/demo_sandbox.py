# Copyright (c) 2026 Kenneth Stott
# Canary: 219dd772-5a21-4f45-ade3-aaa960aeb834
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Opening, keeping and reaping demo sandboxes (REQ-2006).

A demo sandbox is an org of its own (``sbx<hex>``), opened from the live demos page as a copy of
its demo's template org (demo_templates.py), on the sandbox tier (sandbox_tier.py):

- its model is the template's, cloned schema to schema (env_copy.clone_model), with every source's
  connection carried as it is, so it reads the demo's shared sources, which take no writes;
- its data is the template's replicas, copied from the template's DuckDB file into its own
  (materialize_broker.copy_schema) and recorded as built for its own store, so nothing of the demo
  is seeded at a visitor's request;
- its visitor is a user minted for it, holding the ``sandbox`` role (REQ-1597: org_admin's rights
  but environments and user management) and a personal access token (REQ-1263) the browser keeps
  (REQ-1035 rejected anonymous identity-provider sign-in: the visitor needs no account).

How many sandboxes may be open at once is ``sandbox.max_concurrent``; past it, a visitor is asked
to try again shortly. A sandbox no request has reached for ``sandbox.idle_ttl`` seconds is deleted
whole -- its org, its folder and its file, its engine, and its visitor's token. A visitor's
sandbox whose tab said it was closing, and that no request has reached since for
``CLOSE_GRACE_S``, is deleted the same way (REQ-2065).
"""

# Requirements: REQ-2006, REQ-1597, REQ-1263, REQ-1035, REQ-1600, REQ-2049, REQ-2065

from __future__ import annotations

import asyncio
import concurrent.futures
import contextlib
import logging
import contextvars
from functools import partial
import threading
import time
import shutil
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import delete, func, insert, select, update

from provisa.api.demo_templates import PublishedDemo, serve_ready, published_demo
from provisa.api.errors import ApiError
from provisa.api.sandbox_process import supervised
from provisa.api.sandbox_tier import new_sandbox_org_id
from provisa.core import model_change, request_deadline, settings_registry, step_clock
from provisa.core.schema_admin import demo_sandboxes, ended_sandboxes, orgs, user_profiles

log = logging.getLogger(__name__)

VISITOR = "visitor"
NAMED = "named"
#: The role a sandbox's person holds (provisa/core/db.py, REQ-1597).
SANDBOX_ROLE = "sandbox"
_TOKEN_NAME = "Demo sandbox"

# The count's protection: two visitors arriving at once cannot both take the last place. Every
# request runs on a thread and event loop of its own, so an asyncio lock (bound to one loop) cannot
# serialize them; the control plane's advisory lock does, across threads and processes alike.
_OPENING_LOCK_KEY = 7351
#: How long an open waits for its demo's stores and template, in place of refusing it (33 s for a
#: demo's stores, measured 2026-10-31); past it the visitor is told it is still being prepared, and
#: the page keeps waiting. Under the UI server's proxy timeout (ui.proxy_timeout, REQ-1448).
OPEN_WAIT_S = 120.0
_OPEN_POLL_S = 2.0

# What the tier's VM idle stop counts as use besides an open sandbox's last request (last_active):
# an open under way, and the last request to any sandbox, kept after the sandbox is reaped. On
# alpha.498 the VM stopped itself while an open waited for its demo's stores, the sandbox before it
# closed and reaped, its window counted from when the tier started. Requests run on threads of
# their own, so a thread lock guards both.
_use = threading.Lock()
_opening = 0
_last_used: datetime | None = None


def used() -> None:
    """A request reached a sandbox, or an open began or ended: the tier is in use now."""
    global _last_used
    with _use:
        _last_used = datetime.now(UTC)


def an_open() -> contextlib.AbstractContextManager[None]:
    """An open under way: the tier counts as in use for as long as it lasts, however long its
    demo's stores and template take."""
    return request_deadline.holding(_open_begins, _open_ends)


def _open_begins() -> None:
    global _opening
    used()
    with _use:
        _opening += 1


def _open_ends() -> None:
    global _opening
    with _use:
        _opening -= 1
    used()


class OpenTimes:
    """The seconds each stage of one open took, in this process, kept while the open is under way
    (:func:`_stage`): said in one line when it ends (:func:`open_sandbox`)."""

    def __init__(self) -> None:
        self.began = time.monotonic()
        #: Each outermost stage and its seconds, in the order they ended.
        self.stages: list[tuple[str, float]] = []
        #: What a stage's seconds went on, by the stage.
        self.spent: dict[str, str] = {}
        #: What the demo's readiness was waited on, in seconds.
        self.waits: dict[str, float] = {}
        #: How the template's process came up, as its supervisor says it (sandbox_process.Started).
        self.template_start: dict[str, float] | None = None
        self.depth = 0

    def __enter__(self) -> OpenTimes:
        self._token = _times.set(self)
        return self

    def __exit__(self, *_exc: object) -> None:  # object-ok: the exception triple is unused
        _times.reset(self._token)

    def own_process(self, started: Any) -> None:
        """The supervisor has answered with the sandbox's own process (sandbox_process.Started)."""
        self.template_start = started.template_start
        self.spent[_OWN_PROCESS] = _came_up(started.start)

    def line(self) -> str:
        """``<total>s: <stage> <seconds>s (<on what>), ...``, led by how the template's process
        came up, before the open reached it."""
        total = time.monotonic() - self.began
        parts = []
        if (up := self.template_start) is not None:
            before = time.time() - total - up["ready_at"]
            parts.append(f"its template's process ready {before:.1f}s before ({_came_up(up)})")
        spent = self.spent | ({_READINESS: _seconds(self.waits.items())} if self.waits else {})
        for name, seconds in self.stages:
            parts.append(f"{name} {seconds:.1f}s" + (f" ({spent[name]})" if name in spent else ""))
        return f"{total:.1f}s: " + ", ".join(parts)


def _seconds(parts: Iterable[tuple[str, float]]) -> str:
    return ", ".join(f"{name} {seconds:.1f}s" for name, seconds in parts)


def _came_up(start: dict[str, float]) -> str:
    return f"waited {start['waited_s']:.1f}s to start, started in {start['start_s']:.1f}s"


_times: contextvars.ContextVar[OpenTimes | None] = contextvars.ContextVar(
    "demo_open_times", default=None
)
#: The stages :class:`OpenTimes` says more of than their seconds.
_READINESS = "its demo's readiness"
_OWN_PROCESS = "its own process"
_FINISH = "its open, in its own process"


@contextlib.asynccontextmanager
async def _stage(org_id: str, demo: str, name: str):
    """One stage of opening sandbox ``org_id`` of ``demo``, named as it starts and timed as it ends.
    At WARNING: the hosted demo tier logs at WARNING (as demo_warmup's "tour warmed" line). An open
    that stalls is named by its last stage started and not ended."""
    started = time.monotonic()
    log.warning("demo sandbox %s of %s: %s ...", org_id, demo, name)
    times = _times.get()
    if times is not None:
        times.depth += 1
    try:
        yield
    finally:
        took = time.monotonic() - started
        log.warning("demo sandbox %s of %s: %s took %.1fs", org_id, demo, name, took)
        if times is not None:
            times.depth -= 1
            if times.depth == 0:
                times.stages.append((name, round(took, 1)))


@dataclass(frozen=True)
class OpenedSandbox:
    org_id: str
    demo: str
    user_id: str
    #: The visitor's personal access token; None for a named sandbox, whose person signs in.
    token: str | None


async def _sandbox_runtime(
    org_id: str, *, cloned: bool = False, carried: list[dict] | None = None
) -> Any:
    """Build a sandbox's runtime: on the regions sandbox tier, in its region's store (REQ-2068),
    where its replicas and views were copied (demo_region_seed.copy_to_sandbox); elsewhere in the
    store of its own folder. ``cloned``: its first build, its schema provisioned and its model
    cloned from its template a moment ago (app.build_org_runtime's ``model_cloned``). ``carried``:
    the template's view builds carried with their rows, registered fresh by the build itself
    (app.build_org_runtime's ``carried_views``, REQ-2006)."""
    from provisa.api.app import _region_lane_of, build_org_runtime
    from provisa.core.environments import PROD

    bound = await _region_lane_of(org_id, PROD)
    return await build_org_runtime(
        org_id,
        storage_url=None if bound is None else bound.materialize_url,
        model_cloned=cloned,
        carried_views=carried,
    )


def visitor_user_id(org_id: str) -> str:
    """The user minted for a visitor's sandbox: its own, and nobody else's."""
    return f"sandbox-visitor-{org_id}"


async def _template_ready(demo: PublishedDemo) -> None:
    """Refuse by name when the demo's template is not built, or its replicas are not all landed."""
    from provisa.api.admin.orgs_router import _admin_pool
    from provisa.api.app import ensure_org_runtime
    from provisa.api.demo_templates import template_builds

    _refuse_failed_template(demo)
    building = template_builds.state_of(demo.name)
    if building == "ready":
        # Built and landed (or served as built at this start, demo_templates.warm_ready): its
        # runtime is built when the sandbox is copied from it, not to count its replicas here.
        return

    # Still being prepared here: its preparation (its profile runs among it, REQ-2052) is what a
    # sandbox is cloned from. A demo with no replica read as ready from its provisioning alone,
    # and its first sandbox was cloned before the template had profiled anything.
    ready = building not in ("queued", "building")
    async with _admin_pool().acquire() as conn:
        row = (
            await conn.execute_core(
                select(orgs.c.provisioning_state).where(orgs.c.id == demo.template_org)
            )
        ).fetchone()
    ready = ready and row is not None and row[0] == "ready"
    if ready:
        from provisa.api.demo_templates import _replica_progress

        rt = await ensure_org_runtime(demo.template_org)
        landed, failed, declared, _waiting = await _replica_progress(rt)
        ready = landed >= declared and not failed
    if not ready:
        from provisa.api.demo_templates import template_builds

        # The demo a visitor asks for is built next, when its template is still waiting.
        template_builds.prefer(demo.name)
        raise ApiError(
            503,
            "sandbox.demo_not_ready",
            f"{demo.title} is still being prepared; try again shortly",
            demo=demo.name,
        )


async def _turn_place(demo: PublishedDemo) -> dict[str, int | None] | None:
    """Where ``demo``'s template waits for its turn to be prepared, so its visitor is told it waits
    and is not left to think it is starting (REQ-2006): among the tier's templates, which its
    supervisor keeps in order when it runs one (sandbox_template_order), else this process. None
    when it does not wait for a turn."""
    from provisa.api.demo_templates import template_builds

    if template_builds.state_of(demo.name) != "queued":
        return None
    if not supervised():
        return template_builds.place(demo.name)
    from provisa.api import sandbox_process

    return await sandbox_process.template_turn(demo.template_org)


async def _open_count(conn: Any) -> int:
    return int(
        (await conn.execute_core(select(func.count()).select_from(demo_sandboxes))).scalar_one()
    )


def _refuse_failed_stores(demo: PublishedDemo) -> None:
    """A demo whose stores the node could not start at its last start (scripts/demo_stores.py
    up-all) is refused, not left starting: the visitor waiting on it is told. Why is the
    operator's (logged, and in the node's own log): docker's own words name networks and
    containers no visitor needs."""
    if demo.stores_ready:  # up, or a demo served from its directory, which runs its own
        return
    from provisa.core.demo_bundles import stores_failed

    why = stores_failed(demo.name)
    if why is None:
        return
    logging.getLogger(__name__).error(
        "demo %s: its stores could not be started: %s", demo.name, why
    )
    raise ApiError(
        503,
        "sandbox.demo_stores_failed",
        f"{demo.title} could not be started; try again in a few minutes",
        demo=demo.name,
    )


def _refuse_failed_template(demo: PublishedDemo) -> None:
    """A demo whose template's preparation failed (TemplateBuilds.run) is refused by name: its Test
    (synthetic) environments or profile runs are not there to copy, opening it failed on the copy,
    and a visitor told it was being prepared would wait on nothing. Trying again, an open, builds
    it again (serve_ready)."""
    from provisa.api.demo_templates import template_builds

    if template_builds.state_of(demo.name) == "failed":
        raise _demo_failed(demo)


def _demo_failed(demo: PublishedDemo) -> ApiError:
    return ApiError(
        503,
        "sandbox.demo_failed",
        f"{demo.title} could not be prepared; try again in a few minutes",
        demo=demo.name,
    )


def _refuse_unhealthy_stores(demo: PublishedDemo) -> None:
    """A bundled demo whose store is down or red now is refused at its open: marked ready, it
    would fail partway through its tour (the reviews index red past Elasticsearch's disk
    watermark, 2026-10-31). What is wrong is the operator's, logged. A demo served from its
    directory runs its stores itself."""
    from provisa.core.demo_bundles import bundled_demos, unhealthy_stores

    if not bundled_demos():
        return
    wrong = unhealthy_stores(demo.directory)
    if wrong:
        log.error("demo %s: its stores are not healthy: %s", demo.name, "; ".join(wrong))
        raise _demo_failed(demo)


async def _ready_demo(name: str, org_id: str) -> PublishedDemo:
    """Published demo ``name``, its stores up and its template ready: an open waits for them
    (``OPEN_WAIT_S``) in place of being refused while the node brings them up. One that cannot be
    readied is refused by name at once. Each part of the wait is timed (``_stage``): the ask for
    a newer version, the wait for the demo's stores, the wait for its template."""
    from provisa.api.demo_templates import template_builds

    deadline = time.monotonic() + OPEN_WAIT_S
    while True:
        try:
            # REQ-2049: a demo published since is served first, its template rebuilt from it.
            async with _stage(org_id, name, "its newest version"):
                await serve_ready(name)
            demo = published_demo(name)
            async with _stage(org_id, name, "its template's readiness"):
                await _template_ready(demo)
            async with _stage(org_id, name, "its stores' health"):
                await asyncio.to_thread(_refuse_unhealthy_stores, demo)
            return demo
        except ApiError as refused:
            if refused.code != "sandbox.demo_not_ready":
                raise
            waited = {"its stores": 0.0, "its template": 0.0, "its turn": 0.0}
            try:
                while True:
                    demo = published_demo(name)
                    _refuse_failed_stores(demo)
                    _refuse_failed_template(demo)
                    template = template_builds.state_of(name)
                    if demo.stores_ready and template not in ("queued", "building"):
                        break
                    if time.monotonic() >= deadline:
                        if (place := await _turn_place(demo)) is not None:
                            # The same refusal, with its place in line.
                            refused.params.update(place)
                        raise
                    if not demo.stores_ready:
                        on = "its stores"
                    else:
                        on = "its turn" if template == "queued" else "its template"
                    asked = time.monotonic()
                    await asyncio.sleep(_OPEN_POLL_S)
                    waited[on] += time.monotonic() - asked
            finally:
                log.warning(
                    "demo sandbox %s of %s: waited %.0fs for its stores, %.0fs for its template, "
                    "%.0fs for its turn",
                    org_id,
                    name,
                    *waited.values(),
                )
                times = _times.get()
                if times is not None:
                    for on, seconds in waited.items():
                        times.waits[on] = times.waits.get(on, 0.0) + seconds
            if time.monotonic() >= deadline:
                raise


async def demo_status(name: str, ticket: str | None = None) -> dict:
    """Whether published demo ``name`` can be opened now, and how many places are free (REQ-2006):
    its template's place in the tier's builds (demo_templates.TemplateBuilds.state_of) and the cap
    less the sandboxes open. Read only: it opens nothing, builds nothing, follows no newer version
    and marks no sandbox in use. An unknown or unpublished demo, and one that failed, is refused by
    name. ``queued``: where the visitor waits in line, None when they do not: the demo's template's
    place while it waits for its turn to be prepared (:func:`_turn_place`), or, with the ``ticket``
    an open under way was sent with, its sandbox's place in the start queue while it waits for a
    start (:func:`_queue_place`)."""
    from provisa.api.admin.orgs_router import _admin_pool
    from provisa.api.demo_templates import refuse_not_prepared, template_builds

    # A visitor's page asks this while it waits for the demo: that wait is use of the tier.
    used()
    demo = published_demo(name)
    # REQ-2006: a demo whose template the demo image does not hold is refused by name.
    refuse_not_prepared(demo.name)
    _refuse_failed_stores(demo)
    _refuse_failed_template(demo)
    state = template_builds.state_of(demo.name)
    cap = int(settings_registry.value("sandbox.max_concurrent"))
    async with _admin_pool().acquire() as conn:
        open_now = await _open_count(conn)
    return {
        "demo": demo.name,
        # An open of a built template waits for its stores, if they are not up (_ready_demo).
        "ready": state == "ready",
        "state": state,
        "places_free": max(cap - open_now, 0),
        "queued": await _turn_place(demo) or await _queue_place(ticket),
    }


async def _queue_place(ticket: str | None) -> dict[str, int | None] | None:
    """Where the sandbox the open with ``ticket`` is opening waits in the supervisor's start queue
    (REQ-2006: a visitor waiting for a demo slot sees their place in line); None when no such open
    is under way here, its sandbox's process is not waiting to start, or the tier runs no
    supervisor (one process serves every org: nothing waits to start)."""
    if ticket is None or not supervised():
        return None
    org_id = _ticketed.get(ticket)
    if org_id is None:
        return None
    from provisa.api import sandbox_process

    return await sandbox_process.queue_place(org_id)


async def named_sandbox_of(user_id: str, demo: str) -> str | None:
    """The named sandbox ``user_id`` already has open of ``demo``, if any."""
    from provisa.api.admin.orgs_router import _admin_pool

    async with _admin_pool().acquire() as conn:
        row = (
            await conn.execute_core(
                select(demo_sandboxes.c.org_id).where(
                    demo_sandboxes.c.user_id == user_id,
                    demo_sandboxes.c.demo == demo,
                    demo_sandboxes.c.kind == NAMED,
                )
            )
        ).fetchone()
    return row[0] if row is not None else None


async def record_visitor_attributes(conn: Any, person: str, directory: Path) -> None:
    """Record the attributes demo ``directory`` declares for its visitor as the org's attributes for
    ``person`` (REQ-2151), as an administrator records any member's. A derived role the tour acts
    as (REQ-2057) is then held from an attribute, as for any member."""
    from provisa.api.demo_templates import demo_visitor_attributes
    from provisa.core.repositories import user_attribute as attr_repo

    for attr_name, value in demo_visitor_attributes(directory).items():
        await attr_repo.upsert(conn, person, attr_name, value)


#: The sandbox each open under way is opening, by the ticket its page sent with it (REQ-2006): the
#: page asks the demo's status with the same ticket while it waits, and is told its sandbox's place
#: in the start queue (:func:`demo_status`). Each request runs on a thread of its own (REQ-1882):
#: a dict's single item set, read and pop are each atomic.
_ticketed: dict[str, str] = {}


async def open_sandbox(
    name: str, *, kind: str, user_id: str | None = None, ticket: str | None = None
) -> OpenedSandbox:
    """Open a sandbox of the published demo ``name``: a visitor's (``user_id`` None, minted here)
    or a named one for the signed-in ``user_id``. ``ticket``: what the page waiting for it asks
    its place in line by, for as long as the open lasts."""
    if kind not in (VISITOR, NAMED):
        raise ValueError(f"unknown sandbox kind {kind!r}")
    if (kind == NAMED) != (user_id is not None):
        raise ValueError("a named sandbox is opened for a signed-in user, a visitor's for none")
    from provisa.api import sandbox_process

    # Started with its template's process, when that was not ready for this open.
    ahead = await sandbox_process.claim(name) if supervised() else None
    org_id = ahead if ahead is not None else new_sandbox_org_id()
    if ticket is not None:
        _ticketed[ticket] = org_id
    # One line for each open, whatever became of it, with the time of each of its stages.
    with OpenTimes() as times:
        ended = "not opened"
        try:
            with an_open():
                opened = await _open(name, org_id, kind=kind, user_id=user_id)
            ended = "opened"
            return opened
        except BaseException as failed:
            if isinstance(failed, ApiError):
                ended = f"not opened ({failed.code})"
            if ahead is not None:
                await sandbox_process.stop(ahead)
            raise
        finally:
            log.warning("demo sandbox %s of %s %s in %s", org_id, name, ended, times.line())
            if ticket is not None:
                _ticketed.pop(ticket, None)


async def _open(name: str, org_id: str, *, kind: str, user_id: str | None) -> OpenedSandbox:
    from provisa.api.admin.orgs_router import _admin_pool

    async with _stage(org_id, name, _READINESS):
        demo = await _ready_demo(name, org_id)
    admin = _admin_pool()
    person = user_id if user_id is not None else visitor_user_id(org_id)
    async with _stage(org_id, demo.name, "a place"), admin.acquire() as conn:
        async with conn.advisory_lock(_OPENING_LOCK_KEY):
            cap = int(settings_registry.value("sandbox.max_concurrent"))
            if await _open_count(conn) >= cap:
                raise ApiError(
                    503,
                    "sandbox.at_capacity",
                    "Every demo sandbox is in use; try again shortly",
                    limit=cap,
                )
            await conn.execute_core(
                orgs.insert().values(
                    id=org_id,
                    name=f"{demo.title} sandbox",
                    created_by=person,
                    provisioning_state="provisioning",
                    seeded_demo=False,
                )
            )
            await conn.execute_core(
                insert(demo_sandboxes).values(
                    org_id=org_id, demo=demo.name, kind=kind, user_id=person
                )
            )
    try:
        # Each step inside a stage (an environment's creation, a model's history, a runtime's
        # lookup) on the stages' own line, so a slow open names what inside a stage was slow.
        with step_clock.every_step_of(f"demo sandbox {org_id} of {demo.name}"):
            token = await (_build_in_its_process if supervised() else _build)(
                demo, org_id, person, kind
            )
    except BaseException:
        log.exception("demo sandbox %s of %s could not be opened; removing it", org_id, demo.name)
        await reap(org_id)
        raise
    return OpenedSandbox(org_id=org_id, demo=demo.name, user_id=person, token=token)


@model_change.commits_itself  # REQ-1524: its first commit is written below, as org creation's is
async def _build(demo: PublishedDemo, org_id: str, person: str, kind: str) -> str | None:
    """Open sandbox ``org_id`` whole in this process: one process serves every org of the tier."""
    built = await _prepare(demo, org_id, person, environments_rows=False)
    await _land_refreshes(demo, org_id)
    return await _finish(demo, org_id, person, kind, carried=built, rows_copied=False)


@model_change.commits_itself  # REQ-1524: its first commit is written by its own process
async def _build_in_its_process(
    demo: PublishedDemo, org_id: str, person: str, kind: str
) -> str | None:
    """Open sandbox ``org_id`` under process-per-sandbox (REQ-2006, amended 2026-11-30), in its
    template's process: the sandbox's DuckDB file is written here from the template's data and
    closed (every copy_schema closes the files it opened), and only then is the sandbox's own
    process asked to build its runtime and finish the open. A DuckDB file is never open in two
    processes at the same time. Its own process starts while its file is written: a starting
    process reads nothing of its sandbox but the demo it was opened from, and started after the
    file it added its whole start to every open. Its visitor's token, from its own process."""
    from provisa.api import sandbox_process
    from provisa.core.connection_loop import run_on_own_thread

    sandbox_process.require_own_process(demo.template_org)
    # On a thread of its own: the file's copy holds this one.
    starting = run_on_own_thread(
        partial(sandbox_process.start, org_id, demo.name), name=f"demo-sandbox-start-{org_id}"
    )
    try:
        built = await _prepare(demo, org_id, person, environments_rows=True)
        async with _stage(org_id, demo.name, _OWN_PROCESS):
            started = await asyncio.wrap_future(starting)
        async with _stage(org_id, demo.name, _FINISH):
            answer = await sandbox_process.call(
                started.port,
                sandbox_process.OPEN_PATH,
                {
                    "org_id": org_id,
                    "demo": sandbox_process.demo_body(demo),
                    "person": person,
                    "kind": kind,
                    "carried": [build["mv_id"] for build in built],
                },
            )
        if (times := _times.get()) is not None:
            times.own_process(started)
            times.spent[_FINISH] = _seconds(answer["stages"])
    except BaseException:
        # Its process goes before its folder and file do (the open's reap).
        await sandbox_process.stop(org_id)
        # Stopped before the supervisor had read the ask to start it, it would start after: asked
        # to stop again once that ask is answered.
        (answered,) = await asyncio.gather(asyncio.wrap_future(starting), return_exceptions=True)
        if not isinstance(answered, BaseException):
            await sandbox_process.stop(org_id)
        raise
    # Handed to its own process: what this template's process kept for it while it prepared it
    # (its rendering, its scoped tables) is never read here again, and held it grew with every
    # sandbox opened from this template.
    from provisa.core.org_forget import forget_org

    forget_org(org_id)
    return answer["token"]


@model_change.commits_itself  # REQ-1524: its first commit is written below
async def finish_in_own_process(
    demo: PublishedDemo, org_id: str, person: str, kind: str, carried: list[str]
) -> str | None:
    """Finish the open of sandbox ``org_id`` in its own process (sandbox_process.OPEN_PATH): its
    DuckDB file was written by its template's process (``_build_in_its_process``), with the view
    builds ``carried`` recorded, and closed. Its visitor's token."""
    from provisa.api.demo_replicas import carried_view_builds

    with step_clock.every_step_of(f"demo sandbox {org_id} of {demo.name}"):
        builds = await carried_view_builds(org_id, carried)
        await _land_refreshes(demo, org_id)
        return await _finish(demo, org_id, person, kind, carried=builds, rows_copied=True)


async def _land_refreshes(demo: PublishedDemo, org_id: str) -> None:
    """REQ-862: the records of the refreshes that built the demo's views' history, landed as
    sandbox ``org_id``'s in the process that serves it. Its ops view reads them from this process's
    telemetry folder; under process-per-sandbox each process keeps a folder of its own
    (sandbox_supervisor), so landed by its template's process they were never read."""
    from provisa.api.demo_replicas import land_refreshes

    async with _stage(org_id, demo.name, "the refreshes that built its views' history"):
        await asyncio.to_thread(land_refreshes, demo.directory, org_id)


async def _prepare(
    demo: PublishedDemo, org_id: str, person: str, *, environments_rows: bool
) -> list[dict]:
    """Sandbox ``org_id``'s schema, model, files and DuckDB file, from its template: everything of
    the open that reads the template's data. ``environments_rows``: its Test (synthetic)
    environments' rows too, into its file, before those environments are created (process-per-
    sandbox: the file is written here alone). The view builds carried."""
    from provisa.api.admin.orgs_router import _admin_pool, _pool
    from provisa.api.app import _stop_org_servers, state
    from provisa.codesource import uploads
    from provisa.core import org_files
    from provisa.core.env_copy import clone_model
    from provisa.core.env_classes import COPIED
    from provisa.core.env_store import ensure_prod
    from provisa.core.environments import org_schema
    from provisa.core.org_provisioning import provision_org
    from provisa.core.redis_location import redis_url

    schema_sql = (Path(__file__).parent.parent / "core" / "schema.sql").read_text()
    async with _stage(org_id, demo.name, "its schema"):
        await provision_org(
            _pool(),
            schema_sql,
            org_id=org_id,
            redis_url=redis_url(),
            redis_password=settings_registry.value("cache.redis_org_password"),
        )
        await ensure_prod(_admin_pool(), org_id, person)
    # The template's model, then its landed replicas -- both before the sandbox's runtime is built,
    # so its first build finds every replica already recorded as built for its own store and asks
    # for none.
    async with _stage(org_id, demo.name, "the template's model"):
        await clone_model(
            _pool(), org_schema(demo.template_org), org_schema(org_id), landing=COPIED
        )
    async with _stage(org_id, demo.name, "its uploads, vault entries and files"):
        # Uploads are the organisation's, outside its schema: its code sources name the template's.
        await uploads.copy(_admin_pool(), demo.template_org, org_id)
        # REQ-2095: the secrets its cloned model names, in its own vault before its runtime is built.
        from provisa.core.demo_secrets import seed as seed_secrets

        await seed_secrets(_admin_pool(), org_id, demo.directory)
        await org_files.prepare(org_id, state.admin_db, _stop_org_servers)
        # REQ-2267: the code its built-in sources' cloned records name, read from its own folder.
        from provisa.codesource.builtin import copy_code

        await asyncio.to_thread(copy_code, demo.template_org, org_id)
    # The demo version it is opened from: its examples and tour are that version's, whatever is
    # published after (demo_directory_of).
    from provisa.core.demo_bundles import SANDBOX_DEMO_DIRECTORY

    (org_files.folder(org_id) / SANDBOX_DEMO_DIRECTORY).write_text(str(demo.directory))
    from provisa.api.demo_region_seed import regional
    from provisa.api.demo_replicas import (
        bitemporal_view_builds,
        built_library_tables,
        built_view_tables,
        copy_built_views_to_sandbox,
        copy_views_to_sandbox,
    )
    from provisa.api.demo_templates import template_seed

    seed = template_seed(demo.template_org)
    # REQ-2281: its entities' builds are carried with their records, registered fresh as its views'.
    built = await carry_landed_data(demo.template_org, org_id, seed, demo.name)
    # REQ-1162: and its bitemporal views' history, which no refresh of those sources gives back.
    if views := bitemporal_view_builds(seed):
        async with _stage(org_id, demo.name, "the template's views"):
            await copy_views_to_sandbox(demo.template_org, org_id, views)
    # REQ-2006: and its views' built rows with their records, as its replicas are carried.
    if not regional():  # REQ-2068: copied with each region's replicas (copy_to_sandbox)
        views = built_view_tables(seed) | await built_library_tables(demo.template_org)
        async with _stage(org_id, demo.name, "the template's built views"):
            built += await copy_built_views_to_sandbox(demo.template_org, org_id, views)
    if environments_rows:
        from provisa.api import demo_synthetic
        from provisa.api.demo_templates import template_environments

        if envs := demo_synthetic.synthetic_envs(await template_environments(demo.template_org)):
            async with _stage(org_id, demo.name, "its environments' rows"):
                await demo_synthetic.copy_stores_to_sandbox(demo.template_org, org_id, envs)
    return built


async def _finish(
    demo: PublishedDemo,
    org_id: str,
    person: str,
    kind: str,
    *,
    carried: list[dict],
    rows_copied: bool,
) -> str | None:
    """Sandbox ``org_id``'s runtime, its person's membership, grants and attributes, its record,
    environments and ready mark, and its visitor's token: everything of the open in the process
    that opens its DuckDB file. ``carried``: the view builds carried into its file. ``rows_copied``:
    its environments' rows are in its file already (``_prepare``)."""
    from provisa.api.admin.orgs_router import _admin_pool
    from provisa.api.app import state
    from provisa.auth.pat import PersonalAccessTokenStore
    from provisa.core.environments import PROD
    from provisa.core.org_membership import JOINED_VIA_ADMIN, grant_org_roles, record_membership
    from provisa.security.rights import DEPLOYMENT_GRANTER

    async with _stage(org_id, demo.name, "its runtime"):
        # Those carried are registered fresh by its build, read from their rows from the first.
        rt = await state.org_registry.rebuild(
            org_id, partial(_sandbox_runtime, cloned=True, carried=carried)
        )
    assert rt.model_db is not None
    async with _stage(org_id, demo.name, "its person's membership and roles"):
        # Each plane written once, in one checkout and one transaction: every statement is a round
        # trip to a control plane on another machine.
        async with _admin_pool().acquire() as conn, conn.transaction():
            if kind == VISITOR:
                await conn.execute_core(
                    insert(user_profiles).values(
                        user_id=person, display_name="Demo visitor", provider="sandbox"
                    )
                )
            await record_membership(conn, person, org_id, joined_via=JOINED_VIA_ADMIN)
        # The sandbox role, and the demo's own roles (an analyst, say), so its tour can run as each
        # of them; never a built-in role, which would carry what the sandbox role withholds
        # (REQ-1597).
        from provisa.api.demo_templates import demo_roles

        granted = [SANDBOX_ROLE, *demo_roles(demo.template_org)]
        async with rt.model_db.acquire() as conn:
            await grant_org_roles(conn, person, granted, granter_capabilities=DEPLOYMENT_GRANTER)
            if kind == VISITOR:
                # REQ-2151: the attributes the demo's visitor carries, so a derived role its tour
                # acts as is held from an attribute; the runtime resolves requests against them at
                # once.
                from provisa.api.governed_model import save_parts_on
                from provisa.core.repositories import user_attribute

                async with conn.transaction():
                    await record_visitor_attributes(conn, person, demo.directory)
                await save_parts_on(conn, rt, user_attributes=user_attribute.org_by_user)
        from provisa.api.effective_rows import record_people

        await record_people(org_id, [person])
    async with _stage(org_id, demo.name, "its record, environments and ready mark"):
        async with _stage(org_id, demo.name, "its record"):
            await _record(rt.model_db, demo, org_id, person)
        await _environments(demo, org_id, person, rows_copied=rows_copied)
        # No registry view rebuild: the view leaves out sandbox-tier orgs (REQ-1301).
        async with _stage(org_id, demo.name, "its ready mark"), _admin_pool().acquire() as conn:
            await conn.execute_core(
                update(orgs)
                .where(orgs.c.id == org_id)
                .values(provisioning_state="ready", provisioning_error=None)
            )
    if kind != VISITOR:
        return None
    secret, _row = await PersonalAccessTokenStore(_admin_pool()).issue(
        user_id=person,
        org_id=org_id,
        name=_TOKEN_NAME,
        # REQ-1263: the roles the token may act as -- every role its visitor was just granted, so
        # the tour runs as each of them.
        scopes=granted,
        env_name=PROD,  # REQ-1503: a sandbox is served from its one environment
    )
    return secret


async def warm(app: Any, opened: OpenedSandbox, headers: dict[str, str]) -> None:
    """Start warming ``opened``'s tour, sending its person's ``headers`` (its credential), in the
    process that serves it: this one, or under process-per-sandbox its own (REQ-2006, amended
    2026-11-30), where the requests the warm-up makes are served."""
    from provisa.api import demo_warmup, sandbox_process

    if not supervised():
        demo_warmup.warm_tour(app, opened.org_id, opened.demo, headers)
        return
    started = await sandbox_process.start(opened.org_id, opened.demo)
    await sandbox_process.call(
        started.port,
        sandbox_process.WARM_PATH,
        {"org_id": opened.org_id, "demo": opened.demo, "headers": headers},
    )


async def _record(model_db: Any, demo: PublishedDemo, org_id: str, person: str) -> None:
    """Sandbox ``org_id``'s first commit of its prod (REQ-1524). Its model was cloned from its
    template's prod a moment ago, so its rendering starts from the template's (REQ-2006): only an
    entity that differs is rendered again."""
    from provisa.api.admin.orgs_router import _admin_pool
    from provisa.core.env_repo import ensure_repo, write_through
    from provisa.core.environments import PROD, org_schema

    ensure_repo(org_id)
    async with model_db.acquire() as conn:
        await write_through(
            conn,
            _admin_pool(),
            org_id,
            PROD,
            org_schema(org_id),
            "opened from its demo",
            person,
            like=(demo.template_org, PROD),
        )


async def _environments(
    demo: PublishedDemo, org_id: str, person: str, *, rows_copied: bool = False
) -> None:
    """Sandbox ``org_id``'s environments: its template's, each created from its prod, given its
    rows, and its runtime built."""
    from provisa.api import demo_synthetic
    from provisa.api.app import ensure_org_runtime
    from provisa.api.demo_templates import create_environments, template_environments

    # REQ-2053: the template's environments (a test environment of fakes, say), each created from
    # the sandbox's prod after its person's roles are granted, so each carries them.
    async with _stage(org_id, demo.name, "its environments' list"):
        wanted = await template_environments(demo.template_org)
    # The org's redaction rules and secrets, loaded once (redaction_load.ensure_loaded) by the
    # lookup of its prod runtime: before any environment is created, as the first creation's
    # lookup loaded them when the environments were created one after another. Loaded inside the
    # fan-out below, the second creation's lookup found the load under way and went on without it.
    async with _stage(org_id, demo.name, "its redaction rules and vault entries"):
        await ensure_org_runtime(org_id)
    synthetic = set(demo_synthetic.synthetic_envs(wanted))
    # The environments are made side by side, each its own line: created from prod, given its
    # rows, its runtime built. What two lines share is the org's, and each piece of it is keyed by
    # the environment (its registry row, schema, branch, rows and runtime) or, the domain policy
    # (keyed by the org, which a build sets to the deployment's naming and then to the org's own,
    # reading it between), held in each build's own window (app._build_org_runtime,
    # domain_policy.staged). So the two runtimes are built at once too.
    # Each line runs on a thread and loop of its own (run_on_own_thread): the control plane blocks
    # the thread that calls it (core.database), so two lines on one loop would run one after
    # another.
    from provisa.core.connection_loop import run_on_own_thread

    # The phase each line failed in (its creation, its rows, its runtime), so the failure raised is
    # the one an open making them one after another would have met first.
    failed_in: dict[str, int] = {}

    async def _line(env: dict[str, str]) -> None:
        name = env["name"]
        failed_in[name] = 0
        async with _stage(org_id, demo.name, f"its environment {name}"):
            await create_environments(org_id, [env], person)
        # REQ-1942: a Test (synthetic) one is given the template's generated rows; nothing is
        # generated at a visitor's request. REQ-2006: its rows, records and bindings are copied
        # from the template's prepared environment, through its schema.
        failed_in[name] = 1
        if name in synthetic:
            async with _stage(org_id, demo.name, f"its environment {name}'s rows"):
                if rows_copied:
                    # Into its file by its template's process (_prepare): its records here.
                    await demo_synthetic.give_to_sandbox(demo.template_org, org_id, [name])
                else:
                    await demo_synthetic.copy_to_sandbox(demo.template_org, org_id, [name])
        # REQ-2006 (amended 2026-11-04): then its runtime, built once and cloned, as its prod's
        # is: its model was copied from prod a moment ago. Left to the first request, a tour step
        # waited 15-20 s on an ordinary build that seeded the whole model again.
        failed_in[name] = 2
        async with _stage(org_id, demo.name, f"its environment {name}'s runtime"):
            await ensure_org_runtime(org_id, name, model_cloned=True)

    async with _stage(org_id, demo.name, "its environments"):
        lines = [
            run_on_own_thread(partial(_line, env), name=f"sandbox-environment-{env['name']}")
            for env in wanted
        ]
        # Every line is waited for, failed or not, and however this wait ends: the open removes a
        # sandbox that failed (reap), and a line still writing would write into what is being
        # removed.
        try:
            await asyncio.gather(
                *(asyncio.wrap_future(line) for line in lines), return_exceptions=True
            )
        finally:
            concurrent.futures.wait(lines)
    failures = [
        (failed_in[env["name"]], index, failure)
        for index, (env, line) in enumerate(zip(wanted, lines, strict=True))
        if not line.cancelled() and (failure := line.exception()) is not None
    ]
    if failures:
        raise min(failures, key=lambda failure: failure[:2])[2]


async def carry_landed_data(template_org: str, org_id: str, seed: Any, demo: str) -> list[dict]:
    """The template's landed data, into sandbox ``org_id``'s own store, before its runtime is
    built. Only what the demo serves from replicas is copied (REQ-2049): its own sources are read
    live. A regions demo's other regions' views are copied with them (REQ-2068). And what its
    listeners land from Kafka topics (REQ-2049, amended 2026-11-03): a sandbox landing those itself
    started from the topic's first message, so its first read, and its views' first refresh, found
    them empty. Where the template's listeners stopped is recorded as where the sandbox's landing
    stopped first, then the rows are copied: its listener continues from there. And the entities
    its template built (REQ-2281): they stand beside its replicas, so they are copied with them,
    and alone for a demo that reads nothing from a replica, each with its template's record of its
    build: the builds carried (demo_replicas.carry_entity_view_builds)."""
    from provisa.api import demo_replicas
    from provisa.api.demo_region_seed import regional
    from provisa.api.demo_templates import demo_entities, replicated_tables

    # A regions tier copies each region's data through its seeds (demo_region_seed).
    live = [] if regional() else demo_replicas.live_landed_tables(seed)
    if live:
        async with _stage(org_id, demo, "where its template's landing stopped"):
            await demo_replicas.continue_live_landing(template_org, org_id, seed)
    if live or regional() or replicated_tables(seed):
        async with _stage(org_id, demo, "the template's store"):
            await demo_replicas.copy_to_sandbox(template_org, org_id)
    elif demo_entities(seed):
        async with _stage(org_id, demo, "the template's entities"):
            await demo_replicas.copy_entities_to_sandbox(template_org, org_id)
    if regional() or not demo_entities(seed):
        return []  # REQ-2068: a regions tier's records are copied through its seeds
    async with _stage(org_id, demo, "the records of the template's entities"):
        return await demo_replicas.carry_entity_view_builds(template_org, org_id)


async def demo_directory_of(org_id: str) -> Path | None:
    """The directory of the demo version a sandbox-tier org serves: a template's, the version its
    demo is served at; a sandbox's, the one it was opened from. None for an org that is neither
    (the demos' examples and tour are shown to nobody else), and for a sandbox no longer open."""
    from provisa.api.demo_templates import demo_of_template
    from provisa.core.demo_bundles import own_demo_directory
    from provisa.core.org_ids import is_template_org

    if is_template_org(org_id):
        return demo_of_template(org_id).directory
    return own_demo_directory(org_id)


_touched: dict[str, float] = {}
_TOUCH_EVERY_S = 60.0
#: REQ-2065: "a couple of minutes" -- how long a sandbox whose tab said it was closing waits for a
#: request (a reload, another tab of it) before it is deleted.
CLOSE_GRACE_S = 120


async def touch(org_id: str) -> None:
    """A request reached the sandbox ``org_id``: its idle expiry starts again (REQ-1600). Written
    at most once a minute per sandbox, so a busy sandbox does not write the control plane on every
    request; a minute is nothing against an expiry of ``sandbox.idle_ttl``."""
    import time

    from provisa.api.admin.orgs_router import _admin_pool

    used()
    clock = time.monotonic()
    if clock - _touched.get(org_id, float("-inf")) < _TOUCH_EVERY_S:
        return
    _touched[org_id] = clock
    async with _admin_pool().acquire() as conn:
        await conn.execute_core(
            update(demo_sandboxes)
            .where(demo_sandboxes.c.org_id == org_id)
            .values(last_active_at=datetime.now(UTC), closing_at=None)  # REQ-2065: still in use
        )


async def mark_closing(org_id: str) -> None:
    """The visitor's tab of sandbox ``org_id`` is closing (REQ-2065): it is deleted unless a
    request reaches it within ``CLOSE_GRACE_S``. That request's touch is written at once, not
    held back by the once-a-minute throttle, so it clears the mark."""
    from provisa.api.admin.orgs_router import _admin_pool

    _touched.pop(org_id, None)
    async with _admin_pool().acquire() as conn:
        await conn.execute_core(
            update(demo_sandboxes)
            .where(demo_sandboxes.c.org_id == org_id, demo_sandboxes.c.kind == VISITOR)
            .values(closing_at=datetime.now(UTC))
        )


async def expired(now: datetime | None = None) -> list[str]:
    """The sandboxes no request has reached for ``sandbox.idle_ttl`` seconds, and those whose tab
    said it was closing ``CLOSE_GRACE_S`` ago with no request since (REQ-2065), oldest first --
    this tier's: the regions sandbox tier reaps its own (REQ-2068), whose stores the other cannot
    reach, and the other tier the rest."""
    from provisa.api.admin.orgs_router import _admin_pool
    from provisa.api.sandbox_tier import is_this_nodes_sandbox

    at = now if now is not None else datetime.now(UTC)
    idle = timedelta(seconds=int(settings_registry.value("sandbox.idle_ttl")))
    async with _admin_pool().acquire() as conn:
        rows = (
            await conn.execute_core(
                select(demo_sandboxes.c.org_id)
                .where(
                    (demo_sandboxes.c.last_active_at <= at - idle)
                    | (demo_sandboxes.c.closing_at <= at - timedelta(seconds=CLOSE_GRACE_S))
                )
                .order_by(demo_sandboxes.c.last_active_at)
            )
        ).fetchall()
    return [r[0] for r in rows if is_this_nodes_sandbox(r[0])]


async def last_active() -> datetime | None:
    """When the tier was last in use, which is what its VM's idle stop counts from: when a request
    last reached any open sandbox, None when none is open; now while it is building templates ahead
    (REQ-2006), which it does only while it is up: stopped at the end of its idle window, a pass over
    the demos never reached the end of them; now while a sandbox is being opened; and never before
    the last request this process saw to a sandbox, reaped since or not."""
    from provisa.api.admin.orgs_router import _admin_pool
    from provisa.api import demo_templates

    if demo_templates.building_ahead():
        return datetime.now(UTC)
    with _use:
        if _opening:
            return datetime.now(UTC)
        last_used = _last_used
    async with _admin_pool().acquire() as conn:
        latest = (
            await conn.execute_core(select(func.max(demo_sandboxes.c.last_active_at)))
        ).scalar_one()
    return max((t for t in (latest, last_used) if t is not None), default=None)


async def any_open() -> bool:
    """Whether any demo sandbox is open, on whichever tier: every tier runs on the one sandbox VM,
    and a sandbox is open until it is reaped (``sandbox.idle_ttl`` with no request, or its tab
    closed), however long since its visitor's last request."""
    from provisa.api.admin.orgs_router import _admin_pool

    async with _admin_pool().acquire() as conn:
        latest = (
            await conn.execute_core(select(func.max(demo_sandboxes.c.last_active_at)))
        ).scalar_one()
    return latest is not None


async def vm_last_active(since: datetime) -> datetime:
    """When any tier on the sandbox VM was last in use: this tier's own last use (``last_active``,
    or ``since``, when this process started) is recorded for the others, and the latest every
    tier has recorded returned. Each tier's use is in its own process; one that counted only its
    own stopped the VM under a visitor of another (2026-11-03 20:40, 2026-11-04 02:27)."""
    from provisa.api.admin.orgs_router import _admin_pool
    from provisa.api.demo_region_seed import here
    from provisa.core.schema_admin import sandbox_tier_use

    mine = max(t for t in (await last_active(), since) if t is not None)
    async with _admin_pool().acquire() as conn:
        await conn.upsert(
            sandbox_tier_use, {"tier": here(), "last_used_at": mine}, index_elements=["tier"]
        )
        latest = (
            await conn.execute_core(select(func.max(sandbox_tier_use.c.last_used_at)))
        ).scalar_one()
    return max(t for t in (mine, latest) if t is not None)


async def record_ended(conn: Any, org_id: str) -> None:
    """Before ``org_id`` is deleted: when it is a visitor's sandbox, keep which demo it was of, which
    is what its address is answered from afterwards (:func:`visitors_demo`). Any other org: nothing."""
    row = (
        await conn.execute_core(
            select(demo_sandboxes.c.demo).where(
                demo_sandboxes.c.org_id == org_id, demo_sandboxes.c.kind == VISITOR
            )
        )
    ).fetchone()
    if row is not None:
        await conn.upsert(
            ended_sandboxes, {"org_id": org_id, "demo": row[0]}, index_elements=["org_id"]
        )


async def visitors_demo(org_id: str) -> tuple[str | None, bool]:
    """The demo the visitor's sandbox ``org_id`` is or was of, and whether it has ended. A named
    sandbox, a demo's template and any other org, existing or not, are all ``(None, False)``: the
    answer is public, and tells none of them from another (REQ-2006)."""
    from provisa.api.admin.orgs_router import _admin_pool

    async with _admin_pool().acquire() as conn:
        for table, ended in ((demo_sandboxes, False), (ended_sandboxes, True)):
            of_it = select(table.c.demo).where(table.c.org_id == org_id)
            if table is demo_sandboxes:
                of_it = of_it.where(demo_sandboxes.c.kind == VISITOR)
            row = (await conn.execute_core(of_it)).fetchone()
            if row is not None:
                return row[0], ended
    return None, False


async def reap(org_id: str) -> None:
    """Delete the sandbox ``org_id`` whole: its org (schemas, rows, its visitor's token), its
    engine, and its folder with its DuckDB file and uploads."""
    from provisa.api.admin.orgs_router import _admin_pool, destroy_org
    from provisa.core import org_files

    if supervised():
        # Its own process goes first (REQ-2006, amended 2026-11-30): it holds its DuckDB file, and
        # a file is never open in two processes, nor deleted under the one serving it.
        from provisa.api import sandbox_process

        await sandbox_process.stop(org_id)
    async with _admin_pool().acquire() as conn:
        row = (
            await conn.execute_core(
                select(
                    demo_sandboxes.c.kind, demo_sandboxes.c.user_id, demo_sandboxes.c.demo
                ).where(demo_sandboxes.c.org_id == org_id)
            )
        ).fetchone()
    # The deployment's registry view names every org, and dropping this one is a change to it,
    # committed as a deleted org's is (REQ-1524).
    async with model_change.scope(f"reap demo sandbox {org_id}"):
        await destroy_org(org_id)
    if row is not None and row[0] == VISITOR:
        async with _admin_pool().acquire() as conn:
            await conn.execute_core(delete(user_profiles).where(user_profiles.c.user_id == row[1]))
    _touched.pop(org_id, None)
    from provisa.security.sandbox_egress import forget

    forget(org_id)
    folder = org_files.folder(org_id)
    if folder.exists():
        await asyncio.to_thread(shutil.rmtree, folder)
    log.info("demo sandbox %s reaped", org_id)


def sandbox_shape() -> str:
    """What a visitor's sandbox is provisioned under: the Provisa release and the DDL fingerprint
    of the tables that code creates in an org's schema (schema_org.ddl_fingerprint). A cloud patch
    keeps the release; code of another table shape fails the reads of a sandbox provisioned before
    it (no migrations), and code of the same shape serves it as it is (REQ-2006: a patch keeps the
    visitors' sandboxes)."""
    from provisa.core.demo_bundles import running_provisa
    from provisa.core.schema_org import ddl_fingerprint

    return f"{running_provisa()}@{ddl_fingerprint()}"


def _release_mark() -> Path:
    """Where this tier records the Provisa release and table shape (:func:`sandbox_shape`) its open
    sandboxes were provisioned by: one
    mark for the sandbox tier, one for each node of the regions tier, which reaps its own (REQ-2068;
    each node has a data directory of its own)."""
    from provisa.api.demo_region_seed import regional
    from provisa.core.org_files import data_dir

    return data_dir() / ("sandbox-release-regions" if regional() else "sandbox-release")


async def reap_visitors_of_another_release(started: datetime) -> list[str]:
    """At the tier's start: once the release or the table shape has changed since its last start
    (:func:`sandbox_shape`), every open visitor's sandbox has the old code's schema (no
    migrations), and a column added since fails its reads. Each is reaped; its tab opens a fresh
    one from the rebuilt template. A named sandbox, a signed-in person's, is kept. A cloud patch of
    the same shape reaps none. This release and shape are then recorded. The sandboxes reaped.

    ``started``: when the tier started. A sandbox opened since is this release's: under a
    supervisor this runs at the designated process's first housekeeping pass, while visitors may
    be opening sandboxes, and one reaped mid-open lost its schema, folder and record under the
    open (REQ-2006, amended 2026-11-30)."""
    from provisa.api.admin.orgs_router import _admin_pool
    from provisa.api.sandbox_tier import is_this_nodes_sandbox

    mark = _release_mark()
    running = sandbox_shape()
    if mark.is_file() and mark.read_text().strip() == running:
        return []
    async with _admin_pool().acquire() as conn:
        rows = (
            await conn.execute_core(
                select(demo_sandboxes.c.org_id).where(
                    demo_sandboxes.c.kind == VISITOR, demo_sandboxes.c.created_at < started
                )
            )
        ).fetchall()
    reaped = []
    for (org_id,) in rows:
        if not is_this_nodes_sandbox(org_id):
            continue  # another node's
        try:
            await reap(org_id)
        except Exception:  # allow-ble: one sandbox that cannot be removed must not keep the others; logged with its cause, and its idle expiry reaps it
            log.exception("demo sandbox %s of an earlier release could not be reaped", org_id)
            continue
        reaped.append(org_id)
    mark.parent.mkdir(parents=True, exist_ok=True)
    mark.write_text(running + "\n")
    return reaped


async def housekeep(supervisor_used: datetime, busy: bool, started: datetime) -> list[str]:
    """Under process-per-sandbox (REQ-2006, amended 2026-11-30), in the one process the supervisor
    designates (sandbox_supervisor.Housekeeping), once a minute: what the single tier process's
    startup and scheduler ran once -- the visitors' sandboxes of an earlier release reaped (once per
    release, by its mark), the sandboxes past their expiry reaped, and the VM suspended when the
    tier is idle. The VM's idle window counts from ``supervisor_used``, when the supervisor last saw
    any of its processes asked for (each sandbox's requests, each open), or from now while
    templates are being prepared (``busy``). ``started``: when the supervisor started, the tier's
    start. The sandboxes reaped."""
    from provisa import sandbox_wake
    from provisa.api.demo_visits import forget_old

    reaped = await reap_visitors_of_another_release(started)
    reaped += await reap_expired()
    if sandbox_wake.SANDBOX_INSTANCE is not None:
        from provisa.scheduler.jobs import stop_idle_sandbox_vm

        await stop_idle_sandbox_vm(datetime.now(UTC) if busy else supervisor_used)
    # Last: a visit that cannot be deleted must not keep the idle VM running.
    await forget_old()
    return reaped


async def reap_expired() -> list[str]:
    """Reap every sandbox past its idle expiry; the ones reaped."""
    reaped = []
    for org_id in await expired():
        try:
            await reap(org_id)
        except Exception:  # allow-ble: one sandbox that cannot be removed must not keep the others; logged with its cause, and retried at the next pass
            log.exception("demo sandbox %s could not be reaped; retried at the next pass", org_id)
            continue
        reaped.append(org_id)
    return reaped
