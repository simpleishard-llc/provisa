# Copyright (c) 2026 Kenneth Stott
# Canary: 8b2d4c71-6a09-4f53-9e12-3c7a0d4f8b61
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Pluggable federation engine and its derived engine catalog (REQ-840, REQ-841, REQ-843).

A ``FederationEngine`` INSTANCE owns its connector collection keyed by source_type. The
three driver classes are defined purely by the collection's contents (REQ-840):
- broad federator     — many source types (Trino)
- partial federator   — a subset (DuckDB: postgres + file scanners)
- self-only warehouse — only its own store (Snowflake)

Reachability is a lookup, binary and connector-presence-defined (REQ-840):
``reachable(source_type) == source_type in engine.connectors``. Swapping the engine
swaps the connector collection; planner/cache/freshness logic is unchanged.

The engine catalog is DERIVED, rebuildable state (REQ-843): connectors project the asset
registry into it on create/drop and on a full startup reconcile. A missing or stale entry
re-projects from the registry — never a fallback or error-and-continue.
"""

from __future__ import annotations

from enum import Enum
from dataclasses import dataclass
from collections.abc import Callable, Mapping, Sequence
from typing import TYPE_CHECKING, Any

from provisa.codesource.languages import ATTACHED_CODE_TYPES
from provisa.core.source_type_descriptor import declared, types_with
from provisa.federation.connector_base import CatalogEntry, Connector

if TYPE_CHECKING:
    from provisa.core.models import Source
    from provisa.federation.connector_base import Capability


class UnreachableSource(Exception):  # REQ-841
    """Raised when a source has no connector for the selected engine."""

    def __init__(self, engine: str, source_type: str, detail: str | None = None) -> None:
        self.engine = engine
        self.source_type = source_type
        super().__init__(detail or f"engine {engine!r} cannot reach source type {source_type!r}")


class MaterializeStoreUnconfigured(Exception):  # REQ-826
    """No materialization store exists — neither an explicit ``materialize_store_url`` nor a default
    declared by the engine. A store MUST exist; this is a hard error, never a fallback."""

    def __init__(self, engine: str) -> None:
        self.engine = engine
        super().__init__(
            f"engine {engine!r} has no materialization store: set materialize_store_url or use an "
            "engine that declares a default store"
        )


class StoreOutsideEngineDatabase(ValueError):
    """A store an engine that reads its replicas only in the database it runs in cannot read:
    rows landed there are never seen by a query, so it is refused rather than written."""

    def __init__(self, engine: str, runs_in: str, store: str) -> None:
        from sqlalchemy import make_url

        def shown(dsn: str) -> str:
            return make_url(dsn).render_as_string(hide_password=True)

        super().__init__(
            f"the {engine} engine runs in {shown(runs_in)} and reads its replicas there, but its "
            f"materialization store is {shown(store)}, so a query would never see what lands "
            "there. Leave PROVISA_MATERIALIZE_URL, materialize_store_url, the org's own store and "
            "its region's replicas store unset, or name the engine's database in them"
        )


class DriverClass(str, Enum):  # REQ-840
    BROAD = "broad"  # reaches many external source types (Trino)
    PARTIAL = "partial"  # reaches a subset (DuckDB)
    SELF_ONLY = "self_only"  # reaches only its own store (Snowflake)


class UndeclaredTrait(Exception):  # REQ-897
    """A DECLARED capability trait was read where a planner decision needs it, but the engine never
    declared it. Traits are planner INPUTS (REQ-897); a decision on an unset trait is a declaration
    gap, never a silently-guessed default — fail loud (CLAUDE.md: no fallback on a missing value)."""

    def __init__(self, engine: str, trait: str) -> None:
        self.engine = engine
        self.trait = trait
        super().__init__(f"engine {engine!r} did not declare capability trait {trait!r}")


@dataclass(frozen=True)
class EngineTraits:  # REQ-897
    """The DECLARED capability traits of a federation engine — a first-class descriptor the planner
    reads as INPUTS (REQ-897), not inferred from incidental plumbing (connector count / driver class
    alone). Orthogonal dimensions: reach (driver_class), scale (mpp), storage (file_native / pooled /
    transactional), transport (streaming). Connector-level pushdown is per (engine, source_type) and
    lives on connector ``Capability`` (REQ-842) — read via ``FederationEngine.connector_pushdown()``,
    the same Capability promote.should_promote / plan_mask_evaluation read (no duplicate trait)."""

    reach: DriverClass  # reach dimension — BROAD (native federation) / PARTIAL / SELF_ONLY
    mpp: bool  # scale dimension — distributes execution across a cluster
    file_native: bool  # storage — scans file/object sources IN PLACE (no landing)
    pooled: bool  # storage — server-side connection pooling for the engine's own store
    transactional: bool  # storage — the engine's own store supports transactional writes
    streaming: bool  # transport — lazy Arrow record-batch streaming (EngineCapability.ARROW_STREAM)


class EngineCatalog:  # REQ-843
    """Derived, rebuildable engine-catalog state — a name -> CatalogEntry projection."""

    def __init__(self) -> None:
        self._entries: dict[str, CatalogEntry] = {}

    def add(self, entry: CatalogEntry) -> None:
        self._entries[entry.name] = entry

    def remove(self, name: str) -> bool:
        return self._entries.pop(name, None) is not None

    def get(self, name: str) -> CatalogEntry | None:
        return self._entries.get(name)

    def entries(self) -> list[CatalogEntry]:
        return list(self._entries.values())

    def refresh(self, entries: list[CatalogEntry]) -> None:
        """Replace the whole projection (full reconcile)."""
        self._entries = {e.name: e for e in entries}


class FederationEngine:  # REQ-840
    """A federation engine: a named connector collection plus its derived catalog."""

    def __init__(
        self,
        name: str,
        connectors: Sequence[Connector],
        *,
        native_store: str | None = None,
        driver_class: DriverClass | None = None,
        mpp: bool = False,
        file_native: bool | None = None,
        pooled: bool | None = None,
        transactional: bool | None = None,
        catalog_qualified: bool = True,
        backend_factory: Any = None,
        capabilities: Any = None,
        default_materialize_store: Any = None,
        supported_materialize_stores: frozenset[str] | None = None,
        unreachable: Mapping[str, str] | None = None,
    ) -> None:
        self.name = name
        # The source types no reader in this deployment can read, with what is missing (REQ-1142,
        # NOT ATTACHABLE MEANS REPLICA; REQ-1998): the engine cannot read them in place and nothing
        # lands them. A type the engine cannot read in place but Provisa can land is not here: it
        # is a replica. Shown when such a source is added, naming what is missing.
        self.unreachable: dict[str, str] = dict(unreachable or {})
        # DECLARED (REQ-1730), defaults True (every engine already exercised through this harness
        # supports it): whether this engine's own SQL dialect can express a catalog-qualified
        # (catalog.schema.table, 3-part) physical reference at all. Trino/DuckDB genuinely need
        # per-source catalog qualification (a Trino catalog IS a real per-source connector
        # registration; DuckDB genuinely ATTACHes multiple databases); Snowflake/Databricks/BigQuery
        # also use real 3-part addressing natively. A self-only engine's catalog is either constant
        # across every source (mssql/snowflake-as-self-only — qualifying with it adds no
        # disambiguating information) or, for genuine PostgreSQL specifically, PHYSICALLY IMPOSSIBLE
        # — verified live (REQ-1730 engine-swap harness, 2026-09-20): registering elasticsearch
        # under DuckDB then rebooting into the `pg` engine raised Postgres's own native
        # ``cross-database references are not implemented`` error on the very first query, since
        # real Postgres has no cross-database queries at all, regardless of what the catalog name
        # is. Only ``pg`` is declared False here; the postgres-WIRE-COMPATIBLE generic `_RDB_KINDS`
        # engines (greenplum/cockroachdb/yugabytedb/opengauss) are NOT changed — their actual
        # cross-database support varies by product and version and has not been verified either
        # way, so guessing here would be exactly the kind of unverified assumption this project's
        # own conventions rule out; they keep today's default (True) until someone actually tests
        # one live.
        self.catalog_qualified = catalog_qualified
        # The _ENGINE_BUILDERS key this instance was selected under. build_engine — the one place the
        # runtime picks an engine — stamps the key it resolved, which is what the admin API reports as
        # the LIVE engine. It is not always self.name: "trino"/"trino-byo" and
        # "clickhouse"/"clickhouse-server" share a runtime, and build_pg_engine names itself "postgres".
        self.selected_key = name
        # A zero-arg callable returning this engine's DECLARED default materialization-store DSN (or
        # None). Set per engine in build_*_engine — the ONE place an engine names its own default.
        self._default_store_fn = default_materialize_store
        # REQ-1922: the store of the org lane this engine was built for (``pin_materialize_store``).
        self._pinned_store: str | None = None
        # REQ-2006: the most memory an in-process engine built for one org may use, in bytes; None
        # leaves the engine's own default. Set on a demo sandbox's engine before its first use.
        self.memory_limit: int | None = None
        # The org whose folder holds an in-process engine's temporary files (DuckDB's spill), so
        # they are kept, and encrypted, with the org's own files (REQ-1992). Set by the runtime
        # that builds the engine for an org, before its first use.
        self.temp_org: str | None = None
        # The SQLAlchemy backend names (``make_url(dsn).get_backend_name()``) this engine's own
        # connector can actually write a materialization into — None means unrestricted (not yet
        # verified either way for this engine, so no check is asserted rather than guessed). Trino's
        # postgresql-connector LANDS the replica via a direct Postgres connection (never through
        # Trino itself); an S3/Iceberg or embedded-file store is feasible in principle but nothing
        # implements it, so a BYO org store or an explicit ``materialize_store_url`` naming one is a
        # named config error here rather than a mysterious runtime failure deep in a landing path.
        self._supported_materialize_stores = supported_materialize_stores
        # Transports this engine advertises (REQ-825), e.g. Arrow Flight. The engine declares its own
        # capabilities here — the generic seam reads them and never hardcodes a per-engine table.
        self._capabilities = capabilities
        # The engine's concrete terminal implementation (execute/dialect/lifecycle/introspection).
        # A Trino engine attaches TrinoBackend; native engines use the default EngineBackend. This
        # is what keeps every Trino reference inside the Trino engine instance and out of the seam.
        self._backend_factory = backend_factory
        self._backend: Any = None
        # Prebuilt candidate connectors in PRECEDENCE order (first per source_type wins). Optimistic
        # until discover() probes them; connectors is the active set queried by reachable().
        self._candidates: list[Connector] = list(connectors)
        self.connectors: dict[str, Connector] = {}
        # REQ-1867: opt-in reaches, apart from the per-type reach in ``connectors`` (see
        # Connector.opt_in_reach); a source reaches one only by asking (connector_for_source).
        self.scan_connectors: dict[str, Connector] = {}
        from provisa.federation.codehost_connectors import natives_win

        # REQ-2486: a type's native in-place connector wins over its code host.
        for c in natives_win(self._candidates):
            (self.scan_connectors if c.opt_in_reach else self.connectors).setdefault(
                c.source_type, c
            )
        self.catalog = EngineCatalog()
        # The source_type of the engine's OWN store, into which it materializes natively
        # (DuckDB → "duckdb", Snowflake → "snowflake"); None for a pure federator (Trino).
        self.native_store = native_store
        # An engine DECLARES its class (REQ-894/895). When unset, fall back to the count/mechanism
        # heuristic for ad-hoc engines.
        self._driver_class = driver_class
        # Whether the engine distributes execution across a cluster. ORTHOGONAL to reach/driver_class
        # (REQ-894/895): Snowflake is SELF_ONLY reach yet MPP; DuckDB/Postgres reach several sources
        # yet are single-node. Informational today; a planner input later (e.g. push a large
        # federated join to an MPP engine, or gate the single-node→MPP tier graduation).
        self.mpp = mpp
        # DECLARED storage traits (REQ-897) — first-class planner INPUTS, not inferred from plumbing.
        # None ⇒ undeclared: reading one where a decision needs it raises UndeclaredTrait (fail loud).
        # file_native: the engine scans file/object sources in place (a SCAN reach) with no landing.
        # pooled: the engine's own store does server-side connection pooling. transactional: that
        # store supports transactional (atomic) writes. Consolidated with reach/mpp/streaming into the
        # ``traits`` descriptor the planner reads.
        self._file_native = file_native
        self._pooled = pooled
        self._transactional = transactional

    # -- backend (REQ-825/840): the engine's concrete terminal implementation ---

    @property
    def backend(self) -> Any:
        """The engine's backend — built once from its factory (Trino → TrinoBackend) or the default
        native EngineBackend. Every engine-specific terminal (execute/dialect/lifecycle/introspect)
        lives here, so the generic runtime seam never branches on the engine name."""
        if self._backend is None:
            from provisa.federation.backend import EngineBackend

            self._backend = (self._backend_factory or EngineBackend)(self)
        return self._backend

    @property
    def dialect(self) -> str:
        """The physical SQL dialect the engine speaks (transpile target)."""
        return self.backend.dialect

    @property
    def capabilities(self) -> Any:
        """The transports this engine advertises (REQ-825). Defaults to row-oriented only."""
        from provisa.federation.runtime import EngineCapability

        return self._capabilities or frozenset({EngineCapability.ROWS})

    # -- DECLARED capability traits (REQ-897): first-class planner inputs -------

    def _trait(self, value: bool | None, name: str) -> bool:
        """Read a DECLARED trait, failing loud when a decision needs one the engine never set."""
        if value is None:
            raise UndeclaredTrait(self.name, name)
        return value

    @property
    def file_native(self) -> bool:
        """DECLARED: the engine scans file/object sources in place (a SCAN reach), no landing."""
        return self._trait(self._file_native, "file_native")

    @property
    def pooled(self) -> bool:
        """DECLARED: the engine's own store does server-side connection pooling."""
        return self._trait(self._pooled, "pooled")

    @property
    def transactional(self) -> bool:
        """DECLARED: the engine's own store supports transactional (atomic) writes."""
        return self._trait(self._transactional, "transactional")

    @property
    def streaming(self) -> bool:
        """DERIVED transport trait: the engine advertises lazy Arrow record-batch streaming."""
        from provisa.federation.runtime import EngineCapability

        return EngineCapability.ARROW_STREAM in self.capabilities

    @property
    def traits(self) -> EngineTraits:
        """The engine's DECLARED capability descriptor (REQ-897) — the consolidated planner input.
        Fails loud if any storage trait is undeclared (UndeclaredTrait)."""
        return EngineTraits(
            reach=self.driver_class(),
            mpp=self.mpp,
            file_native=self.file_native,
            pooled=self.pooled,
            transactional=self.transactional,
            streaming=self.streaming,
        )

    def connector_pushdown(self, source: Any) -> Capability:
        """The DECLARED connector-level pushdown capability (predicate/join/aggregate) for a
        registered source (REQ-897/842) — the planner's pushdown INPUT. Reconciles with
        promote.should_promote and plan_mask_evaluation, which read the same connector
        ``Capability``; no duplicate trait is introduced. Fails loud (UnreachableSource) when the
        engine cannot reach the source's type.

        Taken from the source, not only its type (REQ-2191): a JDBC source attached live on
        this engine can do what its settings for this engine turn on, and nothing else. One not
        attached here lands, and its replica is read as every landed table is."""
        from provisa.jdbc_source.attach import attach_type

        if attach_type(source, self) is not None:
            from provisa.jdbc_source.settings import capability

            return capability(source.federation_hints, self.name)
        return self.connector_for(source.type.value).capability()

    # -- reachability (REQ-840) ------------------------------------------------

    def reachable(self, source_type: str) -> bool:
        if source_type in self.unreachable:
            return False
        return (
            source_type in self.connectors
            or self._is_landable(source_type)
            or self.computes(source_type)
        )

    @staticmethod
    def computes(source_type: str) -> bool:
        """Whether the engine computes ``source_type``'s relations itself, from the relations their
        definitions read: its descriptor's ``computed_by_engine`` (the derived source, REQ-1328,
        REQ-2251). Every engine does, so every engine reaches it."""
        return source_type in types_with("computed_by_engine")

    def unreachable_reason(self, source_type: str) -> str | None:
        """What is missing for any reader in this deployment to read ``source_type`` sources, or
        None where one can (REQ-1142, REQ-1998)."""
        return self.unreachable.get(source_type)

    def _is_landable(self, source_type: str) -> bool:
        """A non-attachable remote source (openapi/graphql_remote/grpc/NoSQL/stream) is reachable
        by LANDing into the tenant materialization store — every engine can do this. This mirrors
        strategy.federate()'s ``materialize_only`` gate so catalog projection and query strategy
        agree on which sources land instead of attach (REQ-826/841)."""
        return source_type in types_with("materialize_only")

    def complete_reach(self) -> FederationEngine:  # REQ-947
        """Fill ``connectors`` with a land-reach connector for EVERY source type the engine can offer
        that it does not already ATTACH/SCAN live — the Provisa-direct DRIVERS (executor/drivers) and
        the adapter/materialize-only + connector-pgwire-replica FETCH types (source_adapters +
        strategy). After this, ``connectors`` is the complete reach and the source-creation dropdown is
        a PURE PROJECTION of it (no parallel-map union). A live-attach connector always wins — a land
        connector is added only where the engine has none for that type. Idempotent."""
        from provisa.executor.drivers.registry import available_drivers
        from provisa.source_adapters.registry import registered_types
        from provisa.federation.connector import WarehouseNativeConnector
        from provisa.federation.connector_base import Mechanism

        # REQ-1730: was the native drivers alone — silently excluded every type reachable only
        # through the generic SQLAlchemy driver (saphana, and now redshift): each had
        # a genuinely working `create_driver()` path but complete_reach() never saw it, so no engine
        # other than the type's own native ATTACH (or none at all) ever got a land-reach connector for
        # them. `available_drivers()` is the union of both registries, dependency-checked.
        direct = frozenset(available_drivers())
        fetch = frozenset(registered_types()) | _landed_types()
        for source_type in sorted(direct | fetch):
            if source_type in self.connectors:
                continue  # already reached live (ATTACH/SCAN) — attach wins over a landed replica
            if source_type in self.unreachable:
                continue  # no reader lands it either (REQ-1142)
            mechanism = Mechanism.DIRECT if source_type in direct else Mechanism.FETCH
            connector = WarehouseNativeConnector(self.name, source_type, mechanism)
            self.connectors[source_type] = connector
            self._candidates.append(
                connector
            )  # survive discover(): land connectors have no dep-probe
        return self

    def connector_for_source(self, source: Any) -> Connector:  # REQ-1867
        """The connector that reaches ``source``: an opt-in reach when the source asks for one in
        its ``federation_hints`` (``reach: "scan"``), otherwise its type's reach
        (:meth:`connector_for`). A source that asks for a reach this engine does not have for its
        type, or names a reach that does not exist, is refused by name."""
        source_type = source.type.value
        if self.asks_in_place(source) and source_type in self.code_host_types:
            # REQ-2100: a built code source, its host attached as a Postgres catalog; REQ-2267: a
            # dev-mode one, its pgwire sidecar attached the same way. A built source on an engine
            # that cannot present the host's TLS identity (ClickHouse) keeps its type's reach.
            from provisa.federation.codehost_connectors import CodeHost

            code_host = self.scan_connectors[source_type]
            if not isinstance(code_host, CodeHost):
                raise TypeError(f"{self.name}: {source_type!r}'s attach is not a code host's")
            if code_host.attaches(source):
                return code_host
            return self.connector_for(source_type)
        hints = getattr(source, "federation_hints", None) or {}
        reach = hints.get("reach")
        if reach is None or reach == "replica":
            return self.connector_for(source_type)
        if reach != "scan":
            raise ValueError(
                f"source {source.id!r}: federation hint reach={reach!r} is not one of "
                "'replica', 'scan'"
            )
        connector = self.scan_connectors.get(source_type)
        if connector is None:
            raise UnreachableSource(
                self.name,
                source_type,
                f"source {source.id!r} asks to be read in place (reach: scan), and the "
                f"{self.name!r} engine cannot read {source_type!r} sources in place",
            )
        return connector

    @property
    def code_host_types(self) -> frozenset[str]:
        """REQ-2100: the code source types whose built hosts this engine attaches; REQ-2267: the
        built-ins among them (OpenAPI, remote GraphQL, OData), attached through their sidecar."""
        from provisa.federation.codehost_connectors import CodeHost

        return frozenset(
            t
            for t, c in self.scan_connectors.items()
            if t in ATTACHED_CODE_TYPES and isinstance(c, CodeHost)
        )

    def reads_natively(self, source_type: str) -> bool:
        """REQ-2486 (amended 2026-12-26): whether this engine reads ``source_type`` in place with
        a connector of its own (Trino's Druid connector), which wins over the type's built-in
        code source: a source of the type is then saved with no code (REQ-2491)."""
        from provisa.federation.codehost_connectors import CodeHost

        reaches = (self.connectors.get(source_type), self.scan_connectors.get(source_type))
        return any(
            c is not None and not isinstance(c, CodeHost) and c.reads_in_place for c in reaches
        )

    @staticmethod
    def asks_in_place(source: Any) -> bool:
        """Whether ``source`` asks to be read in place: ``reach: "scan"`` in its federation hints
        (REQ-1867), or a code source: in built mode its image on a remote host (REQ-2100), in dev
        mode its pgwire sidecar (REQ-2267) -- a built-in one (OpenAPI, remote GraphQL, OData)
        included. REQ-2491 (4): a Neo4j or SPARQL source only by asking, else its refreshed copy."""
        from provisa.codesource.languages import served_by_code

        hints = getattr(source, "federation_hints", None)
        if (hints or {}).get("reach") == "scan":
            return True
        return source.type.value in ATTACHED_CODE_TYPES and served_by_code(source.type.value, hints)

    def connector_for(self, source_type: str) -> Connector:
        if self.computes(source_type):
            from provisa.federation.connector import EngineComputedConnector

            return EngineComputedConnector(self.name, source_type)
        connector = self.connectors.get(source_type)
        if connector is not None:
            return connector
        if source_type in self.unreachable:
            raise UnreachableSource(self.name, source_type, self.unreachable[source_type])
        # No attach/scan connector. A non-attachable remote source is not unreachable — it LANDs
        # into the materialization store (the user rule: "remote schemas are all required to be
        # landed"). Hand back a land-into-store connector so resolve() projects a LAND entry.
        if self._is_landable(source_type):
            from provisa.federation.connector import WarehouseNativeConnector

            return WarehouseNativeConnector(self.name, source_type)
        raise UnreachableSource(self.name, source_type)

    # -- materialization store (REQ-826) ---------------------------------------

    @property
    def materialize_stores(self) -> frozenset[str]:
        """The materialized-store backends this engine can USE (REQ-846) — DERIVED from its
        connectors (connectors are what the engine can reach): the source_types of the reachable
        connectors flagged ``materialized_store`` (read-back + a write face to land into). Selecting
        an engine constrains the store choice to this set. Today the proven set is ``{postgresql}``;
        it expands as connectors are flagged once each is validated end-to-end."""
        return frozenset(
            c.source_type
            for c in self.connectors.values()
            if getattr(c, "materialized_store", False)
        )

    def default_materialize_store(self) -> str | None:
        """The store this engine offers ITSELF as its materialization target, absent explicit config —
        the DECLARED default set at construction (never a silent derive-from-whatever). An engine that
        declares none returns None (then a store must be explicitly configured, else error)."""
        return self._default_store_fn() if self._default_store_fn is not None else None

    def pin_materialize_store(self, dsn: str) -> None:
        """Make ``dsn`` this engine's materialization store, whatever org a caller is bound to
        (REQ-1922): an engine built for one org's lane — its region's engine — lands that org's
        replicas and views in the store the lane names. An engine attaches its store once, at its
        first use, and that use (a boot reconcile, a background loop) may come with no org bound,
        which would otherwise have it attach the deployment's default instead."""
        self._pinned_store = dsn

    def materialize_store(self) -> str:
        """The materialization store DSN. A store MUST exist: the bound org's OWN store wins, else
        the explicitly-configured ``materialize_store_url``, else the engine's declared default; if
        none exists that is a hard error (never a fallback to inline / the engine's own runtime).

        REQ-1048: the org store is first in the precedence, not a fallback for a missing platform
        one — an org that registered its own store has said its materializations belong on its
        disk and its bill, and that decision outranks the deployment's configuration. An org that
        registered none is on the platform store by design, where the REQ-1046 quota applies.
        """
        from provisa.core.request_context import require_current_org
        from provisa.storage.byo import org_store_dsn

        # REQ-1266: the store is the bound org's to decide; work bound to no org has none.
        dsn = (
            # REQ-1922: an engine built for one org's lane lands where the lane pinned — the
            # engine is that org's, so its first user need not be bound to it.
            self._pinned_store
            or org_store_dsn(require_current_org())
            or configured_materialize_url()
            or self.default_materialize_store()
        )
        if dsn is None:
            raise MaterializeStoreUnconfigured(self.name)
        if self._supported_materialize_stores is not None:
            from sqlalchemy import make_url

            backend = make_url(dsn).get_backend_name()
            if backend not in self._supported_materialize_stores:
                raise ValueError(
                    f"engine {self.name!r} does not support a {backend!r} materialize store "
                    f"(only {sorted(self._supported_materialize_stores)} does); an org's own store, "
                    "materialize_store_url, or $PROVISA_MATERIALIZE_URL named an unsupported one"
                )
        self.backend.require_readable_store(dsn)
        # REQ-1912: replicas and materialized views each have a schema of their own, so a store
        # with no schemas is refused here — the one door every write and every read address
        # comes through.
        from provisa.federation.replica_address import require_schema_capable_store

        require_schema_capable_store(dsn)
        return dsn

    def replica_store_backend(self) -> str:
        """The backend a replicated source's rows land into, as the plan validates it (REQ-846):
        the engine's native store, or — for an engine that has none (Trino) — the type of its
        materialization store, which it reads back through its own connector for that type."""
        if self.native_store is not None:
            return self.native_store
        from sqlalchemy import make_url

        return make_url(self.materialize_store()).get_backend_name()

    # -- capability discovery (REQ-904) ----------------------------------------

    async def discover(self, fetch, *, disabled: frozenset[str] = frozenset()) -> dict:
        """Probe candidate connectors against the live engine and set the active connector set.

        A connector STRUCK by the override (its key in ``disabled``) is skipped entirely — not probed.
        Every other candidate is probed; only those whose probe is available become active. For each
        source_type the first available candidate (precedence order) wins, so a richer connector can be
        preferred with a stock one as fallback. ``fetch(sql)`` is an async rows-returning callable.

        Returns a per-connector report {key: ProbeResult}. A source whose connectors are all
        unavailable is simply unreachable — resolve() raises UnreachableSource (explicit, no fallback).
        """
        from provisa.federation.connector_base import ProbeResult

        from provisa.federation.codehost_connectors import natives_win

        report: dict = {}
        available: list[Connector] = []
        for c in self._candidates:
            key = c.key or c.source_type
            if key in disabled:  # struck from the list -> do not probe
                report[key] = ProbeResult(False, "disabled by override config (not probed)")
                continue
            result = await c.probe(fetch)
            report[key] = result
            if result.available:
                available.append(c)
        active: dict[str, Connector] = {}
        opt_in: dict[str, Connector] = {}
        # REQ-2486: an available native in-place connector of a type wins over its code host.
        for c in natives_win(available):
            # first available per type wins (precedence)
            (opt_in if c.opt_in_reach else active).setdefault(c.source_type, c)
        self.connectors = active
        self.scan_connectors = opt_in
        return report

    def driver_class(self) -> DriverClass:
        """The engine's declared class, or the mechanism/count heuristic when undeclared (REQ-840)."""
        if self._driver_class is not None:
            return self._driver_class

        if self.native_store is not None and not any(
            c.reads_in_place for c in self.connectors.values()
        ):
            return DriverClass.SELF_ONLY  # cannot read anything live — all materialized into self
        # Undeclared ad-hoc engine: infer from breadth. BROAD-by-count is only a fallback — real
        # engines declare their class since BROAD means MPP, which connector count cannot imply.
        return (
            DriverClass.BROAD if len(self.connectors) >= _BROAD_THRESHOLD else DriverClass.PARTIAL
        )

    # -- exposure (REQ-841) ----------------------------------------------------

    def resolve(self, source: Source) -> CatalogEntry:
        """Expose a source by its connector's mechanism, or reject it as unreachable."""
        from provisa.security.sandbox_egress import pinned_source

        # REQ-2006: every engine attach of a source passes here, so a sandbox org's source is
        # checked where the engine is about to connect to it, and connected to at the address the
        # check resolved -- the engine never resolves its name again.
        source = pinned_source(source)  # type: ignore[assignment]
        return self.connector_for_source(source).catalog_entry(source)

    def federate(self, source: Source, *, replicated: bool = False):
        """Resolve this source's federation strategy on this engine (REQ-826)."""
        from provisa.federation.strategy import federate as _federate

        return _federate(source, self, replicated=replicated)

    # -- catalog projection / reconcile (REQ-843) ------------------------------

    def on_asset_create(self, source: Source) -> CatalogEntry:
        """Project a newly-registered asset into the engine catalog."""
        entry = self.resolve(source)
        self.catalog.add(entry)
        return entry

    def on_asset_drop(self, name: str) -> None:
        self.catalog.remove(name)

    def reconcile(self, sources: list[Source]) -> list[CatalogEntry]:
        """Rebuild the engine catalog from the registry (REQ-843 full reconcile).

        Only reachable sources project an entry; unreachable ones are omitted (a query
        against them is rejected at resolve time). The registry is the source of truth.
        """
        entries = [self.resolve(s) for s in sources if self.reachable(s.type.value)]
        self.catalog.refresh(entries)
        return entries

    def ensure_entry(self, source: Source) -> CatalogEntry:
        """Return the catalog entry, re-projecting from the registry if missing/stale (REQ-843)."""
        fresh = self.resolve(source)
        current = self.catalog.get(source.id)
        if current != fresh:  # missing or stale → re-project, never fall back
            self.catalog.add(fresh)
        return fresh


