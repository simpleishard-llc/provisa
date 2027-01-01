# Copyright (c) 2026 Kenneth Stott
# Canary: 7af90b07-3f44-46a1-af0a-52965cc3470c
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""NativeEngineBackend — the shared in-process execution + materialization-store cache terminal for
every native federation engine (duckdb / clickhouse / pg / sqlalchemy) (REQ-825/840/844).

A native engine holds ONE persistent runtime into which every registered table is exposed, and runs
governed physical SQL against it. API results a source cannot reach live are cached into the engine's
materialization store (attached through the runtime) — never a transient store, never inline-as-
fallback; a missing store is the engine's hard invariant error.

This base owns the entire lifecycle. A subclass provides only its engine-specific runtime via
``_new_runtime()`` (and the driver error type it raises on an unreachable table). The runtime is a
small protocol:

    connection                        -> the underlying DBAPI-ish connection (cache terminal writes)
    run(sql, params) -> QueryResult   -> execute physical SQL (async)
    run_sync(sql, params)             -> the same, synchronous
    ensure_materialize_attached()     -> attach the materialization store; return its catalog alias
    attach_source(source)             -> expose a registered table at its catalog-physical name
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Hashable
from contextlib import contextmanager
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

from provisa.executor.session import EngineSession
from provisa.federation.execution_auth import before_kept
from provisa.federation.attach_connection import (
    AttachedElsewhere,
    MovedOn,
    attaching,
    connection_of,
    is_prods,
    refuse_moved_on,
)
from provisa.federation.backend import EngineBackend, SourceNotAttached, names_read, reads_table
from provisa.federation.engine import UnreachableSource
from provisa.federation.pgwire_replica import SourceStillStartingError, server_start_errors
from provisa.federation.runtime_support import EngineClosed
from provisa.otel_compat import get_tracer as _get_tracer
from provisa.observability.system_statement import without_values
from provisa.otel_compat import stage as _stage
from provisa.core.url_redaction import shown_address  # REQ-1575
from provisa.security import redaction
from provisa.security.source_errors import SourceBatches, source_errors, told_stream

_tracer = _get_tracer(__name__)

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence

    import pyarrow as pa
    from sqlalchemy.engine import URL

    from provisa.executor.result import QueryResult, ResultStream
    from provisa.transpiler.bind_style import BoundStatement

_log = logging.getLogger(__name__)

# Seeded system sources that name no attachable remote, so attach_source must never see them.
#
# - provisa-admin is the control plane itself; on the native tier its catalog comes from
#   attach_control_plane (below), which owns the whole `provisa_admin` catalog for both the SQLite
#   and Postgres backends. The seeded row carries the control plane's dialect and address but no
#   `path`, so a SQLite deployment attached the literal string "None" as a database file — DuckDB
#   created that file, and every later information_schema scan (which reads every attached catalog)
#   failed with "file is not a database".
# - __derived__ is the virtual-view sentinel: "the sentinel has no address of its own"
#   (api/startup_seed.py). Its rows are compiler-emitted views, never a remote database.
# - provisa-otel, on a native engine, is the ops signals the engine lands itself (REQ-862), defined
#   at otel.signals.<table> over its telemetry folder (signal_views, below). Its seeded row names
#   no Iceberg location, so an attach as a source scanned iceberg_scan('None') and failed.
_NO_REMOTE_SOURCE_IDS = frozenset({"provisa-admin", "__derived__", "provisa-otel"})

# Attach refusals that are the declared state of an (engine, source type) pair — the engine has no
# connector for the type (UnreachableSource, REQ-841). A source whose connector simply has no live
# attach is now decided up front from its reach (``reads_in_place``) and never attempts an attach,
# so a missing details key is a real bug, not a declared refusal. They cannot change until the
# registry does.
_DECLARED_REFUSALS: tuple[type[BaseException], ...] = (UnreachableSource,)

#: Seconds an incomplete walk waits before it is walked again. A table a driver error left
#: unattached (an offline source; an Iceberg table with no metadata yet) used to be attempted --
#: and logged -- by every statement: hundreds of times an hour for a table nothing reads. A
#: statement that reads the table does not wait: it attaches it again itself (``_reading``).
_ATTACH_RETRY_S = 60.0


def libpq_dsn(url: "URL") -> str:
    """A SQLAlchemy PostgreSQL URL as the libpq keyword DSN DuckDB's postgres extension takes.

    The embedded control plane of REQ-1535 has no host in the netloc: pgserver listens on a unix
    socket, and the socket directory and the port it names the socket file after are carried in the
    query (``postgresql+psycopg:///provisa?host=/dir&port=54321``) because that is the only place
    asyncpg reads them from. Reading the netloc alone yields ``host=None port=None`` and libpq
    refuses the DSN outright, so both places are read here — the query first, since a URL that
    carries them there is the one that means them.
    """

    def _q(name: str) -> str | None:
        value = url.query.get(name)  # a SQLAlchemy multi-valued query param can be a tuple
        return value[0] if isinstance(value, tuple) else value

    host = _q("host") or url.host
    port = _q("port") or url.port
    if not host or not port:
        lacks = "port" if host else "host"
        raise ValueError(
            f"control-plane URL names no {lacks} to attach: {shown_address(url.render_as_string())}"
        )
    parts = [f"host={host}", f"port={port}", f"dbname={url.database}", f"user={url.username}"]
    if url.password:
        parts.append(f"password={url.password}")
    return " ".join(parts)


def _same_registry(
    walked: tuple[Any, Any, Any, Any] | None, registry: tuple[Any, Any, Any, Any]
) -> bool:
    return walked is not None and all(a is b for a, b in zip(walked, registry, strict=True))


@dataclass
class _OrgWalk:
    """One org's walk of its registry on this engine. Several orgs are served by one engine (the
    deployment's org beside a demo template or sandbox on an engine of its own, REQ-2006), each
    from a registry of its own: a walk stands for the org that made it, so serving one org never
    sends the next statement of another to walk again."""

    # The registry state the last walk covered: the identities of (config, runtime_sources,
    # tables, model_db). A schema rebuild REPLACES those objects (app.py publishes a new source
    # map and a new table list; nothing mutates them in place), so an unchanged identity means
    # there is nothing new to attach and the walk is skipped.
    registry: tuple[Any, Any, Any, Any] | None = None
    # When an incomplete walk is walked again (``_ATTACH_RETRY_S``); None for a complete one,
    # which is walked again only when the registry changes.
    retry_at: float | None = None
    # Tables whose attach was refused for a DECLARED reason in the registry state ``refused_in``
    # (a source type this engine lands instead of attaching, REQ-841). Not retried until the
    # registry changes. A driver error is not remembered: an offline source is retried once the
    # walk's retry interval has passed.
    refused: set[tuple[str, str, str, str]] = field(default_factory=set)
    refused_in: tuple[Any, Any, Any, Any] | None = None


@dataclass
class _Attached:
    """The connection one source's attach was made of (REQ-1914)."""

    # As registered: what a walk compares first, so an unchanged source's secrets are not resolved.
    written: str
    # With its secrets resolved: the same connection may be written in two ways.
    resolved: str
    # The source as the runtime was given it, to remove its attach by.
    source: Any


def _mongo_column_fields(tables: list[Any]) -> dict[tuple[str, str, str], list[tuple[str, str]]]:
    """{(source_id, schema, table): [(field, column), ...]} for every registered table's column
    whose ``path`` names a document field other than its name -- a config Table or a
    registered-table row. The field is as DuckDB's mongo extension names it, a nested path joined
    with ``_`` (``specs.battery_hours`` is ``specs_battery_hours``); the attach exposes it under
    the column's name (#266). Only a MongoDB table's attach reads it."""
    fields: dict[tuple[str, str, str], list[tuple[str, str]]] = {}
    for table in tables:
        row = table if isinstance(table, dict) else vars(table)
        renamed = []
        for column in row.get("columns") or []:
            col = column if isinstance(column, dict) else vars(column)
            name = col.get("column_name") or col.get("name")
            path = col.get("path")
            if path and name and path.replace(".", "_") != name:
                renamed.append((path.replace(".", "_"), name))
        if renamed:
            fields[(row["source_id"], row["schema_name"], row["table_name"])] = renamed
    return fields


def runtime_args(
    statement: BoundStatement,
) -> tuple[str, list[object] | dict[str, object] | None]:
    """What a native runtime that takes text (:attr:`NativeEngineBackend.runtime_reads_tree`
    false) runs ``statement`` with: its text and its values as the engine's driver takes them
    (``EngineBackend.bind_style``), None when it has none."""
    return statement.text, (statement.parameters if statement.values else None)


