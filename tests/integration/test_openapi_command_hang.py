# Copyright (c) 2026 Kenneth Stott
# Canary: f3a1b2c4-d5e6-7f8a-9b0c-1d2e3f4a5b6c
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Regression: GET /data/rest/meta/commands/provisa.list_schemas must answer, never hang.

Swagger UI's Execute on that route spun with no response (maintainer, 2026-12-03). The route
calls list_schemas_command -> catalog_commands.list_schemas -> tools._catalog ->
_build_catalog_tables_async, which reads the catalog tables through state.model_db.acquire().

This hits the route through a REAL uvicorn server with the full middleware stack (the request
threads, per-request connection loops), one request at a time and as a concurrent burst, with the
query strings Swagger UI sends. Every request has a client timeout well under the server's request
deadline: a healthy route answers in well under a second. A request that does not answer fails
the test with every thread's stack of every worker: main.py registers faulthandler on SIGUSR1,
so the stack lands in the server log, which the failure message carries."""

# Requirements: REQ-828, REQ-1929

from __future__ import annotations

import json
import os
import signal
import time
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest

from tests.integration.worker_boot_harness import WorkerBoot

pytestmark = [pytest.mark.integration]

_PG_HOST = os.environ.get("PG_HOST", "localhost")
_PG_PORT = int(os.environ.get("PG_PORT", "5432"))
_PATH = "/data/rest/meta/commands/provisa.list_schemas"

# Below the 30-second pool wait and the 60-second request deadline: a healthy route answers in
# well under a second; a hanging one does not answer at all.
_CLIENT_TIMEOUT = 15.0
# Time for faulthandler to write every thread's stack after SIGUSR1.
_DUMP_WAIT_S = 3.0

# What Swagger UI sends for the operation: nothing, its empty arrays, and the samples it fills
# the JSON parameters with from their schemas (the first enum value of each column).
_SWAGGER_PARAMS = [
    {},
    {"filter": json.dumps([]), "orderBy": json.dumps([])},
    {"filter": json.dumps([{"field": "schema", "comparator": "eq", "value": {}}])},
    {"orderBy": json.dumps([{"field": "schema", "direction": "asc"}])},
    {
        "filter": json.dumps([{"field": "schema", "comparator": "eq", "value": "string"}]),
        "orderBy": json.dumps([{"field": "schema", "direction": "asc"}]),
        "limit": "1",
        "offset": "0",
    },
]


@pytest.fixture(scope="module")
def server():
    boot = WorkerBoot(
        2,
        pg_host=_PG_HOST,
        pg_port=_PG_PORT,
        env={"PYTHONFAULTHANDLER": "1"},
    )
    boot.create_database()
    try:
        boot.start()
        boot.wait_all_ready(timeout=300)
        yield boot
    finally:
        boot.cleanup()


def _stacks(boot: WorkerBoot) -> str:
    """Every thread's stack of every worker, from the server log (faulthandler on SIGUSR1)."""
    for pid in boot.worker_pids():
        try:
            os.kill(pid, signal.SIGUSR1)
        except ProcessLookupError:
            continue
    time.sleep(_DUMP_WAIT_S)
    return boot.log_text()[-60000:]


def _get(boot: WorkerBoot, params: dict, role: str = "org_admin") -> httpx.Response:
    try:
        return httpx.get(
            f"http://127.0.0.1:{boot.ports['http']}{_PATH}",
            params=params,
            headers={"X-Provisa-Role": role},
            timeout=_CLIENT_TIMEOUT,
        )
    except httpx.TimeoutException:
        pytest.fail(
            f"GET {_PATH} {params} as {role} gave no answer in {_CLIENT_TIMEOUT}s. "
            f"Server threads:\n{_stacks(boot)}"
        )


def test_list_schemas_returns_without_hanging(server):
    resp = _get(server, {})
    assert resp.status_code == 200, resp.text
    rows = resp.json()["data"]
    # The boot config's one domain is among the schemas the admin reads.
    assert "sales" in {r["schema"] for r in rows}, rows


@pytest.mark.parametrize("params", _SWAGGER_PARAMS, ids=lambda p: ",".join(p) or "none")
def test_list_schemas_with_swagger_params_answers(server, params):
    """Each query string Swagger UI sends is answered: rows, or a named refusal."""
    resp = _get(server, params)
    assert resp.status_code in (200, 400), resp.text


def test_concurrent_burst_answers(server):
    """The UI's page load and Execute arrive together: a burst over both workers all answers."""
    calls = [p for p in _SWAGGER_PARAMS for _ in range(4)]
    with ThreadPoolExecutor(max_workers=len(calls)) as pool:
        answers = list(pool.map(lambda p: _get(server, p), calls))
    assert all(r.status_code in (200, 400) for r in answers), [
        (r.status_code, r.text[:200]) for r in answers if r.status_code not in (200, 400)
    ]
