# Copyright (c) 2026 Kenneth Stott
# Canary: 2b7d9a14-5e3c-4f81-a6d0-9c4e8b17f2a3
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Raising a request: what it is for, who it is addressed to, and who is told (REQ-2215..2217).

The right that decides a request is set here by its type, never by the requester (REQ-1327(5),
REQ-1948): a view request is decided by approve_view, one to materialize a view by
materialize_view (REQ-2516), a relationship request by approve_relationship. Every request names the environment it is for (REQ-2217). It is addressed
to the roles that hold the right that decides it -- the roles whose members may decide it -- and
those roles' members are
resolved when it is raised (REQ-2215) and kept on the request, which ops.requests publishes
(REQ-2216). A role none of whose members can be resolved is kept by name.

The org's delivery setting says whether Provisa itself tells the members: ``email`` (the default
REQ-2216 names), ``events`` (Provisa sends no notice; a workflow tool subscribes to ops.requests)
or ``both``.
"""

# Requirements: REQ-2215, REQ-2216, REQ-2217, REQ-1327, REQ-1948, REQ-1022, REQ-2340, REQ-2467, REQ-2516

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any, Literal, cast

from provisa.api.admin import materialize_right
from provisa.api.errors import refuse_shared_visitor
from provisa.core.role_members import (
    ProvisaAssignmentsResolver,
    RoleMemberResolver,
    RoleMembers,
    resolve_role_members,
)

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from provisa.core.database import Connection

log = logging.getLogger(__name__)

#: The org setting's key in ``org_settings`` (provisa.core.org_settings.ORG_OVERRIDABLE_KEYS).
SETTINGS_KEY = "requests"

DeliveryMode = Literal["email", "events", "both"]
DELIVERY_MODES: tuple[DeliveryMode, ...] = ("email", "events", "both")
#: REQ-2216: "email (built in, the default)" -- the requirement's own default, not a fallback.
DEFAULT_DELIVERY: DeliveryMode = "email"


#: The right that decides each request type (REQ-1327(5), REQ-1948). A type not listed here
#: cannot be raised.
DECIDING_RIGHT: dict[str, str] = {
    "view": "approve_view",
    # REQ-2516: a view created materialized, made materialized, or a materialized view's query
    # changed: decided by a holder of the right in the domains the view is in and reads
    # (provisa.api.admin.materialize_right).
    "materialized_view": "materialize_view",
    # REQ-2515: a property graph is authored with the right that authors a view, and asked for as one.
    "property_graph": "approve_view",
    "relationship": "approve_relationship",
    "webhook": "webhook_registration",  # REQ-209
    "source": "source_registration",  # REQ-1792
    "table": "table_registration",  # REQ-1792
    # REQ-2281 (amended 2026-12-01): a column grounded to an entity's term, or its grounding role
    # confirmed, decided by those who may create relationships (in the column's domain, which
    # carrying it out checks).
    "entity_grounding": "create_relationship",
    # REQ-2281 (amended 2026-12-01): an entity link or hub row excluded, asked for through the MCP
    # tool request_entity_exclusion, decided by the entity stewards (the right in the Entities
    # domain, which carrying it out checks).
    "entity_exclusion": "table_registration",
    # REQ-2282: a library document's domains changed where the requester lacks the table
    # registration right in a domain added or removed: decided by the org admins, whose right
    # (org_settings) no other role carries.
    "document_domains": "org_settings",
    # REQ-2340: a new role is created and given by whoever may manage the org's people; read on
    # columns by the steward of their domain (provisa.api.admin.access_requests).
    "role": "user_management",
    "columns": "domain_steward",
    # REQ-2467: what gave a wrong or missing answer, fixed by the stewards of the domains it is
    # with (provisa.api.admin.improvement_requests).
    "improvement": "domain_steward",
}


def steward_domains(request_type: str, payload: dict) -> list[str] | None:
    """The domains whose data stewards decide a request (REQ-2340, REQ-2467); None for a type that
    the holders of a right decide wherever they hold it."""
    if request_type == "columns":
        return [payload["domain_id"]]
    if request_type == "improvement":
        return payload["domains"]
    return None


def deciding_right(request_type: str) -> str:
    """The right whose holders decide a request of ``request_type``; an unknown type is refused."""
    if request_type not in DECIDING_RIGHT:
        raise ValueError(
            f"Unknown request type {request_type!r}; it must be one of {', '.join(DECIDING_RIGHT)}"
        )
    return DECIDING_RIGHT[request_type]


def delivery_of(settings: dict[str, Any]) -> DeliveryMode:
    """The delivery mode an org's resolved settings name; REQ-2216's default when it names none.
    A stored value outside :data:`DELIVERY_MODES` is refused by name."""
    block = settings.get(SETTINGS_KEY) or {}
    mode = block.get("delivery", DEFAULT_DELIVERY)
    if mode not in DELIVERY_MODES:
        raise ValueError(
            f"requests.delivery is {mode!r}; it must be one of {', '.join(DELIVERY_MODES)}"
        )
    return cast("DeliveryMode", mode)


def sends_email(mode: DeliveryMode) -> bool:
    return mode in ("email", "both")


def addressed_roles(capability: str, roles: dict[str, dict]) -> list[str]:
    """The roles a request naming ``capability`` is addressed to: every role that holds it.
    ``roles`` is the loaded registry (``state.roles``), whose capabilities are already flattened
    through inheritance (REQ-2155)."""
    return sorted(rid for rid, r in roles.items() if capability in (r.get("capabilities") or []))


async def resolve_addressees(
    resolver: RoleMemberResolver, org_id: str, role_ids: list[str]
) -> list[RoleMembers]:
    return [await resolve_role_members(resolver, org_id, rid) for rid in role_ids]


def members_of(resolved: list[RoleMembers]) -> list[dict]:
    """Every principal of the resolved roles once, with the roles they are reached through."""
    by_id: dict[str, dict] = {}
    for rm in resolved:
        for p in rm.principals:
            entry = by_id.setdefault(p.id, {**p.as_dict(), "roles": []})
            entry["roles"].append(rm.role_id)
    return [by_id[k] for k in sorted(by_id)]


def unresolved_of(resolved: list[RoleMembers]) -> list[str]:
    """The roles resolved that have no resolvable members, by name (REQ-2215)."""
    return [rm.role_id for rm in resolved if not rm.resolvable]


async def raise_request(  # REQ-2215, REQ-2216, REQ-2217
    conn: "Connection",
    request_type: str,
    payload: dict,
    requested_by: str | None,
    *,
    state: Any,
) -> int:
    """Persist a pending request for the environment this call is bound to, addressed to the roles
    holding the right that decides its type (:func:`deciding_right`) with their members resolved, and tell those members by email when the
    org's delivery setting says Provisa sends notices. Returns the request id.

    ``state`` is the app state of the org the request is raised in: its roles, model store,
    configuration and admin store."""
    rid, tell = await store_request(conn, request_type, payload, requested_by, state=state)
    await tell()
    return rid


async def store_request(  # REQ-2215, REQ-2216, REQ-2217, REQ-2340
    conn: "Connection",
    request_type: str,
    payload: dict,
    requested_by: str | None,
    *,
    state: Any,
    request_id: str | None = None,
    waits_on: int | None = None,
    held: bool = False,
) -> "tuple[int, Callable[[], Awaitable[None]]]":
    """Persist the request :func:`raise_request` raises; its id, and the call that tells the
    members it is addressed to, for once the caller's transaction has committed. ``waits_on``
    holds it until that request is approved, and ``held`` until its requester sends it (REQ-2467),
    so there is no one to tell yet."""
    from provisa.core.repositories import creation_request as cr_repo
    from provisa.core.request_context import active_env, require_current_org

    refuse_shared_visitor(requested_by)  # a request is its requester's, who is told of it
    assert state.model_db is not None, "the org's model store is bound with its runtime"
    org_id = require_current_org()
    environment = active_env()
    # REQ-2516: whatever it was asked for as, a request to materialize a view is decided as one.
    request_type = materialize_right.request_type_of(request_type, payload)
    if request_type == materialize_right.REQUEST_TYPE:
        payload = await materialize_right.noted(conn, payload)
    capability = deciding_right(request_type)
    stewarded = steward_domains(request_type, payload)
    if stewarded is not None:  # REQ-2340: people, not a role: the domains' data stewards
        role_ids, unresolved = [], []
        members = await steward_members(conn, *stewarded, own=request_type == "improvement")
    else:
        role_ids = addressed_roles(capability, state.roles)
        if request_type == materialize_right.REQUEST_TYPE:
            role_ids = materialize_right.deciding_roles(role_ids, payload, state.roles)
        resolved = await resolve_addressees(
            ProvisaAssignmentsResolver(state.model_db), org_id, role_ids
        )
        members = members_of(resolved)
        unresolved = unresolved_of(resolved)
    rid = await cr_repo.create(
        conn,
        request_type,
        capability,
        payload,
        requested_by,
        environment=environment,
        addressed_roles=role_ids,
        addressed_members=members,
        unresolved_roles=unresolved,
        held=held,
        **({} if request_id is None else {"request_id": request_id, "waits_on": waits_on}),
    )
    for role_id in unresolved:
        log.warning(
            "request #%s in org %s is addressed to role %r, which has no resolvable members",
            rid,
            org_id,
            role_id,
        )

    raised = {
        "id": rid,
        "request_type": request_type,
        "payload": payload,
        "environment": environment,
        "requested_by": requested_by,
        "addressed_roles": role_ids,
        "addressed_members": members,
    }

    async def tell() -> None:
        if waits_on is None and not held:
            await tell_members(state, org_id, raised)

    return rid, tell


async def tell_members(state: Any, org_id: str, row: dict) -> None:
    """Tell the members a request is addressed to that it awaits their decision."""
    await _notify(
        state,
        org_id,
        row["id"],
        request_type=row["request_type"],
        environment=row["environment"],
        requested_by=row["requested_by"],
        role_ids=row["addressed_roles"],
        members=row["addressed_members"],
        domain_ids=steward_domains(row["request_type"], row["payload"]),
    )


async def steward_members(  # REQ-2340
    conn: "Connection", *domain_ids: str, own: bool = False
) -> list[dict]:
    """The domains' data stewards, as a request keeps the members it is addressed to. ``own``: a
    domain with stewards of its own is theirs, not also those of the domains above it (REQ-2467)."""
    from sqlalchemy import select

    from provisa.core.schema_org import user_directory
    from provisa.entitlements.owners import DOMAINS, holders

    held = await holders(conn, DOMAINS)
    if own:
        held = {
            **held,
            **{d: p for d, p in (await holders(conn, DOMAINS, exact=True)).items() if p},
        }
    people = sorted({person for d in domain_ids for person in held.get(d, ())})
    if not people:
        return []
    rows = await conn.execute_core(
        select(
            user_directory.c.user_id, user_directory.c.display_name, user_directory.c.email
        ).where(user_directory.c.user_id.in_(people))
    )
    known = {r.user_id: r for r in rows.fetchall()}
    return [
        {
            "id": person,
            "display_name": known[person].display_name if person in known else None,
            "email": known[person].email if person in known else None,
            "roles": [],
        }
        for person in people
    ]


def notice_text(  # REQ-1022
    org_id: str,
    rid: int,
    *,
    request_type: str,
    environment: str,
    requested_by: str | None,
    role_ids: list[str],
    base_url: str,
    domain_ids: list[str] | None = None,
) -> tuple[str, str]:
    """The subject and body of the email telling a member of a new request, with its approve and
    deny links (REQ-1022): each opens the request at the org's own host with that decision in
    hand, for the signed-in member to make."""
    from provisa.core.mail import request_decision_url

    who = requested_by or "an anonymous user"
    addressed = (
        f"to the role(s) {', '.join(role_ids)}, which you hold"
        if domain_ids is None
        else f"to the data stewards of the domain {' and '.join(domain_ids)}, of whom you are one"
    )
    return (
        f"Request #{rid} ({request_type}) in {org_id} awaits a decision",
        f"{who} raised request #{rid} ({request_type}) for the {environment} environment of the "
        f"organization {org_id}. It is addressed {addressed}.\n"
        "\n"
        "Approve:\n"
        f"{request_decision_url(base_url, org_id, rid, 'approve')}\n"
        "\n"
        "Deny:\n"
        f"{request_decision_url(base_url, org_id, rid, 'reject')}\n"
        "\n"
        "Each link opens the request in Provisa, where you confirm the decision after signing "
        "in; a denial asks for its reason.\n",
    )


async def _notify(
    state: Any,
    org_id: str,
    rid: int,
    *,
    request_type: str,
    environment: str,
    requested_by: str | None,
    role_ids: list[str],
    members: list[dict],
    domain_ids: list[str] | None = None,
) -> None:
    """Email each member with an address, unless :func:`_mail_on` says none is sent."""
    if not await _mail_on(state):
        return
    subject, body = notice_text(
        org_id,
        rid,
        request_type=request_type,
        environment=environment,
        requested_by=requested_by,
        role_ids=role_ids,
        base_url=state.config.mail.base_url,
        domain_ids=domain_ids,
    )
    for member in members:
        to = member["email"]
        if to and member["id"] != requested_by:
            await _send(state, org_id, to, subject, body)


async def _mail_on(state: Any) -> bool:
    """Whether a notice is emailed: not when the org's delivery is events only or the deployment has
    no mail provider (the request row is then the record, as for every notice)."""
    from provisa.core.org_settings import resolve_org_config

    if not sends_email(delivery_of(await resolve_org_config(state.model_db))):
        return False
    assert state.config is not None, "the deployment's configuration is loaded"
    return bool(state.config.mail.provider)


async def tell_decision(  # REQ-2340
    conn: "Connection", state: Any, org_id: str, row: dict, *, outcome: str, by: str | None
) -> None:
    """Email the outcome of a role, column or improvement request to its requester and
    the people it was addressed to, but for the one whose act it was."""
    from provisa.auth.role_grants import emails_of

    if not await _mail_on(state):
        return
    people = {m["id"]: m["email"] for m in row["addressed_members"]}
    people |= await emails_of(conn, [row["requested_by"]])
    subject = f"Request #{row['id']} ({row['request_type']}) in {org_id} is {outcome}"
    given = row["rejection_reason"]
    reason = "the role is too broad" if given == "role_too_broad" else given
    body = f"Request #{row['id']}, made by {row['requested_by']}, is {outcome}" + (
        ".\n" if reason is None or outcome != "declined" else f".\n\nReason: {reason}\n"
    )
    for person, to in sorted(people.items()):
        if to and person != by:
            await _send(state, org_id, to, subject, body)


async def _send(state: Any, org_id: str, to: str, subject: str, body: str) -> None:
    """One message through the org mail channel, recorded as every send is (REQ-1576). A failed
    send is logged and recorded, never raised: the request is already stored and listed."""
    from provisa.core.mail import MailMessage, email_sender
    from provisa.core.mail_stats import MailAttempt, record

    assert state.config is not None and state.admin_db is not None
    provider = state.config.mail.provider
    try:
        email_sender(state.config.mail).send(MailMessage(to=to, subject=subject, body=body))
    except Exception as exc:  # recorded and logged below; the next member's notice still goes
        log.error("request notice to %s for org %s not delivered: %s", to, org_id, exc)
        await record(
            state.admin_db,
            MailAttempt(
                provider=provider,
                kind="request",
                recipient=to,
                succeeded=False,
                org_id=org_id,
                error=str(exc),
            ),
        )
        return
    await record(
        state.admin_db,
        MailAttempt(provider=provider, kind="request", recipient=to, succeeded=True, org_id=org_id),
    )
