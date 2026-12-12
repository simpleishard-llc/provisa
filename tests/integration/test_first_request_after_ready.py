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


def _boot(i: int) -> str:
    """TEMPORARY diagnostic (REQ-2403)."""
    import gc

    from tests.integration.isolated_server import IsolatedServer

    pauses: list[str] = []
    at: list[float] = []

    def _gc(phase: str, info: dict) -> None:
        if phase == "start":
            at.append(time.perf_counter())
        elif at:
            ms = (time.perf_counter() - at.pop()) * 1000
            if ms > 1:
                pauses.append(f"gen{info['generation']} {ms:.1f} ms ended {time.time():.4f}")

    with tempfile.TemporaryDirectory() as store_dir:
        server = IsolatedServer(
            f"warmup_diag_{i}",
            engine="duckdb",
            config=_CONFIG,
            control_plane="own",
            materialize_store_url=f"duckdb:///{Path(store_dir) / 'materialize.duckdb'}",
            health="/ready",
            app="tests.integration.warmup_diag_app:app",
            env={"WARMUP_DIAG_PROFILE": "1" if i % 2 else ""},
        )
        server.start()
        try:
            with httpx.Client(base_url=server.base_url, timeout=60.0) as client:
                assert client.get("/live").status_code == 200  # noqa: PLR2004 - HTTP OK
                gc.callbacks.append(_gc)
                times = []
                for column in ("id", "petId", "userId", "status"):
                    began = time.time()
                    times.append(f"{began:.4f}+{_timed(client, column) * 1000:.1f}ms")
                gc.callbacks.remove(_gc)
        finally:
            server.stop_process()
    return f"boot {i}: {times} client gc {pauses}"


def test_the_first_request_after_ready_costs_what_a_later_first_compile_costs() -> None:
    raise AssertionError("DIAG\n" + "\n".join(_boot(i) for i in range(8)))