_BROAD_THRESHOLD = 3  # a connector collection reaching >= this many source types is "broad"


def build_trino_engine() -> FederationEngine:  # REQ-840 broad federator
    from provisa.federation.backend import TrinoBackend
    from provisa.federation.trino_connectors import build_trino_connectors
    from provisa.federation.runtime import EngineCapability

    return FederationEngine(
        "trino",
        build_trino_connectors(),  # the complete Trino reach — one connector per catalogable type
        driver_class=DriverClass.BROAD,  # many external source types
        mpp=True,  # distributes across a Trino worker cluster
        file_native=True,  # Hive/Iceberg/Delta lakehouse catalogs scan files in place (REQ-897)
        pooled=True,  # coordinator holds server-side pools per catalog
        transactional=False,  # DML is connector-dependent; not a general transactional store
        backend_factory=TrinoBackend,  # the only backend that references Trino
        # DECLARED default: the platform's own tenant Postgres. Trino cannot ATTACH a sqlite/openapi
        # source — TrinoPgBackedConnector LANDS it into that Postgres and Trino reads the replica
        # through a generated `postgresql` catalog, which is also what
        # backend.materialize_store_target returns. Declaring no default left the write face with no
        # store (MaterializeStoreUnconfigured) while the read face already named one. An explicit
        # materialize_store_url / $PROVISA_MATERIALIZE_URL still overrides it.
        default_materialize_store=_platform_db_materialize_default,
        # Feasible in principle (an S3/Iceberg external view, matching the ATTACH-strategy sources'
        # own external-store pattern) but nothing implements it: today only a Postgres materialize
        # store works with Trino.
        supported_materialize_stores=frozenset({"postgresql"}),
        capabilities=frozenset(
            {EngineCapability.ROWS, EngineCapability.ARROW, EngineCapability.ARROW_STREAM}
        ),
    )


