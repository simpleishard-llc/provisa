# Copyright (c) 2026 Kenneth Stott
# Canary: 4c1b7a0e-95d3-4f62-8a1d-e27f06c3b954
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The embedding of each ``natural_language`` column as a job (REQ-2282).

A column's ``text_embedding_runs`` row says whether it is paused, when its last refresh finished and
what that one added, changed and removed, and why its last refresh stopped short. How many of its
texts are embedded, by which model and how fast is the store's record (``embeddings.progress``,
:func:`provisa.vector.text_embedding.progress`); :func:`status` reads the two together.

One refresh of a column runs at a time, whichever process starts it (:func:`held`). A paused column
is not refreshed, and a refresh under way stops once it is paused, what it had asked for stored.
"""

# Requirements: REQ-2282

from __future__ import annotations

import time
import zlib
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import and_, delete, select

from provisa.core.schema_org import text_embedding_runs as runs_table

if TYPE_CHECKING:
    from provisa.entities.text.scope import ScanTarget
    from provisa.vector.text_embedding import Progress
    from provisa.vector.text_refresh import RefreshOutcome

#: A column: its registered table's id and its name.
Column = tuple[int, str]

#: "PVTE" as ASCII bytes: the first half of the advisory lock of a column's refresh.
_LOCK_CLASS = 0x50565445

#: REQ-2006: the longest one hold of that lock lasts, its work being on other connections. A refresh
#: that is getting on takes it anew between batches (:class:`Hold`), so it may last longer.
HOLD_S = 3600.0

#: The states of a column (:class:`ColumnStatus`).
NO_KEY = "no_key"
PAUSED = "paused"
FAILED = "failed"
REQUESTED = "requested"
RUNNING = "running"
WAITING = "waiting"
FINISHED = "finished"


def column_of(target: "ScanTarget") -> Column:
    return target.table_id, target.column_name


@dataclass(frozen=True)
class Run:
    """A column's row."""

    paused: bool = False
    requested_at: datetime | None = None
    finished_at: datetime | None = None
    added: int | None = None
    changed: int | None = None
    removed: int | None = None
    error: str | None = None


async def read(state: Any) -> dict[Column, Run]:
    """Every column's row in the bound org; a column never paused, asked for or refreshed has
    none."""
    async with state.tenant_db.acquire() as conn:
        rows = (await conn.execute_core(select(runs_table))).fetchall()
    return {
        (int(r.table_id), str(r.column_name)): Run(
            paused=bool(r.paused),
            requested_at=r.requested_at,
            finished_at=r.finished_at,
            added=r.added,
            changed=r.changed,
            removed=r.removed,
            error=r.error,
        )
        for r in rows
    }


def _row_of(column: Column) -> Any:
    return and_(runs_table.c.table_id == column[0], runs_table.c.column_name == column[1])


async def _write(state: Any, column: Column, values: dict[str, Any]) -> None:
    table_id, column_name = column
    async with state.tenant_db.acquire() as conn:
        await conn.upsert(
            runs_table,
            {"table_id": table_id, "column_name": column_name, "paused": False, **values},
            index_elements=["table_id", "column_name"],
            update_columns=list(values),
        )


async def is_paused(state: Any, column: Column) -> bool:
    async with state.tenant_db.acquire() as conn:
        row = (
            await conn.execute_core(select(runs_table.c.paused).where(_row_of(column)))
        ).fetchone()
    return row is not None and bool(row.paused)


async def set_paused(state: Any, column: Column, paused: bool) -> None:
    """Pause ``column``, or let it run again; kept until it is set again."""
    await _write(state, column, {"paused": paused, "requested_at": None})


async def requested(state: Any, column: Column) -> None:
    """Somebody asked for a refresh of ``column`` now."""
    await _write(state, column, {"requested_at": datetime.now(UTC)})


async def started(state: Any, column: Column) -> None:
    await _write(state, column, {"requested_at": None, "error": None})


async def finished(state: Any, column: Column, outcome: "RefreshOutcome") -> None:
    await _write(
        state,
        column,
        {
            "requested_at": None,
            "finished_at": datetime.now(UTC),
            "added": outcome.added,
            "changed": outcome.embedded - outcome.added,
            "removed": outcome.removed,
            "error": None,
        },
    )


async def failed(state: Any, column: Column, exc: Exception) -> None:
    await _write(state, column, {"requested_at": None, "error": str(exc) or type(exc).__name__})


async def forget(state: Any, columns: Iterable[Column]) -> None:
    """Drop the rows of ``columns``, no longer embedded."""
    async with state.tenant_db.acquire() as conn:
        for column in columns:
            await conn.execute_core(delete(runs_table).where(_row_of(column)))


def lock_key(org_id: str, env: str, column: Column) -> int:
    """The advisory lock key of the refresh of ``column`` of ``org_id``'s environment ``env``."""
    return (_LOCK_CLASS << 32) | zlib.crc32(f"{org_id}:{env}:{column[0]}.{column[1]}".encode())


