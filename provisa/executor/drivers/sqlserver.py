# Copyright (c) 2026 Kenneth Stott
# Canary: f2981b29-d405-429c-b0c7-1d1f1af20dde
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""SQL Server direct driver over one shared, thread-safe pyodbc pool per source.

Requires ODBC Driver 17/18 for SQL Server installed on the host.

REQ-1882 (amended 2026-09-29): every request runs on its own thread, so the pool is shared by
request threads; a borrower waits (bounded) when all connections are out, and a blocking statement
is cancelled at the request deadline via ``cursor.cancel()``.
"""

# Requirements: REQ-052, REQ-068, REQ-229, REQ-550, REQ-1882

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime, time, timezone
from typing import TYPE_CHECKING, Any

import pyodbc

from provisa.core import request_deadline
from provisa.core.sync_pool import SOURCE_POOL_MAX, BlockingPool, PoolTimeout
from provisa.executor.drivers.base import DirectDriver
from provisa.executor.drivers.cursor_stream import PooledCursorStream, fetch_chunked
from provisa.executor.drivers.procedures import Ending, run_on_cursor
from provisa.executor.drivers.row_load import BatchLimits, RowLoad
from provisa.executor.drivers.zoned import mssql_connection
from provisa.executor.result import QueryResult
from provisa.transpiler.bind_style import QMARK, BoundStatement

if TYPE_CHECKING:
    from provisa.transpiler.procedure_call import ProcedureCall


def _is_broken(exc: BaseException) -> bool:
    return isinstance(exc, (pyodbc.OperationalError, pyodbc.InterfaceError))


def _left_open(conn: Any) -> bool:  # noqa: ANN401 -- a pyodbc connection
    """Whether a procedure left ``conn`` in a transaction, which is rolled back. By the server's own
    statement: pyodbc's rollback ends none that T-SQL began under autocommit."""
    cur = conn.cursor()
    try:
        cur.execute("SELECT @@TRANCOUNT")
        (count,) = cur.fetchone()
        if count:
            cur.execute("ROLLBACK TRANSACTION")
        return bool(count)
    finally:
        cur.close()


def _whole(value: object) -> object:
    """A loaded value as pyodbc sends it whole: it binds a time with no fraction of a second, and a
    zoned timestamp as its wall time with its zone dropped, which the server reads as UTC."""
    if isinstance(value, time) and value.microsecond:
        return value.isoformat()
    if isinstance(value, datetime) and value.tzinfo is not None:
        return value.astimezone(timezone.utc).replace(tzinfo=None)
    return value


def _whole_args(statement: BoundStatement) -> tuple[object, ...]:
    text, *bound = statement.args(QMARK)
    return (text, *([_whole(v) for v in values] for values in bound))


def load_on_odbc(conn: Any, statements: Iterable[BoundStatement]) -> None:  # noqa: ANN401
    """Run ``statements`` on ``conn``, an autocommit pyodbc connection, in one transaction: all
    commit or, on any failure, none does."""
    conn.autocommit = False
    cur = conn.cursor()
    try:
        with request_deadline.cancel_on_deadline(cur.cancel):
            for statement in statements:
                cur.execute(*_whole_args(statement))
        conn.commit()
    except BaseException as failure:
        # A connection that is lost, or was cut mid-statement, is closed by the pool, and the
        # server rolls back.
        if not _is_broken(failure) and not request_deadline.interrupted(failure):
            conn.rollback()
            conn.autocommit = True
        raise
    finally:
        cur.close()
    conn.autocommit = True


