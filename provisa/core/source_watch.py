# Copyright (c) 2026 Kenneth Stott
# Canary: 7ed7960c-3baa-46ce-8610-f0110484438c
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""How each worker learns, beside its requests, that a source's connection has changed, and how the
worker that moves what the workers share waits for them (REQ-1914, REQ-2404).

The workers of an environment share its engine's attaches, its replicas and its stored views. A
change of a source's connection is stored first. Each worker reads the ``model`` stamp every
:data:`POLL_S` on a thread of its own for each control plane; when it moved, it takes up the
version of every source (:mod:`provisa.core.source_version`), from when its requests refuse what
changed, and only then records in ``source_watchers`` the stamp it knows. The worker that stored
the change moves nothing shared until each other worker's row is at it
(:meth:`SourceWatch.until_known`). A worker records a stamp only once every governed write it had
admitted when it took the stamp's versions up has ended (``core.admitted_writes``): a write asked
under the old versions never runs once another worker may move what they share. Its row is still
written meanwhile, at its old stamp, so a write longer than :data:`LEASE_S` does not have it
removed.

What a worker read counts for :data:`LEASE_S` and no longer (:meth:`SourceWatch.in_force`): past
it, that worker answers nothing from what is shared. Its row says when it read, by the control
plane's clock, and is written every :data:`LEASE_S` / 9 at least; what is read counts from a read
its row holds. So a worker that stopped without saying so, or that the control plane does not hear
from, holds a move up until :data:`LEASE_S` after the time in its row, whenever the move begins and
however often it is begun again. The row is then removed, and the worker records itself again when
it next reads.

