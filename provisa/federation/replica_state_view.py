# Copyright (c) 2026 Kenneth Stott
# Canary: 7185050d-3181-4842-a8b2-0a8ba21b8cff
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""This process's copy of replica state, so a read of a fresh replica costs no control-plane
read (REQ-1661, REQ-1915, REQ-1920).

``query_residency.ensure_resident`` runs before every statement on every surface. For each
replica the statement reads it must know when the replica was last built. This module holds the
last record this process read for each replica.

The rule that makes a copy safe: a copy can only be OLDER than the truth. A build completes,
never un-completes, so a replica the copy says is fresh for a reader is at least that fresh. A
replica the copy says is stale may have been rebuilt since: the caller re-reads that ONE
record, under the per-replica lock here, before it asks for a build. So the mistake a copy can
make is one extra read, never serving something staler than believed, and a burst of stale
reads of one replica makes one control-plane read and one build request per process.

The copy is derived state: it is never written anywhere and is rebuilt by the reads themselves.
"""

# Requirements: REQ-1661, REQ-1915, REQ-1920, REQ-2404

from __future__ import annotations

import threading
import time
from typing import Any

from provisa.core import model_epochs
from provisa.core.connection_loop import CrossLoopLock
from provisa.federation.replica_state import ReplicaKey, ReplicaRecord

_Scoped = tuple[str | None, ReplicaKey]


class ReplicaStateView:
    """Per-state copies of each replica's record, keyed by org and replica."""

    def __init__(self) -> None:
        self._guard = threading.Lock()
        self._records: dict[_Scoped, tuple[ReplicaRecord | None, float]] = {}
        self._locks: dict[_Scoped, CrossLoopLock] = {}
        self._awaited: dict[_Scoped, str] = {}

    def known(self, org_id: str | None, key: ReplicaKey) -> tuple[bool, ReplicaRecord | None]:
        """``(True, record)`` when this process has read the replica's record (None: it has no
        row), ``(False, None)`` when it never has."""
        with self._guard:
            held = self._records.get((org_id, key))
            return (False, None) if held is None else (True, held[0])

    def age(self, org_id: str | None, key: ReplicaKey) -> float | None:
        """Seconds since this process last read the replica's record; None when it never has."""
        with self._guard:
            held = self._records.get((org_id, key))
            return None if held is None else time.monotonic() - held[1]

    def read(self, org_id: str | None, key: ReplicaKey, record: ReplicaRecord | None) -> None:
        """What the control plane just returned for this replica. A new generation of it (a
        build completed, or its probe found the source unchanged, since the copy held) ends the
        reads kept under the one before (REQ-2404): their records say when it was built, and
        their freshness is reckoned from then."""
        with self._guard:
            held = self._records.get((org_id, key))
            self._records[(org_id, key)] = (record, time.monotonic())
        if held is not None and _generation(held[0]) != _generation(record):
            model_epochs.moved()

    def await_definition(self, org_id: str | None, key: ReplicaKey, wanted: str | None) -> None:
        """Convergence found that the standing replica cannot answer the model any more (a
        column was added or retyped): until a build of the definition ``wanted`` completes, a
        read treats the table as having no replica. None: the standing replica serves."""
        with self._guard:
            if wanted is None:
                moved = self._awaited.pop((org_id, key), None) is not None
            else:
                moved = self._awaited.get((org_id, key)) != wanted
                self._awaited[(org_id, key)] = wanted
        if moved:
            model_epochs.moved()  # REQ-2404: a kept read of the replica decided it serves

    def serves(self, org_id: str | None, key: ReplicaKey, record: ReplicaRecord | None) -> bool:
        """Whether the replica ``record`` describes can answer the model this process has
        loaded: it is not waiting for a definition, or the record is of that definition."""
        with self._guard:
            wanted = self._awaited.get((org_id, key))
        return wanted is None or (record is not None and record.definition_hash == wanted)

    def forget(self, org_id: str | None) -> None:
        """Drop every copy held for ``org_id`` (REQ-826): the replica-state stamp moved — a busy
        table was promoted or demoted, or a promoted table's first replica completed — so the
        next read of each replica re-reads its record rather than trust a copy taken before."""
        with self._guard:
            for scoped in [s for s in self._records if s[0] == org_id]:
                del self._records[scoped]

    def lock(self, org_id: str | None, key: ReplicaKey) -> CrossLoopLock:
        """The lock one replica's re-read and build request are made under, across the request
        threads of this process."""
        with self._guard:
            return self._locks.setdefault((org_id, key), CrossLoopLock())


def _generation(record: ReplicaRecord | None) -> tuple[Any, ...]:
    """What a read of the replica is answered from and reckons its freshness by: the build that
    made the copy, where it is, and when the copy was last found current."""
    if record is None:
        return ()
    return (record.completed_at, record.built_store, record.current_at)


_ATTR = "_req_1915_replica_state_view"


def view_for(state: Any) -> ReplicaStateView:
    """The view bound to this ``state`` instance, created on first use — per instance, never a
    module-global, so two unrelated states (two tests, two processes) share nothing."""
    view = getattr(state, _ATTR, None)
    if view is None:
        view = ReplicaStateView()
        setattr(state, _ATTR, view)
    return view
