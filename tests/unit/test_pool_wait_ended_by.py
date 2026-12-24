# Copyright (c) 2026 Kenneth Stott
# Canary: 0d5f7c1e-86a2-4b39-9e14-c27b60f3a8d5
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1905: a wait for a pooled connection that the request's deadline ended is the request's
timeout, and one the pool's own limit ended is the pool's error, on every pool of a source.

Which of the two ended it is settled as the wait begins (``sync_pool.Wait``), so no test here waits
on a clock: each pool has nothing to lend and gives up at once, or after a wait of no length, and
the deadline is bound in the context only (no scope entered), so its watchdog raises nothing."""

# Requirements: REQ-1905, REQ-1882

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from types import SimpleNamespace
from typing import Any

import psycopg_pool
import pytest

from provisa.api.data import endpoint
from provisa.core import request_deadline, sync_pool
from provisa.executor.drivers import mysql_rust
from provisa.executor.drivers.postgresql import PostgreSQLDriver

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


def _blocking(limit_s: float, monkeypatch: pytest.MonkeyPatch) -> Callable[[], Any]:
    pool = sync_pool.BlockingPool(
        object, lambda _c: None, minsize=1, maxsize=1, wait_s=limit_s, name="mysql"
    )
    pool.getconn()
    monkeypatch.setattr(pool._cond, "wait", lambda _s: False)  # gives up at once
    return pool.getconn


def _mysql(limit_s: float, monkeypatch: pytest.MonkeyPatch) -> Callable[[], Any]:
    from provisa._encoders import mysqlexec

    def lend(_wait_s: float) -> Any:
        raise mysqlexec.MySQLError("pool_timeout", 0, "none returned", None)

    driver = mysql_rust.MySQLRustDriver()
    monkeypatch.setattr(driver, "_ACQUIRE_TIMEOUT", limit_s)
    driver._pool, driver._most = SimpleNamespace(name="mysql", lend=lend), 1
    return driver._lend


def _postgres(limit_s: float, monkeypatch: pytest.MonkeyPatch, *, lender: bool) -> Any:
    """``lender``: the driver's lender gives up; else psycopg's pool does, which the lender
    left the borrower to ask."""
    returned: list[bool] = []

    def gives_up(*_: Any, **__: Any) -> Any:
        raise psycopg_pool.PoolTimeout("couldn't get a connection")

    driver = PostgreSQLDriver()
    monkeypatch.setattr(driver, "_ACQUIRE_TIMEOUT", limit_s)
    monkeypatch.setattr(driver, "_pool", SimpleNamespace(getconn=gives_up))
    monkeypatch.setattr(
        driver,
        "_lender",
        SimpleNamespace(
            lend=gives_up if lender else lambda _s: None, returned=lambda: returned.append(True)
        ),
    )

    def ask() -> Any:
        try:
            return driver._lend()
        finally:
            assert returned == ([] if lender else [True])  # the right to open one is given back

    return ask


_POOLS = {
    "blocking": (_blocking, sync_pool.PoolTimeout),
    "mysql": (_mysql, sync_pool.PoolTimeout),
    "postgres-lender": (
        lambda s, m: _postgres(s, m, lender=True),
        psycopg_pool.PoolTimeout,
    ),
    "postgres-pool": (
        lambda s, m: _postgres(s, m, lender=False),
        psycopg_pool.PoolTimeout,
    ),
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
    with _request(3600.0):
        with pytest.raises(pool.error):
            ask()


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


def test_a_wait_begun_in_a_line_is_ended_by_what_bounded_the_whole_of_it():
    """REQ-2404: what is left of the wait and what is left of the request are read at two moments,
    so their difference says nothing; the whole wait against the pool's limit does."""
    with _request(1800.0) as dl:
        with sync_pool.line_waited(left_s=0.5, whole_s=2.0):
            assert sync_pool.waits(10.0) == sync_pool.Wait(0.5, 2.0, dl)
        with sync_pool.line_waited(left_s=0.5, whole_s=10.0):
            assert sync_pool.waits(10.0) == sync_pool.Wait(0.5, 10.0, None)