def _lands_without_attach(source_type: str) -> bool:
    """Whether a ``source_type`` source lands when the engine cannot attach it: Provisa reads it
    itself (a direct driver, a source adapter, a materialize-only or pgwire-replica type), unless
    that read goes through the same DuckDB extension (REQ-1730's firebird and airport loaders)."""
    from provisa.executor.drivers.registry import available_drivers
    from provisa.federation.duckdb_extensions import LANDS_THROUGH_ITS_EXTENSION
    from provisa.source_adapters.registry import registered_types

    if source_type in available_drivers():
        return True  # Provisa's own driver lands it (firebird's, with provisa[firebird])
    if source_type in LANDS_THROUGH_ITS_EXTENSION:
        return False
    return source_type in registered_types() or source_type in _landed_types()


def _attachable(connectors: list[Connector]) -> tuple[list[Connector], dict[str, str]]:
    """REQ-1142 (Amended 2026-11-06, ATTACHABLE MEANS STAGED; NOT ATTACHABLE MEANS REPLICA): of
    the DuckDB engine's ``connectors``, those whose every needed extension is staged for the
    running DuckDB version and platform (the staged directory's manifest), and, by source type,
    what is missing for each type left with no connector that no reader lands either. A type
    Provisa lands is a replica (complete_reach gives it its land reach), never unreachable. With no
    staged directory (a source checkout on DuckDB's per-user directory) what is there is learned
    when an extension loads, and one that is not is refused by name (REQ-294: nothing is installed
    at runtime); every connector stays, less any whose extension has no build for the running
    DuckDB (REQ-1998: a sheet lands through the Sheets API on DuckDB 2.0, whatever is staged)."""
    from provisa.federation.duckdb_extensions import (
        staged_extensions,
        unstaged_needs,
        unstaged_reason,
    )

    staged = staged_extensions()
    kept: list[Connector] = []
    missing: dict[str, tuple[str, ...]] = {}
    for connector in connectors:
        needs = unstaged_needs(connector, staged)
        if not needs:
            kept.append(connector)
        elif not connector.opt_in_reach:  # an opt-in reach is asked for; its type has its own
            missing.setdefault(connector.source_type, needs)
    reached = {c.source_type for c in kept if not c.opt_in_reach}
    unreachable = {
        source_type: unstaged_reason(source_type, needs)
        for source_type, needs in missing.items()
        if source_type not in reached and not _lands_without_attach(source_type)
    }
    return kept, unreachable


def duckdb_engine_connectors() -> list[Connector]:
    """The connectors of the DuckDB engine, before what this deployment can attach is known."""
    from provisa.federation.connector_duckdb import (
        DuckDBAirportConnector,
        DuckDBBigQueryConnector,
        DuckDBClickHouseConnector,
        DuckDBCloudopsConnector,
        DuckDBCsvConnector,
        DuckDBDatabricksIcebergConnector,
        DuckDBDeltaConnector,
        DuckDBDuckdbConnector,
        DuckDBFilesConnector,
        DuckDBFirebirdConnector,
        DuckDBGovdataConnector,
        DuckDBGsheetsConnector,
        DuckDBIcebergConnector,
        DuckDBMongoConnector,
        DuckDBMssqlConnector,
        DuckDBParquetConnector,
        DuckDBPostgresConnector,
        DuckDBSalesforceConnector,
        PG_FORK_TYPES,
        DuckDBServicenowConnector,
        DuckDBJiraConnector,
        DuckDBSharepointConnector,
        DuckDBSnowflakeConnector,
        DuckDBSplunkConnector,
        DuckDBSqliteConnector,
    )
    from provisa.federation.codehost_connectors import DuckDBCodeHostConnector
    from provisa.federation.custom_connectors import load_custom_connectors

    return [
        DuckDBPostgresConnector(),
        # REQ-2488: the PostgreSQL-wire forks the scanner reads as it reads PostgreSQL.
        *(DuckDBPostgresConnector(t) for t in sorted(PG_FORK_TYPES)),
        # REQ-2100: a built code host, attached as the Postgres server it speaks as.
        *(DuckDBCodeHostConnector(t) for t in sorted(ATTACHED_CODE_TYPES)),
        DuckDBSqliteConnector(),
        DuckDBDuckdbConnector(),  # DuckDB attaches another DuckDB database in place (core)
        DuckDBCsvConnector(),
        DuckDBParquetConnector(),
        DuckDBFilesConnector(),
        # REQ-899 community-extension connectors: external DB / warehouse / SaaS reach in place.
        DuckDBMssqlConnector(),
        # Fabric Warehouse and Synapse SQL: the same TDS, signed in with Microsoft Entra.
        DuckDBMssqlConnector("fabric"),
        DuckDBMssqlConnector("synapse"),
        DuckDBMongoConnector(),
        DuckDBSnowflakeConnector(),
        # REQ-1998: md:<database>, where MotherDuck's extension loads on this DuckDB (below).
        DuckDBBigQueryConnector(),
        DuckDBFirebirdConnector(),
        DuckDBGsheetsConnector(),
        DuckDBAirportConnector(),
        DuckDBIcebergConnector(),  # core `iceberg` extension — iceberg_scan (REQ-899)
        # REQ-1867: a Databricks source read in place when its federation hints ask for it
        DuckDBDatabricksIcebergConnector(),
        DuckDBDeltaConnector(),  # core `delta` extension — delta_scan (REQ-899)
        # core `httpfs` + read_parquet of ClickHouse's HTTP interface, rewritten per query (REQ-899)
        DuckDBClickHouseConnector(),
        # REQ-1690: the Calcite pgwire connectors attached live through the postgres extension.
        DuckDBSharepointConnector(),
        DuckDBSalesforceConnector(),  # REQ-1946
        DuckDBServicenowConnector(),  # REQ-1954
        DuckDBJiraConnector(),  # REQ-2069
        DuckDBCloudopsConnector(),  # REQ-1947
        DuckDBGovdataConnector(),  # REQ-540: AskAmerica
        DuckDBSplunkConnector(),
        # REQ-1177: operator-declared custom ATTACH/SCAN extensions (config/custom_connectors.yaml).
        *load_custom_connectors("duckdb"),
    ]


def build_duckdb_engine(
    name: str = "duckdb", default_store: Any = None
) -> FederationEngine:  # REQ-840 partial federator
    from provisa.federation.connector_duckdb import DuckDBMotherDuckConnector
    from provisa.federation.duckdb_backend import DuckDBBackend
    from provisa.federation.runtime import EngineCapability
    from provisa.core.engine_memory import motherduck_extension_limit

    connectors, unreachable = _attachable(duckdb_engine_connectors())
    # REQ-1998 (Amended 2026-11-06, MOTHERDUCK IS A REPLICA WHERE IT CANNOT ATTACH; MOTHERDUCK
    # LANDS THROUGH ITS POSTGRES ENDPOINT): attached where MotherDuck's extension loads on this
    # DuckDB (and is staged, where a staged directory is named); where it does not, its replicas land through MotherDuck's Postgres endpoint
    # (complete_reach gives it its land reach).
    if motherduck_extension_limit() is None:
        connectors.append(DuckDBMotherDuckConnector())
    return FederationEngine(
        name,
        connectors,
        unreachable=unreachable,
        native_store="duckdb",
        driver_class=DriverClass.PARTIAL,
        mpp=False,  # single-node embedded engine (REQ-894)
        file_native=True,  # read_csv/read_parquet/iceberg_scan read files in place (REQ-897)
        pooled=False,  # embedded single-writer connection — no server-side pool
        transactional=True,  # DuckDB is ACID
        backend_factory=DuckDBBackend,  # in-process execution terminal (the engine's own model)
        capabilities=frozenset(
            {
                EngineCapability.ROWS,
                EngineCapability.ARROW,  # fetch_arrow_table
                EngineCapability.ARROW_STREAM,  # lazy record-batch streaming via Flight (REQ-986)
            }
        ),
        # DECLARED default: an embedded DuckDB file — the fully-embedded zero-config store (REQ-989),
        # not the platform tenant DB — unless the variant names its own. An explicit
        # materialize_store_url still overrides it.
        default_materialize_store=default_store or _embedded_duckdb_materialize_default,
    )


def build_motherduck_engine() -> FederationEngine:  # REQ-1999
    """The DuckDB engine whose store is a MotherDuck database: the in-process engine federates as
    the embedded one does, and keeps its replicas and views in MotherDuck, which every node of a
    deployment reaches -- the embedded file belongs to one node."""
    return build_duckdb_engine("motherduck", _own_warehouse_materialize_default)


def _embedded_duckdb_materialize_default() -> str | None:  # REQ-989
    """The DECLARED default materialization store for the zero-config embedded stack: an embedded
    DuckDB file in the bound org's folder on this node (REQ-1992: one file per org). Fully
    in-process, no external database — the DuckDB engine attaches it and lands into it through its
    own connection (DuckDB is single-writer). Explicit ``materialize_store_url`` still overrides
    it."""
    return embedded_store_dsn(None)


class EmbeddedStoreOnSharedMount(RuntimeError):
    """The embedded DuckDB store asked for on a data folder shared by several nodes."""

    def __init__(self) -> None:
        super().__init__(
            "the embedded DuckDB materialization store cannot serve a deployment whose nodes "
            "share one data folder (org_files.shared_mount): DuckDB has one writer, so a second "
            "node could not open it. Set materialize_store_url to a server store"
        )


