# Copyright (c) 2026 Kenneth Stott
# Canary: 7597ff15-2c91-4f29-a61c-7ddc3be110ea
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2006: the sandbox tier's processes together never hold more control-plane connections than
the tier's budget, so a template's startup is not refused with ``too many clients already``, and
a process that fails at startup is started again only after a wait that grows."""

# Requirements: REQ-2006

from __future__ import annotations

import os
import sys
import threading
import time

import pytest
from sqlalchemy import create_engine
from sqlalchemy.exc import TimeoutError as PoolTimeout
from sqlalchemy.pool import QueuePool

from provisa.core.config_loader import load_control_plane
from provisa.core.database import create_engine_from_url
from provisa.core.sync_pool import KeptQueuePool
from provisa.core.sandbox_pg_budget import (
    CHILD_POOL_IDLE_S,
    plane_idle_s,
    BUDGET_ENV,
    CHILD_POOL_ENV,
    CHILD_POOL_FLOOR,
    CHILD_POOL_STEADY,
    CHILD_POOL_USERS,
    CHILD_POOLS,
    CHILD_SESSIONS,
    child_connections,
    child_overflow,
    child_pool,
    idle_child_connections,
    least_budget,
)
from provisa.sandbox_supervisor import (
    MAX_RESTARTS,
    RESTART_BACKOFF_MAX_S,
    Supervisor,
    SupervisorError,
    restart_delay,
)

pytestmark = pytest.mark.unit

_CONFIG = """
control_plane:
  tenant_url: postgresql+psycopg://u:p@cp.invalid:5432/provisa
  platform_url: postgresql+psycopg://u:p@cp.invalid:5432/provisa
  pool_min: 2
  pool_max: 10
