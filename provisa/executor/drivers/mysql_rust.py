# Copyright (c) 2026 Kenneth Stott
# Canary: 17c64f28-4811-4f4a-a9c1-42bc5ad1a1c6
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""MySQL, MariaDB and SingleStore through the Rust driver (REQ-2415, provisa._encoders.mysqlexec).

The driver owns its connections: it opens, signs in (with every method PyMySQL has), encrypts
(rustls, against the authorities Python's default context trusts), pools and ages them in Rust.
A statement runs with the GIL released up to the request's deadline, which cancels it with
``KILL QUERY <thread_id>`` from a second connection (REQ-1882). A large answer is read as it arrives
(REQ-1190). Its result is the server's own bytes (``mysqlexec.RawResult``): the encoders read them
where they are (``json.MyBatches``), and a caller that reads rows gets the values PyMySQL's driver
(``drivers.mysql.MySQLDriver``) would make of the same bytes, built in Rust.

Its answers are those of the PyMySQL driver byte for byte: the same text protocol, session (utf8mb4,
time zone UTC, autocommit), statement text (PyMySQL's own escaping) and value rules."""

# Requirements: REQ-2415, REQ-052, REQ-068, REQ-229, REQ-550, REQ-1190, REQ-1882, REQ-2050, REQ-2167

from __future__ import annotations

import contextlib
import logging
import struct
from collections.abc import Iterator, Sequence
from typing import TYPE_CHECKING, Any

import pymysql
import pymysql.converters
import pymysql.err

from provisa.core import request_deadline, sync_pool
from provisa.core.sync_pool import SOURCE_POOL_MAX, PoolTimeout
from provisa.executor.drivers.base import DirectDriver, DirectResultStream, GeneratedColumn
from provisa.executor.drivers.mysql import (
    _GENERATED_COLUMNS,
    _NOT_ROLLED_BACK,
    _STRICT_MODES,
    CONVERSIONS,
)
from provisa.executor.drivers.procedures import Ending
from provisa.executor.drivers.row_load import BatchLimits, RowLoad, RowsMayRemain
from provisa.executor.result import QueryResult
from provisa.transpiler.bind_style import FORMAT, BoundStatement

if TYPE_CHECKING:
    from provisa.transpiler.procedure_call import ProcedureCall

log = logging.getLogger(__name__)

#: The session each connection sets after it signs in, as the PyMySQL driver's does: PyMySQL's
#: ``SET NAMES`` for its utf8mb4, then the driver's ``init_command`` (REQ-2050: a TIMESTAMP read
#: in UTC). Autocommit is turned on by the Rust driver when the server's status says it is off.
SESSION = ("SET NAMES utf8mb4", "SET time_zone = '+00:00'")
#: PyMySQL's connect_timeout.
CONNECT_TIMEOUT_S = 10.0


def _mysqlexec() -> Any:  # noqa: ANN401 — the compiled module
    from provisa._encoders import mysqlexec

    return mysqlexec


def _raised(exc: BaseException) -> BaseException:
    """The exception the PyMySQL driver raises for the Rust driver's ``MySQLError``: the server's
    error packet as pymysql.err.raise_mysql_exception classes and words it, PyMySQL's client
    errors as its OperationalError, a pool's wait as BlockingPool's PoolTimeout."""
    kind, code, message, sqlstate = exc.args
    if kind == "server":
        packet = b"\xff" + struct.pack("<h", code)
        if sqlstate is not None:
            packet += b"#" + sqlstate.encode("ascii", "replace")
        try:
            pymysql.err.raise_mysql_exception(packet + message.encode("utf-8"))
        except pymysql.err.MySQLError as server_error:
            return server_error
    if kind == "client":
        return pymysql.err.OperationalError(code, message)
    if kind == "pool_timeout":
        return PoolTimeout(message)
    return RuntimeError(message)


@contextlib.contextmanager
def _translated() -> Iterator[None]:
    try:
        yield
    except _mysqlexec().MySQLError as exc:
        raise _raised(exc) from None


#: The conversions a PyMySQL connection writes values by (``Connection.encoders``: its ``conv``'s
#: entries keyed by type), the PyMySQL driver's CONVERSIONS.
_ENCODERS = {k: v for k, v in CONVERSIONS.items() if not isinstance(k, int)}


def _literal(value: object, no_backslash_escapes: bool) -> str:
    """``value`` written into a statement as PyMySQL's ``Connection.literal`` writes it: a str and
    bytes by the server's NO_BACKSLASH_ESCAPES flag, any other value by its conversion."""
    if isinstance(value, str):
        if no_backslash_escapes:
            return "'" + value.replace("'", "''") + "'"
        return "'" + pymysql.converters.escape_string(value) + "'"
    if isinstance(value, (bytes, bytearray)):
        if no_backslash_escapes:
            return "'{}'".format(
                bytes(value).replace(b"'", b"''").decode("ascii", "surrogateescape")
            )
        return pymysql.converters.escape_bytes(bytes(value))
    return pymysql.converters.escape_item(value, "utf8mb4", mapping=_ENCODERS)


def statement_text(statement: BoundStatement, no_backslash_escapes: bool) -> bytes:
    """The text PyMySQL's cursor sends for ``statement`` (``Cursor.execute``: ``mogrify``, then
    the connection's encoding): its values written in by PyMySQL's escaping (``_escape_args``),
    and a statement with no values sent as it is."""
    text, *values = statement.args(FORMAT)
    if values:
        args = values[0]
        if isinstance(args, (tuple, list)):
            text = text % tuple(_literal(a, no_backslash_escapes) for a in args)
        else:
            text = text % {k: _literal(v, no_backslash_escapes) for k, v in args.items()}
    return text.encode("utf8", "surrogateescape")


def trusted_authorities() -> list[bytes]:
    """The certificate authorities ``ssl.create_default_context()`` checks a server's certificate
    against (the PyMySQL driver's TLS), each as DER: what OpenSSL reads of its default file and
    directory."""
    import ssl
    from pathlib import Path

    context = ssl.create_default_context()
    paths = ssl.get_default_verify_paths()
    if paths.capath is not None:
        # OpenSSL reads the directory as it meets each authority, so the context lists none of it.
        for held in Path(paths.capath).glob("[0-9a-f]*.[0-9]"):
            context.load_verify_locations(held)
    return context.get_ca_certs(binary_form=True)


def _left_open(lent: Any, autocommitted: bool) -> bool:  # noqa: ANN401 -- a mysqlexec.Lent
    """Whether a procedure left the connection in a transaction, or with its autocommit turned off,
    which holds the next statement in one all the same. The server is asked: an error tells no
    status."""
    with _translated():
        lent.ping()
    return lent.in_transaction or (autocommitted and not lent.autocommit)


class MyRows(Sequence[tuple]):  # REQ-2415
    """A batch of a MySQL read held as the Rust driver holds it: ``my_result``, the server's
    bytes, never turned into Python rows unless its rows are read. An encoder reads ``my_result``
    itself (``json.MyBatches``). Iterated, it gives the rows PyMySQL's driver would, once."""

    __slots__ = ("my_result", "_rows")

    def __init__(self, my_result: Any) -> None:  # noqa: ANN401 — a mysqlexec.RawResult
        self.my_result = my_result
        self._rows: list[tuple] | None = None

    def __len__(self) -> int:
        return len(self.my_result)

    def rows(self) -> list[tuple]:
        rows = self._rows
        if rows is None:
            rows = self._rows = self.my_result.rows()
        return rows

    def __getitem__(self, index: Any) -> Any:  # noqa: ANN401 — a row, or a slice of rows
        return self.rows()[index]

    def __iter__(self) -> Iterator[tuple]:
        return iter(self.rows())


class MySQLRustDriver(DirectDriver):  # REQ-2415
    #: BlockingPool's bound on a wait for a pooled connection (the request's deadline permitting).
    _ACQUIRE_TIMEOUT = 10.0
    generated_keys = "last_insert_id"  # REQ-2167
    #: REQ-913: PyMySQL's ``%s`` by occurrence, written in by PyMySQL's escaping.
    bind_style = FORMAT
    runs_kept_reads = True  # REQ-2404

    def __init__(self, require_ssl: bool = False) -> None:
        self._pool: Any = None
        self._most = 0  # the pool's maxsize, set as it opens
        # SingleStore Cloud refuses a connection without TLS (singlestore_rust_driver); the other
        # types connect without it, as their PyMySQL driver does.
        self._require_ssl = require_ssl

    # Async only for the DirectDriver awaitable contract; connects synchronously in-thread.
    async def connect(
        self,
        host: str,
        port: int,
        database: str,
        user: str,
        password: str,
        min_pool: int = 1,
        max_pool: int = SOURCE_POOL_MAX,
    ) -> None:  # REQ-052
        with _translated():
            # min_pool connections open now, so an unreachable source fails at registration.
            self._pool = _mysqlexec().Pool(
                host,
                port,
                user,
                # PyMySQL sends a str password as latin-1.
                (password or "").encode("latin1"),
                database or None,
                trusted=trusted_authorities() if self._require_ssl else None,
                session=list(SESSION),
                least=max(min_pool, 1),
                most=max_pool,
                connect_timeout_s=CONNECT_TIMEOUT_S,
            )
        self._most = max_pool

    def _require_pool(self) -> Any:  # noqa: ANN401 — a mysqlexec.Pool
        if self._pool is None:
            raise RuntimeError("MySQLRustDriver is not connected")
        return self._pool

    @property
    def pool_name(self) -> str:
        """The name the source's pool is opened under (REQ-2404: what a kept read names it by)."""
        return str(self._require_pool().name)

    @property
    def pool_max(self) -> int:
        """The most connections the source's pool opens in this worker (REQ-2404: the threads
        that run its kept reads' statements)."""
        self._require_pool()
        return self._most

    def no_connection(self, wait_s: float) -> PoolTimeout:
        """What the source's pool tells a borrower that waited ``wait_s`` for a connection none
        returned (REQ-2404: a kept read that waited as long to be run), as BlockingPool does."""
        return sync_pool.no_connection(self._require_pool().name, wait_s, self._most)

    def _lend(self) -> Any:  # noqa: ANN401 — a mysqlexec.Lent
        """A connection, waited for as BlockingPool's borrower waits (``sync_pool.waits``): a
        borrower told none was returned is told the wait it was owed, as BlockingPool's is, and
        one whose request's deadline ended its wait is told of the timeout."""
        wait = sync_pool.waits(self._ACQUIRE_TIMEOUT)
        try:
            with _translated():
                return self._require_pool().lend(max(wait.s, 0.0))
        except PoolTimeout:
            told = wait.ended(self.no_connection(wait.named_s))
        raise told

    @contextlib.contextmanager
    def _borrow(self, ending: Ending | None = None) -> Iterator[Any]:
        """A connection for one statement. Taking it and giving it back are each a section the
        request's deadline does not interrupt (REQ-1905), as BlockingPool.connection's; one whose
        statement the deadline's raise cut short, or a cancel was sent for, is closed
        (``request_deadline.spoiled``), and so is one a procedure's ``ending`` did not settle. Any
        other goes back, and the pool keeps it only when it can serve the next statement."""
        shield = request_deadline.shielded()
        lent = None
        failure: BaseException | None = None
        try:
            with shield.lock:
                shield.settle()
                lent = self._lend()
            yield lent
        except BaseException as exc:
            failure = exc
            raise
        finally:
            with shield.lock:
                shield.settle()
                if lent is None:
                    pass  # nothing was taken
                elif request_deadline.spoiled(failure) or (ending and not ending.settled):
                    lent.discard()
                else:
                    lent.give_back()

    def _run(self, lent: Any, sql: bytes) -> Any:  # noqa: ANN401 — a RawResult or a Done
        with _translated(), request_deadline.cancel_on_deadline(lent.kill):
            return lent.query(sql)

    @staticmethod
    def _result(answer: Any) -> QueryResult:  # noqa: ANN401 — a RawResult or a Done
        done = _mysqlexec().Done
        if isinstance(answer, done):
            # A statement with no result set (a data write) reports how many rows it changed: the
            # count pgwire's command tag answers.
            return QueryResult(rows=[], column_names=[], rowcount=answer.affected)
        return QueryResult(rows=answer.rows(), column_names=answer.columns)

    # Async only for the DirectDriver awaitable contract; executes synchronously in-thread.
    async def execute(self, statement: BoundStatement) -> QueryResult:
        with self._borrow() as lent:
            answer = self._run(lent, statement_text(statement, lent.no_backslash_escapes))
        return self._result(answer)

    # Async only for the DirectDriver awaitable contract; executes synchronously in-thread.
    async def call_procedure(self, call: ProcedureCall) -> QueryResult:  # REQ-205
        """The call and the read of its OUT variables, on the one connection that holds them. The
        procedure's later result sets are read and dropped by the connection. One the procedure
        left in a transaction is closed, which rolls it back."""
        ending = Ending(call)
        with self._borrow(ending) as lent:
            autocommitted = lent.autocommit

            def run(statement: BoundStatement) -> Any:  # noqa: ANN401 — a RawResult or a Done
                return self._run(lent, statement_text(statement, lent.no_backslash_escapes))

            with ending.checked(lambda: _left_open(lent, autocommitted)):
                for statement in call.first(self.bind_style):
                    run(statement)
                answer = run(call.statement(self.bind_style))
                if isinstance(answer, _mysqlexec().Done):
                    last = call.last(self.bind_style)
                    if last is None:
                        return QueryResult(rows=[], column_names=[])
                    answer = run(last)
        return self._result(answer)

    # Async only for the DirectDriver awaitable contract; executes synchronously in-thread.
    async def load(self, load: RowLoad) -> None:  # REQ-586
        """The rows in INSERTs of many, in one transaction, as the PyMySQL driver's load. A table
        whose engine has no transactions keeps what was written: MySQL says so as it rolls back,
        and so does the error.

        MySQL takes a bad value met after a statement's first row with a warning, where it refuses
        the same value in a statement of one row: in a table with no transactions, unless
        STRICT_ALL_TABLES is set, which the load's session adds; and, in a session with no strict
        mode, a NULL for a NOT NULL column in any table, which only a statement per row refuses."""
        with self._borrow() as lent:
            ((mode,),) = self._run(lent, b"SELECT @@SESSION.sql_mode").rows()
            strict = bool(_STRICT_MODES & set(mode.split(",")))
            if strict:
                self._set_mode(lent, f"{mode},STRICT_ALL_TABLES")
            limits = self.load_limits if strict else BatchLimits(rows=1)
            try:
                with request_deadline.cancel_on_deadline(lent.kill):
                    self._load_whole(lent, load, limits)
            except _mysqlexec().MySQLError as exc:
                failure = _raised(exc)
                # Only a statement the server refused leaves the connection fit to roll back; one
                # that is gone, or was cut mid-statement, is closed by the pool, and the server
                # rolls back.
                if exc.args[0] != "server" or request_deadline.interrupted(exc):
                    raise failure from None
                self._run(lent, b"ROLLBACK")
                warnings = self._run(lent, b"SHOW WARNINGS").rows()
                self._set_mode(lent, mode)
                if any(int(code) == _NOT_ROLLED_BACK for _, code, _ in warnings):
                    raise RowsMayRemain(load, failure) from failure
                raise failure from None
            self._set_mode(lent, mode)

    @staticmethod
    def _load_whole(lent: Any, load: RowLoad, limits: BatchLimits) -> None:  # noqa: ANN401 — a mysqlexec.Lent
        """The load's statements in one transaction; a failure is the Rust driver's MySQLError."""
        lent.query(b"START TRANSACTION")
        for statement in load.statements(limits):
            lent.query(statement_text(statement, lent.no_backslash_escapes))
        lent.query(b"COMMIT")

    def _set_mode(self, lent: Any, mode: str) -> None:  # noqa: ANN401 — a mysqlexec.Lent
        setting = BoundStatement("SET SESSION sql_mode = %s", (mode,), FORMAT)
        self._run(lent, statement_text(setting, lent.no_backslash_escapes))

    async def generated_columns(
        self, schema: str | None, table: str
    ) -> tuple[GeneratedColumn, ...]:  # REQ-2167
        found = await self.execute(BoundStatement(_GENERATED_COLUMNS, (schema, table), FORMAT))
        return tuple(GeneratedColumn(name, int(position)) for name, position in found.rows)

    # Async only for the DirectDriver awaitable contract; executes synchronously in-thread.
    async def execute_reporting_generated(
        self, statement: BoundStatement
    ) -> QueryResult:  # REQ-2167
        """The write, and LAST_INSERT_ID() as its own connection reports it. That value outlives
        the statement on a pooled connection, so it is set to 0 first -- a value no AUTO_INCREMENT
        column generates -- and a write that generated none leaves it there. For a statement
        that inserts several rows it is the first row's value, as MySQL's own LAST_INSERT_ID()."""
        with self._borrow() as lent:
            self._run(lent, b"SELECT LAST_INSERT_ID(0)")
            result = self._result(
                self._run(lent, statement_text(statement, lent.no_backslash_escapes))
            )
            (generated,) = self._run(lent, b"SELECT LAST_INSERT_ID()").rows()[0]
        result.generated_key = int(generated) or None
        return result

    @property
    def supports_streaming(self) -> bool:  # REQ-1190
        return True

    # Async only for the DirectDriver awaitable contract; opens synchronously in-thread.
    async def open_stream(self, statement: BoundStatement) -> MyStream:  # REQ-1190
        return MyStream(self, statement)

    # Async only for the DirectDriver awaitable contract; closes synchronously in-thread.
    async def close(self) -> None:
        pool, self._pool = self._pool, None
        if pool is not None:
            pool.close()

    @property
    def is_connected(self) -> bool:
        return self._pool is not None


class MyStream(DirectResultStream):  # REQ-1190, REQ-2415
    """One statement's result, read as it arrives on a lent connection: the server's rows wait in
    its socket until a fetch asks for them, so the stream holds one batch, not the result. Read to
    its end, the connection goes back as the last row arrives; closed before that (or cut by the
    deadline, or failed), the statement is killed and the connection closed.

    ``fetch`` gives Python rows, as every driver's stream does; ``fetch_raw`` gives the server's
    bytes (:class:`MyRows`), for a consumer that reads them itself."""

    def __init__(self, driver: MySQLRustDriver, statement: BoundStatement) -> None:
        self.column_names = []
        self.column_types = None
        self._lent: Any = None
        shield = request_deadline.shielded()
        with shield.lock:
            shield.settle()
            self._lent = driver._lend()
        try:
            lent = self._lent
            sql = statement_text(statement, lent.no_backslash_escapes)
            with _translated(), request_deadline.cancel_on_deadline(lent.kill):
                head = lent.start(sql)
            if isinstance(head, list):
                self.column_names = head
            self._settle()
        except BaseException as exc:
            self._release(completed=False, spoiled=request_deadline.spoiled(exc))
            raise

    def _settle(self) -> None:
        """Give the connection back once its result has ended."""
        if self._lent is not None and not self._lent.in_rows:
            self._release(completed=True)

    def _release(self, *, completed: bool, spoiled: bool = False) -> None:
        """Give the connection back (a completed read) or kill its statement and close it (any
        other). One a cancel was sent for (``spoiled``) is closed even when its result has ended:
        the cancel could stop the next borrower's statement. Inside the shield: the request's
        deadline does not interrupt it (REQ-1905)."""
        shield = request_deadline.shielded()
        with shield.lock:
            shield.settle()
            lent, self._lent = self._lent, None
            if lent is None:
                return
            if spoiled:
                lent.discard()
                return
            if completed or not lent.in_rows:
                # Its result has ended: the pool keeps it when it can serve the next statement.
                lent.give_back()
                return
            try:
                with _translated():
                    lent.kill()
            except Exception as exc:  # allow-ble: the connection is closed whatever the cancel did; a failed cancel is logged with its cause
                log.warning("cancelling an abandoned DIRECT stream failed: %s", exc)
            finally:
                lent.discard()

    def _next(self, size: int) -> Any:  # noqa: ANN401 — a mysqlexec.RawResult, or None
        lent = self._lent
        if lent is None:
            return None
        try:
            with _translated(), request_deadline.cancel_on_deadline(lent.kill):
                batch = lent.next_rows(size)
        except BaseException as exc:
            self._release(completed=False, spoiled=request_deadline.spoiled(exc))
            raise
        self._settle()
        return batch

    # Async only for the DirectResultStream awaitable contract; fetches synchronously in-thread.
    async def fetch(self, size: int) -> list[tuple]:
        batch = self._next(size)
        return batch.rows() if batch is not None else []

    # Async only as fetch is; fetches synchronously in-thread.
    async def fetch_raw(self, size: int) -> MyRows | list[tuple]:  # REQ-2415
        """The next batch as the server sent it; empty when exhausted."""
        batch = self._next(size)
        return MyRows(batch) if batch is not None and len(batch) else []

    # Async only for the DirectResultStream awaitable contract; closes synchronously in-thread.
    async def close(self) -> None:
        self._release(completed=False)

    def __del__(self) -> None:
        # A stream dropped without close() still frees its place in the pool.
        if self._lent is not None:
            self._release(completed=False)


def singlestore_rust_driver() -> MySQLRustDriver:  # REQ-2251: the singlestore descriptor's driver
    """SingleStore's driver: MySQL wire-compatible, and SingleStore Cloud rejects a connection
    without TLS outright."""
    return MySQLRustDriver(require_ssl=True)