def embedded_store_dsn(org_id: str | None) -> str:
    """The embedded DuckDB store of ``org_id`` (the bound org when None): ``materialize.duckdb``
    in its folder (REQ-1992). Refused by name on a data folder shared by several nodes, whose
    deployment uses a server store."""
    from provisa.core.org_files import org_root, shared_mount

    if shared_mount():
        raise EmbeddedStoreOnSharedMount()
    return f"duckdb:///{org_root(org_id) / 'materialize.duckdb'}"


def _own_warehouse_materialize_default() -> str | None:  # REQ-1637, REQ-1653
    """The DECLARED default materialization store for a SELF-ONLY warehouse engine (Snowflake): the
    warehouse itself. Its runtime is the landing terminal -- replicas live in the engine URL's
    database, exposed to the compiler's physical names as views -- so the store DSN IS the engine
    DSN. Never the platform database: a warehouse that cannot read it would then query names that
    resolve nowhere (REQ-1637). Explicit ``materialize_store_url`` still overrides it."""
    return configured_engine_url() or None


def _platform_db_materialize_default() -> str | None:
    """The DECLARED default materialization store for an ephemeral in-process engine: the platform's
    own tenant database (``TENANT_DATABASE_URL``) — the persistent store the platform always
    provisions. Explicit ``materialize_store_url`` still overrides it. Normalized to a driver-agnostic
    DSN (the SQLAlchemy ``+driver`` suffix stripped) for the store attach / asyncpg land. None when the
    platform DB is unset — then a store must be configured explicitly, else a hard error."""
    import os

    url = os.environ.get("TENANT_DATABASE_URL")
    if not url:
        return None
    from provisa.security.redaction import note_platform_address

    note_platform_address("database_login", url)
    scheme, sep, rest = url.partition("://")
    return f"{scheme.split('+', 1)[0]}://{rest}" if sep else None


def _pg_engine_database() -> str | None:
    """The DECLARED store of a pg engine: the database it runs in, the configured engine URL else
    the platform's. Replicas land there (``PgBackend.replica_target``) and every statement reads
    them there, so the two cannot be told apart. Driver-agnostic, as libpq wants it."""
    url = configured_engine_url() or _platform_db_materialize_default()
    if url is None:
        return None
    scheme, sep, rest = url.partition("://")
    scheme = scheme.split("+", 1)[0]
    return f"{'postgresql' if scheme == 'postgres' else scheme}://{rest}" if sep else url


def build_pg_engine(name: str = "postgres") -> FederationEngine:  # REQ-904
    """A Postgres-family engine with ALL prebuilt connector defs registered; discover() prunes to what
    actually works.

    No static "is it installed" config: the candidate set is fixed and each connector's probe() reports
    functional truth against the live Postgres (an FDW/extension present but not loaded is disabled).
    Candidates are ordered by PRECEDENCE — pg_duckdb is registered before file_fdw so that, when both
    probe available, pg_duckdb owns ``csv`` (richer scanner) while file_fdw remains the fallback if
    pg_duckdb is unavailable. An operator override may STRIKE connectors from the candidate list by key
    (they are then never probed — see FederationEngine.discover(disabled=...)).
    """
    from provisa.federation.runtime import EngineCapability
    from provisa.federation.connector_duckdb import (
        FileFdwConnector,
        MysqlFdwConnector,
        OracleFdwConnector,
        PgDuckdbBigQueryIcebergConnector,
        PgDuckdbCsvConnector,
        PgDuckdbDatabricksIcebergConnector,
        PgDuckdbDeltaConnector,
        PgDuckdbIcebergConnector,
        PgDuckdbJsonConnector,
        PgClickHouseFdwConnector,
        PgDuckdbMotherDuckConnector,
        PgDuckdbParquetConnector,
        PgDuckdbSnowflakeIcebergConnector,
        PgCloudopsConnector,
        PgFilesConnector,
        PgGovdataConnector,
        PgSalesforceConnector,
        PgServicenowConnector,
        PgJiraConnector,
        PgSharepointConnector,
        PgSplunkConnector,
        PG_FORK_TYPES,
        PostgresFdwConnector,
        SqliteFdwConnector,
        TdsFdwConnector,
    )
    from provisa.federation.codehost_connectors import PgCodeHostConnector
    from provisa.federation.custom_connectors import load_custom_connectors
    from provisa.federation.pg_backend import PgBackend

    return FederationEngine(
        name,
        [
            PostgresFdwConnector(),  # postgresql
            # REQ-2488: the PostgreSQL-wire forks postgres_fdw reads as it reads PostgreSQL.
            *(PostgresFdwConnector(t) for t in sorted(PG_FORK_TYPES)),
            # REQ-2100: a built code host, through postgres_fdw (probe: a directory shared for its
            # identity).
            *(PgCodeHostConnector(t) for t in sorted(ATTACHED_CODE_TYPES)),
            PgFilesConnector(),  # files (pgwire bridge, live attach — REQ-1730)
            PgSharepointConnector(),  # sharepoint (pgwire bridge, live attach — REQ-1730)
            PgSalesforceConnector(),  # salesforce (pgwire bridge, live attach — REQ-1946)
            PgServicenowConnector(),  # servicenow (pgwire bridge, live attach — REQ-1954)
            PgJiraConnector(),  # jira (pgwire bridge, live attach — REQ-2069)
            PgCloudopsConnector(),  # cloudops (pgwire bridge, live attach — REQ-1947)
            PgGovdataConnector(),  # AskAmerica (pgwire bridge, live attach — REQ-540)
            PgSplunkConnector(),  # splunk (pgwire bridge, live attach — REQ-1730)
            PgDuckdbCsvConnector(),  # csv (preferred over file_fdw)
            FileFdwConnector(),  # csv (fallback)
            PgDuckdbParquetConnector(),  # parquet
            PgDuckdbJsonConnector(),  # json
            PgDuckdbIcebergConnector(),  # iceberg (DuckDB iceberg ext; probe verifies it's compiled in)
            PgDuckdbSnowflakeIcebergConnector(),  # snowflake iceberg tables, live catalog-resolved (REQ-1867)
            # databricks: zero-copy live reach ADDED alongside the existing DIRECT reach (REQ-987),
            # resolving Unity Catalog's live Iceberg metadata pointer per source (REQ-1867).
            PgDuckdbDatabricksIcebergConnector(),
            PgDuckdbDeltaConnector(),  # delta_lake (DuckDB delta ext; probe verifies it's compiled in)
            PgDuckdbBigQueryIcebergConnector(),  # bigquery live BigLake Iceberg reach (REQ-1867)
            PgDuckdbMotherDuckConnector(),  # motherduck (pg_duckdb duckdb FDW; live ATTACH_RW)
            # clickhouse: live-verified predicate+aggregate pushdown ADDED alongside the existing
            # DIRECT reach — not a replacement (REQ-1870).
            PgClickHouseFdwConnector(),
            # mongodb: REQ-1871's wrappers/mongodb_wrapper FDW is REMOVED (Amended 2026-09-29,
            # REQ-1871) — its own capability() had already confirmed live no join-pushdown
            # support (empty "Wrappers: quals" on any join-derived predicate); a live perf-bench
            # federated join over it at 1M-row scale did not return in 6+ minutes, and the
            # maintainer decided not to carry the connector at all rather than accept that
            # failure mode. row_materialize (make_mongodb_keyed_loader, REQ-1865) is the only
            # mongodb reach for the pg engine now — see connector_duckdb.py's git history for
            # the removed class if it needs to be reconsidered.
            SqliteFdwConnector(),  # sqlite (system libsqlite3)
            MysqlFdwConnector(),  # mysql (needs a bundled client lib; probe-gated)
            TdsFdwConnector(),  # sqlserver via tds_fdw (bundled freetds; probe-gated)
            OracleFdwConnector(),  # oracle via oracle_fdw (operator-supplied Instant Client; probe-gated)
            # REQ-1177: operator-declared custom FDWs (config/custom_connectors.yaml) — probe-gated last.
            *load_custom_connectors("postgres"),
        ],
        native_store="postgres",  # its own tables are native; attached sources reference in place
        driver_class=DriverClass.PARTIAL,
        mpp=False,  # single-node: cross-server joins materialize locally (REQ-894)
        file_native=True,  # pg_duckdb / file_fdw scan csv/parquet/iceberg in place (REQ-897)
        pooled=True,  # server-side connection pooling
        transactional=True,  # PostgreSQL is ACID
        # REQ-1730: real PostgreSQL has no cross-database queries at all — verified live, see
        # FederationEngine.__init__'s own doc on this trait for the exact reproduction.
        catalog_qualified=False,
        backend_factory=PgBackend,  # in-process terminal driving PgFederationRuntime
        default_materialize_store=_pg_engine_database,
        capabilities=frozenset(
            {EngineCapability.ROWS, EngineCapability.ARROW, EngineCapability.ARROW_STREAM}
        ),  # ARROW via the generic row→batch adapter over the lazy server-side cursor (REQ-1219)
    )


def build_clickhouse_engine() -> FederationEngine:  # REQ-909 OLAP partial federator
    from provisa.federation.runtime import EngineCapability

    """A ClickHouse engine that ATTACHes external sources via native integration engines.

    Relational sources mount as a DATABASE engine (PostgreSQL/MySQL) that auto-exposes every remote
    table; file sources (csv/parquet) and MongoDB mount as a per-table TABLE engine. Everything is
    referenced in place (Mechanism.ATTACH_RW) — nothing lands. ClickHouse is its own native store, so a
    source of type ``clickhouse`` is already native. Single-node reach model like DuckDB/Postgres.
    """
    from provisa.federation.clickhouse_connectors import (
        ClickHouseCloudopsConnector,
        ClickHouseCsvConnector,
        ClickHouseDeltaLakeConnector,
        ClickHouseFilesConnector,
        ClickHouseGovdataConnector,
        ClickHouseIcebergConnector,
        ClickHouseMongoConnector,
        ClickHouseMysqlConnector,
        ClickHouseParquetConnector,
        ClickHousePostgresConnector,
        ClickHouseSalesforceConnector,
        ClickHouseServicenowConnector,
        ClickHouseJiraConnector,
        ClickHouseSharepointConnector,
        ClickHouseSplunkConnector,
        ClickHouseSqliteConnector,
    )
    from provisa.federation.clickhouse_backend import ClickHouseBackend
    from provisa.federation.clickhouse_connectors import ClickHouseCodeHostConnector
    from provisa.federation.custom_connectors import load_custom_connectors

    # ATTACH connectors reach external sources in place via ClickHouse's native integration/table
    # engines (zero-copy); every other readable source lands. Reach is derived, not a fixed list.
    # REQ-2267: a dev-mode code source's pgwire sidecar, an opt-in reach beside its type's land
    # reach (which its built sources keep), so it is outside the attach set the land is derived from.
    return FederationEngine(
        "clickhouse",
        [
            *(ClickHouseCodeHostConnector(t) for t in sorted(ATTACHED_CODE_TYPES)),
            *_warehouse_connectors(
                "clickhouse",
                attach=[
                    ClickHousePostgresConnector(),  # postgresql — CREATE DATABASE ENGINE=PostgreSQL
                    ClickHouseFilesConnector(),  # files (pgwire bridge, live attach — REQ-1730)
                    ClickHouseSharepointConnector(),  # sharepoint (pgwire bridge, live attach — REQ-1730)
                    ClickHouseSalesforceConnector(),  # salesforce (pgwire bridge, live attach — REQ-1946)
                    ClickHouseServicenowConnector(),  # servicenow (pgwire bridge, live attach — REQ-1954)
                    ClickHouseJiraConnector(),  # jira (pgwire bridge, live attach — REQ-2069)
                    ClickHouseCloudopsConnector(),  # cloudops (pgwire bridge, live attach — REQ-1947)
                    ClickHouseGovdataConnector(),  # AskAmerica (pgwire bridge, live attach — REQ-540)
                    ClickHouseSplunkConnector(),  # splunk (pgwire bridge, live attach — REQ-1730)
                    ClickHouseMysqlConnector(),  # mysql — CREATE DATABASE ENGINE=MySQL
                    ClickHouseSqliteConnector(),  # sqlite — CREATE DATABASE ENGINE=SQLite (file, REQ-1178)
                    ClickHouseMongoConnector(),  # mongodb — MongoDB table engine (columns from registry)
                    ClickHouseCsvConnector(),  # csv — S3/URL/File engine by path scheme
                    ClickHouseParquetConnector(),  # parquet — S3/URL/File engine by path scheme
                    ClickHouseIcebergConnector(),  # iceberg — IcebergS3 lakehouse engine (zero-copy)
                    ClickHouseDeltaLakeConnector(),  # delta_lake — DeltaLake lakehouse engine (zero-copy)
                    # Config-declared ClickHouse connectors (JDBC/ODBC bridge, Redis, HDFS, URL, …) — REQ-1178
                    *load_custom_connectors("clickhouse"),
                ],
            ),
        ],
        native_store="clickhouse",  # its own tables are native; attached sources reference in place
        driver_class=DriverClass.PARTIAL,
        mpp=True,  # ClickHouse distributes across shards/replicas
        file_native=True,  # S3/URL/File + Iceberg/DeltaLake table engines scan in place (REQ-897)
        pooled=True,  # server-side connection handling
        transactional=False,  # OLAP store — no general multi-statement transactions
        # REQ-1730: real ClickHouse has no catalog/schema split at all — verified live, a literal
        # 3-part reference is a SYNTAX_ERROR (position after the second dot) — same limitation as
        # real PostgreSQL's own "no cross-database queries", which is why pg carries this identical
        # trait. A statement's catalog is folded into the schema half instead
        # (catalog_folded_into_schema).
        catalog_qualified=False,
        backend_factory=ClickHouseBackend,  # in-process terminal driving ClickHouseFederationRuntime
        # REQ-1730/REQ-1633: ClickHouse is its own warehouse — a MATERIALIZED source must land INTO
        # it, not into the platform Postgres (the old default here), which ClickHouse has no
        # automatic bridge reading FROM. Same fix already applied for Snowflake/BigQuery/Databricks.
        default_materialize_store=_own_warehouse_materialize_default,
        capabilities=frozenset(
            {EngineCapability.ROWS, EngineCapability.ARROW, EngineCapability.ARROW_STREAM}
        ),  # query_arrow + query_arrow_stream over HTTP / chdb ArrowStream (REQ-909, REQ-986)
    )


