# Copyright (c) 2026 Kenneth Stott
# Canary: d7ee969b-5094-40ab-bc32-f4ccbb050532
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The JDBC source's driver (REQ-2191): the SQLAlchemy driver, connected at the source's own
URL (``provisa.jdbc_source.url``) rather than at a URL built from a type's drivername, and written
to in the SQL dialect the source chose. A ``jdbc:`` URL is read instead through the customer's
JDBC driver in Provisa's JVM (``provisa.jdbc_source.jdbc``), behind this same driver.

Its rows are Python tuples: SQLAlchemy hands back DBAPI rows, JPype's DB-API Java values converted,
and no driver behind an arbitrary URL can be counted on for Arrow (docs/arch/fetch-paths.md)."""

# Requirements: REQ-2191

from __future__ import annotations

import asyncio
import threading
from collections.abc import Callable
from contextlib import AbstractContextManager
from functools import partial
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

from provisa.core import request_deadline
from provisa.core.sync_pool import SOURCE_POOL_MAX
from provisa.executor.drivers.base import DirectResultStream
from provisa.executor.drivers.procedures import ProcedureNotCommitted, run_on_cursor
from provisa.executor.drivers.row_load import RowLoad, RowsMayRemain
from provisa.executor.drivers.sqlalchemy_driver import SQLAlchemyDriver
from provisa.executor.result import QueryResult
from provisa.jdbc_source.settings import JdbcSourceSettings, parse
from provisa.transpiler.bind_style import QMARK, BoundStatement

if TYPE_CHECKING:
    from provisa.transpiler.procedure_call import ProcedureCall


class JdbcSourceDriver(SQLAlchemyDriver):  # REQ-2191
    """A SQLAlchemy driver at the URL the source's settings name, or a JDBC one for a jdbc: URL."""

    names_own_destination = True

    def __init__(self) -> None:
        super().__init__("")
        self._settings: JdbcSourceSettings | None = None
        self._hints: dict[str, str] = {}
        # A jdbc: URL's one connection (jpype.dbapi2), used by one statement at a time.
        self._jdbc: Any = None
        self._jdbc_lock = threading.Lock()
        # Opens that connection, with the source's own settings.
        self._jdbc_open: Callable[[], Any] | None = None
        # Whether it was closed because of what a procedure left on it; the next statement opens
        # another (``_jdbc_turn``).
        self._jdbc_spent = False
        # Held as the connection is replaced and as the source is closed.
        self._jdbc_swap = threading.Lock()

    def configure(self, extra: dict[str, str]) -> None:
        self._settings = parse(extra)
        self._hints = dict(extra)

    @property
    def settings(self) -> JdbcSourceSettings:
        if self._settings is None:
            raise RuntimeError("a JDBC driver is connected only after it is configured")
        return self._settings

    @property
    def dialect(self) -> str:
        return self.settings.sql_dialect

    @property
    def adapter_reads_file(self) -> bool:
        return False  # a SQLite file named by URL is read by Python (REQ-2444)

    @property
    def is_jdbc(self) -> bool:
        from provisa.jdbc_source.jdbc import is_jdbc

        return is_jdbc(self.settings.url)

    @property
    def is_sql_server(self) -> bool:
        """Whether a jdbc: URL names SQL Server, whose dialect Sybase shares."""
        return self.settings.url.startswith(("jdbc:sqlserver:", "jdbc:jtds:sqlserver:"))

    async def connect(
        self,
        host: str,
        port: int,
        database: str,
        user: str,
        password: str,
        min_pool: int = 1,
        max_pool: int = SOURCE_POOL_MAX,
    ) -> None:
        # The URL names the host, port and database; the source's own user and password are set
        # on it. ``host``/``port``/``database`` are the standard fields, which this type leaves
        # empty.
        loop = asyncio.get_running_loop()
        if self.is_jdbc:
            from provisa.jdbc_source import jdbc

            jar, cls = jdbc.driver_settings(self._hints)
            jdbc.refuse_where_not_allowed()  # before Provisa's JVM is started for it
            jdbc.start_jvm()
            # REQ-913: JDBC's ``?`` by occurrence (jpype.dbapi2's paramstyle).
            self.bind_style = QMARK
            self._shown = self.settings.url
            self._jdbc_open = partial(jdbc.connect, self.settings.url, jar, cls, user, password)
            self._jdbc = await loop.run_in_executor(None, self._jdbc_open)
            self._jdbc_spent = False
            return
        from provisa.jdbc_source.url import connection_url, create_engine

        url, self._shown = connection_url(self.settings.url, user, password)
        self._drivername = url.drivername
        self._engine = await loop.run_in_executor(None, create_engine, url)

    # -- a jdbc: URL ------------------------------------------------------------------------------

    def _jdbc_turn(self) -> Any:  # noqa: ANN401 -- a jpype.dbapi2 connection
        """The source's one connection, for the statement whose turn it is: called holding
        ``_jdbc_lock``, before the statement is sent. Opened again if a procedure's call ended with
        it closed; one that does not open fails this statement, and the next one tries again."""
        conn = self._jdbc
        if conn is not None and not self._jdbc_spent:
            return conn
        if conn is not None:
            if self._jdbc_open is None:
                raise RuntimeError("a JDBC connection is opened again only after connect()")
            # Not interrupted: a raise as the connection opened would leave it open and unowned.
            shield = request_deadline.shielded()
            with shield.lock:
                shield.settle()
                opened = self._jdbc_open()
                with self._jdbc_swap:
                    if self._jdbc is conn:
                        self._jdbc, self._jdbc_spent = opened, False
                        return opened
                opened.close()  # the source was closed meanwhile
        raise RuntimeError("JdbcSourceDriver is not connected")

    def _jdbc_run(self, statement: BoundStatement) -> QueryResult:
        args = statement.args(self.bind_style)
        with self._jdbc_lock:
            cursor = self._jdbc_turn().cursor()
            try:
                with request_deadline.cancel_on_deadline(_statement_cancel(cursor)):
                    cursor.execute(*args)
                    if cursor.description is None:
                        rowcount = cursor.rowcount
                        return QueryResult(
                            rows=[], column_names=[], rowcount=rowcount if rowcount >= 0 else None
                        )
                    columns = [d[0] for d in cursor.description]
                    rows = [tuple(r) for r in cursor.fetchall()]
                return QueryResult(rows=rows, column_names=columns)
            finally:
                cursor.close()

    async def execute(self, statement: BoundStatement) -> QueryResult:
        if self._jdbc is not None:
            loop = asyncio.get_running_loop()
            return await loop.run_in_executor(None, self._jdbc_run, statement)
        return await super().execute(statement)

    def _jdbc_call(self, call: ProcedureCall) -> QueryResult:
        """The call on the source's one connection, which every later statement runs on: a
        transaction the procedure left open is rolled back before its turn ends."""
        shield = request_deadline.shielded()
        with self._jdbc_lock:
            conn = self._jdbc_turn()
            failure: BaseException | None = None
            try:
                return self._jdbc_called(conn, call)
            except BaseException as exc:
                failure = exc
                raise
            finally:
                # Not interrupted: a rollback cut short would leave the transaction to the next
                # statement.
                with shield.lock:
                    shield.settle()
                    left = self._jdbc_left_open(conn._jcx, failure)
                    if left and not request_deadline.spoiled(failure):
                        raise ProcedureNotCommitted(call, failure) from failure

    def _jdbc_called(self, conn: Any, call: ProcedureCall) -> QueryResult:  # noqa: ANN401
        cursor = conn.cursor()
        # JPype's callproc registers an OUT parameter on its cursor, which has no such method;
        # JDBC's is the statement's.
        cursor.registerOutParameter = lambda at, code: cursor._statement.registerOutParameter(
            at, code
        )
        try:
            with request_deadline.cancel_on_deadline(_statement_cancel(cursor)):
                return run_on_cursor(cursor, call, self.bind_style, advance=_jdbc_next)
        finally:
            cursor.close()

    def _jdbc_left_open(self, conn: Any, failure: BaseException | None) -> bool:  # noqa: ANN401
        """Whether the call left a transaction open on ``conn``, a java.sql.Connection, which is
        rolled back."""
        try:
            return end_left_open(conn, self.dialect, failed=failure is not None)
        except Exception:
            # What it holds open is not known, so no later statement may run on it: it is closed,
            # and the next one opens another. Said first: a lost connection may fail to close.
            self._jdbc_spent = True
            conn.close()
            if failure is None:
                raise
            return False  # the caller is told why the call failed

    async def call_procedure(self, call: ProcedureCall) -> QueryResult:  # REQ-205
        if self._jdbc is None:
            return await super().call_procedure(call)
        return await asyncio.to_thread(self._jdbc_call, call)

    def one_transaction(
        self,
    ) -> AbstractContextManager[Callable[[BoundStatement], QueryResult]] | None:  # REQ-039
        """A ``jdbc:`` URL's one connection commits each statement: None."""
        return None if self._jdbc is not None else super().one_transaction()

    def _load(self, load: RowLoad) -> None:  # REQ-586
        if self._jdbc is None:
            super()._load(load)
            return
        # A JDBC batch, one statement and many rows to a call, in one transaction where the
        # database has them (its driver's own metadata says so).
        text = load.one_row().text
        shield = request_deadline.shielded()
        with self._jdbc_lock:
            turn = self._jdbc_turn()
            conn = turn._jcx
            transacts = bool(conn.getMetaData().supportsTransactions())
            whole = False
            try:
                if transacts:
                    conn.setAutoCommit(False)
                cursor = turn.cursor()
                try:
                    with request_deadline.cancel_on_deadline(_statement_cancel(cursor)):
                        for batch in load.batches(self.load_limits):
                            cursor.executemany(text, [list(row) for row in batch])
                finally:
                    cursor.close()
                if transacts:
                    conn.commit()
                whole = True
            except Exception as failure:
                if transacts:
                    raise
                raise RowsMayRemain(load, failure) from failure
            finally:
                # Not interrupted: JDBC commits an open transaction as autocommit is set, so one
                # whose rollback was cut short would leave its rows.
                with shield.lock:
                    shield.settle()
                    if transacts:
                        if not whole:
                            conn.rollback()
                        conn.setAutoCommit(True)

    async def open_stream(self, statement: BoundStatement) -> DirectResultStream:
        if self._jdbc is not None:
            # The connection is asked for once the stream has its turn: a call before it may close
            # the one there is now.
            conn = SimpleNamespace(cursor=lambda: self._jdbc_turn().cursor())
            return JdbcResultStream(conn, self._jdbc_lock, statement.args(self.bind_style))
        return await super().open_stream(statement)

    async def close(self) -> None:
        if self._jdbc is not None:
            with self._jdbc_swap:
                jdbc, self._jdbc = self._jdbc, None
            if jdbc is not None and not self._jdbc_spent:  # a closed one refuses to be closed
                loop = asyncio.get_running_loop()
                await loop.run_in_executor(None, jdbc.close)
            return
        await super().close()

    @property
    def is_connected(self) -> bool:
        return self._jdbc is not None or super().is_connected

    # -- what the database holds, as its SQLAlchemy dialect or JDBC metadata reads it -------------
    # (the Register Table pickers)

    async def _inspected(self, read):
        from sqlalchemy import inspect

        engine = self._engine
        if engine is None:
            raise RuntimeError("JdbcSourceDriver is not connected")
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(None, lambda: read(inspect(engine)))

    async def _metadata(self, read):
        """``read`` of the JDBC connection's ``DatabaseMetaData``, each result set's rows."""
        loop = asyncio.get_running_loop()

        def _run():
            with self._jdbc_lock:
                return read(self._jdbc_turn()._jcx.getMetaData())

        return await loop.run_in_executor(None, _run)

    async def schema_names(self) -> list[str]:
        """The database's schemas, as its dialect (or JDBC driver) lists them."""
        if self._jdbc is not None:
            return await self._metadata(
                lambda md: _strings(md.getSchemas(), "TABLE_SCHEM") or ["main"]
            )
        return await self._inspected(lambda inspector: list(inspector.get_schema_names()))

    async def table_names(self, schema: str) -> list[tuple[str, str | None]]:
        """``[(table, comment)]`` of ``schema``; a dialect that keeps no comments gives None."""
        if self._jdbc is not None:
            return await self._metadata(lambda md: _jdbc_tables(md, schema))

        def read(inspector) -> list[tuple[str, str | None]]:
            from sqlalchemy.exc import NotSupportedError

            listed = []
            for name in inspector.get_table_names(schema=schema):
                try:
                    comment = inspector.get_table_comment(name, schema=schema).get("text")
                except (NotImplementedError, NotSupportedError):
                    comment = None  # the dialect keeps no table comments
                listed.append((name, comment))
            return listed

        return await self._inspected(read)

    async def procedure_parameters(self, schema: str) -> list[tuple]:  # REQ-205
        """Each parameter of each stored procedure of ``schema``, as the JDBC driver's metadata
        lists them: the procedure's specific name, name and comment, and the parameter's name,
        mode, type, length, precision and scale (None for a procedure with no parameter)."""
        return await self._metadata(lambda md: _jdbc_procedures(md, schema))

    async def column_types(self, schema: str, table: str) -> list[tuple[str, str]]:
        """``[(column, type)]`` of ``schema.table``, each type as the dialect spells it."""
        if self._jdbc is not None:
            return await self._metadata(lambda md: _jdbc_columns(md, schema, table))
        return await self._inspected(
            lambda inspector: [
                (c["name"], str(c["type"])) for c in inspector.get_columns(table, schema=schema)
            ]
        )


