# Copyright (c) 2026 Kenneth Stott
# Canary: 4e8b2a17-93c6-4d05-b7f1-6a2c9d3e0b58
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2403: the first request after a worker reports ready pays no one-time cost.

A real server (DuckDB engine, a SQLite source, its own control plane) is started and waited on
/ready. The first data request after that is timed against the first requests of other query
shapes: every one of them compiles its own shape, so the only cost the first may carry beyond
theirs is what the worker builds on first use. The readiness warm-up builds it before ready, so
the first request is within 30 ms of the median of the later first compiles.

REQ-2403's three costs are recorded apart as junit properties, on a pass and on a failure: the
one-time startup cost (the first request over the median later first compile), the first-compile
cost (that median) and the warm cost (the median of the same shapes asked again)."""

# Requirements: REQ-2403

from __future__ import annotations

import statistics
import tempfile
import time
from pathlib import Path

import httpx
import pytest

pytestmark = [pytest.mark.integration]

pytest.importorskip("duckdb")

_CONFIG = "tests/fixtures/duckdb_sqlite_config.yaml"
#: REQ-2403 cold-start target 3: the first request after ready is no more than 30 ms over warm,
#: its own shape's compile aside.
_BUDGET_S = 0.030
#: The shapes asked after the first request, each compiled for the first time there.
_LATER_COLUMNS = ("petId", "userId", "status")


def _ms(seconds: float) -> float:
    return round(seconds * 1000, 1)


def _timed(client: httpx.Client, column: str) -> float:
    started = time.perf_counter()
    resp = client.post("/data/graphql", json={"query": f"{{ inquiries(limit: 1) {{ {column} }} }}"})
    elapsed = time.perf_counter() - started
    assert resp.status_code == 200, resp.text  # noqa: PLR2004 - HTTP OK
    body = resp.json()
    assert not body.get("errors"), body
    assert len(body["data"]["inquiries"]) == 1, body
    return elapsed


@pytest.mark.parametrize(
    "diag",
    [f"cold-{i}" for i in range(5)] + [f"natural-{i}" for i in range(6)],
)
def test_the_first_request_after_ready_costs_what_a_later_first_compile_costs(
    record_property,
    diag,
) -> None:
    from tests.integration.isolated_server import IsolatedServer

    with tempfile.TemporaryDirectory() as store_dir:
        server = IsolatedServer(
            "first_request_after_ready",
            engine="duckdb",
            config=_CONFIG,
            control_plane="own",
            materialize_store_url=f"duckdb:///{Path(store_dir) / 'materialize.duckdb'}",
            health="/ready",
            app="tests.integration.diag_sampler_app:app",
            env={
                "DIAG_OUT": f"{store_dir}/diag.jsonl",
                "DIAG_ARM": diag.split("-")[0],
                **({"PYTHONPYCACHEPREFIX": f"{store_dir}/pyc"} if diag.startswith("cold") else {}),
            },
        )
        server.start()
        try:
            with httpx.Client(base_url=server.base_url, timeout=60.0) as client:
                # The connection is opened before the clock starts, so every timed request rides it.
                assert client.get("/live").status_code == 200  # noqa: PLR2004 - HTTP OK
                t0 = time.time()
                first = _timed(client, "id")
                t1 = time.time()
                later = [_timed(client, column) for column in _LATER_COLUMNS]
                # The same shapes again: compiled now, and no answer is cached unless asked for.
                warm = [_timed(client, column) for column in _LATER_COLUMNS]
        finally:
            time.sleep(2)
            err = server.dump_stderr_debug()
            server.stop_process()
        import json

        rows = [json.loads(x) for x in open(f"{store_dir}/diag.jsonl") if x.endswith("\n")]
        print(
            "DIAG",
            diag,
            "first",
            _ms(first),
            "later",
            [_ms(t) for t in later],
            "warm",
            [_ms(t) for t in warm],
        )
        for r in rows:
            if r[0] == "bg" and r[4] > t0 - 1.5 and r[2] < t0 + 1:
                print("DIAG bg", diag, r[1], *(round(x - t0, 3) for x in r[2:]))
            if r[0] == "ev" and r[2] > t0 - 4:
                print("DIAG ev", diag, r[1], round((r[2] - t0) * 1000), round(r[3] * 1000), r[4])
            if r[0] == "gc" and r[3] > t0 - 1.5:
                print("DIAG gc", diag, r[1], *(round(x - t0, 3) for x in r[2:]))
        if first - statistics.median(later) > 0.015:
            for r in rows:
                if r[0] == "s" and t0 - 0.05 <= r[1] <= t1 + 0.02:
                    print("DIAG s", diag, round((r[1] - t0) * 1000), round(r[2] * 1000), r[3])
            for line in err.splitlines()[-60:]:
                print("DIAG err", diag, line[:260])

    later_first_compile = statistics.median(later)
    one_time = first - later_first_compile
    # The measured times, in the lane's junit.xml whether the test passes or fails.
    record_property("first_request_ms", _ms(first))
    record_property("later_first_compiles_ms", [_ms(t) for t in later])
    record_property("warm_requests_ms", [_ms(t) for t in warm])
    record_property("one_time_startup_cost_ms", _ms(one_time))
    record_property("median_first_compile_ms", _ms(later_first_compile))
    record_property("median_warm_ms", _ms(statistics.median(warm)))
    assert False, "DIAG"
    assert one_time <= _BUDGET_S, (
        f"first request after ready {_ms(first)} ms; later first compiles "
        f"{[_ms(t) for t in later]} ms (median {_ms(later_first_compile)} ms)"
    )
