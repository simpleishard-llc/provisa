# Copyright (c) 2026 Kenneth Stott
# Canary: 54db22a2-65d6-47e1-a189-699b04b38b5b
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""PgFederationRuntime — the PostgreSQL engine's in-process federation runtime (REQ-904).

A single PostgreSQL connection is the engine. Each registered source is ATTACHed in place through the
(postgres, source_type) connector's SQL/MED DDL — postgres_fdw / sqlite_fdw import a foreign schema,
file_fdw defines a per-table foreign table — and then wrapped in a physical-named view so the compiled
``schema.table`` reference resolves unchanged. Non-attachable sources LAND into the materialization
store; for the pg engine the store is a PostgreSQL, so its cache/landed tables live in a schema the
engine reads directly. Conforms to the NativeEngineBackend runtime protocol: connection, run/run_sync,
attach_source, ensure_materialize_attached.
"""

from __future__ import annotations

import asyncio
import logging
import contextlib
import functools
import threading
import time
from datetime import datetime, timezone
from datetime import time as time_of_day
from decimal import Decimal
from collections.abc import Callable, Coroutine, Generator, Iterator, Mapping
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qsl, quote, urlencode, urlsplit, urlunsplit
from zoneinfo import ZoneInfo

import psycopg2
import psycopg2.errors
import psycopg2.extensions
import psycopg2.pool

from provisa.core import request_deadline, sync_pool
from provisa.core.pg_range import RANGE_TYPES
from provisa.core.pg_session import UNDO, taken_by
from provisa.core.schema_create import create_schema_on_cursor
from provisa.core.session_time_zone import carrying_zone, current_zone, told_as
from provisa.core.sync_pool import POOL_IDLE_S
from provisa.federation.attach_connection import (
    AttachedElsewhere,
    connection_mark,
    connection_marked,
    is_prods,
    mark_at,
    refuse_moved_on,
)
from provisa.federation.execution_auth import kept_write, write_held
from provisa.federation.file_locks import ReadersWriterGate
from provisa.federation.land_guard import LandGuard
import sqlglot.expressions as exp

from provisa.federation.pg_quoting import (
    comment_on_server_ddl,
    comment_on_view_ddl,
    drop_foreign_table_ddl,
    drop_server_ddl,
    move_server_ddl,
    fdw_server_ddl,
    fdw_user_mapping_ddl,
    import_foreign_schema_ddl,
    pg_create_schema,
    pg_ident,
    pg_table,
    server_analyze_sampling_ddl,
    server_fetch_size_ddl,
)
from provisa.federation.sql_nodes import (
    column,
    create_view,
    placeholders,
    schema as schema_node,
    select_all,
    table as table_node,
    table_function,
)
from provisa.executor.result import (
    ArrowStreamResult,
    QueryResult,
    ResultStream,
    StreamingQueryResult,
)
from provisa.federation.engine import build_pg_engine
from provisa.federation.psycopg2_reads import read_as_held
from provisa.federation.replica_decimals import resized, sizes_checked
from provisa.federation.runtime_support import _STREAM_BATCH_ROWS
from provisa.transpiler.metadata_server_forms import RAISE_FUNCTIONS_SQL, SERVER_FORM_RAISE
from provisa.transpiler.server_functions import (
    acts_on_its_server,
    may_be_the_databases,
    postgres_defines,
)
from provisa.transpiler.bind_style import PYFORMAT, Statement, factored_select
from provisa.transpiler.transpile import Lowered, written

if TYPE_CHECKING:
    from collections.abc import Sequence

    import pyarrow as pa

    from provisa.executor.drivers.base import DirectResultStream
    from provisa.executor.drivers.postgresql import PostgreSQLDriver
    from provisa.transpiler.bind_style import BoundStatement

_log = logging.getLogger(__name__)

# REQ-1895: run_sync/run_arrow/run_arrow_stream read-connection pool bounds — a fresh connection
# per call (TCP + auth handshake, no server-side generic-plan reuse across calls) was measured as
# the dominant per-query cost on the pg engine (perf-bench --engine pg). min=1 opens one connection
# at start and keeps it; max=10 is a sane fixed ceiling — no existing per-runtime tunable for this
# in the module to inherit from (store_writer.py's create_engine_from_url(pool_size=1) is the
# closest existing convention: a small fixed pool per store connection, not a config knob). Every
# connection opened for concurrent reads is kept when it is given back, up to the maximum, and one
# no read has used for _POOL_IDLE_S is closed, down to the minimum (the source drivers' bound,
# psycopg_pool's max_idle).
_POOL_MINCONN = 1
_POOL_MAXCONN = 10
_POOL_IDLE_S = POOL_IDLE_S  # the one bound every pool closes an unused connection at
# REQ-1882 (amended 2026-09-29): with every request on its own thread, more than _POOL_MAXCONN
# requests in one worker can want an engine connection at once. The maintainer's rule: the extra
# request WAITS for a free connection, it never fails with "pool exhausted". The wait is bounded by
# the pgwire request budget (server.py's .result(timeout=120) contract) so a leaked connection
# surfaces as a clear error instead of an indefinite hang.
_POOL_WAIT_S = 120.0
# How long removing a source's old attach waits for the statements still reading through it. Past
# it the removal fails, the source is refused by name, and its next read removes it.
_DROP_WAIT = "10s"


# psycopg2 reads dates in ISO form only, and sets it as it connects; RESET ALL undoes that.
# REQ-913: writer, a constant session statement.
_UNDO_PSYCOPG2 = (*UNDO, "SET DateStyle TO 'ISO'")


class _Wipe[E: Exception]:
    """REQ-1895: what a statement can leave on its session, undone before the connection's next user
    by those statements of ``undo`` the pool's server takes: learned from the first connection given
    back, and sent together from then on."""

    def __init__(
        self, pool: str, undo: tuple[str, ...], error: type[E], sqlstate: Callable[[E], str | None]
    ) -> None:
        self._pool = pool
        self._undo = undo
        self._error = error
        self._sqlstate = sqlstate
        self._taken: tuple[str, ...] | None = None
        self._learning = threading.Lock()

    def send(self, send: Callable[[str], object]) -> None:
        """Wipe the connection ``send`` sends a statement on. What it raises is the driver's."""
        if self._taken is None:
            with self._learning:
                if self._taken is None:
                    self._taken = taken_by(
                        self._pool, self._undo, send, self._error, self._sqlstate
                    )
                    return  # each was sent
        if self._taken:
            send("; ".join(self._taken))


def with_session_value(dsn: str, value: str) -> str:
    """``dsn`` with ``pg_clickhouse.session_settings`` at ``value`` in its startup options
    (REQ-986, ``pg_clickhouse_session``), which ``RESET ALL`` restores."""
    escaped = value.replace("\\", "\\\\").replace(" ", "\\ ")
    option = f"-c pg_clickhouse.session_settings={escaped}"
    if "://" in dsn:
        parts = urlsplit(dsn)
        query = parse_qsl(parts.query, keep_blank_values=True)
        held_options = [v for k, v in query if k == "options"]
        query = [(k, v) for k, v in query if k != "options"]
        query.append(("options", " ".join([*held_options, option])))
        # %20, not +, for a space: libpq decodes a URI's percent escapes and nothing else.
        return urlunsplit(parts._replace(query=urlencode(query, quote_via=quote)))
    held_options = psycopg2.extensions.parse_dsn(dsn).get("options")
    return psycopg2.extensions.make_dsn(
        dsn, options=option if held_options is None else f"{held_options} {option}"
    )


def _wiped(con: Any, wipe: _Wipe[psycopg2.Error]) -> bool:
    """Whether the psycopg2 connection ``con`` is open and now carries no session state."""
    if con.closed:
        return False
    try:
        con.rollback()  # nothing is sent when no transaction is open
        con.autocommit = True  # the wipe opens no transaction: one round trip
        cur = con.cursor()
        try:
            wipe.send(cur.execute)
        finally:
            cur.close()
        con.autocommit = False
    except psycopg2.Error as exc:
        _log.warning("closing an engine connection that could not be wiped: %s", exc)
        return False
    return True


class _IdleClosing:
    """The half of a pool that closes a connection unused for ``_POOL_IDLE_S`` while more than
    ``_least`` are open (REQ-1895). The pool is last in, first out, so ``_pool`` holds the
    connection idle the longest first. One timer runs at a time, set for that connection, and none
    while nothing is due to close. Every method but ``_close_idle`` is called with ``_lock`` held."""

    _lock: threading.Lock
    _pool: list[Any]
    _least: int
    _since: dict[int, float]  # id(connection) -> when it was given back
    _timer: threading.Timer | None = None

    def _opened(self) -> int:
        """How many connections are open, idle or checked out."""
        raise NotImplementedError

    def _forget(self, con: Any) -> None:
        """``con``, idle until now, leaves the pool to be closed."""

    def _set_timer(self) -> None:
        if self._timer is None and self._pool and self._opened() > self._least:
            due = self._since[id(self._pool[0])] + _POOL_IDLE_S - time.monotonic()
            self._timer = threading.Timer(max(due, 0.0), self._close_idle)
            self._timer.name = "pg-engine-pool-idle"
            self._timer.daemon = True
            self._timer.start()

    def _stop_timer(self) -> None:
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None

    def _close_idle(self) -> None:
        idle: list[Any] = []
        with self._lock:
            self._timer = None
            unused_since = time.monotonic() - _POOL_IDLE_S
            while (
                self._pool
                and self._opened() > self._least
                and self._since[id(self._pool[0])] <= unused_since
            ):
                con = self._pool.pop(0)
                del self._since[id(con)]
                self._forget(con)
                idle.append(con)
            self._set_timer()
        for con in idle:
            con.close()


class _WaitingThreadedPool(_IdleClosing, psycopg2.pool.ThreadedConnectionPool):
    """``ThreadedConnectionPool`` whose ``getconn`` blocks until a slot frees up, and which keeps
    every connection given back, wiped of its session state, until it has been idle too long.

    psycopg2's own pool raises ``PoolError("connection pool exhausted")`` the moment ``maxconn``
    connections are checked out. A bounded semaphore sized to ``maxconn`` gates checkout so the
    (maxconn+1)th caller waits instead; every ``putconn`` (including ``close=True`` discards)
    releases its slot. ``on_close`` is told of each connection the pool closes."""

    _used: dict[Any, Any]  # psycopg2's: the connections checked out, by key

    def __init__(
        self,
        minconn: int,
        maxconn: int,
        *args: Any,
        on_close: Callable[[Any], None] = lambda con: None,
        **kwargs: Any,
    ) -> None:
        super().__init__(minconn, maxconn, *args, **kwargs)
        self._least = minconn
        # psycopg2 reads minconn twice: how many to open at start (done), and how many idle
        # connections to keep, closing one given back past it.
        self.minconn = maxconn
        self._since = {id(con): time.monotonic() for con in self._pool}
        self._on_close = on_close
        self._wipe = _Wipe(
            "the engine's pool", _UNDO_PSYCOPG2, psycopg2.Error, lambda refused: refused.pgcode
        )
        self._slots = threading.BoundedSemaphore(maxconn)
        # REQ-986: the connections checked out when the startup options last changed (renew).
        self._stale: set[int] = set()

    def _opened(self) -> int:
        return len(self._pool) + len(self._used)

    def _forget(self, con: Any) -> None:
        self._on_close(con)

    def closeall(self) -> None:
        super().closeall()
        with self._lock:
            self._stop_timer()
            self._pool.clear()

    def renew(self, dsn: str) -> None:
        """Every connection from now on opens with ``dsn`` (REQ-986: its startup options): the idle
        ones close now, and each checked out closes when it is given back."""
        with self._lock:
            self._args = (dsn,)
            idle, self._pool = self._pool, []
            for con in idle:
                self._since.pop(id(con), None)
                self._forget(con)
            self._stale = {id(con) for con in self._used.values()}
            self._stop_timer()
        for con in idle:
            con.close()

    def getconn(self, key: Any = None) -> Any:
        # Taking a slot and its connection is one section the request's deadline does not
        # interrupt (REQ-1905): a raise between the two would lose the slot for good.
        # A wait the request's deadline ended is the request's timeout, one the pool's own limit
        # ended is the pool's error (REQ-1905): settled as it begins (sync_pool.Wait).
        wait = sync_pool.waits(_POOL_WAIT_S)
        shield = request_deadline.shielded()
        with shield.lock:
            shield.settle()
            if not self._slots.acquire(timeout=wait.s):
                raise wait.ended(
                    psycopg2.pool.PoolError(
                        f"no engine connection freed within {wait.named_s:.1f}s "
                        f"(all {self.maxconn} checked out)"
                    )
                )
            try:
                con = super().getconn(key)
                self._since.pop(id(con), None)  # one just opened was never idle
                return con
            except BaseException:
                self._slots.release()
                raise

    def putconn(self, conn: Any = None, key: Any = None, close: bool = False) -> None:
        shield = request_deadline.shielded()
        with shield.lock:
            shield.settle()
            keep = False
            stale = id(conn) in self._stale
            self._stale.discard(id(conn))
            try:
                keep = not close and not stale and _wiped(conn, self._wipe)
            finally:
                try:
                    if keep:
                        self._since[id(conn)] = time.monotonic()  # before it can be taken again
                    else:
                        self._forget(conn)
                    super().putconn(conn, key, close=not keep)
                    with self._lock:
                        self._set_timer()
                finally:
                    self._slots.release()


def _done[T](call: Coroutine[Any, Any, T]) -> T:
    """``call``'s answer: a method of ``PostgreSQLDriver`` that is async only for the driver
    contract and does its work synchronously in-thread (each says so), run to its end here,
    on whatever thread asks, with no event loop."""
    try:
        call.send(None)
    except StopIteration as done:
        return done.value
    call.close()
    raise RuntimeError("a PostgreSQL driver method waited on an event loop")


