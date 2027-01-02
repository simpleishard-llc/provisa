# Copyright (c) 2026 Kenneth Stott
# Canary: d7b02a92-0740-4ead-a787-5031f916fd2e
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2006: the sandbox supervisor starts at most ``PROVISA_SANDBOX_STARTS_AT_ONCE`` children at a
time, and a child a visitor's request asks for starts ahead of the templates the templates' order
starts in the background. On the sandbox VM (8 vCPUs) ~31 template processes started at once spent
over 3 minutes each before their app's startup began, and a visitor's open answered 504 at the
240 s ready limit."""

# Requirements: REQ-2006

from __future__ import annotations

import asyncio
import collections
import os
import sys
import time
from pathlib import Path

import httpx
import pytest

from provisa import sandbox_supervisor
from provisa.core.sandbox_pg_budget import CHILD_POOL_FLOOR, child_connections
from provisa.sandbox_supervisor import Supervisor, SupervisorError

#: A child that becomes ready ``argv[2]`` seconds after its start (``hang``: never), then answers
#: /live. It serves each connection on its own thread, as a real child (uvicorn) does: a
#: one-at-a-time server blocks on a connection that sends no request (a probe whose 1 s connect
#: timeout fired on a loaded runner after the handshake completed), so every later probe timed
#: out and the child never looked ready.
_CHILD = """
import sys, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

if sys.argv[2] == "hang":
    time.sleep(3600)
time.sleep(float(sys.argv[2]))


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("content-length", "0")
        self.end_headers()

    def log_message(self, *args):
        pass


ThreadingHTTPServer(("127.0.0.1", int(sys.argv[1])), Handler).serve_forever()
"""

T1, T2, T3 = "sbxtplweblogs", "sbxtplfiles", "sbxtplsonnets"
S1, S2, S3 = "sbx0123456789ab", "sbxba9876543210", "sbx00112233aabb"


def _free_ports(count: int) -> range:
    from provisa.core.port_lease import lease_run

    first = lease_run(count)
    return range(first, first + count)


class _Recorder:
    """Each org's process start and first ready answer, in monotonic seconds."""

    def __init__(self) -> None:
        self.spawned: dict[str, float] = {}
        self.order: list[str] = []
        self.ready: dict[str, float] = {}
        self.by_port: dict[int, str] = {}

    def starting_at(self, moment: float) -> int:
        """How many children were started and not yet ready at ``moment``."""
        return sum(
            1
            for org, at in self.spawned.items()
            if at <= moment < self.ready.get(org, float("inf"))
        )

    def most_starting(self) -> int:
        return max(self.starting_at(at) for at in self.spawned.values())


def _supervisor(
    tmp_path: Path,
    recorder: _Recorder,
    *,
    starts_at_once: int,
    delays: dict[str, str],
    max_children: int = 6,
    ready_timeout_s: float = 20.0,
) -> Supervisor:
    script = tmp_path / "child.py"
    script.write_text(_CHILD)

    def _command(org: str, port: int) -> list[str]:
        recorder.spawned[org] = time.monotonic()
        recorder.order.append(org)
        recorder.by_port[port] = org
        return [sys.executable, str(script), str(port), delays[org]]

    async def _probe(port: int) -> bool:
        try:
            async with httpx.AsyncClient(timeout=1.0) as client:
                ok = (await client.get(f"http://127.0.0.1:{port}/live")).status_code == 200
        except httpx.HTTPError:
            return False
        org = recorder.by_port[port]
        if ok and org not in recorder.ready:
            recorder.ready[org] = time.monotonic()
        return ok

    return Supervisor(
        _command,
        _free_ports(max_children),
        _probe,
        admit=lambda _org: None,
        max_children=max_children,
        telemetry_root=tmp_path / "telemetry",
        pg_connections=max_children * child_connections(CHILD_POOL_FLOOR),
        starts_at_once=starts_at_once,
        ready_timeout_s=ready_timeout_s,
        env=dict(os.environ),
    )