def _warehouse_connectors(name: str, *, attach: Sequence[Connector] = ()) -> list[Connector]:
    """A warehouse engine's FULL connector set (REQ-897): the explicit ATTACH connectors it links in
    place, PLUS a land connector for EVERY OTHER readable source type. The land reach is DERIVED from
    what Provisa can actually read — its direct drivers/adapters, the materialize-only feeds, and the
    pgwire-replica types — never a curated demo subset: any readable source the engine cannot attach
    is materialized into the warehouse, and each connector's declared mechanism drives strategy
    (ATTACH_*→SCAN/VIRTUAL zero-copy, DIRECT/FETCH→LAND). The engine's own native store type is
    excluded (a source already in the warehouse is native, not landed)."""
    from provisa.federation.connector import WarehouseNativeConnector

    attach_types = {c.source_type for c in attach}
    readable = _provisa_direct_types() | _landed_types()
    land = sorted(readable - attach_types - {name})
    return list(attach) + [WarehouseNativeConnector(name, t) for t in land]


def build_sqlalchemy_engine(  # REQ-905: any SQLAlchemy-reachable store, zero connectors
    url: str | None = None, name: str = "sqlalchemy"
) -> FederationEngine:
    """A self-only engine defined SOLELY by a SQLAlchemy URL — zero federation
    connectors. Every source LANDs into the target store and is federated with plain
    SQL, so ANY SQLAlchemy-reachable database (Postgres, MySQL, Oracle, SQL Server,
    ClickHouse, ...) is a usable engine with no per-source connector. The URL comes
    from the arg or ``$PROVISA_ENGINE_URL``; its scheme names the native store."""
    from provisa.federation.runtime import EngineCapability
    from provisa.federation.sqlalchemy_backend import SqlAlchemyBackend

    require_engine_extra(name)
    dsn = url or configured_engine_url()
    if not dsn:
        raise ValueError("sqlalchemy engine requires a URL ($PROVISA_ENGINE_URL)")
    backend = dsn.split("://", 1)[0].split("+", 1)[0]  # postgresql+psycopg2 -> postgresql
    return FederationEngine(
        name,
        _warehouse_connectors(name),  # lands every readable source into the store (no attach)
        native_store=backend,
        driver_class=DriverClass.SELF_ONLY,  # reaches only its own store; everything lands in
        mpp=False,
        file_native=False,  # no file scanner — every source lands into the store (REQ-897)
        pooled=True,  # SQLAlchemy engine holds a server-side connection pool
        transactional=True,  # a generic RDB store is transactional
        # REQ-1730: T-SQL/Sybase genuinely support 3-part database.schema.table (mssql already
        # verified live with the default True) — Oracle does not: verified live, a real 3-part
        # FROM-clause reference is "ORA-03048: SQL reserved word '.' is not syntactically valid"
        # (Oracle's own grammar is [schema.]table[@dblink], never database.schema.table). Only
        # Oracle is narrowed here — the other ~12 `_RDB_KINDS` members (mariadb, greenplum,
        # cockroachdb, …) are UNVERIFIED for this trait, tracked rather than guessed at, same
        # discipline as the sqlglot-dialect-name gap `EngineBackend._SQLGLOT_DIALECT_ALIASES`'s own
        # comment already documents for this family.
        # Db2 LUW reads a three-part name only for a federated object (a nickname's server); a
        # local table is schema.table. From Db2's SQL reference, not yet verified live.
        # SAP HANA likewise: a three-part name reaches another tenant database only where
        # cross-database access is enabled; a local table is schema.table (HANA's SQL reference).
        catalog_qualified=backend not in ("oracle", "db2", "ibm_db_sa", "hana"),
        backend_factory=SqlAlchemyBackend,  # in-process terminal driving SqlAlchemyFederationRuntime
        # REQ-1730: was `_platform_db_materialize_default` — the shared PLATFORM Postgres, not this
        # engine's own store. A SELF_ONLY engine's whole point is "every source lands into me" (see
        # DriverClass.SELF_ONLY's own doc); landing into a DIFFERENT database than the one governed
        # queries run against left the compiler resolving names (via `fixed_catalog_for`, itself
        # once this same bug's own fix) into a database that never received the rows. Verified live:
        # before this fix, `master.default.support_tickets` and the row actually landed in the
        # platform tenant DB were two different databases. `_own_warehouse_materialize_default` is
        # the SAME function `build_snowflake_engine` already uses for the identical reason.
        default_materialize_store=_own_warehouse_materialize_default,
        capabilities=frozenset(
            {EngineCapability.ROWS, EngineCapability.ARROW, EngineCapability.ARROW_STREAM}
        ),  # ARROW via the generic row→batch adapter over the lazy row stream (REQ-1219)
    )


def build_snowflake_engine() -> FederationEngine:  # REQ-988 self-only MPP warehouse
    """Snowflake as a first-class engine (not a source reached via Trino). A self-only warehouse:
    every source LANDs into Snowflake; governed SQL runs against it in the Snowflake dialect, with
    Arrow-native read transport (fetch_arrow_all / fetch_arrow_batches) surfaced through Arrow Flight."""
    from provisa.federation.runtime import EngineCapability
    from provisa.federation.snowflake_backend import SnowflakeBackend
    from provisa.federation.snowflake_connectors import snowflake_object_link_connectors

    return FederationEngine(
        "snowflake",
        # ATTACH connectors link object/lake sources on cloud storage in place (zero-copy SCAN via an
        # external stage + external table); every other readable source lands. Reach is derived.
        _warehouse_connectors("snowflake", attach=snowflake_object_link_connectors()),
        native_store="snowflake",
        driver_class=DriverClass.PARTIAL,  # attaches cloud object/lake sources live + lands the rest
        mpp=True,  # Snowflake distributes across virtual-warehouse compute
        file_native=True,  # external tables/stages scan cloud object/lake sources in place (REQ-897)
        pooled=True,  # server-side connection pooling
        transactional=True,  # Snowflake is ACID
        backend_factory=SnowflakeBackend,
        capabilities=frozenset(
            {
                EngineCapability.ROWS,
                EngineCapability.ARROW,  # fetch_arrow_all
                EngineCapability.ARROW_STREAM,  # fetch_arrow_batches (lazy) via Flight (REQ-988)
            }
        ),
        default_materialize_store=_own_warehouse_materialize_default,
    )


def build_databricks_engine() -> FederationEngine:  # REQ-987 self-only MPP warehouse
    """Databricks SQL warehouse as a first-class engine (not a source reached via Trino). A self-only
    warehouse: every source LANDs into Databricks; governed SQL runs against it in the Databricks
    dialect, with Arrow-native read transport (Cloud Fetch) surfaced through Arrow Flight."""
    from provisa.federation.databricks_backend import DatabricksBackend
    from provisa.federation.databricks_connectors import databricks_object_link_connectors
    from provisa.federation.runtime import EngineCapability

    return FederationEngine(
        "databricks",
        # ATTACH connectors link object/lake sources on cloud storage in place (zero-copy SCAN via UC
        # external tables); every other readable source lands. Reach is derived, not a demo tuple.
        _warehouse_connectors("databricks", attach=databricks_object_link_connectors()),
        native_store="databricks",
        driver_class=DriverClass.PARTIAL,  # attaches cloud object/lake sources live + lands the rest
        mpp=True,  # Databricks distributes across its SQL-warehouse cluster
        file_native=True,  # UC external tables scan cloud object/lake sources in place (REQ-897)
        pooled=True,  # SQL-warehouse holds server-side pools
        transactional=True,  # Delta Lake ACID
        backend_factory=DatabricksBackend,
        capabilities=frozenset(
            {
                EngineCapability.ROWS,
                EngineCapability.ARROW,  # fetchall_arrow (Cloud Fetch)
                EngineCapability.ARROW_STREAM,  # lazy record-batch streaming via Flight (REQ-987)
            }
        ),
        default_materialize_store=_platform_db_materialize_default,
    )


def build_bigquery_engine() -> FederationEngine:  # REQ — BigQuery federation engine
    """BigQuery as a first-class engine. A partial-federator warehouse: object/lake sources on GCS
    (and cross-cloud via BigLake) ATTACH as zero-copy external tables (SCAN); every other readable
    source LANDs into a per-source dataset. Governed SQL runs in the BigQuery dialect with Arrow-native
    reads (Storage Read API) surfaced through Arrow Flight."""
    from provisa.federation.bigquery_backend import BigQueryBackend
    from provisa.federation.bigquery_connectors import bigquery_object_link_connectors
    from provisa.federation.runtime import EngineCapability

    return FederationEngine(
        "bigquery",
        _warehouse_connectors("bigquery", attach=bigquery_object_link_connectors()),
        native_store="bigquery",
        driver_class=DriverClass.PARTIAL,  # attaches cloud object/lake sources live + lands the rest
        mpp=True,  # Dremel distributes across BigQuery slots
        file_native=True,  # external tables (BigLake) scan GCS object/lake sources in place (REQ-897)
        pooled=True,  # BigQuery API multiplexes server-side
        transactional=False,  # analytics warehouse — no general multi-statement transactions
        backend_factory=BigQueryBackend,
        capabilities=frozenset(
            {
                EngineCapability.ROWS,
                EngineCapability.ARROW,  # to_arrow (Storage Read API)
                EngineCapability.ARROW_STREAM,  # to_arrow_iterable — lazy record batches via Flight
            }
        ),
        default_materialize_store=_platform_db_materialize_default,
    )


def _mssql_warehouse_materialize_default(
    name: str,
) -> Callable[[], str | None]:  # REQ-1730/REQ-1633
    """The DECLARED default materialization store for a SELF-ONLY warehouse engine (Fabric/Synapse):
    the warehouse itself — same reasoning as ``_own_warehouse_materialize_default`` (Snowflake/
    BigQuery/Databricks/ClickHouse), but built from ``FABRIC_SQL_SERVER``/``FABRIC_DATABASE`` (or
    the ``SYNAPSE_*`` pair) directly rather than ``configured_engine_url()``/``$PROVISA_ENGINE_URL``:
    ``MssqlWarehouseRuntime`` connects from those two separate env vars, never a single DSN (its own
    ``_new_runtime``/``__init__``), so there is no URL for ``_own_warehouse_materialize_default`` to
    read. The synthetic ``mssql://server/database`` DSN this returns is never actually connected
    with — only the store's scheme is read from it (a store with no schemas is refused,
    ``replica_address.require_schema_capable_store``); the real connection is
    ``MssqlWarehouseRuntime``'s own, already-open one."""
    server_env = "FABRIC_SQL_SERVER" if name == "fabric" else "SYNAPSE_SQL_SERVER"
    database_env = "FABRIC_DATABASE" if name == "fabric" else "SYNAPSE_DATABASE"

    def _default() -> str | None:
        import os

        server = os.environ.get(server_env)
        database = os.environ.get(database_env)
        if not server or not database:
            return None
        return f"mssql://{server}/{database}"

    return _default


def _build_mssql_warehouse_engine(name: str) -> FederationEngine:  # Fabric / Synapse
    """Microsoft Fabric Warehouse / Azure Synapse — a T-SQL MPP partial-federator warehouse. Object/
    lake sources on OneLake/ADLS ATTACH as zero-copy views over ``OPENROWSET`` (SCAN); every other
    readable source LANDs into a per-source schema. Governed SQL runs in the T-SQL dialect; reads are
    Arrow (built from the ODBC cursor). Azure AD auth (azure-identity)."""
    from provisa.federation.mssql_warehouse_backend import FabricBackend, SynapseBackend
    from provisa.federation.mssql_warehouse_connectors import openrowset_link_connectors
    from provisa.federation.runtime import EngineCapability

    return FederationEngine(
        name,
        _warehouse_connectors(name, attach=openrowset_link_connectors(name)),
        native_store=name,
        driver_class=DriverClass.PARTIAL,  # attaches OneLake/ADLS object/lake sources live + lands the rest
        mpp=True,  # Fabric/Synapse distribute across their compute
        file_native=True,  # OPENROWSET scans OneLake/ADLS object/lake sources in place (REQ-897)
        pooled=True,  # server-side connection pooling over TDS/ODBC
        transactional=(
            name == "fabric"
        ),  # Fabric Warehouse is transactional; Synapse serverless is read-only
        backend_factory=(FabricBackend if name == "fabric" else SynapseBackend),
        capabilities=frozenset(
            {
                EngineCapability.ROWS,
                EngineCapability.ARROW,  # built from the ODBC cursor
                EngineCapability.ARROW_STREAM,
            }
        ),
        # REQ-1730/REQ-1633: Fabric/Synapse is its own warehouse — a MATERIALIZED source must land
        # INTO it, not into the platform Postgres (the old default here), which it has no automatic
        # bridge reading FROM. Same fix already applied for Snowflake/BigQuery/Databricks/ClickHouse.
        default_materialize_store=_mssql_warehouse_materialize_default(name),
    )


def build_fabric_engine() -> FederationEngine:
    return _build_mssql_warehouse_engine("fabric")


def build_synapse_engine() -> FederationEngine:
    return _build_mssql_warehouse_engine("synapse")