def _lowered_tree(statement: BoundStatement) -> exp.Expr:
    """The lowered tree ``statement`` was written from (REQ-913)."""
    tree = statement.lowered
    if tree is None:
        raise TypeError(
            "the PostgreSQL runtime runs a statement written from its lowered tree; this one was "
            "composed by a driver and has none"
        )
    return tree


def _psycopg2_args(
    statement: BoundStatement, wrap: Callable[[exp.Expr], exp.Expr] | None = None
) -> tuple[str] | tuple[str, list[object] | dict[str, object]]:
    """What psycopg2 runs ``statement`` with, ``wrap`` (a tree wrapper) applied first (REQ-913).

    The statement arrives written for the engine's own ``$N`` (the ADBC reader's binding).
    psycopg2's paramstyle is ``%(name)s`` and it has no notion of ``$N``, so a statement with
    values is written again from its lowered tree in psycopg2's pyformat style: each ``$N`` the
    named ``%(pN)s`` (bound by number however often it appears), and, because psycopg2 then
    %-formats the whole statement, each literal ``%`` doubled by the generator. A statement with
    no values and no wrapper runs as it was written."""
    if wrap is None and not statement.values:
        return (statement.text,)
    rewritten = Lowered(_lowered_tree(statement), "postgres").bound(
        PYFORMAT, statement.values, wrap=wrap
    )
    return rewritten.args(PYFORMAT)


def _described(tree: exp.Expr) -> exp.Expr:
    """``SELECT * FROM (tree) AS _provisa_describe WHERE FALSE`` (REQ-589): the planner emits a
    one-time false filter, so no row is produced and no input is scanned, while the portal's
    description still carries every column's name and type OID."""
    alias = exp.TableAlias(this=exp.to_identifier("_provisa_describe"))
    relation = exp.Subquery(this=Statement(this=tree), alias=alias)
    return exp.select(exp.Star()).from_(relation, copy=False).where(exp.false(), copy=False)


def _stated_bound(statement: BoundStatement) -> int | None:
    """The most rows ``statement`` can return, as its tree states it (REQ-913): its outermost
    LIMIT, a number or a bound value given here. None when it states none, or was written with no
    tree: such a read is streamed (REQ-1217)."""
    tree = statement.lowered
    limit = tree.args.get("limit") if isinstance(tree, exp.Query) else None
    if not isinstance(limit, exp.Limit):
        return None
    count = limit.expression
    if isinstance(count, exp.Parameter) and isinstance(count.this, exp.Literal):
        index = int(count.this.name) - 1
        value = statement.values[index] if 0 <= index < len(statement.values) else None
        return value if type(value) is int else None
    if isinstance(count, exp.Literal) and not count.is_string:
        return int(count.name)
    return None


def _of_one_row(statement: BoundStatement) -> bool:
    """Whether ``statement`` aggregates the whole of what it reads: an aggregate of its own in what
    it selects, and no GROUP BY, which PostgreSQL answers with one row at most. (A function there
    that returns a set may make more of it, which the lent read takes a batch at a time.)"""
    tree = statement.lowered
    if not isinstance(tree, exp.Select) or tree.args.get("group") is not None:
        return False
    # Neither a window's aggregate nor a subquery's makes one row of the rows read.
    return any(
        isinstance(node, exp.AggFunc)
        for selected in tree.expressions
        for node in selected.walk(prune=lambda n: isinstance(n, (exp.Window, exp.Query)))
        if not isinstance(node, (exp.Window, exp.Query))
    )


def _csv_to_stdout(tree: exp.Expr) -> exp.Expr:
    """``COPY (tree) TO STDOUT WITH (FORMAT csv, HEADER)`` (REQ-1195)."""
    return exp.Copy(
        this=exp.Subquery(this=Statement(this=tree)),
        kind=False,
        files=[exp.var("STDOUT")],
        params=[
            exp.CopyParameter(this=exp.var("FORMAT"), expression=exp.var("csv")),
            exp.CopyParameter(this=exp.var("HEADER")),
        ],
    )


# pg_type OID -> type name for the built-in types (their OIDs are fixed across every Postgres);
# any other OID is looked up in pg_type once and cached.
_PG_TYPE_NAMES: dict[int, str] = {
    16: "bool",
    17: "bytea",
    18: "char",
    19: "name",
    20: "int8",
    21: "int2",
    23: "int4",
    25: "text",
    26: "oid",
    114: "json",
    700: "float4",
    701: "float8",
    1007: "INTEGER[]",
    1009: "VARCHAR[]",
    1015: "VARCHAR[]",
    1042: "bpchar",
    1043: "varchar",
    1082: "date",
    1083: "time",
    1114: "timestamp",
    1184: "timestamptz",
    1186: "interval",
    1266: "timetz",
    1700: "numeric",
    2950: "uuid",
    3802: "jsonb",
}
_PG_TYPE_NAMES_LOCK = threading.Lock()


# REQ-1867, REQ-1222: what an answer the response cache does not keep is read by ADBC as, for each
# column type, so that its Arrow is what the rows every other read takes give (run_sync, read by
# psycopg2). The ADBC read's statement is written again with each column's form, in the database
# (bind_style.factored_select), and its batches stay ADBC's own.
#: The types ADBC reads as the rows do: no form.
_ADBC_AS_ROWS = frozenset(
    {
        16,  # bool
        17,  # bytea
        19,  # name
        20,  # int8
        25,  # text
        114,  # json, its text (psycopg2_reads._JSON_AS_TEXT)
        701,  # float8
        1042,  # bpchar
        1043,  # varchar
        1082,  # date
        1083,  # time
        1114,  # timestamp
        1184,  # timestamptz
        1186,  # interval
        3802,  # jsonb, its text
        # numeric: ADBC's exact text of it. The rows' Decimal is read exact where the column is
        # registered with a size and floating point where not, which only the plan knows
        # (Flight's _as_declared_arrow): a cast to floating point here would change a registered
        # decimal's digits past fifteen.
        1700,
    }
)
#: Types ADBC reads in a form of its own, each as the expression over ``{col}`` it reads as the
#: rows do. psycopg2 reads an integer of any width as Python's, which Arrow types 64-bit, and a
#: float4 by its shortest text.
# REQ-913: template, a constant cast per type, read once with its column.
_ADBC_FORMS: dict[int, str] = {
    21: "CAST({col} AS BIGINT)",  # int2
    23: "CAST({col} AS BIGINT)",  # int4
    26: "CAST({col} AS BIGINT)",  # oid
    700: "CAST(CAST({col} AS TEXT) AS DOUBLE PRECISION)",  # float4
    # timetz and the ranges are read by psycopg2 as PostgreSQL's text of them; ADBC gives their
    # wire bytes.
    1266: "CAST({col} AS TEXT)",
    # money: its number, a numeric's exact text here as 1700's; ADBC gives its cents.
    790: "CAST({col} AS NUMERIC)",
}
#: Any type psycopg2 has no reader of is read by it as PostgreSQL's text: a uuid, an inet, an enum,
#: a composite, an array of a type it does not read.
# REQ-913: template, a constant cast read once with its column.
_AS_TEXT = "CAST({col} AS TEXT)"
#: The types psycopg2 reads into a value of their own beyond psycopg2's global readers
#: (psycopg2_reads.read_as_held): the ranges as text, xml[], json[], jsonb[] and
#: interval[] as lists.
_RANGE_OIDS = frozenset(oid for r in RANGE_TYPES.values() for oid in (r.oid, r.multirange_oid))
_LISTS_READ_HERE = frozenset({143, 199, 3807, 1187})
#: The relation the ADBC read's cast select reads the statement from.
_ADBC_READ = "provisa_read"


class _AsRows:
    """A column no cast in the database reads as ADBC as the rows do: an array, which psycopg2
    reads as a list of as many dimensions as it has and ADBC as one, and any other type psycopg2
    reads into a value of its own that no form here names. The statement is read as rows."""


_ROWS = _AsRows()


def _adbc_form(oid: int) -> str | None | _AsRows:
    """What ADBC reads a column of type ``oid`` through: None (as it is), a form, or rows."""
    if oid in _ADBC_AS_ROWS:
        return None
    form = _ADBC_FORMS.get(oid)
    if form is not None:
        return form
    if oid in _RANGE_OIDS:
        return _AS_TEXT
    if oid in psycopg2.extensions.string_types or oid in _LISTS_READ_HERE:
        return _ROWS
    return _AS_TEXT


#: REQ-1867: the types whose value in the cast ADBC read is not the one psycopg2 reads of it, and
#: what each is read as: a numeric or a money ADBC's exact text of it, a timetz PostgreSQL's text.
_DECIMAL_OIDS = frozenset({1700, 790})
_TIME_OID = 1083
_TIMETZ_OID = 1266
#: ``24:00:00`` in microseconds, the last time PostgreSQL holds.
_END_OF_DAY = 86_400_000_000
_TIMESTAMPTZ_OID = 1184


def postgres_rows(data: Any, *, oids: list[int], zone: str) -> list[tuple]:  # noqa: ANN401 — a pyarrow Table or RecordBatch
    """The rows of the cast ADBC read (:meth:`PgFederationRuntime.run_arrow_read`), each value the
    one psycopg2 reads of the column (``run_sync``), so a response-cache hit on the read's batches
    answers a row protocol as that protocol's own miss (REQ-1867): a numeric the Decimal of its
    text, a timetz the time psycopg2 reads of its text, a timestamptz in ``zone`` (the session's
    TimeZone, which psycopg2 reads each value's offset in) at its offset there. Every other value
    is the IR value of its Arrow (``ir_arrow.column_values``): an int4 cast to BIGINT the int it
    was, an interval the IR interval."""
    from provisa.core.ir_arrow import column_values

    columns = [
        _times(column) if oid == _TIME_OID else _read_as_psycopg2(column_values(column), oid, zone)
        for column, oid in zip(data.columns, oids, strict=True)
    ]
    return list(zip(*columns, strict=True)) if columns else []


def _times(column: Any) -> list[Any]:  # noqa: ANN401 — a pyarrow Array or ChunkedArray
    """A time column's values as the rows read them: ``24:00:00``, which Arrow reads as midnight,
    its text (``psycopg2_reads.read_as_held``)."""
    import pyarrow as pa

    from provisa.core.ir_arrow import column_values

    stored = column.cast(pa.int64()).to_pylist()  # ADBC gives microseconds
    return [
        "24:00:00" if at == _END_OF_DAY else value
        for value, at in zip(column_values(column), stored, strict=True)
    ]


def _psycopg2_time(text: str) -> time_of_day | str:
    """A timetz's text as the rows read it (``psycopg2_reads.read_as_held``): its offset a
    ``datetime.timezone``, and ``24:00:00``, which Python's time does not hold, its text."""
    return text if text.startswith("24:") else time_of_day.fromisoformat(text)


def _read_as_psycopg2(values: list[Any], oid: int, zone: str) -> list[Any]:
    if oid in _DECIMAL_OIDS:
        return [None if v is None else Decimal(v) for v in values]
    if oid == _TIMETZ_OID:
        return [None if v is None else _psycopg2_time(v) for v in values]
    if oid == _TIMESTAMPTZ_OID:
        from provisa.core.ir_types import infinity_of

        there = ZoneInfo(zone)

        def at_offset(v: datetime) -> datetime:
            local = v.astimezone(there)
            offset = local.utcoffset()
            if offset is None:  # an aware datetime has an offset
                raise TypeError(f"no UTC offset of {local!r} in {zone}")
            return local.replace(tzinfo=timezone(offset))

        return [v if v is None or infinity_of(v) else at_offset(v) for v in values]
    return values


def _zoneinfo_zone(con: Any) -> str | None:
    """``con``'s TimeZone, where zoneinfo has its rules; None where it has not."""
    from zoneinfo import ZoneInfoNotFoundError

    with con.cursor() as cur:
        cur.execute("SHOW TimeZone")
        (zone,) = cur.fetchone()
    try:
        ZoneInfo(zone)
    except (ZoneInfoNotFoundError, ValueError):
        return None
    return zone


def _named_as(
    schema: Any, batches: Generator[Any, None, None], names: list[str]
) -> tuple[Any, Iterator[Any]]:
    """ADBC's ``(schema, batches)`` with its columns named ``names``, as the statement names them
    (the cast select names them ``c0``, ``c1`` ...), and without ADBC's own field metadata (its
    type name of a column), which no other read gives. The columns are ADBC's."""
    import pyarrow as pa

    named = pa.schema([pa.field(n, f.type, f.nullable) for n, f in zip(names, schema, strict=True)])

    def _batches() -> Iterator[Any]:
        try:
            for batch in batches:
                yield pa.RecordBatch.from_arrays(batch.columns, schema=named)
        finally:
            batches.close()

    return named, _batches()


def _pg_type_names(con: Any, oids: list[int]) -> list[str]:
    missing = [o for o in set(oids) if o not in _PG_TYPE_NAMES]
    if missing:
        cur = con.cursor()
        try:
            cur.execute("SELECT oid, typname FROM pg_type WHERE oid = ANY(%s)", (missing,))
            found = dict(cur.fetchall())
        finally:
            cur.close()
        unknown = [o for o in missing if o not in found]
        if unknown:
            raise RuntimeError(f"pg_type has no entry for result column type OID(s) {unknown}")
        with _PG_TYPE_NAMES_LOCK:
            _PG_TYPE_NAMES.update(found)
    return [_PG_TYPE_NAMES[o] for o in oids]


