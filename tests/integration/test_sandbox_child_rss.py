# Copyright (c) 2026 Kenneth Stott
# Canary: 449ac35b-5063-4d3f-a511-4c64f42d8dfd
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Integration: a sandbox tier process's resident memory stays under its budget (REQ-2006,
amended 2026-11-30: a process per demo template and per visitor sandbox).

The ``test`` instance. The supervisor (provisa/sandbox_supervisor.py) serves one small published
demo on the local platform; its template is prepared in a process of its own and a visitor opens a
sandbox of it in another. Each process's resident memory is measured as the supervised walk
measures it (tests/integration/test_sandbox_supervised.py, ``supervised-rss.json``: psutil's RSS
of the process the supervisor names for the org) and held under
:data:`tests.integration.sandbox_rss.CHILD_RSS_BUDGET_MB`, the budget the sandbox VM's arithmetic
gives a process (that module's docstring).
"""

# Requirements: REQ-2006

from __future__ import annotations

import time
from collections.abc import Iterator

import httpx
import psutil
import pytest

from provisa.core.sandbox_pg_budget import (
    BUDGET_ENV,
    CHILD_POOL_FLOOR,
    child_connections,
    child_pool,
)
from tests.integration.sandbox_rss import CHILD_RSS_BUDGET_MB, rss_mb
from tests.integration.test_demo_sandboxes_e2e import _deployment_config, _demo

pytestmark = [pytest.mark.integration, pytest.mark.local_platform]

_DEMO = "beta"
_JWT_SECRET = "sandbox-child-rss-signing-secret-0123456789abcdef"
#: A process for the template, one for the sandbox, and room for a restart's port.
_PROCESSES = 4
_READY_S = 300
#: The children's control-plane connections together: two per pool for each process.
_PG_BUDGET = _PROCESSES * child_connections(CHILD_POOL_FLOOR)


@pytest.fixture
def tier(tmp_path, monkeypatch) -> Iterator[object]:
    from provisa import ui_server
    from tests.integration.isolated_server import IsolatedServer
    from provisa.core.port_lease import lease_run

    demos = tmp_path / "named"
    _demo(demos, _DEMO, published=True)
    config = tmp_path / "config.yaml"
    _deployment_config(config)
    first = lease_run(_PROCESSES)
    pgwire_count = _PROCESSES * 12  # one lease run (at most 50 ports)
    pgwire = lease_run(pgwire_count)
    server = IsolatedServer(
        "sbxchildrss",
        engine="duckdb",
        config=str(config),
        # Its own control plane: a demo's template org (sbxtpl<demo>) is global.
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
            # A block of connector-server ports per child (sandbox_supervisor.py).
            "PROVISA_SANDBOX_PGWIRE_PORTS": f"{pgwire}-{pgwire + pgwire_count - 1}",
            "PROVISA_SANDBOX_MAX_PROCESSES": str(_PROCESSES),
            "PROVISA_SANDBOX_STARTS_AT_ONCE": "cpus",
            BUDGET_ENV: str(_PG_BUDGET),
            "PROVISA_SANDBOX_CHILD_HOST": "127.0.0.1",
        },
    )
    # The children reach their supervisor on the loopback: its port is the server's own.
    server._extra_env["PROVISA_SANDBOX_SUPERVISOR_URL"] = server.base_url
    server.start(timeout=300)
    monkeypatch.setattr(ui_server, "SANDBOX_SUPERVISOR_URL", server.base_url)
    monkeypatch.setattr(ui_server, "SANDBOX_API_URL", None)
    monkeypatch.setattr(ui_server, "SANDBOX_REGIONS_NODES", {})
    monkeypatch.setattr(ui_server, "_child_routes", {})
    children: list[int] = []
    try:
        yield server
        children = [r["pid"] for r in _routes(server).values() if r["pid"] is not None]
    finally:
        server.stop_process()
        # A child its supervisor did not stop in the time it was given is stopped here: one left
        # running keeps its port, and a later run leased that port reaches it instead of its own.
        for pid in children:
            if psutil.pid_exists(pid):
                psutil.Process(pid).kill()


def _routes(tier) -> dict[str, dict]:
    answer = httpx.get(f"{tier.base_url}/routes", timeout=30)
    assert answer.status_code == 200, answer.text
    return answer.json()


def _pid(tier, org: str) -> int:
    route = _routes(tier).get(org)
    assert route is not None and route["pid"] is not None, (org, _routes(tier))
    return int(route["pid"])


def _pg_connections(pid: int, plane_url: str) -> int:
    """The connections the process ``pid`` holds open to the control-plane server at
    ``plane_url``."""
    from sqlalchemy import make_url

    port = make_url(plane_url).port or 5432
    return sum(
        1
        for conn in psutil.Process(pid).net_connections(kind="tcp")
        if conn.raddr and conn.raddr.port == port and conn.status == psutil.CONN_ESTABLISHED
    )


def test_a_template_and_a_sandbox_process_each_stay_under_the_budget(tier):
    from provisa.api.sandbox_tier import template_org_id
    from tests.integration.test_sandbox_supervised import _client

    template = template_org_id(_DEMO)
    with _client() as client:
        deadline = time.monotonic() + _READY_S
        while True:
            status = client.get(f"/public/demos/{_DEMO}/status", timeout=120)
            assert status.status_code == 200, (status.text, tier.dump_stderr_debug()[-6000:])
            state = status.json()["state"]
            if state == "ready":
                break
            assert state != "failed", tier.dump_stderr_debug()[-6000:]
            assert time.monotonic() < deadline, (state, tier.dump_stderr_debug()[-6000:])
            time.sleep(2)
        template_mb = rss_mb(_pid(tier, template))
        template_pg = _pg_connections(_pid(tier, template), tier.plane.url)
        opened = client.post(f"/public/demos/{_DEMO}", timeout=300)
        assert opened.status_code == 200, (opened.text, tier.dump_stderr_debug()[-6000:])
        sandbox = opened.json()["org_id"]
        sandbox_mb = rss_mb(_pid(tier, sandbox))
        sandbox_pg = _pg_connections(_pid(tier, sandbox), tier.plane.url)
        template_pg_after = _pg_connections(_pid(tier, template), tier.plane.url)
    print(f"resident memory (MB): template {template_mb}, sandbox {sandbox_mb}")
    print(
        f"control-plane connections: template {template_pg} ready, {template_pg_after} after the "
        f"open; sandbox {sandbox_pg}"
    )
    # REQ-2006: each holds at most its share of the tier's control-plane connections.
    share = child_connections(child_pool(_PG_BUDGET, _PROCESSES))
    for org, held in (
        (template, template_pg),
        (template, template_pg_after),
        (sandbox, sandbox_pg),
    ):
        assert 0 < held <= share, (org, held, share)
    assert template_mb < CHILD_RSS_BUDGET_MB, (template, template_mb, CHILD_RSS_BUDGET_MB)
    assert sandbox_mb < CHILD_RSS_BUDGET_MB, (sandbox, sandbox_mb, CHILD_RSS_BUDGET_MB)
