# Copyright (c) 2026 Kenneth Stott
# Canary: 7c0b6f52-3d1e-4a86-9f27-51c8e2ab94d3
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Room in Redis for a cache write (REQ-2399).

The response cache shares its Redis with the rate limiter and the live-read permits, whose writes a
request cannot do without: at maxmemory Redis refuses every write (``noeviction``). So every cache
write -- a response entry, an encoded response, hot rows, a batch of an answer part, a persisted
query -- is made inside :func:`claim`, which lets it through only while Redis stays
``cache.redis_headroom_percent`` short of maxmemory with it. A write with no room is skipped and
counted (``cacheStats.skippedWrites``); it never fails the request.

Writes in flight in this process count as used, so requests running together cannot each take the
same room. Other processes' writes in flight are not seen; the headroom is what takes those.
"""

# Requirements: REQ-2399

from __future__ import annotations

import logging
import threading
from contextlib import AbstractAsyncContextManager
from typing import Any

from provisa.core import request_deadline, settings_registry
from provisa.core.redis_factory import out_of_memory, redis_error

log = logging.getLogger(__name__)

# The skipped cache writes of every process on this Redis.
SKIPPED_KEY = "provisa:cache_writes_skipped"

# Redis holds a write twice while it takes it in, the command as it arrived and the value made of
# it, and both count toward maxmemory: a write has room only when both copies do.
_COPIES_ARRIVING = 2

_in_flight = 0
_in_flight_lock = threading.Lock()


async def room(redis: Any) -> int | None:
    """Bytes the cache may still take, or None when the store has no limit. Negative once the
    headroom itself is in use."""
    if redis.embedded:
        # REQ-829: the embedded store is this process's own memory; there is no Redis server
        # and so no maxmemory to read.
        return None
    info = await redis.info("memory")
    maxmemory = int(info["maxmemory"])
    if maxmemory == 0:
        return None  # Redis's own meaning of 0: no maxmemory is set
    headroom = maxmemory * settings_registry.value("cache.redis_headroom_percent") // 100
    return maxmemory - headroom - int(info["used_memory"])


def _count(size: int) -> int:
    """``size`` more bytes of writes in flight (fewer when negative); all of them now."""
    global _in_flight
    with _in_flight_lock:
        _in_flight += size
        return _in_flight


class _Claim:
    """One write's room (:func:`claim`). REQ-1905: counting it and giving it back are each a section
    the request's deadline does not interrupt. Ended in the door of its block, a claim is dropped
    with the request, and gives its room back then: an async generator would give it back only
    when its loop next ran."""

    def __init__(self, redis: Any, size: int) -> None:
        self._redis = redis
        self._size = size
        self._counted = False
        self._fits = False

    async def __aenter__(self) -> bool:
        shield = request_deadline.shielded()
        try:
            # Counted before the memory is read: of two claims at once, the later sees the earlier.
            with shield.lock:
                shield.settle()
                claimed = _count(self._size)
                self._counted = True
            left = await room(self._redis)
        except BaseException:
            self._give_back()
            raise
        self._fits = left is None or claimed * _COPIES_ARRIVING <= left
        return self._fits

    async def __aexit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, tb: object
    ) -> bool:
        self._give_back()
        refused = isinstance(exc, redis_error()) and out_of_memory(exc)
        if refused or (exc is None and not self._fits):
            await _count_skipped(self._redis, self._size)
        return refused

    def __del__(self) -> None:
        self._give_back()

    def _give_back(self) -> None:
        shield = request_deadline.shielded()
        with shield.lock:
            shield.settle()
            if self._counted:
                self._counted = False
                _count(-self._size)


def claim(redis: Any, size: int) -> AbstractAsyncContextManager[bool, bool]:
    """Room for one cache write of ``size`` bytes: yields whether there is any. The caller writes
    only when there is. A write Redis refuses for memory all the same (another process took the
    room) ends the block there, skipped like one with no room; any other error goes up."""
    return _Claim(redis, size)


async def _count_skipped(redis: Any, size: int) -> None:
    log.debug("no room in Redis for a cache write of %d bytes; skipped", size)
    try:
        await redis.incr(SKIPPED_KEY)
    except redis_error():
        # REQ-2399: a skipped cache write never fails the request, so neither does its count.
        log.warning("a skipped cache write was not counted", exc_info=True)


async def skipped(redis: Any) -> int:
    """The cache writes skipped for want of room, by every process on this Redis."""
    count = await redis.get(SKIPPED_KEY)
    return 0 if count is None else int(count)  # no key: none was ever skipped


__all__ = ["SKIPPED_KEY", "claim", "room", "skipped"]
