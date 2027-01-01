# Copyright (c) 2026 Kenneth Stott
# Canary: 3d7c1b96-8a04-4e52-b1f7-2c9e6d40a5b8
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Authorization gates for the admin settings surfaces (REQ-1337, REQ-1349).

Three rights, three scopes: ``platform_settings`` is the deployment, ``org_settings`` is the org
being acted in, ``observability`` is read-only performance and health. Each gate names its right —
no gate here ever tests a role name.
"""

# Requirements: REQ-1297, REQ-1337, REQ-1349

from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING

from fastapi import Request

from provisa.api.errors import ApiError
from provisa.security.inheritance import right_not_in_parents
from provisa.security.rights import (
    DEPLOYMENT_GRANTER,
    PLATFORM_RIGHTS,
    Capability,
    OrgAdminGrantError,
    PlatformRoleGrantError,
    check_role_grant,
    is_tenant_org,
    platform_rights_in,
    role_domain_problem,
    unknown_capabilities,
)

if TYPE_CHECKING:
    from provisa.api.admin.env_rights import EnvRights

_ANONYMOUS = "anonymous"


class _DeploymentRoleDefinitions:
    """The role definitions platform rights are read from, in the shape ``_resolved_capabilities``
    reads (``.roles``): the DEPLOYMENT org's (``state.platform_roles``), never the bound org's."""

    @property
    def roles(self) -> dict[str, dict]:
        from provisa.api.app import state

        return state.platform_roles


def _bound_to_tenant_org() -> bool:  # REQ-1297
    """Whether this request is bound to an org other than the deployment's own. The platform plane
    binds none, and a single-tenant deployment has no tenant org."""
    from provisa.api.app import state
    from provisa.auth.held_assignments import root_org_id
    from provisa.core.request_context import current_org

    org_id = current_org.get()
    return org_id is not None and state.multitenancy and is_tenant_org(org_id, root_org_id(state))


def platform_rights(identity) -> set[str]:  # REQ-1327, REQ-1337
    """The PLATFORM rights (``platform_settings``, ``cross_org``) ``identity`` acts with, read from
    the DEPLOYMENT org's role definitions, where the platform grants live.

    A platform right is the deployment's, never an org's: the platform plane names no org, so a
    platform administrator's request may be bound to none, and the bound org's definitions
    (``state.roles``) are never where these rights are read. Reading them there failed "No active
    org bound" and answered 500 where the gate owed a decision. Resolved as every other right is
    (the roles the request acts as, ``_resolved_capabilities``), against those definitions.

    They are the rights of roles HELD in that org too: a request bound to a tenant org acts as
    roles the tenant granted, so it carries none (REQ-1297). A role id says nothing across orgs.
    """
    from provisa.api.admin.capabilities import _resolved_capabilities

    if _bound_to_tenant_org():
        return set()
    return platform_rights_in(_resolved_capabilities(identity, _DeploymentRoleDefinitions()))


def refuse_token_for_another_env(request: Request) -> None:  # REQ-1503
    """Refuse a token issued for another environment than prod from what no environment holds: the
    deployment's settings, the organizations it hosts, and a person's account and the
    organizations it belongs to. The one rule of every platform and account route: whatever its
    owner may do there, a token acts only in the environment it was issued for."""
    from provisa.api.admin.env_rights import refuse_token_for_another

    refuse_token_for_another(request, getattr(request.state, "active_org_id", None))


def require_platform_settings(request: Request) -> None:  # REQ-1337
    """Raise 403 unless the caller holds the ``platform_settings`` right.

    The check reads a RIGHT, never a role name: which roles carry the right is decided once, at
    seed time, by the deployment's tenancy mode (``apply_tenancy_role_grants``). In a multitenant
    deployment org_admin does not hold it, so an org administrator can neither read nor change the
    federation engine, cache storage, encryption provider, auth provider, the config file, or the
    query-engine lifecycle. platform_admin holds it in both modes.

    A token issued for another environment than prod is refused first (REQ-1503).

    Dev mode (no auth configured — anonymous identity) is allowed, matching every other admin gate.
    """
    refuse_token_for_another_env(request)
    if has_platform_settings(request):
        return
    raise ApiError(
        403, "platform.settings_capability_required", "platform_settings capability required"
    )


def has_platform_settings(request: Request) -> bool:  # REQ-1349
    """Whether the caller holds ``platform_settings`` — the non-raising form of the gate above.

    For surfaces that serve BOTH scopes from one door: ``GET /admin/settings`` is read by ordinary
    pages (the domain filter, the tables and sources views), so it cannot carry a blanket gate.
    It omits the deployment-wide blocks for a caller without the right instead of refusing.
    """
    if is_anonymous(request):
        return True  # dev mode — no auth configured
    identity = getattr(request.state, "identity", None)
    return Capability.PLATFORM_SETTINGS.value in platform_rights(identity)


def _require_right(request: Request, right: str) -> None:
    """Shared body of the org-scoped gates below: the named right, and nothing in its place."""
    from provisa.api.admin.capabilities import _resolved_capabilities
    from provisa.api.app import state

    if is_anonymous(request):
        return  # dev mode — no auth configured
    identity = getattr(request.state, "identity", None)
    caps = _resolved_capabilities(identity, state)
    if right in caps:
        return
    raise ApiError(403, "platform.right_required", f"{right} capability required", right=right)


def has_right(request: Request, right: str) -> bool:  # REQ-1592
    """The non-raising twin of :func:`_require_right`, for surfaces that OMIT rather than refuse.

    The workbook report (REQ-1592) is one document covering several object types, each gated on its
    own right. Refusing the whole download because one sheet is out of reach would make the report
    useless to every role but the org administrator, so the sheet is left out instead and the
    leading Report sheet names what was omitted. Same two answers as the raising form: dev/no-auth
    holds everything, otherwise the named right decides.
    """
    from provisa.api.admin.capabilities import _resolved_capabilities
    from provisa.api.app import state

    if is_anonymous(request):
        return True  # dev mode — no auth configured
    identity = getattr(request.state, "identity", None)
    caps = _resolved_capabilities(identity, state)
    return right in caps


def require_org_settings(request: Request) -> None:  # REQ-1349
    """Raise 403 unless the caller holds ``org_settings``.

    Gates surfaces whose subject is the org bound to the request — its AI model / NL provider
    overrides, domains, scheduled tasks, creation requests. The org being acted in is decided by
    the request's ``active_org_id`` (the org-runtime router), so this gate only answers "may you
    change org settings at all"; which org it lands in is never this gate's choice.
    """
    _require_right(request, Capability.ORG_SETTINGS.value)


async def require_org_wide_settings(request: Request) -> None:  # REQ-1349, REQ-1503, REQ-1539
    """:func:`require_org_settings` for what the organization keeps beside every environment --
    its key, its file folder, its storage, its redaction rules: the right as prod defines and
    assigns it (``env_rights.org_rights``), whichever environment serves the request."""
    from provisa.api.admin._guards import require_active_org_id
    from provisa.api.admin.capabilities import _resolved_capabilities
    from provisa.api.admin.env_rights import org_rights

    if is_anonymous(request):
        return  # dev mode — no auth configured
    held = await org_rights(request, require_active_org_id(request))
    right = Capability.ORG_SETTINGS.value
    if right not in _resolved_capabilities(held.identity, held):
        raise ApiError(403, "platform.right_required", f"{right} capability required", right=right)


def require_observability(request: Request) -> None:  # REQ-1349
    """Raise 403 unless the caller holds ``observability`` (read-only performance and health)."""
    _require_right(request, Capability.OBSERVABILITY.value)


def is_anonymous(request: Request) -> bool:  # REQ-1913
    """Whether the caller is the anonymous identity of a deployment with no auth provider."""
    return is_unsecured(getattr(request.state, "identity", None))


def is_unsecured_user(user_id: str | None) -> bool:  # REQ-1265, REQ-1913
    """Whether ``user_id`` is that of the one caller of a deployment with no sign-in configured:
    the one place the id is compared with that word. Under a configured sign-in a user id is only a
    name, whatever word a directory gives as one, and a caller with none is nobody."""
    if user_id not in (None, _ANONYMOUS):
        return False
    from provisa.api.app import state

    return not state.auth_middleware_active


def is_unsecured(identity) -> bool:  # REQ-1265, REQ-1913
    """:func:`is_unsecured_user` of the identity a request carries, None where it carries none."""
    return is_unsecured_user(getattr(identity, "user_id", None))


def request_identity(request: Request):  # REQ-1265
    """The identity ``request`` carries, for a gate that has let the unsecured caller by; 401 where
    it carries none, so that nobody is never taken for that caller."""
    identity = getattr(request.state, "identity", None)
    if identity is None:
        raise ApiError(401, "auth.authentication_required", "Authentication required")
    return identity


def granter_capabilities(request: Request) -> frozenset[str]:  # REQ-1337
    """The capability set a caller GRANTS WITH — what ``rights.check_role_grant`` compares a role's
    platform rights against. The anonymous identity of a deployment with no auth provider grants
    as the deployment itself, matching every other admin gate's dev-mode answer.

    Platform rights are the deployment's (:func:`platform_rights`); the org's own rights are the
    bound org's. On the platform plane no org is bound, and the caller grants with its platform
    rights alone (REQ-1327: the platform appoints an org's admins from there) -- its org rights are
    those of an org it acts in, and it acts in none.
    """
    from provisa.api.admin.capabilities import _resolved_capabilities
    from provisa.api.app import state
    from provisa.core.request_context import current_org

    if is_anonymous(request):
        return DEPLOYMENT_GRANTER  # dev mode — no auth configured
    identity = getattr(request.state, "identity", None)
    held = platform_rights(identity)
    if current_org.get() is not None:
        held |= _resolved_capabilities(identity, state) - PLATFORM_RIGHTS
    return frozenset(held)


def granter_capabilities_in(
    request: Request, held: "EnvRights"
) -> frozenset[str]:  # REQ-1337, REQ-1539
    """:func:`granter_capabilities` with the org's own rights read from ``held`` (an
    ``env_rights.EnvRights``: the caller as one environment defines and assigns them) in place of
    the environment serving the request -- for a grant into another environment than that one,
    such as the organization's own (``env_rights.org_rights``)."""
    from provisa.api.admin.capabilities import _resolved_capabilities

    if is_anonymous(request):
        return DEPLOYMENT_GRANTER  # dev mode — no auth configured
    held_rights = _resolved_capabilities(held.identity, held) - PLATFORM_RIGHTS
    return frozenset(platform_rights(held.identity) | held_rights)


