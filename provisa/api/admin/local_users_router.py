# Copyright (c) 2026 Kenneth Stott
# Canary: 64bedf57-2b37-4ead-b2fe-34e8f8e267a8
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""CRUD endpoints for local_users (basic auth user management)."""

# Requirements: REQ-124, REQ-125, REQ-042, REQ-1551

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Any

import bcrypt
from fastapi import APIRouter, Request
from pydantic import BaseModel
from sqlalchemy import delete as _delete, func, insert, select, update

from provisa.api.admin._guards import require_active_org_id
from provisa.api.admin._platform_guard import (
    is_anonymous,
    is_unsecured_user,
    platform_rights,
    request_identity,
    require_account_roles_grantable,
    require_held_roles_removable,
    require_roles_removable,
    require_roles_removable_in,
)
from provisa.api.admin.capabilities import require_capability_request
from provisa.api.admin.last_platform_admin import (
    is_root_org,
    refuse_expiring_platform_admin,
    refuse_last_platform_admin,
)
from provisa.api.errors import ApiError, refuse_access_token
from provisa.auth.role_grants import regrant
from provisa.auth.scram_store import write_verifier
from provisa.core.database import Database
from provisa.core.schema_admin import local_users, user_org_memberships
from provisa.core.org_membership import (
    JOINED_VIA_ADMIN,
    SELF_ROLE_CHANGE_MESSAGE,
    is_self_role_change,
    record_membership,
)
from provisa.core.schema_org import user_role_assignments
from provisa.security.rights import Capability, is_control_plane_role

if TYPE_CHECKING:
    from provisa.api.admin.env_rights import EnvRights

router = APIRouter(prefix="/admin/users", tags=["admin"])


class CreateUserBody(BaseModel):
    username: str
    password: str
    email: str | None = None
    display_name: str | None = None
    roles: list[str] = []
    attributes: dict[str, Any] = {}


class AssignmentBody(BaseModel):
    role_id: str
    domain_id: str
    # REQ-2077: a time-limited grant is held until this instant; None is held until removed.
    expires_at: datetime | None = None


class EntitlementListBody(BaseModel):
    """One entitlement list of a grant given in :class:`AccessBody`: what ``role_id`` reaches of
    ``kind`` (REQ-2219)."""

    role_id: str
    kind: str
    identifiers: list[str]


class AccessBody(BaseModel):
    """A member's access in this environment, given in one save (REQ-2155): several roles, each
    over ``domain_id`` until ``expires_at``, and entitlement lists of those grants, with the
    reason every list write records."""

    role_ids: list[str]
    domain_id: str
    expires_at: datetime | None = None
    entitlements: list[EntitlementListBody] = []
    reason: str = ""


class UpdateUserBody(BaseModel):
    email: str | None = None
    display_name: str | None = None
    roles: list[str] | None = None
    attributes: dict[str, Any] | None = None
    is_active: bool | None = None


class ChangePasswordBody(BaseModel):
    password: str


def _hash(password: str) -> str:
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


def _strip_hash(row) -> dict:
    d = dict(row._mapping) if hasattr(row, "_mapping") else dict(row)
    d.pop("password_hash", None)
    return d


def _pool(_request: Request) -> Database:  # pyright: ignore[reportUnusedParameter]
    # user_role_assignments is the org's model (REQ-1919): its model store.
    from provisa.api.app import state

    assert state.model_db is not None
    return state.model_db


def _admin_pool(_request: Request) -> Database:  # pyright: ignore[reportUnusedParameter]
    # local_users lives in the platform control plane.
    from provisa.api.app import state

    assert state.admin_db is not None
    return state.admin_db


def _require_user_management(request: Request) -> None:
    """user_management in the environment serving the request: for its role assignments and
    attributes, which that environment holds."""
    require_capability_request(request, Capability.USER_MANAGEMENT.value)


async def _require_account_management(request: Request) -> "EnvRights | None":  # REQ-1539
    """user_management as prod defines and assigns it (``env_rights.org_rights``): for the
    accounts and profiles on the platform plane and the organization's membership, which no one
    environment holds (REQ-1503: a token issued for another environment is refused). Returns
    those rights; None for the anonymous caller."""
    from provisa.api.admin.capabilities import _resolved_capabilities
    from provisa.api.admin.env_rights import org_rights

    if is_anonymous(request):
        return None  # dev mode — no auth configured
    org_id = getattr(request.state, "active_org_id", None)
    if org_id is None:
        raise ApiError(
            409, "users.no_active_org", "no org is bound to this request; sign in to an org first"
        )
    held = await org_rights(request, org_id)
    right = Capability.USER_MANAGEMENT.value
    if right not in _resolved_capabilities(held.identity, held):
        raise ApiError(403, "auth.missing_capability", f"Missing capability: {right!r}")
    return held


async def _defined_beside_prod(
    request: Request, held: "EnvRights | None"
) -> dict[str, dict[str, dict]]:  # REQ-1539
    """Every environment but prod with its role definitions, for a role on an account
    (``_platform_guard.require_account_roles_grantable``); read before any connection is held."""
    from provisa.api.admin import env_rights

    if held is None:
        # Dev mode (no auth configured) grants as the deployment, which no definition limits
        # (require_account_roles_grantable), so none is read.
        return {}
    return await env_rights.definitions_beside_prod(require_active_org_id(request))


def _refuse_platform_role(request: Request, role_ids: list[str]) -> None:
    """Granting or removing a role that carries platform rights is its holder's act.

    user_management lets an org administrator manage their org's people; it must not let them mint
    a platform administrator. The rule is ``rights.check_role_grant`` — the one every grant path
    asks — read against the role's resolved capabilities, so no role name is tested.
    """
    require_roles_removable(request, role_ids)


def _acts_across_orgs(request: Request) -> bool:
    """Whether the caller holds the cross-org right (or is the unauthenticated dev identity,
    which holds every right): a platform right, so it is the deployment's to give and a role of a
    tenant organization never carries it (:func:`platform_rights`)."""
    from provisa.security.rights import can_act_cross_org

    if is_anonymous(request):
        return True
    return can_act_cross_org(platform_rights(request_identity(request)))


def _confined_to_org(request: Request) -> str | None:
    """The org whose members are the only accounts the request sees; None when it sees every
    account: the caller acts across orgs, or the deployment has one org, whose accounts they all
    are (it records no memberships for its local users)."""
    from provisa.api.app import state

    if not state.multitenancy or _acts_across_orgs(request):
        return None
    return require_active_org_id(request)


async def _require_visible(request: Request, user_id: str) -> None:
    """404 for an account the request does not see (:func:`_confined_to_org`), as for one that does
    not exist. Asked before anything else is said about the account."""
    org_id = _confined_to_org(request)
    if org_id is None:
        return
    members = user_org_memberships.c
    async with _admin_pool(request).acquire() as conn:
        member = await conn.execute_core(
            select(members.user_id).where(members.user_id == user_id, members.org_id == org_id)
        )
        if member.fetchone() is None:
            raise ApiError(404, "users.user_not_found", "User not found")


async def _platform_rights_of(request: Request, user_id: str) -> set[str]:
    """The platform rights the account ``user_id`` holds: as the deployment's bootstrap
    administrator, by a role granted in the deployment's own organization, or by one its row
    lists -- each read as that organization defines it."""
    from provisa.api.app import state
    from provisa.auth.role_grants import in_force
    from provisa.core.platform_admins import platform_admin_user_ids
    from provisa.security.rights import (
        PLATFORM_RIGHTS,
        capabilities_for_claims,
        platform_rights_in,
    )

    admin_db, platform_db = _admin_pool(request), state.platform_model_db
    assert platform_db is not None, "the deployment org's model store holds the platform grants"
    if user_id in await platform_admin_user_ids(admin_db, platform_db):
        return set(PLATFORM_RIGHTS)
    t = user_role_assignments
    async with platform_db.acquire() as conn:
        granted = await conn.execute_core(
            select(t.c.role_id).where(t.c.user_id == user_id, in_force())
        )
        role_ids = {r[0] for r in granted.fetchall()}
    async with admin_db.acquire() as conn:
        listed = await conn.execute_core(
            select(local_users.c.roles).where(local_users.c.id == user_id)
        )
        for row in listed.fetchall():
            role_ids.update(row[0])
    return set(platform_rights_in(capabilities_for_claims(role_ids, state.platform_roles)))


async def _require_account_changeable(request: Request, user_id: str) -> None:
    """403 unless the caller may change the account itself: its password, email and the rest of its
    row, which every org the person belongs to signs them in by. Theirs to change are their own
    account and one that is wholly within the caller's reach: a member of no other org, holding no
    platform right the caller does not. Anyone else's is changed by the person or by a platform
    administrator; removing the person from the caller's org stays open (:func:`delete_user`)."""
    identity = getattr(request.state, "identity", None)
    if _acts_across_orgs(request) or getattr(identity, "user_id", None) == user_id:
        return
    beyond = bool(await _platform_rights_of(request, user_id) - platform_rights(identity))
    org_id = _confined_to_org(request)
    if org_id is not None and not beyond:
        members = user_org_memberships.c
        async with _admin_pool(request).acquire() as conn:
            elsewhere = await conn.execute_core(
                select(members.org_id)
                .where(members.user_id == user_id, members.org_id != org_id)
                .limit(1)
            )
            beyond = elsewhere.fetchone() is not None
    if beyond:
        raise ApiError(
            403,
            "users.account_beyond_org",
            "This account also belongs to another organization or holds a platform right. Only the "
            "person or a platform administrator can change it; you can remove it from your "
            "organization.",
        )


