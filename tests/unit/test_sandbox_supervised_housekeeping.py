# Copyright (c) 2026 Kenneth Stott
# Canary: c33e0ed6-8f21-43c3-8110-ffe421a5c8ae
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2006 (amended 2026-11-30): under process-per-sandbox, what the single tier process ran once
runs once -- the reapers and the VM idle stop in the one process the supervisor designates, the
demos' connector bundles and embedding models in each template's process for its own demo only --
reaping a sandbox stops its process before its folder goes, a sandbox's process idle past the
idle limit is stopped by the supervisor, and the supervisor reads the settings page's stored
values. Without a supervisor the tier process does all of it, as before."""

# Requirements: REQ-2006

from __future__ import annotations

import contextlib
import json
import logging
import threading
import os
import socket
import sys
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse

from provisa.api import app_startup, demo_sandbox, demo_templates, sandbox_process
from provisa.api.errors import ApiError
from provisa.core import deployment_settings, settings_registry
from provisa.core.database import Database, create_engine_from_url
from provisa.core.sandbox_pg_budget import CHILD_POOL_FLOOR, child_connections
from provisa import sandbox_supervisor
from provisa.sandbox_supervisor import OPEN_KEY_ENV, Supervisor

pytestmark = pytest.mark.unit

KEY = "the-supervisors-key"
TEMPLATE_A, TEMPLATE_B = "sbxtplchurn", "sbxtplweblogs"
SANDBOX_A, SANDBOX_B = "sbx0123456789ab", "sbxba9876543210"

_CHILD = """
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("content-length", "0")
        self.end_headers()

    def log_message(self, *args):
        pass


