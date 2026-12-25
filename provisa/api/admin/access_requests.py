# Copyright (c) 2026 Kenneth Stott
# Canary: 1edc1660-7b3a-4330-b35a-38e42d1ca829
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Asking for a role, and for read on columns (REQ-2340; REQ-2180 governs the detail).

A ROLE REQUEST proposes a role by name. It goes to the holders of ``user_management``, and an
accepted one creates the role (:data:`NEW_ROLE`) and assigns it to the requester. It grants no
column: the role reads nothing until one is granted to it. A COLUMN REQUEST names columns of one
domain and the roles to read them, goes to that domain's data stewards, and an accepted one writes
those roles into the columns' read grants, as a steward writes them by hand (REQ-2154).

ONE FORM, SEVERAL REQUESTS. A form names either roles the requester holds or one new role, and
any number of columns: one column request per domain, since each domain's steward decides its own.
With a new role, the column requests are held, naming no role, until the role request is accepted;
that puts the role on them and sends them to the stewards (:func:`release`). A role request that is
declined or withdrawn ends them.

BOTH ARE CREATION REQUESTS (provisa.core.repositories.creation_request), in the one request queue,
and go through the request hook (provisa.core.offer_hooks) as a bid does: posted to the org's hook
when it has one, its decision returning through the same decision hook (:func:`decide_by_hook`),
and decided in the queue otherwise. Where an identity provider holds access, an accepted role
request only records the decision: the role arrives as claims.
"""

# Requirements: REQ-2340, REQ-2180, REQ-2154

from __future__ import annotations

import re
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast

from sqlalchemy import select

from provisa.api.admin import request_queue
from provisa.api.errors import ApiError
from provisa.core import offer_hooks
from provisa.core.column_scope import SCOPE_PUBLIC
from provisa.core.repositories import creation_request as cr_repo
from provisa.core.repositories.product_suggestion import LISTING_SCOPES
from provisa.core.schema_org import (
    creation_requests,
    registered_tables,
    roles,
    table_columns,
    user_idp_roles,
)
from provisa.security.rights import Capability

if TYPE_CHECKING:
    from provisa.api.admin.types import MutationResult
    from provisa.core.database import Connection

ROLE = "role"
COLUMNS = "columns"
#: The request types this module raises. Their decline reason is free text, unlike the other
#: types', whose reasons are a fixed list.
TYPES = frozenset({ROLE, COLUMNS})

#: The standard decline reason: the approver judges the role too broad. The requester is offered a
#: role request prefilled from what they asked for (:func:`draft`).
ROLE_TOO_BROAD = "role_too_broad"
#: Why a request ended that nobody declined: its requester took it back, or the role it waited on
#: was declined.
WITHDRAWN = "withdrawn"
ROLE_DECLINED = "role_declined"

#: The caller of a deployment with no sign-in.
ANONYMOUS = "anonymous"

#: What a requested role is: it may query, wherever a column is granted to it. It has no parent, so
#: no other role's grants reach it, and it reads nothing until a column request naming it is
#: accepted -- in any domain, so what its holder is given accumulates under the one role.
NEW_ROLE: Mapping[str, list[str]] = {
    "capabilities": [Capability.USAGE.value],
    "domain_access": ["*"],
    "parents": [],
}

#: A role id is spelled in claims (``role:domain``) and composite grants (``a+b``), so a proposed
#: one uses none of their separators.
_ROLE_ID = re.compile(r"[A-Za-z][A-Za-z0-9_-]*")


@dataclass(frozen=True)
class ColumnRef:
    """A column by the names the catalog lists it under."""

    domain_id: str
    table_name: str
    column_name: str

    def __str__(self) -> str:
        return f"{self.domain_id}.{self.table_name}.{self.column_name}"


@dataclass(frozen=True)
class SeenColumn:
    ref: ColumnRef
    table_id: int
    scope: str


def is_access_request(row: Mapping[str, Any]) -> bool:
    return row["request_type"] in TYPES


# -- what a request may ask ------------------------------------------------------------------------


async def seen_columns(
    conn: "Connection",
    refs: Collection[ColumnRef],
    reach: frozenset[str] | None,
    offered: Collection[ColumnRef] = (),
) -> list[SeenColumn]:
    """``refs`` as registered, each refused by name unless the requester sees it: its domain is
    within ``reach`` (None: every domain), it is listed or public, or it is ``offered`` to them (a
    contract of an offer they bid for states it)."""
    wanted = set(refs)
    rows = await conn.execute_core(
        select(
            registered_tables.c.id,
            registered_tables.c.domain_id,
            registered_tables.c.table_name,
            table_columns.c.column_name,
            table_columns.c.scope,
        )
        .join(table_columns, table_columns.c.table_id == registered_tables.c.id)
        .where(
            registered_tables.c.domain_id.in_(sorted({r.domain_id for r in wanted})),
            registered_tables.c.table_name.in_(sorted({r.table_name for r in wanted})),
            registered_tables.c.withdrawn.is_(False),
            registered_tables.c.retired.is_(False),
            table_columns.c.retired.is_(False),
        )
        .order_by(registered_tables.c.id, table_columns.c.id)
    )
    seen = []
    for r in rows.fetchall():
        ref = ColumnRef(r.domain_id, r.table_name, r.column_name)
        if ref in wanted and (
            reach is None or r.domain_id in reach or r.scope in LISTING_SCOPES or ref in offered
        ):
            seen.append(SeenColumn(ref, r.id, r.scope))
    missing = sorted(str(r) for r in wanted - {s.ref for s in seen})
    if missing:
        raise ApiError(
            404,
            "access_request.column_not_listed",
            f"column {', '.join(missing)} is not listed to you; access is requested to columns "
            "the catalog lists",
            columns=", ".join(missing),
        )
    return seen


def _require_held_roles(
    wanted: Collection[str], held: Collection[str], columns: list[SeenColumn], defined: Any
) -> None:
    """Refuse a role the requester does not hold, or one a grant on ``columns`` would not reach: it
    does not act in the column's domain, and the column is not public."""
    from provisa.security.rights import reaches_domain

    not_held = sorted(set(wanted) - set(held))
    if not_held:
        raise ApiError(
            403,
            "access_request.role_not_held",
            f"you do not hold {', '.join(not_held)}; a request names roles you hold, or a new one",
            roles=", ".join(not_held),
        )
    for role_id in wanted:
        outside = sorted(
            {
                c.ref.domain_id
                for c in columns
                if c.scope != SCOPE_PUBLIC
                and not reaches_domain(defined[role_id]["domain_access"], c.ref.domain_id)
            }
        )
        if outside:
            raise ApiError(
                409,
                "access_request.role_outside_domain",
                f"role {role_id!r} does not act in {', '.join(outside)}, so a grant there would "
                "give it nothing; request a new role",
                role=role_id,
                domains=", ".join(outside),
            )


