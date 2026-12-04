# Copyright (c) 2026 Kenneth Stott
# Canary: 53ba506e-3d7b-4596-bf5e-df4f5f4cf24f
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A PostgreSQL-family store on the SQLAlchemy runtime (psycopg2: yugabytedb, cockroachdb,
greenplum, openGauss): a failed statement on the runtime's one held connection is rolled back
before any other statement runs on it (REQ-1912, REQ-2236).

Functions conformance run 47406848925 graded ``pg_function_is_visible(NULL::oid)`` on yugabytedb
an engine error: ``current transaction is aborted, commands ignored until end of transaction
block`` (25P02). ``run()`` executes on the default executor's threads against the one held
connection, and psycopg2 serializes only each ``execute``, not the statement and the rollback
that follows its failure: a second thread's statement sent in between ran inside the first one's
aborted transaction."""

from __future__ import annotations

import asyncio
import threading
from typing import Any

import pytest

from provisa.federation.sqlalchemy_runtime import SqlAlchemyFederationRuntime

_FAILING = "SELECT 1/0"
_GOOD = "SELECT 1"

#: Long enough for the other thread's statement to reach the server inside the failed
#: transaction when nothing holds it off; the test never waits this long when the run is right.
_WINDOW_S = 2.0


class _TransactionAborted(Exception):
    pass


class _DivisionByZero(Exception):
    pass


class _PgCursor:
    def __init__(self, conn: _PgConnection) -> None:
        self._conn = conn
        self.description: tuple[tuple[Any, ...], ...] | None = None

    def execute(self, sql: str, params: Any = None) -> None:
        del params
        if sql == _FAILING:
            with self._conn.state:
                self._conn.aborted = True
            self._conn.failed.set()
            raise _DivisionByZero("division by zero")
        # The other statement is sent once the failing one has aborted the transaction.
        self._conn.failed.wait(_WINDOW_S)
        with self._conn.state:
            aborted = self._conn.aborted
        if aborted:
            self._conn.refused.set()
            raise _TransactionAborted(
                "current transaction is aborted, commands ignored until end of transaction block"
            )
        self.description = (("v", 23, None, None, None, None, None),)

    def fetchall(self) -> list[tuple[Any, ...]]:
        return [(1,)]

    def close(self) -> None:
        pass


class _PgConnection:
    """One psycopg2 connection: a failed statement aborts its transaction until ROLLBACK."""

    def __init__(self) -> None:
        self.state = threading.Lock()
        self.aborted = False
        self.failed = threading.Event()
        self.refused = threading.Event()
        self.dbapi_connection = self

    def cancel(self) -> None:
        pass

    def cursor(self) -> _PgCursor:
        return _PgCursor(self)

    def commit(self) -> None:
        pass

    def rollback(self) -> None:
        # The failed statement's thread gets here after its execute raised; a statement another
        # thread sent in the meantime has already been refused.
        self.refused.wait(_WINDOW_S)
        with self.state:
            self.aborted = False

    def close(self) -> None:
        pass


# The runtime names the driver by the DBAPI connection's module, as _driver reads it.
_PgConnection.__module__ = "psycopg2.extensions"


@pytest.fixture
def runtime(monkeypatch: pytest.MonkeyPatch):
    rt = SqlAlchemyFederationRuntime(url="sqlite://")
    real = rt._con
    monkeypatch.setattr(rt, "_con", _PgConnection())
    yield rt
    monkeypatch.setattr(rt, "_con", real)
    rt.close()


def test_a_read_after_a_failed_read_never_runs_in_its_aborted_transaction(
    runtime: SqlAlchemyFederationRuntime,
) -> None:
    async def both() -> list[Any]:
        return await asyncio.gather(
            runtime.run(_FAILING), runtime.run(_GOOD), return_exceptions=True
        )

    failed, good = asyncio.run(both())
    assert isinstance(failed, _DivisionByZero)
    assert not isinstance(good, BaseException), good
    assert good.rows == [(1,)]
    assert not runtime._con.aborted  # pyright: ignore[reportAttributeAccessIssue]
