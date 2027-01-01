# Copyright (c) 2026 Kenneth Stott
# Canary: e4a938df-f58a-4719-bb09-b5be09706be8
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Per-request multi-org data-plane routing (REQ-1266).

The data endpoints resolve their per-org maps (source pools, roles, compiled
schemas/contexts, catalog names, masking rules, …) through the process-global
``AppState``. Historically those maps were fixed at startup for one org, so a
newly created org was not queryable without a restart.

This module carries the per-org slice of that state in an :class:`OrgRuntime`,
holds one runtime per org in an :class:`OrgRegistry` (lazily built, no TTL —
an org's compiled state changes only on explicit reload), and selects the
active runtime for the current request via the ``current_org`` ContextVar.

``AppState`` exposes the routed maps as property shims that resolve the
ContextVar-selected runtime (defaulting to the default-org runtime when the
ContextVar is unset — startup, background boot, single-org tests), so the
hundreds of ``state.X`` call sites need no change.

No-fallback rule: :func:`require_current_org` RAISES when the ContextVar is
unset or the org has no built runtime. The single-org default binding is done
once at the entrypoint (never silently here).
"""

from __future__ import annotations

import asyncio
import logging
import threading
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar, Token

from dataclasses import dataclass, field, replace
from collections.abc import Coroutine, Iterable, Iterator, Mapping
from typing import TYPE_CHECKING, Any, Awaitable, Callable, ClassVar

from provisa.api import json_forms
from provisa.api.errors import SourceBeingRebuilt, SourcesUnconfirmed
from provisa.api.governed_model import SAVED_AT_ONCE, GovernedModel, ModelPart, with_person
from provisa.api.role_surface import LazySurface, RoleSurface, SurfacePart, set_part
from provisa.compiler.compiled_query_cache import CompiledQueryCache
from provisa.entitlements.lists import HeldEntitlements, HeldList, IdpLists
from provisa.entitlements.mask import MaskCache
from provisa.core import (
    identity_caches,
    model_epochs,
    request_deadline,
    source_version,
    source_watch,
)
from provisa.core.connection_loop import CrossLoopLock
from provisa.core.environments import PROD
from provisa.core.models import DERIVED_SOURCE_ID
from provisa.core.source_indexes import SourceIndexes
from provisa.executor.pool import RemoteEntries, SourcePool
from provisa.federation.registered_tables_cache import RegisteredTablesCache
from provisa.federation.replica_address import ReplicaRoutes, off_source
from provisa.gql.pgq.declared import DeclaredGraphs
from provisa.mv.registry import MVRegistry

if TYPE_CHECKING:
    from provisa.api.column_drift import Drifts
    from provisa.federation.model_answers import ModelAnswers
    from sqlalchemy.engine import Engine

    from provisa.core.model_change import ModelPlane
    from provisa.core.models import Source
    from provisa.federation.attach_connection import Attaching
    from provisa.federation.attach_record import AttachRecord
    from provisa.kafka.window import KafkaTableConfig
    from provisa.compiler.names_table import NamesTable
    from provisa.compiler.sql_gen import CompilationContext
    from provisa.core.database import Connection, Database

log = logging.getLogger(__name__)


def runtime_key(org_id: str, env: str | None = None) -> str:
    """The registry key for one org's ONE environment (REQ-1488, REQ-1529).

    An environment is a separate schema holding a separate copy of the model, so it is a separate
    data plane: its own compiled schemas, its own source pools, and — the point of REQ-1529 — its
    own resolved bindings, which may be inherited from its base and may be read-only. One runtime
    per org would hand a branch its base's connections.

    ``prod`` and ``None`` both key on the BARE org id, which is what keeps an org that never created
    an environment byte-identical: the key it was registered under before environments existed is
    still the key it is registered under, and ``org_registry.get(org_id)`` still finds it. The
    separator matches :func:`provisa.core.environments.org_schema`'s reason for its own — REQ-1309
    forbids an underscore in an org id, so the first ``_env_`` splits the key into exactly one org
    and one environment whatever either is called.
    """
    if env is None or env == PROD:
        return org_id
    return f"{org_id}_env_{env}"


#: What a request or a listing fills in from the model, or the push wiring notes of its slots for
#: its next run, which changes no plan; and what is known of the sources' tables, whose changes say
#: which plans they end (``source_indexes._put_from``).
_DECIDES_NO_PLAN = frozenset(
    {
        "attach_failures",
        "grpc_descriptor",
        "index_stamp",
        "json_form_change",
        "logical_slot_sources",
        "mcp_catalog_index",
        "source_indexes",
        "source_rows",
        "unreached_retry_at",
    }
)


@dataclass
class OrgRuntime:
    """The per-org slice of the data plane.

    One instance per org, built lazily by the registry. Everything here is keyed
    within a single org's namespace (source_id / role_id / table_name); the
    genuinely-global handles (admin_db, federation_engine, response cache, servers) stay on
    ``AppState``.
    """

    org_id: str

    # REQ-1487/REQ-1529: WHICH ENVIRONMENT of that org this runtime is. ``prod`` for every runtime
    # built before an org created an environment, and for every request that names none. Carried on
    # the runtime and not only in the ContextVar because the binding resolution of REQ-1529 needs to
    # know which environment asked in order to know whose lineage to walk, and the code that asks
    # holds the runtime rather than the request.
    env: str = PROD

    # REQ-1621: this environment has an expiry, so everything it holds is a copy that is thrown
    # away. Read once when the runtime is built, from ``env_registry.expires_at``. What it changes
    # is the mutation gate: a remote-schema mutation reaches a system the environment does NOT own
    # and cannot copy, so the ADMIN bypass that would otherwise let a sandbox visitor's ``org_admin``
    # write to it is withheld and the operation's own ``visible_to`` is the whole answer. It says
    # nothing about which sources the environment may point at — that is the environment's own
    # business (REQ-1620 covers the file-backed ones by forking them, not by refusing them).
    ephemeral: bool = False

    # REQ-1942: this environment's data mode (inherit | unbound | test_fake | test_synthetic) and
    # what a mutation in it does (refused | reversible | direct). None for prod, which is always
    # real. Read once when the runtime is built; a change of either rebuilds it.
    data_mode: str | None = None
    mutation_handling: str | None = None
    # REQ-2031: the kept sources this runtime was built without connecting: no pool, no engine
    # catalog. A build that has to read one connects it first (model_reload.connect_kept_source),
    # one at a time under the lock.
    kept_unconnected: set[str] = field(default_factory=set)
    kept_connect_lock: CrossLoopLock = field(default_factory=CrossLoopLock)

    # REQ-1043/REQ-1067/REQ-1244: per-org federation engine. ``None`` means this org runs on the
    # SHARED engine (the pooled lane, REQ-1243 lane a — every org starts here); an isolated-engine
    # org (orgs.isolated_engine) carries its OWN EngineRuntime plus its own terminal-connection
    # state, so its queries never touch the shared coordinator. The AppState shims route
    # ``state.federation_engine`` / ``state.engine_conn`` / ``state.engine_conn_kwargs`` here
    # whenever ``federation_engine`` is bound, and to the default-org (shared) runtime otherwise.
    isolated_engine: bool = False
    # REQ-1412: ``(host, port)`` of a coordinator the ORG operates (external engine). Set only in
    # external mode; the terminal binds here instead of resolving the shared or SaaS-dedicated
    # endpoint. ``isolated_engine`` is true alongside it because the org still carries its own
    # EngineRuntime — what differs is who runs the coordinator.
    engine_endpoint: tuple[str, int] | None = None
    # REQ-1418: the engine KIND this org's own coordinator is (an _ENGINE_BUILDERS key), and the
    # DSN it is addressed by when that kind is URL-addressed. ``None`` means the deployment's kind
    # / the deployment's URL — the state of every shared and isolated org. Held here rather than
    # read per query because the AppState shims make it reachable from the engine layer
    # (``state.active_engine_url``) exactly as ``engine_endpoint`` already is.
    engine_kind: str | None = None
    engine_url: str | None = None
    # REQ-1448/REQ-1450: which shared-lane shard answers this org (``orgs.shard``), and the
    # generation of that shard the org's ``CREATE CATALOG`` statements were issued to. A shard that was
    # released and rebuilt comes back with an empty dynamic catalog store, so a stamp
    # older than the shard's current generation means this runtime's catalogs are on a coordinator
    # that no longer exists and the runtime has to be rebuilt before the next query dispatches.
    shard: str = ""
    engine_generation: int = 0
    # REQ-2284: the org's subscription tier (``orgs.tier``, REQ-1066; None: no tier set), which
    # names the Trino resource group its statements run in. Read from the platform registry when
    # the runtime is built and replaced when a platform administrator changes it; ``tier_read``
    # stays False until then, and the tier of a runtime never read is refused, not guessed.
    tier: str | None = None
    tier_read: bool = False
    # REQ-1048: the org's OWN materialization store (bring-your-own storage), decrypted once at
    # build time from ``orgs.storage_url_enc``. Set means every MV output and landed table for this
    # org is written to a store the ORG pays for, so its footprint is neither metered nor capped by
    # the REQ-1046 tier quota. ``None`` means the platform's store, where the quota applies — the
    # state of every org that has not registered one.
    storage_url: str | None = None
    federation_engine: Any = None
    engine_conn: Any = None
    engine_conn_kwargs: dict = field(default_factory=dict)

    # REQ-1919/1922: the org's two control-plane handles. ``model_db`` holds its MODEL (shared by
    # every region the org selects); ``tenant_db`` holds this region's STATE (replica builds,
    # events, the request record). Two handles even where one database holds both, so a
    # statement on the wrong one fails everywhere (provisa/core/store_sides.py).
    model_db: "Database | None" = None
    tenant_db: "Database | None" = None
    # REQ-1922: this region's request record (query_audit_log, sla_breach_log).
    record_db: "Database | None" = None
    # REQ-1922: the org's other regions, by id (region_stores.ForeignRegion): a table one of them
    # names is read from its replica there. Empty with no platform regions.
    foreign_regions: dict[str, Any] = field(default_factory=dict)

    # Physical connection + source metadata (source_id → …).
    source_pools: SourcePool = field(default_factory=SourcePool)
    source_types: dict[str, str] = field(default_factory=dict)
    source_dialects: dict[str, str] = field(default_factory=dict)
    source_dsns: dict[str, str] = field(default_factory=dict)
    # source_id → engine catalog name. For org-scoped sources this is the
    # org-prefixed name (org_{id}__{catalog}); system/fixed-warehouse catalogs
    # are stored un-prefixed (one physical catalog shared across orgs).
    source_catalogs: dict[str, str] = field(default_factory=dict)
    # REQ-1266: the org's own materialized views (MVRegistry) and its tables' response-cache TTLs,
    # keyed by the org's own view names and table ids. Two orgs may each have a view of one name, and each
    # numbers its own tables: held for the whole process, the org built last answered the others.
    mv_registry: MVRegistry = field(default_factory=MVRegistry)
    # Why this runtime's last build registered none of its views, when its view registration
    # failed (app_rebuild._register_user_views_in_state, a tolerated startup step): the boot's
    # check of the config's views names it (mv/readable_inputs.config_table_views).
    view_registration_failure: Exception | None = None
    table_cache: dict[int, int | None] = field(default_factory=dict)
    # REQ-1266: what the org's build records about its sources and tables, keyed by source ids,
    # table names and table ids that repeat from one org to the next.
    kafka_windows: dict[str, str] = field(default_factory=dict)
    kafka_bootstrap: dict[str, str] = field(default_factory=dict)
    # REQ-147: each Kafka source's entry as declared, its references resolved where a client opens.
    kafka_declared: dict[str, dict] = field(default_factory=dict)
    kafka_table_configs: dict[str, KafkaTableConfig] = field(default_factory=dict)
    # (source_id, virtual table name) → the topic's physical table (physical_table_map).
    kafka_table_physical: dict[tuple[str, str], str] = field(default_factory=dict)
    pg_enum_types: dict = field(default_factory=dict)
    pg_source_enums: dict = field(default_factory=dict)
    # REQ-221, REQ-2171: source id -> (its enum registry, its declared enums) as last read; the
    # two maps above are their union.
    pg_enums_by_source: dict[str, tuple[dict, dict]] = field(default_factory=dict)
    # REQ-1914: each remote's registration, at the version of its source it was made from.
    graphql_remote_sources: RemoteEntries = field(default_factory=RemoteEntries)
    openapi_specs: RemoteEntries = field(default_factory=RemoteEntries)
    grpc_remote_sources: RemoteEntries = field(default_factory=RemoteEntries)
    ingest_engines: dict[str, Engine] = field(default_factory=dict)
    ingest_tables: dict[str, dict[str, list[dict]]] = field(default_factory=dict)
    websocket_sources: dict[str, Source] = field(default_factory=dict)
    rss_sources: dict[str, Source] = field(default_factory=dict)
    cdc_sources: dict[str, Source] = field(default_factory=dict)
    pg_notify_tables: set[str] = field(default_factory=set)
    table_watermarks: dict[str, str] = field(default_factory=dict)
    source_cache: dict[str, dict] = field(default_factory=dict)
    source_allowed_domains: dict[str, list[str]] = field(default_factory=dict)
    source_federation_hints: dict[str, dict[str, str]] = field(default_factory=dict)

    # REQ-2219: the entitlement masks computed for this runtime's requests.
    entitlement_masks: MaskCache = field(default_factory=MaskCache)
    # REQ-1877: the org's kept governed plans (pgwire/governed_plan.py) and validate outcomes —
    # see provisa/compiler/compiled_query_cache.py. Scoped per org, same as
    # `contexts`/`rls_contexts`, so one org's plans never leak into another's. A plan answers only
    # lookups made under its own schema_boot_id/schema_version (REQ-2404), and holds the model it
    # was made from: a rebuild lets go of the old model's (:meth:`publish_model`, REQ-2149). No
    # time expiry (amended 2026-10-01): a plan is invalidated by its generation and anchors, and
    # the store is bounded by size, dropping the least recently used.
    compiled_query_cache: CompiledQueryCache = field(
        default_factory=lambda: CompiledQueryCache(expires=False)
    )

    # REQ-1882, REQ-1892, REQ-2403: the registered tables and sources as last read for this org and
    # environment, each kept until the registry's generation moves (federation/registry_view.py).
    registered_tables_cache: RegisteredTablesCache = field(default_factory=RegisteredTablesCache)
    registered_sources_cache: RegisteredTablesCache = field(default_factory=RegisteredTablesCache)
    # REQ-2403: what this model answers for every request, made when it changes; None until then.
    model_answers: "ModelAnswers | None" = None

    # REQ-1877 (routing addendum, 2026-09-29): sibling cache of `RoutingOutcome` — the structural
    # routing decision (`_optimize_and_route`'s route/source/dialect/source-set) for a query shape
    # whose exec SQL referenced no candidate API-backed table (see
    # provisa/compiler/compiled_query_cache.py's "ROUTING-DECISION CACHING" section for the exact
    # safety boundary). Kept as a second instance rather than reusing `compiled_query_cache`
    # because `routing_cache_key` builds an unrelated key shape (no person_id/bypass flag) — see
    # that module's `CompiledQueryCache` docstring.
    routing_cache: CompiledQueryCache = field(default_factory=CompiledQueryCache)

    # REQ-1877: the org's Cypher label maps for the CURRENT schema generation, one per role and
    # domain-access scope (provisa/api/rest/cypher_plan.py). Not the bounded plan store: a map is
    # a pure function of the registry and as large as it, so it stays exactly until the generation
    # changes: a new generation's first map drops the previous generation's, and a new model in
    # force every one (:meth:`publish_model`).
    cypher_label_maps: dict[Any, Any] = field(default_factory=dict)

    # Full source-row map from the DB, published by _rebuild_schemas so NativeEngineBackend can
    # attach dynamically registered sources that are not in state.config (YAML-only). Keyed by
    # source_id; values are raw dicts from the DB sources table.
    runtime_sources: dict[str, dict] = field(default_factory=dict)
    # REQ-1914: the ``model`` stamp taken before those rows were read. A source whose version is
    # past it is not attached from them (:func:`attaching_of`).
    runtime_sources_at: int = 0
    # REQ-1914: source id → the version of its connection (``core.source_version``) this worker's
    # pool and attach of it may be at. Raised before either moves, so before the model read with
    # the change is in force: a read is refused a source newer here than its own model
    # (:class:`SourcesRead`).
    source_versions_now: dict[str, int] = field(default_factory=dict)
    # How this worker learns of a change another one stored, and whether what it knows still
    # counts (``core.source_watch``). None until the first build: no source has been read.
    sources_watch: "source_watch.SourceWatch | None" = None
    # The sources of an environment whose connection has changed and which have no pool on it yet.
    # With no pool a read is routed to the engine, whose attach of the source may be the one made
    # for its connection before, or prod's: it is refused until the pool is there
    # (``model_reload.reconnect_moved``, not before ``unreached_retry_at``, a monotonic time).
    unreached_sources: frozenset[str] = frozenset()
    unreached_retry_at: float = 0.0
    # REQ-1914: why this worker's engine could not attach each source it could not, at its save
    # or its change (``model_reload.record_unattached``); shown on the source.
    attach_failures: dict[str, str] = field(default_factory=dict)

    # REQ-2228: each dbt model, by the (warehouse source, schema, relation) it is built at.
    dbt_model_tables: dict[tuple[str, str, str], tuple[str, str]] = field(default_factory=dict)

    # REQ-1921: the ids of the withdrawn tables and views as the last build saw them.
    withdrawn_table_ids: frozenset[int] = frozenset()
    # REQ-1266/REQ-286: the org's live-query engine -- its prod runtime's only; an environment's
    # live config runs once promoted. None until the runtime is built, and for an environment.
    live_engine: Any = None
    # The organisation's event loop as its wiring left it (events.app_wiring): the processors its
    # tick drains, the replicas its nodes watch and what reads them, the views waiting on an input,
    # the nodes with a poll job, and what a landed input tells. Node names repeat across
    # organisations, so these are the runtime's and never the process's (REQ-1266).
    event_loop_processors: list[Any] | None = None
    replica_nodes: dict[tuple[str, str, str], str] | None = None
    replica_dependents_of: Any = None
    views_awaiting_input: dict[str, set[str]] = field(default_factory=dict)
    poll_jobs_registered: set[str] = field(default_factory=set)
    on_input_landed: Any = None
    # The PostgreSQL sources whose logical replication slot the organisation's last push wiring
    # followed; None before its first (events.push_wiring).
    logical_slot_sources: dict[str, Any] | None = None
    # Raw registry rows (domains, tables, column_types, …) the on-demand domain-filtered schema
    # builder reads. Per-org because domains ARE per-org: a process-global cache is overwritten by
    # whichever org rebuilt last, so /data/domains hands one org's domain list to another.
    schema_build_cache: dict = field(default_factory=dict)
    # The organisation's gRPC service as proto text, written by its schema build, and what is
    # compiled from it (grpc/descriptor.OrgDescriptor): its own, read by its own callers.
    wire_proto: str | None = None
    grpc_descriptor: Any = None
    # Each role's own proto, compiled for what that role is described, by role and the agents
    # its person is withheld (grpc/descriptor.py).
    grpc_role_descriptors: dict[Any, Any] = field(default_factory=dict)
    # meta-role id -> when a request last resolved it (time.monotonic): what a rebuild reads to
    # know a request may still be acting as it (security/meta_role.rebuild_meta_roles).
    meta_resolved_at: dict = field(default_factory=dict)

    # REQ-1349: this org's rows from its ``org_settings`` table, read once at build time and
    # refreshed by the settings router when the org writes one. Cached here rather than read per
    # request because the query path consults it (response-cache TTL, large-result redirect) and a
    # control-plane round trip per query is not a cost those readers can carry. Empty for an org
    # that has overridden nothing — every read then resolves the deployment value.
    settings_overrides: dict[str, Any] = field(default_factory=dict)
    # REQ-1922: the org's own response cache and Hot counts, on the cache store its region names.
    # None on a runtime that has none of its own: it is served the deployment's, held on the
    # default runtime (AppState.response_cache_store / hot_counts).
    response_cache_store: Any = None
    hot_counts: Any = None

    # REQ-1914: the config stamps this runtime's copies were loaded at — the tenant plane's
    # ``model`` stamp (``GovernedModel.model_stamp``), and its ``settings`` stamp read
    # before ``settings_overrides`` was. ``None`` until the first load. The process's config
    # watcher (provisa/api/model_reload.py) compares each with the stored stamp and reloads the
    # copy when they differ, so a change made through another worker process or instance is in
    # force here within the reload interval; no request reads the control plane for it.
    # The ``build`` stamp the schema build read beside ``model_stamp``. It stays while the model
    # stamp is brought forward over a change the build does not read.
    build_stamp: int | None = None
    settings_stamp: int | None = None
    # REQ-1914: what each ``sources`` row held when this runtime last built its per-source state
    # (pool, dialect, catalog name), so a reload rebuilds that state only for a source whose row
    # was added, changed or removed. ``None`` until the first schema build.
    source_rows: dict[str, tuple] | None = None
    # REQ-2320: each column whose type at its source is no longer the one it was
    # registered with, as last found (api/column_drift.py). The build marks them.
    column_drift: "Drifts" = field(default_factory=dict)
    # REQ-2404: which columns of the tables are indexed, as last read (core/source_indexes.py), and
    # the ``indexes`` stamp the copies' part was read at.
    source_indexes: SourceIndexes = field(default_factory=SourceIndexes)
    index_stamp: int | None = None

    # What a request is governed by: one object of one build, replaced by one assignment
    # (:meth:`publish_model`). Each part is read and written under its own name below.
    served_model: GovernedModel = field(default_factory=GovernedModel, repr=False)
    # What a save sets on the model in force and what a build puts in its place follow one another
    # under this lock: held for assignments alone, never over a read of the control plane.
    _saving: threading.Lock = field(default_factory=threading.Lock, repr=False, compare=False)
    # The builds whose model is not in force yet: each is told of every save.
    _unpublished: "list[_Bound]" = field(default_factory=list, repr=False, compare=False)

    # --- the parts of the governed model, each documented there (api/governed_model.py) --------

    roles = ModelPart[dict[str, dict]]()
    surfaces = ModelPart[dict[str, RoleSurface | LazySurface]]()
    role_chains = ModelPart[dict[str, list[str]]]()
    inactivity_rule = ModelPart[bool]()
    meta_roles = ModelPart[dict]()
    meta_qualifiers = ModelPart[dict]()
    masking_rules = ModelPart[dict[Any, Any]]()
    masked_columns = ModelPart[list[tuple[int, str, list[dict], str]]]()
    ruled_columns = ModelPart[dict[Any, Any]]()
    entity_link_inputs = ModelPart[list[Any]]()
    entity_value_inputs = ModelPart[dict[int, frozenset[int]]]()
    entity_held_inputs = ModelPart[list[Any]]()
    entity_held_whole = ModelPart[frozenset[tuple[str, int]]]()
    data_refusal = ModelPart[str | None]()
    kept = ModelPart[dict[int, tuple[tuple[str, ...], list[str]]]]()
    tables = ModelPart[list[dict]]()
    relationships = ModelPart[list[dict]]()
    metrics = ModelPart[dict[str, Any]]()
    property_graphs: ClassVar[ModelPart[DeclaredGraphs]] = ModelPart()
    role_build_inputs = ModelPart[dict]()
    view_context: ClassVar[ModelPart[CompilationContext | None]] = ModelPart()
    view_path_map = ModelPart[dict | None]()
    names_table: ClassVar[ModelPart[NamesTable | None]] = ModelPart()
    checked_targets = ModelPart[dict[int, int]]()
    tracked_functions = ModelPart[dict[str, dict]]()
    column_transforms = ModelPart[dict[str, dict]]()
    tracked_webhooks = ModelPart[dict[str, dict]]()
    undefined_commands = ModelPart[dict[str, str]]()
    view_sql_map = ModelPart[dict[str, str]]()
    bitemporal_view_reads = ModelPart[dict]()
    stored_view_reads = ModelPart[set[str]]()
    owned_view_reads = ModelPart[set[str]]()
    own_rules_views = ModelPart[set[str]]()
    class_tables = ModelPart[dict[str, dict]]()
    refused_classes = ModelPart[dict[int, str]]()
    class_bodies = ModelPart[dict]()
    mcp_catalog_index = ModelPart[Any]()  # REQ-1008: this model's catalog search index
    approval_hook = ModelPart[Any]()
    approval_hook_config = ModelPart[Any]()
    table_approval_hooks = ModelPart[dict[str, bool]]()
    source_approval_hooks = ModelPart[dict[str, bool]]()
    replica_stamp = ModelPart[int | None]()
    read_at = ModelPart[int | None]()
    saved_at = ModelPart[dict[str, int]]()
    sources_at = ModelPart[int]()
    model_stamp = ModelPart[int | None]()
    stored_inputs = ModelPart[frozenset[str]]()
    api_sources = ModelPart[dict[str, Any]]()
    api_endpoints = ModelPart[dict[tuple[str, str], Any]]()
    user_attributes = ModelPart[dict[str, dict[str, str]]]()
    held_entitlements = ModelPart[dict[str, HeldEntitlements]]()
    role_owner_rows = ModelPart[dict[str, tuple[HeldList, ...]]]()
    idp_entitlements = ModelPart[dict[str, dict[str, dict[str, tuple[str, ...]]]]]()
    data_product_refs = ModelPart[tuple[tuple[str, str], ...]]()
    agent_refs = ModelPart[tuple[tuple[str, str, tuple[str, ...]], ...]]()
    glossary_term_refs = ModelPart[tuple[tuple[str, tuple[str, ...]], ...]]()
    judgment_basis_ids = ModelPart[tuple[str, ...]]()

    # REQ-2171: the last change of a JSON form setting its surfaces follow (json_forms).
    json_form_change: int = field(default_factory=json_forms.change_in_force)

    #: Whether the registry serves this runtime: what is set on one still being built is no change
    #: to anything a request reads.
    served: ClassVar[bool] = False

    def __setattr__(self, name: str, value: object) -> None:  # object-ok: any field's value
        object.__setattr__(self, name, value)
        # REQ-2404: every attribute but the caches below may decide a plan, one added later too.
        if self.served and name not in _DECIDES_NO_PLAN:
            model_epochs.moved()

    def let_go(self) -> None:
        """It is served no more: its kept plans go, which would hold it whole for the process's
        life (``CompiledQueryCache.close``), and what other modules worked out from its model's
        lists, with the lists (``identity_caches``). Work still running on it makes its own."""
        self.compiled_query_cache.close()
        identity_caches.forget(self.served_model.tables, self.served_model.tracked_functions)

    @property
    def model(self) -> GovernedModel:
        """The governed model this work reads and writes: the one it builds (:meth:`building`) or
        reads for (:meth:`reading`), else the one in force."""
        bound = self._bound_here()
        return self.served_model if bound is None else bound.model

    def _bound_here(self) -> "_Bound | None":
        bound = _models.get()
        return bound if bound is not None and bound.runtime is self and bound.open else None

    @property
    def builds_here(self) -> bool:
        """Whether this work builds a model of this runtime, not yet in force."""
        bound = self._bound_here()
        return bound is not None and bound.builds

    @property
    def reads_in_force(self) -> bool:
        """Whether this work reads the model in force, and not one a rebuild has replaced since it
        began or one it builds."""
        return self.model is self.served_model

    @property
    def refused_by(self) -> GovernedModel:
        """The model whose refusals hold for this work, whichever it reads: the one in force, or,
        in the work building a model, that one."""
        return self.model if self.builds_here else self.served_model

    @property
    def roles_in_force(self) -> dict[str, dict]:
        """The roles a request may act as now (:attr:`refused_by`)."""
        return self.refused_by.roles

    @property
    def unbound_sources(self) -> frozenset[str]:
        """The sources with no connection: those of the model this work reads, and those that have
        lost theirs since (:attr:`refused_by`)."""
        own, now = self.model, self.refused_by
        return own.unbound_sources if own is now else own.unbound_sources | now.unbound_sources

    @unbound_sources.setter
    def unbound_sources(self, value: frozenset[str]) -> None:
        self.model.unbound_sources = value

    @property
    def source_binding_env(self) -> dict[str, str]:
        """The sources bound by this environment in the model this work reads, without those that
        no longer are (:attr:`refused_by`)."""
        own, now = self.model, self.refused_by
        if own is now:
            return own.source_binding_env
        return {
            sid: env for sid, env in own.source_binding_env.items() if sid in now.source_binding_env
        }

    @source_binding_env.setter
    def source_binding_env(self, value: dict[str, str]) -> None:
        self.model.source_binding_env = value

    @property
    def replica_routes(self) -> ReplicaRoutes:
        """The replica routes of the model this work reads, without the source of any table taken
        off it since (:attr:`refused_by`)."""
        own, now = self.model, self.refused_by
        if own is now:
            return own.replica_routes
        routes = off_source(own.replica_routes, now.replica_routes)
        if routes is own.replica_routes:
            return routes
        # A number neither model's routes had under this one: what was decided under those is kept
        # by it (``ReplicaRoutes.generation``).
        both = own.replica_routes.generation + now.replica_routes.generation
        return replace(routes, generation=both + 1)

    @replica_routes.setter
    def replica_routes(self, value: ReplicaRoutes) -> None:
        self.model.replica_routes = value

    def reading(self, model: GovernedModel) -> "_Reading":
        """Read ``model`` for this work, whichever is in force: a request's, from taking its role's
        surface to its end (``governed_model.governed_on``), and the build of a role's surface
        when first read, from the model it was registered with."""
        return _Reading(self, model)

    @contextmanager
    def building(self) -> Iterator[None]:
        """Build the next governed model in this work, aside: every part read or set is the new
        model's, and every other work goes on reading the one in force until
        :meth:`publish_model`. A build that ends without publishing changes nothing a request is
        governed by."""
        with self._saving:
            build = _Bound(self, self.served_model.to_build_on(), builds=True)
            self._unpublished.append(build)
        try:
            with _opened(build):
                yield
        finally:
            with self._saving:
                if build in self._unpublished:
                    self._unpublished.remove(build)
                    self._take_rights_read(build)

    def every_model(self) -> list[GovernedModel]:
        """The model in force and each one a build makes aside: what changes the surfaces of the
        model in force for a reason of its own changes the next one's too."""
        with self._saving:
            return [self.served_model, *(build.model for build in self._unpublished)]

    def _build_here(self, name: str) -> "_Bound":
        bound = self._bound_here()
        if bound is None or not bound.builds:
            raise RuntimeError(f"{name} is called by the work building the model")
        return bound

    def reads_saved_parts(self) -> None:
        """Called by the work building a model as it begins to read SAVED_AT_ONCE: a save put in
        force before now is in what it reads; one put there from now on may not be, and stands
        (:meth:`publish_model`)."""
        build = self._build_here("reads_saved_parts")
        with self._saving:
            build.saved.clear()
            build.saved_people.clear()
            for part in SAVED_AT_ONCE:
                # What it reads from here on is as new as its own stamp, and as every save so far.
                build.model.saved_at[part] = max(
                    0 if build.model.read_at is None else build.model.read_at,
                    self.served_model.saved_at.get(part, 0),
                )

    def set_by_build(self, part: str, value: Any) -> None:
        """Set ``value``, a part of SAVED_AT_ONCE as the work building a model read it, on that
        model."""
        build = self._build_here("set_by_build")
        setattr(build.model, part, value)
        build.rights_read.add(part)

    def _take_rights_read(self, build: "_Bound") -> None:
        """Called under ``_saving`` as ``build`` ends with its model not in force: the parts of
        SAVED_AT_ONCE it read are put in force by themselves, as the save that wrote them did on
        the worker it was made on. What was taken from a person there would otherwise be theirs
        here until a build ends well, and none may."""
        for part in build.rights_read - build.saved.keys():
            value = getattr(build.model, part)
            if part == "idp_entitlements":
                for person, lists in build.saved_people.items():
                    value = with_person(value, person, lists)
            setattr(self.served_model, part, value)
        self._as_new_as(self.served_model, build.model)
        if self.served and build.rights_read:
            model_epochs.moved()

    @staticmethod
    def _as_new_as(model: GovernedModel, other: GovernedModel) -> None:
        """``model`` now holds each part of SAVED_AT_ONCE as new as the newer of the two has it."""
        for part, stamp in other.saved_at.items():
            model.saved_at[part] = max(stamp, model.saved_at.get(part, 0))

    def _newer_than(self, parts: Iterable[str], read_at: int, after: int | None) -> int | None:
        """Called under ``_saving``: the ``build`` stamp one of ``parts`` is as new as, in the model
        in force or as a build read it, when rows read at ``read_at`` may be older; None when they
        are not. ``after``: the one a save was told of before it read these rows, which they are
        then as new as whatever stamp they were read at."""
        models = (self.served_model, *(build.model for build in self._unpublished))
        newest = max(model.saved_at.get(part, 0) for model in models for part in parts)
        return None if read_at >= newest or newest == after else newest

    def save_part(self, part: str, value: Any) -> None:
        """Put ``value``, a part of SAVED_AT_ONCE, in the model in force, whatever is there
        (:class:`ModelPart`)."""
        with self._saving:
            self._put_part(part, value)

    def _put_part(self, part: str, value: Any) -> None:
        setattr(self.served_model, part, value)
        for build in self._unpublished:
            build.saved[part] = value
            if part == "idp_entitlements":
                build.saved_people.clear()  # in ``value``

    def save_read(
        self, values: dict[str, Any], read_at: int, after: int | None = None
    ) -> int | None:
        """Put ``values``, parts of SAVED_AT_ONCE by name, in the model in force: a save read them
        again whole, after the ``build`` stamp ``read_at``. When the model in force, or a build, has
        one of them newer, nothing is put and that stamp is returned: the save reads them again
        (``governed_model.save_parts``) and says so in ``after``."""
        with self._saving:
            newer = self._newer_than(values, read_at, after)
            if newer is not None:
                return newer
            for part, value in values.items():
                self._put_part(part, value)
                self.served_model.saved_at[part] = read_at
        if self.served:
            model_epochs.moved()
        return None

    def save_idp_lists(
        self, person: str, lists: IdpLists | None, read_at: int, after: int | None = None
    ) -> int | None:
        """Put the lists ``person``'s identity provider sends (None: none any more) in the model in
        force, and no one else's: a build may have read another person's newer than it has them.
        Read at ``read_at``, dropped and answered as :meth:`save_read` does."""
        with self._saving:
            newer = self._newer_than(("idp_entitlements",), read_at, after)
            if newer is not None:
                return newer
            served = self.served_model
            served.idp_entitlements = with_person(served.idp_entitlements, person, lists)
            served.saved_at["idp_entitlements"] = read_at
            for build in self._unpublished:
                build.saved_people[person] = lists
        if self.served:
            model_epochs.moved()
        return None

    def publish_model(self) -> None:
        """Put the model this work builds in force: one assignment, with what saves put in force
        since it read SAVED_AT_ONCE: a list one ended is not given back. Nor is its source to a table
        taken off it by a change of the stored model past the one this work read. What the work sets on the
        runtime from here on, it sets on the model in force."""
        build = self._build_here("publish_model")
        model = build.model
        replaced = self.served_model
        with self._saving:
            for part, value in build.saved.items():
                setattr(model, part, value)
            for person, lists in build.saved_people.items():
                model.idp_entitlements = with_person(model.idp_entitlements, person, lists)
            self._as_new_as(model, self.served_model)
            in_force = self.served_model.replica_routes
            for read_at, routes in build.routes_beside:
                if read_at is None or model.read_at is None or read_at > model.read_at:
                    model.replica_routes = off_source(model.replica_routes, routes)
            if model.replica_routes != in_force:
                # Past every number the routes in force have had, theirs being counted apart.
                counted = max(model.replica_routes.generation, in_force.generation + 1)
                model.replica_routes = replace(model.replica_routes, generation=counted)
            self.served_model = model
            build.open = False
            self._unpublished.remove(build)
        # After the model: whoever takes the new store's registry then sees which model is in force
        # (``governed_plan.PlanSlot.may_keep``), and none made from the old one is kept there.
        self.compiled_query_cache.renew()
        # REQ-2149: a label map holds the context it was built from, the replaced model's until the
        # next Cypher read. A new map of them: a statement overtaken puts its own in the old one.
        self.cypher_label_maps = {}
        # REQ-2149: what other modules worked out from the replaced model's own lists goes with
        # the lists, as when a runtime is let go (:meth:`let_go`); a list the new model shares
        # stays. Work still running on the replaced model makes its own.
        identity_caches.forget(
            *(
                held
                for held, now in (
                    (replaced.tables, model.tables),
                    (replaced.tracked_functions, model.tracked_functions),
                )
                if held is not now
            )
        )
        # One of these may sit where a list forgotten before did: it is kept from now on.
        identity_caches.serving(model.tables, model.tracked_functions)

    def take_approval_hook(self, hook: Any, config: Any) -> None:
        """Ask ``hook``, the deployment's, from here on, in the model in force. Which tables and
        sources it is asked for stays that model's own."""
        if self.served_model.approval_hook is hook:
            return
        self.served_model.approval_hook_config = config
        self.served_model.approval_hook = hook
        model_epochs.moved()

    def take_bindings(self, unbound: frozenset[str], own: dict[str, str]) -> None:
        """The sources of this environment with no connection and those bound by it, in the model
        this work builds. What a source loses is refused in the model in force too, from now: its
        pool goes before the next model is there, and a read would reach prod's attach of it."""
        self.unbound_sources = unbound
        self.source_binding_env = own
        served = self.served_model
        served.unbound_sources |= unbound
        served.source_binding_env = {
            sid: env for sid, env in served.source_binding_env.items() if sid in own
        }
        model_epochs.moved()

    def publish_source_rows(self, rows: dict[str, dict], read_at: int) -> None:
        """``rows``, read after the ``model`` stamp ``read_at`` was. In this order: work that takes
        the stamp first and the rows after it holds none older than its stamp."""
        self.runtime_sources = rows
        self.runtime_sources_at = read_at

    async def take_source_rows(self, rows: dict[str, dict], versions: Mapping[str, int]) -> None:
        """The connections (``sources`` rows) the work building a model read, and their
        ``versions``, read after them (:meth:`raise_source_versions`). Each source newer in them
        is refused here from now. The rows are published once every other worker has refused it
        too (``SourceWatch.until_known``): the next statement on this worker's engine walks what
        is published and moves the attaches the workers share to it, whatever it reads. A build
        that ends without its model in force leaves a source it found changed refused until one
        does."""
        self._build_here("take_source_rows")
        assert self.sources_watch is not None, "watched before its sources are read"
        self.sources_watch.raise_versions(versions)
        await self.sources_watch.until_known(max(versions.values(), default=0))
        self.publish_source_rows(rows, self.sources_at)

    def watch_sources(self, db: "Database") -> "source_watch.SourceWatch":
        """Have this worker told, from now, of every change of a source stored in ``db``, the
        control plane this runtime's model is read from: before it is first read."""
        found = source_watch.watch(self, db)
        if self.sources_watch is not found:
            if self.sources_watch is not None:
                self.sources_watch.retire(self)
            self.sources_watch = found
        return found

    def registrations(self) -> tuple[RemoteEntries, RemoteEntries, RemoteEntries]:
        """Each kind of remote's registrations this runtime holds (``pool.RemoteEntries``)."""
        return (self.graphql_remote_sources, self.openapi_specs, self.grpc_remote_sources)

    def registrations_behind(self) -> set[str]:
        """The sources whose registration, of any kind, is of a connection older than this
        worker knows."""
        return {
            sid for held in self.registrations() for sid in held.behind(self.source_versions_now)
        }

    def take_registrations_of(self, prod: OrgRuntime, versions: Mapping[str, int]) -> None:
        """Hold ``prod``'s registrations as this cloned environment's own, each at ``versions``,
        the environment's own versions of its sources, read with the rows it shares with ``prod``
        (``app._install_cloned_env_schema``). The environment's reads are judged by its own
        versions, and a move of ``prod``'s source after this leaves the environment's registration
        where its own row says. A source the environment does not serve takes none."""
        for taken, held in zip(self.registrations(), prod.registrations(), strict=True):
            for source_id, entry in held.items():
                if source_id in versions:
                    taken.hold(source_id, entry, version=versions[source_id])

    def raise_source_versions(self, versions: Mapping[str, int]) -> None:
        """Every source newer in ``versions`` is refused, from now, to each read governed by a
        model read before it changed: its pool and its attach follow it before the masks of the
        same change are in force. A version only rises, so where none is newer there is nothing to
        take turns for: a read of the registry does not wait for a model being put in force."""

        def _newer() -> dict[str, int]:
            now = self.source_versions_now
            return {sid: v for sid, v in versions.items() if v > now.get(sid, 0)}

        if not _newer():
            return
        with self._saving:
            self.source_versions_now = {**self.source_versions_now, **_newer()}
        # REQ-2404: a read kept under the older model (its driver among them, http_graphql's
        # lines) is decided again, and refused the source, as every request of that model is.
        model_epochs.moved()

    def take_off_source(self, lost: ReplicaRoutes) -> None:
        """Take each table ``lost`` reads from a synthetic copy, or refuses, off its source in the
        model in force, from now (``replica_address.off_source``)."""
        with self._saving:
            self._serve_routes(off_source(self.served_model.replica_routes, lost))
            for build in self._unpublished:
                build.routes_beside.append((None, lost))
        model_epochs.moved()

    def take_routes(self, stamp: int, routes: ReplicaRoutes, read_at: int, *, since: int) -> None:
        """Put ``routes``, read of the stored model at the ``replica`` stamp ``stamp``, in the model
        in force: what was promoted or demoted, and what the stored model takes off its source. A
        table the model in force has off its source stays off it: it returns there with the masks of
        the same change, which a build puts in force. ``since`` and ``read_at``: the ``build`` stamps
        taken before and after ``routes`` were read. They hold every change up to the first and none
        past the second: a model in force that was read past the first may hold newer, and they are
        left to the next check."""
        with self._saving:
            served = self.served_model
            if served.read_at is not None and since < served.read_at:
                return
            self._serve_routes(off_source(routes, served.replica_routes))
            served.replica_stamp = stamp
            for build in self._unpublished:
                build.routes_beside.append((read_at, routes))
        model_epochs.moved()

    def _serve_routes(self, routes: ReplicaRoutes) -> None:
        served = self.served_model
        if routes != served.replica_routes:
            counted = served.replica_routes.generation + 1
            served.replica_routes = replace(routes, generation=counted)

    def withdraw_sources(self, source_ids: set[str]) -> None:
        """Take the tables of ``source_ids``, sources this runtime no longer holds, out of the
        model in force and of the one being built: every reader of the registered tables types
        each one by its source."""
        for model in {id(m): m for m in (self.served_model, self.model)}.values():
            model.tables = [t for t in model.tables if t["source_id"] not in source_ids]
        model_epochs.moved()

    # --- one part of every role's surface (views; api/role_surface.py) ------------------------

    @property
    def schemas(self) -> SurfacePart:
        return SurfacePart(self, "schema")

    @schemas.setter
    def schemas(self, value: Mapping) -> None:
        set_part(self, "schema", value)

    @property
    def contexts(self) -> SurfacePart:
        return SurfacePart(self, "context")

    @contexts.setter
    def contexts(self, value: Mapping) -> None:
        set_part(self, "context", value)

    @property
    def rls_contexts(self) -> SurfacePart:
        return SurfacePart(self, "rls")

    @rls_contexts.setter
    def rls_contexts(self, value: Mapping) -> None:
        set_part(self, "rls", value)

    @property
    def table_path_maps(self) -> SurfacePart:
        return SurfacePart(self, "table_path_map")

    @table_path_maps.setter
    def table_path_maps(self, value: Mapping) -> None:
        set_part(self, "table_path_map", value)

    @property
    def proto_files(self) -> SurfacePart:
        return SurfacePart(self, "proto")

    @proto_files.setter
    def proto_files(self, value: Mapping) -> None:
        set_part(self, "proto", value)


@dataclass(eq=False)
class _Bound:
    """The governed model one work reads and writes of ``runtime``, while it is open: work it
    started, which holds this too, reads the model in force once it is not."""

    runtime: OrgRuntime
    model: GovernedModel
    # Whether the work builds the model, not yet in force.
    builds: bool
    open: bool = True
    # Of a build: what saves put in force since it read SAVED_AT_ONCE, each part whole, and the
    # identity provider's lists by person (None: ended).
    saved: dict[str, Any] = field(default_factory=dict)
    saved_people: dict[str, IdpLists | None] = field(default_factory=dict)
    # Of a build: the parts of SAVED_AT_ONCE it has read.
    rights_read: set[str] = field(default_factory=set)
    # Of a build: the routes put on the model in force beside it, each with the ``build`` stamp
    # they were read at (:meth:`OrgRuntime.take_routes`), None for what the build itself took off
    # (:meth:`OrgRuntime.take_off_source`). Every one of them: a table taken off its source and
    # given it back since returns with masks this build may not have read.
    routes_beside: list[tuple[int | None, ReplicaRoutes]] = field(default_factory=list)


_models: ContextVar[_Bound | None] = ContextVar("governed_model_bound", default=None)


@dataclass(frozen=True)
class SourcesRead:
    """The sources as the model one read is governed by was read with them (REQ-1914). Taken as
    the read is planned; asked again as its statement is sent, which may be after a wait.

    ``read_at``: the ``model`` stamp taken before that model's rows were. Its rules hold for a
    source whose connection last changed at or before it (``core.source_version``).
    ``stored_inputs``: the sources the rows of that model's stored views come from."""

    runtime: OrgRuntime
    read_at: int
    stored_inputs: frozenset[str] = frozenset()

    @property
    def moved(self) -> bool:
        now = self.runtime.source_versions_now
        return bool(self.runtime.unreached_sources) or any(v > self.read_at for v in now.values())

    def refuse_moved(self, sources: Iterable[str]) -> None:
        """Refuse the read when the connection of one of ``sources`` has changed since, or has
        changed and is not made yet, as this worker's pools and attaches follow it. A stored view
        is its inputs: another worker may have built it from where one of them is now."""
        unreached = self.runtime.unreached_sources
        self._refuse_newer(sources, self.runtime.source_versions_now, unreached)

    def refuse_source(self, source: str, held_at: int | None = None) -> None:
        """:meth:`refuse_moved` for one source, which is no stored view: asked as its driver or its
        row is handed to a statement (``SourcePool.of``, ``registry_view.registered_source``).
        ``held_at``: the ``model`` stamp its driver was made at. One made before the source's last
        change is refused too, until the source is connected again."""
        runtime = self.runtime
        now = runtime.source_versions_now.get(source, 0)
        if (
            now > self.read_at
            or (held_at is not None and now > held_at)
            or source in runtime.unreached_sources
        ):
            raise SourceBeingRebuilt(source)

    def refuse_entry(self, source: str, version: int) -> None:
        """:meth:`refuse_source` for a remote's registration (``pool.RemoteEntries``), made from
        ``source``'s connection at ``version``. Refused also when that is newer than this model: a
        worker may hold the registration of a change before it refuses the models read before it."""
        self.refuse_source(source, version)
        if version > self.read_at:
            raise SourceBeingRebuilt(source)

    def version_of(self, source: str) -> int:
        """The version of ``source``'s connection this model reads it at, refused as
        :meth:`refuse_source` refuses: what is kept of its answers is kept under it. 0 for one that
        has never changed."""
        self.refuse_source(source)
        return self.runtime.source_versions_now.get(source, 0)

    def _refuse_newer(
        self, sources: Iterable[str], now: Mapping[str, int], unreached: frozenset[str]
    ) -> None:
        read = set(sources)
        if DERIVED_SOURCE_ID in read:
            read |= self.stored_inputs
        for source in sorted(read):
            if source in unreached or now.get(source, 0) > self.read_at:
                raise SourceBeingRebuilt(source)

    def refuse_shared(self, sources: Iterable[str]) -> None:
        """:meth:`refuse_moved` for what the workers share (an engine's attaches, the replicas and
        the stored views), which another worker moves once this one has said it knows, or has
        stopped counting on what it knows (``core.source_watch``). Read from memory alone."""
        watch = self.runtime.sources_watch
        if watch is not None and not watch.in_force():
            raise SourcesUnconfirmed()
        self.refuse_moved(sources)

    async def refuse_stored(self, sources: Iterable[str]) -> None:
        """Refuse the work when the control plane holds a newer connection of one of ``sources``
        than its model was read with, though no worker may know of it yet. For background work
        that dials a source by its row as stored now, or writes what the workers share: it reads
        the control plane, which no request's read does."""
        watch = self.runtime.sources_watch
        assert watch is not None, "watched before the sources of its model were read"
        read = set(sources)
        self._refuse_newer(read, await watch.stored_versions(read), frozenset())


def _read_by(runtime: OrgRuntime, model: GovernedModel) -> SourcesRead:
    return SourcesRead(runtime, model.sources_at, model.stored_inputs)


def sources_read() -> SourcesRead | None:
    """The sources of the model this work is governed by; None for work bound to no model."""
    bound = _models.get()
    if bound is None or not bound.open:
        return None
    return _read_by(bound.runtime, bound.model)


def sources_of(state: Any) -> SourcesRead | None:
    """:func:`sources_read`, or for work bound to no model the sources of the one in force: what a
    build whose rows take the place of others the workers share asks again just before they do.
    None for a state that routes nothing (one made for one org): it is not rebuilt beside its
    requests."""
    read = sources_read()
    if read is None and hasattr(type(state), "_active_runtime"):
        runtime = state._active_runtime()
        read = _read_by(runtime, runtime.model)
    return read


def refuse_moved(state: Any, sources: Iterable[str]) -> None:
    """Refuse this work a source whose connection has changed since its model was read
    (:func:`sources_of`)."""
    read = sources_of(state)
    if read is not None:
        read.refuse_moved(sources)


async def saved_to_its_end[T](work: Coroutine[Any, Any, T]) -> T:
    """Run ``work``, which stores a change of a source and has this worker's pools, the engine's
    catalogs and the known versions follow it, until it is done (``request_deadline.to_its_end``):
    stopped in between, they are of the connection before. Its wait for the other workers
    (:func:`count_source_moves`) has a limit of its own and is not charged to the request."""
    return await request_deadline.to_its_end(work, uncharged=source_watch.LEASE_S)


def attaching_of(state: Any) -> "Attaching | None":
    """What a walk of ``state``'s registry answers to (``attach_connection.Attaching``), taken
    before it takes the rows it attaches from. None for a state that routes nothing
    (:func:`sources_of`)."""
    from provisa.federation.attach_connection import Attaching, MovedOn

    if not hasattr(type(state), "_active_runtime"):
        return None
    runtime = state._active_runtime()
    read_at, watch = runtime.runtime_sources_at, runtime.sources_watch

    def _refuse(source_id: str) -> None:
        unsure = watch is not None and not watch.in_force()
        if unsure or runtime.source_versions_now.get(source_id, 0) > read_at:
            raise MovedOn(source_id)

    # None watched: no source has been read, and none of another worker's is moved.
    alone = (lambda _name: nullcontext()) if watch is None else watch.one_at_a_time
    return Attaching(_refuse, alone)


def attach_record_of(state: Any) -> "AttachRecord | None":
    """The record of the catalogs ``state``'s engine holds of its sources, where the engine cannot
    say what each was made of (``attach_record``), in the control plane the runtime's model is
    read from. None for a state that routes nothing, or a runtime with no control plane open."""
    from provisa.federation.attach_record import AttachRecord

    if not hasattr(type(state), "_active_runtime"):
        return None
    db = state._active_runtime().model_db
    return None if db is None else AttachRecord(db)


async def raise_stored_versions(state: Any, conn: "Connection") -> None:
    """Refuse, from now, each source to every model on this worker read before its connection
    became what ``conn`` reads: called by work that has just read the sources' rows there, so what
    it dials is no newer than what its model is refused by. Nothing for a state that routes
    nothing (:func:`sources_of`)."""
    if not hasattr(type(state), "_active_runtime"):
        return
    runtime = state._active_runtime()
    versions = await source_version.read_on(conn, runtime.runtime_sources)
    watch = runtime.sources_watch
    if watch is None:  # its first build has read no source yet: no other model to tell
        runtime.raise_source_versions(versions)
    else:
        watch.raise_versions(versions)


async def count_source_moves(state: Any, db: "Database", *known: str) -> dict[str, int]:
    """Take up every stored change of a source's connection on this worker, and wait until each
    other worker has or has stopped answering (REQ-1914): called by the work that stored one in
    ``db``, the org's control plane, once it is committed and before it moves a pool, an attach, a
    server or a remote's address to it. The rebuild that puts the model read with the change in
    force comes after. ``known``: the sources it removed, or is about to connect before they are
    stored. Returns the version of each source's connection it read: what a remote's registration
    made from the change is held at (``pool.RemoteEntries``)."""
    async with db.acquire() as conn:
        versions = await source_version.read_on(conn, known)
    runtime = state._active_runtime()
    watch = runtime.watch_sources(db)
    watch.raise_versions(versions)
    await watch.until_known(max(versions.values(), default=0))
    return versions


class _Reading:
    """:meth:`OrgRuntime.reading`, entered once. A class, not a generator: every read binds its
    model through it (REQ-2396)."""

    __slots__ = ("_runtime", "_model", "_bound", "_token")

    def __init__(self, runtime: OrgRuntime, model: GovernedModel) -> None:
        self._runtime = runtime
        self._model = model

    def __enter__(self) -> None:
        runtime, model = self._runtime, self._model
        here = runtime._bound_here()
        builds = here is not None and here.builds and here.model is model
        self._bound = _Bound(runtime, model, builds)
        self._token = _models.set(self._bound)

    def __exit__(self, *exc: object) -> None:
        self._bound.open = False
        _models.reset(self._token)


@contextmanager
def _opened(bound: _Bound) -> Iterator[None]:
    token = _models.set(bound)
    try:
        yield
    finally:
        bound.open = False
        _models.reset(token)


@dataclass
class _Build:
    """One runtime being built: the key it will be registered under, and whether it still is."""

    key: str
    runtime: "OrgRuntime"
    open: bool = True


#: The runtimes the current work is building, by key. Only the build itself (and what it starts)
#: resolves a key to its runtime while it is built; everyone else is served the registered one.
_builds: ContextVar[dict[str, _Build]] = ContextVar("org_runtime_builds", default={})


@contextmanager
def serving(runtime: OrgRuntime) -> Iterator[None]:
    """Resolve ``runtime``'s org and environment to ``runtime`` for this work alone, whatever
    is registered under its key: work done for a runtime (a role surface it registered, built
    when first read) reads the model it was built from. The org and environment are bound
    for the work as well."""
    from provisa.core.request_context import (
        reset_current_env,
        reset_current_org,
        set_current_env,
        set_current_org,
    )

    org = set_current_org(runtime.org_id)
    # Prod is bound as a request to it binds it: no environment named.
    env = set_current_env(None if runtime.env == PROD else runtime.env)
    build = _Build(runtime_key(runtime.org_id, runtime.env), runtime)
    token = _builds.set({**_builds.get(), build.key: build})
    try:
        yield
    finally:
        _builds.reset(token)
        reset_current_env(env)
        reset_current_org(org)


class OrgRegistry:
    """Lazily-built ``dict[org_id, OrgRuntime]`` with a per-org build lock.

    ``get_or_build`` is double-checked: a hit returns immediately; a miss takes
    the org's lock, re-checks (a concurrent request may have built it), then runs
    the async ``builder`` exactly once. No TTL — a runtime is rebuilt only on an
    explicit reload (config change), never on a timer.
    """

    def __init__(self) -> None:
        self._runtimes: dict[str, OrgRuntime] = {}
        # REQ-1882 (amended 2026-09-29): pgwire/Bolt/Flight build and read runtimes from their
        # connection threads' own loops, so the per-org lock must work across loops and threads;
        # setdefault is atomic, so two threads never each install a different lock for one org.
        self._locks: dict[str, CrossLoopLock] = {}
        # The orgs whose runtime a builder is building now (get_or_build, rebuild).
        self._building: set[str] = set()
        # The engines of runtimes no longer served, until each is closed (_retire).
        self._retired: set[_RetiredEngine] = set()
        # REQ-247: the approval hook in force with its configuration, as the last model build put
        # it there; None until one has. Builds run on several threads: the lock makes putting a
        # hook in force and registering a runtime follow one another, so no runtime misses one. A
        # build holds it from reading the hook's configuration until that hook is in force, so the
        # last one to put a hook in force has read the newest configuration.
        self._approval_hook: tuple[Any, Any] | None = None
        self.approval_hook_lock = threading.RLock()

    def _register(self, org_id: str, runtime: OrgRuntime) -> None:
        """Serve ``runtime`` as ``org_id``'s, with the approval hook in force now: its own model
        may have been published before that hook was. Its surfaces are of the JSON forms in force:
        a change made while it was built did not find it here (REQ-2171)."""
        json_forms.renew_if_changed(runtime)
        with self.approval_hook_lock:
            if self._approval_hook is not None:
                runtime.take_approval_hook(*self._approval_hook)
            self._runtimes[org_id] = runtime
        # One put in force since, by work that listed the runtimes before this one was held.
        json_forms.renew_if_changed(runtime)

    def deploy_approval_hook(self, hook: Any, config: Any) -> None:
        """Put the deployment's approval hook in force: on every runtime served, one whose
        replacement is being built included, and on each one registered from here on. The deadline
        of a request that does this does not land part of the way (REQ-1905)."""
        shield = request_deadline.shielded()
        with self.approval_hook_lock, shield.lock:
            shield.settle()
            self._approval_hook = (hook, config)
            # A copy: a runtime is dropped without the lock. One registered takes the hook itself.
            for runtime in list(self._runtimes.values()):
                runtime.take_approval_hook(hook, config)

    def _lock_for(self, org_id: str) -> CrossLoopLock:
        return self._locks.setdefault(org_id, CrossLoopLock())

    def get(self, org_id: str) -> OrgRuntime | None:
        build = _builds.get().get(org_id)
        if build is not None and build.open:
            return build.runtime
        return self._runtimes.get(org_id)

    def begin_build(self, org_id: str, runtime: OrgRuntime) -> tuple[_Build, Token]:
        """Resolve ``org_id`` to ``runtime`` for the work building it, and only for that work: the
        build routes its writes through the runtime it is building (the AppState shims), while
        any other work bound to the org -- a scheduled replica pass, a request -- is served the
        runtime already registered, or none, never one whose stores are not bound yet."""
        build = _Build(org_id, runtime)
        return build, _builds.set({**_builds.get(), org_id: build})

    def end_build(self, started: tuple[_Build, Token], *, built: bool) -> None:
        """End the build ``begin_build`` started; a ``built`` runtime is registered, replacing the
        one served while it was built; one that is not ``built`` is retired, the engine it bound
        closed with it. Work the build started resolves the registry after it."""
        build, token = started
        if built:
            self.set(build.key, build.runtime)
        build.open = False
        _builds.reset(token)
        if not built:
            self._retire(build.runtime)

    def set(self, org_id: str, runtime: OrgRuntime) -> None:
        old = self._runtimes.get(org_id)
        self._register(org_id, runtime)
        object.__setattr__(runtime, "served", True)
        model_epochs.moved()
        if old is not None and old is not runtime:
            self._retire(old)

    def rename(self, org_id: str, new_id: str) -> None:
        """Serve ``org_id``'s runtime as ``new_id``'s: the same runtime, so nothing of it stops."""
        self.set(new_id, self._runtimes[org_id])
        del self._runtimes[org_id]
        model_epochs.moved()

    def invalidate(self, org_id: str) -> None:
        old = self._runtimes.pop(org_id, None)
        model_epochs.moved()
        if old is not None:
            self._retire(old)

    def _retire(self, runtime: OrgRuntime) -> None:
        _retire(runtime, served=list(self._runtimes.values()), retired=self._retired)

    def retired_engines(self) -> "list[_RetiredEngine]":
        """The engines of retired runtimes not closed yet, for shutdown: it cancels the background
        work that was to close them."""
        return list(self._retired)

    def live_engines(self) -> list[Any]:
        """Every org's running live-query engine (REQ-1266), for shutdown."""
        return [rt.live_engine for rt in self._runtimes.values() if rt.live_engine is not None]

    def invalidate_org(self, org_id: str) -> None:
        """Drop the org's runtime AND every environment runtime built from it (REQ-1488).

        An org is deleted or re-provisioned as a whole: its branches go with it, and a branch
        runtime left behind holds pools and compiled schemas for a schema that no longer exists.
        ``invalidate`` alone reaches only prod, because prod is keyed on the bare org id.
        """
        prefix = f"{org_id}_env_"
        for key in [k for k in self._runtimes if k.startswith(prefix)]:
            self.invalidate(key)
        self.invalidate(org_id)

    def env_keys(self, org_id: str) -> list[str]:
        """Every registry key currently held for one org — its prod key and each environment's."""
        prefix = f"{org_id}_env_"
        return [k for k in self._runtimes if k == org_id or k.startswith(prefix)]

    def all_org_ids(self) -> list[str]:
        return list(self._runtimes.keys())

    def runtimes(self) -> list["OrgRuntime"]:
        """Every runtime this process holds that is built, each an org environment (REQ-1926: a
        worker's keeper of temporary tables walks them). One being rebuilt is left out."""
        return [rt for org_id, rt in list(self._runtimes.items()) if org_id not in self._building]

    def every_runtime(self) -> list["OrgRuntime"]:
        """Every runtime held here, one being rebuilt included."""
        return list(self._runtimes.values())

    async def _build(
        self, org_id: str, builder: Callable[[str], Awaitable[OrgRuntime]]
    ) -> OrgRuntime:
        """Run ``builder`` for ``org_id`` (its lock held by the caller), hidden from
        :meth:`runtimes` until it is built."""
        self._building.add(org_id)
        try:
            runtime = await builder(org_id)
            self._register(org_id, runtime)
            return runtime
        finally:
            self._building.discard(org_id)

    async def get_or_build(
        self, org_id: str, builder: Callable[[str], Awaitable[OrgRuntime]]
    ) -> OrgRuntime:
        # No lock-free fast path: a caller arriving while the org is built must wait for that
        # build rather than start a second one. Always taking the lock serializes against it; an
        # already-built entry is a cheap uncontended acquire, not a rebuild.
        async with self._lock_for(org_id):
            existing = self._runtimes.get(org_id)
            if existing is not None:
                return existing
            return await self._build(org_id, builder)

    async def rebuild(
        self, org_id: str, builder: Callable[[str], Awaitable[OrgRuntime]]
    ) -> OrgRuntime:
        """Run ``builder`` unconditionally, under the SAME per-org lock as ``get_or_build``.

        REQ-1322: provisioning must build an org's runtime even when one is already cached, but it
        may not do so concurrently with a request that lazily builds the same org. Both paths run
        the seeding DDL (``DROP VIEW IF EXISTS`` / ``CREATE VIEW``), and interleaving them loses the
        DROP — Postgres rejects the second CREATE with a duplicate ``pg_type`` key and provisioning
        fails with the org half-seeded. The lock is the whole point: build here, never at the call
        site.
        """
        async with self._lock_for(org_id):
            return await self._build(org_id, builder)


class ActiveOrgPool:  # REQ-1266
    """A tenant-control-plane handle that resolves to whichever org is bound *at the moment of use*.

    ``AppState.tenant_db`` is a property routed by the ``current_org`` ContextVar. Reading it once
    at wiring time — which is what passing ``state.tenant_db`` into a long-lived object does —
    freezes that reader to the default org's schema, so a member's ``user_role_assignments`` row in
    any other org is invisible no matter which org the request binds. Holding this handle instead
    defers the read to each call.

    Truthiness reports whether a tenant plane is bound at all, so callers gating on "is there a
    tenant control plane to read" keep working when there is none (single-org boot, unsecured).
    """

    __slots__ = ()

    def resolve(self) -> "Database | None":
        from provisa.api.app import state

        # REQ-1919: what it reads (user_role_assignments) is the org's model.
        return getattr(state, "model_db", None)

    def __bool__(self) -> bool:
        return self.resolve() is not None

    def _bound(self) -> "Database":
        db = self.resolve()
        if db is None:
            raise RuntimeError(
                "No tenant control plane is bound for the active org. The org runtime must be "
                "built (ensure_org_runtime) before its control plane is read."
            )
        return db

    @property
    def model(self) -> "ModelPlane | None":
        """The model plane of the store it resolves to (``Database.model``)."""
        return self._bound().model

    def acquire(self):
        return self._bound().acquire()


#: What else stops with a retired runtime, registered by the app (its push listeners land into
#: the runtime's engine, ``push_wiring.stop_runtime_listeners``): this module never imports the
#: app it serves.
retire_hooks: list[Callable[[OrgRuntime], None]] = []


class _RetiredEngine:
    """The federation engine of a runtime no longer served, until it is closed. It is closed once,
    by the background work its retirement starts or by the process's shutdown, whichever comes
    first; the other waits for a close in progress to end."""

    def __init__(self, runtime: OrgRuntime, pending: "set[_RetiredEngine]") -> None:
        self.runtime = runtime
        self._pending = pending
        self._lock = threading.Lock()
        pending.add(self)

    def close(self) -> None:
        with self._lock:
            federation = self.runtime.federation_engine
            if federation is None:
                return
            try:
                # An engine's close reaches its terminal through the routed state shims: they must
                # resolve this runtime, not the one registered in its place.
                with serving(self.runtime):
                    federation.close()
            finally:
                self.runtime.federation_engine = None
                self._pending.discard(self)


def _retire(
    runtime: OrgRuntime, *, served: Iterable[OrgRuntime], retired: set[_RetiredEngine]
) -> None:
    """A runtime no longer served stops its live-query engine and what ``retire_hooks`` stop with
    it (its push listeners): its polls and its landings are its org's, and a replaced runtime's
    subscribers end with it (the replacement starts its own).

    REQ-2006: the federation engine it holds is closed too (its own coordinator session, or an
    in-process DuckDB pinned to its own file, REQ-1992; the deployment org's runtime holds the
    shared one), unless a runtime still ``served`` holds the same one. Each build of such an org
    makes a new EngineRuntime, so one left open leaked its connection, its sources' pools and its
    file per rebuild, and a retired sandbox org kept its DuckDB file open after the org was gone.

    REQ-2149: it lets go of what would keep it in memory (:meth:`OrgRuntime.let_go`).

    REQ-1316: the engine is in ``retired`` until it is closed. The process's shutdown cancels the
    background work that closes it here, or refuses it, and closes what is left there itself."""
    from provisa.core.connection_loop import BackgroundShuttingDown, spawn_background

    if runtime.sources_watch is not None:
        runtime.sources_watch.retire(runtime)
    federation = runtime.federation_engine
    engine = None
    if federation is not None and all(rt.federation_engine is not federation for rt in served):
        engine = _RetiredEngine(runtime, retired)
    for hook in retire_hooks:
        hook(runtime)
    runtime.let_go()
    live, runtime.live_engine = runtime.live_engine, None
    try:
        if live is not None:
            spawn_background(live.stop(), name=f"live-engine-stop-{runtime.org_id}")
        if engine is not None:
            spawn_background(
                asyncio.to_thread(engine.close), name=f"federation-engine-close-{runtime.org_id}"
            )
    except BackgroundShuttingDown:
        # Not a failure to hide: the scheduler the live engine polls on has stopped by then, and
        # the engine stays in ``retired``, which the shutdown closes next (REQ-1316).
        log.info("runtime of org %s retired during shutdown, which closes it", runtime.org_id)
