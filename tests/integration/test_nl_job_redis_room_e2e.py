# Copyright (c) 2026 Kenneth Stott
# Canary: 5b0e9d72-41c6-4f3a-8d15-e7a2c96f0b84
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2399: natural-language job records never use up the headroom rate limits and permits need.

The stack's own Redis with its maxmemory lowered for the test (the fixture of
test_redis_cache_headroom_e2e.py). A job record is not a cache entry: it has no answer to fall back
on, so one Redis has no room for fails its job by name, and a Redis the cache filled still takes
jobs.
"""

# Requirements: REQ-2399, REQ-354, REQ-369, REQ-1909

from __future__ import annotations

import json

import pytest
from redis.exceptions import OutOfMemoryError

from provisa.api.errors import ApiError
from provisa.nl.job import BranchResult, NlJob, RedisJobStore
from tests.integration.test_redis_cache_headroom_e2e import (  # noqa: F401 -- server is a fixture
    _PREFIX,
    MI,
    _fill,
    _url,
    server,
)

pytestmark = [pytest.mark.integration, pytest.mark.asyncio(loop_scope="session")]

_TARGETS = ("cypher", "graphql", "sql", "grpc", "jsonapi", "openapi")


def _job(name: str) -> NlJob:
    return NlJob(job_id=f"{_PREFIX}:{name}", nl_query="orders by region", role="analyst")


def _answer(size: int) -> BranchResult:
    return BranchResult(query="SELECT 1", result={"columns": ["c"], "rows": [{"c": "x" * size}]})


async def _fill_with_jobs(store: RedisJobStore, server) -> list[str]:  # noqa: F811
    """Finished jobs until Redis takes no more of them, in ever smaller ones. The ids it refused."""
    whole = server.info("memory")["maxmemory"]
    refused = []
    for size, count in ((MI, 2 * whole // MI), (64 * 1024, 64), (1024, 128), (64, 64)):
        for i in range(count):
            job = _job(f"{size}:{i}")
            try:
                await store.put(job)
                await store.update_branch(job.job_id, "sql", _answer(size))
            except (ApiError, OutOfMemoryError):
                refused.append(job.job_id)
    return refused


def _write_past_the_jobs_line(store: RedisJobStore, server) -> None:  # noqa: F811
    """Other small writes, until Redis is half way from the jobs' line to its maxmemory.

    Redis counts its client buffers as used, and the fill leaves 1.3 MB of them on the store's
    connection: it is closed first, so what is measured here stays used. Measured, not a count of
    writes: near an empty Redis 2.4 MB is free past the line, and a 64 KiB value takes 80 KiB."""
    store._redis.client().connection_pool.disconnect()
    maxmemory = server.info("memory")["maxmemory"]
    half_way = maxmemory - maxmemory // 10 // 4
    written = 0
    while server.info("memory")["used_memory"] < half_way:
        server.set(f"{_PREFIX}:other:{written}", b"x" * (64 * 1024))
        written += 1


async def test_a_redis_filled_by_jobs_still_takes_rate_limits_and_permits(server):  # noqa: F811
    from provisa.api.rate_limit import build_rate_limiter
    from provisa.federation.live_concurrency import LivePermitStore

    store = RedisJobStore(_url())
    assert await _fill_with_jobs(store, server)

    # Writes as many and as large as the headroom is kept for: half of it is still free.
    memory = server.info("memory")
    headroom = memory["maxmemory"] // 10
    assert memory["maxmemory"] - memory["used_memory"] > headroom * 4 // 10

    limiter = build_rate_limiter(_url())
    answers = [await limiter.allow(f"rl:{_PREFIX}", 2, 60.0) for _ in range(3)]
    assert [allowed for allowed, _ in answers] == [True, True, False]
    assert await limiter.acquire(f"gauge:{_PREFIX}", 1) is True

    permits = LivePermitStore(_url())
    key = LivePermitStore.key(_PREFIX, "src")
    token = permits.try_acquire(key, 1)
    assert token is not None
    permits.release(key, token)


async def test_a_job_with_no_room_for_its_result_fails_by_name(server, monkeypatch):  # noqa: F811
    from provisa.api.rest import nl_router

    store = RedisJobStore(_url())
    job = _job("large")
    await store.put(job)
    await store.set_state(job.job_id, "running")
    await store.update_branch(job.job_id, "graphql", _answer(1024))
    with pytest.raises(ApiError) as refused:
        await store.update_branch(job.job_id, "sql", _answer(server.info("memory")["maxmemory"]))
    assert refused.value.status_code == 503 and refused.value.code == "nl.job_not_kept"

    # What the client polling the job, and the one streaming it, is told.
    kept = await store.get(job.job_id)
    assert kept is not None and kept.state == "failed"
    assert {t: b.error for t, b in kept.branches.items()} == dict.fromkeys(
        _TARGETS, refused.value.detail
    )
    monkeypatch.setattr(nl_router, "_job_store", store)
    events = [e async for e in nl_router._sse_generator(job.job_id)]
    assert len(events) == len(_TARGETS) + 1
    assert all("Redis has no room" in e for e in events[:-1])
    assert json.loads(events[-1].split("data: ")[1]) == {"state": "failed"}


async def test_a_job_refused_for_room_is_refused_when_it_is_submitted(server):  # noqa: F811
    store = RedisJobStore(_url())
    await _fill_with_jobs(store, server)
    _write_past_the_jobs_line(store, server)
    with pytest.raises(ApiError) as refused:
        await store.put(NlJob(job_id=f"{_PREFIX}:late", nl_query="x" * 64 * 1024, role="analyst"))
    assert refused.value.code == "nl.job_not_kept"
    assert await store.get(f"{_PREFIX}:late") is None


async def test_a_redis_filled_by_the_cache_still_takes_jobs(server):  # noqa: F811
    from provisa.cache.store import RedisCacheStore

    cache = RedisCacheStore(_url())
    try:
        await _fill(cache, server)
    finally:
        await cache.close()
    store = RedisJobStore(_url())
    job = _job("after-the-cache")
    await store.put(job)
    await store.update_branch(job.job_id, "sql", _answer(128 * 1024))
    await store.set_state(job.job_id, "complete")
    kept = await store.get(job.job_id)
    assert kept is not None and kept.state == "complete"
    assert kept.branches["sql"].error is None
