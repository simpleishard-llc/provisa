# Copyright (c) 2026 Kenneth Stott
# Canary: 4d8b1e62-7a3c-4f9e-b2d6-0c5e8a1f3b97
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Every federation engine runtime registers its driver's real cancel around a blocking query, so
the request deadline (provisa.core.request_deadline) stops it mid-call (REQ-1882, amended
2026-09-29). Fake driver objects only — no live engines."""

# Requirements: REQ-1882

from __future__ import annotations

from tests.bound_statements import duck
import contextlib
import math
import threading
import time
from collections.abc import Iterator
from typing import Any

import pytest
from tests.warehouse_connections import pool_over

from tests.bound_statements import authored
from provisa.core import request_deadline

_BUDGET = 0.3
_BLOCK = 5.0


class _Blocker:
    """A blocking call that returns only when cancelled (or after _BLOCK seconds).

    It records the deadline the call blocked under and who cancelled it, and when: what ends the
    call is checked by cause, not by wall time. A wall-clock bound on the whole call also counts
    every moment the machine did not run this process (two xdist workers stalled together for
    3s under load and both failed a 2.5s bound, though each was cancelled by its deadline), and
    the watchdog's own promptness is tests/unit/test_request_deadline.py's subject."""

    def __init__(self) -> None:
        self.cancelled = threading.Event()
        self.deadline: request_deadline.Deadline | None = None
        self.blocked_on: threading.Thread | None = None
        self.cancelled_on: threading.Thread | None = None
        self.cancelled_at = math.inf

    def cancel(self, *_: Any) -> None:
        self.cancelled_on = threading.current_thread()
        self.cancelled_at = time.monotonic()
        self.cancelled.set()

    def block(self) -> None:
        self.deadline = request_deadline.current()
        self.blocked_on = threading.current_thread()
        if self.cancelled.wait(_BLOCK):
            raise RuntimeError("query cancelled by driver")
        pytest.fail("the request deadline never cancelled the blocking call")

    def assert_cancelled_by_its_deadline(self) -> None:
        """The blocking call was cancelled from outside its own thread once the request deadline
        it ran under had passed: the runtime registered its driver's cancel with that deadline."""
        assert self.cancelled.is_set()
        assert self.deadline is not None, "the call did not block under a request deadline"
        assert self.cancelled_on is not None and self.cancelled_on is not self.blocked_on
        assert self.cancelled_at >= self.deadline.expires


def _expect_deadline_cancel(fn, blocker: _Blocker) -> None:
    with request_deadline.within(_BUDGET), pytest.raises(TimeoutError):
        fn()
    blocker.assert_cancelled_by_its_deadline()


# -- DuckDB ------------------------------------------------------------------------------------


@pytest.mark.parametrize("read", ["run_sync", "run_arrow", "run_arrow_stream"])
def test_a_duckdb_statement_its_interrupt_came_before_ends_all_the_same(monkeypatch, read) -> None:
    """DuckDB clears an interrupt as it begins a statement: one that arrives while the statement is
    being prepared, as a client leaving a loaded machine sends it, ends nothing."""
    from provisa.federation.duckdb_runtime import DuckDBFederationRuntime

    rt = DuckDBFederationRuntime()
    try:
        with request_deadline.within(60) as deadline:
            registered = deadline._registered

            @contextlib.contextmanager
            def _left_as_it_begins(cancel: Any) -> Iterator[None]:
                with registered(cancel):
                    deadline.expire(request_deadline.CLIENT_DISCONNECTED)
                    yield

            monkeypatch.setattr(deadline, "_registered", _left_as_it_begins)
            long = authored(
                "SELECT count(*) FROM range(100000000000) t(a) WHERE a % 7 = 3", "duckdb"
            )
            too_long = threading.Event()
            ends = threading.Timer(20, lambda: (too_long.set(), rt._interrupt_statements()))
            ends.start()
            try:
                with pytest.raises(TimeoutError, match="disconnected"):
                    getattr(rt, read)(long)
            finally:
                ends.cancel()
            assert not too_long.is_set(), "the statement ran on"
    finally:
        rt.close()


