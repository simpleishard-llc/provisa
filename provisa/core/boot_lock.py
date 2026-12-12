# Copyright (c) 2026 Kenneth Stott
# Canary: 8b5d2f70-1e9c-4a37-b6d4-3c7a0e9f5d18
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The boot sequence against the control plane under `uvicorn --workers N` (REQ-1900).

``uvicorn --workers N`` runs the whole startup in every worker at once. Startup has two halves:

* ONCE PER LAUNCH — everything that writes the control plane or the engine's shared catalogs:
  control-plane DDL, the built-in seeds, the config apply, role grants, the environment
  baselines. Idempotent one after another, but not concurrently: on a fresh control plane N
  sessions race each other's ``CREATE TABLE`` in the catalog, and N config applies delete and
  re-insert the same registry rows under each other (foreign-key violations, deadlocks).
* PER WORKER — everything that only builds this process: connection pools, the registry read into
  memory, the compiled schemas, the protocol listeners. It writes nothing shared, so every worker
  does it at the same time.

The workers are separate processes with no shared memory, so the one thing they all reach — the
platform control-plane database — carries both the lock and the record of what is done:

* a PostgreSQL session advisory lock, taken before the first control-plane statement. The server
  releases it itself if the holding process dies or its machine stops answering, and a boot that
  cannot finish gives it up (:data:`BOOT_LOCK_HOLD_S`).
* ``boot_generations``: one row per org naming the generation whose once-per-launch work is
  COMPLETE (written last, under the lock). A generation is what the work was done from (the
  schema, the config, the engine, the built-in seed: one hash), the launch that did it
  (``$PROVISA_LAUNCH_ID``, exported once by the launcher and inherited by every worker it starts,
  respawns included) and which start of the engine it issued its catalogs to.

The first worker to take the lock finds no row for its generation, does the once-per-launch work,
records the generation and releases. Each other worker then takes the lock only long enough to
read the row, finds its own generation recorded, and goes straight to its per-worker half.

A process with no launch id is not one of several workers of a launch (a single server, a
``--reload`` child): no generation is ever recorded for it, so it does the whole boot under the
lock, which is what every start did before workers existed.

A RESTART is a new launch. It finds the last completed launch's record and skips the work when its
own inputs are the same and the engine start that holds the issued catalogs still answers (REQ-1900,
amended 2026-12-11). Any input changed, or an engine restarted since (Trino keeps its catalogs in
memory), and it does the work again.

