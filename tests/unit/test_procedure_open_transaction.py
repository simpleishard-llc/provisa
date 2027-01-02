# Copyright (c) 2026 Kenneth Stott
# Canary: 5d0f7c86-6a55-4f0e-9a3b-0c6a5f1d2e47
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-205: a stored procedure that ends with its transaction open never leaves it to the next
statement of the connection: the transaction is rolled back and the caller is told its work was
not committed. Each driver over a stand-in that keeps its server's transaction rules; the real
servers are in tests/integration/test_procedure_open_transaction.py."""

# Requirements: REQ-205

from __future__ import annotations

import asyncio
import contextlib
import socket
import struct
import sys
import threading
from collections.abc import Awaitable, Callable, Iterator
from types import FrameType, SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from provisa.api.admin.introspect import DiscoveredRoutine
from provisa.api.errors import ApiError
from provisa.core import request_deadline
from provisa.core.procedure import ProcedureParameter
from provisa.executor.drivers.jdbc_source import JdbcSourceDriver
from provisa.executor.drivers.mysql import MySQLDriver
from provisa.executor.drivers.mysql_rust import MySQLRustDriver
from provisa.executor.drivers.row_load import RowLoad
from provisa.executor.function_dispatch import dispatch_function
from provisa.executor.pool import SourcePool
from provisa.otel_compat import MemoryUdfTraceSink
from provisa.transpiler.bind_style import BoundStatement
from provisa.transpiler.procedure_call import procedure_call

_NOT_COMMITTED = "its work was not committed"
_INSERT = "INSERT INTO t VALUES (1)"


def _call(dialect: str, name: str):
    return procedure_call(dialect, "shop", name, (ProcedureParameter("a", "in", "int"),), {"a": 1})


def _insert(driver: Any) -> BoundStatement:
    return BoundStatement(_INSERT, (), driver.bind_style)


# -- MySQL ------------------------------------------------------------------------------------------

_IN_TRANSACTION, _AUTOCOMMIT = 1, 2


class _MySQLServer:
    """A MySQL server of one behavior per procedure name. ``log`` holds each connection's
    statements and whether each ran inside a transaction that nothing commits."""

    def __init__(self) -> None:
        self.log: list[tuple[int, str, str]] = []
        self._listener = socket.create_server(("127.0.0.1", 0))
        self.port = self._listener.getsockname()[1]
        threading.Thread(target=self._accept, daemon=True).start()

    def close(self) -> None:
        self._listener.close()

    def _accept(self) -> None:
        number = 0
        while True:
            try:
                sock, _ = self._listener.accept()
            except OSError:  # the test closed the listener
                return
            number += 1
            threading.Thread(target=self._serve, args=(sock, number), daemon=True).start()

    def _serve(self, sock: socket.socket, number: int) -> None:
        reader = sock.makefile("rb")
        status = _AUTOCOMMIT

        def send(seq: int, payload: bytes) -> None:
            sock.sendall(struct.pack("<I", len(payload))[:3] + bytes([seq]) + payload)

        def read() -> tuple[int, bytes] | None:
            head = reader.read(4)
            if len(head) < 4:
                return None
            return head[3], reader.read(head[0] | head[1] << 8 | head[2] << 16)

        def ok(seq: int) -> None:
            send(seq, b"\0\1\0" + struct.pack("<HH", status, 0))

        caps = 0x0F | 0x200 | 0x2000 | 0x8000 | 0x80000 | 0x20000 | 0x10000
        send(
            0,
            b"\x0a8.0.0\0"
            + struct.pack("<I", number)
            + b"A" * 8
            + b"\0"
            + struct.pack("<HBHH", caps & 0xFFFF, 0x2D, status, caps >> 16)
            + bytes([21])
            + b"\0" * 10
            + b"B" * 12
            + b"\0mysql_native_password\0",
        )
        signed_in = read()
        assert signed_in is not None
        ok(signed_in[0] + 1)
        while (sent := read()) is not None:
            command, text = sent[1][0], sent[1][1:].decode()
            if command == 0x01:
                return
            if command == 0x0E:  # COM_PING answers the status
                ok(1)
                continue
            held = status & _IN_TRANSACTION or not status & _AUTOCOMMIT
            self.log.append((number, text, "held" if held else "committed"))
            if "`fails`" in text or "`leaves`" in text:
                status |= _IN_TRANSACTION
            if "`manual`" in text:
                status &= ~_AUTOCOMMIT
            if "fails`" in text:  # an error packet carries no status
                send(1, b"\xff" + struct.pack("<H", 1062) + b"#23000Duplicate entry 'SECRET'")
            else:
                ok(1)


@pytest.fixture
def mysql() -> Iterator[_MySQLServer]:
    server = _MySQLServer()
    yield server
    server.close()


@contextlib.asynccontextmanager
async def _connected(cls: type, server: _MySQLServer):
    driver = cls()
    await driver.connect("127.0.0.1", server.port, "d", "u", "p", min_pool=1, max_pool=1)
    try:
        yield driver
    finally:
        await driver.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("cls", [MySQLDriver, MySQLRustDriver])
@pytest.mark.parametrize("name", ["fails", "leaves", "manual"])
async def test_mysql_the_next_write_is_committed_and_the_caller_is_told(mysql, cls, name):
    async with _connected(cls, mysql) as driver:
        with pytest.raises(RuntimeError, match=_NOT_COMMITTED) as told:
            await driver.call_procedure(_call("mysql", name))
        assert "SECRET" not in str(told.value)
        assert (await driver.execute(_insert(driver))).rowcount == 1
    assert [how for _n, text, how in mysql.log if text == _INSERT] == ["committed"]


@pytest.mark.asyncio
@pytest.mark.parametrize("cls", [MySQLDriver, MySQLRustDriver])
async def test_mysql_a_procedure_that_ends_its_transaction_keeps_its_connection(mysql, cls):
    async with _connected(cls, mysql) as driver:
        await driver.call_procedure(_call("mysql", "commits"))
        with pytest.raises(Exception) as told:
            await driver.call_procedure(_call("mysql", "onlyfails"))
        assert _NOT_COMMITTED not in str(told.value)
        await driver.execute(_insert(driver))
    used = {n for n, text, _how in mysql.log if text == _INSERT or text.startswith("CALL")}
    assert len(used) == 1


# -- SQL Server -------------------------------------------------------------------------------------


class _Transactions:
    """A session of SQL Server's (``tsql``) or MySQL's: what it wrote, and what it holds open."""

    def __init__(self, failure: type[Exception]) -> None:
        self.failure = failure
        self.open = 0
        self.held: list[str] = []
        self.saved: list[str] = []
        self.ran: list[str] = []
        self.autocommit = True
        self.closed = False
        self.dead = False

    def run(self, text: str) -> int | None:
        """``text`` run; the one number it answers, None for a statement with no rows."""
        self.ran.append(text)
        if self.dead:
            raise self.failure("the connection is lost")
        if "leaves" in text or "fails" in text:
            self.open = 1
        if "manual" in text:
            self.autocommit = False
        if "dies" in text:
            self.dead = True
        if "fails" in text or "dies" in text:
            raise self.failure("Duplicate entry 'SECRET'")
        if text == "SELECT @@TRANCOUNT":
            return self.open
        if text.startswith("ROLLBACK"):
            self.open, self.held = 0, []
        if text == "SET autocommit = 1":
            self.autocommit = True
        if text == "SAVEPOINT provisa_left_open":
            return None
        if text == "RELEASE SAVEPOINT provisa_left_open" and not self.open and self.autocommit:
            raise _SavepointMissing("SAVEPOINT provisa_left_open does not exist")
        if text.startswith("INSERT"):
            (self.held if self.open or not self.autocommit else self.saved).append(text)
        return None


class _SavepointMissing(Exception):
    def getErrorCode(self) -> int:
        return 1305


class _OdbcCursor:
    description = None
    rowcount = 1

    def __init__(self, session: _Transactions) -> None:
        self._session = session
        self._answer: int | None = None

    def execute(self, text, *_values):
        self._answer = self._session.run(text)

    def fetchone(self):
        return None if self._answer is None else (self._answer,)

    def nextset(self):
        return False

    def cancel(self):
        return None

    def close(self):
        return None


@pytest.fixture
def sqlserver(monkeypatch):
    """A driver whose every connection is an _Transactions; the sessions it opened."""
    module = pytest.importorskip("provisa.executor.drivers.sqlserver")
    sessions: list[_Transactions] = []

    def connect(*_args, **_kwargs):
        session = _Transactions(module.pyodbc.ProgrammingError)
        sessions.append(session)
        # pyodbc's rollback() ends no transaction the server's own BEGIN opened under autocommit.
        return SimpleNamespace(
            cursor=lambda: _OdbcCursor(session),
            rollback=lambda: None,
            close=lambda: setattr(session, "closed", True),
        )

    monkeypatch.setattr(module.pyodbc, "connect", connect)
    monkeypatch.setattr(module, "mssql_connection", lambda conn: conn)
    return module.SQLServerDriver(), sessions


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["fails", "leaves"])
async def test_sql_server_the_next_write_is_committed_and_the_caller_is_told(sqlserver, name):
    driver, sessions = sqlserver
    await driver.connect("h", 1, "d", "u", "p", min_pool=1, max_pool=1)
    with pytest.raises(RuntimeError, match=_NOT_COMMITTED) as told:
        await driver.call_procedure(_call("tsql", name))
    assert "SECRET" not in str(told.value)
    await driver.execute(_insert(driver))
    assert sessions[-1].saved == [_INSERT]
    assert all(not s.open for s in sessions)


@pytest.mark.asyncio
async def test_sql_server_a_connection_that_cannot_say_is_closed(sqlserver):
    """The source's own error is the one told."""
    driver, sessions = sqlserver
    await driver.connect("h", 1, "d", "u", "p", min_pool=1, max_pool=1)
    with pytest.raises(Exception) as told:
        await driver.call_procedure(_call("tsql", "dies"))
    assert "is lost" not in str(told.value)
    assert sessions[0].closed
    await driver.execute(_insert(driver))
    assert sessions[1].saved == [_INSERT]


