# Copyright (c) 2026 Kenneth Stott
# Canary: 46925b64-26d7-4ae8-b58e-bf1a062bb003
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An idle demo opens in the process kept for the next open, while its template's starts (REQ-2006).

Under process-per-sandbox a demo idle long enough has no process: its next open starts its
template's, and the sandbox it opens is served by a process of its own. Started one after the other,
those two starts were half of a cold open's time (measured 2026-12-14: 15 of 30 s on a tier of five
demos, whichever else was open). The tier keeps one sandbox's process started for the next open,
whichever its demo (Supervisor.keep_next), so a cold open waits for one start alone and an open of a
ready demo for none. A real supervisor, its children, and the requests the UI server
sends it."""

# Requirements: REQ-2006

from __future__ import annotations

import time

import httpx
import psutil
import pytest

from provisa.core.sandbox_pg_budget import CHILD_POOL_FLOOR, child_connections
from tests.integration.test_demo_sandboxes_e2e import _JWT_SECRET, _demo, _deployment_config
from tests.integration.test_sandbox_supervised import _NO_DEPLOYMENT_API, _client

pytestmark = [pytest.mark.integration, pytest.mark.local_platform]

_DEMO = "alpha"
_PROCESSES = 4
_PGWIRE = 16


@pytest.fixture
def tier(tmp_path, monkeypatch):
    from provisa import ui_server
    from provisa.core.port_lease import lease_run
    from tests.integration.isolated_server import IsolatedServer

    demos = tmp_path / "named"
    _demo(demos, _DEMO, published=True)
    config = tmp_path / "config.yaml"
    _deployment_config(config)
    first, pgwire = lease_run(_PROCESSES), lease_run(_PGWIRE)
    server = IsolatedServer(
        "coldopen",
        engine="duckdb",
        config=str(config),
        control_plane="own",
        auth={"provider": "basic", "jwt_secret": _JWT_SECRET, "assignments_source": "provisa"},
        app="provisa.sandbox_supervisor:deployment_app",
        factory=True,
        health="/live",
        env={
            "PROVISA_SANDBOX_TIER": "true",
            "PROVISA_NAMED_DEMOS_DIR": str(demos),
            "PROVISA_DATA_DIR": str(tmp_path / "data"),
            "PROVISA_SANDBOX_PORTS": f"{first}-{first + _PROCESSES - 1}",
            "PROVISA_SANDBOX_PGWIRE_PORTS": f"{pgwire}-{pgwire + _PGWIRE - 1}",
            "PROVISA_SANDBOX_MAX_PROCESSES": str(_PROCESSES),
            "PROVISA_SANDBOX_STARTS_AT_ONCE": "cpus",
            "PROVISA_SANDBOX_PG_CONNECTIONS": str(_PROCESSES * child_connections(CHILD_POOL_FLOOR)),
            "PROVISA_SANDBOX_CHILD_HOST": "127.0.0.1",
        },
    )
    # The children reach their supervisor on the loopback, as in the sandbox machine's container.
    server._extra_env["PROVISA_SANDBOX_SUPERVISOR_URL"] = server.base_url
    children: list[int] = []
    try:
        server.start(timeout=240)
        monkeypatch.setattr(ui_server, "SANDBOX_SUPERVISOR_URL", server.base_url)
        monkeypatch.setattr(ui_server, "SANDBOX_API_URL", None)
        monkeypatch.setattr(ui_server, "SANDBOX_REGIONS_NODES", {})
        monkeypatch.setattr(ui_server, "API_BASE_URL", _NO_DEPLOYMENT_API)
        monkeypatch.setattr(ui_server, "_child_routes", {})
        yield server
        children = [r["pid"] for r in _routes(server).values() if r["pid"] is not None]
    finally:
        server.stop_process()
        # A child its supervisor did not stop in the time it was given is stopped here.
        for pid in children:
            if psutil.pid_exists(pid):
                psutil.Process(pid).kill()


def _routes(server) -> dict[str, dict]:
    return httpx.get(f"{server.base_url}/routes", timeout=30).json()


def _open(server) -> dict:
    deadline = time.monotonic() + 300
    with _client() as client:
        while True:
            opened = client.post(f"/public/demos/{_DEMO}", timeout=300)
            if opened.status_code == 200:
                return opened.json()
            assert opened.status_code == 503, opened.text
            assert time.monotonic() < deadline, server.dump_stderr_debug()[-6000:]
            time.sleep(2)


def test_an_idle_demo_opens_in_the_process_kept_for_it_while_its_templates_starts(tier):
    from provisa import ui_server
    from provisa.api.sandbox_tier import template_org_id

    template = template_org_id(_DEMO)
    first = _open(tier)  # its template is prepared, by the supervisor's order
    (kept,) = set(_routes(tier)) - {template, first["org_id"]}

    # As the idle limit stops it (Supervisor.stop_idle).
    stopped = httpx.delete(f"{tier.base_url}/children/{template}", timeout=120)
    assert stopped.json() == {"org": template, "stopped": True}
    ui_server._child_routes.clear()
    before = len(tier.dump_stderr_debug())
    opened = _open(tier)
    said = tier.dump_stderr_debug()[before:]
    sandbox = opened["org_id"]
    assert sandbox == kept and f"sandbox process for {sandbox} started" not in said
    line = next(x for x in said.splitlines() if f"{sandbox} of {_DEMO} opened in " in x)
    print(line)

    at = [
        said.find(part)
        for part in (
            f"sandbox process for {template} started",
            f"sandbox process for {template} ready",
            line,
        )
    ]
    assert -1 not in at and at == sorted(at), said[-6000:]
    # One line for the open, with the time of each of its stages in every process.
    for stage in (
        "its template's process ready ",
        "its demo's readiness ",
        "its schema ",
        "the template's model ",
        "its own process ",
        "its open, in its own process ",
        "its runtime ",
    ):
        assert stage in line, line
    # The sandbox is the visitor's, served by the process kept for it. The place left is a
    # visitor's: no other process is kept in it.
    assert set(_routes(tier)) == {template, first["org_id"], sandbox}
    with _client() as client:
        me = client.get(
            "/auth/me",
            headers={"Authorization": f"Bearer {opened['token']}", "x-org-provisa": sandbox},
            timeout=60,
        )
    assert me.status_code == 200, me.text
