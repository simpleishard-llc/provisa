# Copyright (c) 2026 SimpleIsHard LLC
# Canary: c818dcf6-7213-487e-b8e8-9e4322adc4dc
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A closed demo sandbox leaves nothing of itself in the process that served it (REQ-2006, REQ-2149).

The demo image's check opens every demo in one process. That process grew to 12 GB over thirty
demos (Docker Image run 49225080847): every full garbage collection, which stops every thread,
took 10 to 58 seconds, and the machine's kernel ended it twice.

One sandbox tier serves one small demo. Visitors open a sandbox of it one after another, each
reads it as its tour does, and closes it. Once the reaper has deleted them, the process holds none
of their runtimes, and what it walks in a collection is what it walked after the first one."""

# Requirements: REQ-2006, REQ-2149

from __future__ import annotations

import time

import httpx
import psutil
import pytest

from tests.integration.test_demo_sandboxes_e2e import (
    _JWT_SECRET,
    _demo,
    _deployment_config,
    _opened,
    _sql,
)

pytestmark = [pytest.mark.integration, pytest.mark.local_platform]

_VISITORS = 5
#: A closed sandbox is deleted CLOSE_GRACE_S (120 s) after its tab closed, at the next minute's pass.
_REAPED_S = 300


@pytest.fixture(scope="module")
def tier(tmp_path_factory):
    from tests.integration.isolated_server import IsolatedServer

    work = tmp_path_factory.mktemp("closed_sandboxes_memory")
    demos = work / "named"
    _demo(demos, "beta", published=True)
    config = work / "config.yaml"
    _deployment_config(config)
    srv = IsolatedServer(
        "sbxmemorye2e",
        engine="duckdb",
        config=str(config),
        control_plane="own",  # a demo's template org is global
        auth={"provider": "basic", "jwt_secret": _JWT_SECRET, "assignments_source": "provisa"},
        env={
            "PROVISA_SANDBOX_TIER": "true",
            "PROVISA_NAMED_DEMOS_DIR": str(demos),
            "PROVISA_DATA_DIR": str(work / "data"),
            "PROVISA_LEAK_PROBE": "1",
        },
    )
    srv.start(timeout=240)
    try:
        yield srv
    finally:
        srv.stop_process()


def _headers(sandbox: dict) -> dict[str, str]:
    return {"Authorization": f"Bearer {sandbox['token']}", "x-org-provisa": sandbox["org_id"]}


def _visit(tier) -> str:
    """One visitor: a sandbox opened, read in SQL, GraphQL and Cypher, and closed. Its org."""
    sandbox = _opened(tier, "beta")
    read = _sql(tier, sandbox, "SELECT name FROM animals")
    assert read.status_code == 200, read.text
    for path, body in (
        ("/data/graphql", {"query": "{ __schema { queryType { name } } }"}),
        ("/data/cypher", {"query": "CALL db.labels()"}),
    ):
        answer = httpx.post(
            f"{tier.base_url}{path}", json=body, headers=_headers(sandbox), timeout=120
        )
        assert answer.status_code == 200, answer.text
    closed = httpx.post(f"{tier.base_url}/sandboxes/closing", headers=_headers(sandbox), timeout=60)
    assert closed.status_code == 204, closed.text
    return sandbox["org_id"]


def _probe(tier, watcher: dict, what: str) -> dict:
    answer = httpx.get(
        f"{tier.base_url}/debug/leak-probe?{what}", headers=_headers(watcher), timeout=600
    )
    assert answer.status_code == 200, answer.text
    return answer.json()


def _runtimes(tier, watcher: dict) -> dict:
    return _probe(tier, watcher, "runtimes=true")


def _reaped(tier, watcher: dict, orgs: list[str]) -> dict:
    """The process's runtimes once none of ``orgs`` is served."""
    deadline = time.monotonic() + _REAPED_S
    while True:
        held = _runtimes(tier, watcher)
        open_yet = [r for r in held["served"] if r.split("/")[0] in orgs]
        if not open_yet:
            return held
        assert time.monotonic() < deadline, open_yet
        time.sleep(10)


def test_closed_sandboxes_leave_no_runtime_and_no_growth(tier):
    process = psutil.Process(tier._proc.pid)
    watcher = _opened(tier, "beta")  # stays open: the probe is asked with its token
    first = _reaped(tier, watcher, [_visit(tier)])
    _probe(tier, watcher, "objects=mark")
    resident = [process.memory_info().rss // 2**20]
    gone = []
    for _ in range(_VISITORS):
        gone.append(_visit(tier))
        resident.append(process.memory_info().rss // 2**20)
    opened = _runtimes(tier, watcher)
    after = _reaped(tier, watcher, gone)
    resident.append(process.memory_info().rss // 2**20)
    said = (
        f"resident MiB {resident}; objects walked: one visitor {first['objects']}, "
        f"{_VISITORS} open {opened['objects']}, closed {after['objects']}; a collection: "
        f"{first['collection_s']:.2f}s, {opened['collection_s']:.2f}s, "
        f"{after['collection_s']:.2f}s; served {opened['served']}"
    )
    print(said)
    for of, counted in _probe(tier, watcher, "objects=grown").items():
        print(f"new objects, {of}:", *(f"{n} {what}" for what, n in counted.items()), sep="\n    ")
    kept = [*first["kept"], *after["kept"]]
    for runtime in kept:
        print(f"kept {runtime['org']}, by:", *runtime["held_by"], sep="\n    ")
    assert not kept, (said, [k["org"] for k in kept])
    assert after["objects"] < first["objects"] * 1.05, said
