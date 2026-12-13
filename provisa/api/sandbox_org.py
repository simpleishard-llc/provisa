# Copyright (c) 2026 Kenneth Stott
# Canary: 9c4a71e8-5b60-42df-a0d7-3f18b6e2c541
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The hosted platform's own sandbox org, built at startup (REQ-1598).

The public "Try it Out" invite (REQ-1594/REQ-1595) is an invite INTO an org, and the org it names is
``sandbox``. An org a visitor is admitted to cannot be one an operator remembered to create by hand:
the invite is on the sign-in page of every deployment of the hosted platform, and a deployment whose
sandbox org is missing serves a redemption that fails. So it is seeded the way the bootstrap org is
-- by startup, idempotently, on every boot.

It is an ORDINARY org otherwise: the same ``provision_org`` build every self-service org gets, the
demo data set seeded into it (an empty sandbox is nothing to try), the shared engine lane, and the
Starter plan's ceilings. What it is NOT is a sold one -- nobody buys the sandbox, so the checkout
gate a commercial deployment puts in front of org creation (REQ-1476) is not in this path, and the
plan is set through the commerce seam rather than left at the trial a subscription would open.

REQ-1599 adds the operator's own way in. The sandbox is a tenant org like any other, and
platform_admin confers NOTHING inside a tenant org -- it is stripped there (REQ-1297) and everyone,
operators included, is confined to orgs they are a member of (REQ-1327). So the deployment's
administrators are seated in it the ordinary way, with a membership and a role granted inside its
schema.

The public invite itself is seeded the same way, with the one token the marketing site links. An
invite minted by hand is an invite a reset deletes: on 2026-11-16 a deploy wiped ``org_invites`` and
the site's link answered "Invite not found". So every boot writes it back, terms and all.
"""

# Requirements: REQ-1598, REQ-1599, REQ-2006

from __future__ import annotations

import concurrent.futures
import datetime
import logging

from sqlalchemy import select, update

from provisa.core.schema_admin import orgs

log = logging.getLogger(__name__)

SANDBOX_ORG_ID = "sandbox"
SANDBOX_ORG_NAME = "Sandbox"

#: The token of the public "Try it Out" invite: the one the marketing site links
#: (site/index.html, site/how-it-works.html, site/why/*.html). Fixed, because the site is static and
#: a token minted per deployment is one the site does not carry.
SANDBOX_PUBLIC_INVITE_TOKEN = "eca0374b-fce8-45bd-8347-5f9d6e7931c3"
#: The published demo the public invite opens (REQ-2006): a sandbox of it needs no account. Its
#: model is the standard demo's, which the sandbox org is seeded with.
SANDBOX_PUBLIC_INVITE_DEMO = "starthere"
#: A visitor's environment is reaped after this much disuse (REQ-1600).
SANDBOX_INVITE_IDLE_TTL_SECONDS = 86400
#: Who issued it: the deployment, which is no account. ``created_by`` is NOT NULL, and REQ-1308
#: refuses a user redeeming an invite they issued, so it names something no user id is.
SANDBOX_INVITE_ISSUER = "deployment"
#: How far out each boot moves its expiry. Configuration does not expire; the column needs a date.
_SANDBOX_INVITE_LIFETIME = datetime.timedelta(days=36500)


def demo_opened_by(invite_token: str) -> str | None:
    """The demo an invitation opens a one-off sandbox of, with no account (REQ-2006): the public
    invite's. None for every other invitation, which is redeemed by an account."""
    if invite_token == SANDBOX_PUBLIC_INVITE_TOKEN:
        return SANDBOX_PUBLIC_INVITE_DEMO
    return None


