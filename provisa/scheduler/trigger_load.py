# Copyright (c) 2026 Kenneth Stott
# Canary: 7c2e9a41-5b3d-4f86-a0e1-3d9b8f6c2a17
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Trigger load: every run's measure, and the load view read from them (REQ-2054, amended
2026-12-16, TRIGGER LOAD).

Each trigger run (``trigger_runs.run_trigger``) and each firing skipped because the trigger's last
run was still going (``executor.BackgroundJobExecutor``) is one :class:`RunRecord`. It is kept as a
``trigger_run_log`` row in the region's state store, so the admin load view reads the same runs
from whichever worker answers it, and sent as a span and metrics through the telemetry pipeline
(:func:`emit`), whatever collector the deployment exports to.

The load view (:func:`load_view`) is read over a chosen window: the top triggers and the top owners
by total time and by CPU, and the runs that overlapped another run of the same trigger, were
skipped, or waited to start.
"""

# Requirements: REQ-2054

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from provisa.otel_compat import get_meter, get_tracer

#: How long run rows are kept: the widest window the load view offers. Each write prunes the
#: trigger's rows older than this.
RETENTION = timedelta(days=30)

#: The windows the load view is read over, in hours: an hour, a day, a week, the retention.
WINDOW_HOURS = (1, 24, 24 * 7, 24 * 30)

#: A run that started this long after it was due counts as one that waited.
WAITED_MS = 1000.0

#: Owner kinds (REQ-2054 TRIGGER OWNERS): made by hand, an MV's refresh, or a bot.
OWNER_HAND = "hand"
OWNER_MV = "mv"
OWNER_BOT = "bot"

SKIPPED = "skipped"

#: The span each run is sent as.
RUN_SPAN = "trigger.run"

_tracer = get_tracer(__name__)
_meter = get_meter(__name__)
_runs = _meter.create_counter(
    "provisa.trigger.runs", unit="1", description="Trigger runs, by trigger, owner and outcome"
)
_duration = _meter.create_histogram(
    "provisa.trigger.run.duration", unit="ms", description="How long a trigger run took"
)
_cpu = _meter.create_histogram(
    "provisa.trigger.run.cpu", unit="ms", description="CPU of the thread a trigger run ran on"
)
_wait = _meter.create_histogram(
    "provisa.trigger.run.wait", unit="ms", description="How long a trigger run waited to start"
)
_engine = _meter.create_histogram(
    "provisa.trigger.run.engine_time", unit="ms", description="Engine time of a trigger run"
)
_rows = _meter.create_histogram(
    "provisa.trigger.run.rows", unit="1", description="Rows a trigger run wrote or returned"
)


def owner_of(trigger: dict) -> tuple[str, str | None]:
    """The trigger's owner: its kind and the owning object's id. Every trigger is made by hand
    until owned triggers land (REQ-2054 TRIGGER OWNERS); a trigger row carries no owner yet."""
    return OWNER_HAND, None


@dataclass
class RunRecord:
    """One trigger run, or one skipped firing (``outcome`` ``skipped``, ``duration_ms`` 0)."""

    trigger_id: str
    owner_kind: str
    owner_id: str | None
    fired_by: str | None
    due_at: datetime
    started_at: datetime
    duration_ms: float
    cpu_ms: float
    rows: int | None
    engine_ms: float | None
    outcome: str
    error: str | None

    @property
    def wait_ms(self) -> float:
        return max((self.started_at - self.due_at).total_seconds() * 1000.0, 0.0)

    def attributes(self) -> dict[str, Any]:
        """The run's identity, as its span and metrics are tagged."""
        attrs: dict[str, Any] = {
            "provisa.trigger.id": self.trigger_id,
            "provisa.trigger.owner_kind": self.owner_kind,
            "provisa.trigger.outcome": self.outcome,
        }
        if self.owner_id is not None:
            attrs["provisa.trigger.owner_id"] = self.owner_id
        return attrs


def emit(run: RunRecord) -> None:
    """Send ``run`` through the telemetry pipeline: a root span spanning the run, tagged with its
    trigger, owner and outcome and carrying its measures, and the trigger metrics."""
    from provisa.otel_compat import detached_trace_context

    attrs = run.attributes()
    start_ns = int(run.started_at.timestamp() * 1e9)
    with detached_trace_context():
        span = _tracer.start_span(RUN_SPAN, attributes=attrs, start_time=start_ns)
        span.set_attribute("provisa.trigger.wait_ms", run.wait_ms)
        span.set_attribute("provisa.trigger.duration_ms", run.duration_ms)
        span.set_attribute("provisa.trigger.cpu_ms", run.cpu_ms)
        if run.fired_by is not None:
            span.set_attribute("provisa.trigger.fired_by", run.fired_by)
        if run.rows is not None:
            span.set_attribute("provisa.trigger.rows", run.rows)
        if run.engine_ms is not None:
            span.set_attribute("provisa.trigger.engine_ms", run.engine_ms)
        if run.error is not None:
            span.set_attribute("provisa.trigger.error", run.error)
        span.end(start_ns + int(run.duration_ms * 1e6))  # its end time, in ns
    _runs.add(1, attrs)
    _wait.record(run.wait_ms, attrs)
    if run.outcome == SKIPPED:
        return
    _duration.record(run.duration_ms, attrs)
    _cpu.record(run.cpu_ms, attrs)
    if run.engine_ms is not None:
        _engine.record(run.engine_ms, attrs)
    if run.rows is not None:
        _rows.record(run.rows, attrs)


