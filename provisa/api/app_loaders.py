# Copyright (c) 2026 Kenneth Stott
# Canary: ad70c8f7-e306-44ac-83d9-dfa18051d101
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Config application and source/engine loaders for app startup.

Parses config into the app state singleton and builds source pools, enums,
OpenAPI specs, MV/view config, and ingest engines. Reaches the app state
singleton lazily (from provisa.api.app import state) to avoid a load cycle;
external-resource setup is guarded by tolerate_startup_failure.
"""

from __future__ import annotations


import json
import logging
from dataclasses import dataclass


from provisa.api import rebuild_trace
from provisa.api.startup_resilience import tolerate_startup_failure
from provisa.compiler.introspect import ColumnMetadata
from provisa.compiler.naming import apply_convention, prefixed_field_name, source_to_catalog
from provisa.federation.colocation import colocation_key
from provisa.compiler.schema_gen import SchemaInput, generate_schema, role_tables
from provisa.security.inheritance import granted_whole
from provisa.security.meta_role import is_meta_role_id, rebuild_meta_roles, with_meta_masks
from provisa.security.mutation_authz import command_reachable
from provisa.security.rights import (
    SYSTEM_DOMAINS,
    Capability,
    lists_data_domain,
    reaches_all_domains,
    reads_data,
)
from provisa.compiler.context import build_context
from provisa.compiler.rls import build_rls_context, org_scoped_signals
from provisa.compiler.sql_gen import CompilationContext
from sqlalchemy import select
from provisa.core.schema_org import (
    registered_tables as _registered_tables_t,
    sources as _sources_t,
    table_columns as _table_columns_t,
    tracked_functions as _tracked_functions_t,
)
from provisa.core import source_version
from provisa.core.secrets import resolve_secret_fields, resolve_secrets
from provisa.api._meta_views import _OPS_LOG_TABLE_ALIAS  # REQ-884
from provisa.api._ontology_views import ONTOLOGY_TABLE_ALIAS  # REQ-2163
from provisa.api_source.models import ApiEndpoint as ApiEndpoint, ApiSource as ApiSource
from provisa.core.models import ProvisaConfig, Source  # noqa: F401
from typing import TYPE_CHECKING, Any, cast  # noqa: F401

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

    from provisa.api.app import AppState
    from provisa.api.org_runtime import OrgRuntime
    from provisa.core.database import Connection
    from provisa.core.freshness_contract import ContractRight
    from provisa.mv.models import MVDefinition, TableIdentity

from provisa.transpiler.metadata_views import CATALOG_VIEW_NAMES, NEUTRAL_VIEW_NAMES

log = logging.getLogger(__name__)

# Meta-domain physical table aliasing: the *_meta views shadow the real control-plane
# tables so registered-table introspection reads metadata, not live rows.
_META_TABLE_ALIAS: dict[str, str] = {
    "registered_tables": "registered_tables_meta",
    "table_columns": "table_columns_meta",
    "roles": "roles_meta",
    "tracked_webhooks": "tracked_webhooks_meta",
    "tracked_functions": "tracked_functions_meta",
    "tags": "tags_meta",  # REQ-1373
    "tag_assignments": "tag_assignments_meta",  # REQ-1377
    "data_products": "data_products_meta",  # REQ-2125
    "data_product_tables": "data_product_tables_meta",  # REQ-1634
    "data_product_commands": "data_product_commands_meta",  # REQ-1634
    "sources": "sources_meta",  # REQ-1443: identity and type only
    "model_names": "model_names_meta",  # REQ-194
    "relationships": "relationships_meta",  # REQ-2248: a retired relationship is not listed
    "domains": "domains_meta",  # REQ-2248: a retired domain is not listed
    # REQ-2219 (amended 2026-11-24): each kind's owners, one row per object and principal
    "data_product_owners": "data_product_owners_meta",
    "domain_stewards": "domain_stewards_meta",
    "relationship_owners": "relationship_owners_meta",
}

#: The meta tables whose view restates no control-plane table of their own name: each is computed
#: (here from object_owners), so it is keyed by its own id column (startup_seed._register_admin_view).
META_COMPUTED_VIEWS: frozenset[str] = frozenset(
    # REQ-2282: library_sections is computed from reference_passages.
    {"data_product_owners", "domain_stewards", "relationship_owners", "library_sections"}
)


def physical_table_map(
    *control_plane_aliases: dict[str, str],
    kafka_physical: dict[tuple[str, str], str] | None,
) -> dict[tuple[str, str], str]:
    """The relation each registered table is read as, keyed by (source_id, table name): each
    control-plane alias for the control plane's own source only, and each Kafka virtual table
    for its own source. A table of the same name on another source is read as registered: a
    user table ``requests`` is never answered from ``requests_ops`` (REQ-884)."""
    from provisa.core.models import ADMIN_SOURCE_ID

    out = {
        (ADMIN_SOURCE_ID, table): view
        for aliases in control_plane_aliases
        for table, view in aliases.items()
    }
    out.update(kafka_physical or {})
    return out


def configure_encryption_and_secrets(raw_config: dict) -> None:
    """Install the process-wide EncryptionService and select the secrets service, from config.

    REQ-684/686: before any encrypt/decrypt (API auth column, hot cache, audit) runs. An unset
    provider is the passthrough one. REQ-1557: an unset secrets provider is not "unconfigured" —
    it selects Provisa's own encrypted per-org store; the backend is built on first use, so this
    is only the selection.

    Called when the server config is applied (REQ-1913: a stored secret setting is sealed by this
    provider and is read as soon as the restart settings are fixed) and again by every schema
    rebuild, where a changed ``encryption``/``secrets`` block takes effect. Idempotent.
    """
    from provisa.core.secrets_runtime import configure_secrets
    from provisa.encryption import configure_encryption

    enc_cfg = raw_config.get("encryption", {}) or {}
    enc_provider = enc_cfg.get("provider")
    configure_encryption(
        enc_provider,
        key_id=enc_cfg.get("key_id"),
        config=enc_cfg.get(enc_provider, {}) if enc_provider else {},
    )
    sec_cfg = raw_config.get("secrets", {}) or {}
    sec_provider = sec_cfg.get("provider")
    configure_secrets(sec_provider, config=sec_cfg.get(sec_provider, {}) if sec_provider else {})


def apply_telemetry_settings(state: "AppState") -> None:
    """Publish the telemetry compaction settings the scheduler and the compaction job read off
    state (REQ-545). Operator settings (REQ-1913), fixed at start."""
    from provisa.core import settings_registry

    value = settings_registry.value
    state.otel_compact_cron = value("otel.compact_cron")
    state.otel_compact_batch_size = value("otel.compact_batch_size")
    state.otel_compact_file_chunk = value("otel.compact_file_chunk")
    state.otel_compact_max_files_per_run = value("otel.compact_max_files_per_run")
    state.otel_snapshot_retention_hours = value("otel.ops_snapshot_retention_hours")
    state.otel_s3_endpoint = value("otel.s3_endpoint")


def apply_redis_settings(state: "AppState") -> None:
    """Resolve which Redis the deployment uses, build the rate limiters on it, and start the save
    of each role's requests a second.

    The URL is resolved whether or not the response cache is enabled, because rate limiting
    (REQ-371) needs it either way. The limiter is built here, once per process — where the config
    is loaded and the control plane bound — and not while the app object is created, when neither
    is: built there it always counted in its own process's embedded Redis.
    """
    from provisa.api import rate_limit
    from provisa.core.redis_location import redis_url

    state.redis_url = redis_url()
    if state.rate_limiter is None:
        state.rate_limiter = rate_limit.build_rate_limiter(state.redis_url)
    if state.request_rates is None:
        state.request_rates = rate_limit.build_request_rates(state.redis_url)
    # REQ-2404: the count is saved from the moment it exists, whichever load built it: the boot's,
    # or one after it (the setup flow's, a settings upload's) on a worker that booted with no config.
    # A shutdown stops the save; the next start's load starts it again.
    task = state._request_rates_task
    if task is None or task.done():
        from provisa.core.connection_loop import spawn_long_lived

        state._request_rates_task = spawn_long_lived(
            state.request_rates.keep(), name="request-rates"
        )


def _apply_server_and_engine_config(
    raw_config: dict, connect_engine: bool = True, provision_engine: bool = True
) -> None:
    """Populate state.server_cfg, state.hostname, state.server_limits, state.engine_conn, and FTE hints.

    ``provision_engine=False`` (REQ-1900) is a worker whose launch has already provisioned the
    engine: it opens its own terminal connection and seeds nothing.

    ``connect_engine=False`` (REQ-1619) applies the server settings and stops short of the terminal:
    boot passes it when the shard could not be allocated, so there is no coordinator address to dial
    and no ops catalog to seed on it. The terminal is opened by ``restore_shared_terminal`` on the
    first query, after the wake that gives it an address.
    """
    from provisa.api.app import state

    # REQ-1913: the operator settings resolve their config-file values from this config. A config
    # that is not a mapping (an empty file) states none.
    from provisa.core import settings_registry

    _config = raw_config if isinstance(raw_config, dict) else {}
    if settings_registry.booted():
        # REQ-2410: a reload's live settings are in force at once, beside the security mode this
        # process booted in. A boot judges its own below (freeze).
        settings_registry.check_audit_level(config=_config)
    state.server_cfg = _config.get("server", {})
    settings_registry.bind_config(_config)
    # A stored secret setting is sealed by the deployment's encryption provider, and may be a
    # reference into its secrets service: both are configured before the first one is read.
    configure_encryption_and_secrets(_config)
    # The restart settings are fixed here, once: the control plane is bound (_init_control_planes
    # runs first) and the config is named, and nothing has read one yet.
    settings_registry.freeze_at_boot()
    # REQ-1882: size the background worker pool from config before anything is submitted to it
    # (the first boot step that has the config). A value different from a pool already running
    # raises in configure_background_workers — a running pool is never silently left mis-sized.
    from provisa.core.connection_loop import configure_background_workers

    configure_background_workers(settings_registry.value("concurrency.background_workers"))
    # REQ-1905: the server-wide Flight stream limit, per worker process. A stream over the limit
    # waits for a slot (provisa/api/flight/stream_slots.py).
    state.flight_global_cap = settings_registry.value("concurrency.flight_max_concurrent_streams")
    # REQ-693: high-security mode (env override wins so airgapped deploys can force it).
    state.security_high = settings_registry.value("security.mode") == "high"
    state.hostname = settings_registry.value("server.hostname")

    from provisa.core.limits import set_server_limits

    state.server_limits = {
        # REQ-1913: declared in provisa/core/settings_catalog.py and resolved by the registry;
        # their readers ask the registry on every use, so a stored change needs no reload.
        "default_row_limit": settings_registry.value("limits.default_row_limit"),
        "engine_query_timeout": settings_registry.value("limits.engine_query_timeout"),
        # REQ-1905: the DEFAULT request timeout; a transport's own is asked of
        # provisa.core.limits.request_timeout_for where its deadline is bound.
        "request_timeout": settings_registry.value("limits.request_timeout"),
        "retry_budget_secs": settings_registry.value("limits.retry_budget_secs"),
    }
    set_server_limits(state.server_limits)  # REQ-1678: the compiler reads the cap from core

    # The engine terminal is only provisioned when it has one (the engine connects a cluster and seeds
    # its otel catalog). A native engine (duckdb/embedded-pg/…) has nothing to connect here —
    # telemetry lands in the dedicated ops store (ops_schema/otlp2sql), so provision() is a no-op.
    from provisa.api.startup_seed import _OPS_VIEWS

    if connect_engine:
        if provision_engine:
            state.federation_engine.provision(_OPS_VIEWS)
        else:
            state.federation_engine.connect_terminal()

        # Engine session tuning (e.g. Fault-Tolerant Execution) — engine-specific, applied through
        # the lifecycle seam. Native engines have no per-session cluster tuning (no-op).
        state.federation_engine.configure_session(state.server_cfg)


def _process_kafka_sources(
    raw_config: dict, register_catalogs: bool = True
) -> None:  # REQ-147, REQ-250, REQ-1919
    """Populate state.kafka_table_configs/windows/bootstrap and register the engine's Kafka
    catalogs, from the Kafka sources the model store holds (``raw_config`` is
    ``config_loader.store_raw``'s). Each topic's table is a registered table of the store, seeded
    with the source (``config_loader.kafka_topics_as_tables``).

    ``register_catalogs=False`` (REQ-1900) is a worker whose launch has already issued the engine's
    Kafka catalogs: it builds this process's table maps and issues nothing."""
    from provisa.api.app import state
    from provisa.kafka.window import KafkaTableConfig

    for ks in raw_config.get("kafka_sources", []):
        source_id = ks["id"]
        # A Kafka source names its brokers; a subscription to its topics reads them from here.
        if not ks.get("bootstrap_servers"):
            raise ValueError(f"Kafka source {source_id!r} names no bootstrap_servers")
        state.kafka_bootstrap[source_id] = resolve_secrets(ks["bootstrap_servers"])
        state.kafka_declared[source_id] = ks
        # REQ-250/147: register the Kafka source as an engine catalog (the engine writes catalog files
        # + CREATE CATALOG so it loads regardless of start order; native engines no-op).
        if register_catalogs:
            state.federation_engine.register_kafka_catalog(
                ks, catalog_name_for_source(state, "kafka", source_id, None)
            )
        for topic in ks.get("topics", []):
            topic_id = topic.get("id", "")
            physical_table = topic.get("topic", "").replace(".", "_").replace("-", "_")
            gql_table_name = topic.get("table_name") or topic_id.replace("-", "_")

            window = topic.get("default_window", "1h")
            disc = topic.get("discriminator")
            disc_field = disc.get("field") if disc else None
            disc_value = disc.get("value") if disc else None

            state.kafka_table_configs[gql_table_name] = KafkaTableConfig(
                window=window,
                discriminator_field=disc_field,
                discriminator_value=disc_value,
            )

            if window:
                state.kafka_windows[source_id] = window

            state.kafka_table_physical = getattr(state, "kafka_table_physical", {})
            state.kafka_table_physical[(source_id, gql_table_name)] = physical_table


def fixed_catalog_for_engine(state: "AppState") -> str | None:
    """The one physical catalog every source is pinned to, for a single-store engine — every source
    on that engine, config-loaded or created dynamically via ``createSource``, must share this one
    catalog name rather than the per-source name ``source_to_catalog`` would derive.

    Thin wrapper: ``provisa.federation.engine.fixed_catalog_for`` is the single naming authority
    for this decision (REQ-1730) — it must never be duplicated or re-derived here."""
    from provisa.federation.engine import fixed_catalog_for

    engine = getattr(getattr(state, "federation_engine", None), "engine", None)
    if engine is None:
        return None
    return fixed_catalog_for(engine)


def catalog_name_for_source(  # REQ-1730
    state: "AppState", source_type: str, source_id: str, federation_hints: dict | None
) -> str:
    """The physical catalog a registered source's tables resolve to under the ACTIVE engine.

    Order: (1) a fixed-catalog warehouse engine (see ``fixed_catalog_for_engine``) pins every
    source to one name; (2) a source Trino cannot read in place (REQ-826 ``materialize_only``, or
    a connector that only fetches) has no catalog of its own — REQ-842: none is ever provisioned
    for a type with no LIVE Trino connector — so the compiler names it under Trino's
    materialize-store catalog (``materialize_store_target``'s catalog, ``provisa_admin``). Its
    reads are then addressed to its replica in that store's replicas schema (REQ-1912); the name
    emitted here only identifies the table to that rewrite.
    (3) otherwise the per-source org-scoped name every other engine (DuckDB's own per-source
    ATTACH, a warehouse's per-source external-table catalog, or Trino's OWN live connector for a
    type that has one) actually provisions.

    REQ-1730: (2) checks the Trino connector's OWN ``mechanism`` (``LIVE_IN_PLACE`` — ATTACH_RW/
    ATTACH_R/SCAN — vs FETCH, or no Trino connector at all) — a type can produce its rows by
    running a query on another engine while STILL having its own LIVE Trino connector
    (prometheus, whose rows Trino scrapes directly; google_sheets is the same case, ATTACH_R).

    REQ-2491 (4): ``federation_hints`` are the source's own (None: its kind holds none). A Neo4j
    or SPARQL source has a Trino catalog only when they ask for it to be read live; one read as a
    copy has none, and is named under the materialize-store catalog as (2) names it.
    """
    from provisa.codesource.languages import served_by_code
    from provisa.compiler.naming import org_prefixed_catalog
    from provisa.core.request_context import active_env, require_current_org
    from provisa.federation.connector_base import LIVE_IN_PLACE

    fixed = fixed_catalog_for_engine(state)
    if fixed:
        return fixed
    from provisa.federation.replica_routing import NO_REPLICA_TYPES

    if source_type in NO_REPLICA_TYPES:  # REQ-1771, REQ-1934, REQ-1443
        # ingest has NO live connector on any engine (no TRINO_CONNECTORS entry, and the native/
        # DuckDB tier's own ATTACH loop — native_backend.py's _attach_registered — never attaches
        # one either): its rows land straight into the tenant control-plane DB (provisa/ingest/
        # engine.py writes there directly), so the only catalog the compiler can ever reach them
        # through is provisa_admin — the SAME catalog duckdb_runtime.py's _rebuild_control_plane
        # exposes the tenant DB under on the native tier, and Trino's own control-plane catalog
        # (PROVISA_ADMIN_CATALOG) on that tier. A per-source name here would resolve to a catalog
        # nothing ever provisions for ingest, on either engine.
        return "provisa_admin"
    engine_rt = state.federation_engine
    engine_name = getattr(getattr(engine_rt, "engine", None), "name", "")
    if engine_name == "trino":
        from provisa.federation.trino_connectors import TRINO_CONNECTORS

        connector = TRINO_CONNECTORS.get(source_type)
        if (
            connector is None
            or connector.mechanism not in LIVE_IN_PLACE
            or not served_by_code(source_type, federation_hints)
        ):
            org_id = require_current_org()
            return engine_rt.materialize_store_target(org_id)[0]
    return org_prefixed_catalog(
        require_current_org(),
        source_to_catalog(source_id),
        default_org=state.org_id,
        env=active_env(),
    )


def _populate_source_catalog_names(
    config: ProvisaConfig, extra_sources: list[Source] | None = None
) -> None:  # REQ-012, REQ-1266, REQ-1730
    """Populate the org-scoped engine-catalog name map (+ source types/dialects/cache/hints).

    Split out of :func:`_build_source_pools_and_enums` so it can run BEFORE ``load_config``: the
    physical catalog registration (``engine.register_source`` → ``catalog.create_catalog``) must
    write each source under the SAME name the compiler later emits, and that name lives in
    ``state.source_catalogs``. Registering first and populating the map second would attach a
    non-default org's source under the bare (default-org) catalog name — a cross-org collision in
    the one shared coordinator's catalog namespace. Idempotent; safe to call again from
    :func:`_build_source_pools_and_enums`.

    ``extra_sources`` (REQ-1730): a source created purely through the ``createSource`` mutation
    (no ``sources:`` entry in the YAML this boot/reload loaded) is invisible to ``config.sources``
    — this function used to populate NOTHING for it, so a fresh boot or a live config reload left
    ``state.source_catalogs``/``source_types``/etc. never knowing it existed, regardless of engine.
    The one place that DID populate it correctly was `create_source`'s own mutation handler, at
    the moment of registration — which is why this gap was invisible as long as the SAME process
    that registered a source kept running: change the active engine and restart (or reload) that
    process, and every source registered purely through the UI silently lost this state, on ANY
    engine, not just a "different" one. Callers pass the control-plane's full source list here
    (``registry_view.registered_sources``, already config-aware) filtered to just the ids
    ``config.sources`` does not already cover.
    """
    from provisa.api.app import state
    from provisa.core.source_type_descriptor import dialects

    # Seed system source catalogs (never org-prefixed — one physical catalog shared across orgs).
    state.source_catalogs["provisa-admin"] = source_to_catalog("provisa-admin")
    # provisa-admin is the control plane, read by its own terminal (REQ-1919): its type is the
    # store's backend, as startup_seed registers its row, and its dialect is that backend's. The
    # router judges a read of it by that dialect (REQ-863); without it a meta read was landed as
    # if its source ran no construct at all.
    assert state.model_db is not None, "the model store is open before any source state is built"
    state.source_types["provisa-admin"] = state.model_db.dialect
    state.source_dialects["provisa-admin"] = dialects()[state.model_db.dialect]
    # The ops signals are read at otel.signals.<table>: Trino's Iceberg catalog, or the catalog a
    # native engine defines over the traces it lands (EngineBackend.landed_signals). An engine
    # that reads neither has no provisa-otel table registered (startup_seed._seed_ops_pg).
    if state.federation_engine.landed_signals:
        state.source_catalogs["provisa-otel"] = "otel"

    for src in (*config.sources, *(extra_sources or ())):
        state.source_types[src.id] = src.type.value
        # Fixed-warehouse catalogs pin every source to one physical catalog (not org-scoped);
        # an adapter-fetched source under Trino resolves through Trino's OWN materialize-store
        # catalog (REQ-1730); otherwise namespace the org-scoped catalog for non-default orgs.
        # The base name comes from the source id alone — that is what create_catalog physically
        # names the catalog (provisa/core/catalog.py:116) and what native engines attach by.
        # `src.database` is the remote database/tenant the connector talks to, not a catalog.
        state.source_catalogs[src.id] = catalog_name_for_source(
            state, src.type.value, src.id, src.federation_hints
        )
        state.source_dialects[src.id] = src.dialect or ""
        state.source_cache[src.id] = {
            "cache_enabled": src.cache_enabled,
            "cache_ttl": src.cache_ttl,
        }
        if src.federation_hints:
            state.source_federation_hints[src.id] = dict(src.federation_hints)
        else:
            # A source that stopped asking to be read live (REQ-2491 (4)) asks for nothing here
            # too, as update_source leaves it on the worker that saved it.
            state.source_federation_hints.pop(src.id, None)
        if src.allowed_domains:
            state.source_allowed_domains[src.id] = list(src.allowed_domains)


def takes_pool(source: Source) -> bool:
    """Whether ``source`` is given a direct connection pool: a type with a driver, unless it is
    reached only through the engine's attach (a flat file and a code source are virtual and have
    a driver all the same)."""
    return kind_takes_pool(source.type.value)


def kind_takes_pool(kind: str) -> bool:
    """:func:`takes_pool` of a source of type ``kind``."""
    from provisa.compiler.sql_rewrite import FLAT_NAMESPACE_SOURCES
    from provisa.executor.drivers.registry import has_driver
    from provisa.transpiler.router import CODE_SOURCES, VIRTUAL_SOURCES

    return has_driver(kind) and (
        kind not in VIRTUAL_SOURCES or kind in FLAT_NAMESPACE_SOURCES or kind in CODE_SOURCES
    )


def pool_address(src: Source) -> str:
    """Where ``src``'s pool dials, for a message: its file, or its host and port."""
    from provisa.compiler.sql_rewrite import FLAT_NAMESPACE_SOURCES

    if src.type.value in FLAT_NAMESPACE_SOURCES:
        return str(src.path or src.database)
    return f"{resolve_secrets(src.host) if src.host else 'localhost'}:{src.port}"


async def open_source_pool(state: Any, src: Source, *, made_at: int) -> None:  # REQ-053, REQ-1882
    """Open ``src``'s direct pool from the source as stored, and record its colocation key.

    The one call a boot, a reload and an edit (update_source) make, so every connection field of
    the Source reaches the pool: an edit that passed its own list of arguments left out
    use_pgbouncer and pgbouncer_port, and an edited PgBouncer source dialled PostgreSQL directly.
    Secret references resolve in the organisation the caller has bound. ``made_at`` as
    :meth:`SourcePool.add` takes it.
    """
    from provisa.compiler.sql_rewrite import FLAT_NAMESPACE_SOURCES
    from provisa.transpiler.router import CODE_SOURCES

    _is_flat_file = src.type.value in FLAT_NAMESPACE_SOURCES
    resolved_pw = resolve_secrets(src.password, credential=True)
    resolved_host = (
        "" if _is_flat_file else (resolve_secrets(src.host) if src.host else "localhost")
    )
    resolved_database = (src.path or src.database) if _is_flat_file else src.database
    state.source_dsns[src.id] = (
        resolved_database
        if _is_flat_file
        # REQ-2100: a code source is no database another source can share.
        else f"code:{src.id}"
        if src.type.value in CODE_SOURCES
        # REQ-863: one database under one login, never two logins' grants as one.
        else colocation_key(
            resolved_host,
            src.port,
            src.database,
            src.username,
            resolved_pw,
            resolve_secret_fields(src.federation_hints),
        )
    )
    await state.source_pools.add(
        source_id=src.id,
        source_type=src.type.value,
        host=resolved_host,
        port=src.port,
        database=resolved_database,
        user=src.username,
        password=resolved_pw,
        min_size=src.pool_min,
        max_size=src.pool_max,
        use_pgbouncer=src.use_pgbouncer,
        pgbouncer_port=src.pgbouncer_port,
        # Warehouse connection extras (Databricks http_path, Snowflake account/warehouse,
        # ClickHouse scheme, an Exasol certificate pin) the standard args can't carry
        # (REQ-986/987/988, REQ-1731).
        extra=resolve_secret_fields(src.federation_hints),
        made_at=made_at,
    )


async def _build_source_pools_and_enums(
    config: ProvisaConfig, extra_sources: list[Source] | None = None, *, made_at: int
) -> None:  # REQ-012, REQ-221, REQ-1730
    """Build direct source connection pools, register websocket/rss sources, and fetch enum types.

    ``extra_sources`` (REQ-1730): control-plane-only sources ``config.sources`` doesn't declare —
    see ``_populate_source_catalog_names``'s own doc for the general gap this closes. Without it, a
    control-plane-only RDBMS source (postgresql/mysql/...) never got a direct connection pool built
    on ANY boot or reload, so every query against it fell through to whatever fallback executor
    handles a poolless source — reproduced live via REQ-1730's own reboot-harness e2e: DuckDB's own
    catalog attach succeeded, but the query still failed with a raw asyncpg/SQLAlchemy error
    naming a table that plainly existed, because the actual read path for these types is this
    pool, not the engine's ATTACH.

    ``made_at`` (REQ-1914): the ``model`` stamp these sources were read after, or stored at
    (``SourcePool.add``).
    """
    from provisa.api.app import state
    from provisa.api.data.pgwire_write import start_write_server
    from provisa.core.secrets_store import bound_to_request_org

    # Catalog names + source types must exist before pools/domains read them (idempotent — also
    # run before load_config so physical registration uses the org-prefixed name).
    _populate_source_catalog_names(config, extra_sources=extra_sources)

    # REQ-1730: a control-plane-only source's password may be a ${secret:NAME} reference its
    # operator typed, which needs its organisation's vault bound; a value or a ${env:...}
    # reference needs no binding at all.
    # Nothing bound an org here before because nothing calling resolve_secrets during BOOT ever
    # held a vault-backed reference until extra_sources started flowing through this loop —
    # reproduced live: KeyError "no organization is bound to this context", uncaught, crashing the
    # whole boot outright (Application startup failed) for the very first control-plane-only
    # source with a real password. Resolves to state.org_id, the boot org, when nothing more
    # specific is bound (see _request_org_for_secrets) — correct for this single-org boot path.
    async with bound_to_request_org():
        for src in (*config.sources, *(extra_sources or ())):
            # Engine-attached sources (NoSQL, lake) are reached only through the engine's ATTACH —
            # they have no direct driver at all. FLAT_NAMESPACE_SOURCES (sqlite) DO have a direct
            # driver (the generic SQLAlchemy fallback, REQ-031/REQ-1361: mutations always route
            # direct, and the engine terminal takes no writes) — they just connect by file
            # ``path``, not host/port, so they need the pool built from that field instead of
            # skipping registration entirely.
            # REQ-1946: a SharePoint or Salesforce source's pgwire server takes its writes on
            # every engine; started now (in the background) so it is listening before a write.
            start_write_server(src)
            if takes_pool(src):
                # Best-effort: an unreachable/misconfigured source must not abort startup —
                # the engine-routed path still works. See startup_resilience.
                with tolerate_startup_failure(f"direct pool for {src.id!r} ({pool_address(src)})"):
                    await open_source_pool(state, src, made_at=made_at)

    # WebSocket + RSS sources — register for SSE subscription dispatch
    for _src in (*config.sources, *(extra_sources or ())):
        if _src.type.value == "websocket":
            state.websocket_sources[_src.id] = _src
        elif _src.type.value == "rss":
            state.rss_sources[_src.id] = _src
        # REQ-824: register source-level CDC transport once per source
        if _src.cdc is not None:
            state.cdc_sources[_src.id] = _src

    await _read_source_enums((*config.sources, *(extra_sources or ())))


async def _read_source_enums(sources: Iterable[Source]) -> None:  # REQ-221, REQ-2171
    """Read the enum types each of ``sources`` declares (a PostgreSQL source with a pool) and
    hold them under its id, then serve the union of every source's held enums.

    Only ``sources`` are contacted: a source not passed keeps what it declared when it was last
    read, so registering or changing one source never waits on another's server."""
    from provisa.api.app import state

    rt = state._active_runtime()
    for src in sources:
        if src.type.value == "postgresql" and state.source_pools.has(src.id):
            driver = state.source_pools.now("the enum types it declares").get(src.id)
            if hasattr(driver, "fetch_enums"):
                # Swallowing here silently mistypes enum columns — propagate.
                rt.pg_enums_by_source[src.id] = (
                    await cast(Any, driver).fetch_enums(),
                    await cast(Any, driver).fetch_source_enums(),
                )
    _publish_source_enums(rt)


def forget_source_enums(rt: OrgRuntime, source_id: str) -> None:  # REQ-221, REQ-2171
    """Drop a deleted source's enum types from what ``rt`` serves."""
    rt.pg_enums_by_source.pop(source_id, None)
    _publish_source_enums(rt)


def _publish_source_enums(rt: OrgRuntime) -> None:
    from provisa.compiler.enum_detect import build_enum_types

    registry: dict[str, list[str]] = {}
    declared: dict = {}
    for source_registry, source_declared in rt.pg_enums_by_source.values():
        registry.update(source_registry)
        declared.update(source_declared)
    rt.pg_enum_types = build_enum_types(registry)
    rt.pg_source_enums = declared


async def apply_configuration(
    config: ProvisaConfig, *, applied_by: str, contract_right: ContractRight | None = None
) -> None:  # REQ-1919, REQ-164
    """An admin's explicit apply of a configuration to the acting org, as a one-time seed: add
    and update everything it declares through the model store, remove nothing, then issue the
    engine catalogs and pools of the sources it declares and rebuild the org's schemas.

    The settled config→org sequence: catalog names first so sources register under the org's
    own engine catalogs (REQ-1266), then the apply, the catalogs, source pools/enums, PK
    resolution and the schema rebuild. The naming keys it declares become the org's own
    settings, set by ``applied_by``; the org keeps its value of every other, its domain mode
    among them, and the configuration is registered under it. ``contract_right`` is theirs, asked
    for each freshness contract, and each trigger that runs as a role, the org's store did not hold
    (REQ-858, REQ-1003)."""
    from provisa.api.app import _rebuild_schemas, state
    from provisa.api.startup_seed import _resolve_pk_from_sources, _track_config_foreign_keys
    from provisa.api.org_runtime import count_source_moves, saved_to_its_end
    from provisa.core import config_stamp, domain_policy
    from provisa.core.config_loader import apply_config, register_sources
    from provisa.core.org_settings import (
        declared_org_naming,
        own_domain_policy,
        read_org_overrides,
    )
    from provisa.core.secrets_store import bound_to_request_org

    model_db = state.model_db
    assert model_db is not None, "the caller refuses a request with no org bound"
    _populate_source_catalog_names(config)

    # REQ-1327: the mode an apply registers under is its transaction's alone. Once it has committed,
    # the org's mode is read from its settings, here as on every other worker.
    async def _save() -> None:
        """Store it, and have this worker and its engine follow it."""
        async with model_db.acquire() as conn:
            with domain_policy.trial():
                await apply_config(
                    config,
                    conn,
                    state.federation_engine,
                    naming_by=applied_by,
                    contract_right=contract_right,
                )
            made_at = (await config_stamp.read_on(conn))[config_stamp.MODEL]
        # REQ-1914: the changed sources are refused before the catalogs and pools below follow them.
        await count_source_moves(state, model_db)
        if declared_org_naming(config) is not None:
            state.settings_overrides = await read_org_overrides(model_db)
            domain_policy.configure(*own_domain_policy(state.settings_overrides))
        async with bound_to_request_org():
            register_sources(
                state.federation_engine,
                list(config.sources),
                state.source_catalogs,
                made_at=made_at,
            )
        await _build_source_pools_and_enums(config, made_at=made_at)
        await _resolve_pk_from_sources()
        await _track_config_foreign_keys(config)  # REQ-2400
        await _rebuild_schemas()
        # REQ-2282: its natural_language columns can be searched from now on, and are embedded in the
        # background.
        from provisa.vector import text_runtime

        if await text_runtime.configuration_applied(state):
            text_runtime.start(state, None)
        # REQ-2185 (TERMS ARE EMBEDDED AS THEY CHANGE): the glossary terms the configuration declared,
        # approved, retired or redefined are embedded in the background.
        from provisa.api.admin.glossary_router import embed_terms
        from provisa.core.request_context import require_current_org

        await embed_terms(require_current_org())

    await saved_to_its_end(_save())


def openapi_entry(row: dict, auth: Any) -> dict:  # REQ-316, REQ-1957, REQ-2265
    """The registration of an OpenAPI source as a process holds it (``state.openapi_specs``), from
    its ``sources`` row (``path``, ``mapping``, ``brand_setup``): its spec, read with ``auth``, the
    credential its calls carry, without what the source's own exclusions name, and the base URL
    its calls go to."""
    from urllib.parse import urljoin

    from provisa.api_source.openapi_endpoint import TABLE_SPECS_KEY
    from provisa.core.secrets import resolve_secrets
    from provisa.openapi.exclusions import load_source_spec

    resolved_path = resolve_secrets(row["path"])
    spec = load_source_spec(resolved_path, row["mapping"], source_id=row["id"], auth=auth)
    servers = spec.get("servers", [])
    base_url = servers[0].get("url", "") if servers else ""
    if (
        base_url
        and not base_url.startswith(("http://", "https://"))
        and resolved_path.startswith(("http://", "https://"))
    ):
        base_url = urljoin(resolved_path, base_url)
    return {
        "spec_path": row["path"],
        "spec": spec,
        "base_url": base_url,
        "domain_id": "",
        "cache_ttl": 300,
        "setup": row["brand_setup"],  # REQ-2265: what a brand's setup was given
        # REQ-2100: what each registered table is read by, kept on the source's row; a source
        # with no mapping, or no table registered, keeps none (held_key_fetches reads it so).
        TABLE_SPECS_KEY: (row["mapping"] or {}).get(TABLE_SPECS_KEY),
    }


async def _load_openapi_specs() -> None:
    """Hold each OpenAPI source's registration at the version of its connection it was read at
    (REQ-1914), on every build: one held at the version its source is at now is kept, one not held
    or moved since is read again. One that moved while it was read is left to the build its change
    starts. A removed source's leaves with its other state (``model_reload``)."""
    from provisa.api.app import state

    assert state.model_db is not None
    held = state.openapi_specs
    async with state.model_db.acquire() as conn:
        before = await source_version.read_on(conn)
        openapi_rows = [
            dict(_r._mapping)
            for _r in (
                await conn.execute_core(
                    select(
                        _sources_t.c.id,
                        _sources_t.c.path,
                        _sources_t.c.mapping,
                        _sources_t.c.brand_setup,
                    ).where(
                        _sources_t.c.type == "openapi",
                        _sources_t.c.path.is_not(None),
                        _sources_t.c.path != "",
                    )
                )
            ).fetchall()
        ]
        # A source not in service (retired, withdrawn) holds no registration.
        openapi_rows = [
            _r
            for _r in openapi_rows
            if _r["id"] in before
            and (_r["id"] not in held or held.version(_r["id"]) != before[_r["id"]])
        ]
        # REQ-2265: each spec is re-read with the credential its source's calls carry.
        from provisa.api_source.openapi_endpoint import stored_openapi_auth

        _auth_of = {_r["id"]: await stored_openapi_auth(conn, _r["id"]) for _r in openapi_rows}
        after = await source_version.read_on(conn)
    openapi_rows = [_r for _r in openapi_rows if after[_r["id"]] == before[_r["id"]]]
    if not openapi_rows:
        return
    from provisa.openapi.exclusions import covered_registrations, source_excluded_operations
    from provisa.core.secrets import resolve_secrets as _resolve_secrets

    # REQ-1957: what is registered from each source, to name anything an exclusion now covers.
    async with state.model_db.acquire() as conn:
        _tables_of: dict[str, list[str]] = {}
        for _r in (
            await conn.execute_core(
                select(_registered_tables_t.c.source_id, _registered_tables_t.c.table_name)
            )
        ).fetchall():
            _tables_of.setdefault(_r.source_id, []).append(_r.table_name)
        _commands_of: dict[str, list[str]] = {}
        for _r in (
            await conn.execute_core(
                select(_tracked_functions_t.c.source_id, _tracked_functions_t.c.function_name)
            )
        ).fetchall():
            _commands_of.setdefault(_r.source_id, []).append(_r.function_name)

    for _row in openapi_rows:
        # Best-effort: a malformed or unreachable spec must not abort startup.
        with tolerate_startup_failure(f"OpenAPI spec for {_row['id']!r}"):
            _entry = openapi_entry(_row, _auth_of[_row["id"]])
            for _gone in covered_registrations(
                source_excluded_operations(
                    _resolve_secrets(_row["path"]),
                    _row["mapping"],
                    source_id=_row["id"],
                    auth=_auth_of[_row["id"]],
                ),
                tables=_tables_of.get(_row["id"], []),
                commands=_commands_of.get(_row["id"], []),
            ):
                log.warning(
                    "OpenAPI source %r no longer offers %s: it is excluded (REQ-1957). The "
                    "registration is kept; it cannot be read or run until the exclusion is "
                    "lifted or the registration removed",
                    _row["id"],
                    _gone,
                )
            held.hold(_row["id"], _entry, version=before[_row["id"]])


def _config_identities(raw_config: dict) -> dict[str, list[TableIdentity]]:
    """The config's tables by every name a join-pattern view may use for one (its name and SQL
    name), each with its identity."""
    from provisa.compiler.naming import apply_sql_name
    from provisa.mv.models import TableIdentity

    out: dict[str, list[TableIdentity]] = {}
    for tbl in raw_config.get("tables", []):
        name = tbl.get("table") or tbl.get("table_name")
        if not name or tbl.get("view_sql"):
            continue
        identity = TableIdentity(tbl["source_id"], tbl.get("schema") or tbl["schema_name"], name)
        for spelled in {name, apply_sql_name(name)}:
            out.setdefault(spelled, []).append(identity)
    return out


def _bind_join_inputs(
    view_id: str, names: list[str], identities: dict[str, list[TableIdentity]]
) -> list[TableIdentity]:
    """A join-pattern view's inputs, bound when it is declared (REQ-939): each table it joins is
    the one config table of that name. A name no table, or more than one, answers to is refused,
    naming the view — it would not say which table the view reads. A name may be written
    qualified, ``source_id/schema.table`` (as an export of the view writes it), to say which."""
    known = {i for found in identities.values() for i in found}
    bound = []
    for name in names:
        if "/" in name:
            source_id, _, rest = name.partition("/")
            schema, _, table = rest.partition(".")
            found = [
                i
                for i in known
                if (i.source_id, i.schema_name, i.table_name) == (source_id, schema, table)
            ]
        else:
            found = identities.get(name, [])
        if len(found) != 1:
            why = (
                "no table has that name"
                if not found
                else "more than one table has that name ("
                + ", ".join(sorted(i.label for i in found))
                + ")"
            )
            raise ValueError(f"materialized view {view_id!r} joins {name!r}: {why}")
        bound.append(found[0])
    return bound


def _joined_names(listed: list[str], jp: Any) -> list[str]:
    """The tables a join-pattern view reads: those it lists, then any its pattern joins that the
    list leaves out (a listed name may be qualified, ``source_id/schema.table``)."""
    if jp is None:
        return list(listed)
    bare = {name.partition("/")[2].partition(".")[2] if "/" in name else name for name in listed}
    joined = [jp.left_table, jp.right_table] + ([jp.via_table] if jp.via_table else [])
    return list(listed) + [t for t in joined if t not in bare]


def _load_mv_and_views_config(
    raw_config: dict,
) -> list[MVDefinition]:  # REQ-086, REQ-133, REQ-135, REQ-158, REQ-159, REQ-160
    """Load materialized_views, views, and auto-MV cross-source relationships into state.

    Returns the views it registered: the caller checks each reads only inputs the engine can
    read whole (provisa/mv/readable_inputs.py) once the registry they are checked against is
    loaded, and fails the load on one that does not."""
    from provisa.api.app import state
    from provisa.mv.models import MVDefinition, JoinPattern, SDLConfig

    loaded: list[MVDefinition] = []
    identities = _config_identities(raw_config)

    # REQ-1443/description pull-forward: base-table column descriptions, keyed by table name, as
    # declared BEFORE this function appends any MV/view-derived table entries — a pass-through MV
    # column with no explicit description inherits its base column's description from here rather
    # than shipping undocumented.
    _base_table_columns: dict[str, dict] = {}
    for _t in raw_config.get("tables", []):
        _tname = _t.get("table") or _t.get("table_name")
        if _tname:
            _base_table_columns[_tname] = {
                c["name"]: c["description"]
                for c in _t.get("columns", [])
                if isinstance(c, dict) and c.get("description")
            }

    def _pull_forward_descriptions(columns: list[dict], candidate_tables: list[str]) -> None:
        for col in columns:
            if not isinstance(col, dict) or col.get("description"):
                continue
            name = col.get("name")
            for tname in candidate_tables:
                desc = _base_table_columns.get(tname, {}).get(name)
                if desc:
                    col["description"] = desc
                    break

    mv_configs = raw_config.get("materialized_views", [])
    for mvc in mv_configs:
        jp = None
        if "join_pattern" in mvc:
            jp_cfg = mvc["join_pattern"]
            jp = JoinPattern(
                left_table=jp_cfg["left_table"],
                left_column=jp_cfg["left_column"],
                right_table=jp_cfg["right_table"],
                right_column=jp_cfg["right_column"],
                join_type=jp_cfg.get("join_type", "left"),
                # REQ-1586: an explicitly declared MV may cover a junction hop as well
                via_table=jp_cfg.get("via_table"),
                via_left_column=jp_cfg.get("via_left_column"),
                via_right_column=jp_cfg.get("via_right_column"),
                via_type_column=jp_cfg.get("via_type_column"),
                via_type_value=jp_cfg.get("via_type_value"),
            )
        sdl_cfg = None
        if "sdl_config" in mvc:
            sc = mvc["sdl_config"]
            sdl_columns = sc.get("columns") or []
            _candidate_tables = [jp.left_table, jp.right_table] if jp else []
            if jp and jp.via_table:
                _candidate_tables.append(jp.via_table)
            for _st in mvc.get("source_tables", []):
                if _st not in _candidate_tables:
                    _candidate_tables.append(_st)
            _pull_forward_descriptions(sdl_columns, _candidate_tables)
            sdl_cfg = SDLConfig(
                domain_id=sc["domain_id"],
                columns=sdl_columns,
            )
        # Default the target to the store the ACTIVE engine materializes into (DuckDB → mat_store,
        # not postgresql); an explicit config value still wins.
        _def_cat, _def_schema = state.federation_engine.materialize_store_target(
            state.active_org_id
        )
        # A view with SQL names its inputs in it; a join-pattern view's are bound here — the
        # tables it lists and any its pattern joins that the list leaves out.
        inputs = (
            []
            if mvc.get("sql")
            else _bind_join_inputs(
                mvc["id"], _joined_names(mvc.get("source_tables", []), jp), identities
            )
        )
        mv = MVDefinition(
            id=mvc["id"],
            source_tables=(
                [i.table_name for i in inputs] if inputs else mvc.get("source_tables", [])
            ),
            inputs=inputs,
            target_catalog=mvc.get("target_catalog", _def_cat),
            target_schema=mvc.get("target_schema", _def_schema),
            target_catalog_qualified=state.federation_engine.engine.catalog_qualified,
            target_table=mvc.get("target_table"),
            refresh_interval=mvc.get("refresh_interval", 300),
            enabled=mvc.get("enabled", True),
            join_pattern=jp,
            sql=mvc.get("sql"),
            semantic_sql=mvc.get("sql"),  # REQ-1921/1922
            region=mvc.get("region"),  # REQ-1921
            expose_in_sdl=mvc.get("expose_in_sdl", False),
            sdl_config=sdl_cfg,
            preprocess=mvc.get("preprocess"),  # REQ-957 (purity-checked at boot compile)
        )
        state.mv_registry.register(mv)
        loaded.append(mv)

        # REQ-086: Expose MV as queryable table in schema. Source catalog/schema mirror the MV's
        # resolved target (engine store), not a hardcoded postgresql.
        if mv.expose_in_sdl and sdl_cfg:
            mv_table = {
                "source_id": mvc.get("target_catalog", _def_cat),
                "domain_id": sdl_cfg.domain_id,
                "schema": mvc.get("target_schema", _def_schema),
                "table": mv.target_table,
                "columns": sdl_cfg.columns or [],
            }
            raw_config.setdefault("tables", []).append(mv_table)

    # A ``views:`` block was turned into table entries where the config was read
    # (core/config_loader.py views_as_tables): those are stored by the load and registered by the
    # schema build like every view, so nothing of it is left to do here.

    # Auto-generate MVs from cross-source relationships with materialize=true
    _table_source_map: dict[str, str] = {}
    for tbl_cfg in raw_config.get("tables", []):
        tbl_name = tbl_cfg.get("table") or tbl_cfg.get("table_name")
        if tbl_name and "source_id" in tbl_cfg:
            _table_source_map[tbl_name] = tbl_cfg["source_id"]

    for rel_cfg in raw_config.get("relationships", []):
        if not rel_cfg.get("materialize", False):
            continue

        src_table = rel_cfg["source_table_id"]
        tgt_table = rel_cfg["target_table_id"]
        src_source = _table_source_map.get(src_table)
        tgt_source = _table_source_map.get(tgt_table)
        if not src_source or not tgt_source:
            continue

        # REQ-1586: a junction-backed edge is a two-hop traversal, so the associative table
        # is a third leg of the join and its source counts when deciding whether the edge
        # crosses sources at all. A junction sitting in a different source from the tables it
        # links is exactly the case worth materializing even when those two tables agree.
        via_table = rel_cfg.get("via_table")
        if via_table:
            via_source = _table_source_map.get(via_table)
            if not via_source:
                raise ValueError(
                    f"Relationship {rel_cfg['id']!r} declares materialize: true through "
                    f"junction table {via_table!r}, which is not a registered table"
                )
            legs = {src_source, tgt_source, via_source}
        else:
            via_source = None
            legs = {src_source, tgt_source}

        if len(legs) > 1:
            mv_id = f"auto-mv-{rel_cfg['id']}"
            if state.mv_registry.get(mv_id) is not None:
                continue

            jp = JoinPattern(
                left_table=src_table,
                left_column=rel_cfg["source_column"],
                right_table=tgt_table,
                right_column=rel_cfg["target_column"],
                join_type="left",
                via_table=via_table,
                via_left_column=rel_cfg.get("via_source_column"),
                via_right_column=rel_cfg.get("via_target_column"),
                via_type_column=rel_cfg.get("via_type_column"),
                via_type_value=rel_cfg.get("via_type_value"),
            )
            source_tables = [src_table, tgt_table]
            if via_table:
                source_tables.insert(1, via_table)
            # The store the ACTIVE engine materializes into — never a hardcoded catalog
            # (Trino → provisa_admin, DuckDB → mat_store).
            _rel_cat, _rel_schema = state.federation_engine.materialize_store_target(
                state.active_org_id
            )
            mv = MVDefinition(
                id=mv_id,
                source_tables=source_tables,
                inputs=_bind_join_inputs(mv_id, source_tables, identities),
                target_catalog=_rel_cat,
                target_schema=_rel_schema,
                target_catalog_qualified=state.federation_engine.engine.catalog_qualified,
                refresh_interval=rel_cfg.get("refresh_interval", 300),
                enabled=True,
                join_pattern=jp,
            )
            state.mv_registry.register(mv)
            loaded.append(mv)
            if via_table:
                logging.getLogger(__name__).info(
                    "Auto-materialized cross-source junction relationship %s (%s.%s → %s.%s → %s.%s)",
                    rel_cfg["id"],
                    src_source,
                    src_table,
                    via_source,
                    via_table,
                    tgt_source,
                    tgt_table,
                )
            else:
                logging.getLogger(__name__).info(
                    "Auto-materialized cross-source relationship %s (%s.%s → %s.%s)",
                    rel_cfg["id"],
                    src_source,
                    src_table,
                    tgt_source,
                    tgt_table,
                )

    return loaded


async def _init_ingest_engines() -> None:
    """Phase AS: Initialize ingest engines and DDL for ingest sources."""
    from provisa.api.app import state

    assert state.model_db is not None
    # Best-effort: ingest-source setup failing must not abort whole-server startup.
    with tolerate_startup_failure("ingest source init", exc_info=True):
        from provisa.ingest.engine import get_engine as _get_ingest_engine
        from provisa.ingest.ddl import generate_create_table as _gen_ddl
        from provisa.core.secrets import resolve_secrets as _resolve_secrets

        async with state.model_db.acquire() as _pg_conn:
            _ingest_sources = [
                dict(_r._mapping)
                for _r in (
                    await _pg_conn.execute_core(
                        select(
                            _sources_t.c.id,
                            _sources_t.c.host,
                            _sources_t.c.port,
                            _sources_t.c.database,
                            _sources_t.c.username,
                            _sources_t.c.dialect,
                        ).where(_sources_t.c.type == "ingest")
                    )
                ).fetchall()
            ]
        # REQ-1745: an ingest source (NO_CONNECTION_TYPES in the Sources form — REQ-1739
        # deliberately gives it no host/port/database fields, "since a checker's target lives on
        # the Table") has nothing of its own to connect with. It previously defaulted to the
        # literal localhost:5432 with an empty database/username — wrong on any deployment whose
        # control-plane postgres isn't on the machine-default port (the e2e harness's is docker-
        # assigned and ephemeral; REAL prod deployments dial a managed Cloud SQL host, never
        # localhost), so a UI-registered ingest source silently wrote rows nowhere reachable. The
        # only sensible default for "no connection configured" is the SAME tenant database
        # Provisa itself is already connected to (REQ-2014: PostgreSQL): read off state.model_db's
        # own engine URL and open a SEPARATE pool with it (ingest write traffic gets its own pool,
        # isolated from the admin-plane one).
        _tenant_url = state.model_db.engine.url
        for _isrc in _ingest_sources:
            _sid = _isrc["id"]
            if _isrc["host"]:
                _pw = _resolve_secrets("")
                _eng = _get_ingest_engine(
                    source_id=_sid,
                    dialect=_isrc["dialect"] or "postgresql",
                    # The row holds what was written: a reference is resolved here, at its use.
                    host=_resolve_secrets(_isrc["host"]),
                    port=_isrc["port"] or 5432,
                    database=_resolve_secrets(_isrc["database"] or ""),
                    username=_resolve_secrets(_isrc["username"] or ""),
                    password=_pw or "",
                    # An ingest source row carries no PgBouncer setting (the sources table has no
                    # such column; SourceConfig.use_pgbouncer is config-only), so it is a direct
                    # connection — the same default SourceConfig.use_pgbouncer has.
                    use_pgbouncer=False,
                )
            else:
                # REQ-1730: state.model_db.acquire() scopes every control-plane connection to the
                # org's schema via a per-acquire `SET search_path` (core/database.py's
                # Database.acquire) — this raw engine has no such wrapper, so without an explicit
                # search_path its DDL/INSERT land wherever the role's own default resolves
                # (typically "public"), not the org schema `register_table` already stamped onto
                # this table's `registered_tables.schema_name` (schema_mutation_ops.py): rows landed
                # in "public", the compiled query asked provisa_admin.org_<id> for them, found the
                # (empty) table, "No results."
                from provisa.core.database import pg_uses_pgbouncer as _pg_uses_pgbouncer
                from provisa.core.environments import active_org_schema

                from provisa.ingest.engine import get_tenant_engine

                # The tenant plane's URL as it stands: the embedded plane is a unix socket named in
                # its query, which a host/port rebuild of it would lose.
                _eng = get_tenant_engine(
                    _sid,
                    _tenant_url.render_as_string(hide_password=False),
                    active_org_schema(state.org_id, ""),
                    # Same database as the tenant control plane, so the same PgBouncer path.
                    use_pgbouncer=_pg_uses_pgbouncer(state.model_db.engine),
                )
            state.ingest_engines[_sid] = _eng
            async with state.model_db.acquire() as _pg_conn:
                _itables = [
                    dict(_r._mapping)
                    for _r in (
                        await _pg_conn.execute_core(
                            select(
                                _registered_tables_t.c.table_name,
                                _table_columns_t.c.column_name,
                                _table_columns_t.c.path,
                                _table_columns_t.c.data_type,
                            )
                            .select_from(
                                _registered_tables_t.join(
                                    _table_columns_t,
                                    _table_columns_t.c.table_id == _registered_tables_t.c.id,
                                )
                            )
                            .where(_registered_tables_t.c.source_id == _sid)
                            .order_by(_registered_tables_t.c.table_name, _table_columns_t.c.id)
                        )
                    ).fetchall()
                ]
            # The backing table is created under the registered table_name, the same name the
            # compiler publishes and reads it by: an underscore before a digit survives the GraphQL
            # field-name round trip the SQL name is derived from (naming._to_pascal_case).
            _tbl_map: dict[str, list[dict]] = {}
            for _row in _itables:
                _tn = _row["table_name"] or ""
                _tbl_map.setdefault(_tn, []).append(
                    {
                        "column_name": _row["column_name"],
                        "path": _row["path"],
                        "data_type": _row["data_type"],
                    }
                )
            state.ingest_tables[_sid] = _tbl_map
            for _tn, _cols in _tbl_map.items():
                _ddl = _gen_ddl(_tn, _cols)
                with tolerate_startup_failure(f"ingest DDL for {_sid}.{_tn}"):
                    with _eng.begin() as _conn:
                        _conn.execute(__import__("sqlalchemy").text(_ddl))


def _graphql_remote_field_name(table_name: str) -> str:
    """The remote-schema field name a landed table's physical name derives to (REQ-1685):
    ``<domain>__<snake_words>`` is the remote field the landed table was named for by
    apply_sql_name, so it is the words past the domain prefix in the camel-case convention."""
    return apply_convention(table_name.split("__", 1)[-1], "apollo_graphql")


def _build_graphql_remote_table(tr: dict, col_rows: list[dict], source_id: str) -> dict:
    """One landed table's registration entry for ``state.graphql_remote_sources`` (REQ-1685), from
    its ``registered_tables`` row and its ``table_columns`` rows. A ``graphql_arg`` column is a
    call argument, not a selected field, so it is split into ``required_args`` (the remote schema
    requires it) or ``optional_args`` instead of ``columns`` (REQ-1986). Malformed ``object_fields`` JSON is dropped rather than raised — the column still
    registers without its object-field shape rather than losing the whole table over one bad row.
    """
    columns: list[dict] = []
    required_args: list[dict] = []
    optional_args: list[dict] = []
    for cr in col_rows:
        if cr["native_filter_type"] == "graphql_arg":
            (required_args if cr["native_filter_required"] else optional_args).append(
                {"name": cr["column_name"], "gql_type": "String", "provisa_type": "text"}
            )
            continue
        col_dict: dict = {"name": cr["column_name"], "type": cr["data_type"] or "text"}
        if cr["gql_selection"]:
            col_dict["gql_selection"] = cr["gql_selection"]
        if cr["gql_object_type"]:
            # #245: what the column points at, as recorded at registration.
            col_dict["gql_object_type"] = cr["gql_object_type"]
            col_dict["gql_is_list"] = cr["gql_is_list"]
        raw_of = cr["object_fields"]
        if raw_of:
            # Malformed optional object-field metadata is skipped; any other error is a real
            # bug and must propagate.
            try:
                col_dict["gql_object_fields"] = (
                    json.loads(raw_of) if isinstance(raw_of, str) else raw_of
                )
            except json.JSONDecodeError:
                pass
        columns.append(col_dict)
    tname = tr["table_name"]
    return {
        "name": tname,
        "sql_name": tname,
        "field_name": _graphql_remote_field_name(tname),
        "source_id": source_id,
        "columns": columns,
        "domain_id": tr["domain_id"] or "",
        "description": tr["description"],
        "required_args": required_args,
        "optional_args": optional_args,
    }


async def _graphql_remote_auth(state, src: dict) -> dict | None:
    """Rebuild a graphql_remote source's auth from its row: the scheme recorded in
    ``federation_hints`` at registration (graphql_remote_router._persist_source) and the
    credential its ``password_ref`` names, read from the org's vault (REQ-1695). None for a
    source registered with no auth."""
    from provisa.core import secrets_store
    from provisa.core.secrets import resolve_secrets

    auth_type = (src["federation_hints"] or {}).get("auth_type")
    if not auth_type:
        return None
    ref = src["password_ref"] or ""
    if "${secret:" in ref and secrets_store.bound_org_id() != state.active_org_id:
        async with secrets_store.bound(state.admin_db, state.active_org_id):
            secret = resolve_secrets(ref)
    else:
        secret = resolve_secrets(ref)
    if auth_type == "bearer":
        return {"type": "bearer", "token": secret}
    if auth_type == "basic":
        return {"type": "basic", "username": src["username"], "password": secret}
    if auth_type == "header":
        header = (src["federation_hints"] or {}).get("auth_header")
        if not header:
            raise ValueError(
                f"graphql_remote source {src['id']!r}: auth_type 'header' names no auth_header"
            )
        return {"type": "header", "header": header, "token": secret}
    raise ValueError(f"graphql_remote source {src['id']!r}: unknown auth_type {auth_type!r}")


def _apply_brand_table_spec(table: dict, brand, namespace: str) -> bool:
    """Give a branded source's registered table the way it is read (REQ-1923): its root field,
    row path, required arguments and page arguments come from the brand's shipped schema, which
    is where they were taken from when the table was registered. False when that schema no
    longer offers the table."""
    from provisa.graphql_remote.brands import table_spec

    spec = table_spec(brand, namespace, table["sql_name"])
    if spec is None:
        return False
    for key in (
        "name",
        "field_name",
        "gql_type_name",
        "required_args",
        "optional_args",
        "pagination",
        "rows_path",
    ):
        if key in spec:
            table[key] = spec[key]
    return True


def _lacks_cursor_type(table: dict) -> bool:
    """A connection table whose stored page arguments predate ``cursor_type``."""
    return bool(table.get("rows_path")) and not (table.get("pagination") or {}).get("cursor_type")


def _give_cursor_types(tables: list[dict], schema: dict) -> None:
    """Fill ``pagination.cursor_type`` of each connection table lacking it from ``schema``."""
    from provisa.graphql_remote.mapper import cursor_type_in_schema

    for table in tables:
        if _lacks_cursor_type(table):
            table["pagination"] = {
                **(table.get("pagination") or {}),
                "cursor_type": cursor_type_in_schema(
                    schema, table["field_name"], table["rows_path"]
                ),
            }


async def _load_graphql_remote_sources_from_db() -> None:
    """Load persisted graphql_remote sources from DB into state.graphql_remote_sources."""
    from provisa.api.app import state
    from provisa.core.secrets import resolve_secrets
    from provisa.graphql_remote.brands import NAMESPACE_HINT, brand_of

    if state.model_db is None:
        log.warning("[GQL REMOTE] model_db is None — skipping DB load")
        return
    # Best-effort: a DB/spec failure here must not abort startup — the server
    # comes up without the graphql_remote sources and logs why.
    held = state.graphql_remote_sources
    with tolerate_startup_failure("graphql_remote sources from DB", exc_info=True):
        made: list[tuple[str, dict]] = []
        async with state.model_db.acquire() as _conn:
            # REQ-1914: the versions read before and after the rows: a registration is held at the
            # version its rows are of, and one that moved while they were read is left to the
            # build its change starts.
            before = await source_version.read_on(_conn)
            src_rows = [
                dict(_r._mapping)
                for _r in (
                    await _conn.execute_core(
                        select(
                            _sources_t.c.id,
                            _sources_t.c.path,
                            _sources_t.c.username,
                            _sources_t.c.password_ref,
                            _sources_t.c.federation_hints,
                            _sources_t.c.brand_setup,  # REQ-1923
                            _sources_t.c.mapping,
                        ).where(_sources_t.c.type == "graphql_remote")
                    )
                ).fetchall()
            ]
            for src in src_rows:
                source_id = src["id"]
                # A config-declared path may be a secret reference (${env:...}); the loader posts
                # to the resolved endpoint (REQ-1685).
                url = resolve_secrets(src["path"] or "")
                hints = src["federation_hints"] or {}
                brand = brand_of(hints)
                if source_id not in before:
                    continue  # not in service (retired, withdrawn): it holds no registration
                # A plain source's entry is kept up to date in this process as its tables are
                # registered (admin/_graphql_table_registration.remember_table), and holds the
                # schema read from its endpoint; it is loaded here only when this process never
                # saw it, or its connection has moved since it was made (REQ-1914). A branded
                # source's entry is rebuilt from the registry every time: how its tables are read
                # comes from the brand's shipped schema (REQ-1923).
                if (
                    brand is None
                    and source_id in held
                    and held.version(source_id) == before[source_id]
                ):
                    continue
                # How each table a plain source registered one at a time is read, as stored
                # with the source when it was registered (REQ-308).
                specs = (src["mapping"] or {}).get("tables") or {}
                tbl_rows = [
                    dict(_r._mapping)
                    for _r in (
                        await _conn.execute_core(
                            select(
                                _registered_tables_t.c.id,
                                _registered_tables_t.c.table_name,
                                _registered_tables_t.c.domain_id,
                                _registered_tables_t.c.description,
                                _registered_tables_t.c.arguments,  # REQ-2061
                            ).where(
                                _registered_tables_t.c.source_id == source_id,
                                _registered_tables_t.c.schema_name == "graphql",
                            )
                        )
                    ).fetchall()
                ]
                namespace = hints.get(NAMESPACE_HINT, "")
                tables: list[dict] = []
                for tr in tbl_rows:
                    col_rows = [
                        dict(_r._mapping)
                        for _r in (
                            await _conn.execute_core(
                                select(
                                    _table_columns_t.c.column_name,
                                    _table_columns_t.c.data_type,
                                    _table_columns_t.c.object_fields,
                                    _table_columns_t.c.native_filter_type,
                                    _table_columns_t.c.native_filter_required,
                                    _table_columns_t.c.gql_selection,
                                    _table_columns_t.c.gql_object_type,
                                    _table_columns_t.c.gql_is_list,
                                ).where(
                                    _table_columns_t.c.table_id == tr["id"],
                                    # REQ-2248: a column taken out of the model is not read.
                                    _table_columns_t.c.retired.is_(False),
                                )
                            )
                        ).fetchall()
                    ]
                    table = _build_graphql_remote_table(tr, col_rows, source_id)
                    # A table with no stored spec is a root field of its own name, as a model
                    # written by hand declares it; one with a spec is read as the spec says.
                    table.update(specs.get(tr["table_name"]) or {})
                    if brand is not None and not _apply_brand_table_spec(table, brand, namespace):
                        log.error(
                            "[GQL REMOTE] %s source %s: registered table %s is not in the "
                            "shipped schema and cannot be read",
                            brand.label,
                            source_id,
                            tr["table_name"],
                        )
                        continue
                    # REQ-2061: the table's fixed arguments, each one its root field takes.
                    table["arguments"] = dict(tr["arguments"] or {})
                    taken = {
                        a["name"]
                        for a in [*table.get("required_args", []), *table.get("optional_args", [])]
                    }
                    unknown = sorted(set(table["arguments"]) - taken)
                    if unknown:
                        log.error(
                            "[GQL REMOTE] source %s: table %s fixes argument(s) %s its root field "
                            "%r does not take, and cannot be read",
                            source_id,
                            tr["table_name"],
                            ", ".join(unknown),
                            table.get("field_name") or table.get("name"),
                        )
                        continue
                    tables.append(table)
                schema = None
                if brand is None and any(_lacks_cursor_type(t) for t in tables):
                    # Tables registered before ``pagination.cursor_type`` existed: it is the
                    # `after` type the source's own schema states for their field.
                    from provisa.graphql_remote.introspect import introspect_schema

                    schema = await introspect_schema(url, await _graphql_remote_auth(state, src))
                    _give_cursor_types(tables, schema)
                entry = {
                    **({"schema": schema} if schema is not None else {}),
                    "source_id": source_id,
                    "url": url,
                    "namespace": namespace,
                    "domain_id": tables[0]["domain_id"] if tables else "",
                    "auth": await _graphql_remote_auth(state, src),
                    "cache_ttl": 300,
                    "tables": tables,
                    "functions": [],
                    "relationships": [],
                    **(
                        {
                            "brand": brand.id,
                            "setup": dict(src["brand_setup"]),
                            "error_policy": brand.error_policy,
                        }
                        if brand is not None
                        else {}
                    ),
                }
                made.append((source_id, entry))
            after = await source_version.read_on(_conn)
        for source_id, entry in made:
            if after[source_id] != before[source_id]:
                continue
            held.hold(source_id, entry, version=before[source_id])
            log.warning(
                "[GQL REMOTE] Loaded source %s from DB (%d tables)",
                source_id,
                len(entry["tables"]),
            )


async def _load_grpc_remote_sources_from_db() -> None:  # REQ-1730
    """Rebuild ``state.grpc_remote_sources`` for every persisted grpc_remote source.

    Unlike graphql_remote's reload (``_load_graphql_remote_sources_from_db`` above), a live
    reconstruction here needs more than a stateless URL: it must recompile the proto stubs and
    reopen a gRPC channel, since ``state.grpc_remote_sources`` — built only by
    ``grpc_remote_router.register_grpc_remote_source`` — is pure in-process state that a process
    which never itself handled that POST (a fresh worker, a restart, or another engine's own
    backend under REQ-1730's DuckDB->Trino swap harness) starts with empty. Without this, a query
    against an already-registered grpc_remote table on such a process silently finds no
    registration to read from — verified live: the query hangs waiting on results that never land,
    with no error surfaced anywhere.

    Builds each registration as the original POST did (``grpc_remote_router.grpc_remote_entry``)
    and stores nothing: the rows it is read from are the store's. ``proto_path``/``namespace``/
    ``tls``/``import_paths``/``cache_ttl`` are read back from ``sources.path`` and
    ``sources.federation_hints`` (written by the original registration); ``auth_config``,
    ``method_overrides``, and ``relationships`` are not persisted and are not reconstructed here.

    REQ-1914: each is held at the version of its source's connection it was made from, and made
    again on every build once that version moves: on every worker, the one that saved the change
    among them."""
    from provisa.api.app import state

    if state.model_db is None:
        log.warning("[GRPC REMOTE] model_db is None — skipping DB load")
        return
    with tolerate_startup_failure("grpc_remote sources from DB", exc_info=True):
        async with state.model_db.acquire() as _conn:
            # REQ-1914: the versions read before and after the rows, as the GraphQL loader reads
            # them: one that moved while they were read is left to the build its change starts.
            before = await source_version.read_on(_conn)
            src_rows = [
                dict(_r._mapping)
                for _r in (
                    await _conn.execute_core(
                        select(
                            _sources_t.c.id,
                            _sources_t.c.host,
                            _sources_t.c.path,
                            _sources_t.c.federation_hints,
                        ).where(_sources_t.c.type == "grpc_remote")
                    )
                ).fetchall()
            ]
            after = await source_version.read_on(_conn)
        src_rows = [src for src in src_rows if after.get(src["id"]) == before.get(src["id"])]
        held = state.grpc_remote_sources
        for src in src_rows:
            source_id = src["id"]
            if source_id not in before:
                continue  # not in service (retired, withdrawn): it holds no registration
            if source_id in held and held.version(source_id) == before[source_id]:
                continue  # made from its connection as it is now (REQ-1914)
            # The row holds what was written: a reference is resolved here, at its use.
            proto_path = resolve_secrets(src["path"] or "")
            server_address = resolve_secrets(src["host"] or "")
            if not proto_path or not server_address:
                continue  # a row from before this reload path existed — nothing to rebuild from
            hints = src["federation_hints"] or {}
            namespace = hints.get("namespace", "")
            tls = hints.get("tls") == "true"
            import_paths = [p for p in (hints.get("import_paths") or "").split(",") if p]
            cache_ttl = int(hints.get("cache_ttl") or 300)
            from provisa.api.admin import grpc_remote_router

            entry = await grpc_remote_router.grpc_remote_entry(
                source_id,
                proto_path,
                server_address,
                namespace=namespace,
                domain_id="",
                import_paths=import_paths,
                tls=tls,
                auth_config=None,
                cache_ttl=cache_ttl,
            )
            held.hold(source_id, entry, version=before[source_id])
            log.warning("[GRPC REMOTE] Loaded source %s from DB", source_id)


async def _load_masking_rules(  # REQ-040, REQ-263, REQ-1677
    conn: Any,
    col_types_converted: dict[int, list[ColumnMetadata]],
    roles: list[dict],
    role_chains: dict[str, list[str]] | None = None,
    tables: "Iterable[dict]" = (),
) -> None:
    """Load masking rules from table_columns and publish them as state.masking_rules.
    ``tables``: the build's, whose views' times read from a masked column are masked with it.

    REQ-2059: each role reads a column through the first entry of its mask list the role holds
    (its chain, REQ-1677: the role and its ancestors); an entry with no mask, or none held, leaves
    it unmasked.

    REQ-1914: the new set is built aside and published in ONE assignment at the end. Every
    worker now rebuilds on every model change, with requests running on their own threads
    meanwhile; a set cleared first and refilled here would answer those requests unmasked.
    """
    from provisa.api.app import state
    from provisa.core.env_classes import TEST_FAKE
    from provisa.security.masking import (
        MaskingRule,
        MaskType,
        reader_masks,
        rule_of,
        validate_masking_rule,
    )

    chains = role_chains if role_chains is not None else {r["id"]: [r["id"]] for r in roles}
    rules: dict[Any, dict[str, Any]] = {}
    masked: list[tuple[int, str, list[dict], str]] = []
    # REQ-1942: a fake is the column's own declaration, never a role mask, and it is read only in
    # a Test (fake) environment -- there by every role, whatever the column's masks; prod and
    # every other mode never fake.
    runtime = state._active_runtime()
    faking = runtime.data_mode == TEST_FAKE
    runtime.data_refusal = None
    if faking:
        from provisa.core.env_data import sensitive_refusal, uncovered_sensitive
        from provisa.core.environments import org_schema
        from provisa.core.request_context import require_current_org

        uncovered = await uncovered_sensitive(conn, org_schema(require_current_org(), runtime.env))
        if uncovered:
            runtime.data_refusal = sensitive_refusal(runtime.env, uncovered)
    from sqlalchemy import Text
    from sqlalchemy import cast as sa_cast

    condition = sa_cast(_table_columns_t.c.masks, Text) != "[]"
    if faking:
        condition = condition | _table_columns_t.c.fake.is_not(None)

    masking_rows = [
        dict(_r._mapping)
        for _r in (
            await conn.execute_core(
                select(
                    _table_columns_t.c.table_id,
                    _table_columns_t.c.column_name,
                    _table_columns_t.c.masks,
                    _table_columns_t.c.fake,  # REQ-1494
                    _table_columns_t.c.fake_stable,
                    _table_columns_t.c.fake_stable_version,
                ).where(condition)
            )
        ).fetchall()
    ]
    for mrow in masking_rows:
        if faking and mrow["fake"] is not None:
            fake_rule = MaskingRule(
                mask_type=MaskType.fake,
                fake=mrow["fake"],
                fake_stable=bool(mrow["fake_stable"]),
                fake_stable_version=mrow["fake_stable_version"],
            )
            data_type = next(
                (
                    cm.data_type
                    for cm in col_types_converted.get(mrow["table_id"], [])
                    if cm.column_name == mrow["column_name"]
                ),
                None,
            )
            if data_type is None:
                raise RuntimeError(
                    f"table {mrow['table_id']} column {mrow['column_name']!r} declares a fake "
                    "but is not among the table's columns"
                )
            for role in roles:
                rules.setdefault((mrow["table_id"], role["id"]), {})[mrow["column_name"]] = (
                    fake_rule,
                    data_type,
                )
            continue
        masks = list(mrow["masks"] or [])
        if not masks:
            continue
        table_id = mrow["table_id"]
        col_name = mrow["column_name"]
        col_metas = col_types_converted.get(table_id, [])
        data_type = "varchar"
        for cm in col_metas:
            if cm.column_name == col_name:
                data_type = cm.data_type
                break
        for entry in masks:
            if entry["mask"] is not None:
                validate_masking_rule(rule_of(entry["mask"]), col_name, data_type)
        masked.append((table_id, col_name, masks, data_type))
    masked = await _with_synthetic_masks(conn, masked, col_types_converted, rules)
    masked = await _with_ruled_masks(conn, masked, state.ruled_columns, col_types_converted, rules)
    from provisa.mv.bitemporal_inherit import read_time_masks

    faked = {(table_id, column) for (table_id, _role), cols in rules.items() for column in cols}
    masked = [*masked, *read_time_masks(masked, faked, tables)]
    for role in roles:
        for key, cols in reader_masks(masked, role["id"], chains[role["id"]]).items():
            rules.setdefault(key, {}).update(cols)
    # The meta-roles requests are acting as keep their masks through the rebuild: they are
    # published here, in the same assignment as their members'.
    state.masked_columns = masked
    # REQ-2281 GOVERNANCE: an entity link table's raw values masked as their input columns are.
    from provisa.entities.governance import with_link_masks

    state.masking_rules = with_link_masks(
        with_meta_masks(state, rules, masked, chains), state.entity_link_inputs
    )


async def _with_ruled_masks(  # REQ-2278
    conn: Any,
    masked: list[tuple[int, str, list[dict], str]],
    ruled: dict[Any, Any],
    col_types_converted: dict[int, list[ColumnMetadata]],
    faked: dict[Any, dict[str, Any]],
) -> list[tuple[int, str, list[dict], str]]:
    """``masked`` with each table column a mask rule reaches (REQ-2278) carrying the rule's floor
    entries after its own: its own list decides first, and a reader it leaves unmasked reads the
    rule's mask (:func:`provisa.security.masking.resolve`). A column with no list of its own is
    added with the floor entries alone, a computed column (REQ-2378) by the type of its value. A
    column a Test (fake) environment fakes for every role (``faked``) is left as it is: no reader
    reads its real value."""
    from provisa.core.repositories.computed_column import computed_reads
    from provisa.security.column_rules import floor_entries

    floors = {
        (target[1], target[2]): entries
        for target, rules in ruled.items()
        if target[0] == "column" and (entries := floor_entries(rules))
    }
    if not floors:
        return masked
    everyone = {(table_id, column) for (table_id, _role), cols in faked.items() for column in cols}
    out = []
    for table_id, column, masks, data_type in masked:
        floor = floors.pop((table_id, column), None)
        if floor is not None and (table_id, column) not in everyone:
            masks = [*masks, *floor]
        out.append((table_id, column, masks, data_type))
    computed = await computed_reads(conn, {t for t, _ in floors if t in col_types_converted})
    for (table_id, column), floor in floors.items():
        if (table_id, column) in everyone:
            continue
        if (table_id, column) in computed:
            data_type = computed[(table_id, column)].data_type
            if data_type is None:
                # REQ-2142, a mask fails closed: no mask is known to fit a value whose type its
                # inputs do not tell, so it is masked completely, as text.
                floor, data_type = [{**entry, "mask": None} for entry in floor], "varchar"
            out.append((table_id, column, floor, data_type))
            continue
        data_type = next(
            (c.data_type for c in col_types_converted.get(table_id, []) if c.column_name == column),
            None,
        )
        if data_type is None:
            continue  # a rule reaches a column of a table this build does not serve
        out.append((table_id, column, floor, data_type))
    return out


async def _with_synthetic_masks(  # REQ-2180, REQ-1494
    conn: Any,
    masked: list[tuple[int, str, list[dict], str]],
    col_types_converted: dict[int, list[ColumnMetadata]],
    faked: dict[Any, dict[str, Any]],
) -> list[tuple[int, str, list[dict], str]]:
    """``masked`` with a role-wide fake mask on every column of every dataset of a product with
    a synthetic offer, for that offer's role (REQ-2180, AN OFFER'S DATA IS FULL, A SAMPLE VIEW, OR
    SYNTHETIC): the role reads each column through its declared fake (REQ-1494), computed by the
    serving engine at the read, or completely masked where the column declares none -- never a
    real value. A column a Test (fake) environment fakes for every role (``faked``) is left as it
    is: every role reads its fake already."""
    from provisa.core.repositories.data_product_offer import synthetic_readers
    from provisa.security.masking import synthetic_masks

    readers = await synthetic_readers(conn)
    if not readers:
        return masked
    rows = (
        await conn.execute_core(
            select(
                _table_columns_t.c.table_id,
                _table_columns_t.c.column_name,
                _table_columns_t.c.fake,
                _table_columns_t.c.fake_stable,
                _table_columns_t.c.fake_stable_version,
            ).where(_table_columns_t.c.table_id.in_(list(readers)))
        )
    ).fetchall()
    fakes = {
        (r.table_id, r.column_name): {
            "fake": r.fake,
            "fake_stable": bool(r.fake_stable),
            "fake_stable_version": r.fake_stable_version,
        }
        for r in rows
        if r.fake is not None
    }
    everyone = {(table_id, column) for (table_id, _role), cols in faked.items() for column in cols}
    own = {(t, c): (masks, dtype) for t, c, masks, dtype in masked}
    columns = {(t, c.column_name) for t in readers for c in col_types_converted.get(t, [])}
    out = [m for m in masked if (m[0], m[1]) not in columns]
    for table_id, roles in readers.items():
        for col in col_types_converted.get(table_id, []):
            key = (table_id, col.column_name)
            if key in everyone:
                continue
            masks, data_type = own.get(key, ([], col.data_type))
            out.append(
                (
                    table_id,
                    col.column_name,
                    synthetic_masks(masks, roles, data_type, fakes.get(key)),
                    data_type,
                )
            )
    return out


async def _load_kept(conn: Any) -> None:  # REQ-1942
    """The tables of this environment with kept mutations (Reversible), each with its change log's
    address -- the environment's schema on the control plane, which the engine reads as its
    ``provisa_admin`` catalog -- and its primary key, published on the runtime. Each log is given
    the columns the model now registers for its table that it does not hold yet (a column
    registered after its first kept write), so a read never misses one. Prod keeps none: its
    mutations change its own data."""
    from provisa.api.app import state
    from provisa.core.env_changes import conform, log_name, logged
    from provisa.core.environments import PROD, org_schema
    from provisa.core.request_context import require_current_org
    from provisa.pgwire.kept_mutations import log_types

    runtime = state._active_runtime()
    if runtime.env == PROD:
        runtime.kept = {}
        return
    schema = org_schema(require_current_org(), runtime.env)
    # The logs are the environment's state, kept where kept_mutations.keep writes them.
    if runtime.tenant_db is None:
        raise RuntimeError(f"environment {runtime.env!r} has no state store bound for its logs")
    async with runtime.tenant_db.acquire() as logs:
        tables = await logged(logs, schema)
        kept: dict[int, tuple[tuple[str, ...], list[str]]] = {}
        for table_id in sorted(tables):
            rows = (
                (
                    await conn.execute_core(
                        select(
                            _table_columns_t.c.column_name,
                            _table_columns_t.c.data_type,
                            _table_columns_t.c.is_primary_key,
                            _table_columns_t.c.native_type,
                            _table_columns_t.c.embedding,
                        )
                        .where(_table_columns_t.c.table_id == table_id)
                        .order_by(_table_columns_t.c.id)
                    )
                )
                .mappings()
                .fetchall()
            )
            key = [r["column_name"] for r in rows if r["is_primary_key"]]
            if not key:
                raise RuntimeError(
                    f"table {table_id} has kept mutations but no primary key to apply them by"
                )
            await conform(logs, schema, table_id, log_types(rows, runtime.tenant_db, state))
            kept[table_id] = (("provisa_admin", schema, log_name(table_id)), key)
    runtime.kept = kept


async def _check_fakes(conn: Any) -> None:  # REQ-1494
    """The model's fakes, checked together as a save checks them, so a model loaded from config
    holds no fake a save would refuse."""
    from sqlalchemy import or_

    faked = (
        await conn.execute_core(
            select(_table_columns_t.c.id)
            .where(
                or_(
                    _table_columns_t.c.fake.is_not(None),
                    _table_columns_t.c.fake_stable,
                    _table_columns_t.c.synthetic_rule.is_not(None),
                )
            )
            .limit(1)
        )
    ).fetchone()
    if faked is None:
        return
    from provisa.api.admin._fake_guard import check_model
    from provisa.api.admin.db_queries import fetch_relationships, fetch_tables

    check_model(await fetch_tables(conn), await fetch_relationships(conn))


def _json_dict(value: Any) -> dict:
    """A JSON object column as a dict; raw SQL returns it as its text (see :func:`_json_list`)."""
    if isinstance(value, str):
        return json.loads(value)
    return dict(value)


def _json_list(value: Any) -> list:
    """Coerce a JSON list-column to a Python list, tolerating raw-SQL string returns.

    ``conn.fetch`` executes raw ``text()`` SQL, which bypasses SQLAlchemy's JSON type and returns
    JSON columns as strings on SQLite/asyncpg. A JSON string must be ``json.loads``-ed, never
    ``list()``-ed: ``list('["admin"]')`` yields the CHARACTERS ``['[','"','a',...]``, which silently
    drops every role-restricted function/webhook from the generated schema (its ``visible_to`` no
    longer contains the role id). See the ``arguments`` handling this mirrors.
    """
    if value is None:
        return []
    if isinstance(value, str):
        return json.loads(value)
    return list(value)


@dataclass
class TrackedCommands:  # REQ-042
    """The commands a build reads from the model, before anything is published."""

    functions: list[dict]
    webhooks: list[dict]
    column_transforms: dict[str, dict]
    not_defined: list[dict]
    undefined: dict[str, Any]


async def read_tracked_commands(  # REQ-042, REQ-2222
    conn: Any, tables: list[dict]
) -> TrackedCommands:
    """The model's tracked functions and webhooks, on ``conn``, with the refusals a build makes of
    them. Publishes nothing: a dry run judges them on its own transaction. ``tables`` are the
    registered tables the build serves: a statement command's contract is derived against them
    (REQ-2001)."""
    fn_rows = [
        dict(_r._mapping)
        for _r in (
            await conn.execute_core(
                select(_tracked_functions_t).order_by(_tracked_functions_t.c.name)
            )
        ).fetchall()
    ]
    # REQ-209: only steward-approved webhooks are exposed and callable. A webhook is approved
    # when its most recent "webhook" creation_request is executed (editing enqueues a fresh
    # pending request, which resets approval). Tracked in creation_requests — no column on
    # tracked_webhooks.
    wh_rows = await conn.fetch(
        """
        SELECT w.* FROM tracked_webhooks w
        WHERE (
            SELECT c.status FROM creation_requests c
            WHERE c.request_type = 'webhook' AND c.payload->>'name' = w.name
            ORDER BY c.id DESC LIMIT 1
        ) = 'executed'
        ORDER BY w.name
        """
    )
    tracked_functions = [
        {
            **dict(r),
            "arguments": _json_list(r["arguments"]),
            "visible_to": _json_list(r["visible_to"]),
            "language_bindings": _json_dict(r["language_bindings"]),  # REQ-2168
            "hints": _json_dict(r["hints"]),  # REQ-2478
            # REQ-858: None for a command that declares no freshness contract.
            "freshness_contract": (
                None if r["freshness_contract"] is None else _json_dict(r["freshness_contract"])
            ),
        }
        for r in fn_rows
    ]
    # REQ-2168: the commands Provisa ships (the APOC set), beside the registered ones. REQ-1008
    # (amended 2026-12-02): each granted as its org's override row says, else as shipped; an
    # override row is a grant, never a command of its own.
    from provisa.core import builtin_commands as _builtins

    grants = _builtins.grants_of(tracked_functions)
    tracked_functions = [
        *_builtins.effective(grants),
        *(f for f in tracked_functions if f["impl_kind"] != _builtins.SYSTEM_GRANT),
    ]
    # REQ-1942: the commands backed by a source bound to a synthetic store are not defined in a Test
    # (synthetic) environment -- omitted here, the one place every surface's commands come from,
    # and kept by name so a call to one is refused saying why (action_exec.invoke_command).
    from provisa.synthetic.env_model import undefined_commands

    undefined = await undefined_commands(conn)
    not_defined = [f for f in tracked_functions if f["name"] in undefined]
    tracked_functions = [f for f in tracked_functions if f["name"] not in undefined]
    # REQ-2131: a column transform is applied in a projection, never called on its own: it is kept
    # apart, so no surface offers it as a command.
    from provisa.codesource.columns import COLUMN_TRANSFORM

    column_transforms = {
        f["name"]: {**f, "output_columns": _json_list(f["output_columns"])}
        for f in tracked_functions
        if f["impl_kind"] == COLUMN_TRANSFORM
    }
    tracked_functions = [f for f in tracked_functions if f["impl_kind"] != COLUMN_TRANSFORM]
    # REQ-2478: an agent is a command, and saving one is all the registering there is.
    from provisa.agents.as_command import command_of
    from provisa.core.repositories import agent as _agent_repo

    # Whether one is deterministic follows from the commands its plan calls (REQ-2479).
    registered = {f["name"]: f for f in tracked_functions}
    tracked_functions += [command_of(a, registered) for a in await _agent_repo.list_all(conn)]
    # REQ-2001: a statement command's contract, derived again at every build; one whose statement
    # no longer resolves against the model carries why (contract.broken), and a call is refused.
    from provisa.compiler.statement_contract import derive as _derive_contract

    # REQ-2168: a SQL expression function's template was checked for the deployment's engines when
    # it was saved (actions_router); a source added since is not a reason to refuse the build.
    for f in tracked_functions:
        if f["impl_kind"] == "sql_expression":
            f["binding"] = _json_dict(f["binding"])
    for f in tracked_functions:
        if f["impl_kind"] == "statement":
            f["binding"] = _json_dict(f["binding"])
            f["contract"] = _derive_contract(
                f["name"], f["binding"], f["arguments"], tables
            ).as_dict()
    tracked_webhooks = [
        {
            **dict(r),
            "arguments": _json_list(r["arguments"]),
            "inline_return_type": _json_list(r["inline_return_type"]),
            "visible_to": _json_list(r["visible_to"]),
            "hints": _json_dict(r["hints"]),  # REQ-2478
            # REQ-858: None for a command that declares no freshness contract.
            "freshness_contract": (
                None if r["freshness_contract"] is None else _json_dict(r["freshness_contract"])
            ),
        }
        for r in wh_rows
    ]
    # REQ-2168: no two commands bound to one name in a language, none shadowing a built-in.
    from provisa.api.mcp.tool_groups import check_command_names
    from provisa.core.command_bindings import check_names

    check_names([*tracked_functions, *tracked_webhooks])
    check_command_names([*tracked_functions, *tracked_webhooks])  # REQ-2246
    return TrackedCommands(
        tracked_functions, tracked_webhooks, column_transforms, not_defined, undefined
    )


async def _load_tracked_functions_and_webhooks(  # REQ-042
    conn: Any, tables: list[dict], domains: list[dict]
) -> tuple[list[dict], list[dict]]:
    """Load tracked functions and webhooks from DB; populate state.tracked_functions/webhooks.
    ``tables`` are the registered tables this build serves: a statement command's contract is
    derived against them (REQ-2001). ``domains`` are the domains the build's schemas are generated
    over: a command's GraphQL field is prefixed by its domain's alias among them (REQ-471), where
    the org being built prefixes its names (REQ-1327)."""
    from provisa.api.app import state

    assert state.model_db is not None, (
        "model_db must be initialized before loading tracked functions"
    )

    from provisa.discovery.catalog_cache import ensure_table as _ensure_catalog_cache

    await _ensure_catalog_cache(state.model_db)
    commands = await read_tracked_commands(conn, tables)
    tracked_functions, tracked_webhooks = commands.functions, commands.webhooks
    not_defined, undefined = commands.not_defined, commands.undefined
    state.column_transforms = commands.column_transforms
    from provisa.dbt.store import dbt_model_tables

    state.dbt_model_tables = await dbt_model_tables(conn)  # REQ-2228

    # The prefixed alias MUST match the GraphQL field name the schema generator emits
    # (actions_schema), which takes the domain's alias from domain_alias_map over the same domains
    # (pet-store -> "ps"; orders, whose "o" ops and ontology also compute, -> "orders"). Otherwise
    # _split_action_fields can't find the domain-prefixed field and the command falls through to the
    # table compiler as an "Unknown mutation field" (REQ-1156, REQ-471).
    from provisa.api.app_schema_build import org_domain_prefix
    from provisa.compiler.naming import apply_gql_name as _apply_gql_name
    from provisa.compiler.naming import domain_alias_map as _domain_alias_map
    from provisa.compiler.naming import domain_to_sql_name as _domain_to_sql_name

    _aliases = _domain_alias_map(domains)

    def _domain_prefix(domain_id: str) -> str:
        return _aliases.get(domain_id) or _domain_to_sql_name(domain_id)

    _dp = org_domain_prefix()
    # The GraphQL field name applies the org's naming convention to the command name (add_pet ->
    # addPet under apollo_graphql), as the schema generator does (actions_schema.apply_gql_name).
    # Register under BOTH the raw registered name (the SQL/Cypher/gRPC/REST surfaces call it that)
    # AND the convention-cased GraphQL field name, so every surface's lookup resolves (REQ-1156).
    from provisa.core.command_bindings import binding_name, offered_name

    def _register(target: dict, item: dict) -> None:
        target[item["name"]] = item  # raw registered name — non-GraphQL surfaces
        # REQ-2168: a SQL command binding that renames the command is the name a statement calls.
        sql = offered_name(item, "sql")
        if sql != item["name"]:
            target[sql] = item
        # REQ-2168: the GraphQL field is the command's GraphQL command binding; none if excluded.
        called = binding_name(item, "graphql")
        if called is None:
            return
        gql = _apply_gql_name(called)
        key = (
            prefixed_field_name(_domain_prefix(item["domain_id"]), gql)
            if _dp and item.get("domain_id")
            else gql
        )
        if key != item["name"]:
            target[key] = item  # GraphQL field name (convention-cased, maybe domain-prefixed)

    state.tracked_functions = {}
    for f in tracked_functions:
        _register(state.tracked_functions, f)
    refused: dict[str, dict] = {}
    for f in not_defined:
        _register(refused, f)
    state.undefined_commands = {key: undefined[f["name"]] for key, f in refused.items()}
    state.tracked_webhooks = {}
    for w in tracked_webhooks:
        _register(state.tracked_webhooks, w)

    return tracked_functions, tracked_webhooks


def _drop_data_surface(state, role_id: str) -> None:
    """Remove whatever an earlier build registered for a role that now gets no data surface.

    The maps are built up across rebuilds of a live runtime, so "this build did not generate a
    schema for the role" is not the same as "the role has none": a role that HAD a domain when the
    last build ran still has that build's schema, context and proto in place. Leaving them would
    go on showing the role a catalog it no longer reaches.
    """
    from provisa.api.role_surface import install_surface

    install_surface(state._active_runtime(), role_id, None)


def _install_cloned_surfaces(runtime: Any, prod_surfaces: dict) -> None:
    """Copy a PROD runtime's compiled surfaces into a cloned env's runtime (REQ-2006, J1157b).

    Called by ``_install_cloned_env_schema`` for a sandbox env whose model is identical to its
    PROD's: installs each role surface from PROD through ``install_surface`` so the build stays
    the single writer of surfaces (architecture guard: test_role_surface.py). Each is governed by
    the env's own model: a Test (fake) env's masks are not PROD's.
    """
    from provisa.api.role_surface import governed_by, install_surface

    for role_id, surface in prod_surfaces.items():
        install_surface(runtime, role_id, governed_by(surface, runtime.model))


def schema_input_for(
    state: Any, role: dict, tables: list[dict], metrics: list[dict]
) -> SchemaInput:
    """The schema input for ``role`` from this generation's build inputs (state.role_build_inputs)."""
    from provisa.core.settings_catalog_responses import exact_decimals
    from provisa.api.region_ops_views import table_catalogs as region_table_catalogs
    from provisa.federation.strategy import row_level_tables
    from provisa.mv.time_travel import relation_kinds
    from provisa.security.masking import columns_masked_for

    inputs = state.role_build_inputs
    return SchemaInput(
        tables=tables,
        relationships=inputs["relationships"],
        column_types=inputs["column_types"],
        naming_rules=inputs["naming_rules"],
        role=role,
        domains=inputs["domains"],
        source_types=state.source_types,
        row_level_tables=frozenset(
            t["id"]
            # REQ-2191: a JDBC source attached live is judged as the type its URL names.
            for t in row_level_tables(state, tables)
        ),  # REQ-1915
        time_travel=relation_kinds(state, tables),  # REQ-1163
        source_catalogs=state.source_catalogs,
        table_catalogs=region_table_catalogs(),  # REQ-1922
        domain_prefix=inputs["domain_prefix"],
        physical_table_map=inputs["physical_table_map"],
        functions=inputs["functions"],
        webhooks=inputs["webhooks"],
        enum_types=state.pg_enum_types,
        gql_object_columns=inputs["gql_object_columns"],
        governed_gql_types=inputs["governed_gql_types"],
        gql_governed_object_cols=inputs["gql_governed_object_cols"],
        columns_outside_relation=inputs["columns_outside_relation"],
        masked_columns=columns_masked_for(state.masking_rules, role["id"]),  # REQ-2131
        metrics=metrics,  # REQ-1319
        exact_decimals=exact_decimals(),  # REQ-2171
    )


def schema_input_with_withdrawn(state: Any, role: dict, withdrawn: list[dict]) -> SchemaInput:
    """``role``'s schema input with the ``withdrawn`` tables among its tables, as the role build
    builds it from this generation's inputs, their columns' types the registered ones: what a
    steward's preview of them (admin/table_read.py) and the graph view a steward asks to see them
    in are built from (REQ-1921). No role's schema or context holds a withdrawn table."""
    from dataclasses import replace

    inputs = state.role_build_inputs
    si = schema_input_for(state, role, [*inputs["tables"], *withdrawn], inputs["metrics"])
    return replace(
        si,
        column_types={
            **inputs["column_types"],
            **{
                table["id"]: [
                    ColumnMetadata(
                        column_name=c["column_name"], data_type=c["data_type"], is_nullable=True
                    )
                    for c in table["columns"]
                ]
                for table in withdrawn
            },
        },
    )


def register_role_surface(state: Any, role: dict, rls: Any) -> None:
    """Register one role's data surface -- its GraphQL schema, REST path map, compiled context,
    RLS context and proto -- from this generation's build inputs, built LAZILY: the role is known
    at once, and its parts are built the first time it is read (api/role_surface.LazySurface).
    The rebuild then pays for the model-wide parts alone, not every role's compile (REQ-1882)."""
    from provisa.api.role_surface import LazySurface, install_surface

    runtime = state._active_runtime()
    inputs = state.role_build_inputs  # this generation's (OrgRuntime.role_build_inputs)
    model = runtime.model

    def unbuilt() -> LazySurface:
        with runtime.reading(model):  # renewed by other work, it is still this model's
            parts = _RoleParts(state, runtime, inputs, role, rls)
        return LazySurface(role["id"], parts.surface, parts.reading, unbuilt)

    install_surface(runtime, role["id"], unbuilt())


def reading_parts(state: Any, role: dict, rls: Any) -> Any:
    """``role``'s context and row filters from the build inputs of the model this work reads,
    registered nowhere: what a set of roles resolved aside (meta_role.set_aside) is read by."""
    runtime = state._active_runtime()
    return _RoleParts(state, runtime, state.role_build_inputs, role, rls).reading()


class _RoleParts:
    """One role's surface from one generation's build inputs. What the role reads -- its schema
    input and context -- is built once, for the reading parts a meta-role's build takes of a
    member (:meth:`reading`) and the whole surface alike. Called under the LazySurface's lock."""

    def __init__(self, state: Any, runtime: Any, inputs: dict, role: dict, rls: Any) -> None:
        self._state = state
        self._runtime = runtime
        self._model = runtime.model  # the one this role is registered in
        self._inputs = inputs
        self._role = role
        self._rls = rls
        self._read: tuple[Any, Any] | None = None  # (SchemaInput, CompilationContext)
        # The role's tables found and named once, for its context and every other part.
        self._found: Any = None  # schema_gen.RoleTables

    def _schema_input_and_context(self) -> tuple[Any, Any]:
        if self._read is None:
            # Built for the runtime that registered it, whoever reads it first: the build reads
            # that runtime's model through ``state`` -- its org's and its environment's,
            # registered or not yet.
            from provisa.api.org_runtime import serving
            from provisa.compiler.naming import conventions_held

            state, runtime, inputs, role = self._state, self._runtime, self._inputs, self._role
            with serving(runtime), runtime.reading(self._model), conventions_held():
                # REQ-870: a role holding only command_execution reads nothing: its schema is
                # its commands.
                reads = reads_data(role.get("capabilities"))
                si = schema_input_for(
                    state,
                    role,
                    inputs["tables"] if reads else [],
                    inputs["metrics"] if reads else [],
                )
                found = role_tables(si)
                ctx = build_context(si, found=found)
                ctx.refusal = runtime.data_refusal  # REQ-1942
                ctx.kept = dict(runtime.kept)  # REQ-1942
            self._read, self._found = (si, ctx), found
        return self._read

    def reading(self) -> Any:
        """The role's context and row filters: no schema, path map or proto is built."""
        from provisa.api.role_surface import RoleSurface

        return RoleSurface(
            context=self._schema_input_and_context()[1], rls=self._rls, model=self._model
        )

    def surface(self) -> Any:
        """The role's surface, every part built before any of it is served."""
        from provisa.api.org_runtime import serving
        from provisa.compiler.naming import conventions_held
        from provisa.api.role_surface import RoleSurface
        from provisa.compiler.names_table import context_names
        from provisa.compiler.schema_gen import build_table_path_map
        from provisa.grpc.proto_gen import generate_proto

        si, ctx = self._schema_input_and_context()
        with serving(self._runtime), self._runtime.reading(self._model), conventions_held():
            # REQ-2403: kept on the context, so no request to a built role derives its names table,
            # at boot or after a live rebuild.
            context_names(ctx)
            # No swallow: a role whose schema or proto cannot be built raises here, and the lazy
            # surface holds that failure -- logged as an ERROR naming the role, and raised to
            # every read of it -- rather than serving a permanently cached "no schema available".
            # An unmapped column type is a real gap in the proto type map, not a reason to
            # silently disable gRPC for the role.
            found = self._found
            return RoleSurface(
                schema=generate_schema(si, found=found),
                context=ctx,
                rls=self._rls,
                table_path_map=build_table_path_map(si, found=found),
                proto=generate_proto(si, field_numbers=self._inputs["field_numbers"], found=found),
                model=self._model,
            )


#: The least pause between two roles' builds in the warm-up, so it yields to requests.
_WARM_PAUSE_S = 0.05
#: The share of the event loop the warm-up may hold: after a role's build it pauses long enough
#: that requests get the rest. A role's build holds the loop for most of a second; with a fixed
#: 50 ms pause the warm-up held it 90% of the time, and a read beside it that needs the loop
#: often (the Tables page's tables list) waited for the whole warm-up: the table editor's Save
#: stayed busy 8-15 s after the write answered (e2e source-to-query, run 51222388776).
_WARM_SHARE = 0.25
#: A warm-up that held the loop this long is logged at WARNING, as a slow build is.
_WARM_SLOW_S = 2.0


async def warm_role_surfaces(
    runtime: Any,
    inputs: Any,
    *,
    build: "rebuild_trace.BuildRecord | None",
    serving: Callable[[], bool] = lambda: True,
) -> None:
    """Build every role's surface, at low priority (at most ``_WARM_SHARE`` of the loop once this
    worker is ``serving``; before it reports ready it waits for this, so the least pause): the
    last phase of a build's after-answer pass (``build_after_answer``). A role whose build fails
    is found (logged as an ERROR naming it) within seconds of the change, not at someone's first
    request, and later requests find their role built. Until it has run a role's surface is built by the first request that reads it.
    A newer rebuild supersedes it: it stops as soon as the runtime's build inputs are no longer
    ``inputs``, the ones of the build it follows. What it spent goes on ``build``'s record
    (REQ-1914): the build's own time ended before this began."""
    import asyncio
    import time

    from provisa.api.role_surface import LazySurface, RoleSurfaceUnbuilt

    warmed = rebuild_trace.Warmed(roles=0, busy_s=0.0, superseded=False)
    try:
        for held in list(runtime.surfaces.values()):
            if runtime.role_build_inputs is not inputs:
                warmed.superseded = True
                return  # superseded by a newer rebuild
            if not isinstance(held, LazySurface) or held.built:
                continue
            began = time.perf_counter()
            try:
                held.resolve()
            except RoleSurfaceUnbuilt:
                pass  # held and logged by the surface itself; its requests raise it
            finally:
                took = time.perf_counter() - began
                warmed.roles += 1
                warmed.busy_s += took
            rest = took * (1 - _WARM_SHARE) / _WARM_SHARE if serving() else 0.0
            await asyncio.sleep(max(_WARM_PAUSE_S, rest))
    finally:
        rebuild_trace.warm_up_ended(build, runtime.org_id, warmed, slow_s=_WARM_SLOW_S)


def role_build_inputs(
    *,
    roles: list[dict],
    tables: list[dict],
    relationships: list[dict],
    col_types_converted: dict[int, list[ColumnMetadata]],
    naming_rules: list[dict],
    domains: list[dict],
    domain_prefix: bool,
    kafka_physical: dict[tuple[str, str], str],
    tracked_functions: list[dict],
    tracked_webhooks: list[dict],
    gql_object_cols: dict,
    rls_rules: list[dict],
    metrics: list[dict],
    field_numbers: Any,
    withdrawn_tables: list[dict],
    withdrawn_relationships: list[dict],
    remote_sources: dict,
) -> dict[str, Any]:
    """What any role's surface is built from, kept so a role made later in this generation — a
    meta-role (security/meta_role.py) — is built exactly as the stored roles are here."""
    from provisa.graphql_remote.relation_columns import (
        governed_types,
        table_columns_outside_relation,
        table_edge_columns,
    )
    from provisa.security.inheritance import role_chains as _role_chains
    from provisa.security.row_filters import model_write_rules

    table_ids = {(t["source_id"], t["table_name"]): t["id"] for t in tables}
    return {
        # REQ-2058: each stored role with its ancestors -- what a meta-role made later holds.
        "role_chains": _role_chains(roles),
        "relationships": relationships,
        "column_types": col_types_converted,
        "naming_rules": naming_rules,
        "domains": domains,
        "domain_prefix": domain_prefix,
        "physical_table_map": physical_table_map(
            _META_TABLE_ALIAS,
            ONTOLOGY_TABLE_ALIAS,
            _OPS_LOG_TABLE_ALIAS,
            kafka_physical=kafka_physical,
        ),
        "functions": tracked_functions,
        "webhooks": tracked_webhooks,
        "gql_object_columns": gql_object_cols,
        "governed_gql_types": governed_types(remote_sources),
        # REQ-1991: the columns Cypher reaches as edges, not properties.
        "gql_governed_object_cols": table_edge_columns(remote_sources, table_ids),
        "columns_outside_relation": table_columns_outside_relation(remote_sources, table_ids),
        "tables": tables,
        # REQ-1921: withdrawn -- in no role's schema or context; read only by a steward's preview.
        "withdrawn_tables": withdrawn_tables,
        "withdrawn_relationships": withdrawn_relationships,
        "metrics": metrics,
        "rls_rules": rls_rules,
        # REQ-2188: the U and D rules on model tables, which hold the model store's writes.
        "model_write_rules": model_write_rules(
            rls_rules, tables, [r["id"] for r in roles if r.get("owner_held")]
        ),
        "field_numbers": field_numbers,
    }


def whole_model_context(
    state: Any, tables: list[dict], metrics: list[dict]
) -> tuple[SchemaInput, CompilationContext]:
    """The input and context of the whole model, from ``state.role_build_inputs``.

    A view's SQL is a model object: it is lowered to physical against the WHOLE model, not
    against whichever role's context came first (which named only the tables THAT role could
    see, and left a view over any other table unresolved — its refresh failed "schema does not
    exist", and an inline view's meaning depended on role-id order). This context belongs to no
    role and never answers a request; a view's rows are governed when the view is read."""
    model_role = {
        "id": "__model__",
        "domain_access": ["*", *SYSTEM_DOMAINS],
        # The catalog's governance columns are part of the model a view may read.
        "capabilities": [Capability.VIEW_GOVERNANCE.value],
    }
    # REQ-2154: every column and metric granted to this one role, by name -- the whole model.
    model_tables = [
        {**t, "columns": [granted_whole(c, model_role["id"]) for c in t["columns"]]} for t in tables
    ]
    model_input = schema_input_for(
        state,
        model_role,
        model_tables,
        [{**m, "visible_to": [model_role["id"]]} for m in metrics],
    )
    return model_input, build_context(model_input)


def checker_contract_targets(
    state: Any, tables: list[dict]
) -> dict[int, int]:  # REQ-1443, REQ-2125
    """Each checker table's id with the id of the governed table its contract scans. A contract
    names pgwire (semantic) names, which exist only once the contexts are compiled; a dataset
    naming no governed table raises."""
    from types import SimpleNamespace

    from provisa.dq.contract import contract_dataset, model_contexts
    from provisa.dq.registration import check_contract_target, is_checker_source_type

    checked: dict[int, int] = {}
    for t in tables:
        checker = state.source_types[t["source_id"]]
        if t.get("dq_contract") and is_checker_source_type(checker):
            target = check_contract_target(
                SimpleNamespace(schema_name=t["schema_name"], table_name=t["table_name"]),
                contract_dataset(t["dq_contract"], checker),
                model_contexts(state),
            )
            checked[t["id"]] = target.table_id
    return checked


def _build_and_register_schemas(  # REQ-016, REQ-021, REQ-038, REQ-041, REQ-221, REQ-262, REQ-263
    roles: list[dict],
    tables: list[dict],
    relationships: list[dict],
    col_types_converted: dict[int, list[ColumnMetadata]],
    naming_rules: list[dict],
    domains: list[dict],
    domain_prefix: bool,
    kafka_physical: dict[tuple[str, str], str],
    tracked_functions: list[dict],
    tracked_webhooks: list[dict],
    gql_object_cols: dict,
    rls_rules: list[dict],
    metrics: list[dict],  # REQ-1319: config metric registry for schema projection
    field_numbers=None,  # FieldNumberAllocator | None (REQ-1903) — the caller owns load/persist
    *,
    withdrawn_tables: list[dict],  # REQ-1921: withdrawn; for the steward's preview alone
    withdrawn_relationships: list[dict],  # REQ-1921: withdrawn with an end; for the same
) -> dict[int, int]:
    """Build and register GraphQL schemas, contexts, and protos for each role.

    Returns each checker table's id with the id of the governed table its contract scans
    (REQ-2125), resolved here, where the contexts the contract names exist."""
    from provisa.api.app import state

    from provisa.grpc.proto_gen import generate_proto

    _remote_sources = getattr(state, "graphql_remote_sources", {})
    state.role_build_inputs = role_build_inputs(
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
        gql_object_cols=gql_object_cols,
        rls_rules=rls_rules,
        metrics=metrics,
        field_numbers=field_numbers,
        withdrawn_tables=withdrawn_tables,
        withdrawn_relationships=withdrawn_relationships,
        remote_sources=_remote_sources,
    )

    def _schema_input(role: dict, tbls: list[dict], mtrcs: list[dict]) -> SchemaInput:
        return schema_input_for(state, role, tbls, mtrcs)

    _model_input, _view_context = whole_model_context(state, tables, metrics)
    # REQ-194: this model version's names table, from the whole model's context. Built before any
    # role's surface is registered or the model context replaced: under the refuse policy a clash
    # stops the build here, naming both objects, and the roles keep the surfaces they had.
    from provisa.compiler.names_table import build_model_names, clash_policy

    _names_table = build_model_names(
        _view_context, _model_input, clash_policy(state.settings_overrides)
    )
    state.view_context = _view_context
    state.names_table = _names_table
    from provisa.compiler.schema_gen import build_table_path_map

    state.view_path_map = build_table_path_map(_model_input)

    # ``roles`` is every role the control plane holds now. The registry and the per-role maps
    # are built up across rebuilds of a live runtime, so a role deleted since the last build is
    # still in them: without this it keeps its rights (capability resolution reads state.roles)
    # and its schema, and goes on being served to whoever still names it.
    #
    # A meta-role is not among them and is not removed here: requests may be acting as it while
    # this build runs. It is rebuilt from its rebuilt members, or removed, once they are
    # registered (security/meta_role.rebuild_meta_roles, below).
    current = {role["id"] for role in roles}
    for gone in [
        role_id
        for role_id in state.roles
        if role_id not in current and not is_meta_role_id(role_id)
    ]:
        del state.roles[gone]
        _drop_data_surface(state, gone)

    for role in roles:
        # REQ-2188: what provisa.acting_roles reads for this role (session_vars_for).
        role["acting_chain"] = list(state.role_build_inputs["role_chains"][role["id"]])
        state.roles[role["id"]] = role
        # REQ-1327: platform_admin is control-plane only and holds zero data capabilities in every
        # org, root included, so it gets NO data surface at all. Generating one produced a schema
        # whose every fully-granted table was filtered out by the column-visibility gate, leaving
        # only the native-filter endpoint tables — a silently truncated dataset instead of a refusal.
        # Without an entry, /data/graphql, the JSON:API, REST, Flight and SDL surfaces all answer
        # "No schema available for role 'platform_admin'". The role dict is still registered above:
        # control-plane capability resolution reads state.roles.
        #
        # REQ-1337: the test is the `cross_org` RIGHT the role carries, not its name — a deployment
        # that mints another control-plane role is kept off the data plane on the same terms.
        if Capability.CROSS_ORG.value in (role.get("capabilities") or []):
            _drop_data_surface(state, role["id"])
            continue
        # REQ-870: a role with no capabilities can do nothing. One holding only command_execution
        # runs what it reaches, and its surface holds that and no table (_RoleParts).
        if not reads_data(role.get("capabilities")):
            inputs = state.role_build_inputs
            if any(command_reachable(c, role) for c in [*inputs["functions"], *inputs["webhooks"]]):
                register_role_surface(state, role, build_rls_context(rls_rules, role["id"]))
            else:
                _drop_data_surface(state, role["id"])
            continue
        # A role reaches the domains it lists, and one that lists NONE reaches no data: it gets no
        # data surface, on the same terms as the control-plane role above — every surface answers
        # "No schema available for role ...", which is a refusal, rather than a schema with
        # nothing in it. A role is refused at save with an empty list (rights.role_domain_problem);
        # this is the backstop for one that has ended up with none anyway, and it must not take
        # the org's whole build down with it. reaches_all_domains decides the single-domain
        # exemption.
        if not lists_data_domain(role["domain_access"]) and not reaches_all_domains(
            role["domain_access"]
        ):
            _drop_data_surface(state, role["id"])
            continue
        # The ops signals are one store every org's rows land in: every role reads its own org's.
        rls = org_scoped_signals(build_rls_context(rls_rules, role["id"]), tables)
        register_role_surface(state, role, rls)

    rebuild_meta_roles(state, current)  # #216: a meta-role in use outlives the rebuild

    # REQ-045/REQ-143: the SERVED gRPC wire descriptor. A grpc.aio server registers exactly one
    # generated service and stock reflection serves exactly one descriptor pool, so the wire
    # descriptor must be the UNION of every role's surface — otherwise the compiled descriptor is
    # whichever role happens to come first (arbitrary dict order) and roles whose tables are absent
    # from it cannot be served at all. Governance is NOT expressed by the descriptor: every RPC
    # projects through state.contexts[role] (grpc/server.py _handle_query_bound) and is governed by
    # _govern_and_route_compiled, so a column the role cannot see is never SELECTed and its proto
    # field is left unset. Per-role client stubs still come from GET /data/proto/{role}.
    _wire_role = {
        "id": "__wire__",
        "domain_access": ["*", *SYSTEM_DOMAINS],
        "capabilities": sorted({c for r in roles for c in (r.get("capabilities") or [])}),
    }
    _wire_tables = [
        {**t, "columns": [granted_whole(c, _wire_role["id"]) for c in t["columns"]]} for t in tables
    ]
    _wire_metrics = [{**m, "visible_to": [_wire_role["id"]]} for m in metrics]
    # REQ-1903: authoritative=True — this is the only call in the build that sees every column of
    # every table (each granted to the wire role, REQ-2154), so it's the only one allowed to retire
    # a field number.
    state.wire_proto = generate_proto(
        _schema_input(_wire_role, _wire_tables, _wire_metrics),
        field_numbers=field_numbers,
        authoritative=True,
    )

    # REQ-1443: a YAML-registered checker table's contract names pgwire (semantic) names, which
    # exist only now that the contexts are compiled — config load could not check them.
    # Every role's surface is built lazily, on first read; the build's after-answer pass warms
    # them (warm_role_surfaces), which finds a role that cannot be built within seconds.
    return checker_contract_targets(state, tables)


def hooked_tables(tables: list[dict]) -> dict[str, bool]:  # REQ-204, REQ-247
    """The tables the approval hook is asked for, by id as the hook is told it: of ``tables``
    (``fetch_tables`` rows, one org's environment's own), those flagged and those of a flagged
    source. A flag that cannot be read fails the build, naming it: taken as unset, the table would
    be read without the hook being asked."""
    hooked: dict[str, bool] = {}
    for t in tables:
        name = f"{t['domain_id']}.{t['table_name']}"
        flags = {
            f"approval_hook of table {name!r}": t["approval_hook"],
            f"approval_hook of source {t['source_id']!r} of table {name!r}": t[
                "source_approval_hook"
            ],
        }
        unread = [flag for flag, held in flags.items() if held is None]
        if unread:
            raise RuntimeError(f"cannot build the model: {' and '.join(unread)} is not recorded")
        if any(flags.values()):
            hooked[str(t["id"])] = True
    return hooked


def _setup_approval_hook(st: AppState, hooked: dict[str, bool], sources: dict[str, dict]) -> None:
    """REQ-247: build the ABAC approval hook from the loaded config, and record what it is asked
    for in the model being built: ``hooked``, its tables (:func:`hooked_tables`), and the flagged
    of ``sources``, its source rows by id. The hook is the deployment's; the flags are the org's
    environment's own, and are never read from the config, which holds one org's model.

    Called by every schema build (boot, reload, org build). They are parts of the model being
    built, in force with the rest of it: the caller holds the registry's ``approval_hook_lock``
    from here until :func:`_deploy_approval_hook` returns. An unconfigured hook leaves the hook
    disabled; the flags are recorded all the same, because the build of another org puts a hook
    configured later in force on this one. A hook whose config is unchanged, whichever org's build
    made it, is kept, with its channel and breaker."""
    from provisa.auth.approval_hook import create_hook, load_approval_hook_config

    config = st.config
    if config is None:
        raise RuntimeError("approval hook setup needs the loaded config (issue #344)")
    st.table_approval_hooks = hooked
    st.source_approval_hooks = {sid: True for sid, row in sources.items() if row["approval_hook"]}
    hook_cfg = load_approval_hook_config(config.auth.approval_hook)
    if hook_cfg is None:
        st.approval_hook_config = None
        st.approval_hook = None
        return

    made = [rt.approval_hook for rt in _hooked_runtimes(st) if rt.approval_hook_config == hook_cfg]
    st.approval_hook = made[0] if made else create_hook(hook_cfg)
    st.approval_hook_config = hook_cfg


def _hooked_runtimes(st: AppState) -> list[OrgRuntime]:
    return [rt for rt in st.org_registry.runtimes() if rt.approval_hook is not None]


def _deploy_approval_hook(st: AppState) -> None:
    """The hook of the model just put in force, on every other org's: it is the deployment's
    (``auth.approval_hook``), so a change of it holds for every org at once, as the build of one
    reads it, and for a runtime still being built once it is registered. Which of an org's tables
    and sources it is asked for is that org's own build's."""
    built = st._active_runtime()
    st.org_registry.deploy_approval_hook(built.approval_hook, built.approval_hook_config)


# Maps original table name → view name (or itself if no view needed).
_META_TABLES = [
    "registered_tables",
    "table_columns",
    "domains",
    "relationships",
    "rls_rules",
    "roles",
    "roles_domain_access",
    "roles_parents",  # REQ-2155: a role's parents; view-only, like roles_domain_access
    "listed_names",  # REQ-2153: listed columns' names outside a reader's reach; view-only
    "tracked_webhooks",
    "tracked_functions",
    "tags",  # REQ-1373: the tag registry (system tags unioned in by the view)
    "tag_assignments",  # REQ-1377
    "tag_param_values",  # REQ-1467: the closed value list a parameterized tag accepts
    "tag_expiry",  # REQ-1375: expiring/expired assignments report (view-only, like roles_domain_access)
    "derived_tags",  # REQ-1443: computed tags (core.models.DERIVED_TAGS); view-only
    "sensitive_coverage",  # REQ-2091: sensitive columns' fake coverage; view-only
    "effective_column_tags",  # REQ-2145: each column's tags with their provenance; view-only
    "tagged",  # REQ-2268: the junction of the graph's TAGGED edge; view-only
    "data_products",  # REQ-2125: one row per product; its parts are reached by relationship
    # REQ-1634: data-product membership, one row per product and member; view-only
    "data_product_tables",
    "data_product_commands",
    # REQ-2219 (amended 2026-11-24): a product's owners, a domain's stewards, a relationship's
    # owners, each reached from its object by relationship; views over object_owners
    "data_product_owners",
    "domain_stewards",
    "relationship_owners",
    "sources",  # REQ-1443: each source's id and type (the checker dialect); view-only columns
    "dq_rules",  # REQ-1443 clause 10: a checker table's parsed rules, one row per check; view-only
    "data_product_edges",  # REQ-2126: a product's relationship links; view-only
    "metric_definitions",  # REQ-2188: governed metrics; view-only ("metrics" is ops' OTel table)
    "model_names",  # REQ-194: the names table of the last model version built
    "tag_instances",  # REQ-2208: one row per tag on an object, and per required tag missing; view
    # REQ-2208 (decision 2026-11-13): each citation of the library, each tag on a document or
    # section, each path from a section to an object; views
    "library_documents",
    "library_sections",  # REQ-2282: each document's sections; view
    "tag_citations",
    "section_tags",
    "policy_coverage",
    # REQ-2190: what a SQL catalog reads: view-only, served to SQL alone.
    *NEUTRAL_VIEW_NAMES,
    *CATALOG_VIEW_NAMES,
]

# Only these carry a `tenant_id` column (schema.sql:581-586), so only these can be RLS-scoped
# by the `tenant_id`-based policy. The other three in _META_TABLES are deliberately excluded:
# `roles_domain_access` is a VIEW (ALTER TABLE ... ENABLE ROW LEVEL SECURITY errors on it), and
# `tracked_webhooks`/`tracked_functions` have no `tenant_id` (the policy's tenant_id reference
# would fail). All three are isolated TRANSITIVELY via their FK to a scoped parent in the app
# layer (meta_rls.py:37-39), so they need no Postgres policy.
_RLS_TENANT_TABLES = [
    "registered_tables",
    "table_columns",
    "domains",
    "relationships",
    "rls_rules",
    "table_write_grants",  # REQ-2074
    "roles",
    "tags",  # carries tenant_id (schema.sql tenant block)
    "tag_assignments",
    "tag_param_values",  # REQ-1467
    # REQ-1584: all four glossary base tables carry tenant_id, so all four take the policy. Their
    # meta views do not, for the same reason roles_domain_access does not — ALTER TABLE ... ENABLE
    # ROW LEVEL SECURITY errors on a view.
    "glossary_terms",
    "glossary_term_refs",
    "glossary_term_edges",
    "glossary_term_experts",
]


async def _init_meta_rls(conn: "Connection") -> None:  # REQ-041, REQ-402
    """Enable Postgres RLS on the tenant_id-bearing meta tables. Called only when multitenancy=True."""
    for tbl in _RLS_TENANT_TABLES:
        await conn.execute(f"ALTER TABLE {tbl} ENABLE ROW LEVEL SECURITY")
        await conn.execute(f"ALTER TABLE {tbl} FORCE ROW LEVEL SECURITY")
        await conn.execute(
            f"""
            DO $$ BEGIN
                IF NOT EXISTS (
                    SELECT 1 FROM pg_policies
                    WHERE tablename = '{tbl}' AND policyname = 'tenant_isolation_{tbl}'
                ) THEN
                    CREATE POLICY tenant_isolation_{tbl}
                        ON {tbl}
                        USING (tenant_id IS NULL OR tenant_id = current_setting('app.tenant_id', true)::uuid);
                END IF;
            END $$
            """
        )