async def _require_new_role(conn: "Connection", name: str) -> None:
    if _ROLE_ID.fullmatch(name) is None:
        raise ApiError(
            422,
            "access_request.role_name_invalid",
            f"{name!r} is not a role name: it starts with a letter and holds letters, digits, "
            "underscores and hyphens",
            role=name,
        )
    taken = (await conn.execute_core(select(roles.c.id).where(roles.c.id == name))).fetchone()
    asked = (
        await conn.execute_core(
            select(creation_requests.c.payload).where(
                creation_requests.c.request_type == ROLE, creation_requests.c.status == "pending"
            )
        )
    ).fetchall()
    if taken is not None or any(r.payload["name"] == name for r in asked):
        raise ApiError(
            409,
            "access_request.role_name_taken",
            f"role {name!r} exists, or is already requested; name another",
            role=name,
        )


# -- raising ---------------------------------------------------------------------------------------


async def raise_requests(
    conn: "Connection",
    state: Any,
    *,
    requester: str,
    reason: str,
    new_role: str | None,
    role_ids: list[str],
    refs: Collection[ColumnRef],
    reach: frozenset[str] | None,
    offered: Collection[ColumnRef] = (),
) -> list[dict]:
    """The form's requests, stored and sent: a request for ``new_role`` when one is named, and one
    column request per domain of ``refs``, held on it or naming ``role_ids``. All or nothing."""
    from provisa.entitlements.effective_store import held_role_ids

    if not reason.strip():
        raise ApiError(422, "access_request.reason_required", "a request states its reason")
    if (new_role is None) == (not role_ids):
        raise ApiError(
            422,
            "access_request.roles_required",
            "a request names roles you hold or one new role, not both and not neither",
        )
    if new_role is None and not refs:
        raise ApiError(
            422, "access_request.columns_required", "a request for a role you hold names columns"
        )
    columns = await seen_columns(conn, refs, reach, offered) if refs else []
    if new_role is None:
        held = await held_role_ids(conn, state, requester)
        _require_held_roles(role_ids, held, columns, state.roles)
    else:
        await _require_new_role(conn, new_role)
    by_domain: dict[str, list[SeenColumn]] = {}
    for c in columns:
        by_domain.setdefault(c.ref.domain_id, []).append(c)
    for domain_id in by_domain:
        if not await request_queue.steward_members(conn, domain_id):
            raise ApiError(
                409,
                "access_request.no_steward",
                f"domain {domain_id} has no data steward to decide a request for its columns",
                domain=domain_id,
            )
    target = await _hook(state)
    raised: list[int] = []
    tell = []

    async def store(request_type: str, payload: dict, waits_on: int | None = None) -> int:
        rid, told = await request_queue.store_request(
            conn,
            request_type,
            {**payload, "reason": reason.strip()},
            requester,
            state=state,
            request_id=offer_hooks.new_request_id(),
            waits_on=waits_on,
        )
        raised.append(rid)
        tell.append(told)
        if waits_on is None and target is not None:
            await _deliver(target, await _stored(conn, rid))
        return rid

    async with conn.transaction():
        waits_on = None
        if new_role is not None:
            waits_on = await store(ROLE, {"name": new_role, **NEW_ROLE})
        for domain_id, named in by_domain.items():
            await store(
                COLUMNS,
                {
                    "domain_id": domain_id,
                    "roles": list(role_ids),
                    "columns": [
                        {
                            "table_id": c.table_id,
                            "table_name": c.ref.table_name,
                            "column_name": c.ref.column_name,
                        }
                        for c in named
                    ],
                },
                waits_on,
            )
    for told in tell:
        await told()
    return [await _stored(conn, rid) for rid in raised]


