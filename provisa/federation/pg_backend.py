# Copyright (c) 2026 Kenneth Stott
# Canary: 638baac1-9f2b-4a54-8232-aeca384b61c6
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""PgBackend — the PostgreSQL engine's in-process terminal. All lifecycle lives in NativeEngineBackend;
this subclass supplies the PgFederationRuntime and the psycopg driver error type."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, Any

import psycopg2
import psycopg2.errors

from provisa.core.read_refusal import ReadRefused
from provisa.executor.session import PsycopgSession
from provisa.federation.native_backend import NativeEngineBackend
from provisa.federation.pg_runtime import PgFederationRuntime
from provisa.transpiler.server_functions import postgres_defines

if TYPE_CHECKING:
    import sqlglot.expressions as exp

    from provisa.federation.placed_rows import PlacedRows
    from provisa.transpiler.bind_style import BoundStatement

_log = logging.getLogger(__name__)


class TryCastNeedsPostgres16(ReadRefused):  # REQ-778
    """toInteger, toFloat or toBoolean of a value that may not convert, on a PostgreSQL engine
    older than 16: it has no ``pg_input_is_valid``, which the null-on-failure cast is written by."""

    code = "cypher.try_cast_needs_postgres_16"

    def __init__(self) -> None:
        super().__init__(
            "toInteger, toFloat and toBoolean of a value that may not convert need PostgreSQL 16 "
            "or later on this engine"
        )
        self.params = {}


def _database_of(dsn: str) -> tuple[str, str, int, str | None]:
    """What names one PostgreSQL database in ``dsn``: its server and name, whatever the driver,
    role or password. Another store kind never equals one."""
    from sqlalchemy import make_url

    url = make_url(dsn)
    return (
        url.get_backend_name(),
        (url.host or "").lower(),
        url.port or 5432,
        url.database,
    )


