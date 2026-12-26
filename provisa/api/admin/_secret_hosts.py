# Copyright (c) 2026 Kenneth Stott
# Canary: e1a1d5fc-5ad8-456c-be9e-9e3ee583edd4
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Nothing is saved with a secret that was entered for another host, until the user confirms it
(REQ-2457 rule 4, ``provisa.core.secret_hosts``).

Every save whose settings are later sent a secret asks here first, with the settings as they will
stand once it is saved: what the request says and what is stored beside it. The refusal carries the
secret's name and both hosts. The browser draws the question from them and sends the save again
with what the user agreed to in :data:`CONFIRMED_HEADER`; the host is then one of the secret's own.
The header is the browser's to set: no tool of Polly's sends one, so the model cannot give the
confirmation, and a caller with nobody to ask is refused.

A save that does not ask sends nothing either: the vault refuses the value where it is used.
"""

# Requirements: REQ-2457

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterable, Mapping
from typing import TYPE_CHECKING, Any
from urllib.parse import unquote

from provisa.core.connection_failure import carries_credential
from provisa.api.admin.types import MutationResult
from provisa.api.errors import ApiError
from provisa.core.secret_hosts import (
    CodeUnread,
    OtherHost,
    UnreadableAddress,
    Use,
    config_uses,
    names_in,
    source_service,
    used_elsewhere,
)

if TYPE_CHECKING:
    from provisa.core.database import Connection, Database
    from provisa.core.secret_hosts import Placed

#: What the user agreed to: a percent-encoded JSON list of [secret name, host] pairs.
CONFIRMED_HEADER = "x-provisa-secret-hosts-confirmed"
CODE = "secrets.other_host"


def _confirmed(request: Any) -> set[tuple[str, str]]:
    written = None if request is None else request.headers.get(CONFIRMED_HEADER)
    if not written:
        return set()
    try:
        return {(str(name), str(host)) for name, host in json.loads(unquote(written))}
    except (ValueError, TypeError) as malformed:
        raise ApiError(
            400,
            "secrets.confirmation_malformed",
            f"{CONFIRMED_HEADER} is not a JSON list of [secret name, host] pairs",
        ) from malformed


def _said(uses: list[OtherHost]) -> str:
    return " ".join(u.said() for u in uses) + (
        " Nothing was saved, because the user has not confirmed it. Saving it in the browser asks "
        "them."
    )


async def _unconfirmed(
    request: Any, uses: Iterable[Use], vault: "tuple[Database, str] | None" = None
) -> list[OtherHost]:
    """The uses the user has not agreed to; when there are none, each agreed one is a host its
    secret is held to from here on. ``vault``: the control plane and the organization whose secrets
    these are, for a route that names its organization; the request's own when it is None."""
    uses = [use for use in uses if names_in(use[1])]
    if not uses:
        return []
    from provisa.core import secrets_store

    admin_db, org_id = secrets_store.request_org() if vault is None else vault
    await record_older_secrets(admin_db, org_id)
    found = await used_elsewhere(admin_db, org_id, uses)
    agreed = _confirmed(request)
    if any(not use.pairs() <= agreed for use in found):
        return found
    for use in found:
        await secrets_store.also_for(admin_db, org_id, use.name, use.used_for)
    return []


async def api_settings(conn: "Connection", source_id: str) -> dict[str, Any]:
    """What is stored beside a source's row and stays when the row is saved: where its API's calls
    go, and the credential they carry. Nothing for a source whose API has no credential of its
    own."""
    from sqlalchemy import select

    from provisa.api_source.openapi_endpoint import stored_openapi_auth
    from provisa.core.schema_org import api_sources

    auth = await stored_openapi_auth(conn, source_id)
    if auth is None:
        return {}
    row = (
        await conn.execute_core(select(api_sources.c.base_url).where(api_sources.c.id == source_id))
    ).one()
    return {"api": {"base_url": row.base_url, "auth": auth}}


def _input_settings(input: Any) -> dict[str, Any]:
    from provisa.api.admin._row_mappers import _parse_mapping_json

    return {
        "host": input.host,
        "database": input.database,
        "username": input.username,
        "password": input.password,
        "path": input.path,
        "download_from": input.download_from,
        "mapping": _parse_mapping_json(input.mapping_json),
        # As written: the mapper a save uses turns a nested value into its text.
        "federation_hints": json.loads(input.federation_hints_json or "{}"),
        "cdc": None if input.cdc is None else vars(input.cdc),
    }


def input_carries_credential(input: Any) -> bool:
    """Whether a source as given holds a credential, or a reference to one, anywhere."""
    settings = _input_settings(input)
    # The AskAmerica API key is given as the user name.
    key = input.type == "govdata" and bool(input.username)
    return key or carries_credential(settings)


