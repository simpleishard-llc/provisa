# Copyright (c) 2026 Kenneth Stott
# Canary: f0b73f95-2d6a-4d0a-8647-b006c2c4a5bc
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Asking for what gave a wrong or missing answer to be fixed at its source (REQ-2467).

ONE MORE KIND OF CREATION REQUEST, in the one queue (provisa.core.repositories.creation_request).
It says, in the person's own words, what was wrong; it names what may need to change, and carries
the question, the answer's text, the statements and commands run, the objects they used and the
agent used. It never carries a result row.

WHO DECIDES. The data stewards of the domains of the object it names -- for an agent's
instructions, skill or template, of the agent's domain; for an object of no domain, or none named,
of what the answer used. A domain with no steward is its nearest parent's that has one. They may
refer it to another domain with a note (REQ-1995), and the request stays pending.

IT CHANGES NOTHING. Accepting it says the change was made: whoever accepts makes it with their own
rights through that object's own form, and the commits they made for it are kept on the request.

A DRAFT (``held``, waiting on no other request) is what an MCP client leaves for its person to
send: listed to them alone, decided by no one, told to no one until they send it.

ITS TEXT IS DATA. Whatever a request, its notes or its decline reason say is quoted to a model and
followed by none.
"""

# Requirements: REQ-2467, REQ-1995

from __future__ import annotations

import re
from collections.abc import Collection, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import select

from provisa.api.admin._platform_guard import is_unsecured_user
from provisa.api.admin import request_queue
from provisa.api.admin.improvement_objects import Asked, Catalog, Statement, Viewer
from provisa.api.errors import ApiError
from provisa.core.repositories import creation_request as cr_repo
from provisa.core.schema_org import domains

if TYPE_CHECKING:
    from provisa.core.database import Connection

IMPROVEMENT = "improvement"

#: What may need to change. The requester's is a suggestion: whoever decides may name another.
KINDS = (
    "description",
    "term",
    "metric",
    "relationship",
    "command",
    "agent_instructions",
    "skill",
    "template",
    "data",
    "not_sure",
)
#: The kinds that are part of an agent, and so its owners' to decide.
AGENT_KINDS = frozenset({"agent_instructions", "skill", "template"})

#: The caller of a deployment with no sign-in.
ANONYMOUS = "anonymous"
WITHDRAWN = "withdrawn"

_TABLE_RULE = re.compile(r"^\s*\|?\s*:?-+:?\s*(\|\s*:?-+:?\s*)*\|?\s*$")


@dataclass(frozen=True)
class Improvement:
    """A request as its person states it, with what the answer it is about came from."""

    text: str
    kind: str
    object: Asked | None = None
    question: str | None = None
    answer: str | None = None
    statements: tuple[Statement, ...] = ()
    commands: tuple[Mapping[str, Any], ...] = field(default=())
    agent: str | None = None
    #: What was run was kept from the person, who may not open the Explore pages (REQ-2469).
    withheld: bool = False


def is_improvement(row: Mapping[str, Any]) -> bool:
    return row["request_type"] == IMPROVEMENT


def is_draft(row: Mapping[str, Any]) -> bool:
    return is_improvement(row) and row["status"] == "held"


def shown(row: dict, *, decides: bool, explores: bool) -> dict:
    """``row`` as its caller is sent it: what was run, where it was kept from the requester, is
    shown to who decides the request and to who may open the Explore pages (REQ-2469)."""
    context = row["payload"]["context"]
    if decides or explores or "withheld" not in context:
        return row
    return {
        **row,
        "payload": {**row["payload"], "context": {**context, "statements": [], "commands": []}},
    }


def without_rows(answer: str) -> str:
    """An answer's text without the tables in it, which are result rows. Each table is a Markdown
    one: a header, a rule and its rows, or lines fenced by ``|``."""
    lines = answer.splitlines()
    kept: list[str] = []
    in_table = False
    for line in lines:
        ruled = "|" in line and _TABLE_RULE.match(line) is not None
        if ruled and not in_table and kept and "|" in kept[-1]:
            kept.pop()  # the header above the rule
        if ruled or line.lstrip().startswith("|") or (in_table and "|" in line):
            in_table = True
            continue
        in_table = False
        kept.append(line)
    return re.sub(r"\n{3,}", "\n\n", "\n".join(kept)).strip()


# -- who it goes to --------------------------------------------------------------------------------


async def nearest_stewards(
    conn: "Connection", domain_ids: Collection[str]
) -> list[str]:  # REQ-2467
    """The domains whose data stewards decide for ``domain_ids``: each itself when it has a steward
    of its own, else its nearest parent that has one, else itself where only the stewards of every
    domain reach it. One no steward reaches is refused by name."""
    from provisa.entitlements.owners import DOMAINS, holders
    from provisa.security.domain_tree import ancestry, parent_map

    rows = await conn.execute_core(select(domains.c.id, domains.c.parent_domain_id))
    parents = parent_map([dict(r._mapping) for r in rows.fetchall()])
    own = await holders(conn, DOMAINS, exact=True)
    reached = await holders(conn, DOMAINS)
    found: set[str] = set()
    for domain_id in domain_ids:
        nearest = next((d for d in ancestry(domain_id, parents) if own.get(d)), None)
        if nearest is None and not reached.get(domain_id):
            raise ApiError(
                409,
                "improvement_request.no_steward",
                f"domain {domain_id} has no data steward to decide a request about it",
                domain=domain_id,
            )
        found.add(domain_id if nearest is None else nearest)
    return sorted(found)


async def prepare(
    conn: "Connection", state: Any, org_id: str, viewer: Viewer, asked: Improvement
) -> dict[str, Any]:
    """The request as it is kept, with the domains it goes to; refused when it says nothing, names
    what its person does not see, or has no one to decide it. Stores nothing."""
    text = asked.text.strip()
    if not text:
        raise ApiError(
            422, "improvement_request.text_required", "a request says what is wrong or missing"
        )
    _known_kind(asked.kind)
    catalog = Catalog(conn, state, org_id, viewer)
    agent = None if asked.agent is None else await catalog.find(Asked("agent", asked.agent))
    named = agent if asked.object is None and asked.kind in AGENT_KINDS else None
    if asked.object is not None:
        named = await catalog.find(asked.object)
    if asked.kind in AGENT_KINDS and (named is None or named["type"] != "agent"):
        raise ApiError(
            422,
            "improvement_request.agent_required",
            "a request about an agent's instructions, skill or template names the agent",
        )
    used = await catalog.used(asked.statements, [c["name"] for c in asked.commands])
    owned_by = (named or {}).get("domains") or [d for o in used for d in o["domains"]]
    if not owned_by and agent is not None:
        owned_by = agent["domains"]
    if not owned_by:
        raise ApiError(
            422,
            "improvement_request.object_required",
            "nothing says whose this is to fix: name an object, or the domain the data belongs in",
        )
    return {
        "text": text,
        "kind": asked.kind,
        "object": named,
        "domains": await nearest_stewards(conn, sorted(set(owned_by))),
        "context": {
            "question": asked.question,
            "answer": None if asked.answer is None else without_rows(asked.answer),
            "statements": [{"language": s.language, "text": s.text} for s in asked.statements],
            "commands": [dict(c) for c in asked.commands],
            "objects": used,
            "agent": None if agent is None else agent["name"],
            # Said only where it is so: a request made before says nothing of it.
            **({"withheld": True} if asked.withheld else {}),
        },
    }


def _known_kind(kind: str) -> None:
    if kind not in KINDS:
        raise ApiError(
            422,
            "improvement_request.kind_unknown",
            f"{kind!r} is not one of {', '.join(KINDS)}",
            kind=kind,
        )


async def raise_improvement(
    conn: "Connection",
    state: Any,
    org_id: str,
    viewer: Viewer,
    requester: str,
    asked: Improvement,
    *,
    draft: bool,
) -> dict:
    """Keep ``requester``'s request and tell the stewards it goes to; a ``draft`` waits for the
    requester to send it and is told to no one."""
    payload = await prepare(conn, state, org_id, viewer, asked)
    async with conn.transaction():
        rid, tell = await request_queue.store_request(
            conn, IMPROVEMENT, payload, requester, state=state, held=draft
        )
    await tell()
    return await stored(conn, rid)


async def stored(conn: "Connection", request_id: int) -> dict:
    row = await cr_repo.get(conn, request_id)
    if row is None or not is_improvement(row):
        raise ApiError(
            404,
            "improvement_request.not_found",
            f"There is no request #{request_id}",
            id=request_id,
        )
    return row


async def send(
    conn: "Connection", state: Any, org_id: str, request_id: int, requester: str
) -> dict:
    """Send the requester's own draft: from here its stewards see it and are told."""
    row = await stored(conn, request_id)
    if row["requested_by"] != requester or not is_draft(row):
        raise ApiError(
            404,
            "improvement_request.not_found",
            f"You have no draft request #{request_id}",
            id=request_id,
        )
    # The stewards of today, not of the day it was drafted.
    payload = {
        **row["payload"],
        "domains": await nearest_stewards(conn, row["payload"]["domains"]),
    }
    members = await request_queue.steward_members(conn, *payload["domains"], own=True)
    if not await cr_repo.release(conn, request_id, payload, members):
        raise ApiError(
            409,
            "improvement_request.not_pending",
            f"Request #{request_id} is already sent",
            id=request_id,
        )
    sent = await stored(conn, request_id)
    await request_queue.tell_members(state, org_id, sent)
    return sent