@router.post("/")
async def create_user(body: CreateUserBody, request: Request):  # REQ-124, REQ-125
    import uuid

    held = await _require_account_management(request)
    require_account_roles_grantable(
        request, body.roles, held, await _defined_beside_prod(request, held)
    )

    pool = _admin_pool(request)
    user_id = str(uuid.uuid4())
    # The account is a member of the org it is made for: that is what shows it on the org's Users
    # page, and what lets the person sign in there.
    org_id = _confined_to_org(request)
    if org_id is not None:
        # A member granted no role holds the deployment's default assignments, so making the
        # account confers them, and asks what granting each asks.
        from provisa.api.app import state

        defaults = (state.auth_config or {}).get("default_assignments") or []
        require_roles_removable_in(request, [a["role_id"] for a in defaults], held)
    async with pool.acquire() as conn, conn.transaction():
        # A username names one user: a taken one is refused by name, before anything is written.
        if (
            await conn.execute_core(
                select(local_users.c.id).where(local_users.c.username == body.username)
            )
        ).fetchone() is not None:
            raise ApiError(
                409,
                "users.username_taken",
                f"User {body.username!r} already exists",
                username=body.username,
            )
        # id is generated app-side (portable) rather than via a PG-specific
        # server-side UUID default — the platform control plane may be
        # any SQLAlchemy backend.
        result = await conn.execute_core(
            insert(local_users)
            .values(
                id=user_id,
                username=body.username,
                password_hash=_hash(body.password),
                email=body.email,
                display_name=body.display_name,
                # JSON columns take Python objects directly.
                roles=body.roles,
                attributes=body.attributes,
            )
            .returning(local_users)
        )
        row = result.fetchone()
        if org_id is not None:
            await record_membership(conn, user_id, org_id, joined_via=JOINED_VIA_ADMIN)
    # REQ-1394: the SCRAM verifier is derived here because this is one of only two moments the
    # plaintext password exists. A user created before SCRAM was configured has none until they
    # change their password, which is why pgwire must tolerate its absence.
    await write_verifier(pool, user_id, body.username, body.password)
    return _strip_hash(row)


