# Copyright (c) 2026 Kenneth Stott
# Canary: 6ef02cc0-11ec-4d09-84b2-a005ad24a7d1
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A connection does not go back to its pool while a cancel sent for its statement is on its way
(REQ-1905, REQ-1882).

A driver's cancel names the connection, not the statement: a PostgreSQL cancel request, Oracle's
break, a MySQL ``KILL QUERY`` by thread id. One that reaches the server after its statement ended
stops whatever runs next on that connection, another request's statement included. So a statement
a cancel was sent for ends only once that cancel has returned, and every pool closes its
connection rather than lending it again (``request_deadline.spoiled``).

The pool and the SQLAlchemy pool are read with a cancel the test holds back; PostgreSQL, through the
source driver and through the control plane's cancel, is read live with every cancel reaching the
server a second late, after the statement it was sent for has ended (MySQL: the integration test of
the same name)."""

# Requirements: REQ-1905, REQ-1882

from __future__ import annotations

import asyncio
import threading
import time
from typing import Any

import pytest

from provisa.core import request_deadline
from provisa.core.sync_pool import BlockingPool
from tests.bound_statements import authored
from tests.embedded_pg import DATABASE, PASSWORD, ROLE

# How late every cancel reaches its server in the live tests.
_LATE_S = 1.0


@pytest.fixture
def no_raise(monkeypatch: pytest.MonkeyPatch) -> None:
    """No raise into the request's thread after its cancel: the statement ends on its own, as one
    that finished before its cancel arrived does."""
    monkeypatch.setattr(request_deadline, "_CANCEL_GRACE_S", 30.0)


@pytest.fixture
def late_cancels(monkeypatch: pytest.MonkeyPatch, no_raise: None) -> None:
    """Every cancel the deadline sends reaches its server ``_LATE_S`` after it is sent."""
    fire = request_deadline.Deadline._fire

    def late(cancels: Any) -> None:  # noqa: ANN401 -- the deadline's own list of cancels
        time.sleep(_LATE_S)
        fire(cancels)

    monkeypatch.setattr(request_deadline.Deadline, "_fire", staticmethod(late))


class _Conn:
    def __init__(self, log: list[str]) -> None:
        self._log = log

    def close(self) -> None:
        self._log.append("closed")


class _HeldCancel:
    """A cancel the test lets return: it has started once ``started`` is set."""

    def __init__(self, log: list[str]) -> None:
        self._log = log
        self.started = threading.Event()
        self.go = threading.Event()

    def __call__(self) -> None:
        self.started.set()
        self.go.wait(10)
        self._log.append("cancel returned")


def _request_ended_meanwhile(cancel: _HeldCancel, *, returns_after: float | None) -> None:
    """Inside a statement registered with ``cancel``: its request is ended from another thread
    (its client left), and the statement then ends while its cancel is still on its way. The
    cancel returns ``returns_after`` seconds later (None: when the test lets it)."""
    dl = request_deadline.current()
    assert dl is not None
    threading.Thread(target=dl.expire, args=("the client left",), daemon=True).start()
    assert cancel.started.wait(5)
    if returns_after is not None:
        threading.Timer(returns_after, cancel.go.set).start()


def test_a_connection_a_cancel_was_sent_for_is_closed_once_the_cancel_returned(no_raise):
    log: list[str] = []
    pool = BlockingPool(
        lambda: _Conn(log), lambda c: c.close(), minsize=1, maxsize=1, wait_s=1, name="t"
    )
    cancel = _HeldCancel(log)
    lent: list[_Conn] = []

    with pytest.raises(TimeoutError) as raised:
        with request_deadline.within(30):
            with pool.connection(is_broken=lambda _e: False) as conn:
                lent.append(conn)
                with request_deadline.cancel_on_deadline(cancel):
                    _request_ended_meanwhile(cancel, returns_after=0.2)
    assert log == ["cancel returned", "closed"]
    assert request_deadline.cancel_sent(raised.value)
    assert pool.getconn() is not lent[0]


def test_a_cancel_that_does_not_return_in_time_still_has_its_connection_closed(
    no_raise, monkeypatch
):
    monkeypatch.setattr(request_deadline, "_CANCEL_SETTLE_S", 0.05, raising=False)
    log: list[str] = []
    pool = BlockingPool(
        lambda: _Conn(log), lambda c: c.close(), minsize=1, maxsize=1, wait_s=1, name="t"
    )
    cancel = _HeldCancel(log)
    lent: list[_Conn] = []

    try:
        with pytest.raises(TimeoutError):
            with request_deadline.within(30):
                with pool.connection(is_broken=lambda _e: False) as conn:
                    lent.append(conn)
                    with request_deadline.cancel_on_deadline(cancel):
                        # The cancel is held past the scope's wait.
                        _request_ended_meanwhile(cancel, returns_after=None)
        assert log == ["closed"]
        assert pool.getconn() is not lent[0]
    finally:
        cancel.go.set()


def test_a_connection_no_cancel_was_sent_for_goes_back_to_its_pool():
    log: list[str] = []
    pool = BlockingPool(
        lambda: _Conn(log), lambda c: c.close(), minsize=1, maxsize=1, wait_s=1, name="t"
    )
    with request_deadline.within(30):
        with pool.connection(is_broken=lambda _e: False) as conn:
            with request_deadline.cancel_on_deadline(lambda: log.append("cancelled")):
                pass
    assert log == []
    assert pool.getconn() is conn


def test_a_sqlalchemy_pool_closes_a_connection_a_cancel_was_sent_for(no_raise, tmp_path):
    import sqlalchemy as sa
    from sqlalchemy.pool import QueuePool

    import provisa.executor.statement_cancel  # noqa: F401 -- watches every SQLAlchemy pool

    engine = sa.create_engine(
        f"sqlite:///{tmp_path / 'one.db'}", poolclass=QueuePool, pool_size=1, max_overflow=0
    )
    log: list[str] = []
    cancel = _HeldCancel(log)
    lent: list[Any] = []

    with pytest.raises(TimeoutError):
        with request_deadline.within(30), engine.begin() as conn:
            lent.append(conn.connection.dbapi_connection)
            with request_deadline.cancel_on_deadline(cancel):
                conn.exec_driver_sql("SELECT 1")
                _request_ended_meanwhile(cancel, returns_after=0.2)
    with engine.connect() as conn:
        assert conn.connection.dbapi_connection is not lent[0]
    engine.dispose()


# -- live: PostgreSQL, every cancel a second late --------------------------------------------------


@pytest.fixture
def pg_source(embedded_postgres):
    """The PostgreSQL source driver over a pool of one connection: the next statement can only
    be served by the connection the last one gave back, or a new one."""
    from provisa.executor.drivers.postgresql import PostgreSQLDriver

    drv = PostgreSQLDriver()
    asyncio.run(drv.connect("127.0.0.1", embedded_postgres.port, DATABASE, ROLE, PASSWORD, 1, 1))
    yield drv
    asyncio.run(drv.close())


def test_a_late_postgres_cancel_does_not_reach_the_next_statement_of_its_source(
    pg_source, late_cancels
):
    drv = pg_source

    def run(sql: str) -> Any:  # noqa: ANN401 -- a QueryResult
        return asyncio.run(drv.execute(authored(sql, "postgres", drv.bind_style)))

    (before,) = run("SELECT pg_backend_pid()").rows
    with pytest.raises(TimeoutError):
        with request_deadline.within(0.2):
            # Ends 0.3 s after its deadline, its cancel still on its way.
            run("SELECT pg_sleep(0.5)")
    # Runs while that cancel reaches the server, on a connection of its own: the one the cancel
    # was sent for was closed.
    assert run("SELECT pg_sleep(2)::text").rows == [("",)]
    (after,) = run("SELECT pg_backend_pid()").rows
    assert after != before


def test_a_late_control_plane_cancel_does_not_reach_the_next_statement(
    embedded_postgres, late_cancels
):
    import sqlalchemy as sa
    from sqlalchemy.pool import QueuePool

    from provisa.core.database import statement_cancel

    engine = sa.create_engine(
        f"postgresql+psycopg://{ROLE}:{PASSWORD}@127.0.0.1:{embedded_postgres.port}/{DATABASE}",
        poolclass=QueuePool,
        pool_size=1,
        max_overflow=0,
    )
    try:
        with engine.connect() as sc:
            before = sc.exec_driver_sql("SELECT pg_backend_pid()").scalar()
        with pytest.raises(TimeoutError):
            with request_deadline.within(0.2), engine.connect() as sc:
                with request_deadline.cancel_on_deadline(statement_cancel(sc)):
                    sc.exec_driver_sql("SELECT pg_sleep(0.5)")
        with engine.connect() as sc:
            assert sc.exec_driver_sql("SELECT pg_sleep(2)::text").scalar() == ""
            assert sc.exec_driver_sql("SELECT pg_backend_pid()").scalar() != before
    finally:
        engine.dispose()
