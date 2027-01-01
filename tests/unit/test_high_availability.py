# Copyright (c) 2026 Kenneth Stott
# Canary: 9f3a1c2e-7d4b-4e8a-b5c6-2e0f8d3a4b7c
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Unit tests for REQ-703 — two-tier HA: retry backoff and Trino watcher."""

from __future__ import annotations

import sys
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from tests.bound_statements import authored


async def _run_in_thread(fn, *args):
    return fn(*args)


# ---------------------------------------------------------------------------
# Tier 1 — backoff helpers
# ---------------------------------------------------------------------------


def test_trino_backoff_bounded():
    from provisa.executor.trino import _backoff_secs

    for attempt in range(10):
        val = _backoff_secs(attempt, cap=30.0)
        assert 0.0 <= val <= 30.0


def test_trino_backoff_grows_with_attempt():
    from provisa.executor.trino import _backoff_secs

    samples_low = [_backoff_secs(0) for _ in range(200)]
    samples_high = [_backoff_secs(5) for _ in range(200)]
    assert sum(samples_high) > sum(samples_low)


def test_direct_backoff_bounded():
    from provisa.executor.direct import _backoff_secs

    for attempt in range(10):
        val = _backoff_secs(attempt, cap=30.0)
        assert 0.0 <= val <= 30.0


def test_retry_budget_env(monkeypatch):
    from provisa.executor.trino import _retry_budget

    monkeypatch.setenv("PROVISA_RETRY_BUDGET_SECS", "15")
    with pytest.MonkeyPatch.context() as patched:
        patched.setitem(sys.modules, "provisa.api.app", None)
        assert _retry_budget() == 15.0


def test_is_retryable_connection_error():
    from provisa.executor.trino import _is_retryable

    assert _is_retryable(ConnectionError("dropped"))


def test_is_retryable_coordinator_not_available():
    from provisa.executor.errors import FederationError
    from provisa.executor.trino import _is_retryable

    exc = FederationError(error_type=None, error_name="COORDINATOR_NOT_AVAILABLE", message="gone")
    assert _is_retryable(exc)


def test_is_retryable_memory_error_is_false():
    from provisa.executor.errors import FederationError
    from provisa.executor.trino import _is_retryable

    exc = FederationError(error_type=None, error_name="EXCEEDED_LOCAL_MEMORY_LIMIT", message="oom")
    assert not _is_retryable(exc)


def test_is_retryable_generic_exception_is_false():
    from provisa.executor.trino import _is_retryable

    assert not _is_retryable(ValueError("nope"))


# ---------------------------------------------------------------------------
# Tier 1 — writes are never retried
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_direct_write_not_retried():
    """INSERT should raise immediately on ConnectionError without retry."""
    from provisa.executor.direct import execute_direct

    pool = MagicMock()
    pool.execute = AsyncMock(side_effect=ConnectionError("db down"))

    with pytest.raises(ConnectionError):
        await execute_direct(pool, "src1", authored("INSERT INTO t VALUES (1)"))

    assert pool.execute.call_count == 1


@pytest.mark.asyncio
async def test_direct_read_retries_on_connection_error():
    """SELECT retries on transient ConnectionError and succeeds on third attempt."""
    from provisa.executor.direct import QueryResult, execute_direct

    calls = []

    async def flaky(*_):
        calls.append(1)
        if len(calls) < 3:
            raise ConnectionError("transient")
        return QueryResult(rows=[(1,)], column_names=["x"])

    pool = MagicMock()
    pool.execute = flaky

    with (
        patch("provisa.executor.direct._retry_budget", return_value=10.0),
        patch("provisa.executor.direct._backoff_secs", return_value=0.0),
    ):
        result = await execute_direct(pool, "src1", authored("SELECT 1"))

    assert result.rows == [(1,)]
    assert len(calls) == 3


@pytest.mark.asyncio
async def test_direct_retry_is_decided_from_the_tree_not_the_text():
    """REQ-913: a statement whose tree inserts is not retried even when its text reads, and one
    whose tree reads is retried even when its text inserts."""
    import dataclasses

    from provisa.executor.direct import execute_direct

    select, insert = authored("SELECT 1"), authored("INSERT INTO t VALUES (1)")
    pool = MagicMock()
    pool.execute = AsyncMock(side_effect=ConnectionError("db down"))
    with pytest.raises(ConnectionError):
        await execute_direct(pool, "src1", dataclasses.replace(insert, text=select.text))
    assert pool.execute.call_count == 1

    pool.execute = AsyncMock(side_effect=ConnectionError("db down"))
    with (
        patch("provisa.executor.direct._retry_budget", return_value=0.05),
        patch("provisa.executor.direct._backoff_secs", return_value=0.0),
        pytest.raises(ConnectionError),
    ):
        await execute_direct(pool, "src1", dataclasses.replace(select, text=insert.text))
    assert pool.execute.call_count > 1


# ---------------------------------------------------------------------------
# Tier 2 — watch_engine watcher
# ---------------------------------------------------------------------------


def _app_module(state_obj: MagicMock) -> MagicMock:
    """Return a fake provisa.api.app module with the given state."""
    mod = MagicMock()
    mod.state = state_obj
    return mod


@pytest.mark.asyncio
async def test_watch_engine_delegates_to_engine_watchdog():
    """The scheduled watch_engine job delegates to the bound engine's watchdog via the seam."""
    # What the job imports as it runs, so that none of it is first imported beside the stand-in
    from provisa.federation import engine_wake, k8s_provisioner  # noqa: F401
    from provisa.scheduler.jobs import watch_engine

    mock_state = MagicMock()
    mock_state.org_id = "default"  # the job runs as the deployment org (REQ-1266)
    mock_state.shared_federation_engine.watchdog = AsyncMock()

    with pytest.MonkeyPatch.context() as patched:
        patched.setitem(sys.modules, "provisa.api.app", _app_module(mock_state))
        await watch_engine()

    mock_state.shared_federation_engine.watchdog.assert_awaited_once()