@router.get("/")
async def list_users(request: Request):
    # The Users page reaches each account's assignments in the serving environment through
    # this read, so it asks that environment's user_management (REQ-1539).
    _require_user_management(request)
    accounts = select(local_users).order_by(local_users.c.created_at)
    org_id = _confined_to_org(request)
    if org_id is not None:
        members = user_org_memberships.c
        accounts = accounts.where(
            local_users.c.id.in_(select(members.user_id).where(members.org_id == org_id))
        )
    pool = _admin_pool(request)
    async with pool.acquire() as conn:
        result = await conn.execute_core(accounts)
        rows = result.fetchall()
    return [_strip_hash(r) for r in rows]


@router.get("/{user_id}")
async def get_user(user_id: str, request: Request):
    # The Users page reaches each account's assignments in the serving environment through
    # this read, so it asks that environment's user_management (REQ-1539).
    _require_user_management(request)
    await _require_visible(request, user_id)
    pool = _admin_pool(request)
    async with pool.acquire() as conn:
        result = await conn.execute_core(select(local_users).where(local_users.c.id == user_id))
        row = result.fetchone()
    if row is None:
        raise ApiError(404, "users.user_not_found", "User not found")
    return _strip_hash(row)


def _reject_self_role_change(request: Request, user_id: str) -> None:  # REQ-1308
    """403 when the caller is targeting their own role assignment."""
    identity = getattr(request.state, "identity", None)
    actor = getattr(identity, "user_id", None) if identity is not None else None
    if is_unsecured_user(actor):
        actor = None
    if is_self_role_change(actor, user_id):
        raise ApiError(403, "users.self_role_change", SELF_ROLE_CHANGE_MESSAGE)


