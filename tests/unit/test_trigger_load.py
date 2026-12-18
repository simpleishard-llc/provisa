# Copyright (c) 2026 Kenneth Stott
# Canary: 4e8b1f2a-9c63-4d07-b5a2-6f1e3c8d9a40
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Every trigger run is measured, kept and sent as telemetry; the load view ranks them
(REQ-2054, amended 2026-12-16, TRIGGER LOAD)."""

# Requirements: REQ-2054

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from apscheduler.executors.base import MaxInstancesReachedError

from provisa.scheduler import executor, trigger_load, trigger_runs
from provisa.scheduler.trigger_load import RunRecord

_DUE = datetime(2026, 12, 16, 2, 0, tzinfo=UTC)


def _sql_trigger(trigger_id: str = "nightly") -> dict:
    return {"id": trigger_id, "kind": "sql", "sql": "DELETE FROM t", "role": "ops", "args": {}}


def _run(trigger_id: str, start_s: float, duration_ms: float, **kw) -> dict:
    """A kept run, as the load view reads its row."""
    started = _DUE + timedelta(seconds=start_s)
    due = kw.pop("due", started)
    row = {
        "trigger_id": trigger_id,
        "owner_kind": kw.pop("owner_kind", "hand"),
        "owner_id": kw.pop("owner_id", None),
        "fired_by": None,
        "due_at": due,
        "started_at": started,
        "wait_ms": (started - due).total_seconds() * 1000.0,
        "duration_ms": duration_ms,
        "cpu_ms": kw.pop("cpu_ms", duration_ms / 2),
        "rows": kw.pop("rows", None),
        "engine_ms": kw.pop("engine_ms", None),
        "outcome": kw.pop("outcome", "succeeded"),
        "error": None,
    }
    assert not kw
    return row


# -- the recording ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_sql_run_is_kept_with_its_wait_duration_cpu_rows_engine_time_and_owner(
    monkeypatch,
):
    monkeypatch.setattr("provisa.api.app.state", SimpleNamespace())
    kept = AsyncMock()
    with (
        patch("provisa.scheduler.jobs._execute_sql", AsyncMock(return_value=(3, 12.5))),
        patch.object(trigger_runs, "record", AsyncMock()),
        patch.object(trigger_load, "keep", kept),
    ):
        due = datetime.now(UTC) - timedelta(seconds=2)
        outcome = await trigger_runs.run_trigger(
            _sql_trigger(), "acme", given={}, fired_by=None, due_at=due
        )
    assert outcome == "succeeded"
    run: RunRecord = kept.await_args.args[1]
    assert (run.trigger_id, run.owner_kind, run.owner_id, run.outcome) == (
        "nightly",
        "hand",
        None,
        "succeeded",
    )
    assert (run.rows, run.engine_ms, run.due_at, run.error) == (3, 12.5, due, None)
    assert run.wait_ms >= 2000.0
    assert run.duration_ms >= 0.0 and run.cpu_ms >= 0.0


@pytest.mark.asyncio
async def test_a_failed_run_is_kept_with_its_cause_and_no_rows(monkeypatch):
    monkeypatch.setattr("provisa.api.app.state", SimpleNamespace())
    kept = AsyncMock()
    with (
        patch("provisa.scheduler.jobs._execute_sql", AsyncMock(side_effect=RuntimeError("down"))),
        patch.object(trigger_runs, "record", AsyncMock()),
        patch.object(trigger_load, "keep", kept),
    ):
        outcome = await trigger_runs.run_trigger(
            _sql_trigger(), "acme", given={}, fired_by="change:pg.s.t", due_at=_DUE
        )
    run: RunRecord = kept.await_args.args[1]
    assert outcome == run.outcome == "failed"
    assert (run.error, run.rows, run.engine_ms, run.fired_by) == (
        "down",
        None,
        None,
        "change:pg.s.t",
    )


def test_a_run_is_sent_as_one_root_span_and_the_trigger_metrics(monkeypatch):
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(trigger_load, "_tracer", provider.get_tracer("test"))
    instruments = {
        n: MagicMock() for n in ("_runs", "_duration", "_cpu", "_wait", "_engine", "_rows")
    }
    for name, mock in instruments.items():
        monkeypatch.setattr(trigger_load, name, mock)

    run = RunRecord(
        trigger_id="nightly",
        owner_kind="hand",
        owner_id=None,
        fired_by=None,
        due_at=_DUE,
        started_at=_DUE + timedelta(milliseconds=1500),
        duration_ms=250.0,
        cpu_ms=40.0,
        rows=7,
        engine_ms=180.0,
        outcome="succeeded",
        error=None,
    )
    trigger_load.emit(run)

    (span,) = exporter.get_finished_spans()
    assert span.name == trigger_load.RUN_SPAN and span.parent is None
    assert span.attributes["provisa.trigger.id"] == "nightly"
    assert span.attributes["provisa.trigger.owner_kind"] == "hand"
    assert span.attributes["provisa.trigger.outcome"] == "succeeded"
    assert span.attributes["provisa.trigger.wait_ms"] == 1500.0
    assert span.attributes["provisa.trigger.cpu_ms"] == 40.0
    assert span.attributes["provisa.trigger.rows"] == 7
    assert span.attributes["provisa.trigger.engine_ms"] == 180.0
    assert (span.end_time - span.start_time) == 250_000_000
    tags = run.attributes()
    instruments["_runs"].add.assert_called_once_with(1, tags)
    instruments["_duration"].record.assert_called_once_with(250.0, tags)
    instruments["_cpu"].record.assert_called_once_with(40.0, tags)
    instruments["_wait"].record.assert_called_once_with(1500.0, tags)
    instruments["_engine"].record.assert_called_once_with(180.0, tags)
    instruments["_rows"].record.assert_called_once_with(7, tags)


def test_a_trigger_firing_while_its_last_run_goes_is_skipped_and_recorded():
    """REQ-2054: a trigger never runs on top of itself; the refused firing is kept as skipped."""
    ex = executor.BackgroundJobExecutor(None)
    ex._lock = MagicMock()
    ex._instances["nightly:org_acme"] = 1
    job = SimpleNamespace(
        id="nightly:org_acme",
        name="trigger:nightly",
        max_instances=1,
        args=[_sql_trigger(), "acme"],
    )
    skipped = AsyncMock()

    def _run_now(coro, name):  # noqa: ARG001 - spawn_background's signature
        asyncio.run(coro)

    with (
        patch.object(executor, "spawn_background", _run_now),
        patch.object(trigger_runs, "record_skipped", skipped),
        pytest.raises(MaxInstancesReachedError),
    ):
        ex.submit_job(job, [_DUE])
    skipped.assert_awaited_once_with(_sql_trigger(), "acme", due_at=_DUE)


def test_another_jobs_refused_firing_is_no_trigger_skip():
    ex = executor.BackgroundJobExecutor(None)
    ex._lock = MagicMock()
    ex._instances["entities:text_scan:org_acme"] = 1
    job = SimpleNamespace(
        id="entities:text_scan:org_acme", name="entities:text_scan", max_instances=1
    )
    spawned = MagicMock()
    with (
        patch.object(executor, "spawn_background", spawned),
        pytest.raises(MaxInstancesReachedError),
    ):
        ex.submit_job(job, [_DUE])
    spawned.assert_not_called()


@pytest.mark.asyncio
async def test_a_skipped_firing_is_kept_with_no_duration(monkeypatch):
    monkeypatch.setattr("provisa.api.app.state", SimpleNamespace())
    kept = AsyncMock()
    with patch.object(trigger_load, "keep", kept):
        await trigger_runs.record_skipped(_sql_trigger(), "acme", due_at=_DUE)
    run: RunRecord = kept.await_args.args[1]
    assert (run.outcome, run.duration_ms, run.cpu_ms, run.due_at) == ("skipped", 0.0, 0.0, _DUE)


def test_a_scheduled_run_asks_when_its_firing_was_due():
    with pytest.raises(RuntimeError, match="outside a job"):
        executor.due_at()
    token = executor._due_at.set(_DUE)
    try:
        assert executor.due_at() == _DUE
    finally:
        executor._due_at.reset(token)


# -- the load view ---------------------------------------------------------------------------


def test_triggers_are_ranked_by_total_time_or_by_cpu():
    runs = [
        _run("a", 0, 100.0, cpu_ms=90.0),
        _run("a", 60, 100.0, cpu_ms=90.0),
        _run("b", 0, 500.0, cpu_ms=10.0),
        _run("b", 30, 0.0, outcome="skipped", cpu_ms=0.0),
    ]
    by_time = trigger_load._ranked(runs, lambda r: r["trigger_id"], 10, "time")
    assert [(t["key"], t["runs"], t["skipped"], t["total_ms"]) for t in by_time] == [
        ("b", 1, 1, 500.0),
        ("a", 2, 0, 200.0),
    ]
    by_cpu = trigger_load._ranked(runs, lambda r: r["trigger_id"], 10, "cpu")
    assert [(t["key"], t["cpu_ms"]) for t in by_cpu] == [("a", 180.0), ("b", 10.0)]


def test_owners_total_their_triggers_runs():
    runs = [
        _run("a", 0, 100.0),
        _run("b", 0, 50.0),
        _run("r", 0, 400.0, owner_kind="mv", owner_id="mv1"),
    ]
    owners = trigger_load._ranked(runs, lambda r: (r["owner_kind"], r["owner_id"]), 10, "time")
    assert [(t["key"], t["total_ms"], t["runs"]) for t in owners] == [
        (("mv", "mv1"), 400.0, 1),
        (("hand", None), 150.0, 2),
    ]


def test_a_run_that_starts_while_its_trigger_still_runs_overlapped():
    runs = [
        _run("a", 0, 5000.0),
        _run("a", 2, 100.0),  # inside the first
        _run("a", 10, 100.0),  # after both
        _run("b", 1, 100.0),  # another trigger: never an overlap of a's
    ]
    assert [(r["trigger_id"], r["started_at"]) for r in trigger_load._overlapping(runs)] == [
        ("a", _DUE + timedelta(seconds=2))
    ]


class _Rows:
    def __init__(self, rows: list[dict]) -> None:
        self._rows = [SimpleNamespace(_mapping=r, **r) for r in rows]

    def fetchall(self):
        return self._rows


class _State:
    """A state store that answers the load view's one read with ``rows``."""

    def __init__(self, rows: list[dict]) -> None:
        conn = SimpleNamespace(execute_core=AsyncMock(return_value=_Rows(rows)))
        acquire = MagicMock()
        acquire.return_value.__aenter__ = AsyncMock(return_value=conn)
        acquire.return_value.__aexit__ = AsyncMock(return_value=False)
        self.tenant_db = SimpleNamespace(acquire=acquire)


