# Copyright (c) 2026 Kenneth Stott
# Canary: 71d9c78b-7623-41db-b6a1-62c8836fd38d
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The secrets of one organization, and of the person acting in it (REQ-1557, REQ-1558, REQ-1560).

NAMES GO IN, VALUES NEVER COME BACK OUT. There is no endpoint here that returns a stored value,
and there is deliberately no way to add one: a value readable through the API is a credential the
browser has already been handed, and every screen that has ever offered a "show" button has ended
up displaying a live credential to whoever was standing behind the person who clicked it. A person
who has lost a secret REPLACES it, which is the same call that created it.

TWO VAULTS, ONE ROUTER (REQ-1560). ``/secrets`` is the ORG vault -- shared, org_settings, and
what an org_admin stores there is what every member resolves. ``/my-secrets`` is the acting
person's own; its owner is taken from the authenticated identity and never from the path, so there
is no request that names another person's vault and therefore nothing to authorize. No right
reaches into a personal vault: not org_settings, not cross_org, not platform_settings.

Secrets are the ORG'S. A platform admin operates the control plane and has no read of any org's
secret values (REQ-1361) -- and in fact nobody does, because nothing reads them out by name.
"""

# Requirements: REQ-1361, REQ-1557, REQ-1558, REQ-1560, REQ-2087

from __future__ import annotations

from fastapi import APIRouter, Request
from pydantic import BaseModel
from sqlalchemy import select

from provisa.api.errors import ApiError
from provisa.api.redaction_load import refresh_org
from provisa.api.admin.environments_router import _caller_user_id
from provisa.core import secrets_store
from provisa.core.database import Database
from provisa.core.secrets_store import ORG_OWNER

router = APIRouter(prefix="/admin/orgs/{org_id}", tags=["admin"])


def _admin_pool() -> Database:
    """Secrets live in the platform control plane, beside the org they belong to."""
    from provisa.api.app import state

    assert state.admin_db is not None
    return state.admin_db


async def _org_guard(request: Request, org_id: str) -> str | None:
    """The ORG vault. Reads included: the LIST of names an org holds is itself a statement about
    what that org connects to.

    REQ-1560 fixes what this used to ask. It delegated to the invites guard, which reads
    ``user_management`` -- a right about people, not about the org's settings -- so a role holding
    org_settings saw the surface and was refused by the API. The right is ORG_SETTINGS, the same
    one the route and the nav entry are gated on, held in THIS org.

    REQ-1361/REQ-1558: cross_org and platform_settings do NOT open it. Administering an org's
    lifecycle is not a read of the credentials that org keeps, and a platform operator who could
    list them has the tenant separation the deployment was sold on only on paper.
    """
    from provisa.api.admin.capabilities import _resolved_capabilities
    from provisa.api.app import state as _app_state
    from provisa.security.rights import Capability

    user_id = _caller_user_id(request)
    if user_id is None:
        return None  # dev mode -- no auth configured, matching every other admin guard
    caps = _resolved_capabilities(request.state.identity, _app_state)
    active_org = getattr(request.state, "active_org_id", None)
    if Capability.ORG_SETTINGS.value not in caps or active_org != org_id:
        raise ApiError(
            403,
            "secrets.org_settings_in_org_required",
            f"org_settings in {org_id} required. An organization's secrets answer to the "
            "administrator of that organization and to nobody above it.",
            org_id=org_id,
        )
    return user_id


def _deployment() -> tuple[bool, str]:
    """(whether the deployment holds many organizations, the organization it starts with)."""
    from provisa.api.app import state

    return state.multitenancy, state.org_id


async def _belongs(user_id: str, org_id: str) -> bool:
    """Whether ``user_id`` belongs to ``org_id``, as the session binding decides it: by membership
    where the deployment holds many organizations (``bindable_memberships``, which leaves out an
    organization still awaiting its subscription), and by being the deployment's one organization
    where it holds one, which records no memberships for its people."""
    from provisa.core.org_membership import bindable_memberships

    multitenant, own_org = _deployment()
    if not multitenant:
        return org_id == own_org
    memberships = bindable_memberships(user_id).subquery()
    async with _admin_pool().acquire() as conn:
        found = await conn.execute_core(
            select(memberships.c.org_id).where(memberships.c.org_id == org_id)
        )
        return found.fetchone() is not None


async def _personal_owner(request: Request, org_id: str) -> str:
    """The vault of whoever is calling, in an organization they belong to (REQ-1560).

    There is no ``owner`` parameter anywhere in this router, and that is the security property: the
    owner is read off the authenticated identity, so the only vault any request can address is the
    caller's own. Nothing here consults capabilities -- holding a personal secret is not a
    privilege, and no privilege reaches another person's.

    The organization comes from the path, so it is checked: the caller must belong to it. An
    organization the caller is not in answers exactly as one that does not exist, so its id
    confirms nothing.
    """
    user_id = _caller_user_id(request)
    if user_id is None:
        raise ApiError(
            403,
            "secrets.identity_required",
            "A personal secret belongs to a person, so this deployment must have authentication "
            "configured before one can be stored.",
            org_id=org_id,
        )
    if not await _belongs(user_id, org_id):
        raise ApiError(
            404,
            "secrets.org_not_found",
            f"Organization {org_id!r} not found.",
            org_id=org_id,
        )
    return user_id


async def _audit(org_id: str, actor: str | None, action: str, name: str) -> None:
    """Record the act -- the NAME and who acted, never the value, not even its length."""
    from provisa.api.admin.orgs_router import _org_model_db
    from provisa.core.org_membership import record_admin_action

    await record_admin_action(
        await _org_model_db(org_id),
        org_id=org_id,
        action=action,
        actor_id=actor or "anonymous",
        subject_id=name,
        detail={},
    )


class SecretBody(BaseModel):
    value: str
    description: str | None = None
    #: REQ-2457, sent by the credentials form Polly opens: the hosts the secret is entered for, and
    #: whether a secret of the name may be replaced. The secrets page sends neither.
    hosts: list[str] | None = None
    replace: bool = True

    def __repr__(self) -> str:  # a secret is never printed with its value
        return f"SecretBody(description={self.description!r}, hosts={self.hosts!r})"

    __str__ = __repr__


def _provider_block(org_id: str):
    """The one secrets service this deployment is wired to, and whether it can be written.

    The backend is named because it decides what a person should DO here: when a central secrets
    service is configured, a secret belongs in that service and this page is a read of what it
    already has, not a second place to put things. Both vaults live in that one service
    (REQ-1560) -- the scope chooses the vault, never a second backend.
    """
    from provisa.core.secrets_runtime import secrets_backend_spec

    spec = secrets_backend_spec()
    if spec is None:
        raise ApiError(
            500,
            "secrets.provider_unknown",
            "The configured secrets provider is not registered in this deployment.",
            org=org_id,
        )
    return spec


async def _list_vault(org_id: str, owner_id: str) -> dict:
    spec = _provider_block(org_id)
    return {
        "provider": {"key": spec.key, "label": spec.label, "writable": spec.writable},
        # A central service owns its own names; Provisa does not enumerate somebody else's store.
        "secrets": [
            s.as_dict()
            for s in await secrets_store.listing(_admin_pool(), org_id, owner_id=owner_id)
        ]
        if spec.writable
        else [],
    }


async def _must_exist(org_id: str) -> None:
    """The organisation is one the platform holds: a secret of any other is refused by name
    before anything is written."""
    from provisa.core.schema_admin import orgs

    async with _admin_pool().acquire() as conn:
        found = await conn.execute_core(select(orgs.c.id).where(orgs.c.id == org_id))
        if found.fetchone() is None:
            raise ApiError(404, "orgs.not_found", f"Organization {org_id!r} not found.", org=org_id)


def _must_be_writable(org_id: str) -> None:
    if not _provider_block(org_id).writable:
        raise ApiError(
            400,
            "secrets.provider_read_only",
            "This deployment reads its secrets from a central service, which owns creating and "
            "deleting them. Add the secret there.",
            org=org_id,
        )


async def _store(
    org_id: str, owner_id: str, name: str, body: "SecretBody", actor: str | None
) -> dict:
    """Create or replace one secret in one vault. The same call for both: the name is the identity."""
    _must_be_writable(org_id)
    await _must_exist(org_id)
    existed = (
        await secrets_store.describe(_admin_pool(), org_id, name, owner_id=owner_id) is not None
    )
    try:
        stored = await secrets_store.put(
            _admin_pool(),
            org_id,
            name,
            body.value,
            owner_id=owner_id,
            description=body.description,
            actor=actor,
            hosts=body.hosts,
            replace=body.replace,
        )
    except secrets_store.SecretExists as exists:  # REQ-2457: replaced only once that is confirmed
        # Replaced, it is held to the hosts given now: each other use that sends it elsewhere stops.
        stops = []
        if body.hosts is not None and owner_id == ORG_OWNER:
            from provisa.api.admin._secret_hosts import stopping_uses

            stops = await stopping_uses(org_id, name, list(body.hosts))
        raise ApiError(
            409,
            "secrets.exists",
            str(exists),
            org=org_id,
            name=name,
            hosts=exists.info.as_dict()["hosts"],
            stops=stops,
        ) from exists
    except ValueError as exc:
        raise ApiError(400, "secrets.invalid", str(exc), org=org_id) from exc
    except RuntimeError as exc:
        # No master key and nowhere to keep one. The deployment cannot hold a secret at all yet,
        # and saying so is the only correct answer -- storing it in the clear is not (REQ-1557).
        raise ApiError(500, "secrets.unencryptable", str(exc), org=org_id) from exc
    scope = "secret" if owner_id == ORG_OWNER else "user_secret"
    await _audit(org_id, actor, f"{scope}.replaced" if existed else f"{scope}.created", name)
    return stored.as_dict()


async def _environment_planes(org_id: str) -> dict[str, Database]:
    """The control plane of every environment the org holds, by environment name."""
    from provisa.api.app import ensure_org_runtime
    from provisa.core.env_store import list_envs

    planes: dict[str, Database] = {}
    for env in await list_envs(_admin_pool(), org_id):
        runtime = await ensure_org_runtime(org_id, env["name"])
        if runtime.model_db is None:
            raise ApiError(
                409,
                "orgs.no_tenant_runtime",
                f"Org {org_id!r} has no tenant runtime — it may still be provisioning.",
                org=org_id,
            )
        planes[env["name"]] = runtime.model_db
    return planes


async def _drop(org_id: str, owner_id: str, name: str, actor: str | None) -> dict:
    """Delete one secret from one vault.

    REQ-1918: an org secret is refused while any stored value of the org names it; the refusal
    lists each one with the environment it is in, and nothing is removed.
    """
    _must_be_writable(org_id)
    await _must_exist(org_id)
    environments = await _environment_planes(org_id) if owner_id == ORG_OWNER else None
    try:
        removed = await secrets_store.remove(
            _admin_pool(), org_id, name, owner_id=owner_id, environments=environments
        )
    except secrets_store.SecretDeleteRefused as refused:
        raise ApiError(
            409,
            "secrets.still_referenced",
            str(refused),
            org=org_id,
            name=name,
            count=len(refused.references),
            references=[r.as_dict() for r in refused.references],
        ) from refused
    if not removed:
        raise ApiError(
            404,
            "secrets.not_found",
            f"There is no secret named {name!r} in this vault.",
            org=org_id,
        )
    scope = "secret" if owner_id == ORG_OWNER else "user_secret"
    await _audit(org_id, actor, f"{scope}.deleted", name)
    return {"deleted": name}


# ---------------------------------------------------------------- the ORG vault (org_settings)


@router.get("/secrets")
async def list_secrets(request: Request, org_id: str) -> dict:
    """What the ORG holds, by name, and which service is holding it."""
    await _org_guard(request, org_id)
    return await _list_vault(org_id, ORG_OWNER)


@router.put("/secrets/{name}")
async def put_secret(request: Request, org_id: str, name: str, body: SecretBody) -> dict:
    """Create or replace one org secret. Storing it HERE is the act that shares it."""
    actor = await _org_guard(request, org_id)
    stored = await _store(org_id, ORG_OWNER, name, body, actor)
    # The new value is one the org's redaction rules hold from now on (REQ-2087).
    await refresh_org(org_id, every_environment=True)
    return stored


@router.delete("/secrets/{name}")
async def delete_secret(request: Request, org_id: str, name: str) -> dict:
    """Delete one org secret."""
    actor = await _org_guard(request, org_id)
    dropped = await _drop(org_id, ORG_OWNER, name, actor)
    await refresh_org(org_id, every_environment=True)
    return dropped


# ------------------------------------------------------------- the PERSONAL vault (REQ-1560)


@router.get("/my-secrets")
async def list_my_secrets(request: Request, org_id: str) -> dict:
    """What the CALLER holds in this org. Never anyone else's -- there is no way to ask."""
    return await _list_vault(org_id, await _personal_owner(request, org_id))


@router.put("/my-secrets/{name}")
async def put_my_secret(request: Request, org_id: str, name: str, body: SecretBody) -> dict:
    """Create or replace one of the caller's own secrets."""
    owner = await _personal_owner(request, org_id)
    return await _store(org_id, owner, name, body, owner)


@router.delete("/my-secrets/{name}")
async def delete_my_secret(request: Request, org_id: str, name: str) -> dict:
    """Delete one of the caller's own secrets."""
    owner = await _personal_owner(request, org_id)
    return await _drop(org_id, owner, name, owner)