``boot_workers`` is the launch's roll call: a worker adds its row when it starts serving, so any
worker can answer "how many of us are ready" from the control plane rather than from its own
memory."""

# Requirements: REQ-1900

from __future__ import annotations

import hashlib
import json
import os
import socket
from collections.abc import Generator
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any

from sqlalchemy import (
    Column,
    DateTime,
    Integer,
    MetaData,
    Table,
    Text,
    delete,
    func,
    select,
)

from provisa.core.database import (
    control_plane_lock_connection,
    create_engine_from_url,
    pg_session_lock,
)

if TYPE_CHECKING:
    from sqlalchemy.engine import Connection as SAConnection

    from provisa.core.database import Database

# "PROVISA3" as ASCII bytes — any fixed bigint works; this reads as app-specific in pg_locks.
_BOOT_LOCK_KEY = 0x50524F5649534133

_metadata = MetaData()

boot_generations = Table(
    "boot_generations",
    _metadata,
    Column("scope", Text, primary_key=True),
    Column("generation", Text, nullable=False),
    Column("completed_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
)

boot_workers = Table(
    "boot_workers",
    _metadata,
    Column("launch_id", Text, primary_key=True),
    Column("host", Text, primary_key=True),
    Column("pid", Integer, primary_key=True),
    Column("ready_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
)


def launch_id() -> str | None:
    """The launch this process is a worker of, or ``None`` when it is not one of several."""
    return os.environ.get("PROVISA_LAUNCH_ID") or None


def expected_workers() -> int:
    """How many worker processes the launch runs. The launcher that exports the launch id exports
    the count with it; a process outside a launch is the only one."""
    if launch_id() is None:
        return 1
    return int(os.environ["PROVISA_WORKERS"])


def boot_generation(launch: str, engine_start: str | None, **inputs: Any) -> str:
    """The generation the once-per-launch work is done for, as its row records it: the launch, the
    engine start its catalogs were issued to, and a hash of everything the work is derived from.

    ``engine_start`` is the engine's own name for the start that answers now (``""`` for an engine
    inside this process, which issues none), or ``None`` when no start is known to answer: then
    only a worker of the same launch can find the work done."""
    payload = json.dumps(inputs, sort_keys=True, default=str)
    return json.dumps(
        {
            "inputs": hashlib.sha256(payload.encode()).hexdigest(),
            "launch": launch,
            "engine_start": engine_start,
        },
        sort_keys=True,
    )


def _stands_for(recorded: str, generation: str) -> bool:
    """Whether the work ``recorded`` names is the work ``generation`` asks for. The same inputs
    always; then the same launch (its other workers, a respawn: an engine restarted under a launch
    has its catalogs reissued by the query path), or an earlier launch whose engine start still
    answers."""
    did, asks = json.loads(recorded), json.loads(generation)
    if did["inputs"] != asks["inputs"]:
        return False
    if did["launch"] == asks["launch"]:
        return True
    return did["engine_start"] is not None and did["engine_start"] == asks["engine_start"]


class BootLock:
    """The held boot lock. ``completed``/``mark_completed`` read and write the generation row on
    the connection that holds the lock, so no other worker can be between the two."""

    def __init__(self, conn: "SAConnection | None") -> None:
        self._conn = conn

    def completed(self, scope: str, generation: str | None) -> bool:
        """Whether the once-per-launch work ``generation`` asks for is recorded complete for
        ``scope``, by this launch or an earlier one (:func:`_stands_for`)."""
        if self._conn is None or generation is None:
            return False
        recorded = self._conn.execute(
            select(boot_generations.c.generation).where(boot_generations.c.scope == scope)
        ).scalar()
        return recorded is not None and _stands_for(recorded, generation)

    def mark_completed(self, scope: str, generation: str | None) -> None:
        """Record ``generation`` complete for ``scope``. Called last, after the work succeeded."""
        if self._conn is None or generation is None:
            return
        self._conn.execute(delete(boot_generations).where(boot_generations.c.scope == scope))
        self._conn.execute(boot_generations.insert().values(scope=scope, generation=generation))


#: REQ-2006: the longest a boot waits for another process's once-per-launch boot to let the boot lock
#: go. That boot holds it for the whole once-per-launch half (DDL, seeds, the config apply), minutes
#: at most; a wait this long means its session is stuck (a suspended VM's), so the boot is refused
#: by name, naming the holder (database.AdvisoryLockTimeout), rather than left waiting.
BOOT_LOCK_WAIT_S = 1800.0

#: REQ-2006: the longest a boot holds the boot lock. Its work is on connections of its own, so this
#: bounds the whole of it, many times what a boot takes; past it the boot cannot finish, and it gives
#: the lock up and fails (database.AdvisoryLockHoldExpired). Shorter than the wait, so a server
#: waiting to start outlasts a stuck one.
BOOT_LOCK_HOLD_S = 1500.0


@contextmanager
def control_plane_boot_lock(platform_url: str) -> Generator[BootLock]:
    """Hold the boot lock on ``platform_url`` for the block."""
    engine = create_engine_from_url(platform_url, pool_size=1, max_overflow=0)
    try:
        # A session-level lock lives on this one connection, so it stays open (autocommit: the
        # lock must not sit inside a transaction that idles for the whole boot) — on the server
        # itself, since behind a transaction-pooling PgBouncer no session is this process's own.
        with (
            control_plane_lock_connection(engine) as conn,
            pg_session_lock(  # REQ-2006
                conn, _BOOT_LOCK_KEY, BOOT_LOCK_WAIT_S, BOOT_LOCK_HOLD_S, interrupt=True
            ),
        ):
            # Under the lock, so the CREATE TABLE IF NOT EXISTS here never races another
            # worker's in the catalog.
            _metadata.create_all(conn)
            yield BootLock(conn)
    finally:
        engine.dispose()


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


async def register_ready_worker(db: "Database", launch: str) -> None:
    """Add this process to its launch's roll call. Rows of this host's workers that no longer run
    (killed without a shutdown, since respawned by the supervisor) are removed first, so the count
    is of processes that exist."""
    host = socket.gethostname()
    async with db.acquire() as conn:
        rows = (
            await conn.execute_core(
                select(boot_workers.c.pid).where(
                    boot_workers.c.launch_id == launch, boot_workers.c.host == host
                )
            )
        ).fetchall()
        gone = [row[0] for row in rows if row[0] == os.getpid() or not _pid_alive(row[0])]
        if gone:
            await conn.execute_core(
                delete(boot_workers).where(
                    boot_workers.c.launch_id == launch,
                    boot_workers.c.host == host,
                    boot_workers.c.pid.in_(gone),
                )
            )
        await conn.execute_core(
            boot_workers.insert().values(launch_id=launch, host=host, pid=os.getpid())
        )


async def unregister_worker(db: "Database", launch: str) -> None:
    """Take this process off its launch's roll call (clean shutdown)."""
    async with db.acquire() as conn:
        await conn.execute_core(
            delete(boot_workers).where(
                boot_workers.c.launch_id == launch,
                boot_workers.c.host == socket.gethostname(),
                boot_workers.c.pid == os.getpid(),
            )
        )


async def ready_worker_count(db: "Database", launch: str) -> int:
    """How many workers of ``launch`` are serving."""
    async with db.acquire() as conn:
        result = await conn.execute_core(
            select(func.count()).select_from(boot_workers).where(boot_workers.c.launch_id == launch)
        )
        return int(result.scalar())