#: MySQL's error for a savepoint that is not there (ER_SP_DOES_NOT_EXIST).
_NO_SAVEPOINT = 1305


def _ran(conn: Any, text: str) -> int | None:  # noqa: ANN401 -- a java.sql.Connection
    """``text`` run as a statement of its own, and the one number it answers. Never prepared: a
    T-SQL driver runs a prepared one inside a batch that may not end a transaction begun before."""
    statement = conn.createStatement()
    try:
        if not statement.execute(text):
            return None
        rows = statement.getResultSet()
        rows.next()
        return int(rows.getInt(1))
    finally:
        statement.close()


def _mysql_holds_open(conn: Any) -> bool:  # noqa: ANN401
    """Whether a statement would run inside a transaction nothing commits. JDBC has no such
    question, and MySQL's variables do not say: a savepoint is kept only inside one, or with
    autocommit off."""
    _ran(conn, "SAVEPOINT provisa_left_open")
    try:
        _ran(conn, "RELEASE SAVEPOINT provisa_left_open")
    except Exception as exc:
        code = getattr(exc, "getErrorCode", None)  # java.sql.SQLException's
        if code is None or int(code()) != _NO_SAVEPOINT:
            raise
        return False
    return True


def end_left_open(conn: Any, dialect: str, *, failed: bool) -> bool:  # noqa: ANN401
    """Roll back the transaction a procedure left open on ``conn``, a java.sql.Connection under
    autocommit; whether there was one. In the server's own statements: JDBC's rollback() is refused
    under autocommit. Db2, Oracle and PostgreSQL begin none that outlives a call the driver commits,
    so there only a failed call's is ended."""
    if dialect == "tsql":
        if not _ran(conn, "SELECT @@TRANCOUNT"):
            return False
        _ran(conn, "ROLLBACK TRANSACTION")
        return True
    if dialect == "mysql":
        if not _mysql_holds_open(conn):
            return False
        _ran(conn, "ROLLBACK")
        _ran(conn, "SET autocommit = 1")
        return True
    if failed:
        conn.setAutoCommit(False)
        conn.rollback()
        conn.setAutoCommit(True)
    return False


