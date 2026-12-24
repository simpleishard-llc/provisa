# Copyright (c) 2026 Kenneth Stott
# Canary: 4cacee03-22dd-4ecc-81ac-358e79b93838
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Admin routes for OpenAPI Auto-Registration Connector (Phase AQ).

Endpoints:
  POST /admin/openapi/register         — load spec + auto-register tables/functions
  POST /admin/openapi/refresh/{id}     — re-load spec and re-run registration
  POST /admin/openapi/preview          — parse spec and return discovered ops (no persist)
  GET  /admin/openapi/list             — return registration metadata for all sources
  GET  /admin/openapi/spec/{id}        — return stored spec JSON
  PUT  /admin/openapi/spec/{id}        — store spec JSON + run auto-register
"""

# Requirements: REQ-314, REQ-315, REQ-316, REQ-317, REQ-320, REQ-321, REQ-406, REQ-407, REQ-408, REQ-1874

from __future__ import annotations

from provisa.core.secret_hosts import sending_to
from provisa.security import sandbox_egress  # REQ-2006
import logging
from collections.abc import Mapping
from typing import TYPE_CHECKING, cast

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, model_validator

from provisa.api.errors import ApiError
from provisa.api.admin.capabilities import require_capability_request
from provisa.api.admin.schema_common import remote_source_counts

if TYPE_CHECKING:
    from provisa.core.database import Connection

log = logging.getLogger(__name__)
router = APIRouter(prefix="/admin/openapi", tags=["admin", "openapi"])


class OpenAPIRegisterRequest(BaseModel):
    source_id: str
    spec_path: str = ""
    spec_content: str = ""  # inline YAML or JSON; takes precedence over spec_path
    domain_id: str = ""
    base_url: str = ""
    auth_config: dict | None = None
    cache_ttl: int = 300
    operation_overrides: dict[str, str] = {}  # {operationId: "query" | "mutation"}
    relationships: list[dict] = []
    # REQ-1923: a branded source names its brand and supplies only a credential; the spec and
    # the address are the brand's.
    brand: str | None = None
    token: str = ""
    # REQ-2265: a brand's setup values by its setup field names (its base URL), and the client
    # credentials of a brand whose auth is an OAuth client credentials grant.
    setup: dict[str, str] = {}
    client_id: str = ""
    client_secret: str = ""

    @model_validator(mode="after")
    def _set_inline_sentinel(self) -> "OpenAPIRegisterRequest":  # REQ-407
        if self.spec_content and not self.spec_path:
            self.spec_path = ":inline:"
        return self


class OpenAPIPreviewRequest(BaseModel):
    spec_path: str = ""
    spec_content: str = ""  # inline YAML or JSON; takes precedence over spec_path
    # REQ-2265: the auth the source will be registered with, in a registration's shape; a spec
    # behind it is read with it.
    auth_config: dict | None = None


async def _load_and_register(  # REQ-314, REQ-315, REQ-316, REQ-317, REQ-320, REQ-407
    source_id: str,
    spec_path: str,
    domain_id: str,
    auth_config: dict | None,
    cache_ttl: int,
    base_url: str = "",
    spec_content: str = "",
    operation_overrides: dict[str, str] | None = None,
    relationships: list[dict] | None = None,
    store_auth: bool = False,
    brand: str | None = None,
    setup: dict[str, str] | None = None,
    *,
    request: Request,
) -> tuple[dict, int, int]:
    """Load spec, upsert source record, store in state. Returns (spec, n_queries, n_mutations).

    ``store_auth``: this call is the registration that supplies the source's auth, which is
    stored for the caller; a refresh re-reads the spec and leaves the stored auth as it is.
    ``brand``: the brand a new source's row records (REQ-1923). ``setup``: the values its
    setup was given, kept in ``brand_setup`` (Source.brand_setup) so its form shows them again
    (REQ-2265); None on a refresh, which leaves them as they are. ``request``: the caller's, who
    is asked before anything is stored whether the source's secrets may go where the spec says it
    is called: its server, and any an operation names for itself (REQ-2457).

    Tables and functions are NOT auto-registered here. Users register them
    individually via the Register Table / Register Action UI.
    """
    from provisa.openapi.loader import load_spec, parse_text
    from provisa.openapi.mapper import operation_servers, parse_spec
    from provisa.api.app import state
    from provisa.api_source.openapi_endpoint import api_auth, stored_openapi_auth

    if state.model_db is None:
        raise ApiError(503, "openapi.database_not_connected", "Database not connected")

    pool = state.model_db
    assert pool is not None
    # REQ-2265: the spec is read with the credential the source's calls carry: the one this
    # registration supplies, or on a refresh the one stored.
    if store_auth:
        spec_auth = api_auth(auth_config)
    else:
        async with pool.acquire() as _conn:
            spec_auth = await stored_openapi_auth(cast("Connection", _conn), source_id)
    if spec_content:
        spec = parse_text(spec_content)
    else:
        from provisa.core.secrets import resolve_secrets as _resolve_secrets

        spec = load_spec(_resolve_secrets(spec_path), spec_auth)

    # Resolve base_url: explicit override > spec servers[0].url, a relative one read against
    # where the spec was read from (REQ-2265)
    from provisa.openapi.loader import spec_server_url

    resolved_base_url = base_url.strip() or spec_server_url(spec, spec_path or "")
    from provisa.api.admin._secret_hosts import require_saved_for

    queries, mutations = parse_spec(spec, operation_overrides=operation_overrides)
    await require_saved_for(
        request,
        brand or "openapi",
        {
            "spec_path": spec_path,
            "url": operation_servers(queries, mutations, resolved_base_url),
            "auth": spec_auth,
        },
    )

    async def _save() -> tuple[dict, int, int]:
        """Store the source, and have this worker follow it."""
        async with pool.acquire() as _conn:
            from provisa.core.models import Source, SourceType
            from provisa.core.repositories import source as source_repo
            from provisa.graphql_remote.brands import BRAND_HINT

            from provisa.api_source.openapi_endpoint import TABLE_SPECS_KEY

            _existing = await source_repo.get(cast("Connection", _conn), source_id)
            # REQ-2100: a source registered again keeps what each of its registered tables is read
            # by, read off the new spec now, before anything is written.
            _tables = (
                {}
                if _existing is None
                else await _registered_key_fetches(cast("Connection", _conn), source_id, spec)
            )
            _spec_source = Source(
                id=source_id,
                type=SourceType.openapi,
                host="",
                port=0,
                database="",
                username="",
                path=spec_path if spec_path else ":inline:",
                federation_hints={BRAND_HINT: brand} if brand else {},
                brand_setup=setup or {},
            )
            if _existing is not None:
                # REQ-1909: re-importing a spec replaces the spec, not the operator's Load Management
                # and Timeliness settings the upsert now persists (cache, live cap, gates).
                _kept = source_repo.source_from_row(_existing)
                _spec_source = _kept.model_copy(
                    update={
                        "type": SourceType.openapi,
                        "path": _spec_source.path,
                        "brand_setup": _kept.brand_setup if setup is None else setup,
                        "mapping": {**_kept.mapping, TABLE_SPECS_KEY: _tables},
                    }
                )
            await source_repo.upsert(cast("Connection", _conn), _spec_source)
            # REQ-316/REQ-318: what the source's tables are called through (api_source.caller):
            # its base URL, and its auth when this call is the registration that supplies it.
            from provisa.api_source.openapi_endpoint import (
                register_openapi_source,
                store_openapi_auth,
            )

            await register_openapi_source(cast("Connection", _conn), source_id, resolved_base_url)
            if store_auth:
                await store_openapi_auth(
                    cast("Connection", _conn), source_id, api_auth(auth_config)
                )
        from provisa.api.org_runtime import count_source_moves

        # REQ-1914: before its document and address follow.
        versions = await count_source_moves(state, pool)

        if relationships:
            from provisa.api.admin.graphql_remote_router import (
                _upsert_relationships_to_semantic_layer,
            )

            await _upsert_relationships_to_semantic_layer(relationships, state.model_db, state)

        state.openapi_specs.hold(
            source_id,
            {
                "spec_path": spec_path,
                "spec_content": spec_content,
                "spec": spec,
                "base_url": resolved_base_url,
                "domain_id": domain_id,
                "cache_ttl": cache_ttl,
                "operation_overrides": operation_overrides or {},
                "relationships": relationships or [],
                "setup": _spec_source.brand_setup,
                # REQ-2100: what each registered table is read by, as the source's row now keeps it.
                TABLE_SPECS_KEY: _tables,
            },
            version=versions[source_id],
        )

        # REQ-1729: the upsert above wrote straight to the sources table — state.source_types and
        # state.source_catalogs (needed by available_schemas/catalog_for) only backfill from that
        # table inside _rebuild_schemas, mirroring graphql_remote_router's own registration.
        try:
            from provisa.api.app import _rebuild_schemas

            await _rebuild_schemas()
        except Exception:
            log.warning("Schema rebuild failed after openapi registration", exc_info=True)

        # REQ-1729: createSource's mutation path also provisions the source ON THE ENGINE (the
        # ATTACH/catalog-create a later query needs); this REST endpoint never did.
        from types import SimpleNamespace

        from provisa.api.admin.schema_common import SourceInput, _register_source_on_engine

        not_attached = _register_source_on_engine(
            state,
            Source(id=source_id, type=SourceType.openapi, path=spec_path),
            cast(SourceInput, SimpleNamespace(id=source_id)),
            # REQ-1914: this save's: the source as it stands at its version is the one given.
            versions[source_id],
        )
        if not_attached is not None:  # REQ-1914: saved, and the person saving is told
            raise HTTPException(status_code=502, detail=not_attached.message)

        return spec, len(queries), len(mutations)

    from provisa.api.org_runtime import saved_to_its_end

    return await saved_to_its_end(_save())


async def _registered_key_fetches(conn: Connection, source_id: str, spec: dict) -> dict:
    """REQ-2100: ``openapi_endpoint.registered_key_fetches``, a registered table the new spec
    cannot read refused by name: the spec is not registered."""
    from provisa.api_source.openapi_endpoint import NoOperation, registered_key_fetches
    from provisa.openapi.mapper import NoRowsField

    try:
        return await registered_key_fetches(conn, source_id, spec)
    except NoOperation as missing:
        raise ApiError(
            422, "openapi.registered_table_no_operation", str(missing), source_id=source_id
        ) from missing
    except NoRowsField as missing:
        raise ApiError(
            422,
            "openapi.registered_table_no_rows_field",
            str(missing),
            source_id=source_id,
            rows_field=missing.rows_field,
        ) from missing


def _require_credential(auth_config: dict | None) -> None:
    """Refuse an auth stated without its credential. A source's stored credential is never sent
    back to be edited, so a change to the source states it again; storing an empty one would
    leave the source unable to call its remote."""
    from provisa.api_source.openapi_endpoint import AUTH_SECRET

    kind = (auth_config or {}).get("type", "none")
    if kind in AUTH_SECRET and not (auth_config or {}).get(AUTH_SECRET[kind]):
        raise ApiError(
            422,
            "openapi.auth_credential_required",
            f"{kind} authentication needs its {AUTH_SECRET[kind]}; a stored one is not sent back "
            "to be edited, so state it again",
            auth_type=kind,
            field=AUTH_SECRET[kind],
        )


async def _verify_live_auth(url: str, auth: dict, headers: dict[str, str]) -> None:
    """Confirm the credential works with one call. A branded source's spec ships with Provisa,
    so this is the only thing its registration asks of the remote. A client credentials auth
    (REQ-2265) is exchanged for its token first, as the caller does at every call."""
    import asyncio

    import httpx

    from provisa.openapi.executor import _build_auth_headers

    if auth["type"] == "oauth2_client_credentials":
        from provisa.api_source.caller import _fetch_oauth2_token
        from provisa.core.auth_models import ApiAuthOAuth2ClientCredentials

        grant = ApiAuthOAuth2ClientCredentials(**auth)
        token = await asyncio.to_thread(_fetch_oauth2_token, grant)
        auth = {"type": "bearer", "token": token}
    async with httpx.AsyncClient(
        timeout=10.0, event_hooks=sandbox_egress.http_event_hooks()
    ) as client:
        resp = await client.get(url, headers={**headers, **_build_auth_headers(auth)})
        resp.raise_for_status()


async def _resolved_auth(auth: dict, addresses: Mapping[str, str]) -> dict:
    """A brand's ``auth_config`` with its credential parts resolved, for the one call that
    checks it, at ``addresses``; the stored auth keeps them as entered."""
    from provisa.api.admin.graphql_remote_router import _resolved_credential

    secret = {"token", "client_id", "client_secret"}
    with sending_to("", **addresses):  # REQ-2457
        return {k: (await _resolved_credential(v) if k in secret else v) for k, v in auth.items()}


async def _branded(
    body: OpenAPIRegisterRequest, request: Request | None = None
) -> OpenAPIRegisterRequest:
    """``body`` as the registration of its brand (REQ-1923): the brand's spec and address, and
    the credential as the brand presents it, checked against the remote. A brand that passes
    through the generic source's settings (REQ-2265) takes its address from its setup, its spec
    from the running instance, and its credential as its auth type states it."""
    from provisa.graphql_remote.brands import SetupInvalid
    from provisa.openapi.brands import BRANDS, CredentialMissing, VersionUnset

    brand = BRANDS.get(body.brand or "")
    if brand is None:
        raise ApiError(
            422, "openapi.unknown_brand", f"Unknown branded source {body.brand!r}", brand=body.brand
        )
    try:
        # REQ-1874: every operation that declares the brand's version header states its value.
        brand.operation_headers()
    except VersionUnset as unset:
        raise ApiError(
            422,
            "openapi.version_unset",
            f"{brand.label}: {unset}",
            brand=brand.id,
            operation=unset.operation,
        ) from unset
    try:
        setup = brand.setup(body.setup)
    except SetupInvalid as bad:
        raise ApiError(
            422, "openapi.setup_invalid", str(bad), brand=brand.id, field=bad.field
        ) from bad
    try:
        auth = brand.credential_auth(
            setup, token=body.token, client_id=body.client_id, client_secret=body.client_secret
        )
    except CredentialMissing as missing:
        raise ApiError(
            422,
            "openapi.credential_required",
            f"{brand.label} needs an access token" if missing.field == "token" else str(missing),
            brand=brand.id,
            field=missing.field,
        ) from missing
    from provisa.api.admin._connection_failure import told
    from provisa.api.admin._secret_hosts import brand_addresses, require_saved_for

    addresses = brand_addresses(brand.id, setup)
    await require_saved_for(request, brand.id, {**addresses, "auth": auth})  # REQ-2457
    spec = None
    if brand.address_from_spec:
        # REQ-2265: where its calls go is the server its running instance's spec names.
        import asyncio

        from provisa.api_source.openapi_endpoint import api_auth
        from provisa.openapi.loader import load_spec

        try:
            # REQ-2265: an instance whose spec needs authentication is asked with the
            # credential its data calls carry.
            spec = await asyncio.to_thread(load_spec, brand.source_spec_path(setup), api_auth(auth))
        except Exception as exc:
            why = told(exc, credential=True)
            raise ApiError(
                422,
                "openapi.spec_unreadable",
                f"{brand.label} did not serve its OpenAPI description: {why}",
                brand=brand.id,
                error=why,
            ) from None
    base_url = brand.base_url(setup, spec)
    # REQ-2457: a spec read from the instance may say its calls go elsewhere.
    await require_saved_for(request, brand.id, {**addresses, "base_url": base_url, "auth": auth})
    try:
        await _verify_live_auth(
            brand.verify_url(setup, base_url),
            await _resolved_auth(auth, {**addresses, "base_url": base_url}),
            brand.call_headers("GET", brand.verify_path),
        )
    except Exception as exc:
        why = told(exc, credential=True)
        raise ApiError(
            422,
            "openapi.credential_rejected",
            f"{brand.label} did not accept the access token: {why}",
            brand=brand.id,
            error=why,
        ) from None
    return body.model_copy(
        update={
            "spec_path": brand.source_spec_path(setup),
            "spec_content": "",
            "base_url": base_url,
            "auth_config": auth,
            "setup": setup,
        }
    )


@router.post("/register")
async def register_openapi_source(
    request: Request,
    body: OpenAPIRegisterRequest,
):  # REQ-314, REQ-315, REQ-316, REQ-317, REQ-320, REQ-406, REQ-407, REQ-408
    """Load an OpenAPI spec and add the source. Its GET operations are tables on offer and its
    other operations commands on offer; none is registered here (REQ-316)."""
    require_capability_request(request, "source_registration")
    if body.brand:
        body = await _branded(body, request)
    _require_credential(body.auth_config)
    from provisa.api.admin._connection_failure import told
    from provisa.core.connection_failure import carries_credential
    from provisa.api.admin._secret_hosts import require_saved_for

    settings = {
        "spec_path": body.spec_path,
        "base_url": body.base_url,
        "auth": body.auth_config,
    }
    # REQ-2457: before the spec is read with the credential.
    await require_saved_for(request, body.brand or "openapi", settings)
    try:
        _, n_offered, n_commands = await _load_and_register(
            body.source_id,
            body.spec_path,
            body.domain_id,
            body.auth_config,
            body.cache_ttl,
            base_url=body.base_url,
            spec_content=body.spec_content,
            operation_overrides=body.operation_overrides or None,
            relationships=body.relationships or None,
            store_auth=True,
            brand=body.brand,
            setup=body.setup if body.brand else None,
            request=request,
        )
    except HTTPException:
        raise
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:
        carries = carries_credential(settings)
        why = told(exc, credential=carries)
        raise ApiError(
            422, "openapi.registration_failed", f"Registration failed: {why}", error=why
        ) from (None if carries else exc)

    log.info(
        "Added OpenAPI source %s (%d tables and %d commands on offer)",
        body.source_id,
        n_offered,
        n_commands,
    )
    return {"source_id": body.source_id, **remote_source_counts(0, n_offered, n_commands)}


@router.post("/refresh/{source_id}")
async def refresh_openapi_source(request: Request, source_id: str):  # REQ-321
    """Re-load the spec from its stored path. Nothing is registered (REQ-316)."""
    require_capability_request(request, "source_registration")
    from provisa.api.admin._connection_failure import told
    from provisa.api.app import state

    specs = state.openapi_specs
    if source_id not in specs:
        raise ApiError(
            404,
            "openapi.source_not_registered",
            f"OpenAPI source {source_id!r} not registered",
            source_id=source_id,
        )

    from provisa.api.org_runtime import sources_of

    # REQ-1914: what is stored again is the registration of the source as the model in force has
    # it: refused while it moves, never one of the place it was.
    reg = state.openapi_specs.of(sources_of(state)).get(source_id)
    try:
        _, n_offered, n_commands = await _load_and_register(
            source_id,
            reg.get("spec_path", ""),
            reg.get("domain_id", ""),
            None,  # the stored auth stands (store_auth is not set)
            reg.get("cache_ttl", 300),
            base_url=reg.get("base_url", ""),
            spec_content=reg.get("spec_content", ""),
            operation_overrides=reg.get("operation_overrides") or None,
            relationships=reg.get("relationships") or None,
            request=request,
        )
    except HTTPException:
        raise
    except Exception as exc:
        # The stored auth is read as the call needs it, so whether there is one is not known here.
        why = told(exc, credential=True)
        raise ApiError(422, "openapi.refresh_failed", f"Refresh failed: {why}", error=why) from None

    log.info(
        "Refreshed OpenAPI source %s (%d tables and %d commands on offer)",
        source_id,
        n_offered,
        n_commands,
    )
    return {"source_id": source_id, **remote_source_counts(0, n_offered, n_commands)}


@router.post("/preview")
async def preview_openapi_spec(request: Request, body: OpenAPIPreviewRequest):  # REQ-315, REQ-407
    """Parse spec and return discovered queries/mutations without persisting."""
    require_capability_request(request, "source_registration")
    from provisa.api_source.openapi_endpoint import api_auth
    from provisa.api.admin._connection_failure import told
    from provisa.core.connection_failure import carries_credential
    from provisa.api.admin._secret_hosts import require_saved_for
    from provisa.openapi.loader import load_spec, parse_text
    from provisa.openapi.mapper import parse_spec

    settings = {"spec_path": body.spec_path, "auth": body.auth_config}
    if not body.spec_content:  # REQ-2457: the spec is asked for with the credential
        await require_saved_for(request, "openapi", settings)
    try:
        if body.spec_content:
            spec = parse_text(body.spec_content)
        else:
            spec = load_spec(body.spec_path, api_auth(body.auth_config))  # REQ-2265
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:
        carries = carries_credential(settings)
        why = told(exc, credential=carries)
        raise ApiError(
            422, "openapi.spec_load_failed", f"Spec load failed: {why}", error=why
        ) from (None if carries else exc)

    queries, mutations = parse_spec(spec)
    info = spec.get("info", {})
    spec_description = info.get("description") or info.get("title", "")
    return {
        "spec_description": spec_description,
        "queries": [
            {
                "operation_id": q.operation_id,
                "path": q.path,
                "method": q.method,
                "summary": q.summary,
                "path_params": q.path_params,
                "query_params": q.query_params,
            }
            for q in queries
        ],
        "mutations": [
            {
                "operation_id": m.operation_id,
                "path": m.path,
                "method": m.method,
                "summary": m.summary,
            }
            for m in mutations
        ],
    }


@router.get("/list")
async def list_openapi_sources(request: Request):
    """Return registration metadata for all OpenAPI sources (without the parsed spec). A
    source's auth is its stored one without the credential, which never leaves the server."""
    require_capability_request(request, "source_registration")
    from provisa.api.app import state
    from provisa.api_source.openapi_endpoint import auth_without_secret

    specs = getattr(state, "openapi_specs", {})
    result = []
    for sid, reg in specs.items():
        # A source bound to a synthetic store is not loaded as an API (api_source.loader,
        # REQ-1942): nothing calls it, so it has no auth to report.
        called = state.api_sources.get(sid)
        result.append(
            {
                "source_id": sid,
                "spec_path": reg.get("spec_path", ""),
                "has_inline_spec": bool(reg.get("spec_content")),
                "base_url": reg.get("base_url", ""),
                "domain_id": reg.get("domain_id", ""),
                "cache_ttl": reg.get("cache_ttl", 300),
                "auth_config": None if called is None else auth_without_secret(called.auth),
                "setup": reg["setup"],  # REQ-2265: what a brand's setup was given
            }
        )
    return result


