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

import json
import logging
import os
import threading
import time
from collections.abc import Callable
from typing import Any

import sqlglot.expressions as exp

from provisa.core import engine_memory
from provisa.core.host_lock import lock_fd, unlock_fd
from provisa.federation.store_changes import (
    StoreCanary,
    StoreChanges,
    Written,
)

log = logging.getLogger(__name__)

_MAT_STORE_ALIAS = "mat_store"


def _duck(node: exp.Expr) -> str:
    """``node`` written for DuckDB, where the store executes it (REQ-913)."""
    return node.sql("duckdb", normalize_functions=False)


def _store_table(schema: str, table: str) -> exp.Table:
    """``mat_store."schema"."table"``: a table of the attached store."""
    return exp.table_(
        exp.to_identifier(table, quoted=True),
        db=exp.to_identifier(schema, quoted=True),
        catalog=exp.to_identifier(_MAT_STORE_ALIAS),
    )


def _store_schema(schema: str) -> exp.Table:
    """``mat_store."schema"``: a schema of the attached store, as a CREATE SCHEMA names it."""
    return exp.table_(
        exp.to_identifier(schema, quoted=True), db=exp.to_identifier(_MAT_STORE_ALIAS)
    )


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


_CHANGES_SUFFIX = ".changes"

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
        self.changes = StoreChanges()
        from provisa.core import engine_memory

        self.db = engine_memory.connect(_MEMORY_PATH)
        engine_memory.log_limit(self.db, "in-memory store")
        from provisa.federation.duckdb_quoting import attach

        self.db.execute(attach(_MEMORY_PATH, _MAT_STORE_ALIAS))


_memory_store: _MemoryStore | None = None
_memory_store_guard = threading.Lock()


def _memory() -> _MemoryStore:
    global _memory_store
    with _memory_store_guard:
        if _memory_store is None:
            _memory_store = _MemoryStore()
        return _memory_store


def _with_memory_store(fn: Any, *, canary: bool, written: Written) -> Any:
    """``_with_store`` for the in-memory store: the same one-operation-at-a-time contract and the
    same record of its changes, held in this process instead of in files."""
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
            if written:
                store.changes = store.changes.after(written)
        return (result, store.changes.generation) if canary else result


#: The record last read of each store, by its path.
_changes_read: dict[str, StoreChanges] = {}


def store_changes(db_path: str) -> StoreChanges:
    """The store's record of its changes, advanced (under the sentinel lock) by every operation
    that changes a table, from any process. An exact counter, not a file mtime -- mtime ticks
    coarsely enough that a same-size write inside one tick would look unchanged. Every read of a
    copied table asks, so the record's count is its first line, and the rest is read only when
    that count is not the one last read here."""
    if db_path == _MEMORY_PATH:
        return _memory().changes
    try:
        with open(db_path + _CHANGES_SUFFIX) as f:
            generation = int(f.readline())
            known = _changes_read.get(db_path)
            if known is not None and known.generation == generation:
                return known
            every, tables = json.load(f)
    except FileNotFoundError:
        return StoreChanges()  # nothing has written this store
    changes = _changes_read[db_path] = StoreChanges(generation, every, tables)
    return changes


def store_canary(db_path: str) -> StoreCanary:
    """The store's count of its writes: a copy of a table taken at generation G is current while
    the table has not changed since G (:meth:`StoreChanges.holds`)."""
    return store_changes(db_path).generation


