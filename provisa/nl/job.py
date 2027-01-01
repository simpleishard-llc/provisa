# Copyright (c) 2026 Kenneth Stott
# Canary: a72649b6-1876-4577-943f-6c7ccdedf665
# Canary: placeholder
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""NlJob dataclass and job store (Phase AV, REQ-354).

States: pending → running → complete | failed

The job store is Redis-backed when REDIS_URL is set; falls back to an
in-process dict otherwise (useful for tests and single-process dev).

A record holds the job's answers: about 125 KB for six branches of 100 ten-column rows, 12 MB for
10,000 rows, kept an hour after its last write. Its Redis also holds the rate limits and the live
permits, whose writes must succeed, so job records stop half way into the headroom cache writes
leave free (REQ-2399, ``cache.redis_headroom_percent``): a Redis the cache filled still takes jobs,
and the other half stays free whatever the jobs hold. A record with no room fails its job by name.
"""

# Requirements: REQ-354, REQ-371, REQ-2399

from __future__ import annotations


import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Literal, get_args

from provisa.agents.contract import API, QueryChoice
from provisa.api.errors import ApiError
from provisa.api.json_response import dumps, loads
from provisa.core import request_deadline, settings_registry
from provisa.core.redis_factory import out_of_memory, redis_error

NlJobState = Literal["pending", "running", "complete", "failed"]
NlTarget = Literal["cypher", "graphql", "sql", "grpc", "jsonapi", "openapi"]

_JOB_TTL = 3600  # seconds

# Redis holds a write twice while it takes it in, the command as it arrived and the value made of
# it, and both count toward maxmemory (as provisa.cache.room counts a cache write).
_COPIES_ARRIVING = 2

# The job records this process is writing now, in bytes: they count as used, so jobs written
# together cannot each take the same room.
_in_flight = 0
_in_flight_lock = threading.Lock()


class NlJobNotKept(ApiError):
    """REQ-2399: Redis has no room for a job's record, so the job fails."""

    def __init__(self, size: int) -> None:
        super().__init__(
            503,
            "nl.job_not_kept",
            f"The natural-language job failed: Redis has no room for its record of {size} bytes. "
            "Try again when earlier jobs have expired, ask for fewer rows, or raise the "
            "maxmemory of Redis.",
            size=size,
        )


async def _room(redis: Any) -> int | None:
    """Bytes job records may still take, or None when the store has no limit."""
    if redis.embedded:
        return None  # REQ-829: this process's own memory; there is no maxmemory to read
    info = await redis.info("memory")
    maxmemory = int(info["maxmemory"])
    if maxmemory == 0:
        return None  # Redis's own meaning of 0: no maxmemory is set
    headroom = maxmemory * settings_registry.value("cache.redis_headroom_percent") // 100
    return maxmemory - headroom // 2 - int(info["used_memory"])


@dataclass
class BranchResult:
    """Result for a single generation branch."""

    query: str | None = None
    result: Any = None
    error: str | None = None
    # REQ-2427: how long the query took to run, governance included and generation not, and the
    # route it was answered by (``executor.BranchRun.route``). None: it was not run.
    elapsed_ms: int | None = None
    route: str | None = None
    # REQ-2427 (5): how the answer was reached (``answered.Account.to_dict``). None: the query did
    # not run, or its language is written from another branch's query.
    how: dict | None = None

    def to_dict(self) -> dict:
        return {
            "query": self.query,
            "result": self.result,
            "error": self.error,
            "elapsed_ms": self.elapsed_ms,
            "route": self.route,
            "how": self.how,
        }


@dataclass
class NlJob:  # REQ-354
    """Represents a natural-language query job."""

    job_id: str
    nl_query: str
    role: str
    state: NlJobState = "pending"
    created_at: float = field(default_factory=time.time)
    branches: dict[NlTarget, BranchResult] = field(default_factory=dict)
    strict: QueryChoice = API  # REQ-603, REQ-1400: what its queries may use

    def to_dict(self) -> dict:
        return {
            "job_id": self.job_id,
            "nl_query": self.nl_query,
            "role": self.role,
            "state": self.state,
            "created_at": self.created_at,
            "strict": self.strict,
            "branches": {k: v.to_dict() for k, v in self.branches.items()},
        }

    @classmethod
    def from_dict(cls, d: dict) -> "NlJob":
        job = cls(
            job_id=d["job_id"],
            nl_query=d["nl_query"],
            role=d["role"],
            state=d["state"],
            created_at=d["created_at"],
            strict=d["strict"],
        )
        for k, v in d.get("branches", {}).items():
            job.branches[k] = BranchResult(  # type: ignore[index]
                query=v.get("query"),
                result=v.get("result"),
                error=v.get("error"),
                elapsed_ms=v.get("elapsed_ms"),
                route=v.get("route"),
                how=v.get("how"),
            )
        return job


