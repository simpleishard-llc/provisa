# Copyright (c) 2026 Kenneth Stott
# Canary: 35c0e528-8a15-433e-a77e-de73731ebe70
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2006 (amended 2026-11-30): each demo template and each visitor sandbox runs in its own
process, started, stopped and restarted by the sandbox machine's supervisor, and the UI server
reaches each sandbox-tier org at its own process."""

# Requirements: REQ-2006

from __future__ import annotations

import asyncio
import logging
import os
import signal
import socket
import sys
import time
from pathlib import Path

import httpx
import pytest

from provisa import sandbox_supervisor
from provisa.api.errors import ApiError
from provisa.core.sandbox_pg_budget import CHILD_POOL_FLOOR, child_connections
from provisa.sandbox_supervisor import Supervisor, SupervisorError

#: A child: answers /live, its pid, and the org and telemetry folder its environment names; exits
#: at once with CHILD_EXIT when that is set, and never answers when CHILD_HANG is.
_CHILD = """
import json, os, sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

if os.environ.get("CHILD_EXIT"):
    sys.exit(int(os.environ["CHILD_EXIT"]))
if os.environ.get("CHILD_HANG"):
    import time

    time.sleep(3600)


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        body = json.dumps(
            {
                "pid": os.getpid(),
                "org": os.environ["PROVISA_SANDBOX_ORG"],
                "telemetry": os.environ["PROVISA_TELEMETRY_DIR"],
                "malloc_arenas": os.environ["MALLOC_ARENA_MAX"],
                "pg_pool": os.environ["PROVISA_SANDBOX_CHILD_PG_POOL"],
            }
        ).encode()
        self.send_response(200)
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


ThreadingHTTPServer(("127.0.0.1", int(sys.argv[1])), Handler).serve_forever()
"""

TEMPLATE, SANDBOX_A, SANDBOX_B = "sbxtplweblogs", "sbx0123456789ab", "sbxba9876543210"


def _free_ports(count: int) -> range:
    """``count`` consecutive ports leased to this process (provisa/core/port_lease.py): a range only
    found free was found free by a parallel worker too, whose child then answered this test's
    probe."""
    from provisa.core.port_lease import lease_run

    first = lease_run(count)
    return range(first, first + count)


async def _probe(port: int) -> bool:
    try:
        async with httpx.AsyncClient(timeout=1.0) as client:
            return (await client.get(f"http://127.0.0.1:{port}/live")).status_code == 200
    except httpx.HTTPError:
        return False


#: How long a test waits for a ready child's answer: the supervisor's ready limit in these tests.
_ANSWER_LIMIT_S = 20.0


async def _live(port: int) -> int:
    """The status a ready child answers ``/live`` with: one request, its error raised. Not
    ``_probe``, whose one second is made for the supervisor's repeated readiness probe and runs
    out while a loaded worker's event loop stalls (run 52768577105). A child that serves one
    connection at a time never answers while a silent one is open, however long this waits."""
    async with httpx.AsyncClient(timeout=_ANSWER_LIMIT_S) as client:
        return (await client.get(f"http://127.0.0.1:{port}/live")).status_code


async def _served(port: int) -> dict:
    async with httpx.AsyncClient(timeout=2.0) as client:
        return (await client.get(f"http://127.0.0.1:{port}/")).json()


#: Each child's pool in these tests: the floor, the tier's budget sized for it.
_POOL = CHILD_POOL_FLOOR


def _supervisor(
    tmp_path: Path,
    *,
    max_children: int = 4,
    env: dict | None = None,
    started: list[float] | None = None,
) -> Supervisor:
    """``started``: each start's monotonic time is appended to it."""
    script = tmp_path / "child.py"
    script.write_text(_CHILD)

    def _command(_org: str, port: int) -> list[str]:
        if started is not None:
            started.append(time.monotonic())
        return [sys.executable, str(script), str(port)]

    return Supervisor(
        _command,
        _free_ports(max_children),
        _probe,
        admit=lambda org: None if org != "sbxtplunpublished" else "No published demo",
        max_children=max_children,
        telemetry_root=tmp_path / "telemetry",
        pg_connections=max_children * child_connections(_POOL),
        starts_at_once=max_children,
        ready_timeout_s=_ANSWER_LIMIT_S,
        restart_backoff_s=_BACKOFF_S,
        env={**os.environ, **(env or {})},
    )