def _record_changes(db_path: str, written: Written) -> None:
    """Record what an operation changed. Caller holds the sentinel lock; the replace is atomic, so
    an unlocked reader sees either the old or the new record, never a torn one."""
    changes = store_changes(db_path).after(written)
    tmp = db_path + _CHANGES_SUFFIX + ".tmp"
    with open(tmp, "w") as f:
        f.write(f"{changes.generation}\n")
        json.dump([changes.every, changes.tables], f)
    os.replace(tmp, db_path + _CHANGES_SUFFIX)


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
    written: Written | None = None,
) -> Any:
    """Acquire the sentinel lock for `db_path` (waiting at most the request's remaining budget),
    ATTACH it under the `mat_store` alias, run `fn(con)` (cancellable at the request deadline), then
    DETACH (close) and release the lock -- see module docstring. The lock file itself is never read
    or written to; its only role is to be an `flock`-able handle, created if missing.

    ``read_only`` ATTACHes READ_ONLY. ``written`` is what the operation changes: its tables' copies
    are stale from here (even on failure -- a partial write must not look unchanged), and no other
    table's is. Not given, a call that is not ``read_only`` may change any of them. One that
    changes nothing a reader sees -- a replica's build table, which nothing reads until it is
    swapped in -- gives an empty one. ``canary`` returns ``(result, generation)`` read while the
    lock is still held, so no writer can land between the read and the generation it is tagged
    with."""
    if written is None:
        written = Written(every=not read_only)
    if db_path == _MEMORY_PATH:
        return _with_memory_store(fn, canary=canary, written=written)

    from provisa.core import request_deadline

    if written:
        # REQ-2006: a demo sandbox's store may not grow past its folder's disk cap.
        from provisa.core.sandbox_limits import org_of_store, require_room

        org = org_of_store(db_path)
        if org is not None:
            require_room(org)
    lock_path = db_path + _LOCK_SUFFIX
    from provisa.federation.duckdb_quoting import attach, attach_option

    modes = [attach_option("TYPE", "duckdb")] + ([attach_option("READ_ONLY")] if read_only else [])
    with open(lock_path, "a+") as lockfile:
        _lock_exclusive(lockfile.fileno(), lock_path)
        # A file that is not there is made by the ATTACH, and holds none of the tables that a
        # record left beside it tells of.
        made = not os.path.exists(db_path)
        try:
            cap, host = _take_host()
            try:
                host.execute(attach(db_path, _MAT_STORE_ALIAS, *modes))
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
                if written or made:
                    _record_changes(db_path, Written(every=True) if made else written)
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


def _kinds(sql: str) -> set[str]:
    """The kinds of the statements of ``sql``, by DuckDB's own parser."""
    import duckdb

    return {statement.type.name for statement in duckdb.extract_statements(sql)}


def _only_reads(sql: str) -> bool:
    return _kinds(sql) == {"SELECT"}


def _changes_no_row(sql: str) -> bool:
    """DuckDB files ANALYZE, which gathers statistics, as VACUUM."""
    return _kinds(sql) <= {"SELECT", "VACUUM"}