class PgBackend(NativeEngineBackend):
    """Every registered source ATTACHes (via FDW) into ONE PostgreSQL connection; governed physical
    SQL runs against it. The engine runs on the configured ``federation_engine_url`` Postgres, else the
    platform database (its declared default store)."""

    reads_other_regions = True  # REQ-1922: postgres_fdw import from that region's store

    # UnreachableSource must stay in this tuple (base default in NativeEngineBackend) — REQ-841/REQ-947:
    # a leftover source of an unreachable type must be skipped here, not raised uncaught into an
    # unrelated later query's attach pass (see duckdb_backend.py for the observed failure mode).
    _attach_errors = (psycopg2.Error, KeyError, *NativeEngineBackend._attach_errors)

    #: REQ-913: the runtime takes each statement as written from its lowered tree, and writes
    #: it again from the tree for psycopg2's binding and for its describe and COPY wrappers.
    runtime_reads_tree = True

    _cache_session = PsycopgSession

    #: REQ-1195: Postgres writes a result file in CSV (``COPY ... TO STDOUT``).
    local_result_formats = frozenset({"csv"})

    def refusal_of(self, exc: Exception) -> ReadRefused | None:
        """REQ-778: a null-on-failure cast is written ``pg_input_is_valid`` for PostgreSQL
        (``transpile.postgres_try_casts``), which a server older than 16 does not have."""
        if isinstance(exc, psycopg2.errors.UndefinedFunction) and "pg_input_is_valid" in str(exc):
            return TryCastNeedsPostgres16()
        return None

    def _driver_errors(
        self,
    ) -> tuple[tuple[type[BaseException], ...], tuple[type[BaseException], ...]]:
        """REQ-778: psycopg2's own (PEP 249), and psycopg's, which a read lent a connection runs
        on (:meth:`lent_read`)."""
        import psycopg

        from provisa.federation.dbapi_errors import dbapi_errors

        (connection, query), (lent_connection, lent_query) = (
            dbapi_errors(psycopg2),
            dbapi_errors(psycopg),
        )
        return (*connection, *lent_connection), (*query, *lent_query)

    def names_its_store(self, state: Any, catalog: str) -> bool:
        """The engine's own database, which holds its store's schemas; each source has a catalog
        of its own beside it."""
        return catalog == self.cache_catalog(state)

    keeps_reads = True  # REQ-2404: lent_read

    def lends(self, state: Any, statement: BoundStatement, *, streamed: bool = False) -> bool:
        """REQ-2404: whether ``statement`` is read on a connection the engine's read pool lends,
        as a direct PostgreSQL read is (``PgFederationRuntime.lends``)."""
        return self._runtime_for(state).lends(statement, streamed=streamed)

    def names_its_databases(self, state: Any, statement: BoundStatement) -> bool:
        """REQ-2404: ``PgFederationRuntime.names_its_databases``."""
        return self._runtime_for(state).names_its_databases(statement)

    def defines(self, state: Any, tree: exp.Expr) -> bool:
        """REQ-2404: whether PostgreSQL, Provisa or an extension it creates defines all ``tree``
        calls."""
        del state
        return postgres_defines(tree)

    def lent_read(self, state: Any, statement: BoundStatement) -> Any:
        """REQ-2404: ``statement`` (one :meth:`lends`) read as a direct PostgreSQL read is, each
        table it reads attached first, as for every read (``_reading``)."""
        return self._reading(state, statement).lent_read(statement)

    lends_reads = True  # REQ-2404: of this pool

    def lent_pool(self, state: Any) -> Any:
        """REQ-2404: the pool whose lender lends the compiled adapter the connections of a kept
        read on this engine (``PgFederationRuntime.lent_pool``)."""
        return self._runtime_for(state).lent_pool()

    def write_result_file(
        self, state: Any, statement: BoundStatement, output_format: str, path: str
    ) -> int:
        """REQ-1195: Postgres runs the statement and its CSV result is streamed into ``path``."""
        from provisa.federation import result_sink

        result_sink.require_format(self.engine.name, output_format, self.local_result_formats)
        return self._reading(state, statement).write_result_csv(statement, path)

    def require_readable_store(self, store_dsn: str) -> None:
        """Every statement runs in the engine's one database and PostgreSQL has no cross-database
        query, so a store anywhere else is written and never read. The database a built runtime
        holds decides; before that, the one it will connect to."""
        from provisa.federation.engine import StoreOutsideEngineDatabase

        runs_in = (
            self._runtime._engine_dsn
            if self._runtime is not None
            else self.engine.default_materialize_store()
        )
        if runs_in is not None and _database_of(runs_in) != _database_of(store_dsn):
            raise StoreOutsideEngineDatabase(self.engine.name, runs_in, store_dsn)

    def replica_engine(
        self, state: Any, source: Any, table: Any, *, address: Any, args: Any
    ) -> Any:
        """A full-refresh replica of a table this engine reaches through postgres_fdw is copied
        by the engine itself, as one statement; any other is streamed into the store."""
        from provisa.core.change_signal import REPLACE, select_landing_shape
        from provisa.federation.replica_parties import PgStatementCopy
        from provisa.core.landing_filter import predicate as landing_predicate
        from provisa.transpiler.native_json import source_projection

        from provisa.federation.commit_time import SOURCE_COMMITTED_AT

        if select_landing_shape(args.change_signal, args.watermark_column) != REPLACE or any(
            name == SOURCE_COMMITTED_AT for name, _type in args.columns
        ):
            # REQ-1163: a table carrying its commit time is streamed -- its foreign table here
            # cannot see the source row's xmin.
            return super().replica_engine(state, source, table, address=address, args=args)
        merged = self._merged_source(source, table.schema_name, table.table_name)
        merged.catalog = state.source_catalogs[source.id]  # REQ-1266/1529: what it attaches under
        if "server_ddl_for_copy" not in self._runtime_for(state)._engine.resolve(merged).details:
            return super().replica_engine(state, source, table, address=address, args=args)
        return PgStatementCopy(
            self,
            state,
            merged,
            address=address,
            columns=args.columns,
            # REQ-1965: a natively array/struct/map column is copied as PostgreSQL's own JSON;
            # REQ-2171: a subtyped one in its own form.
            projection=source_projection(table.columns, "postgres"),
            where=landing_predicate(table),  # REQ-2062
        )

    def replica_target(self, state: Any, *, address: Any, args: Any, engine: Any) -> Any:
        """A replica in this engine's own PostgreSQL database: the one PostgreSQL write face
        (the held COPY), which also takes the engine's own statement-level copy."""
        from provisa.federation.data_replicator import EngineRun
        from provisa.federation.replica_parties import store_target

        return store_target(
            "postgresql",
            self._runtime_for(state)._engine_dsn,
            address=address,
            columns=args.columns,
            engine_writes_store=EngineRun.STATEMENT in engine.caps.runs,
            native_vectors=True,  # REQ-424: the engine reads its replicas in its own database
        )

    def session_rows(self, state: Any) -> Any:
        """REQ-2176: a session's tables are in this engine's own database, written there in
        place."""
        from provisa.federation.session_rows import SqlAlchemySessionRows

        return SqlAlchemySessionRows(self._runtime_for(state)._engine_dsn)

    async def place_rows(
        self, state: Any, runtime: Any, placed: Sequence[PlacedRows], *, reason: str
    ) -> None:
        """One transaction in this engine's own database."""
        del runtime, reason
        from provisa.federation.placed_rows import commit_in_store

        await asyncio.to_thread(commit_in_store, self._runtime_for(state)._engine_dsn, placed)

    def store_commit(self, state: Any) -> Callable[[Sequence[exp.Expr]], None]:
        """One transaction in this engine's own database."""
        from provisa.federation.placed_rows import commit_in_store

        dsn = self._runtime_for(state)._engine_dsn
        return lambda statements: commit_in_store(dsn, (), statements)

    def replica_indexer(self, state: Any, *, address: Any) -> Any:
        """REQ-2015: a replica in this engine's own database is indexed there, and read through
        its indexes."""
        from provisa.federation.replica_target import PostgresIndexer

        return PostgresIndexer(
            self._runtime_for(state)._engine_dsn, schema=address.schema, table=address.table
        )

    def indexes_replica_vectors(self, state: Any) -> bool:
        """REQ-424: the engine reads its replicas in its own database, through their indexes."""
        del state
        return True

    @property
    def computes_fakes(self) -> bool:  # type: ignore[override]
        """REQ-1494: the engine's Postgres holds the fake functions (PL/Python), proven when its
        runtime came up; until then, and where it cannot, faked reads are refused by name."""
        runtime = getattr(self, "_runtime", None)
        return runtime is not None and runtime.computes_fakes

    @property
    def matches_fuzzy(self) -> bool:  # type: ignore[override]
        """REQ-2281: the engine's Postgres holds fuzzystrmatch, proven when its runtime came up;
        until then, and where it cannot, a fuzzy entity's refresh is refused by name."""
        runtime = getattr(self, "_runtime", None)
        return runtime is not None and runtime.matches_fuzzy

    @property
    def holds_vectors(self) -> bool:  # type: ignore[override]
        """REQ-2282: the engine's Postgres holds pgvector, proven when its runtime came up."""
        runtime = getattr(self, "_runtime", None)
        return runtime is not None and runtime.holds_vectors

    def lower_physical(self, pg: str | exp.Expr, *, generated: bool) -> exp.Expr:  # REQ-902
        """Postgres physical tree, its JSON_OBJECT colon syntax collapsed into flat
        json_build_object so nested-relationship queries survive pg_duckdb's transparent DuckDB
        execution path (REQ-902). json_build_object is valid in plain Postgres too, so this is
        unconditional for the pg engine."""
        from provisa.transpiler import date_bounds
        from provisa.transpiler.transpile import lowered

        tree = lowered(
            pg,
            self.dialect,
            generated=generated,
            engine_kind=self.engine_kind,
            json_build_object=True,
        )
        # Issue #430: a column's bound of a midnight date ± interval as its typed date, which
        # pg_clickhouse pushes as a date (PostgreSQL's folded timestamp is pushed as text).
        return date_bounds.folded(tree)

    def _new_runtime(self) -> Any:
        dsn = self.engine.default_materialize_store()
        if dsn is None:
            raise RuntimeError(
                "pg engine requires a Postgres URL (federation_engine_url) or a platform database"
            )
        return PgFederationRuntime(engine_dsn=dsn)
