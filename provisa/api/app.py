# Copyright (c) 2026 Kenneth Stott
# Canary: 8f8ec523-0921-4866-889d-9a3f38256e46
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""FastAPI app factory with startup hooks for config load and schema generation."""

# Requirements: REQ-012, REQ-016, REQ-057, REQ-086, REQ-133, REQ-135, REQ-147, REQ-158, REQ-159,
#               REQ-171, REQ-203, REQ-221, REQ-247, REQ-250, REQ-252, REQ-289, REQ-369, REQ-371,
#               REQ-510

from __future__ import annotations


import asyncio
import functools
import logging
import os
import sys
import threading
import time
import uuid
from collections.abc import Awaitable, Callable, Collection, Mapping, MutableMapping
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Response
from starlette.requests import HTTPConnection

from provisa.audit.writer import audit_records_kept, keep_audit_records
from provisa.api.engine_error_names import client_text
from provisa.federation.colocation import colocation_key
from provisa.federation.registry_view import read_registry
from provisa.core import model_change, model_epochs, registry_generation, source_indexes
from provisa.core import source_version
from provisa.core.source_indexes import SourceIndexes
from provisa.core.config_location import config_path_str
from provisa.core.connection_loop import (
    CrossLoopLock,
    LongLived,
    is_connection_loop,
    run_lifecycle_work,
)
from provisa.api.role_surface import LazySurface, RoleSurface
from provisa.api import build_after_answer, column_drift, rebuild_trace
from provisa.api import json_forms as _json_forms  # noqa: F401 -- applies its settings' changes
from provisa.api.data.endpoint import router as data_router
from provisa.api.data.redirect_file import router as redirect_file_router
from provisa.api.data.signal import router as signal_router
from provisa.api.data.redirect_unwrap import router as redirect_unwrap_router
from provisa.api.data.endpoint_dev import router as dev_router
from provisa.api.data.text_search_stream import router as text_search_stream_router
from provisa.api.data.endpoint_explain import router as explain_router
from provisa.api.data.endpoint_canvas import router as canvas_router
from provisa.api.data.endpoint_convert import router as convert_router
from provisa.api.data.endpoint_grpc_proxy import router as grpc_proxy_router
from provisa.api.data.sdl import router as sdl_router
from provisa.api._ontology_views import ONTOLOGY_TABLE_ALIAS
from provisa.api.app_loaders import (
    physical_table_map,
    _META_TABLE_ALIAS,
    _apply_server_and_engine_config,
    _build_and_register_schemas,
    _load_kept,
    _build_source_pools_and_enums,
    _populate_source_catalog_names,
    _init_ingest_engines,
    _init_meta_rls,
    _load_graphql_remote_sources_from_db,
    _load_grpc_remote_sources_from_db,
    _check_fakes,
    _load_masking_rules,
    _load_mv_and_views_config,
    _load_openapi_specs,
    _load_tracked_functions_and_webhooks,
    _process_kafka_sources,
    _deploy_approval_hook,
    _setup_approval_hook,
    hooked_tables,
)
from provisa.api.app_rebuild import (
    _finalize_rebuild_state,
    compile_model_metrics,
    lower_view_sql,
    _register_user_views_in_state,
    store_what_the_build_generates,
)
from provisa.api.app_schema_build import (
    _assert_domain_table_unique,
    _build_gql_object_columns,
    _filter_tables_by_schema_cfg,
    _inject_gql_required_args,
    _resolve_naming_config,
    _synthesize_column_metadata,
)
from provisa.api.app_startup import (
    _auto_register_graphql_demo,
    _fill_demo_context,
    _capture_config_boot_snapshot,
    _seed_sandbox_org,
    _start_background_tasks,
    _start_scheduler,
    _log_http_surfaces,
    _start_servers,
    _warmup_readiness,
)
from provisa.compiler.introspect import ColumnMetadata, introspect_tables
from provisa.compiler.naming import active_sql_convention, source_to_catalog
from provisa.compiler.rls import RLSContext
from provisa.compiler.sql_gen import CompilationContext
from sqlalchemy import select
from provisa.core.config_loader import (
    attach_store_sources,
    is_seeded,
    parse_store_raw,
    rebuild_from_config,
    seed_config,
    set_product_members,
    store_config,
    store_raw,
    parse_config_dict,
    read_config_with_includes,
)
from provisa.core.database import Database
from provisa.core import domain_policy, org_secrets, secrets_store
from provisa.executor import redirect as _redirect
from provisa.core.schema_org import (
    domains as _domains_t,
    naming_rules as _naming_rules_t,
    registered_tables as _registered_tables_t,
    roles as _roles_t,
)
from provisa.executor.pool import RemoteEntries, SourcePool
from provisa.api.org_runtime import (
    ActiveOrgPool,
    OrgRegistry,
    OrgRuntime,
    retire_hooks,
    runtime_key,
)
from provisa.core.runtime_gone import RuntimeNotBuilt, left_to_the_next_runtime
from provisa.core.request_context import (
    active_env,
    current_env,
    current_org,
    reset_current_env,
    require_current_org,
    reset_current_org,
    set_current_env,
    set_current_org,
)
from provisa.core.environments import PROD, org_schema
from provisa.compiler.mask_inject import MaskingRules
from provisa.cache.store import CacheStore, NoopCacheStore, RedisCacheStore
from provisa.api.admin.db_queries import (
    fetch_tables as _fetch_tables,
    fetch_relationships as _fetch_relationships,
)
from provisa.api.otel_setup import setup_otel as _setup_otel, shutdown_otel as _shutdown_otel
from provisa.gql.pgq.declared import DeclaredGraphs, declared_graph
from provisa.mv.registry import MVRegistry
from provisa.apq.cache import APQCache, NoopAPQCache
from provisa.api_source.models import ApiEndpoint as ApiEndpoint, ApiSource as ApiSource
from provisa.core.models import ProvisaConfig  # noqa: F401
from typing import TYPE_CHECKING, Any, NamedTuple, cast  # noqa: F401

if TYPE_CHECKING:
    from provisa.compiler.names_table import NamesTable
    from provisa.compiler.compiled_query_cache import CompiledQueryCache
    from provisa.cache.hot_tables import HotTableManager
    from provisa.core.tenant_context import TenantContextCache
    from provisa.kafka.window import KafkaTableConfig
    from provisa.core.models import Source
    from provisa.core.database import Connection
    from provisa.federation.registered_tables_cache import RegisteredTablesCache
    from provisa.federation.replica_address import ReplicaRoutes
    from sqlalchemy.engine import Engine
    import graphql

log = logging.getLogger(__name__)


#: The deployment's own attributes that a kept read rests on (provisa/core/model_epochs.py).
_DECIDES_A_PLAN = frozenset(
    {
        "admin_db",
        "auth_config",
        "auth_reconfig_generation",
        "engine_session_hints",
        "hot_manager",
        "multitenancy",
        "rate_limiter",
        "request_rates",
        "schema_boot_id",
        "schema_version",
        "security_high",
        "server_cfg",
        "server_limits",
    }
)


class AppState:
    """Shared application state populated at startup."""

    # Control plane handles (SQLAlchemy-backed), two independent engines:
    # ``tenant_db`` is the per-org/tenant control plane (schema-scoped);
    # ``admin_db`` is the global platform control plane (orgs/users/invites/
    # billing), backed by its own SQLAlchemy URI.
    admin_db: Database | None = None
    # REQ-1916/1922: the PLATFORM STATE STORE's handle (provisa/core/platform_state): over the
    # platform database, holding only the deployment's own operating state (the node list).
    platform_state_db: Database | None = None
    # REQ-1316: ONE tenant-plane Engine shared by every org runtime on a schema-capable
    # backend. Database.acquire() issues the org's search_path on each checkout, so orgs need
    # separate handles, never separate pools. A pool per org multiplies connections by tenant
    # count and exhausts the server's max_connections (Cloud SQL db-f1-micro caps at 25 — two
    # orgs at pool_size=5/overflow=5 already blow past it).
    tenant_engine: Any | None = None  # Engine; Any avoids the runtime import here
    # engine_conn / engine_conn_kwargs / federation_engine are routed PROPERTIES (REQ-1244):
    # they live on the per-org OrgRuntime and resolve through the current_org ContextVar, falling
    # through to the default-org (shared) runtime for every org without a dedicated engine.
    flight_client: Any | None = None  # pyarrow.flight.FlightClient
    # REQ-1518: on a deployment that provisions its engines the Zaychik proxy is a sidecar in the
    # shard's pod, so there is no single address to hold — one connection per shard, keyed by the
    # coordinator generation it was opened against. `flight_client` above is the OTHER deployments'
    # single proxy, which sits beside the control plane at a stable name.
    flight_clients: dict[str, tuple[int, Any]] = {}  # shard → (generation, ADBC connection)
    # runtime_sources is org-routed; see the property below.
    # schema_build_cache is org-routed; see the property below.
    schema_version: int = (
        0  # bumped on every _rebuild_schemas; used by clients for cache invalidation
    )
    # random UUID set at startup, through schema_boot_id: names this start of the process alone
    # (GET /data/schema-version, REQ-537); what is kept of a request is keyed by schema_boot_id
    boot_id: str = ""
    # The DEPLOYMENT's default response TTL (cache.default_ttl in the config file). An org may
    # narrow it; the routed `response_cache_default_ttl` property below resolves the org's value
    # over this one. Assigned by _load_and_build, never read directly by the query path.
    deployment_cache_default_ttl: int = 300
    _mv_refresh_task: LongLived | None = None
    _grpc_server: Any | None = None
    # The names in system_health.HTTP_SURFACES mounted on the app; set when it starts.
    http_surfaces: Collection[str] = frozenset()
    _flight_server: Any | None = None  # ProvisaFlightServer
    _flight_relay: Any | None = None  # FlightRelay: the advertised Flight port (REQ-1900)
    # The other listeners this app starts and, at shutdown, stops (what an app starts, it stops).
    _pgwire_server: Any | None = None  # ProvisaServer
    _minted_pgwire_server: Any | None = None  # ProvisaServer: minted tokens only (REQ-2226)
    _bolt_listener: Any | None = None  # BoltListener
    _airport_server: Any | None = None  # ProvisaAirportServer
    _airport_relay: Any | None = None  # FlightRelay: the advertised airport port (REQ-1900)
    _http_listener: Any | None = None  # WorkerHttpListener: this worker's own HTTP socket
    # mv_registry, view_sql_map, bitemporal_view_reads, table_cache and what each org's build records
    # about its sources and tables (kafka_*, *_approval_hooks, pg_enum_types, the remote sources'
    # registrations, ingest_*, websocket/rss/cdc sources, pg_notify_tables, table_watermarks) are
    # org-routed; see the properties below.
    auth_config: dict | None = None  # auth section from provisa.yaml
    # Bumped every time _load_and_build resolves auth_config. The lazily-resolving AuthMiddleware
    # (config_resolver path) caches its provider on first request; comparing this generation lets it
    # re-resolve when auth is (re)configured at runtime — e.g. the setup wizard or a PROVISA_IDP boot
    # deferral turns an unsecured server into a firebase one without a process restart (REQ-1267).
    auth_reconfig_generation: int = 0
    auth_middleware_active: bool = False  # True only when wire_auth installed AuthMiddleware
    redis_url: str | None = None  # resolved Redis URL (REDIS_URL env or cache.redis_url)
    rate_limiter: Any | None = None  # REQ-369-371: Redis-backed RateLimiter (None until startup)
    # REQ-369, REQ-2404: each role's requests a second, counted in memory (None until startup).
    request_rates: Any | None = None
    _request_rates_task: LongLived | None = None  # REQ-2404: their save to the shared store
    # REQ-1905: server-wide Arrow Flight concurrency ceiling — protects pgwire/Bolt/gRPC/GraphQL
    # (which share the asyncio default executor with Flight) from being starved by a burst of
    # long-running Flight scans. Distinct from max_flight_streams (REQ-369, per-role fairness
    # among Flight callers only). Computed once at startup; see build_rate_limiter call site.
    flight_global_cap: int | None = None
    hot_manager: HotTableManager | None = None
    _hot_refresh_task: LongLived | None = None
    _replica_hot_task: LongLived | None = None  # REQ-826: the Hot promotion evaluation
    _temp_keeper_task: LongLived | None = None  # REQ-1926: the keeper of sessions' temp tables
    _replica_facts_task: LongLived | None = None  # REQ-2404: re-reads replica records
    _graph_session_task: LongLived | None = None  # REQ-2176: the sweep of graph sessions
    _resume_watch_task: LongLived | None = None  # REQ-2006: reconnects after a VM resume
    _term_scan_task: LongLived | None = None  # REQ-2179: the watch over document scans
    # Readiness (REQ /ready): False until the boot warmup probe has primed the lazy per-request paths
    # (materialize-store attach + a warm engine terminal). /ready returns 503 while this is False so a
    # launcher/orchestrator holds traffic — and the browser open — until the first interaction is warm.
    is_warm: bool = False
    _warmup_task: LongLived | None = None
    apq_cache: APQCache = NoopAPQCache()  # Phase AN: Automatic Persisted Queries
    apq_ttl: int = 86400  # REQ-289: APQ cache TTL (apq.ttl config / PROVISA_APQ_TTL env)
    hostname: str = "localhost"  # publicly reachable hostname (PROVISA_HOSTNAME)
    engine_session_hints: dict[
        str, str
    ] = {}  # FTE session properties injected into every the engine query
    server_cfg: dict = {}  # raw server section from provisa.yaml
    server_limits: dict = {}  # resolved query/request limits (from config + env overrides)
    security_high: bool = (
        False  # REQ-693: high-security mode (pgwire off, data endpoints KMS-gated)
    )
    # REQ-885: deny-by-default egress allow-list for hosted http/grpc UDFs. host or host:port
    # entries; empty ⇒ all external egress denied (loopback/Provisa pgwire is always allowed).
    udf_egress_allowlist: list[str] = []
    _org_id: str = "default"  # REQ-697: org schema scope (ORG_ID env var); see the org_id property
    _scheduler: Any | None = None  # APScheduler instance for scheduled queries
    _scheduler_holder: Any | None = None  # SchedulerHolder: one worker runs the jobs (REQ-1900)
    # SchedulerHolder: one worker of this node's region runs its region's jobs (REQ-1922); the
    # deployment's own holder when the platform declares no regions.
    _region_holder: Any | None = None
    otel_compact_cron: str = "* * * * *"  # cron for Parquet→Iceberg compaction
    otel_compact_batch_size: int = 1000  # rows per INSERT batch during compaction
    otel_compact_file_chunk: int = 50  # Parquet files processed per compaction chunk
    otel_compact_max_files_per_run: int = 500  # per-signal file budget for one compaction run
    otel_s3_endpoint: str = "http://minio:9000"  # MinIO/S3 endpoint for compaction
    multitenancy: bool = False
    tenant_context_cache: TenantContextCache | None = None
    # REQ-1919: the configuration the process runs — the file's settings, with every model
    # section read from the default org's model store (config_loader.store_config).
    config: Any = None
    # REQ-1919: the deployment's configuration file as it was read at startup, as written (its
    # settings are ``config``'s) and parsed (``seed_config``, what a new demo org is seeded from).
    raw_config: dict | None = None
    seed_config: Any = None
    # Live config export/diff/patch is opt-in (REQ-164) — coherent only where the generated/normalized
    # config is canonical (the demo), not a hand-authored file. Gates the boot snapshot + endpoints.
    config_live_export: bool = False
    # Normalized config generated ONCE at end of boot — after all runtime auto-derivation (FK tracking,
    # graphql-remote registration). The admin config-diff uses it as the baseline so it shows only
    # changes made SINCE startup, not derived entities that were never in the file (REQ-164).
    config_boot_snapshot: str | None = None
    otel_snapshot_retention_hours: int | None = None  # Iceberg snapshot expiry hours

    def __setattr__(self, name: str, value: object) -> None:  # object-ok: any attribute's value
        object.__setattr__(self, name, value)
        if name in _DECIDES_A_PLAN:  # REQ-2404; an org's own are its runtime's to say
            model_epochs.moved()

    def __init__(self) -> None:
        # REQ-1266: per-request multi-org data plane. The routed maps below (source
        # pools, roles, compiled schemas/contexts, catalog names, masking, …) live on
        # a per-org OrgRuntime; the properties resolve the runtime of the org the work is bound
        # to and refuse unbound work. The deployment org's runtime is registered here so startup,
        # which binds that org once its id is resolved, has a target to build.
        self.org_registry = OrgRegistry()
        # One shared engine however many threads' first use of it coincides (REQ-1316): a second,
        # built beside it and replaced, would keep whatever its user opened on it.
        self._shared_engine_lock = threading.Lock()
        deployment = OrgRuntime(org_id=self.org_id)
        self.org_registry.set(self.org_id, deployment)
        # The deployment-wide stores below are held on the deployment org's runtime and written
        # there directly: nothing is bound yet, and the routed setters serve bound work only.
        # The deployment's response cache, until startup builds the configured one (REQ-829).
        deployment.response_cache_store = NoopCacheStore()
        # REQ-1909: every AppState is born with its live-read permit store — embedded (per process)
        # until startup rebinds it to the deployment's Redis once redis_url is resolved.
        from provisa.federation.live_concurrency import LivePermitStore

        self.live_permit_store = LivePermitStore(None)
        # REQ-826: and with its Hot-count store, rebound to the deployment's Redis the same way.
        from provisa.federation.replica_hot import HotCounts

        deployment.hot_counts = HotCounts(None)
        # REQ-1244: the SHARED engine every org without a dedicated binding resolves to is built
        # on its first use (_shared_engine_runtime), not here: ``state = AppState()`` runs at
        # import, and an import reads no configuration (REQ-2269: the engine is chosen by the
        # config file the platform-config provider reads, registered at import).

    # --- Per-request org routing (REQ-1266) -----------------------------------
    @property
    def org_id(self) -> str:
        return self._org_id

    @org_id.setter
    def org_id(self, value: str) -> None:
        """Re-point the boot org, moving the default-org runtime with it.

        REQ-1266: ``__init__`` registers the default runtime under the compile-time id, but the
        real id only arrives once ``_init_control_planes`` reads the control-plane config. The
        runtime has to follow, because every build-time write below resolves through it — leaving
        it keyed by the old id strands the writes and the boot fails on the missing runtime."""
        old = self._org_id
        self._org_id = value
        if value == old:
            return
        rt = self.org_registry.get(old)
        if rt is not None:
            # The runtime says which org it serves: whoever binds a request context from it (the
            # config watcher's reloads, the Hot promotion evaluation) must bind THIS id, the one
            # requests bind and the one it is registered under — not the compile-time one.
            rt.org_id = value
            self.org_registry.rename(old, value)

    def _active_runtime(self) -> OrgRuntime:
        """The OrgRuntime for the org AND environment the current work is bound to.

        REQ-1266: every org is served by its own runtime and by no other. There is no default:
        work with no org bound is refused, and work bound to an org whose runtime is not built in
        this process (never yet, or dropped by an engine wake or an org deletion while a job for
        it kept running) is refused by name -- the entrypoint or job binds its org and builds the
        runtime first (ensure_org_runtime). Answering either from the deployment org's runtime
        would serve that org's roles, model and data to work that is not its own.

        REQ-1488/REQ-1529: the environment is part of the identity of a runtime, not a variation
        within one. A branch holds a separate copy of the model in a separate schema and reaches
        its sources through connections of its own, so serving it from its base's
        runtime would hand it the base's pools and compiled schemas. ``runtime_key`` keys prod on
        the bare org id, so an org that never created an environment resolves exactly as before."""
        org_id = require_current_org()
        env = current_env.get()
        rt = self.org_registry.get(runtime_key(org_id, env))
        if rt is None:
            if env is not None and env != PROD:
                raise RuntimeNotBuilt(
                    org_id,
                    env,
                    f"no runtime built for environment {env!r} of org {org_id!r}; "
                    "ensure_org_runtime must build it before the environment is bound",
                )
            raise RuntimeNotBuilt(
                org_id,
                None,
                f"no runtime built for org {org_id!r}; ensure_org_runtime must build it "
                "before work is bound to the org",
            )
        return rt

    def _default_runtime(self) -> OrgRuntime:
        rt = self.org_registry.get(self.org_id)
        assert rt is not None, "default-org runtime missing — AppState not initialized"
        return rt

    def _shared_engine_runtime(self) -> OrgRuntime:
        """The deployment org's runtime, holding the SHARED engine (REQ-1244).

        Mandatory terminal-execution binding (REQ-825, REQ-840): the query path always routes
        through an engine; there is no unbound state and no per-call-site fallback. The shared
        engine is built here, on its first use, from the configuration (``build_engine``:
        $PROVISA_ENGINE, then the config file's ``federation_engine``, REQ-2269), so importing
        the application reads none. A region deployment binds the boot org's engine itself
        (_bind_boot_engine) before anything uses it. The runtime reads ``engine_conn`` lazily at
        execute time, so building before the connection exists is correct."""
        rt = self._default_runtime()
        if rt.federation_engine is None:
            from provisa.federation.engine import build_engine
            from provisa.federation.runtime import EngineRuntime

            with self._shared_engine_lock:
                if rt.federation_engine is None:
                    rt.federation_engine = EngineRuntime(build_engine(), self)
        return rt

    @property
    def shared_federation_engine(self) -> Any:
        """REQ-1243/REQ-1244: the deployment's SHARED engine -- the pooled lane every org without
        a dedicated one runs on, held on the deployment org's runtime. Named explicitly for the
        deployment-level work that serves no org (writing the engine's config at app creation)."""
        return self._shared_engine_runtime().federation_engine

    @property
    def platform_model_db(self) -> Database | None:
        """REQ-1297/REQ-1327: the model store the platform plane's roles are read from -- the
        deployment org's, where the platform grants live. Named explicitly for a request that acts
        in no org (a signed-in user with no membership yet); an org-bound request reads its own."""
        return self._default_runtime().model_db

    @property
    def platform_roles(self) -> dict[str, dict]:
        """REQ-1327/REQ-1337: the role definitions a caller's PLATFORM rights (cross_org) are read
        from before any org is bound -- the deployment org's, where the platform grants live. Named
        explicitly rather than routed: the org the caller acts in is what these rights decide."""
        return self._default_runtime().roles

    def _engine_runtime(self) -> OrgRuntime:
        """The runtime OWNING the engine terminal for the current context (REQ-1244): the active
        org's runtime when it carries a dedicated federation engine (orgs.isolated_engine), else
        the default-org runtime holding the shared engine — the pooled lane every org starts on
        (REQ-1243)."""
        rt = self._active_runtime()
        if rt.federation_engine is not None:
            return rt
        return self._shared_engine_runtime()

    @property
    def federation_engine(self) -> Any:
        return self._engine_runtime().federation_engine

    @federation_engine.setter
    def federation_engine(self, value: Any) -> None:
        rt = self._active_runtime()
        target = rt if rt.isolated_engine else self._default_runtime()
        target.federation_engine = value

    @property
    def engine_conn(self) -> Any:
        return self._engine_runtime().engine_conn

    @engine_conn.setter
    def engine_conn(self, value: Any) -> None:
        self._engine_runtime().engine_conn = value

    @property
    def engine_conn_kwargs(self) -> dict:
        return self._engine_runtime().engine_conn_kwargs

    @engine_conn_kwargs.setter
    def engine_conn_kwargs(self, value: dict) -> None:
        self._engine_runtime().engine_conn_kwargs = value

    @property
    def active_org_id(self) -> str:
        """The org id the current work is bound to; refused when none is bound (REQ-1266)."""
        return require_current_org()

    @property
    def active_org_tier(self) -> str | None:
        """REQ-2284: the active org's tier (None: no tier set), which names its Trino resource
        group. Refused for a runtime whose tier was never read from the platform registry."""
        rt = self._active_runtime()
        if not rt.tier_read:
            raise RuntimeError(
                f"the tier of org {rt.org_id!r} was not read when its runtime was built"
            )
        return rt.tier

    @property
    def active_isolated_org(self) -> str | None:
        """The active org's id IF that org runs a dedicated federation engine, else ``None`` —
        the seam engine lifecycle code (trino_lifecycle.provision) uses to resolve the dedicated
        coordinator endpoint without knowing about org routing."""
        rt = self._active_runtime()
        return rt.org_id if rt.isolated_engine else None

    @property
    def active_engine_endpoint(self) -> tuple[str, int] | None:
        """REQ-1412: the coordinator endpoint the active org OPERATES ITSELF (external engine), or
        ``None`` when the endpoint is the deployment's to resolve (shared or SaaS-dedicated)."""
        return self._active_runtime().engine_endpoint

    @property
    def active_engine_url(self) -> str | None:
        """REQ-1418: the DSN of the engine the active org OPERATES ITSELF, or ``None`` when the
        engine URL is the deployment's to resolve. ``configured_engine_url`` prefers this, which is
        what lets one org run on Databricks while the deployment runs Trino.

        Reads the registry directly rather than through ``_active_runtime`` because this is the one
        shim the engine layer calls from inside ``build_engine`` — which runs at startup, BEFORE the
        default org's runtime is registered, and in processes that never build one (desktop,
        tooling). An unregistered runtime means no org has claimed an engine of its own; that is the
        answer, not a value gone missing."""
        bound = current_org.get()
        if bound is None:
            return None
        rt = self.org_registry.get(bound)
        return rt.engine_url if rt is not None else None

    @property
    def tenant_db(self) -> Database | None:
        """The acting org's STATE store (this region's operating state) — REQ-1920/1922."""
        return self._active_runtime().tenant_db

    @property
    def foreign_regions(self) -> dict[str, Any]:
        """The active org's other regions (REQ-1922; ``OrgRuntime.foreign_regions``)."""
        return self._active_runtime().foreign_regions

    @property
    def record_db(self) -> Database | None:
        """The acting org's RECORD in this region (query_audit_log, sla_breach_log) — REQ-1922."""
        return self._active_runtime().record_db

    @record_db.setter
    def record_db(self, value: Database | None) -> None:
        self._active_runtime().record_db = value

    @property
    def model_db(self) -> Database | None:
        """The acting org's MODEL store (its model, shared across its regions) — REQ-1919."""
        return self._active_runtime().model_db

    @model_db.setter
    def model_db(self, value: Database | None) -> None:
        self._active_runtime().model_db = value

    @tenant_db.setter
    def tenant_db(self, value: Database | None) -> None:
        self._active_runtime().tenant_db = value

    @property
    def source_pools(self) -> SourcePool:
        return self._active_runtime().source_pools

    @source_pools.setter
    def source_pools(self, value: SourcePool) -> None:
        self._active_runtime().source_pools = value

    @property
    def runtime_sources(self) -> dict[str, dict]:
        """The active runtime's full source-row map, as _rebuild_schemas published it.

        REQ-1488/REQ-1529: routed rather than process-global because a branch's rows are not its
        base's — the connection values on them are whatever the branch's bindings resolved to, and
        a shared map would hand the last runtime that rebuilt its sources to every other one.
        """
        return self._active_runtime().runtime_sources

    @runtime_sources.setter
    def runtime_sources(self, value: dict[str, dict]) -> None:
        self._active_runtime().runtime_sources = value

    @property
    def source_binding_env(self) -> dict[str, str]:
        """source_id → the environment, for each source whose connection was given in it (REQ-1529,
        REQ-1942): a connection copied from the parent is not one, so a Direct mutation never
        writes through it to the parent's data. Whether the writer may write is their roles'
        answer, not this map's (REQ-1539). Empty for prod.
        """
        return self._active_runtime().source_binding_env

    @source_binding_env.setter
    def source_binding_env(self, value: dict[str, str]) -> None:
        self._active_runtime().source_binding_env = value

    @property
    def tracked_functions(self) -> dict[str, dict]:
        """The active environment's commands, by the names every surface calls them by."""
        return self._active_runtime().tracked_functions

    @tracked_functions.setter
    def tracked_functions(self, value: dict[str, dict]) -> None:
        self._active_runtime().tracked_functions = value

    @property
    def column_transforms(self) -> dict[str, dict]:
        """The active environment's column transforms, by name (REQ-2131)."""
        return self._active_runtime().column_transforms

    @column_transforms.setter
    def column_transforms(self, value: dict[str, dict]) -> None:
        self._active_runtime().column_transforms = value

    @property
    def dbt_model_tables(self) -> dict[tuple[str, str, str], tuple[str, str]]:
        """REQ-2228: each dbt model of the active org, by where it is built."""
        return self._active_runtime().dbt_model_tables

    @dbt_model_tables.setter
    def dbt_model_tables(self, value: dict[tuple[str, str, str], tuple[str, str]]) -> None:
        self._active_runtime().dbt_model_tables = value

    @property
    def tracked_webhooks(self) -> dict[str, dict]:
        """The active environment's webhooks, by the names every surface calls them by."""
        return self._active_runtime().tracked_webhooks

    @tracked_webhooks.setter
    def tracked_webhooks(self, value: dict[str, dict]) -> None:
        self._active_runtime().tracked_webhooks = value

    @property
    def undefined_commands(self) -> dict[str, str]:
        """Command name -> why it is not defined in the active environment (REQ-1942)."""
        return self._active_runtime().undefined_commands

    @undefined_commands.setter
    def undefined_commands(self, value: dict[str, str]) -> None:
        self._active_runtime().undefined_commands = value

    @property
    def source_types(self) -> dict[str, str]:
        return self._active_runtime().source_types

    @source_types.setter
    def source_types(self, value: dict[str, str]) -> None:
        self._active_runtime().source_types = value

    @property
    def source_dialects(self) -> dict[str, str]:
        return self._active_runtime().source_dialects

    @source_dialects.setter
    def source_dialects(self, value: dict[str, str]) -> None:
        self._active_runtime().source_dialects = value

    @property
    def source_dsns(self) -> dict[str, str]:
        return self._active_runtime().source_dsns

    @source_dsns.setter
    def source_dsns(self, value: dict[str, str]) -> None:
        self._active_runtime().source_dsns = value

    @property
    def kafka_windows(self) -> dict[str, str]:
        """Kafka source id → its default window (e.g. "1h")."""
        return self._active_runtime().kafka_windows

    @kafka_windows.setter
    def kafka_windows(self, value: dict[str, str]) -> None:
        self._active_runtime().kafka_windows = value

    @property
    def kafka_bootstrap(self) -> dict[str, str]:
        """Kafka source id → its brokers, secrets resolved (REQ-812)."""
        return self._active_runtime().kafka_bootstrap

    @kafka_bootstrap.setter
    def kafka_bootstrap(self, value: dict[str, str]) -> None:
        self._active_runtime().kafka_bootstrap = value

    @property
    def kafka_declared(self) -> dict[str, dict]:
        """Kafka source id → its entry as declared (REQ-147)."""
        return self._active_runtime().kafka_declared

    @kafka_declared.setter
    def kafka_declared(self, value: dict[str, dict]) -> None:
        self._active_runtime().kafka_declared = value

    @property
    def kafka_table_configs(self) -> dict[str, KafkaTableConfig]:
        """Table name → its Kafka table config."""
        return self._active_runtime().kafka_table_configs

    @kafka_table_configs.setter
    def kafka_table_configs(self, value: dict[str, KafkaTableConfig]) -> None:
        self._active_runtime().kafka_table_configs = value

    @property
    def kafka_table_physical(self) -> dict[tuple[str, str], str]:
        """Virtual GraphQL table → the engine's physical table (Kafka sources)."""
        return self._active_runtime().kafka_table_physical

    @kafka_table_physical.setter
    def kafka_table_physical(self, value: dict[tuple[str, str], str]) -> None:
        self._active_runtime().kafka_table_physical = value

    @property
    def schema_boot_id(self) -> str:
        """What the key of a kept decision names beside ``schema_version``: this process's start
        and the governed model this work reads. A request a rebuild overtakes still reads the
        model it began on (``governed_model.governed_on``), so what it keeps is kept as that
        model's, never as the one's in force by then."""
        return self.model_id(self._active_runtime())

    @schema_boot_id.setter
    def schema_boot_id(self, value: str) -> None:
        self.boot_id = value

    def model_id(self, runtime: OrgRuntime) -> str:
        """``schema_boot_id`` of ``runtime``, the bound org's, already resolved."""
        return f"{self.boot_id}.{runtime.model.serial}"

    @property
    def approval_hook(self) -> Any | None:
        """REQ-247: the ApprovalHook of the bound org's model (None = disabled)."""
        return self._active_runtime().approval_hook

    @approval_hook.setter
    def approval_hook(self, value: Any | None) -> None:
        self._active_runtime().approval_hook = value

    @property
    def approval_hook_config(self) -> Any | None:
        """REQ-247: the ApprovalHookConfig ``approval_hook`` was made from."""
        return self._active_runtime().approval_hook_config

    @approval_hook_config.setter
    def approval_hook_config(self, value: Any | None) -> None:
        self._active_runtime().approval_hook_config = value

    @property
    def table_approval_hooks(self) -> dict[str, bool]:
        """REQ-247: table id → its approval-hook flag."""
        return self._active_runtime().table_approval_hooks

    @table_approval_hooks.setter
    def table_approval_hooks(self, value: dict[str, bool]) -> None:
        self._active_runtime().table_approval_hooks = value

    @property
    def source_approval_hooks(self) -> dict[str, bool]:
        """REQ-247: source id → its approval-hook flag."""
        return self._active_runtime().source_approval_hooks

    @source_approval_hooks.setter
    def source_approval_hooks(self, value: dict[str, bool]) -> None:
        self._active_runtime().source_approval_hooks = value

    @property
    def pg_enum_types(self) -> dict:
        """REQ-221: PostgreSQL enum name → its GraphQLEnumType."""
        return self._active_runtime().pg_enum_types

    @pg_enum_types.setter
    def pg_enum_types(self, value: dict) -> None:
        self._active_runtime().pg_enum_types = value

    @property
    def source_indexes(self) -> SourceIndexes:
        """REQ-2404: what is known of the indexes of this org's tables."""
        return self._active_runtime().source_indexes

    @property
    def pg_source_enums(self) -> dict:
        """REQ-2171: (schema, name) → the PostgreSQL enum a source declares."""
        return self._active_runtime().pg_source_enums

    @pg_source_enums.setter
    def pg_source_enums(self, value: dict) -> None:
        self._active_runtime().pg_source_enums = value

    @property
    def graphql_remote_sources(self) -> RemoteEntries:
        """Source id → its GraphQL remote registration."""
        return self._active_runtime().graphql_remote_sources

    @graphql_remote_sources.setter
    def graphql_remote_sources(self, value: RemoteEntries) -> None:
        self._active_runtime().graphql_remote_sources = value

    @property
    def openapi_specs(self) -> RemoteEntries:
        """Source id → its OpenAPI spec registration."""
        return self._active_runtime().openapi_specs

    @openapi_specs.setter
    def openapi_specs(self, value: RemoteEntries) -> None:
        self._active_runtime().openapi_specs = value

    @property
    def grpc_remote_sources(self) -> RemoteEntries:
        """Source id → its gRPC remote registration."""
        return self._active_runtime().grpc_remote_sources

    @grpc_remote_sources.setter
    def grpc_remote_sources(self, value: RemoteEntries) -> None:
        self._active_runtime().grpc_remote_sources = value

    @property
    def ingest_engines(self) -> dict[str, Engine]:
        """Ingest source id → its engine."""
        return self._active_runtime().ingest_engines

    @ingest_engines.setter
    def ingest_engines(self, value: dict[str, Engine]) -> None:
        self._active_runtime().ingest_engines = value

    @property
    def ingest_tables(self) -> dict[str, dict[str, list[dict]]]:
        """Ingest source id → {table name → column definitions}."""
        return self._active_runtime().ingest_tables

    @ingest_tables.setter
    def ingest_tables(self, value: dict[str, dict[str, list[dict]]]) -> None:
        self._active_runtime().ingest_tables = value

    @property
    def websocket_sources(self) -> dict[str, Source]:
        """WebSocket source id → its source."""
        return self._active_runtime().websocket_sources

    @websocket_sources.setter
    def websocket_sources(self, value: dict[str, Source]) -> None:
        self._active_runtime().websocket_sources = value

    @property
    def rss_sources(self) -> dict[str, Source]:
        """RSS/Atom source id → its source."""
        return self._active_runtime().rss_sources

    @rss_sources.setter
    def rss_sources(self, value: dict[str, Source]) -> None:
        self._active_runtime().rss_sources = value

    @property
    def cdc_sources(self) -> dict[str, Source]:
        """REQ-824: source id → its source, for those with source-level CDC."""
        return self._active_runtime().cdc_sources

    @cdc_sources.setter
    def cdc_sources(self, value: dict[str, Source]) -> None:
        self._active_runtime().cdc_sources = value

    @property
    def pg_notify_tables(self) -> set[str]:
        """Table names with pg_notify triggers installed."""
        return self._active_runtime().pg_notify_tables

    @pg_notify_tables.setter
    def pg_notify_tables(self, value: set[str]) -> None:
        self._active_runtime().pg_notify_tables = value

    @property
    def table_watermarks(self) -> dict[str, str]:
        """Table name → its watermark column (polling fallback)."""
        return self._active_runtime().table_watermarks

    @table_watermarks.setter
    def table_watermarks(self, value: dict[str, str]) -> None:
        self._active_runtime().table_watermarks = value

    @property
    def mv_registry(self) -> MVRegistry:
        return self._active_runtime().mv_registry

    @mv_registry.setter
    def mv_registry(self, value: MVRegistry) -> None:
        self._active_runtime().mv_registry = value

    @property
    def view_sql_map(self) -> dict[str, str]:
        """View table name → SQL, for inline expansion (REQ-135)."""
        return self._active_runtime().view_sql_map

    @view_sql_map.setter
    def view_sql_map(self, value: dict[str, str]) -> None:
        self._active_runtime().view_sql_map = value

    @property
    def class_tables(self) -> dict[str, dict]:
        """The ontology schema's Class tables by name (REQ-2163)."""
        return self._active_runtime().class_tables

    @class_tables.setter
    def class_tables(self, value: dict[str, dict]) -> None:
        self._active_runtime().class_tables = value

    @property
    def refused_classes(self) -> dict[int, str]:
        """Each Class term the build could not offer as a table, with why (REQ-2163)."""
        return self._active_runtime().refused_classes

    @refused_classes.setter
    def refused_classes(self, value: dict[int, str]) -> None:
        self._active_runtime().refused_classes = value

    @property
    def class_bodies(self) -> dict:
        """Each Class table's lowered body per reader's visibility of its tables (REQ-2163)."""
        return self._active_runtime().class_bodies

    @class_bodies.setter
    def class_bodies(self, value: dict) -> None:
        self._active_runtime().class_bodies = value

    @property
    def bitemporal_view_reads(self) -> dict:
        """REQ-1163: bitemporal materialized views → (physical mv target ref, spec), so a reference
        read at a time (its own as_of / as_recorded, or the session's) is read as of that time
        from its append log."""
        return self._active_runtime().bitemporal_view_reads

    @bitemporal_view_reads.setter
    def bitemporal_view_reads(self, value: dict) -> None:
        self._active_runtime().bitemporal_view_reads = value

    @property
    def stored_view_reads(self) -> set[str]:
        """REQ-2131: the views read only from their stored tables (each applies a column
        transform, whose outputs are computed when the view is built)."""
        return self._active_runtime().stored_view_reads

    @stored_view_reads.setter
    def stored_view_reads(self, value: set[str]) -> None:
        self._active_runtime().stored_view_reads = value

    @property
    def owned_view_reads(self) -> set[str]:
        """REQ-2282: the stored views a domain owns (its library documents and sections), read as
        tables of the domain: no rule of what they are built from is carried to a reader."""
        return self._active_runtime().owned_view_reads

    @owned_view_reads.setter
    def owned_view_reads(self, value: set[str]) -> None:
        self._active_runtime().owned_view_reads = value

    @property
    def own_rules_views(self) -> set[str]:
        """REQ-1922: the views declared materialized, each judged by its own rules alone."""
        return self._active_runtime().own_rules_views

    @own_rules_views.setter
    def own_rules_views(self, value: set[str]) -> None:
        self._active_runtime().own_rules_views = value

    @property
    def view_registration_failure(self) -> Exception | None:
        """Why the last build's view registration registered nothing, or None when it ran."""
        return self._active_runtime().view_registration_failure

    @view_registration_failure.setter
    def view_registration_failure(self, value: Exception | None) -> None:
        self._active_runtime().view_registration_failure = value

    @property
    def table_cache(self) -> dict[int, int | None]:
        """Table id → its response-cache TTL."""
        return self._active_runtime().table_cache

    @table_cache.setter
    def table_cache(self, value: dict[int, int | None]) -> None:
        self._active_runtime().table_cache = value

    @property
    def source_catalogs(self) -> dict[str, str]:
        return self._active_runtime().source_catalogs

    @source_catalogs.setter
    def source_catalogs(self, value: dict[str, str]) -> None:
        self._active_runtime().source_catalogs = value

    def catalog_for(self, source_id: str) -> str:
        """Physical engine catalog name for ``source_id`` under the current request's org
        (REQ-1266). Consults the ContextVar-selected runtime's ``source_catalogs`` — the
        only correct source of the org-prefixed name. Raises when the source is unknown to
        the active org: a bare ``source_to_catalog`` fallback here would silently resolve to
        the DEFAULT org's physical catalog (cross-org data leak), so there is no fallback."""
        catalogs = self._active_runtime().source_catalogs
        catalog = catalogs.get(source_id)
        if catalog is None:
            raise KeyError(
                f"source {source_id!r} has no catalog in org "
                f"{require_current_org()!r} — source not registered for this org"
            )
        return catalog

    @property
    def source_cache(self) -> dict[str, dict]:
        return self._active_runtime().source_cache

    @source_cache.setter
    def source_cache(self, value: dict[str, dict]) -> None:
        self._active_runtime().source_cache = value

    @property
    def source_allowed_domains(self) -> dict[str, list[str]]:
        return self._active_runtime().source_allowed_domains

    @source_allowed_domains.setter
    def source_allowed_domains(self, value: dict[str, list[str]]) -> None:
        self._active_runtime().source_allowed_domains = value

    @property
    def source_federation_hints(self) -> dict[str, dict[str, str]]:
        return self._active_runtime().source_federation_hints

    @source_federation_hints.setter
    def source_federation_hints(self, value: dict[str, dict[str, str]]) -> None:
        self._active_runtime().source_federation_hints = value

    @property
    def ephemeral(self) -> bool:
        """REQ-1621: whether the environment being served has an expiry. Read-only — it is decided
        when the runtime is built (``env_registry.expires_at``) and no request may change it."""
        return self._active_runtime().ephemeral

    @property
    def live_engine(self) -> Any:
        """REQ-1266: the bound org's live-query engine (OrgRuntime.live_engine)."""
        return self._active_runtime().live_engine

    @live_engine.setter
    def live_engine(self, value: Any) -> None:
        self._active_runtime().live_engine = value

    @property
    def roles(self) -> dict[str, dict]:
        return self._active_runtime().roles

    @roles.setter
    def roles(self, value: dict[str, dict]) -> None:
        self._active_runtime().roles = value

    @property
    def user_attributes(self) -> dict[str, dict[str, str]]:
        """user id -> the attributes the org records for them (REQ-1382)."""
        return self._active_runtime().user_attributes

    @user_attributes.setter
    def user_attributes(self, value: dict[str, dict[str, str]]) -> None:
        self._active_runtime().user_attributes = value

    @property
    def held_entitlements(self) -> dict[str, Any]:
        """user id -> the entitlement lists Provisa holds for them (REQ-2219)."""
        return self._active_runtime().held_entitlements

    @held_entitlements.setter
    def held_entitlements(self, value: dict[str, Any]) -> None:
        self._active_runtime().held_entitlements = value

    @property
    def role_owner_rows(self) -> dict[str, Any]:
        """role id -> the rows an Owner or Steward field wrote on the role (REQ-2219)."""
        return self._active_runtime().role_owner_rows

    @role_owner_rows.setter
    def role_owner_rows(self, value: dict[str, Any]) -> None:
        self._active_runtime().role_owner_rows = value

    @property
    def idp_entitlements(self) -> dict[str, Any]:
        """user id -> the lists their identity provider last sent (REQ-2219)."""
        return self._active_runtime().idp_entitlements

    @idp_entitlements.setter
    def idp_entitlements(self, value: dict[str, Any]) -> None:
        self._active_runtime().idp_entitlements = value

    @property
    def data_product_refs(self) -> tuple[tuple[str, str], ...]:
        """(data product id, domain id) of every product, for entitlement lists (REQ-2219)."""
        return self._active_runtime().data_product_refs

    @data_product_refs.setter
    def data_product_refs(self, value: tuple[tuple[str, str], ...]) -> None:
        self._active_runtime().data_product_refs = value

    @property
    def agent_refs(self) -> tuple[tuple[str, str, tuple[str, ...]], ...]:
        """(name, domain id, the roles granted it) of every agent, for agents lists (REQ-2465)."""
        return self._active_runtime().agent_refs

    @agent_refs.setter
    def agent_refs(self, value: tuple[tuple[str, str, tuple[str, ...]], ...]) -> None:
        self._active_runtime().agent_refs = value

    @property
    def glossary_term_refs(self) -> tuple[tuple[str, tuple[str, ...]], ...]:
        """(name, domain ids) of every glossary term, for term_owner lists (REQ-2219)."""
        return self._active_runtime().glossary_term_refs

    @glossary_term_refs.setter
    def glossary_term_refs(self, value: tuple[tuple[str, tuple[str, ...]], ...]) -> None:
        self._active_runtime().glossary_term_refs = value

    @property
    def judgment_basis_ids(self) -> tuple[str, ...]:
        """The id of every judgment basis, for judgment_basis_owner lists (REQ-2219)."""
        return self._active_runtime().judgment_basis_ids

    @judgment_basis_ids.setter
    def judgment_basis_ids(self, value: tuple[str, ...]) -> None:
        self._active_runtime().judgment_basis_ids = value

    @property
    def entitlement_masks(self) -> Any:
        """The masks computed for this runtime's requests (REQ-2219)."""
        return self._active_runtime().entitlement_masks

    @property
    def surfaces(self) -> dict[str, RoleSurface | LazySurface]:
        """role id -> the role's whole data surface, from one build (api/role_surface.py)."""
        return self._active_runtime().surfaces

    @property
    def proto_files(self) -> MutableMapping[str, str]:
        """role id -> .proto content (a view of ``surfaces``)."""
        return self._active_runtime().proto_files

    @proto_files.setter
    def proto_files(self, value: dict[str, str]) -> None:
        self._active_runtime().proto_files = value

    @property
    def table_path_maps(self) -> MutableMapping[str, dict[str, dict]]:
        """role id -> {gql field name -> {schema_name, table_name, domain_id}} (a view of
        ``surfaces``)."""
        return self._active_runtime().table_path_maps

    @table_path_maps.setter
    def table_path_maps(self, value: dict[str, dict[str, dict]]) -> None:
        self._active_runtime().table_path_maps = value

    @property
    def schemas(self) -> MutableMapping[str, graphql.GraphQLSchema]:
        return self._active_runtime().schemas

    @schemas.setter
    def schemas(self, value: dict[str, graphql.GraphQLSchema]) -> None:
        self._active_runtime().schemas = value

    @property
    def mcp_catalog_index(self) -> Any:
        """REQ-1008: the bound org's MCP catalog search index; see OrgRuntime."""
        return self._active_runtime().mcp_catalog_index

    @mcp_catalog_index.setter
    def mcp_catalog_index(self, value: Any) -> None:
        self._active_runtime().mcp_catalog_index = value

    @property
    def contexts(self) -> MutableMapping[str, CompilationContext]:
        return self._active_runtime().contexts

    @contexts.setter
    def contexts(self, value: dict[str, CompilationContext]) -> None:
        self._active_runtime().contexts = value

    @property
    def wire_proto(self) -> str | None:
        """The gRPC service of the bound organisation, as proto text: the union of every role's
        surface (app_loaders._build_and_register_schemas; OrgRuntime.wire_proto). What is
        served is compiled from it per organisation (grpc/descriptor.py). Governance is per
        request, not per descriptor."""
        return self._active_runtime().wire_proto

    @wire_proto.setter
    def wire_proto(self, value: str | None) -> None:
        self._active_runtime().wire_proto = value

    @property
    def grpc_descriptor(self) -> Any:
        """The bound organisation's compiled gRPC service (OrgRuntime.grpc_descriptor)."""
        return self._active_runtime().grpc_descriptor

    @grpc_descriptor.setter
    def grpc_descriptor(self, value: Any) -> None:
        self._active_runtime().grpc_descriptor = value

    @property
    def grpc_role_descriptors(self) -> dict[Any, Any]:
        """Each role's compiled service, of the bound organisation
        (OrgRuntime.grpc_role_descriptors)."""
        return self._active_runtime().grpc_role_descriptors

    @property
    def role_build_inputs(self) -> dict:
        """What any role's surface is built from (OrgRuntime.role_build_inputs)."""
        return self._active_runtime().role_build_inputs

    @role_build_inputs.setter
    def role_build_inputs(self, value: dict) -> None:
        self._active_runtime().role_build_inputs = value

    @property
    def meta_roles(self) -> dict:
        """meta-role id → the held roles it acts as (OrgRuntime.meta_roles)."""
        return self._active_runtime().meta_roles

    @property
    def meta_qualifiers(self) -> dict:
        """meta-role id -> the derived roles it was named with (OrgRuntime.meta_qualifiers)."""
        return self._active_runtime().meta_qualifiers

    @property
    def api_sources(self) -> dict[str, Any]:
        """source id → ApiSource: the organisation's API sources, with their addresses and
        credentials (OrgRuntime.api_sources)."""
        return self._active_runtime().api_sources

    @api_sources.setter
    def api_sources(self, value: dict[str, Any]) -> None:
        self._active_runtime().api_sources = value

    @property
    def event_loop_processors(self) -> list[Any] | None:
        """The processors the organisation's event-loop tick drains (OrgRuntime.event_loop_processors)."""
        return self._active_runtime().event_loop_processors

    @event_loop_processors.setter
    def event_loop_processors(self, value: list[Any] | None) -> None:
        self._active_runtime().event_loop_processors = value

    @property
    def replica_nodes(self) -> dict[tuple[str, str, str], str] | None:
        """Replica key → the organisation's event-loop node that watches it (OrgRuntime.replica_nodes)."""
        return self._active_runtime().replica_nodes

    @replica_nodes.setter
    def replica_nodes(self, value: dict[tuple[str, str, str], str] | None) -> None:
        self._active_runtime().replica_nodes = value

    @property
    def replica_dependents_of(self) -> Any:
        """Node → the organisation's views that read it (OrgRuntime.replica_dependents_of)."""
        return self._active_runtime().replica_dependents_of

    @replica_dependents_of.setter
    def replica_dependents_of(self, value: Any) -> None:
        self._active_runtime().replica_dependents_of = value

    @property
    def views_awaiting_input(self) -> dict[str, set[str]]:
        """View node → the inputs it waits on to be wired (OrgRuntime.views_awaiting_input)."""
        return self._active_runtime().views_awaiting_input

    @views_awaiting_input.setter
    def views_awaiting_input(self, value: dict[str, set[str]]) -> None:
        self._active_runtime().views_awaiting_input = value

    @property
    def poll_jobs_registered(self) -> set[str]:
        """The organisation's nodes that have a poll job (OrgRuntime.poll_jobs_registered)."""
        return self._active_runtime().poll_jobs_registered

    @poll_jobs_registered.setter
    def poll_jobs_registered(self, value: set[str]) -> None:
        self._active_runtime().poll_jobs_registered = value

    @property
    def on_input_landed(self) -> Any:
        """What a landed input of the organisation's loop tells its waiting views (OrgRuntime.on_input_landed)."""
        return self._active_runtime().on_input_landed

    @on_input_landed.setter
    def on_input_landed(self, value: Any) -> None:
        self._active_runtime().on_input_landed = value

    @property
    def logical_slot_sources(self) -> dict[str, Any] | None:
        """The PostgreSQL sources the organisation's last push wiring followed by a logical
        replication slot (OrgRuntime.logical_slot_sources)."""
        return self._active_runtime().logical_slot_sources

    @logical_slot_sources.setter
    def logical_slot_sources(self, value: dict[str, Any] | None) -> None:
        self._active_runtime().logical_slot_sources = value

    @property
    def api_endpoints(self) -> dict[tuple[str, str], Any]:
        """(source id, table name) → ApiEndpoint: the endpoints the organisation's API tables are
        served from (OrgRuntime.api_endpoints)."""
        return self._active_runtime().api_endpoints

    @api_endpoints.setter
    def api_endpoints(self, value: dict[tuple[str, str], Any]) -> None:
        self._active_runtime().api_endpoints = value

    @property
    def meta_resolved_at(self) -> dict:
        """meta-role id → when a request last resolved it (OrgRuntime.meta_resolved_at)."""
        return self._active_runtime().meta_resolved_at

    @property
    def view_context(self) -> CompilationContext | None:
        """The model-wide context view SQL is lowered against (OrgRuntime.view_context)."""
        return self._active_runtime().view_context

    @view_context.setter
    def view_context(self, value: CompilationContext | None) -> None:
        self._active_runtime().view_context = value

    @property
    def names_table(self) -> "NamesTable | None":
        """This model version's names table (OrgRuntime.names_table, REQ-194)."""
        return self._active_runtime().names_table

    @names_table.setter
    def names_table(self, value: "NamesTable | None") -> None:
        self._active_runtime().names_table = value

    @property
    def checked_targets(self) -> dict[int, int]:
        """Each checker's checked table, as this build resolved it (OrgRuntime.checked_targets)."""
        return self._active_runtime().checked_targets

    @checked_targets.setter
    def checked_targets(self, value: dict[int, int]) -> None:
        self._active_runtime().checked_targets = value

    @property
    def view_path_map(self) -> dict | None:
        """The model-wide path map (OrgRuntime.view_path_map)."""
        return self._active_runtime().view_path_map

    @view_path_map.setter
    def view_path_map(self, value: dict | None) -> None:
        self._active_runtime().view_path_map = value

    @property
    def rls_contexts(self) -> MutableMapping[str, RLSContext]:
        return self._active_runtime().rls_contexts

    @rls_contexts.setter
    def rls_contexts(self, value: dict[str, RLSContext]) -> None:
        self._active_runtime().rls_contexts = value

    @property
    def role_chains(self) -> dict[str, list[str]]:
        # REQ-1677: each role's inheritance chain, nearest first, as folded into this build.
        return self._active_runtime().role_chains

    @role_chains.setter
    def role_chains(self, value: dict[str, list[str]]) -> None:
        self._active_runtime().role_chains = value

    @property
    def inactivity_rule(self) -> bool:
        # REQ-2077: a role of this build sets inactivity_days (GovernedModel.inactivity_rule).
        return self._active_runtime().inactivity_rule

    @inactivity_rule.setter
    def inactivity_rule(self, value: bool) -> None:
        self._active_runtime().inactivity_rule = value

    @property
    def compiled_query_cache(self) -> "CompiledQueryCache":
        # REQ-1877: per-org compiled-query-outcome cache — see provisa/compiler/compiled_query_cache.py.
        return self._active_runtime().compiled_query_cache

    @property
    def registered_tables_cache(self) -> "RegisteredTablesCache":
        return self._active_runtime().registered_tables_cache  # REQ-1882, REQ-2403

    @property
    def registered_sources_cache(self) -> "RegisteredTablesCache":
        return self._active_runtime().registered_sources_cache  # REQ-1892, REQ-2403

    @property
    def routing_cache(self) -> "CompiledQueryCache":
        # REQ-1877 (routing addendum): per-org routing-decision cache — see
        # provisa/compiler/compiled_query_cache.py's "ROUTING-DECISION CACHING" section.
        return self._active_runtime().routing_cache

    @property
    def cypher_label_maps(self) -> dict:
        # REQ-1877: per-org, current-generation Cypher label maps — see
        # provisa/api/rest/cypher_plan.py.
        return self._active_runtime().cypher_label_maps

    @property
    def masking_rules(self) -> MaskingRules:
        return self._active_runtime().masking_rules

    @masking_rules.setter
    def masking_rules(self, value: MaskingRules) -> None:
        self._active_runtime().masking_rules = value

    @property
    def ruled_columns(self) -> dict[Any, Any]:  # REQ-2278
        return self._active_runtime().ruled_columns

    @ruled_columns.setter
    def ruled_columns(self, value: dict[Any, Any]) -> None:
        self._active_runtime().ruled_columns = value

    @property
    def entity_link_inputs(self) -> list[Any]:  # REQ-2281
        return self._active_runtime().entity_link_inputs

    @entity_link_inputs.setter
    def entity_link_inputs(self, value: list[Any]) -> None:
        self._active_runtime().entity_link_inputs = value

    @property
    def entity_value_inputs(self) -> dict[int, frozenset[int]]:  # REQ-203
        return self._active_runtime().entity_value_inputs

    @entity_value_inputs.setter
    def entity_value_inputs(self, value: dict[int, frozenset[int]]) -> None:
        self._active_runtime().entity_value_inputs = value

    @property
    def entity_held_inputs(self) -> list[Any]:  # REQ-2281
        return self._active_runtime().entity_held_inputs

    @entity_held_inputs.setter
    def entity_held_inputs(self, value: list[Any]) -> None:
        self._active_runtime().entity_held_inputs = value

    @property
    def entity_held_whole(self) -> frozenset[tuple[str, int]]:  # REQ-2281
        return self._active_runtime().entity_held_whole

    @entity_held_whole.setter
    def entity_held_whole(self, value: frozenset[tuple[str, int]]) -> None:
        self._active_runtime().entity_held_whole = value

    @property
    def masked_columns(self) -> list[tuple[int, str, list[dict], str]]:
        return self._active_runtime().masked_columns

    @masked_columns.setter
    def masked_columns(self, value: list[tuple[int, str, list[dict], str]]) -> None:
        self._active_runtime().masked_columns = value

    @property
    def tables(self) -> list[dict]:
        # REQ-263/264/265: full table+column dicts (with visible_to) for every registered
        # table, populated once per org at schema-load time; the raw-SQL governance path
        # (pgwire / Flight SQL / airport) derives visible_columns/all_columns from it.
        return self._active_runtime().tables

    @tables.setter
    def tables(self, value: list[dict]) -> None:
        self._active_runtime().tables = value

    @property
    def replica_routes(self) -> ReplicaRoutes:
        # REQ-1912: the active runtime's replica-served tables, as _rebuild_schemas published them.
        return self._active_runtime().replica_routes

    @replica_routes.setter
    def replica_routes(self, value: ReplicaRoutes) -> None:
        self._active_runtime().replica_routes = value

    @property
    def relationships(self) -> list[dict]:
        # REQ-1132: resolved user-defined relationships (int source/target table ids),
        # published for the raw-SQL governance path's 1-hop meta row scoping.
        return self._active_runtime().relationships

    @relationships.setter
    def relationships(self, value: list[dict]) -> None:
        self._active_runtime().relationships = value

    @property
    def metrics(self) -> dict[str, Any]:
        # REQ-1317: config-declared metric registry (name → Metric), published for the
        # raw-SQL path's `metrics.<name>` query expansion (before governance).
        return self._active_runtime().metrics

    @metrics.setter
    def metrics(self, value: dict[str, Any]) -> None:
        self._active_runtime().metrics = value

    @property
    def property_graphs(self) -> DeclaredGraphs:
        """The property graphs declared over the model (REQ-2515)."""
        return self._active_runtime().property_graphs

    @property_graphs.setter
    def property_graphs(self, value: DeclaredGraphs) -> None:
        self._active_runtime().property_graphs = value

    @property
    def schema_build_cache(self) -> dict:
        # Raw registry rows for on-demand domain-filtered schema building. Per-org: domains,
        # tables and column types differ between orgs, so a process-global cache would serve
        # whichever org rebuilt last to every other one.
        return self._active_runtime().schema_build_cache

    @schema_build_cache.setter
    def schema_build_cache(self, value: dict) -> None:
        self._active_runtime().schema_build_cache = value

    @property
    def model_stamp(self) -> int | None:
        """The control plane's model stamp the model this work is governed by was loaded at
        (REQ-1914). Read-only here: the schema build is the one writer, on the runtime it built. A
        build puts its model in force before it records the stamp: until then the model answers by
        the stamp taken before its rows were, and nothing kept of the one before is read for it."""
        model = self._active_runtime().model
        if model.model_stamp is None:
            return None
        return max(model.model_stamp, model.sources_at)

    @property
    def settings_overrides(self) -> dict:
        """The active org's ``org_settings`` rows (REQ-1349). Empty when it has overridden nothing.

        REQ-1914: read from the runtime's copy, never from the control plane. A setting the org
        changed through ANOTHER worker process advances the org's ``settings`` config stamp, and
        this process's config watcher reloads the copy within the reload interval
        (provisa/api/model_reload.py). The worker that made the change sets the copy itself
        (below) and sees it at once."""
        return self._active_runtime().settings_overrides

    @settings_overrides.setter
    def settings_overrides(self, value: dict) -> None:
        self._active_runtime().settings_overrides = value

    def _cache_runtime(self, field_name: str) -> OrgRuntime:
        """The runtime whose cache store answers for the active org: its own, when its region
        named one (REQ-1922); otherwise the default runtime, which holds the deployment's. With no
        platform regions no runtime has its own, and every org is served the deployment's cache
        (REQ-1922 amendment; REQ-829: one cache store per deployment)."""
        rt = self._active_runtime()
        return rt if getattr(rt, field_name) is not None else self._default_runtime()

    @property
    def response_cache_store(self) -> CacheStore:
        store = self._cache_runtime("response_cache_store").response_cache_store
        assert store is not None  # the default runtime always holds the deployment's store
        return store

    @response_cache_store.setter
    def response_cache_store(self, value: CacheStore) -> None:
        self._active_runtime().response_cache_store = value

    @property
    def hot_counts(self) -> Any:
        counts = self._cache_runtime("hot_counts").hot_counts
        assert counts is not None  # the default runtime always holds the deployment's counts
        return counts

    @hot_counts.setter
    def hot_counts(self, value: Any) -> None:
        self._active_runtime().hot_counts = value

    @property
    def response_cache_default_ttl(self) -> int:
        """The response-cache TTL for the active org: its own override, else the deployment's.

        Routed rather than a plain scalar because the TTL governs the ORG's results — on a shared
        shard a process-global scalar hands whichever org saved last a TTL every other org's
        queries then cache under.
        """
        override = self.settings_overrides.get("cache") or {}
        ttl = override.get("default_ttl")
        return int(ttl) if ttl is not None else self.deployment_cache_default_ttl

    @response_cache_default_ttl.setter
    def response_cache_default_ttl(self, value: int) -> None:
        self.deployment_cache_default_ttl = int(value)


# REQ-2269: the engine layer reads the persisted platform config through core.request_context
# (REQ-1678). Registered at import, before anything can use the deployment's engine (built on its
# first use, AppState._shared_engine_runtime): an engine built before it never read the config's
# ``federation_engine``, so an install whose config names its engine (install-host.sh: trino) ran
# the embedded default.
from provisa.core.request_context import register_platform_config_provider  # noqa: E402

# The platform config as last read, with the config generation it was read under. Asked on request
# paths (engine selection, the materialize-store URL), so it is answered from memory and replaced
# only when the config file is loaded or written (provisa.core.config_location) — never by
# asking the filesystem per request.
_platform_config_held: tuple[int, dict] | None = None


def _read_platform_config() -> dict:
    global _platform_config_held
    from provisa.api.admin import _config_io
    from provisa.core.config_location import config_generation

    generation = config_generation()
    held = _platform_config_held
    if held is not None and held[0] == generation:
        return held[1]
    config = _config_io.read_config() or {}
    _platform_config_held = (generation, config)
    return config


register_platform_config_provider(_read_platform_config)


state = AppState()


def _stop_retired_runtime_listeners(runtime: OrgRuntime) -> None:
    """REQ-1733: a retired runtime's push listeners stop with it; its org's next build wires
    them again (``push_wiring.stop_runtime_listeners``)."""
    from provisa.events.push_wiring import stop_runtime_listeners

    stop_runtime_listeners(state, runtime.org_id, runtime.env)


retire_hooks.append(_stop_retired_runtime_listeners)

# REQ-1678: the engine layer asks for the active org's own engine DSN (REQ-1418) and the persisted
# platform config through core.request_context, never by importing this module.
from provisa.core import model_row_rules  # noqa: E402
from provisa.core.request_context import (  # noqa: E402
    register_active_engine_url_provider,
    register_org_overrides_provider,
    register_org_store_provider,
)
from provisa.security.row_filters import MODEL_RW_RIGHTS, acting_model_rule  # noqa: E402


register_active_engine_url_provider(lambda: state.active_engine_url)


def _org_store_of(side: str) -> Database:
    """REQ-1922: the active org's handle for one store side (core.request_context.org_store)."""
    db = {"model": state.model_db, "state": state.tenant_db, "record": state.record_db}[side]
    assert db is not None, f"the active org's {side} store is not bound"
    return db


_process_state = state  # the process's own, whatever a handler's module global is rebound to


def _acting_org_overrides() -> dict:
    """The settings rows of the org and environment this work is bound to (REQ-1327), from the
    runtime that holds them. A runtime not built in this process holds none, and nothing this
    process does for that org compiles until it is built."""
    rt = _process_state.org_registry.get(runtime_key(require_current_org(), current_env.get()))
    return rt.settings_overrides if rt is not None else {}


register_org_overrides_provider(_acting_org_overrides)
register_org_store_provider(_org_store_of)


def _model_rule(role: str, table: str, right: str) -> model_row_rules.ModelRule | None:  # REQ-2188
    """The rule a write of ``table`` is held to. The store asks of every UPDATE and DELETE a
    person's request makes, and only a semantic object's table can carry one (the meta domain's, or
    a glossary term's), in an org whose runtime is built: a platform write, or an org's first build,
    has no rule to read and must not be refused for having no runtime to read it from."""
    from provisa.api.app_loaders import _META_TABLES
    from provisa.core.request_context import current_env, current_org

    org_id = current_org.get()
    if (table not in _META_TABLES and table not in MODEL_RW_RIGHTS) or org_id is None:
        return None
    if state.org_registry.get(runtime_key(org_id, current_env.get())) is None:
        return None
    return acting_model_rule(state, role, table, right)


model_row_rules.register_rule_provider(_model_rule)

# REQ-1266: the domain mode is a tenant setting, so `provisa.core.domain_policy` keys its policy by
# the org whose request is running. `core` cannot import this ContextVar, so the API layer installs
# the resolver here — at import of the API package, before any request or startup build can read a
# policy. An installed single-tenant deployment binds no org and reads the one unscoped policy.
domain_policy.set_scope_resolver(current_org.get)


def _request_org_for_secrets() -> tuple[Database, str]:
    """Which org's vault a ``${secret:NAME}`` stored in tenant data resolves against (REQ-1580).

    The same org the request's tenant data came from: the bound ``current_org``, exactly as
    ``_active_runtime`` resolves it -- refused when none is bound. An environment resolves to its base
    org -- a branch is a copy of the model, not a second organization, and the vault is the org's.
    """
    assert state.admin_db is not None
    return state.admin_db, require_current_org()


secrets_store.set_request_org_resolver(_request_org_for_secrets)
# The model store an embedding model's stored vendor key is read from (org_secrets.vector_model_key):
# the acting org's, as every other read of its stored keys takes it.
org_secrets.set_request_model_db_resolver(lambda: state.model_db)

# REQ-1557: a central secrets service is read inside the bound organisation's namespace where the
# deployment holds many organisations. The provider asks this state each time, so there is one
# answer and it is the running deployment's.
from provisa.core import secrets_providers as _secrets_providers  # noqa: E402

_secrets_providers.set_many_organisations_resolver(lambda: state.multitenancy)
# The deployment's own org, whose configured sources the egress hold leaves alone (sandbox_egress).
from provisa.security import sandbox_egress as _sandbox_egress  # noqa: E402

_sandbox_egress.set_deployment_org_resolver(lambda: state.org_id)


def _org_engine_shard() -> str | None:
    """REQ-2073: the shard the bound org's engine catalogs go to, None off a provisioning
    deployment or for an org on an engine of its own."""
    from provisa.federation.k8s_provisioner import provisioning_available

    if not provisioning_available():
        return None
    from provisa.federation.engine_wake import active_shard

    return active_shard(state)


from provisa.core import engine_shard as _engine_shard  # noqa: E402

_engine_shard.set_resolver(_org_engine_shard)


def _org_redirect_overrides() -> dict:
    """The bound org's `redirect` override block, for RedirectConfig.from_env (REQ-1349)."""
    return state.settings_overrides.get("redirect") or {}


_redirect.set_org_overrides_resolver(_org_redirect_overrides)


async def _load_and_build(
    config_path: str | None = None,
    *,
    apply: bool = True,
) -> None:  # REQ-012, REQ-016, REQ-247, REQ-289, REQ-369, REQ-371, REQ-1900
    """Load config, introspect the engine, build schemas for all roles.

    ``apply=False`` (REQ-1900) is a worker of a `--workers N` launch whose once-per-launch work
    another worker has already completed (see ``provisa.core.boot_lock``). It runs only the
    per-worker half — pools, the registry read into memory, the compiled schemas — and skips every
    step that writes the control plane or the engine's shared catalogs: schema DDL, the built-in
    seeds, the config apply, role grants, primary-key resolution, the environment baselines.
    """
    if config_path is None:
        config_path = config_path_str()

    # REQ-1916/1922: the launch's mode and region, checked against the platform's regions before
    # any store is opened — a node the platform cannot place does not start. A first start with no
    # config file yet declares nothing, as the build below treats it (it returns at that point).
    from provisa.core import process_region

    _launch_config = Path(config_path)
    _launch_raw = read_config_with_includes(_launch_config) if _launch_config.exists() else {}
    process_region.bind_from_environment(_launch_raw)
    # REQ-1922: in a region deployment the boot org's engine is the one its region names, bound
    # before anything below wakes, seeds or attaches an engine.
    _bind_boot_engine(_launch_raw)

    # Use uvicorn's console logger — the root logger's only handler is the OTLP
    # exporter, so provisa.* logs never reach the console / backend.log.
    _startup_log = logging.getLogger("uvicorn.error")
    _startup_marks = [time.perf_counter()]
    # REQ-2049: a named demo started from a bundle this Provisa cannot read is refused here, by
    # name, rather than failing every /setup/status that reads its tour.
    from provisa.core.demo import started_demo_directory
    from provisa.core.demo_bundles import check_directory

    _started_demo = started_demo_directory()
    if _started_demo is not None:
        check_directory(_started_demo)

    def _mark(name: str) -> None:
        now = time.perf_counter()
        _startup_log.warning(
            # pid: `--workers N` interleaves N processes' phases in one log (REQ-1900).
            "startup phase %-20s +%6.2fs (total %6.2fs) pid=%d",
            name,
            now - _startup_marks[-1],
            now - _startup_marks[0],
            os.getpid(),
        )
        _startup_marks.append(now)

    _startup_log.warning("startup phase %-20s begin", "lifespan")

    # Bring up the control planes + init schema unconditionally — the DB must be
    # available even before a full config exists (admin UI needs it on first
    # start). Connection details come from the config's control_plane section.
    from provisa.api.startup_seed import (
        _init_control_planes,
        _seed_built_in_sources,
        _resolve_pk_from_sources,
        _track_config_foreign_keys,
    )

    pg_host, pg_port, pg_database, pg_user, pg_password = await _init_control_planes(
        config_path, initialise=apply
    )
    # REQ-1992: the deployment org's folder on this node, ready before anything writes for it
    # (its setting is on the admin plane, open from here).
    from provisa.core import org_files

    await org_files.prepare(state.org_id, state.admin_db, _stop_org_servers)
    # REQ-2284: the deployment org's tier, which names its Trino resource group, read before any
    # of its statements runs (its runtime is built at AppState's creation, before the registry).
    from provisa.core.org_tier import read_org_tier

    _boot_rt = state._default_runtime()
    _boot_rt.tier = await read_org_tier(state.org_id)
    _boot_rt.tier_read = True
    state.shared_federation_engine.engine.temp_org = state.org_id

    _mark("pg-pool")
    _mark("schema-init")

    # REQ-1494: the platform key every fake's digest is keyed by, created at the platform's first
    # start, held by this process for its engine's functions and exported to a separate engine.
    # Before the engine wake below: waking a provisioned shard hands it the key (k8s_provisioner's
    # fake-key Secret), and a wake without it failed the start (FakeKeyMissing) on every SaaS boot.
    from provisa.fakes import platform_key as _fake_key
    from provisa.fakes.digest import set_key as _set_fake_key

    assert state.admin_db is not None  # the platform control plane holds the settings
    _set_fake_key(_fake_key.ensure(state.admin_db))

    # REQ-1264/REQ-2290: the break-glass platform admin, created at the platform's first start.
    # Its generated password is shown once on the console by the process that created it; only
    # its bcrypt hash is kept, in the platform control plane.
    from provisa.auth.superuser import announce_breakglass, ensure_breakglass

    _breakglass_password = ensure_breakglass(state.admin_db)
    if _breakglass_password is not None:
        announce_breakglass(_breakglass_password)
    del _breakglass_password

    # REQ-1448: a shard's address exists only between a wake and the next idle-to-zero (the
    # provisioner reads it from the ready pod), so nothing below may ask for it before the wake.
    # On any deployment that does not provision engines — desktop, self-hosted, tests — there is
    # no wake and the engine is addressed as configured.
    from provisa.federation.engine_wake import boot_shard, defer_to_engine, start_boot_wake
    from provisa.federation.k8s_provisioner import provisioning_available

    # REQ-1619: set where the boot has no coordinator address, and read by every boot step below
    # that needs one: each is skipped, and restore_shared_terminal does that work on the shard
    # once it is up (the generation left unstamped is what reads as "restarted").
    #
    # Maintainer 2026-11-28 ("wake trino async"): the boot never waits for the engine. It starts
    # the shard's converge in the background and goes on deferred; the converge and the restore
    # complete behind it (engine_wake.finish_boot_wake, from the lifespan), and a query that needs
    # the engine meanwhile waits on that same wake. A cold shard took 140 s of one measured boot,
    # and every surface -- sign-in, administration, the demo pages, which never use this engine --
    # waited behind it.
    engine_deferred = False

    if provisioning_available():
        start_boot_wake()
        # The shard is named by this control plane, not by its wake: it is recorded now, and the
        # generation is stamped by the restore when the shard serves.
        state._default_runtime().shard = boot_shard()
        engine_deferred = True

    _mark("engine-wake")

    if apply:
        await _seed_built_in_sources(
            pg_host,
            pg_port,
            pg_database,
            pg_user,
            org_id=state.org_id,
            engine_addressable=not engine_deferred,
        )

    _mark("pg+schema+seed")

    # REQ-1349: the default org's own settings rows, layered over the deployment config. Read here
    # rather than at first use because the query path (response TTL, redirect) reads them off the
    # runtime. build_org_runtime does the same for every other org. REQ-1914: read with the
    # ``settings`` stamp they were loaded at, which this worker's config watcher compares.
    from provisa.api.model_reload import load_org_settings as _load_org_settings

    await _load_org_settings(state._default_runtime())

    # REQ-120: which announcement that sign-in was turned on the file read below is as new as.
    from provisa.auth import sign_in_turned_on

    turned_on = sign_in_turned_on.about_to_read_config(state.admin_db)

    path = Path(config_path)
    if not path.exists():
        sign_in_turned_on.config_read(state.admin_db, turned_on)
        return

    # read_config_with_includes (not a bare yaml.safe_load) — config_path may be a wrapper file
    # that only carries `includes:` (start-ui-install.sh writes one for --source=<name> and
    # --demo <name>), and a bare load of that produces just {"includes": [...]} with none of the
    # real sources/domains/tables/roles, failing ProvisaConfig validation with "Field required"
    # for all of them. Confirmed live (REQ-1858 named-demo work): --demo perf's wrapper crashed
    # startup this way every time, silently past several log lines with no error until the
    # backend log was checked directly.
    raw_config = read_config_with_includes(path)

    # The shard was woken above, before the seed that first asked for its address;
    # _apply_server_and_engine_config CONNECTS the terminal (trino_lifecycle.provision opens a
    # dbapi connection and seeds the ops catalogs), so it depends on that same wake (REQ-1448).
    # REQ-1619: with no shard there is no address to dial, so the server settings are applied and
    # the terminal is left unconnected — restore_shared_terminal opens it on the first query.
    if not provisioning_available():
        # The start of the coordinator the shared terminal's catalogs are about to be issued to,
        # sampled before they are (catalog.store=memory loses them when it restarts); the query
        # path compares it, as it compares a shard's generation (REQ-1448).
        from provisa.federation.engine_wake import coordinator_generation

        state.federation_engine.bind_terminal()
        state._default_runtime().engine_generation = await coordinator_generation(state)
    _apply_server_and_engine_config(
        raw_config, connect_engine=not engine_deferred, provision_engine=apply
    )
    # REQ-918 (amended 2026-12-20): a process without the deployment's encryption key refuses here,
    # at start, not at its first secret. After the server config: the encryption provider it
    # configures decides whether secrets are written under the host-held key at all.
    from provisa.core.secrets_store import require_the_deployments_key_at_start

    assert state.admin_db is not None  # bound by _init_control_planes
    await require_the_deployments_key_at_start(state.admin_db)

    _mark("engine-connect")

    # REQ-1912: replicas and materialized views each need a schema of their own, so a store with
    # no schemas stops the start here, naming the store. A deployment with no store configured
    # at all replicates nothing and has nothing to refuse.
    from contextlib import suppress

    from provisa.federation.engine import MaterializeStoreUnconfigured

    with suppress(MaterializeStoreUnconfigured):
        state.federation_engine.materialize_store_dsn()

    # Flight (Zaychik), the MinIO buckets, and the results schema are mutually independent
    # engine-terminal network setup, run concurrently to cut startup latency. the engine-terminal
    # infra: a native engine has no Zaychik/MinIO/results-schema, so provision_infra() is a
    # no-op there (it would otherwise block on absent services). REQ-1619: it is also the second
    # thing restore_shared_terminal does, so a deferred boot leaves it to that.
    if not engine_deferred:
        await state.federation_engine.provision_infra()

    _mark("infra: flight/minio/results")

    # The deployment's auth, for every surface (REQ-120): provider config, the flag the wire
    # surfaces read, and the generation that makes the HTTP middleware re-resolve.
    from provisa.auth.wiring import bind_auth_config

    bind_auth_config(state, raw_config.get("auth"))
    sign_in_turned_on.config_read(state.admin_db, turned_on)

    # Load config into PG (and create the engine catalogs)
    from provisa.core.demo_secrets import launched_directory, resolving

    # REQ-2095: a ${secret:NAME} its demo declares, before the org's vault is bound.
    with resolving(launched_directory(_launch_config), state.org_id):
        config = parse_config_dict(raw_config)
    # REQ-2443: an embedding model whose provider library is not installed does not stop the
    # start; its use is refused naming the extra (vector.providers.require_provider_library).
    state.config = config
    state.multitenancy = config.multitenancy
    # REQ-1337: org_admin holds the platform_settings right only in a single-tenant deployment.
    # Asserted here rather than in _init_control_planes because the tenancy mode is only known once
    # the config is parsed, which happens after the root org's schema is created.
    from provisa.core.db import apply_tenancy_role_grants as _apply_tenancy_role_grants

    assert state.model_db is not None
    if apply:
        await _apply_tenancy_role_grants(
            state.model_db, state.org_id, multitenancy=config.multitenancy
        )
    if config.multitenancy:
        from provisa.core.tenant_context import TenantContextCache

        state.tenant_context_cache = TenantContextCache()
        if apply:
            model_db = state.model_db
            assert model_db is not None
            async with model_db.acquire() as _rls_conn:
                await _init_meta_rls(_rls_conn)

    # Apply the telemetry compaction settings to state (REQ-1913: operator settings).
    from provisa.api.app_loaders import apply_telemetry_settings

    apply_telemetry_settings(state)

    # Initialize cache store — REDIS_URL env var overrides config
    # Live config export/diff/patch (REQ-1096) is coherent only when the generated/normalized config is
    # canonical — the demo scenario (config built from installer choices), NOT a hand-authored file
    # with comments/ordering a normalized patch could not stay faithful to. Off unless opted in — EXCEPT
    # demo mode, where the generated config is always canonical so the flag MUST be on (REQ-1096).
    from provisa.core.demo import is_demo

    state.config_live_export = bool(
        raw_config.get("live_config_export", False)
        or os.environ.get("PROVISA_LIVE_CONFIG_EXPORT", "").lower() in ("1", "true", "yes")
        or is_demo()
    )

    # REQ-885: hosted-UDF egress allow-list (deny-by-default). Source: server.udf_egress_allowlist
    # in provisa.yaml, augmented by PROVISA_UDF_EGRESS_ALLOWLIST (comma-separated host[:port]).
    # REQ-1913: an operator setting — a value stored through the settings page replaces that union.
    from provisa.core import settings_registry

    state.udf_egress_allowlist = settings_registry.value("udf.egress_allowlist")

    # Resolve Redis URL regardless of response-cache enablement so rate limiting
    # (REQ-371) can use it even when the response cache is off. PROVISA_REDIS_EMBEDDED
    # forces the in-process fakeredis path (REQ-829) for the native desktop tier — an
    # explicit selection that ignores any configured URL, so no Redis server is needed.
    # REQ-1913: operator settings, resolved by the settings registry (stored, then environment,
    # then this config file, then the declared default).
    from provisa.api.app_loaders import apply_redis_settings
    from provisa.core import settings_registry

    apply_redis_settings(state)
    state.apq_ttl = settings_registry.value("apq.ttl")  # REQ-289
    # Default enabled=True: a store always exists — RedisCacheStore(None) falls back to
    # embedded fakeredis when no Redis URL is set, so there is never a "no cache" state.
    # Set cache.enabled: false explicitly to opt into the NoopCacheStore.
    # REQ-1909: live-read permits share the deployment's Redis (cluster-wide cap), or fakeredis.
    from provisa.federation.live_concurrency import LivePermitStore

    state.live_permit_store = LivePermitStore(state.redis_url)
    # REQ-826: Hot counts share it too — deployment-wide with a Redis, this process's own without.
    from provisa.federation.replica_hot import HotCounts

    state.hot_counts = HotCounts(state.redis_url)
    if settings_registry.value("cache.enabled"):
        # REQ-829: RedisCacheStore(None) transparently uses embedded fakeredis, so
        # desktop exercises the same result-cache code path as production.
        state.response_cache_store = RedisCacheStore(state.redis_url)
        state.response_cache_default_ttl = settings_registry.value("cache.default_ttl")

    model_db = state.model_db
    assert model_db is not None
    _seed_file = config
    state.raw_config = raw_config
    state.seed_config = _seed_file
    from provisa.api.sandbox_tier import own_org

    if own_org() is not None:
        # REQ-2006: a sandbox child serves its own org alone, so of the deployment org it takes
        # what its own org's requests are decided by, and builds none of that org's model.
        from provisa.core.org_settings import own_domain_policy

        domain_policy.configure(*own_domain_policy(state._default_runtime().settings_overrides))
        await _bind_region_stores(state.org_id, PROD, initialise=False)
        from provisa.audit.writer import audit_writer

        audit_writer().store(state.record_db)
        await load_deployment_part(state._default_runtime())
        await _init_hot_manager(raw_config)
        _mark("deployment org's part")
        return

    _seeded_now = False
    from provisa.core import config_stamp
    from provisa.core.secrets_store import bound_to_request_org

    async with model_db.acquire() as conn:
        # REQ-1919: the configuration file seeds the model store once, at the deployment's first
        # start, into an empty store. From then on the store alone owns the model: a restart,
        # redeploy or reload never applies the file again, and the process's configuration is the
        # file's settings with every model section read from the store. Only the launch's
        # once-per-launch worker writes (REQ-1900); a later launch, and a second node, find the
        # store seeded and write nothing.
        # A demo deployment's own org is a demo organisation (DEMO ORGANISATIONS ARE THEIR
        # CONFIG): every launch rebuilds its model from the file, so it starts as the file says.
        from provisa.core.demo import is_demo

        # REQ-471: the seed settles each table's registered name from the configured engine's
        # connectors, which are fixed when the engine is built (build_engine) and need no
        # connection. A deferred boot (REQ-1619) therefore settles the same names a live one does.
        _seed_engine = state.federation_engine
        if apply:
            # REQ-2095: the secrets the file names, in the org's vault before the model is read.
            from provisa.core.demo_secrets import launched_directory
            from provisa.core.demo_secrets import seed as seed_secrets

            assert state.admin_db is not None, "the platform plane is up before the model is read"
            await seed_secrets(state.admin_db, state.org_id, launched_directory(_launch_config))
        if apply and is_demo():
            _populate_source_catalog_names(_seed_file)
            async with bound_to_request_org():
                await rebuild_from_config(_seed_file, conn, _seed_engine)
            _seeded_now = True
        elif apply and not await is_seeded(conn):
            # The org-prefixed catalog names the seed's registrations resolve under (REQ-1266).
            _populate_source_catalog_names(_seed_file)
            _seeded_now = await seed_config(_seed_file, conn, _seed_engine)
        if _seeded_now:
            # REQ-1327: the file's naming is the seeded org's own, in its settings, which every
            # node that builds the org reads; re-read so this boot's schema build is named by it.
            from provisa.api.model_reload import load_org_settings as _reload_org_settings
            from provisa.core.org_settings import write_declared_naming

            await write_declared_naming(conn, _seed_file)
            await _reload_org_settings(state._default_runtime())
        # REQ-1327, REQ-1266: the org's domain mode is its own settings' (the seed wrote the file's
        # there), set before its model is read and its schemas are built.
        from provisa.core.org_settings import own_domain_policy

        domain_policy.configure(*own_domain_policy(state._default_runtime().settings_overrides))
        if apply:
            # REQ-2147 (amended 2026-12-21): the kinds' terms kept in step with the kinds, once the
            # model is seeded (a demo's was just rebuilt from its file).
            from provisa.profiler import kind_terms

            await kind_terms.seed(conn)

        # A stored source's password is a ${secret:NAME} reference the org's vault resolves. From
        # here on every reader of a model section (views, hot tables, the schema build) reads the
        # store's model, never the file's.
        # REQ-1914: the stamp before the sources its connections are made from.
        _pools_made_at = (await config_stamp.read_on(conn))[config_stamp.MODEL]
        raw_config = await store_raw(raw_config, conn)
        async with bound_to_request_org():
            config = parse_store_raw(raw_config)
        state.config = config
        # REQ-147: the Kafka sources the store holds — their topics' windows and discriminators,
        # and the engine's Kafka catalogs.
        # REQ-1619: with no coordinator yet, restore_shared_terminal issues the catalogs.
        _process_kafka_sources(raw_config, register_catalogs=apply and not engine_deferred)
        _populate_source_catalog_names(config)
        # Every launch reissues the engine catalog of each source the store holds: an engine's
        # catalogs do not outlive it (REQ-1900). REQ-1619: with no coordinator they are reissued
        # from state.config by restore_shared_terminal on the first query.
        if apply and not engine_deferred:
            from provisa.federation.replica_routing import kept_sources

            # REQ-2031: a source all of whose tables never expire and have landed is not contacted.
            _kept = await kept_sources(state)
            # REQ-1921: nor a withdrawn one: no engine attaches it.
            _kept |= await _withdrawn_sources(state)
            async with bound_to_request_org():
                await attach_store_sources(
                    config.model_copy(
                        update={"sources": [s for s in config.sources if s.id not in _kept]}
                    ),
                    state.federation_engine,
                    made_at=_pools_made_at,
                )

    _mark("load_config")

    state.source_dsns["provisa-admin"] = colocation_key(
        pg_host, pg_port, pg_database, pg_user, pg_password
    )

    from provisa.federation.replica_routing import kept_sources as _kept_sources

    _kept_at_boot = await _kept_sources(state)  # REQ-2031: no pool, no credential
    # REQ-1921: a withdrawn source is attached by no engine and given no pool.
    _withdrawn_at_boot = await _withdrawn_sources(state)
    state._active_runtime().kept_unconnected = set(_kept_at_boot - _withdrawn_at_boot)
    _kept_at_boot |= _withdrawn_at_boot
    await _build_source_pools_and_enums(
        config.model_copy(
            update={"sources": [s for s in config.sources if s.id not in _kept_at_boot]}
        ),
        made_at=_pools_made_at,
    )

    # REQ-1730: Trino's prometheus connector exposes a FIXED per-metric schema (labels
    # MAP(VARCHAR,VARCHAR), timestamp, value) — a registered label column like "job" is only
    # reachable there as labels['job'], and TrinoBackend.transpile_physical rewrites a bare "job"
    # reference into that form by reading state.prometheus_label_columns. That cache is populated
    # ONLY by create_source's own mutation handler (_cache_prometheus_label_columns,
    # schema_common.py) — an in-memory dict, never reconstructed on boot — so a prometheus source
    # (config- or control-plane-only, either one) resolved correctly the moment it was registered,
    # then permanently lost the rewrite on the very next boot or reload, on whatever engine was
    # active: reproduced live via REQ-1730's own reboot-harness e2e, Trino raising
    # COLUMN_NOT_FOUND for "job" after a genuine restart with no mutation replay.
    from provisa.api.admin.schema_common import _cache_prometheus_label_columns as _cache_prom_cols

    for _prom_src in config.sources:
        if _prom_src.type.value == "prometheus":
            await _cache_prom_cols(state.model_db, state, _prom_src)

    await _init_ingest_engines()

    # Second pass — resolve PRIMARY KEYs from each native RDBMS source's own
    # information_schema. the engine normalizes column types and layers Provisa governance
    # on top, but its metadata model omits source constraints (there is no
    # information_schema.table_constraints in the engine catalog), so PKs are read here
    # through the source driver directly, now that the source pools are built. The DB
    # constraint is authoritative — config YAML need not restate is_primary_key.
    if apply:
        await _resolve_pk_from_sources()
    if _seeded_now:
        # REQ-2400: the relationships the seeded tables' foreign keys give, read now the pools exist.
        await _track_config_foreign_keys(config)

    # Reload OpenAPI specs from DB into state (survives hot reloads and restarts)
    await _load_openapi_specs()

    # Load materialized view definitions, views, and auto-MV cross-source rels
    _config_views = _load_mv_and_views_config(raw_config)

    await _load_graphql_remote_sources_from_db()
    await _load_grpc_remote_sources_from_db()

    # The seed's relationships whose tables a remote registration brought only now (graphql_remote
    # tables are registered after the seed): the seed's own, on the boot that seeded (REQ-1919).
    if _seeded_now:
        from provisa.core import model_change
        from provisa.core.config_loader import register_waiting_relationships

        async with model_change.scope("configuration seed"):
            async with model_db.acquire() as _retry_conn:
                # Every table is registered now: one a relationship names that is not, fails the
                # boot by name. One on a column its remote table came without is logged, naming
                # the source (REQ-2400).
                _unregistered = await register_waiting_relationships(_retry_conn, _seed_file)
                if _unregistered:
                    raise ValueError(
                        "; ".join(
                            f"seeded relationship {_rel_id!r} names {_table!r}, which no "
                            "registration holds"
                            for _rel_id, _table in _unregistered
                        )
                    )
                # The products' members naming those tables, held until now (REQ-1634): a name
                # still unregistered fails the boot, naming the product.
                await set_product_members(_retry_conn, _seed_file)

    _mark("source-pools+ingest+remote")

    await _require_org_serves_here(state.org_id)  # REQ-1922
    await _refuse_boot_lane_conflict()
    await _bind_region_stores(state.org_id, PROD, initialise=apply)
    # REQ-1882: the thread that writes this org's audit log runs before a request has a record for
    # it. Its record store is final only here, once the org's region is bound.
    from provisa.audit.writer import audit_writer

    audit_writer().store(state.record_db)
    if apply:
        from provisa.api.model_reload import prune_region_state

        await prune_region_state(state._active_runtime())  # REQ-1922

    # Schema-currency reconcile (REQ-846/932), after the org's regions are bound (REQ-1922: which
    # tables are read here, and which from another region's store, asks for those regions):
    # converge the materialization store's landing tables to config for every MATERIALIZED source
    # and attach their read views — DDL only, no data landed (that is the refresh's job).
    # Best-effort at boot so a store hiccup never bricks startup (matches the live-engine reconcile
    # pattern); materialized sources become queryable once it succeeds.
    # REQ-1619: a deferred boot has no coordinator to issue the DDL on; restore_shared_terminal
    # reconciles them on the shard once it serves.
    if not engine_deferred:
        try:
            _landed = await state.federation_engine.reconcile_landed_tables()
            if _landed:
                log.info(
                    "reconciled %d landed table(s) into the materialization store", len(_landed)
                )
        except Exception:
            log.exception("landed-table schema reconcile failed")
    _mark("reconcile landed tables")

    await _rebuild_schemas(raw_config, cause=rebuild_trace.BOOT)

    # A config view that reads an input the engine cannot read whole fails the load, naming the
    # view and the input. Checked here, not where the view is read from the config: the registry
    # it is checked against (tables, API endpoints) is loaded by the build above.
    # Both spellings of a config view: a ``views:`` / ``materialized_views:`` / materialized
    # relationship entry, and a table entry carrying ``view_sql`` with ``materialize: true``.
    from provisa.mv.readable_inputs import (
        config_table_views,
        report_unreadable_entity_views,
        require_views_readable,
    )

    await require_views_readable(state, _config_views + config_table_views(state, raw_config))
    await report_unreadable_entity_views(state)

    _mark("rebuild_schemas")

    if _seeded_now:
        # REQ-1619: the store is written through the engine, so a deferred boot declares them once
        # it serves; no search runs before that.
        if not defer_to_engine("text embedding tables", _declare_text_embeddings):
            await _declare_text_embeddings()
        _mark("text embedding tables")

    # Initialize hot tables (Phase AD6)
    _load_hot_tables = functools.partial(_init_hot_manager, raw_config)

    # REQ-1619: a hot table is read through the engine, so a deferred boot loads them once it
    # serves; until then every read of one goes to its source.
    if not defer_to_engine("hot tables", _load_hot_tables):
        await _load_hot_tables()

    _mark("hot_tables")

    if apply:
        await _ensure_environment_baselines()

    _mark("prod-baseline")


async def _declare_text_embeddings() -> None:  # REQ-2282
    """Declare the embedding tables of the ``natural_language`` columns the configuration loaded
    into the bound org, so a search before their first refresh finds them. The texts are embedded
    by that refresh, so a start is not slowed by it."""
    from provisa.api.startup_resilience import tolerate_startup_failure
    from provisa.vector.text_runtime import configuration_applied

    with tolerate_startup_failure("the embedding tables of natural_language columns"):
        await configuration_applied(state)


@model_change.commits_itself  # REQ-1524: commits the model it writes itself
async def _ensure_environment_baselines() -> None:
    """Give every environment of the booted org the starting point its history is supposed to have.

    REQ-1543: AN ENVIRONMENT'S LINE IS NEVER STARTED BY AN EDIT. However the environment came to
    exist -- created through the admin API, assembled here from the config file, or restored beside a
    volume that outlived the process that made it -- it is standing on a model from the moment it
    exists, and that model is what its first commit records. Without it the first change somebody
    makes IS the first commit, and undoing that change has no parent to step back to: the change
    would be unundoable precisely because it was the first one, which is not a rule anybody asked
    for.

    So the guarantee is enforced here, against the environments that are actually there, rather than
    only inside the call that creates one. prod is ensured first because an org always has one and
    the org booted from a config file was never handed the registry row ``create_org`` writes.

    It runs at the END of the boot because the model is what is being committed, and the model is not
    finished until the config is loaded and the schemas are built. Idempotent, like the rest of
    provisioning: an environment whose line has already started is left exactly as it is, and an
    unchanged model writes no second commit (REQ-1526).
    """
    from provisa.core.env_repo import ensure_repo, has_branch, write_through
    from provisa.core.env_store import ensure_prod, list_envs
    from provisa.core.environments import PROD, org_schema

    assert state.admin_db is not None
    assert state.model_db is not None
    await ensure_prod(state.admin_db, state.org_id)
    repo = ensure_repo(state.org_id)
    unstarted = [
        row["name"]
        for row in await list_envs(state.admin_db, state.org_id)
        if not has_branch(repo, row["name"])
    ]
    # prod first: a branch created from it is seeded from its tip, so its line has to exist before
    # theirs can continue it rather than root beside it.
    unstarted.sort(key=lambda name: (name != PROD, name))
    for name in unstarted:
        async with state.model_db.acquire() as conn:
            await write_through(
                conn,
                state.admin_db,
                state.org_id,
                name,
                org_schema(state.org_id, name),
                "provisioned",
                None,
            )


class OrgLane(NamedTuple):
    """The admin-plane row that decides how one org's runtime is built."""

    seeded_demo: bool
    isolated_engine: bool
    external_engine: tuple[str, int] | None
    engine_kind: str | None
    engine_url: str | None
    shard: str
    storage_url: str | None


async def _read_org_flags(org_id: str) -> OrgLane:
    """The engine lane of ``org_id``, from the admin plane.

    The org registry is in-memory with no TTL, so after a process restart the per-request router
    must rebuild an org's runtime on first access. ``seeded_demo`` tells it whether to reload the
    demo sources; ``isolated_engine`` whether to bind a dedicated federation engine
    (REQ-1043/REQ-1067); ``external_engine`` is the org's own coordinator when it runs an external
    engine (REQ-1412); ``engine_kind``/``engine_url`` are that engine's kind and DSN when the org
    runs a kind of its own (REQ-1418) — no defaults, the row is authoritative; ``shard`` names the
    shared-lane engine shard that answers this org (REQ-1450), which is what the query-path wake
    brings back up when it has been released; ``storage_url`` is the org's own materialization
    store when it brings one (REQ-1048), which is what takes its bytes off the platform's disk and
    out of the storage quota."""
    from sqlalchemy import select as _select

    from provisa.core.schema_admin import orgs as _orgs

    assert state.admin_db is not None
    async with state.admin_db.acquire() as conn:
        result = await conn.execute_core(
            _select(
                _orgs.c.seeded_demo,
                _orgs.c.isolated_engine,
                _orgs.c.external_engine_host,
                _orgs.c.external_engine_port,
                _orgs.c.engine_kind,
                _orgs.c.engine_url_enc,
                _orgs.c.shard,
                _orgs.c.storage_url_enc,
            ).where(_orgs.c.id == org_id)
        )
        row = result.fetchone()
    if row is None:
        raise KeyError(
            f"org {org_id!r} not found in the admin plane — cannot route a request to it"
        )
    external = (row[2], int(row[3])) if row[2] else None
    # REQ-1418: the DSN is stored encrypted; it is decrypted once here, at build time, rather than
    # per query — the same treatment source DSNs already get on the runtime.
    #
    # REQ-1048: the BYO materialization-store DSN gets exactly the same treatment — encrypted at
    # rest, decrypted once here, carried on the runtime so no write path decrypts per landing.
    from provisa.encryption.runtime import encryption_service
    from provisa.security.redaction import note_credential_parts

    engine_url = None
    if row[5] is not None:
        engine_url = encryption_service().decrypt(bytes(row[5])).decode("utf-8")
        note_credential_parts("engine_url", engine_url)
    storage_url = None
    if row[7] is not None:
        storage_url = encryption_service().decrypt(bytes(row[7])).decode("utf-8")
        note_credential_parts("storage_url", storage_url)
    return OrgLane(bool(row[0]), bool(row[1]), external, row[4], engine_url, row[6], storage_url)


async def ensure_org_encryption(org_id: str) -> None:  # REQ-1574
    """Resolve one org's encryption ring once per process, before any encrypted path reads it.

    Records the answer either way: a ring when the org set a key, ``None`` when it holds none --
    which is a real answer and not a miss, so the org is served the deployment service rather than
    refused.
    """
    from provisa.core.org_encryption import load_org_ring
    from provisa.encryption.runtime import org_encryption_loaded, set_org_encryption

    if org_encryption_loaded(org_id):
        return
    assert state.admin_db is not None, "the admin plane is required to resolve an org's key ring"
    set_org_encryption(org_id, await load_org_ring(state.admin_db, org_id))


async def ensure_serving_runtime(org_id: str, env: str) -> None:  # REQ-1266, REQ-1503
    """Make the runtime an entrypoint is about to bind ready: the deployment org's prod runtime is
    the one the boot built, every other is built here on first use (``ensure_org_runtime``).

    ``env`` has no default: every entrypoint names the environment it serves, decided by the one
    rule (:func:`provisa.api.env_routing.resolve_selected_env`), so none can be served production
    by leaving it out (REQ-1503, REQ-1596)."""
    if org_id == state.org_id and env == PROD:
        return
    await ensure_org_runtime(org_id, env)


async def ensure_org_runtime(
    org_id: str, env: str | None = None, *, model_cloned: bool = False
) -> OrgRuntime:  # REQ-1266
    """Get the org ENVIRONMENT's data-plane runtime, building it (once, under the lock) on a miss.

    The single seam every entrypoint (HTTP middleware AND the pgwire/bolt/flight/gRPC/MCP protocol
    servers) uses to lazily materialize an org's runtime before binding ``current_org``. The
    registry is in-memory with no TTL, so first access after a process restart rebuilds; whether to
    reload the demo sources / bind a dedicated engine is read authoritatively from the admin plane
    (no default).

    REQ-1488/REQ-1529: ``env`` selects WHICH copy of the org's model is served, and each gets its
    own runtime under its own key. The org-level lane flags are the ORG's — an environment is a
    copy of the model, not a second tenant, so a branch runs on the same engine, the same shard and
    the same storage its org does; what differs is the schema it reads and the bindings its sources
    resolve through. ``None`` and ``prod`` are the same environment and the same key.

    ``model_cloned`` (REQ-2006): on a miss the build is a cloned one (build_org_runtime's): the
    environment was provisioned and its model copied a moment ago, in this process, from one this
    release built -- a demo sandbox's Test (synthetic) environment, landed in its open."""

    # REQ-1574: the org's key ring is resolved BEFORE anything reads its encrypted columns --
    # _read_org_flags decrypts the org's engine and storage DSNs, and those were written under
    # whichever key the org holds now.
    from provisa.api.redaction_load import ensure_loaded
    from provisa.core import step_clock

    stepped = f"runtime lookup {runtime_key(org_id, env)}"
    with step_clock.step(f"{stepped}: its encryption ring"):
        await ensure_org_encryption(org_id)

    with step_clock.step(f"{stepped}: its runtime"):
        runtime = await state.org_registry.get_or_build(
            runtime_key(org_id, env),
            lambda _key: build_on_its_lane(org_id, env, model_cloned=model_cloned),
        )
    # REQ-2087: the org's redaction rules and the secrets its model reaches, loaded once.
    with step_clock.step(f"{stepped}: its redaction rules and vault entries"):
        await ensure_loaded(org_id)
    return runtime


async def rebuild_org_runtime(
    org_id: str, env: str | None = None, *, model_cloned: bool = False
) -> OrgRuntime:  # REQ-1266, REQ-1942
    """The org environment's runtime built again in place: what it is built from has changed (a
    Test environment's sources bound to its generated store, REQ-1942). The runtime it replaces
    serves until the new one is registered (``OrgRegistry.rebuild``). Dropped first and built
    after (``invalidate``, then :func:`ensure_org_runtime`), every piece of work bound to the
    environment in between -- the detached wiring and passes of the runtime it replaced, a peer's
    request -- was refused with RuntimeNotBuilt. ``model_cloned`` as :func:`ensure_org_runtime`'s."""
    from provisa.api.redaction_load import ensure_loaded

    await ensure_org_encryption(org_id)
    runtime = await state.org_registry.rebuild(
        runtime_key(org_id, env),
        lambda _key: build_on_its_lane(org_id, env, model_cloned=model_cloned),
    )
    await ensure_loaded(org_id)
    return runtime


async def build_on_its_lane(  # REQ-1266, REQ-1922
    org_id: str, env: str | None, *, model_cloned: bool = False
) -> OrgRuntime:
    """Build the org environment's runtime on the lane its admin-plane row and, in a region
    deployment, its model name: the engine and store it runs on. ``ensure_org_runtime`` builds
    through it, and provisioning builds an org again through it once that build has seeded the
    model a region's lane is read from."""
    lane = await _read_org_flags(org_id)
    # REQ-1621: an environment with an expiry is ephemeral, and the mutation gate reads that off
    # the runtime rather than re-querying the registry per call. PROD never has one, so it is
    # not asked -- the row is the org's oldest and the answer is structural.
    from provisa.core.env_store import get_env

    _ephemeral = False
    # REQ-1942: the environment's data choices, read off the runtime by the query path. PROD
    # has none: it is always real, and its mutations change its own data.
    _data_mode: str | None = None
    _mutation_handling: str | None = None
    if env is not None and env != PROD:
        assert state.admin_db is not None, "the admin plane holds the environment registry"
        _row = await get_env(state.admin_db, org_id, env)
        if _row is None:
            raise KeyError(f"organization {org_id!r} has no environment {env!r}")
        _ephemeral = _row["expires_at"] is not None
        _data_mode, _mutation_handling = _row["data_mode"], _row["mutation_handling"]
    external_engine, engine_kind, engine_url, storage_url = (
        lane.external_engine,
        lane.engine_kind,
        lane.engine_url,
        lane.storage_url,
    )
    # REQ-1922: in a region deployment the org's region names its engine and its materialize
    # store, in its model; the admin-plane row may not name others (refuse_lane_conflict).
    bound = await _region_lane_of(org_id, env or PROD)
    if bound is not None:
        from provisa.core.region_stores import refuse_lane_conflict

        refuse_lane_conflict(
            org_id,
            engine_kind=lane.engine_kind,
            engine_url=lane.engine_url,
            external_engine=lane.external_engine,
            storage_url=lane.storage_url,
        )
        external_engine, engine_kind, engine_url = bound.endpoint, bound.kind, bound.url
        storage_url = bound.materialize_url
    return await build_org_runtime(
        org_id,
        env=env or PROD,
        ephemeral=_ephemeral,
        include_demo=lane.seeded_demo,
        isolated_engine=lane.isolated_engine,
        external_engine=external_engine,
        engine_kind=engine_kind,
        engine_url=engine_url,
        shard=lane.shard,
        storage_url=storage_url,
        data_mode=_data_mode,
        mutation_handling=_mutation_handling,
        model_cloned=model_cloned,
    )


def _bind_boot_engine(raw_config: dict) -> None:
    """REQ-1922: bind the boot org's engine to the engine store its region names in the config
    file, the same external-engine lane every other org in a region deployment is built on
    (``ensure_org_runtime``). A no-op with no platform regions: the deployment's engine serves it
    as today."""
    from provisa.core.region_stores import region_lane
    from provisa.core.regions import OrgRegion, StoreConfig

    bound = region_lane(
        "the boot org",
        [OrgRegion.model_validate(r) for r in raw_config.get("regions") or []],
        [StoreConfig.model_validate(s) for s in raw_config.get("stores") or []],
    )
    if bound is None:
        return
    from provisa.federation.engine import build_engine
    from provisa.federation.runtime import EngineRuntime

    rt = state._active_runtime()
    lane = (bound.endpoint, bound.kind, bound.url, bound.materialize_url)
    held = (rt.engine_endpoint, rt.engine_kind, rt.engine_url, rt.storage_url)
    if rt.isolated_engine and held == lane:
        return  # a re-applied config naming the same lane: its engine serves on
    if rt.federation_engine is not None:
        # REQ-1316: closed with whatever its work opened on it; nothing reaches it once replaced.
        rt.federation_engine.close()
    rt.isolated_engine = True
    rt.engine_endpoint = bound.endpoint
    rt.engine_kind = bound.kind
    rt.engine_url = bound.url
    # REQ-1048 precedence: the org's own store first (provisa/storage/byo.py).
    rt.storage_url = bound.materialize_url
    rt.federation_engine = EngineRuntime(build_engine(bound.kind), state)
    rt.federation_engine.engine.pin_materialize_store(bound.materialize_url)
    rt.federation_engine.bind_terminal()


async def _refuse_boot_lane_conflict() -> None:
    """REQ-1922: the boot org's admin-plane row may not name an engine or store beside its
    region (read once the platform plane is up)."""
    from provisa.core import process_region
    from provisa.core.region_stores import refuse_lane_conflict
    from provisa.core.regions import DEFAULT_REGION

    if process_region.region() == DEFAULT_REGION:
        return
    lane = await _read_org_flags(state.org_id)
    refuse_lane_conflict(
        state.org_id,
        engine_kind=lane.engine_kind,
        engine_url=lane.engine_url,
        external_engine=lane.external_engine,
        storage_url=lane.storage_url,
    )


async def _region_lane_of(org_id: str, env: str):
    """REQ-1922: the engine and materialize store the org's model names for this node's region,
    read from its model store before its runtime (and so its engine) is built. None with no
    platform regions."""
    from provisa.core import process_region
    from provisa.core.region_stores import region_lane
    from provisa.core.regions import DEFAULT_REGION
    from provisa.core.repositories.region import list_regions, list_stores

    if process_region.region() == DEFAULT_REGION:
        # REQ-1922 amendment: the one implicit region names no engine; the lane decides as today.
        return None
    async with org_model_store(org_id, env) as model_db:
        async with model_db.acquire() as conn:
            regions, stores = await list_regions(conn), await list_stores(conn)
    return region_lane(org_id, regions, stores)


@asynccontextmanager
async def org_model_store(org_id: str, env: str):
    """REQ-1922: the model store of ``org_id``'s environment ``env``, opened without building the
    org's runtime: what the platform reads and writes of an org that this node may not serve (its
    regions and stores). Its writes are committed to that environment's model (REQ-1524)."""
    from provisa.core.config_loader import load_control_plane
    from provisa.core.database import Capabilities, create_engine_from_url
    from provisa.core.environments import org_schema
    from provisa.core.model_change import ModelPlane

    shared = state.tenant_engine
    assert shared is not None, "tenant engine not built; _init_control_planes must run first"
    # A not-schema-capable backend keeps each org in its own file (see build_org_runtime).
    owned = None
    if not Capabilities.for_dialect(shared.dialect.name).schemas:
        cp = load_control_plane(config_path_str())
        owned = create_engine_from_url(cp.resolved_tenant_url(), pool_size=1, max_overflow=0)
    try:
        yield Database(
            owned or shared,
            name="org-model",
            search_path=org_schema(org_id, env),
            model=ModelPlane(org_id, env),
            holds="model",
        )
    finally:
        if owned is not None:
            owned.dispose()


async def _sandbox_store(org_id: str, env: str, storage_url: str | None) -> str:
    """REQ-2006, REQ-2068: the store a demo sandbox's or template's engine lands in: the file in
    its folder (REQ-1992), or on the regions sandbox tier the store its region names (its own
    schemas in that region's PostgreSQL). Asked once its model is loaded: a template's first build
    loads the model that names its region's store."""
    from provisa.api.demo_region_seed import regional
    from provisa.federation.engine import embedded_store_dsn

    if not regional():
        return embedded_store_dsn(org_id)
    if storage_url is not None:
        return storage_url
    bound = await _region_lane_of(org_id, env)
    return embedded_store_dsn(org_id) if bound is None else bound.materialize_url


async def _bind_region_stores(org_id: str, env: str, *, initialise: bool) -> None:
    """REQ-1922: once the org's model is loaded, its state and record handles are bound to the
    stores the model names for this node's region (a no-op with no platform regions)."""
    from provisa.core.config_loader import load_control_plane
    from provisa.core.database import OrgStores
    from provisa.core.region_stores import bind_region_stores

    assert state.model_db is not None  # opened with the runtime, before its model was loaded
    cp = load_control_plane(config_path_str())
    await _bind_region_cache(org_id)
    from provisa.core.region_stores import bind_foreign_regions

    state._active_runtime().foreign_regions = await bind_foreign_regions(
        org_id, env, state.model_db, pool_size=cp.pool_min, max_overflow=cp.max_overflow
    )
    state.model_db, state.tenant_db, state.record_db = await bind_region_stores(
        org_id,
        env,
        OrgStores(state.model_db, state.tenant_db, state.record_db),
        pool_size=cp.pool_min,
        max_overflow=cp.max_overflow,
        schema_sql=(Path(__file__).parent.parent / "core" / "schema.sql").read_text(),
        initialise=initialise,
    )
    from provisa.api import graph_session_cache

    assert state.tenant_db is not None
    graph_session_cache.listen(state.tenant_db)  # the region's state store (REQ-2176)
    from provisa.api.region_ops_views import RECORD, STATE, lay_out, table_catalogs

    if initialise and table_catalogs():
        # The ops views that read only the region's record, or only its state, where those are.
        assert state.record_db is not None and state.tenant_db is not None
        await lay_out(state.record_db, RECORD)
        await lay_out(state.tenant_db, STATE)


_region_caches: dict[str, tuple[Any, Any]] = {}


async def _bind_region_cache(org_id: str) -> None:
    """REQ-1922: the org's response cache and Hot counts are kept on the cache store its region
    names (one client per store URL in this process). With no platform regions the runtime keeps
    none of its own and is served the deployment's (AppState._cache_runtime)."""
    from provisa.cache.store import NoopCacheStore, RedisCacheStore
    from provisa.core import settings_registry
    from provisa.core.region_stores import region_lane
    from provisa.core.repositories.region import list_regions, list_stores
    from provisa.federation.replica_hot import HotCounts

    assert state.model_db is not None  # opened with the runtime, before its model was loaded
    async with state.model_db.acquire() as conn:
        regions, stores = await list_regions(conn), await list_stores(conn)
    lane = region_lane(org_id, regions, stores)
    if lane is None:
        return
    if lane.cache_url not in _region_caches:
        store = (
            RedisCacheStore(lane.cache_url)
            if settings_registry.value("cache.enabled")
            else NoopCacheStore()
        )
        _region_caches[lane.cache_url] = (store, HotCounts(lane.cache_url))
    rt = state._active_runtime()
    rt.response_cache_store, rt.hot_counts = _region_caches[lane.cache_url]


async def _bind_region_stores_before_reset(org_id: str, env: str) -> None:
    """REQ-1922: a demo's model is removed before its configuration is applied, and what a removed
    table leaves in the org's state store goes with it. On a node of a region that store is the
    region's, so it is bound before the reset -- a second build of a demo org (its provisioning's
    on its lane, or after a restart) resets a model that names it. A first build has no model to
    remove; its stores are bound once the model names them."""
    if await _model_selects_this_region():
        await _bind_region_stores(org_id, env, initialise=True)


async def _model_selects_this_region() -> bool:
    """Whether the bound org's model, as it stands, selects the region this node serves (False
    with no platform regions, and for a model that names none yet)."""
    from provisa.core import process_region
    from provisa.core.regions import DEFAULT_REGION
    from provisa.core.repositories.region import list_regions

    region = process_region.region()
    if region == DEFAULT_REGION:
        return False
    assert state.model_db is not None
    async with state.model_db.acquire() as conn:
        return any(r.id == region for r in await list_regions(conn))


async def _require_org_serves_here(org_id: str) -> None:
    """REQ-1922: a node serves its region of every org that selects it; an org whose model does
    not select this node's region is refused here, by name, before its schemas are built."""
    from provisa.core import process_region
    from provisa.core.repositories.region import require_serves_here

    # Both callers run after the org's control plane is up and its model loaded into it.
    assert state.model_db is not None
    async with state.model_db.acquire() as conn:
        await require_serves_here(conn, org_id, process_region.region())


async def _load_build_domains(conn: Any) -> list[dict]:
    """The domains the schema build names from: id, description and the stored ``graphql_alias``
    that ``domain_alias_map`` takes as the domain's own (REQ-471)."""
    rows = await conn.execute_core(
        select(_domains_t.c.id, _domains_t.c.description, _domains_t.c.graphql_alias)
    )
    return [dict(r._mapping) for r in rows.fetchall()]


async def _unbound_sources(conn: Any) -> set[str]:
    """The ids of the environment's sources with no connection (REQ-1491, REQ-1942): they get no
    pool, because an empty host is not an absent one. Every other source's connection is the
    environment's own row -- given in it or copied from its parent -- and nothing is resolved
    through the parent. A source bound to a synthetic store is among them: its tables are read
    from the store by the engine, never through a connection of the source's own."""
    from provisa.core.env_classes import BINDING_COLUMN, SYNTHETIC, UNBOUND
    from provisa.core.schema_org import sources as sources_t

    result = await conn.execute_core(
        select(sources_t.c.id).where(sources_t.c[BINDING_COLUMN].in_((UNBOUND, SYNTHETIC)))
    )
    return {r[0] for r in result.fetchall()}


async def build_org_runtime(
    org_id: str,
    *,
    env: str = PROD,
    ephemeral: bool = False,
    data_mode: str | None = None,
    mutation_handling: str | None = None,
    include_demo: bool = False,
    isolated_engine: bool = False,
    external_engine: tuple[str, int] | None = None,
    engine_kind: str | None = None,
    engine_url: str | None = None,
    shard: str = "",
    storage_url: str | None = None,
    model_cloned: bool = False,
    provisioned: bool = False,
    carried_views: list[dict] | None = None,
) -> OrgRuntime:  # REQ-1266, REQ-1524
    """Build the org's runtime (``_build_org_runtime``) as one model change.

    A build writes the org's model — its role grants, the built-in and demo rows it loads — and
    it is reached from every surface: an HTTP request (whose change it joins), a protocol server
    or a background job (none open one). Every model change commits (REQ-1524), so the build
    opens its own scope; under an outer one it is part of that one.

    ``model_cloned`` (REQ-2006): the org's schema was provisioned and its model cloned, a moment
    ago in this process, from an org this release built -- a demo sandbox's first build, from its
    template. The built-in seed makes only what the clone cannot carry
    (startup_seed._seed_built_in_sources).

    ``provisioned``: the org's schema was created a moment ago, in this process
    (orgs_router._provision_org_task), and holds none of the built-in views, which the seed makes
    as one script.

    ``carried_views`` (REQ-2006): the view builds carried into the org's store with their rows
    before this build (demo_replicas.copy_built_views_to_sandbox, a demo sandbox's first build):
    each view is registered fresh by the build itself (MVRegistry.carry).

    Whether the schema's script runs is the schema's own answer: its layout stamp
    (_set_up_org_schema).

    ``include_demo``: the org was created with the deployment's demo, whichever of its environments
    is built. Only prod's build reloads the demo's model."""
    async with model_change.scope(f"build org {org_id}/{env}"):
        return await _build_org_runtime(
            org_id,
            env=env,
            ephemeral=ephemeral,
            data_mode=data_mode,
            mutation_handling=mutation_handling,
            include_demo=include_demo,
            isolated_engine=isolated_engine,
            external_engine=external_engine,
            engine_kind=engine_kind,
            engine_url=engine_url,
            shard=shard,
            storage_url=storage_url,
            model_cloned=model_cloned,
            provisioned=provisioned,
            carried_views=carried_views,
        )


def _stop_org_servers(org_id: str) -> None:
    """REQ-1992: stop the org's connector servers on this node, before its folder's files move."""
    from provisa.federation.pgwire_replica import stop_org_servers

    stop_org_servers(org_id)


def _shares_an_embedded_store(org_id: str, storage_url: str | None) -> bool:
    """Whether ``org_id`` would otherwise land in the deployment engine's embedded DuckDB store:
    an org other than the deployment's, on the deployment's DuckDB engine, with no store of its
    own and none configured (REQ-1992: that store is one file per org)."""
    from provisa.federation.engine import configured_materialize_url

    if org_id == state.org_id or storage_url is not None:
        return False
    shared = state._default_runtime().federation_engine
    if shared is None or shared.engine.name != "duckdb":
        return False
    return configured_materialize_url() is None


class _BuildClock:
    """Each step of a runtime's build that was slow, at WARNING as a hosted tier logs: an open is
    told apart by its "its runtime" stage alone, and that is its longest (REQ-2006)."""

    _SLOW_S = 2.0

    def __init__(self, key: str) -> None:
        self._key = key
        self._since = time.monotonic()

    def mark(self, step: str) -> None:
        from provisa.core import step_clock

        now = time.monotonic()
        # Every step, while an act times each of its steps (a demo sandbox's open).
        step_clock.took(f"runtime build {self._key}: {step}", now - self._since)
        if now - self._since >= self._SLOW_S:
            logging.getLogger(__name__).warning(
                "runtime of %s: %s took %.1fs", self._key, step, now - self._since
            )
        self._since = now


async def _set_up_org_schema(org_id: str, env: str) -> None:
    """The org environment's schema as a build leaves it, in the model store bound now: its
    ``schema.sql`` and audit schema unless its layout stamp says they are current
    (org_provisioning.lay_out_schema), then its tenancy role grants, every time. A rebuild beside a
    live runtime's reads (an org's region-lane build, REQ-1922) finds the schema current and takes
    no lock its readers wait on."""
    from provisa.core.db import apply_tenancy_role_grants
    from provisa.core.org_provisioning import lay_out_schema

    schema_sql_path = Path(__file__).parent.parent / "core" / "schema.sql"
    if not schema_sql_path.exists():
        raise RuntimeError(f"control-plane schema.sql missing from the package: {schema_sql_path}")
    model_db = state.model_db
    assert model_db is not None, "the org's model store is opened before its schema is set up"
    await lay_out_schema(model_db, schema_sql_path.read_text(), org_id, env)
    # REQ-1337: org_admin holds platform_settings only in a single-tenant deployment.
    # REQ-1623: asserted in the environment being built, whose roles table is its own.
    await apply_tenancy_role_grants(model_db, org_id, multitenancy=state.multitenancy, env=env)


async def _withdrawn_sources(state: Any) -> frozenset[str]:
    """REQ-1921: the withdrawn sources of the bound org, read from its model store."""
    from provisa.core.repositories import source as source_repo

    assert state.model_db is not None
    async with state.model_db.acquire() as conn:
        return await source_repo.withdrawn_ids(conn)


async def _build_org_runtime(
    org_id: str,
    *,
    env: str = PROD,
    ephemeral: bool = False,
    data_mode: str | None = None,
    mutation_handling: str | None = None,
    include_demo: bool = False,
    isolated_engine: bool = False,
    external_engine: tuple[str, int] | None = None,
    engine_kind: str | None = None,
    engine_url: str | None = None,
    shard: str = "",
    storage_url: str | None = None,
    model_cloned: bool = False,
    provisioned: bool = False,
    carried_views: list[dict] | None = None,
) -> OrgRuntime:  # REQ-1266
    """Build (or rebuild) the per-org data-plane runtime for ``org_id`` and register it.

    Registers an empty :class:`OrgRuntime` FIRST so the ``AppState`` property shims route every
    build-time ``state.X`` write into it, binds the ``current_org`` ContextVar, then replays the
    per-org subset of the startup build against that runtime: tenant plane (a ``Database`` scoped
    to ``org_<id>`` + ``schema.sql`` + audit schema), the built-in source rows, optionally the demo
    config (its sources land under org-prefixed engine catalogs — REQ-1266), the direct source
    pools, PK resolution, and the per-role compiled schemas.

    Genuinely-global state (``admin_db``, ``federation_engine``, auth/cache/encryption config,
    ``state.config``, ``state.org_id``) is owned by :func:`_load_and_build` and reused as-is — this
    never re-runs it and never mutates ``state.org_id`` (the default/bootstrap org). For the
    default org itself, startup builds the runtime directly through the shims; calling this again
    for the default org is a safe rebuild.
    """
    from provisa.api.sandbox_tier import require_this_tier
    from provisa.api.startup_seed import (
        _resolve_pk_from_sources,
        _seed_built_in_sources,
        _track_config_foreign_keys,
    )
    from provisa.core.config_loader import load_control_plane
    from provisa.core.region_stores import open_org_stores

    # REQ-2006: a demo sandbox's runtime opens its DuckDB file, so it is built by the sandbox tier
    # alone, and an ordinary org's never by the sandbox tier.
    require_this_tier(org_id)
    clock = _BuildClock(runtime_key(org_id, env))
    from provisa.security.sandbox_egress import confined

    if confined(org_id):
        # REQ-2006: what its demo declares is reached; any other destination must be public.
        from provisa.api.demo_templates import record_demo_destinations

        await record_demo_destinations(org_id)
    else:
        # An ordinary org created with the deployment's demo: the demo's sources are the
        # operator's and reach what they name; the org's own are held as any (REQ-2006).
        from provisa.security.sandbox_egress import forget, set_seeded_demo

        # What the org may reach is the org's, not one environment's: each build records the same.
        if include_demo:
            set_seeded_demo(org_id, state.seed_config.sources)
        else:
            forget(org_id)

    # A demo's model is rebuilt from its configuration in prod alone: an environment's is copied
    # from prod when it is made, and then is its own -- a Test (synthetic) one's generated dataset
    # and bindings with it (REQ-1942).
    reload_demo = include_demo and env == PROD

    from provisa.core.org_tier import read_org_tier

    rt = OrgRuntime(
        org_id=org_id,
        env=env,
        ephemeral=ephemeral,
        data_mode=data_mode,
        mutation_handling=mutation_handling,
        # REQ-2284: names the Trino resource group the org's statements run in.
        tier=await read_org_tier(org_id),
        tier_read=True,
    )
    if carried_views:
        # REQ-2006: registered fresh as the schema build registers them (app_rebuild): the
        # after-answer pass and the lifecycle wiring run detached from this build, and either
        # could read a carried view before a mark made after the build.
        rt.mv_registry.carry(carried_views)
    key = runtime_key(org_id, env)
    # REQ-1448: sampled BEFORE the CREATE CATALOG statements below are issued, not after. A shard
    # that restarts part-way through this build must leave the runtime stamped with the OLD
    # generation, so the next query rebuilds it; stamping afterwards would record the new
    # coordinator as holding catalogs that were issued to the one it replaced.
    from provisa.federation.engine_wake import generation as _engine_generation

    # REQ-1448: an org on a shard this control plane operates is built against a coordinator that is
    # serving: _seed_built_in_sources below resolves the engine endpoint to write it into the org's
    # built-in source rows, and the catalog statements dial it. REQ-1619: the build never waits for
    # one. A cold shard is minutes of node provision, or never comes when the cluster has no
    # capacity, and this build is behind a sign-in, every page of the org, and the start itself
    # (the sandbox org's administrators are seated through it) -- none of which read the engine.
    # With no shard serving the build is deferred as the boot's is (_load_and_build): the engine
    # steps below are skipped, the generation is left unstamped, and the runtime is built again
    # with its catalogs once the engine serves (engine_wake.finish_deferred_build), or by the first
    # query, which waits for the wake. An org on its own coordinator (REQ-1412/1418) is not served
    # by a shard this control plane operates, so there is nothing here to ask about.
    effective_shard = shard
    engine_deferred = False
    if external_engine is None and engine_url is None:
        from provisa.federation.k8s_provisioner import provisioning_available

        if provisioning_available():
            from provisa.federation.engine_wake import (
                boot_shard,
                restore_replaced_terminal,
                shard_serves,
            )

            if isolated_engine:
                # REQ-1510: a dedicated engine is a shard of its own, woken at the size the org's
                # plan sells. ``shard`` stays the org's SHARED-lane placement in the admin plane
                # (REQ-1450) — what the runtime records is the shard that actually answers it, which
                # is what the query path wakes and stamps generations against.
                from provisa.federation.k8s_provisioner import isolated_shard

                effective_shard = isolated_shard(org_id)
                engine_deferred = not await shard_serves(effective_shard)
            else:
                # The shared terminal, which this build's statements go out over, is the control
                # plane's own shard's.
                engine_deferred = not (
                    await shard_serves(shard or boot_shard()) and await shard_serves(boot_shard())
                )
            # REQ-1448: a shard that went and came back is a NEW coordinator, and this build's own
            # CREATE CATALOG statements go out over the SHARED terminal — which is still connected
            # to the pod that was released while the lane sat idle. ensure_engine_awake restores it,
            # but that runs at _execute_plan, after this build; without the restore here the build
            # itself dials the released pod IP and every source registration times out before any
            # query is ever dispatched. The default org owns the terminal and is stamped by boot, so
            # it is not restored from inside its own rebuild.
            if (
                # REQ-1510: an isolated org issues its catalogs over its OWN terminal, so the shared
                # one is neither used by this build nor restored by it.
                not isolated_engine
                and not engine_deferred
                and org_id != state.org_id
                and state.org_registry.get(state.org_id) is not None
            ):
                await restore_replaced_terminal(state)

    rt.shard = effective_shard
    if not engine_deferred:
        rt.engine_generation = _engine_generation(effective_shard)
    # REQ-1048: recorded before anything below can materialize, since materialize_store() reads it
    # off the bound runtime to decide whose disk the org's bytes land on.
    rt.storage_url = storage_url
    # Resolved to this runtime by this build alone until it is complete (OrgRegistry.begin_build).
    build = state.org_registry.begin_build(key, rt)
    token = set_current_org(org_id)
    env_token = set_current_env(env)
    try:
        # REQ-1992: the org's folder on this node, ready before anything writes for it.
        from provisa.core import org_files

        await org_files.prepare(org_id, state.admin_db, _stop_org_servers)
        from provisa.api.sandbox_tier import is_sandbox_tier_org

        if is_sandbox_tier_org(org_id):
            # REQ-2006: every demo sandbox and demo template runs on an in-process DuckDB of its
            # own, pinned to the file in its folder (REQ-1992), whatever engine the deployment's
            # orgs run on: the isolated-org seam (native_backend._attach_registered) lets an org
            # that owns its runtime run a native kind. This process is the only one that opens
            # the file (sandbox_tier.require_this_tier, above).
            from provisa.api.sandbox_tier import SANDBOX_ENGINE_KIND
            from provisa.federation.engine import build_engine
            from provisa.federation.runtime import EngineRuntime

            from provisa.core import settings_registry

            rt.isolated_engine = True
            rt.federation_engine = EngineRuntime(build_engine(SANDBOX_ENGINE_KIND), state)
            # Its store is pinned once its model is loaded (_sandbox_store, below): the engine
            # attaches it at its first landing, which the model's load does not make.
            rt.federation_engine.engine.memory_limit = int(
                settings_registry.value("sandbox.memory_limit")
            )
            rt.federation_engine.engine.temp_org = org_id
            rt.federation_engine.bind_terminal()
        elif external_engine is not None or engine_url is not None:
            # REQ-1412: the org runs its OWN coordinator. Same dedicated-EngineRuntime shape as an
            # isolated org — what changes is where the terminal points, which terminal_conn_kwargs
            # reads back off the runtime (state.active_engine_endpoint) instead of resolving the
            # deployment's shared or SaaS-dedicated host. Recorded BEFORE bind_terminal, which
            # reads it.
            #
            # REQ-1418: an external engine is addressed EITHER by an endpoint (a Trino coordinator)
            # OR by a DSN (Databricks, Snowflake, BigQuery, ClickHouse, Fabric, Synapse, any
            # SQLAlchemy URL), which is why either one alone puts the org on this lane. engine_kind
            # picks which of the twelve builders answers; None keeps the deployment's kind, so an
            # org that only moved its endpoint is unaffected.
            from provisa.federation.engine import build_engine
            from provisa.federation.runtime import EngineRuntime

            rt.isolated_engine = True
            rt.engine_endpoint = external_engine
            rt.engine_kind = engine_kind
            rt.engine_url = engine_url
            rt.federation_engine = EngineRuntime(build_engine(engine_kind), state)
            if storage_url is not None:
                # REQ-1922: the lane's engine lands in the lane's store, whoever its first user is.
                rt.federation_engine.engine.pin_materialize_store(storage_url)
            rt.federation_engine.bind_terminal()
        elif not isolated_engine and _shares_an_embedded_store(org_id, storage_url):
            # REQ-1992: an embedded DuckDB store is one file per org, in the org's folder. The
            # deployment's engine holds the deployment org's file attached for its lifetime, so
            # every other org on an embedded deployment runs its own in-process DuckDB pinned to
            # its own file.
            from provisa.federation.engine import build_engine, embedded_store_dsn
            from provisa.federation.runtime import EngineRuntime

            rt.isolated_engine = True
            rt.federation_engine = EngineRuntime(build_engine(), state)
            rt.federation_engine.engine.pin_materialize_store(embedded_store_dsn(org_id))
            rt.federation_engine.engine.temp_org = org_id
            rt.federation_engine.bind_terminal()
        elif isolated_engine:
            # REQ-1043/REQ-1067/REQ-1244: this org runs on its OWN federation engine. Bind a
            # dedicated EngineRuntime BEFORE any source registration below, so the org's catalogs
            # land on ITS engine, never the shared one. The engine kind is the deployment's
            # (build_engine); a Trino engine targets the org's dedicated coordinator
            # (isolated_engine_endpoint), a native engine is a fresh in-process instance —
            # inherently isolated. bind_terminal stores connection kwargs WITHOUT connecting: the
            # dedicated cluster sleeps between sessions (idle-stop, same as the shared engine's
            # front door) and only real traffic — the first query's lazy connect — wakes it.
            from provisa.federation.engine import build_engine
            from provisa.federation.runtime import EngineRuntime

            rt.isolated_engine = True
            rt.federation_engine = EngineRuntime(build_engine(), state)
            if storage_url is not None:
                # REQ-1048: the org's own store, whoever the engine's first user is.
                rt.federation_engine.engine.pin_materialize_store(storage_url)
            rt.federation_engine.engine.temp_org = org_id
            if not engine_deferred:
                rt.federation_engine.bind_terminal()
        from provisa.federation.k8s_provisioner import provisioning_available as _provisions

        if not _provisions():
            # Outside provisioning the generation is the start of the coordinator this org's
            # catalogs go out over (catalog.store=memory loses them when it restarts), sampled here,
            # in the org's context and with its terminal bound, before any is issued.
            from provisa.federation.engine_wake import coordinator_generation

            rt.engine_generation = await coordinator_generation(state)
        # Tenant plane for THIS org: its own Database scoped to org_<id>. The platform/admin plane
        # (state.admin_db) is global and already up — never rebuilt here.
        config_path = config_path_str()
        cp = load_control_plane(config_path)
        # REQ-1316: reuse the process-wide tenant engine. Database.acquire() issues this org's
        # search_path on every checkout, so the org boundary is the handle, not the pool. Building
        # an engine per org multiplies open connections by tenant count against ONE server and
        # exhausts max_connections (the "remaining connection slots are reserved" failure).
        tenant_engine = state.tenant_engine
        assert tenant_engine is not None, (
            "tenant engine not built; _init_control_planes must run first"
        )
        # REQ-1488: the environment IS the schema. Every repository query this runtime issues goes
        # through this handle, so scoping it here is what makes an unmodified repository query read
        # the branch's copy of the model rather than prod's.
        from provisa.core.model_change import ModelPlane

        state.model_db, state.tenant_db, state.record_db = open_org_stores(
            org_schema(org_id, env), ModelPlane(org_id, env), model_engine=tenant_engine
        )

        await _set_up_org_schema(org_id, env)
        clock.mark("its schema")

        # REQ-1349: this org's settings rows, read once here and refreshed by the settings router
        # when the org writes one. The query path (response-cache TTL, large-result redirect)
        # reads them off the runtime, so a control-plane round trip per query is not on that path.
        # REQ-1914: read with the ``settings`` stamp they were loaded at, which this worker's
        # config watcher compares.
        from provisa.api.model_reload import load_org_settings

        await load_org_settings(rt)

        host, port, database, username, _pw = cp.tenant_parts()
        assert database, "control_plane.tenant_url must specify a database"
        await _seed_built_in_sources(
            host or "",
            port,
            database,
            username or "",
            org_id=org_id,
            env=env,
            cloned=model_cloned,
            provisioned=provisioned,
            engine_addressable=not engine_deferred,
        )
        clock.mark("its built-in sources")
        state.source_dsns["provisa-admin"] = colocation_key(
            host or "", port, database, username or "", _pw or ""
        )

        # REQ-1919 (DEMO ORGANISATIONS ARE THEIR CONFIG): a demo organisation is defined by its
        # demo configuration — the deployment's file — and every build of its runtime rebuilds its
        # model from that configuration (its model removed, then the configuration applied), so a
        # demo starts exactly as its configuration says; what is changed in it lasts until its next
        # build. Every other organisation's store owns its model: nothing is applied here. Every
        # organisation's runtime reads its model from its own store, and its sources are issued
        # under org-prefixed engine catalogs (source_catalogs), so identically-named sources across
        # orgs never collide in the shared coordinator.
        # REQ-1266, REQ-2006: the build's domain-policy window. The build sets the org's own domain
        # mode, from its settings only (REQ-1327), reads its model and compiles its schemas under it;
        # a demo's rebuild applies its configuration under the mode that configuration states, which
        # it then holds as its own settings. The policy is keyed by the org, which every runtime of
        # its environments shares, so the window is the build's alone (domain_policy.staged): two
        # builds of one org's environments at once (a sandbox's open) each read their own, the
        # org's requests meanwhile read its settled one, and the org's is written once, at the end.
        from provisa.core.org_settings import own_domain_policy

        with domain_policy.staged():
            domain_policy.configure(*own_domain_policy(rt.settings_overrides))
            if state.raw_config is not None:
                assert state.model_db is not None and state.seed_config is not None
                from provisa.core.secrets_store import bound_to_request_org

                seed = state.seed_config
                from provisa.core.demo_secrets import launched_directory

                seed_directory = launched_directory(Path(config_path))
                from provisa.api.sandbox_tier import is_template_org

                if is_template_org(org_id):
                    # REQ-2006: a demo's template org is the demo organisation of that demo, rebuilt
                    # from the named demo's own configuration rather than the deployment's file.
                    from provisa.api.demo_templates import demo_of_template, template_seed

                    seed = template_seed(org_id)
                    seed_directory = demo_of_template(org_id).directory
                if reload_demo:
                    # REQ-2095: the secrets the configuration names, in the org's vault before it loads.
                    from provisa.core.demo_secrets import seed as seed_secrets

                    assert state.admin_db is not None, (
                        "the platform plane is up before any org runtime"
                    )
                    await seed_secrets(state.admin_db, org_id, seed_directory)
                    await _bind_region_stores_before_reset(org_id, env)
                async with state.model_db.acquire() as conn:
                    if reload_demo:
                        # The org's catalog names the registrations resolve under (REQ-1266).
                        _populate_source_catalog_names(seed)
                        async with bound_to_request_org():
                            if is_template_org(org_id):
                                from provisa.api.demo_templates import rebuild_template

                                await rebuild_template(
                                    seed_directory, seed, conn, state.federation_engine
                                )
                            else:
                                await rebuild_from_config(seed, conn, state.federation_engine)
                        if is_template_org(org_id):
                            from provisa.api.demo_templates import write_declared_settings

                            await write_declared_settings(state.model_db, seed)
                        else:
                            # REQ-1327: a demo organisation is its configuration, its naming too:
                            # the file's naming is the org's own settings, as at the default org's
                            # seed, so every node builds the org with one schema.
                            from provisa.core.org_settings import write_declared_naming

                            await write_declared_naming(conn, seed)
                        from provisa.api.model_reload import load_org_settings as _reload

                        await _reload(rt)
                        # The rebuild's apply set the configuration's mode: the org's own again.
                        domain_policy.configure(*own_domain_policy(rt.settings_overrides))
                    # REQ-2147 (amended 2026-12-21): the kinds' terms kept in step with the kinds,
                    # once the model is read (a demo's was just rebuilt from its file).
                    from provisa.profiler import kind_terms

                    await kind_terms.seed(conn)
                    from provisa.core import config_stamp

                    # REQ-1914: the stamp before the sources its connections are made from.
                    pools_made_at = (await config_stamp.read_on(conn))[config_stamp.MODEL]
                    async with bound_to_request_org():
                        org_config = await store_config(state.raw_config, conn)
                    unbound: set[str] = set()
                    if env != PROD:
                        # REQ-1942: an unbound source is reached through no connection.
                        unbound = await _unbound_sources(conn)
                # Populate the org-prefixed catalog-name map FIRST so the physical registration
                # attaches each source under the org's own catalog name (not the bare, default-org
                # name) — the cross-org collision guard (REQ-1266).
                _populate_source_catalog_names(org_config)
                from provisa.federation.replica_routing import kept_sources

                # REQ-2031: a source all of whose tables never expire and have landed is never
                # contacted: no engine catalog, no pool, no credential.
                # REQ-1921: nor a withdrawn source: no engine attaches it, it has no pool.
                kept = await kept_sources(state)
                unserved = unbound | await _withdrawn_sources(state)
                rt.kept_unconnected = set(kept - unserved)
                uncontacted = unserved | kept
                failed_catalogs = []
                if not engine_deferred:
                    async with bound_to_request_org():
                        failed_catalogs = await attach_store_sources(
                            org_config.model_copy(
                                update={
                                    "sources": [
                                        s for s in org_config.sources if s.id not in uncontacted
                                    ]
                                }
                            ),
                            state.federation_engine,
                            catalog_names=rt.source_catalogs,
                            made_at=pools_made_at,
                        )
                # REQ-1448: this build IS the repair a wake performs — a source whose catalog did not
                # come back leaves the org dispatching at a coordinator that has never heard of it, and
                # the next query answers a raw CATALOG_NOT_FOUND naming the source rather than the wake.
                # Fail the build so the caller sees the wake failure and the registry keeps no
                # half-built runtime (the except below drops it).
                if failed_catalogs:
                    raise RuntimeError(
                        f"org {org_id!r}: {len(failed_catalogs)} source catalog(s) could not be issued "
                        f"on its engine: {', '.join(sorted(failed_catalogs))}"
                    )
                # REQ-1491: a source reached through no connection gets no pool (nor, REQ-2031, one
                # that is never contacted).
                await _build_source_pools_and_enums(
                    org_config.model_copy(
                        update={
                            "sources": [s for s in org_config.sources if s.id not in uncontacted]
                        }
                    ),
                    made_at=pools_made_at,
                )
                await _resolve_pk_from_sources()
                if reload_demo:
                    # REQ-2400: the relationships the demo's foreign keys give, once its pools exist.
                    await _track_config_foreign_keys(org_config)
            clock.mark("its sources")

            await _require_org_serves_here(org_id)  # REQ-1922
            await _bind_region_stores(org_id, env, initialise=True)
            from provisa.api.model_reload import prune_region_state

            await prune_region_state(rt)  # REQ-1922
            if is_sandbox_tier_org(org_id):
                rt.federation_engine.engine.pin_materialize_store(
                    await _sandbox_store(org_id, env, storage_url)
                )

            # REQ-2006: for a cloned sandbox env, copy compiled schema from the sandbox's PROD runtime
            # instead of running _rebuild_schemas (~6 s per env → ~0.5 s, J1157b).  PROD is always
            # built before the env builds (_environments in demo_sandbox.py), so the registry holds it.
            if model_cloned and env != PROD:
                _prod_key = runtime_key(org_id, PROD)
                _prod_rt = state.org_registry.get(_prod_key)
                if _prod_rt is None:
                    raise RuntimeError(
                        f"org {org_id!r}: cloned env {env!r} built before its PROD runtime — "
                        "cannot copy compiled schema from PROD"
                    )
                await _install_cloned_env_schema(_prod_rt)
            else:
                # REQ-2006: the replica convergence is started below, after a template's seed is adopted.
                await _rebuild_schemas(converge=False, cause=rebuild_trace.ORG_BUILD)
            clock.mark("its schemas")
            rt.mv_registry.require_carried_registered()  # REQ-2006
        await _converge_after_seed(org_id, env)
        configuration_loaded = reload_demo and state.raw_config is not None
        if configuration_loaded and not engine_deferred:
            await _declare_text_embeddings()

        # REQ-1882 (amended 2026-09-29): the wiring below starts process-lifetime scheduler jobs and
        # listener tasks. Inline on the process loop; from a connection-thread loop (this org built
        # on first pgwire/Bolt/Flight access) it is started on the process loop, which outlives the
        # request — the connection loop stops running when the request ends.
        async def _wire_org_lifecycle() -> None:
            try:
                await _wire_held_runtime()
            except RuntimeNotBuilt as gone:
                # Detached from the build (run_lifecycle_work), it can outlive the runtime it
                # wires: a change of the environment's data drops that runtime and builds another.
                left_to_the_next_runtime(gone, f"lifecycle wiring of {key}")

        async def _wire_held_runtime() -> None:
            if state.org_registry.get(key) is not rt:
                raise RuntimeNotBuilt(
                    org_id, env, f"the runtime {key} was replaced before its wiring ran"
                )
            # REQ-1266: wire this org's MV event loop onto the shared scheduler so its materialized
            # views refresh on their own cadence. Job ids are org-suffixed and each fire binds
            # current_org (register_runtime reads the bound org), so a second org never clobbers the
            # first's jobs. Best-effort — a missing scheduler (tests, engine not connected) skips it.
            scheduler = getattr(state, "_scheduler", None)
            if scheduler is not None:
                from provisa.events.app_wiring import wire_event_loop

                await wire_event_loop(scheduler, state=state, log=logging.getLogger(__name__))
                # REQ-1003: the org's own scheduled triggers -- its prod ones only.
                from provisa.scheduler.jobs import register_org_triggers

                await register_org_triggers(scheduler, org_id, env)
                # REQ-286/REQ-1266: the org's own live-query engine (prod only).
                from provisa.api.app_rebuild import start_org_live_engine

                await start_org_live_engine(scheduler)

            # REQ-1733: start (or, on a re-wire, top up) the kafka/websocket push-source CDC landing
            # listeners — a separate mechanism from wire_event_loop's poll/MV tick loop (CDC upsert/
            # delete-by-PK isn't expressible through the generic land_source_table write face). Best-
            # effort, same posture as wire_event_loop: never blocks or fails boot.
            from provisa.events.push_wiring import wire_push_listeners

            await wire_push_listeners(state=state, log=logging.getLogger(__name__))

            # REQ-1865: wire the row-materialize background refresh drain + cold-row reaper for every
            # row_materialize table, on the same scheduler — best-effort, same posture as the two calls
            # above (never blocks or fails boot).
            if scheduler is not None:
                from provisa.events.row_materialize_lifecycle import wire_row_materialize_background

                _rm_cfg = getattr(getattr(state, "config", None), "row_materialize", None)
                if _rm_cfg is not None:
                    await wire_row_materialize_background(
                        scheduler,
                        state=state,
                        log=logging.getLogger(__name__),
                        tick_seconds=_rm_cfg.refresh_tick_seconds,
                        reap_interval_seconds=_rm_cfg.reap_interval_seconds,
                        reap_grace_period=_rm_cfg.reap_grace_period,
                        reap_batch_size=_rm_cfg.reap_batch_size,
                    )

        await run_lifecycle_work(_wire_org_lifecycle(), name=f"org-lifecycle:{key}")
        # REQ-1882: as the boot does for the deployment's org, before the runtime serves a request.
        # Last, for the writer of a store that no registered runtime names is let go in a minute.
        from provisa.audit.writer import audit_writer

        audit_writer().store(rt.record_db)
    except BaseException:
        # A failed (or cancelled) build registers nothing, and the runtime it was to replace is
        # dropped too: the next request rebuilds from scratch, which is also what makes a failed
        # wake retry instead of sticking.
        state.org_registry.end_build(build, built=False)
        state.org_registry.invalidate(key)
        raise
    finally:
        reset_current_env(env_token)
        reset_current_org(token)
    clock.mark("its wiring")
    state.org_registry.end_build(build, built=True)
    if engine_deferred:
        from provisa.federation.engine_wake import finish_deferred_build

        finish_deferred_build(
            state, org_id, env, then=_declare_text_embeddings if configuration_loaded else None
        )
    return rt


# REQ-1882 (amended 2026-09-29): an org runtime built on first access from a pgwire/Bolt/Flight
# connection thread rebuilds on that thread's own loop, so the serialization holds across loops.
# One lock per runtime (an org's environment): a rebuild publishes into its own runtime alone, so
# two orgs' rebuilds never wait for each other -- one org's 10 s rebuild held every other org's
# write behind it.
_rebuild_locks: dict[str, CrossLoopLock] = {}
_rebuild_locks_guard = threading.Lock()
# The process's schema generation is bumped by a JSON form setting's change (json_forms) and by rebuilds of different runtimes on different threads.
_schema_version_guard = threading.Lock()


def next_schema_version() -> None:
    """Move the schema version: no plan kept before this call is used after it."""
    with _schema_version_guard:
        state.schema_version += 1


_SLOW_REBUILD_S = 2.0


def _rebuild_lock() -> CrossLoopLock:
    """The rebuild lock of the runtime the current work is bound to: keyed by the org and the
    environment bound, as the runtime is registered (``runtime_key``). Asking whether a rebuild is
    in progress needs no runtime built -- a reader bound to an org asks before its runtime is."""
    return _rebuild_lock_of(runtime_key(require_current_org(), current_env.get()))


def _rebuild_lock_of(key: str) -> CrossLoopLock:
    with _rebuild_locks_guard:
        lock = _rebuild_locks.get(key)
        if lock is None:
            lock = _rebuild_locks[key] = CrossLoopLock()
        return lock


def rebuild_in_progress() -> bool:
    """Whether the bound runtime's model is being rebuilt now (REQ-1877: no plan is kept then)."""
    return _rebuild_lock().locked()


async def builds_due() -> list[str]:
    """The served runtimes, as org/env, whose model is not the stored one yet: a save is answered
    before the rebuild it asks for begins (REQ-1914). A build publishes its after-answer pass
    before it lets its lock go, so of a runtime not named here that pass is published."""
    from provisa.core import config_stamp

    due = []
    for runtime in state.org_registry.every_runtime():
        if runtime.model_db is None:
            continue  # it has no stored model to be behind
        stored = (await config_stamp.read(runtime.model_db))[config_stamp.BUILD]
        # The stamp first: a build sets it, and then has more to do under its lock.
        behind = runtime.build_stamp != stored
        if behind or _rebuild_lock_of(runtime_key(runtime.org_id, runtime.env)).locked():
            due.append(f"{runtime.org_id}/{runtime.env}")
    return due


async def _built_current() -> bool:
    """Whether the bound runtime is built at the ``build`` stamp the control plane holds now. When
    it is, nothing a build reads has changed since, so the runtime now holds the stored model and
    takes its ``model`` stamp (REQ-1914). Called holding the rebuild lock, so a build finishing
    cannot be overtaken by the older stamp read here."""
    from provisa.core import config_stamp

    assert state.model_db is not None
    stored = await config_stamp.read(state.model_db)
    runtime = state._active_runtime()
    if runtime.build_stamp != stored[config_stamp.BUILD]:
        return False
    runtime.model_stamp = stored[config_stamp.MODEL]
    return True


def start_replica_convergence() -> None:
    """REQ-1915: converge the bound org's replicas to the model just built, detached, in a process
    that does background work (replica_converge.converge_logged)."""
    from provisa.core import process_mode
    from provisa.core.connection_loop import spawn_background
    from provisa.federation.replica_converge import converge_logged

    if process_mode.runs_background_work():
        spawn_background(converge_logged(state), name="replica-converge")


async def _install_cloned_env_schema(prod_rt: "OrgRuntime") -> None:
    """Fast-path schema install for a cloned sandbox env runtime (REQ-2006, J1157b).

    For a cloned sandbox environment the model is identical to the sandbox's PROD: copies the
    compiled schema from ``prod_rt`` into the current env's runtime, reads env-specific source
    rows from the env's model DB, and skips the full ``_rebuild_schemas_impl`` (~6 s per env).

    The copy holds only while the env's sources give the build what PROD's gave it. A source
    bound to a synthetic store (REQ-1942) does not: its type is the store's and its tables are
    their generated forms, and from those a build derives the env's catalogs, types and dialects,
    its compiled surfaces and view SQL, its API sources, routes, unbound set and connections. An
    env with one is built in full -- ``_rebuild_schemas``, the one function that derives them.

    Called from ``_build_org_runtime`` when ``model_cloned=True`` and ``env != PROD``.  The
    sandbox's PROD runtime is always built first, so ``prod_rt`` is never None here.
    """
    from provisa.core.env_classes import BINDING_COLUMN, OWN, TEST_FAKE, UNBOUND
    from provisa.api.model_reload import (
        connections_of,
        other_api_places,
        other_databases,
        registered_source_rows,
    )

    _rt = state._active_runtime()

    # REQ-1914: the ``model`` and ``build`` stamps this copy is loaded at are the env's own, read
    # from its schema BEFORE its model, as a full build reads them (_rebuild_schemas_impl): each
    # schema keeps its own stamps (config_stamp), so PROD's are not the env's. Recorded with
    # PROD's model stamp and no build stamp, the config watcher found every cloned env behind its
    # stored stamps and rebuilt it in full a moment after the sandbox opened (REQ-2006).
    from provisa.core import config_stamp as _config_stamp

    assert state.model_db is not None
    _watch = _rt.watch_sources(state.model_db)  # REQ-1914: before its sources are read
    _stamps = await _config_stamp.read(state.model_db)

    # --- Read env-specific source data from this env's model DB ---
    # runtime_sources is NOT safe to copy from PROD: for test_synthetic envs the source row
    # carries an env-specific synthetic store path that differs from PROD's SQLite path.
    assert state.model_db is not None
    async with state.model_db.acquire() as conn:
        _source_rows = await registered_source_rows(conn)
        _source_versions = await source_version.read_on(conn)
        # REQ-1895: the env's own API registrations, compared with PROD's below.
        from provisa.api_source.loader import load_api_sources

        _, _env_api_sources = await load_api_sources(conn, {})
        # REQ-1942: a source bound to a synthetic store is served from the store -- it is not
        # unbound. Use UNBOUND only, mirroring _reconcile_sources (model_reload.py).  The old
        # call to _unbound_sources also included SYNTHETIC, so generated envs got a 409.
        from provisa.synthetic.datasets import synthetic_sources as _synthetic_sources

        _synthetic_bound = await _synthetic_sources(conn)

    # REQ-1914: so does a source that names another database than PROD's: PROD's compiled state
    # reads it under PROD's catalog name, which is PROD's attach.
    # And one changed since this env's own connections were made, a moment ago: a build makes
    # them again.
    # REQ-1914: and so does one whose registration on PROD is of a connection older than PROD
    # knows: the env takes PROD's registrations as its own, made from the rows it shares.
    # REQ-1895: and so does one whose API row in the env (its base URL, credential or type) is not
    # PROD's: the env would call PROD's address with PROD's credential.
    if (
        _synthetic_bound
        or other_databases(prod_rt, connections_of(_source_rows))
        or _rt.source_pools.behind(_source_versions)
        or prod_rt.registrations_behind()
        or other_api_places(prod_rt.api_sources, _env_api_sources)
    ):
        # R508g3: a SYNTHETIC binding changes what the schema is compiled from; nothing of PROD's
        # compiled state is the env's. The runtime build starts the replica convergence.
        await _rebuild_schemas(converge=False, cause=rebuild_trace.ORG_BUILD)
        return

    env_runtime_sources = _source_rows
    # source_binding_env: only OWN-bound sources; SYNTHETIC binding is not OWN.
    env_source_binding_env = {
        sid: _rt.env for sid, row in _source_rows.items() if row[BINDING_COLUMN] == OWN
    }

    # --- Copy compiled schema from PROD (model is identical for a cloned env) ---
    # LazySurface is safe to copy: its _build callback captures the PROD runtime's inputs,
    # which are identical for a cloned env (same model, data_refusal=None, kept={}).
    # Install through app_loaders so the build stays the single writer of surfaces (REQ-213).
    from provisa.api.app_loaders import _install_cloned_surfaces

    # One model of PROD's, taken once: what governs a request there is replaced whole by each of
    # its builds, and read part by part across one the env would hold parts of two.
    model = prod_rt.model
    _install_cloned_surfaces(_rt, model.surfaces)
    _rt.role_build_inputs = model.role_build_inputs
    # R508e (4fbab161ec): copy catalog/type/dialect maps so the federation layer can resolve
    # the catalogs PROD's compiled surfaces name (e.g. 'sales_pg') and '__derived__' has an
    # entry.  Without these the native backend raised "unknown catalog" (400) or
    # KeyError('__derived__').  Copies, not PROD's dicts (R508g3): a source the env registers or
    # reconciles writes into its own maps, and PROD's must not move with them.
    _rt.source_catalogs = dict(prod_rt.source_catalogs)
    _rt.source_types = dict(prod_rt.source_types)
    _rt.source_dialects = dict(prod_rt.source_dialects)
    _rt.tables = model.tables
    _rt.relationships = model.relationships
    _rt.roles = model.roles
    _rt.role_chains = model.role_chains
    _rt.inactivity_rule = model.inactivity_rule
    _rt.withdrawn_table_ids = prod_rt.withdrawn_table_ids
    _rt.view_context = model.view_context
    _rt.view_path_map = model.view_path_map
    _rt.names_table = model.names_table
    _rt.checked_targets = model.checked_targets
    # view_sql_map is already physical SQL (lowered by lower_view_sql in PROD's build). Do NOT
    # lower it again — that would corrupt already-compiled physical SQL.
    _rt.view_sql_map = model.view_sql_map
    _rt.mv_registry = prod_rt.mv_registry
    _rt.bitemporal_view_reads = model.bitemporal_view_reads
    _rt.stored_view_reads = model.stored_view_reads
    _rt.owned_view_reads = model.owned_view_reads  # REQ-2282
    _rt.own_rules_views = model.own_rules_views  # REQ-1922
    _rt.stored_inputs = model.stored_inputs  # REQ-1914
    _rt.class_tables = model.class_tables
    _rt.refused_classes = model.refused_classes
    _rt.class_bodies = model.class_bodies
    _rt.table_cache = prod_rt.table_cache
    _rt.pg_notify_tables = prod_rt.pg_notify_tables
    _rt.table_watermarks = prod_rt.table_watermarks
    _rt.user_attributes = model.user_attributes
    # masking_rules: for a plain clone (data_mode is not test_fake) PROD's rules are correct —
    # the clone has the same model, same masks, and no fake generators are needed.
    # REQ-2053 / REQ-1494: for a test_fake env PROD built with faking=False (data_mode=None),
    # so model.masking_rules contains NO fake generators.  Copying them causes the env to
    # return production rows.  Reload from this env's model DB with faking=True so every
    # column's declared fake() rule is activated.  measure_model populates the measured values
    # fake generators that need them (categories(), bool(), after/before with no distance) rely
    # on; called here because _rebuild_schemas_impl (which normally calls it) is bypassed for
    # cloned envs.
    _rt.masking_rules = model.masking_rules
    _rt.masked_columns = model.masked_columns
    _rt.ruled_columns = model.ruled_columns  # REQ-2278
    _rt.entity_link_inputs = model.entity_link_inputs  # REQ-2281
    _rt.entity_value_inputs = model.entity_value_inputs  # REQ-203
    _rt.entity_held_inputs = model.entity_held_inputs  # REQ-2281
    _rt.entity_held_whole = model.entity_held_whole  # REQ-2281
    if _rt.data_mode == TEST_FAKE:
        async with state.model_db.acquire() as conn:
            await _load_masking_rules(
                conn,
                prod_rt.schema_build_cache.get("column_types", {}),
                list(model.roles.values()),
                model.role_chains,
                prod_rt.schema_build_cache.get("tables", ()),
            )
        from provisa.entities.governance import carrying_held_masks
        from provisa.fakes.measured import measure_model as _measure_model

        # REQ-2281: an entity's names withheld from a role are withheld from it here.
        _rt.masking_rules = carrying_held_masks(_rt.masking_rules, model.masking_rules)
        await _measure_model(state)
    _rt.tracked_functions = model.tracked_functions
    _rt.tracked_webhooks = model.tracked_webhooks
    _rt.column_transforms = model.column_transforms
    _rt.undefined_commands = model.undefined_commands
    # REQ-1942, REQ-2006: rebuild replica_routes for this env rather than copying PROD's.
    # PROD's routes floor a replicate=0 source (e.g. demo's zoo-db with replicate: 0, always
    # replicate) to mat_store; the cloned env's store is the synthetic dataset, not the
    # materialisation store catalog, so copying PROD's routes sends queries to mat_store which
    # is not attached, raising Catalog "mat_store" does not exist.
    from provisa.federation.replica_routing import replica_routes as _build_replica_routes

    _rt.replica_routes = await _build_replica_routes(state)
    _rt.metrics = model.metrics
    _rt.property_graphs = model.property_graphs  # REQ-2515
    _rt.schema_build_cache = prod_rt.schema_build_cache
    # REQ-1914: copies, as the registrations below: an address PROD's source moves to after this
    # is not read under the env's model.
    _rt.api_sources = dict(prod_rt.api_sources)
    _rt.api_endpoints = dict(prod_rt.api_endpoints)
    _rt.approval_hook = model.approval_hook
    _rt.approval_hook_config = model.approval_hook_config
    _rt.table_approval_hooks = model.table_approval_hooks
    _rt.source_approval_hooks = model.source_approval_hooks
    _rt.pg_enum_types = prod_rt.pg_enum_types
    _rt.pg_source_enums = prod_rt.pg_source_enums
    _rt.pg_enums_by_source = prod_rt.pg_enums_by_source
    _rt.take_registrations_of(prod_rt, _source_versions)  # REQ-1914
    _rt.ingest_engines = prod_rt.ingest_engines
    _rt.ingest_tables = prod_rt.ingest_tables
    _rt.websocket_sources = prod_rt.websocket_sources
    _rt.rss_sources = prod_rt.rss_sources
    _rt.cdc_sources = prod_rt.cdc_sources
    _rt.source_cache = prod_rt.source_cache
    _rt.source_allowed_domains = prod_rt.source_allowed_domains
    _rt.source_federation_hints = prod_rt.source_federation_hints
    _rt.kafka_windows = prod_rt.kafka_windows
    _rt.kafka_bootstrap = prod_rt.kafka_bootstrap
    _rt.kafka_declared = prod_rt.kafka_declared
    _rt.kafka_table_configs = prod_rt.kafka_table_configs
    _rt.kafka_table_physical = prod_rt.kafka_table_physical

    # --- Env-specific fields ---
    # Bug A fix: mirror _reconcile_sources (model_reload.py) — only UNBOUND sources block
    # queries with 409 (REQ-1942).
    _rt.unbound_sources = frozenset(
        sid for sid, row in _source_rows.items() if row[BINDING_COLUMN] == UNBOUND
    )
    _rt.source_binding_env = env_source_binding_env
    # REQ-1914: its engine attaches what is published here, which other workers may share: not
    # while one may still answer from a source as it was before.
    await _watch.until_known(max(_source_versions.values(), default=0))
    _rt.publish_source_rows(env_runtime_sources, _stamps[_config_stamp.MODEL])
    # REQ-1914: what its first rebuild compares the rows with. Not recorded, that rebuild took the
    # rows it read for those the pools were made of, and a change was read from the old database.
    _rt.source_rows = connections_of(_source_rows)
    # REQ-1914: the env's own stamps, read above before its model.
    _rt.model_stamp = _stamps[_config_stamp.MODEL]
    _rt.build_stamp = _stamps[_config_stamp.BUILD]
    _rt.sources_at = _stamps[_config_stamp.MODEL]

    # REQ-2100, REQ-2267: what a schema build tells the engine's connectors of the env's code
    # sources is the env's own (REQ-1529), and PROD's build told them PROD's alone.
    from provisa.codesource.attach import prepare as _prepare_code_hosts

    await _prepare_code_hosts(state)

    # --- Schema versioning ---
    next_schema_version()

    # --- DB writes ---
    # persist_field_numbers and write_lineage_edges are written per-env; names_table (PROD-only,
    # already written by PROD's build) and write_checker_targets are skipped.
    async with state.model_db.acquire() as conn:
        from provisa.grpc.field_numbering import (
            load_field_number_allocator,
            persist_field_numbers,
        )

        _field_numbers = await load_field_number_allocator(conn)
        await persist_field_numbers(conn, _field_numbers)

        from provisa.api.admin.lineage_router import write_lineage_edges

        await write_lineage_edges(conn, state)

    await read_registry(state)  # REQ-2403: as a full build does


async def _converge_after_seed(org_id: str, env: str) -> None:
    """In the runtime build of ``org_id``'s environment ``env``, its model built: a demo template
    lands its replicas from the seed its bundle carries (REQ-2006), and only then is its replica
    convergence started. Started before, it found no record of the seed's replicas and inserted a
    requested one for each while the adoption deleted and inserted the same records: the two met
    on replica_state's key and the template's provisioning failed."""
    from provisa.api.sandbox_tier import is_template_org

    if is_template_org(org_id) and env == PROD:
        from provisa.api.demo_templates import land_from_seed

        await land_from_seed(org_id)
    start_replica_convergence()


async def _init_hot_manager(raw_config: dict) -> None:
    """The process's hot tier, with the bound org's configured hot tables loaded."""
    from provisa.cache.hot_tables import init_hot_tables

    hot_mgr = await init_hot_tables(
        raw_config,
        state.federation_engine,
        state.tables,
        state.api_endpoints,
        state.api_sources,
        state.source_catalogs,
    )
    if hot_mgr is not None:
        state.hot_manager = hot_mgr


async def _load_configured_hot_tables() -> None:  # REQ-230, issue #436
    """The runtime took a model stamp, which empties its hot tier's place: the tables configured
    ``hot: true`` there are loaded again under it (``HotTableManager.load_configured``, which loads
    them once per model). No hot manager: the cache is off, or a boot whose engine is still waking
    has not loaded the hot tier yet (``_load_and_build._load_hot_tables``), and loads it under the
    model in force once it serves."""
    hot_mgr = state.hot_manager
    if hot_mgr is None:
        return
    await hot_mgr.load_configured(
        state.federation_engine,
        state.tables,
        state.api_endpoints,
        state.api_sources,
        state.source_catalogs,
    )


@rebuild_trace.caused
async def _rebuild_schemas(
    raw_config: dict | None = None,
    *,
    announce: bool = True,
    converge: bool = True,
    if_stale: bool = False,
    cause: str | None = None,
) -> bool:
    # Serialize rebuilds: the body below fetches DB state across many `await`s and then
    # publishes state.schema_build_cache/state.tables in one shot at the end. Two overlapping
    # callers (e.g. graphql_remote_router's back-to-back calls, or create_source's rebuild
    # racing another mutation's) can otherwise interleave so a call that started earlier -- and
    # fetched an earlier, incomplete table list -- finishes later and clobbers a newer call's
    # already-published state with stale data. Serializing guarantees each rebuild's own DB
    # fetch happens after every prior rebuild's writes have committed and been published.
    #
    # ``announce=False`` (REQ-1914) is a reload: another worker made the change and announced it.
    # ``converge=False`` (REQ-2006) leaves the replica convergence to the caller: an org's runtime
    # build starts it once a demo template's seed is adopted (_converge_after_seed).
    #
    # ``if_stale=True`` (REQ-1914) is the config watcher's reload: it saw a stamp newer than the
    # runtime's, which the change's own rebuild -- running, or waited for here -- often records
    # first. A runtime already built at the stored ``build`` stamp is what the reload was for, and
    # building it again spent a whole rebuild after every write. Answers True when that reload
    # found only the ``model`` stamp behind, a change the build does not read (a data product's
    # status): the runtime took the stamp and there is nothing else to reload. Otherwise False.
    #
    #
    # ``cause`` (REQ-1914) is who asked for the build, for its record: the calling function unless
    # the caller names itself (boot, an org's build, the watcher). ``rebuild_trace.caused`` fills it.
    #
    # REQ-2188: a rebuild's writes are the system's, whoever's request ran it: no row rule holds them.
    assert cause is not None, "rebuild_trace.caused names every build's cause"
    record = rebuild_trace.BuildRecord(org_id=require_current_org(), env=active_env(), cause=cause)
    asked = time.perf_counter()
    try:
        async with _rebuild_lock():
            record.waited_s = time.perf_counter() - asked
            if if_stale and state.model_db is not None:
                loaded = state._active_runtime().model_stamp
                if await _built_current():
                    record.outcome = rebuild_trace.CURRENT
                    await _load_configured_hot_tables()
                    return state._active_runtime().model_stamp != loaded
            # REQ-1882: the replica routing reads the model this rebuild builds from once, for the
            # landed tables' reconcile and the routes it publishes alike.
            from provisa.federation.replica_routing import one_model_read

            with (
                model_row_rules.unnarrowed(),
                one_model_read(),
                rebuild_trace.building(record),
                # What a request is governed by is built aside and put in force whole.
                state._active_runtime().building(),
            ):
                await _rebuild_schemas_impl(raw_config, announce=announce, converge=converge)
            # After the model is in force: its stamp is the one the hot rows are loaded under.
            await _load_configured_hot_tables()
    finally:
        # One line per build, with its phases, cause, stamps and counts; a slow one at WARNING,
        # which a hosted tier logs at: how its operator sees what a slow save or open spent, and
        # whether it was waiting for another build of the same runtime (REQ-2006).
        rebuild_trace.finished(record, slow_s=_SLOW_REBUILD_S)
        if record.after is not None:
            # REQ-1914: the caller has its answer; what nobody waits on runs after it, once per
            # runtime, in the pass of the newest build published (build_after_answer). Started
            # whether or not the build ended well: a build that published and then failed left
            # its pass the runtime's.
            record.after.answered_s = record.waited_s + record.took_s
            build_after_answer.start(record.after.runtime)
    return False


async def _stored_roles(conn: Any) -> list[dict[str, Any]]:
    """The model's roles as its store holds them."""
    return [
        dict(r._mapping)
        for r in (
            await conn.execute_core(
                # REQ-1174: include rate_limit so state.roles carries the per-role rate +
                # query-complexity limits the data endpoint enforces.
                select(
                    _roles_t.c.id,
                    _roles_t.c.description,  # REQ-2080: what the role is for
                    _roles_t.c.capabilities,
                    _roles_t.c.domain_access,
                    _roles_t.c.rate_limit,
                    _roles_t.c.parents,  # REQ-2155
                    # REQ-1921: the data_residency grant's covered values. state.roles feeds
                    # residency_values_for_claims (the region-edit gate); without this column a
                    # role holding data_residency resolves to a dict with no residency_values
                    # and every region change raises KeyError.
                    _roles_t.c.residency_values,
                    # REQ-1682: the role's constant session values; flatten_role_dicts folds
                    # the ancestors' in under the role's own.
                    _roles_t.c.session_vars,
                    # REQ-005, REQ-1919: the role's own ceiling and join guard, as stored.
                    _roles_t.c.max_rows,
                    _roles_t.c.relationship_guard,
                    # REQ-2077: whether a grant of the role is removed for going unused.
                    _roles_t.c.inactivity_days,
                )
            )
        ).fetchall()
    ]


async def _load_roles(conn: Any) -> list[dict[str, Any]]:
    """The model's roles as the build reads them, each with its default lists as the entitlement
    store holds them (REQ-2219): the build writes the role rows (``write_role_rows``) before it
    reads them here, so a role's defaults are what the model states at this build."""
    from provisa.entitlements.store import load_role_rows

    roles = await _stored_roles(conn)
    role_rows = await load_role_rows(conn)
    for role in roles:
        role["default_entitlements"] = {
            kind: list(identifiers) for kind, identifiers in role_rows[role["id"]].defaults.items()
        }
    return roles


async def _load_domain_parents(conn: Any) -> dict[str, str | None]:  # REQ-1363
    """The model's domain tree, each domain with its parent. One that does not hold is refused by
    name."""
    from provisa.security import domain_tree

    parents = domain_tree.parent_map(
        dict(r._mapping)
        for r in (
            await conn.execute_core(select(_domains_t.c.id, _domains_t.c.parent_domain_id))
        ).fetchall()
    )
    problem = domain_tree.tree_problem(parents)
    if problem is not None:
        raise ValueError(problem)
    return parents


def _roles_as_held(
    roles: list[dict[str, Any]], domain_parents: dict[str, str | None]
) -> list[dict[str, Any]]:
    """``roles``, as the store holds them (:func:`_stored_roles`), each with everything it holds: what it inherits, and every
    domain under one it reaches."""
    from provisa.security.domain_tree import flatten_role_domains
    from provisa.security.inheritance import flatten_role_dicts, with_own_domains
    from provisa.security.row_filters import with_owner_grant

    # REQ-2188, REQ-2219: a role holding data_product_owner holds RW on data products, with
    # the generated rules (row_filters.with_owner_grant): a person acting as it edits the
    # products their own data_product_owner rows name.
    roles = with_owner_grant(roles)
    # REQ-1363: down the domain tree before a role is narrowed -- a role that lists a domain
    # reaches every domain under it, so a parent holds the subtree its child narrows
    # (REQ-2155). state.roles carries the flattened list, so every reader of a role's
    # domain_access (the data surfaces and the admin's domain gate) sees the subtree.
    # REQ-2153: each role's own domain access is kept from before the tree, which an
    # own-domain column's grant is narrowed by, once the grants are folded down the chains.
    return flatten_role_dicts(flatten_role_domains(with_own_domains(roles), domain_parents))


async def load_deployment_part(rt: "OrgRuntime") -> None:  # REQ-2006
    """What a sandbox child holds of the deployment's org ``rt``, whose model it does not build:
    its roles, which a caller's platform rights are read from (``AppState.platform_roles``), and
    the process's configuration, whose model sections are that org's store's (REQ-1919). Both as
    a build of that org's model gives them, but for the roles' default entitlement lists, which
    only work in that org reads. At the stamps read before them, so the config watcher loads them
    again when they change (model_reload.targets)."""
    from provisa.core import config_stamp
    from provisa.core.secrets_store import bound_to_request_org
    from provisa.security.inheritance import role_chains

    assert rt.model_db is not None and state.raw_config is not None  # bound earlier in the boot
    stamps = await read_build_stamps(rt.model_db)
    async with rt.model_db.acquire() as conn:
        stored = await _stored_roles(conn)
        roles = _roles_as_held(stored, await _load_domain_parents(conn))
        async with bound_to_request_org():
            state.config = await store_config(state.raw_config, conn)
    chains = role_chains(stored)
    for role in roles:
        role["acting_chain"] = list(chains[role["id"]])  # REQ-2188
    rt.roles = {role["id"]: role for role in roles}
    rt.model_stamp = stamps[config_stamp.MODEL]
    rt.build_stamp = stamps[config_stamp.BUILD]
    model_epochs.moved()


async def read_build_stamps(model_db: Database) -> dict[str, int]:  # REQ-1914, REQ-2403
    """The stamps a build is loaded at. What this process read of the registry before them is not
    read again: here it learns of another worker's write. The generation moves after the stamps are
    read, so a write they do not hold is newer than them, and is built and read once more."""
    from provisa.core import config_stamp

    stamps = await config_stamp.read(model_db)
    registry_generation.advance()
    return stamps


async def _rebuild_schemas_impl(
    raw_config: dict | None = None, *, announce: bool = True, converge: bool = True
) -> None:
    # Rebuild per-role schemas from DB state. Column types come from the authoritative
    # table_columns store (introspect_tables does NOT query the engine), so this runs on any
    # engine; a missing the engine connection only skips the engine-catalog ops seeding below.
    _rebuild_log = logging.getLogger(__name__)
    _rebuild_log.info("_rebuild_schemas called")
    # REQ-1914: this build's record. Each ``_build.phase`` below begins the phase it names and
    # ends the one before; it measures and changes nothing (rebuild_trace.PHASES).
    _build = rebuild_trace.this_build()
    if state.model_db is None:
        _rebuild_log.warning("_rebuild_schemas: model_db is None, returning")
        return

    # REQ-1914: the ``model`` and ``build`` stamps this build is loaded at, read in one statement
    # BEFORE the model. A change that lands while the build reads leaves the runtime at the older
    # stamps, so the config watcher rebuilds once more; reading them afterwards would record stamps
    # newer than the model built.
    from provisa.core import config_stamp as _config_stamp

    # REQ-351: every relationship's effective names, in the naming convention now in force: a build
    # follows each save, configuration load and change of convention. Stored before the stamp is
    # read, as each row it changes advances the stamp: read first, the runtime would be loaded at
    # a stamp the model has already left, and no audit row could name its commit (REQ-1524).
    _build.phase(rebuild_trace.EFFECTIVE_NAMES)
    await store_what_the_build_generates(state)

    _build.phase(rebuild_trace.STAMP_READ)
    _stamped_runtime = state._active_runtime()
    # REQ-1914: before its sources are read, and so before its connections follow them.
    _stamped_runtime.watch_sources(state.model_db)
    _stamps = await read_build_stamps(state.model_db)
    _build.stamps(
        loaded={
            _config_stamp.MODEL: _stamped_runtime.model_stamp,
            _config_stamp.BUILD: _stamped_runtime.build_stamp,
        },
        read={kind: _stamps[kind] for kind in (_config_stamp.MODEL, _config_stamp.BUILD)},
    )
    _stamped_runtime.read_at = _stamps[_config_stamp.BUILD]
    _stamped_runtime.sources_at = _stamps[_config_stamp.MODEL]

    _build.phase(rebuild_trace.STORE_CONFIG)
    # REQ-1919: the process's configuration follows the default org's model store — the file's
    # settings with every model section as the store holds it now, so an admin's change governs.
    if (
        state.raw_config is not None
        and _stamped_runtime.org_id == state.org_id
        and _stamped_runtime.env == PROD
    ):
        from provisa.core.secrets_store import bound_to_request_org

        async with state.model_db.acquire() as _cfg_conn, bound_to_request_org():
            # A reload of the settings may set newer ones while this waits on the store: what was
            # read for the older ones is dropped, and the store read again for those.
            while True:
                _settings = state.raw_config
                _config = await store_config(_settings, cast("Connection", _cfg_conn))
                if state.raw_config is _settings:
                    state.config = _config
                    break

    _build.phase(rebuild_trace.REMOTE_SOURCES)
    kafka_physical = getattr(state, "kafka_table_physical", {})
    domain_prefix, raw_config = _resolve_naming_config(raw_config)

    # REQ-684/686, REQ-1557: install the process-wide EncryptionService and select the secrets
    # service from config before any encrypt/decrypt (API auth column, hot cache, audit) runs.
    from provisa.api.app_loaders import configure_encryption_and_secrets

    configure_encryption_and_secrets(raw_config or {})

    # REQ-1914: the masking rules are NOT cleared here. Requests run on their own threads while
    # this build reads the control plane, and one that found the rules empty would be answered
    # unmasked; _load_masking_rules builds the new set aside and publishes it in one assignment.
    # REQ-1008: the model this builds holds no catalog search index (GovernedModel.to_build_on):
    # its first search_catalog builds one from its own catalog.

    # REQ-1685: a graphql_remote source registered since boot (an applied import, the Sources
    # page) must be known to the landing loader before its tables are queryable. REQ-1914: each
    # remote's registration is made again where its source's connection moved since it was made,
    # on every worker; one made from the connection as it is now is kept.
    await _load_graphql_remote_sources_from_db()
    await _load_grpc_remote_sources_from_db()
    await _load_openapi_specs()

    _build.phase(rebuild_trace.TABLES)
    async with state.model_db.acquire() as conn:
        _pg = cast("Connection", conn)
        tables = await _fetch_tables(_pg)
        # REQ-1942: a table generated into a synthetic store is read as an ordinary table.
        from provisa.synthetic.datasets import as_generated, synthetic_sources

        tables = as_generated(tables, await synthetic_sources(_pg))
        column_drift.apply(tables, _stamped_runtime.column_drift)  # REQ-2320
        from provisa.api.model_reload import registered_source_rows

        sources = await registered_source_rows(conn)
        # Every source this build reads is typed, and given its catalog name, before any reader of
        # the build's tables or of ``source_types`` runs (the notify triggers below, the views,
        # the engine's registry walk): a source another worker registered is in these rows before
        # this worker has built anything for it.
        # REQ-1729: also backfill state.source_catalogs — a source registered through a REST
        # router (graphql-remote, openapi) writes straight to the ``sources`` table and never
        # runs create_source's catalog-naming step, so catalog_for() raised "no catalog in org"
        # for every one of them until this mirrored that step here too.
        from provisa.api.app_loaders import catalog_name_for_source

        for _sid, _src_dict in sources.items():
            if _sid not in state.source_types and _src_dict.get("type"):
                state.source_types[_sid] = _src_dict["type"]
            if _sid not in state.source_catalogs and _src_dict.get("type"):
                state.source_catalogs[_sid] = catalog_name_for_source(
                    state, _src_dict["type"], _sid, _src_dict["federation_hints"]
                )
        # REQ-1921: withdrawn -- serves no role and is named by no context; kept only for its
        # steward's preview (admin/table_read.py).
        withdrawn_tables = await _fetch_tables(_pg, withdrawn=True)
        withdrawn_relationships = await _fetch_relationships(_pg, withdrawn=True)
        # REQ-204, REQ-247: read from this build's own rows, before the tables it generates join
        # them. A withdrawn table's too: its steward's preview reads it (REQ-1921).
        _registered_tables = [*tables, *withdrawn_tables]
        _hooked_tables = hooked_tables(_registered_tables)
        _assert_domain_table_unique(tables)
        relationships = await _fetch_relationships(_pg)

        # Apply schema visibility filters (schema.include_ops / schema.include_metrics)
        _schema_cfg = raw_config.get("schema", {}) if raw_config else {}
        # REQ-1363: the domain tree, read once for this build and folded into what the build
        # reads below -- source domain restrictions here, role reach and domain row filters
        # further down. A tree that does not hold fails the build by name.
        from provisa.security import domain_tree as _domain_tree

        _domain_parents = await _load_domain_parents(conn)
        tables = _filter_tables_by_schema_cfg(
            tables,
            _schema_cfg,
            # A source allowed to a domain is allowed to every domain under it.
            {
                src: _domain_tree.expand(allowed, _domain_parents)
                for src, allowed in state.source_allowed_domains.items()
            },
        )

        _build.phase(rebuild_trace.NOTIFY_TRIGGERS)
        # Install LISTEN/NOTIFY triggers on registered PostgreSQL tables
        from provisa.subscriptions.pg_triggers import ensure_pg_notify_triggers

        state.pg_notify_tables = await ensure_pg_notify_triggers(conn, tables, state.source_types)
        _build.phase(rebuild_trace.TAGS)
        state.table_watermarks = {
            tbl["table_name"]: tbl["watermark_column"]
            for tbl in tables
            if tbl.get("watermark_column")
        }
        naming_rules = [
            dict(r._mapping)
            for r in (
                await conn.execute_core(
                    select(_naming_rules_t.c.pattern, _naming_rules_t.c.replacement).order_by(
                        _naming_rules_t.c.id  # REQ-2190: in the order the catalog's views apply
                    )
                )
            ).fetchall()
        ]

        # Load per-table cache TTLs
        cache_rows = [
            dict(r._mapping)
            for r in (
                await conn.execute_core(
                    select(_registered_tables_t.c.id, _registered_tables_t.c.cache_ttl).where(
                        _registered_tables_t.c.cache_ttl.is_not(None)
                    )
                )
            ).fetchall()
        ]
        state.table_cache = {r["id"]: r["cache_ttl"] for r in cache_rows}
        domains = await _load_build_domains(conn)
        # REQ-1373/1377: the DB is the source of truth for tags; refresh them into state.config
        # so consumers (metadata export builder) see admin-created tags, not just YAML-boot ones.
        from provisa.core.repositories import tag as _tag_repo

        _assignment_rows = await _tag_repo.list_assignments(_pg)
        if state.config is not None:
            from provisa.core.models import TagAssignment as _TagAssignment

            state.config.tags = [_tag_repo.as_model(r) for r in await _tag_repo.list_all(_pg)]
            state.config.tag_assignments = [
                _TagAssignment(
                    tag_id=r["tag_id"],
                    object_type=r["object_type"],
                    source_id=r["source_id"],
                    table_id=r["table_id"],
                    column_name=r["column_name"],
                    relationship_id=r["relationship_id"],
                    command_name=r["command_name"],
                    table_ref=r["table_ref"],
                    term_id=r["term_id"],  # REQ-2145
                    term=r["term"],
                    reason=r["reason"],
                    expires_on=r["expires_on"],
                )
                for r in _assignment_rows
            ]

        # REQ-1375: annotate table/column/relationship rows with the deprecation text the
        # GraphQL schema emits as the standard @deprecated(reason:) directive. "No longer
        # supported" is the GraphQL spec's own directive default, used only for legacy
        # assignments that predate the required-reason rule.
        def _deprecation_text(row: dict) -> str:
            text = row["reason"] or "No longer supported"
            return f"{text} (removal: {row['expires_on']})" if row["expires_on"] else text

        _dep_rows = [r for r in _assignment_rows if r["tag_id"] == "deprecated"]
        _dep_tables = {
            r["table_id"]: _deprecation_text(r) for r in _dep_rows if r["object_type"] == "table"
        }
        _dep_columns = {
            (r["table_id"], r["column_name"]): _deprecation_text(r)
            for r in _dep_rows
            if r["object_type"] == "column"
        }
        _dep_rels = {
            r["relationship_id"]: _deprecation_text(r)
            for r in _dep_rows
            if r["object_type"] == "relationship"
        }
        for _tbl in tables:
            if _tbl["id"] in _dep_tables:
                _tbl["deprecation_reason"] = _dep_tables[_tbl["id"]]
            for _col in _tbl.get("columns") or []:
                _dep = _dep_columns.get((_tbl["id"], _col.get("column_name")))
                if _dep is not None:
                    _col["deprecation_reason"] = _dep
        for _rel in relationships:
            if _rel.get("id") in _dep_rels:
                _rel["deprecation_reason"] = _dep_rels[_rel["id"]]
        # REQ-1415: each table and column row carries its tag ids, which the catalog surfaces
        # list in the description suffix.
        from provisa.core.modeling_tags import attach_tags

        attach_tags(
            tables,
            (
                (r["tag_id"], r["object_type"], r["table_id"], r["column_name"])
                for r in _assignment_rows
            ),
        )
        _build.phase(rebuild_trace.SOURCES)
        # Patch postgresql sources to use the engine catalog names.
        # The rows as registered, kept for the engine's attach (published below as
        # ``runtime_sources``): the patch that follows replaces a postgresql row's ``database``
        # with its catalog name, and an attach handed that dials a database named after the
        # source id.
        _connection_rows = {_sid: dict(_row) for _sid, _row in sources.items()}
        for _sid, _src_dict in list(sources.items()):
            if _src_dict.get("type") == "postgresql":
                sources[_sid] = {**_src_dict, "database": source_to_catalog(_sid)}
        # REQ-1491: a branch's ``sources`` row carries its own bound flag and, once somebody has
        # bound it, its own connection columns — there is nothing to resolve from another
        # environment. An unbound row is left exactly as it is; the write guard refuses it
        # (_reject_unbound_writes) and the query path reads its empty host as no source, not as
        # localhost.
        _env = active_env()
        # REQ-1622: ``${scope:ENV}`` in a source's address resolves HERE, where the environment is
        # known, rather than at config load where it is not yet. Only the scope provider is expanded
        # -- a ``${env:...}`` or ``${secret:...}`` in the same string is a credential that resolves
        # at its own use point, and pulling one forward would read a name nothing was going to ask
        # for. What this buys is REQ-1622's rule: an address carrying the environment's name is
        # somewhere the environment owns alone, so retiring it may remove what is there.
        from provisa.core.secrets import expand_scope

        for _rows in (sources, _connection_rows):
            for _sid, _src_dict in _rows.items():
                _rows[_sid] = {
                    k: expand_scope(v) if isinstance(v, str) and "${scope:" in v else v
                    for k, v in _src_dict.items()
                }
        # Publish the full DB source map so NativeEngineBackend._attach_registered can attach
        # dynamically registered sources that are not in state.config (YAML-loaded only). From here
        # to the swap, a source whose connection these rows change is refused to every request.
        # What the workers share moves with the rows published, and below: not while another
        # worker may still answer from it as it was (REQ-1914).
        _source_versions = await source_version.read_on(conn, _stamped_runtime.runtime_sources)
        await _stamped_runtime.take_source_rows(_connection_rows, _source_versions)
        # REQ-1914: this worker's per-source state follows the rows — a source another worker
        # registered, changed or deleted gets its pool, dialect and catalog name here.
        from provisa.api.model_reload import reconcile_sources

        await reconcile_sources(_connection_rows)
        _build.phase(rebuild_trace.ROLES)
        roles = await _load_roles(conn)
        # REQ-1677: fold each role's inheritance chain into the build's own copies here, once, so
        # every role-keyed lookup below (rights, visibility, write grants, RLS) sees
        # the inherited grants under the acting role's own id.
        from provisa.security.inheritance import (
            expand_column_grants,
            expand_meta_grants,
            expand_write_grants,
            narrow_own_domain_grants,
            parent_map,
            role_chains,
        )

        role_chains_by_id = role_chains(roles)
        # REQ-2155: each role's parents, which the row-rule and write-grant folds resolve over.
        role_parents_by_id = parent_map(roles)
        roles = _roles_as_held(roles, _domain_parents)
        # REQ-1921: a withdrawn table's grants too, so its steward's preview reads it as the
        # role would once it is put back.
        expand_column_grants([*tables, *withdrawn_tables], role_chains_by_id)
        narrow_own_domain_grants([*tables, *withdrawn_tables], roles)
        # REQ-2278: a tag- or classification-keyed column rule hides its columns from its role and
        # the roles descending from it, once the grants are folded down the chains; its masks
        # are added as the masking rules load (app_loaders._load_masking_rules).
        from provisa.core.repositories import column_rule as _column_rule_repo
        from provisa.security.column_rules import hide_ruled_tables, with_computed_rules

        state.ruled_columns = with_computed_rules(
            await _column_rule_repo.ruled_columns(_pg), [*tables, *withdrawn_tables]
        )
        hide_ruled_tables([*tables, *withdrawn_tables], state.ruled_columns, role_chains_by_id)
        expand_meta_grants(tables, roles)  # REQ-1132
        expand_write_grants(tables, role_parents_by_id)  # REQ-2074
        state.role_chains = role_chains_by_id
        # REQ-2077 (amended 2026-12-21): whether a grant's use has a reader at all.
        from provisa.auth.role_grants import inactivity_rule

        state.inactivity_rule = inactivity_rule(roles)

        # Merge PG-stored allowed_domains into state; inject source naming into table dicts.
        for src_id, src_row in sources.items():
            if pg_domains := list(src_row.get("allowed_domains") or []):
                state.source_allowed_domains[src_id] = pg_domains
        for tbl in tables:
            tbl["source_gql_naming_convention"] = sources.get(tbl["source_id"], {}).get(
                "gql_naming_convention"
            )

        _build.phase(rebuild_trace.VIEWS)
        _build.count(
            tables=len(tables),
            withdrawn_tables=len(withdrawn_tables),
            views=sum(1 for _t in tables if _t.get("view_sql")),
            columns=sum(len(_t.get("columns") or []) for _t in tables),
            relationships=len(relationships),
            roles=len(roles),
            sources=len(sources),
        )
        # Ensure ops tables exist before introspection — idempotent, self-healing if boot seeding
        # raced the otel catalog. No-op for a native engine (telemetry lives in the ops store).
        from provisa.api.startup_seed import _OPS_VIEWS

        state.federation_engine.reseed_ops(_OPS_VIEWS)

        await _register_user_views_in_state(conn, raw_config, tables, withdrawn_tables)
        # REQ-2163: the ontology schema's Class tables, over the tables this build serves.
        from provisa.api._ontology_classes import register_class_tables

        await register_class_tables(conn, tables)
        # REQ-2281: the relationships the entities' groundings and edge declarations generate
        # between the build's tables and the registered entity views.
        from provisa.api._entity_tables import register_entity_tables

        await register_entity_tables(conn, tables, relationships, naming_rules)

        # Schema-currency reconcile (REQ-846/932): converge this environment's own landing tables
        # to the registered shape before introspection reads them. Boot and post-mutation registration
        # both do this for whatever env they touch, but neither runs against an environment created by
        # copying another (REQ-1529/env_create) — its MATERIALIZED/FETCH sources (e.g. an openapi
        # source landed via TrinoPgBackedConnector) would otherwise have no relation for
        # introspect_tables to read, and _build_visible_tables silently drops every table it can't
        # find column metadata for. DDL only, best-effort like the other two call sites.
        # REQ-1912: which tables are read from their replica, and where — a part of the model
        # being built, read before the reconcile and before any statement is lowered against this
        # registry; the replicas its config declares the rows of land first (REQ-2089).
        from provisa.api.model_reload import publish_routes_over_declared_rows

        await publish_routes_over_declared_rows(_stamped_runtime)
        # REQ-2098: a code source its configuration declared is pinned as a save pins it, so its
        # image can be built -- in the background, after its code archives are kept (above).
        from provisa.api.admin._code_source_registration import pin_in_background

        assert _stamped_runtime.model_db is not None, "an environment's sources are its model"
        pin_in_background(
            _stamped_runtime.org_id,
            _stamped_runtime.env,
            _stamped_runtime.model_db,
            _connection_rows,
        )
        _build.phase(rebuild_trace.LANDED_RECONCILE)
        try:
            _landed = await state.federation_engine.reconcile_landed_tables()
            if _landed:
                _rebuild_log.info(
                    "reconciled %d landed table(s) into the materialization store", len(_landed)
                )
        except Exception:
            _rebuild_log.exception("landed-table schema reconcile failed")

        _build.phase(rebuild_trace.INTROSPECT)
        # Introspect the engine metadata
        col_types_converted: dict[int, list[ColumnMetadata]] = introspect_tables(
            state.engine_conn,
            tables,
            sources,
        )

        _gql_remote_srcs = getattr(state, "graphql_remote_sources", {})

        # Inject required GQL args as native filter columns for graphql_remote tables.
        _inject_gql_required_args(tables, _gql_remote_srcs)

        # Build gql_object_columns: {table_name: {col_name: [sub_field_names]}} for JSON extraction
        _gql_object_cols = _build_gql_object_columns(_gql_remote_srcs)

        # Synthesize ColumnMetadata for ops, provisa-admin and graphql_remote tables
        _synthesize_column_metadata(tables, col_types_converted, _gql_remote_srcs)

        # Load API sources and endpoints (Phase U)
        from provisa.api_source.loader import load_api_sources

        state.api_endpoints, state.api_sources = await load_api_sources(_pg, state.source_types)

        # REQ-1915: no boot fill of an API table's collection. Its replica is built by the
        # runner when the model declares one; a request's own calls are fills in the store.

        _build.phase(rebuild_trace.GOVERNANCE)
        # Load RLS rules — domain_id is required so domain-scoped rules (REQ-402)
        # are not silently dropped by build_rls_context. Read through the repo so the
        # encrypted filter_expr (REQ-686) is decrypted back to SQL at this boundary.
        from provisa.core.repositories import rls as _rls_repo

        rls_rules = await _rls_repo.list_all(conn)

        await _load_masking_rules(conn, col_types_converted, roles, role_chains_by_id, tables)
        await _load_kept(conn)  # REQ-1942
        # REQ-1382: what the org records of its members, so a request's attributes resolve
        # without a read (provisa.auth.attributes).
        from provisa.core.repositories import user_attribute as _attr_repo

        _stamped_runtime.reads_saved_parts()
        state.user_attributes = await _attr_repo.org_by_user(conn)
        # REQ-2219: what Provisa holds of its members' entitlements, and the products, agents,
        # glossary terms and judgment bases a list can name, so a request's mask reads nothing.
        from provisa.agents import ask_your_data as _ask_your_data
        from provisa.core.repositories import agent as _agent_repo
        from provisa.core.repositories import data_product as _product_repo
        from provisa.core.repositories import glossary as _glossary_repo
        from provisa.entitlements import store as _entitlement_store
        from provisa.judgments import bases as _bases

        state.held_entitlements = await _entitlement_store.load_held(conn)
        state.role_owner_rows = await _entitlement_store.load_role_owner_rows(conn)
        state.idp_entitlements = await _entitlement_store.load_idp(conn)
        state.data_product_refs = await _product_repo.refs(conn)
        state.agent_refs = (
            _ask_your_data.ref(r["id"] for r in roles),
            *await _agent_repo.refs(conn),
        )
        state.glossary_term_refs = await _glossary_repo.term_refs(conn)
        state.judgment_basis_ids = await _bases.basis_ids(conn)
        await _check_fakes(conn)  # REQ-1494

        tracked_functions, tracked_webhooks = await _load_tracked_functions_and_webhooks(
            conn, tables, domains
        )
        # REQ-1677, REQ-2155: a role's own rule for a table (REQ-1679: or an action) AND the OR of
        # what its parents resolve, their rules on the domains above the table's among them.
        # REQ-1384: one predicate per (role, table) — the table's own or its domain's rule,
        # AND-ed with every rule on a tag the table carries and (REQ-1363) with the rule on every
        # domain above the table's. Resolved here so the governance
        # path reads the one table-keyed rule it always has.
        # REQ-2188: each right resolved on its own.
        from provisa.core.repositories import tag as _tag_repo
        from provisa.security.inheritance import expand_grants
        from provisa.security.row_filters import resolve_rules_by_right

        rls_rules = resolve_rules_by_right(
            rls_rules,
            tables,
            role_parents_by_id,
            [*tracked_functions, *tracked_webhooks],
            role_chains_by_id,
            await _tag_repo.list_assignments(conn),
            _domain_parents,
        )
        # REQ-2281 GOVERNANCE: each entity link table's read rules, derived from its inputs'.
        from provisa.entities.governance import with_link_rules

        rls_rules = with_link_rules(rls_rules, tables, state.entity_link_inputs, roles)
        # REQ-2281 (amended 2026-12-14): each hub and values table's rows held to their sources.
        from provisa.entities.governance import held_whole, with_held_masks, with_held_rules

        state.entity_held_whole = held_whole(
            rls_rules, tables, state.entity_held_inputs, roles, state.masking_rules
        )
        # REQ-2281 (amended 2026-12-23): a hub's to their names alone, for a role not reading every
        # source of it whole. Both are read from the rules and masks of the sources.
        held_masks = with_held_masks(
            rls_rules, tables, state.entity_held_inputs, roles, state.masking_rules
        )
        rls_rules = with_held_rules(
            rls_rules, tables, state.entity_held_inputs, roles, state.masking_rules
        )
        state.masking_rules = held_masks
        # REQ-2281 (amended 2026-12-20): no key map of two domains by values its reader is masked.
        from provisa.entities.governance import without_masked_pairs

        without_masked_pairs(tables, state.masking_rules, {})
        # REQ-2282 GOVERNANCE: a schema mention in a link table only for a role that sees the
        # table or column it names.
        from provisa.entities.served import LINKS, served_ids
        from provisa.entities.text.found import schema_targets
        from provisa.entities.text.governance import with_schema_mention_rules
        from provisa.entities.text.scope import load_targets

        _served_links = {i.link_table_id for i in state.entity_link_inputs}
        _link_ids = served_ids(tables)
        rls_rules = with_schema_mention_rules(
            rls_rules,
            tables,
            {
                _link_ids[(LINKS, t.domain_id)]
                for t in await load_targets(conn)
                if (LINKS, t.domain_id) in _link_ids
            }
            & _served_links,
            await schema_targets(conn),
            [r["id"] for r in roles],
        )

        _build.phase(rebuild_trace.WRITE_CAPABILITY)
        # REQ-1317/1319: the metric registry feeds schema generation and raw-SQL expansion.
        # Read from the DB — the settled registry: the config loader upserts config-declared
        # metrics into it, and admin mutations (upsertMetric, registerFact) write it directly.
        # Publishing state.config.metrics here instead would hide every runtime-registered
        # metric from `metrics.<name>` queries until the next config reload.
        from provisa.core.models import Metric as _MetricModel
        from provisa.core.repositories import metric as _metric_repo

        _metric_models = [
            _MetricModel(
                name=r["name"],
                expression=r["expression"],
                datatype=r["datatype"],
                description=r["description"],
                ai_context=r["ai_context"],
                visible_to=list(r["visible_to"]),
                from_fact=r["from_fact"],
                public=r["public"],
            )
            for r in await _metric_repo.list_all(conn)
        ]
        _metric_dicts = [m.model_dump() for m in _metric_models]
        from provisa.core.repositories import property_graph as _graph_repo

        _declared_graphs = await _graph_repo.list_all(conn)  # REQ-2515
        expand_grants(_metric_dicts, role_chains_by_id)  # REQ-1677
        expand_grants(tracked_functions, role_chains_by_id)
        # REQ-2131: a column transform is admitted like any command (action_exec.admit_command).
        expand_grants(list(state.column_transforms.values()), role_chains_by_id)
        expand_grants(tracked_webhooks, role_chains_by_id)

        # REQ-1903: stable gRPC proto field numbers across schema regenerations — loaded from this
        # org's tenant DB before the build, persisted after it sees every role's + the wire
        # schema's columns.
        from provisa.grpc.field_numbering import (
            load_field_number_allocator,
            persist_field_numbers,
        )

        _field_numbers = await load_field_number_allocator(conn)

        # The data writes each table's source can take, decided once here and carried on its
        # record (executor/write_capability.py): the write admission, the GraphQL and gRPC write
        # surfaces and the admin table page all read it. A withdrawn table's too: its steward's
        # preview builds the role's context with it among the tables (REQ-1921).
        from provisa.executor.write_capability import (
            table_write_ops,
            table_write_refused_forms,
            table_write_limit,
            table_write_returns_rows,
        )

        for _t in [*tables, *withdrawn_tables]:
            if _t.get("source_withdrawn"):
                # REQ-1921: a withdrawn source is attached by no engine and has no pool: its
                # tables take no write, and its type is not among the sources this build read.
                _t["write_ops"], _t["write_returns_rows"], _t["write_refused_forms"] = [], False, []
                continue
            # A view has no source of its own to write to; every other table's source is typed.
            _stype = None if _t.get("view_sql") else state.source_types[_t["source_id"]]
            # REQ-1997: where the source's file is decides whether it takes writes.
            _spath = None if _t.get("view_sql") else sources[_t["source_id"]].get("path")
            _t["write_ops"] = sorted(
                table_write_ops(_t, _stype, state.federation_engine.engine, source_path=_spath)
            )
            # REQ-2272: a refused write names the kind of table whose format decides its writes;
            # only such a table carries one.
            _limit = table_write_limit(_t, _stype)
            if _limit is not None:
                _t["write_limit"] = _limit
            _t["write_returns_rows"] = table_write_returns_rows(
                _t, _stype, state.federation_engine.engine, source_path=_spath
            )
            _t["write_refused_forms"] = sorted(
                table_write_refused_forms(
                    _t, _stype, state.federation_engine.engine, source_path=_spath
                )
            )

    _build.phase(rebuild_trace.COMPILE)
    # REQ-1882, REQ-1900: the per-role compile needs no database, and is the rebuild's longest
    # phase: it runs with this rebuild's connection given back, so concurrent requests and the
    # health probe are not kept waiting at the connection gate for all of it.
    from provisa.compiler.names_table import NamesClashRefused
    from provisa.core.repositories import model_names as _model_names

    # REQ-2438: before the contexts, which refuse a metric of one table by itself: every metric
    # that does not compile is named, one composed of it included.
    compile_model_metrics(
        state,
        {m.name: m for m in _metric_models},
        _registered_tables,
        [*relationships, *withdrawn_relationships],
    )
    try:
        _checked = _build_and_register_schemas(
            roles=roles,
            tables=tables,
            relationships=relationships,
            col_types_converted=col_types_converted,
            naming_rules=naming_rules,
            domains=domains,
            domain_prefix=domain_prefix,
            kafka_physical=kafka_physical,
            tracked_functions=tracked_functions,
            tracked_webhooks=tracked_webhooks,
            gql_object_cols=_gql_object_cols,
            rls_rules=rls_rules,
            metrics=_metric_dicts,  # REQ-1319
            field_numbers=_field_numbers,
            withdrawn_tables=withdrawn_tables,  # REQ-1921
            withdrawn_relationships=withdrawn_relationships,  # REQ-1921
        )
    except NamesClashRefused as refused:
        # REQ-194: the clashes are kept for the names report, each naming both objects.
        async with state.model_db.acquire() as conn:
            await _model_names.write_refused_clashes(conn, refused.clashes)
        raise

    # REQ-2125: the checker targets a request reads (a grant, a product's promised checks) are
    # this build's, published with its names table; the stored copy is the after-answer pass's.
    state.checked_targets = _checked

    _build.phase(rebuild_trace.FIELD_NUMBERS)
    # REQ-1903: stored before the answer, so a wire field's number is the same after a restart.
    async with state.model_db.acquire() as conn:
        await persist_field_numbers(conn, _field_numbers)

    _build.phase(rebuild_trace.PUBLISH)
    # REQ-263, REQ-264, REQ-265: publish filtered table+column dicts for raw-SQL governance
    # (pgwire / Flight SQL / airport). build_governance_context reads state.tables to derive
    # visible_columns and all_columns; without this assignment the list is always empty and
    # column visibility + masking are silently skipped on every raw-SQL transport.
    state.tables = tables
    # REQ-1132: publish the resolved relationship registry alongside tables so the raw-SQL
    # governance path can compute 1-hop meta row scoping.
    state.relationships = relationships
    # REQ-1317: publish the DB-backed metric registry alongside tables so the raw-SQL
    # path can expand `metrics.<name>` queries into governed aggregates (loaded above,
    # same registry the admin surfaces read — runtime-registered metrics included).
    state.metrics = {m.name: m for m in _metric_models}
    # REQ-2515: over the whole model, a withdrawn table of which is none of a graph's.
    state.property_graphs = DeclaredGraphs(
        [declared_graph(g) for g in _declared_graphs], state.view_context, tables
    )
    # REQ-247: the ABAC approval hook and its scopes, from the loaded config and this build's rows. Built
    # here, not at app creation, where the config is not loaded yet (issue #344), and with the
    # model they approve the reads of. The hook is every org's: from reading the config to the hook
    # being in force on all of them no other build puts one in force, so none is of an older config.
    from provisa.core import request_deadline
    from provisa.core.limits import longest_request_timeout
    from provisa.security.meta_role import publish_with_meta_roles

    lower_view_sql(state)
    # Before the model is in force: which views' stored rows are of the definitions it gives them.
    from provisa.mv.view_rebuild import settle_recorded

    await settle_recorded(state)
    # REQ-2100: the identity a built code host accepts, where the engine attaching it reads it, and
    # each dev-mode source's code and credential (REQ-2267). Before the model is in force: a read
    # it governs is answered by the code and account it names (REQ-1914), while the model before
    # refuses a source whose connection has moved.
    from provisa.codesource.attach import prepare as _prepare_code_hosts

    await _prepare_code_hosts(state)
    # Read before the lock is taken: just after a settings change it is a read of the store.
    _longest_request_s = longest_request_timeout()
    _shield = request_deadline.shielded()
    with state.org_registry.approval_hook_lock:
        _setup_approval_hook(state, _hooked_tables, sources)
        # REQ-1905: a request may be what builds (a configuration upload). Its deadline does not
        # land between its model being in force and that model's hook being on every org.
        with _shield.lock:
            _shield.settle()
            # REQ-1914: every part a request is governed by -- roles, surfaces, masks, tables, the
            # registries above -- is in force from here, in one assignment: until it, each request
            # was governed by the model before, whole.
            publish_with_meta_roles(
                state, _stamped_runtime, {r["id"] for r in roles}, _longest_request_s
            )
            _deploy_approval_hook(state)

    # REQ-2176: a graph session whose principal's rights this build changed (a grant of one of
    # its roles) is ended.
    from datetime import UTC as _UTC, datetime as _datetime

    from provisa.api.graph_session import sweep as _sweep_graph_sessions

    await _sweep_graph_sessions(state, _datetime.now(_UTC))

    # REQ-1921: no reader is answered from a table or view that has been withdrawn since the last
    # build: its cached responses go. Entries are kept by place, not by table, so the place is
    # purged.
    from provisa.cache.tenancy import purge_when_withdrawn

    await purge_when_withdrawn(state, frozenset(t["id"] for t in withdrawn_tables))

    # Cache raw build data for on-demand domain-filtered schema generation
    state.schema_build_cache = {
        "tables": tables,
        "relationships": relationships,
        "column_types": col_types_converted,
        "naming_rules": naming_rules,
        "domains": domains,
        "domain_prefix": domain_prefix,
        "sql_naming_convention": active_sql_convention(),
        "functions": tracked_functions,
        "webhooks": tracked_webhooks,
        "enum_types": state.pg_enum_types,
        "physical_table_map": physical_table_map(
            _META_TABLE_ALIAS, ONTOLOGY_TABLE_ALIAS, kafka_physical=kafka_physical
        ),
        "metrics": _metric_dicts,  # REQ-1319
    }
    next_schema_version()
    _stamped_runtime.model_stamp = _stamps[_config_stamp.MODEL]  # REQ-1914
    _stamped_runtime.build_stamp = _stamps[_config_stamp.BUILD]
    # REQ-194: the names the prod build's clash policy derived are frozen as aliases before the
    # answer: they are model rows, and a later build must find them whether or not this build's
    # after-answer pass has run. The stored names table itself is the pass's. An env build (a
    # sandbox environment's runtime, REQ-2006) writes neither: its model is the prod's.
    _names_built = state.names_table
    if _env == PROD:
        assert _names_built is not None, "the build stores the names table it built"
        async with state.model_db.acquire() as conn:
            await _model_names.freeze_aliases(conn, _names_built.frozen_aliases)
    _build.phase(rebuild_trace.FINALIZE)
    await _finalize_rebuild_state(_rebuild_log)
    _build.phase(rebuild_trace.MEASURE)
    # REQ-1494: the measured values faked reads compute from, taken from the model just built.
    from provisa.fakes.measured import measure_model

    await measure_model(state)
    await read_registry(state)  # REQ-2403: no request pays for the registry this build published
    _build.phase(rebuild_trace.CONVERGE)
    # REQ-1915: replicas converge to the model just built — a build is requested for every
    # declared replica that has none (or whose definition changed), and a replica the model no
    # longer declares is retired. This is the one place: the boot build, the build after this
    # worker's own change, and the reload of another worker's change all pass here, so no save
    # or delete path asks for a build or a drop itself. Detached: the model build must not
    # wait on, or be stopped by, a replica store or a source. An org's runtime build starts it
    # itself (``converge=False``), once its template's seed is adopted.
    if converge:
        start_replica_convergence()
    source_indexes.start(state)  # REQ-2404

    # REQ-1914: the compiled model is published and a request reads it. What this build derives
    # that no request is governed by is its after-answer pass, which supersedes the pass of
    # every build of this runtime before it.
    _after = build_after_answer.Pass(
        record=rebuild_trace.AfterAnswer(
            runtime=runtime_key(require_current_org(), current_env.get()),
            org_id=_build.org_id,
            env=_build.env,
            cause=_build.cause,
            stamps=_build.read_stamps,
        ),
        steps=_after_answer_steps(
            runtime=_stamped_runtime,
            env=_env,
            announce=announce,
            checked=_checked,
            names=_names_built,
            build=_build,
        ),
    )
    _build.after = _after.record
    _runs_it_here = not is_connection_loop(asyncio.get_running_loop())
    build_after_answer.publish(_after, claimed=_runs_it_here)
    if _runs_it_here:
        # REQ-1882 (amended 2026-09-29), ``run_lifecycle_work``'s rule: at lifespan startup, on
        # the process loop before any request is served, the pass runs here so boot is ordered
        # (listeners, ingest engines and scheduler jobs are wired before the next startup step)
        # and a step that fails is the boot build's failure (J743). The warm-up is never waited
        # for here: the entry hands it to a background worker with every other build's pass, and
        # readiness waits for that (REQ-2403, app_startup._warmup_readiness).
        await build_after_answer.run(_after, before=rebuild_trace.WARM_UP)


def _after_answer_steps(
    *,
    runtime: "OrgRuntime",
    env: str,
    announce: bool,
    checked: Mapping[int, int],
    names: "NamesTable | None",
    build: rebuild_trace.BuildRecord,
) -> dict[str, Callable[[], Awaitable[None]]]:
    """The after-answer pass of one build (REQ-1914): a step per phase of
    ``rebuild_trace.AFTER_PHASES``, in order. Each holds what it writes of the build it follows
    (``checked``, ``names``, the runtime's build inputs); the rest it reads from the runtime as
    it stands when the step runs, which a newer build may have replaced -- that build's pass
    then writes every one of these again.

    WHAT A REQUEST READS BETWEEN A BUILD'S ANSWER AND ITS PASS. Nothing here governs a request:
    visibility, row rules, masks, view text, names and the schema's version are published before
    the answer. Each step's output shows the build before until the step has run:

    * the lineage edge table -- the meta domain's lineage views (REQ-2129: it may lag one pass);
    * the checker targets -- the meta domain's ``checked_table_id`` and a product's promised
      checks name the table each checker checked as of the build before;
    * the stored names table -- read only by the meta domain's names report and the names its
      views label objects with. Every name a query, a catalog listing or an introspection is
      answered by is the in-memory names table of the published model, never the stored one;
    * the offers' contracts and the catalog notice -- derived from the three above, in that
      order, so a contract is never derived from a names table older than its lineage;
    * the lifecycle wiring -- a listener, ingest engine or poll job of a source just registered
      starts with the pass;
    * the stored views' rebuilds -- a view whose kept rule inputs a rule change changed is built
      again from the pass; until that build publishes, a reader whose rule reads a column it adds
      is refused by name;
    * the warm-up -- a role's surface is built by the first request that reads it;
    * the check of the sources' column types, started after it (REQ-2320) -- a column that has
      drifted is refused once the check has found it.
    """
    from provisa.core.repositories import model_names as _model_names

    async def derived_writes() -> None:
        assert state.model_db is not None
        async with state.model_db.acquire() as conn:
            # REQ-2129: the model's column lineage edges, read by the meta domain's lineage views.
            from provisa.api.admin.lineage_router import write_lineage_edges

            await write_lineage_edges(conn, state)

            # REQ-2125: the table each checker checks, as the build resolved it, for the meta
            # domain.
            from provisa.dq.registration import write_checker_targets

            await write_checker_targets(conn, checked)

            # REQ-2219: every holder's effective rows recomputed over the model built, batched
            # for the org; a build that moved no bit appends nothing. A record, never what a
            # request is enforced from (the in-memory mask is). An env build's model is the
            # prod's, whose pass writes them.
            if env == PROD:
                from provisa.entitlements.effective_store import write_every_holder

                await write_every_holder(cast("Connection", conn), state)

    async def names_table() -> None:
        # REQ-194: the prod build's names table. An env build (a sandbox environment's runtime,
        # REQ-2006) skips it: its model is the prod's, the prod's pass writes it, and the
        # SHARE ROW EXCLUSIVE lock the write takes would hold up every concurrent sandbox open.
        # ``announce=False`` (REQ-1914) is a reload of a change another worker made: that worker
        # built the same model and writes its names table; this one serves from the names table
        # it built in memory, and its meta reports read the one that worker stored.
        if env != PROD or not announce:
            return
        assert state.model_db is not None
        assert names is not None, "the build stores the names table it built"
        from provisa.compiler.names_table import stored_name_rows
        from provisa.federation.replica_routing import replica_tables

        # REQ-194 (THE NAMES TABLE SPANS THE DATA ESTATE): beside the model's own names, each
        # object's name where it lives -- the bound engine and the replicas it keeps, the export
        # targets that carry it, the glossary terms it realises.
        engine = state.federation_engine.engine
        replicas = {}
        for src, reg in await replica_tables(engine, state):
            address = engine.backend.replica_address(
                state,
                source_id=src.id,
                schema_name=reg["schema_name"],
                table_name=reg["table_name"],
            )
            replicas[(src.id, reg["schema_name"], reg["table_name"])] = (
                address.schema,
                address.table,
            )
        async with state.model_db.acquire() as conn:
            estate = await _model_names.read_estate(
                conn, org_id=require_current_org(), engine=engine.name, replicas=replicas
            )
            await _model_names.write_names_table(conn, stored_name_rows(names, estate))

    async def announce_change() -> None:
        # ``announce=False`` (REQ-1914) is a reload: the worker that made the change derives and
        # tells.
        if not announce:
            return
        # REQ-2180: a product's contracts are derived from its offers applied to the model
        # built -- its members, their columns, the masks and row rules its offers' roles read
        # under -- so the process that made the change derives them again, before the catalogs
        # hear of it. An env build's model is the prod's, whose build derived them.
        if env == PROD:
            from provisa.api.offer_derivation import rederive_all

            assert state.model_db is not None
            # Detached from the request that made the change, whose model change has closed:
            # an offer listed for review is a change of its own (REQ-1524). Inline (boot), it
            # joins the change already open.
            async with (
                model_change.scope("offers' contracts derived again from the model built"),
                state.model_db.acquire() as conn,
            ):
                await rederive_all(cast("Connection", conn), state)
        # REQ-1072: the governed model changed, so the external catalog is now stale. Every
        # model change is followed by a build and every build by its pass, which is why the
        # event is posted here rather than at each mutation — a new mutation cannot forget to.
        from provisa.api.metadata_export.publishing import notify_model_changed

        await notify_model_changed(state.active_org_id, reason="schema rebuild")

    async def lifecycle() -> None:
        # REQ-1882 (amended 2026-09-29): process-lifetime listeners, ingest engines and
        # scheduler jobs. On the pass's background worker for every build but the boot's, as
        # the connection loop a request built on stops running when its request ends.
        await _rewire_lifecycle()
        # REQ-2158 (amended 2026-11-27): each member whose cache never expires is type-checked
        # once after each build, after ``announce`` derived its offers' contracts. Every worker's
        # build schedules it, a reload included, and the scheduler's holder runs it (REQ-1900).
        # Prod's only, as the interval checks are (``register_org_triggers``).
        if env == PROD:
            from provisa.dq.scan import type_check_after_build

            await type_check_after_build(runtime.org_id)

    async def view_rebuilds() -> None:
        # REQ-2006: every reload of the deployment's model ends here on the sandbox tier too. Built
        # by its engine, a view would be stored where the deployment's API does not read it and
        # recorded as built in the state that API goes by.
        from provisa.core.org_ids import runs_jobs_of

        if not runs_jobs_of(runtime.org_id):
            return
        # A view read from its stored rows alone, now defined otherwise than they were built, is
        # refused by name until it is built again: that build starts here (mv/view_rebuild.py).
        from provisa.mv.view_rebuild import rebuild_redefined

        await rebuild_redefined(state)
        # REQ-2131: a change to a row rule that changes which input columns a stored view's rows
        # keep builds the view again; until it publishes, a reader whose rule reads a column it
        # adds is refused by name (mv/transform_view_rules.py).
        from provisa.mv.transform_view_rules import rebuild_for_rules

        await rebuild_for_rules(state)
        # REQ-2282: a domain's library documents or sections table just created gets its one
        # full build; a built one is refreshed a document at a time, never rebuilt whole.
        from provisa.reference_library.domain_tables import first_builds

        await first_builds(state)
        # REQ-2281 (amended 2026-12-01): an entity view just registered gets its first build,
        # on a background worker as the redefined views' rebuilds are: the pass (a boot's
        # included, which /health waits on) never waits for it.
        from provisa.api import demo_templates
        from provisa.api.sandbox_tier import is_template_org
        from provisa.entities.views import start_first_builds

        if is_template_org(runtime.org_id) and demo_templates.from_image():
            # REQ-2006: a template imported from the demo image holds every entity view built,
            # each with its record, and the open that builds its runtime copies both next. Started
            # here, a build held a view's claim as that open read its record, and the visitor was
            # refused. A template prepared here is rebuilt from its configuration, its records
            # with it (demo_templates.rebuild_template), so its views are still built here.
            return
        start_first_builds(state)

    warm_inputs = runtime.role_build_inputs

    async def warm_up() -> None:
        from provisa.api.app_loaders import warm_role_surfaces
        from provisa.api.sandbox_tier import own_org
        from provisa.core.org_ids import is_sandbox_tier_org

        if own_org() is not None or is_sandbox_tier_org(runtime.org_id):
            # REQ-2006 (amended 2026-11-30): a demo template's or visitor sandbox's role surfaces
            # are built when a request first acts as the role (LazySurface), as every role's are
            # before this pass reaches it. Built for every role here, the surfaces of roles no
            # request of its org acts as -- every role of a template, which no visitor queries --
            # were ~100 MB of each of the sandbox VM's ~40 processes, and of each org of a tier
            # that serves them all in one process; a sandbox's tour roles are built by its tour's
            # warm-up (demo_warmup).
            return
        await warm_role_surfaces(runtime, warm_inputs, build=build, serving=lambda: state.is_warm)

    async def warm_up_then_check() -> None:
        await warm_up()
        # REQ-2320: on every worker, each of which refuses the reads of a column that has drifted.
        # Last, and detached: listing every source's columns is work beside which the save that
        # made this build was answered in twice its time. A newer build's pass starts its own.
        column_drift.start(state)

    return {
        rebuild_trace.DERIVED_WRITES: functools.partial(_as_the_system, derived_writes),
        rebuild_trace.NAMES_TABLE: functools.partial(_as_the_system, names_table),
        rebuild_trace.ANNOUNCE: functools.partial(_as_the_system, announce_change),
        rebuild_trace.LIFECYCLE: functools.partial(_as_the_system, lifecycle),
        rebuild_trace.VIEW_REBUILDS: functools.partial(_as_the_system, view_rebuilds),
        rebuild_trace.WARM_UP: functools.partial(_as_the_system, warm_up_then_check),
    }


async def _as_the_system(step: Callable[[], Awaitable[None]]) -> None:
    """One phase of a build's after-answer pass. REQ-2188: a build's writes are the system's,
    whoever's request ran it: no row rule holds them, in the pass as in the build."""
    with model_row_rules.unnarrowed():
        await step()


async def _rewire_lifecycle() -> None:
    # REQ-1745: re-wire push-source landing and ingest engines on EVERY rebuild, not only
    # register_runtime's per-org build (that call site never fires for the default/single-tenant
    # path this function is on when a mutation calls `_rebuild_schemas()` directly — e.g.
    # schema_mutation.py's registerTable). Without this, a kafka/websocket/ingest source
    # registered live through the Sources+Register Table forms never got its listener started or
    # its ingest engine/DDL built at all: state.push_listener_disconnects/state.ingest_tables
    # stayed exactly as they were at process boot, forever, on a server that never restarts. Both
    # calls are idempotent by design (wire_push_listeners skips nodes already running;
    # _init_ingest_engines rebuilds its maps fresh from the DB each call), so calling them again
    # here is never harmful, only occasionally redundant with register_runtime's own call.
    from provisa.events.push_wiring import wire_push_listeners

    # A step that fails is the pass's failure (J743): inline at boot it fails the boot build;
    # detached, it is recorded on the pass and logged with the phase (build_after_answer).
    await wire_push_listeners(state=state, log=logging.getLogger(__name__))
    # REQ-1895: the fill tables of a source's connection no model holds any more go. After the
    # build that put its model in force: every worker refuses that connection by then.
    from provisa.api_source.fill_cache import drop_fills_moved_from

    await drop_fills_moved_from(state)
    await _init_ingest_engines()
    # REQ-1770: a table on a poll-only adapter-fetch source (rss is the current example) only got
    # its poll job (re)registered by wire_event_loop, which register_runtime calls but this
    # function does not — a table registered against an already-running runtime (the common case
    # outside a fresh per-org build) had no poll job until the next org-runtime rebuild. Calling
    # wire_event_loop here too was tried and reverted: it re-derives adapter_loaders and re-walks
    # every registered source's poll-job registration on EVERY schema rebuild (not just ones
    # involving a new poll-only source), and broke an unrelated already-registered sqlite source's
    # live queries in testing. Fixed instead with wire_new_poll_jobs (provisa/events/app_wiring.py):
    # a per-node-scoped rewire mirroring wire_push_listeners' own state.push_listener_disconnects
    # idempotency via state.poll_jobs_registered — it registers a poll job ONLY for a node that
    # doesn't already have one, appending its processor into the SAME list object the running tick
    # job's closure already holds, rather than re-deriving/re-walking every other source's spec.
    from provisa.events.app_wiring import retire_unwired_nodes, wire_new_poll_jobs

    try:
        # A table deleted or a view retired leaves the loop before the new nodes join it.
        await retire_unwired_nodes(state=state, log=logging.getLogger(__name__))
        await wire_new_poll_jobs(state=state, log=logging.getLogger(__name__))
    except RuntimeNotBuilt as gone:
        # The runtime this rebuild is for was dropped while it ran (a change of the
        # environment's data, an engine wake): the one built in its place wires its own.
        left_to_the_next_runtime(gone, "poll-job wiring after a schema rebuild")

    # REQ-1865: re-wire the row-materialize background refresh drain + reaper on EVERY rebuild,
    # same posture as wire_push_listeners above (registered jobs are idempotent via
    # replace_existing=True, and the row_materialize table set is derived fresh each call, not
    # incrementally like wire_new_poll_jobs) — so a table that becomes row-level while the
    # server runs (a config reload; no admin mutation or UI field sets the flag) gets its
    # background jobs without requiring a restart.
    _scheduler = getattr(state, "_scheduler", None)
    if _scheduler is not None:
        from provisa.events.row_materialize_lifecycle import wire_row_materialize_background

        _rm_cfg = getattr(getattr(state, "config", None), "row_materialize", None)
        if _rm_cfg is not None:
            await wire_row_materialize_background(
                _scheduler,
                state=state,
                log=logging.getLogger(__name__),
                tick_seconds=_rm_cfg.refresh_tick_seconds,
                reap_interval_seconds=_rm_cfg.reap_interval_seconds,
                reap_grace_period=_rm_cfg.reap_grace_period,
                reap_batch_size=_rm_cfg.reap_batch_size,
            )


def _boot_generation(launch: str | None, engine_start: str | None) -> str | None:  # REQ-1900
    """The generation this process's once-per-launch boot work belongs to, or ``None`` for a
    process that is not a worker of a launch. Everything that work is derived from is in it
    (``boot_inputs.generation_inputs``), so a worker, or a restart, whose inputs differ from the
    ones the work was done for does the work itself. ``engine_start``: the engine start that
    answered before the work, which holds the catalogs it issued."""
    if launch is None:
        return None
    from provisa.api.boot_inputs import generation_inputs
    from provisa.core.boot_lock import boot_generation

    inputs = generation_inputs(state, launch, Path(config_path_str()))
    return boot_generation(launch, engine_start, **inputs)


async def _once_per_launch(log: logging.Logger) -> None:  # REQ-1900
    """Everything the boot writes to the control plane and the engine's shared catalogs: the
    deployment's (:func:`_deployment_boot`), then the hosted sandbox org's or, on the sandbox tier,
    its demo templates'."""
    await _deployment_boot(log)

    # REQ-1598: the org the public "Try it Out" invite admits visitors to. Seeded after the
    # registry and the org runtime are up, so a redemption never arrives at an org that is
    # missing.
    await _seed_sandbox_org(log)


async def _deployment_boot(log: logging.Logger) -> None:  # REQ-1900, REQ-2006
    """The deployment's once-per-launch work: its identity provider's configuration, the default
    org's model laid out, seeded and built, its install settings and its graphql demo. On the
    sandbox tier under a supervisor this runs once for the tier, at the supervisor's start
    (:func:`boot_sandbox_tier`), and in none of its children (REQ-2006, amended 2026-12-08)."""
    from provisa.api.setup_router import (
        _idp_override,
        _seed_idp_accounts,
        configure_idp_before_build,
    )

    # REQ-1267: when PROVISA_IDP names an identity provider (e.g. firebase from the
    # GCP/installer deploy) but the config carries no auth section, configure it now — BEFORE any
    # request reaches the middleware — so the server enforces auth from its first request instead
    # of serving an unsecured admin window until the UI happens to call /setup/status.
    #
    # REQ-1472: the call is made whenever PROVISA_IDP names a provider, not only when the auth
    # section is absent. An already-configured deployment takes the reconcile path, which fills in
    # keys a deploy predating them never wrote (the break-glass account and its signing key) and
    # leaves everything else exactly as configured.
    #
    # REQ-1900: once per launch — it writes the config FILE, including a freshly generated
    # signing key. Run per worker, each worker would sign sessions with a key of its own.
    #
    # Written before the build, so the boot's one build serves it: written after, it took a
    # second full build (about 108 s on a coordinator) to pick it up.
    _idp = _idp_override()
    _idp_fresh = configure_idp_before_build(_idp) if _idp else False

    await _load_and_build()

    # REQ-2135: a local start's install step -- server.public_url, when unset, is stored as
    # the address its server listens on, the operator setting Deployment settings shows.
    if state.admin_db is not None:
        from provisa.core.local_install import set_public_url

        set_public_url(state.admin_db)

    # A first configuration's accounts (basic's admin) are seeded once the build has the stores up.
    if _idp and _idp_fresh:
        await _seed_idp_accounts(_idp, state.admin_db)

    await _auto_register_graphql_demo(log)
    _fill_demo_context(log)


#: What :func:`_boot` did with the once-per-launch work: did it, found another worker of the
#: launch had, or left it to the sandbox tier's supervisor (a sandbox child, REQ-2006).
BOOT_APPLIED = "applied"
BOOT_FOUND_COMPLETE = "found complete"
BOOT_LEFT_TO_THE_TIER = "left to the tier"


async def _boot(log: logging.Logger, launch: str | None, platform_url: str) -> str:
    """This process's boot, bound to the deployment's org (``state.org_id``): the once-per-launch
    work unless it is done, then the per-worker half. Answers which (``BOOT_*``).

    REQ-1900: `--workers N` runs this in N processes at once. The first worker to take the boot
    lock does the once-per-launch work under it and records its generation complete; every other
    worker takes the lock only to read that record, then does its per-worker half with no lock
    held -- all of them at the same time. A restart finds the last launch's record and does the
    same when nothing the work is done from has changed (amended 2026-12-11). A process outside a
    launch (no launch id) has no generation and does the whole boot under the lock. Waiting for
    the lock blocks this thread, which at startup has nothing else to serve."""
    from provisa.api.sandbox_tier import own_org
    from provisa.core.boot_lock import control_plane_boot_lock

    if own_org() is not None:
        # REQ-2006 (amended 2026-12-08): a demo template's or a visitor sandbox's own process
        # builds its own org only. The deployment boot -- the default org's schema laid out, the
        # built-in sources seeded, the org registry view rebuilt -- ran once for the tier at its
        # supervisor's start (boot_sandbox_tier), so the child takes no boot lock and writes none
        # of it: under the lock every child waited on every other child's boot, and a child's
        # start grew with the number of demos and sandboxes running. It builds this process
        # (the per-worker half), then its own org's work: its template, or its demo's embedding
        # models (_seed_sandbox_org).
        async with model_change.scope("boot"):
            await _load_and_build(apply=False)
            await _seed_sandbox_org(log)
        return BOOT_LEFT_TO_THE_TIER
    scope = state.org_id
    with control_plane_boot_lock(platform_url) as lock:
        # Sampled before the work: a coordinator that restarts during it has lost what was issued.
        engine_start = state.federation_engine.answering_start() if launch else None
        found = lock.completed(scope, _boot_generation(launch, engine_start))
        if not found:
            # REQ-1524: what the boot writes to the model is one change, committed at its end.
            async with model_change.scope("boot"):
                await _once_per_launch(log)
            # Computed again: the work above may have rewritten the config file (the auth
            # section), and the generation the other workers compute is of the file as it now
            # stands.
            lock.mark_completed(scope, _boot_generation(launch, engine_start))
    if not found:
        return BOOT_APPLIED
    async with model_change.scope("boot"):
        await _load_and_build(apply=False)
    return BOOT_FOUND_COMPLETE


async def boot_sandbox_tier(log: logging.Logger, platform_url: str) -> None:  # REQ-2006
    """The sandbox tier's deployment boot, run once at its supervisor's start, before any child
    starts (provisa/api/sandbox_tier_boot.py; REQ-2006, amended 2026-12-08): under the boot lock,
    the deployment's once-per-launch work (:func:`_deployment_boot`). Not the demo templates': each
    is its own process's. Bound to the deployment's org (``state.org_id``)."""
    from provisa.api.sandbox_tier import own_org, serves_sandboxes
    from provisa.core.boot_lock import control_plane_boot_lock

    if not serves_sandboxes() or own_org() is not None:
        raise RuntimeError(
            "The sandbox tier's deployment boot runs in a process of the tier serving no one org"
        )
    with control_plane_boot_lock(platform_url):
        async with model_change.scope("boot"):
            await _deployment_boot(log)


@audit_records_kept  # REQ-2410: whatever becomes of the shutdown below
@asynccontextmanager
async def lifespan(_app: FastAPI):  # pyright: ignore[reportUnusedParameter, reportUnusedVariable]
    """App lifespan: load config and build schemas at startup."""
    _log = logging.getLogger("uvicorn.error")
    # #338: the embedded engine opens a file per Parquet file it reads; the soft open-file limit
    # a process starts with (256 on macOS) is raised to the hard limit, once, before anything
    # opens. POSIX only: elsewhere there is no such limit to raise.
    if sys.platform != "win32":
        from provisa.core.open_files import raise_open_file_limit

        raise_open_file_limit(_log)
    # Set up in-memory log buffer for debugging (max 1000 lines)
    from provisa.api.debug_logs import DebugLogBufferHandler

    buffer_handler = DebugLogBufferHandler(capacity=5000)
    buffer_handler.setFormatter(
        logging.Formatter("%(asctime)s - %(name)s - %(levelname)s - %(message)s")
    )
    logging.getLogger().addHandler(buffer_handler)
    # WARNING and above from every provisa.* module, printed on the server's own log: without
    # this they reach only the root handlers (the buffer above, the OTLP export), never stderr.
    from provisa.core.server_log import send_module_logs_to_server_log

    send_module_logs_to_server_log()
    state.schema_boot_id = uuid.uuid4().hex
    # REQ-1316: background work a shutdown refused is accepted again by this start (an earlier
    # lifespan in this process whose shutdown raised before reopening it).
    from provisa.core.connection_loop import reopen_background

    reopen_background()
    from provisa.core import source_watch as _source_watch

    _source_watch.reopen()  # REQ-1914: likewise the watching of sources such a shutdown stopped
    # REQ-1316: an engine an earlier lifespan in this process closed refuses work until a lifespan
    # opens it (NativeEngineBackend.open). The shared engine outlives each app; so may an org's.
    for _oid in state.org_registry.all_org_ids():
        _rt = state.org_registry.get(_oid)
        if _rt is not None and _rt.federation_engine is not None:
            _rt.federation_engine.open()
    # REQ-074: the audit writer lives as long as the application — started here, before anything
    # serves a request, and stopped in the shutdown below. A request only enqueues to it.
    from provisa.audit.writer import start_audit_writer

    start_audit_writer()
    try:
        # REQ-1900: the once-per-launch work and the per-worker half (_boot).
        from provisa.core.boot_lock import expected_workers, launch_id
        from provisa.core.config_loader import load_control_plane

        _cp = load_control_plane(config_path_str())
        _scope = _cp.resolved_org_id()
        # REQ-1266: the boot builds and serves the deployment's own org, so it runs bound to it,
        # and so does the background work it starts (spawned work copies the binding). Nothing
        # reads an org's runtime unbound.
        state.org_id = _scope
        _boot_org_token = set_current_org(_scope)
        _launch = launch_id()
        # A launcher that names a launch names its worker count with it; one without the other
        # fails here, at boot, rather than in the first /health request.
        expected_workers()
        _outcome = await _boot(_log, _launch, _cp.resolved_platform_url())
        _applied_elsewhere = _outcome != BOOT_APPLIED
        _log.warning("startup phase %-20s %s pid=%d", "once-per-launch", _outcome, os.getpid())
    except Exception:
        _log.exception("Startup failed during _load_and_build")
        raise

    # Maintainer 2026-11-28: the engine wake the boot started and did not wait for is finished in
    # the background -- its converge, then the shared terminal restored on the shard. Before any
    # server below starts, so a query that needs the engine finds the wake under way and waits on
    # it rather than starting a second. A no-op where engines are not provisioned.
    from provisa.federation.engine_wake import finish_boot_wake

    finish_boot_wake(state, record_endpoint=not _applied_elsewhere)

    # REQ-1574: teach the encryption accessor how to find the bound org, and record which orgs hold
    # a key ring of their own. The roster is what makes selection fail closed -- an org named here
    # is served its own key or refused, never quietly written under the deployment's.
    # The boot org's ring is resolved here, once its build has configured the deployment's service
    # that unwraps it: ensure_serving_runtime does not resolve it, and resolving it later, at the
    # first reload of the model, ended every read kept until then (REQ-2404).
    if state.admin_db is not None:
        from provisa.core.org_encryption import ring_owner_org_ids
        from provisa.encryption.runtime import bind_org_selector, note_org_rings

        await ensure_org_encryption(_scope)
        bind_org_selector(current_org.get)
        note_org_rings(await ring_owner_org_ids(state.admin_db))

    # REQ-1913: the live operator settings this worker holds as state (its request-thread bounds)
    # are applied now, from the stored values. REQ-1914: this worker's config watcher applies
    # them again when the stored settings change, and reloads each org's model and settings when
    # theirs do — one mechanism, on the operator's reload interval.
    from provisa.api import model_reload
    from provisa.core import config_watch, settings_registry

    settings_registry.apply_changes()
    config_watch.start(model_reload.targets)

    # REQ-2404: this worker reads the access stamps every second, whatever the reload interval is,
    # for what it keeps of its callers.
    if state.admin_db is not None:
        from provisa.auth import access_watch

        access_watch.start(state)

    # REQ-862: a native engine reads the trace records this process lands itself.
    from provisa.api.otel_setup import land_traces_natively

    land_traces_natively(
        bool(state.federation_engine.landed_signals)
        and not state.federation_engine.has_otel_catalog
    )

    await _start_background_tasks(_log)

    await _start_servers(_log)
    _log_http_surfaces(_app, _log)
    from provisa.api.admin.system_health import serving_http_surfaces

    state.http_surfaces = serving_http_surfaces(_app)

    # Prime the lazy per-request paths in the background and flip /ready when warm. Background (not
    # awaited) so /health and /live serve immediately; a readiness-gated launcher waits on /ready.
    # REQ-1882: the probe blocks on the engine and control plane, so it runs on its own thread,
    # never on the process loop that relays request I/O.
    from provisa.core.connection_loop import spawn_long_lived

    state._warmup_task = spawn_long_lived(_warmup_readiness(_log), name="readiness-warmup")

    _start_scheduler(_log)
    # REQ-1003: the deployment org's scheduled triggers, from the model the boot just loaded (the
    # config file's among them, origin config). The boot runs bound to this org.
    # Not in a sandbox child (REQ-2006), which holds none of that org's model: its own org's are
    # wired when its runtime is built.
    from provisa.api.sandbox_tier import own_org

    if state._scheduler is not None and own_org() is None:
        from provisa.scheduler.jobs import register_org_triggers

        await register_org_triggers(state._scheduler, state.org_id, None)
        # REQ-2158 (amended 2026-11-27): the boot build's after-answer pass ran before this
        # scheduler started, so its members with no positive cache_ttl are scheduled for their
        # one type check after that build here.
        from provisa.dq.scan import schedule_build_type_checks

        await schedule_build_type_checks(state._scheduler, state.org_id)
        # REQ-286/REQ-1266: the deployment org's live-query engine, on the process's scheduler.
        from provisa.api.app_rebuild import start_org_live_engine

        try:
            await start_org_live_engine(state._scheduler)
        except Exception:
            _log.exception("Live Query Engine startup failed")

    # Snapshot the config AFTER all boot-time auto-derivation, so the admin config-diff baseline
    # excludes runtime-derived entities (REQ-164). Opt-in; best-effort (the helper degrades and the
    # diff falls back to the on-disk file).
    if own_org() is None:  # REQ-2006: a sandbox child holds no model of the deployment's org
        await _capture_config_boot_snapshot(_log)

    # REQ-1900: when the launcher names the public HTTP address, this worker listens on it with a
    # socket of its own (SO_REUSEPORT) and serves this same app there, so the kernel spreads
    # connections over the workers instead of a few of them taking most (see http_listener.py).
    from provisa.api.http_listener import WorkerHttpListener, configured_address

    _http_address = configured_address()
    if _http_address is not None:
        state._http_listener = WorkerHttpListener(_app, *_http_address)
        state._http_listener.start()

    # One line per worker process when it starts serving (REQ-1900): `--workers N` boots N of
    # these, and the launch is ready when all N have logged it.
    _log.warning("startup phase %-20s ready pid=%d", "worker", os.getpid())

    # REQ-1900: /health reports how many of the launch's workers are serving, so it is counted in
    # the control plane, where every worker can read it.
    if _launch is not None and state.admin_db is not None:
        from provisa.core.boot_lock import register_ready_worker

        await register_ready_worker(state.admin_db, _launch)

    # REQ-1916: this node is in the cluster's node list (the platform state store) while it serves,
    # with its mode and region, beating so a node that dies without stopping drops off.
    assert state.platform_state_db is not None  # brought up with the control planes at boot
    from provisa.core.platform_state import nodes as _cluster_nodes

    # REQ-2008: the control plane's id, created at its first start; the UI scopes browser state by it.
    from provisa.core import control_plane_id as _control_plane_id

    assert state.admin_db is not None  # the platform control plane holds the settings
    _control_plane_id.ensure(state.admin_db)

    await _cluster_nodes.register(state.platform_state_db)
    _node_heartbeat = spawn_long_lived(
        _cluster_nodes.heartbeat_loop(state.platform_state_db), name="node-heartbeat"
    )

    # REQ-1882/REQ-1905: while serving, a stop signal ends in-flight requests (their statements
    # are cancelled through the driver) before the server's own shutdown waits for them.
    from provisa.core.request_deadline import expire_on_stop_signals

    # REQ-2404: reads may be kept for the compiled HTTP GraphQL adapter once the model is served.
    from provisa.api import http_graphql

    await http_graphql.start(state)
    # REQ-2410: what the audit log lacks is kept from the signal on. The steps after the yield are
    # reached only once every connection is done.
    with expire_on_stop_signals(keep_audit_records):
        yield

    # REQ-1900: stop accepting on this worker's own HTTP socket and let its in-flight requests
    # finish, before anything they use below is closed.
    if state._http_listener is not None:
        await state._http_listener.stop()
        state._http_listener = None
    await http_graphql.stop()  # REQ-2404: before the pools its reads use are closed

    if _launch is not None and state.admin_db is not None:
        from provisa.core.boot_lock import unregister_worker

        await unregister_worker(state.admin_db, _launch)

    # REQ-1914, REQ-2006: no refresh starts from here on, and those under way end, while this worker
    # still knows its sources: one started later is refused what it reads and recorded as failed.
    from provisa.core import refresh_gate, source_watch

    await asyncio.to_thread(refresh_gate.close)
    await asyncio.to_thread(source_watch.stop)  # REQ-1914: no worker waits for this one

    _node_heartbeat.cancel()
    await _cluster_nodes.unregister(state.platform_state_db)  # REQ-1916: this node leaves the list

    # REQ-1629: the engine idle reaper lives in this process, so a shard still up when the control
    # plane goes away has nothing left that can scale it down and bills until somebody notices.
    # Taking them down here is what makes the coordinator's own stop the shard's stop too.
    from provisa.federation.engine_wake import stop_provisioned_shards

    await stop_provisioned_shards(state)

    # The protocol listeners this app started stop accepting here, after the HTTP listener and
    # before anything a request uses is closed below. Stopping one ends its accept thread and
    # closes its listening socket; a connection it already accepted is not cut by this -- its
    # request runs to its own deadline (provisa/core/request_deadline.py). Left running, each
    # stayed bound to the shared port and kept accepting for an app that had shut down (four
    # leftover Bolt accept threads in the e2e lane's process).
    from provisa.pgwire.server import stop_pgwire_server

    if state._bolt_listener is not None:
        await asyncio.to_thread(state._bolt_listener.close)
        state._bolt_listener = None
    if state._pgwire_server is not None:
        await asyncio.to_thread(stop_pgwire_server, state._pgwire_server)
        state._pgwire_server = None
    if state._minted_pgwire_server is not None:
        await asyncio.to_thread(stop_pgwire_server, state._minted_pgwire_server)
        state._minted_pgwire_server = None

    # Stop the Arrow Flight servers: each relay (the advertised port) before the server behind it.
    if state._flight_relay:
        state._flight_relay.close()
    if state._flight_server:
        state._flight_server.shutdown()
    if state._airport_relay is not None:
        await asyncio.to_thread(state._airport_relay.close)
        state._airport_relay = None
    if state._airport_server is not None:
        await asyncio.to_thread(state._airport_server.shutdown)
        state._airport_server = None

    # Stop gRPC server
    if state._grpc_server:
        # grpc.Server.stop returns a threading.Event set once in-flight RPCs finish (or the grace
        # expires); waited off the loop so shutdown's other awaits are not blocked meanwhile.
        _grpc_stopped = state._grpc_server.stop(grace=5)
        await asyncio.to_thread(_grpc_stopped.wait)

    # Cancel the readiness warmup probe (it may still be priming if shutdown raced boot)
    if state._warmup_task:
        await _stop_long_lived(state._warmup_task)

    # Cancel hot-table refresh task (Phase AD6)
    if state._hot_refresh_task:
        await _stop_long_lived(state._hot_refresh_task)

    # Stop the Hot promotion evaluation (REQ-826)
    if state._replica_hot_task:
        await _stop_long_lived(state._replica_hot_task)
    if state._graph_session_task:
        await _stop_long_lived(state._graph_session_task)
    if state._resume_watch_task:
        await _stop_long_lived(state._resume_watch_task)
    if state._term_scan_task:
        await _stop_long_lived(state._term_scan_task)
    if state._temp_keeper_task:
        await _stop_long_lived(state._temp_keeper_task)
    if state._replica_facts_task:
        await _stop_long_lived(state._replica_facts_task)
    if state._request_rates_task:
        await _stop_long_lived(state._request_rates_task)
    if state.hot_manager is not None:
        from provisa.cache.hot_tables import HotTableManager

        assert isinstance(state.hot_manager, HotTableManager)
        await state.hot_manager.close()

    # Cancel MV refresh task
    if state._mv_refresh_task:
        await _stop_long_lived(state._mv_refresh_task)
    from provisa.api.startup_resilience import tolerate_shutdown_failure

    # REQ-1690: the Calcite pgwire servers a native engine attached live. FIRST, before the long
    # tail of database and engine closes below: each is a JVM in its own session (it has to be, so
    # that stopping it signals its own process group and not ours), so it does not die with this
    # process. A supervisor that SIGKILLs us partway through shutdown -- Playwright's webServer
    # teardown does exactly that -- would strand one holding its port and our stdout. Stopping
    # them here costs the rest of the shutdown nothing: what closes below are this process's own
    # handles, and a DETACH of an endpoint that has already gone is local to DuckDB.
    with tolerate_shutdown_failure("pgwire connector servers stop"):
        from provisa.federation.pgwire_replica import stop_all_servers

        stop_all_servers()

    # REQ-2267: every dev-mode code source's pgwire sidecar, before the workers its calls run on.
    with tolerate_shutdown_failure("code source pgwire sidecars stop"):
        from provisa.codesource.pgwire_sidecar import stop_all_sidecars

        stop_all_sidecars()

    # REQ-1984, REQ-1993: every code source's worker process (each its own child, not ended by
    # ours unless it is told its socket closed).
    with tolerate_shutdown_failure("code source workers stop"):
        from provisa.codesource.worker import pool as _code_workers

        _code_workers.stop_all()

    # REQ-2225: the demo's local test cluster, a JVM in its own session, stops with the demo.
    with tolerate_shutdown_failure("local test cluster stop"):
        from provisa.core import demo_spark

        await asyncio.to_thread(demo_spark.stop)

    # Stop every org's Live Query Engine (Phase AM, REQ-1266)
    for _live in state.org_registry.live_engines():
        with tolerate_shutdown_failure("live query engine stop"):
            await _live.stop()

    # Close APQ cache (Phase AN)
    with tolerate_shutdown_failure("APQ cache close"):
        await state.apq_cache.close()

    # Stop push-source (kafka/websocket) CDC landing listeners (REQ-1733)
    with tolerate_shutdown_failure("push listener shutdown"):
        from provisa.events.push_wiring import shutdown_push_listeners

        await shutdown_push_listeners(state)

    # Stop scheduler (Phase AX)
    # The build runners start nothing from here on: a pass still in flight, or one a finishing
    # build chains into, would otherwise start a build after the engine below has closed and
    # open a new runtime -- with its attached sources' connections -- that nothing closes.
    from provisa.federation.replica_builds import stop_replica_runners

    stop_replica_runners()
    if state._scheduler is not None:
        with tolerate_shutdown_failure("scheduler shutdown"):
            state._scheduler.shutdown(wait=False)
    # REQ-1900: end the holder's control-plane session, so a worker that held the scheduler lock
    # hands it on at shutdown rather than when its process is finally reaped.
    if state._region_holder is not None and state._region_holder is not state._scheduler_holder:
        state._region_holder.close()
    state._region_holder = None
    if state._scheduler_holder is not None:
        state._scheduler_holder.close()
        state._scheduler_holder = None

    # REQ-172, REQ-176: the change events and sink rows already handed over are sent, and the
    # process's Kafka producers stopped, while each thread is still its own to end -- before the long-lived threads are stopped below, and
    # after everything that writes (the listeners, the scheduler) has stopped.
    with tolerate_shutdown_failure("kafka producer stop"):
        from provisa.kafka import change_events
        from provisa.kafka import producer as kafka_producer

        change_events.stop()
        await kafka_producer.stop_all()

    # REQ-1882: stop the background worker pool, its timer and long-lived threads before the
    # databases and engines they use close below. Blocking (bounded) — run off the process loop.
    from provisa.audit.writer import shutdown_audit_writer
    from provisa.core.connection_loop import shutdown_background

    # REQ-074: the audit records still queued are written before their databases close.
    await asyncio.to_thread(shutdown_audit_writer)
    # REQ-1316: background work stays refused until every database and engine below has closed
    # (reopen_background, at the end): work started meanwhile would open a connection after them.
    await asyncio.to_thread(functools.partial(shutdown_background, reopen=False))

    _shutdown_otel()

    await state.response_cache_store.close()
    for _region_store, _ in _region_caches.values():  # REQ-1922: the regions' cache stores
        await _region_store.close()
    _region_caches.clear()
    await state.source_pools.close_all()
    # The view builds this process claimed and did not finish -- a scheduler job's or background
    # build's the stops above abandoned -- are released, each as a failed build is: the next
    # process builds them at once, not when the lease runs out (REQ-879).
    from provisa.mv.coordination import release_held

    _stopped = "its process stopped before the build ended"
    if state.tenant_db:
        with tolerate_shutdown_failure("view build claims release"):
            await release_held(state.tenant_db, _stopped)
        await state.tenant_db.close()
    # REQ-1244: every org with a dedicated federation engine owns a live terminal — close each,
    # then the shared engine (the deployment org's, reached through the boot's binding below).
    # Each non-default org runtime also owns its own tenant_db pool (the default's is state.tenant_db,
    # already closed above) — leaving it open leaks a pool's worth of connections per org built
    # during this process's life.
    for _oid in state.org_registry.all_org_ids():
        _rt = state.org_registry.get(_oid)
        if _rt is not None and _oid != state.org_id:
            if _rt.tenant_db is not None:
                with tolerate_shutdown_failure(f"org {_oid} view build claims release"):
                    await release_held(_rt.tenant_db, _stopped)
                with tolerate_shutdown_failure(f"org {_oid} tenant_db close"):
                    await _rt.tenant_db.close()
            if _rt.federation_engine is not None:
                with tolerate_shutdown_failure(f"org {_oid} federation engine close"):
                    # close() reaches its terminal through the routed state shims, so the org must
                    # be bound or the shims would resolve the SHARED engine's connection.
                    _tok = set_current_org(_oid)
                    try:
                        _rt.federation_engine.close()
                    finally:
                        reset_current_org(_tok)
    # The engines of the runtimes retired while it ran: the background work that was to close them
    # was cancelled above, or refused (REQ-1316).
    for _retired in state.org_registry.retired_engines():
        with tolerate_shutdown_failure(f"retired org {_retired.runtime.org_id} engine close"):
            _retired.close()
    state.federation_engine.close()
    # The Arrow Flight connections, the process's own: one proxy's, or one per shard (REQ-1518).
    if state.flight_client is not None:
        state.flight_client.close()
        state.flight_client = None
    for _generation, _client in state.flight_clients.values():
        _client.close()
    state.flight_clients.clear()
    # REQ-1316: the row cache's pooled store handles, one per store DSN, shared by every org.
    from provisa.federation.store_writer import dispose_shared_stores

    dispose_shared_stores()
    # The tenant engine is the process's, built once by _init_control_planes and shared by every
    # org runtime's handles (REQ-1316); closing a handle above disposes it only when that handle is
    # over it. Disposed here, so no pooled connection to the control plane outlives the process's
    # use of it.
    if state.tenant_engine is not None:
        state.tenant_engine.dispose()
        state.tenant_engine = None
    if state.admin_db is not None:
        model_change.detach()
        with tolerate_shutdown_failure("admin_db close"):
            await state.admin_db.close()
    # REQ-1992: last, once every server, engine and store of this process has closed its files:
    # the encrypted org folders this process mounted are released, and the node's last process
    # unmounts, removing its record of the mount -- so only a node that died leaves one.
    with tolerate_shutdown_failure("org folders release"):
        from provisa.core import org_files

        await org_files.release_all()
    from provisa.core.connection_loop import reopen_background

    reopen_background()
    refresh_gate.reopen()
    source_watch.reopen()  # REQ-1914: a build after the stop above started no watch
    reset_current_org(_boot_org_token)


async def _stop_long_lived(handle: Any, timeout: float = 10.0) -> None:
    """Cancel a long-lived background thread and wait (bounded, off the loop) for it to end."""
    handle.cancel()
    if not await handle.wait(timeout):
        logging.getLogger(__name__).warning(
            "shutdown: long-lived task %s did not stop within %.0fs", handle.name, timeout
        )


def create_app() -> FastAPI:
    """Create the FastAPI application."""
    from provisa.api.middleware.cors import POLICY, CORSMiddleware
    from provisa.api.json_response import AppJSONResponse
    from provisa.api.admin.graphql_router import AdminGraphQLRouter

    from provisa.api.admin.schema import admin_schema

    # Swagger/OpenAPI live under /data/openapi/ (not the default /docs) so the UI can
    # own /docs for its in-app documentation reader.
    # REQ-1867: AppJSONResponse (exact values, provisa/api/json_response.py) instead of FastAPI's
    # default for every route that doesn't explicitly return its own Response. A route building its
    # own JSONResponse/Response explicitly keeps doing so unaffected — this only changes the class
    # FastAPI reaches for on its own.
    from fastapi import Depends as _Depends

    from provisa.api.admin.env_reference_check import entered_body as _entered_body

    app = FastAPI(
        title="Provisa",
        lifespan=lifespan,
        docs_url="/data/openapi/docs",
        redoc_url="/data/openapi/redoc",
        openapi_url="/data/openapi/openapi.json",
        default_response_class=AppJSONResponse,
        # REQ-1557: what a held organization's member enters names no variable of the server's
        # environment, checked before any admin route runs.
        dependencies=[_Depends(_entered_body)],
    )
    state.shared_federation_engine.write_config(config_path_str())
    _setup_otel(app)

    from fastapi import Request as _Request
    from fastapi.responses import JSONResponse as _JSONResponse

    from provisa.api.errors import ApiError as _ApiError

    @app.exception_handler(_ApiError)
    async def _api_error_handler(_req: _Request, exc: _ApiError):  # noqa: F841  # pyright: ignore[reportUnusedFunction, reportUnusedVariable]
        # Hybrid server i18n (REQ-1350): English detail + stable code/params
        # so the UI can render a localized message from its own catalog.
        return _JSONResponse(
            status_code=exc.status_code,
            content={"detail": exc.detail, "code": exc.code, "params": exc.params},
            headers=exc.headers,
        )

    from provisa.api.acting_role import RoleProbeRefused as _RoleProbeRefused

    @app.exception_handler(_RoleProbeRefused)
    async def _role_probe_handler(_req: _Request, exc: _RoleProbeRefused):  # noqa: F841  # pyright: ignore[reportUnusedFunction, reportUnusedVariable]
        """REQ-2076: a role named that the caller does not hold -- recorded, then refused."""
        import dataclasses

        from provisa.security import role_probe

        host = _req.client.host if _req.client is not None else None
        agent = _req.headers.get("user-agent")
        await role_probe.record(
            dataclasses.replace(
                exc.probe,
                endpoint=f"{_req.method} {_req.url.path}",
                client=" ".join(p for p in (host, agent) if p) or None,
            )
        )
        return _JSONResponse(
            status_code=exc.status_code,
            content={"detail": exc.detail, "code": exc.code, "params": exc.params},
        )

    from provisa.core.json_refusal import JsonRefused as _JsonRefused
    from provisa.core.read_refusal import ReadRefused as _ReadRefused

    @app.exception_handler(_JsonRefused)
    async def _json_refused_handler(_req: _Request, exc: _JsonRefused):  # noqa: F841  # pyright: ignore[reportUnusedFunction, reportUnusedVariable]
        """REQ-1965: a statement on a JSON column that cannot be answered correctly -- an
        operation its backend lacks, a float element with no JSON form. The statement is
        refused, by name; nothing has failed."""
        return _JSONResponse(
            status_code=422,
            content={"detail": str(exc), "code": exc.code, "params": exc.params},
        )

    from provisa.transpiler.native_subtype import (
        SubtypeOperationRefused as _SubtypeOperationRefused,
    )

    @app.exception_handler(_SubtypeOperationRefused)
    async def _subtype_refused_handler(_req: _Request, exc: _SubtypeOperationRefused):  # noqa: F841  # pyright: ignore[reportUnusedFunction, reportUnusedVariable]
        """REQ-2171: an operation on a subtyped column the routed dialect can neither run with the
        subtype's own semantics nor emulate. Refused by name, never answered over its text form."""
        return _JSONResponse(
            status_code=422,
            content={"detail": str(exc), "code": exc.code, "params": exc.params},
        )

    from provisa.transpiler.function_macros import FunctionRefused as _FunctionRefused

    @app.exception_handler(_FunctionRefused)
    async def _function_refused_handler(_req: _Request, exc: _FunctionRefused):  # noqa: F841  # pyright: ignore[reportUnusedFunction, reportUnusedVariable]
        """REQ-2167: a function the routed dialect neither has nor has a form of: refused by name,
        never an engine's error."""
        return _JSONResponse(
            status_code=422,
            content={"detail": str(exc), "code": exc.code, "params": exc.params},
        )

    from provisa.vector.providers import EmbeddingLibraryMissing as _EmbeddingLibraryMissing

    @app.exception_handler(_EmbeddingLibraryMissing)
    async def _embedding_library_missing_handler(_req: _Request, exc: _EmbeddingLibraryMissing):  # noqa: F841  # pyright: ignore[reportUnusedFunction, reportUnusedVariable]
        """REQ-2443: a use of an embedding model whose provider library is not installed (a bare
        pip install has no vector extra): refused by name, naming the extra that installs it."""
        return _JSONResponse(
            status_code=422,
            content={"detail": str(exc), "code": exc.code, "params": exc.params},
        )

    from provisa.transpiler.metadata_functions import (
        MetadataFunctionRefused as _MetadataFunctionRefused,
    )
    from provisa.transpiler.metadata_settings import CatalogViewRefused as _CatalogViewRefused

    @app.exception_handler(_CatalogViewRefused)
    @app.exception_handler(_MetadataFunctionRefused)
    async def _catalog_read_refused_handler(  # noqa: F841  # pyright: ignore[reportUnusedFunction, reportUnusedVariable]
        _req: _Request, exc: _CatalogViewRefused | _MetadataFunctionRefused
    ):
        """REQ-2190: a catalog view off the admin terminal, or a function that would read the
        control plane itself: refused by name, on HTTP as on pgwire."""
        return _JSONResponse(
            status_code=422,
            content={"detail": str(exc), "code": exc.code, "params": exc.params},
        )

    from provisa.core.sandbox_limits import SandboxDiskFull as _SandboxDiskFull
    from provisa.federation.duckdb_runtime import WriteConflict as _WriteConflict

    from provisa.security.sandbox_egress import (
        PrivateDestinationRefused as _PrivateDestinationRefused,
    )

    from provisa.core.engine_shard import EngineShardRefused as _EngineShardRefused

    @app.exception_handler(_EngineShardRefused)
    async def _engine_shard_refused_handler(_req: _Request, exc: _EngineShardRefused):  # noqa: F841  # pyright: ignore[reportUnusedFunction, reportUnusedVariable]
        # REQ-2073: a saved or applied source the org's engine shard cannot read; not saved.
        return _JSONResponse(
            status_code=422,
            content={"detail": str(exc), "code": exc.code, "params": exc.params},
        )

    from provisa.core.host_code import HostCodeRefused as _HostCodeRefused

    @app.exception_handler(_HostCodeRefused)
    async def _host_code_refused_handler(_req: _Request, exc: _HostCodeRefused):  # noqa: F841  # pyright: ignore[reportUnusedFunction, reportUnusedVariable]
        # REQ-2134: a python or script command while the deployment allows no host code.
        return _JSONResponse(
            status_code=403,
            content={"detail": str(exc), "code": exc.code, "params": exc.params},
        )

    @app.exception_handler(_PrivateDestinationRefused)
    async def _private_destination_handler(_req: _Request, exc: _PrivateDestinationRefused):  # noqa: F841  # pyright: ignore[reportUnusedFunction, reportUnusedVariable]
        # REQ-2006: a sandbox org's source names a destination that is not public; not reached.
        return _JSONResponse(
            status_code=403,
            content={"detail": str(exc), "code": exc.code, "params": exc.params},
        )

    from provisa.core.source_uploads import LocalPathRefused as _LocalPathRefused

    @app.exception_handler(_LocalPathRefused)
    async def _local_path_refused_handler(_req: _Request, exc: _LocalPathRefused):  # noqa: F841  # pyright: ignore[reportUnusedFunction, reportUnusedVariable]
        # REQ-1997: a held org's source names a place on the server's own disk; not read.
        return _JSONResponse(
            status_code=403,
            content={"detail": str(exc), "code": exc.code, "params": exc.params},
        )

    @app.exception_handler(_SandboxDiskFull)
    async def _sandbox_disk_full_handler(_req: _Request, exc: _SandboxDiskFull):  # noqa: F841  # pyright: ignore[reportUnusedFunction, reportUnusedVariable]
        # REQ-2006: a demo sandbox's folder is at its disk cap; the write was not made.
        return _JSONResponse(
            status_code=507,
            content={"detail": str(exc), "code": exc.code, "params": exc.params},
        )

    @app.exception_handler(_WriteConflict)
    async def _write_conflict_handler(_req: _Request, exc: _WriteConflict):  # noqa: F841  # pyright: ignore[reportUnusedFunction, reportUnusedVariable]
        # REQ-2006: another write to the same rows was made at the same time; nothing retried it.
        return _JSONResponse(
            status_code=409,
            content={"detail": str(exc), "code": exc.code, "params": exc.params},
        )

    @app.exception_handler(_ReadRefused)
    async def _read_refused_handler(_req: _Request, exc: _ReadRefused):  # noqa: F841  # pyright: ignore[reportUnusedFunction, reportUnusedVariable]
        # A read the deployment cannot answer now (core/read_refusal.py): a table kept in a
        # region that cannot be reached or whose replica there is not built (REQ-1922), a
        # replica the read needs that could not be built (REQ-1661). 503: the statement is good
        # and the answer exists but cannot be given now; the body names the table and the reason.
        # 400 where the refusal says the statement is what has to change.
        return _JSONResponse(
            status_code=exc.status,
            content={"detail": str(exc), "code": exc.code, "params": exc.params},
        )

    from provisa.core.parameter_binding import (
        ParameterBindingRefused as _ParameterBindingRefused,
    )

    @app.exception_handler(_ParameterBindingRefused)
    async def _parameter_binding_handler(_req: _Request, exc: _ParameterBindingRefused):  # noqa: F841  # pyright: ignore[reportUnusedFunction, reportUnusedVariable]
        # REQ-1986: a condition on a table's parameter that binds it no value, two values at
        # once, or more calls than the operator's cap: the statement is refused, naming it.
        return _JSONResponse(
            status_code=400,
            content={"detail": str(exc), "code": exc.code, "params": exc.params},
        )

    from provisa.federation.replica_state import ReplicaBuilding as _ReplicaBuilding

    @app.exception_handler(_ReplicaBuilding)
    async def _replica_building_handler(_req: _Request, exc: _ReplicaBuilding):  # noqa: F841  # pyright: ignore[reportUnusedFunction]
        # A read's time ran out while the replica it needs was still being built (REQ-1661):
        # not a slow statement and not a failure — the build goes on, and the body says which
        # table and for how long, by the code /data/sql answers with.
        return _JSONResponse(
            status_code=504,
            content={
                "detail": str(exc),
                "code": "data.replica_building",
                "params": {"replica": exc.replica, "seconds": round(exc.running_for)},
            },
        )

    from provisa.federation.pgwire_replica import SourceStillStartingError as _SourceStarting

    @app.exception_handler(_SourceStarting)
    async def _source_starting_handler(_req: _Request, exc: _SourceStarting):  # noqa: F841  # pyright: ignore[reportUnusedFunction]
        # A statement on a source whose own server is still starting (an adapter mounting its
        # schemas, a files server reading its folder): the answer exists once it serves, and the
        # body names the source -- never a bare 500 (REQ-1824).
        return _JSONResponse(
            status_code=503,
            headers={"Retry-After": "10"},
            content={
                "detail": str(exc),
                "code": "data.source_starting",
                "params": {"source": exc.source_id},
            },
        )

    from provisa.core.env_reference_guard import (
        EnvReferenceEditRefused as _EnvReferenceEditRefused,
        EnvReferenceRefused as _EnvReferenceRefused,
    )

    @app.exception_handler(_EnvReferenceRefused)
    @app.exception_handler(_EnvReferenceEditRefused)
    async def _env_reference_refused_handler(  # noqa: F841  # pyright: ignore[reportUnusedFunction]
        _req: _Request,  # pyright: ignore[reportUnusedVariable]
        exc: _EnvReferenceRefused | _EnvReferenceEditRefused,
    ):
        # REQ-1557: a held organization's member wrote, entered or edited a reference to the
        # server's own environment; nothing was saved and the variable was not read.
        from provisa.api.admin.env_reference_check import refused_response

        return refused_response(exc)

    from provisa.core.parameters import RequiresParameters as _RequiresParameters

    @app.exception_handler(_RequiresParameters)
    async def _requires_parameters_handler(_req: _Request, exc: _RequiresParameters):  # noqa: F841  # pyright: ignore[reportUnusedFunction, reportUnusedVariable]
        # REQ-1986: a count, profile, sample or preview asked of one table whose metadata states
        # required parameters; refused from that metadata, nothing was read.
        return _JSONResponse(
            status_code=422,
            content={"detail": str(exc), "code": exc.code, "params": exc.params},
        )

    from provisa.core.secrets_providers import SecretNameRefused as _SecretNameRefused

    @app.exception_handler(_SecretNameRefused)
    async def _secret_name_refused_handler(_req: _Request, exc: _SecretNameRefused):  # noqa: F841  # pyright: ignore[reportUnusedFunction, reportUnusedVariable]
        from provisa.api.errors import secret_name_refused_response

        return secret_name_refused_response(exc)

    from provisa.core.org_secrets import AiKeyRequired as _AiKeyRequired

    @app.exception_handler(_AiKeyRequired)
    async def _ai_key_required_handler(_req: _Request, exc: _AiKeyRequired):  # noqa: F841  # pyright: ignore[reportUnusedFunction, reportUnusedVariable]
        # REQ-1395: an AI call with no key to make it with (on a server of many organizations,
        # none the organization stored). 409: nothing was sent; the answer says where to add one.
        return _JSONResponse(
            status_code=409,
            content={"detail": str(exc), "code": exc.code, "params": exc.params},
        )

    from provisa.core.operator_floor import OperatorFloorError as _OperatorFloorError

    from provisa.compiler.complexity import ComplexityLimitExceeded as _ComplexityLimitExceeded

    @app.exception_handler(_ComplexityLimitExceeded)
    async def _complexity_limit_handler(_req: _Request, exc: _ComplexityLimitExceeded):  # noqa: F841  # pyright: ignore[reportUnusedFunction, reportUnusedVariable]
        # REQ-1174: a statement over the role's complexity limit. A route that does not answer
        # the refusal itself answers it here: 413, the query asks for too much.
        return _JSONResponse(
            status_code=413,
            content={
                "detail": str(exc),
                "code": "data.query_too_complex",
                "params": {
                    "score": exc.complexity.score,
                    "limit": exc.limit,
                    "limit_of": exc.limit_of,
                },
            },
        )

    from provisa.compiler.write_admission import WriteNotSupported as _WriteNotSupported

    @app.exception_handler(_WriteNotSupported)
    async def _write_not_supported_handler(_req: _Request, exc: _WriteNotSupported):  # noqa: F841  # pyright: ignore[reportUnusedFunction, reportUnusedVariable]
        # A write the table's source cannot take, refused by name (executor/write_capability.py).
        return _JSONResponse(
            status_code=400,
            content={
                "detail": str(exc),
                "code": "data.write_not_supported",
                "params": {"table": exc.table, "operation": exc.operation.upper()},
            },
        )

    from provisa.compiler.write_admission import (
        ReturningNotSupported as _ReturningNotSupported,
        WriteFormNotSupported as _WriteFormNotSupported,
    )

    @app.exception_handler(_WriteFormNotSupported)
    async def _write_form_not_supported_handler(_req: _Request, exc: _WriteFormNotSupported):  # noqa: F841  # pyright: ignore[reportUnusedFunction, reportUnusedVariable]
        # REQ-1981: a statement form (MERGE, ON CONFLICT, UPDATE ... FROM ...) the table's write
        # route does not carry, refused by name like any write its source cannot take.
        return _JSONResponse(
            status_code=400,
            content={
                "detail": str(exc),
                "code": "data.write_form_not_supported",
                "params": {"table": exc.table, "form": exc.form},
            },
        )

    @app.exception_handler(_ReturningNotSupported)
    async def _returning_not_supported_handler(_req: _Request, exc: _ReturningNotSupported):  # noqa: F841  # pyright: ignore[reportUnusedFunction, reportUnusedVariable]
        # A RETURNING the table's write route cannot answer, refused by name.
        return _JSONResponse(
            status_code=400,
            content={
                "detail": str(exc),
                "code": "data.returning_not_supported",
                "params": {"table": exc.table},
            },
        )

    from provisa.executor.errors import SystemCatalogUnavailable as _SystemCatalogUnavailable

    @app.exception_handler(_SystemCatalogUnavailable)
    async def _system_catalog_handler(_req: _Request, exc: _SystemCatalogUnavailable):  # noqa: F841  # pyright: ignore[reportUnusedFunction, reportUnusedVariable]
        # The engine lacks one of Provisa's own catalogs at this moment (being re-created after
        # its spec changed) and still did when the statement's retries ran out: the deployment's
        # state, not the caller's error -- 503, to be tried again, never the engine's USER_ERROR.
        return _JSONResponse(
            status_code=503,
            content={
                "detail": (
                    f"the engine's {exc.catalog!r} catalog is being registered; try again shortly"
                ),
                "code": exc.code,
                "params": exc.params,
            },
            headers={"Retry-After": "1"},
        )

    from provisa.compiler.definitions import TableIsWithdrawn as _TableIsWithdrawn

    @app.exception_handler(_TableIsWithdrawn)
    async def _table_is_withdrawn_handler(_req: _Request, exc: _TableIsWithdrawn):  # noqa: F841  # pyright: ignore[reportUnusedFunction, reportUnusedVariable]
        # REQ-1921: a view over a withdrawn table is refused, naming it.
        return _JSONResponse(
            status_code=409,
            content={
                "detail": str(exc),
                "code": "data.table_is_withdrawn",
                "params": {"table": exc.table},
            },
        )

    from provisa.security.rights import MissingDomainCapability as _MissingDomainCapability

    from provisa.security.rights import ListedOnly as _ListedOnly

    @app.exception_handler(_ListedOnly)
    async def _listed_only_handler(_req: _Request, exc: _ListedOnly):  # noqa: F841  # pyright: ignore[reportUnusedFunction, reportUnusedVariable]
        # REQ-1132: list means metadata only, and the refusal says so.
        return _JSONResponse(
            status_code=403,
            content={
                "detail": str(exc),
                "code": "data.listed_only",
                "params": {"role": exc.role_id, "table": exc.table},
            },
        )

    @app.exception_handler(_MissingDomainCapability)
    async def _missing_domain_capability_handler(_req: _Request, exc: _MissingDomainCapability):  # noqa: F841  # pyright: ignore[reportUnusedFunction, reportUnusedVariable]
        # REQ-1132: a system domain is held as a capability, and the refusal names it.
        return _JSONResponse(
            status_code=403,
            content={
                "detail": str(exc),
                "code": "data.capability_required",
                "params": {"capability": exc.capability, "domain": exc.domain_id},
            },
        )

    from provisa.compiler.sql_gen import UnknownRootField as _UnknownRootField

    @app.exception_handler(_UnknownRootField)
    async def _unknown_root_field_handler(_req: _Request, exc: _UnknownRootField):  # noqa: F841  # pyright: ignore[reportUnusedFunction, reportUnusedVariable]
        # A query for a root field the role is not served (compiler/sql_gen.py). The statement
        # is at fault: a client error naming the field. It used to escape as an unhandled
        # exception -- a 500, and a closed connection (#213).
        return _JSONResponse(
            status_code=400,
            content={"detail": str(exc), "code": exc.code, "params": exc.params},
        )

    from provisa.compiler.definitions import DefinitionNotAvailable as _DefinitionNotAvailable

    @app.exception_handler(_DefinitionNotAvailable)
    async def _definition_not_available_handler(_req: _Request, exc: _DefinitionNotAvailable):  # noqa: F841  # pyright: ignore[reportUnusedFunction, reportUnusedVariable]
        # Nothing is defined through a query protocol (provisa/compiler/definitions.py). A route
        # that does not answer the refusal itself answers it here: a client error, in the one
        # message every surface gives.
        return _JSONResponse(
            status_code=400,
            content={
                "detail": str(exc),
                "code": "data.definition_not_available",
                "params": {"statement": exc.kind},
            },
        )

    from provisa.compiler.served_statements import StatementNotServed as _StatementNotServed

    @app.exception_handler(_StatementNotServed)
    async def _statement_not_served_handler(_req: _Request, exc: _StatementNotServed):  # noqa: F841  # pyright: ignore[reportUnusedFunction, reportUnusedVariable]
        # Neither a query nor a data write (provisa/compiler/served_statements.py): a client error,
        # in the one message every surface gives.
        return _JSONResponse(
            status_code=400,
            content={"detail": str(exc), "code": "data.statement_not_served", "params": {}},
        )

    from provisa.compiler.definitions import NotAvailableHere as _NotAvailableHere

    @app.exception_handler(_NotAvailableHere)
    async def _not_available_here_handler(_req: _Request, exc: _NotAvailableHere):  # noqa: F841  # pyright: ignore[reportUnusedFunction, reportUnusedVariable]
        # A statement this surface does not carry (one on a session's temporary table, say), told in
        # its own words: a client error. A refusal with its own handler above keeps its own answer.
        return _JSONResponse(status_code=400, content={"detail": str(exc)})

    from provisa.vector.registry import VectorModelError as _VectorModelError

    @app.exception_handler(_VectorModelError)
    async def _vector_model_handler(_req: _Request, exc: _VectorModelError):  # noqa: F841  # pyright: ignore[reportUnusedFunction, reportUnusedVariable]
        # A statement naming a vector model the org does not register, has disabled, or whose
        # vectors do not fit it: the caller's 400 naming the model, as /data/sql answers it --
        # never the catch-all's 500 (GraphQL lets it through to here).
        return _JSONResponse(status_code=400, content={"detail": str(exc)})

    @app.exception_handler(_OperatorFloorError)
    async def _operator_floor_handler(_req: _Request, exc: _OperatorFloorError):  # noqa: F841  # pyright: ignore[reportUnusedFunction, reportUnusedVariable]
        # REQ-030: a request below the operator's floor is refused, naming the setting.
        return _JSONResponse(
            status_code=403,
            content={"detail": str(exc), "code": "query.operator_floor", "params": {}},
        )

    @app.exception_handler(PermissionError)
    async def _refusal_handler(_req: _Request, exc: PermissionError):  # noqa: F841  # pyright: ignore[reportUnusedFunction, reportUnusedVariable]
        # A refusal raised to the app -- governance refusing a read (a column the role may not
        # see, a view reading one), an approval hook's denial -- is the caller's 403 naming it,
        # never the catch-all's 500. A refusal with its own handler above keeps its own answer.
        code = getattr(exc, "code", None)
        content: dict = {"detail": str(exc)}
        if isinstance(code, str):
            reason = getattr(exc, "reason", None)
            params = getattr(exc, "params", None)
            if params is None:
                params = {} if reason is None else {"reason": reason}
            content.update(code=code, params=params)
        return _JSONResponse(status_code=403, content=content)

    from provisa.api import graph_session
    from provisa.compiler.context import ModelNotServable as _ModelNotServable

    @app.exception_handler(Exception)
    async def _global_exception_handler(_req: _Request, exc: Exception):  # noqa: F841  # pyright: ignore[reportUnusedFunction, reportUnusedVariable]
        log.exception("Unhandled exception on %s %s", _req.method, _req.url.path)
        if isinstance(exc, _ModelNotServable):
            # The model the schema build refuses (raised from the authentication middleware,
            # outside the handlers above): every request answers why, and what to correct.
            return _JSONResponse(
                status_code=500,
                content={"detail": str(exc), "code": exc.code, "params": exc.params},
            )
        if graph_session.MODEL_PART_KEPT in str(exc):
            # REQ-2176: a graph statement that had written model data says that this is kept.
            return _JSONResponse(
                status_code=500,
                content={
                    "detail": graph_session.internal_failure("Internal server error", exc),
                    "type": type(exc).__name__,
                },
            )
        # The body a stream's last frame says for the same failure (stream_end.failure_body).
        return _JSONResponse(
            status_code=500,
            content={"detail": "Internal server error", "type": type(exc).__name__},
        )

    @app.exception_handler(asyncio.TimeoutError)
    async def _timeout_handler(_req: _Request, _exc: asyncio.TimeoutError):  # noqa: F841  # pyright: ignore[reportUnusedFunction, reportUnusedVariable]
        from provisa.core import request_deadline as _deadline_of

        deadline = _deadline_of.current()
        if deadline is not None and deadline.client_left:
            # The client disconnected and its statement was cancelled: nobody is waiting for
            # this answer, and nothing failed on the server.
            log.info("%s %s ended: the client disconnected", _req.method, _req.url.path)
        else:
            log.error("Request timeout on %s %s", _req.method, _req.url.path)
        return _JSONResponse(status_code=504, content={"detail": "Request timed out"})

    # Rate limiting (REQ-369-371): the per-role request middleware. Added BEFORE wire_auth so
    # the auth middleware (added later) runs first and populates request.state.role before the
    # rate-limit check sees it. The limiter itself is built when the config is applied
    # (app_loaders.apply_redis_settings) — here the Redis it counts in is not known yet.

    # REQ-1905: server-wide Flight stream limit, PER WORKER PROCESS, same env-var-over-server_cfg
    # pattern as GRPC_MAX_CONCURRENT_RPCS (provisa/grpc/server.py). The default is the host's
    # Flight budget (a third of min(32, cpu_count()+4)) divided among the launch's workers, floor
    # 2 — see provisa/api/flight/stream_slots.py. A stream over the limit waits for a slot.
    # REQ-1913: resolved by the settings registry and set on state when the server config is
    # applied (app_loaders._apply_server_and_engine_config) — here the config is not loaded yet.
    from provisa.api.middleware.rate_limit_middleware import RateLimitMiddleware

    app.add_middleware(RateLimitMiddleware)

    # REQ-693: high-security mode — refuse plaintext data requests lacking a client-side
    # decryption key. Reads state.security_high (set from config at load time).
    from provisa.security.high_security import HighSecurityMiddleware

    app.add_middleware(HighSecurityMiddleware, state=state)

    # REQ-1266: per-request org routing. Added BEFORE wire_auth so AuthMiddleware (added later →
    # outermost → runs first) has already resolved request.state.active_org_id when this runs. Binds
    # the current_org ContextVar for the selected org and lazily builds its data-plane runtime on a
    # miss (e.g. after a process restart — the registry is in-memory, no TTL).
    #
    # REQ-1355: registered UNCONDITIONALLY. This used to sit behind `if state.multitenancy:`, which
    # is always False here — the flag is assigned in _load_and_build, which lifespan runs AFTER
    # create_app returns — so the middleware never installed and no HTTP request ever bound its org.
    # _active_runtime() then resolved the DEFAULT org's data plane for every caller, i.e. a cross-org
    # read. The single-org case needs no guard: the dispatch below no-ops when the request carries no
    # org or carries the default one.
    # Plain ASGI middleware, not starlette.middleware.base.BaseHTTPMiddleware: that class relays
    # the inner app's response body through a background task + anyio memory stream, which fails
    # to signal completion to the client for unbounded StreamingResponse bodies (SSE subscriptions,
    # REQ-219) even after the inner generator has fully finished — the connection hangs open. A
    # pure ASGI middleware calls the inner app's `send` directly, so no such relay exists.
    from fastapi.responses import JSONResponse

    from provisa.api.env_routing import (
        EnvironmentRightError,
        EnvironmentSelectionError,
        env_header_value,
    )
    from provisa.api.http_trace_scope import http_trace_scope

    class _OrgRoutingMiddleware:
        def __init__(self, app):
            self.app = app

        async def __call__(self, scope, receive, send):
            if scope["type"] != "http":
                await self.app(scope, receive, send)
                return

            request_state = scope.setdefault("state", {})
            active_org = request_state.get("active_org_id")
            if active_org is None:
                # REQ-1266: no org -- an unauthenticated route, or a user not yet a member of any
                # org. Served bound to nothing: a per-org read on it is refused, never answered
                # from some org's runtime, and no org's environment or trace window applies.
                await self.app(scope, receive, send)
                return
            # REQ-1487: the environment the request names, checked against the org that owns it
            # BEFORE anything is bound to it — see provisa.api.env_routing for why an unknown name
            # is a refusal and not a quiet fall back to prod. Read for the default org too: a
            # single-org deployment branches its model exactly as a multitenant one does.
            requested_env = env_header_value(scope.get("headers") or [])
            env_org = active_org
            # REQ-1573: being served by anything but prod is a right, checked here because this is
            # where the environment is bound — one gate for every surface. ``None`` means dev/no-auth
            # (no identity resolved), the exemption every capability gate makes.
            identity = request_state.get("identity")
            # REQ-1266: judged by the named org's own PROD role definitions.
            from provisa.auth.middleware import org_env_capabilities

            env_caps = await org_env_capabilities(identity, env_org)
            # REQ-1596: the membership pin lives in
            # resolve_selected_env, shared with AuthMiddleware's role read (provisa.auth.middleware)
            # so the two always agree on which environment's schema a request is served from.
            from provisa.api.env_routing import resolve_selected_env

            try:
                selected_env = await resolve_selected_env(
                    state.admin_db,
                    env_org,
                    identity,
                    requested_env,
                    env_caps,
                )
            except EnvironmentSelectionError as exc:
                log.info(
                    "EnvironmentSelectionError: %s, env_org=%s, requested_env=%s",
                    exc,
                    env_org,
                    requested_env,
                )
                await JSONResponse(
                    {"error": {"code": "env.unknown", "message": client_text(str(exc))}},
                    status_code=404,
                )(scope, receive, send)
                return
            except EnvironmentRightError as exc:
                log.info(
                    "EnvironmentRightError: %s, env_org=%s, requested_env=%s",
                    exc,
                    env_org,
                    requested_env,
                )
                await JSONResponse(
                    {"error": {"code": "env.switch_forbidden", "message": client_text(str(exc))}},
                    status_code=403,
                )(scope, receive, send)
                return

            log.debug(
                "org routing: org=%s, requested_env=%s, env=%s",
                env_org,
                requested_env,
                selected_env,
            )

            # REQ-1528: the environment is settled, so what owning it confers is settled with it.
            from provisa.auth.models import AuthIdentity

            if isinstance(identity, AuthIdentity):
                from provisa.api.env_routing import bind_owner_capabilities

                await bind_owner_capabilities(state.admin_db, env_org, selected_env, identity)

            # Keep existing tenant cache-key call sites (which read request.state.tenant_id)
            # pointed at the same id space as the org router.
            request_state["tenant_id"] = active_org

            # REQ-1266: every org is bound to its own runtime, the deployment's own org included.
            await ensure_serving_runtime(env_org, selected_env)
            from provisa.api.sandbox_tier import is_sandbox_tier_org, is_template_org

            from provisa.core.request_thread import WARMING

            if is_sandbox_tier_org(env_org) and not is_template_org(env_org) and not WARMING.get():
                # REQ-2006, REQ-1600: a request to a demo sandbox restarts its idle expiry -- the
                # visitor's, not its tour warm-up's (REQ-2065: a closing sandbox stays closing).
                from provisa.api.demo_sandbox import touch

                await touch(env_org)
            token = set_current_org(env_org)
            env_token = set_current_env(selected_env)
            try:
                # REQ-1910: the org and role are bound and the body is unread — the request is
                # served under its debug-trace window from here, so its ASGI receive span follows it.
                async with http_trace_scope(state, scope):
                    await self.app(scope, receive, send)
            finally:
                reset_current_env(env_token)
                reset_current_org(token)
            # REQ-462: tag the trace with the org that served the request. Folded in from the
            # former _TenantSpanMiddleware, which was registered under the same dead guard.
            try:
                from opentelemetry import trace as _trace

                _span = _trace.get_current_span()
                if _span.is_recording():
                    _span.set_attribute("org_id", env_org)
                    if selected_env != PROD:
                        # REQ-1487: a trace from a branch must be readable as one; the org alone no
                        # longer says which copy of the model answered.
                        _span.set_attribute("env", selected_env)
            except (ImportError, AttributeError):
                # Best-effort span decoration: tolerate an absent OTel install or a no-op shim
                # span lacking is_recording/set_attribute. Never break a request for a tag.
                pass

    app.add_middleware(_OrgRoutingMiddleware)

    # REQ-1602: Public invite endpoint (before auth middleware) for sandbox onboarding.
    # Invites must be fetchable before login, so this route is NOT behind auth.
    @app.get("/public/invite-info/{token}")
    async def get_public_invite_info(token: str):
        from sqlalchemy import select

        from provisa.api.errors import ApiError
        from provisa.api.sandbox_org import demo_opened_by
        from provisa.core.schema_admin import org_invites, orgs
        import datetime
        from datetime import timezone

        admin_db = state.admin_db
        if admin_db is None:
            raise ApiError(503, "service_unavailable", "Admin database not available")

        async with admin_db.acquire() as conn:
            result = await conn.execute_core(
                select(
                    org_invites.c.token,
                    org_invites.c.org_id,
                    orgs.c.name.label("org_name"),
                    org_invites.c.role_id,
                    org_invites.c.expires_at,
                    org_invites.c.uses,
                    org_invites.c.max_uses,
                )
                .select_from(org_invites.join(orgs, orgs.c.id == org_invites.c.org_id))
                .where(org_invites.c.token == token)
            )
            fetched = result.fetchone()

        row = dict(fetched._mapping) if fetched is not None else None
        if row is None:
            raise ApiError(404, "auth.invite_not_found", "Invite not found")

        now = datetime.datetime.now(tz=timezone.utc)
        if (
            row["uses"] is not None
            and row["max_uses"] is not None
            and row["uses"] >= row["max_uses"]
        ):
            raise ApiError(410, "auth.invite_already_used", "Invite already used")
        if row["expires_at"] < now:
            raise ApiError(410, "auth.invite_expired", "Invite expired")

        return {
            "token": row["token"],
            "org_id": row["org_id"],
            "org_name": row["org_name"],
            "role_id": row["role_id"],
            "valid": True,
            # REQ-2006: the demo whose sandbox it opens with no account; null, an account redeems it.
            "demo": demo_opened_by(row["token"]),
        }

    # Conditionally add auth middleware and routes
    from provisa.auth.wiring import wire_auth

    # ActiveOrgPool, not state.tenant_db: the middleware outlives the request, and the tenant
    # control plane it must read is whichever org the request binds (REQ-1266).
    # Always None here, never state.auth_config: create_app() runs before the lifespan
    # (_load_and_build) resolves it, so state.auth_config at this point is either unset or —
    # when a prior create_app() call ran earlier in this same process (e2e tests share the
    # `state` singleton across apps) — a stale leftover from that EARLIER app. Passing it
    # would take AuthMiddleware's eager path and permanently latch onto that stale value,
    # never re-resolving. None always takes the lazy path, which reads state.auth_config
    # fresh on this app's own first request, after this app's own lifespan has run.
    wire_auth(app, None, db_pool=ActiveOrgPool(), admin_pool=state.admin_db)
    # REQ-124/REQ-1265: the password sign-in exchange. Mounted unconditionally; it answers for
    # whatever provider the lifespan binds (bind_auth_config), and 404s where there is none.
    from provisa.auth.login_router import router as login_router
    from provisa.auth.providers.saml import router as saml_router

    app.include_router(login_router)
    # REQ-1265: SAML sign-in; 404s unless the bound provider is saml.
    app.include_router(saml_router)

    # REQ-1452/REQ-1455: the egress byte meter. Registered LAST so it is the OUTERMOST middleware —
    # every response body, including the ones auth itself produces, passes through its `send`. It
    # reads the org out of scope state at flush time, so being outside auth costs it no attribution.
    from provisa.core.egress import EgressMeterMiddleware

    app.add_middleware(EgressMeterMiddleware)

    app.include_router(data_router)
    # REQ-2397: GraphQL over WebSocket (graphql-transport-ws) at /data/graphql, beside its POST.
    from provisa.api.data.subscription_ws import router as graphql_ws_router

    app.include_router(graphql_ws_router)
    app.include_router(redirect_unwrap_router)
    app.include_router(redirect_file_router)  # REQ-1191
    app.include_router(signal_router)  # REQ-1149: the signal change signal's webhook
    app.include_router(dev_router)
    app.include_router(text_search_stream_router)  # REQ-2282
    app.include_router(explain_router)  # REQ-2222
    app.include_router(canvas_router)  # REQ-2429
    app.include_router(convert_router)  # REQ-2377
    app.include_router(grpc_proxy_router)
    app.include_router(sdl_router)

    # Ingest push receiver (Phase AS)
    try:
        from provisa.ingest.router import router as ingest_router

        app.include_router(ingest_router)
    except ImportError:
        pass

    # SSE subscription endpoint (Phase AB2)
    try:
        from provisa.api.data.subscribe import router as subscribe_router

        app.include_router(subscribe_router)
    except ImportError:
        pass

    # REST auto-generated endpoints (Phase AB5)
    try:
        from provisa.api.rest.generator import create_rest_router

        app.include_router(create_rest_router(state))
    except ImportError:
        pass

    # JSON:API auto-generated endpoints (Phase AB6)
    try:
        from provisa.api.jsonapi.generator import create_jsonapi_router

        app.include_router(create_jsonapi_router(state))
    except ImportError:
        pass

    # REQ-2193: the OData service. Its headers wrap the auth middleware, whose 401 carries none.
    from provisa.api.odata.headers import ODataResponseHeaders
    from provisa.api.odata.router import create_odata_router

    app.include_router(create_odata_router(state))
    app.add_middleware(ODataResponseHeaders)

    # Admin GraphQL API (Strawberry) at /admin/graphql
    async def _admin_graphql_context(request: HTTPConnection):
        # HTTPConnection, not Request: FastAPI supplies it to a WebSocket too, which the router
        # below then closes as offering no protocol, before any resolver.
        return {"request": request}

    # HTTP only: the admin schema has no subscriptions, and the auth middleware resolves an identity
    # for HTTP requests alone, so a WebSocket must never reach a resolver.
    admin_router = AdminGraphQLRouter(
        admin_schema, context_getter=_admin_graphql_context, subscription_protocols=()
    )
    app.include_router(admin_router, prefix="/admin/graphql")

    # X-Schema-Version on /admin/graphql, the post-trial license notice header (REQ-1137) and the
    # 499 for a client gone before any response — plain ASGI, so the data path pays no
    # BaseHTTPMiddleware machinery (child task, anyio streams, its own receive()) per request.
    from provisa.api.middleware.response_headers import ResponseHeadersMiddleware

    app.add_middleware(ResponseHeadersMiddleware, state=state)

    from provisa.api.admin.discovery import router as discovery_router

    app.include_router(discovery_router)
    from provisa.api.admin.discovery_schema import router as schema_discovery_router

    app.include_router(schema_discovery_router)
    from provisa.api.admin.bi_discovery import router as bi_discovery_router  # REQ-2495

    app.include_router(bi_discovery_router)
    from provisa.api.admin.neo4j_router import router as neo4j_router

    app.include_router(neo4j_router)
    from provisa.api.admin.sparql_router import router as sparql_router

    app.include_router(sparql_router)
    from provisa.api.admin.wikidata_router import router as wikidata_router
    from provisa.api.admin.wikidata_router import sparql_router

    app.include_router(wikidata_router)  # REQ-1923
    app.include_router(sparql_router)  # REQ-1923: a SPARQL table's columns, from its query
    from provisa.api.admin.graphql_remote_router import router as graphql_remote_router

    app.include_router(graphql_remote_router)
    from provisa.api.admin.openapi_router import router as openapi_router

    app.include_router(openapi_router)
    from provisa.api.admin.dbt_router import router as dbt_router  # REQ-2228

    app.include_router(dbt_router)
    from provisa.api.admin.grpc_remote_router import router as grpc_remote_router

    app.include_router(grpc_remote_router)
    from provisa.api.admin.actions_router import router as actions_router

    app.include_router(actions_router)
    from provisa.api.admin.lineage_router import router as lineage_router  # REQ-1160

    app.include_router(lineage_router)
    from provisa.api.admin.openlineage_router import router as openlineage_router  # REQ-2229

    app.include_router(openlineage_router)
    from provisa.api.admin.crawl_router import router as crawl_router

    app.include_router(crawl_router)
    from provisa.api.admin.settings_router import router as settings_router

    app.include_router(settings_router)
    from provisa.api.admin.settings_catalog_router import (  # REQ-1913
        router as settings_catalog_router,
    )

    app.include_router(settings_catalog_router)
    from provisa.api.demo_sandbox_router import address_router as sandbox_address_router
    from provisa.api.demo_sandbox_router import named_router as named_sandbox_router
    from provisa.api.demo_sandbox_router import router as demo_sandbox_router  # REQ-2006

    app.include_router(demo_sandbox_router)
    app.include_router(sandbox_address_router)
    app.include_router(named_sandbox_router)
    # REQ-2006 (amended 2026-11-30): a sandbox's open finished in its own process.
    from provisa.api.sandbox_process import router as sandbox_process_router

    app.include_router(sandbox_process_router)
    from provisa.api.admin.org_storage_router import (  # REQ-1046, REQ-1048, REQ-1049
        router as org_storage_router,
    )

    app.include_router(org_storage_router)
    from provisa.api.admin.org_encryption_router import (  # REQ-1574
        router as org_encryption_router,
    )

    app.include_router(org_encryption_router)
    from provisa.api.admin.org_files_router import router as org_files_router  # REQ-1992

    app.include_router(org_files_router)
    from provisa.api.admin.import_router import router as hasura_import_router  # REQ-1483

    app.include_router(hasura_import_router)
    from provisa.api.admin.ossie_router import router as ossie_router  # REQ-1316, REQ-1321

    app.include_router(ossie_router)
    from provisa.api.admin.security_router import router as security_router

    app.include_router(security_router)
    from provisa.api.admin.approval_hook_router import (  # REQ-203
        router as approval_hook_router,
    )

    app.include_router(approval_hook_router)
    from provisa.api.admin.ai_models_router import router as ai_models_router

    app.include_router(ai_models_router)
    from provisa.api.admin.redaction_router import router as redaction_router  # REQ-2087

    app.include_router(redaction_router)
    from provisa.api.admin.judgments_router import router as judgments_router  # REQ-2094

    app.include_router(judgments_router)
    from provisa.api.admin.syncing_router import router as syncing_router  # REQ-2247

    app.include_router(syncing_router)
    from provisa.api.admin.request_delivery_router import (  # REQ-2216
        router as request_delivery_router,
    )

    app.include_router(request_delivery_router)
    from provisa.api.admin.data_product_documents_router import (  # REQ-2118
        router as data_product_documents_router,
    )

    app.include_router(data_product_documents_router)
    from provisa.api.admin.data_product_offers_router import (  # REQ-2180
        router as data_product_offers_router,
    )

    app.include_router(data_product_offers_router)
    from provisa.api.admin.product_suggestions_router import (  # REQ-2180
        router as product_suggestions_router,
    )

    app.include_router(product_suggestions_router)
    from provisa.api.admin.glossary_router import router as glossary_router  # REQ-1387

    app.include_router(glossary_router)
    from provisa.api.admin.term_edge_sets_router import (  # REQ-2281
        router as term_edge_sets_router,
    )

    app.include_router(term_edge_sets_router)
    from provisa.api.admin.entities_router import router as entities_router  # REQ-2281

    app.include_router(entities_router)
    from provisa.api.admin.entity_text_router import router as entity_text_router  # REQ-2282

    app.include_router(entity_text_router)
    from provisa.api.admin.entity_alias_review_router import (  # REQ-2281
        router as entity_alias_review_router,
    )

    app.include_router(entity_alias_review_router)
    from provisa.api.admin.entity_graph_router import router as entity_graph_router  # REQ-2281

    app.include_router(entity_graph_router)
    from provisa.api.admin.entity_golden_router import router as entity_golden_router  # REQ-2281

    app.include_router(entity_golden_router)
    from provisa.api.admin.entity_record_router import router as entity_record_router  # REQ-2450

    app.include_router(entity_record_router)
    from provisa.api.admin.reference_library_router import (  # REQ-2185
        router as reference_library_router,
    )

    app.include_router(reference_library_router)
    from provisa.api.admin.context_views_router import (  # REQ-2259
        router as context_views_router,
    )

    app.include_router(context_views_router)
    from provisa.api.admin.text_search_router import (  # REQ-2282
        router as text_search_router,
    )

    app.include_router(text_search_router)
    from provisa.api.admin.name_search_router import (  # REQ-2277
        router as name_search_router,
    )

    app.include_router(name_search_router)
    from provisa.api.admin.relationship_checks_router import (  # REQ-2371
        router as relationship_checks_router,
    )

    app.include_router(relationship_checks_router)
    from provisa.api.admin.term_finding_router import (  # REQ-2179
        router as term_finding_router,
    )

    app.include_router(term_finding_router)
    from provisa.api.admin.ontology_import_router import (  # REQ-2237
        router as ontology_import_router,
    )

    app.include_router(ontology_import_router)
    from provisa.api.admin.report_router import router as model_report_router  # REQ-1592

    app.include_router(model_report_router)
    from provisa.api.admin.source_meta_router import router as source_meta_router

    app.include_router(source_meta_router)
    from provisa.api.admin.table_profile_router import router as table_profile_router

    app.include_router(table_profile_router)
    from provisa.api.admin.profiler_router import router as profiler_router  # REQ-1934

    app.include_router(profiler_router)
    from provisa.api.admin.profiler_checks_router import (  # REQ-1934
        router as profiler_checks_router,
    )

    app.include_router(profiler_checks_router)
    from provisa.api.admin.regulation_checks_router import (  # REQ-2245
        router as regulation_checks_router,
    )

    app.include_router(regulation_checks_router)
    from provisa.api.admin.profiler_classifications_router import (  # REQ-2147
        router as profiler_classifications_router,
    )

    app.include_router(profiler_classifications_router)
    from provisa.api.admin.column_rules_router import (  # REQ-2278
        router as column_rules_router,
    )

    app.include_router(column_rules_router)
    from provisa.api.admin.erd_layouts_router import router as erd_layouts_router  # REQ-2189

    app.include_router(erd_layouts_router)
    from provisa.api.admin.agents_admin import router as agents_admin_router  # REQ-2465

    app.include_router(agents_admin_router)
    from provisa.api.admin.synthetic_router import router as synthetic_router  # REQ-1939

    app.include_router(synthetic_router)
    from provisa.api.admin.fakes_router import router as fakes_router  # REQ-1494

    app.include_router(fakes_router)
    from provisa.api.admin.lifecycle_router import router as lifecycle_router

    app.include_router(lifecycle_router)
    from provisa.api.admin.table_search_router import router as table_search_router

    app.include_router(table_search_router)
    from provisa.api.admin.local_users_router import router as local_users_router

    app.include_router(local_users_router)
    from provisa.api.admin.access_review_router import router as access_review_router

    app.include_router(access_review_router)  # REQ-2266
    from provisa.api.admin.orgs_router import router as orgs_router

    app.include_router(orgs_router)
    from provisa.api.admin.environments_router import router as environments_router  # REQ-1487

    app.include_router(environments_router)
    from provisa.api.admin.environment_data_router import router as environment_data_router

    app.include_router(environment_data_router)  # REQ-1942
    from provisa.api.admin.secrets_router import router as secrets_router  # REQ-1558

    app.include_router(secrets_router)
    from provisa.api.admin.source_sign_in_router import router as source_sign_in_router

    app.include_router(source_sign_in_router)  # REQ-1923
    from provisa.api.admin.mail_platforms_router import router as mail_platforms_router

    app.include_router(mail_platforms_router)  # REQ-1923
    from provisa.api.admin.package_registries_router import router as package_registries_router

    app.include_router(package_registries_router)  # REQ-1984
    from provisa.api.admin.container_registries_router import (
        router as container_registries_router,
    )

    app.include_router(container_registries_router)  # REQ-2098
    from provisa.api.admin.spark_cluster_router import router as spark_cluster_router

    app.include_router(spark_cluster_router)  # REQ-2225
    from provisa.api.admin.regions_router import router as regions_router

    app.include_router(regions_router)  # REQ-1922
    from provisa.api.admin.code_hosts_router import router as code_hosts_router

    app.include_router(code_hosts_router)  # REQ-2098
    from provisa.api.admin.developer_services_router import router as developer_services_router

    app.include_router(developer_services_router)  # REQ-2106, REQ-2112
    from provisa.api.admin.connectors_router import router as connectors_router

    app.include_router(connectors_router)  # REQ-2221
    from provisa.api.admin.code_uploads_router import router as code_uploads_router

    app.include_router(code_uploads_router)  # REQ-1984, REQ-1993
    from provisa.api.admin.microsoft365_router import router as microsoft365_router

    app.include_router(microsoft365_router)  # REQ-1923
    from provisa.api.admin.logs_router import router as logs_router

    app.include_router(logs_router)  # REQ-1996

    from provisa.api.admin.source_files_router import router as source_files_router

    app.include_router(source_files_router)  # REQ-1997
    from provisa.api.admin.google_workspace_router import router as google_workspace_router

    app.include_router(google_workspace_router)  # REQ-1923
    from provisa.api.admin.source_kinds_router import router as source_kinds_router

    app.include_router(source_kinds_router)  # REQ-1907
    from provisa.api.branding_router import router as branding_router  # REQ-1486

    app.include_router(branding_router)
    from provisa.api.admin.maintenance_router import router as maintenance_router  # REQ-1466

    app.include_router(maintenance_router)
    from provisa.api.admin.debug_trace_router import router as debug_trace_router  # REQ-1910

    app.include_router(debug_trace_router)
    from provisa.api.admin.data_addresses_router import router as data_addresses_router  # REQ-1916

    app.include_router(data_addresses_router)
    from provisa.api.admin.audit_query_text_router import router as audit_text_router  # REQ-1910

    app.include_router(audit_text_router)
    from provisa.api.admin.dashboard_router import router as dashboard_router  # REQ-2428

    app.include_router(dashboard_router)
    from provisa.usage.router import router as usage_router  # REQ-1174

    app.include_router(usage_router)
    from provisa.api.admin.invites_router import router as invites_router

    app.include_router(invites_router)
    from provisa.api.admin.mail_router import router as mail_router  # REQ-1576

    app.include_router(mail_router)
    from provisa.api.admin.roles_router import router as roles_router

    app.include_router(roles_router)
    from provisa.api.admin.table_access_router import router as table_access_router  # REQ-2162

    app.include_router(table_access_router)
    from provisa.api.admin.derived_roles_router import router as derived_roles_router

    app.include_router(derived_roles_router)  # REQ-2057
    from provisa.api.admin.masks_router import router as masks_router

    app.include_router(masks_router)  # REQ-2059
    from provisa.api.admin.entitlements_router import router as entitlements_router

    app.include_router(entitlements_router)  # REQ-2219
    from provisa.api.admin.creation_requests_router import router as creation_requests_router

    app.include_router(creation_requests_router)
    from provisa.api.admin.access_requests_router import router as access_requests_router

    app.include_router(access_requests_router)  # REQ-2340
    from provisa.api.admin.improvement_requests_router import router as improvement_requests_router

    app.include_router(improvement_requests_router)  # REQ-2467
    from provisa.api.admin.channels_router import router as channels_router

    app.include_router(channels_router)  # REQ-2411
    from provisa.api.admin.favorites_router import router as favorites_router

    app.include_router(favorites_router)  # REQ-2425
    from provisa.api.auth_router import router as auth_router

    app.include_router(auth_router)
    from provisa.api.admin.email_router import router as email_router

    app.include_router(email_router)
    from provisa.api.pat_router import router as pat_router  # REQ-1263

    app.include_router(pat_router)
    from provisa.api.setup_router import router as setup_router

    app.include_router(setup_router)
    from provisa.api.mcp.status import router as mcp_status_router

    app.include_router(mcp_status_router)

    # Cypher query endpoint (Phase AU)
    try:
        from provisa.api.rest.cypher_router import router as cypher_router
        from provisa.api.rest.cypher_session import router as cypher_session_router

        app.include_router(cypher_router)
        app.include_router(cypher_session_router)  # REQ-2176: the principal's graph session
    except ImportError:
        pass

    # REQ-2135: the SPARQL 1.1 Protocol endpoint, beside Cypher's.
    from provisa.api.rest.sparql_router import router as sparql_router

    app.include_router(sparql_router)

    # Neo4j Browser compatibility layer (Query API v2 + discovery)
    try:
        from provisa.api.rest.neo4j_compat_router import router as neo4j_compat_router

        app.include_router(neo4j_compat_router)
    except ImportError:
        pass

    # Natural Language query endpoint (Phase AV)
    try:
        from provisa.api.rest.nl_router import router as nl_router

        app.include_router(nl_router)
    except ImportError:
        pass

    # The billing API belongs to the commercial plugin (provisa.core.commerce). An open-source or
    # demo deployment has no plugin and therefore no /billing routes — there is no subscription to
    # manage and no merchant of record to talk to.
    from provisa.core.commerce import include_routes

    include_routes(app)

    # REQ-1355: included unconditionally. The former `if state.multitenancy:` guard read the flag
    # before _load_and_build assigns it, so it was always False and the router never mounted —
    # every control-plane endpoint 404'd on the deployments that need it. Multitenancy is enforced
    # per request by the router's own _require_multitenancy(), which 403s when it is off.
    from provisa.control_plane.router import router as control_plane_router

    app.include_router(control_plane_router)

    @app.api_route("/health", methods=["GET", "HEAD"])
    async def health():  # noqa: F841  # pyright: ignore[reportUnusedFunction]
        # The worker's health report: dependencies, the launch's worker roll call (REQ-1900) and
        # the config stamps loaded beside the ones stored (REQ-1914). One function, so this route
        # and Arrow Flight's `healthcheck` action answer the same thing.
        from provisa.api.health_report import health_report

        return await health_report(state)

    @app.api_route("/live", methods=["GET", "HEAD"])
    async def liveness():  # noqa: F841  # pyright: ignore[reportUnusedFunction]
        return {"status": "ok"}

    @app.api_route("/ready", methods=["GET", "HEAD"])
    async def readiness(response: Response):  # noqa: F841  # pyright: ignore[reportUnusedFunction]
        # Readiness = the boot warmup probe has run (store attached, engine terminal warm), so the
        # first real query is not cold, and the boot's background work has ended (REQ-1900: the
        # graphql-demo registration and its schema build, app_startup._READY_AFTER). 503 while warming holds traffic (and the launcher's browser
        # open) until then. Distinct from /live (process up) and /health (dependencies reachable).
        if not state.is_warm:
            response.status_code = 503
            return {"status": "warming"}
        return {"status": "ready"}

    # REQ-2149: the leak test's view of this process, mounted only with PROVISA_LEAK_PROBE=1.
    from provisa.api.leak_probe import mount as _mount_leak_probe

    _mount_leak_probe(app)

    # REQ-1327: the process's diagnostics buffer is the platform plane's.
    from provisa.api.debug_logs import router as _debug_logs_router

    app.include_router(_debug_logs_router)

    # REQ-1882 (amended 2026-09-29): every HTTP and WebSocket request — data, admin, UI APIs,
    # discovery, static — runs entirely on its own request thread and loop. Registered LAST so it
    # is the outermost user middleware: auth, org routing, rate limiting, egress metering,
    # governance, execution and response streaming all run on the request thread; the front
    # (uvicorn) loop only accepts, parses and relays receive/send.
    # REQ-1905: name the transport an HTTP request is on and bind its deadline around the whole
    # request. Registered just before RequestThreadMiddleware, so it runs on the request's own
    # thread and context.
    from provisa.api.middleware.request_transport import RequestTransportMiddleware

    # REQ-1524: one HTTP request is one model change. Registered before the transport middleware,
    # so it runs inside it, on the request's own thread: what the request writes to a model is
    # committed once, before its response starts, so the caller reads its answer after the commit.
    from provisa.api.model_change_middleware import ModelChangeMiddleware

    app.add_middleware(ModelChangeMiddleware)
    app.add_middleware(RequestTransportMiddleware)
    # REQ-1916: a coordinator answers every /data request with its refusal, before the request
    # transport opens a deadline for it.
    from provisa.api.coordinator_gate import CoordinatorDataGate

    app.add_middleware(CoordinatorDataGate)
    # REQ-1916 (amended 2026-11-02): the mirror -- a query node answers the UI's backend with its
    # refusal, naming the UI's address (mail.base_url, read per refusal: the config can reload).
    from provisa.api.query_gate import QueryUiGate, is_ui_path

    app.add_middleware(
        QueryUiGate,
        refuses=is_ui_path,
        ui_address=lambda: state.config.mail.base_url if state.config is not None else None,
    )

    # REQ-2403: a data request runs the layers above, down to authentication, as one callable.
    from provisa.api.middleware.data_path import DataPathMiddleware

    app.add_middleware(DataPathMiddleware, state=state)

    from provisa.core.request_thread import RequestThreadMiddleware

    app.add_middleware(RequestThreadMiddleware)

    # REQ-2087: outermost, so every error body any layer answers with is redacted.
    from provisa.api.error_redaction import ErrorRedactionMiddleware

    app.add_middleware(ErrorRedactionMiddleware)

    # REQ-1174: outside the request thread and the redaction, which hold or rewrite a body: what the
    # server takes of each answer is what its statements are recorded with.
    from provisa.core.egress import AnswerMiddleware

    app.add_middleware(AnswerMiddleware)

    # REQ-1916 (amended 2026-11-02): a coordinator-served UI sends its data calls to a query node,
    # cross-origin, with its bearer. Outermost, so a browser's preflight (which carries no token) is
    # answered before auth asks for one, and every answer -- a gate's refusal, auth's 401 -- carries
    # the headers the UI needs to read it.
    app.add_middleware(CORSMiddleware, **POLICY)

    # REQ-2404: the compiled listener takes the public socket, and answers the reads kept for it.
    from provisa.api.http_listener import serve_behind_compiled_listener

    serve_behind_compiled_listener(app)

    return app