def test_duckdb_run_arrow_interrupts_its_cursor(monkeypatch) -> None:
    from provisa.federation import duckdb_runtime as mod

    b = _Blocker()

    class _Cur:
        def interrupt(self) -> None:
            b.cancel()

        def execute(self, *_: Any) -> Any:
            b.block()

        def sql(
            self, *_: Any, **__: Any
        ) -> Any:  # the Arrow terminals read through the relation API
            b.block()

        def close(self) -> None:
            pass

    rt = mod.DuckDBFederationRuntime.__new__(mod.DuckDBFederationRuntime)
    rt._catalog_gate = mod._CatalogGate()  # type: ignore[attr-defined]
    rt._con = type("_Con", (), {"cursor": lambda self: _Cur()})()  # type: ignore[attr-defined]
    monkeypatch.setattr(rt, "_stored_reads", lambda tree: False)
    rt._dbx_relations = {}  # type: ignore[attr-defined]  # REQ-1867: no in-place Databricks relation
    rt._dbx_lock = threading.Lock()  # type: ignore[attr-defined]
    rt._unreachable = {}  # type: ignore[attr-defined]  # no source set aside as unreachable
    # REQ-899: no ClickHouse relation is read over HTTP.
    rt._ch_relations = {}  # type: ignore[attr-defined]
    rt._ch_lock = threading.Lock()  # type: ignore[attr-defined]
    rt._cursors = set()  # type: ignore[attr-defined]  # REQ-1316: what close interrupts
    rt._cursors_lock = threading.Lock()  # type: ignore[attr-defined]
    _expect_deadline_cancel(lambda: rt.run_arrow(duck("SELECT 1")), b)
    assert rt._cursors == set()  # the cut statement's cursor is not held for close


def test_duckdb_statement_path_imports_nothing_under_its_deadline(monkeypatch) -> None:
    """A statement's preparation loads no module: the first statement of a process paid the
    ClickHouse HTTP-scan import (and the OpenTelemetry and compiler modules it pulls in) inside
    its request deadline, and on a loaded CI runner that import outran a 0.3s budget before the
    statement reached its driver call, so the deadline ended it by an in-thread raise instead of
    the driver's cancel. Evicting the module makes the check independent of what ran first."""
    import sys

    from provisa.federation import duckdb_runtime as mod

    name = "provisa.federation.clickhouse_http_scan"
    monkeypatch.delitem(sys.modules, name)

    class _Cur:
        def sql(self, *_: Any, **__: Any) -> Any:
            raise RuntimeError("stop at the driver call")

        def interrupt(self) -> None:
            pass

        def close(self) -> None:
            pass

    rt = mod.DuckDBFederationRuntime.__new__(mod.DuckDBFederationRuntime)
    rt._catalog_gate = mod._CatalogGate()  # type: ignore[attr-defined]
    rt._con = type("_Con", (), {"cursor": lambda self: _Cur()})()  # type: ignore[attr-defined]
    monkeypatch.setattr(rt, "_stored_reads", lambda tree: False)
    rt._dbx_relations = {}  # type: ignore[attr-defined]
    rt._dbx_lock = threading.Lock()  # type: ignore[attr-defined]
    rt._unreachable = {}  # type: ignore[attr-defined]
    rt._ch_relations = {}  # type: ignore[attr-defined]
    rt._ch_lock = threading.Lock()  # type: ignore[attr-defined]
    rt._cursors = set()  # type: ignore[attr-defined]
    rt._cursors_lock = threading.Lock()  # type: ignore[attr-defined]
    with pytest.raises(RuntimeError, match="stop at the driver call"):
        rt.run_arrow(duck("SELECT 1"))
    assert name not in sys.modules, "the statement path imported a module under its deadline"


# -- ClickHouse --------------------------------------------------------------------------------