async def _until_spawned(recorder: _Recorder, count: int) -> None:
    while len(recorder.order) < count:
        await asyncio.sleep(0.02)


async def test_no_more_children_are_starting_at_once_than_the_bound(tmp_path):
    recorder = _Recorder()
    orgs = [T1, T2, T3, S1, S2]
    supervisor = _supervisor(
        tmp_path, recorder, starts_at_once=2, delays=dict.fromkeys(orgs, "1.0")
    )
    try:
        await asyncio.gather(*(supervisor.ensure(org) for org in orgs))
        assert set(recorder.ready) == set(orgs)
        assert recorder.most_starting() == 2
        assert supervisor.starting() == set()
        assert supervisor.start_queue() == []
    finally:
        await supervisor.stop_all()


async def test_a_visitors_child_starts_ahead_of_the_background_templates(tmp_path):
    recorder = _Recorder()
    supervisor = _supervisor(
        tmp_path,
        recorder,
        starts_at_once=1,
        delays={T1: "1.0", T2: "0.2", T3: "0.2", S1: "0.2"},
    )
    try:
        background = [
            asyncio.ensure_future(supervisor.ensure(org, background=True)) for org in (T1, T2, T3)
        ]
        await _until_spawned(recorder, 1)
        assert supervisor.start_queue() == [T2, T3]
        visitor = asyncio.ensure_future(supervisor.ensure(S1))
        await asyncio.sleep(0.1)
        assert supervisor.start_queue() == [S1, T2, T3]
        assert supervisor.routes()[S1]["queued"] is True
        await asyncio.gather(visitor, *background)
        assert recorder.order == [T1, S1, T2, T3]
    finally:
        await supervisor.stop_all()


async def test_a_request_for_a_queued_template_moves_it_ahead(tmp_path):
    """An open needs its demo's template: the UI server asks for it, and it starts next."""
    recorder = _Recorder()
    supervisor = _supervisor(
        tmp_path,
        recorder,
        starts_at_once=1,
        delays={T1: "1.0", T2: "0.2", T3: "0.2"},
    )
    try:
        background = [
            asyncio.ensure_future(supervisor.ensure(org, background=True)) for org in (T1, T2, T3)
        ]
        await _until_spawned(recorder, 1)
        opened = asyncio.ensure_future(supervisor.ensure(T3))
        await asyncio.sleep(0.1)
        assert supervisor.start_queue() == [T3, T2]
        await asyncio.gather(opened, *background)
        assert recorder.order == [T1, T3, T2]
    finally:
        await supervisor.stop_all()


async def test_the_ready_limit_counts_from_the_childs_start_not_its_queueing(tmp_path):
    """Each child starts within the limit; the second waits its turn first, longer than the limit
    from its call, and is still served. Each child's ready time is its interpreter's start plus
    its delay: the limit leaves 2 s for that start, which on a loaded runner (the unit suite's
    workers beside it) took over the 1 s it once had, and the child was given up."""
    recorder = _Recorder()
    delay, limit = 3.0, 5.0
    supervisor = _supervisor(
        tmp_path,
        recorder,
        starts_at_once=1,
        delays={S1: str(delay), S2: str(delay)},
        ready_timeout_s=limit,
    )
    try:
        called = time.monotonic()
        await asyncio.gather(supervisor.ensure(S1), supervisor.ensure(S2))
        assert recorder.ready[recorder.order[1]] - called > limit
    finally:
        await supervisor.stop_all()


async def test_a_child_never_ready_gives_its_start_up_at_its_ready_limit(tmp_path):
    recorder = _Recorder()
    supervisor = _supervisor(
        tmp_path,
        recorder,
        starts_at_once=1,
        delays={S1: "hang", S2: "0.2"},
        ready_timeout_s=1.5,
    )
    try:
        hung = asyncio.ensure_future(supervisor.ensure(S1))
        await _until_spawned(recorder, 1)
        served = asyncio.ensure_future(supervisor.ensure(S2))
        with pytest.raises(SupervisorError) as refused:
            await hung
        assert refused.value.code == "sandbox.process_not_ready"
        await served
        assert recorder.order == [S1, S2]
    finally:
        await supervisor.stop_all()