def _tell_zone(con: Any, sql: str, *, local: bool = True) -> None:
    """Put ``con``'s open transaction on the session's zone (REQ-2171). ``set_config(..., true)`` is
    SET LOCAL: it ends with the transaction, so a pooled connection goes back on its own zone. A
    read with no transaction of its own (``local`` false, :meth:`PgFederationRuntime._read_whole`)
    sets it for the session: the wipe that gives the connection back resets it (``RESET ALL``)."""
    zone = told_as(sql, lambda z: z.posix, "PostgreSQL")
    if zone is not None:
        with con.cursor() as cur:
            cur.execute("SELECT set_config('TimeZone', %s, %s)", (zone, local))


class _AdbcConnectionPool(_IdleClosing):
    """Minimal thread-safe bounded pool for ADBC connections (``run_arrow``/``run_arrow_stream``).

    Scoped per ``PgFederationRuntime`` instance — same reasoning as
    ``registered_tables_cache.py``'s per-instance cache: two unrelated runtime instances must never
    share pooled connections. ``psycopg2.pool`` only pools psycopg2 DBAPI connections; there is no
    equivalent built into ``adbc_driver_postgresql``, so this hand-rolled pool is used instead of
    adding a new pooling dependency (matches the "prefer what's already a dependency" constraint).

    No liveness probe on borrow: psycopg2's pool can cheaply read a connection's
    ``transaction_status`` before reuse (see ``run_sync``'s pool below); ADBC exposes no equivalent
    state check. A dead pooled connection therefore surfaces as a real ``execute()`` failure to the
    caller, who must call ``discard()`` (closes it, lets the pool create a fresh one on the next
    ``getconn()``) rather than this pool silently retrying or swallowing the error.

    Each connection is autocommit: ADBC's DB-API defaults to opening a transaction on a statement
    and keeping it until commit, so a read given back to the pool sat idle in that transaction,
    holding its lock on every table it read -- a session's ``DROP SCHEMA`` in this database then
    waited on the pooled connection (DELETE /data/cypher/session on the pg engine). Each is wiped
    of its session state when it is given back, and closed once idle too long."""

    def __init__(self, dsn: str, *, minconn: int, maxconn: int) -> None:
        from adbc_driver_postgresql import dbapi as adbc_pg

        self._connect = lambda: adbc_pg.connect(dsn, autocommit=True)
        self._adbc_connect = adbc_pg.connect
        # REQ-986: the connections checked out when the startup options last changed (renew).
        self._out: set[int] = set()
        self._stale: set[int] = set()
        self._error = adbc_pg.Error
        self._wipe = _Wipe(
            "the engine's Arrow pool", UNDO, adbc_pg.Error, lambda refused: refused.sqlstate
        )
        self._least = minconn
        self._maxconn = maxconn
        self._pool = [self._connect() for _ in range(minconn)]
        self._since = {id(con): time.monotonic() for con in self._pool}
        self._created = minconn
        self._lock = threading.Lock()
        self._not_empty = threading.Condition(self._lock)

    def _opened(self) -> int:
        return self._created

    def _forget(self, con: Any) -> None:
        del con
        self._created -= 1

    def _wiped(self, con: Any) -> bool:
        try:
            cur = con.cursor()
            try:
                # execute() prepares, and takes one command
                self._wipe.send(cur.executescript)
            finally:
                cur.close()
        except self._error as exc:
            _log.warning("closing an engine Arrow connection that could not be wiped: %s", exc)
            return False
        return True

    def getconn(self) -> Any:
        # A wait the request's deadline ended is the request's timeout, one the pool's own limit
        # ended is the pool's error (REQ-1905): settled as it begins (sync_pool.Wait).
        wait = sync_pool.waits(_POOL_WAIT_S)
        deadline = time.monotonic() + wait.s
        # One section the request's deadline does not interrupt (REQ-1905): a raise after a
        # connection left the pool, or was counted, and before the caller held it would lose it.
        shield = request_deadline.shielded()
        with shield.lock:
            shield.settle()
            with self._lock:
                while True:
                    if self._pool:
                        con = self._pool.pop()
                        del self._since[id(con)]
                        self._out.add(id(con))
                        return con
                    if self._created < self._maxconn:
                        self._created += 1
                        try:
                            con = self._connect()
                            self._out.add(id(con))
                            return con
                        except BaseException:
                            self._created -= 1
                            self._not_empty.notify()
                            raise
                    remaining = deadline - time.monotonic()
                    if remaining <= 0 or not self._not_empty.wait(remaining):
                        raise wait.ended(
                            RuntimeError(
                                f"no ADBC engine connection freed within {wait.named_s:.0f}s "
                                f"(all {self._maxconn} checked out)"
                            )
                        )

    def putconn(self, con: Any) -> None:
        shield = request_deadline.shielded()
        with shield.lock:
            shield.settle()
            with self._lock:
                stale = id(con) in self._stale
                self._stale.discard(id(con))
            wiped = False
            try:
                wiped = not stale and self._wiped(con)
            finally:
                if not wiped:
                    self.discard(con)
            if wiped:
                with self._lock:
                    self._out.discard(id(con))
                    self._pool.append(con)
                    self._since[id(con)] = time.monotonic()
                    self._set_timer()
                    self._not_empty.notify()

    def discard(self, con: Any) -> None:
        shield = request_deadline.shielded()
        with shield.lock:
            shield.settle()
            try:
                con.close()
            finally:
                with self._lock:
                    self._out.discard(id(con))
                    self._stale.discard(id(con))
                    self._created -= 1
                    self._not_empty.notify()

    def closeall(self) -> None:
        with self._lock:
            self._stop_timer()
            for con in self._pool:
                con.close()
            self._pool.clear()
            self._since.clear()

    def renew(self, dsn: str) -> None:
        """Every connection from now on opens with ``dsn`` (REQ-986: its startup options): the idle
        ones close now, and each checked out closes when it is given back. One section the
        request's deadline does not interrupt (REQ-1905), as ``discard``: a raise between the count
        and the close would lose a connection's place for good."""
        shield = request_deadline.shielded()
        with shield.lock:
            shield.settle()
            with self._lock:
                self._connect = lambda: self._adbc_connect(dsn, autocommit=True)
                idle, self._pool = self._pool, []
                for con in idle:
                    del self._since[id(con)]
                    self._created -= 1
                self._stale = set(self._out)
                self._stop_timer()
                self._not_empty.notify_all()
            for con in idle:
                con.close()


def _install_fuzzy_match(con: Any) -> bool:
    """Create fuzzystrmatch, whose ``levenshtein`` scores an entity's fuzzy candidates (REQ-2281
    MATCHING), and prove it runs; False, with the reason logged, where this Postgres cannot hold it
    -- a capability probe a fuzzy entity's refresh is refused by (``entities.runner``), never a
    narrowing to exact matching. The embedded Postgres bundle ships it
    (scripts/ci/build_pg_extensions.sh); any Postgres built with contrib holds it."""
    cur = con.cursor()
    try:
        cur.execute("CREATE EXTENSION IF NOT EXISTS fuzzystrmatch")
        cur.execute("SELECT levenshtein('kitten', 'sitting')")
        cur.fetchone()
    except psycopg2.Error as exc:
        _log.info(
            "the pg engine has no fuzzystrmatch, so scores no fuzzy entity: %s",
            str(exc).strip().splitlines()[0],
        )
        return False
    finally:
        cur.close()
    return True


def _install_vector(con: Any) -> bool:
    """Create pgvector and prove its cosine distance runs, as an engine statement names it; False,
    with the reason logged, where this Postgres cannot hold it -- a capability probe by which a
    text search (REQ-2282) is ranked through pgvector or by a plain array computation
    (``vector.similarity.lower``), whose answers are the same. The proof decides: an extension
    this role may not create, or that another worker is creating, may stand all the same."""
    said = []
    for statement in (
        "CREATE EXTENSION IF NOT EXISTS vector",
        "SELECT CAST(CAST(ARRAY[1.0] AS REAL[]) AS VECTOR(1)) <=> CAST('[1.0]' AS VECTOR(1))",
    ):
        cur = con.cursor()
        try:
            cur.execute(statement)
            proven = True
        except psycopg2.Error as exc:
            said.append(str(exc).strip().splitlines()[0])
            proven = False
        finally:
            cur.close()
    if not proven:
        _log.info("the pg engine has no pgvector, so ranks plain arrays: %s", "; ".join(said))
    return proven


def _install_fake_functions(con: Any) -> bool:
    """Create the fake functions (provisa.fakes.pg_functions) and prove they run; False, with the
    reason logged, where this Postgres cannot hold them -- a capability probe whose answer the
    engine refuses faked reads by (REQ-1494), never a silent substitute."""
    from provisa.fakes.pg_functions import FUNCTIONS_SQL

    cur = con.cursor()
    try:
        cur.execute("CREATE EXTENSION IF NOT EXISTS plpython3u")
        cur.execute(FUNCTIONS_SQL)
        cur.execute("SELECT provisa_digest_tag(0)")
        cur.fetchone()
    except psycopg2.Error as exc:
        _log.info("the pg engine does not compute fakes: %s", str(exc).strip().splitlines()[0])
        return False
    finally:
        cur.close()
    return True


def _install_raise_function(con: Any) -> None:
    """Create provisa_raise (REQ-2190: a catalog form, in a statement with no table). A role that
    may not does not stop the engine: only such a form needs it, PostgreSQL then refuses that
    statement by the function's name, and the reason is logged here. One already there, from another
    role or an engine starting beside this one, is the function."""
    cur = con.cursor()
    try:
        for statement in RAISE_FUNCTIONS_SQL:
            cur.execute(statement)
    except psycopg2.Error as exc:
        cur.execute("SELECT to_regprocedure(%s)", (f"{SERVER_FORM_RAISE}(text, text)",))
        if cur.fetchone()[0] is None:
            _log.warning(
                "the pg engine cannot answer a catalog form's error, %s does not exist: %s",
                SERVER_FORM_RAISE,
                str(exc).strip().splitlines()[0],
            )
    finally:
        cur.close()


def pg_fdw_fetch_size() -> int:
    """REQ-2404: the rows a postgres_fdw foreign server of this engine fetches a round trip, the
    operator setting ``engine.pg_fdw_fetch_size``. A value the setting refuses is raised, naming it."""
    from provisa.core import settings_registry

    return int(settings_registry.value("engine.pg_fdw_fetch_size"))


@contextlib.contextmanager
def _advisory_lock(cur: Any, key: str) -> Iterator[None]:
    """Hold the advisory lock ``key``. A transaction holds it until it ends; a connection with
    none holds it until the block does."""
    in_transaction = not cur.connection.autocommit
    cur.execute(
        "SELECT pg_advisory_xact_lock(hashtext(%s))"
        if in_transaction
        else "SELECT pg_advisory_lock(hashtext(%s))",
        (key,),
    )
    try:
        yield
    finally:
        if not in_transaction:
            cur.execute("SELECT pg_advisory_unlock(hashtext(%s))", (key,))


def _view_turn(schema: str, view: str) -> str:
    """The advisory lock the processes sharing the engine take turns on a live view by."""
    return f"provisa.live_view/{schema}.{view}"


def _drop_server(cur: Any, server: str) -> None:
    """Drop the foreign server ``server`` and everything over it, waiting at most
    :data:`_DROP_WAIT` for the statements reading through it."""
    in_transaction = not cur.connection.autocommit
    cur.execute("SELECT current_setting('lock_timeout')")
    before = cur.fetchone()[0]
    wait = "SELECT set_config('lock_timeout', %s, %s)"
    cur.execute(wait, (_DROP_WAIT, in_transaction))
    try:
        cur.execute(drop_server_ddl(server))
    except psycopg2.Error:
        if not in_transaction:  # a transaction's own setting ends with it
            cur.execute(wait, (before, in_transaction))
        raise
    cur.execute(wait, (before, in_transaction))


def _analyze(relation: exp.Expr) -> str:
    """``ANALYZE relation`` written for PostgreSQL (REQ-1900)."""
    return written(exp.Analyze(tables=[relation.copy()]), "postgres")


def pg_sql(node: exp.Expr) -> str:
    """``node`` written for PostgreSQL, where the engine's driver executes it (REQ-913)."""
    return node.sql("postgres")


def _insert_values(schema: str, table: str, names: list[str]) -> exp.Insert:
    """``INSERT INTO "schema"."table" ("a", ...) VALUES (%s, ...)``: one bound row."""
    values = exp.Values(expressions=[placeholders(len(names))])
    return exp.Insert(this=schema_node(pg_table(schema, table), names), expression=values)


def _bound_equal(names: list[str]) -> exp.Expr:
    """``"a" = %s AND "b" = %s ...``: each of ``names`` equal to a bound value."""
    return exp.and_(*(exp.EQ(this=column(n), expression=exp.Placeholder()) for n in names))


