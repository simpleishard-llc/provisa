# Copyright (c) 2026 Kenneth Stott
# Canary: 5b1d9e73-7c48-4d75-8e02-2c7a0d4f9e55
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""JDBCAlchemy fallback driver (REQ-229, REQ-550).

The native drivers (asyncpg/aiomysql/oracledb/pyodbc) cover a fixed set of source types. This
driver is the FALLBACK for any type that has a SQLAlchemy dialect but no bespoke async driver —
it broadens the writable/readable set to the whole SQLAlchemy dialect universe (intersected with
SQLGlot's write dialects, since mutations are transpiled before they reach a driver — see
executor/writable.py).

SQLAlchemy Core is synchronous, so every call is offloaded to a thread. Writes run inside
``engine.begin()`` so they COMMIT on success (a mutation reaching the store must be durable, never
rolled back when the connection returns to the pool). The PG-canonical ``$N`` placeholders the
compiler emits are converted to SQLAlchemy named binds, which SQLAlchemy then renders in the
target dialect's own paramstyle.
"""

from __future__ import annotations

import asyncio
import functools
import logging
import os
import threading
from collections.abc import Callable, Iterator, Sequence
from contextlib import AbstractContextManager, contextmanager
from typing import TYPE_CHECKING, Any

from provisa.core import request_deadline
from provisa.core.sync_pool import SOURCE_POOL_MAX, kept_pool
from provisa.transpiler.bind_style import FORMAT, NAMED, QMARK, BindStyle, BoundStatement
from provisa.transpiler.sqlite_direct import answered_types
from provisa.executor.drivers.base import DirectDriver, DirectResultStream
from provisa.executor.drivers.procedures import run_on_cursor
from provisa.executor.drivers.row_load import BatchLimits, RowLoad, RowsMayRemain
from provisa.executor.drivers.sqlite_file import SQLiteFile
from provisa.executor.result import QueryResult
from provisa.executor.statement_cancel import sqlalchemy_cancel
from provisa.federation.file_locks import being_written

if TYPE_CHECKING:
    from provisa.transpiler.procedure_call import ProcedureCall
    from provisa.transpiler.sqlite_direct import Declared


log = logging.getLogger(__name__)


def _open_file(path: str, dialect: Any, _record: Any, _args: Any, options: Any) -> Any:  # noqa: ANN401 -- SQLAlchemy's ``do_connect``
    """A connection to the SQLite file at ``path`` as it is: no read creates it (REQ-1660). SQLite
    makes an empty database at a path with nothing there, and a source whose file had gone would
    answer that its tables are missing."""
    from pathlib import Path
    from urllib.parse import quote

    uri = f"file:{quote(str(Path(path).resolve()))}?mode=rw"
    try:
        return dialect.loaded_dbapi.connect(uri, uri=True, **options)
    except dialect.loaded_dbapi.OperationalError as failed:
        raise type(failed)(f"{failed}: {path}") from None


def _executable(statement: BoundStatement, style: BindStyle) -> tuple[Any, dict[str, Any]]:
    """What a connection executes for ``statement``: SQLAlchemy ``text()`` with its ``:pN``
    binds for one with values (its quoted colons written ``\\:`` at the render), else its text run
    as the driver's own, unformatted (``exec_driver_sql`` with no parameters)."""
    from sqlalchemy import text

    args = statement.args(style)
    if len(args) == 1:
        return _Unformatted(args[0]), {}
    sql, bind = args
    assert isinstance(bind, dict)  # NAMED binds by name (BoundStatement.parameters)
    return text(sql), bind


#: REQ-586: the dialects whose ROLLBACK undoes a load, whatever its table. MySQL's is not among
#: them: a MyISAM table keeps its rows. Nor is one this list does not know, reached by the URL of a
#: JDBC source, or Trino's, which commits each statement.
_ROLL_BACK = frozenset({"sqlite", "postgresql", "redshift", "mssql", "oracle", "hana"})

