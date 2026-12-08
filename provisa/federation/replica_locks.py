# Copyright (c) 2026 Kenneth Stott
# Canary: 6bc75753-5486-491e-873e-47c897117bcc
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The locks a replica build holds (REQ-1915).

Three limits bound replica builds, each a lock the holder's death releases with nothing to renew
and nobody to notice:

- one build of a replica at a time, across every process and node of its region (REQ-1922):
  the REPLICA lock;
- at most ``replication.engine_jobs`` background jobs on one engine at once, across every node:
  an ENGINE SLOT, one of that many locks per engine;
- at most ``replication.builds_per_node`` builds on one host at once: a NODE SLOT.

The replica lock and the engine slot are session advisory locks on the platform control plane,
the one database every process of every org reaches, both taken on one connection the build
holds for as long as it runs (a :class:`BuildClaim`). PostgreSQL frees them when that session
ends. The node slot is a ``flock`` on the host. Every attempt is a try: nothing here waits.
"""

# Requirements: REQ-1915

from __future__ import annotations

import asyncio
import logging
import random
import threading
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from provisa.core import request_deadline
from provisa.core.host_lock import FileLock, host_lock_dir

# A replica's key: the table's registered identity, and the calling region for the replica a
# calling region reads of a homed table (REQ-1921), which is a replica of its own with a lock of
# its own.
from provisa.federation.replica_state import ReplicaKey

log = logging.getLogger(__name__)

# First halves of the two-key advisory locks; the second half is the hash of the name.
_REPLICA_LOCK_CLASS = 0x50565242  # "PVRB"
_ENGINE_JOBS_LOCK_CLASS = 0x5056454A  # "PVEJ"
_INDEX_LOCK_CLASS = 0x50564958  # "PVIX"


def replica_lock_name(org_id: str, key: ReplicaKey) -> str:
    """The lock of the copy this node's region keeps (REQ-1922: each cluster applies REQ-1915's
    limits to itself): another region builds its own copy, into its own store, beside it. The
    one implicit region adds nothing to the name."""
    from provisa.core import process_region
    from provisa.core.environments import region_part

    return "|".join((org_id, *key)) + region_part(process_region.region())


class BuildClaim:
    """What one build holds on the control plane: an engine slot and a replica lock. Closing it
    releases both."""

    def __init__(self, platform_url: str) -> None:
        from provisa.core.database import control_plane_lock_engine

        self._engine: Any = None
        self._conn: Any = None
        shield = request_deadline.shielded()
        with shield.lock:
            shield.settle()
            # The engine is this claim's own, on the server itself (the session must be this
            # process's, which behind a pooling PgBouncer it is not), so disposing it ends the
            # session and with it the locks. Autocommit: a session lock must not sit inside an
            # open transaction.
            self._engine = control_plane_lock_engine(platform_url)
            self._conn = self._engine.connect().execution_options(isolation_level="AUTOCOMMIT")

    def _try_advisory(self, lock_class: int, name: str) -> bool:
        return bool(
            self._conn.execute(
                text("SELECT pg_try_advisory_lock(:cls, hashtext(:name))"),
                {"cls": lock_class, "name": name},
            ).scalar()
        )

    def try_engine_slot(self, engine_key: str, cap: int) -> bool:
        """Take one of the ``cap`` job slots of the engine ``engine_key``, if one is free."""
        for slot in random.sample(range(cap), cap):
            name = f"{engine_key}:{slot}"
            if self._try_advisory(_ENGINE_JOBS_LOCK_CLASS, name):
                return True
        return False

    def try_replica(self, org_id: str, key: ReplicaKey) -> bool:
        """Take the lock of one replica, if no build holds it."""
        return self._try_advisory(_REPLICA_LOCK_CLASS, replica_lock_name(org_id, key))

    def try_indexes(self, org_id: str, key: ReplicaKey) -> bool:
        """Take the lock of one replica's or materialized view's index builds (REQ-2015), if no
        process holds it. Not the build's lock: a landing never waits on its indexes, and the
        indexes of the landing it replaced stop when they see it."""
        return self._try_advisory(_INDEX_LOCK_CLASS, replica_lock_name(org_id, key))

    def release_replica(self, org_id: str, key: ReplicaKey) -> None:
        """Give back a replica lock taken on this claim (the build did not start)."""
        self._conn.execute(
            text("SELECT pg_advisory_unlock(:cls, hashtext(:name))"),
            {"cls": _REPLICA_LOCK_CLASS, "name": replica_lock_name(org_id, key)},
        )

    def lost(self) -> None:
        """Let go of a session that is gone (REQ-2006): its peer ended it, or it died while this
        VM was suspended. Nothing is said to the server -- a statement on a dead session fails, or
        hangs until TCP gives up -- and the locks went with the session. The connection is
        invalidated, so it is closed and never reused: SQLAlchemy refuses every statement on a
        connection invalidated inside its transaction (PendingRollbackError)."""
        shield = request_deadline.shielded()
        with shield.lock:
            shield.settle()
            conn, self._conn = self._conn, None
            engine, self._engine = self._engine, None
            if conn is not None:
                conn.invalidate()
                conn.close()
            if engine is not None:
                engine.dispose()

    def close(self) -> None:
        """Release everything this claim holds."""
        shield = request_deadline.shielded()
        with shield.lock:
            shield.settle()
            conn, self._conn = self._conn, None
            engine, self._engine = self._engine, None
            if conn is not None:
                # Released on the session first: ending it frees them too, but only once the
                # server has ended the backend, which closing does not wait for -- a pass started
                # at once would find them still held.
                conn.execute(text("SELECT pg_advisory_unlock_all()"))
                conn.close()
            if engine is not None:
                engine.dispose()  # ends the session


class BuildLocks:
    """The build locks of one deployment, as this process takes them."""

    def __init__(self, platform_url: str) -> None:
        self._url = platform_url
        self._slots = host_lock_dir(platform_url)

    def try_node_slot(self, cap: int) -> FileLock | None:
        """One of this host's ``cap`` build slots, held, or None when all are taken."""
        for slot in range(cap):
            lock = FileLock(self._slots / f"build-slot-{slot}.lock")
            if lock.try_acquire():
                return lock
        return None

    def claim(self) -> BuildClaim:
        """A new claim: the connection a build holds its engine slot and replica lock on."""
        return BuildClaim(self._url)