ThreadingHTTPServer(("127.0.0.1", int(sys.argv[1])), Handler).serve_forever()
"""


def _supervised(monkeypatch, org: str) -> None:
    monkeypatch.setenv("PROVISA_SANDBOX_TIER", "true")
    monkeypatch.setenv("PROVISA_SANDBOX_SUPERVISOR_URL", "http://supervisor.test:9300")
    monkeypatch.setenv("PROVISA_SANDBOX_ORG", org)
    monkeypatch.setenv(OPEN_KEY_ENV, KEY)


def _one_process(monkeypatch) -> None:
    monkeypatch.setenv("PROVISA_SANDBOX_TIER", "true")
    for var in ("PROVISA_SANDBOX_SUPERVISOR_URL", "PROVISA_SANDBOX_ORG"):
        monkeypatch.delenv(var, raising=False)


# ── 1. the reapers and the VM idle stop, once for the tier ────────────────────


class _Scheduler:
    def __init__(self) -> None:
        self.jobs: list[str] = []
        self.started = False

    def add_job(self, _func: Any, **kwargs: Any) -> None:
        self.jobs.append(kwargs["id"])

    def start(self) -> None:
        self.started = True


@pytest.fixture
def scheduler(monkeypatch):
    from provisa import sandbox_wake
    from provisa.api.app import state

    made = _Scheduler()
    monkeypatch.setattr("provisa.scheduler.jobs.new_scheduler", lambda _holders: made)
    monkeypatch.setattr(app_startup, "_scheduler_holders", lambda _state: None)
    monkeypatch.setattr(state, "_scheduler", getattr(state, "_scheduler", None), raising=False)
    monkeypatch.setattr(sandbox_wake, "SANDBOX_INSTANCE", "sandbox-vm")
    monkeypatch.setenv("PROVISA_SANDBOX_IDLE_STOP_SECONDS", "900")
    return made


@pytest.mark.parametrize("org", [TEMPLATE_A, SANDBOX_A])
def test_no_supervised_process_schedules_the_reaper_or_the_vm_idle_stop(
    monkeypatch, scheduler, org
):
    _supervised(monkeypatch, org)
    app_startup._start_scheduler(logging.getLogger(__name__))
    assert scheduler.started
    assert "sandbox_reap" not in scheduler.jobs
    assert "sandbox_vm_idle_stop" not in scheduler.jobs
    assert "sandbox_late_templates" in scheduler.jobs  # its own template's, as before


def test_the_one_tier_process_schedules_the_reaper_and_the_vm_idle_stop(monkeypatch, scheduler):
    _one_process(monkeypatch)
    app_startup._start_scheduler(logging.getLogger(__name__))
    assert scheduler.started
    assert {"sandbox_reap", "sandbox_vm_idle_stop"} <= set(scheduler.jobs)


class _Rows:
    def fetchone(self) -> None:
        return None  # no record left: the folder and the org are still removed


class _Conn:
    async def __aenter__(self) -> "_Conn":
        return self

    async def __aexit__(self, *exc: Any) -> bool:
        return False

    async def execute_core(self, _statement: Any) -> _Rows:
        return _Rows()


class _Pool:
    def acquire(self) -> _Conn:
        return _Conn()


@pytest.fixture
def reaping(monkeypatch, tmp_path):
    """Reaping SANDBOX_A, each step recorded with whether its folder was still there."""
    from provisa.core import model_change, org_files

    folder = tmp_path / "orgs" / SANDBOX_A
    folder.mkdir(parents=True)
    (folder / "store.duckdb").write_bytes(b"")
    steps: list[tuple[str, bool]] = []

    async def _stop(org_id: str) -> None:
        steps.append((f"process of {org_id} stopped", folder.exists()))

    async def _destroy(org_id: str) -> None:
        steps.append((f"org {org_id} destroyed", folder.exists()))

    @contextlib.asynccontextmanager
    async def _scope(_what: str):
        yield

    monkeypatch.setattr(sandbox_process, "stop", _stop)
    monkeypatch.setattr("provisa.api.admin.orgs_router._admin_pool", lambda: _Pool())
    monkeypatch.setattr("provisa.api.admin.orgs_router.destroy_org", _destroy)
    monkeypatch.setattr(model_change, "scope", _scope)
    monkeypatch.setattr(org_files, "folder", lambda org_id: tmp_path / "orgs" / org_id)
    monkeypatch.setattr("provisa.security.sandbox_egress.forget", lambda _org: None)
    return steps, folder


async def test_reaping_a_supervised_sandbox_stops_its_process_before_its_folder_goes(
    monkeypatch, reaping
):
    steps, folder = reaping
    _supervised(monkeypatch, TEMPLATE_A)
    await demo_sandbox.reap(SANDBOX_A)
    assert steps == [
        (f"process of {SANDBOX_A} stopped", True),
        (f"org {SANDBOX_A} destroyed", True),
    ]
    assert not folder.exists()


async def test_reaping_in_the_one_tier_process_stops_no_process(monkeypatch, reaping):
    steps, folder = reaping
    _one_process(monkeypatch)
    await demo_sandbox.reap(SANDBOX_A)
    assert steps == [(f"org {SANDBOX_A} destroyed", True)]
    assert not folder.exists()


class _Clock:
    def __init__(self) -> None:
        self.now = 1_800_000_000.0

    def __call__(self) -> float:
        return self.now


def _free_ports(count: int) -> range:
    """``count`` consecutive ports leased to this process (provisa/core/port_lease.py), below the
    kernel's ephemeral range: a guessed range inside it was taken by the probe's own outbound
    connection, which connected to itself (``illegal status line: GET /live``) and held the port
    the child then failed to bind."""
    from provisa.core.port_lease import lease_run

    first = lease_run(count)
    return range(first, first + count)


#: How long a test waits for a ready child's answer: the fixture's ready limit.
_ANSWER_LIMIT_S = 20.0


async def _probe(port: int) -> bool:
    try:
        async with httpx.AsyncClient(timeout=1.0) as client:
            return (await client.get(f"http://127.0.0.1:{port}/live")).status_code == 200
    except httpx.HTTPError:
        return False


@pytest.fixture
async def supervisor(tmp_path):
    script = tmp_path / "child.py"
    script.write_text(_CHILD)
    clock = _Clock()
    made = Supervisor(
        lambda _org, port: [sys.executable, str(script), str(port)],
        _free_ports(5),
        _probe,
        admit=lambda _org: None,
        max_children=5,
        telemetry_root=tmp_path / "telemetry",
        pg_connections=5 * child_connections(CHILD_POOL_FLOOR),
        starts_at_once=5,
        ready_timeout_s=_ANSWER_LIMIT_S,
        env=dict(os.environ),
        clock=clock,
    )
    made.clock = clock  # type: ignore[attr-defined]
    try:
        yield made
    finally:
        await made.stop_all()


async def test_a_child_answers_while_another_connection_sends_nothing(supervisor):
    """A probe that gave up after its handshake leaves a connection that sends no request: the
    fake child still answers the next one, as a real child (uvicorn) does."""
    child = await supervisor.ensure(SANDBOX_A)
    with socket.create_connection(("127.0.0.1", child.port)):
        # One request, its error raised: ``_probe``'s one-second limit, made for the supervisor's
        # repeated readiness probe, failed this on a loaded runner (run 52000709646) though the
        # child answered. A child that serves one connection at a time never answers while the
        # silent one is open, however long this waits.
        async with httpx.AsyncClient(timeout=_ANSWER_LIMIT_S) as client:
            answer = await client.get(f"http://127.0.0.1:{child.port}/live")
    assert answer.status_code == 200


async def test_a_sandbox_process_idle_past_the_limit_is_stopped_by_the_supervisor(supervisor):
    clock = supervisor.clock
    for org in (TEMPLATE_A, SANDBOX_A, SANDBOX_B):
        await supervisor.ensure(org)
    clock.now += 3000
    supervisor.note_use(SANDBOX_A)  # a request reached it
    clock.now += 700
    assert await supervisor.stop_idle(3600, prepared=set()) == [SANDBOX_B]
    # A template's process still being prepared is kept.
    assert set(supervisor.routes()) == {TEMPLATE_A, SANDBOX_A}
    assert supervisor.last_used() == datetime.fromtimestamp(clock.now - 700, UTC)


async def test_the_supervisors_surface_counts_a_request_as_use(supervisor):
    from provisa.sandbox_supervisor import build_app

    clock = supervisor.clock
    await supervisor.ensure(SANDBOX_A)
    await supervisor.ensure(SANDBOX_B)
    clock.now += 4000
    transport = httpx.ASGITransport(app=build_app(supervisor))
    async with httpx.AsyncClient(transport=transport, base_url="http://supervisor") as client:
        assert (await client.put(f"/children/{SANDBOX_A}")).status_code == 200
    assert await supervisor.stop_idle(3600, prepared=set()) == [SANDBOX_B]
    assert supervisor.last_used() == datetime.fromtimestamp(clock.now, UTC)


async def test_the_tiers_once_only_work_runs_in_one_designated_process(supervisor):
    for org in (TEMPLATE_B, SANDBOX_A, TEMPLATE_A):
        await supervisor.ensure(org)
    supervisor.note_use(SANDBOX_A)
    ports = supervisor.ports()
    posted: list[tuple[int, dict]] = []

    async def _housekeep(port: int, body: dict) -> dict:
        posted.append((port, body))
        return {"reaped": []}

    busy = {"now": False}
    keeping = sandbox_supervisor.Housekeeping(
        supervisor,
        idle_s=lambda: 3600.0,
        busy=lambda: busy["now"],
        prepared=set,
        housekeep=_housekeep,
        telemetry_days=lambda: 7,
    )
    started = supervisor.started().isoformat()
    supervisor.clock.now += 120  # the passes run a minute and more after the supervisor started
    await keeping.step()
    busy["now"] = True
    await keeping.step()
    used = supervisor.last_used().isoformat()
    # The first ready template's process, once a pass; no other child. Each pass says when the
    # tier started: a sandbox opened since is never reaped as an earlier release's.
    assert posted == [
        (ports[TEMPLATE_A], {"last_used": used, "busy": False, "started": started}),
        (ports[TEMPLATE_A], {"last_used": used, "busy": True, "started": started}),
    ]
    await supervisor.stop(TEMPLATE_A)
    await keeping.step()
    assert posted[-1][0] == ports[TEMPLATE_B]


async def test_with_no_template_process_ready_nothing_is_designated(supervisor):
    await supervisor.ensure(SANDBOX_A)

    async def _housekeep(port: int, body: dict) -> dict:
        raise AssertionError("a sandbox's own process is never designated")

    keeping = sandbox_supervisor.Housekeeping(
        supervisor,
        idle_s=lambda: 3600.0,
        busy=lambda: False,
        prepared=set,
        housekeep=_housekeep,
        telemetry_days=lambda: 7,
    )
    assert await keeping.step() is None


# ── REQ-2006 (amended 2026-12-08): an idle template's process stops, an open starts it again ──

TEMPLATE_C = "sbxtplworldcup"
PREPARED = {"churn", "weblogs", "worldcup"}


class _Starts:
    """Each child's command, counting the starts of each org; an org in ``failing`` exits at
    once with code 3."""

    def __init__(self, script) -> None:
        self.script = script
        self.counts: dict[str, int] = {}
        self.failing: set[str] = set()

    def __call__(self, org: str, port: int) -> list[str]:
        self.counts[org] = self.counts.get(org, 0) + 1
        if org in self.failing:
            return [sys.executable, "-c", "raise SystemExit(3)"]
        return [sys.executable, str(self.script), str(port)]


@pytest.fixture
async def counted(tmp_path):
    script = tmp_path / "child.py"
    script.write_text(_CHILD)
    starts = _Starts(script)
    clock = _Clock()
    made = Supervisor(
        starts,
        _free_ports(5),
        _probe,
        admit=lambda _org: None,
        max_children=5,
        telemetry_root=tmp_path / "telemetry",
        pg_connections=5 * child_connections(CHILD_POOL_FLOOR),
        starts_at_once=5,
        ready_timeout_s=_ANSWER_LIMIT_S,
        restart_backoff_s=0.01,
        env=dict(os.environ),
        clock=clock,
    )
    made.clock = clock  # type: ignore[attr-defined]
    made.starts = starts  # type: ignore[attr-defined]
    try:
        yield made
    finally:
        await made.stop_all()


async def test_an_idle_prepared_template_with_no_sandbox_open_is_stopped(counted):
    for org in (TEMPLATE_A, TEMPLATE_B, TEMPLATE_C):
        await counted.ensure(org)
    counted.clock.now += 3000
    counted.note_use(TEMPLATE_C)  # an open reached it
    counted.clock.now += 700
    # TEMPLATE_A is the designated process (the first ready template's) and is kept; TEMPLATE_C
    # was asked for 700 s ago.
    assert await counted.stop_idle(3600, prepared=PREPARED) == [TEMPLATE_B]
    assert set(counted.routes()) == {TEMPLATE_A, TEMPLATE_C}


async def test_a_template_still_being_prepared_is_kept(counted):
    for org in (TEMPLATE_A, TEMPLATE_B):
        await counted.ensure(org)
    counted.clock.now += 3700
    assert await counted.stop_idle(3600, prepared={"churn"}) == []
    assert set(counted.routes()) == {TEMPLATE_A, TEMPLATE_B}


async def test_a_template_with_an_open_sandbox_is_kept_until_the_sandbox_closes(counted):
    from provisa.sandbox_supervisor import build_app

    for org in (TEMPLATE_A, TEMPLATE_B):
        await counted.ensure(org)
    transport = httpx.ASGITransport(app=build_app(counted))
    async with httpx.AsyncClient(transport=transport, base_url="http://supervisor") as client:
        # The template's open of the sandbox names its demo.
        answer = await client.put(f"/children/{SANDBOX_A}", params={"demo": "weblogs"})
        assert answer.status_code == 200
        assert counted.open_sandboxes("weblogs") == {SANDBOX_A}
        counted.clock.now += 3700
        # The sandbox's process is stopped idle; the sandbox stays open, and its template kept.
        assert await counted.stop_idle(3600, prepared=PREPARED) == [SANDBOX_A]
        assert set(counted.routes()) == {TEMPLATE_A, TEMPLATE_B}
        assert await counted.stop_idle(3600, prepared=PREPARED) == []
        # Closed or reaped: its template is no longer kept for it.
        assert (await client.delete(f"/children/{SANDBOX_A}")).status_code == 200
    assert counted.open_sandboxes("weblogs") == set()
    assert await counted.stop_idle(3600, prepared=PREPARED) == [TEMPLATE_B]


async def test_a_template_is_never_opened_from_a_demo(counted):
    from provisa.sandbox_supervisor import SupervisorError

    with pytest.raises(SupervisorError) as refused:
        await counted.ensure(TEMPLATE_B, demo="weblogs")
    assert refused.value.code == "sandbox.demo_of_template"


async def test_opening_a_demo_whose_template_was_stopped_starts_it_once(counted):
    import asyncio

    from provisa.sandbox_supervisor import build_app

    for org in (TEMPLATE_A, TEMPLATE_B):
        await counted.ensure(org)
    counted.clock.now += 3700
    assert await counted.stop_idle(3600, prepared=PREPARED) == [TEMPLATE_B]
    assert counted.starts.counts[TEMPLATE_B] == 1
    transport = httpx.ASGITransport(app=build_app(counted))
    async with httpx.AsyncClient(
        transport=transport, base_url="http://supervisor", timeout=30.0
    ) as client:
        # Five visitors open the demo at once: each open asks for its template's process.
        answers = await asyncio.gather(*(client.put(f"/children/{TEMPLATE_B}") for _ in range(5)))
    assert [a.status_code for a in answers] == [200] * 5
    assert len({(a.json()["port"], a.json()["pid"]) for a in answers}) == 1
    assert counted.starts.counts[TEMPLATE_B] == 2  # started again once
    assert await _probe(answers[0].json()["port"])  # ready before any open copies from it


async def test_a_template_that_fails_to_start_again_fails_the_open_by_name(counted):
    from provisa.sandbox_supervisor import MAX_RESTARTS, build_app

    for org in (TEMPLATE_A, TEMPLATE_B):
        await counted.ensure(org)
    counted.clock.now += 3700
    assert await counted.stop_idle(3600, prepared=PREPARED) == [TEMPLATE_B]
    counted.starts.failing.add(TEMPLATE_B)
    transport = httpx.ASGITransport(app=build_app(counted))
    async with httpx.AsyncClient(
        transport=transport, base_url="http://supervisor", timeout=60.0
    ) as client:
        answer = await client.put(f"/children/{TEMPLATE_B}")
    assert answer.status_code == 502
    assert answer.json()["code"] == "sandbox.process_failed"
    assert TEMPLATE_B in answer.json()["detail"]
    assert "exit code 3" in answer.json()["detail"]
    assert counted.starts.counts[TEMPLATE_B] == 1 + MAX_RESTARTS
    assert TEMPLATE_B not in counted.routes()


def test_the_templates_order_says_when_the_tier_is_at_work():
    from provisa.sandbox_template_order import TemplateOrder

    async def _never(*_args: Any) -> Any:
        raise AssertionError("not called")

    demos = [SimpleNamespace(name="churn", order=None)]
    order = TemplateOrder(
        demos=lambda: demos,
        children=dict,
        start=_never,
        stop=_never,
        grant=_never,
        report=_never,
        at_once=1,
    )
    assert not order.busy()
    order._take_published()
    assert order.busy()  # waiting for its turn


def _child_app() -> FastAPI:
    app = FastAPI()
    app.include_router(sandbox_process.router)

    @app.exception_handler(ApiError)
    async def _refused(_request: Any, exc: ApiError) -> JSONResponse:
        return JSONResponse(
            {"detail": exc.detail, "code": exc.code, "params": exc.params},
            status_code=exc.status_code,
        )

    return app


async def _post_housekeep(body: dict, key: str = KEY) -> httpx.Response:
    transport = httpx.ASGITransport(app=_child_app(), raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://child") as client:
        return await client.post(
            sandbox_process.HOUSEKEEP_PATH, json=body, headers={sandbox_process.KEY_HEADER: key}
        )


@pytest.fixture
def housekeeper(monkeypatch):
    from provisa import sandbox_wake

    done: list[Any] = []

    async def _of_another_release(started: datetime) -> list[str]:
        done.append(("release before", started))
        return [SANDBOX_B]

    async def _expired() -> list[str]:
        done.append("expired")
        return [SANDBOX_A]

    async def _stop_vm(since: datetime) -> None:
        done.append(("vm idle since", since))

    async def _forget_old():
        done.append("old visits")

    monkeypatch.setattr(demo_sandbox, "reap_visitors_of_another_release", _of_another_release)
    monkeypatch.setattr(demo_sandbox, "reap_expired", _expired)
    monkeypatch.setattr("provisa.api.demo_visits.forget_old", _forget_old)
    monkeypatch.setattr("provisa.scheduler.jobs.stop_idle_sandbox_vm", _stop_vm)
    monkeypatch.setattr(sandbox_wake, "SANDBOX_INSTANCE", "sandbox-vm")
    return done


async def test_the_designated_process_reaps_and_counts_the_vm_idle_from_the_supervisors_use(
    monkeypatch, housekeeper
):
    _supervised(monkeypatch, TEMPLATE_A)
    used = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)
    started = datetime(2026, 11, 30, 11, 0, tzinfo=UTC)
    body = {"last_used": used.isoformat(), "busy": False, "started": started.isoformat()}
    answer = await _post_housekeep(body)
    assert answer.status_code == 200, answer.text
    assert answer.json() == {"reaped": [SANDBOX_B, SANDBOX_A]}
    assert housekeeper == [
        ("release before", started),
        "expired",
        ("vm idle since", used),
        "old visits",
    ]

    housekeeper.clear()
    before = datetime.now(UTC)
    answer = await _post_housekeep({**body, "busy": True})
    assert answer.status_code == 200, answer.text
    # Templates being prepared: the tier is in use now.
    assert housekeeper[-2][1] >= before


async def test_the_housekeeping_route_is_refused_without_the_key_or_outside_a_template(
    monkeypatch, housekeeper
):
    now = datetime.now(UTC).isoformat()
    body = {"last_used": now, "busy": False, "started": now}
    _supervised(monkeypatch, TEMPLATE_A)
    assert (await _post_housekeep(body, key="not-the-key")).status_code == 404
    _supervised(monkeypatch, SANDBOX_A)
    refused = await _post_housekeep(body)
    assert refused.status_code == 421
    assert refused.json()["code"] == "sandbox.wrong_process"
    _one_process(monkeypatch)
    assert (await _post_housekeep(body)).status_code == 404
    assert housekeeper == []


class _NoBearerAccepted:
    """A deployment's provider: no request here carries a bearer it could validate."""

    auth_scheme = "bearer"

    async def validate_token(self, _token: str) -> Any:
        raise AssertionError("an internal sandbox-process route was asked for a bearer")