def new_job_id() -> str:
    return str(uuid.uuid4())


# ---------------------------------------------------------------------------
# Job store
# ---------------------------------------------------------------------------


class InMemoryJobStore:
    """In-process job store for dev/test."""

    def __init__(self) -> None:
        self._jobs: dict[str, NlJob] = {}

    async def put(self, job: NlJob) -> None:
        self._jobs[job.job_id] = job

    async def get(self, job_id: str) -> NlJob | None:
        return self._jobs.get(job_id)

    async def update_branch(self, job_id: str, target: NlTarget, branch: BranchResult) -> None:
        job = self._jobs.get(job_id)
        if job is not None:
            job.branches[target] = branch

    async def set_state(self, job_id: str, state: NlJobState) -> None:
        job = self._jobs.get(job_id)
        if job is not None:
            job.state = state


def _count(size: int) -> int:
    """``size`` more bytes of records in flight (fewer when negative); all of them now."""
    global _in_flight
    with _in_flight_lock:
        _in_flight += size
        return _in_flight


class RedisJobStore:  # REQ-371
    """Redis-backed job store."""

    def __init__(self, redis_url: str | None) -> None:
        # REQ-829: route through the shared factory so a falsy URL yields embedded fakeredis
        # (native/desktop tier) instead of dialing a Redis server that isn't running.
        from provisa.core.redis_factory import make_redis

        self._redis = make_redis(redis_url, decode_responses=False)

    def _key(self, job_id: str) -> str:
        return f"nl:job:{job_id}"

    async def put(self, job: NlJob) -> None:
        """Keep ``job``'s record. Raises NlJobNotKept, writing nothing, when Redis has no room."""
        record = dumps(job.to_dict())
        size = len(record)
        # Counted before the memory is read: of two writes at once, the later sees the earlier.
        with request_deadline.holding(lambda: _count(size), lambda: _count(-size)) as claimed:
            left = await _room(self._redis)
            if left is not None and claimed * _COPIES_ARRIVING > left:
                raise NlJobNotKept(len(record))
            try:
                await self._write(job.job_id, record)
            except redis_error() as exc:
                if out_of_memory(exc):  # another process took the room
                    raise NlJobNotKept(len(record)) from exc
                raise

    async def _write(self, job_id: str, record: bytes) -> None:
        await self._redis.set(self._key(job_id), record, ex=_JOB_TTL)

    async def _put_or_fail(self, job: NlJob) -> None:
        """Keep a started job's record; with no room for it, the job fails by name (REQ-2399): its
        record becomes the failure alone, which every branch answers, and the refusal goes up."""
        try:
            await self.put(job)
        except NlJobNotKept as refused:
            job.state = "failed"
            job.branches = {t: BranchResult(error=refused.detail) for t in get_args(NlTarget)}
            # Written past the jobs' line: a small record in place of the one already kept.
            await self._write(job.job_id, dumps(job.to_dict()))
            raise

    async def get(self, job_id: str) -> NlJob | None:
        raw = await self._redis.get(self._key(job_id))
        if raw is None:
            return None
        return NlJob.from_dict(loads(raw))

    async def update_branch(self, job_id: str, target: NlTarget, branch: BranchResult) -> None:
        job = await self.get(job_id)
        if job is not None:
            job.branches[target] = branch
            await self._put_or_fail(job)

    async def set_state(self, job_id: str, state: NlJobState) -> None:
        job = await self.get(job_id)
        # A job that failed for room is already recorded so when its runner reports the failure.
        if job is not None and job.state != state:
            job.state = state
            await self._put_or_fail(job)


def make_job_store(redis_url: str | None = None) -> InMemoryJobStore | RedisJobStore:
    """Return Redis-backed store if URL given, else in-memory.

    REQ-829: ``PROVISA_REDIS_EMBEDDED`` forces the embedded fakeredis path (native/desktop tier),
    ignoring any configured ``REDIS_URL`` — mirrors the app-state resolution in ``app.py`` so a
    Redis server is never dialed when none is running."""
    from provisa.core import redis_location  # REQ-1913: one answer for which Redis

    if redis_location.embedded():
        return RedisJobStore(None)
    url = redis_url if redis_url else redis_location.redis_url()
    if url:
        return RedisJobStore(url)
    return InMemoryJobStore()