async def _stored(conn: "Connection", request_id: int) -> dict:
    row = await cr_repo.get(conn, request_id)
    assert row is not None, "a creation request is never deleted"
    return row


# -- the request hook ------------------------------------------------------------------------------


async def _hook(state: Any) -> offer_hooks.HookTarget | None:
    """The org's request hook, or None for its own queue; refused where an identity provider holds
    access and there is no hook, as a bid is."""
    from provisa.core.org_settings import resolve_org_config
    from provisa.core.repositories.data_product_offer import OfferRefused

    try:
        target = offer_hooks.target_of(await resolve_org_config(state.model_db))
        offer_hooks.destination(target, state.auth_config or {})
    except OfferRefused as refused:
        raise ApiError(refused.status, "access_request.no_request_hook", str(refused)) from refused
    except ValueError as exc:
        raise ApiError(409, "data_product.offer.hook_misconfigured", str(exc)) from exc
    return target


def hook_payload(row: Mapping[str, Any]) -> dict[str, Any]:
    """A role or column request as the request hook carries it: who asks, what for, why, and the id
    its decision names."""
    asked = row["payload"]
    common = {
        "id": row["request_id"],
        "kind": row["request_type"],
        "requester": row["requested_by"],
        "reason": asked["reason"],
    }
    if row["request_type"] == ROLE:
        return {**common, "role": {k: v for k, v in asked.items() if k != "reason"}}
    return {
        **common,
        "domain": asked["domain_id"],
        "roles": asked["roles"],
        "columns": [
            str(ColumnRef(asked["domain_id"], c["table_name"], c["column_name"]))
            for c in asked["columns"]
        ],
    }