@router.put("/{user_id}")
async def update_user(user_id: str, body: UpdateUserBody, request: Request):
    held = await _require_account_management(request)
    await _require_visible(request, user_id)
    values: dict[str, Any] = {}
    if body.email is not None:
        values["email"] = body.email
    if body.display_name is not None:
        values["display_name"] = body.display_name
    beside_prod: dict[str, dict[str, dict]] = {}
    if body.roles is not None:
        # REQ-1308: the local_users.roles list is a claims source, so editing your own is a self
        # role change no less than editing your own assignment row.
        _reject_self_role_change(request, user_id)
        beside_prod = await _defined_beside_prod(request, held)
        require_account_roles_grantable(request, body.roles, held, beside_prod)
        # JSON columns take Python objects directly.
        values["roles"] = body.roles
    if body.attributes is not None:
        values["attributes"] = body.attributes
    if body.is_active is not None:
        values["is_active"] = body.is_active
    if not values:
        raise ApiError(400, "users.no_fields_to_update", "No fields to update")
    if body.is_active is False:
        # REQ-2291: disabling the last platform_admin's account leaves nobody to administer.
        await refuse_last_platform_admin(user_id)
    await _require_account_changeable(request, user_id)
    values["updated_at"] = func.now()
    pool = _admin_pool(request)
    async with pool.acquire() as conn:
        if body.roles is not None:
            # REQ-1327 (amended 2026-11-16): rewriting the list takes away the roles it drops, and
            # removing a role asks what granting it asks (rights.check_role_grant).
            listed = (
                await conn.execute_core(
                    select(local_users.c.roles).where(local_users.c.id == user_id)
                )
            ).fetchone()
            if listed is None:
                raise ApiError(404, "users.user_not_found", "User not found")
            require_account_roles_grantable(
                request, sorted(set(listed[0]) - set(body.roles)), held, beside_prod
            )
        result = await conn.execute_core(
            update(local_users)
            .where(local_users.c.id == user_id)
            .values(**values)
            .returning(local_users)
        )
        row = result.fetchone()
    if row is None:
        raise ApiError(404, "users.user_not_found", "User not found")
    return _strip_hash(row)


@router.patch("/{user_id}/password")
async def change_password(user_id: str, body: ChangePasswordBody, request: Request):  # REQ-124
    from provisa.api.admin.env_rights import refuse_token_for_another

    identity = getattr(request.state, "identity", None)
    # A user may set their own password; setting anyone else's is user management. Either is the
    # account's, so a token issued for another environment than prod sets neither (REQ-1503).
    refuse_token_for_another(request, getattr(request.state, "active_org_id", None))
    if getattr(identity, "user_id", None) != user_id or identity is None:
        await _require_account_management(request)
        await _require_visible(request, user_id)
        await _require_account_changeable(request, user_id)
    else:
        refuse_access_token(identity)  # REQ-1263: a password signs in as every role its owner holds
    pool = _admin_pool(request)
    async with pool.acquire() as conn:
        result = await conn.execute_core(
            update(local_users)
            .where(local_users.c.id == user_id)
            .values(password_hash=_hash(body.password), updated_at=func.now())
            .returning(local_users.c.id, local_users.c.username)
        )
        row = result.fetchone()
    if row is None:
        raise ApiError(404, "users.user_not_found", "User not found")
    # REQ-1394: the other moment a plaintext password exists. A user who sets a password after
    # SCRAM is turned on gains a verifier here; that is the whole migration path, since bcrypt
    # hashes cannot be converted into one.
    await write_verifier(pool, row[0], row[1], body.password)
    return {"id": row[0]}