async def _post_housekeep_through_auth(body: dict, headers: dict[str, str]) -> httpx.Response:
    """The housekeeping post as the deployment serves it: behind the bearer gate every route of
    the app sits behind (provisa/api/app.py)."""
    from provisa.auth.middleware import AuthMiddleware

    gated = AuthMiddleware(_child_app(), provider=_NoBearerAccepted())
    transport = httpx.ASGITransport(app=gated, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:21200") as client:
        return await client.post(sandbox_process.HOUSEKEEP_PATH, json=body, headers=headers)


async def test_the_bearer_gate_passes_housekeeping_to_its_key_check(monkeypatch, housekeeper):
    """The supervisor carries its children's key, never a bearer: the gate leaves the call to the
    route's key check, which accepts the key and refuses its absence."""
    _supervised(monkeypatch, TEMPLATE_A)
    now = datetime.now(UTC).isoformat()
    body = {"last_used": now, "busy": False, "started": now}
    keyed = await _post_housekeep_through_auth(body, {sandbox_process.KEY_HEADER: KEY})
    assert keyed.status_code == 200, keyed.text
    assert keyed.json() == {"reaped": [SANDBOX_B, SANDBOX_A]}
    housekeeper.clear()
    unkeyed = await _post_housekeep_through_auth(body, {})
    assert unkeyed.status_code == 404, unkeyed.text
    assert housekeeper == []


def test_every_internal_sandbox_process_route_is_left_to_its_key_check():
    """Each route of the children's surface takes the supervisor's key in place of a bearer."""
    from provisa.auth.middleware import _SKIP_PATHS

    routes = {route.path for route in sandbox_process.router.routes}
    assert routes - _SKIP_PATHS == set()


# ── 2. the demos' bundles and models, each template's process its own demo's ──


@pytest.fixture
def demos(monkeypatch, tmp_path):
    """Three published demos: churn reads no bundle and embeds nothing, files reads through the
    file connector and embeds with one model, weblogs reads jira and embeds with another."""
    published = {}
    for name, source, model in (
        ("churn", "postgresql", None),
        ("files", "files", "files-minilm"),
        ("weblogs", "jira", "weblogs-mpnet"),
    ):
        directory = tmp_path / name
        directory.mkdir()
        models = (
            []
            if model is None
            else [{"id": model, "provider": "huggingface", "model": f"x/{model}", "dimensions": 8}]
        )
        (directory / "config.yaml").write_text(json.dumps({"vector_models": models}))
        published[name] = SimpleNamespace(
            name=name,
            order=None,
            directory=directory,
            stores_ready=True,
            template_org=f"sbxtpl{name}",
            source=source,
        )
    monkeypatch.setattr(demo_templates, "published_demos", lambda: published)
    monkeypatch.setattr(
        demo_templates,
        "template_seed",
        lambda org: SimpleNamespace(
            sources=[SimpleNamespace(type=published[org[len("sbxtpl") :]].source)]
        ),
    )
    monkeypatch.setattr(
        "provisa.runtime_deps.pgwire_bundles.connector_release", lambda _connector: "1.0.0"
    )
    return published


def _prefetched() -> tuple[list[str], list[str]]:
    return (
        [spec.artifact_name for spec in demo_templates.connector_bundles()],
        [model.id for model in demo_templates.embedding_models()],
    )


def test_a_template_process_prefetches_its_own_demos_bundles_and_models_only(monkeypatch, demos):
    _supervised(monkeypatch, "sbxtplweblogs")
    assert _prefetched() == (["pgwire-jira"], ["weblogs-mpnet"])


def test_a_visitor_sandbox_process_prefetches_nothing(monkeypatch, demos):
    _supervised(monkeypatch, SANDBOX_A)
    assert _prefetched() == ([], [])


async def test_a_visitor_sandbox_process_loads_the_models_of_the_demo_it_was_opened_from(
    monkeypatch, demos, startup
):
    from provisa.vector.providers import HuggingFaceLocalProvider

    _supervised(monkeypatch, SANDBOX_A)
    loaded: list[str] = []
    monkeypatch.setattr(
        HuggingFaceLocalProvider, "load", lambda self, model: loaded.append(model.id)
    )
    await app_startup._seed_demo_templates(logging.getLogger(__name__))
    # Exactly its demo's models, and no connector bundle (the template's process has those).
    assert startup == ["demo-embedding-models"]
    startup.targets["demo-embedding-models"]()
    assert loaded == ["weblogs-mpnet"]


async def test_a_sandbox_started_ahead_of_its_open_has_its_demo_from_its_supervisor(
    monkeypatch, demos
):
    """REQ-2006: started beside its template's process, it has no record yet."""
    _supervised(monkeypatch, SANDBOX_A)
    monkeypatch.setenv("PROVISA_SANDBOX_DEMO", "files")
    assert (await demo_templates.sandbox_demo(_RegistryPool(None), SANDBOX_A)).name == "files"


async def test_a_process_kept_for_the_next_open_loads_no_demos_models_at_its_start(
    monkeypatch, demos, startup
):
    """REQ-2006: its open names its demo (sandbox_process.open_here)."""
    _supervised(monkeypatch, SANDBOX_A)
    monkeypatch.setenv("PROVISA_SANDBOX_DEMO", "")
    await app_startup._seed_demo_templates(logging.getLogger(__name__))
    assert startup == []


async def test_a_sandbox_without_a_record_is_refused_by_name(monkeypatch, demos):
    _supervised(monkeypatch, SANDBOX_A)
    with pytest.raises(RuntimeError, match=SANDBOX_A):
        await demo_templates.sandbox_demo(_RegistryPool(None), SANDBOX_A)


def test_a_template_process_prefetches_its_own_demos_bundles_and_models(monkeypatch, demos):
    _supervised(monkeypatch, "sbxtplfiles")
    assert _prefetched() == (["pgwire-file"], ["files-minilm"])


def test_the_one_tier_process_prefetches_every_demos(monkeypatch, demos):
    _one_process(monkeypatch)
    assert _prefetched() == (["pgwire-file", "pgwire-jira"], ["files-minilm", "weblogs-mpnet"])


class _RegistryPool:
    """The control plane's pool, its demo_sandboxes record naming ``demo`` (none when None)."""

    def __init__(self, demo: str | None = "weblogs") -> None:
        self.demo = demo

    def acquire(self):
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc):
        return None

    async def execute_core(self, _query):
        row = None if self.demo is None else (self.demo,)
        return SimpleNamespace(fetchone=lambda: row)