# The federation engines. embedded PostgreSQL is NOT a separate engine — it is the ``pg`` engine on a
# bundled instance (its FDW/pg_duckdb connectors are probed by discover). Snowflake and Databricks are
# now first-class self-only warehouse engines (REQ-987/988), not merely sources reached via Trino.
_ENGINE_BUILDERS = {
    "trino": build_trino_engine,  # embedded MPP federator (Provisa-managed Trino cluster)
    "trino-byo": build_trino_engine,  # external Trino coordinator (same runtime; connection only)
    "pg": build_pg_engine,  # PostgreSQL (BYO or embedded) — FDW/pg_duckdb federation
    "duckdb": build_duckdb_engine,  # native in-process partial federator
    "motherduck": build_motherduck_engine,  # the same, its store a MotherDuck database (REQ-1999)
    "clickhouse": build_clickhouse_engine,  # embedded chdb OLAP federator (REQ-909)
    "clickhouse-server": build_clickhouse_engine,  # external ClickHouse server/cloud (same runtime, URL-driven)
    "snowflake": build_snowflake_engine,  # self-only MPP warehouse, Arrow-native (REQ-988)
    "databricks": build_databricks_engine,  # partial-federator warehouse, Arrow-native (REQ-987)
    "bigquery": build_bigquery_engine,  # partial-federator warehouse, Arrow-native (GCS external links)
    "fabric": build_fabric_engine,  # Microsoft Fabric Warehouse — T-SQL, OneLake OPENROWSET links
    "synapse": build_synapse_engine,  # Azure Synapse serverless SQL — T-SQL, ADLS OPENROWSET links
    "sqlalchemy": build_sqlalchemy_engine,  # any SQLAlchemy URL, zero connectors (self-only)
}

# The NETWORK-ADDRESSABLE relational databases the generic self-only engine reaches, one kind per
# product (REQ-1421). Each runs the same runtime as ``sqlalchemy`` — zero federation connectors,
# every source LANDs into the store — and differs only in the DSN its dialect takes, so a picker
# names the database rather than the library. File-embedded stores (SQLite, Access, …) are absent
# on purpose: the store must be reachable over the network from wherever Provisa runs, which a
# local file on someone else's disk is not.
#
# (key, label, DSN placeholder)
_RDB_KINDS: list[tuple[str, str, str]] = [
    ("mysql", "MySQL", "mysql+pymysql://user:pass@host:3306/db"),
    ("mariadb", "MariaDB", "mariadb+pymysql://user:pass@host:3306/db"),
    ("oracle", "Oracle Database", "oracle+oracledb://user:pass@host:1521/?service_name=svc"),
    (
        "mssql",
        "Microsoft SQL Server",
        "mssql+pyodbc://user:pass@host:1433/db?driver=ODBC+Driver+18+for+SQL+Server",
    ),
    ("db2", "IBM Db2", "db2+ibm_db://user:pass@host:50000/db"),
    (
        "redshift",
        "Amazon Redshift",
        "redshift+psycopg2://user:pass@cluster.region.redshift.amazonaws.com:5439/db",
    ),
    ("greenplum", "Greenplum", "postgresql+psycopg2://user:pass@host:5432/db"),
    ("cockroachdb", "CockroachDB", "cockroachdb://user:pass@host:26257/db"),
    ("yugabytedb", "YugabyteDB", "postgresql+psycopg2://user:pass@host:5433/db"),
    ("opengauss", "openGauss", "opengauss://user:pass@host:5432/db"),
    ("tidb", "TiDB", "mysql+pymysql://user:pass@host:4000/db"),
    ("singlestore", "SingleStore", "singlestoredb://user:pass@host:3306/db"),
    ("vertica", "Vertica", "vertica+vertica_python://user:pass@host:5433/db"),
    ("exasol", "Exasol", "exa+websocket://user:pass@host:8563/schema"),
    ("saphana", "SAP HANA", "hana+hdbcli://user:pass@host:39015/db"),
    ("monetdb", "MonetDB", "monetdb://user:pass@host:50000/db"),
    ("firebird", "Firebird", "firebird+firebird://user:pass@host:3050/path/to/db.fdb"),
]

# The pyproject extra that ships each kind's SQLAlchemy dialect and DBAPI driver, and the modules
# it installs. A kind absent here is served by the base install. Selecting a kind whose extra is not
# installed is refused naming the extra (MissingEngineExtra), never left to fail at connect.
#
# kind -> (extra, modules the extra installs)
RDB_EXTRAS: dict[str, tuple[str, tuple[str, ...]]] = {
    "cockroachdb": ("cockroachdb", ("sqlalchemy_cockroachdb",)),
    "db2": ("db2", ("ibm_db_sa", "ibm_db")),
    "exasol": ("exasol", ("sqlalchemy_exasol", "pyexasol")),
    "firebird": ("firebird", ("sqlalchemy_firebird", "firebird.driver")),
    "monetdb": ("monetdb", ("sqlalchemy_monetdb", "pymonetdb")),
    "opengauss": ("opengauss", ("opengauss_sqlalchemy",)),
    "saphana": ("saphana", ("sqlalchemy_hana", "hdbcli")),
    "vertica": ("vertica", ("sqla_vertica_python", "vertica_python")),
}


class MissingEngineExtra(ImportError):
    """The engine kind's dialect ships in a pyproject extra that is not installed. An ImportError,
    so ``engine_registry`` lists the kind ``unavailable`` naming the extra, as it does an engine
    whose driver library is absent."""

    def __init__(self, kind: str, extra: str, module: str) -> None:
        super().__init__(
            f"the {kind!r} federation engine needs the {extra!r} extra "
            f"(module {module!r} is not installed): pip install 'provisa[{extra}]'",
            name=module,
        )
        self.kind = kind
        self.extra = extra
        self.module = module


def require_engine_extra(kind: str) -> None:
    """Refuse ``kind`` naming its extra when a module the extra installs is absent."""
    import importlib.util

    if kind not in RDB_EXTRAS:
        return
    extra, modules = RDB_EXTRAS[kind]
    for module in modules:
        try:
            found = importlib.util.find_spec(module) is not None
        except ModuleNotFoundError:  # the parent package of a dotted module is absent
            found = False
        if not found:
            raise MissingEngineExtra(kind, extra, module)


for _rdb_key, _rdb_label, _rdb_dsn in _RDB_KINDS:
    # Bind the key as the engine's name so a running engine reports the database it is on, not the
    # shared implementation. Default-arg binding, not a closure over the loop variable.
    _ENGINE_BUILDERS[_rdb_key] = (
        lambda _k=_rdb_key: build_sqlalchemy_engine(name=_k)  # noqa: B008 — bound per iteration
    )


# Selectable-engine registry (REQ-916): metadata + config schema the admin UI renders to pick and
# configure the federation engine. ``config_fields[].config_key`` names the ProvisaConfig field the
# value persists to; the selected engine's own implementation reads it. Applied on service restart.
# Execution-engine tuning for the embedded (Provisa-managed) Trino cluster. These persist as
# top-level config keys and are read by write_trino_config to regenerate the cluster's jvm.config /
# config.properties on restart. A bring-your-own coordinator is unmanaged, so it does NOT expose them.
_TRINO_EXEC_FIELDS: list[dict] = [
    {
        "config_key": "jvm_heap_gb",
        "label": "JVM Heap (GB)",
        "type": "number",
        "required": False,
        "placeholder": "8",
    },
    {
        "config_key": "query_max_memory",
        "label": "Query Max Memory",
        "type": "string",
        "required": False,
        "placeholder": "4GB",
    },
    {
        "config_key": "query_max_memory_per_node",
        "label": "Query Max Memory / Node",
        "type": "string",
        "required": False,
        "placeholder": "2GB",
    },
    {
        "config_key": "query_max_total_memory",
        "label": "Query Max Total Memory",
        "type": "string",
        "required": False,
        "placeholder": "8GB",
    },
    {
        "config_key": "fault_tolerant_execution",
        "label": "Fault-tolerant execution",
        "type": "boolean",
        "required": False,
    },
    {
        "config_key": "fault_tolerant_task_memory",
        "label": "Fault-tolerant Task Memory",
        "type": "string",
        "required": False,
        "placeholder": "1GB",
    },
    {
        "config_key": "exchange_spool_dir",
        "label": "Exchange Spool Directory",
        "type": "string",
        "required": False,
        "placeholder": "/data/provisa/exchange",
    },
    # S3-backed spool for multi-host clusters (a local dir is not shared across hosts). A blank
    # endpoint keeps the local-filesystem spool at exchange_spool_dir.
    {
        "config_key": "exchange_spool_s3_endpoint",
        "label": "Exchange Spool S3 Endpoint",
        "type": "string",
        "required": False,
        "placeholder": "blank = local filesystem spool",
    },
    {
        "config_key": "exchange_spool_bucket",
        "label": "Exchange Spool S3 Bucket",
        "type": "string",
        "required": False,
        "placeholder": "provisa-exchange",
    },
    {
        "config_key": "exchange_spool_s3_region",
        "label": "Exchange Spool S3 Region",
        "type": "string",
        "required": False,
        "placeholder": "us-east-1",
    },
    {
        "config_key": "exchange_spool_s3_access_key",
        "label": "Exchange Spool S3 Access Key",
        "type": "string",
        "required": False,
    },
    {
        "config_key": "exchange_spool_s3_secret_key",
        "label": "Exchange Spool S3 Secret Key",
        "type": "string",
        "required": False,
        "secret": True,  # REQ-1575: a credential — write-only, never returned by the settings GET
    },
]

ENGINE_REGISTRY: list[dict] = [
    {
        "key": "trino",
        "label": "Provisa Federation Engine",
        "description": "Embedded distributed MPP engine, managed by Provisa (bundled Trino cluster). Reaches many external source types. Each instance runs as a coordinator or a worker; memory sizing and fault-tolerant execution below regenerate the cluster config and take effect on restart.",
        "config_fields": [
            {
                "config_key": "node_role",
                "label": "Node role",
                "type": "select",
                "required": False,
                "options": [
                    {"value": "coordinator", "label": "Coordinator (schedules + serves queries)"},
                    {"value": "worker", "label": "Worker (executes tasks only)"},
                ],
            },
            *_TRINO_EXEC_FIELDS,
        ],
    },
    {
        "key": "trino-byo",
        "label": "Trino",
        "description": "Connect to an external Trino coordinator you operate. Provisa does not manage its process, JVM, or memory — only the connection.",
        "config_fields": [
            {
                "config_key": "federation_engine_host",
                "label": "Coordinator host",
                "type": "string",
                "required": False,
                "placeholder": "localhost",
            },
            {
                "config_key": "federation_engine_port",
                "label": "Coordinator port",
                "type": "number",
                "required": False,
                "placeholder": "8080",
            },
        ],
    },
    {
        "key": "duckdb",
        "label": "DuckDB",
        "description": "In-process partial federator. Reaches postgres/sqlite/files and cloud sources via DuckDB extensions. No external service.",
        "config_fields": [],
    },
    {
        "key": "motherduck",
        "label": "MotherDuck",
        "description": "The in-process DuckDB engine with its replicas and views kept in a MotherDuck database that every node reads. Every replica of every source is stored in your MotherDuck account, and the engine is signed in to that one account. A source only this node can reach is still read here, and MotherDuck moves its rows to MotherDuck for the parts MotherDuck runs. MotherDuck bills the compute and storage used.",
        "config_fields": [
            {
                "config_key": "federation_engine_url",
                "label": "MotherDuck database URL",
                "type": "string",
                "required": True,
                "placeholder": "motherduck:///my_db?motherduck_token=<token>",
            },
        ],
    },
    {
        "key": "pg",
        "label": "PostgreSQL",
        # The hosted services that ARE this engine, shown beside its name in the engine picker so
        # someone on one of them finds it. Each exposes only its own allowed extensions, which
        # discover() probes; a cloud-hosted engine reaches only sources it can address.
        "managed": "RDS, Aurora, Cloud SQL, AlloyDB, Azure, Supabase, Neon",
        "description": "PostgreSQL (embedded or bring-your-own) with FDW / pg_duckdb federation. Leave the URL empty to use the embedded instance.",
        "config_fields": [
            {
                "config_key": "federation_engine_url",
                "label": "PostgreSQL URL",
                "type": "string",
                "required": False,
                "placeholder": "postgresql://user:pass@host:5432/db",
            },
        ],
    },
    {
        "key": "clickhouse",
        "label": "ClickHouse (embedded)",
        "description": "In-process chdb — the ClickHouse engine linked into Provisa. No external service. An optional data directory persists the store; blank keeps it in-memory.",
        "config_fields": [
            {
                "config_key": "federation_engine_url",
                "label": "Data directory (chdb)",
                "type": "string",
                "required": False,
                "placeholder": "chdb:///var/lib/provisa/chdb — blank = in-memory",
            },
        ],
    },
    {
        "key": "clickhouse-server",
        "label": "ClickHouse (Server / Cloud)",
        "description": "OLAP federator against an external ClickHouse server or ClickHouse Cloud, via native integration engines.",
        "config_fields": [
            {
                "config_key": "federation_engine_url",
                "label": "ClickHouse URL",
                "type": "string",
                "required": True,
                "placeholder": "clickhouse://user:pass@host:9000/db",
            },
        ],
    },
    {
        "key": "snowflake",
        "label": "Snowflake",
        "description": "Snowflake as a first-class self-only MPP warehouse with Arrow-native transport. Every source lands into Snowflake; queries run in the Snowflake dialect.",
        "config_fields": [
            {
                "config_key": "federation_engine_url",
                "label": "Snowflake URL",
                "type": "string",
                "required": True,
                "placeholder": "snowflake://user:pass@account/db/schema?warehouse=WH",
            },
        ],
    },
    {
        "key": "databricks",
        "label": "Databricks",
        "description": "Databricks SQL warehouse as a first-class self-only MPP engine with Arrow-native (Cloud Fetch) transport. Every source lands into Databricks; queries run in the Databricks dialect.",
        "config_fields": [
            {
                "config_key": "federation_engine_url",
                "label": "Databricks URL",
                "type": "string",
                "required": True,
                "placeholder": "databricks://token:TOKEN@host?http_path=/sql/1.0/warehouses/xxxx",
            },
        ],
    },
    {
        "key": "bigquery",
        "label": "BigQuery",
        "description": "Google BigQuery as a first-class partial-federator engine with Arrow-native transport (Storage Read API). Object/lake sources on GCS attach as zero-copy external tables; every other source lands into a per-source dataset; queries run in the BigQuery dialect. Auth via a service-account key (GOOGLE_APPLICATION_CREDENTIALS).",
        "config_fields": [
            {
                "config_key": "federation_engine_url",
                "label": "BigQuery URL",
                "type": "string",
                "required": False,
                "placeholder": "bigquery://<project>?location=US (blank = $GOOGLE_CLOUD_PROJECT)",
            },
        ],
    },
    {
        "key": "fabric",
        "label": "Microsoft Fabric",
        "description": "Microsoft Fabric Warehouse as a first-class partial-federator engine (T-SQL over TDS/ODBC, Azure AD auth). Object/lake sources on OneLake attach as zero-copy OPENROWSET views; every other source lands into a per-source schema. Set FABRIC_SQL_SERVER / FABRIC_DATABASE.",
        "config_fields": [
            {
                "config_key": "federation_engine_url",
                "label": "Fabric SQL connection string",
                "type": "string",
                "required": False,
                "placeholder": "fabric://<workspace>.datawarehouse.fabric.microsoft.com/<warehouse> (blank = FABRIC_SQL_SERVER)",
            },
        ],
    },
    {
        "key": "synapse",
        "label": "Azure Synapse",
        "description": "Azure Synapse serverless SQL as a first-class partial-federator engine (T-SQL over TDS/ODBC, Azure AD auth). Object/lake sources on ADLS attach as zero-copy OPENROWSET / external-table views; every other source lands. Set SYNAPSE_SQL_SERVER / SYNAPSE_DATABASE.",
        "config_fields": [
            {
                "config_key": "federation_engine_url",
                "label": "Synapse SQL endpoint",
                "type": "string",
                "required": False,
                "placeholder": "synapse://<workspace>-ondemand.sql.azuresynapse.net/<database> (blank = SYNAPSE_SQL_SERVER)",
            },
        ],
    },
    *[
        {
            "key": key,
            "label": label,
            "description": (
                f"{label} as a self-only warehouse. Every source lands into the target store and is "
                f"federated with plain SQL in the {label} dialect; the server is yours to operate."
            ),
            "config_fields": [
                {
                    "config_key": "federation_engine_url",
                    "label": f"{label} URL",
                    "type": "string",
                    "required": True,
                    "placeholder": dsn,
                },
            ],
        }
        for key, label, dsn in _RDB_KINDS
    ],
    {
        "key": "sqlalchemy",
        "label": "Other relational database (by connection URL)",
        "description": "A relational database not named above, reached by its connection URL with a dialect installed, as a self-only warehouse. Every source lands into the target store.",
        "config_fields": [
            {
                "config_key": "federation_engine_url",
                "label": "Database URL",
                "type": "string",
                "required": True,
                "placeholder": "dialect+driver://user:pass@host:port/db",
            },
        ],
    },
]