async def test_a_queued_child_stopped_before_its_start_is_never_started(tmp_path):
    recorder = _Recorder()
    supervisor = _supervisor(
        tmp_path, recorder, starts_at_once=1, delays={S1: "1.0", S2: "0.2", S3: "0.2"}
    )
    try:
        first = asyncio.ensure_future(supervisor.ensure(S1))
        await _until_spawned(recorder, 1)
        dropped = asyncio.ensure_future(supervisor.ensure(S2))
        kept = asyncio.ensure_future(supervisor.ensure(S3))
        await asyncio.sleep(0.1)
        assert await supervisor.stop(S2)
        with pytest.raises(SupervisorError) as refused:
            await dropped
        assert refused.value.code == "sandbox.process_stopped"
        await asyncio.gather(first, kept)
        assert recorder.order == [S1, S3]
    finally:
        await supervisor.stop_all()


def test_the_bound_is_a_count_or_the_cpus_the_supervisor_may_run_on(monkeypatch):
    monkeypatch.setenv(sandbox_supervisor.STARTS_ENV, "3")
    assert sandbox_supervisor.starts_at_once_from_env() == 3
    monkeypatch.setenv(sandbox_supervisor.STARTS_ENV, "cpus")
    assert sandbox_supervisor.starts_at_once_from_env() == sandbox_supervisor.machine_cpus() >= 1
    monkeypatch.setenv(sandbox_supervisor.STARTS_ENV, "0")
    with pytest.raises(ValueError, match="at least 1"):
        sandbox_supervisor.starts_at_once_from_env()
    monkeypatch.delenv(sandbox_supervisor.STARTS_ENV)
    with pytest.raises(KeyError):
        sandbox_supervisor.starts_at_once_from_env()


# ── a waiting visitor's place in line (REQ-2006, amended 2026-12-01) ─────────


async def test_a_waiting_childs_place_counts_only_the_starts_ahead_of_it(tmp_path):
    """A visitor's child counts the other request-asked children ahead of it, never the templates
    the order starts in the background; with no recent starts there is no estimate."""
    recorder = _Recorder()
    supervisor = _supervisor(
        tmp_path,
        recorder,
        starts_at_once=1,
        delays={T1: "1.0", T2: "0.2", S1: "0.2", S2: "0.2"},
    )
    try:
        waiting = [asyncio.ensure_future(supervisor.ensure(T1, background=True))]
        await _until_spawned(recorder, 1)
        waiting.append(asyncio.ensure_future(supervisor.ensure(T2, background=True)))
        await asyncio.sleep(0.05)
        waiting.append(asyncio.ensure_future(supervisor.ensure(S1)))
        await asyncio.sleep(0.05)
        waiting.append(asyncio.ensure_future(supervisor.ensure(S2)))
        await asyncio.sleep(0.1)
        assert supervisor.queue_place(S1) == {"position": 1, "estimated_seconds": None}
        assert supervisor.queue_place(S2) == {"position": 2, "estimated_seconds": None}
        assert supervisor.queue_place(T2) == {"position": 3, "estimated_seconds": None}
        # Starting, not waiting: no place in line.
        assert supervisor.queue_place(T1) is None
        assert supervisor.queue_place(S3) is None
        await asyncio.gather(*waiting)
        assert all(supervisor.queue_place(org) is None for org in (T1, T2, S1, S2))
    finally:
        await supervisor.stop_all()


async def test_each_start_is_timed_and_the_estimate_waits_for_enough_of_them(tmp_path):
    recorder = _Recorder()
    orgs = [S1, S2, S3]
    supervisor = _supervisor(
        tmp_path, recorder, starts_at_once=3, delays=dict.fromkeys(orgs, "0.3")
    )
    try:
        await supervisor.ensure(S1)
        await supervisor.ensure(S2)
        assert supervisor.average_start_s() is None
        await supervisor.ensure(S3)
        average = supervisor.average_start_s()
        assert average is not None
        measured = [recorder.ready[org] - recorder.spawned[org] for org in orgs]
        assert 0.3 <= average <= max(measured) + 1.0
    finally:
        await supervisor.stop_all()