#: The first restart's wait in these tests (doubled with each exit in a row before ready).
_BACKOFF_S = 0.1


async def test_a_child_answers_while_another_connection_sends_nothing(tmp_path):
    """A probe that gave up after its handshake leaves a connection that sends no request: the
    fake child still answers the next one, as a real child (uvicorn) does."""
    supervisor = _supervisor(tmp_path)
    try:
        child = await supervisor.ensure(SANDBOX_A)
        with socket.create_connection(("127.0.0.1", child.port)):
            assert await _live(child.port) == 200
    finally:
        await supervisor.stop_all()


async def test_a_childs_answer_survives_a_stalled_event_loop(tmp_path):
    """A loaded worker's loop can stall past the readiness probe's one second. The probe then gives
    up on its own timer although the child answered (run 52768577105), so what a ready child
    answers is not read with the probe."""
    supervisor = _supervisor(tmp_path)
    try:
        child = await supervisor.ensure(SANDBOX_A)
        asyncio.get_running_loop().call_later(0.0, time.sleep, 1.5)
        assert await _live(child.port) == 200
    finally:
        await supervisor.stop_all()


async def test_each_org_gets_a_process_and_a_port_of_its_own(tmp_path):
    supervisor = _supervisor(tmp_path)
    try:
        template = await supervisor.ensure(TEMPLATE)
        first, again = await asyncio.gather(
            supervisor.ensure(SANDBOX_A), supervisor.ensure(SANDBOX_A)
        )
        second = await supervisor.ensure(SANDBOX_B)
        assert first is again  # two calls at once start one process
        assert len({template.pid, first.pid, second.pid}) == 3
        assert len({template.port, first.port, second.port}) == 3
        for child in (template, first, second):
            assert await _served(child.port) == {
                "pid": child.pid,
                "org": child.org,
                "telemetry": str(supervisor.telemetry_folder(child.org)),
                # A child keeps few glibc malloc arenas: its resident memory is the VM's budget.
                "malloc_arenas": str(sandbox_supervisor.CHILD_MALLOC_ARENAS),
                # Its share of the tier's control-plane connections.
                "pg_pool": str(_POOL),
            }
        route = supervisor.routes()[SANDBOX_A]
        # How long its start took, from its process's start to its /live answering.
        assert route.pop("start_s") > 0
        assert route == {
            "port": first.port,
            "pid": first.pid,
            "ready": True,
            "queued": False,
        }
    finally:
        await supervisor.stop_all()


async def test_a_stopped_process_is_gone_and_its_port_is_reused(tmp_path):
    supervisor = _supervisor(tmp_path)
    try:
        child = await supervisor.ensure(SANDBOX_A)
        pid, port = child.pid, child.port
        assert await supervisor.stop(SANDBOX_A)
        assert not await supervisor.stop(SANDBOX_A)
        assert SANDBOX_A not in supervisor.routes()
        with pytest.raises(ProcessLookupError):
            os.kill(pid, 0)
        assert (await supervisor.ensure(SANDBOX_B)).port == port
    finally:
        await supervisor.stop_all()


