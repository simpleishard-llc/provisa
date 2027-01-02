# Copyright (c) 2026 Kenneth Stott
# Canary: 9389d2bc-ca65-4f37-bf97-8e9f5fb5db18
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The Syncing page's surface (REQ-2247, REQ-2122, REQ-1072, REQ-1074).

One list of entries, each an outside system kept in sync with Provisa: a data catalog (its
provider, endpoint, credentials and the domains that work with it), an ontology, or a custom
system. Each entry states its direction (Export, Import or both), and a data catalog carries its
export settings: the role it publishes as, the DataZone project and the Delta Share option. The
description pick list, Refresh from catalog and the lock read a data catalog through the same entry.

Credentials are write-only (REQ-1074): the read reports whether each is set, a credential left out
of a write keeps the one held, and one sent empty clears it. The connection test is the provider's
own health check, the one the export runs.

An entry's review lists its differences with its catalog and applies a steward's decisions on them
(``syncing_review``); taking Provisa's side runs the entry's publish, so it is gated the same way.

An entry may carry a schedule for each direction it syncs in (``export_cron``, ``import_cron``); a
schedule of a direction the entry does not sync in, or one that is not a crontab, is refused naming
the field. Publish now and Run import now run one Export or Import as the schedule does, and each
entry's read carries its last run in each direction: when, what started it, its outcome, and what an
Export published and the catalog rejected, or what an Import applied and held with why.

Publishing is premium-gated (REQ-1073): Publish now, turning an entry's Export on and changing its
export settings or its export schedule are refused below the entitled tier. A direction that is off
never runs: Publish now refuses an entry that does not export.

Every publish is recorded with each data product's outcome in it (REQ-2259): each entry's read
carries its products' latest outcomes, and the Data Products list reads every product's through
``GET /admin/syncing/product-status``, which asks ``data_product_read``.
"""

# Requirements: REQ-1068, REQ-1072, REQ-1073, REQ-1074, REQ-2118, REQ-2122, REQ-2152, REQ-2247, REQ-2259

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Query, Request
from pydantic import ValidationError

from provisa.api.admin._guards import require_active_org_id
from provisa.api.admin._platform_guard import require_org_settings
from provisa.api.admin.capabilities import require_capability_request
from provisa.api.errors import ApiError
from provisa.api.catalog_import import (
    GlossaryListingFailed,
    GlossaryListingUnsupported,
    catalog_reader,
)
from provisa.api.metadata_export import metadata_export
from provisa.api.metadata_export.provider import PublishResult
from provisa.api.metadata_export.registry import beta_providers, registered_providers
from provisa.control_plane.entitlements import (
    EntitlementError,
    Feature,
    UnknownTierError,
    min_tier,
)
from provisa.core.models import (
    ORG_WIDE_EXPORT_SCHEDULE_REMOVED,
    SYNC_SCHEDULE_FIELDS,
    CatalogConnection,
    CatalogsConfig,
    SyncRunDirection,
)
from provisa.security import sandbox_egress  # REQ-2006
from provisa.api.engine_error_names import client_text, client_value

router = APIRouter()

# Where the entries are kept in the org's settings.
CONFIG_KEY = "catalogs"
# Where an org's settings held the organisation-wide export schedule: no longer a setting (REQ-2247).
REMOVED_SCHEDULE_KEY = "metadata_export"

# An entry's credential fields, which the read reports as set/not-set and never returns.
SECRET_FIELDS = (
    "api_key",
    "token",
    "entra_client_secret",
    "google_service_account_json",
    "aws_access_key_id",
    "aws_secret_access_key",
)

# An entry's export settings: what a metadata export target carried, and the schedule of its Export
# (REQ-2247).
EXPORT_FIELDS = ("role", "datazone_project_id", "delta_share", "export_cron")

# Everything else of an entry the page edits, returned as held.
PLAIN_FIELDS = (
    "id",
    "type",
    "direction",
    "provider",
    "endpoint",
    "auth_mode",
    "username",
    "entra_tenant_id",
    "entra_client_id",
    "gcp_project",
    "gcp_location",
    "aws_region",
    "datazone_domain_id",
    "timeout_seconds",
    "domains",
    # REQ-2247: the schedule of the entry's Import.
    "import_cron",
    *EXPORT_FIELDS,
)


def _model_db():
    """The org's model store, where its settings are kept, or a 503."""
    from provisa.api.app import state

    if state.model_db is None:
        raise ApiError(503, "syncing.database_not_connected", "Database not connected")
    return state.model_db


