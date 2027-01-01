# Copyright (c) 2026 Kenneth Stott
# Canary: 2a9f5c73-8e1d-4b62-a70f-6c3e9d1a4b58
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Per-engine backend: the engine-specific implementation of the runtime seam (REQ-825, REQ-840).

``EngineRuntime`` (runtime.py) is engine-agnostic — it never branches on the engine name. Each
``FederationEngine`` instance carries a ``backend`` that implements the concrete terminal behavior
(execute, dialect, lifecycle, source registration, introspection, error mapping). The Trino
implementation (``TrinoBackend``) is the only backend that references Trino; native in-process
engines (duckdb/pg/clickhouse/sqlalchemy) use the default ``EngineBackend``. This is what keeps
every Trino reference inside the Trino engine's own instance and out of the generic seam.
"""

# complexity-gate: allow-ble=2 reason="introspection augmentation + cluster-health probe are best-effort: any driver/network failure keeps declared types / reports unhealthy, never crashes the seam"

from __future__ import annotations

from provisa.core.read_refusal import ReadRefused
from provisa.core.secrets import note_entered
from provisa.core.session_time_zone import carrying_zone
import asyncio
import logging
import re
from contextlib import contextmanager, nullcontext
from typing import TYPE_CHECKING, Any

from provisa.security import redaction
from provisa.transpiler.bind_style import DIALECT, BindStyle, BoundStatement

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Sequence

    import pyarrow as pa
    import sqlglot.expressions as exp

    from provisa.executor.result import QueryResult, ResultStream
    from provisa.executor.session import EngineSession, StoreBrokerSession
    from provisa.federation.engine import FederationEngine
    from provisa.federation.placed_rows import PlacedRows
    from provisa.federation.replica_address import ReplicaAddress

_log = logging.getLogger(__name__)


#: Where a driver's error names what it dialled: DuckDB's ``at "<conninfo>"``, and a password
#: wherever one is written. Source configuration, left out of what a reader is told.
_DIALLED = re.compile(r' at "[^"]*\bhost=[^"]*"')
_PASSWORD = re.compile(r"(?i)\b(password|pwd)\s*=\s*('(?:[^'\\]|\\.)*'|[^\s;,]+)")


class SourceNotAttached(RuntimeError):
    """A statement reads a table the engine could not attach: the table, its source and why, in
    place of the engine's own "table does not exist", which says none of them. ``moved_on``: the
    cause is the source's connection rows, which this worker reads again (``attach_connection``)."""

    def __init__(
        self, engine: str, source_id: str, table: str, cause: str, *, moved_on: bool = False
    ) -> None:
        self.source_id = source_id
        self.moved_on = moved_on
        self.table = table
        said = _DIALLED.sub("", _PASSWORD.sub(r"\1=...", cause)).strip()
        super().__init__(
            f"table {table!r} of source {source_id!r} could not be attached to the {engine} "
            f"engine: {said}"
        )


def names_read(tree: exp.Expr) -> set[tuple[str, str, str]]:
    """The (catalog, schema, table) of every table a lowered statement names."""
    import sqlglot.expressions as exp

    return {(t.catalog, t.db, t.name) for t in tree.find_all(exp.Table)}


def reads_table(named: set[tuple[str, str, str]], catalog: str, schema: str, table: str) -> bool:
    """Whether a statement that names ``named`` (:func:`names_read`) reads ``schema.table`` of the
    source whose catalog is ``catalog``."""
    from provisa.compiler.naming import live_view_schema

    # An engine whose SQL names no catalog reads a live view under the folded schema.
    folded = ("", live_view_schema(catalog, schema), table)
    return (catalog, schema, table) in named or folded in named


class RegionStoreUnreachable(RuntimeError):
    """Another region's replicas store could not be attached to read from (REQ-1922): the read
    is refused naming the table and its region (``HomeRegionUnavailable``)."""


class EngineReadsNoOtherRegion(RuntimeError):
    """An engine that cannot attach another region's replicas store (REQ-1922)."""

    code = "query.engine_reads_no_other_region"

    def __init__(self, engine: str, region: str) -> None:
        self.params = {"engine": engine, "region": region}
        super().__init__(
            f"the {engine} engine cannot read region {region!r}'s replicas store, so a table kept "
            "there cannot be read from this region on it"
        )


