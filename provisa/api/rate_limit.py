# Copyright (c) 2026 Kenneth Stott
# Canary: 97307b45-7cf2-4a2b-96ee-ac58841da6db
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""Redis-backed rate limiting (REQ-369–371).

A role's requests a second are counted in each worker's memory and saved to Redis in the
background (:class:`RequestRates`, REQ-2404 as amended 2026-12-14). Two other primitives, both
backed by Redis so state is shared across stateless Provisa instances (REQ-371):

- ``allow(key, limit, window_s)`` — sliding-window request counter (req/sec, NL req/min).
  Returns ``(allowed, retry_after_seconds)``.
- ``acquire(key, limit)`` / ``release(key)`` — concurrency gauge for long-lived streams
  (SSE subscriptions, Arrow Flight streams).

When no Redis URL is configured the limiter degrades to a no-op (everything allowed):
distributed rate limiting is not possible without shared state, and in-process counters
would be wrong across instances.
"""

from __future__ import annotations

# Requirements: REQ-369, REQ-370, REQ-371, REQ-2404

import asyncio
import logging
import os
import time
import uuid
from typing import Any, Protocol, cast

log = logging.getLogger(__name__)


class _RedisClient(Protocol):
    """The async Redis commands used by the limiter (redis.asyncio compatible)."""

    async def zremrangebyscore(self, key: str, min: float, max: float) -> int: ...
    async def zcard(self, key: str) -> int: ...
    async def zrange(self, key: str, start: int, end: int, *, withscores: bool = ...) -> list: ...
    async def zadd(self, key: str, mapping: dict[str, float]) -> int: ...
    async def expire(self, key: str, seconds: int) -> bool: ...
    async def incr(self, key: str) -> int: ...
    async def decr(self, key: str) -> int: ...
    async def set(self, key: str, value: Any) -> Any: ...


class RateLimiter(Protocol):
    async def allow(self, key: str, limit: int, window_s: float) -> tuple[bool, float]: ...
    async def acquire(self, key: str, limit: int) -> bool: ...
    async def release(self, key: str) -> None: ...


class NoopRateLimiter:  # REQ-371
    """Allows everything — used when Redis is not configured."""

    async def allow(self, key: str, limit: int, window_s: float) -> tuple[bool, float]:
        return True, 0.0

    async def acquire(self, key: str, limit: int) -> bool:
        return True

    async def release(self, key: str) -> None:
        return None


class RedisRateLimiter:  # REQ-369, REQ-371
    """Sliding-window + concurrency limiter over Redis.

    The redis client is injected so the implementation is testable without a server.
    """

    def __init__(self, redis: _RedisClient, *, now=time.time) -> None:
        self._redis = redis
        self._now = now

    async def allow(self, key: str, limit: int, window_s: float) -> tuple[bool, float]:
        """Sliding-window counter keyed on a Redis sorted set of request timestamps."""
        if limit is None or limit <= 0:
            return True, 0.0
        now = self._now()
        cutoff = now - window_s
        r = self._redis
        # Drop entries outside the window, count the rest.
        await r.zremrangebyscore(key, 0, cutoff)
        count = await r.zcard(key)
        if count >= limit:
            # Retry after the oldest in-window entry expires.
            oldest = await r.zrange(key, 0, 0, withscores=True)
            retry_after = window_s
            if oldest:
                _member, score = oldest[0]
                retry_after = max(0.0, (score + window_s) - now)
            return False, retry_after
        # Admit: record this request. Member is unique per call.
        await r.zadd(key, {f"{now}:{count}": now})
        await r.expire(key, int(window_s) + 1)
        return True, 0.0

    async def acquire(self, key: str, limit: int) -> bool:
        """Increment a concurrency gauge; reject (and roll back) if over the limit."""
        if limit is None or limit <= 0:
            return True
        r = self._redis
        current = await r.incr(key)
        # Safety TTL so a missed release cannot wedge the gauge permanently.
        await r.expire(key, 3600)
        if current > limit:
            await r.decr(key)
            return False
        return True

    async def release(self, key: str) -> None:
        r = self._redis
        current = await r.decr(key)
        if current < 0:
            # Never let the gauge go negative.
            await r.set(key, 0)


#: How often a worker gives the shared store the requests it admitted, and learns the others'.
SAVE_S = 0.2


class RequestRates:  # REQ-369, REQ-2404
    """Each role's requests a second, counted in this worker's memory and saved in the background.

    REQ-2404 (amended 2026-12-14): the hot path only checks state held in memory, and a requests a
    second limit may be approximate. The count (``provisa._encoders.http_graphql.Rates``) is one
    for both paths that serve a request: the middleware's (``rate_limit_middleware``) and the
    compiled adapter's, which is given the same one (``provisa/api/http_graphql.py``). Every
    :data:`SAVE_S` the requests admitted here are added to the bucket's sorted set in the shared
    store, as the sliding window has always held them (REQ-371), and what every worker admitted
    within the window comes back: what other workers admitted is known as of the last save."""

    def __init__(self, redis: _RedisClient, *, tag: str) -> None:
        from provisa._encoders.http_graphql import Rates

        self.rates = Rates()
        self._redis = redis
        # Names this worker's requests in the shared sets apart from every other worker's.
        self._tag = tag

    def allow(self, key: str, limit: int, window_s: float) -> tuple[bool, float]:
        """Admit one request of ``key``: whether it is, and when it is not, the seconds until
        there is room."""
        return self.rates.allow(key, limit, window_s)

    async def save(self) -> None:
        """Give the shared store the requests admitted here since the last save, and learn what
        every worker admitted."""
        r = self._redis
        for key, window_s, stamps in self.rates.take():
            if stamps:
                await r.zadd(key, {f"{at}:{self._tag}:{n}": at for n, at in enumerate(stamps)})
                await r.expire(key, int(window_s) + 1)
            now = time.time()
            await r.zremrangebyscore(key, 0, now - window_s)
            total = await r.zcard(key)
            oldest = await r.zrange(key, 0, 0, withscores=True)
            self.rates.settle(key, total, oldest[0][1] if oldest else None)

    async def keep(self) -> None:
        """Save every :data:`SAVE_S` until cancelled."""
        while True:
            await asyncio.sleep(SAVE_S)
            try:
                await self.save()
            except Exception:
                # REQ-2404 (amended 2026-12-14): a request never waits for the save. With the
                # shared store out of reach each worker keeps limiting on its own count, and says so.
                log.exception("requests a second were not saved to the shared store")


def build_request_rates(redis_url: str | None) -> RequestRates:  # REQ-369, REQ-2404
    """The worker's count of each role's requests, saved to the Redis at ``redis_url``, or the
    embedded one (REQ-829), as :func:`build_rate_limiter` builds its client."""
    from provisa.core.redis_factory import make_redis

    client = make_redis(redis_url, decode_responses=True)
    return RequestRates(cast(_RedisClient, client), tag=f"{os.getpid()}-{uuid.uuid4().hex[:8]}")


def build_rate_limiter(redis_url: str | None) -> RateLimiter:  # REQ-369, REQ-371, REQ-829
    """Construct a RedisRateLimiter over real Redis, or embedded fakeredis when no
    URL is configured (REQ-829) so desktop exercises the same limiter code path as
    production. Redis construction failures propagate — silently degrading to a no-op
    limiter would disable rate limiting without any signal."""
    from provisa.core.redis_factory import make_redis

    client = make_redis(redis_url, decode_responses=True)
    return RedisRateLimiter(cast(_RedisClient, client))