# -- deciding --------------------------------------------------------------------------------------


async def may_decide(conn: "Connection", state: Any, identity: Any, row: Mapping[str, Any]) -> bool:
    """Whether ``identity`` is a data steward of a domain the request is with. In dev/no-auth mode
    every gate is open."""
    from provisa.api.admin.access_requests import stewards_any

    return await stewards_any(conn, state, identity, row["payload"]["domains"])


def _note(by: str | None, text: str, **what: Any) -> dict:
    return {"by": by, "at": datetime.now(UTC).isoformat(), "text": text, **what}


async def refer(
    conn: "Connection",
    state: Any,
    org_id: str,
    row: Mapping[str, Any],
    *,
    to: str,
    note: str,
    by: str | None,
) -> dict:
    """Refer a pending request to the stewards of domain ``to``, with a note on its thread
    (REQ-1995). It stays pending, is theirs to decide, and its requester is told."""
    if not note.strip():
        raise ApiError(
            422, "improvement_request.note_required", "referring a request says why, in a note"
        )
    live = await conn.execute_core(
        select(domains.c.id).where(domains.c.id == to, domains.c.retired.is_(False))
    )
    if live.fetchone() is None:
        raise ApiError(
            404, "improvement_request.domain_not_found", f"There is no domain {to!r}", domain=to
        )
    routed = await nearest_stewards(conn, [to])
    referred = await cr_repo.add_note(
        conn,
        row["id"],
        _note(by, note.strip(), referred_to=to),
        payload={**row["payload"], "domains": routed},
        addressed_members=await request_queue.steward_members(conn, *routed, own=True),
    )
    if referred is None:
        raise _not_pending(row["id"])
    await request_queue.tell_members(state, org_id, referred)
    await request_queue.tell_decision(
        conn,
        state,
        org_id,
        {**referred, "addressed_members": []},  # told above, as the people it now awaits
        outcome=f"referred on to the domain {to}",
        by=by,
    )
    return referred


