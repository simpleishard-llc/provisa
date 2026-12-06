# Copyright (c) 2026 Kenneth Stott
# Canary: cbac7a18-4244-4463-9324-92290eea5844
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""MySQL on the SQLAlchemy runtime: rows as PyMySQL hands them, and one statement at a time on the
runtime's one held DBAPI connection (REQ-1912, REQ-2236).

Functions conformance run 47393476674 dropped MySQL from 915 passes to 801: every catalog read
through ``run()`` from one point on failed with PyMySQL's ``InterfaceError(0, '')``, its error for
a connection whose socket it has closed. PyMySQL closes the socket when a reply's packet sequence
is not the one it expects, which two threads writing statements on one connection cause, and
``run()`` executes on the default executor's threads against the one held connection. PyMySQL's
connections are not shareable between threads (``threadsafety = 1``)."""

from __future__ import annotations

import asyncio
import threading
import time
from decimal import Decimal
from typing import Any

import pytest
import sqlglot.expressions as exp

from provisa.federation.sqlalchemy_runtime import SqlAlchemyFederationRuntime
from provisa.transpiler.pg_money import _numeric_round


class _PacketSequenceWrong(Exception):
    pass


class _MySqlCursor:
    def __init__(self, conn: _MySqlConnection) -> None:
        self._conn = conn
        self.description: tuple[tuple[Any, ...], ...] | None = None

    def execute(self, sql: str, params: Any = None) -> None:
        del sql, params
        with self._conn.guard:
            if self._conn.busy:
                # PyMySQL's _read_packet: a reply out of sequence force-closes the socket.
                self._conn.closed = True
                raise _PacketSequenceWrong("Packet sequence number wrong")
            self._conn.busy = True
        try:
            if self._conn.closed:
                raise _PacketSequenceWrong("(0, '')")
            time.sleep(0.05)  # the server's reply in flight
            self.description = (
                ("v", 246, None, None, 21, 4, None),
                ("s", 253, None, None, 10, 0, None),
            )
        finally:
            with self._conn.guard:
                self._conn.busy = False

    def fetchall(self) -> list[tuple[Any, ...]]:
        return [(Decimal("37.02"), "37.02")]

    def close(self) -> None:
        pass


class _MySqlConnection:
    """One PyMySQL connection: two statements in flight at once break it for good."""

    def __init__(self) -> None:
        self.guard = threading.Lock()
        self.busy = False
        self.closed = False
        self.dbapi_connection = self

    def thread_id(self) -> int:
        return 7

    def cursor(self) -> _MySqlCursor:
        return _MySqlCursor(self)

    def commit(self) -> None:
        pass

    def rollback(self) -> None:
        pass

    def close(self) -> None:
        pass


# The runtime names the driver by the DBAPI connection's module, as _driver reads it.
_MySqlConnection.__module__ = "pymysql.connections"


@pytest.fixture
def runtime(monkeypatch: pytest.MonkeyPatch):
    rt = SqlAlchemyFederationRuntime(url="sqlite://")
    real = rt._con
    monkeypatch.setattr(rt, "_con", _MySqlConnection())
    yield rt
    monkeypatch.setattr(rt, "_con", real)
    rt.close()


def test_a_mysql_row_is_served_as_pymysql_hands_it(runtime: SqlAlchemyFederationRuntime) -> None:
    result = asyncio.run(runtime.run("SELECT 1"))
    assert result.column_names == ["v", "s"]
    assert result.rows == [(Decimal("37.02"), "37.02")]
    assert isinstance(result.rows[0][1], str)


def test_concurrent_reads_never_share_the_held_connection(
    runtime: SqlAlchemyFederationRuntime,
) -> None:
    async def both() -> list[Any]:
        return await asyncio.gather(*(runtime.run("SELECT 1") for _ in range(4)))

    results = asyncio.run(both())
    assert [r.rows for r in results] == [[(Decimal("37.02"), "37.02")]] * 4
    assert not runtime._con.closed  # pyright: ignore[reportAttributeAccessIssue]


def test_mysql_rounds_money_cents_as_a_decimal() -> None:
    """Only ClickHouse and Exasol round the cents double as it is; MySQL rounds its decimal."""
    rounded = _numeric_round(exp.column("c"), "mysql")
    assert rounded.sql(dialect="mysql") == "ROUND(CAST(c AS DECIMAL), 0)"
