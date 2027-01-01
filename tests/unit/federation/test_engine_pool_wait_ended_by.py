# Copyright (c) 2026 Kenneth Stott
# Canary: 3e7b9d21-5a4c-4f08-b6e2-91c0d8a7f354
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1905: a wait for one of the engine's pooled connections that the request's deadline ended
is the request's timeout, and one the pool's own limit ended is the pool's error, on both of the
engine's pools (``pg_runtime._WaitingThreadedPool`` and ``pg_runtime._AdbcConnectionPool``).

Which of the two ended it is settled as the wait begins (``sync_pool.Wait``), so no test here waits
on a clock: each pool has nothing to lend and gives up at once, and the deadline is bound in the
context only (no scope entered), so its watchdog raises nothing."""

# Requirements: REQ-1905, REQ-1882

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from types import SimpleNamespace
from typing import Any

import psycopg2.pool
import pytest

from provisa.api.data import endpoint
from provisa.core import request_deadline
from provisa.federation import pg_runtime

pytestmark = [pytest.mark.unit]

_SETTING = "role 'hurried' max_query_time_ms"


@contextmanager
def _request(timeout: float) -> Iterator[request_deadline.Deadline]:
    dl = request_deadline.Deadline(timeout, transport="graphql", setting=_SETTING)
    request_deadline.bind(dl)
    try:
        yield dl
    finally:
        request_deadline.unbind()
        dl.stop()


def _threaded(limit_s: float, monkeypatch: pytest.MonkeyPatch) -> Callable[[], Any]:
    monkeypatch.setattr(pg_runtime, "_POOL_WAIT_S", limit_s)
    pool = pg_runtime._WaitingThreadedPool(0, 1, "postgresql://fake/db")
    monkeypatch.setattr(pool, "_slots", SimpleNamespace(acquire=lambda timeout: False))
    return pool.getconn


def _adbc(limit_s: float, monkeypatch: pytest.MonkeyPatch) -> Callable[[], Any]:
    monkeypatch.setattr(pg_runtime, "_POOL_WAIT_S", limit_s)
    pool = pg_runtime._AdbcConnectionPool("postgresql://fake/db", minconn=0, maxconn=0)
    monkeypatch.setattr(pool._not_empty, "wait", lambda _s: False)  # gives up at once
    return pool.getconn


_POOLS = {
    "threaded": (_threaded, psycopg2.pool.PoolError),
    "adbc": (_adbc, RuntimeError),
}


@pytest.fixture(params=_POOLS)
def pool(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> Any:
    make, error = _POOLS[request.param]
    return SimpleNamespace(of=lambda limit_s: make(limit_s, monkeypatch), error=error)


def test_a_wait_the_requests_deadline_ended_is_the_requests_timeout(pool):
    """The deadline comes before the pool's limit, and the pool gives up before the request's own
    clock says so: which is seen first decides nothing."""
    ask = pool.of(3600.0)
    with _request(1800.0) as dl:
        with pytest.raises(request_deadline.RequestTimedOut) as raised:
            ask()
        assert _SETTING in str(raised.value)
        assert isinstance(raised.value.__cause__, pool.error)  # what the pool said is kept
        # As the GraphQL path answers it: the timeout itself goes up, for a 504 (not a 500).
        assert dl.fired
        assert endpoint._answer_error(raised.value, "parcels") is raised.value


def test_a_wait_the_pools_own_limit_ended_is_the_pools_error(pool):
    ask = pool.of(1800.0)
    with _request(3600.0) as dl:
        with pytest.raises(pool.error) as raised:
            ask()
        assert not isinstance(raised.value, request_deadline.RequestTimedOut)
        assert "1800" in str(raised.value)  # the wait it is told of is the pool's own
        assert not dl.fired


def test_a_wait_outside_a_request_is_the_pools_error(pool):
    ask = pool.of(1800.0)
    with pytest.raises(pool.error):
        ask()


def test_a_wait_whose_client_left_is_that_cancellation(pool):
    ask = pool.of(1800.0)
    with _request(3600.0) as dl:
        dl.expire(request_deadline.CLIENT_DISCONNECTED)
        with pytest.raises(TimeoutError, match="the client disconnected"):
            ask()