class NativeEngineBackend(EngineBackend):
    """In-process execution terminal shared by all native engines. ``is_connected`` is inherited True
    — a native engine is live once built. Subclasses supply ``_new_runtime`` and, if the runtime
    raises a driver-specific error when a source is unreachable, extend ``_attach_errors``."""

    # Errors from attach_source that mean "this table is not queryable" (offline source, or a LAND
    # source not yet materialized) — logged and skipped so one bad table never fails other queries.
    # A subclass ORs in its driver error type. Anything else is a real bug and propagates.
    #
    # UnreachableSource belongs here: reachability is binary and engine-scoped (REQ-841), so on a
    # PARTIAL/SELF_ONLY engine some registered source types simply have no connector — the seeded
    # provisa-otel iceberg store on the Synapse engine, for example. That is the declared state of
    # that pair, not a failure of the attach loop, and reconcile_landed_tables already skips the
    # same condition the same way (see its `except UnreachableSource: continue`). KeyError is NOT
    # here: a source whose connector has no attach face is decided up front from the connector's
    # reach (`reads_in_place`) and never reaches attach_source, so a missing details key is now a
    # real bug that propagates rather than a swallowed "not queryable" for every API table.
    #
    # So do the failures of a source's own pgwire server (``pgwire_replica.server_start_errors``:
    # still starting, exited, no bundle for this host, an incomplete configuration, a refused
    # key): that source's tables are not queryable now, and no other statement is affected.
    _attach_errors: tuple[type[BaseException], ...] = (
        UnreachableSource,
        AttachedElsewhere,
        MovedOn,
        *server_start_errors(),
    )

    # The marker the runtime connection's driver binds a value at, for the API-result cache
    # terminal (``isolated_sync``). None: the engine's subclass declares none, and the cache
    # renders each value as a literal of the engine's dialect instead.
    _cache_bind_placeholder: str | None = None

    # The session that terminal runs its statements on, as the runtime connection's driver needs.
    _cache_session: type[EngineSession] = EngineSession

    #: REQ-913: whether this engine's runtime takes each statement as the
    #: :class:`BoundStatement` written from its lowered tree (``run(statement)``) rather than its
    #: text and values (``run(sql, params)``, :func:`runtime_args`). A runtime that takes the
    #: statement reads its tree (:attr:`BoundStatement.lowered`) to decide what it prepares,
    #: changes a copy of it through :meth:`BoundStatement.wrapped` when it must, and runs the one
    #: render at its driver call; it never edits the text. DuckDB's and PostgreSQL's runtimes
    #: take the statement; ClickHouse's follows with the same ``run(statement)`` shape, and when
    #: every runtime takes it this flag and :func:`runtime_args` go.
    runtime_reads_tree: bool = False

    def _runtime_call(
        self, statement: BoundStatement
    ) -> tuple[BoundStatement] | tuple[str, list[object] | dict[str, object] | None]:
        """The arguments this engine's runtime runs ``statement`` with
        (:attr:`runtime_reads_tree`)."""
        return (statement,) if self.runtime_reads_tree else runtime_args(statement)

    def _driver_errors(
        self,
    ) -> tuple[tuple[type[BaseException], ...], tuple[type[BaseException], ...]]:
        """The engine driver's errors (REQ-778): those that mean the engine is not reachable, then
        those that mean it refused the statement (a value it cannot convert, a name it does not
        know). The driver is imported here, the one place it is needed for this."""
        return (), ()

    def classify_error(self, exc: Exception) -> str | None:
        """``"connection"`` (503) or ``"query"`` (400, cypher.engine_refused) by the driver's own
        errors, a lost engine read first (a driver's connection error may share a base with its
        statement errors); None for an error the driver did not raise."""
        connection, query = self._driver_errors()
        if isinstance(exc, (SourceNotAttached, *connection)):
            return "connection"
        if isinstance(exc, query):
            return "query"
        return None

    def __init__(self, engine: Any) -> None:
        super().__init__(engine)
        self._runtime: Any = None
        # Each table by its identity (catalog, source_id, schema, table): two sources may both hold
        # ``schema.table``, and each has its own attach; and one engine serves several org
        # environments, each attaching the same source under its own catalog (REQ-1266, REQ-1529).
        self._attached: set[tuple[str, str, str, str]] = set()
        # #266: the renamed columns (native_backend._mongo_column_fields) each attach was made with.
        self._attached_fields: dict[tuple[str, str, str, str], list[tuple[str, str]]] = {}
        # Tables whose live attach this process has removed because their reads moved to the
        # replica (REQ-1912) — removed once, whichever process created it.
        self._detached: set[tuple[str, str, str, str]] = set()
        # Each org's walk of its registry, by the org it was made for (current_org).
        self._walks: dict[str | None, _OrgWalk] = {}
        # Why each table that is not attached is not: its last attach's failure, or that its
        # attach was dropped. A failure that recurs unchanged is logged once rather than at every
        # retry, and a statement that reads the table attaches it again (``_reading``).
        self._failed: dict[tuple[str, str, str, str], str] = {}
        # Tables a driver error left unattached because their source's server was still starting
        # (``SourceStillStartingError``): walked again as soon as a statement has waited for that
        # server to serve (``attach_started``), not at the retry interval.
        self._starting: set[tuple[str, str, str, str]] = set()
        # REQ-1914: the connection each source's attach was made of, by (catalog, source id).
        self._connections: dict[tuple[str, str], _Attached] = {}
        # REQ-1529: the tables an environment reads under prod's catalog name whose connection is
        # no longer prod's, with why they are refused, by the environment (org, name).
        self._apart: dict[tuple[str | None, str], dict[tuple[str, str, str, str], str]] = {}
        self._walk_lock = threading.Lock()
        # Set by close, cleared by open: work that reaches a closed engine (a cancelled request's
        # thread, a walk still running at shutdown) is refused, never handed a new runtime.
        self._closed = False

    def open(self, state: Any) -> None:
        """Lifecycle: a lifespan starts serving on this engine. One closed by an earlier lifespan
        in this process (the shared engine outlives each app) builds its runtime again on first
        use."""
        del state
        with self._walk_lock:
            self._closed = False

    def close(self, state: Any) -> None:
        """Lifecycle: the runtime this backend built is closed and dropped with everything
        remembered about it, so nothing of one app's engine survives into the next app this
        process starts. A runtime attaches its store once; one that outlived its app answered the
        next app "store attached" from memory while that app named another store, and the cache
        write then named a catalog that was never attached. Closing it also releases what its
        sources hold: DuckDB's postgres extension keeps a pool to an attached source's server for
        as long as the attaching database lives. Called by the lifespan at shutdown; until the
        next lifespan opens it, the engine refuses work (``EngineClosed``) rather than build a
        runtime nothing would close."""
        del state
        with self._walk_lock:
            self._closed = True
            runtime, self._runtime = self._runtime, None
            self._attached.clear()
            self._detached.clear()
            self._failed.clear()
            self._starting.clear()
            self._walks.clear()
            attached = [*self._connections]
            self._connections.clear()
            self._apart.clear()
        try:
            if runtime is not None:
                runtime.close()
        finally:
            redaction.release(self._opened_with())
            for catalog, source_id in attached:
                redaction.release(self._opened_with(catalog, source_id))

    def _opened_with(self, *attach: str) -> tuple[Hashable, ...]:
        """What central redaction knows the credentials of this engine's runtime by, or those of
        the attach of a source (catalog, source id): matched until it closes (REQ-2087)."""
        return ("engine", id(self), *attach)

    def drop_source(self, state: Any, source_id: str, catalog_name: str | None = None) -> None:
        """A deleted source's attaches go with it: one left to a server that has gone fails every
        catalog listing the runtime makes for other sources. Its tables are forgotten, so one
        registered again under the same id is attached anew. They are forgotten first: where the
        engine cannot be reached its removal raises, and the next statement that reads the source
        attaches it again, removing what is left of another connection (``_let_go``). Bound to the
        walks of ``state``'s workers, as a release is: an engine with no lock of its own drops in
        each catalog's turn (``attach_connection.one_at_a_time``)."""
        from provisa.api.org_runtime import attaching_of

        del catalog_name
        runtime = self._store_runtime()
        # no walk attaches it again while it goes
        with self._walk_lock, attaching(attaching_of(state)):
            self._forget(lambda key: key[1] == source_id, "its attach was dropped")
            if hasattr(runtime, "drop_source"):
                runtime.drop_source(source_id)
            for held in [k for k in self._connections if k[1] == source_id]:
                del self._connections[held]
                redaction.release(self._opened_with(*held))

    def release_source(self, state: Any, source_id: str, catalog_name: str) -> None:
        """REQ-1914: the source's connection has changed: its attach under ``catalog_name``, made
        of the one before, goes now, and the next statement that reads the source attaches it
        anew. An environment reading under prod's name leaves prod's attach standing."""
        from provisa.api.org_runtime import attaching_of

        if is_prods(catalog_name):
            return
        self._store_runtime()
        with self._walk_lock, attaching(attaching_of(state)):
            if (catalog_name, source_id) in self._connections:
                self._let_go(catalog_name, source_id)

    def _let_go(self, catalog: str, source_id: str) -> None:
        """Remove the attach of ``source_id`` under ``catalog`` from the engine. Its tables are
        refused by name first: one whose removal fails is not read, and is removed at the next
        walk. Caller holds ``_walk_lock``."""
        attached = [key for key in self._attached if key[:2] == (catalog, source_id)]
        self._forget(
            lambda key: key[:2] == (catalog, source_id),
            "its connection changed, and it is not attached on the new one yet",
        )
        if hasattr(self._runtime, "release_source"):
            self._runtime.release_source(source_id, catalog)
        else:
            source = self._connections[catalog, source_id].source
            for _catalog, _source_id, schema, table in sorted(attached):
                self._runtime.detach_source(
                    SimpleNamespace(**{**vars(source), "schema_name": schema, "table_name": table})
                )
        del self._connections[catalog, source_id]
        redaction.release(self._opened_with(catalog, source_id))

    def _forget(self, match: Callable[[tuple[str, str, str, str]], bool], why: str) -> None:
        """Forget every table of ``match``, keeping ``why`` for each that was attached or whose
        attach had failed. The walk that tried them still stands for its registry state: the next
        statement that reads one attaches it again. Caller holds ``_walk_lock``."""
        dropped = {key for key in (*self._attached, *self._failed) if match(key)}
        held_sets = [self._attached, self._detached, self._starting]
        for held in [*held_sets, *(walk.refused for walk in self._walks.values())]:
            held.difference_update({key for key in held if match(key)})
        self._failed.update(dict.fromkeys(dropped, why))

    # -- runtime (subclass hook) ----------------------------------------------

    def _new_runtime(self) -> Any:
        """Build this engine's persistent runtime. Native engines that have not wired a runtime yet
        cannot execute — an explicit error, never a silent fallback to another engine."""
        raise NotImplementedError(
            f"engine {self.engine.name!r} has not wired a native runtime (execution/cache terminal)"
        )

    def _runtime_for(self, state: Any) -> Any:
        """The persistent runtime with every registered table attached (idempotent, lazy)."""
        runtime = self._store_runtime()
        self._attach_registered(state)
        return runtime

    def _reading(self, state: Any, statement: BoundStatement) -> Any:
        """The persistent runtime ``statement`` runs on, each table it reads attached. One the
        last walk left unattached is attached again now, whatever is left of the walk's retry
        interval; :class:`SourceNotAttached`, naming why, when it still cannot be."""
        # A walk this call makes has just attempted each table: it is not attempted twice.
        walked = self._runtime is not None and self._covers(self._registry_of(state))
        runtime = self._runtime_for(state)
        missing = self._unattached(statement)
        if missing and walked:
            with self._walk_lock:
                # Those another statement has attached while this one waited are not attached twice.
                again = missing & self._failed.keys()
                if again:
                    self._walk_registry(state, self._walked_config(state), only=again)
            missing = self._unattached(statement)
        if missing:
            key = min(missing)
            cause = self._apart_here().get(key) or self._failed.get(key)
            if cause is not None:  # else another statement attached it meanwhile
                raise SourceNotAttached(
                    self.engine.name,
                    key[1],
                    f"{key[2]}.{key[3]}",
                    cause,
                    moved_on=cause == str(MovedOn(key[1])),
                )
        self._serve_code_sources(state, statement)
        return runtime

    def _unattached(self, statement: BoundStatement) -> set[tuple[str, str, str, str]]:
        """The tables ``statement`` reads that are not attached (``_failed``), by its lowered
        tree; none of a statement a driver composed itself, which has no tree and reads no
        registered table. So too those an environment may not read under prod's name
        (``_apart``)."""
        unread = [*self._failed, *self._apart_here()]
        if not unread or statement.lowered is None:
            return set()
        named = names_read(statement.lowered)
        return {key for key in unread if reads_table(named, key[0], key[2], key[3])}

    def _apart_here(self) -> dict[tuple[str, str, str, str], str]:
        """``_apart`` of the bound environment."""
        from provisa.core.request_context import active_env, current_org

        return self._apart.get((current_org.get(), active_env()), {})

    def _store_runtime(self) -> Any:
        """The persistent runtime, built if this process has none yet, with no source attached by
        this call: for what is answered from the engine and its store alone. A closed engine
        refuses (``EngineClosed``): a runtime built after the lifespan closed it would attach the
        control plane again and outlive the process's use of it."""
        runtime = self._runtime
        if runtime is None:
            with self._walk_lock:
                if self._closed:
                    raise EngineClosed(self.engine.name, "no runtime is built after its shutdown")
                if self._runtime is None:
                    with redaction.held_for(self._opened_with()):
                        self._runtime = self._new_runtime()
                runtime = self._runtime
        return runtime

    def _store_catalog(self, state: Any, org_id: str) -> str:
        """The catalog the store is read under, from the runtime's store attach alone (REQ-1912):
        where a replica is read is a property of the engine and its store, so no registered source
        is dialed for it (the attach walk is not run)."""
        del state, org_id  # the store's catalog is the runtime's, whichever org is served
        return self._store_runtime().ensure_materialize_attached()

    def region_read_address(
        self, state: Any, region: Any, schema: str, table: str
    ) -> tuple[str | None, str, str]:
        """REQ-1922: where another region's replica is read on the runtime — DuckDB under its
        ATTACH of that region's store; PostgreSQL in the schema it imports the table into
        through postgres_fdw. A native runtime with neither refuses, naming the engine."""
        from provisa.federation.replica_address import region_read_name

        runtime = self._store_runtime()
        if not hasattr(runtime, "region_table_address"):
            return super().region_read_address(state, region, schema, table)
        return runtime.region_table_address(region_read_name(state, region), schema, table)

    def attach_region_read(
        self, state: Any, region: Any, schema: str, table: str, build: object
    ) -> None:
        """REQ-1922: attach (DuckDB) or import (PostgreSQL) that region's replica for ``build``."""
        runtime = self._store_runtime()
        if not hasattr(runtime, "attach_region_read"):
            return super().attach_region_read(state, region, schema, table, build)
        from provisa.federation.backend import RegionStoreUnreachable
        from provisa.federation.replica_address import region_read_name

        name = region_read_name(state, region)
        try:
            runtime.attach_region_read(name, region.store_url(), schema, table, build)
        except self._attach_errors as exc:
            raise RegionStoreUnreachable(str(exc)) from exc

    def _attach_registered(self, state: Any) -> None:
        """ATTACH every registered table into the runtime: one walk per registry state, not one per
        query. A table whose source cannot be attached (offline, or a LAND source not yet
        materialized) is logged and skipped."""
        config = getattr(state, "config", None)
        if config is None or self._runtime is None:
            return

        # REQ-1266: the native engines share ONE process-wide runtime (self._runtime lives on the
        # global federation engine), and their physical-catalog / raw-attach aliases are derived
        # bare from source.id — they are NOT org-namespaced. Two orgs seeding identical source ids
        # would collide into one attach. Multi-org isolation on the shared coordinator is
        # implemented for the Trino tier (org-prefixed CREATE CATALOG); the native tier is single-
        # org only. Rather than silently serve another org's rows, refuse a non-default org here.
        #
        # REQ-1418: the collision this guards against is SHARING one runtime, not being a non-default
        # org. An org on the isolated/external lane carries its OWN EngineRuntime — hence its own
        # backend instance and its own ``self._runtime`` — so its bare attach aliases live in a
        # namespace nothing else writes to. That org runs a native kind (Databricks, Snowflake,
        # BigQuery, ClickHouse, …) of its own legitimately; ``active_isolated_org`` is exactly the
        # seam that says so.
        from provisa.core.request_context import current_org

        _active_org = current_org.get()
        _owns_engine = getattr(state, "active_isolated_org", None) == _active_org
        _default_org = getattr(state, "org_id", None)
        if _active_org is not None and not _owns_engine and _active_org != _default_org:
            raise RuntimeError(
                f"native federation engine {self.engine.name!r} is single-org; org "
                f"{_active_org!r} requires the Trino tier for per-org catalog isolation"
            )

        registry = self._registry_of(state)
        if self._covers(registry):
            return
        with self._walk_lock:
            if self._covers(registry):
                return  # a concurrent query walked this registry state while this one waited
            walk = self._walk_of(_active_org)
            if not _same_registry(walk.refused_in, registry):
                walk.refused.clear()  # a new registry state: each refused attach gets one retry
                walk.refused_in = registry
            complete = self._walk_registry(state, self._walked_config(state))
            walk.registry = registry
            walk.retry_at = None if complete else time.monotonic() + _ATTACH_RETRY_S

    @staticmethod
    def _walked_config(state: Any) -> Any:
        """The configuration the bound org's registry is walked with: the deployment's, or an empty
        one.

        An org on an engine of its own (a demo template or sandbox, REQ-2006; an isolated lane) is
        described by its own registry -- runtime_sources and tables, read from its store -- never
        by the deployment's configuration file, which ``state.config`` holds whatever org is bound.
        Walked against the org's catalog names, that file's sources named catalogs the org never
        registered (KeyError: 'dq-checker' on cloud.provisa.dev, failing every replica build of
        the weblogs template).

        REQ-1488/1942: that file is prod's too. An environment's sources are its own rows
        (runtime_sources, routed to the bound environment): a source bound to a synthetic store
        has the store's type there, and walked from the file instead it was taken for the API
        source prod has (an attach of an OpenAPI source the environment does not hold)."""
        from provisa.core.environments import PROD
        from provisa.core.request_context import active_env, current_org

        org = current_org.get()
        owns_engine = getattr(state, "active_isolated_org", None) == org
        own_registry = owns_engine and org is not None and org != getattr(state, "org_id", None)
        if own_registry or active_env() != PROD:
            return SimpleNamespace(sources=[], tables=[])
        return state.config

    def _walk_of(self, org: str | None) -> _OrgWalk:
        """The bound org's walk on this engine; an org not yet walked here has an empty one."""
        return self._walks.setdefault(org, _OrgWalk())

    def _covers(self, registry: tuple[Any, Any, Any, Any]) -> bool:
        """Whether the bound org's last walk still stands for ``registry``: it walked this
        registry state and was complete, or was not and its retry interval has not passed."""
        from provisa.core.request_context import current_org

        walk = self._walk_of(current_org.get())
        return _same_registry(walk.registry, registry) and (
            walk.retry_at is None or time.monotonic() < walk.retry_at
        )

    @staticmethod
    def _registry_of(state: Any) -> tuple[Any, Any, Any, Any]:
        """The registry state one walk covers: replaced as a whole by a schema rebuild."""
        return (
            getattr(state, "config", None),
            getattr(state, "runtime_sources", None),
            getattr(state, "tables", None),
            getattr(state, "model_db", None),
        )

    async def _attached_runtime(self, state: Any, statement: BoundStatement | None = None) -> Any:
        """``_runtime_for`` (``_reading`` for a ``statement``) off the event loop (its walk runs
        blocking attach DDL, REQ-1882).

        REQ-1695: a pending walk dials every registered source, resolving each one's
        ``${secret:...}``. It runs here whichever surface sent the statement — the GraphQL engine
        route reaches this without having bound a vault — so the vault of the org the sources are
        registered in is bound for the walk. No walk pending: nothing is resolved, nothing bound.
        """
        import asyncio

        def runtime_for(served: Any) -> Any:
            if statement is None:
                return self._runtime_for(served)
            return self._reading(served, statement)

        if (
            self._runtime is not None
            and self._covers(self._registry_of(state))
            and (statement is None or not self._unattached(statement))
        ):
            # to_thread carries the bound org into the worker: the walk reads its registry.
            return await asyncio.to_thread(runtime_for, state)
        from provisa.federation.registry_view import registered_sources
        from provisa.federation.source_vault import org_vault

        async with org_vault(state, await registered_sources(state)):
            # to_thread, not run_in_executor: the walk's thread must see the binding.
            return await asyncio.to_thread(runtime_for, state)

    async def attach_started(self, state: Any, source_ids: set[str]) -> None:
        """The servers of ``source_ids`` now serve (a statement has waited for them,
        ``_pipeline._await_source_servers``): a table the last walk left unattached because one
        was still starting is attached now, before that statement runs. Left to the retry
        interval, every statement until then named a relation nobody attached."""
        with self._walk_lock:
            if not any(key[1] in source_ids for key in self._starting):
                return
            from provisa.core.request_context import current_org

            self._walks.pop(current_org.get(), None)  # the bound org's walk no longer stands
        await self._attached_runtime(state)

    def _attach_control_plane(self, tdb: Any) -> None:
        """Attach the control plane ``tdb`` reaches as the runtime's ``provisa_admin`` catalog.
        REQ-2006: in a sandbox child, the attach's pool opens at most the child's share and closes
        what it is returned once idle (``CHILD_ATTACH_IDLE_MS``); any other process leaves the
        pool as the extension builds it."""
        from provisa.core.sandbox_pg_budget import CHILD_ATTACH_IDLE_MS, this_child_pool

        pool = this_child_pool()
        if pool is None:
            self._runtime.attach_control_plane(libpq_dsn(tdb.engine.url))
            return
        self._runtime.attach_control_plane(
            libpq_dsn(tdb.engine.url),
            max_connections=pool,
            idle_timeout_millis=CHILD_ATTACH_IDLE_MS,
        )

    def _walk_registry(
        self, state: Any, config: Any, *, only: set[tuple[str, str, str, str]] | None = None
    ) -> bool:
        """Attach every registered table not yet attached, or those of ``only``. True when the walk
        is complete for this registry state — every table attached, skipped by design, or refused
        for a declared reason; False when a driver error left a table to retry on the next query,
        or a source has moved past the rows this worker holds. Caller holds ``_walk_lock``."""
        from provisa.api.org_runtime import attaching_of

        with attaching(attaching_of(state)):  # before the walk takes the rows
            return self._walk(state, config, only=only)

    def _walk(
        self, state: Any, config: Any, *, only: set[tuple[str, str, str, str]] | None
    ) -> bool:
        from provisa.core.operator_floor import floor_setting
        from provisa.core.request_context import active_env, current_org
        from provisa.core.secrets import resolve_secret_fields, resolve_secrets
        from provisa.federation.codehost_connectors import CodeHost, is_dev
        from provisa.jdbc_source.attach import attach_type, attach_view

        complete = True
        # What this org's registry refused for a declared reason (_OrgWalk.refused).
        refused = self._walk_of(current_org.get()).refused
        # A table listed by both the config and the registry: one attempt. Keyed by the table's
        # identity — two sources may both hold ``schema.table``, and each is attached.
        tried: set[tuple[str, str, str, str]] = set()
        org_env = (current_org.get(), active_env())
        apart = {} if only is None else dict(self._apart_here())
        sources = {s.id: s for s in config.sources}

        # The store's rows (state.runtime_sources, published by _rebuild_schemas) say what each
        # source is, registered at startup or since: the configuration is what seeded them
        # (REQ-1919). It also changes before the model built from it is in force, where the rows
        # are published with the refusal of each source they move (OrgRuntime.take_source_rows,
        # REQ-1914). Using SimpleNamespace keeps the attribute-access shape identical to config
        # source model objects so the merged creation below works for both.
        runtime_sources = getattr(state, "runtime_sources", None) or {}
        for _rs_id, _rs_dict in runtime_sources.items():
            sources[_rs_id] = SimpleNamespace(
                id=_rs_id,
                region=_rs_dict["region"],  # REQ-1921: a sources row always carries it
                type=SimpleNamespace(value=(_rs_dict.get("type") or "")),
                path=_rs_dict.get("path"),
                host=_rs_dict.get("host"),
                port=_rs_dict.get("port"),
                # REQ-1746: forwarded so _attach_tbl's merged SimpleNamespace below (which
                # reads it via getattr(src, "base_url", ...)) can actually see it — see that
                # merge's own comment for the connector-side failure this fixes.
                base_url=_rs_dict.get("base_url"),
                database=_rs_dict.get("database"),
                username=_rs_dict.get("username"),
                # REQ-1695: the row's password reference is the source's password.
                password=_rs_dict["password_ref"],
                # REQ-826/1141/1921: the operator's settings, which decide (with the engine)
                # whether a region keeps a replica of its tables.
                replicate=_rs_dict["replicate"],
                load_protected=_rs_dict["load_protected"],
                # REQ-2031: a cache_ttl that never expires keeps the source's tables on their
                # replica (replica_routing.table_floor), as replicate does.
                cache_ttl=_rs_dict["cache_ttl"],
                # REQ-2191: a JDBC source's settings decide whether it attaches, and as what.
                federation_hints=dict(_rs_dict.get("federation_hints") or {}),
                # REQ-1742: forwarded so _attach_tbl's merged SimpleNamespace below (which reads
                # it via getattr(src, "mapping", {})) can actually see it — same gap base_url
                # above (REQ-1746) already documents and fixes for a different connector
                # attribute (DuckDBGsheetsConnector.details() reads mapping["credentials_json"]).
                mapping=_rs_dict.get("mapping") or {},
                # REQ-1909: the source's live-read cap, which a capped postgres source's pool
                # is divided from (DuckDBPostgresConnector.details reads it directly). A
                # sources row always carries the column; NULL is no cap.
                max_live_concurrency=_rs_dict["max_live_concurrency"],
                # REQ-1909: the source's pool, which bounds the engine's pool to it. A sources row
                # always carries the column (NOT NULL).
                pool_max=_rs_dict["pool_max"],
                # REQ-1997: where the source's file is fetched from, which the sandbox check at
                # attach (sandbox_egress.pinned_source) reads. A sources row always carries it.
                download_from=_rs_dict["download_from"],
            )

        def _rs(v: Any, *, credential: bool = False) -> Any:
            return resolve_secrets(v, credential=credential) if isinstance(v, str) else v

        def _resolved(src: Any) -> dict[str, Any]:
            """The fields of ``src`` that say what it connects to, their secrets resolved."""
            return dict(
                host=_rs(getattr(src, "host", None)),
                port=getattr(src, "port", None),
                # REQ-1746: DuckDBAirportConnector.details() (connector_duckdb.py) reads
                # source.base_url directly (not via getattr) — omitting it here raises
                # AttributeError inside the connector at attach time, the same failure mode
                # backend.py's _merged_source (REQ-1693) already documents and fixes for the
                # non-runtime-source path; this merge (runtime_sources registered after startup)
                # needed the identical field.
                base_url=_rs(getattr(src, "base_url", None)),
                database=_rs(getattr(src, "database", None)),
                username=_rs(getattr(src, "username", None)),
                password=_rs(getattr(src, "password", None), credential=True),
                path=_rs(getattr(src, "path", None)),
                # Connection extras (e.g. object-store credentials for a warehouse external link) —
                # secrets resolved so a connector's attach can read them (REQ-987).
                federation_hints=resolve_secret_fields(getattr(src, "federation_hints", {}) or {}),
                # REQ-1742: DuckDBGsheetsConnector.details() (connector_duckdb.py) reads
                # source.mapping["credentials_json"] directly (not via getattr) — omitting it here
                # raised AttributeError inside the connector at real query-time attach, the exact
                # same failure mode this merge's base_url field above (REQ-1746) already documents
                # and fixes for a different connector attribute. backend.py's introspection-time
                # _merged_source already carries mapping; this query-time merge needed it too.
                mapping=getattr(src, "mapping", {}) or {},
                # REQ-1997: read by the sandbox check every attach passes (engine.resolve).
                download_from=src.download_from,
            )

        # Each source of this walk, once: whether its tables may be attached under its catalog name.
        followed: dict[tuple[str, str], bool] = {}

        def _follows(src: Any, catalog: str) -> bool:
            """REQ-1914: an attach belongs to the connection it was made of. One ``src`` no longer
            has is removed here, before any table of it is attached; False when it is prod's,
            which the environment this walk is of leaves standing and may not read (REQ-1529)."""
            held = self._connections.get((catalog, src.id))
            written = connection_of(src)
            if held is None or held.written == written:
                return True
            resolved = SimpleNamespace(type=src.type, **_resolved(src))
            if connection_of(resolved) == held.resolved:
                held.written = written
                return True
            if is_prods(catalog):
                return False
            self._let_go(catalog, src.id)
            return True

        # REQ-788: each files source's file_glob tables, read off the registered tables (the model
        # the store holds, REQ-1919): the attach builds the adapter's merged glob table from them.
        from provisa.federation.served_tables import file_glob_specs

        glob_tables = file_glob_specs([*config.tables, *(getattr(state, "tables", None) or [])])
        # #266: a MongoDB table's columns named apart from their document fields.
        mongo_fields = _mongo_column_fields(
            [*config.tables, *(getattr(state, "tables", None) or [])]
        )

        # A table Provisa reads itself -- a MongoDB pipeline, a search, a code table -- is run by
        # its native reader and its rows landed for the engine (api.data.materialization): no
        # collection or index of its name exists to attach, and an attach of it only failed and
        # left the walk incomplete, retried on every statement.
        from provisa.api.data.materialization import is_native_read
        from provisa.core.table_log import held_kind

        _types = getattr(state, "source_types", None) or {}
        native = {
            (t["source_id"], t["schema_name"], t["table_name"])
            for t in (getattr(state, "tables", None) or [])
            if is_native_read(t, _types, state)
            or held_kind(t) is not None  # REQ-2451: no relation of its source
        }

        def _attach_tbl(src: Any, schema_name: str, table_name: str) -> None:
            """Attach one table into the runtime; skip if already attached or attach fails."""
            nonlocal complete
            # Bug B fix: guard _NO_REMOTE_SOURCE_IDS BEFORE accessing source_catalogs.
            # '__derived__' (and other virtual sources) have no catalog entry; the dict lookup
            # crashed with KeyError before the original guard further down could fire (REQ-1942).
            if getattr(src, "id", None) in _NO_REMOTE_SOURCE_IDS:
                return
            key = (state.source_catalogs[src.id], src.id, schema_name, table_name)
            apart.pop(key, None)  # found again below when it still is
            if key in tried or (src.id, schema_name, table_name) in native:
                return
            if only is not None and key not in only:
                return
            # REQ-1914: what the workers share of a source that has moved past these rows is left
            # as it is. A table attached here stays so, refused by the source's version until the
            # rows are read again, and the walk of those follows it.
            try:
                refuse_moved_on(src.id)
            except MovedOn as _moved:
                tried.add(key)
                if key not in self._attached:
                    complete = False
                    self._failed[key] = str(_moved)
                return
            kept = state.replica_routes.kept_for_good
            if floor_setting(src) is not None or (src.id, schema_name, table_name) in kept:
                # REQ-2031: a table that never expires and has landed is not contacted either.
                # REQ-030/826/1141: the operator's floor. A floored source is read only from its
                # replica, which a read addresses in the store's replicas schema (REQ-1912). It
                # has no live attach: nothing on the engine can then read the source, whatever a
                # statement names. One attached before the setting was turned on is removed.
                # An earlier process of a persistent engine may have left one too, so it is removed
                # once per process whether or not this process attached it.
                tried.add(key)
                if key in self._attached or key not in self._detached:
                    self._runtime.detach_source(
                        SimpleNamespace(
                            id=src.id,
                            type=src.type,
                            catalog=state.source_catalogs[src.id],
                            schema_name=schema_name,
                            table_name=table_name,
                        )
                    )
                    self._attached.discard(key)
                    self._detached.add(key)
                self._failed.pop(key, None)  # REQ-1914: read from its replica, never attached
                return
            fields = (
                mongo_fields.get((src.id, schema_name, table_name), [])
                if src.type.value == "mongodb"
                else []
            )
            # A JDBC source is followed as it is registered, whatever type it is attached as.
            registered, source_key = src, (key[0], src.id)
            try:
                if source_key not in followed:
                    followed[source_key] = _follows(src, key[0])
            except self._attach_errors as _re:
                complete = False  # its old attach stands, and its tables are refused (_let_go)
                tried.add(key)
                _log.warning("%s attach of %s not removed: %s", self.engine.name, key, _re)
                return
            if not followed[source_key]:
                apart[key] = str(AttachedElsewhere(src.id))
                return
            # An attach made before the table's columns were known (a walk at startup, before the
            # registry is loaded) is made again once they rename one (#266).
            if key in refused or (
                key in self._attached and self._attached_fields.get(key, []) == fields
            ):
                return
            tried.add(key)
            # REQ-2191: a JDBC source attached live here is attached as the built-in type its URL
            # names, through that type's own connector.
            named = attach_type(src, self.engine)
            if named is not None:
                src = attach_view(src, named)
            # Only a source the engine reads LIVE in place (attach/scan) is attached here. A
            # FETCH/DIRECT source (API/push adapter or native driver -- openapi, graphql_remote,
            # the dq sources) is read from its replica or the API cache, never attached, so the
            # walk must not attempt an attach its connector has no face for: that raised a
            # KeyError('attach') caught as "table not queryable" for every such table at startup,
            # though the table is queryable from its replica (REQ-947/951). Decide from the
            # connector's declared reach, not by catching the failure.
            # A registered source always carries its type; one without fails here, by name.
            # Not attached by design, so nothing an earlier walk recorded against it holds: a walk
            # that found the source moved past its rows (refuse_moved_on, above) recorded the
            # table as failing, and that record refused every read of it until the process ended.
            try:
                # REQ-1867: the source's own reach (a hinted scan), not only its type's
                connector = self.engine.connector_for_source(src)
                if not connector.reads_in_place:
                    self._failed.pop(key, None)
                    return
            except UnreachableSource:
                self._failed.pop(key, None)
                return
            # REQ-2267: a dev-mode code source is attached once the schema build has named it
            # (codesource.attach.prepare, after state.tables is published). A walk before that
            # build (the boot reconcile) leaves it, and the walk after the build, which sees the
            # new registry, attaches it; Trino's connector decides the same way (details()).
            if isinstance(connector, CodeHost) and is_dev(src) and not connector.dev_ready(src.id):
                complete = False
                self._failed[key] = (
                    "its code is not prepared: the schema build prepares it, and logs why when "
                    "it cannot"
                )
                return
            # REQ-2267 (amended 2026-12-04, A QUERY IS NOT ATTACHED): a dev-mode code source's
            # table its code does not serve as a table -- a built-in's parameterised read,
            # generated as a query -- is read through its endpoint path, never attached. Decided
            # from its type's descriptor (``serves_as_table``), not by catching the failure.
            if isinstance(connector, CodeHost) and is_dev(src):
                from provisa.codesource.attach import code_serves_as_table

                if not code_serves_as_table(state, src.type.value, src.id, table_name):
                    self._failed.pop(key, None)  # not prepared at an earlier walk, or it was
                    return
            with redaction.held_for(self._opened_with(*source_key)):
                merged = SimpleNamespace(
                    id=getattr(src, "id", None),
                    type=getattr(src, "type", SimpleNamespace(value="")),
                    # REQ-1266/1529: the source's catalog name, the one the compiler emits; the
                    # engine names what it keeps for the source after it (org and environment).
                    catalog=state.source_catalogs[src.id],
                    **_resolved(src),
                    # REQ-788: the source's file_glob table specs drive the file adapter's merged
                    # glob tables (pgwire_replica._files_operand). Dropping them here builds the
                    # endpoint without the merged table, so the glob table is never queryable.
                    file_glob_tables=glob_tables.get(src.id, []),
                    # REQ-1909: read directly by DuckDBPostgresConnector.details; every source this
                    # walk holds carries it (a config Source, or the runtime row's shim above).
                    max_live_concurrency=src.max_live_concurrency,
                    pool_max=src.pool_max,  # REQ-1909: read directly by the same
                    schema_name=schema_name,
                    table_name=table_name,
                    column_fields=fields,
                )
            if source_key not in self._connections:
                self._connections[source_key] = _Attached(
                    written=connection_of(registered),
                    resolved=connection_of(
                        SimpleNamespace(type=registered.type, **_resolved(registered))
                    ),
                    source=merged,
                )
            try:
                with redaction.held_for(self._opened_with(*source_key)):
                    self._runtime.attach_source(merged)
                self._attached.add(key)
                self._attached_fields[key] = fields
                self._detached.discard(key)
                self._failed.pop(key, None)
                self._starting.discard(key)
            except self._attach_errors as _ae:
                if isinstance(_ae, AttachedElsewhere):
                    apart[key] = str(_ae)  # made of prod's connection by another process
                    return
                if isinstance(_ae, _DECLARED_REFUSALS):
                    refused.add(key)
                else:
                    complete = False
                    if isinstance(_ae, SourceStillStartingError):
                        self._starting.add(key)
                    if self._failed.get(key) == str(_ae):
                        return  # logged when it first failed so; still not queryable
                    self._failed[key] = str(_ae)
                _log.warning(
                    "%s attach of %s failed; table not queryable: %s", self.engine.name, key, _ae
                )

        # REQ-1922: a table the org keeps in another region that keeps a replica of it is never
        # read live from here — its reads go to that replica (replica_routing) — so its source is
        # not attached for it. One that region reads in place is read in place here too (REQ-1921).
        from provisa.federation.replica_converge import builds_here, home_region
        from provisa.federation.replica_routing import home_keeps_replica

        def _read_here(src: Any, tbl: Any) -> bool:
            home = home_region(tbl)
            return builds_here(home) or not home_keeps_replica(
                src, tbl, state.foreign_regions[home]
            )

        for tbl in config.tables:
            src = sources.get(tbl.source_id)
            if src is not None and _read_here(src, tbl):
                _attach_tbl(src, tbl.schema_name, tbl.table_name)

        # Also attach tables registered dynamically after startup via registerTable. These live in
        # state.tables (set by _rebuild_schemas from the DB) but not in config.tables (YAML-only).
        _state_tables = getattr(state, "tables", None) or []
        for tbl_dict in _state_tables:
            _sid = tbl_dict.get("source_id")
            src = sources.get(_sid)
            if src is not None and _read_here(src, tbl_dict):
                _attach_tbl(src, tbl_dict.get("schema_name", ""), tbl_dict.get("table_name", ""))

        self._apart[org_env] = apart

        # Native DuckDB path: attach the control plane (REQ-2014: PostgreSQL) as the provisa_admin
        # catalog so meta/ops entities resolve (parity with Trino, where provisa_admin is a real
        # catalog). Attached once; each walk after clears its catalog cache, so a schema made since
        # (an org's) resolves.
        tdb = getattr(state, "model_db", None)
        if tdb is not None and hasattr(self._runtime, "attach_control_plane"):
            self._attach_control_plane(tdb)
            # REQ-1922: in a region, the ops views over its record and state, read where those
            # are kept (api.region_ops_views); a node of no region reads them from the model's.
            from provisa.api.region_ops_views import CATALOG, engine_attachment

            attachment = engine_attachment(state)
            if attachment is not None:
                self._runtime.attach_region_ops(CATALOG, *attachment)
        # REQ-862: the ops signals this engine lands itself, read at otel.signals.<table> as
        # Trino reads its Iceberg catalog -- defined like the region's ops views, over no store.
        if self.landed_signals:
            from provisa.observability.native_traces import ReadLease, signal_views, traces_dir

            root = traces_dir()
            # Every query holds a lease on the folder while it runs: compaction removes no file a
            # running query may still open (native_traces.ReadLease).
            self._runtime.hold_reads(root, ReadLease(root))
            # REQ-2236: an ops view is PostgreSQL SQL written by hand, read as PostgreSQL reads it.
            self._runtime.attach_region_ops(
                "otel",
                "signals",
                {},
                signal_views(root, lambda s: self.lower_physical(s, generated=False)),
            )
        return complete

    # -- residency prep (REQ-825 stage-4b / REQ-932) ---------------------------

    async def reconcile_landed_tables(self, state: Any) -> list[tuple[str, str]]:
        """Reconcile the store's replica of every REGISTERED table that is served from one
        (REQ-846/932) — the schema-currency controller. DDL only: no data is copied (that is the
        refresh's job); an existing matching table is KEPT (survives restart), and so is a drifted one
        a build has landed (``standing_replicas``): its rebuild replaces it. Any other drifted one is
        RECREATED. Convergent + idempotent.

        The work list (which registered tables own a replica, with what shape) is the shared
        ``landing_worklist``; what this adds is the native terminal — converge the table at its
        replica address (REQ-1912). Nothing is created at the table's registered name: a read
        reaches the replica by its address. Returns the (source_id, table_name) reconciled."""
        from provisa.federation.landed_keys import LandedTable, key_plan_for
        from provisa.federation.replica_converge import has_columns
        from provisa.federation.replica_routing import landing_worklist, standing_replicas
        from provisa.federation.store_connection import holds_columns

        runtime = self._runtime_for(state)
        if not hasattr(runtime, "reconcile_replica"):
            return []  # this engine's runtime has no replica terminal
        reconciled: list[tuple[str, str]] = []
        landed: list[LandedTable] = []
        addresses: dict[str, tuple[str, str]] = {}
        views: dict[str, tuple[str, str]] = {}
        # A store that lists its tables' columns at once (an embedded DuckDB file) is read once, by
        # the first table's reconcile: a replica whose columns already match is kept as it stands,
        # and only a missing or drifted one is reconciled -- one open of the store per rebuild, not
        # one write per table. A read that fails is that table's failure, as a reconcile's is, and
        # the next table reads again.
        held: dict[tuple[str, str], list[tuple[str, str]]] = {}
        held_read = False
        worklist = await landing_worklist(self.engine, state)
        standing = await standing_replicas(state) if worklist else {}
        for src, schema_name, table_name, columns, pk_columns, _filter in worklist:
            key = (src.id, schema_name, table_name)
            address = self.replica_address(
                state, source_id=src.id, schema_name=schema_name, table_name=table_name
            )
            try:
                if not held_read:
                    if hasattr(runtime, "replica_column_lists"):
                        held = runtime.replica_column_lists()
                    held_read = True
                in_store = held.get((address.schema, address.table))
                if holds_columns(in_store, columns) or (
                    key in standing
                    and (
                        in_store is not None
                        or await self.landed_table_exists(
                            state, schema=address.schema, table=address.table
                        )
                    )
                ):
                    outcome = "kept"
                else:
                    outcome = await runtime.reconcile_replica(
                        schema=address.schema,
                        table=address.table,
                        columns=columns,
                        pk_columns=pk_columns,
                    )
                    if outcome != "kept":
                        # Created or recreated at the address: the row cache ensures it again.
                        from provisa.federation.store_writer import forget_ensured

                        forget_ensured(address.schema, address.table)
                view = None
                if hasattr(runtime, "publish_replica_view"):
                    # A store whose catalog export shares a view of each replica (Snowflake). It
                    # is a published object in the export schema, not a read path, and never at
                    # the table's registered address (REQ-1912).
                    view = self.export_view_address(
                        state, source_id=src.id, schema_name=schema_name, table_name=table_name
                    )
                    await runtime.publish_replica_view(
                        view_schema=view.schema,
                        view_table=view.table,
                        schema=address.schema,
                        table=address.table,
                        replace=outcome == "recreated",
                    )
            except Exception as exc:  # allow-ble: any failure to reconcile IS this table's state — recorded, logged, and raised to every read that names it (replica_address.addressed_replicas); the other tables still reconcile
                self._unreconciled[(src.id, table_name)] = exc
                _log.error(
                    "%s: the replica of %s.%s.%s could not be reconciled; reads of it are "
                    "refused until it is: %s",
                    self.engine.name,
                    src.id,
                    schema_name,
                    table_name,
                    exc,
                    exc_info=exc,
                )
                continue
            if outcome == "recreated" or (outcome == "created" and key in standing):
                # The table's rows were dropped with it, or a landed one was gone from the store: its
                # build record no longer describes it, and a build is asked for.
                await rebuild_emptied(state, key)
            self._unreconciled.pop((src.id, table_name), None)
            reconciled.append((src.id, table_name))
            if outcome == "kept" and key in standing and not has_columns(standing[key], columns):
                # It stands with the columns of before until its rebuild lands: the keys and
                # descriptions declared now name columns it does not have.
                continue
            entry = LandedTable(src.id, schema_name, table_name, tuple(pk_columns))
            landed.append(entry)
            addresses[entry.identity] = (address.schema, address.table)
            if view is not None:
                views[entry.identity] = (view.schema, view.table)
        # REQ-1652/REQ-1654: the keys and descriptions are part of the replicated model's shape and
        # converge here, with the tables, on a store that can hold informational constraints. A
        # runtime without the hook is an enforcing store, where a FOREIGN KEY would refuse every
        # REPLACE land -- by design.
        if landed and hasattr(runtime, "reconcile_landed_metadata"):
            plan = await key_plan_for(state, landed)
            store_catalog = runtime.ensure_materialize_attached()
            # each replica's store address: named by the replica rule, not by its registration
            plan.store_parts = {
                ident: (store_catalog, schema, table)
                for ident, (schema, table) in addresses.items()
            }
            # each replica's export view, where the store publishes one: named by the export rule
            plan.view_parts = {
                ident: (store_catalog, schema, table) for ident, (schema, table) in views.items()
            }
            for what, reason in plan.withheld:
                _log.info("%s: key withheld for %s: %s", self.engine.name, what, reason)
            applied = await runtime.reconcile_landed_metadata(plan)
            if applied:
                _log.info(
                    "%s: %d metadata statement(s) applied to replicas",
                    self.engine.name,
                    applied,
                )
        return reconciled

    async def republish_replica(
        self, state: Any, *, source_id: str, schema_name: str, table_name: str
    ) -> None:
        """A store that shares a view of each replica fixes the view's columns when it is made
        (Snowflake): over a replica of other columns it answers nothing until it is made again."""
        runtime = self._runtime_for(state)
        if not hasattr(runtime, "publish_replica_view"):
            return
        names = {"source_id": source_id, "schema_name": schema_name, "table_name": table_name}
        address = self.replica_address(state, **names)
        view = self.export_view_address(state, **names)
        await runtime.publish_replica_view(
            view_schema=view.schema,
            view_table=view.table,
            schema=address.schema,
            table=address.table,
            replace=True,
        )

    # -- store write face --------------------------------------------------

    async def landed_table_exists(self, state: Any, *, schema: str, table: str) -> bool:
        """Whether ``schema.table`` has been landed, asked where it lands: an engine with a native
        store whose runtime lands itself (``select_write_face`` ENGINE_NATIVE, keyed on
        ``native_store`` alone) answers from its own store's catalog, and must -- a runtime that
        lands and cannot say what it landed raises; any other engine asks the base store's catalog.

        The native case resolves no store DSN: its tables are the runtime's own, so an engine whose
        runtime is its store and that declares no DSN (embedded chdb, ``_own_warehouse_materialize_
        default`` with no engine URL) answers from the runtime instead of raising
        ``MaterializeStoreUnconfigured`` for a store it never reads (r516 B3). Asked of the store
        alone (REQ-1912): no registered source is attached for it, so any org the engine serves is
        answered (REQ-2281)."""
        runtime = self._store_runtime()
        if self.engine.native_store is not None and hasattr(runtime, "land_table"):
            return await runtime.landed_table_exists(schema=schema, table=table)
        return await super().landed_table_exists(state, schema=schema, table=table)

    async def analyze_landed_table(
        self, state: Any, *, catalog: str | None, schema: str, table: str
    ) -> None:  # REQ-280, REQ-1688
        """An embedded DuckDB store is a DuckDB table: the engine's own ANALYZE is the store's (and
        the single connection is the only writer). Every other store is analyzed through its own
        connection (base), because DuckDB's ANALYZE on an attached table is a VACUUM it refuses."""
        runtime = self._runtime_for(state)
        if getattr(runtime, "_store_is_duckdb", lambda: False)():
            with self.isolated_sync(state) as conn:
                conn.execute(f'ANALYZE {catalog}.{schema}."{table}"')
                conn.fetchall()
            return
        await super().analyze_landed_table(state, catalog=catalog, schema=schema, table=table)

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
        """Land ``rows`` by the one land-face decision (REQ-848): ``select_write_face`` picks
        ENGINE_NATIVE — land through the runtime's own connection, into the engine's own store (the
        DuckDB single-connection case, REQ-989, and every other native store whose runtime lands
        itself) — or the base ``store_writer`` DSN path (a separate relational store). The selector
        replaces the former ``hasattr(runtime, 'land_table')`` probe so the face is chosen in one
        place; ENGINE_NATIVE still requires a runtime that lands itself."""
        from sqlalchemy import make_url

        from provisa.federation.materialization import WriteFace, select_write_face

        backend_type = make_url(self.engine.materialize_store()).get_backend_name()
        runtime = self._runtime_for(state)
        if select_write_face(self.engine, backend_type) is WriteFace.ENGINE_NATIVE and hasattr(
            runtime, "land_table"
        ):
            return await runtime.land_table(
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
        return await super().land_source_table(
            state,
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
        """Whether this engine's runtime appends an Arrow batch to its store (REQ-990)."""
        return hasattr(self._store_runtime(), "append_arrow")

    async def append_arrow(
        self,
        state: Any,
        *,
        schema: str,
        table: str,
        columns: Sequence[tuple[str, str]],
        batch: pa.RecordBatch,
    ) -> None:  # REQ-990, REQ-2404
        del state
        await self._store_runtime().append_arrow(
            schema=schema, table=table, columns=columns, batch=batch
        )

    async def apply_change_group(self, state: Any, group: list[Any]) -> None:
        """Apply a group of changes through the runtime when it holds the store's own
        connection, as ``apply_cdc_events`` does; otherwise the base store connection."""
        runtime = self._runtime_for(state)
        if hasattr(runtime, "apply_change_group"):
            await runtime.apply_change_group(group)
            return
        await super().apply_change_group(  # pyright: ignore[reportAttributeAccessIssue]
            state, group
        )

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
        """Apply CDC events through the runtime when it holds the store's own connection (DuckDB,
        REQ-989 — a second connection cannot open a file the engine already ATTACHed); otherwise the
        base ``store_writer`` DSN path (every other native store) applies unchanged."""
        runtime = self._runtime_for(state)
        if hasattr(runtime, "apply_cdc_events"):
            return await runtime.apply_cdc_events(
                schema=schema,
                table=table,
                columns=columns,
                pk_columns=pk_columns,
                events=events,
            )
        # pyright reports this as an unresolved attribute on `object` despite EngineBackend
        # (backend.py) defining apply_cdc_events and NativeEngineBackend.__mro__ resolving
        # exactly as NativeEngineBackend -> EngineBackend -> object (confirmed live) — a static-
        # analysis false positive, not a real gap.
        return await super().apply_cdc_events(  # pyright: ignore[reportAttributeAccessIssue]
            state,
            schema=schema,
            table=table,
            columns=columns,
            pk_columns=pk_columns,
            events=events,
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
        """Converge an MV's store table through the runtime's own connection when it holds one
        (DuckDB, REQ-989); otherwise the base ``store_writer`` DSN path applies unchanged."""
        runtime = self._runtime_for(state)
        if hasattr(runtime, "reconcile_mv_table"):
            outcome = await runtime.reconcile_mv_table(
                schema=schema, table=table, columns=columns, pk_columns=pk_columns
            )
            await self._reconcile_mv_metadata(state, runtime, schema, table, pk_columns)
            return outcome
        return await super().reconcile_mv_table(
            state, schema=schema, table=table, columns=columns, pk_columns=pk_columns
        )

    async def reconcile_mv_metadata(
        self, state: Any, *, schema: str, table: str, pk_columns: list[str] | None = None
    ) -> None:
        """The refresh's hook (REQ-1652/1654/1655): after an MV store table is created or refreshed
        through the engine, its declared metadata converges onto it."""
        await self._reconcile_mv_metadata(
            state, self._runtime_for(state), schema, table, pk_columns
        )

    async def _reconcile_mv_metadata(
        self, state: Any, runtime: Any, schema: str, table: str, pk_columns: list[str] | None
    ) -> None:
        """REQ-1652/1654/1655 for an MV: the keys, descriptions and tags its ``__derived__``
        registration declares converge onto its store table right after that table is converged --
        the "on MV creation" hook. A store without the metadata hook (enforcing) gets none."""
        if not hasattr(runtime, "reconcile_landed_metadata"):
            return
        tdb = getattr(state, "model_db", None)
        if tdb is None:
            return
        from provisa.api.admin.db_queries import fetch_tables
        from provisa.federation.landed_keys import (
            LandedTable,
            derived_registration,
            key_plan_for,
        )

        async with tdb.acquire() as conn:
            row = derived_registration(await fetch_tables(conn), table)
        if row is None:
            return  # a store table no registration describes: nothing declared to apply
        landed = LandedTable(
            "__derived__", row["schema_name"], row["table_name"], tuple(pk_columns or ())
        )
        plan = await key_plan_for(state, [landed])
        # the MV's store address differs from its registration name (view_table_name, in the views schema)
        plan.store_parts = {landed.identity: (runtime.ensure_materialize_attached(), schema, table)}
        await runtime.reconcile_landed_metadata(plan)

    def mv_store_broker(self, state: Any) -> Any:
        """The runtime's store broker when MV writes cannot run as engine SQL (REQ-1901: an embedded
        DuckDB-file store), else ``None`` — the runtime decides; one without a broker has none.
        A property of the engine and its store, like the store's catalog (``_store_catalog``,
        REQ-1912), so no registered source is attached for it: any org the engine serves is
        answered, its tables addressed by its own replicas schema (REQ-2281)."""
        del state
        runtime = self._store_runtime()
        return runtime.mv_store_broker() if hasattr(runtime, "mv_store_broker") else None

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
        """Persist an MV's recomputed rows through the runtime's own connection when it holds one
        (DuckDB, REQ-989); otherwise the base ``store_writer`` DSN path applies unchanged."""
        runtime = self._runtime_for(state)
        if hasattr(runtime, "persist_mv_table"):
            return await runtime.persist_mv_table(
                schema=schema,
                table=table,
                columns=columns,
                rows=rows,
                persist=persist,
                pk_columns=pk_columns,
                match_floor=match_floor,
            )
        return await super().persist_mv_table(
            state,
            schema=schema,
            table=table,
            columns=columns,
            rows=rows,
            persist=persist,
            pk_columns=pk_columns,
            match_floor=match_floor,
        )

    # -- execution -------------------------------------------------------------

    async def execute(
        self,
        state: Any,
        statement: BoundStatement,
        *,
        session_hints: dict[str, str] | None = None,  # pyright: ignore[reportUnusedParameter]
        fresh: bool = False,  # pyright: ignore[reportUnusedParameter]
        conn_kwargs: dict | None = None,  # pyright: ignore[reportUnusedParameter]
        span_attrs: dict[str, str] | None = None,
        extra_table_attrs: list[dict[str, str]] | None = None,  # pyright: ignore[reportUnusedParameter]
    ) -> QueryResult:
        # session_hints/fresh/conn_kwargs/extra_table_attrs are part of the polymorphic execute()
        # signature EngineBackend's callers share across engines (session_hints/conn_kwargs steer a
        # per-connection driver session Trino's terminal needs; fresh/extra_table_attrs are cache-
        # freshness and report-column hints other terminals consult) — a native engine has one
        # single in-process connection with no such session to steer, so it accepts and ignores
        # them rather than breaking the shared call site every engine's execute() must match.
        # The ops `queries` report reads spans named provisa.query.* and lifts their provisa.*
        # attributes into the trace table (TRACE_ATTR_COLS). The Trino terminal names its span
        # that way in trino_flight.execute_trino_flight; a native engine has no such executor, so the terminal names
        # it here — otherwise every native-engine org's report is blank.
        span_name = f"provisa.query.{self.dialect}" if span_attrs else f"{self.dialect}.execute"
        with _stage(_tracer, span_name, name="execute") as span:
            span.set_attribute("db.system", self.dialect)
            # REQ-2394: the system's own work (no principal's attributes) is recorded without its
            # values, which a reader of the trace may not be served.
            text = statement.text if span_attrs else without_values(statement.text, self.dialect)
            span.set_attribute("db.statement", text[:1000])
            if span_attrs:
                for k, v in span_attrs.items():
                    span.set_attribute(k, v)
            # _runtime_for's lazy _attach_registered() is a plain synchronous method: on a
            # source's FIRST attach it runs blocking DDL (IMPORT FOREIGN SCHEMA) + ANALYZE
            # against the remote FDW source directly -- for a ClickHouse-backed foreign table,
            # live-confirmed ANALYZE alone can take 100s of seconds. Called un-wrapped, this ran
            # straight on the shared governance event loop (REQ-1882's exact pattern), starving
            # every other concurrent request for the whole attach+ANALYZE duration and surfacing
            # as an empty-message ~120s timeout with zero server-side trace. Off-loaded via the
            # default executor, matching every other REQ-1882 fix site.
            runtime = await self._attached_runtime(state, statement)
            # REQ-1914: a write waited for the walk of its sources, which may have moved one.
            before_kept()()
            # REQ-2087: inside the stage, whose span keeps the error.
            with source_errors(statement):
                return await runtime.run(*self._runtime_call(statement))

    def describe_sync(self, state: Any, statement: BoundStatement) -> ResultStream | None:
        runtime = self._reading(state, statement)
        describe = getattr(runtime, "describe_sync", None)
        if describe is None:
            return None
        with source_errors(statement):
            return describe(*self._runtime_call(statement))

    def execute_sync(
        self,
        state: Any,
        statement: BoundStatement,
        *,
        session_hints: dict[str, str] | None = None,
    ) -> ResultStream:
        # A native runtime ignores session_hints exactly as its async ``execute`` does — the
        # hints (FTE retry_policy etc.) are Trino session properties with no native analogue.
        del session_hints
        # REQ-1910: the stream's opening is the request's execute stage, as Trino's
        # (trino_flight.execute_trino_flight_sync): in debug detail a span with the statement.
        with _stage(_tracer, f"{self.dialect}.execute", name="execute") as span:
            span.set_attribute("db.system", self.dialect)
            span.set_attribute("db.statement", statement.text[:1000])
            runtime = self._reading(state, statement)
            before_kept()()  # REQ-1914: a write waited for the walk of its sources
            with source_errors(statement):
                result = runtime.run_sync(*self._runtime_call(statement))
            return told_stream(result, statement)

    def refresh_live_relations(self, state: Any, sql: str) -> None:
        """REQ-1867: re-point the in-place reads ``sql`` names at their sources' current data,
        for a statement the runtime does not run itself (pgwire's raw passthrough). The
        passthrough reads through a pooled Postgres connection only; a runtime with none refuses
        it here, before anything is read (:meth:`borrow_raw_pg_connection`)."""
        self._passthrough_runtime(state).refresh_live_relations(sql)

    def borrow_raw_pg_connection(self, state: Any) -> Any:
        """One connection from the runtime's own read pool, for pgwire's raw-DataRow passthrough
        (REQ-1863). Only a runtime that pools genuine Postgres connections offers one; for any
        other runtime the passthrough does not apply, and the statement is decoded."""
        return self._passthrough_runtime(state).borrow_raw()

    def _passthrough_runtime(self, state: Any) -> Any:
        """The runtime, when it pools genuine Postgres connections the raw passthrough reads
        through; :class:`PassthroughError` otherwise (the statement is then decoded). So too while
        a code source's sidecar is down (REQ-2267): which tables the passthrough's text reads is
        not known here, and the decoded statement starts the one it reads (``_reading``)."""
        from provisa.federation.codehost_connectors import ended_sidecars
        from provisa.pgwire.pg_passthrough import PassthroughError

        down = ended_sidecars()
        if down:
            raise PassthroughError(f"the sidecar of code source {min(down)!r} is not running")
        runtime = self._runtime_for(state)
        if not hasattr(runtime, "borrow_raw"):
            raise PassthroughError(
                f"engine {self.engine.name!r} has no pooled Postgres connection to read through"
            )
        return runtime

    # -- engine-specific transports (Arrow) (REQ-986, REQ-1219) ----------------
    # Routed here only for engines whose capabilities declare ARROW / ARROW_STREAM (the runtime gates
    # on capability before dispatch). A runtime with a NATIVE Arrow reader (duckdb / snowflake) uses
    # it directly (zero-copy). A ROWS-only runtime (pg / sqlalchemy) has no ``run_arrow*`` method, so
    # its lazy row stream is packed into Arrow batches by the generic adapter (REQ-1219): bounded, not
    # zero-copy. This is a genuine strategy choice, not a silent row fallback — the engine DECLARES
    # ARROW/ARROW_STREAM only because this adapter backs it.

    def execute_arrow(self, state: Any, statement: BoundStatement):
        call = self._runtime_call(statement)
        rt = self._reading(state, statement)
        import pyarrow as pa

        from provisa.federation.runtime_support import arrow_batches_from_rows

        with source_errors(statement):
            if hasattr(rt, "run_arrow"):
                return rt.run_arrow(*call)
            schema, batches = arrow_batches_from_rows(rt.run_sync(*call))
            return pa.Table.from_batches(list(batches), schema=schema)

    def execute_stream(self, state: Any, statement: BoundStatement):
        call = self._runtime_call(statement)
        rt = self._reading(state, statement)
        from provisa.federation.runtime_support import arrow_batches_from_rows

        with source_errors(statement):
            if hasattr(rt, "run_arrow_stream"):
                schema, batches = rt.run_arrow_stream(*call)
            else:
                schema, batches = arrow_batches_from_rows(rt.run_sync(*call))
        return schema, SourceBatches(batches, statement)

    def execute_read(self, state: Any, statement: BoundStatement, *, kept: bool) -> ResultStream:
        call = self._runtime_call(statement)
        rt = self._reading(state, statement)
        # REQ-1867: kept or not, one read; what the cache keeps of it carries its rows' reader.
        del kept
        with source_errors(statement):
            read = rt.run_arrow_read if hasattr(rt, "run_arrow_read") else rt.run_sync
            result = read(*call)
        return told_stream(result, statement)

    # -- cache terminal (materialization store) --------------------------------

    @contextmanager
    def isolated_sync(self, state: Any):
        """The API-result cache terminal: the runtime connection with the materialization store
        attached. Cache writes land in the store — never the engine's transient storage. A missing
        store errors at attach (the engine invariant). Yields an :class:`EngineSession`, never the
        raw physical-driver connection — the runtime's connection is shared/persistent, so the
        session is not closed on exit. On a runtime that serializes its one connection, the
        session holds that connection for the whole block, so the block runs no ``run()`` of its
        own and awaits nothing.

        REQ-1901: an embedded DuckDB-file store is never ATTACHed on the runtime connection, so
        ``mat_store`` does not exist there; the session then runs every cache statement against
        the store through the store broker instead."""
        from provisa.executor.session import StoreBrokerSession

        rt = self._runtime_for(state)
        rt.ensure_materialize_attached()
        broker = self.mv_store_broker(state)
        if broker is not None:
            yield StoreBrokerSession(broker)
            return
        with self._cache_connection(rt) as conn:
            yield self._cache_session(
                conn, dialect=self.dialect, placeholder=self._cache_bind_placeholder
            )

    @contextmanager
    def _cache_connection(self, rt: Any) -> Iterator[Any]:
        """The connection the cache terminal's session runs on: the runtime's own.

        Every runtime declares the lock its run() holds on this connection (``connection_lock``),
        and the session is held under it: a runtime whose run() shares one DBAPI connection
        across executor threads (SqlAlchemyFederationRuntime: PyMySQL's connection is not
        shareable between threads, and two statements in flight on it put its replies out of
        sequence and close its socket, REQ-1912, REQ-2236) declares that lock; the others declare
        none. A runtime that declares nothing raises AttributeError naming the attribute."""
        with rt.connection_lock:
            yield rt.connection

    def _materialize_store_ref(self, state: Any) -> str | None:
        """A native engine's source exposure is not itself a durable catalog, so API results a source
        cannot reach live are cached in the materialization store, attached under its alias. A missing
        store is a hard error (raised by the runtime)."""
        return self._runtime_for(state).ensure_materialize_attached()

    def materialize_store_target(self, state: Any, org_id: str) -> tuple[str, str]:
        """A native engine writes MVs into its OWN materialization store — the catalog it attaches the
        store under (``ensure_materialize_attached``: DuckDB → ``mat_store``, Databricks → its Unity
        catalog, BigQuery → its project) and the runtime's declared MV schema — NOT the Postgres
        store-engine default. Hardcoding ``postgresql`` here failed the refresh with "Catalog with name
        postgresql does not exist" on a DuckDB deployment. An engine whose store terminal is not wired
        (ClickHouse) raises from ``ensure_materialize_attached`` — explicit, never a wrong target."""
        rt = self._runtime_for(state)
        return rt.ensure_materialize_attached(), rt.mv_store_schema(org_id)


async def rebuild_emptied(state: Any, key: tuple[str, str, str]) -> None:
    """The replica ``key``, whose table a reconcile re-created empty: recorded as unbuilt, and a
    build of it requested."""
    from provisa.federation import replica_state

    async with state.tenant_db.acquire() as conn:
        if await replica_state.unbuild(conn, key):
            await replica_state.request_build(conn, key, replica_state.REASON_MODEL)
    _log.warning("the replica of %s.%s.%s was re-created empty; a build is requested", *key)