@pytest.mark.asyncio
async def test_sql_server_a_procedure_with_none_open_keeps_its_connection(sqlserver):
    driver, sessions = sqlserver
    await driver.connect("h", 1, "d", "u", "p", min_pool=1, max_pool=1)
    await driver.call_procedure(_call("tsql", "commits"))
    await driver.execute(_insert(driver))
    assert len(sessions) == 1


# -- a jdbc: URL's one connection -------------------------------------------------------------------


class _JavaConnection:
    """java.sql.Connection over a session: its rollback() refuses under autocommit, as JDBC's."""

    def __init__(self, session: _Transactions) -> None:
        self._session = session
        self._manual = False
        self.rolled_back = 0

    def createStatement(self):
        answered: list[int | None] = []

        def execute(text: str) -> bool:
            answered[:] = [self._session.run(text)]
            return answered[0] is not None

        row = SimpleNamespace(next=lambda: True, getInt=lambda _at: answered[0])
        return SimpleNamespace(execute=execute, getResultSet=lambda: row, close=lambda: None)

    def setAutoCommit(self, on: bool) -> None:
        self._manual = not on

    def getMetaData(self):
        if self._session.closed:
            raise RuntimeError("the connection is closed")
        none = SimpleNamespace(next=lambda: False, close=lambda: None)
        return SimpleNamespace(supportsTransactions=lambda: True, getSchemas=lambda: none)

    def commit(self) -> None:
        assert self._manual

    def rollback(self) -> None:
        if not self._manual:
            raise RuntimeError("rollback() under autocommit")
        self.rolled_back += 1
        self._session.run("ROLLBACK")

    def close(self) -> None:
        self._session.closed = True


