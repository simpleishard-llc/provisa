# Copyright (c) 2026 Kenneth Stott
# Canary: 15fd6612-3d0c-4cb4-aa4a-a4d598752fa8
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Admin endpoints for org invite token management."""

# Requirements: REQ-120, REQ-125

from __future__ import annotations

import logging
from collections.abc import Iterable
from typing import TYPE_CHECKING

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field
from sqlalchemy import delete as _delete, select

from provisa.api.admin._platform_guard import is_anonymous, request_identity
from provisa.api.errors import ApiError
from provisa.core.database import Database
from provisa.core.org_invite import (
    ENV_POLICIES,
    ENV_POLICY_NONE,
    ENV_POLICY_PER_VISITOR,
    ENV_POLICY_SHARED,
    SANDBOX_ROLE,
    unspent,
)
from provisa.core.schema_admin import org_invites, orgs, user_org_memberships
from provisa.security.rights import Capability, can_act_cross_org

if TYPE_CHECKING:
    from provisa.api.admin.env_rights import EnvRights

log = logging.getLogger(__name__)

router = APIRouter(prefix="/admin/invites", tags=["admin"])


def _pool(_request: Request) -> Database:  # pyright: ignore[reportUnusedParameter]
    # org_invites/orgs live in the platform control plane.
    from provisa.api.app import state

    assert state.admin_db is not None
    return state.admin_db


def _holds_cross_org(identity) -> bool:  # REQ-1327, REQ-1337
    """Whether ``identity`` acts as a platform administrator: ``cross_org`` read by
    :func:`platform_rights` from the roles the request ACTS as (REQ-1602), against the DEPLOYMENT
    org's role definitions, where the platform grants live -- never the bound org's
    (``state.roles``), which REQ-1297 ignores here."""
    from provisa.api.admin._platform_guard import platform_rights

    return can_act_cross_org(platform_rights(identity))


async def _require_org_admin(
    request: Request, org_id: str, *, allow_cross_org: bool = False
) -> "EnvRights | None":  # REQ-1266, REQ-1327, REQ-1503, REQ-1539
    """Raise 403 unless the caller is the org_admin of exactly ``org_id``: authority confined to
    the org the caller is currently acting in (active_org_id) and backed by an admin-plane
    membership row. Dev/no-auth (anonymous) is allowed, matching _require_platform_admin.

    REQ-1327: the platform admin keeps only an org's lifecycle (create, suspend, tier, delete) and
    the appointment of its org admins (the audited grant_org_admin and its revocation, and an
    invitation conferring user_management, which :func:`_require_inviter` decides); it never edits
    the org's other members, invitations, join settings or branding. So the cross_org bypass is
    withheld unless the route is one of those and passes ``allow_cross_org=True``. Reading who is in an org, its settings, its branding, or its
    config is that org's data at rest (REQ-1605) — platform_admin sees it only where it also holds
    an actual org_admin assignment (seeded, REQ-1599's sandbox, or a REQ-1303 grant taken for that
    org), the same gate any other caller passes below.

    REQ-1539: the subject is the organization, not the environment serving the request, so the
    rights read are prod's roles and assignments (:func:`env_rights.org_rights`), and a token
    issued for another environment is refused (REQ-1503). Returns those rights, for the checks
    that follow; None for the anonymous caller and for a platform administrator's pass.
    """
    from provisa.api.admin.capabilities import _resolved_capabilities
    from provisa.api.admin.env_rights import org_rights, refuse_token_for_another

    if is_anonymous(request):
        return None  # dev mode — no auth configured
    identity = request_identity(request)
    if allow_cross_org and _holds_cross_org(identity):
        refuse_token_for_another(request, org_id)  # REQ-1503, as org_rights below
        return None  # holds cross_org — acts in any org
    # REQ-1337: RIGHTS, not role names. Issuing an invitation is user management, and the right is
    # confined to the org being acted in because the caller does not hold cross_org. The org is
    # compared first: the org's own rights are read from the org the request is bound to, and a
    # request bound to another org (or, on the platform plane, to none) acts with none of them.
    active_org = getattr(request.state, "active_org_id", None)
    if active_org != org_id:
        raise _user_management_refusal(org_id)
    held = await org_rights(request, org_id)
    if Capability.USER_MANAGEMENT.value not in _resolved_capabilities(held.identity, held):
        raise _user_management_refusal(org_id)
    async with _pool(request).acquire() as conn:
        result = await conn.execute_core(
            select(user_org_memberships.c.org_id).where(
                user_org_memberships.c.user_id == identity.user_id,
                user_org_memberships.c.org_id == org_id,
            )
        )
        if result.fetchone() is None:
            raise ApiError(
                403, "invites.not_org_member", f"Not a member of {org_id}", org_id=org_id
            )
    return held


def _user_management_refusal(org_id: str) -> ApiError:
    return ApiError(
        403,
        "invites.user_management_in_org_required",
        f"user_management in {org_id} required",
        org_id=org_id,
    )


class CreateInviteBody(BaseModel):
    org_id: str
    role_id: str | None = None
    # REQ-1696: the org_admin sets how long the link stays redeemable, per invitation. A week is
    # only the value the form opens on; a century is the ceiling a public "try it" link asks for.
    expires_in_days: int = Field(default=7, ge=1, le=36500)
    # REQ-1287: address the invite to a person so GET /auth/my-invites can surface it to them on
    # first sign-in. Omit for a shareable link invite.
    email: str | None = None
    # REQ-1594: how many redemptions this link admits. 1 is the addressed invitation every caller
    # minted before open invites existed, so an omitted value changes nothing; None is unlimited,
    # which is the only answer a "Try it Out" link on a public page can give.
    max_uses: int | None = 1
    # REQ-1595: what the redeemer is given to work in — see provisa.core.org_invite.
    env_policy: str = ENV_POLICY_NONE
    env_ttl_seconds: int | None = None
    env_name: str | None = None


# REQ-1314: the role a link invitation confers when it names none. analyst is the least-privileged
# of the four default roles (REQ-1297); defaulting upward would hand a shareable link more authority
# than its creator chose to grant.
DEFAULT_INVITE_ROLE = "analyst"


def _check_env_policy(body: CreateInviteBody) -> None:
    """Refuse an env policy the schema would refuse, with an error the inviter can act on (REQ-1595).

    The same rule the CheckConstraints carry, applied here so the inviter gets a 400 naming the
    missing field instead of the 500 an integrity error becomes. Not a second authority: the
    constraint remains the one that decides, and this exists so nobody meets it.
    """
    if body.env_policy not in ENV_POLICIES:
        raise ApiError(
            400,
            "invites.invalid_env_policy",
            f"env_policy must be one of {', '.join(ENV_POLICIES)}",
        )
    if body.env_policy == ENV_POLICY_PER_VISITOR and body.env_ttl_seconds is None:
        raise ApiError(
            400,
            "invites.env_ttl_required",
            "A per_visitor invite needs env_ttl_seconds: without one, every redemption leaves an "
            "environment nothing will ever reap.",
        )
    if body.env_policy == ENV_POLICY_SHARED and not body.env_name:
        raise ApiError(
            400, "invites.env_name_required", "A shared invite must name the environment it seats"
        )
    # REQ-1595, REQ-2155: the sandbox role is designed for disposable demo environments, so it is
    # conferred only by a per-visitor invitation, whose redemption mints the environment it is used
    # in and which expires with it.
    if body.role_id == SANDBOX_ROLE and body.env_policy != ENV_POLICY_PER_VISITOR:
        raise ApiError(
            400,
            "invites.sandbox_role_needs_per_visitor",
            f"The '{SANDBOX_ROLE}' role is only conferrable by a {ENV_POLICY_PER_VISITOR} "
            "invitation: it is meant for the disposable environment that redemption mints.",
        )
    if body.max_uses is not None and body.max_uses < 1:
        raise ApiError(400, "invites.invalid_max_uses", "max_uses must be at least 1, or null")


async def _require_org_admin_rights(
    request: Request, org_id: str
) -> "EnvRights | None":  # REQ-1327, REQ-1539
    """Raise 403 unless the caller is an org_admin of ``org_id``: :func:`_require_org_admin`, then
    every right the org_admin role carries there (REQ-1337: rights, not the role's name), both as
    prod defines and assigns them (REQ-1539). Returns those rights, as :func:`_require_org_admin`.

    REQ-1327 (amended 2026-11-16): deleting an organization and granting org_admin are an
    org_admin's acts; user_management alone allows neither. The platform administrator
    (``cross_org``) keeps both: an org's lifecycle and the appointment of its admins.
    """
    from provisa.api.admin._platform_guard import org_admin_refusal
    from provisa.api.admin.capabilities import _resolved_capabilities
    from provisa.security.rights import ORG_ADMIN_ROLE, org_admin_rights_missing

    held = await _require_org_admin(request, org_id, allow_cross_org=True)
    if held is None:
        # dev mode (no auth configured), or the platform administrator: an org's lifecycle and
        # the appointment of its admins
        return None
    caps = _resolved_capabilities(held.identity, held)
    # org_admin is a standard role, seeded in every environment of every org.
    missing = org_admin_rights_missing(held.roles[ORG_ADMIN_ROLE]["capabilities"], caps)
    if missing:
        raise org_admin_refusal(missing)
    return held


async def _org_role_rows(org_id: str) -> list[dict]:
    """The roles defined in ``org_id``'s model: ``id``, ``capabilities``, ``parents``."""
    from provisa.api.app import ensure_org_runtime
    from provisa.core.schema_org import roles as org_roles

    rt = await ensure_org_runtime(org_id)
    assert rt.model_db is not None
    async with rt.model_db.acquire() as conn:
        result = await conn.execute_core(
            select(org_roles.c.id, org_roles.c.capabilities, org_roles.c.parents)
        )
        return [dict(r._mapping) for r in result.fetchall()]


async def _invited_role_capabilities(
    request: Request, org_id: str, role_id: str | None
) -> frozenset[str]:  # REQ-1327
    """What the role an invitation into ``org_id`` names holds in that org (its parent chain folded
    in): empty for a role the org does not define. 404 for an org that does not exist."""
    from provisa.security.inheritance import effective_capabilities

    async with _pool(request).acquire() as conn:
        result = await conn.execute_core(select(orgs.c.id).where(orgs.c.id == org_id))
        if result.fetchone() is None:
            raise ApiError(404, "invites.org_not_found", "Org not found")
    resolved = role_id if role_id is not None else DEFAULT_INVITE_ROLE
    role_rows = await _org_role_rows(org_id)
    if resolved not in {r["id"] for r in role_rows}:
        return frozenset()
    return frozenset(effective_capabilities(resolved, role_rows))


async def _require_inviter(
    request: Request, org_id: str, role_id: str | None
) -> "EnvRights | None":  # REQ-1327
    """Raise 403 unless the caller may issue this invitation into ``org_id``. Returns the org's
    administrator's rights in it (:func:`_require_org_admin`), None for the platform's pass.

    The org's own administrator (:func:`_require_org_admin`) issues any invitation into its org.
    The platform appoints an org's admins (REQ-1327), so a platform administrator — the deployment
    check — may issue an invitation into an org only when the invited role carries
    ``user_management`` there: read off the role's rights in that org, never its name (REQ-1337),
    so an org that groups its admin rights under another role is appointed the same way. Any other
    invitation from the platform is refused by name.
    """
    from provisa.api.admin._platform_guard import has_deployment_settings
    from provisa.api.admin.env_rights import refuse_token_for_another

    # REQ-1503: before either pass, so the platform's never stands in for a refused token.
    refuse_token_for_another(request, org_id)
    try:
        return await _require_org_admin(request, org_id)
    except ApiError:
        if not has_deployment_settings(request):
            raise
    held = await _invited_role_capabilities(request, org_id, role_id)
    if Capability.USER_MANAGEMENT.value not in held:
        raise ApiError(
            403,
            "invites.platform_invites_org_admins_only",
            f"the platform invites only an administrator into {org_id}: the invited role must "
            "carry user_management there; every other invitation is the org administrator's",
            org_id=org_id,
        )
    return None


async def resolve_invite_role(
    org_id: str, role_id: str | None, *, granter_capabilities: Iterable[str]
) -> str:
    """The role an invitation into ``org_id`` confers, validated against that org's roles table.

    REQ-1313: ``org_invites.role_id`` is a plain Text column with no foreign key (it references the
    per-org ``roles`` table, which lives in another model), and redemption feeds it straight into
    ``grant_org_role``. Without this check an org_admin can name any string at all — including
    ``platform_admin``, whose capabilities resolve deployment-wide regardless of which org schema
    the assignment sits in. Raises 403/422 rather than returning a substitute: silently downgrading
    an unconferrable role would grant access the inviter did not intend to describe.

    REQ-1337: two rules about a role carrying a PLATFORM right, both read off the rights the role
    holds in that org's schema (its parent chain folded in), never off its name. It is conferred
    into the root org only — REQ-1298 makes an invitation into root the sole path to a backup
    platform administrator — and only by an inviter who holds those rights
    (``rights.check_role_grant``). ``granter_capabilities`` is the inviter's at issue; a redemption
    passes ``DEPLOYMENT_GRANTER``, the issue having been the inviter's act and already checked.
    """
    from provisa.api.app import state
    from provisa.security.inheritance import effective_capabilities
    from provisa.api.admin._platform_guard import org_admin_refusal
    from provisa.security.rights import (
        OrgAdminGrantError,
        PlatformRoleGrantError,
        check_role_grant,
        platform_rights_in,
    )

    resolved = role_id if role_id is not None else DEFAULT_INVITE_ROLE
    role_rows = await _org_role_rows(org_id)
    if resolved not in {r["id"] for r in role_rows}:
        raise ApiError(
            422,
            "invites.role_not_in_org",
            f"Role '{resolved}' does not exist in org '{org_id}'",
            role_id=resolved,
            org_id=org_id,
        )
    capabilities = effective_capabilities(resolved, role_rows)
    if platform_rights_in(capabilities) and org_id != state.org_id:
        raise ApiError(
            403,
            "invites.platform_admin_root_only",
            f"role {resolved!r} carries platform rights and may only be conferred by an "
            "invitation into the root org",
            role_id=resolved,
        )
    try:
        check_role_grant(resolved, capabilities, granter_capabilities)
    except PlatformRoleGrantError as exc:
        raise ApiError(
            403,
            "users.platform_role_requires_platform_admin",
            f"role {resolved!r} carries platform rights; only a holder of them may confer it",
            role=resolved,
            rights=exc.missing,
        ) from exc
    except OrgAdminGrantError as exc:
        raise org_admin_refusal(exc.missing) from exc
    return resolved


@router.post("/")
async def create_invite(body: CreateInviteBody, request: Request):  # REQ-125
    import datetime
    import uuid
    from datetime import timezone

    pool = _pool(request)
    identity = getattr(request.state, "identity", None)
    # Audit attribution must be a real user — never fall back to "system".
    if identity is None:
        raise ApiError(401, "auth.authentication_required", "Authentication required")
    # REQ-1327: an invitation seats a member of the org, which that org's admin issues; the
    # platform issues only an invitation appointing an org admin (_require_inviter).
    held = await _require_inviter(request, body.org_id, body.role_id)
    _check_env_policy(body)
    created_by = identity.user_id
    # token and expiry are computed app-side (portable) rather than via
    # PG-specific server-side UUID/interval defaults — the platform control
    # plane may be any SQLAlchemy backend.
    token = str(uuid.uuid4())
    expires_at = datetime.datetime.now(tz=timezone.utc) + datetime.timedelta(
        days=body.expires_in_days
    )
    env_policy = body.env_policy
    env_ttl_seconds = body.env_ttl_seconds
    env_name = body.env_name
    # REQ-1602: a per_visitor invite is addressed to whatever the inviter was looking at, not to
    # whatever string a client happens to pass — active_env() is the request's own resolved
    # environment (REQ-1487), so this is the same answer the inviter's own screen was showing.
    if env_policy == ENV_POLICY_PER_VISITOR:
        from provisa.core.request_context import active_env

        env_name = active_env()
    # REQ-1602: sandbox org invites use 1-day idle TTL if not specified (redeem_env forces PER_VISITOR policy)
    if body.org_id == "sandbox" and env_ttl_seconds is None:
        env_ttl_seconds = 86400  # 1 day of inactivity before deletion
    async with pool.acquire() as conn:
        result = await conn.execute_core(
            select(orgs.c.id, orgs.c.name).where(orgs.c.id == body.org_id)
        )
        org_row = result.fetchone()
        if org_row is None:
            raise ApiError(404, "invites.org_not_found", "Org not found")
        org_name = org_row._mapping["name"]
    # REQ-1313/REQ-1314: resolve the default and validate against the target org's roles BEFORE the
    # insert, so a refused role leaves no invitation row behind and the inviter sees the refusal
    # rather than the invitee hitting it at redemption.
    from provisa.api.admin._platform_guard import granter_capabilities, granter_capabilities_in

    # REQ-1539: the org's administrator grants with what prod gives them; the platform's pass
    # (and dev mode) grants as granter_capabilities always has.
    role_id = await resolve_invite_role(
        body.org_id,
        body.role_id,
        granter_capabilities=(
            granter_capabilities(request)
            if held is None
            else granter_capabilities_in(request, held)
        ),
    )
    async with pool.acquire() as conn:
        result = await conn.execute_core(
            org_invites.insert()
            .values(
                token=token,
                org_id=body.org_id,
                role_id=role_id,
                email=body.email.strip().lower() if body.email else None,
                created_by=created_by,
                expires_at=expires_at,
                max_uses=body.max_uses,
                env_policy=env_policy,
                env_ttl_seconds=env_ttl_seconds,
                env_name=env_name,
            )
            .returning(
                org_invites.c.token,
                org_invites.c.org_id,
                org_invites.c.role_id,
                org_invites.c.email,
                org_invites.c.created_by,
                org_invites.c.expires_at,
                org_invites.c.uses,
                org_invites.c.max_uses,
                org_invites.c.env_policy,
                org_invites.c.env_ttl_seconds,
                org_invites.c.env_name,
            )
        )
        row = result.fetchone()
    invite = dict(row._mapping)
    # REQ-1310: an addressed invitation is delivered. A link invitation (no email) is distributed by
    # the org_admin, so there is nothing to send.
    invite["delivery"] = await _deliver_invite(
        email=invite["email"],
        org_id=body.org_id,
        org_name=org_name,
        inviter=created_by,
        inviter_email=identity.email,  # REQ-1577
        role_id=role_id,
        expires_at=expires_at,
        token=token,
    )
    return invite


async def _org_branding(org_id: str) -> dict[str, str]:  # REQ-1486
    """The org's branding document, for the invitation. Empty when the org set none."""
    from provisa.api.app import state
    from provisa.core.org_branding import parse_branding
    from provisa.core.schema_admin import orgs

    assert state.admin_db is not None
    async with state.admin_db.acquire() as conn:
        result = await conn.execute_core(select(orgs.c.branding).where(orgs.c.id == org_id))
        row = result.fetchone()
    if row is None:
        raise ApiError(404, "invites.org_not_found", f"Org {org_id} not found", org_id=org_id)
    return parse_branding(row._mapping["branding"])


async def _deliver_invite(  # REQ-1310
    *,
    email: str | None,
    org_id: str,
    org_name: str,
    inviter: str,
    inviter_email: str | None,
    role_id: str,
    expires_at,
    token: str,
) -> str:
    """Send the invitation and report what happened, as a value in the creation response.

    Returns "not_addressed" for a link invitation, "saas_only" when this deployment does not send
    email (REQ-1330: sending exists only under multitenancy — a self-hosted org_admin distributes
    the link themselves), "sent", or "failed: <reason>". A send failure is reported rather than
    raised: the invitation row is valid and its link still works, so refusing the whole request
    would destroy a usable invitation over a mail-server problem. Reporting it inline is what
    tells the org_admin to distribute the link themselves.
    """
    if not email:
        return "not_addressed"
    from provisa.api.app import state as _app_state
    from provisa.core.mail import compose_invite_message, email_sender

    cfg = getattr(_app_state, "config", None)
    if cfg is None:
        raise ApiError(503, "invites.config_not_loaded", "Server configuration is not loaded")
    if not getattr(cfg, "multitenancy", False):  # REQ-1330
        return "saas_only"
    branding = await _org_branding(org_id)  # REQ-1486
    from provisa.core.mail_stats import MailAttempt, record  # REQ-1576

    # Composition sits inside the reporting boundary with the send. Building the message can fail
    # on configuration too -- an empty mail.base_url has no link to put in it -- and that failure
    # belongs in the response and the delivery record like any other, not as a 500 that destroys a
    # valid invitation row.
    try:
        message = compose_invite_message(
            branding=branding,
            to=email,
            org_name=org_name,
            org_id=org_id,
            # The user id, not a display name: display_name is optional on an identity and this
            # line must name someone in every message.
            inviter=inviter,
            # REQ-1577: where a reply lands. None when the identity carries no email address,
            # which leaves the message without a Reply-To rather than pointing it at an unread
            # mailbox.
            inviter_email=inviter_email,
            role_id=role_id,
            expires_at=expires_at,
            base_url=cfg.mail.base_url,
            token=token,
        )
        sender = email_sender(cfg.mail)  # REQ-1330: the port; the provider is config, not code
        sender.send(message)  # blocks this request's own thread (REQ-1882)
    except Exception as exc:  # reported to the caller, never swallowed
        log.error("invitation to %s for org %s could not be delivered: %s", email, org_id, exc)
        # REQ-1576: recorded BEFORE returning, and failures especially — an invitation nobody
        # receives is indistinguishable from one nobody sent unless the attempt is on file.
        await record(
            _pool_for_stats(),
            MailAttempt(
                provider=cfg.mail.provider,
                kind="invite",
                recipient=email,
                succeeded=False,
                org_id=org_id,
                error=str(exc),
                requested_by=inviter,
            ),
        )
        return f"failed: {exc}"
    await record(
        _pool_for_stats(),
        MailAttempt(
            provider=cfg.mail.provider,
            kind="invite",
            recipient=email,
            succeeded=True,
            org_id=org_id,
            requested_by=inviter,
        ),
    )
    return "sent"


def _pool_for_stats() -> Database:
    """The control plane, where the mail record lives (REQ-1576)."""
    from provisa.api.app import state

    assert state.admin_db is not None
    return state.admin_db


async def _administered_org_scope(request: Request) -> str | None:  # REQ-1266
    """Return the org_id whose invites this request may see, or None for no scope at all.

    REQ-1604: the scope is the ACTIVE org, whoever is asking. cross_org is the right to act in any
    org (REQ-1318), one at a time — the org named by the Host or the header — not the right to see
    every org's invitations at once. Listing them all put another org's live invite tokens on the
    page of the org the operator had selected, and no invite listing is a cross-org report.

    None means the request bound no org at all: the dev/no-auth path, and the cross_org caller on
    the platform plane before an org is selected. An org_admin without an active org is a 403 --
    their right is over their own org, so an unbound request has nothing for them to administer."""
    from provisa.api.app import state as _app_state
    from provisa.api.admin.capabilities import _resolved_capabilities
    from provisa.api.admin.env_rights import org_rights, refuse_token_for_another

    if is_anonymous(request):
        return None  # dev mode
    identity = request_identity(request)
    caps = _resolved_capabilities(identity, _app_state)
    active_org = getattr(request.state, "active_org_id", None)
    refuse_token_for_another(request, active_org)  # REQ-1503, as org_rights refuses it below
    if can_act_cross_org(caps):
        return active_org
    if active_org is None:
        raise ApiError(403, "invites.user_management_required", "user_management required")
    # REQ-1539: an org's invitations are the organization's, so prod's roles and assignments say
    # whether the caller manages its people, whichever environment serves the request.
    held = await org_rights(request, active_org)
    if Capability.USER_MANAGEMENT.value not in _resolved_capabilities(held.identity, held):
        raise ApiError(403, "invites.user_management_required", "user_management required")
    return active_org


@router.get("/")
async def list_invites(request: Request):  # REQ-516
    scope_org = await _administered_org_scope(request)
    pool = _pool(request)
    stmt = (
        select(
            org_invites.c.token,
            org_invites.c.org_id,
            orgs.c.name.label("org_name"),
            org_invites.c.role_id,
            org_invites.c.email,
            org_invites.c.created_by,
            org_invites.c.expires_at,
            org_invites.c.used_at,
            org_invites.c.used_by,
            # REQ-1594/REQ-1595: an open invite's row says nothing without these — "used_at is set"
            # no longer means spent, and the org_admin listing their links needs to see how many
            # redemptions are left and what each one hands out.
            org_invites.c.uses,
            org_invites.c.max_uses,
            org_invites.c.env_policy,
            org_invites.c.env_ttl_seconds,
            org_invites.c.env_name,
        )
        .select_from(org_invites.join(orgs, orgs.c.id == org_invites.c.org_id))
        .order_by(org_invites.c.expires_at.desc())
    )
    if scope_org is not None:
        stmt = stmt.where(org_invites.c.org_id == scope_org)
    async with pool.acquire() as conn:
        result = await conn.execute_core(stmt)
        rows = result.fetchall()
    return [dict(r._mapping) for r in rows]


@router.delete("/{token}")
async def revoke_invite(token: str, request: Request):  # REQ-516
    scope_org = await _administered_org_scope(request)
    pool = _pool(request)
    # REQ-1594: revocable while it still has a redemption left in it. An open link is used and
    # still open, so gating on used_at would make the first redemption un-revoke it.
    stmt = _delete(org_invites).where(org_invites.c.token == token, unspent())
    if scope_org is not None:
        stmt = stmt.where(org_invites.c.org_id == scope_org)
    async with pool.acquire() as conn:
        result = await conn.execute_core(stmt.returning(org_invites.c.token))
        row = result.fetchone()
    if row is None:
        raise ApiError(404, "invites.invite_not_found_or_used", "Invite not found or already used")
    return {"revoked": token}
