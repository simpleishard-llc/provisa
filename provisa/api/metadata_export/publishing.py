# Copyright (c) 2026 Kenneth Stott
# Canary: 5d92a71c-4f38-4b60-8e27-c1a4093fd6b8
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""How an external catalog stays current with Provisa (REQ-1072).

Two paths, one publish:

* **Event-driven.** A metadata change posts an event onto the REQ-942 substrate and fans one
  work item out to this org's export target. ``drain`` claims that target's pending work,
  publishes, and completes it. A *claim* rather than a repeater read, because two processes
  publishing the same change to the same catalog is the failure this substrate exists to
  prevent.
* **Scheduled reconcile.** ``reconcile_entry`` republishes the whole snapshot to one Syncing entry
  on that entry's ``export_cron`` (REQ-2247), correcting drift from an event that never arrived or
  a catalog restored from a backup.

Every publish to an entry, whatever started it, is recorded as that entry's Export run
(``catalog_sync_run``), so the Syncing page shows its last result whichever server ran it.

Both publish the *full* snapshot. A delta on the event path would be cheaper and would need its
own builder, its own ordering argument and its own correctness proof — while the full snapshot
already has one: every adapter upserts by fully-qualified name, which is what makes the two
paths converge on the same catalog state instead of racing each other into different ones.