async def log_run(state: Any, run: RunRecord) -> None:
    """Keep ``run`` as a ``trigger_run_log`` row, and prune its trigger's rows older than
    :data:`RETENTION`."""
    from sqlalchemy import delete, insert

    from provisa.core.schema_org import trigger_run_log as log_t

    async with state.tenant_db.acquire() as conn:
        await conn.execute_core(
            insert(log_t).values(
                id=uuid.uuid4(),
                trigger_id=run.trigger_id,
                owner_kind=run.owner_kind,
                owner_id=run.owner_id,
                fired_by=run.fired_by,
                due_at=run.due_at,
                started_at=run.started_at,
                wait_ms=run.wait_ms,
                duration_ms=run.duration_ms,
                cpu_ms=run.cpu_ms,
                rows=run.rows,
                engine_ms=run.engine_ms,
                outcome=run.outcome,
                error=run.error,
            )
        )
        await conn.execute_core(
            delete(log_t).where(
                log_t.c.trigger_id == run.trigger_id,
                log_t.c.started_at < run.started_at - RETENTION,
            )
        )


async def keep(state: Any, run: RunRecord) -> None:
    """Record ``run``: sent through the telemetry pipeline, and kept for the load view."""
    emit(run)
    await log_run(state, run)


#: What the top lists are ranked by: total run time, or total CPU.
RANK_BY = ("time", "cpu")


def _ranked(runs: list[dict], key: Any, limit: int, rank_by: str) -> list[dict]:
    """Total time and CPU, run and skip counts, per ``key`` of the runs; ranked by total time
    (then CPU), or by total CPU (then time)."""
    totals: dict[Any, dict] = {}
    for r in runs:
        k = key(r)
        t = totals.setdefault(
            k,
            {
                "key": k,
                "owner": (r["owner_kind"], r["owner_id"]),
                "runs": 0,
                "skipped": 0,
                "failed": 0,
                "total_ms": 0.0,
                "cpu_ms": 0.0,
                "engine_ms": 0.0,
                "rows": 0,
                "max_wait_ms": 0.0,
            },
        )
        if r["outcome"] == SKIPPED:
            t["skipped"] += 1
            continue
        t["runs"] += 1
        t["failed"] += r["outcome"] != "succeeded"
        t["total_ms"] += r["duration_ms"]
        t["cpu_ms"] += r["cpu_ms"]
        t["engine_ms"] += r["engine_ms"] or 0.0  # a run with no engine statement spent none
        t["rows"] += r["rows"] or 0  # a run that wrote no rows reports none
        t["max_wait_ms"] = max(t["max_wait_ms"], r["wait_ms"])
    first, second = ("total_ms", "cpu_ms") if rank_by == "time" else ("cpu_ms", "total_ms")
    return sorted(totals.values(), key=lambda t: (-t[first], -t[second], str(t["key"])))[:limit]


def _overlapping(runs: list[dict]) -> list[dict]:
    """The runs that started while another run of the same trigger was still going."""
    by_trigger: dict[str, list[dict]] = {}
    for r in runs:
        if r["outcome"] != SKIPPED:
            by_trigger.setdefault(r["trigger_id"], []).append(r)
    found: list[dict] = []
    for mine in by_trigger.values():
        mine.sort(key=lambda r: r["started_at"])
        running_until: datetime | None = None
        for r in mine:
            end = r["started_at"] + timedelta(milliseconds=r["duration_ms"])
            if running_until is not None and r["started_at"] < running_until:
                found.append(r)
            running_until = end if running_until is None else max(running_until, end)
    return found


async def load_view(
    state: Any,
    now: datetime,
    window_hours: int,
    rank_by: str,
    *,
    shown: set[str],
    limit: int = 10,
) -> dict:
    """The load of the org's triggers ``shown`` over the ``window_hours`` before ``now``: top
    triggers and top owners by total time or CPU (``rank_by``), and the runs that overlapped, were
    skipped or waited. A trigger's run counts while the trigger is ``shown`` (it exists, and the
    caller may see it)."""
    from sqlalchemy import select

    from provisa.core.schema_org import trigger_run_log as log_t

    if window_hours not in WINDOW_HOURS:
        raise ValueError(f"window_hours must be one of {WINDOW_HOURS}, not {window_hours}")
    if rank_by not in RANK_BY:
        raise ValueError(f"rank_by must be one of {RANK_BY}, not {rank_by!r}")
    since = now - timedelta(hours=window_hours)
    async with state.tenant_db.acquire() as conn:
        rows = (
            await conn.execute_core(
                select(log_t).where(log_t.c.started_at >= since).order_by(log_t.c.started_at)
            )
        ).fetchall()
    runs = [dict(r._mapping) for r in rows if r.trigger_id in shown]
    newest_first = lambda rs: sorted(rs, key=lambda r: r["started_at"], reverse=True)[:limit]  # noqa: E731
    return {
        "since": since,
        "top_triggers": _ranked(runs, lambda r: r["trigger_id"], limit, rank_by),
        "top_owners": _ranked(runs, lambda r: (r["owner_kind"], r["owner_id"]), limit, rank_by),
        "overlapped": newest_first(_overlapping(runs)),
        "skipped": newest_first([r for r in runs if r["outcome"] == SKIPPED]),
        "waited": newest_first(
            [r for r in runs if r["outcome"] != SKIPPED and r["wait_ms"] >= WAITED_MS]
        ),
    }
