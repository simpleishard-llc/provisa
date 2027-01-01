# Copyright (c) 2026 Kenneth Stott
# Canary: d2f7a4b8-3c61-4e95-8a07-6b1e9f5c2d34
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What a request's caller holds in an environment it names (REQ-1539).

What a person may do in an environment is decided by the roles assigned to them there: each
environment holds its own role definitions and its own assignments. A request is SERVED by one
environment and may CHANGE another -- a merge, a deploy, an approval name theirs in the path or on
the request row -- so the rights the request carries, those of the environment serving it, are not
the answer for the one it changes. :func:`rights_in` is.

Rights still follow the roles a request acts as (REQ-2060), chosen among those assigned in the
environment changed as the sign-in chooses among those it reads (:func:`_acting`). Owning the
environment confers what it does inside it (REQ-1528), and owning the serving one confers nothing
elsewhere. A token's owner may hold a right in many environments; the token exercises it in the
one it was issued for (REQ-1503, :func:`token_elsewhere`).

The definitions and the assignments are read from the environment's schema in the org's model
store, not from its runtime: changing an environment builds no runtime for it, and one whose model
does not build can still be deployed to.
"""

# Requirements: REQ-1263, REQ-1503, REQ-1528, REQ-1530, REQ-1539, REQ-2060, REQ-2155

from __future__ import annotations

import copy
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from provisa.api.admin._platform_guard import is_unsecured
from provisa.core.environments import PROD
from provisa.core.request_context import active_env

if TYPE_CHECKING:
    from fastapi import Request

    from provisa.core.database import Connection, Database


@dataclass(frozen=True)
class EnvRights:
    """The caller as one environment knows them: ``identity``, acting as the roles held there, and
    ``roles``, that environment's definitions. Given to the capability checks
    (``provisa.api.admin.capabilities``) as their identity and their state."""

    identity: Any
    roles: dict[str, dict]


@dataclass(frozen=True)
class _EnvironmentStore:
    """One environment's schema on its org's model store."""

    db: "Database"
    schema: str

    @asynccontextmanager
    async def acquire(self) -> "AsyncIterator[Connection]":
        async with self.db.acquire() as conn, conn.transaction(), conn.in_schema(self.schema):
            yield conn


def served_by_prod(env: str) -> bool:
    """Whether ``env`` is prod and prod serves the request: its roles and assignments are then the
    ones the request was signed in with. A request another environment serves may have been signed
    in with that one's definitions, or with prod's assignments, so no other case is the same."""
    return env == PROD and active_env() == PROD


def token_elsewhere(request: "Request", *envs: str) -> str | None:  # REQ-1503
    """The environment the request's credential was issued for, when that is none of ``envs``: a
    token acts only in its own environment, whatever its owner holds in another. None for one that
    may act there -- a session, and a demo sandbox's token, which addresses its whole sandbox."""
    issued_for = getattr(getattr(request.state, "identity", None), "credential_env", None)
    return None if issued_for is None or issued_for in envs else issued_for


def refuse_token_for_another(request: "Request", org_id: str | None) -> None:  # REQ-1503
    """Refuse a token issued for another environment than prod from acting on the organization
    itself, or on an account: a token acts only in the environment it was issued for, and the
    organization's own is prod. ``org_id`` names the org in the refusal; None where the request
    is bound to none."""
    from provisa.api.errors import ApiError

    issued_for = token_elsewhere(request, PROD)
    if issued_for is not None:
        raise ApiError(
            403,
            "orgs.token_addresses_another",
            f"This token was issued for environment {issued_for!r}; a change to the organization "
            f"needs one issued for {PROD!r}.",
            org=org_id,
            token_env=issued_for,
        )


async def org_rights(request: "Request", org_id: str) -> EnvRights:  # REQ-1503, REQ-1539
    """What the caller holds over the organization itself -- its members and administrators, its
    invitations, its deletion, the settings and stores it keeps beside every environment: prod's
    roles and assignments, prod being the organization's own environment, whichever one serves the
    request (:func:`refuse_token_for_another` first). ``org_id`` must exist and be the org the
    request is bound to."""
    refuse_token_for_another(request, org_id)
    return await rights_in(request, org_id, PROD)


def bound_rights(request: "Request") -> EnvRights:
    """What the request itself carries: its caller's rights in the environment serving it."""
    from provisa.api.app import state

    return EnvRights(getattr(request.state, "identity", None), state.roles)


