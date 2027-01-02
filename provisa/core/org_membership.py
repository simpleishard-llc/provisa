# Copyright (c) 2026 Kenneth Stott
# Canary: 7c5d11cc-e8ea-4bf0-9a17-442663290f92
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Shared split-plane org-membership grants (REQ-1266).

Org ownership is recorded in two planes: the admin plane holds the
``user_org_memberships`` row (which orgs a user belongs to), the tenant plane
holds the ``user_role_assignments`` row (what the user may do inside a specific
org's schema). Both the invite-redeem path and self-service org creation grant
the same pair, so it lives here once.
"""

from __future__ import annotations

import hashlib
import logging
import re
from collections.abc import Iterable
from datetime import datetime, timezone
from itertools import batched
from typing import TYPE_CHECKING

from sqlalchemy import delete, func, insert, select, update

from provisa.core.schema_admin import (
    AWAITING_CHECKOUT,
    org_auto_join_optouts,
    orgs,
    user_org_memberships,
    user_profiles,
)
from provisa.auth.role_grants import in_force as grant_in_force
from provisa.core.schema_org import admin_audit_log, roles, user_role_assignments
from provisa.security.inheritance import effective_capabilities
from provisa.security.rights import DEPLOYMENT_GRANTER, ORG_ADMIN_ROLE, check_role_grant

if TYPE_CHECKING:
    from provisa.core.database import Connection, Database

log = logging.getLogger(__name__)


def email_matches_rule(email: str | None, rule: str | None) -> bool:
    """Whether ``email`` satisfies an org's ``email_rule`` regex (REQ-1268).

    A NULL rule imposes no restriction (any email matches, including a missing one). A non-NULL rule
    requires a non-empty email that the regex finds within — an authenticated identity with no email
    can never satisfy a rule. The rule is validated as compilable at org-creation time, so a stored
    rule compiles here; re.error is still guarded so a hand-edited bad rule fails closed (no match).
    """
    if rule is None:
        return True
    if not email:
        return False
    try:
        return re.search(rule, email) is not None
    except re.error:
        return False


# REQ-1477: consumer mailbox providers. An address at one of these says nothing about who the
# person works for, so a rule that matches one is not an identity claim — it would hand membership
# of someone's org to any stranger who signs up with the right provider.
PUBLIC_EMAIL_DOMAINS = frozenset(
    {
        "aol.com",
        "gmail.com",
        "googlemail.com",
        "hotmail.co.uk",
        "hotmail.com",
        "icloud.com",
        "live.com",
        "mail.com",
        "me.com",
        "msn.com",
        "outlook.com",
        "pm.me",
        "proton.me",
        "protonmail.com",
        "yahoo.co.uk",
        "yahoo.com",
        "ymail.com",
        "yandex.com",
        "zoho.com",
    }
)


def public_domain_matched_by(rule: str | None) -> str | None:  # REQ-1477
    """The first consumer-mailbox domain an auto-join ``rule`` would admit, or None.

    Probed by matching the rule against a sample address at each domain rather than by reading the
    regex, so a rule reaches the same verdict here as it will at sign-in. A NULL rule matches every
    address, so it reports the first domain in the set: auto-join with no rule admits consumer
    mailboxes just as surely as one naming them.
    """
    for domain in sorted(PUBLIC_EMAIL_DOMAINS):
        if email_matches_rule(f"someone@{domain}", rule):
            return domain
    return None


def bindable_memberships(user_id: str):  # REQ-1476
    """The orgs ``user_id`` belongs to AND can work in, as a select of (org_id, org_name).

    Every session-binding path reads membership through this one statement so a reservation — an org
    that exists only as a claimed id awaiting its subscription — is never bound, never offered as an
    active org and never reported as a membership.
    """
    return (
        select(
            user_org_memberships.c.org_id,
            orgs.c.name.label("org_name"),
            user_org_memberships.c.joined_via,
            user_org_memberships.c.acknowledged_at,
            # REQ-1596: the pin rides along with the membership every binding path already reads,
            # so resolving which environment serves the request costs no extra query. NULL for the
            # ordinary member, who is served by whichever environment their role lets them name.
            user_org_memberships.c.env_name,
        )
        .select_from(user_org_memberships.join(orgs, orgs.c.id == user_org_memberships.c.org_id))
        .where(
            user_org_memberships.c.user_id == user_id,
            orgs.c.provisioning_state != AWAITING_CHECKOUT,
        )
    )


def bindable_org(org_id: str):  # REQ-1476
    """The org ``org_id``, if it exists AND can be worked in, as a select of (org_id,).

    The membership-free counterpart to :func:`bindable_memberships`, for the break-glass account:
    it holds no memberships by construction, so existence plus the same reservation exclusion is
    the whole test. Kept here so both statements apply the reservation rule from one place.
    """
    return select(orgs.c.id).where(
        orgs.c.id == org_id,
        orgs.c.provisioning_state != AWAITING_CHECKOUT,
    )


# REQ-1478: how a membership came about. CREATED and INVITE are acts the user performed; AUTO_JOIN
# and ADMIN happen to them, which is what the sign-in notice exists to explain.
JOINED_VIA_CREATED = "created"
JOINED_VIA_INVITE = "invite"
JOINED_VIA_AUTO_JOIN = "auto_join"
JOINED_VIA_ADMIN = "admin"


def membership_values(
    user_id: str, org_id: str, joined_via: str, env_name: str | None = None
) -> dict:  # REQ-1478
    """The membership row to upsert, for the paths that write it on their own transaction's
    connection rather than through ``grant_membership``.

    A membership created by the user's own act needs no announcement, so it is born acknowledged;
    one that happened to them is left unacknowledged until they see the notice.

    ``env_name`` pins the membership to one environment (REQ-1596). Defaulted to None because every
    caller but the open invite writes the ordinary unpinned membership, and it is written here
    rather than in a second statement so a pinned member never exists unpinned for an instant --
    that instant would serve a sandbox visitor the org's production data.
    """
    row: dict[str, object] = {"user_id": user_id, "org_id": org_id, "joined_via": joined_via}
    if joined_via == JOINED_VIA_CREATED:
        row["acknowledged_at"] = datetime.now(timezone.utc)
    if env_name is not None:
        row["env_name"] = env_name
    return row


async def grant_membership(
    admin_db: "Database", user_id: str, org_id: str, *, joined_via: str
) -> None:
    """Record the admin-plane membership row (user belongs to org). Idempotent.

    The membership is the org-ownership fact the middleware's active-org gate reads; granting it
    synchronously lets a creator own their org the instant it is registered, before the tenant
    schema finishes provisioning.

    ``joined_via`` is not updated on a re-grant: the first way in is the one that needs explaining,
    and re-announcing an org the member already acknowledged would be noise.
    """
    async with admin_db.acquire() as conn:
        await record_membership(conn, user_id, org_id, joined_via=joined_via)


async def record_membership(
    conn: "Connection", user_id: str, org_id: str, *, joined_via: str
) -> None:
    """:func:`grant_membership` on ``conn``, a connection to the admin plane: with the writes it
    goes with, in one transaction and one checkout (a demo sandbox's person, REQ-2006)."""
    await conn.upsert(
        user_org_memberships,
        membership_values(user_id, org_id, joined_via),
        index_elements=["user_id", "org_id"],
        update_columns=[],
    )


async def acknowledge_membership(  # REQ-1478
    admin_db: "Database", user_id: str, org_id: str
) -> None:
    """Mark that ``user_id`` has been shown how they came to be in ``org_id``."""
    async with admin_db.acquire() as conn:
        await conn.execute_core(
            update(user_org_memberships)
            .where(
                user_org_memberships.c.user_id == user_id,
                user_org_memberships.c.org_id == org_id,
            )
            .values(acknowledged_at=datetime.now(timezone.utc))
        )


async def grant_org_role(
    model_db: "Database", user_id: str, role_id: str, *, granter_capabilities: Iterable[str]
) -> None:
    """Record the tenant-plane role assignment inside the org's schema. Idempotent.

    ``model_db`` MUST be scoped (search_path) to the target org's schema — the assignment lands
    in whatever ``org_<id>`` schema this Database points at. The role row it references must already
    exist in that schema (schema.sql seeds ``org_admin``), so for a freshly created org this runs
    only after the schema is provisioned.

    REQ-1337: ``granter_capabilities`` is what the grant is made WITH, and it is required — a role
    carrying a platform right is conferred only by a holder of that right
    (``rights.check_role_grant``, raising ``PlatformRoleGrantError``). The role's capabilities are
    read here, from the schema the assignment lands in and with its ancestors folded in, so the
    answer is about the row being granted rather than a registry a caller happened to hold. A
    grant the deployment makes on its own behalf passes ``rights.DEPLOYMENT_GRANTER``; a grant
    nobody stands behind — an auto-join — passes an empty set.
    """
    async with model_db.acquire() as conn:
        await grant_org_roles(conn, user_id, [role_id], granter_capabilities=granter_capabilities)


async def grant_org_roles(
    conn: "Connection",
    user_id: str,
    role_ids: Iterable[str],
    *,
    granter_capabilities: Iterable[str],
) -> None:
    """:func:`grant_org_role` for each of ``role_ids``, on ``conn`` (scoped to the org's schema) in
    one transaction: the roles are read once and every grant checked before any is written. A demo
    sandbox's person is granted several at its open, each a round trip to a control plane on
    another machine (REQ-2006)."""
    wanted = list(role_ids)
    granter = set(granter_capabilities)
    async with conn.transaction():
        result = await conn.execute_core(select(roles.c.id, roles.c.capabilities, roles.c.parents))
        role_rows = [dict(r._mapping) for r in result.fetchall()]
        held = {r["id"] for r in role_rows}
        for role_id in wanted:
            if role_id not in held:
                raise ValueError(
                    f"role {role_id!r} does not exist in the org schema the grant lands in: a role "
                    "is granted out of the roles that schema holds, and its rights are read from "
                    "that row"
                )
            check_role_grant(role_id, effective_capabilities(role_id, role_rows), granter)
        for role_id in wanted:
            await conn.upsert(
                user_role_assignments,
                {"user_id": user_id, "role_id": role_id, "domain_id": "*"},
                index_elements=["user_id", "role_id", "domain_id"],
                update_columns=[],
            )


async def grant_org_admin(
    admin_db: "Database", model_db: "Database", user_id: str, org_id: str, *, joined_via: str
) -> None:
    """Make ``user_id`` the org_admin of ``org_id``: membership (admin plane) + org_admin role
    assignment (tenant plane, scoped to the org's schema)."""
    await grant_membership(admin_db, user_id, org_id, joined_via=joined_via)
    # The deployment seats an org's administrator on its own behalf: in a single-tenant deployment
    # org_admin carries platform_settings, and the creator of the org is who that is for.
    await grant_org_role(model_db, user_id, "org_admin", granter_capabilities=DEPLOYMENT_GRANTER)


async def resolve_auto_join_orgs(
    admin_db: "Database", email: str | None, user_id: str
) -> list[tuple[str, str]]:
    """Return ``(org_id, auto_join_role)`` for every auto-join org whose email rule ``email`` matches.

    REQ-1269. Reads the admin plane only (no tenant-schema access): the caller grants the tenant
    role once it has bound the org's runtime. An auto_join org with no auto_join_role is skipped —
    membership without a role would leave the user with no capabilities in the org.

    REQ-1306: an org the user has deliberately left is excluded for that user. The opt-out row is
    what makes departure stick against a rule that still matches their address.
    """
    async with admin_db.acquire() as conn:
        result = await conn.execute_core(
            select(orgs.c.id, orgs.c.email_rule, orgs.c.auto_join_role).where(
                orgs.c.auto_join == True,  # noqa: E712 — SQLAlchemy boolean column comparison
                # REQ-1476: a reservation has no schema and no roles, so joining someone to it
                # would grant a role in a schema that does not exist.
                orgs.c.provisioning_state != AWAITING_CHECKOUT,
            )
        )
        rows = [dict(r._mapping) for r in result.fetchall()]
        opted_out_result = await conn.execute_core(
            select(org_auto_join_optouts.c.org_id).where(org_auto_join_optouts.c.user_id == user_id)
        )
        opted_out = {r[0] for r in opted_out_result.fetchall()}
    joined = []
    for r in rows:
        if not r["auto_join_role"] or r["id"] in opted_out:
            continue
        if not email_matches_rule(email, r["email_rule"]):
            continue
        # REQ-1477: refused at the point the policy is set, and again here — a rule written before
        # that rule existed, or edited straight into the table, must not admit a consumer mailbox.
        domain = public_domain_matched_by(r["email_rule"])
        if domain is not None:
            log.warning("org %s auto-joins %s addresses; refusing the join", r["id"], domain)
            continue
        joined.append((r["id"], r["auto_join_role"]))
    return joined


async def suppress_auto_join(admin_db: "Database", user_id: str, org_id: str) -> None:  # REQ-1306
    """Record that ``user_id`` has deliberately left ``org_id`` and must not be auto-rejoined."""
    async with admin_db.acquire() as conn:
        await conn.upsert(
            org_auto_join_optouts,
            {"user_id": user_id, "org_id": org_id},
            index_elements=["user_id", "org_id"],
            update_columns=[],
        )


async def clear_auto_join_suppression(  # REQ-1306
    admin_db: "Database", user_id: str, org_id: str
) -> None:
    """Drop the opt-out row, if any. An invitation or an explicit add is an affirmative act by the
    org and outranks the user's earlier departure; a rule match is not."""
    async with admin_db.acquire() as conn:
        await conn.execute_core(
            delete(org_auto_join_optouts).where(
                org_auto_join_optouts.c.user_id == user_id,
                org_auto_join_optouts.c.org_id == org_id,
            )
        )


async def org_roster(admin_db: "Database", org_id: str) -> list[dict]:  # REQ-042, REQ-1592
    """The people who belong to ``org_id``: each membership row with the profile it names.

    Membership is admin-plane, so this is the control plane's answer to who is in the org. Two
    surfaces read it under different rights: the team page (user_management, which adds what each
    person may do) and the glossary's author/expert picker (glossary_rw, which needs only who they
    are) -- so the query lives here once and each route decides what of it to return.
    """
    async with admin_db.acquire() as conn:
        result = await conn.execute_core(
            select(
                user_org_memberships.c.user_id,
                user_profiles.c.email,
                user_profiles.c.display_name,
                user_profiles.c.provider,
                user_org_memberships.c.created_at,
            )
            .select_from(
                user_org_memberships.outerjoin(
                    user_profiles,
                    user_profiles.c.user_id == user_org_memberships.c.user_id,
                )
            )
            .where(user_org_memberships.c.org_id == org_id)
            .order_by(user_org_memberships.c.user_id)
        )
        return [dict(r._mapping) for r in result.fetchall()]


async def org_admin_user_ids(model_db: "Database") -> set[str]:  # REQ-1302
    """Every user holding org_admin in the schema ``model_db`` is scoped to.

    The tenant plane is the authority on who administers an org — a control-plane membership row
    says only that the person belongs to it.
    """
    async with model_db.acquire() as conn:
        result = await conn.execute_core(
            select(user_role_assignments.c.user_id).where(
                user_role_assignments.c.role_id == ORG_ADMIN_ROLE, grant_in_force()
            )
        )
        return {r[0] for r in result.fetchall()}


class LastOrgAdminError(Exception):  # REQ-1302
    """Raised when an act would leave an org with zero org_admins."""

    def __init__(self, org_id: str, user_id: str):
        self.org_id = org_id
        self.user_id = user_id
        super().__init__(
            f"{user_id} is the last org_admin of {org_id}. Promote another org_admin first, or "
            f"delete the organization."
        )


async def assert_not_last_org_admin(  # REQ-1302
    model_db: "Database", user_id: str, org_id: str
) -> None:
    """Raise LastOrgAdminError if removing ``user_id``'s org_admin authority would orphan the org.

    Applies identically to revocation, offboarding and voluntary departure — all three are ordinary
    administrative acts. Org deletion is not: it is a confirmed destruction (REQ-1300) and bypasses
    this check deliberately.
    """
    admins = await org_admin_user_ids(model_db)
    if user_id in admins and len(admins) == 1:
        raise LastOrgAdminError(org_id, user_id)


async def suspend_token_access(  # REQ-2076
    admin_db: "Database", *, user_id: str, org_id: str, reason: str
) -> bool:
    """Suspend ``user_id``'s token access to ``org_id`` -- MCP and the non-HTTP transports refuse
    their IdP-signed credentials -- until an administrator lifts it. Returns False when they hold
    no membership, or it is already suspended."""
    async with admin_db.acquire() as conn:
        result = await conn.execute_core(
            update(user_org_memberships)
            .where(
                user_org_memberships.c.user_id == user_id,
                user_org_memberships.c.org_id == org_id,
                user_org_memberships.c.token_access_suspended_at.is_(None),
            )
            .values(
                token_access_suspended_at=datetime.now(timezone.utc),
                token_access_suspended_reason=reason,
            )
        )
    return result.rowcount > 0


async def lift_token_access_suspension(  # REQ-2076
    admin_db: "Database", *, user_id: str, org_id: str
) -> bool:
    """Lift ``user_id``'s token-access suspension in ``org_id``. Returns False when there is none."""
    async with admin_db.acquire() as conn:
        result = await conn.execute_core(
            update(user_org_memberships)
            .where(
                user_org_memberships.c.user_id == user_id,
                user_org_memberships.c.org_id == org_id,
                user_org_memberships.c.token_access_suspended_at.is_not(None),
            )
            .values(token_access_suspended_at=None, token_access_suspended_reason=None)
        )
    return result.rowcount > 0


async def token_access_suspended(  # REQ-2076
    admin_db: "Database", *, user_id: str, org_id: str
) -> bool:
    """Whether ``user_id``'s token access to ``org_id`` is suspended."""
    async with admin_db.acquire() as conn:
        row = (
            await conn.execute_core(
                select(user_org_memberships.c.token_access_suspended_at).where(
                    user_org_memberships.c.user_id == user_id,
                    user_org_memberships.c.org_id == org_id,
                )
            )
        ).fetchone()
    return row is not None and row[0] is not None


async def suspended_principals(admin_db: "Database", org_id: str) -> list[dict]:  # REQ-2076
    """Every member of ``org_id`` whose token access is suspended, newest first."""
    async with admin_db.acquire() as conn:
        rows = (
            await conn.execute_core(
                select(
                    user_org_memberships.c.user_id,
                    user_org_memberships.c.token_access_suspended_at,
                    user_org_memberships.c.token_access_suspended_reason,
                ).where(
                    user_org_memberships.c.org_id == org_id,
                    user_org_memberships.c.token_access_suspended_at.is_not(None),
                )
            )
        ).fetchall()
    out = [dict(r._mapping) for r in rows]
    out.sort(key=lambda r: r["token_access_suspended_at"], reverse=True)
    return out


class AdminTrailOfAnotherOrg(RuntimeError):  # REQ-2087, REQ-1303
    """An administrative-trail entry about one org handed the model store of another."""

    def __init__(self, org_id: str, store_org_id: str) -> None:
        self.org_id = org_id
        self.store_org_id = store_org_id
        super().__init__(
            f"an administrative-trail entry about org {org_id!r} was given the model store of "
            f"org {store_org_id!r}; the entry is written to the trail of the org it is about"
        )


async def record_admin_action(  # REQ-1303, REQ-1308, REQ-2087
    model_db: "Database",
    *,
    org_id: str,
    action: str,
    actor_id: str,
    subject_id: str,
    detail: dict,
) -> None:
    """Append an entry to the administrative trail of ``org_id``, the org the act is about.

    ``model_db`` is that org's model store: the entry belongs to the org the act was performed
    against, so a platform_admin's intervention is visible there afterward rather than only on the
    platform. A store that holds another org's model is refused (:class:`AdminTrailOfAnotherOrg`).
    The detail is redacted with ``org_id``'s rules (REQ-2087: an org's rules apply to the text it
    produced, its audit entries among them), not the rules of whichever org the actor is bound to.
    """
    from provisa.security.redaction import redact_value

    # A handle built without a model plane (``Database.model`` is None) names no org to compare.
    plane = model_db.model
    if plane is not None and plane.org_id != org_id:
        raise AdminTrailOfAnotherOrg(org_id, plane.org_id)
    async with model_db.acquire() as conn:
        await conn.execute_core(
            insert(admin_audit_log).values(
                action=action,
                actor_id=actor_id,
                subject_id=subject_id,
                detail=redact_value(detail, org_id),
            )
        )


async def remove_from_org(  # REQ-1305
    admin_db: "Database", model_db: "Database", user_id: str, org_id: str
) -> bool:
    """Remove ``user_id`` from ``org_id`` in BOTH planes. Returns whether a membership row existed.

    The tenant-plane assignments must go with the membership: leaving them behind means re-adding
    the person silently restores every privilege they previously held. ``model_db`` must be scoped
    to ``org_<org_id>``.

    REQ-1263: the user's personal access tokens for this org are revoked with the membership. A PAT
    outlives any session, so leaving one alive would let a removed member keep reading the org until
    the token's own expiry.

    REQ-1251: a request to join they made before the membership is closed with it, so approving it
    later cannot seat them again.
    """
    from provisa.auth.pat import PersonalAccessTokenStore
    from provisa.core.repositories.org_join_request import close_open_requests

    await PersonalAccessTokenStore(admin_db).revoke_all_for_user_in_org(
        user_id=user_id, org_id=org_id
    )
    async with model_db.acquire() as conn:
        await conn.execute_core(
            delete(user_role_assignments).where(user_role_assignments.c.user_id == user_id)
        )
    async with admin_db.acquire() as conn, conn.transaction():
        result = await conn.execute_core(
            delete(user_org_memberships).where(
                user_org_memberships.c.user_id == user_id,
                user_org_memberships.c.org_id == org_id,
            )
        )
        removed = result.rowcount > 0
        if removed:
            await close_open_requests(conn, user_id, org_id=org_id)
    return removed


class AccountRemovalRefused(Exception):  # REQ-1302, REQ-1307
    """An account that may not be removed yet, and why. ``reason`` is ``"last_org_admin"`` —
    ``orgs`` names every org the person is the only org_admin of — or ``"last_platform_admin"``.
    Nothing was removed. The route words the refusal for whoever asked."""

    def __init__(self, user_id: str, reason: str, orgs: list[str] | None = None) -> None:
        self.user_id = user_id
        self.reason = reason
        self.orgs = orgs or []
        if reason == "last_org_admin":
            message = f"{user_id} is the last org_admin of: {', '.join(self.orgs)}"
        else:
            message = f"{user_id} is the last platform_admin of this deployment"
        super().__init__(message)


async def remove_account(  # REQ-1307, REQ-1312, REQ-1918
    admin_db: "Database", platform_db: "Database", user_id: str, *, model_db_of, record_db_of
) -> dict:
    """Remove a person's account from the deployment: THE removal, for the person themselves
    and for an administrator who holds the cross-org right.

    Refused (:class:`AccountRemovalRefused`) while they are the last org_admin of any org — every
    such org is named, not only the first — or the last platform_admin of the deployment. When
    it may go: they leave every org in both planes (their tokens for each are revoked with the
    membership), their profile, credential row and SCRAM verifier are deleted, as are each of
    those orgs' own copies of who they are (its user directory entry, the attributes it records
    and their identity provider's claims), and every remaining reference to their id — orgs
    and invites they created or used, audit entries — carries a tombstone instead. Audit
    entries are never deleted. The orgs and everything registered in them stay: they are the
    org's, not the person's.

    ``platform_db`` is the model store that holds the platform_admin assignments;
    ``model_db_of`` returns one org's model store (its role assignments and admin trail) and
    ``record_db_of`` its record in this region (its query audit entries) — REQ-1919/1922.
    """
    from provisa.auth.scram_store import delete_verifier
    from provisa.core.repositories.org_join_request import close_open_requests
    from provisa.core.schema_admin import (
        erased_accounts as erased,
        local_users,
        org_invites,
        org_join_requests,
        user_profiles,
        user_sign_ins,
    )
    from provisa.core.schema_org import (
        query_audit_log,
        query_audit_start,
        user_attributes,
        user_directory,
        user_idp_attributes,
        user_idp_roles,
    )

    async with admin_db.acquire() as conn:
        result = await conn.execute_core(
            select(user_org_memberships.c.org_id).where(user_org_memberships.c.user_id == user_id)
        )
        member_org_ids = sorted(r[0] for r in result.fetchall())

    model_dbs = {}
    blocking: list[str] = []
    for org_id in member_org_ids:
        model_dbs[org_id] = await model_db_of(org_id)
        admins = await org_admin_user_ids(model_dbs[org_id])
        if user_id in admins and len(admins) == 1:
            blocking.append(org_id)
    if blocking:
        raise AccountRemovalRefused(user_id, "last_org_admin", blocking)

    # The deployment must not be left without a platform administrator either (REQ-1299).
    from provisa.core.platform_admins import platform_admin_user_ids

    if await platform_admin_user_ids(admin_db, platform_db) == {user_id}:
        raise AccountRemovalRefused(user_id, "last_platform_admin")

    for org_id in member_org_ids:
        await remove_from_org(admin_db, model_dbs[org_id], user_id, org_id)

    tombstone = tombstone_id(user_id)
    async with admin_db.acquire() as conn:
        # First, so a record entered from here on takes the tombstone, and one entered before is
        # there to be given it below. An id removed before, and registered again, is removed again.
        await conn.execute_core(delete(erased).where(erased.c.tombstone == tombstone))
        await conn.execute_core(insert(erased).values(tombstone=tombstone, erased_at=func.now()))
        # Tombstone rather than NULL: org_invites.created_by is NOT NULL, and a dangling id is
        # worse than an explicit one. The row stays referentially intact and stops naming anyone.
        await conn.execute_core(
            update(orgs).where(orgs.c.created_by == user_id).values(created_by=tombstone)
        )
        await conn.execute_core(
            update(org_invites)
            .where(org_invites.c.created_by == user_id)
            .values(created_by=tombstone)
        )
        await conn.execute_core(
            update(org_invites).where(org_invites.c.used_by == user_id).values(used_by=tombstone)
        )
        # REQ-1251: a request to join left open would seat an account that no longer exists.
        await close_open_requests(conn, user_id)
        requests = org_join_requests.c
        await conn.execute_core(
            update(org_join_requests).where(requests.user_id == user_id).values(user_id=tombstone)
        )
        await conn.execute_core(
            update(org_join_requests)
            .where(requests.decided_by == user_id)
            .values(decided_by=tombstone)
        )
        await conn.execute_core(delete(user_profiles).where(user_profiles.c.user_id == user_id))
        await conn.execute_core(delete(user_sign_ins).where(user_sign_ins.c.user_id == user_id))
        await conn.execute_core(delete(local_users).where(local_users.c.id == user_id))
    # REQ-1394: the verifier outlives no user. Left behind it would keep a deleted name negotiable
    # over pgwire and would collide with the next user given that username.
    await delete_verifier(admin_db, user_id)
    # Audit attributions carry the tombstone too. Audit entries are NEVER deleted (REQ-1312) — a
    # trail that erases on request is not a trail.
    for org_id in member_org_ids:
        # The record is this region's (record_db); the admin trail is the org's (model_db).
        async with (await record_db_of(org_id)).acquire() as conn:
            for entries in (query_audit_log, query_audit_start):
                await conn.execute_core(
                    update(entries).where(entries.c.user_id == user_id).values(user_id=tombstone)
                )
        async with model_dbs[org_id].acquire() as conn:
            # The org's own copies of who they are (REQ-1439, REQ-1382, REQ-1383) go with the
            # profile: a name and email left in user_directory would still label every audit row
            # the tombstone was meant to stop identifying them on.
            for identity in (
                user_directory,
                user_attributes,
                user_idp_attributes,
                user_idp_roles,
            ):
                await conn.execute_core(delete(identity).where(identity.c.user_id == user_id))
            await conn.execute_core(
                update(admin_audit_log)
                .where(admin_audit_log.c.actor_id == user_id)
                .values(actor_id=tombstone)
            )
            await conn.execute_core(
                update(admin_audit_log)
                .where(admin_audit_log.c.subject_id == user_id)
                .values(subject_id=tombstone)
            )
    # REQ-2293: the platform's trail (the deployment org's, platform_db) records acts on orgs the
    # person need not belong to -- an org they deleted is in no org's trail but this one.
    async with platform_db.acquire() as conn:
        await conn.execute_core(
            update(admin_audit_log)
            .where(admin_audit_log.c.actor_id == user_id)
            .values(actor_id=tombstone)
        )
        await conn.execute_core(
            update(admin_audit_log)
            .where(admin_audit_log.c.subject_id == user_id)
            .values(subject_id=tombstone)
        )
    return {"deleted": user_id, "tombstone": tombstone, "left_orgs": member_org_ids}


async def erased_accounts(
    admin_db: "Database", user_ids: "set[str]"
) -> "dict[str, datetime]":  # REQ-1312
    """Which of ``user_ids`` were removed (:func:`remove_account`), and when, the last time."""
    from provisa.core.schema_admin import erased_accounts as erased

    by_tombstone = {tombstone_id(user_id): user_id for user_id in user_ids}
    found: dict[str, datetime] = {}
    async with admin_db.acquire() as conn:
        # A statement takes no more than 65,535 values.
        for some in batched(by_tombstone, 10_000):
            result = await conn.execute_core(
                select(erased.c.tombstone, erased.c.erased_at).where(erased.c.tombstone.in_(some))
            )
            found.update({by_tombstone[tombstone]: at for tombstone, at in result.fetchall()})
    return found


_TOMBSTONE = "deleted-user-"


def tombstone_id(user_id: str) -> str:  # REQ-1312
    """The opaque token replacing a deleted user's id in rows that must stay referentially intact.

    Derived by hash rather than randomly so every reference to one deleted account collapses to the
    same token — the record still shows that one person did these things, without saying who. It is
    one-way: the digest cannot be turned back into the id.

    query_audit_log's no_update_audit rule (provisa/audit/query_log.py) computes this same token
    in SQL: the one UPDATE it lets through is a user_id going to its tombstone. Change both.
    """
    return _TOMBSTONE + hashlib.sha256(user_id.encode("utf-8")).hexdigest()[:16]


def is_tombstone(user_id: str) -> bool:  # REQ-1312
    """Whether ``user_id`` is a removed account's :func:`tombstone_id`, not a person's id."""
    return user_id.startswith(_TOMBSTONE)


def notify_org_ready(org_id: str, user_id: str) -> None:  # REQ-1266
    """Notify the creator that their org finished provisioning.

    In-app notification is the poll endpoint reading ``orgs.provisioning_state``; this seam is the
    future email hook (a provider integration replaces the log line). Kept synchronous and
    side-effect-light so the provisioning task can call it inline after flipping to ``ready``.
    """
    log.info("org %s provisioned and ready — notifying creator %s", org_id, user_id)


# REQ-1308: a user may not change their own role, on ANY protocol. Self-elevation is the whole
# reason role assignment is an administrative act; a user who can grant themselves a role has no
# role. Enforced server-side at every mutation site rather than hidden in a UI, because the UI is
# not the only client.
SELF_ROLE_CHANGE_MESSAGE = "A user cannot change their own role. Ask another administrator."


def is_self_role_change(actor_id: str | None, subject_id: str) -> bool:
    """Whether an actor is attempting to alter their own role assignment.

    ``actor_id`` is None in dev/no-auth mode, where there is no authenticated identity to protect
    and every request is already the operator's own — the rule does not apply.
    """
    return actor_id is not None and actor_id == subject_id