async def _deliver(target: offer_hooks.HookTarget, row: Mapping[str, Any]) -> None:
    try:
        await offer_hooks.deliver(target, hook_payload(row))
    except offer_hooks.HookFailed as failed:
        raise ApiError(502, "data_product.offer.hook_failed", str(failed)) from failed


async def decide_by_hook(
    row: Mapping[str, Any], outcome: offer_hooks.Outcome, reason: str | None, request: Any
) -> dict:
    """The decision hook's decision of a role or column request, made as ``request``'s caller. The
    same decision sent again is answered with the request as it stands."""
    from provisa.api.admin import creation_requests_router as queue

    caller = getattr(request.state.identity, "user_id", None)
    settled = {"accepted": "executed", "declined": "rejected"}[outcome]
    if row["status"] == settled and row["resolved_by"] == caller:
        return dict(row)
    if outcome == "declined":
        return await queue.reject(row["id"], queue.RejectBody(reason=reason or ""), request)
    if any(a["approver"] == caller for a in row["approvals"]):
        # Their approval is recorded and carrying it out failed then: this is the retry.
        return await queue.execute_request(row["id"], request)
    return await queue.approve(row["id"], request)


def as_principal(identity: Any, org_id: str) -> Any:
    """The request a decider who is not the caller makes: an external system's decision names them,
    and the queue's gates read their rights from it. Those gates are open to the anonymous caller
    of a deployment with no sign-in, so a decision naming that caller names no one and is refused."""
    if identity.user_id == ANONYMOUS:
        raise ApiError(
            422, "access_request.decider_unknown", "the decision names no one who decided it"
        )
    return SimpleNamespace(state=SimpleNamespace(identity=identity, active_org_id=org_id))


# -- deciding --------------------------------------------------------------------------------------


async def may_decide(conn: "Connection", state: Any, identity: Any, row: Mapping[str, Any]) -> bool:
    """Whether ``identity`` may decide the request: a role request, with ``user_management``; a
    column request, as a data steward of its domain. In dev/no-auth mode every gate is open."""
    from provisa.api.admin.capabilities import _resolved_capabilities

    if row["request_type"] != ROLE:
        return await stewards_any(conn, state, identity, [row["payload"]["domain_id"]])
    right = request_queue.deciding_right(ROLE)
    return getattr(identity, "user_id", ANONYMOUS) == ANONYMOUS or right in _resolved_capabilities(
        identity, state
    )


async def stewards_any(
    conn: "Connection", state: Any, identity: Any, domain_ids: Collection[str]
) -> bool:  # REQ-2340, REQ-2467
    """Whether ``identity`` is a data steward of one of ``domain_ids``."""
    from provisa.api.admin.capabilities import _resolved_capabilities
    from provisa.entitlements.access_review import domain_spellings
    from provisa.entitlements.runtime import reaches_domain

    if getattr(identity, "user_id", ANONYMOUS) == ANONYMOUS:
        return True
    right = Capability.DOMAIN_STEWARD.value
    if right not in _resolved_capabilities(identity, state):
        return False
    spellings = await domain_spellings(conn)
    return any(reaches_domain(state, spellings.get(d, (d,)), {right}) for d in domain_ids)


async def carry_out(info: Any, row: Mapping[str, Any]) -> "MutationResult":
    """Do what an accepted request asks, as an ordinary admin grant of exactly that."""
    if row["request_type"] == ROLE:
        return await _create_role(info, row)
    return await _grant_columns(info, row)


