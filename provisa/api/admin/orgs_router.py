# Copyright (c) 2026 Kenneth Stott
# Canary: 3261cf5c-c973-44c1-90d4-153d9fdc0026
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Superadmin CRUD endpoints for orgs and org membership."""

# Requirements: REQ-042, REQ-059, REQ-060, REQ-125

from __future__ import annotations

import asyncio
import concurrent.futures
import logging
import re
from contextlib import contextmanager

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel
from sqlalchemy import and_, delete as _delete, func, select, update

from provisa.core import model_change
from provisa.api.admin.last_platform_admin import is_root_org, refuse_last_platform_admin
from provisa.api.errors import ApiError
from provisa.core.connection_loop import spawn_background
from provisa.core.database import Database

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from provisa.api.admin.env_rights import EnvRights
    from provisa.api.org_runtime import OrgRuntime
from provisa.core import settings_registry as _settings
from provisa.core.org_ids import is_org_id
from provisa.core.redis_location import redis_url as _redis_url
from provisa.core.org_membership import (
    JOINED_VIA_ADMIN,
    JOINED_VIA_CREATED,
    membership_values,
)
from provisa.core.schema_admin import (
    AWAITING_CHECKOUT,
    orgs,
    user_org_memberships,
    user_profiles,
)
from provisa.api.admin._platform_guard import (
    is_anonymous,
    platform_rights,
    refuse_token_for_another_env,
    request_identity,
)
from provisa.security.rights import can_act_cross_org

log = logging.getLogger(__name__)

router = APIRouter(prefix="/admin/orgs", tags=["admin"])

# Strong refs to in-flight provisioning tasks so the event loop does not GC them mid-run.
# In-flight org builds (REQ-1882: each runs on a background worker, not the request's loop).
_provisioning_tasks: set[concurrent.futures.Future[None]] = set()


def _acts_cross_org(request: Request) -> bool:  # REQ-1297, REQ-1337
    """Whether the caller acts with ``cross_org``, read by :func:`platform_rights` from the roles
    the request ACTS as (REQ-1602), never every role held."""
    identity = getattr(request.state, "identity", None)
    return identity is not None and can_act_cross_org(platform_rights(identity))


def _require_platform_admin(request: Request) -> None:  # REQ-042, REQ-125, REQ-1297
    """Raise 403 unless the caller acts with ``cross_org`` — the right over org lifecycle
    (REQ-1337). Dev mode (no sign-in configured) is allowed."""
    if not is_anonymous(request) and not _acts_cross_org(request):
        raise ApiError(403, "orgs.platform_admin_required", "platform_admin required")


def _caller_user_id(request: Request) -> str | None:
    """The authenticated user id, or None in dev mode (no sign-in configured)."""
    if is_anonymous(request):
        return None
    return request_identity(request).user_id


async def _org_record_db(org_id: str) -> Database:  # REQ-1305, REQ-1922
    """The RECORD of ``org_<org_id>`` in this node's region (its query_audit_log), building the
    org runtime if needed. The process-global ``state.record_db`` points at whichever org the
    request resolved, so it is the wrong handle for acting on another org."""
    from provisa.api.app import ensure_org_runtime

    rt = await ensure_org_runtime(org_id)
    if rt.record_db is None:
        raise ApiError(
            409,
            "orgs.no_tenant_runtime",
            f"Org {org_id!r} has no tenant runtime — it may still be provisioning.",
            org=org_id,
        )
    return rt.record_db


async def _org_model_db(org_id: str) -> Database:  # REQ-1305, REQ-1919
    """The MODEL store of ``org_<org_id>`` (its roles and role assignments), building the org
    runtime if needed. The process-global ``state.model_db`` points at whichever org the request
    resolved, so it is the wrong handle for acting on another org."""
    from provisa.api.app import ensure_org_runtime

    rt = await ensure_org_runtime(org_id)
    if rt.model_db is None:
        raise ApiError(
            409,
            "orgs.no_tenant_runtime",
            f"Org {org_id!r} has no tenant runtime — it may still be provisioning.",
            org=org_id,
        )
    return rt.model_db


def _pool() -> Database:
    # Tenant control plane — used for org schema (de)provisioning. The deployment org's store,
    # named: these routes need no org named, so the request may be bound to none, and the
    # org-routed ``state.model_db`` then refuses ("No active org bound", #187).
    from provisa.api.app import state

    pool = state.platform_model_db
    assert pool is not None
    return pool


def _admin_pool() -> Database:
    # Platform control plane — orgs registry and org membership.
    from provisa.api.app import state

    assert state.admin_db is not None
    return state.admin_db


class CreateOrgBody(BaseModel):
    id: str
    name: str
    include_demo: bool = False
    # REQ-1268: optional regex an invitee's email must match to join (e.g. "@acme\\.com$").
    email_rule: str | None = None
    # REQ-1269: when true, any user whose email matches email_rule auto-joins with auto_join_role.
    auto_join: bool = False
    auto_join_role: str | None = None
    # REQ-1567: the author's explicit acceptance that a rule reaching past one exact domain may
    # admit people from outside the organization. Only the author knows whether the addresses the
    # rule would sweep in are their own subdivisions, so the risk is quantified here and consented
    # to there; a rule that needs this and does not carry it is refused rather than saved quietly.
    auto_join_risk_acknowledged: bool = False
    # REQ-1043/REQ-1067/REQ-1244: run this org on a dedicated federation-engine instance instead of
    # the shared/pooled engine. Pre-billing surface: the onboarding create-org checkbox.
    isolated_engine: bool = False


class RenameOrgBody(BaseModel):
    name: str


class OrgTierBody(BaseModel):  # REQ-1066
    """The org's subscription tier: one of the entitlement tiers, or null to clear it."""

    tier: str | None


class OrgPolicyBody(BaseModel):
    # REQ-1268/REQ-1269: join policy an org admin may edit after creation.
    email_rule: str | None = None
    auto_join: bool = False
    auto_join_role: str | None = None
    auto_join_risk_acknowledged: bool = False  # REQ-1567


# REQ-1567: why a rule is refused outright rather than shown to its author. Each of these admits a
# set no organization's membership could be, so there is nothing for an author to consent to.
_UNBOUNDED_REASONS = {
    "unbounded_no_rule": (
        "auto_join needs an email rule: without one every address matches, so anyone who signs up "
        "joins your org."
    ),
    "unbounded_no_domain": (
        "auto_join needs an email rule naming a domain you control. This one names no domain, so it "
        "matches addresses that merely contain the text — at any domain in the world."
    ),
    "unbounded_suffix": (
        "This auto-join rule is not anchored at the end of the domain, so it also matches addresses "
        "at domains that merely BEGIN with yours — acme.com.example.net is registered by whoever "
        r"wants it. End the rule with $ so it matches your domain and nothing after it."
    ),
}


def _validate_org_policy(
    email_rule: str | None,
    auto_join: bool,
    auto_join_role: str | None,
    risk_acknowledged: bool = False,
) -> None:
    """Reject an uncompilable email rule (REQ-1268) or auto_join without a role (REQ-1269)."""
    if email_rule is not None:
        try:
            re.compile(email_rule)
        except re.error as exc:
            raise ApiError(
                400, "orgs.invalid_email_rule", f"Invalid email rule: {exc}", error=str(exc)
            ) from exc
    if auto_join and not auto_join_role:
        raise ApiError(400, "orgs.auto_join_requires_role", "auto_join requires auto_join_role")
    if auto_join and auto_join_role:
        # REQ-1337: an auto-join is a grant nobody stands behind, so it cannot confer a platform
        # right (auto_join.join_org_automatically refuses it at the grant). Said here, where the
        # rule is written, rather than left for the first matching address to discover at sign-in.
        from provisa.api.app import state as _app_state
        from provisa.security.rights import carries_platform_right

        # Judged by the deployment org's definitions, where platform rights are conferred: an org
        # is created on a request bound to none (#187).
        if carries_platform_right(auto_join_role, _app_state.platform_roles):
            raise ApiError(
                403,
                "orgs.auto_join_role_carries_platform_right",
                f"role {auto_join_role!r} carries platform rights and cannot be an auto-join role",
                role=auto_join_role,
            )
        # REQ-1327 (amended 2026-11-16): an org administrator's role is granted only by a holder
        # of its rights, and an auto-join grants with none, so it never confers one. Judged by the
        # same definitions as the platform check above; the grant refuses it too.
        from provisa.api.admin._platform_guard import org_admin_refusal
        from provisa.security.rights import admin_role_grant_missing

        auto_join_rights = (_app_state.platform_roles.get(auto_join_role) or {}).get("capabilities")
        lacking = admin_role_grant_missing(auto_join_rights, ())
        if lacking:
            raise org_admin_refusal(lacking)
    if auto_join:
        # REQ-1477: auto-join treats a matching address as proof of belonging, which only holds for
        # a domain the org controls. A consumer mailbox is issued to anyone who asks for one.
        from provisa.core.org_membership import public_domain_matched_by

        domain = public_domain_matched_by(email_rule)
        if domain is not None:
            raise ApiError(
                400,
                "orgs.auto_join_public_domain",
                f"auto_join needs an email rule limited to a domain you control — this one "
                f"matches {domain}.",
                domain=domain,
            )
        # REQ-1567: how far past its own domains the rule actually reaches. The rule is a regex
        # matched with re.search, so an unanchored fragment admits every address CONTAINING it —
        # and everyone it admits arrives holding the org's default role.
        from provisa.core.auto_join_rules import rule_risk

        risk = rule_risk(email_rule)
        if risk.refusal is not None:
            raise ApiError(
                400,
                "orgs.auto_join_rule_unbounded",
                _UNBOUNDED_REASONS[risk.refusal],
                reason=risk.refusal,
            )
        if risk.needs_acknowledgement and not risk_acknowledged:
            # Not refused: a firm genuinely receiving mail at eu.acme.com and acme.com.au writes a
            # rule that looks exactly like this. Only the author can tell those apart from a
            # stranger's domain, so they are shown what it admits and asked to accept it.
            admits = ", ".join(risk.admits)
            raise ApiError(
                400,
                "orgs.auto_join_breadth_unacknowledged",
                "Review this auto-join rule carefully or you may admit people from outside your "
                f"organization: besides {', '.join(risk.domains)}, it also accepts addresses such "
                f"as {admits}. Anyone at a domain you do not control could then join your org "
                "automatically. Confirm you accept that risk to save it.",
                admits=admits,
                domains=", ".join(risk.domains),
            )


