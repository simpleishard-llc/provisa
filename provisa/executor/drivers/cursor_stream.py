# Copyright (c) 2026 Kenneth Stott
# Canary: 8c246134-1571-4e5c-8715-0b0ff78a7527
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A DIRECT read handed back in bounded batches by a blocking DB-API driver (REQ-1190).

MySQL / MariaDB (PyMySQL's unbuffered cursor), SQL Server (pyodbc) and Oracle (oracledb) each
fetch from the server as ``fetchmany`` asks, so a stream over one holds one batch, not the
result. The connection is borrowed from the driver's pool for the stream's life. A stream read
to its end gives the connection back; one closed early has its statement cancelled and the
connection discarded (its protocol state is unknown), as does one whose read fails or is cut
by the request's deadline.
"""

# Requirements: REQ-1190, REQ-1905, REQ-1915

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from provisa.core import request_deadline
from provisa.core.sync_pool import BlockingPool
from provisa.executor.drivers.base import DirectArrowStream, DirectResultStream

log = logging.getLogger(__name__)

#: Rows converted per fetch of a materialized result, between two looks at the request's
#: deadline (the PostgreSQL driver's chunk).
FETCH_CHUNK_ROWS = 50_000


def fetch_chunked(cursor: Any) -> list[tuple]:
    """Every row of ``cursor``'s result, fetched in chunks with the request's deadline checked
    between them, not in one ``fetchall()`` the deadline cannot end until it returns."""
    rows: list[tuple] = []
    while chunk := cursor.fetchmany(FETCH_CHUNK_ROWS):
        rows.extend(tuple(r) for r in chunk)
        request_deadline.check()
    return rows


class PooledCursorStream(DirectResultStream):
    """One statement's result, read a batch at a time from a cursor on a pooled connection.

    ``open_cursor(conn)`` makes the driver's streaming cursor; ``execute(cursor)`` runs the
    statement; ``columns(cursor)`` names the result's columns; ``cancel(conn, cursor)`` stops a
    statement still sending rows; ``finish(conn)`` ends a read that completed (a commit where
    the driver needs one). ``per_fetch(cursor, size)`` sets what the driver buffers per round
    trip to the batch the reader asked for, for a driver that buffers by a cursor setting."""

    def __init__(
        self,
        pool: BlockingPool[Any],
        *,
        open_cursor: Callable[[Any], Any],
        execute: Callable[[Any], None],
        columns: Callable[[Any], list[str]],
        cancel: Callable[[Any, Any], None],
        finish: Callable[[Any], None] | None = None,
        per_fetch: Callable[[Any, int], None] | None = None,
    ) -> None:
        self._pool = pool
        self._cancel = cancel
        self._finish = finish
        self._per_fetch = per_fetch
        self._conn: Any = None
        self._cursor: Any = None
        self.column_names = []
        self.column_types = None
        shield = request_deadline.shielded()
        conn = None
        try:
            with shield.lock:
                shield.settle()
                conn = pool.getconn()
            cursor = open_cursor(conn)
            self._conn, self._cursor = conn, cursor
            with request_deadline.cancel_on_deadline(lambda: cancel(conn, cursor)):
                execute(cursor)
            if cursor.description is None:
                self._release(completed=True)  # a statement with no result: nothing to read
            else:
                self.column_names = columns(cursor)
        except BaseException:
            if self._conn is None and conn is not None:
                with shield.lock:
                    shield.settle()
                    pool.discard(conn)
            else:
                self._release(completed=False)
            raise

    def _release(self, *, completed: bool) -> None:
        """Give the connection back (a completed read) or discard it (anything else). Taken
        inside the shield: the request's deadline does not interrupt it (REQ-1905)."""
        shield = request_deadline.shielded()
        with shield.lock:
            shield.settle()
            conn, self._conn = self._conn, None
            cursor, self._cursor = self._cursor, None
            if conn is None:
                return
            if completed:
                try:
                    cursor.close()
                    if self._finish is not None:
                        self._finish(conn)
                except BaseException:
                    self._pool.discard(conn)
                    raise
                self._pool.putconn(conn)
                return
            try:
                self._cancel(conn, cursor)
            except Exception as exc:  # allow-ble: the connection is discarded whatever the cancel did; a failed cancel is logged with its cause
                log.warning("cancelling an abandoned DIRECT stream failed: %s", exc)
            self._pool.discard(conn)

    # Async only for the DirectResultStream awaitable contract; fetches synchronously in-thread.
    async def fetch(self, size: int) -> list[tuple]:
        conn, cursor = self._conn, self._cursor
        if cursor is None:
            return []
        try:
            if self._per_fetch is not None:
                self._per_fetch(cursor, size)
            with request_deadline.cancel_on_deadline(lambda: self._cancel(conn, cursor)):
                rows = cursor.fetchmany(size)
        except BaseException:
            self._release(completed=False)
            raise
        if not rows:
            self._release(completed=True)
            return []
        return [tuple(r) for r in rows]

    # Async only for the DirectResultStream awaitable contract; closes synchronously in-thread.
    async def close(self) -> None:
        self._release(completed=False)

    def __del__(self) -> None:
        # A stream dropped without close() — its request ended between open and whatever would
        # have closed it — still frees its pool slot.
        if self._conn is not None:
            self._release(completed=False)


class PooledArrowCursorStream(DirectArrowStream, PooledCursorStream):  # REQ-2194
    """A :class:`PooledCursorStream` whose cursor fetches Arrow: its Arrow face hands on the
    driver's record batches as it fetched them, and its row face builds rows from them only as a
    row consumer pulls them (:class:`DirectArrowStream`).

    Beside what :class:`PooledCursorStream` asks of the cursor, it has ``schema`` (the result's
    Arrow schema, read once it has run) and ``fetch_batch()`` (the next record batch, ``None``
    once exhausted); ``to_rows(batch)`` builds a batch's rows as the driver's own rows hold them.
    A statement with no result has no columns: its schema is the empty one."""

    def __init__(
        self,
        pool: BlockingPool[Any],
        *,
        open_cursor: Callable[[Any], Any],
        execute: Callable[[Any], None],
        columns: Callable[[Any], list[str]],
        cancel: Callable[[Any, Any], None],
        to_rows: Callable[[Any], list[tuple]],
        finish: Callable[[Any], None] | None = None,
    ) -> None:
        import pyarrow as pa

        DirectArrowStream.__init__(self)
        self.to_rows = to_rows
        self.schema = pa.schema([])
        PooledCursorStream.__init__(
            self,
            pool,
            open_cursor=open_cursor,
            execute=execute,
            columns=columns,
            cancel=cancel,
            finish=finish,
        )
        if self._cursor is not None:
            self.schema = self._cursor.schema

    # Async only for the DirectResultStream awaitable contract; fetches synchronously in-thread.
    async def fetch_arrow(self) -> Any:
        conn, cursor = self._conn, self._cursor
        if cursor is None:
            return None
        try:
            with request_deadline.cancel_on_deadline(lambda: self._cancel(conn, cursor)):
                batch = cursor.fetch_batch()
        except BaseException:
            self._release(completed=False)
            raise
        if batch is None:
            self._release(completed=True)
        return batch


class CursorStream(DirectResultStream):
    """One statement's result, read a batch at a time from a cursor on a connection the driver
    keeps for itself (no pool to give back to): a thread-safe client such as Snowflake's, or a
    per-statement job such as BigQuery's. ``open_cursor()`` makes the cursor; ``execute(cursor)``
    runs the statement; ``cancel(cursor)`` stops a statement still sending rows. The cursor needs
    ``description`` (None for a statement with no result), ``fetchmany`` and ``close``."""

    def __init__(
        self,
        *,
        open_cursor: Callable[[], Any],
        execute: Callable[[Any], None],
        cancel: Callable[[Any], None],
    ) -> None:
        self._cancel = cancel
        self.column_names = []
        self.column_types = None
        cursor = open_cursor()
        self._cursor: Any = cursor
        try:
            with request_deadline.cancel_on_deadline(lambda: cancel(cursor)):
                execute(cursor)
            if cursor.description is None:
                self._release(completed=True)
            else:
                self.column_names = [d[0] for d in cursor.description]
        except BaseException:
            self._release(completed=False)
            raise

    def _release(self, *, completed: bool) -> None:
        cursor, self._cursor = self._cursor, None
        if cursor is None:
            return
        if not completed:
            try:
                self._cancel(cursor)
            except Exception as exc:  # allow-ble: the cursor is closed whatever the cancel did
                log.warning("cancelling an abandoned DIRECT stream failed: %s", exc)
        cursor.close()

    # Async only for the DirectResultStream awaitable contract; fetches synchronously in-thread.
    async def fetch(self, size: int) -> list[tuple]:
        cursor = self._cursor
        if cursor is None:
            return []
        try:
            with request_deadline.cancel_on_deadline(lambda: self._cancel(cursor)):
                rows = cursor.fetchmany(size)
        except BaseException:
            self._release(completed=False)
            raise
        if not rows:
            self._release(completed=True)
            return []
        return [tuple(r) for r in rows]

    # Async only for the DirectResultStream awaitable contract; closes synchronously in-thread.
    async def close(self) -> None:
        self._release(completed=False)

    def __del__(self) -> None:
        if self._cursor is not None:
            self._release(completed=False)


class ArrowCursorStream(DirectArrowStream, CursorStream):  # REQ-2194
    """A :class:`CursorStream` whose cursor fetches Arrow: its Arrow face hands on the driver's
    record batches as it fetched them, and its row face builds rows from them only as a row
    consumer pulls them (:class:`DirectArrowStream`).

    Beside what :class:`CursorStream` asks of the cursor, it has ``schema`` (the result's Arrow
    schema, known once it has run) and ``fetch_batch()`` (the next record batch, ``None`` once
    exhausted); ``to_rows(batch)`` builds a batch's rows as the driver's own rows hold them. A
    statement with no result has no columns: its schema is the empty one."""

    def __init__(
        self,
        *,
        open_cursor: Callable[[], Any],
        execute: Callable[[Any], None],
        cancel: Callable[[Any], None],
        to_rows: Callable[[Any], list[tuple]],
    ) -> None:
        import pyarrow as pa

        DirectArrowStream.__init__(self)
        self.to_rows = to_rows
        self.schema = pa.schema([])
        CursorStream.__init__(self, open_cursor=open_cursor, execute=execute, cancel=cancel)
        if self._cursor is not None:
            self.schema = self._cursor.schema

    # Async only for the DirectResultStream awaitable contract; fetches synchronously in-thread.
    async def fetch_arrow(self) -> Any:
        cursor = self._cursor
        if cursor is None:
            return None
        try:
            with request_deadline.cancel_on_deadline(lambda: self._cancel(cursor)):
                batch = cursor.fetch_batch()
        except BaseException:
            self._release(completed=False)
            raise
        if batch is None:
            self._release(completed=True)
        return batch