@router.delete("/{user_id}")
async def delete_user(user_id: str, request: Request):  # REQ-1302, REQ-1305, REQ-1307, REQ-1918
    """Remove a user. What that means depends on who asks, and the answer's ``scope`` says which.

    The holder of the cross-org right deletes the ACCOUNT, everywhere (``scope: "account"``):
    the same removal the person could ask for themselves, ``org_membership.remove_account``.
    An org administrator removes the person FROM THEIR ORG (``scope: "org"``): the account, and
    the person's place in any other org, are not theirs to end. Either way the last org_admin
    of an org is refused, and so is the deployment's last platform_admin.
    """
    from provisa.api.admin.orgs_router import _caller_user_id, _org_model_db, _org_record_db
    from provisa.core.org_membership import (
        AccountRemovalRefused,
        LastOrgAdminError,
        assert_not_last_org_admin,
        record_admin_action,
        remove_account,
        remove_from_org,
    )

    from provisa.api.admin.env_rights import refuse_token_for_another

    refuse_token_for_another(request, getattr(request.state, "active_org_id", None))  # REQ-1503
    across_orgs = _acts_across_orgs(request)
    held = None if across_orgs else await _require_account_management(request)
    admin_db = _admin_pool(request)
    if across_orgs:
        if not await _account_exists(admin_db, user_id):
            raise ApiError(404, "users.user_not_found", "User not found")
        try:
            removed = await remove_account(
                admin_db,
                _pool(request),
                user_id,
                model_db_of=_org_model_db,
                record_db_of=_org_record_db,
            )
        except AccountRemovalRefused as refused:
            if refused.reason == "last_org_admin":
                raise ApiError(
                    409,
                    "users.last_org_admin",
                    f"{refused}. Promote another org_admin in each, or delete the "
                    "organization, first.",
                    user=user_id,
                    orgs=", ".join(refused.orgs),
                ) from refused
            raise ApiError(
                409,
                "users.last_platform_admin",
                f"{refused}. Grant platform_admin to another user first.",
                user=user_id,
            ) from refused
        from provisa.api.effective_rows import record_removed_account

        await record_removed_account(removed)
        return {"scope": "account", **removed}

    org_id = getattr(request.state, "active_org_id", None)
    if org_id is None:
        raise ApiError(
            409, "users.no_active_org", "no org is bound to this request; sign in to an org first"
        )
    model_db = await _org_model_db(org_id)
    if is_root_org(org_id):
        # REQ-2291: leaving the root org takes platform_admin with it; refused by name first.
        await refuse_last_platform_admin(user_id)
    await require_held_roles_removable(request, model_db, user_id, held)  # REQ-1327, REQ-1539
    try:
        await assert_not_last_org_admin(model_db, user_id, org_id)
    except LastOrgAdminError as exc:
        raise ApiError(
            409,
            "users.last_org_admin",
            f"{user_id} is the last org_admin of: {org_id}. Promote another org_admin in each, "
            "or delete the organization, first.",
            user=user_id,
            orgs=org_id,
        ) from exc
    removed = await remove_from_org(admin_db, model_db, user_id, org_id)
    from provisa.api.effective_rows import record_people

    # REQ-2219: their role grants went with the removal, a membership row or not.
    await record_people(org_id, [user_id])
    if not removed:
        raise ApiError(404, "users.user_not_found", "User not found")
    await record_admin_action(
        model_db,
        org_id=org_id,
        action="remove_member",
        actor_id=_caller_user_id(request) or "anonymous",
        subject_id=user_id,
        detail={"org_id": org_id},
    )
    return {"scope": "org", "removed": {"user_id": user_id, "org_id": org_id}}


async def _account_exists(admin_db: Database, user_id: str) -> bool:
    """Whether anything of the person's is recorded: a credential row, a profile or a membership."""
    from provisa.core.schema_admin import user_profiles

    async with admin_db.acquire() as conn:
        for table, column in (
            (local_users, local_users.c.id),
            (user_profiles, user_profiles.c.user_id),
            (user_org_memberships, user_org_memberships.c.user_id),
        ):
            found = await conn.execute_core(
                select(column).select_from(table).where(column == user_id)
            )
            if found.fetchone() is not None:
                return True
    return False