def has_deployment_settings(request: Request) -> bool:  # REQ-1913
    """Whether the caller may read and edit deployment settings — the non-raising form of
    :func:`require_deployment_settings`, for ``GET /admin/settings``, which omits the
    deployment-wide blocks rather than refusing the request (ordinary pages read it)."""
    if is_anonymous(request):
        return True  # dev mode — no auth configured
    held = platform_rights(getattr(request.state, "identity", None))
    return Capability.PLATFORM_SETTINGS.value in held and Capability.CROSS_ORG.value in held


def require_deployment_settings(request: Request) -> None:  # REQ-1913, REQ-1337
    """Raise 403 unless the caller is a platform administrator — in EVERY deployment.

    The operator settings catalog is the control plane's. ``platform_settings`` alone does not
    reach it: a single-tenant deployment grants that right to org_admin (``apply_tenancy_role_
    grants``), and the catalog is not the org administrator's there either. The gate still reads
    rights, never a role name: a control-plane role is the one holding ``cross_org`` (REQ-1337 —
    withdrawn from every role but platform_admin in both tenancy modes), so the catalog needs
    ``platform_settings`` AND ``cross_org``.

    A token issued for another environment than prod is refused first (REQ-1503).

    Dev mode (no auth configured — anonymous identity) is allowed, matching every other admin
    gate; the guarded settings are refused for that caller where they are stored.
    """
    refuse_token_for_another_env(request)
    if has_deployment_settings(request):
        return
    raise ApiError(
        403,
        "platform.control_plane_role_required",
        "deployment settings are edited by a platform administrator",
    )