def _statement_cancel(cursor: Any) -> Callable[[], None]:
    """JDBC's own cancel (``java.sql.Statement.cancel``, made to be called from another thread) of
    the statement ``cursor`` is running. JPype's DB-API has none, and keeps the statement, once it
    is prepared, on the cursor. A driver that cannot cancel raises, and that is logged."""

    def cancel() -> None:
        if cursor._statement is not None:
            cursor._statement.cancel()

    return cancel


def _jdbc_next(cursor: Any) -> bool:
    """The next of a call's results, a result set or a count of changed rows; False past the last.
    JPype's ``nextset`` closes a result set there may not be, and ends at the first count."""
    statement = cursor._statement
    if statement.getMoreResults():
        cursor._onResultSet(statement.getResultSet())
        return True
    return int(statement.getUpdateCount()) != -1


def _jdbc_schema(schema: str) -> str | None:
    # A driver with no schemas (SQLite's) lists its tables under none; "main" is how the pickers
    # name that one schema.
    return None if schema == "main" else schema


def _strings(result_set: Any, column: str) -> list[str]:
    out = []
    try:
        while result_set.next():
            out.append(str(result_set.getString(column)))
    finally:
        result_set.close()
    return out


def _jdbc_tables(md: Any, schema: str) -> list[tuple[str, str | None]]:
    import jpype

    strings: Any = jpype.JArray(jpype.JString)
    rs = md.getTables(None, _jdbc_schema(schema), "%", strings(["TABLE"]))
    out = []
    try:
        while rs.next():
            remarks = rs.getString("REMARKS")
            out.append((str(rs.getString("TABLE_NAME")), str(remarks) if remarks else None))
    finally:
        rs.close()
    return out