Everything here is per-org. The events queue lives in the org's own schema (REQ-942), the
config and the credential resolve from that org's settings, and the org id is bound around each
publish — so a reconcile for one org cannot read another's target, let alone publish to it.
"""

# Requirements: REQ-1072, REQ-1073, REQ-2247, REQ-2122, REQ-2259, REQ-1953, REQ-2294

from __future__ import annotations

import dataclasses
import logging
import zlib

from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

import httpx

from provisa.api.engine_error_names import client_text
from provisa.api.metadata_export import endings
from provisa.api.metadata_export.builder import build_snapshot
from provisa.api.metadata_export.dq_outcomes import read_latest_outcomes
from provisa.api.metadata_export.previous_uris import (
    advance,
    published_objects,
    with_previous_uris,
)
from provisa.api.metadata_export.provider import AssetError, AssetRefStub, PublishResult
from provisa.api.metadata_export.record_rules import entry_record_rules
from provisa.api.metadata_export.refs import table_ref
from provisa.api.metadata_export.registry import metadata_export
from provisa.api.metadata_export.scope import for_domains, for_role
from provisa.api.metadata_export.sync_values import provisa_values
from provisa.audit.context import SystemReader, read_as
from provisa.control_plane.entitlements import (
    EntitlementError,
    Feature,
    UnknownTierError,
    require_feature,
)
from provisa.api.metadata_export.model import AssetKind
from provisa.core.models import (
    ORG_WIDE_EXPORT_SCHEDULE_REMOVED,
    CatalogsConfig,
    MetadataExportTarget,
    SyncDirectionOff,
)
from provisa.core.repositories import catalog_publish, catalog_sync_run, exported_uri
from provisa.core.repositories.catalog_publish import ProductOutcome
from provisa.dq.contract import model_contexts
from provisa.events import queue

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

    from provisa.api.metadata_export.model import (
        OfferExport,
        ServingEndpoints,
        TableAsset,
        TableProfile,
    )
    from apscheduler.schedulers.asyncio import AsyncIOScheduler

    from provisa.api.metadata_export.model import (
        DataProductAsset,
        EnvironmentStage,
        MetadataSnapshot,
    )

    from provisa.core.models import ProvisaConfig

logger = logging.getLogger(__name__)

# The dependent-table name metadata-change work items are fanned out to, and the lease owner
# that claims them. The queue lives in the org's own schema, so the name needs no org qualifier.
EGRESS_TARGET = "__metadata_export__"
PROCESSOR_NAME = "metadata_export"

# What a model-wide change is posted about. The governed model is one publish unit — a domain
# rename or a relationship edit is not attributable to a single table — so the event names the
# model rather than inventing a table that changed.
MODEL_NODE = "__provisa_model__"

# How often a drain looks for claimed-able work. The substrate's own tick is 5s; metadata is
# published to a third-party catalog over the network, so this one is slower on purpose.
DRAIN_SECONDS = 15

# The dialect the governed view SQL is authored in — the dialect of the SQL being read, not of
# whichever engine executes it. Same value the admin publish endpoint passes.
GOVERNED_DIALECT = "postgres"


class ExportNotAllowed(RuntimeError):  # REQ-1072, REQ-1073
    """The org may not publish right now — disabled, or below the entitled tier."""


async def notify_metadata_change(conn: Any, *, table: str, reason: str) -> int:
    """Post a metadata change for ``table`` and fan one work item to the export target.

    Called in the same transaction as the change itself, which is what the REQ-942 outbox is
    for: a committed model change with no queued publish is exactly the drift the reconcile
    then has to find.
    """
    event_id = await queue.post_event(
        conn,
        source_table=table,
        event_type="replace",
        payload={"metadata_change": True, "reason": reason},
    )
    await queue.fan_out(conn, event_id, [EGRESS_TARGET])
    return event_id


async def notify_model_changed(org_id: str, *, reason: str) -> int | None:
    """Queue a publish because the governed model changed (REQ-1072).

    Returns the event id, or None when this org does not publish — an org with no target must
    not accumulate work items nobody will ever claim.
    """
    from provisa.api.app import state
    from provisa.core.request_context import reset_current_org, set_current_org

    token = set_current_org(org_id)
    try:
        try:
            await _export_config(org_id)
        except ExportNotAllowed:
            return None
        tenant_db = state.tenant_db
        assert tenant_db is not None  # _export_config refuses without one
        async with tenant_db.acquire() as conn:
            return await notify_metadata_change(conn, table=MODEL_NODE, reason=reason)
    finally:
        reset_current_org(token)


async def _export_config(
    org_id: str, *, only: str | None = None
) -> tuple[CatalogsConfig, list[MetadataExportTarget]]:
    """The org's entries and what a publish reaches: every data catalog entry whose direction
    includes Export, or the one entry ``only`` (REQ-2247), refused unless the org may publish.

    Entitlement is checked here rather than only at the admin endpoint (REQ-1073): a scheduled
    reconcile has no request behind it, so an entry saved while the org was entitled would
    otherwise keep publishing after the plan lapsed. A direction that is off never runs: ``only``
    naming an entry that does not export raises :class:`SyncDirectionOff`.
    """
    from provisa.api.app import state
    from provisa.core.org_settings import resolve_org_config

    try:
        await require_feature(org_id, Feature.METADATA_EXPORT)
    except (EntitlementError, KeyError, UnknownTierError) as exc:
        raise ExportNotAllowed(f"org {org_id!r} is not entitled to metadata export: {exc}") from exc
    model_db = state.model_db
    if model_db is None:
        # The org's settings live in its tenant database; without one there is no config to
        # publish from. Reaching here means the runtime was never built, which is a wiring
        # fault to surface rather than a state to publish an empty catalog from.
        raise ExportNotAllowed(f"org {org_id!r} has no tenant database bound")
    resolved = await resolve_org_config(model_db)
    catalogs = CatalogsConfig(catalogs=list(resolved.get("catalogs") or []))
    if only is not None and only not in catalogs.by_id():
        raise ExportNotAllowed(f"org {org_id!r} has no entry {only!r}")
    targets = catalogs.export_targets(only)
    if not targets:
        raise ExportNotAllowed(f"org {org_id!r} has no entry whose direction includes Export")
    return catalogs, targets


async def _model_for_export() -> "ProvisaConfig":
    """The model the snapshot builds from — the REGISTRATION tables, not the boot YAML.

    Table registration is the source of truth: a dynamically-registered table (openapi
    endpoint, graphql_remote) is a governed asset like any other, and it exists only in the
    DB. ``build_live_config`` is the settled DB→config assembly (name-resolved relationship
    refs, internal meta/ops excluded); sources likewise come from the DB, which holds the
    union of file-declared and runtime-registered ones. Tags ride over from the hydrated
    runtime config — the DB is their source of truth too (REQ-1373/1377).
    """
    from provisa.api.admin.config_export import build_live_config
    from provisa.api.admin.schema_helpers import _get_pool
    from provisa.api.app import state
    from provisa.core.config_loader import parse_config_dict
    from provisa.core.repositories import source as source_repo
    from provisa.core.store_config import generated_kinds, seeded_table_names

    raw = await build_live_config()
    pool = await _get_pool()
    async with pool.acquire() as conn:
        source_rows = await source_repo.list_all(conn)
        seeded_names = await seeded_table_names(conn)
        generated = await generated_kinds(conn)  # REQ-1443
    # The snapshot needs each source's identity, type and description — never credentials —
    # so the DB rows project onto minimal Source models rather than the credentialed file ones.
    # The __derived__ sentinel is not a source: a derived relation's provenance is the lineage
    # of its definition (REQ-1157), and the sentinel id fails Source validation by design.
    from provisa.core.models import DERIVED_SOURCE_ID

    raw["sources"] = [
        {
            "id": r["id"],
            "type": r["type"],
            "description": r.get("description") or "",
            # REQ-2118: a BigQuery source's project, where Dataplex finds its tables.
            "database": r["database"],
            # REQ-2118: a member's freshness inherits its source's when it declares none.
            "cache_ttl": r.get("cache_ttl"),
            # REQ-1921: a withdrawn source's tables are in no catalog publish.
            "withdrawn": r["withdrawn"],
        }
        for r in source_rows
        if r["id"] != DERIVED_SOURCE_ID
    ]
    config = parse_config_dict(raw, stored=True)
    config._seeded_table_names = seeded_names
    config._generated_kinds = generated
    if state.config is not None:
        config.tags = state.config.tags
        config.tag_assignments = state.config.tag_assignments
    return config


def _for_target(snapshot: "MetadataSnapshot", exporter: Any) -> "MetadataSnapshot":
    """``snapshot`` as one target is sent it: a retired object goes only where an earlier publish
    put it, to be marked there, or withdrawn when it is a product (REQ-1634 STATUS, REQ-1387).
    Where it was never published there is nothing to mark, and sending it would create it
    retired."""
    kept = [
        p
        for p in snapshot.data_products
        if p.status != "retired" or p.semantic_uri in exporter.stored_bindings
    ]
    if len(kept) != len(snapshot.data_products):
        snapshot = dataclasses.replace(snapshot, data_products=kept)
    return endings.for_target(snapshot, exporter)


def _snapshot_uris(snapshot: Any) -> set[str]:
    """Every Provisa URN the snapshot publishes — the bindings worth keeping (REQ-1389)."""
    uris = {source.semantic_uri for source in snapshot.sources}
    for table in snapshot.tables:
        uris.add(table.semantic_uri)
        uris.update(column.semantic_uri for column in table.columns)
    # REQ-1387: term bindings are the OWNERSHIP test for vendor-side glossary items — a
    # pruned term binding would make Provisa's own published term read as external-owned
    # (never modifiable again), so published terms keep their bindings like any asset.
    uris.update(term.semantic_uri for term in snapshot.glossary_terms)
    # REQ-2118: a catalog that keys its data products by id (DataZone) keeps them bound too.
    uris.update(product.semantic_uri for product in snapshot.data_products)
    # REQ-1387: a retired object keeps its binding, which is what its ending is marked by.
    uris.update(endings.ending_uris(snapshot))
    uris.discard("")
    return uris


async def environment_stage(org_id: str) -> "EnvironmentStage | None":  # REQ-2261
    """The environment this context is served by and the stage it declares, which every catalog
    and lineage export carries. None for a deployment without a control plane: it keeps no
    environment registry, so there is no stage to state."""
    from provisa.api.app import state
    from provisa.api.metadata_export.model import EnvironmentStage
    from provisa.core.env_store import get_env
    from provisa.core.request_context import active_env

    if state.admin_db is None:
        return None
    env = active_env()
    row = await get_env(state.admin_db, org_id, env)
    if row is None:
        raise ExportNotAllowed(f"org {org_id!r} has no environment {env!r} to export from")
    return EnvironmentStage(name=env, stage=row["stage"])


async def org_snapshot(org_id: str, *, product_id: str | None = None) -> "MetadataSnapshot":
    """The bound org's full metadata snapshot: what every target is published (REQ-1072) and
    what its ODPS and ODCS documents are built from (REQ-2118). ``org_id`` is the bound org.

    ``product_id`` names the one product whose documents the snapshot is built for (REQ-2118,
    REQ-2158). Its documents carry only the checks that product owns and only its own creation
    time, so only those are read: the last outcomes of its own checker tables, each a governed
    query, and its own row. Every other check in that snapshot reads as never run, so it is that
    product's to describe and never one to publish."""
    from provisa.api.app import state

    model = await _model_for_export()
    model_db = state.model_db
    if model_db is None:
        raise ExportNotAllowed(f"org {org_id!r} has no tenant database bound")
    # REQ-1387: the term graph exports with the model; it lives only in the DB, so it
    # hydrates here the way sources do rather than through the config file vocabulary.
    from provisa.core.repositories import data_product as data_product_repo
    from provisa.core.repositories import glossary as glossary_repo

    from provisa.auth.role_grants import emails_of, holder_emails
    from provisa.entitlements.owners import DOMAINS, RELATIONSHIPS, holders
    from provisa.entitlements.owners import product_owners as read_product_owners

    async with model_db.acquire() as conn:
        glossary = await glossary_repo.export_graph(conn)
        # REQ-2118: a product's team is its team role's holders, by their addresses.
        owner_emails = await holder_emails(conn)
        # REQ-2219: a product's owners are people, by their addresses.
        product_owners = await read_product_owners(conn)
        # REQ-609, REQ-2219: a domain's stewards are people.
        domain_stewards = await holders(conn, DOMAINS)
        relationship_owners = await holders(conn, RELATIONSHIPS)
        person_emails = await emails_of(
            conn, {u for owners in product_owners.values() for u in owners}
        )
        # REQ-2118: when each product was created, its ODPS productCreatedTs.
        if product_id is None:
            created_rows = await data_product_repo.list_all(conn)
        else:
            product_row = await data_product_repo.get(conn, product_id)
            created_rows = [] if product_row is None else [product_row]
        product_created = {row["id"]: row["created_at"] for row in created_rows}
        # REQ-2180: every product's offers and their contracts: a product's own are its output
        # ports, another's default offer is what its input ports name.
        offers = await offer_exports(conn)
        published_uris = await exported_uri.load(conn)  # REQ-2294
        retired = await endings.load(conn)  # REQ-1387
    # REQ-1443: a check's last verdict lives in its results table, which is data rather than
    # config, so it is read here and handed to the builder exactly as the term graph is.
    dq_outcomes = await read_latest_outcomes(model, product_id=product_id)
    base_url = state.config.mail.base_url if state.config else None
    environment = await environment_stage(org_id)
    snapshot = build_snapshot(
        model,
        org_id=org_id,
        uri_org_id=org_id if state.multitenancy else None,
        dialect=GOVERNED_DIALECT,
        glossary=glossary,
        dq_outcomes=dq_outcomes,
        contexts=model_contexts(state),
        # REQ-1659: the listing's documentation link points back at the product's page, at
        # the org's public origin -- the one mail.base_url names, for the same reason an
        # invitation cannot derive it from the request that created it.
        documentation_base_url=base_url,
        owner_emails=owner_emails,
        product_created=product_created,
        product_owners=product_owners,
        domain_stewards=domain_stewards,
        relationship_owners=relationship_owners,
        person_emails=person_emails,
        endpoints=serving_endpoints(state, org_id, base_url),
        offers=offers,
    )
    # REQ-2294: what each object was published as before goes with what it is published as now.
    snapshot = with_previous_uris(snapshot, published_uris)
    # REQ-1387: and what was published and is retired since, for each catalog that holds it.
    snapshot = endings.with_endings(
        snapshot, retired, published_uris, {table_ref(table).parts for table in model.tables}
    )
    return dataclasses.replace(snapshot, environment=environment)


