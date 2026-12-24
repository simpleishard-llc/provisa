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
from unittest.mock import patch

import pytest
import redis

from tests.integration.test_graphql_response_cache_hit import _with_provisa_directives
from tests.timed_answers import untimed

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


def _write_into_the_headroom(server) -> None:
    """2 MiB of it, in small writes like those it is kept for: nothing of the cache fits now."""
    for i in range(32):
        server.set(f"{_PREFIX}:other:{i}", b"x" * (64 * 1024))


async def test_a_redis_filled_by_the_cache_still_takes_rate_limits_and_permits(server):
    from provisa.api.rate_limit import build_rate_limiter
    from provisa.cache.store import RedisCacheStore
    from provisa.federation.live_concurrency import LivePermitStore

    store = RedisCacheStore(_url())
    try:
        await _fill(store, server)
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

        # The cache did fill it: to the line, and no further.
        memory = server.info("memory")
        line = memory["maxmemory"] * 90 // 100
        assert line - 2 * MI < memory["used_memory"] < line + MI
    finally:
        await store.close()


async def test_every_cache_write_is_skipped_and_counted_once_redis_is_at_the_line(server):
    """The entry, its encoded response, the parts of an answer, hot rows and a persisted query."""
    from provisa.apq.cache import RedisAPQCache
    from provisa.cache import hot_tables, room
    from provisa.cache.middleware import check_cache
    from provisa.cache.parts import Keep, ListRoot, PartsStore
    from provisa.cache.store import RedisCacheStore

    async def rows():
        for i in range(5):
            yield b'{"id":%d}' % i

    store = RedisCacheStore(_url())
    manager = hot_tables.HotTableManager(_url(), auto_threshold=100, max_rows=100)
    apq = RedisAPQCache(_url(), ttl=60)
    try:
        assert await store.set("held", b"rows", 600, tenant_id=_PREFIX) is True
        hit = await check_cache(store, "held", _PREFIX)
        assert hit is not None
        with patch.object(hot_tables, "_scope_parts", lambda: (_PREFIX, 1)):
            reading = await manager.reading(7)
        await _fill(store, server)
        _write_into_the_headroom(server)
        before = await room.skipped(await store.client())

        assert await store.set("late", b"rows", 600, tenant_id=_PREFIX) is False
        assert await store.get("late", tenant_id=_PREFIX) is None
        assert await store.set_encoded(hit, "json", b"[]") is False

        parts = await PartsStore.open(store, _PREFIX)
        landing = await parts.land([ListRoot("orders", rows())])
        assert not landing.complete
        body = b"".join([chunk async for chunk in landing.body()])
        assert body == b'{"data":{"orders":[' + b",".join([r async for r in rows()]) + b"]}}"
        assert await landing.finish(Keep(key="answer:k", ttl=60)) is False

        with patch.object(hot_tables, "_scope_parts", lambda: (_PREFIX, 1)):
            await manager._store_rows(7, "regions", [{"id": 1}], "id", "pg", "public", {}, reading)
            assert manager.is_hot(7)  # in this process, without a blob
            assert await manager.get_rows(7) == [{"id": 1}]
            # REQ-231: nor is there room for the write mark of a table not held before.
            assert await manager.reading(8) is None
        assert list(server.scan_iter(match=f"{hot_tables.HOT_PREFIX}{_PREFIX}*")) == []

        await apq.set("hash", "{ orders { id } }", tenant_id=_PREFIX)
        assert await apq.get("hash", tenant_id=_PREFIX) is None

        assert await room.skipped(await store.client()) == before + 6
        # What was cached before is still served.
        assert (await store.get("held", tenant_id=_PREFIX)).data == b"rows"
    finally:
        await manager.close()
        await apq.close()
        await store.close()


async def test_a_query_past_the_line_is_answered_uncached_under_its_role_s_limit(
    server, monkeypatch
):
    import httpx
    from fastapi import FastAPI

    from provisa.api.admin.schema_query import Query
    from provisa.api.data.endpoint import router as data_router
    from provisa.api.middleware.rate_limit_middleware import RateLimitMiddleware
    from provisa.api.rate_limit import RequestRates
    from provisa.cache.store import RedisCacheStore
    from provisa.core.redis_factory import make_redis
    from tests.integration.test_client_access_integration import _make_app_state_with_orders
    from tests.unit.gate_identity import grant

    state = _with_provisa_directives(_make_app_state_with_orders())
    store = RedisCacheStore(_url())
    state.response_cache_store = store
    state.roles["admin"]["rate_limit"] = {"requests_per_second": 2}
    # REQ-2404: counted in the worker's memory, saved to this Redis in the background.
    state.request_rates = RequestRates(make_redis(_url(), decode_responses=True), tag="headroom")

    app = FastAPI()
    app.include_router(data_router)
    limited = RateLimitMiddleware(app)

    async def signed_in(scope, receive, send):
        """What the auth middleware binds on a request."""
        scope.setdefault("state", {}).update(role="admin", active_org_id=_ORG)
        await limited(scope, receive, send)

    query = {"query": "query @cached { orders { id region amount } }", "role": "admin"}
    try:
        await _fill(store, server)
        _write_into_the_headroom(server)
        served = state.roles
        info, _ = grant(monkeypatch, "observability", state=state)
        state.roles = {**served, **state.roles}
        with patch("provisa.api.app.state", state):
            before = await Query().cache_stats(info)
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=signed_in),
                base_url="http://test",
                headers={"X-Provisa-Role": "admin"},
            ) as client:
                answers = [await client.post("/data/graphql", json=query) for _ in range(3)]
            after = await Query().cache_stats(info)
        assert [a.status_code for a in answers] == [200, 200, 429]
        for answer in answers[:2]:
            assert answer.headers["X-Provisa-Cache"] == "MISS"
            assert untimed(answer.json()) == {
                "data": {"orders": [{"id": 1, "region": "us-east", "amount": 9.99}]}
            }
        assert state.source_pools.execute.await_count == 2  # neither was kept
        assert after.skipped_writes >= before.skipped_writes + 2
    finally:
        await store.close()