#: DatabaseMetaData.procedureColumnIn, InOut and Out; its others are of a result.
_JDBC_MODES = {1: "IN", 2: "INOUT", 4: "OUT"}


def _jdbc_procedures(md: Any, schema: str) -> list[tuple]:
    """The procedures of exactly ``schema``: the metadata's schema and names are LIKE patterns,
    in which the _ of close_order stands for any character."""
    listed: dict[str, tuple[str, str | None]] = {}
    rs = md.getProcedures(None, schema, "%")
    try:
        key = _jdbc_procedure_key(rs)
        while rs.next():
            if str(rs.getString("PROCEDURE_SCHEM")) != schema:
                continue
            remarks = rs.getString("REMARKS")
            # A T-SQL driver writes the procedure's number after its name ("close_order;1").
            name = str(rs.getString("PROCEDURE_NAME")).partition(";")[0]
            listed[str(rs.getString(key))] = (name, str(remarks) if remarks else None)
    finally:
        rs.close()
    parameters: dict[str, list[tuple]] = {specific: [] for specific in listed}
    rs = md.getProcedureColumns(None, schema, "%", "%")
    try:
        key = _jdbc_procedure_key(rs)
        while rs.next():
            mode = _JDBC_MODES.get(int(rs.getInt("COLUMN_TYPE")))
            if mode is None or str(rs.getString("PROCEDURE_SCHEM")) != schema:
                continue
            precision = int(rs.getInt("PRECISION"))
            parameters[str(rs.getString(key))].append(
                (
                    str(rs.getString("COLUMN_NAME")),
                    mode,
                    str(rs.getString("TYPE_NAME")),
                    precision,
                    precision,
                    int(rs.getInt("SCALE")),
                )
            )
    finally:
        rs.close()
    return [
        (specific, name, comment, *parameter)
        for specific, (name, comment) in listed.items()
        for parameter in parameters[specific] or [(None,) * 6]
    ]