async def offer_exports(conn: Any) -> dict[str, tuple["OfferExport", ...]]:
    """Each product's offers as the exports write them (REQ-2180), by product id, each with its
    stored contract on each dataset keyed by the dataset's address (source.schema.table) and the
    freshness its product promises."""
    from sqlalchemy import select

    from provisa.api.metadata_export.model import OfferExport
    from provisa.core.repositories import data_product as data_product_repo
    from provisa.core.repositories import data_product_offer as offers
    from provisa.core.schema_org import registered_tables as rt

    addresses = {
        int(r.id): f"{r.source_id}.{r.schema_name}.{r.table_name}"
        for r in (
            await conn.execute_core(
                select(rt.c.id, rt.c.source_id, rt.c.schema_name, rt.c.table_name)
            )
        ).fetchall()
    }
    out: dict[str, tuple[OfferExport, ...]] = {}
    for product in await data_product_repo.list_all(conn):
        out[product["id"]] = tuple(
            [
                OfferExport(
                    name=row["name"],
                    role_id=row["role_id"],
                    data_level=row["data_level"],
                    dq_results=row["dq_results"],
                    profiles=row["profiles"],
                    open=row["open"],
                    duration_days=row["duration_days"],
                    contracts={
                        addresses[tid]: c
                        for tid, c in (await offers.contracts(conn, row["id"])).items()
                    },
                    freshness=product["freshness"],
                )
                for row in await offers.list_offers(conn, product["id"])
            ]
        )
    return out