async def test_the_estimate_is_a_recent_average_start_per_turn_of_starts_at_once(tmp_path):
    recorder = _Recorder()
    delays = {T1: "hang", T2: "hang", S1: "0.2", S2: "0.2", S3: "0.2"}
    supervisor = _supervisor(tmp_path, recorder, starts_at_once=2, delays=delays)
    try:
        for seconds in (40.0, 60.0, 50.0):
            supervisor._start_times.append(seconds)
        assert supervisor.average_start_s() == 50.0
        hung = [asyncio.ensure_future(supervisor.ensure(org)) for org in (T1, T2)]
        await _until_spawned(recorder, 2)
        waiting = [asyncio.ensure_future(supervisor.ensure(org)) for org in (S1, S2, S3)]
        await asyncio.sleep(0.1)
        # Two start at a time: the first two in line wait one start, the third two.
        assert supervisor.queue_place(S1) == {"position": 1, "estimated_seconds": 50}
        assert supervisor.queue_place(S2) == {"position": 2, "estimated_seconds": 50}
        assert supervisor.queue_place(S3) == {"position": 3, "estimated_seconds": 100}
        for task in (*hung, *waiting):
            task.cancel()
    finally:
        await supervisor.stop_all()


async def test_the_http_surface_says_a_childs_place_and_starts_nothing(tmp_path):
    recorder = _Recorder()
    supervisor = _supervisor(tmp_path, recorder, starts_at_once=1, delays={S1: "1.0", S2: "0.2"})
    app = sandbox_supervisor.build_app(supervisor)
    transport = httpx.ASGITransport(app=app)
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://sup") as client:
            missing = await client.get(f"/children/{S2}")
            assert missing.status_code == 404
            assert missing.json()["code"] == "sandbox.no_process"
            assert recorder.order == []
            first = asyncio.ensure_future(supervisor.ensure(S1))
            await _until_spawned(recorder, 1)
            second = asyncio.ensure_future(supervisor.ensure(S2))
            await asyncio.sleep(0.1)
            waiting = (await client.get(f"/children/{S2}")).json()
            assert waiting["ready"] is False
            assert waiting["queued"] == {"position": 1, "estimated_seconds": None}
            starting = (await client.get(f"/children/{S1}")).json()
            assert (starting["ready"], starting["queued"]) == (False, None)
            await asyncio.gather(first, second)
            done = (await client.get(f"/children/{S2}")).json()
            assert (done["ready"], done["queued"]) == (True, None)
            # How it came up goes with its port: what a sandbox's open says of its own process.
            asked = (await client.put(f"/children/{S2}")).json()
            assert asked["port"] == done["port"] and "template_start" not in asked
            assert asked["start"]["waited_s"] >= 0.5  # behind the first, which took a second
            assert asked["start"]["start_s"] >= 0.2 and asked["start"]["ready_at"] > 0
    finally:
        await supervisor.stop_all()


async def test_the_http_surface_says_a_templates_place_among_those_waiting_for_their_turn(
    tmp_path,
):
    """REQ-2006: a template's process that is up but waits for its turn to be prepared says its
    place (``turn``), which its visitor is told; a sandbox's has no such line."""
    from types import SimpleNamespace

    place = {"position": 2, "estimated_seconds": 60}

    class _Order:
        def place(self, name: str) -> dict | None:
            return place if f"sbxtpl{name}" == T1 else None

        def prefer(self, name: str) -> None:
            pass

        async def run(self) -> None:
            await asyncio.sleep(3600)

    async def tier():
        return _Order(), SimpleNamespace(run=_Order().run)

    supervisor = _supervisor(
        tmp_path, _Recorder(), starts_at_once=2, delays={T1: "0", T2: "0", S1: "0"}
    )
    app = sandbox_supervisor.build_app(supervisor, tier)  # type: ignore[arg-type]
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://sup") as client:
            for org in (T1, T2, S1):
                assert (await client.put(f"/children/{org}")).status_code == 200
            turns = [(await client.get(f"/children/{org}")).json()["turn"] for org in (T1, T2, S1)]
            assert turns == [place, None, None]