async def test_a_crashed_process_is_started_again_on_its_port(tmp_path):
    supervisor = _supervisor(tmp_path)
    try:
        child = await supervisor.ensure(SANDBOX_A)
        crashed, port = child.pid, child.port
        os.kill(crashed, signal.SIGKILL)
        for _ in range(100):
            if child.pid != crashed:
                break
            await asyncio.sleep(0.05)
        restarted = await supervisor.ensure(SANDBOX_A)
        assert restarted.pid != crashed and restarted.port == port
        assert await _served(port) == {
            "pid": restarted.pid,
            "org": SANDBOX_A,
            "telemetry": str(tmp_path / "telemetry" / SANDBOX_A),  # the same folder again
            "malloc_arenas": str(sandbox_supervisor.CHILD_MALLOC_ARENAS),
            "pg_pool": str(_POOL),
        }
    finally:
        await supervisor.stop_all()


async def test_a_process_that_never_starts_is_left_stopped_and_refused_by_its_exit(tmp_path):
    supervisor = _supervisor(tmp_path, env={"CHILD_EXIT": "3"})
    with pytest.raises(SupervisorError) as refused:
        await supervisor.ensure(SANDBOX_A)
    assert refused.value.status == 502
    assert refused.value.code == "sandbox.process_failed"
    assert str(refused.value) == (
        f"The sandbox process for {SANDBOX_A!r} exited {sandbox_supervisor.MAX_RESTARTS} times "
        "in a row before it was ready, the last time with exit code 3"
    )
    assert SANDBOX_A not in supervisor.routes()


async def test_a_process_stopped_before_it_was_ready_is_refused_as_stopped_not_as_an_exit(
    tmp_path,
):
    """Its sandbox reaped or closed while its open waits: it never exited on its own, so the
    refusal says it was stopped, not that it exited (with no code, no times)."""
    supervisor = _supervisor(tmp_path, env={"CHILD_HANG": "1"})
    waiting = asyncio.create_task(supervisor.ensure(SANDBOX_A))
    for _ in range(100):
        if supervisor.routes().get(SANDBOX_A, {}).get("pid") is not None:
            break
        await asyncio.sleep(0.05)
    assert await supervisor.stop(SANDBOX_A)
    with pytest.raises(SupervisorError) as refused:
        await waiting
    assert refused.value.status == 409
    assert refused.value.code == "sandbox.process_stopped"
    assert str(refused.value) == (
        f"The sandbox process for {SANDBOX_A!r} was stopped before it was ready: its sandbox "
        "was closed or reaped meanwhile"
    )


async def test_past_its_cap_an_unknown_or_a_foreign_org_is_refused_by_name(tmp_path):
    supervisor = _supervisor(tmp_path, max_children=1)
    try:
        await supervisor.ensure(SANDBOX_A)
        with pytest.raises(SupervisorError) as full:
            await supervisor.ensure(SANDBOX_B)
        assert (full.value.status, full.value.code) == (503, "sandbox.at_capacity")
        with pytest.raises(SupervisorError) as unknown:
            await supervisor.ensure("sbxtplunpublished")
        assert (unknown.value.status, unknown.value.code) == (404, "sandbox.unknown_org")
        with pytest.raises(SupervisorError) as foreign:
            await supervisor.ensure("acme")
        assert (foreign.value.status, foreign.value.code) == (400, "sandbox.not_sandbox_org")
    finally:
        await supervisor.stop_all()


def test_the_deployment_admits_published_templates_and_minted_sandboxes_only(monkeypatch):
    from provisa.api import demo_templates

    monkeypatch.setattr(demo_templates, "published_demos", lambda: {"weblogs": object()})
    assert sandbox_supervisor.admit_org("sbxtplweblogs") is None
    assert sandbox_supervisor.admit_org(SANDBOX_A) is None
    assert "nope" in str(sandbox_supervisor.admit_org("sbxtplnope"))
    assert sandbox_supervisor.admit_org("sbxclosing") is not None


