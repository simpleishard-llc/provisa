# Copyright (c) 2026 Kenneth Stott
# Canary: d1f0a6b7-49c2-4e83-b5a4-7c30e92f8d16
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A request whose deadline passes while a coroutine of it waits (REQ-1905).

Its thread is then inside the event loop, where the watchdog's raise ends no wait: it left the loop
past the request's own scope, or was swallowed with the callback that would have woken the request,
which then never ended. The waits here are on what never comes, so only the deadline ends them."""

# Requirements: REQ-1905

from __future__ import annotations

import asyncio
import json
import threading
import time
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import pytest
import uvloop

from provisa.api.middleware.request_transport import serve_on_transport
from provisa.api.request_timeout import stream_document
from provisa.core import request_deadline
from provisa.core.connection_loop import ConnectionLoop
from provisa.core.request_deadline import DeadlinePassed, RequestTimedOut
from tests.live_deadlines import end_those_left, live_deadlines


@pytest.fixture(params=["asyncio", "uvloop"])
def on_loop(request, monkeypatch) -> Callable[[Callable[[ConnectionLoop], Any]], Any]:
    """``on_loop(work)``: ``work(cl)`` on a thread of its own with a connection loop of the kind the
    test is run for, and what it returned or raised. A request that never ends fails the test."""
    if request.param == "uvloop":
        monkeypatch.setattr(asyncio, "new_event_loop", uvloop.new_event_loop)

    def run(work: Callable[[ConnectionLoop], Any]) -> Any:
        came: list[tuple[Any, BaseException | None]] = []

        def _thread() -> None:
            cl = ConnectionLoop()
            cl._claim()
            try:
                came.append((work(cl), None))
            except BaseException as exc:  # handed to the test, which raises it
                came.append((None, exc))
            left.extend(request_deadline.shielded().inside)
            cl.close()

        left: list[Any] = []
        thread = threading.Thread(target=_thread, daemon=True)
        thread.start()
        thread.join(20)
        assert not thread.is_alive(), "the request never ended"
        assert left == []
        ((result, raised),) = came
        if raised is not None:
            raise raised
        return result

    return run


async def _never(cleaned: list[str]) -> None:
    try:
        await asyncio.Event().wait()
    finally:
        cleaned.append("released")


def test_a_wait_inside_the_scope_ends_with_the_budgets_error(on_loop):
    cleaned: list[str] = []

    async def _request() -> int:
        with pytest.raises(TimeoutError, match=r"exceeded its 0\.2s budget") as raised:
            with request_deadline.within(0.2):
                await _never(cleaned)
        assert not isinstance(raised.value, DeadlinePassed)
        assert cleaned == ["released"]
        task = asyncio.current_task()
        assert task is not None
        await asyncio.sleep(0)  # the task goes on: nothing is left of the cancellation
        return task.cancelling()

    assert on_loop(lambda cl: cl.run(_request())) == 0


def test_a_run_inside_the_scope_ends_with_the_budgets_error(on_loop):
    """pgwire, Bolt, Flight and gRPC's streams enter the scope before their loop runs."""
    cleaned: list[str] = []

    def _request(cl: ConnectionLoop) -> None:
        with request_deadline.within(0.2):
            with pytest.raises(TimeoutError, match=r"exceeded its 0\.2s budget"):
                cl.run(_never(cleaned))
            assert cleaned == ["released"]

    on_loop(_request)


def test_a_wait_in_a_timer_that_follows_the_deadline_names_why_it_ended(on_loop):
    async def _request() -> None:
        with request_deadline.within(30.0) as deadline:
            asyncio.get_running_loop().call_soon(deadline.expire, "the server is shutting down")
            async with request_deadline.timing_out(deadline):
                await _never([])

    with pytest.raises(TimeoutError, match="request cancelled: the server is shutting down"):
        on_loop(lambda cl: cl.run(_request()))


