# Copyright (c) 2026 Kenneth Stott
# Canary: 07b05ca8-9b23-41fd-9a51-74bf85836e59
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""E2E: the sandbox tier under its supervisor, a process per demo template and per visitor sandbox
(REQ-2006, amended 2026-11-30).

The ``test`` instance. Two published demos' bundles, built as demo-bundles.yml builds them, are
published to a registry of this test's own and pulled by the node's sync; the supervisor
(provisa/sandbox_supervisor.py, started as the sandbox machine's compose starts it) serves both,
preparing their templates one at a time, each in a process of its own. Every request is routed as
the UI server routes it (provisa/ui_server.py resolve_api_base): the supervisor is asked which port
serves the org, and the request goes to that process. Then:

- while the second demo's template is being prepared in its own process, two visitors open the
  first demo: each sandbox is served by a process of its own, neither the template's nor the
  other's;
- one visitor walks the first demo's tour through that routed path, as test_sandbox_visitor_walk.py
  walks it on the single-process tier, and closes it: once the grace has passed it is deleted and
  its process is stopped;
- each process's resident memory is measured -- a template's idle, the second template's while it
  lands, a sandbox's idle and after its tour -- printed and kept beside the run's results
  (PROVISA_TEST_LOG_DIR/supervised-rss.json).
"""

# Requirements: REQ-2006

from __future__ import annotations

import asyncio
import json
import os
import threading
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import httpx
import psutil
import pytest
import yaml

from provisa.core.sandbox_pg_budget import CHILD_POOL_FLOOR, child_connections
from scripts.demo_walk import Walk, all_roles
from tests.integration.sandbox_rss import (
    CHILD_RSS_BUDGET_MB,
    LANDING_RSS_BUDGET_MB,
    memory_breakdown,
    rss_mb,
)
from tests.integration.test_demo_sandboxes_e2e import _deployment_config
from tests.integration.test_sandbox_visitor_walk import _AUTH, _CLOUD_TIER_CONFIG, _bundle

# local_platform: the control plane is the local platform's. demo_walk: the demos' bundles are
# built and walked as demo-bundles.yml walks them, never in a default lane.
pytestmark = [pytest.mark.integration, pytest.mark.local_platform, pytest.mark.demo_walk]

#: The demo two visitors open and one walks, and the demo whose template is prepared meanwhile.
#: Neither runs stores of its own: the processes measured are the tier's alone.
_WALKED = "files"
_OTHER = "worldcup"
#: A process per template, two sandboxes, and room for a restart's port.
_PROCESSES = 6
#: Where routing a request to the deployment's own API would go: nothing serves it here, and the
#: router refuses to send anything there (every request of this test is the sandbox tier's).
_NO_DEPLOYMENT_API = "http://deployment-api.invalid:8000"
_READY_S = 1800


def _template(demo: str) -> str:
    from provisa.api.sandbox_tier import template_org_id

    return template_org_id(demo)


class _AsTheUiServerRoutes(httpx.BaseTransport):
    """A request sent where provisa/ui_server.py sends it under a supervisor: the process the
    supervisor names for its org (or, opening a demo, for the demo's template)."""

    def __init__(self) -> None:
        self._inner = httpx.HTTPTransport()

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        from provisa import ui_server

        headers = {k: v for k, v in request.headers.items() if k.lower() != "host"}
        path = request.url.path.lstrip("/")
        base = asyncio.run(ui_server.resolve_api_base(request.method, path, headers))
        assert base != _NO_DEPLOYMENT_API, f"/{path} was routed to the deployment's API"
        target = httpx.URL(base).copy_with(path=request.url.path, query=request.url.query)
        routed = httpx.Request(request.method, target, headers=headers, content=request.read())
        return self._inner.handle_request(routed)

    def close(self) -> None:
        self._inner.close()


def _client() -> httpx.Client:
    return httpx.Client(base_url="http://ui.invalid", transport=_AsTheUiServerRoutes())


class _Tier:
    def __init__(self, server: Any, bundles: Path) -> None:
        self.server = server
        self.bundles = bundles

    @property
    def supervisor(self) -> str:
        return self.server.base_url

    def routes(self) -> dict[str, dict]:
        answer = httpx.get(f"{self.supervisor}/routes", timeout=30)
        assert answer.status_code == 200, answer.text
        return answer.json()

    def pid(self, org: str) -> int:
        route = self.routes().get(org)
        assert route is not None and route["pid"] is not None, (org, self.routes())
        return int(route["pid"])

    def directory(self, demo: str) -> Path:
        import json

        version = json.loads((self.bundles / "demo-image.json").read_text())["demos"][demo]
        return self.bundles / demo / version

    def failed(self, why: str) -> AssertionError:
        """A failure, the supervisor's whole log (its children's with it) kept beside the run's
        results (the workflow uploads PROVISA_TEST_LOG_DIR) and its end in the message."""
        text = self.server.dump_stderr_debug()
        log = Path(os.environ.get("PROVISA_TEST_LOG_DIR", self.bundles.parent)) / (
            "supervised-tier-server.log"
        )
        log.parent.mkdir(parents=True, exist_ok=True)
        log.write_text(text)
        return AssertionError(f"{why}\nserver log {log}; its end:\n{text[-6000:]}")


def _status(client: httpx.Client, demo: str) -> dict:
    status = client.get(f"/public/demos/{demo}/status", timeout=300)
    assert status.status_code == 200, status.text
    return status.json()


def _await_state(tier: _Tier, client: httpx.Client, demo: str, states: set[str]) -> str:
    deadline = time.monotonic() + _READY_S
    while True:
        state = _status(client, demo)["state"]
        if state in states:
            return state
        if state == "failed":
            raise tier.failed(f"{demo}'s template could not be prepared")
        if time.monotonic() > deadline:
            raise tier.failed(f"{demo}'s template never reached {sorted(states)} (last {state})")
        time.sleep(2)


def _rss_mb(pid: int) -> float:
    return rss_mb(pid)


class _PeakRss:
    """The largest resident memory a process reaches while it is sampled."""

    def __init__(self, pid: int) -> None:
        self.pid = pid
        self.peak_mb = 0.0
        self._done = threading.Event()
        self._thread = threading.Thread(target=self._sample, daemon=True)

    def _sample(self) -> None:
        while not self._done.is_set():
            self.peak_mb = max(self.peak_mb, _rss_mb(self.pid))
            self._done.wait(0.5)

    def __enter__(self) -> _PeakRss:
        self._thread.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self._done.set()
        self._thread.join()


@pytest.fixture
def tier(tmp_path_factory, monkeypatch) -> Iterator[_Tier]:
    """The supervisor serving both demos from their bundles, as the sandbox machine's compose
    starts it (packaging/linux/first-launch.sh provisa-sandbox), and the UI server's routing
    pointed at it."""
    from provisa import ui_server
    from tests.integration.demo_registry import DemoRegistry
    from tests.integration.isolated_server import IsolatedServer
    from provisa.core.port_lease import lease_run

    work = tmp_path_factory.mktemp("supervised")
    registry = DemoRegistry()
    registry.start()
    server = None
    children: list[int] = []
    try:
        for demo in (_WALKED, _OTHER):
            print(registry.push(_bundle(demo, work / f"built-{demo}")))
        bundles = work / "data" / "demo-bundles"
        synced = registry.start_stores(f"{_WALKED},{_OTHER}", bundles)
        print(synced.stdout, synced.stderr)
        assert synced.returncode == 0, (synced.stdout, synced.stderr)
        config = work / "config.yaml"
        _deployment_config(config)
        served = yaml.safe_load(config.read_text())
        served["naming"] = yaml.safe_load(_CLOUD_TIER_CONFIG.read_text())["naming"]
        config.write_text(yaml.safe_dump(served))
        first = lease_run(_PROCESSES)
        # One lease run (at most 50 ports): 8 a child, worldcup's template's 4 servers.
        pgwire_count = 48
        pgwire = lease_run(pgwire_count)
        server = IsolatedServer(
            "supervised",
            engine="duckdb",
            config=str(config),
            auth=_AUTH,
            app="provisa.sandbox_supervisor:deployment_app",
            factory=True,
            health="/live",
            env={
                "PROVISA_SANDBOX_TIER": "true",
                # The demos listed in the order their templates are prepared, one at a time, so
                # the second is prepared while the first's sandboxes open.
                "PROVISA_DEMO_BUNDLES": f"{_WALKED},{_OTHER}",
                "PROVISA_SANDBOX_TEMPLATE_BUILDS_AT_ONCE": "1",
                "PROVISA_DATA_DIR": str(work / "data"),
                "PROVISA_LOGS_ALLOWED_ROOTS": str(bundles),
                "PROVISA_SANDBOX_PORTS": f"{first}-{first + _PROCESSES - 1}",
                # A block of connector-server ports per child (sandbox_supervisor.py).
                "PROVISA_SANDBOX_PGWIRE_PORTS": f"{pgwire}-{pgwire + pgwire_count - 1}",
                "PROVISA_SANDBOX_MAX_PROCESSES": str(_PROCESSES),
                "PROVISA_SANDBOX_STARTS_AT_ONCE": "cpus",
                "PROVISA_SANDBOX_PG_CONNECTIONS": str(
                    _PROCESSES * child_connections(CHILD_POOL_FLOOR)
                ),
                "PROVISA_SANDBOX_CHILD_HOST": "127.0.0.1",
            },
        )
        # The children reach their supervisor on the loopback, as in the sandbox machine's
        # container (first-launch.sh): its port is the server's own.
        server._extra_env["PROVISA_SANDBOX_SUPERVISOR_URL"] = server.base_url
        server.start(timeout=600)
        monkeypatch.setattr(ui_server, "SANDBOX_SUPERVISOR_URL", server.base_url)
        monkeypatch.setattr(ui_server, "SANDBOX_API_URL", None)
        monkeypatch.setattr(ui_server, "SANDBOX_REGIONS_NODES", {})
        monkeypatch.setattr(ui_server, "API_BASE_URL", _NO_DEPLOYMENT_API)
        monkeypatch.setattr(ui_server, "_child_routes", {})
        made = _Tier(server, bundles)
        yield made
        children = [r["pid"] for r in made.routes().values() if r["pid"] is not None]
    finally:
        if server is not None:
            server.stop_process()
        # A child its supervisor did not stop in the time it was given is stopped here.
        for pid in children:
            if psutil.pid_exists(pid):
                psutil.Process(pid).kill()
        registry.stop()


def _open(tier: _Tier, demo: str) -> dict:
    """What the demos page sends when a visitor opens the demo, from a visitor's own client; a
    refused open keeps the supervisor's log (its children's with it) beside the run's results."""
    with _client() as client:
        opened = client.post(f"/public/demos/{demo}", timeout=600)
    if opened.status_code != 200:
        raise tier.failed(f"opening {demo}: {opened.status_code} {opened.text}")
    return opened.json()


def _places_free(client: httpx.Client, demo: str) -> int:
    return _status(client, demo)["places_free"]


def _reopen_a_stopped_demo(tier: _Tier) -> None:
    """REQ-2006: an idle demo's process is stopped, and its next open starts it. The sandbox's own
    process starts with it, not once the template's is ready and has written the sandbox's file:
    those two whole starts, one after the other, were half of a cold open's time (2026-12-14)."""
    from provisa import ui_server

    template = _template(_WALKED)
    with _client() as client:
        _await_state(tier, client, _WALKED, {"ready"})
        stopped = httpx.delete(f"{tier.supervisor}/children/{template}", timeout=120)
        assert stopped.json() == {"org": template, "stopped": True}
        ui_server._child_routes.clear()
        before = len(tier.server.dump_stderr_debug())
        sandbox = _open(tier, _WALKED)["org_id"]
    said = tier.server.dump_stderr_debug()[before:]
    print("\n".join(line for line in said.splitlines() if sandbox in line and "opened" in line))
    at = [
        said.find(line)
        for line in (
            f"sandbox process for {template} started",
            f"sandbox process for {sandbox} started",
            f"sandbox process for {template} ready",
            # One line for the open, with the time of each of its stages.
            f"demo sandbox {sandbox} of {_WALKED} opened in ",
        )
    ]
    assert -1 not in at and at == sorted(at), tier.failed(str(at))


def test_each_sandbox_and_template_runs_in_its_own_process_and_a_visitor_walks_the_tour(tier):
    from provisa.api.demo_sandbox import CLOSE_GRACE_S
    from provisa.core.demo import demo_tour

    rss: dict[str, Any] = {}
    with _client() as client:
        # A visitor's request for the first demo: its template is prepared first.
        _await_state(tier, client, _WALKED, {"ready"})
        walked_template = tier.pid(_template(_WALKED))
        rss["template idle"] = {_WALKED: _rss_mb(walked_template)}
        breakdown = {"template idle": memory_breakdown(walked_template)}
        # The second demo's template takes its turn in a process of its own once the first's is
        # ready; the sandboxes open while it is being prepared.
        building = _await_state(tier, client, _OTHER, {"building", "ready"})
        if building != "building":
            raise tier.failed(f"{_OTHER}'s template was ready before any sandbox opened")
        other_template = tier.pid(_template(_OTHER))
        free = _places_free(client, _WALKED)
        with _PeakRss(other_template) as landing:
            with ThreadPoolExecutor(max_workers=2) as pool:
                opened = list(pool.map(lambda _: _open(tier, _WALKED), range(2)))
            during = _status(client, _OTHER)["state"]
            sandboxes = [o["org_id"] for o in opened]
            assert len(set(sandboxes)) == 2, opened
            pids = {
                _template(_WALKED): walked_template,
                _template(_OTHER): other_template,
                **{org: tier.pid(org) for org in sandboxes},
            }
            assert len(set(pids.values())) == 4, pids
            assert tier.pid(_template(_OTHER)) == other_template, "its preparation was restarted"
            # REQ-2006 (amended 2026-12-08): each child's start, process start to /live, with
            # the others running; none runs the deployment boot, so none waits on another's.
            starts = {org: tier.routes()[org]["start_s"] for org in pids}
            print(f"child start times (s), {len(pids)} children running: {json.dumps(starts)}")
            rss["sandbox idle"] = {org: _rss_mb(pids[org]) for org in sandboxes}
            breakdown["sandbox idle"] = memory_breakdown(pids[sandboxes[0]])
            print(f"{_OTHER}'s template was {during} once both sandboxes were open; pids {pids}")
            assert _places_free(client, _WALKED) == free - 2
            _await_state(tier, client, _OTHER, {"ready"})
        rss["template landing peak"] = {_OTHER: landing.peak_mb}

        # One visitor walks the tour through the routed path.
        sandbox = opened[0]
        token = {"Authorization": f"Bearer {sandbox['token']}", "x-org-provisa": sandbox["org_id"]}
        walk = Walk(client, token, all_roles(client, token), tier.failed)
        walked = walk.run(tier.directory(_WALKED))
        print("\n".join(walked))
        steps = {s["key"] for s in demo_tour(tier.directory(_WALKED))}
        assert any(line.split(" ", 1)[0] in steps for line in walked), "its tour runs nothing"
        rss["sandbox after its tour"] = {sandbox["org_id"]: _rss_mb(pids[sandbox["org_id"]])}
        breakdown["sandbox after its tour"] = memory_breakdown(pids[sandbox["org_id"]])

        # What sandboxClosing.ts sends as the visitor's tab unloads: deleted once the grace has
        # passed (the designated process's reaper, each minute), its process stopped.
        closed = client.post("/sandboxes/closing", headers=token, timeout=60)
        assert closed.status_code == 204, closed.text
        deadline = time.monotonic() + CLOSE_GRACE_S + 240
        while _places_free(client, _WALKED) != free - 1 or sandbox["org_id"] in tier.routes():
            if time.monotonic() > deadline:
                raise tier.failed(f"the closed sandbox {sandbox['org_id']} was not deleted")
            time.sleep(10)
        assert not psutil.pid_exists(pids[sandbox["org_id"]]), "its process outlived it"

    _reopen_a_stopped_demo(tier)

    print(f"resident memory (MB): {json.dumps(rss)}")
    print(f"memory by kind (MB): {json.dumps(breakdown)}")
    out = Path(os.environ.get("PROVISA_TEST_LOG_DIR", tier.bundles.parent)) / "supervised-rss.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(rss, indent=2))
    (out.parent / "supervised-memory.json").write_text(json.dumps(breakdown, indent=2))
    (out.parent / "supervised-start-times.json").write_text(json.dumps(starts, indent=2))
    assert all(isinstance(s, float) and s > 0 for s in starts.values()), starts
    # The sandbox VM's budget per process (tests/integration/sandbox_rss.py): an idle or toured
    # process under CHILD_RSS_BUDGET_MB, a template's landing under LANDING_RSS_BUDGET_MB.
    over = {
        f"{measure} {org}": mb
        for measure, by_org in rss.items()
        for org, mb in by_org.items()
        if mb
        >= (LANDING_RSS_BUDGET_MB if measure == "template landing peak" else CHILD_RSS_BUDGET_MB)
    }
    assert not over, (over, CHILD_RSS_BUDGET_MB, LANDING_RSS_BUDGET_MB)