A request reads the control plane for none of this: it asks :meth:`SourceWatch.in_force` and the
versions its worker holds in memory."""

# Requirements: REQ-1914, REQ-2404

from __future__ import annotations

import asyncio
import hashlib
import logging
import threading
import time
import uuid
import weakref
from collections.abc import Iterable, Iterator, Mapping
from contextlib import AbstractContextManager, contextmanager
from datetime import timedelta
from typing import TYPE_CHECKING, Any, Protocol

from sqlalchemy import delete, func, insert, select, update

from provisa.core import admitted_writes, config_stamp, source_version
from provisa.core.org_forget import on_forget, schema_of_org
from provisa.core.schema_org import config_stamp as stamps
from provisa.core.schema_org import source_watchers

if TYPE_CHECKING:
    import sqlalchemy as sa

    from provisa.core.database import Database

log = logging.getLogger(__name__)

#: How often a worker reads the stamp: what a change of a connection waits for, at most, when
#: every worker answers.
POLL_S = 1.0
#: How long what a worker read of the control plane counts. A worker whose reads fail or stall
#: for longer answers nothing from what the workers share, until one succeeds. Longer than a
#: control plane takes to fail over (about a minute), which then refuses no read. Its cost: a move
#: begun this soon after a worker stopped without saying so waits for what is left of it.
LEASE_S = 90.0
#: How many times in LEASE_S a worker's row is written when no source has changed.
_WRITES = 9
#: How often the worker that changed a source asks whether the others know.
_ASK_S = 0.1
#: How long a stopping worker waits for polls under way.
_STOP_S = 10.0

#: This worker, for the life of the process.
NODE_ID = uuid.uuid4().hex

_MODEL_STAMP = select(stamps.c.stamp).where(stamps.c.kind == config_stamp.MODEL)


class WatchStopped(RuntimeError):
    """This worker has stopped watching its sources (:func:`stop`): it is shutting down, and a
    model built from now on is not watched (REQ-1914, REQ-1316)."""

    def __init__(self) -> None:
        super().__init__("this worker has stopped watching its sources: it is shutting down")


class Reader(Protocol):
    """What reads the sources of an environment under a model of it (``OrgRuntime``)."""

    runtime_sources: dict[str, dict]

    def raise_source_versions(self, versions: Mapping[str, int]) -> None: ...


@contextmanager
def connected(db: "Database") -> Iterator["sa.Connection"]:
    """A connection to ``db``'s engine whose statements name the tables of its org schema, for a
    thread with no event loop."""
    from provisa.core.database import bounded_connection

    with bounded_connection(db.engine) as conn:  # REQ-1900: through the pool gate
        yield conn.execution_options(schema_translate_map={None: db.search_path})


class SourceWatch:
    """What one worker knows of the sources of one environment."""

    def __init__(self, db: "Database", node_id: str = NODE_ID) -> None:
        self._db = db
        self._node_id = node_id
        # Every runtime of the environment still in use: one replaced answers the requests it
        # began. ``_serving``: those not retired, for which the environment is watched.
        self._readers: list[weakref.ref[Any]] = []
        self._serving: list[weakref.ref[Any]] = []
        self._listed = threading.Lock()
        self._checking = threading.Lock()
        # The versions last read, and the stamp they are at least as new as.
        self._versions: dict[str, int] = {}
        self._read_at = -1
        # Until when what was last read counts, by the clock that never goes back and by the one
        # that goes on while the machine sleeps.
        self._until = (0.0, 0.0)
        # When, by the first, the read its row holds was begun.
        self._stored = float("-inf")
        self._failing = False
        # The writes admitted before the versions of the stamp ``_draining_at`` were taken up: the
        # stamp is recorded once each has ended.
        self._draining: tuple[threading.Event, ...] = ()
        self._draining_at = -1

    def in_force(self) -> bool:
        """Whether what this worker knows of the sources still counts."""
        steady, wall = self._until
        return time.monotonic() < steady and time.time() < wall

    def add(self, reader: Reader) -> bool:
        """Keep ``reader`` told of every change from the next :meth:`check` on, and the
        environment watched. Whether it was not yet."""
        with self._listed:
            if any(r() is reader for r in self._serving):
                return False
            self._readers.append(weakref.ref(reader))
            self._serving.append(weakref.ref(reader))
            return True

    def retire(self, reader: Reader) -> None:
        """``reader`` serves no new request. It is told of changes while it is in use."""
        with self._listed:
            self._serving = [r for r in self._serving if r() is not None and r() is not reader]

    @property
    def wanted(self) -> bool:
        return any(r() is not None for r in list(self._serving))

    def _in_use(self) -> list[Any]:
        with self._listed:
            self._readers = [r for r in self._readers if r() is not None]
            return [reader for r in self._readers if (reader := r()) is not None]

    def raise_versions(self, versions: Mapping[str, int]) -> None:
        """Refuse each source newer in ``versions`` to every read of an older model here."""
        for reader in self._in_use():
            reader.raise_source_versions(versions)

    def check(self) -> None:
        """Take up what has changed, record it, and count it from before it was read."""
        with self._checking:
            steady, wall = time.monotonic(), time.time()
            with connected(self._db) as conn:
                if self._take_up(conn, steady >= self._stored + LEASE_S / _WRITES):
                    self._stored = steady
                    self._until = (steady + LEASE_S, wall + LEASE_S)

    def _take_up(self, conn: "sa.Connection", due: bool) -> bool:
        """Whether this worker's row says, from now, that it has read what has changed. It is
        written when something has, or when it is ``due``."""
        mine = source_watchers.c.node_id == self._node_id
        stamp, recorded = conn.execute(
            select(
                _MODEL_STAMP.scalar_subquery(),
                select(source_watchers.c.confirmed).where(mine).scalar_subquery(),
            )
        ).one()
        conn.commit()
        if recorded is None:
            # Never here, or removed by a worker that waited for this one. Recorded before the
            # versions are read: a change is either read now or waits for this row.
            conn.execute(
                insert(source_watchers).values(
                    node_id=self._node_id, confirmed=-1, checked_at=func.clock_timestamp()
                )
            )
            conn.commit()
            stamp, recorded = conn.execute(_MODEL_STAMP).scalar_one(), -1
            conn.commit()
        if recorded != stamp or self._read_at != stamp:
            known = {sid for reader in self._in_use() for sid in reader.runtime_sources}
            self._versions, self._read_at = source_version.read_sync(conn, known), stamp
            conn.commit()
        # To every reader: one may have come since they were read.
        self.raise_versions(self._versions)
        if recorded != stamp and self._draining_at != stamp:
            # Taken after the raise: a write asked later is asked under the new versions.
            self._draining, self._draining_at = admitted_writes.under_way(), stamp
        drained = all(done.is_set() for done in self._draining)
        if (recorded == stamp or not drained) and not due:
            return False
        # Until the writes admitted under the old versions end, the row says only that this
        # worker still reads, at the stamp it recorded before.
        known = {"confirmed": stamp} if drained else {}
        marked = conn.execute(
            update(source_watchers).where(mine).values(**known, checked_at=func.clock_timestamp())
        )
        conn.commit()
        return marked.rowcount == 1  # removed meanwhile: recorded again by the next check

    def poll(self) -> bool:
        """:meth:`check` from the watching thread; whether to go on watching. The worker's row
        stays until what it knows no longer counts, when no one waits for it."""
        try:
            if self.wanted:
                self.check()
            elif not self.in_force():
                self.leave()
                return False
        except Exception:  # allow-ble: the watching thread's boundary -- logged; what was known stops counting at its time, which refuses the reads, and the next poll tries again
            if not self._failing:
                log.exception("the sources of %s cannot be checked for changes", self.name)
            self._failing = True
            return self.wanted or self.in_force()
        if self._failing:
            log.info("the sources of %s are checked for changes again", self.name)
        self._failing = False
        return True

    @property
    def name(self) -> str:
        return self._db.search_path or self._db.name

    def leave(self) -> None:
        """Count on nothing known from now, and hold up no one."""
        with self._checking:
            self._until, self._stored = (0.0, 0.0), float("-inf")
            with connected(self._db) as conn:
                conn.execute(
                    delete(source_watchers).where(source_watchers.c.node_id == self._node_id)
                )
                conn.commit()

    async def stored_versions(self, known: Iterable[str]) -> dict[str, int]:
        """The version of every source's connection as the control plane holds it now, whatever
        this worker has read (``source_version.read_on``): for work beside the requests."""
        async with self._db.acquire() as conn:
            return await source_version.read_on(conn, known)

    async def until_known(self, version: int) -> None:
        """Return once no other worker can answer from a source as it was before ``version``, a
        stored one: each has refused it, or what it knew has stopped counting."""
        unaware = (
            source_watchers.c.node_id != self._node_id,
            source_watchers.c.confirmed < version,
        )
        ended = source_watchers.c.checked_at + timedelta(seconds=LEASE_S) <= func.clock_timestamp()
        while True:
            async with self._db.acquire() as conn:
                # One that reads meanwhile has written its row again, which then stays.
                gone = await conn.execute_core(delete(source_watchers).where(*unaware, ended))
                waiting = (
                    await conn.execute_core(select(source_watchers.c.node_id).where(*unaware))
                ).first()
            if gone.rowcount:
                log.warning(
                    "%d worker(s) of %s did not take up a changed source within %ss: each "
                    "refuses its sources until it has",
                    gone.rowcount,
                    self.name,
                    LEASE_S,
                )
            if waiting is None:
                return
            await asyncio.sleep(_ASK_S)

    def one_at_a_time(self, name: str) -> AbstractContextManager[None]:
        """No other worker of this control plane is in the block of the same ``name`` meanwhile
        (:func:`one_at_a_time`)."""
        return one_at_a_time(self._db, name)


@contextmanager
def one_at_a_time(db: "Database", name: str) -> Iterator[None]:
    """No other worker of the control plane ``db`` is in the block of the same ``name`` meanwhile:
    for what the workers change on an engine that has no lock to offer them. A transaction's
    advisory lock: it goes with this worker's session if the worker does."""
    from provisa.core.database import (
        CONTROL_PLANE_LOCK_HOLD_S,
        CONTROL_PLANE_LOCK_WAIT_S,
        take_pg_transaction_lock,
    )

    key = int.from_bytes(hashlib.sha256(name.encode()).digest()[:8], signed=True)
    with connected(db) as conn:
        take_pg_transaction_lock(conn, key, CONTROL_PLANE_LOCK_WAIT_S, CONTROL_PLANE_LOCK_HOLD_S)
        yield