def require_role_grantable(  # REQ-1337
    request: Request, role_id: str, role_capabilities: Iterable[str] | None
) -> None:
    """Raise 403 unless the caller may confer (or remove) ``role_id`` — the HTTP form of
    ``rights.check_role_grant``, which is the one rule every grant path asks."""
    _require_grantable(role_id, role_capabilities, granter_capabilities(request))


def _require_grantable(
    role_id: str, role_capabilities: Iterable[str] | None, granter: Iterable[str]
) -> None:
    """``rights.check_role_grant`` for a granter holding ``granter``, refusals as HTTP 403s."""
    try:
        check_role_grant(role_id, role_capabilities, granter)
    except PlatformRoleGrantError as exc:
        raise ApiError(
            403,
            "users.platform_role_requires_platform_admin",
            f"role {role_id!r} carries platform rights; only a holder of them may grant or "
            "remove it",
            role=role_id,
            rights=exc.missing,
        ) from exc
    except OrgAdminGrantError as exc:
        raise org_admin_refusal(exc.missing) from exc


def require_roles_removable(request: Request, role_ids: Iterable[str]) -> None:  # REQ-1337
    """Raise 403 unless the caller may remove every role in ``role_ids``: each read against its
    resolved capabilities in the org the request acts in, so no role name is tested."""
    from provisa.api.app import state

    for role_id in role_ids:
        require_role_grantable(
            request, role_id, (state.roles.get(role_id) or {}).get("capabilities")
        )