async def stored_settings() -> dict[str, Any]:
    """The org's settings as resolved: the deployment's with the org's own over them."""
    from provisa.core.org_settings import resolve_org_config

    return await resolve_org_config(_model_db())


def catalogs_config(settings: dict[str, Any]) -> CatalogsConfig:
    """The org's entries, or a 400 naming what is wrong with them."""
    try:
        return CatalogsConfig(catalogs=list(settings.get(CONFIG_KEY) or []))
    except ValidationError as exc:
        raise ApiError(400, "syncing.invalid", str(exc)) from exc


async def _require_entitled(org_id: str) -> None:
    """REQ-1073: refuse publishing below the premium tier."""
    from provisa.control_plane.entitlements import require_feature

    try:
        await require_feature(org_id, Feature.METADATA_EXPORT)
    except EntitlementError as exc:
        raise ApiError(403, "metadata_export.not_entitled", str(exc)) from exc
    except (KeyError, UnknownTierError) as exc:
        raise ApiError(
            403,
            "metadata_export.tier_unknown",
            f"org {org_id!r} has no resolvable tier, so the feature cannot be entitled",
        ) from exc


async def _is_entitled(org_id: str) -> bool:
    """Whether the org may publish -- the flag the page renders its gate from."""
    try:
        await _require_entitled(org_id)
    except ApiError:
        return False
    return True


def _view(
    entry: CatalogConnection,
    last_run: dict[str, Any] | None,
    last_import: dict[str, Any] | None,
    products: list[dict[str, Any]],
) -> dict[str, Any]:
    return {
        **{name: getattr(entry, name) for name in PLAIN_FIELDS},
        **{f"{name}_set": bool(getattr(entry, name).get_secret_value()) for name in SECRET_FIELDS},
        "last_run": last_run,
        "last_import": last_import,
        # REQ-2259: each data product's latest outcome on this entry, from the recorded publishes.
        "products": products,
    }


def _product_status_view(status: Any) -> dict[str, Any]:
    """One data product's latest outcome on one entry (``catalog_publish.ProductStatus``)."""
    return {
        "entry": status.entry,
        "product_id": status.product_id,
        "outcome": status.outcome,
        "error": client_value(status.error),
        "published_at": status.published_at.isoformat(),
    }


async def _product_statuses(entries: list[CatalogConnection]) -> list[dict[str, Any]]:
    """REQ-2259: each data product's latest outcome on each data catalog that exports."""
    from provisa.core.repositories import catalog_publish

    exporting = [e.id for e in entries if e.type == "data_catalog" and e.exports]
    if not exporting:
        return []
    async with _model_db().acquire() as conn:
        statuses = await catalog_publish.product_statuses(conn, entries=exporting)
    return [_product_status_view(s) for s in statuses]


def _export_run_view(entry: CatalogConnection, run: Any) -> dict[str, Any]:
    """One recorded Export run (``catalog_sync_run.SyncRun``) as the page shows it: the outcome
    Publish now answers with (:func:`_outcome`), and what started it and when."""
    published = {item["kind"]: item["count"] for item in run.applied}
    return {
        "id": entry.id,
        "provider": entry.provider,
        "ok": run.outcome == "ok",
        "published": published,
        "total_published": sum(published.values()),
        "errors": client_value(
            [{"asset": item["object"], "message": item["message"]} for item in run.held]
        ),
        "trigger": run.trigger,
        "started_at": run.started_at.isoformat(),
        "finished_at": run.finished_at.isoformat(),
    }