def test_clickhouse_http_backend_kills_its_query_id() -> None:
    from provisa.federation.clickhouse_runtime import _ServerBackend

    b = _Blocker()
    seen: dict[str, str] = {}

    class _Client:
        # Its rows are read as Arrow (read_rows): clickhouse-connect's row read takes any text
        # holding "INSERT INTO" for an INSERT.
        def query_arrow(self, sql: str, parameters: Any, use_strings: bool, settings: dict) -> Any:
            seen["qid"] = settings["query_id"]
            b.block()

    be = _ServerBackend.__new__(_ServerBackend)
    be._client = _Client()  # type: ignore[attr-defined]
    killed: list[str] = []

    def _kill(qid: str) -> None:
        killed.append(qid)
        b.cancel()

    be._kill = _kill  # type: ignore[method-assign]
    _expect_deadline_cancel(lambda: be.query("SELECT 1"), b)
    assert killed == [seen["qid"]]


def test_clickhouse_http_backend_kills_its_writes_query_id() -> None:
    """An engine write is a command held to the request's deadline as a read is; a landing's own
    command is not, for one stopped halfway leaves the replica empty."""
    from provisa.federation.clickhouse_runtime import MAX_QUERY_SIZE, _ServerBackend

    b = _Blocker()
    seen: dict[str, str] = {}

    class _Client:
        def command(self, sql: str, parameters: Any, settings: dict) -> Any:
            seen.update(settings)
            b.block()

    be = _ServerBackend.__new__(_ServerBackend)
    be._client = _Client()  # type: ignore[attr-defined]
    killed: list[str] = []

    def _kill(qid: str) -> None:
        killed.append(qid)
        b.cancel()

    be._kill = _kill  # type: ignore[method-assign]
    _expect_deadline_cancel(lambda: be.write("INSERT INTO t SELECT 1"), b)
    assert killed == [seen["query_id"]]
    assert seen["max_query_size"] == str(MAX_QUERY_SIZE)


def test_clickhouse_native_backend_kills_its_query_id() -> None:
    from provisa.federation.clickhouse_runtime import MAX_QUERY_SIZE, _NativeBackend

    b = _Blocker()
    seen: dict[str, str] = {}

    class _Client:
        def execute(
            self, sql: str, params: Any, with_column_types: bool, query_id: str, settings: dict
        ) -> Any:
            seen["qid"] = query_id
            seen["max_query_size"] = settings["max_query_size"]
            b.block()

    be = _NativeBackend.__new__(_NativeBackend)
    be._client = _Client()  # type: ignore[attr-defined]
    killed: list[str] = []

    def _kill(qid: str) -> None:
        killed.append(qid)
        b.cancel()

    be._kill = _kill  # type: ignore[method-assign]
    _expect_deadline_cancel(lambda: be.query("SELECT 1"), b)
    assert killed == [seen["qid"]]
    assert seen["max_query_size"] == str(MAX_QUERY_SIZE)


# -- BigQuery ----------------------------------------------------------------------------------


def test_bigquery_run_arrow_cancels_its_job() -> None:
    from provisa.federation.bigquery_runtime import BigQueryFederationRuntime

    b = _Blocker()

    class _Job:
        def cancel(self) -> None:
            b.cancel()

        def to_arrow(self) -> Any:
            b.block()

    rt = BigQueryFederationRuntime.__new__(BigQueryFederationRuntime)
    rt._client = type("_C", (), {"query": lambda self, sql, **_: _Job()})()  # type: ignore[attr-defined]
    # The client's retry policy is read when a statement is sent under a deadline: its first
    # import is no part of a request's budget.
    import google.cloud.bigquery.retry  # noqa: F401

    _expect_deadline_cancel(lambda: rt.run_arrow("SELECT 1"), b)


# -- Databricks --------------------------------------------------------------------------------


def test_databricks_run_arrow_cancels_its_cursor() -> None:
    from provisa.federation.databricks_runtime import DatabricksFederationRuntime

    b = _Blocker()

    class _Cur:
        def cancel(self) -> None:
            b.cancel()

        def execute(self, *_: Any) -> None:
            b.block()

        def close(self) -> None:
            pass

    rt = DatabricksFederationRuntime.__new__(DatabricksFederationRuntime)
    rt._conn = type("_Conn", (), {"cursor": lambda self: _Cur()})()  # type: ignore[attr-defined]
    _expect_deadline_cancel(lambda: rt.run_arrow("SELECT 1"), b)


# -- Snowflake ---------------------------------------------------------------------------------


