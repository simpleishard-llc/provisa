# Copyright (c) 2026 Kenneth Stott
# Canary: 3b8e1f62-9a4d-4c17-b0e5-7d2a6c9f1e84
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A client that disconnects mid-request is not a query failure (REQ-1905).

The disconnect ends the request's deadline, so the pool wait that follows is given no budget and
psycopg_pool raises ``PoolTimeout ... after 0.00 sec``. ``_executed`` answers that as the
cancellation it is (the deadline's own error, no error log, no traceback); a pool timeout with
the client still there is still a logged 500."""

# Requirements: REQ-1905

from __future__ import annotations

import asyncio
import logging
from collections.abc import Iterator

import pytest
from fastapi import HTTPException
from psycopg_pool import PoolTimeout

from provisa.api.data import endpoint
from provisa.core import request_deadline


@pytest.fixture
def deadline() -> Iterator[request_deadline.Deadline]:
    # Bound in the context only (no scope entered), so the watchdog never raises into the test.
    dl = request_deadline.Deadline(30)
    request_deadline.bind(dl)
    try:
        yield dl
    finally:
        request_deadline.unbind()
        dl.stop()


@pytest.fixture
def pool_wait_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _execute_plan(plan, state):
        # The wait the driver's _borrow makes: the request's remaining budget, at most.
        raise PoolTimeout(f"couldn't get a connection after {request_deadline.remaining():.2f} sec")

    monkeypatch.setattr("provisa.pgwire._pipeline._execute_plan", _execute_plan)


def _errors(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.levelno >= logging.ERROR]


@pytest.mark.usefixtures("pool_wait_fails")
def test_a_client_disconnect_is_answered_as_cancellation_without_an_error_log(
    deadline: request_deadline.Deadline, caplog: pytest.LogCaptureFixture
) -> None:
    deadline.expire(request_deadline.CLIENT_DISCONNECTED)
    assert deadline.client_left

    with caplog.at_level(logging.DEBUG), pytest.raises(TimeoutError) as raised:
        asyncio.run(endpoint._executed(object(), object(), "pb__orders"))

    assert "the client disconnected" in str(raised.value)
    assert isinstance(raised.value.__cause__, PoolTimeout)
    assert not _errors(caplog)
    assert not [r for r in caplog.records if r.exc_info]


@pytest.mark.usefixtures("pool_wait_fails")
def test_a_pool_timeout_with_the_client_present_is_still_a_logged_failure(
    deadline: request_deadline.Deadline, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.DEBUG), pytest.raises(HTTPException) as raised:
        asyncio.run(endpoint._executed(object(), object(), "pb__orders"))

    assert raised.value.status_code == 500
    assert isinstance(raised.value.__cause__, PoolTimeout)
    errors = _errors(caplog)
    assert [r.getMessage() for r in errors] == ["Query execution failed for pb__orders"]
    assert errors[0].exc_info is not None
