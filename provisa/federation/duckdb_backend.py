# Copyright (c) 2026 Kenneth Stott
# Canary: 3a18df89-1f37-40d5-a1f0-12f184f5f305
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""DuckDBBackend — the DuckDB engine's in-process terminal. All lifecycle (persistent runtime, source
attach, execution, materialization-store cache terminal) lives in NativeEngineBackend; this subclass
supplies only the DuckDB runtime and the DuckDB driver error type."""

from __future__ import annotations

import asyncio

from typing import TYPE_CHECKING, Any

import threading

import duckdb

from provisa.core import engine_memory

from provisa.federation.duckdb_runtime import DuckDBFederationRuntime, ReservedCatalog
from provisa.federation.native_backend import NativeEngineBackend
from provisa.security.source_errors import source_errors

if TYPE_CHECKING:
    from collections.abc import Sequence

    import sqlglot.expressions as exp

    from provisa.transpiler.bind_style import BoundStatement


class DuckDBBackend(NativeEngineBackend):
    """Every registered table ATTACHes into ONE persistent DuckDBFederationRuntime (postgres/sqlite/
    csv/parquet in place; non-attachable remote sources LAND into the materialization store). Governed
    physical SQL — already transpiled to the DuckDB dialect by transpile_physical — runs against its
    connection, whose catalog-physical views resolve the names the compiler emits."""

    reads_other_regions = True  # REQ-1922: ATTACH of that region's store

    # UnreachableSource must stay in this tuple (base default in NativeEngineBackend) — REQ-841/REQ-947:
    # a leftover source of an unreachable type (e.g. a connector-only source left registered after a
    # Trino-bound test rebinds the engine back to DuckDB) must be skipped here, not raised uncaught into
    # an unrelated later query's attach pass (observed: UnreachableSource("duckdb", "pinot") propagating
    # out of _attach_registered() into a 400 on an unrelated /data/sql request).
    # ReservedCatalog: a source named under the control plane's catalog (a name computed for another
    # engine, e.g. Trino's materialize-store catalog) is refused per table, never attached over it.
    _attach_errors = (duckdb.Error, KeyError, ReservedCatalog, *NativeEngineBackend._attach_errors)

    # The runtime connection is a duckdb connection: values bind at ``?``.
    _cache_bind_placeholder = "?"

    # REQ-913: the runtime reads each statement's lowered tree and runs its one render.
    runtime_reads_tree = True

    computes_fakes = True  # REQ-1494: provisa.fakes.duckdb_functions, registered in-process

    def _driver_errors(
        self,
    ) -> tuple[tuple[type[BaseException], ...], tuple[type[BaseException], ...]]:
        """REQ-778: an attached source the engine cannot reach is an IOException
        (OperationalError); a value it cannot convert, a name it does not know, are its others.
        duckdb has no InterfaceError of PEP 249's."""
        return (
            (duckdb.OperationalError,),
            (
                duckdb.DataError,
                duckdb.ProgrammingError,
                duckdb.IntegrityError,
                duckdb.NotSupportedError,
            ),
        )

    @property
    def landed_signals(self) -> frozenset[str]:
        """REQ-862: the traces this process lands as Parquet (observability.native_traces), read
        at otel.signals.traces as Trino reads its Iceberg table."""
        return frozenset({"traces"})

    def replica_target(self, state: Any, *, address: Any, args: Any, engine: Any) -> Any:
        """A replica in the embedded DuckDB store file is written through the store broker; a
        replica in any other store by that store's own write face."""
        runtime = self._runtime_for(state)
        if not runtime._store_is_duckdb():
            return super().replica_target(state, address=address, args=args, engine=engine)
        from provisa.federation.replica_target import DuckDBStoreTarget

        runtime.ensure_materialize_attached()  # resolves the store broker (REQ-1901)
        return DuckDBStoreTarget(
            runtime._store_broker, schema=address.schema, table=address.table, columns=args.columns
        )

    async def after_replica_swap(self, state: Any) -> None:
        """A table landed in a server store came over that store's own connection, and is read
        through this runtime's ATTACH, whose cached catalog may not hold its schema yet: a
        session's schema, dropped and made again, is the one every statement then reads
        (REQ-2176)."""
        del state
        runtime = self._store_runtime()
        runtime.ensure_materialize_attached()
        await asyncio.to_thread(runtime._see_store_writes)

    def session_rows(self, state: Any) -> Any:
        """REQ-2176: a session's tables in the embedded DuckDB store are written in place through
        the store broker; in any other store, as that store writes them."""
        runtime = self._runtime_for(state)
        if not runtime._store_is_duckdb():
            return self._materialize_store_rows()
        from provisa.federation.session_rows import DuckDBSessionRows

        runtime.ensure_materialize_attached()  # resolves the store broker (REQ-1901)
        return DuckDBSessionRows(runtime._store_broker)

    def replica_indexer(self, state: Any, *, address: Any) -> Any:
        """REQ-2015: a replica in the embedded DuckDB store file is indexed through the store
        broker; one in any other store by that store's own way."""
        runtime = self._runtime_for(state)
        if not runtime._store_is_duckdb():
            return super().replica_indexer(state, address=address)
        from provisa.federation.replica_target import DuckDBStoreIndexer

        runtime.ensure_materialize_attached()  # resolves the store broker (REQ-1901)
        return DuckDBStoreIndexer(runtime._store_broker, schema=address.schema, table=address.table)

    def indexes_replica_vectors(self, state: Any) -> bool:
        """REQ-424: a replica in the embedded DuckDB store is read through this engine's own
        copy of it, which indexes its vectors (``_index_replica_vectors``); a replica in any
        other store (MotherDuck's too, read in place) is read through that store's connector."""
        return self._runtime_for(state)._store_is_file()

    result_formats = frozenset({"parquet"})

    def ctas_redirect(
        self,
        state: Any,
        physical: exp.Expr,
        output_format: str,
        values: Sequence[object],  # object-ok: the statement's bound values
    ) -> dict:
        """REQ-1194: DuckDB runs the statement and writes its result to the results bucket
        itself (``COPY (query) TO 's3://...'`` through httpfs)."""
        from provisa.executor import redirect
        from provisa.federation import result_sink

        result_sink.require_format(self.engine.name, output_format, self.result_formats)
        config = redirect.RedirectConfig.from_env()
        redirect.ensure_results_bucket_sync(config)
        target = result_sink.new_target(config)
        copy = self.bound_physical(
            physical, values, wrap=lambda t: result_sink.duckdb_copy(t, target)
        )
        rows = self._reading(state, copy).write_result(
            copy, secret_sql=result_sink.duckdb_secret(config)
        )
        return {"s3_prefix": target.s3_prefix, "row_count": rows}

    #: REQ-1195: the formats DuckDB writes a result file in (``result_sink.DUCKDB_FILE_FORMATS``).
    local_result_formats = frozenset({"parquet", "csv", "ndjson", "json"})

    def write_result_file(
        self, state: Any, statement: BoundStatement, output_format: str, path: str
    ) -> int:
        """REQ-1195: DuckDB runs the statement and writes its result to ``path``, a file in the
        org's folder on this host (``COPY (query) TO '<path>'``)."""
        from provisa.federation import result_sink

        result_sink.require_format(self.engine.name, output_format, self.local_result_formats)
        fmt = output_format.lower()
        copy = statement.wrapped(lambda t: result_sink.duckdb_copy_file(t, path, fmt))
        return self._reading(state, copy).write_result(copy, secret_sql=None)

    def statement(self, pg_sql: str) -> exp.Expr:
        """``pg_sql`` as DuckDB's lowering reads it (``transpile.DuckDBInput``)."""
        from provisa.transpiler.transpile import duckdb_statement

        return duckdb_statement(pg_sql)

    def lower_physical(self, pg: str | exp.Expr, *, generated: bool) -> exp.Expr:
        """DuckDB physical tree, the JSON array aggregate the compiler emits for one-to-many
        relationships rewritten: SQLGlot writes Postgres json_agg as JSON_ARRAYAGG, which DuckDB
        does not register — its spelling is json_group_array. A statement given as text is lowered
        once and kept (``transpile.duckdb_lowered``). ``generated``: see
        ``transpiler.transpile``."""
        from provisa.transpiler.transpile import duckdb_lowered

        return duckdb_lowered(pg, generated=generated)

    def render_physical(self, tree: exp.Expr) -> str:
        """The DuckDB tree :meth:`lower_physical` lowers, written in DuckDB's SQL: the one render."""
        from provisa.transpiler.transpile import written

        return written(tree, "duckdb")

    def exact_reads(self, state: Any, physical: exp.Expr) -> exp.Expr:
        """REQ-2167: a PostgreSQL numeric registered from an unsized one is read exactly, cast at
        its source -- DuckDB's PostgreSQL reader would take it as a double (``exact_numeric``)."""
        from provisa.federation.exact_numeric import exact_numeric_reads, wide_tables_of_build

        wide = wide_tables_of_build(state)
        if not wide:
            return physical
        return exact_numeric_reads(physical, wide, self._runtime_for(state).remote_table)

    def _new_runtime(self) -> Any:
        # REQ-1922: the runtime lands in this engine's store — the one an org lane pins on it.
        return DuckDBFederationRuntime(store_engine=self.engine)