@router.get("/{user_id}/assignments")
async def list_assignments(user_id: str, request: Request):
    _require_user_management(request)
    await _require_visible(request, user_id)
    pool = _pool(request)
    t = user_role_assignments
    async with pool.acquire() as conn:
        result = await conn.execute_core(
            select(
                t.c.id,
                t.c.role_id,
                t.c.domain_id,
                t.c.created_at,
                t.c.expires_at,  # REQ-2077
                t.c.last_used_at,
            )
            .where(t.c.user_id == user_id)
            .order_by(t.c.role_id, t.c.domain_id)
        )
        rows = result.fetchall()
    return [dict(r._mapping) for r in rows]


async def _record_effective(conn: Any, user_id: str) -> None:
    """REQ-2219: a role granted or removed changes what the person holds; their effective rows
    are recomputed."""
    from provisa.api.app import state
    from provisa.entitlements import effective_store

    await effective_store.write_person(conn, state, user_id)


@router.post("/{user_id}/assignments")
async def add_assignment(user_id: str, body: AssignmentBody, request: Request):  # REQ-042
    _require_user_management(request)
    await _require_visible(request, user_id)
    _reject_self_role_change(request, user_id)  # REQ-1308
    _refuse_platform_role(request, [body.role_id])
    # REQ-2291: an expiry on the last platform_admin's grant would lapse the deployment to zero.
    await refuse_expiring_platform_admin(
        getattr(request.state, "active_org_id", None), user_id, [body.role_id], body.expires_at
    )
    pool = _pool(request)
    t = user_role_assignments
    async with pool.acquire() as conn:
        # Idempotent assignment, then read the row back. REQ-2077: a grant given again keeps the
        # latest of its expiries, and no expiry is later than any date.
        await regrant(conn, user_id, body.role_id, body.domain_id, body.expires_at)
        await _record_effective(conn, user_id)
        result = await conn.execute_core(
            select(t.c.id, t.c.role_id, t.c.domain_id, t.c.expires_at).where(
                t.c.user_id == user_id,
                t.c.role_id == body.role_id,
                t.c.domain_id == body.domain_id,
            )
        )
        row = result.fetchone()
    return (
        dict(row._mapping)
        if row
        else {"user_id": user_id, "role_id": body.role_id, "domain_id": body.domain_id}
    )


@router.post("/{user_id}/access")
async def grant_access(user_id: str, body: AccessBody, request: Request):  # REQ-2155, REQ-2219
    """Grant a member several roles and their entitlement lists in one save, in one transaction:
    every role is granted (as :func:`add_assignment` grants one) and every list set (as
    ``PUT /admin/entitlements/lists`` sets one), or none is. Granting roles needs
    ``user_management``; setting lists needs ``assign_entitlements`` over each list's role and a
    reason. A list belongs to a grant the save makes."""
    from provisa.api.admin import entitlements_router as ent
    from provisa.api.app import state
    from provisa.core.org_membership import record_admin_action
    from provisa.entitlements import store

    _require_user_management(request)
    await _require_visible(request, user_id)
    _reject_self_role_change(request, user_id)  # REQ-1308
    role_ids = list(dict.fromkeys(r.strip() for r in body.role_ids if r.strip()))
    if not role_ids:
        raise ApiError(422, "users.roles_required", "Choose at least one role")
    _refuse_platform_role(request, role_ids)
    # REQ-2291: an expiry on the last platform_admin's grant would lapse the deployment to zero.
    await refuse_expiring_platform_admin(
        getattr(request.state, "active_org_id", None), user_id, role_ids, body.expires_at
    )
    for entry in body.entitlements:
        if entry.role_id not in role_ids:
            raise ApiError(
                422,
                "users.entitlement_role_not_granted",
                f"An entitlement list of {entry.role_id!r} needs that role granted in the same save",
                role_id=entry.role_id,
            )
        ent._require_grant_write(request, state, entry.role_id, body.reason)
        ent._require_list_write(state, user_id, entry.role_id, entry.kind)
        ent._check_list_expiry(state, entry.role_id, entry.kind, entry.identifiers, None)
    actor = ent._caller(request) or ent._ANONYMOUS
    pool = _pool(request)
    t = user_role_assignments
    async with pool.acquire() as conn:
        async with conn.transaction():
            for role_id in role_ids:
                # REQ-2077: a grant given again keeps the latest of its expiries.
                await regrant(conn, user_id, role_id, body.domain_id, body.expires_at)
            for entry in body.entitlements:
                await store.write_list(
                    conn,
                    user_id,
                    entry.role_id,
                    entry.kind,
                    entry.identifiers,
                    expires_at=None,
                    set_by=actor,
                    reason=body.reason,
                )
        if body.entitlements:
            # This worker now; the write advances the org's config stamp, which reloads the others.
            await ent._reload_held(conn, state, user_id)
        else:
            await _record_effective(conn, user_id)
        result = await conn.execute_core(
            select(t.c.id, t.c.role_id, t.c.domain_id, t.c.expires_at)
            .where(
                t.c.user_id == user_id,
                t.c.role_id.in_(role_ids),
                t.c.domain_id == body.domain_id,
            )
            .order_by(t.c.role_id)
        )
        rows = [dict(r._mapping) for r in result.fetchall()]
    if body.entitlements:
        await record_admin_action(
            pool,
            org_id=require_active_org_id(request),
            action="entitlements.set",
            actor_id=actor,
            subject_id=user_id,
            detail={
                "lists": [entry.model_dump() for entry in body.entitlements],
                "reason": body.reason,
            },
        )
    return {"assignments": rows}