def serving_endpoints(
    state: Any, org_id: str, base_url: str | None
) -> "ServingEndpoints | None":  # REQ-2118
    """Where a consumer reads the org's products: its pgwire, Flight SQL and gRPC listeners at
    the server's hostname (a port of 0 is a listener not started, as is a gRPC server that never
    started), and the query surfaces mounted on the app under the deployment's base URL. None
    without a base URL: the deployment names no origin a consumer reaches it at."""
    from provisa.api.admin.system_health import HTTP_SURFACES
    from provisa.api.metadata_export.model import ServingEndpoints
    from provisa.api.org_resolve import DEFAULT_DATABASE
    from provisa.core import settings_registry

    if not base_url:
        return None
    pgwire = settings_registry.value("server.pgwire_port")
    grpc = settings_registry.value("server.grpc_port") if state._grpc_server is not None else None
    return ServingEndpoints(
        hostname=settings_registry.value("server.hostname"),
        # The database a pgwire client names (catalog_populate.served_database_name).
        database=org_id if getattr(state, "multitenancy", False) else DEFAULT_DATABASE,
        http_origin=base_url.rstrip("/"),
        pgwire_port=pgwire or None,
        flight_port=settings_registry.value("server.flight_port") or None,
        grpc_port=grpc or None,
        http_paths={
            name: path for name, path in HTTP_SURFACES.items() if name in state.http_surfaces
        },
    )


async def role_reader(state: Any, role: str) -> "Callable[[TableAsset], set[str] | None]":
    """The columns of a snapshot table ``role`` is served (REQ-2152): its compiled context's; a
    table no build compiled is served none."""
    from provisa.api.flight.catalog import role_visibility

    served = role_visibility(state, role)
    return await snapshot_reader(state, lambda table_id: served.get(table_id, set()))


def role_reach(state: Any, role: str) -> "Callable[[str], bool]":
    """Whether ``role`` reaches a domain, by its definition: a target's role is one the org
    defines, checked when the target is saved."""
    from provisa.security.rights import reaches_domain

    reach = state.roles[role]["domain_access"]
    return lambda domain_id: reaches_domain(reach, domain_id)


async def snapshot_reader(
    state: Any, served_of: "Callable[[int], set[str] | None]"
) -> "Callable[[TableAsset], set[str] | None]":
    """``served_of`` (registered table id → its served columns, None: all) read by a snapshot
    table's address (source, schema, table); a table with no registered id is served none."""
    ids = await _registered_ids(state)

    def _columns(table: "TableAsset") -> set[str] | None:
        table_id = ids.get(tuple(table.ref.parts))
        return set() if table_id is None else served_of(table_id)

    return _columns