@pytest.fixture
def startup(monkeypatch):
    """The tier's startup seeding, each thread and reap it started recorded, nothing run."""
    from provisa.api.app import state

    class _Done(list):
        targets: dict[str, Any] = {}

    done = _Done()
    done.targets = {}

    class _Thread:
        def __init__(self, *, target: Any, daemon: bool, name: str) -> None:
            self.name = name
            done.targets[name] = target

        def start(self) -> None:
            done.append(self.name)

    async def _of_another_release(started: datetime) -> list[str]:
        # The one tier process starts now: no sandbox open is of this start.
        assert abs((datetime.now(UTC) - started).total_seconds()) < 60
        done.append("reaped at start")
        return []

    async def _templates(_db: Any) -> dict:
        return {}

    real = threading.Thread

    def _thread(*args: Any, **kwargs: Any) -> Any:
        # The seeding's own alone: the process's other threads (the request deadline's watchdog,
        # started with the first request another test leaves waiting) run as they do.
        ours = str(kwargs.get("name")).startswith("demo-")
        return _Thread(*args, **kwargs) if ours else real(*args, **kwargs)

    monkeypatch.setattr("threading.Thread", _thread)
    monkeypatch.setattr(demo_sandbox, "reap_visitors_of_another_release", _of_another_release)
    monkeypatch.setattr(demo_templates, "ensure_demo_templates", _templates)
    monkeypatch.setattr(state, "admin_db", _RegistryPool(), raising=False)
    return done


