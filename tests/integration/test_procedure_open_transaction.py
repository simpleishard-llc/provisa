# Copyright (c) 2026 Kenneth Stott
# Canary: 3e8b1a64-9a51-4c0c-8f53-6d2c0b7a91de
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A procedure that ends inside a transaction, called on real MySQL 8.4, MariaDB and SQL Server
servers (REQ-205): the next statement of the pool's one connection is committed, which another
connection reads, and the caller is told that the procedure's work was not.

No JDBC driver of these servers is installed here, so what the JDBC driver does after a call is run
on them through a java.sql.Connection's methods over the same servers' Python drivers."""

# Requirements: REQ-205

from __future__ import annotations

import os
from typing import Any

import pymysql
import pytest

from provisa.core.procedure import ProcedureParameter
from provisa.executor.drivers.jdbc_source import end_left_open
from provisa.executor.drivers.mysql import MySQLDriver
from provisa.executor.drivers.mysql_rust import MySQLRustDriver
from provisa.executor.drivers.procedures import ProcedureNotCommitted
from provisa.transpiler.procedure_call import procedure_call
from tests.bound_statements import bound

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

_ID = ProcedureParameter("new_id", "in", "int")
_NOT_COMMITTED = "its work was not committed"
#: The procedures that end inside a transaction, or with autocommit off: each writes row 1.
_MYSQL = {
    "open_fails": "BEGIN START TRANSACTION; INSERT INTO open_tx VALUES (new_id); "
    "INSERT INTO open_tx VALUES (new_id); COMMIT; END",
    "open_leaves": "BEGIN START TRANSACTION; INSERT INTO open_tx VALUES (new_id); END",
    "open_manual": "BEGIN SET autocommit = 0; INSERT INTO open_tx VALUES (new_id); END",
    "open_commits": "BEGIN START TRANSACTION; INSERT INTO open_tx VALUES (new_id); COMMIT; END",
    "open_only_fails": "BEGIN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'refused'; END",
}
_TSQL = {
    "open_fails": "BEGIN TRANSACTION; INSERT INTO open_tx VALUES (@new_id); "
    "INSERT INTO open_tx VALUES (@new_id); THROW 50000, 'stopped', 1;",
    "open_leaves": "BEGIN TRANSACTION; INSERT INTO open_tx VALUES (@new_id);",
    "open_commits": "BEGIN TRANSACTION; INSERT INTO open_tx VALUES (@new_id); COMMIT;",
    "open_only_fails": "THROW 50000, 'refused', 1;",
}


# Every connection of the test waits for a lock for a bounded time: a transaction left open fails the
# read of its rows, and the drop of its table, by name.


def _mysql(port: int) -> Any:  # noqa: ANN401
    return pymysql.connect(
        host="127.0.0.1",
        port=port,
        user="root",
        password="provisa",
        database="provisa",
        autocommit=True,
        init_command="SET SESSION lock_wait_timeout = 20, innodb_lock_wait_timeout = 20",
    )


def _sql_server() -> Any:  # noqa: ANN401
    pyodbc = pytest.importorskip("pyodbc", reason="pyodbc/unixODBC not available")
    conn = pyodbc.connect(
        "DRIVER={ODBC Driver 18 for SQL Server};"
        f"SERVER=localhost,{os.environ['SQLSERVER_PORT']};"
        "UID=sa;PWD=Provisa_2026!;Encrypt=yes;TrustServerCertificate=yes",
        autocommit=True,
        timeout=60,
    )
    conn.timeout = 60
    _run(conn, "SET LOCK_TIMEOUT 20000")
    return conn


def _run(conn: Any, *statements: str) -> None:  # noqa: ANN401
    cur = conn.cursor()
    for statement in statements:
        cur.execute(statement)
        while cur.nextset():  # an error after the first result is told as that result is read
            pass
    cur.close()


def _kept(conn: Any) -> list[int]:  # noqa: ANN401
    """The rows committed, as a connection of its own reads them, which waits for no lock long."""
    cur = conn.cursor()
    cur.execute("SELECT id FROM open_tx ORDER BY id")
    rows = [r[0] for r in cur.fetchall()]
    cur.close()
    return rows


@pytest.fixture(
    params=[
        pytest.param("MYSQL_PORT", id="mysql", marks=pytest.mark.requires_mysql),
        pytest.param("MARIADB_PORT", id="mariadb", marks=pytest.mark.requires_mariadb),
    ]
)
def mysql_server(request):
    port = int(os.environ[request.param])
    conn = _mysql(port)
    _run(
        conn,
        "DROP TABLE IF EXISTS open_tx",
        "CREATE TABLE open_tx (id INT PRIMARY KEY) ENGINE=InnoDB",
    )
    for name, text in _MYSQL.items():
        _run(
            conn,
            f"DROP PROCEDURE IF EXISTS {name}",
            f"CREATE PROCEDURE {name}(IN new_id INT) {text}",
        )
    yield port, conn
    _run(conn, *(f"DROP PROCEDURE {name}" for name in _MYSQL), "DROP TABLE open_tx")
    conn.close()


@pytest.fixture
def sql_server():
    conn = _sql_server()
    _run(
        conn,
        "IF OBJECT_ID('open_tx', 'U') IS NOT NULL DROP TABLE open_tx",
        "CREATE TABLE open_tx (id INT PRIMARY KEY)",
    )
    for name, text in _TSQL.items():
        _run(conn, f"CREATE OR ALTER PROCEDURE {name} @new_id INT AS BEGIN {text} END")
    yield conn
    _run(conn, *(f"DROP PROCEDURE {name}" for name in _TSQL), "DROP TABLE open_tx")
    conn.close()


async def _call_then_insert(driver: Any, dialect: str, schema: str, name: str) -> Exception | None:  # noqa: ANN401
    """What the caller of ``name`` was told, after the pool's one connection wrote row 2."""
    told = None
    try:
        await driver.call_procedure(procedure_call(dialect, schema, name, (_ID,), {"new_id": 1}))
    except Exception as exc:
        told = exc
    await driver.execute(
        bound("INSERT INTO open_tx (id) VALUES (2)", style=driver.bind_style, dialect=dialect)
    )
    return told


