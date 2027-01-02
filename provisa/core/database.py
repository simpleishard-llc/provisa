# Copyright (c) 2026 Kenneth Stott
# Canary: e03b3787-4d63-421e-bfd5-eef8845e74c5
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Control-plane database abstraction backed by SQLAlchemy Core.

This is the ``AdminDatabase`` contract that decouples the Provisa control plane
from any one driver. It wraps ONE shared, synchronous SQLAlchemy :class:`Engine`
per store per worker (REQ-828, amended 2026-09-29 by REQ-1882): every request
runs on its own thread, the engine's pool is thread-safe, and a borrower waits
for a free pooled connection — bounded by the request's remaining budget — when
the pool is exhausted. It exposes an asyncpg-shaped awaitable API so the ~586
existing call sites keep working unchanged:

    async with db.acquire() as conn:
        row = await conn.fetchrow("SELECT * FROM sources WHERE id = $1", sid)
        await conn.execute("DELETE FROM sources WHERE id = $1", sid)

The ``async def`` methods keep that awaitable call-site contract only; their
bodies run synchronously on the calling request thread. Every blocking statement
is registered with the request deadline (``provisa.core.request_deadline``), whose
watchdog cancels it through the driver when the budget expires.

Two instances back the split control plane (see ``schema_admin`` /
``schema_org``): the **platform control plane** (``admin``) and the **tenant
control plane** (``org``, per-org).

Semantics deliberately mirror asyncpg:

- Positional ``$1``/``$2`` placeholders are translated to SQLAlchemy ``:pN``
  named binds; call sites pass positional args unchanged.