"""


def _capacity(pool: QueuePool) -> int:
    """The most connections ``pool`` opens at once."""
    return pool.size() + max(pool._max_overflow, 0)


@pytest.mark.parametrize(
    ("budget", "children"),
    [(1440, 40), (1500, 40), (1200, 31), (36, 1), (300, 7), (2000, 40), (37 * 40 - 1, 40)],
)
def test_the_children_together_hold_no_more_than_the_tiers_budget(budget, children):
    pool = child_pool(budget, children)
    assert pool >= CHILD_POOL_FLOOR
    assert children * child_connections(pool) <= budget
    # The share is used: one more connection per pool would pass the budget.
    assert children * child_connections(pool + 1) > budget


def test_the_floor_is_every_user_of_a_childs_pool_at_once():
    """An open (its connection and one under it), the process's background loops, the tier's
    housekeeping and a request served meanwhile (and one under it)."""
    assert CHILD_POOL_USERS == {"open": 2, "loops": 5, "housekeep": 1, "requests": 2}
    assert CHILD_POOL_FLOOR == 10
    assert least_budget(40) == 40 * (CHILD_SESSIONS + CHILD_POOLS * CHILD_POOL_FLOOR) == 1440


def test_a_budget_below_the_floor_refuses_the_tier_by_name():
    least = least_budget(40)
    with pytest.raises(ValueError, match=f"set it to {least} or more"):
        child_pool(least - 1, 40)
    assert child_pool(least, 40) == CHILD_POOL_FLOOR


def test_the_budget_that_gave_cloud_children_a_pool_of_two_is_refused():
    """480 over 40 processes gave each handle 2 connections: a retail open waited on one the
    graph-session sweep held and answered 500 (QueuePool limit of size 2 overflow 0)."""
    with pytest.raises(ValueError, match=r"a pool of 2; each needs at least 36") as refused:
        child_pool(480, 40)
    assert "open 2, loops 5, housekeep 1, requests 2" in str(refused.value)


def test_the_supervisor_refuses_a_budget_its_children_would_exceed(tmp_path):
    async def _probe(_port: int) -> bool:
        return True

    def _made(budget: int) -> Supervisor:
        return Supervisor(
            lambda _org, _port: ["true"],
            range(9500, 9540),
            _probe,
            admit=lambda _org: None,
            max_children=40,
            telemetry_root=tmp_path / "telemetry",
            pg_connections=budget,
            starts_at_once=40,
            env={},
        )

    with pytest.raises(ValueError, match=BUDGET_ENV):
        _made(least_budget(40) - 1)
    with pytest.raises(ValueError, match=BUDGET_ENV):
        _made(480)
    assert _made(least_budget(40)).pg_pool == CHILD_POOL_FLOOR


def test_the_budget_counts_each_handles_steady_connections_and_its_overflow():
    """REQ-2006: a child's handle keeps a steady few and overflows to its share; the budget counts
    the most it can hold, steady and overflow together, while an idle child holds the steady few."""
    pool = child_pool(1440, 40)
    assert (CHILD_POOL_STEADY, child_overflow(pool)) == (2, 8)
    assert (
        child_connections(pool)
        == (CHILD_POOLS * (CHILD_POOL_STEADY + child_overflow(pool)) + CHILD_SESSIONS)
        == 36
    )
    assert 40 * child_connections(pool) <= 1440
    assert idle_child_connections() == CHILD_POOLS * CHILD_POOL_STEADY + CHILD_SESSIONS == 12


def test_a_childs_control_plane_pools_keep_a_steady_few_and_overflow_to_its_share(
    tmp_path, monkeypatch
):
    config = tmp_path / "config.yaml"
    config.write_text(_CONFIG)
    monkeypatch.setenv("PROVISA_SANDBOX_TIER", "true")
    monkeypatch.setenv("PROVISA_SANDBOX_ORG", "sbxtplweblogs")
    monkeypatch.setenv(CHILD_POOL_ENV, str(CHILD_POOL_FLOOR))
    cp = load_control_plane(str(config))
    assert (cp.pool_min, cp.pool_max, cp.max_overflow) == (
        CHILD_POOL_STEADY,
        CHILD_POOL_FLOOR,
        child_overflow(CHILD_POOL_FLOOR),
    )
    # The planes' engines are built from these (startup_seed._plane_engine). REQ-1895: the pool
    # opens up to the share and keeps the steady few, closing the rest when returned.
    engine = create_engine_from_url(
        cp.resolved_tenant_url(),
        pool_size=cp.pool_min,
        max_overflow=cp.max_overflow,
        idle_s=plane_idle_s(),
    )
    try:
        assert isinstance(engine.pool, KeptQueuePool)
        assert (engine.pool._least, engine.pool._idle_s) == (CHILD_POOL_STEADY, CHILD_POOL_IDLE_S)
        assert _capacity(engine.pool) == CHILD_POOL_FLOOR
    finally:
        engine.dispose()


def test_an_idle_childs_handle_holds_only_its_steady_connections(tmp_path, monkeypatch):
    """Every user of a child's handle at once opens its whole share; once they are done, the
    handle keeps the steady few and closes the overflow."""
    config = tmp_path / "config.yaml"
    config.write_text(_CONFIG)
    monkeypatch.setenv("PROVISA_SANDBOX_ORG", "sbxtplweblogs")
    monkeypatch.setenv(CHILD_POOL_ENV, str(CHILD_POOL_FLOOR))
    cp = load_control_plane(str(config))
    # Built as startup_seed._plane_engine builds a plane's engine.
    engine = create_engine_from_url(
        f"sqlite:///{tmp_path / 'cp.db'}",
        pool_size=cp.pool_min,
        max_overflow=cp.max_overflow,
        idle_s=plane_idle_s(),
    )
    engine.pool._timeout = 0.5
    try:
        held = [engine.connect() for _ in range(CHILD_POOL_FLOOR)]
        assert engine.pool.checkedout() == CHILD_POOL_FLOOR
        with pytest.raises(PoolTimeout):
            engine.connect()  # the share is the most it opens
        for conn in held:
            conn.close()
        assert engine.pool.checkedout() == 0
        assert engine.pool.checkedin() == CHILD_POOL_STEADY
    finally:
        engine.dispose()


def test_a_child_given_a_pool_below_the_floor_is_refused(tmp_path, monkeypatch):
    config = tmp_path / "config.yaml"
    config.write_text(_CONFIG)
    monkeypatch.setenv("PROVISA_SANDBOX_ORG", "sbxtplweblogs")
    monkeypatch.setenv(CHILD_POOL_ENV, "2")
    with pytest.raises(ValueError, match=f"{CHILD_POOL_ENV}=2 is below the {CHILD_POOL_FLOOR}"):
        load_control_plane(str(config))


def _hold_at_once(pool_size: int, users: dict[str, int], tmp_path) -> dict[str, BaseException]:
    """Each user, on a thread of its own, checks out its count of connections one under the other
    from one engine opening at most ``pool_size``, its steady few and overflow as a child's handle is
    built, and holds them until every user holds its own. What each user that could not get its
    connections raised."""
    engine = create_engine(
        f"sqlite:///{tmp_path / 'cp.db'}",
        poolclass=QueuePool,
        pool_size=CHILD_POOL_STEADY,
        max_overflow=child_overflow(pool_size),
        pool_timeout=0.5,
    )
    holding = threading.Barrier(len(users), timeout=5)
    failed: dict[str, BaseException] = {}

    def _use(name: str, count: int) -> None:
        held = []
        try:
            for _ in range(count):
                held.append(engine.connect())
            holding.wait()
        except (PoolTimeout, threading.BrokenBarrierError) as exc:
            failed[name] = exc
            holding.abort()
        finally:
            for conn in held:
                conn.close()

    threads = [threading.Thread(target=_use, args=item) for item in users.items()]
    try:
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(10)
    finally:
        engine.dispose()
    return failed


def test_an_open_and_a_sweep_at_once_both_get_connections_at_the_floor(tmp_path):
    """REQ-2006: a child's pool at the floor serves its open (its connection and one under it),
    every background loop (the graph-session sweep among them), the housekeeping pass and a
    request, all holding at the same moment."""
    assert _hold_at_once(CHILD_POOL_FLOOR, CHILD_POOL_USERS, tmp_path) == {}


def test_a_pool_of_two_leaves_the_open_waiting_on_the_sweeps_connection(tmp_path):
    """The cloud failure, at the share 480 over 40 gave: the sweep holds one, the open holds the
    other, and the open's second times out."""
    failed = _hold_at_once(2, {"open": 2, "graph-session sweep": 1}, tmp_path)
    assert failed  # one of them gave up waiting
    assert any(isinstance(exc, PoolTimeout) for exc in failed.values())