async def source_refusal(
    info: Any,
    input: Any,
    *,
    stored: Mapping[str, Any] | None = None,
    conn: "Connection | None" = None,
    pinned: Mapping[str, Any] | None = None,
) -> MutationResult | None:
    """The refusal of a createSource or updateSource whose secrets were saved for other hosts, or
    None. Asked before anything connects with them. ``stored``: the row an update replaces, read
    on ``conn``. ``pinned``: a code source's mapping as its save pinned it (``record_code``): its
    code's content hash is part of where its secrets go (``secret_hosts.code_of``), so a code
    source is asked with it (:func:`asks_once_pinned`)."""
    settings = _input_settings(input)
    if pinned is not None:
        settings["mapping"] = dict(pinned)
    if stored is not None and conn is not None:
        # REQ-1919: the save keeps the row's base URL, which the form does not send.
        settings |= {"base_url": stored["base_url"], **await api_settings(conn, input.id)}
    # A code directory is read as it is now: reading it blocks, off the event loop.
    row = {"type": input.type, **settings}
    service = await asyncio.to_thread(asked_source_service, input.id, row)
    try:
        uses = await _unconfirmed(info.context["request"], [(service, settings)])
    except UnreadableAddress as unread:
        return MutationResult(
            success=False,
            message=str(unread),
            code=unread.code,
            params={"source": input.id, **unread.params},
        )
    if not uses:
        return None
    return MutationResult(
        success=False,
        message=_said(uses),
        code=CODE,
        params={"source": input.id, "uses": [u.as_dict() for u in uses]},
    )


def with_code_hash(source_type: str, mapping: Any) -> Any:
    """``mapping`` as :func:`code_of` reads it: a code directory's code is never pinned
    (REQ-2121), so its content hash is the directory's as it is now -- read as a prepare reads it,
    the directory checked first (``codesource.install.checked_directory``, which refuses one by
    name) -- whatever the mapping says. Every other mapping as given: its content hash is the one
    its save pinned. Reads the directory: call it off the event loop."""
    from provisa.codesource.bundle import content_hash
    from provisa.codesource.install import DIRECTORY_SKIPPED, checked_directory
    from provisa.codesource.languages import LANGUAGES

    if source_type not in LANGUAGES or not isinstance(mapping, Mapping):
        return mapping
    code = mapping.get("code")
    if not isinstance(code, Mapping) or code.get("kind") != "directory":
        return mapping
    found = content_hash(checked_directory(str(code.get("path") or "")), DIRECTORY_SKIPPED)
    return {**mapping, "content_hash": found}


def asked_source_service(source_id: Any, row: Mapping[str, Any]) -> str:
    """Where a source sends its secrets, as a question about it reads it: its code for a code
    source, a code directory read as it is now. One whose directory is refused (``BundleRefused``)
    sends nowhere that can be told, and so does one a file of which cannot be read
    (``OSError``): ``secret_hosts.destinations`` refuses it by the refusal's words, so it
    adds no host where uses are recorded and is refused by name where it is asked about."""
    from provisa.codesource.bundle import BundleRefused

    kind = str(row.get("type"))
    try:
        held = with_code_hash(kind, row.get("mapping"))
    except BundleRefused as refused:
        return CodeUnread(str(refused))
    except OSError as unread:  # a file of it that cannot be read now, or one gone mid-read
        return CodeUnread(f"{unread.filename or 'its code directory'}: {unread.strerror or unread}")
    return source_service(kind, row.get("federation_hints"), str(source_id), held)


def asked_config_uses(data: Mapping[str, Any]) -> list[Use]:
    """``secret_hosts.config_uses`` for a question about saving ``data``: a code directory is read
    as it is now (:func:`asked_source_service`). Reads the directory."""
    return config_uses(data, service_of=asked_source_service)


def asks_once_pinned(source_type: str) -> bool:
    """Whether a save of a source of ``source_type`` asks about its secrets only once its code is
    pinned (:func:`source_refusal`'s ``pinned``): a source whose code a user wrote."""
    from provisa.codesource.languages import LANGUAGES

    return source_type in LANGUAGES


def brand_addresses(brand_id: str | None, setup: Mapping[str, str]) -> dict[str, str]:
    """Where a brand reached through a REST route sends its credential, by what its setup says.
    Raises ``SetupInvalid`` naming the setup value that is missing or malformed."""
    from provisa.graphql_remote.brands import BRANDS as GRAPHQL
    from provisa.openapi.brands import BRANDS as OPENAPI

    if brand_id in GRAPHQL:
        brand = GRAPHQL[brand_id]
        return {"url": brand.endpoint(brand.setup(dict(setup)))}
    api = OPENAPI[str(brand_id)]
    values = api.setup(dict(setup))
    found = {"token_url": api.token_url.format(**values)}
    if not api.ships_spec:
        found["spec_url"] = api.source_spec_path(values)
    if not api.address_from_spec:
        found["base_url"] = api.base_url(values)
    if api.verify_at:
        found["verify_url"] = api.verify_at.format(**values)
    return found


async def require_saved_for(
    request: Any,
    service: str,
    body: Mapping[str, Any],
    vault: "tuple[Database, str] | None" = None,
) -> None:
    """The same refusal for a REST route that registers a source or connects with its settings, as
    a 409."""
    await require_each_saved_for(request, [(service, body)], vault)