class SQLServerDriver(DirectDriver):  # REQ-052, REQ-068, REQ-229, REQ-550
    # Bounded wait for a pooled connection when all are checked out (request deadline permitting).
    _ACQUIRE_TIMEOUT = 10.0
    #: REQ-913: pyodbc's ``?`` by occurrence.
    bind_style = QMARK
    runs_kept_reads = True  # REQ-2404
    #: REQ-586: SQL Server takes 1,000 rows in one VALUES and 2,100 parameters in one statement.
    load_limits = BatchLimits(rows=1000, values=2000)

    def __init__(self) -> None:
        self._pool: BlockingPool[Any] | None = None

    # Async only for the DirectDriver awaitable contract; connects synchronously in-thread.
    async def connect(
        self,
        host: str,
        port: int,
        database: str,
        user: str,
        password: str,
        min_pool: int = 1,
        max_pool: int = SOURCE_POOL_MAX,
    ) -> None:  # REQ-052
        dsn = (
            f"DRIVER={{ODBC Driver 18 for SQL Server}};"
            f"SERVER={host},{port};"
            f"DATABASE={database};"
            f"UID={user};"
            f"PWD={password};"
            f"TrustServerCertificate=yes"
        )

        # min_pool connections open now, so an unreachable source fails at registration.
        self._pool = BlockingPool(
            # REQ-2050: a datetimeoffset is read as the instant it is.
            lambda: mssql_connection(pyodbc.connect(dsn, autocommit=True)),
            lambda c: c.close(),
            minsize=max(min_pool, 1),
            maxsize=max_pool,
            wait_s=self._ACQUIRE_TIMEOUT,
            name=f"sqlserver:{host}:{port}/{database}",
        )

    def _require_pool(self) -> BlockingPool[Any]:
        if self._pool is None:
            raise RuntimeError("SQLServerDriver is not connected")
        return self._pool

    @property
    def pool_name(self) -> str:
        """The name the source's pool is opened under (REQ-2404: what a kept read names it by)."""
        return str(self._require_pool().counts()["name"])

    @property
    def pool_max(self) -> int:
        """The most connections the source's pool opens in this worker (REQ-2404: the threads
        that run its kept reads' statements)."""
        return self._require_pool().maxsize

    def no_connection(self, wait_s: float) -> PoolTimeout:
        """What the source's pool tells a borrower that waited ``wait_s`` for a connection none
        returned (REQ-2404: a kept read that waited as long to be run)."""
        return self._require_pool().timed_out(wait_s)

    # Async only for the DirectDriver awaitable contract; executes synchronously in-thread.
    async def execute(self, statement: BoundStatement) -> QueryResult:
        args = statement.args(self.bind_style)
        with self._require_pool().connection(is_broken=_is_broken) as conn:
            cur = conn.cursor()
            try:
                with request_deadline.cancel_on_deadline(cur.cancel):
                    cur.execute(*args)
                    rows = fetch_chunked(cur) if cur.description else []
                columns = [desc[0] for desc in cur.description] if cur.description else []
            finally:
                cur.close()
        return QueryResult(rows=rows, column_names=columns)

    # Async only for the DirectDriver awaitable contract; executes synchronously in-thread.
    async def call_procedure(self, call: ProcedureCall) -> QueryResult:  # REQ-205
        """The call, on a connection that is closed when the procedure left it in a transaction."""
        ending = Ending(call)
        with (
            self._require_pool().connection(
                is_broken=lambda exc: not ending.settled or _is_broken(exc)
            ) as conn,
            ending.checked(lambda: _left_open(conn)),
        ):
            cur = conn.cursor()
            try:
                with request_deadline.cancel_on_deadline(cur.cancel):
                    return run_on_cursor(cur, call, self.bind_style)
            finally:
                cur.close()

    # Async only for the DirectDriver awaitable contract; executes synchronously in-thread.
    async def load(self, load: RowLoad) -> None:  # REQ-586
        """The rows in INSERTs of many, in one transaction."""
        with self._require_pool().connection(is_broken=_is_broken) as conn:
            load_on_odbc(conn, load.statements(self.load_limits))

    @property
    def supports_streaming(self) -> bool:  # REQ-1190
        return True

    # Async only for the DirectDriver awaitable contract; opens synchronously in-thread.
    async def open_stream(self, statement: BoundStatement) -> PooledCursorStream:  # REQ-1190
        """The result a batch at a time: pyodbc reads from the server as fetchmany asks."""
        args = statement.args(self.bind_style)
        return PooledCursorStream(
            self._require_pool(),
            open_cursor=lambda conn: conn.cursor(),
            execute=lambda cur: cur.execute(*args),
            columns=lambda cur: [desc[0] for desc in cur.description],
            cancel=lambda _conn, cur: cur.cancel(),
        )

    # Async only for the DirectDriver awaitable contract; closes synchronously in-thread.
    async def close(self) -> None:
        pool, self._pool = self._pool, None
        if pool is not None:
            pool.closeall()

    @property
    def is_connected(self) -> bool:
        return self._pool is not None