async def _create_role(info: Any, row: Mapping[str, Any]) -> "MutationResult":
    """The proposed role created through the code the Roles page uses, and assigned to the
    requester; nothing where an identity provider holds access."""
    from provisa.api.admin._platform_guard import granter_capabilities
    from provisa.api.admin.schema_mutation import _save_role
    from provisa.api.admin.types import MutationResult, RoleInput
    from provisa.api.app import state
    from provisa.api.governed_model import save_parts
    from provisa.core.org_membership import grant_org_roles
    from provisa.entitlements import effective_store, store

    asked, requester = row["payload"], row["requested_by"]
    if not offer_hooks.held_by_idp(state.auth_config or {}):
        created = await _save_role(
            info,
            RoleInput(
                id=asked["name"],
                description=asked["reason"],
                capabilities=asked["capabilities"],
                domain_access=asked["domain_access"],
                parents=asked["parents"],
            ),
            creating=True,
        )
        if not created.success:
            return created
        assert state.model_db is not None
        async with state.model_db.acquire() as _conn:
            conn = cast("Connection", _conn)
            await grant_org_roles(
                conn,
                requester,
                [asked["name"]],
                granter_capabilities=granter_capabilities(info.context["request"]),
            )
            await save_parts(conn, state, held_entitlements=store.load_held)
            await effective_store.write_person(conn, state, requester)
    return MutationResult(
        success=True,
        message=f"Role {asked['name']!r} approved for {requester}",
        code="schema.role_request_approved",
        params={"role": asked["name"], "user": requester},
    )


async def _grant_columns(info: Any, row: Mapping[str, Any]) -> "MutationResult":
    """Read on the requested columns granted to the requested roles. Refused by name when a role or
    a column is no longer there, or when a column is sensitive and the steward may not reveal one
    (REQ-1943)."""
    from provisa.api.admin.capabilities import right_domain_refusal
    from provisa.api.admin.types import MutationResult
    from provisa.api.app import _rebuild_schemas, state
    from provisa.core.repositories import grants
    from provisa.security.sensitive import SENSITIVE_DATA, sensitive_columns

    asked = row["payload"]
    by_table: dict[int, list[str]] = {}
    for c in asked["columns"]:
        by_table.setdefault(c["table_id"], []).append(c["column_name"])
    assert state.model_db is not None
    async with state.model_db.acquire() as _conn:
        conn = cast("Connection", _conn)
        undefined = [r for r in asked["roles"] if r not in state.roles]
        if undefined:
            return _not_carried_out(
                "role_not_defined",
                f"role {', '.join(undefined)} is not defined in Provisa",
                roles=", ".join(undefined),
            )
        found = {
            (r.table_id, r.column_name)
            for r in (
                await conn.execute_core(
                    select(table_columns.c.table_id, table_columns.c.column_name)
                    .join(registered_tables, registered_tables.c.id == table_columns.c.table_id)
                    .where(
                        table_columns.c.table_id.in_(sorted(by_table)),
                        table_columns.c.retired.is_(False),
                        registered_tables.c.retired.is_(False),
                        registered_tables.c.domain_id == asked["domain_id"],
                    )
                )
            ).fetchall()
        }
        gone = [
            f"{c['table_name']}.{c['column_name']}"
            for c in asked["columns"]
            if (c["table_id"], c["column_name"]) not in found
        ]
        if gone:
            return _not_carried_out(
                "columns_gone",
                f"column {', '.join(gone)} is no longer in domain {asked['domain_id']}",
                columns=", ".join(gone),
            )
        identity = info.context["request"].state.identity
        if right_domain_refusal(identity, state, SENSITIVE_DATA, {asked["domain_id"]}) is not None:
            sensitive = [
                name
                for table_id, names in by_table.items()
                for name in sorted(set(names) & await sensitive_columns(conn, table_id))
            ]
            if sensitive:
                return _not_carried_out(
                    "sensitive_columns",
                    f"column {', '.join(sensitive)} is sensitive: granting it needs the "
                    f"{SENSITIVE_DATA} right in domain {asked['domain_id']}",
                    columns=", ".join(sensitive),
                    domain=asked["domain_id"],
                )
        async with conn.transaction():
            changed = [
                await grants.grant_read(conn, table_id, names, asked["roles"])
                for table_id, names in by_table.items()
            ]
    if any(changed):
        await _rebuild_schemas()
    return MutationResult(
        success=True,
        message=f"Read granted to {', '.join(asked['roles'])}",
        code="schema.column_request_approved",
        params={"roles": ", ".join(asked["roles"]), "domain": asked["domain_id"]},
    )