async def require_held_roles_removable(
    request: Request, model_db, user_id: str, held: "EnvRights | None"
) -> None:
    """Raise 403 unless the caller may remove every role ``user_id`` holds in force in the org
    whose model database is ``model_db``: prod's, read with ``held``, the caller's rights there
    and prod's definitions (``env_rights.org_rights``, REQ-1539).

    REQ-1327 (amended 2026-11-16): removing a person from an organization removes every role they
    hold there, so it asks what removing each would ask; a holder of user_management alone cannot
    remove an organization's administrators that way either. ``held`` is None only for the
    anonymous caller, which grants as the deployment.
    """
    from sqlalchemy import select

    if held is None:
        assert is_anonymous(request)
        return  # dev mode — no auth configured: DEPLOYMENT_GRANTER removes any role

    from provisa.auth.role_grants import in_force
    from provisa.core.schema_org import user_role_assignments as t

    async with model_db.acquire() as conn:
        rows = (
            await conn.execute_core(
                select(t.c.role_id).where(t.c.user_id == user_id, in_force()).distinct()
            )
        ).fetchall()
    require_roles_removable_in(request, [r[0] for r in rows], held)


def require_roles_removable_in(
    request: Request, role_ids: Iterable[str], held: "EnvRights | None"
) -> None:  # REQ-1337, REQ-1539
    """:func:`require_roles_removable` for roles of another environment than the one serving the
    request, such as the organization's own: each read against its definition there, and the
    caller granting with what ``held`` (``env_rights.EnvRights``) gives. ``held`` is None only for
    the anonymous caller, which grants as the deployment."""
    if held is None:
        assert is_anonymous(request)
        return  # dev mode — no auth configured: DEPLOYMENT_GRANTER removes any role
    granter = granter_capabilities_in(request, held)
    for role_id in role_ids:
        _require_grantable(role_id, (held.roles.get(role_id) or {}).get("capabilities"), granter)