async def _reject_duplicate_auto_join(
    email_rule: str | None, auto_join: bool, *, exclude_org_id: str | None = None
) -> None:
    """REQ-1567: no two orgs may auto-join on the same criteria.

    Two orgs claiming the same addresses is not a policy either of them can express: every person
    the rule matches belongs to both by the same evidence, so whichever org the resolver happened to
    read first would take them, and the other would silently never see them. The claim is therefore
    exclusive — the second org to ask for it is refused and told which org holds it, so the person
    can go and ask that org for an invite instead of writing a rule that will not work.

    Compared against orgs that have auto_join ON: a rule stored with auto-join off claims nobody,
    and REQ-1268 still uses it as an invite filter, which two orgs may share harmlessly.
    """
    if not auto_join or email_rule is None:
        return
    conditions = [orgs.c.auto_join.is_(True), orgs.c.email_rule == email_rule]
    if exclude_org_id is not None:
        conditions.append(orgs.c.id != exclude_org_id)
    async with _admin_pool().acquire() as conn:
        result = await conn.execute_core(select(orgs.c.id, orgs.c.name).where(and_(*conditions)))
        row = result.fetchone()
    if row is not None:
        raise ApiError(
            409,
            "orgs.auto_join_rule_taken",
            f"The organization {row[1]!r} already auto-joins everyone matching this rule. Two orgs "
            "cannot claim the same addresses — ask them for an invite, or narrow your rule to a "
            "domain only your organization uses.",
            org=row[0],
            org_name=row[1],
        )


# REQ-1309: the pattern lives in provisa.core.org_ids, because the hostname readers (REQ-1234,
# REQ-1276) must refuse to see an org in a label this validator would refuse to create.

# REQ-1309: each collides with the deployment's own org or with a reserved subdomain. Schema
# names beginning "pg_" and "information_schema" need no entry — the id pattern forbids the
# underscore they all contain, so they can never be chosen in the first place.
_RESERVED_ORG_IDS = frozenset({"root", "default", "public", "admin", "api", "www"})

# REQ-1311: a backstop against runaway or automated creation, not a product tier.
_MAX_ORGS_PER_USER = 100


def _validate_new_org_id(org_id: str) -> None:  # REQ-1309
    """Reject an org id that is not a legal schema name and subdomain, or that is reserved.

    Creation-time only: the id is immutable afterward (rename_org changes the display name alone),
    so this is the single point at which the value is ever chosen.
    """
    if not is_org_id(org_id):
        raise ApiError(
            400,
            "orgs.invalid_org_id",
            (
                f"Invalid org id {org_id!r}: 2-40 characters, lowercase letters and digits only, "
                "starting with a letter. The id becomes the database schema name and the subdomain, "
                "and cannot be changed later."
            ),
            org=org_id,
        )
    if org_id in _RESERVED_ORG_IDS:
        raise ApiError(
            400,
            "orgs.org_id_reserved",
            (
                f"Org id {org_id!r} is reserved. Reserved ids: "
                f"{', '.join(sorted(_RESERVED_ORG_IDS))}."
            ),
            org=org_id,
            reserved=", ".join(sorted(_RESERVED_ORG_IDS)),
        )
    from provisa.api.sandbox_tier import SANDBOX_PREFIX, is_sandbox_tier_org

    if is_sandbox_tier_org(org_id):
        # REQ-2006: the prefix names the sandbox tier's orgs, which only that tier creates.
        raise ApiError(
            400,
            "orgs.org_id_sandbox_prefix",
            f"Org id {org_id!r} begins {SANDBOX_PREFIX!r}, which is reserved for demo sandboxes.",
            org=org_id,
            prefix=SANDBOX_PREFIX,
        )


class AddMemberBody(BaseModel):
    user_id: str


@router.get("/")
async def list_orgs(request: Request):  # REQ-042, REQ-059
    refuse_token_for_another_env(request)  # REQ-1503: the platform's organizations
    _require_platform_admin(request)
    pool = _admin_pool()
    async with pool.acquire() as conn:
        result = await conn.execute_core(
            select(
                orgs.c.id,
                orgs.c.name,
                orgs.c.created_by,
                orgs.c.created_at,
                orgs.c.isolated_engine,
                orgs.c.tier,  # REQ-1066
            ).order_by(orgs.c.id)
        )
        rows = result.fetchall()
    return [dict(r._mapping) for r in rows]


async def _refresh_root_registry_view(*, dropping: str | None = None) -> None:  # REQ-1301
    """Rebuild root's org-registry view after the set of orgs changes.

    The view names each org's schema explicitly (org_admin holders are tenant-plane state, one
    table per org), so a new or removed org changes the statement, not just the rows it returns.
    Rebuilding it here is what keeps "who runs org acme" answerable the moment acme exists.
    ``dropping``: an org whose schema is dropped with the rebuild, in its transaction
    (refresh_org_registry_view).

    The view's registration (its row in root's registered_tables and its columns) is root's model,
    so the refresh is a change of root's model and commits as one (REQ-1524): it joins the scope
    its caller has open (a request, the sandbox reap, a provisioning that commits itself) and opens
    its own when called with none (destroy_org called on its own).
    """
    from provisa.api.app import state
    from provisa.core.request_context import reset_current_org, set_current_org
    from provisa.api.startup_seed import seed_org_registry_view

    token = set_current_org(state.org_id)
    try:
        label = (
            f"the org registry view no longer names {dropping}"
            if dropping is not None
            else "the org registry view refreshed"
        )
        async with model_change.scope(label):
            await seed_org_registry_view(dropping=dropping)
    finally:
        reset_current_org(token)


async def _drop_from_registry_view(org_id: str) -> None:  # REQ-1301
    """Take an org that is going out of root's registry view before its schema is dropped.

    A sandbox-tier org (a demo template, a visitor sandbox) was never in the view (amended
    2026-12-08), so its reap leaves the view as it is: deprovision_org drops its schema with nothing
    naming it. Any other org's schema goes in the transaction that makes the view without it
    (refresh_org_registry_view), so the view is never missing.
    """
    from provisa.core.org_ids import is_sandbox_tier_org

    if is_sandbox_tier_org(org_id):
        return
    await _refresh_root_registry_view(dropping=org_id)


async def on_its_region_lane(org_id: str, rt: "OrgRuntime") -> "OrgRuntime":  # REQ-1922
    """The org's runtime as provisioning leaves it: in a region deployment, built again on the lane
    its model names for this node's region -- the engine and store every later build of it runs on
    (``ensure_org_runtime``). The model names that lane only once the provisioning build has
    seeded it. An org that does not select this node's region is refused, as it is there."""
    from provisa.api.app import _region_lane_of, build_on_its_lane
    from provisa.api.app import state as _app_state
    from provisa.core.environments import PROD

    if await _region_lane_of(org_id, PROD) is None:
        return rt
    # The build this replaces stamped the schema's layout, so this one runs no DDL beside that
    # build's detached lifecycle wiring, which still reads it (app._set_up_org_schema).
    return await _app_state.org_registry.rebuild(org_id, lambda oid: build_on_its_lane(oid, None))