class _JdbcCursor(_OdbcCursor):
    def __init__(self, session: _Transactions) -> None:
        super().__init__(session)
        self._statement = SimpleNamespace(
            getMoreResults=lambda: False, getUpdateCount=lambda: -1, cancel=lambda: None
        )

    def executemany(self, text, _rows):
        self._session.run(text)

    def callproc(self, name, values):
        self._session.run(name)
        return values


def _jdbc(dialect: str) -> tuple[JdbcSourceDriver, _Transactions, _JavaConnection]:
    driver = JdbcSourceDriver()
    url = "jdbc:sqlserver://h" if dialect == "tsql" else f"jdbc:{dialect}://h/d"
    driver._settings = SimpleNamespace(url=url, sql_dialect=dialect)  # type: ignore[assignment]
    session = _Transactions(RuntimeError)
    java = _JavaConnection(session)
    driver._jdbc = SimpleNamespace(cursor=lambda: _JdbcCursor(session), _jcx=java)
    from provisa.transpiler.bind_style import QMARK

    driver.bind_style = QMARK
    return driver, session, java


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "dialect,name",
    [
        ("tsql", "fails"),
        ("tsql", "leaves"),
        ("mysql", "fails"),
        ("mysql", "leaves"),
        ("mysql", "manual"),
    ],
)
async def test_jdbc_the_next_write_is_committed_and_the_caller_is_told(dialect, name):
    driver, session, _java = _jdbc(dialect)
    with pytest.raises(RuntimeError, match=_NOT_COMMITTED):
        await driver.call_procedure(_call(dialect, name))
    await driver.execute(_insert(driver))
    assert (session.saved, session.held, session.closed) == ([_INSERT], [], False)


@pytest.mark.asyncio
async def test_jdbc_a_failed_call_of_another_database_is_rolled_back():
    """Db2 and Oracle open no transaction a call can leave, but a failed one is ended."""
    driver, session, java = _jdbc("db2")
    with pytest.raises(RuntimeError):
        await driver.call_procedure(_call("db2", "fails"))
    assert (java.rolled_back, java._manual, session.open) == (1, False, 0)