class EngineBackend:
    """Default backend for native in-process engines (duckdb/pg/clickhouse/sqlalchemy).

    A native engine has no external cluster, dynamic catalog, or watchdog, so the lifecycle hooks
    are no-ops. Introspection uses the engine's own native runtime (DuckDB/ClickHouse). The live
    ENGINE-terminal execution binding for native engines is separate feature work — ``execute``
    raises until an engine wires it, rather than silently falling back to another engine.
    """

    #: REQ-1922: whether this engine reads another region's replicas in place
    #: (``region_read_address``). The model's ``engine_kinds.REGION_READERS`` is held equal to it.
    reads_other_regions = False
    #: REQ-1494: whether the engine holds Provisa's fake functions (provisa_digest and the rest).
    #: A statement reading a faked column is refused, by the column's name, on one that does not.
    computes_fakes = False

    #: REQ-2404: whether the compiled adapter keeps the reads of a front it serves on this engine,
    #: run by the engine's own driver (:meth:`keeps`) or on a connection it lends (:meth:`lends`).
    keeps_reads = False
    #: REQ-2404: whether it keeps them on connections the engine lends (:meth:`lends`).
    lends_reads = False
    #: REQ-2281 MATCHING: whether the engine computes edit distance (``levenshtein``), which an
    #: entity's fuzzy candidates are scored by. An engine's SQL holds it as a built-in function;
    #: the PostgreSQL engine's only through fuzzystrmatch, proven when it comes up (``PgBackend``).
    matches_fuzzy = True
    #: REQ-2282: whether the engine is a PostgreSQL that holds pgvector, through which a text
    #: search's vectors are ranked; proven when it comes up (``PgBackend``).
    holds_vectors = False
    #: REQ-1448, REQ-2073, REQ-2403: whether the engine starts and stops apart from this process
    #: and loses its catalogs with it (``coordinator_start``): a read makes sure it serves first.
    starts_apart = False
    #: The dialect :attr:`dialect` looked up, once it has.
    _dialect: str | None = None

    def __init__(self, engine: FederationEngine) -> None:
        self.engine = engine
        # (source_id, table_name) -> why its replica could not be reconciled to the registered
        # shape. A replicated table in this state has no replica a read may be answered from, so
        # a read that names it raises this instead of reading it. Cleared when a reconcile
        # succeeds.
        self._unreconciled: dict[tuple[str, str], BaseException] = {}

    @property
    def unreconciled(self) -> dict[tuple[str, str], BaseException]:
        """(source_id, table_name) -> why its replica could not be reconciled (REQ-826). A read
        that names such a table is refused where its tables are addressed
        (``replica_address.addressed_replicas``) — per table: a sibling table of the same source
        is read as usual."""
        return self._unreconciled

    @property
    def engine_kind(self) -> str:
        """The product the engine runs on: its native store (the engine name when it has none).
        A product sharing another's dialect is still told apart by it (openGauss, REQ-2236)."""
        return self.engine.native_store or self.engine.name

    @property
    def dialect(self) -> str:
        """The physical SQL dialect the engine speaks (transpile target), from
        ``source_registry.engine_dialect`` over its native store (the engine name when it has
        none). An engine whose product has no sqlglot dialect is refused by name. Looked up once:
        the lookup loads sqlglot's dialect modules each time, on every statement's path."""
        if self._dialect is not None:
            return self._dialect
        from provisa.core.source_registry import engine_dialect

        store = self.engine_kind
        dialect = engine_dialect(store)
        if dialect is None:
            raise ValueError(
                f"federation engine {self.engine.name!r} (native store {store!r}) has no "
                "sqlglot dialect; its SQL cannot be transpiled"
            )
        self._dialect = dialect
        return dialect

    def statement(self, pg_sql: str) -> exp.Expr:
        """``pg_sql``, governed PostgreSQL-dialect SQL, as the tree :meth:`lower_physical` lowers
        (REQ-913): read as PostgreSQL. An engine whose lowering reads some call as its own form
        reads it so here (DuckDB's)."""
        import sqlglot

        # REQ-913: client-statement -- the statement as a caller of the engine seam holds it,
        # read once where it enters; every step after this reads and writes the tree.
        return sqlglot.parse_one(pg_sql, read="postgres")

    def lower_physical(self, pg: str | exp.Expr, *, generated: bool) -> exp.Expr:
        """Governed PostgreSQL-dialect SQL lowered to the engine's physical tree, ready for the one
        render (:meth:`render_physical`). Native engines take the plain lowering to their dialect;
        the Trino backend its own pipeline, headed by its routines' writer node. A tree ``pg``
        (:meth:`statement`) is this call's and is changed in place. ``generated``: see
        ``transpiler.transpile``."""
        from provisa.transpiler.transpile import lowered

        return lowered(pg, self.dialect, generated=generated, engine_kind=self.engine_kind)

    def lower_typed(self, pg: str | exp.Expr, column_types: Any, *, generated: bool) -> exp.Expr:
        """:meth:`lower_physical` for an engine whose dialect writes a construct by its operands'
        types (``typed_columns.TYPED_DIALECTS``: Db2, SAP HANA), handed the registered
        ``column_types`` of the tables ``pg`` reads (REQ-2236)."""
        from provisa.transpiler.transpile import lowered

        return lowered(
            pg,
            self.dialect,
            column_types=column_types,
            generated=generated,
            engine_kind=self.engine_kind,
        )

    def render_physical(self, tree: exp.Expr) -> str:
        """The engine's physical tree written in its dialect: the one render (REQ-913)."""
        from provisa.transpiler.transpile import written

        return written(tree, self.dialect)

    #: How the engine's driver takes a statement's values (REQ-913): a native runtime binds each
    #: parameter as its dialect writes it, the values a list. An engine whose driver takes them
    #: another way names its own style (ClickHouse, Snowflake, BigQuery, Databricks, Fabric and
    #: Synapse, a URL engine).
    bind_style: BindStyle = DIALECT

    def bound_physical(
        self,
        tree: exp.Expr,
        values: Sequence[object],  # object-ok: the statement's bound values
        *,
        wrap: Callable[[exp.Expr], exp.Expr] | None = None,
    ) -> BoundStatement:
        """The engine's physical tree written for its driver with ``values`` (``$1`` first), in
        the engine's :attr:`bind_style`, ``wrap`` (a ``bind_style`` tree wrapper) applied first:
        the one render with values (REQ-913). ``tree`` is not changed."""
        from provisa.transpiler.transpile import Lowered

        return Lowered(tree, self.dialect).bound(self.bind_style, values, wrap=wrap)

    def transpile_physical(self, pg_sql: str, *, generated: bool) -> str:
        """:meth:`lower_physical`, rendered: for a statement no read routes (an ops view written
        by hand). Callers reach the engine through ``EngineRuntime.transpile_physical``, which
        addresses what a statement reads first."""
        return self.render_physical(self.lower_physical(pg_sql, generated=generated))

    def exact_reads(self, state: Any, physical: exp.Expr) -> exp.Expr:
        """The physical tree with each read an engine would round at its source made exact there
        (REQ-2167), changed in place. An engine whose reads keep a source's values as they are
        changes nothing."""
        del state
        return physical

    @property
    def has_otel_catalog(self) -> bool:
        """Whether the engine exposes the ``otel`` telemetry catalog (``otel.signals.*``).

        ``otel`` is a Trino dynamic catalog — an Iceberg catalog over object storage with a JDBC
        metastore (core/trino_system_catalogs.py). A native engine has no such catalog: its
        telemetry lands in the dedicated ops store instead. Seeding the ops signals tables anyway
        put ``otel.signals.traces`` (and the rest) into every role's compilation context on the
        native tier, so an unlabeled Cypher ``MATCH (n)`` — which unions every label — and a plain
        ``SELECT * FROM ops.traces`` both compiled to a catalog the engine does not have and failed
        with ``Catalog "otel" does not exist``. Registration follows this flag."""
        return False

    @property
    def landed_signals(self) -> frozenset[str]:
        """The ops signal tables (``ops_schema.OPS_TABLES``) the engine reads at
        ``otel.signals.<table>``, which startup_seed registers under ``provisa-otel`` (REQ-862):
        every one on an engine with the ``otel`` catalog, the traces a native engine's own lane
        lands (``observability.native_traces``), none on an engine that reads neither."""
        return frozenset()

    # -- lifecycle -------------------------------------------------------------

    def is_connected(self, state: Any) -> bool:
        """Native engines run in-process — always connected once built."""
        return True

    def provision(self, state: Any, ops_views: list) -> None:
        """No external terminal to connect; telemetry lands in the dedicated ops store."""

    def connect_terminal(self, state: Any) -> None:  # REQ-1900
        """No external terminal to connect."""

    async def provision_infra(self, state: Any) -> None:
        """No Arrow-Flight proxy / results schema for a native engine, so nothing to do at boot.
        The redirect results bucket (REQ-171) is ensured by the first redirect that needs it
        (``redirect.ensure_results_bucket_sync``), not here."""
        del state

    async def reconcile_landed_tables(self, state: Any) -> list[tuple[str, str]]:
        """Schema-currency reconcile of MATERIALIZED landing tables (REQ-846/932). No-op on the base
        engine; NativeEngineBackend converges + attaches, TrinoBackend converges the store table the
        engine's source catalog already resolves."""
        del state
        return []

    async def refresh_landed_views(self, state: Any) -> None:  # REQ-1730
        """Optional post-reconcile hook: pick up schema/table changes ``reconcile_landed_tables``
        just wrote where the ENGINE's own catalog metadata is cached rather than live.

        No-op on the base engine and on DuckDB (its connection sees an ATTACHed catalog's state
        directly — nothing to refresh). Trino's ``provisa_admin`` catalog is a Postgres CONNECTOR
        with its own metadata cache, so a schema/table ``reconcile_landed_tables`` wrote by dialing
        Postgres directly (never through Trino) needs an explicit reload before Trino's own
        listing — and so the compiler's resolved ``catalog.schema.table`` reference — sees it."""
        del state

    def replica_address(
        self,
        state: Any,
        *,
        source_id: str,
        schema_name: str,
        table_name: str,
        region: str | None = None,
        for_region: str | None = None,
    ) -> ReplicaAddress:
        """Where the replica of a source table is written in this engine's store (REQ-1912): the
        replicas schema of the org and environment being served, under the one replica name. The
        same on every engine — no engine places a replica at its table's registered address.
        ``region`` names another region's replica: where that region wrote it (REQ-1922).
        ``for_region`` names the calling region whose replica of a homed table it is, in the home
        region's store (REQ-1921)."""
        from provisa.federation.replica_address import active_org_id, replica_address

        return replica_address(
            org_id=active_org_id(state),
            source_id=source_id,
            schema_name=schema_name,
            table_name=table_name,
            region=region,
            for_region=for_region,
        )

    def export_view_address(
        self, state: Any, *, source_id: str, schema_name: str, table_name: str
    ) -> ReplicaAddress:
        """Where a store that publishes a view of each replica for its catalog export puts the
        view of this table's replica (REQ-1912): the export schema of the org and environment
        being served. Never the table's registered address."""
        from provisa.federation.replica_address import active_org_id, export_view_address

        return export_view_address(
            org_id=active_org_id(state),
            source_id=source_id,
            schema_name=schema_name,
            table_name=table_name,
        )

    # -- replica builds (REQ-1915): this engine and its store as parties to a build ----------

    def require_readable_store(self, store_dsn: str) -> None:
        """Refuse a materialization store this engine could not read back, by name. Called by
        ``FederationEngine.materialize_store``, the door every write and read address comes
        through, which the boot passes. The base engine reads whatever store it is given through
        its own attach or connector; an engine confined to its own database overrides this."""
        del store_dsn

    def replica_engine(
        self, state: Any, source: Any, table: Any, *, address: ReplicaAddress, args: Any
    ) -> Any:
        """This engine's part in building the replica of ``table`` at ``address``: what it
        declares it can do and, where it can copy, the copy. The base engine copies nothing
        itself and reads the finished replica from its store."""
        del source, table, address, args
        from provisa.federation.replica_parties import StoreReadingEngine

        return StoreReadingEngine(self, state)

    def replica_target(self, state: Any, *, address: ReplicaAddress, args: Any, engine: Any) -> Any:
        """The write face of the replica at ``address`` in this engine's store, chosen by the
        store. ``engine`` is this engine's party to the build (``replica_engine``).

        The base engine's replicas are in its materialization store, reached by that store's
        DSN; the store's own kind (not the engine's) names the face. An engine that is its own
        store overrides this."""
        del state
        from sqlalchemy import make_url

        from provisa.federation.data_replicator import EngineRun
        from provisa.federation.replica_parties import store_target

        dsn = self.engine.materialize_store()
        return store_target(
            make_url(dsn).get_backend_name(),
            dsn,
            address=address,
            columns=args.columns,
            engine_writes_store=EngineRun.STATEMENT in engine.caps.runs,
            # REQ-424: this engine reads the store through its own connector, not the store's SQL.
            native_vectors=False,
        )

    def session_rows(self, state: Any) -> Any:
        """REQ-2176: how a session's temporary tables are written in place in this engine's store
        (:class:`provisa.federation.session_rows.SessionRows`), or None for a store with no such
        face. None here: a store that does not declare one has each session table landed again
        whole on every change (provisa.pgwire.temp_exec), as every replica is."""
        del state

    def _materialize_store_rows(self) -> Any:
        """The in-place face of this engine's materialization store, where its replicas and
        session tables land: a PostgreSQL store's own connection, None for any other."""
        from sqlalchemy import make_url

        from provisa.federation.session_rows import SqlAlchemySessionRows

        dsn = self.engine.materialize_store()
        if make_url(dsn).get_backend_name() != "postgresql":
            return None
        return SqlAlchemySessionRows(dsn)

    async def place_rows(
        self, state: Any, runtime: Any, placed: Sequence[PlacedRows], *, reason: str
    ) -> None:
        """Put ``placed`` in place in this engine's store in one step (``federation.placed_rows``):
        a reader is served the rows before them or those after, and a failure leaves the ones
        before. ``runtime`` is the :class:`EngineRuntime` a statement run by the engine goes
        through, as the system's own work for ``reason``.

        The base engine's store is its materialization store, a relational one: written there in
        one transaction on a connection to the store, since the engine commits each statement it
        writes through its own connector alone."""
        del state, runtime, reason
        from provisa.federation.placed_rows import commit_in_store

        await asyncio.to_thread(commit_in_store, self.engine.materialize_store(), placed)

    def store_commit(self, state: Any) -> Callable[[Sequence[exp.Expr]], None] | None:
        """What runs statements that read and write this engine's store alone in one transaction
        (blocking), or None for an engine that commits each statement alone."""
        del state
        return None

    async def write_store(
        self,
        state: Any,
        runtime: Any,
        statements: Sequence[exp.Expr],
        placed: Sequence[PlacedRows],
        *,
        reason: str,
    ) -> None:
        """Run ``statements`` (PostgreSQL trees that read and write this engine's store alone), then
        put ``placed`` in place (:meth:`place_rows`), as the system's own work for ``reason``. The
        base engine writes its store itself: each statement is one of its own."""
        del state
        from provisa.federation.execution_auth import run_as_system

        for statement in statements:
            # Off the event loop: one may hold a batch of rows (REQ-2404).
            physical = await asyncio.to_thread(runtime.engine_physical, statement)
            await run_as_system(runtime, physical, reason)
        if placed:
            await runtime.place_rows(placed, reason=reason)

    async def lays_out_placed_rows(self, state: Any, *, schema: str, table: str) -> bool:
        """Whether the standing table ``schema.table`` is laid out as :meth:`place_rows` replaces
        rows in it. True for a store that replaces them in any table."""
        del state, schema, table
        return True

    async def _merge_rows(self, runtime: Any, placed: Sequence[PlacedRows], *, reason: str) -> None:
        """:meth:`place_rows` on a warehouse whose unit is the statement: one ``MERGE`` a table,
        so each table's rows are replaced in one step of their own."""
        from provisa.federation.execution_auth import run_as_system

        for rows in placed:
            await run_as_system(runtime, runtime.engine_physical(rows.merge()), reason)

    def replica_indexer(self, state: Any, *, address: ReplicaAddress) -> Any:
        """How the replica at ``address`` gets its key and join indexes after it lands
        (REQ-2015), or None for a store that keeps no secondary index (a warehouse orders a
        table by its own clustering).

        The base engine's replicas are in its materialization store: a PostgreSQL store indexes
        them (Trino reading replicas in PostgreSQL reads them through those indexes)."""
        del state
        from sqlalchemy import make_url

        from provisa.federation.replica_target import PostgresIndexer

        dsn = self.engine.materialize_store()
        if make_url(dsn).get_backend_name() != "postgresql":
            return None
        return PostgresIndexer(dsn, schema=address.schema, table=address.table)

    def indexes_replica_vectors(self, state: Any) -> bool:
        """Whether this engine reads its replicas through its store's own SQL, so a top-k
        similarity search reads a replica's vector index (REQ-424). The base engine reads its
        store through a connector of its own: it computes every search exactly."""
        del state
        return False

    async def after_replica_swap(self, state: Any) -> None:
        """What this engine must do once a new replica stands in its store. Nothing for an
        engine that reads its store's tables as they are."""
        del state

    async def republish_replica(
        self, state: Any, *, source_id: str, schema_name: str, table_name: str
    ) -> None:
        """Make again what this engine's store publishes over a replica (``export_view_address``)
        once a build has given the replica other columns. Nothing for a store that publishes none."""
        del state, source_id, schema_name, table_name

    def replica_read_catalog(self, state: Any) -> str | None:
        """The catalog a statement names this engine's store by when it reads a replica, or None
        on an engine whose SQL has no catalog (the replicas schema is then addressed alone).

        A single-catalog engine (a warehouse) reads its store under that one catalog; any other
        reads it under the catalog its materialized views are read under."""
        if not self.engine.catalog_qualified:
            return None
        from provisa.federation.engine import fixed_catalog_for
        from provisa.federation.replica_address import active_org_id

        fixed = fixed_catalog_for(self.engine)
        if fixed:
            return fixed
        return self._store_catalog(state, active_org_id(state))

    def _store_catalog(self, state: Any, org_id: str) -> str:
        """The catalog this engine names its materialization store by: that of its MV target."""
        return self.materialize_store_target(state, org_id)[0]

    def region_read_address(
        self, state: Any, region: Any, schema: str, table: str
    ) -> tuple[str | None, str, str]:
        """Where a statement reads ``schema.table`` of another region's replicas store
        (REQ-1922): a name only — the read map is published without dialing any other region.
        ``attach_region_read`` makes it readable when a read finds that replica built.
        ``region`` is a ``region_stores.ForeignRegion``. An engine with no way to attach another
        store refuses, naming itself — it is never read live in its place."""
        del state, schema, table
        raise EngineReadsNoOtherRegion(self.engine.name, region.id)

    def attach_region_read(
        self, state: Any, region: Any, schema: str, table: str, build: object
    ) -> None:
        """Make ``schema.table`` of another region's replicas store readable at
        ``region_read_address`` (REQ-1922), for the build of it ``build`` identifies (a replica
        rebuilt with other columns is attached again). Called by a read that found the replica
        built there. Raises ``RegionStoreUnreachable`` when that store cannot be attached."""
        del state, schema, table, build
        raise EngineReadsNoOtherRegion(self.engine.name, region.id)

    def prepare_region_ops(self, state: Any) -> None:
        """Make the ops views over the bound org's region's own record and state readable under
        ``api.region_ops_views.CATALOG`` (REQ-1922), before a statement reads one. A native engine
        defines them in its attach walk (``DuckDBFederationRuntime.attach_region_ops``); an engine
        that defines them on demand overrides this."""
        del state

    def pending_lands(
        self,
        sources: list,
        *,
        is_stale: Any,
        replicated_of: Any = None,
        load_protected_of: Any = None,
        resident_of: Any = None,
        materialization_backend: str | None = None,
        freshness_subject_of: Any = None,
        now: float | None = None,
    ) -> list:
        """The residency prep steps a read of ``sources`` needs on this engine: one per source that
        federates MATERIALIZED here and that its staleness oracle (or REQ-860 gate, or REQ-1141
        first-load rule) says must land first. Pure — it reads no store. It is the decision
        the read backstop (``query_residency.ensure_resident``) acts on, and the one the query path asks before it reads any
        freshness state: with ``is_stale`` answering True for everything, an empty result means
        the engine reads every one of these sources in place and none of them ever lands."""
        from provisa.federation.plan import build_execution_plan

        return build_execution_plan(
            sources,
            self.engine,
            is_stale,
            replicated_of=replicated_of,
            load_protected_of=load_protected_of,
            resident_of=resident_of,
            materialization_backend=materialization_backend,
            freshness_subject_of=freshness_subject_of,
            now=now,
        ).prep

    async def land_source_table(
        self,
        state: Any,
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
        """Land a source's ``rows`` into the materialization store (the per-fire refresh write
        face). Base default writes through ``store_writer`` against the engine's own store DSN — the
        universal path every backend supports. A native engine whose store is embedded and shares a
        single connection (DuckDB, REQ-989) overrides this to write through that connection instead."""
        del state
        from provisa.federation import store_writer

        return await store_writer.land(
            self.engine.materialize_store(),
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

    @property
    def takes_arrow(self) -> bool:
        """Whether rows are appended to this engine's store as an Arrow batch or a bulk load
        (:meth:`append_arrow`, REQ-990). An engine that answers False is written through its SQL."""
        return False

    async def append_arrow(
        self,
        state: Any,
        *,
        schema: str,
        table: str,
        columns: Sequence[tuple[str, str]],
        batch: pa.RecordBatch,
    ) -> None:  # REQ-990, REQ-2404
        """Append ``batch`` to the standing store table ``schema.table``, no value of it written
        into a statement. ``columns``: its (name, IR type) pairs, in order."""
        raise NotImplementedError(f"the {self.engine.name} engine takes no Arrow batch")

    async def apply_cdc_events(
        self,
        state: Any,
        *,
        schema: str,
        table: str,
        columns: list[tuple[str, str]],
        pk_columns: list[str],
        events: list,
    ) -> dict[str, Any]:
        """Apply CDC change events (insert/update -> upsert by PK, delete -> tombstone) to a landed
        table (REQ-1733). Base default writes through ``store_writer``'s per-call connection against
        the engine's own store DSN — the universal path every backend supports. A native engine
        whose store is embedded and shares a single connection (DuckDB, REQ-989) overrides this to
        write through that connection instead, mirroring ``land_source_table``'s own dispatch."""
        del state
        from provisa.core.schema_create import create_schema
        from provisa.federation.materialize_exec import apply_cdc, build_table
        from provisa.federation.store_writer import store_connection

        tbl = build_table(schema, table, columns, tuple(pk_columns))
        async with store_connection(self.engine.materialize_store()) as conn:
            if schema:
                await create_schema(conn, schema)
            return await apply_cdc(conn, tbl, pk_columns, events, report_unchanged=True)

    async def apply_change_group(self, state: Any, group: list[Any]) -> None:
        """Apply the changes of several landed tables that belong together
        (``federation.change_group``), in the order given and in one transaction of the store's
        own connection. A store with no transaction across tables applies each table's change
        as it comes, in that order. A native engine whose store is embedded and shares a single
        connection (DuckDB) overrides this, as it does ``apply_cdc_events``."""
        del state
        from sqlalchemy import and_
        from sqlalchemy.schema import CreateTable

        from provisa.core.schema_create import create_schema
        from provisa.federation.materialize_exec import apply_cdc, build_table
        from provisa.federation.store_writer import store_connection

        async with store_connection(self.engine.materialize_store()) as conn:
            async with conn.transaction():
                for changes in group:
                    if changes.schema:
                        await create_schema(conn, changes.schema)
                    table = build_table(
                        changes.schema, changes.table, changes.columns, tuple(changes.pk_columns)
                    )
                    await conn.execute_core(CreateTable(table, if_not_exists=True))
                    for match in changes.delete_where:
                        await conn.execute_core(
                            table.delete().where(and_(*[table.c[k] == v for k, v in match.items()]))
                        )
                    await apply_cdc(conn, table, changes.pk_columns, changes.events)

    async def landed_table_exists(self, state: Any, *, schema: str, table: str) -> bool:
        """Whether ``schema.table`` has been landed (REQ-318). Base default: the materialization
        store's own catalog, through the store's connection -- where the base write face lands
        (``store_writer``). Absent is False; a catalog that cannot be read raises, never read as
        absent."""
        del state
        from provisa.federation import store_writer

        return await store_writer.table_exists(
            self.engine.materialize_store(), schema=schema, table=table
        )

    async def analyze_landed_table(
        self, state: Any, *, catalog: str | None, schema: str, table: str
    ) -> None:  # REQ-280, REQ-1688
        """Collect planner statistics on a table landed in the materialization store.

        Base default: through the store's OWN connection, in the store's dialect — the engine's
        attach is a read view and its ANALYZE is the engine's, not the store's (DuckDB implements
        ANALYZE as VACUUM and refuses it on an attached Postgres table). A store dialect with no
        statistics statement is skipped by name. ``catalog`` is the engine's attach name, which
        the Trino backend uses because there the engine IS the analyzer; it is None on an engine
        whose SQL has no catalog.
        """
        del state, catalog
        from provisa.federation import store_writer

        dsn = self.engine.materialize_store()
        async with store_writer.store_connection(dsn) as conn:
            dialect = conn.capabilities.dialect
            if dialect == "postgresql":
                await conn.execute(f'ANALYZE "{schema}"."{table}"')
            elif dialect in ("mysql", "mariadb"):
                await conn.execute(f"ANALYZE TABLE `{schema}`.`{table}`")
            else:
                _log.info(
                    "statistics for %s.%s skipped: store dialect %r collects none",
                    schema,
                    table,
                    dialect,
                )

    async def reconcile_mv_table(
        self,
        state: Any,
        *,
        schema: str,
        table: str,
        columns: list[tuple[str, str]],
        pk_columns: list[str] | None = None,
    ) -> str:
        """Converge an MV's OWN store table to its output ``columns`` (REQ-970). Base default writes
        through ``store_writer``; a native engine with an embedded single-connection store overrides
        this to converge through that connection instead."""
        del state
        from provisa.federation import store_writer

        return await store_writer.reconcile_table(
            self.engine.materialize_store(),
            schema=schema,
            table=table,
            columns=columns,
            pk_columns=pk_columns,
        )

    async def reconcile_mv_metadata(
        self, state: Any, *, schema: str, table: str, pk_columns: list[str] | None = None
    ) -> None:
        """Converge an MV store table's keys, descriptions and tags (REQ-1652/1654/1655). No-op on
        the base engine: its stores enforce constraints, where a FOREIGN KEY would refuse every
        REPLACE land. A native engine whose store holds informational constraints overrides this."""
        del state, schema, table, pk_columns

    def mv_store_broker(self, state: Any) -> Any:
        """A broker the MV refresh must write through instead of engine SQL (REQ-1901). The base
        engine writes its MV store table as engine SQL, so it has none; a native backend whose
        runtime holds an unattached embedded store overrides this."""
        del state
        return None

    async def persist_mv_table(
        self,
        state: Any,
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
        outcome (REQ-965). Base default writes through ``store_writer``; a native engine with an
        embedded single-connection store overrides this to write through that connection instead."""
        del state
        from provisa.federation import store_writer

        return await store_writer.persist_land(
            self.engine.materialize_store(),
            schema=schema,
            table=table,
            columns=columns,
            rows=rows,
            persist=persist,
            pk_columns=pk_columns,
            match_floor=match_floor,
        )

    async def watchdog(self, state: Any) -> None:
        """No external process to watch."""

    def coordinator_start(self, state: Any, *, fresh: bool = False) -> str:
        """Which start of the engine answers the terminal now; a change means the catalogs the
        terminal issued are gone. A native engine holds no catalogs apart from this process, so
        it has one start: ``""``."""
        return ""

    def answering_start(self, state: Any) -> str | None:  # REQ-1900
        """:meth:`coordinator_start` asked once, before the terminal is bound and without waiting:
        ``None`` when no start of the engine answers. A native engine is this process: ``""``."""
        return ""

    async def reload_catalog(self, state: Any, catalog: str, ops_views: list) -> dict:
        return {
            "success": False,
            "errors": [f"engine {self.engine.name!r} has no reloadable catalog"],
        }

    def classify_error(self, exc: Exception) -> str | None:
        return None

    def refusal_of(self, exc: Exception) -> ReadRefused | None:
        """What the engine cannot answer because of what it is, said by name (REQ-778): a
        refusal its error stands for, else None and the error is answered by its kind."""
        del exc
        return None

    # -- federation lifecycle (REQ-825) ----------------------------------------
    # The boot sequence drives every engine through the same lifecycle:
    #   write_config → configure_session → provision → provision_infra → (serve) → close
    # plus the ongoing watchdog. Each phase is engine-agnostic at the call site; an engine slots its
    # own behavior into a phase, and a phase it doesn't need is a no-op (never a name-branch caller).

    def write_config(self, state: Any, config_path: str) -> None:
        """Lifecycle: render the engine's cluster config from platform config (Trino jvm.config /
        config.properties). In-process engines have no external cluster to configure — no-op."""

    def configure_session(self, state: Any, server_cfg: dict) -> None:
        """Lifecycle: set engine session hints (e.g. Trino fault-tolerant execution) on ``state``.
        Native engines have no per-session cluster tuning — no-op."""

    def polling_provider(
        self, state: Any, catalog: str, schema: str, table: str, watermark_column: str
    ) -> Any:
        """A change-data polling provider for the engine, or ``None`` when the engine offers no
        catalog-polling transport (native engines poll their source directly instead). Return type is
        Any so a subclass (TrinoBackend) can return a concrete provider without an incompatible-override."""
        return None

    def bind_terminal(self, state: Any) -> None:
        """Lifecycle (REQ-1043/REQ-1244): resolve and store the terminal's connection parameters
        WITHOUT connecting, so a sleeping cluster (idle-stopped between sessions) is only woken by
        the first real query. In-process engines have no remote terminal to defer — no-op."""

    def open(self, state: Any) -> None:
        """Lifecycle: the start of a lifespan that serves on this engine. An engine with no
        terminal of its own has nothing to open; a native engine closed by an earlier lifespan in
        this process builds its runtime again from here on (``NativeEngineBackend.open``)."""

    def close(self, state: Any) -> None:
        """Lifecycle: tear down the engine terminal. An engine with none has nothing to close; a
        native engine closes its runtime (``NativeEngineBackend.close``)."""

    def register_kafka_catalog(self, state: Any, kafka_source: dict, catalog: str) -> None:
        """Register a Kafka source as an engine catalog. Native engines reach Kafka through their
        own connector (or not at all) — no-op."""

    def reseed_ops(self, state: Any, ops_views: list) -> None:
        """Idempotently re-seed the OTel ops store (self-heal if boot seeding raced). No-op for a
        native engine, whose telemetry lives in the dedicated ops store."""

    def cluster_diagnostics(self, state: Any) -> tuple[bool, int, int]:
        """Engine health for the admin system-health view: ``(connected, worker_count,
        active_workers)``. A native in-process engine has no worker cluster."""
        return (self.is_connected(state), 0, 0)

    #: The formats this engine writes to an object store itself (REQ-1194): a statement's
    #: result goes from the engine to the store and no row passes through Provisa. Empty: the
    #: engine has no such write, and a result is delivered another way.
    result_formats: frozenset[str] = frozenset()

    def writes_results_now(self) -> bool:
        """Whether the deployment has given the engine what it writes results with. True for an
        engine that needs nothing beyond its connection and the results store's own keys."""
        return True

    def ctas_redirect(
        self,
        state: Any,
        physical: exp.Expr,
        output_format: str,
        values: Sequence[object],  # object-ok: the statement's bound values
    ) -> dict:
        """Run the physical statement with its bound values and have the engine write the result
        to the results object store: ``{s3_prefix, row_count}`` (REQ-1194). The statement is
        written around its tree at execute time (REQ-913). An engine declares the formats it
        writes in ``result_formats``; one that declares none has no such write."""
        raise NotImplementedError(
            f"engine {self.engine.name!r} does not write results to an object store"
        )

    #: The formats this engine writes a result in to a file on this host itself (REQ-1195): the
    #: local result sink, when no object store takes the result. Empty: the engine has no such
    #: write, and Provisa writes the file from the result's rows.
    local_result_formats: frozenset[str] = frozenset()

    def write_result_file(
        self, state: Any, statement: BoundStatement, output_format: str, path: str
    ) -> int:
        """Run the statement (written with its values) and have the engine write the result to
        ``path``, a file in the org's folder on this host; the rows written (REQ-1195). An engine
        declares the formats it writes in ``local_result_formats``."""
        raise NotImplementedError(f"engine {self.engine.name!r} does not write result files")

    # -- source lifecycle ------------------------------------------------------

    def register_source(
        self,
        state: Any,
        source: Any,
        resolved_password: str,
        catalog_name: str | None = None,
        *,
        made_at: int,
    ) -> None:
        """Native engines attach lazily at query time — nothing to provision here.

        ``catalog_name`` (REQ-1266) is the org-prefixed physical catalog name; native engines
        attach by source id at query time and ignore it (the ATTACH-alias namespacing lives in
        the native runtime), but the seam signature stays uniform across backends. ``made_at``
        (REQ-1914): the ``model`` stamp ``source`` was read no earlier than."""

    def drop_source(self, state: Any, source_id: str, catalog_name: str | None = None) -> None:
        """No dynamic catalog to drop."""

    def release_source(self, state: Any, source_id: str, catalog_name: str) -> None:
        """REQ-1914: remove the engine's attach of a source whose connection has changed. Nothing
        here: a Trino catalog is every worker's, and is made again from the changed rows by each
        worker that meets it made from older ones (``register_source``, ``attach_record``)."""

    def analyze(
        self, state: Any, source: Any, tables: list, catalog_name: str | None = None
    ) -> None:
        """Native engines gather statistics implicitly or not at all."""

    # -- connections -----------------------------------------------------------

    @contextmanager
    def isolated_sync(self, state: Any) -> Iterator[EngineSession | StoreBrokerSession]:
        """Native engines share the bound in-process connection. Yields an :class:`EngineSession`,
        never the raw physical-driver connection."""
        from provisa.executor.session import EngineSession

        yield EngineSession(state.engine_conn, dialect=self.dialect)

    def cache_catalog(self, state: Any) -> str | None:
        """Catalog the API-result cache lives in for THIS engine — the reference to its materialization
        store. Generic across every engine: it always resolves through ``_materialize_store_ref``."""
        return self._materialize_store_ref(state)

    def names_its_store(self, state: Any, catalog: str) -> bool:
        """Whether ``catalog``, which no registered source is read through, is the one this engine
        names its own store by, where an API source's kept copy is read. False on an engine whose
        store has a fixed name the pipeline knows (``mat_store``, ``provisa_admin``) or is a
        source's catalog too (a warehouse's one database)."""
        del state, catalog
        return False

    def materialize_store_target(self, state: Any, org_id: str) -> tuple[str, str]:
        """The (catalog, schema) an MV materializes into for THIS engine.

        An OWN-store engine (a Postgres store-engine, ``_materialize_store_ref`` → None) writes into
        its own catalog under the org-scoped MV-cache schema. A native engine that ATTACHES its store
        (DuckDB exposes it under the ``mat_store`` alias) overrides this to return the attached
        store's catalog + its store schema, so the MV target matches where source-landing actually
        writes — otherwise the refresh targets a catalog the engine has never heard of (the observed
        "Catalog with name postgresql does not exist" on a DuckDB deployment).
        """
        # REQ-1623: the environment's own cache schema, not the org's -- an MV refreshed in one
        # environment must not land in the schema another environment reads.
        from provisa.core.environments import active_org_schema

        return "postgresql", active_org_schema(org_id, "_mv_cache")

    def _materialize_store_ref(self, state: Any) -> str | None:
        """The catalog under which this engine references its materialization store (attaching it on
        first use). ``None`` means the engine materializes into its OWN persistent store — its source
        catalogs are already durable (a broad federator, or a store-engine). An engine whose source
        exposure is EPHEMERAL (DuckDB in-memory) overrides this to attach the store and return its
        catalog. A missing store is a hard error at attach time (never a fallback)."""
        return None

    # -- introspection ---------------------------------------------------------

    def introspect_by_catalog(
        self, state: Any, catalog: str, schema: str, table: str
    ) -> dict[str, str]:
        """Native engines have no live physical-catalog information_schema to read at compile time."""
        return {}

    @staticmethod
    def _merged_source(source: Any, schema_name: str, table_name: str) -> Any:
        """The connection-resolved view of a source the DuckDB runtime attaches from: every
        ``${env:..}``/``${secret:..}`` in the connection fields resolved, plus the table address."""
        from types import SimpleNamespace

        from provisa.core.secrets import resolve_secrets

        def _rs(v: Any) -> Any:
            return resolve_secrets(v) if isinstance(v, str) else v

        return SimpleNamespace(
            id=source.id,
            type=source.type,
            host=_rs(getattr(source, "host", None)),
            port=getattr(source, "port", None),
            # REQ-1693: the endpoint-style connectors (sharepoint's siteUrl, splunk's url) read
            # base_url and fall back to host. Omitting it here raised AttributeError inside the
            # connector, which surfaced as an empty Register Table schema list.
            base_url=_rs(getattr(source, "base_url", None)),
            database=_rs(getattr(source, "database", None)),
            username=_rs(getattr(source, "username", None)),
            password=_rs(getattr(source, "password", None)),
            path=_rs(getattr(source, "path", None)),
            federation_hints=getattr(source, "federation_hints", {}) or {},
            mapping=getattr(source, "mapping", {}) or {},
            # REQ-788: carry the source's file_glob table specs so an introspection- or
            # execution-time attach builds the file adapter's merged glob table (the endpoint is
            # built once per source and cached, so a merge that drops them poisons later reads).
            file_glob_tables=getattr(source, "file_glob_tables", []) or [],
            # REQ-1909: read directly by DuckDBPostgresConnector.details.
            max_live_concurrency=source.max_live_concurrency,
            pool_max=source.pool_max,  # REQ-1909: read directly by DuckDBPostgresConnector.details
            # REQ-1997: read by the sandbox check every attach passes (engine.resolve).
            download_from=source.download_from,
            schema_name=schema_name,
            table_name=table_name,
        )

    def _attaches_live(self, source: Any) -> bool:
        """Whether the native engine reads this source by ATTACHing it (so its database can be
        listed) rather than landing it from an adapter or direct driver.

        Deliberately excludes SCAN (csv/parquet/gsheets/iceberg/delta-style single-view scanners):
        each maps to exactly ONE view with no nested schema/table hierarchy to list — DuckDBRuntime's
        own _attached_alias already returns None for a "view_ddl" connector for this reason, so
        including SCAN here would reach the same `[]` by a longer path, not a real fix (see
        native_schemas's csv/parquet branch, REQ-1732, for the actual schema/table answer these
        types need)."""
        from provisa.federation.connector import Mechanism

        if self.engine.native_store is None:
            return False
        return self.engine.connector_for_source(source).mechanism in (
            Mechanism.ATTACH_RW,
            Mechanism.ATTACH_R,
        )

    def introspect_schemas(self, state: Any, source: Any) -> list[str] | None:
        """REQ-1673: the schemas of an ATTACH source's database, without a registered table — the
        DuckDB runtime attaches the raw source and reads its information_schema. ``None`` when this
        engine has no such seam (a federator lists through its own catalog SQL instead)."""
        if self.engine.native_store != "duckdb" or not self._attaches_live(source):
            return None
        return self._duckdb_introspect(
            source, "schemas", lambda rt, s: rt.introspect_schemas(s), schema_name="", table_name=""
        )

    def introspect_tables(self, state: Any, source: Any, schema_name: str) -> list[str] | None:
        """REQ-1673: the tables of one schema of an ATTACH source's database (see introspect_schemas)."""
        if self.engine.native_store != "duckdb" or not self._attaches_live(source):
            return None
        return self._duckdb_introspect(
            source,
            f"tables of {schema_name}",
            lambda rt, s: rt.introspect_tables(s, schema_name),
            schema_name=schema_name,
            table_name="",
        )

    def sample_attached(
        self, state: Any, source: Any, schema_name: str, table_name: str, read: Any
    ) -> list[tuple] | None:
        """REQ-2282: the rows ``read`` (the relation to its SELECT) takes of a table not registered
        yet: the DuckDB runtime attaches the source, or views its file, as it does to list the
        table's columns. ``None``: this engine has no such seam, or reads the source only by
        landing it. An unreadable source raises."""
        from provisa.federation.connector import Mechanism
        from provisa.federation.engine import UnreachableSource

        if self.engine.native_store != "duckdb":
            return None
        try:
            connector = self.engine.connector_for_source(source)
        except UnreachableSource:
            return None  # only its own reader reads it
        if connector.mechanism in (Mechanism.DIRECT, Mechanism.FETCH):
            return None
        from provisa.codesource.builtin import TABLE_WRITTEN_TYPES
        from provisa.federation.codehost_connectors import CodeHost

        source_type = getattr(source.type, "value", source.type)
        if isinstance(connector, CodeHost) and source_type in TABLE_WRITTEN_TYPES:
            # REQ-2489, REQ-2491: its code is written from its registered tables at the schema
            # build, so a table not registered yet has no attach: only its own reader reads it.
            return None
        from provisa.federation.duckdb_runtime import DuckDBFederationRuntime

        runtime = DuckDBFederationRuntime()
        try:
            return runtime.sample(self._merged_source(source, schema_name, table_name), read)
        finally:
            runtime.close()

    def _duckdb_introspect(
        self, source: Any, what: str, read: Any, *, schema_name: str, table_name: str
    ) -> list[str]:
        import duckdb

        from provisa.federation.duckdb_runtime import DuckDBFederationRuntime

        runtime = DuckDBFederationRuntime()
        try:
            return read(runtime, self._merged_source(source, schema_name, table_name))
        except duckdb.Error:
            # The engine cannot reach the source right now (extension install offline, source
            # down): the listing is empty and the cause is in the log, never a silent [].
            _log.warning("duckdb introspection of %s for %r failed", what, source.id, exc_info=True)
            return []
        finally:
            runtime.close()

    def introspect_columns(
        self, state: Any, source: Any, schema_name: str, table_name: str
    ) -> dict[str, str]:
        """Column types as the native engine reports them (DuckDB DESCRIBE / ClickHouse DESCRIBE).
        Returns ``{column_name: type_name}``; ``{}`` when the engine cannot introspect live."""
        # A native-store engine exposes a source by ATTACHing it, then DESCRIBEs the attached
        # relation. A non-attachable remote source (openapi/graphql_remote/grpc/NoSQL/…) instead
        # LANDs into the materialization store — there is nothing attached to DESCRIBE until its
        # rows are materialized on demand. Decide this ONCE here, engine-agnostically, so no engine
        # runtime has to: keep the config-declared column types rather than dispatching an attach
        # that would fail. (Pure federators like Trino never attach at introspect — they fall
        # through to the {} contract below and don't consult connector_for.)
        if self.engine.native_store is not None:
            from provisa.federation.connector import Mechanism

            if self.engine.connector_for_source(source).mechanism in (
                Mechanism.DIRECT,
                Mechanism.FETCH,
            ):
                return {}
        if self.engine.native_store == "duckdb":
            from provisa.federation.listing_attach import listing_runtime

            merged = self._merged_source(source, schema_name, table_name)
            import duckdb

            from provisa.file_source.files_glob import FileOutsideSourceGlob

            try:
                with listing_runtime() as runtime:
                    return runtime.introspect_columns(merged)
            except (duckdb.Error, FileOutsideSourceGlob):
                # Engine can't reach the source right now (e.g. offline extension install,
                # source down), or the table's stored file pattern is refused (REQ-788: the save
                # that puts it right is made through here): keep declared types. Introspection only augments — logged.
                _log.warning(
                    "duckdb introspection of %s.%s failed; keeping declared types",
                    schema_name,
                    table_name,
                    exc_info=True,
                )
                return {}
        if self.engine.native_store == "clickhouse":  # REQ-909 / REQ-912
            from types import SimpleNamespace

            from provisa.core.secrets import resolve_secrets

            # The ClickHouse ENGINE backend (server via clickhouse://, or embedded chdb via chdb://)
            # comes from the configured engine URL ($PROVISA_ENGINE_URL or the persisted config);
            # without it the engine cannot introspect live — keep declared types (seam contract).
            from provisa.federation.engine import configured_engine_url

            dsn = configured_engine_url()
            if not dsn:
                return {}

            def _rs(v: Any) -> Any:  # resolve ${env:..}/${secret:..} in connection strings
                return resolve_secrets(v) if isinstance(v, str) else v

            merged = SimpleNamespace(
                id=source.id,
                # REQ-1266/1529: what the engine keeps for the source is named after its catalog.
                catalog=state.source_catalogs[source.id],
                type=source.type,
                host=_rs(getattr(source, "host", None)),
                port=getattr(source, "port", None),
                # REQ-1914: part of the connection the engine's attach is marked with.
                base_url=_rs(getattr(source, "base_url", None)),
                mapping=getattr(source, "mapping", {}) or {},
                database=_rs(getattr(source, "database", None)),
                username=_rs(getattr(source, "username", None)),
                password=_rs(getattr(source, "password", None)),
                path=_rs(getattr(source, "path", None)),
                federation_hints=getattr(source, "federation_hints", {}),
                file_glob_tables=getattr(source, "file_glob_tables", []) or [],  # REQ-788
                max_live_concurrency=source.max_live_concurrency,  # REQ-1909
                download_from=source.download_from,  # REQ-1997: the sandbox check reads it
                schema_name=schema_name,
                table_name=table_name,
            )
            from provisa.federation.clickhouse_runtime import ClickHouseFederationRuntime

            runtime = ClickHouseFederationRuntime.from_url(dsn)
            try:
                return runtime.introspect_columns(merged)
            except Exception:
                # Engine can't reach the source right now (server down, private bucket, Mongo needs
                # a column list): keep declared types. Introspection only augments — logged.
                _log.warning(
                    "clickhouse introspection of %s.%s failed; keeping declared types",
                    schema_name,
                    table_name,
                    exc_info=True,
                )
                return {}
            finally:
                runtime.close()
        return {}

    # -- execution -------------------------------------------------------------

    def _serve_code_sources(self, state: Any, statement: BoundStatement) -> None:
        """REQ-2267: start again the sidecar of each dev-mode code source ``statement`` reads
        whose sidecar ended on its own. The engine's catalog of it stands, so nothing attaches the
        source again, and the read would find nothing listening. Blocks until each listens;
        :class:`SourceNotAttached`, naming why, for one that cannot be started."""
        from provisa.federation.codehost_connectors import ended_sidecars, restart_sidecar
        from provisa.federation.pgwire_replica import ServerNotServing

        down = ended_sidecars()
        if not down or statement.lowered is None:
            return
        named = names_read(statement.lowered)
        for row in state.tables:
            source_id, schema, table = row["source_id"], row["schema_name"], row["table_name"]
            if source_id not in down or not reads_table(
                named, state.source_catalogs[source_id], schema, table
            ):
                continue
            try:
                restart_sidecar(source_id)
            except ServerNotServing as exc:
                raise SourceNotAttached(
                    self.engine.name, source_id, f"{schema}.{table}", str(exc)
                ) from exc

    async def execute(
        self,
        state: Any,
        statement: BoundStatement,
        *,
        session_hints: dict[str, str] | None = None,
        fresh: bool = False,
        conn_kwargs: dict | None = None,
        span_attrs: dict[str, str] | None = None,
        extra_table_attrs: list[dict[str, str]] | None = None,
    ) -> QueryResult:
        raise NotImplementedError(
            f"live ENGINE-terminal execution for engine {self.engine.name!r} is not wired "
            "(native-runtime execution binding is separate feature work)"
        )

    def borrow_raw_pg_connection(self, state: Any) -> Any:
        """One pooled Postgres connection for pgwire's raw-DataRow passthrough (REQ-1863). An
        engine that is not Postgres has none: the passthrough does not apply to it."""
        from provisa.pgwire.pg_passthrough import PassthroughError

        del state
        raise PassthroughError(f"engine {self.engine.name!r} is not a Postgres connection pool")

    def execute_sync(
        self,
        state: Any,
        statement: BoundStatement,
        *,
        session_hints: dict[str, str] | None = None,
    ) -> ResultStream:
        raise NotImplementedError(
            f"live ENGINE-terminal execution for engine {self.engine.name!r} is not wired"
        )

    def lends(self, state: Any, statement: BoundStatement, *, streamed: bool = False) -> bool:
        """REQ-2404: whether ``statement`` is read on a connection lent as a direct PostgreSQL
        source's is (:meth:`lent_read`), which the compiled adapter can be lent too. Only
        PostgreSQL's engine lends one."""
        del state, statement, streamed
        return False

    def names_its_databases(self, state: Any, statement: BoundStatement) -> bool:
        """REQ-2404: whether ``statement`` (one :meth:`lends`) may call what the engine's database
        defines under a name of the engine's own, so is lent no connection. Waits for the engine."""
        raise NotImplementedError(f"engine {self.engine.name!r} lends no connection")

    def lent_read(self, state: Any, statement: BoundStatement) -> Any:
        """REQ-2404: ``statement`` (one :meth:`lends`) as a ``DirectResultStream``."""
        raise NotImplementedError(f"engine {self.engine.name!r} lends no connection")

    def lent_pool(self, state: Any) -> Any:
        """REQ-2404: the ``PostgreSQLDriver`` whose lender lends a read's connections."""
        raise NotImplementedError(f"engine {self.engine.name!r} lends no connection")

    def kept_line(self, state: Any) -> Any | None:
        """REQ-2404: what the compiled adapter's line of this engine is made for, when the
        engine's own driver runs the reads it keeps (:meth:`kept_read`); None where it does not.
        One object for as long as those runs are made alike: a new one, and the last no longer
        ``is_connected``, once they are not."""
        del state
        return None

    def keeps(self, state: Any, tree: exp.Expr) -> bool:
        """REQ-2404: whether the engine's driver runs a kept read of the lowered ``tree``: it
        has a :meth:`kept_line`, and nothing is refreshed for the statement before each read."""
        del state, tree
        return False

    def defines(self, state: Any, tree: exp.Expr) -> bool:
        """REQ-2404: whether all the lowered ``tree`` calls is the engine's own, or Provisa's. An
        engine that keeps no read answers for none."""
        del state, tree
        return False

    def kept_read(self, state: Any, statement: BoundStatement) -> ResultStream | None:
        """REQ-2404: ``statement`` (one the engine :meth:`keeps`) run for the compiled adapter on
        a thread of its line, as :meth:`execute_sync` runs it for a request. None when something
        is to be done for it first that takes a request of Python's."""
        raise NotImplementedError(f"engine {self.engine.name!r} runs no kept read itself")

    def describe_sync(self, state: Any, statement: BoundStatement) -> ResultStream | None:
        """Describe a statement's result shape without running it (REQ-589). ``None``: this
        engine has no describe-without-running (Trino, the Arrow warehouse engines — the pgwire
        Describe then runs the statement, as it did before)."""
        del state, statement
        return None

    # -- engine-specific transports (Arrow) ------------------------------------

    def execute_arrow(self, state: Any, statement: BoundStatement):
        raise NotImplementedError(
            f"engine {self.engine.name!r} does not implement an Arrow transport"
        )

    def execute_stream(self, state: Any, statement: BoundStatement):
        raise NotImplementedError(
            f"engine {self.engine.name!r} does not implement an Arrow stream transport"
        )

    def execute_read(self, state: Any, statement: BoundStatement, *, kept: bool) -> ResultStream:
        """The statement's answer, streamed: the engine's own Arrow batches with what reads rows
        from them, or rows, for an engine with no Arrow of its own. ``kept``: the response cache
        keeps it (``EngineRuntime.execute_engine_read``)."""
        raise NotImplementedError(
            f"engine {self.engine.name!r} does not implement an Arrow stream transport"
        )


class TrinoBackend(EngineBackend):
    """The Trino engine's backend — the ONE backend that references Trino. Delegates to the Trino
    implementation modules (trino_lifecycle / core.catalog / compiler.introspect / executor.trino)."""

    reads_other_regions = True  # REQ-1922: a catalog of that region's store
    computes_fakes = True  # REQ-1494: the provisa-functions plugin
    starts_apart = True  # REQ-1448, REQ-2073: the coordinator is a process of its own
    #: REQ-2073: the coordinator start the records of what was issued belong to; None before one
    #: is seen, and on a provisioned shard, whose new coordinator is told by ``provision``.
    _start_seen: str | None = None

    def __init__(self, engine: FederationEngine) -> None:
        super().__init__(engine)
        from provisa.federation.file_locks import ReadersWriterGate

        # REQ-1895: no catalog of this process moves (register_source, drop_source) while a
        # governed write of it runs (``execution_auth.write_held``).
        self._attach_gate = ReadersWriterGate()

    @property
    def takes_arrow(self) -> bool:
        """Trino itself takes rows only as SQL, but its store is written beside it, through the
        store's own connection (:meth:`land_source_table`): a PostgreSQL one takes a COPY."""
        from sqlalchemy import make_url

        return make_url(self.engine.materialize_store()).get_backend_name() == "postgresql"

    async def append_arrow(
        self,
        state: Any,
        *,
        schema: str,
        table: str,
        columns: Sequence[tuple[str, str]],
        batch: pa.RecordBatch,
    ) -> None:  # REQ-990, REQ-2404
        del state, columns
        from provisa.federation.replica_target import copy_batch

        await asyncio.to_thread(copy_batch, self.engine.materialize_store(), schema, table, batch)

    async def write_store(
        self,
        state: Any,
        runtime: Any,
        statements: Sequence[exp.Expr],
        placed: Sequence[PlacedRows],
        *,
        reason: str,
    ) -> None:
        """Written in the store, in one transaction on a connection to it: Trino's connector makes
        a merge of an UPDATE or DELETE it cannot send whole to the store, refuses one on a table
        with no primary key, and commits each statement alone. A table is made before it, by Trino:
        two transactions that each make one they share (two entities' of one domain) see no table
        of the other's, and the second to commit fails."""
        import sqlglot.expressions as exp

        from provisa.federation.placed_rows import commit_in_store

        made: list[exp.Expr] = []
        rest: list[exp.Expr] = []
        for statement in statements:
            plain = isinstance(statement, exp.Create) and statement.expression is None
            (made if plain else rest).append(statement)
        await super().write_store(state, runtime, made, (), reason=reason)
        await asyncio.to_thread(commit_in_store, self.engine.materialize_store(), placed, rest)

    def session_rows(self, state: Any) -> Any:
        """REQ-2176: Trino's session tables are in its PostgreSQL materialization store, written
        there in place."""
        del state
        return self._materialize_store_rows()

    @property
    def dialect(self) -> str:
        return "trino"

    @property
    def has_otel_catalog(self) -> bool:
        """Trino owns the ``otel`` catalog — ensure_system_catalogs registers it on the
        coordinator (provision/reseed_ops), so ``otel.signals.*`` resolves."""
        return True

    @property
    def landed_signals(self) -> frozenset[str]:
        from provisa.observability.ops_schema import OPS_TABLES

        return frozenset(OPS_TABLES)

    def lower_physical(self, pg: str | exp.Expr, *, generated: bool) -> exp.Expr:
        """Trino's physical tree, headed by the writer node that writes the routines it calls
        ahead of it (``pg_forms_geometric.RoutinesHead``)."""
        from provisa.federation.trino_connectors import trino_utc_wall_columns
        from provisa.transpiler.pg_forms_geometric import RoutinesHead
        from provisa.transpiler.transpile import trino_lowered

        from provisa.api.app import state

        # REQ-2050: an instant Trino reads as a plain TIMESTAMP is an output at UTC with its zone.
        tree = trino_lowered(
            pg,
            generated=generated,
            utc_wall=trino_utc_wall_columns(state),
            label_columns=getattr(state, "prometheus_label_columns", None),
        )
        return RoutinesHead(this=tree)

    def _on_new_coordinator(self) -> None:  # REQ-2073
        """Start the record of what was issued afresh: the store catalogs and the region's ops
        views are held in the memory of the coordinator they were issued to, and another one has
        none of them. The records are replaced, not emptied, so a registration under way on the
        coordinator that went is not taken for one on the coordinator that came."""
        self.__dict__["_store_catalogs"] = {}
        self.__dict__["_region_ops_defined"] = set()

    def _store_catalog_named(self, state: Any, name: str, dsn: str) -> str:
        """Register (once per coordinator and process) and return the catalog Trino reads the store
        ``dsn`` under (REQ-1048, REQ-1922): an org's own store, or another region's replicas store."""
        import re

        from provisa.core.trino_system_catalogs import (
            one_registrar,
            register_catalog,
            store_catalog_spec,
        )

        name = re.sub(r"[^a-z0-9_]", "_", name.lower())
        registered: dict[str, str] = self.__dict__.setdefault("_store_catalogs", {})
        if registered.get(name) == dsn:
            return name
        with self._provisioning_conn(state) as conn:
            if conn is None:
                if self._shard_down(state):
                    # The name only: the runtime is built again once its shard serves, and that
                    # build registers it (REQ-1619).
                    return name
                raise RuntimeError(
                    f"no Trino terminal to register store catalog {name!r} on; the engine is "
                    "not bound"
                )
            # One process of the deployment registers at a time (drop-then-create interleaves).
            with one_registrar(state.tenant_engine.url):
                register_catalog(conn, store_catalog_spec(name, dsn))
        registered[name] = dsn
        return name

    def region_read_address(
        self, state: Any, region: Any, schema: str, table: str
    ) -> tuple[str | None, str, str]:
        """REQ-1922: another region's replicas store, as catalog ``org_<org>__region_<id>``."""
        return self._region_catalog(state, region), schema, table

    def attach_region_read(
        self, state: Any, region: Any, schema: str, table: str, build: object
    ) -> None:
        """REQ-1922: the catalog of that region's store, registered once per coordinator and
        process (it reads the store's tables as they are, so a rebuild needs nothing more)."""
        import trino.exceptions

        del schema, table, build
        try:
            self._store_catalog_named(
                state, self._region_catalog(state, region), region.store_url()
            )
        except (trino.exceptions.Error, OSError) as exc:
            raise RegionStoreUnreachable(str(exc)) from exc

    def prepare_region_ops(self, state: Any) -> None:
        """REQ-1922: in a region, the ops views over its own record and state. Trino reads each of
        the region's stores through a catalog of its own (``_store_catalog_named``) and defines the
        views in a memory catalog of their own, over those and ``provisa_admin``, once per org and
        definition on a coordinator -- as it registers a store's catalog once. The memory catalog is
        created only if absent: every process of the deployment defines its orgs' views in it."""
        from provisa.api.region_ops_views import (
            CATALOG,
            RECORD,
            STATE,
            region_stores,
            store_catalog,
            view_trees,
        )

        bound = region_stores(state)
        if bound is None:
            return
        model_schema, record, held = bound
        for side, db in ((RECORD, record), (STATE, held)):
            self._store_catalog_named(
                state, store_catalog(side, db), db.engine.url.render_as_string(hide_password=False)
            )
        from provisa.federation.sql_nodes import create_schema, create_view, table as table_node

        views = {
            name: create_view(table_node(CATALOG, model_schema, name), select, replace=True).sql(
                "trino"
            )
            for name, select in view_trees(model_schema, record, held).items()
        }
        defined: set[tuple[str, frozenset]] = self.__dict__.setdefault("_region_ops_defined", set())
        key = (model_schema, frozenset(views.items()))
        if key in defined:
            return
        with self._provisioning_conn(state) as conn:
            if conn is None:
                raise RuntimeError(
                    f"no Trino terminal to define {CATALOG!r} on; the engine is not bound"
                )
            cur = conn.cursor()
            # REQ-913: writer, SQLGlot has no CREATE CATALOG node; CATALOG is a constant name.
            define_catalog = "CREATE CATALOG IF NOT EXISTS " + CATALOG + " USING memory"
            for statement in (
                define_catalog,
                create_schema(table_node(CATALOG, model_schema)).sql("trino"),
                *views.values(),
            ):
                cur.execute(statement)
                cur.fetchall()
        defined.add(key)

    @staticmethod
    def _region_catalog(state: Any, region: Any) -> str:
        from provisa.federation.replica_address import region_read_name

        return region_read_name(state, region)

    def materialize_store_target(self, state: Any, org_id: str) -> tuple[str, str]:
        """Trino reaches its materialization store through the ``provisa_admin`` catalog.

        The base default names the catalog ``postgresql``, which is a *store-engine's* own catalog
        name — Trino has no such catalog. ``register_system_catalogs`` registers the control-plane
        Postgres (the same database ``materialize_store()`` lands into) as ``provisa_admin``, which
        is also what ``resolved_cache_catalog`` names for the API-result cache. Inheriting the base
        default made every MV sweep and refresh on Trino ask for
        ``"postgresql"."org_<org>_mv_cache"`` and answer CATALOG_NOT_FOUND.
        """
        from provisa.core.environments import active_org_schema  # REQ-1623
        from provisa.core.trino_system_catalogs import PROVISA_ADMIN_CATALOG

        from provisa.storage.byo import org_store_dsn

        # REQ-1048 / REQ-1922: an org with a store of its own (brought, or its region's) keeps its
        # replicas and views there, where store_writer writes them (engine.materialize_store), so
        # Trino reads them through that store's catalog, not the control plane's.
        own = org_store_dsn(org_id)
        if own is not None:
            catalog = self._store_catalog_named(state, f"org_{org_id}__store", own)
            return catalog, active_org_schema(org_id, "_mv_cache")
        return PROVISA_ADMIN_CATALOG, active_org_schema(org_id, "_mv_cache")

    # -- replicas --------------------------------------------------------------

    async def reconcile_landed_tables(self, state: Any) -> list[tuple[str, str]]:
        """Converge each MATERIALIZED source's store table to its registered shape (REQ-846/932).

        DDL only — no rows (that is the refresh's job). Trino needs this for the same reason the
        native engines do: a poll node probes its table's watermark BEFORE the first land, and an
        unresolvable relation would fail the probe and so prevent the land that would have created
        it. The store write face is ``store_writer`` against the engine's own store DSN — the Postgres
        Trino reads replicas from, in its replicas schema (REQ-1912)."""
        from provisa.federation import store_writer
        from provisa.federation.native_backend import rebuild_emptied
        from provisa.federation.replica_routing import landing_worklist, standing_replicas

        reconciled: list[tuple[str, str]] = []
        worklist = await landing_worklist(self.engine, state)
        standing = await standing_replicas(state) if worklist else {}
        for src, schema_name, table_name, columns, pk_columns, _filter in worklist:
            key = (src.id, schema_name, table_name)
            address = self.replica_address(
                state, source_id=src.id, schema_name=schema_name, table_name=table_name
            )
            if key in standing and await self.landed_table_exists(
                state, schema=address.schema, table=address.table
            ):
                reconciled.append((src.id, table_name))
                continue
            outcome = await store_writer.reconcile_table(
                self.engine.materialize_store(),
                schema=address.schema,
                table=address.table,
                columns=columns,
                pk_columns=pk_columns,
                key_after_landing=True,
            )
            if outcome == "recreated" or (outcome == "created" and key in standing):
                # The table's rows were dropped with it, or a landed one was gone from the store: its
                # record no longer describes it, and a build is asked for.
                await rebuild_emptied(state, key)
            reconciled.append((src.id, table_name))
        return reconciled

    async def after_replica_swap(self, state: Any) -> None:
        """Trino reads the store through its ``provisa_admin`` catalog, whose metadata it may
        cache: flush it, so the swapped-in table is the one the next statement resolves."""
        await self.refresh_landed_views(state)

    async def refresh_landed_views(self, state: Any) -> None:  # REQ-1730
        """Flush Trino's ``provisa_admin`` catalog metadata cache after ``reconcile_landed_tables``
        writes a schema/table by dialing its Postgres materialize store directly (``store_writer``,
        never through Trino itself). ``provisa_admin``'s ``postgresql`` connector sets no
        ``metadata.cache-ttl`` today (control_plane_spec, trino_system_catalogs.py) — the default
        is 0 (no caching) — so this is currently a no-op in practice; it is cheap insurance against
        that property ever being set, not a fix for an active bug. Best-effort: a coordinator that
        cannot take the call right now will simply see the change on ITS next natural TTL refresh.

        Also ensures the org's API-result cache schema exists — Trino's ``postgresql`` connector
        raises NOT_SUPPORTED on ``CREATE SCHEMA`` (unlike DuckDB's, which allows it), so
        ``engine_cache.ensure_cache_schema`` can never create it THROUGH Trino once an
        adapter-fetched source's query tries to cache there. Created directly against the same
        Postgres ``materialize_store()`` DSN provisa_admin itself reads, the same way
        ``reconcile_landed_tables`` writes the landed tables — bypassing the connector limitation
        entirely rather than working around it query-by-query. Done BEFORE the flush below, so
        the flush (when the coordinator's cache-ttl is ever non-zero) picks up a schema that
        already exists rather than caching its ABSENCE moments before it is created."""
        try:
            from provisa.core.environments import active_org_schema
            from provisa.core.request_context import require_current_org
            from provisa.core.schema_create import create_schema
            from provisa.federation.store_writer import store_connection

            org_id = require_current_org()
            cache_schema = active_org_schema(org_id, "_api_cache")
            async with store_connection(self.engine.materialize_store()) as store_conn:
                await create_schema(store_conn, cache_schema)
        except Exception:
            _log.warning("ensuring the API-result cache schema failed (non-fatal)", exc_info=True)

        from provisa.core.trino_system_catalogs import PROVISA_ADMIN_CATALOG

        with self._provisioning_conn(state) as conn:
            if conn is None:
                return
            try:
                cur = conn.cursor()
                cur.execute(f"CALL {PROVISA_ADMIN_CATALOG}.system.flush_metadata_cache()")
                cur.fetchall()
            except Exception:
                _log.warning(
                    "flush_metadata_cache on %s failed (non-fatal)",
                    PROVISA_ADMIN_CATALOG,
                    exc_info=True,
                )

    # -- lifecycle -------------------------------------------------------------

    def is_connected(self, state: Any) -> bool:
        return state.engine_conn is not None

    def provision(self, state: Any, ops_views: list) -> None:
        from provisa.federation import trino_lifecycle

        # What a wake restores the terminal on is a new coordinator (engine_wake).
        self._on_new_coordinator()
        trino_lifecycle.provision(state, ops_views)
        # The deployment org's own store (its region's, REQ-1922): a tenant's runtime is built again
        # after a wake and asks for its catalog then, the deployment org's is not.
        self.materialize_store_target(state, state.org_id)

    def connect_terminal(self, state: Any) -> None:  # REQ-1900
        from provisa.federation import trino_lifecycle

        trino_lifecycle.connect_terminal(state)

    def bind_terminal(self, state: Any) -> None:
        from provisa.federation import trino_lifecycle

        trino_lifecycle.bind_terminal(state)

    async def provision_infra(self, state: Any) -> None:
        from provisa.federation import trino_lifecycle

        await trino_lifecycle.connect_infra(state)

    async def watchdog(self, state: Any) -> None:
        from provisa.federation import trino_lifecycle

        await trino_lifecycle.watchdog(state)

    def coordinator_start(self, state: Any, *, fresh: bool = False) -> str:
        from provisa.core import settings_registry
        from provisa.federation import trino_lifecycle

        start = trino_lifecycle.coordinator_start(
            state.engine_conn_kwargs, settings_registry.value("engine.ready_timeout"), fresh=fresh
        )
        # REQ-2073: every build and query asks this first, so a build that is the first to see a
        # restart issues its catalogs to the coordinator it is stamped with.
        if start != self._start_seen:
            self._on_new_coordinator()
            self._start_seen = start
        return start

    def answering_start(self, state: Any) -> str | None:  # REQ-1900
        import httpx

        from provisa.federation import k8s_provisioner, trino_lifecycle

        if k8s_provisioner.provisioning_available():
            return None  # a shard has no address before its wake, which the boot starts later
        try:
            return trino_lifecycle.coordinator_start(
                trino_lifecycle.terminal_conn_kwargs(state), 0, fresh=True
            )
        except httpx.HTTPError as exc:
            # Not an error of the boot: the engine is still starting, and the steps that need it
            # wait for it. No start answers, so no earlier launch's catalogs are known to stand.
            _log.info("no engine start answers at boot: %s", exc)
            return None

    async def reload_catalog(self, state: Any, catalog: str, ops_views: list) -> dict:
        from provisa.federation import trino_lifecycle

        return await trino_lifecycle.reload_catalog(state, catalog, ops_views)

    def classify_error(self, exc: Exception) -> str | None:
        from provisa.federation import trino_lifecycle

        if isinstance(exc, SourceNotAttached):
            return "connection"
        return trino_lifecycle.classify_error(exc)

    def refusal_of(self, exc: Exception) -> ReadRefused | None:
        from provisa.federation import trino_lifecycle

        return trino_lifecycle.refusal_of(exc)

    def write_config(self, state: Any, config_path: str) -> None:
        from provisa.federation import trino_lifecycle

        trino_lifecycle.write_config(config_path)

    def configure_session(self, state: Any, server_cfg: dict) -> None:
        from provisa.federation import trino_lifecycle

        trino_lifecycle.configure_session(state, server_cfg)

    def polling_provider(
        self, state: Any, catalog: str, schema: str, table: str, watermark_column: str
    ):
        from provisa.federation import trino_lifecycle

        return trino_lifecycle.polling_provider(state, catalog, schema, table, watermark_column)

    def close(self, state: Any) -> None:
        # The bound runtime's own terminal. The Arrow Flight connections are the process's, shared
        # by every runtime it serves: an org's engine closing leaves them, the shutdown closes them.
        if state.engine_conn is not None:
            state.engine_conn.close()

    def register_kafka_catalog(self, state: Any, kafka_source: dict, catalog: str) -> None:
        from provisa.federation import trino_lifecycle

        trino_lifecycle.register_kafka_catalog(state, kafka_source, catalog)

    def reseed_ops(self, state: Any, ops_views: list) -> None:
        """Register the Provisa-owned catalogs and seed the ops views on THIS org's terminal.

        REQ-1043/REQ-1244/REQ-1427: gating on ``engine_conn`` alone made this a silent no-op on
        every isolated- or external-engine org, whose terminal is bound with kwargs and no
        connection. ``provision()`` — the only other caller of ``register_system_catalogs`` — runs
        for the deployment's shared engine, so an org moved to its own coordinator had
        ``provisa_admin``, ``otel`` and ``results`` on the coordinator it had just left: the admin
        reports read ``otel.signals.*`` and failed CATALOG_NOT_FOUND, and no amount of telemetry
        compaction could put rows in front of that org. Use the same provisioning connection source
        registration uses, which honours the wake-on-traffic contract.
        """
        with self._provisioning_conn(state) as conn:
            if conn is None:
                return
            from provisa.core.trino_system_catalogs import ensure_system_catalogs
            from provisa.observability.ops_trino import seed_ops_trino

            # Ordering as in provision(): seed_ops_trino writes into `otel`.
            assert state.tenant_engine is not None
            # REQ-1429: ensure, not re-register — dropping the deployment-scoped `otel`/`results`
            # for one org takes them away from every other org on a shared coordinator.
            from provisa.core.platform_state.catalogs import CatalogRecord

            assert state.platform_state_db is not None  # brought up with the control planes
            ensure_system_catalogs(
                conn, state.tenant_engine.url, CatalogRecord(state.platform_state_db)
            )
            seed_ops_trino(conn, ops_views)

    def cluster_diagnostics(self, state: Any) -> tuple[bool, int, int]:
        conn = state.engine_conn
        if conn is None:
            return (False, 0, 0)
        worker_count = 0
        active_workers = 0
        try:
            cursor = conn.cursor()
            cursor.execute("SELECT 1")
            cursor.fetchone()
            connected = True
            cursor.execute("SELECT state, count(*) FROM system.runtime.nodes GROUP BY state")
            for row in cursor.fetchall():
                node_state, cnt = row[0], int(row[1])
                worker_count += cnt
                if node_state == "active":
                    active_workers = cnt
        except Exception as exc:
            # Surface connection/config errors instead of masking them as an unhealthy cluster.
            raise RuntimeError(f"Trino cluster diagnostics probe failed: {exc}") from exc
        return (connected, worker_count, active_workers)

    result_formats = frozenset({"parquet", "orc"})

    def bound_physical(
        self,
        tree: exp.Expr,
        values: Sequence[object],  # object-ok: the statement's bound values
        *,
        wrap: Callable[[exp.Expr], exp.Expr] | None = None,
    ) -> BoundStatement:
        """REQ-913: the statement as Trino runs it over Flight -- inside ``EXECUTE IMMEDIATE ...
        USING`` with its values written as the Trino client's literals
        (``trino_flight.render_param``), so none is sent beside it; a statement with no values is
        written as itself."""
        from provisa.executor.trino_flight import render_param
        from provisa.transpiler.bind_style import execute_immediate, trino_execute_immediate
        from provisa.transpiler.transpile import Lowered

        inner = wrap

        def immediate(t: exp.Expr) -> exp.Expr:
            return execute_immediate(t if inner is None else inner(t))

        # REQ-1877: unwrapped, it is written once for its tree, in the one wrapper each has.
        immediately = execute_immediate if inner is None else immediate

        style = trino_execute_immediate(render_param, compiled=True)
        return Lowered(tree, self.dialect).bound(style, values, wrap=immediately)

    def ctas_redirect(
        self,
        state: Any,
        physical: exp.Expr,
        output_format: str,
        values: Sequence[object],  # object-ok: the statement's bound values
    ) -> dict:
        from provisa.executor import redirect, trino_write

        # REQ-171: the coordinator writes the CTAS result into the results schema, whose location
        # is the results bucket, so the first CTAS redirect of this process makes sure of both, in
        # that order (neither is done at boot). Either failing raises to this redirect.
        redirect.ensure_results_bucket_sync(redirect.RedirectConfig.from_env())
        trino_write.ensure_results_schema(state.engine_conn)
        return trino_write.execute_ctas_redirect(state.engine_conn, physical, output_format, values)

    # -- source lifecycle ------------------------------------------------------

    @staticmethod
    def _shard_down(state: Any) -> bool:  # REQ-1619
        """Whether this terminal's coordinator is a shard the cluster last reported not serving."""
        from provisa.federation import k8s_provisioner as k8s

        if not k8s.provisioning_available():
            return False
        from provisa.federation.engine_wake import active_shard, boot_shard

        # None: a coordinator this control plane does not operate. An org without an engine of its
        # own dispatches through the shared terminal, which is the control plane's own shard's.
        shard = active_shard(state)
        if shard is None:
            return False
        if state.active_isolated_org is None:
            shard = boot_shard()
        return k8s.recorded_shard_address(shard) is None

    @contextmanager
    def _provisioning_conn(self, state: Any):
        """The connection catalog DDL is issued on, honoring the wake-on-traffic contract.

        REQ-1043/REQ-1244/REQ-1427: an isolated org's terminal is bound with kwargs and NO
        connection so its dedicated coordinator can sleep. Source provisioning is real traffic —
        gating it on ``engine_conn`` alone made registration a silent no-op, so the org's catalogs
        were never issued onto its own coordinator and every query failed CATALOG_NOT_FOUND.
        Connect from the stored kwargs (waking the cluster) and close that connection after.
        Yields ``None`` when the terminal has NEITHER a connection nor kwargs, and on a
        provisioned shard that is not serving (REQ-1619): a connection left from before it went
        dials an address nothing answers on, and the wake that brings it back reissues every
        catalog (engine_wake.restore_shared_terminal, the org runtime's rebuild).
        """
        if self._shard_down(state):
            yield None
            return
        conn = state.engine_conn
        if conn is not None:
            yield conn
            return
        conn_kwargs = state.engine_conn_kwargs
        if not conn_kwargs:
            yield None
            return
        from provisa.federation import trino_lifecycle

        conn = trino_lifecycle.connect(conn_kwargs)
        try:
            yield conn
        finally:
            conn.close()

    def register_source(
        self,
        state: Any,
        source: Any,
        resolved_password: str,
        catalog_name: str | None = None,
        *,
        made_at: int,
    ) -> None:
        """Register the source's catalog — its live attach. A source the operator floors
        (REQ-030/826/1141) is read only from its replica, so it has no catalog at all (REQ-1912):
        one left from before the setting was turned on is dropped. Nothing can then read the
        source through the engine, whatever a statement names. A JDBC source attached live here
        is registered as the built-in type its URL names (REQ-2191).

        REQ-1914: the catalog is every worker's and its properties cannot be read back, so what it
        was made of is recorded in the control plane (``attach_record``), in the catalog's turn.
        ``made_at``: the ``model`` stamp ``source`` was read no earlier than. A catalog made since
        from newer rows stands, and one the coordinator holds as this statement makes it is not
        made again."""
        from provisa.api.org_runtime import attach_record_of
        from provisa.core import catalog
        from provisa.core.operator_floor import floor_setting
        from provisa.federation.attach_connection import catalog_mark
        from provisa.federation.attach_record import Made
        from provisa.federation.bundled_duckdb import refuse_brotli_read_by
        from provisa.jdbc_source.attach import attach_type, attach_view

        record = attach_record_of(state)
        name = catalog_name or catalog._to_catalog_name(source.id)
        # Not while a governed write of this process runs (REQ-1895, ``write_held``).
        with self._attach_gate.write(), self._provisioning_conn(state) as conn:
            if conn is None:
                return
            with nullcontext() if record is None else record.turn(name):
                if floor_setting(source) is not None:
                    catalog.drop_catalog(conn, source.id, catalog_name=catalog_name)
                    if record is not None:
                        record.forget(name)
                    return
                named = attach_type(source, self.engine)
                if named is not None:
                    source = attach_view(source, named)
                refuse_brotli_read_by(self.engine, source)
                held = None if record is None else record.held(name)
                if held is not None and held.made_at > made_at:
                    return  # made since from newer rows: never pointed back

                def standing(statement: str) -> bool:
                    """The coordinator holds the catalog ``statement`` makes."""
                    return (
                        held is not None
                        and held.mark == catalog_mark(statement, name)
                        and catalog.has_catalog(conn, name)
                    )

                with redaction.held_for(self._opened_with(source.id, catalog_name)):
                    note_entered(
                        {"username": source.username, "password": resolved_password}, stored=True
                    )
                    statement = catalog.create_catalog(
                        conn,
                        source,
                        resolved_password,
                        catalog_name=catalog_name,
                        standing=standing,
                    )
                if record is None:
                    return
                if statement is None:
                    record.forget(name)
                else:
                    record.made(name, source.id, Made(made_at, catalog_mark(statement, name)))

    @staticmethod
    def _opened_with(source_id: str, catalog_name: str | None) -> tuple[str, str, str | None]:
        """What central redaction knows the credentials of a source's catalog by: the coordinator
        signs in with them, and may name them, for as long as the catalog stands (REQ-2087)."""
        return ("trino catalog", source_id, catalog_name)

    def drop_source(self, state: Any, source_id: str, catalog_name: str | None = None) -> None:
        """Drop the source's catalog; not while a governed write of this process runs (REQ-1895,
        ``write_held``)."""
        from provisa.api.org_runtime import attach_record_of
        from provisa.core import catalog

        record = attach_record_of(state)
        name = catalog_name or catalog._to_catalog_name(source_id)
        with self._attach_gate.write(), self._provisioning_conn(state) as conn:
            if conn is not None:
                with nullcontext() if record is None else record.turn(name):
                    catalog.drop_catalog(conn, source_id, catalog_name=catalog_name)
                    if record is not None:
                        record.forget(name)
                redaction.release(self._opened_with(source_id, catalog_name))

    def analyze(
        self, state: Any, source: Any, tables: list, catalog_name: str | None = None
    ) -> None:
        with self._provisioning_conn(state) as conn:
            if conn is not None:
                from provisa.core import catalog

                catalog.analyze_source_tables(conn, source, tables, catalog_name=catalog_name)

    async def analyze_landed_table(
        self, state: Any, *, catalog: str | None, schema: str, table: str
    ) -> None:  # REQ-280, REQ-1688
        """On Trino the engine IS the analyzer of its catalogs: ANALYZE through the coordinator when
        the catalog's connector collects statistics, else skip by name (REQ-636)."""
        assert catalog is not None  # Trino's SQL is catalog-qualified: every table has one
        with self._provisioning_conn(state) as conn:
            if conn is None:
                return
            from provisa.core import catalog as _catalog

            if catalog not in _catalog.analyze_capable_catalogs(conn):
                _log.info(
                    "statistics for %s.%s.%s skipped: connector collects none",
                    catalog,
                    schema,
                    table,
                )
                return
            cur = conn.cursor()
            cur.execute(f'ANALYZE {catalog}.{schema}."{table}"')
            cur.fetchall()

    # -- connections -----------------------------------------------------------

    @contextmanager
    def isolated_sync(self, state: Any):
        """A fresh, thread-isolated Trino dbapi connection, closed on exit. Yields an
        :class:`EngineSession`, never the raw ``trino.dbapi`` connection."""
        from provisa.executor.session import EngineSession
        from provisa.executor.statement_cancel import trino_cancellable
        from provisa.federation import trino_lifecycle

        conn = trino_lifecycle.connect(state.engine_conn_kwargs)
        session = EngineSession(conn, dialect=self.dialect, cancellable=trino_cancellable)
        try:
            yield session
        finally:
            session.close()

    # -- introspection ---------------------------------------------------------

    def introspect_by_catalog(
        self, state: Any, catalog: str, schema: str, table: str
    ) -> dict[str, str]:
        if state.engine_conn is None:
            return {}
        from provisa.compiler.introspect import introspect_column_types

        return introspect_column_types(state.engine_conn, catalog, schema, table)

    def introspect_columns(
        self, state: Any, source: Any, schema_name: str, table_name: str
    ) -> dict[str, str]:
        conn = state.engine_conn
        if conn is None:
            return {}
        import trino.exceptions

        from provisa.compiler.introspect import introspect_column_types

        try:
            return introspect_column_types(
                conn, state.catalog_for(source.id), schema_name, table_name
            )
        except trino.exceptions.Error as exc:
            # REQ-636/REQ-251 contract: introspection is best-effort type enrichment. A source
            # whose catalog is unavailable (not registered, unreachable, table absent) yields {}
            # so the caller keeps the YAML-declared types and startup stays resilient to a down
            # source. Transient SERVER_STARTING_UP is already retried inside introspect_column_types
            # before it can reach here; only a genuinely unresolvable engine error degrades.
            _log.debug(
                "introspect_columns degraded to {} for %s.%s.%s: %s",
                source.id,
                schema_name,
                table_name,
                exc,
            )
            return {}

    # -- execution -------------------------------------------------------------

    async def execute(
        self,
        state: Any,
        statement: BoundStatement,
        *,
        session_hints: dict[str, str] | None = None,
        fresh: bool = False,
        conn_kwargs: dict | None = None,
        span_attrs: dict[str, str] | None = None,
        extra_table_attrs: list[dict[str, str]] | None = None,
    ) -> QueryResult:
        """REQ-2194: the read reaches Provisa as Arrow through the Zaychik Flight SQL proxy; the
        rows are built from it on the executor thread. Every Flight statement is its own Trino
        session, so ``fresh`` is what every read already is; ``conn_kwargs`` name the session
        (source, catalog, schema) when a caller passes its own. A governed write is asked again
        once it has its turn on the executor, and runs held (REQ-1895, ``write_held``)."""
        from provisa.executor.trino_flight import execute_trino_flight
        from provisa.federation.execution_auth import kept_write, write_held

        del fresh  # every statement through the proxy runs in a session of its own
        transport = self._flight_transport(state)
        context = self._flight_context(state, session_hints, conn_kwargs)
        ask = kept_write()  # on the request's own context: the executor thread has another
        # to_thread carries the bound org: a sidecar's start blocks, off the event loop.
        await asyncio.to_thread(self._serve_code_sources, state, statement)

        def _run() -> QueryResult:
            with write_held(self._attach_gate, ask):
                return execute_trino_flight(
                    transport,
                    statement,
                    context=context,
                    span_attrs=span_attrs,
                    extra_table_attrs=extra_table_attrs,
                )

        loop = asyncio.get_event_loop()
        return await loop.run_in_executor(None, carrying_zone(_run))

    def execute_sync(
        self,
        state: Any,
        statement: BoundStatement,
        *,
        session_hints: dict[str, str] | None = None,
    ) -> ResultStream:
        """REQ-2194: the engine's Arrow batches as they arrive from the proxy; a consumer that
        reads rows has each batch turned into them as it pulls it. A governed write is read
        whole, inside its hold (REQ-1895, ``write_held``)."""
        from provisa.executor.trino_flight import execute_trino_flight, execute_trino_flight_sync
        from provisa.federation.execution_auth import kept_write, write_held

        self._serve_code_sources(state, statement)
        transport = self._flight_transport(state)
        context = self._flight_context(state, session_hints, None)
        ask = kept_write()
        if ask is not None:
            with write_held(self._attach_gate, ask):
                return execute_trino_flight(transport, statement, context=context)
        return execute_trino_flight_sync(transport, statement, context=context)

    def _flight_context(
        self, state: Any, session_hints: dict[str, str] | None, conn_kwargs: dict | None
    ) -> Any:
        """The Trino session a statement runs in: the terminal's source (the org, REQ-056),
        catalog and schema (REQ-1623), and its session properties -- the deployment's FTE hints
        (REQ-302), the caller's hints over them, and the query timeout every read carries
        (REQ-1913) unless a hint sets one."""
        from provisa.executor.trino import _trino_query_timeout
        from provisa.executor.trino_flight import TrinoContext

        kwargs = conn_kwargs if conn_kwargs is not None else state.engine_conn_kwargs
        if not kwargs:
            raise RuntimeError(f"engine {self.engine.name!r} connection not available")
        hints = dict(session_hints or {})
        hints.setdefault("query_max_execution_time", f"{_trino_query_timeout()}s")
        from provisa.federation.trino_lifecycle import statement_source

        return TrinoContext(
            # REQ-2284: the active org and its tier, per statement (the bound kwargs' source is the
            # terminal's, the deployment org's on the shared engine).
            source=statement_source(state),
            catalog=kwargs.get("catalog"),
            schema=kwargs.get("schema"),
            properties={**state.engine_session_hints, **hints},
            server=self._own_coordinator(state, kwargs),
        )

    @staticmethod
    def _own_coordinator(state: Any, kwargs: dict) -> str | None:
        """The coordinator the statement names when the active org's terminal is not the one the
        proxy is configured with: its own engine (REQ-1412) or its isolated host (REQ-1043). The
        proxy dials it only if the deployment declared it, else refuses by name. On a
        provisioning deployment each shard's proxy is a sidecar in front of that shard's own
        coordinator (REQ-1518), so a statement never names one."""
        from provisa.federation import k8s_provisioner as k8s

        if k8s.provisioning_available():
            return None
        if state.active_engine_endpoint is None and state.active_isolated_org is None:
            return None
        return f"{kwargs['http_scheme']}://{kwargs['host']}:{kwargs['port']}"

    # -- engine-specific transports (Arrow via Zaychik Flight SQL proxy) --------

    def _flight_transport(self, state: Any) -> Any:
        from provisa.federation import k8s_provisioner as k8s

        if k8s.provisioning_available():
            return self._shard_flight_transport(state)

        client = state.flight_client
        if client is None:
            raise RuntimeError(
                f"engine {self.engine.name!r} Arrow Flight transport is not configured "
                "(set ZAYCHIK_HOST/ZAYCHIK_PORT and ensure the proxy is running)"
            )
        return client

    def _shard_flight_transport(self, state: Any) -> Any:
        """REQ-1518: the Flight connection for the shard the ACTIVE org queries, not the boot one.

        The proxy is a sidecar in the shard's pod, so its address is that pod's and it dies with it.
        A single connection built at boot against ``boot_shard()`` therefore had two defects: an
        isolated org's Arrow/stream query drained the SHARED shard's proxy — voiding the isolation
        the org is invoiced for — and after any shard restart the connection held a released pod
        address. Both are resolved the same way the SQL terminal resolves its endpoint: per shard,
        per coordinator generation. ``ensure_engine_awake`` has already run at the top of the ONE
        pipeline, so the shard is serving and its address is recorded before this is asked for.
        """
        from provisa.executor.trino_flight import create_flight_connection
        from provisa.federation.engine_wake import active_shard, generation
        from provisa.federation.k8s_provisioner import shard_flight_endpoint

        shard = active_shard(state)
        if shard is None:
            raise RuntimeError(
                f"engine {self.engine.name!r} Arrow Flight transport cannot be resolved: the "
                "active org runs a coordinator this control plane does not provision, so it has "
                "no Zaychik sidecar to dial"
            )
        gen = generation(shard)
        cached = state.flight_clients.get(shard)
        if cached is not None:
            cached_gen, client = cached
            if cached_gen == gen:
                return client
            # The pod that held this connection is gone; closing it is what stops the next Arrow
            # query from re-using a socket to a released address.
            client.close()
            del state.flight_clients[shard]

        host, port = shard_flight_endpoint(shard)
        client = create_flight_connection(host=host, port=port)
        state.flight_clients[shard] = (gen, client)
        return client

    def execute_arrow(self, state: Any, statement: BoundStatement):
        from provisa.executor.trino_flight import execute_trino_flight_arrow

        self._serve_code_sources(state, statement)
        return execute_trino_flight_arrow(
            self._flight_transport(state),
            statement,
            context=self._flight_context(state, None, None),
        )

    def execute_stream(self, state: Any, statement: BoundStatement):
        from provisa.executor.trino_flight import execute_trino_flight_stream

        self._serve_code_sources(state, statement)
        return execute_trino_flight_stream(
            self._flight_transport(state),
            statement,
            context=self._flight_context(state, None, None),
        )

    def execute_read(self, state: Any, statement: BoundStatement, *, kept: bool) -> ResultStream:
        del kept  # every read of this engine is the one
        return self.execute_sync(state, statement)
