# Copyright (c) 2026 Kenneth Stott
# Canary: 6e5e36bd-9c58-47fc-8571-5146b591ed87
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""Creation-request queue repository (REQ-434/063).

A governed create attempted by a user lacking the authority is persisted here as a
pending request; a rights-holder later executes or rejects it.
"""

# Requirements: REQ-063, REQ-434, REQ-2215, REQ-2216, REQ-2217, REQ-2340, REQ-2467

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import func, select, update

from provisa.core.schema_org import creation_requests

if TYPE_CHECKING:
    from provisa.core.database import Connection


#: How many approvals a request of each type needs before it can be carried out. A type not
#: named here takes the column's own default of one (schema_org.creation_requests).
REQUIRED_APPROVALS: dict[str, int] = {
    "relationship": 2,  # REQ-1948: two different users, neither the requester
}


async def create(  # REQ-063, REQ-434, REQ-1948, REQ-2216, REQ-2217
    conn: "Connection",
    request_type: str,
    capability: str,
    payload: dict,
    requested_by: str | None,
    *,
    environment: str,
    addressed_roles: list[str],
    addressed_members: list[dict],
    unresolved_roles: list[str],
    request_id: str | None = None,
    waits_on: int | None = None,
    held: bool = False,
) -> int:
    """Persist a pending creation request; return its id.

    ``environment`` is the environment the request is for (REQ-2217); ``addressed_roles`` the roles
    that may decide it, ``addressed_members`` their members as resolved now and
    ``unresolved_roles`` the roles none could be resolved for (REQ-2215, REQ-2216).
    ``request_id`` is the id the request hook carries it under (REQ-2340); a request that
    ``waits_on`` another is held until that one is approved, and decided by no one before; so is
    one ``held`` as a draft until its requester sends it (REQ-2467)."""
    values: dict = {
        "request_type": request_type,
        "capability": capability,
        "payload": payload,
        "requested_by": requested_by,
        "environment": environment,
        "addressed_roles": addressed_roles,
        "addressed_members": addressed_members,
        "unresolved_roles": unresolved_roles,
    }
    if request_type in REQUIRED_APPROVALS:
        values["required_approvals"] = REQUIRED_APPROVALS[request_type]
    if request_id is not None:
        values["request_id"] = request_id
    if waits_on is not None:
        values |= {"waits_on": waits_on, "status": "held"}
    if held:
        values["status"] = "held"
    rid = await conn.insert_returning(creation_requests, values, returning="id")
    assert rid is not None
    return int(rid)


async def latest_status(conn: "Connection", request_type: str, name: str) -> str | None:  # REQ-209
    """Status of the most-recent request for (request_type, payload name), or None if none exist.

    Mirrors the exposure gate in app_loaders._load_tracked_functions_and_webhooks: an entity is
    approved when its latest request is 'executed'.
    """
    row = await conn.fetchrow(
        "SELECT status FROM creation_requests "
        "WHERE request_type = $1 AND payload->>'name' = $2 "
        "ORDER BY id DESC LIMIT 1",
        request_type,
        name,
    )
    return None if row is None else row["status"]


async def approved_freshness_webhooks(
    conn: "Connection",
) -> dict[str, str | None]:  # REQ-209, REQ-858
    """The webhooks of the schema ``conn`` is in that declare the freshness contract and are
    approved -- the latest request of each is 'executed' -- each with who approved it."""
    rows = await conn.fetch(
        "SELECT DISTINCT ON (w.name) w.name, c.status, c.resolved_by FROM tracked_webhooks w "
        "JOIN creation_requests c "
        "ON c.request_type = 'webhook' AND c.payload->>'name' = w.name "
        "WHERE w.freshness_contract IS NOT NULL "
        "ORDER BY w.name, c.id DESC"
    )
    return {r["name"]: r["resolved_by"] for r in rows if r["status"] == "executed"}


async def ensure_executed(
    conn: "Connection", request_type: str, name: str, resolved_by: str | None
) -> None:  # REQ-209
    """Idempotently pre-approve a config-declared entity so the REQ-209 exposure gate passes.

    The config file is the trusted source of truth (DB functions load ungated), so a webhook it
    declares is approved without a steward round-trip. No-op when the latest request is already
    'executed' — keeps startup idempotent across restarts (no unbounded row growth).
    """
    if await latest_status(conn, request_type, name) == "executed":
        return
    await conn.insert_returning(
        creation_requests,
        {
            "request_type": request_type,
            "capability": f"{request_type}_registration",
            "payload": {"name": name},
            "requested_by": resolved_by,
            "status": "executed",
            "resolved_by": resolved_by,
            "resolved_at": func.now(),
        },
        returning="id",
    )


async def list_pending(conn: "Connection") -> list[dict]:  # REQ-063, REQ-434
    """Return all pending requests, oldest first."""
    result = await conn.execute_core(
        select(creation_requests)
        .where(creation_requests.c.status == "pending")
        .order_by(creation_requests.c.created_at)
    )
    return [_row_to_dict(r) for r in result.fetchall()]


async def get(conn: "Connection", request_id: int) -> dict | None:  # REQ-480
    result = await conn.execute_core(
        select(creation_requests).where(creation_requests.c.id == request_id)
    )
    row = result.fetchone()
    return _row_to_dict(row) if row is not None else None


async def by_request_id(conn: "Connection", request_id: str) -> dict | None:  # REQ-2340
    """The request the hook carries as ``request_id``, or None."""
    result = await conn.execute_core(
        select(creation_requests).where(creation_requests.c.request_id == request_id)
    )
    row = result.fetchone()
    return None if row is None else _row_to_dict(row)


async def waiting_on(conn: "Connection", request_id: int) -> list[dict]:  # REQ-2340
    """The requests held until request ``request_id`` is approved, oldest first."""
    result = await conn.execute_core(
        select(creation_requests)
        .where(creation_requests.c.waits_on == request_id, creation_requests.c.status == "held")
        .order_by(creation_requests.c.id)
    )
    return [_row_to_dict(r) for r in result.fetchall()]


async def release(
    conn: "Connection", request_id: int, payload: dict, addressed_members: list[dict]
) -> bool:  # REQ-2340
    """A held request, now complete, becomes pending for ``addressed_members`` to decide; False
    when it is no longer held."""
    result = await conn.execute_core(
        update(creation_requests)
        .where(creation_requests.c.id == request_id, creation_requests.c.status == "held")
        .values(status="pending", payload=payload, addressed_members=addressed_members)
    )
    return (result.rowcount or 0) > 0


async def end_waiting(
    conn: "Connection", request_id: int, reason: str, resolved_by: str | None
) -> None:  # REQ-2340
    """End every request held on ``request_id``, which will not be approved."""
    await conn.execute_core(
        update(creation_requests)
        .where(creation_requests.c.waits_on == request_id, creation_requests.c.status == "held")
        .values(
            status="rejected",
            rejection_reason=reason,
            resolved_by=resolved_by,
            resolved_at=func.now(),
        )
    )


async def add_note(
    conn: "Connection", request_id: int, note: dict, **values: object
) -> dict | None:  # REQ-2467, REQ-1995
    """Append ``note`` to a pending request's thread and set ``values`` with it; the updated row,
    or None when it is not pending. Its requester has yet to be told."""
    async with conn.transaction():
        row = (
            await conn.execute_core(
                select(creation_requests.c.notes)
                .where(
                    creation_requests.c.id == request_id, creation_requests.c.status == "pending"
                )
                .with_for_update()
            )
        ).fetchone()
        if row is None:
            return None
        await conn.execute_core(
            update(creation_requests)
            .where(creation_requests.c.id == request_id)
            .values(notes=[*row.notes, note], told_at=None, **values)
        )
    return await get(conn, request_id)


async def mark_told(conn: "Connection", request_ids: list[int]) -> None:  # REQ-2467
    """The requester of ``request_ids`` was told, in a conversation, what became of them."""
    await conn.execute_core(
        update(creation_requests)
        .where(creation_requests.c.id.in_(request_ids))
        .values(told_at=func.now())
    )


async def mark_executed(
    conn: "Connection",
    request_id: int,
    resolved_by: str | None,
    changes: list[dict] | None = None,
) -> bool:  # REQ-063, REQ-434
    """``changes``: the commits an improvement request was accepted with (REQ-2467)."""
    result = await conn.execute_core(
        update(creation_requests)
        .where(
            creation_requests.c.id == request_id,
            creation_requests.c.status == "pending",
        )
        .values(
            status="executed",
            resolved_by=resolved_by,
            resolved_at=func.now(),
            told_at=None,
            **({} if changes is None else {"changes": changes}),
        )
    )
    return (result.rowcount or 0) > 0


async def mark_rejected(  # REQ-063, REQ-434
    conn: "Connection", request_id: int, reason: str, resolved_by: str | None
) -> bool:
    result = await conn.execute_core(
        update(creation_requests)
        .where(
            creation_requests.c.id == request_id,
            creation_requests.c.status == "pending",
        )
        .values(
            status="rejected",
            rejection_reason=reason,
            resolved_by=resolved_by,
            resolved_at=func.now(),
        )
    )
    return (result.rowcount or 0) > 0


async def add_approval(
    conn: "Connection", request_id: int, approver: str | None, domains: list[str]
) -> dict | None:  # REQ-480, REQ-1948
    """Append an approval entry. Returns updated row or None if not found/already resolved.

    ``domains`` are the domains of the request the approver's right reached when the approval
    was given (REQ-1948): what the request has heard from is read off its approvals.
    """
    entry = {"approver": approver, "approved_at": "now", "domains": domains}
    async with conn.transaction():
        result = await conn.execute_core(
            select(creation_requests)
            .where(
                creation_requests.c.id == request_id,
                creation_requests.c.status == "pending",
            )
            .with_for_update()
        )
        row = result.fetchone()
        if row is None:
            return None
        approvals = _approvals(row._mapping["approvals"])
        approvals.append(entry)
        await conn.execute_core(
            update(creation_requests)
            .where(creation_requests.c.id == request_id)
            .values(approvals=approvals)
        )
        result = await conn.execute_core(
            select(creation_requests).where(creation_requests.c.id == request_id)
        )
        updated = result.fetchone()
    return _row_to_dict(updated) if updated is not None else None


def _approvals(stored) -> list[dict]:
    """The approvals column as a list: the SQLite control plane hands JSON back as text."""
    import json

    return list(json.loads(stored) if isinstance(stored, str) else stored)


async def list_all(  # REQ-480
    conn: "Connection",
    status: str | None = None,
    request_type: str | None = None,
) -> list[dict]:
    """Return all requests, newest first, with optional filters."""
    stmt = select(creation_requests)
    if status:
        stmt = stmt.where(creation_requests.c.status == status)
    if request_type:
        stmt = stmt.where(creation_requests.c.request_type == request_type)
    stmt = stmt.order_by(creation_requests.c.created_at.desc())
    result = await conn.execute_core(stmt)
    return [_row_to_dict(r) for r in result.fetchall()]


def _row_to_dict(row) -> dict:
    return dict(row._mapping)