async def require_each_saved_for(
    request: Any, uses: Iterable[Use], vault: "tuple[Database, str] | None" = None
) -> None:
    """:func:`require_saved_for` for a save that carries several things, each with its own
    addresses: they are asked about in one question."""
    try:
        found = await _unconfirmed(request, uses, vault)
    except UnreadableAddress as unread:
        raise ApiError(422, unread.code, str(unread), None, **unread.params) from unread
    if found:
        raise ApiError(409, CODE, _said(found), None, uses=[u.as_dict() for u in found])


# ---------------------------------------------------------------- the uses a secret already has


async def model_planes(org_id: str) -> "dict[str, Database]":
    """The model plane of every environment the org holds, by environment name, opened as its
    runtime opens it (``region_stores.open_org_stores``) without building the runtime: a handle
    over the tenant engine scoped to the environment's schema, laid out to this release's layout
    first (``org_provisioning.lay_out_schema``, stamp-checked), its org's key ring resolved."""
    from pathlib import Path

    from provisa.api.app import ensure_org_encryption, state
    from provisa.core import model_change
    from provisa.core.database import Database
    from provisa.core.env_store import list_envs
    from provisa.core.environments import PROD, org_schema
    from provisa.core.model_change import ModelPlane
    from provisa.core.org_provisioning import lay_out_schema

    assert state.admin_db is not None  # the platform plane is brought up before any org is read
    assert state.tenant_engine is not None  # built by _init_control_planes, with the platform plane
    await ensure_org_encryption(org_id)  # its model's encrypted columns are opened
    schema_sql = (Path(__file__).parents[2] / "core" / "schema.sql").read_text()
    names = [PROD, *(e["name"] for e in await list_envs(state.admin_db, org_id))]
    planes: dict[str, Database] = {}
    for env in dict.fromkeys(names):
        plane = Database(
            state.tenant_engine,
            name="org-model",
            search_path=org_schema(org_id, env),
            model=ModelPlane(org_id, env),
            holds="model",
        )
        async with model_change.scope(f"lay out org {org_id}/{env} to read its secrets' uses"):
            await lay_out_schema(plane, schema_sql, org_id, env)
        planes[env] = plane
    return planes


async def org_uses(org_id: str) -> "list[Placed]":
    """Every stored use of the org's secrets, in every environment (:func:`model_planes`: no
    runtime is built) and on the platform plane, and the deployment's configuration for the
    deployment's own org."""
    from provisa.api.admin._config_io import read_config
    from provisa.api.app import state
    from provisa.core.secret_hosts import placed_uses
    from provisa.core.secret_references import stored_uses

    assert state.admin_db is not None  # the platform plane holds the org's secrets
    stored = await stored_uses(state.admin_db, org_id, environments=await model_planes(org_id))
    config = read_config() if org_id == state.org_id else {}

    def _placed() -> "list[Placed]":
        configured: list[Placed] = [
            (f"the configuration's {service}", service, settings)
            for service, settings in config_uses(config, service_of=asked_source_service)
        ]
        return placed_uses(stored, configured, service_of=asked_source_service)

    # A code directory is read as it is now, as the org it is the org's may read it
    # (``source_uploads.require_own_disk``): reading it blocks, off the event loop.
    from provisa.core.request_context import reset_current_org, set_current_org

    bound = set_current_org(org_id)
    try:
        return await asyncio.to_thread(_placed)
    finally:
        reset_current_org(bound)


#: The orgs whose older secrets have been held to their uses' hosts in this process.
_recorded: set[str] = set()


async def record_older_secrets(admin_db: "Database", org_id: str) -> None:
    """REQ-2457: a secret saved before hosts were kept is held to the hosts of the sources and
    settings that use it, once, before anything else asks about it."""
    from provisa.core.secret_hosts import has_unrecorded, record_hosts_in_use

    if org_id in _recorded:
        return
    if await has_unrecorded(admin_db, org_id):
        await record_hosts_in_use(admin_db, org_id, await org_uses(org_id))
    _recorded.add(org_id)


async def record_older_secrets_at_start(admin_db: "Database") -> list[str]:
    """REQ-2457: at the platform's start, before anything uses a secret, every org's secrets saved
    before hosts were kept are held to the hosts of their uses (:func:`record_older_secrets`), so
    no use of one goes unchecked until its org's runtime is built. Returns the orgs recorded."""
    from provisa.core.secret_hosts import orgs_unrecorded

    orgs = await orgs_unrecorded(admin_db)
    for org_id in orgs:
        await record_older_secrets(admin_db, org_id)
    return orgs


async def stopping_uses(org_id: str, name: str, hosts: "list[str]") -> list[dict[str, Any]]:
    """REQ-2457: the uses of the org secret ``name`` that stop once it is held to ``hosts``."""
    from provisa.core.secret_hosts import stopping

    return stopping(name, hosts, await org_uses(org_id))