async def ensure_sandbox_org(pool) -> str:
    """Seed and build the sandbox org if this boot does not already find it ready.

    Returns what the boot did: ``"ready"`` when the org was already built and only its
    administrators were reconciled (REQ-1599), or ``"building"`` when provisioning was spawned. Any state other than ready is
    rebuilt -- a row left at ``provisioning`` is a process that died mid-build, and a row at
    ``awaiting_checkout`` or ``failed`` is an org the platform still owes its visitors. The
    build is the create path's own background task, so startup does not wait on a Trino shard
    waking; ``provisioning_state`` is where its progress is read.
    """
    from provisa.core.commerce import entitle_starter

    ready = False
    async with pool.acquire() as conn:
        result = await conn.execute_core(
            select(orgs.c.provisioning_state).where(orgs.c.id == SANDBOX_ORG_ID)
        )
        row = result.fetchone()
        if row is None:
            await conn.execute_core(
                orgs.insert().values(
                    id=SANDBOX_ORG_ID,
                    name=SANDBOX_ORG_NAME,
                    created_by=None,
                    provisioning_state="provisioning",
                    seeded_demo=True,
                )
            )
        elif row[0] == "ready":
            ready = True
        else:
            await conn.execute_core(
                update(orgs)
                .where(orgs.c.id == SANDBOX_ORG_ID)
                .values(provisioning_state="provisioning", provisioning_error=None)
            )

    # After the org row, which it references; before any build, which a visitor does not wait for:
    # a redemption that arrives mid-build is answered by the org's own provisioning state.
    await ensure_public_invite(pool)

    if ready:
        # REQ-1599: nothing to build, but an administrator conferred before this org existed is
        # still owed a seat in it, and this boot is where they get one.
        await seat_platform_admins(pool)
        return "ready"

    await entitle_starter(pool, SANDBOX_ORG_ID)
    _spawn_build(pool)
    log.info("sandbox org %s: provisioning", SANDBOX_ORG_ID)
    return "building"


async def ensure_public_invite(pool) -> None:
    """Write the public sandbox invite with its configured terms, whatever this boot finds.

    Absent (a reset deleted it) is re-created; present has its terms put back, so neither an edit
    nor an expiry outlives a boot. ``uses`` and the last redemption are history and are kept.
    The terms are the open per-visitor invitation REQ-1594/REQ-1595 describe: the ``sandbox`` role,
    a fresh environment per visitor deployed from prod, no ceiling on redemptions.
    """
    from provisa.core.environments import PROD
    from provisa.core.org_invite import ENV_POLICY_PER_VISITOR, SANDBOX_ROLE
    from provisa.core.schema_admin import org_invites

    terms = {
        "token": SANDBOX_PUBLIC_INVITE_TOKEN,
        "org_id": SANDBOX_ORG_ID,
        "role_id": SANDBOX_ROLE,
        "email": None,
        "created_by": SANDBOX_INVITE_ISSUER,
        "expires_at": datetime.datetime.now(tz=datetime.timezone.utc) + _SANDBOX_INVITE_LIFETIME,
        "max_uses": None,
        "env_policy": ENV_POLICY_PER_VISITOR,
        "env_ttl_seconds": SANDBOX_INVITE_IDLE_TTL_SECONDS,
        "env_name": PROD,
    }
    async with pool.acquire() as conn:
        await conn.upsert(org_invites, terms, index_elements=["token"])


# In-flight sandbox builds (REQ-1882: each runs on a background worker, not the caller's loop).
_build_tasks: set[concurrent.futures.Future[None]] = set()


def _spawn_build(pool) -> None:
    """Run the create path's own build, then seat the deployment's administrators in it.

    The seating is inside the task rather than after it because it needs a schema: an operator who
    claimed the platform-admin slot while this build was still running is seated by the line below
    when it finishes, and one who claims it afterwards is seated by the conferral itself. Between
    them there is no boot on which an administrator is left outside the org.
    """
    from provisa.api.admin.orgs_router import _provision_org_task

    async def _build() -> None:
        # created_by is None: the sandbox org has no owner account to grant org_admin to. Its
        # ordinary members arrive by redeeming the open invite, and the role that invite carries is
        # ``sandbox`` (REQ-1597).
        await _provision_org_task(SANDBOX_ORG_ID, True, None, False)
        await seat_platform_admins(pool)

    from provisa.core.connection_loop import spawn_background

    task = spawn_background(_build(), name="sandbox-org-build")
    _build_tasks.add(task)
    task.add_done_callback(_build_tasks.discard)