- Statements outside an explicit :meth:`Connection.transaction` are committed
  immediately (asyncpg's default autocommit). Inside ``transaction()`` they are
  grouped and committed/rolled back together; nested blocks use savepoints.
- :meth:`Connection.execute` returns an asyncpg-style status string
  (``"DELETE 1"``, ``"UPDATE 3"``, ``"INSERT 0 1"``) so status parsing at call
  sites (e.g. ``repositories/source.py``) is preserved.
- ``jsonb``/``json`` columns decode to Python objects, and on PostgreSQL a
  ``dict``/``list`` bound to a raw ``$N`` placeholder is sent as JSON — the
  control-plane schema has no array columns, so every such value targets a
  ``jsonb`` column, exactly as the former asyncpg jsonb codec encoded it.

Portability (Tier-2: SQLite >=3.35, MySQL 8) is layered on via
:class:`Capabilities` gating.
"""

from __future__ import annotations

import asyncio
import contextvars
import io
import json
import logging
import os
import re
import select
import socket
import sys
import threading
import time
import traceback
import urllib.parse
import weakref
from collections.abc import Callable, Iterator
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, AsyncGenerator, NamedTuple

import sqlalchemy as sa
from sqlalchemy import Column, Table, event, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import OperationalError
from sqlalchemy.pool import NullPool, QueuePool, SingletonThreadPool, StaticPool

from provisa.core import connection_call, registry_generation, request_deadline
from provisa.core.statement_cache import StatementCache
from provisa.core.sync_pool import POOL_IDLE_S, kept_pool, watch_sqlalchemy_pools
from provisa.core.url_redaction import shown_address  # REQ-1575

if TYPE_CHECKING:
    from provisa.core.model_change import ModelPlane

log = logging.getLogger(__name__)

# A control-plane connection a cancel was sent for (statement_cancel) is closed by its pool, not
# lent again, wherever it is given back (request_deadline.spoiled).
watch_sqlalchemy_pools()

# Bounded wait for a pooled control-plane connection when every one is checked out (REQ-1882: the
# (max+1)th borrower waits, never fails with "pool exhausted"); capped further by the request's
# remaining budget when one is bound.
_POOL_WAIT_S = 30.0

# A caller that must answer fast bounds its checkouts' wait further (checkout_wait).
_CHECKOUT_WAIT: contextvars.ContextVar[float | None] = contextvars.ContextVar(
    "provisa_checkout_wait", default=None
)


class PoolBusy(TimeoutError):
    """No control-plane connection freed within the checkout's wait: every one is checked out.
    Not a database that cannot be reached -- one that is busy (REQ-1900)."""


#: REQ-2006: the longest a control-plane advisory lock is waited for while another session holds
#: it. Every hold of one is a block of seconds (a seed phase, a view rebuild, a schema create); a
#: wait this long means the holder is stuck -- a suspended VM's frozen session keeps its locks
#: until the server sees the peer gone -- so the wait is refused by name, naming the holder.
CONTROL_PLANE_LOCK_WAIT_S = 300.0

#: REQ-2006: the longest a block may hold a control-plane advisory lock without finishing a
#: statement on its own connection. A block that keeps finishing statements is working and keeps
#: its lock; one that has finished none for this long cannot finish (its database stopped answering,
#: its statement waits on something that is not coming), so it gives the lock up
#: (:func:`_bounded_hold`). Shorter than the wait's bound, so a server waiting for the lock outlasts
#: a stuck holder and takes it.
CONTROL_PLANE_LOCK_HOLD_S = 240.0

#: How long giving a lock up waits for the server to take the cancel of the block's statement: a
#: server that does not answer is why the block is stuck, so the wait is short.
_GIVE_UP_CANCEL_S = 5.0

#: How often a block that gave its lock up is raised in again until it ends (``interrupt``).
_INTERRUPT_AGAIN_S = 0.25

#: PostgreSQL's SQLSTATE for a lock wait that passed ``lock_timeout`` (lock_not_available).
_LOCK_NOT_AVAILABLE = "55P03"

#: The sessions holding a session-or-transaction advisory lock taken with one bigint key: the server
#: keeps such a key's high half as ``classid``, its low half as ``objid``, with ``objsubid`` 1.
_PG_LOCK_HOLDERS_SQL = (
    "SELECT a.pid, host(a.client_addr), a.application_name, a.state, a.state_change"
    " FROM pg_locks l JOIN pg_stat_activity a ON a.pid = l.pid"
    " WHERE l.locktype = 'advisory' AND l.granted AND l.objsubid = 1"
    " AND l.classid = CAST(:hi AS oid) AND l.objid = CAST(:lo AS oid)"
)


class AdvisoryLockTimeout(TimeoutError):
    """A control-plane advisory lock another session held was not freed within the wait's bound
    (:data:`CONTROL_PLANE_LOCK_WAIT_S`): refused by name, with the holders the server named, rather
    than waited on without end (REQ-2006)."""

    def __init__(self, key: int, wait_s: float, holders: list[str]) -> None:
        self.key = key
        self.wait_s = wait_s
        self.holders = holders
        held_by = "; ".join(holders) if holders else "a session the server no longer lists"
        super().__init__(
            f"control-plane advisory lock {key} not taken within {wait_s:g}s: held by {held_by}"
        )


class AdvisoryLockHoldExpired(TimeoutError):
    """A block held a control-plane advisory lock past its bound without finishing, so the lock was
    given up and the block ended (REQ-2006)."""

    def __init__(self, key: int, hold_s: float) -> None:
        self.key = key
        self.hold_s = hold_s
        super().__init__(
            f"control-plane advisory lock {key} given up: the work under it did not finish within "
            f"{hold_s:g}s"
        )


def _sqlstate(exc: BaseException) -> str | None:
    """The server's code for the driver error under ``exc``: psycopg's name for it, or psycopg2's
    (the driver of a store engine built by :func:`sync_engine_from_url`)."""
    orig = getattr(exc, "orig", None)
    return getattr(orig, "sqlstate", None) or getattr(orig, "pgcode", None)


def pg_lock_holders(conn: sa.Connection, key: int) -> list[str]:
    """Who holds the bigint-keyed advisory lock ``key`` on ``conn``'s server, one line each."""
    unsigned = key & 0xFFFFFFFFFFFFFFFF
    rows = conn.execute(
        text(_PG_LOCK_HOLDERS_SQL), {"hi": unsigned >> 32, "lo": unsigned & 0xFFFFFFFF}
    ).fetchall()
    return [
        f"pid {pid} from {addr or 'a local socket'} ({app or 'no application name'}),"
        f" {state} since {since}"
        for pid, addr, app, state, since in rows
    ]


def take_pg_session_lock(lock: sa.Connection, key: int, wait_s: float) -> None:
    """Take the session advisory lock ``key`` on ``lock`` -- an autocommit session of its own
    (:func:`control_plane_lock_connection`) -- waiting at most ``wait_s`` for another session to
    free it; past that, :class:`AdvisoryLockTimeout` names the holders. The server bounds the wait
    (``lock_timeout``), so it holds while this thread blocks in the driver."""
    lock.execute(text(f"SET lock_timeout = {int(wait_s * 1000)}"))
    try:
        lock.execute(text(f"SELECT pg_advisory_lock({key})"))
    except OperationalError as exc:
        if _sqlstate(exc) != _LOCK_NOT_AVAILABLE:
            raise
        raise AdvisoryLockTimeout(key, wait_s, pg_lock_holders(lock, key)) from exc
    lock.execute(text("RESET lock_timeout"))


def _transaction_lock_sql(key: int, wait_s: float, hold_s: float | None) -> str:
    """The one statement that takes the transaction advisory lock ``key``: the wait's bound is set,
    the lock taken and the transaction's own bound put back together, so no later statement of the
    caller's transaction inherits it. ``hold_s`` is left on the transaction, for the statements that
    run under the lock (:func:`take_pg_transaction_lock`)."""
    hold = (
        ""
        if hold_s is None
        else " FOREACH bound IN ARRAY"
        " ARRAY['statement_timeout', 'idle_in_transaction_session_timeout'] LOOP"
        " SELECT setting::bigint INTO own FROM pg_catalog.pg_settings WHERE name = bound;"
        f" IF own = 0 OR own > {int(hold_s * 1000)} THEN"
        f" PERFORM set_config(bound, '{int(hold_s * 1000)}', true); END IF;"
        " END LOOP;"
    )
    return (
        "DO $$ DECLARE prior text := current_setting('lock_timeout'); bound text; own bigint; BEGIN"
        f" PERFORM set_config('lock_timeout', '{int(wait_s * 1000)}', true);"
        f" PERFORM pg_advisory_xact_lock({key});"
        f" PERFORM set_config('lock_timeout', prior, true);{hold} END $$"
    )


def _transaction_lock_refused(
    exc: OperationalError, engine: Engine, key: int, wait_s: float
) -> AdvisoryLockTimeout | None:
    """The refusal ``exc`` is when the wait for the transaction lock ``key`` passed its bound; None
    when it is any other failure. The waiter's transaction is aborted, so the holders are read on a
    session of their own."""
    if _sqlstate(exc) != _LOCK_NOT_AVAILABLE:
        return None
    source: "Engine | str" = engine
    if _DIRECT_OPTION not in engine.get_execution_options():
        # Not built by create_engine_from_url: its URL is the server's own, on whichever driver.
        source = engine.url.set(drivername="postgresql").render_as_string(hide_password=False)
    with control_plane_lock_connection(source) as probe:
        return AdvisoryLockTimeout(key, wait_s, pg_lock_holders(probe, key))


def take_pg_transaction_lock(sc: sa.Connection, key: int, wait_s: float, hold_s: float) -> None:
    """Take the transaction advisory lock ``key`` in the transaction open on ``sc``, for work that
    must stay locked until its caller commits (REQ-2006): a session lock would be let go when the
    function that took it returned, before the commit that shows its work to the next holder.

    Waited for at most ``wait_s``; past that, :class:`AdvisoryLockTimeout` names the holders. The
    holder sets its own transaction's bound: a statement that does not finish within ``hold_s`` is
    cancelled, and a transaction left idle that long is ended, and the lock goes with the
    transaction. One that keeps finishing statements keeps its lock however long it takes."""
    try:
        sc.exec_driver_sql(_transaction_lock_sql(key, wait_s, hold_s))
    except OperationalError as exc:
        refused = _transaction_lock_refused(exc, sc.engine, key, wait_s)
        if refused is None:
            raise
        raise refused from exc


def _socket_of(sc: sa.Connection) -> socket.socket:
    """A second handle on the socket of ``sc``'s PostgreSQL session: shutting it down ends the
    session from any thread, and holding it keeps the descriptor's number from naming another
    connection meanwhile. Its address family is not read, so a Unix socket's serves as well."""
    driver: Any = sc.connection.dbapi_connection
    return socket.fromfd(driver.fileno(), socket.AF_INET, socket.SOCK_STREAM)


class _HoldWatch:
    """Watches one block that holds the advisory lock ``key`` on the session ``lock``, from a thread
    of its own: the block's thread is the one that is stuck. See :func:`_bounded_hold`."""

    def __init__(
        self,
        lock: sa.Connection,
        key: int,
        hold_s: float,
        works_on: "Connection | None",
        interrupt: bool,
    ) -> None:
        self.expired = False
        self._key = key
        self._hold_s = hold_s
        self._works_on = works_on
        self._began = time.monotonic()
        self._holder = threading.get_ident()
        self._interrupts = interrupt
        self._shield = request_deadline.shielded()
        self._ended = threading.Event()
        self._lock_socket = _socket_of(lock)
        self._work_socket = None if works_on is None else _socket_of(works_on.sa_connection)
        self._work_driver: Any = (
            None if works_on is None else works_on.sa_connection.connection.dbapi_connection
        )
        self._thread = threading.Thread(
            target=self._run, name="provisa-lock-hold-watch", daemon=True
        )
        self._thread.start()

    def end(self) -> None:
        """The block has ended. Once this returns nothing more is done to its connections or its
        thread, and ``expired`` is final."""
        with self._shield.lock:
            self._shield.settle()  # drop a raise set just before the block ended
            self._ended.set()
        self._thread.join()
        self._lock_socket.close()
        if self._work_socket is not None:
            self._work_socket.close()

    def given_up(self) -> AdvisoryLockHoldExpired:
        """What an expired block ends with; on its thread, once :meth:`end` has returned."""
        if self._works_on is not None and not self._works_on.sa_connection.invalidated:
            # Its session was ended: the pool closes the connection rather than reusing it.
            self._works_on.sa_connection.invalidate()
        return AdvisoryLockHoldExpired(self._key, self._hold_s)

    def _left(self) -> float:
        progress = self._began
        if self._works_on is not None:
            progress = max(progress, self._works_on.last_statement_at)
        return progress + self._hold_s - time.monotonic()

    def _run(self) -> None:
        while (left := self._left()) > 0:
            if self._ended.wait(left):
                return
        self.expired = True
        frame = sys._current_frames().get(self._holder)
        log.error(
            "control-plane advisory lock %d given up: the work under it did not finish within %gs;"
            " it was at:\n%s",
            self._key,
            self._hold_s,
            "".join(traceback.format_stack(frame)) if frame is not None else "(its thread ended)",
        )
        try:
            self._cut_work()
        finally:
            _shut(self._lock_socket)  # the server ends the session, and its lock with it
        if self._interrupts:
            self._interrupt()

    def _cut_work(self) -> None:
        """End the block's statement and its connection, before the lock goes: nothing of the block
        writes beside the next holder."""
        if self._work_socket is None:
            return
        try:
            self._work_driver.cancel_safe(timeout=_GIVE_UP_CANCEL_S)
        except Exception:
            # A server that cannot be asked to cancel is the case this exists for; the connection
            # is ended all the same, and the server ends the statement when it sees that.
            log.warning("the statement under the lock could not be cancelled", exc_info=True)
        finally:
            _shut(self._work_socket)

    def _interrupt(self) -> None:
        while not self._ended.wait(_INTERRUPT_AGAIN_S):
            with self._shield.lock:
                if not self._ended.is_set():
                    self._shield.raise_now()


def _shut(sock: socket.socket) -> None:
    try:
        sock.shutdown(socket.SHUT_RDWR)
    except OSError:
        # Not connected: the kernel or the peer has ended it already, which is what was asked.
        log.debug("the session's socket had already ended", exc_info=True)


@contextmanager
def _bounded_hold(
    lock: sa.Connection,
    key: int,
    hold_s: float,
    *,
    works_on: "Connection | None" = None,
    interrupt: bool = False,
) -> Iterator[None]:
    """Bound the block that holds the session advisory lock ``key`` on ``lock`` (REQ-2006), so one
    stuck server never stops another: a live process whose work hangs keeps its lock session open,
    and the server never frees that lock by itself.

    ``works_on`` is the connection the block works on: the bound runs from the last statement it
    finished there, so a block that is getting on keeps its lock however long it takes. Without
    one, the bound is the whole block's. Past it the block's statement is cancelled and its
    connection ended, then the lock's session; ``interrupt`` also raises in the block's thread
    until it leaves, for a block whose work is on connections this does not know. The block then
    ends with :class:`AdvisoryLockHoldExpired`, its own outcome discarded: the end of it ran, or
    would have run, without the lock."""
    watch = _HoldWatch(lock, key, hold_s, works_on, interrupt)
    try:
        yield
    except Exception as exc:
        watch.end()
        if watch.expired:
            raise watch.given_up() from exc
        raise
    except BaseException:
        watch.end()
        raise
    watch.end()
    if watch.expired:
        raise watch.given_up()


@contextmanager
def pg_session_lock(
    lock: sa.Connection,
    key: int,
    wait_s: float,
    hold_s: float,
    *,
    works_on: "Connection | None" = None,
    interrupt: bool = False,
) -> Iterator[None]:
    """Hold the session advisory lock ``key`` on ``lock`` for the block: waited for at most
    ``wait_s`` (:func:`take_pg_session_lock`) and held at most ``hold_s`` without progress
    (:func:`_bounded_hold`)."""
    take_pg_session_lock(lock, key, wait_s)
    with _bounded_hold(lock, key, hold_s, works_on=works_on, interrupt=interrupt):
        try:
            yield
        finally:
            lock.execute(text(f"SELECT pg_advisory_unlock({key})"))


@contextmanager
def checkout_wait(seconds: float) -> Iterator[None]:
    """Bound every control-plane checkout in the block to ``seconds`` of waiting for a free
    connection: for a caller that answers fast and says why (the health probe)."""
    token = _CHECKOUT_WAIT.set(seconds)
    try:
        yield
    finally:
        _CHECKOUT_WAIT.reset(token)


def _checkout_wait() -> float | None:
    return _CHECKOUT_WAIT.get()


# --------------------------------------------------------------------------- #
# capabilities
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class Capabilities:
    """Per-dialect feature flags. PostgreSQL supports everything; Tier-2
    backends gate PG-only features (LISTEN/NOTIFY, advisory locks, arrays,
    append-only RULEs, RETURNING) so callers can branch.

    ``schemas`` is the org-isolation axis. Schema-capable backends (PG/Oracle/
    MySQL) scope an org as a namespace switched on a single connection — see
    ``enter_org_sql``. Non-schema-capable backends (SQLite) carry the org in the
    database *file*, so an org is a distinct engine/connection, not a statement;
    ``enter_org_sql`` returns None and org selection happens when the engine is
    built (file-per-org)."""

    dialect: str
    listen_notify: bool
    advisory_lock: bool
    arrays: bool
    rules: bool
    returning: bool
    schemas: bool
    # SAVEPOINT / nested-transaction support. PostgreSQL poisons the whole transaction
    # when a statement raises, so an INSERT whose unique violation we intend to catch must be
    # isolated in a savepoint. DuckDB's parser has no SAVEPOINT at all, and it does not abort the
    # surrounding transaction on error, so the nested scope is both unsupported and unnecessary.
    savepoints: bool

    def enter_org_sql(self, schema: str) -> str | None:
        """The statement that scopes a connection to ``schema`` (org namespace),
        or None for non-schema-capable backends. Semantics differ per dialect:
        PG search_path, MySQL current database, Oracle current schema."""
        if not self.schemas:
            return None
        if self.dialect == "postgresql":
            return f'SET search_path TO "{schema}"'
        if self.dialect in ("mysql", "mariadb", "singlestoredb"):
            return f"USE `{schema}`"
        if self.dialect == "oracle":
            return f'ALTER SESSION SET CURRENT_SCHEMA = "{schema}"'
        return None

    @classmethod
    def for_dialect(cls, dialect: str) -> "Capabilities":
        d = dialect.split("+", 1)[0]
        if d == "postgresql":
            return cls(
                d,
                listen_notify=True,
                advisory_lock=True,
                arrays=True,
                rules=True,
                returning=True,
                schemas=True,
                savepoints=True,
            )
        if d == "sqlite":
            return cls(
                d,
                listen_notify=False,
                advisory_lock=False,
                arrays=False,
                rules=False,
                returning=True,
                schemas=False,
                savepoints=True,
            )
        if d in ("mysql", "mariadb"):
            return cls(
                d,
                listen_notify=False,
                advisory_lock=True,
                arrays=False,
                rules=False,
                returning=False,
                schemas=True,
                savepoints=True,
            )
        if d == "singlestoredb":
            # REQ-990: SingleStore as a materialization store, reached through the singlestoredb
            # SQLAlchemy dialect. Wire-compatible with MySQL (USE <db> scoping, GET_LOCK advisory
            # locks, no RETURNING, no arrays); its bulk path is a streaming LOAD DATA LOCAL INFILE,
            # not executemany (see bulk_copy).
            return cls(
                d,
                listen_notify=False,
                advisory_lock=True,
                arrays=False,
                rules=False,
                returning=False,
                schemas=True,
                savepoints=True,
            )
        if d == "duckdb":
            # An embedded DuckDB file used as a materialization store (REQ-989): schema-capable,
            # RETURNING-capable; no LISTEN/NOTIFY or advisory locks (single-process file store).
            return cls(
                d,
                listen_notify=False,
                advisory_lock=False,
                arrays=True,
                rules=False,
                returning=True,
                schemas=True,
                savepoints=False,
            )
        if d == "oracle":
            return cls(
                d,
                listen_notify=False,
                advisory_lock=False,
                arrays=False,
                rules=False,
                returning=True,
                schemas=True,
                savepoints=True,
            )
        return cls(
            d,
            listen_notify=False,
            advisory_lock=False,
            arrays=False,
            rules=False,
            returning=False,
            schemas=False,
            savepoints=False,
        )


# --------------------------------------------------------------------------- #
# row adapter
# --------------------------------------------------------------------------- #
class Row:
    """Wraps a SQLAlchemy ``Row`` to mimic ``asyncpg.Record``: ``row['col']``,
    ``row[0]``, ``dict(row)``, ``.get()``, ``.keys()``, and value-iteration."""

    __slots__ = ("_row", "_mapping")

    def __init__(self, row: Any) -> None:
        self._row = row
        self._mapping = row._mapping

    def __getitem__(self, key: Any) -> Any:
        if isinstance(key, int):
            return self._row[key]
        return self._mapping[key]

    def get(self, key: str, default: Any = None) -> Any:
        return self._mapping.get(key, default)

    def keys(self):
        return self._mapping.keys()

    def values(self):
        return self._mapping.values()

    def items(self):
        return self._mapping.items()

    def __iter__(self):
        # asyncpg.Record iterates values; dict(row) uses keys()+__getitem__.
        return iter(self._mapping.values())

    def __contains__(self, key: Any) -> bool:
        return key in self._mapping

    def __len__(self) -> int:
        return len(self._mapping)

    def __repr__(self) -> str:
        return f"Row({dict(self._mapping)!r})"


# --------------------------------------------------------------------------- #
# placeholder translation
# --------------------------------------------------------------------------- #
_PLACEHOLDER = re.compile(r"\$(\d+)")
# A PG cast (``::jsonb``, ``::text[]`` …) applied directly to a placeholder.
# SQLAlchemy's text() bind regex has a ``(?!:)`` lookahead, so it refuses to
# bind ``:pN`` when ``::`` follows. We drop the cast on the placeholder: PG
# infers the param type from the target column/context, and a JSON-wrapped
# dict/list (see _translate) lands in a jsonb column unchanged. Standalone
# casts like ``col::text`` are left untouched.
_CAST_ON_BIND = re.compile(r"(:p\d+)::\w+(?:\[\])?")


def _literal_colons_escaped(sql: str) -> str:
    """``sql`` with every colon inside a string literal, quoted identifier or dollar-quoted body
    written ``\\:``. SQLAlchemy ``text()`` reads ``:name`` as a bind parameter wherever it appears,
    quotes included, so a literal such as ``'%:02%'`` (a time a reader filtered on) became an
    unbound parameter ``02`` and the statement failed. ``\\:`` is text()'s escape for a literal
    colon; binds (``:pN``) are written outside quotes and are left as they are."""

    def _escape(m: re.Match[str]) -> str:
        return m.group(0).replace(":", "\\:")

    return _QUOTED_OR_DOLLAR.sub(_escape, sql)


def _translate(
    sql: str, args: tuple, dialect: str = "", *, bind_as_given: bool = False
) -> tuple[str, dict[str, Any]]:
    """Convert asyncpg ``$1``-style SQL + positional args to SQLAlchemy
    ``:pN``-style SQL + a param dict.

    On PostgreSQL a ``dict``/``list`` argument is wrapped as JSON: asyncpg learned each
    placeholder's type from the server and its jsonb codec JSON-encoded these, whereas psycopg
    dumps a list as an ARRAY and cannot dump a dict at all. Every control-plane column such a
    value lands in is ``jsonb`` (the schema has no array columns), so JSONB is the old semantics.
    ``bind_as_given``: a governed read's own values (a client's ``ANY($2)``), bound as they are --
    a list as an ARRAY."""
    sql = _literal_colons_escaped(sql)
    if not args:
        return sql, {}
    if dialect == "postgresql" and not bind_as_given:
        from psycopg.types.json import Jsonb

        args = tuple(Jsonb(a) if isinstance(a, (dict, list)) else a for a in args)
    params = {f"p{i + 1}": a for i, a in enumerate(args)}
    sql = _PLACEHOLDER.sub(lambda m: f":p{m.group(1)}", sql)
    # Strip ``::type`` casts on binds — SQLAlchemy text() would misread the ``::``
    # as another bind. Array-typed binds that need a cast (e.g. unnest) must use
    # CAST(:p AS type[]) form instead, which survives this and SQLAlchemy parsing.
    sql = _CAST_ON_BIND.sub(lambda m: m.group(1), sql)
    return sql, params


_DOLLAR_QUOTE = re.compile(r"\$\$.*?\$\$", re.DOTALL)
# A string literal or a quoted identifier, matched in one pass so a quote character of one kind
# inside the other is never read as a delimiter.
_SQL_QUOTED = re.compile(r"""'(?:[^']|'')*'|"(?:[^"]|"")*\"""")
# Every quoted span in one pass, so a quote inside a dollar-quoted body is never matched twice.
_QUOTED_OR_DOLLAR = re.compile(f"{_DOLLAR_QUOTE.pattern}|{_SQL_QUOTED.pattern}", re.DOTALL)
_LINE_COMMENT = re.compile(r"--[^\n]*")


def _is_multi_statement(sql: str) -> bool:
    """True if *sql* contains more than one top-level statement (separated by
    ``;``), ignoring ``$$``-quoted blocks, string literals, quoted identifiers, and line
    comments.

    asyncpg's extended/prepared protocol (what SQLAlchemy ``text()`` uses)
    rejects multiple commands with "cannot insert multiple commands into a
    prepared statement"; such scripts must run on the raw driver connection.
    A single ``DO $$ ... $$`` block is NOT multi-statement."""
    s = _DOLLAR_QUOTE.sub("", sql)
    s = _SQL_QUOTED.sub("", s)
    s = _LINE_COMMENT.sub("", s)
    s = s.strip().rstrip(";").strip()
    return ";" in s


_VERB = re.compile(r"^\s*(\w+)")


def _status(sql: str, rowcount: int) -> str:
    """Synthesize an asyncpg-style command status tag from the verb + rowcount."""
    m = _VERB.match(sql)
    verb = m.group(1).upper() if m else ""
    if verb == "INSERT":
        return f"INSERT 0 {max(rowcount, 0)}"
    if verb in ("UPDATE", "DELETE", "SELECT"):
        return f"{verb} {max(rowcount, 0)}"
    return verb


# --------------------------------------------------------------------------- #
# statement cancel (request deadline)
# --------------------------------------------------------------------------- #
def _mysql_kill(engine: Engine, thread_id: int) -> None:
    """Cancel a MySQL/MariaDB statement by ``KILL QUERY`` from a short-lived side connection.

    Opened directly through the dialect, never borrowed from the pool: the pool may be exhausted
    by the very requests whose statements need cancelling."""
    cargs, cparams = engine.dialect.create_connect_args(engine.url)
    side = engine.dialect.loaded_dbapi.connect(*cargs, **cparams)
    try:
        cur = side.cursor()
        cur.execute(f"KILL QUERY {int(thread_id)}")
        cur.close()
    finally:
        side.close()


def statement_cancel(sc: sa.Connection) -> Callable[[], None]:
    """The driver call that aborts the statement in flight on ``sc`` from another thread."""
    dialect = sc.dialect.name
    dbapi_conn = sc.connection.dbapi_connection
    if dbapi_conn is None:
        raise RuntimeError("control-plane connection has no live DBAPI connection")
    if dialect == "postgresql":
        return dbapi_conn.cancel  # psycopg 3: sends a cancel request on a separate socket
    if dialect in ("sqlite", "duckdb"):
        return dbapi_conn.interrupt
    if dialect == "oracle":
        return dbapi_conn.cancel  # python-oracledb: Connection.cancel() from another thread
    if dialect in ("mysql", "mariadb"):
        engine = sc.engine
        thread_id = dbapi_conn.thread_id()
        return lambda: _mysql_kill(engine, thread_id)
    raise ValueError(f"no statement cancel for control-plane dialect {dialect!r}")


# --------------------------------------------------------------------------- #
# LISTEN/NOTIFY (PostgreSQL) — one listener thread per Database
# --------------------------------------------------------------------------- #
_NotifyCallback = Callable[[Any, int, str, str], None]


#: How long closing waits for the LISTEN thread to end before it says so (``_PgListener.close``).
_LISTENER_STOP_S = 10.0
#: How long the LISTEN thread waits on its socket per turn, and before connecting again after a
#: failure (REQ-2006).
_LISTENER_RETRY_S = 5.0
#: Every LISTEN connection's holder in this process, for the resume watch (REQ-2006).
_pg_listeners: "weakref.WeakSet[_PgListener]" = weakref.WeakSet()


def reconnect_listeners() -> list[Callable[[], None]]:
    """How to replace each LISTEN connection of this process (REQ-2006: after a resume)."""
    return [listener.reconnect for listener in list(_pg_listeners)]


def _readable(descriptors: list[int], timeout_s: float) -> set[int]:
    """The ``descriptors`` with something to read (or that have failed: the read then says how),
    waiting up to ``timeout_s`` for the first. ``poll``, never ``select``: select refuses
    descriptor numbers from 1024 up, which a busy worker reaches."""
    waiting = select.poll()
    for fd in descriptors:
        waiting.register(fd, select.POLLIN)
    return {fd for fd, _event in waiting.poll(timeout_s * 1000)}


class _PgListener:
    """Delivers PostgreSQL NOTIFY payloads to registered callbacks.

    A LISTEN outlives the request that registered it, so it runs on a dedicated daemon thread over
    its own autocommit psycopg 3 connection (opened directly, not from the shared pool, which it
    would otherwise hold forever). The thread waits on the connection socket plus a wake pipe with
    ``poll()``, drains what arrived with ``conn.notifies(timeout=0)``, and hands each payload to
    its callback on the event loop that registered it (``call_soon_threadsafe``) — the callbacks
    feed ``asyncio.Queue``s owned by that loop. LISTEN/UNLISTEN are issued on the listener thread
    (the only user of that connection), and ``subscribe`` returns only once the LISTEN is in
    effect.

    REQ-2006: a connection that fails (its server restarted, its peer gave up on it while this VM
    was suspended) is replaced by a new one that LISTENs on every subscribed channel again, and
    so is one :meth:`reconnect` is asked to replace (the resume watch); a NOTIFY sent while no
    connection listened is not delivered. While the server cannot be reached the thread tries
    again every :data:`_LISTENER_RETRY_S`."""

    def __init__(self, engine: Engine) -> None:
        self._engine = engine
        self._lock = threading.Lock()
        self._callbacks: dict[str, list[tuple[_NotifyCallback, Any, Any]]] = {}
        self._commands: list[tuple[str, str, threading.Event, list[BaseException]]] = []
        self._thread: threading.Thread | None = None
        self._wake_r, self._wake_w = os.pipe()
        self._stopping = False
        self._closed = False
        self._reconnect = False
        self._conn: Any = None
        _pg_listeners.add(self)

    def reconnect(self) -> None:
        """Have the listener thread replace its connection (REQ-2006), as after a failure."""
        with self._lock:
            if self._thread is None:
                return  # nothing listens yet; the first subscribe connects
            self._reconnect = True
        os.write(self._wake_w, b"x")

    def _reopen(self) -> Any:
        """On the listener thread: close the connection, open a new one, LISTEN on every
        subscribed channel and return it. One that cannot be opened leaves ``_conn`` None, to try
        again."""
        old, self._conn = self._conn, None
        if old is not None:
            old.close()
        conn = self._connect()
        with self._lock:
            channels = list(self._callbacks)
        cur = conn.cursor()
        for channel in channels:
            cur.execute(f'LISTEN "{channel}"')
        cur.close()
        self._conn = conn
        log.warning("LISTEN connection replaced; listening again on %d channel(s)", len(channels))
        return conn

    def _connect(self) -> Any:
        cargs, cparams = self._engine.dialect.create_connect_args(self._engine.url)
        cparams = {**_tcp_liveness(self._engine.url), **cparams}  # REQ-2006
        conn = self._engine.dialect.loaded_dbapi.connect(*cargs, **cparams)
        conn.autocommit = True
        return conn

    def _ensure_started(self) -> None:
        if self._thread is not None:
            return
        self._conn = self._connect()
        self._thread = threading.Thread(target=self._run, name="provisa-pg-listen", daemon=True)
        self._thread.start()

    def _submit(self, verb: str, channel: str) -> None:
        done = threading.Event()
        errors: list[BaseException] = []
        with self._lock:
            self._ensure_started()
            self._commands.append((verb, channel, done, errors))
        os.write(self._wake_w, b"x")
        if not done.wait(_POOL_WAIT_S):
            raise TimeoutError(f"LISTEN thread did not apply {verb} {channel!r}")
        if errors:
            raise errors[0]

    def subscribe(self, channel: str, callback: _NotifyCallback, owner: Any, loop: Any) -> None:
        with self._lock:
            entries = self._callbacks.setdefault(channel, [])
            first = not entries
            entries.append((callback, owner, loop))
        if first:
            self._submit("LISTEN", channel)

    def unsubscribe(self, channel: str, callback: _NotifyCallback) -> None:
        with self._lock:
            entries = self._callbacks.get(channel, [])
            # Equality, not identity: a bound-method callback is a new object on every access.
            remaining = [e for e in entries if e[0] != callback]
            if len(remaining) == len(entries):
                raise KeyError(f"callback not registered on channel {channel!r}")
            if remaining:
                self._callbacks[channel] = remaining
                return
            del self._callbacks[channel]
        self._submit("UNLISTEN", channel)

    def _apply_commands(self) -> None:
        with self._lock:
            pending, self._commands = self._commands, []
        for verb, channel, done, errors in pending:
            try:
                if self._conn is None:
                    raise ConnectionError(
                        f"the LISTEN connection is down; {verb} {channel!r} not applied"
                    )
                cur = self._conn.cursor()
                cur.execute(f'{verb} "{channel}"')
                cur.close()
            except BaseException as exc:  # handed to the waiting subscriber, which re-raises it
                errors.append(exc)
            finally:
                done.set()

    def _dispatch(self) -> None:
        # timeout=0: consume what the socket already holds (poll() reported it readable) and
        # return, so the loop goes back to waiting on the socket AND the wake pipe.
        for n in self._conn.notifies(timeout=0):
            with self._lock:
                entries = list(self._callbacks.get(n.channel, []))
            for callback, owner, loop in entries:
                try:
                    loop.call_soon_threadsafe(callback, owner, n.pid, n.channel, n.payload)
                except RuntimeError:
                    # The registering loop is closed: its request ended without removing the
                    # listener. Reported and dropped so it is not retried on every notify.
                    log.error(
                        "LISTEN %s: registering loop is closed; dropping its callback", n.channel
                    )
                    with self._lock:
                        self._callbacks[n.channel] = [
                            e for e in self._callbacks.get(n.channel, []) if e[0] != callback
                        ]

    def _run(self) -> None:
        while not self._stopping:
            with self._lock:
                replace, self._reconnect = self._reconnect, False
            try:
                conn = self._conn
                if replace or conn is None:
                    conn = self._reopen()
                    # A command that came while the connection was down: applied on the new one.
                    self._apply_commands()
                sock = conn.fileno()
                ready = _readable([sock, self._wake_r], _LISTENER_RETRY_S)
                if self._wake_r in ready:
                    os.read(self._wake_r, 4096)
                    self._apply_commands()
                if sock in ready:
                    self._dispatch()
            except Exception:
                # REQ-2006: the connection failed or could not be opened. The next turn opens a new
                # one, after waiting on the wake pipe so a server that is down is not hammered.
                log.warning("LISTEN connection lost; connecting again", exc_info=True)
                with self._lock:
                    self._reconnect = True
                if _readable([self._wake_r], _LISTENER_RETRY_S):
                    os.read(self._wake_r, 4096)

    def close(self) -> None:
        """Stop the listener thread, then close what it used: its connection and the wake pipe.
        Closed under a thread still in ``poll()`` or ``os.read()``, a descriptor number goes to
        the next socket the process opens and the thread reads that socket's bytes -- so a thread
        that has not ended within ``_LISTENER_STOP_S`` is named and nothing is closed; a later
        call, once it has ended, closes them."""
        if self._closed:
            return
        self._stopping = True
        os.write(self._wake_w, b"x")
        if self._thread is not None:
            self._thread.join(timeout=_LISTENER_STOP_S)
            if self._thread.is_alive():
                raise RuntimeError(
                    f"LISTEN thread {self._thread.name} did not end within {_LISTENER_STOP_S:g}s; "
                    "its connection and wake pipe are left open while it runs"
                )
        if self._conn is not None:
            self._conn.close()
        os.close(self._wake_r)
        os.close(self._wake_w)
        self._closed = True


# --------------------------------------------------------------------------- #
# pool gate — bounded, deadline-aware wait for a pooled connection
# --------------------------------------------------------------------------- #
class _PoolGate:
    """Bounds concurrent checkouts from one engine and makes the extra borrower wait.

    A sized ``QueuePool`` takes a semaphore of ``size + overflow`` slots, waited on for the
    request's remaining budget (SQLAlchemy's own ``pool_timeout`` is shared engine state and cannot
    be set per caller). A single-connection pool (``StaticPool``/``SingletonThreadPool`` — an
    in-memory SQLite/DuckDB store) takes a re-entrant lock instead: that one connection is not safe
    for concurrent use, so request threads use it one at a time, while a nested acquire on the
    thread already holding it proceeds (the pool hands back the same connection). ``NullPool``
    opens a connection per checkout and has nothing to exhaust.

    A thread waits for its slot blocked (:meth:`slot`); a coroutine waits on a future of its own
    loop (:meth:`take_or_wait`), which goes on running, so the coroutines of that loop that hold
    slots can give them back. Whichever way one was taken, :meth:`give_back` wakes both: a blocked
    thread through the lock, and every waiting coroutine, each of which tries again. No slot is
    handed to a coroutine: its loop may not be running (``connection_loop.CrossLoopLock``)."""

    def __init__(self, engine: Engine) -> None:
        pool = engine.pool
        self._lock: Any = None
        # Re-entrant: the collector can finalize an abandoned checkout, which gives its slot back,
        # on a thread that is inside a section of this lock.
        self._mutex = threading.RLock()
        self._waiters: list[tuple[asyncio.AbstractEventLoop, asyncio.Future[None]]] = []
        if isinstance(pool, (StaticPool, SingletonThreadPool)):
            self._lock = threading.RLock()
        elif isinstance(pool, QueuePool):
            self._lock = threading.BoundedSemaphore(pool.size() + max(pool._max_overflow, 0))
        elif not isinstance(pool, NullPool):
            raise TypeError(f"unsupported control-plane pool {type(pool).__name__}")

    @staticmethod
    def wait_s() -> float:
        """How long this checkout waits for a slot."""
        bounds = (_POOL_WAIT_S, request_deadline.remaining(), _checkout_wait())
        return min(b for b in bounds if b is not None)

    @staticmethod
    def _busy(wait: float) -> PoolBusy:
        return PoolBusy(f"no control-plane connection freed within {wait:.1f}s")

    @contextmanager
    def slot(self) -> Iterator[None]:
        shield = request_deadline.shielded()
        held = False
        try:
            # Taking the slot and giving it back are each a section the request's deadline does
            # not interrupt (REQ-1905): a raise landing after the slot was taken and before this
            # block owned its release would keep it for good. The wait looks for a request ended
            # early itself.
            with shield.lock:
                shield.settle()
                self.take()
                held = True
            yield
        finally:
            with shield.lock:
                shield.settle()
                if held:
                    self.give_back()

    def take(self) -> None:
        """Take a slot, the calling thread blocked until one frees; ``PoolBusy`` when none does in
        time. Called inside the shield."""
        if self._lock is None:
            return
        wait = self.wait_s()
        if not request_deadline.take_turn(self._lock, wait):
            raise self._busy(wait)

    def take_or_wait(self, loop: asyncio.AbstractEventLoop) -> asyncio.Future[None] | None:
        """Take a slot (None), or join the coroutines waiting for one: what wakes the caller.
        Called inside the shield."""
        if self._lock is None:
            return None
        with self._mutex:
            # Tried under the mutex a release wakes the waiters under: a slot freed after this
            # try finds the waiter in the list.
            if self._lock.acquire(blocking=False):
                return None
            freed: asyncio.Future[None] = loop.create_future()
            self._waiters.append((loop, freed))
            return freed

    async def freed(self, waiter: asyncio.Future[None], until: float, wait: float) -> None:
        """Wait, the loop running, until a slot was given back or it is time to look again whether
        the request was ended early (its own error is raised). ``PoolBusy`` once ``until`` (the
        monotonic clock's, ``wait`` after the checkout began) has passed."""
        try:
            left = until - time.monotonic()
            if left <= 0:
                raise self._busy(wait)
            await asyncio.wait({waiter}, timeout=min(left, _ENDED_EARLY_LOOK_S))
        finally:
            with self._mutex:
                self._waiters = [w for w in self._waiters if w[1] is not waiter]
        dl = request_deadline.current()
        if dl is not None and dl.ended_early:
            raise dl.expired_error()

    def give_back(self) -> None:
        """Give a slot back and wake what waits for one. Called inside the shield."""
        if self._lock is None:
            return
        self._lock.release()
        with self._mutex:
            woken, self._waiters = self._waiters, []
        for loop, waiter in woken:
            try:
                loop.call_soon_threadsafe(_wake, waiter)
            except RuntimeError:
                continue  # the waiter's loop closed while it waited: the waiter is gone with it


#: How often a coroutine waiting for a slot looks whether its request was ended early.
_ENDED_EARLY_LOOK_S = 0.25


def _loop_running_here() -> asyncio.AbstractEventLoop | None:
    """The event loop running on this thread; None on one that drives a coroutine without any."""
    try:
        return asyncio.get_running_loop()
    except RuntimeError:
        return None


def _wake(waiter: asyncio.Future[None]) -> None:
    """Wake a coroutine waiting for a slot, unless its wait already ended."""
    if not waiter.done():
        waiter.set_result(None)


_GATES: "weakref.WeakKeyDictionary[Engine, _PoolGate]" = weakref.WeakKeyDictionary()
_GATES_LOCK = threading.Lock()


def _gate_for(engine: Engine) -> _PoolGate:
    with _GATES_LOCK:
        gate = _GATES.get(engine)
        if gate is None:
            gate = _GATES[engine] = _PoolGate(engine)
        return gate


@contextmanager
def bounded_connection(engine: Engine, *, begin: bool = False) -> Iterator[sa.Connection]:
    """A pooled connection from a shared sync ``engine``: the checkout waits for a free slot
    bounded by the request's remaining budget, and statements run on it are cancellable by the
    request deadline via :func:`deadline_execute`. ``begin`` wraps it in a transaction committed
    on exit (``engine.begin()`` semantics)."""
    with _gate_for(engine).slot(), _checked_out(engine, begin=begin) as sc:
        yield sc


def has_free_connection(engine: Engine) -> bool:
    """Whether ``engine``'s pool has a connection free, or frees one in the time a checkout would
    wait for it. Asked of the pool alone: nothing is checked out and nothing is sent."""
    try:
        with _gate_for(engine).slot():
            return True
    except PoolBusy:
        return False


def _closed_if_spoiled(sc: sa.Connection, failure: BaseException) -> bool:
    """Close the connection under ``sc`` when the ``failure`` its work ended with leaves it spoiled
    (``request_deadline.spoiled``): cut by the deadline's raise it is in an unknown protocol state,
    and one a cancel was sent for could have the next borrower's statement cancelled. Whether it
    was. Asked before anything else is sent on a connection whose work failed: one cut in the
    middle of a statement, or of a transaction's BEGIN, refuses a ROLLBACK or a RESET with an
    error of the driver's, which then took the place of the timeout. SQLAlchemy does the same for
    a statement it runs itself; it knows nothing of one sent on the driver directly (a BEGIN, a
    script, a COPY). What it is told afterwards (``sc.rollback()``) sends nothing."""
    if not request_deadline.spoiled(failure):
        return False
    shield = request_deadline.shielded()
    with shield.lock:
        shield.settle()
        sc.invalidate()
    return True


@contextmanager
def _checked_out(engine: Engine, *, begin: bool = False) -> Iterator[sa.Connection]:
    """:func:`bounded_connection`'s connection, for a caller that holds its slot of the gate."""
    shield = request_deadline.shielded()
    scope: Any = None
    sc: Any = None  # the sa.Connection, once checked out
    failure: BaseException | None = None
    try:
        # REQ-1905: checking the connection out, and ending its transaction and handing it
        # back, are each a section the request's deadline does not interrupt.
        with shield.lock:
            shield.settle()
            scope = engine.begin() if begin else engine.connect()
            sc = scope.__enter__()
        yield sc
    except BaseException as exc:
        failure = exc
        raise
    finally:
        with shield.lock:
            shield.settle()
            if sc is None:
                pass  # the checkout itself failed: nothing is held
            elif failure is None:
                scope.__exit__(None, None, None)
            else:
                _closed_if_spoiled(sc, failure)
                scope.__exit__(type(failure), failure, failure.__traceback__)


def _buffered(result: Any) -> Any:
    """Fetch every row of ``result`` now and hand back the same ``CursorResult`` replaying them.

    The driver cursor is drained before the statement's autocommit, as SQLAlchemy's async layer
    buffered every result — SQLite refuses to commit with a statement still in progress, and
    callers read rows after the commit. ``rowcount``/``lastrowid``/``keys()`` are preserved.
    ``_rewind`` is SQLAlchemy's own replay of a fetched rowset onto its result (used for
    ``return_defaults`` + supplemental returning)."""
    if not result.returns_rows:
        return result
    rowcount = result.rowcount
    # The cursor closes with its last row: what it described is kept with the replay.
    described = result.cursor.description if result.cursor is not None else None
    rows = result.fetchall()
    result._rewind(rows)
    result.__dict__["rowcount"] = rowcount
    result.__dict__["described"] = described
    return result


def deadline_execute(sc: sa.Connection, stmt: Any, params: Any = None) -> Any:
    """``sc.execute`` registered with the request deadline (when one is bound), which cancels it
    through the driver when the budget expires. The result is fully buffered (see
    :func:`_buffered`)."""
    if request_deadline.current() is None:
        return _buffered(sc.execute(stmt, params))
    with request_deadline.cancel_on_deadline(statement_cancel(sc)):
        return _buffered(sc.execute(stmt, params))


# --------------------------------------------------------------------------- #
# connection
# --------------------------------------------------------------------------- #
def _bound(value: Any, proc: Callable[[Any], Any], column: Column[Any]) -> Any:
    """``value`` as ``column``'s bind processor ``proc`` makes it. One the column's type does not
    hold is refused naming the column and the type and not the value, which can be of a row the
    reader's rules hide (REQ-2087)."""
    try:
        return proc(value)
    except (ValueError, TypeError, OverflowError):
        pass  # refused below, where the processor's own error is no longer the refusal's context
    raise ValueError(f"column {column.name!r} was given a value that is not of type {column.type}")


def _copy_text(value: Any) -> str:
    """A DBAPI value rendered for a PostgreSQL text/CSV ``COPY`` field."""
    import datetime as _dt

    from psycopg import Binary
    from psycopg.types.json import Json, JsonDumper, Jsonb

    if isinstance(value, Binary):  # a DBAPI Binary wrapper around bytes
        value = value.obj
    if isinstance(value, (Json, Jsonb)):  # the dialect's JSON/JSONB bind processor wraps values
        # psycopg's own text dumper renders the wrapper exactly as it would on the wire.
        return bytes(JsonDumper(Json).dump(value)).decode()  # type: ignore[arg-type]
    if isinstance(value, bool):
        return "t" if value else "f"
    if isinstance(value, (bytes, bytearray, memoryview)):
        return "\\x" + bytes(value).hex()
    if isinstance(value, (list, tuple)):
        return "{" + ",".join(_array_elem(v) for v in value) + "}"
    if isinstance(value, dict):
        return json.dumps(value)
    if isinstance(value, (_dt.datetime, _dt.date, _dt.time)):
        return value.isoformat()
    return str(value)


def _array_elem(value: Any) -> str:
    if value is None:
        return "NULL"
    if isinstance(value, (list, tuple)):
        return _copy_text(value)
    body = _copy_text(value).replace("\\", "\\\\").replace('"', '\\"')
    return f'"{body}"'


def _singlestore_field(value: Any, proc: Any) -> str:
    """One field rendered for SingleStore ``LOAD DATA`` (REQ-990): the default tab-separated,
    backslash-escaped text format. NULL is ``\\N`` (distinct from an empty string, which is an empty
    field); the value is rendered through its column type's bind processor first (JSON serialises,
    Decimal/`datetime` keep their exact text), then the format's special characters are escaped so
    the row round-trips byte-for-byte."""
    if value is None:
        return "\\N"
    if proc is not None:
        value = proc(value)
    return (
        _copy_text(value)
        .replace("\\", "\\\\")
        .replace("\t", "\\t")
        .replace("\n", "\\n")
        .replace("\r", "\\r")
    )


def _singlestore_tsv_chunks(
    rows: list[dict[str, Any]],
    colnames: list[str],
    procs: list[Any],
    *,
    chunk_bytes: int = 262_144,
) -> "Iterator[bytes]":
    """``rows`` as UTF-8 byte chunks of the SingleStore ``LOAD DATA`` TSV, flushed at ``chunk_bytes``
    (~256 KiB) so a large batch never materialises a second full copy and each wire packet stays
    under the client's cap."""
    buf = bytearray()
    for r in rows:
        line = "\t".join(_singlestore_field(r.get(cn), proc) for cn, proc in zip(colnames, procs))
        buf += (line + "\n").encode("utf-8")
        if len(buf) >= chunk_bytes:
            yield bytes(buf)
            buf = bytearray()
    if buf:
        yield bytes(buf)


def singlestore_load_data(
    dbapi_conn: Any, dialect: Any, table: Table, rows: list[dict[str, Any]]
) -> None:
    """Stream ``rows`` into ``table`` via ``LOAD DATA LOCAL INFILE ':stream:'`` through the
    singlestoredb client (REQ-990) — the ONE SingleStore bulk write, shared by the store writer,
    the replica build target and the engine's own land. Tab-separated, backslash-escaped, ``\\N``
    for NULL so a NULL stays distinct from an empty string; each value is rendered through its
    column type's bind processor first (JSON serialises, Decimal/`datetime` keep their exact text).
    The rows are emitted as bounded byte chunks so a large batch never materialises a second full
    copy, and the client caps each wire packet. A refused LOCAL INFILE raises by name — never
    executemany. The caller commits."""
    colnames = [c.name for c in table.columns]
    procs = [c.type.dialect_impl(dialect).bind_processor(dialect) for c in table.columns]
    qualified = f"`{table.schema}`.`{table.name}`" if table.schema else f"`{table.name}`"
    cols_sql = ", ".join(f"`{cn}`" for cn in colnames)
    load_sql = f"LOAD DATA LOCAL INFILE ':stream:' INTO TABLE {qualified} ({cols_sql})"
    try:
        dbapi_conn.query(load_sql, infile_stream=_singlestore_tsv_chunks(rows, colnames, procs))
    except Exception as exc:  # noqa: BLE001 — re-raised by name; never silently downgraded
        msg = str(exc).lower()
        if "local infile" in msg or "local_infile" in msg or "load_local" in msg:
            raise RuntimeError(
                f"SingleStore bulk load into {qualified} was refused: LOAD DATA LOCAL INFILE is "
                f"not permitted (enable local_infile on the connection and server) — {exc}"
            ) from exc
        raise


class StoreSideViolation(RuntimeError):
    """A statement on one store's handle touched another store's tables (REQ-1922): the model
    store (``model_db``), an org region's state store (``tenant_db``) and its record
    (``record_db``) are separate databases in a region deployment, and the deployment's own state
    (``platform_state_db``) is no org's, so such a statement could not run there."""

    def __init__(self, handle: str, holds: str, tables: frozenset[str]) -> None:
        from provisa.core.store_sides import (
            HANDLE,
            PLATFORM_ADMIN_SIDE,
            PLATFORM_STATE_SIDE,
            side_of,
        )

        def _use(side: str) -> str:
            # The deployment has one platform-state handle; every other side is an org's.
            whose = (
                "the deployment's"
                if side in (PLATFORM_STATE_SIDE, PLATFORM_ADMIN_SIDE)
                else "the org's"
            )
            return f"{whose} {HANDLE[side]}"

        said = "; ".join(
            f"{t} is a {side_of(t)} table, use {_use(side_of(t))}" for t in sorted(tables)
        )
        super().__init__(
            f"{said} (read through the {handle!r} handle, which holds the {holds} store)"
        )


class Connection:
    """asyncpg-shaped wrapper over a synchronous SQLAlchemy :class:`sqlalchemy.Connection`.

    Every method is ``async def`` only to keep the awaitable call-site contract; each body runs
    synchronously on the calling request thread."""

    def __init__(
        self, sc: sa.Connection, caps: Capabilities, database: "Database | None" = None
    ) -> None:
        self._sc = sc
        self.capabilities = caps
        self._tx_depth = 0
        self._cancel: Callable[[], None] | None = None
        # REQ-1524: the Database this connection came from, when it holds an environment's model.
        self._model_db = database if database is not None and database.model is not None else None
        # REQ-1922: the store this connection's handle holds ("model" / "state"), or None.
        self._holds = database.holds if database is not None else None
        self._handle = database.name if database is not None else ""
        # REQ-2403: the registry tables written since the last commit (registry_generation).
        self._registry_writes: set[str] = set()
        # PgBouncer (REQ-828): session-level SET search_path is wiped by DISCARD ALL between
        # acquire() and the first transaction.  Stored here so _cancellable() and transaction()
        # set it (SET LOCAL) in the BEGIN of every server transaction instead.
        self._search_path = database.search_path if database is not None else None
        # REQ-2006: when a statement last finished here (monotonic): a lock's block that works on
        # this connection is getting on while this moves (_bounded_hold).
        self.last_statement_at = 0.0

    @property
    def sa_connection(self) -> sa.Connection:
        """The SQLAlchemy connection this wraps."""
        return self._sc

    @property
    def holds(self) -> str | None:
        """The store side this connection's handle holds (REQ-1922), or None for an unguarded one."""
        return self._holds

    def over(self, database: "Database") -> bool:
        """Whether ``database``'s handle is over the engine this connection came from — one
        database keeping both sides (REQ-1922: the implicit region keeps its state and record
        with the model)."""
        return database.engine is self._sc.engine

    def as_handle(self, database: "Database") -> "Connection":
        """This connection — its transaction — guarded as ``database``'s handle, for a handle
        over the same engine (:meth:`over`). A second connection to that database would wait on
        this one's open transaction: on SQLite, 'database is locked'."""
        if not self.over(database):
            raise ValueError(
                f"the {database.name!r} handle is over another engine than this connection's"
            )
        view = Connection(self._sc, self.capabilities, database)
        view._tx_depth = self._tx_depth
        view._registry_writes = self._registry_writes  # one transaction, committed here
        return view

    def _announce_registry_writes(self) -> None:
        """REQ-2403: the transaction that wrote a registered source, table or column committed:
        this process's registry generation moves."""
        if self._registry_writes:
            self._registry_writes.clear()
            registry_generation.advance()

    def _record_write(
        self,
        target: tuple[str, str, str | None] | None,
        rowcount: int,
        updated: frozenset[str] | None = None,
    ) -> None:
        """REQ-1524: a write that changed a row of the model is recorded for its commit
        (``provisa.core.model_change``). A rowcount the driver does not report (-1) counts as a
        change; 0 does not. A write of the registry, through whichever handle, is also noted for
        the generation its commit moves (REQ-2403), unless ``updated``, the columns it is known to
        set, are none the registry carries."""
        if target is None or rowcount == 0:
            return
        if registry_generation.carries(target[1], updated):
            self._registry_writes.add(target[1])
        if self._model_db is None:
            return
        from provisa.core import model_change

        verb, table, schema = target
        assert self._model_db.model is not None
        model_change.record(self._model_db, self._model_db.model, verb, table, schema)

    def _statement_cancel(self) -> Callable[[], None]:
        if self._cancel is None:
            self._cancel = statement_cancel(self._sc)
        return self._cancel

    @contextmanager
    def _cancellable(self) -> Iterator[None]:
        """Register the statement about to run with the request deadline, if one is bound.
        Outside a request (startup, background work) there is no budget and nothing to cancel.

        A statement that fails OUTSIDE an explicit ``transaction()`` is rolled back at once: the
        asyncpg contract this class keeps is per-statement autocommit, where a caught failure
        (a duplicate-key INSERT a caller treats as its success case) leaves the connection usable.
        Without the rollback PostgreSQL keeps the implicit transaction aborted and refuses every
        later statement on this connection with "current transaction is aborted".

        The org's search_path is set in the BEGIN that opens the transaction the statement runs
        in (REQ-828, :func:`_scope_transactions`): no round trip of its own. Applied at every
        depth: inside :meth:`transaction` the block's first statement opens it, and once it is
        open nothing more is sent.

        Exception: in autocommit mode (read_alone, REQ-2176) psycopg 3 sends no BEGIN, so a
        session-level SET is used instead; acquire() resets it on checkin (RESET search_path) so
        it never leaks to another checkout."""
        if self._search_path and self.capabilities.dialect == "postgresql":
            driver = _driver_connection(self._sc)
            if not driver.autocommit:
                _scope_transactions(self._sc, self._search_path)
            elif self._tx_depth == 0:
                # Autocommit mode (read_alone, REQ-2176): psycopg3 runs each driver call as
                # its own implicit transaction, with no BEGIN to carry SET LOCAL.  Use
                # session-level SET here; acquire() resets it with RESET search_path before
                # checkin (safe against PgBouncer DISCARD ALL: that cannot land between two
                # calls on a held connection).
                self._sc.exec_driver_sql(f'SET search_path TO "{self._search_path}"')
        try:
            if request_deadline.current() is None:
                yield
            else:
                with request_deadline.cancel_on_deadline(self._statement_cancel()):
                    yield
        except BaseException as exc:
            if _closed_if_spoiled(self._sc, exc):
                self._cancel = None  # it was that connection's
            if self._tx_depth == 0:
                self._sc.rollback()
            raise
        finally:
            self.last_statement_at = time.monotonic()

    def _exec(self, stmt: Any, params: Any = None) -> Any:
        if self._holds is not None:
            from provisa.core.store_sides import foreign_tables

            foreign = foreign_tables(self._holds, stmt)
            if foreign:
                raise StoreSideViolation(self._handle, self._holds, foreign)
        with self._cancellable():
            result = _buffered(self._sc.execute(stmt, params))
        from provisa.core.model_change import core_target, raw_target, updated_columns

        target = raw_target(stmt.text) if isinstance(stmt, sa.TextClause) else core_target(stmt)
        rowcount = getattr(result, "rowcount", -1)
        self._record_write(
            target, -1 if rowcount is None else rowcount, updated_columns(stmt, params)
        )
        return result

    def _run(
        self, sql: str, args: tuple, *, bind_as_given: bool = False, prepared: bool = True
    ) -> Any:
        from provisa.core.env_reference_guard import check_raw

        check_raw(sql, args)  # REQ-1557: a raw write is a write like any other
        stmt, params = _translate(sql, args, self.capabilities.dialect, bind_as_given=bind_as_given)
        if prepared or self.capabilities.dialect != "postgresql":
            return self._exec(text(stmt), params)
        with _unprepared(self._sc):
            return self._exec(text(stmt), params)

    def _commit_if_autocommit(self) -> None:
        if self._tx_depth == 0:
            self._sc.commit()
            self._announce_registry_writes()

    # Async only to keep the awaitable call-site contract; runs synchronously on the request thread.
    async def execute(self, sql: str, *args: Any) -> str:
        # No-arg DDL scripts (multiple statements) run as one simple-protocol script.
        # Parameterized statements never reach here as multi-statement (they carry args).
        if not args and _is_multi_statement(sql):
            self._execute_script(sql)
            self._commit_if_autocommit()
            return ""
        result = self._run(sql, args)
        rowcount = result.rowcount if result.rowcount is not None else -1
        self._commit_if_autocommit()
        return _status(sql, rowcount)

    # Async only to keep the awaitable call-site contract; runs synchronously on the request thread.
    async def executemany(self, sql: str, args_seq: list) -> None:
        from provisa.core.env_reference_guard import check_raw

        for row in args_seq:
            check_raw(sql, tuple(row))  # REQ-1557
        dialect = self.capabilities.dialect
        stmt, _ = _translate(sql, tuple(args_seq[0]) if args_seq else (), dialect)
        param_list = [_translate(sql, tuple(row), dialect)[1] for row in args_seq]
        if param_list:
            self._exec(text(stmt), param_list)
        self._commit_if_autocommit()

    # Async only to keep the awaitable call-site contract; runs synchronously on the request thread.
    async def fetch(self, sql: str, *args: Any) -> list[Row]:
        result = self._run(sql, args)
        rows = [Row(r) for r in result.fetchall()]
        self._commit_if_autocommit()
        return rows

    # Async only to keep the awaitable call-site contract; runs synchronously on the request thread.
    async def fetch_with_columns(
        self, sql: str, *args: Any, bind_as_given: bool = False, prepared: bool = True
    ) -> tuple[list[str], list[Row]]:
        """Rows plus the result's column names — known even when no row comes back.
        ``bind_as_given``: see :func:`_translate`. ``prepared=False``: a statement run once, which
        PostgreSQL does not keep (:func:`_unprepared`)."""
        result = self._run(sql, args, bind_as_given=bind_as_given, prepared=prepared)
        columns = list(result.keys())
        rows = [Row(r) for r in result.fetchall()]
        self._commit_if_autocommit()
        return columns, rows

    async def fetch_described(
        self, sql: str, *args: Any, bind_as_given: bool = False, prepared: bool = True
    ) -> tuple[list[str], list[int], list[Row]]:
        """:meth:`fetch_with_columns` with each column's type oid, as PostgreSQL described it."""
        from psycopg.types.json import JsonLoader
        from psycopg.types.string import TextLoader

        # A client is sent json as PostgreSQL wrote it, which a value parsed here would not be.
        driver = self._sc.connection.driver_connection
        assert driver is not None  # a statement of this connection is running on it
        adapters = driver.adapters
        adapters.register_loader("json", TextLoader)
        try:
            result = self._run(sql, args, bind_as_given=bind_as_given, prepared=prepared)
        finally:
            adapters.register_loader("json", JsonLoader)
        columns = list(result.keys())
        oids = [int(d[1]) for d in result.__dict__["described"]]
        rows = [Row(r) for r in result.fetchall()]
        self._commit_if_autocommit()
        return columns, oids, rows

    # Async only to keep the awaitable call-site contract; runs synchronously on the request thread.
    async def fetchrow(self, sql: str, *args: Any) -> Row | None:
        result = self._run(sql, args)
        r = result.fetchone()
        self._commit_if_autocommit()
        return Row(r) if r is not None else None

    # Async only to keep the awaitable call-site contract; runs synchronously on the request thread.
    async def fetchval(self, sql: str, *args: Any, column: int = 0) -> Any:
        result = self._run(sql, args)
        r = result.fetchone()
        self._commit_if_autocommit()
        return r[column] if r is not None else None

    # Async only to keep the awaitable call-site contract; runs synchronously on the request thread.
    async def run_sync(self, fn: Callable[[sa.Connection], Any]) -> Any:
        """Run ``fn`` on this connection's own SQLAlchemy connection, in its transaction, and
        return what it returns. For a synchronous helper (``add_missing_columns``) whose work
        belongs to the block already holding this connection: a second checkout from the engine
        would wait on the pool this holder is part of, and a small pool deadlocks when every holder
        does so at once (REQ-1900). Outside :meth:`transaction` it commits, as every statement
        here does."""
        with self._cancellable():
            out = fn(self._sc)
        self._commit_if_autocommit()
        return out

    # Async only to keep the awaitable call-site contract; runs synchronously on the request thread.
    async def reflect_columns(self, table: str, schema: str | None = None) -> list[dict]:
        """Portable column reflection via the SQLAlchemy Inspector — replaces raw
        ``information_schema`` queries so it runs on any backend. Returns one dict per
        column: ``{column_name, data_type, is_primary_key}``. ``data_type`` is the
        lowercased SQL type name: a json, jsonb or array column keeps its own type.

        ``schema`` is the org-isolation schema; it is honoured only on schema-capable
        backends (``capabilities.schemas``) and ignored on schema-less ones (SQLite),
        so callers pass the org schema unconditionally and the dialect decision stays
        inside the abstraction."""
        from sqlalchemy import inspect as _sa_inspect

        eff_schema = schema if self.capabilities.schemas else None
        with self._cancellable():  # the transaction the Inspector opens is scoped (REQ-828)
            insp = _sa_inspect(self._sc)
            pk = set(
                insp.get_pk_constraint(table, schema=eff_schema).get("constrained_columns") or []
            )
            out = self._column_records(
                insp.get_columns(table, schema=eff_schema), pk, table, eff_schema
            )
        self._commit_if_autocommit()
        return out

    # Async only to keep the awaitable call-site contract; runs synchronously on the request thread.
    async def reflect_columns_many(
        self, tables: list[str], schema: str | None = None
    ) -> dict[str, list[dict]]:
        """:meth:`reflect_columns` of several relations of one schema, read in one pass: each
        relation's columns by name. One Inspector reads them all, so the catalog-wide lookups it
        makes for every reflection (PostgreSQL's domains and enums, a scan of ``pg_type``) are made
        once, where a call per relation made them once per relation. A relation that does not
        exist has no entry: the caller decides whether that is a refusal."""
        from sqlalchemy import inspect as _sa_inspect
        from sqlalchemy.engine.reflection import ObjectKind

        eff_schema = schema if self.capabilities.schemas else None
        names = list(dict.fromkeys(tables))
        reflected: dict[str, list[dict]] = {}
        # The Inspector's catalog reads open a transaction like any statement here: opened by
        # _cancellable it is scoped to the org search_path and, outside transaction(), committed,
        # so no later statement runs in a transaction psycopg opened on the role's default path
        # (REQ-828; the Linux install's meta seed: relation "registered_tables" does not exist).
        with self._cancellable():
            insp = _sa_inspect(self._sc)
            # ObjectKind.ANY: views (the meta schema's relations are) as well as tables.
            columns = insp.get_multi_columns(
                schema=eff_schema, filter_names=names, kind=ObjectKind.ANY
            )
            pks = insp.get_multi_pk_constraint(
                schema=eff_schema, filter_names=names, kind=ObjectKind.ANY
            )
            for name in names:
                key = (eff_schema, name)
                if key in columns:
                    pk = set((pks.get(key) or {}).get("constrained_columns") or [])
                    reflected[name] = self._column_records(columns[key], pk, name, eff_schema)
        self._commit_if_autocommit()
        return reflected

    def _column_records(
        self, columns: list[Any], pk: set[str], table: str, eff_schema: str | None
    ) -> list[dict]:
        """The Inspector's columns of ``table`` as :meth:`reflect_columns` returns them."""
        is_sqlite = self.capabilities.dialect == "sqlite"

        # SQLite does not type VIEW columns, so the Inspector reports NullType (→ "null") for the
        # meta-table views. Rather than default such a column to string, analyze the actual data
        # in-line with SQL (``typeof``) and pick the best match; storage classes map cleanly.
        _SQLITE_STORAGE = {"integer": "integer", "real": "double", "text": "text", "blob": "blob"}
        sync_conn = self._sc
        ref = f'"{table}"' if eff_schema is None else f'"{eff_schema}"."{table}"'

        def _infer_sqlite(col: str) -> str:
            # A column with no non-null sample (empty table / all-null) yields no row — the
            # storage class is genuinely undetermined, so "text" is the neutral class. This is
            # the design-mandated default (REQ-947 design-time typing), not error-swallowing.
            row = sync_conn.exec_driver_sql(
                f'SELECT typeof("{col}") FROM {ref} WHERE "{col}" IS NOT NULL LIMIT 1'
            ).fetchone()
            return _SQLITE_STORAGE.get(row[0], "text") if row else "text"

        cols: list[dict] = []
        for c in columns:
            # The column's own type: a JSON column is registered json or jsonb, an array its array
            # spelling, so each is declared as the value it is served as (an object, an array).
            type_name = str(c["type"]).split("(")[0].strip().lower()
            if is_sqlite and type_name in ("null", "nulltype", ""):
                type_name = _infer_sqlite(c["name"])
            cols.append(
                {
                    "column_name": c["name"],
                    "data_type": type_name,
                    "is_primary_key": c["name"] in pk,
                }
            )
        return cols

    # -- advisory locks (dialect-portable; a no-op where the backend has none) --
    # Async only to keep the awaitable call-site contract; runs synchronously on the request thread.
    async def advisory_xact_lock(self, key: int, wait_s: float = CONTROL_PLANE_LOCK_WAIT_S) -> None:
        """Take a transaction-scoped advisory lock keyed by ``key`` (auto-released at commit),
        waiting at most ``wait_s`` for another session to free it; past that,
        :class:`AdvisoryLockTimeout` names the holders (REQ-2006). A no-op on backends without
        advisory locks — single-writer file DBs (SQLite) need none."""
        caps = self.capabilities
        if not caps.advisory_lock:
            return
        if caps.dialect == "postgresql":
            try:
                await self.execute(_transaction_lock_sql(key, wait_s, None))
            except OperationalError as exc:
                refused = _transaction_lock_refused(exc, self._sc.engine, key, wait_s)
                if refused is None:
                    raise
                raise refused from exc
        elif caps.dialect in ("mysql", "mariadb"):
            await self._mysql_get_lock(key, wait_s)

    async def _mysql_get_lock(self, key: int, wait_s: float) -> None:
        if not await self.fetchval(f"SELECT GET_LOCK('{key}', {int(wait_s)})"):
            holder = await self.fetchval(f"SELECT IS_USED_LOCK('{key}')")
            raise AdvisoryLockTimeout(key, wait_s, [f"connection {holder}"] if holder else [])

    @asynccontextmanager
    async def advisory_lock(
        self,
        key: int,
        wait_s: float = CONTROL_PLANE_LOCK_WAIT_S,
        hold_s: float = CONTROL_PLANE_LOCK_HOLD_S,
    ) -> "AsyncGenerator[Connection]":
        """Hold a session advisory lock keyed by ``key`` for the ``with`` block, released on exit,
        waiting at most ``wait_s`` for another session to free it; past that,
        :class:`AdvisoryLockTimeout` names the holders (REQ-2006). A block that finishes no
        statement on this connection for ``hold_s`` gives the lock up and ends with
        :class:`AdvisoryLockHoldExpired`, its connection with it (:func:`_bounded_hold`); one whose
        work is elsewhere says how long that may take. A no-op on backends without advisory locks.
        On PostgreSQL the lock is taken on a session of its own on the server itself
        (:func:`control_plane_lock_connection`), not on this pooled connection, so it holds across
        this connection's transactions even behind PgBouncer, and ends with the block: no pooled
        session is left holding it."""
        caps = self.capabilities
        if not caps.advisory_lock:
            yield self
            return
        if caps.dialect == "postgresql":
            with (
                control_plane_lock_connection(self._sc.engine) as lock,
                pg_session_lock(lock, key, wait_s, hold_s, works_on=self),
            ):
                yield self
            return
        await self._mysql_get_lock(key, wait_s)
        try:
            yield self
        finally:
            await self.execute(f"SELECT RELEASE_LOCK('{key}')")

    # -- portable Core helpers (dialect-agnostic; used by migrated repositories) --
    def _execute_core(self, stmt: Any) -> Any:
        from provisa.core.env_secrets import guard_statement
        from provisa.core.meta_rls import apply_meta_tenant_guard
        from provisa.core.model_row_rules import narrowing_of

        guarded = apply_meta_tenant_guard(guard_statement(stmt))
        self._refuse_edit_of_operator_row(guarded)  # REQ-1557
        narrowing = narrowing_of(guarded, self.capabilities.dialect)  # REQ-2188
        result = (
            self._exec(guarded) if narrowing is None else self._exec_narrowed(guarded, narrowing)
        )
        self._commit_if_autocommit()
        return result

    def _refuse_edit_of_operator_row(self, stmt: Any) -> None:
        """REQ-1557: refuse a held organization's member's UPDATE of a row that carries a
        reference to the server's environment (the operator's object), having written nothing."""
        from provisa.core.env_reference_guard import check_edited, edit_to_check

        query = edit_to_check(stmt)
        if query is not None:
            check_edited(stmt.table, self._exec(query).fetchall())

    def _count_rows(self, table: Any, *where: Any) -> int:
        from sqlalchemy import func, select as _select

        return self._exec(
            _select(func.count()).select_from(table).where(*[w for w in where if w is not None])
        ).scalar_one()

    async def require_admitted(self, stmt: Any) -> None:
        """REQ-2188: hold ``stmt``, an UPDATE or DELETE this write does not itself run, to the acting
        role's rule: a write stored on another row that belongs to the row ``stmt`` names (a
        contract, kept on its table, belongs to its product). Refused by name, writing nothing."""
        from provisa.core.meta_rls import apply_meta_tenant_guard
        from provisa.core.model_row_rules import narrowing_of

        guarded = apply_meta_tenant_guard(stmt)
        narrowing = narrowing_of(guarded, self.capabilities.dialect)
        if narrowing is not None:
            self._admit(guarded, narrowing)

    def _admit(self, stmt: Any, narrowing: Any) -> int:
        """Refuse ``stmt`` when a row it matches is outside the rule; how many rows it matches."""
        from provisa.core.model_row_rules import refused

        where = stmt.whereclause
        matched = self._count_rows(stmt.table, where)
        if self._count_rows(stmt.table, where, narrowing.predicate) < matched:
            raise refused(narrowing)
        return matched

    def _exec_narrowed(self, stmt: Any, narrowing: Any) -> Any:
        """REQ-2188: ``stmt`` held to the acting role's rule, in effect UPDATE ... WHERE id = ? AND
        (rule). All of it or none: every row it matches is admitted, or it is refused by name
        having written nothing. The count and the write are one transaction: the caller's, or, on
        an autocommit connection, one that ends with this statement. Zero rows written after the
        rows were admitted means they moved out of the rule meanwhile, which is the same refusal;
        a row that matched nothing at all is not one."""
        from provisa.core.model_row_rules import refused

        try:
            matched = self._admit(stmt, narrowing)
            result = self._exec(stmt.where(narrowing.predicate))
            if matched and result.rowcount == 0:
                raise refused(narrowing)
        except BaseException:
            if self._tx_depth == 0:
                self._sc.rollback()
            raise
        return result

    # Async only to keep the awaitable call-site contract; runs synchronously on the request thread.
    async def has_table(self, table: str, schema: str | None = None) -> bool:
        """Whether ``schema.table`` is in this database's catalog, read through SQLAlchemy's
        inspector in the backend's own dialect: absent is False; a catalog that cannot be read
        raises. ``schema`` is ignored on a schema-less backend (SQLite), as elsewhere here."""
        from sqlalchemy import inspect as _sa_inspect

        eff_schema = schema if self.capabilities.schemas else None
        with self._cancellable():  # the transaction the Inspector opens is scoped (REQ-828)
            out = bool(_sa_inspect(self._sc).has_table(table, schema=eff_schema))
        self._commit_if_autocommit()
        return out

    # Async only to keep the awaitable call-site contract; runs synchronously on the request thread.
    async def read_alone(self, stmt: Any) -> Any:
        """:meth:`execute_core` for a read outside any transaction: sent alone, in autocommit
        (``_alone``), one round trip -- for a read made on every request (REQ-2176's graph session
        row). Its rows are buffered, as every result here is."""
        assert self._tx_depth == 0, "read_alone reads outside a transaction"
        if not _alone(self._sc):
            return self._execute_core(stmt)
        with _autocommit(self._sc):
            return self._execute_core(stmt)

    async def execute_core(self, stmt: Any) -> Any:
        """Execute a SQLAlchemy Core statement (select/insert/update/delete)
        and return the CursorResult. Autocommits outside a transaction.

        REQ-828: every control-plane statement passes through the app-layer meta-RLS guard here —
        the single, un-bypassable seam that enforces tenant isolation store-independently (a no-op
        when no tenant is in scope).

        REQ-1525: and through the credential-literal guard, which refuses a write that would put a
        credential into a carried field. It sits here rather than at the commit because REQ-1524
        forbids a failed commit from failing the change it observes — refusing at commit time would
        leave the secret in the database and the repository permanently behind."""
        return self._execute_core(stmt)

    # Async only to keep the awaitable call-site contract; runs synchronously on the calling thread.
    async def execute_core_many(self, stmt: Any, rows: list[dict[str, Any]]) -> None:
        """Execute a Core INSERT once for every parameter set in ``rows`` (executemany): the
        statement is compiled once whatever the batch size, where ``insert().values([...])``
        compiles every row's binds into the statement. Passes the same guards as
        :meth:`execute_core`. Autocommits outside a transaction; a no-op for an empty batch."""
        if not rows:
            return
        from provisa.core.env_secrets import guard_rows, guard_statement
        from provisa.core.meta_rls import apply_meta_tenant_guard

        guard_rows(stmt, rows)  # REQ-1525: the values travel beside the statement
        self._exec(apply_meta_tenant_guard(guard_statement(stmt)), rows)
        self._commit_if_autocommit()

    # Async only to keep the awaitable call-site contract; runs synchronously on the request thread.
    async def copy_binary(self, table: Table, columns: list[str], rows: bytes) -> None:
        """REQ-2394: append ``rows``, already PostgreSQL's binary COPY of ``columns``, to ``table``
        in the block's transaction: the values are in no statement and no parameter, and no row is
        a Python object. PostgreSQL alone, and only inside :meth:`transaction`."""
        if self.capabilities.dialect != "postgresql" or self._tx_depth == 0:
            raise RuntimeError("a binary COPY runs in a transaction of a PostgreSQL store")
        qualified = f'"{table.schema}"."{table.name}"' if table.schema else f'"{table.name}"'
        named = ", ".join(f'"{column}"' for column in columns)
        dbapi_conn = self._sc.connection.dbapi_connection
        assert dbapi_conn is not None
        cur = dbapi_conn.cursor()
        try:
            with self._cancellable():
                with cur.copy(
                    f"COPY {qualified} ({named}) FROM STDIN WITH (FORMAT binary)"
                ) as copy:
                    copy.write(rows)
        finally:
            cur.close()

    async def bulk_copy(self, table: Table, rows: list[dict[str, Any]]) -> int:
        """Bulk-ingest ``rows`` into ``table`` via the store's fastest columnar / bulk path (REQ-990).

        The path is chosen from the dialect capability — explicit, never a silent fallback:
        - PostgreSQL: ``COPY ... FROM STDIN`` (CSV) — one statement streaming every row, no
          per-row statement. Each value is first passed through its column type's bind processor
          (JSON columns serialize, arrays stay lists), then rendered as a COPY field.
        - Every other relational backend: a single ``executemany`` Core INSERT (one prepared
          statement, N parameter sets) — still a bulk path, never a per-row loop.

        Rows are normalized to the table's column order; a key absent from a row lands as NULL.
        Returns the number of rows ingested. A no-op for an empty batch."""
        if not rows:
            return 0
        from provisa.core.env_secrets import guard_rows

        guard_rows(table, rows)  # REQ-1525: a bulk load is a write like any other
        colnames = [c.name for c in table.columns]
        if self.capabilities.dialect == "postgresql":
            dialect = self._sc.dialect
            # The dialect's own implementation of each type — what the statement compiler binds
            # with (generic Numeric's processor would round-trip Decimal through float).
            procs = [c.type.dialect_impl(dialect).bind_processor(dialect) for c in table.columns]
            buf = io.StringIO()
            for r in rows:
                fields: list[str] = []
                for column, proc in zip(table.columns, procs):
                    v = r.get(column.name)
                    if v is not None and proc is not None:
                        v = _bound(v, proc, column)
                    # CSV COPY: NULL is an unquoted empty field; every value is quoted, so an
                    # empty string ("") stays distinct from NULL.
                    fields.append("" if v is None else '"' + _copy_text(v).replace('"', '""') + '"')
                buf.write(",".join(fields) + "\n")
            qualified = f'"{table.schema}"."{table.name}"' if table.schema else f'"{table.name}"'
            cols_sql = ", ".join(f'"{cn}"' for cn in colnames)
            copy_sql = f"COPY {qualified} ({cols_sql}) FROM STDIN WITH (FORMAT csv)"
            buf.seek(0)
            dbapi_conn = self._sc.connection.dbapi_connection
            assert dbapi_conn is not None
            cur = dbapi_conn.cursor()
            try:
                with self._cancellable():
                    with cur.copy(copy_sql) as copy:
                        copy.write(buf.getvalue())
            finally:
                cur.close()
            if self._tx_depth == 0:
                # COPY ran via a direct DBAPI cursor, bypassing SA's autobegin tracking.
                # SA's commit() is a no-op here (no active autobegin), leaving psycopg3 in
                # INTRANS. Commit via the driver so the connection is IDLE before pool return.
                driver_conn = self._sc.connection.driver_connection
                assert driver_conn is not None
                driver_conn.commit()
            self._commit_if_autocommit()
            return len(rows)
        if self.capabilities.dialect == "singlestoredb":
            # REQ-990: SingleStore's bulk path is a streaming LOAD DATA LOCAL INFILE — one statement
            # that streams every row in memory through the singlestoredb client (no temp file, no
            # per-row INSERT). Never falls back to executemany: a refused local-infile raises by name.
            return self._bulk_load_singlestore(table, rows)
        param_list = [{cn: r.get(cn) for cn in colnames} for r in rows]
        self._exec(table.insert(), param_list)
        self._commit_if_autocommit()
        return len(param_list)

    def _bulk_load_singlestore(self, table: Table, rows: list[dict[str, Any]]) -> int:
        """Stream ``rows`` into ``table`` through :func:`singlestore_load_data` on this connection's
        own DBAPI connection, cancellable with the request (REQ-990)."""
        dbapi_conn = self._sc.connection.dbapi_connection
        assert dbapi_conn is not None
        with self._cancellable():
            singlestore_load_data(dbapi_conn, self._sc.dialect, table, rows)
        self._commit_if_autocommit()
        return len(rows)

    # Async only to keep the awaitable call-site contract; runs synchronously on the request thread.
    async def upsert(
        self,
        table: Table,
        values: dict[str, Any],
        *,
        index_elements: list[str],
        update_columns: list[str] | None = None,
        set_extra: dict[str, Any] | None = None,
    ) -> None:
        """Upsert a row, dialect-AGNOSTICALLY: UPDATE by the conflict keys, and INSERT if no row
        matched. Uses only generic Core (update/insert/select) — no dialect-specific ON CONFLICT /
        MERGE / ON DUPLICATE KEY, so it works on EVERY SQLAlchemy backend, not an enumerated few.

        ``update_columns`` defaults to all inserted columns except the conflict keys; an empty list
        means DO NOTHING (insert-if-absent). ``set_extra`` adds/overrides set assignments with Core
        expressions (e.g. ``{"version": table.c.version + 1}``)."""
        from sqlalchemy import (
            and_,
            insert as _insert,
            literal,
            select as _select,
            update as _update,
        )
        from sqlalchemy.exc import IntegrityError

        from provisa.core.env_secrets import guard_statement
        from provisa.core.meta_rls import apply_meta_tenant_guard

        cols = (
            update_columns
            if update_columns is not None
            else [c for c in values if c not in index_elements]
        )
        set_map: dict[str, Any] = {c: values[c] for c in cols}
        set_map.update(set_extra or {})
        where = and_(*[table.c[k] == values[k] for k in index_elements])

        if set_map:
            res = self._execute_core(_update(table).where(where).values(**set_map))
            if (res.rowcount or 0) > 0:
                return
        else:
            exists = self._execute_core(_select(literal(1)).select_from(table).where(where))
            if exists.fetchone() is not None:
                return  # DO NOTHING — row already present
        # Isolate the INSERT in a SAVEPOINT: on PostgreSQL a unique-violation aborts the whole
        # surrounding transaction, so without the nested scope the caught IntegrityError would leave
        # the connection in a failed state and the next statement (e.g. upsert_returning's SELECT)
        # would raise InFailedSQLTransaction. begin_nested auto-begins the outer txn if none is
        # active; rolling back the savepoint keeps the connection usable.
        # REQ-1525: this INSERT is executed directly rather than through execute_core (it needs
        # the savepoint), so the credential guard that lives there is applied here too — a seam
        # with one hole in it is not a seam.
        insert_stmt = apply_meta_tenant_guard(guard_statement(_insert(table).values(**values)))
        try:
            if self.capabilities.savepoints:
                if self._search_path and self.capabilities.dialect == "postgresql":
                    # The UPDATE / existence check above committed outside transaction(): the
                    # savepoint opens a new transaction, which must carry the org's search_path
                    # (REQ-828). Opened by psycopg's own BEGIN it ran in the role's default path,
                    # and the first start's seed failed: relation "sources" does not exist.
                    _scope_transactions(self._sc, self._search_path)
                with self._sc.begin_nested():
                    self._exec(insert_stmt)
            else:
                # No savepoint support (DuckDB has no SAVEPOINT keyword). Safe because these
                # backends do not abort the surrounding transaction when a statement raises, so
                # the caught IntegrityError leaves the connection usable without a nested scope.
                self._exec(insert_stmt)
        except IntegrityError:
            # Lost an insert race with a concurrent writer — fall back to the update. Only a race
            # leaves a row to update: when the update matches nothing, the INSERT was refused by a
            # constraint (a CHECK, a NOT NULL, a foreign key), and swallowing that turned a schema
            # defect into a silently missing row (REQ-1668: api_sources.type refused 'neo4j').
            if set_map:
                res = self._execute_core(_update(table).where(where).values(**set_map))
                if (res.rowcount or 0) > 0:
                    self._commit_if_autocommit()
                    return
            else:
                # DO NOTHING: the concurrent writer's row is the row asked for (two term reads
                # proposing the same edge at once answered 500).
                exists = self._execute_core(_select(literal(1)).select_from(table).where(where))
                if exists.fetchone() is not None:
                    self._commit_if_autocommit()
                    return
            raise
        self._commit_if_autocommit()

    # Async only to keep the awaitable call-site contract; runs synchronously on the request thread.
    async def upsert_returning(
        self,
        table: Table,
        values: dict[str, Any],
        *,
        index_elements: list[str],
        returning: str,
        update_columns: list[str] | None = None,
        set_extra: dict[str, Any] | None = None,
    ) -> Any:
        """Upsert (see :meth:`upsert`) then return one column of the row (e.g. its id), via a plain
        SELECT on the conflict keys — dialect-agnostic, no RETURNING dependency."""
        from sqlalchemy import and_, select as _select

        await self.upsert(
            table,
            values,
            index_elements=index_elements,
            update_columns=update_columns,
            set_extra=set_extra,
        )
        where = and_(*[table.c[k] == values[k] for k in index_elements])
        res = self._execute_core(_select(table.c[returning]).where(where))
        row = res.fetchone()
        return row[0] if row is not None else None

    # Async only to keep the awaitable call-site contract; runs synchronously on the request thread.
    async def insert_returning(self, table: Table, values: dict[str, Any], returning: str) -> Any:
        """INSERT and return one generated column value, portably.

        Uses ``RETURNING`` where supported (PostgreSQL, SQLite >=3.35); falls
        back to ``lastrowid`` on MySQL 8, which lacks RETURNING."""
        from sqlalchemy import insert as _insert

        if self.capabilities.returning:
            stmt = _insert(table).values(**values).returning(table.c[returning])
            result = self._execute_core(stmt)
            row = result.fetchone()
            return row[0] if row is not None else None
        result = self._execute_core(_insert(table).values(**values))
        return result.lastrowid

    @asynccontextmanager
    async def transaction(self) -> AsyncGenerator[None]:
        """Group statements; commit on success, roll back on exception.

        Mirrors ``asyncpg.Connection.transaction``: the outermost block is a
        real transaction; nested blocks use savepoints.

        The org's search_path is set (SET LOCAL) in the outermost transaction's own BEGIN
        (REQ-828, :func:`_scope_transactions`), sent with the block's first statement
        (``_cancellable``) or its first savepoint: with PgBouncer in transaction mode the server
        connection is bound for the transaction's duration, so the setting survives DISCARD ALL
        issued between acquire() and here, and costs no round trip of its own. A block that runs
        nothing opens no transaction.
        """
        if self._tx_depth == 0:
            self._tx_depth += 1
            try:
                yield
                self._sc.commit()
            except BaseException:
                self._sc.rollback()
                self._registry_writes.clear()
                raise
            finally:
                self._tx_depth -= 1
            self._announce_registry_writes()
        else:
            self._tx_depth += 1
            if self._search_path and self.capabilities.dialect == "postgresql":
                # A savepoint as the block's first statement opens the transaction it lives in.
                _scope_transactions(self._sc, self._search_path)
            sp = self._sc.begin_nested()
            try:
                yield
                sp.commit()
            except BaseException:
                sp.rollback()
                raise
            finally:
                self._tx_depth -= 1

    @asynccontextmanager
    async def in_schema(self, schema: str) -> AsyncGenerator[None]:
        """Within the open transaction, resolve unqualified names in ``schema`` instead of this
        connection's own, for the block: a write into another environment is judged by the
        readers that name no schema. An error leaves the scope to the transaction's rollback."""
        assert self._tx_depth > 0, "the scope is the transaction's"
        if self.capabilities.dialect == "postgresql":
            held = await self.fetchval("SELECT current_setting('search_path')")
            await self.fetchval("SELECT set_config('search_path', $1, true)", f'"{schema}"')
            yield
            await self.fetchval("SELECT set_config('search_path', $1, true)", held)
            return
        enter = self.capabilities.enter_org_sql(schema)
        if enter is None:  # one schema holds the whole store
            yield
            return
        assert self._search_path is not None, "an org's connection is scoped to its schema"
        back = self.capabilities.enter_org_sql(self._search_path)
        assert back is not None
        self._sc.exec_driver_sql(enter)
        yield
        self._sc.exec_driver_sql(back)

    def _execute_script(self, sql: str) -> None:
        if self.capabilities.dialect == "postgresql":
            # psycopg with no parameters and prepare=False sends the script on the simple query
            # protocol, which accepts multiple statements and ``DO $$`` blocks in one call (a
            # prepared statement cannot hold more than one).
            dbapi_conn = self._sc.connection.dbapi_connection
            assert dbapi_conn is not None
            # The raw cursor bypasses SQLAlchemy's transaction tracking, so outside an explicit
            # transaction() the script's own DBAPI transaction is committed or rolled back here:
            # Connection.commit()/rollback() would be no-ops for work SQLAlchemy never saw begin,
            # leaving a failed script's transaction aborted (poisoning the next statement) or a
            # successful one uncommitted (lost on pool checkin).
            cur: Any = (
                dbapi_conn.cursor()
            )  # a psycopg cursor (the DBAPI protocol type lacks prepare=)
            try:
                with self._cancellable():
                    cur.execute(sql, prepare=False)
            except BaseException as exc:
                if not _closed_if_spoiled(self._sc, exc) and self._tx_depth == 0:
                    dbapi_conn.rollback()
                raise
            finally:
                cur.close()
            if self._tx_depth == 0:
                dbapi_conn.commit()
            for statement in sql.split(";"):
                self._record_script(statement.strip())
            return
        for stmt in sql.split(";"):
            stmt = stmt.strip()
            if stmt:
                with self._cancellable():
                    self._sc.exec_driver_sql(stmt)
                self._record_script(stmt)

    def _record_script(self, sql: str) -> None:
        """REQ-1524: a script's write to the model is recorded like any other statement's."""
        from provisa.core.model_change import raw_target

        self._record_write(raw_target(sql), -1)

    # Async only to keep the awaitable call-site contract; runs synchronously on the request thread.
    async def execute_script(self, sql: str) -> None:
        """Run a multi-statement SQL script (DDL bootstrap).

        PostgreSQL: the whole script goes to the driver unparameterized, on the simple query
        protocol, which allows multiple statements and ``DO $$`` blocks.

        Other dialects: split into individual statements and run each through the
        SQLAlchemy connection via ``exec_driver_sql`` (dialect-agnostic — no driver-
        specific method). The non-PG scripts we emit are plain DDL (e.g. meta-view
        ``DROP``/``CREATE``) with no procedural blocks or embedded statement separators;
        tables come from ``metadata.create_all``, not this path."""
        self._execute_script(sql)
        if self._tx_depth == 0:  # the script's own transaction has committed
            self._announce_registry_writes()


_PREPARED_SCOPE = "provisa_prepared_scope"


@contextmanager
def _unprepared(sc: sa.Connection) -> Iterator[None]:
    """Statements run on ``sc`` meanwhile are not prepared: psycopg sends each as the unnamed
    statement, which PostgreSQL drops once the next one arrives. A statement run once -- a client's
    own SQL, its literals written into it -- would otherwise stay prepared on the pooled
    connection, its plan held in the server backend until the LRU (:data:`_PREPARED_MAX`) evicts
    it: a catalog statement's plan alone is tens of megabytes, and a backend holding a hundred of
    them never gives that memory back."""
    driver = sc.connection.driver_connection
    assert driver is not None  # a statement of this connection is about to run on it
    threshold = driver.prepare_threshold
    driver.prepare_threshold = None
    try:
        yield
    finally:
        driver.prepare_threshold = threshold


def _alone(sc: sa.Connection) -> bool:
    """Whether a statement on ``sc`` can be sent alone, in autocommit: psycopg, with no
    transaction open. One round trip, where BEGIN, the statement and COMMIT are three."""
    return sc.dialect.driver == "psycopg" and not sc.in_transaction()


@contextmanager
def _autocommit(sc: sa.Connection) -> Iterator[None]:
    """Statements run on ``sc`` within this block each commit as they run, with no BEGIN sent
    (``_alone`` must hold). psycopg's autocommit is a client-side switch: no round trip."""
    driver = sc.connection.driver_connection
    assert driver is not None, "a checked-out connection holds its driver connection"
    driver.autocommit = True
    try:
        yield
    except BaseException as exc:
        if not _closed_if_spoiled(sc, exc):
            driver.autocommit = False
        raise
    driver.autocommit = False


def _session_statement(sc: sa.Connection, sql: str) -> None:
    """Run ``sql``, a statement setting the connection's session state (its org search path, or
    its reset), and keep it: sent alone (``_alone``), since it is paid on every acquire of every
    handle, so on every control-plane read a request makes. A transaction a caller left open is
    committed with it, as it always was."""
    if _alone(sc):
        with _autocommit(sc):
            sc.exec_driver_sql(sql)
            sc.commit()  # ends the transaction SQLAlchemy began for it; sends nothing
        return
    sc.execute(text(sql))
    sc.commit()


def _driver_connection(sc: sa.Connection) -> Any:
    """The psycopg connection under ``sc``. A checked-out connection always holds one; SQLAlchemy
    reports None only for a connection already closed or invalidated, which no caller here may
    scope."""
    driver = sc.connection.driver_connection
    if driver is None:
        raise RuntimeError(
            "the checked-out connection holds no driver connection (closed or invalidated): "
            "its transactions cannot be scoped to the org search_path"
        )
    return driver


def _scope_transactions(sc: sa.Connection, search_path: str) -> None:
    """Open the transaction the statement about to run on ``sc`` needs, with ``search_path`` set
    locally in it (REQ-828): ``BEGIN; SET LOCAL search_path TO ...`` sent as one simple-protocol
    query, one round trip, the same round trip psycopg 3 would spend on its own BEGIN; psycopg
    then finds the transaction open and sends none. SET LOCAL binds the transaction, so it holds
    behind PgBouncer in transaction mode, whose DISCARD ALL lands only between transactions.

    Sent here rather than through psycopg's own transaction start: from psycopg 3.3.5 that start
    refuses a command returning more than one result ("received 2 results from command"), and in
    executemany's pipeline it goes out on the extended protocol, which refuses two commands
    ("cannot insert multiple commands into a prepared statement"). The BEGIN is psycopg's own
    (its isolation level, read-only and deferrable settings). Nothing is sent in autocommit (no
    BEGIN at all) or with a transaction already open, so a statement inside a transaction costs
    nothing. tests/unit/test_pgbouncer_search_path.py pins this behaviour."""
    from psycopg import errors, generators, pq

    driver = _driver_connection(sc)
    if driver.autocommit or driver.pgconn.transaction_status != pq.TransactionStatus.IDLE:
        return
    begin = driver._get_tx_start_command() + f'; SET LOCAL search_path TO "{search_path}"'.encode()
    with driver.lock:
        driver.pgconn.send_query(begin)
        results = driver.wait(generators.execute(driver.pgconn))
    failed = [r for r in results if r.status != pq.ExecStatus.COMMAND_OK]
    if failed:
        driver.rollback()
        raise errors.error_from_result(failed[0], encoding=driver.pgconn._encoding)


def _prepared_for_scope(sc: sa.Connection, search_path: str | None) -> None:
    """Drop the pooled connection's prepared statements when it last ran for another scope.

    The connection serves every handle on its engine, one org schema (``search_path``) or none at
    a time, and keeps one prepared statement per SQL text (``prepare_threshold=0``). PostgreSQL
    re-plans such a statement for the schema now on the path, and refuses it when the re-planned
    rows differ in shape ("cached plan must not change result type"): ``SELECT w.*`` over two org
    schemas whose table has its columns in another order (one created by schema.sql and altered,
    one from schema_org's metadata). A rollback is psycopg's one public step that clears its cache
    and deallocates the statements on the server together; the ``SELECT 1`` opens the transaction
    it rolls back. A new connection starts on the role's default path (:func:`_on_pg_connect`)."""
    info = sc.connection.info
    if info[_PREPARED_SCOPE] != search_path:
        sc.execute(text("SELECT 1"))
        sc.rollback()
    info[_PREPARED_SCOPE] = search_path


# --------------------------------------------------------------------------- #
# database
# --------------------------------------------------------------------------- #
#: How often Database.advisory_lock asks again for a lock another session holds.
_ADVISORY_LOCK_POLL_S = 0.25


class Database:
    """A control-plane database handle backed by one shared, synchronous SQLAlchemy Engine.

    The engine's pool is thread-safe and shared by every request thread (REQ-1882); ``acquire``
    waits for a free pooled connection, bounded by the request's remaining budget.

    ``search_path`` scopes every transaction of an acquired connection to the org
    namespace on PostgreSQL, the one control plane Provisa opens (REQ-2014): a
    ``SET LOCAL search_path`` in the transaction's own BEGIN (REQ-828). No other
    dialect's connection is scoped here.
    """

    def __init__(
        self,
        engine: Engine,
        name: str,
        search_path: str | None = None,
        model: "ModelPlane | None" = None,
        holds: str | None = None,
    ) -> None:
        self._engine = engine
        self.name = name
        self.search_path = search_path
        # REQ-1922: which store this handle holds — "model" (the org's model, shared across its
        # regions) or "state" (an org region's operating state) — and so which tables it refuses
        # (provisa/core/store_sides.py). None for a handle that is neither (the platform plane).
        if holds is not None:
            from provisa.core.store_sides import TABLES as _SIDES

            if holds not in _SIDES:
                raise ValueError(f"a database handle holds one of {sorted(_SIDES)}, not {holds!r}")
        self.holds = holds
        # REQ-1524: the environment whose model this handle holds; its writes are committed.
        self.model = model
        self.dialect = engine.dialect.name
        self.capabilities = Capabilities.for_dialect(self.dialect)
        self._listener: _PgListener | None = None
        self._listener_lock = threading.Lock()

    @property
    def engine(self) -> Engine:
        """The shared synchronous engine."""
        return self._engine

    def laying_out(self, schema: str) -> "Database":
        """A handle on the same engine scoped to ``schema``, holding no side or model: what lays
        ``schema`` out uses it. Every transaction of this handle sets its own ``search_path``
        (SET LOCAL, REQ-828) and so overrides a session-level SET the layout script issues: a
        layout run through a handle scoped to another schema (prod's, laying out an environment's)
        would land in that other schema."""
        return Database(self._engine, name="org-layout", search_path=schema)

    def _get_listener(self) -> _PgListener:
        with self._listener_lock:
            if self._listener is None:
                self._listener = _PgListener(self._engine)
            return self._listener

    @asynccontextmanager
    async def advisory_lock(
        self,
        key: int,
        wait_s: float = CONTROL_PLANE_LOCK_WAIT_S,
        hold_s: float = CONTROL_PLANE_LOCK_HOLD_S,
    ) -> AsyncGenerator[None]:
        """Hold a session advisory lock keyed by ``key`` for the ``with`` block, released on exit.

        Unlike :meth:`Connection.advisory_lock`, waiting yields to the event loop: the lock is
        asked for without waiting and asked again until it is free, so a holder that is itself a
        coroutine on this loop (two scheduled jobs of one org) is never starved by the waiter. No
        pooled connection is kept for the block, which acquires what it needs. Waiting past
        ``wait_s`` raises :class:`AdvisoryLockTimeout`, naming the holders (REQ-2006). ``hold_s``
        bounds the whole block, whose work is on connections of its own: past it the lock is given
        up and the block ends with :class:`AdvisoryLockHoldExpired`. A no-op on backends without
        advisory locks."""
        caps = self.capabilities
        if not caps.advisory_lock:
            yield
            return
        deadline = time.monotonic() + wait_s
        if caps.dialect == "postgresql":
            # A session of its own on the server itself, as Connection.advisory_lock's.
            with control_plane_lock_connection(self._engine) as lock:
                while not lock.execute(text(f"SELECT pg_try_advisory_lock({key})")).scalar():
                    if time.monotonic() >= deadline:
                        raise AdvisoryLockTimeout(key, wait_s, pg_lock_holders(lock, key))
                    await asyncio.sleep(_ADVISORY_LOCK_POLL_S)
                with _bounded_hold(lock, key, hold_s):
                    try:
                        yield
                    finally:
                        lock.execute(text(f"SELECT pg_advisory_unlock({key})"))
            return
        # MySQL's GET_LOCK belongs to the session that took it: that session is kept for the block.
        async with self.acquire() as conn:
            while not await conn.fetchval(f"SELECT GET_LOCK('{key}', 0)"):
                if time.monotonic() >= deadline:
                    holder = await conn.fetchval(f"SELECT IS_USED_LOCK('{key}')")
                    raise AdvisoryLockTimeout(
                        key, wait_s, [f"connection {holder}"] if holder else []
                    )
                await asyncio.sleep(_ADVISORY_LOCK_POLL_S)
            try:
                yield
            finally:
                await conn.execute(f"SELECT RELEASE_LOCK('{key}')")

    @asynccontextmanager
    async def acquire(self) -> AsyncGenerator[Connection]:
        """A connection of the pool. The wait for a free one leaves the event loop running, so
        the loop's other coroutines go on, one that holds a connection among them; with no loop
        running it blocks the calling thread. The bound on it and its refusal
        (:class:`PoolBusy`) are :func:`bounded_connection`'s."""
        shield = request_deadline.shielded()
        gate = _gate_for(self._engine)
        loop = _loop_running_here()
        wait = gate.wait_s()
        until = time.monotonic() + wait
        held = False
        try:
            while not held:
                # As in _PoolGate.slot; the wait between two tries is outside the section.
                with shield.lock:
                    shield.settle()
                    waiter = gate.take() if loop is None else gate.take_or_wait(loop)
                    held = waiter is None
                if waiter is not None:
                    await gate.freed(waiter, until, wait)
            with _checked_out(self._engine) as sc:
                failure: BaseException | None = None
                try:
                    # Inside the try: once the org's search_path is set on the connection, the
                    # reset below runs whatever ends the block, a request timeout included.
                    if self.dialect == "postgresql":
                        _prepared_for_scope(sc, self.search_path)
                    # Session-level SET search_path is intentionally NOT issued here (REQ-828):
                    # PgBouncer transaction pooling resets the server connection (DISCARD ALL)
                    # after every transaction, so a session-level SET issued before the first
                    # transaction is wiped before that transaction begins.  search_path is now
                    # applied transaction-locally inside Connection.transaction() and
                    # Connection._cancellable() instead, where the server connection is held.
                    yield Connection(sc, self.capabilities, self)
                except BaseException as exc:
                    failure = exc
                    raise
                finally:
                    # PG session state (search_path) survives pool checkin — SQLAlchemy's
                    # reset_on_return only rolls back an open transaction, and callers that
                    # scope a connection with a raw "SET search_path" (e.g. per-acquire org
                    # scoping) commit it. Without this, the next checkout of this pooled
                    # connection inherits the wrong schema regardless of its own Database's
                    # search_path setting. Reset unconditionally so every acquire starts the
                    # role's default search_path, matching the guarantee this class documents.
                    # A release section (REQ-1905): the request's deadline does not interrupt it.
                    # A connection cut short is closed, not reset.
                    with shield.lock:
                        shield.settle()
                        if failure is not None:
                            _closed_if_spoiled(sc, failure)
                        if self.dialect == "postgresql" and not sc.invalidated:
                            # A statement that failed inside the block (a duplicate-key INSERT a
                            # caller catches as its success case) leaves a PostgreSQL transaction
                            # aborted, and an aborted transaction refuses every later statement --
                            # the RESET included, which then surfaces as "current transaction is
                            # aborted" in place of the caller's own error. Rolled back first; the
                            # caller's exception still propagates.
                            if failure is not None:
                                sc.rollback()
                            _session_statement(sc, "RESET search_path")
        finally:
            with shield.lock:
                shield.settle()
                if held:
                    gate.give_back()

    # -- PG-only LISTEN/NOTIFY: served by the listener thread's own connection, so a listener
    #    (an SSE stream, the event-trigger manager) never holds a pooled connection. --
    def _pg_listener(self) -> _PgListener:
        return self._get_listener()

    # Async only to keep the awaitable call-site contract; the LISTEN runs on the listener thread.
    async def add_listener(self, channel: str, callback: _NotifyCallback) -> None:
        """Deliver NOTIFYs on ``channel`` to ``callback(db, pid, channel, payload)``, called on
        the running event loop (asyncpg's callback signature and delivery point)."""
        self._pg_listener().subscribe(channel, callback, self, asyncio.get_running_loop())

    # Async only to keep the awaitable call-site contract; the UNLISTEN runs on the listener thread.
    async def remove_listener(self, channel: str, callback: _NotifyCallback) -> None:
        self._pg_listener().unsubscribe(channel, callback)

    # Pool-style passthrough (asyncpg pools proxy connection methods). Used by
    # the few call sites that call db.execute(...) / db.fetch(...) directly.
    async def execute(self, sql: str, *args: Any) -> str:
        async with self.acquire() as conn:
            return await conn.execute(sql, *args)

    async def fetch(self, sql: str, *args: Any) -> list[Row]:
        async with self.acquire() as conn:
            return await conn.fetch(sql, *args)

    async def fetchrow(self, sql: str, *args: Any) -> Row | None:
        async with self.acquire() as conn:
            return await conn.fetchrow(sql, *args)

    async def fetchval(self, sql: str, *args: Any, column: int = 0) -> Any:
        async with self.acquire() as conn:
            return await conn.fetchval(sql, *args, column=column)

    def get_size(self) -> int:
        """Current pool size (checked-out + idle connections).

        Returns -1 when the engine uses a pool that doesn't track connection
        counts (NullPool/StaticPool — e.g. some SQLite configs), which has no
        meaningful size.
        """
        pool = self._engine.pool
        if isinstance(pool, QueuePool):
            return pool.checkedout() + pool.checkedin()
        return -1

    def get_idle_size(self) -> int:
        """Idle (checked-in) connections, or -1 for a non-sized pool (see get_size)."""
        pool = self._engine.pool
        if isinstance(pool, QueuePool):
            return pool.checkedin()
        return -1

    # Async only to keep the awaitable call-site contract; disposes the pool synchronously.
    async def close(self) -> None:
        with self._listener_lock:
            listener = self._listener
        if listener is not None:
            # Raises naming a LISTEN thread that has not ended; kept, so the next close finishes it.
            listener.close()
            with self._listener_lock:
                self._listener = None
        self._engine.dispose()


# --------------------------------------------------------------------------- #
# factory
# --------------------------------------------------------------------------- #
def build_url(
    dialect: str,
    host: str,
    port: int,
    database: str,
    username: str,
    password: str,
) -> str:
    """Build a SQLAlchemy URL for the control plane (mirrors ingest/engine.py::_build_url)."""
    if not dialect:
        dialect = "postgresql+psycopg"
    if not host:
        host = "localhost"
    if not port:
        port = 5432
    pw = urllib.parse.quote_plus(password or "")
    return f"{dialect}://{username}:{pw}@{host}:{port}/{database}"


def create_engine(
    *,
    host: str,
    port: int,
    database: str,
    user: str,
    password: str,
    pool_size: int = 5,
    pool_min: int = 0,
    dialect: str = "postgresql+psycopg",
) -> Engine:
    """Create the shared control-plane Engine. ``max_overflow`` is derived from
    ``pool_size - pool_min``."""
    url = build_url(dialect, host, port, database, user, password)
    return create_engine_from_url(
        url, pool_size=pool_size, max_overflow=max(pool_size - pool_min, 0)
    )


# Control-plane store backends selectable by SQLAlchemy URI (REQ-828). The value is the sync
# driver each backend runs on (REQ-1882: one shared, thread-safe engine per worker); an embedded
# engine (sqlite/duckdb) gives the desktop deployment model zero external infra, Postgres backs
# production — one abstraction, same schema.
_ADMIN_DRIVER: dict[str, str] = {
    "postgresql": "psycopg",
    "sqlite": "pysqlite",
    "duckdb": "provisa",
    "mysql": "pymysql",
    "mariadb": "pymysql",
    # REQ-990: SingleStore runs on its own dialect's default DBAPI (the singlestoredb client), so
    # the URI carries no ``+driver`` — the streaming LOAD DATA LOCAL INFILE bulk path needs that
    # client, not pymysql.
    "singlestoredb": "",
}


def sync_store_url(url: str) -> str:
    """Resolve a relational store URI (control plane or materialization store) to the sync driver
    Provisa runs it on, failing loud on an unsupported or misconfigured backend (REQ-828 — no
    silent fallback to a default store).

    A bare backend (``duckdb://…``) is pinned to the supported sync driver; the sync driver itself
    passes through; any other driver (including the async drivers used before REQ-1882) or an
    unknown backend is rejected."""
    from sqlalchemy import make_url
    from sqlalchemy.exc import ArgumentError

    try:
        parsed = make_url(url)
    except ArgumentError as exc:
        raise ValueError(f"invalid store URI {shown_address(url)!r}: {exc}") from exc

    backend = parsed.get_backend_name()
    # ``drivername`` is the raw ``backend[+driver]`` token; ``get_driver_name()`` would
    # substitute the dialect's default driver, hiding that none was requested.
    driver = parsed.drivername.split("+", 1)[1] if "+" in parsed.drivername else ""
    if backend not in _ADMIN_DRIVER:
        raise ValueError(
            f"unsupported store backend {backend!r} in URI {shown_address(url)!r}; "
            f"supported: {', '.join(sorted(_ADMIN_DRIVER))}"
        )
    sync_driver = _ADMIN_DRIVER[backend]
    if driver not in ("", sync_driver):
        raise ValueError(
            f"store {backend!r} runs on {backend}+{sync_driver}, "
            f"got {backend}+{driver} in URI {shown_address(url)!r}"
        )
    # ``str(url)``/``URL.__str__`` renders with the password masked (``***``) — the right
    # default for logging, wrong here since this string becomes the actual connect URI.
    # An empty sync_driver (singlestoredb) runs on the dialect's default DBAPI — no ``+driver``.
    drivername = f"{backend}+{sync_driver}" if sync_driver else backend
    return parsed.set(drivername=drivername).render_as_string(hide_password=False)


def _pool_kwargs_for(url: str) -> dict[str, Any]:
    """SQLAlchemy pool kwargs for a single-writer file store (DuckDB/SQLite) vs a server
    backend, for :func:`sync_engine_from_url`'s single-writer callers. DuckDB/SQLite are
    single-writer file stores: a one-connection pool serializes writes so concurrent callers
    can't corrupt the single writable handle. Server backends get ``pool_pre_ping`` instead, to
    guard against stale/dropped connections."""
    from sqlalchemy import make_url

    if make_url(url).get_backend_name() in ("duckdb", "sqlite"):
        return {"poolclass": QueuePool, "pool_size": 1, "max_overflow": 0}
    return {"pool_pre_ping": True}


def _duckdb_connect_args() -> dict[str, Any]:
    """REQ-294: connect_args of a ``duckdb:///`` engine. Without them DuckDB opens with auto-install
    on and fetches a known extension from extensions.duckdb.org the first time a query names it;
    the engine only loads what is staged, from the extension directory the runtime names."""
    from provisa.core.engine_memory import load_only_config

    return {"config": dict(load_only_config())}


class _Login:
    """What an engine signs in with, held by central redaction (REQ-2087) in the text of each org
    it is opened or used for (:func:`hold_login`), the store of an org being that org's alone:
    one with no org bound is opened by the server for itself. Held until the engine is disposed;
    a connection made after a dispose that did not end its use (the resume watch's) holds it
    again. The server's own planes are matched for good where their addresses are read
    (``ControlPlaneConfig``)."""

    def __init__(self, url: str) -> None:
        from provisa.core.request_context import current_org

        self.url = url
        self.orgs = {current_org.get()}

    def hold(self, *_connecting: Any) -> None:
        from provisa.core.request_context import current_org
        from provisa.security import redaction

        for org in list(self.orgs):
            token = current_org.set(org)
            try:
                with redaction.held_for(self):
                    redaction.note_credential_parts("database_login", self.url)
            finally:
                current_org.reset(token)

    def release(self, *_engine: Any) -> None:
        from provisa.security import redaction

        redaction.release(self)


#: Each engine's login, while the engine is alive.
_logins: "weakref.WeakKeyDictionary[Engine, _Login]" = weakref.WeakKeyDictionary()


def _signed_in(url: str, make: Callable[[], Engine]) -> Engine:
    """The engine ``make`` builds over ``url``, its login held (:class:`_Login`) from before it is
    built, as a driver's error in building it may name it."""
    login = _Login(url)
    login.hold()
    try:
        engine = make()
    except BaseException:
        login.release()
        raise
    # REQ-2149: it keeps no statement of one org's schema (statement_cache).
    engine.update_execution_options(compiled_cache=StatementCache())
    _logins[engine] = login
    event.listen(engine, "do_connect", login.hold)
    event.listen(engine, "engine_disposed", login.release)
    # REQ-2410: watched as it is built, before any thread connects through it.
    connection_call.watch(engine)
    return engine


def hold_login(engine: Engine) -> None:
    """``engine``'s login held in the text of the org bound now too: one engine is shared by every
    org whose store is at its address (REQ-2087)."""
    from provisa.core.request_context import current_org

    login = _logins[engine]
    org = current_org.get()
    if org not in login.orgs:
        login.orgs.add(org)
        login.hold()


def sync_engine_from_url(url: str, *, pool_pre_ping: bool = True) -> Engine:
    """A **sync** SQLAlchemy engine for single-writer sync callers (e.g. otlp2sql, whose
    inserts run on a worker of its own single-loop process) — applies
    :func:`_pool_kwargs_for`'s single-writer guard."""
    kwargs: dict[str, Any] = {"future": True, **_pool_kwargs_for(url)}
    if "pool_pre_ping" in kwargs:
        kwargs["pool_pre_ping"] = pool_pre_ping
    from sqlalchemy import make_url

    if make_url(url).get_backend_name() == "duckdb":
        kwargs["connect_args"] = _duckdb_connect_args()
    return _signed_in(url, lambda: sa.create_engine(url, **kwargs))


def create_engine_from_url(
    url: str,
    *,
    pool_size: int = 5,
    max_overflow: int = 5,
    idle_s: float = POOL_IDLE_S,
) -> Engine:
    """Create the shared control-plane Engine from a SQLAlchemy URI (REQ-828, REQ-1882).

    The pool opens at most ``pool_size + max_overflow`` connections and keeps each it opens until
    one is unused for ``idle_s``, then closes it while more than ``pool_size`` are open
    (REQ-1895, :func:`provisa.core.sync_pool.kept_pool`).

    The platform and tenant control planes are each configured by an independent
    SQLAlchemy URI (``postgresql://…``, ``sqlite:///…``, ``duckdb:///…``, ``mysql://…``), so
    neither is tied to PostgreSQL. The URI selects the backend; an embedded engine
    (SQLite/DuckDB) runs the store with zero external infra on a developer desktop, Postgres in
    production — same schema, same behavior. An unsupported/misconfigured URI fails loud (no
    default store).

    The engine is synchronous and shared by every request thread: its ``QueuePool`` is
    thread-safe, and :class:`Database` bounds each checkout wait by the request's budget. An
    in-memory store (sqlite/duckdb ``:memory:``) exists only inside one connection, so it gets a
    ``StaticPool`` — one connection, which ``Database`` hands to one request thread at a time.
    """
    from sqlalchemy import make_url

    parsed, use_pgbouncer, direct = _pgbouncer_flag(make_url(sync_store_url(url)))
    normalized = parsed.render_as_string(hide_password=False)
    backend = parsed.get_backend_name()
    if backend == "duckdb":
        # Registers the duckdb+provisa control-plane dialect before the engine is built.
        import provisa.core.duckdb_store  # noqa: F401

    kwargs: dict[str, Any] = {"pool_pre_ping": True}
    if backend == "duckdb":
        kwargs["connect_args"] = _duckdb_connect_args()
    if backend == "sqlite":
        # The pooled sqlite3 connection is handed between request threads (one at a time).
        kwargs["connect_args"] = {"check_same_thread": False}
    if backend == "singlestoredb":
        # REQ-990: the store's bulk path streams rows through LOAD DATA LOCAL INFILE, which the
        # client only honours when local_infile is enabled on the connection.
        kwargs["connect_args"] = {**kwargs.get("connect_args", {}), "local_infile": True}
    if parsed.database in (None, "", ":memory:"):
        kwargs["poolclass"] = StaticPool
    else:
        kwargs.update(
            kept_pool(normalized, least=pool_size, most=pool_size + max_overflow, idle_s=idle_s)
        )
        kwargs["pool_timeout"] = _POOL_WAIT_S
    if backend == "postgresql":
        return pg_engine(normalized, use_pgbouncer=use_pgbouncer, direct=direct, **kwargs)
    engine = _signed_in(normalized, lambda: sa.create_engine(normalized, **kwargs))
    if backend not in ("duckdb", "sqlite"):
        _pooled_server_engines.add(engine)
    return engine


#: Every engine this process built that pools connections to a database server (REQ-2006): the
#: control planes, the org and region stores, the materialization and ingest stores. A pooled
#: connection to another machine does not survive this VM's suspend, and the first checkout of one
#: can hang until TCP gives up (pool_pre_ping included), so the resume watch drops every pool
#: named here (:func:`pooled_server_engines`). Weak: an engine built for one landing and disposed
#: leaves with its last reference. An embedded file store (DuckDB, SQLite) has no peer and is not
#: named; nor is an unpooled engine (NullPool), whose connections are each its holder's own.
_pooled_server_engines: "weakref.WeakSet[Engine]" = weakref.WeakSet()


def pooled_server_engines() -> list[Engine]:
    """The live engines of :data:`_pooled_server_engines`."""
    return list(_pooled_server_engines)


def pg_engine(
    url: str, *, use_pgbouncer: bool, direct: tuple[str, int] | None = None, **kwargs: Any
) -> Engine:
    """A SQLAlchemy engine on ``postgresql+psycopg`` with Provisa's prepared-statement policy — the
    one place it is set, for the control plane and the ingest write engines alike.

    ``prepare_threshold=0``: each pooled connection prepares a statement server-side on its first
    execution and reuses that plan on every later one (the asyncpg pool's statement cache did the
    same); the cache is bounded by :data:`_PREPARED_MAX`. Behind PgBouncer in transaction mode a
    session-level prepared statement does not survive the per-transaction server binding, so
    preparing is off. The choice is recorded on the engine (:func:`pg_uses_pgbouncer`) so an engine
    that mirrors this one's database inherits it."""
    connect_args = {
        **_tcp_liveness(sa.engine.make_url(url)),
        **kwargs.pop("connect_args", {}),
        "prepare_threshold": None if use_pgbouncer else 0,
    }
    engine_url: "str | sa.engine.URL" = url
    if not use_pgbouncer:
        # REQ-2006. PgBouncer refuses the ``options`` startup parameter, and a session setting
        # would not bind the server connections it multiplexes, so a pooled store gets this
        # from the server side, not from the client.
        # connect_args override the URL query in psycopg, so an ``options`` carried by the URL
        # (e.g. ``-csearch_path=...``) is folded into the one combined value and removed from the URL.
        parsed = sa.engine.make_url(url)
        url_options = parsed.query.get("options")
        if url_options is not None:
            url_parts = [url_options] if isinstance(url_options, str) else list(url_options)
            engine_url = parsed.difference_update_query(["options"])
        else:
            url_parts = []
        connect_args["options"] = " ".join(
            part
            for part in (_IDLE_TXN_TIMEOUT_OPTION, *url_parts, connect_args.get("options"))
            if part
        )
    engine = _signed_in(
        url,
        lambda: sa.create_engine(
            engine_url,
            connect_args=connect_args,
            execution_options={_PGBOUNCER_OPTION: use_pgbouncer, _DIRECT_OPTION: direct},
            **kwargs,
        ),
    )
    event.listen(engine, "connect", _on_pg_connect)
    if kwargs.get("poolclass") is not NullPool:
        _pooled_server_engines.add(engine)
    return engine


#: REQ-2006: how a dead peer is noticed on every control-plane PostgreSQL connection, within a minute.
#: The machine at the other end can be suspended, or the network between the two forget the
#: connection while it was, and then no packet says so: a statement waiting for its answer would wait
#: for the system's own keepalive, two hours away. Unanswered keepalives end an idle or waiting
#: connection; ``tcp_user_timeout`` (Linux) one whose sent data is not acknowledged.
_TCP_IDLE_S = 30
_TCP_INTERVAL_S = 10
_TCP_PROBES = 3
_TCP_UNACKED_MS = 60_000

#: The longest opening one control-plane PostgreSQL connection may take, sign-in included, for each
#: address its host names. Keepalives do not cover it: a server whose kernel takes the TCP connection
#: while its process answers nothing keeps acknowledging them. The connect runs in a section the
#: request's deadline does not interrupt (:func:`bounded_connection`, REQ-1905), so this is what ends
#: it, as a connection timeout the caller backs off from; psycopg's own bound is 130 s, past the
#: default request timeout (``limits.request_timeout``, 60 s). A sixth of that timeout and a third of
#: the wait for a pooled connection (:data:`_POOL_WAIT_S`): the request has most of its budget left
#: to answer in, and a borrower waiting on the slot outlasts the connect that holds it.
CONNECT_TIMEOUT_S = 10


def _tcp_liveness(url: sa.engine.URL) -> dict[str, int]:
    """The libpq parameters of a connection to ``url`` that notices a dead server, while it is
    opened and after; a parameter the operator's URL names itself is left to it."""
    ours = {
        "connect_timeout": CONNECT_TIMEOUT_S,
        "keepalives": 1,
        "keepalives_idle": _TCP_IDLE_S,
        "keepalives_interval": _TCP_INTERVAL_S,
        "keepalives_count": _TCP_PROBES,
        "tcp_user_timeout": _TCP_UNACKED_MS,
    }
    return {name: value for name, value in ours.items() if name not in url.query}


def _server_tcp_liveness() -> str:
    """The same from the server's side, for a session that holds a session lock: the server ends it,
    and frees its locks, when the machine that opened it stops answering."""
    return (
        f"-c tcp_keepalives_idle={_TCP_IDLE_S} -c tcp_keepalives_interval={_TCP_INTERVAL_S}"
        f" -c tcp_keepalives_count={_TCP_PROBES} -c tcp_user_timeout={_TCP_UNACKED_MS}"
    )


def pg_uses_pgbouncer(engine: Engine) -> bool:
    """Whether *engine* (built by :func:`pg_engine`) reaches PostgreSQL through PgBouncer."""
    return engine.get_execution_options()[_PGBOUNCER_OPTION]


#: REQ-2006: every control-plane PostgreSQL connection sets idle_in_transaction_session_timeout to
#: 60 seconds, so the server ends a transaction left idle that long (a VM suspended mid-transaction,
#: a hung thread) and frees its locks. The pools reconnect after the cut.
IDLE_TXN_TIMEOUT_MS = 60_000
_IDLE_TXN_TIMEOUT_OPTION = f"-c idle_in_transaction_session_timeout={IDLE_TXN_TIMEOUT_MS}"

#: The server advisory lock :func:`set_role_session_defaults` alters the role under ("PROVISA8").
ROLE_SETTING_LOCK_KEY = 0x50524F5649534138


def set_role_session_defaults(source: "Engine | str") -> None:
    """REQ-2006: set ``idle_in_transaction_session_timeout`` as the signed-in control-plane role's
    own default, on the server (``ALTER ROLE CURRENT_USER SET``). It binds every session that role
    opens whatever the client path: a store behind PgBouncer, which refuses the ``options`` startup
    parameter and multiplexes server connections, gets it on each server connection it opens.

    REQ-748: ``jit = off`` the same way. A plan over the control plane's views (the meta domain's
    reports) costs far above ``jit_above_cost``, so a JIT-on server compiles thousands of
    expressions for each statement, seconds a view, and slower than it runs them. The admin
    terminal turns it off for its own transaction (metadata_settings.WITHOUT_JIT); the role's
    default covers every other session that reads the views: the engine's attach of the control
    plane, and a source on the same database under the same login, whose connection a statement
    reading both runs on (federation.colocation). Taken
    on the server itself (:func:`control_plane_lock_connection`), so the statement never goes through
    PgBouncer. Idempotent; ``source`` is the store's engine or its URL.

    One at a time across every process (:data:`ROLE_SETTING_LOCK_KEY`): every environment's layout sets it, a sandbox's environments are laid out
    at once, and two ALTER ROLEs of one role at once fail "tuple concurrently updated"."""
    with (
        control_plane_lock_connection(source) as conn,
        pg_session_lock(
            conn, ROLE_SETTING_LOCK_KEY, CONTROL_PLANE_LOCK_WAIT_S, CONTROL_PLANE_LOCK_HOLD_S
        ),
    ):
        conn.execute(
            sa.text(
                f"ALTER ROLE CURRENT_USER SET idle_in_transaction_session_timeout = {IDLE_TXN_TIMEOUT_MS}"
            )
        )
        conn.execute(sa.text("ALTER ROLE CURRENT_USER SET jit = off"))


_PGBOUNCER_OPTION = "provisa_use_pgbouncer"
_DIRECT_OPTION = "provisa_direct_server"


# asyncpg's default per-connection statement cache size, which the psycopg pool replaced.
_PREPARED_MAX = 100


def _pgbouncer_flag(url: Any) -> tuple[Any, bool, tuple[str, int] | None]:
    """Strip Provisa's ``use_pgbouncer=true|false`` and ``direct=<host>:<port>`` query flags off a
    store URL (libpq knows neither) and return them: the URL names PgBouncer's endpoint when the
    store sits behind one, which only the operator knows, and ``direct`` names the PostgreSQL server
    behind it, where the control plane's session-scoped advisory locks are taken
    (:func:`control_plane_lock_engine`): through a transaction-pooling PgBouncer a session belongs
    to no one client, so a lock that must outlive a transaction cannot be held there. A store
    behind PgBouncer without ``direct``, ``direct`` without PgBouncer, or any malformed value fails
    loud."""
    raw = url.query.get("use_pgbouncer")
    direct_raw = url.query.get("direct")
    if raw is None and direct_raw is None:
        return url, False, None
    if raw is None:
        raise ValueError("direct=<host>:<port> applies only with use_pgbouncer=true")
    if raw not in ("true", "false"):
        raise ValueError(f"use_pgbouncer must be 'true' or 'false', got {raw!r} in store URI")
    if url.get_backend_name() != "postgresql":
        raise ValueError("use_pgbouncer applies only to a postgresql store URI")
    behind = raw == "true"
    if behind and direct_raw is None:
        raise ValueError(
            "a store URI with use_pgbouncer=true must name the PostgreSQL server behind PgBouncer "
            "as direct=<host>:<port>: the control plane's session-scoped advisory locks are taken "
            "there, since a transaction-pooling PgBouncer does not keep a session to one client"
        )
    if not behind and direct_raw is not None:
        raise ValueError("direct=<host>:<port> applies only with use_pgbouncer=true")
    direct: tuple[str, int] | None = None
    if direct_raw is not None:
        host, sep, port = str(direct_raw).rpartition(":")
        if not sep or not host or not port.isdigit():
            raise ValueError(f"direct must be <host>:<port>, got {direct_raw!r} in store URI")
        direct = (host, int(port))
    return url.difference_update_query(["use_pgbouncer", "direct"]), behind, direct


def control_plane_lock_engine(source: "Engine | str") -> Engine:
    """An engine on the control plane's PostgreSQL server itself, for a session-scoped advisory
    lock that must be held across transactions: the server named by the store URL's ``direct``
    when it reaches the store through PgBouncer, else the store URL's own. Unpooled (NullPool), so
    closing a connection ends its session and every session lock with it, and watched from the
    server's side too (:func:`_server_tcp_liveness`). The one place such a
    connection is made; ``source`` is the store's engine (built by :func:`create_engine_from_url`)
    or its URL."""
    engine = source if isinstance(source, Engine) else create_engine_from_url(source)
    try:
        if engine.dialect.name != "postgresql":
            raise ValueError("a control-plane lock connection is a PostgreSQL session")
        url = engine.url
        direct = engine.get_execution_options()[_DIRECT_OPTION]
        if direct is not None:
            url = url.set(host=direct[0], port=direct[1])
        return pg_engine(
            url.render_as_string(hide_password=False),
            use_pgbouncer=False,
            poolclass=NullPool,
            connect_args={"options": _server_tcp_liveness()},
        )
    finally:
        if engine is not source:
            engine.dispose()


@contextmanager
def control_plane_lock_connection(source: "Engine | str") -> Iterator[sa.Connection]:
    """An autocommit connection on the control plane's PostgreSQL server (see
    :func:`control_plane_lock_engine`) for the block; its session, and every session lock taken on
    it, ends with the block."""
    engine = control_plane_lock_engine(source)
    try:
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
            yield conn
    finally:
        engine.dispose()


def psycopg2_url(con: Any) -> str:
    """The SQLAlchemy URL of the server ``con`` (a psycopg2 connection) is on, as it was asked for:
    the same login, database and connection parameters."""
    from psycopg.conninfo import conninfo_to_dict

    asked = conninfo_to_dict(con.dsn)
    info = con.info
    # ``info`` has the password psycopg2 masks in ``dsn``. A host that is a socket's directory has
    # no place in a URL's authority: each parameter goes in the query.
    return sa.URL.create(
        "postgresql",
        username=info.user,
        password=info.password or None,
        database=info.dbname,
        query={k: str(v) for k, v in asked.items() if k not in ("user", "dbname", "password")},
    ).render_as_string(hide_password=False)


def _on_pg_connect(dbapi_conn: Any, connection_record: Any) -> None:
    """SQLAlchemy ``connect`` listener: bound each connection's prepared-statement cache (LRU;
    evicted statements are DEALLOCATEd). psycopg 3's own loaders already return the types the former
    asyncpg pool returned — uuid as ``uuid.UUID``, bytea as ``bytes``, json/jsonb as Python
    objects."""
    dbapi_conn.prepared_max = _PREPARED_MAX
    connection_record.info[_PREPARED_SCOPE] = None  # the role's default search_path


class OrgStores(NamedTuple):
    """An org's three control-plane handles in this region (REQ-1919, REQ-1920, REQ-1922)."""

    model_db: "Database"  # its model, shared by every region it selects
    # This region's operating state and its request record. None only between building a runtime
    # in a region deployment and loading the model that names their stores (region_stores.py).
    tenant_db: "Database | None"
    record_db: "Database | None"


def org_store_handles(
    search_path: str,
    model: "ModelPlane",
    *,
    model_engine: Engine,
    state_engine: Engine,
    record_engine: Engine,
) -> OrgStores:
    """An org's handles, each over the engine of the store that keeps its side: the MODEL store
    (its writes committed to the environment's model, REQ-1524), the region's STATE store and its
    RECORD. Each refuses the others' tables (``provisa/core/store_sides.py``)."""
    return OrgStores(
        Database(
            model_engine, name="org-model", search_path=search_path, model=model, holds="model"
        ),
        Database(state_engine, name="org-state", search_path=search_path, holds="state"),
        Database(record_engine, name="org-record", search_path=search_path, holds="record"),
    )