def test_snowflake_aborts_its_statement_by_query_id() -> None:
    from provisa.federation.snowflake_runtime import SnowflakeFederationRuntime

    b = _Blocker()
    aborted: list[str] = []

    class _Cur:
        def execute_async(self, *_: Any) -> dict[str, str]:
            return {"queryId": "q-1"}

        def execute(self, *_: Any, **__: Any) -> None:
            b.block()

        def abort_query(self, query_id: str) -> None:
            aborted.append(query_id)
            b.cancel()

        def close(self) -> None:
            pass

    class _Conn:
        def cursor(self) -> _Cur:
            return _Cur()

        def get_query_status(self, query_id: str) -> str:
            b.deadline = request_deadline.current()
            b.blocked_on = threading.current_thread()
            return "RUNNING"

        def is_still_running(self, status: str) -> bool:
            return status == "RUNNING"

    rt = SnowflakeFederationRuntime.__new__(SnowflakeFederationRuntime)
    rt._conn = _Conn()  # type: ignore[attr-defined]
    _expect_deadline_cancel(lambda: rt.run_arrow("SELECT SYSTEM$WAIT(60)"), b)
    assert aborted == ["q-1"]


def test_snowflake_load_insert_arms_the_connector_timeout_from_the_budget() -> None:
    """A load's INSERTs (SnowflakeDriver.load) run synchronously, held to the budget."""
    from provisa.executor.drivers.snowflake import execute_within_deadline

    calls: list[dict[str, Any]] = []

    class _Cur:
        def execute(self, sql: str, params: Any, **kw: Any) -> None:
            calls.append(kw)

    with request_deadline.within(10.0) as dl:
        execute_within_deadline(_Cur(), "SELECT 1", None)
        left = dl.remaining()
    assert 1 <= calls[0]["timeout"] <= math.ceil(left) + 1

    execute_within_deadline(_Cur(), "SELECT 1", None)  # outside a request: no timeout armed
    assert calls[1] == {}


def test_snowflake_execute_after_expiry_raises_without_running(deadline_clock) -> None:
    from provisa.executor.drivers.snowflake import execute_within_deadline

    class _Cur:
        def execute(self, *_: Any, **__: Any) -> None:
            pytest.fail("must not start a statement after the budget expired")

    with request_deadline.within(0.05), pytest.raises(TimeoutError):
        deadline_clock.advance(0.1)
        execute_within_deadline(_Cur(), "SELECT 1", None)


# -- MSSQL warehouse (pyodbc) ------------------------------------------------------------------


def test_mssql_warehouse_stream_cancels_its_cursor() -> None:
    from provisa.federation.mssql_warehouse_runtime import MssqlWarehouseRuntime

    b = _Blocker()

    class _Cur:
        description = None

        def cancel(self) -> None:
            b.cancel()

        def execute(self, *_: Any) -> None:
            b.block()

        def close(self) -> None:
            pass

    rt = MssqlWarehouseRuntime.__new__(MssqlWarehouseRuntime)
    rt._pool = pool_over(type("_Conn", (), {"cursor": lambda self: _Cur()})())
    _expect_deadline_cancel(lambda: rt.run_arrow_stream("SELECT 1"), b)


# -- SQLAlchemy --------------------------------------------------------------------------------


def _fake_dbapi_conn(module: str, b: _Blocker) -> Any:
    cls = type("Connection", (), {"cancel": lambda self: b.cancel()})
    cls.__module__ = module
    return cls()


def test_sqlalchemy_run_cancels_via_the_psycopg2_connection() -> None:
    from provisa.core.connection_loop import connection_loop
    from provisa.federation.sqlalchemy_runtime import SqlAlchemyFederationRuntime

    b = _Blocker()

    class _Cur:
        description = None

        def execute(self, *_: Any) -> None:
            b.block()

        def close(self) -> None:
            pass

    proxied = type(
        "_Proxied",
        (),
        {
            "cursor": lambda self: _Cur(),
            "commit": lambda self: None,
            # run() rolls the held connection back after a failed statement (REQ-1912).
            "rollback": lambda self: None,
        },
    )()
    proxied.dbapi_connection = _fake_dbapi_conn("psycopg2.extensions", b)  # type: ignore[attr-defined]
    rt = SqlAlchemyFederationRuntime.__new__(SqlAlchemyFederationRuntime)
    rt._con = proxied  # type: ignore[attr-defined]
    rt._con_lock = threading.Lock()  # type: ignore[attr-defined]

    # Production path: run()'s run_in_executor work runs inline on the request's connection loop,
    # so the request deadline bound by cl.run(timeout=...) is visible to it.
    with connection_loop() as cl, pytest.raises(TimeoutError):
        cl.run(rt.run("SELECT 1"), timeout=_BUDGET)
    b.assert_cancelled_by_its_deadline()