async def set_kind(
    conn: "Connection", row: Mapping[str, Any], kind: str, *, by: str | None
) -> dict:
    """Name what needs to change as the person deciding sees it; the thread keeps both."""
    _known_kind(kind)
    was = row["payload"]["kind"]
    if kind == was:
        return dict(row)
    changed = await cr_repo.add_note(
        conn,
        row["id"],
        _note(by, "", kind_was=was, kind=kind),
        payload={**row["payload"], "kind": kind},
    )
    if changed is None:
        raise _not_pending(row["id"])
    return changed


def _not_pending(request_id: int) -> ApiError:
    return ApiError(
        409,
        "improvement_request.not_pending",
        f"Request #{request_id} is no longer pending",
        id=request_id,
    )


# -- the change made for it ------------------------------------------------------------------------


def _names(message: str, uris: Collection[str]) -> bool:
    """Whether a commit's message names one of ``uris``, or a part of it: a table's column or
    relationship is written after a ``#``."""
    words = message.split()
    return any(w == uri or w.startswith(f"{uri}#") for uri in uris for w in words)


def made_since(org_id: str, row: Mapping[str, Any], by: str | None) -> list[dict]:
    """The model changes ``by`` committed since the request was raised, newest first, each saying
    whether it ``names`` what the request is about: the object, or what the answer used."""
    from provisa.core import env_repo

    actor = None if is_unsecured_user(by) else by
    asked = row["payload"]
    about = [asked["object"]] if asked["object"] is not None else asked["context"]["objects"]
    uris = [o["uri"] for o in about]
    return [
        {**c, "names": _names(c["message"], uris)}
        for c in env_repo.commits_by(org_id, row["environment"], actor, row["created_at"])
    ]