@model_change.commits_itself  # REQ-1524: commits the model it writes itself
async def _provision_org_task(
    org_id: str, include_demo: bool, created_by: str | None, isolated_engine: bool = False
) -> None:
    # REQ-1266: async provisioning. Runs the full Part-1 per-org build (schema + PG role + Redis ACL
    # + the queryable data-plane runtime), then grants the creator org_admin inside the new org's
    # schema, then flips provisioning_state. The one allowed catch: a failure is PERSISTED to
    # provisioning_error, never swallowed — the poll endpoint surfaces it.
    from pathlib import Path

    from provisa.api.app import build_org_runtime, state as _app_state
    from provisa.core.org_membership import grant_org_role, notify_org_ready
    from provisa.core.environments import org_schema
    from provisa.core.org_provisioning import provision_org, schema_exists

    try:
        if isolated_engine:
            # REQ-1416: the dedicated coordinator has to exist before build_org_runtime binds this
            # org's terminal at its hostname. A deployment that stands its per-org clusters up out
            # of band has no provisioner here — the endpoint template still resolves, and a
            # coordinator that never came up surfaces as this task failing, not as an org that
            # looks ready and answers nothing.
            from provisa.federation.isolated_provisioner import (
                provision_isolated_engine,
                provisioning_available,
            )

            if provisioning_available():
                # REQ-1449: the coordinator is built to the size the org's plan sells, resolved
                # through the commerce seam so the plan vocabulary stays in the plugin. None on a
                # deployment that sizes its engines itself.
                from provisa.core.commerce import engine_size_for_org

                size = await engine_size_for_org(_app_state, org_id)
                await provision_isolated_engine(org_id, size=size)

        schema_sql_path = Path(__file__).parent.parent.parent / "core" / "schema.sql"
        schema_sql = schema_sql_path.read_text() if schema_sql_path.exists() else ""
        # Whether the schema is made here, and so holds none of the built-in views its build's
        # seed makes: an org whose earlier provisioning failed, or a demo template left
        # provisioning by a stopped start, is provisioned again over the schema it has.
        provisioned = _pool().dialect == "postgresql" and not await schema_exists(
            _pool(), org_schema(org_id)
        )
        await provision_org(
            _pool(),
            schema_sql,
            org_id=org_id,
            redis_url=_redis_url(),
            redis_password=_settings.value("cache.redis_org_password"),
        )
        # REQ-1487: prod exists from the organization's creation, so its registry row is written
        # here beside the schema and the role rather than by a load. Every other environment's row
        # is written by the load that creates it (REQ-1488).
        from provisa.core.env_store import ensure_prod

        await ensure_prod(_admin_pool(), org_id, created_by)
        # REQ-1322: build under the registry's per-org lock, never by calling build_org_runtime
        # directly. Membership is granted synchronously at create, so the creator's very first
        # follow-up request (the status poll) already routes to this org and lazily builds it
        # through ensure_org_runtime. Two concurrent builds both replay the seeding DDL, the
        # second CREATE VIEW collides on pg_type, and provisioning fails with the org half-seeded
        # — the "parts of the demo data, and no meta/ops domains" failure.
        # REQ-1450: the shard placement is decided by the admin-plane row (server_default on
        # insert), so it is read back rather than assumed here — the shared lane is several shards
        # and a new org is not always on the first one.
        from provisa.api.app import _read_org_flags

        shard = (await _read_org_flags(org_id)).shard
        rt = await _app_state.org_registry.rebuild(
            org_id,
            lambda oid: build_org_runtime(
                oid,
                include_demo=include_demo,
                isolated_engine=isolated_engine,
                shard=shard,
                provisioned=provisioned,
            ),
        )
        # REQ-1922: the platform's default grant, so a self-serve org starts with a working
        # region; then the org is built on the lane it names for this node's region.
        from provisa.core.repositories.region import apply_default_grant

        assert rt.model_db is not None
        async with rt.model_db.acquire() as conn:
            await apply_default_grant(conn, _app_state.config.written.platform.default_grant)
        rt = await on_its_region_lane(org_id, rt)
        # The creator's org_admin role assignment lands in the org's own schema — possible only now
        # the schema + seeded org_admin row exist. Membership (admin plane) was granted synchronously.
        if created_by is not None:
            assert rt.model_db is not None
            from provisa.security.rights import DEPLOYMENT_GRANTER

            # The deployment seats the org's creator; see grant_org_admin for why that is its act.
            await grant_org_role(
                rt.model_db, created_by, "org_admin", granter_capabilities=DEPLOYMENT_GRANTER
            )
            from provisa.api.effective_rows import record_people

            await record_people(org_id, [created_by])
        # REQ-1524: the repository is created by the act that produces an organization, not lazily
        # by its first change, and with the same failure semantics as the schema — ensure_repo
        # raises, so an org whose repository could not be created does not reach "ready". Prod's
        # first commit is written here because the org already holds a model at this point (the
        # seeded domains, and the demo model when --demo asked for one): committing it now is what
        # makes the very first user edit a diff rather than the whole model appearing at once.
        from provisa.core.env_repo import ensure_repo, write_through
        from provisa.core.environments import PROD

        ensure_repo(org_id)
        assert rt.model_db is not None
        async with rt.model_db.acquire() as conn:
            await write_through(
                conn,
                _admin_pool(),
                org_id,
                PROD,
                org_schema(org_id),
                "provisioned",
                created_by,
            )
        # The registry view is refreshed BEFORE the row flips to ready: an org the root registry
        # cannot see is not finished provisioning, and flipping first would let a poller read
        # "ready" and then have the except-branch rewrite the same row to "failed".
        await _refresh_root_registry_view()
        async with _admin_pool().acquire() as conn:
            await conn.execute_core(
                update(orgs)
                .where(orgs.c.id == org_id)
                .values(provisioning_state="ready", provisioning_error=None)
            )
        if created_by is not None:
            notify_org_ready(org_id, created_by)
    except Exception as exc:  # persist-not-swallow (REQ-1266)
        log.exception("org provisioning failed for %s", org_id)
        async with _admin_pool().acquire() as conn:
            await conn.execute_core(
                update(orgs)
                .where(orgs.c.id == org_id)
                .values(provisioning_state="failed", provisioning_error=str(exc))
            )


@router.post("/")
async def create_org(body: CreateOrgBody, request: Request):  # REQ-042, REQ-059, REQ-701, REQ-1266
    # Self-service: any authenticated (non-anonymous) user may create an org and becomes its
    # org_admin. A deployment with no sign-in has nobody to own one, so its caller is refused; an
    # unsecured call that carries no identity at all registers an org no one created.
    identity = getattr(request.state, "identity", None)
    created_by = _caller_user_id(request)
    if identity is not None and created_by is None:
        raise ApiError(401, "orgs.auth_required_create", "Authentication required to create an org")
    refuse_token_for_another_env(request)  # REQ-1503: the account's act, not an environment's

    _validate_new_org_id(body.id)
    _validate_org_policy(
        body.email_rule, body.auto_join, body.auto_join_role, body.auto_join_risk_acknowledged
    )
    await _reject_duplicate_auto_join(body.email_rule, body.auto_join)
    if body.isolated_engine:
        # REQ-1416: accepting the request on a deployment that resolves no dedicated coordinator
        # would create an org whose every query dies at bind time. The same gate the commercial
        # engine-lane surface applies, applied at creation.
        from provisa.federation.engine import isolated_engine_available

        if not isolated_engine_available():
            raise ApiError(
                503,
                "orgs.isolated_engine_unavailable",
                "this deployment has no PROVISA_ISOLATED_ENGINE_HOST_TEMPLATE, so it cannot give "
                "an org a dedicated federation engine",
            )

    # REQ-1476: a commercial deployment sells the org — it is reserved here and built by the
    # subscription webhook. A self-hosted deployment has nothing to charge for, so it provisions
    # immediately, as it always has.
    from provisa.core.commerce import enabled as commerce_enabled, sweep_org_reservations

    gated = commerce_enabled()

    # Register the org immediately as "provisioning" and grant the creator membership synchronously
    # (admin plane) so they own it at once; the schema + data plane build in the background task.
    async with _admin_pool().acquire() as conn:
        await sweep_org_reservations(conn)
        if created_by is not None:
            # REQ-1311: cap creation per user. Deleted orgs are gone from the registry so they
            # cannot count; failed orgs are excluded explicitly (REQ-1315 — they hold no data and
            # the creator can retry or delete them).
            owned = await conn.execute_core(
                select(func.count())
                .select_from(orgs)
                .where(orgs.c.created_by == created_by, orgs.c.provisioning_state != "failed")
            )
            if (owned.scalar() or 0) >= _MAX_ORGS_PER_USER:
                raise ApiError(
                    409,
                    "orgs.limit_reached",
                    (
                        f"Organization limit reached: a single account may create at most "
                        f"{_MAX_ORGS_PER_USER} organizations. Delete one you no longer need to "
                        "create another."
                    ),
                    limit=_MAX_ORGS_PER_USER,
                )
        exists = await conn.execute_core(
            select(orgs.c.id, orgs.c.name, orgs.c.created_by, orgs.c.provisioning_state).where(
                orgs.c.id == body.id
            )
        )
        existing = exists.fetchone()
        if existing is not None:
            # REQ-1476: the creator coming back to a reservation of their own gets it back, so the
            # UI can resume the checkout it abandoned. Any other row is a taken id.
            record = dict(existing._mapping)
            if (
                record["provisioning_state"] == AWAITING_CHECKOUT
                and created_by is not None
                and record["created_by"] == created_by
            ):
                return record
            raise ApiError(409, "orgs.already_exists", "Org already exists")
        result = await conn.execute_core(
            orgs.insert()
            .values(
                id=body.id,
                name=body.name,
                created_by=created_by,
                provisioning_state=AWAITING_CHECKOUT if gated else "provisioning",
                seeded_demo=body.include_demo,
                email_rule=body.email_rule,
                auto_join=body.auto_join,
                auto_join_role=body.auto_join_role,
                isolated_engine=body.isolated_engine,
            )
            .returning(orgs.c.id, orgs.c.name, orgs.c.created_by, orgs.c.provisioning_state)
        )
        row = result.fetchone()
        if created_by is not None:
            await conn.upsert(
                user_org_memberships,
                membership_values(created_by, body.id, JOINED_VIA_CREATED),
                index_elements=["user_id", "org_id"],
                update_columns=[],
            )

    if not gated:
        _spawn_provisioning(body.id, body.include_demo, created_by, body.isolated_engine)
    return dict(row._mapping)