@pytest.mark.asyncio
@pytest.mark.parametrize("dialect", ["tsql", "mysql", "db2"])
async def test_jdbc_a_call_that_leaves_none_open_answers(dialect):
    driver, session, java = _jdbc(dialect)
    result = await driver.call_procedure(_call(dialect, "commits"))
    assert (result.rows, java.rolled_back, session.closed) == ([], 0, False)


@pytest.mark.asyncio
async def test_jdbc_a_connection_that_cannot_say_is_closed():
    driver, session, _java = _jdbc("tsql")
    with pytest.raises(RuntimeError) as told:
        await driver.call_procedure(_call("tsql", "dies"))
    assert "is lost" not in str(told.value)
    assert session.closed


class _DbApiConnection:
    """jpype.dbapi2's Connection: once closed it refuses every call, close() too."""

    def __init__(self, session: _Transactions) -> None:
        self._session = session
        self._jcx = _JavaConnection(session)

    def _validate(self) -> None:
        if self._session.closed:
            raise RuntimeError("the connection is closed")

    def cursor(self) -> _JdbcCursor:
        self._validate()
        return _JdbcCursor(self._session)

    def close(self) -> None:
        self._validate()
        self._session.closed = True


class _Opens:
    """What opens a jdbc: URL's connections: each one's session, and what each was opened with."""

    def __init__(self) -> None:
        self.sessions: list[_Transactions] = []
        self.asked: list[tuple] = []
        self.refusals: list[Exception] = []
        self.meanwhile: Callable[[], None] = lambda: None

    def __call__(self, *settings: str) -> _DbApiConnection:
        self.asked.append(settings)
        if self.refusals:
            raise self.refusals.pop()
        session = _Transactions(RuntimeError)
        self.sessions.append(session)
        self.meanwhile()
        return _DbApiConnection(session)


@pytest.fixture
def opens(monkeypatch) -> _Opens:
    from provisa.jdbc_source import jdbc

    opened = _Opens()
    monkeypatch.setattr(jdbc, "connect", opened)
    monkeypatch.setattr(jdbc, "start_jvm", lambda: None)
    monkeypatch.setattr(jdbc, "refuse_where_not_allowed", lambda: None)
    return opened


async def _closed_by_a_call() -> JdbcSourceDriver:
    """A connected driver whose one connection could not say what a procedure left open."""
    driver = JdbcSourceDriver()
    driver.configure(
        {
            "url": "jdbc:sqlserver://h",
            "sql_dialect": "tsql",
            "jdbc_driver_jar": "d.jar",
            "jdbc_driver_class": "a.Driver",
        }
    )
    await driver.connect("", 0, "", "u", "p")
    with pytest.raises(RuntimeError, match="SECRET"):
        await driver.call_procedure(_call("tsql", "dies"))
    return driver


async def _streamed(driver: JdbcSourceDriver) -> None:
    await (await driver.open_stream(_insert(driver))).close()


async def _loaded(driver: JdbcSourceDriver) -> None:
    pools = SourcePool()
    await pools.add_driver("s1", driver, "tsql", made_at=0)
    await driver.load(
        RowLoad(
            "shop",
            "t",
            ["a"],
            [(1,)],
            lower=lambda insert: pools.lowered("s1", insert),
            style=driver.bind_style,
        )
    )