def _jdbc_procedure_key(rs: Any) -> str:
    """The column telling one overload from another: SPECIFIC_NAME, which a T-SQL driver does not
    list, having no overloads."""
    described = rs.getMetaData()
    labels = {
        str(described.getColumnLabel(at)) for at in range(1, int(described.getColumnCount()) + 1)
    }
    return "SPECIFIC_NAME" if "SPECIFIC_NAME" in labels else "PROCEDURE_NAME"


def _jdbc_columns(md: Any, schema: str, table: str) -> list[tuple[str, str]]:
    rs = md.getColumns(None, _jdbc_schema(schema), table, "%")
    out = []
    try:
        while rs.next():
            spelled = _jdbc_spelling(
                str(rs.getString("TYPE_NAME")),
                int(rs.getInt("COLUMN_SIZE")),
                int(rs.getInt("DECIMAL_DIGITS")),
            )
            out.append((str(rs.getString("COLUMN_NAME")), spelled))
    finally:
        rs.close()
    return out


def _jdbc_spelling(type_name: str, size: int, digits: int) -> str:
    """A column's type as one spelling: JDBC metadata reports a decimal's size beside its name
    (REQ-826: a size the source declares is never lost). A driver reports one with no size as a
    size no decimal has (Oracle's NUMBER: 0 and -127; PostgreSQL's numeric: 131089 and 0)."""
    from provisa.core.numeric_type import DECIMAL_NAMES, NumericSizeInvalid, require_numeric_size

    if type_name.lower() not in DECIMAL_NAMES:
        return type_name
    try:
        precision, scale = require_numeric_size(size, digits)
    except NumericSizeInvalid:
        return type_name  # the driver's report that the column declares no size
    return f"{type_name}({precision},{scale})"