def _provisa_direct_types() -> frozenset[str]:
    """Source types Provisa reads directly — native drivers (DIRECT) + source adapters (FETCH) —
    and lands into the engine's store. Reachable on ANY engine because Provisa, not the engine,
    obtains the rows, then materializes a refreshed replica the engine reads (REQ-947)."""
    from provisa.source_adapters.registry import registered_types

    return frozenset(declared("driver")) | frozenset(registered_types())


def _landed_types() -> frozenset[str]:
    """The types Provisa lands when no engine connector reaches them: the ``materialize_only`` and
    ``pgwire_replica`` types (their descriptors, REQ-2251)."""
    return types_with("materialize_only") | types_with("pgwire_replica")


def _built_engine(engine_key: str) -> Any:
    """The engine of ``engine_key`` as built from the in-memory connector registry, or None for an
    unknown key or a URL-driven engine (sqlalchemy) that cannot build without config: it
    contributes no attach connectors, so it reads nothing live until configured."""
    builder = _ENGINE_BUILDERS.get(engine_key)
    if builder is None:
        return None
    try:
        return builder()
    except ValueError:
        return None


def _code_host_reach(engine: Any) -> tuple[frozenset[str], frozenset[str], frozenset[str]]:
    """The code source types the engine attaches over pgwire (REQ-2100, REQ-2267), from its
    CodeHost connectors, read as the attach reads them: ``(live, dev_only, gated)``.

    ``live``: built and dev-mode sources alike (``attaches_built`` and the identity the host
    accepts given now, ``identity_given``); built-in types (openapi, graphql_remote, odata) are
    always live on any engine with a CodeHost connector for them because they are always dev-mode
    and never need the identity directory. ``dev_only``: dev-mode sources alone; a built source of
    the type is landed (ClickHouse, ``attaches_built`` False) or refused by name
    (``refuse_built``: a Postgres engine sharing no identity directory). ``gated``: the part of
    ``dev_only`` that is refused for want of the identity, a subset of it. An attached code table
    is read live unless it is landed by its own settings (codesource.attach.answered_live)."""
    from provisa.codesource.languages import BUILTIN_TYPES, LIVE_BY_CHOICE_TYPES
    from provisa.federation.codehost_connectors import CodeHost

    # REQ-2491 (4): a type read live only by a source that asks (Neo4j, SPARQL) is a refreshed copy by
    # default: the type is reached by its copy, its code host an opt-in reach of one source.
    hosts = {
        t: c
        for t, c in engine.scan_connectors.items()
        if isinstance(c, CodeHost) and t not in LIVE_BY_CHOICE_TYPES
    }
    # REQ-2267: a built-in source (openapi, graphql_remote, odata) is always dev-mode and never
    # needs an identity directory; it is live whenever the engine's CodeHost connector can attach
    # built sources (``attaches_built``), even without ``identity_given`` (e.g. a Postgres engine
    # whose shared directory is not yet configured). An engine that cannot attach built sources
    # (ClickHouse) puts built-in types in dev_only, not live.
    live = frozenset(
        t
        for t, c in hosts.items()
        if c.attaches_built and (t in BUILTIN_TYPES or c.identity_given())
    )
    gated = frozenset(
        t
        for t, c in hosts.items()
        if t not in BUILTIN_TYPES and c.attaches_built and not c.identity_given()
    )
    return live, frozenset(hosts) - live, gated


def live_source_types(engine_key: str) -> list[str]:
    """Source types the given engine reads LIVE: queried in place, no replica, always fresh
    (REQ-947). Its type's reach read in place (ATTACH_* or SCAN, REQ-951), or a code source type
    whose every source the engine attaches, built or in dev mode (REQ-2100, REQ-2267). The
    dropdown tags these ``LIVE``; everything else reachable is a Provisa-landed ``REPLICA``, but
    for the types :func:`dev_live_source_types` names."""
    engine = _built_engine(engine_key)
    if engine is None:
        return []
    in_place = {t for t, c in engine.connectors.items() if c.reads_in_place}
    live, _, _ = _code_host_reach(engine)
    return sorted(in_place | live)


def dev_live_source_types(engine_key: str) -> list[str]:
    """REQ-2267: code source types the given engine reads LIVE in dev mode alone, through each
    source's pgwire sidecar; a built source of the type is landed (the engine cannot present the
    TLS identity its host accepts, ``CodeHost.attaches_built``) or refused by name (no identity
    directory shared, see :func:`identity_gated_source_types`)."""
    engine = _built_engine(engine_key)
    if engine is None:
        return []
    _, dev_only, _ = _code_host_reach(engine)
    return sorted(dev_only)


def identity_gated_source_types(engine_key: str) -> list[str]:
    """The part of :func:`dev_live_source_types` whose built sources are refused by name for want
    of the identity directory shared with the engine's server (a Postgres engine with
    ``PROVISA_PG_ENGINE_FILES`` and ``PROVISA_PG_ENGINE_FILES_AT`` unset)."""
    engine = _built_engine(engine_key)
    if engine is None:
        return []
    _, _, gated = _code_host_reach(engine)
    return sorted(gated)


#: REQ-2492: a type's reach as the picker, the source page and the docs label it.
REACH_LIVE = "live"  # read in place, always current (a replica on it is a load choice)
REACH_LIVE_DEV = "live_dev"  # a code type read in place in dev mode alone (REQ-2267)
REACH_LIVE_DEV_IDENTITY = "live_dev_identity"  # as above, a built source refused for the identity
REACH_PUSH = "push"  # written by its own process on its cadence
REACH_PULL = "pull"  # a copy Provisa refreshes as its freshness signals say


def pushed_source_types() -> frozenset[str]:
    """REQ-2492: the types written by their own process, never by a Provisa pull: the push
    listener and receiver types (``PUSH_SOURCE_TYPES``), the types that write their own rows
    (``NO_REPLICA_TYPES``) and the types whose loader appends from its own offset
    (``LANDED_PUSH_SOURCE_TYPES``)."""
    from provisa.core.change_signal import LANDED_PUSH_SOURCE_TYPES, PUSH_SOURCE_TYPES
    from provisa.federation.replica_routing import NO_REPLICA_TYPES

    return PUSH_SOURCE_TYPES | NO_REPLICA_TYPES | LANDED_PUSH_SOURCE_TYPES


def push_cadence(source_type: str) -> str | None:
    """REQ-2492: the setting that is a pushed type's cadence, shown where other types show their
    freshness: ``"cache_ttl"`` for a type whose loader is its landing build, run on its Cache TTL
    (``LANDED_PUSH_SOURCE_TYPES``); None for every other type (a listener's or receiver's rows
    arrive as they are sent, a profiler's or checker's on the schedule its own form holds)."""
    from provisa.core.change_signal import LANDED_PUSH_SOURCE_TYPES

    return "cache_ttl" if source_type in LANDED_PUSH_SOURCE_TYPES else None


def source_type_reach(engine_key: str) -> dict[str, str]:
    """REQ-2492: every source type the engine reaches, by its reach label. PUSH for a type its own
    process writes (:func:`pushed_source_types`), on every engine, an engine's in-place read of it
    included (Trino's Kafka connector); LIVE for one the engine reads in place
    (:func:`live_source_types`) and for a live-only type (REQ-2000), read live and never copied;
    LIVE in dev mode for a code type :func:`dev_live_source_types` names; PULL for the rest, a copy
    Provisa refreshes."""
    from provisa.core.source_registry import is_live_only

    pushed = pushed_source_types()
    live = set(live_source_types(engine_key))
    dev = set(dev_live_source_types(engine_key))
    gated = set(identity_gated_source_types(engine_key))
    out: dict[str, str] = {}
    for t in set(reachable_source_types(engine_key)) | live | dev:
        if t in pushed:
            out[t] = REACH_PUSH
        elif t in live or is_live_only(t):
            out[t] = REACH_LIVE
        elif t in gated:
            out[t] = REACH_LIVE_DEV_IDENTITY
        elif t in dev:
            out[t] = REACH_LIVE_DEV
        else:
            out[t] = REACH_PULL
    return dict(sorted(out.items()))


def reachable_source_types(engine_key: str) -> list[str]:
    """Every source type CONFIGURABLE on the given engine (REQ-947) — a PURE PROJECTION of the engine's
    COMPLETED connector registry (``complete_reach``): live-attach/scan connectors plus the land-reach
    connectors for every Provisa-direct driver / adapter / materialize-only / pgwire-replica type. This
    drives the source-creation dropdown; types outside the current engine's set are shown disabled with
    the engine(s) that do reach them. No parallel-map union — the registry IS the reach."""
    builder = _ENGINE_BUILDERS.get(engine_key)
    if builder is None:
        return []
    try:
        engine = builder().complete_reach()
    except ValueError:
        # A URL-driven engine (sqlalchemy) cannot build without config, so it contributes no live
        # connectors; its direct/materialize land reach is engine-independent and still applies.
        return sorted(_provisa_direct_land_types())
    return sorted(engine.connectors)


def _provisa_direct_land_types() -> frozenset[str]:
    """The engine-INDEPENDENT land reach — Provisa-direct drivers + adapters + materialize-only +
    pgwire-replica — used when an engine cannot build (unconfigured URL engine) so its dropdown still
    lists what Provisa lands regardless of the engine (REQ-947)."""
    return _provisa_direct_types() | _landed_types()


def engine_registry() -> list[dict]:
    """The selectable-engine registry (metadata + config schema + reach faces) for the admin UI.
    Per entry, ``reachable_source_types`` gates the source-creation dropdown to the selected engine
    and ``live_source_types`` distinguishes LIVE (attach) from REPLICA (landed) reach, educating on
    the impact of the engine choice (REQ-947).

    An engine whose driver library this install lacks (Fabric/Synapse without the ODBC driver
    manager) reaches nothing here: it is listed with ``unavailable`` naming what failed to load, and
    every other engine still answers. ``unavailable`` is ``None`` for an engine that builds."""
    return [{**e, **_engine_reach(e["key"])} for e in ENGINE_REGISTRY]


def _engine_reach(key: str) -> dict:
    try:
        return {
            "reachable_source_types": reachable_source_types(key),
            "live_source_types": live_source_types(key),
            "dev_live_source_types": dev_live_source_types(key),
            "identity_gated_source_types": identity_gated_source_types(key),
            "source_type_reach": source_type_reach(key),
            "unavailable": None,
        }
    except ImportError as exc:
        return {
            "reachable_source_types": [],
            "live_source_types": [],
            "dev_live_source_types": [],
            "identity_gated_source_types": [],
            "source_type_reach": {},
            "unavailable": str(exc),
        }