# -- writers of deltas (REQ-1915) ----------------------------------------------------------------

#: How often a delta writer that found its replica being built looks again.
_DELTA_POLL_S = 0.5

_delta_claims: dict[str, BuildClaim] = {}
_delta_guard = threading.Lock()


def _delta_claim(platform_url: str) -> BuildClaim:
    """This process's one claim for its delta writers on ``platform_url``, opened on first use
    and kept: a delta is small and frequent, and a connection per delta would cost more than
    the delta. The locks on it are released one by one as each delta ends; the control plane
    releases whatever is left if the process dies. A claim whose session was lost
    (:func:`_lost_delta_claim`) is replaced by a new one."""
    claim = _delta_claims.get(platform_url)
    if claim is None:
        claim = _delta_claims[platform_url] = BuildClaim(platform_url)
    return claim


def _lost_delta_claim(platform_url: str, failure: DBAPIError) -> None:
    """The delta claim on ``platform_url`` met ``failure``: when it says the session is gone
    (``connection_invalidated``), the claim is let go and the next delta opens a new one;
    any other failure is the caller's to see."""
    if not failure.connection_invalidated:
        raise failure
    claim = _delta_claims.pop(platform_url, None)
    if claim is not None:
        log.warning(
            "the delta claim's control-plane session was lost (%s); a new one is opened",
            failure.orig,
        )
        claim.lost()


def drop_delta_claims() -> None:
    """Let go of every delta claim's session (REQ-2006): after this VM resumed from a suspend, a
    session kept across it may be dead, and the first statement on it hangs until TCP gives up.
    Each next delta opens a new one. Its locks are between deltas, so none is held for a
    delta in progress; one in progress releases on the new claim, which holds nothing, and its
    lock went with the old session."""
    with _delta_guard:
        claims = list(_delta_claims.values())
        _delta_claims.clear()
    for claim in claims:
        claim.lost()


@asynccontextmanager
async def replica_write_lock(
    platform_url: str, org_id: str, key: ReplicaKey
) -> AsyncIterator[None]:
    """Hold the replica ``key``'s lock for a write of deltas into it: an append past the
    cursor, or a batch of change events applied by key.

    The same lock a build holds, so a delta is never written into a table a build is about to
    replace (it would be lost with the table) and a build never starts under a delta. A delta
    that finds a build running waits for it — the delta then lands in the new table. The wait
    is on the event loop's or a listener's own task, never on a request's thread. Writers of
    one replica in one process are already one at a time (``events.land_lock``)."""
    waited = 0.0
    replaced = False
    while True:
        with _delta_guard:
            try:
                held = _delta_claim(platform_url).try_replica(org_id, key)
            except DBAPIError as failure:
                # REQ-2006: the session died under the claim (a resumed VM, a restarted control
                # plane). Its locks went with it; the claim is replaced and the lock asked again,
                # once: a new session that is lost at once means the control plane is not there.
                _lost_delta_claim(platform_url, failure)
                if replaced:
                    raise
                replaced = True
                continue
        if held:
            break
        if waited == 0.0:
            log.info("a delta for %s waits for the replica's build to finish", ".".join(key))
        await asyncio.sleep(_DELTA_POLL_S)
        waited += _DELTA_POLL_S
    try:
        yield
    finally:
        with _delta_guard:
            try:
                _delta_claim(platform_url).release_replica(org_id, key)
            except DBAPIError as failure:
                # REQ-2006: the session died while the delta held the lock, and the lock went
                # with it: nothing is left to release. The claim is replaced.
                _lost_delta_claim(platform_url, failure)