@router.get("/spec/{source_id}")
async def get_openapi_spec(request: Request, source_id: str):
    """Return stored spec JSON for a registered OpenAPI source."""
    require_capability_request(request, "source_registration")
    from provisa.api.app import state

    specs = getattr(state, "openapi_specs", {})
    if source_id not in specs:
        raise ApiError(
            404,
            "openapi.source_not_registered",
            f"OpenAPI source {source_id!r} not registered",
            source_id=source_id,
        )
    return specs[source_id]["spec"]


@router.put("/spec/{source_id}")
async def put_openapi_spec(source_id: str, request: Request):  # REQ-315, REQ-316
    """Store a spec written or edited by hand. It is treated as a fetched one is (REQ-315): its
    GET operations are tables on offer and its other operations are commands on offer, and
    nothing is registered by storing it -- the steward registers what is wanted (REQ-316)."""
    require_capability_request(request, "source_registration")
    from provisa.api.app import state
    from provisa.openapi.mapper import parse_spec

    try:
        spec = await request.json()
        queries, mutations = parse_spec(spec)
    except Exception as exc:
        raise ApiError(422, "openapi.invalid_json", f"Invalid JSON: {exc}", error=str(exc)) from exc

    specs = getattr(state, "openapi_specs", {})
    existing = specs.get(source_id, {})
    base_url = existing.get("base_url", "") or ""
    if not base_url:
        from provisa.openapi.loader import spec_server_url

        base_url = spec_server_url(spec, existing.get("spec_path", "") or "")
    if "://" in base_url:
        # REQ-2006: the address the spec's calls go to; a held org's is a public destination. A
        # server URL relative to the spec names no address of its own.
        sandbox_egress.require_url_allowed(base_url)

    # REQ-1914: held at the version of the source's connection as it is stored now; a source
    # not stored yet is at the stamp as it is now, past every model read before it.
    from provisa.core import source_version

    assert state.model_db is not None, "a request is served once the control plane is up"
    async with state.model_db.acquire() as conn:
        version = (await source_version.read_on(conn, [source_id]))[source_id]
    state.openapi_specs.hold(
        source_id,
        {
            **existing,
            "spec": spec,
            "spec_path": existing.get("spec_path", ""),
            "base_url": base_url,
            # A spec stored for a source no registration added has no brand setup (REQ-2265).
            "setup": existing["setup"] if existing else {},
        },
        version=version,
    )

    log.info(
        "Stored spec for OpenAPI source %s (%d tables and %d commands on offer)",
        source_id,
        len(queries),
        len(mutations),
    )
    return {"source_id": source_id, **remote_source_counts(0, len(queries), len(mutations))}