def _run_view(run: Any) -> dict[str, Any]:
    """One recorded Import run (``catalog_sync_run.SyncRun``) as the page shows it."""
    return {
        "trigger": run.trigger,
        "outcome": run.outcome,
        "applied": run.applied,
        "held": run.held,
        "error": client_value(run.error),
        "started_at": run.started_at.isoformat(),
        "finished_at": run.finished_at.isoformat(),
    }


async def _last_runs(
    entries: list[CatalogConnection],
) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    """The last recorded Export run and the last Import run of each data catalog that has one, by
    entry id, whichever server ran it (REQ-2247)."""
    from provisa.core.repositories import catalog_sync_run

    exports: dict[str, dict[str, Any]] = {}
    imports: dict[str, dict[str, Any]] = {}
    catalogs = [e for e in entries if e.type == "data_catalog"]
    if not catalogs:
        return exports, imports
    async with _model_db().acquire() as conn:
        for entry in catalogs:
            exported = await catalog_sync_run.last(conn, entry.id, "export")
            if exported is not None:
                exports[entry.id] = _export_run_view(entry, exported)
            imported = await catalog_sync_run.last(conn, entry.id, "import")
            if imported is not None:
                imports[entry.id] = _run_view(imported)
    return exports, imports


#: The refusals of a direction's schedule: the entry does not sync that way, and not a crontab.
_SCHEDULE_REFUSALS: dict[SyncRunDirection, tuple[str, str]] = {
    "export": ("syncing.export_cron_not_exporting", "syncing.export_cron_invalid"),
    "import": ("syncing.import_cron_not_importing", "syncing.import_cron_invalid"),
}


def _check_schedule(entry: dict[str, Any], direction: SyncRunDirection) -> None:
    """REQ-2247: refuse a direction's schedule naming the field, so the page shows it on the field.
    The model refuses the same entry; this names which field and why, by code."""
    from provisa.core.cron import cron_trigger

    field = SYNC_SCHEDULE_FIELDS[direction]
    off, invalid = _SCHEDULE_REFUSALS[direction]
    cron = entry.get(field)
    if not cron:
        return
    entry_id = str(entry.get("id"))
    if entry.get("type") != "data_catalog" or entry.get("direction") not in (direction, "both"):
        raise ApiError(
            400,
            off,
            f"entry {entry_id!r} does not {direction}, so it has no {direction} schedule",
            entry=entry_id,
            field=field,
        )
    try:
        cron_trigger(str(cron))
    except ValueError as exc:
        raise ApiError(
            400,
            invalid,
            f"the {direction} schedule of {entry_id!r} is not a crontab: {exc}",
            entry=entry_id,
            field=field,
            cron=str(cron),
        ) from exc