def test_sqlalchemy_cancel_dispatch_per_driver() -> None:
    from provisa.executor.statement_cancel import dbapi_cancel

    def _no_side() -> Any:
        pytest.fail("only the MySQL drivers open a side connection")

    b = _Blocker()
    for module in (
        "psycopg2.extensions",
        "psycopg",
        "oracledb.connection",
        "hdbcli.dbapi",
        "vertica_python.vertica.connection",
    ):
        assert dbapi_cancel(_fake_dbapi_conn(module, b), None, _no_side) is not None
    cur = type("C", (), {"cancel": lambda self: None})()
    assert dbapi_cancel(_fake_dbapi_conn("pyodbc", b), cur, _no_side) == cur.cancel
    with pytest.raises(RuntimeError, match="create it before execute"):
        dbapi_cancel(_fake_dbapi_conn("pyodbc", b), None, _no_side)
    assert dbapi_cancel(_fake_dbapi_conn("ibm_db_dbi", b), None, _no_side) is None


def test_sqlalchemy_exasol_aborts_via_its_pyexasol_connection() -> None:
    from provisa.executor.statement_cancel import dbapi_cancel

    b = _Blocker()

    class _PyExa:
        def abort_query(self) -> None:
            b.cancel()

    class Connection:
        connection = _PyExa()

    Connection.__module__ = "exasol.driver.websocket._connection"
    cancel = dbapi_cancel(Connection(), None, lambda: pytest.fail("no side connection"))
    assert cancel is not None

    def _blocking() -> None:
        with request_deadline.cancel_on_deadline(cancel):
            b.block()

    _expect_deadline_cancel(_blocking, b)


#: The SingleStore aggregator serving the fake statement's connection and its kill's side connection.
_AGGREGATOR = 175


def _fake_mysql_conn(module: str, thread_id: int, b: _Blocker) -> Any:
    """A MySQL-protocol connection whose server thread is ``thread_id``. MySQL's handshake carries
    it; SingleStore's carries an id its KILL does not know, and CONNECTION_ID() answers it, with
    the aggregator that holds it (``@@aggregator_id``)."""
    singlestore = module.startswith("singlestoredb")

    class Connection:
        def thread_id(self) -> int:
            return 2147483648 + thread_id if singlestore else thread_id

        def cursor(self) -> Any:
            class _Cur:
                description = None

                def execute(self, sql: str, *_: Any) -> None:
                    if singlestore and sql == "SELECT CONNECTION_ID(), @@aggregator_id":
                        return
                    b.block()

                def fetchall(self) -> list[tuple[int, int]]:
                    return [(thread_id, _AGGREGATOR)]

                def close(self) -> None:
                    pass

            return _Cur()

        def commit(self) -> None:
            pass

    Connection.__module__ = module
    return Connection()