@pytest.mark.asyncio
async def test_the_load_view_lists_the_runs_that_waited_were_skipped_or_overlapped():
    rows = [
        _run("a", 0, 5000.0),
        _run("a", 1, 10.0),
        _run("a", 3, 0.0, outcome="skipped", cpu_ms=0.0),
        _run("b", 20, 10.0, due=_DUE + timedelta(seconds=17)),
        _run("hidden", 0, 9000.0),
    ]
    view = await trigger_load.load_view(
        _State(rows), _DUE + timedelta(minutes=5), 1, "time", shown={"a", "b"}
    )
    assert [t["key"] for t in view["top_triggers"]] == ["a", "b"]
    assert [r["started_at"] for r in view["overlapped"]] == [_DUE + timedelta(seconds=1)]
    assert [r["trigger_id"] for r in view["skipped"]] == ["a"]
    assert [(r["trigger_id"], r["wait_ms"]) for r in view["waited"]] == [("b", 3000.0)]
    assert view["since"] == _DUE + timedelta(minutes=5) - timedelta(hours=1)


@pytest.mark.asyncio
@pytest.mark.parametrize(("hours", "rank_by"), [(2, "time"), (24, "rows")])
async def test_the_load_view_refuses_a_window_or_ranking_it_does_not_offer(hours, rank_by):
    with pytest.raises(ValueError):
        await trigger_load.load_view(_State([]), _DUE, hours, rank_by, shown=set())
