# Copyright (c) 2026 Kenneth Stott
# Canary: c7013bcd-1a8c-4116-8615-c74adff26143
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Auth introspection endpoint."""

# Requirements: REQ-120, REQ-121, REQ-122, REQ-123, REQ-124, REQ-125, REQ-1568

from __future__ import annotations

from typing import TYPE_CHECKING

from fastapi import APIRouter, Request
from pydantic import BaseModel
from sqlalchemy import delete, func, insert, select, update

from provisa.api.admin._platform_guard import (
    is_unsecured,
    is_unsecured_user,
    refuse_token_for_another_env,
)
from provisa.api.errors import ApiError
from provisa.auth.models import verified_email
from provisa.auth.scram_store import write_verifier
from provisa.core.schema_admin import (
    local_users,
    org_invites,
    orgs,
    superadmin_bootstrap,
    user_org_memberships,
    user_profiles,
)
from provisa.api.invite_env import redeem_env, release_env, seat_redeemed_roles
from provisa.core.org_invite import (
    INVITE_REDEMPTION_COLUMNS,
    is_spent,
    spend,
    unspent,
)
from provisa.core.org_membership import (
    JOINED_VIA_INVITE,
    clear_auto_join_suppression,
    membership_values,
)
from provisa.core.secrets import resolve_secrets
from provisa.core.schema_org import roles
from provisa.security.rights import PLATFORM_ADMIN_ROLE

if TYPE_CHECKING:
    pass

router = APIRouter(prefix="/auth", tags=["auth"])


@router.get("/me")  # REQ-120, REQ-125
async def me(request: Request):
    from provisa.api.app import state
    from provisa.auth.role_mapping import resolve_assignments
    from provisa.core import control_plane_id

    identity = getattr(request.state, "identity", None)

    # REQ-1266: an org-bound request reads its own org's roles. A request that acts in no org (a
    # signed-in user with no membership yet, REQ-1327) holds only platform assignments, so their
    # roles are read on the platform plane, named as such.
    if getattr(request.state, "active_org_id", None) is None:
        model_db = state.platform_model_db
    else:
        model_db = state.model_db
    assert model_db is not None
    async with model_db.acquire() as conn:
        result = await conn.execute_core(select(roles.c.id))
        role_rows = result.fetchall()
    all_role_ids = {r[0] for r in role_rows}

    # Dev/no-auth mode is keyed on "no auth provider configured" (auth_config is None) — NOT on the
    # username. Unsecured mode honors X-Provisa-Role, so the username IS the selected role (not
    # "anonymous"); every configured role is exposed with wildcard domain access so all are selectable.
    unsecured = getattr(state, "auth_config", None) is None
    # REQ-1469: whether /billing exists at all. The routes are mounted by the commercial plugin, so
    # a self-hosted deployment has no billing surface and the UI must not offer one.
    from provisa.core.commerce import enabled as billing_enabled

    billing = billing_enabled()
    if unsecured or identity is None:
        uid = identity.user_id if identity is not None else "anonymous"
        return {
            "user_id": uid,
            "email": None,
            "display_name": uid,
            # REQ-1795 (amended 2026-12-17): no sign-in provider, so no picture; the UI shows
            # initials. The payload has the same shape on every branch.
            "picture": None,
            "dev_mode": True,
            "billing": billing,
            "control_plane_id": control_plane_id.current(),  # REQ-2008
            # REQ-1286: the dev principal's org is the control plane's resolved org_id — the same
            # value that names the org_<id> tenant schema. A literal here names an org whose
            # schema was never created, and every runtime resolution for it fails.
            "active_org_id": state.org_id,
            "org_memberships": [
                # REQ-1478: the dev principal's membership is a property of the deployment, not
                # something that happened to a person, so there is nothing to announce.
                {
                    "org_id": state.org_id,
                    "org_name": "Enterprise",
                    "joined_via": None,
                    "acknowledged": True,
                }
            ],
            "assignments": [{"role_id": rid, "domain_id": "*"} for rid in sorted(all_role_ids)],
            # REQ-1528: the dev principal owns no environment; every role is already its own.
            "env_capabilities": [],
            # REQ-2057: no member, so no attributes and no derived role.
            "derived_roles": [],
        }

    # REQ-1297: platform_admin is seeded into every org schema, so it normally IS in all_role_ids —
    # but the bootstrap claimant's assignment is synthesized in the middleware and a process whose
    # state.roles predates the seed would drop it. Keep it alongside real tenant roles so the
    # platform administrator surfaces to the UI (otherwise /me returns []: the onboarding gate then
    # traps them, since they may hold 0 org memberships).
    _CONTROL_PLANE_ROLES = {PLATFORM_ADMIN_ROLE}
    raw = resolve_assignments(identity)
    assignments = [
        {"role_id": a.role_id, "domain_id": a.domain_id}
        for a in raw
        if a.role_id in all_role_ids or a.role_id in _CONTROL_PLANE_ROLES
    ]

    # user_org_memberships/orgs/user_profiles live in the platform control plane.
    admin_db = state.admin_db
    assert admin_db is not None
    async with admin_db.acquire() as conn:
        from provisa.core.org_membership import bindable_memberships

        result = await conn.execute_core(bindable_memberships(identity.user_id))
        org_rows = [dict(r._mapping) for r in result.fetchall()]
        # given_name/family_name are user-owned (PATCH /auth/profile), not carried by the IdP token.
        prof_result = await conn.execute_core(
            select(user_profiles.c.given_name, user_profiles.c.family_name).where(
                user_profiles.c.user_id == identity.user_id
            )
        )
        prof = prof_result.fetchone()

    # active_org_id is None only for a just-authenticated user with no org membership yet (mid-
    # onboarding, before redeem-invite). That is a legitimate state on this platform-plane endpoint —
    # /me reports null active org + empty memberships so the UI can route to invite redemption.
    active_org_id = getattr(request.state, "active_org_id", None)
    # REQ-1471: the IdP owns login, so this is the first authenticated call of a session and the
    # earliest point the platform knows which shard that session will query. Starting the shard's
    # cold start here — not blocking on it — spends the operator's read-and-compose time on the
    # ~2-4min node provision the first query would otherwise pay for inside the request.
    from provisa.federation.engine_wake import prewarm_engine

    if active_org_id is not None:  # a user with no org yet has no engine to warm
        prewarm_engine(state, active_org_id)
    return {
        "user_id": identity.user_id,
        "email": identity.email,
        "display_name": identity.display_name,
        # REQ-1795 (amended 2026-12-17, AVATARS AND EMOJI): the picture the sign-in provider gives
        # (the OIDC/Firebase ``picture`` claim) is the person's avatar in Polly's panel. The claim is
        # optional in OIDC; a provider that sends none has no picture and the UI shows initials.
        "picture": _picture_claim(identity.raw_claims),
        "dev_mode": False,
        "billing": billing,
        # REQ-2008: the UI scopes what it saves in the browser by control plane and org.
        "control_plane_id": control_plane_id.current(),
        "active_org_id": active_org_id,
        "given_name": prof.given_name if prof is not None else None,
        "family_name": prof.family_name if prof is not None else None,
        # REQ-1478: joined_via/acknowledged travel with each membership so the UI can tell a person
        # they were joined to an org by their email address, or by an invitation they accepted,
        # rather than leaving an unexplained org in their switcher.
        "org_memberships": [
            {
                "org_id": r["org_id"],
                "org_name": r["org_name"],
                "joined_via": r["joined_via"],
                "acknowledged": r["acknowledged_at"] is not None,
                "env_name": r["env_name"],
            }
            for r in org_rows
        ],
        "assignments": assignments,
        # REQ-1528: what OWNING the environment this request is bound to confers, whatever roles the
        # request acts as: the UI reads this once and adds it while every role held is acted as, by
        # the capability check's own rule (AuthIdentity.owner_rights).
        "env_capabilities": sorted(identity.env_capabilities),
        # REQ-2057: the derived roles the caller holds, which a request names like any role.
        "derived_roles": [
            {"id": rid, "parent": parent or None}
            for rid, parent in sorted(_bound_derived_roles(identity).items())
        ],
    }


def _picture_claim(raw_claims: dict) -> str | None:  # REQ-1795
    """The picture URL the sign-in provider vouches for, or None when it sent no picture claim."""
    picture = raw_claims.get("picture")
    return picture if isinstance(picture, str) and picture else None


def _bound_derived_roles(identity) -> dict[str, str]:
    """The derived roles the auth middleware bound for ``identity`` (REQ-2057)."""
    if identity.derived_roles is None:
        raise RuntimeError(
            f"identity {identity.user_id!r} has no derived roles bound: the auth middleware binds "
            "them with its attributes"
        )
    return identity.derived_roles


class AcknowledgeJoinRequest(BaseModel):
    org_id: str


@router.post("/acknowledge-join")  # REQ-1478
async def acknowledge_join(body: AcknowledgeJoinRequest, request: Request):
    """Record that the caller has seen how they came to belong to ``org_id``.

    Only the member can acknowledge their own membership, so the row is addressed by the
    authenticated user id — the org id in the body selects which of their memberships it is.
    """
    from provisa.api.app import state
    from provisa.core.org_membership import acknowledge_membership

    identity = getattr(request.state, "identity", None)
    if identity is None:
        raise ApiError(401, "auth.required", "Authentication required")
    refuse_token_for_another_env(request)
    assert state.admin_db is not None
    await acknowledge_membership(state.admin_db, identity.user_id, body.org_id)
    return {"org_id": body.org_id, "acknowledged": True}


class SuperuserLoginRequest(BaseModel):
    username: str
    password: str


@router.post("/superuser-login")  # REQ-125, REQ-1472
async def superuser_login(body: SuperuserLoginRequest):
    """Exchange the break-glass credentials for a browser session token.

    Mounted for every provider, unlike ``/auth/login`` (basic only): the operator account is
    the deployment's own credential, not an IdP account, so on a Firebase or OIDC deployment
    this is the only sign-in it has. The same throttle guards it as every other password check.
    """
    from provisa.api.app import state
    from provisa.auth.superuser import (
        BREAKGLASS_USERNAME,
        PASSWORD_CHANGE_REQUIRED,
        PasswordChangeRequired,
        breakglass_state,
        issue_breakglass_session,
        issue_superuser_session,
        resolve_superuser_config,
    )
    from provisa.auth.throttle import LockedOut, login_attempt

    auth_cfg = getattr(state, "auth_config", None)
    if not auth_cfg:
        raise ApiError(404, "auth.superuser_not_configured", "No superuser is configured")
    if body.username == BREAKGLASS_USERNAME:
        # REQ-1264: the seeded break-glass account, checked against the control plane's hash.
        breakglass = breakglass_state()
        if breakglass is None:
            raise ApiError(404, "auth.superuser_not_configured", "No superuser is configured")
        bg_raw_secret = auth_cfg.get("jwt_secret")
        bg_secret = resolve_secrets(bg_raw_secret, credential=True) if bg_raw_secret else None
        try:
            with login_attempt(body.username, body.password):
                token = issue_breakglass_session(
                    body.username, body.password, breakglass, bg_secret
                )
        except LockedOut as locked:
            raise ApiError(429, "auth.too_many_attempts", str(locked))
        except PasswordChangeRequired:
            raise ApiError(
                403,
                PASSWORD_CHANGE_REQUIRED,
                "The break-glass password must be changed before it signs in",
            )
        except ValueError as exc:
            raise ApiError(401, "auth.invalid_credentials", str(exc))
        return {"access_token": token, "token_type": "bearer"}
    su_config = resolve_superuser_config(auth_cfg.get("superuser"))
    if su_config is None:
        raise ApiError(404, "auth.superuser_not_configured", "No superuser is configured")
    raw_secret = auth_cfg.get("jwt_secret")
    secret = resolve_secrets(raw_secret, credential=True) if raw_secret else None
    try:
        with login_attempt(body.username, body.password):
            token = issue_superuser_session(body.username, body.password, su_config, secret)
    except LockedOut as locked:
        raise ApiError(429, "auth.too_many_attempts", str(locked))
    except ValueError as exc:
        raise ApiError(401, "auth.invalid_credentials", str(exc))
    return {"access_token": token, "token_type": "bearer"}


class SuperuserPasswordRequest(BaseModel):
    username: str
    current_password: str
    new_password: str


@router.post("/superuser-password")  # REQ-1264, REQ-2290
async def superuser_password(body: SuperuserPasswordRequest):
    """Change the break-glass password, and sign in with the new one.

    The first sign-in with the generated password is refused until this call replaces it. Guarded
    by the same throttle as every other password check; a wrong current password is the same 401.
    """
    from provisa.api.app import state
    from provisa.auth.superuser import (
        breakglass_state,
        change_breakglass_password,
        issue_breakglass_session,
    )
    from provisa.auth.throttle import LockedOut, login_attempt

    auth_cfg = getattr(state, "auth_config", None)
    breakglass = breakglass_state()
    if not auth_cfg or breakglass is None:
        raise ApiError(404, "auth.superuser_not_configured", "No superuser is configured")
    assert state.admin_db is not None  # the platform control plane holds the account
    raw_secret = auth_cfg.get("jwt_secret")
    secret = resolve_secrets(raw_secret, credential=True) if raw_secret else None
    try:
        with login_attempt(body.username, body.current_password):
            changed = change_breakglass_password(
                state.admin_db, body.username, body.current_password, body.new_password, breakglass
            )
    except LockedOut as locked:
        raise ApiError(429, "auth.too_many_attempts", str(locked))
    except ValueError as exc:
        raise ApiError(401, "auth.invalid_credentials", str(exc))
    if not secret:
        # Changed; a browser session needs a signing key, which this deployment does not have.
        return {"changed": True}
    token = issue_breakglass_session(body.username, body.new_password, changed, secret)
    return {"changed": True, "access_token": token, "token_type": "bearer"}


@router.get("/provider-type")  # REQ-120
async def provider_type():
    from provisa.api.app import state
    from provisa.auth.wiring import auth_setting, sign_in_now

    auth_cfg = sign_in_now(state)
    return {"provider": None if auth_cfg is None else auth_setting(auth_cfg, "provider")}


@router.get("/license-status")  # REQ-1137
async def license_status():
    """Whether this deployment is licensed, for the UI's persistent "Unregistered" indicator.

    Unauthenticated and cheap: it reads the already-evaluated in-process licensing state (REQ-1137)
    rather than re-checking the filesystem. ``licensed`` is shown regardless of trial status —
    unlike the post-trial nag, which only appears once the 30-day trial has elapsed."""
    from provisa.licensing import emit

    state = emit.current_state()
    if state is None:
        return {"licensed": False, "should_nag": False, "nag_text": None}
    return {
        "licensed": state.licensed,
        "should_nag": state.should_nag,
        "nag_text": state.nag_text if state.should_nag else None,
    }


@router.get("/bootstrap-status")
async def bootstrap_status():  # REQ-1288
    """Whether the sole platform-admin slot is still unclaimed.

    The bootstrap grant (REQ-1266) is silent: the first identity to authenticate becomes the
    platform admin as a side effect of signing in, with no warning and no way to see it coming.
    The login page reads this BEFORE any credential exists so it can say so up front. Public for
    the same reason /auth/provider-type is — it reveals only that a deployment is uninitialized.
    """
    from provisa.api.app import state

    # state.auth_config is the same dict the middleware resolves its own bootstrap flag from
    # (provisa/auth/wiring.py:156) — read it there, not off state.config, so this endpoint and the
    # grant it warns about can never disagree. None means no auth section at all: unsecured, so
    # nobody is promoted by signing in and there is nothing to warn about.
    auth_cfg = getattr(state, "auth_config", None)
    if auth_cfg is None:
        return {"unclaimed": False}
    if not auth_cfg.get("bootstrap_superadmin", False):
        return {"unclaimed": False}

    # Bootstrap mode needs the platform plane for its singleton lock — the middleware asserts the
    # same. A missing admin_db here is a wiring fault, not a state to paper over.
    admin_db = state.admin_db
    assert admin_db is not None
    async with admin_db.acquire() as conn:
        result = await conn.execute_core(select(superadmin_bootstrap.c.user_id).limit(1))
        claimed = result.fetchone() is not None
    return {"unclaimed": not claimed}


@router.post("/claim-bootstrap")
async def claim_bootstrap(request: Request):  # REQ-1290
    """Claim the sole platform-admin slot for the caller. Deliberate, never a side effect.

    The middleware used to claim this while validating any bearer token, so a browser that still
    held a valid credential took platform admin on a page refresh — the first-login disclosure
    (REQ-1288) never got a chance to render. Only the first-login page calls this, and only after
    the user picks a provider on the page that says what claiming means.

    First writer wins on the fixed id=1 row: concurrent callers race the INSERT, one lands, and
    everybody reads back whoever won.
    """
    from provisa.api.app import state

    auth_cfg = getattr(state, "auth_config", None)
    if auth_cfg is None or not auth_cfg.get("bootstrap_superadmin", False):
        raise ApiError(404, "auth.bootstrap_claiming_disabled", "Bootstrap claiming is not enabled")

    identity = getattr(request.state, "identity", None)
    if identity is None:
        raise ApiError(401, "auth.authentication_required", "Authentication required")
    refuse_token_for_another_env(request)

    # Bootstrap mode needs the platform plane for its singleton lock — the middleware asserts the
    # same. A missing admin_db here is a wiring fault, not a state to paper over.
    admin_db = state.admin_db
    assert admin_db is not None
    async with admin_db.acquire() as conn:
        claimed_user_id = await conn.upsert_returning(
            superadmin_bootstrap,
            {"id": 1, "user_id": identity.user_id},
            index_elements=["id"],
            update_columns=[],
            returning="user_id",
        )
    claimed = claimed_user_id == identity.user_id
    if claimed:
        await _seat_claimant_in_root(identity.user_id)
        if not state.multitenancy:
            # REQ-1105: a single-tenant claimant is the bootstrap admin, so on the desktop tier the
            # always-on local connector acts for them. A multi-tenant claimant is a platform admin,
            # which holds no data, so nobody is named there.
            from provisa.api.setup_router import _name_local_mcp_principal

            _name_local_mcp_principal(admin_db, identity.user_id)
    return {
        "claimed": claimed,
        "claimed_by": claimed_user_id,
        # REQ-1296: the org the claimant lands in. Naming it in the response is what lets the login
        # page send the next request into a populated org instead of nowhere.
        "org_id": state.org_id if claimed else None,
    }


async def _seat_claimant_in_root(user_id: str) -> None:  # REQ-1296
    """Seat the platform-admin claimant in the bootstrap org as a real member holding platform_admin.

    Claiming the slot used to leave the claimant holding an in-memory grant and nothing else: no
    membership row, no tenant-plane assignment, so the first screen after the welcome modal showed
    "No roles configured" and "You do not have permission to view this page". The claim now writes
    both planes, exactly as joining any other org does — the bootstrap org is an org, and its
    administrator is a member of it.

    The bootstrap org id is ``state.org_id``, the control plane's resolved value (REQ-1286), so the
    membership row and the ``org_<id>`` schema the assignment lands in can never name different orgs.
    """
    from provisa.api.app import state
    from provisa.core.org_membership import (
        JOINED_VIA_CREATED,
        grant_membership,
        grant_org_role,
    )
    from provisa.security.rights import ORG_ADMIN_ROLE, PLATFORM_ADMIN_ROLE

    assert state.admin_db is not None
    # Claiming the bootstrap slot is the claimant's own act, so the membership needs no explaining.
    await grant_membership(state.admin_db, user_id, state.org_id, joined_via=JOINED_VIA_CREATED)
    # The claim acts in no org (it is a platform-plane request, and the claimant belongs to none
    # yet), so the bootstrap org's model store is named explicitly — the same org the membership
    # names. Read through ``state.model_db``, which resolves the org the REQUEST is bound to, a
    # claim on a multi-tenant deployment failed with "No active org bound" and answered 500.
    model_db = state.platform_model_db
    assert model_db is not None, "the bootstrap org's tenant plane must be up before a claim"
    from provisa.security.rights import DEPLOYMENT_GRANTER

    # REQ-1337: the claim is the deployment seating its first administrator — there is no one else
    # yet to grant with.
    await grant_org_role(
        model_db, user_id, PLATFORM_ADMIN_ROLE, granter_capabilities=DEPLOYMENT_GRANTER
    )
    # REQ-1297: platform_admin carries only the two platform rights — no column grants name it and it
    # holds no data capabilities. The claimant is also the bootstrap org's data-plane administrator, so
    # seat them as its org_admin too. Without this the claim lands on "No roles configured" again: the
    # welcome modal would hand them a deployment whose own org they cannot query.
    await grant_org_role(model_db, user_id, ORG_ADMIN_ROLE, granter_capabilities=DEPLOYMENT_GRANTER)
    from provisa.api.effective_rows import record_people

    await record_people(state.org_id, [user_id])
    # REQ-1599: and in the sandbox org, which is a tenant org their platform_admin reaches no
    # further into than any other. A no-op while it is still building — that build seats them.
    from provisa.api.sandbox_org import seat_platform_admins

    await seat_platform_admins(state.admin_db)


@router.get("/my-invites")
async def my_invites(request: Request):  # REQ-1287
    """Pending invitations addressed to the caller's email.

    Onboarding asks three separate questions — do you have an account, do you have an invitation,
    do you have a membership — and before this endpoint the middle one was unanswerable: an invited
    user who arrived without their token looked identical to a stranger, so the UI could only offer
    "create an org". Returns [] for a link-only invite (email is null) or a dev principal with no
    email; the caller then falls through to org creation or pasting a token.

    REQ-1261: the address is matched only when the caller's provider verified it. An answer here
    carries the invitation's token, so an address the caller typed for themselves (a
    basic-provider account) or one their IdP has not verified is shown nothing: that person
    redeems with the link they were sent, where the token is the proof.
    """
    import datetime
    from datetime import timezone

    from provisa.api.app import state

    email = verified_email(getattr(request.state, "identity", None))
    if not email:
        return {"invites": []}

    admin_db = state.admin_db
    assert admin_db is not None
    now = datetime.datetime.now(tz=timezone.utc)
    async with admin_db.acquire() as conn:
        result = await conn.execute_core(
            select(
                org_invites.c.token,
                org_invites.c.org_id,
                orgs.c.name.label("org_name"),
                org_invites.c.role_id,
                org_invites.c.expires_at,
            )
            .select_from(org_invites.join(orgs, orgs.c.id == org_invites.c.org_id))
            .where(
                func.lower(org_invites.c.email) == email.strip().lower(),
                unspent(),  # REQ-1594
                org_invites.c.expires_at > now,
            )
            .order_by(org_invites.c.expires_at)
        )
        rows = [dict(r._mapping) for r in result.fetchall()]
    return {
        "invites": [
            {
                "token": r["token"],
                "org_id": r["org_id"],
                "org_name": r["org_name"],
                "role_id": r["role_id"],
                "expires_at": r["expires_at"].isoformat(),
            }
            for r in rows
        ]
    }


async def _auto_join_offers(request: Request) -> list[dict]:
    """The auto-join orgs claiming the caller's address that they are not already a member of.

    REQ-1568. On a multitenant deployment a single claim never reaches here — the sign-in path
    joined it, so the membership filter below removes it. What is left is the set nobody could
    choose between on the caller's behalf.

    Auto-join is a multitenant act: the middleware joins only inside its multitenant branch, so a
    single-tenant deployment offers nothing either. Offering there would put to the person a choice
    sign-in never makes, for an org the single-tenant path never joins.

    REQ-1261: as at sign-in, only an address the caller's provider verified is matched.
    """
    from provisa.api.app import state
    from provisa.core.org_membership import resolve_auto_join_orgs

    if not state.multitenancy:
        return []
    identity = getattr(request.state, "identity", None)
    if identity is None or is_unsecured(identity):
        return []
    email = verified_email(identity)
    if not email:
        return []

    admin_db = state.admin_db
    assert admin_db is not None
    matches = await resolve_auto_join_orgs(admin_db, email, identity.user_id)
    if not matches:
        return []
    roles_by_org = dict(matches)
    async with admin_db.acquire() as conn:
        result = await conn.execute_core(
            select(orgs.c.id, orgs.c.name).where(orgs.c.id.in_(list(roles_by_org)))
        )
        names = {r[0]: r[1] for r in result.fetchall()}
        member_result = await conn.execute_core(
            select(user_org_memberships.c.org_id).where(
                user_org_memberships.c.user_id == identity.user_id
            )
        )
        already = {r[0] for r in member_result.fetchall()}
    return [
        {"org_id": org_id, "org_name": names[org_id], "role_id": role_id}
        for org_id, role_id in matches
        if org_id not in already
    ]


@router.get("/auto-join-offers")
async def auto_join_offers(request: Request):  # REQ-1568
    """The orgs the caller may join on the strength of their email address alone.

    Non-empty only on a multitenant deployment and only when more than one org claimed the
    address, because a lone claim is joined at sign-in. The page shows the list and the person
    picks; nothing is joined by reading this.
    """
    return {"offers": await _auto_join_offers(request)}


class AcceptAutoJoinBody(BaseModel):
    org_id: str


@router.post("/auto-join")
async def accept_auto_join(request: Request, body: AcceptAutoJoinBody):  # REQ-1568
    """Join the one org the caller picked out of the offers, and decline the rest.

    The offer list is recomputed here rather than trusted from the client: the org id arriving in
    the body is only a choice among what the rules currently admit, never a claim of eligibility.
    Every other claimant records the REQ-1306 opt-out — the person has said which org they belong
    to, so the others must not ask again at the next sign-in.
    """
    from provisa.api.app import state
    from provisa.api.auto_join import join_org_automatically
    from provisa.core.org_membership import suppress_auto_join

    refuse_token_for_another_env(request)
    offers = await _auto_join_offers(request)
    chosen = next((o for o in offers if o["org_id"] == body.org_id), None)
    if chosen is None:
        raise ApiError(404, "auth.auto_join_not_offered", "That org is not offering to admit you.")

    identity = request.state.identity
    admin_db = state.admin_db
    assert admin_db is not None
    # An offer exists only for a verified address (_auto_join_offers).
    await join_org_automatically(
        admin_db, identity.user_id, verified_email(identity), chosen["org_id"], chosen["role_id"]
    )
    for other in offers:
        if other["org_id"] != chosen["org_id"]:
            await suppress_auto_join(admin_db, identity.user_id, other["org_id"])
    return {"org_id": chosen["org_id"], "role_id": chosen["role_id"]}


@router.post("/auto-join/decline")
async def decline_auto_join(request: Request):  # REQ-1568
    """Turn down every org claiming the caller's address, so they can go on and create their own.

    Recorded as the REQ-1306 opt-out per org, which is what stops the same question being put at
    every sign-in.
    """
    from provisa.api.app import state
    from provisa.core.org_membership import suppress_auto_join

    refuse_token_for_another_env(request)
    offers = await _auto_join_offers(request)
    identity = request.state.identity
    admin_db = state.admin_db
    assert admin_db is not None
    for offer in offers:
        await suppress_auto_join(admin_db, identity.user_id, offer["org_id"])
    return {"declined": [o["org_id"] for o in offers]}


class RegisterRequest(BaseModel):
    username: str
    password: str
    email: str | None = None
    display_name: str | None = None
    invite_token: str | None = None


@router.post("/register")  # REQ-124
async def register(body: RegisterRequest, request: Request):
    from provisa.api.app import state
    from provisa.auth.wiring import auth_setting

    # The auth in force, as the middleware that let this request through reads it: another worker's
    # setup may have turned sign-in on since this one loaded its config (REQ-120).
    auth_cfg = state.auth_config
    if auth_cfg is None or auth_setting(auth_cfg, "provider") != "basic":
        raise ApiError(
            400,
            "auth.registration_basic_only",
            "Registration only available with basic auth provider",
        )
    # REQ-1265: a deployment whose only sign-in is the break-glass account (the chart's
    # auth.provider: local) creates no other accounts.
    if not auth_setting(auth_cfg, "allow_registration"):
        raise ApiError(403, "auth.registration_disabled", "Account registration is turned off")

    import bcrypt
    import uuid

    # REQ-124: a request that carries no validated credential reaches this handler only through the
    # middleware's credential-less /auth/register relaxation (AuthMiddleware._process). Such a
    # caller — a redeemer following an invite link, not signed in — may create an account ONLY by
    # presenting a valid, unspent, unexpired invite, and that is checked BEFORE any row is written
    # so a bad token writes nothing.
    # A signed-in caller is creating an account for someone else, which is managing the
    # deployment's users: it needs user_management, as creating one at /admin/users does. Being
    # signed in alone creates nothing.
    identity = getattr(request.state, "identity", None)
    authenticated = identity is not None and not is_unsecured(identity)
    if authenticated:
        from provisa.api.admin.capabilities import require_capability_request
        from provisa.core.request_context import current_org
        from provisa.security.rights import Capability

        refuse_token_for_another_env(request)  # as creating one at /admin/users does
        right = Capability.USER_MANAGEMENT.value
        # A right is held in an org. On a deployment of many, a request that names none acts in
        # none (/auth/ is served without one), so its caller holds user_management nowhere.
        if state.multitenancy and current_org.get() is None:
            raise ApiError(403, "auth.missing_capability", f"Missing capability: {right!r}")
        require_capability_request(request, right)

    import datetime
    from datetime import timezone

    # local_users/org_invites/user_org_memberships live in the platform control plane.
    admin_db = state.admin_db
    assert admin_db is not None

    if not authenticated and not body.invite_token:
        raise ApiError(401, "auth.invite_required", "An invite is required to register")
    if body.invite_token:
        now = datetime.datetime.now(tz=timezone.utc)
        async with admin_db.acquire() as conn:
            result = await conn.execute_core(
                select(*INVITE_REDEMPTION_COLUMNS).where(org_invites.c.token == body.invite_token)
            )
            fetched = result.fetchone()
        precheck = dict(fetched._mapping) if fetched is not None else None
        if precheck is None or is_spent(precheck) or precheck["expires_at"] < now:
            raise ApiError(400, "auth.invalid_invite_token", "Invalid or expired invite token")

    password_hash = bcrypt.hashpw(body.password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")
    user_id = str(uuid.uuid4())

    async with admin_db.acquire() as conn:
        result = await conn.execute_core(
            select(local_users.c.id).where(local_users.c.username == body.username)
        )
        existing = result.fetchone()
        if existing:
            raise ApiError(409, "auth.username_exists", "Username already exists")
        await conn.execute_core(
            insert(local_users).values(
                id=user_id,
                username=body.username,
                password_hash=password_hash,
                email=body.email,
                display_name=body.display_name,
                is_active=True,
            )
        )

        invite = None
        if body.invite_token:
            import datetime
            from datetime import timezone

            now = datetime.datetime.now(tz=timezone.utc)
            result = await conn.execute_core(
                select(*INVITE_REDEMPTION_COLUMNS).where(org_invites.c.token == body.invite_token)
            )
            fetched = result.fetchone()
            invite = dict(fetched._mapping) if fetched is not None else None
            if invite is None or is_spent(invite) or invite["expires_at"] < now:
                raise ApiError(400, "auth.invalid_invite_token", "Invalid or expired invite token")
            # Just mark the membership with a placeholder; we'll add the real env after the transaction.
            # REQ-1595: the environment is minted BEFORE the membership names it.
            await conn.upsert(
                user_org_memberships,
                membership_values(user_id, invite["org_id"], JOINED_VIA_INVITE, env_name=None),
                index_elements=["user_id", "org_id"],
                update_columns=[],
            )
            claimed = (await conn.execute_core(spend(body.invite_token, user_id))).fetchone()
            if claimed is None:
                # REQ-1594: someone else took the last redemption between the read above and here.
                raise ApiError(400, "auth.invalid_invite_token", "Invalid or expired invite token")
    if invite is not None:
        # Bind tenant_db to the invited org so we can redeem the environment
        from provisa.api.app import ensure_org_runtime, set_current_org, reset_current_org
        from provisa.api.admin.invites_router import resolve_invite_role

        rt = await ensure_org_runtime(invite["org_id"])
        assert rt.tenant_db is not None
        # REQ-1313: the same validation /redeem-invite performs. Reading `role_id` straight off the
        # invite here was the two paths disagreeing about what an invitation may confer -- a column
        # with no foreign key, fed to a grant, is exactly the string an inviter chose to write.
        from provisa.security.rights import DEPLOYMENT_GRANTER

        role_id = await resolve_invite_role(
            invite["org_id"], invite["role_id"], granter_capabilities=DEPLOYMENT_GRANTER
        )
        # Mint the environment (REQ-1595) - must bind current_org so state.tenant_db resolves correctly
        token = set_current_org(invite["org_id"])
        try:
            pinned_env = (await redeem_env(invite, user_id)).name
        finally:
            reset_current_org(token)
        # Update the membership with the environment name
        async with admin_db.acquire() as conn:
            await conn.execute_core(
                update(user_org_memberships)
                .where(
                    (user_org_memberships.c.user_id == user_id)
                    & (user_org_memberships.c.org_id == invite["org_id"])
                )
                .values(env_name=pinned_env)
            )
        # Grant the role from the invite. An env-bearing invite (REQ-1595) pins the redeemer to a
        # specific environment, not prod -- rt.tenant_db is prod-scoped (env=None), so the
        # assignment must be written through a runtime scoped to pinned_env instead, or it lands in
        # the wrong schema and the pinned environment never resolves the redeemer's role.
        role_rt = (
            rt if pinned_env is None else await ensure_org_runtime(invite["org_id"], pinned_env)
        )
        assert role_rt.model_db is not None
        await seat_redeemed_roles(role_rt.model_db, user_id, role_id)
        await _record_redeemed(invite["org_id"], pinned_env, user_id)
        # REQ-1599: if platform_admin, seat in sandbox org
        from provisa.api.sandbox_org import reseat_after_conferral

        await reseat_after_conferral(admin_db)
        # REQ-1474: charge the org trial
        from provisa.core.commerce import bind_member_to_org_trial

        await bind_member_to_org_trial(admin_db, invite["org_id"], body.email)
    # REQ-1394: registration is the third moment a plaintext password exists, so the account can
    # negotiate SCRAM over pgwire from the start rather than after a password change.
    await write_verifier(admin_db, user_id, body.username, body.password)
    return {"user_id": user_id, "username": body.username}


class RedeemInviteRequest(BaseModel):
    token: str


@router.post("/redeem-invite")  # REQ-516
async def redeem_invite(body: RedeemInviteRequest, request: Request):
    """Redeem an org invite for an ALREADY-authenticated bearer user (Firebase/OIDC).

    /register consumes invites for the basic provider (username+password created in the same call).
    A bearer identity has no /register step — it arrives with a valid token from the IdP and a
    ?invite= link — so this is the redemption path for it: add org membership (platform plane) and
    the invite's role assignment (tenant plane), then burn the invite. Idempotent per (user, org).
    """
    from provisa.api.app import state

    identity = getattr(request.state, "identity", None)
    if identity is None or is_unsecured(identity):
        raise ApiError(
            401, "auth.redeem_auth_required", "Authentication required to redeem an invite"
        )
    refuse_token_for_another_env(request)
    user_id = identity.user_id

    import datetime
    from datetime import timezone

    now = datetime.datetime.now(tz=timezone.utc)

    admin_db = state.admin_db
    assert admin_db is not None

    # Read invite to get org_id so we can bind tenant_db BEFORE redeem_env
    async with admin_db.acquire() as temp_conn:
        result = await temp_conn.execute_core(
            select(*INVITE_REDEMPTION_COLUMNS).where(org_invites.c.token == body.token)
        )
        fetched = result.fetchone()
        invite = dict(fetched._mapping) if fetched is not None else None

    if invite is None or is_spent(invite) or invite["expires_at"] < now:
        raise ApiError(400, "auth.invalid_invite_token", "Invalid or expired invite token")

    # REQ-1308: a user may not gain a role from an invitation they issued themselves, the same rule
    # /admin/users applies to an administrator's own assignment (_reject_self_role_change). The role
    # an invitation confers is a grant to someone else. created_by is NOT NULL on org_invites and
    # create_invite refuses issuance without a real identity, so it is always a real issuer.
    if invite["created_by"] == user_id:
        raise ApiError(
            403,
            "auth.self_invite_redemption",
            "You cannot redeem an invitation you issued yourself",
        )

    # Bind the invited org's tenant_db so redeem_env can create its environment
    from provisa.api.app import ensure_org_runtime, set_current_org, reset_current_org

    rt = await ensure_org_runtime(invite["org_id"])
    assert rt.tenant_db is not None
    # Bind current_org so state.tenant_db resolves to the invited org
    token = set_current_org(invite["org_id"])
    try:
        async with admin_db.acquire() as conn:
            # REQ-1313: validate the role exists before burning the invite
            from provisa.api.admin.invites_router import resolve_invite_role

            from provisa.security.rights import DEPLOYMENT_GRANTER

            role_id = await resolve_invite_role(
                invite["org_id"], invite["role_id"], granter_capabilities=DEPLOYMENT_GRANTER
            )
            # REQ-1595: minted before the membership names it — see /register for why the other order
            # would serve a sandbox visitor production for the length of a provisioning run.
            redeemed = await redeem_env(invite, user_id)
            pinned_env = redeemed.name
            try:
                await conn.upsert(
                    user_org_memberships,
                    membership_values(
                        user_id, invite["org_id"], JOINED_VIA_INVITE, env_name=pinned_env
                    ),
                    index_elements=["user_id", "org_id"],
                    update_columns=[],
                )
                claimed = (await conn.execute_core(spend(body.token, user_id))).fetchone()
            except BaseException:
                await release_env(invite, redeemed)
                raise
            if claimed is None:
                # REQ-1594: the last redemption went to someone else between the read and here.
                await release_env(invite, redeemed)
                raise ApiError(400, "auth.invalid_invite_token", "Invalid or expired invite token")

        # Role assignment is tenant-plane (see /register for the same split) and must land in the
        # environment the redeemer was pinned to, not prod -- rt.tenant_db is prod-scoped
        # (env=None); an env-bearing invite (REQ-1595) needs the assignment in pinned_env's own
        # schema or that environment never resolves the redeemer's role.
        role_rt = (
            rt if pinned_env is None else await ensure_org_runtime(invite["org_id"], pinned_env)
        )
        assert role_rt.model_db is not None
        await seat_redeemed_roles(role_rt.model_db, user_id, role_id)
        # REQ-1306: an invitation outranks an earlier departure from the org.
        await clear_auto_join_suppression(admin_db, user_id, invite["org_id"])
        await _record_redeemed(invite["org_id"], pinned_env, user_id)
        # REQ-1599: an invitation is the other way platform_admin is conferred, and a new administrator
        # is owed the sandbox org the same as the claimant is.
        from provisa.api.sandbox_org import reseat_after_conferral

        await reseat_after_conferral(admin_db)
        # REQ-1474: see /register — redeeming an invite into a trialling org spends this account's own
        # free evaluation, because from here on they are working inside one.
        from provisa.core.commerce import bind_member_to_org_trial

        await bind_member_to_org_trial(admin_db, invite["org_id"], identity.email)
        return {"user_id": user_id, "org_id": invite["org_id"], "role_id": role_id}
    finally:
        reset_current_org(token)


@router.delete("/sandbox-account")  # REQ-1931
async def delete_sandbox_account(request: Request):
    """Delete the caller's Firebase Auth identity on sandbox logout — sandbox visitors only.

    NavBar's exit modal (REQ-1594/1595) tells a sandbox visitor their account will be deleted
    when they log out; nothing previously made that true. Refuses unless the sandbox org is the
    caller's ONLY org membership, so this can never reach a real account that also belongs to a
    paying org — a scoping bug here would be catastrophic, not cosmetic.
    """
    from provisa.api.admin.orgs_router import _org_model_db
    from provisa.api.app import state
    from provisa.api.sandbox_org import SANDBOX_ORG_ID
    from provisa.auth.providers.firebase import delete_user as delete_firebase_user
    from provisa.core.org_membership import remove_from_org
    from provisa.core.repositories.org_join_request import close_open_requests

    identity = getattr(request.state, "identity", None)
    user_id = getattr(identity, "user_id", None) if identity is not None else None
    if user_id is None or is_unsecured_user(user_id):
        raise ApiError(401, "auth.authentication_required", "Authentication required")
    refuse_token_for_another_env(request)

    admin_db = state.admin_db
    assert admin_db is not None
    async with admin_db.acquire() as conn:
        result = await conn.execute_core(
            select(user_org_memberships.c.org_id).where(user_org_memberships.c.user_id == user_id)
        )
        member_org_ids = [r[0] for r in result.fetchall()]

    if member_org_ids != [SANDBOX_ORG_ID]:
        raise ApiError(
            409,
            "auth.not_sandbox_only",
            "Only a visitor whose sole org membership is the sandbox can be deleted on logout.",
        )

    # Delete the Firebase identity first: it is the one step that can fail on infra/IAM grounds
    # (see below), and running it last left orphaned-account reports where the DB rows were
    # already gone but the Firebase user survived a failed final call.
    delete_firebase_user(user_id)
    model_db = await _org_model_db(SANDBOX_ORG_ID)
    await remove_from_org(admin_db, model_db, user_id, SANDBOX_ORG_ID)
    from provisa.api.effective_rows import record_people

    await record_people(SANDBOX_ORG_ID, [user_id])
    async with admin_db.acquire() as conn, conn.transaction():
        # REQ-1251: a request to join another org would seat an account that no longer exists.
        await close_open_requests(conn, user_id)
        await conn.execute_core(delete(user_profiles).where(user_profiles.c.user_id == user_id))
    return {"deleted": user_id}


class ProfileUpdate(BaseModel):
    given_name: str | None = None
    family_name: str | None = None


@router.patch("/profile")  # REQ-1266
async def update_profile(body: ProfileUpdate, request: Request):
    """Update the authenticated user's own first/last name (user_profiles, platform plane).

    display_name/email mirror the IdP token and are read-only here; given_name/family_name have
    no IdP source (Firebase/OIDC tokens carry no first/last split) so the user supplies them. An
    empty string clears the field (stored as NULL); whitespace is trimmed.

    Written as an upsert, not an in-place UPDATE: the IdP mirror that creates the row
    (_upsert_profile) is dispatched fire-and-forget from the auth middleware, so on a user's first
    authenticated request it may not have committed by the time this handler runs — an UPDATE
    would match zero rows and silently discard the name. The insert names only user_id and the two
    user-owned columns; email/display_name/provider stay the mirror's to write, whichever lands
    first.
    """
    from provisa.api.app import state

    identity = getattr(request.state, "identity", None)
    if identity is None or is_unsecured(identity):
        raise ApiError(401, "auth.authentication_required", "Authentication required")
    # REQ-1503: the profile is the account's, which a token issued for another environment than
    # prod does not reach.
    refuse_token_for_another_env(request)

    def _norm(v: str | None) -> str | None:
        if v is None:
            return None
        s = v.strip()
        return s or None

    admin_db = state.admin_db
    assert admin_db is not None
    async with admin_db.acquire() as conn:
        await conn.upsert(
            user_profiles,
            {
                "user_id": identity.user_id,
                "given_name": _norm(body.given_name),
                "family_name": _norm(body.family_name),
            },
            index_elements=["user_id"],
            update_columns=["given_name", "family_name"],
        )
    return {
        "user_id": identity.user_id,
        "given_name": _norm(body.given_name),
        "family_name": _norm(body.family_name),
    }


@router.delete("/account")  # REQ-1307, REQ-1312
async def delete_account(request: Request, confirm: str | None = None):
    """Delete the authenticated user's own Provisa account.

    Leaves every org they belong to (the same two-plane removal as REQ-1306, minus the auto-join
    opt-out — the account is going away, so there is nothing left to suppress), removes their
    ``user_profiles`` row and any ``local_users`` credential row, and tombstones every remaining
    reference to their id (REQ-1312).

    Refused while they are the last org_admin of any org, or the last platform_admin of the
    deployment: the response names each blocking org so they know exactly what to hand off first.
    The orgs themselves and everything registered in them survive — those belong to the org, not to
    the person.

    ``confirm`` must repeat the user id, the same typed ceremony org deletion carries (REQ-1300).

    The removal itself is ``org_membership.remove_account`` — the one an administrator with the
    cross-org right uses too. The person's tokens for each org are revoked with the membership.
    """
    from provisa.api.admin.orgs_router import _admin_pool, _org_model_db, _org_record_db
    from provisa.api.app import state
    from provisa.core.org_membership import AccountRemovalRefused, remove_account

    identity = getattr(request.state, "identity", None)
    user_id = getattr(identity, "user_id", None) if identity is not None else None
    if user_id is None or is_unsecured_user(user_id):
        raise ApiError(401, "auth.authentication_required", "Authentication required")
    # REQ-1503: the account leaves every org with it, which a token issued for another
    # environment than prod does not reach, as setting one's own password and leaving one org.
    refuse_token_for_another_env(request)
    if confirm != user_id:
        raise ApiError(
            400,
            "auth.delete_account_confirm_required",
            (
                "Deleting your account is irreversible: your profile and every org membership are "
                "removed and cannot be restored. Repeat your user id in the 'confirm' parameter to "
                "proceed."
            ),
        )
    # The store that holds the platform_admin assignments is the deployment org's, named: a
    # person removing their account may belong to no org, and the request is then bound to none.
    platform_db = state.platform_model_db
    assert platform_db is not None
    try:
        removed = await remove_account(
            _admin_pool(),
            platform_db,
            user_id,
            model_db_of=_org_model_db,
            record_db_of=_org_record_db,
        )
    except AccountRemovalRefused as refused:
        if refused.reason == "last_org_admin":
            # Every blocking org is named: one refusal per handoff is a queue the user has to
            # discover by repetition.
            raise ApiError(
                409,
                "auth.last_org_admin",
                (
                    f"You are the last org_admin of: {', '.join(refused.orgs)}. Promote another "
                    f"org_admin in each, or delete the organization, before deleting your account."
                ),
                orgs=", ".join(refused.orgs),
            ) from refused
        raise ApiError(
            409,
            "auth.last_platform_admin",
            (
                "You are the last platform_admin of this deployment. Grant platform_admin to "
                "another user before deleting your account."
            ),
        ) from refused
    from provisa.api.effective_rows import record_removed_account

    await record_removed_account(removed)
    return removed


async def _record_redeemed(org_id: str, pinned_env: str | None, user_id: str) -> None:
    """REQ-2219: a redemption granted ``user_id`` a role in ``org_id``; their effective rows are
    recomputed. The rows are prod's: an environment's model is the prod's, and only the prod
    build records rows (write_every_holder), so a grant pinned to another environment changes no
    prod row."""
    from provisa.api.effective_rows import record_people
    from provisa.core.environments import PROD

    if pinned_env is None or pinned_env == PROD:
        await record_people(org_id, [user_id])