def test_an_http_request_that_waits_is_answered_with_the_timeout(on_loop, monkeypatch):
    monkeypatch.setattr("provisa.core.limits.request_timeout_for", lambda _transport: 0.2)
    sent: list[dict] = []

    async def _app(_scope: Any, _receive: Any, _send: Any) -> None:
        await _never([])

    async def _send(message: dict) -> None:
        sent.append(message)

    scope = {
        "type": "http",
        "method": "POST",
        "path": "/data/graphql",
        "headers": [],
        "server": ("localhost", 80),
    }
    on_loop(lambda cl: cl.run(serve_on_transport(_app, scope, None, _send)))
    start, body = sent
    answer = json.loads(body["body"])
    assert start["status"] == 504
    assert answer["code"] == "data.query_timeout"
    assert answer["params"]["transport"] == "graphql"
    assert answer["params"]["setting"] in answer["detail"]


def test_a_statement_that_waits_past_its_roles_limit_names_the_limit(on_loop, monkeypatch):
    from provisa.compiler import limits
    from provisa.pgwire import _pipeline

    monkeypatch.setattr(_pipeline, "require_governed_plan", lambda _plan: None)
    monkeypatch.setattr(_pipeline, "_execute_plan_bound", lambda _plan, _state: _never([]))
    monkeypatch.setattr(limits, "role_max_query_time_ms", lambda _role: 200)
    plan: Any = SimpleNamespace(
        cache_hit=None, audit=SimpleNamespace(surface="pgwire"), role_id="analyst"
    )
    with pytest.raises(RequestTimedOut, match=r"0\.2s .*role 'analyst' max_query_time_ms"):
        on_loop(lambda cl: cl.run(_pipeline._execute_plan(plan, SimpleNamespace())))


def test_another_cancellation_stays_one(on_loop):
    async def _request() -> None:
        task = asyncio.current_task()
        assert task is not None
        with request_deadline.within(30.0):
            asyncio.get_running_loop().call_soon(task.cancel)
            await _never([])

    with pytest.raises(asyncio.CancelledError):
        on_loop(lambda cl: cl.run(_request()))


def test_work_of_a_task_that_does_not_wait_is_ended(on_loop):
    async def _request() -> None:
        with request_deadline.within(0.2):
            until = time.monotonic() + 15
            while time.monotonic() < until:
                pass

    with pytest.raises(TimeoutError, match=r"exceeded its 0\.2s budget"):
        on_loop(lambda cl: cl.run(_request()))


def test_a_document_that_ends_itself_is_not_cut_while_it_waits(on_loop):
    async def _request() -> str:
        said = "cut"

        async def _body() -> None:
            nonlocal said
            await asyncio.sleep(0.6)  # past the expiry, its grace and a second try
            said = "whole"

        with request_deadline.within(0.1):
            await stream_document(_body)
            return said

    assert on_loop(lambda cl: cl.run(_request())) == "whole"


def test_nothing_is_raised_in_a_callback_of_the_loop(on_loop):
    """A section left in a callback (a log line of the loop's own) raises nothing there: the raise
    would be the callback's, and what it was to wake would wait for ever."""

    async def _request() -> list[str]:
        woken = asyncio.Event()
        came: list[str] = []

        def _callback() -> None:
            shield = request_deadline.shielded()
            try:
                shield.raise_if_due()
            except DeadlinePassed:
                came.append("raised")
            woken.set()

        deadline = request_deadline.Deadline(30.0)
        try:
            with request_deadline.bound(deadline):
                shield = request_deadline.shielded()
                with shield.lock:  # the watchdog itself does nothing meanwhile
                    asyncio.get_running_loop().call_soon(_callback)
                    waiting = asyncio.ensure_future(woken.wait())
                    deadline.expires = deadline._raise_due = 0.0
                    # The callback leaves its section as one that is inside no other.
                    shield.lock.release()
                    try:
                        await waiting
                    finally:
                        shield.lock.acquire()
                    deadline.stop()
        finally:
            deadline.stop()
        return came

    assert on_loop(lambda cl: cl.run(_request())) == []