class Hold:
    """The lock of one column's refresh, held."""

    def __init__(self, state: Any, column: Column) -> None:
        self._state = state
        self._column = column
        self._lock: Any = None
        self._since = 0.0

    async def take(self) -> bool:
        """Take the lock; False at once where another process or job holds it."""
        from provisa.core.database import AdvisoryLockTimeout
        from provisa.core.request_context import active_env, require_current_org

        key = lock_key(require_current_org(), active_env(), self._column)
        lock = self._state.tenant_db.advisory_lock(key, wait_s=0, hold_s=HOLD_S)
        try:
            await lock.__aenter__()
        except AdvisoryLockTimeout:
            return False
        self._lock, self._since = lock, time.monotonic()
        return True

    async def release(self) -> None:
        """Give the lock back, where it is held. ``AdvisoryLockHoldExpired`` where it was given up
        before."""
        lock, self._lock = self._lock, None
        if lock is not None:
            await lock.__aexit__(None, None, None)

    async def kept(self) -> bool:
        """Whether the refresh may go on: asked between batches, it takes the lock anew once half
        of HOLD_S has passed. False where another took it in between."""
        if time.monotonic() - self._since < HOLD_S / 2:
            return True
        await self.release()
        return await self.take()


@asynccontextmanager
async def held(state: Any, column: Column) -> AsyncIterator[Hold | None]:
    """Hold the refresh of ``column`` for the block; None at once where another process or job is
    refreshing it."""
    hold = Hold(state, column)
    if not await hold.take():
        yield None
        return
    try:
        yield hold
    finally:
        await hold.release()


async def due(
    state: Any, targets: "Iterable[ScanTarget]", only: "frozenset[Column] | None"
) -> "list[ScanTarget]":
    """Those of ``targets`` (of ``only``, when given) that are not paused."""
    runs = await read(state)
    return [
        t
        for t in targets
        if (only is None or column_of(t) in only) and not runs.get(column_of(t), Run()).paused
    ]


@asynccontextmanager
async def failing(state: Any, targets: "Iterable[ScanTarget]") -> AsyncIterator[None]:
    """Record a failure of the block as the failure of each of ``targets``, and raise it."""
    try:
        yield
    except Exception as exc:
        for target in targets:
            await failed(state, column_of(target), exc)
        raise


async def recorded(
    state: Any, target: "ScanTarget", refresh: "Callable[..., Awaitable[RefreshOutcome]]"
) -> "RefreshOutcome | None":
    """``target``'s ``refresh``, recorded on its row and stopped once it is paused (``halted``);
    None where it was, or where another process is refreshing it."""
    from provisa.vector.text_refresh import RefreshHalted

    column = column_of(target)
    try:
        async with held(state, column) as hold:
            if hold is None:
                return None

            async def halted() -> bool:
                return await is_paused(state, column) or not await hold.kept()

            await started(state, column)
            outcome = await refresh(halted=halted)
            await finished(state, column, outcome)
            return outcome
    except RefreshHalted:
        return None
    except Exception as exc:
        await failed(state, column, exc)
        raise


async def run_now(state: Any, column: Column) -> None:
    """Start a refresh of ``column`` in the background and return. Where one is under way, that
    one goes on."""
    from provisa.core.connection_loop import spawn_background
    from provisa.vector.text_runtime import refresh_all

    await requested(state, column)
    spawn_background(
        refresh_all(state, only=frozenset({column})),
        name=f"text-embeddings:{column[0]}.{column[1]}",
    )


@dataclass(frozen=True)
class ColumnStatus:
    """Where one column's embedding stands."""

    target: "ScanTarget"
    state: str
    run: Run
    progress: "Progress | None"  # None: no refresh has counted its texts

    def rate(self, now: datetime) -> float | None:
        """The texts embedded a second by the refresh under way, or by the last one; None before
        it has embedded any."""
        p = self.progress
        if p is None or not p.made:
            return None
        end = now if p.finished_at is None else p.finished_at
        seconds = (end - p.started_at).total_seconds()
        return p.made / seconds if seconds > 0 else None

    def seconds_left(self, now: datetime) -> float | None:
        """How long the refresh under way has to go at its rate; None where none runs or it has
        no rate yet."""
        rate, p = self.rate(now), self.progress
        if self.state != RUNNING or rate is None or p is None:
            return None
        return max(0, p.texts - p.embedded - p.refused) / rate


def state_of(run: Run, progress: "Progress | None", *, keyed: bool) -> str:
    if not keyed:
        return NO_KEY
    if run.paused:
        return PAUSED
    if run.error is not None:
        return FAILED
    if progress is not None and progress.finished_at is None:
        return RUNNING
    if run.requested_at is not None:
        return REQUESTED
    return WAITING if progress is None else FINISHED


async def status(state: Any, *, table_id: int | None = None) -> list[ColumnStatus]:
    """Every ``natural_language`` column of the bound org (of table ``table_id`` when given) and
    where its embedding stands."""
    from provisa.entities.text.scope import load_targets
    from provisa.vector.text_runtime import companion_of, declared_keys, embedding_progress

    async with state.model_db.acquire() as conn:
        targets = [
            t for t in await load_targets(conn) if table_id is None or t.table_id == table_id
        ]
        if not targets:
            return []
        keyed = await declared_keys(conn, sorted({t.table_id for t in targets}))
    rows = await read(state)
    recorded = {
        p.companion: p
        for p in await embedding_progress(state, only={companion_of(t) for t in targets})
    }
    out = []
    for target in targets:
        run, progress = rows.get(column_of(target), Run()), recorded.get(companion_of(target))
        out.append(
            ColumnStatus(
                target,
                state_of(run, progress, keyed=target.table_id in keyed),
                run,
                progress,
            )
        )
    return out