async def test_the_http_surface_starts_routes_and_stops(tmp_path):
    supervisor = _supervisor(tmp_path)
    app = sandbox_supervisor.build_app(supervisor)
    transport = httpx.ASGITransport(app=app)
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://sup") as client:
            started = (await client.put(f"/children/{SANDBOX_A}")).json()
            assert started["org"] == SANDBOX_A
            assert (await client.get("/routes")).json()[SANDBOX_A]["pid"] == started["pid"]
            refused = await client.put("/children/acme")
            assert refused.status_code == 400
            assert refused.json()["code"] == "sandbox.not_sandbox_org"
            assert (await client.delete(f"/children/{SANDBOX_A}")).json()["stopped"] is True
            assert (await client.get("/routes")).json() == {}
    finally:
        await supervisor.stop_all()


async def test_each_process_keeps_its_telemetry_in_a_folder_of_its_own(tmp_path):
    """Servers sharing a telemetry folder compact each other's files: each child has its own,
    under the tier's, named by its org; it goes with its sandbox, not with an idle stop."""
    supervisor = _supervisor(tmp_path)
    root = tmp_path / "telemetry"
    app = sandbox_supervisor.build_app(supervisor)
    transport = httpx.ASGITransport(app=app)
    try:
        first = await supervisor.ensure(SANDBOX_A)
        second = await supervisor.ensure(SANDBOX_B)
        folders = [(await _served(c.port))["telemetry"] for c in (first, second)]
        assert folders == [str(root / SANDBOX_A), str(root / SANDBOX_B)]
        assert all(Path(folder).is_dir() for folder in folders)
        # An idle stop keeps the sandbox, and so its records.
        assert await supervisor.stop(SANDBOX_A)
        assert (root / SANDBOX_A).is_dir()
        async with httpx.AsyncClient(transport=transport, base_url="http://sup") as client:
            # A sandbox closed or reaped: its process and its folder go.
            for org in (SANDBOX_A, SANDBOX_B):
                assert (await client.delete(f"/children/{org}")).status_code == 200
                assert not (root / org).exists()
            refused = await client.delete("/children/sbx..")
            assert refused.status_code == 400
            assert refused.json()["code"] == "sandbox.not_sandbox_org"
        assert root.is_dir()
    finally:
        await supervisor.stop_all()


def _listener_spies(monkeypatch) -> list[str]:
    """Every protocol listener's start replaced by a record of it; the records."""
    import provisa.api.airport as airport
    import provisa.api.flight.relay as relay
    import provisa.api.flight.server as flight
    import provisa.api.mcp as mcp
    import provisa.bolt.server as bolt
    import provisa.grpc.server as grpc
    import provisa.pgwire.server as pgwire

    started: list[str] = []

    def spy(name: str):
        def _start(*_args, **_kwargs):
            started.append(name)
            return type("Listener", (), {"port": 1, "tls": False})()

        return _start

    monkeypatch.setattr(grpc, "start_grpc_server", spy("grpc"))
    monkeypatch.setattr(flight, "ProvisaFlightServer", spy("flight"))
    monkeypatch.setattr(relay, "serve_in_background", lambda _server: None)
    monkeypatch.setattr(relay, "FlightRelay", lambda *_args: None)
    monkeypatch.setattr(pgwire, "start_pgwire_server", spy("pgwire"))
    monkeypatch.setattr(bolt, "start_bolt_server", spy("bolt"))
    monkeypatch.setattr(mcp, "start_mcp_server", spy("mcp"))
    monkeypatch.setattr(airport, "start_airport_server", spy("airport"))
    monkeypatch.setenv("PROVISA_PGWIRE_PORT", "15432")
    monkeypatch.setenv("PROVISA_BOLT_PORT", "17687")
    return started


async def test_a_process_of_one_org_starts_no_protocol_listener(monkeypatch):
    """REQ-2006: a sandbox's or a template's own process is reached over HTTP only, through the UI
    server; its supervisor starts many on one machine, so none binds the configured gRPC, Flight,
    pgwire, Bolt, MCP or airport port."""
    from provisa.api import app_startup

    started = _listener_spies(monkeypatch)
    monkeypatch.setenv("PROVISA_SANDBOX_TIER", "true")
    monkeypatch.setenv("PROVISA_SANDBOX_ORG", SANDBOX_A)
    await app_startup._start_protocol_listeners(logging.getLogger("test"))
    assert started == []