_watches: dict[tuple[int, str], SourceWatch] = {}
_lock = threading.Lock()
#: The watching threads, by the control plane (its engine) each one reads: one that does not
#: answer holds up no environment of another.
_threads: dict[int, threading.Thread] = {}
#: Set by :func:`stop`, from when no watch starts, until :func:`reopen`.
_stopping = threading.Event()


def watch(reader: Reader, db: "Database") -> SourceWatch:
    """The watch of the environment ``db`` holds the model of, telling ``reader`` of every change
    from now: called before ``reader`` reads its sources. Raises when the control plane cannot be
    read, and :class:`WatchStopped` once this worker has stopped watching (:func:`stop`): a build
    still running in its shutdown started a thread nothing stopped, which held a connection to a
    control plane the shutdown had closed (REQ-1316)."""
    plane = id(db.engine)
    key = (plane, db.search_path or db.name)
    with _lock:
        if _stopping.is_set():
            raise WatchStopped()
        found = _watches.get(key)
        if found is None:
            found = _watches[key] = SourceWatch(db)
        new = found.add(reader)
        polling = _threads.get(plane)
        if polling is None or not polling.is_alive():
            _threads[plane] = threading.Thread(
                target=_run, args=(plane, _stopping), name="source-watch", daemon=True
            )
            _threads[plane].start()
    if new:
        found.check()
    return found