def test_the_raise_says_the_error_of_the_deadline_that_passed():
    """What reads it inside the scope reads the budget and the setting that made it."""
    outer = request_deadline.Deadline(30.0, transport="graphql", setting="limits.graphql_timeout")
    shield = request_deadline.shielded()
    try:
        with request_deadline.bound(outer), shield.lock:
            assert str(DeadlinePassed()) == "the request's deadline passed"
            outer.expires = 0.0
            assert str(DeadlinePassed()) == str(outer.expired_error())
            outer.stop()
    finally:
        outer.stop()


def test_a_request_ended_early_is_told_why_and_not_the_bare_raise():
    with pytest.raises(TimeoutError) as raised:
        with request_deadline.request("grpc") as deadline:
            with request_deadline.shielded().lock:
                deadline.expire("the server is shutting down")
                raise DeadlinePassed
    assert not isinstance(raised.value, DeadlinePassed)
    assert str(raised.value) == "request cancelled: the server is shutting down"


def test_a_scope_left_open_past_its_deadline_is_named(monkeypatch):
    """The raise due in the thread the scope was left in does not cut the look for what was left."""
    before = live_deadlines()
    deadline = request_deadline.Deadline(30.0)  # the watchdog's own turn is far off
    scope = request_deadline.bound(deadline)
    scope.__enter__()

    def _expired() -> list[request_deadline.Deadline]:
        if not deadline._stopped:
            deadline.expires = 0.0
            for _ in range(2):  # the watchdog's two steps: the cancels, then the raise
                turn = threading.Thread(target=deadline._at_expiry)
                turn.start()
                turn.join()
        return live_deadlines()

    monkeypatch.setattr("tests.live_deadlines.live_deadlines", _expired)
    try:
        assert end_those_left(before, within=0.0) == ["a budget (30s)"]
    finally:
        deadline.stop()
        scope.__exit__(None, None, None)


def test_a_wait_is_ended_whatever_another_thread_does_under_the_deadline(on_loop):
    """Work fanned out under one deadline: the wait of the thread that entered it first is what
    the watchdog ends, and the other thread's task is left to its own."""
    entered, over = threading.Event(), threading.Event()
    deadline = request_deadline.Deadline(0.5)
    other: list[str] = []

    async def _fanned_out() -> None:
        with request_deadline.bound(deadline):
            entered.set()
            while not over.is_set():  # at work, or in its loop, at each try of the watchdog
                await asyncio.sleep(0.01)
            other.append("went on")

    def _beside() -> None:
        loop = asyncio.new_event_loop()
        try:
            loop.run_until_complete(_fanned_out())
        finally:
            loop.close()

    thread = threading.Thread(target=_beside, daemon=True)

    async def _request() -> None:
        with request_deadline.bound(deadline):
            thread.start()
            assert entered.wait(5)
            await _never([])

    try:
        with pytest.raises(TimeoutError, match=r"exceeded its 0\.5s budget"):
            on_loop(lambda cl: cl.run(_request()))
    finally:
        over.set()
        thread.join(5)
        deadline.stop()
    assert other == ["went on"]


def test_a_flight_catalog_read_that_waits_ends_with_the_requests_timeout(on_loop, monkeypatch):
    """``do_get`` reads the catalog inside its request's deadline, on a loop made for the read."""
    from provisa.api.flight import catalog

    cleaned: list[str] = []
    monkeypatch.setattr(catalog, "_build_catalog_tables_async", lambda _s, _r: _never(cleaned))

    def _do_get(_: ConnectionLoop) -> None:
        with request_deadline.within(0.2):
            with pytest.raises(TimeoutError, match=r"exceeded its 0\.2s budget"):
                catalog.build_catalog_tables(SimpleNamespace(model_db=object()), "analyst")
            assert cleaned == ["released"]

    on_loop(_do_get)
