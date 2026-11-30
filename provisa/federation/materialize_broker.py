# Copyright (c) 2026 Kenneth Stott
# Canary: 3d1f6e4e-5ce5-4b79-9502-c273ddd9e3e7
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Serializes every operation against the embedded DuckDB materialize store across `--workers N`
processes (REQ-1901) -- WITHOUT any persistent cross-process broker, election, or socket.

A dedicated SENTINEL LOCK FILE (`<db_path>.lock`, `lock_fd`) is the synchronization primitive:
every operation acquires it (a blocking OS-level mutex -- no polling, no backoff, no parsing
DuckDB's own error text to guess whether a failure means "busy" or "broken"), ATTACHes the actual
store file (now guaranteed uncontested), does its one operation, DETACHes (closes the connection),
and releases the lock. No process ever holds either the lock or the file open longer than a single
call -- what outlives a call is an empty in-memory database the next call attaches to (`_take_host`),
because opening one is what an operation would otherwise spend most of its time on -- and `flock` is tied to the file descriptor -- a process that dies mid-operation (crash,
SIGKILL) releases it automatically, with no stale-socket or stale-lock cleanup logic needed at all.

This replaces an earlier persistent-broker-process design (one process elected via a Unix socket +
`multiprocessing.managers`, serving every other worker's calls over that connection for the
runtime's whole lifetime). That design was correct in principle but added a large amount of
incidental complexity for a problem this file solves directly: election races, a same-process
self-loopback connect that broke on reconnect, and — confirmed live under a real `--workers 8`
benchmark run — a genuine split-brain recurrence (`Unique file handle conflict`) in a scenario
(an established broker plus one respawned worker rejoining) the earlier design's own tests never
covered. None of that exists here: there is no persistent state to split, and no connection to
lose and reconnect, because no connection to the store ever outlives one call.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from collections.abc import Callable
from typing import Any

from provisa.core import engine_memory

from provisa.core.host_lock import lock_fd, unlock_fd

log = logging.getLogger(__name__)

_MAT_STORE_ALIAS = "mat_store"
_LOCK_SUFFIX = ".lock"
_LOCK_POLL_S = 0.005


def _lock_exclusive(fd: int, path: str) -> None:
    """Take the exclusive `flock` on the store's lock file ``path``, bounded by the current
    request's remaining budget (REQ-1882).

    Outside a request there is no budget and the wait is unbounded, as before. Inside one, a
    blocking `flock` could not be pre-empted by the request deadline (it is not a statement with a
    cancel), so the lock is polled non-blocking until it frees or the budget runs out. A lock that
    is held when asked for is named when the wait starts and when it ends, at WARNING (the hosted
    tiers log at WARNING): a stall on a store then says which store it waited on."""
    from provisa.core import request_deadline

    if lock_fd(fd, wait=False):
        return
    started = time.monotonic()
    log.warning("waiting on the materialize store lock %s", path)
    try:
        if request_deadline.remaining() is None:
            lock_fd(fd, wait=True)
            return
        while not lock_fd(fd, wait=False):
            left = request_deadline.remaining()
            if left is None or left <= 0:
                raise TimeoutError("request budget spent waiting for the materialize store lock")
            time.sleep(min(_LOCK_POLL_S, left))
    finally:
        log.warning("materialize store lock %s: waited %.1fs", path, time.monotonic() - started)


_GEN_SUFFIX = ".gen"
StoreCanary = int

_MEMORY_PATH = ":memory:"


class _MemoryStore:
    """The in-memory store (``duckdb:///:memory:``): one database for the life of the process.

    It has no file, so nothing beside a file either — no sentinel lock file, no generation file.
    No other process can reach it, so the lock is a thread lock and the generation a counter. And
    because a database attached from ``:memory:`` lives only as long as the connection that
    attached it, that connection stays open: a connection opened and closed per call, as the file
    store's is, would hand every call a new empty database."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.generation: StoreCanary = 0
        from provisa.core import engine_memory

        self.db = engine_memory.connect(_MEMORY_PATH)
        engine_memory.log_limit(self.db, "in-memory store")
        self.db.execute(f"ATTACH '{_MEMORY_PATH}' AS {_MAT_STORE_ALIAS}")


_memory_store: _MemoryStore | None = None
_memory_store_guard = threading.Lock()


def _memory() -> _MemoryStore:
    global _memory_store
    with _memory_store_guard:
        if _memory_store is None:
            _memory_store = _MemoryStore()
        return _memory_store


def _with_memory_store(fn: Any, *, read_only: bool, canary: bool, unseen: bool = False) -> Any:
    """``_with_store`` for the in-memory store: the same one-operation-at-a-time contract and the
    same generation semantics, held in this process instead of in files."""
    from provisa.core import request_deadline

    store = _memory()
    with store.lock:
        # A cursor is its own connection onto the same database: the operation's temporary
        # registrations go away with it, as they do when the file store's connection closes.
        con = store.db.cursor()
        try:
            with request_deadline.cancel_on_deadline(con.interrupt):
                result = fn(con)
        finally:
            con.close()
            if not read_only and not unseen:
                store.generation += 1
        return (result, store.generation) if canary else result


def store_canary(db_path: str) -> StoreCanary:
    """The store's write generation: incremented (under the sentinel lock) by every non-read-only
    store operation from any process, so a reader holding a copy taken at generation G knows it is
    still current while the generation still reads G. An exact counter, not a file mtime — mtime
    ticks coarsely enough that a same-size write inside one tick would look unchanged."""
    if db_path == _MEMORY_PATH:
        return _memory().generation
    try:
        with open(db_path + _GEN_SUFFIX) as f:
            return int(f.read())
    except FileNotFoundError:
        return 0


def _bump_generation(db_path: str) -> None:
    """Advance the write generation. Caller holds the sentinel lock; the replace is atomic, so an
    unlocked reader sees either the old or the new value, never a torn one."""
    tmp = db_path + _GEN_SUFFIX + ".tmp"
    with open(tmp, "w") as f:
        f.write(str(store_canary(db_path) + 1))
    os.replace(tmp, db_path + _GEN_SUFFIX)


#: How many empty databases stay open for the next operations: one is taken per operation running
#: at once, so this bounds what is kept, never what may run.
_IDLE_HOSTS = 4

#: Each database kept open between operations, with the memory cap it was opened under.
_idle_hosts: list[tuple[engine_memory.DuckDBConfig, Any]] = []
_idle_hosts_guard = threading.Lock()


def _take_host() -> tuple[engine_memory.DuckDBConfig, Any]:
    """An in-memory database with no store attached, under the deployment's cap as it stands now,
    with that cap. Opening one costs several times what the whole operation on the store does
    (ATTACH, a statement and DETACH), and one operation after another is how a store is used."""
    cap = engine_memory.config()
    with _idle_hosts_guard:
        while _idle_hosts:
            held_cap, host = _idle_hosts.pop()
            if held_cap == cap:
                return cap, host
            host.close()
    return cap, engine_memory.connect()


def _give_back_host(cap: engine_memory.DuckDBConfig, host: Any) -> None:
    """Keep ``host``, which holds no store, for the next operation, past :data:`_IDLE_HOSTS` not."""
    with _idle_hosts_guard:
        if len(_idle_hosts) < _IDLE_HOSTS:
            _idle_hosts.append((cap, host))
            return
    host.close()


def _with_store(
    db_path: str,
    fn: Any,
    *,
    read_only: bool = False,
    canary: bool = False,
    unseen: bool = False,
) -> Any:
    """Acquire the sentinel lock for `db_path` (waiting at most the request's remaining budget),
    ATTACH it under the `mat_store` alias, run `fn(con)` (cancellable at the request deadline), then
    DETACH (close) and release the lock -- see module docstring. The lock file itself is never read
    or written to; its only role is to be an `flock`-able handle, created if missing.

    ``read_only`` ATTACHes READ_ONLY; every other call may write, so it advances the store's write
    generation (even on failure — a partial write must not look unchanged). ``canary`` returns
    ``(result, generation)`` read while the lock is still held, so no writer can land between the
    read and the generation it is tagged with. ``unseen`` marks a write no reader can see — a
    replica's build table, which nothing reads until it is swapped in — so it leaves the
    generation alone and no reader throws away its copy of the store for it."""
    if db_path == _MEMORY_PATH:
        return _with_memory_store(fn, read_only=read_only, canary=canary, unseen=unseen)

    from provisa.core import request_deadline

    if not read_only and not unseen:
        # REQ-2006: a demo sandbox's store may not grow past its folder's disk cap.
        from provisa.core.sandbox_limits import org_of_store, require_room

        org = org_of_store(db_path)
        if org is not None:
            require_room(org)
    lock_path = db_path + _LOCK_SUFFIX
    mode = ", READ_ONLY" if read_only else ""
    with open(lock_path, "a+") as lockfile:
        _lock_exclusive(lockfile.fileno(), lock_path)
        try:
            cap, host = _take_host()
            try:
                host.execute(f"ATTACH '{db_path}' AS {_MAT_STORE_ALIAS} (TYPE duckdb{mode})")
                # A cursor is its own connection onto the database: what the operation registers
                # goes with it, and DETACH checkpoints the store, leaving the file whole on disk
                # for whichever process takes the lock next. Any failure closes the database, so
                # nothing it left behind reaches a later operation.
                con = host.cursor()
                try:
                    with request_deadline.cancel_on_deadline(con.interrupt):
                        result = fn(con)
                finally:
                    con.close()
                host.execute(f"DETACH {_MAT_STORE_ALIAS}")
            except BaseException:
                host.close()
                raise
            finally:
                if not read_only and not unseen:
                    _bump_generation(db_path)
            _give_back_host(cap, host)
            return (result, store_canary(db_path)) if canary else result
        finally:
            unlock_fd(lockfile.fileno())


def _table_columns(con: Any, schema: str, table: str) -> list[str] | None:
    rows = con.execute(
        "SELECT column_name FROM duckdb_columns() "
        "WHERE database_name = ? AND schema_name = ? AND table_name = ? "
        "ORDER BY column_index",
        [_MAT_STORE_ALIAS, schema, table],
    ).fetchall()
    return [r[0] for r in rows] or None


class _SyncedStore:
    """Per-runtime handle exposing the same method surface `duckdb_runtime.py`/
    `query_residency.py` already call — each method opens the file, does its one operation, and
    closes it (see `_with_store`); nothing here is stateful or held open between calls."""

    def __init__(self, db_path: str) -> None:
        self._db_path = db_path

    def _run(
        self, fn: Any, *, read_only: bool = False, canary: bool = False, unseen: bool = False
    ) -> Any:
        """Run ``fn(con)`` on a connection with the store attached as ``mat_store``: here, the
        store file opened and closed for this one operation (``_with_store``)."""
        return _with_store(self._db_path, fn, read_only=read_only, canary=canary, unseen=unseen)

    def _written(self) -> bool:
        """Whether the store exists to be read: its file is created by the first write into it,
        and a read-only open of a file that is not there fails."""
        return self._db_path == _MEMORY_PATH or os.path.exists(self._db_path)

    def reconcile(self, schema: str, table: str, columns: list[tuple[str, str]]) -> str:
        from provisa.federation.store_connection import reconcile_duckdb_native

        return self._run(
            lambda con: reconcile_duckdb_native(
                con, catalog=_MAT_STORE_ALIAS, schema=schema, table=table, columns=columns
            ),
        )

    def land(
        self,
        schema: str,
        table: str,
        columns: list[tuple[str, str]],
        rows: list[dict],
        change_signal: str,
        watermark_column: str | None,
    ) -> str:
        from provisa.federation.store_connection import land_duckdb_native

        return self._run(
            lambda con: land_duckdb_native(
                con,
                catalog=_MAT_STORE_ALIAS,
                schema=schema,
                table=table,
                columns=columns,
                rows=rows,
                change_signal=change_signal,
                watermark_column=watermark_column,
            ),
        )

    def upsert_arrow(
        self,
        schema: str,
        table: str,
        columns: list[tuple[str, str]],
        pk_columns: list[str],
        data: Any,
    ) -> int:
        """Upsert an Arrow table by ``pk_columns`` under one lock hold (REQ-1865 row cache) --
        handed over columnar like ``write_mv``'s ``fresh``, never as per-row events."""
        from provisa.federation.store_connection import upsert_arrow_duckdb_native

        return self._run(
            lambda con: upsert_arrow_duckdb_native(
                con,
                catalog=_MAT_STORE_ALIAS,
                schema=schema,
                table=table,
                columns=columns,
                pk_columns=pk_columns,
                data=data,
            ),
        )

    def apply_change_group(self, group: list[Any]) -> None:
        """Apply the changes of several tables in ONE transaction of the store, while its lock
        is held: every table changes or none does, and no reader sees some of them."""
        from provisa.federation.store_connection import (
            apply_cdc_duckdb_native,
            delete_where_duckdb_native,
        )

        def apply(con: Any, changes: Any, events: list) -> None:
            apply_cdc_duckdb_native(
                con,
                catalog=_MAT_STORE_ALIAS,
                schema=changes.schema,
                table=changes.table,
                columns=changes.columns,
                pk_columns=changes.pk_columns,
                events=events,
            )

        def run(con: Any) -> None:
            con.execute("BEGIN TRANSACTION")
            try:
                for changes in group:
                    if changes.delete_where:
                        apply(con, changes, [])  # the table, if it is not there yet
                        delete_where_duckdb_native(
                            con,
                            catalog=_MAT_STORE_ALIAS,
                            schema=changes.schema,
                            table=changes.table,
                            matches=changes.delete_where,
                        )
                    apply(con, changes, changes.events)
            except BaseException:
                con.execute("ROLLBACK")
                raise
            con.execute("COMMIT")

        self._run(run)

    def apply_cdc(
        self,
        schema: str,
        table: str,
        columns: list[tuple[str, str]],
        pk_columns: list[str],
        events: list,
        *,
        report_unchanged: bool = False,
    ) -> dict[str, Any]:
        from provisa.federation.store_connection import apply_cdc_duckdb_native

        return self._run(
            lambda con: apply_cdc_duckdb_native(
                con,
                catalog=_MAT_STORE_ALIAS,
                schema=schema,
                table=table,
                columns=columns,
                pk_columns=pk_columns,
                events=events,
                report_unchanged=report_unchanged,
            ),
        )

    def ensure_row_cache_table(
        self, schema: str, table: str, columns: list[tuple[str, str]]
    ) -> None:
        from provisa.federation.store_connection import ensure_row_cache_table_duckdb_native

        self._run(
            lambda con: ensure_row_cache_table_duckdb_native(
                con, catalog=_MAT_STORE_ALIAS, schema=schema, table=table, columns=columns
            ),
        )

    def ensure_and_read_row_cache(
        self,
        schema: str,
        table: str,
        ensure_columns: list[tuple[str, str]],
        pk_columns: list[str],
        keys: list[tuple[Any, ...]],
    ) -> dict[tuple[Any, ...], Any]:
        """Reconcile the cache table's columns and read it back, under ONE lock hold.

        Doing this as two separate ``_with_store`` calls (ensure, then read) leaves a window
        between them: with ``--workers N``, another worker's ordinary whole-table materialize
        land can recreate this same table (without the cache's ``_row_cached_at``/
        ``_row_expires_at`` columns) in that gap, so the read that follows hits a table the
        reconcile step just fixed and now finds broken again -- confirmed live (``Binder Error:
        Referenced column "_row_expires_at" not found``) under a real 8-worker benchmark run.
        Holding the lock across both closes the window: no other worker's call can touch this
        file between the reconcile and the read that depends on it."""
        from provisa.federation.store_connection import (
            ensure_row_cache_table_duckdb_native,
            read_row_cache_duckdb_native,
        )

        def _do(con: Any) -> dict[tuple[Any, ...], Any]:
            ensure_row_cache_table_duckdb_native(
                con, catalog=_MAT_STORE_ALIAS, schema=schema, table=table, columns=ensure_columns
            )
            return read_row_cache_duckdb_native(
                con,
                catalog=_MAT_STORE_ALIAS,
                schema=schema,
                table=table,
                pk_columns=pk_columns,
                keys=keys,
            )

        return self._run(_do)

    def read_row_cache(
        self,
        schema: str,
        table: str,
        pk_columns: list[str],
        keys: list[tuple[Any, ...]],
    ) -> dict[tuple[Any, ...], Any]:
        from provisa.federation.store_connection import read_row_cache_duckdb_native

        return self._run(
            lambda con: read_row_cache_duckdb_native(
                con,
                catalog=_MAT_STORE_ALIAS,
                schema=schema,
                table=table,
                pk_columns=pk_columns,
                keys=keys,
            ),
        )

    def replace_filtered_rows(
        self,
        schema: str,
        table: str,
        columns: list[tuple[str, str]],
        pk_columns: list[str],
        *,
        where_sql: str,
        spool_path: str,
        filter_hash: str,
        filter_sql: str,
        fetched_at: Any,
    ) -> int:
        """Replace a filter's rows in a row-level replica, and record the fetch, under one lock
        hold and in one transaction (REQ-1915). The rows were spooled to ``spool_path`` before
        the lock was taken: the store's single writer is never held while a source is read."""
        from provisa.federation.store_connection import replace_filtered_rows_duckdb_native

        return _with_store(
            self._db_path,
            lambda con: replace_filtered_rows_duckdb_native(
                con,
                catalog=_MAT_STORE_ALIAS,
                schema=schema,
                table=table,
                columns=columns,
                pk_columns=pk_columns,
                where_sql=where_sql,
                spool_path=spool_path,
                filter_hash=filter_hash,
                filter_sql=filter_sql,
                fetched_at=fetched_at,
            ),
        )

    def filter_fetched_at(self, schema: str, table: str, filter_hash: str) -> Any:
        """When a filter was last fetched into a row-level replica, or None (REQ-1915)."""
        from provisa.federation.store_connection import filter_fetched_at_duckdb_native

        return _with_store(
            self._db_path,
            lambda con: filter_fetched_at_duckdb_native(
                con,
                catalog=_MAT_STORE_ALIAS,
                schema=schema,
                table=table,
                filter_hash=filter_hash,
            ),
            read_only=True,
        )

    def tombstone_row_cache(
        self,
        schema: str,
        table: str,
        pk_columns: list[str],
        keys: list[tuple[Any, ...]],
    ) -> None:
        from provisa.federation.store_connection import tombstone_row_cache_duckdb_native

        self._run(
            lambda con: tombstone_row_cache_duckdb_native(
                con,
                catalog=_MAT_STORE_ALIAS,
                schema=schema,
                table=table,
                pk_columns=pk_columns,
                keys=keys,
            ),
        )

    def persist(
        self,
        schema: str,
        table: str,
        columns: list[tuple[str, str]],
        rows: list[dict],
        persist: str,
        pk_columns: list[str] | None,
    ) -> str:
        from provisa.federation.store_connection import persist_duckdb_native

        return self._run(
            lambda con: persist_duckdb_native(
                con,
                catalog=_MAT_STORE_ALIAS,
                schema=schema,
                table=table,
                columns=columns,
                rows=rows,
                persist=persist,
                pk_columns=pk_columns,
            ),
        )

    # -- replica builds (REQ-1915): a build table, filled a batch per operation, then swapped --

    def replica_begin(
        self, schema: str, table: str, build: str, columns: list[tuple[str, str]]
    ) -> None:
        """Create the empty build table ``build`` for the replica ``table``, dropping one a dead
        build left. Refuses when a view stands at the replica's name."""
        from provisa.federation.replica_guard import require_duckdb_replica_table
        from provisa.federation.store_connection import (
            _create_ddl,
            _duckdb_dialect,
            _ensure_schema,
            _qualified,
        )

        def _do(con: Any) -> None:
            _ensure_schema(con, _MAT_STORE_ALIAS, schema, _duckdb_dialect())
            require_duckdb_replica_table(
                con, _MAT_STORE_ALIAS, schema, table, action="build the replica at"
            )
            con.execute(f"DROP TABLE IF EXISTS {_qualified(_MAT_STORE_ALIAS, schema, build)}")
            con.execute(_create_ddl(_MAT_STORE_ALIAS, schema, build, columns))

        self._run(_do, unseen=True)

    def replica_write(self, schema: str, build: str, names: list[str], batch: Any) -> None:
        """Append one Arrow record batch to the build table, read in place by the store."""
        import pyarrow as pa  # noqa: PLC0415

        from provisa.federation.store_connection import _qualified

        collist = ", ".join(f'"{n}"' for n in names)

        def _do(con: Any) -> None:
            con.register("_replica_batch", pa.Table.from_batches([batch]))
            try:
                con.execute(
                    f"INSERT INTO {_qualified(_MAT_STORE_ALIAS, schema, build)} ({collist}) "
                    f'SELECT {collist} FROM "_replica_batch"'
                )
            finally:
                con.unregister("_replica_batch")

        self._run(_do, unseen=True)

    def replica_swap(self, schema: str, table: str, build: str) -> None:
        """Replace the replica with the build table: drop and rename in one transaction."""
        from provisa.federation.store_connection import _qualified

        def _do(con: Any) -> None:
            con.execute("BEGIN")
            try:
                con.execute(f"DROP TABLE IF EXISTS {_qualified(_MAT_STORE_ALIAS, schema, table)}")
                con.execute(
                    f'ALTER TABLE {_qualified(_MAT_STORE_ALIAS, schema, build)} RENAME TO "{table}"'
                )
                con.execute("COMMIT")
            except BaseException:
                con.execute("ROLLBACK")
                raise

        self._run(_do)

    def replica_index(
        self, schema: str, table: str, name: str, columns: list[str], *, primary: bool
    ) -> None:
        """Build one index of the standing replica (REQ-2015), unless it is there: its primary
        key (DuckDB names a table's key itself), or the index ``name`` on ``columns``. Rows the
        key repeats raise ``replica_indexes.DuplicateKey``. No row changes, so no reader's copy
        is made stale (``unseen``)."""
        import duckdb

        from provisa.federation.replica_indexes import DuplicateKey
        from provisa.federation.store_connection import _qualified

        replica = _qualified(_MAT_STORE_ALIAS, schema, table)
        cols = ", ".join('"' + c.replace('"', '""') + '"' for c in columns)

        def _do(con: Any) -> None:
            if primary:
                held = engine_memory.first_row(
                    con.execute(
                        "SELECT 1 FROM duckdb_constraints() WHERE database_name = ? "
                        "AND schema_name = ? AND table_name = ? AND constraint_type = 'PRIMARY KEY'",
                        [_MAT_STORE_ALIAS, schema, table],
                    )
                )
                if held is None:
                    # DuckDB refuses a key on a table any index depends on, so a join index built
                    # before the key (a failed earlier attempt built it, and the key then failed
                    # on every later one) comes off for the ALTER and goes back as it was.
                    standing = con.execute(
                        "SELECT index_name, sql FROM duckdb_indexes() WHERE database_name = ? "
                        "AND schema_name = ? AND table_name = ?",
                        [_MAT_STORE_ALIAS, schema, table],
                    ).fetchall()
                    for index, _sql in standing:
                        escaped = index.replace('"', '""')
                        schema_part = schema.replace('"', '""')
                        con.execute(f'DROP INDEX {_MAT_STORE_ALIAS}."{schema_part}"."{escaped}"')
                    try:
                        con.execute(f"ALTER TABLE {replica} ADD PRIMARY KEY ({cols})")
                    except duckdb.ConstraintException as exc:
                        raise DuplicateKey(columns, str(exc).splitlines()[0]) from exc
                    finally:
                        if standing:
                            # The catalog's own DDL names the table without its database.
                            con.execute(f"USE {_MAT_STORE_ALIAS}")
                            for _index, sql in standing:
                                con.execute(sql)
                return
            con.execute(f'CREATE INDEX IF NOT EXISTS "{name}" ON {replica} ({cols})')

        self._run(_do, unseen=True)

    def replica_abort(self, schema: str, build: str) -> None:
        """Discard the build table."""
        from provisa.federation.store_connection import _qualified

        self._run(
            lambda con: con.execute(
                f"DROP TABLE IF EXISTS {_qualified(_MAT_STORE_ALIAS, schema, build)}"
            ),
            unseen=True,
        )

    def table_columns(self, schema: str, table: str) -> list[str] | None:
        """The store table's column names in ordinal order, or ``None`` when it does not exist."""
        return self._run(lambda con: _table_columns(con, schema, table))

    def column_lists(self) -> dict[tuple[str, str], list[str]]:
        """Every store table's column names in ordinal order, by (schema, table), read in one
        read-only open: a replica reconcile keeps a table whose columns already match without
        opening the store for a write (which would advance its generation) once per table. A store
        whose file has not been written yet holds no tables."""
        if not self._written():
            return {}
        rows = self._run(
            lambda con: con.execute(
                "SELECT schema_name, table_name, column_name FROM duckdb_columns() "
                "WHERE database_name = ? ORDER BY schema_name, table_name, column_index",
                [_MAT_STORE_ALIAS],
            ).fetchall(),
            read_only=True,
        )
        held: dict[tuple[str, str], list[str]] = {}
        for schema, table, column in rows:
            held.setdefault((schema, table), []).append(column)
        return held

    def tables(self, schema: str) -> list[str]:
        """The tables the store holds in ``schema``; none when the store has no such schema yet
        (a schema is created by the first write into it)."""
        return [
            row[0]
            for row in self._run(
                lambda con: con.execute(
                    "SELECT table_name FROM duckdb_tables() "
                    "WHERE database_name = ? AND schema_name = ?",
                    [_MAT_STORE_ALIAS, schema],
                ).fetchall(),
            )
        ]

    def row_counts(self, schema: str) -> dict[str, int]:
        """The rows each table of ``schema`` holds, read in one operation on the store: a replica
        build swapping in beside it (drop and rename, ``replica_swap``) lands before or after it,
        never between the listing and a count. A build table (``BUILD_TABLE_PREFIX``) is a build
        in progress, not a table anything reads, and is left out."""
        from provisa.federation.replica_target import BUILD_TABLE_PREFIX
        from provisa.federation.store_connection import _qualified

        def _counts(con: Any) -> dict[str, int]:
            names = [
                row[0]
                for row in con.execute(
                    "SELECT table_name FROM duckdb_tables() "
                    "WHERE database_name = ? AND schema_name = ?",
                    [_MAT_STORE_ALIAS, schema],
                ).fetchall()
                if not row[0].startswith(BUILD_TABLE_PREFIX)
            ]
            return {
                name: int(
                    con.execute(
                        f"SELECT count(*) FROM {_qualified(_MAT_STORE_ALIAS, schema, name)}"
                    ).fetchone()[0]
                )
                for name in names
            }

        return self._run(_counts)

    def execute(self, sql: str, params: list | None = None) -> list[tuple]:
        """Run one statement against the store (``mat_store.*`` names resolve) and return its rows.
        For the MV-maintenance statements that act on the store alone (reclaim/orphan DROP, SHOW
        TABLES) — the engine connection never ATTACHes this file (REQ-1901) — and the API-result
        cache's statements, whose values bind at ``?`` through ``params``."""
        if params is None:
            return self._run(lambda con: con.execute(sql).fetchall())
        return self._run(lambda con: con.execute(sql, params).fetchall())

    def write_mv(
        self,
        schema: str,
        table: str,
        fresh: Any,
        plan: Callable[[list[str] | None], list[str]],
    ) -> int:
        """Write an MV refresh into the store under ONE lock hold; return the target's row count.

        ``fresh`` is the MV SELECT's result, computed by the ENGINE (which reads the sources) and
        handed over as Arrow (a ``RecordBatchReader`` streams: it is staged into a temp table batch
        by batch, never materialized in Python). ``plan(existing_columns)`` returns the store-side
        statements, written against ``_mv_fresh`` for the fresh rows and ``mat_store.<schema>.<table>``
        for the target — the same CTAS / DELETE+INSERT / bitemporal-append statements the engine
        path runs, so both paths share one set of semantics. ``existing_columns`` is read inside the
        same lock hold the statements run under."""

        def _do(con: Any) -> int:
            con.register("_mv_fresh_src", fresh)
            try:
                con.execute("CREATE TEMP TABLE _mv_fresh AS SELECT * FROM _mv_fresh_src")
            finally:
                con.unregister("_mv_fresh_src")
            con.execute(f'CREATE SCHEMA IF NOT EXISTS {_MAT_STORE_ALIAS}."{schema}"')
            for stmt in plan(_table_columns(con, schema, table)):
                con.execute(stmt)
            row = engine_memory.first_row(
                con.execute(f'SELECT COUNT(*) FROM {_MAT_STORE_ALIAS}."{schema}"."{table}"')
            )
            assert row is not None  # COUNT(*) always yields a row
            return int(row[0])

        return self._run(_do)

    def fetch_arrow(self, schema: str, table: str) -> tuple[Any, StoreCanary]:
        """Full current contents of a landed/materialized table, as Arrow, plus the store canary
        it is current as of -- the read half of this module's contract. A worker copies the table
        into its own connection before a query that references it, and re-copies only once
        ``canary()`` no longer matches (some process wrote the store since)."""
        return self._run(
            lambda con: zoned_times_as_text(con, f'{_MAT_STORE_ALIAS}."{schema}"."{table}"'),
            read_only=True,
            canary=True,
        )

    def canary(self) -> StoreCanary:
        """The store's current canary (no lock: a stat is atomic, and a mismatch only re-copies)."""
        return store_canary(self._db_path)


#: The Arrow field metadata naming a column :func:`zoned_times_as_text` sent as its text: its
#: DuckDB type, which the copy casts it back to.
ZONED_TIME_TYPE = b"provisa.duckdb_type"


def zoned_times_as_text(con: Any, relation: str) -> Any:
    """``SELECT *`` of ``relation`` as Arrow, a time with its offset (TIMETZ, or a list of them)
    sent as its text and its field marked with its type (:data:`ZONED_TIME_TYPE`): Arrow has no
    time with a zone, and DuckDB hands one over as a time64, its wall clock without its offset
    (REQ-2173, REQ-2176)."""
    import pyarrow as pa

    zoned = {
        name: kind
        for name, kind, *_ in con.execute(f"DESCRIBE {relation}").fetchall()
        if kind in ("TIME WITH TIME ZONE", "TIME WITH TIME ZONE[]")
    }
    if not zoned:
        return con.sql(f"SELECT * FROM {relation}").to_arrow_table()

    def quoted(name: str) -> str:
        return '"' + name.replace('"', '""') + '"'

    as_text = ", ".join(
        f"CAST({quoted(n)} AS {'VARCHAR[]' if k.endswith('[]') else 'VARCHAR'}) AS {quoted(n)}"
        for n, k in zoned.items()
    )
    table = con.sql(f"SELECT * REPLACE ({as_text}) FROM {relation}").to_arrow_table()
    fields = [
        f.with_metadata({ZONED_TIME_TYPE: zoned[f.name].encode()}) if f.name in zoned else f
        for f in table.schema
    ]
    return table.cast(pa.schema(fields))


class EngineAttachedStore(_SyncedStore):
    """REQ-1999: a store the engine holds attached on its own connection as ``mat_store`` -- a
    MotherDuck database -- written with the same DuckDB statements as the embedded store file, each
    operation on a cursor of that connection. A server store has none of the file's single writer:
    no lock is taken, no write generation is kept, and the engine reads it in place rather than
    copying a table per statement, so the copy's canary has nothing to answer."""

    def __init__(self, con: Any, listing: Any) -> None:
        self._con = con
        # The engine's ``DuckDBRuntime._listing``: the store's catalog listings run on the engine
        # connection, which an unreachable source's attach would otherwise fail (#256).
        self._listing = listing

    def _written(self) -> bool:
        return True  # a database the engine holds attached exists

    def _run(
        self, fn: Any, *, read_only: bool = False, canary: bool = False, unseen: bool = False
    ) -> Any:
        del read_only, unseen  # nothing to lock or count on a server store
        if canary:
            raise RuntimeError(_READ_IN_PLACE)
        from provisa.core import request_deadline

        def _once() -> Any:
            cur = self._con.cursor()
            try:
                with request_deadline.cancel_on_deadline(cur.interrupt):
                    return fn(cur)
            finally:
                cur.close()

        return self._listing(_once)

    def canary(self) -> StoreCanary:
        raise RuntimeError(_READ_IN_PLACE)


_READ_IN_PLACE = "a store attached on the engine connection is read in place, never copied"


def get_broker(db_path: str) -> _SyncedStore:
    """A handle for `db_path` whose every method call independently opens, uses, and closes the
    file (see `_SyncedStore`/`_with_store`) — cheap to call repeatedly; no state to share or
    reconnect, so every caller gets a fresh, equally-valid handle."""
    return _SyncedStore(db_path)


def copy_schema(
    src_path: str,
    src_schema: str,
    dst_path: str,
    dst_schema: str,
    tables: list[str] | None = None,
    renamed: dict[str, str] | None = None,
) -> list[str]:
    """Copy every table of ``src_schema`` in the store ``src_path`` -- or those of ``tables`` it
    holds -- into ``dst_schema`` of the store ``dst_path``, rows and all, each replacing a table of
    its name there; the tables copied, by name (REQ-2006: a demo's replicas -- its seed, its
    template's, a sandbox's -- copied from rows already landed, never read from the demo's sources;
    its bitemporal views' append logs likewise, REQ-1162). ``renamed`` names the tables whose copy
    takes another name, ``{name in src_schema: name in dst_schema}`` (a seed adopted on a node
    whose stores suffix its data's names); every other keeps its own.

    Both stores are held under their own locks for the whole copy: the source READ_ONLY, so a
    template is never changed by being copied, and the target written as one operation."""

    def _copy(con: Any) -> list[str]:
        names = [
            r[0]
            for r in con.execute(
                "SELECT table_name FROM duckdb_tables() WHERE database_name = ? AND schema_name = ? "
                "ORDER BY table_name",
                [_MAT_STORE_ALIAS, src_schema],
            ).fetchall()
            if tables is None or r[0] in tables
        ]

        def _into(target: Any) -> None:
            target.execute(f"ATTACH '{src_path}' AS copy_source (TYPE duckdb, READ_ONLY)")
            try:
                target.execute(f'CREATE SCHEMA IF NOT EXISTS {_MAT_STORE_ALIAS}."{dst_schema}"')
                for name in names:
                    # Only the tables ``renamed`` names take another name; the rest keep theirs.
                    copy = (renamed or {}).get(name, name)
                    target.execute(
                        f'CREATE OR REPLACE TABLE {_MAT_STORE_ALIAS}."{dst_schema}"."{copy}" AS '
                        f'SELECT * FROM copy_source."{src_schema}"."{name}"'
                    )
            finally:
                target.execute("DETACH copy_source")

        _with_store(dst_path, _into)
        return names

    # The source's lock is taken first and held across the target's: a writer of the template
    # cannot land between the list of its tables and their copy.
    return _with_store(src_path, _copy, read_only=True)