async def _registered_ids(state: Any) -> dict[tuple[str, ...], int]:
    """Each registered table's id by its address (source, schema, table): how a snapshot table
    names the registered table it is."""
    from sqlalchemy import select

    from provisa.core.schema_org import registered_tables as rt

    assert state.model_db is not None  # the org's model store is bound with its runtime
    async with state.model_db.acquire() as conn:
        rows = (
            await conn.execute_core(
                select(rt.c.id, rt.c.source_id, rt.c.schema_name, rt.c.table_name)
            )
        ).fetchall()
    return {(r.source_id, r.schema_name, r.table_name): r.id for r in rows}


async def entry_profiles(
    state: Any, snapshot: "MetadataSnapshot", role: str
) -> "list[TableProfile]":
    """REQ-1953: the latest profile of each product member ``snapshot`` publishes, as ``role``
    (the role its catalog is published as, REQ-2152) reads it -- the profile a product shows that
    role (REQ-2180). Every table of ``snapshot`` is registered: ``for_role`` keeps none it cannot
    address."""
    from provisa.api.metadata_export.profiles import published_profiles
    from provisa.core import offer_profiles
    from provisa.security.meta_role import acting_roles

    roles = frozenset(acting_roles(state, role))
    ids = await _registered_ids(state)
    assert state.model_db is not None  # the org's model store is bound with its runtime
    async with state.model_db.acquire() as conn:

        async def latest(table: "TableAsset") -> "offer_profiles.Profile | None":
            return await offer_profiles.latest(conn, state, ids[tuple(table.ref.parts)], roles)

        return await published_profiles(snapshot, latest)


async def publish_snapshot(
    org_id: str, *, trigger: str, only: str | None = None
) -> dict[str, PublishResult]:
    """Publish the org's full metadata snapshot to every data catalog entry that exports, by entry
    id (REQ-2118: one snapshot, each entry in turn), or to the one entry ``only`` (REQ-2247).
    ``trigger`` is what started it (``catalog_sync_run.TRIGGERS``), kept with each entry's run.

    The single publish path: the admin's **Publish now**, the event drain and the scheduled
    reconcile all arrive here, so what a reconcile sends is what the admin saw it send —
    and the REQ-1389 binding lifecycle (load stored vendor ids before, persist captured
    ones after) rides every trigger for the same reason.

    One publish of an org runs at a time, on every process of the deployment: the scheduled
    reconcile firing during a **Publish now** sent the same catalog two snapshots at once, and
    Atlas answered the concurrent creates of one typedef, glossary and entity with 409 and 500.

    What stops the publish is raised, and recorded as the failed run of each entry it did not
    reach: a run that fails quietly leaves a catalog drifting with nothing to say so.
    """
    from provisa.api.app import state
    from provisa.core.request_context import reset_current_org, set_current_org

    token = set_current_org(org_id)
    try:
        _, targets = await _export_config(org_id, only=only)
        model_db = state.model_db
        assert model_db is not None  # _export_config refuses without one
        run = _ExportRun(trigger, datetime.now(timezone.utc))
        results: dict[str, PublishResult] = {}
        try:
            async with model_db.advisory_lock(publish_lock_key(org_id), hold_s=_PUBLISH_HOLD_S):
                # Read under the lock: a publish that waited sends the snapshot of its own moment.
                snapshot = await org_snapshot(org_id)
                async with model_db.acquire() as conn:
                    # REQ-2294: recorded before it is sent, so a URI a catalog took from a publish
                    # that then failed is still an alias after the next rename.
                    held = await exported_uri.load(conn)
                    await exported_uri.record(conn, advance(held, published_objects(snapshot)))
                await _publish_targets(state, model_db, snapshot, targets, run, results)
        except Exception as exc:
            for target in targets:
                if target.id not in results:
                    stopped = _not_sent(target, client_text(f"{type(exc).__name__}: {exc}"))
                    await _record_publish(model_db, target.id, stopped, (), run)
            raise
        return results
    finally:
        reset_current_org(token)


#: "MDXP" as ASCII: the high half of the key of an org's publish lock (the low half is the org).
_PUBLISH_LOCK_CLASS = 0x4D445850

#: REQ-2006: the longest one publish of an org holds its lock. It sends a whole snapshot to every
#: catalog over the network, so it is bounded by the hour, not by a control-plane block's minutes.
_PUBLISH_HOLD_S = 3600.0


def publish_lock_key(org_id: str) -> int:
    """The advisory lock key of ``org_id``'s publish: one per org, so orgs publish in parallel."""
    return (_PUBLISH_LOCK_CLASS << 32) | zlib.crc32(org_id.encode())


@dataclasses.dataclass(frozen=True)
class _ExportRun:  # REQ-2247
    """What started a publish and when: kept with the run of each entry it reaches."""

    trigger: str
    started_at: datetime


def _not_sent(target: MetadataExportTarget, message: str) -> PublishResult:
    """The outcome of an entry whose whole publish ``message`` stopped, reported against itself."""
    return PublishResult(
        provider_name=target.provider,
        errors=[AssetError(asset=AssetRefStub(target.id), message=message)],
    )