def _spawn_provisioning(
    org_id: str, include_demo: bool, created_by: str | None, isolated_engine: bool
) -> None:
    task = spawn_background(
        _provision_org_task(org_id, include_demo, created_by, isolated_engine),
        name=f"org-provision:{org_id}",
    )
    _provisioning_tasks.add(task)
    task.add_done_callback(_provisioning_tasks.discard)


async def begin_provisioning(org_id: str) -> bool:  # REQ-1476
    """Build a reserved org, now that it has been paid for.

    The commercial plugin's subscription webhook is the only caller: on a gated deployment this is
    the single path from a reservation to a built org. Returns False when the row is not a
    reservation — a webhook redelivery, or an org that some other path already built — so the
    caller can treat the second delivery as the no-op it is.
    """
    async with _admin_pool().acquire() as conn:
        result = await conn.execute_core(
            update(orgs)
            .where(orgs.c.id == org_id, orgs.c.provisioning_state == AWAITING_CHECKOUT)
            .values(provisioning_state="provisioning", provisioning_error=None)
            .returning(orgs.c.seeded_demo, orgs.c.created_by, orgs.c.isolated_engine)
        )
        row = result.fetchone()
    if row is None:
        return False
    record = dict(row._mapping)
    _spawn_provisioning(
        org_id, bool(record["seeded_demo"]), record["created_by"], bool(record["isolated_engine"])
    )
    return True


@router.get("/{org_id}/status")
async def org_status(org_id: str, request: Request):  # REQ-1266
    """Poll target for the onboarding UI, served to the org's creator and a platform admin.
    Everyone else gets one answer, whichever org the path names."""
    async with _admin_pool().acquire() as conn:
        result = await conn.execute_core(
            select(
                orgs.c.id,
                orgs.c.name,
                orgs.c.created_by,
                orgs.c.provisioning_state,
                orgs.c.provisioning_error,
                orgs.c.isolated_engine,
            ).where(orgs.c.id == org_id)
        )
        row = result.fetchone()
    caller = _caller_user_id(request)
    is_creator = row is not None and caller is not None and row._mapping["created_by"] == caller
    if not (is_creator or is_anonymous(request) or _acts_cross_org(request)):
        raise ApiError(403, "orgs.view_not_permitted", "Not permitted to view this org")
    if row is None:
        raise ApiError(404, "orgs.not_found", "Org not found")
    return dict(row._mapping)


@router.put("/{org_id}")
async def rename_org(org_id: str, body: RenameOrgBody, request: Request):  # REQ-042, REQ-059
    from provisa.api.admin.env_rights import refuse_token_for_another

    refuse_token_for_another(request, org_id)  # REQ-1503: a change to the organization itself
    _require_platform_admin(request)
    pool = _admin_pool()
    async with pool.acquire() as conn:
        result = await conn.execute_core(
            update(orgs)
            .where(orgs.c.id == org_id)
            .values(name=body.name)
            .returning(orgs.c.id, orgs.c.name, orgs.c.created_by, orgs.c.created_at)
        )
        row = result.fetchone()
    if row is None:
        raise ApiError(404, "orgs.not_found", "Org not found")
    return dict(row._mapping)


@router.put("/{org_id}/tier")
async def set_org_tier(org_id: str, body: OrgTierBody, request: Request):  # REQ-1066
    """Set the org's subscription tier, which every tier-gated feature reads. A platform
    administrator's act: an org does not entitle itself."""
    from provisa.api.admin.env_rights import refuse_token_for_another

    refuse_token_for_another(request, org_id)  # REQ-1503: a change to the organization itself
    _require_platform_admin(request)
    from provisa.control_plane.entitlements import UnknownTierError, parse_tier
    from provisa.core.org_tier import write_org_tier

    if body.tier is not None:
        try:
            parse_tier(org_id, body.tier)
        except UnknownTierError as exc:
            raise ApiError(400, "orgs.unknown_tier", str(exc)) from exc
    if not await write_org_tier(org_id, body.tier):
        raise ApiError(404, "orgs.not_found", "Org not found")
    # REQ-2284: the org's next statement runs in its new tier's Trino resource group.
    from provisa.api.app import state as _app_state

    for key in _app_state.org_registry.env_keys(org_id):
        held = _app_state.org_registry.get(key)
        if held is not None:
            held.tier = body.tier
            held.tier_read = True
    return {"id": org_id, "tier": body.tier}


@router.get("/{org_id}/settings")
async def read_org_settings(org_id: str, request: Request):  # REQ-1268, REQ-1269, REQ-1569
    """The org's join policy, for the form that edits it.

    A rule that decides who walks into the org unasked has to be readable by the org_admin who
    owns it — a write-only setting is one nobody can audit or correct.
    """
    from provisa.api.admin.invites_router import _require_org_admin

    await _require_org_admin(request, org_id, allow_cross_org=False)  # REQ-1605
    async with _admin_pool().acquire() as conn:
        result = await conn.execute_core(
            select(
                orgs.c.id,
                orgs.c.email_rule,
                orgs.c.auto_join,
                orgs.c.auto_join_role,
                orgs.c.open_to_requests,  # REQ-1250
            ).where(orgs.c.id == org_id)
        )
        row = result.fetchone()
    if row is None:
        raise ApiError(404, "orgs.not_found", "Org not found")
    return dict(row._mapping)


@router.patch("/{org_id}/settings")
async def update_org_settings(org_id: str, body: OrgPolicyBody, request: Request):  # REQ-1268/1269
    """Edit an org's join policy (email rule + auto-join). Org admin of this org only (REQ-1327)."""
    from provisa.api.admin.invites_router import _require_org_admin

    await _require_org_admin(request, org_id)
    _validate_org_policy(
        body.email_rule, body.auto_join, body.auto_join_role, body.auto_join_risk_acknowledged
    )
    await _reject_duplicate_auto_join(body.email_rule, body.auto_join, exclude_org_id=org_id)
    async with _admin_pool().acquire() as conn:
        result = await conn.execute_core(
            update(orgs)
            .where(orgs.c.id == org_id)
            .values(
                email_rule=body.email_rule,
                auto_join=body.auto_join,
                auto_join_role=body.auto_join_role,
            )
            .returning(orgs.c.id, orgs.c.email_rule, orgs.c.auto_join, orgs.c.auto_join_role)
        )
        row = result.fetchone()
    if row is None:
        raise ApiError(404, "orgs.not_found", "Org not found")
    return dict(row._mapping)


class JoinPolicyBody(BaseModel):  # REQ-1250
    """Whether the org takes requests to join: False is invite_only, True is open_to_requests."""

    open_to_requests: bool


@router.put("/{org_id}/join-policy")
async def set_join_policy(org_id: str, body: JoinPolicyBody, request: Request):  # REQ-1250
    """Open the org to requests to join, or close it to invitations only. Org admin of this org."""
    from provisa.api.admin.invites_router import _require_org_admin

    await _require_org_admin(request, org_id)
    async with _admin_pool().acquire() as conn:
        result = await conn.execute_core(
            update(orgs)
            .where(orgs.c.id == org_id)
            .values(open_to_requests=body.open_to_requests)
            .returning(orgs.c.id, orgs.c.open_to_requests)
        )
        row = result.fetchone()
    if row is None:
        raise ApiError(404, "orgs.not_found", "Org not found")
    return dict(row._mapping)


def _join_request_ttl():  # REQ-1250
    """A request lives as long as an invitation does when its inviter sets no other expiry: the
    invitation form's own default, read from its model so the two cannot drift apart."""
    from datetime import timedelta

    from provisa.api.admin.invites_router import CreateInviteBody

    return timedelta(days=CreateInviteBody.model_fields["expires_in_days"].default)


async def _require_join_requester(request: Request) -> str:  # REQ-1250
    """The gate on asking to join: REQ-1250's "Requesters must be Firebase-authenticated".

    Returns the caller's own user id, the only requester a request can name: no body or query
    field names one, so nobody can file a request on another person's behalf. Not signed in: 401;
    signed in some other way (basic, a PAT, a non-Firebase IdP): 403.
    """
    from provisa.core.repositories.org_join_request import REQUIRED_PROVIDER, requester_provider

    user_id = _caller_user_id(request)
    if user_id is None:
        raise ApiError(401, "orgs.auth_required_join", "Authentication required to ask to join")
    identity = request.state.identity
    if (
        identity.credential != "idp"
        or await requester_provider(_admin_pool(), user_id) != REQUIRED_PROVIDER
    ):
        raise ApiError(
            403,
            "orgs.join_request_firebase_required",
            "Asking to join an org requires a Firebase sign-in",
        )
    return user_id