async def seat_platform_admins(pool) -> int:
    """Seat every platform_admin of this deployment in the sandbox org as its org_admin (REQ-1599).

    An operator answering for what the "Try it Out" link shows a stranger could not open the org it
    admits them to: platform_admin is a control-plane role that holds no data capability in any
    tenant org, and the sandbox is a tenant org. The right they need is therefore the ordinary one
    -- membership on the control plane, a role inside the sandbox's own schema -- and the role is
    ``org_admin`` rather than ``sandbox``, because an operator has to reach the environments, the
    members and the settings a visitor's role deliberately withholds (REQ-1597).

    Unpinned, unlike a visitor's membership: the pin (REQ-1596) is what confines a stranger to the
    environment minted for them, and an operator is not a stranger.

    Returns how many administrators were seated. Zero when the sandbox org is not ready -- a
    deployment that has none has no operator to seat there either, and one still building is
    seated by :func:`_spawn_build` the moment its schema exists.
    """
    from provisa.api.app import ensure_org_runtime, state
    from provisa.core.request_context import reset_current_org, set_current_org
    from provisa.core.org_membership import JOINED_VIA_ADMIN, grant_org_admin
    from provisa.auth.role_grants import in_force as grant_in_force
    from provisa.core.schema_org import user_role_assignments
    from provisa.security.rights import PLATFORM_ADMIN_ROLE

    async with pool.acquire() as conn:
        result = await conn.execute_core(
            select(orgs.c.provisioning_state).where(orgs.c.id == SANDBOX_ORG_ID)
        )
        row = result.fetchone()
    if row is None or row[0] != "ready":
        return 0

    # The assignments live in the ROOT org's schema: platform_admin is only ever conferred there
    # (an invitation carrying it is refused for any other org), so that one schema is the whole
    # list of this deployment's administrators.
    # Named, not routed by the request: this runs on the bootstrap claim, which is bound to no
    # org, and from the sandbox's own build (#187).
    root_db = state.platform_model_db
    if root_db is None:
        raise RuntimeError(
            "The sandbox org is ready, so the root org's tenant plane is up — "
            "reading its platform_admin assignments cannot find it unbound"
        )
    async with root_db.acquire() as conn:
        result = await conn.execute_core(
            select(user_role_assignments.c.user_id).where(
                user_role_assignments.c.role_id == PLATFORM_ADMIN_ROLE, grant_in_force()
            )
        )
        admins = sorted({r[0] for r in result.fetchall()})
    if not admins:
        return 0

    rt = await ensure_org_runtime(SANDBOX_ORG_ID)
    if rt.model_db is None:
        raise RuntimeError(f"The sandbox org is ready but {SANDBOX_ORG_ID} has no runtime")
    token = set_current_org(SANDBOX_ORG_ID)
    try:
        for user_id in admins:
            await grant_org_admin(
                pool, rt.model_db, user_id, SANDBOX_ORG_ID, joined_via=JOINED_VIA_ADMIN
            )
    finally:
        reset_current_org(token)
    from provisa.api.effective_rows import record_people

    await record_people(SANDBOX_ORG_ID, admins)
    log.info("sandbox org %s: seated %d platform admin(s)", SANDBOX_ORG_ID, len(admins))
    return len(admins)


async def reseat_after_conferral(pool) -> None:
    """Reconcile the sandbox's administrators after any role conferral (REQ-1599).

    Called from every path that confers a role, so an administrator created between boots reaches
    the sandbox on the conferral rather than on the next restart. It does not ask WHICH role was
    just granted -- that would be a gate on a role name (REQ-1337), and the answer is already in
    the assignments :func:`seat_platform_admins` reads. Idempotent, and a no-op for a deployment
    with no sandbox org.
    """
    await seat_platform_admins(pool)