async def test_a_visitor_sandbox_process_starts_no_bundle_prefetch_and_reaps_nothing(
    monkeypatch, demos, startup
):
    _supervised(monkeypatch, SANDBOX_A)
    await app_startup._seed_demo_templates(logging.getLogger(__name__))
    assert startup == ["demo-embedding-models"]


async def test_a_template_process_prefetches_and_leaves_the_reaping_to_the_designated_one(
    monkeypatch, demos, startup
):
    _supervised(monkeypatch, "sbxtplfiles")
    await app_startup._seed_demo_templates(logging.getLogger(__name__))
    assert startup == ["demo-connector-bundles", "demo-embedding-models"]


async def test_the_one_tier_process_prefetches_and_reaps_at_its_start(monkeypatch, demos, startup):
    _one_process(monkeypatch)
    await app_startup._seed_demo_templates(logging.getLogger(__name__))
    assert startup == ["demo-connector-bundles", "demo-embedding-models", "reaped at start"]


# ── 3. the supervisor reads the settings page's values ─────────────────────────


@pytest.fixture
def platform(monkeypatch, control_plane):
    """A platform control plane holding ``sandbox.template_builds_at_once`` and
    ``sandbox.idle_ttl`` as set on the settings page; the process's settings binding restored
    after."""
    deployment_settings.write(
        control_plane.platform,
        {"sandbox.template_builds_at_once": 5, "sandbox.idle_ttl": 900},
        updated_by="operator",
    )
    monkeypatch.setattr(deployment_settings, "_db", None)
    monkeypatch.setattr(deployment_settings, "_held", None)
    monkeypatch.setattr(settings_registry, "_frozen", None)
    # What the supervisor was started with, under what the settings page stored.
    monkeypatch.setenv("PROVISA_SANDBOX_TEMPLATE_BUILDS_AT_ONCE", "2")
    monkeypatch.delenv("PROVISA_SANDBOX_IDLE_TTL", raising=False)
    monkeypatch.delenv(settings_registry.IGNORE_STORED_ENV, raising=False)
    return control_plane.url