@router.post("/{org_id}/join-requests", status_code=202)
async def request_to_join(org_id: str, request: Request):  # REQ-1250
    """Ask to join ``org_id``.

    The answer is the same 202 whether the request was logged for the org's admins or refused
    because the org is invite_only, does not exist, already counts the caller as a member, or
    already holds their open request: telling those apart would let anyone enumerate org names.
    Only the caller's own standing changes the answer: not signed in with Firebase (403), or over
    their request rate (429).
    """
    from provisa.core.repositories.org_join_request import (
        JoinRequestRateLimited,
        submit_join_request,
    )

    user_id = await _require_join_requester(request)
    pool = _admin_pool()
    try:
        await submit_join_request(pool, user_id=user_id, org_id=org_id, ttl=_join_request_ttl())
    except JoinRequestRateLimited as limited:
        raise ApiError(429, "orgs.join_request_rate_limited", str(limited)) from limited
    return {"status": "received"}


@router.get("/{org_id}/join-requests")
async def list_join_requests(org_id: str, request: Request):  # REQ-1250
    """The org's open requests to join, oldest first. Org admin of this org only (REQ-1605)."""
    from provisa.api.admin.invites_router import _require_org_admin
    from provisa.core.repositories.org_join_request import list_open_requests

    await _require_org_admin(request, org_id, allow_cross_org=False)
    return await list_open_requests(_admin_pool(), org_id)


async def _require_join_decider(request: Request, org_id: str) -> str:  # REQ-1251
    """The gate on deciding a request to join ``org_id``: an administrator of that org, whose user
    id the decision records. 403 for anyone else, the platform administrator among them; 401 where
    no sign-in names who decided."""
    from provisa.api.admin.invites_router import _require_org_admin

    await _require_org_admin(request, org_id)
    decider = _caller_user_id(request)
    if decider is None:
        raise ApiError(401, "auth.authentication_required", "Authentication required")
    return decider


@contextmanager
def _join_decision_refusals():  # REQ-1251
    """A request that cannot be decided, as the answer the administrator reads."""
    from provisa.core.repositories.org_join_request import (
        JoinRequestDecided,
        JoinRequestExpired,
        JoinRequestNotFound,
    )

    try:
        yield
    except JoinRequestNotFound as exc:
        raise ApiError(
            404, "orgs.join_request_not_found", "No such request to join this org"
        ) from exc
    except JoinRequestDecided as exc:
        raise ApiError(
            409, "orgs.join_request_decided", "This request to join was already decided"
        ) from exc
    except JoinRequestExpired as exc:
        raise ApiError(
            409, "orgs.join_request_expired", "This request to join has expired"
        ) from exc


@router.post("/{org_id}/join-requests/{request_id}/approve")
async def approve_join_request(org_id: str, request_id: str, request: Request):  # REQ-1251
    """Admit the person who asked to join, with the least-privileged role. Org admin of this org.

    The decision, the membership and the role are one act: a grant that fails leaves the request
    open. A person who became a member some other way since asking keeps the roles they hold.
    """
    from provisa.api.effective_rows import record_people
    from provisa.core.commerce import bind_member_to_org_trial
    from provisa.core.org_membership import (
        clear_auto_join_suppression,
        grant_org_role,
        record_admin_action,
        record_membership,
    )
    from provisa.core.repositories.org_join_request import APPROVED, decide_request, is_member
    from provisa.security.rights import VIEWER_ROLE

    decider = await _require_join_decider(request, org_id)
    pool = _admin_pool()
    model_db = await _org_model_db(org_id)
    with _join_decision_refusals():
        async with pool.acquire() as conn, conn.transaction():
            user_id = await decide_request(
                conn, request_id=request_id, org_id=org_id, status=APPROVED, decided_by=decider
            )
            # Before the grant: the role is written to the org's own store, which this
            # transaction's rollback does not reach.
            email = (
                await conn.execute_core(
                    select(user_profiles.c.email).where(user_profiles.c.user_id == user_id)
                )
            ).scalar_one()
            admitted = not await is_member(conn, user_id, org_id)
            if admitted:
                await record_membership(conn, user_id, org_id, joined_via=JOINED_VIA_ADMIN)
                # REQ-1337: granted with no rights, so a role that administers is refused.
                await grant_org_role(model_db, user_id, VIEWER_ROLE, granter_capabilities=())
    if admitted:
        # REQ-1306: an approval is an affirmative act and outranks an earlier departure.
        await clear_auto_join_suppression(pool, user_id, org_id)
        await record_people(org_id, [user_id])  # REQ-2219
        await bind_member_to_org_trial(pool, org_id, email)  # REQ-1474
    await record_admin_action(
        model_db,
        org_id=org_id,
        action="approve_join_request",
        actor_id=decider,
        subject_id=user_id,
        detail={"org_id": org_id, "request_id": request_id},
    )
    return {"id": request_id, "user_id": user_id, "status": APPROVED}


@router.post("/{org_id}/join-requests/{request_id}/deny")
async def deny_join_request(org_id: str, request_id: str, request: Request):  # REQ-1251
    """Close a request to join without admitting the person. Org admin of this org."""
    from provisa.core.org_membership import record_admin_action
    from provisa.core.repositories.org_join_request import DENIED, decide_request

    decider = await _require_join_decider(request, org_id)
    with _join_decision_refusals():
        async with _admin_pool().acquire() as conn, conn.transaction():
            user_id = await decide_request(
                conn, request_id=request_id, org_id=org_id, status=DENIED, decided_by=decider
            )
    await record_admin_action(
        await _org_model_db(org_id),
        org_id=org_id,
        action="deny_join_request",
        actor_id=decider,
        subject_id=user_id,
        detail={"org_id": org_id, "request_id": request_id},
    )
    return {"id": request_id, "user_id": user_id, "status": DENIED}


class OrgBrandingBody(BaseModel):  # REQ-1486
    """The editable branding fields. Every one is optional and ``None`` clears it, so a PATCH
    carrying one field leaves the rest as they were only if the client sends them back — the UI
    edits the whole document at once, which is why this replaces rather than merges."""

    display_name: str | None = None
    primary_color: str | None = None
    accent_color: str | None = None
    welcome_message: str | None = None
    invite_message: str | None = None


@router.get("/{org_id}/branding")
async def read_org_branding(org_id: str, request: Request):  # REQ-1486
    """The org's stored branding, for the edit form. The public read is /orgs/branding."""
    from provisa.api.admin.invites_router import _require_org_admin
    from provisa.core.org_branding import parse_branding

    await _require_org_admin(request, org_id, allow_cross_org=False)  # REQ-1605
    async with _admin_pool().acquire() as conn:
        result = await conn.execute_core(
            select(orgs.c.id, orgs.c.branding, orgs.c.branding_logo_media_type).where(
                orgs.c.id == org_id
            )
        )
        row = result.fetchone()
    if row is None:
        raise ApiError(404, "orgs.not_found", "Org not found")
    record = dict(row._mapping)
    return {
        "org_id": record["id"],
        "branding": parse_branding(record["branding"]),
        "logo_media_type": record["branding_logo_media_type"],
    }


@router.patch("/{org_id}/branding")
async def update_org_branding(org_id: str, body: OrgBrandingBody, request: Request):  # REQ-1486
    """Set the org's branding document. Org admin of this org only (REQ-1327)."""
    from provisa.api.admin.invites_router import _require_org_admin
    from provisa.core.org_branding import BrandingError, serialize_branding, validate_branding

    await _require_org_admin(request, org_id)
    try:
        document = validate_branding(body.model_dump())
    except BrandingError as exc:
        raise ApiError(422, "orgs.branding_invalid", str(exc), field=exc.field) from None
    async with _admin_pool().acquire() as conn:
        result = await conn.execute_core(
            update(orgs)
            .where(orgs.c.id == org_id)
            .values(branding=serialize_branding(document))
            .returning(orgs.c.id)
        )
        if result.fetchone() is None:
            raise ApiError(404, "orgs.not_found", "Org not found")
    return {"org_id": org_id, "branding": document}


@router.post("/{org_id}/branding/preview-invite")
async def preview_invite_message(  # REQ-1486
    org_id: str, body: OrgBrandingBody, request: Request
):
    """The invitation as it would arrive, composed from the branding currently in the editor.

    The body carries the unsaved document so the org_admin sees the effect of an edit before
    committing it. It is the real composer (core/mail.compose_invite_message) rather than a second
    template in the UI, so what the preview shows is what the invitee receives — only the invitee,
    inviter, role, expiry and token are stand-ins.
    """
    from datetime import datetime, timedelta, timezone

    from provisa.api.admin.invites_router import _require_org_admin
    from provisa.core.mail import compose_invite_message
    from provisa.core.org_branding import BrandingError, validate_branding

    await _require_org_admin(request, org_id)
    try:
        document = validate_branding(body.model_dump())
    except BrandingError as exc:
        raise ApiError(422, "orgs.branding_invalid", str(exc), field=exc.field) from None
    async with _admin_pool().acquire() as conn:
        result = await conn.execute_core(select(orgs.c.name).where(orgs.c.id == org_id))
        row = result.fetchone()
    if row is None:
        raise ApiError(404, "orgs.not_found", "Org not found")
    from provisa.api.app import state as _app_state

    cfg = getattr(_app_state, "config", None)
    if cfg is None:
        raise ApiError(503, "orgs.config_not_loaded", "Server configuration is not loaded")
    message = compose_invite_message(
        branding=document,
        to="invitee@example.com",
        org_name=row._mapping["name"],
        org_id=org_id,
        inviter="you",
        # The preview renders subject, html and text only; the REQ-1577 headers are not part of it.
        inviter_email=None,
        role_id="analyst",
        expires_at=datetime.now(timezone.utc) + timedelta(days=7),
        base_url=cfg.mail.base_url,
        token="preview-token",
    )
    return {"subject": message.subject, "html": message.html, "text": message.body}