def linked(changes: Collection[Mapping[str, Any]]) -> list[dict]:
    """Commits as a request keeps them."""
    return [{k: c[k] for k in ("sha", "message", "committed_at")} for c in changes]


def chosen(made: Collection[Mapping[str, Any]], shas: Collection[str]) -> list[dict]:
    """The commits of ``made`` that ``shas`` name, refused when one is not among them."""
    unknown = sorted(set(shas) - {c["sha"] for c in made})
    if unknown:
        raise ApiError(
            422,
            "improvement_request.change_unknown",
            f"{', '.join(unknown)} is not a change you made since the request was raised",
            changes=", ".join(unknown),
        )
    return linked([c for c in made if c["sha"] in set(shas)])


async def requests_of(conn: "Connection", shas: Collection[str]) -> dict[str, list[int]]:
    """Each commit of ``shas`` a request was accepted with, and the ids of those requests."""
    wanted = set(shas)
    found: dict[str, list[int]] = {}
    for row in await cr_repo.list_all(conn, status="executed", request_type=IMPROVEMENT):
        for change in row["changes"]:
            if change["sha"] in wanted:
                found.setdefault(change["sha"], []).append(row["id"])
    return {sha: sorted(ids) for sha, ids in found.items()}


# -- what its requester is told --------------------------------------------------------------------


async def settled(
    conn: "Connection", state: Any, org_id: str, request_id: int, *, outcome: str, by: str | None
) -> None:
    """What follows a decision or withdrawal: those it concerns are told by email."""
    row = await stored(conn, request_id)
    said = "made" if outcome == "approved" else outcome
    await request_queue.tell_decision(conn, state, org_id, row, outcome=said, by=by)


def outcome_of(row: Mapping[str, Any]) -> dict[str, Any] | None:
    """What became of a request, as its requester hears it; None while nothing has."""
    if row["status"] == "executed":
        return {"outcome": "made", "changes": [c["message"] for c in row["changes"]]}
    if row["status"] == "rejected":
        if row["rejection_reason"] == WITHDRAWN:
            return None
        return {"outcome": "declined", "reason": row["rejection_reason"]}
    referrals = [n for n in row["notes"] if "referred_to" in n]
    if referrals:
        last = referrals[-1]
        return {"outcome": "referred", "to": last["referred_to"], "note": last["text"]}
    return None


async def of_requester(conn: "Connection", requester: str) -> list[dict]:
    """The person's own requests as a conversation shows them, newest first; ``new`` marks an
    outcome they have not been told of in one."""
    return [
        {
            "id": row["id"],
            "status": "draft" if is_draft(row) else row["status"],
            "text": row["payload"]["text"],
            "kind": row["payload"]["kind"],
            "object": (row["payload"]["object"] or {}).get("name"),
            "outcome": outcome,
            "new": outcome is not None and row["told_at"] is None,
        }
        for row in await cr_repo.list_all(conn, request_type=IMPROVEMENT)
        if row["requested_by"] == requester
        for outcome in [outcome_of(row)]
    ]


# -- how the queue lists them ----------------------------------------------------------------------


def together(rows: list[dict]) -> list[dict]:
    """The queue's ``rows`` with the pending requests about one object next to one another, at the
    place of the newest, each saying how many there are (``similar``). Only what the caller may
    decide is counted: another person's request is not theirs to know of."""

    def about(row: dict) -> str | None:
        counts = is_improvement(row) and row["can_decide"] and row["status"] == "pending"
        return row["payload"]["object"]["uri"] if counts and row["payload"]["object"] else None

    groups: dict[str, list[dict]] = {}
    for row in rows:
        uri = about(row)
        if uri is not None:
            groups.setdefault(uri, []).append(row)
        elif is_improvement(row):
            row["similar"] = 1
    out: list[dict] = []
    placed: set[str] = set()
    for row in rows:
        uri = about(row)
        if uri is None:
            out.append(row)
        elif uri not in placed:
            placed.add(uri)
            out += [{**r, "similar": len(groups[uri])} for r in groups[uri]]
    return out