async def _publish_targets(
    state: Any,
    model_db: Any,
    snapshot: "MetadataSnapshot",
    targets: list[MetadataExportTarget],
    run: _ExportRun,
    results: dict[str, PublishResult],
) -> None:
    """Publish ``snapshot`` to each of ``targets`` in turn, putting each one's outcome in
    ``results`` by entry id once it is recorded (see publish_snapshot)."""
    from provisa.core.repositories import catalog_binding, catalog_exchange

    for target in targets:
        if target.role is None:
            # REQ-2152 (Q1): a catalog is published as a role; one naming none is sent nothing.
            unsent = _not_sent(
                target,
                f"catalog {target.id!r} names no role to publish as: set the role whose reads it "
                "is sent",
            )
            # REQ-2259: nothing was sent, so no product has an outcome; the entry's failure is kept.
            await _record_publish(model_db, target.id, unsent, (), run)
            results[target.id] = unsent
            continue
        exporter = metadata_export(target)
        try:
            published = await for_entry(state, snapshot, target.domains, target.role)
            if exporter.needs_export_views:
                # REQ-1912: the org (bound above) and the replica-served decision are worked out
                # here, by the one decision the reconcile and the reads use, and passed in.
                from provisa.federation.replica_routing import export_view_addresses

                exporter.export_views = await export_view_addresses(state)
        except Exception as exc:
            # REQ-2375: what one entry is sent is read as its own role. A read of it that fails is
            # that entry's failure, and the entries after it are still published.
            logger.exception("catalog %s: what it is sent could not be read", target.id)
            unsent = _not_sent(
                target, f"what it is sent could not be read: {client_text(str(exc))}"
            )
            await _record_publish(model_db, target.id, unsent, (), run)
            results[target.id] = unsent
            continue
        async with model_db.acquire() as conn:
            # REQ-1389: hand the provider the vendor ids captured by its earlier publishes,
            # so a physically re-addressed asset rebinds the SAME catalog entity instead of
            # trusting the vendor's name-keyed upsert. Kept per target (REQ-2118).
            exporter.stored_bindings = await catalog_binding.load_bindings(conn, target.id)
        sent = _for_target(published, exporter)
        try:
            result = await exporter.publish(sent)
        except httpx.HTTPStatusError as exc:
            # A refusal the adapter does not report per asset (its token, a listing) is the
            # target's failure, named by the request and the catalog's answer, rather than
            # a 500 that names neither and stops the targets after it.
            result = _not_sent(
                target,
                f"{exc.request.method} {exc.request.url}: HTTP "
                f"{exc.response.status_code}: {exc.response.text[:500]}",
            )
        if result.ok and not exporter.binds_products:
            # REQ-1634 STATUS: what this target now holds, so a retirement reaches it later.
            for product in sent.data_products:
                result.bindings.setdefault(product.semantic_uri, (product.id, product.name))
        if result.bindings:
            async with model_db.acquire() as conn:
                await catalog_binding.upsert_bindings(conn, target.id, result.bindings)
                # What this publish captured is current, though it may name no snapshot
                # asset (a term relationship Purview lists with no author, REQ-1389).
                await catalog_binding.remove_stale_bindings(
                    conn, target.id, keep_uris=_snapshot_uris(published) | set(result.bindings)
                )
        if result.ok:
            # REQ-2247: what this publish sent is the value last exchanged with the entry, of what
            # is in service: an ending's mark is no value of Provisa's.
            async with model_db.acquire() as conn:
                await catalog_exchange.record(
                    conn,
                    target.id,
                    "export",
                    ((v.kind, v.object, v.value) for v in provisa_values(published).values()),
                    decided_by=catalog_exchange.PUBLISH,
                )
        # REQ-2375: everything else was sent and is kept as sent; the rules that could not be read
        # are this entry's failure.
        result.errors.extend(
            AssetError(asset=r.view, message=f"its record rules could not be read: {r.failure}")
            for r in published.record_rules
            if r.failure is not None
        )
        await _record_publish(model_db, target.id, result, sent.data_products, run)
        results[target.id] = result


def _refused(error: AssetError, product: "DataProductAsset") -> bool:
    """Whether ``error`` is the catalog's refusal of ``product``: its own ref, or a target-side
    stub named after it (Snowflake Horizon reports a product by its name)."""
    if isinstance(error.asset, AssetRefStub):
        return error.asset.name == product.name
    return error.asset.kind == AssetKind.DATA_PRODUCT and error.asset.parts == (product.id,)


def product_outcomes(
    entry_id: str, result: PublishResult, products: "Iterable[DataProductAsset]"
) -> tuple[str | None, list[ProductOutcome]]:  # REQ-2259
    """The error that stopped the whole entry ``entry_id`` (reported against the entry itself),
    and each sent product's outcome: failed with the entry's error, or with the catalog's refusal
    of it, else published."""
    entry_errors = [
        e.message
        for e in result.errors
        if isinstance(e.asset, AssetRefStub) and e.asset.name == entry_id
    ]
    entry_error = "; ".join(entry_errors) if entry_errors else None
    outcomes: list[ProductOutcome] = []
    for product in products:
        refusals = [e.message for e in result.errors if _refused(e, product)]
        error = entry_error if entry_error is not None else ("; ".join(refusals) or None)
        outcomes.append(
            ProductOutcome(
                product_id=product.id,
                outcome=catalog_publish.PUBLISHED
                if error is None
                else catalog_publish.PRODUCT_FAILED,
                error=error,
            )
        )
    return entry_error, outcomes