@router.put("/{org_id}/branding/logo")
async def upload_org_logo(org_id: str, request: Request):  # REQ-1486
    """Store the org's logo. The body is the image itself, typed by Content-Type — the file never
    has to be base64'd into JSON to reach here, and the bytes are what the public endpoint serves.
    """
    from provisa.api.admin.invites_router import _require_org_admin
    from provisa.core.org_branding import BrandingError, validate_logo

    await _require_org_admin(request, org_id)
    data = await request.body()
    try:
        media_type = validate_logo(data, request.headers.get("content-type", ""))
    except BrandingError as exc:
        raise ApiError(422, "orgs.branding_logo_invalid", str(exc), field=exc.field) from None
    async with _admin_pool().acquire() as conn:
        result = await conn.execute_core(
            update(orgs)
            .where(orgs.c.id == org_id)
            .values(branding_logo=data, branding_logo_media_type=media_type)
            .returning(orgs.c.id)
        )
        if result.fetchone() is None:
            raise ApiError(404, "orgs.not_found", "Org not found")
    return {"org_id": org_id, "logo_media_type": media_type, "bytes": len(data)}


@router.delete("/{org_id}/branding/logo")
async def delete_org_logo(org_id: str, request: Request):  # REQ-1486
    """Remove the org's logo; the product's own presentation stands again."""
    from provisa.api.admin.invites_router import _require_org_admin

    await _require_org_admin(request, org_id)
    async with _admin_pool().acquire() as conn:
        result = await conn.execute_core(
            update(orgs)
            .where(orgs.c.id == org_id)
            .values(branding_logo=None, branding_logo_media_type=None)
            .returning(orgs.c.id)
        )
        if result.fetchone() is None:
            raise ApiError(404, "orgs.not_found", "Org not found")
    return {"org_id": org_id, "logo_media_type": None}


@router.get("/{org_id}/config-export")
async def export_org_config(org_id: str, request: Request):  # REQ-1304
    """The org's live config YAML — the snapshot the UI downloads before confirming a deletion.

    Not gated by the ``config_live_export`` opt-in: that flag exists because a normalized patch
    cannot stay faithful to a hand-authored config file, and this is a standalone snapshot rather
    than a patch. A build failure surfaces as 500 so the UI aborts the deletion instead of
    destroying an org whose shape was never captured.
    """
    from provisa.api.admin.config_export import build_live_config_yaml
    from provisa.api.admin.invites_router import _require_org_admin
    from provisa.core.environments import PROD
    from provisa.core.request_context import serving

    await _require_org_admin(request, org_id, allow_cross_org=False)  # REQ-1605
    async with _admin_pool().acquire() as conn:
        exists = await conn.execute_core(select(orgs.c.id).where(orgs.c.id == org_id))
        if exists.fetchone() is None:
            raise ApiError(404, "orgs.not_found", "Org not found")
    await _org_model_db(org_id)  # bind the org's runtime before the exporter reads state
    # REQ-1539: the gate read prod's rights, so what is exported is prod's model, whichever
    # environment serves the request.
    with serving(org_id, PROD):
        yaml_text = await build_live_config_yaml()
    return Response(
        content=yaml_text,
        media_type="application/x-yaml",
        headers={"Content-Disposition": f'attachment; filename="{org_id}-config.yaml"'},
    )


@router.delete("/{org_id}")
async def delete_org(org_id: str, request: Request, confirm: str | None = None):  # REQ-1300/1312
    """Destroy an org: tenant schema, control-plane rows, registry entry and cached runtime.

    Available to a platform_admin (any org) or the org's own org_admin — deleting the org one
    administers is a legitimate act, and it is the documented way out for a last org_admin
    (REQ-1302). ``confirm`` must repeat the org id: the UI's typed confirmation is echoed to the
    server so a single unconfirmed request cannot destroy an organization whatever surface it
    arrives on. A failed org (REQ-1315) holds no data and is exempt from that ceremony.

    REQ-1312: billing/usage records and audit entries are not touched. Tenant rows die with the
    schema; membership, invite and auto-join opt-out rows cascade from the registry row.

    REQ-2293: the deletion is recorded on the platform's administrative trail -- the deployment
    org's -- because the org's own trail is dropped with its schema. The entry names the org, the
    actor and (its created_at) the time, and is written only once the org is gone: a refused
    delete leaves the org whole and records nothing.
    """

    from provisa.api.admin.invites_router import _require_org_admin_rights
    from provisa.api.app import state as _app_state
    from provisa.core.org_membership import record_admin_action

    await _require_org_admin_rights(request, org_id)  # REQ-1327
    if org_id == "root":
        # REQ-1300/REQ-1296: root carries the deployment's own admin surface and demo assets.
        raise ApiError(400, "orgs.cannot_delete_root", "Cannot delete the root org")
    async with _admin_pool().acquire() as conn:
        found = await conn.execute_core(
            select(orgs.c.id, orgs.c.provisioning_state, orgs.c.name).where(orgs.c.id == org_id)
        )
        row = found.fetchone()
        if row is None:
            raise ApiError(404, "orgs.not_found", "Org not found")
        if row[1] != "failed" and confirm != org_id:
            raise ApiError(
                400,
                "orgs.delete_confirm_required",
                (
                    f"Deleting {org_id!r} destroys all of its data permanently — no one, including "
                    f"a platform administrator, can recover it. Repeat the org id in the 'confirm' "
                    f"parameter to proceed."
                ),
                org=org_id,
            )
    org_name = row[2]
    await destroy_org(org_id)
    # REQ-2293: the platform trail is the deployment org's model store, where the platform grants
    # live (state.platform_model_db); the deleted org's own trail no longer exists.
    platform_db = _app_state.platform_model_db
    assert platform_db is not None
    await record_admin_action(
        platform_db,
        org_id=_app_state.org_id,
        action="delete_org",
        # Dev mode (no auth configured) has no signed-in caller; its actor is "anonymous", as
        # every admin-trail entry records it (remove_member, and _require_org_admin_rights's pass).
        actor_id=_caller_user_id(request) or "anonymous",
        subject_id=org_id,
        detail={"org_id": org_id, "org_name": org_name},
    )
    return {"deleted": org_id}


async def destroy_org(org_id: str) -> None:  # REQ-1300, REQ-1312, REQ-2006
    """Remove an org whole: every environment's region stores, its control-plane rows, its schemas,
    role and ACL, and its cached runtimes. The caller has decided it goes -- delete_org after its
    confirmation, the demo sandbox reaper after the sandbox's idle expiry."""
    from provisa.api import build_after_answer
    from provisa.api.demo_sandbox import record_ended
    from provisa.core.env_store import list_envs
    from provisa.core.environments import PROD
    from provisa.core.org_provisioning import deprovision_org
    from provisa.core.region_purge import RegionStoreUnreachable, purge_org_regions
    from provisa.core.schema_admin import (
        demo_sandboxes,
        org_auto_join_optouts,
        org_invites,
        org_join_requests,
        personal_access_tokens,
    )
    from provisa.api.app import state as _app_state
    from provisa.scheduler.jobs import unschedule_org

    async with _admin_pool().acquire() as conn:
        # REQ-1921/REQ-1922: every environment of the org, in every region store its models
        # declare, goes first — all of it or nothing: an unreachable store refuses the delete,
        # naming its region, before anything here is removed.
        envs = [e["name"] for e in await list_envs(_admin_pool(), org_id)]
        try:
            # REQ-2006: its scheduled jobs (its replica build pass fires every 2 s) stop once the
            # purge can go ahead and before anything is dropped: none fires against a store or
            # schema this removes, and a refused delete leaves the org running, whole.
            await purge_org_regions(
                _pool(),
                org_id,
                envs,
                before_drop=lambda: unschedule_org(getattr(_app_state, "_scheduler", None), org_id),
            )
        except RegionStoreUnreachable as refused:
            raise ApiError(
                409,
                refused.code,
                str(refused),
                org=refused.params["org"],
                region=refused.params["region"],
                store=refused.params["store"],
            ) from refused
        # Explicit deletes rather than relying on FK cascade: the platform control plane may be
        # backed by an engine where the registry tables were created without them.
        await conn.execute_core(
            _delete(user_org_memberships).where(user_org_memberships.c.org_id == org_id)
        )
        await conn.execute_core(_delete(org_invites).where(org_invites.c.org_id == org_id))
        await conn.execute_core(
            _delete(org_auto_join_optouts).where(org_auto_join_optouts.c.org_id == org_id)
        )
        # REQ-1250: org_id carries no foreign key (a refused request may name no org), so nothing
        # but this removes the org's requests.
        await conn.execute_core(
            _delete(org_join_requests).where(org_join_requests.c.org_id == org_id)
        )
        # REQ-1263, REQ-2006: a token names its org, and dies with it (a demo sandbox's visitor
        # holds nothing else).
        await conn.execute_core(
            _delete(personal_access_tokens).where(personal_access_tokens.c.org_id == org_id)
        )
        # REQ-2006: what its address is answered from once it is gone.
        await record_ended(conn, org_id)
        await conn.execute_core(_delete(demo_sandboxes).where(demo_sandboxes.c.org_id == org_id))
        await conn.execute_core(_delete(orgs).where(orgs.c.id == org_id))
    # Evict the cached runtime once the registry rows are gone, so an in-flight request cannot
    # rebuild it from one, and before its schemas go: a runtime still listed has the config watcher
    # and the org's background reads asking for tables just dropped (REQ-2006).
    # REQ-1488: the org's environments go with it — each holds its own runtime under its own key.
    _app_state.org_registry.invalidate_org(org_id)
    # Every environment's schemas on the control plane, then the org's own (prod, role, ACL), each
    # dropped holding its runtime's rebuild lock once its after-answer pass has run (REQ-2006).
    for env in envs:
        if env != PROD:
            async with build_after_answer.quiesced(org_id, env):
                await deprovision_org(_pool(), org_id, env=env)
    async with build_after_answer.quiesced(org_id, PROD):
        # REQ-1301: the registry view names the org's schema, and the schema's drop (CASCADE)
        # takes the view with it. Both happen in one transaction with the view made again without
        # the org, so no session ever finds it missing; deprovision_org then drops what else the
        # org holds. A sandbox's reap leaves the view alone: it never named the sandbox.
        await _drop_from_registry_view(org_id)
        await deprovision_org(_pool(), org_id, redis_url=_redis_url())
    # What this process holds for it, kept by its id, its schemas or its users (REQ-2006).
    from provisa.core.org_forget import forget_org

    forget_org(org_id)
    # And the connector servers started for its sources (a files source's JVM, hundreds of
    # megabytes): nothing else stops them, so every reaped demo sandbox left its own running.
    from provisa.federation.pgwire_replica import stop_org_servers

    await asyncio.to_thread(stop_org_servers, org_id)