@pytest.mark.parametrize(
    "module", ["pymysql.connections", "MySQLdb.connections", "singlestoredb.mysql.connection"]
)
def test_sqlalchemy_mysql_kills_the_query_thread_on_a_side_connection(module) -> None:
    from provisa.core.connection_loop import connection_loop
    from provisa.federation.sqlalchemy_runtime import SqlAlchemyFederationRuntime

    b = _Blocker()
    killed: list[str] = []
    probed: list[str] = []
    side_closed: list[bool] = []

    class _Side:
        def cursor(self) -> Any:
            class _C:
                def execute(self, sql: str) -> None:
                    # A SingleStore kill first asks which aggregator serves its side connection.
                    if sql == "SELECT @@aggregator_id":
                        probed.append(sql)
                        return
                    killed.append(sql)
                    b.cancel()

                def fetchall(self) -> list[tuple[int]]:
                    return [(_AGGREGATOR,)]

                def close(self) -> None:
                    pass

            return _C()

        def close(self) -> None:
            side_closed.append(True)

    dbapi = _fake_mysql_conn(module, 4242, b)
    proxied = type(
        "_Proxied",
        (),
        {
            "cursor": lambda self: dbapi.cursor(),
            "commit": lambda self: None,
            # run() rolls the held connection back after a failed statement (REQ-1912).
            "rollback": lambda self: None,
        },
    )()
    proxied.dbapi_connection = dbapi  # type: ignore[attr-defined]
    rt = SqlAlchemyFederationRuntime.__new__(SqlAlchemyFederationRuntime)
    rt._con = proxied  # type: ignore[attr-defined]
    rt._con_lock = threading.Lock()  # type: ignore[attr-defined]
    rt._open_side_conn = lambda: _Side()  # type: ignore[method-assign]

    with connection_loop() as cl, pytest.raises(TimeoutError):
        cl.run(rt.run("SELECT SLEEP(10)"), timeout=_BUDGET)
    assert killed == ["KILL QUERY 4242"]
    assert probed == (["SELECT @@aggregator_id"] if module.startswith("singlestoredb") else [])
    assert side_closed == [True]
    b.assert_cancelled_by_its_deadline()


def test_sqlalchemy_pyodbc_stream_registers_cursor_cancel_before_execute() -> None:
    from provisa.federation.sqlalchemy_runtime import SqlAlchemyFederationRuntime

    b = _Blocker()

    class Cursor:
        description = None

        def cancel(self) -> None:
            b.cancel()

        def execute(self, *_: Any) -> None:
            b.block()

        def close(self) -> None:
            pass

    class Connection:
        def cursor(self) -> Cursor:
            return Cursor()

    Connection.__module__ = "pyodbc"
    dbapi = Connection()
    closed: list[bool] = []

    class _SaConn:
        connection = type("_PC", (), {"dbapi_connection": dbapi})()

        def execution_options(self, **_: Any) -> "_SaConn":
            return self

        def exec_driver_sql(self, *_: Any) -> Any:
            pytest.fail("pyodbc must stream on its own cursor, not through exec_driver_sql")

        def close(self) -> None:
            closed.append(True)

    rt = SqlAlchemyFederationRuntime.__new__(SqlAlchemyFederationRuntime)
    rt._sa = type("_Eng", (), {"connect": lambda self: _SaConn()})()  # type: ignore[attr-defined]
    _expect_deadline_cancel(lambda: rt.run_sync("SELECT 1"), b)
    assert closed == [True]  # the connection is released when setup fails


# -- Trino (DBAPI and Flight SQL) --------------------------------------------------------------


def test_trino_execute_cancels_its_cursor() -> None:
    """REQ-2194: the engine read (through the Zaychik proxy) cancels its ADBC cursor."""
    import pyarrow as pa

    from provisa.executor.trino_flight import execute_trino_flight

    b = _Blocker()

    class _Cur:
        def adbc_cancel(self) -> None:
            b.cancel()

        def execute(self, sql: str, *_: Any) -> None:
            if sql == "SELECT x FROM t":
                b.block()

        def fetch_arrow_table(self) -> pa.Table:
            return pa.table({})

        def close(self) -> None:
            pass

    conn = type("_Conn", (), {"cursor": lambda self: _Cur()})()
    execute_trino_flight(conn, authored("SELECT warm", "trino"))  # first call pays module imports
    _expect_deadline_cancel(
        lambda: execute_trino_flight(conn, authored("SELECT x FROM t", "trino")), b
    )


def test_trino_flight_arrow_cancels_its_adbc_cursor() -> None:
    from provisa.executor.trino_flight import execute_trino_flight_arrow

    b = _Blocker()

    class _Cur:
        def adbc_cancel(self) -> None:
            b.cancel()

        def execute(self, *_: Any) -> None:
            b.block()

        def close(self) -> None:
            pass

    conn = type("_Conn", (), {"cursor": lambda self: _Cur()})()
    _expect_deadline_cancel(
        lambda: execute_trino_flight_arrow(conn, authored("SELECT 1", "trino")), b
    )