async def _record_publish(
    model_db: Any,
    entry_id: str,
    result: PublishResult,
    products: "Iterable[DataProductAsset]",
    run: _ExportRun,
) -> None:
    """Keep this publish of ``entry_id``: each sent product's outcome in it (REQ-2259), and the
    entry's Export run, with what it published and what the catalog rejected (REQ-2247)."""
    entry_error, outcomes = product_outcomes(entry_id, result, products)
    async with model_db.acquire() as conn, conn.transaction():
        await catalog_sync_run.record(
            conn,
            entry_id,
            "export",
            trigger=run.trigger,
            outcome=catalog_sync_run.OK if result.ok else catalog_sync_run.FAILED,
            applied=[{"kind": kind, "count": n} for kind, n in result.published.items()],
            # The catalog's own words, as they came: the page's read tells them (client_value).
            held=[{"object": e.asset.fqn(), "reason": e.message} for e in result.errors],
            started_at=run.started_at,
            error=entry_error,
        )
        await catalog_publish.record(
            conn,
            entry_id,
            outcome=catalog_publish.OK if result.ok else catalog_publish.FAILED,
            products=outcomes,
            error=entry_error,
        )


async def for_entry(
    state: Any, snapshot: "MetadataSnapshot", domains: list[str], role: str
) -> "MetadataSnapshot":
    """What an entry is published, and what its catalog is read back for: its domains' tables and
    data products alone (REQ-2122), and only what the role it is published as reads (REQ-2152),
    with the latest profile of each product member it keeps, as that role reads it (REQ-1953), and
    the rules the rows of each entity's records it keeps belong by (REQ-2375)."""
    published = for_role(
        for_domains(snapshot, domains), await role_reader(state, role), role_reach(state, role)
    )
    published = definitions_withheld(state, published, role)
    return dataclasses.replace(
        published,
        profiles=await entry_profiles(state, published, role),
        record_rules=await entry_record_rules(state, published, role, domains),
    )


def definitions_withheld(state: Any, snapshot: "MetadataSnapshot", role: str) -> "MetadataSnapshot":
    """``snapshot`` with no transform text of a view whose definition ``role`` is not shown
    (REQ-2426): each lineage edge into such a view keeps its ends and loses its transforms, which
    are the view's SQL expressions."""
    from provisa.api.view_definitions import withheld_views

    if not any(e.transforms for e in snapshot.lineage):
        return snapshot  # no transform text to cut: the role's views need not be judged
    hidden = withheld_views(state, role)
    if not hidden:
        return snapshot
    refs = {
        (t["source_id"], t["schema_name"], t["table_name"])
        for t in state.tables
        if int(t["id"]) in hidden
    }
    return dataclasses.replace(
        snapshot,
        lineage=[
            dataclasses.replace(e, transforms=()) if tuple(e.downstream.parts[:3]) in refs else e
            for e in snapshot.lineage
        ],
    )


async def entry_snapshot(org_id: str, domains: list[str], role: str) -> "MetadataSnapshot":
    """The snapshot one entry is published, built for ``org_id`` (REQ-2247: the import review
    compares the catalog with exactly what the entry is sent)."""
    from provisa.api.app import state
    from provisa.core.request_context import reset_current_org, set_current_org

    token = set_current_org(org_id)
    try:
        return await for_entry(state, await org_snapshot(org_id), domains, role)
    finally:
        reset_current_org(token)


@read_as(SystemReader.METADATA_EXPORT)  # REQ-203
async def reconcile_entry(org_id: str, entry_id: str) -> PublishResult | None:
    """The scheduled full publish to one entry (REQ-1072, REQ-2247): what its export schedule
    fires.

    An entry whose Export was turned off or that was removed, and an org that is unentitled, is not
    an error on this path (the job fires on a schedule nobody re-armed for that state), so it is
    logged and skipped. Anything else is logged with its traceback and re-raised, because a
    reconcile that fails quietly leaves a catalog drifting with nothing to say so.
    """
    try:
        results = await publish_snapshot(org_id, only=entry_id, trigger=catalog_sync_run.SCHEDULE)
    except (ExportNotAllowed, SyncDirectionOff) as exc:
        logger.debug("metadata export reconcile skipped: %s", exc)
        return None
    except Exception:
        logger.exception("metadata export reconcile failed for org %s to %s", org_id, entry_id)
        raise
    result = results[entry_id]
    if not result.ok:
        logger.warning(
            "metadata export reconcile for org %s to %s published %d assets with %d rejected: %s",
            org_id,
            entry_id,
            result.total_published(),
            len(result.errors),
            "; ".join(f"{e.asset.fqn()}: {e.message}" for e in result.errors[:5]),
        )
    return result