class _SyncedStore:
    """Per-runtime handle exposing the same method surface `duckdb_runtime.py`/
    `query_residency.py` already call — each method opens the file, does its one operation, and
    closes it (see `_with_store`); nothing here is stateful or held open between calls."""

    def __init__(self, db_path: str) -> None:
        self._db_path = db_path

    def _run(
        self,
        fn: Any,
        *,
        read_only: bool = False,
        canary: bool = False,
        written: Written | None = None,
    ) -> Any:
        """Run ``fn(con)`` on a connection with the store attached as ``mat_store``: here, the
        store file opened and closed for this one operation (``_with_store``)."""
        return _with_store(self._db_path, fn, read_only=read_only, canary=canary, written=written)

    def _written(self) -> bool:
        """Whether the store exists to be read: its file is created by the first write into it,
        and a read-only open of a file that is not there fails."""
        return self._db_path == _MEMORY_PATH or os.path.exists(self._db_path)

    def _read(self, fn: Any) -> Any:
        """Run ``fn(con)``, which reads the store and changes nothing. A store whose file is not
        written yet is made by the open, and read empty."""
        return self._run(fn, read_only=self._written(), written=Written())

    def reconcile(self, schema: str, table: str, columns: list[tuple[str, str]]) -> str:
        from provisa.federation.store_connection import reconcile_duckdb_native

        written = Written((schema, table))

        def _do(con: Any) -> str:
            status = reconcile_duckdb_native(
                con, catalog=_MAT_STORE_ALIAS, schema=schema, table=table, columns=columns
            )
            if status == "kept":
                written.clear()
            return status

        return self._run(_do, written=written)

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
            written=Written((schema, table)),
        )

    def append_arrow(self, schema: str, table: str, batch: Any) -> None:
        """Append an Arrow record batch to the standing table ``schema.table`` (REQ-990)."""
        from provisa.federation.store_connection import append_arrow_duckdb_native

        self._run(
            lambda con: append_arrow_duckdb_native(
                con, catalog=_MAT_STORE_ALIAS, schema=schema, table=table, batch=batch
            ),
            written=Written((schema, table)),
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

        self._run(run, written=Written(*((c.schema, c.table) for c in group)))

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
            written=Written((schema, table)),
        )

    def ensure_row_cache_table(
        self, schema: str, table: str, columns: list[tuple[str, str]]
    ) -> None:
        from provisa.federation.store_connection import ensure_row_cache_table_duckdb_native

        written = Written((schema, table))

        def _do(con: Any) -> None:
            if not ensure_row_cache_table_duckdb_native(
                con, catalog=_MAT_STORE_ALIAS, schema=schema, table=table, columns=columns
            ):
                written.clear()

        self._run(_do, written=written)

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

        written = Written((schema, table))

        def _do(con: Any) -> dict[tuple[Any, ...], Any]:
            if not ensure_row_cache_table_duckdb_native(
                con, catalog=_MAT_STORE_ALIAS, schema=schema, table=table, columns=ensure_columns
            ):
                written.clear()
            return read_row_cache_duckdb_native(
                con,
                catalog=_MAT_STORE_ALIAS,
                schema=schema,
                table=table,
                pk_columns=pk_columns,
                keys=keys,
            )

        return self._run(_do, written=written)

    def read_row_cache(
        self,
        schema: str,
        table: str,
        pk_columns: list[str],
        keys: list[tuple[Any, ...]],
    ) -> dict[tuple[Any, ...], Any]:
        from provisa.federation.store_connection import read_row_cache_duckdb_native

        return self._read(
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
        where: Any,
        spool_path: str,
        refetched: list[Any],
        asked: list[tuple[Any, ...]],
        filter_hash: str,
        filter_sql: str,
        fetched_at: Any,
    ) -> list[tuple[Any, ...]]:
        """Replace a filter's rows in a row-level replica, and record the fetch, under one lock
        hold and in one transaction (REQ-1915), or answer the keys still to be asked for
        (``store_connection._replace_fetched``). The rows were spooled to ``spool_path`` before
        the lock was taken: the store's single writer is never held while a source is read."""
        from provisa.federation.store_connection import replace_filtered_rows_duckdb_native

        return self._run(
            lambda con: replace_filtered_rows_duckdb_native(
                con,
                catalog=_MAT_STORE_ALIAS,
                schema=schema,
                table=table,
                columns=columns,
                pk_columns=pk_columns,
                where=where,
                spool_path=spool_path,
                refetched=refetched,
                asked=asked,
                filter_hash=filter_hash,
                filter_sql=filter_sql,
                fetched_at=fetched_at,
            ),
            written=Written((schema, table)),
        )

    def filters_fetched_at(self, schema: str, table: str, digests: list[str]) -> dict[str, Any]:
        """When each of ``digests`` was last fetched whole into a row-level replica (REQ-1915);
        one that never was is absent."""
        from provisa.federation.store_connection import filters_fetched_at_duckdb_native

        return self._read(
            lambda con: filters_fetched_at_duckdb_native(
                con, catalog=_MAT_STORE_ALIAS, schema=schema, table=table, digests=digests
            )
        )

    def replace_joined_rows(
        self,
        schema: str,
        table: str,
        columns: list[tuple[str, str]],
        pk_columns: list[str],
        *,
        by: str,
        values: list[Any],
        parts: list[Any],
        asked: list[tuple[Any, ...]],
        recorded: list[tuple[str, str]],
        fetched_at: Any,
    ) -> list[tuple[Any, ...]]:
        """Replace the rows a join read by the values of one column in a row-level replica, and
        record the fetch, under one lock hold and in one transaction (REQ-1865), or answer the
        keys still to be asked for (``store_connection._replace_fetched``)."""
        from provisa.federation.store_connection import replace_joined_rows_duckdb_native

        return self._run(
            lambda con: replace_joined_rows_duckdb_native(
                con,
                catalog=_MAT_STORE_ALIAS,
                schema=schema,
                table=table,
                columns=columns,
                pk_columns=pk_columns,
                by=by,
                values=values,
                parts=parts,
                asked=asked,
                recorded=recorded,
                fetched_at=fetched_at,
            ),
            written=Written((schema, table)),
        )

    def reap_row_cache(
        self, schema: str, table: str, *, landed_before: Any, expired_before: Any
    ) -> int:
        """Delete a row-level replica's rows past their horizon, with the records of the fetches
        that brought them, under one lock hold (REQ-1865). Returns the rows deleted."""
        from provisa.federation.store_connection import reap_row_cache_duckdb_native

        written = Written((schema, table))

        def _do(con: Any) -> int:
            deleted = reap_row_cache_duckdb_native(
                con,
                catalog=_MAT_STORE_ALIAS,
                schema=schema,
                table=table,
                landed_before=landed_before,
                expired_before=expired_before,
            )
            if not deleted:
                written.clear()
            return deleted

        return self._run(_do, written=written)

    def tombstone_row_cache(
        self,
        schema: str,
        table: str,
        pk_columns: list[str],
        keys: list[tuple[Any, ...]],
        fetched_at: Any,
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
                fetched_at=fetched_at,
            ),
            written=Written((schema, table)),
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
            written=Written((schema, table)),
        )

    # -- replica builds (REQ-1915): a build table, filled a batch per operation, then swapped --

    def replica_begin(
        self, schema: str, table: str, build: str, columns: list[tuple[str, str]]
    ) -> None:
        """Create the empty build table ``build`` for the replica ``table``, dropping one a dead
        build left. Refuses when a view stands at the replica's name."""
        from provisa.federation.replica_guard import require_duckdb_replica_table
        from provisa.federation.sql_nodes import drop_table
        from provisa.federation.store_connection import (
            _create_ddl,
            _duckdb_dialect,
            _ensure_schema,
        )

        def _do(con: Any) -> None:
            _ensure_schema(con, _MAT_STORE_ALIAS, schema, _duckdb_dialect())
            require_duckdb_replica_table(
                con, _MAT_STORE_ALIAS, schema, table, action="build the replica at"
            )
            con.execute(_duck(drop_table(_store_table(schema, build))))
            con.execute(_create_ddl(_MAT_STORE_ALIAS, schema, build, columns))

        self._run(_do, written=Written())

    def replica_write(self, schema: str, build: str, names: list[str], batch: Any) -> None:
        """Append one Arrow record batch to the build table, read in place by the store."""
        import pyarrow as pa  # noqa: PLC0415

        from provisa.federation.sql_nodes import insert_select

        copy = insert_select(
            _store_table(schema, build), names, exp.table_("_replica_batch", quoted=True)
        )

        def _do(con: Any) -> None:
            con.register("_replica_batch", pa.Table.from_batches([batch]))
            try:
                con.execute(_duck(copy))
            finally:
                con.unregister("_replica_batch")

        self._run(_do, written=Written())

    def replica_swap(self, schema: str, table: str, build: str) -> None:
        """Replace the replica with the build table: drop and rename in one transaction."""
        from provisa.federation.sql_nodes import drop_table

        rename = exp.Alter(
            this=_store_table(schema, build),
            kind="TABLE",
            actions=[exp.AlterRename(this=exp.table_(exp.to_identifier(table, quoted=True)))],
        )

        def _do(con: Any) -> None:
            con.execute("BEGIN")
            try:
                con.execute(_duck(drop_table(_store_table(schema, table))))
                con.execute(_duck(rename))
                con.execute("COMMIT")
            except BaseException:
                con.execute("ROLLBACK")
                raise

        self._run(_do, written=Written((schema, table)))

    def replica_index(
        self, schema: str, table: str, name: str, columns: list[str], *, primary: bool
    ) -> None:
        """Build one index of the standing replica (REQ-2015), unless it is there: its primary
        key (DuckDB names a table's key itself), or the index ``name`` on ``columns``. Rows the
        key repeats raise ``replica_indexes.DuplicateKey``. No row changes, so no reader's copy
        is made stale."""
        import duckdb

        from provisa.federation.replica_indexes import DuplicateKey
        from provisa.federation.sql_nodes import columns as column_nodes
        from provisa.security.source_errors import told

        replica = _store_table(schema, table)
        keys = column_nodes(columns)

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
                        dropped = exp.Drop(tables=[_store_table(schema, index)], kind="INDEX")
                        con.execute(_duck(dropped))
                    add_key = exp.Alter(
                        this=replica.copy(),
                        kind="TABLE",
                        actions=[
                            exp.AddConstraint(
                                expressions=[exp.PrimaryKey(expressions=[k.copy() for k in keys])]
                            )
                        ],
                    )
                    try:
                        con.execute(_duck(add_key))
                    except duckdb.ConstraintException as exc:
                        said = told(exc)  # REQ-2087: without the key's values
                        raise DuplicateKey(columns, str(said).splitlines()[0]) from said
                    finally:
                        if standing:
                            # The catalog's own DDL names the table without its database.
                            con.execute(f"USE {_MAT_STORE_ALIAS}")
                            for _index, sql in standing:
                                con.execute(sql)
                return
            index = exp.Create(
                this=exp.Index(
                    this=exp.to_identifier(name, quoted=True),
                    table=replica.copy(),
                    params=exp.IndexParameters(columns=[k.copy() for k in keys]),
                ),
                kind="INDEX",
                exists=True,
            )
            con.execute(_duck(index))

        self._run(_do, written=Written())

    def replica_abort(self, schema: str, build: str) -> None:
        """Discard the build table."""
        from provisa.federation.sql_nodes import drop_table

        dropped = _duck(drop_table(_store_table(schema, build)))
        self._run(lambda con: con.execute(dropped), written=Written())

    def table_columns(self, schema: str, table: str) -> list[str] | None:
        """The store table's column names in ordinal order, or ``None`` when it does not exist."""
        return self._read(lambda con: _table_columns(con, schema, table))

    def column_lists(self) -> dict[tuple[str, str], list[tuple[str, str]]]:
        """Every store table's (column name, type) in ordinal order, by (schema, table), read in one
        read-only open: a replica reconcile keeps a table whose columns already match without
        opening the store for a write (which would advance its generation) once per table. A store
        whose file has not been written yet holds no tables."""
        if not self._written():
            return {}
        rows = self._run(
            lambda con: con.execute(
                "SELECT schema_name, table_name, column_name, data_type FROM duckdb_columns() "
                "WHERE database_name = ? ORDER BY schema_name, table_name, column_index",
                [_MAT_STORE_ALIAS],
            ).fetchall(),
            read_only=True,
        )
        held: dict[tuple[str, str], list[tuple[str, str]]] = {}
        for schema, table, column, kind in rows:
            held.setdefault((schema, table), []).append((column, kind))
        return held

    def tables(self, schema: str) -> list[str]:
        """The tables the store holds in ``schema``; none when the store has no such schema yet
        (a schema is created by the first write into it)."""
        return [
            row[0]
            for row in self._read(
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
                        _duck(
                            exp.select(exp.Count(this=exp.Star())).from_(_store_table(schema, name))
                        )
                    ).fetchone()[0]
                )
                for name in names
            }

        return self._read(_counts)

    def execute(
        self, sql: str, params: list | None = None, *, written: Written | None = None
    ) -> list[tuple]:
        """Run one statement against the store (``mat_store.*`` names resolve) and return its rows.
        For the MV-maintenance statements that act on the store alone (reclaim/orphan DROP, SHOW
        TABLES) — the engine connection never ATTACHes this file (REQ-1901) — and the API-result
        cache's statements, whose values bind at ``?`` through ``params``. ``written``: what the
        statement changes; one that does not say may have changed any table."""
        bound = [] if params is None else [params]

        def _do(con: Any) -> list[tuple]:
            return con.execute(sql, *bound).fetchall()

        if _only_reads(sql):
            return self._read(_do)
        return self._run(_do, written=Written() if _changes_no_row(sql) else written)

    def read_arrow(self, sql: str) -> Any:
        """The rows of ``sql``, a SELECT of the store alone, as an Arrow table (REQ-990)."""
        return self._read(lambda con: con.sql(sql).to_arrow_table())

    def execute_all(self, sqls: list[str], *, written: Written | None = None) -> None:
        """Run ``sqls`` against the store in order under ONE lock hold and in one transaction: a
        reader copies the store before the first or after the last, never between two (rows
        deleted, the ones that take their place not yet inserted), and one that fails leaves the
        store as it was before the first. ``written`` as for :meth:`execute`."""

        def _do(con: Any) -> None:
            con.execute("BEGIN TRANSACTION")
            try:
                for sql in sqls:
                    con.execute(sql)
            except BaseException:
                con.execute("ROLLBACK")
                raise
            con.execute("COMMIT")

        self._run(_do, written=written)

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
            con.execute(_duck(exp.Create(this=_store_schema(schema), kind="SCHEMA", exists=True)))
            for stmt in plan(_table_columns(con, schema, table)):
                con.execute(stmt)
            count = exp.select(exp.Count(this=exp.Star())).from_(_store_table(schema, table))
            row = engine_memory.first_row(con.execute(_duck(count)))
            assert row is not None  # COUNT(*) always yields a row
            return int(row[0])

        return self._run(_do, written=Written((schema, table)))

    def fetch_arrow(self, schema: str, table: str) -> tuple[Any, StoreCanary]:
        """Full current contents of a landed/materialized table, as Arrow, plus the store canary
        it is current as of -- the read half of this module's contract. A worker copies the table
        into its own connection before a query that references it, and re-copies only once
        ``holds()`` says some process wrote that table since."""
        return self._run(
            lambda con: zoned_times_as_text(con, _store_table(schema, table)),
            read_only=True,
            canary=True,
        )

    def canary(self) -> StoreCanary:
        """The store's count of its writes (:func:`store_canary`), read with no lock."""
        return store_canary(self._db_path)

    def holds(self, schema: str, table: str, canary: StoreCanary) -> bool:
        """Whether the copy of ``schema.table`` taken at ``canary`` is still what the store holds
        (REQ-1901). No lock: the record is replaced whole."""
        return store_changes(self._db_path).holds(schema, table, canary)


