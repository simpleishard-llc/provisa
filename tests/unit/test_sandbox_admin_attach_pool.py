# Copyright (c) 2026 Kenneth Stott
# Canary: 87ece3ab-da05-43ff-8124-937ffa33728d
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2006: a sandbox child's live attach of the control plane (the ``provisa_admin`` catalog,
DuckDB's postgres extension pool) holds no more connections on the control-plane server than its
work uses. Measured on a real server, by counting the attach's backends: a burst of reads opens at
most the child's share (the steady connections and the overflow), and once the reads are done the
attach lets them go, as the child's other handles close their overflow when it is returned.
Before this, a burst left the whole share open, idle, for 60-90 s."""

# Requirements: REQ-2006

from __future__ import annotations

from tests.bound_statements import duck
import asyncio
import threading
import time
from types import SimpleNamespace

import pytest
from sqlalchemy.engine import make_url

duckdb = pytest.importorskip("duckdb")
psycopg = pytest.importorskip("psycopg")

import provisa.api.app  # noqa: E402,F401 -- the API layer the runtime's reads ask about orgs

from provisa.core.sandbox_pg_budget import (  # noqa: E402
    CHILD_ATTACH_IDLE_MS,
    CHILD_POOL_ENV,
    CHILD_POOL_FLOOR,
    CHILD_POOL_STEADY,
    child_overflow,
)
from provisa.federation.duckdb_runtime import DuckDBFederationRuntime  # noqa: E402
from provisa.federation.native_backend import NativeEngineBackend, libpq_dsn  # noqa: E402

pytestmark = pytest.mark.unit

_APP = "sandbox_admin_attach"
_READ = 'SELECT count(*) FROM "provisa_admin"."org_default"."registered_tables"'
_POOL = "SELECT * FROM postgres_configure_pool(catalog_name := 'provisa_admin')"
_SETTINGS = (
    "SELECT current_setting('pg_pool_max_connections'), "
    "current_setting('pg_pool_idle_timeout_millis')"
)
#: The child's share of each pooled handle, sized as its other handles are.
_SHARE = CHILD_POOL_STEADY + child_overflow(CHILD_POOL_FLOOR)


def _backends(pg, database: str) -> int:
    """The attach's connections on ``database``, told apart by their application name."""
    with psycopg.connect(pg.dsn("postgres"), autocommit=True) as conn:
        row = conn.execute(
            "SELECT count(*) FROM pg_stat_activity WHERE datname = %s AND application_name = %s",
            [database, _APP],
        ).fetchone()
    assert row is not None
    return int(row[0])


def _on_cursor(rt: DuckDBFederationRuntime, sql: str) -> tuple[list[str], list[tuple]]:
    cur = rt._con.cursor()
    try:
        res = cur.execute(sql)
        return [d[0] for d in res.description], res.fetchall()
    finally:
        cur.close()


def _pool(rt: DuckDBFederationRuntime) -> dict:
    names, rows = _on_cursor(rt, _POOL)
    return dict(zip(names, rows[0]))


def _burst(rt: DuckDBFederationRuntime, pg, database: str, readers: int) -> int:
    """``readers`` reads at once, five rounds; the most connections seen open meanwhile."""
    barrier = threading.Barrier(readers)
    errors: list[BaseException] = []
    peak = 0

    def read() -> None:
        loop = asyncio.new_event_loop()
        try:
            for _ in range(5):
                barrier.wait(timeout=30)
                loop.run_until_complete(rt.run(duck(_READ)))
        except BaseException as exc:  # reported by the assertion below
            errors.append(exc)
        finally:
            loop.close()

    threads = [threading.Thread(target=read, daemon=True) for _ in range(readers)]
    for t in threads:
        t.start()
    while any(t.is_alive() for t in threads):
        peak = max(peak, _backends(pg, database))
        time.sleep(0.05)
    for t in threads:
        t.join(timeout=60)
    assert errors == []
    return max(peak, _backends(pg, database))