#: REQ-586: what one INSERT takes where it is less than :class:`BatchLimits` says: SQL Server's
#: 1,000 rows and 2,100 parameters.
_DIALECT_LIMITS = {"mssql": BatchLimits(rows=1000, values=2000)}


#: REQ-1660: how long a read or a commit of a SQLite file waits for the other outside a request; one
#: inside a request waits until its deadline.
_SQLITE_WAIT_S = 30.0


def _wait_for_file(conn: Any) -> None:  # noqa: ANN401 -- a sqlalchemy.Connection
    """REQ-1660: what ``conn`` runs next waits for a lock on its SQLite file as long as the request
    has. A read is locked out only while a write commits, and a commit only by reads under way."""
    left = request_deadline.remaining()
    wait_ms = max(0, round((_SQLITE_WAIT_S if left is None else left) * 1000))
    conn.exec_driver_sql(f"PRAGMA busy_timeout = {wait_ms}")


#: REQ-205: how a procedure's call is written for a DB-API cursor, by the driver's paramstyle.
_CURSOR_STYLES = {"qmark": QMARK, "format": FORMAT, "pyformat": FORMAT}
#: The dialects whose procedures answer more than one result to a call.
_MANY_RESULTS = frozenset({"mysql", "tsql", "db2"})


class _Unformatted(str):
    """A statement with no values, run by the DBAPI as its text (no parameter parsing)."""


def _run_on(conn: Any, executable: Any, bind: dict[str, Any]) -> Any:  # noqa: ANN401
    if isinstance(executable, _Unformatted):
        return conn.execution_options(no_parameters=True).exec_driver_sql(str(executable))
    return conn.execute(executable, bind)


