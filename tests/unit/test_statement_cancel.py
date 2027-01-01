# Copyright (c) 2026 Kenneth Stott
# Canary: 0345c650-f842-4c1c-b09b-ab865c84b3d9
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A request that ends early stops its statement in the database, through each driver's own cancel
(REQ-2282: Cancel stops their running queries). Each statement blocks until its driver's cancel is
called, as the database would hold it."""

# Requirements: REQ-1882, REQ-1905, REQ-2282

from __future__ import annotations

import asyncio
import json
import re
import sqlite3
import sys
import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest

from provisa.core import request_deadline
from provisa.core.connection_loop import connection_loop
from tests.bound_statements import authored

_BUDGET = 0.4
_HELD = 10.0
# For a statement sent over HTTP: a request that ends before it has sent one has nothing to cancel,
# and the first read of a process imports its client and builds its TLS context before it sends.
_SENT_BUDGET = 2.0


class _Statement:
    """A statement the database runs until it is cancelled."""

    def __init__(self) -> None:
        self.cancelled = threading.Event()
        self.by: list[Any] = []

    def cancel(self, *by: Any) -> None:
        self.by += by
        self.cancelled.set()

    def run(self) -> None:
        if not self.cancelled.wait(_HELD):
            pytest.fail("the statement was never cancelled")
        raise RuntimeError("cancelled by the driver")


def _ends_early(run: Any, budget: float = _BUDGET) -> None:
    """``run`` (a coroutine function, or a plain one) as a request whose deadline passes."""
    with pytest.raises(TimeoutError):
        if asyncio.iscoroutinefunction(run):
            with connection_loop() as loop:
                loop.run(run(), timeout=budget)
        else:
            with request_deadline.within(budget):
                run()


# -- the drivers read through SQLAlchemy: Redshift, SAP HANA, SQLite, Trino, a JDBC source's own --


class _Connection:
    """SQLite's connection as another driver's: a statement naming ``held`` runs until it is
    cancelled, and any other (the dialect's own first reads) is SQLite's."""

    def __init__(self, statement: _Statement) -> None:
        self._real = sqlite3.connect(":memory:", check_same_thread=False)
        self._statement = statement

    def cursor(self) -> Any:
        return _Cursor(self._real.cursor(), self._statement)

    def cancel(self) -> None:
        self._statement.cancel("connection")

    def __getattr__(self, name: str) -> Any:
        return getattr(self._real, name)


class _Cursor:
    def __init__(self, real: sqlite3.Cursor, statement: _Statement) -> None:
        self._real = real
        self._statement = statement

    def execute(self, sql: str, *args: Any) -> None:
        if "held" in sql:
            self._statement.run()
        self._real.execute(sql, *args)

    def cancel(self) -> None:
        self._statement.cancel("cursor")

    def __getattr__(self, name: str) -> Any:
        return getattr(self._real, name)


def _sqlalchemy_driver(module: str, statement: _Statement) -> Any:
    from sqlalchemy import create_engine

    from provisa.executor.drivers.sqlalchemy_driver import SQLAlchemyDriver

    connection = type("Connection", (_Connection,), {"__module__": module})
    driver = SQLAlchemyDriver("test")
    driver._engine = create_engine("sqlite://", creator=lambda: connection(statement))
    return driver


_THROUGH = [
    ("psycopg2.extensions", "connection"),  # Redshift
    ("hdbcli.dbapi", "connection"),  # SAP HANA
    ("trino.dbapi", "cursor"),
    ("a_jdbc_sources.own_driver", "cursor"),
]


@pytest.mark.parametrize(("module", "through"), _THROUGH)
def test_a_sqlalchemy_read_is_cancelled_through_its_driver(module, through):
    statement = _Statement()
    driver = _sqlalchemy_driver(module, statement)

    async def read() -> None:
        await driver.execute(authored("SELECT * FROM held"))

    _ends_early(read)
    assert statement.by == [through]


@pytest.mark.parametrize(("module", "through"), _THROUGH)
def test_a_sqlalchemy_stream_is_cancelled_while_its_statement_starts(module, through):
    statement = _Statement()
    driver = _sqlalchemy_driver(module, statement)

    async def read() -> None:
        await driver.open_stream(authored("SELECT * FROM held"))

    _ends_early(read)
    assert statement.by[0] == through


_COUNTING = (
    "WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n WHERE i < 2000000000) "
    "SELECT count(*) FROM n"
)


@pytest.mark.parametrize("read", ["execute", "open_stream"])
def test_a_sqlite_statement_is_interrupted(read, tmp_path):
    from provisa.executor.drivers.sqlalchemy_driver import SQLAlchemyDriver

    (tmp_path / "a.db").touch()  # REQ-1660: a read makes no file

    async def run() -> None:
        driver = SQLAlchemyDriver("sqlite")
        await driver.connect("", 0, str(tmp_path / "a.db"), "", "")
        await getattr(driver, read)(authored(_COUNTING, "sqlite", driver.bind_style))

    started = time.monotonic()
    _ends_early(run)
    assert time.monotonic() - started < _HELD  # uninterrupted, SQLite counts for minutes


def test_a_sqlite_write_is_interrupted(tmp_path):
    from provisa.executor.drivers.sqlalchemy_driver import SQLAlchemyDriver

    path = tmp_path / "a.db"
    with sqlite3.connect(path) as made:
        made.execute("CREATE TABLE counted (n INTEGER)")

    async def run() -> None:
        driver = SQLAlchemyDriver("sqlite")
        await driver.connect("", 0, str(path), "", "")
        sql = f"INSERT INTO counted {_COUNTING}"
        await driver.execute(authored(sql, "sqlite", driver.bind_style))

    started = time.monotonic()
    _ends_early(run)
    assert time.monotonic() - started < _HELD
    with sqlite3.connect(path) as after:
        assert after.execute("SELECT count(*) FROM counted").fetchone() == (0,)


def test_a_kill_goes_over_a_connection_outside_the_pool():
    """A full pool does not hold up the cancel of a statement on one of its connections."""
    from sqlalchemy import create_engine
    from sqlalchemy.pool import QueuePool

    from provisa.executor.statement_cancel import sqlalchemy_cancel

    said: list[str] = []

    class Connection(_Connection):
        def thread_id(self) -> int:
            return 42

        def cursor(self) -> Any:
            return Cursor(self._real.cursor(), self._statement)

    class Cursor(_Cursor):
        def execute(self, sql: str, *args: Any) -> None:
            if sql.startswith("KILL"):
                said.append(sql)
            else:
                super().execute(sql, *args)

    Connection.__module__ = "pymysql.connections"
    engine = create_engine(
        "sqlite://",
        creator=lambda: Connection(_Statement()),
        poolclass=QueuePool,
        pool_size=1,
        max_overflow=0,
        pool_timeout=0.1,
    )
    with engine.connect() as conn:
        cancel = sqlalchemy_cancel(conn)
        cancel()
        assert said == []  # nothing has started on the connection
        conn.exec_driver_sql("CREATE TABLE t (id INTEGER)")
        cancel()
    assert said == ["KILL QUERY 42"]


@pytest.mark.parametrize("read", ["execute", "open_stream", "engine"])
def test_a_singlestore_statement_is_killed_on_its_own_aggregator(read):
    """A SingleStore workspace serves its connections from several aggregators behind one address,
    and ``KILL QUERY`` knows only the threads of the aggregator it runs on (warehouse run
    49561420268: ``KILL QUERY 2147497510`` answered 1094 "Unknown thread id" from another one). The
    kill names the statement's CONNECTION_ID() and goes over a second connection that reached the
    statement's aggregator; each that reached another is closed unused. Both are read before the
    statement starts. As a source read through SQLAlchemy, and as the SingleStore engine."""
    import itertools

    from sqlalchemy import create_engine

    from provisa.executor.drivers.sqlalchemy_driver import SQLAlchemyDriver
    from provisa.federation.sqlalchemy_runtime import SqlAlchemyFederationRuntime

    statement = _Statement()
    said: list[tuple[str, int]] = []
    aggregators = itertools.cycle([175, 176, 177, 174])
    opened: list[Connection] = []

    class Connection(_Connection):
        def __init__(self, statement: _Statement) -> None:
            super().__init__(statement)
            self.aggregator = next(aggregators)
            self.closed = False
            opened.append(self)

        def thread_id(self) -> int:
            return 2147491099

        def cursor(self) -> Any:
            return Cursor(self._real.cursor(), self._statement, self)

        def close(self) -> None:
            self.closed = True
            self._real.close()

    class Cursor(_Cursor):
        def __init__(self, real: sqlite3.Cursor, statement: _Statement, conn: Connection) -> None:
            super().__init__(real, statement)
            self._conn = conn

        def execute(self, sql: str, *args: Any) -> None:
            if sql.startswith("KILL"):
                said.append((sql, self._conn.aggregator))
                if self._conn.aggregator != opened[0].aggregator:
                    raise RuntimeError(f"1094: Unknown thread id: {sql.split()[-1]}")
                self._statement.cancel("kill")
            elif sql == "SELECT CONNECTION_ID(), @@aggregator_id":
                assert not statement.cancelled.is_set()  # asked while the connection is idle
                self._real.execute(f"SELECT 7451, {self._conn.aggregator}")
            elif sql == "SELECT @@aggregator_id":
                self._real.execute(f"SELECT {self._conn.aggregator}")
            else:
                super().execute(sql, *args)

    Connection.__module__ = "singlestoredb.connection"
    engine = create_engine("sqlite://", creator=lambda: Connection(statement))

    def run_engine() -> None:
        runtime = SqlAlchemyFederationRuntime(url="sqlite://")
        runtime._sa = engine
        runtime._open_side_conn = lambda: Connection(statement)
        try:
            list(runtime.run_sync("SELECT * FROM held").iter_rows())
        finally:
            runtime.close()

    driver = SQLAlchemyDriver("test")
    driver._engine = engine

    async def run_driver() -> None:
        await getattr(driver, read)(authored("SELECT * FROM held"))

    _ends_early(run_engine if read == "engine" else run_driver)
    assert said == [("KILL QUERY 7451", 175)]
    side = opened[1:]
    assert [c.aggregator for c in side] == [176, 177, 174, 175]
    assert all(c.closed for c in side)


# -- JDBC --------------------------------------------------------------------------------------


class _JdbcConnection:
    """jpype.dbapi2's connection: a cursor holds its prepared statement while it runs."""

    def __init__(self, statement: _Statement) -> None:
        self._statement = statement

    def cursor(self) -> Any:
        cursor = SimpleNamespace(_statement=None, description=None, rowcount=-1)

        def execute(*_: Any) -> None:
            cursor._statement = SimpleNamespace(cancel=lambda: self._statement.cancel("statement"))
            self._statement.run()

        cursor.execute = execute
        cursor.close = lambda: None
        return cursor


@pytest.mark.parametrize("read", ["execute", "open_stream"])
def test_a_jdbc_statement_is_cancelled(read):
    from provisa.executor.drivers.jdbc_source import JdbcSourceDriver
    from provisa.transpiler.bind_style import QMARK

    statement = _Statement()
    driver = JdbcSourceDriver()
    driver.bind_style = QMARK
    driver._jdbc = _JdbcConnection(statement)

    async def run() -> None:
        await getattr(driver, read)(authored("SELECT 1", style=QMARK))

    _ends_early(run)
    assert statement.by == ["statement"]


# -- the services that name a statement: BigQuery, Athena, Snowflake ---------------------------


def test_a_bigquery_source_job_is_cancelled():
    from provisa.executor.drivers.bigquery import BigQueryDriver

    statement = _Statement()
    job = SimpleNamespace(to_arrow=statement.run, cancel=lambda: statement.cancel("job"))
    sent: list[dict] = []

    def query(sql: str, **kw: Any) -> Any:
        sent.append(kw)
        return job

    driver = BigQueryDriver()
    driver._client = SimpleNamespace(query=query)

    async def run() -> None:
        await driver.execute(authored("SELECT 1", "bigquery", driver.bind_style))

    _ends_early(run)
    assert statement.by == ["job"]
    # Sending the statement waits no longer than the request may.
    assert 0 < sent[0]["timeout"] <= _BUDGET and sent[0]["retry"].timeout <= _BUDGET


def test_an_athena_query_is_stopped():
    from provisa.executor.drivers.athena import _ArrowCursor

    statement = _Statement()

    class Cursor(_ArrowCursor):
        def __init__(self) -> None:
            pass

        def _reset_state(self) -> None:
            pass

        def _execute(self, operation: str, parameters: Any = None, **_: Any) -> str:
            return "q-1"

        def _poll(self, query_id: str) -> Any:
            statement.run()

        def _cancel(self, query_id: str) -> None:
            statement.cancel(query_id)

    _ends_early(lambda: Cursor().execute("SELECT 1"))
    assert statement.by == ["q-1"]


class _SnowflakeConnection:
    """The connector's connection and cursor: a statement sent without waiting answers its id."""

    def __init__(self, statement: _Statement, runs: int | None = None) -> None:
        self.statement = statement
        self.left = runs
        self.read: list[str] = []
        self.description = None
        self.sfqid = None

    def cursor(self) -> Any:
        return self

    def execute(self, *_: Any, **__: Any) -> None:
        self.statement.run()

    def execute_async(self, sql: str, params: Any = None) -> dict[str, str]:
        return {"queryId": "q-1"}

    def get_query_status(self, query_id: str) -> bool:
        if self.left is None:
            return not self.statement.cancelled.is_set()
        self.left -= 1
        return self.left > 0

    def is_still_running(self, status: bool) -> bool:
        return status

    def query_result(self, query_id: str) -> None:
        self.read.append(query_id)

    def abort_query(self, query_id: str) -> None:
        self.statement.cancel(query_id)

    def close(self) -> None:
        pass


@pytest.mark.parametrize("read", ["execute", "open_stream"])
def test_a_snowflake_source_statement_is_aborted(read):
    from provisa.executor.drivers.snowflake import SnowflakeDriver

    statement = _Statement()
    driver = SnowflakeDriver()
    driver._conn = _SnowflakeConnection(statement)

    async def run() -> None:
        await getattr(driver, read)(authored("SELECT 1", "snowflake", driver.bind_style))

    _ends_early(run)
    assert statement.by == ["q-1"]


def test_a_snowflake_statement_in_time_is_waited_for_and_its_result_read():
    from provisa.executor.drivers.snowflake import run_cancellable

    conn = _SnowflakeConnection(_Statement(), runs=3)
    with request_deadline.within(_HELD):
        run_cancellable(conn, conn, "SELECT 1")
    assert (conn.read, conn.left, conn.statement.by) == (["q-1"], 0, [])


def test_a_statement_ended_while_it_is_being_sent_is_cancelled_once_it_has_its_name():
    stopped: list[str] = []
    sending = threading.Event()

    def submit() -> str:
        dl = request_deadline.current()
        assert dl is not None
        sending.set()
        while not dl.fired:
            time.sleep(0.01)
        time.sleep(0.5)  # past the moment the watchdog raises in a thread still at work
        return "named"

    with pytest.raises(TimeoutError), request_deadline.within(0.1):
        with request_deadline.submitted(submit, stopped.append):
            pytest.fail("the request had ended")
    assert sending.is_set() and stopped == ["named"]


# -- Trino over its DB-API ----------------------------------------------------------------------


class _TrinoCursor:
    """Trino's cursor: ``cancel`` reaches a statement only once its address has been answered."""

    def __init__(self, statement: _Statement, *, answers_after_cancel: bool = False) -> None:
        self._statement = statement
        self._late = answers_after_cancel
        self._addressed = not answers_after_cancel
        self.calls = 0

    def execute(self, *_: Any) -> None:
        if self._late:
            while not self.calls:
                time.sleep(0.01)
            self._addressed = True
            raise RuntimeError("the statement had only started")

    def fetchall(self) -> list:
        self._statement.run()
        return []

    def cancel(self) -> None:
        self.calls += 1
        if self._addressed:
            self._statement.cancel("cursor")


@pytest.mark.parametrize("late", [False, True])
def test_a_trino_session_statement_is_cancelled(late):
    from provisa.executor.session import EngineSession
    from provisa.executor.statement_cancel import trino_cancellable

    statement = _Statement()
    cursor = _TrinoCursor(statement, answers_after_cancel=late)
    session = EngineSession(
        SimpleNamespace(cursor=lambda: cursor), dialect="trino", cancellable=trino_cancellable
    )
    _ends_early(lambda: session.execute("SELECT 1").fetchall())
    assert set(statement.by) == {"cursor"}


def test_the_trino_backend_gives_its_sessions_the_cancel(monkeypatch):
    from provisa.executor.statement_cancel import trino_cancellable
    from provisa.federation import trino_lifecycle
    from provisa.federation.backend import TrinoBackend

    monkeypatch.setattr(
        trino_lifecycle, "connect", lambda *_a, **_k: SimpleNamespace(close=lambda: None)
    )
    backend = TrinoBackend.__new__(TrinoBackend)
    with backend.isolated_sync(SimpleNamespace(engine_conn_kwargs={})) as session:
        assert session._cancellable is trino_cancellable


def test_a_trino_redirect_write_is_cancelled(monkeypatch):
    import sqlglot

    from provisa.executor import trino_write

    statement = _Statement()
    conn = SimpleNamespace(cursor=lambda: _TrinoCursor(statement))
    tree = sqlglot.parse_one("SELECT 1 AS a", read="trino")
    _ends_early(lambda: trino_write.execute_ctas_redirect(conn, tree))
    assert set(statement.by) == {"cursor"}


# -- Firebird -----------------------------------------------------------------------------------


def test_a_firebird_statement_is_cancelled_on_its_attachment(monkeypatch):
    """firebird-driver comes with an extra, so its constants are stood in for."""
    types: Any = ModuleType("firebird.driver.types")
    types.CancelType = SimpleNamespace(RAISE="raise")
    for name in ("firebird", "firebird.driver"):
        monkeypatch.setitem(sys.modules, name, ModuleType(name))
    monkeypatch.setitem(sys.modules, "firebird.driver.types", types)
    from provisa.executor.statement_cancel import dbapi_cancel

    said: list[Any] = []
    connection = type("Connection", (), {"__module__": "firebird.driver.core"})()
    connection._att = SimpleNamespace(cancel_operation=said.append)
    cancel = dbapi_cancel(connection, None, lambda: pytest.fail("no side connection"))
    assert cancel is not None
    cancel()
    assert said == [types.CancelType.RAISE]


# -- Neo4j: its HTTP transaction API ------------------------------------------------------------


@contextmanager
def _neo4j(*, unlisted_looks: int = 0):
    """Neo4j's transaction API: a ``RETURN held`` statement runs until its transaction is
    terminated, found by the parameters it carries. The first ``unlisted_looks`` looks for it
    come before Neo4j lists it."""
    statement = _Statement()
    looks: list[str] = []
    running: dict[str, dict] = {}
    seen: list[dict] = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_: Any) -> None:
            pass

        def do_POST(self) -> None:
            length = int(self.headers["Content-Length"])
            [sent] = json.loads(self.rfile.read(length))["statements"]
            seen.append(sent)
            cypher, parameters = sent["statement"], sent["parameters"]
            rows: list[str] = []
            if cypher.startswith("SHOW TRANSACTIONS"):
                looks.append(parameters["of"])
                if len(looks) > unlisted_looks:
                    rows = [t for t, p in running.items() if parameters["of"] in p.values()]
            elif cypher.startswith("TERMINATE TRANSACTIONS"):
                rows = parameters["ids"]
                statement.cancel(*rows)
            else:
                running["neo4j-transaction-7"] = parameters
                statement.cancelled.wait(_HELD)
            body = json.dumps(
                {
                    "results": [{"columns": ["c"], "data": [{"row": [r]} for r in rows]}],
                    "errors": [],
                }
            ).encode()
            try:
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass  # the cancelled statement's client has gone

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.server_address[1], statement, seen
    finally:
        statement.cancelled.set()
        server.shutdown()
        server.server_close()


