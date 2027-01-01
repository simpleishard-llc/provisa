# Copyright (c) 2026 Kenneth Stott
# Canary: 9e6708d9-14c8-4965-bcc8-502a0054f0eb
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A bulk load ends with its request: the statement running when the request's deadline passes is
cancelled through its driver, and what the load wrote is rolled back, uninterrupted (REQ-586,
REQ-1882). Real SQLite; fake clients for the sources with no server here."""

# Requirements: REQ-586, REQ-1882

from __future__ import annotations

import sqlite3
import sys
import threading
import time
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import pytest

from provisa.core import request_deadline
from provisa.core.connection_loop import connection_loop
from provisa.executor.drivers.row_load import RowLoad, RowsMayRemain
from provisa.executor.pool import SourcePool

_BUDGET = 1.0
#: How long a held budget waits for its statement to start (``clock_held``).
_HELD_S = 60.0
_ROWS = [["1", "x"], ["2", "y"]]


class _Statement:
    """A statement that runs until it is cancelled; ``stopped`` counts those that were."""

    stopped: list[bool]

    def __init__(self) -> None:
        self._cancelled = threading.Event()

    def cancel(self) -> None:
        self._cancelled.set()

    def run(self) -> None:
        if not self._cancelled.wait(5.0):
            pytest.fail("the request deadline never cancelled the load's statement")
        self.stopped.append(True)
        raise RuntimeError("statement cancelled")


def _unhurried() -> None:
    """Work of Python steps that outlasts the watchdog's grace and its next raises."""
    ends = time.monotonic() + 0.8
    while time.monotonic() < ends:
        time.sleep(0.01)


def _once(call: Callable[[], None]) -> Callable[[], None]:
    """``call``, made only the first time: a clock started again would run a spent budget anew."""
    made = threading.Event()

    def first() -> None:
        if not made.is_set():
            made.set()
            call()

    return first


def _load_until_deadline(
    driver: Any, dialect: str, *, clock_held: Callable[[Callable[[], None]], None] | None = None
) -> None:
    """A load through ``driver`` on a request's thread, under a budget its statement outruns. The
    statement is written before the budget starts, so that no part of it goes to loading the SQL
    writer. ``clock_held``: given the call that starts the budget's clock, so that the whole budget
    goes to the statement the test names and none to the driver's work before it (a connection, a
    lock, the worker pausing)."""
    pools = SourcePool()

    async def _prepare() -> RowLoad:
        await pools.add_driver("src", driver, dialect, made_at=0)
        load = RowLoad(
            "main",
            "bulk_load",
            ["id", "region"],
            _ROWS,
            lower=lambda insert: pools.lowered("src", insert),
            style=pools.bind_style("src"),
        )
        load.one_row()
        list(load.statements(driver.load_limits, style=driver.load_style))
        return load

    with connection_loop() as request_thread:
        load = request_thread.run(_prepare())
        with pytest.raises((TimeoutError, RowsMayRemain)):
            # Held, the budget is _HELD_S until its clock starts and _BUDGET from then. Not a
            # stopped clock: the watchdog would still hold the expiry it was stopped at, and one
            # within a millisecond of the restarted one ends the cancel's grace early.
            with request_deadline.within(_BUDGET if clock_held is None else _HELD_S) as budget:
                if clock_held is not None:
                    clock_held(_once(lambda: budget._restart_clock(_BUDGET)))  # noqa: SLF001
                request_thread.run(driver.load(load))


def test_bigquery_cancels_the_insert_and_ends_the_session():
    import google.cloud.bigquery.dbapi  # noqa: F401 -- a connected source has loaded it

    from provisa.executor.drivers.bigquery import BigQueryDriver

    sent: list[str] = []
    ended: list[bool] = []

    class _Job(_Statement):
        stopped = []
        session_info = SimpleNamespace(session_id="s1")

        def __init__(self, sql: str) -> None:
            super().__init__()
            self._sql = sql

        def result(self) -> None:
            if self._sql.startswith("INSERT"):
                self.run()
            if "ABORT_SESSION" in self._sql:
                _unhurried()
                ended.append(True)

    budgets: dict[str, float | None] = {}

    class _Client:
        def query(
            self, sql: str, job_config: Any = None, retry: Any = None, timeout: float | None = None
        ) -> _Job:
            sent.append(sql)
            budgets[sql] = timeout
            return _Job(sql)

    driver = BigQueryDriver()
    driver._client = _Client()
    _load_until_deadline(driver, "bigquery")
    assert _Job.stopped == [True]
    assert sent[0] == "BEGIN TRANSACTION"
    assert sent[-1] == "CALL BQ.ABORT_SESSION()"
    assert "COMMIT TRANSACTION" not in sent
    assert ended == [True]
    # The INSERT is sent within what is left of the request's budget; the session's end is not.
    assert any(t is not None for q, t in budgets.items() if q.startswith("INSERT"))
    assert budgets["CALL BQ.ABORT_SESSION()"] is None