class SQLAlchemyDriver(DirectDriver):  # REQ-229, REQ-550
    """A DirectDriver backed by a synchronous SQLAlchemy engine, offloaded to threads.

    ``drivername`` is a SQLAlchemy URL drivername (e.g. ``sqlite``, ``postgresql+psycopg2``,
    ``mssql+pyodbc``, ``redshift+redshift_connector``). The corresponding DBAPI package must be
    installed for the engine to connect.
    """

    #: REQ-913: SQLAlchemy ``text()``'s ``:pN`` by name, whatever the DBAPI's own paramstyle.
    bind_style = NAMED

    def __init__(self, drivername: str) -> None:
        self._drivername = drivername
        self._engine: Any = None  # sqlalchemy.Engine (sync)
        self._shown = ""  # the database as the source names it, for messages
        self._file: SQLiteFile | None = None  # what the compiled adapter reads it through
        self._file_lock = threading.Lock()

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
        from sqlalchemy import create_engine, event
        from sqlalchemy.engine import URL

        # REQ-1997: a file database's path written with the org's tokens ({files}/...) is opened
        # where it resolves; messages name it as written.
        self._shown = database
        if self._drivername.startswith("sqlite") and database:
            from provisa.core.org_files import resolve_path

            database = resolve_path(database)
        url = URL.create(
            self._drivername,
            username=user or None,
            password=password or None,
            host=host or None,
            port=port or None,
            database=database or None,
        )
        loop = asyncio.get_running_loop()
        # REQ-1895: the source's own sizes, every connection kept until unused for POOL_IDLE_S.
        # Engine construction is cheap but blocking.
        pool = kept_pool(url, least=min_pool, most=max_pool)
        engine = await loop.run_in_executor(None, lambda: create_engine(url, **pool))
        if self._drivername == "sqlite" and database and database != ":memory:":
            event.listen(engine, "do_connect", functools.partial(_open_file, database))
        self._engine = engine

    async def execute(self, statement: BoundStatement) -> QueryResult:
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(None, self._run, statement)

    def _run(self, statement: BoundStatement) -> QueryResult:
        with (
            self._transaction(writes=statement.writes) as conn,
            request_deadline.cancel_on_deadline(sqlalchemy_cancel(conn)),
        ):
            return self._run_in(conn, statement)

    def _run_in(self, conn: Any, statement: BoundStatement) -> QueryResult:  # noqa: ANN401
        """``statement`` on ``conn``, in the transaction it is in."""
        result = _run_on(conn, *_executable(statement, self.bind_style))
        if result.returns_rows:
            rows = [tuple(row) for row in result.fetchall()]
            columns = list(result.keys())
            return QueryResult(
                rows=rows, column_names=columns, column_types=answered_types(statement.lowered)
            )
        # a write with no RETURNING has no result set; report the driver's DML row count instead
        rowcount = result.rowcount
        return QueryResult(rows=[], column_names=[], rowcount=rowcount if rowcount >= 0 else None)

    @contextmanager
    def _one_transaction(self) -> Iterator[Callable[[BoundStatement], QueryResult]]:
        with (
            self._transaction(writes=True) as conn,
            request_deadline.cancel_on_deadline(sqlalchemy_cancel(conn)),
        ):
            yield functools.partial(self._run_in, conn)

    def one_transaction(
        self,
    ) -> AbstractContextManager[Callable[[BoundStatement], QueryResult]] | None:  # REQ-039
        return self._one_transaction()

    async def write_together[T](
        self, statements: Sequence[BoundStatement], then: Callable[[list[QueryResult]], T]
    ) -> T:  # REQ-039
        held = self.one_transaction()
        if held is None:
            return await super().write_together(statements, then)
        return await asyncio.to_thread(self._written_in, held, statements, then)

    @contextmanager
    def _transaction(self, *, writes: bool) -> Iterator[Any]:
        """A connection in a transaction: committed at the block's end, rolled back if it
        fails."""
        engine = self._engine
        assert engine is not None
        if writes and self._drivername.startswith("sqlite"):
            with self._sqlite_write(engine) as conn:
                yield conn
            return
        with engine.begin() as conn:
            if engine.dialect.name == "sqlite":
                _wait_for_file(conn)
            yield conn

    async def call_procedure(self, call: ProcedureCall) -> QueryResult:  # REQ-205
        return await asyncio.to_thread(self._call, call)

    def _call(self, call: ProcedureCall) -> QueryResult:
        """The call on the DB-API's own cursor: SQLAlchemy's result is the first one alone."""
        engine = self._engine
        assert engine is not None
        with (
            self._transaction(writes=True) as conn,
            request_deadline.cancel_on_deadline(sqlalchemy_cancel(conn)),
        ):
            if call.dialect == "oracle":
                from provisa.executor.drivers.oracle import call_block

                return call_block(conn.connection.driver_connection, call)
            style = _CURSOR_STYLES[engine.dialect.paramstyle]
            cursor = conn.connection.cursor()
            try:
                if call.dialect in _MANY_RESULTS:
                    return run_on_cursor(cursor, call, style)
                return run_on_cursor(cursor, call, style, advance=None)
            finally:
                cursor.close()

    async def load(self, load: RowLoad) -> None:  # REQ-586
        """The rows in INSERTs of many, in one transaction; where the dialect's INSERT takes one
        row, through the DBAPI's ``executemany``. A dialect not known to roll back says, in the
        error, that rows may remain."""
        loop = asyncio.get_running_loop()
        await loop.run_in_executor(None, self._load, load)

    def _load(self, load: RowLoad) -> None:
        engine = self._engine
        assert engine is not None
        dialect = engine.dialect
        try:
            with (
                self._transaction(writes=True) as conn,
                request_deadline.cancel_on_deadline(sqlalchemy_cancel(conn)),
            ):
                if dialect.supports_multivalues_insert:
                    for statement in load.statements(
                        _DIALECT_LIMITS.get(dialect.name, self.load_limits)
                    ):
                        _run_on(conn, *_executable(statement, self.bind_style))
                    return
                one, _ = _executable(load.one_row(), self.bind_style)
                names = [self.bind_style.key(n) for n in range(1, len(load.columns) + 1)]
                for batch in load.batches(self.load_limits):
                    conn.execute(one, [dict(zip(names, row)) for row in batch])
        except Exception as failure:
            if dialect.name in _ROLL_BACK:
                raise
            raise RowsMayRemain(load, failure) from failure

    @contextmanager
    def _sqlite_write(self, engine: Any) -> Iterator[Any]:  # noqa: ANN401 -- a sqlalchemy.Engine
        """REQ-1997, the maintainer's ruling on writes to file databases: "just error them out
        when they can't a lock on it". A SQLite file is locked by a write transaction: this one
        does not wait for another (it begins with a busy_timeout of 0), and when the file is
        locked the write is refused as that, named where the source is known (``executor.pool``).
        REQ-1660: a read is no reason to refuse it. SQLite commits once the reads under way have
        ended, holding off new ones meanwhile, so the commit waits for them as long as the request
        has. REQ-2444: the compiled adapter's connections are closed meanwhile; its SQLite sees
        none of the locks taken here."""
        from sqlalchemy import exc

        from provisa.federation.file_locks import FileLocked, paused, refuse_unprotected

        database = engine.url.database or ""
        refuse_unprotected(database, self._shown)
        if self.reads_sqlite_file and not os.path.exists(database):
            engine.dialect.loaded_dbapi.connect(database).close()  # an empty database
        try:
            with paused(database), engine.begin() as conn:
                conn.exec_driver_sql("PRAGMA busy_timeout = 0")
                conn.exec_driver_sql("BEGIN IMMEDIATE")
                yield conn
                _wait_for_file(conn)
        except exc.OperationalError as failed:
            if "database is locked" in str(failed.orig):
                raise FileLocked(self._shown) from None
            raise

    # -- REQ-2444: the file as the compiled adapter reads it ---------------------------------------

    @property
    def reads_sqlite_file(self) -> bool:
        """Whether the source is a SQLite database file, which the compiled adapter can read."""
        engine = self._engine
        if engine is None or self._drivername != "sqlite":
            return False
        return bool(engine.url.database) and engine.url.database != ":memory:"

    @property
    def adapter_reads_file(self) -> bool:
        return self.reads_sqlite_file

    @property
    def reads_local_file(self) -> bool:
        """Whether the source is a SQLite database file on this server's own disk (REQ-1660),
        rather than one at a remote location, which the engine reads (REQ-1997)."""
        from provisa.federation.connector_duckdb import location_kind

        return self.reads_sqlite_file and location_kind(self._shown) is None

    async def fetch_declared(self) -> Declared:
        """What the file declares of each of its tables and views (REQ-1660). One SQLite cannot
        describe (a view over a table that is gone) is left out."""
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(None, self._declared)

    def _declared(self) -> Declared:
        from sqlalchemy import exc, text

        from provisa.transpiler.sqlite_direct import (
            ORDERED_AGGREGATES,
            DeclaredTable,
            collated_relations,
            kind_of,
        )

        found: dict[str, DeclaredTable] = {}
        with self._transaction(writes=False) as conn:
            orders_lists = conn.dialect.dbapi.sqlite_version_info >= ORDERED_AGGREGATES
            relations = conn.exec_driver_sql(
                "SELECT name, sql FROM sqlite_master WHERE type IN ('table', 'view')"
            ).fetchall()
            collated = collated_relations({name: sql or "" for name, sql in relations})
            for name, _ in relations:
                try:
                    columns = conn.execute(
                        text("SELECT name, type FROM pragma_table_info(:name)"), {"name": name}
                    ).fetchall()
                except exc.OperationalError as undescribed:
                    log.warning("%s of %s is not described: %s", name, self._shown, undescribed)
                    continue
                found[name.lower()] = DeclaredTable(
                    {column.lower(): kind_of(declared) for column, declared in columns},
                    collated=name in collated,
                    orders_lists=orders_lists,
                )
        return found

    @property
    def pool_name(self) -> str:
        """What a kept read names the source's connections by (REQ-2404)."""
        return self._shown

    def sqlite_file(self) -> SQLiteFile | None:
        """The file as the compiled adapter reads it, until the source is closed. None for one in
        WAL mode, whose readers must all share one SQLite, and while a write has the file."""
        with self._file_lock:
            engine = self._engine
            if self._file is not None or engine is None:
                return self._file
            with engine.connect() as conn:
                if conn.exec_driver_sql("PRAGMA journal_mode").scalar() == "wal":
                    return None
            path = os.path.abspath(engine.url.database)
            opened = SQLiteFile(path)
            if being_written(path):
                opened.close()
                return None
            self._file = opened
            return opened

    # -- REQ-1190: a DIRECT read a batch at a time ------------------------------------------------

    @property
    def supports_streaming(self) -> bool:  # REQ-1190
        return True

    async def open_stream(self, statement: BoundStatement) -> DirectResultStream:
        """The result a batch at a time on a ``stream_results`` connection: the dialect reads
        from the server as ``fetchmany`` asks (a server-side cursor where the DBAPI has one),
        so one batch is held, never the result."""
        executable, bind = _executable(statement, self.bind_style)
        engine = self._engine
        if engine is None:
            raise RuntimeError("SQLAlchemyDriver is not connected")
        # In-thread, as every DIRECT stream is (PooledCursorStream): the request's deadline is
        # bound to this thread, and the statement's cancel is registered with it here.
        return SqlAlchemyResultStream(engine, executable, bind, answered_types(statement.lowered))

    async def close(self) -> None:
        with self._file_lock:
            file, self._file = self._file, None
            engine, self._engine = self._engine, None
        if file is not None:
            file.close()
        if engine is not None:
            loop = asyncio.get_running_loop()
            await loop.run_in_executor(None, engine.dispose)

    @property
    def is_connected(self) -> bool:
        return self._engine is not None