async def test_the_supervisor_prepares_as_many_templates_at_once_as_the_settings_page_says(
    monkeypatch, platform, tmp_path
):
    from provisa import sandbox_supervisor

    monkeypatch.setattr(
        "provisa.core.config_loader.load_control_plane",
        lambda _path: SimpleNamespace(
            resolved_platform_url=lambda: platform, resolved_org_id=lambda: "default"
        ),
    )
    monkeypatch.setattr(demo_templates, "published_demos", lambda: {})
    monkeypatch.setenv("PROVISA_SANDBOX_PORTS", "47000-47003")
    monkeypatch.setenv("PROVISA_SANDBOX_PGWIRE_PORTS", "47100-47163")  # a block per child port
    monkeypatch.setenv("PROVISA_SANDBOX_MAX_PROCESSES", "4")
    monkeypatch.setenv("PROVISA_SANDBOX_STARTS_AT_ONCE", "cpus")
    monkeypatch.setenv(
        "PROVISA_SANDBOX_PG_CONNECTIONS", str(4 * child_connections(CHILD_POOL_FLOOR))
    )
    monkeypatch.setenv("PROVISA_TELEMETRY_DIR", str(tmp_path / "telemetry"))
    seen: dict[str, Any] = {}
    made = sandbox_supervisor.housekeeping

    def _keeping(supervisor, order):
        seen["at_once"] = order._at_once
        seen["keeping"] = made(supervisor, order)
        return seen["keeping"]

    monkeypatch.setattr(sandbox_supervisor, "housekeeping", _keeping)
    # The tier's deployment boot, run at the supervisor's start, stood in for: it is
    # test_sandbox_supervisor_boot.py's; this reads the settings the supervisor starts with.
    monkeypatch.setattr(sandbox_supervisor, "boot_command", lambda: [sys.executable, "-c", ""])
    app = sandbox_supervisor.deployment_app()
    async with app.router.lifespan_context(app):
        assert seen["at_once"] == 5
        assert seen["keeping"] is not None


async def test_the_supervisor_reads_the_idle_limit_as_stored_at_each_pass(platform):
    from provisa import sandbox_supervisor

    await sandbox_supervisor.bind_stored_settings(platform, "default")
    assert sandbox_supervisor._stored_idle_ttl() == 900.0
    plane = create_engine_from_url(platform, pool_size=1, max_overflow=0)
    try:
        # Another process's write: the row and the stamp advanced with it.
        deployment_settings.write(
            Database(plane, name="platform"), {"sandbox.idle_ttl": 1200}, updated_by="operator"
        )
    finally:
        plane.dispose()
    assert sandbox_supervisor._stored_idle_ttl() == 1200.0