async def test_any_other_process_starts_its_protocol_listeners(monkeypatch):
    from provisa.api import app_startup
    from provisa.api.app import AppState

    started = _listener_spies(monkeypatch)
    monkeypatch.delenv("PROVISA_SANDBOX_ORG", raising=False)
    monkeypatch.setattr(AppState, "wire_proto", property(lambda _self: None))
    await app_startup._start_protocol_listeners(logging.getLogger("test"))
    assert started == ["flight", "pgwire", "bolt", "mcp", "airport"]


# ── one process per org: the guard ────────────────────────────────────────────


def test_a_process_of_one_org_builds_that_org_alone(monkeypatch):
    from provisa.api.sandbox_tier import own_org, require_this_tier

    monkeypatch.setenv("PROVISA_SANDBOX_TIER", "true")
    monkeypatch.setenv("PROVISA_SANDBOX_ORG", SANDBOX_A)
    assert own_org() == SANDBOX_A
    require_this_tier(SANDBOX_A)
    for other in (SANDBOX_B, TEMPLATE, "acme"):
        with pytest.raises(ApiError) as refused:
            require_this_tier(other)
        assert (refused.value.status_code, refused.value.code) == (421, "sandbox.wrong_process")


def test_a_process_of_one_org_is_named_only_on_the_sandbox_tier(monkeypatch):
    from provisa.api.sandbox_tier import own_org

    monkeypatch.delenv("PROVISA_SANDBOX_ORG", raising=False)
    assert own_org() is None
    monkeypatch.setenv("PROVISA_SANDBOX_ORG", "acme")
    monkeypatch.setenv("PROVISA_SANDBOX_TIER", "true")
    with pytest.raises(ValueError, match="sandbox-tier org"):
        own_org()
    monkeypatch.setenv("PROVISA_SANDBOX_ORG", SANDBOX_A)
    monkeypatch.setenv("PROVISA_SANDBOX_TIER", "false")
    with pytest.raises(ValueError, match="not the sandbox tier"):
        own_org()


# ── the UI server's routing ───────────────────────────────────────────────────