@router.post("/{org_id}/retry")
async def retry_provisioning(org_id: str, request: Request):  # REQ-1315
    """Re-run provisioning for an org whose background build failed.

    Drops whatever partial schema the failure left behind and starts the build from the beginning.
    Available to the creator or a platform_admin. Only a ``failed`` org may be retried — retrying a
    ready one would drop a live schema, and retrying one still provisioning would race the task
    already running.
    """
    from provisa.api.admin.env_rights import refuse_token_for_another
    from provisa.core.org_provisioning import deprovision_org

    refuse_token_for_another(request, org_id)  # REQ-1503: a change to the organization itself

    caller = _caller_user_id(request)
    async with _admin_pool().acquire() as conn:
        result = await conn.execute_core(
            select(
                orgs.c.created_by,
                orgs.c.provisioning_state,
                orgs.c.seeded_demo,
                orgs.c.isolated_engine,
            ).where(orgs.c.id == org_id)
        )
        row = result.fetchone()
        # Asked before the org is said to exist: everyone else gets one answer, whichever it names.
        if row is None or row[0] != caller:
            _require_platform_admin(request)
        if row is None:
            raise ApiError(404, "orgs.not_found", "Org not found")
        created_by, prov_state, seeded_demo, iso_engine = row[0], row[1], row[2], row[3]
        if prov_state != "failed":
            raise ApiError(
                409,
                "orgs.retry_not_failed",
                f"Org {org_id!r} is {prov_state!r}, not 'failed' — nothing to retry.",
                org=org_id,
                state=str(prov_state),
            )
        await conn.execute_core(
            update(orgs)
            .where(orgs.c.id == org_id)
            .values(provisioning_state="provisioning", provisioning_error=None)
        )
    from provisa.api.app import state as _app_state

    _app_state.org_registry.invalidate_org(org_id)  # REQ-1488: environments go with the org
    # REQ-1301: its schema goes with the registry view made again without it, in one transaction,
    # so the view is never missing (destroy_org).
    await _drop_from_registry_view(org_id)
    await deprovision_org(_pool(), org_id, redis_url=_redis_url())
    task = spawn_background(
        _provision_org_task(org_id, bool(seeded_demo), created_by, bool(iso_engine)),
        name=f"org-provision:{org_id}",
    )
    _provisioning_tasks.add(task)
    task.add_done_callback(_provisioning_tasks.discard)
    return {"id": org_id, "provisioning_state": "provisioning"}


@router.get("/{org_id}/members")
async def list_members(org_id: str, request: Request):  # REQ-042, REQ-059, REQ-1305
    """The org's roster, each row carrying whether that person holds org_admin.

    Membership is admin-plane and the org_admin holding is tenant-plane, so the two are read from
    different databases and joined here. The flag is what lets the team page show a promote or
    demote control per person, and what tells it which removals REQ-1302 will refuse — without it
    the page can only offer every action to everyone and let the server say no.
    """
    from provisa.api.admin.invites_router import _require_org_admin
    from provisa.core.org_membership import org_admin_user_ids, org_roster

    await _require_org_admin(request, org_id, allow_cross_org=False)  # REQ-1605
    admin_ids = await org_admin_user_ids(await _org_model_db(org_id))
    rows = await org_roster(_admin_pool(), org_id)
    return [{**r, "is_org_admin": r["user_id"] in admin_ids} for r in rows]


async def _require_own_member(held: "EnvRights | None", org_id: str, user_id: str) -> None:
    """403 unless ``user_id`` is a member of ``org_id``, on a deployment of several organizations:
    being in an org's reach is what lets its administrators read and change an account, so a person
    comes into one by invitation, their own act (REQ-1305). Memberships alone are read, so an id
    that names an account and one that names none are answered alike. ``held`` is what the gate
    returned (``_require_org_admin``): None is the platform administrator's audited grant
    (REQ-1303) or a deployment with no sign-in, which reach anyone."""
    from provisa.api.app import state

    if held is None or not state.multitenancy:
        return
    members = user_org_memberships.c
    async with _admin_pool().acquire() as conn:
        member = await conn.execute_core(
            select(members.user_id).where(members.user_id == user_id, members.org_id == org_id)
        )
        if member.fetchone() is None:
            raise ApiError(
                403,
                "orgs.member_by_invitation",
                "Only a member of your organization can be chosen here. Invite the person to join "
                "it first.",
            )


@router.post("/{org_id}/members")
async def add_member(org_id: str, body: AddMemberBody, request: Request):  # REQ-042, REQ-059
    from provisa.api.admin.invites_router import _require_org_admin
    from provisa.core.org_membership import clear_auto_join_suppression

    # Onboarding a member is the same authority as offboarding one (remove_member): the org's own
    # org_admin (REQ-1305). The platform admin never edits an org's members (REQ-1327).
    held = await _require_org_admin(request, org_id)
    pool = _admin_pool()
    async with pool.acquire() as conn:
        exists_result = await conn.execute_core(select(orgs.c.id).where(orgs.c.id == org_id))
        if exists_result.fetchone() is None:
            raise ApiError(404, "orgs.not_found", "Org not found")
    await _require_own_member(held, org_id, body.user_id)
    async with pool.acquire() as conn:
        await conn.upsert(
            user_org_memberships,
            membership_values(body.user_id, org_id, JOINED_VIA_ADMIN),
            index_elements=["user_id", "org_id"],
            update_columns=[],
        )
    # REQ-1306: an explicit add is an affirmative act and outranks an earlier departure.
    await clear_auto_join_suppression(pool, body.user_id, org_id)
    return {"user_id": body.user_id, "org_id": org_id}


@router.delete("/{org_id}/members/{user_id}")
async def remove_member(org_id: str, user_id: str, request: Request):  # REQ-1302, REQ-1305
    """Offboard a person from an org across BOTH planes.

    Available to the org's own org_admin only (REQ-1327). Deleting only the
    control-plane membership would leave the tenant-plane role assignments in ``org_<id>`` behind,
    so re-adding the person silently restores every privilege they held before.

    Rejected when it would remove the org's last org_admin (REQ-1302).
    """
    from provisa.api.admin._platform_guard import require_held_roles_removable
    from provisa.api.admin.invites_router import _require_org_admin
    from provisa.core.org_membership import (
        LastOrgAdminError,
        assert_not_last_org_admin,
        record_admin_action,
        remove_from_org,
    )

    held = await _require_org_admin(request, org_id)
    model_db = await _org_model_db(org_id)
    if is_root_org(org_id):
        # REQ-2291: leaving the root org takes platform_admin with it; refused by name first.
        await refuse_last_platform_admin(user_id)
    await require_held_roles_removable(request, model_db, user_id, held)  # REQ-1327, REQ-1539
    try:
        await assert_not_last_org_admin(model_db, user_id, org_id)
    except LastOrgAdminError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    removed = await remove_from_org(_admin_pool(), model_db, user_id, org_id)
    from provisa.api.effective_rows import record_people

    # REQ-2219: their role grants went with the removal, a membership row or not.
    await record_people(org_id, [user_id])
    if not removed:
        raise ApiError(404, "orgs.membership_not_found", "Membership not found")
    await record_admin_action(
        model_db,
        org_id=org_id,
        action="remove_member",
        actor_id=_caller_user_id(request) or "anonymous",
        subject_id=user_id,
        detail={"org_id": org_id},
    )
    return {"deleted": {"user_id": user_id, "org_id": org_id}}


