# Copyright (c) 2026 Kenneth Stott
# Canary: cfcaebe4-dd78-4ef7-8598-8479a1bd2d4d
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Waking and suspending the sandbox tier's VM (REQ-2006).

Where the sandbox tier runs on a VM of its own, that VM suspends itself when no demo sandbox
has been used for a while, and the UI server resumes it when a request for the tier finds
it down: the VM's Compute Engine instance is resumed (started, if it was stopped) through the API
with this node's own service account (the metadata server's token). Suspended, the VM keeps its
memory: its servers, their built templates and their stores come back as they were in seconds,
where a stop and start booted the VM, its containers and every server again, seeding each demo's
template anew (about eight minutes on cloud, 2026-11-28). The visitor is answered "starting" meanwhile. A tier
still refusing connections past what a cold start takes is not starting, and is said to have failed
(:func:`refused`)."""

from __future__ import annotations

import asyncio
import logging
import os
import threading
import time
from datetime import UTC, datetime

import httpx

#: The sandbox tier's Compute Engine instance, ``projects/<p>/zones/<z>/instances/<name>``.
#: Unset where the tier runs on this node, which then has nothing to start.
#: The compose passes the variable on every node, empty where there is no such VM.
SANDBOX_INSTANCE = os.environ.get("PROVISA_SANDBOX_INSTANCE") or None

_METADATA_TOKEN = (
    "http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/token"
)
_COMPUTE = "https://compute.googleapis.com/compute/v1/"
#: Instance states a start brings back (SUSPENDED, the idle suspend's, is resumed instead).
_STOPPED = frozenset({"TERMINATED", "STOPPED"})
#: One start call at a time, and none again within this many seconds of the last.
_DEBOUNCE_S = 30.0
#: A VM found STOPPING (its idle stop under way) cannot be started yet: it is looked at again
#: every this many seconds and started once it is down, for at most _STOPPING_LIMIT_S.
_STOPPING_POLL_S = 5.0
_STOPPING_LIMIT_S = 300.0

#: How long a tier may refuse connections, from when its VM was last found down, before it is said
#: to have failed: over the cold start the front door states (front-door/proxy.py: about five
#: minutes; measured 2026-10-31, the VM about two of them), so a slow start is not called a failure.
FAILED_AFTER_S = 600.0
#: A refusal this long after the tier's last one is a new outage: no request reached it meanwhile
#: to say it had come back.
REFUSAL_GAP_S = 900.0

#: A wall clock that advanced this many seconds more than the monotonic clock between two looks
#: (:func:`resumed_at`) says the VM was suspended between them: CLOCK_MONOTONIC does not count the
#: time a suspended VM is paused, and the wall clock does. Far above any scheduling delay.
RESUME_GAP_S = 60.0

_log = logging.getLogger(__name__)
_claim = threading.Lock()
_last_call = float("-inf")
#: The one task following a stopping VM to its start; held so the loop does not drop it.
_followers: set[asyncio.Task] = set()
#: Each tier refusing connections: when that was first counted from, and when it last did.
_refused: dict[str, tuple[float, float]] = {}


async def wake(instance: str) -> str:
    """Start ``instance`` if it is stopped (resume it if suspended) and return the state it was
    found in. A failed call to the metadata server or the Compute API raises."""
    async with _client() as client:
        token = (
            await _ok(
                client.get(_METADATA_TOKEN, headers={"Metadata-Flavor": "Google"}),
                "the metadata server's token",
            )
        ).json()["access_token"]
        auth = {"Authorization": f"Bearer {token}"}
        found = await _ok(client.get(_COMPUTE + instance, headers=auth), instance)
        status = found.json()["status"]
        if status == "STOPPING":
            _follow_stop(instance)
            return status
        verb = "start" if status in _STOPPED else "resume" if status == "SUSPENDED" else None
        if verb is None or not _claimed():
            return status
        await _ok(client.post(f"{_COMPUTE}{instance}/{verb}", headers=auth), f"{verb} {instance}")
        return status


async def suspend(instance: str) -> None:
    """Suspend ``instance`` -- the sandbox tier suspending its own VM when it has been idle
    (provisa.scheduler.jobs.stop_idle_sandbox_vm). A failed call raises."""
    async with _client() as client:
        token = (
            await _ok(
                client.get(_METADATA_TOKEN, headers={"Metadata-Flavor": "Google"}),
                "the metadata server's token",
            )
        ).json()["access_token"]
        await _ok(
            client.post(
                f"{_COMPUTE}{instance}/suspend", headers={"Authorization": f"Bearer {token}"}
            ),
            f"suspend {instance}",
        )


#: The clocks at this process's last look (wall, monotonic), and when it last saw the VM resume.
_clocks: tuple[float, float] | None = None
_resumed: datetime | None = None
_wall = time.time
_monotonic = time.monotonic


def resumed_at() -> datetime | None:
    """When this VM last resumed from a suspend, as far as this process has seen: None when it has
    not been suspended since the process started. Looked at once a minute by the idle job, which
    counts a resume as a start: the request that resumed the VM has not reached its sandbox yet,
    and every use recorded before the suspend is older than the idle window."""
    global _clocks, _resumed
    wall, mono = _wall(), _monotonic()
    with _claim:
        if _clocks is not None and (wall - _clocks[0]) - (mono - _clocks[1]) > RESUME_GAP_S:
            _resumed = datetime.fromtimestamp(wall, UTC)
        _clocks = (wall, mono)
        return _resumed


def refused(base: str, found: str) -> float:
    """The tier at ``base`` refused a connection, its VM found ``found``: how many seconds it has
    been refusing since the VM was last found down, or since it last answered."""
    now = time.monotonic()
    with _claim:
        first, last = _refused.get(base, (now, now))
        if found != "RUNNING" or now - last > REFUSAL_GAP_S:
            first = now
        _refused[base] = (first, now)
    return now - first


def answered(base: str) -> None:
    """The tier at ``base`` answered: it is up, whatever it refused before."""
    with _claim:
        _refused.pop(base, None)


def _follow_stop(instance: str) -> None:
    """A request found the VM stopping: start it once it is down, after this request has been
    answered "starting" -- nothing else would, unless another request came. One follower at a
    time; a failure is logged, as the request that asked has long been answered."""
    with _claim:
        if _followers:
            return
        task = asyncio.get_running_loop().create_task(_start_once_stopped(instance))
        _followers.add(task)
    task.add_done_callback(_followed)


async def _start_once_stopped(instance: str) -> None:
    deadline = time.monotonic() + _STOPPING_LIMIT_S
    while True:
        await asyncio.sleep(_STOPPING_POLL_S)
        # wake() starts it once it is down; while it is still stopping it finds this task
        # already following and returns.
        if await wake(instance) != "STOPPING":
            return
        if time.monotonic() > deadline:
            raise RuntimeError(f"{instance} still STOPPING after {_STOPPING_LIMIT_S:.0f}s")


def _followed(task: asyncio.Task) -> None:
    with _claim:
        _followers.discard(task)
    if not task.cancelled() and task.exception() is not None:
        _log.error(
            "the sandbox tier's VM was not started after it stopped", exc_info=task.exception()
        )


def _claimed() -> bool:
    """Whether this caller makes the start call: none was made within ``_DEBOUNCE_S``. Every
    request that finds the VM down asks; one of them starts it."""
    global _last_call
    with _claim:
        now = time.monotonic()
        if now - _last_call < _DEBOUNCE_S:
            return False
        _last_call = now
        return True


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=10)


async def _ok(sent, what: str) -> httpx.Response:
    response = await sent
    if response.status_code >= 400:
        raise RuntimeError(f"{what}: {response.status_code} {response.text[:300]}")
    return response