def _routed(monkeypatch, answers: dict[str, httpx.Response]) -> list[str]:
    """The UI server pointed at a supervisor answering ``answers`` by org; the orgs it asked."""
    import provisa.ui_server as ui_server

    asked: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "PUT"
        org = request.url.path.rsplit("/", 1)[1]
        asked.append(org)
        return answers[org]

    real = httpx.AsyncClient

    def client(**kwargs):
        return real(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(ui_server.httpx, "AsyncClient", client)
    monkeypatch.setattr(ui_server, "API_BASE_URL", "http://provisa:8000")
    monkeypatch.setattr(ui_server, "SANDBOX_API_URL", None)
    monkeypatch.setattr(ui_server, "SANDBOX_SUPERVISOR_URL", "https://10.0.0.7:8000")
    monkeypatch.setattr(ui_server, "_child_routes", {})
    monkeypatch.setenv("VITE_ORG_BASE_DOMAIN", "provisa.dev")
    return asked


async def test_the_ui_server_reaches_each_sandbox_and_each_demos_opening_at_its_process(
    monkeypatch,
):
    import provisa.ui_server as ui_server

    asked = _routed(
        monkeypatch,
        {
            SANDBOX_A: httpx.Response(200, json={"org": SANDBOX_A, "port": 8201, "pid": 11}),
            SANDBOX_B: httpx.Response(200, json={"org": SANDBOX_B, "port": 8202, "pid": 12}),
            TEMPLATE: httpx.Response(200, json={"org": TEMPLATE, "port": 8200, "pid": 10}),
        },
    )
    route = ui_server.resolve_api_base
    assert (
        await route("GET", "data/sql", {"host": f"{SANDBOX_A}.provisa.dev"})
        == "https://10.0.0.7:8201"
    )
    assert (
        await route("GET", "data/sql", {"host": "cloud.provisa.dev", "x-org-provisa": SANDBOX_B})
        == "https://10.0.0.7:8202"
    )
    assert await route("GET", "public/demos/weblogs", {"host": "cloud.provisa.dev"}) == (
        "https://10.0.0.7:8200"
    )
    assert await route("GET", "sandboxes/weblogs", {"host": "cloud.provisa.dev"}) == (
        "https://10.0.0.7:8200"
    )
    # A sandbox's own close goes to its process; with no sandbox named it is the deployment's.
    assert await route("GET", "sandboxes/closing", {"host": f"{SANDBOX_A}.provisa.dev"}) == (
        "https://10.0.0.7:8201"
    )
    assert (
        await route("GET", "sandboxes/closing", {"host": "cloud.provisa.dev"})
        == "http://provisa:8000"
    )
    assert await route("GET", "data/sql", {"host": "acme.provisa.dev"}) == "http://provisa:8000"
    # Each org's answer is held briefly: the supervisor was asked once per org.
    assert sorted(asked) == sorted([SANDBOX_A, SANDBOX_B, TEMPLATE])
    ui_server.forget_child("https://10.0.0.7:8201")
    await route("GET", "data/sql", {"host": f"{SANDBOX_A}.provisa.dev"})
    assert asked.count(SANDBOX_A) == 2


async def test_the_ui_server_says_which_ask_opens_a_demo(monkeypatch):
    """The supervisor starts the sandbox's own process beside its template's for an open only: not
    for a status ask, nor for a visitor's write to their own sandbox."""
    import provisa.ui_server as ui_server

    _routed(
        monkeypatch,
        {
            SANDBOX_A: httpx.Response(200, json={"org": SANDBOX_A, "port": 8201, "pid": 11}),
            TEMPLATE: httpx.Response(200, json={"org": TEMPLATE, "port": 8200, "pid": 10}),
        },
    )
    sent: list[str] = []
    mocked = ui_server.httpx.AsyncClient

    def client(**kwargs):
        async def note(request: httpx.Request) -> None:
            sent.append(f"{request.url.path}?{request.url.query.decode()}")

        return mocked(event_hooks={"request": [note]}, **kwargs)

    monkeypatch.setattr(ui_server.httpx, "AsyncClient", client)
    cloud = {"host": "cloud.provisa.dev"}
    for method, path, headers in (
        ("GET", "public/demos/weblogs/status", cloud),
        ("POST", "public/demos/weblogs", cloud),
        ("POST", "sandboxes/weblogs", cloud),
        ("POST", "data/sql", {"host": f"{SANDBOX_A}.provisa.dev"}),
    ):
        ui_server._child_routes.clear()
        await ui_server.resolve_api_base(method, path, headers)
    assert sent == [
        f"/children/{TEMPLATE}?",
        f"/children/{TEMPLATE}?opening=1",
        f"/children/{TEMPLATE}?opening=1",
        f"/children/{SANDBOX_A}?",
    ]


async def test_the_ui_server_passes_on_the_supervisors_refusal(monkeypatch):
    import provisa.ui_server as ui_server

    body = {"detail": "Every sandbox process is in use (8)", "code": "sandbox.at_capacity"}
    _routed(monkeypatch, {SANDBOX_A: httpx.Response(503, json=body)})
    with pytest.raises(ui_server.SandboxProcessRefused) as refused:
        await ui_server.resolve_api_base("GET", "data/sql", {"host": f"{SANDBOX_A}.provisa.dev"})
    assert (refused.value.status, refused.value.body) == (503, body)
    assert ui_server._is_sandbox_base("https://10.0.0.7:8203")
    assert not ui_server._is_sandbox_base("http://provisa:8000")
