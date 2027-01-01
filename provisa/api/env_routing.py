# Copyright (c) 2026 Kenneth Stott
# Canary: 9f8ea78b-6572-466c-b41a-6b261bd12a6a
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Which environment a request is served by (REQ-1487, REQ-1488, REQ-1529).

A request names an environment in the ``x-provisa-env`` header, and one that names none is served
by ``prod``. That is the whole selection rule; what this module adds is that the name is CHECKED
before anything is bound to it.

WHY IT IS CHECKED AND NOT TRUSTED. Binding an environment picks the schema every repository query
reads and the runtime whose source pools and bindings answer it. An unchecked name would reach
:func:`provisa.core.db.init_schema` through the runtime build, which creates the schema it is given
-- so a typo would not fail, it would silently CREATE a nameless empty environment and serve it.
The environment must already exist in the org's ``environments`` table, and the org is the
authenticated one: an environment is a copy of ONE org's model, so naming another org's
environment is not a lookup that can succeed.

WHY IT REFUSES RATHER THAN FALLING BACK TO PROD. An unknown environment served as prod is the worst
available answer: a caller who believed they were writing to a branch would write to production and
get a success. A name that cannot be honoured is a 404.

WHO MAY BE SERVED BY ONE (REQ-1573). Naming a non-prod environment needs the ``environment_switch``
right. The check belongs HERE, at the selection, because the environment is bound before any route
is reached — so one gate covers HTTP, GraphQL, SQL and the wire protocols at once, and a surface
added later inherits it rather than needing to remember it. prod needs no right: it is what a
request naming nothing is served by, and refusing it would refuse every request.
"""

# Requirements: REQ-1487, REQ-1488, REQ-1503, REQ-1523, REQ-1529, REQ-1573, REQ-1596

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import select

from provisa.api.admin._platform_guard import is_unsecured, is_unsecured_user
from provisa.core.env_reaper import utcnow
from provisa.core.environments import PROD, is_env_name

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable
    from datetime import datetime

    from provisa.auth.models import AuthIdentity
    from provisa.core.database import Database

#: The header carrying the selection (REQ-1487). An environment is not a DNS label and not a path
#: segment: the same URL serves every environment, and the header says which.
ENV_HEADER = "x-provisa-env"


#: The right to be served by an environment other than prod (REQ-1573).
SWITCH_CAPABILITY = "environment_switch"


class EnvironmentRefused(Exception):
    """The environment a request or session would be served by cannot serve it: the base of the two
    reasons below, which a wire protocol refuses alike, as it has no 404 and 403 to tell apart."""


class EnvironmentSelectionError(EnvironmentRefused):
    """The request named an environment that cannot be served, with the reason it cannot."""


class EnvironmentRightError(EnvironmentRefused):
    """The request named an environment the caller holds no right to be served by (REQ-1573).

    Distinct from :class:`EnvironmentSelectionError` because the answers differ: that one means the
    environment does not exist (404), this one means it does and you may not have it (403). Telling
    an analyst their branch name is unknown would be a lie about the org's model.
    """


def may_switch(capabilities: set[str]) -> bool:
    """Whether a principal holding ``capabilities`` may be served by a non-prod environment."""
    return SWITCH_CAPABILITY in capabilities


def env_header_value(headers) -> str | None:
    """The environment a raw ASGI header list names, or ``None`` if it names none.

    Accepts the ASGI ``[(b"name", b"value"), ...]`` list because the org routing middleware is
    plain ASGI (it has no ``Request``); an empty header is the same as an absent one, since a client
    that sends the header blank has named nothing.
    """
    for name, value in headers:
        if name.lower() == ENV_HEADER.encode():
            decoded = value.decode("latin-1").strip()
            return decoded or None
    return None


async def select_environment(
    admin_db: "Database | None",
    org_id: str,
    requested: str | None,
    capabilities: set[str] | None = None,
    pinned: str | None = None,
) -> str:
    """The environment ``org_id`` is to be served in, refusing a name it cannot be served in.

    ``None`` and ``prod`` both give ``prod`` without a lookup: prod exists for every org from
    creation (REQ-1487) and cannot be deleted, so there is nothing a query could tell us.

    ``pinned`` is the environment this membership is confined to (REQ-1596), and it inverts both of
    those defaults: naming nothing gives the pin rather than prod, and naming anything else -- prod
    included -- is refused. A sandbox visitor who could decline the header would be served the org's
    production data, which is the one thing the pin exists to prevent. The pin does NOT require
    ``environment_switch``: it is not a switch, it is where this member lives, and the sandbox role
    withholds that right precisely so the visitor cannot leave. The existence and expiry checks
    below still apply to it -- an expired sandbox stops serving on its deadline like any other.
    """
    if pinned is not None:
        if requested is not None and requested != pinned:
            raise EnvironmentRightError(
                f"this membership is confined to environment {pinned!r} "
                f"and cannot be served by {requested!r}"
            )
        return await _existing_env(admin_db, org_id, pinned)
    if requested is None or requested == PROD:
        return PROD
    if admin_db is None:
        # Not a selection failure and so not a 404: the environments table lives on the admin plane,
        # and a request naming an environment before that plane is bound reached a server that
        # cannot answer the question at all.
        raise RuntimeError(
            f"cannot honour {ENV_HEADER}={requested!r}: no admin control plane is bound"
        )
    if not is_env_name(requested):
        raise EnvironmentSelectionError(f"{requested!r} is not a legal environment name")
    # REQ-1573: the right is checked before the lookup, so a caller who may not switch learns
    # nothing about which environments the org has. ``None`` is dev/no-auth mode — the same
    # exemption every other capability gate makes (provisa.api.admin.capabilities), and the reason
    # it is None rather than an empty set: an unauthenticated deployment has no roles to read, which
    # is not the same as a principal whose roles carry nothing.
    if capabilities is not None and not may_switch(capabilities):
        raise EnvironmentRightError(
            f"being served by environment {requested!r} requires the "
            f"{SWITCH_CAPABILITY!r} capability"
        )
    return await _existing_env(admin_db, org_id, requested)


async def resolve_selected_env(
    admin_db: "Database | None",
    org_id: str,
    identity,
    requested: str | None,
    capabilities: set[str] | None,
) -> str:
    """The environment ``org_id`` serves this request from (REQ-1596).

    Single source of truth for both the role read (:mod:`provisa.auth.middleware`) and the
    request binding (:class:`provisa.api.app._OrgRoutingMiddleware`) -- the two must agree or a
    role granted in one environment is invisible to the request bound to another. Reads the
    membership pin (REQ-1596) and defers to :func:`select_environment` for the existence, expiry
    and right checks.

    A SANDBOX VISITOR IS SERVED THEIR OWN ENVIRONMENT BECAUSE THEIR MEMBERSHIP IS PINNED TO IT
    (redemption writes the pin), not because a name is derived from who they are. So a member of
    the sandbox org with no pin -- its administrators, the platform's -- is served what they name,
    and a visitor whose environment is gone or expired is refused like anybody else whose
    environment is: there is no other environment a refusal could quietly become (REQ-1487).
    """
    pinned_env = await _membership_pin(admin_db, org_id, identity)
    # REQ-1503: a non-interactive credential addresses exactly one environment, and the
    # environment comes FROM the credential. A header naming another is refused rather than
    # resolved in favour of either, and naming none is served by the credential's own.
    credential_env = getattr(identity, "credential_env", None)
    if credential_env is not None:
        # REQ-1596 (amended 2026-12-15, A PIN OUTRANKS A TOKEN): a member pinned to an environment
        # is served only there. A token issued into another -- before the pin was written -- is
        # refused, never served the environment the pin exists to keep its holder out of.
        if pinned_env is not None and pinned_env != credential_env:
            raise EnvironmentRightError(
                f"this membership is confined to environment {pinned_env!r}; this credential "
                f"addresses environment {credential_env!r} and cannot be served"
            )
        if requested is not None and requested != credential_env:
            raise EnvironmentRightError(
                f"this credential addresses environment {credential_env!r} and cannot be served "
                f"by {requested!r}"
            )
        return await _existing_env(admin_db, org_id, credential_env)

    return await select_environment(admin_db, org_id, requested, capabilities, pinned_env)


async def _membership_pin(admin_db: "Database | None", org_id: str, identity) -> str | None:
    """The environment ``identity``'s membership of ``org_id`` is confined to (REQ-1596), or None
    when it is confined to none. A principal with no account -- none, or the anonymous dev one --
    holds no membership, and no admin plane bound means no membership row to read."""
    if identity is None or admin_db is None:
        return None
    user_id = getattr(identity, "user_id", None)
    if not user_id or is_unsecured_user(user_id):
        return None
    from provisa.core.schema_admin import user_org_memberships

    async with admin_db.acquire() as conn:
        result = await conn.execute_core(
            select(user_org_memberships.c.env_name).where(
                (user_org_memberships.c.user_id == user_id)
                & (user_org_memberships.c.org_id == org_id)
            )
        )
        row = result.fetchone()
    return None if row is None else row[0]


async def serve_session_env(state, org_id: str, identity) -> str:
    """The environment a wire-protocol session in ``org_id`` is served by, its runtime built
    (REQ-1503, REQ-1596).

    pgwire, Bolt, Flight SQL, gRPC and MCP name no environment -- they carry no
    ``x-provisa-env`` header -- so this is HTTP's rule for a request naming none
    (:func:`resolve_selected_env`): the membership's pin, refusing a credential that addresses
    another; else the credential's own environment; else prod. One rule, so a token issued for a
    non-production environment, and a member pinned to one, is served that environment on every
    protocol, never production. Naming nothing asks for no switch, so no right is judged
    (``capabilities`` is never read for it). An environment that cannot serve the session -- gone,
    expired, or not the pin -- raises :class:`EnvironmentRefused`.
    """
    from provisa.api.app import ensure_serving_runtime

    env = await _session_env(state, org_id, identity)
    # A single-tenant deployment's prod runtime is the one its boot built (REQ-1235).
    if getattr(state, "multitenancy", False) or env != PROD:
        await ensure_serving_runtime(org_id, env)
    await _settle_owner(state, org_id, env, identity)
    return env


async def still_serves(state, org_id: str, env: str, identity) -> "datetime | None":
    """Whether a session served ``env`` is served it still (REQ-1523), and until when.

    A wire session picks its environment once, at sign-in (:func:`serve_session_env`); HTTP picks
    it on every request. So a session asks again by the same rule, and is served ``env`` no
    further when the rule no longer gives ``env``: the environment expired or was deleted, or the
    member is pinned to another (:class:`EnvironmentRefused`). What owning it confers is settled on
    ``identity`` anew. Returns the instant the environment's expiry names -- the deadline it stops
    serving at without any write announcing it -- or None when it carries none.
    """
    now = await _session_env(state, org_id, identity)
    if now != env:
        raise EnvironmentRightError(
            f"this session was served environment {env!r}, and its principal is now served "
            f"{now!r}; sign in again"
        )
    await _settle_owner(state, org_id, env, identity)
    return await env_expiry(state.admin_db, org_id, env)


async def env_expiry(admin_db: "Database | None", org_id: str, name: str) -> "datetime | None":
    """The instant environment ``name`` of ``org_id`` stops serving (REQ-1523); None when it carries
    no expiry. prod carries none. :class:`EnvironmentSelectionError` when the org has no such
    environment."""
    if name == PROD:
        return None
    if admin_db is None:
        raise RuntimeError(f"cannot honour environment {name!r}: no admin control plane is bound")
    from provisa.core.env_store import get_env

    row = await get_env(admin_db, org_id, name)
    if row is None:
        raise EnvironmentSelectionError(f"org {org_id!r} has no environment named {name!r}")
    return row["expires_at"]


async def _session_env(state, org_id: str, identity) -> str:
    """The environment HTTP's rule for a request naming none serves ``identity`` in ``org_id``, on
    every deployment: a single-tenant one reads the member's pin as HTTP does there (REQ-1596), and
    reads nothing for a principal that could hold none (:func:`resolve_selected_env`)."""
    if identity is None:
        # Unsecured: no credential names an environment and no membership pins one.
        return PROD
    return await resolve_selected_env(state.admin_db, org_id, identity, None, None)


async def admit_served_env(
    admin_db: "Database | None", org_id: str, name: str
) -> "datetime | None":
    """Admit one statement of a session served environment ``name`` of ``org_id``, as HTTP admits
    each request (REQ-1523, REQ-1600): refused once the environment is deleted or its expiry has
    passed (:class:`EnvironmentSelectionError`), whatever wrote that expiry and whether or not any
    stamp moved; and, being used, its idle expiry is renewed. Returns the expiry the row named
    when read -- the deadline the session is held to until its next statement."""
    row = await _open_env_row(admin_db, org_id, name)
    return None if row is None else row["expires_at"]


async def _open_env_row(admin_db: "Database | None", org_id: str, name: str) -> "dict | None":
    """The registry row of ``name`` if the org has it and it has not expired, its idle expiry
    renewed; None for prod, which has no expiry to read. Refuses it otherwise."""
    if name == PROD:
        return None
    if admin_db is None:
        # Not a selection failure and so not a 404: the environments table lives on the admin plane,
        # and a request naming an environment before that plane is bound reached a server that
        # cannot answer the question at all.
        raise RuntimeError(f"cannot honour environment {name!r}: no admin control plane is bound")
    from provisa.core.env_store import get_env

    row = await get_env(admin_db, org_id, name)
    if row is None:
        raise EnvironmentSelectionError(f"org {org_id!r} has no environment named {name!r}")
    # REQ-1523: the deadline is the instant the expiry names, not the instant the sweep next runs.
    # ``provisa.core.env_reaper`` drops the schemas on a schedule, so between two ticks an expired
    # environment is still physically there and would still serve -- which would make the expiry a
    # suggestion. Refusing here is what makes it the deadline it was promised to be.
    expires_at = row["expires_at"]
    if expires_at is not None and expires_at <= utcnow():
        raise EnvironmentSelectionError(
            f"environment {name!r} expired at {expires_at.isoformat()} and is being deleted"
        )
    # REQ-1600: and being served is what a sliding expiry is measured from. An environment carrying
    # an idle TTL is promised to survive as long as it is used, so the request that reaches it here
    # -- the last point at which the routing knows the environment was actually reached -- restates
    # the deadline. A no-op for REQ-1523's fixed expiry, which being used is no argument against.
    from provisa.core.env_store import renew_idle_expiry

    await renew_idle_expiry(admin_db, org_id, name)
    return row


async def _settle_owner(state, org_id: str, env: str, identity) -> None:
    # REQ-1528: the environment is settled, so what owning it confers is settled with it, as on
    # HTTP. An unsecured session has no principal to own anything, and prod confers nothing by
    # being owned: a session served prod holds no owner right, whatever an earlier binding of the
    # same identity settled (bind_owner_capabilities clears it there).
    if identity is not None:

        async def _held_now() -> set[str]:
            # A wire session's identity carries no roles of its own: what its principal holds is
            # read for each statement, in the environment that serves it (REQ-1602), as the
            # surfaces read the roles it acts as (held_assignments.sign_in_roles).
            from provisa.auth.held_assignments import held_assignments
            from provisa.core.request_context import serving

            with serving(org_id, env):
                return {a.role_id for a in await held_assignments(state, identity, org_id)}

        await _bind_owner(state.admin_db, org_id, env, identity, _held_now)


async def bind_owner_capabilities(
    admin_db: "Database | None", org_id: str, env: str, identity: "AuthIdentity"
) -> None:
    """Settle what ``identity`` holds by OWNING ``env``, the environment being bound (REQ-1528).

    Asked here because this is where the environment is bound: the grant is derived from
    ``environments.created_by`` at authorization time, for this environment and no other, so every
    capability gate behind the binding reads one answer. Set on every binding, so an owner who
    moves to somebody else's environment leaves the grant behind.

    prod is never asked about: the row provisioning writes has no creator, and its rights are the
    org's own, held the ordinary way.

    ``identity.roles`` are the roles its principal holds for this request, as its caller settled
    them (the HTTP auth middleware; a data-change command's acting role): a personal access
    token's owner rights reach only the scopes among them.
    """
    from provisa.security.rights import role_ids_from_claims

    async def _settled() -> set[str]:
        return role_ids_from_claims(identity.roles)

    await _bind_owner(admin_db, org_id, env, identity, _settled)


async def _bind_owner(
    admin_db: "Database | None",
    org_id: str,
    env: str,
    identity: "AuthIdentity",
    held_now: "Callable[[], Awaitable[set[str]]]",
) -> None:
    """:func:`bind_owner_capabilities`, a token's owner rights narrowed to its scopes among
    ``held_now()``, the roles its principal holds now (read only for a token that owns ``env``)."""
    if env == PROD or admin_db is None or is_unsecured(identity):
        identity.env_capabilities = frozenset()
        return
    from provisa.core import env_authority

    within = await env_authority.capabilities_within(admin_db, org_id, env, identity.user_id)
    from provisa.auth.held_assignments import live_scopes, token_scopes

    if within and token_scopes(identity) is not None:
        # REQ-1263 (amended 2026-12-15, OWNER RIGHTS FOLLOW THE TOKEN'S SCOPES; A TOKEN NEVER
        # OUTLIVES ITS OWNER'S RIGHTS): ownership reaches a personal access token only as far as
        # its scopes its owner holds now do -- a right no such scope carries is not given by owning
        # the environment. Judged by the org's own prod role definitions, as every environment
        # right is (org_env_capabilities), never by the environment's own copy.
        from provisa.auth.middleware import org_env_capabilities

        scopes = live_scopes(identity, await held_now())
        assert scopes is not None  # a token: token_scopes answered its scopes
        reach = await org_env_capabilities(identity, org_id, scopes)
        if reach is None:
            raise RuntimeError("a personal access token resolved to the unsecured dev principal")
        within = within & frozenset(reach)
    identity.env_capabilities = within


async def _existing_env(admin_db: "Database | None", org_id: str, name: str) -> str:
    """``name`` if the org has it and it has not expired, refusing it otherwise
    (:func:`_open_env_row`).

    Separate from the right check above because the pin reaches it without one: what the two callers
    share is the question of whether the environment is still there to be served, and that answer
    must not differ between a named environment and a pinned one.
    """
    await _open_env_row(admin_db, org_id, name)
    return name