def _read_table(port: int) -> Any:
    from provisa.api_source.caller import call_api
    from provisa.neo4j.source import Neo4jSourceConfig, build_api_source, build_endpoint

    cfg = Neo4jSourceConfig(source_id="n", host="127.0.0.1", port=port, database="neo4j")
    endpoint = build_endpoint(cfg, "held", "RETURN held", [])
    return lambda: call_api(endpoint, {}, build_api_source(cfg).base_url)


def _read_driver(port: int) -> Any:
    from provisa.executor.drivers.neo4j import Neo4jDriver
    from provisa.transpiler.bind_style import CYPHER, BoundStatement

    async def read() -> None:
        driver = Neo4jDriver()
        await driver.connect("127.0.0.1", port, "neo4j", "", "")
        await driver.execute(BoundStatement("RETURN held", (), CYPHER))

    return read


def _read_preview(port: int) -> Any:
    from provisa.neo4j.preview import preview_query

    return lambda: preview_query(f"http://127.0.0.1:{port}", "neo4j", "RETURN held")


@pytest.mark.parametrize("reader", [_read_table, _read_driver, _read_preview])
def test_a_neo4j_statement_is_terminated(reader):
    with _neo4j() as (port, statement, _seen):
        read = reader(port)

        async def run() -> None:
            await read()

        _ends_early(run, _SENT_BUDGET)
        # The request has its answer while the cancel is on its way.
        assert statement.cancelled.wait(_HELD)
        assert statement.by == ["neo4j-transaction-7"]


