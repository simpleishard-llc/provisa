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
the first request is within 30 ms of the median of the later first compiles."""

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


def _timed(client: httpx.Client, column: str) -> float:
    started = time.perf_counter()
    resp = client.post("/data/graphql", json={"query": f"{{ inquiries(limit: 1) {{ {column} }} }}"})
    elapsed = time.perf_counter() - started
    assert resp.status_code == 200, resp.text  # noqa: PLR2004 - HTTP OK
    body = resp.json()
    assert not body.get("errors"), body
    assert len(body["data"]["inquiries"]) == 1, body
    return elapsed


def test_the_first_request_after_ready_costs_what_a_later_first_compile_costs(
    record_property,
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
        )
        server.start()
        try:
            with httpx.Client(base_url=server.base_url, timeout=60.0) as client:
                # The connection is opened before the clock starts, so every timed request rides it.
                assert client.get("/live").status_code == 200  # noqa: PLR2004 - HTTP OK
                first = _timed(client, "id")
                later = [_timed(client, column) for column in ("petId", "userId", "status")]
        finally:
            server.stop_process()

    later_first_compile = statistics.median(later)
    # The measured times, in the lane's junit.xml whether the test passes or fails.
    record_property("first_request_ms", round(first * 1000, 1))
    record_property("later_first_compiles_ms", [round(t * 1000, 1) for t in later])
    assert first - later_first_compile <= _BUDGET_S, (
        f"first request after ready {first * 1000:.1f} ms; later first compiles "
        f"{[round(t * 1000, 1) for t in later]} ms (median {later_first_compile * 1000:.1f} ms)"
    )