def _merged(stored: list[dict[str, Any]], sent: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The entries as sent, each credential left out of the body kept from the stored entry of the
    same id. An entry left out of the body is removed."""
    by_id = {c.get("id"): c for c in stored}
    merged = []
    for entry in sent:
        prior = by_id.get(entry.get("id"), {})
        merged.append(
            {
                **{name: entry[name] for name in PLAIN_FIELDS if name in entry},
                **{
                    name: entry[name] if name in entry else prior.get(name, "")
                    for name in SECRET_FIELDS
                },
            }
        )
    return merged


def _publishes_differently(entry: CatalogConnection, prior: CatalogConnection | None) -> bool:
    """Whether saving ``entry`` turns its Export on or changes what it is published as."""
    if entry.type != "data_catalog" or not entry.exports:
        return False
    if prior is None or not prior.exports:
        return True
    return any(getattr(entry, name) != getattr(prior, name) for name in EXPORT_FIELDS)


async def _domain_ids() -> set[str]:
    from provisa.core.repositories import domain as domain_repo

    async with _model_db().acquire() as conn:
        return {d["id"] for d in await domain_repo.list_all(conn)}


def _caller_scope(request: Request) -> Any:
    import types

    from provisa.api.admin.catalog_scope import catalog_scope

    return catalog_scope(types.SimpleNamespace(context={"request": request}))


def _publishable_roles(request: Request) -> list[str]:
    from provisa.api.admin.read_rights import role_within
    from provisa.api.app import state

    scope = _caller_scope(request)
    return sorted(r for r in (getattr(state, "roles", None) or {}) if role_within(state, scope, r))


def _outcome(entry_id: str, result: PublishResult) -> dict[str, Any]:
    return {
        "id": entry_id,
        "provider": result.provider_name,
        "ok": result.ok,
        "published": dict(result.published),
        "total_published": result.total_published(),
        "errors": client_value(
            [{"asset": e.asset.fqn(), "message": e.message} for e in result.errors]
        ),
    }


@router.get("/admin/syncing")
async def get_syncing(request: Request) -> dict:  # REQ-2247, REQ-2122
    """The org's entries, credentials reported as set/not-set, each with its last run in each
    direction, and what the page offers: the providers and the roles an entry may publish as."""
    require_org_settings(request)
    org_id = require_active_org_id(request)
    settings = await stored_settings()
    config = catalogs_config(settings)
    exports, imports = await _last_runs(config.catalogs)
    products: dict[str, list[dict[str, Any]]] = {}
    for status in await _product_statuses(config.catalogs):
        products.setdefault(status["entry"], []).append(status)
    return {
        "entitled": await _is_entitled(org_id),
        "required_tier": min_tier(Feature.METADATA_EXPORT).value,
        "providers": sorted(registered_providers()),
        "beta_providers": beta_providers(),
        # REQ-2152 (Q8): the roles an entry may be published as -- those whose reads the caller
        # holds too.
        "publishable_roles": _publishable_roles(request),
        "entries": [
            _view(c, exports.get(c.id), imports.get(c.id), products.get(c.id, []))
            for c in config.catalogs
        ],
    }


@router.get("/admin/syncing/product-status")
async def product_status(request: Request) -> dict:  # REQ-2259
    """Each data product's sync status: its latest outcome on every data catalog that exports, from
    the recorded publishes, with when that publish ran. Read by the Data Products list, so it asks
    what reading a data product asks (``data_product_read``), not the Syncing page's right."""
    require_capability_request(request, "data_product_read")
    require_active_org_id(request)
    config = catalogs_config(await stored_settings())
    products: dict[str, list[dict[str, Any]]] = {}
    for status in await _product_statuses(config.catalogs):
        products.setdefault(status["product_id"], []).append(status)
    return {"products": products}


@router.put("/admin/syncing")
async def set_syncing(request: Request) -> dict:  # REQ-2247, REQ-2122, REQ-1072
    """Keep the org's entries as sent. Refused by name: an entry the model refuses, a data catalog
    for a domain the org does not have, an entry published as a role reading more than its saver,
    the former organisation-wide export schedule, and -- below the entitled tier -- turning an
    entry's Export on or changing its export settings or export schedule."""
    require_org_settings(request)
    org_id = require_active_org_id(request)
    from provisa.api.admin.read_rights import role_within
    from provisa.api.app import state
    from provisa.core.org_settings import write_org_overrides
    from provisa.core.request_context import active_env

    body = await request.json()
    if "reconcile_cron" in body:
        raise ApiError(400, "syncing.reconcile_cron_removed", ORG_WIDE_EXPORT_SCHEDULE_REMOVED)
    settings = await stored_settings()
    prior = catalogs_config(settings).by_id()
    merged = _merged(list(settings.get(CONFIG_KEY) or []), list(body.get("entries") or []))
    for sent in merged:
        for direction in SYNC_SCHEDULE_FIELDS:
            _check_schedule(sent, direction)
    config = catalogs_config({CONFIG_KEY: merged})
    known = await _domain_ids()
    for entry in config.catalogs:
        if entry.endpoint:
            # REQ-2006: a held org's catalog endpoint is a public destination; refused by name.
            sandbox_egress.require_endpoint_url_allowed(entry.endpoint)
        unknown = sorted(set(entry.domains) - known)
        if unknown:
            raise ApiError(
                400,
                "catalogs.unknown_domain",
                f"catalog {entry.id!r} is assigned to domains the organization does not have: "
                f"{', '.join(unknown)}",
                catalog=entry.id,
                domains=", ".join(unknown),
            )
    if any(_publishes_differently(e, prior.get(e.id)) for e in config.catalogs):
        await _require_entitled(org_id)
    # REQ-2152 (Q8): an entry is published only as a role whose reads the saver holds too -- what
    # you cannot read, you cannot give. A role someone else saved is not re-judged. Refused naming
    # no column.
    scope = _caller_scope(request)
    for entry in config.catalogs:
        was = prior.get(entry.id)
        if entry.role is not None and (was is None or was.role != entry.role):
            if not role_within(state, scope, entry.role):
                raise ApiError(
                    403,
                    "metadata_export.role_beyond_reads",
                    f"A catalog can be published as role {entry.role!r} only by someone who reads "
                    "everything that role reads",
                    role=entry.role,
                )
    updates: dict[str, Any] = {CONFIG_KEY: merged}
    if settings.get(REMOVED_SCHEDULE_KEY):
        # REQ-2247: the schedule an org kept for every entry runs nothing; each entry now has its
        # own, so this save of them takes the old one away.
        updates[REMOVED_SCHEDULE_KEY] = None
    identity = getattr(request.state, "identity", None)
    await write_org_overrides(
        _model_db(), updates, updated_by=getattr(identity, "user_id", "anonymous")
    )
    # REQ-1072, REQ-2247: re-arm this org's sync jobs against what was just saved, so a changed
    # schedule or an entry whose Export was turned on takes effect now. Every other server does the
    # same when it reads the saved settings (model_reload.reload_org_settings).
    from provisa.api.model_reload import reschedule_syncing

    await reschedule_syncing(org_id, active_env())
    return {"success": True, "entries": [c.id for c in config.catalogs]}


def _entry(settings: dict[str, Any], entry_id: str) -> CatalogConnection:
    entry = catalogs_config(settings).by_id().get(entry_id)
    if entry is None:
        raise ApiError(404, "syncing.not_found", f"There is no entry {entry_id!r}", entry=entry_id)
    return entry


@router.post("/admin/syncing/{entry_id}/health")
async def check_entry(request: Request, entry_id: str) -> dict:  # REQ-2122
    """Test one data catalog's connection with its provider's health check, the export's own."""
    require_org_settings(request)
    require_active_org_id(request)
    entry = _entry(await stored_settings(), entry_id)
    if entry.type != "data_catalog":
        raise ApiError(
            400, "syncing.no_connection", f"{entry_id!r} has no connection", entry=entry_id
        )
    try:
        await metadata_export(entry.export_target()).health()
    except Exception as exc:  # noqa: BLE001 - allow-blind-except: the message IS the answer
        # The provider raises whatever its transport raised; the admin needs that text to tell a
        # wrong address from a refused credential, so it is reported rather than classified.
        return {
            "id": entry_id,
            "provider": entry.provider,
            "ok": False,
            "error": client_text(f"{type(exc).__name__}: {exc}"),
        }
    return {"id": entry_id, "provider": entry.provider, "ok": True}


async def _publish(org_id: str, only: str | None) -> dict[str, Any]:
    """The publish the drain and the reconcile run (REQ-1072), so what an admin sees is what the
    scheduled paths send; each entry's outcome is recorded as its last Export run."""
    from provisa.api.metadata_export.publishing import ExportNotAllowed, publish_snapshot
    from provisa.core.repositories import catalog_sync_run

    try:
        results = await publish_snapshot(org_id, only=only, trigger=catalog_sync_run.MANUAL)
    except ExportNotAllowed as exc:
        raise ApiError(400, "syncing.nothing_exports", str(exc)) from exc
    outcomes = [_outcome(entry_id, result) for entry_id, result in results.items()]
    return {"ok": all(o["ok"] for o in outcomes), "entries": outcomes}


@router.post("/admin/syncing/publish")
async def publish_all(request: Request) -> dict:  # REQ-1072, REQ-1074
    """Publish a full snapshot now to every data catalog whose direction includes Export -- the
    on-demand form of the REQ-1072 reconcile, which `provisa metadata export` calls."""
    require_org_settings(request)
    org_id = require_active_org_id(request)
    await _require_entitled(org_id)
    return await _publish(org_id, None)


@router.post("/admin/syncing/{entry_id}/publish")
async def publish_entry(request: Request, entry_id: str) -> dict:  # REQ-2247, REQ-1074
    """Publish now, to one entry. Refused when the entry does not export: a direction that is off
    never runs, by hand as on a schedule."""
    require_org_settings(request)
    org_id = require_active_org_id(request)
    await _require_entitled(org_id)
    entry = _entry(await stored_settings(), entry_id)
    if entry.type != "data_catalog":
        raise ApiError(
            400, "syncing.no_publish", f"{entry_id!r} has no publish to run", entry=entry_id
        )
    if not entry.exports:
        raise ApiError(
            400,
            "syncing.direction_off",
            f"{entry_id!r} does not export: its direction is off",
            entry=entry_id,
        )
    return await _publish(org_id, entry_id)


@router.post("/admin/syncing/{entry_id}/import")
async def import_entry(request: Request, entry_id: str) -> dict:  # REQ-2247
    """Run import now, for one entry: the scheduled Import's own run, deciding each difference by
    the standing choices, recorded as a run started by hand. Refused when the entry does not
    import: a direction that is off never runs, by hand as on a schedule. A read the catalog
    refused is recorded as a failed run and refused here."""
    from provisa.api.admin.syncing_import import run_import
    from provisa.core.repositories import catalog_sync_run

    require_org_settings(request)
    org_id = require_active_org_id(request)
    entry = _entry(await stored_settings(), entry_id)
    if entry.type != "data_catalog":
        raise ApiError(
            400, "syncing.no_connection", f"{entry_id!r} has no catalog to read", entry=entry_id
        )
    if not entry.imports:
        raise ApiError(
            400,
            "syncing.direction_off",
            f"{entry_id!r} does not import: its direction is off",
            entry=entry_id,
        )
    result = await run_import(org_id, entry_id, trigger=catalog_sync_run.MANUAL)
    async with _model_db().acquire() as conn:
        last = await catalog_sync_run.last(conn, entry_id, "import")
    assert last is not None  # the run above recorded itself
    return {**result, "last_import": _run_view(last)}


async def entry_differences(org_id: str, entry: CatalogConnection) -> tuple[Any, list[Any]]:
    """The snapshot the entry is published and its differences with the catalog (REQ-2247), the
    terms only the catalog holds among them when the entry imports: no other direction lists them.

    Refused by name: an entry with no catalog to read, one naming no role (it is read for what it
    is sent, which a role decides, REQ-2152), a provider that does not read yet, and a read the
    catalog refused or never answered (never an empty review)."""
    import httpx

    from provisa.api.admin import syncing_review
    from provisa.api.metadata_export.publishing import entry_snapshot
    from provisa.api.metadata_export.sync_values import provisa_values
    from provisa.core.http_failure import describe_http_failure
    from provisa.core.repositories import catalog_exchange
    from provisa.ontology_import.catalog_terms import Hierarchy

    if entry.type != "data_catalog":
        raise ApiError(
            400, "syncing.no_connection", f"{entry.id!r} has no catalog to read", entry=entry.id
        )
    if entry.role is None:
        raise ApiError(
            400,
            "syncing.no_role",
            f"{entry.id!r} names no role, so what it is sent and read back for is undecided",
            entry=entry.id,
        )
    snapshot = await entry_snapshot(org_id, list(entry.domains), entry.role)
    try:
        reader = catalog_reader(entry.export_target())
        theirs = await reader.read(snapshot)
        glossary = await reader.list_glossary() if entry.imports else []
    except GlossaryListingUnsupported as exc:
        raise ApiError(
            400,
            "syncing.read_not_supported",
            str(exc),
            provider=exc.provider,
        ) from exc
    except httpx.HTTPError as exc:
        raise ApiError(
            502,
            "syncing.read_failed",
            client_text(f"reading {entry.id!r} failed: {describe_http_failure(exc)}"),
            entry=entry.id,
        ) from exc
    except GlossaryListingFailed as exc:
        raise ApiError(
            502,
            "syncing.read_failed",
            client_text(f"reading {entry.id!r} failed: {exc}"),
            entry=entry.id,
        ) from exc
    async with _model_db().acquire() as conn:
        last = await catalog_exchange.latest(conn, entry.id)
        ours = {t.name: t.term_id for t in snapshot.glossary_terms}
        published = [t for t in glossary if reader.publishes(snapshot.org_id, t)]
        new = await syncing_review.new_terms(
            conn,
            entry,
            [t for t in glossary if not reader.publishes(snapshot.org_id, t)],
            last,
            # A term Provisa published goes by the name it was sent under; a group term is no term.
            Hierarchy.of(glossary, {t.ref: ours[t.name] for t in published if t.name in ours}),
        )
    return snapshot, syncing_review.differences(provisa_values(snapshot), theirs, last) + new


async def _standing_choices(entry_id: str) -> dict[str, dict[str, str]]:
    from provisa.core.repositories import catalog_standing_choice

    async with _model_db().acquire() as conn:
        return await catalog_standing_choice.held(conn, entry_id)


@router.get("/admin/syncing/{entry_id}/review")
async def review_entry(
    request: Request, entry_id: str, domains: Annotated[list[str] | None, Query()] = None
) -> dict:  # REQ-2247, REQ-2122, REQ-2259
    """The entry's differences with its catalog: each with Provisa's value, the catalog's and the
    value last exchanged, grouped by kind and then by table or term, with counts. REQ-2259
    (amended 2026-12-04): only the differences of the navbar's selected ``domains``
    (:func:`syncing_review.in_domains`)."""
    from provisa.api.admin import syncing_review
    from provisa.api.admin.view_domains import selection

    require_org_settings(request)
    org_id = require_active_org_id(request)
    entry = _entry(await stored_settings(), entry_id)
    snapshot, diffs = await entry_differences(org_id, entry)
    diffs = syncing_review.in_domains(entry, snapshot, diffs, selection(domains))
    return {
        "id": entry_id,
        "provider": entry.provider,
        # Which sides a decision may take: Provisa's is an Export, the catalog's an Import.
        "directions": {"export": entry.exports, "import": entry.imports},
        **syncing_review.grouped(
            syncing_review.listed(entry, diffs), await _standing_choices(entry_id)
        ),
    }


def _standing_view(entry: CatalogConnection, standing: dict[str, dict[str, str]]) -> dict:
    return {
        "id": entry.id,
        "directions": {"export": entry.exports, "import": entry.imports},
        "standing_choices": standing,
    }


@router.get("/admin/syncing/{entry_id}/standing-choices")
async def get_standing_choices(request: Request, entry_id: str) -> dict:  # REQ-2247
    """The entry's standing choices: per direction, the choice of each kind that has one."""
    require_org_settings(request)
    require_active_org_id(request)
    entry = _entry(await stored_settings(), entry_id)
    return _standing_view(entry, await _standing_choices(entry_id))


@router.put("/admin/syncing/{entry_id}/standing-choices")
async def set_standing_choice(request: Request, entry_id: str) -> dict:  # REQ-2247
    """Set or clear (``choice`` null) the entry's standing choice for one direction and kind:
    ``provisa`` takes Provisa's value, ``catalog`` the other system's, ``hold`` leaves the
    difference for a steward. A term only the catalog holds (``new_term``) has no Provisa value and
    is listed by Import alone, so its choices are ``catalog``, a draft term, and ``hold``, on
    Import. A direction, kind or choice outside these is refused by name."""
    from provisa.api.metadata_export.sync_values import KINDS, NEW_TERM
    from provisa.core.repositories import catalog_standing_choice
    from provisa.core.repositories.catalog_exchange import DIRECTIONS

    require_org_settings(request)
    require_active_org_id(request)
    body = await request.json()
    entry = _entry(await stored_settings(), entry_id)
    direction, kind, choice = body.get("direction"), body.get("kind"), body.get("choice")
    directions = ("import",) if kind == NEW_TERM else DIRECTIONS
    choices = (
        (catalog_standing_choice.CATALOG, catalog_standing_choice.HOLD)
        if kind == NEW_TERM
        else catalog_standing_choice.CHOICES
    )
    if direction not in directions:
        raise ApiError(
            400,
            "syncing.unknown_direction",
            f"direction must be one of {', '.join(directions)}",
            direction=str(direction),
        )
    if kind not in KINDS:
        raise ApiError(
            400,
            "syncing.unknown_kind",
            f"kind must be one of {', '.join(KINDS)}",
            kind=str(kind),
        )
    if choice is not None and choice not in choices:
        raise ApiError(
            400,
            "syncing.unknown_choice",
            f"a standing choice is one of {', '.join(choices)}, or null",
            choice=str(choice),
        )
    identity = getattr(request.state, "identity", None)
    async with _model_db().acquire() as conn:
        await catalog_standing_choice.set_choice(
            conn,
            entry_id,
            direction,
            kind,
            choice,
            decided_by=getattr(identity, "user_id", "anonymous"),
        )
        standing = await catalog_standing_choice.held(conn, entry_id)
    return _standing_view(entry, standing)


@router.post("/admin/syncing/{entry_id}/review/apply")
async def apply_review(request: Request, entry_id: str) -> dict:  # REQ-2247, REQ-2122
    """Take a side on differences, per row (``kind`` + ``object``) or per group (``kind`` +
    ``group``): ``provisa`` publishes the entry, ``catalog`` writes the catalog's value into
    Provisa. A new term's ``catalog`` side makes a draft term, or merges it into the proposed term
    ``into`` names. Each value taken is recorded as last exchanged, decided by the caller. The
    decisions
    are checked against a fresh read; nothing is applied when any is refused."""
    from provisa.api.admin import syncing_review

    require_org_settings(request)
    org_id = require_active_org_id(request)
    body = await request.json()
    entry = _entry(await stored_settings(), entry_id)
    snapshot, diffs = await entry_differences(org_id, entry)
    taken = syncing_review.chosen(diffs, list(body.get("decisions") or []))
    syncing_review.require_sides_run(entry, taken)
    publish = None
    if taken[syncing_review.PROVISA]:
        await _require_entitled(org_id)
        publish = await _publish(org_id, entry_id)
        if not publish["ok"]:
            raise ApiError(
                502,
                "syncing.publish_failed",
                f"publishing {entry_id!r} did not succeed, so nothing was applied",
                entry=entry_id,
            )
    identity = getattr(request.state, "identity", None)
    decided_by = getattr(identity, "user_id", "anonymous")
    async with _model_db().acquire() as conn:
        # Together, so a write that fails leaves no value taken but unrecorded.
        async with conn.transaction():
            await syncing_review.write_into_provisa(
                conn, entry, snapshot, taken[syncing_review.CATALOG]
            )
            await syncing_review.record_taken(conn, entry_id, taken, decided_by)
    await syncing_review.announce_terms(org_id, taken[syncing_review.CATALOG])
    return {
        "id": entry_id,
        "applied": {side: len(rows) for side, rows in taken.items()},
        "publish": publish,
    }