class LocalEvaluationFailed(RuntimeError):
    """A statement evaluated in-process over a batch (:func:`evaluate_over_arrow`) failed; the
    message is DuckDB's first line, without a value of a row (REQ-2087)."""


def evaluate_over_arrow(sql: str, relation: str, data: Any) -> Any:
    """Run DuckDB-dialect ``sql`` over the Arrow table ``data`` bound as ``relation``, on a private
    in-memory connection, and return the result as an Arrow table — a statement over rows already
    in this process (REQ-1921/1922: a region's admission of rows it fetched by key), never a read
    of any store or source."""
    con = engine_memory.connect()
    try:
        con.register(relation, data)
        with source_errors():
            return con.execute(sql).to_arrow_table()
    except duckdb.Error as exc:
        raise LocalEvaluationFailed(str(exc).splitlines()[0]) from exc
    finally:
        con.close()


_PARSER = threading.local()


def parses(sql: str) -> bool:
    """Whether DuckDB's parser (PostgreSQL's grammar) reads ``sql``: a syntax check that runs
    nothing. A clause its grammar holds and DuckDB has no statement for (``TRUNCATE ... CASCADE``)
    is not read. One connection per thread, kept for the thread's later checks."""
    conn = getattr(_PARSER, "conn", None)
    if conn is None:
        conn = _PARSER.conn = engine_memory.connect()
    try:
        conn.extract_statements(sql)
    except (duckdb.ParserException, duckdb.NotImplementedException):
        return False
    return True


