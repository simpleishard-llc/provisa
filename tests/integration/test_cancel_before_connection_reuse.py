# Copyright (c) 2026 Kenneth Stott
# Canary: 3fb7b13a-52c2-41fd-9c8f-13eada040f26
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Integration: a MySQL ``KILL QUERY`` sent for a statement that has already ended does not stop
the next statement on its connection (REQ-1905, REQ-1882).

``KILL QUERY`` names the server thread, not the statement. Every cancel here reaches MySQL 8.4 a
second after the deadline sends it, after its statement has ended; the pool of one connection then
lends the next statement, run while that KILL arrives, either the same connection, where the KILL
would end it, or a new one. Each MySQL source driver: PyMySQL, the Rust driver, and SQLAlchemy over
PyMySQL. The next statement runs to its end, on another server thread."""

# Requirements: REQ-1905, REQ-1882

from __future__ import annotations

import asyncio
import time
from typing import Any

import pytest

from provisa.core import request_deadline
from provisa.executor.drivers.mysql import MySQLDriver
from provisa.executor.drivers.mysql_rust import MySQLRustDriver
from provisa.executor.drivers.sqlalchemy_driver import SQLAlchemyDriver
from provisa.transpiler.bind_style import FORMAT
from tests.bound_statements import authored
from tests.integration.test_mysql_rust_driver import mysql_port  # noqa: F401 -- the fixture

pytestmark = [pytest.mark.integration]

# How late every cancel reaches the server.
_LATE_S = 1.0


@pytest.fixture
def late_cancels(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every cancel the deadline sends reaches its server ``_LATE_S`` after it is sent, and the
    request's thread is not raised in meanwhile: the statement ends on its own, as one that
    finished before its cancel arrived does."""
    fire = request_deadline.Deadline._fire

    def late(cancels: Any) -> None:  # noqa: ANN401 -- the deadline's own list of cancels
        time.sleep(_LATE_S)
        fire(cancels)

    monkeypatch.setattr(request_deadline.Deadline, "_fire", staticmethod(late))
    monkeypatch.setattr(request_deadline, "_CANCEL_GRACE_S", 30.0)


def _pymysql(port: int) -> tuple[Any, Any]:
    driver = MySQLDriver()
    asyncio.run(driver.connect("127.0.0.1", port, "provisa", "root", "provisa", 1, 1))

    def run(sql: str) -> list[tuple]:
        return asyncio.run(driver.execute(authored(sql, "mysql", FORMAT))).rows

    return driver, run


def _rust(port: int) -> tuple[Any, Any]:
    driver = MySQLRustDriver()
    asyncio.run(driver.connect("127.0.0.1", port, "provisa", "root", "provisa", 1, 1))

    def run(sql: str) -> list[tuple]:
        return asyncio.run(driver.execute(authored(sql, "mysql", FORMAT))).rows

    return driver, run


def _sqlalchemy(port: int) -> tuple[Any, Any]:
    # Its pool opens a connection only when none is idle: one statement at a time is served by
    # the one connection, as the other two pools of one are.
    driver = SQLAlchemyDriver("mysql+pymysql")
    asyncio.run(driver.connect("127.0.0.1", port, "provisa", "root", "provisa"))

    def run(sql: str) -> list[tuple]:
        # The driver's own statement, on the request's thread: execute() hands it to a thread
        # pool that the test's deadline does not reach.
        return driver._run(authored(sql, "mysql", driver.bind_style)).rows

    return driver, run


@pytest.mark.parametrize(
    "open_driver", [_pymysql, _rust, _sqlalchemy], ids=["pymysql", "rust", "sqlalchemy"]
)
def test_a_late_kill_does_not_reach_the_next_statement_on_its_connection(
    mysql_port,  # noqa: F811 -- the fixture imported above
    late_cancels,
    open_driver,
):
    driver, run = open_driver(mysql_port)
    try:
        [(before,)] = run("SELECT CONNECTION_ID()")
        with pytest.raises(TimeoutError):
            with request_deadline.within(0.2):
                # Ends 0.3 s after its deadline, its KILL still on its way.
                run("SELECT SLEEP(0.5)")
        # Runs while that KILL reaches the server: on the thread it names, SLEEP answers 1.
        assert run("SELECT SLEEP(2)") == [(0,)]
        [(after,)] = run("SELECT CONNECTION_ID()")
        assert after != before
    finally:
        asyncio.run(driver.close())