async def drain(
    conn: Any, org_id: str, *, now: datetime | None = None
) -> dict[str, PublishResult] | None:
    """Claim this org's pending metadata-change work, publish, and complete it (REQ-1072).

    Returns None when there was nothing to claim. A publish that fails leaves the work items
    claimed and un-completed, so the REQ-959 reaper returns them to unclaimed once the lease
    lapses and the next drain retries them — a failed publish is never completed away.

    A completion that loses the ownership CAS means a peer reclaimed the work mid-publish. The
    peer will publish the same snapshot to the same fully-qualified names, so the catalog still
    converges; what must not happen is this process reporting work it no longer owns as done.
    """
    at = now or datetime.now(timezone.utc)
    claimed = await queue.claim(
        conn, dependent_table=EGRESS_TARGET, processor_name=PROCESSOR_NAME, now=at
    )
    if not claimed:
        return None
    results = await publish_snapshot(org_id, trigger=catalog_sync_run.CHANGE)
    rejected = {t: r for t, r in results.items() if not r.ok}
    if rejected:
        logger.warning(
            "metadata export publish for org %s rejected assets at %s; %d work items stay "
            "claimed for the reaper",
            org_id,
            ", ".join(f"{t} ({len(r.errors)})" for t, r in rejected.items()),
            len(claimed),
        )
        return results
    for event_id in claimed:
        await queue.complete(
            conn,
            event_id=event_id,
            dependent_table=EGRESS_TARGET,
            processor_name=PROCESSOR_NAME,
            now=at,
        )
    return results


@read_as(SystemReader.METADATA_EXPORT)  # REQ-203
async def drain_org(org_id: str) -> dict[str, PublishResult] | None:
    """The scheduled drain for one org — what the interval job fires."""
    from provisa.api.app import state
    from provisa.core.request_context import reset_current_org, set_current_org

    token = set_current_org(org_id)
    try:
        tenant_db = state.tenant_db
        if tenant_db is None:
            return None
        async with tenant_db.acquire() as conn:
            return await drain(conn, org_id)
    except ExportNotAllowed as exc:
        # The org stopped publishing between the job being armed and this fire. Its work items
        # stay unclaimed until the config comes back or the job is disarmed.
        logger.debug("metadata export drain skipped: %s", exc)
        return None
    finally:
        reset_current_org(token)


def drain_job_id(org_id: str) -> str:
    # It ends in the org, as every job a deleted org's schedule is cleared of does
    # (scheduler.jobs.unschedule_org).
    return f"metadata_export:drain:org_{org_id}"


async def register_org_jobs(scheduler: AsyncIOScheduler, org_id: str) -> None:
    """Arm, or re-arm, this org's publish jobs (REQ-1072): the drain of its changes, and one
    scheduled publish per entry that has an export schedule (REQ-2247).

    Called at startup for every built org and again whenever the org's entries are saved, on this
    server or another, so a changed schedule or a newly-configured target takes effect without a
    restart. An org that may not publish has every one of them removed rather than left armed: a
    job that fires only to skip reports a schedule the org does not have.
    """
    from provisa.api.metadata_export import entry_schedules
    from provisa.core.request_context import reset_current_org, set_current_org

    token = set_current_org(org_id)
    try:
        await _report_org_wide_schedule(org_id)
        catalogs, targets = await _export_config(org_id)
    except ExportNotAllowed:
        if scheduler.get_job(drain_job_id(org_id)) is not None:
            scheduler.remove_job(drain_job_id(org_id))
        entry_schedules.arm(scheduler, org_id, "export", reconcile_entry, {})
        return
    finally:
        reset_current_org(token)

    from apscheduler.triggers.interval import IntervalTrigger

    if scheduler.get_job(drain_job_id(org_id)) is None:  # armed already, its next run stands
        scheduler.add_job(
            drain_org,
            trigger=IntervalTrigger(seconds=DRAIN_SECONDS),
            args=[org_id],
            id=drain_job_id(org_id),
            name=drain_job_id(org_id),
            # One publish at a time per org: overlapping drains would send two snapshots of
            # different vintages to the same catalog with no ordering between them.
            max_instances=1,
            coalesce=True,
        )
    scheduled = catalogs.scheduled("export")
    entry_schedules.arm(scheduler, org_id, "export", reconcile_entry, scheduled)
    logger.info(
        "metadata export publishing armed for org %s: drain every %ds to %s; scheduled: %s",
        org_id,
        DRAIN_SECONDS,
        ", ".join(t.id for t in targets),
        ", ".join(f"{entry_id} {cron}" for entry_id, cron in scheduled.items()) or "none",
    )


async def _report_org_wide_schedule(org_id: str) -> None:
    """Say, by name, that ``org_id`` still holds the former organisation-wide export schedule in its
    settings. It runs nothing; the next save of the Syncing page removes it (``set_syncing``).
    Called with the org bound."""
    from provisa.api.app import state
    from provisa.core.org_settings import resolve_org_config

    if state.model_db is None:
        return  # no settings are held: _export_config refuses this org by name
    if (await resolve_org_config(state.model_db)).get("metadata_export"):
        logger.error(
            "org %s: %s The stored setting is removed when the Syncing page is next saved.",
            org_id,
            ORG_WIDE_EXPORT_SCHEDULE_REMOVED,
        )


async def register_all_orgs(scheduler: AsyncIOScheduler) -> None:
    """Arm the publish jobs for every org this process has a runtime for."""
    from provisa.api.app import state

    for org_id in state.org_registry.all_org_ids():
        await register_org_jobs(scheduler, org_id)
