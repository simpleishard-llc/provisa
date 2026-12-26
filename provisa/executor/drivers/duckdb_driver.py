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

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import duckdb

from provisa.transpiler.bind_style import DOLLAR, BoundStatement
from provisa.core import engine_memory, request_deadline
from provisa.core.sync_pool import SOURCE_POOL_MAX, BlockingPool
from provisa.executor.drivers.base import DirectDriver
from provisa.executor.drivers.cursor_stream import FETCH_CHUNK_ROWS
from provisa.executor.drivers.duckdb_arrow import LOSSLESS_ARROW, answered_batches, arrow_rows
from provisa.executor.drivers.row_load import RowLoad
from provisa.executor.result import ArrowResult, QueryResult

# Requirements: REQ-027, REQ-068, REQ-586, REQ-1882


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


#: The statements that change rows; DuckDB answers one without RETURNING with a one-row
#: ``Count`` result.
_CHANGES_ROWS = frozenset(
    {duckdb.StatementType.INSERT, duckdb.StatementType.UPDATE, duckdb.StatementType.DELETE}
)


def _arrow_result(cursor: Any) -> QueryResult:  # noqa: ANN401 — a DuckDB connection or cursor
    """The result of the statement ``cursor`` last ran, read through DuckDB's Arrow export, never
    its DB-API rows (REQ-2194): the table, with its rows built from it now, on this thread
    (duckdb_arrow.arrow_rows). The cursor exports losslessly (duckdb_arrow.LOSSLESS_ARROW)."""
    if not cursor.description:
        return QueryResult(rows=[], column_names=[])
    return ArrowResult(cursor.to_arrow_table(), to_rows=arrow_rows).with_rows()


def _answered(cursor: Any, sql: str) -> QueryResult:  # noqa: ANN401 — a DuckDB connection
    """``_arrow_result``, a write without RETURNING reporting the rows it changed as its count,
    the way every other driver reports one (QueryResult.rowcount), not as a ``Count`` row."""
    # DuckDB answers the last statement of the text.
    last = cursor.extract_statements(sql)[-1]
    counted = [d[0] for d in cursor.description or ()] == ["Count"]
    if not counted or last.type not in _CHANGES_ROWS or _returns_rows(last.query):
        return _arrow_result(cursor)
    [(count,)] = cursor.fetchall()
    return QueryResult(rows=[], column_names=[], rowcount=count)


def _returns_rows(sql: str) -> bool:
    """Whether the write answers rows of its own, a RETURNING column possibly named Count."""
    import sqlglot
    from sqlglot import exp

    return sqlglot.parse_one(sql, read="duckdb").find(exp.Returning) is not None


class _ArrowCursor:
    """A DuckDB cursor read through its Arrow reader for :class:`PooledArrowCursorStream`:
    ``fetch_batch`` hands on DuckDB's next record batch, never its DB-API rows (REQ-2194); an
    engine error met in a later batch is PostgreSQL's own (duckdb_arrow.answered_batches)."""

    def __init__(self, conn: Any) -> None:  # noqa: ANN401 — a DuckDB connection
        self._cursor = conn.cursor()
        self._description: Any = None
        self._reader: Iterator[Any] | None = None
        self.schema: Any = None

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
            reader = rel.to_arrow_reader(FETCH_CHUNK_ROWS)
            self.schema = reader.schema
            self._reader = answered_batches(reader)

    def fetch_batch(self) -> Any:  # noqa: ANN401 — a pyarrow RecordBatch, or None once exhausted
        if self._reader is None:
            return None
        batch = next(self._reader, None)
        if batch is None:
            self._reader = None
        return batch

    def interrupt(self) -> None:
        self._cursor.interrupt()

    def close(self) -> None:
        self._reader = None
        self._cursor.close()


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
        self._shown = ":memory:"  # the database as the source names it, for messages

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

        self._shown = database
        self._database = resolve_path(database) if _is_file(database) else database
        self._min_pool, self._max_pool = min_pool, max_pool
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
                return self._read(args)
        return self._write(args)

    def _read(self, args: tuple) -> QueryResult:
        with self._require_pool().connection(is_broken=_is_broken) as conn:
            conn.execute(LOSSLESS_ARROW)
            with request_deadline.cancel_on_deadline(conn.interrupt):
                conn.execute(*args)
                return _answered(conn, args[0])

    @contextmanager
    def _opened_to_write(self) -> Iterator[Any]:
        """A read-write connection to the database file, for the block alone."""
        from provisa.federation import file_locks

        file_locks.refuse_unprotected(self._database, self._shown)
        with file_locks.exclusive(self._database):
            try:
                conn = engine_memory.connect(self._database)
            except duckdb.IOException as exc:
                if file_locks.is_lock_conflict(exc):
                    raise file_locks.FileLocked(self._shown) from None
                raise
            try:
                yield conn
            finally:
                conn.close()

    def _write(self, args: tuple) -> QueryResult:
        with self._opened_to_write() as conn:
            conn.execute(LOSSLESS_ARROW)
            with request_deadline.cancel_on_deadline(conn.interrupt):
                conn.execute(*args)
                return _answered(conn, args[0])

    # Async only for the DirectDriver awaitable contract; executes synchronously in-thread.
    async def load(self, load: RowLoad) -> None:  # REQ-586
        """The rows in INSERTs of many, in one transaction: on the file opened once for the whole
        load, or on a pooled connection of a database in memory."""
        held = (
            self._opened_to_write()
            if _is_file(self._database)
            else self._require_pool().connection(is_broken=_is_broken)
        )
        with held as conn, request_deadline.cancel_on_deadline(conn.interrupt):
            conn.begin()
            try:
                for statement in load.statements(self.load_limits):
                    conn.execute(*statement.args(self.bind_style))
                conn.commit()
            except BaseException as exc:
                if not _is_broken(exc) and not request_deadline.interrupted(exc):
                    conn.rollback()
                raise

    # Async only for the DirectDriver awaitable contract; closes synchronously in-thread.
    @property
    def supports_streaming(self) -> bool:  # REQ-1190
        return True

    async def open_stream(self, statement: BoundStatement) -> Any:  # REQ-1190
        """The result a batch at a time: a cursor of the pooled connection, read through its
        Arrow reader (:class:`_ArrowCursor`) and handed on as its record batches (REQ-2194);
        DuckDB's own ``interrupt`` stops a statement still running."""
        from provisa.executor.drivers.cursor_stream import PooledArrowCursorStream

        return PooledArrowCursorStream(
            self._require_pool(),
            open_cursor=_ArrowCursor,
            execute=lambda cur: cur.execute(statement),
            columns=lambda cur: [desc[0] for desc in cur.description],
            cancel=lambda _conn, cur: cur.interrupt(),
            to_rows=arrow_rows,
        )

    async def close(self) -> None:
        if self._holder is not None:
            from provisa.federation import file_locks

            file_locks.unregister(self._database, self._holder)
            self._holder = None
        self._let_go()

    @property
    def is_connected(self) -> bool:
        return self._pool is not None
