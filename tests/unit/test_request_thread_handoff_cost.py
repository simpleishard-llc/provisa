# Copyright (c) 2026 Kenneth Stott
# Canary: 2caaa001-6b2c-4435-928d-38b1f9a84ae4
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The request-thread hand-off costs the accepting loop one wake per small request (REQ-1882
amended 2026-12-11: cut the hand-off, keep the threads; REQ-2403).

A small request with a complete response is handed to its request thread once and comes back once:
the thread's outcome wakes the accepting loop a single time, and the accepting loop then writes the
held response itself. No coroutine is relayed across threads for it, and the accepting loop creates
one task per request (the client watch), not one per relay."""

# Requirements: REQ-1882, REQ-2403

from __future__ import annotations

import asyncio
import threading

import pytest

from provisa.core.request_thread import RequestThreadMiddleware, RequestThreadPool

_START = {"type": "http.response.start", "status": 200, "headers": [(b"content-length", b"2")]}
_BODY = {"type": "http.response.body", "body": b"{}"}


class _CountingLoop:
    """An accepting loop on its own thread that counts cross-thread wakes and the tasks made on
    it while a request is in flight."""

    def __init__(self) -> None:
        self.loop = asyncio.new_event_loop()
        self.wakes = 0
        self.tasks = 0
        real_wake = self.loop.call_soon_threadsafe

        def wake(*args, **kwargs):
            self.wakes += 1
            return real_wake(*args, **kwargs)

        self.loop.call_soon_threadsafe = wake  # type: ignore[method-assign]

        def factory(loop, coro, **kwargs):
            self.tasks += 1
            return asyncio.Task(coro, loop=loop, **kwargs)

        self.loop.set_task_factory(factory)
        self.thread = threading.Thread(target=self.loop.run_forever, daemon=True)
        self.thread.start()

    def serve(self, middleware, app_body: bytes = b"x" * 20) -> list[dict]:
        sent: list[dict] = []

        async def one() -> None:
            body = [{"type": "http.request", "body": app_body, "more_body": False}]
            gone = asyncio.get_running_loop().create_future()

            async def receive():
                if body:
                    return body.pop()
                return await gone

            async def send(message):
                sent.append(message)
                if message["type"] == "http.response.body" and not message.get("more_body"):
                    if not gone.done():
                        gone.set_result({"type": "http.disconnect"})

            scope = {
                "type": "http",
                "method": "POST",
                "path": "/data/graphql",
                "headers": [(b"content-length", str(len(app_body)).encode())],
            }
            await middleware(scope, receive, send)

        # Started from this (the test's) thread: run_coroutine_threadsafe's own wake and task are
        # the test harness's, so the counters are zeroed inside the request coroutine below.
        async def counted() -> tuple[int, int]:
            self.wakes = 0
            self.tasks = 0
            await one()
            return self.wakes, self.tasks

        self.counts = asyncio.run_coroutine_threadsafe(counted(), self.loop).result(10)
        return sent

    def close(self) -> None:
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join(5)


class _ParkingPool(RequestThreadPool):
    """A pool that says when a request thread has parked itself after its request.

    A request's outcome reaches the accepting loop before its thread is back in the pool, so a
    request served right after it can find the thread still busy and wait for it to be handed
    over: a second, separate wake (the pool's hand-off). Waiting for the park makes the second
    request take a parked thread however slowly the machine runs the request thread."""

    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)
        self.parked = threading.Event()

    def release(self, thread) -> bool:
        kept = super().release(thread)
        self.parked.set()
        return kept


@pytest.fixture
def accepting():
    loop = _CountingLoop()
    yield loop
    loop.close()


async def _small(scope, receive, send):
    await receive()
    await send(dict(_START))
    await send(dict(_BODY))


def test_a_small_request_wakes_the_accepting_loop_once(accepting):
    pool = _ParkingPool(max_threads=1)
    middleware = RequestThreadMiddleware(_small, pool=pool)
    accepting.serve(middleware)  # the thread is created; the next request reuses it
    assert pool.parked.wait(10), "the request thread never went back to the pool"
    sent = accepting.serve(middleware)
    wakes, tasks = accepting.counts
    assert sent == [_START, _BODY]
    assert wakes == 1, f"{wakes} cross-thread wakes of the accepting loop for one small request"
    assert tasks == 1, f"{tasks} tasks made on the accepting loop for one small request"


def test_a_response_completed_before_the_app_fails_is_still_written(accepting):
    """The complete response the thread held is written by the accepting loop even when the app
    raises after sending it, and the error still reaches the server."""

    async def sends_then_fails(scope, receive, send):
        await _small(scope, receive, send)
        raise ValueError("after the answer")

    middleware = RequestThreadMiddleware(sends_then_fails, pool=RequestThreadPool(max_threads=1))
    with pytest.raises(ValueError, match="after the answer"):
        accepting.serve(middleware)