@on_forget(size=lambda: len(_watches))
def _forget_org(org_id: str) -> None:
    """A deleted org's environments are watched no more. This worker's row of each went with the
    schema that held it: left watched until what it knew stopped counting, each then had its row
    removed from a table no longer there, an error logged for every demo sandbox reaped."""
    with _lock:
        for key in [key for key in _watches if schema_of_org(org_id, key[1])]:
            del _watches[key]


def _run(plane: int, stopping: threading.Event) -> None:
    """Poll the environments of one control plane until none is watched."""
    while not stopping.wait(POLL_S):
        for key, held in list(_watches.items()):
            if key[0] != plane or held.poll():
                continue
            with _lock:
                # None came while it left, and it is this one still that is watched.
                if not held.wanted and _watches.get(key) is held:
                    _watches.pop(key)
        with _lock:
            if not any(key[0] == plane for key in _watches):
                _threads.pop(plane, None)
                return


def stop() -> None:
    """End this worker's watching as it stops: no other worker waits for it, and no watch starts
    until :func:`reopen`. A control plane that does not answer holds the stop up for
    :data:`_STOP_S` at most."""
    with _lock:
        _stopping.set()
        held, threads = dict(_watches), dict(_threads)
        _watches.clear()
        _threads.clear()
    ends = time.monotonic() + _STOP_S
    for thread in threads.values():
        thread.join(max(0.0, ends - time.monotonic()))
    for (plane, _), each in held.items():
        if plane in threads and threads[plane].is_alive():
            log.warning("this worker's record of the sources of %s stays", each.name)
            continue
        try:
            each.leave()
        except Exception:  # allow-ble: a clean stop's boundary -- logged; a worker that changes a source waits until LEASE_S after this one last read, and removes its row
            log.exception("this worker's record of the sources of %s stays", each.name)


def reopen() -> None:
    """Watch again: the shutdown that stopped the watching has closed what it used, or a start
    opens it (an earlier lifespan in this process whose shutdown raised before reopening), so the
    start begins clean. A watching not stopped is left as it is: its threads wait on its event."""
    global _stopping
    with _lock:
        if _stopping.is_set():
            _stopping = threading.Event()
