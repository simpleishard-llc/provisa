# Copyright (c) 2026 Kenneth Stott
# Canary: bbf9933b-f438-4af0-b016-f2af80eb72a7
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Per-key locks for row-level materialize (REQ-1865, design doc section 4).

``land_lock`` (``provisa/events/land_lock.py``) is keyed per physical NODE (one lock for the whole
table) — correct for a whole-table REPLACE but wrong-grained for a row cache: locking the entire
table for every single-row fetch would serialize unrelated point lookups against millions of
independent rows, destroying exactly the concurrency a row-level cache exists to provide.

This module locks per ``(node, pk_tuple)`` instead. Two concurrent callers needing the SAME key
serialize (the second, after acquiring, is expected to re-check ``_row_expires_at`` and skip its
own fetch when the first already refreshed it — that re-check lives in ``ensure_rows_resident``,
not here). Two callers needing DISJOINT keys never contend.

The design doc explicitly flags this dict as unbounded by construction (up to one entry per row
ever requested) and asks the implementer to close that gap rather than leave it open. This module
closes it with a refcounted wrapper: acquiring increments a shared entry's holder/waiter count
before awaiting the underlying ``asyncio.Lock``, and releasing decrements it and deletes the dict
entry the instant the count reaches zero -- there is no window where a dict entry outlives every
holder AND waiter of it, so the registry never grows past the number of keys CURRENTLY contended,
regardless of how many distinct keys have ever been requested over the process's lifetime.

The SAME lock (by the SAME (node, pk_tuple) key) must be used by every caller that can touch a
row-materialized key: a query-driven fetch (``ensure_rows_resident``), the CDC-triggered background
refresh (section 5/6b), and the reaper sweep (section 6c) -- one registry, three callers, never
racing each other on one key."""

from __future__ import annotations

import threading
from typing import Any

from provisa.core import request_deadline
from provisa.core.connection_loop import CrossLoopLock


class _RefcountedLock:
    __slots__ = ("lock", "refcount")

    def __init__(self) -> None:
        self.lock = CrossLoopLock()
        self.refcount = 0


# REQ-1882 (amended 2026-09-29): row fetches run on pgwire/Bolt/Flight connection-thread loops as
# well as the process loop, so the per-key lock works across loops and threads, and the registry's
# lookup/insert/refcount bookkeeping is guarded by a thread lock rather than relying on one loop's
# cooperative scheduling.
_locks: dict[tuple[str, tuple[Any, ...]], _RefcountedLock] = {}
_registry_lock = threading.Lock()


class _RowLockHandle:
    """An async context manager for one ``(node, pk_tuple)`` key. Not itself an ``asyncio.Lock`` --
    a thin handle so acquire/release can maintain the shared entry's refcount and evict it. Safe to
    construct repeatedly for the same key (each construction is a fresh acquire attempt); never
    share one handle instance across two concurrent ``async with`` blocks."""

    __slots__ = ("_key", "_entry", "_locked")

    def __init__(self, key: tuple[str, tuple[Any, ...]]) -> None:
        self._key = key
        self._entry: _RefcountedLock | None = None
        self._locked = False

    async def __aenter__(self) -> "_RowLockHandle":
        # Lookup/insert and the refcount bump happen under the registry lock, so two concurrent
        # callers for the same key — on any loop or thread — see and share the SAME entry.
        # REQ-1905: the share is taken, and given back, where the deadline does not interrupt.
        shield = request_deadline.shielded()
        try:
            with shield.lock:
                shield.settle()
                entry = self._entry = self._share()
            await entry.lock.acquire()
            self._locked = True
        except BaseException:
            # Cancelled while waiting: this caller never held the lock, so its refcount share is
            # returned here or the entry could never be evicted.
            self._leave()
            raise
        return self

    def _share(self) -> _RefcountedLock:
        with _registry_lock:
            entry = _locks.get(self._key)
            if entry is None:
                entry = _RefcountedLock()
                _locks[self._key] = entry
            entry.refcount += 1
            return entry

    def _give_back(self, entry: _RefcountedLock) -> None:
        # Same registry lock as _share, so the decrement-and-evict can't race a concurrent
        # acquire that just bumped (or freshly created) this key's entry.
        with _registry_lock:
            entry.refcount -= 1
            if entry.refcount == 0 and _locks.get(self._key) is entry:
                del _locks[self._key]
        self._entry = None

    async def __aexit__(self, *exc_info: object) -> bool:
        self._leave()
        return False

    def __del__(self) -> None:
        # A request ended in the door of the block drops the handle with the lock still its own.
        self._leave()

    def _leave(self) -> None:
        """Give back what this handle has: the lock, and its share of the entry."""
        shield = request_deadline.shielded()
        with shield.lock:
            shield.settle()
            entry = self._entry
            if entry is None:
                return
            if self._locked:
                self._locked = False
                entry.lock.release()
            self._give_back(entry)


def row_lock(node: str, pk_values: tuple[Any, ...]) -> _RowLockHandle:
    """The lock for one row-materialized key: ``node`` is the table's event-graph node
    (``events.nodes.source_node``, the SAME string ``land_lock``'s own callers use), ``pk_values`` the row's PK column values in a
    fixed order. Use as ``async with row_lock(node, pk_values): ...``."""
    return _RowLockHandle((node, pk_values))


def _registry_size() -> int:
    """Test/diagnostic hook: the number of currently-contended keys (never every key ever
    requested) — asserts the bounded-eviction property."""
    return len(_locks)
