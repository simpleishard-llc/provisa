# Copyright (c) 2026 Kenneth Stott
# Canary: 9d3e1a72-5c1a-4e86-9f23-4d8b1e5c0d28
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Live execution binding for a FederationEngine — the terminal-route dispatch (REQ-825).

The planner (REQ-825) produces an ordered plan whose terminal step is DIRECT (a single
reachable source, executed on its native driver) or ENGINE (hand to the federation engine).
``EngineRuntime`` is where that hand-off actually happens: it binds a ``FederationEngine`` to
its live backend and owns the DIRECT-vs-ENGINE dispatch that was previously duplicated at every
call site as a hardcoded engine execution / ``execute_direct(state.source_pools, ...)``.

The ENGINE terminal delegates to the bound engine's backend (which owns its own connection
and reconnect against ``state.engine_conn_kwargs``) and the DIRECT terminal delegates
to ``execute_direct`` — so behavior is byte-identical to the pre-swap hardcoded path. Swapping the
bound engine (DuckDB/Snowflake) swaps only this terminal dispatch; routing/governance/cache are
unchanged (REQ-840, REQ-841).
"""

from __future__ import annotations

import asyncio
import contextvars
import logging
from contextlib import contextmanager
from enum import Enum
from collections.abc import Callable, Coroutine, Sequence
from typing import TYPE_CHECKING, Any

from provisa.executor.result import AskedAtEnd, StreamingQueryResult
from provisa.security.source_errors import source_errors
from provisa.federation import file_reads
from provisa.file_source.parquet_brotli import ParquetRefused
from provisa.federation.execution_auth import (
    SystemAuth,
    answer,
    answer_stream,
    asked_before_kept,
    refuse_moved,
    verify_execution_authorization,
    verify_governed_authorization,
)

if TYPE_CHECKING:
    import pyarrow as pa
    import sqlglot.expressions as exp

    from provisa.executor.result import QueryResult, ResultStream
    from provisa.federation.engine import FederationEngine
    from provisa.federation.execution_auth import ExecutionAuthorization
    from provisa.federation.placed_rows import PlacedRows
    from provisa.mv.models import TableIdentity
    from provisa.transpiler.bind_style import BoundStatement
    from provisa.transpiler.router import RouteDecision

log = logging.getLogger(__name__)


def _strip_driver_suffix(url: str) -> str:
    """A SQLAlchemy-style ``scheme+driver://`` URL, driver-agnostic for asyncpg's ``dsn=`` kwarg
    — the same stripping ``PgBackend._new_runtime`` already does for its own psycopg2 connection."""
    scheme, sep, rest = url.partition("://")
    return f"{scheme.split('+', 1)[0]}://{rest}" if sep else url


def quoted_name(key: tuple[str | None, str, str]) -> str:
    """An engine table name ``(catalog | None, schema, table)`` as a quoted SQL reference."""
    return ".".join('"' + part.replace('"', '""') + '"' for part in key if part is not None)


class EngineCapability(str, Enum):  # REQ-825, REQ-840
    """A transport an engine advertises. Consumer-side features gate on these — they are
    federation-engine-specific, not universally available (e.g. Arrow Flight is the engine feature)."""

    ROWS = "rows"  # row-oriented result (dbapi cursor) — every engine
    ARROW = "arrow"  # materialized columnar Arrow table
    ARROW_STREAM = "arrow_stream"  # lazily-streamed Arrow record batches


class UnsupportedCapabilityError(Exception):  # REQ-825
    """Raised when a consumer-side feature requires a transport the bound engine does not offer."""

    def __init__(self, engine: str, capability: EngineCapability) -> None:
        self.engine = engine
        self.capability = capability
        super().__init__(f"engine {engine!r} does not support transport {capability.value!r}")


class EngineRuntime:  # REQ-825, REQ-840
    """Binds a FederationEngine to AppState and owns terminal-route execution."""

    def __init__(self, engine: FederationEngine, state: Any) -> None:
        self.engine = engine
        self._state = state
        self._backend = engine.backend  # the engine's concrete implementation of every terminal

    @property
    def name(self) -> str:
        return self.engine.name

    @property
    def selected_key(self) -> str:
        """The engine-registry key this process was booted under — the LIVE selection, which is what
        callers must report rather than the persisted config field (an env pin overrides it)."""
        return self.engine.selected_key

    @property
    def dialect(self) -> str:
        """The physical SQL dialect the bound engine speaks — the transpile target for generic
        callers, so they never hardcode a specific engine's dialect."""
        return self._backend.dialect

    def transpile_physical(self, pg_sql: str, *, generated: bool) -> str:
        """Governed PostgreSQL-dialect SQL in the bound engine's physical dialect — the single
        seam generic callers use instead of hardcoding a specific engine's dialect: the render of
        :meth:`physical_tree`, the one path (REQ-913)."""
        return self.render(self.physical_tree(pg_sql, generated=generated))

    def render(self, physical: exp.Expr) -> str:
        """A physical tree (:meth:`physical_tree`) written in the bound engine's dialect: the one
        render (REQ-913)."""
        return self._backend.render_physical(physical)

    def bound(
        self,
        physical: exp.Expr,
        values: Sequence[object],  # object-ok: the statement's bound values
        *,
        wrap: Callable[[exp.Expr], exp.Expr] | None = None,
    ) -> "BoundStatement":
        """A physical tree (:meth:`physical_tree`) written for the bound engine's driver with
        ``values`` (``$1`` first), ``wrap`` (a ``bind_style`` tree wrapper) applied first: the one
        render with values, at execute time (REQ-913). ``physical`` is not changed."""
        return self._backend.bound_physical(physical, values, wrap=wrap)

    def _statement(self, statement: "exp.Expr | BoundStatement") -> "BoundStatement":
        """What an engine terminal runs (REQ-913): a statement written with its values
        (:meth:`bound`), or a physical tree (:meth:`physical_tree`, :meth:`engine_physical`,
        :meth:`authored`) written for the engine's driver with none. Text is refused: a
        statement reaches an engine terminal only as a tree or as one written from its tree."""
        from provisa.transpiler.bind_style import BoundStatement

        if isinstance(statement, BoundStatement):
            return statement
        if isinstance(statement, str):
            # REQ-913: a statement reaches an engine terminal only as a tree.
            raise TypeError(
                "an engine terminal was handed a str; it runs a physical tree or a "
                "BoundStatement written from one (EngineRuntime.bound, physical_tree, "
                "engine_physical or authored)"
            )
        return self.bound(statement, ())

    def authored(self, sql: str) -> exp.Expr:
        """A statement Provisa authors in the bound engine's own SQL (its housekeeping: a catalog
        listing, SHOW, a telemetry table's DDL) as the physical tree the engine terminals run,
        read once where it enters (REQ-913)."""
        import sqlglot

        # REQ-913: client-statement -- the system author's statement read once where it enters
        # the engine seam; every step after this reads and writes the tree.
        return sqlglot.parse_one(sql, read=self._backend.dialect)

    def physical_tree(self, pg: str | exp.Expr, *, generated: bool) -> exp.Expr:
        """Governed PostgreSQL-dialect SQL as the bound engine's physical tree (REQ-913): each
        step a step of the tree, rendered once by :meth:`render`. ``generated``: Provisa compiled
        ``pg`` from a graph IR (Cypher, SPARQL, GraphQL), so a list of lists is a nested list;
        False is SQL a client wrote (REQ-2236, ``transpiler.transpile``). A tree ``pg`` is this
        call's and is changed in place.

        REQ-1912: ``pg`` names its tables as the engine addresses them. Each table served from its
        replica is renamed here to its replica's address, before the dialect lowering: the one
        place every statement bound for the engine passes, so no surface addresses a replica
        differently and none reads the source of a table the operator floors."""
        from provisa.fakes.read_sql import require_fake_engine

        require_fake_engine(pg, self.engine.name, self._backend.computes_fakes)  # REQ-1494
        statement = self._addressed(pg)
        if generated and self._backend.dialect == "postgres":
            statement = self._indexes_told(statement)
        from provisa.transpiler.typed_columns import TYPED_DIALECTS

        if self._backend.dialect in TYPED_DIALECTS:
            # REQ-2236: a dialect that writes by its operands' types is handed the registered
            # column types, by the names the addressed statement gives its tables.
            from provisa.federation.typed_transpile import registered_column_types

            physical = self._backend.lower_typed(
                statement,
                registered_column_types(self._state, self.engine),
                generated=generated,
            )
        else:
            physical = self._backend.lower_physical(statement, generated=generated)
        return self._backend.exact_reads(self._state, physical)

    def _indexes_told(self, pg: str | exp.Expr) -> str | exp.Expr:
        """``pg`` with each of Provisa's own copies it reads told its indexes, as its nested reads
        are stated by (REQ-2404). Any other table may be a foreign one, and is told none."""
        from provisa.core import source_indexes
        from provisa.transpiler.nested_reads import mark_indexes

        copies = source_indexes.of_copies(self._state)
        if not copies:
            return pg
        return mark_indexes(self._backend.statement(pg) if isinstance(pg, str) else pg, copies)

    def _addressed(self, pg: str | exp.Expr) -> str | exp.Expr:
        """``pg`` with each of the session's temporary tables at its address in the engine's store
        (REQ-615) and each replica-served table at its replica's address (REQ-1912), each top-k
        similarity search over a replica written to read the replica's vector index where this
        engine reads its store through the store's own SQL (REQ-424). Text that names neither is
        returned as given, so an engine that keeps its lowering of a statement's text reads it
        (``transpile.duckdb_lowered``); otherwise the statement is read once (the backend's
        :meth:`statement`) and every step changes the tree."""
        from provisa.federation import temp_address
        from provisa.federation.replica_address import names_a_routed_table

        routes = self._replica_routes()
        if isinstance(pg, str):
            # REQ-913: walk-test -- whether the text may name a routed table decides only
            # whether the statement is read as a tree here.
            routed = routes is not None and names_a_routed_table(pg, routes)
            if not routed and not temp_address.applies():
                return pg
            tree = self._backend.statement(pg)
        else:
            tree = pg
        temp_address.address(tree, self._state)
        if routes is not None:
            self._search_replica_indexes(tree, routes)
        return tree

    def _search_replica_indexes(self, tree: exp.Expr, routes: Any) -> None:
        """``tree`` at its replicas' addresses, each top-k similarity search over a replica
        written to read the replica's vector index where this engine reads its store through
        the store's own SQL; the answer then says it is approximate (REQ-424)."""
        from provisa.federation.replica_address import addressed_replicas
        from provisa.vector.similarity import approximate_index_warning, index_top_k

        if not addressed_replicas(tree, routes):
            return
        if not self._backend.indexes_replica_vectors(self._state):
            return
        if index_top_k(tree, frozenset(route.target for route in routes.routes.values())):
            from provisa.core.statement_warnings import warn

            warn(approximate_index_warning())

    def _replica_routes(self) -> Any:
        """The routes published with the registry (``replica_routing.replica_routes``) for the
        bound engine, or None when no table is served from a replica."""
        from provisa.federation.replica_address import ReplicaRoutes

        # The routes are published on the org's runtime with its registry (``_rebuild_schemas``).
        # A state that carries none — an engine runtime built outside the app, with no registry —
        # has no registered table, so none is served from a replica.
        routes = getattr(self._state, "replica_routes", None)
        if routes is None:
            return None
        if not isinstance(routes, ReplicaRoutes):
            raise TypeError(f"replica_routes is a {type(routes).__name__}, not ReplicaRoutes")
        if not routes:
            return None
        if routes.engine_name != self.engine.name:
            raise RuntimeError(
                f"replica routes were published for engine {routes.engine_name!r}; the bound "
                f"engine is {self.engine.name!r}"
            )
        return routes

    def read_address(
        self, catalog: str | None, schema: str, table: str
    ) -> tuple[str | None, str, str]:
        """Where the bound engine reads the table a statement names ``catalog.schema.table``
        (REQ-1912): its replica's address when it is served from its replica, the name itself
        when it is read live. The same published routes and the same refusals as
        :meth:`physical_tree`, for a statement that is not a query (``ANALYZE``, a catalog
        listing of one table)."""
        from provisa.federation.replica_address import read_address

        routes = self._replica_routes()
        key = (catalog, schema, table)
        return key if routes is None else read_address(key, routes)

    async def registered_key(
        self, table: "TableIdentity", *, registered: "list[Any] | None" = None
    ) -> tuple[str | None, str, str]:
        """The catalog-physical name the bound engine gives the registered ``table``
        (``replica_routing.registered_table_key``): its registered address, before the address
        seam. Refused for a table that is not registered. ``registered``: the registry as the
        caller read it on the connection it holds."""
        from provisa.federation.replica_routing import registered_table_key

        return await registered_table_key(self.engine, self._state, table, registered=registered)

    async def read_key(
        self, table: "TableIdentity", *, registered: "list[Any] | None" = None
    ) -> tuple[str | None, str, str]:
        """The engine name ``(catalog | None, schema, table)`` a statement reads the registered
        ``table`` by: its registered address resolved from the registry, then the address seam —
        its replica's address when it is served from its replica (REQ-1912). For a statement
        built from registered tables rather than lowered by the query pipeline.

        A view has no engine address (REQ-135): it is named as a lowered statement names it --
        three parts, under the org's derived catalog, never folded -- and
        :meth:`engine_physical` answers it with its definition."""
        from provisa.compiler.view_expand import view_key
        from provisa.core.models import DERIVED_SOURCE_ID

        if table.source_id == DERIVED_SOURCE_ID and (
            view_key(table.schema_name, table.table_name) in self._state.view_sql_map
        ):
            from provisa.mv.view_read import lowered_view_catalog

            return (lowered_view_catalog(self._state), table.schema_name, table.table_name)
        return self.read_address(*await self.registered_key(table, registered=registered))

    async def read_table(
        self, table: "TableIdentity", *, registered: "list[Any] | None" = None
    ) -> exp.Table:
        """:meth:`read_key` as a quoted table node, for a statement built as a tree for
        :meth:`engine_physical` (REQ-913)."""
        from sqlglot import exp as sg

        catalog, schema, name = await self.read_key(table, registered=registered)
        return sg.table_(name, db=schema, catalog=catalog, quoted=True)

    def engine_physical(self, tree: exp.Expr) -> exp.Expr:
        """The catalog-physical (``"catalog"."schema"."table"``) PostgreSQL-dialect statement
        ``tree`` as the bound engine's physical tree (an engine terminal runs it): tables in the
        engine's own addressing, then its dialect. ``tree`` is this call's and is changed in
        place; no text is read here.

        REQ-1730: an engine whose SQL cannot express a catalog-qualified reference (``pg`` —
        PostgreSQL has no cross-database queries, ``catalog_qualified=False``) addresses a
        source's table with the catalog folded into the schema name; every other engine keeps
        the three-part name. The one lowering for a caller that names registered tables itself
        rather than through a compiled plan.

        REQ-135: each view the statement names (under the org's derived catalog, as
        :meth:`read_table` names one) is first answered as the query pipeline answers it
        (``mv.view_read.answered_views``): a view has no address on any engine.

        REQ-913: both are steps of the statement's tree; the terminal renders the physical tree once.
        REQ-2236: a statement built from registered tables, not compiled from a graph IR."""
        from provisa.mv.view_read import answered_views

        view_map = self._state.view_sql_map
        if view_map:
            tree = answered_views(tree, view_map, self._state)
        if not self.engine.catalog_qualified:
            from provisa.compiler.naming import fold_catalogs

            fold_catalogs(tree)
        return self.physical_tree(tree, generated=False)

    def connector_pushdown(self, source):
        """The bound engine's declared pushdown Capability for ``source`` — the same
        passthrough pattern as ``dialect``/``transpile_physical``, so callers reach the engine's
        planner input through the runtime seam rather than needing ``.engine`` themselves."""
        return self.engine.connector_pushdown(source)

    @property
    def has_otel_catalog(self) -> bool:
        """Whether the bound engine exposes the ``otel`` telemetry catalog — the seam the ops
        seeding and catalog-name map use instead of branching on the engine name."""
        return self._backend.has_otel_catalog

    @property
    def landed_signals(self) -> frozenset[str]:
        """The ops signal tables the bound engine reads (``EngineBackend.landed_signals``)."""
        return self._backend.landed_signals

    # -- capability introspection (REQ-825): consumer-side features gate on these -----------

    @property
    def capabilities(self) -> frozenset[EngineCapability]:
        return self.engine.capabilities

    def supports(self, capability: EngineCapability) -> bool:
        return capability in self.capabilities

    def require(self, capability: EngineCapability) -> None:
        """Fail closed when a required transport is not advertised by the bound engine."""
        if capability not in self.capabilities:
            raise UnsupportedCapabilityError(self.engine.name, capability)

    @property
    def native_conn(self) -> Any:
        """The reference-engine connection backing the ENGINE terminal (the engine dbapi conn)."""
        return self._state.engine_conn

    def reads_files(self, tree: "exp.Expr", authorization: "ExecutionAuthorization") -> bool:
        """Whether a terminal asks of files before it runs ``tree`` (:meth:`_files_asked`): such a
        read is not handed to a driver that runs it past the terminals."""
        return bool(file_reads.files_read(self.engine, self._state, tree, authorization))

    def _files_asked(
        self, tree: "exp.Expr | None", authorization: "ExecutionAuthorization | None"
    ) -> bool:
        """What every ENGINE terminal asks of the statement it runs, by the tree the engine runs:
        that a table of a files source it reads is inside its source, and that the source holds no
        file its server is not given (REQ-788, CVE-2026-111497; ``file_reads``). Whether each such
        source was asked: one whose server does not run here yet asks as it is attached."""
        read = file_reads.files_read(self.engine, self._state, tree, authorization)
        return file_reads.refuse(self._state, read)

    def _kept_read(
        self,
        tree: "exp.Expr | None",
        authorization: "ExecutionAuthorization | None",
        *,
        written: bool = False,
    ) -> file_reads.KeptRead | None:
        """What the statement ``tree`` reads of files as it stands now, for one whose rows are kept:
        the system's own (a refresh, a landing), or one ``written`` to a file or an object store.
        Taken before :meth:`_files_asked`; asked of again once the rows are read. None for any
        other: a role's answer is asked of as it is sent."""
        if not (written or isinstance(authorization, SystemAuth)):
            return None
        return file_reads.kept_read(
            file_reads.files_read(self.engine, self._state, tree, authorization)
        )

    def _published[T](self, result: T, kept: file_reads.KeptRead | None) -> T:
        """``result``, once the files of a read whose rows are kept were asked of again. One still
        to be drained is asked about at its end, which its reader is not told of when refused."""
        if kept is None:
            return result
        if isinstance(result, StreamingQueryResult):
            result.read_through(lambda batches: self._published_batches(batches, kept))
        else:
            kept.refuse_again(self._state)
        return result

    def _published_batches(self, batches: Any, kept: file_reads.KeptRead | None) -> Any:
        """:meth:`_published` for a terminal that gives its batches bare."""
        if kept is None:
            return batches
        # Whichever thread drains them, a store's own included, asks as the org that sent the read.
        sent = contextvars.copy_context()
        return AskedAtEnd(batches, lambda: sent.run(kept.refuse_again, self._state))

    def _admit(
        self, statement: "BoundStatement", authorization: "ExecutionAuthorization | None"
    ) -> file_reads.KeptRead | None:
        """What a synchronous ENGINE terminal asks before its statement is run; what it is to ask
        again once it has (:meth:`_kept_read`)."""
        verify_execution_authorization(authorization, statement)
        refuse_moved(authorization)
        kept = self._kept_read(statement.lowered, authorization)
        self._files_asked(statement.lowered, authorization)
        return kept

    async def execute_engine(
        self,
        statement: "exp.Expr | BoundStatement",
        *,
        session_hints: dict[str, str] | None = None,
        fresh: bool = False,
        conn_kwargs: dict | None = None,
        span_attrs: dict[str, str] | None = None,
        extra_table_attrs: list[dict[str, str]] | None = None,
        authorization: "ExecutionAuthorization | None" = None,
    ) -> QueryResult:
        """ENGINE terminal (REQ-825): execute federated SQL on the bound engine.

        ``fresh=True`` requests a private, freshly-reconnected terminal connection instead of the
        shared one (used by concurrent API-cache materialization that must not share a session) —
        the engine supplies its own reconnection parameters, so callers never touch a raw
        connection.

        ``statement``: a physical tree (a statement with no values) or a statement written with
        its values from its tree (:meth:`bound`); text is refused (:meth:`_statement`).
        ``authorization`` (REQ-1760): what authorizes the call
        (``verify_execution_authorization``); a call that names none is refused (REQ-2302)."""
        bound = self._statement(statement)
        verify_execution_authorization(authorization, bound)
        refuse_moved(authorization)
        read = file_reads.files_read(self.engine, self._state, bound.lowered, authorization)
        kept = None
        if read and isinstance(authorization, SystemAuth):  # :meth:`_kept_read`
            kept = await asyncio.to_thread(file_reads.kept_read, read)
        await file_reads.refuse_async(self._state, read)
        with asked_before_kept(authorization):  # REQ-1914: a write is asked again after its wait
            result = await self._backend.execute(
                self._state,
                bound,
                session_hints=session_hints,
                fresh=fresh,
                conn_kwargs=conn_kwargs,
                span_attrs=span_attrs,
                extra_table_attrs=extra_table_attrs,
            )
        if kept is not None:
            await kept.refuse_again_async(self._state)
        return answer(result, authorization)

    def execute_engine_sync(
        self,
        statement: "exp.Expr | BoundStatement",
        *,
        session_hints: dict[str, str] | None = None,
        authorization: "ExecutionAuthorization | None" = None,
    ) -> ResultStream:
        """SYNCHRONOUS ENGINE terminal — for callers already on a worker thread (Arrow
        Flight, pgwire socketserver, API-response materialization, OTEL compaction) that must
        not touch the event loop. Returns a :class:`ResultStream`: the DuckDB engine streams
        lazily (batched cursor), Trino materializes; consumers that call ``.rows`` buffer
        explicitly. ``session_hints`` carries per-plan session properties (e.g. the FTE
        ``retry_policy`` for non-replayable sources); Trino injects them, native engines ignore
        them exactly as their async ``execute`` does. ``statement``: as :meth:`execute_engine`'s.
        ``authorization``: as :meth:`execute_engine`'s."""
        bound = self._statement(statement)
        kept = self._admit(bound, authorization)
        with asked_before_kept(authorization):  # REQ-1914: a write is asked again after its wait
            result = self._backend.execute_sync(self._state, bound, session_hints=session_hints)
        return self._published(answer(result, authorization), kept)

    def lends(self, statement: "BoundStatement", *, streamed: bool = False) -> bool:
        """REQ-2404: whether the engine reads ``statement`` on a connection its read pool lends
        as a direct PostgreSQL source's pool does, the compiled adapter's kept reads too
        (:meth:`execute_engine_lent`). ``streamed``: its reader takes the rows as they come, so
        they may be more than one batch."""
        return self._backend.lends(self._state, statement, streamed=streamed)

    def names_its_databases(self, statement: "BoundStatement") -> bool:
        """REQ-2404: whether ``statement``, one the engine :meth:`lends`, may call a function or an
        operator its database defines under a name of the engine's own, which has it read as any
        other. Waits for the engine: never called on the event loop."""
        return self._backend.names_its_databases(self._state, statement)

    def execute_engine_lent(
        self,
        statement: "BoundStatement",
        *,
        authorization: "ExecutionAuthorization | None" = None,
    ) -> Any:
        """ENGINE terminal of a statement the engine :meth:`lends` (REQ-2404): read as a direct
        PostgreSQL read is, a ``DirectResultStream`` whose ``libpq_columns`` say how its columns
        are encoded. SYNCHRONOUS, as :meth:`execute_engine_sync`. ``authorization``: as
        :meth:`execute_engine`'s."""
        kept = self._admit(statement, authorization)
        return self._published(self._backend.lent_read(self._state, statement), kept)

    def lent_pool(self) -> Any:
        """REQ-2404: the ``PostgreSQLDriver`` whose lender lends the connections of a read the
        engine :meth:`lends`, to the compiled adapter too."""
        return self._backend.lent_pool(self._state)

    @property
    def keeps_reads(self) -> bool:
        """REQ-2404: whether the compiled adapter keeps the reads of a front it serves on this
        engine."""
        return self._backend.keeps_reads

    @property
    def lends_reads(self) -> bool:
        """REQ-2404: whether it keeps them on connections the engine lends (:meth:`lends`)."""
        return self._backend.lends_reads

    def kept_line(self) -> Any | None:
        """REQ-2404: what the compiled adapter's line of this engine is made for, when the
        engine's own driver runs the reads it keeps (:meth:`execute_engine_kept`); else None."""
        return self._backend.kept_line(self._state)

    def keeps(self, tree: "exp.Expr") -> bool:
        """REQ-2404: whether the engine's own driver runs a kept read of the lowered ``tree``."""
        return self._backend.keeps(self._state, tree)

    def defines(self, tree: "exp.Expr") -> bool:
        """REQ-2404: whether all the lowered ``tree`` calls is the engine's own, or Provisa's
        (``server_functions.acts_on_its_server``)."""
        return self._backend.defines(self._state, tree)

    def execute_engine_kept(
        self,
        statement: "BoundStatement",
        *,
        authorization: "ExecutionAuthorization | None" = None,
    ) -> ResultStream | None:
        """ENGINE terminal of a kept read the engine :meth:`keeps` (REQ-2404), on a thread of the
        compiled adapter's line: the stream :meth:`execute_engine_sync` answers a request with,
        and no span of its own (the adapter writes the request's). None when the request is
        Python's to answer. ``authorization``: as :meth:`execute_engine`'s."""
        verify_execution_authorization(authorization, statement)
        refuse_moved(authorization)
        try:
            asked = self._files_asked(statement.lowered, authorization)
        except (file_reads.TableReadOutsideSource, ParquetRefused):
            return None  # refused by name in Python's answer
        if not asked:
            return None
        result = self._backend.kept_read(self._state, statement)
        return None if result is None else answer(result, authorization)

    def describe_engine_sync(self, statement: "exp.Expr | BoundStatement") -> ResultStream | None:
        """The result SHAPE of governed physical SQL — column names and declared types, zero rows —
        without running the statement (the pgwire Describe, REQ-589). ``None`` when this engine
        cannot describe a statement without running it; the caller then runs it (documented)."""
        bound = self._statement(statement)
        self._files_asked(bound.lowered, None)
        return self._backend.describe_sync(self._state, bound)

    @contextmanager
    def isolated_sync(self):
        """A FRESH, thread-isolated engine connection for background materialization
        (API-response caching) that runs off the event loop and must not share the main
        connection's session across threads. The engine owns provisioning and teardown, so
        callers never open a concrete connection directly."""
        with self._backend.isolated_sync(self._state) as conn:
            yield conn

    async def execute_native(
        self,
        source_pools: Any,
        source_id: str,
        statement: "BoundStatement",
        span_attrs: dict[str, str] | None = None,
        *,
        reports_generated: bool = False,
    ) -> QueryResult:
        """DIRECT terminal (REQ-825): execute on a single reachable source's native driver the
        statement written for it (REQ-913: ``transpile.Lowered.bound``).

        ``span_attrs`` carries the governed plan's OTel attributes so the DIRECT terminal is
        observable on the same footing as ENGINE (REQ-1425). ``reports_generated``: the write's
        connection reports the value it generated (REQ-2167, ``execute_reporting_generated``).
        """
        from provisa.executor.direct import execute_direct

        return await execute_direct(
            source_pools,
            source_id,
            statement,
            span_attrs,
            reports_generated=reports_generated,
        )

    async def write_native[T](
        self,
        source_pools: Any,
        source_id: str,
        statements: "Sequence[BoundStatement]",
        then: Callable[[list[QueryResult]], T],
        span_attrs: dict[str, str] | None = None,
    ) -> T:
        """The DIRECT terminal of several writes to one source, and of ``then`` on their results,
        in one transaction where the source's driver opens one (REQ-039)."""
        from provisa.executor.direct import write_direct

        return await write_direct(source_pools, source_id, statements, then, span_attrs)

    def execute_native_stream(
        self,
        source_pools: Any,
        source_id: str,
        statement: "BoundStatement",
        *,
        run: Callable[[Coroutine[Any, Any, Any]], Any],
    ) -> ResultStream:
        """DIRECT STREAMING terminal (REQ-1190): a lazily-drained row :class:`ResultStream` over a
        single reachable source's server-side cursor.

        SYNCHRONOUS, for the streaming surfaces (pgwire, Flight SQL) that drive it on a worker thread:
        the async source cursor is opened and pumped through ``run`` — which runs a coroutine to
        completion on the caller's event loop (pgwire/Flight: the connection thread's own loop, on
        that thread, REQ-1882) — one fetch batch at a time, so a large DIRECT scan never fully
        materializes (streaming-uniformity Defect 1). The connection/transaction is held for the
        stream's life and released when the row iterator drains (``on_close``). Only valid when
        ``source_pools.supports_stream(source_id)``.

        REQ-2194: a source whose driver fetches Arrow (a :class:`DirectArrowStream`) is handed on
        as an :class:`ArrowStreamResult` of the driver's own record batches, as the ENGINE stream
        is: an encoder reads them as Arrow, and a row consumer has each batch turned into rows as
        it pulls it. Any other source is a row stream of its driver's rows, encoded from its rows
        and never built into Arrow to be encoded (REQ-2195)."""
        from provisa.executor.direct import open_direct_stream
        from provisa.executor.drivers.base import DirectArrowStream
        from provisa.executor.result import ArrowStreamResult, StreamingQueryResult
        from provisa.federation.runtime_support import _STREAM_BATCH_ROWS

        ds = run(open_direct_stream(source_pools, source_id, statement))

        released = [False]

        def _release() -> None:
            # Free the eagerly-opened server-side cursor exactly once — invoked by the stream's
            # on_release both on drain-to-exhaustion (via _finish) and on an early schema-only
            # close(). The generator's finally alone is insufficient: a schema probe never iterates
            # it, so its finally never runs.
            if released[0]:
                return
            released[0] = True
            run(ds.close())

        if isinstance(ds, DirectArrowStream):
            arrow_ds = ds

            def _arrow_batches() -> Any:
                try:
                    while True:
                        batch = run(arrow_ds.fetch_arrow())
                        if batch is None:
                            return
                        yield batch
                finally:
                    _release()

            return ArrowStreamResult(
                arrow_ds.schema,
                _arrow_batches(),
                arrow_ds.column_types,
                to_rows=arrow_ds.to_rows,
                on_release=_release,
            )

        def _batches() -> Any:
            try:
                while True:
                    chunk = run(ds.fetch(_STREAM_BATCH_ROWS))
                    if not chunk:
                        return
                    yield chunk
            finally:
                _release()

        return StreamingQueryResult(
            _batches(),
            column_names=ds.column_names,
            column_types=ds.column_types,
            on_release=_release,
        )

    def execute_pg_passthrough(
        self,
        source_pools: Any,
        source_id: str,
        sql: str,
        params: list | None,
        result_formats: list[int],
        *,
        described_oids: list[int] | None,
    ) -> ResultStream:
        """REQ-1863: like :meth:`execute_native_stream`, but for a DIRECT-route source that is
        itself PostgreSQL — each "row" the returned stream yields is a :class:`RawDataRowBytes`
        (a complete, wire-framed DataRow message from the source, forwarded unmodified) instead of
        a decoded tuple. The read runs on ONE connection borrowed from the source's own pool, on
        the calling thread. ``described_oids`` are the type OIDs the client was told at Describe
        (None when the statement was not described). Only valid when
        ``source_pools.dialect_for(source_id)`` is postgres; callers catch :class:`PassthroughError`
        (the passthrough does not apply) and take :meth:`execute_native_stream`."""
        from provisa.pgwire.pg_passthrough import open_passthrough

        driver = source_pools.get(source_id)
        return self._pg_passthrough_stream(
            open_passthrough(
                driver.borrow_raw, sql, list(params or []), result_formats, described_oids
            )
        )

    def execute_pg_engine_passthrough(
        self,
        sql: str,
        params: list | None,
        result_formats: list[int],
        *,
        tree: "exp.Expr",
        described_oids: list[int] | None,
        authorization: "ExecutionAuthorization | None" = None,
    ) -> ResultStream:
        """Like :meth:`execute_pg_passthrough`, but for the ENGINE route when the bound federation
        engine ITSELF is Postgres (REQ-904, ``PROVISA_ENGINE=pg``) — pgwire and the engine both
        speak real Postgres wire protocol end to end, so the same raw-DataRow-forwarding mechanism
        applies, on one connection borrowed from the engine runtime's own read pool. Callers catch
        :class:`PassthroughError` (the passthrough does not apply) and take the
        ``execute_engine_sync`` decode/re-encode path; a :class:`PassthroughFailure` fails the
        request (REQ-1863). ``authorization``: the governed plan's (REQ-2302). ``tree``: the
        plan's physical tree, which ``sql`` is the render of."""
        from provisa.pgwire.pg_passthrough import PassthroughError, open_passthrough

        verify_governed_authorization(authorization)
        refuse_moved(authorization)
        if not self._files_asked(tree, authorization):
            raise PassthroughError("a files source it reads is attached first")

        # REQ-1867: the passthrough runs the statement on a raw connection, past the runtime's own
        # per-statement preparation, so in-place reads it names are re-pointed here first.
        with asked_before_kept(authorization):  # REQ-1914: a write is asked again after its wait
            self._backend.refresh_live_relations(self._state, sql)
            result = self._pg_passthrough_stream(
                open_passthrough(
                    lambda: self._backend.borrow_raw_pg_connection(self._state),
                    sql,
                    list(params or []),
                    result_formats,
                    described_oids,
                )
            )
        return answer(result, authorization)

    def _pg_passthrough_stream(self, pr: Any) -> ResultStream:
        """An opened passthrough's cursor as a lazily-drained :class:`ResultStream` of
        :class:`RawDataRowBytes` batches — shared by the DIRECT and ENGINE passthrough entrypoints."""
        from provisa.executor.result import DataRowStreamResult
        from provisa.federation.runtime_support import _STREAM_BATCH_ROWS
        from buenavista.core import RawDataRowBytes

        def _batches() -> Any:
            try:
                while True:
                    try:
                        chunk = pr.cursor.fetch(_STREAM_BATCH_ROWS)
                    except Exception:
                        # A mid-stream failure reaches the client as its request's error; log it
                        # here too so it is never visible only on the client's side.
                        log.exception("[PASSTHROUGH] mid-stream fetch failed")
                        raise
                    if not chunk:
                        return
                    yield [RawDataRowBytes(msg) for msg in chunk]
            finally:
                pr.cursor.close()

        return DataRowStreamResult(
            _batches(),
            column_names=pr.column_names,
            column_types=pr.column_types,
            on_release=pr.cursor.close,
        )

    # -- engine-native metadata (REQ-825/840): introspection through the abstraction ----------

    def introspect_by_catalog(self, catalog: str, schema: str, table: str) -> dict[str, str]:
        """Column types keyed by the engine's PHYSICAL catalog name (not source id) — the
        sync introspection seam used by the compile-time type cache."""
        return _as_stored(self._backend.introspect_by_catalog(self._state, catalog, schema, table))

    def introspect_columns(self, source: Any, schema_name: str, table_name: str) -> dict[str, str]:
        """Column types as the BOUND ENGINE reports them for a registered table — the single
        introspection seam. Every engine answers in its own type system, and all engine-specific
        access lives in the engine's backend, so callers never reference a concrete engine. Returns
        ``{column_name: type_name}``; an engine that cannot introspect live returns ``{}``.

        A decimal's precision and scale reach the model here (REQ-1961): each engine prints them
        its own way, and what is handed on is the one stored spelling."""
        return _as_stored(
            self._backend.introspect_columns(self._state, source, schema_name, table_name)
        )

    def introspect_schemas(self, source: Any) -> list[str] | None:
        """REQ-1673: the schemas of a source's database as the bound engine sees them, with no table
        registered yet (a native engine attaches the raw source). ``None`` = no seam on this engine;
        the caller lists through the engine's catalog SQL."""
        return self._backend.introspect_schemas(self._state, source)

    def introspect_tables(self, source: Any, schema_name: str) -> list[str] | None:
        """REQ-1673: the tables of one schema of a source's database (see introspect_schemas)."""
        return self._backend.introspect_tables(self._state, source, schema_name)

    def sample_attached(
        self,
        source: Any,
        schema_name: str,
        table_name: str,
        read: "Callable[[exp.Table], exp.Select]",
    ) -> list[tuple] | None:
        """REQ-2282: the rows ``read`` takes of a table not registered yet, through an attach of
        its source made for this one read. ``None`` = the engine has no such attach of it."""
        return self._backend.sample_attached(self._state, source, schema_name, table_name, read)

    # -- source lifecycle (REQ-825/840): registration/analyze through the abstraction --------

    def register_source(
        self,
        source: Any,
        resolved_password: str,
        catalog_name: str | None = None,
        *,
        made_at: int,
    ) -> None:
        """Provision a registered source ON THE BOUND ENGINE (the engine creates a dynamic catalog;
        native engines attach lazily). The only place source→engine provisioning happens.

        ``catalog_name`` (REQ-1266) is the physical catalog name to register under — supplied,
        org-prefixed, for a non-default org so identically-named sources across orgs never collide.
        ``None`` → the engine derives the bare name from ``source.id`` (default-org behavior).
        ``made_at`` (REQ-1914): the ``model`` stamp ``source`` was read no earlier than: a catalog
        made from newer rows is never pointed back to it."""
        self._backend.register_source(
            self._state, source, resolved_password, catalog_name, made_at=made_at
        )

    def drop_source(self, source_id: str, catalog_name: str | None = None) -> None:
        """Deprovision a source on the bound engine. ``catalog_name`` (REQ-1266): the org-prefixed
        physical catalog to drop; ``None`` → bare name from ``source_id``."""
        self._backend.drop_source(self._state, source_id, catalog_name)

    def release_source(self, source_id: str, catalog_name: str) -> None:
        """REQ-1914: the source's connection has changed: the engine's attach of it made of the
        one before goes, and the next statement that reads the source attaches it anew."""
        self._backend.release_source(self._state, source_id, catalog_name)

    def analyze(self, source: Any, tables: list, catalog_name: str | None = None) -> None:
        """Refresh engine statistics for a source's tables (best-effort, behind the seam).
        ``catalog_name`` (REQ-1266): the org-prefixed physical catalog; ``None`` → bare."""
        self._backend.analyze(self._state, source, tables, catalog_name)

    # -- engine lifecycle (REQ-825/840): boot / watchdog / reload / readiness through the seam --

    def is_connected(self) -> bool:
        """Whether the bound engine's terminal connection is live. Generic readiness gate — native
        engines run in-process and are always connected."""
        return self._backend.is_connected(self._state)

    def cache_catalog(self) -> str | None:
        """The catalog the API-result cache lives in for the bound engine (``None`` = the source's
        own engine catalog; an ephemeral engine returns its attached materialization-store catalog)."""
        return self._backend.cache_catalog(self._state)

    def names_its_store(self, catalog: str) -> bool:
        """Whether ``catalog`` is the one the bound engine names its own store by."""
        return self._backend.names_its_store(self._state, catalog)

    def materialize_store_dsn(self) -> str:
        """The materialization-store DSN — where landed source data is WRITTEN, through the write
        face (store_writer.land), never through the engine. A store MUST exist (engine invariant);
        this raises if none is configured. The engine only READS the landed replica back."""
        return self.engine.materialize_store()

    def materialize_store_target(self, org_id: str) -> tuple[str, str]:
        """The (catalog, schema) an MV materializes into for the bound engine — delegated to the
        backend. Native engines (DuckDB/Databricks/BigQuery) target their attached store; own-store
        engines (Postgres/Trino) the Postgres store default. Never a hardcoded catalog."""
        return self._backend.materialize_store_target(self._state, org_id)

    def provision(self, ops_views: list) -> None:
        """Boot-time: connect the engine terminal and seed the OTel ops store (no-op for native
        engines, whose telemetry lands in the dedicated ops store)."""
        self._backend.provision(self._state, ops_views)

    def connect_terminal(self) -> None:  # REQ-1900
        """Per worker: connect this process to an engine terminal its launch has already
        provisioned (see ``provisa.core.boot_lock``) — the connection without the catalog and
        ops-store seeding ``provision`` does. No-op for native engines."""
        self._backend.connect_terminal(self._state)

    async def reconcile_landed_tables(self) -> list[tuple[str, str]]:
        """Converge the store's landing schema for MATERIALIZED tables and attach their read views
        (REQ-846/932) — the schema-currency controller. Driven at boot and after (re)registration;
        convergent + idempotent. No-op on a broad federator. Returns the reconciled (source, table).

        REQ-1730: followed by ``refresh_landed_views`` — an engine whose reconcile wrote the change
        by dialing its store directly, bypassing the engine's own connection (Trino/store_writer),
        may cache that connector's metadata and need an explicit nudge to see it. No-op on an
        engine (DuckDB) whose reconcile writes through its OWN connection, which already sees its
        own state live. In a ``finally``, not sequenced after: one table's landing_worklist entry
        raising (a stale row, a schema drift the store rejects) must not skip refresh_landed_views
        for every OTHER table already reconciled before it — the two are independent concerns, and
        every caller of this method already treats the whole call as best-effort (REQ-846/932's
        own callers log-and-continue on failure here, never let it abort boot or registration)."""
        from provisa.federation.registry_view import registered_sources
        from provisa.federation.source_vault import org_vault

        try:
            # REQ-1695: the reconcile runs the engine's attach walk, which dials every registered
            # source; it runs at boot and after a registration, outside any statement, so the
            # vault of the org the sources are registered in is bound here.
            async with org_vault(self._state, await registered_sources(self._state)):
                reconciled = await self._backend.reconcile_landed_tables(self._state)
        finally:
            await self._backend.refresh_landed_views(self._state)
        return reconciled

    async def land_source_table(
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
        """Land a source's ``rows`` into the materialization store through the write face — delegated
        to the backend so an embedded single-connection store (DuckDB, REQ-989) writes through the
        engine's own connection instead of a second connection onto the same file."""
        # REQ-2087: the rows are not yet read by the role's rules.
        with source_errors(of_a_role=True):
            return await self._backend.land_source_table(
                self._state,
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
        """Whether the bound engine's store takes rows as an Arrow batch (REQ-990)."""
        return self._backend.takes_arrow

    async def append_arrow(
        self,
        *,
        schema: str,
        table: str,
        columns: Sequence[tuple[str, str]],
        batch: pa.RecordBatch,
    ) -> None:
        """Append ``batch`` to the store table ``schema.table`` as the bound engine's store takes
        a bulk load, no value of it written into a statement (REQ-990, REQ-2404)."""
        with source_errors(of_a_role=True):  # REQ-2087, as land_source_table
            await self._backend.append_arrow(
                self._state, schema=schema, table=table, columns=columns, batch=batch
            )

    def replica_address(self, *, source_id: str, schema_name: str, table_name: str) -> Any:
        """Where the replica of a source table lives in the bound engine's store (REQ-1912) —
        delegated to the backend, for a caller that holds the runtime and not the backend."""
        return self._backend.replica_address(
            self._state, source_id=source_id, schema_name=schema_name, table_name=table_name
        )

    async def place_rows(self, placed: Sequence[PlacedRows], *, reason: str) -> None:
        """Put ``placed`` in place in the bound engine's store in one step -- delegated to the
        backend (``EngineBackend.place_rows``)."""
        await self._backend.place_rows(self._state, self, placed, reason=reason)

    async def write_store(
        self, statements: Sequence[exp.Expr], placed: Sequence[PlacedRows], *, reason: str
    ) -> None:
        """Run ``statements``, over the bound engine's store alone, then put ``placed`` in place --
        delegated to the backend (``EngineBackend.write_store``)."""
        await self._backend.write_store(self._state, self, statements, placed, reason=reason)

    def store_commit(self) -> "Callable[[Sequence[exp.Expr]], None] | None":
        """What commits statements over the bound engine's store together, or None -- delegated to
        the backend (``EngineBackend.store_commit``)."""
        return self._backend.store_commit(self._state)

    async def lays_out_placed_rows(self, *, schema: str, table: str) -> bool:
        """Whether the standing table ``schema.table`` takes rows put in place in one step --
        delegated to the backend (``EngineBackend.lays_out_placed_rows``)."""
        return await self._backend.lays_out_placed_rows(self._state, schema=schema, table=table)

    async def landed_table_exists(self, *, schema: str, table: str) -> bool:
        """Whether ``schema.table`` has been landed, from the catalog of the store it lands in
        (REQ-318) -- delegated to the backend. Absent is False; a failed read raises."""
        return await self._backend.landed_table_exists(self._state, schema=schema, table=table)

    async def analyze_landed_table(self, *, catalog: str | None, schema: str, table: str) -> None:
        """Planner statistics on a landed table, collected where the table lives (REQ-1688) —
        delegated to the backend."""
        await self._backend.analyze_landed_table(
            self._state, catalog=catalog, schema=schema, table=table
        )

    async def apply_change_group(self, group: list[Any]) -> None:
        """Apply the changes of several landed tables that belong together
        (``federation.change_group``): in the order given, and in one transaction where the
        store has one across tables. Delegated to the backend, as ``apply_cdc_events`` is."""
        await self._backend.apply_change_group(self._state, group)

    async def apply_cdc_events(
        self,
        *,
        schema: str,
        table: str,
        columns: list[tuple[str, str]],
        pk_columns: list[str],
        events: list,
        row_materialize: bool = False,
        node: str | None = None,
    ) -> dict[str, Any]:
        """Apply CDC change events (insert/update -> upsert by PK, delete -> tombstone) to a landed
        table (REQ-1733) — delegated to the backend so an embedded single-connection store (DuckDB,
        REQ-989) writes through the engine's own connection instead of a second connection onto the
        same file.

        REQ-1865: when the target table is ``row_materialize`` (``row_materialize=True``, ``node``
        its event-graph node, ``events.nodes.source_node``), this does NOT call the ordinary upsert-every-event path —
        see design doc section 5. Instead it filters ``events`` to PKs already present in the row
        cache and posts a background ``row_refresh`` work item for exactly those keys; a key not
        already cached is dropped before any fetch is even considered."""
        if row_materialize:
            assert node is not None  # caller-side invariant: row_materialize implies a known node
            from provisa.federation.row_materialize_cdc import handle_row_materialize_cdc

            return await handle_row_materialize_cdc(
                self._state, pk_columns=pk_columns, events=events, node=node
            )
        return await self._backend.apply_cdc_events(
            self._state,
            schema=schema,
            table=table,
            columns=columns,
            pk_columns=pk_columns,
            events=events,
        )

    async def reconcile_mv_table(
        self,
        *,
        schema: str,
        table: str,
        columns: list[tuple[str, str]],
        pk_columns: list[str] | None = None,
    ) -> str:
        """Converge an MV's OWN store table to its output ``columns`` (REQ-970) — delegated to the
        backend."""
        return await self._backend.reconcile_mv_table(
            self._state, schema=schema, table=table, columns=columns, pk_columns=pk_columns
        )

    async def reconcile_mv_metadata(
        self, *, schema: str, table: str, pk_columns: list[str] | None = None
    ) -> None:
        """REQ-1652/1654/1655: converge an MV store table's keys, descriptions and tags right after
        the table itself is created or refreshed -- delegated to the backend; a store that holds no
        informational constraints does nothing."""
        await self._backend.reconcile_mv_metadata(
            self._state, schema=schema, table=table, pk_columns=pk_columns
        )

    def view_indexer(self, schema: str, table: str) -> Any:
        """How the view stored at ``schema.table`` in this engine's materialization store gets its
        indexes after it lands (REQ-2015): the indexer a replica in that store gets, or None for a
        store that keeps no secondary index."""
        from provisa.federation.replica_address import ReplicaAddress

        return self._backend.replica_indexer(
            self._state, address=ReplicaAddress(schema=schema, table=table)
        )

    def mv_store_broker(self) -> Any:
        """The store broker an MV refresh writes through instead of engine SQL, or ``None``
        (REQ-1901) — delegated to the backend."""
        return self._backend.mv_store_broker(self._state)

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
        outcome (REQ-965) — delegated to the backend."""
        return await self._backend.persist_mv_table(
            self._state,
            schema=schema,
            table=table,
            columns=columns,
            rows=rows,
            persist=persist,
            pk_columns=pk_columns,
            match_floor=match_floor,
        )

    async def provision_infra(self) -> None:
        """Boot-time engine-terminal infra (Arrow Flight proxy, object store, results schema).
        No-op for a native engine."""
        await self._backend.provision_infra(self._state)

    async def watchdog(self) -> None:
        """Liveness watchdog for the engine terminal (no-op when there is no external process)."""
        await self._backend.watchdog(self._state)

    def coordinator_start(self, *, fresh: bool = False) -> str:
        """Which start of the engine answers the terminal now (``""`` for a native engine); a
        change means the catalogs the terminal issued are gone."""
        return self._backend.coordinator_start(self._state, fresh=fresh)

    def answering_start(self) -> str | None:  # REQ-1900
        """Which start of the engine answers now, asked once without waiting (``None``: none)."""
        return self._backend.answering_start(self._state)

    async def reload_catalog(self, catalog: str, ops_views: list) -> dict:
        """Reload an engine catalog without a restart (native engines have no dynamic catalog)."""
        return await self._backend.reload_catalog(self._state, catalog, ops_views)

    def classify_error(self, exc: Exception) -> str | None:
        """Map an engine driver exception to an engine-agnostic category (``"connection"`` → 503,
        ``"query"`` → 400, ``None`` → caller default) so generic request handlers select an HTTP
        status without importing engine-specific exception types."""
        return self._backend.classify_error(exc)

    def refusal_of(self, exc: Exception) -> Any:
        """What the engine cannot answer because of what it is, said by name (REQ-778), else
        None (``EngineBackend.refusal_of``)."""
        return self._backend.refusal_of(exc)

    def write_config(self, config_path: str) -> None:
        """Lifecycle: render the engine's cluster config from platform config (no-op for native)."""
        self._backend.write_config(self._state, config_path)

    def configure_session(self, server_cfg: dict) -> None:
        """Lifecycle: set engine session hints from server config (no-op for native)."""
        self._backend.configure_session(self._state, server_cfg)

    def polling_provider(self, catalog: str, schema: str, table: str, watermark_column: str):
        """A change-data polling provider for the engine, or ``None`` when it offers none."""
        return self._backend.polling_provider(self._state, catalog, schema, table, watermark_column)

    def bind_terminal(self) -> None:
        """Lifecycle (REQ-1043/REQ-1244): store the terminal's connection parameters WITHOUT
        connecting, so a sleeping dedicated cluster is woken only by the first real query
        (wake-on-traffic). No-op for in-process engines."""
        self._backend.bind_terminal(self._state)

    def open(self) -> None:
        """Lifecycle: a lifespan starts serving on this engine (``EngineBackend.open``)."""
        self._backend.open(self._state)

    def close(self) -> None:
        """Lifecycle: tear down the engine terminal; a native engine closes its runtime and
        refuses work until it is opened again (``NativeEngineBackend.close``)."""
        self._backend.close(self._state)

    def register_kafka_catalog(self, kafka_source: dict, catalog: str) -> None:
        """Register a Kafka source as an engine catalog under its org-qualified ``catalog``
        (no-op for native engines)."""
        self._backend.register_kafka_catalog(self._state, kafka_source, catalog)

    def reseed_ops(self, ops_views: list) -> None:
        """Idempotently re-seed the OTel ops store (self-heal after reconcile); no-op for native."""
        self._backend.reseed_ops(self._state, ops_views)

    def cluster_diagnostics(self) -> tuple[bool, int, int]:
        """Engine health for the admin system-health view: ``(connected, workers, active_workers)``."""
        return self._backend.cluster_diagnostics(self._state)

    def writes_result(self, output_format: str) -> bool:
        """Whether this engine writes a result in ``output_format`` to an object store itself
        (REQ-1194, the backend's ``result_formats``) and is connected to do it now -- a
        coordinator that is asleep has no connection to run the write on."""
        return (
            output_format.lower() in self._backend.result_formats
            and self._backend.writes_results_now()
            and self._backend.is_connected(self._state)
        )

    def ctas_redirect(
        self,
        physical: exp.Expr,
        output_format: str,
        values: Sequence[object],  # object-ok: the statement's bound values
        *,
        authorization: "ExecutionAuthorization | None" = None,
    ) -> dict:
        """Execute a query as CTAS-to-object-store and return the redirect manifest
        (engine-specific). ``authorization``: the governed plan's whose result it writes
        (REQ-2302). ``physical``: the statement's physical tree (:meth:`physical_tree`),
        written around at execute time with ``values`` (``$1`` first) (REQ-913)."""
        from provisa.transpiler.bind_style import BoundStatement

        verify_governed_authorization(authorization)
        refuse_moved(authorization)
        kept = self._kept_read(physical, authorization, written=True)
        self._files_asked(physical, authorization)
        with asked_before_kept(authorization):  # REQ-1914: a write is asked again after its wait
            # The role's statement as the backend writes it inside its own CTAS: an error is told
            # by the text it wrote. Its text alone, with no tree: the error can be the results
            # store's, not the statement's, so the statement is never read as the whole of it.
            written = self.bound(physical, values)
            with source_errors(BoundStatement(written.text, (), None), of_a_role=True):
                result = self._backend.ctas_redirect(self._state, physical, output_format, values)
        return self._published(answer(result, authorization), kept)

    def writes_result_file(self, output_format: str) -> bool:
        """Whether this engine writes a result in ``output_format`` to a file on this host itself
        (REQ-1195, the backend's ``local_result_formats``)."""
        return output_format.lower() in self._backend.local_result_formats

    def write_result_file(
        self,
        statement: "BoundStatement",
        output_format: str,
        path: str,
        *,
        authorization: "ExecutionAuthorization | None" = None,
    ) -> int:
        """Execute a query and have the engine write its result to ``path``; the rows written
        (REQ-1195). ``statement``: written with its values (:meth:`bound`). ``authorization``:
        the governed plan's whose result it writes (REQ-2302)."""
        verify_governed_authorization(authorization)
        refuse_moved(authorization)
        kept = self._kept_read(statement.lowered, authorization, written=True)
        self._files_asked(statement.lowered, authorization)
        with asked_before_kept(authorization):  # REQ-1914: a write is asked again after its wait
            with source_errors(statement):
                result = self._backend.write_result_file(
                    self._state, statement, output_format, path
                )
        return self._published(answer(result, authorization), kept)

    # -- engine-specific transports (REQ-825): designed, capability-gated ENGINE terminals ----

    def execute_engine_arrow(
        self,
        statement: "exp.Expr | BoundStatement",
        *,
        authorization: "ExecutionAuthorization | None" = None,
    ) -> pa.Table:
        """ENGINE terminal returning a materialized Arrow table (requires ARROW capability).

        Synchronous: consumers (Flight server, COPY-to) call it from handler threads and off-load
        to executors themselves. The transport call is blocking (REQ-143, REQ-144).
        ``authorization``: as :meth:`execute_engine`'s.
        """
        self.require(EngineCapability.ARROW)
        bound = self._statement(statement)
        kept = self._admit(bound, authorization)
        with asked_before_kept(authorization):  # REQ-1914: a write is asked again after its wait
            result = self._backend.execute_arrow(self._state, bound)
        return self._published(answer(result, authorization), kept)

    def execute_engine_stream(
        self,
        statement: "exp.Expr | BoundStatement",
        *,
        authorization: "ExecutionAuthorization | None" = None,
    ):
        """ENGINE terminal returning ``(schema, RecordBatch generator)`` for lazy streaming.

        Requires the ARROW_STREAM capability. Synchronous: the caller drives the lazy reader, so
        the full result is never materialized (REQ-145). ``authorization`` (REQ-1760): as
        :meth:`execute_engine`'s — an MV refresh streaming its SELECT proves its identity the same
        way.
        """
        self.require(EngineCapability.ARROW_STREAM)
        bound = self._statement(statement)
        kept = self._admit(bound, authorization)
        with asked_before_kept(authorization):  # REQ-1914: a write is asked again after its wait
            schema, batches = self._backend.execute_stream(self._state, bound)
        return schema, self._published_batches(answer_stream(batches, authorization), kept)

    def execute_engine_read(
        self,
        statement: "exp.Expr | BoundStatement",
        *,
        kept: bool,
        authorization: "ExecutionAuthorization | None" = None,
    ) -> ResultStream:
        """ENGINE terminal of a surface that streams Arrow and keeps the answer for the others
        (Flight SQL, REQ-1867): as :meth:`execute_engine_stream`, but as the engine gave it,
        before anything its Arrow clients' types would lose, with what builds its rows.
        ``cache.raw_sql.arrow_client_stream`` gives an Arrow client's form of it. Rows, for an
        engine that has no Arrow of its own. ``kept``: the response cache keeps the answer, so it
        is read as every other protocol's miss is, by the driver that gives them their values.
        ``authorization``: as :meth:`execute_engine`'s."""
        self.require(EngineCapability.ARROW_STREAM)
        bound = self._statement(statement)
        stored = self._admit(bound, authorization)
        with asked_before_kept(authorization):  # REQ-1914: a write is asked again after its wait
            result = self._backend.execute_read(self._state, bound, kept=kept)
        return self._published(answer(result, authorization), stored)

    async def execute(
        self,
        decision: "RouteDecision",
        sql: str,
        params: list | None = None,
        *,
        source_pools: Any,
        session_hints: dict[str, str] | None = None,
        conn_kwargs: dict | None = None,
        span_attrs: dict[str, str] | None = None,
        extra_table_attrs: list[dict[str, str]] | None = None,
        authorization: "ExecutionAuthorization | None" = None,
    ) -> QueryResult:
        """Dispatch a decided route to its terminal: DIRECT native driver, else ENGINE (REQ-825).
        ``sql`` is PostgreSQL SQL on both routes, its values ``params`` (``$1`` first): on the
        DIRECT route lowered for the source and written for its driver (``SourcePool.bound``), on
        the ENGINE route lowered to the engine's physical tree (:meth:`physical_tree`) and written
        for its driver (:meth:`bound`) (REQ-913)."""
        from provisa.transpiler.router import Route

        if (
            decision.route == Route.DIRECT
            and decision.source_id
            and source_pools.has(decision.source_id)
        ):
            statement = source_pools.bound(decision.source_id, sql, params or [])
            return await self.execute_native(
                source_pools, decision.source_id, statement, span_attrs
            )
        physical = self.physical_tree(sql, generated=False)
        return await self.execute_engine(
            self.bound(physical, params or []),
            session_hints=session_hints,
            conn_kwargs=conn_kwargs,
            span_attrs=span_attrs,
            extra_table_attrs=extra_table_attrs,
            authorization=authorization,
        )


def _as_stored(reported: dict[str, str]) -> dict[str, str]:
    """Column types an engine reported, each as the model stores it: a sized decimal in the one
    canonical spelling (``core.numeric_type``), every other type as reported (REQ-1961)."""
    from provisa.core.numeric_type import stored_type_of

    return {column: stored_type_of(type_name) for column, type_name in reported.items()}
