# Copyright (c) 2026 Kenneth Stott
# Canary: 8d2e4b71-5a96-4c03-9f18-2b7c6e0a1d59
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2320, REQ-1914: a first start builds the model once.

A fresh control plane holds no type its sources give their columns: the first detached check
records them after the start. They are what the running model already has, so recording them is no
change the build reads, and the model is not built again for it. A real server (the default demo's
DuckDB engine and SQLite source, a control plane of its own) is started; once the check has recorded
the types and the server has settled, it has built its model exactly once, at boot.

What a start costs is told as a warning, in the run's summary on a pass and on a failure: start to
ready, start to the first read the compiled adapter answered, and each build with its seconds."""

# Requirements: REQ-2320, REQ-1914, REQ-2403

from __future__ import annotations

import tempfile
import time
import warnings
from pathlib import Path
from typing import Any

import httpx
import pytest
import sqlalchemy as sa

pytestmark = [pytest.mark.integration]

pytest.importorskip("duckdb")

_CONFIG = "tests/fixtures/duckdb_sqlite_config.yaml"
_READ = {"query": "{ inquiries(limit: 1) { id } }"}
#: How long the compiled adapter has to answer its first read after ready.
_KEPT_WITHIN_S = 120.0


def _served(client: httpx.Client) -> int:
    resp = client.get("/test/state")
    assert resp.status_code == 200, resp.text  # noqa: PLR2004 - HTTP OK
    return resp.json()["served"]


def _first_kept(client: httpx.Client, started: float) -> float:
    """Seconds from ``started`` to the first read the compiled adapter answered."""
    before = _served(client)
    deadline = time.monotonic() + _KEPT_WITHIN_S
    while time.monotonic() < deadline:
        resp = client.post("/data/graphql", json=_READ)
        assert resp.status_code == 200, resp.text  # noqa: PLR2004 - HTTP OK
        assert not resp.json().get("errors"), resp.text
        if _served(client) > before:
            return time.monotonic() - started
        time.sleep(0.05)
    raise AssertionError(f"no read was kept in {_KEPT_WITHIN_S}s: {client.get('/test/state').text}")


def _listed(plane: Any, org_id: str) -> list[tuple[str, str | None]]:
    """Each column of ``inquiries`` with the type recorded of it from its source."""
    engine = plane.engine()
    try:
        with engine.connect() as conn:
            rows = conn.execute(
                sa.text(
                    f"SELECT c.column_name, c.listed_type FROM org_{org_id}.table_columns c "
                    f"JOIN org_{org_id}.registered_tables t ON t.id = c.table_id "
                    "WHERE t.table_name = 'inquiries' ORDER BY c.column_name"
                )
            ).fetchall()
    finally:
        engine.dispose()
    return [(r[0], r[1]) for r in rows]


def test_a_first_start_builds_the_model_once() -> None:
    from tests.integration.isolated_server import IsolatedServer
    from tests.integration.worker_boot_harness import model_settled

    with tempfile.TemporaryDirectory() as store_dir:
        server = IsolatedServer(
            "first_start_builds_once",
            engine="duckdb",
            config=_CONFIG,
            control_plane="own",
            materialize_store_url=f"duckdb:///{Path(store_dir) / 'materialize.duckdb'}",
            app="tests.build_count_main:app",
            health="/ready",
        )
        started = time.monotonic()
        server.start()
        try:
            ready_s = time.monotonic() - started
            with httpx.Client(base_url=server.base_url, timeout=60.0) as client:
                kept_s = _first_kept(client, started)
                model_settled(server.base_url)
                assert server.plane is not None
                listed = _listed(server.plane, server.org_id)
                builds = client.get("/test/builds").json()
                # Asked again once settled: a kept read answered after the check recorded the types.
                again = _first_kept(client, time.monotonic())
        finally:
            server.stop_process()

    built = [b for b in builds if b["outcome"] == "built"]
    # The measured times, in the run's warnings summary whether the test passes or fails.
    warnings.warn(
        f"first start: ready {ready_s:.2f}s, first kept read {kept_s:.2f}s, kept read once "
        f"settled {again:.2f}s, builds {[(b['cause'], round(b['took_s'], 2)) for b in built]}",
        stacklevel=1,
    )
    # The check ran and recorded every column's type: the change the second build was made for.
    assert listed and all(listed_type is not None for _, listed_type in listed), listed
    assert [b["cause"] for b in built] == ["boot"], builds