@pytest.mark.asyncio
async def test_watchdog_no_op_when_healthy():
    """The Trino watchdog exits early without calling docker when Trino responds."""
    from provisa.federation import trino_lifecycle

    mock_state = MagicMock()
    mock_state.engine_conn = MagicMock()

    with (
        patch("asyncio.to_thread", side_effect=_run_in_thread),
        patch("provisa.federation.trino_lifecycle._ping", return_value=None),
        patch("asyncio.create_subprocess_exec") as mock_exec,
    ):
        await trino_lifecycle.watchdog(mock_state)

    assert mock_exec.call_count == 0


@pytest.mark.asyncio
async def test_watchdog_calls_docker_start_when_unresponsive():
    """The Trino watchdog starts the compose trino container publishing the engine's port when the
    ping fails -- whatever project it was brought up under."""
    from provisa.federation import trino_lifecycle

    mock_state = MagicMock()
    mock_state.engine_conn = MagicMock()
    mock_state.engine_conn_kwargs = {"host": "localhost", "port": 18080}

    calls, exec_ = _docker_cli({"itest-a-trino-1": 18080}, start_rc=0)

    ping_calls = []

    def ping_side_effect(conn):
        ping_calls.append(conn)
        if len(ping_calls) == 1:
            raise ConnectionError("down")

    with (
        patch("asyncio.to_thread", side_effect=_run_in_thread),
        patch("provisa.federation.trino_lifecycle._ping", side_effect=ping_side_effect),
        patch("asyncio.create_subprocess_exec", side_effect=exec_),
        patch("asyncio.sleep", new_callable=AsyncMock),
        patch("trino.dbapi.connect", return_value=MagicMock()),
    ):
        await trino_lifecycle.watchdog(mock_state)

    assert ("docker", "start", "itest-a-trino-1") in calls
    assert len(ping_calls) == 2  # the replacement connection was pinged


def _docker_cli(published: dict[str, int], *, start_rc: int):
    """A stand-in docker CLI: ``published`` is container name -> the host port it binds."""
    import json

    calls: list[tuple] = []

    def _proc(rc: int, out: str, err: str = ""):
        proc = AsyncMock()
        proc.returncode = rc
        proc.communicate = AsyncMock(return_value=(out.encode(), err.encode()))
        return proc

    async def exec_(*args, **_kwargs):
        calls.append(args)
        if args[1] == "ps":
            return _proc(0, "".join(f"id-{n}\n" for n in published))
        if args[1] == "inspect":
            return _proc(
                0,
                "".join(
                    f"/{n}\t" + json.dumps({"8080/tcp": [{"HostPort": str(published[n])}]}) + "\n"
                    for n in (a.removeprefix("id-") for a in args[4:])
                ),
            )
        assert args[1] == "start", args
        return _proc(start_rc, "", "" if start_rc == 0 else "container not found")

    return calls, exec_


@pytest.mark.asyncio
async def test_watchdog_skips_when_no_conn():
    """The Trino watchdog exits immediately when state.engine_conn is None."""
    from provisa.federation import trino_lifecycle

    mock_state = MagicMock()
    mock_state.engine_conn = None

    with patch("asyncio.create_subprocess_exec") as mock_exec:
        await trino_lifecycle.watchdog(mock_state)

    assert mock_exec.call_count == 0


@pytest.mark.asyncio
async def test_watchdog_logs_error_on_docker_failure(caplog):
    """The Trino watchdog returns without raising when docker start fails, and says so."""
    from provisa.federation import trino_lifecycle

    mock_state = MagicMock()
    mock_state.engine_conn = MagicMock()
    mock_state.engine_conn_kwargs = {"host": "localhost", "port": 18080}

    calls, exec_ = _docker_cli({"itest-a-trino-1": 18080}, start_rc=1)

    with (
        caplog.at_level("ERROR", logger="provisa.federation.trino_lifecycle"),
        patch("asyncio.to_thread", side_effect=_run_in_thread),
        patch("provisa.federation.trino_lifecycle._ping", side_effect=ConnectionError("down")),
        patch("asyncio.create_subprocess_exec", side_effect=exec_),
    ):
        await trino_lifecycle.watchdog(mock_state)

    # docker start was attempted on the container serving the engine's port
    assert ("docker", "start", "itest-a-trino-1") in calls
    assert any("container not found" in r.getMessage() for r in caplog.records)
