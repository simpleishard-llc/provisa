# Copyright (c) 2026 Kenneth Stott
# Canary: 4e7b2a19-6d3c-4f81-9b25-8a1e5c9d2f47
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""DuckDB federation runtime — ties the connectors, materialize store, and execution together.

One in-process DuckDB connection acts as the single-node federation engine. Each registered source
is exposed at its PHYSICAL ``schema.table`` name (what rewrite_semantic_to_physical emits) so
the query executes unchanged:

- ATTACH sources (postgres/sqlite/csv/parquet) are referenced in place via the (duckdb, source_type)
  connector's DDL, then wrapped in a physical-named view.
- NON-attachable sources (openapi/graphql_remote) are LANDED into the relational materialization
  store (via materialize_exec, through the SQLAlchemy write face), which DuckDB ATTACHes, then
  wrapped in a physical-named view.

Every statement arrives as the :class:`BoundStatement` written from its lowered DuckDB tree
(``NativeEngineBackend.runtime_reads_tree``, REQ-913). The runtime reads that tree to decide what it
prepares (a set-aside source attached again, an in-place Databricks view re-pointed, a store table
copied in); when the statement itself must change (a store read renamed to its local copy, a
source's type qualified with its catalog, a ClickHouse table read over HTTP, a DESCRIBE), a copy of
the tree is changed and written once (:meth:`BoundStatement.wrapped`). Otherwise the statement's own
render runs. Its text is never edited.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import contextlib
import threading
import time
import weakref
from collections.abc import Callable, Generator, Iterator, Mapping
from contextlib import AbstractContextManager, contextmanager
from typing import TYPE_CHECKING, Any, Protocol, TypeVar

import duckdb

from provisa.federation.duckdb_driver import Answered, RustDriver
from provisa.federation.duckdb_extensions import load_extension
import sqlglot.expressions as exp

from provisa.federation.duckdb_quoting import (
    attach,
    attach_option,
    configure_pool,
    create_schema,
    ident,
    literal_node,
    name_node,
    pool_settings,
    secret_ddl,
    table_node,
)
from provisa.federation.execution_auth import before_kept
from provisa.federation.file_locks import ReadersWriterGate, ReadHold
from provisa.executor.drivers.duckdb_arrow import (
    answered_batches,
    client_export,
    engine_rows,
)
from provisa.executor.result import ArrowResult, ArrowStreamResult, QueryResult, ResultStream
from provisa.federation import store_writer
from provisa.federation.engine import build_duckdb_engine
from provisa.core import engine_memory
from provisa.core import request_deadline
from provisa.core.read_refusal import ReadRefused
from provisa.core.session_time_zone import StatementZone, carrying_zone, told_as
from provisa.federation.land_guard import LandGuard
from provisa.federation.replica_address import is_replicas_schema
from provisa.federation.runtime_support import (
    EngineClosed,
    close_cursor,
    columns_from_describe,
    open_cursor,
    take_shielded,
)

from provisa.transpiler.transpile import written

# At module level, not in the statement path: imported there, the first statement of a process
# loaded these modules inside its request deadline (REQ-1882).
from provisa.federation.clickhouse_condition_cache import to_send
from provisa.federation.clickhouse_http_scan import (
    ClickHouseRelation,
    columns_query,
    read_url,
    reads_relation,
    rewrite,
)
from provisa.core.url_redaction import shown_address  # REQ-1575

if TYPE_CHECKING:
    from collections.abc import Sequence

    import pyarrow as pa

    from provisa.federation.codehost_connectors import ServedCode
    from provisa.transpiler.bind_style import BoundStatement

log = logging.getLogger(__name__)

#: How long a runtime's close waits for the calls in progress on its connection to return, and how
#: often it tries meanwhile (``DuckDBFederationRuntime._close_instance``).
_CLOSE_WAIT_S = 10.0
_CLOSE_RETRY_S = 0.01


def _tz_name(zone: StatementZone) -> str | None:
    """What DuckDB's ICU reads: a name of the tz database. It reads no offset, and reads ``UTC+5``
    as five hours EAST, where PostgreSQL's is west: the word the session said is never sent."""
    return zone.name


def _read_only_postgres() -> list[Any]:
    """``(TYPE postgres, READ_ONLY)``: the options of a read-only Postgres attach."""
    return [attach_option("TYPE", "postgres"), attach_option("READ_ONLY")]


def _set_zone(zone: str) -> str:
    """``SET SESSION TimeZone = 'zone'``: SQLGlot's Set node, written for DuckDB (REQ-913)."""
    import sqlglot.expressions as exp

    item = exp.SetItem(this=exp.column("TimeZone").eq(literal_node(zone)), kind="SESSION")
    return exp.Set(expressions=[item]).sql("duckdb", normalize_functions=False)


_T = TypeVar("_T")

# Rows per Arrow record batch when lazily streaming the engine result (REQ-1214). Larger than the
# DBAPI row-stream batch (1000) because Arrow batches carry columnar overhead per batch; still bounds
# peak memory to one batch rather than the whole result.
_ARROW_STREAM_BATCH_ROWS = 65_536


def build_vss_index_connection(
    dim: int, rows: list[tuple[str, str, str | None, str | None, list[float]]]
) -> duckdb.DuckDBPyConnection:
    """Embed catalog chunks into a fresh in-process DuckDB VSS (HNSW) index (REQ-1008, MCP catalog
    search — ``api.mcp.search.CatalogSearchIndex``). ``rows`` are pre-computed
    (level, schema, table, column, embedding) tuples; this owns the connect + extension load +
    index DDL so the MCP module has no direct DuckDB dependency. VSS is genuinely
    duckdb-specific (no cross-engine equivalent), hence its own connection rather than the shared
    federation runtime's."""
    from provisa.federation.duckdb_extensions import connect

    con = connect()
    load_extension(con, "vss")
    con.execute(
        f"CREATE TABLE chunks (level VARCHAR, schema VARCHAR, tbl VARCHAR, "
        f"col VARCHAR, embedding FLOAT[{int(dim)}])"
    )
    con.executemany("INSERT INTO chunks VALUES (?, ?, ?, ?, ?)", rows)
    # Cosine HNSW: query with array_cosine_distance; smaller = more similar.
    con.execute("CREATE INDEX chunk_hnsw ON chunks USING HNSW (embedding) WITH (metric = 'cosine')")
    return con


def _attach_url(url: Any) -> str:
    """A server store's URL as DuckDB's ATTACH takes it: a store is declared with its SQLAlchemy
    driver (``postgresql+psycopg://``, config/capabilities.yaml), which libpq does not read as a
    URI, so the driver is dropped and the rest is kept as written."""
    return url.set(drivername=url.get_backend_name()).render_as_string(hide_password=False)


def _attach_as(attach: str, base: str, alias: str) -> str:
    """The ATTACH ``attach``, written for the alias ``base``, made under ``alias``. One that does
    not name ``base`` as an identifier (a config-declared template's own spelling) is refused: it
    would be made under ``base`` again, beside the attach kept under that name."""
    if alias == base:
        return attach
    if ident(base) not in attach:
        raise ValueError("an ATTACH does not name its alias as an identifier", base, attach)
    return attach.replace(ident(base), ident(alias))


def _free_alias(gate: _CatalogGate, base: str) -> str:
    """``base``, or where an attach of that name is kept for the results still reading it
    (``_CatalogGate.retire``), the first of ``base~2``, ``base~3``, ... that none is kept under."""
    alias, n = base, 1
    while gate.is_retired(alias):
        n += 1
        alias = f"{base}~{n}"  # naming-ok: internal DuckDB attach alias of a replaced attach
    return alias


class _CatalogGate(ReadersWriterGate):
    """Readers-writer gate over the shared DuckDB connection's catalog.

    A local DuckDB file this connection holds is DETACHed while another writer takes it (REQ-1997,
    ``file_locks``) and re-attached after. A query that binds or scans during that window does not
    fail -- it comes back with ZERO ROWS, its relations pointing at an alias that is gone. Queries
    therefore hold the gate for read; the pause holds it for write.

    Reader-priority, deliberately: a waiting writer must NOT block new readers. Execution paths that
    stream (run_sync, run_arrow_stream) keep their read hold until the cursor drains, and the thread
    that opened such a stream may itself be the next one to pause a file -- writer preference would
    let that thread block on its own outstanding read.

    It also engages each read hold (``hold_reads``) while any query holds the gate for read, from
    the first reader in to the last reader out: a folder of files the connection's views list,
    which another party removes files from only while no hold is engaged (the landed traces,
    ``native_traces.ReadLease``). A query opens the files it listed at any moment of its run, so
    the hold spans the whole of it, a stream's drain included.

    An attach whose source's connection changed is replaced between statements
    (:meth:`between_statements`): once every statement being prepared, bound or run to its end is
    done, and before the next begins. DuckDB resolves an attached database by name several times
    as it binds and starts one statement, and one that meets two databases of the name fails
    ("already used by a different database in this transaction"). A result already open
    (:meth:`opened`) is not waited for: the request replacing the attach may itself hold it.

    Nor does it have all it reads: DuckDB's sqlite scan looks its database up by name when the scan
    starts, and a scan of a UNION ALL's second branch, or of a subquery, may start after the result
    is open. An attach replaced while results are open is therefore kept, under its own alias, until
    the last of them ends (:meth:`retire`), and the attach that replaces it takes another alias."""

    def __init__(self) -> None:
        super().__init__()
        # Of the readers, the holds of those whose result is open and being drained.
        self._open: set[ReadHold] = set()
        # An attach replaced while results were open, by alias: the holds of those still open.
        self._retired: dict[str, set[ReadHold]] = {}
        self._holds: dict[str, _ReadHold] = {}

    def hold_reads(self, key: str, hold: _ReadHold) -> None:
        """Engage ``hold`` while any query reads, under ``key``; a key held already is kept."""
        shield = request_deadline.shielded()
        with shield.lock:  # REQ-1905: a hold engaged is a hold this gate disengages
            shield.settle()
            with self._cond:
                if key in self._holds:
                    return
                if self._readers:
                    hold.engage()
                self._holds[key] = hold

    def acquire_read(self) -> None:
        with self._cond:
            while self._writing:
                request_deadline.wait_turn(self._cond)
            if self._readers == 0:
                engaged: list[_ReadHold] = []
                try:
                    for hold in self._holds.values():
                        hold.engage()
                        engaged.append(hold)
                except BaseException:
                    for hold in reversed(engaged):
                        hold.disengage()
                    raise
            self._readers += 1

    def release_read(self) -> None:
        with self._cond:
            self._readers -= 1
            if self._readers == 0:
                try:
                    for hold in self._holds.values():
                        hold.disengage()
                finally:
                    self._cond.notify_all()

    def opened(self, hold: ReadHold) -> None:
        """``hold``'s statement has its result open, which keeps the read until it ends
        (:meth:`release_opened`)."""
        with self._cond:
            hold.kept = True
            self._open.add(hold)
            self._cond.notify_all()

    def release_opened(self, hold: ReadHold, detach: Callable[[str], None]) -> None:
        """Give back the read of ``hold``'s result, which has ended, after ``detach`` has let go of
        each attach retired while it was open that no result still open read. Its alias is
        retired (:meth:`is_retired`) until its detach is done, and no writer comes in before."""
        with self._cond:
            self._open.discard(hold)
            done = []
            # Only those ``hold`` was among: one whose last result has ended already is being
            # detached by that result's end. A list: the lock is re-entrant, and a result dropped
            # on this thread may end inside the loop.
            for alias, still_open in list(self._retired.items()):
                if hold in still_open:
                    still_open.discard(hold)
                    if not still_open:
                        done.append(alias)
        try:
            for alias in done:
                detach(alias)
        finally:
            with self._cond:
                try:
                    for alias in done:
                        del self._retired[alias]
                finally:
                    self.release_read()

    def retire(self, alias: str) -> bool:
        """Keep the attach ``alias``, replaced between statements (:meth:`between_statements`), for
        the results open now; False where none is, and it is to be detached at once."""
        with self._cond:
            if not self._open:
                return False
            self._retired[alias] = set(self._open)
            return True

    def is_retired(self, alias: str) -> bool:
        """``alias`` names an attach kept for the results open at its replacement."""
        with self._cond:
            return alias in self._retired

    def _begin_between(self) -> None:
        with self._cond:
            while self._writing or self._readers > len(self._open):
                request_deadline.wait_turn(self._cond)
            self._writing = True

    def between_statements(self) -> AbstractContextManager[None]:
        """No statement is being prepared, bound or run, and none begins, while this is held."""
        return request_deadline.holding(self._begin_between, self._end_write)


class _ReadHold(Protocol):
    """A hold the catalog gate engages while any query reads (``_CatalogGate.hold_reads``)."""

    def engage(self) -> None: ...

    def disengage(self) -> None: ...


# REQ-1901: the catalog a read of the materialization store names (``mat_store.<schema>.<table>``).
_MAT_STORE = "mat_store"


def _store_reads(tree: exp.Expr) -> list[exp.Table]:
    """Each ``mat_store.<schema>.<table>`` read in ``tree``, as its table node."""
    return [t for t in tree.find_all(exp.Table) if t.catalog.lower() == _MAT_STORE and t.db]


def _catalogs_read(tree: exp.Expr) -> set[str]:
    """The catalogs (lower case) the tables ``tree`` reads are named in."""
    return {t.catalog.lower() for t in tree.find_all(exp.Table) if t.catalog}


def _tables_read(tree: exp.Expr) -> set[tuple[str, str, str]]:
    """The (catalog, schema, table) names (lower case) of the tables ``tree`` reads."""
    return {(t.catalog.lower(), t.db.lower(), t.name.lower()) for t in tree.find_all(exp.Table)}


def _schema_types(tree: exp.Expr) -> list[exp.DataType]:
    """Each type ``tree`` casts to that names a schema and no catalog (``schema.type``): a type
    of an attached source's (an enum, REQ-2171)."""
    return [
        t
        for t in tree.find_all(exp.DataType)
        if t.this == exp.DataType.Type.USERDEFINED
        and isinstance(t.parent, exp.Cast)
        and len(_type_parts(t)) == 2
    ]


def _type_parts(data_type: exp.DataType) -> tuple[str, ...]:
    """The parts of a user-defined type's name: SQLGlot holds it as a dotted node of identifiers
    (read as PostgreSQL) or as the name itself (read as DuckDB)."""
    kind = data_type.args.get("kind")
    if isinstance(kind, exp.Dot):
        # Not Dot.parts, which reads the first of them as a column and drops it.
        return tuple(p.name for p in kind.flatten())
    if isinstance(kind, exp.Identifier):
        return (kind.name,)
    if isinstance(kind, str):
        return tuple(kind.split("."))
    raise TypeError(f"a user-defined type named by {type(kind).__name__}")


def _qualified_type(catalog: str, schema: str, name: str) -> exp.Dot:
    """The name of type ``schema.name`` qualified with the catalog DuckDB holds it in."""
    return exp.Dot.build([exp.to_identifier(p, quoted=True) for p in (catalog, schema, name)])


_LOCAL_STORE_SCHEMA = "_mat_store_local"


def _duck_sql(node: exp.Expr) -> str:
    """``node`` written for DuckDB, where this engine executes it (REQ-913)."""
    return node.sql("duckdb", normalize_functions=False)


def _local_store_name(schema: str, table: str) -> str:
    """The local table a `mat_store.<schema>.<table>` read is served from on this connection."""
    return ident(_LOCAL_STORE_SCHEMA, f"{schema}__{table}")


class ReservedCatalog(ValueError):
    """A source handed over under the catalog name the control plane is attached as
    (``provisa_admin``): its tables would stand in an in-memory catalog of that name, which the
    control plane's attach then finds taken and a drop of the source detaches. Refused by name."""

    def __init__(self, source_id: Any, catalog: str) -> None:
        super().__init__(
            f"source {source_id!r} is named under catalog {catalog!r}, which is reserved for the "
            "control plane"
        )


class WriteConflict(RuntimeError):
    """REQ-2006: a statement collided with another transaction's write to the same rows, and DuckDB
    refused it. Refused by name, never retried here: the caller decides whether to write again."""

    code = "engine.write_conflict"

    def __init__(self, detail: str) -> None:
        super().__init__(
            f"Another change to the same data was written at the same time; retry. ({detail})"
        )
        self.params = {"detail": detail}


class SourceUnreachable(ReadRefused):
    """A read of a source whose server does not answer (#256): its attach was set aside so
    nothing else fails with it, and attaching it again for this read failed too. Refused by the
    source's name; the server's own error, which carries its connection string, stays in the
    log."""

    code = "query.source_unreachable"

    def __init__(self, source_id: str) -> None:
        self.params = {"source": source_id}
        super().__init__(
            f"source {source_id!r} cannot be reached; its reads are refused until its server "
            f"answers."
        )


@contextmanager
def named_write_conflict() -> Iterator[None]:
    """DuckDB's write-write conflict, as :class:`WriteConflict`; every other error unchanged."""
    try:
        yield
    except duckdb.TransactionException as exc:
        # REQ-2087: its words, without the key it quotes.
        first = str(exc).splitlines()[0].partition(': "')[0]
        if "conflict" not in first.lower():
            raise
        raise WriteConflict(first) from exc


def _typed_back(schema: Any) -> exp.Star:
    """The select list copying a store table from its Arrow: ``*``, each column the broker sent
    as its text for want of an Arrow type -- a zoned time, a JSON column
    (materialize_broker.zoned_times_as_text) -- cast back to its own type (SQLGlot's star with
    replacements)."""
    from provisa.federation.materialize_broker import ZONED_TIME_TYPE

    back = [
        exp.alias_(
            exp.cast(
                exp.column(f.name, quoted=True),
                exp.DataType.build(f.metadata[ZONED_TIME_TYPE].decode(), dialect="duckdb"),
            ),
            f.name,
            quoted=True,
        )
        for f in schema
        if f.metadata and ZONED_TIME_TYPE in f.metadata
    ]
    return exp.Star(replace=back) if back else exp.Star()


def _local_store_table(schema: str, table: str) -> exp.Table:
    """:func:`_local_store_name` as a table node."""
    # naming-ok: the connection-local copy of a store table, as _local_store_name names it
    return exp.table_(f"{schema}__{table}", db=_LOCAL_STORE_SCHEMA, quoted=True)


class _OpenStream:
    """A statement's result still being read (run_sync, run_arrow_stream): its private cursor, the
    Arrow reader over it, and the catalog read hold it keeps until it ends. DuckDB's reader keeps
    the database instance alive after its cursor and the connection are closed -- and with it every
    pool the instance's postgres attaches hold, the control plane's among them -- so the runtime
    ends each stream still open when it closes (REQ-1316). It ends once, whichever comes first:
    its consumer's close, its last batch, or the runtime's close."""

    def __init__(
        self, runtime: DuckDBFederationRuntime, cur: Any, reader: Any, hold: ReadHold
    ) -> None:
        self._runtime = runtime
        self._cur = cur
        self._reader = reader
        self.hold = hold  # the catalog read it gives back as it ends
        # Held while a batch is read and while the stream ends: the reader is never closed under a
        # read in progress (the runtime's close interrupts that read first).
        self._lock = threading.Lock()
        # Taken only for the cursor's close and its interrupt, so the runtime's close can interrupt
        # a read that holds ``_lock`` without ever reaching a cursor already closed.
        self._cursor_lock = threading.Lock()
        self._cursor_open = True
        self._ended = False
        self._shut = False  # ended by the runtime's close, not by its consumer
        # Kept until the stream ends: tells it that its batches were dropped (ends_with).
        self._dropped: weakref.ref[Any] | None = None

    def ends_with(self, batches: Generator[Any]) -> Generator[Any]:
        """``batches`` (of this stream), which ends it when dropped: one never pulled from runs no
        ``finally`` of its own, and a request ended as it was handed its result drops it so."""
        self._dropped = weakref.ref(batches, lambda _: self.end())
        return batches

    def batches(self) -> Generator[Any]:
        """The reader's batches; once the runtime has closed, refused by name."""
        batches = iter(self._reader)
        while True:
            with self._lock:
                if self._shut:
                    raise EngineClosed(self._runtime.engine_name, "its open results end with it")
                if self._ended:
                    return
                try:
                    batch = next(batches)
                except StopIteration:
                    return
                except BaseException as exc:
                    if self._shut:
                        raise EngineClosed(
                            self._runtime.engine_name, "its open results end with it"
                        ) from exc
                    raise
            yield batch

    def end(self) -> None:
        """Close the reader and the cursor and give the catalog read hold back (once), in a section
        the request's deadline does not interrupt (REQ-1905)."""
        shield = request_deadline.shielded()
        with shield.lock:
            shield.settle()
            with self._lock:
                if self._ended:
                    return
                self._ended = True
                self._dropped = None
                self._reader.close()
                with self._cursor_lock:
                    self._cursor_open = False
                    self._runtime._close_cursor(self._cur)
            self._runtime._stream_ended(self)

    def end_at_close(self) -> None:
        """The runtime is closing: a batch being read is interrupted, then the stream ends."""
        self._shut = True
        with self._cursor_lock:
            if self._cursor_open:
                # A read in progress holds ``_lock``; the interrupt makes it return, so end() can
                # take it next.
                self._cur.interrupt()
        self.end()


#: What DuckDB raises when it will answer nothing more on the instance.
INSTANCE_ENDED = (duckdb.FatalException, duckdb.InternalException)


def _read_by_pg_scanner(source_type: str) -> bool:
    """Whether a source of ``source_type`` is attached through the postgres extension: PostgreSQL,
    and the PostgreSQL-wire forks read as it is (REQ-2488)."""
    from provisa.federation.connector_duckdb import PG_FORK_TYPES

    return source_type == "postgresql" or source_type in PG_FORK_TYPES


class DuckDBFederationRuntime:  # REQ-825, REQ-840, REQ-844
    #: REQ-2404: the Rust driver of the kept reads (:meth:`drive_kept_reads`), None where it did not
    #: load or no read was kept yet; and whether it was asked for.
    _driver: RustDriver | None = None
    _driver_asked = False

    def __init__(
        self, *, materialize_dsn: str | None = None, store_engine: Any | None = None
    ) -> None:
        # REQ-294: an extension is only ever loaded, from PROVISA_DUCKDB_EXT_DIR where an install names
        # it, and network autoinstall is off everywhere: a missing extension fails loud by name. The
        # staged named repositories' trust anchors come with it (DuckDB 2.0 reads them at startup).
        from provisa.federation.duckdb_extensions import extension_config

        _cfg: dict[str, str | bool | int | float | list[str]] = dict(extension_config())
        # REQ-2006: an org's engine may be capped (a demo sandbox's, sandbox.memory_limit), and the
        # deployment may cap every engine (engine.duckdb_memory_limit); unset is DuckDB's own.
        # DuckDB spills to disk past it and refuses, by name, what cannot spill.
        from provisa.core import engine_memory

        _cfg.update(engine_memory.config(getattr(store_engine, "memory_limit", None)))
        # Spilled data stays in the org's folder (engine.temp_org). A runtime built for no org --
        # one introspecting a source's catalog, which reads metadata and spills nothing -- has no
        # folder to name, and keeps DuckDB's own.
        _temp_org = getattr(store_engine, "temp_org", None)
        if _temp_org is not None:
            from provisa.core import org_files

            _cfg["temp_directory"] = str(org_files.org_tmp(_temp_org))
        self._con = engine_memory.connect(extra=_cfg)
        # REQ-2050: the engine's zone is UTC, so an instant (TIMESTAMPTZ) reads as UTC and a
        # literal with no zone compared to one is UTC -- never the host's zone. Set once open:
        # TimeZone is icu's option, which a config cannot name with autoload off (REQ-294).
        self._con.execute("SET GLOBAL TimeZone = 'UTC'")
        # REQ-2194: every read of this engine is exported to Arrow losslessly (duckdb_arrow says
        # what the default drops). Set once here, for the instance: a new cursor has it, so a read
        # sends no SET of its own (REQ-2404).
        self._con.execute("SET GLOBAL arrow_lossless_conversion = true")
        engine_memory.log_limit(self._con, "federation engine")
        from provisa.fakes.duckdb_functions import register as register_fake_functions

        register_fake_functions(self._con)  # REQ-1494: provisa_digest, provisa_fake_method
        from provisa.federation.duckdb_pg_functions import register as register_pg_functions

        register_pg_functions(self._con)  # REQ-2167: what DuckDB has no equivalent of
        self._engine = build_duckdb_engine()
        # REQ-1922: the FederationEngine whose store this runtime lands in — the backend's own, so
        # the store an org lane pins on it (``pin_materialize_store``) is the one attached. A
        # runtime built on its own (a test, introspection) lands where its own engine resolves.
        self._store_engine = store_engine if store_engine is not None else self._engine
        # An explicit materialize-store DSN override (tests). When None it is resolved lazily via the
        # engine's invariant (configured store → declared default → error) only when a materialize
        # operation actually needs it — the runtime is also built for introspection, which does not.
        self._materialize_dsn = materialize_dsn
        self._sqlite_loaded = False
        self._pg_ext_loaded = False  # postgres DuckDB extension LOAD (source ATTACH)
        self._httpfs_loaded = False  # httpfs LOAD for S3-compatible (e.g. R2) sources
        self._store_attached = False  # materialization-store ATTACH (distinct from source attaches)
        self._attached_store_dsn: str | None = None  # the store that attach was for
        # REQ-1922: the other regions' replicas stores this connection has attached, by alias.
        self._region_stores: set[str] = set()
        # Two requests' first reads of a region's store reach it at once (each on its own thread):
        # it is attached once, under this lock -- a second ATTACH of the name is refused by DuckDB.
        self._region_store_lock = threading.Lock()
        # REQ-1901: set instead of a `mat_store` ATTACH when the store is embedded DuckDB — see
        # ensure_materialize_attached. A statement's `mat_store.<schema>.<table>` reads (a replica,
        # a materialized view) are served by the query-time refresh in run/run_sync/run_arrow/
        # run_arrow_stream, which copies a fresh snapshot from the broker before the query runs.
        self._store_broker: Any = None
        # Guards the register()+CREATE TABLE pair in _stored_reads: run()/run_arrow()
        # dispatch to a thread pool, so two concurrent queries touching the same store table
        # would otherwise race registering under the same temp name.
        self._store_relation_lock = threading.Lock()
        # local copy target -> the store canary it was copied at (see _copy_store_table).
        self._store_copy_canary: dict[str, Any] = {}
        self._phys_catalogs: set[str] = set()  # in-memory catalogs holding the physical views
        # The source each attach of this connection was made for -- raw remote databases and the
        # in-memory catalogs its views stand in -- so a deleted source's attaches go with it.
        self._attach_source: dict[str, str] = {}
        # REQ-899: ClickHouse tables read live over ClickHouse's HTTP interface — physical-name key
        # (lowercased catalog, schema, table) -> relation. No view stands at that name: every
        # statement naming one is rewritten to a read_parquet() of it (clickhouse_http_scan).
        self._ch_relations: dict[tuple[str, str, str], Any] = {}
        # attach_source (request/prepare threads) writes it while statements on other threads read
        # it; readers take a snapshot under the lock.
        self._ch_lock = threading.Lock()
        # REQ-1867: Databricks tables read in place — physical name, lowercased (catalog, schema,
        # table) -> (source, iceberg_scan's named arguments). Their view is re-pointed before every
        # statement that reads one (_refresh_databricks_relations), never left on an old snapshot
        # or expired credentials.
        self._dbx_relations: dict[tuple[str, str, str], tuple[Any, dict[str, Any]]] = {}
        # #266: each attached view's columns named apart from their source fields, by its physical
        # name, as the attach walk gave them (native_backend._mongo_column_fields).
        self._column_fields: dict[str, list[tuple[str, str]]] = {}
        # (catalog, schema, table) of an attached remote table's view -> its raw attach alias and
        # its address there, for a read that goes to the remote itself (exact_numeric, REQ-2167).
        self._remote_tables: dict[tuple[str, str, str], tuple[str, str, str]] = {}
        self._dbx_lock = threading.Lock()
        self._raw_attached: set[str] = set()  # source ids whose remote DB is already ATTACHed
        # The alias each raw attach was made under, by the alias its connector names: another
        # where an attach of that name, replaced, is kept for the results still reading it
        # (_CatalogGate.retire).
        self._attached_as: dict[str, str] = {}
        # REQ-1529: the ATTACH each raw alias was made with, so an environment reaching the same
        # source id through a different connection gets an attach of its own.
        self._raw_attach_ddl: dict[str, str] = {}
        # Raw attaches set aside because their server stopped answering (_set_aside_unreachable):
        # alias -> its ATTACH, run again by the next statement that reads it (set_aside_read).
        self._unreachable: dict[str, str] = {}
        # One ATTACH of an alias at a time: the attach walk and the statements that read a source
        # set aside (_bring_back) each make it once.
        self._raw_attach_lock = threading.Lock()
        # REQ-2267: what each attach of a dev-mode code source's sidecar was made of, by alias.
        self._served_code: dict[str, ServedCode] = {}
        # Those of them left standing by a release (release_source), until attached again.
        self._released: set[str] = set()
        self._ext_loaded: set[str] = (
            set()
        )  # community/extension connectors LOADed on this connection
        # A region's own stores, attached read-only for the ops views over them, by alias.
        self._region_stores_attached: set[str] = set()
        # A held file's pause is invisible to concurrent queries only if they are excluded from it
        # -- see _CatalogGate. Held for read by every execution path, for write by the pause.
        self._catalog_gate = _CatalogGate()
        # REQ-1997: local DuckDB files held by this connection, by attach alias: (path, token).
        self._file_holders: dict[str, tuple[str, int]] = {}
        # REQ-1998: a digest of the MotherDuck token this connection is signed in with, if any.
        self._motherduck_account: str | None = None
        # One store connection, so one write on it at a time (two lands interleaving on it was a
        # confirmed regression). A lock serializes it, and each write runs on the thread that asked
        # for it — a read-triggered land stays on its request's thread (REQ-1882), where a
        # one-worker pool took it off.
        self._land_guard = LandGuard("DuckDB store")
        # REQ-1316: every result still being read (``_OpenStream``), ended by close; once closed,
        # no stream is opened.
        self._streams: set[_OpenStream] = set()
        self._streams_lock = threading.Lock()
        # REQ-1316: the cursor of every statement running or being read (``_open_cursor``), which
        # close interrupts: DuckDB does not close a connection while a cursor of it is in a call.
        # Weak: a cursor whose request was ended as it was handed over, or as it was about to be
        # closed, is dropped with that request, which closes it (REQ-1905).
        self._cursors: weakref.WeakSet[Any] = weakref.WeakSet()
        # Re-entrant: a dropped result the collector ends on a thread inside it closes its cursor.
        self._cursors_lock = threading.RLock()
        self._closed = False
        self._driver_lock = threading.Lock()  # one drive_kept_reads at a time
        # REQ-2404: the names defines() found; what defined one is never taken off the instance.
        self._defined: set[str] = set()

    # -- source exposure -------------------------------------------------------

    @staticmethod
    def _catalog_of(source: Any) -> str:
        """The catalog the compiler names ``source``'s tables under. The attach walk hands each
        source over with the catalog of the org environment being served (REQ-1266, REQ-1529:
        each environment its own); an introspection attach hands none and is prod's, whose catalog
        is the source id with hyphens normalized (see core.catalog)."""
        from provisa.compiler.naming import attach_catalog
        from provisa.core.catalog import _to_catalog_name

        if "catalog" in vars(source):
            return attach_catalog(source)
        return _to_catalog_name(source.id)

    def _on_instance(self, sql: str, params: list | None = None) -> None:
        """Run ``sql`` on the database instance through a cursor of its own. DuckDB 2.0 refuses a
        second call on a connection busy with another ("connection is busy with another call; it
        refuses instead of waiting"), where 1.5 waited: the engine's shared connection is reached
        from many request threads at once, so nothing but its cursors runs on it. Every statement
        here acts on the instance (ATTACH, a view, a schema, a secret, SET GLOBAL), which a cursor
        reaches as the connection does. A statement the Rust driver keeps prepared from before it is
        prepared again."""
        cur = open_cursor(self._con)
        try:
            if params is None:
                cur.execute(sql)
            else:
                cur.execute(sql, params)
        finally:
            close_cursor(cur)
        if self._driver is not None:
            self._driver.forget_statements()

    def _load_extension(self, extension: str) -> None:
        """load_extension on a cursor of its own (:meth:`_on_instance`): a LOAD and its SET
        GLOBAL settings act on the instance."""
        cur = open_cursor(self._con)
        try:
            load_extension(cur, extension)
        finally:
            close_cursor(cur)

    def _phys_name(self, source: Any) -> str:
        """The catalog-qualified physical name the compiler emits: ``"catalog"."schema"."table"``."""
        catalog = self._catalog_of(source)
        if catalog == self._CONTROL_PLANE:
            raise ReservedCatalog(source.id, catalog)
        if catalog not in self._phys_catalogs:
            # A writable in-memory catalog so the 3-part physical name resolves (an ATTACHed remote
            # DB is read-only and cannot host the schema/view the compiler references).
            self._on_instance(attach(":memory:", catalog))
            self._phys_catalogs.add(catalog)
            self._attach_source[catalog] = source.id
        self._on_instance(create_schema(catalog, source.schema_name))
        return ident(catalog, source.schema_name, source.table_name)

    def _phys_table(self, source: Any) -> exp.Table:
        """:meth:`_phys_name` as a table node (the catalog and schema it makes already made)."""
        return table_node(self._catalog_of(source), source.schema_name, source.table_name)

    def attach_source(self, source: Any) -> None:
        """Expose an ATTACH source at its catalog-physical name via the engine's connector."""
        entry = self._engine.resolve(source)  # picks the (duckdb, source_type) connector
        details = entry.details
        phys = self._phys_name(source)
        if "clickhouse_http" in details:
            self._attach_clickhouse(source, details)
        elif "databricks_iceberg" in details:
            self._attach_databricks(source, details["databricks_iceberg"])
        elif "view_ddl" in details:  # csv / parquet scanner, or another view_ddl-based connector
            # REQ-1742 gap: this branch only ever installed httpfs (needed by csv/parquet's own
            # secret_ddl) — a scanner connector with its OWN DuckDB extension (e.g.
            # DuckDBGsheetsConnector's `extension = "gsheets"`) never got that extension
            # installed/loaded on THIS connection, so its view_ddl's table function (read_gsheet)
            # raised a Catalog Error ("... does not exist") on a fresh runtime that never probed
            # it — silently caught by introspect_columns' duckdb.Error handler, so the Register
            # Table form's column list was just empty with no visible error. Mirrors _attach_raw's
            # already-generic extension-loading below, for the view_ddl-based connectors too.
            connector = self._engine.connector_for_source(source)
            ext = getattr(connector, "extension", None)
            if ext and ext not in self._ext_loaded:
                self._load_extension(ext)
                self._ext_loaded.add(ext)
            secret_ddl = details.get("secret_ddl")
            if secret_ddl and not self._httpfs_loaded:
                self._load_extension("httpfs")
                self._httpfs_loaded = True
            self._reach_location(details)
            # The connector's view (a Create tree) exposed at the source's physical name.
            declared: exp.Create = details["view_ddl"]
            view = exp.Create(
                this=self._phys_table(source),
                kind="VIEW",
                replace=True,
                expression=declared.expression.copy(),
            )
            self._on_instance(_duck_sql(view))
        else:  # ATTACH postgres / sqlite / extension source once, then view the remote table
            raw_alias = self._attach_raw(source, details)
            remote_schema = details.get("remote_schema", source.schema_name)
            remote = table_node(raw_alias, remote_schema, source.table_name)
            # #266: a column named apart from the field it reads (a MongoDB column's path) is
            # exposed under its own name beside the source's.
            # An attach from no table model (the introspection seam's) carries none and keeps
            # those the walk gave, so it never re-creates the view without them.
            fields = getattr(source, "column_fields", None)
            if fields is None:
                fields = self._column_fields.get(phys, [])
            else:
                self._column_fields[phys] = fields
            renamed = [
                exp.alias_(exp.column(name_node(field)), name_node(name)) for field, name in fields
            ]
            view = exp.select(exp.Star(), *renamed).from_(remote)
            created = exp.Create(
                this=self._phys_table(source), kind="VIEW", replace=True, expression=view
            )
            self._on_instance(_duck_sql(created))
            view = (self._catalog_of(source), source.schema_name, source.table_name)
            self._remote_tables[view] = (raw_alias, remote_schema, source.table_name)

    def detach_source(self, source: Any) -> None:
        """Remove the live exposure of ``source``'s table from this engine: the view at its
        catalog-physical name (checked against the catalog, so nothing else is dropped) and any
        ClickHouse HTTP relation registered for it. Called when the table's reads move to its
        replica (REQ-1912): nothing on the engine may then read the source."""
        parts = [self._catalog_of(source), source.schema_name, source.table_name]
        with self._ch_lock:
            self._ch_relations.pop((parts[0].lower(), parts[1].lower(), parts[2].lower()), None)
        with self._dbx_lock:
            self._dbx_relations.pop(self._phys_key(source), None)
        self._remote_tables.pop(self._phys_parts(source), None)
        if parts[0] not in self._phys_catalogs:
            return  # nothing of this source was ever exposed on this connection

        def view_row() -> Any:
            # A cursor of its own (see _on_instance), read before it closes.
            cur = open_cursor(self._con)
            try:
                return engine_memory.first_row(
                    cur.execute(
                        "SELECT 1 FROM duckdb_views() WHERE database_name = ? "
                        "AND schema_name = ? AND view_name = ?",
                        parts,
                    )
                )
            finally:
                close_cursor(cur)

        is_view = self._listing(view_row)
        if is_view is not None:
            self._on_instance(f"DROP VIEW {ident(*parts)}")

    def drop_source(self, source_id: str) -> None:
        """Let go of everything this connection attached for the deleted source ``source_id``:
        its remote databases and the catalogs its views stand in. DuckDB reads every attached
        database for any catalog listing (``information_schema``, ``duckdb_columns()``), so an
        attach left behind to a server that has gone fails those listings for every other
        source. Under the catalogue gate: a statement in flight finishes first."""
        aliases = [a for a, sid in self._attach_source.items() if sid == source_id]
        with self._catalog_gate.write():
            for alias in aliases:
                self._detach(alias)

    def release_source(self, source_id: str, catalog: str) -> None:
        """REQ-1914: let go of what this connection attached for ``source_id`` under ``catalog``,
        whose connection has changed: the catalog its views stand in, and each remote database no
        other catalog's view reads (an environment on the same connection shares it, REQ-1529).
        Between statements (``_CatalogGate.between_statements``), not as a writer, which waits for
        every open result too: a statement waits for this, and its own request may hold a result
        open. A remote database results are open over is kept under its alias until the last of
        them ends (``_CatalogGate.retire``); the source's next attach takes an alias of its own.

        REQ-2267: the attach of a dev-mode code source's sidecar is made of its code and schemas
        alone (``ServedCode``). While those are what they were, a change of the source's row
        changes nothing attached: it stands, and is taken again at the source's next attach."""
        raw = {a for view, (a, _s, _t) in list(self._remote_tables.items()) if view[0] == catalog}
        if raw and all(a in self._served_code and self._served_code[a].stands() for a in raw):
            self._released |= raw
            return
        with self._catalog_gate.between_statements():
            if catalog in self._attach_source:
                self._detach(catalog)
            read = {alias for alias, _schema, _table in list(self._remote_tables.values())}
            for alias in [a for a, sid in list(self._attach_source.items()) if sid == source_id]:
                if alias in self._raw_attach_ddl and alias not in read:
                    self._detach(alias)

    def _detach(self, alias: str) -> None:
        """Detach one database attached for a source -- a remote one, or the catalog its views
        stand in -- and forget what was exposed there. A remote one that results open now read is
        detached as the last of them ends (``_CatalogGate.retire``): only views name the catalog,
        and they are bound as a statement is, but a scan looks its remote database up by name as
        it starts. Called with the catalog gate held (``between_statements`` or ``write``)."""
        retired = False
        if alias not in self._unreachable:  # else it is detached already (_set_aside_unreachable)
            retired = alias in self._raw_attach_ddl and self._catalog_gate.retire(alias)
            if not retired:
                self._on_instance(f"DETACH {ident(alias)}")
        for base in [b for b, named in self._attached_as.items() if named == alias]:
            del self._attached_as[base]
        self._unreachable.pop(alias, None)
        del self._attach_source[alias]
        self._raw_attached.discard(alias)
        self._raw_attach_ddl.pop(alias, None)
        self._served_code.pop(alias, None)
        self._released.discard(alias)
        if not retired:  # else its file is let go with it (_let_retired_go)
            self._let_file_go(alias)
        if alias not in self._phys_catalogs:
            return
        self._phys_catalogs.discard(alias)
        for view in [v for v in list(self._remote_tables) if v[0] == alias]:
            del self._remote_tables[view]
        with self._ch_lock:
            for key in [k for k in self._ch_relations if k[0] == alias.lower()]:
                del self._ch_relations[key]
        with self._dbx_lock:
            for key in [k for k in self._dbx_relations if k[0] == alias.lower()]:
                del self._dbx_relations[key]

    def _listing(self, run: Callable[[], _T]) -> _T:
        """``run`` -- a catalog listing on this connection -- with any raw attach whose server
        has stopped answering set aside first. DuckDB reads every attached database for any
        catalog listing, even one filtered to another database, so one unreachable server fails
        them all (#256). Read as a statement is, under the catalogue gate, so no attach is
        replaced under it. Not to be called holding the gate."""
        try:
            with self._catalog_gate.read():
                return run()
        except duckdb.IOException:
            if not self._set_aside_unreachable():
                raise
        with self._catalog_gate.read():
            return run()

    def _set_aside_unreachable(self) -> list[str]:
        """DETACH each raw attach whose server does not answer, keeping its ATTACH to run again
        (``_bring_back``); the aliases set aside. A missing schema binds in the one database
        named, so the probe reaches no other: a live one answers that the schema does not
        exist, an unreachable one fails to connect."""
        gone: list[str] = []
        with self._catalog_gate.write():
            for alias in sorted(self._raw_attached):
                try:
                    probe = exp.select(exp.Literal.number(1)).from_(
                        table_node(alias, "__provisa_probe__", "x")
                    )
                    self._on_instance(probe.limit(0).sql("duckdb", normalize_functions=False))
                except duckdb.IOException as exc:
                    self._on_instance(f"DETACH {ident(alias)}")
                    self._raw_attached.discard(alias)
                    self._unreachable[alias] = self._raw_attach_ddl[alias]
                    gone.append(alias)
                    log.warning(
                        "source %s is unreachable; its attach is set aside until a read of it: %s",
                        self._attach_source[alias],
                        exc,
                    )
                except duckdb.Error:
                    continue  # it answered
        return gone

    def set_aside_read(self, tree: exp.Expr) -> list[str]:
        """The alias of each attach set aside that ``tree`` reads: by the alias itself, or by a
        catalog whose views read it. An environment with an attach of its own of the same source
        (REQ-1529) does not read it."""
        if not self._unreachable:
            return []
        read = _catalogs_read(tree)
        viewed = {
            alias
            for view, (alias, _schema, _table) in list(self._remote_tables.items())
            if view[0].lower() in read
        }
        return [a for a in list(self._unreachable) if a in viewed or a.lower() in read]

    def _bring_back(self, tree: exp.Expr) -> None:
        """ATTACH again each attach set aside that ``tree`` reads (:meth:`set_aside_read`); one
        whose server still does not answer refuses the statement by its source's name."""
        aside = self.set_aside_read(tree)
        if not aside:
            return
        with self._raw_attach_lock:  # two statements reading one source attach it once
            for alias in aside:
                statement = self._unreachable.get(alias)
                if statement is None:
                    continue  # attached again meanwhile, or let go
                source_id = self._attach_source[alias]
                try:
                    self._on_instance(statement)
                except duckdb.IOException as exc:
                    log.warning("source %s is still unreachable: %s", source_id, exc)
                    raise SourceUnreachable(source_id) from exc
                self._raw_attached.add(alias)
                del self._unreachable[alias]

    def _attach_databricks(self, source: Any, scan_args: dict[str, Any]) -> None:
        """REQ-1867: register a Databricks table read in place, and point its view at the table's
        current snapshot now (so it can be described). The core iceberg and httpfs extensions are
        loaded once on this connection."""
        for ext in ("httpfs", "iceberg"):
            if ext not in self._ext_loaded:
                self._load_extension(ext)
                self._ext_loaded.add(ext)
        self._httpfs_loaded = True
        key = self._phys_key(source)
        with self._dbx_lock:
            self._dbx_relations[key] = (source, scan_args)
            self._point_databricks_view(source, scan_args)

    def _point_databricks_view(self, source: Any, scan_args: dict[str, Any]) -> None:
        """Resolve the table's current metadata pointer and vended storage credentials, issue the
        credentials as DuckDB secrets scoped to their storage prefix, and re-point the view, its
        ``iceberg_scan`` given ``scan_args`` as named arguments. Called with ``_dbx_lock`` held."""
        from provisa.federation.databricks_iceberg_resolver import (
            resolve_databricks_iceberg_table,
            s3_secret_options,
        )

        table = resolve_databricks_iceberg_table(source)
        for i, credential in enumerate(table.credentials):
            options = list(s3_secret_options(credential).items())
            self._on_instance(secret_ddl(f"_dbx_{source.id}_{i}", "s3", options))
        named = [
            exp.PropertyEQ(this=exp.to_identifier(name), expression=exp.convert(value))
            for name, value in scan_args.items()
        ]
        scan = exp.Anonymous(
            this="iceberg_scan", expressions=[literal_node(table.metadata_location), *named]
        )
        view = exp.Create(
            this=table_node(*self._phys_parts(source)),
            kind="VIEW",
            replace=True,
            expression=exp.select(exp.Star()).from_(scan),
        )
        self._on_instance(_duck_sql(view))

    def _phys_parts(self, source: Any) -> tuple[str, str, str]:
        """The (catalog, schema, table) a source's table is exposed at."""
        return self._catalog_of(source), source.schema_name, source.table_name

    def _phys_key(self, source: Any) -> tuple[str, str, str]:
        """:meth:`_phys_parts` in lower case, as a statement's table nodes are matched to it."""
        catalog, schema, table = self._phys_parts(source)
        return catalog.lower(), schema.lower(), table.lower()

    def _refresh_databricks_relations(self, tree: exp.Expr) -> None:
        """REQ-1867: before a statement runs, re-point the view of every in-place Databricks table
        ``tree`` reads at the table's current snapshot, with fresh credentials."""
        with self._dbx_lock:
            if not self._dbx_relations:
                return
            read = _tables_read(tree)
            for key, (source, scan_args) in self._dbx_relations.items():
                if key in read:
                    self._point_databricks_view(source, scan_args)

    def remote_table(self, view: tuple[str, str, str]) -> tuple[str, str, str] | None:
        """The raw attach alias and remote address of the attached table ``view`` stands for, or
        None when ``view`` is no attached remote table."""
        return self._remote_tables.get(view)

    def _prepared(
        self, statement: BoundStatement, *, deadline_s: float | None, describe: bool = False
    ) -> tuple[str, list[object] | None, bool]:
        """What the driver runs for ``statement``: the one render, its values, and whether it
        reads ClickHouse over HTTP (REQ-913). The per-statement preparation every execution path
        runs is read from the statement's lowered tree: a source set aside as unreachable is
        attached again, in-place Databricks views re-pointed (REQ-1867), the store tables it reads
        copied in (REQ-1901). The statement runs as written unless it must change -- a store read
        renamed to its local copy, a source's type qualified with its catalog (REQ-2171), a
        ClickHouse table replaced by its HTTP read (REQ-899), or ``describe`` (DuckDB's
        ``DESCRIBE`` of it, REQ-589) -- and then a copy of its tree is changed and written once."""
        tree = statement.lowered
        if tree is None:
            raise TypeError(
                "the DuckDB runtime runs a statement written from its lowered tree; this one was "
                "composed by a driver and has none"
            )
        params = list(statement.values) if statement.values else None
        self._bring_back(tree)
        self._refresh_databricks_relations(tree)
        stored = self._stored_reads(tree)
        types = self._source_type_catalogs(tree)
        with self._ch_lock:
            relations = dict(self._ch_relations)
        live_http = reads_relation(tree, relations)
        if not (stored or types or live_http or describe):
            return statement.text, params, False

        def changed(copy: exp.Expr) -> exp.Expr:
            for table in _store_reads(copy):
                # Renamed in place: the read keeps its alias (``... AS d``) and every other part.
                local = _local_store_table(table.db, table.name)
                table.set("catalog", None)
                table.set("db", local.args["db"])
                table.set("this", local.this)
            for data_type in _schema_types(copy):
                catalog = types.get(_type_parts(data_type))
                if catalog is not None:
                    data_type.set("kind", _qualified_type(catalog, *_type_parts(data_type)))
            if live_http:
                rewrite(copy, params, relations, deadline_s=deadline_s, describe=describe)
            return exp.Describe(this=copy) if describe else copy

        return statement.wrapped(changed).text, params, live_http

    def _source_type_catalogs(self, tree: exp.Expr) -> dict[tuple[str, ...], str]:
        """The catalog DuckDB holds each ``schema.type`` ``tree`` casts to in, by its (schema,
        type) name: a type of an attached source's (an enum, REQ-2171). A statement names the
        source's schema, and DuckDB resolves a type only in the default catalog. A name two
        sources hold is left out, for DuckDB to refuse."""
        found: dict[tuple[str, ...], str] = {}
        for data_type in _schema_types(tree):
            parts = _type_parts(data_type)
            if parts in found:
                continue
            cur = self._con.cursor()
            try:
                catalogs = cur.execute(
                    "SELECT DISTINCT database_name FROM duckdb_types() "
                    "WHERE schema_name = ? AND type_name = ?",
                    list(parts),
                ).fetchall()
            finally:
                close_cursor(cur)
            if len(catalogs) == 1:
                found[parts] = catalogs[0][0]
        return found

    def _attach_clickhouse(self, source: Any, details: dict) -> None:
        """REQ-899: register a ClickHouse table for the query-time HTTP read. Loads httpfs, creates
        the source's http secret (credentials only there — never in a URL or a log line), and reads
        the table's (name, type) list from ClickHouse's system.columns over the same interface; a
        table ClickHouse does not have raises here, at attach. The same read says what turns the
        server's condition cache off (clickhouse_condition_cache); its every later read carries it."""
        if not self._httpfs_loaded:
            self._load_extension("httpfs")
            self._httpfs_loaded = True
        self._on_instance(details["secret_ddl"])
        base_url = details["clickhouse_http"]
        url = read_url(
            base_url,
            columns_query(source.schema_name, source.table_name),
            deadline_s=request_deadline.remaining(),
            settings=(),  # system.columns only, and what the server knows is not known yet
        )
        cur = self._open_cursor(live_http=True)
        try:
            with request_deadline.cancel_on_deadline(cur.interrupt):
                scan = exp.Anonymous(this="read_parquet", expressions=[literal_node(url)])
                listing = exp.select(
                    "name", "type", "cache_value", "cache_readonly", "version"
                ).from_(exp.Table(this=scan))
                rows = cur.execute(listing.sql("duckdb", normalize_functions=False)).fetchall()
        finally:
            self._close_cursor(cur)
        if not rows:
            raise ValueError(
                f"ClickHouse table {source.schema_name}.{source.table_name} (source "
                f"{source.id!r}) does not exist or has no columns"
            )
        key = self._phys_key(source)  # REQ-1529: under the catalog of the environment served
        _name, _type, held, readonly, version = rows[0]
        sent = to_send(held, readonly=bool(readonly), version=version)
        relation = ClickHouseRelation(
            base_url=base_url,
            database=source.schema_name,
            table=source.table_name,
            columns=tuple((str(n), str(t)) for n, t, *_ in rows),
            settings=tuple(sent.items()),
        )
        with self._ch_lock:
            self._ch_relations[key] = relation

    def defines(self, name: str) -> bool:
        """REQ-2404: whether the function ``name`` is DuckDB's own, an extension's it has loaded, or
        one Provisa registered with it: all DuckDB calls internal. A macro, which an attached
        database may hold, is not."""
        folded = name.lower()
        if folded in self._defined:
            return True
        cur = open_cursor(self._con)
        try:
            found = cur.execute(
                "SELECT 1 FROM duckdb_functions() WHERE internal AND lower(function_name) = ? LIMIT 1",
                [folded],
            ).fetchone()
        finally:
            close_cursor(cur)
        if found is not None:
            self._defined.add(folded)
        return found is not None

    def _open_cursor(self, *, live_http: bool, sql: str = "") -> Any:
        """A private cursor; for a statement reading ClickHouse over HTTP it downloads each result
        whole (``force_download``): ClickHouse answers per request with no range support, and
        DuckDB's default HEAD + ranged GETs made ClickHouse execute the query twice. It also turns
        httpfs retries off: a retry re-runs the whole ClickHouse query with a fresh
        max_execution_time, so three retries carried a 2s-budget read to 13s (integration test); a
        failed read raises instead. Both settings are session-scoped, so they stay on this cursor
        (verified: a sibling cursor still reads the defaults).

        The session's TimeZone is told to this cursor too (REQ-2171): session-scoped like the others,
        so it ends with the cursor, and a sibling cursor stays on the connection's UTC.
        ``sql`` is the statement the cursor is for: none for the runtime's own reads."""
        zone = told_as(sql, _tz_name, "DuckDB")
        cur = open_cursor(self._con)
        try:
            if live_http:
                cur.execute("SET force_download = true")
                cur.execute("SET http_retries = 0")
            if zone is not None:
                cur.execute(_set_zone(zone))
        except BaseException:
            close_cursor(cur)
            raise
        with self._cursors_lock:
            self._cursors.add(cur)
        return cur

    def _close_cursor(self, cur: Any) -> None:
        """Close a cursor :meth:`_open_cursor` gave out. Forgotten first, so the runtime's close
        never interrupts a cursor already closed."""
        with self._cursors_lock:
            self._cursors.discard(cur)
        close_cursor(cur)

    def _ensure_postgres_loaded(self) -> None:
        """The postgres extension on this connection, once, with the settings every postgres load
        has (``duckdb_extensions.load_extension``; #241)."""
        if not self._pg_ext_loaded:
            self._load_extension("postgres")
            self._pg_ext_loaded = True

    def _sign_in_motherduck(self, source: Any) -> None:
        """REQ-1998: sign this connection in to MotherDuck with the source's token, given as a
        bound value so it is in no statement's text. The instance is signed in to one account: a
        source signed in with another token is refused by name."""
        self._sign_in_motherduck_as(source.password, f"Source {source.id!r}")

    def _sign_in_motherduck_as(self, token: str, who: str) -> None:
        """Sign this connection in to MotherDuck with ``token`` (a bound value), once; ``who`` --
        a source, or the materialization store (REQ-1999) -- signing in with another account's
        token is refused by name."""
        import hashlib

        account = hashlib.sha256(token.encode()).hexdigest()
        if self._motherduck_account is None:
            self._on_instance("SET GLOBAL motherduck_token = ?", [token])
            self._motherduck_account = account
        elif self._motherduck_account != account:
            raise ValueError(
                f"{who}: this engine is signed in to another MotherDuck account; "
                "one DuckDB engine reads one MotherDuck account"
            )

    def _reach_location(self, details: dict) -> None:
        """Load the extensions a file source's location needs on this connection and create its
        secret (``connector_duckdb.file_location_details``, REQ-1997)."""
        for ext in details.get("extensions", ()):
            if ext == "httpfs":
                if not self._httpfs_loaded:
                    self._load_extension("httpfs")
                    self._httpfs_loaded = True
            elif ext not in self._ext_loaded:
                self._load_extension(ext)
                self._ext_loaded.add(ext)
        if details.get("secret_ddl"):
            self._on_instance(details["secret_ddl"])

    def _attach_raw(self, source: Any, details: dict) -> str:
        """ATTACH the source's remote database under its private alias (once), loading the DuckDB
        extension its connector rides on first, and return the alias. The connector declares WHERE
        it exposes tables (postgres keeps its own schema, sqlite lands everything under ``main``,
        mongo maps databases to schemas); the runtime never hardcodes a per-type layout."""
        if source.type.value == "sqlite" and not self._sqlite_loaded:
            self._load_extension("sqlite")
            self._sqlite_loaded = True
        elif _read_by_pg_scanner(source.type.value) and not self._pg_ext_loaded:
            self._ensure_postgres_loaded()
        else:
            # REQ-1673: a community-extension connector (mongo, mssql, firebird, …) needs its
            # extension loaded on THIS connection — the startup probe loaded it on another one.
            connector = self._engine.connector_for_source(source)
            ext = getattr(connector, "extension", None)
            if ext and ext not in self._ext_loaded:
                self._load_extension(ext)
                self._ext_loaded.add(ext)
        self._reach_location(details)  # REQ-1997: a file database in a remote location
        if details.get("signs_in") == "motherduck":
            self._sign_in_motherduck(source)  # REQ-1998: before its ATTACH
        base = details.get("raw_alias", source.id)
        attach = details["attach"]
        served: ServedCode | None = details.get("served_code")
        raw_alias = self._attached_as.get(base, base)
        if raw_alias in self._released:
            # REQ-2267: left standing by the source's release; it is replaced only when the code
            # or the schemas it was made of have changed since.
            if (
                self._raw_attach_ddl[raw_alias] != _attach_as(attach, base, raw_alias)
                or self._served_code[raw_alias] != served
            ):
                with self._catalog_gate.between_statements():
                    self._detach(raw_alias)
            self._released.discard(raw_alias)
        raw_alias = self._attached_as.get(base, base)
        # An attach set aside (_set_aside_unreachable) holds its alias as one that stands does: the
        # views of the environment it was made for name it.
        if raw_alias in self._raw_attach_ddl and self._raw_attach_ddl[raw_alias] != _attach_as(
            attach, base, raw_alias
        ):
            # REQ-1529, REQ-1942: one source id reached through another connection -- an
            # environment that binds the source to a database of its own (a dev lane repointed,
            # a synthetic lane bound to its store). It gets an attach of its own, named for the
            # catalog it is read under; an environment inheriting the connection shares the one
            # already attached, the ATTACH being the same.
            catalog_alias = f"{base}__{self._catalog_of(source)}"  # naming-ok: internal DuckDB catalog attach alias
            attach = attach.replace(ident(base), ident(catalog_alias))
            base = catalog_alias
            raw_alias = self._attached_as.get(base, base)
            if raw_alias in self._raw_attach_ddl and self._raw_attach_ddl[raw_alias] != _attach_as(
                attach, base, raw_alias
            ):
                # The environment's binding changed: its old connection is let go.
                with self._catalog_gate.between_statements():
                    self._detach(raw_alias)
        with self._raw_attach_lock:
            raw_alias = self._attached_as.get(base, base)
            if raw_alias in self._raw_attached:
                return raw_alias
            if base not in self._attached_as:  # else an attach set aside, made again by its name
                raw_alias = _free_alias(self._catalog_gate, base)
            attach = _attach_as(attach, base, raw_alias)
            self._on_instance(attach)
            pool = details.get("pool_max_connections")
            if pool is not None:  # REQ-1909: a postgres source's pool (DuckDBPostgresConnector)
                # The pool is the catalog's as attached: an environment's own attach is named for
                # its catalog above, and so is the pool its statement configures.
                self._on_instance(configure_pool(raw_alias, pool))
            self._attached_as[base] = raw_alias
            self._raw_attached.add(raw_alias)
            self._unreachable.pop(raw_alias, None)
            self._raw_attach_ddl[raw_alias] = attach
            self._attach_source[raw_alias] = source.id
            if served is not None:
                self._served_code[raw_alias] = served
            self._hold_file(source, raw_alias)
        return raw_alias

    def _hold_file(self, source: Any, raw_alias: str) -> None:
        """REQ-1997: a local DuckDB file this connection attaches (read-only) is let go while a
        write opens it read-write (``federation.file_locks``): detached under the catalogue gate,
        so a query in flight finishes first and none starts until it is attached again. A local
        SQLite file is let go too: DuckDB reads it through a SQLite of its own, which sees none of
        the locks a write takes in this process, takes the write's journal for one a crash left,
        and rolls the write back."""
        from provisa.federation import file_locks
        from provisa.federation.connector_duckdb import location_kind

        path = getattr(source, "path", None)
        attached = source.type.value in ("duckdb", "sqlite")
        if not attached or not path or location_kind(path) is not None:
            return
        from provisa.core.org_files import resolve_path

        path = resolve_path(path)  # the file a write opens, as the driver resolves it

        @contextmanager
        def paused() -> Iterator[None]:
            # REQ-1905: a detach whose attach again never came would empty every later read.
            with self._catalog_gate.write():
                if raw_alias not in self._raw_attached:
                    # Detached since the pause began: a replaced attach is let go once the
                    # results reading it end (_let_retired_go), which this write waited for.
                    yield
                    return
                with request_deadline.holding(
                    lambda: self._on_instance(f"DETACH {ident(raw_alias)}"),
                    lambda: self._on_instance(self._raw_attach_ddl[raw_alias]),
                ):
                    yield

        self._file_holders[raw_alias] = (path, file_locks.register(path, paused))

    def _let_file_go(self, raw_alias: str) -> None:
        from provisa.federation import file_locks

        held = self._file_holders.pop(raw_alias, None)
        if held is not None:
            file_locks.unregister(*held)

    # -- source introspection without a registered table (REQ-1673) -------------------------------

    def _attached_alias(self, source: Any) -> str | None:
        """The raw-attached alias for an ATTACH source; None for a scanner (view_ddl) source, which
        has no database to list schemas and tables from."""
        details = self._engine.resolve(source).details
        if "view_ddl" in details or "attach" not in details:
            return None
        return self._attach_raw(source, details)

    def introspect_schemas(self, source: Any) -> list[str]:
        """The schemas of the source's remote database, read from the attached catalog —
        what Register Table lists for a source with no table registered yet.

        Tries duckdb_schemas() first, not information_schema.schemata — profiled live (REQ-1730
        engine-swap investigation, same cost store_connection.py::_existing_columns had):
        information_schema's cross-catalog views scale with the TOTAL number of tables/schemas
        across every attached catalog, not just the one being filtered for, so this call got
        dramatically slower as more sources registered during a session, timing out a
        not-yet-registered source's schema/table picker once enough OTHER sources had landed.
        duckdb_schemas() doesn't have that cost — but it's blind to an extension-backed VIRTUAL
        source (verified live against DuckDB's mongo extension: duckdb_tables() returns nothing
        for an attached Mongo-style catalog, since that extension apparently only plumbs its
        virtual collections through the information_schema compatibility view, not DuckDB's own
        internal catalog table functions). An attached-but-genuinely-empty database is not a
        real-world case for Register Table (nothing to pick would mean nothing to register), so
        falling back to information_schema only when the fast path comes back empty gets the
        speed win for real catalogs (firebird, airport, the SQL warehouses) without going wrong
        for virtual ones (mongo, and presumably redis/elasticsearch/cassandra the same way).
        """
        self._require_discovery_ready(source)
        alias = self._attached_alias(source)
        if alias is None:
            return []
        return self._listing(lambda: self._schemas_of(alias))

    def _schemas_of(self, alias: str) -> list[str]:
        cur = open_cursor(self._con)
        try:
            fast = cur.execute(
                "SELECT schema_name FROM duckdb_schemas() WHERE database_name = ? "
                "AND schema_name NOT IN ('information_schema', 'pg_catalog') ORDER BY schema_name",
                [alias],
            ).fetchall()
            if fast:
                return [r[0] for r in fast]
            res = cur.execute(
                "SELECT schema_name FROM information_schema.schemata WHERE catalog_name = ? "
                "AND schema_name NOT IN ('information_schema', 'pg_catalog') ORDER BY schema_name",
                [alias],
            )
            return [r[0] for r in res.fetchall()]
        finally:
            close_cursor(cur)

    def _require_discovery_ready(self, source: Any) -> None:
        """REQ-1824: for a files/sharepoint/splunk source, `_attached_alias` below would otherwise
        block for up to SERVER_READY_SECONDS (a bundled JVM's full startup — for a large `files`
        directory, Calcite's eager schema scan can take much longer than that) inside what is meant
        to be a quick discovery call for the Register Table form. Fail fast with
        SourceStillStartingError instead of hanging the whole HTTP request; the caller
        (schema_query.py's available_schemas/available_tables) lets that propagate as a
        recognizable error the frontend polls on. A real query's own attach (attach_source, used at
        actual SELECT time) is UNCHANGED — it still waits the full SERVER_READY_SECONDS, since a
        query has no useful way to proceed without the attach either way."""
        from provisa.federation.pgwire_replica import (
            _source_type as _pgwire_source_type,
            ensure_endpoint_for_discovery,
        )

        from provisa.core.source_type_descriptor import types_with

        if _pgwire_source_type(source) not in types_with("pgwire_replica"):
            return
        ensure_endpoint_for_discovery(source)

    def introspect_tables(self, source: Any, schema_name: str) -> list[str]:
        """The tables of one schema of the source's remote database (see introspect_schemas), those
        a statement may read."""
        from provisa.federation.pgwire_replica import tables_inside

        self._require_discovery_ready(source)
        alias = self._attached_alias(source)
        if alias is None:
            return []
        return tables_inside(source, self._listing(lambda: self._tables_of(alias, schema_name)))

    def _tables_of(self, alias: str, schema_name: str) -> list[str]:
        cur = open_cursor(self._con)
        try:
            fast = cur.execute(
                "SELECT table_name FROM duckdb_tables() WHERE database_name = ? "
                "AND schema_name = ? ORDER BY table_name",
                [alias, schema_name],
            ).fetchall()
            if fast:
                return [r[0] for r in fast]
            res = cur.execute(
                "SELECT table_name FROM information_schema.tables WHERE table_catalog = ? "
                "AND table_schema = ? ORDER BY table_name",
                [alias, schema_name],
            )
            return [r[0] for r in res.fetchall()]
        finally:
            close_cursor(cur)

    def attach_control_plane(
        self,
        dsn: str,
        max_connections: int | None = None,
        idle_timeout_millis: int | None = None,
    ) -> None:
        """Attach the org's control plane (REQ-2014: PostgreSQL) as the ``provisa_admin`` catalog,
        read-only and live, once: DuckDB's postgres extension maps every schema of it -- the org's
        ``org_<id>`` and the meta views it holds -- 1:1 under the catalog, so a row it commits is
        read by the next statement. Trino parity: there ``provisa_admin`` is a real catalog over
        the same database. Called from NativeEngineBackend's registry walk, on every walk: whether
        it is attached is read from the connection itself, never remembered beside it.

        postgres_scanner 2.0 keeps the catalog's schemas as it first read them, so a schema made
        since (a later org's ``org_<id>``) is missing until its cache is cleared: a walk that
        finds the control plane attached clears it (postgres_clear_cache), as a store's
        write is made readable (``_see_store_writes``).

        ``max_connections``: the most connections the extension's pool may hold to it, waiting
        for a free one past that (REQ-2006: a sandbox process's share of the tier's connections,
        sandbox_pg_budget); ``idle_timeout_millis``: how long a returned connection stays open
        unused before the pool's reaper closes it. Both are set on the attaching cursor alone
        (``pool_settings``), so the pool is built with them: its reaper's period is fixed when the
        pool is made, and a ``postgres_configure_pool`` after the ATTACH leaves the first sweep
        30 s away. None for both leaves the pool as the extension builds it."""
        catalog = self._CONTROL_PLANE
        cur = open_cursor(self._con)
        try:
            held = cur.execute(
                "SELECT type FROM duckdb_databases() WHERE database_name = ?", [catalog]
            ).fetchall()
        finally:
            close_cursor(cur)
        if held and held[0][0] == "postgres":
            self._on_instance("CALL postgres_clear_cache()")
            return
        if held:
            raise RuntimeError(
                f"catalog {catalog!r} is attached as a {held[0][0]} database, not the control "
                "plane: the control plane cannot be attached under its name"
            )
        self._ensure_postgres_loaded()
        ddl = attach(dsn, catalog, *_read_only_postgres())
        if max_connections is None and idle_timeout_millis is None:
            self._on_instance(ddl)
            return
        if max_connections is None or idle_timeout_millis is None:
            raise ValueError(
                "the control plane's pool is given both its max_connections and its "
                f"idle_timeout_millis or neither: got {max_connections!r}, {idle_timeout_millis!r}"
            )
        cur = open_cursor(self._con)
        try:
            for statement in pool_settings(max_connections, idle_timeout_millis):
                cur.execute(statement)
            cur.execute(ddl)
        finally:
            close_cursor(cur)

    def attach_region_ops(
        self,
        catalog: str,
        schema: str,
        stores: dict[str, str],
        views: Mapping[str, exp.Expr],
    ) -> None:
        """Define ``views`` -- each ops view's DuckDB SELECT tree, by name -- in
        ``catalog``.``schema``, over
        ``stores`` (alias -> libpq DSN): the stores a region keeps its record and state in, each
        attached read-only once, as ``attach_control_plane`` attaches the model's
        (``api.region_ops_views``, REQ-1922). The views are defined again on each call, so a
        definition the model's reload changed is the one read."""
        self._ensure_postgres_loaded()
        for alias, dsn in stores.items():
            if alias not in self._region_stores_attached:
                self._on_instance(attach(dsn, alias, *_read_only_postgres()))
                self._region_stores_attached.add(alias)
        if catalog not in self._phys_catalogs:
            self._on_instance(attach(":memory:", catalog))
            self._phys_catalogs.add(catalog)
        self._on_instance(create_schema(catalog, schema))
        for name, select in views.items():
            view = exp.Create(
                this=table_node(catalog, schema, name),
                kind="VIEW",
                replace=True,
                expression=select.copy(),
            )
            self._on_instance(written(view, "duckdb"))

    def hold_reads(self, key: str, hold: _ReadHold) -> None:
        """Engage ``hold`` for as long as any query of this runtime runs (``_CatalogGate``): the
        lease on a folder its views list, which is kept whole while a lease is held."""
        self._catalog_gate.hold_reads(key, hold)

    # The materialization store, attached under this backend-neutral alias. A store MUST exist (the
    # engine's invariant); its backend/dialect is taken from the store URL scheme, never assumed.
    _MAT_STORE = "mat_store"
    # The catalog the control plane is read under (attach_control_plane).
    _CONTROL_PLANE = "provisa_admin"
    # DuckDB ATTACH type per store URL scheme. postgres/sqlite attach via their extensions; duckdb
    # is core (a DuckDB file attaches directly, no extension). sqlite/duckdb attach a FILE PATH,
    # postgres attaches the full connection URL. A duckdb store has its own sync write face
    # (federation.store_connection) since it lacks an async SQLAlchemy driver — this is the
    # fully-embedded zero-config store (REQ-989).
    _ATTACH_TYPE_BY_SCHEME = {
        "postgresql": "postgres",
        "postgres": "postgres",
        "sqlite": "sqlite",
        "duckdb": "duckdb",
    }
    _FILE_ATTACH_TYPES = frozenset({"sqlite", "duckdb"})  # ATTACH a file path, not a URL
    _NO_EXTENSION_TYPES = frozenset({"duckdb"})  # core store type: no LOAD needed

    def _see_store_writes(self) -> None:
        """Make what the server store's own connection just wrote readable here. This connection
        reads the store through its ATTACH, which caches the store's catalog: a schema created
        since is missing from it, and a read of a table in it fails "schema ... does not exist"
        (a view's first build, staged into an org schema the store did not hold yet). A Postgres
        store's cache is cleared (postgres_scanner 2.0's postgres_clear_cache; pg_clear_cache is
        gone); an attached SQLite file has none."""
        if self._ATTACH_TYPE_BY_SCHEME[self._store_scheme()] == "postgres":
            self._on_instance("CALL postgres_clear_cache()")

    def mv_store_schema(self, org_id: str) -> str:
        """The schema materialized views are written to: one that holds nothing else (REQ-1912).
        Replicas have their own (``replica_address.replica_schema``)."""
        from provisa.federation.replica_address import mv_schema

        return mv_schema(org_id)

    def _store_dsn(self) -> str:
        """The materialization-store DSN: the explicit constructor override, else the engine's
        invariant resolution (configured → declared default → error). Never a fallback."""
        if self._attached_store_dsn is not None:
            # The store this runtime attached is its store for as long as it lives: "is it
            # attached" and "which store" are answered from the same fact.
            return self._attached_store_dsn
        return (
            self._materialize_dsn
            if self._materialize_dsn is not None
            else self._store_engine.materialize_store()
        )

    def _store_scheme(self) -> str:
        from urllib.parse import urlparse

        return urlparse(self._store_dsn()).scheme.split("+", 1)[0]

    def _store_is_duckdb(self) -> bool:
        """True when the materialization store is written with DuckDB's own statements through the
        store broker: an embedded DuckDB file (REQ-989), single-writer, or a MotherDuck database
        the engine holds attached (REQ-1999) -- not the separate server-relational write face."""
        return self._store_scheme() in ("duckdb", "motherduck")

    def _store_is_file(self) -> bool:
        """True when the store is the embedded DuckDB file, which this connection never attaches
        (REQ-1901): a statement reads a per-statement copy of each store table it names. A
        MotherDuck store is attached here and read in place."""
        return self._store_scheme() == "duckdb"

    def ensure_materialize_attached(self) -> str:
        """ATTACH the materialization store under ``mat_store`` (idempotent); return the alias. The
        DuckDB ATTACH type is derived from the store URL scheme; the driver parses the URL and owns
        its own defaults — the runtime injects none. A missing store is a hard error (via _store_dsn).

        REQ-1901: a `duckdb`-scheme (embedded, single-writer) store is NEVER attached on THIS
        connection at all — DuckDB's file lock is exclusive regardless of requested access mode
        (confirmed empirically across three topologies: full mesh, hub-and-spoke, plain
        writer/reader pair), so under `--workers N` any second connection to the same file, in any
        mode, deadlocks or crashes against the first. Instead this runtime routes every operation
        against the store through `materialize_broker.get_broker()` — the one process-wide (or, if
        elected, cross-process) singleton connection (see that module). This runtime's own `self._con`
        never holds `mat_store` attached; `self._store_broker` is set instead, and every duckdb-store
        call site below (reconcile_replica/land_table/apply_cdc_events/reconcile_mv_table/
        persist_mv_table, plus the query-time relation refresh in run/run_sync/run_arrow/
        run_arrow_stream) goes through it."""
        dsn = self._store_dsn()
        if not self._store_attached:
            from sqlalchemy import make_url

            url = make_url(dsn)
            scheme = url.get_backend_name()
            if scheme == "motherduck":
                self._attach_motherduck_store(url)
                self._store_attached = True
                self._attached_store_dsn = dsn
                return self._MAT_STORE
            store_type = self._ATTACH_TYPE_BY_SCHEME.get(scheme)
            if store_type is None:
                raise RuntimeError(f"materialize store scheme {scheme!r} is not attachable")
            # A file-backed store (sqlite/duckdb) attaches the FILESYSTEM PATH; postgres attaches the
            # full URL. Use make_url(...).database, not urlparse(...).path: on Windows a
            # ``duckdb:///C:\...`` DSN parses to ``/C:\...`` under urlparse (leading slash), which
            # DuckDB then reads as a ``//C:`` UNC network path and fails ("network path not found").
            # SQLAlchemy's URL parser strips the leading slash for a drive-letter path on every OS.
            target = url.database if store_type in self._FILE_ATTACH_TYPES else _attach_url(url)
            if store_type == "duckdb":
                if not target:
                    raise RuntimeError(
                        f"materialize store DSN {shown_address(dsn)!r} has no file path"
                    )
                from provisa.federation.materialize_broker import get_broker

                self._store_broker = get_broker(target)
            else:
                if store_type not in self._NO_EXTENSION_TYPES:
                    # A Postgres store loads the extension with its settings too (#241).
                    self._load_extension(store_type)
                self._on_instance(
                    attach(str(target), self._MAT_STORE, attach_option("TYPE", store_type))
                )
            self._store_attached = True
            self._attached_store_dsn = dsn
        return self._MAT_STORE

    def _attach_motherduck_store(self, url: Any) -> None:
        """REQ-1999: the store is a MotherDuck database (``motherduck:///<db>?motherduck_token=``),
        ATTACHed on this connection as ``mat_store`` once the connection is signed in with the
        store's token; its writes run on cursors of this connection (``EngineAttachedStore``)."""
        from provisa.federation.materialize_broker import EngineAttachedStore

        from provisa.core.secrets import resolve_secrets

        written = url.query.get("motherduck_token")
        if not written:
            raise RuntimeError("the MotherDuck materialize store URL names no motherduck_token")
        token = resolve_secrets(written)  # a ${env:..}/${secret:..} reference, resolved at use
        if not url.database:
            raise RuntimeError("the MotherDuck materialize store URL names no database")
        if "motherduck" not in self._ext_loaded:
            self._load_extension("motherduck")
            self._ext_loaded.add("motherduck")
        self._sign_in_motherduck_as(token, "The materialize store")
        self._on_instance(attach("md:" + url.database, self._MAT_STORE))
        self._store_broker = EngineAttachedStore(self._con, self._listing)

    def region_table_address(self, name: str, schema: str, table: str) -> tuple[str, str, str]:
        """Where a statement reads ``schema.table`` of another region's store (REQ-1922): under
        the store's ATTACH, ``name`` (``replica_address.region_read_name``)."""
        return name, schema, table

    def attach_region_read(
        self, name: str, dsn: str, schema: str, table: str, build: object
    ) -> None:
        """REQ-1922: the store is ATTACHed once; it reads that store's tables as they are."""
        del schema, table, build
        self.attach_region_store(name, dsn)

    def attach_region_store(self, name: str, dsn: str) -> str:
        """ATTACH another region's replicas store READ_ONLY under ``name`` — the org
        environment's name for that region's store (``replica_address.region_read_name``) —
        idempotent, and return it (REQ-1922): a table that region names is read from its replica
        there. Only a server store attaches: an embedded DuckDB file belongs to the nodes of its
        own region (refused at load — ``regions.validate_regions``)."""
        from sqlalchemy import make_url

        alias = name
        if alias in self._region_stores:
            return alias
        url = make_url(dsn)
        store_type = self._ATTACH_TYPE_BY_SCHEME.get(url.get_backend_name())
        if store_type is None or store_type in self._FILE_ATTACH_TYPES:
            raise RuntimeError(
                f"{name!r}: that region's replicas store is not a server store this engine can "
                "attach"
            )
        with self._region_store_lock:
            if alias in self._region_stores:  # attached by a read that held the lock before
                return alias
            if store_type not in self._NO_EXTENSION_TYPES:
                # A Postgres store loads the extension with its settings too (#241).
                self._load_extension(store_type)
            self._on_instance(
                attach(
                    _attach_url(url),
                    alias,
                    attach_option("TYPE", store_type),
                    attach_option("READ_ONLY"),
                )
            )
            self._region_stores.add(alias)
        return alias

    @property
    def connection(self):
        """The underlying DuckDB connection — the backend's cache terminal writes the API-result
        cache through it against ``mat_store.*``, landing in the store (not DuckDB's own storage)."""
        return self._con

    @property
    def connection_lock(self) -> contextlib.AbstractContextManager[Any]:
        """The lock the API-result cache terminal (``NativeEngineBackend.isolated_sync``) holds on
        ``connection`` for its block: none, since run() holds no lock on ``connection`` either."""
        return contextlib.nullcontext()

    async def reconcile_replica(
        self,
        *,
        schema: str,
        table: str,
        columns: list[tuple[str, str]],
        pk_columns: list[str] | None = None,
    ) -> str:
        """Eager reconcile (boot / (re)registration): converge the replica ``schema.table`` in the
        store to ``columns`` — it survives restart and is recreated on a drift — WITHOUT copying
        data (that is the refresh's job). Nothing is created on the engine: a read addresses the
        replica in the store (REQ-1912). The engine never writes the store."""
        self.ensure_materialize_attached()
        if self._store_is_duckdb():
            return self._store_broker.reconcile(schema, table, columns)
        from provisa.federation.replica_target import text_vectors

        # REQ-424: this engine reads a server store through its connector, so an embedding is
        # held there as its text (as the build writes it, ``PostgresStoreTarget``).
        written = await store_writer.reconcile_table(
            self._store_dsn(),
            schema=schema,
            table=table,
            columns=text_vectors(columns),
            pk_columns=pk_columns,
            key_after_landing=True,
        )
        self._see_store_writes()
        return written

    def replica_column_lists(self) -> dict[tuple[str, str], list[tuple[str, str]]]:
        """The column names and types of every table the store holds, by (schema, table), read at once: a
        replica that already has its columns is kept without a reconcile of its own. A server
        store is reconciled table by table through ``store_writer``, so none are listed for it."""
        self.ensure_materialize_attached()
        if not self._store_is_duckdb():
            return {}
        return self._store_broker.column_lists()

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
        """Land ``rows`` into the store table ``schema.table`` (the per-fire source refresh path).
        Duckdb-native dispatch: through the store broker for an embedded DuckDB store (REQ-989),
        else the server-store write face."""
        self.ensure_materialize_attached()
        if self._store_is_duckdb():
            # REQ-1901: the land goes through the store broker, a synchronous, blocking call. It
            # runs on the caller's own thread (REQ-1882) — see LandGuard.run for the one place a
            # land is handed to another thread, and why.
            return await self._land_guard.run(
                lambda: self._store_broker.land(
                    schema,
                    table,
                    columns,
                    rows,
                    change_signal,
                    watermark_column,
                ),
            )
        written = await store_writer.land(
            self._store_dsn(),
            schema=schema,
            table=table,
            columns=columns,
            rows=rows,
            change_signal=change_signal,
            watermark_column=watermark_column,
            pk_columns=pk_columns,
            match_floor=match_floor,
            shape=shape,
        )
        self._see_store_writes()
        return written

    async def append_arrow(
        self,
        *,
        schema: str,
        table: str,
        columns: Sequence[tuple[str, str]],
        batch: pa.RecordBatch,
    ) -> None:  # REQ-990, REQ-2404
        """Append ``batch`` to the store table ``schema.table``: through the store broker for an
        embedded DuckDB store (REQ-989), else through this connection's ATTACH of the server
        store, which DuckDB writes with the store's own bulk COPY."""
        del columns
        self.ensure_materialize_attached()
        if self._store_is_duckdb():
            await self._land_guard.run(
                lambda: self._store_broker.append_arrow(schema, table, batch)
            )
            return
        from provisa.federation.store_connection import append_arrow_duckdb_native

        def _run() -> None:
            cur = open_cursor(self._con)
            try:
                append_arrow_duckdb_native(
                    cur, catalog=self._MAT_STORE, schema=schema, table=table, batch=batch
                )
            finally:
                close_cursor(cur)

        await self._land_guard.run(_run)

    async def landed_table_exists(self, *, schema: str, table: str) -> bool:
        """Whether ``schema.table`` is landed, from the catalog of the store ``land_table`` writes:
        an embedded DuckDB store's (through its broker, ``duckdb_tables()``), else the server
        store's own (``store_writer``). Absent is False; a catalog that cannot be read raises."""
        self.ensure_materialize_attached()
        if self._store_is_duckdb():
            return await self._land_guard.run(
                lambda: table in self._store_broker.tables(schema),
            )
        return await store_writer.table_exists(self._store_dsn(), schema=schema, table=table)

    async def apply_change_group(self, group: list[Any]) -> None:
        """Apply a group of changes (``federation.change_group``) in one transaction: of the
        embedded DuckDB store through the engine's own connection, else of the server store's."""
        self.ensure_materialize_attached()
        if self._store_is_duckdb():
            self._store_broker.apply_change_group(group)
            return
        from sqlalchemy import and_
        from sqlalchemy.schema import CreateSchema, CreateTable

        from provisa.federation.materialize_exec import apply_cdc, build_table
        from provisa.federation.store_writer import store_connection

        async with store_connection(self._store_dsn()) as conn:
            async with conn.transaction():
                for changes in group:
                    if changes.schema and conn.capabilities.schemas:
                        await conn.execute_core(CreateSchema(changes.schema, if_not_exists=True))
                    table = build_table(
                        changes.schema, changes.table, changes.columns, tuple(changes.pk_columns)
                    )
                    await conn.execute_core(CreateTable(table, if_not_exists=True))
                    for match in changes.delete_where:
                        await conn.execute_core(
                            table.delete().where(and_(*[table.c[k] == v for k, v in match.items()]))
                        )
                    await apply_cdc(conn, table, changes.pk_columns, changes.events)
        self._see_store_writes()

    async def apply_cdc_events(
        self,
        *,
        schema: str,
        table: str,
        columns: list[tuple[str, str]],
        pk_columns: list[str],
        events: list,
    ) -> dict[str, Any]:
        """Apply CDC change events to a landed table (REQ-1733). Duckdb-native dispatch mirroring
        ``land_table``: through the engine's own connection for an embedded DuckDB store (REQ-989 —
        a second connection cannot open a file the engine already ATTACHed), else the server-store
        write face."""
        self.ensure_materialize_attached()
        if self._store_is_duckdb():
            return self._store_broker.apply_cdc(
                schema, table, columns, pk_columns, events, report_unchanged=True
            )
        from sqlalchemy.schema import CreateSchema

        from provisa.federation.materialize_exec import apply_cdc, build_table
        from provisa.federation.store_writer import store_connection

        tbl = build_table(schema, table, columns, tuple(pk_columns))
        async with store_connection(self._store_dsn()) as conn:
            if schema and conn.capabilities.schemas:
                await conn.execute_core(CreateSchema(schema, if_not_exists=True))
            applied = await apply_cdc(conn, tbl, pk_columns, events, report_unchanged=True)
        self._see_store_writes()
        return applied

    async def reconcile_mv_table(
        self,
        *,
        schema: str,
        table: str,
        columns: list[tuple[str, str]],
        pk_columns: list[str] | None = None,
    ) -> str:
        """Converge an MV's OWN store table to its output ``columns`` (REQ-970). Duckdb-native
        dispatch mirroring ``reconcile_replica``: through the engine's own connection for an
        embedded DuckDB store (REQ-989), else the server-store write face."""
        self.ensure_materialize_attached()
        if self._store_is_duckdb():
            return self._store_broker.reconcile(schema, table, columns)
        written = await store_writer.reconcile_table(
            self._store_dsn(), schema=schema, table=table, columns=columns, pk_columns=pk_columns
        )
        self._see_store_writes()
        return written

    async def persist_mv_table(
        self,
        *,
        schema: str,
        table: str,
        columns: list[tuple[str, str]],
        rows: list[dict],
        persist: str,
        pk_columns: list[str] | None = None,
        match_floor: float = 0.0,
    ) -> str:
        """Land an MV's recomputed ``rows`` into its OWN store table under the declared PERSISTENCE
        outcome (REQ-965). Duckdb-native dispatch mirroring ``land_table``: through the
        engine's own connection for an embedded DuckDB store (REQ-989), else the server-store write
        face."""
        self.ensure_materialize_attached()
        if self._store_is_duckdb():
            return self._store_broker.persist(schema, table, columns, rows, persist, pk_columns)
        written = await store_writer.persist_land(
            self._store_dsn(),
            schema=schema,
            table=table,
            columns=columns,
            rows=rows,
            persist=persist,
            pk_columns=pk_columns,
            match_floor=match_floor,
        )
        self._see_store_writes()
        return written

    def mv_store_broker(self) -> Any:
        """The broker MV refresh must write through, or ``None`` when the store is attached on this
        connection. REQ-1901: an embedded DuckDB-file store is never ATTACHed here, so an MV's
        CTAS / DELETE+INSERT / bitemporal append cannot run as engine SQL against ``mat_store`` —
        the refresh hands the fresh rows to the broker instead (``provisa.mv.refresh``)."""
        self.ensure_materialize_attached()
        return self._store_broker if self._store_is_duckdb() else None

    def _stored_reads(self, tree: exp.Expr) -> bool:
        """REQ-1901: rehydrate, from the broker singleton, every embedded-DuckDB-store table
        ``tree`` reads, and answer whether it reads any (each read is then renamed to its local
        copy, :meth:`_prepared`).

        A read of the store is a `mat_store.<schema>.<table>` table node -- a replica addressed in
        the replicas schema (REQ-1912), or a materialized view in its own. Each is copied ONLY when
        the statement names it (never the whole store), under `_store_relation_lock`, into a local
        table, and the reference is renamed to that table. This connection never ATTACHes the
        store file (the exclusive DuckDB file lock), and no stand-in `mat_store` catalog is
        attached either: a WRITE aimed at `mat_store` on this connection must keep failing loudly,
        not land in memory and vanish.

        A real TABLE, not a VIEW over a `register()`-ed Python object: `register()` binds a
        "replacement scan" scoped to the connection object it was called on, but every query runs
        on a PRIVATE `self._con.cursor()` -- a VIEW built that way raised ``Catalog Error: Table ...
        does not exist`` from a cursor. A materialized TABLE is ordinary catalog data any cursor of
        this connection can read, so the registration is only a transient staging step."""
        if self._store_broker is None or not self._store_is_file():
            return False  # no store, or one attached here and read in place (REQ-1999)
        refs = {(t.db, t.name) for t in _store_reads(tree)}
        if not refs:
            return False
        with self._store_relation_lock:
            for schema, table in refs:
                self._copy_store_table(schema, table)
        return True

    def _copy_store_table(self, schema: str, table: str) -> None:
        """Make `target` on this connection current with the store's `schema.table` (lock held).

        Copies only when that table changed since it was last copied: the broker returns the
        store's canary its read was current as of, and tells whether any process wrote the table
        since. A write to another table leaves the copy in use.
        Re-copying the whole table on every statement made a landed 1M-row table cost a full copy
        per query (live on the perf bench: large_federated_join spent its 120s budget copying)."""
        target = _local_store_table(schema, table)
        key = _local_store_name(schema, table)
        held = self._store_copy_canary.get(key)
        if held is not None and self._store_broker.holds(schema, table, held):
            return
        arrow_tbl, canary = self._store_broker.fetch_arrow(schema, table)
        # Made with the copy that needs it, never by a read of a copy already current (REQ-2404).
        self._on_instance(create_schema(_LOCAL_STORE_SCHEMA))
        reg_name = f"_matbroker_{table}"
        # A PRIVATE cursor, never the shared connection: register() makes a view holding a Python
        # reference, and DuckDB destroys it (needing the GIL) while holding the owning client
        # context's lock. On the shared connection another thread can hold the GIL while waiting
        # for that same context lock -- a deadlock, caught live on the perf bench (a request stuck
        # 10+ min in this CREATE's commit while a peer's self._con.execute waited in LockContext).
        # A cursor's own context is locked by no other thread.
        cur = open_cursor(self._con)
        try:
            cur.register(reg_name, arrow_tbl)
            try:
                copy = exp.select(_typed_back(arrow_tbl.schema)).from_(
                    exp.table_(reg_name, quoted=True)
                )
                created = exp.Create(this=target, kind="TABLE", replace=True, expression=copy)
                cur.execute(_duck_sql(created))
            finally:
                cur.unregister(reg_name)
            if is_replicas_schema(schema):
                self._index_replica_vectors(cur, target, f"{schema}__{table}")
        finally:
            close_cursor(cur)
        self._store_copy_canary[key] = canary

    def _index_replica_vectors(self, cur: Any, target: exp.Table, name: str) -> None:
        """REQ-424: index each embedding column of the copied replica ``target`` with HNSW for
        cosine distance, so a top-k search reads the index. A replica holds an embedding as
        ``FLOAT[]`` (``ir_types.Embedding``) and nothing else as a float list; the column is
        fixed at its vectors' length, and vectors of two lengths in one column fail the read,
        naming it. A column with no vector has nothing to index."""
        # DESCRIBE binds the one table: a catalog listing (information_schema) would read every
        # attached database, and fail on any whose server is down.
        described = cur.execute(_duck_sql(exp.Describe(this=target.copy()))).fetchall()
        columns = [row[0] for row in described if row[1] == "FLOAT[]"]
        if not columns:
            return
        if "vss" not in self._ext_loaded:
            load_extension(cur, "vss")
            self._ext_loaded.add("vss")
        for column in columns:
            vector = exp.column(column, quoted=True)
            length = (
                exp.select(exp.Length(this=vector.copy()))
                .from_(target.copy())
                .where(exp.Not(this=exp.Is(this=vector.copy(), expression=exp.null())))
                .limit(1)
            )
            found = engine_memory.first_row(cur.execute(_duck_sql(length)))
            if found is None:
                continue
            fixed = exp.DataType.build(f"FLOAT[{int(found[0])}]", dialect="duckdb")
            retyped = exp.AlterColumn(this=exp.to_identifier(column, quoted=True), dtype=fixed)
            cur.execute(_duck_sql(exp.Alter(this=target.copy(), kind="TABLE", actions=[retyped])))
            index = "hnsw__" + hashlib.sha256(f"{name}.{column}".encode()).hexdigest()[:24]
            # An HNSW index for cosine distance: SQLGlot's index parameters USING and WITH.
            hnsw = exp.IndexParameters(
                using=exp.var("HNSW"),
                columns=[vector.copy()],
                with_storage=[
                    exp.Property(this=exp.var("metric"), value=exp.Literal.string("cosine"))
                ],
            )
            built = exp.Create(
                this=exp.Index(
                    this=exp.to_identifier(index, quoted=True), table=target.copy(), params=hnsw
                ),
                kind="INDEX",
            )
            cur.execute(_duck_sql(built))

    # -- metadata --------------------------------------------------------------

    def introspect_columns(self, source: Any) -> dict[str, str]:
        """Column types as the DuckDB engine reports them for a registered source —
        the engine's metadata view (attach the source, DESCRIBE the physical relation).
        Returns {column_name: duckdb_type_name}. This is the DuckDB implementation of
        the engine-introspection seam (REQ-825/840); callers reach it via EngineRuntime."""
        from provisa.federation.pgwire_replica import asked_read_of

        self.attach_source(source)
        # REQ-899: a ClickHouse table has no view at its physical name — DESCRIBE its HTTP read.
        read = exp.select(exp.Star()).from_(self._phys_table(source))
        with self._ch_lock:
            relations = dict(self._ch_relations)
        live_http = rewrite(
            read, None, relations, deadline_s=request_deadline.remaining(), describe=True
        )
        target = read if live_http else self._phys_table(source)
        # PRIVATE cursor: introspection runs on request threads concurrently with queries, and the
        # shared connection holds only one pending result (see run()).
        with self._catalog_gate.read():
            cur = self._open_cursor(live_http=live_http)
            try:
                with asked_read_of(source):  # REQ-788: a file's columns are what it names
                    res = cur.execute(_duck_sql(exp.Describe(this=target)))
                    # DESCRIBE rows: (column_name, column_type, null, key, default, extra)
                    described = res.fetchall()
                return columns_from_describe(described)
            finally:
                self._close_cursor(cur)

    def sample(self, source: Any, read: Callable[[exp.Table], exp.Select]) -> list[tuple]:
        """REQ-2282: the rows ``read`` takes of the source's table, attached for the read."""
        from provisa.federation.pgwire_replica import asked_read_of

        self.attach_source(source)
        with self._catalog_gate.read():
            cur = self._open_cursor(live_http=False)
            try:
                with asked_read_of(source):  # REQ-788: no terminal asks for this read
                    rows = cur.execute(_duck_sql(read(self._phys_table(source)))).fetchall()
                return rows
            finally:
                self._close_cursor(cur)

    # -- execution -------------------------------------------------------------

    async def run(self, statement: BoundStatement) -> QueryResult:
        """Execute ``statement`` (written from its lowered DuckDB tree, :meth:`_prepared`) against
        the connection, whose attached sources expose every physical ``schema.table`` view."""
        loop = asyncio.get_event_loop()
        # Read here, on the request's own context: run_in_executor does not carry the contextvar.
        deadline_s = request_deadline.remaining()
        ask = before_kept()

        def _run() -> QueryResult:
            # Read gate: a held file paused under a query already bound to it returns zero rows
            # rather than failing (_CatalogGate).
            with self._catalog_gate.read():
                ask()  # REQ-1914: a write waited for the gate, past which no attach moves
                sql, params, live_http = self._prepared(statement, deadline_s=deadline_s)
                # A PRIVATE cursor, never the shared connection: run() is dispatched to an executor
                # thread, so two queries overlap routinely. A DuckDB connection holds ONE pending
                # result — the second execute() replaces the first, and the first thread's fetchall()
                # then returns an EMPTY list rather than raising. That is what made meta/admin
                # queries intermittently come back with no rows under the parallel e2e suite while
                # the control plane plainly held the data (run_sync and run_arrow_stream already
                # took a cursor for this reason).
                cur = self._open_cursor(live_http=live_http, sql=sql)
                try:
                    with request_deadline.cancel_on_deadline(cur.interrupt):
                        with named_write_conflict():
                            rel = cur.sql(sql, params=params)
                        if not rel.description:
                            return QueryResult(rows=[], column_names=[], column_types=[])
                        types = [str(d[1]) for d in rel.description]
                        # REQ-2194: the engine's Arrow, never its DB-API rows
                        # (duckdb_arrow.engine_rows builds the rows from it).
                        table = rel.to_arrow_table()
                    # Rows are built here, on the executor thread: the awaiting consumer must do
                    # no per-row work on the event loop.
                    return ArrowResult(table, types, to_rows=engine_rows).with_rows()
                finally:
                    self._close_cursor(cur)

        return await loop.run_in_executor(None, carrying_zone(_run))

    def write_result(self, copy: BoundStatement, *, secret_sql: str | None) -> int:
        """Run ``copy`` (``result_sink.duckdb_copy``: the statement's query wrapped in
        ``COPY ... TO`` the results object store, or ``duckdb_copy_file``: to a file in the org's
        folder) with the statement's bound values, and return the rows written (REQ-1194,
        REQ-1195). ``secret_sql`` is the S3 secret the results bucket is written with
        (``result_sink.duckdb_secret``); it is (re)created first, so a changed results store is
        the one written. None: the result is written to a file on this host and needs no
        secret. Read as any statement is: under the catalog gate, on a private cursor,
        cancelled at the request's deadline."""
        with self._catalog_gate.read():
            copy_sql, params, live_http = self._prepared(
                copy, deadline_s=request_deadline.remaining()
            )
            if secret_sql is not None:
                if not self._httpfs_loaded:
                    self._load_extension("httpfs")
                    self._httpfs_loaded = True
                self._on_instance(secret_sql)
            cur = self._open_cursor(live_http=live_http, sql=copy_sql)
            try:
                with request_deadline.cancel_on_deadline(cur.interrupt):
                    cur.execute(copy_sql, params) if params else cur.execute(copy_sql)
                written = cur.fetchone()
            finally:
                self._close_cursor(cur)
        assert written is not None  # COPY ... TO returns exactly one row: the count written
        return int(written[0])

    def run_sync(self, statement: BoundStatement) -> ResultStream:
        """Synchronous variant of run() for callers already on a worker thread (Arrow Flight, etc.).

        Streams rows lazily over a PRIVATE cursor (batched ``fetchmany``) so a large result never
        fully materializes; the cursor is closed when the stream drains (REQ-028). A private cursor
        (not the shared connection) keeps concurrent worker-thread queries from corrupting each
        other's fetch state. Consumers that call ``.rows`` still get the full list — the buffering
        is then explicit at their call site."""
        return self._run_sync(statement, None)

    def drive_kept_reads(self, connections: int) -> None:
        """REQ-2404: load the Rust driver into this engine's database, once, with as many
        ``connections`` as threads run its kept reads. DuckDB lends the database only while it
        loads the driver, so the pool keeps the size it is opened with: a read past it (the
        setting raised since) is run by the Python driver (:meth:`_driven`)."""
        with self._driver_lock:
            if self._driver_asked:
                return
            cur = open_cursor(self._con)
            try:
                self._driver = RustDriver.load(cur, connections)
            finally:
                close_cursor(cur)
            self._driver_asked = True

    def run_kept(self, statement: BoundStatement) -> ResultStream:
        """:meth:`run_sync` of a kept read, its DuckDB call made by the Rust driver where it can
        be (REQ-2404)."""
        return self._run_sync(statement, self._driver)

    def _driven(
        self, driver: RustDriver, sql: str, params: list[object] | None
    ) -> tuple[Any, Any, Answered] | None:
        """``sql`` run by the Rust driver: its lent connection, the Arrow reader over it and the
        result it answered last, of the same shape. None where the Python driver is to run it, nothing having been
        answered: a statement it has not described yet (the C API tells no declared type's text),
        whose result was a long one, or has another shape since; one of a session's own TimeZone, which is set on a
        cursor; a value only it binds; one DuckDB refuses to prepare, which it is then told in the
        Python driver's own words; and one that finds every connection lent."""
        last = driver.answered(sql)
        if last is None or told_as(sql, _tz_name, "DuckDB") is not None:
            return None
        values = driver.bound(params or [])
        if values is None:
            return None
        lease = take_shielded(driver.lease)
        reader = None
        try:
            if lease.lent:
                with self._cursors_lock:
                    self._cursors.add(lease)
                with request_deadline.cancel_on_deadline(lease.interrupt):
                    with named_write_conflict():
                        reader = lease.run(sql, values)
                if reader is not None and not reader.schema.equals(
                    last.schema, check_metadata=True
                ):
                    reader.close()
                    reader = None
        finally:
            if reader is None:
                self._close_cursor(lease)
        return None if reader is None else (lease, reader, last)

    def _read_by_python(
        self, sql: str, params: list[object] | None, live_http: bool
    ) -> tuple[Any, Any, list[str]] | None:
        """``sql`` run by the Python driver: its private cursor, the Arrow reader over it and the
        columns' declared types; None where it answers no columns."""
        cur = self._open_cursor(live_http=live_http, sql=sql)
        try:
            with request_deadline.cancel_on_deadline(cur.interrupt):
                # The statement as a relation: DuckDB 2.0's DB-API result hands its Arrow
                # reader over only once it has computed the whole result, so a later batch's
                # error would be raised here, not as that batch is read.
                with named_write_conflict():
                    rel = cur.sql(sql, params=params)
                # DuckDB binds the relation again each time its description is read: read once,
                # here, before the result is open and an attach may be replaced (_CatalogGate).
                described = rel.description
                reader = rel.to_arrow_reader(_ARROW_STREAM_BATCH_ROWS) if described else None
        except BaseException:
            # No stream will own the cursor: it is closed here (REQ-1905).
            self._close_cursor(cur)
            raise
        if reader is None:
            self._close_cursor(cur)
            return None
        # DuckDB's description carries each column's declared DuckDBPyType ("BIGINT",
        # "DECIMAL(18,2)"), even for a zero-row result — the pgwire Describe relies on it.
        return cur, reader, [str(d[1]) for d in described]

    def _run_sync(self, statement: BoundStatement, driver: RustDriver | None) -> ResultStream:
        # The read gate is held until the stream drains, not just past execute(): the rows are pulled
        # from the cursor lazily, so the scan is still live and a rebuild mid-drain would empty it.
        with self._catalog_gate.read() as hold:
            before_kept()()  # REQ-1914: a write waited for the gate, past which no attach moves
            duck_sql, params, live_http = self._prepared(
                statement, deadline_s=request_deadline.remaining()
            )
            # A ClickHouse read over HTTP needs its cursor's own settings (_open_cursor).
            if live_http:
                driver = None
            answered: Answered | None = None
            driven = None if driver is None else self._driven(driver, duck_sql, params)
            if driven is not None:
                cur, reader, answered = driven
                types = answered.types
            else:
                read = self._read_by_python(duck_sql, params, live_http)
                if read is None:
                    return QueryResult(rows=[], column_names=[])
                cur, reader, types = read
                if driver is not None:
                    answered = driver.described(duck_sql, reader.schema, types)
            with self._opened_stream(cur, reader, hold) as stream:

                def _close(*_: Any) -> None:
                    stream.end()

                # REQ-2194: the engine's Arrow batches, never its DB-API rows. A consumer that reads
                # rows has each batch turned into them as it pulls it (duckdb_arrow.engine_rows); an
                # engine error met in a later batch is PostgreSQL's own
                # (duckdb_arrow.answered_batches).
                batches = stream.batches()
                if answered is not None:
                    batches = answered.counted(batches)
                return ArrowStreamResult(
                    reader.schema,
                    answered_batches(stream.ends_with(batches)),
                    types,
                    to_rows=engine_rows,
                    on_close=_close,
                )

    def describe_sync(self, statement: BoundStatement) -> ResultStream:
        """The statement's result shape without running it: DuckDB's ``DESCRIBE <query>`` binds and
        plans it and returns each column's name and declared type — the same names and type strings
        run_sync's cursor description reports, duplicates included (a subquery wrapper would rename
        a duplicate ``a`` to ``a_1``). REQ-589."""
        with self._catalog_gate.read():
            described_sql, params, live_http = self._prepared(
                statement, deadline_s=request_deadline.remaining(), describe=True
            )
            cur = self._open_cursor(live_http=live_http)
            try:
                with request_deadline.cancel_on_deadline(cur.interrupt):
                    res = (
                        cur.execute(described_sql, params) if params else cur.execute(described_sql)
                    )
                    described = res.fetchall()
            finally:
                self._close_cursor(cur)
        return QueryResult(
            rows=[],
            column_names=[r[0] for r in described],
            column_types=[r[1] for r in described],
        )

    # -- Arrow transport (REQ-986) ---------------------------------------------

    def run_arrow(self, statement: BoundStatement):
        """Execute dialect-DuckDB SQL and return a ``pyarrow.Table`` — DuckDB produces Arrow natively
        (``to_arrow_table``), so no Python rows are materialized for the Flight transport. Its types
        are an Arrow client's (``duckdb_arrow.client_export``)."""
        import pyarrow as pa

        with self._catalog_gate.read():
            duck_sql, params, live_http = self._prepared(
                statement, deadline_s=request_deadline.remaining()
            )
            # PRIVATE cursor for the same reason as run_sync/run_arrow_stream: a concurrent query on
            # the shared connection replaces this one's pending result, and the fetch then yields
            # nothing instead of raising.
            cur = self._open_cursor(live_http=live_http, sql=duck_sql)
            try:
                with request_deadline.cancel_on_deadline(cur.interrupt):
                    with named_write_conflict():
                        rel = cur.sql(duck_sql, params=params)
                    table = rel.to_arrow_table()
            finally:
                self._close_cursor(cur)
            schema, convert = client_export(table.schema)
            if convert is None:
                return table
            return pa.Table.from_batches(map(convert, table.to_batches()), schema=schema)

    def run_arrow_stream(self, statement: BoundStatement):
        """Execute dialect-DuckDB SQL and return ``(schema, batch_generator)`` for lazy record-batch
        streaming through the Flight server's GeneratorStream (REQ-986, REQ-1214).

        Truly lazy: the batches are pulled from a PRIVATE cursor's Arrow record-batch reader
        (the statement's relation's ``to_arrow_reader``: DuckDB 2.0's DB-API result computes the
        whole result before it hands its reader over) on demand, so the full result never
        materializes — peak memory is bounded by one record batch, not the total result size. A
        private cursor (not the shared connection) keeps concurrent worker-thread streams from
        corrupting each other's fetch state; it is closed when the generator drains or the
        consumer stops early. The batches are in an Arrow client's types
        (``duckdb_arrow.client_export``): DuckDB's own default export drops a TIMETZ's offset and
        wraps a UHUGEINT."""
        # Held for the whole stream — same reason as run_sync: the batches are scanned on demand.
        with self._catalog_gate.read() as hold:
            duck_sql, params, live_http = self._prepared(
                statement, deadline_s=request_deadline.remaining()
            )
            cur = self._open_cursor(live_http=live_http, sql=duck_sql)
            try:
                with request_deadline.cancel_on_deadline(cur.interrupt):
                    with named_write_conflict():
                        rel = cur.sql(duck_sql, params=params)
                    reader = rel.to_arrow_reader(_ARROW_STREAM_BATCH_ROWS)
                schema, convert = client_export(reader.schema)
            except BaseException:
                # No stream will own the cursor: it is closed here (REQ-1905).
                self._close_cursor(cur)
                raise
            with self._opened_stream(cur, reader, hold) as stream:

                def _batches():
                    try:
                        for batch in answered_batches(stream.batches()):
                            yield batch if convert is None else convert(batch)
                    finally:
                        stream.end()

                return schema, stream.ends_with(_batches())

    @property
    def engine_name(self) -> str:
        """The engine this runtime serves, as a refusal names it."""
        return self._store_engine.name

    @contextmanager
    def _opened_stream(self, cur: Any, reader: Any, hold: ReadHold) -> Iterator[_OpenStream]:
        """The stream of ``cur`` and ``reader``, which takes the read ``hold`` over, while the block
        makes the result that will end it: a block that fails ends it here (REQ-1905)."""
        shield = request_deadline.shielded()
        stream: _OpenStream | None = None
        try:
            with shield.lock:
                shield.settle()
                stream = self._open_stream(cur, reader, hold)
            yield stream
        except BaseException:
            with shield.lock:
                shield.settle()
                if stream is not None:
                    stream.end()
            raise

    def _open_stream(self, cur: Any, reader: Any, hold: ReadHold) -> _OpenStream:
        """Hold ``cur`` and ``reader`` as a stream the runtime's close ends (REQ-1316). A runtime
        already closed (a statement that raced its shutdown) ends it at once and refuses."""
        stream = _OpenStream(self, cur, reader, hold)
        self._catalog_gate.opened(hold)  # the stream gives the read back (_stream_ended)
        with self._streams_lock:
            closed = self._closed
            if not closed:
                self._streams.add(stream)
        if closed:
            stream.end()
            raise EngineClosed(self.engine_name, "no result is opened after its shutdown")
        return stream

    def _stream_ended(self, stream: _OpenStream) -> None:
        with self._streams_lock:
            self._streams.discard(stream)
        self._catalog_gate.release_opened(stream.hold, self._let_retired_go)

    def _let_retired_go(self, alias: str) -> None:
        """Detach an attach kept for the results open at its replacement, the last of them ended."""
        self._on_instance(f"DETACH {ident(alias)}")
        self._let_file_go(alias)

    def close(self) -> None:
        """Close the runtime and release its database instance (REQ-1316): every result still
        being read is ended first -- its reader would keep the instance, and the pools of the
        postgres databases it attached, alive past the connection's close."""
        with self._streams_lock:
            self._closed = True
            streams = list(self._streams)
        for stream in streams:
            stream.end_at_close()
        self._interrupt_statements()
        try:
            # Every raw attach is DETACHed before the close: the mssql extension keeps its pools
            # in a process-wide registry that only a DETACH empties, so a close alone leaves the
            # pool's sessions signed in to the server for the life of the process (R511-S6A).
            for raw_alias in sorted(self._raw_attached):
                self._on_instance(f"DETACH {ident(raw_alias)}")
                self._raw_attached.discard(raw_alias)
            for raw_alias in list(self._file_holders):
                self._let_file_go(raw_alias)
        finally:
            self._close_instance()

    def _interrupt_statements(self) -> None:
        """End every statement still running: the thread running it gets DuckDB's interrupt."""
        with self._cursors_lock:
            for cur in self._cursors:
                cur.interrupt()

    def _close_instance(self) -> None:
        """Close the connection, and the database instance with it. DuckDB refuses while a cursor
        of the connection is in a call on another thread (a statement the shutdown cancelled and
        stopped waiting for), and the refused close leaves the instance open, with the pools of
        the postgres databases it attached, after that call has ended. The statements are
        interrupted and the close made again as their calls return; a call that has not returned
        within :data:`_CLOSE_WAIT_S` fails the close by DuckDB's own error."""
        deadline = time.monotonic() + _CLOSE_WAIT_S
        while True:
            try:
                # The Rust driver's connections first: one still lent holds the instance open.
                if self._driver is not None and self._driver.close():
                    raise duckdb.ResourceInUseException(
                        "a statement of the engine's Rust driver is still running"
                    )
                self._con.close()
                return
            except duckdb.ResourceInUseException:
                if time.monotonic() >= deadline:
                    raise
            self._interrupt_statements()
            time.sleep(_CLOSE_RETRY_S)