def local_catalog_connection() -> duckdb.DuckDBPyConnection:
    """Private in-memory DuckDB connection for pgwire's pg_catalog emulation (REQ-127,
    REQ-128, REQ-363). Independent of any federated engine's dialect — this connection
    only ever serves synthetic catalog tables, never physical source data."""
    db = engine_memory.connect()
    db.execute("CREATE MACRO pg_backend_pid() AS 0")
    db.execute("CREATE MACRO age(x) AS 0")
    db.execute("CREATE MACRO quote_ident(x) AS '\"' || replace(x, '\"', '\"\"') || '\"'")
    db.execute("""CREATE MACRO pg_available_extensions() AS TABLE
        SELECT CAST(NULL AS VARCHAR) AS name, CAST(NULL AS VARCHAR) AS default_version,
               CAST(NULL AS VARCHAR) AS installed_version, CAST(NULL AS VARCHAR) AS comment
        LIMIT 0""")
    db.execute("""CREATE MACRO pg_available_extension_versions() AS TABLE
        SELECT CAST(NULL AS VARCHAR) AS name, CAST(NULL AS VARCHAR) AS version,
               FALSE AS installed, FALSE AS superuser, FALSE AS trusted,
               FALSE AS relocatable, CAST(NULL AS VARCHAR) AS schema,
               CAST(NULL AS VARCHAR[]) AS requires, CAST(NULL AS VARCHAR) AS comment
        LIMIT 0""")
    return db