def test_a_bigquery_statement_with_no_values_loads_no_client_library(monkeypatch):
    """A first import takes longer than a short budget: the job then never started, and the
    request's deadline had nothing to cancel."""
    import google.cloud

    from provisa.executor.drivers.bigquery import query_job

    # An import of it raises, also where an earlier test of this process has loaded it.
    monkeypatch.delattr(google.cloud, "bigquery", raising=False)
    monkeypatch.setitem(sys.modules, "google.cloud.bigquery", None)
    client = SimpleNamespace(query=lambda sql: f"job of {sql}")
    assert query_job(client, "SELECT 1", None) == "job of SELECT 1"


def test_snowflake_holds_the_insert_to_the_budget_then_rolls_back_and_closes():
    from provisa.executor.drivers.snowflake import SnowflakeDriver

    did: list[str] = []
    timeouts: list[int | None] = []

    class _Cursor:
        def __enter__(self) -> _Cursor:
            return self

        def __exit__(self, *_: Any) -> None:
            pass

        def execute(self, _sql: str, _values: Any = None, timeout: int | None = None) -> None:
            # The connector polls in Python, where the request's deadline ends it.
            timeouts.append(timeout)
            for _ in range(500):
                time.sleep(0.01)

    class _Connection:
        def autocommit(self, on: bool) -> None:
            did.append(f"autocommit {on}")

        def cursor(self) -> _Cursor:
            return _Cursor()

        def commit(self) -> None:
            did.append("commit")

        def rollback(self) -> None:
            _unhurried()
            did.append("rollback")

        def close(self) -> None:
            _unhurried()
            did.append("close")

    driver = SnowflakeDriver()
    driver._open = _Connection
    _load_until_deadline(driver, "snowflake")
    assert timeouts == [1]  # the connector's own cancel, armed from what is left of the budget
    assert did == ["autocommit False", "rollback", "close"]


def test_a_jdbc_load_is_cancelled_and_rolled_back_before_autocommit_returns():
    from provisa.executor.drivers.jdbc_source import JdbcSourceDriver
    from provisa.transpiler.bind_style import QMARK

    did: list[str] = []

    class _Batch(_Statement):
        stopped = []

    class _Cursor:
        _statement: _Statement | None = None

        def executemany(self, _sql: str, _rows: Any) -> None:
            self._statement = _Batch()
            self._statement.run()

        def close(self) -> None:
            pass

    class _Java:
        def getMetaData(self) -> Any:
            return SimpleNamespace(supportsTransactions=lambda: True)

        def setAutoCommit(self, on: bool) -> None:
            did.append(f"autocommit {on}")

        def rollback(self) -> None:
            _unhurried()
            did.append("rollback")

        def commit(self) -> None:
            did.append("commit")

    driver = JdbcSourceDriver()
    driver.bind_style = QMARK
    driver._jdbc = SimpleNamespace(_jcx=_Java(), cursor=_Cursor)
    _load_until_deadline(driver, "postgres")
    assert _Batch.stopped == [True]
    assert did == ["autocommit False", "rollback", "autocommit True"]
    assert not driver._jdbc_lock.locked()


def test_athena_stops_its_insert():
    from provisa.executor.drivers.athena import AthenaDriver

    class _Cursor(_Statement):
        stopped = []
        query_id: str | None = None

        def execute(self, *_: Any) -> None:
            self.query_id = "q1"
            self.run()

        def close(self) -> None:
            pass

    driver = AthenaDriver()
    driver._conn = SimpleNamespace(cursor=lambda *_, **__: _Cursor())
    _load_until_deadline(driver, "athena")
    assert _Cursor.stopped == [True]


def test_a_sqlalchemy_load_is_interrupted_and_leaves_no_row(tmp_path):
    from sqlalchemy import create_engine, event

    from provisa.executor.drivers.sqlalchemy_driver import SQLAlchemyDriver

    path = str(tmp_path / "bulk.sqlite")
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE bulk_load (id INTEGER, region TEXT)")
        # An INSERT that counts for minutes inside one call of SQLite.
        conn.execute(
            "CREATE VIEW endless AS WITH RECURSIVE c(x) AS "
            "(SELECT 1 UNION ALL SELECT x + 1 FROM c LIMIT 200000000) SELECT x FROM c"
        )
        conn.execute(
            "CREATE TRIGGER slow AFTER INSERT ON bulk_load "
            "BEGIN UPDATE bulk_load SET region = (SELECT max(x) FROM endless); END"
        )
    driver = SQLAlchemyDriver("sqlite")
    driver._shown = path
    driver._engine = create_engine(f"sqlite:///{path}")
    failed: list[str] = []
    event.listen(
        driver._engine, "handle_error", lambda ctx: failed.append(str(ctx.original_exception))
    )

    def from_the_insert(start_clock: Callable[[], None]) -> None:
        # The budget is the INSERT's: a pause of the worker before it starts (run 52075021145)
        # would end the load before there is a statement to interrupt.
        def started(_conn: Any, _cursor: Any, statement: str, *_: Any) -> None:
            if statement.lstrip().upper().startswith("INSERT"):
                start_clock()

        event.listen(driver._engine, "before_cursor_execute", started)

    try:
        _load_until_deadline(driver, "sqlite", clock_held=from_the_insert)
    finally:
        driver._engine.dispose()
    assert failed == ["interrupted"]
    with sqlite3.connect(path) as conn:
        assert conn.execute("SELECT count(*) FROM bulk_load").fetchone() == (0,)