async def _started_ahead(supervisor: Supervisor) -> list[str]:
    return [org for org in supervisor.routes() if not org.startswith("sbxtpl")]


async def test_an_open_of_a_stopped_template_starts_its_sandboxs_process_at_the_same_time(
    tmp_path,
):
    """REQ-2006: a demo idle long enough has no process, and its open started the template's and
    then, after it, the sandbox's own: two whole starts before a visitor was in."""
    import psutil

    recorder = _Recorder()
    supervisor = _supervisor(
        tmp_path, recorder, starts_at_once=2, delays=collections.defaultdict(lambda: "0.5")
    )
    app = sandbox_supervisor.build_app(supervisor)
    transport = httpx.ASGITransport(app=app)
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://sup") as client:
            # A status ask, or any other, starts the template's alone.
            assert (await client.put(f"/children/{T2}")).status_code == 200
            assert await _started_ahead(supervisor) == []
            assert (await client.post("/ahead/files")).json() == {"org": None}

            # Two visitors at once: one start of the template's, and one process ahead.
            opened = await asyncio.gather(
                *(client.put(f"/children/{T1}", params={"opening": "1"}) for _ in range(2))
            )
            assert [answer.status_code for answer in opened] == [200, 200]
            (ahead,) = await _started_ahead(supervisor)
            assert recorder.spawned[ahead] < recorder.ready[T1]
            assert recorder.spawned[T1] < recorder.spawned[ahead]  # the template's goes first
            assert supervisor.open_sandboxes("weblogs") == {ahead}

            # The first open takes it; the second starts one of its own.
            assert (await client.post("/ahead/weblogs")).json() == {"org": ahead}
            assert (await client.post("/ahead/weblogs")).json() == {"org": None}
            taken = await client.put(f"/children/{ahead}", params={"demo": "weblogs"})
            assert taken.status_code == 200 and recorder.order.count(ahead) == 1
            # It is told its demo: it has no record in the control plane to read it from yet.
            named = psutil.Process(taken.json()["pid"]).environ()["PROVISA_SANDBOX_DEMO"]
            assert named == "weblogs"

            # The template's process ready, an open starts nothing ahead: its own is next.
            await client.put(f"/children/{T1}", params={"opening": "1"})
            assert await _started_ahead(supervisor) == [ahead]
    finally:
        await supervisor.stop_all()


async def test_a_process_started_ahead_that_no_open_takes_is_discarded(tmp_path, monkeypatch):
    monkeypatch.setattr(sandbox_supervisor, "AHEAD_KEPT_S", 0.2)
    recorder = _Recorder()
    supervisor = _supervisor(
        tmp_path, recorder, starts_at_once=2, delays=collections.defaultdict(lambda: "0")
    )
    try:
        supervisor.start_ahead("weblogs")
        await _until_spawned(recorder, 1)
        (ahead,) = await _started_ahead(supervisor)
        async with asyncio.timeout(20):
            while supervisor.open_sandboxes("weblogs"):
                await asyncio.sleep(0.05)
        assert await _started_ahead(supervisor) == []
        assert not supervisor.telemetry_folder(ahead).exists()
        assert supervisor.claim("weblogs") is None
    finally:
        await supervisor.stop_all()


async def test_no_process_is_started_ahead_without_places_for_it_and_its_template(tmp_path):
    recorder = _Recorder()
    supervisor = _supervisor(
        tmp_path,
        recorder,
        starts_at_once=2,
        delays=collections.defaultdict(lambda: "0"),
        max_children=2,
    )
    try:
        await supervisor.ensure(T2)
        supervisor.start_ahead("weblogs")  # one place left: the template's
        await supervisor.ensure(T1)
        assert recorder.order == [T2, T1] and supervisor.claim("weblogs") is None
    finally:
        await supervisor.stop_all()