@router.delete("/{user_id}/assignments/{assignment_id}")
async def remove_assignment(user_id: str, assignment_id: int, request: Request):
    _require_user_management(request)
    await _require_visible(request, user_id)
    _reject_self_role_change(request, user_id)  # REQ-1308
    pool = _pool(request)
    t = user_role_assignments
    async with pool.acquire() as conn:
        held = await conn.execute_core(
            select(t.c.role_id).where(t.c.id == assignment_id, t.c.user_id == user_id)
        )
        held_row = held.fetchone()
        if held_row is not None:
            from provisa.api.app import state

            # REQ-2291: revoking platform_admin from its last holder is refused by name. The role
            # is recognised by the right that makes it platform administration (cross_org), never
            # by its id (REQ-1337).
            if is_control_plane_role(held_row[0], state.roles) and is_root_org(
                getattr(request.state, "active_org_id", None)
            ):
                await refuse_last_platform_admin(user_id)
            _refuse_platform_role(request, [held_row[0]])
        result = await conn.execute_core(
            _delete(t).where(t.c.id == assignment_id, t.c.user_id == user_id).returning(t.c.id)
        )
        row = result.fetchone()
        if row is not None:
            await _record_effective(conn, user_id)
    if row is None:
        raise ApiError(404, "users.assignment_not_found", "Assignment not found")
    return {"deleted": row[0]}


class GitIdBody(BaseModel):
    git_id: str | None


async def _require_person(request: Request, user_id: str) -> None:
    """404 unless ``user_id`` is somebody the caller administers: a member of the org the request
    acts in or, on a deployment of one org, a holder of a role there (it records no memberships for
    its local users). The holder of the cross-org right reaches any account."""
    if _acts_across_orgs(request):
        if await _account_exists(_admin_pool(request), user_id):
            return
        raise ApiError(404, "users.user_not_found", "User not found")
    if _confined_to_org(request) is not None:
        await _require_visible(request, user_id)
        return
    members, grants = user_org_memberships.c, user_role_assignments.c
    async with _admin_pool(request).acquire() as conn:
        member = await conn.execute_core(
            select(members.user_id).where(
                members.user_id == user_id, members.org_id == require_active_org_id(request)
            )
        )
        if member.fetchone() is not None:
            return
    async with _pool(request).acquire() as conn:
        grant = await conn.execute_core(select(grants.id).where(grants.user_id == user_id).limit(1))
        if grant.fetchone() is None:
            raise ApiError(404, "users.user_not_found", "User not found")


@router.get("/{user_id}/git-id")
async def get_git_id(user_id: str, request: Request):  # REQ-1551
    """The user's username on the org's git host; null when none is recorded."""
    from provisa.core.env_review import git_ids

    _require_user_management(request)
    await _require_person(request, user_id)
    return {"git_id": (await git_ids(_admin_pool(request), [user_id])).get(user_id)}


