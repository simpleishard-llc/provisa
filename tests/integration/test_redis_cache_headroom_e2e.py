# Copyright (c) 2026 Kenneth Stott
# Canary: 2f8e1d47-96b3-4c05-8a7e-d0c3b5f6e918
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2399: cache writes stop short of Redis's maxmemory, so a request that must write there can.

The stack's own Redis (``noeviction``), its maxmemory lowered for the test until the cache has
``_ROOM`` bytes left, then filled by the cache's own writes. Before the headroom existed those
writes took all of it, and the rate limiter and the live-read permits then failed their requests
with Redis's OOM error.
"""

# Requirements: REQ-2399, REQ-369, REQ-1909

from __future__ import annotations

import os

import pytest
import redis

_ORG = "graphql_cache_itest"

pytestmark = [
    pytest.mark.integration,
    pytest.mark.asyncio(loop_scope="session"),
    pytest.mark.deployment_org(_ORG),
]

MI = 1024**2
_ROOM = 40 * MI  # the headroom above it is then at least 4 MiB
_PREFIX = "headroom_itest"


def _url() -> str:
    return os.environ["REDIS_URL"]


@pytest.fixture
def server():
    """The stack's Redis with about ``_ROOM`` left below the default headroom of 10%. Its
    maxmemory, and what the test wrote, are put back."""
    r = redis.Redis.from_url(_url())
    was = r.info("memory")["maxmemory"]
    used = r.info("memory")["used_memory"]
    assert r.config_get("maxmemory-policy") == {"maxmemory-policy": "noeviction"}
    r.config_set("maxmemory", (used + _ROOM) * 100 // 90)
    try:
        yield r
    finally:
        r.config_set("maxmemory", was)
        for pattern in (f"*{_PREFIX}*", f"*{_ORG}*"):
            for key in r.scan_iter(match=pattern):
                r.delete(key)
        r.close()


async def _fill(store, server) -> None:
    """Cache entries written until Redis takes no more of them: past its maxmemory several times
    over, in ever smaller ones."""
    whole = server.info("memory")["maxmemory"]
    for size, count in ((MI, 2 * whole // MI), (64 * 1024, 64), (1024, 128), (64, 64)):
        for i in range(count):
            await store.set(f"{size}:{i}", b"x" * size, 600, tenant_id=_PREFIX)


async def test_a_redis_filled_by_the_cache_still_takes_rate_limits_and_permits(server):
    from provisa.api.rate_limit import build_rate_limiter
    from provisa.cache.store import RedisCacheStore
    from provisa.federation.live_concurrency import LivePermitStore

    store = RedisCacheStore(_url())
    try:
        await _fill(store, server)
        # The cache did fill it: to the line, and no further.
        memory = server.info("memory")
        line = memory["maxmemory"] * 90 // 100
        assert line - 2 * MI < memory["used_memory"] < line + MI

        limiter = build_rate_limiter(_url())
        answers = [await limiter.allow(f"rl:{_PREFIX}", 2, 60.0) for _ in range(3)]
        assert [allowed for allowed, _ in answers] == [True, True, False]
        assert await limiter.acquire(f"gauge:{_PREFIX}", 1) is True
        assert await limiter.acquire(f"gauge:{_PREFIX}", 1) is False

        permits = LivePermitStore(_url())
        key = LivePermitStore.key(_PREFIX, "src")
        token = permits.try_acquire(key, 1)
        assert token is not None
        assert permits.try_acquire(key, 1) is None
        permits.release(key, token)
        assert permits.holders(key) == 0
    finally:
        await store.close()