def engine_addressing(key: str) -> str:
    """REQ-1418: how an engine kind is ADDRESSED — ``"url"``, ``"endpoint"`` or ``"none"``.

    Derived from that kind's ``ENGINE_REGISTRY`` config fields, which are already the single
    statement of what a kind needs to be reached: ``federation_engine_url`` means a DSN
    (databricks://, snowflake://, clickhouse://, any SQLAlchemy URL), ``federation_engine_host``
    means a coordinator host/port pair, and neither means the kind is in-process (duckdb) or
    deployment-managed (trino). Callers asking an org for connection details read this rather than
    inspecting the value the org typed — a value never says which kind it belongs to.
    """
    entry = next((e for e in ENGINE_REGISTRY if e["key"] == key), None)
    if entry is None:
        raise ValueError(f"unknown engine kind {key!r}; valid: {sorted(_ENGINE_BUILDERS)}")
    keys = {f["config_key"] for f in entry["config_fields"]}
    if "federation_engine_url" in keys:
        return "url"
    if "federation_engine_host" in keys:
        return "endpoint"
    return "none"


def _engine_config() -> dict:
    """The persisted platform config, for engine selection/URL fallback. Empty if unreadable
    (e.g. very early boot before a config file exists). REQ-1678: read through the provider the
    API registers, so the engine layer never imports it."""
    from provisa.core.request_context import platform_config

    return platform_config() or {}


def active_org_engine_url() -> str | None:
    """REQ-1418: the DSN of the engine the ACTIVE org operates itself, or ``None``.

    Reads back off the org runtime through the provider ``api.app`` registers (REQ-1678), the same
    routing ``terminal_conn_kwargs`` uses for ``active_engine_endpoint``, so an org's own warehouse
    is resolved by the org routing that is already bound rather than by threading a DSN through
    every backend. A process with no app (desktop profile, tooling) registers none and has no
    active org."""
    from provisa.core.request_context import active_org_engine_url as _provided

    return _provided()


def configured_engine_url() -> str | None:
    """The engine DSN for sqlalchemy/clickhouse/pg/warehouse engines: the ACTIVE ORG's own DSN
    (REQ-1418) first, then ``$PROVISA_ENGINE_URL``, then the persisted ``federation_engine_url``
    config field.

    The org's comes first because it is the more specific statement: an org on the external lane
    with a DSN of its own has said which warehouse ITS queries run on, and the deployment-wide URL
    is what every other org uses."""
    import os

    from provisa.security.redaction import note_credential_parts, note_platform_address

    # REQ-2087: a runtime reads the login out of the address itself, and its driver's error may
    # name it. The org's is the org's; the deployment's is the server's own.
    own = active_org_engine_url()
    if own:
        note_credential_parts("engine_url", own)
        return own
    url = os.environ.get("PROVISA_ENGINE_URL") or _engine_config().get("federation_engine_url")
    if url:
        note_platform_address("engine_login", url)
    return url


# Per-source-catalog federators (REQ-840's BROAD/PARTIAL-with-live-ATTACH engines): each source
# gets its OWN engine-side catalog (Trino's `create_catalog`, DuckDB/ClickHouse/pg's per-source
# ATTACH), so the compiler must emit a per-source name (`source_to_catalog`), never one shared
# catalog. Every OTHER engine — every self-only warehouse (snowflake/databricks/bigquery/fabric/
# synapse/sqlalchemy) and every generic `_RDB_KINDS` product (mssql, mariadb, oracle, ...) — lands
# ALL sources into the ONE store its own URL/config names, so the compiler must emit that ONE name
# for every source instead. This is deliberately an EXCLUSION list of the (small, stable) federator
# set rather than an allowlist of single-store engines: allowlisting drifts every time a new
# single-store engine is added (verified live, REQ-1730: `fixed_catalog_for_engine`'s old allowlist
# named only bigquery/fabric/synapse, so a newly-exercised generic "mssql" engine fell through to
# the per-source name and queried a catalog that was never created — `Invalid object name
# 'e2e_swap_es_<id>.default.support_tickets'`, SQL Server parsing the per-source identity string as
# a literal 3-part object reference). The federator set changes far less often than the set of
# selectable single-store products, so excluding it is the stable side to maintain.
#
# Keyed on the RUNTIME identity (`FederationEngine.name`), not `_ENGINE_BUILDERS`' selection keys —
# they differ for two of these (`"trino-byo"`/`"clickhouse-server"` both share their base engine's
# own runtime and `.name`; `build_pg_engine()` names itself `"postgres"`, never `"pg"` — see this
# module's own comment a few lines above `_ENGINE_BUILDERS`). A selection key here would silently
# never match `fixed_catalog_for`'s `engine.name in ...` check: verified live (REQ-1730,
# 2026-09-21) — `"pg"` sat in this set for as long as `fixed_catalog_for` has existed, so pg was
# never actually treated as per-source-catalog by that function; it fell through to the generic
# `make_url(url).database` branch instead, dormant only because pg's own `catalog_qualified=False`
# + `catalog_folded_into_schema` compiler-side fold overrides whatever catalog that branch produced.
_PER_SOURCE_CATALOG_ENGINES = frozenset({"duckdb", "motherduck", "trino", "postgres", "clickhouse"})


def fixed_catalog_for(engine: FederationEngine) -> str | None:
    """The ONE physical catalog every source lands under on a single-store engine (REQ-1730) — the
    single naming authority for this decision. ``catalog_name_for_source``
    (provisa/api/app_loaders.py) is the only caller; nothing else should re-derive this.

    BigQuery/Fabric/Synapse don't carry their one database in a normal DSN (BigQuery has no
    materialize URL at all — ADC + `$GOOGLE_CLOUD_PROJECT`; Fabric/Synapse read their own
    deployment-specific env directly), so those three stay named lookups. Every other non-federator
    engine's one database is a plain SQLAlchemy-DSN segment (`configured_engine_url()`), read
    generically rather than adding another per-product branch here."""
    if engine.name in _PER_SOURCE_CATALOG_ENGINES:
        return None
    if engine.name == "bigquery":
        import os

        return os.environ.get("GOOGLE_CLOUD_PROJECT")
    if engine.name == "fabric":
        import os

        return os.environ.get("FABRIC_DATABASE")
    if engine.name == "synapse":
        import os

        return os.environ.get("SYNAPSE_DATABASE")
    url = configured_engine_url()
    if not url:
        return None
    if engine.name == "snowflake":
        # Snowflake's own engine URL convention is TWO path segments
        # (snowflake://user:pass@account/<database>/<schema>, see SnowflakeFederationRuntime's own
        # module doc) — make_url(url).database (the generic branch below) assumes the single-segment
        # SQLAlchemy DSN convention and returns the WHOLE unsplit remainder, e.g. "_landing/PUBLIC"
        # for a real URL with database=_landing, schema=PUBLIC. That malformed string then became
        # the compiler's physical catalog, sent to Snowflake as one quoted identifier — verified
        # live (REQ-1730 engine-swap harness, 2026-09-20): "Database '\"_landing/PUBLIC\"' does not
        # exist or not authorized" on the very first live mongodb -> snowflake run. Split the same
        # way the runtime's own constructor does, so both agree on the database segment alone.
        from urllib.parse import urlparse

        path_parts = [p for p in (urlparse(url).path or "").split("/") if p]
        return path_parts[0] if path_parts else None
    from sqlalchemy.engine import make_url

    return make_url(url).database


def configured_materialize_url() -> str | None:
    """The PostgreSQL DSN where non-attachable sources land for native engines:
    ``$PROVISA_MATERIALIZE_URL`` then the persisted ``materialize_store_url`` config field."""
    import os

    return os.environ.get("PROVISA_MATERIALIZE_URL") or _engine_config().get(
        "materialize_store_url"
    )


def configured_engine_endpoint() -> tuple[str, int]:
    """The engine coordinator host/port (Trino): ``$TRINO_HOST``/``$TRINO_PORT`` env then the
    persisted ``federation_engine_host``/``federation_engine_port`` config fields.

    On a deployment that provisions its own engines the shard's address comes from the cluster
    instead, because there is nothing static to name: the coordinator is a pod that is created on
    wake and destroyed on idle, and the control-plane VM sits outside the cluster so it cannot
    resolve the Service's DNS name (REQ-1448, REQ-1451). The provisioner records the ready pod's IP
    on every wake, and that record is the address."""
    import os

    from provisa.federation import k8s_provisioner as k8s

    if k8s.provisioning_available():
        from provisa.federation.engine_wake import boot_shard

        return k8s.shard_endpoint(boot_shard())

    cfg = _engine_config()
    host = os.environ.get("TRINO_HOST") or cfg.get("federation_engine_host") or "localhost"
    port = int(os.environ.get("TRINO_PORT") or cfg.get("federation_engine_port") or 8080)
    return host, port


def isolated_engine_available() -> bool:  # REQ-1043/REQ-1412
    """Whether this deployment can resolve a dedicated coordinator for an org at all.

    :func:`isolated_engine_endpoint` raises without ``PROVISA_ISOLATED_ENGINE_HOST_TEMPLATE`` rather
    than routing to the shared engine, so both callers that OFFER the isolated lane — org creation
    and the commercial engine-lane surface — test it here first and refuse 503 instead of creating
    an org whose every query dies at bind time.

    A deployment that provisions its engines in a cluster resolves a dedicated coordinator the same
    way it resolves a shared one — by waking the org's own shard and dialling the pod the cluster
    reports ready — and needs no template at all. Refusing the lane there as "unavailable" while the
    cluster is standing right there is the defect REQ-1510 closes.
    """
    import os

    from provisa.federation import k8s_provisioner as k8s

    if k8s.provisioning_available():
        return True
    return bool(os.environ.get("PROVISA_ISOLATED_ENGINE_HOST_TEMPLATE"))


def isolated_engine_endpoint(org_id: str) -> tuple[str, int]:  # REQ-1043/REQ-1067/REQ-1244
    """The dedicated coordinator endpoint for an isolated-engine org.

    Resolved from ``$PROVISA_ISOLATED_ENGINE_HOST_TEMPLATE`` (an ``{org_id}``-templated hostname,
    e.g. ``trino-{org_id}.internal``) and ``$PROVISA_ISOLATED_ENGINE_PORT``. An org that requested
    an isolated engine on a deployment with no template configured is a hard error — routing it to
    the shared coordinator would silently void the isolation the org was promised.

    On a cluster deployment the address comes from the cluster instead, for the reason
    :func:`configured_engine_endpoint` gives for the shared lane: the coordinator is a pod created on
    wake and destroyed on idle, and the control plane sits outside the cluster, so there is no
    stable name to template. The org's own shard (``k8s.isolated_shard``) is the one to ask about,
    and the wake that precedes every dial is what recorded its address (REQ-1510).
    """
    from provisa.federation import k8s_provisioner as k8s

    if k8s.provisioning_available():
        # REQ-1459: after a failover the org's Pro HA standby shard answers it.
        return k8s.shard_endpoint(k8s.serving_isolated_shard(org_id))

    # REQ-1459: an org with the Pro HA add-on whose primary coordinator died is answered by its
    # warm standby; the failover recorded which of the two serves now.
    from provisa.federation.isolated_provisioner import repointed_endpoint

    repointed = repointed_endpoint(org_id)
    if repointed is not None:
        return repointed
    return isolated_primary_endpoint(org_id)


def isolated_primary_endpoint(org_id: str) -> tuple[str, int]:  # REQ-1416/REQ-1459
    """The templated address of an isolated org's PRIMARY coordinator — the container the
    provisioner creates under that name, whichever coordinator currently serves the org."""
    import os

    template = os.environ.get("PROVISA_ISOLATED_ENGINE_HOST_TEMPLATE")
    if not template:
        raise RuntimeError(
            f"org {org_id!r} requires an isolated federation engine, but this deployment has no "
            "PROVISA_ISOLATED_ENGINE_HOST_TEMPLATE configured — cannot resolve a dedicated "
            "coordinator, and routing to the shared engine would break the isolation guarantee"
        )
    host = template.format(org_id=org_id)
    port = int(os.environ.get("PROVISA_ISOLATED_ENGINE_PORT", "8080"))
    return host, port


def engine_kinds() -> frozenset[str]:
    """Every engine kind :func:`build_engine` builds (its keys)."""
    return frozenset(_ENGINE_BUILDERS)


def configured_engine_kind() -> str:  # REQ-840/989
    """The deployment's engine kind: ``$PROVISA_ENGINE``, then the persisted ``federation_engine``
    config field, then ``duckdb`` — the zero-config embedded engine (REQ-989)."""
    import os

    selected = os.environ.get("PROVISA_ENGINE") or _engine_config().get("federation_engine")
    return (selected or "duckdb").lower().replace("_", "-")


def build_engine(name: str | None = None) -> FederationEngine:  # REQ-840/893/904/916
    """Select the federation engine by name — the one place the runtime picks an engine. Precedence:
    explicit arg > ``$PROVISA_ENGINE`` env > persisted ``federation_engine`` config > ``duckdb``. The
    zero-config default is the fully-embedded in-process DuckDB engine (REQ-989); external engines
    (trino / pg / clickhouse / sqlalchemy / …) are selected via any of the above."""
    key = (name or configured_engine_kind()).lower().replace("_", "-")
    if key not in _ENGINE_BUILDERS:
        raise ValueError(f"unknown federation engine {key!r}; valid: {sorted(_ENGINE_BUILDERS)}")
    from provisa.core.engine_kinds import unavailable_engine_kind

    unavailable = unavailable_engine_kind(key)
    if unavailable is not None:
        raise ValueError(unavailable)
    # Complete the reach so the runtime engine's connectors include every configurable type (REQ-947):
    # live-attach plus the Provisa-direct/adapter land connectors. connector_for/federate/reconcile then
    # resolve landable sources from the registry directly rather than synthesizing per call.
    engine = _ENGINE_BUILDERS[key]().complete_reach()
    engine.dialect  # noqa: B018 — refuses an engine with no sqlglot dialect, by name, at build
    # Record WHICH key won the precedence above, so the admin API can report the engine the process is
    # actually running instead of the persisted config field (which the env pin overrides).
    engine.selected_key = key
    return engine