async def rights_in(request: "Request", org_id: str, env: str) -> EnvRights:
    """What the caller holds in environment ``env`` of ``org_id``, which must exist and be the org
    the request is bound to."""
    identity = getattr(request.state, "identity", None)
    if identity is None or is_unsecured(identity):
        # With no sign-in there is no one to ask about: every capability gate admits the
        # request without reading a role. Under one, a request nobody makes holds nothing.
        return EnvRights(identity, {})
    if served_by_prod(env):
        return bound_rights(request)
    from provisa.api.admin.orgs_router import _org_model_db
    from provisa.api.app import state
    from provisa.api.env_routing import bind_owner_capabilities
    from provisa.auth.middleware import _assignments_to_claims
    from provisa.auth.held_assignments import (
        CLAIMS,
        is_bootstrap_claimant,
        read_held,
        root_org_id,
        settle,
    )
    from provisa.core.environments import org_schema
    from provisa.security.rights import is_control_plane_role

    store = _EnvironmentStore(await _org_model_db(org_id), org_schema(org_id, env))
    async with store.acquire() as conn:
        roles = await _definitions(conn)
    auth = state.auth_config or {}
    # Read and settled as a sign-in's are (provisa.auth.held_assignments), by this environment's
    # definitions.
    assigned = await settle(
        await read_held(
            store,
            identity,
            auth.get("assignments_source", CLAIMS),
            auth.get("default_assignments") or [],
        ),
        identity=identity,
        claimant=await is_bootstrap_claimant(state, identity.user_id),
        org_id=org_id,
        root_org_id=root_org_id(state) if state.multitenancy else None,
        tenant_roles=roles,
        roles_now=lambda: roles,
    )
    acting = _acting(request, identity, [a.role_id for a in assigned], roles)
    there = copy.copy(identity)
    there.roles = _assignments_to_claims(assigned)
    there.acting_roles = _assignments_to_claims([a for a in assigned if a.role_id in acting])
    # REQ-1528: what owning this environment confers, in place of what owning the serving one did,
    # added when the request acts as every data-plane role held here, or as every role its sign-in
    # let it name: a caller whose roles differ here could name no more (``identity.acts_as_all``,
    # None on a command's caller whose roles nothing settled).
    there.acts_as_all = (
        identity.acts_as_all is True
        or {
            a.role_id
            for a in assigned
            if a.role_id in roles and not is_control_plane_role(a.role_id, roles)
        }
        <= acting
    )
    await bind_owner_capabilities(state.admin_db, org_id, env, there)
    return EnvRights(there, roles)


async def definitions_beside_prod(org_id: str) -> dict[str, dict[str, dict]]:  # REQ-1539
    """Every environment of ``org_id`` but prod, each with its own role definitions, read from
    its schema as :func:`rights_in` reads them: for a role that applies in every environment, such
    as one on an account (``local_users.roles``), granted as each defines it."""
    from provisa.api.admin.orgs_router import _org_model_db
    from provisa.api.app import state
    from provisa.core.env_store import list_envs
    from provisa.core.environments import org_schema

    assert state.admin_db is not None  # the platform plane is up before any request is served
    db = await _org_model_db(org_id)
    defined: dict[str, dict[str, dict]] = {}
    for env in await list_envs(state.admin_db, org_id):
        if env["name"] == PROD:
            continue
        async with _EnvironmentStore(db, org_schema(org_id, env["name"])).acquire() as conn:
            defined[env["name"]] = await _definitions(conn)
    return defined


def _acting(
    request: "Request", identity: Any, assigned: list[str], roles: dict[str, dict]
) -> set[str]:
    """The roles, of those ``assigned`` in an environment, that the request acts as there, by the
    sign-in's own rule: the ones it names (``X-Provisa-Role``); naming none, a personal access
    token acts as its first live scope (REQ-1263), and a person as every role held (REQ-2155) but
    a control-plane one, which acts only when named (REQ-1327)."""
    from provisa._encoders.token import role_names
    from provisa.auth.held_assignments import live_scopes
    from provisa.security.rights import is_control_plane_role

    named = role_names(request.headers.get("x-provisa-role") or "")
    if named:
        return set(named)
    scopes = live_scopes(identity, assigned)
    if scopes is not None:
        return set(scopes[:1])
    return {r for r in assigned if not is_control_plane_role(r, roles)}


async def _definitions(conn: "Connection") -> dict[str, dict]:
    """The environment's roles as its runtime would hold them: each with what it inherits, and its
    domains down the domain tree."""
    from provisa.core.repositories import domain as domain_repo
    from provisa.core.repositories import role as role_repo
    from provisa.security import domain_tree
    from provisa.security.inheritance import flatten_role_dicts
    from provisa.security.row_filters import with_owner_grant

    parents = domain_tree.parent_map(await domain_repo.list_all(conn))
    rows = with_owner_grant(await role_repo.list_all(conn))
    return {r["id"]: r for r in flatten_role_dicts(domain_tree.flatten_role_domains(rows, parents))}
