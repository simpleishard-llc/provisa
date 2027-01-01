# Copyright (c) 2026 Kenneth Stott
# Canary: f1fbf702-2ea0-4881-9caf-19131d4b54ec
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-354: the stream of a question's answer ends when the answer does, not after a minute."""

from __future__ import annotations

import asyncio
import contextlib
import json

from provisa.api.rest import nl_router
from provisa.nl.job import BranchResult, InMemoryJobStore, NlJob


async def test_an_answer_that_takes_over_a_minute_is_streamed(monkeypatch):
    store = InMemoryJobStore()
    await store.put(NlJob(job_id="slow", nl_query="q", role="analyst"))
    await store.set_state("slow", "running")
    waited = 0.0

    async def _sleep(seconds: float) -> None:
        nonlocal waited
        waited += seconds
        if waited >= 90:
            await store.update_branch("slow", "sql", BranchResult(query="SELECT 1"))
            await store.set_state("slow", "complete")

    monkeypatch.setattr(nl_router, "_job_store", store)
    monkeypatch.setattr(nl_router.asyncio, "sleep", _sleep)
    events = [e async for e in nl_router._sse_generator("slow")]
    assert [e.split("\n")[0] for e in events] == ["event: branch", "event: done"]
    assert json.loads(events[0].split("data: ")[1])["query"] == "SELECT 1"


async def _running(monkeypatch) -> InMemoryJobStore:
    store = InMemoryJobStore()
    await store.put(NlJob(job_id="job", nl_query="q", role="analyst"))
    await store.set_state("job", "running")
    monkeypatch.setattr(nl_router, "_job_store", store)
    return store


async def test_a_job_its_worker_stops_ends_the_stream(monkeypatch):
    await _running(monkeypatch)
    started = asyncio.Event()

    async def _never_ends(*_args, **_kwargs) -> None:
        started.set()
        await asyncio.Event().wait()

    monkeypatch.setattr("provisa.nl.runner.run_nl_job", _never_ends)
    job = asyncio.create_task(
        nl_router._run_job("job", "q", "analyst", None, None, True, None, None)  # type: ignore[arg-type]
    )
    await started.wait()
    job.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await job
    events = [e async for e in nl_router._sse_generator("job")]
    assert events == ['event: done\ndata: {"state": "failed"}\n\n']


async def test_a_record_that_is_gone_ends_the_stream(monkeypatch):
    store = await _running(monkeypatch)
    real_sleep = asyncio.sleep

    async def _expires(_seconds: float) -> None:
        store._jobs.clear()
        await real_sleep(0)

    monkeypatch.setattr(nl_router.asyncio, "sleep", _expires)
    events = [e async for e in nl_router._sse_generator("job")]
    assert len(events) == 1 and events[0].startswith("event: error") and "not found" in events[0]


async def test_a_closed_browser_ends_the_polling(monkeypatch):
    """As the server runs it: the connection is told closed while nothing is being sent."""
    store = await _running(monkeypatch)
    polls = 0
    get = store.get

    async def _counted(job_id: str) -> NlJob | None:
        nonlocal polls
        polls += 1
        return await get(job_id)

    monkeypatch.setattr(store, "get", _counted)
    response = await nl_router.stream_nl_result("job")

    async def _receive() -> dict:
        while polls == 0:
            await asyncio.sleep(0.01)
        return {"type": "http.disconnect"}

    async def _send(_message: dict) -> None:
        pass

    scope = {"type": "http", "asgi": {"version": "3.0", "spec_version": "2.3"}}
    await asyncio.wait_for(response(scope, _receive, _send), timeout=10)  # type: ignore[arg-type]
    seen = polls
    await asyncio.sleep(0.7)
    assert polls == seen