def _held_after(pg, database: str, within_s: float) -> int:
    """The attach's connections once none is left, or at ``within_s``, whichever is first."""
    deadline = time.monotonic() + within_s
    held = _backends(pg, database)
    while held and time.monotonic() < deadline:
        time.sleep(0.25)
        held = _backends(pg, database)
    return held


def test_a_burst_opens_at_most_the_share_and_the_attach_lets_it_go(
    control_plane, embedded_postgres
):
    rt = DuckDBFederationRuntime()
    try:
        dsn = f"{libpq_dsn(control_plane.org().engine.url)} application_name={_APP}"
        rt.attach_control_plane(
            dsn, max_connections=_SHARE, idle_timeout_millis=CHILD_ATTACH_IDLE_MS
        )
        pool = _pool(rt)
        assert (pool["max_connections"], pool["acquire_mode"], pool["idle_timeout_millis"]) == (
            _SHARE,
            "wait",
            CHILD_ATTACH_IDLE_MS,
        )
        # More readers than the share: the extra ones wait for a connection rather than open one.
        peak = _burst(rt, embedded_postgres, control_plane.name, readers=_SHARE + 4)
        assert 1 < peak <= _SHARE
        # The reaper sweeps once a second: what the burst opened is closed within a few.
        held = _held_after(embedded_postgres, control_plane.name, within_s=5.0)
        assert held == 0, f"the attach still holds {held} idle connections after its reads"
        assert _pool(rt)["total_connections"] == 0
        # It reads again after letting them go.
        assert len(asyncio.run(rt.run(duck(_READ))).rows) == 1
    finally:
        rt.close()


def test_the_pool_settings_are_the_attachs_alone(control_plane):
    """The settings are made on the attaching cursor: the instance's other cursors, and so the
    next postgres attach, keep the extension's own."""
    rt = DuckDBFederationRuntime()
    try:
        rt._ensure_postgres_loaded()
        _, before = _on_cursor(rt, _SETTINGS)
        rt.attach_control_plane(
            libpq_dsn(control_plane.org().engine.url),
            max_connections=_SHARE,
            idle_timeout_millis=CHILD_ATTACH_IDLE_MS,
        )
        _, after = _on_cursor(rt, _SETTINGS)
        assert after == before
        assert _pool(rt)["max_connections"] == _SHARE
    finally:
        rt.close()


def test_half_a_pool_is_refused(control_plane):
    rt = DuckDBFederationRuntime()
    try:
        with pytest.raises(ValueError, match="idle_timeout_millis"):
            rt.attach_control_plane(
                libpq_dsn(control_plane.org().engine.url), max_connections=_SHARE
            )
    finally:
        rt.close()


class _Runtime:
    """The runtime a backend attaches the control plane on, recording the call."""

    def __init__(self) -> None:
        self.calls: list[tuple[int | None, int | None]] = []

    def attach_control_plane(self, _dsn, max_connections=None, idle_timeout_millis=None):
        self.calls.append((max_connections, idle_timeout_millis))


def _backend_attach() -> tuple[int | None, int | None]:
    backend = NativeEngineBackend.__new__(NativeEngineBackend)
    runtime = _Runtime()
    backend._runtime = runtime
    url = make_url("postgresql+psycopg://u:p@cp.invalid:5432/provisa")
    backend._attach_control_plane(SimpleNamespace(engine=SimpleNamespace(url=url)))
    assert len(runtime.calls) == 1
    return runtime.calls[0]


def test_a_childs_backend_attaches_its_share_and_lets_the_idle_go(monkeypatch):
    monkeypatch.setenv("PROVISA_SANDBOX_ORG", "sbxtplweblogs")
    monkeypatch.setenv(CHILD_POOL_ENV, str(CHILD_POOL_FLOOR))
    assert _backend_attach() == (_SHARE, CHILD_ATTACH_IDLE_MS)


def test_any_other_process_leaves_the_attach_pool_as_the_extension_builds_it(monkeypatch):
    monkeypatch.delenv("PROVISA_SANDBOX_ORG", raising=False)
    assert _backend_attach() == (None, None)