def _not_carried_out(code: str, message: str, **params: str) -> "MutationResult":
    from provisa.api.admin.types import MutationResult

    return MutationResult(
        success=False, message=message, code=f"access_request.{code}", params=params
    )


async def settled(
    conn: "Connection", state: Any, org_id: str, request_id: int, *, outcome: str, by: str | None
) -> None:
    """What follows a decision or withdrawal of request ``request_id``: the people it concerns are
    told, and the column requests a role request holds are released, or end with it."""
    row = await _stored(conn, request_id)
    await request_queue.tell_decision(conn, state, org_id, row, outcome=outcome, by=by)
    if row["request_type"] != ROLE:
        return
    if outcome == "approved":
        await release(conn, state, org_id, row)
    else:
        why = WITHDRAWN if outcome == "withdrawn" else ROLE_DECLINED
        await cr_repo.end_waiting(conn, request_id, why, by)


async def release(conn: "Connection", state: Any, org_id: str, role_request: dict) -> None:
    """Put the accepted role on the column requests held on it and send each to its domain's data
    stewards. Each is in the queue, for its steward to decide, before the org's hook is told, so a
    hook that does not answer is reported and loses no request."""
    released: list[dict] = []
    for held in await cr_repo.waiting_on(conn, role_request["id"]):
        payload = {**held["payload"], "roles": [role_request["payload"]["name"]]}
        members = await request_queue.steward_members(conn, payload["domain_id"])
        await cr_repo.release(conn, held["id"], payload, members)
        released.append(await _stored(conn, held["id"]))
        await request_queue.tell_members(state, org_id, released[-1])
    target = await _hook(state) if released else None
    if target is not None:
        for row in released:
            await _deliver(target, row)


# -- what an approver judges -----------------------------------------------------------------------


async def breadth(conn: "Connection", state: Any, role_ids: Collection[str]) -> list[dict]:
    """How far granting each role reaches: the people holding it, by user id, and the rules that
    assign it to a person who signs in. Provisa judges nothing by it; the approver does."""
    from provisa.auth.role_grants import in_force
    from provisa.core.request_context import require_current_org
    from provisa.core.schema_admin import orgs
    from provisa.core.schema_org import user_role_assignments as assigned

    wanted = sorted(set(role_ids))
    held: dict[str, set[str]] = {r: set() for r in wanted}
    for query in (
        select(assigned.c.role_id, assigned.c.user_id).where(
            assigned.c.role_id.in_(wanted), in_force()
        ),
        select(user_idp_roles.c.role_id, user_idp_roles.c.user_id).where(
            user_idp_roles.c.role_id.in_(wanted)
        ),
    ):
        for r in (await conn.execute_core(query)).fetchall():
            held[r.role_id].add(r.user_id)
    rules: dict[str, list[dict[str, str]]] = {r: [] for r in wanted}

    def assigns(role_id: str | None, kind: str, **params: str) -> None:
        if role_id in rules:
            rules[role_id].append({"kind": kind, **params})

    auth = state.auth_config or {}
    for rule in auth.get("role_mapping") or []:
        assigns(rule["role"], "claim", claim=str(rule["claim"]), value=str(rule["value"]))
    assigns(auth.get("default_role"), "default")
    for a in auth.get("default_assignments") or []:
        assigns(a["role_id"], "default")
    async with state.admin_db.acquire() as admin:
        joined = (
            await admin.execute_core(
                select(orgs.c.auto_join_role, orgs.c.email_rule).where(
                    orgs.c.id == require_current_org(), orgs.c.auto_join.is_(True)
                )
            )
        ).fetchone()
    if joined is not None:
        assigns(joined.auto_join_role, "auto_join", email=joined.email_rule or "*")
    return [
        {"role_id": r, "holders": sorted(held[r]), "count": len(held[r]), "rules": rules[r]}
        for r in wanted
    ]


