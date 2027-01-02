# Copyright (c) 2026 Kenneth Stott
# Canary: 7b73f4d0-6a4a-481e-aa89-9e177a9c8afa
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""PostgreSQL direct driver over one shared, thread-safe psycopg 3 pool per source.

Supports direct PG connections and PgBouncer (transaction pool mode).

Execution (REQ-2404): psycopg opens, configures, ages and closes the connections and reads each
result into Python values; every statement runs through the compiled execute
(``provisa._encoders.pgexec``, rust/ops/pgexec) on the connection's own libpq handle, sent and
waited for with the GIL released. ``docs/arch/compiled-operations.md`` section 5 gives its rules.

Prepared statements: a pooled connection prepares a statement server-side on its first execution and
reuses the plan for every later execution of the same SQL, up to ``_PREPARED_MAX`` statements per
connection (LRU; evicted ones are closed). A PgBouncer'd source never prepares: a session-level
prepared statement does not survive PgBouncer's per-transaction server binding. It is not streamed
either: a stream would hold a server connection for as long as its consumer takes.

Connections run in autocommit: a read is one round trip (no BEGIN/COMMIT around it), as it was on
asyncpg. A stream is one statement too, its rows taken as they arrive.

REQ-1882 (amended 2026-09-29): every request runs on its own thread, so the pool is a shared
resource used by many request threads; a borrower waits (bounded by the request's remaining budget)
when all connections are out, and every blocking statement is cancelled through its ``Stop`` when
the request's deadline fires.
"""

# Requirements: REQ-052, REQ-053, REQ-068, REQ-550, REQ-586, REQ-1882, REQ-2404

from __future__ import annotations

import functools
import logging
import os
import re
import struct
import threading
import time
import weakref
from collections.abc import Callable, Generator, Iterator, Mapping, Sequence
from contextlib import AbstractContextManager, contextmanager
from decimal import Decimal
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, ClassVar, cast

import psycopg
from psycopg import sql as pg_sql
from psycopg._queries import PostgresQuery
from psycopg.abc import AdaptContext, QueryNoTemplate
from psycopg.adapt import AdaptersMap, Buffer, Loader, Transformer
from psycopg.pq import Escaping, ExecStatus, Format, TransactionStatus
from psycopg.types.datetime import (
    DateLoader,
    IntervalLoader,
    TimeLoader,
    TimestampLoader,
    TimestamptzLoader,
    TimetzLoader,
)
from psycopg.types.string import TextLoader
from psycopg_pool import ConnectionPool, PoolTimeout

from provisa.core.sync_pool import SOURCE_POOL_MAX
from provisa.transpiler.bind_style import PYFORMAT, BoundStatement
from provisa.core import request_deadline, sync_pool
from provisa.core.ir_types import (
    calendar_text,
    infinite_date,
    infinite_timestamp,
    interval_value,
)
from provisa.core.pg_money import cash_in
from provisa.core.pg_session import UNDO
from provisa.core.session_time_zone import current_zone, told_as
from provisa.executor.drivers.base import DirectDriver, DirectResultStream
from provisa.executor.drivers.row_load import RowLoad
from provisa.executor.result import QueryResult

if TYPE_CHECKING:
    from psycopg.abc import Transformer as RowReader
    from psycopg.pq.abc import PGresult

    from provisa._encoders import pgexec
    from provisa.pgwire.pg_passthrough import BorrowedPgConnection
    from provisa.transpiler.procedure_call import ProcedureCall

log = logging.getLogger(__name__)

# The most statements a connection keeps prepared.
_PREPARED_MAX = 100


def _exec_args(statement: BoundStatement) -> tuple[str, dict[str, Any] | None]:
    """The statement's text and psycopg's named values (None: run unformatted). psycopg sends
    each ``%(pN)s`` to the server as a ``$N`` bound parameter, never interpolated."""
    text, *values = statement.args(PYFORMAT)
    if not values:
        return text, None
    (named,) = values
    assert isinstance(named, dict)  # PYFORMAT binds by name (BoundStatement.parameters)
    return text, {name: _of_one_number(value) for name, value in named.items()}


def _of_one_number(value: object) -> object:  # object-ok: any bound value
    """``value``, a list of whole numbers and fractions (JSON's ``[1, 2.5]``) with each as the
    numeric it is written as: psycopg sends a list of one type, and a double holds no whole number
    past 2**53."""
    if not isinstance(value, (list, tuple)) or not {int, float} <= {type(v) for v in value}:
        return value
    return [Decimal(repr(v)) if type(v) in (int, float) else v for v in value]


class _PgIntervalLoader(IntervalLoader):
    """An interval as the IR interval it is (ir_types.interval_value): psycopg's own loader folds
    its months into days, 30 to a month, so ``1 year 2 mons`` would read as 420 days. Text in the
    ``postgres`` IntervalStyle, as psycopg's loader reads it (it refuses any other)."""

    @staticmethod
    def _load_postgres(self: IntervalLoader, data: Buffer) -> Any:  # noqa: ANN401 — timedelta | relativedelta
        if not (m := IntervalLoader._re_interval.match(data)):
            raise psycopg.DataError(
                f"can't parse interval {bytes(data).decode('utf8', 'replace')!r}"
            )
        years, months, days, sign, hours, minutes, seconds = m.groups()
        micros = 0
        if hours:
            whole, _, frac = seconds.partition(b".")
            micros = ((int(hours) * 60 + int(minutes)) * 60 + int(whole)) * 1_000_000 + int(
                frac.ljust(6, b"0")[:6]
            )
            if sign == b"-":
                micros = -micros
        return interval_value(12 * int(years or 0) + int(months or 0), int(days or 0), micros)


class _PgIntervalBinaryLoader(Loader):
    """An interval's binary form (microseconds, days, months) as the IR interval it is."""

    format = Format.BINARY

    def load(self, data: Buffer) -> Any:  # noqa: ANN401 — timedelta | relativedelta
        micros, days, months = struct.unpack("!qii", data)
        return interval_value(months, days, micros)


class _PgMoneyLoader(Loader):
    """money's text, as PostgreSQL writes it under lc_monetary (provisa.core.pg_money), as its
    numeric value: every JSON surface writes money as its number (REQ-2171, amended 2026-11-29),
    as the DuckDB landing read already holds it. psycopg has no money loader and reads the text."""

    def load(self, data: Buffer) -> Decimal:
        return Decimal(cash_in(bytes(data).decode())).scaleb(-2)


class _PgMoneyBinaryLoader(Loader):
    """money's binary form, an int8 count of cents, as its numeric value."""

    format = Format.BINARY

    def load(self, data: Buffer) -> Decimal:
        return Decimal(struct.unpack("!q", data)[0]).scaleb(-2)


#: PostgreSQL's two infinite dates and timestamps, by their text, as the sign ir_types gives them.
_INFINITY_SIGN = {b"infinity": 1, b"-infinity": -1}


def _past_python_calendar(text: bytes) -> bool:
    """A date or timestamp's ISO text that Python's date and datetime cannot hold: a BC one, or one
    past year 9999 (its date part longer than YYYY-MM-DD). psycopg's own test, which it applies
    only to name the error it raises for such a value."""
    return text.endswith(b" BC") or len(text.split(b" ", 1)[0]) > 10


class _PgDateLoader(Loader):
    """A date as the IR date it is: ``infinity`` and ``-infinity`` the IR infinities
    (ir_types.infinite_date); a date Python's calendar cannot hold (BC, past year 9999) the text
    PostgreSQL writes of it (ir_types.calendar_text, which pgwire sends as it is and the JSON
    surfaces write as PostgreSQL's JSON does); any other as psycopg reads it. psycopg refuses the
    first two kinds, which failed the whole read."""

    def __init__(self, oid: int, context: AdaptContext | None = None):
        super().__init__(oid, context)
        self._plain = DateLoader(oid, context)

    def load(self, data: Buffer) -> Any:  # noqa: ANN401 — date | str
        text = bytes(data)
        if sign := _INFINITY_SIGN.get(text):
            return infinite_date(sign)
        if _past_python_calendar(text):
            return calendar_text(text.decode())
        return self._plain.load(data)


class _PgTimestampLoader(Loader):
    """A timestamp as :class:`_PgDateLoader` reads a date (ir_types.infinite_timestamp)."""

    _aware = False

    def __init__(self, oid: int, context: AdaptContext | None = None):
        super().__init__(oid, context)
        plain = TimestamptzLoader if self._aware else TimestampLoader
        self._plain: Loader = plain(oid, context)

    def load(self, data: Buffer) -> Any:  # noqa: ANN401 — datetime | str
        text = bytes(data)
        if sign := _INFINITY_SIGN.get(text):
            return infinite_timestamp(sign, aware=self._aware)
        if _past_python_calendar(text):
            return calendar_text(text.decode())
        return self._plain.load(data)


class _PgTimestamptzLoader(_PgTimestampLoader):
    """A timestamptz as :class:`_PgTimestampLoader` reads a timestamp; the text of one Python
    cannot hold is in the session's zone, as PostgreSQL writes it."""

    _aware = True


class _PgTimeLoader(Loader):
    """A time of day as psycopg reads it, but ``24:00:00`` (PostgreSQL's end of the day, which
    Python's time cannot hold and psycopg refuses) as its text, as the DuckDB read holds it
    (duckdb_arrow._time)."""

    _with_offset = False

    def __init__(self, oid: int, context: AdaptContext | None = None):
        super().__init__(oid, context)
        plain = TimetzLoader if self._with_offset else TimeLoader
        self._plain: Loader = plain(oid, context)

    def load(self, data: Buffer) -> Any:  # noqa: ANN401 — time | str
        text = bytes(data)
        if text.startswith(b"24:"):
            return text.decode()
        return self._plain.load(data)


class _PgTimetzLoader(_PgTimeLoader):
    """A timetz as :class:`_PgTimeLoader` reads a time: ``24:00:00`` with its offset as its text
    (duckdb_arrow._timetz)."""

    _with_offset = True


class _PgByteaElementLoader(Loader):
    """A bytea array element's text, in either bytea_output, as its bytes. libpq unescapes the
    ``escape`` form up to a NUL; psycopg's array parser hands an element over as a slice of the
    array's text, which has none, so the element is copied out first."""

    def load(self, data: Buffer) -> bytes:
        return Escaping().unescape_bytea(bytes(data))


class _ByteaElements:
    """The context a bytea array's elements are read in: psycopg's adapters with
    :class:`_PgByteaElementLoader` for bytea."""

    connection = None
    adapters = AdaptersMap(psycopg.adapters)
    adapters.register_loader("bytea", _PgByteaElementLoader)


_BYTEA_OID = 17
_BYTEA_ARRAY_OID = 1001
_PLAIN_BYTEA_ARRAY_LOADER = psycopg.adapters.get_loader(_BYTEA_ARRAY_OID, Format.TEXT)


class _PgByteaArrayLoader(Loader):
    """A bytea array as psycopg parses it, each element read as its own bytes. With psycopg's own
    bytea loader an element written without a backslash (only ``escape`` output has one, the empty
    element included) is read on to the end of the array's text (psycopg/psycopg#1555)."""

    base_oid = _BYTEA_OID  # an array of bytea, to the libpq reader (_column_kind)

    def __init__(self, oid: int, context: AdaptContext | None = None):
        super().__init__(oid, context)
        assert _PLAIN_BYTEA_ARRAY_LOADER is not None  # psycopg registers every built-in array
        self._plain = _PLAIN_BYTEA_ARRAY_LOADER(oid, _ByteaElements())

    def load(self, data: Buffer) -> list[Any]:
        return self._plain.load(data)


#: The date and time types, each read so that every value PostgreSQL holds is read (REQ-2171).
_TEMPORAL_LOADERS: tuple[tuple[str, type[Loader]], ...] = (
    ("date", _PgDateLoader),
    ("timestamp", _PgTimestampLoader),
    ("timestamptz", _PgTimestamptzLoader),
    ("time", _PgTimeLoader),
    ("timetz", _PgTimetzLoader),
)


#: The built-in range and multirange types: read as the text PostgreSQL writes of them, the form a
#: range is held in everywhere (provisa.core.pg_range; REQ-2171). psycopg's Range is no such text:
#: its str() of an unbounded int4range is '(None, 4)', where PostgreSQL writes '(,4)'.
_RANGE_TYPES = tuple(
    name
    for element in ("int4", "int8", "num", "date", "ts", "tstz")
    for name in (f"{element}range", f"{element}multirange")
)


def _register_loaders(adapters: AdaptersMap) -> None:
    """Match the value types the asyncpg driver returned: json/jsonb as text (uuid as UUID, inet as
    ipaddress objects, bytea as bytes and numeric as Decimal are psycopg's own defaults), read a
    range as its PostgreSQL text, an interval with its months, money as its numeric value, a bytea
    array's elements each as its own bytes and every date and time PostgreSQL holds
    (_TEMPORAL_LOADERS)."""
    adapters.register_loader("json", TextLoader)
    adapters.register_loader("jsonb", TextLoader)
    for name in _RANGE_TYPES:
        adapters.register_loader(name, TextLoader)
    adapters.register_loader("interval", _PgIntervalLoader)
    adapters.register_loader("interval", _PgIntervalBinaryLoader)
    adapters.register_loader("money", _PgMoneyLoader)
    adapters.register_loader("money", _PgMoneyBinaryLoader)
    adapters.register_loader(_BYTEA_ARRAY_OID, _PgByteaArrayLoader)
    for name, loader in _TEMPORAL_LOADERS:
        adapters.register_loader(name, loader)


def _configure(conn: psycopg.Connection[Any]) -> None:
    """The driver's loaders (_register_loaders)."""
    _register_loaders(conn.adapters)


#: The loaders a pooled connection reads with (_configure). The libpq reader mirrors these: a
#: column is read from libpq's buffer only when the connection's loader for it is the one here.
_LOADERS = AdaptersMap(psycopg.adapters)
_register_loaders(_LOADERS)


def _q(sql: str) -> QueryNoTemplate:
    """psycopg types its query parameter as a LiteralString to catch string-built SQL; this SQL is
    the governed pipeline's output with its values bound as parameters, not interpolated."""
    return cast(QueryNoTemplate, sql)


def quoted_select(schema: str, table: str, names: list[str]) -> pg_sql.Composed:
    """A read of ``names`` from ``schema.table``, every identifier quoted."""
    return pg_sql.SQL("SELECT {} FROM {}.{}").format(
        pg_sql.SQL(", ").join(pg_sql.Identifier(name) for name in names),
        pg_sql.Identifier(schema),
        pg_sql.Identifier(table),
    )


def stream_rows(
    settings: dict[str, Any], query: pg_sql.Composed, batch_rows: int
) -> Iterator[list[dict[str, Any]]]:
    """The rows ``query`` reads from the Postgres-wire endpoint ``settings`` name, over a
    connection of its own (outside the source pools; the endpoint need not be a PostgreSQL
    server), ``batch_rows`` at a time as dicts keyed by column name; the connection is closed
    however the iteration ends. The connection reads each value as the pooled ones do
    (``_configure``): every date and time PostgreSQL holds, an interval with its months."""
    with psycopg.connect(**settings) as conn:
        _configure(conn)
        cursor = conn.cursor()
        names: list[str] = []
        batch: list[dict[str, Any]] = []
        for row in cursor.stream(query, size=batch_rows):
            if not names:
                names = [d.name for d in cursor.description or []]
            batch.append(dict(zip(names, row)))
            if len(batch) >= batch_rows:
                yield batch
                batch = []
        if batch:
            yield batch


# A trailing ``LIMIT n [OFFSET m]`` — the last clause of the outermost query, so it bounds the whole
# result (a subquery's LIMIT is followed by its closing parenthesis, never by the end of the text).
_TRAILING_LIMIT = re.compile(
    r"\bLIMIT\s+(?:%\(p(\d+)\)s|(\d+))(?:\s+OFFSET\s+(?:%\(p\d+\)s|\d+))?\s*;?\s*\Z",
    re.IGNORECASE,
)


#: The shape of each column whose cells are a nested list's rows, by the column's place (REQ-2404):
#: ``provisa._encoders.json.RowsShape``, which writes their JSON.
Shapes = Mapping[int, Any]
_SHAPES = "row_shapes"


def _shapes_of(statement: BoundStatement) -> Shapes:
    """The columns of ``statement`` that answer rows (``transpiler.nested_reads.row_shapes``), each
    as the encoder takes its shape: made once for a kept statement."""
    from provisa.transpiler.kept_on_tree import kept_on
    from provisa.transpiler.nested_reads import row_shapes

    tree = statement.lowered
    said = row_shapes(tree)
    if tree is None or not said:
        return {}
    kept = kept_on(tree)
    if _SHAPES not in kept:
        from provisa._encoders.json import RowsShape  # pyright: ignore[reportMissingModuleSource]

        kept[_SHAPES] = {i: RowsShape(shape) for i, shape in said.items()}
    return kept[_SHAPES]


def _with_json(rows: list[tuple], shapes: Shapes) -> list[tuple]:
    """``rows`` with each cell of a column of ``shapes``, a nested list's rows, as its JSON."""
    if not shapes:
        return rows
    return [
        tuple(
            shapes[i].json(cell) if i in shapes and cell is not None else cell
            for i, cell in enumerate(row)
        )
        for row in rows
    ]


class _Held:
    """A connection of psycopg's pool while this driver lends it: the lender it goes back to,
    psycopg's object, the compiled session that runs statements on it (REQ-2404), and what the raw
    passthrough has prepared on it (REQ-1863)."""

    __slots__ = ("lender", "conn", "session", "statements")

    def __init__(
        self,
        lender: pgexec.Lender[_Held],
        conn: psycopg.Connection[Any],
        session: pgexec.Session,
        statements: dict[str, Any],
    ) -> None:
        self.lender = lender
        self.conn = conn
        self.session = session
        self.statements = statements

    def run(self, sql: str | pg_sql.Composed, args: dict[str, Any] | None = None) -> PGresult:
        """``sql`` run to its end, cancelled at the request's deadline (REQ-1905). ``args`` are
        its values by psycopg's names. A refusal is psycopg's own exception."""
        stop = _pgexec().Stop()
        with request_deadline.cancel_on_deadline(stop.cancel):
            return self._run(stop, sql, args)

    def run_to_end(self, sql: str | pg_sql.Composed) -> PGresult:
        """``sql`` run whatever the request's deadline: what ends a transaction, so the
        connection can go back."""
        return self._run(_pgexec().Stop(), sql, None)

    def _run(
        self, stop: pgexec.Stop, sql: str | pg_sql.Composed, args: dict[str, Any] | None
    ) -> PGresult:
        return self.session.run(self.conn.pgconn, stop, *self._dumped(sql, args))

    def read(
        self, stop: pgexec.Stop, sql: str, args: dict[str, Any] | None, rows: int
    ) -> pgexec.Reading:
        """``sql`` begun, its rows to be taken as they arrive, at most ``rows`` at a time."""
        return self.session.read(self.conn.pgconn, stop, *self._dumped(sql, args), rows)

    def _dumped(
        self, sql: str | pg_sql.Composed, args: dict[str, Any] | None
    ) -> tuple[bytes, Sequence[Buffer | None] | None, Sequence[int], Sequence[int] | None]:
        """psycopg's own reading of ``sql``'s placeholders and of each value's type."""
        query = PostgresQuery(Transformer.from_context(self.conn))
        query.convert(sql if isinstance(sql, pg_sql.Composed) else _q(sql), args)
        return query.query, query.params, query.types, query.formats

    def copy_in(self, copy: pg_sql.Composed, rows: Sequence[Sequence[object]]) -> None:
        """``rows`` sent through ``copy``, a COPY ... FROM STDIN, cancelled at the request's
        deadline. psycopg writes each value as COPY's text form has it."""
        with self.conn.cursor() as cur, request_deadline.cancel_on_deadline(self.conn.cancel):
            with cur.copy(copy) as sent:
                for row in rows:
                    sent.write_row(row)

    def tell_zone(self, sql: str) -> None:
        """Set the session zone (REQ-2171) ``sql`` is to run in, when there is one, for the open
        transaction alone (``set_config(..., true)`` is SET LOCAL: the connection goes back on its
        own zone)."""
        zone = told_as(sql, lambda z: z.posix, "PostgreSQL")
        if zone is not None:
            self.run("SELECT set_config('TimeZone', %(zone)s, true)", {"zone": zone})

    @contextmanager
    def in_session_zone(self, sql: str) -> Generator[None]:
        """``sql``'s own transaction when a session zone is to be told, so the connection goes back
        on its own zone; autocommit when there is none. The result is read inside it: psycopg and
        the libpq reader read a timestamptz in the zone the connection is on."""
        if current_zone.get() is None:
            yield
            return
        with self.transaction():
            self.tell_zone(sql)
            yield

    def status(self) -> int:
        """The connection's transaction status; UNKNOWN once it is lost or closed."""
        return self.conn.pgconn.transaction_status

    def columns(self, res: PGresult) -> tuple[list[str], list[int]]:
        """The result's column names and type oids; none for a statement that gave no rows."""
        encoding = self.conn.info.encoding
        count = range(res.nfields)
        return [(res.fname(i) or b"").decode(encoding) for i in count], [
            res.ftype(i) for i in count
        ]

    def rows_read(self, res: PGresult, shapes: Shapes) -> list[tuple]:
        """:meth:`rows`, a column of ``shapes`` as its JSON."""
        return _with_json(self.rows(res), shapes)

    def loader(self, res: PGresult) -> RowReader:
        """What reads the result's rows, with the loaders and the settings the connection has."""
        loader = Transformer.from_context(self.conn)
        loader.set_pgresult(res)
        return loader

    def rows(self, res: PGresult) -> list[tuple]:
        """The result's rows. In chunks: converting a large result is a single C call the request's
        deadline cannot end until it returns (REQ-1905, measured at 0.9-3.5 s for 6M rows). Between
        chunks it can."""
        loader, count = self.loader(res), res.ntuples
        rows: list[tuple] = []
        for start in range(0, count, _FETCH_CHUNK_ROWS):
            rows.extend(loader.load_rows(start, min(start + _FETCH_CHUNK_ROWS, count), tuple))
            request_deadline.check()
        return rows

    @contextmanager
    def transaction(self) -> Generator[None]:
        """The enclosed statements in one transaction: all commit or, on any failure, none does."""
        self.run("BEGIN")
        try:
            yield
        except BaseException as exc:
            # A connection cut off mid-statement is closed, which rolls back (_release).
            if not self.session.discarded and not request_deadline.interrupted(exc):
                self._roll_back()
            raise
        self.run_to_end("COMMIT")

    def _roll_back(self) -> None:
        if self.status() not in (TransactionStatus.INTRANS, TransactionStatus.INERROR):
            return  # the connection is lost: there is nothing to roll back on it
        try:
            self.run_to_end("ROLLBACK")
        except psycopg.Error:
            # The failure that called for the rollback is the one the caller is told; the pool
            # closes a connection that is still in a transaction it cannot end.
            log.warning("rolling back a transaction on %r failed", self.conn, exc_info=True)


@functools.cache
def _pgexec() -> Any:  # noqa: ANN401 -- the compiled module
    """The compiled execute (REQ-2404), with psycopg's libpq taken."""
    from provisa._encoders import pgexec  # pyright: ignore[reportMissingModuleSource]

    _prepare_raw_reader()
    return pgexec


# Rows converted per fetch of a materialized result, between two looks at the request's deadline.
_FETCH_CHUNK_ROWS = 50_000


def condition_name(sqlstate: str) -> str | None:
    """PostgreSQL's name for ``sqlstate`` (``InvalidTextRepresentation``), None for a code it does
    not define."""
    try:
        return psycopg.errors.lookup(sqlstate).__name__
    except KeyError:  # what lookup() answers a code PostgreSQL does not define with
        return None


def failed_statement(
    sqlstate: str | None, message: str, fields: list[tuple[int, bytes]]
) -> psycopg.Error:
    """The error psycopg raises for a statement that failed as the compiled adapter's did: the
    server's own, by its SQLSTATE and the fields it sent, or with none a lost connection.
    ``message`` is libpq's, which psycopg gives without its severity."""
    from psycopg.pq.misc import strip_severity

    from provisa.security.source_errors import told

    if sqlstate is None:
        step, failed, said = message.partition(" failed: ")
        error = psycopg.OperationalError(f"{step}{failed}{strip_severity(said)}")
    else:
        info: dict[int, bytes | None] = {
            ord("C"): sqlstate.encode(),
            **dict(fields),
        }  # the adapter gives it on its own
        kind = psycopg.errors._class_for_state(sqlstate)
        error = kind(strip_severity(message), info=info, encoding="utf-8")
    raised = told(error, of_a_role=True)  # REQ-2087: told as the driver's own error is
    assert isinstance(raised, psycopg.Error)  # an error is told as one of its own class
    return raised


def trailing_limit(text: str) -> int | str | None:
    """The row count the statement's own trailing LIMIT states: the number, or the name of the
    bound parameter holding it (``p3``); None when it states none."""
    match = _TRAILING_LIMIT.search(text)
    if match is None:
        return None
    return int(match.group(2)) if match.group(2) is not None else f"p{match.group(1)}"


def row_bound(statement: BoundStatement) -> int | None:
    """The most rows ``statement`` can return, when its own text says so: its trailing LIMIT — a
    literal, or a bound parameter whose value is here. None when the statement states no bound.
    (REQ-913: a read-only test of the written text, which only decides how it is fetched.)"""
    stated = trailing_limit(statement.text)
    if not isinstance(stated, str):
        return stated
    index = int(stated[1:]) - 1
    values = statement.values
    value = values[index] if 0 <= index < len(values) else None
    return value if isinstance(value, int) else None


@functools.cache
def _raw_oids() -> frozenset[int]:
    """The column types the encoders read from libpq's buffer (provisa._encoders.json.PgBatches)."""
    import provisa._encoders.json as encoders  # pyright: ignore[reportMissingModuleSource]

    return frozenset(encoders.PG_RAW_OIDS)


#: The kind of a column psycopg reads as its text (provisa._encoders.json.TEXT_KIND).
_TEXT_KIND = 25
#: The date and time types, read from PostgreSQL's ISO text (DateStyle ISO).
_ISO_TYPES = frozenset({1082, 1083, 1114, 1184, 1266})
#: interval, read from its text in the postgres IntervalStyle (psycopg reads no other).
_INTERVAL = 1186


@functools.cache
def _text_loaders() -> frozenset[Any]:
    """The loaders that give a value's text as it is: psycopg's for text, and the driver's own."""
    return frozenset({TextLoader, _LOADERS.get_loader(25, Format.TEXT)})


def _element_kind(adapters: AdaptersMap, oid: int) -> int | None:
    """A scalar column's kind for the libpq reader: its oid when the reader reads that type,
    _TEXT_KIND when psycopg reads it as its text (no loader, or a text loader), None when its
    loader is one the reader does not mirror."""
    loader = adapters.get_loader(oid, Format.TEXT)
    if loader is not _LOADERS.get_loader(oid, Format.TEXT):
        return None
    if oid in _raw_oids():
        return oid
    if loader is None or loader in _text_loaders():
        return _TEXT_KIND
    return None


def _column_kind(adapters: AdaptersMap, oid: int) -> int | None:
    """A column's kind for the libpq reader (pgraw.rs): an array's is its element's, negated."""
    loader = adapters.get_loader(oid, Format.TEXT)
    base = getattr(loader, "base_oid", None)
    if base is None:
        return _element_kind(adapters, oid)
    if loader is not _LOADERS.get_loader(oid, Format.TEXT):
        return None
    element = _element_kind(adapters, base)
    return None if element is None else -element


def _raw_kinds(conn: psycopg.Connection[Any], oids: list[int]) -> list[int] | None:
    """Each column's kind for the libpq reader, or None when one is not read there: a loader the
    reader does not mirror, or a session setting under which PostgreSQL writes a date, time or
    interval in a text other than the one it reads."""
    kinds = []
    for oid in oids:
        kind = _column_kind(conn.adapters, oid)
        if kind is None:
            return None
        kinds.append(kind)
    used = {abs(k) for k in kinds}
    if used & _ISO_TYPES and not (conn.info.parameter_status("DateStyle") or "").startswith("ISO"):
        return None
    if _INTERVAL in used and conn.info.parameter_status("IntervalStyle") != "postgres":
        return None
    return kinds


def _raw_readable(conn: psycopg.Connection[Any]) -> bool:
    """Whether the session writes every value in the text the libpq reader reads (_raw_kinds)."""
    info = conn.info
    return (
        info.encoding == "utf-8"
        and (info.parameter_status("DateStyle") or "").startswith("ISO")
        and info.parameter_status("IntervalStyle") == "postgres"
    )


def _psycopg_libpq() -> str:
    """The libpq file psycopg reads with: the one psycopg_binary bundles, in the package's own
    library directory (macOS ``psycopg_binary/.dylibs``; Linux and Windows wheels
    ``psycopg_binary.libs`` beside it). psycopg2, which other readers use, loads a libpq of its own,
    so the file is named, never searched for among the loaded ones."""
    import psycopg_binary

    if psycopg.pq.__impl__ != "binary":
        raise RuntimeError(
            f"psycopg runs its {psycopg.pq.__impl__!r} implementation; the PostgreSQL reader reads "
            "results of the libpq psycopg[binary] bundles (unset PSYCOPG_IMPL)"
        )
    package = os.path.dirname(os.path.realpath(psycopg_binary.__file__))
    found = [
        os.path.join(folder, name)
        for folder in (os.path.join(package, ".dylibs"), package + ".libs")
        if os.path.isdir(folder)
        for name in sorted(os.listdir(folder))
        if name.startswith("libpq")
    ]
    if len(found) != 1:
        raise RuntimeError(f"psycopg_binary bundles {len(found)} libpq files: {found}")
    return found[0]


@functools.cache
def _prepare_raw_reader() -> None:
    """Make the libpq reader ready before any query (REQ-2403): take psycopg's libpq and load the
    encoders' lookups, so the first read pays for neither. Once per process."""
    import provisa._encoders.json as encoders  # pyright: ignore[reportMissingModuleSource]

    encoders.prepare_pg(_psycopg_libpq())
    encoders.prepare()
    _raw_oids()


class PgRows(Sequence[tuple]):  # REQ-2194
    """A batch of a direct PostgreSQL read held as libpq holds it: psycopg's ``PGresult``, never
    turned into Python rows unless its rows are read. Only a consumer that reads it raw is handed
    one (``_PgDirectStream.fetch_raw``): an encoder reads ``pg_result`` itself
    (``json_encoders.result_batches``: the cells straight from libpq's buffer). Iterated, it gives
    the rows psycopg loads, with the loaders the connection had when the batch was fetched, once."""

    __slots__ = ("pg_result", "zone", "kinds", "_loaders", "_rows", "_shapes")

    def __init__(
        self,
        pg_result: Any,
        conn: psycopg.Connection[Any],
        zone: str | None,
        kinds: list[int],
        shapes: Shapes = MappingProxyType({}),
    ) -> None:
        self.pg_result = pg_result
        # Each column's kind for the reader (_raw_kinds), a nested list's its shape.
        self.kinds = [shapes.get(i, kind) for i, kind in enumerate(kinds)]
        self._shapes = shapes
        # The session's TimeZone, the zone psycopg reads a timestamptz in; None when psycopg reads
        # it in UTC (a zone zoneinfo does not know).
        self.zone = zone
        # Taken now, not when the rows are read: a loader reads its connection's settings (a
        # timestamptz's TimeZone), and by then the connection may be another request's.
        self._loaders = Transformer.from_context(conn)
        self._loaders.set_pgresult(pg_result)
        self._rows: list[tuple] | None = None

    def __len__(self) -> int:
        return self.pg_result.ntuples

    def rows(self) -> list[tuple]:
        if self._rows is None:
            rows = self._loaders.load_rows(0, self.pg_result.ntuples, tuple)
            self._rows = _with_json(rows, self._shapes)
        return self._rows

    def __getitem__(self, index: Any) -> Any:  # noqa: ANN401 — a row, or a slice of rows
        return self.rows()[index]

    def __iter__(self) -> Iterator[tuple]:
        return iter(self.rows())


def _raw_rows(  # REQ-2194
    conn: psycopg.Connection[Any], res: PGresult, shapes: Shapes = MappingProxyType({})
) -> PgRows | None:
    """``res`` as a :class:`PgRows`, when the encoders read every one of its columns from libpq's
    buffer: a text result in UTF-8 whose columns all have a kind (_raw_kinds). None for any other
    result, which is read as psycopg's rows."""
    _prepare_raw_reader()  # done when the source connected; a no-op here
    columns = range(res.nfields)
    if not columns or conn.info.encoding != "utf-8":
        return None
    if any(res.fformat(i) for i in columns):
        return None
    kinds = _raw_kinds(conn, [res.ftype(i) for i in columns])
    if kinds is None:
        return None
    return PgRows(res, conn, _zone_read_in(conn), kinds, shapes)


def _zone_read_in(conn: psycopg.Connection[Any]) -> str | None:
    """The zone psycopg reads a timestamptz in: the session's TimeZone when zoneinfo knows it, else
    UTC (psycopg._tz.get_tzinfo). None says UTC, which the reader converts each value to."""
    key = getattr(conn.info.timezone, "key", None)
    return key if key is not None and key == conn.info.parameter_status("TimeZone") else None


class _PgDirectStream(DirectResultStream):  # REQ-1190
    """A DIRECT read handed back in bounded batches, as one statement: no transaction, unless a
    session zone needs one, and no server-side cursor.

    A statement whose own trailing LIMIT fits one stream batch (``_STREAM_BATCH_ROWS``, the most
    any consumer pulls at once) is BOUNDED: its one result is read whole and its connection goes
    straight back to the pool.

    Any other is read as its rows arrive, ``_FIRST_BATCH_ROWS`` at a time (libpq's chunked rows):
    the connection's own buffer is all that is held of it, and a server whose rows nobody takes
    waits, so a large DIRECT scan never materializes (streaming-uniformity Defect 1). Its
    connection goes back with its last row; closed before that, the statement is cancelled.

    ``fetch`` gives Python rows, as every driver's stream does; ``fetch_raw`` is for a consumer
    that reads libpq's result itself (REQ-2194). Either face drains the one statement."""

    def __init__(self, driver: PostgreSQLDriver, statement: BoundStatement) -> None:
        self._driver = driver
        self._statement = statement
        self._shapes = _shapes_of(statement)
        self._held: _Held | None = None
        self._reading: pgexec.Reading | None = None
        self._stop: pgexec.Stop | None = None
        # Whether the statement is in a transaction of its own, which ends with it.
        self._zoned = False
        self._first: PgRows | list[tuple] | None = None
        # The rows of a batch past the size the last ``fetch`` asked for.
        self._over: list[tuple] = []
        # How a read ended that leaves the connection to be closed, not lent again
        # (``request_deadline.spoiled``): a cancel was sent for its statement.
        self._spoiled: BaseException | None = None
        self.column_names = []
        self.column_types = None

    def _open(self, batch: int) -> None:
        from provisa.federation.runtime_support import _STREAM_BATCH_ROWS

        bound = row_bound(self._statement)
        if bound is not None and bound <= _STREAM_BATCH_ROWS:
            self._open_bounded()
            return
        unnamed = self._open_reading(batch)
        if unnamed:
            # Its columns' types are read from the source's catalog, on a connection that is not
            # giving rows; then it is read from its start. Once a type: the driver keeps its name.
            self._end()
            with self._driver._borrow() as held:
                self._driver._type_names(held, unnamed)
            assert not self._open_reading(batch)

    def _open_bounded(self) -> None:
        sql, args = _exec_args(self._statement)
        with self._driver._borrow() as held, held.in_session_zone(sql):
            res = held.run(sql, args)
            self._first = self._batch(held, res)
            self._describe(held, res)

    def _open_reading(self, batch: int) -> list[int]:
        """The statement begun and its first rows read. The columns' types, when the driver does
        not know them all and its rows are still arriving: it is then to be read again."""
        shield = request_deadline.shielded()
        try:
            with shield.lock:  # taken inside the shield too: see BlockingPool.connection
                shield.settle()
                held = self._held = self._driver._lend()
            sql, args = _exec_args(self._statement)
            self._zoned = current_zone.get() is not None
            if self._zoned:
                held.run("BEGIN")
                held.tell_zone(sql)
            stop = self._stop = _pgexec().Stop()
            self._reading = held.read(stop, sql, args, batch)
            res = self._next()
            self._first = self._batch(held, res)
            if self._reading.ended or res.ntuples < batch:
                self._finish()
            oids = held.columns(res)[1]
            if not self._reading.ended and not self._driver._names_types(oids):
                return oids
            self._describe(held, res)
            if self._reading.ended:
                self._end()
            return []
        except BaseException as exc:
            # A release section: the request's deadline does not interrupt it (REQ-1905).
            with shield.lock:
                shield.settle()
                self._reading = None
                if self._held is not None:
                    held, self._held = self._held, None
                    self._driver._release(held, exc)
            raise

    def _next(self) -> PGresult:
        """The statement's next rows, cancelled at the request's deadline (REQ-1905)."""
        assert self._reading is not None and self._stop is not None
        try:
            with request_deadline.cancel_on_deadline(self._stop.cancel):
                return self._reading.next()
        except BaseException as exc:
            if request_deadline.spoiled(exc):
                self._spoiled = exc
            raise

    def _finish(self) -> None:
        """The end of a statement whose last rows have been read."""
        assert self._reading is not None
        while not self._reading.ended:
            res = self._next()
            assert res.ntuples == 0

    def _describe(self, held: _Held, res: PGresult) -> None:
        self.column_names, oids = held.columns(res)
        self.column_types = self._driver._column_types(held, oids, self._shapes)
        if isinstance(self._first, PgRows):
            self.libpq_columns = list(zip(oids, self._first.kinds, strict=True))

    def __del__(self) -> None:
        # A stream dropped without close() — its request ended between open and whatever would
        # have closed it — still gives its connection back. Nothing is waited for here: one whose
        # rows are still arriving is closed, and the pool opens another.
        held, self._held = self._held, None
        self._reading = None
        if held is not None:
            self._driver._release(held, self._spoiled)

    def _batch(self, held: _Held, res: PGresult) -> PgRows | list[tuple]:
        """The batch ``res`` holds: libpq's result when the encoders read it whole (REQ-2194),
        else psycopg's rows."""
        raw = _raw_rows(held.conn, res, self._shapes)
        return raw if raw is not None else held.rows_read(res, self._shapes)

    # Async only for the DirectResultStream awaitable contract; fetches synchronously in-thread.
    async def fetch(self, size: int) -> list[tuple]:
        if self._first is not None:
            first, self._first = self._first, None
            if first:
                return first.rows() if isinstance(first, PgRows) else first
        rows, self._over = self._over, []
        while len(rows) < size:
            batch = self._more()
            if not batch:
                return rows
            rows.extend(batch)
        rows, self._over = rows[:size], rows[size:]
        return rows

    # Async only as fetch is; fetches synchronously in-thread.
    async def fetch_raw(self, size: int) -> PgRows | list[tuple]:  # REQ-2194
        """The next batch undecoded, as it arrived, for a consumer that reads a :class:`PgRows`; a
        result the encoders do not read whole (``_raw_rows``) comes as its rows. Empty when
        exhausted."""
        if self._first is not None:
            first, self._first = self._first, None
            if first:
                return first
        if self._over:
            return await self.fetch(size)
        return self._more()

    def _more(self) -> PgRows | list[tuple]:
        """The rows that arrive next; none once the statement has ended."""
        if self._held is None:
            return []
        assert self._reading is not None
        batch = self._batch(self._held, self._next())
        if self._reading.ended:
            self._end()
        return batch

    # Async only for the DirectResultStream awaitable contract; releases synchronously in-thread.
    async def close(self) -> None:
        self._first = None
        self._over = []
        self._end()

    def _end(self) -> None:
        """Give the connection back, its statement cancelled when its rows are still arriving."""
        if self._held is None:
            return
        held, self._held = self._held, None
        shield = request_deadline.shielded()
        # The whole of it is a release section (REQ-1905): the request's deadline does not
        # interrupt it, so the statement's transaction ends and the connection goes back.
        with shield.lock:
            shield.settle()
            try:
                if self._reading is not None:
                    self._reading.abandon()
                if self._zoned and not held.session.discarded:
                    # A read the deadline or this close cancelled aborted its transaction.
                    aborted = held.status() == TransactionStatus.INERROR
                    held.run_to_end("ROLLBACK" if aborted else "COMMIT")
            finally:
                # A failed end leaves the transaction open or the connection broken: the pool
                # rolls it back or discards it; the error still propagates.
                self._reading = None
                self._driver._release(held, self._spoiled)


def _builtin_type_names() -> dict[int, str]:
    """pg_type.typname of the types psycopg ships the numbers of, which are every server's."""
    names: dict[int, str] = {}
    for info in psycopg.postgres.types:
        name = info.name.strip('"')  # psycopg writes "char" as it is quoted in SQL
        names[info.oid] = name
        if info.array_oid:
            names[info.array_oid] = f"_{name}"
    return names


class _RowFetcher:
    """The ``await conn.fetch(sql)`` surface ``fetch_enum_registry`` reads through."""

    def __init__(self, held: _Held) -> None:
        self._held = held

    # Async only for fetch_enum_registry's awaitable contract; runs synchronously in-thread.
    async def fetch(self, sql: str) -> list[dict[str, Any]]:
        res = self._held.run(sql)
        names, _ = self._held.columns(res)
        return [dict(zip(names, row, strict=True)) for row in self._held.rows(res)]


#: REQ-2404: what a statement may call by its name alone that the database defines itself: each
#: function's name, and NULL for an operator. PostgreSQL's own have an oid under 16384
#: (FirstNormalObjectId). Left out: the functions of the extensions Provisa creates, and every
#: extension's operators, which are the extension's code and not the database's.
_OWN_NAMES = """
SELECT p.proname::text AS name FROM pg_proc p
WHERE p.oid >= 16384 AND pg_function_is_visible(p.oid) AND NOT EXISTS (
    SELECT FROM pg_depend d JOIN pg_extension e ON e.oid = d.refobjid
    WHERE d.classid = 'pg_proc'::regclass AND d.objid = p.oid
      AND d.refclassid = 'pg_extension'::regclass AND d.deptype = 'e'
      AND e.extname = ANY(%(p1)s))
UNION ALL
SELECT NULL FROM pg_operator o
WHERE o.oid >= 16384 AND pg_operator_is_visible(o.oid) AND NOT EXISTS (
    SELECT FROM pg_depend d
    WHERE d.classid = 'pg_operator'::regclass AND d.objid = o.oid AND d.deptype = 'e')
"""

#: REQ-2167: a table's columns filled from a sequence -- an identity column, a serial one, or one
#: whose default calls nextval -- with their places among its live columns. The table is named as
#: an INSERT names it, resolved on the same search path.
#: Written in the driver's own bind style (PYFORMAT): ``%(pN)s``, a literal ``%`` doubled.
_GENERATED_COLUMNS = """
SELECT name, position FROM (
    SELECT a.attname::text AS name,
           row_number() OVER (ORDER BY a.attnum)::int AS position,
           a.attidentity <> ''
           OR pg_get_serial_sequence(a.attrelid::regclass::text, a.attname) IS NOT NULL
           OR coalesce(pg_get_expr(d.adbin, d.adrelid), '') LIKE 'nextval(%%' AS generated
    FROM pg_attribute a
    LEFT JOIN pg_attrdef d ON d.adrelid = a.attrelid AND d.adnum = a.attnum
    WHERE a.attrelid = to_regclass(concat_ws('.', quote_ident(%(p1)s::text), quote_ident(%(p2)s::text)))
      AND a.attnum > 0 AND NOT a.attisdropped
) columns WHERE generated ORDER BY position
"""


#: REQ-586: the first version whose catalog says all that :data:`_TAKES_COPY` asks.
_COPY_ANSWERED_FROM = 100_000

#: REQ-586: whether a COPY into a table does what an INSERT of the same rows does. It does not into a
#: view or a foreign table, past a rule (COPY applies none), into a table with row-level security
#: (COPY is refused there) or into a GENERATED ALWAYS identity column (COPY writes the value an
#: INSERT is refused for). The table is named as an INSERT names it.
_TAKES_COPY = """
SELECT c.relkind IN ('r', 'p') AND NOT c.relhasrules AND NOT c.relrowsecurity
   AND NOT EXISTS (
       SELECT 1 FROM pg_attribute a
       WHERE a.attrelid = c.oid AND a.attidentity = 'a' AND a.attname::text IN ({columns})
   )
FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname = {schema} AND c.relname = {table}
"""


class PostgreSQLDriver(DirectDriver):  # REQ-052, REQ-053, REQ-068, REQ-550
    # Bounded wait for a pooled connection when all are checked out (request deadline permitting).
    _ACQUIRE_TIMEOUT = 10.0
    generated_keys = "returning"  # REQ-2167
    #: REQ-913: psycopg's ``%(pN)s`` by name; it %-parses a statement sent with values.
    bind_style = PYFORMAT
    #: What :meth:`borrow_session` raises when no session can be had, or the one it lent is lost or
    #: its statement cancelled: for a caller that has another way to its answer.
    session_failed = psycopg.OperationalError
    unanswered = (PoolTimeout, psycopg.errors.QueryCanceled)  # REQ-2404: psycopg_pool's own
    # Rows pulled when a stream opens (so its column metadata is known up front); later batches use
    # the caller's fetch size.
    _FIRST_BATCH_ROWS = 1000
    #: The driver each lender lends the connections of, by the lender's identity (:meth:`open_for`).
    _lending: ClassVar[weakref.WeakValueDictionary[int, PostgreSQLDriver]] = (
        weakref.WeakValueDictionary()
    )

    def __init__(self, use_pgbouncer: bool = False, *, undo: Sequence[str] = ()) -> None:
        """``undo``: the statements sent together as each connection is given back, by whichever
        path read on it, to undo what a statement may have left there; the next reader's statement
        follows them."""
        self._undo = undo
        self._wipe: str | None = None  # those of them the server takes (connect)
        self._pool: ConnectionPool[psycopg.Connection[Any]] | None = None
        # Who lends the pool's connections: it holds the ones no request uses (REQ-2404).
        self._lender: pgexec.Lender[_Held] | None = None
        # How many answers may keep a connection while their clients take the rows at their own
        # pace: at most half of them, so the next read finds one (REQ-2404).
        self.half_read = threading.BoundedSemaphore(0)
        # A shrink is scheduled (_shrink_later): at most one waits at a time.
        self._shrink_due = False
        # Reentrant: a stream collected while it is held gives its connection back (_release).
        self._shrinker_lock = threading.RLock()
        self._use_pgbouncer = use_pgbouncer
        self._connect_kwargs: dict[str, Any] = {}
        self._typnames: dict[int, str] = _builtin_type_names()
        self._typnames_lock = threading.Lock()
        # The compiled session of each pooled connection and what the raw passthrough has prepared on
        # it (REQ-1863), kept for as long as the connection object lives.
        self._known: weakref.WeakKeyDictionary[Any, tuple[pgexec.Session, dict[str, Any]]] = (
            weakref.WeakKeyDictionary()
        )
        self._known_lock = threading.Lock()

    def _conn_kwargs(self) -> dict[str, Any]:
        """psycopg connect() kwargs for a pooled connection."""
        kw = dict(self._connect_kwargs)
        kw["dbname"] = kw.pop("database")
        kw["autocommit"] = True
        return kw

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
        *,
        libpq: dict[str, Any] | None = None,
    ) -> None:  # REQ-052, REQ-053
        """``libpq``: further connection parameters, by libpq's names."""
        self._connect_kwargs = {
            **(libpq or {}),
            "host": host,
            "port": port,
            "database": database,
            "user": user,
            "password": password,
        }
        min_size = max(min_pool, 1)
        pool: ConnectionPool[psycopg.Connection[Any]] = ConnectionPool(
            kwargs=self._conn_kwargs(),
            min_size=min_size,
            max_size=max(max_pool, min_size),
            configure=_configure,
            timeout=self._ACQUIRE_TIMEOUT,
            name=f"postgresql:{host}:{port}/{database}",
            open=True,
        )
        try:
            # min_pool connections open now, so an unreachable source fails at registration.
            pool.wait(timeout=self._ACQUIRE_TIMEOUT)
            # None behind PgBouncer, which may run them on another session than the statement's.
            if self._undo and not self._use_pgbouncer:
                self._wipe = self._undone_by(pool)
        except BaseException:
            pool.close()
            raise
        self._use(pool)

    def _undone_by(self, pool: ConnectionPool[psycopg.Connection[Any]]) -> str | None:
        """The statements of ``_undo`` ``pool``'s server takes, each asked once. One of PostgreSQL's
        wire that is not PostgreSQL refuses by name what it has not (CockroachDB has no seed of
        random() to set), and together they would then all be refused."""
        taken: list[str] = []
        with pool.connection() as conn:
            for statement in self._undo:
                try:
                    conn.execute(_q(statement))
                # REQ-2404: a server that has no such statement or function has nothing it would
                # undo. Any other refusal fails the connect.
                except (
                    psycopg.errors.UndefinedFunction,
                    psycopg.errors.FeatureNotSupported,
                    psycopg.errors.SyntaxError,
                ) as refused:
                    log.warning("%s does not take %r: %s", pool.name, statement, refused)
                else:
                    taken.append(statement)
        return "; ".join(taken) or None

    def _use(self, pool: ConnectionPool[psycopg.Connection[Any]]) -> None:
        """Lend ``pool``'s connections."""
        self._lender = _pgexec().Lender(pool.min_size, pool.max_size)
        self._lending[id(self._lender)] = self
        self.half_read = threading.BoundedSemaphore(pool.max_size // 2)
        self._pool = pool

    @classmethod
    def open_for(cls, lender: pgexec.Lender[_Held]) -> None:
        """Have psycopg's pool open the connection a read of the compiled adapter waits for in
        ``lender``'s line, and lend it there (REQ-2404). The place ``lender`` granted for it is
        still held where this raises. Called on a thread of the adapter's own."""
        driver = cls._lending.get(id(lender))
        if driver is None or driver._lender is not lender:
            raise RuntimeError("PostgreSQLDriver is not connected")
        pool = driver._require_pool()
        held = driver._hold(pool, lender, pool.getconn(timeout=cls._ACQUIRE_TIMEOUT))
        driver._release(held, None)

    @property
    def lender(self) -> pgexec.Lender[_Held]:
        """Who lends this driver's connections, to the compiled adapter too (REQ-2404)."""
        assert self._lender is not None, "PostgreSQLDriver is not connected"
        return self._lender

    @property
    def pool_name(self) -> str:
        return self._require_pool().name

    def _require_pool(self) -> ConnectionPool[psycopg.Connection[Any]]:
        if self._pool is None:
            raise RuntimeError("PostgreSQLDriver is not connected")
        return self._pool

    def _lend(self) -> _Held:
        """A pooled connection, waiting at most the request's remaining budget for one: a wait
        its deadline ended is the request's timeout, one the pool's own limit ended psycopg's
        ``PoolTimeout`` (``sync_pool.Wait``). Called inside the request's shield (REQ-1905): the
        deadline does not interrupt it before its caller owns the connection's return (see
        BlockingPool.connection)."""
        pool, lender = self._require_pool(), self._lender
        assert lender is not None  # _use set both
        wait = sync_pool.waits(self._ACQUIRE_TIMEOUT)
        try:
            held = lender.lend(wait.s)
            if held is not None:
                return held
            try:
                return self._hold(pool, lender, pool.getconn(timeout=wait.s))
            except BaseException:
                lender.returned()
                raise
        except PoolTimeout as none_returned:
            raise wait.ended(none_returned)

    def _hold(
        self,
        pool: ConnectionPool[psycopg.Connection[Any]],
        lender: pgexec.Lender[_Held],
        conn: psycopg.Connection[Any],
    ) -> _Held:
        """``conn``, just taken from ``pool``, as ``lender`` lends it."""
        with self._known_lock:
            known = self._known.get(conn)
            if known is None:
                facts = _pgexec().Facts(
                    pool.name,
                    raw_readable=_raw_readable(conn),
                    zone=_zone_read_in(conn),
                    prepares=not self._use_pgbouncer,
                )
                known = (_pgexec().Session(conn.pgconn, facts, _PREPARED_MAX, self._wipe), {})
                self._known[conn] = known
        return _Held(lender, conn, *known)

    def _release(self, held: _Held, failure: BaseException | None) -> None:
        """Give a connection back. A release section (REQ-1905): the request's deadline does not
        interrupt it. One whose statement was cut short, or a cancel was sent for, or that lost its
        server, is closed and the pool opens another; one still in a transaction is rolled back by
        the pool."""
        shield = request_deadline.shielded()
        with shield.lock:
            shield.settle()
            conn, lender = held.conn, held.lender
            if held.session.discarded or request_deadline.spoiled(failure):
                conn.close()
            idle = held.status() == TransactionStatus.IDLE
            if lender.give_back(held, held.session, idle, conn._expire_at - time.monotonic()):
                self.put_back(held)
            elif lender.above_min():
                self._shrink_later(lender, self._pool_of(held))

    @staticmethod
    def _pool_of(held: _Held) -> ConnectionPool[psycopg.Connection[Any]]:
        """The pool ``held`` is of, which a closed driver no longer names: it closes what is put
        back into it."""
        pool = held.conn._pool
        assert isinstance(pool, ConnectionPool)  # the pool names itself on what it hands out
        return pool

    @classmethod
    def put_back(cls, held: _Held) -> None:
        """Give ``held`` back to psycopg's pool, which closes it or keeps it."""
        try:
            if not held.conn.closed:  # a closed one's address is no connection's
                held.session.settle()
                if held.session.discarded:
                    held.conn.close()  # psycopg's pool may lend it again: only wiped ones are
            cls._pool_of(held).putconn(held.conn)
        finally:
            held.lender.returned()

    def _shrink_later(
        self, lender: pgexec.Lender[_Held], pool: ConnectionPool[psycopg.Connection[Any]]
    ) -> None:
        """Look, once psycopg's ``max_idle`` has passed, for connections past the pool's smallest
        size that no request has used since: the pool closes idle connections, and only it can.

        Work that outlives the request: deferred through the background timer, never a thread the
        request starts (the request-thread exclusivity contract)."""
        from provisa.core.connection_loop import spawn_after

        with self._shrinker_lock:
            if self._shrink_due or self._pool is not pool:
                return
            spawn_after(pool.max_idle, self._shrink(lender, pool), name=f"{pool.name}-idle")
            self._shrink_due = True

    # Async only for spawn_after; puts connections back synchronously in-thread.
    async def _shrink(
        self, lender: pgexec.Lender[_Held], pool: ConnectionPool[psycopg.Connection[Any]]
    ) -> None:
        with self._shrinker_lock:
            if self._pool is not pool:
                return  # closed since: close() gave every connection back
            self._shrink_due = False
        for held in lender.surplus(pool.max_idle):
            self.put_back(held)
        if lender.above_min():
            self._shrink_later(lender, pool)

    @contextmanager
    def _borrow(self) -> Generator[_Held]:
        """A pooled connection for the block (``_lend``), given back however it ends."""
        shield = request_deadline.shielded()
        held: _Held | None = None
        failure: BaseException | None = None
        try:
            with shield.lock:  # taken inside the shield too: see BlockingPool.connection
                shield.settle()
                held = self._lend()
            yield held
        except BaseException as exc:
            failure = exc
            raise
        finally:
            with shield.lock:
                shield.settle()
                if held is not None:
                    self._release(held, failure)

    @contextmanager
    def borrow_session(self) -> Generator[tuple[pgexec.Session, pgexec.Stop]]:
        """A pooled connection's compiled session, for a compiled operation that runs its own
        statement on it, and the ``Stop`` that ends the statement at the request's deadline."""
        stop = _pgexec().Stop()
        with self._borrow() as held, request_deadline.cancel_on_deadline(stop.cancel):
            yield held.session, stop

    def borrow_raw(self) -> BorrowedPgConnection:
        """One pooled connection for a raw-DataRow passthrough (REQ-1863): the passthrough drives
        the extended-query exchange on the connection's own socket and hands it back idle."""

        from provisa.pgwire.pg_passthrough import BorrowedPgConnection

        shield = request_deadline.shielded()
        with shield.lock:  # until the caller holds the release (the returned object)
            shield.settle()
            held = self._lend()
            # The passthrough reads the socket itself, and would read a wipe's answer as its own.
            held.session.settle()
            while held.session.discarded:  # lost while idle; one just opened has no wipe to take
                self._release(held, None)
                held = self._lend()
                held.session.settle()
            conn = held.conn

            def _release(discard: bool) -> None:
                if discard:
                    conn.close()
                self._release(held, None)

            return BorrowedPgConnection(
                fileno=conn.pgconn.socket,
                ssl_in_use=bool(conn.pgconn.ssl_in_use),
                cancel=conn.cancel,
                release=_release,
                statements=held.statements,
            )

    def _names_types(self, oids: list[int]) -> bool:
        """Whether ``_type_names`` has every one of ``oids`` without asking the source."""
        with self._typnames_lock:
            return all(o in self._typnames for o in oids)

    def _type_names(self, held: _Held, oids: list[int]) -> list[str]:
        """REQ-883: the source's real PG result-column type names (pg_type.typname) so downstream
        binary encoders tag each field with the OID the catalog advertised."""
        with self._typnames_lock:
            missing = [o for o in set(oids) if o not in self._typnames]
        if missing:
            # The OIDs are written as integer literals, not bound as one array: a pgwire server
            # (a Salesforce source's, REQ-1946) receives an array parameter as the text '{25}'
            # and cannot read it as the integer list ANY needs.
            listed = pg_sql.SQL(", ").join(pg_sql.Literal(int(o)) for o in sorted(missing))
            query = pg_sql.SQL("SELECT oid::int, typname FROM pg_type WHERE oid IN ({})")
            found = {int(oid): name for oid, name in held.rows(held.run(query.format(listed)))}
            unknown = set(missing) - set(found)
            if unknown:
                raise RuntimeError(f"pg_type has no entry for result column OID(s) {unknown}")
            with self._typnames_lock:
                self._typnames.update(found)
        with self._typnames_lock:
            return [self._typnames[o] for o in oids]

    # Async only for the DirectDriver awaitable contract; executes synchronously in-thread.
    async def execute(self, statement: BoundStatement) -> QueryResult:
        exec_sql, args = _exec_args(statement)
        with self._borrow() as held, held.in_session_zone(exec_sql):
            return self._result(held, held.run(exec_sql, args), _shapes_of(statement))

    @contextmanager
    def _one_transaction(self) -> Generator[Callable[[BoundStatement], QueryResult]]:
        with self._borrow() as held, held.transaction():

            def run(statement: BoundStatement) -> QueryResult:
                exec_sql, args = _exec_args(statement)
                held.tell_zone(exec_sql)
                return self._result(held, held.run(exec_sql, args), _shapes_of(statement))

            yield run

    def one_transaction(
        self,
    ) -> AbstractContextManager[Callable[[BoundStatement], QueryResult]] | None:  # REQ-039
        return self._one_transaction()

    # Async only for the DirectDriver awaitable contract; executes synchronously in-thread.
    async def execute_in_one_transaction(
        self, statements: list[tuple[str, dict[str, Any]]], *, read_only: bool = False
    ) -> QueryResult:  # REQ-1988
        """Each statement, in psycopg's named-parameter form with its bound values, in order in
        one transaction on one connection: all commit or, on any failure, none does. Answers the
        last statement's result.

        ``read_only`` makes the database itself refuse a write (SQLSTATE 25006): the transaction's
        first statement is ``SET TRANSACTION READ ONLY``, which lasts to its end only, so the
        pooled connection goes back read-write."""
        if not statements:
            raise ValueError("no statement to run")
        with self._borrow() as held, held.transaction():
            if read_only:
                held.run("SET TRANSACTION READ ONLY")
            held.tell_zone(statements[0][0])
            *before, (last_sql, last_params) = statements
            for sql, params in before:
                held.run(sql, params)
            return self._result(held, held.run(last_sql, last_params))

    # Async only for the DirectDriver awaitable contract; executes synchronously in-thread.
    async def load(self, load: RowLoad) -> None:  # REQ-586
        """The rows by one COPY where it does what an INSERT does (:data:`_TAKES_COPY`), else in
        INSERTs of many, in one transaction: all land or, on any failure, none does."""
        with self._borrow() as held:
            if self._takes_copy(held, load):
                copy = pg_sql.SQL("COPY {}.{} ({}) FROM STDIN").format(
                    pg_sql.Identifier(load.schema),
                    pg_sql.Identifier(load.table),
                    pg_sql.SQL(", ").join(pg_sql.Identifier(name) for name in load.columns),
                )
                with held.transaction():
                    held.tell_zone(copy.as_string(held.conn))
                    held.copy_in(copy, load.rows)
                return
            with held.transaction():
                for at, statement in enumerate(load.statements(self.load_limits)):
                    sql, args = _exec_args(statement)
                    if at == 0:
                        held.tell_zone(sql)
                    held.run(sql, args)

    def _takes_copy(self, held: _Held, load: RowLoad) -> bool:
        if held.conn.info.server_version < _COPY_ANSWERED_FROM:
            return False
        asked = pg_sql.SQL(_TAKES_COPY).format(
            columns=pg_sql.SQL(", ").join(pg_sql.Literal(name) for name in load.columns),
            schema=pg_sql.Literal(load.schema),
            table=pg_sql.Literal(load.table),
        )
        # No row: no such table, which the INSERT's own error says.
        return held.rows(held.run(asked)) == [(True,)]

    def _column_types(self, held: _Held, oids: list[int], shapes: Shapes) -> list[str]:
        """``_type_names``, a nested list's rows being its JSON."""
        return [
            "json" if i in shapes else name for i, name in enumerate(self._type_names(held, oids))
        ]

    def _result(
        self, held: _Held, res: PGresult, shapes: Shapes = MappingProxyType({})
    ) -> QueryResult:
        names, oids = held.columns(res)
        # A statement with no result set (a data write without RETURNING) reports how many rows
        # it changed; the server's count is the only place that is known.
        affected = None if res.status == ExecStatus.TUPLES_OK else res.command_tuples
        result = QueryResult(
            rows=held.rows_read(res, shapes),
            column_names=names,
            column_types=self._column_types(held, oids, shapes),
            rowcount=affected,
        )
        raw = _raw_rows(held.conn, res, shapes)
        if raw is not None:
            result.libpq_columns = list(zip(oids, raw.kinds, strict=True))
        return result

    async def call_procedure(self, call: ProcedureCall) -> QueryResult:  # REQ-205
        """CALL answers the OUT parameters as its one row, and runs in no transaction block, so a
        procedure may COMMIT."""
        return await self.execute(call.statement(self.bind_style))

    async def generated_columns(self, schema: str | None, table: str):  # REQ-2167
        from provisa.executor.drivers.base import GeneratedColumn

        found = await self.execute(BoundStatement(_GENERATED_COLUMNS, (schema, table), PYFORMAT))
        return tuple(GeneratedColumn(name, position) for name, position in found.rows)

    @property
    def supports_streaming(self) -> bool:  # REQ-1190
        # A stream holds its server connection for as long as its consumer takes, and PgBouncer's
        # transaction pool is there to share those out: a pgbouncer'd source is read by execute().
        return not self._use_pgbouncer

    # Async only for the DirectDriver awaitable contract; opens synchronously in-thread.
    async def open_stream(self, statement: BoundStatement) -> _PgDirectStream:  # REQ-1190
        stream = _PgDirectStream(self, statement)
        stream._open(self._FIRST_BATCH_ROWS)
        return stream

    # Async only for the DirectDriver awaitable contract; executes synchronously in-thread.
    async def execute_ddl(self, statement: BoundStatement) -> None:
        # Connections are autocommit, so DDL that cannot run in a transaction (CREATE INDEX
        # CONCURRENTLY, ...) runs as-is.
        exec_sql, args = _exec_args(statement)
        with self._borrow() as held:
            held.run(exec_sql, args)

    # Async only for fetch_enum_registry's awaitable contract; queries synchronously in-thread.
    async def fetch_enums(self) -> dict[str, list[str]]:  # REQ-636
        from provisa.compiler.enum_detect import fetch_enum_registry

        with self._borrow() as held:
            return await fetch_enum_registry(_RowFetcher(held))

    # Async only as fetch_enums is; queries synchronously in-thread.
    async def fetch_source_enums(self) -> dict:  # REQ-2171
        from provisa.compiler.enum_detect import fetch_source_enums

        with self._borrow() as held:
            return await fetch_source_enums(_RowFetcher(held))

    # Async only as fetch_enums is; queries synchronously in-thread.
    async def fetch_indexes(self) -> dict:  # REQ-2404
        from provisa.core.source_indexes import read_catalog

        with self._borrow() as held:
            return await read_catalog(_RowFetcher(held))

    def own_names(self) -> frozenset[str | None]:  # REQ-2404
        """What the database defines that a statement may call by name (:data:`_OWN_NAMES`)."""
        from provisa.transpiler.server_functions import OWN_EXTENSIONS

        with self._borrow() as held:
            res = held.run(_OWN_NAMES, {"p1": list(OWN_EXTENSIONS)})
            return frozenset(name for (name,) in held.rows(res))

    # Async only as fetch_enums is; queries synchronously in-thread.
    async def fetch_values(self) -> dict:  # REQ-2404
        from provisa.core.source_indexes import read_values

        with self._borrow() as held:
            return await read_values(_RowFetcher(held))

    # Async only for the DirectDriver awaitable contract; closes synchronously in-thread.
    async def close(self) -> None:
        pool, self._pool = self._pool, None
        if pool is None:
            return
        lender, self._lender = self._lender, None
        assert lender is not None  # _use set both
        with self._shrinker_lock:
            self._shrink_due = False
        for held in lender.close():
            self.put_back(held)
        pool.close()

    @property
    def is_connected(self) -> bool:
        return self._pool is not None


def source_driver() -> PostgreSQLDriver:  # REQ-2404
    """The driver of a source: each connection is given back as it was opened, whatever the source's
    own functions did to its session (a view's body, a cast, a row policy may call one, which no
    statement says)."""
    return PostgreSQLDriver(undo=UNDO)