def test_any_other_process_keeps_the_configs_pools(tmp_path, monkeypatch):
    config = tmp_path / "config.yaml"
    config.write_text(_CONFIG)
    monkeypatch.delenv("PROVISA_SANDBOX_ORG", raising=False)
    monkeypatch.delenv(CHILD_POOL_ENV, raising=False)
    cp = load_control_plane(str(config))
    assert (cp.pool_min, cp.pool_max) == (2, 10)


def test_a_child_started_without_its_share_is_refused(tmp_path, monkeypatch):
    config = tmp_path / "config.yaml"
    config.write_text(_CONFIG)
    monkeypatch.setenv("PROVISA_SANDBOX_ORG", "sbxtplweblogs")
    monkeypatch.delenv(CHILD_POOL_ENV, raising=False)
    with pytest.raises(RuntimeError, match=CHILD_POOL_ENV):
        load_control_plane(str(config))


def test_a_childs_engine_attach_of_the_control_plane_is_capped_to_its_share(monkeypatch):
    """The engine's live attach (``provisa_admin``) is the child's third pool: DuckDB's postgres
    extension keeps up to 18 connections unless configured. Its cap and idle timeout are set on
    the attaching cursor, before the ATTACH that builds the pool."""
    from provisa.federation.duckdb_runtime import DuckDBFederationRuntime

    statements: list[str] = []
    runtime = DuckDBFederationRuntime.__new__(DuckDBFederationRuntime)
    monkeypatch.setattr(runtime, "_on_instance", statements.append, raising=False)
    monkeypatch.setattr(runtime, "_ensure_postgres_loaded", lambda: None, raising=False)

    class _Cursor:
        def execute(self, sql, *_args):
            statements.append(sql)
            return self

        def fetchall(self):
            return []

    import provisa.federation.duckdb_runtime as duckdb_runtime

    monkeypatch.setattr(duckdb_runtime, "open_cursor", lambda _con: _Cursor())
    monkeypatch.setattr(duckdb_runtime, "close_cursor", lambda _cur: None)
    runtime._con = None
    runtime.attach_control_plane(
        "host=cp.invalid dbname=provisa", max_connections=2, idle_timeout_millis=1000
    )
    assert statements[1:4] == [
        "SET SESSION pg_pool_max_connections = 2",
        "SET SESSION pg_pool_acquire_mode = 'wait'",
        "SET SESSION pg_pool_idle_timeout_millis = 1000",
    ]
    assert statements[4].startswith("ATTACH ")
    statements.clear()
    runtime.attach_control_plane("host=cp.invalid dbname=provisa")
    assert not any("pg_pool" in s for s in statements)


def test_the_restart_wait_doubles_and_is_capped():
    assert restart_delay(0, 2.0) == 0.0
    assert [restart_delay(n, 2.0) for n in range(1, 5)] == [2.0, 4.0, 8.0, 16.0]
    assert restart_delay(20, 2.0) == RESTART_BACKOFF_MAX_S


_EXITING = "import sys; sys.exit(3)"


async def test_a_process_failing_at_startup_is_started_again_only_after_a_growing_wait(tmp_path):
    """A child refused by the control plane at startup exits with 3 (Application startup failed):
    it is not started again at once, adding to the shortage, but after a wait that doubles."""
    script = tmp_path / "child.py"
    script.write_text(_EXITING)
    started: list[float] = []
    base = 0.2

    def _command(_org: str, _port: int) -> list[str]:
        started.append(time.monotonic())
        return [sys.executable, str(script)]

    async def _probe(_port: int) -> bool:
        return False

    supervisor = Supervisor(
        _command,
        range(9600, 9602),
        _probe,
        admit=lambda _org: None,
        max_children=2,
        telemetry_root=tmp_path / "telemetry",
        pg_connections=least_budget(2),
        starts_at_once=2,
        ready_timeout_s=60.0,
        restart_backoff_s=base,
        env=dict(os.environ),
    )
    with pytest.raises(SupervisorError) as refused:
        await supervisor.ensure("sbx0123456789ab")
    assert refused.value.code == "sandbox.process_failed"
    assert len(started) == MAX_RESTARTS
    gaps = [later - earlier for earlier, later in zip(started, started[1:])]
    for failures, gap in enumerate(gaps, start=1):
        assert gap >= restart_delay(failures, base), (failures, gaps)