class PgFederationRuntime:  # REQ-825, REQ-840, REQ-904
    # Class-level default so _get_adbc_pool's `self._adbc_pool is None` check is well-defined even
    # for an instance built via __new__ without __init__ running (the Arrow-transport unit tests
    # build one this way, on purpose, to avoid opening a real psycopg2 connection for a read path
    # that must never touch it — see tests/unit/test_pg_arrow_transport.py's _runtime() docstring).
    # __init__ still sets its own instance attribute below; this is only the pre-__init__ default.
    _adbc_pool: "_AdbcConnectionPool | None" = None
    # One pool per runtime: without it, two first reads at once each opened one and lost the other.
    _adbc_pool_lock = threading.Lock()

    def __init__(self, *, engine_dsn: str, materialize_dsn: str | None = None) -> None:
        self._engine = build_pg_engine()
        self._con = psycopg2.connect(engine_dsn)
        self._con.autocommit = True
        self._engine_dsn = engine_dsn
        # REQ-986: what every engine connection opens with: the engine's DSN, with pg_clickhouse's
        # session settings in its startup options once an attached ClickHouse server needs its
        # query condition cache off (pg_clickhouse_session). The stance of each such server, by
        # its foreign server.
        self._session_dsn = engine_dsn
        self._clickhouse_stances: dict[str, Any] = {}
        # The materialization store for a Postgres engine is a Postgres — its own DB unless an external
        # store is configured. Landed/cached rows live in a schema this same connection reads.
        self._materialize_dsn = materialize_dsn
        self._raw_attached: set[str] = set()
        # REQ-1914: what attach_source made, by (source id, catalog): each foreign server with the
        # mark of its connection, and each live view with the mark it was made with
        # (release_source).
        self._servers: dict[tuple[str, str], dict[str, str]] = {}
        self._views: dict[tuple[str, str], dict[tuple[str, str], str]] = {}
        # Issue 254: the MotherDuck databases whose pg_duckdb sync this runtime saw settle.
        self._motherduck_settled: set[str] = set()
        # REQ-1867: in-place Databricks views — quoted live view name -> (source, iceberg_scan's
        # named arguments); re-pointed before every statement naming one (refresh_live_relations).
        self._dbx_relations: dict[str, tuple[Any, Mapping[str, object]]] = {}
        self._dbx_lock = threading.Lock()
        # REQ-1895: a governed write holds it to read while it is asked again on the connection it
        # has taken and while it runs; what moves an attach of this process holds it to write.
        self._attach_gate = ReadersWriterGate()
        # REQ-1922: the build of each other region's table this engine last imported.
        self._region_imports: dict[tuple[str, str, str], object] = {}
        self._raw_statements: dict[int, dict[str, Any]] = {}
        self._raw_statements_lock = threading.Lock()
        # REQ-1895: run_sync's read path borrows from this pool instead of opening a fresh
        # psycopg2 connection per call — scoped to THIS runtime instance (never a process-global
        # pool; see _AdbcConnectionPool's docstring for why).
        self._read_pool = _WaitingThreadedPool(
            _POOL_MINCONN, _POOL_MAXCONN, engine_dsn, on_close=self._forget_raw_statements
        )
        # REQ-2404: the read pool a one-statement read is lent a connection from, the compiled
        # adapter's kept reads too (lent_read): psycopg's, whose libpq the adapter runs on.
        # psycopg2 loads a libpq of its own, whose connections the adapter cannot use. Opened on
        # the first such read.
        self._lent: PostgreSQLDriver | None = None
        self._lent_lock = threading.Lock()
        # run_arrow/run_arrow_stream's ADBC pool — created lazily on first use since
        # adbc_driver_postgresql is an optional dependency, matching the existing lazy import in
        # run_arrow/run_arrow_stream below.
        self._adbc_pool: _AdbcConnectionPool | None = None
        # One store connection, so one write on it at a time (two lands interleaving on it was a
        # confirmed regression). A lock serializes it, and each write runs on the thread that asked
        # for it — a read-triggered land stays on its request's thread (REQ-1882), where a
        # one-worker pool took it off.
        self._land_guard = LandGuard("Postgres store connection")
        # REQ-1494: whether this Postgres computes fakes -- PL/Python installed with the fake
        # functions importing provisa. Where it cannot (no plpython3u, no superuser, a managed
        # Postgres), a statement reading a faked column is refused by the column's name.
        self.computes_fakes = _install_fake_functions(self._con)
        # REQ-2281: whether this Postgres scores fuzzy entity candidates (fuzzystrmatch).
        self.matches_fuzzy = _install_fuzzy_match(self._con)
        # REQ-2282: whether this Postgres ranks a text search's vectors through pgvector.
        self.holds_vectors = _install_vector(self._con)
        _install_raise_function(self._con)
        # REQ-1867: the TimeZone a read told no session zone runs in, which psycopg2 reads each
        # timestamptz's offset in (postgres_rows). None: a zone zoneinfo has no rules of (a POSIX
        # spelling), whose statements are read as rows (run_arrow_read).
        self._read_zone = _zoneinfo_zone(self._con)

    # -- source exposure -------------------------------------------------------

    def attach_source(self, source: Any) -> None:
        """Expose an ATTACH source at its physical ``schema.table`` via the engine's connector DDL."""
        entry = self._engine.resolve(source)  # picks the (postgres, source_type) connector
        details = entry.details
        cur = self._con.cursor()
        if "databricks_iceberg" in details:  # REQ-1867: read in place, re-pointed per query
            with self._dbx_lock:
                self._dbx_relations[self._live_view_name(source)] = (
                    source,
                    details["databricks_iceberg"],
                )
                self._point_databricks_view(source, details["databricks_iceberg"])
            return
        if "scan" in details:  # pg_duckdb reader (read_csv / read_parquet / iceberg_scan) — #244
            self._create_live_view(cur, source, self._scan_relation(details["scan"], source))
            return
        if "motherduck" in details:  # pg_duckdb's MotherDuck sync (issue 254)
            from provisa.federation import pg_motherduck

            budget = request_deadline.remaining()
            remote = pg_motherduck.attach(
                cur,
                details["motherduck"],
                source.id,
                source.schema_name,
                source.table_name,
                _POOL_WAIT_S if budget is None else min(_POOL_WAIT_S, budget),
                self._motherduck_settled,
            )
        elif "attach_ddl" in details:  # postgres_fdw / sqlite_fdw — import a foreign schema
            remote = table_node(details["local_schema"], source.table_name)
            # A connector that can import ONE table (postgres_fdw) is attached per table: the
            # foreign tables outlive this process, and a replica build imports one on its own
            # (replica_target.pg_statement_copy), so importing the whole schema again fails on the first table already
            # there. The others import the source's schema once.
            per_table = "server_ddl_for_copy" in details
            # Keyed by the foreign schema too: a source whose server has several schemas
            # (AskAmerica) imports each into its own, and two of them may hold one table name.
            attach_key = self._attach_key(source) + (
                f"{details['local_schema']}\x00{source.table_name}" if per_table else ""
            )
            if attach_key not in self._raw_attached:
                if per_table:
                    self._ensure_foreign_table(cur, details, source)
                else:
                    *server_ddl, import_ddl = details["attach_ddl"]
                    self._ensure_server(cur, details, source, server_ddl)
                    if details.get("condition_cache"):  # REQ-986: before anything reads it
                        self._condition_cache_off(cur, details["server"])
                    # An earlier process of this engine may have imported the schema.
                    if not self._exists(cur, details["local_schema"], source.table_name):
                        cur.execute(import_ddl)
                self._raw_attached.add(attach_key)
                # REQ-1900: `IMPORT FOREIGN SCHEMA` creates the foreign table with NO statistics —
                # postgres_fdw/clickhouse_fdw/mongodb_wrapper foreign tables are never touched by
                # autovacuum, so pg_statistic stays empty until something explicitly ANALYZEs them.
                # Confirmed live: a real 3-way federated join (up to 1M matching rows per side)
                # planned against the FDW's placeholder default estimate (`rows=1000`/`rows=1`, not
                # real data) chose a hash join sized for that tiny estimate, spilled to disk
                # repeatedly under the ACTUAL row count, and ran 13+ minutes for what should be a
                # few seconds — root-caused by comparing EXPLAIN VERBOSE's default estimate against
                # the query's own literal BETWEEN range. ANALYZE here, once per source at attach
                # time, gives the planner real cardinality/selectivity before any query ever runs
                # against it.
                #
                # This must stay INSIDE the `attach_key not in self._raw_attached` guard above (it
                # previously ran unconditionally on every call): confirmed live, an un-guarded
                # ANALYZE against a large ClickHouse-backed foreign table (order_events) took
                # >120s EVERY SINGLE CALL, not just the first — including calls made long after
                # the table's statistics were already current, turning a one-time cold-attach cost
                # into a permanent per-query tax and masking as an indefinite hang once REQ-1882's
                # shared-loop fix moved it off the main thread (it stopped blocking OTHER
                # concurrent requests, but this query's own call still paid the full re-ANALYZE
                # cost every time).
                #
                # A code host's foreign table is the exception (PgCodeHostConnector's
                # never_analyzed): the host refuses the storage function ANALYZE asks it.
                if not details.get("never_analyzed"):
                    cur.execute(_analyze(remote))
        elif (
            "server_ddl" in details
        ):  # file_fdw (csv) — per-table foreign table from column metadata
            first_attach = self._attach_key(source) not in self._raw_attached
            if first_attach:
                self._ensure_server(cur, details, source, details["server_ddl"])
                self._raw_attached.add(self._attach_key(source))
            cols = ", ".join(f"{pg_ident(n)} {t}" for n, t in source.columns)
            foreign_name = f"{details['server']}__{source.table_name}"
            ft = pg_ident(foreign_name)
            # REQ-913: writer, SQLGlot reads CREATE FOREIGN TABLE only as a command; names pg_ident.
            cur.execute(
                f"CREATE FOREIGN TABLE IF NOT EXISTS {ft} ({cols}) "
                f"SERVER {pg_ident(details['server'])} {details['table_options']}"
            )
            remote = table_node(foreign_name)
            if first_attach:
                cur.execute(_analyze(remote))  # REQ-1900: see the postgres_fdw branch's comment
        else:
            raise KeyError(f"pg connector for {source.type.value!r} has no attach/server DDL")
        self._create_live_view(cur, source, remote)

    @staticmethod
    def _attach_key(source: Any) -> str:
        """What every ``_raw_attached`` key of ``source`` starts with: each environment attaches a
        source under a catalog name of its own (REQ-1529)."""
        return f"{source.id}\x00{source.catalog}\x00"

    @staticmethod
    def _exists(cur: Any, schema: str, table: str) -> bool:
        cur.execute("SELECT to_regclass(%s)", (pg_ident(schema, table),))
        row = cur.fetchone()
        assert row is not None  # a scalar function: always exactly one row
        return row[0] is not None

    @staticmethod
    def _server_mark(cur: Any, server: str) -> tuple[bool, str | None]:
        """Whether the foreign server ``server`` is there, and the connection mark it carries."""
        cur.execute(
            "SELECT obj_description(oid, 'pg_foreign_server') FROM pg_foreign_server "
            "WHERE srvname = %s",
            (server,),
        )
        row = cur.fetchone()
        return (False, None) if row is None else (True, row[0])

    def _ensure_server(self, cur: Any, details: dict, source: Any, ddl: list[str]) -> None:
        """REQ-1914: the foreign server ``ddl`` makes for ``source``, made of its connection. A
        server outlives the process that made it, and the DDL makes only what is not there: one
        made of another connection is dropped first, with what was imported through it. Each
        carries its connection's mark; one with none was made before they did, of an unknown
        connection. One step across processes, under an advisory lock on the server: whether this
        worker's connection is the source's still is asked inside it, as another worker may have
        pointed the server on while this one waited.

        A source served by a server of this process's own (``details["endpoint"]``) is marked with
        where it listens too: one left by a process that has gone listens nowhere now, or there is
        another source's. It is pointed here once in each process, not each time two that run
        together find each other's."""
        server, mark = details["server"], connection_mark(source)
        marked = mark_at(mark, details.get("endpoint"))
        made = self._servers.setdefault((source.id, source.catalog), {})
        rows = pg_fdw_fetch_size()  # a refused value stops the attach before any change
        # REQ-1895: a server this process drops or points on is not moved under a governed write.
        with self._attach_gate.write(), _advisory_lock(cur, f"provisa.foreign_server/{server}"):
            refuse_moved_on(source.id)
            there, held = self._server_mark(cur, server)
            ours = held is not None and connection_marked(held) == mark
            if there and not ours:
                if is_prods(source.catalog):
                    raise AttachedElsewhere(source.id)
                _drop_server(cur, server)
            for statement in ddl:
                cur.execute(statement)
            self._hold_fetch_size(cur, server, rows)
            if "analyze_sampling" in details:  # REQ-2488: a type that refuses TABLESAMPLE
                self._hold_analyze_sampling(cur, server, details["analyze_sampling"])
            if ours and held != marked and server not in made:
                host, _, port = details["endpoint"].rpartition(":")
                cur.execute(move_server_ddl(server, host, port))
                held = None
            if held is None or not ours:
                cur.execute(comment_on_server_ddl(server, marked))
            made[server] = mark

    @contextlib.contextmanager
    def _write_held(self, ask: Callable[[], None] | None) -> Iterator[None]:
        """REQ-1895: the block a statement runs in once it has taken its pooled connection. A
        governed write (``ask``, :func:`kept_write`) is asked again here, after its wait for the
        connection, and no attach of this process moves until the block ends. A read holds
        nothing: it is asked at the head of its answer."""
        with write_held(self._attach_gate, ask):
            yield

    @staticmethod
    def _hold_fetch_size(cur: Any, server: str, rows: int) -> None:
        """REQ-2404: a postgres_fdw server fetches ``rows`` a round trip. One made before, or with
        another size, is altered; a server of any other wrapper is left as it is."""
        cur.execute(
            "SELECT w.fdwname, s.srvoptions FROM pg_foreign_server s "
            "JOIN pg_foreign_data_wrapper w ON w.oid = s.srvfdw WHERE s.srvname = %s",
            (server,),
        )
        row = cur.fetchone()
        assert row is not None  # made just before, under the server's lock
        wrapper, options = row
        if wrapper != "postgres_fdw":
            return
        held = dict(opt.split("=", 1) for opt in options or ())
        if held.get("fetch_size") != str(rows):
            cur.execute(server_fetch_size_ddl(server, rows, "fetch_size" in held))

    @staticmethod
    def _hold_analyze_sampling(cur: Any, server: str, sampling: str) -> None:
        """REQ-2488: a postgres_fdw server samples its remote tables for ANALYZE by ``sampling``,
        which its connector asks for where the remote refuses TABLESAMPLE (YugabyteDB). Before
        PostgreSQL 16 postgres_fdw has no such option and reads a foreign table whole to ANALYZE
        it, never with TABLESAMPLE, so there is nothing to set."""
        cur.execute("SELECT current_setting('server_version_num')::int")
        row = cur.fetchone()
        assert row is not None  # current_setting always answers
        if row[0] < 160000:
            return
        cur.execute(
            "SELECT w.fdwname, s.srvoptions FROM pg_foreign_server s "
            "JOIN pg_foreign_data_wrapper w ON w.oid = s.srvfdw WHERE s.srvname = %s",
            (server,),
        )
        found = cur.fetchone()
        assert found is not None  # made just before, under the server's lock
        held = dict(opt.split("=", 1) for opt in found[1] or ())
        if held.get("analyze_sampling") != sampling:
            cur.execute(server_analyze_sampling_ddl(server, sampling, "analyze_sampling" in held))

    def release_source(self, source_id: str, catalog: str) -> None:
        """REQ-1914: remove what this process attached for ``source_id`` under ``catalog``, whose
        connection has changed. A server another process has made again since, of the new
        connection, stands. Not while a governed write runs (``_write_held``)."""
        with self._attach_gate.write():
            self._release_source(source_id, catalog)

    def _release_source(self, source_id: str, catalog: str) -> None:
        key = (source_id, catalog)
        # A connection of its own: a drop waits for the statements reading through the server.
        con = self.open_engine_connection()
        try:
            cur = con.cursor()
            cur.execute("SELECT set_config('lock_timeout', %s, false)", (_DROP_WAIT,))
            made_again = False
            for server, mark in self._servers.get(key, {}).items():
                with _advisory_lock(cur, f"provisa.foreign_server/{server}"):
                    there, held = self._server_mark(cur, server)
                    if there and held is not None and connection_marked(held) == mark:
                        _drop_server(cur, server)
                    elif there:
                        made_again = True
            if not made_again:
                for (schema, view), mark in sorted(self._views.get(key, {}).items()):
                    # One another process has made again since, of the new connection, stands.
                    with _advisory_lock(cur, _view_turn(schema, view)):
                        if self._view_mark(cur, schema, view) == mark:
                            self._drop_view(cur, schema, view)
        finally:
            con.close()
        self._servers.pop(key, None)
        self._views.pop(key, None)
        mine = f"{source_id}\x00{catalog}\x00"
        self._raw_attached = {k for k in self._raw_attached if not k.startswith(mine)}
        with self._dbx_lock:
            for name in [n for n, (s, _) in self._dbx_relations.items() if self._is(s, key)]:
                del self._dbx_relations[name]

    def drop_source(self, source_id: str) -> None:
        """Remove everything this process attached for the deleted source ``source_id``."""
        for held_by, catalog in {*self._servers, *self._views}:
            if held_by == source_id:
                self.release_source(source_id, catalog)

    @staticmethod
    def _is(source: Any, key: tuple[str, str]) -> bool:
        return (source.id, source.catalog) == key

    @staticmethod
    def _view_mark(cur: Any, schema: str, view: str) -> str | None:
        """The connection mark the view ``schema.view`` carries; None when there is none."""
        cur.execute(
            "SELECT obj_description(to_regclass(%s), 'pg_class')", (pg_ident(schema, view),)
        )
        row = cur.fetchone()
        return None if row is None else row[0]

    @staticmethod
    def _drop_view(cur: Any, schema: str, view: str) -> None:
        from provisa.federation.replica_guard import pg_relation_kind

        found = pg_relation_kind(cur, schema, view)
        if found is not None and found[1] == "v":
            cur.execute(f"DROP VIEW {pg_ident(schema, view)}")

    def _create_live_view(self, cur: Any, source: Any, remote: exp.Expr) -> None:
        """Expose ``remote`` (a relation expression) as the source's live view, at the name the
        engine route's physical SQL reads."""
        # REQ-1730: the ENGINE route's own physical SQL, on this catalog-incapable engine, folds
        # catalog.schema into one schema segment (catalog_folded_into_schema, provisa/compiler/
        # sql_rewrite.py) — "{source_to_catalog(source_id)}_{schema_name}" — because two sources
        # whose registered tables share a bare schema_name (e.g. two elasticsearch-type sources
        # both reporting "default") would otherwise collide once the catalog segment vanished.
        # This view must live under that SAME folded name, not the source's bare native
        # schema_name, or the query asks for a schema this attach never created. Confirmed live:
        # federated_join under PROVISA_ENGINE=pg failed 100% of calls with `relation
        # "bench_postgresql_public.orders" does not exist` — the two sides had never been
        # reconciled to the same convention.
        from provisa.compiler.naming import live_view_schema

        # REQ-1266/1529: under the source's own catalog name (``source.catalog``), the one the
        # compiler emits — it carries the org and the environment.
        folded_schema = live_view_schema(source.catalog, source.schema_name)
        # REQ-1912: this name belongs to the live attach alone. A replica lives in the replicas
        # schema under its own name, so nothing Provisa writes ever stands here — and the live
        # view is never created in a schema Provisa writes. Anything other than a view at this
        # name is not ours to replace.
        from provisa.federation.replica_guard import refuse_live_in_write_surface

        refuse_live_in_write_surface(folded_schema, source.table_name)
        create_schema_on_cursor(cur, folded_schema)
        # REQ-1914: the view is every process's. Whether this one's connection is the source's
        # still is asked in the view's own turn, which the statement replacing it is made in, and
        # a release of another process takes the same turn.
        with _advisory_lock(cur, _view_turn(folded_schema, source.table_name)):
            refuse_moved_on(source.id)
            self._replace_live_view(cur, source, remote, folded_schema)

    def _replace_live_view(
        self, cur: Any, source: Any, remote: exp.Expr, folded_schema: str
    ) -> None:
        """:meth:`_create_live_view` once in the view's turn."""
        from provisa.federation.replica_guard import (
            ReplicaTargetError,
            pg_kind_name,
            pg_relation_kind,
        )

        found = pg_relation_kind(cur, folded_schema, source.table_name)
        if found is not None and found[1] != "v":
            raise ReplicaTargetError(
                pg_ident(folded_schema, source.table_name),
                pg_kind_name(found[1]),
                "create the live view at",
            )
        # REQ-1914: the view carries its connection's mark, for the sources read with no server of
        # their own (a scan): an environment never points prod's view at its own source.
        mark = connection_mark(source)
        if found is not None and is_prods(source.catalog):
            cur.execute("SELECT obj_description(%s::oid, 'pg_class')", (found[0],))
            row = cur.fetchone()
            if row is not None and row[0] != mark:
                raise AttachedElsewhere(source.id)
        target = table_node(folded_schema, source.table_name)
        create = written(create_view(target, select_all(remote), replace=True), "postgres")
        try:
            cur.execute(create)
        except psycopg2.errors.InvalidTableDefinition:
            # The table read now has other columns than the one the view was made over.
            self._drop_view(cur, folded_schema, source.table_name)
            cur.execute(create)
        cur.execute(comment_on_view_ddl(folded_schema, source.table_name, mark))
        self._views.setdefault((source.id, source.catalog), {})[
            (folded_schema, source.table_name)
        ] = mark

    def _live_view_name(self, source: Any) -> str:
        """The live view's quoted ``"schema"."table"``, as the engine route's SQL names it."""
        from provisa.compiler.naming import live_view_schema

        return pg_ident(live_view_schema(source.catalog, source.schema_name), source.table_name)

    @staticmethod
    def _scan_relation(scan: exp.Expr, source: Any) -> exp.Subquery:
        """A pg_duckdb reader (``scan``, a table function node) as a relation with the registered
        table's named, typed columns: ``(SELECT CAST(r['name'] AS type) AS "name", ... FROM scan
        AS r) AS _scan``. A DuckDB table function exposes its columns through ``r['name']`` only
        (#244)."""
        if not source.columns:
            raise ValueError(
                f"source {source.id!r} table {source.table_name!r}: a pg_duckdb scan needs the "
                "table's registered columns"
            )
        reader = exp.column("r")
        items = [
            exp.alias_(
                exp.Cast(
                    this=exp.Bracket(this=reader.copy(), expressions=[exp.Literal.string(name)]),
                    to=exp.DataType.build(data_type, dialect="postgres", udt=True),
                ),
                exp.to_identifier(name, quoted=True),
            )
            for name, data_type in source.columns
        ]
        read = exp.Table(this=scan, alias=exp.TableAlias(this=exp.to_identifier("r")))
        return exp.Subquery(
            this=exp.select(*items).from_(read, copy=False),
            alias=exp.TableAlias(this=exp.to_identifier("_scan")),
        )

    def _point_databricks_view(self, source: Any, scan_args: Mapping[str, object]) -> None:
        """REQ-1867: resolve the Databricks table's current metadata pointer and the storage
        credentials Unity Catalog vends for it, store the credentials as pg_duckdb secrets (a
        ``duckdb`` foreign server per storage prefix, its secret parts in the user mapping), and
        re-point the live view. Called with ``_dbx_lock`` held."""
        from provisa.federation.databricks_iceberg_resolver import (
            resolve_databricks_iceberg_table,
            s3_secret_options,
        )

        table = resolve_databricks_iceberg_table(source)
        cur = self._con.cursor()
        for i, credential in enumerate(table.credentials):
            options = s3_secret_options(credential)
            server = f"_dbx_{source.id}_{i}"
            cur.execute(fdw_server_ddl(server, "duckdb", server_type="s3"))
            self._set_server_options(
                cur,
                server,
                {k.lower(): v for k, v in options.items() if k in ("SCOPE", "REGION")},
            )
            cur.execute(fdw_user_mapping_ddl(server))
            self._set_user_mapping(
                cur,
                server,
                {
                    k.lower(): v
                    for k, v in options.items()
                    if k in ("KEY_ID", "SECRET", "SESSION_TOKEN")
                },
            )
        scan = table_function("iceberg_scan", table.metadata_location, scan_args)
        self._create_live_view(cur, source, self._scan_relation(scan, source))

    def refresh_live_relations(self, sql: str) -> None:
        """REQ-1867: before a statement runs, re-point every in-place Databricks view it names at
        the table's current snapshot with fresh credentials. Matching is textual on the view's
        name: a false positive costs one extra Unity Catalog round-trip."""
        with self._dbx_lock:
            if not self._dbx_relations:
                return
            lowered = sql.lower()
            for name, (source, scan_args) in self._dbx_relations.items():
                if name.lower() in lowered:
                    self._point_databricks_view(source, scan_args)

    def detach_source(self, source: Any) -> None:
        """Remove the live view of ``source``'s table (dropped AS a view, on the catalog's word
        that it is one). Called when the table's reads move to its replica (REQ-1912): no query
        can then read the source through this engine. The foreign table in the connector's own
        schema stays — the engine-side replica build copies from it."""
        from provisa.compiler.naming import live_view_schema

        folded_schema = live_view_schema(source.catalog, source.schema_name)
        with self._dbx_lock:
            self._dbx_relations.pop(self._live_view_name(source), None)
        self._drop_view(self._con.cursor(), folded_schema, source.table_name)

    # -- replicas ---------------------------------------------------------------

    def _existing_columns(self, cur: Any, schema: str, table: str) -> list[str]:
        cur.execute(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_schema = %s AND table_name = %s ORDER BY ordinal_position",
            (schema, table),
        )
        return [r[0] for r in cur.fetchall()]

    def _resized(
        self, cur: Any, schema: str, table: str, columns: list[tuple[str, str]]
    ) -> list[str]:
        """The decimals of ``columns`` the standing table holds at another size, or at none
        (REQ-826)."""
        if not sizes_checked(columns):
            return []
        cur.execute(
            "SELECT column_name, numeric_precision, numeric_scale FROM information_schema.columns "
            "WHERE table_schema = %s AND table_name = %s AND data_type = 'numeric'",
            (schema, table),
        )
        standing = {name: None if p is None else (p, s) for name, p, s in cur.fetchall()}
        return resized(standing, columns, "postgresql")

    def _existing_pk(self, cur: Any, schema: str, table: str) -> list[str]:
        cur.execute(
            """
            SELECT a.attname
            FROM pg_index i
            JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = ANY(i.indkey)
            WHERE i.indrelid = %s::regclass AND i.indisprimary
            """,
            (pg_ident(schema, table),),
        )
        return [r[0] for r in cur.fetchall()]

    def _create_table_ddl(
        self, schema: str, table: str, columns: list[tuple[str, str]], pk_columns: list[str]
    ) -> str:
        from provisa.core.ir_types import to_physical

        pk = set(pk_columns)
        col_defs = [
            f"{pg_ident(name)} {to_physical(sql_type, 'postgresql')}" for name, sql_type in columns
        ]
        if pk:
            col_defs.append(f"PRIMARY KEY ({', '.join(pg_ident(c) for c in pk)})")
        return f"CREATE TABLE {pg_ident(schema, table)} ({', '.join(col_defs)})"

    async def reconcile_replica(
        self,
        *,
        schema: str,
        table: str,
        columns: list[tuple[str, str]],
        pk_columns: list[str] | None = None,
    ) -> str:
        """``_reconcile_replica`` on the caller's own thread with the connection held, as
        ``land_table`` runs (``NativeEngineBackend.reconcile_landed_tables`` awaits this for every
        native runtime)."""
        return await self._land_guard.run(
            lambda: self._reconcile_replica(schema, table, columns, pk_columns=pk_columns)
        )

    def _reconcile_replica(
        self,
        schema: str,
        table: str,
        columns: list[tuple[str, str]],
        *,
        pk_columns: list[str] | None = None,
    ) -> str:
        """Eager reconcile (boot/registration, REQ-846/REQ-1651): converge the replica
        ``schema.table`` to ``columns`` + ``pk_columns`` (DDL only, no rows — the refresh's job is
        ``land_table``). Returns ``created`` | ``kept`` | ``recreated`` (drift = column set/order,
        PK mismatch, or a decimal held at another size (REQ-826)).

        ``schema`` is the replicas schema (REQ-1912), which holds only replicas: the source's
        live view lives under its own folded schema and is never touched from here."""
        from provisa.federation.replica_guard import (
            require_pg_replica_table,
            require_replicas_schema,
        )

        require_replicas_schema(schema, table, action="reconcile the replica at")
        want_cols = [name for name, _ in columns]
        want_pk = list(pk_columns or ())
        cur = self._con.cursor()
        create_schema_on_cursor(cur, schema)
        if not require_pg_replica_table(cur, schema, table, action="reconcile the replica at"):
            cur.execute(self._create_table_ddl(schema, table, columns, want_pk))
            return "created"
        have_cols = self._existing_columns(cur, schema, table)
        have_pk = self._existing_pk(cur, schema, table)
        if (
            have_cols == want_cols
            and sorted(have_pk) in (sorted(want_pk), [])
            and not self._resized(cur, schema, table, columns)
        ):
            # A replica is built with no key and keyed once it has landed (REQ-2015): one with
            # the columns and no key yet is a landed replica, never one to empty.
            return "kept"
        cur.execute(f"DROP TABLE {pg_ident(schema, table)}")
        cur.execute(self._create_table_ddl(schema, table, columns, want_pk))
        return "recreated"

    def _ensure_table(
        self,
        cur: Any,
        schema: str,
        table: str,
        columns: list[tuple[str, str]],
        pk_columns: list[str],
    ) -> None:
        """Create the replica table when nothing stands at its name; proceed only when what stands
        there is an ordinary table. A view or a foreign table raises ``ReplicaTargetError`` — every
        write a caller issues after this would otherwise go through it into the source.

        The schema is created with it, as the replica reconcile creates its own: the engine's store
        holds an org's ``_mv_cache`` schema only once something writes there, and a store of the
        engine's own (not the control plane's database) is given none at boot."""
        from provisa.federation.replica_guard import require_pg_replica_table

        create_schema_on_cursor(cur, schema)
        if not require_pg_replica_table(cur, schema, table, action="write the replica"):
            cur.execute(self._create_table_ddl(schema, table, columns, pk_columns))

    async def landed_table_exists(self, *, schema: str, table: str) -> bool:
        """Whether ``schema.table`` of THIS engine's own store exists, from its catalog
        (``information_schema.tables``). Absent is False; a catalog that cannot be read
        raises."""

        def _run() -> bool:
            cur = self._con.cursor()
            try:
                cur.execute(
                    "SELECT 1 FROM information_schema.tables "
                    "WHERE table_schema = %s AND table_name = %s",
                    (schema, table),
                )
                return cur.fetchone() is not None
            finally:
                cur.close()

        return await self._land_guard.run(_run)

    async def land_table(
        self,
        *,
        schema: str,
        table: str,
        columns: list[tuple[str, str]],
        rows: list[dict],
        change_signal: str = "ttl",
        watermark_column: str | None = None,
        pk_columns: list[str] | None = None,
        match_floor: float = 0.0,
        shape: str | None = None,
    ) -> str:
        """Land ``rows`` into ``schema.table`` of THIS engine's own store (REQ-1730) — create-if-
        absent only (drift is ``reconcile_replica``'s job), then REPLACE (delete+insert) or
        APPEND (insert, or upsert-by-key via Postgres's native ``ON CONFLICT`` when ``pk_columns``
        is given).

        Was a plain (non-``async``) ``def`` awaited unconditionally by
        ``NativeEngineBackend.land_source_table`` (``await runtime.land_table(...)``) — every call
        crashed with ``TypeError: object str can't be used in 'await' expression`` the moment a
        Postgres-store land fired (TTL background refresh or a query's own read-triggered stale
        materialize, REQ-1661). Now ``async``, on a PRIVATE cursor, on the caller's own thread with
        the connection held (``LandGuard``, REQ-1882)."""
        from provisa.core.change_signal import APPEND, CDC, REPLACE, select_landing_shape

        del match_floor
        pk = list(pk_columns or ())
        landing_shape = shape or select_landing_shape(change_signal, watermark_column)
        names = [name for name, _ in columns]

        def _run() -> str:
            cur = self._con.cursor()
            try:
                self._ensure_table(cur, schema, table, columns, pk)
                if landing_shape == REPLACE:
                    cur.execute(pg_sql(exp.delete(pg_table(schema, table))))
                    self._insert_rows(cur, schema, table, names, rows)
                elif landing_shape == APPEND:
                    if pk:
                        self._upsert_rows(cur, schema, table, names, pk, rows)
                    else:
                        self._insert_rows(cur, schema, table, names, rows)
                elif landing_shape == CDC:
                    if not pk:
                        raise ValueError(
                            f"CDC land into {schema}.{table} requires primary key columns"
                        )
                    self._upsert_rows(cur, schema, table, names, pk, rows)
                else:
                    raise ValueError(f"unhandled landing shape {landing_shape!r}")
                return f"{schema}.{table}"
            finally:
                cur.close()

        return await self._land_guard.run(_run)

    async def append_arrow(
        self,
        *,
        schema: str,
        table: str,
        columns: Sequence[tuple[str, str]],
        batch: pa.RecordBatch,
    ) -> None:  # REQ-990, REQ-2404
        """Append ``batch`` to this engine's own table ``schema.table`` through one COPY."""
        del columns
        from provisa.federation.arrow_append import copy_statement, csv_rows

        def _run() -> None:
            rows = csv_rows(batch)
            with self._con.cursor() as cur:
                cur.copy_expert(copy_statement(schema, table, batch.schema.names), rows)

        await self._land_guard.run(_run)

    def _insert_rows(
        self, cur: Any, schema: str, table: str, names: list[str], rows: list[dict]
    ) -> None:
        if not rows:
            return
        values = [tuple(r.get(n) for n in names) for r in rows]
        cur.executemany(pg_sql(_insert_values(schema, table, names)), values)

    def _upsert_rows(
        self,
        cur: Any,
        schema: str,
        table: str,
        names: list[str],
        pk: list[str],
        rows: list[dict],
    ) -> None:
        if not rows:
            return
        update_cols = [n for n in names if n not in pk]
        conflict = exp.OnConflict(
            conflict_keys=[exp.Ordered(this=column(c)) for c in pk],
            action=exp.var("DO UPDATE" if update_cols else "DO NOTHING"),
            expressions=[
                exp.EQ(
                    this=column(n),
                    expression=exp.Column(
                        this=exp.to_identifier(n, quoted=True), table=exp.to_identifier("EXCLUDED")
                    ),
                )
                for n in update_cols
            ]
            or None,
        )
        insert = _insert_values(schema, table, names)
        insert.set("conflict", conflict)
        values = [tuple(r.get(n) for n in names) for r in rows]
        cur.executemany(pg_sql(insert), values)

    # -- engine-side replica build (the copy itself is replica_target.pg_statement_copy) ------

    def open_engine_connection(self) -> Any:
        """A connection of its own to this engine's database, each statement its own
        transaction, for work that must not hold a pooled read connection — a replica build's
        statement-level copy (REQ-1915). The caller closes it."""
        con = psycopg2.connect(self._session_dsn)
        con.autocommit = True
        return con

    def _condition_cache_off(self, cur: Any, server: str) -> None:
        """Ask the ClickHouse server behind ``server`` what it makes of the query condition
        cache's setting, and send pg_clickhouse's session settings with the cache off on every
        engine connection from now on where an attached server needs it (REQ-986)."""
        from provisa.federation import pg_clickhouse_session as session

        stances = {**self._clickhouse_stances, server: session.stance(cur, server)}
        value = session.session_value(stances, session.default_value(cur))
        self._clickhouse_stances = stances
        if value is None:
            return
        dsn = with_session_value(self._engine_dsn, value)
        if dsn == self._session_dsn:
            return
        self._session_dsn = dsn
        # The runtime's own connection, which attaches and analyzes, is never wiped: it is told
        # once. Every pooled one reopens with the options, which RESET ALL keeps.
        cur.execute("SELECT set_config(%s, %s, false)", (session.GUC, value))
        cur.fetchall()
        self._read_pool.renew(dsn)
        if self._adbc_pool is not None:
            self._adbc_pool.renew(dsn)
        with self._lent_lock:
            lent, self._lent = self._lent, None
        if lent is not None:
            from provisa.core import model_epochs

            _done(lent.close())
            model_epochs.moved()  # REQ-2404: a kept read on its connections is read no more

    def _ensure_foreign_table(self, cur: Any, details: dict, source: Any) -> None:
        """The source's foreign server, and the foreign table for ``source``'s table in the
        connector's own schema — each created only when it is not there, so a live attach and a
        replica build (in any order, in any process, across restarts) converge on one object. A
        server made of another connection is not there (``_ensure_server``).

        The check and the creation are one step across processes, under an advisory lock on the
        foreign table: two servers sharing the engine both found it absent and both imported it,
        and the second failed (``type ... already exists``). A transaction holds the lock until it
        ends; a connection with no transaction holds it until this returns."""
        local, table_name = details["local_schema"], source.table_name
        key = f"provisa.foreign_table/{details['server']}/{local}/{table_name}"
        with _advisory_lock(cur, key):
            self._ensure_server(cur, details, source, details["server_ddl_for_copy"])
            if not self._exists(cur, local, table_name):
                cur.execute(
                    import_foreign_schema_ddl(
                        details["remote_schema"], details["server"], local, [table_name]
                    )
                )

    async def apply_cdc_events(
        self,
        *,
        schema: str,
        table: str,
        columns: list[tuple[str, str]],
        pk_columns: list[str],
        events: list,
    ) -> dict[str, Any]:
        """Apply CDC change events (insert/update -> upsert by PK, delete -> tombstone) to a table
        already landed in this engine's own store (REQ-1733) — the raw-psycopg2 mirror of
        ``SqlAlchemyFederationRuntime.apply_cdc_events``.

        Runs on the caller's own thread with the connection held, as ``land_table`` does."""
        if not pk_columns:
            raise ValueError(f"CDC land into {schema}.{table} requires primary key columns")

        def _run() -> dict[str, Any]:
            cur = self._con.cursor()
            try:
                return self._apply_events(
                    cur, schema, table, columns, pk_columns, events, report_unchanged=True
                )
            finally:
                cur.close()

        return await self._land_guard.run(_run)

    def _apply_events(
        self,
        cur: Any,
        schema: str,
        table: str,
        columns: list[tuple[str, str]],
        pk_columns: list[str],
        events: list,
        delete_where: list[dict[str, Any]] | None = None,
        *,
        report_unchanged: bool = False,
    ) -> dict[str, Any]:
        """Apply change events to one table on ``cur``: insert/update -> upsert by key,
        delete -> the row removed. ``delete_where`` first removes the rows named by part of
        their key. ``report_unchanged`` (REQ-1733): an upsert of the row the table already held,
        value for value as it types it, is not counted; its position is listed under
        ``unchanged``."""
        names = [name for name, _ in columns]
        self._ensure_table(cur, schema, table, columns, pk_columns)
        counts: dict[str, Any] = {"upsert": 0, "delete": 0, "unchanged": []}
        target = pg_table(schema, table)
        key_where = _bound_equal(pk_columns)
        held_sql = pg_sql(select_all(target.copy()).where(key_where.copy()))
        delete_by_key = pg_sql(exp.delete(target.copy()).where(key_where.copy()))

        def _held(row: dict) -> Any:
            cur.execute(held_sql, tuple(row.get(c) for c in pk_columns))
            return cur.fetchone()

        for match in delete_where or ():
            cur.execute(
                pg_sql(exp.delete(target.copy()).where(_bound_equal(list(match)))),
                tuple(match.values()),
            )
        for position, ev in enumerate(events):
            if ev.operation.lower() == "delete":
                cur.execute(delete_by_key, tuple(ev.row.get(c) for c in pk_columns))
                counts["delete"] += 1
            else:
                held = _held(ev.row) if report_unchanged else None
                self._upsert_rows(cur, schema, table, names, pk_columns, [ev.row])
                if held is not None and held == _held(ev.row):
                    counts["unchanged"].append(position)
                else:
                    counts["upsert"] += 1
        return counts

    async def apply_change_group(self, group: list[Any]) -> None:
        """Apply the changes of several landed tables that belong together
        (``federation.change_group``) in the order given, in ONE transaction: the connection
        commits each statement on its own, so the group is bracketed explicitly and every
        table changes or none does."""
        for changes in group:
            if not changes.pk_columns:
                raise ValueError(
                    f"CDC land into {changes.schema}.{changes.table} requires primary key columns"
                )

        def _run() -> None:
            cur = self._con.cursor()
            try:
                cur.execute("BEGIN")
                try:
                    for changes in group:
                        self._apply_events(
                            cur,
                            changes.schema,
                            changes.table,
                            changes.columns,
                            changes.pk_columns,
                            changes.events,
                            changes.delete_where,
                        )
                except BaseException:
                    cur.execute("ROLLBACK")
                    raise
                cur.execute("COMMIT")
            finally:
                cur.close()

        await self._land_guard.run(_run)

    # -- materialization store -------------------------------------------------

    def ensure_materialize_attached(self) -> str:
        """The Postgres engine materializes into a Postgres store. When it is this same DB the cache
        lives here directly, so the reference is the current database name — a catalog-physical
        ``db.schema.table`` cache ref then resolves natively. (An external store is future work.)"""
        cur = self._con.cursor()
        cur.execute("SELECT current_database()")
        row = cur.fetchone()
        assert row is not None  # SELECT current_database() always returns exactly one row
        return row[0]

    def mv_store_schema(self, org_id: str) -> str:
        """The schema materialized views are written to: one that holds nothing else (REQ-1912).
        Replicas have their own (``replica_address.replica_schema``)."""
        from provisa.federation.replica_address import mv_schema

        return mv_schema(org_id)

    #: The advisory lock the processes on one engine database take around attaching another
    #: region's store: they share its foreign servers and foreign tables.
    _REGION_ATTACH_LOCK_KEY = 7339

    @staticmethod
    def _region_server(name: str) -> str:
        """The foreign server for another region's store, ``name`` being the org environment's
        name for it (``replica_address.region_read_name``) — named like every attach object."""
        from provisa.compiler.naming import engine_attach_name

        return engine_attach_name("fdw", name)

    def region_table_address(self, name: str, schema: str, table: str) -> tuple[str, str, str]:
        """Where a statement reads ``schema.table`` of another region's store (REQ-1922): the
        schema this engine imports it into."""
        local = f"{self._region_server(name)}__{schema}"
        return self.ensure_materialize_attached(), local, table

    def attach_region_read(
        self, name: str, dsn: str, schema: str, table: str, build: object
    ) -> None:
        """REQ-1922: import the table for ``build`` — once per build of it in that region, so a
        replica rebuilt with other columns is imported again."""
        key = (name, schema, table)
        if self._region_imports.get(key) == build:
            return
        self.attach_region_table(name, dsn, schema, table)
        self._region_imports[key] = build

    def attach_region_table(
        self, name: str, dsn: str, schema: str, table: str
    ) -> tuple[str, str, str]:
        """Import ``schema.table`` of another region's replicas store through postgres_fdw and
        return where a statement reads it (REQ-1922): ``(current database, <server>__<schema>,
        table)``. The foreign server (``_region_server``) is read only (``updatable 'false'``): the
        region's replicas are its own to build. Its address and credentials, and the foreign
        table's columns, are set afresh on each call — a call comes with each publish of the read
        map, so a store that moved, or a replica whose columns changed with the model, is read
        as it is now. Only a PostgreSQL store is reached; any other is refused, naming it."""
        from sqlalchemy import make_url

        url = make_url(dsn)
        if not url.get_backend_name().startswith("postgresql"):
            raise RuntimeError(
                f"{name!r}: that region's replicas store is {url.get_backend_name()!r}; the pg "
                "engine reads another region's store through postgres_fdw only"
            )
        if not url.host or not url.database or not url.username:
            raise RuntimeError(
                f"{name!r}: that region's replicas store must name a host, a database and a user"
            )
        rows = pg_fdw_fetch_size()  # a refused value stops the import before any change
        server = self._region_server(name)
        local = f"{server}__{schema}"
        options = {"host": url.host, "port": str(url.port or 5432), "dbname": url.database}
        user = {"user": url.username}
        if url.password is not None:  # a store reached without a password (trust auth) sets none
            user["password"] = url.password
        cur = self._con.cursor()
        cur.execute("SELECT pg_advisory_lock(%s)", (self._REGION_ATTACH_LOCK_KEY,))
        try:
            cur.execute("CREATE EXTENSION IF NOT EXISTS postgres_fdw")
            cur.execute(fdw_server_ddl(server, "postgres_fdw", [("updatable", "false")]))
            self._set_server_options(cur, server, options)
            self._hold_fetch_size(cur, server, rows)
            cur.execute(fdw_user_mapping_ddl(server))
            self._set_user_mapping(cur, server, user)
            cur.execute(pg_create_schema(local))
            cur.execute(drop_foreign_table_ddl(local, table))
            cur.execute(import_foreign_schema_ddl(schema, server, local, [table]))
        finally:
            cur.execute("SELECT pg_advisory_unlock(%s)", (self._REGION_ATTACH_LOCK_KEY,))
        return self.ensure_materialize_attached(), local, table

    @staticmethod
    def _set_server_options(cur: Any, server: str, options: dict[str, str]) -> None:
        """Set each of ``options`` on the foreign server — ADD the ones it lacks, SET the ones it
        has."""
        cur.execute("SELECT srvoptions FROM pg_foreign_server WHERE srvname = %s", (server,))
        row = cur.fetchone()
        assert row is not None  # created just above, under the lock
        have = {opt.split("=", 1)[0] for opt in row[0]}  # updatable is always among them
        PgFederationRuntime._alter_options(cur, f"ALTER SERVER {pg_ident(server)}", have, options)

    @staticmethod
    def _set_user_mapping(cur: Any, server: str, options: dict[str, str]) -> None:
        """Set the current user's mapping on ``server`` to exactly ``options``."""
        cur.execute(
            "SELECT umoptions FROM pg_user_mappings WHERE srvname = %s AND usename = CURRENT_USER",
            (server,),
        )
        row = cur.fetchone()
        assert row is not None  # created just above, under the lock
        have = {opt.split("=", 1)[0] for opt in row[0] or ()}
        PgFederationRuntime._alter_options(
            cur, f"ALTER USER MAPPING FOR CURRENT_USER SERVER {pg_ident(server)}", have, options
        )
        if "password" in have and "password" not in options:
            cur.execute(
                f"ALTER USER MAPPING FOR CURRENT_USER SERVER {pg_ident(server)} "
                "OPTIONS (DROP password)"
            )

    @staticmethod
    def _alter_options(cur: Any, statement: str, have: set[str], options: dict[str, str]) -> None:
        from psycopg2 import sql as pgsql

        clauses = [
            pgsql.SQL("{} {} {}").format(
                pgsql.SQL("SET" if key in have else "ADD"),
                pgsql.Identifier(key),
                pgsql.Literal(value),
            )
            for key, value in options.items()
        ]
        cur.execute(
            pgsql.SQL("{} OPTIONS ({})").format(pgsql.SQL(statement), pgsql.SQL(", ").join(clauses))
        )

    @property
    def connection(self):
        """The psycopg2 connection — the backend's cache terminal issues CREATE TABLE/INSERT through
        its ``cursor()`` into the materialization store (this Postgres)."""
        return self._con

    @property
    def connection_lock(self) -> contextlib.AbstractContextManager[Any]:
        """The lock the API-result cache terminal (``NativeEngineBackend.isolated_sync``) holds on
        ``connection`` for its block: none, since run() holds no lock on ``connection`` either."""
        return contextlib.nullcontext()

    # -- execution -------------------------------------------------------------

    def borrow_raw(self) -> Any:
        """One connection from the read pool for pgwire's raw-DataRow passthrough (REQ-1863): the
        passthrough drives the extended-query exchange on the connection's own socket and hands it
        back idle (or discards it when its exchange did not complete)."""
        from provisa.pgwire.pg_passthrough import BorrowedPgConnection

        # The connection is taken, described and handed to the caller inside the deadline
        # shield (REQ-1905): until the caller holds the handle whose release returns it, nothing
        # else would give it back.
        shield = request_deadline.shielded()
        with shield.lock:
            shield.settle()
            return self._borrow_raw(BorrowedPgConnection)

    def _borrow_raw(self, handle: Any) -> Any:
        con = self._read_pool.getconn()
        try:
            return self._raw_handle(con, handle)
        except BaseException:
            self._read_pool.putconn(con, close=True)  # no handle exists to return it
            raise

    def _forget_raw_statements(self, con: Any) -> None:
        with self._raw_statements_lock:
            self._raw_statements.pop(id(con), None)

    def _raw_handle(self, con: Any, handle: Any) -> Any:
        # What the passthrough prepared on this backend session, kept with it. A psycopg2
        # connection cannot be weakly referenced, so the entry is dropped when the pool closes the
        # connection, whoever used it last (_forget_raw_statements).
        with self._raw_statements_lock:
            statements = self._raw_statements.setdefault(id(con), {})

        def _release(discard: bool) -> None:
            release_shield = request_deadline.shielded()
            with release_shield.lock:
                release_shield.settle()
                self._read_pool.putconn(con, close=discard)

        return handle(
            fileno=con.fileno(),
            ssl_in_use=bool(con.info.ssl_in_use),
            cancel=con.cancel,
            release=_release,
            statements=statements,
        )

    def write_result_csv(self, statement: BoundStatement, path: str) -> int:
        """REQ-1195: Postgres runs the statement and writes its result as CSV with a header line
        (``COPY (query) TO STDOUT``, the statement's tree wrapped, :func:`_csv_to_stdout`),
        streamed into ``path`` -- a file in the org's folder on Provisa's host, which a
        ``COPY ... TO '<file>'`` would put on the database's host instead. COPY takes no values,
        so psycopg2 binds them into the written statement (``mogrify``). Returns the rows
        written."""
        sql = statement.text
        self.refresh_live_relations(sql)  # REQ-1867
        shield = request_deadline.shielded()
        with shield.lock:
            shield.settle()
            con = self._read_pool.getconn()
        discard = True
        try:
            _tell_zone(con, sql)
            cur = con.cursor()
            copy = cur.mogrify(*_psycopg2_args(statement, wrap=_csv_to_stdout)).decode()
            with open(path, "wb") as out, request_deadline.cancel_on_deadline(con.cancel):
                cur.copy_expert(copy, out)
            written = cur.rowcount
            cur.close()
            con.commit()
            discard = False
        finally:
            # Giving the connection back is a section the deadline does not interrupt (REQ-1905).
            release = request_deadline.shielded()
            with release.lock:
                release.settle()
                self._read_pool.putconn(con, close=discard)
        return int(written)

    def run_sync(self, statement: BoundStatement) -> ResultStream:
        """Execute ``statement`` (governed physical SQL written from its lowered tree by the
        backend seam, REQ-913) and STREAM it.

        A psycopg2 default cursor buffers the entire result client-side on ``execute``, so ``fetchmany``
        alone would not bound memory. Genuine streaming needs a SERVER-SIDE (named) cursor, which holds
        an open portal and thus requires a transaction — incompatible with the engine connection's
        ``autocommit``. So the read runs on a connection BORROWED FROM ``self._read_pool`` (autocommit
        off): the named cursor pulls ``itersize`` rows per round-trip from Postgres, peak memory bounded
        by one batch. The cursor closes and the connection returns to the pool when the stream drains
        (``on_close``) — REQ-1895: reusing pooled backend sessions (instead of a brand-new connection,
        and thus a brand-new Postgres backend, per call) lets Postgres's own server-side generic-plan-
        after-5-executions optimization actually engage for a repeated-shape query, and avoids paying a
        fresh TCP+auth handshake on every single query. A pooled connection also isolates the open
        portal from the autocommit write/cache connection and from other concurrent streams, same as
        the prior dedicated-connection isolation. Consumers that call ``.rows`` still get the full list
        — the buffering is then explicit at their call site (REQ-1217)."""
        args = _psycopg2_args(statement)
        most = _stated_bound(statement)
        if most is not None and most <= _STREAM_BATCH_ROWS:
            return self._whole_stream(statement.text, args)
        return self._stream(statement.text, args)

    def _read_whole(
        self,
        sql: str,
        args: tuple[str] | tuple[str, list[object] | dict[str, object]],
        ask: Callable[[], None] | None,
    ) -> tuple[list[str], list[tuple], list[int], list[str] | None] | None:
        """``args`` (what psycopg2 runs, :func:`_psycopg2_args`) read whole, for a result no larger
        than one batch: its column names, rows, type OIDs and type names, or None for a statement
        that returns no rows. Two waits on the engine: the statement, on a pooled connection in
        autocommit so it is its own transaction (no BEGIN, no COMMIT), and the wipe that gives
        the connection back (REQ-1895). Peak memory is one batch, as a streamed read's."""
        self.refresh_live_relations(sql)  # REQ-1867
        # Taking the connection and giving it back are each a section the request's deadline
        # does not interrupt (REQ-1905), so a timed-out read never leaves a pool slot taken.
        shield = request_deadline.shielded()
        with shield.lock:
            shield.settle()
            con = self._read_pool.getconn()
        try:
            con.autocommit = True  # sends nothing; the pool's wipe turns it off again
            _tell_zone(con, sql, local=False)
            cur = con.cursor()
            read_as_held(cur)
            # In autocommit the statement commits at execute: a governed write (``ask``,
            # :func:`kept_write`) is asked again there, the attach held still (REQ-1895).
            with self._write_held(ask), request_deadline.cancel_on_deadline(con.cancel):
                cur.execute(*args)
                rows = list(cur.fetchall()) if cur.description else None
            # Each column's type: known even for a zero-row result, which is how a view's output
            # columns are learned (REQ-846) and how pgwire's Describe reports them (REQ-589).
            oids = [d[1] for d in cur.description] if cur.description else []
            cols = [d[0] for d in cur.description] if cur.description else []
            types = _pg_type_names(con, oids) if oids else None
            cur.close()
        except BaseException:
            # A connection whose read failed is discarded, never handed to the next read.
            with shield.lock:
                shield.settle()
                self._read_pool.putconn(con, close=True)
            raise
        with shield.lock:
            shield.settle()
            self._read_pool.putconn(con)
        if rows is None:
            return None
        return cols, rows, oids, types

    def _whole_stream(
        self, sql: str, args: tuple[str] | tuple[str, list[object] | dict[str, object]]
    ) -> ResultStream:
        """:meth:`run_sync` of a statement whose result fits one batch (:meth:`_read_whole`)."""
        read = self._read_whole(sql, args, kept_write())
        if read is None:  # non-row-returning statement
            return QueryResult(rows=[], column_names=[])
        cols, rows, oids, types = read
        return StreamingQueryResult(
            iter([rows] if rows else []),
            column_names=cols,
            column_types=types,
            column_type_oids=oids,
        )

    def _stream(
        self, sql: str, args: tuple[str] | tuple[str, list[object] | dict[str, object]]
    ) -> ResultStream:
        """:meth:`run_sync` of ``args`` (what psycopg2 runs, :func:`_psycopg2_args`) for the
        statement written ``sql``, through a server-side cursor: BEGIN, DECLARE, one FETCH a
        batch until a short one, COMMIT (which closes the cursor), and the wipe."""
        self.refresh_live_relations(sql)  # REQ-1867
        # Taking the connection and giving it back are each a section the request's deadline
        # does not interrupt (REQ-1905), so a timed-out read never leaves a pool slot taken.
        ask = kept_write()
        shield = request_deadline.shielded()
        with shield.lock:
            shield.settle()
            read_con = self._read_pool.getconn()
        batch = _STREAM_BATCH_ROWS
        try:
            _tell_zone(read_con, sql)
            cur = read_con.cursor(name="provisa_stream")  # named ⇒ server-side portal
            cur.itersize = batch
            read_as_held(cur)
            with self._write_held(ask), request_deadline.cancel_on_deadline(read_con.cancel):
                cur.execute(*args)
                # psycopg2 populates a NAMED cursor's ``.description`` only after the first FETCH,
                # so peek one batch to force the portal and expose the columns before streaming.
                first = cur.fetchmany(batch)
        except BaseException:
            # Setup failed (or the deadline's raise landed) before the stream/on_close path
            # exists to return this connection — discard it (don't return a possibly-mid-
            # transaction connection to the pool for reuse).
            with shield.lock:
                shield.settle()
                self._read_pool.putconn(read_con, close=True)
            raise

        def _close(*_: Any) -> None:
            close_shield = request_deadline.shielded()
            with close_shield.lock:
                close_shield.settle()
                try:
                    # COMMIT closes the WITHOUT HOLD cursor on the server. psycopg2's close()
                    # would send a CLOSE first, one more wait, and refuses once the transaction
                    # has ended, so the cursor object is only dropped.
                    read_con.commit()
                except BaseException:
                    self._read_pool.putconn(read_con, close=True)
                    raise
                self._read_pool.putconn(read_con)

        if not cur.description:  # non-row-returning statement — drain now
            _close()
            return QueryResult(rows=[], column_names=[])
        cols = [d[0] for d in cur.description]
        # The description's type_code is the column's pg_type OID, known even for a zero-row
        # result — the pgwire Describe reports it without running the full statement (REQ-589).
        oids = [d[1] for d in cur.description]
        types = _pg_type_names(read_con, oids)

        def _batches() -> Any:
            # A batch shorter than asked for is the portal's last: no FETCH follows it.
            chunk = first
            while chunk:
                yield chunk
                if len(chunk) < batch:
                    return
                chunk = cur.fetchmany(batch)

        return StreamingQueryResult(
            _batches(),
            column_names=cols,
            column_types=types,
            on_close=_close,
            column_type_oids=oids,
        )

    def describe_sync(self, statement: BoundStatement) -> ResultStream:
        """The statement's result shape without running it: its tree read behind a constant-false
        filter (:func:`_described`), so no row is produced and no input is scanned, while the
        description still carries every column's name and type OID. Postgres keeps duplicate
        column names through ``SELECT *`` of a subquery. REQ-589."""
        return self._whole_stream(statement.text, _psycopg2_args(statement, wrap=_described))

    # -- Arrow transport (ADBC zero-copy) (REQ-1220) ---------------------------

    def _get_adbc_pool(self) -> _AdbcConnectionPool:
        with self._adbc_pool_lock:
            if self._adbc_pool is None:
                self._adbc_pool = _AdbcConnectionPool(
                    self._session_dsn, minconn=_POOL_MINCONN, maxconn=_POOL_MAXCONN
                )
            return self._adbc_pool

    def run_arrow(self, statement: BoundStatement) -> Any:
        """Execute governed physical SQL and return a ``pyarrow.Table`` via the ADBC PostgreSQL
        driver's native Arrow reader — Postgres rows are decoded straight into Arrow, so NO Python
        rows are materialized for the Flight/airport transport (zero-copy relative to the row path).

        The connection is BORROWED from ``self._adbc_pool`` (REQ-1895 — same fresh-connection-per-
        call cost as ``run_sync`` before pooling, isolated here from the engine's psycopg2
        write/cache connection) and returned when the table is built, or discarded on failure.
        ADBC binds the engine's own ``$N``, as the statement is written."""
        sql = statement.text
        self.refresh_live_relations(sql)  # REQ-1867
        pool = self._get_adbc_pool()
        ask = kept_write()
        shield = request_deadline.shielded()
        with shield.lock:
            shield.settle()
            con = pool.getconn()
        try:
            cur = con.cursor()
            with self._write_held(ask), request_deadline.cancel_on_deadline(cur.adbc_cancel):
                cur.execute(sql, list(statement.values) or None)
                table = cur.fetch_arrow_table()
        except BaseException:
            with shield.lock:
                shield.settle()
                pool.discard(con)
            raise
        with shield.lock:
            shield.settle()
            pool.putconn(con)
        return table

    def run_arrow_stream(self, statement: BoundStatement) -> tuple[Any, Any]:
        """Execute governed physical SQL and return ``(schema, batch_generator)`` for lazy
        record-batch streaming. ADBC's ``fetch_record_batch`` yields an Arrow ``RecordBatchReader``
        that pulls batches from the Postgres server on demand, so the full result never materializes
        — peak memory is bounded by one batch. The ADBC connection (from ``self._adbc_pool``,
        REQ-1895) returns to the pool when the generator drains or the consumer stops early, or is
        discarded on setup failure."""
        sql = statement.text
        self.refresh_live_relations(sql)  # REQ-1867
        pool = self._get_adbc_pool()
        ask = kept_write()
        shield = request_deadline.shielded()
        with shield.lock:
            shield.settle()
            con = pool.getconn()
        try:
            cur = con.cursor()
            with self._write_held(ask), request_deadline.cancel_on_deadline(cur.adbc_cancel):
                cur.execute(sql, list(statement.values) or None)
                reader = cur.fetch_record_batch()
            schema = reader.schema
        except BaseException:
            with shield.lock:
                shield.settle()
                pool.discard(con)
            raise

        def _batches() -> Any:
            # The generator may be drained on another thread than the one that opened it: the
            # shield is that thread's own.
            drain_shield = request_deadline.shielded()
            failure: BaseException | None = None
            try:
                for batch in reader:
                    yield batch
            except BaseException as exc:
                failure = exc
                raise
            finally:
                with drain_shield.lock:
                    drain_shield.settle()
                    if request_deadline.spoiled(failure):
                        # Cut short mid-read (its protocol state is unknown), or a cancel was sent
                        # that could stop the next borrower's statement.
                        pool.discard(con)
                    else:
                        try:
                            cur.close()
                        except BaseException:
                            pool.discard(con)
                            raise
                        pool.putconn(con)

        return schema, _batches()

    def run_arrow_read(self, statement: BoundStatement) -> ResultStream:
        """:meth:`run_arrow_stream` as a result, for Flight SQL's read of the engine (REQ-1897),
        typed as the rows every other read takes are (REQ-1867), its batches still ADBC's own
        (REQ-1222). The statement is described first; each column of a type ADBC reads in a form
        of its own (a numeric as text, a uuid, a timetz or an inet as its wire bytes, a money as
        its cents, an int4 32-bit) is cast in the database to the one the rows give
        (:func:`_adbc_form`), and the columns are named as the statement names them. One that no
        cast reads so, an array, has the statement read as rows (:meth:`run_sync`). One the cache
        keeps is read here too: its entry keeps the batches with each column's type OID and the
        reader of psycopg2's values of them (:func:`postgres_rows`), so a hit answers every other
        protocol as its own miss. A statement run in a session zone (REQ-2171), which the ADBC
        connection is not told, or on an engine whose zone zoneinfo has no rules of, is read as
        rows."""
        if current_zone.get() is not None or self._read_zone is None:
            return self.run_sync(statement)
        described = self.describe_sync(statement)
        if not isinstance(described, StreamingQueryResult):  # a statement that answers no rows
            return self.run_sync(statement)
        described.close()
        names, types, oids = (
            described.column_names,
            described.column_types,
            described.column_type_oids,
        )
        if oids is None:
            raise TypeError("a described PostgreSQL result has every column's type OID (_stream)")
        forms = [_adbc_form(oid) for oid in oids]
        if any(isinstance(form, _AsRows) for form in forms):
            return self.run_sync(statement)
        cast = [form for form in forms if not isinstance(form, _AsRows)]
        read = (
            statement.wrapped(lambda tree: factored_select(tree, _ADBC_READ, cast))
            if any(cast)
            else statement
        )
        schema, batches = self.run_arrow_stream(read)
        result = ArrowStreamResult(
            *_named_as(schema, batches, names),
            types,
            to_rows=functools.partial(postgres_rows, oids=oids, zone=self._read_zone),
        )
        result.column_type_oids = oids
        return result

    async def run(self, statement: BoundStatement) -> QueryResult:
        """Async variant: MATERIALIZES on the executor (unlike ``run_sync``), because a lazy
        server-side ``fetchmany`` pulled across the async boundary would block the event loop.

        Runs on a connection BORROWED FROM ``self._read_pool`` (REQ-1906), not ``self._con``: a
        query dispatched here can run past its caller's ``.result(timeout=...)`` deadline (the
        caller gives up but nothing cancels the executor thread underneath), and ``self._con`` is
        also ``attach_source``'s DDL/ANALYZE connection. Confirmed live on the perf-bench VM — a
        federated_join call that outran its pgwire caller's 120s budget kept running on
        ``self._con`` for several more minutes; a second, unrelated call's ``attach_source`` (a
        genuinely new source, not yet in ``_raw_attached``) blocked the entire time waiting for
        that same connection to free up, surfacing as an indefinite ~120s+ hang with no trace of
        why. Borrowing from the pool isolates one call's overrun from every other call's attach
        or query work, exactly as REQ-1895 already isolates ``run_sync``'s reads from ``self._con``."""
        loop = asyncio.get_event_loop()
        sql = statement.text
        args = _psycopg2_args(statement)
        ask = kept_write()  # on the request's own context: the executor thread has another

        def _run() -> QueryResult:
            read = self._read_whole(sql, args, ask)
            if read is None:
                return QueryResult(rows=[], column_names=[])
            cols, rows, oids, types = read
            return QueryResult(
                rows=rows, column_names=cols, column_types=types, column_type_oids=oids
            )

        return await loop.run_in_executor(None, carrying_zone(_run))

    # -- reads lent a connection, as a direct PostgreSQL read is (REQ-2404) ----------------

    def lends(self, statement: BoundStatement, *, streamed: bool = False) -> bool:
        """Whether ``statement`` is read through the pool that lends its connections to the
        compiled adapter too (:meth:`lent_read`): one statement whose tree states it returns at
        most one batch (the read :meth:`run_sync` reads whole), by its LIMIT or as an aggregate of
        everything it reads (:func:`_of_one_row`), that names no in-place
        Databricks view, which is pointed at its table's snapshot before each statement
        (:meth:`refresh_live_relations`), and that calls no function that acts on the server, nor
        one of the database's own, which may. ``streamed``: its reader takes the rows as they come,
        a batch at a time (``DirectResultStream``), so any number of them."""
        most = _stated_bound(statement)
        if streamed:
            if not isinstance(statement.lowered, exp.Query):
                return False
        elif (most is None or most > _STREAM_BATCH_ROWS) and not _of_one_row(statement):
            return False
        if acts_on_its_server(_lowered_tree(statement), postgres_defines):
            return False
        with self._dbx_lock:
            lowered = statement.text.lower()
            return not any(name.lower() in lowered for name in self._dbx_relations)

    def names_its_databases(self, statement: BoundStatement) -> bool:
        """Whether one of the calls of ``statement`` (one :meth:`lends`) may be of a function or an
        operator the database defines under a name PostgreSQL ships. Asked of the database for each
        statement: only it says which it has, now."""
        return may_be_the_databases(_lowered_tree(statement), self.lent_pool().own_names())

    def lent_read(self, statement: BoundStatement) -> DirectResultStream:
        """``statement`` (one :meth:`lends`) read as a direct PostgreSQL source's read is
        (``PostgreSQLDriver.open_stream``): on a connection the engine's read pool lends, read
        whole into libpq's result, the stream saying how the encoders read its columns
        (``libpq_columns``), and the connection given back to the pool's lender."""
        driver = self.lent_pool()
        written = Lowered(_lowered_tree(statement), "postgres").bound(PYFORMAT, statement.values)
        return _done(driver.open_stream(written))

    def lent_pool(self) -> PostgreSQLDriver:
        """The engine's pool for reads lent a connection (:meth:`lent_read`), opened on first use
        as psycopg's pool on the engine's database, as the runtime's own connection reaches it."""
        from psycopg.conninfo import conninfo_to_dict

        from provisa.executor.drivers.postgresql import PostgreSQLDriver

        with self._lent_lock:
            if self._lent is not None:
                return self._lent
            info = self._con.info
            settings = {
                key: value
                for key, value in conninfo_to_dict(self._session_dsn).items()
                if key not in ("host", "hostaddr", "port", "dbname", "user", "password")
            }
            driver = PostgreSQLDriver(undo=UNDO)
            _done(
                driver.connect(
                    info.host,
                    info.port,
                    info.dbname,
                    info.user,
                    info.password,
                    min_pool=_POOL_MINCONN,
                    max_pool=_POOL_MAXCONN,
                    libpq=settings,
                )
            )
            self._lent = driver
            return driver

    def close(self) -> None:
        with self._lent_lock:
            lent, self._lent = self._lent, None
        if lent is not None:
            from provisa.core import model_epochs

            _done(lent.close())
            model_epochs.moved()  # REQ-2404: a kept read on its connections is read no more
        self._con.close()
        self._read_pool.closeall()
        if self._adbc_pool is not None:
            self._adbc_pool.closeall()