def require_account_roles_grantable(
    request: Request,
    role_ids: Iterable[str],
    held: "EnvRights | None",
    beside_prod: dict[str, dict[str, dict]],
) -> None:  # REQ-1337, REQ-1539
    """Raise 403 unless the caller may confer (or remove) each of ``role_ids`` on an account
    (``local_users.roles``): a claims source the sign-in reads in every environment, so each role
    is read against every environment's definition of it -- prod's in ``held`` and each other's
    in ``beside_prod`` (``env_rights.definitions_beside_prod``) -- the caller granting with what
    ``held`` (prod's rights, ``env_rights.org_rights``) gives. ``held`` is None only for the
    anonymous caller, which grants as the deployment."""
    if held is None:
        assert is_anonymous(request)
        return  # dev mode — no auth configured: DEPLOYMENT_GRANTER grants any role
    role_ids = list(role_ids)
    require_roles_removable_in(request, role_ids, held)
    granter = granter_capabilities_in(request, held)
    for defined in beside_prod.values():
        for role_id in role_ids:
            if role_id in defined:
                _require_grantable(role_id, defined[role_id].get("capabilities"), granter)


def org_admin_refusal(missing: Iterable[str]) -> ApiError:  # REQ-1327
    """The 403 for an act that is an org_admin's (deleting the org, granting org_admin) asked by
    a caller lacking ``missing`` of org_admin's rights: user_management alone allows neither."""
    right = ", ".join(sorted(missing))
    return ApiError(403, "platform.right_required", f"{right} capability required", right=right)


def role_definition_problem(  # REQ-042, REQ-1337, REQ-1530
    request: Request,
    capabilities: Iterable[str] | None,
    inherited: Iterable[str] | None = None,
    *,
    role_id: str,
    domain_access: Iterable[str] | None,
) -> ApiError | None:
    """Why a role may not be DEFINED this way, or None when it may.

    Three refusals, asked of every surface that writes a role's definition:

    * a ``domain_access`` that lists no domain — a role is always one or more domains, or
      ``"*"`` (``rights.role_domain_problem``; the role's own list alone, as reach is never
      inherited, REQ-2155). The one exception is a role carrying only platform rights;
    * a string naming no right — the vocabulary is closed (``rights.unknown_capabilities``);
    * a platform right, held directly or through ``inherited`` (its ancestors' capabilities),
      unless the caller is a platform administrator. Defining a role is ``user_management``'s act,
      and that right is over an org's people — it does not reach authority over the deployment.

    Returned rather than raised because the GraphQL surface answers with a result, not an error.
    """
    unknown = unknown_capabilities(capabilities)
    if unknown:
        return ApiError(
            422,
            "roles.unknown_capability",
            "Unknown capability: " + ", ".join(repr(c) for c in unknown),
            capabilities=unknown,
        )
    domain_problem = role_domain_problem(role_id, capabilities, list(domain_access or ()))
    if domain_problem is not None:
        return ApiError(422, "roles.domain_required", domain_problem, role=role_id)
    platform = sorted(platform_rights_in(capabilities) | platform_rights_in(inherited))
    if platform and not has_deployment_settings(request):
        return ApiError(
            403,
            "roles.platform_right_requires_platform_admin",
            "A role carrying " + ", ".join(platform) + " is defined by a platform administrator",
            rights=platform,
        )
    return None


def role_narrowing_problem(  # REQ-2155
    role_id: str,
    parents: list[str],
    capabilities: list[str],
    domain_access: list[str],
    residency_values: list[str],
    roles: list[dict],
    domain_parents: dict[str, str | None],
) -> ApiError | None:
    """A right given that no parent holds, refused by name, or None: a role is always a subset of
    the union of its parents. ``roles`` are the stored rows, the standard roles among them."""
    refused = right_not_in_parents(
        role_id, parents, capabilities, domain_access, residency_values, roles, domain_parents
    )
    if refused is None:
        return None
    kind, right, why = refused
    return ApiError(
        422,
        "roles.right_not_in_parents",
        f"Role {role_id!r} cannot hold {kind} {right!r}: {why}",
        role=role_id,
        kind=kind,
        right=right,
    )