#: The Arrow field metadata naming a column :func:`zoned_times_as_text` sent as its text: its
#: DuckDB type, which the copy casts it back to.
ZONED_TIME_TYPE = b"provisa.duckdb_type"


def zoned_times_as_text(con: Any, relation: exp.Table) -> Any:
    """``SELECT *`` of ``relation`` as Arrow, a time with its offset (TIMETZ, or a list of them)
    sent as its text and its field marked with its type (:data:`ZONED_TIME_TYPE`): Arrow has no
    time with a zone, and DuckDB hands one over as a time64, its wall clock without its offset
    (REQ-2173, REQ-2176). A JSON column (or a list of them) is marked too: DuckDB hands it over as
    plain text, and a copy that took it so would answer its JSON as a string (REQ-1965)."""
    import pyarrow as pa

    described = {
        name: kind
        for name, kind, *_ in con.execute(_duck(exp.Describe(this=relation.copy()))).fetchall()
    }
    zoned = {
        n: k for n, k in described.items() if k in ("TIME WITH TIME ZONE", "TIME WITH TIME ZONE[]")
    }
    marked = zoned | {n: k for n, k in described.items() if k in ("JSON", "JSON[]")}
    if not marked:
        return con.sql(_duck(exp.select(exp.Star()).from_(relation.copy()))).to_arrow_table()
    as_text = [
        exp.alias_(
            exp.cast(
                exp.column(n, quoted=True),
                exp.DataType.build(
                    "VARCHAR[]" if k.endswith("[]") else "VARCHAR", dialect="duckdb"
                ),
            ),
            n,
            quoted=True,
        )
        for n, k in zoned.items()
    ]
    # SELECT * REPLACE (...) is SQLGlot's star with replacements.
    query = exp.select(exp.Star(replace=as_text) if as_text else exp.Star()).from_(relation.copy())
    table = con.sql(_duck(query)).to_arrow_table()
    fields = [
        f.with_metadata({ZONED_TIME_TYPE: marked[f.name].encode()}) if f.name in marked else f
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
        self,
        fn: Any,
        *,
        read_only: bool = False,
        canary: bool = False,
        written: Written | None = None,
    ) -> Any:
        del read_only, written  # nothing to lock or count on a server store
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

    def holds(self, schema: str, table: str, canary: StoreCanary) -> bool:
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
            from provisa.federation.duckdb_quoting import attach, attach_option

            target.execute(
                attach(
                    src_path,
                    "copy_source",
                    attach_option("TYPE", "duckdb"),
                    attach_option("READ_ONLY"),
                )
            )
            try:
                target.execute(
                    _duck(exp.Create(this=_store_schema(dst_schema), kind="SCHEMA", exists=True))
                )
                for name in names:
                    # Only the tables ``renamed`` names take another name; the rest keep theirs.
                    copy: str = renamed[name] if renamed and name in renamed else name
                    source = exp.table_(
                        exp.to_identifier(name, quoted=True),
                        db=exp.to_identifier(src_schema, quoted=True),
                        catalog=exp.to_identifier("copy_source"),
                    )
                    created = exp.Create(
                        this=_store_table(dst_schema, copy),
                        kind="TABLE",
                        replace=True,
                        expression=exp.select(exp.Star()).from_(source),
                    )
                    target.execute(_duck(created))
            finally:
                target.execute("DETACH copy_source")

        _with_store(dst_path, _into)
        return names

    # The source's lock is taken first and held across the target's: a writer of the template
    # cannot land between the list of its tables and their copy.
    return _with_store(src_path, _copy, read_only=True)