# -- the narrower role request a too-broad decline offers ------------------------------------------


def _draft(role_id: str, scope: str, reason: str, columns: list[ColumnRef]) -> dict[str, Any]:
    suggested = re.sub(r"[^A-Za-z0-9_-]+", "_", f"{role_id}_{scope}")
    return {
        "new_role": suggested,
        "reason": reason,
        "columns": [
            {"domain_id": c.domain_id, "table_name": c.table_name, "column_name": c.column_name}
            for c in columns
        ],
    }


def _require_too_broad(reason: str | None) -> None:
    if reason != ROLE_TOO_BROAD:
        raise ApiError(
            409,
            "access_request.not_too_broad",
            "a narrower role is offered for a request declined because its role is too broad",
        )


async def draft_of_request(conn: "Connection", request_id: int, requester: str) -> dict[str, Any]:
    """The form prefilled from the caller's column request declined as too broad: a new role, the
    same columns and reason."""
    row = await cr_repo.get(conn, request_id)
    if row is None or row["request_type"] != COLUMNS or row["requested_by"] != requester:
        raise ApiError(404, "access_request.not_found", "no such request of yours")
    _require_too_broad(row["rejection_reason"])
    asked = row["payload"]
    return _draft(
        asked["roles"][0],
        asked["domain_id"],
        asked["reason"],
        [
            ColumnRef(asked["domain_id"], c["table_name"], c["column_name"])
            for c in asked["columns"]
        ],
    )


async def draft_of_bid(conn: "Connection", bid_id: int, requester: str) -> dict[str, Any]:
    """The form prefilled from the caller's bid declined as too broad: a new role, and the columns
    the offer's contracts state."""
    from provisa.core.repositories import data_product_offer as offers

    bid = await offers.get_bid(conn, bid_id)
    if bid is None or bid["requester"] != requester:
        raise ApiError(404, "access_request.not_found", "no such request of yours")
    _require_too_broad(bid["decline_reason"])
    if bid["offer_id"] is None:
        raise ApiError(409, "access_request.offer_gone", "the offer this bid was for is gone")
    contracts = await offers.contracts(conn, bid["offer_id"])
    named = {
        r.id: r
        for r in (
            await conn.execute_core(
                select(
                    registered_tables.c.id,
                    registered_tables.c.domain_id,
                    registered_tables.c.table_name,
                ).where(registered_tables.c.id.in_(sorted(contracts)))
            )
        ).fetchall()
    }
    # A contract names a column as its consumers query it: by its alias where it has one.
    columns = (
        await conn.execute_core(
            select(table_columns.c.table_id, table_columns.c.column_name, table_columns.c.alias)
            .where(table_columns.c.table_id.in_(sorted(contracts)))
            .order_by(table_columns.c.table_id, table_columns.c.id)
        )
    ).fetchall()
    stated = {t: {f.name for f in contract.terms.fields} for t, contract in contracts.items()}
    return _draft(
        bid["terms"]["role_id"],
        bid["product_id"],
        bid["reason"],
        [
            ColumnRef(named[c.table_id].domain_id, named[c.table_id].table_name, c.column_name)
            for c in columns
            if (c.alias or c.column_name) in stated[c.table_id]
        ],
    )