@router.put("/{user_id}/git-id")
async def set_git_id(user_id: str, body: GitIdBody, request: Request):  # REQ-1551
    """Record the user's username on the org's git host; null or blank clears it. Only a user with
    one is an eligible approver: a review requested on the host asks the touched domains' stewards
    by it. An upsert, because a local user who has not signed in has no profile row yet."""
    from provisa.api.admin.orgs_router import _caller_user_id
    from provisa.core.org_membership import record_admin_action
    from provisa.core.schema_admin import user_profiles

    await _require_account_management(request)
    await _require_person(request, user_id)
    # Kept once for the person: it names who reviews in every org they belong to.
    await _require_account_changeable(request, user_id)
    git_id = (body.git_id or "").strip() or None
    async with _admin_pool(request).acquire() as conn:
        await conn.upsert(
            user_profiles,
            {"user_id": user_id, "git_id": git_id},
            index_elements=["user_id"],
            update_columns=["git_id"],
        )
    await record_admin_action(
        _pool(request),
        org_id=require_active_org_id(request),
        action="set_git_id",
        actor_id=_caller_user_id(request) or "anonymous",
        subject_id=user_id,
        detail={"git_id": git_id},
    )
    return {"git_id": git_id}


class AttributeBody(BaseModel):
    value: str


async def _attributes_of(conn, user_id: str) -> list[dict]:
    from provisa.auth.attributes import resolve
    from provisa.core.repositories import user_attribute as attr_repo

    resolved = resolve(
        await attr_repo.idp_for_user(conn, user_id), await attr_repo.org_for_user(conn, user_id)
    )
    return [
        {"name": a.name, "value": a.value, "source": a.source, "overridden": a.overridden}
        for a in resolved
    ]


async def _reload_attributes(conn) -> None:
    """Make this worker resolve requests against what was just written. The write also advances
    the org's config stamp (``config_stamp.TENANT_TABLES``), which reloads every other worker."""
    from provisa.api.app import state
    from provisa.api.governed_model import save_parts
    from provisa.core.repositories import user_attribute as attr_repo

    await save_parts(conn, state, user_attributes=attr_repo.org_by_user)


@router.get("/{user_id}/attributes")
async def list_attributes(user_id: str, request: Request):  # REQ-1382, REQ-1383
    """Every attribute of the user with its source: the org's record, and what the user's identity
    provider supplied at their last sign-in to this org. Where both name an attribute, the org's
    value is in force and the provider's is reported as overridden."""
    _require_user_management(request)
    await _require_visible(request, user_id)
    async with _pool(request).acquire() as conn:
        return await _attributes_of(conn, user_id)


@router.put("/{user_id}/attributes/{name}")
async def set_attribute(user_id: str, name: str, body: AttributeBody, request: Request):
    """Record an attribute for the user, replacing its value (REQ-1382)."""
    from provisa.auth.attributes import ORG, attribute_name_problem, normalize_name
    from provisa.core.repositories import user_attribute as attr_repo

    _require_user_management(request)
    await _require_visible(request, user_id)
    problem = attribute_name_problem(name)
    if problem is not None:
        code, message = problem
        # The reserved names are named as they are bound; any other problem names what was sent.
        shown = normalize_name(name) if code == "name_reserved" else name
        raise ApiError(422, f"users.attribute_{code}", message, name=shown)
    async with _pool(request).acquire() as conn:
        stored = await attr_repo.upsert(conn, user_id, name, body.value)
        await _reload_attributes(conn)
        resolved = await _attributes_of(conn, user_id)
    return next(a for a in resolved if a["name"] == stored and a["source"] == ORG)


@router.delete("/{user_id}/attributes/{name}")
async def delete_attribute(user_id: str, name: str, request: Request):
    from provisa.auth.attributes import normalize_name
    from provisa.core.repositories import user_attribute as attr_repo

    _require_user_management(request)
    await _require_visible(request, user_id)
    async with _pool(request).acquire() as conn:
        removed = await attr_repo.delete(conn, user_id, name)
        if not removed:
            raise ApiError(
                404,
                "users.attribute_not_found",
                f"User '{user_id}' has no attribute '{normalize_name(name)}'",
                user=user_id,
                name=normalize_name(name),
            )
        await _reload_attributes(conn)
    return {"deleted": normalize_name(name)}
