# Copyright (c) 2026 Kenneth Stott
# Canary: c84f1a36-7d29-4be0-9a53-06f7d1e8b2c5
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2399: natural-language job records stop half way into the headroom cache writes leave free;
a record with no room fails its job by name. The same against a real Redis:
tests/integration/test_nl_job_redis_room_e2e.py."""

# Requirements: REQ-2399, REQ-354

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import OutOfMemoryError

from provisa.nl import job as nl_job
from provisa.nl.job import BranchResult, NlJob, NlJobNotKept, RedisJobStore
from tests.unit.test_cache_room import _Server


def _store(server: Any) -> RedisJobStore:
    store = RedisJobStore(None)
    store._redis = server
    return store


def _job(query: str = "count orders") -> NlJob:
    return NlJob(job_id="j", nl_query=query, role="analyst")


async def test_jobs_stop_half_way_into_the_headroom(monkeypatch):
    server = _Server(maxmemory=1000, used=300)
    assert await nl_job._room(server) == 650  # the headroom is 100, half of it kept free
    monkeypatch.setenv("PROVISA_REDIS_HEADROOM_PERCENT", "50")
    assert await nl_job._room(server) == 450


async def test_a_redis_with_no_maxmemory_and_the_embedded_one_take_every_job():
    assert await nl_job._room(_Server(maxmemory=0, used=10**12)) is None
    store = RedisJobStore(None)
    assert await nl_job._room(store._redis) is None


async def test_a_job_with_no_room_is_refused_and_nothing_is_written():
    server = _Server(maxmemory=100_000, used=0)
    store = _store(server)
    with pytest.raises(NlJobNotKept) as refused:
        await store.put(_job("x" * 50_000))  # 100,000 as it arrives
    assert refused.value.status_code == 503 and refused.value.code == "nl.job_not_kept"
    assert await store.get("j") is None
    assert nl_job._in_flight == 0
    await store.put(_job("x" * 40_000))
    assert await store.get("j") is not None


async def test_jobs_in_flight_count_as_used(monkeypatch):
    monkeypatch.setattr(nl_job, "_in_flight", 30_000)
    with pytest.raises(NlJobNotKept):
        await _store(_Server(maxmemory=100_000)).put(_job("x" * 20_000))
    assert nl_job._in_flight == 30_000


async def test_a_result_with_no_room_fails_the_job_on_every_branch():
    server = _Server(maxmemory=100_000)
    store = _store(server)
    await store.put(_job())
    await store.set_state("j", "running")
    await store.update_branch("j", "graphql", BranchResult(query="{ a }", result="kept"))
    with pytest.raises(NlJobNotKept) as refused:
        await store.update_branch("j", "sql", BranchResult(query="q", result="x" * 60_000))
    await store.set_state("j", "failed")  # what its runner does with the refusal
    kept = await store.get("j")
    assert kept is not None and kept.state == "failed"
    assert set(kept.branches) == {"cypher", "graphql", "sql", "grpc", "jsonapi", "openapi"}
    for branch in kept.branches.values():
        assert (branch.query, branch.result) == (None, None)
        assert branch.error == refused.value.detail


@pytest.mark.parametrize(
    ("raised", "expected"),
    [
        (OutOfMemoryError("command not allowed when used memory > 'maxmemory'."), NlJobNotKept),
        (RedisConnectionError("gone"), RedisConnectionError),
    ],
)
async def test_only_redis_s_own_refusal_for_memory_is_no_room(raised, expected, monkeypatch):
    server = _Server(maxmemory=100_000)
    store = _store(server)

    async def _refuse(*_args: Any) -> None:
        raise raised

    monkeypatch.setattr(store, "_write", _refuse)
    with pytest.raises(expected):
        await store.put(_job())
    assert nl_job._in_flight == 0


async def test_a_submitted_job_with_no_room_answers_503_and_never_runs(monkeypatch):
    import provisa.api.app as app_mod
    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient

    from provisa.api.rest import nl_router

    async def _never(*_args: Any) -> None:
        raise AssertionError("a job that was not kept ran")

    monkeypatch.setattr(nl_router, "_job_store", _store(_Server(maxmemory=1000, used=1000)))
    monkeypatch.setattr(nl_router, "_run_job", _never)
    role = {"id": "analyst", "capabilities": [], "domain_access": ["*"], "relationship_guard": True}
    state = SimpleNamespace(
        rate_limiter=None,
        config=None,
        security_high=False,
        auth_middleware_active=False,
        roles={"analyst": role},
    )
    monkeypatch.setattr(app_mod, "state", state, raising=False)
    app = FastAPI()
    app.include_router(nl_router.router)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        answer = await client.post("/query/nl", json={"q": "count orders", "role": "analyst"})
    assert answer.status_code == 503
    assert "Redis has no room" in answer.json()["detail"]