class JdbcResultStream(DirectResultStream):  # REQ-2191, REQ-1190
    """One statement's result read a batch at a time from the JDBC cursor; the connection is held
    for the statement until the stream is read to its end, closed or dropped. Taking it (waiting at
    most what is left of the request's budget, and no longer once its client has gone) and giving it
    back are sections the deadline does not interrupt (REQ-1905): left held, it would
    block every later statement of the source."""

    _lock: threading.Lock | None = None
    _cursor: Any = None

    def __init__(self, conn: Any, lock: threading.Lock, args: tuple) -> None:
        self.column_types = None
        budget = request_deadline.remaining()
        shield = request_deadline.shielded()
        try:
            with shield.lock:
                shield.settle()
                if not request_deadline.take_turn(lock, budget):
                    raise TimeoutError(
                        "the source's JDBC connection stayed busy with another statement for the "
                        f"rest of this request's budget ({budget:.1f}s)"
                    )
                self._lock = lock
            self._cursor = conn.cursor()
            with request_deadline.cancel_on_deadline(_statement_cancel(self._cursor)):
                self._cursor.execute(*args)
            description = self._cursor.description
            self.column_names = [d[0] for d in description] if description else []
            if description is None:
                self._release()
        except BaseException:
            self._release()
            raise

    def _release(self) -> None:
        shield = request_deadline.shielded()
        with shield.lock:
            shield.settle()
            cursor, self._cursor = self._cursor, None
            lock, self._lock = self._lock, None
            try:
                if cursor is not None:
                    cursor.close()
            finally:
                if lock is not None:
                    lock.release()

    def __del__(self) -> None:
        # A request ended between this stream's opening and its reader's hold of it drops it here.
        self._release()

    async def fetch(self, size: int) -> list[tuple]:
        if self._cursor is None:
            return []
        try:
            with request_deadline.cancel_on_deadline(_statement_cancel(self._cursor)):
                rows = [tuple(r) for r in self._cursor.fetchmany(size)]
        except BaseException:
            self._release()
            raise
        if not rows:
            self._release()
        return rows

    async def close(self) -> None:
        self._release()
