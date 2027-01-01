# Copyright (c) 2026 Kenneth Stott
# Canary: 82037dbb-0db6-4ad0-92bf-59b01efe826c
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""DuckDB direct driver. Sync but in-process and fast — no pool needed."""

from __future__ import annotations

import threading
import weakref
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from typing import TYPE_CHECKING, Any

import duckdb
from sqlglot import exp

from provisa.transpiler.bind_style import DOLLAR, BoundStatement
from provisa.core import engine_memory, request_deadline
from provisa.core.sync_pool import SOURCE_POOL_MAX, BlockingPool
from provisa.executor.drivers.base import DirectDriver
from provisa.executor.drivers.cursor_stream import FETCH_CHUNK_ROWS, PooledArrowCursorStream
from provisa.executor.drivers.duckdb_arrow import LOSSLESS_ARROW, answered_batches, arrow_rows
from provisa.executor.drivers.row_load import RowLoad
from provisa.executor.result import ArrowResult, QueryResult

if TYPE_CHECKING:
    from provisa.federation.file_locks import ReadHold

# Requirements: REQ-027, REQ-068, REQ-586, REQ-1882, REQ-1905, REQ-1997


def _is_broken(exc: BaseException) -> bool:
    """A failure after which the connection cannot be trusted: it is closed, not pooled."""
    return isinstance(exc, (duckdb.ConnectionException, duckdb.FatalException))


#: The statements that only read; any other changes the database and opens it read-write.
_READS = frozenset(
    {
        duckdb.StatementType.SELECT,
        duckdb.StatementType.EXPLAIN,
        duckdb.StatementType.PRAGMA,
        duckdb.StatementType.SET,
        duckdb.StatementType.VARIABLE_SET,
        duckdb.StatementType.PREPARE,
        duckdb.StatementType.RELATION,
        duckdb.StatementType.TRANSACTION,
    }
)


def _is_file(database: str) -> bool:
    return database not in ("", ":memory:") and not database.startswith(":memory:")


def _arrow_result(cursor: Any) -> QueryResult:  # noqa: ANN401 — a DuckDB connection or cursor
    """The result of the statement ``cursor`` last ran, read through DuckDB's Arrow export, never
    its DB-API rows (REQ-2194): the table, with its rows built from it now, on this thread
    (duckdb_arrow.arrow_rows). The cursor exports losslessly (duckdb_arrow.LOSSLESS_ARROW)."""
    if not cursor.description:
        return QueryResult(rows=[], column_names=[])
    return ArrowResult(cursor.to_arrow_table(), to_rows=arrow_rows).with_rows()


def _answered(cursor: Any, statement: BoundStatement) -> QueryResult:  # noqa: ANN401 — a connection
    """``_arrow_result``; a role's write without RETURNING, read from its tree (REQ-913), reports
    the rows it changed as its count, the way every other driver reports one
    (QueryResult.rowcount), not as the one-row ``Count`` result DuckDB answers it with. A statement
    Provisa composed itself has no tree and is answered as DuckDB answers it."""
    tree = statement.lowered
    if not isinstance(tree, (exp.Insert, exp.Update, exp.Delete, exp.Merge)) or tree.find(
        exp.Returning
    ):
        return _arrow_result(cursor)
    [(count,)] = cursor.fetchall()
    return QueryResult(rows=[], column_names=[], rowcount=count)


class _ArrowCursor:
    """A DuckDB cursor read through its Arrow reader for :class:`PooledArrowCursorStream`:
    ``fetch_batch`` hands on DuckDB's next record batch, never its DB-API rows (REQ-2194); an
    engine error met in a later batch is PostgreSQL's own (duckdb_arrow.answered_batches).

    Its close closes DuckDB's own reader. The reader keeps the database instance open after the
    cursor and every connection are closed, for as long as anything still names it (a traceback, a
    cycle), and ``duckdb.connect`` of the same file then spins, uninterruptibly, until it is gone."""

    def __init__(self, conn: Any) -> None:  # noqa: ANN401 — a DuckDB connection
        self._cursor = conn.cursor()
        self._description: Any = None
        self._reader: Any = None
        self._batches: Iterator[Any] | None = None
        self.schema: Any = None
        # The driver's close interrupts a read from its own thread: never a cursor being closed.
        self._closing = threading.Lock()
        self._closed = False

    @property
    def description(self) -> Any:  # noqa: ANN401 — DuckDB's description
        return self._description

    def execute(self, statement: BoundStatement) -> None:
        self._cursor.execute(LOSSLESS_ARROW)
        # The statement as a relation: DuckDB 2.0's DB-API result hands its Arrow reader over only
        # once it has computed the whole result, so a later batch's error would be raised here,
        # not as that batch is read.
        text, *values = statement.args(DOLLAR)
        rel = self._cursor.sql(text, params=values[0]) if values else self._cursor.sql(text)
        self._description = rel.description
        if self._description:
            self._reader = rel.to_arrow_reader(FETCH_CHUNK_ROWS)
            self.schema = self._reader.schema
            self._batches = answered_batches(self._reader)

    def fetch_batch(self) -> Any:  # noqa: ANN401 — a pyarrow RecordBatch, or None once exhausted
        if self._batches is None:
            return None
        batch = next(self._batches, None)
        if batch is None:
            self._batches = None
        return batch

    def interrupt(self) -> None:
        with self._closing:
            if not self._closed:
                self._cursor.interrupt()

    def close(self) -> None:
        with self._closing:
            if self._closed:
                return
            self._batches = None
            if self._reader is not None:
                self._reader.close()
            self._cursor.close()
            self._closed = True


class SourceClosed(RuntimeError):
    """A result still being read when its source's driver was closed: it ends there, by name, never
    as if it had been read to its end."""

    def __init__(self, shown: str) -> None:
        super().__init__(f"the DuckDB source {shown} is closed: its open results end with it")


class _OpenRead(PooledArrowCursorStream):
    """A result of the driver's still being read. It keeps the driver's gate held for read until it
    ends, so a write waits for it, within the write's own deadline (REQ-1905), before it lets the
    file go; the driver's close ends it."""

    def __init__(
        self, driver: DuckDBDriver, pool: BlockingPool[Any], statement: BoundStatement
    ) -> None:
        self._driver = driver
        #: The gate's read, once this result has it to give back (``ReadHold.kept``).
        self.hold: ReadHold | None = None
        # Held while a batch is read and while the stream ends: the driver's close never closes a
        # reader under a read in progress (it interrupts that read first).
        self._reading = threading.Lock()
        self._shut = False  # ended by the driver's close, not by its consumer
        super().__init__(
            pool,
            open_cursor=_ArrowCursor,
            execute=lambda cur: cur.execute(statement),
            columns=lambda cur: [desc[0] for desc in cur.description],
            cancel=lambda _conn, cur: cur.interrupt(),
            to_rows=arrow_rows,
        )

    @property
    def ended(self) -> bool:
        return self._cursor is None

    # Async only for the DirectResultStream awaitable contract; fetches synchronously in-thread.
    async def fetch_arrow(self) -> Any:
        with self._reading:
            if self._shut:
                raise SourceClosed(self._driver.shown)
            try:
                return await super().fetch_arrow()
            except BaseException as exc:
                if self._shut:
                    raise SourceClosed(self._driver.shown) from exc
                raise

    # Async only for the DirectResultStream awaitable contract; closes synchronously in-thread.
    async def close(self) -> None:
        with self._reading:
            self._release(completed=False)

    def end_at_close(self) -> None:
        """The driver is closing: a batch being read is interrupted, then the stream ends."""
        self._shut = True
        cursor = self._cursor
        if cursor is not None:
            cursor.interrupt()
        with self._reading:
            self._release(completed=False)

    def _release(self, *, completed: bool) -> None:
        shield = request_deadline.shielded()
        with shield.lock:
            shield.settle()
            cursor = self._cursor
            try:
                try:
                    if cursor is not None:
                        cursor.close()
                finally:
                    super()._release(completed=completed)
            finally:
                hold, self.hold = self.hold, None
                if hold is not None and hold.kept:
                    self._driver.read_ended(self)


