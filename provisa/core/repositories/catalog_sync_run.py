# Copyright (c) 2026 Kenneth Stott
# Canary: 3f8a1d62-7b04-4e95-a2c8-6d1e9b5f0c47
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The runs of a Syncing entry's direction: scheduled ones nobody watched, and Run now (REQ-2247).

One row per run: the entry, the direction, how it was started (``schedule``, ``manual``, or ``change``, an
Export of a change as it happens), its outcome (``ok`` or ``failed``), and the error of a run that failed.
Of an Import, what it applied and what it held, each a list of ``{kind, object, reason_code, params}``; of an
Export, what it published as ``{kind, count}`` and what the catalog rejected as ``{object, message}``, in the
same two columns. The entry's page shows each direction's last run, whichever server ran it.
"""

# Requirements: REQ-2247

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import insert, select

from provisa.core.repositories.catalog_exchange import DIRECTIONS
from provisa.core.schema_org import catalog_sync_runs

if TYPE_CHECKING:
    from provisa.core.database import Connection

OK = "ok"
FAILED = "failed"
OUTCOMES = (OK, FAILED)

#: How a run was started: by the direction's schedule, by an administrator's Run now, or by the
#: model change an Export publishes as it happens (REQ-1072).
SCHEDULE = "schedule"
MANUAL = "manual"
CHANGE = "change"
TRIGGERS = (SCHEDULE, MANUAL, CHANGE)


@dataclass(frozen=True)
class SyncRun:  # REQ-2247
    """One recorded run."""

    entry: str
    direction: str
    trigger: str
    outcome: str
    applied: list[dict[str, Any]]
    held: list[dict[str, Any]]
    error: str | None
    started_at: datetime
    finished_at: datetime


async def record(
    conn: "Connection",
    entry: str,
    direction: str,
    *,
    trigger: str,
    outcome: str,
    applied: list[dict[str, Any]],
    held: list[dict[str, Any]],
    started_at: datetime,
    error: str | None = None,
) -> None:
    """Record one run of ``entry``'s ``direction``."""
    if direction not in DIRECTIONS:
        raise ValueError(f"unknown sync direction {direction!r}")
    if outcome not in OUTCOMES:
        raise ValueError(f"unknown run outcome {outcome!r}")
    if trigger not in TRIGGERS:
        raise ValueError(f"unknown run trigger {trigger!r}")
    await conn.execute_core(
        insert(catalog_sync_runs).values(
            entry=entry,
            direction=direction,
            trigger=trigger,
            outcome=outcome,
            applied=applied,
            held=held,
            error=error,
            started_at=started_at,
        )
    )


async def last(conn: "Connection", entry: str, direction: str) -> SyncRun | None:
    """``entry``'s latest recorded run in ``direction``; None when it has none."""
    latest = await runs(conn, entry, direction, limit=1)
    return latest[0] if latest else None


async def runs(
    conn: "Connection", entry: str, direction: str, *, limit: int | None = None
) -> list[SyncRun]:
    """``entry``'s recorded runs in ``direction``, latest first; the latest ``limit`` when given."""
    result = await conn.execute_core(
        select(catalog_sync_runs)
        .where(catalog_sync_runs.c.entry == entry)
        .where(catalog_sync_runs.c.direction == direction)
        .order_by(catalog_sync_runs.c.id.desc())
        .limit(limit)
    )
    return [
        SyncRun(
            entry=row.entry,
            direction=row.direction,
            trigger=row.trigger,
            outcome=row.outcome,
            applied=list(row.applied),
            held=list(row.held),
            error=row.error,
            started_at=row.started_at,
            finished_at=row.finished_at,
        )
        for row in result.fetchall()
    ]