@pytest.mark.parametrize("reader", [_read_table, _read_driver, _read_preview])
def test_a_neo4j_statement_not_listed_yet_is_terminated_once_it_is(reader):
    """A request can end while its statement is on its way to Neo4j: the first looks find no
    transaction, and the statement starts after them."""
    with _neo4j(unlisted_looks=3) as (port, statement, _seen):
        read = reader(port)

        async def run() -> None:
            await read()

        _ends_early(run, _SENT_BUDGET)
        assert statement.cancelled.wait(_HELD)
        assert statement.by == ["neo4j-transaction-7"]


# -- Qdrant: a time limit, no cancel ------------------------------------------------------------


@pytest.mark.parametrize(("budget", "limit"), [(1.5, 2), (60, 5), (None, None)])
def test_a_qdrant_read_carries_what_is_left_of_the_request(budget, limit):
    from provisa.qdrant.fetch import call_limit

    if budget is None:
        assert call_limit() is None
        return
    with request_deadline.within(budget):
        assert call_limit() == limit


def test_every_qdrant_read_carries_the_limit():
    from provisa.qdrant import fetch

    class Client:
        def __init__(self) -> None:
            self.limits: dict[str, Any] = {}

        def __getattr__(self, name: str) -> Any:
            def call(**kw: Any) -> Any:
                self.limits[name] = kw.get("timeout")
                if name == "scroll":
                    return [], None
                return [] if name != "query_points" else SimpleNamespace(points=[])

            return call

    client = Client()
    conn: Any = SimpleNamespace(client=lambda: client)
    with request_deadline.within(60):
        fetch.sample(conn, "docs", 5)
        fetch.retrieve(conn, "docs", [1], False)
        fetch.search(
            conn,
            "docs",
            query=[0.1],
            using=None,
            query_filter=None,
            limit=1,
            score_threshold=None,
            vectors=False,
        )
        one = {"collection": "docs", "query": [0.1], "using": None, "filter": None}
        fetch.search_each(conn, [{**one, "limit": 1, "score_threshold": None}], vectors=False)
    assert client.limits == {"scroll": 5, "retrieve": 5, "query_points": 5, "query_batch_points": 5}


# -- the drivers with no cancel -------------------------------------------------------------------


def test_the_docs_name_every_driver_with_no_cancel():
    from provisa.executor.statement_cancel import NO_CANCEL

    page = (Path(__file__).parents[2] / "docs" / "engines.md").read_text()
    table = re.search(
        r"<!-- no-statement-cancel:begin -->\n(.*)\n<!-- no-statement-cancel:end -->", page, re.S
    )
    assert table is not None
    rows = [tuple(c.strip() for c in r.strip("|").split("|")) for r in table[1].splitlines()[2:]]
    assert rows == list(NO_CANCEL.items())


@pytest.mark.parametrize(
    ("module", "named"), [("ibm_db_dbi", "IBM Db2 engine"), ("pymonetdb.sql", "MonetDB engine")]
)
def test_a_driver_named_as_having_no_cancel_is_given_none(module, named):
    from provisa.executor.statement_cancel import NO_CANCEL, dbapi_cancel

    connection = type("Connection", (), {"__module__": module})()
    assert named in NO_CANCEL
    assert dbapi_cancel(connection, None, lambda: pytest.fail("no side connection")) is None