class DuckDBDriver(DirectDriver):  # REQ-027, REQ-068, REQ-1997
    """A DuckDB connection holds one current result and is not shareable between threads (the
    module declares threadsafety 1). Every request runs on its own thread (REQ-1882), so each
    borrows its own connection from a bounded pool: a CURSOR of the one database connection —
    DuckDB's per-thread connection onto the same database, in-memory databases included — used by
    one request at a time.

    REQ-1997: a database file is held READ-ONLY, so every process and node can read it at once
    (DuckDB shares a file among read-only opens only). A statement that changes it pauses this
    process's holders of the file (``federation.file_locks.exclusive``: this pool, the engine's
    attach), opens it read-write for that statement alone and closes it; when another process or
    node has the file open the open cannot take its lock, and the write is refused as locked."""

    #: REQ-913: DuckDB's own ``$N`` by number, the values a list.
    bind_style = DOLLAR

    # Bounded wait for a pooled connection when all are checked out (request deadline permitting).
    _ACQUIRE_TIMEOUT = 10.0

    def __init__(self) -> None:
        self._database: str = ":memory:"
        self._root: duckdb.DuckDBPyConnection | None = None
        self._pool: BlockingPool[Any] | None = None
        self._min_pool = 1
        self._max_pool = SOURCE_POOL_MAX
        # Reads hold it shared; a write's pause holds it alone while the file is let go.
        from provisa.federation.file_locks import ReadersWriterGate

        self._gate = ReadersWriterGate()
        self._holder: int | None = None
        self.shown = ":memory:"  # the database as the source names it, for messages
        # The results still being read, which the close ends; weakly, as one dropped ends itself.
        self._open_reads: weakref.WeakSet[_OpenRead] = weakref.WeakSet()
        self._open_reads_lock = threading.RLock()  # a dropped result ends in any allocation
        self._closed = False

    def _open(self) -> None:
        database = self._database
        root = engine_memory.connect(database, read_only=_is_file(database))
        self._root = root
        self._pool = BlockingPool(
            root.cursor,
            lambda c: c.close(),
            minsize=max(self._min_pool, 1),
            maxsize=self._max_pool,
            wait_s=self._ACQUIRE_TIMEOUT,
            name=f"duckdb:{database}",
        )

    def _let_go(self) -> None:
        pool, self._pool = self._pool, None
        root, self._root = self._root, None
        if pool is not None:
            pool.closeall()
        if root is not None:
            root.close()

    @contextmanager
    def _paused(self) -> Iterator[None]:
        # REQ-1905: let go and never opened again, the source would refuse every later read.
        with self._gate.write(), request_deadline.holding(self._let_go, self._open):
            yield

    # Async only for the DirectDriver awaitable contract; connects synchronously in-thread.
    async def connect(  # pyright: ignore[reportIncompatibleMethodOverride]
        self,
        host: str,  # pyright: ignore[reportUnusedParameter]
        port: int,  # pyright: ignore[reportUnusedParameter]
        database: str,
        user: str,  # pyright: ignore[reportUnusedParameter]
        password: str,  # pyright: ignore[reportUnusedParameter]
        min_pool: int = 1,
        max_pool: int = SOURCE_POOL_MAX,
    ) -> None:
        # DuckDB: database is a file path or :memory:. A path written with the org's tokens
        # ({files}/..., REQ-1997) is opened where it resolves; messages name it as written.
        from provisa.core.org_files import resolve_path

        self.shown = database
        self._database = resolve_path(database) if _is_file(database) else database
        self._min_pool, self._max_pool = min_pool, max_pool
        self._closed = False
        self._open()
        assert self._root is not None
        engine_memory.log_limit(self._root, f"source {database}")
        if _is_file(database):
            from provisa.federation import file_locks

            self._holder = file_locks.register(self._database, self._paused)

    def _require_pool(self) -> BlockingPool[Any]:
        if self._pool is None:
            raise RuntimeError("DuckDBDriver is not connected")
        return self._pool

    def _writes(self, sql: str) -> bool:
        if not _is_file(self._database):
            return False
        with self._require_pool().connection(is_broken=_is_broken) as conn:
            return any(s.type not in _READS for s in conn.extract_statements(sql))

    # Async only for the DirectDriver awaitable contract; executes synchronously in-thread.
    async def execute(self, statement: BoundStatement) -> QueryResult:
        args = statement.args(self.bind_style)
        with self._gate.read():
            # DuckDB types a query led by a CTE that writes as a SELECT: the tree says it writes.
            writes = self._writes(statement.text) or (
                statement.lowered is not None and _is_file(self._database) and statement.writes
            )
            if not writes:
                return self._read(statement, args)
        return self._write(statement, args)

    def _read(self, statement: BoundStatement, args: tuple) -> QueryResult:
        with self._require_pool().connection(is_broken=_is_broken) as conn:
            conn.execute(LOSSLESS_ARROW)
            with request_deadline.cancel_on_deadline(conn.interrupt):
                conn.execute(*args)
                return _answered(conn, statement)

    @contextmanager
    def _opened_to_write(self) -> Iterator[Any]:
        """A read-write connection to the database file, for the block alone."""
        from provisa.federation import file_locks

        file_locks.refuse_unprotected(self._database, self.shown)
        with file_locks.exclusive(self._database):
            try:
                conn = engine_memory.connect(self._database)
            except duckdb.IOException as exc:
                if file_locks.is_lock_conflict(exc):
                    raise file_locks.FileLocked(self.shown) from None
                raise
            try:
                yield conn
            finally:
                conn.close()

    def _write(self, statement: BoundStatement, args: tuple) -> QueryResult:
        with self._opened_to_write() as conn:
            conn.execute(LOSSLESS_ARROW)
            with request_deadline.cancel_on_deadline(conn.interrupt):
                conn.execute(*args)
                return _answered(conn, statement)

    @contextmanager
    def _begun(self) -> Iterator[Any]:
        """A connection in one transaction: of the file opened once for the whole block, or a
        pooled one of a database in memory."""
        held = (
            self._opened_to_write()
            if _is_file(self._database)
            else self._require_pool().connection(is_broken=_is_broken)
        )
        with held as conn, request_deadline.cancel_on_deadline(conn.interrupt):
            conn.begin()
            try:
                yield conn
                conn.commit()
            except BaseException as exc:
                if not _is_broken(exc) and not request_deadline.interrupted(exc):
                    conn.rollback()
                raise

    # Async only for the DirectDriver awaitable contract; executes synchronously in-thread.
    async def load(self, load: RowLoad) -> None:  # REQ-586
        """The rows in INSERTs of many, in one transaction."""
        with self._begun() as conn:
            for statement in load.statements(self.load_limits):
                conn.execute(*statement.args(self.bind_style))

    @contextmanager
    def _one_transaction(self) -> Iterator[Callable[[BoundStatement], QueryResult]]:
        with self._begun() as conn:
            conn.execute(LOSSLESS_ARROW)

            def run(statement: BoundStatement) -> QueryResult:
                conn.execute(*statement.args(self.bind_style))
                return _answered(conn, statement)

            yield run

    def one_transaction(
        self,
    ) -> AbstractContextManager[Callable[[BoundStatement], QueryResult]] | None:  # REQ-039
        return self._one_transaction()

    # Async only for the DirectDriver awaitable contract; closes synchronously in-thread.
    @property
    def supports_streaming(self) -> bool:  # REQ-1190
        return True

    async def open_stream(self, statement: BoundStatement) -> Any:  # REQ-1190
        """The result a batch at a time: a cursor of the pooled connection, read through its
        Arrow reader (:class:`_ArrowCursor`) and handed on as its record batches (REQ-2194);
        DuckDB's own ``interrupt`` stops a statement still running. The gate stays held for read
        until the result ends (:class:`_OpenRead`)."""
        with self._gate.read() as hold:
            stream = _OpenRead(self, self._require_pool(), statement)
            if stream.ended:  # a statement with no result: nothing to read
                return stream
            with self._open_reads_lock:
                closed = self._closed
                if not closed:
                    stream.hold = hold
                    self._open_reads.add(stream)
                    hold.kept = True  # the stream gives the read back (read_ended)
            if closed:
                await stream.close()
                raise SourceClosed(self.shown)
            return stream

    def read_ended(self, stream: _OpenRead) -> None:
        with self._open_reads_lock:
            self._open_reads.discard(stream)
        self._gate.release_read()

    async def close(self) -> None:
        if self._holder is not None:
            from provisa.federation import file_locks

            file_locks.unregister(self._database, self._holder)
            self._holder = None
        # A result still being read would keep the file's database open past this close, and the
        # next open of the file would wait for it for good.
        with self._open_reads_lock:
            self._closed = True
            streams = list(self._open_reads)
        for stream in streams:
            stream.end_at_close()
        self._let_go()

    @property
    def is_connected(self) -> bool:
        return self._pool is not None