def _keeping(tmp_path: Path, recorder: _Recorder, *, max_children: int = 6) -> Supervisor:
    return _supervisor(
        tmp_path,
        recorder,
        starts_at_once=2,
        delays=collections.defaultdict(lambda: "0"),
        max_children=max_children,
    )


async def _kept_ready(supervisor: Supervisor) -> str:
    """The one sandbox whose process no open has taken, once it is ready."""
    async with asyncio.timeout(20):
        while True:
            ready = [
                org
                for org, child in supervisor.routes().items()
                if not org.startswith("sbxtpl") and child["ready"] and org not in _TAKEN
            ]
            if ready:
                (org,) = ready
                return org
            await asyncio.sleep(0.02)


_TAKEN: set[str] = set()


@pytest.fixture(autouse=True)
def _none_taken():
    _TAKEN.clear()


async def test_an_open_of_any_demo_takes_the_process_kept_for_the_next(tmp_path):
    """REQ-2006: an open whose template was ready still waited for a whole process to start, its
    imports and the app's creation: on the sandbox VM 85 to 126 seconds of 113 to 179."""
    import psutil

    recorder = _Recorder()
    supervisor = _keeping(tmp_path, recorder)
    app = sandbox_supervisor.build_app(supervisor)
    transport = httpx.ASGITransport(app=app)
    try:
        await supervisor.ensure(T1)
        supervisor.keep_next()
        kept = await _kept_ready(supervisor)
        # Its demo is not known yet, and it is told so.
        pid = supervisor.routes()[kept]["pid"]
        assert psutil.Process(pid).environ()["PROVISA_SANDBOX_DEMO"] == ""
        async with httpx.AsyncClient(transport=transport, base_url="http://sup") as client:
            assert (await client.post("/ahead/weblogs")).json() == {"org": kept}
            _TAKEN.add(kept)
            taken = await client.put(f"/children/{kept}", params={"demo": "weblogs"})
        assert taken.json()["pid"] == pid and recorder.order.count(kept) == 1
        assert supervisor.open_sandboxes("weblogs") == {kept}
        # Another is started for the one after it, whichever its demo.
        following = await _kept_ready(supervisor)
        assert following != kept and supervisor.claim("files") == following
    finally:
        await supervisor.stop_all()


async def test_an_open_of_a_stopped_template_takes_the_kept_process_and_starts_no_other(tmp_path):
    recorder = _Recorder()
    supervisor = _keeping(tmp_path, recorder)
    try:
        supervisor.keep_next()
        kept = await _kept_ready(supervisor)
        supervisor.start_ahead("weblogs")
        assert await _started_ahead(supervisor) == [kept]
        assert supervisor.claim("weblogs") == kept
    finally:
        await supervisor.stop_all()


async def test_the_process_kept_for_the_next_open_gives_its_place_to_a_child_asked_for(tmp_path):
    recorder = _Recorder()
    supervisor = _keeping(tmp_path, recorder, max_children=3)
    try:
        supervisor.keep_next()
        kept = await _kept_ready(supervisor)
        for org in (T1, T2, T3):
            await supervisor.ensure(org)
        assert set(supervisor.routes()) == {T1, T2, T3}
        assert supervisor.claim("weblogs") is None
        assert not supervisor.telemetry_folder(kept).exists()
        # A place left again is not its own until two are: the last stays a visitor's.
        await supervisor.discard(T3)
        assert await _started_ahead(supervisor) == []
        await supervisor.discard(T2)
        await _kept_ready(supervisor)
    finally:
        await supervisor.stop_all()


async def test_the_process_kept_for_the_next_open_is_never_stopped_idle(tmp_path):
    recorder = _Recorder()
    supervisor = _keeping(tmp_path, recorder)
    try:
        supervisor.keep_next()
        kept = await _kept_ready(supervisor)
        await supervisor.ensure(S1, demo="weblogs")
        assert await supervisor.stop_idle(0, prepared=()) == [S1]
        assert set(supervisor.routes()) == {kept}
    finally:
        await supervisor.stop_all()