def _as_told(name: str, told: Exception | None) -> None:
    if name == "open_commits":
        assert told is None
    elif name == "open_only_fails":
        assert told is not None and not isinstance(told, ProcedureNotCommitted)
    else:
        assert isinstance(told, ProcedureNotCommitted) and _NOT_COMMITTED in str(told)


@pytest.mark.parametrize("driver_class", [MySQLDriver, MySQLRustDriver])
@pytest.mark.parametrize("name", list(_MYSQL))
async def test_on_mysql_the_next_write_is_committed(mysql_server, driver_class, name):
    port, conn = mysql_server
    driver = driver_class()
    await driver.connect("127.0.0.1", port, "provisa", "root", "provisa", min_pool=1, max_pool=1)
    try:
        _as_told(name, await _call_then_insert(driver, "mysql", "provisa", name))
        assert _kept(conn) == ([1, 2] if name == "open_commits" else [2])
    finally:
        await driver.close()


@pytest.mark.requires_sqlserver
@pytest.mark.parametrize("name", list(_TSQL))
async def test_on_sql_server_the_next_write_is_committed(sql_server, name):
    from provisa.executor.drivers.sqlserver import SQLServerDriver

    driver = SQLServerDriver()
    await driver.connect(
        "localhost",
        int(os.environ["SQLSERVER_PORT"]),
        "master",
        "sa",
        "Provisa_2026!",
        min_pool=1,
        max_pool=1,
    )
    try:
        _as_told(name, await _call_then_insert(driver, "tsql", "dbo", name))
        assert _kept(sql_server) == ([1, 2] if name == "open_commits" else [2])
    finally:
        await driver.close()


# -- what the JDBC driver sends after a call ---------------------------------------------------


class _JavaError(Exception):
    """A java.sql.SQLException: its server's error number."""

    def __init__(self, cause: Exception) -> None:
        super().__init__(str(cause))
        self._code = cause.args[0]

    def getErrorCode(self) -> Any:  # noqa: N802, ANN401
        return self._code


class _JavaStatement:
    def __init__(self, conn: Any) -> None:  # noqa: ANN401
        self._cur = conn.cursor()

    def execute(self, text: str) -> bool:
        try:
            self._cur.execute(text)
        except Exception as exc:
            raise _JavaError(exc) from exc
        return self._cur.description is not None

    def getResultSet(self) -> "_JavaStatement":  # noqa: N802
        return self

    def next(self) -> bool:
        self._row = self._cur.fetchone()
        return self._row is not None

    def getInt(self, at: int) -> int:  # noqa: N802
        return self._row[at - 1]

    def close(self) -> None:
        self._cur.close()


class _JavaConnection:
    def __init__(self, conn: Any) -> None:  # noqa: ANN401
        self._conn = conn

    def createStatement(self) -> _JavaStatement:  # noqa: N802
        return _JavaStatement(self._conn)


def _ended_by_jdbc(shared: Any, reader: Any, dialect: str, name: str, call: str) -> None:  # noqa: ANN401
    """``call`` on the one connection, what the driver does after it, then the next write."""
    failed = False
    try:
        _run(shared, call)
    except Exception:
        failed = True
    if not (dialect == "tsql" and name == "open_leaves"):  # SQL Server may tell of it (error 266)
        assert failed == (name in ("open_fails", "open_only_fails"))
    left = end_left_open(_JavaConnection(shared), dialect, failed=failed)
    assert left == (name in ("open_fails", "open_leaves", "open_manual"))
    _run(shared, "INSERT INTO open_tx VALUES (2)")
    assert _kept(reader) == ([1, 2] if name == "open_commits" else [2])


@pytest.mark.parametrize("name", list(_MYSQL))
async def test_what_jdbc_sends_ends_mysqls_transaction(mysql_server, name):
    port, conn = mysql_server
    shared = _mysql(port)
    try:
        _ended_by_jdbc(shared, conn, "mysql", name, f"CALL {name}(1)")
    finally:
        shared.close()


@pytest.mark.requires_sqlserver
@pytest.mark.parametrize("name", list(_TSQL))
async def test_what_jdbc_sends_ends_sql_servers_transaction(sql_server, name):
    shared = _sql_server()
    try:
        _ended_by_jdbc(shared, sql_server, "tsql", name, f"{{CALL {name}(1)}}")
    finally:
        shared.close()


@pytest.mark.requires_sqlserver
async def test_sql_servers_own_procedures_are_not_listed(sql_server):
    """msdb's dbo holds SQL Server's own, one of which runs the SQL it is given."""
    from provisa.api.admin import introspect

    cur = sql_server.cursor()
    cur.execute("USE msdb")
    cur.execute(introspect._TSQL_PROCEDURES.replace("$1", "'dbo'"))
    shipped = cur.fetchall()
    cur.execute("USE master")
    cur.execute(introspect._TSQL_PROCEDURES.replace("$1", "'dbo'"))
    listed = {row[1] for row in cur.fetchall()}
    cur.close()
    assert shipped == []
    assert set(_TSQL) <= listed
