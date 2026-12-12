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

Prepared statements: psycopg 3 speaks the extended protocol, so each pooled connection prepares a
statement server-side on its first execution (``prepare_threshold=0``) and reuses the plan for every
later execution of the same SQL, up to ``prepared_max`` statements per connection (LRU; evicted
ones are DEALLOCATEd). This matches what the asyncpg driver did before (its per-connection
statement cache prepared on first use, 100 entries). A PgBouncer'd source never prepares
(``prepare_threshold=None``): a session-level prepared statement does not survive PgBouncer's
per-transaction server binding — the same reason the asyncpg driver ran it with
``statement_cache_size=0``. It also cannot stream (a server-side cursor outlives that binding).

Connections run in autocommit: a read is one round trip (no BEGIN/COMMIT around it), as it was on
asyncpg. A stream opens an explicit transaction for its server-side cursor's life.

REQ-1882 (amended 2026-09-29): every request runs on its own thread, so the pool is a shared
resource used by many request threads; a borrower waits (bounded by the request's remaining budget)
when all connections are out, and every blocking statement is cancelled via ``conn.cancel()`` when
the request's deadline fires.
"""

# Requirements: REQ-052, REQ-053, REQ-068, REQ-550, REQ-1882

from __future__ import annotations

import functools
import os
import re
import struct
import threading
import weakref
from collections.abc import Generator, Iterator, Sequence
from contextlib import contextmanager
from decimal import Decimal
from typing import TYPE_CHECKING, Any, LiteralString, cast

import psycopg
from psycopg import sql as pg_sql
from psycopg.abc import AdaptContext, QueryNoTemplate
from psycopg.adapt import AdaptersMap, Buffer, Loader, Transformer
from psycopg.pq import Escaping, Format
from psycopg.rows import dict_row
from psycopg.types.datetime import (
    DateLoader,
    IntervalLoader,
    TimeLoader,
    TimestampLoader,
    TimestamptzLoader,
    TimetzLoader,
)
from psycopg.types.string import TextLoader
from psycopg_pool import ConnectionPool

from provisa.transpiler.bind_style import PYFORMAT, BoundStatement
from provisa.core import request_deadline
from provisa.core.ir_types import (
    calendar_text,
    infinite_date,
    infinite_timestamp,
    interval_value,
)
from provisa.core.pg_money import cash_in
from provisa.core.session_time_zone import current_zone, told_as
from provisa.executor.drivers.base import DirectDriver, DirectResultStream
from provisa.executor.result import QueryResult

if TYPE_CHECKING:
    from provisa.pgwire.pg_passthrough import BorrowedPgConnection

# asyncpg's default per-connection statement cache size, which this driver replaced.
_PREPARED_MAX = 100


def _exec_args(statement: BoundStatement) -> tuple[str, dict[str, Any] | None]:
    """The statement's text and psycopg's named values (None: run unformatted). psycopg sends
    each ``%(pN)s`` to the server as a ``$N`` bound parameter, never interpolated."""
    text, *values = statement.args(PYFORMAT)
    if not values:
        return text, None
    (named,) = values
    assert isinstance(named, dict)  # PYFORMAT binds by name (BoundStatement.parameters)
    return text, named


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
    surfaces write as ISO 8601 with an expanded year); any other as psycopg reads it. psycopg refuses the first two kinds, which failed the whole read."""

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
    """The driver's loaders (_register_loaders), and the per-connection prepared-statement cache
    bounded."""
    _register_loaders(conn.adapters)
    conn.prepared_max = _PREPARED_MAX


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


def _wait_s(default: float) -> float:
    """The pool wait: its own bound, or less when the request has less budget left."""
    budget = request_deadline.remaining()
    return default if budget is None else min(default, budget)


# A trailing ``LIMIT n [OFFSET m]`` — the last clause of the outermost query, so it bounds the whole
# result (a subquery's LIMIT is followed by its closing parenthesis, never by the end of the text).
_TRAILING_LIMIT = re.compile(
    r"\bLIMIT\s+(?:%\(p(\d+)\)s|(\d+))(?:\s+OFFSET\s+(?:%\(p\d+\)s|\d+))?\s*;?\s*\Z",
    re.IGNORECASE,
)
# The one server-side cursor a pooled connection holds at a time. A fixed name, so DECLARE / FETCH
# / CLOSE are the same text for every stream on the connection and are prepared once.
_CURSOR = pg_sql.Identifier("provisa_direct")


# REQ-913: DECLARE / FETCH / CLOSE are the driver's runtime statements around the governed one, a
# form SQLGlot carries only as a Command, so they are written by the driver's own composition
# (psycopg.sql, every name an Identifier and every count a Literal). psycopg's server-side cursor
# was considered: it sends them unprepared, and a repeated stream's cursor statements are prepared
# once on the connection (test_pg_direct_prepared).
def _declare(statement: str) -> pg_sql.Composed:
    """``statement`` (its values bound as parameters) opened as the stream's cursor."""
    return pg_sql.SQL("DECLARE {} NO SCROLL CURSOR FOR {}").format(
        _CURSOR, pg_sql.SQL(cast(LiteralString, statement))
    )


def _fetch(rows: int) -> pg_sql.Composed:
    """The next ``rows`` rows of the stream's cursor."""
    return pg_sql.SQL("FETCH FORWARD {} FROM {}").format(pg_sql.Literal(int(rows)), _CURSOR)


def _close_cursor() -> pg_sql.Composed:
    return pg_sql.SQL("CLOSE {}").format(_CURSOR)


def _tell_zone(conn: psycopg.Connection[Any], sql: str) -> None:
    """Put ``conn``'s open transaction on the session's zone (REQ-2171). ``set_config(..., true)``
    is SET LOCAL: it ends with the transaction, so a pooled connection goes back on its own zone."""
    zone = told_as(sql, lambda z: z.posix, "PostgreSQL")
    if zone is not None:
        conn.execute(_q("SELECT set_config('TimeZone', %s, true)"), (zone,))


@contextmanager
def _in_session_zone(conn: psycopg.Connection[Any], sql: str) -> Generator[None]:
    """``sql`` on ``conn``, autocommit as ever, or in a transaction that holds the session's zone."""
    if current_zone.get() is None:
        yield
        return
    with conn.transaction():
        _tell_zone(conn, sql)
        yield


# Rows converted per fetch of a materialized result, between two looks at the request's deadline.
_FETCH_CHUNK_ROWS = 50_000


def _row_bound(statement: BoundStatement) -> int | None:
    """The most rows ``statement`` can return, when its own text says so: its trailing LIMIT — a
    literal, or a bound parameter whose value is here. None when the statement states no bound.
    (REQ-913: a read-only test of the written text, which only decides how it is fetched.)"""
    match = _TRAILING_LIMIT.search(statement.text)
    if match is None:
        return None
    if match.group(2) is not None:
        return int(match.group(2))
    index = int(match.group(1)) - 1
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

    __slots__ = ("pg_result", "zone", "kinds", "_loaders", "_rows")

    def __init__(
        self, pg_result: Any, cursor: psycopg.Cursor[Any], zone: str | None, kinds: list[int]
    ) -> None:
        self.pg_result = pg_result
        # Each column's kind for the reader (_raw_kinds).
        self.kinds = kinds
        # The session's TimeZone, the zone psycopg reads a timestamptz in; None when psycopg reads
        # it in UTC (a zone zoneinfo does not know).
        self.zone = zone
        # Taken now, not when the rows are read: a loader reads its connection's settings (a
        # timestamptz's TimeZone), and by then the connection may be another request's.
        self._loaders = Transformer.from_context(cursor)
        self._loaders.set_pgresult(pg_result)
        self._rows: list[tuple] | None = None

    def __len__(self) -> int:
        return self.pg_result.ntuples

    def rows(self) -> list[tuple]:
        if self._rows is None:
            self._rows = self._loaders.load_rows(0, self.pg_result.ntuples, tuple)
        return self._rows

    def __getitem__(self, index: Any) -> Any:  # noqa: ANN401 — a row, or a slice of rows
        return self.rows()[index]

    def __iter__(self) -> Iterator[tuple]:
        return iter(self.rows())


def _raw_rows(conn: psycopg.Connection[Any], cur: psycopg.Cursor[Any]) -> PgRows | None:  # REQ-2194
    """The result ``cur`` holds as a :class:`PgRows`, when the encoders read every one of its
    columns from libpq's buffer: a text result in UTF-8 whose columns all have a kind
    (_raw_kinds). None for any other result, which is read as psycopg's rows."""
    _prepare_raw_reader()  # done when the source connected; a no-op here
    res = cur.pgresult
    desc = cur.description
    if res is None or not desc or conn.info.encoding != "utf-8":
        return None
    if any(res.fformat(i) for i in range(len(desc))):
        return None
    kinds = _raw_kinds(conn, [d.type_code for d in desc])
    if kinds is None:
        return None
    # The zone psycopg reads a timestamptz in: the session's TimeZone when zoneinfo knows it, else
    # UTC (psycopg._tz.get_tzinfo). None says UTC, which the reader converts each value to.
    key = getattr(conn.info.timezone, "key", None)
    zone = key if key is not None and key == conn.info.parameter_status("TimeZone") else None
    return PgRows(res, cur, zone, kinds)


class _PgDirectStream(DirectResultStream):  # REQ-1190
    """A DIRECT read handed back in bounded batches.

    A statement whose own trailing LIMIT fits one stream batch (``_STREAM_BATCH_ROWS``, the most
    any consumer pulls at once) is BOUNDED: a cursor would only add a transaction and four more
    statements around a result that is one batch anyway, so it is executed directly — the prepared
    statement the pooled connection already holds, one Bind/Execute — and its connection goes
    straight back to the pool.

    Anything else keeps a server-side cursor inside a transaction held for the stream's life and
    fetched in bounded batches, so a large DIRECT scan never materializes (streaming-uniformity
    Defect 1). The cursor has one fixed name per connection: BEGIN / DECLARE / FETCH / CLOSE /
    COMMIT are then the same text for every stream of the same statement, and the connection's
    prepared-statement cache applies to them as to any other statement. Closing commits the
    read-only transaction and returns the connection to the pool.

    ``fetch`` gives Python rows, as every driver's stream does; ``fetch_raw`` is for a consumer
    that reads libpq's result itself (REQ-2194). Either face drains the one cursor."""

    def __init__(self, driver: PostgreSQLDriver, statement: BoundStatement) -> None:
        self._driver = driver
        self._statement = statement
        self._conn: psycopg.Connection[Any] | None = None
        self._first: PgRows | list[tuple] | None = None
        self.column_names = []
        self.column_types = None

    def _open(self, first_batch: int) -> None:
        from provisa.federation.runtime_support import _STREAM_BATCH_ROWS

        bound = _row_bound(self._statement)
        if bound is not None and bound <= _STREAM_BATCH_ROWS:
            self._open_bounded()
        else:
            self._open_cursor(first_batch)

    def _open_bounded(self) -> None:
        sql, args = _exec_args(self._statement)
        with self._driver._borrow() as conn, _in_session_zone(conn, sql):
            with conn.cursor() as cur:
                with request_deadline.cancel_on_deadline(conn.cancel):
                    cur.execute(_q(sql), args)
                    self._first = self._batch(conn, cur) if cur.description else []
                desc = cur.description or []
                self.column_names = [d.name for d in desc]
                self.column_types = self._driver._type_names(conn, [d.type_code for d in desc])

    def _open_cursor(self, first_batch: int) -> None:
        pool = self._driver._require_pool()
        shield = request_deadline.shielded()
        conn: psycopg.Connection[Any] | None = None
        try:
            with shield.lock:  # taken inside the shield too: see BlockingPool.connection
                shield.settle()
                conn = pool.getconn(timeout=_wait_s(self._driver._ACQUIRE_TIMEOUT))
            # A server-side cursor lives inside a transaction; the connection is autocommit, so the
            # transaction is opened explicitly and committed in close().
            conn.execute(_q("BEGIN"))
            sql, args = _exec_args(self._statement)
            _tell_zone(conn, sql)
            with request_deadline.cancel_on_deadline(conn.cancel):
                conn.execute(_declare(sql), args)
                cur = conn.execute(_fetch(first_batch))
                self._first = self._batch(conn, cur)
            desc = cur.description or []
            self.column_names = [d.name for d in desc]
            self.column_types = self._driver._type_names(conn, [d.type_code for d in desc])
        except BaseException as exc:
            # putconn rolls back an open transaction and discards a broken connection. A release
            # section: the request's deadline does not interrupt it (REQ-1905).
            with shield.lock:
                shield.settle()
                if conn is not None:
                    if request_deadline.interrupted(exc):
                        conn.close()
                    pool.putconn(conn)
            raise
        self._conn = conn

    def __del__(self) -> None:
        # A stream dropped without close() — its request ended between open and whatever would
        # have closed it — still gives its connection back: putconn rolls the cursor's
        # transaction back.
        conn, self._conn = self._conn, None
        if conn is not None:
            self._driver._require_pool().putconn(conn)

    @staticmethod
    def _batch(conn: psycopg.Connection[Any], cur: psycopg.Cursor[Any]) -> PgRows | list[tuple]:
        """The batch ``cur`` holds: libpq's result when the encoders read it whole (REQ-2194),
        else psycopg's rows."""
        raw = _raw_rows(conn, cur)
        return raw if raw is not None else [tuple(r) for r in cur.fetchall()]

    # Async only for the DirectResultStream awaitable contract; fetches synchronously in-thread.
    async def fetch(self, size: int) -> list[tuple]:
        batch = await self.fetch_raw(size)
        return batch.rows() if isinstance(batch, PgRows) else batch

    # Async only as fetch is; fetches synchronously in-thread.
    async def fetch_raw(self, size: int) -> PgRows | list[tuple]:  # REQ-2194
        """The next batch undecoded, for a consumer that reads a :class:`PgRows`; a result the
        encoders do not read whole (``_raw_rows``) comes as its rows. Empty when exhausted."""
        if self._first is not None:
            first, self._first = self._first, None
            if first:
                return first
        if self._conn is None:
            return []  # a bounded read: its one batch has been handed over
        with request_deadline.cancel_on_deadline(self._conn.cancel):
            cur = self._conn.execute(_fetch(size))
            return self._batch(self._conn, cur)

    # Async only for the DirectResultStream awaitable contract; releases synchronously in-thread.
    async def close(self) -> None:
        self._first = None
        if self._conn is None:
            return
        conn, self._conn = self._conn, None
        pool = self._driver._require_pool()
        shield = request_deadline.shielded()
        # The whole close is a release section (REQ-1905): the request's deadline does not
        # interrupt it, so the cursor's transaction ends and the connection goes back.
        with shield.lock:
            shield.settle()
            try:
                if conn.info.transaction_status == psycopg.pq.TransactionStatus.INERROR:
                    # A FETCH the request deadline cancelled (REQ-1905) aborted the transaction:
                    # the server refuses CLOSE and COMMIT in it, and ROLLBACK ends it with its
                    # cursor. The request ends with the deadline's error, not a refused CLOSE.
                    conn.execute(_q("ROLLBACK"))
                else:
                    conn.execute(_close_cursor())
                    conn.execute(_q("COMMIT"))
            finally:
                # A failed close leaves the transaction open or the connection broken: putconn
                # rolls it back or discards it; the close error still propagates.
                pool.putconn(conn)


class _RowFetcher:
    """The ``await conn.fetch(sql)`` surface ``fetch_enum_registry`` reads through."""

    def __init__(self, conn: psycopg.Connection[Any]) -> None:
        self._conn = conn

    # Async only for fetch_enum_registry's awaitable contract; runs synchronously in-thread.
    async def fetch(self, sql: str) -> list[dict[str, Any]]:
        with self._conn.cursor(row_factory=dict_row) as cur:
            with request_deadline.cancel_on_deadline(self._conn.cancel):
                cur.execute(_q(sql))
            return list(cur.fetchall())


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


class PostgreSQLDriver(DirectDriver):  # REQ-052, REQ-053, REQ-068, REQ-550
    # Bounded wait for a pooled connection when all are checked out (request deadline permitting).
    _ACQUIRE_TIMEOUT = 10.0
    generated_keys = "returning"  # REQ-2167
    #: REQ-913: psycopg's ``%(pN)s`` by name; it %-parses a statement sent with values.
    bind_style = PYFORMAT
    # Rows pulled when a stream opens (so its column metadata is known up front); later batches use
    # the caller's fetch size.
    _FIRST_BATCH_ROWS = 1000

    def __init__(self, use_pgbouncer: bool = False) -> None:
        self._pool: ConnectionPool[psycopg.Connection[Any]] | None = None
        self._use_pgbouncer = use_pgbouncer
        self._connect_kwargs: dict[str, Any] = {}
        self._typnames: dict[int, str] = {}
        self._typnames_lock = threading.Lock()
        # What the raw passthrough has prepared on each pooled connection (REQ-1863), kept for as
        # long as the connection object lives.
        self._raw_statements: weakref.WeakKeyDictionary[Any, dict[str, Any]] = (
            weakref.WeakKeyDictionary()
        )
        self._raw_statements_lock = threading.Lock()

    def _conn_kwargs(self) -> dict[str, Any]:
        """psycopg connect() kwargs for a pooled connection."""
        kw = dict(self._connect_kwargs)
        kw["dbname"] = kw.pop("database")
        kw["autocommit"] = True
        # 0: prepare on the first execution and reuse from the second (asyncpg's behavior).
        # PgBouncer transaction mode cannot keep a session-level prepared statement: never.
        kw["prepare_threshold"] = None if self._use_pgbouncer else 0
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
        max_pool: int = 5,
    ) -> None:  # REQ-052, REQ-053
        self._connect_kwargs = {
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
        except BaseException:
            pool.close()
            raise
        _prepare_raw_reader()
        self._pool = pool

    def _require_pool(self) -> ConnectionPool[psycopg.Connection[Any]]:
        if self._pool is None:
            raise RuntimeError("PostgreSQLDriver is not connected")
        return self._pool

    @contextmanager
    def _borrow(self) -> Generator[psycopg.Connection[Any]]:
        """A pooled connection, waiting at most the request's remaining budget for one.

        Returning it is a release section (REQ-1905): the request's deadline does not interrupt
        it. ``putconn`` rolls back an open transaction and discards a connection that is not
        idle, so one whose statement the deadline's raise cut short is closed, not pooled."""
        pool = self._require_pool()
        shield = request_deadline.shielded()
        conn: psycopg.Connection[Any] | None = None
        failure: BaseException | None = None
        try:
            with shield.lock:  # taken inside the shield too: see BlockingPool.connection
                shield.settle()
                conn = pool.getconn(timeout=_wait_s(self._ACQUIRE_TIMEOUT))
            yield conn
        except BaseException as exc:
            failure = exc
            raise
        finally:
            with shield.lock:
                shield.settle()
                if conn is not None:
                    if failure is not None and request_deadline.interrupted(failure):
                        conn.close()  # putconn drops a closed connection; the pool opens another
                    pool.putconn(conn)

    def borrow_raw(self) -> BorrowedPgConnection:
        """One pooled connection for a raw-DataRow passthrough (REQ-1863): the passthrough drives
        the extended-query exchange on the connection's own socket and hands it back idle."""

        pool = self._require_pool()
        shield = request_deadline.shielded()
        with shield.lock:  # until the caller holds the release (the returned object)
            shield.settle()
            return self._borrow_raw(pool)

    def _borrow_raw(self, pool: "ConnectionPool[psycopg.Connection[Any]]") -> BorrowedPgConnection:
        from provisa.pgwire.pg_passthrough import BorrowedPgConnection

        conn = pool.getconn(timeout=_wait_s(self._ACQUIRE_TIMEOUT))

        def _release(discard: bool) -> None:
            shield = request_deadline.shielded()
            with shield.lock:  # a release section: not interrupted by the request's deadline
                shield.settle()
                if discard:
                    conn.close()  # putconn drops a closed connection and the pool opens a new one
                pool.putconn(conn)

        with self._raw_statements_lock:
            statements = self._raw_statements.setdefault(conn, {})
        return BorrowedPgConnection(
            fileno=conn.pgconn.socket,
            ssl_in_use=bool(conn.pgconn.ssl_in_use),
            cancel=conn.cancel,
            release=_release,
            statements=statements,
        )

    def _type_names(self, conn: psycopg.Connection[Any], oids: list[int]) -> list[str]:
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
            with conn.cursor() as cur:
                cur.execute(query.format(listed))
                found = {int(oid): name for oid, name in cur.fetchall()}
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
        with self._borrow() as conn, _in_session_zone(conn, exec_sql):
            with conn.cursor() as cur:
                with request_deadline.cancel_on_deadline(conn.cancel):
                    cur.execute(_q(exec_sql), args)
                    rows = self._fetched(cur)
                return self._result(conn, cur, rows)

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
        with self._borrow() as conn, conn.transaction():
            if read_only:
                conn.execute(_q("SET TRANSACTION READ ONLY"))
            if current_zone.get() is not None:
                _tell_zone(conn, statements[0][0])
            with conn.cursor() as cur:
                with request_deadline.cancel_on_deadline(conn.cancel):
                    rows: list[tuple] = []
                    for sql, params in statements:
                        cur.execute(_q(sql), params)
                        rows = self._fetched(cur)
                return self._result(conn, cur, rows)

    @staticmethod
    def _fetched(cur: psycopg.Cursor[Any]) -> list[tuple]:
        rows: list[tuple] = []
        if cur.description:
            # In chunks, not one fetchall(): converting a large result is a single C call the
            # request's deadline cannot end until it returns (REQ-1905, measured at 0.9-3.5 s for
            # 6M rows). Between chunks it can.
            while chunk := cur.fetchmany(_FETCH_CHUNK_ROWS):
                rows.extend(tuple(r) for r in chunk)
                request_deadline.check()
        return rows

    def _result(
        self, conn: psycopg.Connection[Any], cur: psycopg.Cursor[Any], rows: list[tuple]
    ) -> QueryResult:
        desc = cur.description or []
        columns = [d.name for d in desc]
        col_types = self._type_names(conn, [d.type_code for d in desc])
        # A statement with no result set (a data write without RETURNING) reports how many rows
        # it changed; the driver's count is the only place that is known.
        affected = cur.rowcount if cur.description is None and cur.rowcount >= 0 else None
        return QueryResult(
            rows=rows, column_names=columns, column_types=col_types, rowcount=affected
        )

    async def generated_columns(self, schema: str | None, table: str):  # REQ-2167
        from provisa.executor.drivers.base import GeneratedColumn

        found = await self.execute(BoundStatement(_GENERATED_COLUMNS, (schema, table), PYFORMAT))
        return tuple(GeneratedColumn(name, position) for name, position in found.rows)

    @property
    def supports_streaming(self) -> bool:  # REQ-1190
        # PgBouncer transaction-pool mode forbids the long-lived server-side cursor a stream needs, so
        # only a direct connection streams; a pgbouncer'd source materializes via execute().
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
        with self._borrow() as conn:
            with conn.cursor() as cur:
                with request_deadline.cancel_on_deadline(conn.cancel):
                    cur.execute(_q(exec_sql), args)

    # Async only for fetch_enum_registry's awaitable contract; queries synchronously in-thread.
    async def fetch_enums(self) -> dict[str, list[str]]:  # REQ-636
        from provisa.compiler.enum_detect import fetch_enum_registry

        with self._borrow() as conn:
            return await fetch_enum_registry(_RowFetcher(conn))

    # Async only as fetch_enums is; queries synchronously in-thread.
    async def fetch_source_enums(self) -> dict:  # REQ-2171
        from provisa.compiler.enum_detect import fetch_source_enums

        with self._borrow() as conn:
            return await fetch_source_enums(_RowFetcher(conn))

    # Async only for the DirectDriver awaitable contract; closes synchronously in-thread.
    async def close(self) -> None:
        pool, self._pool = self._pool, None
        if pool is not None:
            pool.close()

    @property
    def is_connected(self) -> bool:
        return self._pool is not None