class SqlAlchemyResultStream(DirectResultStream):  # REQ-1190
    """One statement's result read a batch at a time from a ``stream_results`` connection. A read
    to its end closes the connection back to its pool; one closed early, failed, or cut by the
    request's deadline has its statement cancelled through its driver, and the
    connection invalidated (its protocol state is unknown) -- never pooled again."""

    def __init__(
        self,
        engine: Any,  # noqa: ANN401
        executable: Any,  # noqa: ANN401
        bind: dict[str, Any],
        column_types: list[str] | None = None,
    ) -> None:
        self.column_names = []
        self.column_types = column_types
        self._conn: Any = engine.connect().execution_options(stream_results=True)
        self._result: Any = None
        try:
            self._cancel = sqlalchemy_cancel(self._conn)
            with request_deadline.cancel_on_deadline(self._cancel):
                if engine.dialect.name == "sqlite":
                    _wait_for_file(self._conn)
                self._result = _run_on(self._conn, executable, bind)
            if not self._result.returns_rows:
                self._release(completed=True)
            else:
                self.column_names = list(self._result.keys())
        except BaseException:
            self._release(completed=False)
            raise

    def _release(self, *, completed: bool) -> None:
        conn, self._conn = self._conn, None
        result, self._result = self._result, None
        if conn is None:
            return
        if completed:
            if result is not None:
                result.close()
            conn.close()
            return
        try:
            if result is not None:
                self._cancel()
        except Exception:  # noqa: BLE001 — the connection is invalidated whatever the cancel did
            pass
        finally:
            conn.invalidate()
            conn.close()

    # Async only for the DirectResultStream awaitable contract; fetches synchronously in-thread.
    async def fetch(self, size: int) -> list[tuple]:
        result = self._result
        if result is None:
            return []
        try:
            with request_deadline.cancel_on_deadline(self._cancel):
                rows = [tuple(r) for r in result.fetchmany(size)]
        except BaseException:
            self._release(completed=False)
            raise
        if not rows:
            self._release(completed=True)
        return rows

    async def close(self) -> None:
        self._release(completed=False)

    def __del__(self) -> None:
        if self._conn is not None:
            self._release(completed=False)


def trino_driver() -> SQLAlchemyDriver:  # REQ-2251: the trino descriptor's driver
    """A remote Trino/Presto coordinator read as a SOURCE through the trino.sqlalchemy dialect
    (the URL's database part is the catalog), then landed."""
    return SQLAlchemyDriver("trino")