@router.post("/{org_id}/leave")
async def leave_org(org_id: str, request: Request):  # REQ-1306
    """Leave an org of one's own accord.

    The same two-plane removal an org_admin would perform (REQ-1305), plus an auto-join opt-out so
    the next sign-in matching the org's email rule does not silently undo the departure. The last
    org_admin cannot leave — promote another first, or delete the org (REQ-1300).
    """
    from provisa.core.org_membership import (
        LastOrgAdminError,
        assert_not_last_org_admin,
        record_admin_action,
        remove_from_org,
        suppress_auto_join,
    )

    from provisa.api.admin.env_rights import refuse_token_for_another

    user_id = _caller_user_id(request)
    if user_id is None:
        raise ApiError(401, "orgs.auth_required_leave", "Authentication required to leave an org")
    refuse_token_for_another(request, org_id)  # REQ-1503: leaving takes prod's roles with it
    model_db = await _org_model_db(org_id)
    if is_root_org(org_id):
        # REQ-2291: the last platform_admin cannot leave the root org either.
        await refuse_last_platform_admin(user_id)
    try:
        await assert_not_last_org_admin(model_db, user_id, org_id)
    except LastOrgAdminError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    removed = await remove_from_org(_admin_pool(), model_db, user_id, org_id)
    from provisa.api.effective_rows import record_people

    # REQ-2219: their role grants went with the removal, a membership row or not.
    await record_people(org_id, [user_id])
    if not removed:
        raise ApiError(404, "orgs.membership_not_found", "Membership not found")
    await suppress_auto_join(_admin_pool(), user_id, org_id)
    await record_admin_action(
        model_db,
        org_id=org_id,
        action="leave_org",
        actor_id=user_id,
        subject_id=user_id,
        detail={"org_id": org_id},
    )
    return {"left": org_id, "user_id": user_id}


@router.get("/{org_id}/suspensions")
async def list_suspensions(org_id: str, request: Request):  # REQ-2076
    """What is suspended in the org for naming a role that was not held: its personal access
    tokens and its members' token access, each with the security event that suspended it (from
    the org's admin trail). An event's recent statements are named by their audit row ids; their
    text is read from the query audit log under its own right."""
    from sqlalchemy import desc

    from provisa.api.admin.invites_router import _require_org_admin
    from provisa.auth.pat import PersonalAccessTokenStore
    from provisa.core.org_membership import suspended_principals
    from provisa.core.schema_org import admin_audit_log
    from provisa.security.role_probe import ACTION

    await _require_org_admin(request, org_id, allow_cross_org=False)
    tokens = await PersonalAccessTokenStore(_admin_pool()).list_suspended(org_id)
    principals = await suspended_principals(_admin_pool(), org_id)
    async with (await _org_model_db(org_id)).acquire() as conn:
        events = [
            dict(r._mapping)
            for r in (
                await conn.execute_core(
                    select(
                        admin_audit_log.c.id,
                        admin_audit_log.c.subject_id,
                        admin_audit_log.c.detail,
                        admin_audit_log.c.created_at,
                    )
                    .where(admin_audit_log.c.action == ACTION)
                    .order_by(desc(admin_audit_log.c.created_at))
                    .limit(200)
                )
            ).fetchall()
        ]
    return {"tokens": tokens, "principals": principals, "events": events}


@router.post("/{org_id}/suspensions/lift")
async def lift_suspension(org_id: str, request: Request):  # REQ-2076
    """Lift one suspension -- a token's (``token_hash``) or a member's token access
    (``user_id``) -- recorded in the org's admin trail. Only an administrator lifts one; nothing
    lifts it on a timer."""
    from provisa.api.admin.invites_router import _require_org_admin
    from provisa.auth.pat import PersonalAccessTokenStore
    from provisa.core.org_membership import lift_token_access_suspension, record_admin_action

    await _require_org_admin(request, org_id, allow_cross_org=False)
    body = await request.json()
    token_hash, user_id = body.get("token_hash"), body.get("user_id")
    if bool(token_hash) == bool(user_id):
        raise ApiError(
            400,
            "orgs.suspension_target",
            "Name exactly one suspension to lift: a token_hash or a user_id",
        )
    if token_hash:
        lifted = await PersonalAccessTokenStore(_admin_pool()).lift_suspension(
            token_hash=token_hash, org_id=org_id
        )
    else:
        lifted = await lift_token_access_suspension(_admin_pool(), user_id=user_id, org_id=org_id)
    if not lifted:
        raise ApiError(404, "orgs.no_suspension", "No such suspension in this org")
    await record_admin_action(
        await _org_model_db(org_id),
        org_id=org_id,
        action="security.suspension_lifted",
        actor_id=_caller_user_id(request) or "anonymous",
        subject_id=user_id or token_hash,
        detail={"org_id": org_id, "token_hash": token_hash, "user_id": user_id},
    )
    return {"lifted": True, "token_hash": token_hash, "user_id": user_id}


@router.post("/{org_id}/admins/{user_id}")
async def grant_org_admin_role(org_id: str, user_id: str, request: Request):  # REQ-1303, REQ-1308
    """Grant org_admin in ``org_id``: an org_admin of that org to its members, or platform_admin
    to anyone in any org.

    REQ-1303: this is the recovery path when an org's administrators are unreachable — whatever
    verification satisfies the platform_admin that the request is legitimate is a business process
    outside the product. The act is written into THAT org's trail, so the intervention is visible to
    the org afterward.

    REQ-1308: a caller can never grant themselves a role they were not assigned.
    """
    from provisa.api.admin.invites_router import _require_org_admin_rights
    from provisa.core.org_membership import grant_org_admin, record_admin_action

    held = await _require_org_admin_rights(request, org_id)  # REQ-1327
    actor = _caller_user_id(request)
    if actor is not None and actor == user_id:
        raise ApiError(
            403,
            "orgs.self_role_change",
            "A user cannot change their own role. Ask another administrator.",
        )
    async with _admin_pool().acquire() as conn:
        exists = await conn.execute_core(select(orgs.c.id).where(orgs.c.id == org_id))
        if exists.fetchone() is None:
            raise ApiError(404, "orgs.not_found", "Org not found")
    await _require_own_member(held, org_id, user_id)
    model_db = await _org_model_db(org_id)
    await grant_org_admin(_admin_pool(), model_db, user_id, org_id, joined_via=JOINED_VIA_ADMIN)
    from provisa.api.effective_rows import record_people

    await record_people(org_id, [user_id])
    await record_admin_action(
        model_db,
        org_id=org_id,
        action="grant_org_admin",
        actor_id=actor or "anonymous",
        subject_id=user_id,
        detail={"org_id": org_id, "role_id": "org_admin"},
    )
    return {"org_id": org_id, "user_id": user_id, "role_id": "org_admin"}


@router.delete("/{org_id}/admins/{user_id}")
async def revoke_org_admin_role(org_id: str, user_id: str, request: Request):  # REQ-1302, REQ-1303
    """Revoke org_admin in ``org_id``, leaving the person a member. Audited into the org's trail.

    Rejected when they are the last org_admin (REQ-1302), and when the caller is the subject
    (REQ-1308).
    """
    from sqlalchemy import delete as _sa_delete

    from provisa.api.admin.invites_router import _require_org_admin_rights
    from provisa.core.org_membership import (
        LastOrgAdminError,
        assert_not_last_org_admin,
        record_admin_action,
    )
    from provisa.core.schema_org import user_role_assignments
    from provisa.security.rights import ORG_ADMIN_ROLE

    # REQ-1327 (amended 2026-11-16): revoking org_admin is an org_admin's act, as granting it is;
    # the platform administrator (cross_org) keeps the audited recovery.
    await _require_org_admin_rights(request, org_id)
    actor = _caller_user_id(request)
    if actor is not None and actor == user_id:
        raise ApiError(
            403,
            "orgs.self_role_change",
            "A user cannot change their own role. Ask another administrator.",
        )
    model_db = await _org_model_db(org_id)
    try:
        await assert_not_last_org_admin(model_db, user_id, org_id)
    except LastOrgAdminError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    async with model_db.acquire() as conn:
        result = await conn.execute_core(
            _sa_delete(user_role_assignments).where(
                user_role_assignments.c.user_id == user_id,
                user_role_assignments.c.role_id == ORG_ADMIN_ROLE,
            )
        )
    if (result.rowcount or 0) == 0:
        raise ApiError(
            404,
            "orgs.not_org_admin",
            f"{user_id} does not hold org_admin in {org_id}",
            user=user_id,
            org=org_id,
        )
    from provisa.api.effective_rows import record_people

    await record_people(org_id, [user_id])
    await record_admin_action(
        model_db,
        org_id=org_id,
        action="revoke_org_admin",
        actor_id=actor or "anonymous",
        subject_id=user_id,
        detail={"org_id": org_id, "role_id": "org_admin"},
    )
    return {"revoked": {"org_id": org_id, "user_id": user_id, "role_id": "org_admin"}}