_NEXT: dict[str, Callable[[JdbcSourceDriver], Awaitable[object]]] = {
    "execute": lambda driver: driver.execute(_insert(driver)),
    "open_stream": _streamed,
    "call_procedure": lambda driver: driver.call_procedure(_call("tsql", "commits")),
    "load": _loaded,
    "metadata": lambda driver: driver.schema_names(),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("following", _NEXT)
async def test_jdbc_the_statement_after_a_closed_connection_opens_one(opens, following):
    driver = await _closed_by_a_call()
    assert len(opens.sessions) == 1  # opened by the next statement, not before it
    await _NEXT[following](driver)
    await driver.execute(_insert(driver))
    assert opens.asked == [("jdbc:sqlserver://h", "d.jar", "a.Driver", "u", "p")] * 2
    assert [s.closed for s in opens.sessions] == [True, False]
    ran = [text for s in opens.sessions for text in s.ran]
    assert len([text for text in ran if "dies" in text]) == 1
    await driver.close()
    assert opens.sessions[1].closed


@pytest.mark.asyncio
async def test_jdbc_statements_waiting_on_a_closed_connection_open_one_between_them(opens):
    driver = await _closed_by_a_call()
    together = threading.Barrier(6)

    def run(following: str) -> None:
        together.wait(30)
        asyncio.run(_run(following))

    async def _run(following: str) -> None:
        await _NEXT[following](driver)

    await asyncio.gather(
        *(asyncio.to_thread(run, f) for f in ["execute", "open_stream", "metadata"] * 2)
    )
    assert len(opens.sessions) == 2


@pytest.mark.asyncio
async def test_jdbc_a_stream_that_waited_for_the_call_reads_the_new_connection(opens):
    """It was asked for while the connection it would have read was still open."""
    driver = await _closed_by_a_call()
    await driver.execute(_insert(driver))
    dying = opens.sessions[1]
    started, go_on = threading.Event(), threading.Event()
    run = dying.run

    def held(text: str) -> int | None:
        if "dies" in text:
            started.set()
            assert go_on.wait(30)
        return run(text)

    dying.run = held  # type: ignore[method-assign]
    call = asyncio.create_task(driver.call_procedure(_call("tsql", "dies")))
    assert await asyncio.to_thread(started.wait, 30)
    stream = asyncio.create_task(asyncio.to_thread(asyncio.run, _streamed(driver)))
    while not stream.done() and not _waits_for_its_turn():
        await asyncio.sleep(0.01)
    go_on.set()
    with pytest.raises(RuntimeError, match="SECRET"):
        await call
    await stream
    assert opens.sessions[2].saved == [_INSERT]


def _waits_for_its_turn() -> bool:
    """Whether a thread is inside the wait for the source's one connection."""
    for frame in sys._current_frames().values():
        at: FrameType | None = frame
        while at is not None:
            if at.f_code is request_deadline.take_turn.__code__:
                return True
            at = at.f_back
    return False


@pytest.mark.asyncio
async def test_jdbc_a_connection_that_does_not_open_is_told_and_tried_by_the_next(opens):
    driver = await _closed_by_a_call()
    opens.refusals.append(RuntimeError("the server is away"))
    with pytest.raises(RuntimeError, match="the server is away"):
        await driver.call_procedure(_call("tsql", "commits"))
    assert len(opens.asked) == 2  # asked once by the failed statement
    await driver.execute(_insert(driver))
    assert opens.sessions[1].saved == [_INSERT]


@pytest.mark.asyncio
async def test_jdbc_a_source_closed_after_its_connection_was_opens_nothing(opens):
    driver = await _closed_by_a_call()
    await driver.close()
    assert not driver.is_connected
    with pytest.raises(RuntimeError, match="not connected"):
        await driver.schema_names()
    assert len(opens.sessions) == 1


@pytest.mark.asyncio
async def test_jdbc_a_source_closed_as_its_connection_opens_keeps_none(opens):
    driver = await _closed_by_a_call()
    opens.meanwhile = lambda: asyncio.run(driver.close())
    with pytest.raises(RuntimeError, match="not connected"):
        await driver.execute(_insert(driver))
    assert [s.closed for s in opens.sessions] == [True, True]


# -- what the caller of the command reads -----------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["fails", "leaves"])
async def test_the_caller_of_the_command_is_told_by_a_refusal(mysql, name, monkeypatch):
    listed = DiscoveredRoutine(
        schema_name="shop",
        routine_name=name,
        kind="mutation",
        returns_setof=False,
        procedure=(ProcedureParameter("a", "in", "int"),),
    )
    monkeypatch.setattr(
        "provisa.api.admin.introspect.native_routines", AsyncMock(return_value=[listed])
    )
    async with _connected(MySQLRustDriver, mysql) as driver:
        pool = SourcePool()
        await pool.add_driver("s1", driver, "mysql", made_at=0)
        state = SimpleNamespace(
            roles={"ops": {"id": "ops", "capabilities": []}},
            source_pools=pool,
            source_types={"s1": "mysql"},
            udf_trace_sink=MemoryUdfTraceSink(),
            minted_sessions=[],
        )
        command = {
            "name": "closeOrder",
            "source_id": "s1",
            "schema_name": "shop",
            "function_name": name,
            "kind": "mutation",
            "returns": "",
            "impl_kind": "source_procedure",
            "binding": {"procedure": [{"name": "a", "mode": "in", "type": "int"}]},
            "arguments": [{"name": "a", "type": "Int"}],
        }
        with pytest.raises(ApiError, match=_NOT_COMMITTED) as told:
            await dispatch_function(command, {"a": 1}, state, "ops")
    assert told.value.code == "functions.procedure_not_committed"
    assert told.value.status_code == 422
    assert "SECRET" not in str(told.value)
